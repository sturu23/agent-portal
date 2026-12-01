"""Model router rules, escalation, Opus budget and token estimates (spec 4)."""

from app.core import router
from app.core.router import HAIKU, OPUS, SONNET
from app.seed.data import DEFAULT_SETTINGS

CFG = DEFAULT_SETTINGS["router"]
ALL = [HAIKU, SONNET, OPUS]


def choose(**kw):
    args = {
        "override": None,
        "complexity": 3,
        "risk": "medium",
        "fail_counts": {},
        "agent_default": SONNET,
        "allowed": ALL,
        "cfg": CFG,
        "opus_used": 0,
        "opus_budget": 100,
        "opus_approved": False,
    }
    return router.choose(**{**args, **kw})


def test_rules_map_complexity_and_risk():
    assert choose(complexity=1, risk="low").model == HAIKU
    assert choose(complexity=2, risk="medium").model == SONNET  # medium risk -> sonnet
    assert choose(complexity=4, risk="low").model == SONNET
    assert choose(complexity=5, risk="low").model == OPUS
    assert choose(complexity=2, risk="high").model == OPUS
    c = choose(complexity=1, risk="low")
    assert c.reason == "complexity 1, low risk → rule 'small/low-risk'"


def test_override_wins_and_unscored_uses_agent_default():
    assert choose(override=HAIKU, complexity=5, risk="high") == router.Choice(
        HAIKU, "manual override"
    )
    c = choose(complexity=None, risk=None, agent_default=HAIKU)
    assert (c.model, c.reason) == (HAIKU, "agent default (not scored)")


def test_disallowed_model_moves_up():
    assert choose(complexity=1, risk="low", allowed=[SONNET, OPUS]).model == SONNET


def test_escalation_after_two_failures_then_blocked():
    assert choose(complexity=1, risk="low", fail_counts={HAIKU: 1}).model == HAIKU
    c = choose(complexity=1, risk="low", fail_counts={HAIKU: 2})
    assert c.model == SONNET and c.reason.startswith("escalated")
    assert choose(complexity=1, risk="low", fail_counts={HAIKU: 2, SONNET: 2}).model == OPUS
    c = choose(fail_counts={SONNET: 2, OPUS: 2})
    assert c.blocked and "no model left" in c.blocked
    assert router.after_failure({HAIKU: 1}, HAIKU) == {HAIKU: 2}


def test_opus_budget_gate_or_downgrade():
    c = choose(complexity=5, opus_used=100)
    assert c.model == OPUS and c.gate == "opus"
    assert choose(complexity=5, opus_used=100, opus_approved=True).gate is None
    c = choose(complexity=5, opus_used=100, cfg={**CFG, "opus_over_budget_action": "sonnet"})
    assert c.model == SONNET and c.gate is None and "budget" in c.reason
    # escalation into Opus is gated too
    assert choose(fail_counts={SONNET: 2}, opus_used=100).gate == "opus"


def test_estimates():
    assert router.estimate_tokens(None, []) == router.UNKNOWN_ESTIMATE
    assert router.estimate_tokens(5, []) == 180_000
    assert router.estimate_tokens(5, [10, 20]) == 180_000  # too little history
    assert router.estimate_tokens(5, [10, 20, 30]) == 20
