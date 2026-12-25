"""Tracepoints: log a function's arguments every time it's called, without stopping anything
(like Frida's Interceptor.attach with onEnter).

    with Tracer(x) as t:
        t.attach(t.resolve("default.xex+0x1234"), name="update")
        for hit in t.hits(seconds=5):
            print(hit["name"], hit["args"][:2])

How: the function's first instruction becomes a branch (one atomic 4-byte write) to a small
routine in a code cave. At a function's entry r11 and r12 are scratch (the PowerPC ABI makes
them volatile and not arguments), so the routine needs no stack: it takes a slot in a ring
buffer with lwarx/stwcx., saves r3 there and uses it too, records the time base, lr, r1,
r3-r10 and f1, restores r3, runs the displaced instruction and jumps back. The thread never
stops. The PC polls the ring; hits overwritten before it reads them are counted as dropped.

Limits: function entries only (checked: `mflr r12`, or the word before is blr/bctr/padding);
the routine must be within 32 MB of the function (caves are searched in the function's own
module first, then in nearby modules). Everything lives in RAM: a reboot removes it.
"""
import struct
import time
from typing import Dict, Iterator, List, Optional, Tuple

from .asm import Asm, D, addi, addis, cmplwi, li, lis, lwz, mr, ori, stw
from .diag import where
from .hook import HookError, relocate
from .xbdm import Xbdm, XbdmError

MAGIC = 0x54524331              # 'TRC1'
HDR = 32                        # head, magic, entries, entry size, reserved
ENTRY = 96                      # seq, id, tb, lr, r1, pad, r3..r10 (64-bit), f1
STACK = 6                       # return addresses a --stack routine copies (after f1)
ENTRY_STACK = 128               # ENTRY + STACK words, rounded up
STUB_MAX = 48 * 4
STUB_MAX_STACK = STUB_MAX + 72 * 4
MFLR_R12 = 0x7D8802A6
BLR, BCTR = 0x4E800020, 0x4E800420
LWSYNC = 0x7C2004AC

SCN_EXEC, SCN_WRITE = 0x20000000, 0x80000000


class TraceError(RuntimeError):
    pass


# ---- encodings the routine needs beyond asm.py ----
def lwarx(rt, ra, rb): return (31 << 26) | (rt << 21) | (ra << 16) | (rb << 11) | (20 << 1)
def stwcx_(rs, ra, rb): return (31 << 26) | (rs << 21) | (ra << 16) | (rb << 11) | (150 << 1) | 1
def std(rs, ds, ra): return (62 << 26) | (rs << 21) | (ra << 16) | (ds & 0xFFFC)
def ld(rt, ds, ra): return (58 << 26) | (rt << 21) | (ra << 16) | (ds & 0xFFFC)
def stfd(fs, d, ra): return D(54, fs, ra, d)
def mulli(rt, ra, imm): return D(7, rt, ra, imm)
def mftb(rt): return (31 << 26) | (rt << 21) | (12 << 16) | (8 << 11) | (371 << 1)
def mflr(rt): return (31 << 26) | (rt << 21) | (8 << 16) | (339 << 1)
def ha(v): return ((v >> 16) + (1 if v & 0x8000 else 0)) & 0xFFFF


def subf(rt, ra, rb): return (31 << 26) | (rt << 21) | (ra << 16) | (rb << 11) | (40 << 1)
def andi_(ra, rs, uimm): return (28 << 26) | (rs << 21) | (ra << 16) | (uimm & 0xFFFF)


