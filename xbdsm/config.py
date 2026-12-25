"""Console settings: xbdsm.json next to the package (not committed), with defaults.

{
  "host": "192.168.1.50",
  "user": "<aurora ftp user>",
  "password": "<aurora ftp password>",
  "plugin_dir": "/Hdd1/PeerPressure",
  "backup_dir": "/Hdd1/PeerPressure/xbdsm-backups",
  "anylink_dir": "/Hdd1/Apps/AnyLink 360",
  "games_dir": "/Hdd1/Games",
  "aurora_db": "/Hdd1/PeerPressure/Dashboard/Data/Databases/content.db",
  "local_state": "~/.xbdsm"
}
"""
import json
import os
from dataclasses import dataclass, fields

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.environ.get("XBDSM_CONFIG", os.path.join(ROOT, "xbdsm.json"))


@dataclass
class Config:
    host: str = ""
    user: str = ""
    password: str = ""
    plugin_dir: str = "/Hdd1/PeerPressure"
    backup_dir: str = "/Hdd1/PeerPressure/xbdsm-backups"
    anylink_dir: str = "/Hdd1/Apps/AnyLink 360"
    games_dir: str = "/Hdd1/Games"
    content_dir: str = "/Hdd1/Content/0000000000000000"
    aurora_db: str = "/Hdd1/PeerPressure/Dashboard/Data/Databases/content.db"
    pploader_ini: str = "/Hdd1/pploader.ini"
    # loaded only during sessions; never part of the normal (known-good) setup. "" = none
    debug_plugin: str = "/Hdd1/PeerPressure/xbdm.xex"
    # PC folder of the recovery USB stick (e.g. "F:\\"); kept in step with the known-good
    recovery_usb: str = ""
    local_state: str = "~/.xbdsm"

    @property
    def state_dir(self) -> str:
        p = os.path.expanduser(self.local_state)
        os.makedirs(p, exist_ok=True)
        return p


def load() -> Config:
    cfg = Config()
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        known = {f.name for f in fields(Config)}
        for k, v in data.items():
            if k not in known:
                raise SystemExit(f"{CONFIG_FILE}: unknown setting {k!r}")
            setattr(cfg, k, v)
    for f in fields(Config):  # env overrides: XBDSM_HOST etc.
        env = os.environ.get("XBDSM_" + f.name.upper())
        if env:
            setattr(cfg, f.name, env)
    if not cfg.host:
        raise SystemExit(f"no console set: create {CONFIG_FILE} with host, user and password")
    return cfg
