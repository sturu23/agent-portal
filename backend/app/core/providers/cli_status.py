"""Claude Code CLI health check. Makes no model calls.

Verified against https://code.claude.com/docs/en/cli-reference (2026-11-30):
- `claude -v` / `--version`: outputs the version number.
- `claude auth status`: shows auth status as JSON (`--text` for human-readable).
  Exit code 0 if logged in, 1 if not. Fields include `authMethod`
  (none | claude.ai | oauth_token | api_key | api_key_helper | third_party),
  `loginExpiresAt` (v2.1.318+) and `configDirectory` (v2.1.268+).
"""

import json
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.proc import CmdResult, run_cmd
from app.db.enums import AccountStatus

VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
# Only these fields of `auth status` are kept (no emails or tokens are stored).
AUTH_FIELDS = ("authMethod", "loginExpiresAt", "subscriptionType")


@dataclass
class CliStatus:
    installed: bool
    path: str | None = None
    version: str | None = None
    logged_in: bool = False
    auth_method: str | None = None
    login_expires_at: str | None = None
    subscription_type: str | None = None
    status: AccountStatus = AccountStatus.UNKNOWN
    error: str | None = None
    checked_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


def find_claude(configured: str | None) -> str | None:
    """Resolve the CLI executable: explicit CLAUDE_BIN first, then PATH."""
    if configured:
        p = Path(configured).expanduser()
        if p.is_file():
            return str(p)
        return shutil.which(configured)
    return shutil.which("claude")


def parse_version(out: str) -> str | None:
    m = VERSION_RE.search(out)
    return m.group(0) if m else None


def parse_auth(result: CmdResult) -> tuple[bool, dict[str, Any], str | None]:
    """Return (logged_in, kept_fields, error). Exit code is the source of truth."""
    if result.timed_out:
        return False, {}, "`claude auth status` timed out"
    data: dict[str, Any] = {}
    try:
        parsed = json.loads(result.out) if result.out else {}
        if isinstance(parsed, dict):
            data = {k: parsed[k] for k in AUTH_FIELDS if k in parsed}
    except json.JSONDecodeError:
        pass
    if result.code == 0:
        return True, data, None
    if result.code == 1:
        return False, data, None
    return False, data, (result.err or result.out or f"exit code {result.code}")[:500]


async def check_cli(configured_bin: str | None) -> CliStatus:
    path = find_claude(configured_bin)
    if path is None:
        return CliStatus(
            installed=False,
            status=AccountStatus.NOT_INSTALLED,
            error="claude CLI not found (set CLAUDE_BIN or add it to PATH)",
        )

    ver = await run_cmd([path, "--version"], limit_s=20)
    if ver.code != 0:
        return CliStatus(
            installed=True,
            path=path,
            status=AccountStatus.ERROR,
            error=(ver.err or ver.out or "`claude --version` failed")[:500],
        )
    st = CliStatus(installed=True, path=path, version=parse_version(ver.out))

    logged_in, data, err = parse_auth(await run_cmd([path, "auth", "status"], limit_s=20))
    st.logged_in = logged_in
    st.auth_method = data.get("authMethod")
    st.login_expires_at = data.get("loginExpiresAt")
    st.subscription_type = data.get("subscriptionType")
    st.error = err
    if err:
        st.status = AccountStatus.ERROR
    elif not logged_in or st.auth_method == "none":
        st.logged_in = False
        st.status = AccountStatus.NOT_LOGGED_IN
    else:
        st.status = AccountStatus.OK
    return st


class CachedCliStatus:
    """Caches the result for `ttl_s` seconds so the dashboard can poll cheaply."""

    def __init__(self, ttl_s: float = 60) -> None:
        self.ttl_s = ttl_s
        self._value: CliStatus | None = None
        self._at = 0.0

    async def get(self, configured_bin: str | None, refresh: bool = False) -> CliStatus:
        if refresh or self._value is None or time.monotonic() - self._at > self.ttl_s:
            self._value = await check_cli(configured_bin)
            self._at = time.monotonic()
        return self._value


cli_status_cache = CachedCliStatus()
