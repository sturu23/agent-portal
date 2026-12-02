"""Stand-in for the `claude` CLI in tests: replays a recorded stream-json fixture.

Env: FAKE_FIXTURE (path), FAKE_DELAY (seconds between lines), FAKE_HANG=1 (sleep after
the output instead of exiting), FAKE_TOOL_SPAM=n (emit n tool_use lines first),
FAKE_ARGS_OUT / FAKE_STDIN_OUT / FAKE_ENV_OUT (files to write received args / stdin /
environment to), FAKE_EXIT.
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
