"""Controller input and recording for any game, with no plugin: a hook put into RAM over xbdm.

XamInputGetState (xam export 401) is the call every game's XInput polling goes through, and
XamInputGetCapabilities (400) is how a game asks whether a controller is plugged in (Aurora reads
input another way, so the hook doesn't drive its menus). hook.install() writes a small routine into the unused tail of xam's code section and
then turns the function's first instruction into a branch to it: one aligned 4-byte write, so
a game polling at that moment sees either the old or the new instruction. The routine runs the
displaced instruction itself, so whatever was there (AnyLink's own hook, or xam's prologue)
keeps working. Its data block lives in the unused tail of xbdm's .data, which exists only
while xbdm is loaded, i.e. only in sessions. Nothing is written to disk; a reboot removes it,
and uninstall() puts the original instruction back.

Block (big-endian; offsets 0-31 as in the anylink-inject block, so inject.Pad drives both):
  +0  magic   'INJ1' answer polls for `user` from the block (the player looks connected even
              with no controller); 'REC1' record that player's real input; else pass through
  +4  user    player index 0..3
  +8  budget  polls left (INJ1); at 0 the input switches itself off
  +12 packet  XINPUT_STATE.dwPacketNumber
  +16 wButtons, bLeftTrigger, bRightTrigger; +20 LX LY; +24 RX RY
  +28 hits    polls answered (INJ1) or recorded (REC1)
  +32 ring_head  entries written to the ring (REC1)
  +36 last_packet  the last recorded packet number
  +40 subtype the XInput subtype reported while injecting: 1 gamepad (default), 7 guitar
  +56 'XHK1', +60 the hooked function's address: marks an installed hook
  +64 ring: 32 entries of {timebase low word, XINPUT_GAMEPAD (12 bytes)}, one per change
"""
import os
import struct
from typing import Dict, List, Optional, Tuple

from .asm import (MFLR_R0, MTLR_R0, Asm, addi, cmplw, cmplwi, li, lis, lwz, ori, rlwinm,
                  stw, stwu)


def oris(ra, rs, imm):
    return (25 << 26) | (rs << 21) | (ra << 16) | (imm & 0xFFFF)
from .xbdm import Xbdm, XbdmError

MAGIC_INJ = 0x494E4A31          # 'INJ1'
MAGIC_REC = 0x52454331          # 'REC1'
MARK = 0x58484B31               # 'XHK1'
ORD_GET_STATE = 401
ORD_GET_CAPS = 400
OFF_USER, OFF_BUDGET, OFF_PACKET, OFF_BTN, OFF_HITS = 4, 8, 12, 16, 28
OFF_RING_HEAD, OFF_LAST_PACKET, OFF_SUBTYPE, OFF_MARK, OFF_ENTRY, OFF_RING = 32, 36, 40, 56, 60, 64
RING, ENTRY = 32, 16
BLOCK_SIZE = OFF_RING + RING * ENTRY
MFTB_R12 = 0x7D8C42E6
BLR = 0x4E800020


class HookError(RuntimeError):
    pass


# ---- finding things in RAM ----
def module(x: Xbdm, name: str) -> Dict[str, str]:
    for m in x.modules():
        if m.get("name", "").lower() == name.lower():
            return m
    raise HookError(f"{name} isn't loaded")


def pe_sections(x: Xbdm, base: int) -> Dict[str, Tuple[int, int]]:
    h = x.read_memory(base, 0x1000)
    if h[:2] != b"MZ":
        raise HookError(f"no image header at {base:08X}")
    pe = struct.unpack("<I", h[0x3C:0x40])[0]
    n = struct.unpack("<H", h[pe + 6:pe + 8])[0]
    sh = pe + 24 + struct.unpack("<H", h[pe + 20:pe + 22])[0]
    out = {}
    for i in range(n):
        s = h[sh + 40 * i:sh + 40 * i + 40]
        vs, va = struct.unpack("<II", s[8:16])
        out[s[:8].rstrip(b"\0").decode("latin-1")] = (base + va, vs)
    return out


def free_tail(x: Xbdm, base: int, section: str, need: int, align: int = 0x20) -> int:
    """the unused end of a section's last page (past its size), if `need` zero bytes fit"""
    va, size = pe_sections(x, base)[section]
    start = (va + size + align - 1) // align * align
    end = (va + size + 0xFFF) // 0x1000 * 0x1000
    if end - start < need:
        raise HookError(f"only {end - start} bytes free after {section} at {start:08X}, need {need}")
    if x.read_memory(start, need) != bytes(need):
        raise HookError(f"the space after {section} at {start:08X} isn't free")
    return start


