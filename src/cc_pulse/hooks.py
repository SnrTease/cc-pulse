"""Add and remove the cc-pulse entries in a Claude Code settings.json.

Entry format (Claude Code hooks, exec form without a shell):

    {"hooks": {"PostToolUse": [{"hooks": [
        {"type": "command", "command": "<python>",
         "args": ["-P", "-m", "cc_pulse", "guard"], "timeout": 5}]}]}}
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from .guard import EVENTS

_COMMANDS = ("guard", "hook-log")


class SettingsError(Exception):
    """settings.json cannot be edited safely; the message says why."""


def handler(log_only: bool = False) -> dict:
    return {
        "type": "command",
        "command": sys.executable,
        # -P keeps the hook's working directory (the user's project) off sys.path.
        "args": ["-P", "-m", "cc_pulse", "hook-log" if log_only else "guard"],
        "timeout": 5,
    }


def load(path: Path) -> dict:
    try:
        settings = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SettingsError(f"cannot read {path}: {exc}") from exc
    if not isinstance(settings, dict):
        raise SettingsError(f"{path} does not contain a JSON object")
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict) or not all(isinstance(v, list) for v in hooks.values()):
        raise SettingsError(f"unexpected 'hooks' structure in {path}")
    return settings


def with_hooks(settings: dict, log_only: bool = False) -> dict:
    """Copy of the settings with exactly one up-to-date cc-pulse entry per event."""
    if all(_own_handlers(settings, event) == [handler(log_only)] for event in EVENTS):
        return settings
    result = without_hooks(settings)
    hooks = result.setdefault("hooks", {})
    for event in EVENTS:
        hooks.setdefault(event, []).append({"hooks": [handler(log_only)]})
    return result


def without_hooks(settings: dict) -> dict:
    """Copy of the settings without cc-pulse entries; everything else is kept as is."""
    result = copy.deepcopy(settings)
    hooks = result.get("hooks", {})
    removed = False
    for event in list(hooks):
        groups = []
        for group in hooks[event]:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if isinstance(handlers, list) and any(map(is_own, handlers)):
                removed = True
                group["hooks"] = [h for h in handlers if not is_own(h)]
                if not group["hooks"]:
                    continue
            groups.append(group)
        if groups or not hooks[event]:
            hooks[event] = groups
        else:
            del hooks[event]
    if removed and not hooks:
        del result["hooks"]
    return result


def is_own(entry: object) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("command"), str):
        return False
    args = entry.get("args")
    if isinstance(args, list):
        words = [entry["command"], *map(str, args)]
    else:
        words = [word.strip("\"'") for word in entry["command"].split()]
    if words[-1:] and words[-1] not in _COMMANDS:
        return False
    if words[-3:-1] == ["-m", "cc_pulse"]:
        return True
    program = words[-2].replace("\\", "/").rsplit("/", 1)[-1] if len(words) > 1 else ""
    return program.lower().removesuffix(".exe") == "cc-pulse"


def installed(settings: dict) -> dict[str, list[dict]]:
    """cc-pulse handlers per event."""
    found = {event: _own_handlers(settings, event) for event in settings.get("hooks", {})}
    return {event: handlers for event, handlers in found.items() if handlers}


def diff(before: dict, after: dict, path: Path) -> str:
    """Unified diff of the hooks section only, so other settings are never printed."""
    old, new = (
        json.dumps({"hooks": s.get("hooks", {})}, indent=2, ensure_ascii=False).splitlines()
        for s in (before, after)
    )
    return "\n".join(difflib.unified_diff(old, new, f"{path} (hooks)", "after", lineterm=""))


def save(path: Path, settings: dict) -> Path | None:
    """Back up and atomically replace the file. Returns the backup path, if any."""
    path = path.resolve()  # keep a symlinked settings.json a symlink
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = path.with_name(f"{path.name}.cc-pulse-{stamp}.bak")
        shutil.copy2(path, backup)
    temp = path.with_name(f"{path.name}.cc-pulse.tmp")
    temp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if backup:
        shutil.copymode(path, temp)
    os.replace(temp, path)
    return backup


def _own_handlers(settings: dict, event: str) -> list[dict]:
    return [
        entry
        for group in settings.get("hooks", {}).get(event, [])
        if isinstance(group, dict) and isinstance(group.get("hooks"), list)
        for entry in group["hooks"]
        if is_own(entry)
    ]
