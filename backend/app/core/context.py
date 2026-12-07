"""Context pack for a run, built by code (spec 9.2).

Phase 3: the task brief plus feedback (check errors, review notes, conflicts). Fixed order
and no dynamic data in the system prompt, so the stable prefix (agent prompt, project CLAUDE.md) hits the prompt cache. Repo map, knowledge
Memory (lessons and notes of earlier tasks) comes from app.core.memory.
"""

from app.db.models import Project, Task

FEEDBACK_SOURCES = {
    "checks": "automated checks failed",
    "review": "code review rejected it",
    "conflict": "merge conflict with main",
    "triage": "the CTO changed this task after it got stuck",
    "answer": "the project owner answered the CTO's question",
    "stopped": "your previous run was stopped before it finished",
    "note": "the project owner stopped your previous run and left this note",
}


def approx_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def commands_note(commands: list[str]) -> str:
    return (
        f"\nShell: you may run only these commands: {', '.join(commands)}. Run only the "
        "tests for your change: `portal-test tests/test_x.py::test_name` (test files or "
        "tests, never the whole suite; you see the last 40 lines). New dependency: add it "
        "to requirements.txt / package.json; portal-test installs it before the tests. Never "
        "install packages or run lint yourself: the portal runs all checks after you finish."
    )


NO_COMMANDS_NOTE = (
    "\nShell commands are unavailable in this run; the portal runs the checks after you finish."
)


READ_RULE = (
    "Read only the files and sections you need (Read with offset/limit, Grep for names); "
    "never cat whole projects or many files at once."
)


def build_task_prompt(
    task: Task,
    project: Project,
    branch: str,
    commands: list[str] | None = None,
    repo_map: str | None = None,
    memory: str | None = None,
) -> tuple[str, dict[str, int]]:
    criteria = "\n".join(f"- {c}" for c in task.acceptance_criteria) or "- (none given)"
    brief = (
        f"Task #{task.id}: {task.title}\n"
        f"Project: {project.name}\n\n"
        f"Description:\n{task.description.strip() or '(none)'}\n\n"
        f"Acceptance criteria:\n{criteria}\n"
    )
    rules = (
        f"\nYou are in this task's git worktree (branch {branch}). Work only here. "
        "Do not commit: the portal commits your changes.\n"
        "If nothing needs to change, finish with status done, files_changed [] and cause "
        "nothing_to_fix. If you need a tool or command you may not use, stop at once: status "
        "blocked, cause missing_permission (or missing_tool), and name it in the summary."
    ) + (commands_note(commands) if commands else "")
    repo = f"{repo_map.strip()}{chr(10)}{READ_RULE}{chr(10)}" if repo_map else ""
    brief += f"{chr(10)}{repo}" if repo else ""
    sizes = {"task": approx_tokens(brief), "rules": approx_tokens(rules)}
    if repo:
        sizes["repo_map"] = approx_tokens(repo)
        sizes["task"] -= sizes["repo_map"]
    if memory:
        brief += f"{chr(10)}{memory.strip()}{chr(10)}"
        sizes["memory"] = approx_tokens(memory)
    feedback = ""
    if task.feedback:
        source = FEEDBACK_SOURCES.get(task.feedback_kind or "", "feedback")
        feedback = (
            f"\n\nYour previous work is already on this branch. Fix this first ({source}):\n"
            f"{task.feedback.strip()}\n"
        )
        sizes["feedback"] = approx_tokens(feedback)
    return brief + rules + feedback, sizes
