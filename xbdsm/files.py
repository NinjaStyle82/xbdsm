"""File monitor: which files the running game opens, reads, writes and looks for, and from where
(like Process Monitor's file view, or strace -e file).

Tracepoints on the game's calls into the kernel's file functions (its import thunks, so only
the game's own calls; the dashboard and system code are not watched). The path is copied by
the tracepoint at the moment of the call (the game's string is usually gone a moment later),
and so is a read's or write's file offset. Nothing stops; the game keeps running.

A read or write names its file by handle; the handle an open returns isn't known at the
call, so it is matched afterwards: the handle the open wrote (read from the PC right after the
hit), checked against the handles reads then use, or else the most recent open on the same
thread (stack within 1 MB) whose handle isn't known yet. Matches made that second way are marked
with "~". Handles are dropped when closed (Windows reuses them).
"""
import struct
import time
from typing import Dict, Iterator, List, Optional

from .trace import Tracer, TraceError
from .xbdm import Xbdm, XbdmError

KERNEL = "xboxkrnl.exe"

# name: (kind, capture). Argument registers from the NT prototypes:
#   NtCreateFile(FileHandle r3, Access r4, ObjectAttributes r5, IoStatus r6, ...)
#   NtOpenFile(FileHandle r3, Access r4, ObjectAttributes r5, ...)
#   NtQueryFullAttributesFile(ObjectAttributes r3, Info r4)
#   NtReadFile/NtWriteFile(Handle r3, Event r4, Apc r5, ApcCtx r6, IoStatus r7, Buffer r8,
#                          Length r9, ByteOffset r10)
#   NtClose(Handle r3)
CALLS = {
    "NtCreateFile": ("open", ("ansi", 5, 4)),
    "NtOpenFile": ("open", ("ansi", 5, 4)),
    "NtQueryFullAttributesFile": ("stat", ("ansi", 3, 4)),
    "NtReadFile": ("read", ("mem", 10, 8)),
    "NtWriteFile": ("write", ("mem", 10, 8)),
    "NtClose": ("close", None),
}
SAME_THREAD = 0x100000          # opens and reads whose stacks are this close: same thread


def short(path: str) -> str:
    """the device prefix off a kernel path (\\Device\\Harddisk0\\Partition1\\x -> x)"""
    p = path
    for pre in ("\\Device\\Harddisk0\\Partition1\\", "\\Device\\Mass0\\", "\\Device\\Cdrom0\\"):
        if p.lower().startswith(pre.lower()):
            return p[len(pre):]
    return p


