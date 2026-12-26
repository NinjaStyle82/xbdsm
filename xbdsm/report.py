"""A capture (the JSON lines `remote files` saves) as one self-contained HTML page for people:
a timeline by module, a call tree from the copied stacks, a file table and the event list.

    python -m xbdsm files-report capture.jsonl            # -> capture.html beside it
"""
import html
import json
import os
import re
from collections import Counter, defaultdict
from typing import Dict, List, Optional

TB_HZ = 50_000_000                       # the 360's time base


def load(path: str) -> List[Dict]:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def module_of(where: str) -> str:
    """'xam.xex+0x90550' -> 'xam.xex'; 'XamLoaderLaunchTitleEx+0x4BC' -> the name (a symbol:
    callers named by symbol are in the system modules or the game); '0x801F1808' -> 'unknown'"""
    if not where or where.startswith("0x") or where == "?":
        return "unknown"
    m = re.match(r"([^+ (]+)", where)
    name = m.group(1) if m else where
    m2 = re.search(r"\(([^+)]+)\+", where)                  # "Name+0x10 (module+0x...)"
    return m2.group(1) if m2 else name


def lane_of(ev: Dict) -> str:
    """the module that made the call: its caller, or the first stack frame with a module"""
    for w in [ev.get("caller", "")] + list(ev.get("stack_names", [])):
        mod = module_of(w)
        if "." in mod:                                       # a module name (x.xex / x.exe)
            return mod
    return module_of(ev.get("caller", ""))


def analyse(events: List[Dict]) -> Dict:
    if not events:
        return {"events": [], "lanes": [], "files": [], "tree": {}, "span_ms": 0, "counts": {},
                "stacks": False}
    t0 = events[0]["t"]
    rows = []
    for i, e in enumerate(events):
        ms = ((e["t"] - t0) & 0xFFFFFFFF) * 1000.0 / TB_HZ
        rows.append({"i": i, "ms": round(ms, 2), "kind": e.get("kind") or "?",
                     "path": e.get("path") or "", "caller": e.get("caller", ""),
                     "lane": lane_of(e), "length": e.get("length"), "offset": e.get("offset"),
                     "matched": e.get("matched", ""), "stack": e.get("stack_names", [])})
    # lanes in order of first appearance (a launch reads top to bottom: dashboard, xam, game)
    lanes = []
    for r in rows:
        if r["lane"] not in lanes:
            lanes.append(r["lane"])
    # files
    files: Dict[str, Dict] = {}
    for r in rows:
        if not r["path"]:
            continue
        f = files.setdefault(r["path"], {"path": r["path"], "open": 0, "stat": 0, "read": 0,
                                         "write": 0, "bytes": 0, "first": r["ms"],
                                         "last": r["ms"], "by": Counter(), "lanes": Counter()})
        if r["kind"] in ("open", "stat", "read", "write"):
            f[r["kind"]] += 1
        if r["kind"] in ("read", "write") and r["length"]:
            f["bytes"] += r["length"]
        f["last"] = r["ms"]
        f["by"][r["caller"]] += 1
        f["lanes"][r["lane"]] += 1
    file_rows = []
    for f in files.values():
        f = dict(f)
        f["by"] = ", ".join(f"{c} ({n})" if n > 1 else c for c, n in f["by"].most_common(3))
        f["lanes"] = ", ".join(l for l, _ in f["lanes"].most_common())
        file_rows.append(f)
    file_rows.sort(key=lambda f: f["first"])
    # call tree: outermost frame first, down to the call's caller, then the file
    tree: Dict = {}
    for r in rows:
        frames = list(reversed(r["stack"])) if r["stack"] else [r["caller"]]
        node = tree
        for fr in frames + [f"{r['kind']}: {r['path'] or '(no path)'}"]:
            child = node.setdefault(fr, {"n": 0, "c": {}})
            child["n"] += 1
            node = child["c"]
    return {"events": rows, "lanes": lanes, "files": file_rows, "tree": tree,
            "span_ms": rows[-1]["ms"], "counts": dict(Counter(r["kind"] for r in rows)),
            "stacks": any(r["stack"] for r in rows)}


