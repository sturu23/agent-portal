import json
import os
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest

from app.core.providers.base import Outcome, RunRequest, Step
from app.core.providers.claude_code import (
    ClaudeCodeProvider,
    StreamParser,
    build_args,
    cli_env,
    normalize_path,
    trim_words,
)
from app.db.enums import StepType

FIX = Path(__file__).parent / "fixtures"
CLI = FIX / "claude_cli"
CWD = "C:\\work\\task"


def parse(name: str, exit_code: int = 0) -> tuple[StreamParser, list[Step], object]:
    p = StreamParser(CWD)
    steps = []
    for line in (CLI / name).read_text(encoding="utf-8").splitlines():
        steps += p.feed(line)
    return p, steps, p.finish(exit_code)


def req(tmp_path: Path, **kw) -> RunRequest:
    base = dict(
        model="claude-haiku-5-5",
        system_prompt="You are a dev.",
        prompt="Task #1: fix add()",
        cwd=tmp_path,
        tools=["Read", "Edit"],
        max_turns=20,
        max_tool_calls=60,
        timeout_s=60,
        max_output_tokens=4000,
    )
    return RunRequest(**{**base, **kw})


# --- parsing recorded CLI output -------------------------------------------------------


def test_refused_tools_are_recorded():
    # The recorded run tried Bash, which was not in --tools: "No such tool available".
    _, _, r = parse("dev_success_append_bash_refused.jsonl")
    assert r.denials and "No such tool available: Bash" in r.denials[0]
    _, _, ok = parse("dev_success.jsonl")
    assert ok.denials == []

    p = StreamParser(CWD)
    final = {"type": "result", "subtype": "success", "is_error": False, "result": "{}",
             "permission_denials": [{"tool_name": "Bash", "tool_input": {"command": "uvicorn"}}]}  # fmt: skip
    p.feed(json.dumps(final))
    assert p.finish(0).denials == ['Bash: {"command": "uvicorn"}']


def test_success_fixture():
    p, steps, r = parse("dev_success.jsonl")
    assert r.outcome == Outcome.SUCCEEDED
    assert (r.usage.input, r.usage.output, r.usage.cache_read, r.usage.cache_write) == (
        1227,
        852,
        18203,
        1356,
    )
    assert r.usage.total == 1227 + 852 + 18203 + 1356
    assert r.cost_usd == Decimal("0.00100193")
    assert r.num_turns == 4  # rounds (API messages), not the CLI's per-block count
    assert r.tool_calls == 3  # Glob, Read, Edit (StructuredOutput is protocol, not work)
    assert r.result["files_changed"] == ["calc.py"]
    assert r.result["knowledge_notes"]
    assert r.rate_limit.five_hour_pct == 48.0 and r.rate_limit.seven_day_pct == 73.0
    assert r.rate_limit.seven_day_resets_at is not None
    kinds = [s.type for s in steps]
    assert kinds[0] == StepType.SYSTEM
    assert [s.tool_name for s in steps if s.type == StepType.TOOL_USE] == [
        "Glob",
        "Read",
        "Edit",
        "StructuredOutput",
    ]
    assert StepType.TOOL_RESULT in kinds


def test_refused_tool_is_traced_as_error_result():
    _, steps, r = parse("dev_success_append_bash_refused.jsonl")
    assert r.outcome == Outcome.SUCCEEDED
    bash = [s for s in steps if s.tool_name == "Bash"]
    assert bash
    assert any(
        s.output_excerpt.startswith("ERROR:") for s in steps if s.type == StepType.TOOL_RESULT
    )


def test_max_turns_fixture():
    _, _, r = parse("error_max_turns.jsonl", exit_code=1)
    assert r.outcome == Outcome.LIMIT and "turns" in r.error
    assert r.usage.total > 0  # tokens of failed runs still count (waste metric)


def test_max_budget_fixture_uses_model_usage_not_top_level_usage():
    _, _, r = parse("error_max_budget.jsonl", exit_code=1)
    assert r.outcome == Outcome.LIMIT and "budget" in r.error
    assert r.usage.input == 1221  # top-level `usage` is all zeros in this fixture


