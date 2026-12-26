"""A capture (the JSON lines `remote files` saves) as one self-contained HTML page for people:
what happened when (a timeline by module with an activity strip and phase marks), which code
touches files (a call tree and the functions that call the file API), the files themselves
and every event.

    python -m xbdsm files-report capture.jsonl            # -> capture.html beside it
"""
import html
import json
import os
import re
from collections import Counter
from typing import Dict, List, Optional

TB_HZ = 50_000_000                       # the 360's time base
OUTSIDE = "no module"                    # code outside every loaded module (a softmod's own)
KINDS = {"open": "open", "stat": "lookup", "read": "read", "write": "write", "close": "close"}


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
        return OUTSIDE
    m = re.match(r"([^+ (]+)", where)
    name = m.group(1) if m else where
    m2 = re.search(r"\(([^+)]+)\+", where)                  # "Name+0x10 (module+0x...)"
    return m2.group(1) if m2 else name


def lane_of(ev: Dict) -> str:
    """the module that made the call: recorded with it (newer captures), else its caller or
    the first stack frame that names a module"""
    if ev.get("module"):
        return OUTSIDE if ev["module"] == "?" else ev["module"]
    for w in [ev.get("caller", "")] + list(ev.get("stack_names", [])):
        mod = module_of(w)
        if "." in mod:                                       # a module name (x.xex / x.exe)
            return mod
    return module_of(ev.get("caller", ""))


def function_of(frame: str) -> str:
    """the function a frame is in: 'FUN_824b00f8+0x48' -> 'FUN_824b00f8'; frames without a
    function name (module+offset) stay as they are"""
    if "+0x" in frame and not frame.split("+")[0].endswith((".xex", ".exe", ".dll")):
        return frame.split("+")[0]
    return frame


def analyse(events: List[Dict]) -> Dict:
    if not events:
        return {"events": [], "lanes": [], "files": [], "tree": {}, "span_ms": 0, "counts": {},
                "stacks": False, "hot": [], "phases": [], "activity": []}
    t0 = events[0]["t"]
    rows = []
    for i, e in enumerate(events):
        ms = ((e["t"] - t0) & 0xFFFFFFFF) * 1000.0 / TB_HZ
        stack = e.get("stack_names", [])
        mods = [OUTSIDE if m == "?" else m for m in (e.get("stack_modules") or [module_of(s) for s in stack])]
        rows.append({"i": i, "ms": round(ms, 2), "kind": e.get("kind") or "?",
                     "path": e.get("path") or "", "caller": e.get("caller", ""),
                     "lane": lane_of(e), "length": e.get("length"), "offset": e.get("offset"),
                     "matched": e.get("matched", ""), "stack": stack, "mods": mods})
    span = rows[-1]["ms"]
    # lanes in order of first appearance (a launch reads top to bottom: dashboard, xam, game)
    lanes, phases = [], []
    for r in rows:
        if r["lane"] not in lanes:
            lanes.append(r["lane"])
            if r["lane"] != OUTSIDE:
                phases.append({"ms": r["ms"], "lane": r["lane"]})
    # calls per slice of time, for the activity strip
    nb = 120
    activity = [0] * nb
    for r in rows:
        activity[min(nb - 1, int(r["ms"] / max(span, 1e-9) * nb))] += 1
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
        f["by"][function_of(r["caller"])] += 1
        f["lanes"][r["lane"]] += 1
    file_rows = []
    for f in files.values():
        f = dict(f)
        f["by"] = ", ".join(f"{c} ({n})" if n > 1 else c for c, n in f["by"].most_common(3))
        f["lanes"] = ", ".join(l for l, _ in f["lanes"].most_common())
        file_rows.append(f)
    file_rows.sort(key=lambda f: f["first"])
    # the functions that call the file API themselves, and what they do with it
    hot: Dict[str, Dict] = {}
    for r in rows:
        fn = function_of(r["caller"])
        h = hot.setdefault(fn, {"fn": fn, "lane": r["lane"], "n": 0, "kinds": Counter(),
                                "files": set(), "first": r["ms"], "example": r["path"]})
        h["n"] += 1
        h["kinds"][r["kind"]] += 1
        if r["path"]:
            h["files"].add(r["path"])
    hot_rows = sorted(({"fn": h["fn"], "lane": h["lane"], "n": h["n"], "kinds": dict(h["kinds"]),
                        "files": len(h["files"]), "first": h["first"], "example": h["example"]}
                       for h in hot.values()), key=lambda h: -h["n"])
    # call tree: outermost frame first, down to the call's caller, then the file; frames are
    # grouped by function (return addresses inside one function are one node)
    tree: Dict = {}
    for r in rows:
        if r["stack"]:
            frames = [(function_of(s), m) for s, m in zip(reversed(r["stack"]), reversed(r["mods"]))]
        else:
            frames = [(function_of(r["caller"]), r["lane"])]
        node = tree
        for fr, mod in frames:
            child = node.setdefault(fr, {"n": 0, "c": {}, "m": mod, "k": Counter()})
            child["n"] += 1
            child["k"][r["kind"]] += 1
            node = child["c"]
        leaf = f"{KINDS.get(r['kind'], r['kind'])}\t{r['path'] or '(no path)'}"
        child = node.setdefault(leaf, {"n": 0, "c": {}, "m": "", "k": Counter(), "leaf": True})
        child["n"] += 1
    return {"events": rows, "lanes": lanes, "files": file_rows, "tree": tree, "span_ms": span,
            "counts": dict(Counter(r["kind"] for r in rows)),
            "stacks": any(r["stack"] for r in rows), "hot": hot_rows, "phases": phases,
            "activity": activity}


