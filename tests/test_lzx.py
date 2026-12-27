"""LZX decoder: streams built by a small encoder here (verbatim and uncompressed blocks, repeat
offsets, the length tree, more than one 32 KB frame), and an LZX-compressed XEX2 through
xex.decrypt"""
import hashlib
import struct
import unittest

from xbdsm import lzx, xex

WB = 15                                    # window 2^15: 30 position slots, 496 main symbols
MAIN_N = 256 + lzx.POSITION_SLOTS[WB] * 8
MAIN_LENS = [8] * 16 + [9] * (MAIN_N - 16)            # complete: 16/256 + 480/512 = 1
LEN_LENS = [7] * 7 + [8] * 242                         # 7/128 + 242/256 = 1
PRE_LENS = [4] * 16 + [0] * 4


def codes(lens):
    out, code = {}, 0
    for L in range(1, max(lens) + 1):
        for s, l in enumerate(lens):
            if l == L:
                out[s] = (code, L)
                code += 1
        code <<= 1
    return out


MAIN, LENGTH, PRE = codes(MAIN_LENS), codes(LEN_LENS), codes(PRE_LENS)


class Bits:
    def __init__(self):
        self.bits = []
        self.raw = bytearray()

    def put(self, v, n):
        self.bits += [(v >> (n - 1 - i)) & 1 for i in range(n)]

    def sym(self, table, s):
        self.put(*table[s])

    def words(self):
        out = bytearray()
        for i in range(0, len(self.bits), 16):
            w = int("".join(map(str, self.bits[i:i + 16])).ljust(16, "0"), 2)
            out += struct.pack("<H", w)
        return out

    def pad16(self, at_least_one=False):
        k = -len(self.bits) % 16
        if k == 0 and at_least_one:
            k = 16
        self.put(0, k)

    def flush_raw(self, data):
        """uncompressed block payload: the bit stream so far, then raw bytes"""
        self.raw += self.words() + data
        self.bits = []

    def data(self):
        return bytes(self.raw + self.words())


def lens(b, values, prev):
    for _ in range(20):
        b.put(PRE_LENS[_], 4)
    for v, p in zip(values, prev):                     # sent as (previous - new) mod 17
        b.sym(PRE, (p - v) % 17)


def verbatim(b, ops, start, first):
    """ops: ('lit', byte) / ('match', slot, length, extra bits value); returns bytes produced"""
    n = sum(1 if o[0] == "lit" else o[2] for o in ops)
    b.put(1, 3)
    b.put(n >> 8, 16)
    b.put(n & 0xFF, 8)
    z = [0] * MAIN_N
    lens(b, MAIN_LENS[:256], z if first else MAIN_LENS[:256])
    lens(b, MAIN_LENS[256:], z if first else MAIN_LENS[256:])
    lens(b, LEN_LENS, z if first else LEN_LENS)
    pos = start
    for o in ops:
        if o[0] == "lit":
            b.sym(MAIN, o[1])
            pos += 1
        else:
            _, slot, length, extra = o
            f = length - 2
            b.sym(MAIN, 256 + slot * 8 + min(f, 7))
            if f >= 7:
                b.sym(LENGTH, f - 7)
            if slot >= 4:
                b.put(extra, lzx.EXTRA_BITS[slot])
            pos += length
        if pos % lzx.FRAME == 0:
            b.pad16()
    return n


def reference(ops, out, r):
    for o in ops:
        if o[0] == "lit":
            out.append(o[1])
            continue
        _, slot, length, extra = o
        if slot == 0:
            off = r[0]
        elif slot in (1, 2):
            off = r[slot]
            r[slot] = r[0]
            r[0] = off
        elif slot == 3:
            off = 1
            r[:] = [1, r[0], r[1]]
        else:
            off = lzx.POSITION_BASE[slot] - 2 + extra
            r[:] = [off, r[0], r[1]]
        for _ in range(length):
            out.append(out[-off])


def runs(n):
    """slot-3 matches (offset 1) covering n bytes, each 2..257 long"""
    out = []
    while n:
        k = min(257, n)
        if n - k == 1:
            k -= 2
        out.append(("match", 3, k, 0))
        n -= k
    return out


