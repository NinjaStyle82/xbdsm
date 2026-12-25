"""The GDB remote-protocol server, against a fake console (no console needed)."""
import socket
import threading
import unittest

from xbdsm import gdbstub


class FakeTarget(gdbstub.Target):
    def __init__(self):
        self.current = None
        self.mods = [{"name": "default.xex", "base": "0x82000000", "size": "0x00100000"}]
        self.mem = {0x82000000 + i: i & 0xFF for i in range(16)}
        self.written = {}

    def threads(self):
        return [0xFB000008, 0xF9000000]

    def modules(self):
        return self.mods

    def thread_name(self, tid):
        return "title thread" if tid >> 24 == 0xF9 else "system thread"

    def registers(self, tid):
        regs = {n: None for n, _b, _t in gdbstub.REGS}
        regs.update(r1=0x7004EBF0, pc=0x82000010, lr=0x82000004, cr=0x24289422)
        return regs


    def read(self, addr, n):
        out = bytearray()
        for a in range(addr, addr + n):
            if a not in self.mem:
                break
            out.append(self.mem[a])
        return bytes(out)

    def write(self, addr, data):
        self.written[addr] = data


class FakeXbdmCtx:
    """getcontext replies for Target.registers"""
    def __init__(self, iar):
        self.iar = iar

    def cmd(self, c):
        return f"Msr=0xffffffff\nIar=0x{self.iar:08x}\nLr=0x80075f48\nGpr1=0q000000007006ed70\nCr=0x44000422"

    def modules(self):
        return [{"name": "xboxkrnl.exe", "base": "0x80040000", "size": "0x001b0000"}]


class Client:
    def __init__(self, sock):
        self.s, self.r = sock, b""

    def ask(self, p: bytes) -> bytes:
        self.s.sendall(gdbstub.frame(p))
        while True:
            i, j = self.r.find(b"$"), self.r.find(b"#", self.r.find(b"$") + 1)
            if i >= 0 and j >= 0 and len(self.r) >= j + 3:
                body, self.r = self.r[i + 1:j], self.r[j + 3:]
                return body
            self.r += self.s.recv(65536)


class GdbStubTest(unittest.TestCase):
    def setUp(self):
        a, b = socket.socketpair()
        self.t = FakeTarget()
        self.th = threading.Thread(target=gdbstub.Server(self.t, log=lambda *x: None).serve,
                                   args=(a,), daemon=True)
        self.th.start()
        self.c = Client(b)
        self.socks = (a, b)

    def tearDown(self):
        for s in self.socks:
            s.close()

    def test_session(self):
        c = self.c
        self.assertIn(b"qXfer:features:read+", c.ask(b"qSupported:multiprocess+"))
        xml = c.ask(b"qXfer:features:read:target.xml:0,3fff")
        self.assertTrue(xml.startswith(b"l") and b"powerpc:common64" in xml)
        self.assertEqual(c.ask(b"?"), b"T05thread:f9000000;")          # a title thread first
        self.assertEqual(c.ask(b"qfThreadInfo"), b"mfb000008,f9000000")
        self.assertEqual(c.ask(b"qsThreadInfo"), b"l")
        self.assertEqual(bytes.fromhex(c.ask(b"qThreadExtraInfo,f9000000").decode()), b"title thread")
        self.assertEqual(bytes.fromhex(c.ask(b"qThreadExtraInfo,-7000000").decode()), b"title thread")
        self.assertEqual(c.ask(b"T-4fffff8"), b"OK")                   # 0xFB000008, signed
        self.assertEqual(c.ask(b"Hg-7000000"), b"OK")
        g = c.ask(b"g")
        self.assertEqual(g[:16], b"x" * 16)                            # r0 not saved
        self.assertEqual(g[16:32], b"000000007004ebf0")               # r1
        pc = gdbstub.REGS.index(("pc", 64, "code_ptr"))
        self.assertEqual(c.ask(b"p%x" % pc), b"0000000082000010")
        self.assertEqual(c.ask(b"m82000000,4"), b"00010203")
        self.assertEqual(c.ask(b"m82000008,10"), b"08090a0b0c0d0e0f")   # partial: readable prefix
        self.assertEqual(c.ask(b"m10,4"), b"E14")
        self.assertEqual(c.ask(b"M82000000,2:abcd"), b"OK")
        self.assertEqual(self.t.written[0x82000000], b"\xab\xcd")
        self.assertEqual(c.ask(b"Z0,82000000,4"), b"")                 # breakpoints refused
        out = bytes.fromhex(c.ask(b"qRcmd," + b"modules".hex().encode()).decode())
        self.assertIn(b"default.xex", out)
        self.assertEqual(c.ask(b"D"), b"OK")

    def test_r2_profile_matches_g_packet(self):
        prof = gdbstub.r2_profile()
        regs = {n: None for n, _b, _t in gdbstub.REGS}
        regs.update(pc=0x82000010, lr=0x82000004)
        g = bytes.fromhex(gdbstub.encode_regs(regs).decode().replace("x", "0"))
        for line in prof.splitlines():
            f = line.split("\t")
            if len(f) == 5 and f[1] in ("pc", "lr"):
                off, size = int(f[3]), int(f[2][1:]) // 8
                self.assertEqual(int.from_bytes(g[off:off + size], "big"), regs[f[1]])
        self.assertIn("=PC pc", prof)

    def test_running_thread_reports_nothing(self):
        good = gdbstub.Target(FakeXbdmCtx(0x80075360)).registers(1)
        self.assertEqual((good["pc"], good["r1"], good["r0"]), (0x80075360, 0x7006ED70, None))
        bad = gdbstub.Target(FakeXbdmCtx(0)).registers(1)       # running: inconsistent snapshot
        self.assertTrue(all(v is None for v in bad.values()))

    def test_escaping(self):
        self.assertEqual(gdbstub.frame(b"a#b"), b"$a}\x03b#" + gdbstub.checksum(b"a}\x03b"))


if __name__ == "__main__":
    unittest.main()
