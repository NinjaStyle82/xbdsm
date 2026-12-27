# CLAUDE.md

xbdsm drives a real, softmodded Xbox 360 over the LAN. Someone plays on that console between
sessions, so the first rule beats every other goal: **leave the console as you found it.**

## Rules for agents

- **Start with [docs/STATUS.md](docs/STATUS.md)**: what works (and what was checked on the
  console), open goals, and the hazards that froze the console before. Don't rely on earlier
  conversations. **Before you stop, update it**: finished goals to *Done*, new goals, new
  hazards, dates of what you checked live, and the test count.
- **Check first:** `python -m xbdsm status`. It must say "Ready to play" (known-good matches)
  before you start, and again when you stop.
- **Change plugins only inside a session.** `session start` backs up saves and adds the debug
  monitor; finish with `session end --reboot`, which restores the known-good setup and reboots.
  `test BUILD` opens a session on its own; it still needs `session end --reboot` afterwards.
- **Never make a test build the normal setup.** `session keep` (new known-good) only when the
  user asks for it.
- **Never write to saves or profiles**, and don't widen the write allowlist in
  `xbdsm/safety.py` without the user agreeing. Refused writes are the safety net, not an
  obstacle to work around.
- **Keep the console off Xbox Live.** xbdm has no password; it is loaded only during sessions.
- **Deleting games:** check the title ID in Aurora's database (`games list`) first.
- If something leaves the console unbootable, the recovery is a USB stick with the known-good
  pploader.ini (`recovery-usb`), or PeerPressure safe mode: tell the user, don't improvise.

## Working with the console

- FTP (and so most commands) answers only while the console is in Aurora; a running game turns
  it off. `remote quit` (xbdm, sessions only) goes back to Aurora.
- `reboot` and `session ... --reboot` take about 65 s; the tool waits for FTP to go down and
  come back (`boot.py`), plus AnyLink's boot line when AnyLink is installed.
- No game-specific tooling in the repo: build tools that work for any game. Per-game work
  (patch files, scripts, tables, measurements) goes in `~/.xbdsm/patches/` and
  `~/.xbdsm/projects/<game>/` (see STATUS, *Work kept outside the repo*), never the scratchpad,
  which doesn't survive. Bundled symbol data is the exception.
- xbdsm is for any game and plugin; AnyLink is one setup. Keep features working without it
  (AnyLink-specific checks only when its log or blocks are there).
- Check results by looking: read the screenshots a run saves (`~/.xbdsm/runs/`), don't assume.
- Long steps (reboots, test runs, guided checks) should run in the background.
- Input: `remote press --hook` works in any game during a session (RAM hook over xbdm, no plugin);
  it can't drive Aurora or system screens (sign-in, guide). Plain `remote press` needs the
  `anylink-inject` test build. Check results with `remote screenshot` or `remote expect`, not by
  assuming. Never pick a profile on a sign-in screen: press B or `remote quit`.
- While a game loads or quits, keep xbdm traffic light: one connection, polled every 2 s
  (as `smoke` does). Opening connections quickly, or a listener reconnecting mid-quit, froze
  the console (power cycle needed). Stop listeners (`remote log`, recorders) before quitting.
- Tracepoints inside the kernel (`--kernel`, persistent mode): only on functions shown safe
  (the Nt* file calls), or with `--after` at return points inside the functions the user agreed
  to in `trace.KERNEL_AFTER_OK` (the title loader chain, 2026-12-27). Never on memory
  management, interrupts, scheduling or locks (`trace.KERNEL_UNSAFE`): one on MmIsAddressValid
  froze the console. Adding a function to `KERNEL_AFTER_OK` needs the user's OK.
- Never send xbdm `stop` or `break` on this console (softmod, retail kernel): they freeze it
  until a reboot. `remote gdb` is read-only for that reason; use `remote trace` (tracepoints at
  function entries, nothing stops) to see a function's arguments.
- Patching RAM (hook, trace, poke): free space comes from section tails that stop at the next
  section and are test-written first. Don't bypass those checks; a wrong guess freezes the game.
- `guitar-check` needs a person at the guitar: ask before starting it.
- Git Bash rewrites `/Hdd1/...` arguments; the CLI undoes it (`console_arg`). In your own
  Python, paths are plain FTP-style `/Hdd1/...`.

## Code

- `xbdsm/cli.py` all commands; `safety.py` allowlist, known-good, sessions; `console.py` FTP;
  `xbdm.py` debug monitor; `xex.py` / `asm.py` XEX patching (`lzx.py` LZX decoder, `xexpatch.py` patch files); `patches/` the plugin patches;
  `inject.py` input; `hook.py` RAM input hook, `replay.py`; `screen.py` screen checks;
  `memsearch.py`; `diag.py` hang reports; `notify.py` event stream (`remote log`); `gdbstub.py` GDB server; `trace.py` tracepoints; `files.py` file monitor; `report.py` the `report` command and file capture page, `report_run.py` / `report_hang.py` / `report_trace.py` the other pages, `pages.py` their shared look (keep every page on it); `records.py` session records (every command run in a session), `report_session.py` their page; `kalloc.py` kernel memory (borrows xbdm's thread); `saves.py`, `art.py`, `games.py`, `god.py`, `testrun.py`.
- Patches find their patch points by code pattern (`sigs.py`, `patches/anylink_sites.py`;
  v5.3.0 addresses checked first). If a pattern matches 0 or 2+ places in a new AnyLink, that
  code changed: look at it, update the patch and regenerate the patterns; never force it.
- Tests: `python -m unittest discover tests`. The AnyLink tests need the v5.3.0 release's
  `AnyLink360_PeerPressure.xex` as `AnyLink360.xex` in `XBDSM_FIXTURES` (default
  `~/.xbdsm/fixtures`); `tests/fixtures.py` builds the rest. Without it they're skipped.
- Keep `docs/SETUP.md` true: versions, paths and checksums others use to reproduce the setup.
- Optional: `capstone` (disassembly), `pillow` + `numpy` (`aurora art`), `pycryptodome` (`xex-decrypt`).

## Public repo

- Never commit `xbdsm.json`, console addresses, logins, profile IDs, gamertags or people's names.
- Commit with the GitHub noreply email (set in this repo's git config), not a personal one.
