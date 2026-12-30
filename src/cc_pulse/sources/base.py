"""Format-independent records produced by adapters and used by the analyzer."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class ToolCall:
    """One tool call. Raw values are for in-memory classification only."""

    id: str
    name: str
    command: str = field(default="", repr=False)
    path: str = field(default="", repr=False)
    branch: str = field(default="", repr=False)
    write_kind: str = ""  # "create", "update" or "" if the log does not say


@dataclass(slots=True)
class ToolResult:
    call_id: str
    failed: bool = False
    output_failed: bool = False  # the text reports failures, whatever the exit code
    output_chars: int = 0
    approval: str = ""  # "auto", "user", "rejected" or "" if the log does not say


@dataclass(slots=True)
class Usage:
    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0


@dataclass(slots=True)
class Event:
    """A timestamped step of one agent.

    kind: ``model`` (generated output), ``result`` (a tool finished),
    ``human`` (the user sent a prompt) or ``machine`` (an automatic prompt,
    such as a background task notification).
    """

    ts: float
    kind: str
    uid: str
    message_id: str = ""  # empty if the event is not a model response
    calls: list[ToolCall] = field(default_factory=list)
    usage: Usage | None = None
    result: ToolResult | None = None


@dataclass(slots=True)
class Stream:
    """All events of one agent: the main agent or a single subagent."""

    agent_id: str = ""  # empty for the main agent
    parent_call_id: str = ""  # the call that started this subagent, if known
    events: list[Event] = field(default_factory=list)


@dataclass(slots=True)
class Session:
    id: str
    streams: list[Stream]
    versions: list[str] = field(default_factory=list)
    skipped_lines: int = 0
