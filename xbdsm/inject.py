"""Controller input over xbdm, for a console running the anylink-inject test build."""
import struct
import time
from typing import Iterable, Optional

from .patches.anylink_inject import (BLOCK, MAGIC, OFF_BTN, OFF_BUDGET, OFF_HITS, OFF_LSTICK,
                                     OFF_PACKET, OFF_RSTICK, OFF_USER, VPD_MAGIC)
from .xbdm import Xbdm, XbdmError

TEXT_TAIL = (0x91DF0000, 0x10000)       # where AnyLink's .text ends: the caves live there


def find_block(x: Xbdm) -> Optional[int]:
    """the running test build's input block, read from its cave's first instructions
    (lis r11 / addi r11 = block; lwz r12; lis r10,'IN' ; ori r10,'J1'), so a build whose
    block moved still works. None if no anylink-inject build is running."""
    lo, n = TEXT_TAIL
    try:
        w = struct.unpack(f">{n // 4}I", x.read_memory(lo, n))
    except XbdmError:
        return None
    for i in range(3, len(w) - 1):
        if w[i] == 0x3D40494E and w[i + 1] == 0x614A4A31 and w[i - 3] >> 16 == 0x3D60 \
                and w[i - 2] >> 16 == 0x396B:
            hi, low = w[i - 3] & 0xFFFF, w[i - 2] & 0xFFFF
            return ((hi << 16) + (low - 0x10000 if low & 0x8000 else low)) & 0xFFFFFFFF
    return None

BUTTONS = {
    "up": 0x0001, "down": 0x0002, "left": 0x0004, "right": 0x0008,
    "start": 0x0010, "back": 0x0020, "ls": 0x0040, "rs": 0x0080,
    "lb": 0x0100, "rb": 0x0200, "guide": 0x0400,
    "a": 0x1000, "b": 0x2000, "x": 0x4000, "y": 0x8000,
}
# a Guitar Hero guitar on XInput: frets on A B Y X LB, strum on the d-pad
FRETS = {"green": "a", "red": "b", "yellow": "y", "blue": "x", "orange": "lb"}
BUDGET = 3000          # polls before the input switches itself off unless topped up


def mask(names: Iterable[str]) -> int:
    m = 0
    for n in names:
        n = FRETS.get(n.lower(), n.lower())
        if n not in BUTTONS:
            raise ValueError(f"unknown button {n!r}; known: {', '.join(list(BUTTONS) + list(FRETS))}")
        m |= BUTTONS[n]
    return m


def parse_step(step: str) -> dict:
    """'a+ls=0:32767+rt=255' -> Pad.set keyword arguments"""
    out = {"buttons": 0}
    names = []
    for part in step.split("+"):
        k, eq, v = part.partition("=")
        k = k.lower()
        if not eq:
            names.append(part)
        elif k in ("ls", "rs"):
            x, y = (max(-32768, min(32767, int(n))) for n in v.replace(",", ":").split(":"))
            out[k[0] + "x"], out[k[0] + "y"] = x, y
        elif k in ("lt", "rt"):
            out[k] = max(0, min(255, int(v)))
        else:
            raise ValueError(f"unknown input {part!r}: use a button name, ls=X:Y, rs=X:Y, lt=N or rt=N")
    out["buttons"] = mask(names)
    return out


class Pad:
    """Pad(xbdm).press('a') -- the game sees player `user` press A.
    Pad(xbdm, virtual=True): plugs in a controller of its own (no real one needed);
    off() unplugs it."""

    def __init__(self, x: Xbdm, user: int = 0, virtual: bool = False, block: Optional[int] = None):
        """block: an xbdsm RAM hook's block (hook.Hook); then the player always looks
        connected while input is on, and no AnyLink build is needed"""
        self.x = x
        self.user = user
        self.magic = VPD_MAGIC if virtual and block is None else MAGIC
        self.packet = 1
        self.state = (0, 0, 0, 0, 0, 0, 0)    # buttons, lt, rt, lx, ly, rx, ry
        self._block = block
        self.hooked = block is not None

    @property
    def block(self) -> int:
        if self._block is None:
            self._block = find_block(self.x) or BLOCK
        return self._block

    def installed(self) -> bool:
        """is the anylink-inject build running (its cave is found in AnyLink's code), or was
        a RAM hook's block given?"""
        if self.hooked:
            return True
        b = find_block(self.x)
        if b:
            self._block = b
        return b is not None

    def hits(self) -> int:
        return struct.unpack(">I", self.x.read_memory(self.block + OFF_HITS, 4))[0]

    def _write(self):
        b, lt, rt, lx, ly, rx, ry = self.state
        self.packet += 1
        body = struct.pack(">IIIHBBhhhh", self.user, BUDGET, self.packet, b, lt, rt, lx, ly, rx, ry)
        # write everything after the magic first, then arm: a poll never sees half a state
        self.x.write_memory(self.block + OFF_USER, body)
        self.x.write_memory(self.block, struct.pack(">I", self.magic))

    def set(self, buttons: int = 0, lt: int = 0, rt: int = 0, lx: int = 0, ly: int = 0,
            rx: int = 0, ry: int = 0):
        self.state = (buttons, lt, rt, lx, ly, rx, ry)
        self._write()

    def neutral(self):
        self.set()

    def press(self, *names: str, ms: int = 120, after_ms: int = 250):
        """hold the buttons for ms, release, wait after_ms"""
        self.set(mask(names))
        time.sleep(ms / 1000)
        self.neutral()
        time.sleep(after_ms / 1000)

    def sequence(self, steps: Iterable[str], ms: int = 120, gap_ms: int = 400):
        """'right', 'right', 'a', 'wait:2000', 'green+down' (+ holds several at once);
        sticks and triggers: 'ls=0:32767@2000' (left stick up for 2 s), 'rs=X:Y', 'lt=255',
        'rt=255+ls=0:20000'; '@MS' sets that step's hold time"""
        for s in steps:
            if s.startswith("wait:"):
                time.sleep(int(s[5:]) / 1000)
                continue
            hold = ms
            if "@" in s:
                s, t = s.rsplit("@", 1)
                hold = int(t)
            self.set(**parse_step(s))
            time.sleep(hold / 1000)
            self.neutral()
            time.sleep(gap_ms / 1000)

    def plug_in(self):
        """virtual pad: connect it, nothing held"""
        self.set()

    def off(self):
        """stop injecting (virtual pad: unplug it); the real controllers are untouched"""
        self.x.write_memory(self.block, struct.pack(">I", 0))


