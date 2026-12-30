"""Optional hook: one short context line when a session looks stuck.

Runs on PostToolUse and PostToolUseFailure. It must never disturb a session, so
``run`` swallows every error and always returns 0. The state holds categories and
counters only: no commands, paths or output.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

EVENTS = ("PostToolUse", "PostToolUseFailure")
_STATE_TTL = 7 * 24 * 3600
_LOCK_WAIT = 0.5
_LOCK_STALE = 5.0


def run(argv: list[str]) -> int:
    """Entry point for ``cc-pulse guard`` and ``cc-pulse hook-log``. Always returns 0."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return 0
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
        line = process(payload)
        if line and argv[:1] == ["guard"]:
            output = {
                "hookSpecificOutput": {
                    "hookEventName": payload["hook_event_name"],
                    "additionalContext": line,
                }
            }
            sys.stdout.write(json.dumps(output) + "\n")
            sys.stdout.flush()
    except BaseException:  # noqa: BLE001 - fail open, whatever happened
        pass
    return 0


def state_dir() -> Path:
    from .rules import home_dir

    return home_dir() / "state"


def process(payload: dict, directory: Path | None = None) -> str:
    """Record one hook event and return the hint to show, or an empty string."""
    from .rules import load_rules
    from .sources.claude_code import call_from_input, write_kind

    event = payload["hook_event_name"]
    if event not in EVENTS or payload.get("is_interrupt"):
        return ""
    rules = load_rules()
    response = payload.get("tool_response")
    call = call_from_input(
        str(payload.get("tool_use_id", "")), payload["tool_name"], payload.get("tool_input"),
        payload.get("cwd"),
    )
    call.write_kind = write_kind(response)
    category = rules.classify(call)[0]
    failed = event == "PostToolUseFailure" or (
        category == "testing" and rules.looks_failed(_output_text(response))
    )

    directory = directory or state_dir()
    agent = str(payload.get("agent_id") or "")
    path = directory / f"{_key(payload['session_id'], agent)}.json"
    with _locked(path):
        state = _load(path)
        state["step"] += 1
        state["window"].append([category, failed])
        state["window"] = state["window"][-int(rules.guard["window"]) :]
        name, line = _evaluate(state, rules.guard, is_subagent=bool(agent))
        if name:
            state["last"][name] = state["step"]
            state["fired"] += 1
        _save(path, state)
    return line


def summary(directory: Path | None = None) -> dict:
    """Totals over the stored states, for ``cc-pulse inspect``."""
    states = [_load(path) for path in (directory or state_dir()).glob("*.json")]
    return {
        "agents": len(states),
        "tool_calls": sum(s["step"] for s in states),
        "hints": sum(s["fired"] for s in states),
    }


def _evaluate(state: dict, limits: dict, is_subagent: bool) -> tuple[str, str]:
    from .patterns import analysis_streaks, fix_loops

    steps = [(category, failed) for category, failed in state["window"]]

    def ready(name: str) -> bool:
        last = state["last"].get(name)
        return last is None or state["step"] - last >= limits["cooldown"]

    loops = fix_loops(steps)[1]
    just_failed = steps[-1] == ("testing", True)
    if just_failed and loops >= limits["fix_loops"] and ready("fix_loop"):
        return "fix_loop", (
            f"cc-pulse: {loops} edit -> failed check cycles in a row. Re-reading the relevant "
            "design, or a subagent with fresh context, may help more than another quick fix."
        )
    streak = analysis_streaks(steps)[1]
    # Exploring is the whole point of many subagents, so only the main agent gets this one.
    if not is_subagent and streak >= limits["analysis_streak"] and ready("analysis_streak"):
        return "analysis_streak", (
            f"cc-pulse: {streak} analysis steps without an edit or a check. If more exploration "
            "is needed, a subagent can do it and return a summary, keeping this context small."
        )
    return "", ""


def _output_text(response: object) -> str:
    if isinstance(response, dict):
        return "\n".join(v for v in (response.get("stdout"), response.get("stderr")) if
                         isinstance(v, str))
    return response if isinstance(response, str) else ""


def _key(session_id: str, agent_id: str) -> str:
    return hashlib.sha256(f"{session_id}\0{agent_id}".encode()).hexdigest()[:24]


def _load(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {
            "step": int(raw["step"]),
            "fired": int(raw["fired"]),
            "last": {str(k): int(v) for k, v in raw["last"].items()},
            "window": [[str(c), bool(f)] for c, f in raw["window"]],
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"step": 0, "fired": 0, "last": {}, "window": []}


def _save(path: Path, state: dict) -> None:
    if not path.exists():
        _prune(path.parent)
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(temp, path)


def _prune(directory: Path) -> None:
    limit = time.time() - _STATE_TTL
    for path in directory.iterdir():
        if path.suffix in (".json", ".tmp", ".lock") and path.stat().st_mtime < limit:
            path.unlink(missing_ok=True)


@contextmanager
def _locked(path: Path):
    """Serialize hooks of parallel tool calls. Raises TimeoutError if it takes too long."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_suffix(".lock")
    deadline = time.monotonic() + _LOCK_WAIT
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):  # Windows reports either one
            if time.monotonic() > deadline:
                _remove_stale(lock)
                raise TimeoutError(lock) from None
            time.sleep(0.01)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _remove_stale(lock: Path) -> None:
    """Drop a lock left by a killed process, so that the next call works again."""
    try:
        if time.time() - lock.stat().st_mtime > _LOCK_STALE:
            lock.unlink()
    except OSError:
        pass
