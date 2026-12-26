"""A hang report (the folder `remote report`, `smoke` or `test` saves: report.json, screen.png)
as a page: what was on screen, which threads were doing something and which were waiting,
threads with the same stack grouped together, and the loaded modules.

    python -m xbdsm report ~/.xbdsm/runs/.../diag-175335     # -> report.html in that folder
"""
import json
import os
import re
from collections import OrderedDict
from typing import Dict, List, Optional

from .pages import card, esc, mask_profiles, page, tiles

WAIT = re.compile(r"KeWait|KeDelay|NtWait|WaitFor|KiSwap|Sleep", re.I)


def frame_module(frame: str) -> str:
    """'KeWait+0x1DC (xboxkrnl.exe+0x332FC)' and 'xam.xex+0xC94D0' -> the module; else ''"""
    m = re.search(r"\(([^()+]+)\+0x", frame) or re.match(r"([^ +()]+\.(?:xex|exe|dll))\+0x", frame)
    return m.group(1) if m else ""


def frame_html(frame: str) -> str:
    mod = frame_module(frame)
    name = frame.split(" (")[0]
    named = not (name.startswith(("0x", "FUN_")) or name == f"{mod}" or name.startswith(mod + "+"))
    cls = "fn named" if named and mod else "fn anon"
    if not mod and not name.startswith("0x"):
        cls = "fn named"
    tag = f' <span class="mod">{esc(mod)}</span>' if mod and not name.startswith(mod) else ""
    return f'<span class="{cls}">{esc(name)}</span>{tag}'


def owner(g: Dict) -> str:
    """' from <first frame outside the kernel>': who is waiting, for a row's summary"""
    for f in g["stack"]:
        if frame_module(f).lower() not in ("xboxkrnl.exe", ""):
            return f' <span class="sep">from</span> {frame_html(f)}'
    return ""


def readable(t: Dict) -> bool:
    """a thread whose position could be read (an address inside some module or a name)"""
    return any(frame_module(f) or not f.startswith("0x") for f in [t.get("iar", ""), t.get("lr", "")])


def state_of(t: Dict, switch_points=frozenset()) -> str:
    """waiting: a wait function near the top of the stack, or stopped where many threads stop
    inside the kernel (its thread switch, for reports without kernel names)"""
    if not readable(t):
        return "unreadable"
    frames = [t.get("iar", ""), t.get("lr", "")] + list(t.get("stack", []))[:2]
    if any(WAIT.search(f) for f in frames) or t.get("iar") in switch_points:
        return "waiting"
    return "running"


def switch_points(threads: List[Dict]) -> frozenset:
    """kernel addresses where 3 or more threads are stopped: the thread switch"""
    from collections import Counter
    c = Counter(t.get("iar") for t in threads if frame_module(t.get("iar", "")).lower() == "xboxkrnl.exe")
    return frozenset(a for a, n in c.items() if n >= 3)


def analyse(rep: Dict) -> Dict:
    threads = rep.get("threads", [])
    sw = switch_points(threads)
    groups: "OrderedDict[tuple, Dict]" = OrderedDict()
    for t in threads:
        key = (t.get("iar"), t.get("lr"), tuple(t.get("stack", [])))
        g = groups.setdefault(key, {"threads": [], "iar": t.get("iar", ""), "lr": t.get("lr", ""),
                                    "stack": list(t.get("stack", [])), "state": state_of(t, sw),
                                    "start": t.get("info", {}).get("start", "")})
        g["threads"].append(t.get("thread", "?"))
    order = {"running": 0, "waiting": 1, "unreadable": 2}
    glist = sorted(groups.values(), key=lambda g: (order[g["state"]], -len(g["threads"])))
    mods = [m.get("name", "") for m in rep.get("modules", [])]
    game = [m for m in mods if m.lower() == "default.xex"]
    in_game = sum(1 for t in threads if any(frame_module(f).lower() == "default.xex"
                                            for f in [t.get("iar", ""), t.get("lr", "")] + t.get("stack", [])))
    return {"groups": glist, "threads": len(threads), "in_game": in_game, "game": bool(game),
            "counts": {s: sum(len(g["threads"]) for g in glist if g["state"] == s)
                       for s in ("running", "waiting", "unreadable")}}


