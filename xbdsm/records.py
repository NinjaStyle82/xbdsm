"""session records: one folder per session with every xbdsm command run while it was open (its
output, exit code, how long it took, the files it made), the builds it deployed, and a page.

A record starts with the session (session start, or smoke/test opening one) and ends with it.
`main` wraps every command: it keeps a copy of what the command prints and, when a record is
open before or after the command, adds an entry. Nothing here talks to the console.

    ~/.xbdsm/sessions/20261225-201812/
        record.json      the session and its commands
        output/003.txt   what command 3 printed
        files/...        copies of small files a command wrote outside ~/.xbdsm (captures, pages)
        repeat.ps1       the commands, to read or run again
        index.html       the page (report PATH works on the folder too)
"""
import hashlib
import io
import json
import os
import shlex
import shutil
import sys
import time
from typing import Dict, List, Optional

RECORD = "record.json"
MAX_OUTPUT = 2 * 1024 * 1024          # per command; longer output keeps its start and end
MAX_COPY = 8 * 1024 * 1024            # files outside the state folder bigger than this are linked
SKIP_IN_REPEAT = {"session", "status"}  # repeat.ps1 lists these as comments

_touched: Optional[str] = None        # a record begun or finished during this process


def sessions_dir(state_dir: str) -> str:
    return os.path.join(state_dir, "sessions")


def _write(folder: str, rec: Dict):
    tmp = os.path.join(folder, RECORD + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(rec, fh, indent=2)
    os.replace(tmp, os.path.join(folder, RECORD))


def load(folder: str) -> Dict:
    with open(os.path.join(folder, RECORD), encoding="utf-8") as fh:
        return json.load(fh)


def begin(state_dir: str, note: str) -> str:
    """a new record folder for a session that is starting; returns its path"""
    global _touched
    base = os.path.join(sessions_dir(state_dir), time.strftime("%Y%m%d-%H%M%S"))
    folder, i = base, 1
    while os.path.exists(folder):
        i += 1
        folder = f"{base}-{i}"
    os.makedirs(os.path.join(folder, "output"))
    _write(folder, {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "note": note, "ended": None,
                    "end": None, "commands": []})
    _touched = folder
    return folder


def finish(folder: Optional[str], how: str):
    """the session ended: 'restored' (session end), 'kept' (session keep) or a failure note"""
    global _touched
    if not folder or not os.path.exists(os.path.join(folder, RECORD)):
        return
    rec = load(folder)
    rec["ended"], rec["end"] = time.strftime("%Y-%m-%d %H:%M:%S"), how
    _write(folder, rec)
    _touched = folder


def touched() -> Optional[str]:
    return _touched


def reset():
    global _touched
    _touched = None


class Tee(io.TextIOBase):
    """prints as usual and keeps a copy (capped) of what was printed"""

    def __init__(self, stream):
        self.stream, self.parts, self.size, self.dropped = stream, [], 0, 0

    def write(self, s):
        n = self.stream.write(s)
        if self.size < MAX_OUTPUT:
            self.parts.append(s)
            self.size += len(s)
        else:
            self.dropped += len(s)
            self.parts = self.parts[:1] + self.parts[-200:] if len(self.parts) > 400 else self.parts
        return n

    def flush(self):
        self.stream.flush()

    @property
    def encoding(self):
        return getattr(self.stream, "encoding", "utf-8")

    def isatty(self):
        return self.stream.isatty()

    def fileno(self):
        return self.stream.fileno()

    def text(self) -> str:
        t = "".join(self.parts)
        return t + (f"\n[{self.dropped} more characters not kept]\n" if self.dropped else "")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def new_files(state_dir: str, argv: List[str], since: float) -> List[str]:
    """what a command made: new or changed entries in the runs folder, and any path named on its
    command line that was written since it started"""
    since -= 2                                   # file times can trail the clock a little
    out = []
    runs = os.path.join(state_dir, "runs")
    if os.path.isdir(runs):
        for n in sorted(os.listdir(runs)):
            p = os.path.join(runs, n)
            try:
                if os.path.getmtime(p) >= since:
                    out.append(p)
            except OSError:
                pass
    for tok in argv:
        for cand in (tok, tok.split("=", 1)[-1]):
            if cand.startswith("-") or not cand or len(cand) > 260:
                continue
            p = os.path.abspath(os.path.expanduser(cand))
            try:
                if os.path.exists(p) and os.path.getmtime(p) >= since and p not in out:
                    out.append(p)
                    base = os.path.splitext(p)[0]
                    for ext in (".html",):           # the page a capture got next to it
                        if os.path.exists(base + ext) and os.path.getmtime(base + ext) >= since \
                                and base + ext not in out:
                            out.append(base + ext)
            except (OSError, ValueError):
                pass
    return out


def _rel(path: str, folder: str) -> str:
    try:
        return os.path.relpath(path, folder).replace("\\", "/")
    except ValueError:                           # another drive
        return os.path.abspath(path).replace("\\", "/")


def _keep_file(folder: str, state_dir: str, path: str) -> Dict:
    """an entry for a file a command made: under the state folder it is linked where it is;
    elsewhere small files are copied into the record (the original may be moved later)"""
    ent = {"path": path, "kind": "folder" if os.path.isdir(path) else "file"}
    st = os.path.abspath(state_dir)
    if os.path.abspath(path).startswith(st + os.sep) or os.path.isdir(path):
        ent["link"] = _rel(path, folder)
        return ent
    size = os.path.getsize(path)
    ent["size"] = size
    if size <= MAX_COPY:
        dest_dir = os.path.join(folder, "files")
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, os.path.basename(path))
        i = 1
        while os.path.exists(dest):
            i += 1
            root, ext = os.path.splitext(os.path.basename(path))
            dest = os.path.join(dest_dir, f"{root}-{i}{ext}")
        shutil.copy2(path, dest)
        ent["link"] = _rel(dest, folder)
    else:
        ent["link"] = None
    return ent


