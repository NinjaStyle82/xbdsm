"""xbdsm: modding and testing toolkit for a PeerPressure Xbox 360.

Normal state first: `known-good save` records the setup that plays fine. Changes to plugins
or pploader.ini happen inside a session, and `session end` puts that setup back and checks it.
"""
import argparse
import ftplib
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
from .xbdm import XbdmError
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
    from .console import storage_warnings
    try:
        for w in storage_warnings(con.site("STORAGEINFO")):
            print("storage: LOW SPACE", w)
    except Exception:
        pass                                    # older Aurora: no STORAGEINFO
    sess = s.session()
    print("session:", f"OPEN since {sess['started']} ({sess['note']})" if sess else "none")
    man = s.manifest()
    if not man:
        print("known-good: not saved yet  ->  xbdsm known-good save")
        return 1
    diffs = s.compare()
    if diffs:
        print("known-good: console DIFFERS:")
        for d in diffs:
            print("  " + d)
        print("  -> xbdsm session end  (or xbdsm restore) puts the normal setup back")
        return 1
    print(f"known-good: matches (saved {man['saved']}). Ready to play.")
    usb = s.usb_status()
    if usb:
        print(f"recovery USB stick ({con.cfg.recovery_usb}): {usb}"
              + ("" if usb == "current" else "  -> xbdsm recovery-usb " + con.cfg.recovery_usb + " --overwrite"))
    return 0


def cmd_known_good(a, con, s):
    if a.action == "save":
        man = s.save_known_good(a.note or "")
        for p, i in man["files"].items():
            print(f"  {i['crc']}  {i['size']:>9}  {p}")
        print(f"saved known-good state ({len(man['files'])} files) in {s.dir}")
    elif a.action == "list":
        for n, man in s.saved_states():
            mark = "*" if n == "known-good" else " "
            print(f"{mark} {n:28} saved {man['saved']}  {man.get('note', '')}")
            for p in man["files"]:
                print(f"      {p}")
    elif a.action == "use":
        if not a.name:
            raise SystemExit("known-good use NAME (from known-good list)")
        s.use_saved(a.name)
        print(f"{a.name} is the known-good again. Apply it: xbdsm restore, then xbdsm reboot")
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


def cmd_session_records(a):
    """session list / show: the records in ~/.xbdsm/sessions (no console needed)"""
    from . import records
    state = load().state_dir
    if a.action == "list":
        recs = records.all_records(state)
        if not recs:
            print("no session records yet (they start with the next session)")
        for r in recs:
            rec = records.load(r)
            bad = sum(1 for c in rec["commands"] if c.get("code") not in (0, None))
            end = rec.get("end") or "still open"
            print(f"{os.path.basename(r)}  {len(rec['commands']):>3} commands"
                  f"{f', {bad} failed' if bad else ''}  {end}  {rec.get('note') or ''}")
        return 0
    folder = records.find(state, a.name)
    if not folder:
        print(f"no session record {a.name or ''}".rstrip())
        return 1
    from .report_session import write_report
    print(f"session record: {folder}\npage: {write_report(folder)}")
    return 0


def cmd_session(a, con, s):
    if a.action == "keep":
        man = s.keep_session(a.note or "kept from session")
        print(f"session closed; the console's current setup ({len(man['files'])} files) is now the "
              "known-good. The previous one is kept: xbdsm known-good list")
        return
    if a.action == "start":
        st = s.start_session(a.note or "", force=a.force)
        print(f"session started {st['started']}. Plugin changes allowed; `xbdsm session end` restores.")
        if st.get("debug_added"):
            print(f"debug monitor added for this session ({con.cfg.debug_plugin}); it loads on the "
                  "next reboot" + ("" if a.reboot else " (xbdsm reboot, or pass --reboot)"))
            if a.reboot:
                do_reboot(con)
    elif a.action == "end":
        diffs = s.end_session()
        if diffs:
            print("NOT back to normal:\n  " + "\n  ".join(diffs))
            return 1
        if a.reboot:
            do_reboot(con)
            print("known-good setup restored, verified and loaded. Ready to play.")
        else:
            print("known-good setup restored and verified. Reboot the console (xbdsm reboot) "
                  "so it's loaded; then it's ready to play.")
    else:
        sess = s.session()
        print(f"open since {sess['started']} ({sess['note']})" if sess else "no session open")
        if sess and sess.get("record"):
            print(f"record: {sess['record']} (index.html, updated after every command)")


def cmd_saves(a, con, s):
    from . import saves
    if a.action == "backup":
        saves.backup(con, a.note or "manual")
    elif a.action == "list":
        for n in saves.backups(con):
            m = saves.load_manifest(con, n)
            print(f"{n}  {len(m['files']):>3} files  {m.get('note', '')}")
    elif a.action == "diff":
        d = saves.changes(con)
        print("\n".join(d) if d else "saves match the latest backup")


def cmd_restore(a, con, s):
    diffs = s.restore()
    print("\n".join(diffs) if diffs else "known-good setup restored and verified")
    return 1 if diffs else 0


def cmd_iso_extract(a, con, s):
    from . import xiso
    dst = a.out or os.path.splitext(a.file)[0]
    try:
        with xiso.Xiso(a.file) as x:
            def prog(done, total):
                print(f"\r  {done / 2**20:8.0f} / {total / 2**20:.0f} MB", end="", flush=True)
            n = x.extract(dst, prog)
    except (xiso.XisoError, OSError) as e:
        print(f"{a.file}: {e}")
        return 1
    print(f"\n{n} files in {dst}; `xbdsm games install-folder \"{dst}\" NAME` copies it to the console")
    return 0


def cmd_xex_decrypt(a, con, s):
    from . import xex
    try:
        with open(a.file, "rb") as fh:
            out, key = xex.decrypt(fh.read())
    except ImportError:
        print("xex-decrypt needs pycryptodome: pip install pycryptodome")
        return 1
    except ValueError as e:
        print(f"{a.file}: {e}")
        return 1
    dst = a.out or os.path.splitext(a.file)[0] + "-decrypted.xex"
    with open(dst, "wb") as fh:
        fh.write(out)
    print(f"{key} key; hashes verified; wrote {dst} (unencrypted)")
    return 0


def cmd_xex_patch(a, con, s):
    from . import xexpatch
    try:
        patch = xexpatch.load(a.patch)
        print(f"{patch.get('name', a.patch)}" + (f": {patch['description']}" if patch.get("description") else ""))
        with open(a.file, "rb") as fh:
            out, log = xexpatch.apply(patch, fh.read())
    except ImportError:
        print("this XEX is encrypted; converting it needs pycryptodome: pip install pycryptodome")
        return 1
    except (ValueError, KeyError, OSError) as e:
        print(f"not patched: {e}")
        return 1
    for line in log:
        print("  " + line)
    dst = a.out or os.path.splitext(a.file)[0] + "-patched.xex"
    with open(dst, "wb") as fh:
        fh.write(out)
    print(f"hashes verified; wrote {dst}")
    return 0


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
    r = Deployer(con, s).deploy(a.file, a.target, a.note or "", unchecked=a.unchecked)
    if a.reboot and r.get("changed"):
        do_reboot(con)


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
        raise SystemExit("usage: xbdsm patch NAME IN.xex OUT.xex [--set key=value]")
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


def console_arg(p: str) -> str:
    """undo Git Bash's rewrite of /Hdd1/x into C:/Program Files/Git/Hdd1/x"""
    p = p.replace("\\", "/")
    m = re.match(r"^[A-Za-z]:/.*?/Git(?:/usr)?(/(?:Hdd\d*|Usb\w*|Flash|Game)\b.*)$", p, re.I)
    return m.group(1) if m else p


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


def cmd_plugins(a, con, s):
    if a.action == "list":
        slots = s.plugins()
        for k in sorted(slots, key=lambda k: int(k[6:])):
            print(f"{k} = {slots[k]}")
        return
    path = console_arg(a.path or "")
    new = s.edit_plugins(add=path) if a.action == "add" else s.edit_plugins(remove=path)
    print(new.replace("\r", ""))
    print("pploader.ini updated and verified. Reboot the console to apply.")


EXPORT_MODULES = {"xam": "xam.xex", "xboxkrnl": "xboxkrnl.exe", "kernel": "xboxkrnl.exe"}


