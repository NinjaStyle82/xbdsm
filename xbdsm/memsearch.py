"""Find a value in a running game's memory, cheat-finder style, over xbdm (sessions only).

  start VALUE   every place in writable memory holding VALUE (big-endian, as the CPU stores it)
  next VALUE    keep the places that now hold VALUE
  next changed | unchanged | up | down     keep the places whose value moved that way
The candidates are kept in ~/.xbdsm/search.json between commands, so the game can be played
(the score changed, a life lost) between steps. poke() writes RAM only; a reboot undoes it.
"""
import json
import os
import struct
from typing import Dict, List, Optional, Tuple

from .xbdm import Xbdm, XbdmError, parse_kv

TYPES = {"u8": ">B", "u16": ">H", "u32": ">I", "s32": ">i", "f32": ">f"}
WRITABLE = 0x04 | 0x40                     # PAGE_READWRITE, PAGE_EXECUTE_READWRITE
DEFAULT_RANGE = (0x40000000, 0x90000000)   # title heaps, physical allocations, the game image
CHUNK = 0x10000
LIST_MAX = 50


def regions(x: Xbdm, lo: int, hi: int) -> List[Tuple[int, int]]:
    out = []
    for l in x.lines("walkmem"):
        r = parse_kv(l)
        try:
            base, size, prot = int(r["base"], 0), int(r["size"], 0), int(r["protect"], 0)
        except (KeyError, ValueError):
            continue
        if prot & WRITABLE and base < hi and base + size > lo:
            out.append((max(base, lo), min(base + size, hi)))
    return out


def _matches(fmt: str, raw: bytes, value) -> List[int]:
    """offsets (aligned to the type's size) in raw holding value"""
    size = struct.calcsize(fmt)
    if fmt == ">f":
        out = []
        for off in range(0, len(raw) - 3, 4):
            v = struct.unpack_from(fmt, raw, off)[0]
            if abs(v - value) <= max(0.01, abs(value) * 1e-4):
                out.append(off)
        return out
    needle = struct.pack(fmt, value)
    out, i = [], raw.find(needle)
    while i >= 0:
        if i % size == 0:
            out.append(i)
        i = raw.find(needle, i + 1)
    return out


def _read(x: Xbdm, addr: int, n: int) -> Optional[bytes]:
    try:
        return x.read_memory(addr, n)
    except (XbdmError, OSError):
        return None


def start(x: Xbdm, value, typ: str = "u32", lo: int = DEFAULT_RANGE[0],
          hi: int = DEFAULT_RANGE[1], progress=None) -> Dict:
    fmt = TYPES[typ]
    cands: Dict[int, object] = {}
    regs = regions(x, lo, hi)
    total = sum(b - a for a, b in regs)
    done = 0
    for a, b in regs:
        for c in range(a, b, CHUNK):
            n = min(CHUNK, b - c)
            raw = _read(x, c, n)
            done += n
            if raw is None:
                continue
            for off in _matches(fmt, raw, value):
                cands[c + off] = value
            if progress:
                progress(done, total, len(cands))
    return {"type": typ, "candidates": cands, "scanned_bytes": total}


def current(x: Xbdm, typ: str, addrs: List[int]) -> Dict[int, object]:
    """read the candidates' values now, a chunk at a time"""
    fmt = TYPES[typ]
    size = struct.calcsize(fmt)
    out: Dict[int, object] = {}
    addrs = sorted(addrs)
    i = 0
    while i < len(addrs):
        first = addrs[i]
        j = i
        while j + 1 < len(addrs) and addrs[j + 1] + size - first <= CHUNK:
            j += 1
        raw = _read(x, first, addrs[j] + size - first)
        if raw is not None:
            for a in addrs[i:j + 1]:
                out[a] = struct.unpack_from(fmt, raw, a - first)[0]
        i = j + 1
    return out


def refine(x: Xbdm, state: Dict, how: str, value=None) -> Dict:
    typ, old = state["type"], state["candidates"]
    now = current(x, typ, list(old))
    keep = {}
    for a, v in now.items():
        o = old[a]
        if how == "value":
            ok = abs(v - value) <= max(0.01, abs(value) * 1e-4) if typ == "f32" else v == value
        elif how == "changed":
            ok = v != o
        elif how == "unchanged":
            ok = v == o
        elif how == "up":
            ok = v > o
        elif how == "down":
            ok = v < o
        else:
            raise ValueError(f"unknown refinement {how!r}")
        if ok:
            keep[a] = v
    return {"type": typ, "candidates": keep}


def parse_value(typ: str, s: str):
    return float(s) if typ == "f32" else int(s, 0)


def poke(x: Xbdm, addr: int, typ: str, value) -> str:
    return x.write_memory(addr, struct.pack(TYPES[typ], value))


# ---- keeping the search between commands ----
def save(path: str, state: Dict):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"type": state["type"],
                   "candidates": {f"{a:08X}": v for a, v in state["candidates"].items()}}, fh)


def load(path: str) -> Dict:
    if not os.path.exists(path):
        raise SystemExit("no search yet: xbdsm remote search start VALUE")
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    return {"type": d["type"], "candidates": {int(a, 16): v for a, v in d["candidates"].items()}}
