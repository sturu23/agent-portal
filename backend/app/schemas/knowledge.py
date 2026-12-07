from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class PageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None
    slug: str
    title: str
    body: str
    updated_by: str
    version: int
    pending: bool = False
    updated_at: datetime


class PageWrite(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=40_000)
    project_id: int | None = None


class RevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    body: str
    updated_by: str
    created_at: datetime


class LessonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    agent_key: str
    source: str
    text: str
    task_id: int | None
    created_at: datetime


class DecisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    decision: str
    reason: str
    decided_by: str
    task_id: int | None
    created_at: datetime


class DecisionIn(BaseModel):
    decision: str = Field(min_length=1, max_length=2000)
    reason: str = Field(default="", max_length=2000)


class ChangeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    completed_at: datetime | None


class ProjectKnowledge(BaseModel):
    lessons: list[LessonOut]
    decisions: list[DecisionOut]
    changelog: list[ChangeOut]


class ExplainIn(BaseModel):
    task_id: int | None = None
    page_id: int | None = None
