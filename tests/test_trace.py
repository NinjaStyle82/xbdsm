"""Tracepoints, against a fake console memory (no console needed)."""
import struct
import unittest

from xbdsm import trace

GAME = 0x82000000
TEXT_VA, TEXT_SIZE = 0x10000, 0x7C00            # .text ends at 0x82017C00
DATA_VA, DATA_SIZE = 0x30000, 0x0400            # .data ends at 0x82030400
BINK_VA = 0x17E00                               # shares .text's last page
FUNC = GAME + 0x12000
MFLR = 0x7D8802A6
THUNK_TARGET = 0x816F14E8


def pe(sections):
    h = bytearray(0x1000)
    h[:2] = b"MZ"
    h[0x3C:0x40] = struct.pack("<I", 0x80)
    h[0x80:0x84] = b"PE\0\0"
    h[0x86:0x88] = struct.pack("<H", len(sections))
    h[0x94:0x96] = struct.pack("<H", 0xE0)
    o = 0x80 + 24 + 0xE0
    for name, va, size, flags in sections:
        h[o:o + 8] = name.ljust(8, b"\0")
        h[o + 8:o + 16] = struct.pack("<II", size, va)
        h[o + 36:o + 40] = struct.pack("<I", flags)
        o += 40
    return bytes(h)


class FakeXbdm:
    def __init__(self):
        self.mem = {}
        self.put(GAME, pe([(b".text", TEXT_VA, TEXT_SIZE, trace.SCN_EXEC),
                           (b".data", DATA_VA, DATA_SIZE, trace.SCN_WRITE),
                           (b"BINK", BINK_VA, 0x10, trace.SCN_EXEC),
                           (b"XDATA", 0x40000, 0x100, trace.SCN_WRITE)]))
        self.put(FUNC - 4, struct.pack(">II", trace.BLR, MFLR))
        self.put(FUNC + 0x100, struct.pack(">II", trace.BLR, 0x7D6B5B78))      # mr r11,r11
        self.put(FUNC + 0x200, struct.pack(">II", 0x38600001, 0x38800002))     # mid-function
        self.put(FUNC + 0x300, struct.pack(">IIII", 0x3D60816F, 0x616B14E8, 0x7D6903A6, trace.BCTR))

    def put(self, addr, data):
        for i, b in enumerate(data):
            self.mem[addr + i] = b

    def read_memory(self, addr, n):
        return bytes(self.mem.get(addr + i, 0) for i in range(n))

    unmapped = ()

    def write_memory(self, addr, data):
        for lo, hi in self.unmapped:
            if addr < hi and addr + len(data) > lo:
                raise trace.XbdmError("setmem: 404 set 0 bytes")
        self.put(addr, data)

    def modules(self):
        return [{"name": "default.xex", "base": hex(GAME), "size": "0x00100000"}]

    def word(self, addr):
        return struct.unpack(">I", self.read_memory(addr, 4))[0]


def branch_target(word, at):
    assert word >> 26 == 18 and not word & 3, f"{word:08X} isn't a plain branch"
    d = word & 0x3FFFFFC
    return at + (d - 0x4000000 if d & 0x2000000 else d)


