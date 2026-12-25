"""Frame rate of whatever game is running, over xbdm (a session).

- fence_fps: the GPU's swap fence (+2 per presented frame). Needs only xbdm: works with or
  without AnyLink, for any title.
- frame_times: AnyLink's VdSwap hook records a timebase per swap (the game's render thread
  writes it): exact frame-to-frame times. Needs AnyLink v5.3.0.
- hud_fps: AnyLink's overlay counters (block 'XH36'). Kept by AnyLink's draw thread, so they
  stop if that thread is starved; prefer the two above.
The display register (D1GRPH_PRIMARY_SURFACE_ADDRESS) reads as 0 through this xbdm.
"""
import struct
import time
from typing import List, Optional

from .xbdm import Xbdm, XbdmError

XDATA = (0x91E00000, 0x91E78F34)          # AnyLink v5.3.0 .data
XH36 = 0x58483336
F = {"enable": 2, "hooked": 14, "error": 15, "heartbeat": 17, "swaps": 20, "swaps_fetch": 21,
     "draws": 23, "stage": 62, "swaps_per_s": 67, "poll_us": 113, "poll_max_us": 114,
     "thread": 164, "thr_hw": 165, "thr_prio": 166, "thr_state": 168, "thr_hw_used": 169,
     "thr_wakes": 171}


def find_hud(x: Xbdm) -> Optional[int]:
    """address of AnyLink's XH36 block, or None"""
    start, end = XDATA
    step = 0x8000
    for a in range(start, end, step):
        try:
            chunk = x.read_memory(a, min(step + 4, end - a))
        except XbdmError:
            continue
        i = chunk.find(struct.pack(">I", XH36))
        while i >= 0:
            if i % 4 == 0:
                return a + i
            i = chunk.find(struct.pack(">I", XH36), i + 1)
    return None


def hud_words(x: Xbdm, addr: int, n: int = 176) -> List[int]:
    return list(struct.unpack(f">{n}I", x.read_memory(addr, n * 4)))


class Sample:
    def __init__(self):
        self.t = []           # host time
        self.frames = []      # cumulative presented frames
        self.method = ""

    def report(self) -> dict:
        if len(self.t) < 2:
            return {"method": self.method, "error": "not enough samples"}
        dur = self.t[-1] - self.t[0]
        total = self.frames[-1] - self.frames[0]
        # per-window rates (each window ~0.5 s) to show dips
        rates, i = [], 0
        for j in range(1, len(self.t)):
            if self.t[j] - self.t[i] >= 0.5:
                rates.append((self.frames[j] - self.frames[i]) / (self.t[j] - self.t[i]))
                i = j
        rates.sort()
        pct = (lambda p: rates[min(len(rates) - 1, int(p * len(rates)))]) if rates else (lambda p: 0)
        return {"method": self.method, "seconds": round(dur, 1), "frames": total,
                "fps": round(total / dur, 1), "worst_half_second": round(rates[0], 1) if rates else None,
                "p10": round(pct(0.10), 1), "median": round(pct(0.5), 1), "windows": len(rates)}


def hud_fps(x: Xbdm, seconds: float = 10, addr: Optional[int] = None) -> dict:
    addr = addr or find_hud(x)
    if not addr:
        return {"method": "hud", "error": "AnyLink's XH36 block not found"}
    w = hud_words(x, addr)
    if not w[F["hooked"]]:
        return {"method": "hud", "error": f"AnyLink's VdSwap hook isn't in (stage {w[F['stage']]})"}
    s = Sample()
    s.method = "hud (AnyLink's VdSwap hook: one swap per presented frame)"
    t_end = time.time() + seconds
    raw_swaps = []
    while time.time() < t_end:
        v = struct.unpack(">II", x.read_memory(addr + F["swaps"] * 4, 8))
        s.t.append(time.time())
        s.frames.append(v[0])
        raw_swaps.append(v[1])
        time.sleep(0.05)
    r = s.report()
    w = hud_words(x, addr)
    r["picture_swaps_per_s"] = round((raw_swaps[-1] - raw_swaps[0]) / max(r.get("seconds", 1), 0.1), 1)
    r["anylink"] = {k: w[F[k]] for k in ("stage", "draws", "thread", "thr_hw_used", "thr_prio",
                                         "thr_state", "poll_us", "poll_max_us")}
    r["block"] = f"{addr:08X}"
    return r


# ---- exact frame times from AnyLink's VdSwap hook (the game's render thread writes these) ----
# AnyLink360 v5.3.0: g_rec_head (ticket per swap) and g_rec[8] (128 bytes, timebase at +8),
# from XhSwapC at 0x91D70220. Independent of AnyLink's draw thread.
REC_HEAD = 0x91E2D310
REC_RING = 0x91E2DA90
REC_SIZE, RECS = 128, 8
TB_HZ = 50_000_000


