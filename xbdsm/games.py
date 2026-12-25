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
            name = names.get(tid) if tid else None
            name = name or names.get(e.name.lower())
            out.append(Game(path, tid, name, kind, where))
    return out


def find(con: Console, key: str) -> Game:
    games = installed(con)
    hits = [g for g in games if key.lower() in (g.folder.lower(), g.folder.rsplit("/", 1)[1].lower())]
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
