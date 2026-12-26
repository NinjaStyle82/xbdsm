"""A test or smoke run (the folder `test` / `smoke` saves in ~/.xbdsm/runs: report.json,
screenshots, logs) as a page: the verdict, what failed, a table comparing the games, and one
card per game with its frame rate, checks, screenshots and logs.

    python -m xbdsm report ~/.xbdsm/runs/20261225-030206-smoke    # -> report.html in that folder
"""
import json
import os
import re
from collections import OrderedDict
from typing import Dict, List, Optional

from .pages import card, esc, mask_profiles, page, tiles


def safe_name(game: str) -> str:
    """the file name prefix the runner uses for a game ('Halo: Reach' -> 'Halo_Reach')"""
    return re.sub(r"[^A-Za-z0-9]+", "_", game).strip("_")


def _steps_html(steps: List[Dict]) -> str:
    out = []
    for s in steps:
        mark = '<span class="mark ok" aria-label="passed">✓</span>' if s.get("ok") else \
               '<span class="mark bad" aria-label="failed">✕</span>'
        det = f' <span class="detail">{esc(s["detail"])}</span>' if s.get("detail") else ""
        out.append(f'<li>{mark}<span><span class="name">{esc(s.get("name", ""))}</span>{det}</span></li>')
    return f'<ul class="steps">{"".join(out)}</ul>'


def _num(v, unit="", digits=1):
    if v is None:
        return "–"
    return f"{v:.{digits}f}{unit}" if isinstance(v, float) else f"{v}{unit}"


def fps_parts(f: Dict):
    """(fence, frame_times, error) from either format: newer runs nest 'fence' and
    'frame_times'; older ones are the frame-time numbers themselves"""
    if not f:
        return {}, {}, ""
    if "fence" in f or "frame_times" in f:
        return f.get("fence") or {}, f.get("frame_times") or {}, f.get("error", "")
    return {}, ({k: v for k, v in f.items() if k != "error"}), f.get("error", "")


def analyse(rep: Dict) -> Dict:
    general, games = [], OrderedDict()
    for s in rep.get("steps", []):
        g = s.get("game") or ""
        if g:
            games.setdefault(g, []).append(s)
        else:
            general.append(s)
    return {"general": general, "games": games,
            "failed": [s for s in rep.get("steps", []) if not s.get("ok")],
            "passed": sum(1 for s in rep.get("steps", []) if s.get("ok"))}


def _files(folder: str, rel: str, game: str):
    """(screenshots, logs) of a game that exist in the run folder, as links relative to the page"""
    p = safe_name(game)
    shots = [f for f in (f"{p}_start.png", f"{p}_later.png") if os.path.exists(os.path.join(folder, f))]
    logs = [f for f in (f"{p}.log", f"{p}_events.log") if os.path.exists(os.path.join(folder, f))]
    j = lambda f: (rel + "/" + f) if rel and rel != "." else f
    return [(j(f), f) for f in shots], [(j(f), f) for f in logs]


