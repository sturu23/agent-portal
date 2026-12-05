"""Model router: which model runs a task, and why (spec 4 "Model router").

Priority: manual override > escalation > rules (complexity × risk) > agent default.
Pure functions over plain data, so the rules are easy to test; the worker supplies
today's Opus usage and the approval state.
"""

from dataclasses import dataclass
from typing import Any

from app.db.enums import MODELS

HAIKU, SONNET, OPUS = MODELS

# Fallback token estimates per complexity (until there is run history to average).
DEFAULT_ESTIMATES = {1: 15_000, 2: 30_000, 3: 60_000, 4: 100_000, 5: 180_000}
UNKNOWN_ESTIMATE = 60_000
MIN_HISTORY = 3

CLASSIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done"]},
        "complexity": {"type": "integer", "minimum": 1, "maximum": 5},
        "risk": {"type": "string", "enum": ["low", "medium", "high"]},
        "reason": {"type": "string"},
    },
    "required": ["status", "complexity", "risk", "reason"],
}
CLASSIFY_SYSTEM = (
    "You rate software tasks. complexity 1-5 (1 = rename/config/docs, 3 = normal feature, "
    "5 = architecture/large refactor/hard bug). risk low|medium|high (high = auth, data loss, "
    "security, money). reason: one short line. Return JSON only."
)


@dataclass(frozen=True)
class Choice:
    model: str
    reason: str
    gate: str | None = None  # "opus": Opus over budget, waits for my approval
    blocked: str | None = None  # no model left (escalation chain exhausted)


def rule_model(complexity: int, risk: str, rules: list[dict[str, Any]]) -> tuple[str, str] | None:
    """First rule whose max_complexity and risk list match. Returns (model, rule name)."""
    for r in rules:
        if complexity <= int(r.get("max_complexity", 5)) and risk in r.get("risk", ()):
            return r["model"], str(r.get("name") or r["model"])
    return None


def _chain(cfg: dict[str, Any]) -> list[str]:
    return list((cfg.get("escalation") or {}).get("chain") or [HAIKU, SONNET, OPUS])


def _fails_before(cfg: dict[str, Any]) -> int:
    return int((cfg.get("escalation") or {}).get("fails_before_escalate") or 2)


def next_model(model: str, chain: list[str], allowed: list[str]) -> str | None:
    """The next allowed model above `model` in the escalation chain."""
    if model not in chain:
        return None
    for m in chain[chain.index(model) + 1 :]:
        if m in allowed:
            return m
    return None


def choose(
    *,
    override: str | None,
    complexity: int | None,
    risk: str | None,
    fail_counts: dict[str, int],
    agent_default: str,
    allowed: list[str],
    cfg: dict[str, Any],
    opus_used: int,
    opus_budget: int,
    opus_approved: bool,
) -> Choice:
    if override:
        return Choice(override, "manual override")

    if complexity is not None and risk is not None:
        hit = rule_model(complexity, risk, cfg.get("rules") or [])
        if hit is not None:
            model, reason = hit[0], f"complexity {complexity}, {risk} risk → rule '{hit[1]}'"
        else:
            model, reason = agent_default, f"no rule for complexity {complexity}/{risk}"
    else:
        model, reason = agent_default, "agent default (not scored)"

    if model not in allowed:
        up = next_model(model, _chain(cfg), allowed)
        model, reason = (up or agent_default), f"{reason}; {model} not allowed for this agent"

    # Escalation: N failures on a model move the task one step up the chain.
    chain, limit = _chain(cfg), _fails_before(cfg)
    while int(fail_counts.get(model, 0)) >= limit:
        up = next_model(model, chain, allowed)
        if up is None:
            return Choice(model, reason, blocked=f"failed {limit}× on {model}, no model left")
        reason = f"escalated: {fail_counts[model]} code-quality failures on {model}"
        model = up

    if model == OPUS and opus_used >= opus_budget and not opus_approved:
        action = cfg.get("opus_over_budget_action") or "approval"
        if action == "sonnet" and SONNET in allowed:
            return Choice(SONNET, f"{reason}; Opus daily budget reached → Sonnet")
        return Choice(model, f"{reason}; Opus daily budget reached", gate="opus")
    return Choice(model, reason)


def after_failure(fail_counts: dict[str, int], model: str) -> dict[str, int]:
    """New fail counts after a failed run on `model` (the task re-runs; `choose` escalates)."""
    return {**fail_counts, model: int(fail_counts.get(model, 0)) + 1}


def estimate_tokens(complexity: int | None, history: list[int]) -> int:
    """Average of recent successful runs at this complexity, else the fallback table."""
    if len(history) >= MIN_HISTORY:
        return sum(history) // len(history)
    if complexity is None:
        return UNKNOWN_ESTIMATE
    return DEFAULT_ESTIMATES.get(complexity, UNKNOWN_ESTIMATE)


def classify_prompt(title: str, description: str) -> str:
    return f"Task: {title}\n\n{description.strip()[:1500] or '(no description)'}"
