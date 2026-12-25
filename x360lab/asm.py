"""A small PowerPC assembler for code caves: the encodings the patches need, labels,
branches with fixups, lis/addi address loads and inline strings."""
import struct


def D(op, rt, ra, imm): return (op << 26) | (rt << 21) | (ra << 16) | (imm & 0xFFFF)
def lbz(rt, d, ra): return D(34, rt, ra, d)
def lhz(rt, d, ra): return D(40, rt, ra, d)
def lwz(rt, d, ra): return D(32, rt, ra, d)
def stb(rs, d, ra): return D(38, rs, ra, d)
def sth(rs, d, ra): return D(44, rs, ra, d)
def stw(rs, d, ra): return D(36, rs, ra, d)
def stwu(rs, d, ra): return D(37, rs, ra, d)
def addi(rt, ra, imm): return D(14, rt, ra, imm)
def addis(rt, ra, imm): return D(15, rt, ra, imm)
def li(rt, imm): return addi(rt, 0, imm)
def lis(rt, imm): return addis(rt, 0, imm)
def mulli(rt, ra, imm): return D(7, rt, ra, imm)
def ori(ra, rs, imm): return D(24, rs, ra, imm)
def andi_(ra, rs, uimm): return D(28, rs, ra, uimm)
def oris_(ra, rs, imm): return D(25, rs, ra, imm)
def cmpwi(cr, ra, simm): return (11 << 26) | (cr << 23) | (ra << 16) | (simm & 0xFFFF)
def cmplwi(cr, ra, uimm): return (10 << 26) | (cr << 23) | (ra << 16) | (uimm & 0xFFFF)
def cmpw(cr, ra, rb): return (31 << 26) | (cr << 23) | (ra << 16) | (rb << 11) | (0 << 1)
def cmplw(cr, ra, rb): return (31 << 26) | (cr << 23) | (ra << 16) | (rb << 11) | (32 << 1)
def OR(ra, rs, rb): return (31 << 26) | (rs << 21) | (ra << 16) | (rb << 11) | (444 << 1)
def mr(ra, rs): return OR(ra, rs, rs)
def rlwinm(ra, rs, sh, mb, me): return (21 << 26) | (rs << 21) | (ra << 16) | (sh << 11) | (mb << 6) | (me << 1)
def slwi(ra, rs, n): return rlwinm(ra, rs, n, 0, 31 - n)
def srwi(ra, rs, n): return rlwinm(ra, rs, 32 - n, n, 31)
def clrlwi(ra, rs, n): return rlwinm(ra, rs, 0, n, 31)
MFLR_R0 = 0x7C0802A6
MTLR_R0 = 0x7C0803A6
BLR = 0x4E800020
NOP = 0x60000000


class Asm:
    def __init__(self, org: int):
        self.org, self.code, self.labels, self.fix = org, [], {}, []

    @property
    def pc(self): return self.org + 4 * len(self.code)
    def label(self, n): self.labels[n] = self.pc
    def emit(self, *ws):
        for w in ws:
            self.code.append(w)
    def b(self, t): self.fix.append((len(self.code), "b", t, None)); self.code.append(0)
    def bl(self, t): self.fix.append((len(self.code), "bl", t, None)); self.code.append(0)
    def bc(self, bo, bi, t): self.fix.append((len(self.code), "bc", t, (bo, bi))); self.code.append(0)
    def beq(self, cr, t): self.bc(12, 4 * cr + 2, t)
    def bne(self, cr, t): self.bc(4, 4 * cr + 2, t)
    def blt(self, cr, t): self.bc(12, 4 * cr + 0, t)
    def bge(self, cr, t): self.bc(4, 4 * cr + 0, t)
    def bgt(self, cr, t): self.bc(12, 4 * cr + 1, t)
    def ble(self, cr, t): self.bc(4, 4 * cr + 1, t)

    def la(self, rt, lbl):
        """lis rt,hi ; addi rt,rt,lo for a label's (or an address's) value"""
        self.fix.append((len(self.code), "hi", lbl, rt)); self.code.append(0)
        self.fix.append((len(self.code), "lo", lbl, rt)); self.code.append(0)

    def data(self, lbl, s: str):
        """NUL-terminated string, word aligned"""
        self.label(lbl)
        raw = s.encode() + b"\0"
        raw += b"\0" * (-len(raw) % 4)
        for i in range(0, len(raw), 4):
            self.code.append(struct.unpack(">I", raw[i:i + 4])[0])

    def link(self) -> bytes:
        for i, kind, tgt, extra in self.fix:
            if isinstance(tgt, str):
                if tgt not in self.labels:
                    raise KeyError(f"undefined label {tgt}")
                t = self.labels[tgt]
            else:
                t = tgt
            disp = t - (self.org + 4 * i)
            if kind in ("b", "bl"):
                if not -0x2000000 <= disp < 0x2000000:
                    raise ValueError(f"branch to {t:08X} out of range")
                self.code[i] = (18 << 26) | (disp & 0x3FFFFFC) | (1 if kind == "bl" else 0)
            elif kind == "hi":
                self.code[i] = addis(extra, 0, (t + 0x8000) >> 16)
            elif kind == "lo":
                self.code[i] = addi(extra, extra, t & 0xFFFF)
            else:
                if not -0x8000 <= disp < 0x8000:
                    raise ValueError(f"conditional branch to {t:08X} out of range")
                bo, bi = extra
                self.code[i] = (16 << 26) | (bo << 21) | (bi << 16) | (disp & 0xFFFC)
        return b"".join(struct.pack(">I", w) for w in self.code)


def branch(src: int, dst: int) -> bytes:
    a = Asm(src)
    a.b(dst)
    return a.link()


def disasm(code: bytes, addr: int) -> str:
    """needs capstone (optional)"""
    try:
        from capstone import CS_ARCH_PPC, CS_MODE_32, CS_MODE_BIG_ENDIAN, Cs
    except ImportError:
        return "(pip install capstone to disassemble)"
    md = Cs(CS_ARCH_PPC, CS_MODE_32 | CS_MODE_BIG_ENDIAN)
    return "\n".join(f"{i.address:08x}  {i.mnemonic} {i.op_str}" for i in md.disasm(code, addr))