def build_of(argv: List[str]) -> Optional[str]:
    """the plugin file a deploy/test command puts on the console"""
    if len(argv) >= 2 and argv[0] in ("deploy", "test"):
        p = next((t for t in argv[1:] if not t.startswith("-")), None)
        return p
    return None


def add_command(folder: str, state_dir: str, argv: List[str], started: float, code,
                output: str, error: str = "") -> Dict:
    """one command's entry; writes its output, copies its files, updates the page"""
    rec = load(folder)
    n = len(rec["commands"]) + 1
    out_rel = f"output/{n:03d}.txt"
    with open(os.path.join(folder, out_rel), "w", encoding="utf-8") as fh:
        fh.write(output)
    ent = {"n": n, "argv": argv, "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
           "seconds": round(time.time() - started, 1), "code": code, "output": out_rel,
           "lines": output.count("\n"), "files": []}
    if error:
        ent["error"] = error
    prev = {f["path"]: f.get("mtime", 0) for c in rec["commands"][-1:] for f in c.get("files", [])}
    for p in new_files(state_dir, argv, started):
        try:
            if p in prev and os.path.getmtime(p) <= prev[p]:
                continue                         # the last command's, unchanged since
            ent["files"].append(dict(_keep_file(folder, state_dir, p), mtime=os.path.getmtime(p)))
        except OSError:
            pass
    b = build_of(argv)
    if b and os.path.isfile(b):
        ent["build"] = {"name": os.path.basename(b), "path": os.path.abspath(b), "sha256": _sha256(b)}
    rec["commands"].append(ent)
    _write(folder, rec)
    write_repeat(folder, rec)
    try:
        from .report_session import write_report
        write_report(folder)
    except Exception as e:                       # noqa: BLE001  never fail a command over its page
        print(f"(session page not written: {e})", file=sys.__stderr__)
    return ent


def write_repeat(folder: str, rec: Dict):
    lines = [f"# xbdsm session {os.path.basename(folder)}: {rec.get('note') or 'no note'}",
             f"# started {rec['started']}" + (f", ended {rec['ended']} ({rec['end']})" if rec.get("ended") else ""),
             "# Read before running: these are the commands as they were run. A session start/end",
             "# is listed as a comment; run them yourself around the rest.", ""]
    for c in rec["commands"]:
        cmd = "python -m xbdsm " + " ".join(shlex.quote(a) for a in c["argv"])
        skip = not c["argv"] or c["argv"][0] in SKIP_IN_REPEAT
        res = "ok" if c["code"] == 0 else f"exit {c['code']}"
        lines.append(f"{'# ' if skip else ''}{cmd}    # {c['started'][11:]} {res}")
    with open(os.path.join(folder, "repeat.ps1"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def current(state_dir: str) -> Optional[str]:
    """the open session's record folder, if any"""
    p = os.path.join(state_dir, "session.json")
    try:
        with open(p, encoding="utf-8") as fh:
            r = json.load(fh).get("record")
    except (OSError, ValueError):
        return None
    return r if r and os.path.exists(os.path.join(r, RECORD)) else None


def all_records(state_dir: str) -> List[str]:
    d = sessions_dir(state_dir)
    if not os.path.isdir(d):
        return []
    return [os.path.join(d, n) for n in sorted(os.listdir(d), reverse=True)
            if os.path.exists(os.path.join(d, n, RECORD))]


def find(state_dir: str, name: Optional[str]) -> Optional[str]:
    """a record by folder name (or its start), the open one, else the latest"""
    recs = all_records(state_dir)
    if name:
        if os.path.exists(os.path.join(name, RECORD)):
            return name
        return next((r for r in recs if os.path.basename(r).startswith(name)), None)
    return current(state_dir) or (recs[0] if recs else None)
