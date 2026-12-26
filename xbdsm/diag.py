"""When a game freezes or crashes: save what the debug monitor can see, for later."""
import json
import os
import time
from typing import Dict, List, Optional

from .xbdm import Xbdm, XbdmError


def where(addr: int, modules: List[Dict[str, str]], symbols=None) -> str:
    """module+offset for a code address; with the game's symbols (xbdsm.symbols.Symbols) and a
    name for it, "Name+0x10 (default.xex+0x252EA0)" """
    at = f"0x{addr:08X}"
    for m in modules:
        try:
            base, size = int(m["base"], 0), int(m["size"], 0)
        except (KeyError, ValueError):
            continue
        if base <= addr < base + size:
            at = f"{m.get('name', '?')}+0x{addr - base:X}"
            break
    name = symbols.name_at(addr) if symbols is not None else None
    return f"{name} ({at})" if name else at


def is_call(word: int) -> bool:
    """bl / bcl, or bctrl / bclrl"""
    op = word >> 26
    if not word & 1:
        return False
    return op in (16, 18) or (op == 19 and (word >> 1) & 0x3FF in (16, 528))


def walk_stack(read32, sp: int, in_code, depth: int = 16) -> List[int]:
    """return addresses up a stopped or waiting thread's stack (back chain at 0(r1), each
    caller's saved lr at -8 from the next frame up). Stops at a frame that doesn't move up by
    1..64 KB, isn't aligned, or whose return address isn't in code right after a call."""
    out: List[int] = []
    while sp and len(out) < depth:
        try:
            nxt = read32(sp)
            if nxt & 7 or not 0 < nxt - sp <= 0x10000:
                break
            ret = read32(nxt - 8)
            if ret & 3 or not in_code(ret) or not is_call(read32(ret - 4)):
                break
        except (XbdmError, OSError, ValueError):
            break
        out.append(ret)
        sp = nxt
    return out


def game_symbols(x: Xbdm, cache_dir: Optional[str] = None):
    """names for addresses: the running game's symbol file and names inside the kernel and xam
    (a SymbolSet), or None (never fails: a report beats a name)"""
    try:
        from .symbols import all_symbols
        return all_symbols(x, cache_dir)
    except Exception:                                  # noqa: BLE001 - reports must not break
        return None


def code_ranges(x: Xbdm, modules: List[Dict[str, str]]) -> List:
    """executable sections of every loaded module"""
    from .trace import SCN_EXEC, sections
    out = []
    for m in modules:
        try:
            out += [(va, va + size) for _n, va, size, fl in sections(x, int(m["base"], 0))
                    if fl & SCN_EXEC]
        except (KeyError, ValueError, XbdmError, OSError):
            continue
    return out


def snapshot(x: Xbdm, folder: str, why: str, log_text: Optional[str] = None) -> str:
    """screenshot, every thread's position (Iar/Lr, named from the game's symbol file when there
    is one, else module+offset) with its call stack, and the plugin log, in folder/diag-<time>/;
    returns that folder (report.json, and report.txt to read)"""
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
        syms = game_symbols(x)
        if syms is not None and syms.game is not None:
            report["symbols"] = f"{syms.title_id} ({len(syms)} names)"
        ranges = code_ranges(x, mods)
        in_code = lambda a: any(lo <= a < hi for lo, hi in ranges)
        read32 = lambda a: int.from_bytes(x.read_memory(a, 4), "big")
        for tid in x.threads():
            ctx = x.thread_context(tid)
            info = x.thread_info(tid)
            t = {"thread": f"0x{tid:08X}", "info": info}
            for reg in ("Iar", "Lr"):
                if reg in ctx:
                    t[reg.lower()] = where(ctx[reg], mods, syms)
            if ctx.get("Gpr1"):
                frames = walk_stack(read32, ctx["Gpr1"], in_code)
                if frames and frames[0] == ctx.get("Lr"):
                    frames = frames[1:]
                t["stack"] = [where(r - 4, mods, syms) for r in frames]
            report["threads"].append(t)
    except (XbdmError, OSError) as e:
        report["threads_error"] = str(e)
    if log_text:
        with open(os.path.join(out, "plugin.log"), "w", encoding="utf-8") as fh:
            fh.write(log_text[-200_000:])
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
    with open(os.path.join(out, "report.txt"), "w", encoding="utf-8") as fh:
        fh.write(format_report(report))
    try:                                           # the readable page; never fails the report
        from .report_hang import write_report
        write_report(out)
    except Exception:                              # noqa: BLE001
        pass
    return out


def format_report(report: Dict) -> str:
    """the report as text: each thread with where it is, its caller and its call stack"""
    lines = [f"{report.get('why', '')}  ({report.get('time', '')})"]
    if report.get("symbols"):
        lines.append(f"symbols: {report['symbols']}")
    for t in report.get("threads", []):
        info = t.get("info", {})
        lines.append(f"\nthread {t['thread']}" + (f"  start {info['start']}" if info.get("start") else ""))
        if t.get("iar"):
            lines.append(f"  at      {t['iar']}")
        if t.get("lr"):
            lines.append(f"  lr      {t['lr']}")
        for i, f in enumerate(t.get("stack", []), 1):
            lines.append(f"  #{i:<2}     {f}")
    for k in ("screenshot_error", "threads_error"):
        if report.get(k):
            lines.append(f"\n{k}: {report[k]}")
    return "\n".join(lines) + "\n"
