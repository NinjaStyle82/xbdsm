"""the title ID read from a XEX2 header's execution info (used for extracted games whose folder
isn't named after it), and the cache that keeps it from being read twice; no console"""
import json
import os
import struct
import tempfile
import types
import unittest

from xbdsm import games, xex


def header(title_id: int, extra_keys=(0x00010001, 0x000183FF)) -> bytes:
    """XEX2 magic, flags, PE offset, reserved, security offset, optional header count, then
    (key, value) pairs; the execution info's 24 bytes sit after them"""
    keys = list(extra_keys) + [xex.EXECUTION_INFO]
    exec_at = 0x18 + 8 * len(keys)
    pairs = b"".join(struct.pack(">II", k, exec_at if k == xex.EXECUTION_INFO else 0) for k in keys)
    info = struct.pack(">IIIIBBBBI", 0x12345678, 0x00010002, 0, title_id, 2, 0, 1, 1, 0)
    return b"XEX2" + struct.pack(">IIIII", 0, 0x3000, 0, 0x100, len(keys)) + pairs + info


class TitleIdOf(unittest.TestCase):
    def test_reads_it(self):
        self.assertEqual(xex.title_id_of(header(0x4D5307E6)), "4D5307E6")

    def test_not_a_xex_or_too_short(self):
        self.assertIsNone(xex.title_id_of(b"MZ" + bytes(100)))
        self.assertIsNone(xex.title_id_of(header(0x4D5307E6)[:40]))
        self.assertIsNone(xex.title_id_of(header(1, extra_keys=())[:0x18] + bytes(8)))


class FakeCon:
    def __init__(self, data):
        self.data, self.reads = data, 0
        self.cfg = types.SimpleNamespace(state_dir=tempfile.mkdtemp())

    def listdir(self, folder):
        return [types.SimpleNamespace(name="default.xex", is_dir=False, size=len(self.data))]

    def read_head(self, path, size):
        self.reads += 1
        return self.data[:size]


class Cached(unittest.TestCase):
    def test_read_once(self):
        con = FakeCon(header(0x4D5307E6) + bytes(1000))
        self.assertEqual(games.extracted_title_id(con, "/Hdd1/Games/Halo 3"), "4D5307E6")
        self.assertEqual(games.extracted_title_id(con, "/Hdd1/Games/Halo 3"), "4D5307E6")
        self.assertEqual(con.reads, 1)
        with open(os.path.join(con.cfg.state_dir, "cache", "title-ids.json")) as fh:
            self.assertIn("/Hdd1/Games/Halo 3/default.xex|", next(iter(json.load(fh))))


if __name__ == "__main__":
    unittest.main()
