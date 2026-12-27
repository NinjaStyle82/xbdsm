# Status and goals

Where xbdsm stands and what comes next, written so that anyone (a person or an agent starting
cold, without earlier conversations) can pick up the work. **Update this file at the end of every
work stretch**: move finished goals to *Done*, add what you learned to *Hazards*, and date what
you checked on the console. Rules for working on the console are in [CLAUDE.md](../CLAUDE.md);
the setup it was tested on is in [SETUP.md](SETUP.md).

Last updated: 2026-12-27.

## Repo state

- Branch `main` is the only branch; it is pushed to GitHub and CI runs the offline tests on
  Windows and Linux (`.github/workflows/tests.yml`; Python 3.13 with the optional packages,
  3.10 without). A test that needs an optional package must skip without it (CI was red
  from 2026-12-26 to 2026-12-27 over one that didn't).
- Tests: `python -m unittest discover tests`, 173 pass. The AnyLink patch tests need the
  v5.3.0 release `.xex` as a fixture (see CLAUDE.md); without it they are skipped.
- The console's normal setup is the recorded known-good one ("Ready to play"); no session open.
- Bundled symbol files (`xbdsm/data/symbols/`): Guitar Hero II (415607E7), Guitar Hero III
  (415607F7, plus a Ghidra Function ID database), Guitar Hero World Tour (4156081A), Guitar
  Hero 5 (41560840), Halo 3 (4D5307E6), Halo: Reach (4D53085B).

## Work kept outside the repo

Game-specific work (patch files, per-game scripts, measurements) stays out of the repo, which
holds only tooling that works for any game. It lives in the state folder (`~/.xbdsm`), which
survives reboots and new conversations (the agent scratchpad does not):

- `patches/*.json`: patch files for `xex-patch` (e.g. `quake4-fps.json`). Published ones go to
  the separate repo https://github.com/NinjaStyle82/xbdsm-patches (local clone
  `../xbdsm-patches`), one folder per game with a README (change, measurements, what was tested).
- `projects/<game>/`: per-game scripts and tables (e.g. `projects/quake4/tools/ab.py`: A/B
  frame rate over id Tech 4 cvars set live over xbdm; `cvars.json`: cvar name -> static object).
- `game-backups/<TitleID>/`: original game files replaced on the console (put back with `push`).
- `dumps/`, `runs/`, `sessions/`, `fixtures/`, `cache/`: RAM dumps, run reports, session
  records, test fixtures.

## What works

"Live" means checked on the real console (date); "offline" means unit tests only.

