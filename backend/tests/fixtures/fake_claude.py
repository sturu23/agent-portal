"""Stand-in for the `claude` CLI in tests: replays a recorded stream-json fixture.

Env: FAKE_FIXTURE (path), FAKE_DELAY (seconds between lines), FAKE_HANG=1 (sleep after
the output instead of exiting), FAKE_TOOL_SPAM=n (emit n tool_use lines first),
FAKE_ARGS_OUT / FAKE_STDIN_OUT / FAKE_ENV_OUT (files to write received args / stdin /
environment to), FAKE_EXIT, FAKE_MIN_OUTPUT_TOKENS=n (fail like the real CLI when
CLAUDE_CODE_MAX_OUTPUT_TOKENS < n), FAKE_TOKENS_LOG (file: one line per run with that value).
"""

import json
import os
import sys
import time

stdin = sys.stdin.read()
if os.environ.get("FAKE_ARGS_OUT"):
    with open(os.environ["FAKE_ARGS_OUT"], "w", encoding="utf-8") as f:
        json.dump(sys.argv[1:], f)
if os.environ.get("FAKE_ENV_OUT"):
    with open(os.environ["FAKE_ENV_OUT"], "w", encoding="utf-8") as f:
        json.dump(dict(os.environ), f)
if os.environ.get("FAKE_STDIN_OUT"):
    with open(os.environ["FAKE_STDIN_OUT"], "w", encoding="utf-8") as f:
        f.write(stdin)

limit = os.environ.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "")
if os.environ.get("FAKE_TOKENS_LOG"):
    with open(os.environ["FAKE_TOKENS_LOG"], "a", encoding="utf-8") as f:
        f.write(limit + "\n")
if int(os.environ.get("FAKE_MIN_OUTPUT_TOKENS", "0")) > int(limit or 0):
    error = (
        f"API Error: Claude's response exceeded the {limit} output token maximum. To configure "
        "this behavior, set the CLAUDE_CODE_MAX_OUTPUT_TOKENS environment variable."
    )
    usage = {"claude-haiku-5-5": {"inputTokens": 100, "outputTokens": int(limit or 0)}}
    final = {"type": "result", "subtype": "success", "is_error": True, "result": error,
             "num_turns": 1, "total_cost_usd": 0.001, "modelUsage": usage}  # fmt: skip
    print(json.dumps(final), flush=True)
    sys.exit(1)

delay = float(os.environ.get("FAKE_DELAY", "0"))
for i in range(int(os.environ.get("FAKE_TOOL_SPAM", "0"))):
    block = {"type": "tool_use", "id": f"t{i}", "name": "Read", "input": {"file_path": "x"}}
    print(json.dumps({"type": "assistant", "message": {"content": [block]}}), flush=True)
    time.sleep(delay)

fixture = os.environ.get("FAKE_FIXTURE")
if fixture:
    with open(fixture, encoding="utf-8") as f:
        for line in f:
            sys.stdout.write(line)
            sys.stdout.flush()
            time.sleep(delay)

if os.environ.get("FAKE_HANG"):
    time.sleep(600)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
