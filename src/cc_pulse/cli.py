"""Command-line interface."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import tempfile
import time
from pathlib import Path

from . import __version__


def main(argv: list[str] | None = None) -> int:
    from .hooks import SettingsError
    from .rules import ConfigError

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = _parser().parse_args(argv)
    try:
        return args.run(args)
    except (ConfigError, SettingsError, _UsageError) as exc:
        print(f"cc-pulse: {exc}", file=sys.stderr)
        return 2


class _UsageError(Exception):
    pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cc-pulse",
        description="Local time, tool-call and token breakdown for Claude Code sessions.",
    )
    parser.add_argument("--version", action="version", version=f"cc-pulse {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    report = commands.add_parser("report", help="break sessions down by phase")
    report.add_argument(
        "--session",
        metavar="latest|ID|all",
        help="which session (an ID prefix is enough); default: latest, or all with --days",
    )
    report.add_argument("--days", type=_positive, metavar="N", help="only the last N days")
    report.add_argument(
        "--idle-cap", type=_positive, metavar="SEC",
        help="cut gaps that may hide a waiting human to this length (default: 300)",
    )
    report.add_argument("--json", action="store_true", help="machine-readable output")
    report.set_defaults(run=_report)

    inspect = commands.add_parser("inspect", help="show the transcript schema and hook status")
    inspect.set_defaults(run=_inspect)
    doctor = commands.add_parser("doctor", help="check the installation")
    doctor.set_defaults(run=_doctor)

    install = commands.add_parser("install-hooks", help="show or apply the guard hook setup")
    install.add_argument(
        "--log-only", action="store_true", help="count would-be hints without showing them"
    )
    install.set_defaults(run=_change_hooks, install=True)
    remove = commands.add_parser("remove-hooks", help="show or apply removal of cc-pulse hooks")
    remove.set_defaults(run=_change_hooks, install=False)
    for command in (install, remove):
        command.add_argument("--apply", action="store_true", help="write the change")
        command.add_argument("--settings", type=Path, metavar="FILE", help="another settings.json")

    # Listed for --help only; __main__ handles them.
    commands.add_parser("guard", help="hook entry point: record a call, maybe print a hint")
    commands.add_parser("hook-log", help="hook entry point: record a call, print nothing")
    return parser


def _positive(text: str) -> float:
    value = float(text)
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError("must be a positive number")
    return value


def _report(args: argparse.Namespace) -> int:
    from .analyzer import analyze
    from .render import render
    from .rules import load_rules
    from .sources import claude_code

    rules = load_rules()
    since = time.time() - args.days * 86400 if args.days else None
    paths = _select(args.session or ("all" if args.days else "latest"), since)
    sessions = (claude_code.load_session(path, rules.looks_failed) for path in paths)
    report = analyze(sessions, rules, args.idle_cap or rules.settings["idle_cap"], since)
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 0


def _select(wanted: str, since: float | None) -> list[Path]:
    from .sources import claude_code

    paths = claude_code.find_sessions()
    if not paths:
        raise _UsageError(f"no transcripts found in {claude_code.transcripts_dir()}")
    if wanted == "latest":
        return paths[:1]
    if wanted == "all":
        if since is None:
            return paths
        return [
            p for p in paths
            if any(f.stat().st_mtime >= since for f in (p, *claude_code.subagent_files(p)))
        ]
    matches = [path for path in paths if path.stem.startswith(wanted)]
    if not matches:
        raise _UsageError(f"no session starts with {wanted!r}")
    if len(matches) > 1:
        raise _UsageError(f"{wanted!r} matches {len(matches)} sessions; use a longer prefix")
    return matches


def _inspect(_: argparse.Namespace) -> int:
    from . import guard, hooks
    from .sources import claude_code

    paths = claude_code.find_sessions()
    print(f"Transcripts: {claude_code.transcripts_dir()}")
    print(f"Sessions:    {len(paths)}")
    if paths:
        sample = paths[:3]
        subagents = [file for path in paths for file in claude_code.subagent_files(path)]
        schema = claude_code.describe_schema([*sample, *subagents[:3]])
        print(f"Subagents:   {len(subagents)}")
        print(f"Versions:    {', '.join(schema['versions']) or 'unknown'}")
        print(f"\nSchema of the {len(sample)} latest sessions (key names and types only)")
        for title in ("record_types", "tools"):
            counts = ", ".join(f"{name} {count}" for name, count in schema[title].items())
            print(f"\n{title}:\n  {counts}")
        for group, keys in schema["keys"].items():
            print(f"\n{group}:")
            print("  " + ", ".join(f"{key}: {kind}" for key, kind in keys.items()))

    settings = claude_code.settings_path()
    print(f"\nHooks ({settings}):")
    found = hooks.installed(hooks.load(settings))
    for event, entries in found.items():
        print(f"  {event}: cc-pulse {entries[0].get('args', ['?'])[-1]}")
    if not found:
        print("  cc-pulse hooks are not installed")
    stats = guard.summary()
    if stats["agents"]:
        print(
            f"  last 7 days: {stats['tool_calls']} tool calls from {stats['agents']} agents, "
            f"{stats['hints']} hints triggered"
        )
    return 0


def _doctor(_: argparse.Namespace) -> int:
    from . import guard, hooks, rules
    from .sources import claude_code

    healthy = True

    def check(name: str, test) -> None:
        nonlocal healthy
        try:
            status, detail = "ok", test()
        except Exception as exc:  # noqa: BLE001 - the point is to report any problem
            healthy, status, detail = False, "FAIL", f"{type(exc).__name__}: {exc}"
        print(f"[{status:>4}] {name}: {detail}")

    def python() -> str:
        return f"{sys.version.split()[0]} ({sys.executable})"

    def config() -> str:
        rules.load_rules()
        path = rules.config_path()
        return str(path) if path.exists() else f"defaults ({path} does not exist)"

    def transcripts() -> str:
        paths = claude_code.find_sessions()
        if not paths:
            raise RuntimeError(f"nothing found in {claude_code.transcripts_dir()}")
        return f"{len(paths)} sessions in {claude_code.transcripts_dir()}"

    def parser() -> str:
        session = claude_code.load_session(claude_code.find_sessions()[0])
        events = [event for stream in session.streams for event in stream.events]
        if not events:
            raise RuntimeError("no events recognized in the latest session; format change?")
        usage = "found" if any(event.usage for event in events) else "n/a"
        return (
            f"{len(events)} events, {len(session.streams)} agents, token fields {usage}, "
            f"{session.skipped_lines} unreadable lines"
        )

    def guard_check() -> str:
        payload = {
            "hook_event_name": "PostToolUse", "session_id": "doctor", "tool_name": "Read",
            "tool_input": {},
        }
        with tempfile.TemporaryDirectory() as directory:
            for _ in range(int(rules.load_rules().guard["analysis_streak"])):
                line = guard.process(payload, Path(directory))
        if not line:
            raise RuntimeError("the test sequence did not trigger a hint")
        return "test sequence triggers a hint"

    def hook_status() -> str:
        found = hooks.installed(hooks.load(claude_code.settings_path()))
        if not found:
            return "not installed (optional)"
        for entries in found.values():
            if shutil.which(entries[0]["command"]) is None and "args" in entries[0]:
                raise RuntimeError("the hook's Python is gone; run install-hooks --apply again")
        return f"installed for {', '.join(found)}"

    for name, test in (
        ("python", python), ("config", config), ("transcripts", transcripts),
        ("parser", parser), ("guard", guard_check), ("hooks", hook_status),
    ):
        check(name, test)
    return 0 if healthy else 1


def _change_hooks(args: argparse.Namespace) -> int:
    from . import hooks
    from .sources import claude_code

    path = args.settings or claude_code.settings_path()
    before = hooks.load(path)
    after = hooks.with_hooks(before, args.log_only) if args.install else hooks.without_hooks(before)
    if after == before:
        print(f"Nothing to do: hooks are already {'installed' if args.install else 'absent'}.")
        return 0
    print(hooks.diff(before, after, path))
    if not args.apply:
        print("\nDry run, nothing was written. Add --apply to write this change.")
        return 0
    backup = hooks.save(path, after)
    print(f"\nUpdated {path}")
    print(f"Backup: {backup}" if backup else "There was no previous file to back up.")
    return 0
