"""Read-only backups of profiles and game saves.

Profiles live in <drive>/Content/<16-hex XUID>/ (FFFE07D1 is the profile itself, the other
folders are per-game saves). They can be on the hard drive and on the console's built-in memory
(OnBoardMU), so every drive is checked. Nothing is ever written to the console here: restoring
a save is a deliberate manual copy.

Each backup is a folder in ~/.xbdsm/saves/<timestamp>/ with a manifest of size and CRC.
Files unchanged since the previous backup are copied from it instead of downloaded again.
"""
import ftplib
import json
import os
import re
import shutil
import time
from typing import List, Optional

from .console import Console, crc32_file

PROFILE = re.compile(r"^[0-9A-Fa-f]{16}$")


def _profile_dirs(con: Console) -> List[str]:
    out = []
    for d in con.listdir("/"):
        if not d.is_dir:
            continue
        try:
            ents = con.listdir(f"/{d.name}/Content")
        except Exception:
            continue
        for e in ents:
            if e.is_dir and PROFILE.match(e.name) and e.name != "0" * 16:
                out.append(f"/{d.name}/Content/{e.name}")
    return out


def root(con: Console) -> str:
    return os.path.join(con.cfg.state_dir, "saves")


def backups(con: Console) -> List[str]:
    r = root(con)
    if not os.path.isdir(r):
        return []
    return sorted(n for n in os.listdir(r) if os.path.exists(os.path.join(r, n, "manifest.json")))


def load_manifest(con: Console, name: str) -> dict:
    with open(os.path.join(root(con), name, "manifest.json"), encoding="utf-8") as fh:
        return json.load(fh)


def backup(con: Console, note: str = "", log=print) -> dict:
    prev = backups(con)
    prev_man = load_manifest(con, prev[-1]) if prev else {"files": {}}
    prev_dir = os.path.join(root(con), prev[-1]) if prev else None
    name = time.strftime("%Y%m%d-%H%M%S")
    dst, i = os.path.join(root(con), name), 1
    while os.path.exists(dst):
        i += 1
        dst = os.path.join(root(con), f"{name}-{i}")
    tmp = dst + ".partial"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    files, fetched, reused, locked = {}, 0, 0, []
    for base in _profile_dirs(con):
        for rel, size in con.walk(base):
            remote = f"{base}/{rel}"
            local_rel = remote.lstrip("/")
            local = os.path.join(tmp, *local_rel.split("/"))
            os.makedirs(os.path.dirname(local), exist_ok=True)
            old = prev_man["files"].get(remote)
            try:
                crc = f"{con.crc(remote):08X}"
                if old and old["size"] == size and old["crc"] == crc and prev_dir:
                    shutil.copy2(os.path.join(prev_dir, *old["local"].split("/")), local)
                    reused += 1
                else:
                    con.download(remote, local)
                    if f"{crc32_file(local):08X}" != crc or os.path.getsize(local) != size:
                        raise RuntimeError(f"{remote}: copy doesn't match the console; backup not kept")
                    fetched += 1
                files[remote] = {"size": size, "crc": crc, "local": local_rel}
            except ftplib.error_perm:
                # the console holds it open (a signed-in profile, a running game's save):
                # keep the previous copy if there is one, and say so
                locked.append(remote)
                if old and prev_dir:
                    shutil.copy2(os.path.join(prev_dir, *old["local"].split("/")), local)
                    files[remote] = dict(old, locked=True)
    for p in locked:
        log(f"in use on the console, {'previous copy kept' if p in files else 'NOT backed up'}: {p}")
    if prev and fetched == 0 and not locked and set(files) == set(prev_man["files"]):
        shutil.rmtree(tmp)
        log(f"saves unchanged since the backup in {prev_dir}")
        return prev_man
    man = {"saved": time.strftime("%Y-%m-%d %H:%M:%S"), "note": note, "files": files,
           "fetched": fetched, "unchanged": reused, "locked": locked}
    with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=2)
    os.replace(tmp, dst)
    log(f"saves backed up to {dst}: {len(files)} files "
        f"({fetched} copied, {reused} unchanged since the last backup)")
    return man


def changes(con: Console, name: Optional[str] = None) -> List[str]:
    """how the console's saves differ from a backup (default: the latest)"""
    names = backups(con)
    if not names:
        return ["no save backup yet"]
    man = load_manifest(con, name or names[-1])
    now = {}
    for base in _profile_dirs(con):
        for rel, size in con.walk(base):
            now[f"{base}/{rel}"] = size
    out = []
    for p, info in man["files"].items():
        if p not in now:
            out.append(f"gone:    {p}")
        elif now[p] != info["size"] or f"{con.crc(p):08X}" != info["crc"]:
            out.append(f"changed: {p}")
    out += [f"new:     {p}" for p in now if p not in man["files"]]
    return out
