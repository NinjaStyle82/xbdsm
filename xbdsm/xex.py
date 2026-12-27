"""XEX2 images: load an unencrypted, basic-compressed XEX2 (the PeerPressure plugin builds),
patch its in-memory image, and write it back with the page hash chain and header digest
recomputed (the loader rejects a file whose hashes don't match; the RSA signature is not
checked by PeerPressure).

Security info layout (from the security info offset `sec`):
  +0x000 header size, +0x004 image size, +0x008 RSA signature (0x100)
  +0x108 image info size, flags, load address   (img_hash_off = sec + 0x114)
  image hash (20), import table count (4), import digest (20), media id (16), aes key (16),
  export table (4), header digest (20), region (4), allowed media (4),
  page descriptor count (4), then 24-byte descriptors: info word (pages << 4 | flags), SHA1
Page hash chain: hash(block i) = SHA1(block i data + descriptor i); descriptor i-1 holds
hash(block i), the image hash holds hash(block 0).
Header digest = SHA1(file[digest_off + 24 : header_size] + file[0 : sec + 8]).
"""
import hashlib
import struct
from dataclasses import dataclass
from typing import List, Optional, Tuple

PAGE = 0x1000                # small pages; images without the flag below use 64 KB pages
SMALL_PAGES = 0x10000000     # security info image flags: 4 KB pages


@dataclass
class Security:
    sec: int
    header_size: int
    image_size: int
    load: int
    img_hash_off: int
    digest_off: int
    descs: List[int]
    page: int = PAGE


def parse_security(d: bytes, sec: int) -> Security:
    header_size = struct.unpack(">I", d[8:12])[0]
    image_size = struct.unpack(">I", d[sec + 4:sec + 8])[0]
    p = sec + 8 + 0x100
    _info_size, flags, load = struct.unpack(">III", d[p:p + 12])
    img_hash_off = p + 12
    digest_off = img_hash_off + 20 + 4 + 20 + 16 + 16 + 4
    q = digest_off + 20 + 4 + 4
    count = struct.unpack(">I", d[q:q + 4])[0]
    descs = [q + 4 + 24 * i for i in range(count)]
    # the plugin builds set the flag (4 KB pages); an image without it uses 64 KB pages
    # (HarissaCube 0.2.x at 0x82000000: 1,106 descriptors for 17,696 4 KB pages of image)
    page = PAGE if flags & SMALL_PAGES else 0x10000
    return Security(sec, header_size, image_size, load, img_hash_off, digest_off, descs, page)


