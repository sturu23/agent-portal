"""Shell commands developer agents may run in their worktree (the `dev_commands` setting).

Claude Code permission rules (verified live with CLI 2.1.332 on 2026-12-02):
`Bash` is made available with `--tools`, but only the rules below are auto-approved via
`--allowedTools`; with `--permission-prompts none` every other command is denied
(`python -c …`, `echo > f`, `rm`, `git init` were denied). Compound commands are checked
per part: `pytest && python -c …` is denied, `cd sub && pytest` is allowed. The CLI itself
auto-approves read-only commands such as `python --version` or `whoami`.
`--disallowedTools "Write(.claude/**)"` blocked writing `.claude/settings.local.json`.

This is a guard against stray commands, not a sandbox: `pytest` / `npm test` run project
code, which the agent can edit.
"""

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.errors import Invalid

BASH = "Bash"
# Agents must not grant themselves permissions through project settings files.
DENY_RULES = ("Edit(.claude/**)", "Write(.claude/**)")


@dataclass(frozen=True)
class DevTools:
    tools: list[str]  # --tools (available)
    allowed: list[str]  # --allowedTools (auto-approved)
    disallowed: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)  # for the task prompt


def rules(cfg: dict[str, Any]) -> list[str]:
    """`prefix` commands may take arguments; `exact` commands may not."""
    out: list[str] = []
    for cmd in cfg.get("prefix") or []:
        out += [f"{BASH}({cmd})", f"{BASH}({cmd} *)"]
    out += [f"{BASH}({cmd})" for cmd in cfg.get("exact") or []]
    return out


def enabled_for(agent_key: str, cfg: dict[str, Any]) -> bool:
    return bool(cfg.get("enabled")) and agent_key in (cfg.get("agents") or [])


def for_agent(agent_key: str, agent_tools: list[str], cfg: dict[str, Any]) -> DevTools:
    """Tool flags for a developer run. Unchanged when commands are off for this agent."""
    tools = list(agent_tools)
    if not enabled_for(agent_key, cfg) or BASH in tools:  # bare Bash = user allowed all
        return DevTools(tools=tools, allowed=tools)
    commands = [*(cfg.get("prefix") or []), *(cfg.get("exact") or [])]
    return DevTools(
        tools=[*tools, BASH],
        allowed=[*tools, *rules(cfg)],
        disallowed=list(DENY_RULES),
        commands=commands,
    )


def without_commands(dt: DevTools) -> DevTools:
    """Drop Bash again (e.g. the project environment could not be prepared)."""
    tools = [t for t in dt.tools if t != BASH]
    allowed = [t for t in dt.allowed if not t.startswith(f"{BASH}(")]
    return DevTools(tools=tools, allowed=allowed, disallowed=dt.disallowed)


WRAPPER = Path(__file__).with_name("portal_test.py")


def install_wrapper(bin_dir: Path) -> Path:
    """Write the `portal-test` launchers (sh for the CLI's Bash, .cmd for Windows) into
    `bin_dir`; put it first on the run's PATH. The launcher runs `portal_test.py` with the
    portal's Python; the tests themselves use the project's Python / npm from PATH."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    py, script = Path(sys.executable).as_posix(), WRAPPER.as_posix()
    files = {
        "portal-test": f'#!/bin/sh\nexec "{py}" "{script}" "$@"\n',
        "portal-test.cmd": f'@"{Path(sys.executable)}" "{WRAPPER}" %*\r\n',
    }
    for name, text in files.items():
        path = bin_dir / name
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8", newline="")
            path.chmod(0o755)
    return bin_dir


def validate(cfg: dict[str, Any]) -> None:
    for k in ("prefix", "exact", "agents"):
        v = cfg.get(k, [])
        if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
            raise Invalid(f"dev_commands.{k} must be a list of non-empty strings")
    for cmd in [*cfg.get("prefix", []), *cfg.get("exact", [])]:
        if any(c in cmd for c in "()*,;&|`$<>\n"):
            raise Invalid(f"dev_commands: '{cmd}' must be a plain command (no * ( ) , ; & | $)")
