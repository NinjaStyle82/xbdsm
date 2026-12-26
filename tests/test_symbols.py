"""Symbol databases: dump parsing, imports, .pdata, engine tables (fake memory, no console)."""
import json
import os
import struct
import tempfile
import unittest

from xbdsm import symbols

BASE = 0x82000000
RDATA, PDATA, TEXT, DATA = 0x400, 0x1000, 0x2000, 0x6000
SIZE = 0x8000
KRNL, XAM = 0x80040000, 0x815F0000
X_CODE = symbols.SCN_EXEC | symbols.SCN_READ | symbols.SCN_CODE
X_RO = symbols.SCN_READ | 0x40
X_RW = symbols.SCN_READ | symbols.SCN_WRITE | 0x40


def pe(sections, pdata=None):
    h = bytearray(0x400)
    h[:2] = b"MZ"
    h[0x3C:0x40] = struct.pack("<I", 0x80)
    h[0x80:0x84] = b"PE\0\0"
    h[0x86:0x88] = struct.pack("<H", len(sections))
    h[0x88:0x8C] = struct.pack("<I", 0x4876A81A)
    h[0x94:0x96] = struct.pack("<H", 0xE0)
    opt = 0x80 + 24
    if pdata:
        h[opt + 96 + 24:opt + 96 + 32] = struct.pack("<II", *pdata)
    o = opt + 0xE0
    for name, va, size, flags in sections:
        h[o:o + 8] = name.ljust(8, b"\0")
        h[o + 8:o + 16] = struct.pack("<II", size, va)
        h[o + 36:o + 40] = struct.pack("<I", flags)
        o += 40
    return bytes(h)


def thunk(target, addi=False):
    if addi:
        hi = ((target >> 16) + (1 if target & 0x8000 else 0)) & 0xFFFF
        return struct.pack(">IIII", 0x3D600000 | hi, 0x396B0000 | (target & 0xFFFF), 0x7D6903A6,
                           0x4E800420)
    return struct.pack(">IIII", 0x3D600000 | (target >> 16), 0x616B0000 | (target & 0xFFFF),
                       0x7D6903A6, 0x4E800420)


def export_table(imgbase, offsets, first=1):
    return (b"\x12" * 12 + bytes(8) + bytes(12) +
            struct.pack(">III", imgbase >> 16, len(offsets), first) +
            b"".join(struct.pack(">I", o) for o in offsets))


def game_image():
    img = bytearray(SIZE)
    sections = [(b".rdata", RDATA, 0xA00, X_RO), (b".pdata", PDATA, 0x18, X_RO),
                (b".text", TEXT, 0x3000, X_CODE), (b".data", DATA, 0x1000, X_RW)]
    img[:0x400] = pe(sections, pdata=(PDATA, 0x18))
    # .pdata: three functions; packed = prolog | len << 8 | flags << 30
    for i, (start, n) in enumerate(((TEXT, 4), (TEXT + 0x10, 8), (TEXT + 0x40, 0x10))):
        img[PDATA + 8 * i:PDATA + 8 * i + 8] = struct.pack(">II", BASE + start, 2 | n << 8)
    # thunks to XamInputGetState (xam 0x191) and KeBugCheck (krnl 0x0A? use ordinal 3)
    img[TEXT + 0x1000:TEXT + 0x1010] = thunk(XAM + 0x1014E8)
    img[TEXT + 0x1010:TEXT + 0x1020] = thunk(KRNL + 0x8FF0, addi=True)        # lo has bit 15
    img[TEXT + 0x1020:TEXT + 0x1030] = thunk(0x81234567)                         # unknown target
    # import slots in .data
    img[DATA + 0x100:DATA + 0x104] = struct.pack(">I", XAM + 0x1014E8)
    # script-function table, 8-byte entries: name strings in .rdata, code in .text
    names = [b"LoadPak", b"UnloadPak", b"SpawnScriptNow", b"Printf", b"Stub1", b"Stub2",
             b"Wait", b"Kill", b"IsAlive"]
    o = 0x500
    table = DATA + 0x200
    for i, n in enumerate(names):
        img[o:o + len(n) + 1] = n + b"\0"
        target = BASE + TEXT + 0x100 + 0x20 * i if not n.startswith(b"Stub") else BASE + TEXT + 0x900
        img[table + 8 * i:table + 8 * i + 8] = struct.pack(">II", BASE + o, target)
        o += len(n) + 1
    # a Havok-style class table (12-byte entries): found but not used for names
    hk = DATA + 0x400
    for i in range(9):
        n = b"hkpThing%d" % i
        img[o:o + len(n) + 1] = n + b"\0"
        img[hk + 12 * i:hk + 12 * i + 12] = struct.pack(">III", BASE + o, BASE + TEXT + 0xA00 + 8 * i, 0)
        o += len(n) + 1
    return bytes(img)


