"""Turn an xbdm framebuffer (Xbox 360 tiled 32-bit) into a PNG, without extra packages.

Two 32-bit layouts turn up, and xbdm reports the same format code for both: 8:8:8:8 (Aurora,
most games) and 2:10:10:10 (Halo 3: a little-endian word, red in bits 20-29). The decoder
samples rows both ways and keeps the smoother picture; a wrong guess is noise everywhere."""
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


def _px8888(data, p, ri, gi, bi):
    return data[p + ri], data[p + gi], data[p + bi]


def _px1010102(data, p, *_):
    w = data[p] | data[p + 1] << 8 | data[p + 2] << 16 | data[p + 3] << 24
    return (w >> 22) & 255, (w >> 12) & 255, (w >> 2) & 255


LAYOUTS = {"8888": _px8888, "2101010": _px1010102}


def untile(data: bytes, width: int, height: int, order: str = "bgra", layout: str = "8888",
           rows=None) -> bytes:
    """RGB rows. order: byte order of each 32-bit pixel (8888); layout: see LAYOUTS"""
    ri, gi, bi = order.index("r"), order.index("g"), order.index("b")
    px = LAYOUTS[layout]
    rows = range(height) if rows is None else rows
    out = bytearray(width * len(rows) * 3)
    o = 0
    for y in rows:
        for x in range(width):
            out[o:o + 3] = px(data, tiled_index(x, y, width) * 4, ri, gi, bi)
            o += 3
    return bytes(out)


def roughness(rgb: bytes) -> float:
    """mean difference between neighbouring pixels in a row"""
    return sum(abs(rgb[i] - rgb[i + 3]) for i in range(0, len(rgb) - 3, 7)) / (len(rgb) / 7)


def guess_layout(data: bytes, width: int, height: int, order: str = "bgra") -> str:
    rows = list(range(height // 10, height, max(height // 12, 1)))[:10]
    return min(LAYOUTS, key=lambda l: roughness(untile(data, width, height, order, l, rows)))


def png(rgb: bytes, width: int, height: int) -> bytes:
    raw = b"".join(b"\0" + rgb[y * width * 3:(y + 1) * width * 3] for y in range(height))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def to_image(info: dict, order: str = "bgra", layout: str = ""):
    """(width, height, RGB rows) of an xbdm screenshot"""
    w = int(info["width"].rstrip(","), 0)
    h = int(info["height"].rstrip(","), 0)
    layout = layout or guess_layout(info["data"], w, h, order)
    return w, h, untile(info["data"], w, h, order, layout)


def from_xbdm(info: dict, order: str = "bgra", layout: str = "") -> bytes:
    w = int(info["width"].rstrip(","), 0)
    h = int(info["height"].rstrip(","), 0)
    layout = layout or guess_layout(info["data"], w, h, order)
    return png(untile(info["data"], w, h, order, layout), w, h)