| Area | Commands | Checked |
|---|---|---|
| Safety: known-good, sessions, save backups, write allowlist, recovery USB | `status`, `session`, `restore`, `recovery-usb` | live, every session |
| Build testing | `test`, `deploy`, `rollback`, `check`, `patch` | live |
| Smoke test of every installed game (start, frame rate, screenshot, back to Aurora) | `smoke` | live 2026-12-25 on all six installed games; Halo 3's frame rate and "kept drawing" checks work since 2026-12-25 |
| Event log, screenshots, screen matching, frame rate | `remote log/screenshot/expect/fps` | live |
| Hang reports with named call stacks | `remote report`, inside `smoke`/`test` | live 2026-12-25 (GH3) |
| Input over a RAM hook, record and replay | `remote press --hook`, `remote record/replay` | press live; record/replay offline only |
| Tracepoints with names and exact stacks | `remote trace` | live 2026-12-25 (Reach, GH3) |
| File monitor, game level (opens, reads, writes, lookups) | `remote files` | live 2026-12-25 (GH3) |
| File monitor, kernel level from launch, 512-call allocated ring, stacks | `remote files --kernel --stack` | live 2026-12-25 (GH3 launch: 395 calls, none dropped) |
| File capture reports (HTML) | `report`, `remote files --html` | live captures, page checked in a browser 2026-12-25 |
| Run and hang reports (HTML), written automatically by `test`, `smoke`, `remote report` | `report FOLDER` | live 2026-12-25: GH3 smoke run and a `remote report` in GH3 each left a `report.html` with its screenshots; pages checked in a browser |
| Trace reports | `remote trace --save FILE --html`, `report FILE` | live 2026-12-25: XamInputGetState in GH3 with `--stack`, 1,865 calls in 8 s (59 dropped), page checked |
| Profile masking in pages | `--mask-profiles` | offline |
| Session records: every command in a session with its output, files and builds; a page and `repeat.ps1` | `session list`, `session show` | live 2026-12-25: a six-command session (start, status, screenshot, log, remote report, end) recorded with its screenshots and the hang report linked; page checked |
| Kernel memory allocation (borrows xbdm's thread) | `kalloc.allocate` (used by `--kernel`) | live 2026-12-25 |
| GDB server (read-only), radare2, Ghidra debugger | `remote gdb` | live |
| Symbol databases, Ghidra import, lookup API | `symbols ...`, `remote dump-module` | live |
| Memory search and pokes | `remote search/poke` | live |
| Games, DLC installs, box art | `games`, `aurora art` | live 2026-12-25 |
| Disc images, XEX conversion (encrypted, LZX), shareable patch files | `iso-extract`, `xex-decrypt`, `xex-patch` | live 2026-12-27 (Quake 4 converted, patched, booted) |

## Goals

### Next (no person needed at the console)

- Quake 4 frame-rate patch (installed for play, see Done 2026-12-27): check it in combat scenes
  and later levels. Published in xbdsm-patches and posted in the Xbox Homebrew Discord
  (2026-12-27); watch for replies. Idea: `xex-patch NAME` fetching from xbdsm-patches. Untested on the other Quake 4 release: its patch point is
  found by content, so it either applies or refuses. A title update for Quake 4, if one is
  installed, would expect the original file (untested).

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
| 2026-12-25 | With the kernel's `NtReadFile` hooked and the ring in spare section space, a launch stopped before xam opened `default.xex`, and plain launches failed until a reboot | Reads in `--kernel` only with the ring in kernel pool (the default); `--no-alloc` leaves them out. Pool ring checked through two launches 2026-12-27 |
| 2026-12-27 | A launch the loader refused (HarissaCube 0.2.1) leaves the console on the Xbox dashboard behind a "couldn't start" dialog. Once, with the kernel file hooks set through that and removed there, it then froze (ping only; power cycle). Another time `remote quit` from there worked | After a refused launch, end the capture quickly and `remote quit`; if xbdm and FTP stop answering, ask for a power cycle |
| 2026-12-27 | After several refused launches, the "couldn't start" dialog kept coming back over the next game that did start (title screen, menus) | Reboot after refused launches before judging a new build |
| 2026-12-27 | `session start --reboot` once didn't come back: ping answered, FTP and xbdm didn't (before any hook was set); a power cycle fixed it | Rare; if `status` can't reach FTP after a reboot, ask for a power cycle |

## Done (most recent first)

- 2026-12-27: `xex-patch PATCH.json default.xex`: patch files (JSON) that find their patch
  points by content (a pointer to a string, a byte pattern) and check what's there before
  writing, so a fix can be shared without the game. `~/.xbdsm/patches/quake4-fps.json` built
  the Quake 4 file now installed for play (original in `~/.xbdsm/game-backups/415607D2/`).
  Benchmark round 2 at the heavy spot (patched, 25.7 fps; com_speeds game 10 + front end 15 +
  back end 10 ms, still serial): no further gain from r_lod_shadows_percent 0.12/0.25,
  r_lod_entities, r_useFastSkinning, r_lod_animations_distance, r_lightDetailLevel,
  r_useFrustumFarDistance, bse_maxParticles, r_skipPostProcess; the engine's other r_use*
  optimisations are already on, vsync (r_swapInterval) is off, and com_syncGameFrame would slow
  game time. r_shadows 0 still gives 28.0 (no shadows at all); r_skipDecals 1 drops to 20.1.
- 2026-12-27: LZX. `xbdsm/lzx.py` decodes LZX (libmspack semantics); `xex-decrypt` now turns an
  LZX-compressed retail XEX into an unencrypted basic-compressed one, page hashes checked.
  Two loader rules found by tracing the 17559 kernel (c4f0 picks FUN_8007e780 for basic,
  FUN_8007ea80 for LZX): the basic block list must end with a (0, 0) entry, and each block's
  data size must be whole 4 KB pages; either one wrong gives STATUS_INVALID_IMAGE_FORMAT
  ("The game couldn't start"). Checked live: Quake 4 converted and patched (r_lod_shadows
  default "1") boots, the live cvar reads 1, heavy spot 25.8 fps vs 21.5 with r_lod_shadows 0.
  The original default.xex was put back after the test.
- 2026-12-27: Quake 4 profiled live. Heavy spot (first level, facing the Strogg facility):
  20.1 fps, 50 ms frames. The engine's own com_speeds timers (globals at 0x829C1D0C: frame,
  w +8, backend +0xC, frontend +0x10, game +0x18; read with com_speeds 1) show game 13 +
  renderer front end 24 + back end 10 ms, one after another on one CPU thread: CPU-bound.
  r_lod_shadows 1 (no CPU shadow volumes for entities under 6% of the screen): front end
  25 -> 15 ms, 20.6 -> 25.4 fps, screenshots identical but for fire flicker. r_shadows 0: 27.9;
  lighting off: 30.0; post-process, particles, entity LOD, decals: no gain. `remote press` now
  takes sticks and triggers (`ls=0:32767@3000`, `rs=X:Y`, `rt=255`)

