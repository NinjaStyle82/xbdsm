"""the page for a session record (records.py): what was run, in order, with its output, the
builds deployed, the files and pages each command made, and the screenshots among them"""
import os
from typing import Dict, List, Optional

from .pages import card, esc, mask_profiles, page, tiles
from .records import load

PAGES = ("report.html", "index.html")


def _dur(sec: float) -> str:
    sec = int(round(sec))
    if sec < 60:
        return f"{sec} s"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} min {s:02d} s"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min"


def _span(rec: Dict) -> Optional[float]:
    """from the session's start to whichever is later: its end or the end of its last command
    (session end --reboot finishes after the session itself ends)"""
    import time

    def ts(v):
        return time.mktime(time.strptime(v, "%Y-%m-%d %H:%M:%S"))
    try:
        a = ts(rec["started"])
        ends = [ts(rec["ended"])] if rec.get("ended") else []
        ends += [ts(c["started"]) + c.get("seconds", 0) for c in rec.get("commands", [])[-1:]]
        return max(0.0, max(ends) - a) if ends else None
    except (KeyError, ValueError):
        return None


def _page_of(folder: str, ent: Dict) -> Optional[str]:
    """the readable page for a file or folder a command made, if it has one"""
    link = ent.get("link")
    if not link:
        return None
    full = link if os.path.isabs(link) else os.path.join(folder, link)
    if ent["kind"] == "folder":
        for n in PAGES:
            if os.path.exists(os.path.join(full, n)):
                return link.rstrip("/") + "/" + n
        for sub in sorted(os.listdir(full)) if os.path.isdir(full) else []:   # hang reports: diag-*/
            if os.path.exists(os.path.join(full, sub, "report.html")):
                return f"{link.rstrip('/')}/{sub}/report.html"
        return None
    return link if link.endswith(".html") else None


def _images(folder: str, ent: Dict) -> List[str]:
    link = ent.get("link")
    if not link:
        return []
    full = link if os.path.isabs(link) else os.path.join(folder, link)
    if ent["kind"] == "file":
        return [link] if link.lower().endswith(".png") else []
    out = []
    for root, _, files in os.walk(full):
        for f in sorted(files):
            if f.lower().endswith(".png"):
                rel = os.path.relpath(os.path.join(root, f), full).replace("\\", "/")
                out.append(f"{link.rstrip('/')}/{rel}")
    return out


def _cmd_text(argv: List[str]) -> str:
    return "xbdsm " + " ".join(argv)


def analyse(rec: Dict) -> Dict:
    cmds = rec.get("commands", [])
    failed = [c for c in cmds if c.get("code") not in (0, None)]
    builds = [c for c in cmds if c.get("build")]
    files = sum(len(c.get("files", [])) for c in cmds)
    return {"cmds": cmds, "failed": failed, "builds": builds, "files": files, "span": _span(rec)}


