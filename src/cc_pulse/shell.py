"""Split shell command lines into normalized segments for rule matching.

This is a deliberately small approximation of shell syntax (Bash and
PowerShell), good enough to find which programs a command line runs.
"""

from __future__ import annotations

import re

MAX_COMMAND = 20_000

_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n.*?(?:^[ \t]*\2[ \t]*$|\Z)", re.S | re.M)
_HERESTRING = re.compile(r"@(['\"])[ \t]*\n.*?^\1@", re.S | re.M)
_ASSIGNMENT = re.compile(r"\w+=(?:\"[^\"]*\"|'[^']*'|\$\([^)]*\)|[^\s\"'$]\S*|\$\w+)?(?:\s+|$)")
_PYTHON = r"(?:python[\d.]*|py)(?:\.exe)?"
_WRAPPERS = [
    re.compile(p, re.I)
    for p in (
        r"[({!&]\s*",
        r"(?:then|do|else|elif|if|while|until)\s+",
        r"(?:sudo|time|nohup|command|exec|env|winpty|stdbuf|nice)\s+(?:-\S+\s+)*",
        r"timeout\s+(?:-\S+\s+)*\d\S*\s+",
        r"xargs\s+(?:-\S+\s+(?:\d+\s+)?)*",
        r"(?:npx|bunx|uvx|pnpx)\s+(?:-\S+\s+)*",
        r"(?:pnpm|yarn|npm|bundle)\s+(?:exec|dlx)\s+(?:--\s+)?",
        r"(?:uv|poetry|pipenv|pdm|hatch|rye)\s+run\s+(?:-\S+\s+)*",
        # python -m, also with a quoted interpreter path that may contain spaces
        rf"(?:\"(?:[^\"]*[\\/])?{_PYTHON}\"|'(?:[^']*[\\/])?{_PYTHON}'|(?:\S*[\\/])?{_PYTHON})"
        r"\s+(?:-[WX]\s+\S+\s+|-(?!m\b|c\b)\S+\s+)*-m\s+",
    )
]
_NESTED = re.compile(
    r"(?:(?:ba|z|da)?sh\s+(?:-\w+\s+)*?-\w*c|(?:powershell|pwsh)\s+(?:.*?\s)?-c(?:ommand)?|cmd\s+/+c)\s+(.+)",
    re.S | re.I,
)
_HEAD = re.compile(r"\"([^\"]+)\"|'([^']+)'|(\S+)")

# Programs whose name may appear in reports. Anything else is reported as
# "shell", so an unusual command line can never leak through its first word.
_SUBCOMMANDS = {
    "git", "gh", "docker", "docker-compose", "podman", "kubectl", "helm", "terraform",
    "npm", "pnpm", "yarn", "bun", "cargo", "go", "dotnet", "flutter", "dart", "make", "just",
    "pip", "uv", "poetry",
}
_PROGRAMS = _SUBCOMMANDS | set(
    """ls dir tree cat bat head tail less more wc file stat du find fd grep egrep rg ag ack sed
    awk jq yq diff cmp which where sort uniq cut nl echo printf tee cd pwd mkdir rm mv cp touch
    chmod ln kill ps sleep curl wget tar unzip zip node deno python python3 py ruby php java perl
    bash sh pytest unittest tox nox jest vitest mocha playwright cypress phpunit rspec ctest ruff
    flake8 pylint mypy pyright black isort eslint prettier biome tsc shellcheck golangci-lint
    pre-commit mvn mvnw gradle gradlew py_compile coverage alembic prisma ssh scp rsync systemctl
    journalctl aws gcloud az vercel netlify flyctl heroku wrangler ansible ansible-playbook pulumi
    get-content get-childitem select-string set-content out-file add-content get-item test-path
    remove-item new-item copy-item move-item start-process start-sleep""".split()
)
_SUBCOMMAND = re.compile(r"[a-z][a-z-]{1,14}")


def segments(command: str, _depth: int = 0) -> list[str]:
    """Return normalized segments: ``"cd x && FOO=1 npx jest | tail"`` -> cd, jest, tail."""
    text = command[:MAX_COMMAND].replace("\r\n", "\n")
    text = _HERESTRING.sub("''", text)
    text = _HEREDOC.sub(lambda m: "<<" + m.group(3) + "\n", text)
    result = []
    for raw in _split(text):
        segment = _strip_wrappers(raw)
        nested = _NESTED.match(segment) if _depth < 2 else None
        if nested:
            result.extend(segments(nested.group(1).strip().strip("\"'"), _depth + 1))
        elif segment:
            result.append(segment)
    return result


def kind(segment: str) -> str:
    """Short, content-free label: ``git diff``, ``pytest``, or ``shell`` if unknown."""
    head, _, rest = segment.partition(" ")
    if head not in _PROGRAMS:
        return "shell"
    if head in _SUBCOMMANDS:
        words = rest.split()
        if head in ("npm", "pnpm", "yarn", "bun") and words[:1] == ["run"]:
            return f"{head} run"
        if words and _SUBCOMMAND.fullmatch(words[0]):
            return f"{head} {words[0]}"
    return head


def _split(text: str) -> list[str]:
    """Split at unquoted separators; a quoted ``>`` is blanked so it is not a redirect."""
    parts, buf, quote, i = [], [], "", 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'" and i + 1 < len(text):
            buf.append(" " if text[i + 1] == "\n" else text[i : i + 2])
            i += 2
            continue
        if quote:
            quote = "" if ch == quote else quote
            buf.append(" " if ch == ">" else ch)
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == "#" and (not buf or buf[-1].isspace()):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        elif ch in ";|\n" or (ch == "&" and not _is_redirect(text, i) and "".join(buf).strip()):
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _is_redirect(text: str, i: int) -> bool:
    return (i > 0 and text[i - 1] in "<>") or text[i + 1 : i + 2] == ">"


def _strip_wrappers(segment: str) -> str:
    changed = True
    while changed and segment:
        changed = False
        for pattern in (_ASSIGNMENT, *_WRAPPERS):
            match = pattern.match(segment)
            if match and match.end():
                segment = segment[match.end() :]
                changed = True
    match = _HEAD.match(segment)
    if not match:
        return ""
    program = next(g for g in match.groups() if g)
    name = re.split(r"[\\/]", program)[-1].lower()
    name = re.sub(r"\.(exe|cmd|bat)$", "", name).rstrip(")}")
    # Keep the script name itself for ./deploy.sh, drop directories for the rest.
    return f"{name} {segment[match.end():].strip()}".strip()
