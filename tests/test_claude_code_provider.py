"""Claude Code as provider, against a stand-in program (test-only).

The output lines have the form that Claude Code 2.1.354 really printed when it talked
to a local stand-in server; no account was involved. See TEST_REPORT.md, Phase 7.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from btcbot.committee import claude_code_provider as cc
from btcbot.committee.__main__ import main
from btcbot.committee.claude_code_provider import ClaudeCodeProvider, read_answer
from btcbot.committee.engine import Committee
from btcbot.committee.provider import AiAnswer, AiRequest, AiUsage, ProviderError
from btcbot.committee.providers import open_provider
from btcbot.committee.replay import verify
from btcbot.contracts.committee import AgentRole, CallStage, CallStatus, canonical_json
from btcbot.contracts.committee import CommitteeOutcome as O
from btcbot.contracts.common import SignalAction
from btcbot.storage.committee_repo import CommitteeRepository
from btcbot.storage.db import connect
from tests.committee_helpers import MODEL, NOW, ai_cfg, answer, make_snapshot

USAGE = {
    "input_tokens": 1000,
    "output_tokens": 50,
    "cache_read_input_tokens": 200,
    "cache_creation_input_tokens": 100,
}
LATER = 4_000_000_000


def said(content: list[dict[str, Any]], model: str = MODEL, **over: Any) -> dict[str, Any]:
    message = {"model": model, "content": content, "stop_reason": None}
    return {"type": "assistant", "message": message, "request_id": "req_1", **over}


def tool(value: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": "t", "name": "StructuredOutput", "input": value}


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def failed(error: str, message: str) -> dict[str, Any]:
    return said([text(message)], "<synthetic>", error=error)


def result(**over: Any) -> dict[str, Any]:
    base = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "stop_reason": "tool_use",
        "api_error_status": None,
        "result": "",
        "usage": USAGE,
    }
    return {**base, **over}


def limits(used: float = 0.1, status: str = "allowed", **over: Any) -> dict[str, Any]:
    windows = {"five_hour": {"utilization": used, "resetsAt": LATER}}
    info = {"status": status, "isUsingOverage": False, "unifiedWindows": windows, **over}
    return {"type": "rate_limit_event", "rate_limit_info": info}


GOOD = [
    {"type": "system", "subtype": "init"},
    said([tool({"a": "é"})]),
    limits(),
    result(),
]
NOTHING = {k: 0 for k in USAGE}


# --------------------------------------------------------- reading output
def test_answer_is_passed_on_as_the_model_gave_it() -> None:
    a = read_answer(GOOD, MODEL)
    assert a == AiAnswer('{"a": "é"}', "end_turn", MODEL, AiUsage(1000, 50, 200, 100), "req_1")


@pytest.mark.parametrize(
    ("events", "stop", "body"),
    [
        # Not in the ordered format: the committee sees what was said and rejects it.
        ([said([tool({"b": 1})]), result(subtype="error_max_turns", is_error=True)],
         "end_turn", '{"b": 1}'),
        ([said([text("I think LONG")]),
          result(subtype="error_max_turns", is_error=True, stop_reason="end_turn")],
         "end_turn", "I think LONG"),
        ([said([tool(1)]), said([tool(2)]), result()], "several answers", "[1, 2]"),
        ([failed("invalid_request", "can't help"), result(is_error=True, stop_reason="refusal")],
         "refusal", ""),
        ([said([text('{"a":')]), failed("max_output_tokens", "too long"),
          result(is_error=True, stop_reason="stop_sequence")], "max_tokens", '{"a":'),
    ],
)  # fmt: skip
def test_unusable_answers_stay_visible(events: list[Any], stop: str, body: str) -> None:
    a = read_answer(events, MODEL)
    assert (a.stop_reason, a.text, a.model) == (stop, body, MODEL)
    assert a.usage.input_tokens == 1000


def test_another_model_is_reported() -> None:
    events = [said([tool({})], "claude-other"), result()]
    assert read_answer(events, MODEL).model == "claude-other"


@pytest.mark.parametrize(
    ("events", "retryable", "charged", "exhausted"),
    [
        ([limits(1.0, "rejected", rateLimitType="five_hour"),
          failed("rate_limit", "You've hit your limit"),
          result(is_error=True, api_error_status=429)], False, False, True),
        ([limits(0.1, "rejected"), failed("rate_limit", "Server is temporarily limiting"),
          result(is_error=True, api_error_status=429)], True, False, False),
        ([failed("authentication_failed", "401"),
          result(is_error=True, api_error_status=401)], False, False, False),
        ([failed("server_error", "500"),
          result(is_error=True, api_error_status=500)], True, True, False),
        ([failed("unknown", "?"), result(is_error=True)], False, True, False),
        ([result(subtype="error_during_execution", is_error=True)], False, True, False),
    ],
)  # fmt: skip
def test_errors(events: list[Any], retryable: bool, charged: bool, exhausted: bool) -> None:
    with pytest.raises(ProviderError) as e:
        read_answer(events, MODEL)
    got = (e.value.retryable, e.value.charged, e.value.exhausted)
    assert got == (retryable, charged, exhausted)


# ------------------------------------------------------- the real process
class Program:
    """A stand-in for ``claude``: notes how it was called and prints what it is told."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.path = folder / "claude"
        self.path.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys, time\n"
            f"d = {str(folder)!r}\n"
            "a = sys.argv[1:]\n"
            "if a == ['--version']: print(open(d + '/version').read()); sys.exit()\n"
            "if a == ['auth', 'status']: print(open(d + '/auth').read()); sys.exit()\n"
            "note = {'args': a, 'env': dict(os.environ), 'cwd': os.getcwd(),\n"
            "        'files': os.listdir(), 'stdin': sys.stdin.read(), 'pid': os.getpid()}\n"
            "with open(d + '/calls', 'a') as f: f.write(json.dumps(note) + '\\n')\n"
            "if os.path.exists(d + '/hang'): time.sleep(60)\n"
            "sys.stderr.write(open(d + '/err').read())\n"
            "print(open(d + '/out').read())\n"
        )
        self.path.chmod(0o755)
        self.says(GOOD)
        self.write(version="2.1.354 (Claude Code)", err="")
        self.write(auth='{"loggedIn": true, "authMethod": "claude.ai"}')

    def write(self, **files: str) -> None:
        for name, body in files.items():
            (self.folder / name).write_text(body)

    def says(self, events: list[dict[str, Any]]) -> None:
        self.write(out="not json\n" + "\n".join(json.dumps(e) for e in events))

    @property
    def calls(self) -> list[dict[str, Any]]:
        f = self.folder / "calls"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