def _trace_exports(x, t, con, module, what):
    """attach to the running game's import thunks for an export (ordinal or name)"""
    from .hook import export_address
    from .symbols import export_name, export_ordinal
    try:
        ordinal = int(what, 0)
    except ValueError:
        ordinal = export_ordinal(module, what)
        if ordinal is None:
            raise ValueError(f"{module} has no export named {what}")
    name = (export_name(module, ordinal) or (f"{module.split('.')[0]}#{ordinal}",))[0]
    cache = os.path.join(con.cfg.state_dir, "cache")
    try:
        target = export_address(x, module, ordinal, cache)
    except Exception:                       # e.g. the kernel file can't be read over xbdm
        from .symbols import system_symbols
        k = system_symbols(x, module, cache)
        target = k.address_of(name) if k else None
        if target is None:
            raise ValueError(f"can't find {name} in {module}")
    thunks = t.find_thunks(target, name=name)
    for th in thunks:
        t.attach(th, name=name)
    return thunks


def cmd_trace_kernel(a, con):
    """remote trace --kernel [--after] [--launch GAME]: tracepoints set in Aurora in modules that
    stay loaded (ring in kernel pool), so they see a launch from its start. Inside the kernel only
    the Nt* file functions' entries, or with --after the return points in functions the user
    agreed to (trace.KERNEL_AFTER_OK)"""
    import json as _json
    from . import kalloc, trace
    from .symbols import all_symbols
    from .xbdm import Xbdm, XbdmError
    cache = os.path.join(con.cfg.state_dir, "cache")
    specs = []
    for spec in a.arg.split(","):
        spec = spec.strip()
        if spec.startswith("@"):
            with open(spec[1:], encoding="utf-8") as fh:
                specs += [l.split()[0] for l in fh if l.strip() and not l.startswith("#")]
        elif spec:
            specs.append(spec)
    path = g = None
    if a.launch:
        g = games_mod.find(con, a.launch)
        path = games_mod.launch_path(con, g)
    x = Xbdm(con.cfg.host, timeout=20)
    x.connect()
    save = open(a.save, "w", encoding="utf-8") if a.save else None
    try:
        if a.launch and x.running_title() is not None:
            print("a game is running: `xbdsm remote quit` first")
            return 1
        syms = None if a.no_symbols else all_symbols(x, cache)
        kmod = next((m for m in x.modules() if m.get("name", "").lower() == "xboxkrnl.exe"), {})
        kts = f"{int(kmod.get('timestamp', '0'), 0):08X}"
        size = 0x8000
        block = (kalloc.allocate(x, size, cache), size)
        with trace.Tracer(x, symbols=syms, entries=256, persistent=True, block=block,
                          stack=a.stack) as t:
            kb, ks = int(kmod.get("base", "0"), 0), int(kmod.get("size", "0"), 0)
            for spec in specs:
                addr = t.resolve(spec)
                if kb <= addr < kb + ks:
                    owner = trace.kernel_after_ok(kts, addr) if a.after else None
                    if a.after and owner is None:
                        print(f"{spec}: not in a kernel function agreed for --after "
                              f"(trace.KERNEL_AFTER_OK, kernel {kts})")
                        return 1
                    if not a.after and not trace.kernel_traceable(t.where(addr)):
                        print(f"{spec}: not safe to trace inside the kernel")
                        return 1
                t.attach(addr, name=f"{t.where(addr)}" if not a.after else
                         f"after {t.where(addr)}", after_call=a.after)
            print(f"{len(t.points)} tracepoints set (kernel {kts}); ring at {t.block:08X}", flush=True)
            if path:
                con.launch(path)
                con.close()
                print(f"launching {g.name or g.folder}...", flush=True)
            t0 = None
            try:
                for h in t.hits(seconds=a.seconds, interval=0.05):
                    t0 = h["tb"] if t0 is None else t0
                    ms = ((h["tb"] - t0) & 0xFFFFFFFF) / 50000.0
                    r3 = h["args"][0] & 0xFFFFFFFF
                    line = (f"{ms:10.1f} ms  {h['name']:<44} r3={r3:08X}"
                            + (f" {trace.status_name(r3)}" if a.after else ""))
                    print(line, flush=True)
                    if save:
                        rec = t.record(h, with_stack=a.stack)
                        rec["status"] = trace.status_name(r3) if a.after else None
                        save.write(_json.dumps(rec) + "\n")
            except KeyboardInterrupt:
                pass
            print("\n" + ", ".join(f"{p['name']}: {p['hits']}" for p in t.points.values() if p["hits"])
                  + (f"; {t.dropped} not read in time" if t.dropped else ""))
    except (trace.TraceError, XbdmError, ValueError) as e:
        print(f"trace: {e}")
        return 1
    finally:
        if save:
            save.close()
        x.close()
    print("tracepoints removed")
    return 0


def cmd_trace(a, con):
    """log calls to functions without stopping anything (Frida-style tracepoints)"""
    import json as _json
    from . import trace
    from .symbols import all_symbols, export_ordinal
    from .xbdm import Xbdm, XbdmError
    if a.arg and (a.kernel or a.after):
        return cmd_trace_kernel(a, con)
    if not a.arg:
        print("usage: remote trace WHAT[,WHAT...]  (a symbol name, 0x82001234, default.xex+0x1234,\n"
              "       xam:XamInputGetState, xboxkrnl:NtCreateFile, or an export number: xam:401)")
        return 2
    sreg = None
    if a.string:
        m = re.fullmatch(r"r(\d+)", a.string.strip().lower())
        if not m or not 3 <= int(m.group(1)) <= 10:
            print("--string takes the register holding the string's address: r3 .. r10")
            return 2
        sreg = int(m.group(1))
    x = _launch_and_wait(con, a.launch) if a.launch else Xbdm(con.cfg.host)
    if x is None:
        return 1
    with x:
        syms = None
        if not a.no_symbols:
            for attempt in range(8 if a.launch else 1):   # right after a launch the header may
                try:                                       # not be readable yet
                    syms = all_symbols(x, os.path.join(con.cfg.state_dir, "cache"))
                except (XbdmError, OSError, ValueError) as e:
                    print(f"symbols: not loaded ({e})")
                    break
                if syms.game is not None:
                    break
                time.sleep(0.5)
        if syms is not None and syms.game is not None:
            print(f"symbols: {syms.title_id} ({len(syms)} names, {os.path.basename(syms.path)})")
        with trace.Tracer(x, symbols=syms, stack=a.stack, capture=sreg is not None) as t:
            for spec in a.arg.split(","):
                spec = spec.strip()
                try:
                    pre, _, rest = spec.partition(":")
                    if rest and pre.lower() in EXPORT_MODULES:
                        if not _trace_exports(x, t, con, EXPORT_MODULES[pre.lower()], rest):
                            print(f"{spec}: the running game doesn't import it")
                        continue
                    try:
                        addr = t.resolve(spec)
                    except trace.TraceError:
                        # not a game symbol: maybe a kernel/xam export the game imports by name
                        mod = next((m for m in ("xam.xex", "xboxkrnl.exe")
                                    if export_ordinal(m, spec) is not None), None)
                        if mod is None:
                            raise
                        if not _trace_exports(x, t, con, mod, spec):
                            print(f"{spec}: the running game doesn't import it")
                        continue
                    t.attach(addr, name=spec,
                             capture=("mem", sreg, trace.CAPTURE - 4) if sreg is not None else None)
                except (trace.TraceError, XbdmError, ValueError) as e:
                    print(f"{spec}: {e}")
                    return 1
            for p in t.points.values():
                print(f"tracing {p['name']} at {trace.where(p['addr'], t.mods)} (routine at {p['stub']:08X})")
            print(f"ring at {t.block:08X}; Ctrl+C to stop (removes the tracepoints)")
            start_tb = None
            stacks_shown = set()
            save = open(a.save, "w", encoding="utf-8") if a.save else None
            try:
                for h in t.hits(seconds=a.seconds):
                    if save:
                        save.write(_json.dumps(t.record(h, with_stack=a.stack)) + "\n")
                    if a.json:
                        print(_json.dumps(h), flush=True)
                        continue
                    start_tb = h["tb"] if start_tb is None else start_tb
                    ms = ((h["tb"] - start_tb) & 0xFFFFFFFF) / 50000.0        # 50 MHz time base
                    args = " ".join(f"r{3 + i}={v:X}" for i, v in enumerate(h["args"][:a.args]))
                    text = ""
                    if sreg is not None and h.get("data"):
                        text = '  "' + trace.c_string(h["data"]) + '"'
                    print(f"{ms:10.1f} ms  {h['name']:<16} {args}{text}  from {h['caller']}", flush=True)
                    if a.stack and (h["id"], h["lr"]) not in stacks_shown:   # once per call site
                        stacks_shown.add((h["id"], h["lr"]))
                        frames = t.stack(h)
                        print(f"{'':13}stack of {h['name']}:")
                        print(f"{'':15}#0  {h['name']}")
                        for i, ret in enumerate(frames, 1):
                            print(f"{'':15}#{i:<2} {t.where(ret - 4):<40} {ret - 4:08X}", flush=True)
            except KeyboardInterrupt:
                pass
            finally:
                if save:
                    save.close()
            print("\n" + ", ".join(f"{p['name']}: {p['hits']} calls" for p in t.points.values())
                  + (f"; {t.dropped} not read in time (ring full)" if t.dropped else ""))
    print("tracepoints removed")
    if a.save and a.html:
        from . import report
        print(f"report: {report.auto(a.save, mask=a.mask_profiles)}")
    return 0