def _frame_html(name: str, mod: str) -> str:
    """a function name, with unnamed (FUN_) and offset-only frames quieter than named ones"""
    cls = "fn named"
    if name.startswith("FUN_") or "+0x" in name or name.startswith("0x"):
        cls = "fn anon"
    m = f'<span class="mod">{html.escape(mod)}</span>' if mod and mod not in name else ""
    return f'<span class="{cls}">{html.escape(name)}</span>{m}'


def _tree_html(node: Dict, total: int, depth: int = 0) -> str:
    out = []
    items = sorted(node.items(), key=lambda kv: -kv[1]["n"])
    for name, child in items:
        pct = 100.0 * child["n"] / max(total, 1)
        bar = f'<span class="bar"><i style="width:{max(pct, 1.5):.1f}%"></i></span>'
        cnt = f'<span class="n">{child["n"]}</span>'
        if child.get("leaf"):
            kind, path = name.split("\t", 1)
            folder, _, base = path.rpartition("\\")
            out.append(f'<li class="leaf">{cnt}<span class="kind k-{html.escape(kind)}">'
                       f'{html.escape(kind)}</span><span class="path"><span class="dir">'
                       f'{html.escape(folder + chr(92) if folder else "")}</span>'
                       f'{html.escape(base)}</span></li>')
            continue
        chain = [(name, child["m"])]                 # one caller, one callee: one row
        while len(child["c"]) == 1:
            (nname, nchild), = child["c"].items()
            if nchild.get("leaf") or nchild["n"] != child["n"]:
                break
            chain.append((nname, nchild["m"]))
            child = nchild
        kinds = " ".join(f'<span class="kchip k-{KINDS.get(k, k)}">{n} {KINDS.get(k, k)}</span>'
                         for k, n in child["k"].most_common())
        open_ = " open" if depth < 1 or (depth < 4 and len(items) == 1) else ""
        shown = [(n, m if i == 0 or m != chain[i - 1][1] else "")      # module tag on change
                 for i, (n, m) in enumerate(chain)]
        frames = '<span class="sep">›</span>'.join(_frame_html(n, m) for n, m in shown)
        out.append(f'<li><details{open_}><summary>{cnt}{bar}<span class="chain">{frames}</span>'
                   f'<span class="kinds">{kinds}</span></summary>'
                   f'<ul>{_tree_html(child["c"], total, depth + 1)}</ul></details></li>')
    return "".join(out)


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
__CSS__
</style></head>
<body><div class="viz-root"><div class="wrap">
<header>
<div class="eyebrow">xbdsm · file activity</div>
<h1>__TITLE__</h1>
<p class="sub">__SUB__</p>
</header>
<nav><a href="#timeline">Timeline</a><a href="#hot">Who touches files</a><a href="#tree">Call tree</a><a href="#files">Files</a><a href="#events">Events</a></nav>
<div class="tiles">__TILES__</div>