class FakeXbdm:
    def __init__(self):
        self.mem = {}
        self.put(BASE, game_image())
        krnl = bytearray(0x10000)
        offs = [0x1000, 0, 0x8FF0] + [0x100 + 4 * i for i in range(20)]
        krnl[0x4000:0x4000 + 44 + 4 * len(offs)] = export_table(KRNL, offs)
        self.put(KRNL, bytes(krnl))
        xam = bytearray(0x200000)
        offs = [0] * 0x191
        offs[0x190] = 0x1014E8
        for i in range(0x120):
            offs[i] = 0x2000 + 4 * i
        xam[0x180000:0x180000 + 44 + 4 * len(offs)] = export_table(XAM, offs)
        self.put(XAM, bytes(xam))

    def put(self, addr, data):
        self.mem[addr] = bytes(data)

    def read_memory(self, addr, n):
        for start, d in self.mem.items():
            if start <= addr < start + len(d):
                o = addr - start
                return d[o:o + n].ljust(n, b"\0")
        return bytes(n)

    def modules(self):
        return [{"name": "xboxkrnl.exe", "base": hex(KRNL), "size": "0x10000"},
                {"name": "xam.xex", "base": hex(XAM), "size": "0x200000"},
                {"name": "default.xex", "base": hex(BASE), "size": hex(SIZE),
                 "timestamp": "0x4876a81a", "check": "0x00a6e966"}]

    def cmd(self, c):
        return 'name="\\Device\\Package_0\\default.xex"'


class TestTables(unittest.TestCase):
    def test_xenia_table(self):
        t = symbols.parse_xenia_table(
            "XE_EXPORT(xam,      0x00000191, XamInputGetState,       kFunction),\n"
            "XE_EXPORT(xboxkrnl, 0x0000000C, ExConsoleGameRegion,    kVariable),\n")
        self.assertEqual(t, {0x191: ("XamInputGetState", "function"),
                             0xC: ("ExConsoleGameRegion", "variable")})

    def test_shipped_exports(self):
        self.assertEqual(symbols.export_name("xam.xex", 0x191), ("XamInputGetState", "function"))
        self.assertEqual(symbols.export_name("xboxkrnl.exe", 1)[0], "DbgBreakPoint")
        self.assertIsNone(symbols.export_name("xam.xex", 0xFFFFF))