def render(rep: Dict, folder: str, mask: bool = False, raw_text: str = "", img: str = "screen.png") -> str:
    a = analyse(rep)
    c = a["counts"]
    body = tiles([(a["threads"], "threads"), (c["running"], "var(--good)|not waiting"),
                  (c["waiting"], "var(--text-faint)|waiting"), (c["unreadable"], "unreadable"),
                  (a["in_game"], "in the game's code"), (len(rep.get("modules", [])), "modules")])
    top = []
    if os.path.exists(os.path.join(folder, "screen.png")):
        top.append(card("Screen", '<div class="gallery" style="grid-template-columns:minmax(0,720px)">'
                        f'<figure><img src="{esc(img.replace(os.sep, "/"))}" alt="The console screen when the report was taken">'
                        '<figcaption>When the report was taken</figcaption></figure></div>', id_="screen"))
    elif rep.get("screenshot_error"):
        top.append(card("Screen", f'<p class="lede">No screenshot: {esc(rep["screenshot_error"])}</p>', id_="screen"))
    body += "".join(top)
    rows = []
    for g in a["groups"]:
        frames = [g["iar"], g["lr"]] + g["stack"]
        labels = ["at", "lr"] + [f"#{i}" for i in range(1, len(g["stack"]) + 1)]
        stack = "".join(f'<li><span class="i">{esc(l)}</span>{frame_html(f)}</li>'
                        for l, f in zip(labels, frames) if f)
        dot = {"running": "ok-dot", "waiting": "", "unreadable": "warn-dot"}[g["state"]]
        label = {"running": "not waiting", "waiting": "waiting", "unreadable": "couldn't read"}[g["state"]]
        ids = " ".join(f'<span class="pill">{esc(t)}</span>' for t in g["threads"][:12])
        more = f' <span class="pill">+{len(g["threads"]) - 12}</span>' if len(g["threads"]) > 12 else ""
        open_ = " open" if g["state"] == "running" else ""
        rows.append(f'<details class="tgroup"{open_}><summary><span class="verdict">'
                    f'<span class="dot {dot}" style="{"" if dot else "background:var(--text-faint)"}"></span>'
                    f'{len(g["threads"])} {"thread" if len(g["threads"]) == 1 else "threads"} · {label}</span>'
                    f' <span class="fnline">{frame_html(g["lr"] or g["iar"])}{owner(g)}</span></summary>'
                    f'<div class="tbody"><div class="ids">{ids}{more}</div><ul class="stack">{stack}</ul>'
                    f'</div></details>')
    body += card("Threads", "".join(rows) or '<p class="lede">No threads were read.</p>',
                 "Threads with the same position and stack are one row. Threads that are not waiting "
                 "come first: in a hang, those are where to look. 'at' is the instruction the thread "
                 "is on, 'lr' where its current function returns to, then the stack.", "threads")
    mrows = "".join(f'<tr><td class="fn">{esc(m.get("name", ""))}</td><td class="num mono">{esc(m.get("base", ""))}</td>'
                    f'<td class="num mono">{esc(m.get("size", ""))}</td><td class="num mono">{esc(m.get("timestamp", ""))}</td></tr>'
                    for m in rep.get("modules", []))
    body += card("Modules", f'<div class="scroll"><table><thead><tr><th>module</th><th class="num">base</th>'
                 f'<th class="num">size</th><th class="num">timestamp</th></tr></thead><tbody>{mrows}</tbody></table></div>',
                 "What was loaded, and where.", "modules")
    if raw_text:
        body += card("As text", f'<pre class="log">{esc(raw_text)}</pre>', "report.txt, as saved.", "text")
    sub = " · ".join(x for x in [rep.get("time", ""), rep.get("symbols") and f"symbols {rep['symbols']}"] if x)
    html_ = page(f"Hang report: {rep.get('why', '')}".strip(": "), "xbdsm · hang report", sub, body,
                 nav=[("screen", "Screen"), ("threads", "Threads"), ("modules", "Modules"), ("text", "As text")],
                 footer="Made by xbdsm from report.json. Waiting means a wait function is at the top of the stack.",
                 extra_css=HANG_CSS)
    return mask_profiles(html_) if mask else html_


HANG_CSS = """
.tgroup{border:1px solid var(--line);border-radius:10px;margin:0 0 8px;background:var(--surface-1)}
.tgroup summary{cursor:pointer;list-style:none;padding:9px 12px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.tgroup summary::-webkit-details-marker{display:none}
.tgroup[open] summary{border-bottom:1px solid var(--line)}
.tbody{padding:10px 14px 12px}.ids{display:flex;gap:4px;flex-wrap:wrap;margin-bottom:6px}
.fnline{min-width:0;word-break:break-all}
"""


def write_report(folder: str, out: Optional[str] = None, mask: bool = False) -> str:
    with open(os.path.join(folder, "report.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    raw = ""
    txt = os.path.join(folder, "report.txt")
    if os.path.exists(txt):
        with open(txt, encoding="utf-8") as fh:
            raw = fh.read()
    out = out or os.path.join(folder, "report.html")
    with open(out, "w", encoding="utf-8") as fh:
        img = os.path.relpath(os.path.join(folder, "screen.png"), os.path.dirname(os.path.abspath(out)))
        fh.write(render(rep, folder, mask, raw, img))
    return out