def render(rep: Dict, folder: str, rel: str = ".", mask: bool = False, name: str = "") -> str:
    a = analyse(rep)
    fps = rep.get("fps", {})
    ok = rep.get("result") == "PASS"
    smoke = rep.get("build") == "smoke"
    build = rep.get("build", "")
    title = ("Smoke test" if smoke else f"Test: {os.path.basename(build.replace(chr(92), '/')) or build}")
    verdict = (f'<p style="margin:0 0 18px"><span class="verdict"><span class="dot {"ok-dot" if ok else "bad-dot"}">'
               f'</span>{"PASS" if ok else "FAIL"}</span></p>')
    t = [(len(a["games"]), "game" if len(a["games"]) == 1 else "games")] if a["games"] else []
    body = verdict + tiles(t + [(len(rep.get("steps", [])), "checks"),
                                (a["passed"], "var(--good)|passed"), (len(a["failed"]), "var(--critical)|failed" if a["failed"] else "failed")])
    if a["failed"]:
        body += card("What failed", _steps_html([dict(s, name=(f'{s["game"]}: ' if s.get("game") else "") + s["name"])
                                                  for s in a["failed"]]), id_="failed")
    if a["games"]:
        rows = []
        for g, steps in a["games"].items():
            fence, ft, err = fps_parts(fps.get(g, {}))
            gok = all(s.get("ok") for s in steps)
            rows.append(f'<tr><td><a href="#{esc(safe_name(g))}">{esc(g)}</a></td>'
                        f'<td><span class="verdict" style="padding:1px 9px;font-size:11px"><span class="dot {"ok-dot" if gok else "bad-dot"}"></span>'
                        f'{"pass" if gok else "fail"}</span></td>'
                        f'<td class="num">{_num(fence.get("fps") or ft.get("fps"))}</td>'
                        f'<td class="num">{_num(fence.get("worst_half_second"))}</td>'
                        f'<td class="num">{_num(ft.get("frame_ms_median"), " ms", 2)}</td>'
                        f'<td class="num">{_num(ft.get("frame_ms_p99"), " ms", 2)}</td>'
                        f'<td class="num">{_num(ft.get("over_34ms"))}</td></tr>')
        body += card("Games", '<div class="scroll"><table><thead><tr><th>game</th><th>result</th>'
                     '<th class="num">fps</th><th class="num">worst ½ s</th><th class="num">frame median</th>'
                     '<th class="num">frame p99</th><th class="num">frames &gt; 34 ms</th></tr></thead>'
                     f'<tbody>{"".join(rows)}</tbody></table></div>',
                     "Frame rate from the GPU while each game ran: average, the worst half second, and "
                     "frame times (a 30 fps game's frames take 33 ms; over 34 ms is a dropped frame).", "games")
    if a["general"]:
        body += card("Setup" if a["games"] else "Steps", _steps_html(a["general"]),
                     "Checks before and after the games." if a["games"] else "Each step of the run, in order.", "setup")
    for g, steps in a["games"].items():
        fence, ft, err = fps_parts(fps.get(g, {}))
        shots, logs = _files(folder, rel, g)
        kv = []
        for label, v in (("fps (GPU fence)", _num(fence.get("fps"))), ("worst half second", _num(fence.get("worst_half_second"))),
                         ("median half second", _num(fence.get("median_half_second"))),
                         ("frames timed", _num(ft.get("frames"))), ("frame median", _num(ft.get("frame_ms_median"), " ms", 2)),
                         ("frame p90", _num(ft.get("frame_ms_p90"), " ms", 2)), ("frame p99", _num(ft.get("frame_ms_p99"), " ms", 2)),
                         ("slowest frame", _num(ft.get("frame_ms_max"), " ms", 2)), ("frames over 34 ms", _num(ft.get("over_34ms")))):
            if v != "–":
                kv.append(f"<dt>{esc(label)}</dt><dd>{esc(v)}</dd>")
        inner = '<div class="cols">' + f'<div>{_steps_html(steps)}</div>'
        if err:
            kv.append(f"<dt>frame rate</dt><dd>not measured: {esc(err)}</dd>")
        if kv:
            inner += f'<div><dl class="kv">{"".join(kv)}</dl></div>'
        inner += "</div>"
        if shots:
            inner += '<div class="gallery">' + "".join(
                f'<figure><img src="{esc(src)}" alt="{esc(g)}: {esc(fn)}" loading="lazy"><figcaption>{esc(fn)}</figcaption></figure>'
                for src, fn in shots) + "</div>"
        if logs:
            inner += '<p class="note">Logs: ' + " · ".join(f'<a href="{esc(src)}">{esc(fn)}</a>' for src, fn in logs) + "</p>"
        body += card(g, inner, id_=safe_name(g))
    nav = [("failed", "What failed")] if a["failed"] else []
    nav += [("games", "Games")] if a["games"] else []
    nav += [("setup", "Setup" if a["games"] else "Steps")] if a["general"] else []
    sub = (f"{len(a['games'])} game{'' if len(a['games']) == 1 else 's'}" if smoke else os.path.basename(build.replace("\\", "/"))) + (f" · {name}" if name else "")
    out = page(title, "xbdsm · run report", sub, body, nav=nav,
               footer="Made by xbdsm from report.json; screenshots and logs are the files beside it.")
    return mask_profiles(out) if mask else out


def write_report(folder: str, out: Optional[str] = None, mask: bool = False) -> str:
    with open(os.path.join(folder, "report.json"), encoding="utf-8") as fh:
        rep = json.load(fh)
    out = out or os.path.join(folder, "report.html")
    rel = os.path.relpath(folder, os.path.dirname(os.path.abspath(out))).replace(os.sep, "/")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(render(rep, folder, rel, mask, os.path.basename(os.path.normpath(folder))))
    return out