<section class="card" id="timeline">
<h2>Timeline</h2>
<p class="lede">Calls over time: one row per module, in the order they first appear. The strip on top is how busy each moment was. Drag across to zoom in.</p>
<div class="legend"><span><i style="background:var(--series-1)"></i>open</span>
<span><i style="background:var(--series-2)"></i>lookup</span>
<span><i style="background:var(--series-3)"></i>read</span>
<span><i class="sq" style="background:var(--series-8)"></i>write</span>
<span class="hint" id="zoomnote"></span>
<span class="zoom"><button data-z="all">All</button><button data-z="busy">Busiest part</button></span></div>
<svg id="tl" role="img" aria-label="Calls over time by module"></svg>
</section>

<section class="card" id="hot">
<h2>Who touches files</h2>
<p class="lede">The functions that call the file API themselves, busiest first: usually a game's own file layer. Unnamed functions are shown as Ghidra names them (FUN_ and the address), so they can be looked up there.</p>
<div class="scroll" style="max-height:420px"><table id="ht"><thead><tr>
<th data-k="fn">function</th><th data-k="lane">module</th><th data-k="n" class="num">calls</th><th>mix</th>
<th data-k="files" class="num">files</th><th data-k="first" class="num">first</th><th data-k="example">for example</th></tr></thead><tbody></tbody></table></div>
</section>

<section class="card" id="tree">
<h2>Call tree</h2>
<p class="lede">__TREENOTE__</p>
<div class="tree scroll"><ul>__TREE__</ul></div>
</section>

<section class="card" id="files">
<h2>Files</h2>
<p class="lede">Every path seen, in the order first touched. Click a column to sort.</p>
<div class="controls"><input type="search" id="ff" placeholder="Filter by path, function or module"><span class="count" id="fc"></span></div>
<div class="scroll"><table id="ft"><thead><tr>
<th data-k="first" class="num">first</th><th data-k="path">file</th><th data-k="open" class="num">opens</th>
<th data-k="stat" class="num">lookups</th><th data-k="read" class="num">reads</th><th data-k="bytes" class="num">read</th>
<th data-k="lanes">module</th><th data-k="by">called from</th></tr></thead><tbody></tbody></table></div>
</section>

