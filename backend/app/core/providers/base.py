"""Provider interface: one agent execution of one task (spec 4).

A provider gets a fully built RunRequest (prompt, model, limits), streams trace steps
through `on_step`, polls `should_cancel`, and returns a RunResult. It never touches the DB.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from app.db.enums import ProviderKind, StepType

# `cause` values: the run needs a tool or command it may not use (no retry helps).
MISSING_CAUSES = ("missing_permission", "missing_tool")

# Structured result every task run must return (spec 9.5). Enforced by the provider
# (Claude Code: --json-schema), so it holds even for prompts the user has edited.
TASK_RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done", "partial", "blocked", "failed"]},
        "summary": {"type": "string"},
        "files_changed": {"type": "array", "items": {"type": "string"}},
        "next_steps": {"type": "array", "items": {"type": "string"}},
        "knowledge_notes": {"type": "string"},
        # Why the run ended this way, when it matters to the pipeline (see runner.reclassify).
        # too_big: a quick change that needs a plan (core/quick.py).
        "cause": {"type": "string", "enum": [*("", "nothing_to_fix", "too_big"), *MISSING_CAUSES]},
    },
    "required": ["status", "summary", "files_changed", "next_steps", "knowledge_notes"],
}
KNOWLEDGE_NOTES_MAX_WORDS = 100
# Result `status` values that mean the run did its job (dev: done; review: approved or
# rejected — a rejection is a valid review; plan: planned).
SUCCESS_STATUSES = frozenset({"done", "approved", "rejected", "planned"})


class Outcome(StrEnum):
    SUCCEEDED = "succeeded"  # agent finished the task
    FAILED = "failed"  # agent reported failed/partial, or returned no valid result
    AGENT_BLOCKED = "agent_blocked"  # agent says it needs a human decision
    LIMIT = "limit"  # max turns / tool calls / budget reached
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    USAGE_LIMITED = "usage_limited"  # subscription usage limit hit
    PROVIDER_ERROR = "provider_error"  # CLI/API failure: retried with backoff
    BUDGET = "budget"  # the task's token budget ran out mid-run (RunRequest.max_tokens)


@dataclass
class RunRequest:
    model: str
    system_prompt: str
    prompt: str
    cwd: Path
    tools: list[str]
    max_turns: int
    max_tool_calls: int
    timeout_s: int
    max_output_tokens: int
    max_budget_usd: Decimal | None = None
    result_schema: dict[str, Any] = field(default_factory=lambda: TASK_RESULT_SCHEMA)
    system_prompt_mode: str = "replace"  # replace | append
    # Auto-approved tools/rules (None = all of `tools`); rules always denied; extra env vars.
    allowed_tools: list[str] | None = None
    disallowed_tools: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    # Stop the run once it has used this many tokens (the task's budget left); None = no cap.
    max_tokens: int | None = None


@dataclass
class Step:
    type: StepType
    tool_name: str | None = None
    input_excerpt: str | None = None
    output_excerpt: str | None = None
    # Cumulative token usage of the run so far (live display; final numbers come at the end).
    usage: "Usage | None" = None


CACHE_READ_DIVISOR = 10  # cache reads cost ~10% of uncached input


@dataclass
class Usage:
    input: int = 0  # uncached input
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def total(self) -> int:
        """What the daily token cap counts: all input (incl. cache) + output."""
        return self.input + self.output + self.cache_read + self.cache_write

    @property
    def effective(self) -> int:
        """What task budgets count: cache reads at 10% (what they cost), the rest in full."""
        return self.input + self.output + self.cache_write + self.cache_read // CACHE_READ_DIVISOR


@dataclass
class RateLimit:
    """Subscription usage reported by the provider (Claude Code `rate_limit_event`)."""

    status: str  # allowed | allowed_warning | rejected | ...
    limit_type: str | None = None
    resets_at: datetime | None = None
    five_hour_pct: float | None = None
    five_hour_resets_at: datetime | None = None
    seven_day_pct: float | None = None
    seven_day_resets_at: datetime | None = None


@dataclass
class RunResult:
    outcome: Outcome
    error: str | None = None
    result: dict[str, Any] | None = None
    usage: Usage = field(default_factory=Usage)
    cost_usd: Decimal = Decimal(0)
    cost_is_equivalent: bool = True
    num_turns: int = 0
    tool_calls: int = 0
    duration_ms: int | None = None
    session_id: str | None = None
    rate_limit: RateLimit | None = None
    # Tools / commands the CLI refused in this run (not available or not allowed).
    denials: list[str] = field(default_factory=list)


OnStep = Callable[[Step], Awaitable[None]]
ShouldCancel = Callable[[], Awaitable[bool]]


class Provider(Protocol):
    kind: ProviderKind

    async def run(self, req: RunRequest, on_step: OnStep, should_cancel: ShouldCancel) -> RunResult:
        """Execute one run. Must kill everything it started before returning."""
        ...
