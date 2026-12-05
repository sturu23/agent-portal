from enum import StrEnum


class ProjectStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    ARCHIVED = "archived"


class MilestoneStatus(StrEnum):
    PLANNED = "planned"
    ACTIVE = "active"
    DONE = "done"


class PlanStatus(StrEnum):
    QUEUED = "queued"  # waiting for the worker
    PLANNING = "planning"  # CTO run in progress
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"  # tasks created, being built
    REJECTED = "rejected"
    FAILED = "failed"
    # Goal loop (autonomy 2a): all tasks closed -> CTO checks the goal against what was built.
    SMOKE = "smoke"  # QA starts the finished app and probes it (no tokens)
    VERIFYING = "verifying"
    COMPLETED = "completed"  # the goal is met
    NEEDS_INPUT = "needs_input"  # the CTO or the round limit wants a human decision


class TaskStatus(StrEnum):
    BACKLOG = "backlog"
    READY = "ready"
    IN_PROGRESS = "in_progress"
    CHECKS = "checks"
    REVIEW = "review"
    AWAITING_APPROVAL = "awaiting_approval"
    DONE = "done"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Risk(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class DemoStatus(StrEnum):
    SMOKE = "smoke"  # milestone demo: QA starts the app for screenshots / examples
    BUILDING = "building"  # the summary is being written
    READY = "ready"


class RunKind(StrEnum):
    DEV = "dev"
    REVIEW = "review"
    SECURITY = "security"
    QA = "qa"
    PLAN = "plan"
    HELPER = "helper"
    VERIFY = "verify"  # CTO goal verification (no tools)
    TRIAGE = "triage"  # CTO triage of a blocked task (no tools)
    DEMO = "demo"  # demo summary (Haiku, no tools)
    FEEDBACK = "feedback"  # CTO turns my demo feedback into tasks (no tools)


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


class StepType(StrEnum):
    TEXT = "text"
    TOOL_USE = "tool_use"
    TOOL_RESULT = "tool_result"
    SYSTEM = "system"


class ApprovalKind(StrEnum):
    PLAN = "plan"
    MERGE = "merge"
    COST = "cost"
    OPUS = "opus"
    BLOCKED = "blocked"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ProviderKind(StrEnum):
    CLAUDE_CODE = "claude_code"
    API = "api"


class AccountStatus(StrEnum):
    UNKNOWN = "unknown"
    OK = "ok"
    NOT_INSTALLED = "not_installed"
    NOT_LOGGED_IN = "not_logged_in"
    LIMITED = "limited"
    ERROR = "error"


MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")