class Xex:
    def __init__(self, data: bytes, name: str = "?"):
        self.name = name
        self.file = bytearray(data)
        d = self.file
        magic, _flags, self.pe_off, _r, self.sec_off, nopt = struct.unpack(">4sIIIII", d[:24])
        if magic != b"XEX2":
            raise ValueError(f"{name}: not an XEX2 file")
        self.opts = dict(struct.unpack(">II", d[24 + 8 * i:32 + 8 * i]) for i in range(nopt))
        self.base = self.opts.get(0x10201)
        ff = self.opts[0x3FF]
        size, enc, comp = struct.unpack(">IHH", d[ff:ff + 8])
        if enc != 0 or comp != 1:
            raise ValueError(f"{name}: only unencrypted, basic-compressed XEX2 is supported "
                             f"(encryption {enc}, compression {comp})")
        self.fmap: List[Tuple[int, int, int]] = []   # (image offset, file offset, length)
        img = bytearray()
        fo = self.pe_off
        for i in range((size - 8) // 8):
            ds, zs = struct.unpack(">II", d[ff + 8 + 8 * i:ff + 16 + 8 * i])
            self.fmap.append((len(img), fo, ds))
            img += d[fo:fo + ds]
            fo += ds
            img += b"\0" * zs
        self.image = img
        self.security = parse_security(bytes(d), self.sec_off)

    @classmethod
    def load(cls, path: str) -> "Xex":
        with open(path, "rb") as fh:
            return cls(fh.read(), path)

    # ---- image access by virtual address ----
    def off(self, va: int) -> int:
        o = va - self.base
        if not 0 <= o < len(self.image):
            raise ValueError(f"{va:08X} outside the image")
        return o

    def word(self, va: int) -> int:
        o = self.off(va)
        return struct.unpack(">I", self.image[o:o + 4])[0]

    def set_word(self, va: int, w: int):
        o = self.off(va)
        self.image[o:o + 4] = struct.pack(">I", w & 0xFFFFFFFF)

    def read(self, va: int, n: int) -> bytes:
        o = self.off(va)
        return bytes(self.image[o:o + n])

    def write(self, va: int, data: bytes):
        o = self.off(va)
        self.image[o:o + len(data)] = data

    def file_backed(self, va: int, n: int) -> bool:
        """True if [va, va+n) lies in data stored in the file (not zero-fill)"""
        o = self.off(va)
        return any(i0 <= o and o + n <= i0 + ln for i0, _f, ln in self.fmap)

    # ---- hashes ----
    def _blocks(self):
        out, off = [], 0
        for p in self.security.descs:
            info = struct.unpack(">I", self.file[p:p + 4])[0]
            out.append((p, off, info >> 4))
            off += (info >> 4) * self.security.page
        return out

    def check_hashes(self) -> Tuple[bool, bool]:
        """(page chain ok, header digest ok) for the file as it is"""
        s, d = self.security, bytes(self.file)
        bl = self._blocks()
        pg = s.page
        img = bytes(self._image_from_file()) + b"\0" * max(0, bl[-1][1] + bl[-1][2] * pg - len(self.image))
        want = d[s.img_hash_off:s.img_hash_off + 20]
        chain = True
        for p, off, n in bl:
            if hashlib.sha1(img[off:off + n * pg] + d[p:p + 24]).digest() != want:
                chain = False
                break
            want = d[p + 4:p + 24]
        digest = hashlib.sha1(d[s.digest_off + 24:s.header_size] + d[0:s.sec + 8]).digest() == \
            d[s.digest_off:s.digest_off + 20]
        return chain, digest

    def _image_from_file(self) -> bytearray:
        img = bytearray(len(self.image))
        for i0, f0, n in self.fmap:
            img[i0:i0 + n] = self.file[f0:f0 + n]
        return img

    def build(self) -> bytes:
        """the file with the patched image written back and every hash recomputed"""
        chain, digest = Xex(bytes(self.file), self.name).check_hashes()
        if not (chain and digest):
            raise ValueError(f"{self.name}: source hashes don't verify (chain {chain}, digest {digest}); "
                             "refusing to rehash a layout I don't understand")
        out = self.file
        for i0, f0, n in self.fmap:
            out[f0:f0 + n] = self.image[i0:i0 + n]
        # zero-fill regions must stay zero: they aren't stored in the file
        for k, (i0, _f0, n) in enumerate(self.fmap):
            end = self.fmap[k + 1][0] if k + 1 < len(self.fmap) else len(self.image)
            if any(self.image[i0 + n:end]):
                raise ValueError(f"{self.name}: patch writes into zero-fill at image offset "
                                 f"0x{i0 + n:X}..0x{end:X}, which the file doesn't store")
        s = self.security
        bl = self._blocks()
        pg = s.page
        imgp = bytes(self.image) + b"\0" * max(0, bl[-1][1] + bl[-1][2] * pg - len(self.image))
        for idx in range(len(bl) - 1, -1, -1):
            p, off, n = bl[idx]
            h = hashlib.sha1(imgp[off:off + n * pg] + bytes(out[p:p + 24])).digest()
            if idx == 0:
                out[s.img_hash_off:s.img_hash_off + 20] = h
            else:
                q = bl[idx - 1][0]
                out[q + 4:q + 24] = h
        out[s.digest_off:s.digest_off + 20] = hashlib.sha1(
            bytes(out[s.digest_off + 24:s.header_size]) + bytes(out[0:s.sec + 8])).digest()
        res = bytes(out)
        chain, digest = Xex(res, self.name).check_hashes()
        assert chain and digest, "rehash self-check failed"
        return res

    def save(self, path: str):
        data = self.build()
        with open(path, "wb") as fh:
            fh.write(data)
        return data


EXECUTION_INFO = 0x00040006


def title_id_of(head: bytes) -> Optional[str]:
    """the title ID in a XEX2 header's execution info (8 hex, upper); None if `head` (the start
    of the file) isn't a XEX2 or doesn't reach that far"""
    if len(head) < 0x18 or head[:4] != b"XEX2":
        return None
    count = struct.unpack_from(">I", head, 0x14)[0]
    for i in range(min(count, 64)):
        at = 0x18 + i * 8
        if at + 8 > len(head):
            return None
        key, value = struct.unpack_from(">II", head, at)
        if key == EXECUTION_INFO:
            if value + 0x10 > len(head):
                return None
            return f"{struct.unpack_from('>I', head, value + 0x0C)[0]:08X}"
    return None


DEVKIT_KEY = bytes(16)                                       # XEX2 key of devkit builds (XDK imagexex)
RETAIL_KEY = bytes.fromhex("20B185A59D28FDC340583FBB0896BF91")


def decrypt(data: bytes) -> Tuple[bytes, str]:
    """an unencrypted copy of an encrypted, basic-compressed XEX2 (devkit or retail key) and the
    key it used. The image hashes cover the decrypted image, so only the header digest changes.
    Why: PeerPressure loads dev-encrypted builds by telling them apart (apparently by their
    signature); HarissaCube 0.2.1 was refused that way, and its unencrypted copy loads."""
    from Crypto.Cipher import AES                             # pycryptodome
    d = bytearray(data)
    magic, _f, pe_off, _r, sec, nopt = struct.unpack(">4sIIIII", d[:24])
    if magic != b"XEX2":
        raise ValueError("not an XEX2 file")
    hdrs = {struct.unpack(">I", d[24 + 8 * i:28 + 8 * i])[0]: struct.unpack(">I", d[28 + 8 * i:32 + 8 * i])[0]
            for i in range(nopt)}
    ff = hdrs.get(0x3FF)
    if ff is None:
        raise ValueError("no file format header")
    size, enc, comp = struct.unpack(">IHH", d[ff:ff + 8])
    if enc != 1:
        raise ValueError("not encrypted")
    if comp != 1:
        raise ValueError("only basic compression is handled")
    blocks = [struct.unpack(">II", d[ff + i:ff + i + 8]) for i in range(8, size, 8)]
    s = parse_security(bytes(d[:max(sec + 0x200, 0x1000)]), sec)
    raw = bytes(d[pe_off:])
    m = len(raw) // 16 * 16
    for name, k in (("devkit", DEVKIT_KEY), ("retail", RETAIL_KEY)):
        key = AES.new(k, AES.MODE_ECB).decrypt(bytes(d[sec + 0x150:sec + 0x160]))
        dec = AES.new(key, AES.MODE_CBC, bytes(16)).decrypt(raw[:m]) + raw[m:]
        if dec[:2] == b"MZ":
            break
    else:
        raise ValueError("neither the devkit nor the retail key gives a PE image")
    img = bytearray()
    pos = 0
    for a, z in blocks:
        img += dec[pos:pos + a] + bytes(z)
        pos += a
    img += bytes(max(0, s.image_size - len(img)))
    want = bytes(d[s.img_hash_off:s.img_hash_off + 20])
    p = 0
    for i, e in enumerate(s.descs):
        npg = struct.unpack(">I", d[e:e + 4])[0] >> 4
        if hashlib.sha1(bytes(img[p:p + npg * s.page]) + bytes(d[e:e + 24])).digest() != want:
            raise ValueError(f"page hash chain breaks at descriptor {i}: damaged file")
        want = bytes(d[e + 4:e + 24])
        p += npg * s.page
    d[pe_off:] = dec
    d[ff + 4:ff + 6] = struct.pack(">H", 0)
    o = s.digest_off
    d[o:o + 20] = hashlib.sha1(bytes(d[o + 24:s.header_size]) + bytes(d[0:sec + 8])).digest()
    return bytes(d), name