def _launch_and_wait(con, game):
    """start a game and return an open xbdm connection once it runs (None if it didn't start):
    one connection, checked every 2 s, as smoke does (quick new connections while a title loads
    froze this console)"""
    from . import games as games_mod
    from .xbdm import Xbdm
    g = games_mod.find(con, game)
    path = games_mod.launch_path(con, g)
    x = Xbdm(con.cfg.host, timeout=20)
    x.connect()
    try:
        if x.running_title() is not None:
            print("a game is running: `xbdsm remote quit` first")
            x.close()
            return None
        con.launch(path)
        con.close()
        t0 = time.time()
        while x_running(x) is None:
            if time.time() - t0 > 90:
                print("the game didn't start in 90 s")
                x.close()
                return None
            time.sleep(2)
    except BaseException:
        x.close()
        raise
    print(f"{g.name or g.folder} loaded after {time.time() - t0:.1f} s", flush=True)
    return x


def x_running(x):
    """the running game module, or None; on a dropped connection, reconnect once and say None"""
    from .xbdm import XbdmError
    try:
        return x.running_title()
    except (XbdmError, OSError):
        x.close()
        try:
            x.connect()
        except (XbdmError, OSError):
            pass
        return None


def cmd_files_kernel(a, con, calls):
    """remote files --kernel: hooks on the kernel's file functions, set in Aurora; with
    --launch the game is started after, so everything from its first instruction is seen"""
    import json as _json
    from . import files, trace
    from .symbols import all_symbols
    from .xbdm import Xbdm, XbdmError
    cache = os.path.join(con.cfg.state_dir, "cache")
    path = g = None
    if a.launch:
        g = games_mod.find(con, a.launch)
        path = games_mod.launch_path(con, g)
    out = open(a.arg, "w", encoding="utf-8") if a.arg else None
    x = Xbdm(con.cfg.host, timeout=20)
    x.connect()
    try:
        if a.launch and x.running_title() is not None:
            print("a game is running: `xbdsm remote quit` first")
            return 1
        syms = all_symbols(x, cache)
        block = None
        if not a.no_alloc:                         # a big ring from the kernel's allocator
            from . import kalloc
            size = 0x20000
            block = (kalloc.allocate(x, size, cache), size)
        with files.FileMonitor(x, symbols=syms, cache_dir=cache, calls=calls, entries=512,
                               kernel=True, block=block, stack=a.stack) as fm:
            fm.start()
            print(f"kernel hooks set: {', '.join(fm.attached)}; ring of {fm.t.entries} at "
                  f"{fm.t.block:08X}", flush=True)
            if path:
                con.launch(path)
                con.close()
                print(f"launching {g.name or g.folder}...", flush=True)
            t0 = None
            try:
                for ev in fm.events(seconds=a.seconds, interval=0.02):
                    t0 = ev["t"] if t0 is None else t0
                    if out:
                        out.write(_json.dumps(ev) + "\n")
                    if a.only and not ev["caller"].lower().startswith(a.only.lower()):
                        continue
                    if a.json:
                        print(_json.dumps(ev), flush=True)
                    elif not a.quiet and (ev["kind"] != "close" or a.closes):
                        print(files.format_event(ev, t0), flush=True)
            except KeyboardInterrupt:
                pass
            print()
            for line in files.format_summary(fm.files):
                print(line)
            if fm.dropped:
                print(f"{fm.dropped} calls not read in time (ring full)")
    except trace.TraceError as e:
        print(f"files: {e}")
        return 1
    finally:
        if out:
            out.close()
        x.close()
    print("kernel hooks removed")
    return 0


def cmd_files_report(a, con, s):
    """report / files-report: an HTML page from any saved capture, run or hang report"""
    from . import report
    try:
        out = report.auto(a.capture, a.out, a.title, mask=a.mask_profiles)
    except (ValueError, OSError) as e:
        print(f"report: {e}")
        return 1
    print(f"report: {out}")
    return 0


def html_report(a):
    """remote files --html: the page beside the capture"""
    if getattr(a, "html", False) and a.arg and os.path.exists(a.arg):
        from . import report
        print(f"report: {report.write_report(a.arg, mask=getattr(a, 'mask_profiles', False))}")


def cmd_files(a, con):
    """remote files: which files the game opens, reads, writes and looks for (Ctrl+C stops)"""
    import json as _json
    from . import files, trace
    from .symbols import all_symbols
    from .xbdm import Xbdm, XbdmError
    cache = os.path.join(con.cfg.state_dir, "cache")
    calls = [c for c in files.CALLS if a.writes or c != "NtWriteFile"]
    if a.opens_only:
        calls = [c for c in calls if files.CALLS[c][0] in ("open", "stat", "close")]
    if a.kernel:                                   # everyone closes handles: only if asked
        # reads are hooked too since the ring moved to kernel pool: a launch with NtReadFile
        # hooked once stopped while the ring sat in spare section space (checked 2026-12-27),
        # so with --no-alloc (spare space again) reads stay off
        if a.no_alloc:
            calls = [c for c in calls if files.CALLS[c][0] in ("open", "stat", "close")]
            print("--kernel --no-alloc: opens and lookups only (reads hooked with the ring in "
                  "spare space stopped a launch once)")
        # NtClose is always hooked (printed only with --closes): without it a handle the kernel
        # reuses keeps the old file's path (seen: the dashboard's reads named as the last game's)
        rc = cmd_files_kernel(a, con, calls)
        html_report(a)
        return rc
    x = None
    pre_block = None
    if a.launch:                                   # start it and attach as soon as it loads
        from . import games as games_mod
        g = games_mod.find(con, a.launch)
        path = games_mod.launch_path(con, g)
        # one connection, checked every 2 s like smoke does: opening new xbdm connections
        # quickly while a title loads froze this console (2026-12-25)
        x = Xbdm(con.cfg.host, timeout=20)
        x.connect()
        try:
            if x.running_title() is not None:
                print("a game is running: `xbdsm remote quit` first")
                x.close()
                return 1
            if not a.no_alloc:                     # in Aurora, before the launch: system pool
                from . import kalloc               # survives it, and setup after load stays short
                try:
                    at = kalloc.allocate(x, 0x20000, cache)
                    x.write_memory(at, bytes(0x20000))   # cleared now, not while the game loads
                    pre_block = (at, 0x20000, True)
                except (trace.TraceError, XbdmError) as e:
                    print(f"no system pool ({e}); the ring goes in the game's spare space")
            con.launch(path)
            con.close()
            t_launch = time.time()
            while x_running(x) is None:
                if time.time() - t_launch > 90:
                    print("the game didn't start in 90 s")
                    x.close()
                    return 1
                time.sleep(2)
        except BaseException:
            x.close()
            raise
        print(f"{g.name or g.folder} loaded after {time.time() - t_launch:.1f} s", flush=True)
    out = open(a.arg, "w", encoding="utf-8") if a.arg else None
    t_setup = time.time()
    if x is None:
        x = Xbdm(con.cfg.host)
        x.connect()
    with x:                                        # the launch's connection, kept: no new one now
        if x.running_title() is None:
            print("no game running (start one first, or use --launch GAME)")
            return 1
        syms = None
        for attempt in range(8):                   # right after a launch the header may not
            try:                                   # be readable yet: a few tries, same connection
                syms = all_symbols(x, cache)
            except (XbdmError, OSError, ValueError) as e:
                print(f"symbols: not loaded ({e})")
                break
            if syms.game is not None or not a.launch:
                break
            time.sleep(0.5)
        if syms is not None and syms.game is not None:
            print(f"symbols: {syms.title_id} ({len(syms)} names)", flush=True)
        block = pre_block
        if block is None and not a.no_alloc and not a.launch:   # the ring in system pool, as --kernel does:
            from . import kalloc                   # the game's spare space held only 8 calls
            try:                                   # with stacks (GH3 launch, 2026-12-25)
                block = (kalloc.allocate(x, 0x20000, cache), 0x20000)
            except (trace.TraceError, XbdmError) as e:
                print(f"no system pool ({e}); the ring goes in the game's spare space")
        try:
            with files.FileMonitor(x, symbols=syms, cache_dir=cache, calls=calls, entries=512,
                                   block=block, stack=a.stack) as fm:
                got = fm.start()
                print("watching " + ", ".join(f"{k} ({v})" for k, v in got.items() if v)
                      + f" after {time.time() - t_setup:.1f} s setup; ring of {fm.t.entries}; "
                      "Ctrl+C to stop", flush=True)
                t0 = None
                try:
                    for ev in fm.events(seconds=a.seconds):
                        t0 = ev["t"] if t0 is None else t0
                        if out:
                            out.write(_json.dumps({k: v for k, v in ev.items()}) + "\n")
                        if a.json:
                            print(_json.dumps(ev), flush=True)
                        elif not a.quiet and (ev["kind"] != "close" or a.closes):
                            print(files.format_event(ev, t0), flush=True)
                except KeyboardInterrupt:
                    pass
                print()
                for line in files.format_summary(fm.files):
                    print(line)
                if fm.dropped:
                    print(f"{fm.dropped} calls not read in time (ring full)")
        except trace.TraceError as e:
            print(f"files: {e}")
            return 1
        finally:
            if out:
                out.close()
    print("tracepoints removed")
    html_report(a)
    return 0