# ---- monitor: what the real controller sends (MON1 mode of the inject build) ----
from .patches.anylink_inject import (MON_MAGIC, OFF_MON_CTX, OFF_MON_PACKET, OFF_MON_PAD,
                                     OFF_MON_READS)

FRET_MASK = BUTTONS["a"] | BUTTONS["b"] | BUTTONS["x"] | BUTTONS["y"] | BUTTONS["lb"]


class Reading:
    def __init__(self, raw: bytes):
        self.reads = struct.unpack(">I", raw[OFF_MON_READS:OFF_MON_READS + 4])[0]
        (self.buttons, self.lt, self.rt, self.lx, self.ly, self.rx, self.ry) = struct.unpack(
            ">HBBhhhh", raw[OFF_MON_PAD:OFF_MON_PAD + 12])
        self.packet = struct.unpack(">I", raw[OFF_MON_PACKET:OFF_MON_PACKET + 4])[0]

    def names(self) -> str:
        n = [k for k, v in BUTTONS.items() if self.buttons & v]
        return "+".join(n) or "none"

    def __str__(self):
        return (f"buttons {self.buttons:04X} ({self.names()}) LT {self.lt} RT {self.rt} "
                f"LS {self.lx},{self.ly} RS {self.rx},{self.ry}")


class Monitor:
    def __init__(self, x: Xbdm):
        self.x = x
        self.block = find_block(x) or BLOCK

    def start(self):
        self.x.write_memory(self.block, struct.pack(">I", MON_MAGIC))

    def stop(self):
        self.x.write_memory(self.block, struct.pack(">I", 0))

    def read(self) -> Reading:
        return Reading(self.x.read_memory(self.block, 64))


def _fret(name):
    bit = BUTTONS[FRETS[name]]
    return (f"hold {name.upper()}", lambda r: r.buttons & FRET_MASK == bit,
            f"only {FRETS[name].upper()} of the frets")


GUITAR_STEPS = [
    _fret("green"), _fret("red"), _fret("yellow"), _fret("blue"), _fret("orange"),
    ("strum UP", lambda r: r.buttons & BUTTONS["up"] != 0, "d-pad up"),
    ("strum DOWN", lambda r: r.buttons & BUTTONS["down"] != 0, "d-pad down"),
    ("push the WHAMMY all the way", lambda r: r.rx > 20000, "right stick X near +32767"),
    ("TILT the guitar up", lambda r: r.ry == 32767, "right stick Y = 32767"),
    ("press START", lambda r: r.buttons & BUTTONS["start"] != 0, "Start"),
    ("press SELECT / STAR POWER", lambda r: r.buttons & BUTTONS["back"] != 0, "Back"),
]


def guitar_check(x: Xbdm, timeout: float = 60, log=print) -> list:
    """walks a person through every guitar control and checks what the console receives.
    Watches the whole time, so a control done early or out of order still counts."""
    mon = Monitor(x)
    mon.start()
    seen = {}
    try:
        t0 = time.time()
        if mon.read().reads == 0:
            log(">> turn the guitar on (press its Xbox button)")
        while mon.read().reads == 0:
            if time.time() - t0 > timeout:
                raise RuntimeError("no controller reads: is the guitar on?")
            time.sleep(0.2)
        time.sleep(1)
        log(f"at rest: {mon.read()}")
        asked = None
        last_change = time.time()
        while len(seen) < len(GUITAR_STEPS) and time.time() - last_change < timeout:
            r = mon.read()
            for i, (prompt, ok, _) in enumerate(GUITAR_STEPS):
                if i not in seen and ok(r):
                    seen[i] = str(r)
                    log(f"   ok  {prompt}: {r}")
                    last_change = time.time()
            nxt = next((i for i in range(len(GUITAR_STEPS)) if i not in seen), None)
            if nxt is not None and nxt != asked:
                log(f">> {GUITAR_STEPS[nxt][0]}")
                asked = nxt
            time.sleep(0.04)
        last = mon.read()
    finally:
        mon.stop()
    return [(p, i in seen, seen.get(i) or f"want {want}; last {last}")
            for i, (p, _, want) in enumerate(GUITAR_STEPS)]