def _tree_html(node: Dict, depth: int = 0) -> str:
    out = []
    for name, child in sorted(node.items(), key=lambda kv: -kv[1]["n"]):
        label = html.escape(name)
        leaf = not child["c"]
        cls = "leaf" if leaf else ""
        if leaf:
            out.append(f'<li class="{cls}"><span class="n">{child["n"]}</span> {label}</li>')
        else:
            open_ = " open" if depth < 2 else ""
            out.append(f'<li><details{open_}><summary><span class="n">{child["n"]}</span> '
                       f'{label}</summary><ul>{_tree_html(child["c"], depth + 1)}</ul></details></li>')
    return "".join(out)


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
.viz-root{color-scheme:light;--surface-1:#ffffff;--surface-2:#f6f6f4;--text-primary:#191919;
 --text-secondary:#666666;--grid:#e6e6e3;--series-1:#257de0;--series-2:#f47230;--series-3:#00b894;
 --series-8:#ec4647}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;
 --surface-1:#191919;--surface-2:#222221;--text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#333332;
 --series-1:#338ced;--series-2:#e76624;--series-3:#00a888;--series-8:#eb6263}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--surface-1:#191919;--surface-2:#222221;
 --text-primary:#efefef;--text-secondary:#9c9c9c;--grid:#333332;--series-1:#338ced;--series-2:#e76624;
 --series-3:#00a888;--series-8:#eb6263}
body{margin:0}
.viz-root{background:var(--surface-1);color:var(--text-primary);font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;
 min-height:100vh;padding:24px 32px;box-sizing:border-box}
h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.sub{color:var(--text-secondary);margin:0 0 16px}
.tiles{display:flex;gap:12px;flex-wrap:wrap;margin:12px 0}
.tile{background:var(--surface-2);border-radius:8px;padding:10px 14px;min-width:110px}
.tile b{display:block;font-size:22px}.tile span{color:var(--text-secondary);font-size:12px}
.legend{display:flex;gap:16px;color:var(--text-secondary);font-size:12px;margin:4px 0 8px;flex-wrap:wrap}
.legend i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px;vertical-align:-1px}
.legend i.sq{border-radius:2px}
#tl{width:100%;display:block;cursor:crosshair;user-select:none}
#tip{position:fixed;pointer-events:none;background:var(--surface-2);color:var(--text-primary);
 border:1px solid var(--grid);border-radius:6px;padding:6px 9px;font-size:12px;max-width:560px;display:none;
 box-shadow:0 2px 8px rgba(0,0,0,.15);word-break:break-all;z-index:5}
#tip .k{color:var(--text-secondary)}
input[type=search]{font:inherit;padding:6px 9px;border-radius:6px;border:1px solid var(--grid);
 background:var(--surface-2);color:var(--text-primary);width:min(420px,100%);margin-bottom:8px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{text-align:left;padding:4px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--text-secondary);font-weight:600;cursor:pointer;user-select:none;position:sticky;top:0;background:var(--surface-1)}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
td.path{word-break:break-all}
.scroll{max-height:520px;overflow:auto;border:1px solid var(--grid);border-radius:8px}
.tree ul{list-style:none;padding-left:18px;margin:0}.tree>ul{padding-left:0}
.tree li{margin:1px 0;word-break:break-all}.tree summary{cursor:pointer}
.tree .n{display:inline-block;min-width:34px;text-align:right;color:var(--text-secondary);
 font-variant-numeric:tabular-nums;margin-right:6px}
.tree li.leaf{color:var(--text-secondary)}
.note{color:var(--text-secondary);font-size:12px}
</style></head>
<body><div class="viz-root">
<h1>__TITLE__</h1>
<p class="sub">__SUB__</p>
<div class="tiles">__TILES__</div>

<h2>Timeline</h2>
<div class="legend"><span><i style="background:var(--series-1)"></i>open</span>
<span><i style="background:var(--series-2)"></i>lookup</span>
<span><i style="background:var(--series-3)"></i>read</span>
<span><i class="sq" style="background:var(--series-8)"></i>write (square)</span>
<span>one row per module that made the call (first to appear on top); in each row opens, lookups, reads from top to bottom</span>
<span id="zoomnote"></span></div>
<svg id="tl" role="img" aria-label="Calls over time by module"></svg>

<h2>Call tree</h2>
<p class="note">__TREENOTE__</p>
<div class="tree scroll" style="padding:8px"><ul>__TREE__</ul></div>

<h2>Files</h2>
<input type="search" id="ff" placeholder="Filter files (path, caller, module)">
<div class="scroll"><table id="ft"><thead><tr>
<th data-k="first" class="num">first ms</th><th data-k="path">file</th><th data-k="open" class="num">opens</th>
<th data-k="stat" class="num">lookups</th><th data-k="read" class="num">reads</th><th data-k="bytes" class="num">bytes read</th>
<th data-k="lanes">module</th><th data-k="by">called from</th></tr></thead><tbody></tbody></table></div>

