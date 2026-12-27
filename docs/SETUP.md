# Setting up xbdsm

How to reproduce the setup xbdsm was built and tested on: a softmodded Xbox 360 S that plays
Guitar Hero with a modern USB guitar through AnyLink360, and a PC on the same LAN that mods and
tests it.

## What it was tested with

| Part | Version |
|---|---|
| Console | Xbox 360 S (Trinity), kernel 17559 |
| Softmod | PeerPressure, with pploader 1.2 (plugins) and its bundled xbdm.xex |
| Dashboard | Aurora 0.7b.2, FTP server on |
| Plugin | AnyLink360 v5.3.0, `AnyLink360_PeerPressure.xex` from its [GitHub release](https://github.com/Tupapa2712/AnyLink360/releases/tag/v5.3.0) |
| Guitar | PDP Riffmaster for Xbox (USB dongle `0e6f:0248`); RB4 Jaguar/Stratocaster use the same GIP path but weren't tested |
| Games | Guitar Hero II and III tested with the guitar; Guitar Hero 5 used for frame rate tests; DLC installed and seen in-game for GH2, GH3, GH World Tour and GH5 |
| PC | Windows 11, Python 3.13 (3.9+ should work), git |

Other softmods or exploits (RGH/JTAG, XeUnshackle) load plugins differently; AnyLink ships a
build for each, but xbdsm's paths and the patches were only tested with the PeerPressure one.

## Console layout

xbdsm's defaults (`xbdsm/config.py`) match this layout; change them in `xbdsm.json` if
yours differs.

| Path (FTP) | What |
|---|---|
| `/Hdd1/pploader.ini` | the plugin list: `Plugin1 = Hdd:\PeerPressure\AnyLink360.xex` |
| `/Hdd1/PeerPressure/AnyLink360.xex` | the AnyLink plugin (the guitar build, see below) |
| `/Hdd1/PeerPressure/xbdm.xex` | the debug monitor; on disk, but loaded only during sessions |
| `/Hdd1/PeerPressure/Dashboard/` | Aurora |
| `/Hdd1/Apps/AnyLink 360/` | AnyLink's settings (`config.ini`, `remap.ini`) and log |
| `/Hdd1/Games/` | installed games (GOD or extracted) |

Keep the console off Xbox Live: it is modded, and xbdm has no password.

## 1. The PC

```powershell
git clone https://github.com/NinjaStyle82/xbdsm
cd xbdsm
python -m pip install -e .[all]     # optional extras: capstone, pillow, numpy, pycryptodome
copy xbdsm.example.json xbdsm.json  # then fill in the console's address and FTP login
python -m xbdsm status
```

The core needs nothing outside Python's standard library. The extras add disassembly
(`capstone`), `aurora art` (`pillow`, `numpy`) and `xex-decrypt` (`pycryptodome`). `xbdsm.json` is ignored by git; settings can
also come from `XBDSM_HOST`, `XBDSM_USER`, `XBDSM_PASSWORD` and so on.

## 2. The guitar build of AnyLink

Download `AnyLink360_PeerPressure.xex` from the v5.3.0 release and check it:

```powershell
(Get-FileHash AnyLink360_PeerPressure.xex -Algorithm SHA256).Hash
# C57176AE694E7B9D8CF397B82878998BC54BA87DA38C7530A0C12A98C0FD629D
python -m xbdsm patch anylink-guitar AnyLink360_PeerPressure.xex AnyLink360.xex
(Get-FileHash AnyLink360.xex -Algorithm SHA256).Hash
# 75A827541177BFDA62EA8AC879DEE7233901D0895F6E8B79E018C6C99F68A70D
```

That second hash is the exact build used to play (CRC32 `64A35B8E`). The patch finds its
patch points by code pattern, so it may also apply to other AnyLink builds. It refuses when the
code it hooks has changed, and then the patch needs updating; it never guesses. Once
[AnyLink360 PR #69](https://github.com/Tupapa2712/AnyLink360/pull/69) is merged, AnyLink supports these
guitars itself and the patch isn't needed.

Guitar mapping: frets on A/B/Y/X/LB, strum on the d-pad, whammy on the right stick X, tilt
on the right stick Y (on at report byte 2 >= 0x30, off below 0x18), reported as an Xbox 360
Guitar Hero guitar (XInput subtype 7).

## 3. Record the normal setup

With the console in Aurora and the plugin working (install it once by FTP, or start from
AnyLink's own build):

```powershell
python -m xbdsm known-good save --note "first setup"
python -m xbdsm recovery-usb E:\ --overwrite      # a FAT32 USB stick, then plug it into the console
```

Set `"recovery_usb": "E:\\"` in `xbdsm.json` to keep that stick updated on every
`known-good save` (when it's plugged into the PC) and see its state in `status`.

To make the guitar build the normal setup:

```powershell
python -m xbdsm test AnyLink360.xex --game "Guitar Hero III"   # session, deploy, reboot, checks
python -m xbdsm session keep --note "AnyLink guitar build"       # becomes known-good
python -m xbdsm session end --reboot
python -m xbdsm status                                           # "Ready to play"
```

## 4. Tests

```powershell
mkdir $HOME\.xbdsm\fixtures
copy AnyLink360_PeerPressure.xex $HOME\.xbdsm\fixtures\AnyLink360.xex
python -m unittest discover tests
```

Without that file the AnyLink tests are skipped; the rest run anywhere, with no console.

## Debugger tools

Optional, for `remote gdb` and `remote trace` (see the README's Reverse engineering section).
Tested on Windows 11 with WSL Ubuntu 24.04.

| Tool | Version | Install |
|---|---|---|
| GDB | 15.1 (`gdb-multiarch`) | WSL: `sudo apt install gdb-multiarch` (Ubuntu's plain `gdb` has no PowerPC) |
| radare2 | 6.2.6 | the `.deb` from [its releases](https://github.com/radareorg/radare2/releases) (`sudo apt purge 'libradare2*' radare2` first: Ubuntu's 5.5 mis-reads the registers) |
| Ghidra | 12.2 | [its release](https://github.com/NationalSecurityAgency/ghidra/releases) zip; needs Java 25 (e.g. Eclipse Temurin 25; set `JAVA_HOME_OVERRIDE` in `support/launch.properties` if Ghidra doesn't find it) |
| XEXLoaderWV | 12.2 | the [release](https://github.com/zeroKilo/XEXLoaderWV/releases) matching the Ghidra version, unzipped into `Ghidra/Extensions/` |

From WSL the PC is reachable at its WSL-facing address (`ip route` in WSL: the default gateway,
e.g. `172.27.192.1`), so start the server with `python -m xbdsm remote gdb --bind <that address>`.

Ghidra's live debugger, with Ghidra on Windows and gdb in WSL:

1. Install Ghidra's gdb agent into the Python gdb uses (in WSL):
   `pip3 install --user --break-system-packages --no-deps <ghidra>/Ghidra/Debug/Debugger-rmi-trace/pypkg/dist/{protobuf-*,ghidratrace-*}.whl <ghidra>/Ghidra/Debug/Debugger-agent-gdb/pypkg/dist/ghidragdb-*.whl`
   (`psutil` too, from apt: `python3-psutil`)
2. In Ghidra's Debugger tool, Connections panel: "Accept" on the PC's WSL-facing address and a
   port, e.g. 15432
3. In WSL:

```bash
gdb-multiarch -q -ex "set pagination off" -ex "python import ghidragdb" \
  -ex "set architecture powerpc:common64" -ex "set endian big" \
  -ex "target remote 172.27.192.1:2159" \
  -ex "ghidra trace connect '172.27.192.1:15432'" -ex "ghidra trace start" \
  -ex "ghidra trace sync-enable" -ex "ghidra trace sync-synth-stopped"
```

For static analysis, `support/analyzeHeadless` imports a XEX without the GUI.

### Ghidra for AI agents (MCP)

[GhidraMCP](https://github.com/bethington/ghidra-mcp) 7.2.0 (built for Ghidra 12.2 exactly) lets an
agent such as Claude Code decompile, search, rename, retype and comment in the open Ghidra
program, which is how functions get labeled.

1. Unzip `GhidraMCP-7.2.0.zip` from its release into `Ghidra/Extensions/` (or File > Install
   Extensions), restart Ghidra, and tick GhidraMCPPlugin in the project window (File > Configure >
   Utility) and in the code browser when it offers the new plugin.
   `curl http://127.0.0.1:8089/check_connection` should answer `"status":"ok"`.
2. Install the bridge in its own environment and register it:

```powershell
python -m venv $HOME\tools\ghidra-mcp-bridge
& $HOME\tools\ghidra-mcp-bridge\Scripts\python.exe -m pip install ghidra_mcp_bridge-7.2.0-py3-none-any.whl
claude mcp add --scope user ghidra-mcp -- $HOME\tools\ghidra-mcp-bridge\Scripts\bridge-mcp-ghidra.exe
```

The bridge connects to whichever Ghidra is running with a program open; a new Claude Code
session picks up the tools.

### Symbol databases (Ghidra)

`remote dump-module`, `symbols build` and the scripts in `ghidra/` were built and checked with
Ghidra 12.2 and Java 25 (Temurin 25.0.5). The symbol files bundled in `xbdsm/data/symbols/` come from these builds
(module timestamp and checksum as xbdm's `modules` reports them; `symbols check` and
`XbdsmApplySymbols.java` compare the timestamp before applying by address):

| Game | Title ID | Module | Timestamp | Symbol file |
|---|---|---|---|---|
| Guitar Hero III | 415607F7 | default.xex, check 0x00a6e966 | 4876A81A | `xbdsm/data/symbols/415607F7.json` |
| Guitar Hero World Tour | 4156081A | default.xex | 48ED1A09 | `xbdsm/data/symbols/4156081A.json` |
| Guitar Hero 5 | 41560840 | default.xex | 4A429FFB | `xbdsm/data/symbols/41560840.json` |
| Guitar Hero II | 415607E7 | default.xex | 461B919F | `xbdsm/data/symbols/415607E7.json` (imports only) |
| Halo 3 | 4D5307E6 | default.xex, check 0x008245e1 | 46CA84B5 | `xbdsm/data/symbols/4D5307E6.json` (imports only) |
| Halo: Reach | 4D53085B | default.xex, check 0x00b85f1d | 4C4AAE66 | `xbdsm/data/symbols/4D53085B.json` (imports only) |

Import names come from `xbdsm/data/x360_exports.json`, generated from
[Xenia](https://github.com/xenia-project/xenia)'s `xboxkrnl_table.inc` and `xam_table.inc` at
commit 95a5c3ee250f80c3b9d139658649d9ffb6db3eec (BSD 3-clause; the license text is in the file).

Headless runs: a whole game needs more than the default 2 GB heap; set
`$env:GHIDRA_HEADLESS_MAXMEM = "12G"` (8G was enough for GHWT and GH5) before `analyzeHeadless`.
Ghidra holds a lock on an open project, so close the GUI (or use another project) first.
