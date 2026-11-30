import re
from datetime import datetime
from decimal import Decimal
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.db.enums import MODELS

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


def _check_models(models: list[str]) -> list[str]:
    unknown = [m for m in models if m not in MODELS]
    if unknown:
        raise ValueError(f"unknown model(s): {', '.join(unknown)}; allowed: {', '.join(MODELS)}")
    return list(dict.fromkeys(models))


class AgentLimits(BaseModel):
    max_turns: int = Field(default=20, ge=1, le=200)
    max_tool_calls: int = Field(default=60, ge=1, le=1000)
    max_output_tokens: int = Field(default=4000, ge=256, le=64000)
    timeout_s: int = Field(default=900, ge=30, le=7200)
    max_cost_per_task_usd: Decimal | None = Field(default=None, ge=0)


class AgentCreate(AgentLimits):
    key: str
    name: str = Field(min_length=1, max_length=120)
    role: str = ""
    system_prompt: str = Field(default="", max_length=8000)
    default_model: str
    allowed_models: list[str] = Field(default_factory=lambda: list(MODELS))
    allowed_tools: list[str] = Field(default_factory=list)
    mcp_servers: list[str] = Field(default_factory=list)
    enabled: bool = True
    can_delegate_to: list[str] = Field(default_factory=list)  # agent keys

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not KEY_RE.match(v):
            raise ValueError("key must be lowercase snake_case, 2-64 chars, starting with a letter")
        return v

    @field_validator("allowed_models")
    @classmethod
    def _models(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("allowed_models cannot be empty")
        return _check_models(v)

    @model_validator(mode="after")
    def _default_in_allowed(self) -> Self:
        if self.default_model not in self.allowed_models:
            raise ValueError("default_model must be one of allowed_models")
        if self.key in self.can_delegate_to:
            raise ValueError("an agent cannot delegate to itself")
        return self


class AgentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    role: str | None = None
    system_prompt: str | None = Field(default=None, max_length=8000)
    default_model: str | None = None
    allowed_models: list[str] | None = None
    allowed_tools: list[str] | None = None
    mcp_servers: list[str] | None = None
    enabled: bool | None = None
    can_delegate_to: list[str] | None = None
    max_turns: int | None = Field(default=None, ge=1, le=200)
    max_tool_calls: int | None = Field(default=None, ge=1, le=1000)
    max_output_tokens: int | None = Field(default=None, ge=256, le=64000)
    timeout_s: int | None = Field(default=None, ge=30, le=7200)
    max_cost_per_task_usd: Decimal | None = Field(default=None, ge=0)

    @field_validator("allowed_models")
    @classmethod
    def _models(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        if not v:
            raise ValueError("allowed_models cannot be empty")
        return _check_models(v)


class AgentOut(AgentLimits):
    model_config = ConfigDict(from_attributes=True)

    id: int
    key: str
    name: str
    role: str
    system_prompt: str
    default_model: str
    allowed_models: list[str]
    allowed_tools: list[str]
    mcp_servers: list[str]
    enabled: bool
    is_seed: bool
    prompt_customized: bool
    can_delegate_to: list[str]
    created_at: datetime
    updated_at: datetime
