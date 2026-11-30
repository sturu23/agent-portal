"""Run external commands without depending on the event loop's subprocess support.

On Windows, uvicorn may run on a selector event loop, which cannot spawn subprocesses
via asyncio. Running `subprocess.run` in a thread works on every loop.
"""

import asyncio
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CmdResult:
    code: int
    out: str
    err: str
    timed_out: bool = False


def _run(args: list[str], cwd: str | None, limit_s: float) -> CmdResult:
    try:
        p = subprocess.run(  # noqa: S603  (args are built by our code, never shell=True)
            args,
            cwd=cwd,
            capture_output=True,
            timeout=limit_s,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return CmdResult(code=-1, out="", err=f"timed out after {limit_s}s", timed_out=True)
    except OSError as e:
        return CmdResult(code=-1, out="", err=str(e))
    return CmdResult(
        code=p.returncode,
        out=p.stdout.decode("utf-8", errors="replace").strip(),
        err=p.stderr.decode("utf-8", errors="replace").strip(),
    )


async def run_cmd(args: list[str], cwd: str | Path | None = None, limit_s: float = 15) -> CmdResult:
    return await asyncio.to_thread(_run, args, str(cwd) if cwd else None, limit_s)
