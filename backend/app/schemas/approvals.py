from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.db.enums import ApprovalKind, ApprovalStatus


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: ApprovalKind
    status: ApprovalStatus
    project_id: int | None
    task_id: int | None
    plan_id: int | None
    run_id: int | None
    payload: dict[str, Any]
    note: str | None
    created_at: datetime
    decided_at: datetime | None
    task_title: str | None = None


class ApprovalDecision(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=4000)


class ApproveAll(BaseModel):
    kind: ApprovalKind = ApprovalKind.MERGE
    project_id: int | None = None


class ApproveAllOut(BaseModel):
    approved: list[int]
