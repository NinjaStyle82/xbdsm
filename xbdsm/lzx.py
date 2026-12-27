"""LZX decompression (Microsoft LZX as in CAB files and XMemCompress), for XEX2 images with
"normal" compression. Follows libmspack's lzxd: 32 KB frames, no reset interval, no delta.

Bit stream: 16-bit little-endian words read most significant bit first. A stream starts with
one bit (Intel E8 translation, then 32 bits of file size if set). Blocks: type (3 bits:
1 verbatim, 2 aligned offsets, 3 uncompressed), size (24 bits), then the block's trees (code
lengths sent as deltas against the previous block's, through a 20-symbol pre-tree). A main-tree
symbol below 256 is a literal; above, (symbol - 256) >> 3 is a position slot (0-2: the last
three offsets, 3: offset 1) and & 7 a length (7: read more from the length tree). Matches never
cross a 32 KB frame; at each frame's end the bit stream is aligned to 16 bits.
"""
from typing import List

FRAME = 0x8000
MIN_MATCH = 2
NUM_CHARS = 256
PRETREE = 20
ALIGNED = 8
NUM_PRIMARY_LENGTHS = 7
NUM_SECONDARY_LENGTHS = 249
POSITION_SLOTS = {15: 30, 16: 32, 17: 34, 18: 36, 19: 38, 20: 42, 21: 50}

EXTRA_BITS: List[int] = []
POSITION_BASE: List[int] = []
_j = 0
for _i in range(0, 52, 2):
    EXTRA_BITS += [_j, _j]
    if _i != 0 and _j < 17:
        _j += 1
_j = 0
for _i in range(52):
    POSITION_BASE.append(_j)
    _j += 1 << EXTRA_BITS[_i]


class LzxError(ValueError):
    pass


class _Bits:
    def __init__(self, data: bytes):
        self.d = data
        self.p = 0
        self.buf = 0
        self.n = 0

    def ensure(self, n: int):
        while self.n < n:
            d, p = self.d, self.p
            w = (d[p] | (d[p + 1] << 8)) if p + 1 < len(d) else (d[p] if p < len(d) else 0)
            self.p = p + 2
            self.buf = ((self.buf << 16) | w) & ((1 << (self.n + 16)) - 1)
            self.n += 16

    def read(self, n: int) -> int:
        if n == 0:
            return 0
        self.ensure(n)
        self.n -= n
        return (self.buf >> self.n) & ((1 << n) - 1)

    def align16(self):
        if self.n > 0:
            self.ensure(16)
        self.n -= self.n & 15

    def raw_bytes(self, n: int) -> bytes:
        """bytes straight from the input (after an uncompressed block's alignment)"""
        out = self.d[self.p:self.p + n]
        if len(out) != n:
            raise LzxError("input ends inside an uncompressed block")
        self.p += n
        return out


class _Tree:
    """canonical Huffman decode table: entry = symbol << 5 | length"""

    def __init__(self, lens: List[int], name: str):
        top = max(lens) if lens else 0
        if top == 0:
            self.bits, self.table = 0, None              # empty tree: no symbol may be read
            return
        self.bits = top
        table = [-1] * (1 << top)
        code = 0
        for L in range(1, top + 1):
            for sym, l in enumerate(lens):
                if l == L:
                    a = code << (top - L)
                    b = (code + 1) << (top - L)
                    if b > len(table):
                        raise LzxError(f"{name} tree overflows")
                    table[a:b] = [(sym << 5) | L] * (b - a)
                    code += 1
            code <<= 1
        self.table = table
        self.name = name

    def sym(self, bs: _Bits) -> int:
        if self.table is None:
            raise LzxError("symbol read from an empty tree")
        bs.ensure(self.bits)
        v = self.table[(bs.buf >> (bs.n - self.bits)) & ((1 << self.bits) - 1)]
        if v < 0:
            raise LzxError(f"bad {self.name} code")
        bs.n -= v & 31
        return v >> 5


def _read_lens(bs: _Bits, lens: List[int], first: int, last: int):
    pre = _Tree([bs.read(4) for _ in range(PRETREE)], "pre")
    x = first
    while x < last:
        z = pre.sym(bs)
        if z == 17:
            y = bs.read(4) + 4
            lens[x:x + y] = [0] * y
            x += y
        elif z == 18:
            y = bs.read(5) + 20
            lens[x:x + y] = [0] * y
            x += y
        elif z == 19:
            y = bs.read(1) + 4
            z = pre.sym(bs)
            z = lens[x] - z
            if z < 0:
                z += 17
            lens[x:x + y] = [z] * y
            x += y
        else:
            z = lens[x] - z
            if z < 0:
                z += 17
            lens[x] = z
            x += 1
    # a run may spill past `last` (libmspack writes it too: the lists carry spare room)


