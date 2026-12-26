"""Screen comparison, memory search and crash-report helpers (no console needed)."""
import struct
import unittest

from xbdsm import diag, memsearch, screen


def solid(w, h, rgb):
    return (w, h, bytes(rgb) * (w * h))


class ScreenTest(unittest.TestCase):
    def test_png_round_trip(self):
        img = (4, 2, bytes(range(24)))
        self.assertEqual(screen.read_png(screen.write_png(img)), img)

    def test_same_and_different(self):
        a = solid(96, 54, (200, 40, 40))
        self.assertEqual(screen.difference(a, a), 0)
        self.assertGreater(screen.difference(a, solid(96, 54, (40, 40, 200))), screen.DEFAULT_WITHIN)

    def test_dark_screens_dont_match_by_default(self):
        black = solid(96, 54, (0, 0, 0))
        logo = bytearray(black[2])
        for y in range(10, 40):
            for x in range(20, 70):
                logo[(y * 96 + x) * 3:(y * 96 + x) * 3 + 3] = b"\xff\xa0\x00"
        self.assertGreater(screen.difference(black, (96, 54, bytes(logo))), screen.DEFAULT_WITHIN)

    def test_region_scales_to_shot_size(self):
        ref = solid(1280, 720, (0, 0, 0))
        shot = solid(640, 360, (0, 0, 0))
        self.assertEqual(screen.scale_region((100, 100, 200, 100), ref, shot), (50, 50, 100, 50))
        self.assertEqual(screen.parse_region("1,2,3,4"), (1, 2, 3, 4))


class FakeMem:
    def __init__(self, base, data):
        self.base, self.data = base, bytearray(data)

    def lines(self, cmd):
        assert cmd == "walkmem"
        return [f"base=0x{self.base:08X} size=0x{len(self.data):08X} protect=0x00000004",
                "base=0x50000000 size=0x00001000 protect=0x00000002"]

    def read_memory(self, addr, n):
        return bytes(self.data[addr - self.base:addr - self.base + n])

    def write_memory(self, addr, data):
        self.data[addr - self.base:addr - self.base + len(data)] = data


class MemSearchTest(unittest.TestCase):
    def test_search_narrow_poke(self):
        data = bytearray(0x20000)
        for at in (0x100, 0x8000, 0x1FFFC):
            data[at:at + 4] = struct.pack(">I", 100)
        m = FakeMem(0x40000000, data)
        self.assertEqual(memsearch.regions(m, *memsearch.DEFAULT_RANGE), [(0x40000000, 0x40020000)])
        st = memsearch.start(m, 100, "u32")
        self.assertEqual(sorted(st["candidates"]), [0x40000100, 0x40008000, 0x4001FFFC])
        m.data[0x8000:0x8004] = struct.pack(">I", 101)
        st = memsearch.refine(m, st, "up")
        self.assertEqual(list(st["candidates"]), [0x40008000])
        memsearch.poke(m, 0x40008000, "u16", 7)
        self.assertEqual(m.data[0x8000:0x8002], b"\0\7")
        self.assertEqual(memsearch.parse_value("f32", "1.5"), 1.5)


class DiagTest(unittest.TestCase):
    def test_where(self):
        mods = [{"name": "xam.xex", "base": "0x815f0000", "size": "0x00610000"}]
        self.assertEqual(diag.where(0x816F14E8, mods), "xam.xex+0x1014E8")
        self.assertEqual(diag.where(0x10, mods), "0x00000010")

    def test_where_with_names(self):
        from xbdsm.symbols import Symbols
        mods = [{"name": "default.xex", "base": "0x82000000", "size": "0x00100000"}]
        syms = Symbols({"format": 1, "title_id": "FFFF0001", "module": "default.xex",
                        "base": "82000000", "functions": [
                            {"address": "82012000", "name": "UpdateInput", "source": "ai-guess",
                             "confidence": "low", "size": 0x40}]})
        self.assertEqual(diag.where(0x82012010, mods, syms), "UpdateInput+0x10 (default.xex+0x12010)")
        self.assertEqual(diag.where(0x82013000, mods, syms), "default.xex+0x13000")

    def test_walk_stack(self):
        mem = {}
        put = lambda a, v: mem.__setitem__(a, v)
        sp = 0x70000100
        put(sp, 0x70000200); put(0x70000200 - 8, 0x82012408); put(0x82012404, 0x48000101)   # bl
        put(0x70000200, 0x70000300); put(0x70000300 - 8, 0x82012018); put(0x82012014, 0x4E800421)  # bctrl
        put(0x70000300, 0x70000400); put(0x70000400 - 8, 0x82012210); put(0x8201220C, 0x38600001)  # not a call
        frames = diag.walk_stack(lambda a: mem.get(a, 0), sp, lambda a: 0x82000000 <= a < 0x82100000)
        self.assertEqual(frames, [0x82012408, 0x82012018])
        put(sp, 0x70000100 - 0x10)                                         # chain going down
        self.assertEqual(diag.walk_stack(lambda a: mem.get(a, 0), sp, lambda a: True), [])

    def test_format_report(self):
        text = diag.format_report({"why": "no new frame", "time": "t", "symbols": "415607F7 (3 names)",
                                   "threads": [{"thread": "0xFB000008", "info": {"start": "0x82100000"},
                                                "iar": "Wait+0x8 (default.xex+0x8)", "lr": "x",
                                                "stack": ["SioDevice_Update+0x74 (default.xex+0x252F04)"]}]})
        self.assertIn("thread 0xFB000008  start 0x82100000", text)
        self.assertRegex(text, r"#1 +SioDevice_Update\+0x74")


if __name__ == "__main__":
    unittest.main()
