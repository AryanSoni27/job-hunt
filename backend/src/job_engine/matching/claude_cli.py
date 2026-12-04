"""Claude Code CLI client (M9).

Runs ``claude -p`` (print mode) on the user's existing Claude subscription. It
never calls the Anthropic API from Python and never needs an API key:
``ANTHROPIC_API_KEY`` / ``ANTHROPIC_AUTH_TOKEN`` are removed from the child
environment so the CLI cannot switch to API billing.

The CLI runs in an empty temporary directory with every tool, MCP server, slash
command and project/user setting disabled: it only reads the prompt (stdin) and
answers with JSON.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from job_engine.config.settings import ClaudeCliConfig

logger = logging.getLogger(__name__)

_STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                 "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")
_USAGE_LIMIT = re.compile(
    r"usage limit|limit reached|rate[ _-]?limit|too many requests|out of (?:extra )?usage"
    r"|hit your limit|429|overloaded", re.I)
_RESET_EPOCH = re.compile(r"limit reached\|(\d{9,11})", re.I)
_NOT_LOGGED_IN = re.compile(r"not logged in|please run /login|invalid api key|authentication|"
                            r"oauth token|unauthori[sz]ed", re.I)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


class ClaudeError(Exception):
    """Base class. ``kind`` is stored on queue tasks."""

    kind = "error"


class ClaudeUnavailable(ClaudeError):
    """CLI disabled, not installed or not logged in: nothing can be evaluated now."""

    kind = "unavailable"


class ClaudeUsageLimit(ClaudeError):
    """Subscription usage limit reached: stop and retry after ``retry_at``."""

    kind = "usage_limit"

    def __init__(self, message: str, retry_at: datetime) -> None:
        super().__init__(message)
        self.retry_at = retry_at


class ClaudeTimeout(ClaudeError):
    kind = "timeout"


class ClaudeFailed(ClaudeError):
    kind = "cli_error"


class ClaudeMalformed(ClaudeError):
    """The CLI answered, but not with the JSON we asked for."""

    kind = "malformed_output"


@dataclass
class CliResponse:
    data: Any  # parsed JSON answer
    model: str | None = None  # resolved model id reported by the CLI
    meta: dict[str, Any] = field(default_factory=dict)


Runner = Callable[..., subprocess.CompletedProcess[str]]


class ClaudeCli:
    def __init__(self, cfg: ClaudeCliConfig, *, runner: Runner = subprocess.run,
                 which: Callable[[str], str | None] = shutil.which,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.cfg = cfg
        self._runner = runner
        self._which = which
        self._now = now

    def executable(self) -> str | None:
        return self._which(self.cfg.command) if self.cfg.enabled else None

    def available(self) -> bool:
        return self.executable() is not None

    def command(self, exe: str, system_prompt: str, schema: dict[str, Any] | None) -> list[str]:
        cmd = [exe, "-p", "--output-format", "json", "--model", self.cfg.model,
               "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands",
               "--setting-sources", "", "--system-prompt", system_prompt]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema, separators=(",", ":"))]
        return cmd + ["--tools", ""]  # variadic option last: no tools at all

    def run(self, prompt: str, *, system_prompt: str, schema: dict[str, Any] | None = None) -> CliResponse:
        if not self.cfg.enabled:
            raise ClaudeUnavailable("Claude CLI is disabled in settings (claude.enabled=false)")
        exe = self.executable()
        if exe is None:
            raise ClaudeUnavailable(f"Claude CLI '{self.cfg.command}' not found on PATH")
        env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_ENV}
        with tempfile.TemporaryDirectory(prefix="job-engine-claude-") as workdir:
            try:
                proc = self._runner(
                    self.command(exe, system_prompt, schema), input=prompt, capture_output=True,
                    text=True, encoding="utf-8", errors="replace", timeout=self.cfg.timeout_seconds,
                    cwd=workdir, env=env, check=False,
                )
            except subprocess.TimeoutExpired:
                raise ClaudeTimeout(f"Claude CLI timed out after {self.cfg.timeout_seconds:g}s") from None
            except FileNotFoundError:
                raise ClaudeUnavailable(f"Claude CLI '{exe}' could not be started") from None
            except OSError as exc:
                raise ClaudeFailed(f"Claude CLI could not be started: {exc.__class__.__name__}") from None
        return self._parse(proc)

    def _limit(self, text: str) -> ClaudeUsageLimit:
        m = _RESET_EPOCH.search(text)
        if m:
            retry_at = datetime.fromtimestamp(int(m.group(1)), tz=timezone.utc)
        else:
            retry_at = self._now() + timedelta(minutes=self.cfg.usage_limit_cooldown_minutes)
        return ClaudeUsageLimit(f"Claude usage limit reached; retry after {retry_at.isoformat()}", retry_at)

    def _parse(self, proc: subprocess.CompletedProcess[str]) -> CliResponse:
        stdout, stderr = (proc.stdout or "").strip(), (proc.stderr or "").strip()
        envelope: dict[str, Any] | None = None
        try:
            parsed = json.loads(stdout) if stdout else None
            envelope = parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            envelope = None
        result_text = str(envelope.get("result") or "") if envelope else stdout
        if proc.returncode != 0 or (envelope and envelope.get("is_error")):
            detail = f"{result_text}\n{stderr}"[:2000]
            if _USAGE_LIMIT.search(detail):
                raise self._limit(detail)
            if _NOT_LOGGED_IN.search(detail):
                raise ClaudeUnavailable("Claude CLI is not logged in (run `claude` once and log in)")
            raise ClaudeFailed(f"Claude CLI failed (exit {proc.returncode}): {_short(detail)}")
        if envelope is None:
            raise ClaudeMalformed(f"CLI output is not the expected JSON envelope: {_short(stdout)}")
        meta = {k: envelope.get(k) for k in ("duration_ms", "num_turns", "session_id", "subtype")
                if k in envelope}
        model = None
        usage = envelope.get("modelUsage")
        if isinstance(usage, dict) and usage:
            model = max(usage, key=lambda k: (usage[k] or {}).get("outputTokens", 0)
                        if isinstance(usage[k], dict) else 0)
        structured = envelope.get("structured_output")
        if structured is not None:
            return CliResponse(structured, model, meta)
        text = _FENCE.sub("", result_text.strip())
        try:
            return CliResponse(json.loads(text), model, meta)
        except json.JSONDecodeError:
            raise ClaudeMalformed(f"answer is not valid JSON: {_short(text)}") from None


def _short(text: str, limit: int = 300) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."
