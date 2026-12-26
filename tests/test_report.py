"""the capture page: lanes, file table, call tree, and a page that is one self-contained file"""
import json
import os
import tempfile
import unittest

from xbdsm import report

EVENTS = [
    {"t": 1000, "kind": "open", "call": "NtCreateFile", "caller": "Aurora.xex+0x10", "path": "Hdd1:\\a.bin",
     "stack_names": ["Aurora.xex+0x10", "Aurora.xex+0x200"]},
    {"t": 1000 + 50_000, "kind": "read", "call": "NtReadFile", "caller": "XamLoaderLaunchTitleEx+0x4BC",
     "path": "Hdd1:\\a.bin", "length": 4096, "stack_names": ["xam.xex+0x90", "Aurora.xex+0x200"]},
    {"t": 1000 + 100_000, "kind": "stat", "call": "NtQueryFullAttributesFile", "caller": "0x801F1808",
     "path": "GAME:\\</script>x", "stack_names": []},
    {"t": 1000 + 150_000, "kind": "open", "call": "NtOpenFile", "caller": "default.xex+0x4B0140",
     "path": "GAME:\\data\\qb.pak.xen"},
]


class ReportTest(unittest.TestCase):
    def test_analyse(self):
        a = report.analyse(EVENTS)
        self.assertEqual(a["lanes"], ["Aurora.xex", "xam.xex", "no module", "default.xex"])
        self.assertAlmostEqual(a["span_ms"], 3.0)
        f = {r["path"]: r for r in a["files"]}["Hdd1:\\a.bin"]
        self.assertEqual((f["open"], f["read"], f["bytes"]), (1, 1, 4096))
        # outermost frame first: Aurora+0x200 holds both stacked calls
        self.assertEqual(a["tree"]["Aurora.xex+0x200"]["n"], 2)
        self.assertIn("default.xex+0x4B0140", a["tree"])          # no stack: grouped by caller

    def test_page(self):
        d = tempfile.mkdtemp()
        cap = os.path.join(d, "cap.jsonl")
        with open(cap, "w", encoding="utf-8") as fh:
            fh.write("\n".join(json.dumps(e) for e in EVENTS) + "\n")
        out = report.write_report(cap)
        self.assertEqual(out, os.path.join(d, "cap.html"))
        page = open(out, encoding="utf-8").read()
        self.assertEqual(page.count("</script>"), 1)               # paths can't close the script
        self.assertNotIn("http", page.split("<script>")[0].replace("http-equiv", ""))
        self.assertIn("qb.pak.xen", page)

    def test_empty(self):
        self.assertIn("0", report.render([], "empty"))


if __name__ == "__main__":
    unittest.main()
