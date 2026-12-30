"""Builds synthetic transcripts in the format described in sources/claude_code.py."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

START = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
USAGE = {
    "input_tokens": 10, "cache_creation_input_tokens": 20,
    "cache_read_input_tokens": 1000, "output_tokens": 30,
}


class Transcript:
    """Writes one agent's JSONL file. Times are seconds since START."""

    def __init__(self, agent_id: str = "", start: datetime = START):
        self.agent_id, self.start = agent_id, start
        self.lines: list[dict] = []

    def _add(self, kind: str, at: float, message: dict, **extra) -> None:
        line = {
            "type": kind,
            "uuid": f"{self.agent_id or 'main'}-{len(self.lines)}",
            "timestamp": (self.start + timedelta(seconds=at)).isoformat().replace("+00:00", "Z"),
            "isSidechain": bool(self.agent_id),
            "cwd": "/work/app", "gitBranch": "main", "version": "2.1.358",
            "message": message, **extra,
        }
        if self.agent_id:
            line["agentId"] = self.agent_id
        self.lines.append(line)

    def prompt(self, at: float, text: str = "SECRET-PROMPT", **extra) -> None:
        self._add("user", at, {"role": "user", "content": text}, **extra)

    def model(self, at: float, message_id: str, *blocks: dict, usage: dict | None = USAGE) -> None:
        message = {"id": message_id, "role": "assistant", "model": "m", "content": list(blocks)}
        if usage is not None:
            message["usage"] = usage
        self._add("assistant", at, message)

    def result(self, at: float, call_id: str, text: str = "ok", error=False, **extra) -> None:
        block = {
            "type": "tool_result", "tool_use_id": call_id, "content": text, "is_error": error,
        }
        self._add("user", at, {"role": "user", "content": [block]}, **extra)

    def step(self, at: float, call_id: str, name: str, tool_input: dict, **result) -> None:
        """One tool call: 1 s of model time, then 1 s of tool time."""
        self.model(at + 1, f"msg-{call_id}", tool(call_id, name, **tool_input))
        self.result(at + 2, call_id, **result)

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(line) + "\n" for line in self.lines), "utf-8")


def tool(call_id: str, name: str, **tool_input) -> dict:
    return {"type": "tool_use", "id": call_id, "name": name, "input": tool_input}


def text(value: str = "SECRET-REPLY") -> dict:
    return {"type": "text", "text": value}


class TempDirTest(unittest.TestCase):
    """Points every path the tool uses at a temporary directory."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "claude" / "projects" / "p"
        patch = mock.patch.dict(
            os.environ,
            {
                "CLAUDE_CONFIG_DIR": str(self.root / "claude"),
                "CC_PULSE_HOME": str(self.root / "pulse"),
            },
        )
        patch.start()
        self.addCleanup(patch.stop)
