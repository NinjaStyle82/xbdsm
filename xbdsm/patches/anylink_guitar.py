"""AnyLink360 v5.3.0 (PeerPressure build): start GIP guitars (PDP Riffmaster, RB4 Jaguar,
Stratocaster) and report them as an Xbox 360 Guitar Hero guitar (XInput subtype 7).

Mapping (tested in Guitar Hero II and III):
  buttons      report bytes 0-1 as is: frets on A/B/X/Y/LB, solo flag on LS, strum on d-pad
  whammy       right stick X = byte 3 * 257 - 32768; whammy_min/whammy_max stretch a smaller
               byte range over the full stick (clamped), for guitars that don't reach 255
  tilt         right stick Y, a switch: on at byte 2 >= TILT_ON, off below TILT_OFF
  triggers     0 (a pickup value on LT made Guitar Hero II ignore the whammy)
"""
from ..asm import (Asm, MFLR_R0, MTLR_R0, OR, addi, andi_, branch, cmplw, cmplwi, cmpwi, lbz, lhz, li,
                   lwz, mr, mulli, rlwinm, slwi, sth, stb, stw, stwu)
from ..xex import Xex
from .anylink_sites import V530, sites

NAME = "anylink-guitar"
DESCRIPTION = "AnyLink360 (v5.3.0; others by code pattern): GIP guitars as Xbox 360 Guitar Hero guitars"

# patch points (v5.3.0 addresses; other builds: anylink_sites finds them by code pattern)
#   id_hook      identify: beq (not a gamepad -> don't start); id_resume: mr r3,r23 ; bl start
#   in_hook      handle_input: cmplwi cr6,r5,14 (length check); in_resume / in_fail / in_report
#   subtype_ex/std  FillVirtualCapsEx / Std: rlwinm r9,r9,0,31,29:
#                SubType = ((guitar?7:0) & ~2) + 1 = 6
#   xa_log       xa_log(const char *fmt, ...) (diag only)
POINTS = ("id_hook", "id_resume", "in_hook", "in_resume", "in_fail", "in_report",
          "subtype_ex", "subtype_std", "xa_log")
ORIG = {"id_hook": 0x41820010, "in_hook": 0x2B05000E,
        "subtype_ex": 0x552907FA, "subtype_std": 0x552907FA}
CAVE = 0x91DFF700           # v5.3.0: zero padding after .text (ends 0x91DFF6C0)
HOOK_ID, HOOK_IN = V530["id_hook"], V530["in_hook"]
SUBTYPE_PATCH = rlwinm(9, 9, 0, 0, 30)     # & ~1 instead: 7 -> 6, + 1 = 7 (GuitarAlternate)

DEFAULTS = {"tilt_on": 0x30, "tilt_off": 0x18, "diag": False, "whammy_min": 0, "whammy_max": 0xFF}


