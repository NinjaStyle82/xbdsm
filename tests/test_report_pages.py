"""the run, hang and trace pages, profile masking and `report` picking the right page; all
from small made-up inputs (no console)"""
import json
import os
import tempfile
import unittest

from xbdsm import pages, report, report_hang, report_run, report_trace, trace


def write(folder, name, obj):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
        if isinstance(obj, str):
            fh.write(obj)
        else:
            json.dump(obj, fh)


class MaskTest(unittest.TestCase):
    def test_profiles_hidden_shared_kept(self):
        raw = r"Content\E0000123456789AB\415607F7 Content\0000000000000000\x"
        self.assertEqual(pages.mask_profiles(raw), r"Content\PROFILE\415607F7 Content\0000000000000000\x")
        js = json.dumps(raw)                                   # as it sits inside a page's data
        self.assertNotIn("E0000123", pages.mask_profiles(js))
        self.assertEqual(pages.mask_profiles("Content/E0000FEDCBA98765/"), "Content/PROFILE/")


HANG = {"why": "smoke: no frames", "time": "2026-12-25 18:01:36", "symbols": "415607F7 (1493 names)",
        "modules": [{"name": "xboxkrnl.exe", "base": "0x80040000", "size": "0x1b0000"},
                    {"name": "default.xex", "base": "0x82000000", "size": "0x1000000"}],
        "threads": [
            {"thread": "0xFB000010", "iar": "default.xex+0x1234", "lr": "ai_File_Open+0x10 (default.xex+0x4B0140)",
             "stack": ["default.xex+0x2000"]},
            *[{"thread": f"0xFB0000{20 + i}", "iar": "xboxkrnl.exe+0x35360", "lr": "xboxkrnl.exe+0x332FC",
               "stack": ["xam.xex+0xC94D0"]} for i in range(3)],
            {"thread": "0xFB000040", "iar": "xboxkrnl.exe+0x35360", "lr": "KeWaitForSingleObject+0x1DC (xboxkrnl.exe+0x332FC)",
             "stack": ["default.xex+0x9999"]},
            {"thread": "0xFB000050", "iar": "0x58417564", "lr": "0x00000028", "stack": []}]}


class HangTest(unittest.TestCase):
    def test_states_and_groups(self):
        a = report_hang.analyse(HANG)
        self.assertEqual(a["counts"], {"running": 1, "waiting": 4, "unreadable": 1})
        self.assertEqual(a["groups"][0]["state"], "running")          # the interesting one first
        self.assertEqual(len(a["groups"][1]["threads"]), 3)            # same stack: one row
        self.assertEqual(a["in_game"], 2)

    def test_page(self):
        d = tempfile.mkdtemp()
        write(d, "report.json", HANG)
        write(d, "screen.png", "png")
        out = report.auto(d)
        page = open(out, encoding="utf-8").read()
        self.assertEqual(out, os.path.join(d, "report.html"))
        self.assertIn('src="screen.png"', page)
        self.assertIn("ai_File_Open+0x10", page)
        self.assertIn("from", page)                                    # who is waiting


RUN_NEW = {"build": "smoke", "result": "FAIL", "steps": [
    {"name": "session opened", "ok": True, "detail": "", "game": ""},
    {"name": "game started", "ok": True, "detail": "Halo: Reach", "game": "Halo: Reach"},
    {"name": "game kept drawing", "ok": False, "detail": "no new frames", "game": "Halo: Reach"}],
    "fps": {"Halo: Reach": {"fence": {"fps": 32.9, "worst_half_second": 0.0},
                            "frame_times": {"fps": 59.7, "frame_ms_median": 15.99, "frame_ms_p99": 34.19, "over_34ms": 5}}}}
RUN_OLD_FPS = {"Guitar Hero III": {"fps": 60.0, "frame_ms_p99": 16.89}, "Halo 3": {"error": "no swaps recorded"}}


