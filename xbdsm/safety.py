"""Keep the console playable between modding sessions.

- A write allowlist: the tool may only change the plugin folder's .xex/.ini files and its own
  backup folder, pploader.ini, the AnyLink app folder and game folders. Profiles and saves
  (Hdd1/Content/<profile>), the dashboard, PeerPressure's own system files and everything else
  are refused, whatever a command asks for.
- A known-good snapshot of the files that make up the console's normal state (the plugins
  pploader.ini loads, pploader.ini itself, AnyLink's settings), with local copies.
- Sessions: plugin and pploader changes are only allowed inside a session, and ending the
  session restores the known-good snapshot and checks it byte for byte on the console.
"""
import json
import os
import re
import shutil
import time
from typing import Dict, List, Optional

from .config import Config
from .console import Console, split

SETTINGS_FILES = ("remap.ini", "config.ini")


class Refused(RuntimeError):
    pass


def norm(p: str) -> str:
    return "/" + p.replace("\\", "/").strip("/")


def _under(path: str, root: str) -> bool:
    path, root = norm(path).lower(), norm(root).lower()
    return path == root or path.startswith(root + "/")


def aurora_art_dir(cfg: Config) -> str:
    """Aurora's GameData folder, next to its Databases folder"""
    db = norm(cfg.aurora_db)
    return db.rsplit("/", 2)[0] + "/GameData"


INSTALL_TYPES = {"00007000": "game (GOD)", "00000002": "DLC"}

# homebrew title IDs in the FFFxxxxx range (otherwise system titles) whose Aurora art may be
# written; each added with the user's OK. FFFF3601: AnyLink 360 Manager (2026-12-27)
ART_HOMEBREW_FFF = {"FFFF3601"}


def check_write(cfg: Config, path: str):
    """raise Refused unless the tool is allowed to create, change or delete this path"""
    p = norm(path)
    if ".." in p.split("/"):
        raise Refused(f"{path}: relative paths are refused")
    if p.lower() == norm(cfg.pploader_ini).lower():
        return
    if _under(p, cfg.backup_dir) or _under(p, cfg.anylink_dir) or _under(p, cfg.games_dir):
        if norm(p).lower() == norm(cfg.games_dir).lower():
            raise Refused(f"{path}: the games folder itself can't be changed")
        return
    if _under(p, cfg.content_dir):
        # only <content_dir>/<TitleID>/... (GOD installs). Content_dir is the shared,
        # non-profile folder; profile folders (saves) are elsewhere and never allowed.
        # Inside a title's folder only game installs and DLC: shared saves (00000001), title
        # updates and everything else stay untouchable. The title folder itself may be made
        # (a new install) or removed once empty (rmtree checks every path inside first).
        rel = p[len(norm(cfg.content_dir)):].strip("/").split("/")
        if rel and re.fullmatch(r"[0-9A-Fa-f]{8}", rel[0]):
            if rel[0].upper().startswith("FFF"):
                raise Refused(f"{path}: {rel[0]} is Xbox system content (dashboard/avatars)")
            if len(rel) == 1 or rel[1].upper() in INSTALL_TYPES:
                return
            raise Refused(f"{path}: only game installs and DLC ({', '.join(INSTALL_TYPES)}) "
                          f"may be changed in a title's folder")
        raise Refused(f"{path}: only title folders under {cfg.content_dir} may be changed")
    art = aurora_art_dir(cfg)
    if _under(p, art):
        # only Aurora's art files of one game: GameData/<TID>_<id>/(GC|BK|GL|SS)<TID>.asset
        rel = p[len(norm(art)):].strip("/").split("/")
        if (len(rel) == 2 and re.fullmatch(r"([0-9A-Fa-f]{8})_[0-9A-Fa-f]{8}", rel[0])
                and re.fullmatch(r"(?i)(GC|BK|GL|SS)" + rel[0][:8] + r"\.asset", rel[1])
                and (not rel[0].upper().startswith("FFF") or rel[0][:8].upper() in ART_HOMEBREW_FFF)):
            return
        raise Refused(f"{path}: only a game's .asset art files under {art} may be changed")
    if _under(p, cfg.plugin_dir):
        d, n = split(p)
        if norm(d).lower() == norm(cfg.plugin_dir).lower() and re.search(r"\.(xex|ini|bak)$", n, re.I):
            return
        raise Refused(f"{path}: only plugin .xex/.ini files directly in {cfg.plugin_dir} may be changed")
    raise Refused(f"{path}: outside the folders this tool may change (saves, profiles, dashboard "
                  f"and system files are protected)")


