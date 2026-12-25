# xbdsm: Xbox Build, Debug & Safe Modding

A toolkit for modding and testing on a softmodded Xbox 360 (PeerPressure: pploader plugins,
Aurora's FTP server, the bundled xbdm debug monitor), built so the console stays playable
between sessions.

**Its main purpose is to let AI agents automate testing and modding.** Every step is a command
with a clear result (exit codes, verified checksums, screenshots, logs), so an agent can patch a
plugin, deploy it, reboot the console, drive a game with a virtual controller, check what
happened and roll back, without a person at the console. The safety rules exist so an agent
can't break the setup or touch saves while it works.

- **Build**: patch plugin XEX files in Python (a small PowerPC assembler, page-hash re-signing).
- **Debug**: reboot, launch games, read memory, take screenshots and press buttons over the LAN.
- **Safe**: a recorded known-good setup, changes only inside sessions, save backups, and one
  command back to normal.
- **Modding**: deploy, test, roll back, plus game, art and plugin housekeeping.

```powershell
git clone https://github.com/NinjaStyle82/xbdsm
cd xbdsm
python -m pip install -e .[all]       # core: standard library only; extras for art/disassembly
copy xbdsm.example.json xbdsm.json    # the console's address and Aurora FTP login
python -m xbdsm status
```

**[docs/SETUP.md](docs/SETUP.md)** covers the whole setup it was tested on: console, softmod and
dashboard versions, where files go, and how to rebuild the exact guitar build of AnyLink
from its release (with checksums). Local state (known-good copies, every deployed build,
pulled logs, save backups) lives in `~/.xbdsm`. FTP only answers while the console is in Aurora.

## Keeping the console playable

The console is also for playing, so modding never leaves it changed by accident:

| Rule | How |
|---|---|
| A recorded normal setup | `known-good save` keeps pploader.ini, every plugin it loads, and AnyLink's settings, byte for byte |
| Plugin changes only in a session | `deploy`, `rollback` and pushes to plugins or pploader.ini are refused without `session start` |
| One command back to normal | `session end` restores the known-good files and checks them on the console; reboot after |
| Saves, profiles, Aurora, system files can't be touched | every upload, delete and rename goes through an allowlist (plugin .xex/.ini, pploader.ini, AnyLink's folder, game installs, DLC); a folder delete checks every file inside first |
| No broken plugin reaches the console | `deploy` refuses an XEX whose page hashes or header digest are wrong (the loader would reject it) |
| No wrong game deleted | `games delete` needs the game's name typed, checked against Aurora's database |
| Saves backed up before any change | `session start` copies every profile and game save (hard drive and built-in memory) to `~/.xbdsm/saves/`, read-only; `saves backup / list / diff` by hand |
| No open debug port while playing | xbdm is loaded only during sessions: `session start` adds it (`--reboot` to load it now), `session keep` leaves it out of the known-good, `session end` removes it |
| A way back if a plugin hangs boot | `recovery-usb E:\` writes the known-good pploader.ini to a USB stick; PPLoader reads USB before HDD. With `recovery_usb` set, `known-good save` keeps the stick current and `status` checks it |
| Low disk space noticed | `status` warns when the hard drive or built-in memory runs low |

`status` says "Ready to play" when the console matches known-good.

## A modding round

```powershell
python -m xbdsm session start --note "try tilt 0x28"
python -m xbdsm patch anylink-guitar AnyLink360.xex test.xex --set tilt_on=0x28
python -m xbdsm deploy test.xex
# reboot the console, test, back to Aurora
python -m xbdsm log
python -m xbdsm rollback          # or deploy another build
python -m xbdsm session end       # then reboot: normal setup again
```

## Remote control

Aurora's FTP server takes `SITE` commands, so these need nothing extra on the console:

- `reboot`: reboot and wait until the console is back (FTP went down and answers again); with
  AnyLink installed, also until its log shows a new boot
- `deploy FILE --reboot`, `session end --reboot`: change, then reboot and confirm
- `launch GAME`, `aurora restart | rescan | info | md5 PATH`

During a session (xbdm is added to pploader.ini by `session start`; `debug_plugin` in the config),
`remote` talks to the debug monitor on TCP 730: `ping`, `modules`, `quit` (game back to Aurora), `peek ADDR:LEN`,
`poke ADDR VALUE [--type u32]` (RAM only), `screenshot [out.png]`, `raw CMD`. xbdm has no password: anyone on the LAN can use it, and the
console must stay off Xbox Live while it's loaded. Outside sessions it isn't loaded.

`session keep` makes the current setup the new known-good; `known-good list` and
`known-good use NAME` switch back to an earlier one (then `restore` and `reboot`).

## Checking screens

```powershell
python -m xbdsm remote screenshot ref.png              # once, on the screen you want
python -m xbdsm remote expect ref.png --timeout 20     # exit 0 when the console shows it
```

`expect` compares small thumbnails (mean difference per channel, 0-255; dark areas in both
are left out, so two black screens don't count as a match). The same screen scores under ~9
and different screens 25 and up; `--within 15` is the default and `--region x,y,w,h` checks
only part of the screen. It saves the closest screenshot in `~/.xbdsm/shots/` either way.
`smoke --save-refs DIR` records each game's reference screen; `smoke --refs DIR` then checks
every game reaches it.

## Finding values in memory

```powershell
python -m xbdsm remote search start 3 --type u32       # lives left: 3
python -m xbdsm remote search next 2                   # after losing one
python -m xbdsm remote search next changed             # or unchanged / up / down
python -m xbdsm remote poke 0x40ABC123 9 --type u32
```

Scans the game's writable memory (default 0x40000000-0x90000000, `--range LO-HI`), keeps the
candidates in `~/.xbdsm/search.json` and narrows them. Pokes are RAM only.

## Console log (like adb logcat)

```powershell
python -m xbdsm remote log                      # until Ctrl+C; during a session
python -m xbdsm remote log events.log --level verbose --seconds 60
python -m xbdsm remote log --json               # one JSON object per event
```

Streams the debug monitor's events: debug output (`D`, from plugins, homebrew and debug builds;
retail games have theirs compiled out), crashes (`E`: exceptions, rips, asserts, with the
address as module+offset), title changes and module loads (`I`), and with `--level verbose`
every thread start and end (`V`). It keeps going across reboots and game changes. The exit
code is 1 if any crash event arrived. `test --game` and `smoke` record it for each game
(`<game>_events.log` in the run folder) and fail a game that raised one.

## GDB

```powershell
python -m xbdsm remote gdb                      # during a session; 127.0.0.1:2159
gdb-multiarch -ex "set endian big" -ex "target remote 127.0.0.1:2159"
```

A GDB remote-protocol server over the debug monitor. GDB gets the target description
(`powerpc:common64`, big-endian), every thread named with its start as module+offset
(`info threads`), registers, memory reads and writes, disassembly (`x/20i $pc`), and
`monitor modules | threads | where ADDR`. From WSL, run it with `--bind <the PC's WSL address>`
(Ubuntu: `sudo apt install gdb-multiarch`); `--bind 0.0.0.0` opens it to the whole LAN.