class TraceTest(unittest.TestCase):
    def setUp(self):
        self.x = FakeXbdm()
        self.t = trace.Tracer(self.x, entries=8)

    def test_attach_and_detach_leave_memory_as_found(self):
        before = dict(self.x.mem)
        tid = self.t.attach(self.t.resolve("default.xex+0x12000"), name="f")
        stub = branch_target(self.x.word(FUNC), FUNC)
        self.assertTrue(GAME + 0x17C00 <= stub < GAME + 0x18000 and not
                        GAME + 0x17E00 - trace.STUB_MAX < stub < GAME + 0x17E20)       # clear of BINK
        p = self.t.points[tid]
        code = self.x.read_memory(stub, p["size"])
        words = struct.unpack(f">{len(code) // 4}I", code)
        self.assertEqual(words[-2], MFLR)                                  # displaced instruction
        self.assertEqual(branch_target(words[-1], stub + len(code) - 4), FUNC + 4)
        self.assertIn(trace.stwcx_(12, 0, 11), words)                       # atomic slot claim
        blk = self.t.block
        self.assertTrue(GAME + DATA_VA + DATA_SIZE <= blk < GAME + DATA_VA + 0x1000)
        self.assertEqual(struct.unpack(">II", self.x.read_memory(blk + 4, 8)), (trace.MAGIC, 8))
        self.t.detach_all()
        self.assertEqual({k: v for k, v in self.x.mem.items() if v}, {k: v for k, v in before.items() if v})

    def test_tails_stop_at_the_next_section(self):
        t = {(a - GAME, b - GAME) for a, b, _m in trace.tails(self.x, trace.SCN_EXEC)}
        self.assertIn((0x17C00, 0x17E00), t)                # not up to the page end
        self.assertIn((0x17E20, 0x18000), t)

    def test_skips_unmapped_space(self):
        self.x.unmapped = [(GAME + 0x30400, GAME + 0x31000)]      # .data's tail isn't mapped
        self.t.attach(FUNC)
        self.assertTrue(GAME + 0x40100 <= self.t.block < GAME + 0x41000)
        self.t.detach_all()

    def test_refusals(self):
        with self.assertRaises(trace.TraceError):           # not a function start
            self.t.attach(FUNC + 0x204)
        with self.assertRaises(trace.TraceError):           # first instruction reads r11
            self.t.attach(FUNC + 0x104)
        with self.assertRaises(trace.TraceError):
            self.t.attach(FUNC + 2)
        self.t.attach(FUNC)
        with self.assertRaises(trace.TraceError):           # twice
            self.t.attach(FUNC)
        self.t.detach_all()

    def test_thunks(self):
        self.assertEqual(self.t.find_thunks(THUNK_TARGET), [FUNC + 0x300])
        self.x.put(FUNC + 0x320, struct.pack(">IIII", 0x3D608170, 0x396B94E8, 0x7D6903A6, trace.BCTR))
        self.t._thunks.clear()                               # one scan per tracer: new code needs a new one
        self.assertEqual(self.t.find_thunks(0x816F94E8), [FUNC + 0x320])    # lis; addi (ha)
        self.t.attach(FUNC + 0x300)                          # lis r11 at a thunk: allowed
        self.t.detach_all()

    def test_thunk_from_symbol_file(self):
        class Syms:
            def entry(self, n): return {"source": "import"} if n == "Imp" else None
            def address_of(self, n): return FUNC + 0x300 if n == "Imp" else None
        t = trace.Tracer(self.x, entries=8, symbols=Syms())
        self.assertEqual(t.find_thunks(THUNK_TARGET, name="Imp"), [FUNC + 0x300])
        self.assertFalse(hasattr(t, "_thunks"))              # no scan needed
        self.assertEqual(t.find_thunks(0x81000000, name="Imp"), [])   # wrong target: scanned, none

    def test_persistent_avoids_the_game(self):
        """persistent (kernel) tracepoints must not live in memory a launch unloads"""
        t = trace.Tracer(self.x, entries=8, persistent=True)
        with self.assertRaises(trace.TraceError):              # only default.xex here: no room
            t.attach(FUNC)
        self.assertEqual(self.x.word(FUNC), MFLR)              # nothing patched
        orig = self.x.modules
        self.x.modules = lambda: [dict(m, name="xbdm.xex") for m in orig()]
        t = trace.Tracer(self.x, entries=8, persistent=True)
        t.attach(FUNC)                                         # the same memory as xbdm: fine
        t.detach_all()

    def test_ring_reads_only_new_slots(self):
        tid = self.t.attach(FUNC, name="f")
        blk = self.t.block
        reads = []
        orig = self.x.read_memory
        self.x.read_memory = lambda a, n: (reads.append((a, n)), orig(a, n))[1]

        def write(seq):
            o = blk + trace.HDR + ((seq - 1) % 8) * trace.ENTRY
            self.x.put(o, struct.pack(">IIIII", seq, tid, 1000 + seq, FUNC + 0x40, 0x7006E000))
            self.x.put(blk, struct.pack(">I", seq))

        for seq in (1, 2, 3):
            write(seq)
            reads.clear()
            self.assertEqual([h["seq"] for h in self.t.poll()], [seq])
            self.assertEqual([n for _a, n in reads], [4, trace.ENTRY])   # head, then one slot
        for seq in range(4, 11):                              # 9 and 10 wrap to slots 0 and 1
            write(seq)
        reads.clear()
        self.assertEqual([h["seq"] for h in self.t.poll()], list(range(4, 11)))
        self.assertEqual([n for _a, n in reads], [4, 5 * trace.ENTRY, 2 * trace.ENTRY])
        for seq in range(11, 31):                             # more than the ring holds
            write(seq)
        self.assertEqual([h["seq"] for h in self.t.poll()], list(range(23, 31)))
        self.assertEqual(self.t.dropped, 12)

    def test_ring_reading(self):
        tid = self.t.attach(FUNC, name="f")
        blk = self.t.block

        def entry(seq, args):
            o = blk + trace.HDR + ((seq - 1) % 8) * trace.ENTRY
            self.x.put(o, struct.pack(">IIIII", seq, tid, 1000 + seq, FUNC + 0x40, 0x7006E000))
            self.x.put(o + 24, struct.pack(">8Q", *args))
            self.x.put(o + 88, struct.pack(">d", 1.5))

        for s in (1, 2, 3):
            entry(s, [s, 2, 3, 4, 5, 6, 7, 8])
        self.x.put(blk, struct.pack(">I", 3))
        hits = self.t.poll()
        self.assertEqual([h["args"][0] for h in hits], [1, 2, 3])
        self.assertEqual(hits[0]["name"], "f")
        self.assertEqual(hits[0]["f1"], 1.5)
        self.assertIn("default.xex+0x1203C", hits[0]["caller"])
        # 12 more calls: the ring holds 8, so 4 were overwritten before we looked
        for s in range(4, 16):
            entry(s, [s] + [0] * 7)
        self.x.put(blk, struct.pack(">I", 15))
        hits = self.t.poll()
        self.assertEqual([h["args"][0] for h in hits], list(range(8, 16)))
        self.assertEqual(self.t.dropped, 4)
        # a slot still being written (seq not published yet) is read next time
        o = blk + trace.HDR + (16 - 1) % 8 * trace.ENTRY
        self.x.put(o, struct.pack(">I", 0))
        self.x.put(blk, struct.pack(">I", 16))
        self.assertEqual(self.t.poll(), [])
        entry(16, [16] + [0] * 7)
        self.assertEqual([h["args"][0] for h in self.t.poll()], [16])
        self.assertEqual(self.t.points[tid]["hits"], 12)
        self.t.detach_all()