def render(folder: str, rec: Dict) -> str:
    a = analyse(rec)
    name = os.path.basename(os.path.abspath(folder))
    if rec.get("ended"):
        state = ("var(--good)", f"ended {rec['ended'][11:16]}: {rec.get('end', '')}")
    else:
        state = ("var(--warning)", "still open")
    verdict = (f'<p class="verdict"><span class="dot" style="background:{state[0]}"></span>'
               f'{esc(state[1])}</p>')
    body = verdict + tiles([(len(a["cmds"]), "commands"),
                            (len(a["failed"]), ("var(--critical)|" if a["failed"] else "") + "failed"),
                            (len(a["builds"]), "builds deployed"),
                            (a["files"], "files and folders made"),
                            (_dur(a["span"]) if a["span"] is not None else "–", "duration")])

    if a["builds"]:
        rows = "".join(f'<tr><td class="mono">{esc(c["build"]["name"])}</td><td>{esc(c["argv"][0])}</td>'
                       f'<td>{esc(c["started"][11:])}</td><td>{"ok" if c["code"] == 0 else "exit " + esc(c["code"])}</td>'
                       f'<td class="mono small">{esc(c["build"]["sha256"][:16])}…</td></tr>' for c in a["builds"])
        body += card("Builds", '<div class="scroll"><table><thead><tr><th>file</th><th>by</th><th>at</th>'
                     f'<th>result</th><th>SHA-256</th></tr></thead><tbody>{rows}</tbody></table></div>',
                     "Each plugin build put on the console in this session, with its checksum so the "
                     "same file can be found again.", id_="builds")

    items = []
    for c in a["cmds"]:
        ok = c.get("code") == 0
        mark = '<span class="mark ok" aria-label="ok">✓</span>' if ok else \
               '<span class="mark bad" aria-label="failed">✕</span>'
        res = "" if ok else f' <span class="pill">{"exit " + str(c.get("code")) if c.get("code") is not None else "stopped"}</span>'
        links = []
        for f in c.get("files", []):
            pg = _page_of(folder, f)
            label = os.path.basename(f["path"].rstrip("\\/"))
            if pg:
                links.append(f'<a href="{esc(pg)}">{esc(label)}</a> <span class="pill">page</span>')
            elif f.get("link"):
                links.append(f'<a href="{esc(f["link"])}">{esc(label)}</a>')
            else:
                links.append(f'<span class="mono">{esc(f["path"])}</span> (not copied: large)')
        try:
            with open(os.path.join(folder, c["output"]), encoding="utf-8") as fh:
                out = fh.read()
        except OSError:
            out = ""
        tail = out if len(out) < 20000 else out[:6000] + "\n…\n" + out[-12000:]
        files_html = f'<p class="small">Made: {" · ".join(links)}</p>' if links else ""
        err = f'<p class="small"><b>{esc(c["error"].splitlines()[-1] if c["error"].strip() else "")}</b></p>' \
            if c.get("error") else ""
        items.append(
            f'<details class="tgroup"{" open" if not ok else ""}><summary>{mark}'
            f'<span class="mono">{esc(c["started"][11:])}</span>'
            f'<span class="fnline mono"><b>{esc(_cmd_text(c["argv"]))}</b></span>{res}'
            f'<span class="small" style="margin-left:auto">{esc(_dur(c.get("seconds", 0)))}</span></summary>'
            f'<div class="tbody">{err}{files_html}'
            f'<pre class="log">{esc(tail) or "(printed nothing)"}</pre>'
            f'<p class="small"><a href="{esc(c["output"])}">full output</a></p></div></details>')
    body += card("Commands", "".join(items) or '<p class="small">Nothing run yet.</p>',
                 "Every xbdsm command run while the session was open, in order. Open one for what it "
                 "printed and the files it made; failed ones are open already.", id_="commands")

    imgs = []
    for c in a["cmds"]:
        for f in c.get("files", []):
            for im in _images(folder, f):
                imgs.append((im, f'{c["started"][11:]} · {os.path.basename(im)}'))
    if imgs:
        figs = "".join(f'<figure><a href="{esc(i)}"><img src="{esc(i)}" alt="{esc(t)}" loading="lazy"></a>'
                       f'<figcaption>{esc(t)}</figcaption></figure>' for i, t in imgs[:60])
        more = f'<p class="small">{len(imgs) - 60} more in the folders above.</p>' if len(imgs) > 60 else ""
        body += card("Screenshots", f'<div class="gallery">{figs}</div>{more}',
                     "Every screenshot the session's commands saved.", id_="shots")

    body += card("Repeat", '<p class="small">The commands as a script: '
                 '<a href="repeat.ps1">repeat.ps1</a>. Session start and end are left as comments, '
                 'so read it and open a session yourself before running it.</p>', id_="repeat")
    nav = ([("builds", "Builds")] if a["builds"] else []) + [("commands", "Commands")] + \
          ([("shots", "Screenshots")] if imgs else []) + [("repeat", "Repeat")]
    sub = f'{rec["started"]}' + (f' · {rec["note"]}' if rec.get("note") else "")
    return page(f"Session {name}", "xbdsm · session record", sub, body, nav=nav, extra_css=SESSION_CSS,
                footer=f"Made by xbdsm from {name}/record.json; updated after every command.")


SESSION_CSS = """
.small{font-size:12px;color:var(--text-secondary);margin:0 0 8px}
.tgroup .mark{flex:none}.tgroup pre.log{max-height:420px;overflow:auto}
"""


def write_report(folder: str, out: Optional[str] = None, mask: bool = False) -> str:
    rec = load(folder)
    html = render(folder, rec)
    if mask:
        html = mask_profiles(html)
    out = out or os.path.join(folder, "index.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(html)
    return out
