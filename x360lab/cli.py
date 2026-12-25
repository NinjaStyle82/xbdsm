"""x360lab: modding and testing toolkit for a PeerPressure Xbox 360.

Normal state first: `known-good save` records the setup that plays fine. Changes to plugins
or pploader.ini happen inside a session, and `session end` puts that setup back and checks it.
"""
import argparse
import os
import re
import sys
import time

from . import games as games_mod
from . import god
from .config import load
from .console import Console, ConsoleUnavailable, crc32_file
from .deploy import Deployer, check_plugin_file
from .safety import Refused, Safety
from .xex import Xex

LOG_NAME = "AnyLink360.log"
LOG_INTEREST = re.compile(r"gip|guitar|error|fail|plugin|bind|xinput|warn", re.I)


def _progress(prefix):
    last = [0.0]
    start = time.time()

    def p(done, total=None):
        now = time.time()
        if now - last[0] < 1 and (total is None or done < total):
            return
        last[0] = now
        rate = done / max(now - start, 1e-3) / 1e6
        if total:
            print(f"\r{prefix} {done / 1e9:.2f}/{total / 1e9:.2f} GB  {rate:.1f} MB/s   ", end="", flush=True)
        else:
            print(f"\r{prefix} {done / 1e6:.1f} MB  {rate:.1f} MB/s   ", end="", flush=True)
    return p


def cmd_status(a, con, s):
    print("console:", con.ping().strip().splitlines()[0])
    sess = s.session()
    print("session:", f"OPEN since {sess['started']} ({sess['note']})" if sess else "none")
    man = s.manifest()
    if not man:
        print("known-good: not saved yet  ->  x360lab known-good save")
        return 1
    diffs = s.compare()
    if diffs:
        print("known-good: console DIFFERS:")
        for d in diffs:
            print("  " + d)
        print("  -> x360lab session end  (or x360lab restore) puts the normal setup back")
        return 1
    print(f"known-good: matches (saved {man['saved']}). Ready to play.")
    return 0


def cmd_known_good(a, con, s):
    if a.action == "save":
        man = s.save_known_good(a.note or "")
        for p, i in man["files"].items():
            print(f"  {i['crc']}  {i['size']:>9}  {p}")
        print(f"saved known-good state ({len(man['files'])} files) in {s.dir}")
    elif a.action == "show":
        man = s.manifest()
        if not man:
            print("none saved")
            return 1
        print(f"saved {man['saved']}  {man['note']}")
        for p, i in man["files"].items():
            print(f"  {i['crc']}  {i['size']:>9}  {p}")
    else:
        diffs = s.compare()
        print("\n".join(diffs) if diffs else "console matches known-good")
        return 1 if diffs else 0


def cmd_session(a, con, s):
    if a.action == "start":
        st = s.start_session(a.note or "", force=a.force)
        print(f"session started {st['started']}. Plugin changes allowed; `x360lab session end` restores.")
    elif a.action == "end":
        diffs = s.end_session()
        if diffs:
            print("NOT back to normal:\n  " + "\n  ".join(diffs))
            return 1
        print("known-good setup restored and verified. Reboot the console if a plugin changed; "
              "then it's ready to play.")
    else:
        sess = s.session()
        print(f"open since {sess['started']} ({sess['note']})" if sess else "no session open")


def cmd_restore(a, con, s):
    diffs = s.restore()
    print("\n".join(diffs) if diffs else "known-good setup restored and verified")
    return 1 if diffs else 0


def cmd_recovery_usb(a, con, s):
    folder = a.folder
    if not os.path.isdir(folder):
        raise SystemExit(f"{folder}: not a folder (give the USB stick's drive, e.g. E:\\)")
    dst = os.path.join(folder, "pploader.ini")
    if os.path.exists(dst) and not a.overwrite:
        raise SystemExit(f"{dst} exists; pass --overwrite")
    with open(dst, "wb") as fh:
        fh.write(s.recovery_ini())
    print(f"wrote {dst}: the known-good plugin list. PPLoader reads a USB pploader.ini before the "
          "hard drive's, so booting with this stick in loads only known-good plugins.")