@unittest.skipUnless(__import__("importlib").util.find_spec("capstone"), "capstone not installed")
class SymbolNamesTest(unittest.TestCase):
    """remote trace by name: symbols resolve to addresses, callers show as names"""

    def setUp(self):
        from xbdsm.symbols import Symbols
        db = {"format": 1, "title_id": "FFFF0001", "module": "default.xex", "base": f"{GAME:08X}",
              "functions": [{"address": f"{FUNC:08X}", "name": "UpdateInput", "source": "ai-guess",
                             "confidence": "low", "size": 0x40}]}
        self.x = FakeXbdm()
        self.t = trace.Tracer(self.x, entries=8, symbols=Symbols(db))

    def test_resolve(self):
        self.assertEqual(self.t.resolve("UpdateInput"), FUNC)
        self.assertEqual(self.t.resolve("updateinput"), FUNC)
        self.assertEqual(self.t.resolve("UpdateInput+0x8"), FUNC + 8)
        self.assertEqual(self.t.resolve("default.xex+0x12000"), FUNC)    # modules still work
        self.assertEqual(self.t.resolve("0x%X" % FUNC), FUNC)
        with self.assertRaises(trace.TraceError):
            self.t.resolve("NoSuchFunction")

    def test_where_prefers_names(self):
        self.assertEqual(self.t.where(FUNC + 0x10), "UpdateInput+0x10")
        self.assertEqual(self.t.where(FUNC + 0x100), trace.where(FUNC + 0x100, self.t.mods))

    def test_stack_from_copied_frames(self):
        x = self.x
        r1, r2, bad = FUNC + 0x408, FUNC + 0x18, FUNC + 0x210     # r2 is inside UpdateInput
        x.put(r1 - 4, struct.pack(">I", 0x48000101))               # bl
        x.put(r2 - 4, struct.pack(">I", 0x4E800421))               # bctrl (task tables)
        hit = {"lr": FUNC + 0x50, "frames": [r1, r2, bad]}         # bad: not after a call
        self.assertEqual(self.t.stack(hit), [FUNC + 0x50, r1, r2])
        self.assertEqual(self.t.where(r2 - 4), "UpdateInput+0x14")

    def test_without_symbols(self):
        t = trace.Tracer(self.x, entries=8)
        with self.assertRaisesRegex(trace.TraceError, "no symbol file"):
            t.resolve("UpdateInput")


