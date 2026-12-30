# cc-pulse

English | [Русский](README.ru.md)

See where a [Claude Code](https://code.claude.com) session spends its time, tool calls and tokens: exploring the project, writing new code, fixing, testing, deploying, or coordinating subagents. Use it to find the steps worth moving to a subagent or covering with a rule in `CLAUDE.md`.

- Reads the transcripts Claude Code already writes, so past sessions work too.
- Python 3.11+, standard library only.
- Runs locally: no network, no telemetry, no LLM.

## Quick start

```sh
git clone https://github.com/SnrTease/cc-pulse && cd cc-pulse
pipx install .          # or: uv tool install .   or: pip install .

cc-pulse report         # latest session
cc-pulse report --days 7
```

Example output (made-up numbers):

```
Phase                   Active time        Tool calls            Tokens
-----------------------------------------------------------------------
analysis             24m 10s  35.5%         64  51.2%     210.0k  50.0%
new_code             10m 20s  15.2%          9   7.2%      60.0k  14.3%
refactor_fix          9m 00s  13.2%         22  17.6%      48.0k  11.4%
testing              14m 50s  21.8%         14  11.2%      35.0k   8.3%
prod                  2m 00s   3.0%          3   2.4%       6.0k   1.4%
orchestration         1m 00s   1.5%          2   1.6%       9.0k   2.2%
other                 6m 40s   9.8%         11   8.8%      52.0k  12.4%
-----------------------------------------------------------------------
total                 1h 08m 100.0%        125 100.0%     420.0k 100.0%
```

The report also compares the main agent with its subagents and ends with a few rule-based hints.

## Commands

| Command | What it does |
| --- | --- |
| `cc-pulse report` | Breakdown by phase. Options: `--session latest\|ID\|all`, `--days N`, `--idle-cap SEC`, `--json` |
| `cc-pulse inspect` | Transcript location, schema (key names and types only), hook status |
| `cc-pulse doctor` | Checks Python, config, the parser and the hooks |
| `cc-pulse install-hooks` | Shows the change to `settings.json`; `--apply` writes it after a backup |
| `cc-pulse remove-hooks` | Shows the removal of cc-pulse entries only; `--apply` writes it after a backup |

## Report and guard

**`report` is passive.** It reads transcripts when you run it and changes nothing.

**`guard` is optional.** It is a hook that runs after every tool call, and only once you enable it with `cc-pulse install-hooks --apply`. It remembers the categories of the last 15 calls and adds one line to the model's context when:

- the main agent has made 12 or more analysis steps without an edit or a check, or
- three edit -> failed check cycles happen in a row.

The same hint stays quiet for the next 20 calls. If anything goes wrong, the hook exits silently with code 0, so it cannot block a session. Each tool call starts a short Python process, typically 0.1-0.3 seconds.

To try it without affecting the model, use `cc-pulse install-hooks --log-only --apply`. This installs `hook-log` instead, and `cc-pulse inspect` then shows how many hints would have fired.

The hook stores the path of the Python that ran `install-hooks`. Install cc-pulse permanently first (not through a one-off `uvx` run), and repeat `install-hooks --apply` if you move or reinstall it.

## The /time-report skill

[`integrations/claude-skill/SKILL.md`](integrations/claude-skill/SKILL.md) runs the report from inside Claude Code and suggests one improvement. To enable it, copy the file to `~/.claude/skills/time-report/SKILL.md`. `cc-pulse` must be on your `PATH`.

## How things are counted

**Active time.** The gap before each event belongs to what that event finished: a tool run, or the model writing the next step. Plain replies count as `other`. These parts are left out and shown separately:

- waiting for your next prompt, your answer to a question, or a call you rejected;
- waiting for background tasks and for subagents, whose own time is counted in their rows;
- the part of any other gap beyond `--idle-cap` (300 seconds), such as a slow permission prompt or a sleeping laptop. Tool runs that the log marks as approved automatically may take up to 30 minutes, so that long builds are not cut.

Subagents can run in parallel, so active time can exceed wall-clock time.

**Tokens.** Input, cache writes and output, counted once per model response and shared equally between the tool calls in it. Cache reads are shown separately because they would hide everything else. If the transcripts have no usage fields, the report says `n/a`.

**Phases** come from pattern matching, not understanding. Known limits:

- `new_code` vs `refactor_fix` only means "created a file" vs "changed an existing one". Later edits to a new file count as `refactor_fix`.
- A command line that does several things gets one category, the strongest: `prod`, `testing`, `refactor_fix`, `new_code`, `analysis`, `other`.
- `prod` includes local use of Docker and similar tools.
- One-off scripts (`python script.py`) and most MCP tools are `other`.
- The transcript format is internal to Claude Code and can change. It was checked with versions 2.1.280 to 2.1.358. If a report looks wrong, run `cc-pulse doctor`. The parser lives in `src/cc_pulse/sources/`.

## Configuration

Create `~/.cc-pulse/config.toml` (or set `CC_PULSE_HOME`). Your rules are tried before the [defaults](src/cc_pulse/default_rules.toml), which also list every setting:

```toml
[settings]
idle_cap = 180
branch_hints = true  # files created on fix/* or refactor/* count as refactor_fix

[[command_rules]]
category = "testing"
pattern = 'python scripts/smoke\.py'

[[tool_rules]]
category = "analysis"
tools = ["mcp__docs__*"]
```

## Privacy

Prompts, file contents, commands and tool output are read in memory to classify them and are never written or printed. Reports contain timestamps, session ids, tool names, names of well-known programs (`git diff`, `pytest`) and counters. Guard state in `~/.cc-pulse/state/` holds categories and counters under hashed names and is deleted after 7 days without use, the next time the guard starts tracking a new agent.

## Development

```sh
pip install -e .
python -m unittest discover -s tests
```

## License

[MIT](LICENSE)
