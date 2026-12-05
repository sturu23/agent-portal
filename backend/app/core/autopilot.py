"""Autopilot (global `autopilot.enabled`, on by default): the team works without asking me.

With autopilot on, plan / merge / cost approvals are off unless a project explicitly turns a
gate on, Opus over its daily budget drops to Sonnet (or runs anyway if Sonnet isn't allowed),
and the CTO's goal decisions are final. Only two things still ask me:
- a CTO triage that escalates a blocked task (`triage._escalate`),
- a goal that reached `goals.max_goal_rounds` (`goals._needs_input(..., limit=True)`).
New projects start with plan, merge and cost approvals off (`NEW_PROJECT_APPROVALS`).
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings_store import get_setting

NEW_PROJECT_APPROVALS = {"approve_plan": False, "approve_merge": False, "cost_threshold_tokens": 0}
GATES = ("approve_plan", "approve_merge")


async def enabled(session: AsyncSession) -> bool:
    return bool((await get_setting(session, "autopilot")).get("enabled", True))


def effective_approvals(
    project_config: dict[str, Any], global_approvals: dict[str, Any], autopilot_on: bool
) -> dict[str, Any]:
    """Which gates apply to a project: its own explicit choice, else autopilot (off), else
    the global `approvals` setting."""
    proj = project_config.get("approvals") or {}
    out: dict[str, Any] = {}
    for gate in GATES:
        if gate in proj:
            out[gate] = bool(proj[gate])
        else:
            out[gate] = False if autopilot_on else bool(global_approvals.get(gate, True))
    if "cost_threshold_tokens" in proj:
        threshold = proj["cost_threshold_tokens"]
    else:
        threshold = None if autopilot_on else global_approvals.get("cost_threshold_tokens")
    out["cost_threshold_tokens"] = int(threshold) if threshold else None
    return out


def is_on(effective: dict[str, Any], autopilot_on: bool) -> bool:
    """The project runs on autopilot: autopilot is on and none of its gates ask me."""
    return (
        autopilot_on
        and not any(effective[g] for g in GATES)
        and not effective["cost_threshold_tokens"]
    )


async def project_state(session: AsyncSession, project_config: dict[str, Any]) -> tuple[dict, bool]:
    on = await enabled(session)
    eff = effective_approvals(project_config, await get_setting(session, "approvals"), on)
    return eff, is_on(eff, on)
