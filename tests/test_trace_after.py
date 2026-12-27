"""return-point tracepoints (remote trace --after) and the kernel allowlist; no console"""
import struct
import unittest

from xbdsm import trace


class FakeX:
    """just enough xbdm for attach's checks: memory reads and a module list"""
    def __init__(self, words):
        self.mem = dict(words)

    def modules(self):
        return [{"name": "xboxkrnl.exe", "base": "0x80040000", "size": "0x1b0000"}]

    def read_memory(self, addr, n):
        return b"".join(struct.pack(">I", self.mem.get(addr + i, 0)) for i in range(0, n, 4))


BL = 0x4BFFF001                 # bl back
OR_DOT = 0x7C7F1B79             # or. r31,r3,r3
B = 0x48000024                  # b forward


class After(unittest.TestCase):
    def tracer(self, words):
        t = trace.Tracer.__new__(trace.Tracer)
        t.x, t.points, t.symbols, t.mods, t.capture = FakeX(words), {}, None, FakeX({}).modules(), False
        return t

    def test_needs_a_call_before(self):
        t = self.tracer({0x8007D82C: 0x60000000, 0x8007D830: OR_DOT})     # nop before: not a call
        with self.assertRaises(trace.TraceError):
            t.attach(0x8007D830, after_call=True)

    def test_refuses_a_branch(self):
        t = self.tracer({0x8007CAF0: BL, 0x8007CAF4: B})
        with self.assertRaises(trace.TraceError):
            t.attach(0x8007CAF4, after_call=True)

    def test_allowlist_and_names(self):
        self.assertEqual(trace.kernel_after_ok("5daa916b", 0x8007D830), "XexLoadExecutable")
        self.assertIsNone(trace.kernel_after_ok("5DAA916B", 0x80080048))       # MmGetPhysicalAddress
        self.assertIsNone(trace.kernel_after_ok("12345678", 0x8007D830))       # another kernel build
        self.assertEqual(trace.status_name(0xC000007B), "STATUS_INVALID_IMAGE_FORMAT")
        self.assertEqual(trace.status_name(0x30000DE8), "ok")
        self.assertEqual(trace.status_name(0xC0001234), "error")


if __name__ == "__main__":
    unittest.main()
