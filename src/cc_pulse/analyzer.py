"""Turn parsed sessions into an aggregated report without any session content.

How time is counted: the events of each agent are put in order, and the gap
before an event goes to whatever that event finished. A gap that ends in a tool
result belongs to that tool; a gap that ends in model output belongs to the tool
call the model was preparing, or to ``other`` for plain replies. Every gap has one
owner, so parallel tool calls are not counted twice within one agent.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field

from .patterns import analysis_streaks, fix_loops
from .rules import CATEGORIES, EDITS, Rules
from .sources.base import Session, Stream, ToolCall, Usage

SCHEMA_VERSION = 1
_ASKS_USER = ("AskUserQuestion", "ExitPlanMode")
_EXCLUDED = ("user_wait", "background_wait", "over_idle_cap")


@dataclass
class _Bucket:
    seconds: float = 0.0
    calls: int = 0
    tokens: Usage = field(default_factory=Usage)


@dataclass
class _Totals:
    buckets: dict[str, dict[str, _Bucket]] = field(
        default_factory=lambda: {
            agent: {category: _Bucket() for category in CATEGORIES}
            for agent in ("main", "subagents")
        }
    )
    kinds: dict[str, Counter] = field(default_factory=lambda: {c: Counter() for c in CATEGORIES})
    excluded: Counter = field(default_factory=Counter)
    messages: int = 0
    messages_with_usage: int = 0
    subagents: set[str] = field(default_factory=set)
    first: float | None = None
    last: float | None = None
    longest_analysis: int = 0
    longest_fix_loop: int = 0
    test_runs: int = 0
    test_output_chars: int = 0
    delegations: int = 0


def analyze(
    sessions: Iterable[Session], rules: Rules, idle_cap: float, since: float | None = None
) -> dict:
    """Aggregate sessions into a JSON-ready report.

    ``since`` drops everything before that timestamp. Sessions are consumed one at
    a time, so a generator keeps memory use low.
    """
    totals = _Totals()
    seen: set[str] = set()
    ids, versions, skipped = [], set(), 0
    for session in sessions:
        before = len(seen)
        parents = {s.parent_call_id for s in session.streams if s.parent_call_id}
        for stream in session.streams:
            _add_stream(totals, stream, parents, rules, idle_cap, since, seen)
        skipped += session.skipped_lines
        if len(seen) > before:
            ids.append(session.id)
            versions.update(session.versions)
    return _build(totals, rules, idle_cap, ids, sorted(versions), skipped)


def _add_stream(
    totals: _Totals,
    stream: Stream,
    parents: set[str],
    rules: Rules,
    idle_cap: float,
    since: float | None,
    seen: set[str],
) -> None:
    agent = "subagents" if stream.agent_id else "main"
    buckets = totals.buckets[agent]
    calls, categories, message_calls = _index_calls(stream, rules)
    counted_messages: set[str] = set()
    steps = []
    previous = None
    for event in stream.events:
        gap = event.ts - max(previous, since or 0.0) if previous is not None else 0.0
        previous = event.ts
        # Forked and resumed sessions repeat earlier events under the same ids.
        if event.uid in seen or (since is not None and event.ts < since):
            continue
        seen.add(event.uid)
        totals.first = event.ts if totals.first is None else min(totals.first, event.ts)
        totals.last = event.ts if totals.last is None else max(totals.last, event.ts)
        if stream.agent_id:
            totals.subagents.add(stream.agent_id)

        if event.kind == "human":
            totals.excluded["user_wait"] += gap
        elif event.kind == "machine":
            totals.excluded["background_wait"] += gap
        elif event.kind == "model":
            owners = event.calls or message_calls.get(event.message_id, [])
            category = categories[owners[0].id][0] if owners else "other"
            _add_time(totals, buckets[category], gap, idle_cap)
            for call in event.calls:
                if f"call:{call.id}" in seen:
                    continue
                seen.add(f"call:{call.id}")
                category, kind = categories[call.id]
                buckets[category].calls += 1
                totals.kinds[category][kind] += 1
                totals.delegations += call.name in ("Agent", "Task")
            if event.message_id and f"msg:{event.message_id}" not in seen:
                counted_messages.add(event.message_id)
        elif event.result:
            result = event.result
            call = calls.get(result.call_id)
            category = categories[call.id][0] if call else "other"
            if (call and call.name in _ASKS_USER) or result.approval == "rejected":
                totals.excluded["user_wait"] += gap
            elif call and call.id in parents:
                # The subagent's own transcript already accounts for this time.
                totals.excluded["background_wait"] += gap
            else:
                auto = result.approval == "auto"
                cap = max(idle_cap, rules.settings["tool_cap"]) if auto else idle_cap
                _add_time(totals, buckets[category], gap, cap)
            failed = result.failed or (category == "testing" and result.output_failed)
            steps.append((category, failed))
            if category == "testing":
                totals.test_runs += 1
                totals.test_output_chars += result.output_chars

    _add_tokens(totals, stream, buckets, categories, message_calls, counted_messages)
    seen.update(f"msg:{message_id}" for message_id in counted_messages)
    if not stream.agent_id:  # reading a lot is what an exploring subagent is for
        totals.longest_analysis = max(totals.longest_analysis, analysis_streaks(steps)[0])
    totals.longest_fix_loop = max(totals.longest_fix_loop, fix_loops(steps)[0])


def _index_calls(
    stream: Stream, rules: Rules
) -> tuple[dict[str, ToolCall], dict[str, tuple[str, str]], dict[str, list[ToolCall]]]:
    calls: dict[str, ToolCall] = {}
    categories: dict[str, tuple[str, str]] = {}
    by_message: dict[str, list[ToolCall]] = {}
    known_paths: set[str] = set()
    for event in stream.events:
        for call in event.calls:
            if call.name == "Write" and not call.write_kind and call.path in known_paths:
                call.write_kind = "update"
            if call.path:
                known_paths.add(call.path)
            calls[call.id] = call
            categories[call.id] = rules.classify(call)
            by_message.setdefault(event.message_id, []).append(call)
    return calls, categories, by_message


def _add_time(totals: _Totals, bucket: _Bucket, gap: float, cap: float) -> None:
    bucket.seconds += min(gap, cap)
    totals.excluded["over_idle_cap"] += max(0.0, gap - cap)


def _add_tokens(
    totals: _Totals,
    stream: Stream,
    buckets: dict[str, _Bucket],
    categories: dict[str, tuple[str, str]],
    message_calls: dict[str, list[ToolCall]],
    message_ids: set[str],
) -> None:
    """Count usage once per message, shared equally between the message's tool calls."""
    usages: dict[str, Usage | None] = dict.fromkeys(message_ids)
    for event in stream.events:
        if event.message_id in usages and event.usage:
            current = usages[event.message_id]
            if current is None or event.usage.output >= current.output:
                usages[event.message_id] = event.usage
    for message_id, usage in usages.items():
        totals.messages += 1
        if usage is None:
            continue
        totals.messages_with_usage += 1
        owners = [categories[c.id][0] for c in message_calls.get(message_id, [])] or ["other"]
        for name in Usage.__slots__:
            share, rest = divmod(getattr(usage, name), len(owners))
            for index, category in enumerate(owners):
                tokens = buckets[category].tokens
                setattr(tokens, name, getattr(tokens, name) + share + (index < rest))


