"""Reboot detection with and without a plugin log (no console needed)."""
import time
import unittest

from xbdsm import boot
from xbdsm.config import Config
from xbdsm.console import ConsoleUnavailable

OLD = "=== AnyLink 360 Plugin boot [1] v5.3.0 ===\nx\n"
NEW = OLD + "=== AnyLink 360 Plugin boot [2] v5.3.0 ===\n"


class FakeConsole:
    """up/down per ping from `pattern` (then up); the plugin log switches to `after` once back"""
    def __init__(self, pattern, log=OLD, after=NEW, anylink=True):
        self.cfg = Config(host="x", anylink_dir="/Hdd1/Apps/AnyLink 360" if anylink else "")
        self.pattern, self.log, self.after, self.anylink = list(pattern), log, after, anylink
        self.down_seen = False

    def ping(self):
        up = self.pattern.pop(0) if self.pattern else True
        if not up:
            self.down_seen = True
            raise ConsoleUnavailable("down")
        return "220"

    def read(self, path):
        if not self.anylink:
            raise ConsoleUnavailable("no such file")
        return (self.after if self.down_seen else self.log).encode()

    def close(self):
        pass


def wait(con, timeout=2, **kw):
    before = boot.plugin_log_state(con)
    return boot.wait_reboot(con, before, time.time(), timeout=timeout, poll=0.001, **kw)


class TestBoot(unittest.TestCase):
    def test_with_anylink(self):
        _secs, line = wait(FakeConsole([True, False, False, True]))
        self.assertIn("boot [2]", line)

    def test_without_any_plugin_log(self):
        con = FakeConsole([True, False, True], anylink=False)
        self.assertIsNone(boot.plugin_log_state(con))
        self.assertEqual(wait(con)[1], "")

    def test_plugin_did_not_load(self):
        con = FakeConsole([False, True], after=OLD)          # back, but no new boot line
        with self.assertRaisesRegex(ConsoleUnavailable, "no new boot"):
            wait(con, plugin_wait=0.01)

    def test_never_came_back(self):
        with self.assertRaisesRegex(ConsoleUnavailable, "hung at boot"):
            wait(FakeConsole([False] * 10 ** 6), timeout=0.2)


class TestScreenshotLayout(unittest.TestCase):
    def frame(self, w, h, layout):
        """a smooth gradient, tiled like the console's framebuffer, in either layout"""
        import struct
        from xbdsm.screenshot import tiled_index
        data = bytearray(w * h * 4)
        for y in range(h):
            for x in range(w):
                r, g, b = x * 255 // w, y * 255 // h, 128
                p = tiled_index(x, y, w) * 4
                if layout == "8888":
                    data[p:p + 4] = bytes((b, g, r, 255))           # bgra
                else:
                    data[p:p + 4] = struct.pack("<I", (3 << 30) | (r << 22) | (g << 12) | (b << 2))
        return bytes(data)

    def test_guess(self):
        from xbdsm.screenshot import guess_layout, untile
        for layout in ("8888", "2101010"):
            d = self.frame(128, 64, layout)
            self.assertEqual(guess_layout(d, 128, 64), layout)
            rgb = untile(d, 128, 64, layout=layout, rows=[10])
            self.assertEqual(tuple(rgb[3 * 64:3 * 64 + 3]), (127, 10 * 255 // 64, 128))