It is read-only run control: the console keeps running and registers are a snapshot.
Breakpoints, stepping and halting are refused. On a softmodded (retail kernel) console xbdm's
breakpoints stop a thread where xbdm can't see or resume it, and `stop` without a registered
debugger can't be undone; both froze the console in testing. A thread waiting in the kernel
has only its saved registers (r1, r14-r31, cr, lr, pc); the rest show as unavailable.

## Hangs and crashes

During `test --game` and `smoke`, the GPU fence is watched for the whole play time; a game
that stops drawing for 6 s fails, and like a game that's gone, it leaves `diag-HHMMSS/` in the
run folder: a screenshot, every thread's instruction pointer and return address as
module+offset, the module list and the plugin log.

## Testing a build

```powershell
python -m xbdsm test build.xex --game "Guitar Hero III" --end
```

Checks the file, opens a session, deploys, reboots, and confirms AnyLink loaded, the boot log
has no errors and the bytes the build changes are live in RAM. With `--game` it then launches
the game, checks AnyLink saw it start, takes screenshots, checks the log and quits to Aurora.
A failure restores the known-good setup and reboots; `--end` does that on a pass too (without
it a passing build stays on for play-testing). Each run's logs, screenshots and report.json
go to `~/.xbdsm/runs/`.

## Smoke test: every game

```powershell
python -m xbdsm smoke                       # all installed games; or: smoke "Guitar Hero 5"
```

With whatever is deployed (the normal setup, or a test build after `test`): opens a session
and reboots if the debug monitor isn't loaded, then for each game launches it, checks it
started and AnyLink saw it, measures the frame rate, takes two screenshots, checks the log and
quits to Aurora. Then it restores the normal setup and reboots (`--stay` keeps the session).
The numbers come from whatever screen the game is on after launch (often an intro video or a
loading screen). Nothing in it needs AnyLink: with AnyLink loaded it also checks AnyLink saw
the game and its log stayed clean. Screenshots handle 8-bit and 10-bit (Halo 3) frame buffers.

## Controller input, any setup

```powershell
python -m xbdsm remote press --hook "a,wait:2000,start"     # during a session
python -m xbdsm remote record run.json --seconds 30          # play; every change is kept
python -m xbdsm remote replay run.json
python -m xbdsm remote hook uninstall                        # or reboot
```