- 2026-12-27: `iso-extract` (XDVDFS disc images, `xiso.py`) and Quake 4 installed from an ISO
  with `games install-folder`. Checked live in a session: first outdoor area 53.6 fps (median
  18 ms, a 60 fps ceiling); the engine's cvars are live in RAM (idCVar: name +4, int +36,
  float +40 of the heap copy at +44) and `remote poke` changes them in game. r_shadows 0 there:
  54.6 fps (shadows visibly off); r_skipInteractions 1: 59.9. com_showFPS draws nothing in the
  retail build. Dropship cutscene 25.7 fps (33.7 ms median)

- 2026-12-27: HarissaCube 0.2.1 (decrypted) GameCube boot tests, driven with `remote press --hook`
  from its game list, `remote fps` 10 s each (attract/intro scenes, not gameplay): Luigi's Mansion
  ~29 fps (native 30, hitches to 250 ms), Double Dash 59.6, Mario Party 7 32-39 (slow), Simpsons
  Hit & Run 59.6. FtpDll has no REST: interrupted uploads restart from zero. Wired: ~8 MB/s,
  Wi-Fi ~0.45. HarissaCube downloads cover art from the internet (not Xbox Live).
- 2026-12-27: `aurora art` takes a title ID too (apps outside Games). Art writes for one
  FFF-range homebrew ID are allowed with the user's OK: `safety.ART_HOMEBREW_FFF` = {FFFF3601}
  (AnyLink 360 Manager); the rest of the FFF range (system titles) stays refused.
- 2026-12-27: **HarissaCube 0.2.1 refused on PeerPressure, fixed**: `remote trace --kernel --after`
  on the title loader (user-agreed exception, `trace.KERNEL_AFTER_OK`) showed the image loading
  fine, then the hypervisor's final check on its security info (`FUN_8007a958`, hypervisor call
  0x16) refusing it: `STATUS_INVALID_IMAGE_FORMAT`. PeerPressure removes signature and hash
  checks but loads *dev-encrypted* builds specially; swapping only the 256 signature bytes made
  0.2.0 fail the same way, so the signature decides how a dev-encrypted image is handled (my
  reading; not confirmed in PeerPressure's code, which isn't public). Every hash in 0.2.1
  verifies. Fix: `xbdsm xex-decrypt` writes an unencrypted copy; 0.2.1 that way loads and
  reaches its language screen (checked live, screenshot). Installed as
  `/Hdd1/Games/HarissaCube 0.2.1 fixed`; the test folders were removed (0.2.0 kept).
