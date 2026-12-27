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

from .asm import Asm, D, addi, addis, cmplwi, lhz, li, lis, lwz, mr, ori, stw
from .diag import is_call, where
from .hook import HookError, relocate
from .xbdm import Xbdm, XbdmError

MAGIC = 0x54524331              # 'TRC1'
HDR = 32                        # head, magic, entries, entry size, reserved
ENTRY = 96                      # seq, id, tb, lr, r1, pad, r3..r10 (64-bit), f1
STACK = 6                       # return addresses a --stack routine copies (after f1)
ENTRY_STACK = 128               # ENTRY + STACK words, rounded up
STUB_MAX = 48 * 4
STUB_MAX_STACK = STUB_MAX + 72 * 4
CAPTURE = 116                   # a capture: u32 bytes copied, then up to 112 bytes (16 slots fit in 3.5 KB)
CAPTURE_CODE = 40 * 4           # extra routine length for a capture
MFLR_R12 = 0x7D8802A6
BLR, BCTR = 0x4E800020, 0x4E800420
LWSYNC = 0x7C2004AC

SCN_EXEC, SCN_WRITE = 0x20000000, 0x80000000
PERSISTENT = ("xbdm.xex", "xam.xex", "xboxkrnl.exe")   # stay loaded when a game starts or quits
# kernel functions a tracepoint must not sit on: memory management, interrupts, scheduling and
# locks run where the routine can't (fault handling, raised IRQL, inside xbdm's own memory
# access). A tracepoint on MmIsAddressValid froze the console (2026-12-25).
KERNEL_UNSAFE = ("Mm", "Ki", "Kf", "Ke", "Hal", "Hv", "Vd", "Ex", "Ob", "Io", "Rtl", "Dbg")


def kernel_traceable(name: str) -> bool:
    """may a tracepoint go on the kernel's own copy of this function? (the game's calls to it,
    through its import thunks, are another matter: those run in the game's threads)"""
    return not name.startswith(KERNEL_UNSAFE)


# kernel functions where the user has agreed to tracepoints at return points (--after), by
# kernel build (xboxkrnl.exe timestamp): (start, end, name). Each runs in the thread that asked
# for it, at normal priority, like the Nt* file calls. Added 2026-12-27 with the user's OK, to
# find why the loader refuses an image: the title loader chain of kernel 17559.
KERNEL_AFTER_OK = {
    "5DAA916B": [
        (0x8007D7E0, 0x8007D858, "XexLoadExecutable"),
        (0x8007D6E8, 0x8007D7C0, "FUN_8007d6e8 (called by XexLoadExecutable)"),
        (0x8007D528, 0x8007D6E4, "FUN_8007d528"),
        (0x8007CED0, 0x8007D0E4, "FUN_8007ced0"),
        (0x8007C4F0, 0x8007CECC, "FUN_8007c4f0 (reads the image)"),
        (0x8007E780, 0x8007EA80, "FUN_8007e780"),
    ],
}

# NTSTATUS values worth a name in a trace
NTSTATUS = {
    0x00000000: "STATUS_SUCCESS", 0xC0000001: "STATUS_UNSUCCESSFUL",
    0xC0000005: "STATUS_ACCESS_VIOLATION", 0xC000000D: "STATUS_INVALID_PARAMETER",
    0xC0000017: "STATUS_NO_MEMORY", 0xC0000018: "STATUS_CONFLICTING_ADDRESSES",
    0xC0000022: "STATUS_ACCESS_DENIED", 0xC0000034: "STATUS_OBJECT_NAME_NOT_FOUND",
    0xC0000035: "STATUS_OBJECT_NAME_COLLISION", 0xC0000039: "STATUS_OBJECT_PATH_INVALID",
    0xC000003A: "STATUS_OBJECT_PATH_NOT_FOUND", 0xC000007B: "STATUS_INVALID_IMAGE_FORMAT",
    0xC000009A: "STATUS_INSUFFICIENT_RESOURCES", 0xC00000E5: "STATUS_INTERNAL_ERROR",
    0xC0000102: "STATUS_FILE_CORRUPT_ERROR", 0xC0000135: "STATUS_DLL_NOT_FOUND",
    0xC0000138: "STATUS_ORDINAL_NOT_FOUND", 0xC0000139: "STATUS_ENTRYPOINT_NOT_FOUND",
    0xC0000142: "STATUS_DLL_INIT_FAILED", 0xC0000221: "STATUS_IMAGE_CHECKSUM_MISMATCH",
    0xC0000428: "STATUS_INVALID_IMAGE_HASH", 0xC0000244: "STATUS_AUDIT_FAILED",
}


