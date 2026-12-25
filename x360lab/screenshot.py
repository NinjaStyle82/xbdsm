"""Turn an xbdm framebuffer (Xbox 360 tiled 32-bit) into a PNG, without extra packages."""
import struct
import zlib


def tiled_index(x: int, y: int, width: int, log_bpp: int = 2) -> int:
    """element index of (x, y) in a tiled 2D surface (XGAddress2DTiledOffset)"""
    aligned = (width + 31) & ~31
    macro = ((y >> 5) * (aligned >> 5)) << (log_bpp + 7)
    micro = ((y & 6) << 2) << log_bpp
    base = macro + ((micro & ~15) << 1) + (micro & 15) + ((y & 8) << (3 + log_bpp)) + ((y & 1) << 4)
    macro = (x >> 5) << (log_bpp + 7)
    micro = (x & 7) << log_bpp
    off = base + macro + ((micro & ~15) << 1) + (micro & 15)
    byte = (((off & ~0x1FF) << 3) + ((off & 0x1C0) << 2) + (off & 0x3F)
            + ((y & 16) << 7) + (((((y & 8) >> 2) + (x >> 3)) & 3) << 6))
    return byte >> log_bpp


def untile(data: bytes, width: int, height: int, order: str = "bgra") -> bytes:
    """RGB rows. order: byte order of each 32-bit pixel in the dump"""
    ri, gi, bi = order.index("r"), order.index("g"), order.index("b")
    out = bytearray(width * height * 3)
    o = 0
    for y in range(height):
        for x in range(width):
            p = tiled_index(x, y, width) * 4
            out[o] = data[p + ri]
            out[o + 1] = data[p + gi]
            out[o + 2] = data[p + bi]
            o += 3
    return bytes(out)


def png(rgb: bytes, width: int, height: int) -> bytes:
    raw = b"".join(b"\0" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def from_xbdm(info: dict, order: str = "bgra") -> bytes:
    w = int(info["width"].rstrip(","), 0)
    h = int(info["height"].rstrip(","), 0)
    return png(untile(info["data"], w, h, order), w, h)