def console_path(cfg: Config, ini_path: str) -> Optional[str]:
    """Hdd:\\PeerPressure\\x.xex -> /Hdd1/PeerPressure/x.xex (USB paths aren't tracked)"""
    s = ini_path.strip().replace("\\", "/")
    m = re.match(r"(?i)^hdd\d?:/(.*)$", s)
    return "/Hdd1/" + m.group(1) if m else None


def parse_pploader(text: str) -> Dict[str, str]:
    out = {}
    for line in text.splitlines():
        m = re.match(r"\s*(Plugin\d+)\s*=\s*(.*?)\s*$", line, re.I)
        if m:
            out[m.group(1)] = m.group(2)
    return out


class Safety:
    def __init__(self, con: Console):
        self.con = con
        self.cfg = con.cfg
        self.dir = os.path.join(self.cfg.state_dir, "known-good")
        self.manifest_path = os.path.join(self.dir, "manifest.json")
        self.session_path = os.path.join(self.cfg.state_dir, "session.json")
        self.back_up_saves = True

    # ---- what counts as the console's normal state ----
    def tracked_paths(self, pploader_text: str) -> List[str]:
        paths = [self.cfg.pploader_ini]
        for v in parse_pploader(pploader_text).values():
            cp = console_path(self.cfg, v) if v else None
            if cp:
                paths.append(cp)
        for n in SETTINGS_FILES:
            p = self.cfg.anylink_dir + "/" + n
            if self.con.exists(p):
                paths.append(p)
        return paths

    def manifest(self) -> Optional[dict]:
        if not os.path.exists(self.manifest_path):
            return None
        with open(self.manifest_path, encoding="utf-8") as fh:
            return json.load(fh)

    def save_known_good(self, note: str = "") -> dict:
        if self.session():
            raise Refused("a modding session is open; end it before saving a new known-good state")
        ini = self.con.read(self.cfg.pploader_ini).decode("latin-1")
        tmp = self.dir + ".new"
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        files = {}
        for i, p in enumerate(self.tracked_paths(ini)):
            local = os.path.join(tmp, f"{i:02d}_" + split(p)[1])
            self.con.download(p, local)
            from .console import crc32_file
            crc = crc32_file(local)
            if self.con.crc(p) != crc:
                raise RuntimeError(f"{p}: download doesn't match the console's CRC; not saved")
            files[p] = {"size": os.path.getsize(local), "crc": f"{crc:08X}", "local": os.path.basename(local)}
        man = {"saved": time.strftime("%Y-%m-%d %H:%M:%S"), "note": note, "files": files}
        with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(man, fh, indent=2)
        if os.path.exists(self.dir):
            old = self._archive_name()
            os.replace(self.dir, old)
        os.replace(tmp, self.dir)
        self.refresh_usb()
        return man

    def compare(self) -> List[str]:
        """differences between the console and the known-good state ([] = matches)"""
        man = self.manifest()
        if not man:
            return ["no known-good state saved yet (run: xbdsm known-good save)"]
        diffs = []
        for p, info in man["files"].items():
            sz = self.con.size(p)
            if sz is None:
                diffs.append(f"{p}: missing")
            elif sz != info["size"]:
                diffs.append(f"{p}: size {sz}, known-good {info['size']}")
            elif f"{self.con.crc(p):08X}" != info["crc"]:
                diffs.append(f"{p}: content differs from known-good")
        ini = self.con.read(self.cfg.pploader_ini).decode("latin-1")
        for p in self.tracked_paths(ini):
            if p not in man["files"] and p.lower() not in (k.lower() for k in man["files"]):
                diffs.append(f"{p}: loaded or present now, not part of known-good")
        return diffs

    def restore(self, log=print) -> List[str]:
        """put every known-good file back, then verify; returns remaining differences"""
        man = self.manifest()
        if not man:
            raise Refused("no known-good state saved; nothing to restore to")
        for p, info in man["files"].items():
            sz = self.con.size(p)
            if sz == info["size"] and f"{self.con.crc(p):08X}" == info["crc"]:
                continue
            check_write(self.cfg, p)
            log(f"restoring {p}")
            self.con.upload(os.path.join(self.dir, info["local"]), p, verify=True)
        return self.compare()

    def usb_status(self) -> Optional[str]:
        """None if no stick is configured or present; else 'current' or 'outdated'"""
        d = self.cfg.recovery_usb
        if not d or not os.path.isdir(d) or not self.manifest():
            return None
        p = os.path.join(d, "pploader.ini")
        if not os.path.exists(p):
            return "outdated"
        with open(p, "rb") as fh:
            have = parse_pploader(fh.read().decode("latin-1"))
        want = parse_pploader(self.recovery_ini().decode("latin-1"))
        norm_ = lambda m: {k: v.lower() for k, v in m.items() if v}
        return "current" if norm_(have) == norm_(want) else "outdated"

    def refresh_usb(self) -> Optional[str]:
        """write the known-good pploader.ini to the configured stick, if it's there"""
        d = self.cfg.recovery_usb
        if not d or not os.path.isdir(d):
            return None
        p = os.path.join(d, "pploader.ini")
        with open(p, "wb") as fh:
            fh.write(self.recovery_ini())
        return p

    def recovery_ini(self) -> bytes:
        """pploader.ini text of the known-good state, for a recovery USB stick"""
        man = self.manifest()
        if not man:
            raise Refused("no known-good state saved")
        info = man["files"][self.cfg.pploader_ini]
        with open(os.path.join(self.dir, info["local"]), "rb") as fh:
            return fh.read()

    # ---- pploader.ini ----
    def ini_value(self, path: str) -> str:
        """/Hdd1/x/y.xex -> Hdd:\\x\\y.xex"""
        m = re.match(r"(?i)^/Hdd1/(.+)$", norm(path))
        if not m:
            raise Refused(f"{path}: plugins must be on the hard drive (/Hdd1/...)")
        return "Hdd:\\" + m.group(1).replace("/", "\\")

    def plugins(self) -> Dict[str, str]:
        return parse_pploader(self.con.read(self.cfg.pploader_ini).decode("latin-1"))

    def edit_plugins(self, add: Optional[str] = None, remove: Optional[str] = None) -> str:
        """add or remove one plugin in pploader.ini (session only); returns the new text"""
        self.require_session("changing pploader.ini")
        slots = self.plugins()
        if add:
            val = self.ini_value(add)
            if any(v.lower() == val.lower() for v in slots.values()):
                raise Refused(f"{val} is already loaded")
            if self.con.size(add) is None:
                raise Refused(f"{add} isn't on the console")
            free = [k for k in sorted(slots, key=lambda k: int(k[6:])) if not slots[k]]
            if not free:
                raise Refused("no free plugin slot")
            slots[free[0]] = val
        if remove:
            val = self.ini_value(remove)
            hit = [k for k, v in slots.items() if v.lower() == val.lower()]
            if not hit:
                raise Refused(f"{val} isn't in pploader.ini")
            slots[hit[0]] = ""
        keys = sorted(slots, key=lambda k: int(k[6:]))
        new = "[Plugins]\r\n" + "\r\n".join(f"{k} = {slots[k]}" for k in keys)
        self.con.upload(new.encode("latin-1"), self.cfg.pploader_ini, verify=True)
        return new

    def debug_loaded(self) -> bool:
        d = self.cfg.debug_plugin
        return bool(d) and any(v.lower() == self.ini_value(d).lower() for v in self.plugins().values())

    # ---- sessions ----
    def session(self) -> Optional[dict]:
        if not os.path.exists(self.session_path):
            return None
        with open(self.session_path, encoding="utf-8") as fh:
            return json.load(fh)

    def require_session(self, what: str):
        if not self.session():
            raise Refused(f"{what} changes the console's normal setup; start a session first "
                          f"(xbdsm session start) so it can be undone with session end")

    def start_session(self, note: str, force: bool = False) -> dict:
        if self.session():
            raise Refused("a session is already open")
        if not self.manifest():
            raise Refused("save a known-good state first (xbdsm known-good save) while the "
                          "console is in a setup that plays fine")
        diffs = self.compare()
        if diffs and not force:
            raise Refused("the console doesn't match known-good, so a session end couldn't promise "
                          "the same setup back:\n  " + "\n  ".join(diffs) +
                          "\nrun xbdsm restore first, or pass --force")
        if self.back_up_saves:
            from . import saves
            saves.backup(self.con, "session start: " + note)   # before anything can change
        s = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "note": note, "debug_added": False}
        try:                                       # the session's record (see records.py)
            from . import records
            s["record"] = records.begin(self.cfg.state_dir, note)
        except OSError:
            pass
        with open(self.session_path, "w", encoding="utf-8") as fh:
            json.dump(s, fh)
        d = self.cfg.debug_plugin
        if d and self.con.size(d) is not None and not self.debug_loaded():
            self.edit_plugins(add=d)                        # loads on the next reboot
            s["debug_added"] = True
            with open(self.session_path, "w", encoding="utf-8") as fh:
                json.dump(s, fh)
        return s

    def _archive_name(self) -> str:
        base = self.dir + time.strftime(".%Y%m%d-%H%M%S")
        name, i = base, 1
        while os.path.exists(name):
            i += 1
            name = f"{base}-{i}"
        return name

    def keep_session(self, note: str) -> dict:
        """make the console's current setup the new known-good and close the session.
        The previous known-good is kept (known-good list / use)."""
        if not self.session():
            raise Refused("no session open")
        if self.cfg.debug_plugin and self.debug_loaded():
            self.edit_plugins(remove=self.cfg.debug_plugin)   # the normal setup never has it
        rec = (self.session() or {}).get("record")
        os.remove(self.session_path)
        self._finish_record(rec, "kept as the new known-good")
        try:
            return self.save_known_good(note)
        except Exception:
            with open(self.session_path, "w", encoding="utf-8") as fh:
                json.dump({"started": time.strftime("%Y-%m-%d %H:%M:%S"), "note": "reopened: keep failed"}, fh)
            raise

    def saved_states(self) -> List[tuple]:
        """(name, manifest) of every known-good ever saved, current first"""
        base = os.path.dirname(self.dir)
        out = []
        for n in sorted(os.listdir(base), reverse=True):
            if n == "known-good" or n.startswith("known-good."):
                mp = os.path.join(base, n, "manifest.json")
                if os.path.exists(mp):
                    with open(mp, encoding="utf-8") as fh:
                        out.append((n, json.load(fh)))
        out.sort(key=lambda t: t[0] != "known-good")
        return out

    def use_saved(self, name: str):
        """make an earlier saved state the known-good again (then restore to apply it)"""
        if self.session():
            raise Refused("end the session first")
        base = os.path.dirname(self.dir)
        src = os.path.join(base, name)
        if name == "known-good" or not name.startswith("known-good.") or not os.path.isdir(src):
            raise Refused(f"{name}: not an earlier saved state (see known-good list)")
        old = self._archive_name()
        os.replace(self.dir, old)
        os.replace(src, self.dir)
        return old

    def end_session(self, log=print) -> List[str]:
        diffs = self.restore(log)
        if not diffs and os.path.exists(self.session_path):
            rec = (self.session() or {}).get("record")
            os.remove(self.session_path)
            self._finish_record(rec, "known-good restored")
        return diffs

    @staticmethod
    def _finish_record(rec, how):
        try:
            from . import records
            records.finish(rec, how)
        except OSError:
            pass
