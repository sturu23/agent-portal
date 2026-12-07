"""Runtime settings (DB `settings` table) merged over seed defaults.

Seeding only inserts missing top-level keys, so sub-keys added in later versions are
filled in from DEFAULT_SETTINGS here.
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core import dev_tools
from app.core.errors import Invalid
from app.db.models import Setting
from app.seed.data import DEFAULT_SETTINGS


async def get_setting(session: AsyncSession, key: str) -> dict[str, Any]:
    default = DEFAULT_SETTINGS.get(key, {})
    row = await session.get(Setting, key)
    stored = row.value if row is not None and isinstance(row.value, dict) else {}
    return {**default, **stored} if isinstance(default, dict) else stored


async def set_setting(session: AsyncSession, key: str, value: dict[str, Any]) -> None:
    """Write a setting (caller emits the event and commits)."""
    row = await session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value


def validate_setting(key: str, value: Any) -> None:
    """Checks for settings the worker relies on. Raises Invalid with a readable message."""
    if key == "usage_limits":
        for k in ("pause_at_five_hour_pct", "pause_at_seven_day_pct"):
            v = value.get(k)
            if v is not None and (not isinstance(v, int | float) or not 1 <= v <= 100):
                raise Invalid(f"usage_limits.{k} must be a number from 1 to 100 (or null = off)")
    if key == "provider" and value.get("system_prompt_mode", "replace") not in (
        "replace",
        "append",
    ):
        raise Invalid('provider.system_prompt_mode must be "replace" or "append"')
    if key == "dev_commands":
        dev_tools.validate(value)
    if key == "smoke":
        for k in ("startup_timeout_s", "probe_timeout_s", "max_probes"):
            v = value.get(k, 1)
            if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 600:
                raise Invalid(f"smoke.{k} must be an integer from 1 to 600")
    if key == "goals":
        for k in ("max_goal_rounds", "max_follow_up_tasks"):
            v = value.get(k, 1)
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 20:
                raise Invalid(f"goals.{k} must be an integer from 0 to 20")
    if key == "autopilot" and not isinstance(value.get("enabled", True), bool):
        raise Invalid("autopilot.enabled must be true or false")
    if key == "initiative":
        if not isinstance(value.get("enabled", False), bool):
            raise Invalid("initiative.enabled must be true or false")
        if not isinstance(value.get("always", False), bool):
            raise Invalid("initiative.always must be true or false")
        for k, lo, hi in (
            ("max_weekly_pct", 1, 100),
            ("max_per_day", 1, 24),
            ("max_tasks", 1, 10),
            ("max_unseen_demos", 1, 20),
        ):
            v = value.get(k, lo)
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise Invalid(f"initiative.{k} must be an integer from {lo} to {hi}")
    if key == "demos":
        for k, lo, hi in (
            ("max_screenshots", 0, 20),
            ("summary_max_words", 20, 400),
            ("preview_minutes", 1, 240),
        ):
            v = value.get(k, lo)
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise Invalid(f"demos.{k} must be an integer from {lo} to {hi}")
    if key == "pacing":
        for k in ("night_start_hour", "night_end_hour"):
            v = value.get(k, 0)
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 23:
                raise Invalid(f"pacing.{k} must be an hour from 0 to 23")
        for k, hi in (("night_weight", 10), ("min_weekly_pct", 100)):
            v = value.get(k, 1)
            if not isinstance(v, int | float) or isinstance(v, bool) or not 0 <= v <= hi:
                raise Invalid(f"pacing.{k} must be a number from 0 to {hi}")
    if key == "api_fallback":
        v = value.get("daily_usd_cap", 0)
        if not isinstance(v, int | float) or isinstance(v, bool) or v < 0:
            raise Invalid("api_fallback.daily_usd_cap must be a number ≥ 0")
    if key == "router":
        v = value.get("helper_max_output_tokens", 2000)
        if not isinstance(v, int) or isinstance(v, bool) or not 256 <= v <= 64000:
            raise Invalid("router.helper_max_output_tokens must be an integer from 256 to 64000")
    if key == "pipeline":
        v = value.get("max_runs_per_task", 3)
        if not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 20:
            raise Invalid("pipeline.max_runs_per_task must be an integer from 1 to 20")
    if key == "pipeline" and value.get("task_token_budget") is not None:
        table = value["task_token_budget"]
        ok = isinstance(table, dict) and all(
            k in {"1", "2", "3", "4", "5"} and isinstance(v, int) and not isinstance(v, bool)
            and v >= 10_000
            for k, v in table.items()
        )  # fmt: skip
        if not ok:
            raise Invalid(
                'pipeline.task_token_budget must map complexity "1"-"5" to tokens ≥ 10000 '
                "(or be null = no budget)"
            )
    if key == "workers":
        n = value.get("max_parallel_runs", 1)
        if not isinstance(n, int) or n < 1:
            raise Invalid("workers.max_parallel_runs must be an integer ≥ 1")
        q = value.get("quick_slots", 1)
        if not isinstance(q, int) or not 0 <= q <= 4:
            raise Invalid("workers.quick_slots must be an integer from 0 to 4")


async def effective_budgets(session: AsyncSession) -> dict[str, int]:
    """Budgets after applying .env defaults where Settings leave them null."""
    env = get_settings()
    value = await get_setting(session, "budgets")
    return {
        "daily_token_budget": value.get("daily_token_budget") or env.daily_token_budget,
        "daily_opus_token_budget": value.get("daily_opus_token_budget")
        or env.daily_opus_token_budget,
    }
