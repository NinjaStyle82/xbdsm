"""Test-only: let x360lab feed controller input to games over xbdm.

AnyLink360 v5.3.0 hooks XamInputGetState (xam export 401), the call every game's XInput
polling goes through; its hook starts at HOOK with `mflr r12`. This patch puts a check in
front of it: when the input block (in unused space after AnyLink's .data) is armed, a poll for
the block's player gets the block's state and ERROR_SUCCESS; otherwise AnyLink runs as built.

The block (all big-endian, written by x360lab over xbdm):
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

magic 'MON1' = monitor only: real reads are copied to mon_* and passed on unchanged.
With 'INJ1' they are copied too, then replaced.

Never part of a normal setup: deploy it inside a test session only.
"""
from ..asm import (MFLR_R0, MTLR_R0, Asm, addi, branch, cmplw, cmplwi, cmpwi, lhz, li, lis,
                   lwz, oris_, ori, sth, stw, stwu)
from ..xex import Xex

NAME = "anylink-inject"
DESCRIPTION = "test-only: controller input from x360lab over xbdm (apply after anylink-guitar)"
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
OFF_USER, OFF_BUDGET, OFF_PACKET, OFF_BTN, OFF_LSTICK, OFF_RSTICK, OFF_HITS = 4, 8, 12, 16, 20, 24, 28
OFF_MON_READS, OFF_MON_PAD, OFF_MON_PACKET, OFF_MON_CTX = 32, 36, 48, 52
BLOCK_SIZE = 64


def build_cave():
    a = Asm(CAVE)
    # r3 = user, r4 = flags, r5 = XINPUT_STATE* (NULL: a connection query). r10-r12 are free.
    a.la(11, BLOCK)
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
    a.emit(HOOK_ORIG)                               # the instruction the branch replaced
    a.b(HOOK + 4)

    # ---- kernel read: run AnyLink's read, record it (monitor), put the block's state over it
    a.label("kread")
    a.la(11, BLOCK)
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
    a.la(11, BLOCK)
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
    a.emit(HOOK_ORIG)                               # mflr r12, as at KHOOK
    a.b(KHOOK + 4)
    return a.link(), a.labels


def apply(x: Xex) -> dict:
    if x.word(HOOK) != HOOK_ORIG:
        raise ValueError(f"{HOOK:08X} is {x.word(HOOK):08X}, expected mflr r12: not AnyLink360 "
                         "v5.3.0, or already patched")
    code, labels = build_cave()
    if CAVE + len(code) > CAVE_END or x.read(CAVE, len(code)) != bytes(len(code)):
        raise ValueError("input cave is not free")
    if not x.file_backed(CAVE, len(code)):
        raise ValueError("input cave lies in zero-fill")
    if x.read(BLOCK, BLOCK_SIZE) != bytes(BLOCK_SIZE):
        raise ValueError("input block area is not free")
    if x.word(KHOOK) != HOOK_ORIG:
        raise ValueError(f"{KHOOK:08X} is {x.word(KHOOK):08X}, expected mflr r12")
    x.write(CAVE, code)
    x.write(HOOK, branch(HOOK, CAVE))
    x.write(KHOOK, branch(KHOOK, labels["kread"]))
    return {"cave": f"{CAVE:08X}", "cave_bytes": len(code), "block": f"{BLOCK:08X}",
            "kernel_hook": f"{labels['kread']:08X}"}
