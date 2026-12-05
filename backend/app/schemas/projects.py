import re
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.enums import ProjectStatus

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,99}$")


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:100] or "project"


class ProjectBase(BaseModel):
    description: str = ""
    goals: str = ""
    daily_token_budget: int | None = Field(default=None, ge=0)
    cost_budget_usd: Decimal | None = Field(default=None, ge=0)
    config: dict[str, Any] = Field(default_factory=dict)


class ProjectCreate(ProjectBase):
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = None
    repo_path: str = Field(min_length=1, max_length=1024)
    default_branch: str | None = Field(default=None, max_length=200)
    create_repo: bool = Field(
        default=False,
        description="Create the folder and a new git repo (README, .gitignore, first commit) "
        "if repo_path is missing or empty. An existing git repo there is used as is.",
    )

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: str | None) -> str | None:
        if v is not None and not SLUG_RE.match(v):
            raise ValueError("slug must be lowercase letters, digits and dashes")
        return v


class ProjectDefaults(BaseModel):
    projects_root: str | None = Field(description="Parent folder for new repos (PROJECTS_ROOT)")


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    goals: str | None = None
    repo_path: str | None = Field(default=None, min_length=1, max_length=1024)
    default_branch: str | None = Field(default=None, min_length=1, max_length=200)
    status: ProjectStatus | None = None
    daily_token_budget: int | None = Field(default=None, ge=0)
    cost_budget_usd: Decimal | None = Field(default=None, ge=0)
    config: dict[str, Any] | None = None


class ProjectOut(ProjectBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    repo_path: str
    default_branch: str
    status: ProjectStatus
    health_score: int | None
    created_at: datetime
    updated_at: datetime
    autopilot: bool = Field(default=False, description="Runs without asking me (badge)")
    effective_approvals: dict[str, Any] = Field(
        default_factory=dict,
        description="Gates that apply: approve_plan, approve_merge, cost_threshold_tokens",
    )
