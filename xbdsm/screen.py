"""Is the console showing what we expect? Compare a screenshot with a reference image.

Both are shrunk to a small thumbnail (averaging blocks of pixels), so animation, video noise
and small moving parts barely count; the score is the mean difference per colour channel,
0 (same) .. 255. Cells dark in both are left out. Two screenshots of the same menu score
under 10; different screens score 25 and up.
Reference images are PNGs, normally screenshots the tool saved itself; `region` limits the
check to part of the screen (a menu, a logo) given as x,y,w,h in the reference's pixels.
"""
import struct
import zlib
from typing import Optional, Tuple

THUMB = (48, 27)
DEFAULT_WITHIN = 15.0

Image = Tuple[int, int, bytes]          # width, height, RGB rows


def read_png(data: bytes) -> Image:
    """8-bit RGB/RGBA PNGs (what this tool writes, and most screenshots); Pillow for others"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, w = 8, b"", None
    while pos < len(data):
        n, t = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if t == b"IHDR":
            w, h, depth, ctype, _c, _f, interlace = struct.unpack(">IIBBBBB", body)
        elif t == b"IDAT":
            idat += body
        pos += 12 + n
    if w is None or depth != 8 or ctype not in (2, 6) or interlace:
        return _read_with_pillow(data)
    bpp = 3 if ctype == 2 else 4
    raw = zlib.decompress(idat)
    stride = w * bpp
    out = bytearray()
    prev = bytearray(stride)
    i = 0
    for _y in range(h):
        f = raw[i]
        line = bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            c = prev[x - bpp] if x >= bpp else 0
            if f == 1:
                line[x] = (line[x] + a) & 255
            elif f == 2:
                line[x] = (line[x] + b) & 255
            elif f == 3:
                line[x] = (line[x] + (a + b) // 2) & 255
            elif f == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        prev = line
        if bpp == 3:
            out += line
        else:
            for x in range(0, stride, 4):
                out += line[x:x + 3]
    return w, h, bytes(out)


def _read_with_pillow(data: bytes) -> Image:
    import io
    try:
        from PIL import Image as PILImage
    except ImportError:
        raise ValueError("this PNG needs Pillow (pip install pillow)")
    im = PILImage.open(io.BytesIO(data)).convert("RGB")
    return im.width, im.height, im.tobytes()


def crop(img: Image, region: Optional[Tuple[int, int, int, int]]) -> Image:
    if not region:
        return img
    w, h, rgb = img
    x0, y0, rw, rh = region
    x0, y0 = max(0, min(x0, w - 1)), max(0, min(y0, h - 1))
    rw, rh = max(1, min(rw, w - x0)), max(1, min(rh, h - y0))
    rows = [rgb[((y0 + y) * w + x0) * 3:((y0 + y) * w + x0 + rw) * 3] for y in range(rh)]
    return rw, rh, b"".join(rows)


def thumb(img: Image, size=THUMB) -> list:
    w, h, rgb = img
    tw, th = size
    out = []
    for ty in range(th):
        y0, y1 = ty * h // th, max((ty + 1) * h // th, ty * h // th + 1)
        for tx in range(tw):
            x0, x1 = tx * w // tw, max((tx + 1) * w // tw, tx * w // tw + 1)
            sums = [0, 0, 0]
            n = 0
            for y in range(y0, y1, max((y1 - y0) // 4, 1)):           # sample, don't sum all
                row = (y * w) * 3
                for x in range(x0, x1, max((x1 - x0) // 4, 1)):
                    p = row + x * 3
                    sums[0] += rgb[p]
                    sums[1] += rgb[p + 1]
                    sums[2] += rgb[p + 2]
                    n += 1
            out.extend(s / n for s in sums)
    return out


def scale_region(region, ref: Image, shot: Image):
    """a region in the reference's pixels, for a screenshot of another size"""
    if not region:
        return None
    sx, sy = shot[0] / ref[0], shot[1] / ref[1]
    x, y, w, h = region
    return round(x * sx), round(y * sy), max(1, round(w * sx)), max(1, round(h * sy))


DARK = 24          # a thumbnail cell this dark in both pictures says nothing


def difference(shot: Image, ref: Image, region=None) -> float:
    """0 (same picture) .. 255; region in the reference's pixels. Cells dark in both pictures
    are left out, so two different logos on black don't count as a match."""
    a = thumb(crop(shot, scale_region(region, ref, shot)))
    b = thumb(crop(ref, region))
    diffs = []
    for i in range(0, len(a), 3):
        if max(a[i:i + 3]) > DARK or max(b[i:i + 3]) > DARK:
            diffs.extend(abs(p - q) for p, q in zip(a[i:i + 3], b[i:i + 3]))
    if not diffs:                                # both black
        return 0.0
    return sum(diffs) / len(diffs)


def parse_region(s: Optional[str]):
    if not s:
        return None
    parts = [int(v) for v in s.split(",")]
    if len(parts) != 4:
        raise ValueError("region is x,y,w,h")
    return tuple(parts)


def wait_for(x, ref: Image, within: float = DEFAULT_WITHIN, region=None, timeout: float = 30,
             every: float = 1.0):
    """poll screenshots until one matches ref; (matched, best score, that screenshot)"""
    import time
    from .screenshot import to_image
    t0 = time.time()
    best, best_img = None, None
    while True:
        img = to_image(x.screenshot_raw())
        d = difference(img, ref, region)
        if best is None or d < best:
            best, best_img = d, img
        if d <= within or time.time() - t0 >= timeout:
            return d <= within, round(best, 1), best_img
        time.sleep(every)


def write_png(img: Image) -> bytes:
    from .screenshot import png
    return png(img[2], img[0], img[1])

