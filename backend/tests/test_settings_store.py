from app.config import get_settings
from app.core.settings_store import effective_budgets, get_setting
from app.db.models import Setting


async def test_get_setting_fills_new_subkeys_from_defaults(session):
    # A row written by an older version, without paused_until.
    row = await session.get(Setting, "workers")
    row.value = {"paused": True, "paused_reason": "manual", "max_parallel_runs": 1}
    await session.commit()

    value = await get_setting(session, "workers")
    assert value["paused"] is True  # stored value wins
    assert value["paused_until"] is None  # filled from defaults


async def test_new_phase2_settings_are_seeded(session):
    assert (await get_setting(session, "provider"))["system_prompt_mode"] == "replace"
    limits = await get_setting(session, "usage_limits")
    assert limits == {"pause_at_five_hour_pct": 90, "pause_at_seven_day_pct": 85}


async def test_effective_budget_falls_back_to_env_then_override(session):
    assert (await effective_budgets(session))["daily_token_budget"] == (
        get_settings().daily_token_budget
    )
    row = await session.get(Setting, "budgets")
    row.value = {**row.value, "daily_token_budget": 5000}
    await session.commit()
    assert (await effective_budgets(session))["daily_token_budget"] == 5000


def test_default_daily_token_cap_is_low():
    from app.config import Settings

    assert Settings.model_fields["daily_token_budget"].default == 150_000