class TestParsing(unittest.TestCase):
    def setUp(self):
        self.img = game_image()

    def test_pe_info(self):
        info = symbols.pe_info(self.img[:0x400])
        self.assertEqual([s["name"] for s in info["sections"]], [".rdata", ".pdata", ".text", ".data"])
        self.assertEqual(info["sections"][2]["perms"], "r-x")
        self.assertEqual(info["sections"][3]["perms"], "rw-")
        self.assertEqual(info["pdata"], [PDATA, 0x18])
        self.assertEqual(info["timestamp"], 0x4876A81A)

    def test_pdata(self):
        p = symbols.parse_pdata(self.img[PDATA:PDATA + 0x18])
        self.assertEqual([(f["start"], f["size"]) for f in p],
                         [(BASE + TEXT, 0x10), (BASE + TEXT + 0x10, 0x20), (BASE + TEXT + 0x40, 0x40)])
        self.assertEqual(p[0]["prolog"], 8)
        self.assertFalse(p[0]["exception"])

    def test_thunks(self):
        t = symbols.find_thunks(self.img, BASE, [(BASE + TEXT, BASE + TEXT + 0x3000)])
        self.assertEqual(t, {BASE + TEXT + 0x1000: XAM + 0x1014E8,
                             BASE + TEXT + 0x1010: KRNL + 0x8FF0,
                             BASE + TEXT + 0x1020: 0x81234567})

    def test_export_table(self):
        x = FakeXbdm()
        krnl = symbols.module_exports(x, x.modules()[0])
        self.assertEqual((len(krnl), krnl[1], krnl[3]), (22, KRNL + 0x1000, KRNL + 0x8FF0))
        self.assertNotIn(2, krnl)
        xam = symbols.module_exports(x, x.modules()[1])
        self.assertEqual(xam[0x191], XAM + 0x1014E8)
        cache = {}
        symbols.module_exports(x, x.modules()[1], cache)
        self.assertEqual(symbols.module_exports(None, x.modules()[1], cache)[0x191], XAM + 0x1014E8)

    def test_name_imports(self):
        thunks = {1: XAM + 0x1014E8, 2: KRNL + 0x8FF0, 3: 0x81234567}
        out = symbols.name_imports(thunks, {"xam.xex": {0x191: XAM + 0x1014E8},
                                            "xboxkrnl.exe": {3: KRNL + 0x8FF0}})
        self.assertEqual([(o["module"], o["ordinal"], o["name"]) for o in out],
                         [("xam.xex", 0x191, "XamInputGetState"),
                          ("xboxkrnl.exe", 3, "DbgPrint"), (None, None, None)])

    def test_engine_tables(self):
        info = symbols.pe_info(self.img[:0x400])
        rows = symbols.engine_tables(self.img, BASE, info["sections"])
        strides = {r["stride"] for r in rows}
        self.assertEqual(strides, {8, 12})
        script = symbols.script_function_entries(rows)
        self.assertEqual(len(script), 9)
        self.assertEqual(script[0]["name"], "LoadPak")
        self.assertEqual(script[0]["target"], BASE + TEXT + 0x100)

    def test_engine_tables_need_a_run(self):
        info = symbols.pe_info(self.img[:0x400])
        self.assertEqual(symbols.engine_tables(self.img, BASE, info["sections"], min_run=10), [])


class TestDumpAndBuild(unittest.TestCase):
    def test_dump_then_build(self):
        x = FakeXbdm()
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "game.bin")
            meta = symbols.dump_module(x, "default.xex", out, os.path.join(d, "c", "exp.json"),
                                       title="415607F7")
            with open(out, "rb") as fh:
                self.assertEqual(fh.read(), game_image())
            with open(os.path.join(d, "game.json")) as fh:
                self.assertEqual(json.load(fh)["title_id"], "415607F7")
            self.assertTrue(os.path.exists(os.path.join(d, "c", "exp.json")))
        self.assertEqual(meta["functions"], 3)
        self.assertEqual(meta["timestamp"], 0x4876A81A)
        self.assertEqual([t["name"] for t in meta["imports"]], ["XamInputGetState", "DbgPrint", None])
        self.assertEqual([(s["address"], s["name"]) for s in meta["import_slots"]],
                         [(BASE + DATA + 0x100, "XamInputGetState")])

        db = symbols.build_symbols(game_image(), meta, "Test Game")
        by = {f["name"]: f for f in db["functions"]}
        self.assertEqual(by["XamInputGetState"]["source"], "import")
        self.assertEqual(by["CFunc_LoadPak"]["address"], f"{BASE + TEXT + 0x100:08X}")
        self.assertEqual(by["CFunc_LoadPak"]["confidence"], "certain")
        self.assertIn("Stub2", by["CFunc_Shared_Stub1"]["note"])
        self.assertEqual(by["CFunc_Shared_Stub1"]["confidence"], "high")
        self.assertFalse(any(n.startswith("CFunc_hk") for n in by))
        self.assertEqual(db["module_timestamp"], "4876A81A")
        self.assertEqual(db["base"], f"{BASE:08X}")
        self.assertNotIn("size", by["CFunc_LoadPak"])          # not in the fake .pdata
        extra = {"functions": [{"address": f"{BASE + TEXT + 0x40:08X}", "name": "f",
                                "source": "ai-guess", "confidence": "low"}]}
        self.assertEqual(symbols.add_sizes(extra, game_image(), meta), 1)
        self.assertEqual(extra["functions"][0]["size"], 0x40)  # 0x10 instructions
        self.assertEqual(by["XamInputGetState"]["size"], 16)  # a thunk

    def test_missing_module(self):
        with self.assertRaises(symbols.XbdmError):
            symbols.dump_module(FakeXbdm(), "nothere.xex", os.devnull)


