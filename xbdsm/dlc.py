"""Install DLC packages (STFS files: CON/LIVE/PIRS) into the shared Content folder.

Each package's own header names its game (title ID) and content type, so the destination is
<content_dir>/<TitleID>/00000002/<file name>: the folder the game looks in for every profile.
Only DLC (content type 00000002) is accepted; the file keeps its name (games find packages by
header, and the name is what the console wrote originally). Uploads are checked by CRC.
"""
import os
import struct
from typing import Dict, Iterable, List

from .console import Console, crc32_file

MAGICS = (b"CON ", b"LIVE", b"PIRS")
DLC = 0x00000002
OFF_TYPE, OFF_TITLE, OFF_NAME = 0x344, 0x360, 0x411


class NotDlc(ValueError):
    pass


def header(path: str) -> Dict:
    with open(path, "rb") as fh:
        h = fh.read(0x500)
    if len(h) < 0x500 or h[:4] not in MAGICS:
        raise NotDlc(f"{path}: not an Xbox 360 content package")
    ctype = struct.unpack(">I", h[OFF_TYPE:OFF_TYPE + 4])[0]
    tid = struct.unpack(">I", h[OFF_TITLE:OFF_TITLE + 4])[0]
    name = h[OFF_NAME:OFF_NAME + 0x80].decode("utf-16-be", "replace").split("\0")[0]
    return {"path": path, "magic": h[:4].decode().strip(), "type": ctype,
            "title_id": f"{tid:08X}", "name": name, "bytes": os.path.getsize(path)}


def find_packages(paths: Iterable[str]) -> List[str]:
    """files as given; folders searched for package files"""
    out = []
    for p in paths:
        if os.path.isdir(p):
            for root, _dirs, files in os.walk(p):
                for f in sorted(files):
                    fp = os.path.join(root, f)
                    with open(fp, "rb") as fh:
                        if fh.read(4) in MAGICS:
                            out.append(fp)
        else:
            out.append(p)
    return out


def plan(paths: Iterable[str], content_dir: str) -> List[Dict]:
    out = []
    for fp in find_packages(paths):
        h = header(fp)
        if h["type"] != DLC:
            raise NotDlc(f"{fp}: content type {h['type']:08X}, not DLC (00000002)")
        h["dest"] = f"{content_dir.rstrip('/')}/{h['title_id']}/00000002/{os.path.basename(fp)}"
        out.append(h)
    return out


def install(con: Console, items: List[Dict], log=print, progress=None) -> int:
    """upload each package unless the same file is already there; returns packages copied"""
    copied = 0
    for it in items:
        folder = it["dest"].rsplit("/", 1)[0]
        try:
            there = {e.name: e for e in con.listdir(folder)}
        except Exception:
            there = {}
        name = it["dest"].rsplit("/", 1)[1]
        if name in there and there[name].size == it["bytes"] and \
                con.crc(it["dest"]) == crc32_file(it["path"]):
            log(f"  already installed: {it['name'] or name}")
            continue
        con.mkdirs(folder)
        con.upload(it["path"], it["dest"], verify=True, progress=progress)
        log(f"  installed {it['name'] or name} ({it['bytes'] / 1e6:.1f} MB) -> {it['dest']}")
        copied += 1
    return copied
