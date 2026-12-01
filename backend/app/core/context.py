"""Context pack for a run, built by code (spec 9.2).

Phase 3: the task brief plus feedback (check errors, review notes, conflicts). Fixed order
and no dynamic data in the system prompt, so the stable prefix (agent prompt, project CLAUDE.md) hits the prompt cache. Repo map, knowledge
chunks, handoff summary and lessons are added in Phase 4.
"""

from app.db.models import Project, Task

FEEDBACK_SOURCES = {
    "checks": "automated checks failed",
    "review": "code review rejected it",
    "conflict": "merge conflict with main",
}


def approx_tokens(text: str) -> int:
    return (len(text) + 3) // 4


def build_task_prompt(task: Task, project: Project, branch: str) -> tuple[str, dict[str, int]]:
    criteria = "\n".join(f"- {c}" for c in task.acceptance_criteria) or "- (none given)"
    brief = (
        f"Task #{task.id}: {task.title}\n"
        f"Project: {project.name}\n\n"
        f"Description:\n{task.description.strip() or '(none)'}\n\n"
        f"Acceptance criteria:\n{criteria}\n"
    )
    rules = (
        f"\nYou are in this task's git worktree (branch {branch}). Work only here. "
        "Do not commit: the portal commits your changes."
    )
    sizes = {"task": approx_tokens(brief), "rules": approx_tokens(rules)}
    feedback = ""
    if task.feedback:
        source = FEEDBACK_SOURCES.get(task.feedback_kind or "", "feedback")
        feedback = (
            f"\n\nYour previous work is already on this branch. Fix this first ({source}):\n"
            f"{task.feedback.strip()}\n"
        )
        sizes["feedback"] = approx_tokens(feedback)
    return brief + rules + feedback, sizes