def frame_times(x: Xbdm, seconds: float = 15) -> dict:
    """every frame's time (ms) over `seconds`, read from the swap ring as it turns"""
    span = REC_RING + REC_SIZE * RECS - REC_HEAD
    tb = {}                                    # ticket -> timebase
    t0 = time.time()
    head0 = None
    while time.time() - t0 < seconds:
        raw = x.read_memory(REC_HEAD, span)
        head = struct.unpack(">I", raw[:4])[0]
        if head0 is None:
            head0 = head
        for t in range(max(head - RECS, 0), head):
            off = REC_RING - REC_HEAD + (t % RECS) * REC_SIZE
            seq, _title, stamp = struct.unpack(">III", raw[off:off + 12])
            if seq == t + 1 and t not in tb:          # complete, and this ticket's
                tb[t] = stamp
    frames = head - head0
    ticks = sorted(tb)
    dts = [((tb[b] - tb[a]) & 0xFFFFFFFF) / TB_HZ * 1000 for a, b in zip(ticks, ticks[1:]) if b == a + 1]
    if not dts:
        return {"error": "no swaps recorded (is AnyLink's HUD at stage 2 or 3?)"}
    dts.sort()
    q = lambda p: round(dts[min(len(dts) - 1, int(p * len(dts)))], 2)
    dur = time.time() - t0
    return {"fps": round(frames / dur, 1), "frames": frames, "seconds": round(dur, 1),
            "frame_ms_median": q(0.5), "frame_ms_p90": q(0.9), "frame_ms_p99": q(0.99),
            "frame_ms_max": round(dts[-1], 2), "over_17ms": sum(d > 17.5 for d in dts),
            "over_34ms": sum(d > 34 for d in dts), "intervals_seen": len(dts),
            "coverage": round(len(dts) / max(frames - 1, 1), 2)}


# ---- frames from the GPU's swap fence: works without AnyLink ----
# D3D asks the GPU to write an increasing fence value per presented frame (+2 a frame), at
# offset 0x008 of a page in 0xFFC00000-0xFFCFFFFF; where depends on the game (GH5 0xFFC55008,
# Halo 3 0xFFC4D008 on 17559). find_fence() looks for it.
FENCE = 0xFFC55008
FENCE_AREA = (0xFFC00000, 0x100000)


def find_fence(x: Xbdm, wait: float = 1.0) -> Optional[int]:
    """the running game's swap fence: a word at page offset 0x008 that rises at 2x a frame rate
    (10-65 fps). Two 1 MB reads (about 3 s). None if no game is presenting frames."""
    lo, n = FENCE_AREA
    a = x.read_memory(lo, n)
    t0 = time.time()
    time.sleep(wait)
    b = x.read_memory(lo, n)
    dt = time.time() - t0
    best = None
    for off in range(8, n, 0x1000):
        va = struct.unpack(">I", a[off:off + 4])[0]
        vb = struct.unpack(">I", b[off:off + 4])[0]
        fps = ((vb - va) & 0xFFFFFFFF) / 2 / dt
        if 10 <= fps <= 65 and (best is None or fps > best[1]):
            best = (lo + off, fps)
    return best[0] if best else None


def fence_fps(x: Xbdm, seconds: float = 15, addr: Optional[int] = None, per_frame: int = 2) -> dict:
    if addr is None:
        addr = find_fence(x)
        if addr is None:
            return {"error": "no swap fence found (no game presenting frames?)"}
    samples = []
    t0 = time.time()
    while time.time() - t0 < seconds:
        samples.append((time.time(), struct.unpack(">I", x.read_memory(addr, 4))[0]))
        time.sleep(0.05)
    (ta, va), (tb, vb) = samples[0], samples[-1]
    if vb == va:
        return {"error": f"fence at {addr:08X} didn't move (no game presenting frames?)"}
    rates, i = [], 0
    for j in range(1, len(samples)):
        if samples[j][0] - samples[i][0] >= 0.5:
            rates.append(((samples[j][1] - samples[i][1]) & 0xFFFFFFFF) / per_frame
                         / (samples[j][0] - samples[i][0]))
            i = j
    rates.sort()
    return {"fps": round(((vb - va) & 0xFFFFFFFF) / per_frame / (tb - ta), 1),
            "worst_half_second": round(rates[0], 1) if rates else None,
            "median_half_second": round(rates[len(rates) // 2], 1) if rates else None,
            "seconds": round(tb - ta, 1), "fence": f"{addr:08X}"}


def watch(x: Xbdm, addr: int, seconds: float, stall: float = 6.0, every: float = 1.0) -> dict:
    """watch a swap fence for `seconds`; returns the longest time it stood still and whether
    that reached `stall` (the game stopped drawing)"""
    t0 = last_move = time.time()
    last = struct.unpack(">I", x.read_memory(addr, 4))[0]
    longest = 0.0
    while time.time() - t0 < seconds:
        time.sleep(every)
        v = struct.unpack(">I", x.read_memory(addr, 4))[0]
        now = time.time()
        if v != last:
            last, last_move = v, now
        longest = max(longest, now - last_move)
        if longest >= stall:
            return {"frozen": True, "still_for": round(longest, 1)}
    return {"frozen": False, "still_for": round(longest, 1)}