class MiniPPC:
    """just enough of a PowerPC to run a tracepoint routine on FakeXbdm memory"""

    def __init__(self, mem, regs, lr=0):
        self.m, self.r, self.lr, self.cr0, self.ctr = mem, dict(regs), lr, 0, 0
        self.calls = {}                    # address -> fn(cpu): bctrl to it runs fn (a callee)
        for i in range(32):
            self.r.setdefault(i, 0)

    def rd(self, a, n):
        return int.from_bytes(self.m.read_memory(a & 0xFFFFFFFF, n), "big")

    def wr(self, a, v, n):
        self.m.put(a & 0xFFFFFFFF, (v & ((1 << 8 * n) - 1)).to_bytes(n, "big"))

    def cmp(self, a, b):
        self.cr0 = 8 if a < b else 4 if a > b else 2

    def run(self, pc, stop, limit=2000):
        S = lambda v: v - 0x10000 if v & 0x8000 else v
        for _ in range(limit):
            if pc == stop:
                return
            w = self.rd(pc, 4)
            op, rt, ra, rb, imm = w >> 26, (w >> 21) & 31, (w >> 16) & 31, (w >> 11) & 31, w & 0xFFFF
            base = self.r[ra] if ra else 0
            npc = pc + 4
            r = self.r
            if op == 14: r[rt] = (base + S(imm)) & 0xFFFFFFFFFFFFFFFF
            elif op == 15: r[rt] = (base + (S(imm) << 16)) & 0xFFFFFFFFFFFFFFFF
            elif op == 24: r[ra] = r[rt] | imm
            elif op == 28: r[ra] = r[rt] & imm; self.cmp(r[ra], 0)
            elif op == 7: r[rt] = (r[ra] * S(imm)) & 0xFFFFFFFFFFFFFFFF
            elif op == 10: self.cmp(r[ra] & 0xFFFFFFFF, imm)
            elif op == 32: r[rt] = self.rd(base + S(imm), 4)
            elif op == 40: r[rt] = self.rd(base + S(imm), 2)                    # lhz
            elif op == 37: a_ = base + S(imm); self.wr(a_, r[rt], 4); r[ra] = a_ & 0xFFFFFFFF  # stwu
            elif op == 11:                                                      # cmpwi
                v = r[ra] & 0xFFFFFFFF
                v = v - (1 << 32) if v & 0x80000000 else v
                self.cmp(v, S(imm))
            elif op == 35: r[ra] = (r[ra] + S(imm)) & 0xFFFFFFFF; r[rt] = self.rd(r[ra], 1)   # lbzu
            elif op == 39: r[ra] = (r[ra] + S(imm)) & 0xFFFFFFFF; self.wr(r[ra], r[rt], 1)    # stbu
            elif op == 21:                                                      # rlwinm (srwi)
                sh, mb, me = rb, (w >> 6) & 31, (w >> 1) & 31
                v = r[rt] & 0xFFFFFFFF
                rot = ((v << sh) | (v >> (32 - sh))) & 0xFFFFFFFF if sh else v
                mask = sum(1 << (31 - i) for i in range(mb, me + 1))
                r[ra] = rot & mask
            elif op == 36: self.wr(base + S(imm), r[rt], 4)
            elif op == 58: r[rt] = self.rd(base + S(imm & 0xFFFC), 8)
            elif op == 62: self.wr(base + S(imm & 0xFFFC), r[rt], 8)
            elif op == 54: self.wr(base + S(imm), 0x3FF0000000000000, 8)       # stfd: f1 = 1.0
            elif op == 18:
                d = w & 0x3FFFFFC
                npc = (pc + (d - 0x4000000 if d & 0x2000000 else d)) & 0xFFFFFFFF
            elif op == 19 and ((w >> 1) & 0x3FF) == 528 and w & 1:             # bctrl: a call
                fn = self.calls[self.ctr]
                self.lr = pc + 4
                fn(self)
                for v in (0, 4, 5, 6, 7, 8, 9, 10, 11, 12):                     # volatile: trashed
                    self.r[v] = 0xDEAD0000 + v
                self.ctr = 0xDEADC7
            elif op == 16 and rt == 16:                                         # bdnz
                self.ctr = (self.ctr - 1) & 0xFFFFFFFF
                if self.ctr:
                    npc = pc + S(w & 0xFFFC)
            elif op == 16:
                bo, bi = rt, ra
                bit = (self.cr0 >> (3 - bi)) & 1
                if (bo == 12 and bit) or (bo == 4 and not bit):
                    npc = pc + S(w & 0xFFFC)
            elif op == 31:
                xo = (w >> 1) & 0x3FF
                if xo == 20: r[rt] = self.rd(base + r[rb], 4)                   # lwarx
                elif xo == 150: self.wr(base + r[rb], r[rt], 4); self.cr0 = 2   # stwcx.
                elif xo == 444: r[ra] = r[rt] | r[rb]                           # or / mr
                elif xo & 0x1FF == 40: r[rt] = (r[rb] - r[ra]) & 0xFFFFFFFFFFFFFFFF  # subf
                elif xo == 339 and ((w >> 16) & 31) == 8: r[rt] = self.lr       # mflr
                elif xo == 371: r[rt] = 12345                                   # mftb
                elif xo == 467 and ra == 9: self.ctr = r[rt] & 0xFFFFFFFF       # mtctr
                elif xo == 467 and ra == 8: self.lr = r[rt] & 0xFFFFFFFF        # mtlr
                elif xo == 32: self.cmp(r[ra] & 0xFFFFFFFF, r[rb] & 0xFFFFFFFF)  # cmplw
                elif xo == 598: pass                                            # lwsync
                else: raise AssertionError(f"unhandled {w:08X} at {pc:08X}")
            else:
                raise AssertionError(f"unhandled {w:08X} at {pc:08X}")
            pc = npc
        raise AssertionError("routine didn't finish")