def cmd_remote_log(a, con):
    """remote log: stream console events until Ctrl+C or --seconds"""
    from . import notify
    lvl = {"verbose": 0, "debug": 1, "info": 2, "error": 3}[a.level]
    out = open(a.arg, "a", encoding="utf-8") if a.arg else None
    st = notify.Stream(con.cfg.host)
    crashes = 0
    try:
        for ev in st.events(seconds=a.seconds):
            line = notify.format_event(ev)
            crashes += ev["kind"] in notify.SERIOUS
            if out:
                out.write((notify.to_json(ev) if a.json else line) + "\n")
                out.flush()
            if notify.level(line) >= lvl:
                print(notify.to_json(ev) if a.json else line, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        st.close()
        if out:
            out.close()
    return 1 if crashes else 0


def cmd_remote(a, con, s):
    from .xbdm import Xbdm
    if a.action == "log":
        return cmd_remote_log(a, con)
    if a.action == "trace":
        return cmd_trace(a, con)
    if a.action == "files":
        return cmd_files(a, con)
    if a.action == "gdb":
        from . import gdbstub
        if a.bind not in ("127.0.0.1", "localhost"):
            print(f"warning: listening on {a.bind}: anyone who can reach this PC can read and write "
                  "the console's memory while it runs")
        try:
            prof = os.path.join(con.cfg.state_dir, "r2-xbox360.profile")
            with open(prof, "w", newline="\n") as f:
                f.write(gdbstub.r2_profile())
            gdbstub.serve(con.cfg.host, bind=a.bind, port=a.port or gdbstub.PORT, once=a.once,
                          profile_path=prof)
        except KeyboardInterrupt:
            pass
        return 0
    with Xbdm(con.cfg.host) as x:
        if a.action == "ping":
            print("debug monitor answers; console name:", x.name())
        elif a.action == "modules":
            for m in x.modules():
                print(f"{m.get('base', '?'):>10}  {m.get('size', '?'):>9}  {m.get('name', '?')}")
        elif a.action == "quit":
            x.to_dashboard()
            print("sent: quitting to Aurora (plugins stay loaded; use xbdsm reboot to reload them)")
        elif a.action == "peek":
            addr, n = (int(v, 0) for v in a.arg.split(":"))
            data = x.read_memory(addr, n)
            for i in range(0, len(data), 16):
                print(f"{addr + i:08X}  {data[i:i + 16].hex(' ')}")
        elif a.action == "screenshot":
            from .screenshot import from_xbdm
            out = a.arg or os.path.join(con.cfg.state_dir, "shots", time.strftime("%Y%m%d-%H%M%S.png"))
            os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
            with open(out, "wb") as fh:
                fh.write(from_xbdm(x.screenshot_raw()))
            print(out)
        elif a.action in ("hook", "record", "replay"):
            from .hook import Hook
            h = Hook(x, os.path.join(con.cfg.state_dir, "cache"))
            if a.action == "hook":
                step = a.arg or "status"
                if step == "install":
                    at = h.install()
                    print(f"input hook in RAM: XamInputGetState {at['entry']:08X} -> routine "
                          f"{at['cave']:08X}, block {at['block']:08X} (a reboot removes it)")
                elif step == "uninstall":
                    print("removed" if h.uninstall() else "not installed")
                else:
                    at = h.installed()
                    print(f"installed: block {at['block']:08X}" if at else "not installed")
                return 0
            if not h.installed():
                h.install()
                print("input hook installed (RAM only; a reboot removes it)")
            from . import replay as rp
            if not a.arg:
                raise SystemExit(f"usage: xbdsm remote {a.action} FILE.json")
            if a.action == "record":
                a.seconds = a.seconds or 30
                print(f"recording player {a.user + 1} for {a.seconds:.0f} s; play now")
                rec = rp.record(h, a.seconds, a.user, on_event=lambda e: print(
                    f"  {e['t']:7.2f}s  {rp.names(e['buttons']):20} LT {e['lt']:3} RT {e['rt']:3} "
                    f"LS {e['lx']},{e['ly']} RS {e['rx']},{e['ry']}"))
                rp.save(a.arg, rec)
                print(f"{len(rec['events'])} changes saved to {a.arg}")
            else:
                from .inject import Pad
                rec = rp.load(a.arg)
                pad = Pad(x, a.user, block=h.find()["block"])
                rp.replay(pad, rec, on_event=lambda e: print(f"  {e['t']:7.2f}s  {rp.names(e['buttons'])}"))
                print(f"played {len(rec['events'])} changes as player {a.user + 1}")
            return 0
        elif a.action in ("search", "poke"):
            from . import memsearch as ms
            path = os.path.join(con.cfg.state_dir, "search.json")
            if a.action == "poke":
                if not a.arg or a.value is None:
                    raise SystemExit("usage: xbdsm remote poke ADDR VALUE [--type u32]")
                addr = int(a.arg, 16) if not a.arg.lower().startswith("0x") else int(a.arg, 0)
                ms.poke(x, addr, a.type, ms.parse_value(a.type, a.value))
                print(f"{addr:08X} = {a.value} ({a.type}; RAM only, a reboot undoes it)")
                return 0
            step = a.arg or "list"
            if step == "start":
                if a.value is None:
                    raise SystemExit("usage: xbdsm remote search start VALUE [--type u32]")
                lo, hi = ms.DEFAULT_RANGE
                if a.range:
                    lo, hi = (int(v, 16) for v in a.range.split("-"))
                state = ms.start(x, ms.parse_value(a.type, a.value), a.type, lo, hi,
                                 progress=lambda d, t, n: print(f"\r  {d * 100 // max(t, 1)}%  "
                                                                f"{n} found", end="", flush=True))
                print()
            elif step == "next":
                if a.value is None:
                    raise SystemExit("usage: xbdsm remote search next VALUE|changed|unchanged|up|down")
                state = ms.load(path)
                how = a.value if a.value in ("changed", "unchanged", "up", "down") else "value"
                val = ms.parse_value(state["type"], a.value) if how == "value" else None
                state = ms.refine(x, state, how, val)
            elif step == "list":
                state = ms.load(path)
                state["candidates"] = ms.current(x, state["type"], list(state["candidates"]))
            else:
                raise SystemExit("search: start VALUE | next VALUE|changed|unchanged|up|down | list")
            ms.save(path, state)
            c = state["candidates"]
            print(f"{len(c)} candidates ({state['type']})")
            for addr in sorted(c)[:ms.LIST_MAX]:
                print(f"  {addr:08X}  {c[addr]}")
            return 0
        elif a.action == "expect":
            from . import screen
            if not a.arg:
                raise SystemExit("usage: xbdsm remote expect REFERENCE.png [--within N] "
                                 "[--region x,y,w,h] [--timeout S]")
            with open(a.arg, "rb") as fh:
                ref = screen.read_png(fh.read())
            ok, score, img = screen.wait_for(x, ref, a.within, screen.parse_region(a.region),
                                             a.timeout)
            out = os.path.join(con.cfg.state_dir, "shots", time.strftime("%Y%m%d-%H%M%S-expect.png"))
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "wb") as fh:
                fh.write(screen.write_png(img))
            print(f"{'match' if ok else 'NO MATCH'}: difference {score} (match at <= {a.within}); "
                  f"closest screen: {out}")
            return 0 if ok else 1
        elif a.action in ("press", "input-off"):
            from .inject import Pad
            block = None
            if a.hook:
                from .hook import Hook
                h = Hook(x, os.path.join(con.cfg.state_dir, "cache"))
                block = (h.installed() or h.install())["block"]
            pad = Pad(x, user=a.user, virtual=a.virtual, block=block)
            if not pad.installed():
                raise SystemExit("no input path: use --hook (xbdsm's RAM hook, any setup), or run "
                                 "the anylink-inject test build in a session")
            if a.action == "input-off":
                pad.off()
                print("input injection off")
            else:
                if a.virtual and not a.hook:
                    pad.plug_in()
                    time.sleep(2.5)                 # AnyLink binds it on its next pass
                before = pad.hits()
                pad.sequence((a.arg or "").split(","), ms=a.ms, gap_ms=a.gap)
                if a.keep and a.virtual:
                    pad.set()
                    print("virtual pad stays plugged in for ~20 s of polls; input-off unplugs it")
                else:
                    pad.off()
                print(f"done; the game polled the injected pad {pad.hits() - before} times")
        elif a.action == "fps":
            from . import perf
            secs = float(a.arg or 10)
            for name, fn in (("GPU fence (works without AnyLink)", perf.fence_fps),
                             ("AnyLink's swap hook (exact frame times)", perf.frame_times)):
                print(name)
                try:
                    for k, v in fn(x, secs).items():
                        print(f"  {k}: {v}")
                except XbdmError as e:
                    print(f"  unavailable: {e}")
        elif a.action == "dump-module":
            from . import symbols
            name = a.arg or "default.xex"
            stem = (a.title.upper() if a.title and name.lower() == "default.xex"
                    else time.strftime("%Y%m%d-%H%M%S-") + name.replace(".", "_"))
            out = a.value or os.path.join(con.cfg.state_dir, "dumps", stem + ".bin")
            os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
            meta = symbols.dump_module(
                x, name, out, os.path.join(con.cfg.state_dir, "cache", "export-tables.json"),
                progress=((lambda d, t: print(f"\r  {d * 100 // max(t, 1)}%", end="", flush=True))
                          if sys.stdout.isatty() else None),
                title=a.title)
            named = sum(1 for t in meta["imports"] if t["name"])
            print(f"\r{out}: {meta['size']:#x} bytes at {meta['base']:08X}, title {meta['title_id']}, "
                  f"{len(meta['sections'])} sections, {meta['functions']} .pdata functions, "
                  f"{len(meta['imports'])} import thunks ({named} named), "
                  f"{len(meta['import_slots'])} import slots")
            print(f"description: {os.path.splitext(out)[0]}.json  (load it in Ghidra: "
                  "ghidra/XbdsmLoadDump.java)")
        elif a.action == "report":
            from . import diag
            folder = a.arg or os.path.join(con.cfg.state_dir, "runs", time.strftime("%Y%m%d-%H%M%S-report"))
            out = diag.snapshot(x, folder, "remote report")
            with open(os.path.join(out, "report.txt"), encoding="utf-8") as fh:
                print(fh.read(), end="")
            print(f"saved in {out} (report.html to read in a browser)")
        elif a.action == "raw":
            print(x.cmd(a.arg))


