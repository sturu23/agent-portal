# Claude Code CLI fixtures

Real `claude -p --output-format stream-json --verbose` output recorded with CLI 2.1.332
(model `claude-haiku-5-5`, task: fix `add()` in a one-file repo). Personal paths are replaced
(`C:\work\task` = the run's cwd). Used by provider/worker tests so they spend no tokens.

| File | Run |
|---|---|
| `dev_success.jsonl` | `--system-prompt` (replace mode), `--json-schema`: success with `structured_output` |
| `dev_success_append_bash_refused.jsonl` | `--append-system-prompt`: success; agent tried `Bash`, which was not in `--tools` |
| `error_max_turns.jsonl` | `--max-turns 1`: `result/error_max_turns`, exit 1 |
| `error_max_budget.jsonl` | `--max-budget-usd 0.0001`: `result/error_max_budget_usd`, exit 1 |

Notes: use `modelUsage` for token counts (top-level `usage` can be all zeros);
`total_cost_usd` is the list-price equivalent; `rate_limit_event` carries 5-hour / 7-day utilization.
