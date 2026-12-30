import json
import os
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from helpers import TempDirTest

from cc_pulse import guard


def payload(name="Read", failed=False, session="s", agent="", response=None, **tool_input):
    event = {
        "hook_event_name": "PostToolUseFailure" if failed else "PostToolUse",
        "session_id": session, "tool_name": name, "tool_input": tool_input, "tool_use_id": "t",
        "cwd": "/work/app",
    }
    event |= {"error": "Exit code 1"} if failed else {"tool_response": response or {}}
    return event | ({"agent_id": agent, "agent_type": "Explore"} if agent else {})


class GuardTest(TempDirTest):
    def feed(self, *payloads):
        return [guard.process(p) for p in payloads]

    def test_analysis_streak_and_cooldown(self):
        lines = self.feed(*[payload()] * 40)
        fired = [index for index, line in enumerate(lines, 1) if line]
        self.assertEqual(fired, [12, 32])  # threshold 12, cooldown 20
        self.assertNotIn("\n", lines[11])

    def test_edit_resets_streak(self):
        lines = self.feed(*[payload()] * 11, payload("Edit"), *[payload()] * 11)
        self.assertFalse(any(lines))

    def test_window_slides(self):
        # Unclassified calls do not break a streak but push old steps out of the window.
        lines = self.feed(*[payload()] * 11, *[payload("TodoWrite")] * 10, payload())
        self.assertFalse(any(lines))

    def test_fix_loop(self):
        cycle = [payload("Edit"), payload("Bash", failed=True, command="pytest")]
        lines = self.feed(*cycle * 3)
        self.assertEqual([bool(line) for line in lines], [False] * 5 + [True])
        self.assertIn("3 edit", lines[-1])

    def test_fix_loop_seen_in_output(self):
        response = {"stdout": "== 2 failed ==", "stderr": ""}
        cycle = [payload("Edit"), payload("Bash", response=response, command="pytest | tail")]
        self.assertTrue(self.feed(*cycle * 3)[-1])

    def test_passing_check_ends_loop(self):
        cycle = [payload("Edit"), payload("Bash", failed=True, command="pytest")]
        passed = [payload("Edit"), payload("Bash", command="pytest")]
        self.assertFalse(any(self.feed(*cycle * 2, *passed, *cycle)))

    def test_agents_and_sessions_are_separate(self):
        mixed = [payload(), payload(session="other"), payload(agent="a1")] * 11
        self.assertFalse(any(self.feed(*mixed)))
        # An exploring subagent is expected to read a lot.
        self.assertFalse(any(self.feed(*[payload(agent="a1")] * 20)))

    def test_parallel_hooks_do_not_lose_steps(self):
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(guard.process, [payload()] * 12))
        self.assertEqual(guard.summary()["tool_calls"], 12)

    def test_state_has_no_content(self):
        self.feed(payload("Bash", command="cat SECRET"), payload("Edit", file_path="/SECRET"))
        files = list(guard.state_dir().iterdir())
        self.assertEqual(len(files), 1)
        self.assertNotIn("SECRET", files[0].read_text("utf-8"))

    def test_corrupt_state_is_replaced(self):
        self.feed(payload())
        path = next(guard.state_dir().glob("*.json"))
        for text in ("{", "[]", '{"step": 1}'):
            path.write_text(text, "utf-8")
            self.feed(payload())
            self.assertEqual(guard.summary()["tool_calls"], 1)

    def test_stale_lock_and_old_state_are_removed(self):
        self.feed(payload())
        path = next(guard.state_dir().glob("*.json"))
        lock = path.with_suffix(".lock")
        lock.touch()
        old = time.time() - 60
        os.utime(lock, (old, old))
        self.assertRaises(TimeoutError, guard.process, payload())
        self.feed(payload())
        os.utime(path, (1, 1))
        self.feed(payload(session="new"))
        self.assertFalse(path.exists())


class HookProcessTest(TempDirTest):
    """Runs the real entry point the way Claude Code does."""

    def hook(self, data, *args):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        return subprocess.run(
            [sys.executable, "-P", "-m", "cc_pulse", *(args or ("guard",))],
            input=data, capture_output=True, cwd=self.root, timeout=30,
        )

    def test_output_contract(self):
        for _ in range(11):
            guard.process(payload())
        done = self.hook(payload())
        output = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        self.assertIn("12 analysis steps", output["additionalContext"])

    def test_hook_log_is_silent(self):
        for _ in range(11):
            guard.process(payload())
        done = self.hook(payload(), "hook-log")
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))
        self.assertEqual(guard.summary(), {"agents": 1, "tool_calls": 12, "hints": 1})

    def test_fails_open(self):
        (self.root / "json.py").write_text("raise SystemExit(3)")  # must not shadow the stdlib
        cases = [b"", b"{", b"[]", b"null", b"\xff\xfe", {"hook_event_name": "PostToolUse"}]
        cases.append(payload() | {"tool_name": 5, "tool_input": "x"})
        for data in cases:
            with self.subTest(data=data):
                done = self.hook(data)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))
        self.assertEqual(self.hook(payload(), "guard", "--unknown").returncode, 0)

    def test_fails_open_without_usable_config_or_state(self):
        home = self.root / "pulse"
        home.write_text("a file, not a directory")
        self.assertEqual(self.hook(payload()).returncode, 0)
        home.unlink()
        home.mkdir()
        (home / "config.toml").write_text("broken")
        done = self.hook(payload())
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))


if __name__ == "__main__":
    unittest.main()
