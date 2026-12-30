"""Plain-text (ASCII) rendering of a report."""

from __future__ import annotations

from datetime import datetime


def render(report: dict) -> str:
    sessions, totals = report["sessions"], report["totals"]
    lines = [_title(sessions), ""]
    lines += _table("Phase", report["categories"], totals)
    lines += ["", *_table("Agent", _agent_rows(report["agents"]), totals)]

    excluded = report["excluded_seconds"]
    lines += [
        "",
        f"Not counted: waiting for you {_duration(excluded['user_wait'])}, waiting for "
        f"background work {_duration(excluded['background_wait'])}, over the idle cap "
        f"{_duration(excluded['over_idle_cap'])}",
    ]
    if detail := totals["tokens_detail"]:
        lines.append(
            f"Tokens = input {_count(detail['input'])} + cache write "
            f"{_count(detail['cache_write'])} + output {_count(detail['output'])}; "
            f"cache reads not included: {_count(detail['cache_read'])}"
        )
    lines += ["", "Hints:"]
    lines += [f"  - {hint['text']}" for hint in report["hints"]] or ["  - nothing stands out"]
    lines += ["", "Notes:", *(f"  - {note}" for note in report["notes"])]
    return "\n".join(lines)


def _title(sessions: dict) -> str:
    if sessions["first_event"] is None:
        return "cc-pulse report: no activity found"
    first, last = (
        datetime.fromtimestamp(sessions[key]).strftime("%Y-%m-%d %H:%M")
        for key in ("first_event", "last_event")
    )
    count = sessions["count"]
    what = f"session {sessions['ids'][0]}" if count == 1 else f"{count} sessions"
    return f"cc-pulse report: {what}, {first} - {last}"


def _agent_rows(agents: dict) -> dict:
    count = agents["subagents"]["count"]
    return {"main agent": agents["main"], f"subagents ({count})": agents["subagents"]}


def _table(label: str, rows: dict, totals: dict) -> list[str]:
    header = f"{label:<16}{'Active time':>19}{'Tool calls':>18}{'Tokens':>18}"
    rule = "-" * len(header)
    body = [_row(name, row) for name, row in rows.items()]
    return [header, rule, *body, rule, _row("total", totals)]


def _row(name: str, row: dict) -> str:
    cells = (
        _cell(_duration(row["seconds"]), row.get("seconds_pct")).rjust(19),
        _cell(f"{row['calls']:,}", row.get("calls_pct")).rjust(18),
        ("n/a" if row["tokens"] is None else _cell(_count(row["tokens"]), row.get("tokens_pct")))
        .rjust(18),
    )
    return f"{name:<16}" + "".join(cells)


def _cell(value: str, share: float | None) -> str:
    return f"{value} {100.0 if share is None else share:>5.1f}%"


def _duration(seconds: float) -> str:
    total = round(seconds)
    hours, minutes = total // 3600, total % 3600 // 60
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m {total % 60:02d}s" if minutes else f"{total}s"


def _count(value: int) -> str:
    for size, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if value >= size:
            return f"{value / size:.1f}{suffix}"
    return str(value)
