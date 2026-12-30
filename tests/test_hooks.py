import contextlib
import io
import json
import unittest

from helpers import TempDirTest

from cc_pulse import cli, hooks

FOREIGN = {
    "model": "opus",
    "env": {"TOKEN": "SECRET"},
    "hooks": {
        "PostToolUse": [
            {"matcher": "Edit", "hooks": [{"type": "command", "command": "prettier guard"}]}
        ],
        "Stop": [{"hooks": [{"type": "command", "command": "echo \u00fc"}]}],
    },
}


class HooksTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.path = self.root / "claude" / "settings.json"

    def write(self, settings):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(settings, ensure_ascii=False), "utf-8")

    def read(self):
        return json.loads(self.path.read_text("utf-8"))

    def backups(self):
        return list(self.path.parent.glob("*.bak"))

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_dry_run_changes_nothing(self):
        self.write(FOREIGN)
        before = self.path.read_bytes()
        for command in ("install-hooks", "remove-hooks"):
            code, out = self.run_cli(command)
            self.assertEqual(code, 0)
            self.assertNotIn("SECRET", out)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.backups(), [])
        self.path.unlink()
        self.assertIn("Dry run", self.run_cli("install-hooks")[1])
        self.assertFalse(self.path.exists())

    def test_install_then_remove_restores_settings(self):
        self.write(FOREIGN)
        original = self.path.read_bytes()
        self.run_cli("install-hooks", "--apply")
        installed = self.read()
        self.assertEqual(set(hooks.installed(installed)), {"PostToolUse", "PostToolUseFailure"})
        self.assertEqual(installed["hooks"]["Stop"], FOREIGN["hooks"]["Stop"])
        self.assertIn(FOREIGN["hooks"]["PostToolUse"][0], installed["hooks"]["PostToolUse"])
        self.assertEqual([b.read_bytes() for b in self.backups()], [original])
        self.run_cli("remove-hooks", "--apply")
        self.assertEqual(self.read(), FOREIGN)
        self.assertEqual(len(self.backups()), 2)

    def test_install_is_idempotent_and_switches_mode(self):
        self.run_cli("install-hooks", "--apply")
        first = self.read()
        self.assertIn("Nothing to do", self.run_cli("install-hooks", "--apply")[1])
        self.run_cli("install-hooks", "--log-only", "--apply")
        entries = hooks.installed(self.read())["PostToolUse"]
        self.assertEqual([entry["args"][-1] for entry in entries], ["hook-log"])
        self.run_cli("install-hooks", "--apply")
        self.assertEqual(self.read(), first)

    def test_remove_from_shared_group(self):
        other = {"type": "command", "command": "other"}
        own = {"type": "command", "command": '"C:\\my tools\\cc-pulse.exe" guard'}
        settings = {"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [other, own]}]}}
        self.assertEqual(
            hooks.without_hooks(settings),
            {"hooks": {"PostToolUse": [{"matcher": "*", "hooks": [other]}]}},
        )

    def test_recognizes_only_own_entries(self):
        own = [
            {"command": "cc-pulse guard"}, {"command": "/opt/bin/cc-pulse hook-log"},
            {"command": "python -m cc_pulse guard"}, hooks.handler(), hooks.handler(True),
        ]
        foreign = [
            {"command": "guard"}, {"command": "echo cc-pulse"}, {"command": ""}, {}, None, "x",
            {"command": "node", "args": ["guard"]}, {"command": "cc-pulse report"},
            {"command": "not-cc-pulse guard"},
        ]
        for entry in own:
            self.assertTrue(hooks.is_own(entry), entry)
        for entry in foreign:
            self.assertFalse(hooks.is_own(entry), entry)

    def test_refuses_unusable_settings(self):
        for text in ("{ // comment\n}", "[]", '{"hooks": []}', '{"hooks": {"Stop": {}}}'):
            with self.subTest(text=text):
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(text, "utf-8")
                self.assertEqual(self.run_cli("install-hooks", "--apply")[0], 2)
                self.assertEqual(self.path.read_text("utf-8"), text)


if __name__ == "__main__":
    unittest.main()
