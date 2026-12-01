"""Application settings. Everything configurable lives in the repo-root .env file."""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Postgres
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5433
    postgres_db: str = "agent_portal"
    postgres_user: str = "portal"
    postgres_password: str = ""
    postgres_test_db: str = "agent_portal_test"

    # Redis
    redis_host: str = "127.0.0.1"
    redis_port: int = 6380
    redis_db: int = 0

    # API
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: str = "http://127.0.0.1:3000,http://localhost:3000"

    # Paths (relative paths resolve against the repo root)
    # Empty = %LOCALAPPDATA%\AgentPortal\worktrees. Must NOT be inside a folder with a
    # CLAUDE.md/AGENTS.md (e.g. this repo): Claude Code loads those from parent folders.
    worktree_root: str = ""
    # Per-project dependency environments for the checks (venv, node_modules), outside
    # any repo. Empty = next to the worktree root (%LOCALAPPDATA%\AgentPortal\envs).
    env_root: str = ""
    run_dir: str = "./.run"
    # Default parent folder for new project repos (the form suggests <root>\<slug>).
    projects_root: str = ""

    # Claude Code CLI
    claude_bin: str = ""
    claude_max_parallel_runs: int = Field(default=1, ge=1)

    # Anthropic API (Phase 5)
    anthropic_api_key: str = ""

    # Budgets
    # All tokens of all runs per local day (input incl. cache reads/writes + output).
    daily_token_budget: int = 150_000
    daily_opus_token_budget: int = 300_000
    opus_over_budget_action: str = "approval"  # approval | sonnet

    log_level: str = "INFO"

    def database_url(self, db_name: str | None = None) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{db_name or self.postgres_db}"
        )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.redis_host}:{self.redis_port}/{self.redis_db}"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def resolve_path(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else (REPO_ROOT / p).resolve()

    def worktree_root_path(self) -> Path:
        if self.worktree_root.strip():
            return self.resolve_path(self.worktree_root.strip())
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
        return Path(base) / "AgentPortal" / "worktrees"

    def env_root_path(self) -> Path:
        if self.env_root.strip():
            return self.resolve_path(self.env_root.strip())
        return self.worktree_root_path().parent / "envs"


@lru_cache
def get_settings() -> Settings:
    return Settings()
