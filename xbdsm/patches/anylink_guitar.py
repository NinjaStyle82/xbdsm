"""AnyLink360 v5.3.0 (PeerPressure build): start GIP guitars (PDP Riffmaster, RB4 Jaguar,
Stratocaster) and report them as an Xbox 360 Guitar Hero guitar (XInput subtype 7).

Mapping (tested in Guitar Hero II and III):
  buttons      report bytes 0-1 as is: frets on A/B/X/Y/LB, solo flag on LS, strum on d-pad
  whammy       right stick X = byte 3 * 257 - 32768
  tilt         right stick Y, a switch: on at byte 2 >= TILT_ON, off below TILT_OFF
  triggers     0 (a pickup value on LT made Guitar Hero II ignore the whammy)
"""
from ..asm import (Asm, MFLR_R0, MTLR_R0, OR, addi, andi_, branch, cmplw, cmplwi, lbz, lhz, li,
                   lwz, mr, mulli, rlwinm, slwi, sth, stb, stw, stwu)
from ..xex import Xex

NAME = "anylink-guitar"
DESCRIPTION = "AnyLink360 v5.3.0: GIP guitars as Xbox 360 Guitar Hero guitars"

BASE = 0x91D00000
CAVE = 0x91DFF700           # zero padding after .text (ends 0x91DFF6C0), same executable page
CAVE_END = 0x91E00000
XA_LOG = 0x91D8BD40         # xa_log(const char *fmt, ...)

HOOK_ID = 0x91D60C98        # identify: beq (not a gamepad -> don't start)
HOOK_IN = 0x91D60D40        # handle_input: cmplwi cr6,r5,14 (length check)
SUBTYPE_SITES = (0x91DDF914, 0x91DDF9C4)   # FillVirtualCapsEx / Std
ORIG = {
    HOOK_ID: 0x41820010,
    HOOK_IN: 0x2B05000E,
    0x91DDF914: 0x552907FA,  # rlwinm r9,r9,0,31,29: SubType = ((guitar?7:0) & ~2) + 1 = 6
    0x91DDF9C4: 0x552907FA,
}
SUBTYPE_PATCH = rlwinm(9, 9, 0, 0, 30)     # & ~1 instead: 7 -> 6, + 1 = 7 (GuitarAlternate)

DEFAULTS = {"tilt_on": 0x30, "tilt_off": 0x18, "diag": False}


def build_cave(tilt_on=0x30, tilt_off=0x18, diag=False):
    a = Asm(CAVE)
    # identify tail: r11 = gc->gamepad (from the class list), r23 = gc
    a.label("id")
    a.emit(cmplwi(0, 11, 0))
    a.bne(0, "id_start")
    a.emit(li(10, 2), stb(10, 0x33, 23))        # not a gamepad: start it as a guitar
    a.label("id_start")
    a.b(0x91D60C9C)                              # mr r3,r23 ; bl start_gamepad
    # handle_input: r3 = gc, r11 = data, r5 = len
    a.label("in")
    a.emit(lbz(10, 0x33, 3), cmplwi(0, 10, 2))
    a.beq(0, "guitar")
    a.emit(cmplwi(6, 5, 14))                     # original gamepad path
    a.blt(6, "fail")
    a.emit(cmplwi(0, 10, 0))
    a.beq(0, "fail")
    a.b(0x91D60D54)
    a.label("fail")
    a.b(0x91D60E0C)                              # li r3,-EINVAL ; return
    a.label("guitar")
    a.emit(cmplwi(6, 5, 7))
    a.blt(6, "fail")
    a.emit(lbz(9, 0, 11), lbz(8, 1, 11), slwi(8, 8, 8), OR(9, 8, 9), sth(9, 0x1F0, 3))
    a.emit(li(9, 0), sth(9, 0x1F4, 3))           # LT
    a.emit(li(9, 0), sth(9, 0x1F6, 3), sth(9, 0x1F8, 3), sth(9, 0x1FA, 3))   # RT, left stick
    a.emit(lbz(9, 3, 11), mulli(9, 9, 257), addi(9, 9, -32768), sth(9, 0x1FC, 3))  # whammy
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
        a.bl(XA_LOG)
        for lo_, hi_, lbl in ((8, 14, "fmt2"), (15, 21, "fmt3"), (22, 27, "fmt4")):
            a.emit(lwz(11, 0x64, 1), lwz(5, 0x68, 1), cmplwi(6, 5, hi_ + 1))
            a.blt(6, "diag_done")
            for r, off in zip(range(4, 11), range(lo_, hi_ + 1)):
                a.emit(lbz(r, off, 11))
            a.la(3, lbl)
            a.bl(XA_LOG)
        a.label("diag_done")
        a.emit(lwz(0, 0x7C, 1), MTLR_R0)
        a.emit(lwz(3, 0x60, 1), lwz(11, 0x64, 1), lwz(5, 0x68, 1), addi(1, 1, 0x80))
    a.label("report")
    a.emit(addi(4, 3, 0x1F0), lwz(10, 0x10, 3), cmplwi(6, 10, 0))
    a.b(0x91D60DEC)
    if diag:
        a.data("fmt1", "gip: guitar raw len %u: 2-7 %02x %02x %02x %02x %02x %02x\n")
        a.data("fmt2", "gip: guitar raw 8-14 %02x %02x %02x %02x %02x %02x %02x\n")
        a.data("fmt3", "gip: guitar raw 15-21 %02x %02x %02x %02x %02x %02x %02x\n")
        a.data("fmt4", "gip: guitar raw 22-27 %02x %02x %02x %02x %02x %02x\n")
    return a.link(), a.labels


def apply(x: Xex, tilt_on=0x30, tilt_off=0x18, diag=False) -> dict:
    if x.base != BASE:
        raise ValueError(f"load address {x.base:08X}, expected {BASE:08X}: not AnyLink360 v5.3.0")
    for va, w in ORIG.items():
        got = x.word(va)
        if got != w:
            raise ValueError(f"{va:08X} is {got:08X}, expected {w:08X}: not an unpatched "
                             "AnyLink360 v5.3.0 PeerPressure build")
    if not 0 < tilt_off <= tilt_on <= 0xFF:
        raise ValueError("need 0 < tilt_off <= tilt_on <= 255")
    code, labels = build_cave(tilt_on, tilt_off, diag)
    if CAVE + len(code) > CAVE_END or x.read(CAVE, len(code)) != bytes(len(code)):
        raise ValueError("code cave is not free")
    if not x.file_backed(CAVE, len(code)):
        raise ValueError("code cave lies in zero-fill, not stored in the file")
    x.write(CAVE, code)
    x.write(HOOK_ID, branch(HOOK_ID, labels["id"]))
    x.write(HOOK_IN, branch(HOOK_IN, labels["in"]))
    for va in SUBTYPE_SITES:
        x.set_word(va, SUBTYPE_PATCH)
    return {"cave": f"{CAVE:08X}", "cave_bytes": len(code),
            "tilt_on": tilt_on, "tilt_off": tilt_off, "diag": diag}
