"""Run external commands without depending on the event loop's subprocess support.

On Windows, uvicorn may run on a selector event loop, which cannot spawn subprocesses
via asyncio. Running `subprocess.run` in a thread works on every loop.
"""

import asyncio
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CmdResult:
    code: int
    out: str
    err: str
    timed_out: bool = False


def _run(
    args: list[str], cwd: str | None, limit_s: float, env: dict[str, str] | None = None
) -> CmdResult:
    try:
        p = subprocess.run(  # noqa: S603  (args are built by our code, never shell=True)
            args,
            cwd=cwd,
            env=env,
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


async def run_cmd(
    args: list[str],
    cwd: str | Path | None = None,
    limit_s: float = 15,
    env: dict[str, str] | None = None,
) -> CmdResult:
    return await asyncio.to_thread(_run, args, str(cwd) if cwd else None, limit_s, env)


EOF = object()


class StreamProc:
    """A subprocess whose stdout is read line by line by a thread (works on any event loop).

    Usage:
        p = StreamProc(args, cwd=..., stdin_text=...)
        await p.start()
        while (line := await p.next_line(wait_s=1)) is not EOF:
            if line is None: ...  # no output within `timeout` (tick for watchdogs)
        code = await p.wait()
    """

    def __init__(
        self,
        args: list[str],
        *,
        cwd: str | Path | None = None,
        stdin_text: str = "",
        env: dict[str, str] | None = None,
        stderr_tail_bytes: int = 4000,
    ) -> None:
        self.args = args
        self.cwd = str(cwd) if cwd else None
        self.stdin_text = stdin_text
        self.env = env
        self._stderr_tail_bytes = stderr_tail_bytes
        self._stderr = bytearray()
        self._queue: asyncio.Queue[object] = asyncio.Queue()
        self.proc: subprocess.Popen[bytes] | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.proc = await asyncio.to_thread(
            subprocess.Popen,  # args built by our code, never shell=True
            self.args,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        p = self.proc

        def feed_stdin() -> None:
            try:
                assert p.stdin is not None
                p.stdin.write(self.stdin_text.encode("utf-8"))
                p.stdin.close()
            except OSError:
                pass  # process exited early; its output/exit code tell why

        def read_stdout() -> None:
            assert p.stdout is not None
            for raw in p.stdout:
                loop.call_soon_threadsafe(
                    self._queue.put_nowait, raw.decode("utf-8", errors="replace").rstrip("\r\n")
                )
            loop.call_soon_threadsafe(self._queue.put_nowait, EOF)

        def read_stderr() -> None:
            assert p.stderr is not None
            for chunk in iter(lambda: p.stderr.read(4096), b""):
                self._stderr.extend(chunk)
                del self._stderr[: -self._stderr_tail_bytes]

        for fn in (feed_stdin, read_stdout, read_stderr):
            threading.Thread(target=fn, daemon=True).start()

    async def next_line(self, wait_s: float) -> str | None | object:
        """A line, None if nothing arrived within `wait_s` seconds, or EOF."""
        try:
            return await asyncio.wait_for(self._queue.get(), wait_s)
        except TimeoutError:
            return None

    def kill_tree(self) -> None:
        """Kill the process and all its children (the CLI spawns tool subprocesses)."""
        if self.proc is None or self.proc.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(  # noqa: S603
                ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            self.proc.kill()

    async def wait(self, limit_s: float = 30) -> int:
        assert self.proc is not None
        try:
            return await asyncio.to_thread(self.proc.wait, limit_s)
        except subprocess.TimeoutExpired:
            self.kill_tree()
            return await asyncio.to_thread(self.proc.wait, 10)

    @property
    def stderr_tail(self) -> str:
        return self._stderr.decode("utf-8", errors="replace").strip()