class StackRoutineTest(unittest.TestCase):
    """the --stack routine, run instruction by instruction: copies the right return addresses,
    stops at a bad chain, and leaves r3-r5 as they were"""

    def setUp(self):
        self.x = FakeXbdm()
        self.t = trace.Tracer(self.x, entries=8, stack=True)
        self.t.attach(FUNC, name="f")

    def call(self, chain, r1):
        for frame, nxt, ret in chain:
            self.x.put(frame, struct.pack(">I", nxt))
            if ret is not None:
                self.x.put(nxt - 8, struct.pack(">I", ret))
        cpu = MiniPPC(self.x, {1: r1, 3: 0x1111, 4: 0x2222, 5: 0x3333, 12: 0}, lr=FUNC + 0x900)
        cpu.run(FUNC, FUNC + 4)
        self.assertEqual((cpu.r[3], cpu.r[4], cpu.r[5]), (0x1111, 0x2222, 0x3333))
        self.assertEqual(cpu.r[12], FUNC + 0x900)                  # displaced mflr r12 ran
        return self.t.poll()[-1]

    def test_copies_frames(self):
        sp = 0x70000100
        chain = [(sp + 0x100 * i, sp + 0x100 * (i + 1), 0x82050000 + i) for i in range(8)]
        h = self.call(chain, sp)
        self.assertEqual(h["frames"], [0x82050000 + i for i in range(trace.STACK)])
        self.assertEqual(h["lr"], FUNC + 0x900)
        self.assertEqual(h["args"][0], 0x1111)

    def test_stops_at_a_bad_chain(self):
        sp = 0x70000100
        for bad in (0, sp - 0x10, sp + 0x20000, sp + 0x104):     # zero, down, too far, misaligned
            with self.subTest(bad=hex(bad)):
                chain = [(sp, sp + 0x100, 0x82050000), (sp + 0x100, bad, None)]
                h = self.call(chain, sp)
                self.assertEqual(h["frames"], [0x82050000])