def _result_line(**overrides) -> str:
    obj = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 1,
        "total_cost_usd": 0.001,
        "modelUsage": {},
        "structured_output": {
            "status": "done",
            "summary": "s",
            "files_changed": [],
            "next_steps": [],
            "knowledge_notes": "n",
        },
    }
    obj.update(overrides)
    return json.dumps(obj)


@pytest.mark.parametrize(
    ("status", "outcome"),
    [("blocked", Outcome.AGENT_BLOCKED), ("partial", Outcome.FAILED), ("failed", Outcome.FAILED)],
)
def test_agent_reported_status(status, outcome):
    p = StreamParser(CWD)
    so = {"status": status, "summary": "why", "files_changed": [], "next_steps": [],
          "knowledge_notes": ""}  # fmt: skip
    p.feed(_result_line(structured_output=so))
    assert p.finish(0).outcome == outcome


def test_no_structured_result_is_failed():
    p = StreamParser(CWD)
    p.feed(_result_line(structured_output=None, result="I fixed it!"))
    r = p.finish(0)
    assert r.outcome == Outcome.FAILED and "structured" in r.error


def test_usage_limit_detected():
    p = StreamParser(CWD)
    p.feed(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}))
    p.feed(_result_line(subtype="error_during_execution", is_error=True, errors=["boom"]))
    assert p.finish(1).outcome == Outcome.USAGE_LIMITED

    p = StreamParser(CWD)
    p.feed(_result_line(subtype="error_during_execution", is_error=True, errors=["boom"]))
    assert p.finish(1).outcome == Outcome.PROVIDER_ERROR


def test_no_result_is_provider_error():
    p = StreamParser(CWD)
    p.feed("not json")
    r = p.finish(2, "crash")
    assert r.outcome == Outcome.PROVIDER_ERROR and "crash" in r.error


def test_helpers():
    assert normalize_path("C:\\work\\task\\src\\a.py", CWD) == "src/a.py"
    assert normalize_path("src\\a.py", CWD) == "src/a.py"
    assert trim_words("one two three", 2) == "one two …"
    p = StreamParser(CWD)
    long_notes = " ".join(["word"] * 150)
    so = {"status": "done", "summary": "s", "files_changed": [], "next_steps": [],
          "knowledge_notes": long_notes}  # fmt: skip
    p.feed(_result_line(structured_output=so))
    assert len(p.finish(0).result["knowledge_notes"].split()) == 101  # 100 words + "…"


# --- CLI arguments ---------------------------------------------------------------------


def test_build_args_replace_and_append(tmp_path):
    args = build_args(req(tmp_path, max_budget_usd=Decimal("1.5")), ["claude"])
    assert args[:2] == ["claude", "-p"]
    i = args.index("--system-prompt")
    assert args[i + 1] == "You are a dev."
    assert "--append-system-prompt" not in args
    assert args[args.index("--max-budget-usd") + 1] == "1.5000"
    assert args[args.index("--max-turns") + 1] == "20"
    assert args[args.index("--tools") + 1] == "Read,Edit"
    assert args[args.index("--permission-prompts") + 1] == "none"
    assert "--bare" not in args  # would skip the subscription login
    schema = json.loads(args[args.index("--json-schema") + 1])
    assert "knowledge_notes" in schema["required"]

    assert args[args.index("--allowedTools") + 1] == "Read,Edit"
    assert "--disallowedTools" not in args

    args = build_args(req(tmp_path, system_prompt_mode="append"), ["claude"])
    assert "--system-prompt" not in args
    assert "--exclude-dynamic-system-prompt-sections" in args
    assert "--max-budget-usd" not in args


# --- running a (fake) CLI process ------------------------------------------------------


