"""Seed definitions: the default agent team and global settings.

Bump SEED_PROMPT_VERSION when prompts in seed/prompts change; seeding then updates
prompts of seed agents the user has not customized.
"""

from dataclasses import dataclass, field
from decimal import Decimal

HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"
ALL_MODELS = [HAIKU, SONNET, OPUS]

SEED_PROMPT_VERSION = 7  # v7: CTO: small tasks, web research only for the researcher

# Claude Code tool names. Developer agents additionally get Bash limited to the
# `dev_commands` setting (see app.core.dev_tools).
READ_ONLY = ["Read", "Glob", "Grep"]
CODER = [*READ_ONLY, "Edit", "Write"]
WEB = ["WebSearch", "WebFetch"]


@dataclass(frozen=True)
class AgentSeed:
    key: str
    name: str
    role: str
    default_model: str
    enabled: bool
    allowed_tools: list[str]
    allowed_models: list[str] = field(default_factory=lambda: list(ALL_MODELS))
    can_delegate_to: list[str] = field(default_factory=list)
    max_turns: int = 12  # developers; CTO 3, reviewers 5
    max_tool_calls: int = 60
    max_output_tokens: int = 8000  # CLAUDE_CODE_MAX_OUTPUT_TOKENS per run
    timeout_s: int = 900
    max_cost_per_task_usd: Decimal | None = Decimal("2.00")


AGENTS: list[AgentSeed] = [
    AgentSeed(
        key="cto",
        name="CTO / Orchestrator",
        role="Turns goals into milestones and tasks, assigns agents, tracks progress, "
        "writes the daily standup.",
        default_model=SONNET,
        enabled=True,
        allowed_tools=READ_ONLY,
        can_delegate_to=[
            "backend_dev",
            "frontend_dev",
            "reviewer",
            "qa",
            "architect",
            "devops",
            "security",
            "researcher",
            "docs_writer",
            "data_analyst",
            "data_scientist",
        ],
        max_turns=3,
        max_output_tokens=8000,
    ),
    AgentSeed(
        key="backend_dev",
        name="Backend Developer",
        role="Backend code in the task worktree.",
        default_model=SONNET,
        enabled=True,
        allowed_tools=CODER,
        can_delegate_to=["qa"],
        max_turns=12,
        max_tool_calls=80,
    ),
    AgentSeed(
        key="frontend_dev",
        name="Frontend Developer",
        role="Frontend code in the task worktree.",
        default_model=SONNET,
        enabled=True,
        allowed_tools=CODER,
        can_delegate_to=["qa"],
        max_turns=12,
        max_tool_calls=80,
    ),
    AgentSeed(
        key="reviewer",
        name="Code Reviewer",
        role="Reviews diffs against acceptance criteria.",
        default_model=SONNET,
        enabled=True,
        allowed_tools=READ_ONLY,
        can_delegate_to=["qa"],
        max_turns=5,
        max_tool_calls=20,
        max_output_tokens=3000,
        timeout_s=300,
    ),
    AgentSeed(
        key="qa",
        name="QA Tester",
        role="Writes missing tests, Playwright e2e when needed.",
        default_model=SONNET,
        enabled=True,
        allowed_tools=CODER,
        max_turns=12,
    ),
    AgentSeed(
        key="architect",
        name="Architect",
        role="Structure, data models and API contracts before coding.",
        default_model=SONNET,
        enabled=False,
        allowed_tools=CODER,
        can_delegate_to=["backend_dev", "frontend_dev"],
        max_turns=12,
    ),
    AgentSeed(
        key="devops",
        name="DevOps",
        role="Docker, CI and deploy configs.",
        default_model=SONNET,
        enabled=False,
        allowed_tools=CODER,
    ),
    AgentSeed(
        key="security",
        name="Security Reviewer",
        role="Auth, secrets and injection checks on tasks labeled `sensitive`.",
        default_model=SONNET,
        enabled=False,
        allowed_tools=READ_ONLY,
        max_turns=5,
        max_tool_calls=25,
        max_output_tokens=3000,
        timeout_s=300,
    ),
    AgentSeed(
        key="researcher",
        name="Researcher",
        role="Market, libraries, competitors.",
        default_model=HAIKU,
        enabled=False,
        allowed_tools=[*READ_ONLY, *WEB],
        max_turns=12,
        max_output_tokens=3000,
        max_cost_per_task_usd=Decimal("0.50"),
    ),
    AgentSeed(
        key="docs_writer",
        name="Docs Writer",
        role="README, API docs, changelogs.",
        default_model=HAIKU,
        enabled=False,
        allowed_tools=CODER,
        max_turns=12,
        max_cost_per_task_usd=Decimal("0.50"),
    ),
    AgentSeed(
        key="data_analyst",
        name="Data Analyst",
        role="SQL and reports (read-only database role).",
        default_model=SONNET,
        enabled=False,
        allowed_tools=READ_ONLY,
        can_delegate_to=["data_scientist"],
    ),
    AgentSeed(
        key="data_scientist",
        name="Data Scientist",
        role="Modeling and forecasts.",
        default_model=SONNET,
        enabled=False,
        allowed_tools=CODER,
    ),
]

