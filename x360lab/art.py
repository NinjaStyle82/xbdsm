"""Aurora game art (GameData/<TID>_<id>/GC<TID>.asset and friends).

An asset file is 'RXEA', version 1, the data size, then slots of 0x40 bytes from 0x10. A used
slot holds offset/size of its texture data (after the 0x800 header) and a D3D texture header
whose last 6 words are the Xenos fetch constant. Box art (slot 2) is 900x600 DXT5, linear
(not tiled), 1024-texel pitch, bytes swapped in 16-bit words (endian 8in16).

Needs numpy and Pillow (only for this module).
"""
import struct

HEADER = 0x800
SLOT0 = 0x10
SLOT = 0x40


def slots(raw: bytes):
    """[(slot, offset, size, width, height, fmt, pitch, tiled)] for the used slots"""
    out = []
    for i in range((HEADER - SLOT0) // SLOT):
        b = SLOT0 + i * SLOT
        off, size = struct.unpack(">II", raw[b + 4:b + 12])
        if not size:
            continue
        f0, f1, f2 = struct.unpack(">III", raw[b + 0x2C:b + 0x38])
        out.append((i, off, size, (f2 & 0x1FFF) + 1, ((f2 >> 13) & 0x1FFF) + 1, f1 & 0x3F,
                    ((f0 >> 22) & 0x1FF) * 32, f0 >> 31))
    return out


def _swap16(a):
    return a.reshape(-1, 2)[:, ::-1].reshape(-1)


def _c565(c):
    import numpy as np
    return np.stack([((c >> 11) & 31) * 255 // 31, ((c >> 5) & 63) * 255 // 63,
                     (c & 31) * 255 // 31], -1)


def decode_dxt5(data: bytes, w: int, h: int, pitch: int):
    import numpy as np
    bw, bh = pitch // 4, (h + 3) // 4
    a = _swap16(np.frombuffer(data[:bw * bh * 16], np.uint8)).reshape(bh, bw, 16).astype(np.int64)
    c0 = a[..., 8] | (a[..., 9] << 8)
    c1 = a[..., 10] | (a[..., 11] << 8)
    idx = a[..., 12] | (a[..., 13] << 8) | (a[..., 14] << 16) | (a[..., 15] << 24)
    C0, C1 = _c565(c0), _c565(c1)
    pal = np.stack([C0, C1, (2 * C0 + C1) // 3, (C0 + 2 * C1) // 3], 2)   # bh,bw,4,3
    img = np.zeros((bh * 4, bw * 4, 3), np.uint8)
    for p in range(16):
        i = (idx >> (2 * p)) & 3
        col = np.take_along_axis(pal, i[..., None, None].repeat(3, -1), 2)[:, :, 0]
        img[p // 4::4, p % 4::4] = col
    return img[:h, :w]


def encode_dxt5(rgb, pitch: int, rows: int) -> bytes:
    """rgb: HxWx3 uint8. Opaque DXT5, colors fitted per block between the block's
    extremes along its main axis. rows: block rows the buffer holds."""
    import numpy as np
    h, w, _ = rgb.shape
    bw, bh = pitch // 4, rows
    pad = np.zeros((bh * 4, bw * 4, 3), np.float64)
    pad[:h, :w] = rgb
    if w < bw * 4:
        pad[:h, w:] = rgb[:, -1:]
    blk = pad.reshape(bh, 4, bw, 4, 3).transpose(0, 2, 1, 3, 4).reshape(bh, bw, 16, 3)
    mean = blk.mean(2, keepdims=True)
    d = blk - mean
    # main axis by a few power iterations of the covariance
    cov = np.einsum("abpi,abpj->abij", d, d)
    v = np.ones((bh, bw, 3))
    for _ in range(4):
        v = np.einsum("abij,abj->abi", cov, v)
        v /= np.linalg.norm(v, axis=-1, keepdims=True) + 1e-9
    t = np.einsum("abpi,abi->abp", d, v)
    lo = mean[:, :, 0] + v * t.min(2)[..., None]
    hi = mean[:, :, 0] + v * t.max(2)[..., None]

    def to565(c):
        c = np.clip(np.rint(c), 0, 255).astype(np.int64)
        return ((c[..., 0] * 31 + 127) // 255 << 11) | ((c[..., 1] * 63 + 127) // 255 << 5) | \
            ((c[..., 2] * 31 + 127) // 255)
    e0, e1 = to565(hi), to565(lo)
    swap = e0 < e1
    e0, e1 = np.where(swap, e1, e0), np.where(swap, e0, e1)
    eq = e0 == e1                       # flat block: any index 0
    C0, C1 = _c565(e0), _c565(e1)
    pal = np.stack([C0, C1, (2 * C0 + C1) / 3, (C0 + 2 * C1) / 3], 2)       # bh,bw,4,3
    dist = ((blk[:, :, :, None, :] - pal[:, :, None, :, :]) ** 2).sum(-1)  # bh,bw,16,4
    idx = dist.argmin(-1)
    idx[eq] = 0
    bits = np.zeros((bh, bw), np.int64)
    for p in range(16):
        bits |= idx[:, :, p].astype(np.int64) << (2 * p)
    out = np.zeros((bh, bw, 16), np.uint8)
    out[..., 0] = 255                   # alpha0 = alpha1 = 255, all indices 0: opaque
    out[..., 1] = 255
    out[..., 8], out[..., 9] = e0 & 0xFF, e0 >> 8
    out[..., 10], out[..., 11] = e1 & 0xFF, e1 >> 8
    for k in range(4):
        out[..., 12 + k] = (bits >> (8 * k)) & 0xFF
    return _swap16(out.reshape(-1)).tobytes()


def replace_image(raw: bytes, slot: int, image) -> bytes:
    """the asset with one DXT5 slot's picture replaced by a PIL image (resized to fit)"""
    import numpy as np
    s = next((s for s in slots(raw) if s[0] == slot), None)
    if s is None:
        raise ValueError(f"slot {slot} is empty in this asset")
    _, off, size, w, h, fmt, pitch, tiled = s
    if fmt != 0x14 or tiled:
        raise ValueError(f"slot {slot} is format {fmt:#x} tiled={tiled}; only linear DXT5 is supported")
    rgb = np.asarray(image.convert("RGB").resize((w, h), 3))      # 3 = bicubic
    data = encode_dxt5(rgb, pitch, size // (pitch * 4))
    assert len(data) == size
    return raw[:HEADER + off] + data + raw[HEADER + off + size:]


def box_asset(image) -> bytes:
    """a complete GC (box art) asset for a PIL image, laid out as Aurora writes them"""
    size = 1024 * 640
    h = bytearray(HEADER)
    struct.pack_into(">4sIII", h, 0, b"RXEA", 1, size, 4)
    b = SLOT0 + 2 * SLOT
    struct.pack_into(">II", h, b + 4, 0, size)
    struct.pack_into(">II", h, b + 0x10, 3, 1)                  # texture resource, ref count
    struct.pack_into(">II", h, b + 0x24, 0xFFFF0000, 0xFFFF0000)
    struct.pack_into(">IIII", h, b + 0x2C, 0x08000002,          # texture, pitch 1024, linear
                     0x00000054,                                 # DXT5, 8in16
                     (599 << 13) | 899,                          # 900x600
                     0x00000D10)
    struct.pack_into(">I", h, b + 0x40, 0x00000A00)
    return replace_image(bytes(h) + bytes(size), 2, image)