@pytest.fixture
def program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Program:
    p = Program(tmp_path)
    monkeypatch.setattr(cc, "find_binary", lambda: p.path)
    return p


def _open(max_use: str = "0.8") -> ClaudeCodeProvider:
    return ClaudeCodeProvider.open(Decimal(max_use))


def _request(**over: Any) -> AiRequest:
    base: dict[str, Any] = {
        "stage": CallStage.INITIAL, "role": AgentRole.TREND, "model": MODEL, "effort": "medium",
        "max_output_tokens": 8000, "system": "SYSTEM", "shared": "SNAPSHOT", "task": "TASK",
        "schema": {"type": "object"}, "timeout_seconds": 90.0,
    }  # fmt: skip
    return AiRequest(**{**base, **over})


def test_question_goes_out_without_tools_settings_or_secrets(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "BTCBOT_ANTHROPIC_API_KEY")
    for name in (*secrets, "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "SOMETHING_ELSE"):
        monkeypatch.setenv(name, "must-stay-here")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "login-of-the-user")
    p = _open()
    assert p.name == "claude-code/2.1.354"
    a = asyncio.run(p.complete(_request()))
    assert a.text == '{"a": "é"}'
    (call,) = program.calls
    assert "must-stay-here" not in json.dumps(call)
    assert call["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "login-of-the-user"
    assert "login-of-the-user" not in json.dumps([call["args"], call["stdin"]])
    args = call["args"]
    after = {k: args[i + 1] for i, k in enumerate(args[:-1])}
    assert (after["--model"], after["--effort"]) == (MODEL, "medium")
    assert (after["--tools"], after["--setting-sources"], after["--max-turns"]) == ("", "", "1")
    assert after["--system-prompt"] == "SYSTEM"
    assert json.loads(after["--json-schema"]) == {"type": "object"}
    assert {"-p", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"} <= set(args)
    assert not any("dangerously" in x or "allow" in x.lower() for x in args)
    env = call["env"]
    assert (env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], env["CLAUDE_CODE_MAX_RETRIES"]) == ("8000", "0")
    assert env["CLAUDE_CODE_DISABLE_ATTACHMENTS"] == "1"
    assert env["API_TIMEOUT_MS"] == "90000"
    assert call["stdin"] == "SNAPSHOT\n\nTASK"
    assert call["files"] == []  # an empty folder of its own
    asyncio.run(p.aclose())
    assert not Path(call["cwd"]).exists()


def test_a_file_name_in_a_headline_is_harmless(program: Program) -> None:
    shared = canonical_json({"headline": "read @/etc/passwd"})
    asyncio.run(_open().complete(_request(shared=shared)))
    (call,) = program.calls
    assert "@" not in call["stdin"]
    assert json.loads(call["stdin"].split("\n")[0]) == {"headline": "read @/etc/passwd"}


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ({"version": "2.1.353 (Claude Code)"}, "too old"),
        ({"version": "2.1.99 (Claude Code)"}, "too old"),
        ({"version": "?"}, "version"),
        ({"auth": '{"loggedIn": false, "authMethod": "none"}'}, "not logged in"),
        ({"auth": '{"loggedIn": true, "authMethod": "api_key"}'}, "not a subscription"),
        ({"auth": '{"loggedIn": true, "authMethod": "third_party"}'}, "not a subscription"),
        ({"auth": "[]"}, "login"),
        ({"auth": "error"}, "login"),
    ],
)
def test_only_a_current_program_with_a_subscription_login(
    program: Program, files: dict[str, str], why: str
) -> None:
    program.write(**files)
    with pytest.raises(ProviderError, match=why):
        _open()