def decompress(data: bytes, out_len: int, window_bits: int) -> bytes:
    if window_bits not in POSITION_SLOTS:
        raise LzxError(f"window of 2^{window_bits} bytes not supported")
    slots = POSITION_SLOTS[window_bits]
    window = 1 << window_bits
    main_n = NUM_CHARS + slots * 8
    main_lens = [0] * (main_n + 32)
    len_lens = [0] * (NUM_SECONDARY_LENGTHS + 32)
    bs = _Bits(data)
    out = bytearray(out_len)
    pos = 0
    r0 = r1 = r2 = 1
    intel_size = 0
    if bs.read(1):
        intel_size = (bs.read(16) << 16) | bs.read(16)
    intel_started = False
    block_type = block_len = remaining = 0
    main = length = aligned = None
    while pos < out_len:
        frame_end = min(pos + FRAME, out_len)
        todo = frame_end - pos
        while todo > 0:
            if remaining == 0:
                if block_type == 3 and block_len & 1:
                    bs.p += 1                             # pad byte after an odd uncompressed block
                block_type = bs.read(3)
                block_len = remaining = (bs.read(16) << 8) | bs.read(8)
                if block_type == 2:
                    aligned = _Tree([bs.read(3) for _ in range(ALIGNED)], "aligned")
                if block_type in (1, 2):
                    _read_lens(bs, main_lens, 0, NUM_CHARS)
                    _read_lens(bs, main_lens, NUM_CHARS, main_n)
                    main = _Tree(main_lens[:main_n], "main")
                    if main_lens[0xE8]:
                        intel_started = True
                    _read_lens(bs, len_lens, 0, NUM_SECONDARY_LENGTHS)
                    length = _Tree(len_lens[:NUM_SECONDARY_LENGTHS], "length")
                elif block_type == 3:
                    intel_started = True
                    bs.ensure(16)
                    if bs.n > 16:
                        bs.p -= 2
                    bs.n = bs.buf = 0
                    raw = bs.raw_bytes(12)
                    r0, r1, r2 = (int.from_bytes(raw[i:i + 4], "little") for i in (0, 4, 8))
                else:
                    raise LzxError(f"bad block type {block_type} at output 0x{pos:X}")
                if remaining == 0:
                    raise LzxError("empty block")
            run = min(remaining, todo)
            todo -= run
            remaining -= run
            if block_type == 3:
                out[pos:pos + run] = bs.raw_bytes(run)
                pos += run
                continue
            msym, lsym = main.sym, length.sym if length else None
            while run > 0:
                e = msym(bs)
                if e < NUM_CHARS:
                    out[pos] = e
                    pos += 1
                    run -= 1
                    continue
                e -= NUM_CHARS
                mlen = e & NUM_PRIMARY_LENGTHS
                if mlen == NUM_PRIMARY_LENGTHS:
                    mlen += lsym(bs)
                mlen += MIN_MATCH
                slot = e >> 3
                if slot == 0:
                    off = r0
                elif slot == 1:
                    off = r1
                    r1 = r0
                    r0 = off
                elif slot == 2:
                    off = r2
                    r2 = r0
                    r0 = off
                elif slot == 3:
                    off = 1
                    r2, r1, r0 = r1, r0, 1
                else:
                    extra = 17 if slot >= 36 else EXTRA_BITS[slot]
                    off = POSITION_BASE[slot] - 2
                    if block_type == 1:
                        off += bs.read(extra)
                    elif extra > 3:
                        off += (bs.read(extra - 3) << 3) + aligned.sym(bs)
                    elif extra == 3:
                        off += aligned.sym(bs)
                    elif extra > 0:
                        off += bs.read(extra)
                    else:
                        off = 1
                    r2, r1, r0 = r1, r0, off
                if off > pos or off > window:
                    raise LzxError(f"match offset {off} before the start at output 0x{pos:X}")
                if pos + mlen > out_len:
                    raise LzxError("match runs past the end of the output")
                src = pos - off
                if off >= mlen:
                    out[pos:pos + mlen] = out[src:src + mlen]
                else:
                    pat = bytes(out[src:pos])
                    out[pos:pos + mlen] = (pat * (mlen // off + 1))[:mlen]
                pos += mlen
                run -= mlen
            if run < 0:
                if -run > remaining:
                    raise LzxError("a match runs past its block")
                remaining += run
        if pos != frame_end:
            raise LzxError(f"frame ends at 0x{pos:X}, not 0x{frame_end:X}")
        bs.align16()
    if intel_size and intel_started:
        _e8(out, intel_size)
    return bytes(out)


def _e8(out: bytearray, filesize: int):
    """undo the Intel call translation, frame by frame (only the first 32768 frames)"""
    for f0 in range(0, min(len(out), FRAME * 32768), FRAME):
        size = min(FRAME, len(out) - f0)
        if size <= 10:
            break
        i, end = f0, f0 + size - 10
        while i < end:
            if out[i] != 0xE8:
                i += 1
                continue
            cur = i
            a = int.from_bytes(out[i + 1:i + 5], "little", signed=True)
            if -cur <= a < filesize:
                rel = a - cur if a >= 0 else a + filesize
                out[i + 1:i + 5] = (rel & 0xFFFFFFFF).to_bytes(4, "little")
            i += 5
