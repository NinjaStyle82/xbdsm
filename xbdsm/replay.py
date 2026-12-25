"""Record a player's controller input and play it back (xbdsm's RAM hook, hook.py).

A recording is JSON: {"user": 0, "events": [{"t": seconds, "buttons": 0x1000, "lt": 0, "rt": 0,
"lx": 0, "ly": 0, "rx": 0, "ry": 0}, ...]}: one event per change, t from the first one.
"""
import json
import struct
import time
from typing import Dict, List

from .hook import Hook
from .inject import BUTTONS, Pad

TB_HZ = 50_000_000
FIELDS = ("buttons", "lt", "rt", "lx", "ly", "rx", "ry")


def record(h: Hook, seconds: float, user: int = 0, poll: float = 0.05, on_event=None) -> Dict:
    h.record_start(user)
    head, events, last_tb, tb_total = 0, [], None, 0
    t0 = time.time()
    try:
        while time.time() - t0 < seconds:
            head, new = h.record_poll(head)
            for tb, pad in new:
                if last_tb is not None:
                    tb_total += (tb - last_tb) & 0xFFFFFFFF            # the low word wraps
                last_tb = tb
                vals = struct.unpack(">HBBhhhh", pad)
                ev = {"t": round(tb_total / TB_HZ, 4), **dict(zip(FIELDS, vals))}
                events.append(ev)
                if on_event:
                    on_event(ev)
            time.sleep(poll)
    finally:
        h.stop()
    return {"user": user, "events": events}


def names(buttons: int) -> str:
    return "+".join(k for k, v in BUTTONS.items() if buttons & v) or "none"


def replay(pad: Pad, rec: Dict, speed: float = 1.0, on_event=None):
    t0 = time.time()
    try:
        for ev in rec["events"]:
            wait = ev["t"] / speed - (time.time() - t0)
            if wait > 0:
                time.sleep(wait)
            pad.set(*(ev[f] for f in FIELDS))
            if on_event:
                on_event(ev)
        time.sleep(0.15)
    finally:
        pad.off()


def save(path: str, rec: Dict):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rec, fh, indent=1)


def load(path: str) -> Dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)