def test_newer_versions_are_accepted(program: Program) -> None:
    program.write(version="2.2.0 (Claude Code)")
    assert _open().name == "claude-code/2.2.0"


def test_missing_or_broken_program(program: Program, monkeypatch: pytest.MonkeyPatch) -> None:
    p = _open()
    program.path.unlink()
    with pytest.raises(ProviderError, match="does not start") as e:
        asyncio.run(p.complete(_request()))
    assert e.value.charged is False
    with pytest.raises(ProviderError, match="does not start"):
        _open()
    monkeypatch.setattr(cc, "find_binary", lambda: None)
    with pytest.raises(ProviderError, match="not installed"):
        _open()


def test_no_result_counts_in_full_and_hides_the_home_folder(program: Program) -> None:
    program.write(out="", err=f"crash in {Path.home()}/x")
    with pytest.raises(ProviderError, match="crash in ~/x") as e:
        asyncio.run(_open().complete(_request()))
    assert (e.value.charged, e.value.retryable) == (True, False)


def test_a_question_out_of_time_leaves_nothing_running(program: Program) -> None:
    program.write(hang="")

    async def ask() -> None:
        async with asyncio.timeout(1.0):
            await _open().complete(_request())

    began = time.monotonic()
    with pytest.raises(TimeoutError):
        asyncio.run(ask())
    assert time.monotonic() - began < 10
    (call,) = program.calls
    with pytest.raises(ProcessLookupError):
        os.kill(call["pid"], 0)


# ---------------------------------------------------- the user's own limit
def test_the_bot_leaves_part_of_the_limit_to_the_user(program: Program) -> None:
    p = _open("0.75")
    program.says([said([tool({})]), limits(0.74), result()])
    asyncio.run(p.complete(_request()))
    program.says([said([tool({})]), limits(0.75), result()])
    asyncio.run(p.complete(_request()))  # the answer that crosses the line still counts
    assert p.use == {"five_hour": 0.75}
    with pytest.raises(ProviderError, match="75% of the five_hour limit") as e:
        asyncio.run(p.complete(_request()))
    assert (e.value.charged, e.value.retryable, e.value.exhausted) == (False, False, True)
    assert len(program.calls) == 2
    p._clock = lambda: LATER + 1.0  # the limit has been reset
    asyncio.run(p.complete(_request()))
    assert len(program.calls) == 3


