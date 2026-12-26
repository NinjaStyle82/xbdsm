"""session records: commands run during a session are logged with their output and files, the
page and repeat script follow, and nothing is recorded outside a session (no console)"""
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from xbdsm import cli, records, report, report_session


class Flow(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()
        cfg = types.SimpleNamespace(state_dir=self.state)
        self.p = mock.patch.object(cli, "load", lambda: cfg)
        self.p.start()
        records.reset()

    def tearDown(self):
        self.p.stop()

    def open_session(self, note="test"):
        folder = records.begin(self.state, note)
        with open(os.path.join(self.state, "session.json"), "w") as fh:
            json.dump({"started": "x", "note": note, "record": folder}, fh)
        return folder

    def run_cmd(self, argv, fn, cmd="log"):
        a = types.SimpleNamespace(cmd=cmd)
        return cli._recorded(argv, a, {cmd: fn}, True)

    def test_nothing_without_session(self):
        self.run_cmd(["log"], lambda a, c, s: print("hi"))
        self.assertEqual(records.all_records(self.state), [])

    def test_commands_output_files(self):
        folder = self.open_session()
        cap = os.path.join(tempfile.mkdtemp(), "cap.jsonl")

        def capture(a, c, s):
            print("captured 3 calls")
            with open(cap, "w") as fh:
                fh.write("{}\n")
            with open(os.path.splitext(cap)[0] + ".html", "w") as fh:
                fh.write("<html>")
            run = os.path.join(self.state, "runs", "20261225-1-smoke")
            os.makedirs(run)
            open(os.path.join(run, "Game_start.png"), "wb").close()
            open(os.path.join(run, "report.html"), "w").close()
            return 0

        self.run_cmd(["remote", "trace", "xam:XamInputGetState", "--save", cap], capture, "remote")
        self.run_cmd(["launch", "nope"], lambda a, c, s: 4, "launch")
        rec = records.load(folder)
        c1, c2 = rec["commands"]
        self.assertEqual((c1["code"], c2["code"]), (0, 4))
        self.assertIn("captured 3 calls", open(os.path.join(folder, c1["output"])).read())
        names = sorted(os.path.basename(f["path"]) for f in c1["files"])
        self.assertEqual(names, ["20261225-1-smoke", "cap.html", "cap.jsonl"])
        copied = [f for f in c1["files"] if f["path"] == cap][0]
        self.assertTrue(os.path.exists(os.path.join(folder, copied["link"])))   # copied in
        page = open(os.path.join(folder, "index.html"), encoding="utf-8").read()
        self.assertIn("xbdsm remote trace xam:XamInputGetState", page)
        self.assertIn("report.html", page)                                       # the run's page
        self.assertIn("Game_start.png", page)                                    # gallery
        self.assertIn("exit 4", page)
        rep = open(os.path.join(folder, "repeat.ps1")).read()
        self.assertIn("python -m xbdsm launch nope", rep)

    def test_session_started_and_ended_inside_one_command(self):
        def smoke(a, c, s):                   # like smoke: opens and closes its own session
            f = records.begin(self.state, "smoke test")
            print("PASS")
            records.finish(f, "known-good restored")
            return 0

        self.run_cmd(["smoke", "Game"], smoke, "smoke")
        (folder,) = records.all_records(self.state)
        rec = records.load(folder)
        self.assertEqual(rec["end"], "known-good restored")
        self.assertEqual(rec["commands"][0]["argv"], ["smoke", "Game"])
        self.assertEqual(report.kind_of(folder), "session")

    def test_exception_recorded_and_raised(self):
        folder = self.open_session()

        def boom(a, c, s):
            raise RuntimeError("bad")

        with self.assertRaises(RuntimeError):
            self.run_cmd(["log"], boom)
        c = records.load(folder)["commands"][0]
        self.assertEqual((c["code"], c["error"]), (1, "RuntimeError: bad"))
        self.assertIn("in boom", open(os.path.join(folder, c["output"])).read())   # traceback kept

    def test_build_checksum(self):
        folder = self.open_session()
        b = os.path.join(tempfile.mkdtemp(), "AnyLink360.xex")
        with open(b, "wb") as fh:
            fh.write(b"xex")
        self.run_cmd(["deploy", b], lambda a, c, s: 0, "deploy")
        c = records.load(folder)["commands"][0]
        self.assertEqual(c["build"]["name"], "AnyLink360.xex")
        self.assertEqual(len(c["build"]["sha256"]), 64)
        self.assertIn("Builds", report_session.write_report(folder) and
                      open(os.path.join(folder, "index.html"), encoding="utf-8").read())


class NoDuplicateFunctions(unittest.TestCase):
    def test_cli(self):
        """a second def with the same name silently replaces the first (it broke `log` once)"""
        import re
        src = open(cli.__file__, encoding="utf-8").read()
        names = re.findall(r"^def (\w+)\(", src, re.M)
        self.assertEqual([n for n in set(names) if names.count(n) > 1], [])


if __name__ == "__main__":
    unittest.main()
