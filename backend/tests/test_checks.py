"""Automated checks and per-project dependency environments (no LLM)."""

import json
import sys
from pathlib import Path

import pytest

from app.core import checks, envs


def _write(p: Path, text: str = "") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_detect_python_and_node(tmp_path: Path):
    _write(
        tmp_path / "pyproject.toml",
        '[project]\nname="x"\ndependencies=["pytest>=8"]\n\n[tool.ruff]\n',
    )
    _write(tmp_path / "tests" / "test_a.py")
    web = tmp_path / "web"
    scripts = {
        "lint": "eslint .",
        "test": 'echo "Error: no test specified" && exit 1',
        "build": "x",
    }
    _write(web / "package.json", json.dumps({"scripts": scripts}))

    planned, tools = checks.detect(tmp_path)
    names = [c.name for c in planned]
    assert names == ["ruff (.)", "pytest (.)", "npm run lint (web)"]  # npm's default test skipped
    assert tools == {"ruff"}  # pytest is already a project dependency
    assert planned[1].args[0] == checks.PYTHON and "-p" in planned[1].args


def test_nothing_detected_in_an_empty_repo(tmp_path: Path):
    _write(tmp_path / "README.md", "hi")
    assert checks.detect(tmp_path) == ([], set())


def test_config_overrides_detection(tmp_path: Path):
    _write(tmp_path / "pyproject.toml", "[tool.ruff]\n")
    planned, tools = checks.plan(tmp_path, {"checks": [{"name": "unit", "cmd": "python -m x"}]})
    assert [(c.name, c.args) for c in planned] == [("unit", [checks.PYTHON, "-m", "x"])]
    assert tools == set()
    escape = checks.from_config(tmp_path, [{"cmd": "python -V", "cwd": "../.."}])
    assert escape == []  # cwd outside the worktree is ignored


async def test_empty_test_run_counts_as_passed(tmp_path: Path):
    _write(tmp_path / "tests" / "__init__.py")
    env = envs.Env(root=tmp_path, python=Path(sys.executable))
    c = checks.Check(
        "pytest (.)", [checks.PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider"], tmp_path
    )
    report = await checks.run([c], env)
    assert report.passed and report.results[0].note == "nothing to run"
    assert report.results[0].code == checks.PYTEST_NO_TESTS


async def test_failure_output_is_trimmed_and_hashed(tmp_path: Path):
    code = "import sys\nfor i in range(500): print('line', i)\nprint('ERROR: boom'); sys.exit(3)"
    script = _write(tmp_path / "fail.py", code)
    env = envs.Env(root=tmp_path)
    report = await checks.run([checks.Check("fail", [checks.PYTHON, str(script)], tmp_path)], env)
    assert not report.passed
    out = report.results[0].output
    assert out.endswith("ERROR: boom") and len(out.splitlines()) <= checks.OUTPUT_LINES
    assert report.failure_text().startswith("$ fail (exit 3)")
    # timings/line numbers don't change the hash ("same error twice")
    assert checks.error_hash("failed in 1.2s at 10") == checks.error_hash("failed in 3.4s at 11")


def test_pyproject_requirements_skip_local_paths(tmp_path: Path):
    _write(
        tmp_path / "pyproject.toml",
        '[project]\ndependencies=["httpx>=0.27", "-e ."]\n'
        '[project.optional-dependencies]\ndev=["ruff"]\n'
        '[dependency-groups]\ntest=["pytest", {include-group="dev"}]\n',
    )
    reqs = envs.pyproject_requirements(tmp_path / "pyproject.toml")
    assert reqs == ["httpx>=0.27", "ruff", "pytest"]
    assert envs.requirement_names(tmp_path) == {"httpx", "ruff", "pytest"}


@pytest.mark.slow
async def test_env_installs_only_when_manifests_change(tmp_path: Path):
    """Creates a real venv (offline: a bad requirement fails fast, comments install nothing)."""
    wt, root = tmp_path / "wt", tmp_path / "envs"
    _write(wt / "requirements.txt", "-r missing-file.txt\n")
    with pytest.raises(envs.EnvError, match="pip install"):
        await envs.prepare(root, "shop", wt, set())

    _write(wt / "requirements.txt", "# nothing yet\n")
    env = await envs.prepare(root, "shop", wt, set())
    assert env.installed == ["python"] and env.python is not None and env.python.is_file()
    assert str(env.python.parent) in env.vars["PATH"]
    again = await envs.prepare(root, "shop", wt, set())
    assert again.installed == []  # unchanged manifests: no install


def test_node_modules_link_is_unlinked_not_deleted(tmp_path: Path):
    target = tmp_path / "shared" / "node_modules"
    _write(target / "pkg" / "index.js", "x")
    wt = tmp_path / "wt"
    wt.mkdir()
    envs._link(wt / "node_modules", target)
    assert (wt / "node_modules" / "pkg" / "index.js").is_file()
    envs.remove_links(wt)
    assert not (wt / "node_modules").exists()
    assert (target / "pkg" / "index.js").is_file()  # the shared install survives
