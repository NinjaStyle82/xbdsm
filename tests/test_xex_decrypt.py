"""xex.decrypt on a small XEX2 built here (devkit key), no console or fixtures needed"""
import hashlib
import struct
import unittest

from xbdsm import xex

try:
    from Crypto.Cipher import AES
except ImportError:                      # optional dependency
    AES = None

PE, SEC, FF = 0x400, 0x100, 0x40


def build(key=xex.DEVKIT_KEY, damage=False):
    img = bytearray(b"MZ" + bytes(range(256)) * 15)
    img += bytes(0x1000 - len(img))
    d = bytearray(PE)
    d[:24] = struct.pack(">4sIIIII", b"XEX2", 0, PE, 0, SEC, 1)
    d[24:32] = struct.pack(">II", 0x3FF, FF)
    d[FF:FF + 16] = struct.pack(">IHHII", 16, 1, 1, len(img), 0)
    d[SEC:SEC + 8] = struct.pack(">II", 0x200, len(img))
    d[SEC + 0x108:SEC + 0x114] = struct.pack(">III", 0x174, xex.SMALL_PAGES, 0x82000000)
    d[SEC + 0x150:SEC + 0x160] = bytes(range(16))                   # file key
    d[SEC + 0x180:SEC + 0x184] = struct.pack(">I", 1)
    desc = SEC + 0x184
    d[desc:desc + 4] = struct.pack(">I", (1 << 4) | 1)
    d[SEC + 0x114:SEC + 0x128] = hashlib.sha1(bytes(img) + bytes(d[desc:desc + 24])).digest()
    session = AES.new(key, AES.MODE_ECB).decrypt(bytes(range(16)))
    plain = bytes(img)
    if damage:
        img[100] ^= 1
    return bytes(d) + AES.new(session, AES.MODE_CBC, bytes(16)).encrypt(bytes(img)), plain


@unittest.skipIf(AES is None, "pycryptodome not installed")
class Decrypt(unittest.TestCase):
    def test_devkit_and_retail(self):
        for key, name in ((xex.DEVKIT_KEY, "devkit"), (xex.RETAIL_KEY, "retail")):
            data, plain = build(key)
            out, used = xex.decrypt(data)
            self.assertEqual(used, name)
            self.assertEqual(out[PE:], plain)
            self.assertEqual(struct.unpack(">H", out[FF + 4:FF + 6])[0], 0)
            s = xex.parse_security(out[:PE], SEC)
            o = s.digest_off
            self.assertEqual(out[o:o + 20], hashlib.sha1(out[o + 24:s.header_size] + out[:SEC + 8]).digest())
            with self.assertRaises(ValueError):                    # already decrypted
                xex.decrypt(out)

    def test_damaged_image_refused(self):
        with self.assertRaises(ValueError):
            xex.decrypt(build(damage=True)[0])


if __name__ == "__main__":
    unittest.main()