def cmd_deploy(a, con, s):
    Deployer(con, s).deploy(a.file, a.target, a.note or "", unchecked=a.unchecked)


def cmd_rollback(a, con, s):
    s.require_session("rolling back a plugin")
    Deployer(con, s).rollback(a.target)


def cmd_builds(a, con, s):
    d = Deployer(con, s)
    for e in d.history():
        print(f"{e['time']}  {e['crc']}  {e['target']}  {e['file']}  {e['note']}")
    print("stored in", d.dir)


def cmd_check(a, con, s):
    probs = check_plugin_file(a.file)
    print("\n".join(probs) if probs else f"{a.file}: hashes ok, loadable")
    return 1 if probs else 0


def cmd_patch(a, con, s):
    from .patches import ALL
    if a.list:
        for n, m in ALL.items():
            print(f"{n}: {m.DESCRIPTION}  defaults {m.DEFAULTS}")
        return
    if not (a.name and a.input and a.output):
        raise SystemExit("usage: x360lab patch NAME IN.xex OUT.xex [--set key=value]")
    m = ALL[a.name]
    opts = dict(m.DEFAULTS)
    for kv in a.set or []:
        k, _, v = kv.partition("=")
        if k not in opts:
            raise SystemExit(f"{a.name} has no option {k}; options {list(opts)}")
        opts[k] = v.lower() in ("1", "true", "yes") if isinstance(opts[k], bool) else int(v, 0)
    x = Xex.load(a.input)
    info = m.apply(x, **opts)
    x.save(a.output)
    print(f"{a.output}: {info}, CRC32 {crc32_file(a.output):08X}, hashes re-signed")


