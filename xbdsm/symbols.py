"""Symbol databases for Xbox 360 games: dump a running module's image, find and name its imports,
read its .pdata function table, and read/write the symbol files the Ghidra scripts apply.

    with Xbdm(host) as x:
        meta = dump_module(x, "default.xex", "gh3.bin")     # gh3.bin + gh3.json

The image is the decrypted, decompressed one the loader built in RAM (no ASLR on the 360: the
game sits at its XEX base, 0x82000000 for most titles). Import thunks are
`lis r11,hi; addi|ori r11,lo; mtctr r11; bctr`, patched by the loader to the export's address;
each export module's table (image base, count and one offset per ordinal) turns that address
back into an ordinal, and data/x360_exports.json (from Xenia) names it.

A symbol file (symbols/<TITLEID>.json) is text: one entry per function with its address, name,
where the name came from (`source`) and how sure it is (`confidence`), plus a code hash so the
Ghidra apply script can find the same function in another game or title update.
"""
import bisect
import json
import os
import re
import struct
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from .xbdm import Xbdm, XbdmError

MTCTR_R11, BCTR = 0x7D6903A6, 0x4E800420
SCN_CODE, SCN_EXEC, SCN_READ, SCN_WRITE = 0x20, 0x20000000, 0x40000000, 0x80000000
CHUNK = 0x10000

# where a name came from, most trusted first; an entry's `source` is one of these
SOURCES = ("import", "export", "engine-table", "confirmed-live", "string-xref", "ai-guess", "pdata")
CONFIDENCE = ("certain", "high", "medium", "low")

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
EXPORTS_FILE = os.path.join(DATA_DIR, "x360_exports.json")
SYMBOLS_DIR = os.path.join(DATA_DIR, "symbols")       # the bundled database: <TITLEID>.json (+ .fidb)
DEFAULT_BASE = 0x82000000                             # where a title's default.xex loads


# ---- the export names (generated from Xenia's tables) ----
def parse_xenia_table(text: str) -> Dict[int, Tuple[str, str]]:
    """XE_EXPORT(xam, 0x00000191, XamInputGetState, kFunction) -> {0x191: (name, kind)}"""
    out = {}
    for m in re.finditer(r"XE_EXPORT\(\s*\w+\s*,\s*(0x[0-9A-Fa-f]+)\s*,\s*(\w+)\s*,\s*k(\w+)\s*\)", text):
        out[int(m.group(1), 16)] = (m.group(2), m.group(3).lower())
    return out


def build_exports_file(xenia_src: str, commit: str, out: str = EXPORTS_FILE) -> Dict:
    """xenia_src: a folder holding xboxkrnl_table.inc and xam_table.inc"""
    data = {"source": "xenia-project/xenia src/xenia/kernel/{xboxkrnl/xboxkrnl,xam/xam}_table.inc",
            "commit": commit,
            "license": "BSD-3-Clause, Copyright (c) 2015, Ben Vanik. All rights reserved. "
                       "(names only; see https://github.com/xenia-project/xenia/blob/master/LICENSE)",
            "modules": {}}
    for module, fn in (("xboxkrnl.exe", "xboxkrnl_table.inc"), ("xam.xex", "xam_table.inc")):
        with open(os.path.join(xenia_src, fn), encoding="utf-8") as fh:
            t = parse_xenia_table(fh.read())
        data["modules"][module] = {str(k): [n, kind] for k, (n, kind) in sorted(t.items())}
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=0, sort_keys=False)
        fh.write("\n")
    return data


_exports_cache: Optional[Dict] = None


def export_name(module: str, ordinal: int) -> Optional[Tuple[str, str]]:
    """(name, 'function'|'variable') for a kernel/xam ordinal, or None if Xenia doesn't know it"""
    global _exports_cache
    if _exports_cache is None:
        with open(EXPORTS_FILE, encoding="utf-8") as fh:
            _exports_cache = json.load(fh)["modules"]
    v = _exports_cache.get(module.lower(), {}).get(str(ordinal))
    return (v[0], v[1]) if v else None


# ---- PE headers ----
def pe_info(header: bytes) -> Dict:
    """sections (with flags) and the exception directory (.pdata) from an image's first page"""
    if header[:2] != b"MZ":
        raise ValueError("no MZ header")
    pe = struct.unpack("<I", header[0x3C:0x40])[0]
    if header[pe:pe + 4] != b"PE\0\0":
        raise ValueError("no PE header")
    n = struct.unpack("<H", header[pe + 6:pe + 8])[0]
    opt_size = struct.unpack("<H", header[pe + 20:pe + 22])[0]
    opt = pe + 24
    out = {"timestamp": struct.unpack("<I", header[pe + 8:pe + 12])[0], "sections": [],
           "pdata": None}
    if opt_size >= 96 + 4 * 8:
        rva, size = struct.unpack("<II", header[opt + 96 + 3 * 8:opt + 96 + 4 * 8])
        if rva and size:
            out["pdata"] = [rva, size]
    sh = opt + opt_size
    for i in range(n):
        s = header[sh + 40 * i:sh + 40 * i + 40]
        vs, va, raw_size = struct.unpack("<III", s[8:20])
        flags = struct.unpack("<I", s[36:40])[0]
        out["sections"].append({"name": s[:8].rstrip(b"\0").decode("latin-1"), "rva": va,
                                "size": vs or raw_size, "flags": flags,
                                "perms": ("r" if flags & SCN_READ else "-") +
                                         ("w" if flags & SCN_WRITE else "-") +
                                         ("x" if flags & (SCN_EXEC | SCN_CODE) else "-")})
    if out["pdata"] is None:
        for s in out["sections"]:
            if s["name"] == ".pdata":
                out["pdata"] = [s["rva"], s["size"]]
    return out