class TestSymbolFiles(unittest.TestCase):
    def entry(self, **kw):
        e = {"address": "82001000", "name": "f", "source": "ai-guess", "confidence": "low"}
        e.update(kw)
        return e

    def test_check(self):
        symbols.check_symbols({"functions": [self.entry()]})
        with self.assertRaises(ValueError):
            symbols.check_symbols({"functions": [self.entry(source="vibes")]})
        with self.assertRaises(ValueError):
            symbols.check_symbols({"functions": [self.entry(confidence="sure")]})
        with self.assertRaises(ValueError):
            symbols.check_symbols({"functions": [self.entry(), self.entry(name="g")]})
        with self.assertRaises(ValueError):
            symbols.check_symbols({"functions": [{"address": "82001000", "name": "x"}]})

    def test_merge_keeps_existing_labels(self):
        old = {"title_id": "T", "functions": [self.entry(name="ai_Mine", note="looked")]}
        new = {"title_id": "T", "game": "G", "functions": [
            self.entry(name="CFunc_X", source="engine-table", confidence="certain"),
            self.entry(address="82002000", name="Other")]}
        m = symbols.merge_symbols(old, new)
        self.assertEqual([f["name"] for f in m["functions"]], ["ai_Mine", "Other"])
        self.assertEqual(m["game"], "G")

    def test_save_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            symbols.save_symbols({"functions": [self.entry()]}, p)
            self.assertEqual(symbols.load_symbols(p)["functions"][0]["name"], "f")


class TestLookup(unittest.TestCase):
    """the database API other commands use: name <-> address for a loaded module"""

    def db(self, **kw):
        d = {"format": "xbdsm-symbols/1", "title_id": "415607F7", "module": "default.xex",
             "module_timestamp": "4876A81A", "base": "82000000", "functions": [
                 {"address": "82100000", "name": "CFunc_LoadPak", "source": "engine-table",
                  "confidence": "certain", "size": 0x40},
                 {"address": "82100100", "name": "XamInputGetState", "source": "import",
                  "confidence": "certain"},
                 {"address": "82100200", "name": "ai_Guess", "source": "ai-guess",
                  "confidence": "low", "size": 8}]}
        d.update(kw)
        return d

    def test_name_at(self):
        s = symbols.Symbols(self.db())
        self.assertEqual(s.name_at(0x82100000), "CFunc_LoadPak")
        self.assertEqual(s.name_at(0x82100010), "CFunc_LoadPak+0x10")
        self.assertIsNone(s.name_at(0x82100040))          # past its end
        self.assertEqual(s.name_at(0x82100100), "XamInputGetState")
        self.assertIsNone(s.name_at(0x82100104))          # no size: exact start only
        self.assertIsNone(s.name_at(0x80000000))
        self.assertEqual(s.lookup(0x82100204)[0]["source"], "ai-guess")

    def test_address_of(self):
        s = symbols.Symbols(self.db())
        self.assertEqual(s.address_of("CFunc_LoadPak"), 0x82100000)
        self.assertEqual(s.address_of("cfunc_loadpak+0x10"), 0x82100010)
        self.assertEqual(s.address_of("ai_Guess+4"), 0x82100204)
        self.assertIsNone(s.address_of("Nope"))

    def test_rebase(self):
        s = symbols.Symbols(self.db(), base=0x83000000)
        self.assertEqual(s.address_of("CFunc_LoadPak"), 0x83100000)
        self.assertEqual(s.name_at(0x83100008), "CFunc_LoadPak+0x8")

    def test_for_title_checks_the_build(self):
        with tempfile.TemporaryDirectory() as d:
            symbols.save_symbols(self.db(), os.path.join(d, "415607F7.json"))
            self.assertEqual(symbols.bundled_titles([d]), ["415607F7"])
            self.assertEqual(len(symbols.Symbols.for_title("415607f7", dirs=[d])), 3)
            self.assertIsNotNone(symbols.Symbols.for_title("415607F7", 0x4876A81A, dirs=[d]))
            self.assertIsNone(symbols.Symbols.for_title("415607F7", 0x12345678, dirs=[d]))
            self.assertIsNone(symbols.Symbols.for_title("4156081A", dirs=[d]))

    def test_for_module(self):
        x = FakeXbdm()
        with tempfile.TemporaryDirectory() as d:
            symbols.save_symbols(self.db(base=f"{BASE:08X}"), os.path.join(d, "415607F7.json"))
            s = symbols.Symbols.for_module(x, title="415607F7", dirs=[d])
            self.assertEqual(s.base, BASE)
            # no title from xbeinfo (GOD games): the module timestamp picks the file
            self.assertEqual(symbols.Symbols.for_module(x, dirs=[d]).title_id, "415607F7")
            other = self.db(base=f"{BASE:08X}")
            other["module_timestamp"] = "12345678"
            symbols.save_symbols(other, os.path.join(d, "415607F7.json"))
            self.assertIsNone(symbols.Symbols.for_module(x, dirs=[d]))   # no file for this build
            self.assertIsNone(symbols.Symbols.for_module(x, "other.xex", "415607F7", dirs=[d]))

    def test_export_ordinal(self):
        self.assertEqual(symbols.export_ordinal("xam.xex", "XamInputGetState"), 401)
        self.assertEqual(symbols.export_ordinal("xboxkrnl.exe", "DbgPrint"), 3)
        self.assertIsNone(symbols.export_ordinal("xam.xex", "NoSuchExport"))

    def test_bundled_database(self):
        """every file shipped in xbdsm/data/symbols loads, and says which build it is for"""
        titles = symbols.bundled_titles([symbols.SYMBOLS_DIR])
        self.assertIn("415607F7", titles)
        for t in titles:
            s = symbols.Symbols.for_title(t, dirs=[symbols.SYMBOLS_DIR])
            self.assertEqual(s.title_id, t)
            self.assertIsNotNone(s.timestamp)
            self.assertTrue(len(s) > 0)



