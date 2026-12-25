"""Controller input over xbdm, for a console running the anylink-inject test build."""
import struct
import time
from typing import Iterable, Optional

from .patches.anylink_inject import (BLOCK, MAGIC, OFF_BTN, OFF_BUDGET, OFF_HITS, OFF_LSTICK,
                                     OFF_PACKET, OFF_RSTICK, OFF_USER)
from .xbdm import Xbdm, XbdmError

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


class Pad:
    """Pad(xbdm).press('a') -- the game sees player `user` press A"""

    def __init__(self, x: Xbdm, user: int = 0):
        self.x = x
        self.user = user
        self.packet = 1
        self.state = (0, 0, 0, 0, 0, 0, 0)    # buttons, lt, rt, lx, ly, rx, ry

    def installed(self) -> bool:
        """is the anylink-inject build running? (its cave starts with lis r11 for the block)"""
        try:
            word = struct.unpack(">I", self.x.read_memory(0x91DE02C0, 4))[0]
        except XbdmError:
            return False
        return word == 0x4801F540     # b 0x91DFF800 from 0x91DE02C0

    def hits(self) -> int:
        return struct.unpack(">I", self.x.read_memory(BLOCK + OFF_HITS, 4))[0]

    def _write(self):
        b, lt, rt, lx, ly, rx, ry = self.state
        self.packet += 1
        body = struct.pack(">IIIHBBhhhh", self.user, BUDGET, self.packet, b, lt, rt, lx, ly, rx, ry)
        # write everything after the magic first, then arm: a poll never sees half a state
        self.x.write_memory(BLOCK + OFF_USER, body)
        self.x.write_memory(BLOCK, struct.pack(">I", MAGIC))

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
        """'right', 'right', 'a', 'wait:2000', 'green+down' (+ holds several at once)"""
        for s in steps:
            if s.startswith("wait:"):
                time.sleep(int(s[5:]) / 1000)
                continue
            self.press(*s.split("+"), ms=ms, after_ms=gap_ms)

    def off(self):
        """stop injecting: the game sees the real controllers again"""
        self.x.write_memory(BLOCK, struct.pack(">I", 0))