# ---- .pdata ----
def parse_pdata(data: bytes) -> List[Dict]:
    """360 .pdata: 8 bytes each, BeginAddress then a packed word:
    PrologLength:8 | FunctionLength:22 (instructions) | 32BitFlag:1 | ExceptionFlag:1, from the
    low bits up (what Xenia and XEXLoaderWV use; checked on real images: each function ends
    where the next begins)."""
    out = []
    for i in range(0, len(data) - 7, 8):
        begin, packed = struct.unpack(">II", data[i:i + 8])
        if not begin:
            break
        out.append({"start": begin, "size": ((packed >> 8) & 0x3FFFFF) * 4,
                    "prolog": (packed & 0xFF) * 4, "exception": bool(packed >> 31)})
    return out


# ---- import thunks ----
def find_thunks(image: bytes, base: int, exec_ranges: Iterable[Tuple[int, int]]) -> Dict[int, int]:
    """{thunk address: target} for every `lis r11; addi|ori r11,r11; mtctr r11; bctr`"""
    out = {}
    tail = struct.pack(">II", MTCTR_R11, BCTR)
    for lo, hi in exec_ranges:
        o = image.find(tail, lo - base, hi - base)
        while o >= 0:
            s = o - 8
            if s >= 0 and s % 4 == 0:
                w0, w1 = struct.unpack(">II", image[s:s + 8])
                if w0 >> 16 == 0x3D60:                                   # lis r11, hi
                    hi16 = w0 & 0xFFFF
                    if w1 >> 16 == 0x616B:                               # ori r11,r11,lo
                        out[base + s] = (hi16 << 16) | (w1 & 0xFFFF)
                    elif w1 >> 16 == 0x396B:                             # addi r11,r11,lo
                        out[base + s] = ((hi16 << 16) + struct.unpack(">h", image[s + 6:s + 8])[0]) & 0xFFFFFFFF
            o = image.find(tail, o + 4, hi - base)
    return out


def parse_export_table(hdr_and_offsets: bytes) -> Tuple[int, Dict[int, int]]:
    """an export table (12-byte key, 8-byte module numbers, 12-byte version, then image base
    >> 16, count, first ordinal, one offset per ordinal): (image base, {ordinal: address})"""
    w = struct.unpack(">11I", hdr_and_offsets[:44])
    imgbase, count, first = w[8], w[9], w[10]
    out = {}
    for i in range(count):
        o = 44 + 4 * i
        if o + 4 > len(hdr_and_offsets):
            break
        off = struct.unpack(">I", hdr_and_offsets[o:o + 4])[0]
        if off:
            out[first + i] = ((imgbase << 16) + off) & 0xFFFFFFFF
    return imgbase, out


def find_export_table(image: bytes, base: int, size: int) -> Optional[int]:
    """offset in image of the module's export table. Its key differs per build, so look for
    the image base >> 16, a count, first ordinal 1, and offsets that fall inside the module"""
    pat = struct.pack(">I", base >> 16)
    i = image.find(pat)
    while i >= 0:
        if i % 4 == 0 and i >= 32 and i + 12 <= len(image):
            count, first = struct.unpack(">II", image[i + 4:i + 12])
            if 16 <= count < 0x1000 and first == 1 and i + 12 + 4 * count <= len(image):
                offs = struct.unpack(f">{count}I", image[i + 8 + 4:i + 12 + 4 * count])
                used = [o for o in offs if o]
                inside = sum(1 for o in used if o < size)
                if len(used) >= count // 4 and inside >= len(used) * 0.9:
                    return i - 32
        i = image.find(pat, i + 4)
    return None


def module_exports(x: Xbdm, m: Dict[str, str], cache: Optional[Dict] = None) -> Dict[int, int]:
    """{ordinal: address} for a loaded module (its whole image is read once, then cached)"""
    key = f"{m.get('name')}-{m.get('timestamp', '?')}-{m.get('base')}"
    if cache is not None and key in cache:
        return {int(k): v for k, v in cache[key].items()}
    base, size = int(m["base"], 0), int(m["size"], 0)
    image = read_image(x, base, size)
    at = find_export_table(image, base, size)
    found = parse_export_table(image[at:])[1] if at is not None else {}
    if cache is not None and found:
        cache[key] = {str(k): v for k, v in found.items()}
    return found


