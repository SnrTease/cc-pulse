import unittest

from helpers import TempDirTest

from cc_pulse import shell
from cc_pulse.rules import ConfigError, load_rules
from cc_pulse.sources.claude_code import call_from_input

COMMANDS = {
    "analysis": [
        "git status", "git -C sub log --oneline | head -5", "git diff HEAD~1", "git show abc",
        "rg 'docker compose up' src", "cd app && ls -la",
        "Get-Content a.txt | Select-Object -First 3",
        "cat Dockerfile", "git tag --list", "git tag", "sed -n 1,20p a.py",
        "grep -r pytest . 2>/dev/null",
    ],
    "new_code": ["cat > a.py <<'EOF'\npytest\nEOF", "echo hi > a.txt", "ls | tee out.txt"],
    "refactor_fix": ["sed -i s/a/b/ x.py", "echo x >> notes.md", "git revert abc"],
    "testing": [
        "pytest -q", "python -m unittest discover", "python3.12 -m pytest", "npx jest --ci",
        "vitest run", "dotnet test", "cargo test", "go test ./...", "ruff check .", "eslint src",
        "tsc --noEmit", "npm test", "npm run lint", "cd x && FOO=1 uv run pytest | tail -5",
        "bash -c 'cd a && pytest'", "docker compose exec app pytest", "./gradlew test",
        r"C:\venv\Scripts\python.exe -m pytest", "timeout 60 pytest", "make test",
        "python tests/test_app.py", "node --test", '"$VENV/python" -m unittest discover',
        "'/opt/my tools/python3.12' -m pytest", "python -W error -m pytest",
        r'& "C:\Program Files\Py\python.exe" -W error -m pytest',
        'for m in a b; do ( "$VENV/python" -m unittest $m ) & done; wait',
    ],
    "prod": [
        "docker compose up -d", "kubectl get pods", "terraform apply", "alembic upgrade head",
        "python manage.py migrate", "git tag v1.0", "git push origin --tags", "gh run list",
        "gh release create v1", "npm run deploy", "./scripts/deploy.sh", "ssh host uptime",
        "npm test && npm publish", "npx prisma migrate deploy", "helm upgrade x",
    ],
    "other": [
        "python script.py", "mkdir x", "npm install", "git commit -m 'fix pytest; docker'",
        "echo 'a -> b'", "echo done > /dev/null", "git push", "", "sleep 5",
    ],
}


class ClassificationTest(TempDirTest):
    def classify(self, name, _rules=None, **tool_input):
        call = call_from_input("id", name, tool_input, "/work/app", "fix/bug")
        call.write_kind = tool_input.get("write_kind", "")
        return (_rules or load_rules()).classify(call)

    def test_commands(self):
        rules = load_rules()
        for category, commands in COMMANDS.items():
            for command in commands:
                with self.subTest(command=command):
                    self.assertEqual(self.classify("Bash", rules, command=command)[0], category)

    def test_tools(self):
        expected = {
            "Read": "analysis", "Grep": "analysis", "Glob": "analysis", "WebFetch": "analysis",
            "Edit": "refactor_fix", "NotebookEdit": "refactor_fix", "Write": "new_code",
            "Agent": "orchestration", "Task": "orchestration", "SendMessage": "orchestration",
            "TodoWrite": "other", "mcp__x__y": "other",
        }
        for name, category in expected.items():
            with self.subTest(name=name):
                self.assertEqual(self.classify(name)[0], category)

    def test_write_to_existing_file_is_refactor(self):
        category, _ = self.classify("Write", file_path="/work/app/a.py", write_kind="update")
        self.assertEqual(category, "refactor_fix")

    def test_prod_files(self):
        for path in ("/work/app/Dockerfile", "/work/app/.github/workflows/ci.yml", "/x/main.tf"):
            with self.subTest(path=path):
                self.assertEqual(self.classify("Edit", file_path=path)[0], "prod")
                self.assertEqual(self.classify("Read", file_path=path)[0], "analysis")

    def test_project_directory_name_is_ignored(self):
        call = call_from_input("i", "Edit", {"file_path": r"C:\k8s\app\a.py"}, r"c:\k8s\app")
        self.assertEqual(load_rules().classify(call)[0], "refactor_fix")

    def test_kind_never_exposes_unknown_words(self):
        for command in ("hunter2-secret --x", "API_KEY=abc ./my-tool", "git s3cr3t"):
            with self.subTest(command=command):
                self.assertIn(self.classify("Bash", command=command)[1], ("shell", "git"))
        self.assertEqual(self.classify("Bash", command="cd a && git diff x")[1], "git diff")


class ConfigTest(TempDirTest):
    def write(self, text):
        path = self.root / "pulse" / "config.toml"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, "utf-8")

    def test_user_rules_come_first(self):
        self.write(
            "[settings]\nidle_cap = 60\nbranch_hints = true\n"
            "[[command_rules]]\ncategory = 'testing'\npattern = 'python smoke'\n"
        )
        rules = load_rules()
        self.assertEqual(rules.settings["idle_cap"], 60)
        self.assertEqual(rules.settings["tool_cap"], 1800)
        smoke = call_from_input("i", "Bash", {"command": "python smoke.py"})
        self.assertEqual(rules.classify(smoke)[0], "testing")
        new_file = call_from_input("i", "Write", {"file_path": "a.py"}, "", "fix/bug")
        self.assertEqual(rules.classify(new_file)[0], "refactor_fix")

    def test_bad_config_is_reported(self):
        for text in (
            "not toml", "[nope]\na = 1", "[settings]\nidle_cap = 'x'", "[settings]\ntypo = 1",
            "[[command_rules]]\ncategory = 'testing'\npattern = '('",
            "[[command_rules]]\ncategory = 'nope'\npattern = 'x'",
        ):
            with self.subTest(text=text):
                self.write(text)
                self.assertRaises(ConfigError, load_rules)


class ShellTest(unittest.TestCase):
    def test_segments(self):
        self.assertEqual(
            shell.segments("cd x && FOO=1 npx jest | tail; (make a)"),
            ["cd x", "jest", "tail", "make a)"],
        )
        self.assertEqual(shell.segments("pytest 2>&1 &> log"), ["pytest 2>&1 &> log"])
        self.assertEqual(shell.segments("a 'x; y' \"p && q\""), ["a 'x; y' \"p && q\""])

    def test_odd_input_does_not_raise(self):
        odd = ("'", '"', "\\", "<<EOF", "&&", "$(", "@'\n", "((((", "bash -c", "a" * 50_000)
        for command in odd:
            with self.subTest(command=command[:10]):
                shell.segments(command)


if __name__ == "__main__":
    unittest.main()
