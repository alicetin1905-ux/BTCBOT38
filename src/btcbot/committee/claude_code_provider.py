"""Claude through the user's own Claude subscription (Pro), with the Claude Code program.

Every question starts ``claude -p`` once, without tools, settings, memory or files, in
an empty folder. The program uses the login the user made on this computer; this code
never sees, stores or logs it. API keys and addresses in the environment are not
passed on, so a question can never be billed to an API account by accident.

The subscription is shared with the user's own work, so no question is sent any more
once a set part of its limit is used, or when Claude reports paid extra usage.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from btcbot.committee.provider import AiAnswer, AiRequest, AiUsage, ProviderError

#: The version all behaviour below was checked with. Older ones may ignore a setting.
MIN_VERSION = (2, 1, 354)
SUBSCRIPTION_LOGINS = ("claude.ai", "oauth_token")
_TOOL = "StructuredOutput"  # how Claude Code returns an answer in a given format
_CHECK_SECONDS = 30.0

#: Everything of our environment that Claude Code may see.
_PASS_ON = (
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR",
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN",
    "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "NODE_EXTRA_CA_CERTS",
)  # fmt: skip
_SETTINGS = {
    "CLAUDE_CODE_MAX_RETRIES": "0",  # the committee retries, and counts every attempt
    "CLAUDE_CODE_DISABLE_REFUSAL_RETRY": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    # "@path" in a text would otherwise insert that file into the question.
    "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1",
    "CLAUDE_CODE_DISABLE_FILE_MENTIONS": "1",
    # The model gets the recorded question, not a description of this computer.
    "CLAUDE_CODE_DISABLE_ENVIRONMENT_INFO": "1",
    "CLAUDE_CODE_DISABLE_CURRENT_DATE": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
}


def find_binary() -> Path | None:
    """``claude`` on the PATH, or where its installer puts it."""
    found = shutil.which("claude")
    if found:
        return Path(found)
    usual = Path.home() / ".local" / "bin" / "claude"
    return usual if usual.is_file() else None


def _environment() -> dict[str, str]:
    return {k: os.environ[k] for k in _PASS_ON if k in os.environ} | _SETTINGS


def _run(binary: Path, *args: str) -> str:
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [str(binary), *args],
            env=_environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_CHECK_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ProviderError(f"Claude Code does not start: {type(e).__name__}") from e
    return done.stdout


class ClaudeCodeProvider:
    def __init__(
        self,
        binary: Path,
        version: str,
        max_use: Decimal,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.name = f"claude-code/{version}"
        self._binary = binary
        self._max_use = max_use
        self._clock = clock
        self._folder = tempfile.TemporaryDirectory(prefix="committee-")
        self._windows: dict[str, dict[str, Any]] = {}
        self._paid_extra = False

    @classmethod
    def open(cls, max_use: Decimal) -> ClaudeCodeProvider:
        """Check program, version and login, without asking the AI anything."""
        binary = find_binary()
        if binary is None:
            raise ProviderError("Claude Code is not installed on this computer")
        m = re.match(r"(\d+)\.(\d+)\.(\d+)", _run(binary, "--version"))
        if m is None:
            raise ProviderError("Claude Code does not report its version")
        if tuple(int(x) for x in m.groups()) < MIN_VERSION:
            need = ".".join(str(x) for x in MIN_VERSION)
            raise ProviderError(f"Claude Code {m[0]} is too old, {need} is needed: claude update")
        try:
            status = json.loads(_run(binary, "auth", "status"))
            logged_in, method = status["loggedIn"], status["authMethod"]
        except (ValueError, KeyError, TypeError) as e:
            raise ProviderError("Claude Code does not report its login") from e
        if logged_in is not True:
            raise ProviderError("Claude Code is not logged in: claude auth login")
        if method not in SUBSCRIPTION_LOGINS:
            raise ProviderError(f"Claude Code is logged in with {method}, not a subscription")
        return cls(binary, m[0], max_use)

    async def aclose(self) -> None:
        self._folder.cleanup()

    # ------------------------------------------------------------- limits
    @property
    def use(self) -> dict[str, float]:
        """Used part (0 to 1) of each subscription limit, as last reported."""
        return {
            k: float(w["utilization"])
            for k, w in sorted(self._windows.items())
            if isinstance(w.get("utilization"), int | float)
        }

    def _note(self, info: Any) -> None:
        if not isinstance(info, dict):
            return
        self._paid_extra = self._paid_extra or info.get("isUsingOverage") is True
        windows = info.get("unifiedWindows")
        if isinstance(windows, dict):
            self._windows |= {k: w for k, w in windows.items() if isinstance(w, dict)}

    def _closed(self) -> str | None:
        """Why the subscription may not be used now."""
        if self._paid_extra:
            return "Claude reports paid extra usage; the bot may only use the subscription itself"
        for name, used in self.use.items():
            resets = self._windows[name].get("resetsAt")
            over = isinstance(resets, int | float) and resets <= self._clock()
            if used >= self._max_use and not over:
                return (
                    f"{used:.0%} of the {name} limit is used, the bot stops at {self._max_use:.0%}"
                )
        return None

    # ------------------------------------------------------------ question
    def _command(self, r: AiRequest) -> list[str]:
        return [
            str(self._binary), "-p",
            "--model", r.model,
            "--effort", r.effort,
            "--system-prompt", r.system,
            "--json-schema", json.dumps(r.schema),
            "--output-format", "stream-json", "--verbose",
            "--max-turns", "1",
            "--tools", "",
            "--safe-mode", "--strict-mcp-config", "--disable-slash-commands", "--no-chrome",
            "--setting-sources", "",
            "--no-session-persistence",
        ]  # fmt: skip

    async def complete(self, request: AiRequest) -> AiAnswer:
        if why := self._closed():
            raise ProviderError(why, charged=False, exhausted=True)
        # The second lock on "@path": in JSON, \u0040 is the same character.
        question = f"{request.shared}\n\n{request.task}".replace("@", "\\u0040")
        try:
            process = await asyncio.create_subprocess_exec(
                *self._command(request),
                cwd=self._folder.name,
                env=_environment()
                | {
                    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(request.max_output_tokens),
                    "API_TIMEOUT_MS": str(int(request.timeout_seconds * 1000)),
                },
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as e:
            raise ProviderError(
                f"Claude Code does not start: {type(e).__name__}", charged=False
            ) from e
        try:
            out, err = await process.communicate(question.encode())
        finally:
            if process.returncode is None:  # out of time: do not leave it running
                process.kill()
                await process.wait()
        events = []
        for line in out.decode(errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
        for event in events:
            if event.get("type") == "rate_limit_event":
                self._note(event.get("rate_limit_info"))
        if not any(e.get("type") == "result" for e in events):
            said = err.decode(errors="replace").replace(str(Path.home()), "~").strip()[:300]
            raise ProviderError(
                f"Claude Code stopped without a result (exit {process.returncode}): {said}"
            )
        return read_answer(events, request.model)


def _count(usage: Any, key: str) -> int:
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if isinstance(value, int) and value > 0 else 0


def read_answer(events: list[dict[str, Any]], ordered_model: str) -> AiAnswer:
    """The answer in the output of one ``claude -p`` run, as the model gave it. Whether
    it is usable is decided by the committee, not by Claude Code."""
    result = [e for e in events if e.get("type") == "result"][-1]
    answers: list[Any] = []
    texts: list[str] = []
    models: list[str] = []
    request_id = error = None
    said = ""
    limited = False
    for e in events:
        if e.get("type") == "rate_limit_event":
            info = e.get("rate_limit_info") or {}
            limited = limited or (info.get("status") == "rejected" and "rateLimitType" in info)
        if e.get("type") != "assistant":
            continue
        message = e["message"]
        if message["model"] == "<synthetic>":  # written by Claude Code itself
            error = e.get("error") or "error"
            said = " ".join(b.get("text", "") for b in message["content"])[:300]
            continue
        models.append(message["model"])
        request_id = e.get("request_id") or request_id
        for block in message["content"]:
            if block["type"] == "tool_use" and block["name"] == _TOOL:
                answers.append(block["input"])
            elif block["type"] == "text":
                texts.append(block["text"])

    raw = result.get("usage")
    usage = AiUsage(
        input_tokens=_count(raw, "input_tokens"),
        output_tokens=_count(raw, "output_tokens"),
        cache_read_tokens=_count(raw, "cache_read_input_tokens"),
        cache_write_tokens=_count(raw, "cache_creation_input_tokens"),
    )
    different = sorted(set(models) - {ordered_model})
    text = texts[-1] if texts else ""
    stop = result.get("stop_reason")
    if stop == "refusal":
        pass
    elif error == "max_output_tokens":
        stop = "max_tokens"
    elif error is not None:
        status = result.get("api_error_status")
        raise ProviderError(
            f"{error}: {said}",
            retryable=not limited and (error == "rate_limit" or (status or 0) >= 500),
            charged=status is None or status >= 500,
            exhausted=limited,
        )
    elif len(answers) == 1:
        text, stop = json.dumps(answers[0], ensure_ascii=False), "end_turn"
    elif answers:
        text, stop = json.dumps(answers, ensure_ascii=False), "several answers"
    elif result.get("is_error") and not models:
        raise ProviderError(f"{result.get('subtype')}: {str(result.get('result'))[:300]}")
    return AiAnswer(text, stop, different[0] if different else ordered_model, usage, request_id)
