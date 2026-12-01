from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.db.enums import RunKind, RunStatus, TaskStatus

AgentState = Literal["idle", "working", "waiting", "blocked"]
StageState = Literal["done", "running", "waiting", "failed", "pending", "skipped", "cancelled"]


class LiveStep(BaseModel):
    seq: int
    text: str
    ts: datetime | None = None


class CurrentRun(BaseModel):
    run_id: int
    kind: RunKind
    task_id: int | None
    task_title: str | None
    project_id: int | None
    project_name: str | None
    model: str
    started_at: datetime | None
    tokens: int


class FocusTask(BaseModel):
    task_id: int
    task_title: str
    project_id: int
    project_name: str | None


class RecentRun(BaseModel):
    run_id: int
    kind: RunKind
    task_id: int | None
    task_title: str | None
    status: RunStatus
    verdict: str | None
    summary: str
    tokens: int
    duration_ms: int | None
    finished_at: datetime | None


class AgentActivity(BaseModel):
    id: int
    key: str
    name: str
    status: AgentState
    detail: str | None
    focus_task: FocusTask | None
    current: CurrentRun | None
    steps: list[LiveStep]
    recent: list[RecentRun]


class Stage(BaseModel):
    key: str
    label: str
    state: StageState


class PipelineTask(BaseModel):
    id: int
    title: str
    status: TaskStatus
    stages: list[Stage]
    review_round: int
    check_attempts: int
    retries: int
    model: str | None
    assigned_agent_id: int | None
    blocked_reason: str | None
    updated_at: datetime


class PipelineProject(BaseModel):
    project_id: int
    project_name: str | None
    tasks: list[PipelineTask]


class ActivityOverview(BaseModel):
    agents: list[AgentActivity]
    pipeline: list[PipelineProject]


class LiveStepFrame(BaseModel):
    """SSE `event: step` payload (documentation for the frontend; not an API response)."""

    live: Literal["step"]
    run_id: int
    task_id: int | None
    agent_id: int | None
    seq: int
    type: str
    tool_name: str | None
    text: str | None
    tokens: int | None
    ts: str
