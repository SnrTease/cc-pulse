import contextlib
import io
import json
import os
import unittest
from datetime import UTC, datetime, timedelta

from helpers import TempDirTest, Transcript

from cc_pulse import cli

READ = {"file_path": "/work/app/a.py"}


class CliTest(TempDirTest):
    def setUp(self):
        super().setUp()
        now = datetime.now(UTC)
        for name, age in (("aaa-1", 30), ("aab-2", 1)):
            start = now - timedelta(days=age)
            t = Transcript(start=start)
            t.prompt(0)
            t.step(0, f"{name}-c", "Read", READ)
            for line in t.lines:
                line["uuid"] = f"{name}-{line['uuid']}"
                if line["type"] == "assistant":
                    line["message"]["id"] = name
            path = self.project / f"{name}.jsonl"
            t.write(path)
            os.utime(path, (start.timestamp(), start.timestamp()))

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def ids(self, *argv):
        code, out, _ = self.run_cli("report", "--json", *argv)
        self.assertEqual(code, 0)
        return json.loads(out)["sessions"]["ids"]

    def test_session_selection(self):
        self.assertEqual(self.ids(), ["aab-2"])
        self.assertEqual(self.ids("--session", "latest"), ["aab-2"])
        self.assertEqual(self.ids("--session", "aaa"), ["aaa-1"])
        self.assertEqual(self.ids("--session", "all"), ["aab-2", "aaa-1"])
        self.assertEqual(self.ids("--days", "7"), ["aab-2"])
        self.assertEqual(self.ids("--days", "60"), ["aab-2", "aaa-1"])

    def test_selection_errors(self):
        for wanted in ("aa", "zzz"):
            code, out, err = self.run_cli("report", "--session", wanted)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("cc-pulse:", err)

    def test_text_report(self):
        code, out, _ = self.run_cli("report")
        self.assertEqual(code, 0)
        for expected in ("analysis", "main agent", "Hints:", "100.0%"):
            self.assertIn(expected, out)
        self.assertTrue(out.isascii())

    def test_inspect_and_doctor(self):
        code, out, _ = self.run_cli("inspect")
        self.assertEqual(code, 0)
        self.assertIn("not installed", out)
        self.assertNotIn("SECRET", out)
        code, out, _ = self.run_cli("doctor")
        self.assertEqual(code, 0, out)

    def test_doctor_reports_problems(self):
        (self.root / "pulse").mkdir()
        (self.root / "pulse" / "config.toml").write_text("broken")
        code, out, _ = self.run_cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("FAIL", out)


if __name__ == "__main__":
    unittest.main()