@pytest.fixture
def fake_cli(monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_ARGS_OUT", str(tmp_path / "args.json"))
    monkeypatch.setenv("FAKE_STDIN_OUT", str(tmp_path / "stdin.txt"))
    return ClaudeCodeProvider([sys.executable, str(FIX / "fake_claude.py")])


async def _never() -> bool:
    return False


async def test_run_streams_steps_and_passes_prompt_on_stdin(fake_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_FIXTURE", str(CLI / "dev_success.jsonl"))
    steps: list[Step] = []

    async def on_step(s: Step) -> None:
        steps.append(s)

    r = await fake_cli.run(req(tmp_path), on_step, _never)
    assert r.outcome == Outcome.SUCCEEDED
    assert len(steps) >= 8
    assert (tmp_path / "stdin.txt").read_text(encoding="utf-8") == "Task #1: fix add()"
    sent = json.loads((tmp_path / "args.json").read_text(encoding="utf-8"))
    assert sent[sent.index("--model") + 1] == "claude-haiku-5-5"


async def test_watchdog_stops_runaway_tool_calls(fake_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_TOOL_SPAM", "50")
    monkeypatch.setenv("FAKE_HANG", "1")
    r = await fake_cli.run(req(tmp_path, max_tool_calls=5), _async_noop, _never)
    assert r.outcome == Outcome.LIMIT and "tool calls" in r.error
    assert r.tool_calls == 6


async def test_timeout_kills_the_process(fake_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_HANG", "1")
    t0 = time.monotonic()
    r = await fake_cli.run(req(tmp_path, timeout_s=1), _async_noop, _never)
    assert r.outcome == Outcome.TIMEOUT
    assert time.monotonic() - t0 < 15


async def test_cancel_kills_the_process(fake_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_HANG", "1")
    calls = 0

    async def cancel_on_second_check() -> bool:
        nonlocal calls
        calls += 1
        return calls >= 2

    r = await fake_cli.run(req(tmp_path), _async_noop, cancel_on_second_check)
    assert r.outcome == Outcome.CANCELLED


async def test_missing_binary_is_provider_error(tmp_path):
    provider = ClaudeCodeProvider([str(tmp_path / "no-such-claude.exe")])
    r = await provider.run(req(tmp_path), _async_noop, _never)
    assert r.outcome == Outcome.PROVIDER_ERROR


async def _async_noop(_: Step) -> None:
    return None


def test_build_args_limits_bash_to_rules(tmp_path):
    r = req(
        tmp_path,
        tools=["Read", "Bash"],
        allowed_tools=["Read", "Bash(pytest)", "Bash(pytest *)"],
        disallowed_tools=["Edit(.claude/**)"],
    )
    args = build_args(r, ["claude"])
    assert args[args.index("--tools") + 1] == "Read,Bash"
    assert args[args.index("--allowedTools") + 1] == "Read,Bash(pytest),Bash(pytest *)"
    assert args[args.index("--disallowedTools") + 1] == "Edit(.claude/**)"


async def test_run_passes_extra_env_to_the_cli(fake_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_FIXTURE", str(CLI / "dev_success.jsonl"))
    monkeypatch.setenv("FAKE_ENV_OUT", str(tmp_path / "env.json"))

    async def on_step(s: Step) -> None:
        pass

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "parent-session")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-stray")
    env = {"VIRTUAL_ENV": str(tmp_path / "venv"), "PATH": "venv-bin" + os.pathsep + "rest"}
    r = await fake_cli.run(req(tmp_path, env=env), on_step, _never)
    assert r.outcome == Outcome.SUCCEEDED
    sent = json.loads((tmp_path / "env.json").read_text(encoding="utf-8"))
    assert sent["VIRTUAL_ENV"] == env["VIRTUAL_ENV"]
    assert sent["PATH"].startswith("venv-bin")
    assert sent["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4000"
    assert not {"CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "ANTHROPIC_API_KEY"} & set(sent)
    assert sent["FAKE_FIXTURE"]  # other inherited variables are kept


async def test_output_token_limit_is_retried_once_with_double_the_room(
    fake_cli, monkeypatch, tmp_path
):
    monkeypatch.setenv("FAKE_FIXTURE", str(CLI / "dev_success.jsonl"))
    monkeypatch.setenv("FAKE_TOKENS_LOG", str(tmp_path / "tokens.txt"))
    monkeypatch.setenv("FAKE_MIN_OUTPUT_TOKENS", "8000")
    steps: list[Step] = []

    async def on_step(s: Step) -> None:
        steps.append(s)

    r = await fake_cli.run(req(tmp_path, max_output_tokens=4000), on_step, _never)
    assert r.outcome == Outcome.SUCCEEDED
    assert (tmp_path / "tokens.txt").read_text().split() == ["4000", "8000"]
    assert any("retrying with 8000" in (s.output_excerpt or "") for s in steps)
    assert r.usage.output >= 4000  # the failed attempt's tokens count too


async def test_output_token_limit_fails_after_one_retry_and_caps_at_16000(
    fake_cli, monkeypatch, tmp_path
):
    monkeypatch.setenv("FAKE_TOKENS_LOG", str(tmp_path / "tokens.txt"))
    monkeypatch.setenv("FAKE_MIN_OUTPUT_TOKENS", "64000")
    r = await fake_cli.run(req(tmp_path, max_output_tokens=10000), _async_noop, _never)
    assert r.outcome == Outcome.PROVIDER_ERROR and "16000 output token maximum" in r.error
    assert (tmp_path / "tokens.txt").read_text().split() == ["10000", "16000"]

    (tmp_path / "tokens.txt").unlink()
    r = await fake_cli.run(req(tmp_path, max_output_tokens=16000), _async_noop, _never)
    assert r.outcome == Outcome.PROVIDER_ERROR  # already at the maximum: no retry
    assert (tmp_path / "tokens.txt").read_text().split() == ["16000"]


def test_cli_env_strips_inherited_claude_and_anthropic_vars(tmp_path):
    base = {
        "PATH": "p",
        "SystemRoot": "C:\Windows",
        "CLAUDECODE": "1",
        "CLAUDE_CODE_ENTRYPOINT": "sdk",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "99999",
        "claude_config_dir": "x",  # Windows env names are case-insensitive
        "ANTHROPIC_API_KEY": "sk-stray",
        "ANTHROPIC_BASE_URL": "http://proxy",
    }
    env = cli_env(req(tmp_path, env={"ANTHROPIC_API_KEY": "sk-chosen"}), base)
    assert env == {
        "PATH": "p",
        "SystemRoot": "C:\Windows",
        "ANTHROPIC_API_KEY": "sk-chosen",  # set on purpose by the provider's caller
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "4000",
    }


def test_turns_are_rounds_not_parallel_tool_calls():
    p = StreamParser("C:/w")
    for i in range(3):  # one API message with 3 parallel tool calls, split into 3 events
        block = {"type": "tool_use", "name": "Read", "input": {"file_path": f"f{i}"}}
        p.feed(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [block]}}))
    text = {"type": "text", "text": "done"}
    p.feed(json.dumps({"type": "assistant", "message": {"id": "m2", "content": [text]}}))
    p.feed(json.dumps({"type": "result", "subtype": "success", "num_turns": 4, "result": "",
                       "structured_output": {"status": "done", "summary": "ok"}}))  # fmt: skip
    assert p.finish(0).num_turns == 2 and p.tool_calls == 3


async def test_task_budget_stops_the_run_and_keeps_its_usage(fake_cli, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_FIXTURE", str(CLI / "dev_success.jsonl"))
    monkeypatch.setenv("FAKE_HANG", "1")
    r = await fake_cli.run(req(tmp_path, max_tokens=200), _async_noop, _never)
    assert r.outcome == Outcome.BUDGET and "effective tokens (task budget left: 0k)" in r.error
    assert r.usage.effective > 200 and r.num_turns >= 1  # counted from the messages so far


def test_effective_tokens_count_cache_reads_at_ten_percent():
    from app.core.providers.base import Usage

    u = Usage(input=100, output=50, cache_read=10_000, cache_write=200)
    assert u.effective == 100 + 50 + 200 + 1000 and u.total == 10_350


async def test_usd_budget_only_for_api_billed_runs(fake_cli, monkeypatch, tmp_path):
    """On the subscription the flag only put a misleading "USD budget" line in the context."""
    monkeypatch.setenv("FAKE_FIXTURE", str(CLI / "dev_success.jsonl"))
    await fake_cli.run(req(tmp_path, max_budget_usd=Decimal("2")), _async_noop, _never)
    sent = json.loads((tmp_path / "args.json").read_text(encoding="utf-8"))
    assert "--max-budget-usd" not in sent

    api = ClaudeCodeProvider([sys.executable, str(FIX / "fake_claude.py")], api_key="sk-test")
    await api.run(req(tmp_path, max_budget_usd=Decimal("2")), _async_noop, _never)
    sent = json.loads((tmp_path / "args.json").read_text(encoding="utf-8"))
    assert sent[sent.index("--max-budget-usd") + 1] == "2.0000"
