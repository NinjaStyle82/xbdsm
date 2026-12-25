# x360lab

Modding and testing toolkit for a PeerPressure Xbox 360 (pploader plugins, Aurora FTP).

```powershell
cd x360-lab
python -m x360lab status
```

Put the console's address and Aurora FTP login in `x360lab.json` (not committed; see
`x360lab/config.py`). Local state (known-good copies, every deployed build, pulled logs) lives
in `~/.x360lab`. FTP only answers while the console is in Aurora.

## Keeping the console playable

The console is also for playing, so modding never leaves it changed by accident:

| Rule | How |
|---|---|
| A recorded normal setup | `known-good save` keeps pploader.ini, every plugin it loads, and AnyLink's settings, byte for byte |
| Plugin changes only in a session | `deploy`, `rollback` and pushes to plugins or pploader.ini are refused without `session start` |
| One command back to normal | `session end` restores the known-good files and checks them on the console; reboot after |
| Saves, profiles, Aurora, system files can't be touched | every upload, delete and rename goes through an allowlist (plugin .xex/.ini, pploader.ini, AnyLink's folder, game folders) |
| No broken plugin reaches the console | `deploy` refuses an XEX whose page hashes or header digest are wrong (the loader would reject it) |
| No wrong game deleted | `games delete` needs the game's name typed, checked against Aurora's database |
| A way back if a plugin hangs boot | `recovery-usb E:\` writes the known-good pploader.ini to a USB stick; PPLoader reads USB before HDD |

`status` says "Ready to play" when the console matches known-good.

## A modding round

```powershell
python -m x360lab session start --note "try tilt 0x28"
python -m x360lab patch anylink-guitar AnyLink360.xex test.xex --set tilt_on=0x28
python -m x360lab deploy test.xex
# reboot the console, test, back to Aurora
python -m x360lab log
python -m x360lab rollback          # or deploy another build
python -m x360lab session end       # then reboot: normal setup again
```

## Other commands

- `games list | verify <game> | delete <game>`: installed games with names; `verify` streams a
  GOD package and checks it against its own SHA-1 hash tree
- `check file.xex`: would the console load it?
- `patch --list`: named binary patches (`x360lab/patches/`)
- `builds`: every build deployed, kept locally
- `ls`, `pull`, `push`: FTP with CRC checks done on the console (XCRC)

## Tests

```powershell
$env:X360LAB_FIXTURES = "<folder with AnyLink360.xex and AnyLink360_guitar_gh2t*.xex>"
python -m unittest discover tests
```

`test_guards.py` runs the safety rules against an in-memory fake console.
