"""Installed games: list with real names (from Aurora's database, read-only), verify, delete."""
import os
import re
import sqlite3
from dataclasses import dataclass
from typing import Dict, List, Optional

from .console import Console


@dataclass
class Game:
    folder: str          # console path
    title_id: Optional[str]
    name: Optional[str]
    kind: str            # GOD, extracted, partial GOD, unknown
    where: str           # Games or Content


def aurora_titles(con: Console) -> Dict[str, str]:
    """title id (8 hex, upper) or top folder name (lower) -> title name. Read-only copy."""
    local = os.path.join(con.cfg.state_dir, "content.db")
    try:
        con.download(con.cfg.aurora_db, local)
    except Exception:
        if not os.path.exists(local):
            return {}
    out = {}
    db = sqlite3.connect(f"file:{local}?mode=ro", uri=True)
    try:
        for tid, name, directory in db.execute("select TitleId, TitleName, Directory from ContentItems"):
            if tid is not None:
                out.setdefault(f"{tid & 0xFFFFFFFF:08X}", name)
            m = re.match(r"\\games\\([^\\]+)", directory or "", re.I)
            if m:
                out.setdefault(m.group(1).lower(), name)
    finally:
        db.close()
    return out


def _classify(con: Console, path: str) -> str:
    try:
        ents = con.listdir(path)
    except Exception:
        return "unreadable"
    names = {e.name.lower() for e in ents}
    if "default.xex" in names:
        return "extracted"
    if "00007000" in names:
        sub = con.listdir(path + "/00007000")
        dirs = {e.name for e in sub if e.is_dir}
        heads = [e for e in sub if not e.is_dir and e.name + ".data" in dirs]
        if len(heads) == 1:
            return "GOD"
        return "partial GOD (no header/data pair)"
    if not ents:
        return "empty"
    return "unknown"


def installed(con: Console) -> List[Game]:
    names = aurora_titles(con)
    out = []
    for root, where in ((con.cfg.games_dir, "Games"), (con.cfg.content_dir, "Content")):
        try:
            ents = con.listdir(root)
        except Exception:
            continue
        for e in ents:
            if not e.is_dir:
                continue
            tid = e.name.upper() if re.fullmatch(r"[0-9A-Fa-f]{8}", e.name) else None
            if where == "Content" and (tid is None or tid.startswith("FFF")):
                continue     # profiles, system content
            path = root.rstrip("/") + "/" + e.name
            kind = _classify(con, path)
            if where == "Content" and kind not in ("GOD", "partial GOD (no header/data pair)"):
                continue     # DLC/title updates/saves live in Content too; only list game installs
            if tid is None and kind == "extracted":    # a folder named otherwise (Halo 3)
                tid = extracted_title_id(con, path)
            name = names.get(tid) if tid else None
            name = name or names.get(e.name.lower())
            out.append(Game(path, tid, name, kind, where))
    return out


def extracted_title_id(con: Console, folder: str) -> Optional[str]:
    """the title ID from an extracted game's default.xex header: the first 64 KB read once,
    then cached by path and file size (state_dir/cache/title-ids.json)"""
    import json
    from .xex import title_id_of
    try:
        xex = next((e for e in con.listdir(folder) if e.name.lower() == "default.xex"), None)
    except Exception:
        return None
    if xex is None:
        return None
    path = folder.rstrip("/") + "/" + xex.name
    key = f"{path}|{getattr(xex, 'size', '')}"
    cache = os.path.join(con.cfg.state_dir, "cache", "title-ids.json")
    known = {}
    try:
        with open(cache, encoding="utf-8") as fh:
            known = json.load(fh)
    except (OSError, ValueError):
        pass
    if key in known:
        return known[key]
    try:
        tid = title_id_of(con.read_head(path, 0x10000))
    except Exception:
        return None
    known[key] = tid
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump(known, fh, indent=1)
    return tid


def find(con: Console, key: str) -> Game:
    games = installed(con)
    hits = [g for g in games if key.lower() in (g.folder.lower(), g.folder.rsplit("/", 1)[1].lower())]
    if len(hits) != 1:                             # a title id, also for folders named otherwise
        hits = [g for g in games if g.title_id and key.lower() == g.title_id.lower()]
    if len(hits) != 1:
        hits = [g for g in games if g.name and key.lower() == g.name.lower()]
    if len(hits) != 1:
        hits = [g for g in games if g.name and key.lower() in g.name.lower()]
    if len(hits) != 1:
        listing = "\n  ".join(f"{g.folder}  {g.name or '?'}" for g in games)
        raise SystemExit(f"{key!r} matches {len(hits)} installed games:\n  {listing}")
    return hits[0]


