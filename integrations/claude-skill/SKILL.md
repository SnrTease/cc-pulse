---
name: time-report
description: Show where time, tool calls and tokens went in Claude Code sessions, by phase, using the local cc-pulse CLI. Use when the user runs /time-report or asks what a session spent its time or tokens on.
allowed-tools: Bash(cc-pulse report *), PowerShell(cc-pulse report *)
---

# Time report

`cc-pulse` does all the counting. Do not open transcript files, and do not compute or adjust percentages yourself.

1. Run one command:
   - by default: `cc-pulse report --session latest --json`
   - if the user asked for a period, for example 7 days: `cc-pulse report --days 7 --json`

   `latest` is the most recently written session, normally this one. If the command is missing or fails, show the error, suggest `cc-pulse doctor`, and stop.

2. Show a compact table from `categories`, one row per phase: active time, tool calls and tokens, each with its percentage. Skip rows that are all zero. Where `tokens` is null, write `n/a`. If `agents.subagents.count` is above 0, add one line comparing the main agent with the subagents.

3. In 2-4 sentences, name the main imbalance. Base it on `hints`, `signals` and the `top` tools of the largest phase. If `hints` is empty and nothing stands out, say so instead of inventing a problem. `new_code` vs `refactor_fix` is a heuristic, so do not draw conclusions from that split alone.

4. If there is something to improve, propose one concrete change:
   - a delegation plan: which step goes to a subagent, what it receives, and what short result it returns; or
   - a small edit to `CLAUDE.md`, shown as the exact lines to add or change.

   Ask before editing `CLAUDE.md` or any other file, and change nothing without a clear yes.
