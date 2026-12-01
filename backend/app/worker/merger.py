"""Merge an approved task into main (spec 5, step 5 of the pipeline).

Rebase the task branch onto the latest main in its own worktree, re-run the checks if
main moved since they passed, then fast-forward main. Never touches a main checkout with
uncommitted changes. Conflicts go back to the developer once, then block.
"""

from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import git_ops
from app.core import tasks as task_core
from app.core.events import commit, emit
from app.db.enums import TaskStatus
from app.db.models import Event, Task
from app.worker import pipeline

S = TaskStatus
MAX_CONFLICT_ROUNDS = 1


async def merge(sm: async_sessionmaker[AsyncSession], task_id: int) -> None:
    async with sm() as session:
        locked = await pipeline._lock(session, task_id, S.AWAITING_APPROVAL)
        if locked is None:
            return
        task, project = locked
        if task.merge_approved_at is None:
            return
        try:
            wt = await pipeline.worktree(project, task)
        except git_ops.RepoError as e:
            task_core.change_status(
                session, task, S.BLOCKED, actor="system", reason=str(e), stage="merge"
            )
            await commit(session)
            return
        repo, checked_on = project.repo_path, task.checks_base_sha
        await session.commit()  # release the row lock during git work

    try:
        result = await git_ops.integrate(wt, repo, checked_on)
    except git_ops.RepoError as e:
        result = git_ops.MergeResult("error", message=str(e))

    async with sm() as session:
        locked = await pipeline._lock(session, task_id, S.AWAITING_APPROVAL)
        if locked is None:
            return
        task, project = locked
        await _finish(session, task, project.repo_path, project.default_branch, result)
        await commit(session)


async def _finish(
    session: AsyncSession, task: Task, repo: str, base: str, r: git_ops.MergeResult
) -> None:
    label = f"task #{task.id} '{task.title}'"
    if r.kind == "merged":
        task.merged_sha = r.sha
        emit(
            session,
            "task.merged",
            actor="system",
            project_id=task.project_id,
            task_id=task.id,
            message=f"Merged {label} into {base} ({(r.sha or '')[:8]})",
            data={"sha": r.sha, "branch": task.branch},
        )
        task_core.change_status(session, task, S.DONE, actor="system", reason=f"merged to {base}")
        if task.worktree_path:
            await git_ops.remove_worktree(repo, Path(task.worktree_path), delete_branch=task.branch)
            task.worktree_path = None
        await session.flush()
        await task_core.promote_dependents(session, task.id)
        return

    if r.kind == "needs_checks":
        emit(
            session,
            "merge.rechecking",
            actor="system",
            project_id=task.project_id,
            task_id=task.id,
            message=f"Rebased {label} onto the newer {base}; running checks again before merge",
        )
        task_core.change_status(session, task, S.CHECKS, actor="system", reason=r.message)
        return

    if r.kind == "conflict":
        rounds = await session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task.id, Event.type == "merge.conflict"
            )
        )
        files = ", ".join(r.files)
        emit(
            session,
            "merge.conflict",
            actor="system",
            project_id=task.project_id,
            task_id=task.id,
            message=f"Merge conflict for {label}: {files}",
            data={"files": list(r.files)},
        )
        feedback = (
            f"Merging the latest {base} into your branch conflicted in: {files}.\n"
            "The merge is in progress in this worktree: resolve every conflict marker "
            "(<<<<<<< ======= >>>>>>>) keeping the intent of both sides. Do not change "
            "anything else."
        )
        if (rounds or 0) >= MAX_CONFLICT_ROUNDS:
            task.feedback, task.feedback_kind = feedback, "conflict"
            task_core.change_status(
                session,
                task,
                S.BLOCKED,
                actor="system",
                reason=f"merge conflicts again: {files}",
                stage="dev",
            )
            return
        await pipeline.send_back(
            session, task, feedback, kind="conflict", reason="merge conflict", actor="system"
        )
        return

    stage = "merge"  # main_dirty / error: fix it, then "Run" retries the merge
    task_core.change_status(
        session, task, S.BLOCKED, actor="system", reason=r.message or r.kind, stage=stage
    )