<h2>Events</h2>
<input type="search" id="ef" placeholder="Filter events">
<div class="scroll"><table id="et"><thead><tr><th class="num">ms</th><th>what</th><th>file</th>
<th class="num">size</th><th>called from</th></tr></thead><tbody></tbody></table></div>
<div id="tip"></div>
</div>
<script>
const D = __DATA__;
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const size = n => n == null ? "" : n < 1024 ? n + " B" : n < 1048576 ? (n/1024).toFixed(1) + " KB" : (n/1048576).toFixed(1) + " MB";
const KIND = {open:"open", stat:"lookup", read:"read", write:"write", close:"close"};
const COLOR = {open:"var(--series-1)", stat:"var(--series-2)", read:"var(--series-3)", write:"var(--series-8)", close:"var(--text-secondary)"};

// ---- timeline: a row per module, sub-rows per kind (open / lookup / read+write); drag to zoom
(function () {
  const svg = document.getElementById("tl"), tip = document.getElementById("tip");
  const lanes = D.lanes, rowH = 34, left = 150, right = 16, top = 8, axisH = 24;
  const SUB = {open: -9, stat: 0, read: 9, write: 9, close: 0};
  let lo = 0, hi = Math.max(D.span_ms, 1), drag = null;
  function draw() {
    const W = svg.clientWidth || 1000, H = top + lanes.length * rowH + axisH;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("height", H);
    const span = hi - lo, x = ms => left + (W - left - right) * (ms - lo) / span;
    let s = "";
    lanes.forEach((l, i) => {
      const y = top + i * rowH + rowH / 2;
      s += `<rect x="${left}" y="${top + i * rowH + 2}" width="${W - left - right}" height="${rowH - 4}" rx="4" fill="var(--surface-2)"/>`;
      s += `<text x="${left - 8}" y="${y + 4}" text-anchor="end" font-size="12" fill="var(--text-secondary)">${esc(l)}</text>`;
    });
    const step = [0.1,0.2,0.5,1,2,5,10,20,50,100,200,500,1000,2000,5000,10000,20000,60000].find(v => span / v <= 8) || 60000;
    const yb = top + lanes.length * rowH;
    for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) {
      const xx = x(t);
      s += `<line x1="${xx}" x2="${xx}" y1="${top}" y2="${yb}" stroke="var(--grid)" stroke-dasharray="2 3"/>`;
      const lab = t >= 1000 ? +(t / 1000).toFixed(2) + " s" : +t.toFixed(1) + " ms";
      s += `<text x="${xx}" y="${yb + 16}" text-anchor="middle" font-size="11" fill="var(--text-secondary)">${lab}</text>`;
    }
    D.events.forEach(e => {
      if (e.ms < lo || e.ms > hi) return;
      const li = lanes.indexOf(e.lane), y = top + li * rowH + rowH / 2 + (SUB[e.kind] || 0), xx = x(e.ms);
      const c = COLOR[e.kind] || "var(--text-secondary)";
      const mark = e.kind === "write"
        ? `<rect x="${xx - 4}" y="${y - 4}" width="8" height="8" rx="2" fill="${c}" stroke="var(--surface-2)" stroke-width="2"/>`
        : `<circle cx="${xx}" cy="${y}" r="4" fill="${c}" stroke="var(--surface-2)" stroke-width="2"/>`;
      s += `<g data-i="${e.i}">${mark}<circle cx="${xx}" cy="${y}" r="9" fill="transparent"/></g>`;
    });
    s += `<rect id="sel" y="${top}" height="${yb - top}" fill="var(--series-1)" opacity="0.12" width="0"/>`;
    svg.innerHTML = s;
    svg._x = { x, W, left, right };
    document.getElementById("zoomnote").textContent = (lo > 0 || hi < D.span_ms)
      ? `showing ${lo.toFixed(1)}–${hi.toFixed(1)} ms · double-click to show all` : "drag across the timeline to zoom in";
  }
  const msAt = cx => { const r = svg.getBoundingClientRect(), g = svg._x;
    return lo + (hi - lo) * Math.min(Math.max((cx - r.left - g.left) / (r.width - g.left - g.right), 0), 1); };
  svg.addEventListener("mousedown", ev => { drag = { a: ev.clientX }; });
  window.addEventListener("mouseup", ev => {
    if (!drag) return; const a = msAt(drag.a), b = msAt(ev.clientX); drag = null;
    if (Math.abs(b - a) > (hi - lo) / 200) { lo = Math.min(a, b); hi = Math.max(a, b); }
    draw();
  });
  svg.addEventListener("dblclick", () => { lo = 0; hi = Math.max(D.span_ms, 1); draw(); });
  svg.addEventListener("mousemove", ev => {
    if (drag) {
      const r = svg.getBoundingClientRect(), sel = svg.querySelector("#sel");
      const a = Math.min(drag.a, ev.clientX) - r.left, b = Math.max(drag.a, ev.clientX) - r.left;
      sel.setAttribute("x", a * svg.viewBox.baseVal.width / r.width); sel.setAttribute("width", (b - a) * svg.viewBox.baseVal.width / r.width);
      tip.style.display = "none"; return;
    }
    const g = ev.target.closest("g[data-i]");
    if (!g) { tip.style.display = "none"; return; }
    const e = D.events[+g.dataset.i];
    tip.innerHTML = `<div><b>${esc(KIND[e.kind] || e.kind)}</b> <span class="k">${e.ms.toFixed(1)} ms</span>${e.length != null ? " · " + size(e.length) : ""}</div>` +
      `<div>${esc(e.path || "(no path)")}</div><div class="k">from ${esc(e.caller)}</div>` +
      (e.stack.length ? `<div class="k">${e.stack.slice(1, 5).map(esc).join("<br>")}</div>` : "");
    tip.style.display = "block";
    const r = tip.getBoundingClientRect();
    tip.style.left = Math.min(ev.clientX + 14, innerWidth - r.width - 8) + "px";
    tip.style.top = Math.min(ev.clientY + 14, innerHeight - r.height - 8) + "px";
  });
  svg.addEventListener("mouseleave", () => tip.style.display = "none");
  addEventListener("resize", draw);
  draw();
})();