class CaptureRoutineTest(unittest.TestCase):
    """capturing data at the call: a path through OBJECT_ATTRIBUTES -> ANSI_STRING, a byte
    offset, and pointers it must not follow (null, small values)"""

    OA, NAME, BUF, OFF = 0x70001000, 0x70001100, 0x70001200, 0x70001300

    def run_call(self, capture, regs, stack=False):
        x = FakeXbdm()
        t = trace.Tracer(x, entries=8, stack=stack, capture=True)
        t.attach(FUNC, name="f", capture=capture)
        if stack:
            x.put(0x70000100, struct.pack(">I", 0))
        base = {1: 0x70000100, 3: 0x1111, 4: 0x2222, 5: 0x3333, 6: 0x4444, 10: 0xAAAA, 12: 0}
        base.update(regs)
        self.x = x
        self.put = x.put
        return t, x, base

    def go(self, t, x, regs):
        cpu = MiniPPC(x, regs, lr=FUNC + 0x900)
        cpu.run(FUNC, FUNC + 4, limit=5000)
        for r in (3, 4, 5, 6, 10):
            self.assertEqual(cpu.r[r], regs[r], f"r{r} changed")
        self.assertEqual(cpu.r[12], FUNC + 0x900)
        return t.poll()[-1]

    def path_setup(self, x, path):
        x.put(self.OA, struct.pack(">III", 0, self.NAME, 0x40))
        x.put(self.NAME, struct.pack(">HHI", len(path), len(path) + 1, self.BUF))
        x.put(self.BUF, path)

    def test_path(self):
        t, x, regs = self.run_call(("ansi", 5, 4), {5: self.OA})
        self.path_setup(x, b"game:\\data\\qb.pak.xen")
        h = self.go(t, x, regs)
        self.assertEqual(h["data"], b"game:\\data\\qb.pak.xen")
        self.assertEqual(h["args"][2], self.OA)

    def test_long_path_cut(self):
        t, x, regs = self.run_call(("ansi", 5, 4), {5: self.OA})
        self.path_setup(x, b"A" * 200)
        self.assertEqual(self.go(t, x, regs)["data"], b"A" * (trace.CAPTURE - 4))

    def test_offset(self):
        t, x, regs = self.run_call(("mem", 10, 8), {10: self.OFF})
        x.put(self.OFF, struct.pack(">Q", 0x1234567))
        self.assertEqual(struct.unpack(">Q", self.go(t, x, regs)["data"])[0], 0x1234567)

    def test_bad_pointers_skipped(self):
        cases = [({5: 0}, None), ({5: 0x1000}, None),                  # null / small: no read
                 ({5: self.OA}, "name")]                               # ObjectName null
        for regs_, what in cases:
            with self.subTest(r5=hex(regs_[5])):
                t, x, regs = self.run_call(("ansi", 5, 4), regs_)
                if what:
                    x.put(self.OA, struct.pack(">III", 0, 0, 0))
                self.assertIsNone(self.go(t, x, regs)["data"])

    def test_old_data_cleared(self):
        t, x, regs = self.run_call(("ansi", 5, 4), {5: self.OA})
        self.path_setup(x, b"first")
        self.go(t, x, regs)
        x.put(self.OA, struct.pack(">III", 0, 0, 0))
        for _ in range(7):                                             # wrap to the same slot
            self.go(t, x, regs)
        self.assertIsNone(self.go(t, x, regs)["data"])

    def test_needs_room(self):
        t = trace.Tracer(FakeXbdm(), entries=8)
        with self.assertRaises(trace.TraceError):
            t.attach(FUNC, capture=("ansi", 5, 4))
        with self.assertRaises(trace.TraceError):
            trace.check_capture(("mem", 5, 500))


@unittest.skipUnless(__import__("importlib").util.find_spec("capstone"), "capstone not installed")
class StubDisasmTest(unittest.TestCase):
    def test_routine_disassembles(self):
        import capstone
        code = trace.build_stub(0x82017C00, 0x82030400, 32, 1, FUNC, MFLR)
        md = capstone.Cs(capstone.CS_ARCH_PPC, capstone.CS_MODE_64 | capstone.CS_MODE_BIG_ENDIAN)
        ops = [i.mnemonic for i in md.disasm(code, 0x82017C00)]
        self.assertEqual(len(ops), len(code) // 4)
        for want in ("lwarx", "stwcx.", "mftb", "mflr", "std", "stfd", "lwsync", "ld"):
            self.assertTrue(any(o.startswith(want) for o in ops), (want, ops))


class ModuleOfTest(unittest.TestCase):
    def test_module_of(self):
        t = trace.Tracer.__new__(trace.Tracer)
        t.mods = [{"name": "default.xex", "base": "0x82000000", "size": "0x100000"}]
        self.assertEqual(t.module_of(0x82001234), "default.xex")
        self.assertEqual(t.module_of(0x90000000), "?")


if __name__ == "__main__":
    unittest.main()
