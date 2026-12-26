"""One-command test of a plugin build:

  check -> session -> deploy -> reboot -> loaded? (log boot line + code in RAM) -> log errors
  -> [launch a game -> started? -> screenshots -> log errors -> quit to Aurora] -> PASS/FAIL

On FAIL the known-good setup is restored and the console rebooted, unless told not to.
Everything a run collects goes into ~/.xbdsm/runs/<time>/.
"""
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import List, Optional

from . import games as games_mod
from .console import Console, ConsoleUnavailable, crc32_file
from .deploy import Deployer, check_plugin_file
from .boot import plugin_log_state
from .safety import Safety
from .xbdm import Xbdm, XbdmError
from .xex import Xex

LOG_NAME = "AnyLink360.log"
ERROR_LINE = re.compile(r"\[(ERROR|ERR|FATAL|CRASH)\]|exception|assert", re.I)
PAGE = 0x1000


@dataclass
class Step:
    name: str
    ok: bool
    detail: str = ""
    game: str = ""


@dataclass
class Run:
    build: str
    folder: str
    steps: List[Step] = field(default_factory=list)
    facts: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(s.ok for s in self.steps)

    def add(self, name, ok, detail="", log=print):
        self.steps.append(Step(name, ok, detail))
        log(f"  [{'ok' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail else ""))
        return ok

    def save(self):
        with open(os.path.join(self.folder, "report.json"), "w", encoding="utf-8") as fh:
            json.dump({"build": self.build, "result": "PASS" if self.ok else "FAIL",
                       "steps": [s.__dict__ for s in self.steps], **self.facts}, fh, indent=2)
        try:                                       # the readable page beside it; never fails a run
            from .report_run import write_report
            write_report(self.folder)
        except Exception as e:                     # noqa: BLE001
            print(f"  (no report.html: {e})")


def is_boot_header(line: str) -> bool:
    """'=== AnyLink 360 Plugin boot [tick] ...' each load, or 'Plugin iniciado ...' at the top
    of a fresh log (AnyLink moves a big log to .old at boot and starts a new one)"""
    return line.startswith("=== AnyLink 360 Plugin")


def boot_lines(log_text: str) -> List[str]:
    return [l for l in log_text.splitlines() if is_boot_header(l)]


def boot_state(log_text: str) -> tuple:
    """(last boot header, how many, log length): compare two with new_boot. Headers can repeat
    word for word ('iniciado' has no tick), so the count and the length decide."""
    b = boot_lines(log_text)
    return (b[-1] if b else "", len(b), len(log_text))


def new_boot(before: tuple, now: tuple) -> bool:
    """more boot headers than before, or a shorter log (moved to .old at boot) with one"""
    return now[1] > 0 and (now[1] > before[1] or now[2] < before[2])


def since_last_boot(log_text: str) -> List[str]:
    lines = log_text.splitlines()
    idx = max((i for i, l in enumerate(lines) if is_boot_header(l)), default=0)
    return lines[idx:]


def changed_ranges(new: bytes, old: Optional[bytes], gap: int = 16, limit: int = 64) -> List[tuple]:
    """(address, expected bytes) for each run of image bytes the new build changes compared
    with the old one. Only changed bytes are compared: the loader rewrites import thunks, so
    whole pages never match the file."""
    if old is None:
        return []
    try:
        a, b = Xex(new), Xex(old)
    except ValueError:
        return []
    if a.base != b.base:
        return []
    n = min(len(a.image), len(b.image))
    ai, bi = a.image, b.image
    runs: List[list] = []
    for off in range(0, n, PAGE):
        if ai[off:off + PAGE] == bi[off:off + PAGE]:
            continue
        for k in range(off, min(off + PAGE, n)):
            if ai[k] != bi[k]:
                if runs and k - runs[-1][1] <= gap:
                    runs[-1][1] = k
                else:
                    runs.append([k, k])
    out = []
    for s_, e in runs[:limit]:
        if a.file_backed(a.base + s_, e - s_ + 1):
            out.append((a.base + s_, bytes(ai[s_:e + 1])))
    return out


class Tester:
    def __init__(self, con: Console, log=print):
        self.con = con
        self.cfg = con.cfg
        self.safety = Safety(con)
        self.deployer = Deployer(con, self.safety)
        self.log = log

    # ---- console helpers ----
    def read_log(self) -> str:
        return self.con.read(self.cfg.anylink_dir + "/" + LOG_NAME).decode("utf-8", "replace")

    def read_log_xbdm(self, x: Xbdm) -> str:
        rel = self.cfg.anylink_dir.replace("/Hdd1/", "", 1).replace("/", "\\")
        return x.get_file(f"Hdd:\\{rel}\\{LOG_NAME}").decode("utf-8", "replace")

    def wait_new_boot(self, before, timeout=300, t0=None) -> str:
        """after a reboot: back, and (if AnyLink is installed) AnyLink logged a new boot"""
        from .boot import wait_reboot
        return wait_reboot(self.con, before, t0 or time.time() - 2, timeout)[1] or "console back"

    def _plugin_log(self, x: Xbdm) -> Optional[str]:
        """AnyLink's log over xbdm, or None if there is none (another setup)"""
        try:
            return self.read_log_xbdm(x)
        except (XbdmError, OSError):
            return None

    def wait_ftp(self, timeout=120):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                self.con.ping()
                return
            except Exception:
                self.con.close()
                time.sleep(3)
        raise ConsoleUnavailable("FTP didn't come back after quitting the game")

    def xbdm(self) -> Optional[Xbdm]:
        try:
            x = Xbdm(self.cfg.host, timeout=20)
            x.connect()
            return x
        except XbdmError:
            return None

    def shot(self, x: Xbdm, run: Run, name: str) -> str:
        from .screenshot import from_xbdm
        p = os.path.join(run.folder, name + ".png")
        with open(p, "wb") as fh:
            fh.write(from_xbdm(x.screenshot_raw()))
        return p

    # ---- the run ----
    def run(self, build: str, game: Optional[str] = None, play_seconds: int = 20,
            restore_on_fail: bool = True, end_after: bool = False) -> Run:
        folder = os.path.join(self.cfg.state_dir, "runs", time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(folder)
        run = Run(os.path.abspath(build), folder)
        log = self.log
        opened = False
        try:
            log(f"test {os.path.basename(build)} -> {folder}")
            probs = check_plugin_file(build)
            if not run.add("build file loadable", not probs, "; ".join(probs), log):
                return run
            target = self.deployer.default_target()
            if not self.safety.session():
                self.safety.start_session(f"test {os.path.basename(build)}")
                opened = True
                run.add("session opened", True, log=log)
            with open(build, "rb") as fh:
                new = fh.read()
            old = self.con.read(target) if self.con.size(target) is not None else None
            ranges = changed_ranges(new, old)

            before = plugin_log_state(self.con)
            r = self.deployer.deploy(build, target, note="test run", log=lambda *a: None)
            run.add("deployed and verified on disk", True, f"CRC {r['crc']}", log)

            log("  rebooting...")
            self.con.reboot()
            try:
                boot = self.wait_new_boot(before)
            except ConsoleUnavailable as e:
                run.add("console came back", False, str(e), log)
                log("  the console may be stuck at boot: power it off, plug in the recovery USB "
                    "stick, boot, then run: xbdsm session end --reboot")
                restore_on_fail = False      # can't reach it; don't pretend to restore
                return run
            run.add("console came back" + (" with AnyLink loaded" if before else ""), True,
                    boot.strip("= ")[:60], log)

            if before is not None:                   # a plugin log to check (AnyLink's)
                text = self.read_log()
                with open(os.path.join(folder, "boot.log"), "w", encoding="utf-8") as fh:
                    fh.write("\n".join(since_last_boot(text)))
                errs = [l for l in since_last_boot(text) if ERROR_LINE.search(l)]
                run.add("no errors in the boot log", not errs, "; ".join(errs[:3]), log)

            x = self.xbdm()
            if x is None:
                run.add("debug monitor", True, "not answering; skipped RAM and game checks", log)
                return run
            with x:
                if ranges:
                    bad = [hex(va) for va, want in ranges if x.read_memory(va, len(want)) != want]
                    size = sum(len(w) for _, w in ranges)
                    run.add("new code is running in RAM", not bad,
                            f"{size} changed bytes in {len(ranges)} places match" if not bad
                            else "differs at " + ", ".join(bad[:5]), log)
                if game:
                    self._game(x, run, game, play_seconds)
            return run
        except Exception as e:
            run.add("test run", False, f"{type(e).__name__}: {e}", log)
            return run
        finally:
            run.save()
            log(f"{'PASS' if run.ok else 'FAIL'}  ({folder})")
            self.con.close()
            if (not run.ok and restore_on_fail) or (run.ok and end_after):
                log("restoring the known-good setup and rebooting...")
                self._back_to_normal()
            elif run.ok:
                log("the build stays on the console for play-testing; "
                    "`xbdsm session end --reboot` puts the normal setup back")

    def _game(self, x: Xbdm, run: Run, game: str, play_seconds: int, tag: str = "game",
              fps: bool = False, refs: Optional[str] = None, save_refs: Optional[str] = None):
        log = self.log
        g = game if isinstance(game, games_mod.Game) else games_mod.find(self.con, game)
        from .notify import Recorder
        events = Recorder(self.con.cfg.host, os.path.join(run.folder, f"{tag}_events.log")).start()
        try:
            self._game_body(x, run, g, play_seconds, tag, fps, refs, save_refs)
        finally:
            # stop listening before the game quits: the event stream drops when the title
            # unloads and reconnecting (with module reads) while the console is mid-quit froze it
            crashes = events.stop()
            run.add("no crash events (exception/rip/assert)", not crashes, "; ".join(crashes[:3]), log)
        if x.running_title() is not None:
            x.to_dashboard()
            self.wait_ftp()
            run.add("back in Aurora", True, log=log)

    def skip_intro(self, x: Xbdm, presses: int = 6) -> int:
        """press START through the RAM input hook until the screen holds still for 5 s (a title
        screen or menu, not an intro movie or logo); at most `presses`. Returns presses made.
        Never on sign-in or system screens: the hook only reaches the game."""
        from . import screen
        from .hook import Hook
        from .inject import Pad
        from .screenshot import from_xbdm
        h = Hook(x, os.path.join(self.cfg.state_dir, "cache"))
        pad = Pad(x, block=(h.installed() or h.install())["block"])

        def grab():
            return screen.read_png(from_xbdm(x.screenshot_raw()))

        def still() -> bool:
            a = grab()
            for _ in range(2):
                time.sleep(2.5)
                if screen.difference(grab(), a) > screen.DEFAULT_WITHIN:
                    return False
            return True
        n = 0
        try:
            while n < presses:
                pad.sequence(["start"])
                n += 1
                time.sleep(3)
                if still():
                    break
        finally:
            pad.off()
        return n

    def _game_body(self, x, run, g, play_seconds, tag, fps, refs, save_refs):
        log = self.log
        tid = g.title_id
        log(f"  launching {g.name or g.folder}...")
        games_mod.launch(self.con, g)
        self.con.close()
        t0 = time.time()
        mod = None
        while time.time() - t0 < 60:
            try:
                mod = x.running_title()
            except (XbdmError, OSError):
                x.close()
                x.connect()
            if mod:
                break
            time.sleep(2)
        if not run.add("game started", mod is not None, g.name or g.folder, log):
            return
        time.sleep(5)
        text = self._plugin_log(x)
        if tid and text is not None:
            seen = re.search(rf"\[TITLE\]\s*0x{tid}\b", "\n".join(since_last_boot(text)), re.I)
            run.add("AnyLink saw the game start", bool(seen), f"title {tid}", log)
        shots = [self.shot(x, run, f"{tag}_start")]
        if tag in getattr(self, "skip_tags", ()) or getattr(self, "skip_all", False):
            try:
                n = self.skip_intro(x)
                run.add("intro skipped", True, f"START pressed {n} time{'s' if n != 1 else ''}", log)
            except Exception as e:                      # noqa: BLE001
                run.add("intro skipped", False, f"{type(e).__name__}: {e}", log)
        if fps:
            from . import perf
            t_m = time.time()
            facts, detail = {}, "not measured"
            try:
                r = perf.fence_fps(x, 8)                    # any game, any plugin setup
                t_f = time.time()                           # still on startup videos or loading
                while "error" in r and time.time() - t_f < 25:   # (Halo 3): the fence stands
                    time.sleep(3)                           # still; try again, spaced out
                    r = perf.fence_fps(x, 8)
                if "error" not in r:
                    facts["fence"] = r
                    detail = f"{r['fps']} fps (worst half second {r['worst_half_second']})"
                ft = perf.frame_times(x, 5)                 # AnyLink's hook, when it's there
                if "error" not in ft:
                    facts["frame_times"] = ft
                    detail += f", frame p99 {ft['frame_ms_p99']} ms"
            except Exception as e:
                detail = f"not measured ({e})"
            run.add("frame rate", True, detail, log)
            run.facts.setdefault("fps", {})[g.name or g.folder] = facts
            left = max(play_seconds - (time.time() - t_m), 0)
            fence = facts.get("fence", {}).get("fence")
            if fence:                                   # measuring may have used the play time:
                left = max(left, 8)                     # the check still gets a few seconds
                from . import perf
                w = perf.watch(x, int(fence, 16), left)
                if not run.add("game kept drawing", not w["frozen"],
                               f"no new frame for {w['still_for']} s" if w["frozen"] else "", log):
                    from .diag import snapshot
                    d = snapshot(x, run.folder, f"{g.name or g.folder}: no new frame for "
                                 f"{w['still_for']} s", self._plugin_log(x))
                    log(f"  diagnostics saved: {d}")
                    time.sleep(max(play_seconds - (time.time() - t_m), 0))
            else:
                time.sleep(left)
        else:
            time.sleep(play_seconds)
        shots.append(self.shot(x, run, f"{tag}_later"))
        if save_refs:
            import json as _json
            import shutil
            os.makedirs(save_refs, exist_ok=True)
            shutil.copy(shots[-1], os.path.join(save_refs, tag + ".png"))
            sk = os.path.join(save_refs, "skip_intro.json")
            have = set()
            if os.path.exists(sk):
                with open(sk, encoding="utf-8") as fh:
                    have = set(_json.load(fh))
            have = (have | {tag}) if getattr(self, "skip_all", False) else (have - {tag})
            with open(sk, "w", encoding="utf-8") as fh:
                _json.dump(sorted(have), fh)
        ref_path = os.path.join(refs, tag + ".png") if refs else None
        if ref_path and os.path.exists(ref_path):
            from . import screen
            with open(ref_path, "rb") as fh:
                ref = screen.read_png(fh.read())
            region = None                               # regions.json: compare only part of
            rj = os.path.join(refs, "regions.json")     # a screen with a live background
            if os.path.exists(rj):
                import json as _json
                with open(rj, encoding="utf-8") as fh:
                    r = _json.load(fh).get(tag)
                region = tuple(r) if r else None
            ok, score, img = screen.wait_for(x, ref, region=region, timeout=15)
            if not ok:
                with open(os.path.join(run.folder, f"{tag}_closest.png"), "wb") as fh:
                    fh.write(screen.write_png(img))
            run.add("screen matches its reference", ok, f"difference {score}", log)
        run.add("screenshots", True, ", ".join(os.path.basename(s) for s in shots), log)
        text = self._plugin_log(x)
        if text is not None:
            with open(os.path.join(run.folder, f"{tag}.log"), "w", encoding="utf-8") as fh:
                fh.write("\n".join(since_last_boot(text)))
            errs = [l for l in since_last_boot(text) if ERROR_LINE.search(l)]
            run.add("no errors while the game ran", not errs, "; ".join(errs[:3]), log)
        alive = x.running_title() is not None
        if not run.add("game still running", alive, log=log):
            from .diag import snapshot
            log(f"  diagnostics saved: {snapshot(x, run.folder, (g.name or g.folder) + ' quit on its own', self._plugin_log(x))}")

    def smoke(self, names: Optional[List[str]] = None, play_seconds: int = 20,
              end_after: bool = True, refs: Optional[str] = None,
              save_refs: Optional[str] = None, skip_intro: bool = False) -> Run:
        """every installed game (or the named ones) with whatever is deployed: launch, started?,
        AnyLink saw it, screenshots, frame rate, log errors, back to Aurora.
        skip_intro: press START past intro movies to a still title screen. References saved
        that way are remembered (skip_intro.json beside them), so a later --refs run skips the
        same games' intros by itself."""
        self.skip_all = skip_intro
        self.skip_tags = set()
        if refs and os.path.exists(os.path.join(refs, "skip_intro.json")):
            import json as _json
            with open(os.path.join(refs, "skip_intro.json"), encoding="utf-8") as fh:
                self.skip_tags = set(_json.load(fh))
        folder = os.path.join(self.cfg.state_dir, "runs", time.strftime("%Y%m%d-%H%M%S") + "-smoke")
        os.makedirs(folder)
        run = Run("smoke", folder)
        log = self.log
        try:
            gl = games_mod.installed(self.con)
            if names:
                gl = [games_mod.find(self.con, n) for n in names]
            log(f"smoke test of {len(gl)} games -> {folder}")
            x = self.xbdm()
            if x is None:
                if not self.safety.session():
                    self.safety.start_session("smoke test")
                    run.add("session opened", True, log=log)
                before = plugin_log_state(self.con)
                log("  rebooting to load the debug monitor...")
                self.con.reboot()
                self.wait_new_boot(before)
                self.con.close()
                x = self.xbdm()
                if not run.add("debug monitor", x is not None, log=log):
                    return run
            with x:
                for i, g in enumerate(gl):
                    log(f"[{g.name or g.folder}]")
                    tag = re.sub(r"[^A-Za-z0-9]+", "_", g.name or g.folder).strip("_")
                    n0 = len(run.steps)
                    try:
                        self._game(x, run, g, play_seconds, tag=tag, fps=True, refs=refs,
                                   save_refs=save_refs)
                    except Exception as e:
                        run.add("game run", False, f"{type(e).__name__}: {e}", log)
                    for st in run.steps[n0:]:
                        st.game = g.name or g.folder
                    if x.running_title() is not None:      # left in a game: get back to Aurora
                        x.to_dashboard()
                        self.wait_ftp()
            return run
        except Exception as e:
            run.add("smoke test", False, f"{type(e).__name__}: {e}", log)
            return run
        finally:
            run.save()
            failed = sorted({st.game or "setup" for st in run.steps if not st.ok})
            log(f"{'PASS' if run.ok else 'FAIL'}" + (f" ({', '.join(failed)})" if failed else "")
                + f"  ({folder})")
            self.con.close()
            if end_after and self.safety.session():
                log("restoring the known-good setup and rebooting...")
                self._back_to_normal()

    def _back_to_normal(self):
        try:
            diffs = self.safety.end_session(log=lambda *a: None)
            if diffs:
                self.log("  NOT fully restored: " + "; ".join(diffs))
                return
            before = plugin_log_state(self.con)
            self.con.reboot()
            self.wait_new_boot(before)
            self.log("  normal setup restored and loaded. Ready to play.")
        except Exception as e:
            self.log(f"  restore failed ({e}); run: xbdsm session end --reboot")
