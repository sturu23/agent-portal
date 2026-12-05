"""`portal-test`: the only way developer agents run tests (stdlib only; runs in their shell).

    portal-test tests/test_api.py::test_create [more files or tests] [pytest / runner options]

Needs at least one test file or `file::test`; never a directory or the whole suite (the
portal's checks run the full suite after the agent finishes). Python files run with pytest,
`*.test.*` / `*.spec.*` files with the project's `npm test`. Prints only the last
`TAIL_LINES` lines of the output and exits with the runner's code.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TAIL_LINES = 40
JS_TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")
USAGE = (
    "usage: portal-test <test file or file::test> [...] [options]\n"
    "Run only the tests for your change, e.g. portal-test tests/test_api.py::test_create.\n"
    "Directories and the whole suite are not allowed: the portal runs all checks after you "
    "finish."
)


# Options whose value is the next argument (not a test selector).
VALUE_OPTIONS = frozenset(
    {
        "-k",
        "-m",
        "-p",
        "-o",
        "-W",
        "-c",
        "--tb",
        "--maxfail",
        "--durations",
        "--deselect",
        "--ignore",
        "--rootdir",
        "--testNamePattern",
        "-t",
    }  # fmt: skip
)


def selectors(args: list[str]) -> list[str]:
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-"):
            skip = a in VALUE_OPTIONS
        else:
            out.append(a)
    return out


def check(args: list[str], cwd: Path) -> tuple[str | None, str]:
    """(error, kind): kind is "python" or "js"."""
    sel = selectors(args)
    if not sel:
        return "name at least one test file or file::test", ""
    kinds = set()
    for s in sel:
        path = cwd / s.split("::", 1)[0]
        if not path.is_file():
            if path.is_dir():
                return f"'{s}' is a directory: name test files or tests", ""
            return f"'{s}' is not a test file in this worktree", ""
        if path.suffix == ".py":
            kinds.add("python")
        elif JS_TEST.search(path.name):
            kinds.add("js")
        else:
            return f"'{s}' is not a test file (*.py, *.test.ts, *.spec.js …)", ""
    if len(kinds) > 1:
        return "run Python and JavaScript tests separately", ""
    return None, kinds.pop()


def command(args: list[str], kind: str) -> list[str]:
    if kind == "python":
        python = shutil.which("python") or sys.executable
        return [python, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", *args]
    npm = shutil.which("npm") or "npm"
    return [npm, "test", "--", *args]


def tail(text: str, n: int = TAIL_LINES) -> str:
    lines = text.rstrip("\n").splitlines()
    if len(lines) <= n:
        return "\n".join(lines)
    return f"… ({len(lines) - n} earlier lines hidden)\n" + "\n".join(lines[-n:])


BACKEND_DIR = Path(__file__).resolve().parents[2]  # for `python -m app.core.env_sync`


def sync_env() -> tuple[int, str]:
    """Install dependencies whose manifest changed (requirements.txt, package.json) into
    the project env, through the portal (`app.core.env_sync`). (exit code, message)."""
    if not os.environ.get("PORTAL_PROJECT"):
        return 0, ""
    env = {**os.environ, "PYTHONPATH": str(BACKEND_DIR)}
    proc = subprocess.run(
        [sys.executable, "-m", "app.core.env_sync"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    return proc.returncode, tail((proc.stdout or "") + (proc.stderr or ""), 15)


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE)
        return 2
    error, kind = check(argv, Path.cwd())
    if error:
        print(f"portal-test: {error}\n{USAGE}")
        return 2
    code, message = sync_env()
    if message:
        print(f"portal-test: {message}")
    if code != 0:
        print("portal-test: tests not run. Finish with status blocked and name the package.")
        return code
    env = {**os.environ, "CI": "1"}  # JS runners: no watch mode
    proc = subprocess.run(
        command(argv, kind),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    print(tail((proc.stdout or "") + (proc.stderr or "")))
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