`--hook` and `record`/`replay` install a small hook into RAM over xbdm, with no plugin and
nothing on disk: XamInputGetState (what games poll) and XamInputGetCapabilities (whether a
controller is plugged in) go through a routine in the unused end of xam's code, which answers
for the chosen player (`--user`) from a block in xbdm's unused data, or records that player's
real input, and otherwise runs the original. Each function is switched over with one 4-byte
write, and whatever started it (another plugin's own hook) still runs. It works in games, not
in Aurora or the system's own screens (sign-in, guide), which read controllers another way.
Recording needs a real controller for that player; the ring holds 32 changes, read every 50 ms.

## Controller input with AnyLink (test builds)

`anylink-inject` (apply after `anylink-guitar`) presses buttons through AnyLink, including in
Aurora and the system's own screens:

```powershell
python -m xbdsm patch anylink-inject guitar.xex inject.xex
python -m xbdsm test inject.xex                      # stays on: a test session
python -m xbdsm remote press "right,right,a,wait:2000,green+down"
python -m xbdsm session end --reboot                 # normal setup back
```

It hooks AnyLink's XamInputGetState hook (what games poll) and its kernel XInputdReadState
hook (every controller read; XAM builds keystrokes from these, which Aurora and "press any
button" screens use). The kernel path rides on a real controller, so one must be switched on, unless you use
`--virtual`: that plugs in a controller of its own (AnyLink's keyboard-and-mouse pad source,
answered from the input block), on the next free player, and unplugs it afterwards. The real
guitar is untouched in that mode.

```powershell
python -m xbdsm remote press --virtual "green,wait:3000,green,down,down"
```
The input block switches itself off unless refreshed, so a dead script can't hold a button.
Frets: green a, red b, yellow y, blue x, orange lb; strum is up/down.

The guitar patch's settings (`patch --list`): `tilt_on` / `tilt_off` (tilt thresholds), and
`whammy_min` / `whammy_max`, which stretch the guitar's whammy byte range over the full stick
for guitars whose whammy doesn't reach 255 (the Riffmaster's tops out near 210).

`python -m xbdsm guitar-check` (same test build) watches the real guitar's readings without
changing them and prompts for each control: frets one at a time, strum, whammy, tilt, Start,
Select. Controls count in any order; it reports which never arrived.

## Frame rate

```powershell
python -m xbdsm remote fps 15          # during a session, while a game runs
```

Two counters: the GPU's swap fence, found automatically for whichever game is running (works
for any game, with or without AnyLink), and AnyLink's VdSwap hook when AnyLink is loaded (exact
frame-to-frame times: median, p90, p99, max). Use it to compare builds or
settings on the same scene; a song's scenes vary, so alternate A/B rounds.

## Box art

```powershell
python -m xbdsm aurora art "Guitar Hero 5" cover.jpg   # needs: pip install pillow numpy
python -m xbdsm aurora restart
```

Writes the game's `GC<TitleID>.asset` (900x600 DXT5, Aurora's own layout) and keeps the old one
in `~/.xbdsm/art-backup/`. The only Aurora files the tool may write are `.asset` art files in
a game's GameData folder. Full wraparound covers: `http://xboxunity.net/Resources/Lib/CoverInfo.php?titleid=<TID>`,
then `http://assets.xboxunity.net/api/boxart/<CoverID>`.

## Other commands

- `games list | verify <game> | delete <game>`: installed games with names; `verify` streams a
  GOD package and checks it against its own SHA-1 hash tree; `games content [<game>]` lists
  saves, DLC, title updates and demos per game (owners as "shared" or "profile N")
- `games install-dlc FILE|FOLDER...`: copies DLC packages to the shared Content folder
  (`<TitleID>/00000002/`, found from each package's own header; anything that isn't DLC is
  refused), checked by CRC; then `aurora rescan`. DLC that needs a license still needs one
- `check file.xex`: would the console load it?
- `patch --list`: named binary patches (`xbdsm/patches/`). They find their patch points by
  code pattern (`xbdsm/sigs.py`), so they can follow the code into another AnyLink build, and
  refuse when that code changed
- `builds`: every build deployed, kept locally
- `ls`, `pull`, `push`: FTP with CRC checks done on the console (XCRC)

## Tests

```powershell
python -m unittest discover tests
```

The AnyLink tests need AnyLink360 v5.3.0's `AnyLink360_PeerPressure.xex` saved as
`~/.xbdsm/fixtures/AnyLink360.xex` (or in `$env:XBDSM_FIXTURES`); they build the patched
variants from it. Without it they're skipped.

`test_guards.py` runs the safety rules against an in-memory fake console.