def _build(
    totals: _Totals,
    rules: Rules,
    idle_cap: float,
    ids: list[str],
    versions: list[str],
    skipped: int,
) -> dict:
    has_tokens = totals.messages_with_usage > 0
    merged = {
        category: [totals.buckets[agent][category] for agent in totals.buckets]
        for category in CATEGORIES
    }
    categories = _table(merged, has_tokens)
    for category, row in categories.items():
        row["top"] = dict(totals.kinds[category].most_common(5))
    agents = _table({a: list(b.values()) for a, b in totals.buckets.items()}, has_tokens)
    agents["subagents"]["count"] = len(totals.subagents)
    total = _sum([b for group in merged.values() for b in group], has_tokens)
    report = {
        "schema_version": SCHEMA_VERSION,
        "sessions": {
            "count": len(ids),
            "ids": ids,
            "first_event": totals.first,
            "last_event": totals.last,
            "claude_code_versions": versions,
        },
        "settings": {"idle_cap": idle_cap, "tool_cap": rules.settings["tool_cap"]},
        "totals": total,
        "categories": categories,
        "agents": agents,
        "excluded_seconds": {k: round(totals.excluded[k], 1) for k in _EXCLUDED},
        "signals": {
            "longest_analysis_streak": totals.longest_analysis,
            "longest_fix_loop": totals.longest_fix_loop,
            "test_runs": totals.test_runs,
            "avg_test_output_chars": round(totals.test_output_chars / max(1, totals.test_runs)),
            "delegations": totals.delegations,
        },
        "notes": _notes(totals, skipped),
    }
    report["hints"] = _hints(report, rules.hints)
    return report