<section class="card" id="events">
<h2>Events</h2>
<p class="lede">Every call, in order.</p>
<div class="controls"><input type="search" id="ef" placeholder="Filter events"><span class="count" id="ec"></span></div>
<div class="scroll"><table id="et"><thead><tr><th class="num">time</th><th>call</th><th>file</th>
<th class="num">size</th><th>called from</th></tr></thead><tbody></tbody></table></div>
</section>
<footer>Made by xbdsm from __SRC__. Times are from the console's clock, relative to the first call.</footer>
<div id="tip"></div>
</div></div>
<script>
const D = __DATA__;
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const size = n => n == null || n === 0 ? "" : n < 1024 ? n + " B" : n < 1048576 ? (n/1024).toFixed(1) + " KB" : (n/1048576).toFixed(1) + " MB";
const t = ms => ms >= 1000 ? (ms/1000).toFixed(2) + " s" : ms.toFixed(1) + " ms";
const KIND = {open:"open", stat:"lookup", read:"read", write:"write", close:"close"};
const COLOR = {open:"var(--series-1)", stat:"var(--series-2)", read:"var(--series-3)", write:"var(--series-8)", close:"var(--text-faint)"};
const pathHtml = p => { const i = p.lastIndexOf("\\"); return i < 0 ? esc(p) : `<span class="dir">${esc(p.slice(0, i + 1))}</span>${esc(p.slice(i + 1))}`; };
const mix = k => { const tot = Object.values(k).reduce((a, b) => a + b, 0);
  return `<div class="mix" title="${Object.entries(k).map(([a, b]) => b + " " + (KIND[a]||a)).join(", ")}">` +
    ["open","stat","read","write","close"].filter(x => k[x]).map(x => `<i style="flex:${k[x]/tot};background:${COLOR[x]}"></i>`).join("") + "</div>"; };

