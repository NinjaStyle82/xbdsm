# Status and goals

Where xbdsm stands and what comes next, written so that anyone (a person or an agent starting
cold, without earlier conversations) can pick up the work. **Update this file at the end of every
work stretch**: move finished goals to *Done*, add what you learned to *Hazards*, and date what
you checked on the console. Rules for working on the console are in [CLAUDE.md](../CLAUDE.md);
the setup it was tested on is in [SETUP.md](SETUP.md).

Last updated: 2026-12-25.

## Repo state

- Branch `main` is the only branch; it is pushed to GitHub and CI runs the offline tests on
  Windows and Linux (`.github/workflows/tests.yml`).
- Tests: `python -m unittest discover tests`, 136 pass. The AnyLink patch tests need the
  v5.3.0 release `.xex` as a fixture (see CLAUDE.md); without it they are skipped.
- The console's normal setup is the recorded known-good one ("Ready to play"); no session open.
- Bundled symbol files (`xbdsm/data/symbols/`): Guitar Hero II (415607E7), Guitar Hero III
  (415607F7, plus a Ghidra Function ID database), Guitar Hero World Tour (4156081A), Guitar
  Hero 5 (41560840), Halo 3 (4D5307E6), Halo: Reach (4D53085B).

## What works

"Live" means checked on the real console (date); "offline" means unit tests only.

| Area | Commands | Checked |
|---|---|---|
| Safety: known-good, sessions, save backups, write allowlist, recovery USB | `status`, `session`, `restore`, `recovery-usb` | live, every session |
| Build testing | `test`, `deploy`, `rollback`, `check`, `patch` | live |
| Smoke test of every installed game (start, frame rate, screenshot, back to Aurora) | `smoke` | live 2026-12-25 on GH3, GH5, Halo 3, Reach |
| Event log, screenshots, screen matching, frame rate | `remote log/screenshot/expect/fps` | live |
| Hang reports with named call stacks | `remote report`, inside `smoke`/`test` | live 2026-12-25 (GH3) |
| Input over a RAM hook, record and replay | `remote press --hook`, `remote record/replay` | press live; record/replay offline only |
| Tracepoints with names and exact stacks | `remote trace` | live 2026-12-25 (Reach, GH3) |
| File monitor, game level (opens, reads, writes, lookups) | `remote files` | live 2026-12-25 (GH3) |
| File monitor, kernel level from launch, 512-call allocated ring, stacks | `remote files --kernel --stack` | live 2026-12-25 (GH3 launch: 395 calls, none dropped) |
| File capture reports (HTML) | `report`, `remote files --html` | live captures, page checked in a browser 2026-12-25 |
| Run and hang reports (HTML), written automatically by `test`, `smoke`, `remote report` | `report FOLDER` | pages made from saved runs and hang reports, checked in a browser 2026-12-25; the automatic writing not yet seen in a live run |
| Trace reports | `remote trace --save FILE --html`, `report FILE` | offline only: page checked with made-up data; `--save` not yet run on the console |
| Profile masking in pages | `--mask-profiles` | offline |
| Kernel memory allocation (borrows xbdm's thread) | `kalloc.allocate` (used by `--kernel`) | live 2026-12-25 |
| GDB server (read-only), radare2, Ghidra debugger | `remote gdb` | live |
| Symbol databases, Ghidra import, lookup API | `symbols ...`, `remote dump-module` | live |
| Memory search and pokes | `remote search/poke` | live |
| Games, DLC installs, box art | `games`, `aurora art` | live 2026-12-25 |

## Goals

### Next (no person needed at the console)

- **Session records**: one folder per session with everything that happened (commands run,
  builds deployed, screenshots, event log, captures, reports), so a session can be reviewed or
  repeated later. Requested; not started.
- **Name game functions from captures**: a capture shows which unnamed functions open every
  file (in GH3, `FUN_824afe30` and `FUN_824affe0`). Write such names into the game's symbol file
  as `confirmed-live`, so later reports and Ghidra show them. Offered 2026-12-25; parked by the
  user ("not now").
- **Check the new reports live**: run `remote trace ... --save x.jsonl --html` on a game and
  look at the page; check that `smoke`, `test` and `remote report` leave a `report.html` that
  opens with its screenshots.
- **Full smoke on all installed games with `--save-refs`** (reference screenshots for later
  runs). Only four games were run so far.
- **Halo 3 "kept drawing" check**: smoke can't find the GPU fence in Halo 3, so that check is
  missing there.
- **`--stack` in the default file monitor mode**: only tested with `--kernel`. In the default
  mode the ring lives in the game's spare space, so stacks leave room for fewer calls; check
  how many fit and whether the page still covers a launch.
- **Why hooking the kernel's `NtReadFile` stopped a launch** (see Hazards). Until understood,
  `--kernel` watches opens and lookups only.

### Needs a person at the console

- **Whammy range build**: `~/.xbdsm/candidates/guitar_whammy210_inject.xex` (whammy_max=210)
  through `test` and `guitar-check`, then decide whether it becomes the known-good build.
- **A real record/replay round trip** with a controller in hand.

### Ideas (not asked for yet)

- Deeper call stacks than six frames for capture reports.
- A shared XDK Function ID database, so library functions are named in every game.
- An index page listing every run, hang report and capture in `~/.xbdsm/runs`.
- Comparing two runs (frame rate per game before and after a build).

### Related work outside this repo

- AnyLink360 guitar support (PDP Riffmaster) is an open pull request upstream:
  https://github.com/Tupapa2712/AnyLink360/pull/69

## Hazards learned the hard way

Each of these froze the console or stopped it working until a power cycle or reboot. The rules in
CLAUDE.md come from them; the code refuses most of them.

| Date | What happened | Rule now |
|---|---|---|
| 2026-12-25 | xbdm `stop` / `break` froze the console (twice) | Never send them; `remote gdb` is read-only; use tracepoints |
| 2026-12-25 | New xbdm connections every 0.2 s while a game loaded froze it | One connection, polled every 2 s, during loads and quits |
| 2026-12-25 | smoke's event listener reconnecting while a game quit froze it | Stop listeners before quitting a game |
| 2026-12-25 | A tracepoint on the kernel's `MmIsAddressValid` froze it at once | Kernel tracepoints only on the Nt* file functions (`trace.KERNEL_UNSAFE`) |
| 2026-12-25 | With the kernel's `NtReadFile` hooked, a launch stopped before xam opened `default.xex`, and plain launches failed until a reboot (the hooks themselves came off cleanly) | `--kernel` hooks opens and lookups only |

## Done (most recent first)

- 2026-12-25: `report` command: pages for test/smoke runs, hang reports and traces in the file
  report's look (shared `pages.py`), written automatically after runs and hang reports;
  `remote trace --save`; `--mask-profiles`. docs/STATUS.md. README section on capture reports. Report page redesign; every function named
  from its module's `.pdata` (`FUN_...`). 512-call kernel ring from the kernel's allocator,
  call stacks, HTML reports. Kernel-level file monitor. Game-level file monitor. smoke freeze
  fix. Kernel and xam names. Named hang reports and three more games' symbols. Tracepoint names
  and exact stacks. Symbol databases for Ghidra. GDB server, radare2 and Ghidra support. Event
  log. DLC installs. Input hook, record/replay, screen checks, memory search. Smoke test, frame
  rate, patch points by code pattern, CI. (`git log` has the details.)