- 2026-12-27: `games install-folder` (homebrew from this PC); `xex.py` reads the page size from
  the header (64 KB pages for images without the small-pages flag); kernel-mode `remote files`
  always hooks `NtClose`, so reused handles keep the right path. HarissaCube 0.2.1 vs 0.2.0
  tested on PeerPressure (see Next).
- 2026-12-27: `remote files --kernel` watches reads too (ring in kernel pool): two GH3 launches
  with `NtReadFile` hooked inside the kernel, ~1,300 calls each, none dropped; the kernel's loader
  reading `default.xex` shows; a plain launch afterwards works.
- 2026-12-26: GH3's `FindFirstFileA` (824ACE38) and `FindFirstFile_OpenAndQuery` (824B1218)
  named; traced from launch with the new `remote trace --launch GAME --string REG`.
- 2026-12-25: `symbols from-capture` and `symbols name`; GH3's `CreateFileA` (824AFFE0),
  `ReadFile` (824B02E0) and `CloseHandle` (824AC460) named from captures and their code.
- 2026-12-25: extracted games get their title ID from the first 64 KB of `default.xex`
  (`Console.read_head`, `xex.title_id_of`), cached in `cache/title-ids.json`: Halo 3 shows
  4D5307E6 and `launch`/`smoke` accept it.
- 2026-12-25: `smoke --skip-intro`: START through the RAM hook until the screen holds still;
  remembered per game in `skip_intro.json`; `regions.json` compares only part of a screen
  (GH5's live concert background). References in `~/.xbdsm/refs` retaken; a `--refs` smoke
  matched all six games (GH5 checked again after its region was added).
- 2026-12-25: `remote files` without `--kernel` also takes its ring from system pool (512
  calls, allocated and cleared in Aurora before `--launch`; setup after load 0.4 s): with
  `--stack` the game's spare space held 8 calls. GH3 launch: 23 files, 7-frame stacks, none
  dropped. Smoke retries the GPU fence while a game is on startup videos and always watches it
  for 8 s: Halo 3 gets frame rate and "kept drawing". Full smoke of all six games passed with
  `--save-refs`. `launch` and `find` also match a title ID from Aurora's database.
- 2026-12-25: session records (`records.py`, `report_session.py`). Fixed `xbdsm log`, broken since
  `remote log` was added (a second `cmd_log` replaced the first); a test now catches duplicate
  function names in cli.py.
- 2026-12-25: new reports checked live (trace, hang, smoke); trace stacks: return-address checks
  cached, so `--stack` keeps up (dropped calls 1,472 → 59 in 8 s of controller polling).
- 2026-12-25: `report` command: pages for test/smoke runs, hang reports and traces in the file
  report's look (shared `pages.py`), written automatically after runs and hang reports;
  `remote trace --save`; `--mask-profiles`. docs/STATUS.md. README section on capture reports. Report page redesign; every function named
  from its module's `.pdata` (`FUN_...`). 512-call kernel ring from the kernel's allocator,
  call stacks, HTML reports. Kernel-level file monitor. Game-level file monitor. smoke freeze
  fix. Kernel and xam names. Named hang reports and three more games' symbols. Tracepoint names
  and exact stacks. Symbol databases for Ghidra. GDB server, radare2 and Ghidra support. Event
  log. DLC installs. Input hook, record/replay, screen checks, memory search. Smoke test, frame
  rate, patch points by code pattern, CI. (`git log` has the details.)