def status_name(v: int) -> str:
    v &= 0xFFFFFFFF
    return NTSTATUS.get(v, "error" if v & 0x80000000 else "ok")


def kernel_after_ok(timestamp: str, addr: int) -> Optional[str]:
    """the agreed kernel function holding addr (a return-point tracepoint), or None"""
    for lo, hi, name in KERNEL_AFTER_OK.get(timestamp.upper(), []):
        if lo <= addr < hi:
            return name
    return None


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
def lbzu(rt, d, ra): return D(35, rt, ra, d)
def stbu(rs, d, ra): return D(39, rs, ra, d)
def mtctr(rs): return (31 << 26) | (rs << 21) | (9 << 16) | (467 << 1)
def srwi(ra, rs, n): return (21 << 26) | (rs << 21) | (ra << 16) | ((32 - n) << 11) | (n << 6) | (31 << 1)


def entry_size(stack: bool, capture: bool) -> int:
    return ENTRY + (ENTRY_STACK - ENTRY if stack else 0) + (CAPTURE if capture else 0)


def c_string(data: bytes) -> str:
    """captured bytes as text: up to the first NUL, non-printable bytes as \\xNN"""
    raw = data.split(b"\0", 1)[0]
    return "".join(chr(b) if 32 <= b < 127 else f"\\x{b:02X}" for b in raw)


def check_capture(spec) -> Tuple:
    """("ansi", reg, off): reg (r3-r10) points to a struct whose word at +off points to an
    ANSI_STRING {u16 length, u16 max, char *buffer} (off None: reg points to the ANSI_STRING
    itself), as NtCreateFile's OBJECT_ATTRIBUTES does at +4; the string is copied.
    ("mem", reg, n): the n bytes reg points to are copied (NtReadFile's byte offset)."""
    kind, reg, x = spec
    if kind not in ("ansi", "mem") or not 3 <= reg <= 10:
        raise TraceError(f"bad capture {spec!r}")
    if kind == "mem" and not 0 < x <= CAPTURE - 4:
        raise TraceError(f"capture of {x} bytes (at most {CAPTURE - 4})")
    if kind == "ansi" and x is not None and not 0 <= x < 0x8000:
        raise TraceError(f"bad struct offset {x}")
    return kind, reg, x


