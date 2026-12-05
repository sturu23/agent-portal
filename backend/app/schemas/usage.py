from datetime import datetime

from pydantic import BaseModel, Field


class UsagePoint(BaseModel):
    at: datetime
    seven_day_pct: float | None
    five_hour_pct: float | None


class UsageWindow(BaseModel):
    pct: float | None = Field(description="Used % of the window (Claude Pro), None = unknown")
    resets_at: datetime | None
    pause_at_pct: float | None = Field(description="The worker pauses at this % (null = off)")


class UsageShare(BaseModel):
    portal_pct: float | None = Field(description="Estimated % of the 7-day window from agents")
    other_pct: float | None = Field(description="The rest: my own Claude Code / claude.ai use")
    portal_tokens: int
    note: str


class UsageOut(BaseModel):
    five_hour: UsageWindow
    seven_day: UsageWindow
    checked_at: datetime | None = Field(description="When the shown values were reported")
    freshness_note: str
    allowance_used: int = Field(description="Tokens used today")
    allowance_total: int = Field(description="Today's allowance (tokens)")
    allowance_paced: bool
    allowance_note: str
    history: list[UsagePoint] = Field(description="Reported values of the last 7 days")
    share: UsageShare
