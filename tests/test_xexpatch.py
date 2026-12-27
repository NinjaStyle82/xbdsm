"""Patch files (xexpatch): patch points found by string pointer and by byte pattern, expectations,
refusals (no match, two matches, wrong build, already patched), and hashes rebuilt"""
import hashlib
import struct
import unittest

from xbdsm import xex, xexpatch

PE, SEC, FF, BASE = 0x2000, 0x400, 0x100, 0x82000000


def basic_xex(img: bytes, title: int = 0x415607D2) -> bytes:
    """an unencrypted, basic-compressed XEX2 holding `img` as one stored block, hashes valid"""
    assert len(img) % 0x1000 == 0
    d = bytearray(PE)
    d[:24] = struct.pack(">4sIIIII", b"XEX2", 0, PE, 0, SEC, 3)
    d[24:48] = struct.pack(">IIIIII", 0x3FF, FF, xex.EXECUTION_INFO, 0x300, 0x10201, BASE)
    d[FF:FF + 24] = struct.pack(">IHHIIII", 24, 0, 1, len(img), 0, 0, 0)
    d[0x300:0x318] = struct.pack(">IIIIBBBBI", 0, 0, 0, title, 0, 0, 0, 0, 0)
    d[SEC:SEC + 8] = struct.pack(">II", 0x200, len(img))
    d[SEC + 0x108:SEC + 0x114] = struct.pack(">III", 0x174, xex.SMALL_PAGES, BASE)
    d[SEC + 0x180:SEC + 0x184] = struct.pack(">I", 1)
    desc = SEC + 0x184
    d[desc:desc + 4] = struct.pack(">I", ((len(img) // 0x1000) << 4) | 1)
    d[SEC + 0x114:SEC + 0x128] = hashlib.sha1(img + bytes(d[desc:desc + 24])).digest()
    s = xex.parse_security(bytes(d), SEC)
    d[s.digest_off:s.digest_off + 20] = hashlib.sha1(bytes(d[s.digest_off + 24:PE]) + bytes(d[:SEC + 8])).digest()
    return bytes(d) + img


def game_image() -> bytes:
    """a setting object (vtable, name pointer, default pointer) and the strings it uses"""
    img = bytearray(0x2000)
    img[0x100:0x10F] = b"\0my_setting\0ab\0"                  # name at BASE+0x101
    img[0x120:0x123] = b"\x000\0"                               # "0" at BASE+0x121
    img[0x130:0x133] = b"\x001\0"                               # "1" at BASE+0x131
    img[0x200:0x20C] = struct.pack(">III", BASE + 0x1000, BASE + 0x101, BASE + 0x121)
    img[0x400:0x408] = bytes.fromhex("7c0802a6 3960002a")       # some code
    return bytes(img)


SETTING = {"name": "test", "title_id": "415607D2", "edits": [
    {"at": {"pointer_to": "my_setting", "offset": 4}, "expect": {"string": "0"}, "set": {"string": "1"}}]}


class XexPatch(unittest.TestCase):
    def test_pointer_to_string(self):
        out, log = xexpatch.apply(SETTING, basic_xex(game_image()))
        x = xex.Xex(out)
        self.assertEqual(x.word(BASE + 0x208), BASE + 0x131)
        self.assertEqual(x.check_hashes(), (True, True))
        self.assertIn("82000208", log[0])

    def test_pattern_and_word(self):
        p = {"edits": [{"at": {"pattern": "7c 08 02 a6 39 60 ?? ??", "offset": 4},
                        "expect": {"word": "0x3960002a"}, "set": {"word": "0x39600001"}}]}
        x = xex.Xex(xexpatch.apply(p, basic_xex(game_image()))[0])
        self.assertEqual(x.word(BASE + 0x404), 0x39600001)

    def test_already_patched_refused(self):
        out, _ = xexpatch.apply(SETTING, basic_xex(game_image()))
        with self.assertRaisesRegex(xexpatch.PatchError, "already"):
            xexpatch.apply(SETTING, out)

    def test_wrong_build_refused(self):
        img = bytearray(game_image())
        img[0x208:0x20C] = struct.pack(">I", BASE + 0x10A)    # default isn't "0" in this build
        with self.assertRaisesRegex(xexpatch.PatchError, "expects"):
            xexpatch.apply(SETTING, basic_xex(bytes(img)))

    def test_two_matches_refused(self):
        img = bytearray(game_image())
        img[0x300:0x304] = struct.pack(">I", BASE + 0x101)    # a second pointer to the name
        with self.assertRaisesRegex(xexpatch.PatchError, "matches 2"):
            xexpatch.apply(SETTING, basic_xex(bytes(img)))

    def test_no_match_refused(self):
        p = {"edits": [{"at": {"pointer_to": "missing"}, "set": {"word": 1}}]}
        with self.assertRaisesRegex(xexpatch.PatchError, "matches 0"):
            xexpatch.apply(p, basic_xex(game_image()))

    def test_other_title_refused(self):
        with self.assertRaisesRegex(xexpatch.PatchError, "for title"):
            xexpatch.apply(SETTING, basic_xex(game_image(), title=0x4D5307E6))


if __name__ == "__main__":
    unittest.main()