def _table(groups: dict[str, list[_Bucket]], has_tokens: bool) -> dict[str, dict]:
    rows = {name: _sum(buckets, has_tokens) for name, buckets in groups.items()}
    for metric in ("seconds", "calls", "tokens"):
        values = [row[metric] for row in rows.values()]
        shares = _percentages(values) if has_tokens or metric != "tokens" else [None] * len(values)
        for row, share in zip(rows.values(), shares, strict=True):
            row[f"{metric}_pct"] = share
    return rows


def _sum(buckets: list[_Bucket], has_tokens: bool) -> dict:
    detail = {n: sum(getattr(b.tokens, n) for b in buckets) for n in asdict(Usage())}
    return {
        "seconds": round(sum(b.seconds for b in buckets), 1),
        "calls": sum(b.calls for b in buckets),
        # Cache reads repeat the whole context on every request and would hide
        # everything else, so they are reported only in the detail.
        "tokens": sum(v for k, v in detail.items() if k != "cache_read") if has_tokens else None,
        "tokens_detail": detail if has_tokens else None,
    }


def _percentages(values: list[float]) -> list[float]:
    """Shares with one decimal that add up to exactly 100 (or all zeros)."""
    total = sum(values)
    if not total:
        return [0.0] * len(values)
    exact = [value * 1000 / total for value in values]
    units = [int(value) for value in exact]
    by_remainder = sorted(range(len(values)), key=lambda i: units[i] - exact[i])
    for index in by_remainder[: 1000 - sum(units)]:
        units[index] += 1
    return [unit / 10 for unit in units]


def _notes(totals: _Totals, skipped: int) -> list[str]:
    notes = ["new_code vs refactor_fix is a heuristic: created files vs edits to existing files."]
    if not totals.messages_with_usage:
        notes.append("Tokens are n/a: the transcripts contain no usage fields.")
    elif totals.messages_with_usage < totals.messages:
        missing = totals.messages - totals.messages_with_usage
        notes.append(f"Token usage is missing for {missing} of {totals.messages} model messages.")
    if totals.subagents:
        notes.append("Subagents can run in parallel, so active time can exceed wall-clock time.")
    if skipped:
        notes.append(f"Skipped {skipped} unreadable transcript lines.")
    return notes


def _hints(report: dict, limits: dict) -> list[dict]:
    hints = []

    def add(hint_id: str, text: str) -> None:
        hints.append({"id": hint_id, "text": text})

    rows, signals = report["categories"], report["signals"]
    enough = report["totals"]["calls"] >= limits["min_calls"]
    analysis = max(rows["analysis"]["seconds_pct"], rows["analysis"]["calls_pct"])
    if enough and analysis >= limits["analysis_pct"] and not signals["delegations"]:
        add(
            "analysis_not_delegated",
            f"Analysis is {rows['analysis']['seconds_pct']}% of time and "
            f"{rows['analysis']['calls_pct']}% of calls, and nothing was delegated. "
            "Consider an exploration subagent, or note the project layout in CLAUDE.md.",
        )
    if signals["longest_analysis_streak"] >= limits["analysis_streak"]:
        add(
            "analysis_streak",
            f"The main agent made {signals['longest_analysis_streak']} analysis calls in a row "
            "without an edit or a check. A subagent could do this and return a summary.",
        )
    if signals["longest_fix_loop"] >= limits["fix_loops"]:
        add(
            "fix_loop",
            f"{signals['longest_fix_loop']} edit -> failed check cycles in a row. Re-reading "
            "the design or using a subagent with fresh context may break the loop.",
        )
    if signals["test_runs"] and signals["avg_test_output_chars"] >= limits["test_output_chars"]:
        add(
            "heavy_test_output",
            f"Checks return {signals['avg_test_output_chars']:,} characters on average over "
            f"{signals['test_runs']} runs. Use quiet flags or narrower test selection.",
        )
    if enough and rows["other"]["seconds_pct"] >= limits["other_pct"]:
        add(
            "mostly_other",
            f"{rows['other']['seconds_pct']}% of time is unclassified (replies, unknown "
            "commands and tools). Custom rules in config.toml can make this more precise.",
        )
    edits = sum(rows[c]["calls"] for c in EDITS)
    if enough and edits >= limits["min_calls"] and not rows["testing"]["calls"]:
        add("no_checks", f"{edits} edits and no recognized test, lint or build command.")
    return hints
