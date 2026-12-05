"""ClaudeCodeProvider: runs `claude -p` (headless) in the task worktree (spec 4).

Flags verified against the installed CLI (2.1.332, `claude --help`) and a smoke test
(fixtures in tests/fixtures/claude_cli):
- `-p --output-format stream-json --verbose`: one JSON object per line.
- prompt on stdin (no Windows command-line length limit).
- `--system-prompt` (replace) or `--append-system-prompt` (+ `--exclude-dynamic-system-prompt-
  sections`); replace used ~38% fewer input tokens in the smoke test.
- `--max-turns` (hidden from help, works: result subtype `error_max_turns`).
- `--max-budget-usd` works on a subscription (list-price equivalent; checked after each model
  call, so a run can overshoot by one call): result subtype `error_max_budget_usd`. It also
  puts "USD budget: $spent/$max; $left remaining" into the model's context, which Haiku
  misread as nearly nothing left and gave up (task #17). Sent only for API-billed runs; on
  the subscription the portal's per-task token budget (`RunRequest.max_tokens`) applies.
- `--json-schema`: validated result in `result.structured_output`.
- `--tools` (available) + `--allowedTools` (auto-approved) + `--permission-prompts none`
  (anything else is denied, never waits for input). Rules like `Bash(pytest *)` in
  `--allowedTools` limit Bash to those commands (app.core.dev_tools); `--disallowedTools`
  denies even what would be allowed.
- `--no-session-persistence`, `--setting-sources project`, `--strict-mcp-config`,
  `--disable-slash-commands`: fresh, isolated session per run.
- Do NOT use `--bare`: it skips OAuth, so the subscription login is not used.
Token counts come from `result.modelUsage` (top-level `usage` can be all zeros).
Max tool calls and the timeout have no CLI flag: the watchdog here enforces them.
"""

import json
import os
import re
import time
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import PureWindowsPath
from typing import Any

from app.core.proc import EOF, StreamProc
from app.core.providers.base import (
    KNOWLEDGE_NOTES_MAX_WORDS,
    SUCCESS_STATUSES,
    OnStep,
    Outcome,
    RateLimit,
    RunRequest,
    RunResult,
    ShouldCancel,
    Step,
    Usage,
)
from app.db.enums import ProviderKind, StepType

INPUT_EXCERPT = 500
OUTPUT_EXCERPT = 1000
# Tools that are part of the protocol, not work (not counted as tool calls).
PROTOCOL_TOOLS = frozenset({"StructuredOutput"})
USAGE_LIMIT_RE = re.compile(r"usage limit|limit reached|out of (credits|usage)", re.I)
# "Claude's response exceeded the 1500 output token maximum. To configure this behavior, set
# the CLAUDE_CODE_MAX_OUTPUT_TOKENS environment variable." -> one retry with double the limit.
OUTPUT_LIMIT_RE = re.compile(r"exceeded the \d+ output token maximum|CLAUDE_CODE_MAX_OUTPUT_TOKENS")
MAX_OUTPUT_RETRY_TOKENS = 16_000
# A tool result that says the tool or command was refused (unknown tool / no permission).
DENIAL_RE = re.compile(
    r"No such tool available|haven't granted|has been denied|permission to use|"
    r"requires approval|not allowed",
    re.I,
)
CANCEL_POLL_S = 1.0
# Inherited variables with these prefixes are dropped (e.g. the CLAUDE_CODE_* / CLAUDECODE
# of a Claude Code session that started the worker, or a stray ANTHROPIC_API_KEY that
# would bill the API instead of the subscription). Only what the provider sets is kept.
STRIPPED_ENV_PREFIXES = ("CLAUDE", "ANTHROPIC")


def output_limit_hit(result: RunResult) -> bool:
    """The run failed because the answer was longer than CLAUDE_CODE_MAX_OUTPUT_TOKENS."""
    return result.outcome in (Outcome.PROVIDER_ERROR, Outcome.FAILED) and bool(
        OUTPUT_LIMIT_RE.search(result.error or "")
    )


