"""Safety guards, against an in-memory fake of the console's FTP server: refused actions must
not reach the console at all, and a session must end with the known-good files back."""
import ftplib
import os
import tempfile
import unittest
import zlib

from xbdsm import games
from xbdsm.config import Config
from xbdsm.console import Console
from xbdsm.deploy import Deployer
from xbdsm.safety import Refused, Safety

from fixtures import DEPLOYED as GOOD, OTHER


class FakeFTP:
    def __init__(self, files):
        self.files = dict(files)          # "/a/b" -> bytes
        self.dirs = {"/"}
        for p in self.files:
            parts = p.strip("/").split("/")[:-1]
            for i in range(1, len(parts) + 1):
                self.dirs.add("/" + "/".join(parts[:i]))
        self.cwd_ = "/"
        self.writes = []

    def _p(self, n):
        return n if n.startswith("/") else self.cwd_.rstrip("/") + "/" + n

    def cwd(self, p):
        if p not in self.dirs:
            raise ftplib.error_perm("550 No such directory")
        self.cwd_ = p

    def retrlines(self, cmd, cb):
        pre = self.cwd_.rstrip("/") + "/"
        seen = set()
        for d in self.dirs:
            if d.startswith(pre) and "/" not in d[len(pre):] and d != self.cwd_:
                cb(f"drwxrwxrwx   1 root root 0 Nov 22 2005 {d[len(pre):]}")
        for f, b in self.files.items():
            n = f[len(pre):]
            if f.startswith(pre) and "/" not in n and n not in seen:
                cb(f"-rwxrwxrwx   1 root root {len(b)} Dec 24 19:58 {n}")

    def size(self, n):
        if self._p(n) not in self.files:
            raise ftplib.error_perm("550")
        return len(self.files[self._p(n)])

    def sendcmd(self, c):
        n = c.split(" ", 1)[1]
        return "250 %08X" % (zlib.crc32(self.files[self._p(n)]) & 0xFFFFFFFF)

    def retrbinary(self, c, cb, bs, rest=None):
        cb(self.files[self._p(c.split(" ", 1)[1])])

    def storbinary(self, c, fh, bs, callback=None, rest=None):
        p = self._p(c.split(" ", 1)[1])
        self.writes.append(("STOR", p))
        self.files[p] = fh.read()

    def delete(self, n):
        self.writes.append(("DELE", self._p(n)))
        del self.files[self._p(n)]

    def rmd(self, n):
        self.writes.append(("RMD", self._p(n)))
        self.dirs.discard(self._p(n))

    def mkd(self, p):
        self.writes.append(("MKD", p))
        self.dirs.add(p)

    def getwelcome(self):
        return "220 FtpDll Ready"

    def quit(self):
        pass


PPLOADER = b"[Plugins]\r\nPlugin1 = Hdd:\\PeerPressure\\AnyLink360.xex\r\nPlugin2 = \r\n"


