from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.errors import bad_request, conflict, not_found
from app.config import get_settings
from app.core import autopilot
from app.core.events import commit, emit
from app.core.git_ops import RepoError, branch_exists, init_repo, validate_repo
from app.db.models import Project
from app.schemas.projects import (
    ProjectCreate,
    ProjectDefaults,
    ProjectOut,
    ProjectUpdate,
    slugify,
)

router = APIRouter(prefix="/projects", tags=["projects"])


async def _out(session: AsyncSession, project: Project) -> ProjectOut:
    out = ProjectOut.model_validate(project)
    out.effective_approvals, out.autopilot = await autopilot.project_state(
        session, project.config or {}
    )
    return out


async def _get(session: AsyncSession, project_id: int) -> Project:
    """A live project; soft-deleted projects are treated as not found."""
    project = await session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise not_found("project")
    return project


async def _unique_slug(session: AsyncSession, base: str, exclude_id: int | None = None) -> str:
    taken = set(
        (await session.scalars(select(Project.slug).where(Project.slug.like(f"{base}%")))).all()
    )
    if exclude_id is not None:
        own = await session.scalar(select(Project.slug).where(Project.id == exclude_id))
        taken.discard(own)
    slug, n = base, 2
    while slug in taken:
        slug = f"{base[:95]}-{n}"
        n += 1
    return slug


async def _check_repo(path: str, branch: str | None) -> tuple[str, str]:
    try:
        info = await validate_repo(path)
    except RepoError as e:
        raise bad_request(str(e)) from None
    branch = branch or info.current_branch or "main"
    if not await branch_exists(info.path, branch):
        raise bad_request(f"branch '{branch}' does not exist in {info.path}")
    return info.path, branch


@router.get("/defaults", response_model=ProjectDefaults)
async def project_defaults() -> ProjectDefaults:
    """Defaults for the New project form (from .env)."""
    root = get_settings().projects_root.strip()
    return ProjectDefaults(projects_root=root or None)


@router.get("", response_model=list[ProjectOut])
async def list_projects(session: AsyncSession = Depends(get_session)) -> list[ProjectOut]:
    query = select(Project).where(Project.deleted_at.is_(None)).order_by(Project.name)
    return [await _out(session, p) for p in (await session.scalars(query)).all()]


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreate, session: AsyncSession = Depends(get_session)
) -> ProjectOut:
    if body.slug:
        if await session.scalar(select(Project.id).where(Project.slug == body.slug)):
            raise conflict(f"slug '{body.slug}' is already used")
        slug = body.slug
    else:
        slug = await _unique_slug(session, slugify(body.name))
    created_repo = False
    if body.create_repo:
        try:
            info, created_repo = await init_repo(
                body.repo_path, body.name, body.description, body.default_branch or "main"
            )
        except RepoError as e:
            raise bad_request(str(e)) from None
        repo_path, branch = await _check_repo(info.path, body.default_branch)
    else:
        repo_path, branch = await _check_repo(body.repo_path, body.default_branch)

    project = Project(
        name=body.name,
        slug=slug,
        description=body.description,
        goals=body.goals,
        repo_path=repo_path,
        default_branch=branch,
        daily_token_budget=body.daily_token_budget,
        cost_budget_usd=body.cost_budget_usd,
        config=await _new_config(session, body.config),
    )
    session.add(project)
    await session.flush()
    emit(
        session,
        "project.created",
        actor="user",
        project_id=project.id,
        message=f"Project '{project.name}' created",
    )
    if created_repo:
        emit(
            session,
            "project.repo_created",
            actor="user",
            project_id=project.id,
            message=f"New git repo created at {repo_path}",
            data={"repo_path": repo_path},
        )
    await commit(session)
    await session.refresh(project)
    return await _out(session, project)


async def _new_config(session: AsyncSession, config: dict | None) -> dict:
    """With autopilot on, new projects start with plan, merge and cost approvals off (gates
    given explicitly in the request win)."""
    config = dict(config or {})
    if await autopilot.enabled(session):
        config["approvals"] = {**autopilot.NEW_PROJECT_APPROVALS, **(config.get("approvals") or {})}
    return config


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project_id: int, session: AsyncSession = Depends(get_session)) -> ProjectOut:
    return await _out(session, await _get(session, project_id))


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: int, body: ProjectUpdate, session: AsyncSession = Depends(get_session)
) -> ProjectOut:
    project = await _get(session, project_id)
    data = body.model_dump(exclude_unset=True)

    if "repo_path" in data or "default_branch" in data:
        repo_path, branch = await _check_repo(
            data.get("repo_path") or project.repo_path,
            data.get("default_branch") or project.default_branch,
        )
        data["repo_path"], data["default_branch"] = repo_path, branch

    changed = []
    for field, value in data.items():
        if value is None and field in {"name", "description", "goals", "status", "config"}:
            continue  # explicit null on a non-nullable field = no change
        if getattr(project, field) != value:
            changed.append(field)
        setattr(project, field, value)
    if changed:
        emit(
            session,
            "project.updated",
            actor="user",
            project_id=project.id,
            message=f"Project '{project.name}' updated: {', '.join(changed)}",
            data={"fields": changed},
        )
    await commit(session)
    await session.refresh(project)
    return await _out(session, project)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(project_id: int, session: AsyncSession = Depends(get_session)) -> Response:
    """Soft delete: the row (and its slug) is kept so event history stays linked."""
    project = await _get(session, project_id)
    project.deleted_at = datetime.now(UTC)
    emit(
        session,
        "project.deleted",
        actor="user",
        project_id=project.id,
        message=f"Project '{project.name}' deleted",
        data={"slug": project.slug},
    )
    await commit(session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
