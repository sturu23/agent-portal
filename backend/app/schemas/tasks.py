from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.db.enums import Risk, RunKind, RunStatus, StepType, TaskStatus

Title = Field(min_length=1, max_length=300)
Priority = Field(ge=1, le=5)  # 1 = highest


class TaskCreate(BaseModel):
    project_id: int
    title: str = Title
    description: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    assigned_agent_id: int | None = None
    priority: int = Field(default=3, ge=1, le=5)
    labels: list[str] = Field(default_factory=list)
    model_override: str | None = None
    complexity: int | None = Field(default=None, ge=1, le=5, description="Skips the classifier")
    risk: Risk | None = None
    depends_on: list[int] = Field(default_factory=list)
    run: bool = Field(default=False, description="Schedule immediately (runs when deps are done)")
    allow_duplicate: bool = Field(default=False, description="Skip the similar-task check")


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = None
    acceptance_criteria: list[str] | None = None
    assigned_agent_id: int | None = None
    priority: int | None = Field(default=None, ge=1, le=5)
    labels: list[str] | None = None
    model_override: str | None = None
    complexity: int | None = Field(default=None, ge=1, le=5)
    risk: Risk | None = None
    depends_on: list[int] | None = None


class TaskTransition(BaseModel):
    status: TaskStatus


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    title: str
    description: str
    acceptance_criteria: list[str]
    assigned_agent_id: int | None
    priority: int
    status: TaskStatus
    labels: list[str]
    depends_on: list[int] = Field(default_factory=list)
    scheduled: bool
    quick: bool = False
    complexity: int | None
    risk: Risk | None
    model_override: str | None
    model_chosen: str | None
    model_reason: str | None
    branch: str | None
    worktree_path: str | None
    blocked_reason: str | None
    blocked_stage: str | None
    complexity_reason: str | None
    plan_id: int | None
    milestone_id: int | None
    review_round: int
    check_attempts: int
    feedback: str | None
    feedback_kind: str | None
    checks_output: str | None
    estimated_tokens: int | None
    merge_approved_at: datetime | None
    merged_sha: str | None
    provider_retries: int
    retry_at: datetime | None
    created_by: str
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int | None
    project_id: int | None
    agent_id: int | None
    kind: RunKind
    model: str
    model_reason: str | None
    status: RunStatus
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: Decimal
    cost_is_equivalent: bool
    duration_ms: int | None
    num_turns: int
    tool_calls: int
    context_pack_sizes: dict[str, Any]
    result: dict[str, Any] | None
    files_changed: list[str]
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    seq: int
    type: StepType
    tool_name: str | None
    input_excerpt: str | None
    output_excerpt: str | None
    ts: datetime


class RunDetailOut(RunOut):
    diff: str | None
    steps: list[RunStepOut]