def name_imports(thunks: Dict[int, int], exports: Dict[str, Dict[int, int]]) -> List[Dict]:
    """thunk -> {address, target, module, ordinal, name}; name is None when Xenia has none"""
    rev = {}
    for mod, table in exports.items():
        for ordinal, addr in table.items():
            rev.setdefault(addr, (mod, ordinal))
    out = []
    for at, target in sorted(thunks.items()):
        mod, ordinal = rev.get(target, (None, None))
        nm = export_name(mod, ordinal) if mod else None
        out.append({"address": at, "target": target, "module": mod, "ordinal": ordinal,
                    "name": nm[0] if nm else None})
    return out


def import_slots(image: bytes, base: int, sections: List[Dict],
                 exports: Dict[str, Dict[int, int]]) -> List[Dict]:
    """data words in non-code sections holding an export's address: the import slots the loader
    filled (variables like XboxHardwareInfo, and the function records)"""
    rev = {}
    for mod, table in exports.items():
        for ordinal, addr in table.items():
            rev.setdefault(addr, (mod, ordinal))
    out = []
    for s in sections:
        if s["flags"] & (SCN_EXEC | SCN_CODE):
            continue
        lo, hi = s["rva"], min(s["rva"] + s["size"], len(image))
        for o in range(lo - lo % 4, hi - 3, 4):
            v = struct.unpack(">I", image[o:o + 4])[0]
            if v in rev:
                mod, ordinal = rev[v]
                nm = export_name(mod, ordinal)
                out.append({"address": base + o, "target": v, "module": mod, "ordinal": ordinal,
                            "name": nm[0] if nm else None, "kind": nm[1] if nm else None})
    return out


# ---- dumping ----
def read_image(x: Xbdm, base: int, size: int,
               progress: Optional[Callable[[int, int], None]] = None) -> bytes:
    out = bytearray()
    for off in range(0, size, CHUNK):
        out += x.read_memory(base + off, min(CHUNK, size - off))
        if progress:
            progress(len(out), size)
    return bytes(out)


def dump_module(x: Xbdm, name: str, out_bin: str, cache_path: Optional[str] = None,
                progress: Optional[Callable[[int, int], None]] = None,
                title: Optional[str] = None) -> Dict:
    """write the module's RAM image to out_bin and its description to out_bin's .json"""
    mods = x.modules()
    m = next((m for m in mods if m.get("name", "").lower() == name.lower()), None)
    if m is None:
        raise XbdmError(f"{name} isn't loaded (modules: {', '.join(k.get('name', '?') for k in mods)})")
    base, size = int(m["base"], 0), int(m["size"], 0)
    image = read_image(x, base, size, progress)
    info = pe_info(image[:0x1000])
    exec_ranges = [(base + s["rva"], base + s["rva"] + s["size"]) for s in info["sections"]
                   if s["flags"] & (SCN_EXEC | SCN_CODE)]
    cache: Dict = {}
    if cache_path and os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as fh:
            cache = json.load(fh)
    exports = {}
    for em in mods:
        if em.get("name", "").lower() in ("xboxkrnl.exe", "xam.xex"):
            exports[em["name"].lower()] = module_exports(x, em, cache)
    if cache_path:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(cache, fh)
    thunks = name_imports(find_thunks(image, base, exec_ranges), exports)
    pdata = []
    if info["pdata"]:
        rva, psize = info["pdata"]
        pdata = parse_pdata(image[rva:rva + psize])
    meta = {
        "format": "xbdsm-module-dump/1",
        "module": m.get("name"), "base": base, "size": size,
        "timestamp": int(m.get("timestamp", "0"), 0) if m.get("timestamp") else None,
        "checksum": int(m.get("check", "0"), 0) if m.get("check") else None,
        "pe_timestamp": info["timestamp"],
        "title_id": title or title_id(x),
        "language": "PowerPC:BE:64:A2ALT-32addr",
        "sections": info["sections"],
        "pdata": info["pdata"], "functions": len(pdata),
        "exports_found": {k: len(v) for k, v in exports.items()},
        "imports": thunks,
        "import_slots": import_slots(image, base, info["sections"], exports),
    }
    with open(out_bin, "wb") as fh:
        fh.write(image)
    with open(os.path.splitext(out_bin)[0] + ".json", "w", encoding="utf-8", newline="\n") as fh:
        json.dump(meta, fh, indent=1)
    return meta


def title_id(x: Xbdm) -> Optional[str]:
    """the running title's ID, when xbdm says it (`xbeinfo running`; GOD games often show only a
    package path, so pass the ID yourself then)"""
    try:
        text = x.cmd("xbeinfo running")
    except XbdmError:
        return None
    m = re.search(r"\b(?:titleid|TitleID)=(0x[0-9A-Fa-f]+)", text)
    return f"{int(m.group(1), 16):08X}" if m else None