def build_cave(tilt_on=0x30, tilt_off=0x18, diag=False, at=None, whammy_min=0, whammy_max=0xFF):
    at = at or dict(V530, guitar_cave=CAVE)
    a = Asm(at["guitar_cave"])
    # identify tail: r11 = gc->gamepad (from the class list), r23 = gc
    a.label("id")
    a.emit(cmplwi(0, 11, 0))
    a.bne(0, "id_start")
    a.emit(li(10, 2), stb(10, 0x33, 23))        # not a gamepad: start it as a guitar
    a.label("id_start")
    a.b(at["id_resume"])                            # mr r3,r23 ; bl start_gamepad
    # handle_input: r3 = gc, r11 = data, r5 = len
    a.label("in")
    a.emit(lbz(10, 0x33, 3), cmplwi(0, 10, 2))
    a.beq(0, "guitar")
    a.emit(cmplwi(6, 5, 14))                     # original gamepad path
    a.blt(6, "fail")
    a.emit(cmplwi(0, 10, 0))
    a.beq(0, "fail")
    a.b(at["in_resume"])
    a.label("fail")
    a.b(at["in_fail"])                            # li r3,-EINVAL ; return
    a.label("guitar")
    a.emit(cmplwi(6, 5, 7))
    a.blt(6, "fail")
    a.emit(lbz(9, 0, 11), lbz(8, 1, 11), slwi(8, 8, 8), OR(9, 8, 9), sth(9, 0x1F0, 3))
    a.emit(li(9, 0), sth(9, 0x1F4, 3))           # LT
    a.emit(li(9, 0), sth(9, 0x1F6, 3), sth(9, 0x1F8, 3), sth(9, 0x1FA, 3))   # RT, left stick
    if (whammy_min, whammy_max) == (0, 0xFF):
        a.emit(lbz(9, 3, 11), mulli(9, 9, 257), addi(9, 9, -32768), sth(9, 0x1FC, 3))  # whammy
    else:                                        # (byte - min) * k - 32768, clamped
        a.emit(lbz(9, 3, 11), addi(9, 9, -whammy_min), cmpwi(0, 9, 0))
        a.bge(0, "wh_pos")
        a.emit(li(9, 0))
        a.label("wh_pos")
        a.emit(mulli(9, 9, 65535 // (whammy_max - whammy_min)), addi(9, 9, -32768),
               cmpwi(0, 9, 0x7FFF))
        a.ble(0, "wh_ok")
        a.emit(li(9, 0x7FFF))
        a.label("wh_ok")
        a.emit(sth(9, 0x1FC, 3))
    # tilt with hysteresis: the previous RY says whether tilt is on
    a.emit(lbz(9, 2, 11), lhz(10, 0x1FE, 3), cmplwi(0, 10, 0))
    a.emit(li(10, tilt_on))
    a.beq(0, "tilt_cmp")
    a.emit(li(10, tilt_off))
    a.label("tilt_cmp")
    a.emit(cmplw(0, 9, 10), li(9, 0))
    a.blt(0, "tilt_lo")
    a.emit(li(9, 0x7FFF))
    a.label("tilt_lo")
    a.emit(sth(9, 0x1FE, 3))
    if diag:
        # while View is held, log each report's raw bytes 2..27
        a.emit(lhz(9, 0x1F0, 3), andi_(9, 9, 0x0008))
        a.beq(0, "report")
        a.emit(stwu(1, -0x80, 1), MFLR_R0, stw(0, 0x7C, 1))
        a.emit(stw(3, 0x60, 1), stw(11, 0x64, 1), stw(5, 0x68, 1))
        a.emit(mr(4, 5))
        for r, off in zip(range(5, 11), range(2, 8)):
            a.emit(lbz(r, off, 11))
        a.la(3, "fmt1")
        a.bl(at["xa_log"])
        for lo_, hi_, lbl in ((8, 14, "fmt2"), (15, 21, "fmt3"), (22, 27, "fmt4")):
            a.emit(lwz(11, 0x64, 1), lwz(5, 0x68, 1), cmplwi(6, 5, hi_ + 1))
            a.blt(6, "diag_done")
            for r, off in zip(range(4, 11), range(lo_, hi_ + 1)):
                a.emit(lbz(r, off, 11))
            a.la(3, lbl)
            a.bl(at["xa_log"])
        a.label("diag_done")
        a.emit(lwz(0, 0x7C, 1), MTLR_R0)
        a.emit(lwz(3, 0x60, 1), lwz(11, 0x64, 1), lwz(5, 0x68, 1), addi(1, 1, 0x80))
    a.label("report")
    a.emit(addi(4, 3, 0x1F0), lwz(10, 0x10, 3), cmplwi(6, 10, 0))
    a.b(at["in_report"])
    if diag:
        a.data("fmt1", "gip: guitar raw len %u: 2-7 %02x %02x %02x %02x %02x %02x\n")
        a.data("fmt2", "gip: guitar raw 8-14 %02x %02x %02x %02x %02x %02x %02x\n")
        a.data("fmt3", "gip: guitar raw 15-21 %02x %02x %02x %02x %02x %02x %02x\n")
        a.data("fmt4", "gip: guitar raw 22-27 %02x %02x %02x %02x %02x %02x\n")
    return a.link(), a.labels


def apply(x: Xex, tilt_on=0x30, tilt_off=0x18, diag=False, whammy_min=0, whammy_max=0xFF) -> dict:
    try:
        at = sites(x, POINTS)
    except ValueError as e:
        raise ValueError(f"not an unpatched AnyLink360 build this patch knows: {e}")
    for n, w in ORIG.items():
        got = x.word(at[n])
        if got != w:
            raise ValueError(f"{at[n]:08X} ({n}) is {got:08X}, expected {w:08X}: already patched?")
    if not 0 < tilt_off <= tilt_on <= 0xFF:
        raise ValueError("need 0 < tilt_off <= tilt_on <= 255")
    if not 0 <= whammy_min < whammy_max <= 0xFF or whammy_max - whammy_min < 0x40:
        raise ValueError("need 0 <= whammy_min < whammy_max <= 255, at least 64 apart")
    code, labels = build_cave(tilt_on, tilt_off, diag, at, whammy_min, whammy_max)
    cave = at["guitar_cave"]
    if cave + len(code) > at["cave_end"] or x.read(cave, len(code)) != bytes(len(code)):
        raise ValueError("code cave is not free")
    if not x.file_backed(cave, len(code)):
        raise ValueError("code cave lies in zero-fill, not stored in the file")
    x.write(cave, code)
    x.write(at["id_hook"], branch(at["id_hook"], labels["id"]))
    x.write(at["in_hook"], branch(at["in_hook"], labels["in"]))
    for n in ("subtype_ex", "subtype_std"):
        x.set_word(at[n], SUBTYPE_PATCH)
    moved = {n: f"{at[n]:08X}" for n in POINTS if at[n] != V530[n]}
    return {"cave": f"{cave:08X}", "cave_bytes": len(code), "moved_from_v5.3.0": moved or "none",
            "tilt_on": tilt_on, "tilt_off": tilt_off, "diag": diag,
            "whammy": f"{whammy_min}..{whammy_max}"}
