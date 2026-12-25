"""Test-only: let xbdsm feed controller input to games over xbdm.

AnyLink360 v5.3.0 hooks XamInputGetState (xam export 401), the call every game's XInput
polling goes through; its hook starts at HOOK with `mflr r12`. This patch puts a check in
front of it: when the input block (in unused space after AnyLink's .data) is armed, a poll for
the block's player gets the block's state and ERROR_SUCCESS; otherwise AnyLink runs as built.

The block (all big-endian, written by xbdsm over xbdm):
  +0  magic   'INJ1' = armed, anything else = off
  +4  user    player index the input is for (0..3); polls for any player (0xFF) match too
  +8  budget  polls left; each injected poll takes one, at 0 the input switches itself off
              (so a script that dies can't leave a button held). The tool keeps it topped up.
  +12 packet  XINPUT_STATE.dwPacketNumber (the tool bumps it on every change)
  +16 wButtons (16 bits), bLeftTrigger, bRightTrigger
  +20 sThumbLX, sThumbLY
  +24 sThumbRX, sThumbRY
  +28 hits    polls answered from the block (the patch counts them)
  +32 mon_reads   controller reads seen (monitor)
  +36 mon_pad     the last real XINPUT_GAMEPAD read (12 bytes), before any injected state
  +48 mon_packet  its packet number
  +52 mon_ctx     its device context

magic 'VPD1' = virtual pad: AnyLink's keyboard-and-mouse pad source reports enabled and ready,
and its state comes from the block (buttons/sticks while budget lasts, neutral after). AnyLink
binds it as a controller of its own; writing anything else to the magic unplugs it. Needs no
real controller.

magic 'MON1' = monitor only: real reads are copied to mon_* and passed on unchanged.
With 'INJ1' they are copied too, then replaced.

Never part of a normal setup: deploy it inside a test session only.
"""
from ..asm import (MFLR_R0, MTLR_R0, Asm, addi, branch, cmplw, cmplwi, cmpwi, lhz, li, lis,
                   lwz, oris_, ori, stb, sth, stw, stwu)
from ..xex import Xex
from .anylink_sites import V530, sites

NAME = "anylink-inject"
DESCRIPTION = "test-only: controller input from xbdsm over xbdm (apply after anylink-guitar)"
DEFAULTS = {}

HOOK = 0x91DE02C0           # Hook_XamInputGetState: mflr r12 ; bl __savegprlr ...
HOOK_ORIG = 0x7D8802A6      # mflr r12
# Hook_XInputdReadState(ctx, DWORD *packet, XINPUT_GAMEPAD *pad, DWORD *unk): every controller
# read the system makes, games' and XAM's own (XAM turns these into keystrokes, which menus
# and "press any button" screens use). Needs a real controller connected to ride on.
KHOOK = 0x91DDF010
CAVE = 0x91DFF800           # zero padding after .text, after the guitar cave
CAVE_END = 0x91DFFF00
BLOCK = 0x91E78F80          # unused tail of .data's last page (.data ends 0x91E78F34)
MAGIC = 0x494E4A31          # 'INJ1'
MON_MAGIC = 0x4D4F4E31      # 'MON1'
VPD_MAGIC = 0x56504431      # 'VPD1'
KBM_ENABLED = 0x91D78CF8    # Kbm_IsEnabled():  lis r11,-0x6E1D ; lbz r10,0x1D38(r11) ...
KBM_READY = 0x91D7A930      # Kbm_IsReady():    lis r11,-0x6E1D ; addi ...
KBM_STATE = 0x91D7A898      # Kbm_GetPadState(HidPadState &out): mflr r12 ...
LIS_R11 = 0x3D6091E3        # lis r11, -0x6E1D
# HidPadState: u16 buttons, u32 raw@4, u8 LT@8, RT@9, s16 LX@10 LY@12 RX@14 RY@16,
# u8 hat@18 (0xFF centred), battery@19 (0xFF none), valid@20; 24 bytes
OFF_USER, OFF_BUDGET, OFF_PACKET, OFF_BTN, OFF_LSTICK, OFF_RSTICK, OFF_HITS = 4, 8, 12, 16, 20, 24, 28
OFF_MON_READS, OFF_MON_PAD, OFF_MON_PACKET, OFF_MON_CTX = 32, 36, 48, 52
BLOCK_SIZE = 64


POINTS = ("xinput_hook", "kread_hook", "kbm_enabled", "kbm_ready", "kbm_state")


