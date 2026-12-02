from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.db.enums import PlanStatus


class PlanCreate(BaseModel):
    goal: str = Field(min_length=1, max_length=8000)


class PlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    goal: str
    status: PlanStatus
    revision: int
    previous_id: int | None
    feedback: str | None
    plan: dict[str, Any] | None
    error: str | None
    run_id: int | None
    rounds: int = 0
    verification: dict[str, Any] | None = None
    created_at: datetime
    decided_at: datetime | None
    approval_id: int | None = None
