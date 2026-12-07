from pydantic import BaseModel


class GroupStat(BaseModel):
    name: str
    runs: int = 0
    tokens: int = 0
    wasted: int = 0


class ContextStat(BaseModel):
    name: str
    tokens: int


class DayStat(BaseModel):
    day: str
    tasks: int


class TopTask(BaseModel):
    id: int
    title: str
    tokens: int
    by_kind: dict[str, int]


class RouteStat(BaseModel):
    agent: str
    complexity: int
    model: str
    runs: int = 0
    succeeded: int = 0
    tokens: int = 0


class EfficiencyOut(BaseModel):
    days: int
    tokens: int
    wasted_tokens: int
    tasks_done: int
    tokens_per_done_task: int
    cache_hit_pct: float
    review_rounds_per_task: float
    by_agent: list[GroupStat]
    by_model: list[GroupStat]
    context_by_agent: list[ContextStat]
    done_by_day: list[DayStat]
    top_tasks: list[TopTask]
    router: list[RouteStat]
    advice: list[str]


class Standup(BaseModel):
    finished: list[str]
    working: list[str]
    blocked: list[str]
    next: list[str]


class ProjectHealth(BaseModel):
    id: int
    name: str
    health: int
    done: int
    total: int
    tokens_today: int
    standup: Standup


class OverviewOut(BaseModel):
    projects: list[ProjectHealth]
    pending_approvals: int
    tokens_today: int
    cost_today_usd: float