class TestSystemNames(unittest.TestCase):
    """names inside the kernel/xam: exports from their export table, sized by their .pdata"""

    def image(self):
        base = 0x80040000
        img = bytearray(0x3000)
        img[:0x400] = pe([(b".text", 0x1000, 0x1000, X_CODE), (b".pdata", 0x2000, 0x10, X_RO),
                          (b".data", 0x2400, 0x800, X_RW)], pdata=(0x2000, 0x10))
        img[0x2000:0x2008] = struct.pack(">II", base + 0x1100, (0x10 << 8) | 2)   # 16 instructions
        offs = [0] * 16
        offs[2], offs[3], offs[4], offs[5] = 0x1100, 0x1200, 0x2900, 0x1100      # ordinals 3..6
        t = export_table(base, offs)
        img[0x2800:0x2800 + len(t)] = t
        return bytes(img), base

    def test_db(self):
        img, base = self.image()
        db = symbols.system_symbols_db(img, "xboxkrnl.exe", base, 0x12345678)
        by = {f["address"]: f for f in db["functions"]}
        self.assertEqual(sorted(by), ["80041100", "80041200"])           # data and repeat dropped
        self.assertEqual(by["80041100"]["name"], symbols.export_name("xboxkrnl.exe", 3)[0])
        self.assertEqual(by["80041100"]["size"], 0x40)
        self.assertNotIn("size", by["80041200"])                        # no .pdata entry
        s = symbols.Symbols(db)
        name = symbols.export_name("xboxkrnl.exe", 3)[0]
        self.assertEqual(s.name_at(base + 0x1108), name + "+0x8")
        self.assertIsNone(s.name_at(base + 0x1140))                      # past its end
        self.assertIsNone(s.name_at(base + 0x1204))                      # size unknown: start only

    def test_set(self):
        img, base = self.image()
        sysn = symbols.Symbols(symbols.system_symbols_db(img, "xboxkrnl.exe", base))
        game = symbols.Symbols({"format": 1, "title_id": "415607F7", "module": "default.xex",
                                "base": "82000000", "functions": [
                                    {"address": "82001000", "name": "GameFn", "source": "ai-guess",
                                     "confidence": "low", "size": 0x20}]})
        st = symbols.SymbolSet(game, [sysn])
        self.assertEqual(st.name_at(0x82001004), "GameFn+0x4")
        self.assertTrue(st.name_at(base + 0x1104).endswith("+0x4"))
        self.assertEqual(st.address_of("GameFn"), 0x82001000)
        self.assertIsNone(st.address_of(symbols.export_name("xboxkrnl.exe", 3)[0]))   # not a target
        self.assertEqual(len(st), 1)
        self.assertIsNone(symbols.SymbolSet(None, [sysn]).address_of("GameFn"))


if __name__ == "__main__":
    unittest.main()
