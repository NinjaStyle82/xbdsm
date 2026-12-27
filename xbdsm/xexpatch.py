"""Patch files: shareable XEX patches that find their own patch points.

A patch file is JSON that anyone can apply to their own copy of a game (`xbdsm xex-patch
PATCH.json default.xex`), so a fix can be shared without sharing the game. Encrypted or
LZX-compressed XEXs are converted first (`xex.decrypt`); the result is unencrypted and
basic-compressed, hashes rebuilt.

    {"name": "...", "description": "...", "title_id": "415607D2",
     "edits": [{"note": "...", "at": AT, "expect": VALUE, "set": VALUE}, ...]}

AT (where to write), each with an optional "offset" (bytes, may be negative):
    {"address": "0x829AAF8C"}               a fixed address (works only on that build)
    {"pointer_to": "r_lod_shadows"}        the one aligned word that points at this string
    {"pattern": "7c 08 02 a6 ?? ?? ?? ??"} the one place these bytes occur (?? matches any)
VALUE (what is there now / what to write):
    {"word": "0x60000000"}                  a big-endian 32-bit word
    {"bytes": "60 00 00 00"}                raw bytes
    {"string": "1"}                         a pointer to a string with this text; for "set",
                                            the first such string stored in the file
Each AT must match exactly once and each "expect" must hold, or nothing is written: a
different build or an already-patched file is refused rather than guessed at.
"""
import json
import re
import struct
from typing import List, Optional, Tuple

from . import xex as xexmod
from .xex import Xex


class PatchError(ValueError):
    pass


def _int(v) -> int:
    return v if isinstance(v, int) else int(str(v), 0)


def _hex(s: str) -> bytes:
    return bytes.fromhex(re.sub(r"\s+", "", s))


def find_string(x: Xex, text: str, stored: bool = True) -> List[int]:
    img, pat, out = bytes(x.image), b"\0" + text.encode("utf-8") + b"\0", []
    i = img.find(pat)
    while i >= 0:
        va = x.base + i + 1
        if not stored or x.file_backed(va, len(pat) - 1):
            out.append(va)
        i = img.find(pat, i + 1)
    return out


def string_at(x: Xex, va: int, limit: int = 256) -> Optional[str]:
    try:
        o = x.off(va)
    except ValueError:
        return None
    end = x.image.find(b"\0", o, o + limit)
    return None if end < 0 else bytes(x.image[o:end]).decode("utf-8", "replace")


def find_pointers(x: Xex, targets: List[int]) -> List[int]:
    img, out = bytes(x.image), []
    for t in targets:
        w = struct.pack(">I", t)
        i = img.find(w)
        while i >= 0:
            if i % 4 == 0:
                out.append(x.base + i)
            i = img.find(w, i + 1)
    return out


def find_pattern(x: Xex, pattern: str) -> List[int]:
    toks = pattern.split()
    rx = b"".join(b"." if t == "??" else re.escape(bytes([int(t, 16)])) for t in toks)
    return [x.base + m.start() for m in re.finditer(rx, bytes(x.image), re.S)]


def locate(x: Xex, at: dict) -> int:
    if "address" in at:
        hits = [_int(at["address"])]
    elif "pointer_to" in at:
        hits = find_pointers(x, find_string(x, at["pointer_to"], stored=False))
        what = f"pointer to {at['pointer_to']!r}"
    elif "pattern" in at:
        hits = find_pattern(x, at["pattern"])
        what = f"pattern {at['pattern']!r}"
    else:
        raise PatchError(f"'at' needs address, pointer_to or pattern: {at}")
    if len(hits) != 1:
        raise PatchError(f"{what} matches {len(hits)} places, not 1 (another build of the game?)")
    return hits[0] + _int(at.get("offset", 0))


def encode(x: Xex, value: dict) -> bytes:
    if "word" in value:
        return struct.pack(">I", _int(value["word"]) & 0xFFFFFFFF)
    if "bytes" in value:
        return _hex(value["bytes"])
    if "string" in value:
        hits = find_string(x, value["string"])
        if not hits:
            raise PatchError(f"no string {value['string']!r} stored in the file")
        return struct.pack(">I", hits[0])
    raise PatchError(f"a value needs word, bytes or string: {value}")


def holds(x: Xex, va: int, value: dict) -> bool:
    if "string" in value:
        return string_at(x, struct.unpack(">I", x.read(va, 4))[0]) == value["string"]
    want = encode(x, value)
    return x.read(va, len(want)) == want


def load(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        p = json.load(fh)
    if not isinstance(p.get("edits"), list) or not p["edits"]:
        raise PatchError(f"{path}: no edits")
    return p


def apply(patch: dict, data: bytes) -> Tuple[bytes, List[str]]:
    """the patched XEX and a line per edit; raises PatchError and writes nothing on any mismatch"""
    log: List[str] = []
    try:
        x = Xex(data)
    except ValueError:
        data, how = xexmod.decrypt(data)
        log.append(f"converted to unencrypted, basic-compressed ({how})")
        x = Xex(data)
    want = patch.get("title_id")
    if want:
        got = xexmod.title_id_of(bytes(x.file[:x.pe_off]))
        if got and got.upper() != str(want).upper():
            raise PatchError(f"this patch is for title {want}, the file is {got}")
    plan = []
    for e in patch["edits"]:
        va = locate(x, e["at"])
        new = encode(x, e["set"])
        if not x.file_backed(va, len(new)):
            raise PatchError(f"{va:08X} is not stored in the file (zero-fill); can't patch it there")
        if holds(x, va, e["set"]):
            raise PatchError(f"{va:08X} already holds the new value (already patched?)")
        if "expect" in e and not holds(x, va, e["expect"]):
            raise PatchError(f"{va:08X} holds {x.read(va, len(new)).hex(' ')}, not what the patch "
                             f"expects (another build of the game?)")
        plan.append((va, new, e.get("note", "")))
    for va, new, note in plan:
        x.write(va, new)
        log.append(f"{va:08X} <- {new.hex(' ')}  {note}".rstrip())
    out = x.build()
    if Xex(out).check_hashes() != (True, True):
        raise PatchError("rebuilt file fails its own hash check")
    return out, log
