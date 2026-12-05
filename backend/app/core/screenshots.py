"""Page screenshots for demos, with Playwright (no LLM, no tokens).

Uses the sync API in a worker thread (asyncio subprocesses fail on some Windows loops).
Playwright and its browser are optional: without them demos simply have no screenshots
(`python -m playwright install chromium --only-shell` installs the browser).
"""

from pathlib import Path
from typing import Any

VIEWPORT = {"width": 1280, "height": 800}
NAV_TIMEOUT_MS = 30_000
SETTLE_MS = 1_200  # let client-side rendering finish after `load`


def shoot(
    base_url: str, paths: list[str], out_dir: Path, prefix: str
) -> tuple[list[dict[str, Any]], str]:
    """Screenshot each page. Returns ([{path, file, title}], note about what went wrong)."""
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], "no screenshots: Playwright is not installed"
    shots: list[dict[str, Any]] = []
    failed: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_page(viewport=VIEWPORT)
                for n, path in enumerate(paths, 1):
                    try:
                        page.goto(base_url + path, wait_until="load", timeout=NAV_TIMEOUT_MS)
                        page.wait_for_timeout(SETTLE_MS)
                        name = f"{prefix}-{n}.png"
                        page.screenshot(path=str(out_dir / name))
                        shots.append({"path": path, "file": name, "title": page.title()[:120]})
                    except PlaywrightError as e:
                        failed.append(f"{path} ({str(e).splitlines()[0][:80]})")
            finally:
                browser.close()
    except PlaywrightError as e:
        return shots, f"no screenshots: {str(e).splitlines()[0][:200]}"
    return shots, ("screenshot failed for " + ", ".join(failed)) if failed else ""
