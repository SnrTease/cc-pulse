"""Adapter for Claude Code JSONL transcripts.

Observed layout (Claude Code 2.1.280 - 2.1.358):

    <config>/projects/<project>/<session>.jsonl                       main agent
    <config>/projects/<project>/<session>/subagents/agent-<id>.jsonl  one per subagent
    <config>/projects/<project>/<session>/subagents/agent-<id>.meta.json

Each line is one JSON object. Only ``user`` and ``assistant`` lines matter here;
the other types (attachments, titles, request records, ...) are bookkeeping.

* ``assistant``: ``timestamp``, ``uuid``, ``message.id``, ``message.usage`` and
  ``message.content``. A model response is written as one line per content block.
  All of its lines share ``message.id`` and repeat the same ``usage``, so usage
  must be counted once per ``message.id``.
* ``user`` with a ``tool_result`` block: a finished tool call. ``is_error`` marks
  failures, ``permissionDecision.source`` says whether a person had to approve the
  call, ``toolUseResult.type`` is ``create``/``update`` for Write.
* any other ``user`` line: a prompt. ``origin.kind``/``turnOrigin`` tell human
  prompts from automatic ones; ``isMeta`` marks injected context.
* Resumed and forked sessions copy earlier lines, keeping ``uuid``, ``message.id``
  and tool-use ids. The analyzer uses these to avoid counting them twice.
* Lines may be slightly out of timestamp order.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .base import Event, Session, Stream, ToolCall, ToolResult, Usage

# Cheap filters: transcripts are mostly large bookkeeping lines, not worth parsing.
_WANTED = re.compile(rb'"type"\s*:\s*"(?:user|assistant)"')
_UNWANTED = re.compile(rb'\s*\{\s*"type"\s*:\s*"(?!(?:user|assistant)")')
_IDENTIFIER = re.compile(r"[A-Za-z_][\w-]{0,60}")


def config_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def transcripts_dir() -> Path:
    return config_dir() / "projects"


def settings_path() -> Path:
    return config_dir() / "settings.json"


def find_sessions(root: Path | None = None) -> list[Path]:
    """Main transcripts, most recently written first."""
    found = []
    for path in (root or transcripts_dir()).glob("*/*.jsonl"):
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:
            continue
    return [path for _, path in sorted(found, reverse=True)]


def subagent_files(session: Path) -> list[Path]:
    return sorted((session.with_suffix("") / "subagents").glob("**/agent-*.jsonl"))


def load_session(path: Path, looks_failed: Callable[[str], bool] = lambda _: False) -> Session:
    """Parse one session with its subagents. Unreadable lines are skipped and counted."""
    streams: dict[str, Stream] = {"": Stream()}
    versions: Counter[str] = Counter()
    skipped = _read(path, "", streams, versions, looks_failed)
    for file in subagent_files(path):
        agent_id = file.stem.removeprefix("agent-")
        streams.setdefault(agent_id, Stream(agent_id, _parent_call(file)))
        skipped += _read(file, agent_id, streams, versions, looks_failed)
    for stream in streams.values():
        stream.events.sort(key=lambda event: event.ts)
    return Session(path.stem, [s for s in streams.values() if s.events], sorted(versions), skipped)


def describe_schema(paths: list[Path]) -> dict:
    """Key names and value types only; values never leave this function."""
    groups: dict[str, dict[str, set[str]]] = {}
    types: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    versions: set[str] = set()

    def add(group: str, record: object) -> None:
        if isinstance(record, dict):
            for key, value in record.items():
                if _IDENTIFIER.fullmatch(key):
                    groups.setdefault(group, {}).setdefault(key, set()).add(type(value).__name__)

    for path in paths:
        for record in _records(path, wanted_only=False):
            if record is None:
                continue
            kind = str(record.get("type"))
            types[kind if _IDENTIFIER.fullmatch(kind) else "?"] += 1
            if kind not in ("user", "assistant"):
                continue
            add(kind, record)
            versions.add(_text(record.get("version")))
            message = _dict(record.get("message"))
            add(f"{kind}.message", message)
            add(f"{kind}.message.usage", message.get("usage"))
            for block in _blocks(message):
                add(f"content[{block.get('type')}]", block)
                if block.get("type") == "tool_use":
                    name = _text(block.get("name"))
                    tools["mcp__*" if name.startswith("mcp__") else name] += 1
    return {
        "versions": sorted(versions - {""}),
        "record_types": dict(types.most_common()),
        "tools": dict(tools.most_common()),
        "keys": {
            group: {key: "|".join(sorted(kinds)) for key, kinds in sorted(keys.items())}
            for group, keys in sorted(groups.items())
        },
    }


def call_from_input(
    call_id: str, name: str, tool_input: object, cwd: object = "", branch: object = ""
) -> ToolCall:
    """Build a ToolCall; transcripts and hook payloads share the same tool input."""
    data = _dict(tool_input)
    return ToolCall(
        id=call_id,
        name=name,
        command=_text(data.get("command")),
        path=_relative(
            _text(data.get("file_path") or data.get("notebook_path") or data.get("path")),
            _text(cwd),
        ),
        branch=_text(branch),
    )


def _relative(path: str, cwd: str) -> str:
    """Drop the project directory, so its own name cannot match a path rule."""
    path, cwd = path.replace("\\", "/"), cwd.replace("\\", "/").rstrip("/")
    inside = cwd and path.lower().startswith(cwd.lower() + "/")
    return path[len(cwd) + 1 :] if inside else path


def write_kind(tool_response: object) -> str:
    kind = _dict(tool_response).get("type")
    return kind if kind in ("create", "update") else ""


def _read(
    path: Path,
    agent_id: str,
    streams: dict[str, Stream],
    versions: Counter[str],
    looks_failed: Callable[[str], bool],
) -> int:
    calls: dict[str, ToolCall] = {}
    skipped = 0
    for number, record in enumerate(_records(path)):
        if record is None:
            skipped += 1
            continue
        kind = record.get("type")
        ts = _timestamp(record.get("timestamp"))
        message = _dict(record.get("message"))
        if kind not in ("user", "assistant") or ts is None or not message:
            continue
        if version := _text(record.get("version")):
            versions[version] += 1
        # Older versions wrote subagent lines into the main file.
        owner = agent_id
        if not owner and record.get("isSidechain") is True:
            owner = _text(record.get("agentId")) or "inline"
        stream = streams.setdefault(owner, Stream(owner))
        uid = _text(record.get("uuid")) or f"{path.stem}:{number}"
        if kind == "assistant":
            stream.events.append(_model_event(record, message, ts, uid, calls))
        else:
            stream.events.extend(
                _user_events(record, message, ts, uid, calls, bool(owner), looks_failed)
            )
    return skipped


def _model_event(
    record: dict, message: dict, ts: float, uid: str, calls: dict[str, ToolCall]
) -> Event:
    # "<synthetic>" messages are local error notices, not model output.
    synthetic = message.get("model") == "<synthetic>"
    event = Event(ts, "model", uid, "" if synthetic else _text(message.get("id")) or uid)
    for index, block in enumerate(_blocks(message)):
        if block.get("type") == "tool_use":
            call_id = _text(block.get("id")) or f"{uid}:{index}"
            call = call_from_input(
                call_id, _text(block.get("name")), block.get("input"),
                record.get("cwd"), record.get("gitBranch"),
            )
            calls[call_id] = call
            event.calls.append(call)
    if not synthetic:
        event.usage = _usage(message.get("usage"))
    return event


def _user_events(
    record: dict,
    message: dict,
    ts: float,
    uid: str,
    calls: dict[str, ToolCall],
    is_subagent: bool,
    looks_failed: Callable[[str], bool],
) -> list[Event]:
    results = [b for b in _blocks(message) if b.get("type") == "tool_result"]
    if results:
        events = []
        for index, block in enumerate(results):
            call_id = _text(block.get("tool_use_id"))
            text = _result_text(block.get("content"))
            if (call := calls.get(call_id)) and call.name == "Write":
                call.write_kind = write_kind(record.get("toolUseResult"))
            result = ToolResult(
                call_id, block.get("is_error") is True, looks_failed(text), len(text),
                _approval(record),
            )
            events.append(Event(ts, "result", f"{uid}:{index}", result=result))
        return events
    if record.get("isCompactSummary"):
        return [Event(ts, "model", uid)]  # the time went into compacting the context
    if record.get("isMeta") or record.get("interruptedByCancel"):
        return []
    origin = _dict(record.get("origin")).get("kind") or record.get("turnOrigin") or "human"
    return [Event(ts, "human" if origin == "human" and not is_subagent else "machine", uid)]


def _approval(record: dict) -> str:
    if record.get("toolDenialKind") == "user-rejected":
        return "rejected"
    source = _text(_dict(record.get("permissionDecision")).get("source"))
    if not source:
        return ""
    return "user" if source.startswith("user") else "auto"


def _usage(raw: object) -> Usage | None:
    if not isinstance(raw, dict):
        return None
    keys = (
        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens",
    )
    if not any(isinstance(raw.get(key), int) for key in keys):
        return None
    return Usage(*(raw[key] if isinstance(raw.get(key), int) else 0 for key in keys))


def _parent_call(file: Path) -> str:
    try:
        meta = json.loads(file.with_suffix(".meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return _text(_dict(meta).get("toolUseId"))


def _records(path: Path, wanted_only: bool = True):
    """Yield one dict per line, or None for a line that cannot be parsed."""
    try:
        with path.open("rb") as file:
            for line in file:
                if wanted_only and (_UNWANTED.match(line) or not _WANTED.search(line)):
                    continue
                if not line.strip():
                    continue
                try:
                    record = json.loads(line.decode("utf-8", "replace"))
                except (ValueError, RecursionError):
                    record = None
                yield record if isinstance(record, dict) else None
    except OSError:
        yield None


def _blocks(message: dict) -> list[dict]:
    content = message.get("content")
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_text(b.get("text")) for b in content if isinstance(b, dict))
    return ""


def _timestamp(value: object) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp() if isinstance(value, str) else None
    except (ValueError, OverflowError, OSError):
        return None


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""