# ---- symbol files ----
def load_symbols(path: str) -> Dict:
    with open(path, encoding="utf-8") as fh:
        db = json.load(fh)
    check_symbols(db)
    return db


def check_symbols(db: Dict) -> None:
    seen = set()
    for f in db.get("functions", []):
        for k in ("address", "name", "source", "confidence"):
            if k not in f:
                raise ValueError(f"symbol entry without {k}: {f}")
        if f["source"] not in SOURCES:
            raise ValueError(f"{f['name']}: unknown source {f['source']!r} (one of {SOURCES})")
        if f["confidence"] not in CONFIDENCE:
            raise ValueError(f"{f['name']}: unknown confidence {f['confidence']!r}")
        a = int(f["address"], 16) if isinstance(f["address"], str) else f["address"]
        if a in seen:
            raise ValueError(f"two entries at {a:08X}")
        seen.add(a)


def imports_to_symbols(meta: Dict) -> List[Dict]:
    """symbol entries for every named import thunk in a dump's sidecar"""
    out = []
    for t in meta.get("imports", []):
        if not t.get("name"):
            continue
        out.append({"address": f"{t['address']:08X}", "name": t["name"], "source": "import",
                    "confidence": "certain",
                    "note": f"thunk to {t['module']} ordinal {t['ordinal']} (name from Xenia)"})
    return out


# ---- engine name tables ----
def _cstr(image: bytes, base: int, addr: int, limit: int = 96) -> Optional[str]:
    o = addr - base
    if not 0 <= o < len(image):
        return None
    e = image.find(b"\0", o, o + limit)
    if e - o < 2:
        return None
    s = image[o:e]
    if not all(33 <= c < 127 for c in s):
        return None
    return s.decode("ascii")


def engine_tables(image: bytes, base: int, sections: List[Dict], min_run: int = 8,
                  strides: Tuple[int, ...] = (8, 12, 16)) -> List[Dict]:
    """tables of {const char *name; code *fn; ...} that engines use to register script-callable
    C functions (Neversoft's script engine has them: 8-byte entries in GH3/GHWT, 12 in GH5).
    Runs of at least min_run consecutive entries where the first word points at an
    identifier-like string and the second into code. Returns {table, stride, address, name,
    target} per entry."""
    code = [(base + s["rva"], base + s["rva"] + s["size"]) for s in sections
            if s["flags"] & (SCN_EXEC | SCN_CODE)]
    ident = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    def entry(o):
        a, b = struct.unpack(">II", image[o:o + 8])
        if b % 4 or not any(lo <= b < hi for lo, hi in code):
            return None
        s = _cstr(image, base, a)
        return (s, b) if s and ident.match(s) else None

    out = []
    for s in sections:
        if s["flags"] & (SCN_EXEC | SCN_CODE):
            continue
        lo, hi = s["rva"], min(s["rva"] + s["size"], len(image)) - 8
        o = lo + (-lo % 4)
        while o <= hi:
            best: List = []
            for stride in strides:
                run = []
                p = o
                while p <= hi:
                    e = entry(p)
                    if not e:
                        break
                    run.append((p, e))
                    p += stride
                if len(run) > len(best):
                    best, best_stride = run, stride
            if len(best) >= min_run:
                for at, (name, target) in best:
                    out.append({"table": base + best[0][0], "stride": best_stride,
                                "address": base + at, "name": name, "target": target})
                o = best[-1][0] + best_stride
            else:
                o += 4
    return out


def script_function_entries(tables: List[Dict]) -> List[Dict]:
    """engine_tables() rows that register script functions: drops type-registration tables
    (Havok's hk* class tables: a class name beside a loader callback, not a function name)"""
    by_table: Dict[int, List[Dict]] = {}
    for e in tables:
        by_table.setdefault(e["table"], []).append(e)
    out = []
    for rows in by_table.values():
        if sum(1 for r in rows if r["name"].startswith("hk")) * 2 > len(rows):
            continue
        out.extend(rows)
    return out