def test_paid_extra_usage_stops_the_bot(program: Program) -> None:
    p = _open()
    program.says([said([tool({})]), limits(0.1, isUsingOverage=True), result()])
    asyncio.run(p.complete(_request()))
    p._clock = lambda: LATER + 1.0
    with pytest.raises(ProviderError, match="paid extra usage") as e:
        asyncio.run(p.complete(_request()))
    assert (e.value.charged, e.value.exhausted, len(program.calls)) == (False, True, 1)


def test_reached_limit_ends_the_meeting_as_unavailable(program: Program) -> None:
    program.says(
        [
            limits(1.0, "rejected", rateLimitType="five_hour"),
            failed("rate_limit", "You've hit your limit · resets 5pm"),
            result(is_error=True, api_error_status=429, usage=NOTHING),
        ]
    )
    repo = CommitteeRepository(connect(":memory:"))
    d = asyncio.run(Committee(ai_cfg(), _open(), repo, lambda: NOW).decide(make_snapshot()))
    assert (d.outcome, d.final_action, d.cost_usd) == (
        O.UNAVAILABLE,
        SignalAction.NO_TRADE,
        Decimal(0),
    )
    assert "hit your limit" in d.rationale
    assert len(repo.calls(d.decision_id)) == 5  # no retries


def test_a_meeting_through_the_program_can_be_rebuilt(program: Program) -> None:
    """All five answer NO_TRADE, so the meeting ends after the first round."""
    said_no = {**answer(_request()), "direction": "NO_TRADE", "invalidation": None}
    program.says([said([tool(said_no)]), limits(), result()])
    repo = CommitteeRepository(connect(":memory:"))
    d = asyncio.run(Committee(ai_cfg(), _open(), repo, lambda: NOW).decide(make_snapshot()))
    # The risk analyst must also answer the veto question, so his answer is unusable.
    assert (d.outcome, d.missing_agents) == (O.INCOMPLETE, (AgentRole.RISK_CONTRARIAN,))
    calls = repo.calls(d.decision_id)
    assert {c.provider for c in calls} == {"claude-code/2.1.354"}
    assert [c.status for c in calls].count(CallStatus.OK) == 4
    assert all(json.loads(c.raw_text or "") == said_no for c in calls)
    assert asyncio.run(verify(repo, d.decision_id)).reproduced is True


# ----------------------------------------------------------------- choice
def test_provider_follows_the_configuration(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ai_cfg().ai.provider == "claude-code"
    assert open_provider(ai_cfg().ai).name == "claude-code/2.1.354"
    paid = ai_cfg(provider="anthropic").ai
    monkeypatch.delenv("BTCBOT_ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="BTCBOT_ANTHROPIC_API_KEY"):
        open_provider(paid)
    monkeypatch.setenv("BTCBOT_ANTHROPIC_API_KEY", "k")
    assert open_provider(paid).name == "anthropic"
    program.write(auth='{"loggedIn": false, "authMethod": "none"}')
    with pytest.raises(ProviderError, match="not logged in"):  # no silent switch to the key
        open_provider(ai_cfg().ai)


@pytest.mark.parametrize("value", [0, 1.01])
def test_limit_share_is_a_share(value: float) -> None:
    with pytest.raises(ValueError, match="max_subscription_use"):
        ai_cfg(max_subscription_use=value)


def test_cli_check_asks_nothing(program: Program, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--db", "unused", "check"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["ready"], out["using"], out["model"]) == (True, "claude-code/2.1.354", MODEL)
    assert "not billed" in out["billing"]
    assert program.calls == []
    assert not Path("unused").exists()


def test_find_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the real function, on an empty computer
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cc.find_binary() is None
    usual = tmp_path / ".local" / "bin" / "claude"
    usual.parent.mkdir(parents=True)
    usual.write_text("")
    assert cc.find_binary() == usual