def stream():
    ops = [("lit", 97), ("lit", 98), ("lit", 99), ("match", 4, 9, 1),     # offset 3
           ("lit", 120), ("match", 3, 19, 0),                              # offset 1, length tree
           ("match", 1, 3, 0), ("match", 0, 5, 0)]                         # repeat offsets
    out, r = bytearray(), [1, 1, 1]
    reference(ops, out, r)
    b = Bits()
    b.put(0, 1)                                         # no Intel E8 translation
    verbatim(b, ops, 0, True)
    start = len(out)                                    # a block running into frame 1
    big = [("lit", 7)] + runs(lzx.FRAME - start - 1) + [("lit", 1), ("lit", 2), ("match", 3, 100, 0)]
    reference(big, out, r)
    verbatim(b, big, start, False)
    raw = bytes(range(33)) * 3                          # odd length: a pad byte follows
    b.put(3, 3)
    b.put(len(raw) >> 8, 16)
    b.put(len(raw) & 0xFF, 8)
    b.pad16(at_least_one=True)
    b.flush_raw(struct.pack("<III", 1, 1, 1) + raw + b"\0")
    out += raw
    start = len(out)
    need = -(start + 1) % 0x1000                       # end on a 4 KB page, as an image does
    tail = [("lit", 5)] + runs(need if need >= 2 else need + 0x1000)
    reference(tail, out, [1, 1, 1])
    verbatim(b, tail, start, False)
    return b.data(), bytes(out)


class Lzx(unittest.TestCase):
    def test_round_trip(self):
        data, want = stream()
        self.assertGreater(len(want), lzx.FRAME)
        self.assertEqual(lzx.decompress(data, len(want), WB), want)

    def test_damage_refused(self):
        data, want = stream()
        with self.assertRaises(lzx.LzxError):
            lzx.decompress(data[:40], len(want), WB)
        with self.assertRaises(lzx.LzxError):
            lzx.decompress(data, len(want), 14)


PE, SEC, FF = 0x400, 0x100, 0x40


def lzx_xex(damage=False):
    payload, img = stream()
    img = bytearray(img)
    chunks = b"".join(struct.pack(">H", len(payload[i:i + 0x8000])) + payload[i:i + 0x8000]
                      for i in range(0, len(payload), 0x8000)) + b"\0\0"
    block = struct.pack(">I", 0) + bytes(20) + chunks           # the only block: next size 0
    d = bytearray(PE)
    d[:24] = struct.pack(">4sIIIII", b"XEX2", 0, PE, 0, SEC, 1)
    d[24:32] = struct.pack(">II", 0x3FF, FF)
    d[FF:FF + 36] = struct.pack(">IHHII", 36, 0, 2, 1 << WB, len(block)) + hashlib.sha1(block).digest()
    d[SEC:SEC + 8] = struct.pack(">II", 0x200, len(img))
    d[SEC + 0x108:SEC + 0x114] = struct.pack(">III", 0x174, xex.SMALL_PAGES, 0x82000000)
    pages = len(img) // 0x1000
    d[SEC + 0x180:SEC + 0x184] = struct.pack(">I", 1)
    desc = SEC + 0x184
    d[desc:desc + 4] = struct.pack(">I", (pages << 4) | 1)
    d[SEC + 0x114:SEC + 0x128] = hashlib.sha1(bytes(img) + bytes(d[desc:desc + 24])).digest()
    if damage:
        block = block[:-5] + b"\x55" + block[-4:]
    return bytes(d) + block, bytes(img)


class LzxXex(unittest.TestCase):
    def test_decompress_to_basic(self):
        data, img = lzx_xex()
        out, how = xex.decrypt(data)
        self.assertEqual(how, "lzx")
        x = xex.Xex(out)
        self.assertEqual(bytes(x.image), img)
        self.assertEqual(x.check_hashes(), (True, True))
        size = struct.unpack(">I", out[FF:FF + 4])[0]               # the loader wants a last word of 0
        self.assertEqual(out[FF + size - 4:FF + size], bytes(4))

    def test_damaged_block_refused(self):
        with self.assertRaises(ValueError):
            xex.decrypt(lzx_xex(damage=True)[0])


if __name__ == "__main__":
    unittest.main()
