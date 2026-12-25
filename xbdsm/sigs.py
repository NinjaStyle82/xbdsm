"""Find patch points by code patterns, so a patch can follow its target into a new build.

A signature is the instructions around a patch point with the parts that change between builds
masked out: branch displacements, the upper half of absolute addresses (lis) and the offsets
used with a register that a lis in the window loaded. Each must match exactly once in .text.
"""
import struct
from typing import Dict, List, Optional, Tuple

from .xex import Xex

Sig = Tuple[int, List[Tuple[int, int]]]       # (index of the patch point, [(value, mask)])


def sections(x: Xex) -> Dict[str, Tuple[int, int]]:
    """PE sections of the image: name -> (virtual address, virtual size)"""
    im = x.image
    pe = struct.unpack("<I", im[0x3C:0x40])[0]
    if im[pe:pe + 4] != b"PE\0\0":
        raise ValueError("no PE header in the image")
    n = struct.unpack("<H", im[pe + 6:pe + 8])[0]
    sh = pe + 24 + struct.unpack("<H", im[pe + 20:pe + 22])[0]
    out = {}
    for i in range(n):
        s = im[sh + 40 * i:sh + 40 * i + 40]
        vs, va = struct.unpack("<II", s[8:16])
        out[s[:8].rstrip(b"\0").decode("latin-1")] = (x.base + va, vs)
    return out


def mask_words(words: List[int]) -> List[Tuple[int, int]]:
    out, lis_regs = [], set()
    for w in words:
        op, rt, ra = w >> 26, (w >> 21) & 31, (w >> 16) & 31
        m = 0xFFFFFFFF
        if op == 18:                                   # b / bl
            m = 0xFC000003
        elif op == 16:                                 # bc
            m = 0xFFFF0003
        elif op == 15 and ra == 0:                     # lis: an address's upper half
            m = 0xFFFF0000
            lis_regs.add(rt)
        elif op in (14, 24, 32, 34, 36, 38, 40, 44, 48, 50, 52, 54) and ra in lis_regs:
            m = 0xFFFF0000                             # its lower half
        out.append((w & m, m))
    return out


def make(x: Xex, va: int, before: int = 6, after: int = 6) -> Sig:
    words = [x.word(va + 4 * i) for i in range(-before, after + 1)]
    return before, mask_words(words)


def find_all(x: Xex, sig: Sig, lo: Optional[int] = None, hi: Optional[int] = None) -> List[int]:
    if lo is None:
        lo, size = sections(x)[".text"]
        hi = lo + size
    at, pat = sig
    n = len(pat)
    words = struct.unpack(f">{(hi - lo) // 4}I", x.read(lo, hi - lo))
    v0, m0 = pat[0]
    hits = []
    for i in range(len(words) - n + 1):
        if words[i] & m0 != v0:
            continue
        if all(words[i + k] & m == v for k, (v, m) in enumerate(pat)):
            hits.append(lo + 4 * (i + at))
    return hits


def locate(x: Xex, sigs: Dict[str, Sig], expect: Dict[str, int] = None) -> Dict[str, int]:
    """name -> address for every signature; raises if one is missing or ambiguous.
    `expect` (the addresses in the build the signatures came from) is checked first: fast."""
    out = {}
    text_lo, text_size = sections(x)[".text"]
    for name, sig in sigs.items():
        e = (expect or {}).get(name)
        if e is not None and text_lo <= e and find_all(x, sig, e - 4 * sig[0],
                                                       e - 4 * sig[0] + 4 * len(sig[1])):
            out[name] = e
            continue
        hits = find_all(x, sig, text_lo, text_lo + text_size)
        if len(hits) != 1:
            raise ValueError(f"{name}: the code pattern matches {len(hits)} places "
                             "(0: this build changed that code; the patch needs updating)")
        out[name] = hits[0]
    return out


def free_after(x: Xex, section: str, align: int = 0x40) -> Tuple[int, int]:
    """(start, end) of the zero padding after a section, up to the next 4 KB page"""
    va, size = sections(x)[section]
    start = (va + size + align - 1) // align * align
    end = (va + size + 0xFFF) // 0x1000 * 0x1000
    return start, end


def encode(sig: Sig) -> str:
    at, pat = sig
    return f"{at}:" + " ".join(f"{v:08X}/{m:08X}" if m != 0xFFFFFFFF else f"{v:08X}"
                              for v, m in pat)


def decode(s: str) -> Sig:
    at, rest = s.split(":", 1)
    pat = []
    for tok in rest.split():
        v, _, m = tok.partition("/")
        pat.append((int(v, 16), int(m, 16) if m else 0xFFFFFFFF))
    return int(at), pat
