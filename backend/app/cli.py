"""`portal`: quick changes from the terminal (talks to the portal API; stdlib HTTP only).

    portal "<instruction>"   quick change in the project of the current folder, followed live
    portal status            worker, running runs, recent quick changes
    portal log <task>        a task's runs, events and the last run's steps

Options: -p/--project <id|slug> (instead of the current folder), --no-wait (don't follow).
Ctrl+C while following detaches; the change keeps running in the portal.
"""

import argparse
import contextlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

POLL_S = 1.5
COMMANDS = ("status", "log", "run", "help")


class ApiError(Exception):
    pass


class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                raw = res.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            with contextlib.suppress(ValueError, AttributeError):
                detail = json.loads(detail).get("detail", detail)
            raise ApiError(f"{e.code}: {detail}") from None
        except (urllib.error.URLError, OSError) as e:
            raise ApiError(f"portal API not reachable at {self.base} ({e})") from None
        return json.loads(raw) if raw else None

    def get(self, path: str) -> Any:
        return self._call("GET", path)

    def post(self, path: str, body: Any = None) -> Any:
        return self._call("POST", path, body)


def api_base() -> str:
    from app.config import get_settings  # .env of the portal repo, wherever I run this

    s = get_settings()
    return os.environ.get("PORTAL_API_URL") or f"http://{s.api_host}:{s.api_port}"


# --- formatting ------------------------------------------------------------------------------


def tokens(n: int | None) -> str:
    if n is None:
        return "-"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    s = int(round(seconds))
    return f"{s}s" if s < 60 else f"{s // 60}m {s % 60:02d}s"


def model(name: str) -> str:
    return name.removeprefix("claude-").rsplit("-", 2)[0] if name.count("-") >= 3 else name


def run_line(r: dict[str, Any]) -> str:
    secs = r["duration_ms"] / 1000 if r.get("duration_ms") else None
    return (
        f"run #{r['id']:<5} {r['kind']:<8} {model(r['model']):<7} {r['status']:<10} "
        f"{tokens(r['tokens']):>7} tok  {r.get('num_turns') or 0:>3} rounds  {duration(secs)}"
    )


def summary(q: dict[str, Any]) -> str:
    end = {
        "merged": f"merged {(q.get('merged_sha') or '')[:8]}",
        "converted": f"too big: planned as a goal (plan #{q.get('plan_id')})",
    }.get(q["stage"], q["stage"] + (f": {q['blocked_reason']}" if q.get("blocked_reason") else ""))
    return (
        f"#{q['id']} {end} in {duration(q['elapsed_s'])} · {tokens(q['effective_tokens'])} "
        f"effective tokens ({tokens(q['tokens'])} total)"
    )


def out(line: str = "") -> None:
    print(line, flush=True)


# --- project of the current folder -----------------------------------------------------------


def _norm(p: str | Path) -> str:
    return os.path.normcase(str(Path(p).resolve()))


def find_project(projects: list[dict[str, Any]], cwd: Path, wanted: str | None) -> dict[str, Any]:
    if wanted:
        for p in projects:
            if str(p["id"]) == wanted or p["slug"] == wanted or p["name"].lower() == wanted.lower():
                return p
        raise ApiError(f"no project '{wanted}'")
    here = _norm(cwd)
    best: tuple[int, dict[str, Any]] | None = None
    for p in projects:
        root = _norm(p["repo_path"])
        if (here == root or here.startswith(root.rstrip(os.sep) + os.sep)) and (
            best is None or len(root) > best[0]
        ):
            best = (len(root), p)
    if best is None:
        names = ", ".join(f"{p['slug']} ({p['repo_path']})" for p in projects) or "none"
        raise ApiError(f"this folder is not in a portal project. Projects: {names}. Use -p.")
    return best[1]


# --- commands --------------------------------------------------------------------------------


def follow(api: Api, task_id: int) -> dict[str, Any]:
    """Print stage changes and the agent's steps until the change is finished."""
    stage = step = None
    while True:
        q = api.get(f"/api/quick/{task_id}")
        clock = f"[{duration(q['elapsed_s']):>7}]"
        if q["stage"] != stage:
            stage = q["stage"]
            out(f"{clock} {stage}")
        if q.get("last_step") and q["last_step"] != step:
            step = q["last_step"]
            out(f"{' ' * len(clock)}   · {step[:110]}")
        if q["finished"]:
            return q
        time.sleep(POLL_S)


