"""Offline tests. The AnyLink ones need the release file named in tests/fixtures.py."""
import hashlib
import os
import struct
import unittest

from xbdsm import asm, god
from xbdsm.config import Config
from xbdsm.safety import Refused, check_write, console_path, parse_pploader
from xbdsm.xex import Xex

from fixtures import DEPLOYED, ORIG, have_fixtures


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


class TestSafety(unittest.TestCase):
    cfg = Config()

    def ok(self, p):
        check_write(self.cfg, p)

    def no(self, p):
        with self.assertRaises(Refused, msg=p):
            check_write(self.cfg, p)

    def test_allowed(self):
        self.ok("/Hdd1/pploader.ini")
        self.ok("/Hdd1/PeerPressure/AnyLink360.xex")
        self.ok("/Hdd1/PeerPressure/openxbdm.xex")
        self.ok("/Hdd1/PeerPressure/xbdsm-backups/a/b.xex")
        self.ok("/Hdd1/Apps/AnyLink 360/config.ini")
        self.ok("/Hdd1/Games/415607F7/00007000/X")
        self.ok("/Hdd1/Content/0000000000000000/415607F7/00007000/X")

    def test_refused(self):
        self.no("/Hdd1/Content/E00012345678ABCD/415607F7/00000001/save")   # a profile's saves
        self.no("/Hdd1/Content/0000000000000000/FFFE07DF/x")                # system content
        self.no("/Hdd1/Content/0000000000000000/notatitle")
        self.no("/Hdd1/PeerPressure/Dashboard/Data/Databases/content.db")   # Aurora
        self.no("/Hdd1/PeerPressure/System/anything")
        self.no("/Hdd1/PeerPressure/pploader.xex.dll")
        self.no("/Hdd1/Games")
        self.no("/Hdd1/Games/../Content/E000/x")
        self.no("/Flash/kernel.bin")
        self.no("/Hdd1/Aurora/x")

    def test_pploader_parse(self):
        ini = parse_pploader("[Plugins]\r\nPlugin1 = Hdd:\\PeerPressure\\AnyLink360.xex\r\nPlugin2 = \r\n")
        self.assertEqual(ini["Plugin1"], "Hdd:\\PeerPressure\\AnyLink360.xex")
        self.assertEqual(console_path(self.cfg, ini["Plugin1"]), "/Hdd1/PeerPressure/AnyLink360.xex")
        self.assertIsNone(console_path(self.cfg, "Usb:\\x.xex"))


class TestAsm(unittest.TestCase):
    def test_branches(self):
        self.assertEqual(asm.branch(0x1000, 0x1010), struct.pack(">I", 0x48000010))
        self.assertEqual(asm.branch(0x1010, 0x1000), struct.pack(">I", 0x4BFFFFF0))
        a = asm.Asm(0x2000)
        a.beq(0, "x")
        a.emit(asm.NOP)
        a.label("x")
        self.assertEqual(a.link()[:4], struct.pack(">I", 0x41820008))
        self.assertEqual(asm.li(10, 2), 0x39400002)
        self.assertEqual(asm.cmplwi(6, 5, 14), 0x2B05000E)


def make_god_part(nblocks, seed=b"x"):
    data = [hashlib.sha256(seed + i.to_bytes(4, "big")).digest() * 128 for i in range(nblocks)]
    blocks = []
    sub_hashes = []
    for s in range(0, nblocks, god.BLOCKS):
        chunk = data[s:s + god.BLOCKS]
        sht = b"".join(hashlib.sha1(b).digest() for b in chunk).ljust(god.BLK, b"\0")
        sub_hashes.append(hashlib.sha1(sht).digest())
        blocks.append(sht)
        blocks.extend(chunk)
    mht = b"".join(sub_hashes).ljust(god.BLK, b"\0")
    return [mht] + blocks


class TestGod(unittest.TestCase):
    def check(self, part):
        c = god.Checker("t")
        c.part(0, iter(part))
        return c.finish(b"hdr" + hashlib.sha1(part[0]).digest())

    def test_intact(self):
        self.assertTrue(self.check(make_god_part(300)).ok)

    def test_flipped_byte(self):
        p = make_god_part(300)
        b = bytearray(p[5])
        b[100] ^= 1
        p[5] = bytes(b)
        r = self.check(p)
        self.assertFalse(r.ok)
        self.assertIn("block 3", r.errors[0])

    def test_truncated(self):
        r = self.check(make_god_part(300)[:-10])
        self.assertFalse(r.ok)


