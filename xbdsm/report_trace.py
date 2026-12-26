"""A tracepoint capture (`remote trace ... --save trace.jsonl`) as a page: how often each traced
function was called over time, from where, with which argument values, and the call stacks.

    python -m xbdsm report trace.jsonl                         # -> trace.html beside it
"""
import json
import os
from collections import Counter, OrderedDict
from typing import Dict, List, Optional

from .pages import card, esc, mask_profiles, page, tiles

TB_HZ = 50_000_000
ARGS_SHOWN = 6                       # r3..r8


def is_trace(rec: Dict) -> bool:
    """a tracepoint record (has args and a function name) rather than a file monitor event"""
    return "args" in rec and "name" in rec and "kind" not in rec


def analyse(recs: List[Dict]) -> Dict:
    if not recs:
        return {"funcs": OrderedDict(), "span_ms": 0, "n": 0, "sites": 0}
    t0 = recs[0]["t"]
    span = ((recs[-1]["t"] - t0) & 0xFFFFFFFF) * 1000.0 / TB_HZ
    funcs: "OrderedDict[str, Dict]" = OrderedDict()
    for r in recs:
        ms = ((r["t"] - t0) & 0xFFFFFFFF) * 1000.0 / TB_HZ
        f = funcs.setdefault(r["name"], {"n": 0, "times": [], "sites": Counter(), "args": [Counter() for _ in range(ARGS_SHOWN)],
                                         "stacks": Counter(), "first": ms, "last": ms})
        f["n"] += 1
        f["times"].append(ms)
        f["last"] = ms
        f["sites"][r.get("caller", "?")] += 1
        for i, v in enumerate(r.get("args", [])[:ARGS_SHOWN]):
            f["args"][i][v] += 1
        if r.get("stack_names"):
            f["stacks"][tuple(r["stack_names"])] += 1
    sites = sum(len(f["sites"]) for f in funcs.values())
    return {"funcs": funcs, "span_ms": span, "n": len(recs), "sites": sites}


def _bars(times: List[float], span: float, n: int = 60) -> str:
    bins = [0] * n
    for t in times:
        bins[min(n - 1, int(t / max(span, 1e-9) * n))] += 1
    mx = max(bins) or 1
    per = span / n
    bars = "".join(f'<i style="height:{max(2, 100 * b / mx):.0f}%" title="{b} calls"></i>' if b else
                   '<i style="height:0"></i>' for b in bins)
    lab = lambda ms: f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.0f} ms"
    return (f'<div class="bars" role="img" aria-label="Calls over time">{bars}</div>'
            f'<div class="axis"><span>0</span><span>{esc(lab(span / 2))}</span><span>{esc(lab(span))}</span></div>'
            f'<p class="note">Each bar is {esc(lab(per))}; the tallest holds {mx} calls.</p>')


def _hex(v: int) -> str:
    return f"{v:X}"