def cmd_quick(api: Api, instruction: str, project: str | None, wait: bool) -> int:
    p = find_project(api.get("/api/projects"), Path.cwd(), project)
    w = api.get("/api/worker")
    q = api.post(f"/api/projects/{p['id']}/quick", {"instruction": instruction})
    out(f"Quick change #{q['id']} for {p['name']}: {q['title']}")
    if w.get("paused"):
        out(f"! worker paused ({w.get('paused_reason')}): it starts when the worker resumes")
    if not wait:
        out(f"Follow it with: portal log {q['id']}")
        return 0
    try:
        q = follow(api, q["id"])
    except KeyboardInterrupt:
        out(f"\nDetached; #{q['id']} keeps running. portal log {q['id']}")
        return 130
    out(summary(q))
    return 0 if q["stage"] in ("merged", "converted") else 1


def cmd_status(api: Api, project: str | None) -> int:
    w = api.get("/api/worker")
    state = f"paused ({w.get('paused_reason')})" if w["paused"] else "running"
    out(
        f"Worker {state} · today {tokens(w['tokens_today'])} of {tokens(w['today_allowance'])} "
        f"tokens"
    )
    for r in w["running"]:
        out(f"  ▶ #{r['task_id']} {r['task_title'][:60]} · {r['agent_name']} ({model(r['model'])})")
    projects = api.get("/api/projects")
    try:
        p = find_project(projects, Path.cwd(), project)
    except ApiError:
        p = None
    items = api.get("/api/quick?limit=8" + (f"&project_id={p['id']}" if p else ""))
    where = f" in {p['name']}" if p else ""
    out(f"\nQuick changes{where}:" if items else "\nNo quick changes yet.")
    for q in items:
        done = "" if q["finished"] else " …"
        out(
            f"  #{q['id']:<5} {q['stage']:<10} {duration(q['elapsed_s']):>7} "
            f"{tokens(q['effective_tokens']):>7} eff  {q['title'][:55]}{done}"
        )
    return 0


def cmd_log(api: Api, task_id: int, steps: int) -> int:
    q = api.get(f"/api/quick/{task_id}")
    out(f"#{q['id']} {q['title']}")
    out(f"status {q['status']} · stage {q['stage']}")
    out(summary(q))
    if q.get("blocked_reason"):
        out(f"blocked: {q['blocked_reason']}")
    if q["runs"]:
        out("\nRuns:")
        for r in q["runs"]:
            out("  " + run_line(r))
    events = api.get(f"/api/events?task_id={task_id}&limit=40")
    if events:
        out("\nEvents:")
        for e in reversed(events):
            out(f"  {e['ts'][11:19]}  {e['message'][:140]}")
    if q["runs"] and steps:
        last = api.get(f"/api/runs/{q['runs'][-1]['id']}")
        shown = [s for s in last.get("steps") or [] if s["type"] in ("text", "tool_use")][-steps:]
        if shown:
            out(f"\nLast {len(shown)} steps of run #{last['id']}:")
            for s in shown:
                text = s.get("output_excerpt") or s.get("input_excerpt") or ""
                head = s["tool_name"] if s["type"] == "tool_use" else "text"
                out(f"  {head}: {' '.join(text.split())[:130]}")
    return 0


def parse(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="portal",
        description='Quick changes from the terminal. portal "<instruction>" | status | log <task>',
    )
    ap.add_argument("words", nargs="*", help='"<instruction>", status, or log <task>')
    ap.add_argument("-p", "--project", help="project id, slug or name (default: current folder)")
    ap.add_argument("--no-wait", action="store_true", help="queue the change and return")
    ap.add_argument("--steps", type=int, default=12, help="log: steps of the last run to show")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None, api: Api | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parse(sys.argv[1:] if argv is None else argv)
    words = args.words
    if not words or words[0] == "help":
        parse(["-h"])
        return 0
    api = api or Api(api_base())
    try:
        if words[0] == "status" and len(words) == 1:
            return cmd_status(api, args.project)
        if words[0] == "log" and len(words) == 2 and words[1].lstrip("#").isdigit():
            return cmd_log(api, int(words[1].lstrip("#")), args.steps)
        if words[0] == "run":
            words = words[1:]
        instruction = " ".join(words).strip()
        if not instruction:
            out('Usage: portal "<instruction>"')
            return 2
        return cmd_quick(api, instruction, args.project, not args.no_wait)
    except ApiError as e:
        print(f"portal: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