@unittest.skipUnless(have_fixtures, "no AnyLink release file: see tests/fixtures.py")
class TestXex(unittest.TestCase):
    def test_original_hashes(self):
        self.assertEqual(Xex.load(ORIG).check_hashes(), (True, True))

    def test_corruption_detected(self):
        d = bytearray(read(ORIG))
        _img, file_off, _n = Xex(bytes(d)).fmap[0]
        d[file_off + 0x100] ^= 0xFF          # a byte of code, inside a stored block
        self.assertFalse(Xex(bytes(d)).check_hashes()[0])

    def test_patch_reproduces_deployed_build(self):
        """the build tested in Guitar Hero II and III (the docs' known-good AnyLink360.xex)"""
        import zlib
        from xbdsm.patches import anylink_guitar
        self.assertEqual(hashlib.sha256(read(ORIG)).hexdigest(),
                         "c57176ae694e7b9d8cf397b82878998bc54ba87da38c7530a0c12a98c0fd629d")
        x = Xex.load(ORIG)
        anylink_guitar.apply(x)
        self.assertEqual(hashlib.sha256(x.build()).hexdigest(),
                         "75a827541177bfda62ea8ac879dee7233901d0895f6e8b79e018c6c99f68a70d")
        self.assertEqual(f"{zlib.crc32(x.build()):08X}", "64A35B8E")

    def test_changed_ranges(self):
        from xbdsm.patches import anylink_guitar
        from xbdsm.testrun import changed_ranges
        x = Xex.load(ORIG)
        anylink_guitar.apply(x, tilt_on=0x2C)
        variant = x.build()
        diff = changed_ranges(variant, read(DEPLOYED))
        self.assertEqual(diff, [(0x91DFF78B, b"\x2c")])
        sites = [va for va, _ in changed_ranges(read(DEPLOYED), read(ORIG))]
        self.assertEqual(sites, [0x91D60C98, 0x91D60D40, 0x91DDF916, 0x91DDF9C6, 0x91DFF700])

    def test_boot_detection_survives_log_rotation(self):
        from xbdsm.testrun import boot_state, new_boot
        old = "x\n=== AnyLink 360 Plugin boot [13205] v5.3.0 ===\nlots\n" * 50
        fresh = "\n=== AnyLink 360 Plugin iniciado (Standalone Retail) v5.3.0 ===\n[INFO] a\n"
        self.assertTrue(new_boot(boot_state(old), boot_state(fresh)))        # rotated at boot
        again = old + "=== AnyLink 360 Plugin boot [11000] v5.3.0 ===\n"
        self.assertTrue(new_boot(boot_state(old), boot_state(again)))        # appended
        self.assertFalse(new_boot(boot_state(old), boot_state(old + "[INFO] more\n")))
        same = fresh + "[INFO] b\n" + fresh                                  # same header again
        self.assertTrue(new_boot(boot_state(fresh + "[INFO] b\n"), boot_state(same)))

    def test_storage_warnings(self):
        from xbdsm.console import parse_storage, storage_warnings
        txt = ("211-Storage Space Information\n Hdd1:  29.3 GB / 926.5 GB [96.8% free]\n"
               " OnBoardMU:  7.5 MB / 3.2 GB [99.8% free]\n System:  15.5 MB / 15.5 MB [0.0% free]\n211 END")
        self.assertAlmostEqual(parse_storage(txt)["Hdd1"][1], 926.5e9)
        self.assertEqual(storage_warnings(txt), [])                    # System full: ignored
        self.assertEqual(len(storage_warnings(txt.replace("29.3 GB / 926.5", "920.0 GB / 926.5"))), 1)

    def test_art_writes_allowlist(self):
        from xbdsm.safety import check_write, Refused
        cfg = Config(host="x")
        gd = "/Hdd1/PeerPressure/Dashboard/Data/GameData/"
        check_write(cfg, gd + "41560840_0000000B/GC41560840.asset")
        check_write(cfg, gd + "FFFF3601_00000005/GCFFFF3601.asset")    # AnyLink Manager (agreed)
        for bad in ("41560840_0000000B/GameCoverInfo.bin", "41560840_0000000B/GC4156081A.asset",
                    "41560840_0000000B", "FFFE07D1_00000005/GCFFFE07D1.asset",
                    "41560840_0000000B/PluginData/x.asset"):
            with self.assertRaises(Refused, msg=bad):
                check_write(cfg, gd + bad)
        with self.assertRaises(Refused):
            check_write(cfg, "/Hdd1/PeerPressure/Dashboard/Data/Databases/content.db")

    def test_inject_patch(self):
        from xbdsm.patches import anylink_inject
        x = Xex.load(DEPLOYED)
        info = anylink_inject.apply(x)
        self.assertEqual(x.word(anylink_inject.HOOK), 0x4801F540)          # b 0x91DFF800
        self.assertEqual(info["kernel_hook"], "91DFF888")
        for addr in (anylink_inject.KBM_ENABLED, anylink_inject.KBM_READY, anylink_inject.KBM_STATE):
            self.assertEqual(x.word(addr) >> 26, 18, f"{addr:08X} not branched")  # b to the cave
        self.assertEqual(x.read(anylink_inject.BLOCK, 32), bytes(32))      # block starts off
        self.assertEqual(Xex(x.build()).check_hashes(), (True, True))
        with self.assertRaises(ValueError):                               # twice: refused
            anylink_inject.apply(x)

    def test_patches_follow_moved_code(self):
        """a build with code inserted before the patch points: found by pattern, same patch"""
        from xbdsm.patches import anylink_guitar, anylink_inject
        from xbdsm.patches.anylink_sites import SIGS, V530, sites
        x = Xex.load(ORIG)
        at, n = 0x91D50000, 0x40                    # insert 64 bytes here, drop 64 of padding
        o, end = x.off(at), x.off(0x91DFF6C0)
        x.image[o:end + n] = bytes(n) + x.image[o:end]
        found = sites(x, SIGS)
        for name, va in V530.items():
            self.assertEqual(found[name], va + n, name)
        info = anylink_guitar.apply(x)
        self.assertEqual(len(info["moved_from_v5.3.0"]), len(anylink_guitar.POINTS))
        self.assertEqual(x.word(V530["id_hook"] + n) >> 26, 18)       # b to the cave
        anylink_inject.apply(x)
        self.assertEqual(x.word(V530["xinput_hook"] + n) >> 26, 18)

    def test_whammy_range(self):
        from xbdsm.patches import anylink_guitar
        x = Xex.load(ORIG)
        info = anylink_guitar.apply(x, whammy_max=210)
        self.assertEqual(info["whammy"], "0..210")
        self.assertLess(info["cave_bytes"], 0x100)          # leaves room for anylink-inject
        for bad in ({"whammy_max": 0x20}, {"whammy_min": 200, "whammy_max": 100}):
            with self.assertRaises(ValueError):
                anylink_guitar.apply(Xex.load(ORIG), **bad)

    def test_patch_refuses_changed_code(self):
        from xbdsm.patches import anylink_guitar
        x = Xex.load(ORIG)
        x.set_word(0x91D60C98 - 8, 0x60000000)     # a nop where the pattern expects code
        with self.assertRaisesRegex(ValueError, "matches 0 places"):
            anylink_guitar.apply(x)

    def test_find_block_from_cave(self):
        from xbdsm import inject
        from xbdsm.patches import anylink_inject
        x = Xex.load(DEPLOYED)
        anylink_inject.apply(x)

        class Mem:                                 # xbdm stand-in reading the patched image
            def read_memory(self, va, n):
                return x.read(va, n)
        self.assertEqual(inject.find_block(Mem()), anylink_inject.BLOCK)
        self.assertIsNone(inject.find_block(type("M", (), {"read_memory": lambda s, va, n:
                                                           Xex.load(DEPLOYED).read(va, n)})()))

    def test_patch_refuses_patched_input(self):
        from xbdsm.patches import anylink_guitar
        with self.assertRaises(ValueError):
            anylink_guitar.apply(Xex.load(DEPLOYED))


if __name__ == "__main__":
    unittest.main()


class SizeTest(unittest.TestCase):
    def test_sizes_over_2gb(self):
        from xbdsm.console import unsigned32
        self.assertEqual(unsigned32(-1859076096), 2435891200)
        self.assertEqual(unsigned32(1234), 1234)