def build_cave(at=None, orig=None):
    """at: patch points and free space (v5.3.0 if None); orig: the words the branches replace"""
    at = at or dict(V530, inject_cave=CAVE, block=BLOCK)
    orig = orig or {"xinput_hook": HOOK_ORIG, "kread_hook": HOOK_ORIG, "kbm_enabled": LIS_R11,
                    "kbm_ready": LIS_R11, "kbm_state": HOOK_ORIG}
    HOOK, KHOOK, BLOCK_ = at["xinput_hook"], at["kread_hook"], at["block"]
    a = Asm(at["inject_cave"])
    # r3 = user, r4 = flags, r5 = XINPUT_STATE* (NULL: a connection query). r10-r12 are free.
    a.la(11, BLOCK_)
    a.emit(lwz(12, 0, 11), lis(10, MAGIC >> 16), ori(10, 10, MAGIC & 0xFFFF), cmplw(0, 12, 10))
    a.bne(0, "orig")
    a.emit(lwz(12, OFF_USER, 11), cmplw(0, 3, 12))
    a.beq(0, "match")
    a.emit(cmplwi(0, 3, 0xFF))
    a.bne(0, "orig")
    a.label("match")
    a.emit(lwz(12, OFF_BUDGET, 11), cmplwi(0, 12, 0))
    a.beq(0, "orig")
    a.emit(addi(12, 12, -1), stw(12, OFF_BUDGET, 11))
    a.emit(lwz(12, OFF_HITS, 11), addi(12, 12, 1), stw(12, OFF_HITS, 11))
    a.emit(cmplwi(0, 5, 0))
    a.beq(0, "ok")                                  # connection query: connected
    a.emit(lwz(12, OFF_PACKET, 11), stw(12, 0, 5))
    a.emit(lwz(12, OFF_BTN, 11), stw(12, 4, 5))     # wButtons, LT, RT
    a.emit(lwz(12, OFF_LSTICK, 11), stw(12, 8, 5))
    a.emit(lwz(12, OFF_RSTICK, 11), stw(12, 12, 5))
    a.label("ok")
    a.emit(li(3, 0), 0x4E800020)                    # return ERROR_SUCCESS
    a.label("orig")
    a.emit(orig["xinput_hook"])                     # the instruction the branch replaced
    a.b(HOOK + 4)

    # ---- kernel read: run AnyLink's read, record it (monitor), put the block's state over it
    a.label("kread")
    a.la(11, BLOCK_)
    a.emit(lwz(12, 0, 11), lis(10, MAGIC >> 16), ori(10, 10, MAGIC & 0xFFFF), cmplw(0, 12, 10))
    a.beq(0, "kframe")
    a.emit(lis(10, MON_MAGIC >> 16), ori(10, 10, MON_MAGIC & 0xFFFF), cmplw(0, 12, 10))
    a.bne(0, "korig")                               # neither: straight through, no cost
    a.label("kframe")
    a.emit(stwu(1, -0x60, 1), MFLR_R0, stw(0, 0x50, 1), stw(4, 0x54, 1), stw(5, 0x58, 1),
           stw(3, 0x5C, 1))
    a.bl("korig")                                   # AnyLink's read (returns here)
    a.emit(lwz(4, 0x54, 1), lwz(5, 0x58, 1))
    a.emit(cmpwi(0, 3, 0))
    a.bne(0, "kdone")                               # read failed: no controller there
    a.emit(cmplwi(0, 5, 0))
    a.beq(0, "kdone")
    a.la(11, BLOCK_)
    # monitor: the real reading
    a.emit(lwz(12, OFF_MON_READS, 11), addi(12, 12, 1), stw(12, OFF_MON_READS, 11))
    for k in range(0, 12, 2):
        a.emit(lhz(12, k, 5), sth(12, OFF_MON_PAD + k, 11))
    a.emit(lwz(12, 0x5C, 1), stw(12, OFF_MON_CTX, 11))
    a.emit(cmplwi(0, 4, 0))
    a.beq(0, "kmon_done")
    a.emit(lwz(12, 0, 4), stw(12, OFF_MON_PACKET, 11))
    a.label("kmon_done")
    # inject only when armed with INJ1
    a.emit(lwz(12, 0, 11), lis(10, MAGIC >> 16), ori(10, 10, MAGIC & 0xFFFF), cmplw(0, 12, 10))
    a.bne(0, "kdone")
    a.emit(lwz(12, OFF_BUDGET, 11), cmplwi(0, 12, 0))
    a.beq(0, "kdone")
    a.emit(addi(12, 12, -1), stw(12, OFF_BUDGET, 11))
    a.emit(lwz(12, OFF_HITS, 11), addi(12, 12, 1), stw(12, OFF_HITS, 11))
    for k in range(0, 12, 2):                       # XINPUT_GAMEPAD, by halfwords
        a.emit(lhz(12, OFF_BTN + k, 11), sth(12, k, 5))
    a.emit(cmplwi(0, 4, 0))
    a.beq(0, "kdone")
    a.emit(lwz(12, OFF_PACKET, 11), oris_(12, 12, 0x4000), stw(12, 0, 4))
    a.label("kdone")
    a.emit(lwz(0, 0x50, 1), MTLR_R0, addi(1, 1, 0x60), 0x4E800020)
    a.label("korig")
    a.emit(orig["kread_hook"])                      # mflr r12, as at KHOOK
    a.b(KHOOK + 4)

    # ---- virtual pad: keyboard-and-mouse source answers from the block
    def vpd_check(fail):
        a.la(11, BLOCK_)
        a.emit(lwz(12, 0, 11), lis(10, VPD_MAGIC >> 16), ori(10, 10, VPD_MAGIC & 0xFFFF),
               cmplw(0, 12, 10))
        a.bne(0, fail)

    for name in ("kbm_enabled", "kbm_ready"):
        a.label(name)
        vpd_check(name + "_orig")
        a.emit(li(3, 1), 0x4E800020)                # true
        a.label(name + "_orig")
        a.emit(orig[name])                          # lis r11, ... as there
        a.b(at[name] + 4)

    a.label("kbm_state")
    vpd_check("kbm_state_orig")
    a.emit(li(12, 0))
    for k in range(0, 24, 4):
        a.emit(stw(12, k, 3))
    a.emit(lwz(12, OFF_BUDGET, 11), cmplwi(0, 12, 0))
    a.beq(0, "kbm_neutral")                         # budget spent: present, nothing held
    a.emit(addi(12, 12, -1), stw(12, OFF_BUDGET, 11))
    a.emit(lwz(12, OFF_HITS, 11), addi(12, 12, 1), stw(12, OFF_HITS, 11))
    a.emit(lhz(12, OFF_BTN, 11), sth(12, 0, 3))
    a.emit(lhz(12, OFF_BTN + 2, 11), sth(12, 8, 3))  # LT, RT
    for k in range(4):                               # LX LY RX RY
        a.emit(lhz(12, OFF_LSTICK + 2 * k, 11), sth(12, 10 + 2 * k, 3))
    a.label("kbm_neutral")
    a.emit(li(12, -1), sth(12, 18, 3))              # hat centred, no battery
    a.emit(li(12, 1), stb(12, 20, 3))               # valid
    a.emit(li(3, 1), 0x4E800020)
    a.label("kbm_state_orig")
    a.emit(orig["kbm_state"])                       # mflr r12, as at kbm_state
    a.b(at["kbm_state"] + 4)
    return a.link(), a.labels