def export_address(x: Xbdm, flash_name: str, ordinal: int, cache_dir: Optional[str] = None) -> int:
    """an export's address in RAM: the module's export table (named in its XEX security info,
    read from flash) lists each ordinal's offset from the image base"""
    m = module(x, flash_name)
    key = f"{flash_name}-{m.get('timestamp', '?')}-{m.get('base', '?')}"
    table = None
    cache = os.path.join(cache_dir, "exports.json") if cache_dir else None
    if cache and os.path.exists(cache):
        import json
        with open(cache, encoding="utf-8") as fh:
            table = json.load(fh).get(key)
    if table is None:
        d = x.get_file(f"FLASH:\\{flash_name}")
        if d[:4] != b"XEX2":
            raise HookError(f"FLASH:\\{flash_name} isn't an XEX")
        sec = struct.unpack(">I", d[16:20])[0]
        table = struct.unpack(">I", d[sec + 352:sec + 356])[0]
        if cache:
            import json
            data = {}
            if os.path.exists(cache):
                with open(cache, encoding="utf-8") as fh:
                    data = json.load(fh)
            data[key] = table
            os.makedirs(cache_dir, exist_ok=True)
            with open(cache, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
    hdr = struct.unpack(">11I", x.read_memory(table, 44))
    imgbase, count, first = hdr[8], hdr[9], hdr[10]
    if not first <= ordinal < first + count:
        raise HookError(f"{flash_name} has no export {ordinal}")
    off = struct.unpack(">I", x.read_memory(table + 44 + 4 * (ordinal - first), 4))[0]
    if not off:
        raise HookError(f"{flash_name} export {ordinal} is empty")
    return (imgbase << 16) + off


# ---- the routine ----
def relocate(word: int, src: int, a: Asm):
    """emit `word` (which sat at src) so it does the same from a's position"""
    op = word >> 26
    if op == 18 and not word & 2:                       # b / bl, relative
        disp = word & 0x3FFFFFC
        if disp & 0x2000000:
            disp -= 0x4000000
        (a.bl if word & 1 else a.b)(src + disp)
    elif op == 16 and not word & 2:
        raise HookError(f"can't move a conditional branch ({word:08X}) from {src:08X}")
    else:
        a.emit(word)


def build(cave: int, block: int, entry: int, displaced: int, caps_entry: int = 0,
          caps_displaced: int = 0) -> Tuple[bytes, Dict[str, int]]:
    """XamInputGetState(r3 = user, r4 = flags, r5 = XINPUT_STATE*) at `cave`, and (if given)
    XamInputGetCapabilities(r3 = user, r4 = flags, r5 = XINPUT_CAPABILITIES*) at label
    "caps"; r10-r12 are free"""
    a = Asm(cave)
    a.la(11, block)
    a.emit(lwz(12, 0, 11), lis(10, MAGIC_INJ >> 16), ori(10, 10, MAGIC_INJ & 0xFFFF),
           cmplw(0, 12, 10))
    a.beq(0, "inj")
    a.emit(lis(10, MAGIC_REC >> 16), ori(10, 10, MAGIC_REC & 0xFFFF), cmplw(0, 12, 10))
    a.beq(0, "rec")
    a.b("orig")

    # ---- inject: answer for the block's player from the block
    a.label("inj")
    a.emit(lwz(12, OFF_USER, 11), cmplw(0, 3, 12))
    a.bne(0, "orig")
    a.emit(lwz(12, OFF_BUDGET, 11), cmplwi(0, 12, 0))
    a.beq(0, "orig")
    a.emit(addi(12, 12, -1), stw(12, OFF_BUDGET, 11))
    a.emit(lwz(12, OFF_HITS, 11), addi(12, 12, 1), stw(12, OFF_HITS, 11))
    a.emit(cmplwi(0, 5, 0))
    a.beq(0, "ok")
    a.emit(lwz(12, OFF_PACKET, 11), stw(12, 0, 5))
    for k in range(0, 12, 4):                           # buttons+triggers, LX LY, RX RY
        a.emit(lwz(12, OFF_BTN + k, 11), stw(12, 4 + k, 5))
    a.label("ok")
    a.emit(li(3, 0), BLR)                               # ERROR_SUCCESS

    # ---- record: run the real call, then log the player's state when its packet changed
    a.label("rec")
    a.emit(lwz(12, OFF_USER, 11), cmplw(0, 3, 12))
    a.bne(0, "orig")
    a.emit(stwu(1, -0x60, 1), MFLR_R0, stw(0, 0x54, 1), stw(5, 0x58, 1))
    a.bl("orig")                                        # the real XamInputGetState
    a.emit(lwz(5, 0x58, 1), cmplwi(0, 3, 0))
    a.bne(0, "rec_done")                                # not connected / failed
    a.emit(cmplwi(0, 5, 0))
    a.beq(0, "rec_done")
    a.la(11, block)
    a.emit(lwz(12, 0, 5), lwz(10, OFF_LAST_PACKET, 11), cmplw(0, 12, 10))
    a.beq(0, "rec_done")                                # nothing changed
    a.emit(stw(12, OFF_LAST_PACKET, 11))
    a.emit(lwz(10, OFF_RING_HEAD, 11), rlwinm(12, 10, 4, 32 - 4 - 5, 27))  # (head & 31) * 16
    a.emit(addi(12, 12, OFF_RING), 0x7D6B6214)          # add r11, r11, r12 -> entry
    a.emit(MFTB_R12, stw(12, 0, 11))
    for k in range(0, 12, 4):
        a.emit(lwz(12, 4 + k, 5), stw(12, 4 + k, 11))
    a.la(11, block)
    a.emit(addi(10, 10, 1), stw(10, OFF_RING_HEAD, 11))
    a.emit(lwz(12, OFF_HITS, 11), addi(12, 12, 1), stw(12, OFF_HITS, 11))
    a.label("rec_done")
    a.emit(lwz(0, 0x54, 1), MTLR_R0, addi(1, 1, 0x60), BLR)

    # ---- the original: the displaced first instruction, then the rest of the function
    a.label("orig")
    relocate(displaced, entry, a)
    a.b(entry + 4)

    if caps_entry:
        # ---- capabilities: while injecting for this player, a connected controller
        a.label("caps")
        a.la(11, block)
        a.emit(lwz(12, 0, 11), lis(10, MAGIC_INJ >> 16), ori(10, 10, MAGIC_INJ & 0xFFFF),
               cmplw(0, 12, 10))
        a.bne(0, "caps_orig")
        a.emit(lwz(12, OFF_USER, 11), cmplw(0, 3, 12))
        a.bne(0, "caps_orig")
        a.emit(lwz(12, OFF_BUDGET, 11), cmplwi(0, 12, 0))
        a.beq(0, "caps_orig")
        a.emit(cmplwi(0, 5, 0))
        a.beq(0, "caps_ok")
        # Type 1 (gamepad), SubType from the block, Flags 0; every button/axis; vibration
        a.emit(lwz(12, OFF_SUBTYPE, 11), rlwinm(12, 12, 16, 8, 15), oris(12, 12, 0x0100),
               stw(12, 0, 5))
        a.emit(li(12, -1))
        for k in range(4, 20, 4):
            a.emit(stw(12, k, 5))
        a.label("caps_ok")
        a.emit(li(3, 0), BLR)
        a.label("caps_orig")
        relocate(caps_displaced, caps_entry, a)
        a.b(caps_entry + 4)
    return a.link(), a.labels


# ---- installing ----
class Hook:
    def __init__(self, x: Xbdm, cache_dir: Optional[str] = None):
        self.x = x
        self.cache_dir = cache_dir

    def find(self) -> Dict[str, int]:
        x = self.x
        entry = export_address(x, "xam.xex", ORD_GET_STATE, self.cache_dir)
        caps = export_address(x, "xam.xex", ORD_GET_CAPS, self.cache_dir)
        xam = int(module(x, "xam.xex")["base"], 0)
        xbdm = int(module(x, "xbdm.xex")["base"], 0)
        cave = pe_sections(x, xam)[".text"]
        cave = (cave[0] + cave[1] + 0x1F) // 0x20 * 0x20
        va, size = pe_sections(x, xbdm)[".data"]
        block = (va + size + 0x3F) // 0x40 * 0x40
        return {"entry": entry, "caps_entry": caps, "cave": cave, "block": block}

    def installed(self) -> Optional[Dict[str, int]]:
        """the hook's addresses if it's in RAM now"""
        try:
            at = self.find()
        except (HookError, XbdmError):
            return None
        mark, entry = struct.unpack(">II", self.x.read_memory(at["block"] + OFF_MARK, 8))
        word = struct.unpack(">I", self.x.read_memory(at["entry"], 4))[0]
        if mark == MARK and entry == at["entry"] and word >> 26 == 18 and \
                at["entry"] + _disp(word) == at["cave"]:
            return at
        return None

    def install(self) -> Dict[str, int]:
        x = self.x
        if self.installed():
            return self.find()
        at = self.find()
        entry, caps = at["entry"], at["caps_entry"]
        displaced = struct.unpack(">I", x.read_memory(entry, 4))[0]
        caps_displaced = struct.unpack(">I", x.read_memory(caps, 4))[0]
        code, labels = build(at["cave"], at["block"], entry, displaced, caps, caps_displaced)
        xam = int(module(x, "xam.xex")["base"], 0)
        xbdm = int(module(x, "xbdm.xex")["base"], 0)
        if free_tail(x, xam, ".text", len(code)) != at["cave"]:
            raise HookError("cave moved")
        if free_tail(x, xbdm, ".data", BLOCK_SIZE, 0x40) != at["block"]:
            raise HookError("block moved")
        x.write_memory(at["block"], bytes(BLOCK_SIZE))
        x.write_memory(at["block"] + OFF_MARK, struct.pack(">II", MARK, entry))
        x.write_memory(at["cave"], code)
        if x.read_memory(at["cave"], len(code)) != code:
            raise HookError("the routine didn't land in RAM")
        x.write_memory(at["block"] + OFF_SUBTYPE, struct.pack(">I", 1))
        # one aligned word each: the switch-over (capabilities first; state marks it installed)
        for src, dst in ((caps, labels["caps"]), (entry, at["cave"])):
            a = Asm(src)
            a.b(dst)
            x.write_memory(src, a.link())
        return dict(at, displaced=displaced, code_bytes=len(code))

    def uninstall(self) -> bool:
        at = self.installed()
        if not at:
            return False
        x = self.x
        x.write_memory(at["block"], struct.pack(">I", 0))            # stop injecting first
        code = x.read_memory(at["cave"], 0x400)
        for e in (at["entry"], at["caps_entry"]):
            word = struct.unpack(">I", x.read_memory(e, 4))[0]
            if word >> 26 != 18 or not at["cave"] <= e + _disp(word) < at["cave"] + len(code):
                continue                                  # not ours (any more)
            orig_at = _find_orig(code, at["cave"], e)
            if orig_at is None:
                raise HookError(f"can't find the instruction displaced from {e:08X}")
            w = struct.unpack(">I", code[orig_at:orig_at + 4])[0]
            if w >> 26 == 18 and not w & 2:              # it was relocated: undo that
                a = Asm(e)
                (a.bl if w & 1 else a.b)(at["cave"] + orig_at + _disp(w))
                x.write_memory(e, a.link())
            else:
                x.write_memory(e, struct.pack(">I", w))
        x.write_memory(at["block"] + OFF_MARK, bytes(8))
        import time
        time.sleep(0.5)                 # let any call already inside the routine leave it
        n = len(code.rstrip(b"\0"))
        x.write_memory(at["cave"], bytes((n + 3) // 4 * 4))
        x.write_memory(at["block"], bytes(BLOCK_SIZE))    # leave the space as we found it
        return True

    # ---- recording ----
    def record_start(self, user: int = 0):
        b = self.find()["block"]
        self.x.write_memory(b + OFF_USER, struct.pack(">I", user))
        self.x.write_memory(b + OFF_HITS, bytes(12))                  # hits, head, last packet
        self.x.write_memory(b, struct.pack(">I", MAGIC_REC))

    def record_poll(self, seen: int) -> Tuple[int, List[Tuple[int, bytes]]]:
        """(new head, [(timebase low word, 12-byte XINPUT_GAMEPAD)]) since `seen`; entries
        that fell out of the ring are lost (the caller polls often enough)"""
        b = self.find()["block"] if not hasattr(self, "_block") else self._block
        self._block = b
        raw = self.x.read_memory(b, BLOCK_SIZE)
        head = struct.unpack(">I", raw[OFF_RING_HEAD:OFF_RING_HEAD + 4])[0]
        out = []
        for i in range(max(seen, head - RING), head):
            o = OFF_RING + (i % RING) * ENTRY
            out.append((struct.unpack(">I", raw[o:o + 4])[0], raw[o + 4:o + 16]))
        return head, out

    def stop(self):
        self.x.write_memory(self.find()["block"], struct.pack(">I", 0))


def _disp(word: int) -> int:
    d = word & 0x3FFFFFC
    return d - 0x4000000 if d & 0x2000000 else d


def _find_orig(code: bytes, cave: int, entry: int) -> Optional[int]:
    """offset of the displaced instruction: the word before the final `b entry+4`"""
    for off in range(4, len(code) - 3, 4):
        w = struct.unpack(">I", code[off:off + 4])[0]
        if w >> 26 == 18 and not w & 3 and cave + off + _disp(w) == entry + 4:
            return off - 4
    return None
