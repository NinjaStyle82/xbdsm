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
        self.assertEqual(self.t.find_thunks(0x816F94E8), [FUNC + 0x320])    # lis; addi (ha)
        self.t.attach(FUNC + 0x300)                          # lis r11 at a thunk: allowed
        self.t.detach_all()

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
class StubDisasmTest(unittest.TestCase):
    def test_routine_disassembles(self):
        import capstone
        code = trace.build_stub(0x82017C00, 0x82030400, 32, 1, FUNC, MFLR)
        md = capstone.Cs(capstone.CS_ARCH_PPC, capstone.CS_MODE_64 | capstone.CS_MODE_BIG_ENDIAN)
        ops = [i.mnemonic for i in md.disasm(code, 0x82017C00)]
        self.assertEqual(len(ops), len(code) // 4)
        for want in ("lwarx", "stwcx.", "mftb", "mflr", "std", "stfd", "lwsync", "ld"):
            self.assertTrue(any(o.startswith(want) for o in ops), (want, ops))


if __name__ == "__main__":
    unittest.main()
