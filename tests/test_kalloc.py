"""the one-shot allocation routine, run instruction by instruction: only xbdm's calls
allocate, only once, and the caller's registers, stack and return address come out intact"""
import importlib.util  # noqa: F401  (test_trace needs it loaded)
import struct
import unittest

from test_trace import FUNC, MFLR, FakeXbdm, MiniPPC
from xbdsm import kalloc

STUB, MAILBOX, ALLOC = 0x82017C00, 0x82030400, 0x80081000
XBDM_LO, XBDM_HI = 0x91000000, 0x9101F000
SIZE = 0x20020


class AllocStubTest(unittest.TestCase):
    def setUp(self):
        self.x = FakeXbdm()
        code = kalloc.build_alloc_stub(STUB, FUNC, MFLR, XBDM_LO, XBDM_HI, MAILBOX, ALLOC, SIZE)
        self.x.put(STUB, code)
        self.x.put(FUNC, struct.pack(">I", (18 << 26) | ((STUB - FUNC) & 0x3FFFFFC)))   # b stub
        self.x.put(MAILBOX, bytes(8))
        self.allocs = []

    def alloc(self, cpu):
        self.allocs.append((cpu.r[3], cpu.r[4]))
        self.assertEqual(cpu.r[1] % 16, 0, "stack not 16-byte aligned at the call")
        cpu.r[3] = 0xA1234560

    def call(self, caller):
        regs = {1: 0x70001000, 3: 0x1111, 4: 0x2222, 5: 0x3333, 6: 0x4444, 7: 0x5555,
                8: 0x6666, 9: 0x7777, 10: 0x8888, 12: 0, 31: 0x3131}
        cpu = MiniPPC(self.x, regs, lr=caller)
        cpu.calls[ALLOC] = self.alloc
        cpu.run(FUNC, FUNC + 4, limit=5000)
        for r in (1, 3, 4, 5, 6, 7, 8, 9, 10, 31):
            self.assertEqual(cpu.r[r], regs[r], f"r{r} changed")
        self.assertEqual(cpu.lr, caller)
        self.assertEqual(cpu.r[12], caller)                    # displaced mflr r12 ran
        return struct.unpack(">II", self.x.read_memory(MAILBOX, 8))

    def test_others_pass_through(self):
        for caller in (0x82001234, XBDM_HI, XBDM_LO - 4):     # a game, just past, just before
            self.assertEqual(self.call(caller), (0, 0))
        self.assertEqual(self.allocs, [])

    def test_xbdm_allocates_once(self):
        self.assertEqual(self.call(XBDM_LO + 0x100), (2, 0xA1234560))
        self.assertEqual(self.allocs, [(SIZE, kalloc.TAG)])
        self.assertEqual(self.call(XBDM_LO + 0x100), (2, 0xA1234560))   # disarmed: no second one
        self.assertEqual(len(self.allocs), 1)

    def test_claimed_by_another_thread(self):
        self.x.put(MAILBOX, struct.pack(">I", 1))
        self.assertEqual(self.call(XBDM_LO + 0x100), (1, 0))
        self.assertEqual(self.allocs, [])

    def test_disassembles(self):
        try:
            import capstone
        except ImportError:
            self.skipTest("capstone not installed")
        md = capstone.Cs(capstone.CS_ARCH_PPC, capstone.CS_MODE_32 | capstone.CS_MODE_BIG_ENDIAN)
        code = kalloc.build_alloc_stub(STUB, FUNC, MFLR, XBDM_LO, XBDM_HI, MAILBOX, ALLOC, SIZE)
        ops = [i.mnemonic for i in md.disasm(code, STUB)]
        self.assertEqual(len(ops), len(code) // 4)
        self.assertIn("bctrl", ops)
        self.assertEqual(ops[-1], "b")


if __name__ == "__main__":
    unittest.main()