class RunTest(unittest.TestCase):
    def test_fps_formats(self):
        self.assertEqual(report_run.fps_parts(RUN_NEW["fps"]["Halo: Reach"])[0]["fps"], 32.9)
        fence, ft, err = report_run.fps_parts(RUN_OLD_FPS["Guitar Hero III"])
        self.assertEqual((fence, ft["fps"], err), ({}, 60.0, ""))
        self.assertEqual(report_run.fps_parts(RUN_OLD_FPS["Halo 3"])[2], "no swaps recorded")

    def test_page(self):
        d = tempfile.mkdtemp()
        write(d, "report.json", RUN_NEW)
        write(d, "Halo_Reach_start.png", "png")
        write(d, "Halo_Reach.log", "log")
        page = open(report.auto(d), encoding="utf-8").read()
        self.assertIn("FAIL", page)
        self.assertIn("What failed", page)
        self.assertIn("Halo: Reach: game kept drawing", page)
        self.assertIn('src="Halo_Reach_start.png"', page)
        self.assertIn('href="Halo_Reach.log"', page)
        self.assertIn("32.9", page)

    def test_page_elsewhere_links_back(self):
        d = tempfile.mkdtemp()
        run = os.path.join(d, "run")
        write(run, "report.json", RUN_NEW)
        write(run, "Halo_Reach_start.png", "png")
        page = open(report.auto(run, out=os.path.join(d, "page.html")), encoding="utf-8").read()
        self.assertIn('src="run/Halo_Reach_start.png"', page)


class FakeTracer:
    """just what Tracer.record needs"""
    mods = [{"name": "default.xex", "base": "0x82000000", "size": "0x1000000"}]
    module_of = trace.Tracer.module_of
    record = trace.Tracer.record

    def where(self, a):
        return f"default.xex+0x{a - 0x82000000:X}"

    def stack(self, hit):
        return [hit["lr"], 0x82002004]


class TraceTest(unittest.TestCase):
    def recs(self):
        t = FakeTracer()
        out = []
        for i in range(10):
            hit = {"tb": 1000 + i * 833_333, "name": "XamInputGetState", "caller": "default.xex+0x252F04",
                   "lr": 0x82252F08, "sp": 0x7004B8A0, "args": [i % 4, 0, 0x7004B8A0, 2, 0, 0, 0, 0],
                   "f1": 0.0, "frames": [], "data": None}
            out.append(t.record(hit, with_stack=True))
        return out

    def test_record(self):
        r = self.recs()[0]
        self.assertEqual(r["module"], "default.xex")
        self.assertEqual(r["stack_names"], ["default.xex+0x252F04", "default.xex+0x2000"])
        json.dumps(r)                                                  # JSON-ready

    def test_page(self):
        d = tempfile.mkdtemp()
        cap = os.path.join(d, "trace.jsonl")
        write(d, "trace.jsonl", "\n".join(json.dumps(r) for r in self.recs()) + "\n")
        self.assertEqual(report.kind_of(cap), "trace")
        a = report_trace.analyse(self.recs())
        f = a["funcs"]["XamInputGetState"]
        self.assertEqual(len(f["args"][0]), 4)                         # r3: 4 controllers
        self.assertEqual(len(f["args"][3]), 1)                         # r6 always the same
        page = open(report.auto(cap), encoding="utf-8").read()
        self.assertIn("always the same", page)
        self.assertIn("Call stacks", page)


class KindTest(unittest.TestCase):
    def test_kinds(self):
        d = tempfile.mkdtemp()
        write(d, "f.jsonl", json.dumps({"t": 1, "kind": "open", "call": "NtCreateFile", "caller": "x"}) + "\n")
        self.assertEqual(report.kind_of(os.path.join(d, "f.jsonl")), "files")
        write(d, "bad.txt", "hello\n")
        with self.assertRaises(ValueError):
            report.kind_of(os.path.join(d, "bad.txt"))
        with self.assertRaises(ValueError):
            report.kind_of(d)                                          # no report.json


if __name__ == "__main__":
    unittest.main()
