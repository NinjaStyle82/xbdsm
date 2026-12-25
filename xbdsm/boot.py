"""Knowing a reboot happened, with or without any particular plugin.

The console's FTP server (Aurora) stops answering when it reboots and answers again once the
dashboard is back: seeing it go down and come back is the reboot. If a plugin keeps a log with a
boot line (AnyLink does), that is checked as well, so "came back but the plugin didn't load"
shows up too.
"""
import ftplib
import time
from typing import Optional, Tuple

from .console import Console, ConsoleUnavailable

ANYLINK_LOG = "AnyLink360.log"


def plugin_log_state(con: Console) -> Optional[tuple]:
    """AnyLink's boot state (see testrun.boot_state), or None if there's no AnyLink log"""
    from .testrun import boot_state
    d = getattr(con.cfg, "anylink_dir", "")
    if not d:
        return None
    try:
        return boot_state(con.read(d + "/" + ANYLINK_LOG).decode("utf-8", "replace"))
    except (ftplib.Error, ConsoleUnavailable, OSError):
        return None
    finally:
        con.close()


def _up(con: Console) -> bool:
    try:
        con.ping()
        return True
    except (ftplib.Error, ConsoleUnavailable, OSError, EOFError):
        return False
    finally:
        con.close()


def wait_reboot(con: Console, before: Optional[tuple], t0: float, timeout: float = 300,
                plugin_wait: float = 60, poll: float = 1.5) -> Tuple[float, str]:
    """after con.reboot(): wait until the console went down and came back. `before` is
    plugin_log_state() taken before the reboot (None: no plugin log to check).
    Returns (seconds, the plugin's new boot line or "")."""
    from .testrun import new_boot
    went_down = False
    back_at = None
    while time.time() - t0 < timeout:
        up = _up(con)
        if not up:
            went_down = True
            back_at = None
        elif went_down or time.time() - t0 > 45:
            # back (or never seen down: polled past it; then the plugin log must prove it)
            back_at = back_at or time.time()
            if before is None:
                if went_down:
                    return time.time() - t0, ""
            else:
                now = plugin_log_state(con)
                if now and new_boot(before, now):
                    return time.time() - t0, now[0]
                if went_down and time.time() - back_at > plugin_wait:
                    raise ConsoleUnavailable(
                        f"the console rebooted ({back_at - t0:.0f}s) but AnyLink logged no new "
                        f"boot within {plugin_wait:.0f}s: it may not have loaded")
        time.sleep(poll)
    raise ConsoleUnavailable(f"no reboot seen within {timeout:.0f}s: the console may be hung at "
                             "boot (use the recovery USB stick)")
