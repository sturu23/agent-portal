"""Repo map for a developer run (built by code, no LLM): a short summary and the file list.

Given up front so agents read only what they need instead of spending turns on
`ls` / `cat README …`. The summary is the project description, else the README's first
paragraph; the files are the tracked ones (`git ls-files`) with line counts (so the agent
can Read line ranges). Large repos get folders with file counts instead.
"""

import asyncio
from collections import Counter
from pathlib import Path

from app.core.proc import run_cmd

MAX_FILES = 150
SUMMARY_CHARS = 400
COUNT_MAX_BYTES = 400_000  # line counts only for files up to this size
README_NAMES = ("README.md", "README.rst", "README.txt", "README")


def readme_summary(root: Path) -> str:
    """The first prose paragraph of the README (headings, badges and code skipped)."""
    for name in README_NAMES:
        path = root / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        in_code = False
        para: list[str] = []
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("```"):
                in_code = not in_code
                continue
            if in_code or s.startswith(("#", "![", "[![", "<", "---", "===")):
                if para:
                    break
                continue
            if not s:
                if para:
                    break
                continue
            para.append(s)
        return " ".join(para)[:SUMMARY_CHARS]
    return ""


def _lines(path: Path) -> int | None:
    try:
        if path.stat().st_size > COUNT_MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None  # binary
    return data.count(b"\n") + (0 if not data or data.endswith(b"\n") else 1)


def render(root: Path, files: list[str], summary: str) -> str:
    head = f"Repo map ({len(files)} tracked files)"
    parts = [f"{head}. {summary}" if summary else f"{head}."]
    if len(files) <= MAX_FILES:
        rows = []
        for f in files:
            n = _lines(root / f)
            rows.append(f"{f} ({n} lines)" if n is not None else f)
        parts.append("\n".join(rows))
    else:
        top = Counter(f.split("/", 2)[0] + ("/" if "/" in f else "") for f in files)
        sub = Counter("/".join(f.split("/")[:2]) + "/" for f in files if f.count("/") >= 2)
        rows = []
        for name, n in sorted(top.items()):
            rows.append(f"{name} ({n} files)" if name.endswith("/") else name)
            rows += [f"  {s} ({c})" for s, c in sorted(sub.items()) if s.startswith(name)][:12]
        parts.append("\n".join(rows[:MAX_FILES]))
    return "\n".join(parts)


async def build(root: Path, description: str | None = None) -> str:
    res = await run_cmd(["git", "ls-files"], cwd=root)
    files = [f for f in res.out.splitlines() if f.strip()] if res.code == 0 else []
    summary = (description or "").strip()[:SUMMARY_CHARS] or await asyncio.to_thread(
        readme_summary, root
    )
    return await asyncio.to_thread(render, root, files, summary)