def do_reboot(con, wait=True, timeout=300, log=print):
    from .boot import plugin_log_state, wait_reboot
    before = plugin_log_state(con)
    log("rebooting the console")
    t0 = time.time()
    con.reboot()
    if not wait:
        return
    secs, line = wait_reboot(con, before, t0, timeout)
    log(f"back in Aurora after {secs:.0f}s" + (f"; AnyLink loaded: {line.strip('= ')}" if line else ""))


def cmd_reboot(a, con, s):
    do_reboot(con, wait=not a.no_wait)


def cmd_aurora(a, con, s):
    if a.action == "restart":
        con.restart_aurora()
        time.sleep(8)
        print(f"Aurora restarting; FTP back after {8 + con.wait_ready(gone_first=False):.0f}s")
    elif a.action == "rescan":
        print(con.site("INITIATESCAN " + (a.arg or "Hdd1:\\Games")))
    elif a.action == "info":
        for c in ("REVISION", "MEMORYINFO", "STORAGEINFO"):
            print(con.site(c))
    elif a.action == "md5":
        print(con.md5(console_arg(a.arg)))
    elif a.action == "art":
        cmd_aurora_art(a, con)


def cmd_aurora_art(a, con):
    """replace a game's box art with an image file (needs numpy and Pillow)"""
    import sqlite3
    from PIL import Image
    from . import art
    from .safety import aurora_art_dir
    if not a.arg or not a.image:
        raise SystemExit("usage: xbdsm aurora art <game> <image file>")
    if re.fullmatch(r"[0-9A-Fa-f]{8}", a.arg):          # a title ID: also apps outside Games
        tid, name = a.arg.upper(), a.arg.upper()
    else:
        g = games_mod.find(con, console_arg(a.arg))
        tid, name = g.title_id, g.name
    games_mod.aurora_titles(con)                           # refreshes the local content.db copy
    db = sqlite3.connect(f"file:{os.path.join(con.cfg.state_dir, 'content.db')}?mode=ro", uri=True)
    rows = [r for r in db.execute("select Id, TitleId from ContentItems")
            if f"{r[1] & 0xFFFFFFFF:08X}" == tid]
    db.close()
    if not rows:
        raise SystemExit(f"{name}: not in Aurora's database; rescan first")
    folder = f"{aurora_art_dir(con.cfg)}/{tid}_{rows[0][0]:08X}"
    target = f"{folder}/GC{tid}.asset"
    data = art.box_asset(Image.open(a.image))
    keep = os.path.join(con.cfg.state_dir, "art-backup", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(keep, exist_ok=True)
    try:
        con.download(target, os.path.join(keep, f"GC{tid}.asset"))
        print(f"old art kept in {keep}")
    except ftplib.error_perm:
        pass
    local = os.path.join(keep, f"new-GC{tid}.asset")
    with open(local, "wb") as f:
        f.write(data)
    con.upload(local, target)
    print(f"{name}: box art written to {target}; `xbdsm aurora restart` shows it")


def cmd_launch(a, con, s):
    g = games_mod.find(con, console_arg(a.game))
    print(f"launching {g.name or g.folder}")
    games_mod.launch(con, g)
    print("sent. FTP is off while the game runs; `xbdsm remote quit` goes back to Aurora.")


def cmd_smoke(a, con, s):
    from .testrun import Tester
    run = Tester(con).smoke(a.games or None, a.seconds, end_after=not a.stay, refs=a.refs,
                            save_refs=a.save_refs, skip_intro=a.skip_intro)
    return 0 if run.ok else 1


def cmd_test(a, con, s):
    from .testrun import Tester
    r = Tester(con).run(a.build, game=a.game, play_seconds=a.seconds,
                        restore_on_fail=not a.keep_on_fail, end_after=a.end)
    return 0 if r.ok else 1


def cmd_guitar_check(a, con, s):
    from .inject import guitar_check, Pad
    from .xbdm import Xbdm
    with Xbdm(con.cfg.host, timeout=20) as x:
        if not Pad(x).installed():
            raise SystemExit("needs the anylink-inject test build running (in a session)")
        res = guitar_check(x, timeout=a.timeout)
    bad = [r for r in res if not r[1]]
    print(f"\n{len(res) - len(bad)}/{len(res)} controls arrived as a Guitar Hero guitar should send them")
    for r in bad:
        print(f"  FAIL {r[0]}: {r[2]}")
    return 1 if bad else 0


def cmd_symbols(a, con, s):
    """offline: build / check / list / look up symbol files (the bundled database by default)"""
    import collections
    import json as _json
    from . import symbols
    if a.action == "list":
        for t in symbols.bundled_titles():
            db = symbols.load_symbols(symbols.symbols_path(t))
            print(f"{t}  {db.get('module_timestamp') or '':8}  {len(db['functions']):6} names  "
                  f"{db.get('game') or ''}  ({symbols.symbols_path(t)})")
        return
    if not a.dump:
        raise SystemExit(f"symbols {a.action}: give " +
                         ("a dump's .bin" if a.action == "build" else "a title ID or a symbol file"))
    if a.action == "name":
        path = symbols.symbols_path(a.dump) if not os.path.exists(a.dump) else a.dump
        if not path or not a.what or not a.newname or not a.note:
            raise SystemExit("symbols name TITLE ADDRESS NAME --note \"what showed it\"")
        db = symbols.load_symbols(path)
        table = symbols.cached_functions(os.path.join(load().state_dir, "cache"),
                                         db.get("module", "default.xex"), db.get("module_timestamp", ""))
        size = next((f.get("size") for f in table if int(f["address"], 16) == int(a.what, 16)), None)
        try:
            e = symbols.add_name(db, int(a.what, 16), a.newname, a.source, a.confidence, a.note,
                                 size=size, force=a.force)
        except ValueError as err:
            raise SystemExit(f"not named: {err}")
        symbols.save_symbols(db, path)
        print(f"{e['address']}  {e['name']}  [{e['source']}, {e['confidence']}]  -> {path}")
        return
    if a.action == "from-capture":
        if not a.what:
            raise SystemExit("symbols from-capture CAPTURE TITLE")
        path = symbols.symbols_path(a.what)
        if not path:
            raise SystemExit(f"no symbol file for {a.what}")
        db = symbols.load_symbols(path)
        state = load().state_dir
        table = symbols.cached_functions(os.path.join(state, "cache"), db.get("module", "default.xex"),
                                         db.get("module_timestamp", ""))
        if not table:
            raise SystemExit(f"no function table cached for {db.get('module')} "
                             f"{db.get('module_timestamp')}: capture once with the game running first")
        with open(a.dump, encoding="utf-8") as fh:
            events = [_json.loads(l) for l in fh if l.strip()]
        rows = symbols.unnamed_callers(events, db, table)
        names = {int(f["address"], 16): f["name"] for f in db["functions"]}
        for r in rows:
            label = f"{r['name']} [{r['source']}]" if r["name"] and r["source"] != "pdata" else "(unnamed)"
            calls = ", ".join(f"{k} x{v}" for k, v in r["calls"].items())
            sites = ", ".join(f"+0x{o:X}" for o in sorted(r["sites"]))
            parents = ", ".join(f"{names.get(p) or f'FUN_{p:08x}'} x{n}" for p, n in
                                sorted(r["parents"].items(), key=lambda kv: -kv[1])[:3])
            print(f"{r['address']:08X}  {label}\n    calls {calls} (at {sites})"
                  + (f"\n    called from {parents}" if parents else "")
                  + (f"\n    paths {', '.join(sorted(r['paths'])[:3])}"
                     + (f" (+{len(r['paths']) - 3} more)" if len(r['paths']) > 3 else "") if r["paths"] else ""))
        return
    if a.action == "lookup":
        sy = symbols.Symbols.for_title(a.dump)
        if not sy:
            raise SystemExit(f"no symbols for {a.dump} (symbols list shows what there is)")
        if not a.what:
            raise SystemExit("symbols lookup TITLE NAME|ADDRESS")
        for w in a.what.split(","):
            if re.fullmatch(r"(0x)?[0-9A-Fa-f]{8}", w):
                hit = sy.lookup(int(w, 16))
                print(f"{int(w, 16):08X}  " + (f"{sy.name_at(int(w, 16))}  [{hit[0]['source']}, "
                                               f"{hit[0]['confidence']}]" if hit else "(no name)"))
            else:
                ad = sy.address_of(w)
                e = sy.entry(w.split("+")[0])
                print(f"{w}  " + (f"{ad:08X}  [{e['source']}, {e['confidence']}] {e.get('note', '')}"
                                  if ad is not None else "(not found)"))
        return
    if a.action == "build":
        with open(a.dump, "rb") as fh:
            image = fh.read()
        with open(os.path.splitext(a.dump)[0] + ".json", encoding="utf-8") as fh:
            meta = _json.load(fh)
        db = symbols.build_symbols(image, meta, a.game)
        out = a.out or os.path.join(symbols.SYMBOLS_DIR, f"{meta.get('title_id') or 'unknown'}.json")
        if os.path.exists(out):
            old = symbols.load_symbols(out)
            db = symbols.merge_symbols(old, db)
            symbols.add_sizes(db, image, meta)
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        symbols.save_symbols(db, out)
        print(f"{out}: {len(db['functions'])} functions")
        a.dump = out
    path = a.dump if os.path.exists(a.dump) else symbols.symbols_path(a.dump)
    if not path:
        raise SystemExit(f"{a.dump}: no such file or title in the symbol database")
    db = symbols.load_symbols(path)
    c = collections.Counter((f["source"], f["confidence"]) for f in db["functions"])
    hashed = sum(1 for f in db["functions"] if f.get("fid"))
    print(f"{db.get('game') or ''} {db.get('title_id')} {db.get('module')} "
          f"{db.get('module_timestamp')}: {len(db['functions'])} functions, {hashed} with FID hashes")
    for (src, conf), n in sorted(c.items(), key=lambda kv: symbols.SOURCES.index(kv[0][0])):
        print(f"  {n:6}  {src} ({conf})")


def cmd_games(a, con, s):
    if a.action == "list":
        for g in games_mod.installed(con):
            print(f"{g.where:8} {g.folder:42} {g.name or '(not in Aurora)':38} {g.kind}")
    elif a.action == "content":
        rows = games_mod.installed_content(con)
        if a.game:
            k = a.game.lower()
            rows = [r for r in rows if k in r["name"].lower() or k == r["title_id"].lower()]
        for r in sorted(rows, key=lambda r: (r["name"] or "~", r["title_id"], r["type"], r["drive"])):
            size = f"{r['bytes'] / 1e6:.1f} MB" if r["bytes"] else ""
            print(f"{r['title_id']}  {(r['name'] or '(system/unknown)')[:30]:30} {r['type']:28} "
                  f"{r['items']:>3} item(s) {size:>9}  {r['drive']}, {r['owner']}")
        if not any(r["type"] in ("DLC", "title update") or r["drive"] == "Aurora" for r in rows):
            print("no DLC or title updates installed")
    elif a.action == "verify":
        g = games_mod.find(con, console_arg(a.game))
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
    elif a.action == "install-dlc":
        from . import dlc
        try:
            items = dlc.plan([a.game] + (a.more or []), con.cfg.content_dir)
        except (dlc.NotDlc, OSError) as e:
            raise SystemExit(str(e))
        if not items:
            raise SystemExit("no DLC packages found")
        have = {g.title_id for g in games_mod.installed(con) if g.title_id}
        names = games_mod.aurora_titles(con)
        for it in items:
            game = names.get(it["title_id"], "game not in Aurora")
            note = "" if it["title_id"] in have else "  (that game isn't installed)"
            print(f"{it['title_id']} {game}: {it['name'] or os.path.basename(it['path'])}{note}")
        n = dlc.install(con, items, log=lambda m: print("\n" + m.strip()), progress=_progress("  upload"))
        print(f"{n} package(s) copied; Aurora shows them after a rescan "
              f"(xbdsm aurora rescan); the game finds them on its next start")
    elif a.action == "install-folder":
        if not a.game:
            raise SystemExit("games install-folder FOLDER [NAME]: a folder with default.xex at its top")
        try:
            dest = games_mod.install_folder(con, a.game, (a.more or [None])[0],
                                            progress=_progress("  upload"))
        except ValueError as e:
            raise SystemExit(str(e))
        print(f"copied to {dest}; launch it with xbdsm launch \"{dest.rsplit('/', 1)[1]}\"")
    elif a.action == "delete":
        g = games_mod.find(con, console_arg(a.game))
        want = g.name or g.folder.rsplit("/", 1)[1]
        print(f"about to delete {g.folder}\n  game: {want}\n  kind: {g.kind}")
        typed = a.confirm if a.confirm is not None else input(f"type the game's name ({want}) to delete: ")
        games_mod.delete(con, g, typed)


def main(argv=None):
    p = argparse.ArgumentParser(prog="xbdsm", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="is the console reachable, and in its normal playable setup?")
    k = sub.add_parser("known-good", help="record / show / compare the normal playable setup")
    k.add_argument("action", choices=["save", "show", "diff", "list", "use"])
    k.add_argument("name", nargs="?", help="use: a name from known-good list")
    k.add_argument("--note")
    se = sub.add_parser("session", help="start or end a modding session")
    se.add_argument("action", choices=["start", "end", "keep", "status", "list", "show"],
                    help="list: earlier sessions' records; show [NAME]: a record's page "
                    "(default: the open or latest session)")
    se.add_argument("name", nargs="?", help="show: a record folder name, or its start (20261225-20)")
    se.add_argument("--note")
    se.add_argument("--reboot", action="store_true", help="session start/end: reboot and wait afterwards")
    se.add_argument("--force", action="store_true", help="start even if the console differs from known-good")
    sub.add_parser("restore", help="put the known-good setup back now")
    ie = sub.add_parser("iso-extract", help="extract an Xbox / Xbox 360 disc image (XDVDFS) to a folder")
    ie.add_argument("file")
    ie.add_argument("out", nargs="?", help="default: the ISO's name without .iso")
    xd = sub.add_parser("xex-decrypt", help="write an unencrypted copy of an XEX (devkit or retail key; "
                        "for dev-encrypted homebrew PeerPressure refuses; LZX comes out basic-compressed)")
    xd.add_argument("file")
    xd.add_argument("out", nargs="?", help="default: FILE-decrypted.xex")
    xp = sub.add_parser("xex-patch", help="apply a patch file (JSON; finds its own patch points) to an XEX; "
                        "encrypted / LZX files are converted first")
    xp.add_argument("patch")
    xp.add_argument("file")
    xp.add_argument("out", nargs="?", help="default: FILE-patched.xex")
    r = sub.add_parser("recovery-usb", help="write the known-good pploader.ini to a USB stick")
    r.add_argument("folder")
    r.add_argument("--overwrite", action="store_true")

    d = sub.add_parser("deploy", help="put a plugin build on the console (session only)")
    d.add_argument("file")
    d.add_argument("--target", help="console path (default: the AnyLink plugin pploader.ini loads)")
    d.add_argument("--note")
    d.add_argument("--reboot", action="store_true", help="reboot and wait for Aurora afterwards")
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

    g = sub.add_parser("games", help="list / content (saves, DLC, updates) / verify / delete installed games; install-dlc; "
                       "install-folder (homebrew or an extracted game from this PC)")
    g.add_argument("action", choices=["list", "content", "verify", "verify-local", "delete",
                                      "install-dlc", "install-folder"])
    g.add_argument("game", nargs="?", help="folder, title id or part of the name; "
                   "install-dlc: package files or folders on this PC")
    g.add_argument("more", nargs="*", help="install-dlc: more files or folders; install-folder: "
                   "the folder's name on the console (default: the local folder's name)")
    g.add_argument("--confirm", help="the game's name, to delete without a prompt")

    t = sub.add_parser("smoke", help="launch every installed game (or the named ones): started, "
                       "screenshots, frame rate, log errors; then the normal setup back")
    t.add_argument("games", nargs="*", help="names (default: all installed)")
    t.add_argument("--seconds", type=int, default=20, help="per game, after it starts")
    t.add_argument("--stay", action="store_true", help="keep the session open afterwards")
    t.add_argument("--refs", help="folder of reference screens (<game>.png): each game's later "
                   "screenshot must match its reference")
    t.add_argument("--save-refs", help="save each game's later screenshot here as its reference")
    t.add_argument("--skip-intro", action="store_true",
                   help="press START (RAM hook) past intro movies to a still title screen; "
                   "references saved this way skip the intro again in later --refs runs")
    t = sub.add_parser("test", help="deploy a build, reboot, check it loaded, optionally run a game")
    t.add_argument("build")
    t.add_argument("--game", help="launch this game after boot (folder, title id or name)")
    t.add_argument("--seconds", type=int, default=20, help="how long to let the game run")
    t.add_argument("--end", action="store_true", help="restore the normal setup even on PASS")
    t.add_argument("--keep-on-fail", action="store_true", help="leave a failing build on the console")
    sv = sub.add_parser("saves", help="read-only backups of profiles and game saves")
    sv.add_argument("action", choices=["backup", "list", "diff"])
    sv.add_argument("--note")
    gc = sub.add_parser("guitar-check", help="walk through every guitar control and check what the console gets")
    gc.add_argument("--timeout", type=float, default=60, help="seconds to wait for each control")
    rbt = sub.add_parser("reboot", help="reboot the console and wait until it's back in Aurora")
    rbt.add_argument("--no-wait", action="store_true")
    au = sub.add_parser("aurora", help="Aurora: restart / rescan / info / md5 / art")
    au.add_argument("action", choices=["restart", "rescan", "info", "md5", "art"])
    au.add_argument("arg", nargs="?", help="rescan: folder; md5: file; art: game")
    au.add_argument("image", nargs="?", help="art: image file for the game's box art")
    la = sub.add_parser("launch", help="start a game (by folder, title id or name)")
    la.add_argument("game")
    pg = sub.add_parser("plugins", help="list / add / remove plugins in pploader.ini (session only)")
    pg.add_argument("action", choices=["list", "add", "remove"])
    pg.add_argument("path", nargs="?", help="console path, e.g. /Hdd1/PeerPressure/xbdm.xex")
    sy = sub.add_parser("symbols", help="symbol databases for Ghidra: build one from a "
                        "`remote dump-module` dump, or check / summarize one (offline)")
    sy.add_argument("action", choices=["build", "check", "list", "lookup", "name", "from-capture"],
                    help="name TITLE ADDRESS NAME: add or upgrade a name; from-capture CAPTURE "
                    "TITLE: the functions in a remote files capture that call the kernel's file "
                    "functions themselves, named or not")
    sy.add_argument("dump", nargs="?", help="build: the dump's .bin (its .json beside it); "
                    "check: a title ID or a symbol file; lookup: a title ID")
    sy.add_argument("what", nargs="?", help="lookup: names or addresses, comma-separated "
                    "(CFunc_LoadPak, 82252EA0, SioDevice_Update+0x10)")
    sy.add_argument("--out", help="build: symbol file (default the bundled database, "
                    "xbdsm/data/symbols/<TITLEID>.json; merged if it exists, labels already there win)")
    sy.add_argument("--game", help="build: the game's name, for the file")
    sy.add_argument("newname", nargs="?", help="name: the function's new name")
    sy.add_argument("--note", help="name: what showed it (kept in the file; required)")
    sy.add_argument("--source", default="confirmed-live", help="name: how it was found "
                    "(default confirmed-live: checked on the console)")
    sy.add_argument("--confidence", default="high", help="name: certain, high, medium or low")
    sy.add_argument("--force", action="store_true", help="name: replace a name from a stronger source")
    for cmd in ("report", "files-report"):
        fr = sub.add_parser(cmd, help="an HTML page from a saved capture (remote files, remote "
                            "trace --save), a test or smoke run folder, or a hang report folder; "
                            "no console needed" if cmd == "report" else "the same as report")
        fr.add_argument("capture", metavar="PATH", help="a .jsonl capture, or a folder with report.json")
        fr.add_argument("-o", "--out", help="the page to write (default: beside the source)")
        fr.add_argument("--title")
        fr.add_argument("--mask-profiles", action="store_true",
                        help="hide profile IDs in Content\\<id> paths (before sharing a page)")
    rm = sub.add_parser("remote", help="talk to the debug monitor (xbdm)")
    rm.add_argument("action", choices=["ping", "modules", "quit", "peek", "poke", "screenshot", "expect",
                                         "search", "hook", "record", "replay", "press",
                                         "input-off", "fps", "log", "gdb", "trace", "files", "dump-module", "report", "raw"])
    rm.add_argument("arg", nargs="?", help="peek: ADDR:LEN; dump-module: module name (default default.xex); report: folder; files: save events (JSON lines) here; screenshot: output .png; press: right,right,a,wait:2000,green+down, sticks/triggers ls=0:32767@2000 rs=X:Y rt=255 (@MS: hold); raw: command")
    rm.add_argument("--user", type=int, default=0, help="press: player index 0..3")
    rm.add_argument("--hook", action="store_true",
                    help="press: use xbdsm's RAM input hook (any setup; installs it if needed)")
    rm.add_argument("--seconds", type=float, default=None,
                    help="record: how long (default 30); log: stop after this long")
    rm.add_argument("--level", choices=["verbose", "debug", "info", "error"], default="debug",
                    help="log: verbose adds thread starts and ends")
    rm.add_argument("--json", action="store_true", help="log: one JSON object per event")
    rm.add_argument("--bind", default="127.0.0.1",
                    help="gdb: address to listen on (default this PC only; WSL may need 0.0.0.0)")
    rm.add_argument("--port", type=int, default=None, help="gdb: TCP port (default 2159)")
    rm.add_argument("--once", action="store_true", help="gdb: exit after one GDB session")
    rm.add_argument("--args", type=int, default=4, help="trace: arguments to show (r3..)")
    rm.add_argument("--writes", action="store_true", help="files: also watch writes")
    rm.add_argument("--kernel", action="store_true",
                    help="files: hook the kernel's file functions (every caller; with --launch, from the game's "
                    "first instruction); trace: set the tracepoints in Aurora where they survive a launch "
                    "(with --launch GAME), kernel addresses allowed as described for --after")
    rm.add_argument("--save", metavar="FILE",
                    help="trace: also save every call as JSON lines (a report source)")
    rm.add_argument("--mask-profiles", action="store_true",
                    help="--html: hide profile IDs in Content\\<id> paths")
    rm.add_argument("--html", action="store_true",
                    help="files: also write the capture as an HTML page beside it (files-report)")
    rm.add_argument("--no-alloc", action="store_true",
                    help="remote files: no ring from system pool, only spare space (few slots)")
    rm.add_argument("--only", metavar="MODULE", help="files --kernel: show only calls from this module (default.xex: the game)")
    rm.add_argument("--after", action="store_true", help="trace: each address is the instruction "
                    "right after a call; shows r3, what the call returned (an NTSTATUS for kernel "
                    "code). Inside the kernel only in functions agreed in trace.KERNEL_AFTER_OK")
    rm.add_argument("--string", metavar="REG", help="trace: show the text this register points "
                    "to at each call (r3 for a function taking a path first)")
    rm.add_argument("--launch", metavar="GAME", help="files, trace: start this game and watch from the moment it loads")
    rm.add_argument("--opens-only", action="store_true", help="files: opens and lookups, no reads")
    rm.add_argument("--closes", action="store_true", help="files: also print closes")
    rm.add_argument("--quiet", action="store_true", help="files: only the summary at the end")
    rm.add_argument("--stack", action="store_true",
                    help="trace: show the call stack (once per call site), named from the symbol file; "
                         "the routine copies up to 6 return addresses at the call")
    rm.add_argument("--no-symbols", action="store_true",
                    help="trace: don't use the game's symbol file (raw addresses only)")
    rm.add_argument("--virtual", action="store_true",
                    help="press: plug in a virtual controller instead of riding on a real one")
    rm.add_argument("--keep", action="store_true", help="press --virtual: leave it plugged in")
    rm.add_argument("--ms", type=int, default=120, help="press: hold time")
    rm.add_argument("--gap", type=int, default=400, help="press: time between presses")
    rm.add_argument("value", nargs="?", help="search start/next, poke: the value; "
                    "dump-module: output .bin (default ~/.xbdsm/dumps/)")
    rm.add_argument("--type", default="u32", choices=["u8", "u16", "u32", "s32", "f32"],
                    help="search/poke: value type (big-endian)")
    rm.add_argument("--range", help="search start: LO-HI hex addresses (default 40000000-90000000)")
    rm.add_argument("--within", type=float, default=15.0,
                    help="expect: largest difference that counts as a match (0-255)")
    rm.add_argument("--region", help="expect: compare only x,y,w,h of the reference")
    rm.add_argument("--timeout", type=float, default=30, help="expect: seconds to keep looking")
    rm.add_argument("--title", help="dump-module: the game's title ID, for the description "
                    "(xbdm doesn't say it for GOD games)")

    a = p.parse_args(argv)
    if a.cmd == "plugins" and a.action != "list" and not a.path:
        p.error("plugins " + a.action + " needs a path")
    for attr in ("path", "target"):
        if getattr(a, attr, None):
            setattr(a, attr, console_arg(getattr(a, attr)))
    if a.cmd == "games" and a.action not in ("list", "content") and not a.game:
        p.error("games " + a.action + " needs a game")
    handlers = {
        "status": cmd_status, "known-good": cmd_known_good, "session": cmd_session,
        "restore": cmd_restore, "recovery-usb": cmd_recovery_usb, "deploy": cmd_deploy,
        "rollback": cmd_rollback, "builds": cmd_builds, "check": cmd_check, "patch": cmd_patch,
        "log": cmd_log, "plugins": cmd_plugins, "reboot": cmd_reboot, "aurora": cmd_aurora,
        "launch": cmd_launch, "test": cmd_test, "smoke": cmd_smoke, "guitar-check": cmd_guitar_check, "saves": cmd_saves, "remote": cmd_remote, "symbols": cmd_symbols, "ls": cmd_ls, "pull": cmd_pull, "push": cmd_push, "games": cmd_games,
        "xex-decrypt": cmd_xex_decrypt, "xex-patch": cmd_xex_patch, "iso-extract": cmd_iso_extract,
    }
    handlers["files-report"] = handlers["report"] = cmd_files_report
    offline = a.cmd in ("check", "patch", "symbols", "files-report", "report", "xex-decrypt", "xex-patch", "iso-extract") or (a.cmd == "games" and a.action == "verify-local")
    return _recorded(argv if argv is not None else sys.argv[1:], a, handlers, offline)


def _recorded(argv, a, handlers, offline):
    """run the command; while a session is open (before or after it), add it to the session's
    record with what it printed (records.py)"""
    from . import records
    try:
        state = load().state_dir
    except (SystemExit, OSError, ValueError):
        state = None
    before = records.current(state) if state else None
    records.reset()
    started = time.time()
    out, err = records.Tee(sys.stdout), records.Tee(sys.stderr)
    old = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    code, error = None, ""
    try:
        code = _run(a, handlers, offline)
        return code
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
        error = "" if isinstance(e.code, int) or e.code is None else str(e.code)
        raise
    except KeyboardInterrupt:
        code, error = 130, "stopped (Ctrl+C)"
        raise
    except Exception as e:                         # noqa: BLE001  recorded, then raised as before
        import traceback
        code, error = 1, f"{type(e).__name__}: {e}"
        err.parts.append(traceback.format_exc())   # the record keeps where it failed
        raise
    finally:
        sys.stdout, sys.stderr = old
        folder = before or records.touched() or (records.current(state) if state else None)
        if folder and a.cmd != "report":
            try:
                text = out.text() + ("\n--- stderr ---\n" + err.text() if err.text() else "")
                records.add_command(folder, state, list(argv), started, code, text, error)
            except Exception as e:                 # noqa: BLE001  never fail a command over its record
                print(f"(not added to the session record: {e})", file=sys.stderr)


def _run(a, handlers, offline):
    try:
        if a.cmd == "session" and a.action in ("list", "show"):
            return cmd_session_records(a)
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
    except XbdmError as e:
        print(e, file=sys.stderr)
        return 5
    except ftplib.error_perm as e:
        print(f"console said: {e}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
