from datetime import datetime

from pydantic import BaseModel, Field

from app.db.enums import RunKind, RunStatus, TaskStatus


class QuickCreate(BaseModel):
    instruction: str = Field(min_length=1, max_length=8000)


class RetryNote(BaseModel):
    note: str = Field(min_length=1, max_length=4000)


class RetryOut(BaseModel):
    task_id: int
    result: str = Field(description="stopping (a run is being stopped) or requeued")


class QuickRun(BaseModel):
    id: int
    kind: RunKind
    model: str
    status: RunStatus
    tokens: int
    duration_ms: int | None
    num_turns: int


class QuickOut(BaseModel):
    """Progress of a (quick) task: stage, time, tokens and the agent's last step."""

    id: int
    project_id: int
    title: str
    instruction: str
    quick: bool
    status: TaskStatus
    stage: str = Field(
        description="queued | developing | checks | review | reviewing | merging | merged | "
        "blocked | failed | cancelled | converted"
    )
    finished: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    elapsed_s: float
    tokens: int
    effective_tokens: int
    running_run_id: int | None
    last_step: str | None
    last_event: str | None
    blocked_reason: str | None
    merged_sha: str | None
    plan_id: int | None = Field(description="Set when the change was too big: its goal plan")
    runs: list[QuickRun]
