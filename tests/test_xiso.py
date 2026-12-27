"""xiso: a tiny XDVDFS image built here"""
import os
import struct
import tempfile
import unittest

from xbdsm import xiso

S = xiso.SECTOR


def entry(name, sector, size, attr, left=0, right=0):
    b = struct.pack("<HHIIBB", left, right, sector, size, attr, len(name)) + name.encode()
    return b + b"\xff" * (-len(b) % 4)


def image(base=0, bad_name=False):
    img = bytearray(base + 40 * S)
    vd = base + 32 * S
    img[vd:vd + 28] = xiso.MAGIC + struct.pack("<II", 33, S)
    first = entry("default.xex", 36, 5, 0)
    root = first[:2] + struct.pack("<H", len(first) // 4) + first[4:]       # right -> media
    root += entry("../evil" if bad_name else "media", 34, S, xiso.ATTR_DIR)
    img[base + 33 * S:base + 33 * S + S] = root + b"\xff" * (S - len(root))
    sub = entry("a.bin", 37, 3, 0)
    img[base + 34 * S:base + 35 * S] = sub + b"\xff" * (S - len(sub))
    img[base + 36 * S:base + 36 * S + 5] = b"XEX2!"
    img[base + 37 * S:base + 37 * S + 3] = b"abc"
    return bytes(img)


class Xiso(unittest.TestCase):
    def write(self, data):
        fd, p = tempfile.mkstemp(suffix=".iso")
        os.write(fd, data)
        os.close(fd)
        self.addCleanup(os.remove, p)
        return p

    def test_list_and_extract(self):
        for base in (0, 0x2080000):
            with xiso.Xiso(self.write(image(base))) as x:
                self.assertEqual(x.base, base)
                paths = sorted(e.path for e in x.entries())
                self.assertEqual(paths, ["default.xex", "media", "media/a.bin"])
                with tempfile.TemporaryDirectory() as d:
                    self.assertEqual(x.extract(d), 2)
                    self.assertEqual(open(os.path.join(d, "default.xex"), "rb").read(), b"XEX2!")
                    self.assertEqual(open(os.path.join(d, "media", "a.bin"), "rb").read(), b"abc")

    def test_refusals(self):
        with self.assertRaises(xiso.XisoError):
            xiso.Xiso(self.write(bytes(40 * S)))                  # no volume
        with xiso.Xiso(self.write(image(bad_name=True))) as x:
            with self.assertRaises(xiso.XisoError):
                list(x.entries())


if __name__ == "__main__":
    unittest.main()