def cli_env(req: RunRequest, base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for one CLI run: inherited env minus CLAUDE*/ANTHROPIC*, plus ours."""
    inherited = os.environ if base is None else base
    env = {k: v for k, v in inherited.items() if not k.upper().startswith(STRIPPED_ENV_PREFIXES)}
    env.update(req.env)  # set on purpose (project env; later the API-fallback key)
    env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(req.max_output_tokens)
    return env


def build_args(req: RunRequest, claude_bin: list[str]) -> list[str]:
    tools = ",".join(req.tools)
    allowed = ",".join(req.tools if req.allowed_tools is None else req.allowed_tools)
    args = [
        *claude_bin,
        "-p",
        "--output-format", "stream-json",
        "--verbose",
        "--model", req.model,
        "--max-turns", str(req.max_turns),
        "--no-session-persistence",
        "--setting-sources", "project",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--tools", tools,  # "" = no tools
        *(("--allowedTools", allowed) if allowed else ()),
        *(("--disallowedTools", ",".join(req.disallowed_tools)) if req.disallowed_tools else ()),
        "--permission-prompts", "none",
        "--json-schema", json.dumps(req.result_schema, separators=(",", ":")),
    ]  # fmt: skip
    if req.system_prompt_mode == "append":
        args += [
            "--append-system-prompt",
            req.system_prompt,
            "--exclude-dynamic-system-prompt-sections",
        ]
    else:
        args += ["--system-prompt", req.system_prompt]
    if req.max_budget_usd is not None and req.max_budget_usd > 0:
        args += ["--max-budget-usd", f"{req.max_budget_usd:.4f}"]
    return args


def _excerpt(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _ts(epoch: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(epoch), UTC)
    except (TypeError, ValueError, OSError):
        return None


def _pct(window: dict[str, Any] | None) -> float | None:
    if not window or window.get("utilization") is None:
        return None
    return round(float(window["utilization"]) * 100, 1)


def parse_rate_limit(info: dict[str, Any]) -> RateLimit:
    windows = info.get("unifiedWindows") or {}
    five, seven = windows.get("five_hour"), windows.get("seven_day")
    return RateLimit(
        status=str(info.get("status") or "unknown"),
        limit_type=info.get("rateLimitType"),
        resets_at=_ts(info.get("resetsAt")),
        five_hour_pct=_pct(five),
        five_hour_resets_at=_ts((five or {}).get("resetsAt")),
        seven_day_pct=_pct(seven),
        seven_day_resets_at=_ts((seven or {}).get("resetsAt")),
    )


def normalize_path(path: str, cwd: str) -> str:
    """Make a path relative to the run's cwd (agents often report absolute paths)."""
    p, base = PureWindowsPath(path), PureWindowsPath(cwd)
    try:
        return p.relative_to(base).as_posix()
    except ValueError:
        return p.as_posix() if not p.is_absolute() else path


def trim_words(text: str, max_words: int) -> str:
    words = text.split()
    return text.strip() if len(words) <= max_words else " ".join(words[:max_words]) + " …"


def normalize_result(result: dict[str, Any], cwd: str) -> dict[str, Any]:
    out = dict(result)
    out["files_changed"] = [normalize_path(str(f), cwd) for f in result.get("files_changed") or []]
    out["knowledge_notes"] = trim_words(
        str(result.get("knowledge_notes") or ""), KNOWLEDGE_NOTES_MAX_WORDS
    )
    return out


class StreamParser:
    """Turns stream-json lines into trace steps and a final RunResult."""

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.tool_calls = 0
        self.session_id: str | None = None
        self.rate_limit: RateLimit | None = None
        self.final: dict[str, Any] | None = None
        self.denials: list[str] = []
        self._msg_usage: dict[str, Usage] = {}  # per API message (blocks repeat its usage)
        # Rounds = distinct API messages. The CLI's `num_turns` counts every content block
        # (6 parallel tool calls = 6 "turns"); `--max-turns` counts rounds.
        self._msg_ids: set[str] = set()

    def feed(self, line: str) -> list[Step]:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return []
        if not isinstance(obj, dict):
            return []
        kind = obj.get("type")
        if kind == "system" and obj.get("subtype") == "init":
            self.session_id = obj.get("session_id")
            return [
                Step(
                    StepType.SYSTEM,
                    input_excerpt=_excerpt(
                        {"model": obj.get("model"), "tools": obj.get("tools")}, INPUT_EXCERPT
                    ),
                )
            ]
        if kind == "rate_limit_event":
            self.rate_limit = parse_rate_limit(obj.get("rate_limit_info") or {})
            return []
        if kind == "assistant":
            return self._assistant(obj)
        if kind == "user":
            return self._tool_results(obj)
        if kind == "result":
            self.final = obj
        return []

    def _running_usage(self, message: dict[str, Any]) -> Usage | None:
        u = message.get("usage")
        if not isinstance(u, dict):
            return None
        self._msg_usage[str(message.get("id") or len(self._msg_usage))] = Usage(
            input=int(u.get("input_tokens") or 0),
            output=int(u.get("output_tokens") or 0),
            cache_read=int(u.get("cache_read_input_tokens") or 0),
            cache_write=int(u.get("cache_creation_input_tokens") or 0),
        )
        return self.running_usage()

    def rounds(self) -> int:
        return len(self._msg_ids)

    def running_usage(self) -> Usage:
        """Usage so far, from the per-message numbers (the final total comes at the end)."""
        vals = self._msg_usage.values()
        return Usage(
            input=sum(x.input for x in vals),
            output=sum(x.output for x in vals),
            cache_read=sum(x.cache_read for x in vals),
            cache_write=sum(x.cache_write for x in vals),
        )

    def _assistant(self, obj: dict[str, Any]) -> list[Step]:
        msg_id = (obj.get("message") or {}).get("id")
        if msg_id:
            self._msg_ids.add(str(msg_id))
        steps = self._assistant_steps(obj)
        usage = self._running_usage(obj.get("message") or {})
        for s in steps:
            s.usage = usage
        return steps

    def _assistant_steps(self, obj: dict[str, Any]) -> list[Step]:
        steps = []
        for block in (obj.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text", "").strip():
                steps.append(
                    Step(StepType.TEXT, output_excerpt=_excerpt(block["text"], OUTPUT_EXCERPT))
                )
            elif block.get("type") == "tool_use":
                name = block.get("name")
                if name not in PROTOCOL_TOOLS:
                    self.tool_calls += 1
                steps.append(
                    Step(
                        StepType.TOOL_USE,
                        tool_name=name,
                        input_excerpt=_excerpt(block.get("input"), INPUT_EXCERPT),
                    )
                )
        return steps

    def _tool_results(self, obj: dict[str, Any]) -> list[Step]:
        steps = []
        content = (obj.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            body = block.get("content")
            if isinstance(body, list):
                body = "\n".join(
                    b.get("text", "")
                    for b in body
                    if isinstance(b, dict) and b.get("type") == "text"
                )
            prefix = "ERROR: " if block.get("is_error") else ""
            if block.get("is_error") and DENIAL_RE.search(str(body or "")):
                self.denials.append(_excerpt(body, 200))
            steps.append(
                Step(
                    StepType.TOOL_RESULT,
                    output_excerpt=_excerpt(prefix + str(body or ""), OUTPUT_EXCERPT),
                )
            )
        return steps

    def usage(self) -> Usage:
        u = Usage()
        for m in ((self.final or {}).get("modelUsage") or {}).values():
            u.input += int(m.get("inputTokens") or 0)
            u.output += int(m.get("outputTokens") or 0)
            u.cache_read += int(m.get("cacheReadInputTokens") or 0)
            u.cache_write += int(m.get("cacheCreationInputTokens") or 0)
        return u

    def finish(self, exit_code: int | None, stderr: str = "") -> RunResult:
        """Build the result once the stream has ended (no kill involved)."""
        f = self.final
        base = RunResult(
            outcome=Outcome.PROVIDER_ERROR,
            # A run stopped early has no final total: count what its messages reported.
            usage=self.usage() if self.final is not None else self.running_usage(),
            tool_calls=self.tool_calls,
            session_id=self.session_id,
            rate_limit=self.rate_limit,
            denials=list(self.denials),
            num_turns=self.rounds(),
        )
        if f is not None:
            for d in f.get("permission_denials") or []:
                if isinstance(d, dict):
                    tool_input = _excerpt(d.get("tool_input"), 150)
                    base.denials.append(f"{d.get('tool_name')}: {tool_input}")
        if f is None:
            base.error = f"CLI exited ({exit_code}) without a result: {stderr[-500:]}".strip()
            return base
        base.cost_usd = Decimal(str(f.get("total_cost_usd") or 0))
        base.num_turns = self.rounds() or int(f.get("num_turns") or 0)
        base.duration_ms = f.get("duration_ms")
        subtype = f.get("subtype")
        errors = "; ".join(str(e) for e in f.get("errors") or []) or str(f.get("result") or "")

        if subtype == "error_max_turns":
            base.outcome, base.error = Outcome.LIMIT, errors or "max turns reached"
            return base
        if subtype == "error_max_budget_usd":
            base.outcome, base.error = Outcome.LIMIT, errors or "cost budget reached"
            return base
        if f.get("is_error") or subtype != "success":
            limited = (self.rate_limit is not None and self.rate_limit.status == "rejected") or (
                f.get("api_error_status") == 429 or USAGE_LIMIT_RE.search(errors or "")
            )
            base.outcome = Outcome.USAGE_LIMITED if limited else Outcome.PROVIDER_ERROR
            base.error = errors or f"CLI error ({subtype})"
            return base

        result = f.get("structured_output")
        if not isinstance(result, dict):
            try:
                result = json.loads(f.get("result") or "")
            except (TypeError, json.JSONDecodeError):
                result = None
        if not isinstance(result, dict):
            base.outcome, base.error = Outcome.FAILED, "agent returned no structured result"
            return base
        base.result = normalize_result(result, self.cwd)
        status = result.get("status")
        if status in SUCCESS_STATUSES:
            base.outcome = Outcome.SUCCEEDED
        elif status == "blocked":
            base.outcome, base.error = Outcome.AGENT_BLOCKED, str(result.get("summary") or "")
        else:
            base.outcome = Outcome.FAILED
            base.error = f"agent reported '{status}': {result.get('summary') or ''}".strip()
        return base


class ClaudeCodeProvider:
    kind = ProviderKind.CLAUDE_CODE

    def __init__(self, claude_bin: list[str], *, api_key: str | None = None) -> None:
        """`claude_bin`: the command prefix, e.g. [r"C:\\...\\claude.exe"] (tests use a fake).
        `api_key`: API fallback (autonomy 4): the same CLI, billed to this Anthropic API key."""
        self.claude_bin = claude_bin
        self.api_key = api_key or None
        if self.api_key:
            self.kind = ProviderKind.API

    async def run(self, req: RunRequest, on_step: OnStep, should_cancel: ShouldCancel) -> RunResult:
        result = await self._run(req, on_step, should_cancel)
        if output_limit_hit(result) and req.max_output_tokens < MAX_OUTPUT_RETRY_TOKENS:
            # The answer did not fit: once more with double the room, then it counts as failed.
            limit = min(req.max_output_tokens * 2, MAX_OUTPUT_RETRY_TOKENS)
            await on_step(
                Step(
                    type=StepType.SYSTEM,
                    output_excerpt=f"answer exceeded {req.max_output_tokens} output tokens: "
                    f"retrying with {limit}",
                )
            )
            first = result
            result = await self._run(replace(req, max_output_tokens=limit), on_step, should_cancel)
            result.usage = Usage(
                input=first.usage.input + result.usage.input,
                output=first.usage.output + result.usage.output,
                cache_read=first.usage.cache_read + result.usage.cache_read,
                cache_write=first.usage.cache_write + result.usage.cache_write,
            )
            result.cost_usd += first.cost_usd
            result.num_turns += first.num_turns
            result.tool_calls += first.tool_calls
            if first.duration_ms is not None and result.duration_ms is not None:
                result.duration_ms += first.duration_ms
            result.rate_limit = result.rate_limit or first.rate_limit
        if self.api_key:
            # Real API cost; the subscription's usage windows don't apply to these runs.
            result.cost_is_equivalent, result.rate_limit = False, None
        return result

    async def _run(
        self, req: RunRequest, on_step: OnStep, should_cancel: ShouldCancel
    ) -> RunResult:
        env = cli_env(req)
        if self.api_key:
            env["ANTHROPIC_API_KEY"] = self.api_key
        else:
            req = replace(req, max_budget_usd=None)  # dollars mean nothing on the subscription
        proc = StreamProc(
            build_args(req, self.claude_bin), cwd=req.cwd, stdin_text=req.prompt, env=env
        )
        parser = StreamParser(str(req.cwd))
        started = time.monotonic()
        stopped: tuple[Outcome, str] | None = None
        try:
            await proc.start()
        except OSError as e:
            return RunResult(outcome=Outcome.PROVIDER_ERROR, error=f"cannot start CLI: {e}")

        last_cancel_check = 0.0
        try:
            while True:
                line = await proc.next_line(wait_s=CANCEL_POLL_S)
                if line is EOF:
                    break
                if isinstance(line, str):
                    for step in parser.feed(line):
                        await on_step(step)
                elapsed = time.monotonic() - started
                if elapsed > req.timeout_s:
                    stopped = (Outcome.TIMEOUT, f"timed out after {req.timeout_s}s")
                elif parser.tool_calls > req.max_tool_calls:
                    stopped = (Outcome.LIMIT, f"max tool calls ({req.max_tool_calls}) exceeded")
                elif (
                    req.max_tokens is not None
                    and (used := parser.running_usage().effective) > req.max_tokens
                ):
                    stopped = (
                        Outcome.BUDGET,
                        f"stopped after {used / 1000:.0f}k effective tokens (task budget left: "
                        f"{req.max_tokens / 1000:.0f}k)",
                    )
                elif elapsed - last_cancel_check >= CANCEL_POLL_S:
                    last_cancel_check = elapsed
                    if await should_cancel():
                        stopped = (Outcome.CANCELLED, "cancelled")
                if stopped:
                    proc.kill_tree()
                    break
        finally:
            if stopped is None and proc.proc is not None and proc.proc.poll() is None:
                # Leaving early because of an exception: never leave the CLI running.
                proc.kill_tree()
        code = await proc.wait()

        result = parser.finish(code, proc.stderr_tail)
        if stopped is not None:
            result.outcome, result.error = stopped
            result.result = None
        if result.duration_ms is None:
            result.duration_ms = int((time.monotonic() - started) * 1000)
        return result
