"""Put plugin builds on the console, keep every build that was ever there, roll back."""
import json
import os
import shutil
import time
from typing import List, Optional

from .console import Console, crc32_file, split
from .safety import Safety, console_path, parse_pploader
from .xex import Xex


def check_plugin_file(path: str) -> List[str]:
    """problems that would stop the console loading this plugin ([] = fine)"""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:4] != b"XEX2":
        return ["not an XEX2 file"]
    try:
        x = Xex(data, path)
    except ValueError as e:
        return [f"can't check hashes ({e}); deploy with --unchecked if you trust it"]
    chain, digest = x.check_hashes()
    out = []
    if not chain:
        out.append("page hash chain is wrong: the loader will refuse it")
    if not digest:
        out.append("header digest is wrong: the loader will refuse it")
    return out


class Deployer:
    def __init__(self, con: Console, safety: Optional[Safety] = None):
        self.con = con
        self.cfg = con.cfg
        self.safety = safety or Safety(con)
        self.dir = os.path.join(self.cfg.state_dir, "builds")
        os.makedirs(self.dir, exist_ok=True)
        self.hist_path = os.path.join(self.dir, "history.json")

    def history(self) -> list:
        if not os.path.exists(self.hist_path):
            return []
        with open(self.hist_path, encoding="utf-8") as fh:
            return json.load(fh)

    def _record(self, entry: dict):
        h = self.history()
        h.append(entry)
        with open(self.hist_path, "w", encoding="utf-8") as fh:
            json.dump(h, fh, indent=2)

    def _store(self, path: str, crc: int) -> str:
        name = f"{crc:08X}_{os.path.basename(path)}"
        dst = os.path.join(self.dir, name)
        if not os.path.exists(dst):
            shutil.copyfile(path, dst)
        return name

    def default_target(self) -> str:
        """the plugin pploader.ini loads whose file name starts with AnyLink"""
        ini = parse_pploader(self.con.read(self.cfg.pploader_ini).decode("latin-1"))
        for v in ini.values():
            cp = console_path(self.cfg, v) if v else None
            if cp and split(cp)[1].lower().startswith("anylink"):
                return cp
        raise SystemExit("pploader.ini loads no AnyLink plugin from the hard drive; pass --target")

    def deploy(self, local: str, target: Optional[str] = None, note: str = "",
               unchecked: bool = False, log=print) -> dict:
        self.safety.require_session("deploying a plugin")
        problems = check_plugin_file(local)
        if problems and not (unchecked and all("can't check" in p for p in problems)):
            raise SystemExit(f"{local}: " + "; ".join(problems))
        target = target or self.default_target()
        crc = crc32_file(local)
        # keep what's there now, so it can come back
        if self.con.size(target) is not None:
            cur_crc = self.con.crc(target)
            if cur_crc == crc:
                log(f"{target} already is this build ({crc:08X})")
                return {"target": target, "crc": f"{crc:08X}", "changed": False}
            tmp = os.path.join(self.dir, "_previous.xex")
            self.con.download(target, tmp)
            if crc32_file(tmp) != cur_crc:
                raise RuntimeError("downloaded copy of the current build doesn't match; not deploying")
            prev = self._store(tmp, cur_crc)
            os.remove(tmp)
            log(f"saved the current build as {prev}")
        stored = self._store(local, crc)
        log(f"uploading {os.path.basename(local)} -> {target}")
        self.con.upload(local, target, verify=True)
        entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "target": target, "file": stored,
                 "crc": f"{crc:08X}", "source": os.path.abspath(local), "note": note}
        self._record(entry)
        log(f"on the console and verified ({crc:08X}). Reboot the console to load it.")
        return {**entry, "changed": True}

    def builds(self) -> List[str]:
        return sorted(n for n in os.listdir(self.dir) if n.lower().endswith(".xex"))

    def rollback(self, target: Optional[str] = None, log=print) -> dict:
        """put back the build that was deployed before the current one"""
        target = target or self.default_target()
        cur = f"{self.con.crc(target):08X}"
        h = [e for e in self.history() if e["target"].lower() == target.lower()]
        # walk back from the newest entry that matches what's on the console now
        idx = max((i for i, e in enumerate(h) if e["crc"] == cur), default=None)
        candidates = [e["file"] for e in reversed(h[:idx] if idx is not None else h) if e["crc"] != cur]
        if not candidates:
            # the first deploy replaced a build that's only stored, not in history
            candidates = [n for n in self.builds() if not n.startswith(cur)]
            if len(candidates) != 1:
                raise SystemExit("no earlier build recorded; deploy a file from the builds folder "
                                 f"by hand: {self.dir}")
        return self.deploy(os.path.join(self.dir, candidates[0]), target, note="rollback", log=log)
