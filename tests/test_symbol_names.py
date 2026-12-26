"""naming functions in a symbol file (symbols name) and finding the unnamed ones a capture shows
calling the kernel's file functions (symbols from-capture); no console"""
import unittest

from xbdsm import symbols


def db():
    return {"module": "default.xex", "base": "82000000", "functions": [
        {"address": "82001000", "name": "FUN_82001000", "source": "pdata", "confidence": "certain", "size": 72},
        {"address": "82002000", "name": "CFunc_LoadPak", "source": "engine-table", "confidence": "certain"},
        {"address": "82003000", "name": "ai_File_Open", "source": "ai-guess", "confidence": "medium"}]}


class AddName(unittest.TestCase):
    def test_upgrades_unnamed_and_keeps_size(self):
        d = db()
        e = symbols.add_name(d, 0x82001000, "CloseHandle", "confirmed-live", "high", "seen")
        self.assertEqual((e["name"], e["size"]), ("CloseHandle", 72))
        self.assertEqual(len(d["functions"]), 3)

    def test_stronger_name_kept_unless_forced(self):
        d = db()
        with self.assertRaises(ValueError):
            symbols.add_name(d, 0x82002000, "Other", "confirmed-live", "high", "seen")
        e = symbols.add_name(d, 0x82002000, "Other", "confirmed-live", "high", "seen", force=True)
        self.assertIn("was CFunc_LoadPak", e["note"])

    def test_guess_replaced_and_new_entry_sorted(self):
        d = db()
        symbols.add_name(d, 0x82003000, "CreateFileA", "confirmed-live", "high", "seen")
        symbols.add_name(d, 0x82000500, "Early", "confirmed-live", "high", "seen", size=8)
        self.assertEqual([f["address"] for f in d["functions"]][0], "82000500")

    def test_bad_input(self):
        d = db()
        for args in ((0x82001000, "has space", "confirmed-live", "high"),
                     (0x82001000, "CFunc_LoadPak", "confirmed-live", "high"),      # name taken
                     (0x82001000, "X", "made-up", "high")):
            with self.assertRaises(ValueError):
                symbols.add_name(d, *args, "seen")


class FromCapture(unittest.TestCase):
    def test_by_call_site_and_module(self):
        table = [{"address": "82001000", "size": 72}, {"address": "82004000", "size": 400},
                 {"address": "82005000", "size": 64}]
        ev = [{"module": "default.xex", "call": "NtClose", "lr": 0x82001020,
               "stack": [0x82001020, 0x82005010], "path": "GAME:\\a"},
              {"module": "default.xex", "call": "NtReadFile", "lr": 0x82004088, "path": "GAME:\\a"},
              {"call": "NtReadFile", "caller": "default.xex+0x4100"},          # old format
              {"module": "Aurora.xex", "call": "NtCreateFile", "lr": 0x82004010},   # same base
              {"call": "NtCreateFile", "caller": "FUN_82004000+0x10"}]          # module unknown
        rows = symbols.unnamed_callers(ev, db(), table)
        by = {r["address"]: r for r in rows}
        self.assertEqual(by[0x82004000]["calls"], {"NtReadFile": 2})
        self.assertEqual(by[0x82001000]["sites"], {0x1C})
        self.assertEqual(by[0x82001000]["parents"], {0x82005000: 1})
        self.assertEqual(set(by), {0x82001000, 0x82004000})


class CString(unittest.TestCase):
    def test_text_of_a_capture(self):
        from xbdsm import trace
        self.assertEqual(trace.c_string(b"GAME:\\data\\a.fsb\0junk"), "GAME:\\data\\a.fsb")
        self.assertEqual(trace.c_string(b"a\x01b"), "a\\x01b")


if __name__ == "__main__":
    unittest.main()
