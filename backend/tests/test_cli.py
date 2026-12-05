"""`portal` CLI: project from the current folder, live follow, status and log output."""

from pathlib import Path

import pytest

from app import cli


class FakeApi(cli.Api):
    def __init__(self, routes: dict[str, object]) -> None:
        super().__init__("http://test")
        self.routes = routes
        self.posted: list[tuple[str, object]] = []

    def get(self, path: str):
        value = self.routes[path]
        return value.pop(0) if isinstance(value, list) and path.startswith("/api/quick/") else value

    def post(self, path: str, body=None):
        self.posted.append((path, body))
        return self.routes[path]


def _q(stage: str, finished: bool = False, **kw) -> dict:
    return {
        "id": 7,
        "title": "Fix the button",
        "status": "done" if stage == "merged" else "in_progress",
        "stage": stage,
        "finished": finished,
        "elapsed_s": 42.0,
        "tokens": 210_000,
        "effective_tokens": 31_500,
        "last_step": None,
        "blocked_reason": None,
        "merged_sha": "abcdef1234567",
        "plan_id": None,
        "runs": [],
        **kw,
    }


PROJECTS = [
    {"id": 1, "slug": "shop", "name": "Shop", "repo_path": "C:/code/shop"},
    {"id": 2, "slug": "shop-api", "name": "Shop API", "repo_path": "C:/code/shop/api"},
]


def test_project_is_the_deepest_repo_containing_the_folder():
    assert cli.find_project(PROJECTS, Path("C:/code/shop/api/src"), None)["id"] == 2
    assert cli.find_project(PROJECTS, Path("C:/code/shop/web"), None)["id"] == 1
    assert cli.find_project(PROJECTS, Path("C:/code/other"), "shop-api")["id"] == 2
    with pytest.raises(cli.ApiError, match="not in a portal project"):
        cli.find_project(PROJECTS, Path("C:/code/shopping"), None)


def test_quick_change_follows_until_merged(monkeypatch, capsys):
    monkeypatch.chdir(Path(__file__).parent)
    here = {**PROJECTS[0], "repo_path": str(Path(__file__).parent.parent)}
    api = FakeApi(
        {
            "/api/projects": [here],
            "/api/worker": {"paused": True, "paused_reason": "my pause"},
            "/api/projects/1/quick": _q("queued"),
            "/api/quick/7": [
                _q("developing", last_step="Edit: app.py"),
                _q("checks"),
                _q("merged", finished=True),
            ],
        }
    )
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)

    assert cli.main(["fix", "the", "button"], api=api) == 0
    assert api.posted == [("/api/projects/1/quick", {"instruction": "fix the button"})]
    text = capsys.readouterr().out
    assert "Quick change #7 for Shop: Fix the button" in text
    assert "worker paused (my pause)" in text
    assert "developing" in text and "· Edit: app.py" in text and "checks" in text
    assert "#7 merged abcdef12 in 42s · 31.5k effective tokens (210.0k total)" in text


def test_log_and_status(capsys):
    run = {
        "id": 3,
        "kind": "dev",
        "model": "claude-sonnet-5-5",
        "status": "succeeded",
        "tokens": 120_000,
        "duration_ms": 61_000,
        "num_turns": 7,
    }
    api = FakeApi(
        {
            "/api/quick/7": [_q("merged", finished=True, runs=[run])],
            "/api/events?task_id=7&limit=40": [
                {"ts": "2026-12-06T10:00:05Z", "message": "Merged"},
                {"ts": "2026-12-06T10:00:01Z", "message": "started"},
            ],
            "/api/runs/3": {
                "id": 3,
                "steps": [
                    {"type": "tool_use", "tool_name": "Edit", "input_excerpt": "app.py"},
                    {"type": "text", "output_excerpt": "Done."},
                ],
            },
            "/api/worker": {
                "paused": False,
                "tokens_today": 500_000,
                "today_allowance": 1_500_000,
                "running": [],
            },
            "/api/projects": PROJECTS,
            "/api/quick?limit=8": [_q("merged", finished=True)],
        }
    )
    assert cli.main(["log", "#7"], api=api) == 0
    text = capsys.readouterr().out
    assert "run #3     dev      sonnet  succeeded   120.0k tok    7 rounds  1m 01s" in text
    assert text.index("started") < text.index("Merged")
    assert "Edit: app.py" in text and "text: Done." in text

    assert cli.main(["status"], api=api) == 0
    text = capsys.readouterr().out
    assert "Worker running · today 500.0k of 1.50M tokens" in text
    assert "#7     merged" in text


def test_formatting():
    assert cli.model("claude-haiku-5-5") == "haiku"
    assert cli.duration(125) == "2m 05s" and cli.tokens(999) == "999"