def build_symbols(image: bytes, meta: Dict, game: Optional[str] = None) -> Dict:
    """a symbol file from a dump: import thunks (certain) and the engine's script-function table
    (certain: the engine's own name for what the script calls). Script functions are named
    CFunc_<script name>; one routine registered under several names is CFunc_Shared_<first>."""
    base = meta["base"]
    funcs: Dict[int, Dict] = {}
    for e in imports_to_symbols(meta):
        funcs[int(e["address"], 16)] = e
    rows = script_function_entries(engine_tables(image, base, meta["sections"]))
    names: Dict[int, List[Tuple[str, int]]] = {}
    for r in rows:
        names.setdefault(r["target"], []).append((r["name"], r["address"]))
    for target, ns in sorted(names.items()):
        if target in funcs:
            continue
        if len(ns) == 1:
            name, at = ns[0]
            funcs[target] = {"address": f"{target:08X}", "name": f"CFunc_{name}",
                             "source": "engine-table", "confidence": "certain",
                             "note": f"script function '{name}' (engine name table entry at "
                                     f"{at:08X})"}
        else:
            listed = ", ".join(n for n, _ in ns[:12]) + (" ..." if len(ns) > 12 else "")
            funcs[target] = {"address": f"{target:08X}", "name": f"CFunc_Shared_{ns[0][0]}",
                             "source": "engine-table", "confidence": "high",
                             "note": f"one routine behind {len(ns)} script functions: {listed}"}
    db = {"format": "xbdsm-symbols/1", "title_id": meta.get("title_id"), "game": game,
          "module": meta.get("module"),
          "module_timestamp": f"{meta['timestamp']:08X}" if meta.get("timestamp") else None,
          "base": f"{base:08X}",
          "language": meta.get("language", "PowerPC:BE:64:A2ALT-32addr"),
          "sources": {
              "import": "import thunk; target resolved to an ordinal in the export table in RAM, "
                        "named from Xenia's tables (xbdsm/data/x360_exports.json)",
              "engine-table": "the engine's own script-function name table (name string beside "
                              "the function pointer)",
              "confirmed-live": "an AI or manual guess, then checked on the console with "
                                "remote trace (arguments/callers matched)",
              "string-xref": "named from the strings it uses (assert/log text naming itself)",
              "ai-guess": "AI reading of the decompiled code, strings and callers; a guess "
                          "(names start with ai_)"},
          "functions": [funcs[a] for a in sorted(funcs)]}
    add_sizes(db, image, meta)
    check_symbols(db)
    return db


def add_sizes(db: Dict, image: bytes, meta: Dict) -> int:
    """give entries without a size their .pdata length (so an address inside a function finds
    its name); returns how many got one"""
    if not meta.get("pdata"):
        return 0
    rva, psize = meta["pdata"]
    sizes = {p["start"]: p["size"] for p in parse_pdata(image[rva:rva + psize]) if p["size"]}
    n = 0
    for f in db["functions"]:
        a = int(f["address"], 16)
        if not f.get("size") and a in sizes:
            f["size"] = sizes[a]
            n += 1
        elif not f.get("size") and f["source"] == "import":
            f["size"] = 16                          # lis, ori/addi, mtctr, bctr
            n += 1
    return n


def save_symbols(db: Dict, path: str) -> None:
    check_symbols(db)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(db, fh, indent=2)
        fh.write("\n")


def merge_symbols(old: Dict, new: Dict) -> Dict:
    """new's header and entries, but every entry old already has (by address) is kept as it is:
    labels made in Ghidra and exported win over regenerated ones"""
    have = {f["address"].upper(): f for f in old.get("functions", [])}
    for f in new["functions"]:
        have.setdefault(f["address"].upper(), f)
    out = dict(old)
    for k, v in new.items():
        if k != "functions" and v is not None:
            out.setdefault(k, v)
    out["functions"] = [have[k] for k in sorted(have, key=lambda a: int(a, 16))]
    return out


def add_name(db: Dict, address: int, name: str, source: str, confidence: str, note: str,
             size: Optional[int] = None, force: bool = False) -> Dict:
    """put a name in a symbol file: a new entry, or one replacing an unnamed (pdata) entry or
    a weaker guess. A name from a stronger source (an import, the engine's own table, an earlier
    live check) is kept unless force. Returns the entry."""
    if source not in SOURCES or confidence not in CONFIDENCE:
        raise ValueError(f"source one of {SOURCES}, confidence one of {CONFIDENCE}")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_@:.$]*", name):
        raise ValueError(f"{name!r}: not a symbol name")
    key = f"{address:08X}"
    funcs = db.setdefault("functions", [])
    taken = next((f for f in funcs if f["name"] == name and f["address"].upper() != key), None)
    if taken:
        raise ValueError(f"{name} is already the name of {taken['address']}")
    old = next((f for f in funcs if f["address"].upper() == key), None)
    weak = ("pdata", "ai-guess")
    if old and old["source"] not in weak and not force:
        raise ValueError(f"{key} is already {old['name']} ({old['source']}, {old['confidence']}); "
                         "pass force to replace it")
    entry = {"address": key, "name": name, "source": source, "confidence": confidence, "note": note}
    if old:
        for k in ("size", "fid"):
            if k in old:
                entry[k] = old[k]
        if old["name"] != name and old["source"] != "pdata":
            entry["note"] = f"{note} (was {old['name']}, {old['source']})"
        funcs[funcs.index(old)] = entry
    else:
        funcs.append(entry)
        funcs.sort(key=lambda f: int(f["address"], 16))
    if size and "size" not in entry:
        entry["size"] = size
    check_symbols(db)
    return entry