@unittest.skipUnless(os.path.exists(GOOD) and os.path.exists(OTHER), "no AnyLink release file: see tests/fixtures.py")
class TestGuards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(local_state=self.tmp.name)
        with open(GOOD, "rb") as fh:
            self.good = fh.read()
        self.fake = FakeFTP({
            "/Hdd1/pploader.ini": PPLOADER,
            "/Hdd1/PeerPressure/AnyLink360.xex": self.good,
            "/Hdd1/Apps/AnyLink 360/config.ini": b"[x]\r\n",
            "/Hdd1/Games/415607E7/00007000/AAAA": b"hdr",
            "/Hdd1/Games/415607E7/00007000/AAAA.data/Data0000": b"d",
            "/Hdd1/Content/E0000AAAABBBBCCC/415607F7/00000001/save": b"save",
        })
        self.con = Console(cfg)
        self.con._ftp = self.fake
        self.s = Safety(self.con)

    def tearDown(self):
        self.con._ftp = None
        self.tmp.cleanup()

    def test_session_start_backs_up_saves(self):
        from xbdsm import saves
        self.s.save_known_good("t")
        self.s.start_session("t")
        names = saves.backups(self.con)
        self.assertEqual(len(names), 1)
        man = saves.load_manifest(self.con, names[0])
        p = "/Hdd1/Content/E0000AAAABBBBCCC/415607F7/00000001/save"
        self.assertIn(p, man["files"])
        with open(os.path.join(saves.root(self.con), names[0], *man["files"][p]["local"].split("/")), "rb") as fh:
            self.assertEqual(fh.read(), b"save")
        self.assertEqual(self.fake.writes, [])          # read-only
        self.assertEqual(saves.changes(self.con), [])
        saves.backup(self.con, log=lambda *a: None)     # nothing changed: no second copy
        self.assertEqual(len(saves.backups(self.con)), 1)

    def test_debug_monitor_only_in_sessions(self):
        self.fake.files["/Hdd1/PeerPressure/xbdm.xex"] = b"xbdm"
        self.s.save_known_good("t")
        self.assertFalse(self.s.debug_loaded())
        st = self.s.start_session("t")
        self.assertTrue(st["debug_added"])
        self.assertTrue(self.s.debug_loaded())
        self.s.end_session(log=lambda *a: None)            # known-good back: no debug monitor
        self.assertFalse(self.s.debug_loaded())
        self.s.start_session("t")
        man = self.s.keep_session("kept")                  # kept setup never includes it
        self.assertFalse(self.s.debug_loaded())
        self.assertNotIn("/Hdd1/PeerPressure/xbdm.xex", man["files"])

    def test_locked_save_does_not_block_session(self):
        from xbdsm import saves
        p = "/Hdd1/Content/E0000AAAABBBBCCC/415607F7/00000001/save"
        saves.backup(self.con, log=lambda *a: None)              # a first copy exists
        real = self.fake.sendcmd

        def locked(c):                                          # like a signed-in profile
            if p in c or c.endswith(" save"):
                raise ftplib.error_perm("550 Could not open file.  Error:  5")
            return real(c)
        self.fake.sendcmd = locked
        lines = []
        man = saves.backup(self.con, log=lines.append)
        self.assertEqual(man["locked"], [p])
        self.assertTrue(man["files"][p]["locked"])              # previous copy kept
        self.assertIn("previous copy kept", lines[0])
        self.s.save_known_good("t")
        self.s.start_session("t")                               # not blocked

    def test_known_good_refreshes_usb_stick(self):
        stick = os.path.join(self.tmp.name, "usb")
        os.makedirs(stick)
        self.s.cfg.recovery_usb = stick
        self.assertIsNone(self.s.usb_status())                 # no known-good yet
        self.s.save_known_good("t")
        with open(os.path.join(stick, "pploader.ini"), "rb") as fh:
            self.assertEqual(fh.read(), PPLOADER)
        self.assertEqual(self.s.usb_status(), "current")
        with open(os.path.join(stick, "pploader.ini"), "wb") as fh:
            fh.write(b"[Plugins]\r\nPlugin1 = Hdd:\\x.xex\r\n")
        self.assertEqual(self.s.usb_status(), "outdated")

    def test_deploy_needs_session(self):
        with self.assertRaises(Refused):
            Deployer(self.con, self.s).deploy(OTHER, log=lambda *a: None)
        self.assertEqual(self.fake.writes, [])

    def test_profile_saves_untouchable(self):
        for op in (lambda: self.con.upload(b"x", "/Hdd1/Content/E0000AAAABBBBCCC/415607F7/00000001/save"),
                   lambda: self.con.delete("/Hdd1/Content/E0000AAAABBBBCCC/415607F7/00000001/save"),
                   lambda: self.con.rmtree("/Hdd1/Content/E0000AAAABBBBCCC"),
                   lambda: self.con.upload(b"x", "/Hdd1/PeerPressure/Dashboard/Data/Databases/content.db")):
            with self.assertRaises(Refused):
                op()
        self.assertEqual(self.fake.writes, [])

    def test_delete_game_needs_its_name(self):
        g = games.Game("/Hdd1/Games/415607E7", "415607E7", "Guitar Hero II", "GOD", "Games")
        with self.assertRaises(SystemExit):
            games.delete(self.con, g, "Guitar Hero III", log=lambda *a: None)
        self.assertEqual(self.fake.writes, [])

    def test_session_round_trip_restores_known_good(self):
        self.s.save_known_good("test")
        self.assertEqual(self.s.compare(), [])
        self.s.start_session("try a build")
        d = Deployer(self.con, self.s)
        d.deploy(OTHER, log=lambda *a: None)
        self.con.upload(b"[Plugins]\r\nPlugin1 = \r\n", "/Hdd1/pploader.ini")
        self.assertNotEqual(self.s.compare(), [])
        self.assertEqual(self.s.end_session(log=lambda *a: None), [])
        self.assertEqual(self.fake.files["/Hdd1/PeerPressure/AnyLink360.xex"], self.good)
        self.assertEqual(self.fake.files["/Hdd1/pploader.ini"], PPLOADER)
        self.assertIsNone(self.s.session())

    def test_keep_then_go_back(self):
        self.s.save_known_good("plain")
        self.s.start_session("")
        self.con.upload(b"[Plugins]\r\nPlugin1 = Hdd:\\PeerPressure\\AnyLink360.xex\r\nPlugin2 = Hdd:\\PeerPressure\\x.xex\r\n",
                        "/Hdd1/pploader.ini")
        self.con.upload(b"xbdm", "/Hdd1/PeerPressure/x.xex")
        man = self.s.keep_session("with x")
        self.assertIn("/Hdd1/PeerPressure/x.xex", man["files"])
        self.assertIsNone(self.s.session())
        self.assertEqual(self.s.compare(), [])
        old = [n for n, _ in self.s.saved_states() if n != "known-good"]
        self.assertEqual(len(old), 1)
        self.s.use_saved(old[0])
        self.assertEqual(self.s.restore(log=lambda *a: None), [])
        self.assertEqual(self.fake.files["/Hdd1/pploader.ini"], PPLOADER)

    def test_rollback(self):
        self.s.save_known_good()
        self.s.start_session("")
        d = Deployer(self.con, self.s)
        d.deploy(OTHER, log=lambda *a: None)
        d.rollback(log=lambda *a: None)
        self.assertEqual(self.fake.files["/Hdd1/PeerPressure/AnyLink360.xex"], self.good)

    def test_broken_build_refused(self):
        self.s.save_known_good()
        self.s.start_session("")
        bad = bytearray(self.good)
        bad[0x3100] ^= 1
        p = os.path.join(self.tmp.name, "bad.xex")
        with open(p, "wb") as fh:
            fh.write(bad)
        n = len(self.fake.writes)
        with self.assertRaises(SystemExit):
            Deployer(self.con, self.s).deploy(p, log=lambda *a: None)
        self.assertEqual(self.fake.writes[n:], [])


if __name__ == "__main__":
    unittest.main()