def cmd_log(a, con, s):
    remote = con.cfg.anylink_dir + "/" + LOG_NAME
    local = os.path.join(con.cfg.state_dir, "logs", time.strftime("%Y%m%d-%H%M%S_") + LOG_NAME)
    con.download(remote, local)
    with open(local, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    if a.grep:
        pat = re.compile(a.grep, re.I)
        lines = [l for l in lines if pat.search(l)]
    elif not a.all:
        lines = [l for l in lines if LOG_INTEREST.search(l)]
    for l in lines[-a.lines:]:
        print(l)
    print(f"-- {local}", file=sys.stderr)


def cmd_ls(a, con, s):
    for e in con.listdir(a.path):
        print(f"{'d' if e.is_dir else '-'} {e.size:>12}  {e.when:>12}  {e.name}")


def cmd_pull(a, con, s):
    dst = a.dest or os.path.basename(a.path.rstrip("/"))
    con.download(a.path, dst, _progress("pull"))
    print(f"\n{dst}: CRC32 {crc32_file(dst):08X} (console {con.crc(a.path):08X})")


def cmd_push(a, con, s):
    from .safety import _under, norm
    if norm(a.path).lower() == norm(con.cfg.pploader_ini).lower() or (
            _under(a.path, con.cfg.plugin_dir) and not _under(a.path, con.cfg.backup_dir)):
        s.require_session("changing plugins or pploader.ini")
    crc =con.upload(a.file, a.path, verify=True, resume=a.resume, progress=_progress("push"))
    print(f"\n{a.path}: verified, CRC32 {crc:08X}")


def cmd_games(a, con, s):
    if a.action == "list":
        for g in games_mod.installed(con):
            print(f"{g.where:8} {g.folder:42} {g.name or '(not in Aurora)':38} {g.kind}")
    elif a.action == "verify":
        g = games_mod.find(con, a.game)
        if g.kind != "GOD":
            raise SystemExit(f"{g.folder} is {g.kind}; only GOD packages carry a hash tree")
        print(f"checking {g.name or g.folder} on the console (streams the whole game)")
        r = god.verify_remote(con, g.folder, on_error=lambda m: print("\n  " + m),
                              progress=_progress("  read"))
        print("\n" + r.summary())
        return 0 if r.ok else 1
    elif a.action == "verify-local":
        r = god.verify_local(a.game, on_error=print)
        print(r.summary())
        return 0 if r.ok else 1
    elif a.action == "delete":
        g = games_mod.find(con, a.game)
        want = g.name or g.folder.rsplit("/", 1)[1]
        print(f"about to delete {g.folder}\n  game: {want}\n  kind: {g.kind}")
        typed = a.confirm if a.confirm is not None else input(f"type the game's name ({want}) to delete: ")
        games_mod.delete(con, g, typed)


def main(argv=None):
    p = argparse.ArgumentParser(prog="x360lab", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="is the console reachable, and in its normal playable setup?")
    k = sub.add_parser("known-good", help="record / show / compare the normal playable setup")
    k.add_argument("action", choices=["save", "show", "diff"])
    k.add_argument("--note")
    se = sub.add_parser("session", help="start or end a modding session")
    se.add_argument("action", choices=["start", "end", "status"])
    se.add_argument("--note")
    se.add_argument("--force", action="store_true", help="start even if the console differs from known-good")
    sub.add_parser("restore", help="put the known-good setup back now")
    r = sub.add_parser("recovery-usb", help="write the known-good pploader.ini to a USB stick")
    r.add_argument("folder")
    r.add_argument("--overwrite", action="store_true")

    d = sub.add_parser("deploy", help="put a plugin build on the console (session only)")
    d.add_argument("file")
    d.add_argument("--target", help="console path (default: the AnyLink plugin pploader.ini loads)")
    d.add_argument("--note")
    d.add_argument("--unchecked", action="store_true", help="allow a format whose hashes can't be checked")
    rb = sub.add_parser("rollback", help="put back the previously deployed build (session only)")
    rb.add_argument("--target")
    sub.add_parser("builds", help="every build deployed, kept locally")
    c = sub.add_parser("check", help="would the console load this plugin file?")
    c.add_argument("file")
    pa = sub.add_parser("patch", help="apply a named binary patch to an XEX")
    pa.add_argument("name", nargs="?")
    pa.add_argument("input", nargs="?")
    pa.add_argument("output", nargs="?")
    pa.add_argument("--set", action="append", metavar="KEY=VALUE")
    pa.add_argument("--list", action="store_true")

    lg = sub.add_parser("log", help="pull the AnyLink log and show the interesting lines")
    lg.add_argument("-n", "--lines", type=int, default=60)
    lg.add_argument("--grep")
    lg.add_argument("--all", action="store_true")
    ls = sub.add_parser("ls")
    ls.add_argument("path")
    pl = sub.add_parser("pull")
    pl.add_argument("path")
    pl.add_argument("dest", nargs="?")
    pu = sub.add_parser("push", help="upload with verification (allowed folders only)")
    pu.add_argument("file")
    pu.add_argument("path")
    pu.add_argument("--resume", action="store_true")

    g = sub.add_parser("games", help="list / verify / delete installed games")
    g.add_argument("action", choices=["list", "verify", "verify-local", "delete"])
    g.add_argument("game", nargs="?", help="folder, title id or part of the name")
    g.add_argument("--confirm", help="the game's name, to delete without a prompt")

    a = p.parse_args(argv)
    if a.cmd == "games" and a.action != "list" and not a.game:
        p.error("games " + a.action + " needs a game")
    handlers = {
        "status": cmd_status, "known-good": cmd_known_good, "session": cmd_session,
        "restore": cmd_restore, "recovery-usb": cmd_recovery_usb, "deploy": cmd_deploy,
        "rollback": cmd_rollback, "builds": cmd_builds, "check": cmd_check, "patch": cmd_patch,
        "log": cmd_log, "ls": cmd_ls, "pull": cmd_pull, "push": cmd_push, "games": cmd_games,
    }
    offline = a.cmd in ("check", "patch") or (a.cmd == "games" and a.action == "verify-local")
    try:
        if offline:
            return handlers[a.cmd](a, None, None) or 0
        with Console(load()) as con:
            return handlers[a.cmd](a, con, Safety(con)) or 0
    except Refused as e:
        print("refused:", e, file=sys.stderr)
        return 2
    except ConsoleUnavailable as e:
        print(e, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