def cached_functions(cache_dir: str, module: str, timestamp: str) -> List[Dict]:
    """the function table function_symbols cached for this build of a module (any base)"""
    import glob
    for p in sorted(glob.glob(os.path.join(cache_dir, f"functions-{module}-{timestamp}-*.json"))):
        with open(p, encoding="utf-8") as fh:
            d = json.load(fh)
        return d.get("functions", d) if isinstance(d, dict) else d
    return []


def unnamed_callers(events: List[Dict], db: Dict, table: List[Dict]) -> List[Dict]:
    """from a remote files capture: the functions in the symbol file's module that call the
    kernel's file functions themselves, by call site (lr - 4), with what they call, how often,
    who calls them and a few paths. Named ones are marked, so only new work stands out."""
    import bisect
    base = int(db.get("base") or "82000000", 16)
    starts = sorted((int(f["address"], 16), f.get("size")) for f in table)
    keys = [a for a, _ in starts]
    names = {int(f["address"], 16): f for f in db.get("functions", [])}

    def owner(a):
        i = bisect.bisect_right(keys, a) - 1
        if i < 0:
            return None
        st, size = starts[i]
        return st if not size or a < st + size else None
    out: Dict[int, Dict] = {}
    module = db.get("module", "default.xex").lower()
    for e in events:
        caller = e.get("caller") if isinstance(e.get("caller"), str) else ""
        mod = e.get("module") or (caller.split("+0x")[0] if re.match(r"[\w.]+\.(xex|exe|dll)\+0x", caller)
                                  else None)
        if not mod or mod.lower() != module:
            continue                             # another module at the same base (Aurora), or unknown
        lr = e.get("lr")
        if isinstance(lr, str):
            lr = int(lr, 16)
        if not lr and isinstance(e.get("caller"), str) and "+0x" in e["caller"] \
                and e["caller"].startswith(db.get("module", "default.xex")):
            lr = base + int(e["caller"].split("+0x")[1], 16) + 4
        if not lr:
            continue
        site = lr - 4
        f = owner(site)
        if f is None:
            continue
        r = out.setdefault(f, {"address": f, "name": (names.get(f) or {}).get("name"),
                               "source": (names.get(f) or {}).get("source"), "calls": {},
                               "sites": set(), "parents": {}, "paths": set()})
        r["calls"][e["call"]] = r["calls"].get(e["call"], 0) + 1
        r["sites"].add(site - f)
        if e.get("path"):
            r["paths"].add(e["path"])
        st = e.get("stack") or []
        if len(st) > 1:
            p = owner((int(st[1], 16) if isinstance(st[1], str) else st[1]) - 4)
            if p is not None:
                r["parents"][p] = r["parents"].get(p, 0) + 1
    return sorted(out.values(), key=lambda r: -sum(r["calls"].values()))


# ---- the bundled database: name <-> address for a loaded module ----
def symbol_dirs() -> List[str]:
    """where symbol files are looked for, first match wins: $XBDSM_SYMBOLS (os.pathsep-separated;
    your own labels), then the database bundled with xbdsm"""
    extra = [d for d in os.environ.get("XBDSM_SYMBOLS", "").split(os.pathsep) if d]
    return extra + [SYMBOLS_DIR]


def symbols_path(title: str, dirs: Optional[List[str]] = None) -> Optional[str]:
    for d in dirs if dirs is not None else symbol_dirs():
        p = os.path.join(d, f"{title.upper()}.json")
        if os.path.exists(p):
            return p
    return None


def bundled_titles(dirs: Optional[List[str]] = None) -> List[str]:
    out = set()
    for d in dirs if dirs is not None else symbol_dirs():
        if os.path.isdir(d):
            out.update(f[:-5].upper() for f in os.listdir(d)
                       if f.endswith(".json") and re.fullmatch(r"[0-9A-Fa-f]{8}\.json", f))
    return sorted(out)


def export_ordinal(module: str, name: str) -> Optional[int]:
    """the ordinal of a kernel/xam export by name (XamInputGetState -> 401), from Xenia's tables"""
    export_name("xam.xex", 0)                      # loads the table
    for o, v in (_exports_cache or {}).get(module.lower(), {}).items():
        if v[0] == name:
            return int(o)
    return None


