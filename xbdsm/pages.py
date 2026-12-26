"""The look shared by xbdsm's HTML pages (capture, run, hang and trace reports): one CSS, a page
shell, and helpers. Every page is one self-contained file: no network, no scripts from elsewhere.
"""
import html
import re
from typing import Iterable, List, Optional, Tuple

BASE_CSS = r'''.viz-root{color-scheme:light;--surface-1:#ffffff;--surface-0:#f4f4f1;--surface-2:#f7f7f5;--line:#e7e7e3;
 --text-primary:#191919;--text-secondary:#666666;--text-faint:#8d8d8a;--accent:#257de0;
 --series-1:#257de0;--series-2:#f47230;--series-3:#00b894;--series-8:#ec4647;--shadow:0 1px 2px rgba(0,0,0,.05),0 4px 16px rgba(0,0,0,.04)}
@media (prefers-color-scheme:dark){:root:where(:not([data-theme="light"])) .viz-root{color-scheme:dark;
 --surface-1:#1f1f1e;--surface-0:#161615;--surface-2:#262625;--line:#33332f;--text-primary:#efefef;
 --text-secondary:#a3a3a0;--text-faint:#777773;--accent:#338ced;--series-1:#338ced;--series-2:#e76624;
 --series-3:#00a888;--series-8:#eb6263;--shadow:none}}
:root[data-theme="dark"] .viz-root{color-scheme:dark;--surface-1:#1f1f1e;--surface-0:#161615;--surface-2:#262625;
 --line:#33332f;--text-primary:#efefef;--text-secondary:#a3a3a0;--text-faint:#777773;--accent:#338ced;
 --series-1:#338ced;--series-2:#e76624;--series-3:#00a888;--series-8:#eb6263;--shadow:none}
*{box-sizing:border-box}body{margin:0}
.viz-root{background:var(--surface-0);color:var(--text-primary);min-height:100vh;
 font:14px/1.5 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}
.mono,.fn,.path,td.addr{font-family:ui-monospace,"Cascadia Mono","SF Mono",Consolas,monospace;font-size:12.5px}
.wrap{max-width:1240px;margin:0 auto;padding:0 28px 64px}
header{padding:36px 0 18px}
.eyebrow{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--text-secondary);font-weight:600}
h1{font-size:28px;line-height:1.2;margin:6px 0 6px;letter-spacing:-.01em}
.sub{color:var(--text-secondary);margin:0}
nav{position:sticky;top:0;z-index:4;background:color-mix(in srgb,var(--surface-0) 88%,transparent);
 backdrop-filter:blur(8px);border-bottom:1px solid var(--line);margin:0 -28px 20px;padding:10px 28px;display:flex;gap:4px;flex-wrap:wrap}
nav a{color:var(--text-secondary);text-decoration:none;padding:4px 10px;border-radius:999px;font-size:13px}
nav a:hover{background:var(--surface-2);color:var(--text-primary)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin:4px 0 24px}
.tile{background:var(--surface-1);border:1px solid var(--line);border-radius:12px;padding:14px 16px;box-shadow:var(--shadow)}
.tile b{display:block;font-size:26px;line-height:1.1;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.tile span{color:var(--text-secondary);font-size:12px}
.tile .sw{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;vertical-align:1px}
.card{background:var(--surface-1);border:1px solid var(--line);border-radius:14px;padding:20px 22px;margin:0 0 20px;box-shadow:var(--shadow)}
.card h2{font-size:16px;margin:0 0 2px;letter-spacing:-.005em}
.card .lede{color:var(--text-secondary);margin:0 0 14px;font-size:13px}
.legend{display:flex;gap:14px;color:var(--text-secondary);font-size:12px;margin:0 0 10px;flex-wrap:wrap;align-items:center}
.legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px;vertical-align:0}
.legend i.sq{border-radius:2px}
.zoom{display:flex;gap:4px}.zoom button{font:inherit;font-size:12px;color:var(--text-secondary);background:var(--surface-2);
 border:1px solid var(--line);border-radius:999px;padding:2px 10px;cursor:pointer}.zoom button:hover{color:var(--text-primary)}.legend .hint{margin-left:auto;color:var(--text-faint)}
#tl{width:100%;display:block;cursor:crosshair;user-select:none}
#tip{position:fixed;pointer-events:none;background:var(--surface-1);color:var(--text-primary);
 border:1px solid var(--line);border-radius:10px;padding:8px 11px;font-size:12px;max-width:560px;display:none;
 box-shadow:0 6px 24px rgba(0,0,0,.18);word-break:break-all;z-index:9}
#tip .k{color:var(--text-secondary)}#tip .fn{font-size:11.5px}
.controls{display:flex;gap:10px;align-items:center;margin-bottom:10px;flex-wrap:wrap}
input[type=search]{font:inherit;padding:7px 11px;border-radius:8px;border:1px solid var(--line);
 background:var(--surface-2);color:var(--text-primary);width:min(420px,100%)}
input[type=search]:focus{outline:2px solid var(--accent);outline-offset:-1px}
.count{color:var(--text-faint);font-size:12px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--text-secondary);font-weight:600;font-size:12px;cursor:pointer;user-select:none;position:sticky;top:0;background:var(--surface-1);z-index:1}
th:hover{color:var(--text-primary)}th.sorted::after{content:" ↓"}th.sorted.asc::after{content:" ↑"}
tbody tr:hover td{background:var(--surface-2)}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.zero{color:var(--text-faint)}
.path{word-break:break-all}.dir{color:var(--text-faint)}
.scroll{max-height:560px;overflow:auto;border:1px solid var(--line);border-radius:10px}
.tree{padding:6px 4px}.tree ul{list-style:none;padding-left:22px;margin:0;border-left:1px solid var(--line);margin-left:8px}
.tree>ul{padding-left:0;border-left:0;margin-left:0}
.tree li{margin:0}.tree summary{cursor:pointer;list-style:none;padding:3px 6px;border-radius:6px;display:flex;align-items:center;gap:8px}
.tree summary::-webkit-details-marker{display:none}
.tree summary::before{content:"▸";color:var(--text-faint);width:10px;font-size:11px;transition:transform .12s}
.tree details[open]>summary::before{transform:rotate(90deg)}
.tree summary:hover{background:var(--surface-2)}
.tree li.leaf{display:flex;gap:8px;align-items:baseline;padding:2px 6px 2px 24px}
.tree .n{min-width:30px;text-align:right;color:var(--text-secondary);font-variant-numeric:tabular-nums;font-size:12px}
.bar{display:inline-block;width:64px;height:6px;border-radius:3px;background:var(--surface-2);overflow:hidden;flex:none}
.bar i{display:block;height:100%;background:var(--accent);border-radius:3px}
.fn.named{font-weight:600}.fn.anon{color:var(--text-secondary)}
.mod{font-size:11px;color:var(--text-faint);border:1px solid var(--line);border-radius:999px;padding:0 7px;white-space:nowrap}
.chain{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 6px;min-width:0}
.sep{color:var(--text-faint)}
.kinds{margin-left:auto;display:flex;gap:4px;flex-wrap:wrap;justify-content:flex-end}
.kchip,.kind{font-size:11px;border-radius:999px;padding:0 7px;white-space:nowrap;color:var(--text-secondary);background:var(--surface-2)}
.kchip::before,.kind::before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;margin-right:5px;vertical-align:1px;background:var(--c)}
.k-open{--c:var(--series-1)}.k-lookup{--c:var(--series-2)}.k-read{--c:var(--series-3)}.k-write{--c:var(--series-8)}.k-close{--c:var(--text-faint)}
.grid2{display:grid;grid-template-columns:1fr;gap:20px}
.mix{display:flex;height:8px;border-radius:4px;overflow:hidden;min-width:90px;gap:2px}
.mix i{display:block;height:100%}
.note{color:var(--text-faint);font-size:12px;margin-top:10px}
footer{color:var(--text-faint);font-size:12px;margin-top:28px}

/* shared by the run, hang and trace pages */
.tgroup{border:1px solid var(--line);border-radius:10px;margin:0 0 8px;background:var(--surface-1)}
.tgroup summary{cursor:pointer;list-style:none;padding:9px 12px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.tgroup summary::-webkit-details-marker{display:none}
.tgroup[open] summary{border-bottom:1px solid var(--line)}
.tbody{padding:10px 14px 12px}.fnline{min-width:0;word-break:break-all}
.viz-root a:not(nav a){color:var(--accent);text-decoration:none}.viz-root a:not(nav a):hover{text-decoration:underline}
.viz-root{--good:#0aac23;--warning:#fbb315;--critical:#dc3c3d}
.verdict{display:inline-flex;align-items:center;gap:8px;font-weight:700;font-size:13px;letter-spacing:.04em;
 padding:4px 12px;border-radius:999px;border:1px solid var(--line);background:var(--surface-1)}
.verdict .dot{width:9px;height:9px;border-radius:50%}
.ok-dot{background:var(--good)}.bad-dot{background:var(--critical)}.warn-dot{background:var(--warning)}
.steps{list-style:none;margin:0;padding:0}
.steps li{display:flex;gap:10px;align-items:baseline;padding:6px 0;border-bottom:1px solid var(--line)}
.steps li:last-child{border-bottom:0}
.mark{flex:none;width:20px;height:20px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;
 font-size:12px;font-weight:700;color:#fff;transform:translateY(3px)}
.mark.ok{background:var(--good)}.mark.bad{background:var(--critical)}
.steps .name{font-weight:600}.steps .detail{color:var(--text-secondary)}
.gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px;margin-top:12px}
.gallery figure{margin:0}.gallery img{width:100%;border-radius:8px;border:1px solid var(--line);display:block}
.gallery figcaption{font-size:12px;color:var(--text-secondary);margin-top:4px}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px;font-size:13px}
.kv dt{color:var(--text-secondary)}.kv dd{margin:0;font-variant-numeric:tabular-nums}
pre.log{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:12px;line-height:1.45;margin:0;padding:12px;
 white-space:pre-wrap;word-break:break-all;background:var(--surface-2);border-radius:10px;max-height:420px;overflow:auto}
.stack{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:12.5px;margin:6px 0 0;padding-left:0;list-style:none}
.stack li{padding:1px 0}.stack .i{display:inline-block;width:28px;color:var(--text-faint)}
.pill{font-size:11px;border-radius:999px;padding:1px 8px;background:var(--surface-2);color:var(--text-secondary);
 border:1px solid var(--line);white-space:nowrap}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:20px}
.bars{display:flex;align-items:flex-end;gap:1px;height:56px;margin:10px 0 2px}
.bars i{flex:1;background:var(--accent);opacity:.6;border-radius:2px 2px 0 0;min-height:1px}
.axis{display:flex;justify-content:space-between;color:var(--text-faint);font-size:11px}
'''

