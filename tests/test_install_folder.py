"""games install-folder (homebrew or an extracted game from this PC) and the XEX page size;
no console"""
import os
import struct
import tempfile
import unittest
from types import SimpleNamespace

from xbdsm import games, xex


class FakeConsole:
    def __init__(self, have=()):
        self.cfg = SimpleNamespace(games_dir="/Hdd1/Games")
        self.have, self.sent = set(have), []

    def size(self, path):
        if path in self.have:
            return 1
        raise RuntimeError("550 No such directory")       # what the console says for a new folder

    def upload(self, src, path, verify=True, progress=None):
        assert verify
        self.sent.append(path)


def folder(files):
    d = tempfile.mkdtemp()
    for rel, data in files.items():
        p = os.path.join(d, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)
    return d


class InstallFolder(unittest.TestCase):
    def test_copies_xex_first(self):
        d = folder({"default.xex": b"XEX2", "data/sys/font.bin": b"x"})
        con = FakeConsole()
        dest = games.install_folder(con, d, "Emu 1.0", log=lambda m: None)
        self.assertEqual(dest, "/Hdd1/Games/Emu 1.0")
        self.assertEqual(con.sent, ["/Hdd1/Games/Emu 1.0/default.xex", "/Hdd1/Games/Emu 1.0/data/sys/font.bin"])

    def test_refusals(self):
        d = folder({"default.xex": b"XEX2"})
        with self.assertRaises(ValueError):                 # already there
            games.install_folder(FakeConsole({"/Hdd1/Games/Emu/default.xex"}), d, "Emu", log=lambda m: None)
        with self.assertRaises(ValueError):                 # no default.xex
            games.install_folder(FakeConsole(), folder({"a.txt": b""}), "Emu", log=lambda m: None)
        for bad in ("a,b", "x" * 43, "../up"):
            with self.assertRaises(ValueError):
                games.install_folder(FakeConsole(), d, bad, log=lambda m: None)


class PageSize(unittest.TestCase):
    def sec(self, flags):
        sec = 0x20
        d = bytearray(0x400)
        d[8:12] = struct.pack(">I", 0x400)
        d[sec + 8 + 0x100:sec + 8 + 0x10C] = struct.pack(">III", 0x174, flags, 0x82000000)
        return xex.parse_security(bytes(d), sec)

    def test_flag_decides(self):
        self.assertEqual(self.sec(0x10000000).page, 0x1000)
        self.assertEqual(self.sec(0).page, 0x10000)


if __name__ == "__main__":
    unittest.main()
