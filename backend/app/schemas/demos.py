from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.db.enums import DemoStatus


class DemoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    project_name: str = ""
    plan_id: int | None
    milestone_id: int | None
    kind: str = Field(description="goal | milestone")
    title: str
    status: DemoStatus
    round: int
    summary: str | None
    summary_error: str | None
    capture: dict[str, Any] = Field(
        description="screenshots [{app, path, file, title}], endpoints, examples, notes"
    )
    results: dict[str, Any] = Field(description="tasks [{id, title, checks}], smoke")
    preview: dict[str, Any] = Field(
        description="state, url (the app page), docs_url (API docs), expires_at, error"
    )
    feedback: str | None
    feedback_state: str | None
    feedback_result: dict[str, Any] | None
    feedback_at: datetime | None
    seen_at: datetime | None
    ready_at: datetime | None
    created_at: datetime


class DemoCounts(BaseModel):
    unseen: int = Field(description="Ready demos I have not opened yet")


class FeedbackIn(BaseModel):
    text: str = Field(default="", max_length=4000, description="Empty = looks good, continue")


class RegenerateIn(BaseModel):
    screenshots: bool = Field(
        default=False, description="Also start the app from main again for new screenshots"
    )
