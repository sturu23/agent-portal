import json

import pytest

from app.core.proc import CmdResult
from app.core.providers import cli_status as cs
from app.db.enums import AccountStatus


def test_parse_version():
    assert cs.parse_version("2.1.332 (Claude Code)") == "2.1.332"
    assert cs.parse_version("garbage") is None


@pytest.mark.parametrize(
    ("result", "logged_in", "error"),
    [
        (CmdResult(0, json.dumps({"authMethod": "claude.ai"}), ""), True, None),
        (CmdResult(1, json.dumps({"authMethod": "none"}), ""), False, None),
        (CmdResult(0, "not json", ""), True, None),
        (CmdResult(2, "", "boom"), False, "boom"),
        (CmdResult(-1, "", "", timed_out=True), False, "`claude auth status` timed out"),
    ],
)
def test_parse_auth(result, logged_in, error):
    ok, _, err = cs.parse_auth(result)
    assert ok is logged_in
    assert err == error


def test_parse_auth_keeps_only_safe_fields():
    raw = {
        "authMethod": "claude.ai",
        "email": "someone@example.com",
        "orgName": "x",
        "loginExpiresAt": "2027-01-01T00:00:00Z",
        "subscriptionType": "pro",
    }
    _, data, _ = cs.parse_auth(CmdResult(0, json.dumps(raw), ""))
    assert set(data) == {"authMethod", "loginExpiresAt", "subscriptionType"}


def _fake_run(responses: dict[str, CmdResult]):
    calls: list[list[str]] = []

    async def run(args, cwd=None, limit_s=15):
        calls.append(args)
        return responses[args[1]]

    return run, calls


async def test_not_installed(monkeypatch):
    monkeypatch.setattr(cs, "find_claude", lambda _: None)
    st = await cs.check_cli(None)
    assert st.installed is False
    assert st.status == AccountStatus.NOT_INSTALLED


async def test_installed_and_logged_in(monkeypatch):
    monkeypatch.setattr(cs, "find_claude", lambda _: "C:/bin/claude.exe")
    run, calls = _fake_run(
        {
            "--version": CmdResult(0, "2.1.332 (Claude Code)", ""),
            "auth": CmdResult(
                0, json.dumps({"authMethod": "claude.ai", "subscriptionType": "pro"}), ""
            ),
        }
    )
    monkeypatch.setattr(cs, "run_cmd", run)
    st = await cs.check_cli(None)
    assert (st.installed, st.logged_in, st.version, st.status) == (
        True,
        True,
        "2.1.332",
        AccountStatus.OK,
    )
    assert st.subscription_type == "pro"
    assert calls == [["C:/bin/claude.exe", "--version"], ["C:/bin/claude.exe", "auth", "status"]]


async def test_not_logged_in(monkeypatch):
    monkeypatch.setattr(cs, "find_claude", lambda _: "claude")
    run, _ = _fake_run(
        {
            "--version": CmdResult(0, "2.1.332", ""),
            "auth": CmdResult(1, json.dumps({"authMethod": "none"}), ""),
        }
    )
    monkeypatch.setattr(cs, "run_cmd", run)
    st = await cs.check_cli(None)
    assert st.status == AccountStatus.NOT_LOGGED_IN
    assert st.logged_in is False


async def test_auth_method_none_with_exit_zero_is_not_logged_in(monkeypatch):
    monkeypatch.setattr(cs, "find_claude", lambda _: "claude")
    run, _ = _fake_run(
        {
            "--version": CmdResult(0, "2.1.332", ""),
            "auth": CmdResult(0, json.dumps({"authMethod": "none"}), ""),
        }
    )
    monkeypatch.setattr(cs, "run_cmd", run)
    assert (await cs.check_cli(None)).status == AccountStatus.NOT_LOGGED_IN


async def test_version_failure_is_error(monkeypatch):
    monkeypatch.setattr(cs, "find_claude", lambda _: "claude")
    run, _ = _fake_run({"--version": CmdResult(1, "", "crashed")})
    monkeypatch.setattr(cs, "run_cmd", run)
    st = await cs.check_cli(None)
    assert st.status == AccountStatus.ERROR
    assert st.error == "crashed"


async def test_cache(monkeypatch):
    n = {"calls": 0}

    async def fake_check(_):
        n["calls"] += 1
        return cs.CliStatus(installed=False, status=AccountStatus.NOT_INSTALLED)

    monkeypatch.setattr(cs, "check_cli", fake_check)
    cache = cs.CachedCliStatus(ttl_s=60)
    await cache.get(None)
    await cache.get(None)
    assert n["calls"] == 1
    await cache.get(None, refresh=True)
    assert n["calls"] == 2


async def test_accounts_endpoint_keeps_the_usage_the_worker_stored(client, session, monkeypatch):
    from sqlalchemy import select

    from app.db.models import Account

    account = await session.scalar(select(Account).where(Account.provider == "claude_code"))
    account.meta = {"usage": {"seven_day_pct": 9.0}}
    await session.commit()

    async def fake_get(_bin, refresh=False):
        return cs.CliStatus(installed=True, version="2.1.332", status=AccountStatus.OK)

    monkeypatch.setattr(cs.cli_status_cache, "get", fake_get)
    await client.get("/api/accounts/claude-code")
    await session.refresh(account)
    assert account.meta["usage"] == {"seven_day_pct": 9.0}
    assert account.meta["version"] == "2.1.332"


async def test_accounts_endpoint_updates_account_row(client, monkeypatch):
    async def fake_get(_bin, refresh=False):
        return cs.CliStatus(
            installed=True,
            path="claude",
            version="2.1.332",
            logged_in=True,
            auth_method="claude.ai",
            status=AccountStatus.OK,
        )

    monkeypatch.setattr(cs.cli_status_cache, "get", fake_get)
    r = await client.get("/api/accounts/claude-code")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    accounts = (await client.get("/api/accounts")).json()
    cc = next(a for a in accounts if a["provider"] == "claude_code")
    assert cc["status"] == "ok" and cc["last_checked_at"] is not None


async def test_api_key_status_never_returns_key(client):
    r = await client.get("/api/accounts/api-key")
    assert set(r.json()) == {"configured"}