class FileMonitor:
    def __init__(self, x: Xbdm, symbols=None, cache_dir: Optional[str] = None,
                 calls: Optional[List[str]] = None, entries: int = 128, kernel: bool = False,
                 block=None, stack: bool = False):
        """kernel: hook the kernel's file functions themselves instead of the game's calls to
        them. Every caller is seen (the game, xam, Aurora), and the hooks live in memory that
        stays loaded, so they can be set in Aurora before the game starts: nothing is missed
        from its first instruction"""
        self.x = x
        self.symbols = symbols
        self.cache_dir = cache_dir
        self.kernel = kernel
        self.calls = calls or list(CALLS)
        self.t = Tracer(x, entries=entries, symbols=symbols, capture=True, persistent=kernel,
                        block=block, stack=stack)
        self._refreshed = 0.0
        self.handles: Dict[int, Dict] = {}        # handle -> file record (open now)
        self.guess: Dict[int, Dict] = {}          # handle an open seemed to write -> record
        self.pending: List[Dict] = []             # opens whose handle isn't known yet
        self.files: Dict[str, Dict] = {}          # path -> totals
        self.kind_of: Dict[int, str] = {}         # tracepoint id -> kind
        self.attached: Dict[str, int] = {}        # call -> thunks traced

    # setup
    def _kernel_address(self, name: str) -> Optional[int]:
        if not hasattr(self, "_kernel"):
            from .symbols import system_symbols
            self._kernel = system_symbols(self.x, KERNEL, self.cache_dir)
        return self._kernel.address_of(name) if self._kernel else None

    def start(self) -> Dict[str, int]:
        for name in self.calls:
            kind, cap = CALLS[name]
            target = self._kernel_address(name)
            if target is None:
                continue
            n = 0
            if self.kernel:
                from .trace import kernel_traceable
                if not kernel_traceable(name):
                    raise TraceError(f"{name}: not safe to trace inside the kernel")
                tid = self.t.attach(target, name=name, capture=cap)
                self.kind_of[tid] = kind
                self.attached[name] = 1
                continue
            for th in self.t.find_thunks(target, name=name):
                tid = self.t.attach(th, name=name, capture=cap)
                self.kind_of[tid] = kind
                n += 1
            self.attached[name] = n
        if not any(self.attached.values()):
            raise TraceError("the game imports none of the kernel's file functions")
        return self.attached

    def stop(self):
        self.t.detach_all()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.stop()

    # events
    def _record(self, path: str) -> Dict:
        return self.files.setdefault(path, {"path": path, "opens": 0, "stats": 0, "reads": 0,
                                            "read_bytes": 0, "writes": 0, "write_bytes": 0,
                                            "lo": None, "hi": None})

    def _span(self, rec: Dict, off: Optional[int], n: int):
        if off is None:
            return
        rec["lo"] = off if rec["lo"] is None else min(rec["lo"], off)
        rec["hi"] = off + n if rec["hi"] is None else max(rec["hi"], off + n)

    def _file_of(self, handle: int, sp: int):
        """(record, how): how is "" (known), "~" (matched by thread) or None"""
        if handle in self.handles:
            return self.handles[handle], ""
        if handle in self.guess:                  # an open wrote this handle: confirmed now
            rec = self.handles[handle] = self.guess.pop(handle)
            for p in self.pending:
                if p["rec"] is rec:
                    self.pending.remove(p)
                    break
            return rec, ""
        for p in reversed(self.pending):
            if abs(p["sp"] - sp) < SAME_THREAD:
                self.pending.remove(p)
                self.handles[handle] = p["rec"]
                return p["rec"], "~"
        return None, None

    def event(self, hit: Dict) -> Optional[Dict]:
        kind = self.kind_of.get(hit["id"])
        a = [v & 0xFFFFFFFF for v in hit["args"]]
        ev = {"t": hit["tb"], "kind": kind, "call": hit["name"], "caller": hit["caller"],
              "lr": hit["lr"], "sp": hit["sp"]}
        if hit["lr"] and hasattr(self.t, "module_of"):
            ev["module"] = self.t.module_of(hit["lr"] - 4)
        if self.t.stack_depth:                    # return addresses at the call, checked
            ev["stack"] = [r - 4 for r in self.t.stack(hit)]
            ev["stack_names"] = [self.t.where(r) for r in ev["stack"]]
            ev["stack_modules"] = [self.t.module_of(r) for r in ev["stack"]]
        if kind in ("open", "stat"):
            raw = hit.get("data")
            path = raw.decode("latin-1") if raw else None
            ev["path"] = path
            if path is None:
                return ev
            rec = self._record(path)
            if kind == "stat":
                rec["stats"] += 1
                return ev
            rec["opens"] += 1
            phandle = a[0]
            if not path.endswith("\\"):               # a folder: listed, never read, so it is
                self.pending.append({"rec": rec, "sp": hit["sp"]})   # no candidate for reads
                del self.pending[:-16]
            try:                                   # the handle the open wrote, if still there
                (h,) = struct.unpack(">I", self.x.read_memory(phandle, 4)) if phandle >= 0x40000000 else (0,)
            except (XbdmError, OSError):
                h = 0
            if h and h != 0xFFFFFFFF and h not in self.handles:
                self.guess[h] = rec
            return ev
        if kind in ("read", "write"):
            handle, length = a[0], a[6]
            off = struct.unpack(">Q", hit["data"])[0] if hit.get("data") else None
            rec, how = self._file_of(handle, hit["sp"])
            ev.update(handle=handle, length=length, offset=off,
                      path=rec["path"] if rec else None, matched=how)
            if rec:
                rec[kind + "s"] += 1
                rec[kind + "_bytes"] += length
                if kind == "read":
                    self._span(rec, off, length)
            return ev
        if kind == "close":
            handle = a[0]
            rec = self.handles.pop(handle, None)
            self.guess.pop(handle, None)
            ev.update(handle=handle, path=rec["path"] if rec else None)
            return ev
        return ev

    def _known(self, addr: int) -> bool:
        for m in self.t.mods:
            try:
                b, n = int(m["base"], 0), int(m["size"], 0)
            except (KeyError, ValueError):
                continue
            if b <= addr < b + n:
                return True
        return False

    def _hits(self, seconds: Optional[float], interval: float) -> Iterator[Dict]:
        """the tracer's hits; if the connection drops (a title starting can do that), wait 2 s
        and reconnect, once per drop: never a quick reconnect loop while a game loads"""
        end = None if seconds is None else time.time() + seconds
        while True:
            last = end is not None and time.time() >= end
            try:
                batch = self.t.poll()
            except (XbdmError, OSError):
                time.sleep(2)
                try:
                    self.x.close()
                    self.x.connect()
                except (XbdmError, OSError):
                    pass
                if last:
                    return
                continue
            yield from batch
            if last:
                return
            if not batch:                              # busy: read again at once; quiet: wait
                time.sleep(interval)

    def _refresh(self):
        """a module loaded after setup (the game): reread modules, and the game's names"""
        self._refreshed = time.time()
        try:
            self.t.refresh_modules()
            if self.symbols is not None and getattr(self.symbols, "game", None) is None:
                from .symbols import all_symbols
                self.symbols = self.t.symbols = all_symbols(self.x, self.cache_dir)
        except (XbdmError, OSError, ValueError):
            pass

    def events(self, seconds: Optional[float] = None, interval: float = 0.005) -> Iterator[Dict]:
        for hit in self._hits(seconds, interval):
            if hit["lr"] and not self._known(hit["lr"]) and time.time() - self._refreshed > 2:
                self._refresh()
                hit["caller"] = self.t.where(hit["lr"] - 4)
            ev = self.event(hit)
            if ev:
                yield ev

    @property
    def dropped(self) -> int:
        return self.t.dropped