class Symbols:
    """one module's names. Addresses in the file are where the module loads by default (the
    file's "base"); pass base= where it is loaded now and every address is shifted to match.

        s = Symbols.for_title("415607F7", timestamp=0x4876A81A)
        s.name_at(0x82252EA0)        -> "SioDevice_Update+0x10"
        s.address_of("CFunc_LoadPak") -> 0x8218B388
    """

    def __init__(self, db: Dict, base: Optional[int] = None, path: Optional[str] = None):
        check_symbols(db)
        self.db, self.path = db, path
        self.title_id = db.get("title_id")
        self.module = db.get("module")
        self.timestamp = int(db["module_timestamp"], 16) if db.get("module_timestamp") else None
        self.file_base = int(db.get("base") or f"{DEFAULT_BASE:X}", 16)
        self.base = self.file_base if base is None else base
        delta = self.base - self.file_base
        self.entries: List[Dict] = []
        for f in db["functions"]:
            a = (int(f["address"], 16) if isinstance(f["address"], str) else f["address"]) + delta
            self.entries.append(dict(f, addr=a))
        self.entries.sort(key=lambda e: e["addr"])
        self._starts = [e["addr"] for e in self.entries]
        self._by_name: Dict[str, Dict] = {}
        for e in self.entries:
            self._by_name.setdefault(e["name"], e)
            self._by_name.setdefault(e["name"].lower(), e)

    @classmethod
    def for_title(cls, title: str, timestamp: Optional[int] = None, base: Optional[int] = None,
                  dirs: Optional[List[str]] = None) -> Optional["Symbols"]:
        """the symbols for a title, or None when there are none or they're for another build
        (a different module timestamp: a title update moves everything, so no names beat
        wrong names)"""
        p = symbols_path(title, dirs)
        if not p:
            return None
        s = cls(load_symbols(p), base=base, path=p)
        if timestamp is not None and s.timestamp is not None and s.timestamp != timestamp:
            return None
        return s

    @classmethod
    def for_module(cls, x: Xbdm, module: str = "default.xex", title: Optional[str] = None,
                   dirs: Optional[List[str]] = None) -> Optional["Symbols"]:
        """the symbols for a module loaded on the console now (its base and timestamp from
        xbdm's module list; the title from xbeinfo, or title= for GOD games)"""
        for m in x.modules():
            if m.get("name", "").lower() == module.lower():
                break
        else:
            return None
        ts = int(m["timestamp"], 0) if m.get("timestamp") else None
        t = title or title_id(x) or cls.title_for_timestamp(ts, dirs)
        if not t:
            return None
        return cls.for_title(t, timestamp=ts, base=int(m["base"], 0), dirs=dirs)

    @staticmethod
    def title_for_timestamp(timestamp: Optional[int], dirs: Optional[List[str]] = None) -> Optional[str]:
        """the symbol file built from a module with this timestamp (GOD games: xbdm reports only
        a package path, not the title ID, but the module timestamp is exact per build)"""
        if not timestamp:
            return None
        for t in bundled_titles(dirs):
            try:
                ts = load_symbols(symbols_path(t, dirs)).get("module_timestamp")
            except (OSError, ValueError):
                continue
            if ts and int(ts, 16) == timestamp:
                return t
        return None

    def lookup(self, addr: int) -> Optional[Tuple[Dict, int]]:
        """(entry, offset) of the named function containing addr: inside its size, or exactly
        at its start when the size isn't known"""
        i = bisect.bisect_right(self._starts, addr) - 1
        if i < 0:
            return None
        e = self.entries[i]
        off = addr - e["addr"]
        if off == 0 or (e.get("size") and off < e["size"]):
            return e, off
        return None

    def name_at(self, addr: int) -> Optional[str]:
        hit = self.lookup(addr)
        if not hit:
            return None
        e, off = hit
        return e["name"] + (f"+0x{off:X}" if off else "")

    def entry(self, name: str) -> Optional[Dict]:
        return self._by_name.get(name) or self._by_name.get(name.lower())

    def address_of(self, name: str) -> Optional[int]:
        """a name, or NAME+0xOFF, to an address (exact name first, then case-insensitive)"""
        m = re.fullmatch(r"(.+?)\+(0x[0-9A-Fa-f]+|\d+)", name.strip())
        base_name, off = (m.group(1), int(m.group(2), 0)) if m else (name.strip(), 0)
        e = self.entry(base_name)
        return e["addr"] + off if e else None

    def __len__(self) -> int:
        return len(self.entries)


# ---- names inside the system modules (kernel, xam) ----
SYSTEM_MODULES = ("xboxkrnl.exe", "xam.xex")


def system_symbols_db(image: bytes, module: str, base: int, timestamp: Optional[int] = None) -> Optional[Dict]:
    """a symbol file for a system module's image: each export (found with its export table)
    named from Xenia's tables, with its size from the module's .pdata when the export starts a
    function there (so frames inside it get Name+0x.. and frames elsewhere get no name)"""
    at = find_export_table(image, base, len(image))
    if at is None:
        return None
    exports = parse_export_table(image[at:])[1]
    sizes, code = {}, None
    try:
        info = pe_info(image[:0x1000])
        code = [(base + c["rva"], base + c["rva"] + c["size"]) for c in info["sections"]
                if c["flags"] & (SCN_EXEC | SCN_CODE)]
        if info["pdata"]:
            rva, size = info["pdata"]
            sizes = {f["start"]: f["size"] for f in parse_pdata(image[rva:rva + size])}
    except ValueError:
        pass
    funcs, seen = [], set()
    for ordinal, addr in sorted(exports.items()):
        if addr in seen or not base <= addr < base + len(image) or addr % 4 or \
                (code and not any(lo <= addr < hi for lo, hi in code)):
            continue                                   # data exports, or one routine twice
        hit = export_name(module, ordinal)
        if not hit:
            continue
        seen.add(addr)
        e = {"address": f"{addr:08X}", "name": hit[0], "source": "export", "confidence": "certain",
             "note": f"{module} ordinal {ordinal} (name from Xenia)"}
        if sizes.get(addr):
            e["size"] = sizes[addr]
        funcs.append(e)
    return {"format": 1, "title_id": None, "game": module, "module": module, "base": f"{base:08X}",
            "module_timestamp": f"{timestamp:08X}" if timestamp else None, "functions": funcs}


