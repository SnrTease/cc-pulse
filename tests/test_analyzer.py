import json
import unittest

from helpers import START, TempDirTest, Transcript, text, tool

from cc_pulse.analyzer import _percentages, analyze
from cc_pulse.render import render
from cc_pulse.rules import CATEGORIES, load_rules
from cc_pulse.sources import claude_code

READ = {"file_path": "/work/app/a.py"}
AUTO = {"permissionDecision": {"decision": "accept", "source": "config"}}


class AnalyzerTest(TempDirTest):
    def analyze(self, *names, idle_cap=300, since=None):
        rules = load_rules()
        paths = [self.project / f"{name}.jsonl" for name in names or ("s1",)]
        sessions = [claude_code.load_session(path, rules.looks_failed) for path in paths]
        return analyze(sessions, rules, idle_cap, since)

    def save(self, transcript, name="s1"):
        transcript.write(self.project / f"{name}.jsonl")

    def save_subagent(self, transcript, parent=""):
        base = self.project / "s1" / "subagents" / f"agent-{transcript.agent_id}"
        transcript.write(base.with_suffix(".jsonl"))
        base.with_suffix(".meta.json").write_text(json.dumps({"toolUseId": parent}), "utf-8")

    def test_every_category_and_totals(self):
        t = Transcript()
        t.prompt(0)
        steps = [
            ("Read", READ), ("Write", {"file_path": "/work/app/b.py"}), ("Edit", READ),
            ("Bash", {"command": "pytest"}), ("Bash", {"command": "docker ps"}),
            ("Agent", {"prompt": "SECRET"}), ("TodoWrite", {}),
        ]
        for index, (name, tool_input) in enumerate(steps):
            t.step(index * 2, f"c{index}", name, tool_input)
        self.save(t)
        report = self.analyze()
        for category in CATEGORIES:
            with self.subTest(category=category):
                row = report["categories"][category]
                self.assertEqual((row["seconds"], row["calls"], row["tokens"]), (2.0, 1, 60))
        for metric in ("seconds_pct", "calls_pct", "tokens_pct"):
            total = sum(row[metric] for row in report["categories"].values())
            self.assertAlmostEqual(total, 100.0)

    def test_idle_cap(self):
        t = Transcript()
        t.prompt(0)
        t.model(10, "m1", tool("c1", "Bash", command="pytest"))
        t.result(1010, "c1")  # nothing says it was approved automatically
        self.save(t)
        report = self.analyze(idle_cap=300)
        self.assertEqual(report["categories"]["testing"]["seconds"], 310.0)
        self.assertEqual(report["excluded_seconds"]["over_idle_cap"], 700.0)
        self.assertEqual(self.analyze(idle_cap=60)["categories"]["testing"]["seconds"], 70.0)

    def test_long_automatic_tool_run_is_not_idle(self):
        t = Transcript()
        t.prompt(0)
        t.model(10, "m1", tool("c1", "Bash", command="pytest"))
        t.result(1010, "c1", **AUTO)
        self.save(t)
        self.assertEqual(self.analyze()["categories"]["testing"]["seconds"], 1010.0)

    def test_waiting_is_not_active_time(self):
        t = Transcript()
        t.prompt(0)
        t.model(5, "m1", text())
        t.prompt(105)  # the user thinks for 100 s
        t.model(110, "m2", tool("c1", "AskUserQuestion", questions=[]))
        t.result(140, "c1", **AUTO)  # and answers a question after 30 s
        t.model(141, "m3", tool("c2", "Bash", command="ls"))
        t.result(151, "c2", error=True, toolDenialKind="user-rejected")
        t.prompt(171, origin={"kind": "task-notification"})
        self.save(t)
        report = self.analyze()
        self.assertEqual(report["totals"]["seconds"], 11.0)
        self.assertEqual(report["excluded_seconds"]["user_wait"], 140.0)
        self.assertEqual(report["excluded_seconds"]["background_wait"], 20.0)

    def test_main_and_subagents(self):
        t = Transcript()
        t.prompt(0)
        t.model(2, "m1", tool("spawn", "Agent", prompt="x"))
        t.result(52, "spawn", **AUTO)
        self.save(t)
        s = Transcript("abc")
        s.prompt(3)
        s.step(3, "s1", "Read", READ)
        s.step(5, "s2", "Grep", {"pattern": "x"})
        self.save_subagent(s, parent="spawn")
        report = self.analyze()
        main, sub = report["agents"]["main"], report["agents"]["subagents"]
        self.assertEqual((main["calls"], main["seconds"], main["tokens"]), (1, 2.0, 60))
        self.assertEqual((sub["calls"], sub["seconds"], sub["tokens"]), (2, 4.0, 120))
        self.assertEqual(sub["count"], 1)
        # Waiting for a subagent is not orchestration work; its own time is counted above.
        self.assertEqual(report["categories"]["orchestration"]["seconds"], 2.0)
        self.assertEqual(report["excluded_seconds"]["background_wait"], 50.0)

    def test_inline_sidechain_is_a_subagent(self):
        t = Transcript()
        t.prompt(0)
        t.step(0, "c1", "Read", READ)
        for line in t.lines[1:]:
            line["isSidechain"] = True
        self.save(t)
        self.assertEqual(self.analyze()["agents"]["subagents"]["calls"], 1)

    def test_missing_tokens_are_na(self):
        t = Transcript()
        t.prompt(0)
        t.model(1, "m1", tool("c1", "Read", **READ), usage=None)
        t.result(2, "c1")
        self.save(t)
        report = self.analyze()
        self.assertIsNone(report["totals"]["tokens"])
        self.assertIsNone(report["categories"]["analysis"]["tokens_pct"])
        self.assertIn("n/a", render(report))
        self.assertTrue(any("n/a" in note for note in report["notes"]))

    def test_partly_missing_tokens_are_noted(self):
        t = Transcript()
        t.prompt(0)
        t.model(1, "m1", text(), usage=None)
        t.model(2, "m2", text())
        self.save(t)
        report = self.analyze()
        self.assertEqual(report["totals"]["tokens"], 60)
        self.assertTrue(any("1 of 2" in note for note in report["notes"]))

    def test_usage_counted_once_per_message_and_shared(self):
        t = Transcript()
        t.prompt(0)
        t.model(1, "m1", text())
        t.model(2, "m1", tool("c1", "Read", **READ))
        t.model(3, "m1", tool("c2", "Edit", **READ))
        self.save(t)
        report = self.analyze()
        self.assertEqual(report["totals"]["tokens"], 60)
        self.assertEqual(report["totals"]["tokens_detail"]["cache_read"], 1000)
        self.assertEqual(report["categories"]["analysis"]["tokens"], 30)
        self.assertEqual(report["categories"]["analysis"]["seconds"], 2.0)  # text leads to Read

    def test_forked_session_is_not_counted_twice(self):
        t = Transcript()
        t.prompt(0)
        t.step(0, "c1", "Read", READ)
        self.save(t, "s1")
        t.step(2, "c2", "Read", READ)
        self.save(t, "s2")
        report = self.analyze("s1", "s2")
        self.assertEqual((report["totals"]["calls"], report["totals"]["seconds"]), (2, 4.0))
        self.assertEqual(report["totals"]["tokens"], 120)

    def test_since(self):
        t = Transcript()
        t.prompt(0)
        t.step(0, "c1", "Read", READ)
        t.prompt(1000)
        t.step(1000, "c2", "Read", READ)
        self.save(t)
        report = self.analyze(since=START.timestamp() + 900)
        self.assertEqual(report["totals"]["calls"], 1)
        self.assertEqual(report["excluded_seconds"]["user_wait"], 100.0)

    def test_broken_lines_are_skipped(self):
        t = Transcript()
        t.prompt(0)
        t.step(0, "c1", "Read", READ)
        self.save(t)
        with (self.project / "s1.jsonl").open("a", encoding="utf-8") as file:
            file.write('{"type":"user", broken\n[1]\n{"type":"assistant"}\n\n')
            file.write('{"type":"user","timestamp":5,"message":{"content":7}}\n')
        report = self.analyze()
        self.assertEqual(report["totals"]["calls"], 1)
        self.assertTrue(any("1 unreadable" in note for note in report["notes"]))

    def test_empty_session(self):
        self.save(Transcript())
        report = self.analyze()
        self.assertEqual(report["totals"]["calls"], 0)
        self.assertIn("no activity", render(report))

    def test_hints(self):
        t = Transcript()
        t.prompt(0)
        for index in range(20):
            t.step(index * 2, f"r{index}", "Read", READ)
        for index in range(3):
            t.step(40 + index * 4, f"e{index}", "Edit", READ)
            # `pytest | tail` exits 0, so the failure is visible only in the output.
            output = "1 failed, 3 passed" + "x" * 20_000
            t.step(42 + index * 4, f"t{index}", "Bash", {"command": "pytest | tail"}, text=output)
        self.save(t)
        hints = {hint["id"] for hint in self.analyze()["hints"]}
        self.assertEqual(
            hints, {"analysis_not_delegated", "analysis_streak", "fix_loop", "heavy_test_output"}
        )

    def test_no_content_in_output(self):
        t = Transcript()
        t.prompt(0)
        secret = {"command": "SECRET=1 ./SECRET --token SECRET", "file_path": "/work/app/SECRET"}
        t.step(0, "c1", "Bash", secret, text="SECRET")
        t.step(2, "c2", "Edit", secret)
        t.model(5, "m", text())
        self.save(t)
        report = self.analyze()
        self.assertNotIn("SECRET", json.dumps(report) + render(report))
        schema = claude_code.describe_schema([self.project / "s1.jsonl"])
        self.assertNotIn("SECRET", json.dumps(schema))


class PercentagesTest(unittest.TestCase):
    def test_always_add_up(self):
        for values in ([1, 1, 1], [0, 0, 7], [1, 2, 3, 4, 5, 6, 7], [0.1, 1e9, 3]):
            with self.subTest(values=values):
                self.assertAlmostEqual(sum(_percentages(values)), 100.0)
        self.assertEqual(_percentages([0, 0]), [0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
