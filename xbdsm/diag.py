"""When a game freezes or crashes: save what the debug monitor can see, for later."""
import json
import os
import time
from typing import Dict, List, Optional

from .xbdm import Xbdm, XbdmError


def where(addr: int, modules: List[Dict[str, str]]) -> str:
    """module+offset for a code address"""
    for m in modules:
        try:
            base, size = int(m["base"], 0), int(m["size"], 0)
        except (KeyError, ValueError):
            continue
        if base <= addr < base + size:
            return f"{m.get('name', '?')}+0x{addr - base:X}"
    return f"0x{addr:08X}"


def snapshot(x: Xbdm, folder: str, why: str, log_text: Optional[str] = None) -> str:
    """screenshot, every thread's position (Iar/Lr as module+offset) and the plugin log, in
    folder/diag-<time>/; returns that folder"""
    out = os.path.join(folder, "diag-" + time.strftime("%H%M%S"))
    os.makedirs(out, exist_ok=True)
    report = {"why": why, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "threads": []}
    try:
        from .screenshot import from_xbdm
        with open(os.path.join(out, "screen.png"), "wb") as fh:
            fh.write(from_xbdm(x.screenshot_raw()))
    except (XbdmError, OSError, ValueError) as e:
        report["screenshot_error"] = str(e)
    try:
        mods = x.modules()
        report["modules"] = mods
        for tid in x.threads():
            ctx = x.thread_context(tid)
            info = x.thread_info(tid)
            t = {"thread": f"0x{tid:08X}", "info": info}
            for reg in ("Iar", "Lr"):
                if reg in ctx:
                    t[reg.lower()] = where(ctx[reg], mods)
            report["threads"].append(t)
    except (XbdmError, OSError) as e:
        report["threads_error"] = str(e)
    if log_text:
        with open(os.path.join(out, "plugin.log"), "w", encoding="utf-8") as fh:
            fh.write(log_text[-200_000:])
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    return out
