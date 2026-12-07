"""DB schema. Each phase adds its changes in a separate Alembic migration."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, str_enum
from app.db.enums import (
    AccountStatus,
    ApprovalKind,
    ApprovalStatus,
    DemoStatus,
    MilestoneStatus,
    PlanStatus,
    ProjectStatus,
    ProviderKind,
    Risk,
    RunKind,
    RunStatus,
    StepType,
    TaskStatus,
)

JsonDict = dict[str, Any]


class Project(TimestampMixin, Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    goals: Mapped[str] = mapped_column(Text, default="")
    repo_path: Mapped[str] = mapped_column(String(1024))
    default_branch: Mapped[str] = mapped_column(String(200), default="main")
    status: Mapped[ProjectStatus] = mapped_column(
        str_enum(ProjectStatus), default=ProjectStatus.ACTIVE
    )
    health_score: Mapped[int | None] = mapped_column(SmallInteger)
    daily_token_budget: Mapped[int | None] = mapped_column(BigInteger)
    cost_budget_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    # approval gates, check commands, cost threshold, ...
    config: Mapped[JsonDict] = mapped_column(JSONB, default=dict)
    # Soft delete: projects are never removed, so their events/history stay linked.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    milestones: Mapped[list["Milestone"]] = relationship(
        back_populates="project", cascade="all, delete-orphan", passive_deletes=True
    )


class Milestone(TimestampMixin, Base):
    __tablename__ = "milestones"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    target_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[MilestoneStatus] = mapped_column(
        str_enum(MilestoneStatus), default=MilestoneStatus.PLANNED
    )
    position: Mapped[int] = mapped_column(Integer, default=0)

    project: Mapped[Project] = relationship(back_populates="milestones")


class AgentDelegation(Base):
    __tablename__ = "agent_delegations"

    agent_id: Mapped[int] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True
    )
    delegate_id: Mapped[int] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), primary_key=True
    )
    __table_args__ = (CheckConstraint("agent_id <> delegate_id", name="no_self_delegation"),)


class Agent(TimestampMixin, Base):
    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(Text, default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    default_model: Mapped[str] = mapped_column(String(64))
    allowed_models: Mapped[list[str]] = mapped_column(ARRAY(String(64)), default=list)
    allowed_tools: Mapped[list[str]] = mapped_column(ARRAY(String(200)), default=list)
    mcp_servers: Mapped[list[str]] = mapped_column(ARRAY(String(100)), default=list)
    max_turns: Mapped[int] = mapped_column(Integer, default=20)
    max_tool_calls: Mapped[int] = mapped_column(Integer, default=60)
    max_output_tokens: Mapped[int] = mapped_column(Integer, default=4000)
    timeout_s: Mapped[int] = mapped_column(Integer, default=900)
    max_cost_per_task_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_seed: Mapped[bool] = mapped_column(Boolean, default=False)
    # Seed prompt version last applied; seeding never overwrites user-edited prompts.
    prompt_version: Mapped[int] = mapped_column(Integer, default=0)
    prompt_customized: Mapped[bool] = mapped_column(Boolean, default=False)
    # Delegation edges live in agent_delegations; query them explicitly
    # (see app.api.routers.agents.delegate_keys) — no lazy self-referential relationship.


class Task(TimestampMixin, Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    milestone_id: Mapped[int | None] = mapped_column(
        ForeignKey("milestones.id", ondelete="SET NULL"), index=True
    )
    parent_task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), index=True
    )
    plan_id: Mapped[int | None] = mapped_column(
        ForeignKey("plans.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    acceptance_criteria: Mapped[list[str]] = mapped_column(JSONB, default=list)
    assigned_agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), index=True
    )
    priority: Mapped[int] = mapped_column(SmallInteger, default=3)  # 1 = highest
    status: Mapped[TaskStatus] = mapped_column(str_enum(TaskStatus), default=TaskStatus.BACKLOG)
    labels: Mapped[list[str]] = mapped_column(ARRAY(String(64)), default=list)

    # Model routing
    complexity: Mapped[int | None] = mapped_column(SmallInteger)
    risk: Mapped[Risk | None] = mapped_column(str_enum(Risk, 16))
    complexity_reason: Mapped[str | None] = mapped_column(String(500))
    model_override: Mapped[str | None] = mapped_column(String(64))
    model_chosen: Mapped[str | None] = mapped_column(String(64))
    model_reason: Mapped[str | None] = mapped_column(String(500))

    # Execution state
    branch: Mapped[str | None] = mapped_column(String(300))
    worktree_path: Mapped[str | None] = mapped_column(String(1024))
    review_round: Mapped[int] = mapped_column(SmallInteger, default=0)
    check_attempts: Mapped[int] = mapped_column(SmallInteger, default=0)
    fail_count_by_model: Mapped[JsonDict] = mapped_column(JSONB, default=dict)
    last_error_hash: Mapped[str | None] = mapped_column(String(64))
    blocked_reason: Mapped[str | None] = mapped_column(Text)
    # Run as soon as all dependencies are done (set by "Run" or, in Phase 3, plan approval).
    scheduled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Provider-error retries (not agent mistakes); the task waits until retry_at.
    provider_retries: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    estimated_tokens: Mapped[int | None] = mapped_column(Integer)
    # Pipeline (Phase 3). `feedback` goes into the next developer run (check errors,
    # review notes, merge conflicts); `blocked_stage` is where "Run" resumes a blocked task.
    feedback: Mapped[str | None] = mapped_column(Text)
    feedback_kind: Mapped[str | None] = mapped_column(String(16))  # checks | review | conflict
    checks_output: Mapped[str | None] = mapped_column(Text)
    checks_base_sha: Mapped[str | None] = mapped_column(String(64))  # main when checks passed
    blocked_stage: Mapped[str | None] = mapped_column(String(16))  # dev | checks | review
    # CTO triage (autonomy 2b): a task blocked by a real failure waits for one triage run.
    needs_triage: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    triage_count: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # Token budget raised by triage (once, +50%); None = pipeline.task_token_budget by complexity.
    token_budget: Mapped[int | None] = mapped_column(Integer)
    # Developer runs since the last triage / manual "Run" (reviews not counted; max 3).
    dev_runs: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # Quick mode (core/quick.py): Sonnet dev → checks → Haiku review → auto-merge, no CTO.
    quick: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    merge_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    merged_sha: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(String(64), default="user")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_tasks_project_status", "project_id", "status"),
        CheckConstraint(
            "complexity IS NULL OR complexity BETWEEN 1 AND 5", name="complexity_range"
        ),
        CheckConstraint("priority BETWEEN 1 AND 5", name="priority_range"),
    )


class TaskDependency(Base):
    __tablename__ = "task_dependencies"

    task_id: Mapped[int] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True
    )
    depends_on_id: Mapped[int] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    __table_args__ = (CheckConstraint("task_id <> depends_on_id", name="no_self_dependency"),)


class Account(TimestampMixin, Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[ProviderKind] = mapped_column(str_enum(ProviderKind))
    label: Mapped[str] = mapped_column(String(120))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[AccountStatus] = mapped_column(
        str_enum(AccountStatus), default=AccountStatus.UNKNOWN
    )
    limit_reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    meta: Mapped[JsonDict] = mapped_column(JSONB, default=dict)


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[RunKind] = mapped_column(str_enum(RunKind))
    provider: Mapped[ProviderKind] = mapped_column(str_enum(ProviderKind))
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id", ondelete="SET NULL"))
    model: Mapped[str] = mapped_column(String(64))
    model_reason: Mapped[str | None] = mapped_column(String(500))
    status: Mapped[RunStatus] = mapped_column(str_enum(RunStatus), default=RunStatus.QUEUED)

    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0))
    cost_is_equivalent: Mapped[bool] = mapped_column(Boolean, default=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    num_turns: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    session_id: Mapped[str | None] = mapped_column(String(100))

    context_pack_sizes: Mapped[JsonDict] = mapped_column(JSONB, default=dict)
    result: Mapped[JsonDict | None] = mapped_column(JSONB)
    files_changed: Mapped[list[str]] = mapped_column(JSONB, default=list)
    diff: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunStep(Base):
    __tablename__ = "run_steps"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[StepType] = mapped_column(str_enum(StepType, 16))
    tool_name: Mapped[str | None] = mapped_column(String(200))
    input_excerpt: Mapped[str | None] = mapped_column(Text)
    output_excerpt: Mapped[str | None] = mapped_column(Text)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_run_steps_run_seq", "run_id", "seq", unique=True),)


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    # RESTRICT: a project with history can't be hard-deleted (projects are soft-deleted).
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"))
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), index=True
    )
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    actor: Mapped[str] = mapped_column(String(64))  # "user", agent key, or "system"
    type: Mapped[str] = mapped_column(String(64), index=True)  # e.g. "project.created"
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[JsonDict] = mapped_column(JSONB, default=dict)

    __table_args__ = (Index("ix_events_project_ts", "project_id", "ts"),)


class Approval(Base):
    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[ApprovalKind] = mapped_column(str_enum(ApprovalKind))
    status: Mapped[ApprovalStatus] = mapped_column(
        str_enum(ApprovalStatus), default=ApprovalStatus.PENDING
    )
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("plans.id", ondelete="CASCADE"))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    payload: Mapped[JsonDict] = mapped_column(JSONB, default=dict)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_approvals_status_created", "status", "created_at"),)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Plan(Base):
    """A CTO plan for one goal (spec 5). Tasks are created only when it is approved."""

    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    goal: Mapped[str] = mapped_column(Text)
    status: Mapped[PlanStatus] = mapped_column(str_enum(PlanStatus), default=PlanStatus.QUEUED)
    revision: Mapped[int] = mapped_column(SmallInteger, default=1)
    previous_id: Mapped[int | None] = mapped_column(ForeignKey("plans.id", ondelete="SET NULL"))
    feedback: Mapped[str | None] = mapped_column(Text)  # my rejection note (for the next revision)
    plan: Mapped[JsonDict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    # use_alter: plans -> runs -> tasks -> plans is a cycle (metadata sort needs one break).
    run_id: Mapped[int | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL", use_alter=True)
    )
    # Goal loop: follow-up rounds used so far, and the CTO's last verification (+ smoke report).
    rounds: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    verification: Mapped[JsonDict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Demo(Base):
    """A demo checkpoint: what a finished milestone or goal built, for me to look at."""

    __tablename__ = "demos"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    plan_id: Mapped[int | None] = mapped_column(
        ForeignKey("plans.id", ondelete="SET NULL"), index=True
    )
    milestone_id: Mapped[int | None] = mapped_column(
        ForeignKey("milestones.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(16))  # goal | milestone
    title: Mapped[str] = mapped_column(String(300))
    status: Mapped[DemoStatus] = mapped_column(str_enum(DemoStatus, 16))
    round: Mapped[int] = mapped_column(SmallInteger, default=0)  # plan.rounds when created
    summary: Mapped[str | None] = mapped_column(Text)  # Georgian, written by Haiku
    summary_error: Mapped[str | None] = mapped_column(Text)
    # {dir, screenshots: [{app, path, file, title}], endpoints: [...], examples: [...], notes}
    capture: Mapped[JsonDict] = mapped_column(JSONB, default=dict)
    # {tasks: [{id, title, checks: [{name, passed, note}]}], smoke: str | None}
    results: Mapped[JsonDict] = mapped_column(JSONB, default=dict)
    # {state: requested|starting|running|stop_requested|stopped|failed, url, expires_at, ...}
    preview: Mapped[JsonDict] = mapped_column(JSONB, default=dict)
    feedback: Mapped[str | None] = mapped_column(Text)
    # queued | processing | done | rejected | failed
    feedback_state: Mapped[str | None] = mapped_column(String(16))
    feedback_result: Mapped[JsonDict | None] = mapped_column(JSONB)
    feedback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_demos_status", "status"),)


class UsageSnapshot(Base):
    """Claude Pro usage as reported at one moment (a run's `rate_limit_event`, or a poll)."""

    __tablename__ = "usage_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    source: Mapped[str] = mapped_column(String(20))  # run | poll
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    five_hour_pct: Mapped[float | None] = mapped_column(Float)
    five_hour_resets_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seven_day_pct: Mapped[float | None] = mapped_column(Float)
    seven_day_resets_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Lesson(Base):
    """A short rule an agent learned in one project (app.core.memory)."""

    __tablename__ = "lessons"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    agent_key: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(20))  # review | checks | run
    text: Mapped[str] = mapped_column(Text)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_lessons_project_agent", "project_id", "agent_key"),)


class WikiPage(Base):
    """A wiki page (project_id NULL = global). `request` set = waiting for the worker."""

    __tablename__ = "wiki_pages"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(80))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    updated_by: Mapped[str] = mapped_column(String(64), default="user")
    version: Mapped[int] = mapped_column(Integer, default=0)
    request: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_wiki_pages_project_slug", "project_id", "slug"),)


class WikiRevision(Base):
    __tablename__ = "wiki_revisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    page_id: Mapped[int] = mapped_column(ForeignKey("wiki_pages.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Decision(Base):
    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    decision: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, default="")
    decided_by: Mapped[str] = mapped_column(String(64), default="user")
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
