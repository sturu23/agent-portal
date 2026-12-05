"""Repo map given to every developer run: summary + tracked files with line counts."""

from pathlib import Path

from app.core import repo_map
from app.core.context import build_task_prompt
from app.core.proc import run_cmd
from app.db.models import Project, Task


async def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    await run_cmd(["git", "init", "-q"], cwd=tmp_path)
    await run_cmd(["git", "add", "."], cwd=tmp_path)
    return tmp_path


def test_readme_summary_skips_headings_badges_and_code(tmp_path):
    (tmp_path / "README.md").write_text(
        "# Reader\n\n[![ci](x)](y)\n\n```\npip install\n```\n\nReads Georgian text\naloud.\n\nMore."
    )
    assert repo_map.readme_summary(tmp_path) == "Reads Georgian text aloud."


async def test_map_lists_tracked_files_with_line_counts(tmp_path):
    root = await _repo(
        tmp_path,
        {"README.md": "# R\n\nA reader.\n", "app/main.py": "a\nb\nc\n", "logo.png": "\0\0"},
    )
    (root / "untracked.py").write_text("x\n")
    text = await repo_map.build(root)
    assert text.startswith("Repo map (3 tracked files). A reader.")
    assert "app/main.py (3 lines)" in text and "README.md (3 lines)" in text
    assert "\nlogo.png" in text and "untracked.py" not in text
    assert (await repo_map.build(root, "Shop backend")).startswith(
        "Repo map (3 tracked files). Shop"
    )


def test_large_repos_get_folders_with_counts(tmp_path):
    files = [f"src/mod{i // 50}/f{i}.py" for i in range(200)] + ["setup.py"]
    text = repo_map.render(tmp_path, files, "")
    assert "src/ (200 files)" in text and "  src/mod0/ (50)" in text and "setup.py" in text
    assert "f17.py" not in text


def test_task_prompt_carries_the_map_and_the_read_rule():
    task = Task(id=7, title="Fix add", description="", acceptance_criteria=["works"])
    prompt, sizes = build_task_prompt(task, Project(name="Shop"), "task/7", None, "Repo map (1)")
    assert "Repo map (1)" in prompt and "never cat whole projects" in prompt
    assert sizes["repo_map"] > 0
    assert "Repo map" not in build_task_prompt(task, Project(name="Shop"), "task/7")[0]