def system_symbols(x: Xbdm, module: str, cache_dir: Optional[str] = None) -> Optional["Symbols"]:
    """names inside a loaded system module (xboxkrnl.exe, xam.xex), read from its image in RAM
    once per build and cached in cache_dir"""
    m = next((m for m in x.modules() if m.get("name", "").lower() == module.lower()), None)
    if m is None:
        return None
    base, size = int(m["base"], 0), int(m["size"], 0)
    ts = int(m["timestamp"], 0) if m.get("timestamp") else None
    path = os.path.join(cache_dir, f"system-{module}-{ts or 0:08X}-{base:08X}.json") if cache_dir else None
    if path and os.path.exists(path):
        return Symbols(load_symbols(path), path=path)
    db = system_symbols_db(read_image(x, base, size), module, base, ts)
    if db is None:
        return None
    if path:
        os.makedirs(cache_dir, exist_ok=True)
        save_symbols(db, path)
    return Symbols(db, path=path)


def function_symbols(x: Xbdm, module: str, cache_dir: Optional[str] = None) -> Optional["Symbols"]:
    """every function a loaded module's .pdata lists, unnamed ones as Ghidra names them
    (FUN_824b00f8): frames then group by function instead of by return address, and match what
    Ghidra shows. Read from RAM (the first page and .pdata only), cached per build"""
    m = next((m for m in x.modules() if m.get("name", "").lower() == module.lower()), None)
    if m is None:
        return None
    base, size = int(m["base"], 0), int(m["size"], 0)
    ts = int(m["timestamp"], 0) if m.get("timestamp") else None
    path = os.path.join(cache_dir, f"functions-{module}-{ts or 0:08X}-{base:08X}.json") if cache_dir else None
    if path and os.path.exists(path):
        return Symbols(load_symbols(path), path=path)
    try:
        info = pe_info(x.read_memory(base, 0x1000))
    except (ValueError, XbdmError):
        return None
    if not info["pdata"]:
        return None
    rva, n = info["pdata"]
    if not 0 < rva < size or n > 0x400000:
        return None
    funcs = [{"address": f"{f['start']:08X}", "name": f"FUN_{f['start']:08x}", "source": "pdata",
              "confidence": "certain", "size": f["size"]}
             for f in parse_pdata(read_image(x, base + rva, n))
             if base <= f["start"] < base + size and f["size"]]
    db = {"format": 1, "title_id": None, "game": module, "module": module, "base": f"{base:08X}",
          "module_timestamp": f"{ts:08X}" if ts else None, "functions": funcs}
    if path:
        os.makedirs(cache_dir, exist_ok=True)
        save_symbols(db, path)
    return Symbols(db, path=path)


class SymbolSet:
    """the game's names plus the system modules' (kernel, xam): name_at asks each; address_of
    and entry only the game's (names in system code aren't trace targets)"""

    def __init__(self, game: Optional["Symbols"], system: Iterable[Optional["Symbols"]] = ()):
        self.game = game
        self.members = [m for m in [game, *system] if m is not None]
        self.title_id = game.title_id if game else None
        self.path = game.path if game else None

    def name_at(self, addr: int) -> Optional[str]:
        for m in self.members:
            n = m.name_at(addr)
            if n:
                return n
        return None

    def lookup(self, addr: int):
        for m in self.members:
            hit = m.lookup(addr)
            if hit:
                return hit
        return None

    def address_of(self, name: str) -> Optional[int]:
        return self.game.address_of(name) if self.game else None

    def entry(self, name: str):
        return self.game.entry(name) if self.game else None

    def __len__(self) -> int:
        return len(self.game) if self.game else 0


def all_symbols(x: Xbdm, cache_dir: Optional[str] = None) -> SymbolSet:
    """the running game's symbol file (if any) and names inside the kernel and xam"""
    cache_dir = cache_dir or os.path.join(os.path.expanduser("~"), ".xbdsm", "cache")
    game = Symbols.for_module(x)
    system = []
    for mod in SYSTEM_MODULES:
        try:
            system.append(system_symbols(x, mod, cache_dir))
        except (XbdmError, OSError, ValueError):
            pass
    for m in x.modules():                         # last: FUN_ names where nothing better
        try:
            system.append(function_symbols(x, m.get("name", ""), cache_dir))
        except (XbdmError, OSError, ValueError):
            pass
    return SymbolSet(game, system)