def size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def format_event(ev: Dict, t0: int, where=None) -> str:
    ms = ((ev["t"] - t0) & 0xFFFFFFFF) / 50000.0
    k = ev["kind"]
    caller = ev["caller"]
    if k in ("open", "stat"):
        what = short(ev["path"]) if ev.get("path") else "(no path)"
    elif k in ("read", "write"):
        name = short(ev["path"]) if ev.get("path") else f"handle {ev['handle']:08X}"
        at = f" @0x{ev['offset']:X}" if ev.get("offset") is not None else ""
        what = f"{ev.get('matched') or ''}{name}{at}  {size(ev['length'])}"
    else:
        what = short(ev["path"]) if ev.get("path") else f"handle {ev['handle']:08X}"
    return f"{ms:10.1f} ms  {k:<5}  {what}   <- {caller}"


def format_summary(files: Dict[str, Dict]) -> List[str]:
    rows = sorted(files.values(), key=lambda r: (-(r["read_bytes"] + r["write_bytes"]), r["path"]))
    out = [f"{'opens':>5} {'looks':>5} {'reads':>6} {'read':>9} {'writes':>6} {'span read':>21}  file"]
    for r in rows:
        span = f"0x{r['lo']:X}-0x{r['hi']:X}" if r["lo"] is not None else ""
        out.append(f"{r['opens']:>5} {r['stats']:>5} {r['reads']:>6} {size(r['read_bytes']):>9} "
                   f"{r['writes']:>6} {span:>21}  {short(r['path'])}")
    return out