def build_stub(org: int, block: int, entries: int, tid: int, target: int, displaced: int,
               stack: int = 0, capture=None, capture_room: bool = False) -> bytes:
    """the routine a tracepoint branches to. With stack=N it also copies up to N return
    addresses from the back chain at the moment of the call (r3-r5 and cr0 are used, the
    first two restored; cr0 is volatile across calls). It only follows a chain that moves up
    the stack by less than 64 KB per frame and stays 8-byte aligned, and stops at a zero.
    With capture (see check_capture) it copies data an argument points to, at the call, into
    the slot's capture area (r3-r5, cr0 and ctr: all volatile at a function's entry). Each
    pointer it follows must be 0x10000 or above (null and small values are skipped; anything
    else the function itself reads a moment later), and at most CAPTURE - 4 (112) bytes are
    copied."""
    entry = entry_size(bool(stack), bool(capture) or capture_room)
    cap = ENTRY + (ENTRY_STACK - ENTRY if stack else 0)          # capture area offset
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
    if capture or capture_room:
        a.emit(li(4, 0), stw(4, cap, 11))                           # nothing captured yet
    if capture:
        kind, reg, x = check_capture(capture)

        def valid(r):                                               # r >= 0x10000, or skip
            a.emit(srwi(4, r, 16), cmplwi(0, 4, 0))
            a.beq(0, "cdone")

        a.emit(lwz(3, 24 + 8 * (reg - 3) + 4, 11))                  # the argument (low word)
        valid(3)
        if kind == "ansi":
            if x is not None:
                a.emit(lwz(3, x, 3))                                # -> ANSI_STRING
                valid(3)
            a.emit(lhz(5, 0, 3), lwz(3, 4, 3))                      # r5 = length, r3 = buffer
            valid(3)
            a.emit(cmplwi(0, 5, CAPTURE - 4))
            a.ble(0, "clen")
            a.emit(li(5, CAPTURE - 4))
            a.label("clen")
            a.emit(cmplwi(0, 5, 0))
            a.beq(0, "cdone")
        else:
            a.emit(li(5, x))
        a.emit(stw(5, cap, 11), mtctr(5),
               addi(5, 11, cap + 3), addi(3, 3, -1))
        a.label("copy")
        a.emit(lbzu(4, 1, 3), stbu(4, 1, 5))
        a.bc(16, 0, "copy")                                         # bdnz
        a.label("cdone")
    if stack or capture:
        a.emit(ld(4, 32, 11), ld(5, 40, 11))
    a.emit(LWSYNC, stw(12, 0, 11),                                  # publish
           ld(3, 24, 11))
    relocate(displaced, target, a)
    a.b(target + 4)
    code = a.link()
    if len(code) > (STUB_MAX_STACK if stack else STUB_MAX) + (CAPTURE_CODE if capture else 0):
        raise TraceError("routine too long")
    return code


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
    def __init__(self, x: Xbdm, entries: int = 32, symbols=None, stack: bool = False,
                 capture: bool = False, persistent: bool = False,
                 block: Optional[Tuple[int, int]] = None):
        """persistent: the ring and routines go only in modules that stay loaded when a game
        starts or quits (xbdm, xam, the kernel), so tracepoints on kernel functions keep
        working across a launch (set them in Aurora, then start the game)"""
        self.x = x
        self.persistent = persistent
        self.given_block = block                   # (address, size[, zeroed]) for the ring
        self.stack_depth = STACK if stack else 0   # routines copy return addresses (--stack)
        self.capture = capture                     # slots have room for attach(capture=...)
        self.entry = entry_size(stack, capture)
        self.cap_off = ENTRY + (ENTRY_STACK - ENTRY if stack else 0)
        self.stub_max = (STUB_MAX_STACK if stack else STUB_MAX) + (CAPTURE_CODE if capture else 0)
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

    def module_of(self, addr: int) -> str:
        """the module holding addr ('default.xex'), or '?'"""
        w = where(addr, self.mods)
        return w.split("+")[0] if "+0x" in w else "?"

    @staticmethod
    def thunk_target(d: bytes) -> Optional[int]:
        """where an import thunk (lis r11; ori/addi r11; mtctr r11; bctr) jumps, or None"""
        if len(d) < 16:
            return None
        w0, w1, w2, w3 = struct.unpack(">IIII", d[:16])
        if w0 & 0xFFFF0000 != 0x3D600000 or w2 != 0x7D6903A6 or w3 != BCTR:
            return None
        hi = (w0 & 0xFFFF) << 16
        if w1 & 0xFFFF0000 == 0x616B0000:                                 # ori
            return hi | (w1 & 0xFFFF)
        if w1 & 0xFFFF0000 == 0x396B0000:                                 # addi
            lo = w1 & 0xFFFF
            return (hi + (lo - 0x10000 if lo & 0x8000 else lo)) & 0xFFFFFFFF
        return None

    def _thunk_map(self, module: str) -> Dict[int, List[int]]:
        """every import thunk in a module's code, by target: one pass over its code"""
        cache = self.__dict__.setdefault("_thunks", {})
        if module.lower() in cache:
            return cache[module.lower()]
        found: Dict[int, List[int]] = {}
        mtctr_bctr = struct.pack(">II", 0x7D6903A6, BCTR)
        for m in self.mods:
            if m.get("name", "").lower() != module.lower():
                continue
            for name, va, size, flags in sections(self.x, int(m["base"], 0)):
                if not flags & SCN_EXEC:
                    continue
                for off in range(0, size, 0x40000):
                    n = min(0x40000 + 12, size - off)
                    d = self.x.read_memory(va + off, n)
                    i = d.find(mtctr_bctr)
                    while i >= 0:
                        at = i - 8
                        if at >= 0 and at % 4 == 0:
                            tgt = self.thunk_target(d[at:at + 16])
                            addr = va + off + at
                            if tgt is not None and addr not in found.get(tgt, []):
                                found.setdefault(tgt, []).append(addr)
                        i = d.find(mtctr_bctr, i + 4)
        cache[module.lower()] = found
        return found

    def find_thunks(self, target: int, module: str = "default.xex",
                    name: Optional[str] = None) -> List[int]:
        """a module's import thunks that jump to target. With the export's name and a symbol
        file listing the game's import thunk for it, that one is checked and used (no scan)"""
        game = getattr(self.symbols, "game", self.symbols)
        if name and game is not None and module.lower() == "default.xex":
            e = game.entry(name) if hasattr(game, "entry") else None
            at = game.address_of(name) if e and e.get("source") == "import" else None
            if at is not None:
                try:
                    if self.thunk_target(self.x.read_memory(at, 16)) == target:
                        return [at]
                except XbdmError:
                    pass
        return list(self._thunk_map(module).get(target, []))

    # installing
    def _writable(self, at: int, n: int) -> bool:
        """unmapped memory reads back as zeros, so test it: write the zeros that are there"""
        try:
            self.x.write_memory(at, bytes(n))
            return True
        except XbdmError:
            return False

    def _tails(self, flag: int):
        """tails() once per tracer: module layouts don't change while it runs (whether a cave
        is still free is read fresh each time by zero_run)"""
        cache = self.__dict__.setdefault("_tail_cache", {})
        if flag not in cache:
            cache[flag] = tails(self.x, flag)
        return cache[flag]

    def _alloc_block(self):
        """the ring: as many entries as fit (up to the requested number), the game first"""
        if self.given_block:                       # e.g. from kalloc.allocate
            at, size = self.given_block[:2]
            zeroed = len(self.given_block) > 2 and self.given_block[2]   # cleared already
            n = self.entries
            while n >= 8 and HDR + n * self.entry > size:
                n //= 2
            if n < 8:
                raise TraceError(f"the given block ({size} bytes) can't hold 8 entries")
            self.block, self.entries = at, n
            if not zeroed:
                self.x.write_memory(at, bytes(HDR + n * self.entry))  # pool memory isn't zeroed
            self.x.write_memory(at, struct.pack(">IIII", 0, MAGIC, n, self.entry))
            return
        if self.persistent:
            cands = sorted((t for t in self._tails(SCN_WRITE) if t[2].lower() in PERSISTENT),
                           key=lambda t: PERSISTENT.index(t[2].lower()))
        else:
            cands = sorted(self._tails(SCN_WRITE), key=lambda t: (t[2].lower() != "default.xex",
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
        for start, end, mod in sorted(self._tails(SCN_EXEC), key=lambda t: t[2] != own):
            if self.persistent:
                if mod.lower() not in PERSISTENT:
                    continue
            elif mod.lower() == "xboxkrnl.exe":
                continue
            if abs(start - target) >= 0x1FFFFF0 or abs(end - target) >= 0x1FFFFF0:
                continue
            at = zero_run(self.x, start, end, self.stub_max, from_end=True)
            if at is not None and self._writable(at, self.stub_max):
                return at
        raise TraceError(f"no free code space within 32 MB of {target:08X}")

    def attach(self, addr: int, name: Optional[str] = None, capture=None,
               after_call: bool = False) -> int:
        """trace the function at addr; capture: copy data an argument points to at each call
        (see check_capture; needs Tracer(capture=True)). after_call: addr is the instruction
        right after a `bl`, so r3 (args[0] in a hit) is what that call returned"""
        if capture is not None:
            if not self.capture:
                raise TraceError("capture needs Tracer(capture=True)")
            capture = check_capture(capture)
        if addr % 4:
            raise TraceError(f"{addr:08X} isn't word-aligned")
        prev, word = struct.unpack(">II", self.x.read_memory(addr - 4, 8))
        if any(p["addr"] == addr for p in self.points.values()):
            raise TraceError(f"{addr:08X} is already traced")
        if after_call:
            if prev >> 26 != 18 or prev & 3 != 1:
                raise TraceError(f"{self.where(addr)}: the instruction before isn't a call (bl)")
            if word >> 26 in (18, 19):
                raise TraceError(f"{self.where(addr)} is a branch ({word:08X})")
        elif word != MFLR_R12 and prev not in (BLR, BCTR, 0):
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
            code = build_stub(stub, self.block, self.entries, tid, addr, word, stack=self.stack_depth,
                              capture=capture, capture_room=self.capture)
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
            n = HDR if self.given_block else HDR + self.entries * self.entry   # ours: header only
            self.x.write_memory(self.block, bytes(n))
            self.block = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.detach_all()

    # reading
    def _read_ring(self, head: int) -> bytes:
        """the ring as poll needs it: only the slots from the next unread one to head are read
        (one or two reads); the rest stays zero, which poll never looks at"""
        size = HDR + self.entries * self.entry
        first = max(self.seen + 1, head - self.entries + 1)
        if head < first:
            return bytes(size)
        raw = bytearray(size)
        a, b = (first - 1) % self.entries, (head - 1) % self.entries
        if head - first + 1 >= self.entries:
            spans = [(0, self.entries - 1)]
        elif a <= b:
            spans = [(a, b)]
        else:                                                  # wraps past the last slot
            spans = [(a, self.entries - 1), (0, b)]
        for lo, hi in spans:
            o = HDR + lo * self.entry
            n = (hi - lo + 1) * self.entry
            raw[o:o + n] = self.x.read_memory(self.block + o, n)
        return bytes(raw)

    def poll(self) -> List[Dict]:
        (head,) = struct.unpack(">I", self.x.read_memory(self.block, 4))
        raw = self._read_ring(head)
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
            data = None
            if self.capture:
                (n,) = struct.unpack(">I", e[self.cap_off:self.cap_off + 4])
                if 0 < n <= CAPTURE - 4:
                    data = e[self.cap_off + 4:self.cap_off + 4 + n]
            p = self.points.get(tid, {})
            if p:
                p["hits"] += 1
            out.append({"seq": seq, "id": tid, "name": p.get("name", f"#{tid}"), "tb": tb,
                        "lr": lr, "caller": self.where(lr - 4) if lr else "?", "sp": r1,
                        "args": args, "f1": f1, "frames": frames, "data": data})
        self.seen = max(self.seen, head)
        return out

    def refresh_modules(self):
        """reread the module list (after a game starts or quits: where() names its code)"""
        self.mods = self.x.modules()
        self._exec_ranges = None
        self.__dict__.pop("_ret_ok", None)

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
        cache = self.__dict__.setdefault("_ret_ok", {})        # code doesn't change: ask once
        for ret in hit.get("frames", []):
            ok = cache.get(ret)
            if ok is None:
                try:
                    ok = not (ret & 3) and self._exec(ret) and \
                        is_call(struct.unpack(">I", self.x.read_memory(ret - 4, 4))[0])
                except XbdmError:
                    break                                       # not cached: may work next time
                cache[ret] = ok
            if not ok:
                break
            out.append(ret)
        return out

    def record(self, hit: Dict, with_stack: bool = False) -> Dict:
        """a hit as one JSON-ready record (what `remote trace --save` writes, one per line)"""
        rec = {"t": hit["tb"], "name": hit["name"], "caller": hit["caller"], "lr": hit["lr"],
               "sp": hit["sp"], "args": list(hit["args"]), "f1": hit["f1"]}
        if hit.get("lr"):
            rec["module"] = self.module_of(hit["lr"] - 4)
        if with_stack:
            rets = self.stack(hit)
            rec["stack"] = [r - 4 for r in rets]
            rec["stack_names"] = [self.where(r - 4) for r in rets]
            rec["stack_modules"] = [self.module_of(r - 4) for r in rets]
        if hit.get("data"):
            rec["data"] = hit["data"].hex()
            rec["text"] = c_string(hit["data"])
        return rec

    def hits(self, seconds: Optional[float] = None, interval: float = 0.05) -> Iterator[Dict]:
        end = None if seconds is None else time.time() + seconds
        while end is None or time.time() < end:
            yield from self.poll()
            time.sleep(interval)
        yield from self.poll()
