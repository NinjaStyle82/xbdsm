# CLAUDE.md

xbdsm drives a real, softmodded Xbox 360 over the LAN. Someone plays on that console between
sessions, so the first rule beats every other goal: **leave the console as you found it.**

## Rules for agents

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
- `reboot` and `session ... --reboot` take about 65 s; the tool waits for AnyLink's boot line.
- Long steps (reboots, test runs, guided checks) should run in the background.
- Input: `remote press` needs the `anylink-inject` test build; `--virtual` plugs in a controller of
  its own, otherwise a real controller must be switched on. Check results with
  `remote screenshot`, not by assuming.
- `guitar-check` needs a person at the guitar: ask before starting it.
- Git Bash rewrites `/Hdd1/...` arguments; the CLI undoes it (`console_arg`). In your own
  Python, paths are plain FTP-style `/Hdd1/...`.

## Code

- `xbdsm/cli.py` all commands; `safety.py` allowlist, known-good, sessions; `console.py` FTP;
  `xbdm.py` debug monitor; `xex.py` / `asm.py` XEX patching; `patches/` the plugin patches;
  `inject.py` input; `saves.py`, `art.py`, `games.py`, `god.py`, `testrun.py`.
- Patches target AnyLink360 v5.3.0 at fixed addresses; `apply` refuses a file that doesn't
  match, so a new AnyLink version needs the addresses found again.
- Tests: `python -m unittest discover tests`. The patch and guard tests need AnyLink binaries
  that aren't in the repo: point `XBDSM_FIXTURES` at a folder holding `AnyLink360.xex`,
  `AnyLink360_guitar_gh2t.xex` and `AnyLink360_guitar_gh2t2.xex`; without it they're skipped.
- Optional: `capstone` (disassembly), `pillow` + `numpy` (`aurora art`).

## Public repo

- Never commit `xbdsm.json`, console addresses, logins, profile IDs, gamertags or people's names.
- Commit with the GitHub noreply email (set in this repo's git config), not a personal one.
