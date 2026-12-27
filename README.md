# xbdsm: Xbox Build, Debug & Safe Modding

A toolkit for modding, testing and reverse engineering on a softmodded Xbox 360 (PeerPressure:
pploader plugins, Aurora's FTP server, the bundled xbdm debug monitor), over the LAN, built so
the console stays playable between sessions.

**Its main purpose is to let AI agents automate testing and modding.** Every step is a command
with a clear result (exit codes, verified checksums, screenshots, logs), so an agent can patch a
plugin, deploy it, reboot the console, drive a game with a virtual controller, check what
happened and roll back, without a person at the console. The safety rules exist so an agent
can't break the setup or touch saves while it works. It works for any game and plugin; the
AnyLink360 guitar setup it grew up on is one use of it.

## What you can do

| | |
|---|---|
| **Mod safely** | A recorded known-good setup, changes only inside sessions, saves backed up first, a write allowlist that keeps saves and system files out of reach, and one command back to "Ready to play". Each session keeps a [record](#session-records) of every command, its output and the builds it deployed |
| **Test builds hands-off** | `test build.xex --game X`: verify, deploy, reboot, check the plugin loaded and its patches are live in RAM, play, screenshot, check logs, roll back on failure. `smoke`: every installed game in one run |
| **Watch a running game** | A live event log like `adb logcat` (crashes named from the symbol database), screenshots and screen matching, frame rate from the GPU, hang reports with every thread's call stack |
| **Drive any game** | Press buttons, record and replay real play, through a RAM hook installed over xbdm: no plugin, nothing on disk |
| **Trace functions** | Frida-style tracepoints: log a function's arguments and caller on every call while the game keeps running |
| **See every file a game touches** | `remote files --launch GAME`: each open, read, write and lookup with its path, size and the code that asked, like Process Monitor. `--kernel` hooks the kernel itself before launch: the whole launch chain and the game's first files. `--stack --html` (or `report`) makes a [report page](#capture-reports) with a timeline, call tree and file table |
| **Debug with GDB, radare2, Ghidra** | A GDB remote-protocol server over xbdm; radare2 and Ghidra's debugger connect through it. Ghidra (with an XEX loader) shows the same addresses as the console |
| **Find and change values** | Cheat-engine-style memory search (`search start 3`, `next 2`, `next changed`) and pokes, RAM only |
| **Patch XEX files in Python** | A small PowerPC assembler, patches that find their patch points by code pattern, page-hash re-signing, and a check that the console would load the result |
| **Share game fixes** | `xex-patch fix.json default.xex`: a few lines of JSON anyone applies to their own copy of a game (encrypted and LZX files converted first). Published patches live in [xbdsm-patches](https://github.com/NinjaStyle82/xbdsm-patches), starting with a ~20% frame-rate fix for Quake 4 |
| **Manage games and DLC** | Installed games with real names, GOD package verification, DLC installs checked by CRC, box art in Aurora's own format |

```powershell
git clone https://github.com/NinjaStyle82/xbdsm
cd xbdsm
python -m pip install -e .[all]       # core: standard library only; extras for art/disassembly
copy xbdsm.example.json xbdsm.json    # the console's address and Aurora FTP login
python -m xbdsm status                # "Ready to play"
```

**[docs/STATUS.md](docs/STATUS.md)** is where the project stands: what works and was checked on
the console, open goals, and hazards learned the hard way.

**[docs/SETUP.md](docs/SETUP.md)** covers the whole setup it was tested on: console, softmod and
dashboard versions, where files go, how to rebuild the exact guitar build of AnyLink from its
release (with checksums), and the debugger tools. Local state (known-good copies, every deployed
build, pulled logs, save backups, run reports) lives in `~/.xbdsm`. FTP only answers while the
console is in Aurora; a running game turns it off.

## A quick tour

```powershell
python -m xbdsm session start --reboot              # saves backed up, debug monitor loaded
python -m xbdsm launch "Guitar Hero III"
python -m xbdsm remote log                          # live events, Ctrl+C to stop
python -m xbdsm remote press --hook "a,wait:2000,start"
python -m xbdsm remote screenshot now.png
python -m xbdsm remote trace xam:XamInputGetState --seconds 5    # every call the game makes to it
python -m xbdsm remote quit                         # back to Aurora
python -m xbdsm remote files --launch "Guitar Hero III" --seconds 30 --html files.jsonl  # every file it loads, as a page
python -m xbdsm remote gdb                          # then: gdb-multiarch -ex "target remote 127.0.0.1:2159"
python -m xbdsm session end --reboot                # known-good back, "Ready to play"
```

What the trace prints, from the real console (GH3 polls all four controllers each frame):

```
tracing xam#401 at default.xex+0x8BB17C (routine at 828CFE70)
       0.0 ms  xam#401          r3=0 r4=0 r5=7004B8A0 r6=2  from default.xex+0x252F04
       0.0 ms  xam#401          r3=1 r4=0 r5=7004B8A0 r6=B030  from default.xex+0x252F04
      16.6 ms  xam#401          r3=0 r4=0 r5=7004B8A0 r6=2  from default.xex+0x252F04
...
xam#401: 1200 calls
tracepoints removed
```

## Keeping the console playable

The console is also for playing, so modding never leaves it changed by accident:

| Rule | How |
|---|---|
| A recorded normal setup | `known-good save` keeps pploader.ini, every plugin it loads, and AnyLink's settings, byte for byte |
| Plugin changes only in a session | `deploy`, `rollback` and pushes to plugins or pploader.ini are refused without `session start` |
| One command back to normal | `session end --reboot` restores the known-good files, checks them on the console and reboots |
| Saves, profiles, Aurora, system files can't be touched | every upload, delete and rename goes through an allowlist (plugin .xex/.ini, pploader.ini, AnyLink's folder, game installs, DLC); a folder delete checks every file inside first |
| No broken plugin reaches the console | `deploy` refuses an XEX whose page hashes or header digest are wrong (the loader would reject it) |
| No wrong game deleted | `games delete` needs the game's name typed, checked against Aurora's database, and keeps the game's saves and DLC |
| Saves backed up before any change | `session start` copies every profile and game save (hard drive and built-in memory) to `~/.xbdsm/saves/`, read-only; `saves backup / list / diff` by hand |
| No open debug port while playing | xbdm is loaded only during sessions: `session start` adds it (`--reboot` to load it now), `session keep` leaves it out of the known-good, `session end` removes it |
| Nothing in RAM outlives a session | the input hook, tracepoints and pokes live in RAM only; `session end --reboot` clears them |
| A way back if a plugin hangs boot | `recovery-usb E:\` writes the known-good pploader.ini to a USB stick; PPLoader reads USB before HDD. With `recovery_usb` set, `known-good save` keeps the stick current and `status` checks it |
| Low disk space noticed | `status` warns when the hard drive or built-in memory runs low |

`status` says "Ready to play" when the console matches known-good. `session keep` makes the
current setup the new known-good; `known-good list` and `known-good use NAME` switch back to an
earlier one (then `restore` and `reboot`).

## Modding and testing

### A modding round

```powershell
python -m xbdsm session start --note "try tilt 0x28"
python -m xbdsm patch anylink-guitar AnyLink360.xex test.xex --set tilt_on=0x28
python -m xbdsm deploy test.xex --reboot
python -m xbdsm log                    # the plugin's log
python -m xbdsm rollback               # or deploy another build
python -m xbdsm session end --reboot   # normal setup again
```

### Session records

Every session keeps a record in `~/.xbdsm/sessions/<start time>/`, including the sessions `smoke`
and `test` open on their own. Each xbdsm command run while the session is open is added with
what it printed, its exit code, how long it took and the files it made: run folders and hang
reports are linked where they are, small files written elsewhere (captures, their pages,
screenshots) are copied in. Builds that `deploy` or `test` put on the console get their SHA-256.

```powershell
python -m xbdsm session list                  # every record: commands, failures, how it ended
python -m xbdsm session show                  # the open or latest record's page
python -m xbdsm session show 20261225-20      # one by its start
```

The record's `index.html` is updated after every command: how the session ended, the builds,
every command (failed ones opened, with their output and links to the pages they made) and a
gallery of the screenshots. `repeat.ps1` lists the commands as a script to read or run again;
session start and end are left as comments in it. Nothing in a record comes from the console
beyond what the commands printed and saved.

### Testing a build

```powershell
python -m xbdsm test build.xex --game "Guitar Hero III" --end
```

Checks the file, opens a session, deploys, reboots, and confirms AnyLink loaded, the boot log
has no errors and the bytes the build changes are live in RAM. With `--game` it then launches
the game, checks AnyLink saw it start, records the event log, takes screenshots, checks the log
and quits to Aurora. A failure restores the known-good setup and reboots; `--end` does that on a
pass too (without it a passing build stays on for play-testing). Each run's logs, screenshots
and report.json go to `~/.xbdsm/runs/`.

### Smoke test: every game

```powershell
python -m xbdsm smoke                       # all installed games; or: smoke "Guitar Hero 5"
```

With whatever is deployed (the normal setup, or a test build after `test`): opens a session
and reboots if the debug monitor isn't loaded, then for each game launches it, checks it
started, records its events, measures the frame rate, takes two screenshots, checks the log and
quits to Aurora. A game that crashes or stops drawing fails. Then it restores the normal setup
and reboots (`--stay` keeps the session). Nothing in it needs AnyLink: with AnyLink loaded it
also checks AnyLink saw the game and its log stayed clean. Screenshots handle 8-bit and 10-bit
(Halo 3) frame buffers. `--save-refs DIR` records each game's reference screen; `--refs DIR`
then checks every game reaches it.

```powershell
python -m xbdsm smoke --skip-intro --save-refs ~/.xbdsm/refs   # references on title screens
python -m xbdsm smoke --refs ~/.xbdsm/refs                      # later: every game must match
```

Intro movies make poor references (a screenshot catches a different frame each time).
`--skip-intro` presses START through the RAM input hook until the screen holds still for 5 s
(at most 6 presses), which lands on a game's title screen or menu. Games saved that way are
listed in `skip_intro.json` beside the references, and a later `--refs` run skips their intros
by itself. The hook reaches only the game, never sign-in or system screens.

A title screen with a live background (Guitar Hero 5 plays a concert behind its menu) never
matches as a whole. `regions.json` beside the references limits the comparison to part of the
screen, in the reference's pixels (x, y, width, height):

```json
{"Guitar_Hero_5": [360, 648, 560, 36]}
```

That strip is GH5's "PLAY NOW / MAIN MENU" bar: two of its title screens differ by under 10
there, other games' screens by over 33 (a match is 15 or less).

### Remote control

Aurora's FTP server takes `SITE` commands, so these need nothing extra on the console:

- `reboot`: reboot and wait until the console is back (FTP went down and answers again); with
  AnyLink installed, also until its log shows a new boot
- `deploy FILE --reboot`, `session end --reboot`: change, then reboot and confirm
- `launch GAME` (GAME is a name, a folder or a title ID; for an extracted game the ID is read
  from its `default.xex` header once and cached), `aurora restart | rescan | info | md5 PATH`

During a session, `remote` talks to the debug monitor on TCP 730: `ping`, `modules`, `quit`
(game back to Aurora), `peek ADDR:LEN`, `poke ADDR VALUE [--type u32]` (RAM only),
`screenshot [out.png]`, `raw CMD`. xbdm has no password: anyone on the LAN can use it, and the
console must stay off Xbox Live while it's loaded. Outside sessions it isn't loaded.

## Watching a running game

### Console log (like adb logcat)

```powershell
python -m xbdsm remote log                      # until Ctrl+C; during a session
python -m xbdsm remote log events.log --level verbose --seconds 60
python -m xbdsm remote log --json               # one JSON object per event
```

Streams the debug monitor's events: debug output (`D`, from plugins, homebrew and debug builds;
retail games have theirs compiled out), crashes (`E`: exceptions, rips, asserts, with the
address as module+offset, plus the function's name when the game has a symbol file), title changes and module loads (`I`), and with `--level verbose`
every thread start and end (`V`). It keeps going across reboots and game changes. The exit
code is 1 if any crash event arrived.

### Checking screens

```powershell
python -m xbdsm remote screenshot ref.png              # once, on the screen you want
python -m xbdsm remote expect ref.png --timeout 20     # exit 0 when the console shows it
```

`expect` compares small thumbnails (mean difference per channel, 0-255; dark areas in both
are left out, so two black screens don't count as a match). The same screen scores under ~9
and different screens 25 and up; `--within 15` is the default and `--region x,y,w,h` checks
only part of the screen. It saves the closest screenshot in `~/.xbdsm/shots/` either way.

### Frame rate

```powershell
python -m xbdsm remote fps 15          # during a session, while a game runs
```

Two counters: the GPU's swap fence, found automatically for whichever game is running (works
for any game, with or without AnyLink), and AnyLink's VdSwap hook when AnyLink is loaded (exact
frame-to-frame times: median, p90, p99, max). Use it to compare builds or settings on the same
scene; a song's scenes vary, so alternate A/B rounds.

### Hangs and crashes

During `test --game` and `smoke`, the GPU fence is watched for the whole play time; a game
that stops drawing for 6 s fails, and like a game that's gone, it leaves `diag-HHMMSS/` in the
run folder: a screenshot, every thread's instruction pointer, return address and call stack,
the module list and the plugin log. `report.txt` is the readable version of `report.json`.
Addresses are module+offset, with the function's name first when the game has a symbol file.
`remote report` takes one on demand (during a session). From GH3 at its title screen:

```text
thread 0xF9000018  start 0x82372e28
  at      xboxkrnl.exe+0x35360
  lr      KeWaitForSingleObject+0x1DC (xboxkrnl.exe+0x332FC)
  #1      NtWaitForSingleObjectEx+0x64 (xboxkrnl.exe+0x4B1EC)
  #2      default.xex+0x138B14
  #3      default.xex+0x372F70
  #4      default.xex+0x4B2520
  #5      xboxkrnl.exe+0x35E58
```

Names come from the game's symbol file and from the kernel and xam themselves: their export
tables give each export's address (named from Xenia's tables) and their `.pdata` its size, so
a frame inside an export reads `KeWaitForSingleObject+0x1DC`. That's read from RAM once per
system build and cached in `~/.xbdsm/cache/` (about 20 s the first time). Frames in functions
neither names (the kernel's own internals, engine code not labeled yet) stay module+offset; in
this report 46 of 227 frames got names. A waiting thread's stack doesn't move, so it is walked from the saved r1, checking every frame the same way as `remote trace --stack`.

## Driving games

### Controller input, any setup

```powershell
python -m xbdsm remote press --hook "a,wait:2000,start"     # during a session
python -m xbdsm remote press --hook "ls=0:32767@3000,rs=32767:0@700"   # walk 3 s, turn (sticks: X:Y, triggers: rt=255)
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

### Controller input with AnyLink (test builds)

`anylink-inject` (apply after `anylink-guitar`) presses buttons through AnyLink, including in
Aurora and the system's own screens:

```powershell
python -m xbdsm patch anylink-inject guitar.xex inject.xex
python -m xbdsm test inject.xex                      # stays on: a test session
python -m xbdsm remote press "right,right,a,wait:2000,green+down"
python -m xbdsm remote press --virtual "green,wait:3000,green,down,down"
python -m xbdsm session end --reboot                 # normal setup back
```

It hooks AnyLink's XamInputGetState hook (what games poll) and its kernel XInputdReadState
hook (every controller read; XAM builds keystrokes from these, which Aurora and "press any
button" screens use). The kernel path rides on a real controller, so one must be switched on,
unless you use `--virtual`: that plugs in a controller of its own (AnyLink's keyboard-and-mouse
pad source, answered from the input block), on the next free player, and unplugs it afterwards.
The input block switches itself off unless refreshed, so a dead script can't hold a button.
Frets: green a, red b, yellow y, blue x, orange lb; strum is up/down.

The guitar patch's settings (`patch --list`): `tilt_on` / `tilt_off` (tilt thresholds), and
`whammy_min` / `whammy_max`, which stretch the guitar's whammy byte range over the full stick
for guitars whose whammy doesn't reach 255 (the Riffmaster's tops out near 210).
`python -m xbdsm guitar-check` (same test build) watches the real guitar's readings without
changing them and prompts for each control; it reports which never arrived.

## Reverse engineering

The 360 has no ASLR: every XEX loads at the base in its header (games at 0x82000000), and
system modules sit at the same address every boot. So an address from Ghidra, a trace, a crash
report or a GDB session means the same thing everywhere, and `module+offset` is stable between
runs.

### Tracepoints (Frida-style)

```powershell
python -m xbdsm remote trace SioDevice_Update --stack --seconds 1  # by name, with the call stack
python -m xbdsm remote trace default.xex+0x8BB17C --seconds 10    # a function by module+offset
python -m xbdsm remote trace xam:XamInputGetState,0x82123450 --args 6   # several at once
python -m xbdsm remote trace xam:XamInputGetState --json > calls.jsonl
python -m xbdsm remote trace 0x824ACE38 --launch "Guitar Hero III" --string r3   # from launch, with the path r3 points to
# what the kernel's title loader returned at each step, for a launch (set in Aurora first)
python -m xbdsm remote trace 0x8007D830,0x8007D62C --kernel --after --launch "HarissaCube 0.2.1"
```

Each call to a traced function logs its arguments (r3..r10 and f1), its caller and the time,
and the game never stops. When the game has a symbol file (see [Symbol databases](#symbol-databases-for-ghidra)),
functions can be named and callers show as names; otherwise they show as module+offset.
`xam:ORDINAL`, `xam:NAME` and `xboxkrnl:NAME` trace the running game's import thunks for that
export, i.e. every call the game makes to it (a bare export name works too).

`--after` traces return points instead: each address is the instruction right after a call
(`bl`), and r3 there is what the call returned, shown with its NTSTATUS name. `--kernel` sets the
tracepoints in Aurora, where they survive the launch that follows. Inside the kernel, `--after`
only works in the functions listed in `trace.KERNEL_AFTER_OK` (the title loader chain, by
kernel build); entries only on the Nt* file functions. This is how a refused homebrew launch
was traced to its cause:

```text
   1801.0 ms  after FUN_8007d528+0x104      r3=C000007B STATUS_INVALID_IMAGE_FORMAT
   1815.9 ms  after XexLoadExecutable+0x50  r3=C000007B STATUS_INVALID_IMAGE_FORMAT
```

`--stack` adds the call stack, once per call site:

```text
   182.9 ms  XamInputGetState r3=0 r4=0 r5=7004B8A0 r6=2  from SioDevice_Update+0x74
             stack of XamInputGetState:
               #0  XamInputGetState
               #1  SioDevice_Update+0x74                    82252F04
               #2  SioManager_ProcessDevicesTask+0x44       8215299C
               #3  default.xex+0x2C9188                     822C9188
               ...
```

The routine copies up to six return addresses from the back chain at the moment of the call,
so the stack is exact, not read later. It follows only a chain that moves up the stack by less
than 64 KB per frame and stays aligned, and stops at a zero; frames that aren't a return right
after a call (`bl`, `bctrl`) end the list. From Python:

```python
from xbdsm.symbols import Symbols
from xbdsm.trace import Tracer
syms = Symbols.for_module(x)                          # x: an xbdm connection; None if no file
with Tracer(x, symbols=syms, stack=True) as t:
    t.attach(t.resolve("SioDevice_Update"), name="input")
    for hit in t.hits(seconds=5):
        print(hit["name"], hex(hit["args"][0]), hit["caller"], [t.where(r - 4) for r in t.stack(hit)])
```

How: the function's first instruction becomes a branch (one atomic 4-byte write) to a small
routine in the unused end of a code section. At a function's entry r11 and r12 are scratch
registers, so the routine needs no stack: it claims a slot in a ring buffer with
`lwarx`/`stwcx.`, records the registers, runs the displaced instruction and jumps back. The PC
reads the ring every 50 ms; calls overwritten before then are counted, not silently lost. Free
space is found from the module's section table (stopping where the next section starts) and
test-written before use. Only function entries can be traced (checked), and Ctrl+C or the end
of `--seconds` restores every instruction and clears the routines.

### File monitor

Which files a game opens, reads, writes and looks for, and which of its functions asked: for
finding the file to replace in a mod, a missing DLC or patch file, or what loads during a
stutter. Tracepoints on the game's calls to the kernel's file functions, so nothing stops.

```powershell
python -m xbdsm remote files --launch "Guitar Hero III" --seconds 30   # start it, watch from load
python -m xbdsm remote files --seconds 60 files.jsonl                  # a running game; save events
python -m xbdsm remote files --opens-only --writes                     # no reads; add writes
```

The calls are collected in a 512-call ring borrowed from the kernel's allocator (system pool,
freed at the next reboot); with `--launch` it is set up in Aurora first, so watching starts
within half a second of the game loading. `--no-alloc` uses the game's spare space instead (a
few calls, fewer with `--stack`).

GH3 booting, from the real console (watching starts about 3 s after launch):

```text
     0.0 ms  open   GAME:\data\compressed\images\loadingscreens\boot_legal.img.xen  <- default.xex+0x4B0140
    71.8 ms  open   GAME:\data\compressed\pak\cutscene_infos.pak.xen  <- default.xex+0x4B0140
   121.6 ms  open   GAME:\data\compressed\zones\global.pak.xen  <- default.xex+0x4B0140
   ...
  2344.3 ms  open   GAME:\data\streams\streamall.fsb.xen  <- default.xex+0x4B0140
  4679.4 ms  open   GAME:\data\compressed\pak\axel_1.pak.xen  <- default.xex+0x4B0140

opens looks  reads      read writes             span read  file
    1     0      2   18.2 MB      0                        GAME:\data\compressed\zones\global.pab.xen
    1     0      1    8.9 MB      0                        GAME:\data\compressed\zones\global_sfx.pak.xen
    1     0     72    8.1 MB      0                        GAME:\data\movies\bik\atvi.bik.xen
    ...
```

**From the first instruction: `--kernel`.** The hooks go on the kernel's own file functions
instead of the game's calls to them, in memory that stays loaded when a game starts (the
kernel's and xbdm's spare space), so they are set in Aurora and the game is launched after.
Every caller shows up, so the launch itself becomes visible: the dashboard opening the package,
xam mounting it and loading `default.xex`, the title update probes, the softmod's sideload
files, the DLC and save folders being listed, then the game's very first files:

```powershell
python -m xbdsm remote files --kernel --opens-only --launch "Guitar Hero III" --seconds 30
python -m xbdsm remote files --kernel --only default.xex --launch GH3   # the game's calls only
```

```text
   0.3 ms  open   Hdd1:\Games\415607F7\00007000\BFCC8AF3D0425F04E5B6B7AA2C5FAD73  <- Aurora.xex+0x802D00
 787.1 ms  open   \Device\Package_94FB...\default.xex                     <- xam.xex+0xADD20
1325.6 ms  open   \Device\Package_94FB...\$TitleUpdateEmbedded\415607f7\tu00000002_00000000  <- xam.xex+0x90550
2189.7 ms  open   PeerPressure\SideLoading\415607f7.ini                     <- 0x801F1808
2443.9 ms  open   GAME:\data\compressed\compress.toc.xen                    <- default.xex+0x4B0140
2448.4 ms  open   GAME:\data\scripts\engine\engine_params.qb.xen             <- default.xex+0x4B0140
2461.7 ms  open   GAME:\data\compressed\pak\qb.pak.xen                       <- default.xex+0x4B0140
```

**A ring that holds the whole launch.** The spare space that survives a launch is small (a ring
of 8 calls), so `--kernel` first asks the kernel for 128 KB of its own memory: xbdm can only read
and write memory, so for one call it borrows xbdm's own thread. A one-shot routine goes on
`NtCreateFile` and acts only when xbdm is the caller; listing a folder over xbdm makes xbdm's
thread come through it, call `ExAllocatePoolWithTag`, leave the address in a mailbox and carry on
into `NtCreateFile` as if nothing happened. Then the routine is taken out. The memory survives
games starting and quitting and is freed by the next reboot (sessions end with one). With it the
ring holds 512 calls: a 30 s GH3 launch, 384 calls, none dropped (8 slots dropped about 250).
`--no-alloc` uses only the spare space. `NtClose` is left out unless `--closes` (everything
closes handles all the time). The kernel's code is restored when the command ends.

`--kernel` watches reads too (`--opens-only` to leave them out), so the launch shows the
kernel's loader reading `default.xex` (its header, then the image) before the game's own
reads. With `--no-alloc` it watches opens and lookups only: once, with the ring in spare section
space and the read function hooked, a launch stopped before xam opened `default.xex` and
launches failed until a reboot; with the ring in kernel memory it works (checked twice). To see the captured calls as a page, see [Capture reports](#capture-reports).

How: the path is copied by the tracepoint itself at the moment of the call (the game's string
is gone a moment later; every pointer is checked before it's followed), and so is a read's
file offset when the game gives one (GH3 reads straight through, so it doesn't). A read names
its file by handle; the handle an open wrote is read right after, or else the read is matched
to the most recent open on the same thread, marked `~`. Only the game's own calls are seen (its
import thunks), and anything it opens before watching starts (the first second or two) is missed.
`--launch` waits for the game on one debug-monitor connection, every 2 s: new connections opened
quickly while a game loads froze this console.

### Capture reports

A capture saved by `remote files` (the JSON lines file given as its last argument) can be turned
into one HTML page for people to read: what loaded when, which code asked for it, and every
file. The page is a single file with no network access needed: open it in any browser, attach it
to a bug report or keep it beside the capture.

```powershell
# capture with call stacks and write the page beside it (gh3.jsonl -> gh3.html)
python -m xbdsm remote files --kernel --stack --launch GH3 --seconds 30 --html gh3.jsonl
python -m xbdsm remote files --seconds 60 --html menu.jsonl             # a running game, with reads

# any saved capture, later, no console needed
python -m xbdsm report gh3.jsonl
python -m xbdsm report gh3.jsonl -o reports/gh3-launch.html --title "GH3 launch, TU2" --mask-profiles
```

![A capture report: summary, timeline and the functions that touch files](docs/images/files-report.png)

*A 30 s Guitar Hero III launch captured with `--kernel --stack`: 395 calls from 6 modules.*

What is on the page, top to bottom:

| Part | What it shows | Good for |
|---|---|---|
| **Summary** | Time captured, calls, distinct files, opens, lookups, reads (and writes), modules | A first look: did the game load what it should? |
| **Timeline** | One row per module, in the order they first made a call; in each row opens, lookups and reads/writes sit on their own line. The strip on top counts calls per moment. Drag across to zoom, **Busiest part** jumps to the shortest stretch holding 90% of the calls, **All** zooms back out. Hover a dot for the file, the time and the call stack | Seeing the launch order (dashboard, xam, kernel, plugins, game) and what loads during a stutter |
| **Who touches files** | Every function that calls the file API itself, busiest first: calls, the mix of opens/lookups/reads, how many files, when it first called, one example file. Sortable | Finding a game's own file layer, the function to trace or hook next |
| **Call tree** | Built from the copied stacks: the outermost frame first, down to the file. Calls from one function are one row; a run of functions with one caller each is merged into one row (`A › B › C`); a module tag marks where the code crosses into another module. Bars and numbers count calls | Following a load from the code that wanted it down to the path |
| **Files** | Every path, in the order first touched: opens, lookups, reads, bytes read, which modules and functions asked. Filter box, click a column to sort | Finding the file to replace in a mod, a missing DLC or update file (lookups with no open), the big reads |
| **Events** | Every call in order, filterable | The raw record, for anything the other parts don't answer |

**Reading the names.** Each stack frame is named as well as xbdsm can:

- `CFunc_LoadPak+0x1C`, `XamContentOpenPackageFile+0x38`: a real name, from the game's symbol
  file (see [Symbol databases](#symbol-databases-for-ghidra)) or the kernel's and xam's exports.
  Shown in bold.
- `FUN_824affe0`: a function with no name yet, found from its module's function table
  (`.pdata`, read from the console's memory once per build and cached) and named the way Ghidra
  names it, so it can be looked up there and renamed. Its calls still group together.
- `default.xex+0x4B0140`: an address inside a module with no function table entry.
- `no module`: code outside every loaded module (on this setup, the softmod's own code).

In a GH3 launch 13 of 2,142 frames were left as bare addresses. A better symbol file for a game
turns its `FUN_` rows into real names in every later report.

**Without `--stack`** the page still works: the timeline, files and events are the same, and the
call tree groups by the calling function only. `--stack` has been tested with `--kernel`, where
the ring is 128 KB of allocated memory; in the default mode the ring lives in the game's spare
space, so stacks there leave room for fewer calls.

**The capture file**, for your own scripts: one JSON object per call, in order.

| Field | Meaning |
|---|---|
| `t` | The console's time base (50 MHz) at the call; only differences matter |
| `kind` | `open`, `stat` (lookup), `read`, `write` or `close` |
| `call` | The kernel function, e.g. `NtCreateFile` |
| `path` | The file, as the caller wrote it (reads and writes: matched from the handle) |
| `length`, `offset`, `handle`, `matched` | Reads and writes: bytes, file offset when given, handle, and `~` when matched by thread rather than by handle |
| `caller`, `module` | The calling code, named, and the module it is in |
| `lr`, `sp` | The raw return address and stack pointer |
| `stack`, `stack_names`, `stack_modules` | With `--stack`: the last six return addresses, named, and their modules |

**Limits.** Stacks hold the last six frames, so the call tree's top level is the outermost of
those six, not the start of the thread. Paths are cut at 112 bytes. Captures can contain profile
folders (`Content\E0000...`): `--mask-profiles` replaces the ID with `PROFILE` in the page (the
capture file itself is left as it is).

### Run, hang and trace reports

`report` makes the same kind of page from everything else xbdsm saves. It works out what it was
given; no console needed. All pages share one look (light and dark, following the system), are
single files, and link to the screenshots and logs beside them.

```powershell
python -m xbdsm report ~/.xbdsm/runs/20261225-030206-smoke    # a smoke or test run folder
python -m xbdsm report ~/.xbdsm/runs/20261225-180136-report/diag-180136   # a hang report
python -m xbdsm report trace.jsonl                            # a saved trace
python -m xbdsm report gh3.jsonl --mask-profiles              # a file capture, profile IDs hidden
```

| Source | Made by | The page shows |
|---|---|---|
| Run folder (`report.json` with steps) | `test`, `smoke`; written as `report.html` automatically at the end of each run | PASS or FAIL, what failed first, a table comparing the games (frame rate, worst half second, frame time median and p99, dropped frames), then one card per game with its checks, frame numbers, screenshots and logs |
| Hang report folder (`report.json` with threads) | `remote report`, and `smoke`/`test` when a game stops responding; written automatically | The screen at the time, threads grouped by identical stack, with the ones that are not waiting first (in a hang, those are where to look) and, for waiting ones, which code is waiting; the modules; the text version |
| Trace (`remote trace ... --save trace.jsonl`) | `remote trace` with `--save` (add `--html` for the page at once) | Per traced function: calls over time, where it is called from, each argument register's values (and whether it is always the same), the distinct call stacks; then every call |
| File capture | `remote files` | See [Capture reports](#capture-reports) |

![A smoke run report: verdict, totals and frame rates per game](docs/images/run-report.png)

*A smoke run over six games, as `report` shows it.*

A thread counts as waiting when a wait function is near the top of its stack, or, in older
reports without kernel names, when it stopped at the same kernel address as two or more other
threads (the kernel's thread switch). Runs saved before frame rates were split into GPU-fence
and frame-time numbers show their single set of numbers.

```powershell
python -m xbdsm remote trace xam:XamInputGetState --stack --seconds 10 --save input.jsonl --html
```

### GDB, radare2 and Ghidra

```powershell
python -m xbdsm remote gdb                      # during a session; 127.0.0.1:2159
```

A GDB remote-protocol server over the debug monitor:

- **GDB** (`gdb-multiarch -ex "set endian big" -ex "target remote 127.0.0.1:2159"`): the target
  description (`powerpc:common64`), every thread named with its start as module+offset
  (`info threads`), registers, memory reads and writes, disassembly (`x/20i $pc`), and
  `monitor modules | threads | where ADDR`.
- **radare2** 6.x (`r2 -a ppc -b 64 -e cfg.bigendian=true -d gdb://127.0.0.1:2159`, then
  `drp ~/.xbdsm/r2-xbox360.profile`): radare2 doesn't take a PowerPC register layout from the
  server, so `remote gdb` writes a register profile for it. Memory, disassembly and registers
  work. Ubuntu's radare2 5.5 mis-reads the registers; use a current release.
- **Ghidra** 12.2 with [XEXLoaderWV](https://github.com/zeroKilo/XEXLoaderWV) loads a game's or
  plugin's XEX at its real address, so its listing matches the console byte for byte (checked
  against AnyLink in RAM). Ghidra's debugger connects through `gdb-multiarch` and Ghidra's own
  gdb agent: live memory, the selected thread's registers and stack. Its thread list shows only
  the selected thread so far.

From WSL, run the server with `--bind <the PC's WSL address>`; `--bind 0.0.0.0` opens it to the
whole LAN. See [docs/SETUP.md](docs/SETUP.md#debugger-tools) for installing the tools.

It is read-only run control: the console keeps running and registers are a snapshot.
Breakpoints, stepping and halting are refused: on a softmodded (retail kernel) console, xbdm's
breakpoints stop a thread where xbdm can't see or resume it, and `stop` without a registered
debugger can't be undone; both froze the console in testing. Tracepoints are the safe
replacement. A thread waiting in the kernel has only its saved registers (r1, r14-r31, cr, lr,
pc); the rest show as unavailable.

### Symbol databases for Ghidra

Names for a game's functions, kept as text and shipped with xbdsm
(`xbdsm/data/symbols/<TITLEID>.json`, one file per title, plus the shared kernel/xam export
names in `xbdsm/data/x360_exports.json`). xbdsm reads them itself (below), and Ghidra gets them
with a script, by address on the same build and by code hash (Ghidra's FunctionID) on
other games and title updates. Every name says where it came from and how sure it is, so a guess
never reads like a fact:

| source | what it means | confidence |
|---|---|---|
| `import` | an import thunk; its target found in the kernel's or xam's export table in RAM and named from [Xenia's tables](xbdsm/data/x360_exports.json) | certain |
| `engine-table` | the engine's own name for it: Neversoft's script engine registers every script-callable C function as a (name, function) pair, named here `CFunc_<script name>` | certain (high when one routine sits behind several names) |
| `string-xref` | named from the text it uses (an assert or log line naming itself, a source path) | as noted |
| `ai-guess` | an AI's reading of the decompiled code, strings and callers; names start with `ai_` | high / medium / low |
| `confirmed-live` | a guess checked on the console with `remote trace` (who calls it, with what) | high |

In Ghidra a name's source and confidence are function tags (`xbdsm.src.ai-guess`,
`xbdsm.conf.medium`) and a comment (`[xbdsm] ai-guess (medium): why`).

```powershell
# 1. dump the running game's image (decrypted, at its real address) and describe it
python -m xbdsm remote dump-module default.xex $HOME\.xbdsm\dumps\415607F7.bin --title 415607F7
# 2. start or update its symbol file from the dump: imports and the engine's name table
python -m xbdsm symbols build $HOME\.xbdsm\dumps\415607F7.bin --game "Guitar Hero III"
python -m xbdsm symbols check 415607F7
python -m xbdsm symbols list                          # what the database has
python -m xbdsm symbols lookup 415607F7 CFunc_LoadPak,82252EA0
```

`symbols build` writes into the bundled database (`--out` for elsewhere) and merges: names
already there win, so a rebuild never undoes labels made in Ghidra.

Naming functions from what a game was seen doing:

```powershell
# which functions call the kernel's file functions themselves, named or not
python -m xbdsm symbols from-capture gh3.jsonl 415607F7
# name one, with what showed it (kept in the file)
python -m xbdsm symbols name 415607F7 824AC460 CloseHandle --note "only direct NtClose caller..."
```

`from-capture` works from call sites in a `remote files` capture (any number of captures,
concatenated), finds each one's function in the module's `.pdata` table (cached the first time
the game was watched), and skips other modules loaded at the same address (Aurora). `name`
adds a `confirmed-live` entry by default (`--source`, `--confidence`), takes the function's size
from that table, and refuses to replace a name from a stronger source (`--force` to do it). GH3's
file layer found this way: `CreateFileA`, `ReadFile` and `CloseHandle` (XAPI, linked into the
game), plus `FindFirstFileA` and its helper, so captures and hang reports name them.
`FindFirstFileA` was confirmed with `remote trace --launch --string r3`: GH3 calls it once
at launch, for `GAME:\data\streams\streamall.fsb.xen`, to check the sound bank is there. A file in a folder named by
`$env:XBDSM_SYMBOLS` takes precedence over the bundled one, for your own labels.

The dump's `.json` lists the PE sections with their permissions, the `.pdata` function table,
the module timestamp and checksum, and every import thunk and import slot with its module,
ordinal and name. Then in Ghidra (`ghidra/`, Java scripts; put the folder on the script path):

| script | does |
|---|---|
| `XbdsmLoadDump.java` | after importing the `.bin` as Raw Binary (PowerPC:BE:64:A2ALT-32addr): image base, one memory block per section with its permissions, a function for every `.pdata` entry with its real extent, the compiler's register save/restore helpers (`__savegprlr_N`...), imports named |
| `XbdsmApplySymbols.java` | applies a symbol file, by default the bundled one for the program's title: by address on the same build, by FID hash otherwise (`[file.json] [address\|hash\|auto] [overwrite] [dry]`); user names are kept unless `overwrite` |
| `XbdsmExportSymbols.java` | writes the program's tagged names back to the symbol file (default the bundled one), with each function's FID hashes |
| `XbdsmBuildFid.java` | builds a FunctionID database (`.fidb`, default beside the bundled `.json`) from the tagged names (low-confidence guesses left out unless `all`); attach it under Tools > Function ID |

Headless, start to end (Ghidra 12.2; give it a big heap: `$env:GHIDRA_HEADLESS_MAXMEM = "12G"`):

```powershell
$g = "$HOME\tools\ghidra_12.2_PUBLIC\support\analyzeHeadless.bat"
& $g $HOME\tools\ghidra-projects xbdsm -import $HOME\.xbdsm\dumps\415607F7.bin -loader BinaryLoader `
    -loader-baseAddr 0x82000000 -processor PowerPC:BE:64:A2ALT-32addr -scriptPath ghidra `
    -preScript XbdsmLoadDump.java $HOME\.xbdsm\dumps\415607F7.json `
    -postScript XbdsmApplySymbols.java
```

The load script turns off one analyzer, "Non-Returning Functions - Discovered": each entry of
the register save/restore helpers falls into the next, Ghidra reads that as "never returns",
and then cuts almost every function short right after its prologue. `.pdata` gives the real
extents instead.

What's in the database now: Guitar Hero III (415607F7) with 1493 names (326 imports, 1129 from
the engine's script-function table, 2 from strings, 3 confirmed live, 33 AI guesses) and
`415607F7.fidb` built from them (hashes and names only, beside the `.json`); GH World Tour (4156081A, 1562 names) and
GH5 (41560840, 1930) from their own dumps, imports and engine table only.
Guitar Hero II (415607E7, 179), Halo 3 (4D5307E6, 290) and Halo: Reach (4D53085B, 299) have
their imports named only: their engines (Harmonix, Bungie) keep no table of script function
names in the retail builds (Halo 3's script names are stripped), so the rest is for labeling.

Checked with Ghidra's own Function ID analyzer (12.2, `415607F7.fidb` attached, Analysis > One
Shot > Function ID on the analyzed GH5 program): it named 14 GH5 functions. The 9 that GH5's
engine table also names are all right; the other 5 are AI-guess names (`ai_memset`,
`ai_memcpy`, and `ai_FMOD_System_CreateSound` on three similar functions), so treat those as
guesses there too. Few names carry across games because the engine was rebuilt between them;
each game's own engine table names far more.

From Python, for any module loaded on the console (the names follow the module if it loads
somewhere else, and a different build, e.g. after a title update, gets no names rather than
wrong ones):

```python
from xbdsm.symbols import Symbols, export_ordinal
s = Symbols.for_module(x, "default.xex", title="415607F7")   # x: an xbdm connection
s.name_at(0x82252EA0)              # 'SioDevice_Update+0x10'
s.address_of("CFunc_LoadPak")      # 0x8218B388
s.lookup(0x8218B388)[0]["source"]  # 'engine-table'
export_ordinal("xam.xex", "XamInputGetState")   # 401
```

**How much carries over between games.** Applying the GH3 database to the other two by FID hash
(a match needs the same hash in exactly one function on each side; 281 GH3 hashes are shared by
several functions and are skipped):

| | applied by hash | right (vs. that game's own engine table) | wrong | not checkable |
|---|---|---|---|---|
| GH World Tour | 11 of 1008 hashed | 7 | 0 | 4 (memcpy, memset, strstr, GetPlatformExtension) |
| GH5 | 38 of 1008 hashed | 33 | 1 (NodeArrayManUnload is ArchiveCancelLoading there) | 4 |

Little carries over: the engine was rebuilt between games (GHWT inlines the register saves
GH3 calls helpers for, and the same functions changed size), so the exact hashes differ. A
looser hash that masks addresses did not do much better (392 and 359 unique matches). Each
game's own engine table is the better source: GHWT has 1106 and GH5 1074 of GH3's script
function names, read directly from their dumps by `symbols build`. Names carried by hash keep a
note of where they came from and drop one confidence step.

### Finding values in memory

```powershell
python -m xbdsm remote search start 3 --type u32       # lives left: 3
python -m xbdsm remote search next 2                   # after losing one
python -m xbdsm remote search next changed             # or unchanged / up / down
python -m xbdsm remote poke 0x40ABC123 9 --type u32
```

Scans the game's writable memory (default 0x40000000-0x90000000, `--range LO-HI`), keeps the
candidates in `~/.xbdsm/search.json` and narrows them. Pokes are RAM only.

### Patching XEX files

- `patch --list`: named binary patches (`xbdsm/patches/`). They find their patch points by code
  pattern (`xbdsm/sigs.py`), so they can follow the code into another build, and refuse when
  that code changed
- `check file.xex`: would the console load it? (page hashes, header digest)
- `xbdsm/asm.py`: the PowerPC assembler the patches, the input hook and tracepoints are built with
- `xex-patch fix.json default.xex`: patch files for games, shareable without the game (see
  *Games and content*); published ones in [xbdsm-patches](https://github.com/NinjaStyle82/xbdsm-patches)

## Games and content

- `games list | verify <game> | delete <game>`: installed games with names; `verify` streams a
  GOD package and checks it against its own SHA-1 hash tree; `games content [<game>]` lists
  saves, DLC, title updates and demos per game (owners as "shared" or "profile N")
- `games install-dlc FILE|FOLDER...`: copies DLC packages to the shared Content folder
  (`<TitleID>/00000002/`, found from each package's own header; anything that isn't DLC is
  refused), checked by CRC and skipped if already there; then `aurora rescan`. DLC that needs a
  license still needs one
- `games install-folder FOLDER [NAME]`: copies homebrew or an extracted game from this PC
  (`default.xex` at the folder's top) to `Games/<NAME>`, every file checked by CRC; then
  `launch NAME` starts it, and `remote files --kernel --launch NAME` shows how far the loader
  gets with it
- `iso-extract game.iso [folder]`: the files of an Xbox / Xbox 360 disc image (XDVDFS), ready
  for `games install-folder`
- `xex-decrypt default.xex [out.xex]` (needs `pycryptodome`): an unencrypted copy of a devkit-
  or retail-encrypted XEX, hashes checked; LZX-compressed retail XEXs (most disc games) come out
  basic-compressed, so `xex.py` can patch them. PeerPressure refused dev-encrypted HarissaCube
  0.2.1 ("The game couldn't start"); its unencrypted copy runs. Quake 4's frame-rate patch
  (r_lod_shadows on by default, 20 -> 26 fps in a heavy scene) was made this way
- `xex-patch fix.json default.xex [out.xex]`: applies a patch file, a small JSON list of edits
  that find their own patch points (`{"pointer_to": "some_string"}`, `{"pattern": "7c 08 ?? a6"}`,
  or a fixed `{"address": ...}`, each plus an `offset`) and say what must be there first
  (`expect`) and what to write (`set`: a `word`, `bytes`, or a pointer to a `string`). A
  different build or an already-patched file is refused, nothing written; encrypted and LZX
  files are converted first. Share the patch file, not the game: anyone applies it to their own
  copy. Format in `xbdsm/xexpatch.py`; published patches (Quake 4 frame rate so far) are in
  [xbdsm-patches](https://github.com/NinjaStyle82/xbdsm-patches)
- `aurora art "Guitar Hero 5" cover.jpg` (needs `pillow numpy`; a title ID works too, for apps
  outside Games): writes the game's
  `GC<TitleID>.asset` (900x600 DXT5, Aurora's own layout) and keeps the old one in
  `~/.xbdsm/art-backup/`; then `aurora restart`. Full wraparound covers:
  `http://xboxunity.net/Resources/Lib/CoverInfo.php?titleid=<TID>`, then
  `http://assets.xboxunity.net/api/boxart/<CoverID>`

## Other commands

- `builds`: every build deployed, kept locally
- `ls`, `pull`, `push`: FTP with CRC checks done on the console (XCRC)
- `log`: AnyLink's log

## Tests

```powershell
python -m unittest discover tests
```

Everything runs without a console: the safety rules, the input hook, tracepoints and the GDB
server are tested against in-memory fakes (`test_guards.py`, `test_hook.py`, `test_trace.py`,
`test_gdbstub.py`, and the dump/symbol parsing in `test_symbols.py`). The AnyLink patch tests need AnyLink360 v5.3.0's
`AnyLink360_PeerPressure.xex` saved as `~/.xbdsm/fixtures/AnyLink360.xex` (or in
`$env:XBDSM_FIXTURES`); without it they're skipped.

## License

MIT (see [LICENSE](LICENSE)).