// ---- tables
function table(id, rows, render, filterId, keys) {
  const tb = document.querySelector(`#${id} tbody`); let sortK = null, asc = true, q = "";
  const draw = () => {
    let r = rows.filter(o => !q || keys.some(k => String(o[k] ?? "").toLowerCase().includes(q)));
    if (sortK) r = r.slice().sort((a, b) => (a[sortK] > b[sortK] ? 1 : a[sortK] < b[sortK] ? -1 : 0) * (asc ? 1 : -1));
    tb.innerHTML = r.map(render).join("");
  };
  document.getElementById(filterId).addEventListener("input", e => { q = e.target.value.toLowerCase(); draw(); });
  document.querySelectorAll(`#${id} th[data-k]`).forEach(th => th.addEventListener("click", () => {
    const k = th.dataset.k; asc = sortK === k ? !asc : true; sortK = k; draw(); }));
  draw();
}
table("ft", D.files, f => `<tr><td class="num">${f.first.toFixed(1)}</td><td class="path">${esc(f.path)}</td>` +
  `<td class="num">${f.open}</td><td class="num">${f.stat}</td><td class="num">${f.read}</td><td class="num">${size(f.bytes)}</td>` +
  `<td>${esc(f.lanes)}</td><td class="path">${esc(f.by)}</td></tr>`, "ff", ["path", "by", "lanes"]);
table("et", D.events, e => `<tr><td class="num">${e.ms.toFixed(1)}</td><td>${esc(KIND[e.kind] || e.kind)}</td>` +
  `<td class="path">${esc((e.matched || "") + (e.path || ""))}</td><td class="num">${size(e.length)}</td><td class="path">${esc(e.caller)}</td></tr>`,
  "ef", ["path", "caller", "kind", "lane"]);
</script></body></html>
"""


def render(events: List[Dict], title: str, note: str = "") -> str:
    a = analyse(events)
    c = a["counts"]
    tiles = [(f"{a['span_ms'] / 1000:.1f} s", "captured"), (len(a["events"]), "calls"),
             (len(a["files"]), "files"), (c.get("open", 0), "opens"), (c.get("stat", 0), "lookups"),
             (c.get("read", 0), "reads"), (len(a["lanes"]), "modules")]
    tiles_html = "".join(f'<div class="tile"><b>{html.escape(str(v))}</b><span>{k}</span></div>'
                         for v, k in tiles)
    tree_note = ("From the call stack each tracepoint copied at the moment of the call (the last "
                 "six frames): the outermost of those first, down to the file. Numbers count calls." if a["stacks"] else
                 "No call stacks in this capture (capture with --stack): grouped by the calling "
                 "code only.")
    data = {k: a[k] for k in ("events", "lanes", "files", "span_ms")}
    return (PAGE.replace("__TITLE__", html.escape(title))
            .replace("__SUB__", html.escape(note))
            .replace("__TILES__", tiles_html)
            .replace("__TREENOTE__", html.escape(tree_note))
            .replace("__TREE__", _tree_html(a["tree"]))
            .replace("__DATA__", json.dumps(data).replace("</", "<\\/")))


def write_report(capture: str, out: Optional[str] = None, title: Optional[str] = None) -> str:
    events = load(capture)
    out = out or os.path.splitext(capture)[0] + ".html"
    title = title or f"File activity: {os.path.basename(capture)}"
    note = f"{len(events)} calls from {os.path.basename(capture)} (xbdsm remote files)"
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(render(events, title, note))
    return out