def _arg_html(f: Dict) -> str:
    rows = []
    for i, c in enumerate(f["args"]):
        if not c:
            continue
        distinct = len(c)
        top = c.most_common(6)
        vals = " ".join(f'<span class="pill mono" title="{n} calls">{esc(_hex(v))} <span style="color:var(--text-faint)">×{n}</span></span>'
                        for v, n in top)
        more = f' <span class="pill">+{distinct - len(top)} more</span>' if distinct > len(top) else ""
        what = "always the same" if distinct == 1 else f"{distinct} values"
        rows.append(f'<tr><td class="mono">r{3 + i}</td><td class="num">{esc(what)}</td><td>{vals}{more}</td></tr>')
    return ('<div class="scroll" style="max-height:none"><table><thead><tr><th>register</th><th class="num">seen</th>'
            f'<th>most common values (hex)</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


def _frame(f: str) -> str:
    anon = f.startswith(("FUN_", "0x")) or "+0x" in f and f.split("+")[0].endswith((".xex", ".exe"))
    return f'<span class="fn {"anon" if anon else "named"}">{esc(f)}</span>'


def render(recs: List[Dict], title: str, sub: str = "", mask: bool = False, source: str = "") -> str:
    a = analyse(recs)
    secs = a["span_ms"] / 1000
    body = tiles([(a["n"], "calls"), (len(a["funcs"]), "functions traced"), (a["sites"], "call sites"),
                  (f"{secs:.1f} s", "captured"), (f"{a['n'] / secs:.0f}" if secs > 0 else "–", "calls per second")])
    nav = []
    for i, (name, f) in enumerate(a["funcs"].items()):
        fid = f"f{i}"
        nav.append((fid, name))
        sites = "".join(f'<tr><td>{_frame(c)}</td><td class="num">{n}</td><td class="num">{100 * n / f["n"]:.0f}%</td></tr>'
                        for c, n in f["sites"].most_common(20))
        inner = (_bars(f["times"], a["span_ms"])
                 + '<div class="cols" style="margin-top:14px">'
                 + f'<div><h3 class="h3">Called from</h3><div class="scroll" style="max-height:320px"><table><thead><tr>'
                   f'<th>caller</th><th class="num">calls</th><th class="num">share</th></tr></thead><tbody>{sites}</tbody></table></div></div>'
                 + f'<div><h3 class="h3">Arguments</h3>{_arg_html(f)}</div></div>')
        if f["stacks"]:
            st = []
            for frames, n in f["stacks"].most_common(8):
                items = "".join(f'<li><span class="i">#{k}</span>{_frame(fr)}</li>' for k, fr in enumerate(frames, 1))
                head = ' <span class="sep">←</span> '.join(_frame(fr) for fr in frames[:3])
                more = f' <span class="pill">+{len(frames) - 3} more</span>' if len(frames) > 3 else ""
                st.append(f'<details class="tgroup"><summary><span class="verdict">{n} calls</span> '
                          f'<span class="fnline">{head}{more}</span></summary><div class="tbody"><ul class="stack">'
                          f'<li><span class="i">#0</span>{_frame(name)}</li>{items}</ul></div></details>')
            inner += ('<h3 class="h3" style="margin-top:16px">Call stacks</h3><p class="note" style="margin:0 0 8px">'
                      'Each row: the caller ← its caller ← …; open a row for the whole stack.</p>' + "".join(st))
        lede = (f"{f['n']} calls from {len(f['sites'])} "
                f"{'place' if len(f['sites']) == 1 else 'places'}, first at {f['first']:.1f} ms")
        body += card(name, inner, lede, fid)
    rows = "".join(f'<tr><td class="num">{((r["t"] - recs[0]["t"]) & 0xFFFFFFFF) / 50000:.1f}</td><td class="fn">{esc(r["name"])}</td>'
                   f'<td class="mono">{esc(" ".join(_hex(v) for v in r.get("args", [])[:4]))}</td><td>{_frame(r.get("caller", ""))}</td></tr>'
                   for r in recs[:2000])
    note = "" if len(recs) <= 2000 else f'<p class="note">The first 2,000 of {len(recs)} calls.</p>'
    body += card("Calls", f'<div class="scroll"><table><thead><tr><th class="num">ms</th><th>function</th>'
                 f'<th>r3 r4 r5 r6 (hex)</th><th>from</th></tr></thead><tbody>{rows}</tbody></table></div>{note}',
                 "Every call, in order.", "calls")
    nav.append(("calls", "Calls"))
    out = page(title, "xbdsm · trace report", sub, body, nav=nav[:8],
               footer=f"Made by xbdsm from {source or 'a trace capture'}. Arguments are the registers at the "
                      "function's first instruction; times are from the console's clock.",
               extra_css=TRACE_CSS)
    return mask_profiles(out) if mask else out


TRACE_CSS = """
.h3{font-size:13px;margin:0 0 6px;color:var(--text-secondary);font-weight:600}
.tgroup{border:1px solid var(--line);border-radius:10px;margin:0 0 8px;background:var(--surface-1)}
.tgroup summary{cursor:pointer;list-style:none;padding:8px 12px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.tgroup summary::-webkit-details-marker{display:none}
.tgroup[open] summary{border-bottom:1px solid var(--line)}.tbody{padding:8px 14px 10px}
.fnline{min-width:0;word-break:break-all}.sep{color:var(--text-faint)}
"""


def load(path: str) -> List[Dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def write_report(capture: str, out: Optional[str] = None, title: Optional[str] = None, mask: bool = False) -> str:
    recs = load(capture)
    out = out or os.path.splitext(capture)[0] + ".html"
    names = list(OrderedDict.fromkeys(r["name"] for r in recs))
    title = title or ("Trace: " + ", ".join(names[:3]) + ("…" if len(names) > 3 else "") if names else "Trace")
    span = ((recs[-1]["t"] - recs[0]["t"]) & 0xFFFFFFFF) / TB_HZ if recs else 0
    sub = f"{len(recs)} calls over {span:.1f} s, captured with xbdsm remote trace" + \
          (" (with call stacks)" if any(r.get("stack_names") for r in recs) else "")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(render(recs, title, sub, mask, os.path.basename(capture)))
    return out