def build_stub(org: int, block: int, entries: int, tid: int, target: int, displaced: int,
               stack: int = 0) -> bytes:
    """the routine a tracepoint branches to. With stack=N it also copies up to N return
    addresses from the back chain at the moment of the call (r3-r5 and cr0 are used, the
    first two restored; cr0 is volatile across calls). It only follows a chain that moves up
    the stack by less than 64 KB per frame and stays 8-byte aligned, and stops at a zero."""
    entry = ENTRY_STACK if stack else ENTRY
    a = Asm(org)
    a.emit(lis(11, block >> 16), ori(11, 11, block & 0xFFFF))       # r11 = &head
    a.label("claim")
    a.emit(lwarx(12, 0, 11), addi(12, 12, 1), stwcx_(12, 0, 11))
    a.bne(0, "claim")                                               # r12 = seq (1-based)
    base = block + HDR
    a.emit(addi(11, 12, -1),
           (28 << 26) | (11 << 21) | (11 << 16) | (entries - 1),     # andi. r11,r11,N-1
           mulli(11, 11, entry),
           addis(11, 11, ha(base)), addi(11, 11, base & 0xFFFF))    # r11 = &entry
    a.emit(std(3, 24, 11), li(3, 0), stw(3, 0, 11), LWSYNC,        # invalidate the slot
           li(3, tid), stw(3, 4, 11),
           mftb(3), stw(3, 8, 11),
           mflr(3), stw(3, 12, 11),
           stw(1, 16, 11))
    for i, r in enumerate(range(4, 11)):
        a.emit(std(r, 32 + 8 * i, 11))
    a.emit(stfd(1, 88, 11))
    if stack:
        a.emit(li(4, 0))
        for i in range(stack):
            a.emit(stw(4, ENTRY + 4 * i, 11))                       # clear the old frames
        a.emit(mr(3, 1))                                            # r3 = current frame
        for i in range(stack):
            a.emit(lwz(4, 0, 3),                                    # r4 = next frame up
                   andi_(5, 4, 7))
            a.bne(0, "done")                                        # misaligned: stop
            a.emit(subf(5, 3, 4), addi(5, 5, -1), cmplwi(0, 5, 0xFFFF))
            a.bc(4, 0, "done")                                      # not 1..64K up: stop
            a.emit(mr(3, 4), lwz(4, -8, 3),                         # its saved lr
                   stw(4, ENTRY + 4 * i, 11))
        a.label("done")
        a.emit(ld(4, 32, 11), ld(5, 40, 11))
    a.emit(LWSYNC, stw(12, 0, 11),                                  # publish
           ld(3, 24, 11))
    relocate(displaced, target, a)
    a.b(target + 4)
    code = a.link()
    if len(code) > (STUB_MAX_STACK if stack else STUB_MAX):
        raise TraceError("routine too long")
    return code


def is_call(word: int) -> bool:
    """bl / bcl, or bctrl / bclrl (calls through a pointer, as task tables and vtables do)"""
    op = word >> 26
    if not word & 1:
        return False
    if op in (16, 18):
        return True
    return op == 19 and (word >> 1) & 0x3FF in (16, 528)


def reads_scratch(word: int) -> bool:
    """would this instruction read r11/r12 (which the routine changes)? conservative"""
    if word == MFLR_R12:
        return False
    op = word >> 26
    if op in (14, 15) and (word >> 16) & 31 == 0:                    # li / lis
        return False
    if op == 18:                                                     # b / bl
        return False
    fields = {(word >> 21) & 31, (word >> 16) & 31, (word >> 11) & 31}
    return bool(fields & {11, 12})


# ---- finding space ----
def sections(x: Xbdm, base: int) -> List[Tuple[str, int, int, int]]:
    h = x.read_memory(base, 0x1000)
    if h[:2] != b"MZ":
        return []
    pe = struct.unpack("<I", h[0x3C:0x40])[0]
    n = struct.unpack("<H", h[pe + 6:pe + 8])[0]
    sh = pe + 24 + struct.unpack("<H", h[pe + 20:pe + 22])[0]
    out = []
    for i in range(n):
        s = h[sh + 40 * i:sh + 40 * i + 40]
        vs, va = struct.unpack("<II", s[8:16])
        flags = struct.unpack("<I", s[36:40])[0]
        out.append((s[:8].rstrip(b"\0").decode("latin-1"), base + va, vs, flags))
    return out


def tails(x: Xbdm, flag: int) -> List[Tuple[int, int, str]]:
    """(start, end, module) of the unused ends of sections' last pages: from the section's end
    to the page end, or to the next section if it starts in the same page (it often does)"""
    out = []
    for m in x.modules():
        try:
            base = int(m["base"], 0)
        except (KeyError, ValueError):
            continue
        secs = sections(x, base)
        for name, va, size, flags in secs:
            if not flags & flag or not size:
                continue
            start = (va + size + 0x1F) // 0x20 * 0x20
            end = (va + size + 0xFFF) // 0x1000 * 0x1000
            for _n, va2, _s, _f in secs:
                if va + size <= va2 < end:
                    end = va2 // 0x20 * 0x20
            if end > start:
                out.append((start, end, m.get("name", "?")))
    return out


def zero_run(x: Xbdm, start: int, end: int, need: int, from_end: bool = False) -> Optional[int]:
    data = x.read_memory(start, end - start)
    offs = range(len(data) - need, -1, -16) if from_end else range(0, len(data) - need + 1, 16)
    for o in offs:
        o -= o % 16
        lo, hi = max(0, o - 16), min(len(data), o + need + 16)    # keep a 16-byte gap
        if data[lo:hi] == bytes(hi - lo):
            return start + o
    return None


