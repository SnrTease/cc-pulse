"""Category rules: loading the TOML config and classifying tool calls."""

from __future__ import annotations

import os
import re
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path

from . import shell
from .sources.base import ToolCall

CATEGORIES = (
    "analysis", "new_code", "refactor_fix", "testing", "prod", "orchestration", "other",
)
EDITS = ("new_code", "refactor_fix")
# When one command line does several things, the first match in this order wins.
_PRIORITY = ("prod", "testing", "refactor_fix", "new_code", "analysis", "other")
_SHELL_TOOLS = ("Bash", "PowerShell", "Monitor")
_RULE_TABLES = ("tool_rules", "path_rules", "command_rules")


class ConfigError(Exception):
    """The user config cannot be used; the message says why."""


def home_dir() -> Path:
    """Directory for the user config and guard state."""
    return Path(os.environ.get("CC_PULSE_HOME") or Path.home() / ".cc-pulse")


def config_path() -> Path:
    return home_dir() / "config.toml"


class Rules:
    def __init__(self, data: dict):
        self.settings: dict = data["settings"]
        self.hints: dict = data["hints"]
        self.guard: dict = data["guard"]
        try:
            self._tools = [(r["category"], tuple(r["tools"])) for r in data["tool_rules"]]
            self._paths = [
                (r["category"], tuple(g.lower() for g in r["globs"])) for r in data["path_rules"]
            ]
            self._commands = [
                (r["category"], re.compile(r["pattern"], re.I | re.S))
                for r in data["command_rules"]
            ]
            self._failure = re.compile("|".join(data["failure"]["patterns"]) or r"(?!)", re.M)
            self._branch = re.compile(self.settings["branch_pattern"], re.I)
        except (KeyError, TypeError, AttributeError, re.error) as exc:
            raise ConfigError(f"bad rule in config: {exc!r}") from exc
        for category, _ in (*self._tools, *self._paths, *self._commands):
            if category not in CATEGORIES:
                raise ConfigError(f"unknown category in config: {category!r}")
        for table in (self.settings, self.hints, self.guard):
            for key, value in table.items():
                if key not in ("branch_hints", "branch_pattern") and (
                    isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0
                ):
                    raise ConfigError(f"{key} must be a non-negative number")

    def looks_failed(self, output: str) -> bool:
        """Whether the output of a check reports failures despite exit code 0."""
        return bool(self._failure.search(output))

    def classify(self, call: ToolCall) -> tuple[str, str]:
        """Return ``(category, kind)``; ``kind`` is safe to show in reports."""
        if call.name in _SHELL_TOOLS and call.command:
            return self._classify_command(call.command)
        if call.name == "Write":
            category = self._written_file_category(call)
        else:
            category = next(
                (c for c, globs in self._tools if any(fnmatchcase(call.name, g) for g in globs)),
                "other",
            )
        if category in EDITS and call.path:
            path = "/" + call.path.lstrip("/").lower()
            category = next(
                (c for c, globs in self._paths if any(fnmatchcase(path, g) for g in globs)),
                category,
            )
        return category, call.name

    def _written_file_category(self, call: ToolCall) -> str:
        if call.write_kind == "update":
            return "refactor_fix"
        if self.settings["branch_hints"] and self._branch.match(call.branch or ""):
            return "refactor_fix"
        return "new_code"

    def _classify_command(self, command: str) -> tuple[str, str]:
        best, label = "other", "shell"
        for segment in shell.segments(command):
            category = next((c for c, p in self._commands if p.match(segment)), "other")
            stronger = _PRIORITY.index(category) < _PRIORITY.index(best)
            if stronger or (category == best and label in ("shell", "cd", "echo")):
                best, label = category, shell.kind(segment)
        return best, label


def load_rules(path: Path | None = None) -> Rules:
    """Load the defaults and merge the user config over them, if there is one."""
    default = Path(__file__).with_name("default_rules.toml")
    data = tomllib.loads(default.read_text(encoding="utf-8"))
    path = path or config_path()
    try:
        user = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return Rules(data)
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    for key, value in user.items():
        if key not in data:
            raise ConfigError(f"unknown table in config: {key!r}")
        if type(value) is not type(data[key]):
            raise ConfigError(f"wrong type for {key!r} in config")
        if key in _RULE_TABLES:
            data[key] = value + data[key]
        else:
            unknown = set(value) - set(data[key])
            if unknown:
                raise ConfigError(f"unknown keys in [{key}]: {', '.join(sorted(unknown))}")
            data[key].update(value)
    return Rules(data)