def apply(x: Xex) -> dict:
    try:
        at = sites(x, POINTS)
    except ValueError as e:
        raise ValueError(f"not an AnyLink360 build this patch knows: {e}")
    orig = {n: x.word(at[n]) for n in POINTS}
    for n, want in (("xinput_hook", 0x7D8802A6), ("kread_hook", 0x7D8802A6), ("kbm_state", 0x7D8802A6)):
        if orig[n] != want:
            raise ValueError(f"{at[n]:08X} ({n}) is {orig[n]:08X}, expected mflr r12: already patched?")
    for n in ("kbm_enabled", "kbm_ready"):
        if orig[n] >> 16 != 0x3D60:
            raise ValueError(f"{at[n]:08X} ({n}) is {orig[n]:08X}, expected lis r11: already patched?")
    code, labels = build_cave(at, orig)
    cave, block = at["inject_cave"], at["block"]
    if cave + len(code) > at["cave_end"] - 0x100 or x.read(cave, len(code)) != bytes(len(code)):
        raise ValueError("input cave is not free")
    if not x.file_backed(cave, len(code)):
        raise ValueError("input cave lies in zero-fill")
    if block + BLOCK_SIZE > at["block_end"] or x.read(block, BLOCK_SIZE) != bytes(BLOCK_SIZE):
        raise ValueError("input block area is not free")
    x.write(cave, code)
    for n, lbl in (("xinput_hook", None), ("kread_hook", "kread"), ("kbm_enabled", "kbm_enabled"),
                   ("kbm_ready", "kbm_ready"), ("kbm_state", "kbm_state")):
        x.write(at[n], branch(at[n], cave if lbl is None else labels[lbl]))
    return {"cave": f"{cave:08X}", "cave_bytes": len(code), "block": f"{block:08X}",
            "kernel_hook": f"{labels['kread']:08X}"}
