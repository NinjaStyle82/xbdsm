"""the file monitor's bookkeeping: paths, handles matched to opens, totals"""
import struct
import unittest

from xbdsm import files


class FakeX:
    def __init__(self):
        self.mem = {}

    def read_memory(self, addr, n):
        return self.mem.get(addr, bytes(n))[:n]


def monitor():
    fm = files.FileMonitor.__new__(files.FileMonitor)
    fm.x = FakeX()
    fm.handles, fm.guess, fm.pending, fm.files = {}, {}, [], {}
    fm.kind_of = {1: "open", 2: "read", 3: "close", 4: "stat", 5: "write"}
    fm.t = type("T", (), {"stack_depth": 0})()
    return fm


def hit(tid, args, data=None, sp=0x70010000, tb=0):
    a = list(args) + [0] * (8 - len(args))
    return {"id": tid, "name": "x", "args": a, "data": data, "sp": sp, "tb": tb, "lr": 0x82001004,
            "caller": "default.xex+0x1000"}


P = b"\\Device\\Harddisk0\\Partition1\\Games\\GH3\\data\\qb.pak.xen"


class FileMonitorTest(unittest.TestCase):
    def test_handle_written_by_open(self):
        fm = monitor()
        fm.x.mem[0x70010040] = struct.pack(">I", 0x80001234)          # *FileHandle after the call
        ev = fm.event(hit(1, [0x70010040, 0, 0x70010080], P))
        self.assertEqual(ev["path"], P.decode())
        ev = fm.event(hit(2, [0x80001234] + [0] * 5 + [0x8000], struct.pack(">Q", 0x20000)))
        self.assertEqual((ev["path"], ev["matched"], ev["offset"], ev["length"]),
                         (P.decode(), "", 0x20000, 0x8000))
        r = fm.files[P.decode()]
        self.assertEqual((r["opens"], r["reads"], r["read_bytes"], r["lo"], r["hi"]),
                         (1, 1, 0x8000, 0x20000, 0x28000))

    def test_matched_by_thread(self):
        fm = monitor()
        fm.event(hit(1, [0x70010040], P, sp=0x70010000))              # handle not readable
        other = fm.event(hit(2, [0x80000010] + [0] * 5 + [16], None, sp=0x7A000000))
        self.assertIsNone(other["path"])                              # another thread's read
        ev = fm.event(hit(2, [0x80000020] + [0] * 5 + [16], None, sp=0x70010100))
        self.assertEqual((ev["path"], ev["matched"]), (P.decode(), "~"))
        ev = fm.event(hit(2, [0x80000020] + [0] * 5 + [16], None, sp=0x70010100))
        self.assertEqual(ev["matched"], "")                           # known from then on

    def test_folder_not_matched(self):
        fm = monitor()
        fm.event(hit(1, [0x70010040], b"GAME:\\data\\streams\\"))
        fm.event(hit(1, [0x70010044], b"GAME:\\data\\streams\\streamall.fsb.xen"))
        fm.event(hit(1, [0x70010048], b"GAME:\\data\\streams\\"))       # listed again
        ev = fm.event(hit(2, [0x80000020] + [0] * 5 + [16], None, sp=0x70010100))
        self.assertEqual(ev["path"], "GAME:\\data\\streams\\streamall.fsb.xen")

    def test_close_forgets_handle(self):
        fm = monitor()
        fm.x.mem[0x70010040] = struct.pack(">I", 0x80001234)
        fm.event(hit(1, [0x70010040], P))
        fm.event(hit(2, [0x80001234] + [0] * 5 + [4]))
        ev = fm.event(hit(3, [0x80001234]))
        self.assertEqual(ev["path"], P.decode())
        self.assertIsNone(fm.event(hit(2, [0x80001234] + [0] * 5 + [4], sp=0x7A000000))["path"])

    def test_stat_and_write(self):
        fm = monitor()
        fm.event(hit(4, [0x70010080], b"game:\\patch.xex"))
        r = fm.files["game:\\patch.xex"]
        self.assertEqual((r["opens"], r["stats"]), (0, 1))
        fm.x.mem[0x70010040] = struct.pack(">I", 0x80000050)
        fm.event(hit(1, [0x70010040], b"game:\\save.dat"))
        fm.event(hit(5, [0x80000050] + [0] * 5 + [100], struct.pack(">Q", 0)))
        self.assertEqual(fm.files["game:\\save.dat"]["write_bytes"], 100)

    def test_no_path(self):
        fm = monitor()
        self.assertIsNone(fm.event(hit(1, [0], None))["path"])
        self.assertEqual(fm.files, {})

    def test_format(self):
        fm = monitor()
        fm.x.mem[0x70010040] = struct.pack(">I", 0x80001234)
        fm.event(hit(1, [0x70010040], P))
        ev = fm.event(hit(2, [0x80001234] + [0] * 5 + [0x10000], struct.pack(">Q", 0x400), tb=50000))
        line = files.format_event(ev, 0)
        self.assertIn("1.0 ms  read   Games\\GH3\\data\\qb.pak.xen @0x400  64.0 KB", line)
        summary = files.format_summary(fm.files)
        self.assertIn("Games\\GH3\\data\\qb.pak.xen", summary[1])
        self.assertIn("0x400-0x10400", summary[1])


if __name__ == "__main__":
    unittest.main()
