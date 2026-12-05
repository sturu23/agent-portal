import pytest

from app.core import dev_tools
from app.core.context import build_task_prompt
from app.core.errors import Invalid
from app.db.models import Project, Task
from app.seed.data import DEFAULT_SETTINGS

CFG = {
    "enabled": True,
    "agents": ["backend_dev"],
    "prefix": ["pytest", "npm run lint"],
    "exact": ["pip install -r requirements.txt"],
}


def test_rules_allow_arguments_only_for_prefix_commands():
    assert dev_tools.rules(CFG) == [
        "Bash(pytest)",
        "Bash(pytest *)",
        "Bash(npm run lint)",
        "Bash(npm run lint *)",
        "Bash(pip install -r requirements.txt)",
    ]


def test_developer_gets_bash_limited_to_the_rules():
    dt = dev_tools.for_agent("backend_dev", ["Read", "Edit"], CFG)
    assert dt.tools == ["Read", "Edit", "Bash"]
    assert dt.allowed == ["Read", "Edit", *dev_tools.rules(CFG)]
    assert "Bash" not in dt.allowed  # bare Bash would allow every command
    assert dt.disallowed == list(dev_tools.DENY_RULES)
    assert dt.commands == ["pytest", "npm run lint", "pip install -r requirements.txt"]


@pytest.mark.parametrize(
    ("key", "cfg"),
    [("reviewer", CFG), ("backend_dev", {**CFG, "enabled": False})],
)
def test_no_commands_for_other_agents_or_when_off(key, cfg):
    dt = dev_tools.for_agent(key, ["Read"], cfg)
    assert dt.tools == dt.allowed == ["Read"] and dt.commands == [] and dt.disallowed == []


def test_bare_bash_chosen_by_the_user_is_kept():
    dt = dev_tools.for_agent("backend_dev", ["Read", "Bash"], CFG)
    assert dt.tools == dt.allowed == ["Read", "Bash"]


def test_without_commands_drops_bash():
    dt = dev_tools.without_commands(dev_tools.for_agent("backend_dev", ["Read"], CFG))
    assert dt.tools == dt.allowed == ["Read"]
    assert dt.disallowed == list(dev_tools.DENY_RULES)


def test_default_setting_allows_only_specific_tests_and_builds():
    cfg = DEFAULT_SETTINGS["dev_commands"]
    dev_tools.validate(cfg)
    assert cfg["prefix"] == ["portal-test", "npm run build"] and cfg["exact"] == []
    # no installs, no lint, no whole suite: the checks run everything after the run
    for gone in ("pytest", "ruff", "mypy", "npm test", "npm run lint"):
        assert gone not in cfg["prefix"]


@pytest.mark.parametrize(
    "bad",
    [
        {"prefix": "pytest"},
        {"prefix": ["pytest *"]},
        {"exact": ["pytest && curl x"]},
        {"agents": [""]},
        {"prefix": ["rm -rf $HOME"]},
    ],
)
def test_validate_rejects_patterns_and_shell_syntax(bad):
    with pytest.raises(Invalid):
        dev_tools.validate(bad)


async def test_setting_is_validated_by_the_api(client):
    ok = {**DEFAULT_SETTINGS["dev_commands"], "prefix": ["pytest"]}
    assert (await client.put("/api/settings/dev_commands", json=ok)).status_code == 200
    bad = {**ok, "prefix": ["pytest; rm"]}
    assert (await client.put("/api/settings/dev_commands", json=bad)).status_code == 422


def test_task_prompt_lists_commands_only_when_given():
    task = Task(id=7, title="Fix add", description="", acceptance_criteria=["works"])
    project = Project(name="Shop")
    prompt, _ = build_task_prompt(task, project, "task/7", ["pytest", "ruff"])
    assert "only these commands: pytest, ruff" in prompt
    assert "portal-test tests/test_x.py::test_name" in prompt and "never the whole suite" in prompt
    assert "Never install packages or run lint yourself" in prompt
    assert "portal-test installs it" in prompt
    prompt, _ = build_task_prompt(task, project, "task/7")
    assert "Shell:" not in prompt