def delete(con: Console, game: Game, typed_name: str, log=print) -> int:
    """typed_name must be the game's name (or its folder name if Aurora doesn't know it)"""
    want = game.name or game.folder.rsplit("/", 1)[1]
    if typed_name.strip().lower() != want.strip().lower():
        raise SystemExit(f"not deleted: you typed {typed_name!r}, the folder holds {want!r}")
    if game.where == "Content":
        # only the install: the title folder also holds its shared saves and DLC
        n = con.rmtree(game.folder + "/00007000")
        if not con.listdir(game.folder):
            con.rmtree(game.folder)
        log(f"deleted {game.folder}/00007000 ({want}), {n} files; saves and DLC kept")
        return n
    n = con.rmtree(game.folder)
    log(f"deleted {game.folder} ({want}), {n} files")
    return n


def launch_path(con: Console, game: Game) -> str:
    """the path Aurora's SITE LAUNCH takes: FTP style (/Hdd1/...)"""
    if game.kind == "GOD":
        from .god import find_header_remote
        return find_header_remote(con, game.folder)
    if game.kind == "extracted":
        return game.folder + "/default.xex"
    raise SystemExit(f"{game.folder} is {game.kind}; can't launch it")


def launch(con: Console, game: Game):
    con.launch(launch_path(con, game))


# ---- what's installed for each game: saves, DLC, title updates (read-only) ----
CONTENT_TYPES = {"00000001": "saves", "00000002": "DLC", "000B0000": "title update",
                 "00000003": "publisher content", "00090000": "avatar items",
                 "00080000": "demo/trailer", "00010000": "profile", "00040000": "theme/picture"}
CONTENT_DRIVES = ("/Hdd1", "/OnBoardMU", "/Usb0", "/Usb1")


def installed_content(con: Console, names: Optional[Dict[str, str]] = None) -> List[dict]:
    """one row per (drive, owner, title, content type): what kind, how many items. Owners are
    'shared' (any profile) or 'profile N' (numbered, never the profile ID). Plus Aurora's own
    title update store."""
    names = names if names is not None else aurora_titles(con)
    rows, profiles = [], {}
    for drive in CONTENT_DRIVES:
        root = drive + "/Content"
        try:
            owners = [e.name for e in con.listdir(root) if e.is_dir]
        except Exception:
            continue
        for o in owners:
            who = "shared" if o == "0000000000000000" else \
                profiles.setdefault(o, f"profile {len(profiles) + 1}")
            for t in [e.name for e in con.listdir(f"{root}/{o}") if e.is_dir]:
                for ct in [e.name for e in con.listdir(f"{root}/{o}/{t}") if e.is_dir]:
                    items = con.listdir(f"{root}/{o}/{t}/{ct}")
                    rows.append({"drive": drive.strip("/"), "owner": who, "title_id": t.upper(),
                                 "name": names.get(t.upper(), ""), "type": CONTENT_TYPES.get(ct.upper(), ct),
                                 "items": len(items), "bytes": sum(e.size for e in items if not e.is_dir)})
    tu = con.cfg.aurora_db.rsplit("/Databases/", 1)[0] + "/TitleUpdates"
    try:
        for e in con.listdir(tu):
            if not re.match(r"[0-9A-Fa-f]{8}", e.name):
                continue                        # Aurora's cache folder and such
            rows.append({"drive": "Aurora", "owner": "shared", "title_id": e.name.upper()[:8],
                         "name": names.get(e.name.upper()[:8], ""), "type": "title update (Aurora's store)",
                         "items": 1, "bytes": e.size})
    except Exception:
        pass
    return rows


def install_folder(con: Console, local: str, name: Optional[str] = None,
                   progress=None, log=print) -> str:
    """copy a folder from this PC (homebrew, an extracted game: default.xex at its top) to
    <games_dir>/<name>; every file checked by CRC on the console. Returns the console folder."""
    import re as _re
    local = os.path.abspath(local)
    if not os.path.isfile(os.path.join(local, "default.xex")):
        raise ValueError(f"{local}: no default.xex at the top of the folder")
    name = name or os.path.basename(local.rstrip("\\/"))
    if not _re.fullmatch(r"[A-Za-z0-9 _.()\-]{1,42}", name):
        raise ValueError(f"{name!r}: a folder name of up to 42 letters, digits, spaces and _.()-")
    dest = con.cfg.games_dir.rstrip("/") + "/" + name
    try:
        there = con.size(dest + "/default.xex") is not None
    except Exception:                        # the folder doesn't exist yet (550)
        there = False
    if there:
        raise ValueError(f"{dest} already has a default.xex: delete it first or pick another name")
    files = []
    for root, _dirs, names in os.walk(local):
        for n in names:
            src = os.path.join(root, n)
            rel = os.path.relpath(src, local).replace(os.sep, "/")
            if any(len(part) > 42 for part in rel.split("/")):
                raise ValueError(f"{rel}: FATX names are 42 characters at most")
            files.append((src, dest + "/" + rel))
    for src, path in sorted(files, key=lambda f: f[1] != dest + "/default.xex"):
        log(f"{path} ({os.path.getsize(src):,} bytes)")
        con.upload(src, path, verify=True, progress=progress)
    return dest

