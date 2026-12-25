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
| Games | Guitar Hero II and III tested with the guitar; Guitar Hero 5 used for frame rate tests |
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
python -m pip install -e .[all]     # optional extras: capstone, pillow, numpy
copy xbdsm.example.json xbdsm.json  # then fill in the console's address and FTP login
python -m xbdsm status
```

The core needs nothing outside Python's standard library. The extras add disassembly
(`capstone`) and `aurora art` (`pillow`, `numpy`). `xbdsm.json` is ignored by git; settings can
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