# Global settings (key -> default value). Seeding only inserts missing keys.
DEFAULT_SETTINGS: dict[str, object] = {
    "workers": {
        "paused": False,
        "paused_reason": None,
        # Set for automatic pauses (usage limit, daily budget); the worker resumes after it.
        "paused_until": None,
        "max_parallel_runs": 1,
        # Extra slots for quick changes (core/quick.py): they never wait behind plan work.
        "quick_slots": 1,
    },
    # Claude Code CLI provider. system_prompt_mode: "replace" (our prompt only; ~38% fewer
    # input tokens in the Phase 2 smoke test) or "append" (after Claude Code's own prompt).
    "provider": {"system_prompt_mode": "replace"},
    # Auto-pause the worker when Claude Pro usage (from the CLI's rate_limit_event) reaches
    # these percentages; it resumes after the window resets.
    "usage_limits": {"pause_at_five_hour_pct": 90, "pause_at_seven_day_pct": 85},
    "pipeline": {
        "max_review_rounds": 2,
        "max_check_attempts": 3,
        "provider_retry_attempts": 3,
        "provider_retry_backoff_s": [10, 60, 300],
        "check_timeout_s": 900,  # per check command
        # Haiku reviews tasks up to this complexity (null = always the reviewer's model).
        "cheap_review_max_complexity": 2,
        # Developer runs per task (reviews not counted), then one CTO triage, then blocked.
        "max_runs_per_task": 3,
        # Effective tokens (cache reads at 10%) a task may use, by complexity; then CTO triage.
        "task_token_budget": {"1": 150_000, "2": 150_000, "3": 200_000, "4": 350_000, "5": 500_000},
    },
    # Shell commands developer agents may run in their worktree (app.core.dev_tools).
    # prefix: the command with any arguments; exact: only exactly this command line.
    "dev_commands": {
        "enabled": True,
        "agents": ["backend_dev", "frontend_dev", "qa", "devops"],
        # Only specific tests (`portal-test file::test`, last 40 lines) and builds; no
        # installs, no lint, no whole suite: the checks run everything after the run.
        "prefix": ["portal-test", "npm run build"],
        "exact": [],
    },
    # Goal loop (autonomy 2a): when all tasks of a plan are closed, the CTO checks the goal
    # against what was built and either completes it or creates follow-up tasks.
    # triage: the CTO looks once at each task blocked by a real failure (autonomy 2b).
    "goals": {"verify": True, "max_goal_rounds": 2, "max_follow_up_tasks": 6, "triage": True},
    # Smoke check (autonomy 3): after a goal's tasks are merged, start the app and probe it.
    "smoke": {"enabled": True, "startup_timeout_s": 90, "probe_timeout_s": 20, "max_probes": 25},
    # Demo checkpoints: when a milestone or goal is done, a demo (Georgian summary by Haiku,
    # screenshots / API examples from the smoke run, results) and a live preview on request.
    "demos": {
        "enabled": True,
        "max_screenshots": 6,
        "summary_max_words": 150,
        "preview_minutes": 30,
    },
    # Pacing (autonomy 4): today's token allowance spreads the weekly Claude Pro usage over
    # the days until the reset; night hours (local) count `night_weight` times. The daily
    # cap in `budgets` stays the upper safety limit.
    "pacing": {
        "enabled": True,
        "night_start_hour": 22,
        "night_end_hour": 7,
        "night_weight": 2,
        "min_weekly_pct": 2,
    },
    # While the worker is paused by the Claude Pro usage limits, keep working through the
    # same CLI billed to ANTHROPIC_API_KEY (.env), up to `daily_usd_cap` per local day.
    "api_fallback": {"enabled": False, "daily_usd_cap": 5.0},
    # Autopilot: no plan / merge / cost / Opus approvals, the CTO decides goals. Only a CTO
    # triage escalation and a goal at max_goal_rounds ask me (app.core.autopilot).
    "autopilot": {"enabled": True},
    # Own initiative (app.core.initiative): when idle the CTO may start a goal by itself.
    # Stops at max_weekly_pct of the weekly Claude limit, so the rest stays for me.
    "initiative": {
        "enabled": False,
        "always": False,
        "max_weekly_pct": 50,
        "max_per_day": 2,
        "max_tasks": 3,
        "max_unseen_demos": 2,
    },
    # Knowledge wiki (app.core.wiki): the Librarian (Haiku) rewrites the project pages while
    # the team is idle, at most once a day per project.
    "wiki": {"enabled": False, "language": "Georgian"},
    "approvals": {
        "approve_plan": True,
        "approve_merge": True,
        "cost_threshold_tokens": 150_000,
    },
    "context": {
        "pack_token_cap": 6000,
        "kb_top_k": 4,
        "max_lessons_per_agent_project": 10,
        "memory_notes": 5,  # knowledge_notes of recently merged tasks shown to a developer
        "handoff_summary_max_words": 150,
    },
    "router": {
        "helper_model": HAIKU,
        "helper_max_output_tokens": 2000,  # Haiku helpers: scoring, demo summaries
        "rules": [
            {"name": "small/low-risk", "max_complexity": 2, "risk": ["low"], "model": HAIKU},
            {"name": "normal", "max_complexity": 4, "risk": ["low", "medium"], "model": SONNET},
            {
                "name": "hard/high-risk",
                "max_complexity": 5,
                "risk": ["low", "medium", "high"],
                "model": OPUS,
            },
        ],
        "escalation": {"fails_before_escalate": 2, "chain": [HAIKU, SONNET, OPUS]},
        "opus_over_budget_action": "approval",  # approval | sonnet
    },
    "budgets": {
        # null => use the value from .env
        "daily_token_budget": None,
        "daily_opus_token_budget": None,
    },
    "standup": {"enabled": True, "time": "09:00"},
    "health": {
        "weights": {
            "blocked": 10,
            "failed": 15,
            "overdue_milestone": 10,
            "budget_burn": 20,
            "review_rejection_rate": 15,
        },
    },
    # Equivalent-cost pricing (USD per million tokens), editable in Settings.
    # Left empty on purpose: the Claude Code CLI reports its own cost; fill in for the API.
    "pricing": {},
}
