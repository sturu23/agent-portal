"""Scripted stand-ins for the provider (tests never spend tokens)."""

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from app.core import router
from app.core.providers.base import Outcome, RateLimit, RunRequest, RunResult, Step, Usage
from app.db.enums import StepType
from app.worker import pipeline

DONE_RESULT = {
    "status": "done",
    "summary": "Added hello.txt",
    "files_changed": ["hello.txt"],
    "next_steps": [],
    "knowledge_notes": "Created hello.txt as requested.",
}


@dataclass
class FakeProvider:
    """Scripted provider. Writes `write_file` into the worktree, emits two steps."""

    outcome: Outcome = Outcome.SUCCEEDED
    result: dict | None = field(default_factory=lambda: dict(DONE_RESULT))
    error: str | None = None
    write_file: str | None = "hello.txt"
    rate_limit: RateLimit | None = None
    wait_for_cancel: bool = False
    crash: bool = False
    complexity: int = 3
    cost_is_equivalent: bool = True  # False: behaves like the API fallback provider
    denials: list[str] = field(default_factory=list)  # tools / commands the CLI refused
    # Review runs: verdicts handed out in order (then "approved"); "notes" = approved with notes.
    verdicts: list[str] = field(default_factory=list)
    requests: list[RunRequest] = field(default_factory=list)  # developer runs
    helper_requests: list[RunRequest] = field(default_factory=list)
    review_requests: list[RunRequest] = field(default_factory=list)

    kind = "claude_code"

    async def run(self, req, on_step, should_cancel) -> RunResult:
        if req.result_schema is router.CLASSIFY_SCHEMA:
            self.helper_requests.append(req)
            score = {"status": "done", "complexity": self.complexity, "risk": "medium"}
            return RunResult(outcome=Outcome.SUCCEEDED, result={**score, "reason": "test"})
        if req.result_schema is pipeline.REVIEW_SCHEMA:
            self.review_requests.append(req)
            verdict = self.verdicts.pop(0) if self.verdicts else "approved"
            notes = [] if verdict == "approved" else ["hello.txt:1 say hello properly"]
            verdict = "approved" if verdict == "notes" else verdict
            review = {"status": verdict, "summary": f"{verdict}!", "notes": notes}
            return RunResult(
                outcome=Outcome.SUCCEEDED,
                result={**review, "missing_tests": False},
                usage=Usage(input=10, output=5),
            )
        self.requests.append(req)
        if self.crash:
            raise RuntimeError("boom")
        await on_step(Step(StepType.SYSTEM, input_excerpt="init"))
        if self.write_file:
            (Path(req.cwd) / self.write_file).write_text("hi\n", encoding="utf-8")
        await on_step(Step(StepType.TOOL_USE, tool_name="Write", input_excerpt="hello.txt"))
        if self.wait_for_cancel:
            for _ in range(200):
                if await should_cancel():
                    return RunResult(outcome=Outcome.CANCELLED, error="cancelled")
                await asyncio.sleep(0.05)
        return RunResult(
            outcome=self.outcome,
            error=self.error,
            result=self.result if self.outcome != Outcome.PROVIDER_ERROR else None,
            usage=Usage(input=100, output=50, cache_read=1000, cache_write=200),
            cost_usd=Decimal("0.0012"),
            cost_is_equivalent=self.cost_is_equivalent,
            num_turns=3,
            tool_calls=1,
            rate_limit=self.rate_limit,
            denials=list(self.denials),
        )
