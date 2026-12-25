"""The RAM input hook and record/replay, against a fake console memory (no console needed)."""
import struct
import unittest

from xbdsm import hook, replay
from xbdsm.inject import BUTTONS, Pad

XAM, XBDM = 0x815F0000, 0x91000000
TEXT_VA, TEXT_SIZE = 0x80000, 0x6A88            # xam .text ends at 0x81676A88
DATA_VA, DATA_SIZE = 0x1A000, 0x4A6C            # xbdm .data ends at 0x9101EA6C
EXPORTS = 0x81A73D34
STATE, CAPS = 0x81600100, 0x81600200
STUB = 0x3D6091DE                                # lis r11,-0x6e22 (a plugin's jump stub)
PROLOGUE = 0x7D8802A6                            # mflr r12


def pe(sections):
    h = bytearray(0x1000)
    h[:2] = b"MZ"
    h[0x3C:0x40] = struct.pack("<I", 0x80)
    h[0x80:0x84] = b"PE\0\0"
    h[0x86:0x88] = struct.pack("<H", len(sections))
    h[0x94:0x96] = struct.pack("<H", 0xE0)
    o = 0x80 + 24 + 0xE0
    for name, va, size in sections:
        h[o:o + 8] = name.ljust(8, b"\0")
        h[o + 8:o + 16] = struct.pack("<II", size, va)
        o += 40
    return bytes(h)


class FakeXbdm:
    def __init__(self, state_word=STUB, caps_word=PROLOGUE):
        self.mem = {}
        self.put(XAM, pe([(b".text", TEXT_VA, TEXT_SIZE)]))
        self.put(XBDM, pe([(b".data", DATA_VA, DATA_SIZE)]))
        table = struct.pack(">11I", 0, 0, 0, 0, 0, 0, 0, 0, XAM >> 16, 500, 1)
        offs = [0] * 500
        offs[400 - 1], offs[401 - 1] = CAPS - XAM, STATE - XAM
        self.put(EXPORTS, table + struct.pack(">500I", *offs))
        self.put(STATE, struct.pack(">I", state_word))
        self.put(CAPS, struct.pack(">I", caps_word))
        sec = 0x100
        xex = bytearray(sec + 400)
        xex[:4] = b"XEX2"
        xex[16:20] = struct.pack(">I", sec)
        xex[sec + 352:sec + 356] = struct.pack(">I", EXPORTS)
        self.xex = bytes(xex)
        self.writes = []

    def put(self, addr, data):
        for i, b in enumerate(data):
            self.mem[addr + i] = b

    def read_memory(self, addr, n):
        return bytes(self.mem.get(addr + i, 0) for i in range(n))

    def write_memory(self, addr, data):
        self.writes.append((addr, len(data)))
        self.put(addr, data)

    def modules(self):
        return [{"name": "xam.xex", "base": hex(XAM), "timestamp": "1"},
                {"name": "xbdm.xex", "base": hex(XBDM), "timestamp": "2"}]

    def get_file(self, path):
        assert path == "FLASH:\\xam.xex"
        return self.xex

    def word(self, addr):
        return struct.unpack(">I", self.read_memory(addr, 4))[0]


def target(word, at):
    assert word >> 26 == 18, f"{word:08X} isn't a branch"
    return at + hook._disp(word)


