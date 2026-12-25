"""Content folder rules and DLC installs, against the in-memory fake FTP server."""
import os
import struct
import tempfile
import unittest

from xbdsm import dlc, games
from xbdsm.config import Config
from xbdsm.console import Console
from xbdsm.safety import Refused, check_write

from test_guards import FakeFTP

C = "/Hdd1/Content/0000000000000000"


def package(ctype=2, tid=0x415608C3, name="Song Pack 1", magic=b"LIVE"):
    h = bytearray(0x1000)
    h[:4] = magic
    h[0x344:0x348] = struct.pack(">I", ctype)
    h[0x360:0x364] = struct.pack(">I", tid)
    n = name.encode("utf-16-be")
    h[0x411:0x411 + len(n)] = n
    return bytes(h)


class ContentRules(unittest.TestCase):
    def setUp(self):
        self.cfg = Config()

    def test_installs_and_dlc_allowed(self):
        for p in (f"{C}/415607F7", f"{C}/415607F7/00007000/X", f"{C}/415608C3/00000002/ABC"):
            check_write(self.cfg, p)

    def test_shared_saves_and_others_refused(self):
        for p in (f"{C}/415607F7/00000001/save", f"{C}/415607F7/000B0000/tu",
                  f"{C}/415607F7/00010000/x", f"{C}/415607F7/junk"):
            with self.assertRaises(Refused, msg=p):
                check_write(self.cfg, p)


class ContentOnConsole(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = FakeFTP({
            f"{C}/415607F7/00007000/AAAA": b"hdr",
            f"{C}/415607F7/00007000/AAAA.data/Data0000": b"d",
            f"{C}/415607F7/00000001/shared-save": b"save",
        })
        self.con = Console(Config(local_state=self.tmp.name))
        self.con._ftp = self.fake

    def tearDown(self):
        self.con._ftp = None
        self.tmp.cleanup()

    def test_rmtree_with_a_save_inside_deletes_nothing(self):
        with self.assertRaises(Refused):
            self.con.rmtree(f"{C}/415607F7")
        self.assertEqual(self.fake.writes, [])

    def test_game_delete_keeps_shared_saves(self):
        g = games.Game(f"{C}/415607F7", "415607F7", "Guitar Hero III", "GOD", "Content")
        games.delete(self.con, g, "Guitar Hero III", log=lambda *a: None)
        self.assertIn(f"{C}/415607F7/00000001/shared-save", self.fake.files)
        self.assertFalse(any("00007000" in p for p in self.fake.files))

    def test_dlc_install(self):
        d = os.path.join(self.tmp.name, "dlc")
        os.makedirs(d)
        with open(os.path.join(d, "ABCDEF0123"), "wb") as fh:
            fh.write(package())
        with open(os.path.join(d, "readme.txt"), "wb") as fh:
            fh.write(b"not a package")
        items = dlc.plan([d], C)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "Song Pack 1")
        self.assertEqual(items[0]["dest"], f"{C}/415608C3/00000002/ABCDEF0123")
        self.assertEqual(dlc.install(self.con, items, log=lambda *a: None), 1)
        self.assertEqual(self.fake.files[items[0]["dest"]], package())
        self.assertEqual(dlc.install(self.con, items, log=lambda *a: None), 0)   # already there

    def test_non_dlc_refused(self):
        p = os.path.join(self.tmp.name, "tu")
        with open(p, "wb") as fh:
            fh.write(package(ctype=0x000B0000))
        with self.assertRaises(dlc.NotDlc):
            dlc.plan([p], C)
        with open(p, "wb") as fh:
            fh.write(b"\0" * 0x600)
        with self.assertRaises(dlc.NotDlc):
            dlc.plan([p], C)


if __name__ == "__main__":
    unittest.main()