// ---- timeline: activity strip, phase marks, a row per module with sub-rows per kind; drag to zoom
(function () {
  const svg = document.getElementById("tl"), tip = document.getElementById("tip");
  const lanes = D.lanes, rowH = 34, left = 132, right = 12, stripH = 44, top = stripH + 22, axisH = 26;
  const SUB = {open: -9, stat: 0, read: 9, write: 9, close: 0};
  let lo = 0, hi = Math.max(D.span_ms, 1), drag = null;
  function draw() {
    const W = svg.clientWidth || 1000, H = top + lanes.length * rowH + axisH;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("height", H);
    const span = hi - lo, pw = W - left - right, x = ms => left + pw * (ms - lo) / span;
    let s = "";
    // activity: calls per slice of the visible range
    const nb = Math.max(20, Math.min(160, Math.floor(pw / 6))), bins = new Array(nb).fill(0);
    D.events.forEach(e => { if (e.ms >= lo && e.ms <= hi) bins[Math.min(nb - 1, Math.floor((e.ms - lo) / span * nb))]++; });
    const mx = Math.max(...bins, 1), bw = pw / nb;
    s += `<text x="${left - 10}" y="${stripH - 4}" text-anchor="end" font-size="11" fill="var(--text-faint)">calls</text>`;
    bins.forEach((b, i) => { if (!b) return; const h = Math.max(2, (stripH - 6) * b / mx);
      s += `<rect x="${left + i * bw + 1}" y="${stripH - h}" width="${Math.max(1, bw - 2)}" height="${h}" rx="1.5" fill="var(--accent)" opacity=".55"><title>${b} calls</title></rect>`; });
    s += `<line x1="${left}" x2="${W - right}" y1="${stripH + .5}" y2="${stripH + .5}" stroke="var(--line)"/>`;
    // lanes
    lanes.forEach((l, i) => {
      const y = top + i * rowH;
      s += `<rect x="${left}" y="${y + 3}" width="${pw}" height="${rowH - 6}" rx="6" fill="var(--surface-2)"/>`;
      s += `<text x="${left - 10}" y="${y + rowH / 2 + 4}" text-anchor="end" font-size="12" fill="var(--text-secondary)">${esc(l)}</text>`;
    });
    const yb = top + lanes.length * rowH;
    const step = [0.1,0.2,0.5,1,2,5,10,20,50,100,200,500,1000,2000,5000,10000,20000,60000].find(v => span / v <= 9) || 60000;
    for (let tt = Math.ceil(lo / step) * step; tt <= hi + 1e-9; tt += step) {
      const xx = x(tt);
      s += `<line x1="${xx}" x2="${xx}" y1="${top}" y2="${yb}" stroke="var(--line)"/>`;
      s += `<text x="${xx}" y="${yb + 17}" text-anchor="middle" font-size="11" fill="var(--text-faint)">${tt >= 1000 ? +(tt / 1000).toFixed(2) + " s" : +tt.toFixed(1) + " ms"}</text>`;
    }
    D.events.forEach(e => {
      if (e.ms < lo || e.ms > hi) return;
      const li = lanes.indexOf(e.lane), y = top + li * rowH + rowH / 2 + (SUB[e.kind] || 0), xx = x(e.ms);
      const c = COLOR[e.kind] || "var(--text-faint)";
      const mark = e.kind === "write"
        ? `<rect x="${xx - 4}" y="${y - 4}" width="8" height="8" rx="2" fill="${c}" stroke="var(--surface-2)" stroke-width="2"/>`
        : `<circle cx="${xx}" cy="${y}" r="4" fill="${c}" stroke="var(--surface-2)" stroke-width="2"/>`;
      s += `<g data-i="${e.i}">${mark}<circle cx="${xx}" cy="${y}" r="9" fill="transparent"/></g>`;
    });
    s += `<rect id="sel" y="${stripH}" height="${yb - stripH}" fill="var(--accent)" opacity="0.12" width="0" rx="4"/>`;
    svg.innerHTML = s;
    svg._g = { left, right };
    document.getElementById("zoomnote").textContent = (lo > 0 || hi < D.span_ms)
      ? `showing ${t(lo)} – ${t(hi)}` : "";
  }
  const msAt = cx => { const r = svg.getBoundingClientRect(), g = svg._g;
    return lo + (hi - lo) * Math.min(Math.max((cx - r.left - g.left) / (r.width - g.left - g.right), 0), 1); };
  svg.addEventListener("mousedown", ev => { drag = { a: ev.clientX }; });
  window.addEventListener("mouseup", ev => {
    if (!drag) return; const a = msAt(drag.a), b = msAt(ev.clientX); drag = null;
    if (Math.abs(b - a) > (hi - lo) / 200) { lo = Math.min(a, b); hi = Math.max(a, b); }
    draw();
  });
  svg.addEventListener("dblclick", () => { lo = 0; hi = Math.max(D.span_ms, 1); draw(); });
  document.querySelectorAll("button[data-z]").forEach(b => b.addEventListener("click", () => {
    if (b.dataset.z === "all") { lo = 0; hi = Math.max(D.span_ms, 1); }
    else {                                    // the shortest window holding 90% of the calls
      const ms = D.events.map(e => e.ms), n = ms.length, k = Math.max(1, Math.ceil(n * 0.9));
      let best = [0, D.span_ms];
      for (let i = 0; i + k - 1 < n; i++) if (ms[i + k - 1] - ms[i] < best[1] - best[0]) best = [ms[i], ms[i + k - 1]];
      const pad = Math.max((best[1] - best[0]) * 0.04, 1);
      lo = Math.max(0, best[0] - pad); hi = Math.min(Math.max(D.span_ms, 1), best[1] + pad);
    }
    draw(); }));
  svg.addEventListener("mousemove", ev => {
    if (drag) {
      const r = svg.getBoundingClientRect(), sel = svg.querySelector("#sel"), k = svg.viewBox.baseVal.width / r.width;
      const a = Math.min(drag.a, ev.clientX) - r.left, b = Math.max(drag.a, ev.clientX) - r.left;
      sel.setAttribute("x", a * k); sel.setAttribute("width", (b - a) * k); tip.style.display = "none"; return;
    }
    const g = ev.target.closest("g[data-i]");
    if (!g) { tip.style.display = "none"; return; }
    const e = D.events[+g.dataset.i];
    tip.innerHTML = `<div><span class="kind k-${KIND[e.kind]||e.kind}">${esc(KIND[e.kind] || e.kind)}</span> <span class="k">${t(e.ms)}</span>${e.length != null ? " · " + size(e.length) : ""}</div>` +
      `<div class="path" style="margin:4px 0">${pathHtml(e.path || "(no path)")}</div>` +
      `<div class="fn">${[e.caller].concat(e.stack.slice(1, 6)).map(esc).join("<br>")}</div>`;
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
function table(id, rows, render, filterId, keys, countId) {
  const tb = document.querySelector(`#${id} tbody`); let sortK = null, asc = true, q = "";
  const draw = () => {
    let r = rows.filter(o => !q || keys.some(k => String(o[k] ?? "").toLowerCase().includes(q)));
    if (sortK) r = r.slice().sort((a, b) => (a[sortK] > b[sortK] ? 1 : a[sortK] < b[sortK] ? -1 : 0) * (asc ? 1 : -1));
    const shown = r.slice(0, 2000);
    tb.innerHTML = shown.map(render).join("");
    if (countId) document.getElementById(countId).textContent = r.length === rows.length ? `${rows.length}` : `${r.length} of ${rows.length}`;
  };
  if (filterId) document.getElementById(filterId).addEventListener("input", e => { q = e.target.value.toLowerCase(); draw(); });
  document.querySelectorAll(`#${id} th[data-k]`).forEach(th => th.addEventListener("click", () => {
    const k = th.dataset.k; asc = sortK === k ? !asc : !["n","files","open","stat","read","bytes"].includes(k); sortK = k;
    document.querySelectorAll(`#${id} th`).forEach(h => h.classList.remove("sorted", "asc"));
    th.classList.add("sorted"); if (asc) th.classList.add("asc"); draw(); }));
  draw();
}
const num = v => v ? `<td class="num">${v}</td>` : `<td class="num zero">0</td>`;
const fnCls = f => /^(FUN_|0x)|\+0x/.test(f) ? "fn anon" : "fn named";
table("ht", D.hot, h => `<tr><td><span class="${fnCls(h.fn)}">${esc(h.fn)}</span></td><td>${esc(h.lane)}</td>` +
  `<td class="num">${h.n}</td><td>${mix(h.kinds)}</td><td class="num">${h.files}</td><td class="num">${t(h.first)}</td>` +
  `<td class="path">${pathHtml(h.example)}</td></tr>`, null, [], null);
table("ft", D.files, f => `<tr><td class="num">${t(f.first)}</td><td class="path">${pathHtml(f.path)}</td>` +
  num(f.open) + num(f.stat) + num(f.read) + `<td class="num">${size(f.bytes)}</td>` +
  `<td>${esc(f.lanes)}</td><td class="fn anon">${esc(f.by)}</td></tr>`, "ff", ["path", "by", "lanes"], "fc");
table("et", D.events, e => `<tr><td class="num">${t(e.ms)}</td><td><span class="kind k-${KIND[e.kind]||e.kind}">${esc(KIND[e.kind] || e.kind)}</span></td>` +
  `<td class="path">${pathHtml((e.matched || "") + (e.path || ""))}</td><td class="num">${size(e.length)}</td><td class="fn anon">${esc(e.caller)}</td></tr>`,
  "ef", ["path", "caller", "kind", "lane"], "ec");
</script></body></html>
"""


def render(events: List[Dict], title: str, note: str = "", source: str = "a capture") -> str:
    a = analyse(events)
    c = a["counts"]
    tiles = [(f"{a['span_ms'] / 1000:.1f} s", "captured", ""), (len(a["events"]), "calls", ""),
             (len(a["files"]), "files", ""), (c.get("open", 0), "opens", "var(--series-1)"),
             (c.get("stat", 0), "lookups", "var(--series-2)"),
             (c.get("read", 0), "reads", "var(--series-3)"), (len(a["lanes"]), "modules", "")]
    if c.get("write"):
        tiles.insert(6, (c["write"], "writes", "var(--series-8)"))
    tiles_html = "".join(
        f'<div class="tile"><b>{html.escape(str(v))}</b><span>'
        + (f'<i class="sw" style="background:{sw}"></i>' if sw else "") + f'{k}</span></div>'
        for v, k, sw in tiles)
    tree_note = ("Built from the call stack each tracepoint copied at the moment of the call (its "
                 "last six frames): the outermost of those first, down to the file. Return "
                 "addresses in one function are one row; bars and numbers count calls."
                 if a["stacks"] else
                 "No call stacks in this capture (capture with --stack): grouped by the calling "
                 "function only.")
    data = {k: a[k] for k in ("events", "lanes", "files", "span_ms", "hot")}
    for r in data["events"]:
        r.pop("mods", None)
    from .pages import BASE_CSS
    return (PAGE.replace("__CSS__", BASE_CSS).replace("__TITLE__", html.escape(title))
            .replace("__SUB__", html.escape(note))
            .replace("__SRC__", html.escape(source))
            .replace("__TILES__", tiles_html)
            .replace("__TREENOTE__", html.escape(tree_note))
            .replace("__TREE__", _tree_html(a["tree"], len(a["events"])))
            .replace("__DATA__", json.dumps(data).replace("</", "<\\/")))


def write_report(capture: str, out: Optional[str] = None, title: Optional[str] = None,
                 mask: bool = False) -> str:
    events = load(capture)
    out = out or os.path.splitext(capture)[0] + ".html"
    title = title or f"File activity: {os.path.basename(capture)}"
    a_span = 0
    if events:
        a_span = ((events[-1]["t"] - events[0]["t"]) & 0xFFFFFFFF) / TB_HZ
    note = (f"{len(events)} file calls over {a_span:.1f} s, captured with xbdsm remote files"
            + (" (with call stacks)" if any(e.get("stack_names") for e in events) else ""))
    with open(out, "w", encoding="utf-8") as fh:
        page = render(events, title, note, os.path.basename(capture))
        if mask:
            from .pages import mask_profiles
            page = mask_profiles(page)
        fh.write(page)
    return out


def kind_of(path: str) -> str:
    """what a report source is: 'files' or 'trace' (a JSON lines capture), 'run' (a test or smoke
    folder) or 'hang' (a hang report folder); raises ValueError otherwise"""
    if os.path.isdir(path):
        if os.path.exists(os.path.join(path, "record.json")):
            return "session"
        rj = os.path.join(path, "report.json")
        if not os.path.exists(rj):
            raise ValueError(f"{path}: no report.json in that folder")
        with open(rj, encoding="utf-8") as fh:
            rep = json.load(fh)
        if "threads" in rep:
            return "hang"
        if "steps" in rep:
            return "run"
        raise ValueError(f"{rj}: not a run or hang report")
    with open(path, encoding="utf-8") as fh:
        first = next((l for l in fh if l.strip()), "")
    if not first:
        raise ValueError(f"{path}: empty")
    try:
        rec = json.loads(first)
    except ValueError:
        rec = None
    if not isinstance(rec, dict):
        raise ValueError(f"{path}: not a capture (expected JSON lines from remote files or "
                         "remote trace --save), a run folder or a hang report folder")
    if "kind" in rec and "call" in rec:
        return "files"
    if "args" in rec and "name" in rec:
        return "trace"
    raise ValueError(f"{path}: not a remote files or remote trace capture")


def auto(path: str, out: Optional[str] = None, title: Optional[str] = None,
         mask: bool = False) -> str:
    """the right page for any report source (see kind_of); returns the page's path"""
    if os.path.isfile(path) and os.path.basename(path) in ("report.json", "record.json"):
        path = os.path.dirname(os.path.abspath(path))
    kind = kind_of(path)
    if kind == "files":
        return write_report(path, out, title, mask)
    if kind == "trace":
        from . import report_trace
        return report_trace.write_report(path, out, title, mask)
    if kind == "session":
        from . import report_session
        return report_session.write_report(path, out, mask)
    if kind == "run":
        from . import report_run
        return report_run.write_report(path, out, mask)
    from . import report_hang
    return report_hang.write_report(path, out, mask)