class HookTest(unittest.TestCase):
    def test_finds_export_and_free_space(self):
        x = FakeXbdm()
        at = hook.Hook(x).find()
        self.assertEqual(at["entry"], STATE)
        self.assertEqual(at["caps_entry"], CAPS)
        self.assertEqual(at["cave"], 0x81676AA0)
        self.assertEqual(at["block"], 0x9101EA80)

    def test_install_and_uninstall_leave_memory_as_found(self):
        x = FakeXbdm()
        before = dict(x.mem)
        h = hook.Hook(x)
        at = h.install()
        self.assertTrue(h.installed())
        self.assertEqual(target(x.word(STATE), STATE), at["cave"])
        # both displaced first instructions run before jumping back into the functions
        code = x.read_memory(at["cave"], at["code_bytes"])
        for entry, word in ((STATE, STUB), (CAPS, PROLOGUE)):
            off = hook._find_orig(code, at["cave"], entry)
            self.assertEqual(struct.unpack(">I", code[off:off + 4])[0], word)
        # the function is switched over last, with a single 4-byte write
        self.assertEqual(x.writes[-1], (STATE, 4))
        self.assertEqual(h.install()["cave"], at["cave"])        # installing twice is harmless
        self.assertTrue(h.uninstall())
        self.assertFalse(h.installed())
        self.assertEqual({k: v for k, v in x.mem.items() if v}, {k: v for k, v in before.items() if v})

    def test_relative_branch_is_moved_correctly(self):
        b = (18 << 26) | 0x1000                                    # b +0x1000
        x = FakeXbdm(state_word=b)
        h = hook.Hook(x)
        at = h.install()
        code = x.read_memory(at["cave"], at["code_bytes"])
        off = hook._find_orig(code, at["cave"], STATE)
        moved = struct.unpack(">I", code[off:off + 4])[0]
        self.assertEqual(target(moved, at["cave"] + off), STATE + 0x1000)
        h.uninstall()
        self.assertEqual(x.word(STATE), b)

    def test_conditional_branch_refused(self):
        x = FakeXbdm(state_word=(16 << 26) | (12 << 21) | 8)
        with self.assertRaises(hook.HookError):
            hook.Hook(x).install()

    def test_used_space_refused(self):
        x = FakeXbdm()
        x.put(0x9101EA90, b"\1")
        with self.assertRaises(hook.HookError):
            hook.Hook(x).install()

    def test_pad_writes_inject_block(self):
        x = FakeXbdm()
        at = hook.Hook(x).install()
        p = Pad(x, user=2, block=at["block"])
        self.assertTrue(p.installed())
        p.set(BUTTONS["a"], lt=255)
        raw = x.read_memory(at["block"], 20)
        self.assertEqual(raw[:4], b"INJ1")
        self.assertEqual(struct.unpack(">I", raw[4:8])[0], 2)
        self.assertEqual(struct.unpack(">H", raw[16:18])[0], BUTTONS["a"])
        self.assertEqual(raw[18], 255)
        p.off()
        self.assertEqual(x.read_memory(at["block"], 4), bytes(4))

    def test_record_poll_reads_ring(self):
        x = FakeXbdm()
        h = hook.Hook(x)
        at = h.install()
        h.record_start(0)
        self.assertEqual(x.read_memory(at["block"], 4), b"REC1")
        b = at["block"]
        for i in range(3):          # what the routine would write
            e = b + hook.OFF_RING + i * hook.ENTRY
            x.put(e, struct.pack(">IHBBhhhh", 1000 * i, BUTTONS["a"] * (i % 2), 0, 0, 0, 0, 0, 0))
        x.put(b + hook.OFF_RING_HEAD, struct.pack(">I", 3))
        head, got = h.record_poll(0)
        self.assertEqual(head, 3)
        self.assertEqual([tb for tb, _ in got], [0, 1000, 2000])
        self.assertEqual(h.record_poll(3)[1], [])


class FakePad:
    def __init__(self):
        self.calls = []

    def set(self, *v):
        self.calls.append(v)

    def off(self):
        self.calls.append("off")


class ReplayTest(unittest.TestCase):
    def test_replay_order(self):
        rec = {"user": 0, "events": [
            {"t": 0, "buttons": 0x1000, "lt": 0, "rt": 0, "lx": 0, "ly": 0, "rx": 0, "ry": 0},
            {"t": 0.01, "buttons": 0, "lt": 0, "rt": 0, "lx": 0, "ly": 0, "rx": 0, "ry": 0}]}
        p = FakePad()
        replay.replay(p, rec, speed=10)
        self.assertEqual(p.calls, [(0x1000, 0, 0, 0, 0, 0, 0), (0, 0, 0, 0, 0, 0, 0), "off"])
        self.assertEqual(replay.names(BUTTONS["a"] | BUTTONS["b"]), "a+b")


if __name__ == "__main__":
    unittest.main()