# ---- the tracer ----
class Tracer:
    def __init__(self, x: Xbdm, entries: int = 32, symbols=None, stack: bool = False):
        self.x = x
        self.stack_depth = STACK if stack else 0   # routines copy return addresses (--stack)
        self.entry = ENTRY_STACK if stack else ENTRY
        self.stub_max = STUB_MAX_STACK if stack else STUB_MAX
        self.symbols = symbols                     # xbdsm.symbols.Symbols for the game, or None
        self.entries = entries
        self.block: Optional[int] = None
        self.points: Dict[int, Dict] = {}          # id -> {addr, name, orig, stub}
        self.seen = 0
        self.dropped = 0
        self.mods = x.modules()
        self._exec_ranges: Optional[List[Tuple[int, int]]] = None

    # resolving addresses
    def resolve(self, spec: str) -> int:
        """0x82001234, default.xex+0x1234, or a symbol name (SioDevice_Update, NAME+0x10)"""
        spec = spec.strip()
        try:
            return int(spec, 0)
        except ValueError:
            pass
        if "+" in spec:
            name, off = spec.split("+", 1)
            for m in self.mods:
                if m.get("name", "").lower() == name.lower():
                    return int(m["base"], 0) + int(off, 0)
        if self.symbols is not None:
            a = self.symbols.address_of(spec)
            if a is not None:
                return a
            raise TraceError("no such module or symbol")
        raise TraceError("no such module, and no symbol file for this game")

    def where(self, addr: int) -> str:
        """a symbol name when there is one (SioDevice_Update+0x10), else module+offset"""
        if self.symbols is not None:
            n = self.symbols.name_at(addr)
            if n:
                return n
        return where(addr, self.mods)

    def find_thunks(self, target: int, module: str = "default.xex") -> List[int]:
        """a module's import thunks that jump to target (lis r11; ori r11; mtctr r11; bctr)"""
        pats = [struct.pack(">IIII", 0x3D600000 | (target >> 16), 0x616B0000 | (target & 0xFFFF),
                            0x7D6903A6, BCTR),                                   # lis; ori
                struct.pack(">IIII", 0x3D600000 | ha(target), 0x396B0000 | (target & 0xFFFF),
                            0x7D6903A6, BCTR)]                                   # lis; addi
        out = []
        for m in self.mods:
            if m.get("name", "").lower() != module.lower():
                continue
            for name, va, size, flags in sections(self.x, int(m["base"], 0)):
                if not flags & SCN_EXEC:
                    continue
                for off in range(0, size, 0x10000):
                    n = min(0x10000 + 12, size - off)
                    d = self.x.read_memory(va + off, n)
                    for pat in pats:
                        i = d.find(pat)
                        while i >= 0:
                            if i % 4 == 0 and va + off + i not in out:
                                out.append(va + off + i)
                            i = d.find(pat, i + 4)
        return out

    # installing
    def _writable(self, at: int, n: int) -> bool:
        """unmapped memory reads back as zeros, so test it: write the zeros that are there"""
        try:
            self.x.write_memory(at, bytes(n))
            return True
        except XbdmError:
            return False

    def _alloc_block(self):
        """the ring: as many entries as fit (up to the requested number), the game first"""
        cands = sorted(tails(self.x, SCN_WRITE), key=lambda t: (t[2].lower() != "default.xex",
                                                                 t[2].lower() != "xbdm.xex"))
        n = self.entries
        while n >= 8:
            need = HDR + n * self.entry
            for start, end, mod in cands:
                if end - start < need:
                    continue
                at = zero_run(self.x, start, end, need, from_end=True)
                if at is not None and self._writable(at, need):
                    self.block, self.entries = at, n
                    self.x.write_memory(at, struct.pack(">IIII", 0, MAGIC, n, self.entry))
                    return
            n //= 2
        raise TraceError(f"no free writable space for a ring of 8 entries ({HDR + 8 * self.entry} bytes)")

    def _alloc_stub(self, target: int) -> int:
        def module_of(addr):
            for m in self.mods:
                b, s = int(m["base"], 0), int(m["size"], 0)
                if b <= addr < b + s:
                    return m.get("name", "")
            return ""
        own = module_of(target)
        for start, end, mod in sorted(tails(self.x, SCN_EXEC), key=lambda t: t[2] != own):
            if mod.lower() == "xboxkrnl.exe":
                continue
            if abs(start - target) >= 0x1FFFFF0 or abs(end - target) >= 0x1FFFFF0:
                continue
            at = zero_run(self.x, start, end, self.stub_max, from_end=True)
            if at is not None and self._writable(at, self.stub_max):
                return at
        raise TraceError(f"no free code space within 32 MB of {target:08X}")

    def attach(self, addr: int, name: Optional[str] = None) -> int:
        if addr % 4:
            raise TraceError(f"{addr:08X} isn't word-aligned")
        prev, word = struct.unpack(">II", self.x.read_memory(addr - 4, 8))
        if any(p["addr"] == addr for p in self.points.values()):
            raise TraceError(f"{addr:08X} is already traced")
        if word != MFLR_R12 and prev not in (BLR, BCTR, 0):
            raise TraceError(f"{self.where(addr)} doesn't look like a function start "
                             f"(first instruction {word:08X}, word before {prev:08X})")
        if (word >> 26) == 16:
            raise TraceError(f"{self.where(addr)} starts with a conditional branch")
        if reads_scratch(word):
            raise TraceError(f"{self.where(addr)}'s first instruction ({word:08X}) uses r11/r12")
        if self.block is None:
            self._alloc_block()
        tid = len(self.points) + 1
        stub = self._alloc_stub(addr)
        try:
            code = build_stub(stub, self.block, self.entries, tid, addr, word, stack=self.stack_depth)
        except HookError as e:
            raise TraceError(str(e))
        self.x.write_memory(stub, code)
        if self.x.read_memory(stub, len(code)) != code:
            raise TraceError("routine didn't write correctly")
        disp = stub - addr
        self.x.write_memory(addr, struct.pack(">I", (18 << 26) | (disp & 0x3FFFFFC)))   # b stub
        self.points[tid] = {"addr": addr, "name": name or self.where(addr), "orig": word,
                            "stub": stub, "size": len(code), "hits": 0}
        return tid

    def detach(self, tid: int):
        p = self.points.pop(tid)
        self.x.write_memory(p["addr"], struct.pack(">I", p["orig"]))
        time.sleep(0.2)                                    # let any thread inside finish
        self.x.write_memory(p["stub"], bytes(p["size"]))

    def detach_all(self):
        for tid in list(self.points):
            try:
                self.detach(tid)
            except Exception:
                pass
        if self.block is not None:
            time.sleep(0.1)
            self.x.write_memory(self.block, bytes(HDR + self.entries * self.entry))
            self.block = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.detach_all()

    # reading
    def poll(self) -> List[Dict]:
        raw = self.x.read_memory(self.block, HDR + self.entries * self.entry)
        head = struct.unpack(">I", raw[:4])[0]
        out = []
        first = max(self.seen + 1, head - self.entries + 1)
        self.dropped += max(0, first - (self.seen + 1))
        for seq in range(first, head + 1):
            o = HDR + ((seq - 1) % self.entries) * self.entry
            e = raw[o:o + self.entry]
            s, tid, tb, lr, r1 = struct.unpack(">IIIII", e[:20])
            if s != seq:                       # being written, or already overwritten
                if s > seq:
                    self.dropped += 1
                    continue
                head = seq - 1                 # not published yet: read it next time
                break
            args = [struct.unpack(">Q", e[24 + 8 * i:32 + 8 * i])[0] for i in range(8)]
            f1 = struct.unpack(">d", e[88:96])[0]
            frames = []
            for k in range(self.stack_depth):                 # copied by the routine at the call
                (w,) = struct.unpack(">I", e[ENTRY + 4 * k:ENTRY + 4 * k + 4])
                if not w:
                    break
                frames.append(w)
            p = self.points.get(tid, {})
            if p:
                p["hits"] += 1
            out.append({"seq": seq, "id": tid, "name": p.get("name", f"#{tid}"), "tb": tb,
                        "lr": lr, "caller": self.where(lr - 4) if lr else "?", "sp": r1,
                        "args": args, "f1": f1, "frames": frames})
        self.seen = max(self.seen, head)
        return out

    def _exec(self, addr: int) -> bool:
        """is addr inside a loaded module's executable section?"""
        if self._exec_ranges is None:
            self._exec_ranges = []
            for m in self.mods:
                try:
                    base = int(m["base"], 0)
                except (KeyError, ValueError):
                    continue
                self._exec_ranges += [(va, va + size) for _n, va, size, flags in sections(self.x, base)
                                      if flags & SCN_EXEC]
        return any(lo <= addr < hi for lo, hi in self._exec_ranges)

    def stack(self, hit: Dict) -> List[int]:
        """return addresses from a hit outward: its lr, then the callers' saved lrs that the
        routine copied at the moment of the call (Tracer(stack=True) only). A frame that
        isn't a return right after a call ends the list rather than show a wrong one."""
        out = [hit["lr"]] if hit.get("lr") else []
        for ret in hit.get("frames", []):
            try:
                if ret & 3 or not self._exec(ret) or \
                        not is_call(struct.unpack(">I", self.x.read_memory(ret - 4, 4))[0]):
                    break
            except XbdmError:
                break
            out.append(ret)
        return out

    def hits(self, seconds: Optional[float] = None, interval: float = 0.05) -> Iterator[Dict]:
        end = None if seconds is None else time.time() + seconds
        while end is None or time.time() < end:
            yield from self.poll()
            time.sleep(interval)
        yield from self.poll()