esc = html.escape

# Content\<16 hex digits>\ is a profile's folder (all zeros is the shared one): the ID can name a
# person's gamer profile, so pages can hide it
_PROFILE = re.compile(r"(?i)(Content(?:\\\\|\\|/))(?!0{16})([0-9A-F]{16})")


def mask_profiles(text: str) -> str:
    """replace profile IDs in Content\\<id> paths (raw, JSON-escaped or slash) with PROFILE"""
    return _PROFILE.sub(lambda m: m.group(1) + "PROFILE", text)


def tiles(items: Iterable[Tuple[object, str]]) -> str:
    """summary tiles: (value, label) pairs; a label may start with a CSS color and a '|'"""
    out = []
    for v, k in items:
        sw = ""
        if "|" in k:
            color, k = k.split("|", 1)
            sw = f'<i class="sw" style="background:{color}"></i>'
        out.append(f'<div class="tile"><b>{esc(str(v))}</b><span>{sw}{esc(k)}</span></div>')
    return '<div class="tiles">' + "".join(out) + "</div>"


def card(title: str, body: str, lede: str = "", id_: str = "") -> str:
    i = f' id="{id_}"' if id_ else ""
    l = f'<p class="lede">{esc(lede)}</p>' if lede else ""
    return f'<section class="card"{i}><h2>{esc(title)}</h2>{l}{body}</section>'


def page(title: str, eyebrow: str, sub: str, body: str, nav: Optional[List[Tuple[str, str]]] = None,
         script: str = "", footer: str = "", extra_css: str = "") -> str:
    """a whole page: header, sticky section links, the body (cards), an optional script"""
    links = "".join(f'<a href="#{esc(i)}">{esc(t)}</a>' for i, t in (nav or []))
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{esc(title)}</title><style>{BASE_CSS}{extra_css}</style></head>'
            f'<body><div class="viz-root"><div class="wrap"><header>'
            f'<div class="eyebrow">{esc(eyebrow)}</div><h1>{esc(title)}</h1><p class="sub">{esc(sub)}</p>'
            f'</header>' + (f"<nav>{links}</nav>" if links else "") + body
            + (f'<footer>{esc(footer)}</footer>' if footer else "")
            + '<div id="tip"></div></div></div>'
            + (f"<script>{script}</script>" if script else "") + "</body></html>")
