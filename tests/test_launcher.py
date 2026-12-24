"""The launcher: real processes, a real git repository and a real database file, with small
programs in the place of the bot."""

from __future__ import annotations

import json
import plistlib
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest
import scripts.launcher as launcher
from scripts.launcher import Launcher, State, Times

from btcbot.orchestrator.__main__ import only_one

GIT = shutil.which("git") or "git"
FAST = Times(
    tick=0.05, check=0.3, retry=3600, healthy_within=6, steady=0.4, silent=600,
    dashboard_after=5, stop_market=5, stop_dashboard=2, pause=0.1, longest_pause=0.4, command=30,
)  # fmt: skip
PROGRAM = """
import http.server, json, os, pathlib, signal, sqlite3, sys, time
MODE = "good"
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
repo = pathlib.Path.cwd()
if sys.argv[2] == "btcbot.api":
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/health" else 404); self.end_headers()
        def log_message(self, *_): pass
    http.server.HTTPServer(("127.0.0.1", int((repo / "port").read_text())), H).serve_forever()
if MODE == "ends":
    sys.exit(3)
c = sqlite3.connect(repo / "data" / "bot.sqlite", isolation_level=None)
c.execute("PRAGMA journal_mode=WAL")
c.execute("CREATE TABLE IF NOT EXISTS latest_views (component TEXT PRIMARY KEY, at_ms INTEGER)")
c.execute("CREATE TABLE IF NOT EXISTS starts (mode TEXT)")
if (repo / "src/btcbot/storage/migrations/0002_new.sql").exists():
    c.execute("CREATE TABLE IF NOT EXISTS new_table (x)")
c.execute("INSERT INTO starts VALUES (?)", (MODE,))
while True:
    if MODE != "silent":
        c.execute("REPLACE INTO latest_views VALUES ('heartbeat:market', ?)", (time.time() * 1000,))
    time.sleep(0.05)
"""


class World:
    def __init__(self, base: Path) -> None:
        self.origin, self.repo, self.work = base / "origin", base / "repo", base / "work"
        self.logs = base / "logs"
        self._git(base, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self._git(base, "clone", "-q", str(self.origin), str(self.work))
        (self.work / ".gitignore").write_text("/data/\n/.venv/\n/port\n/uv*\n")
        (self.work / "config").mkdir()
        (self.work / "config/default.toml").write_text('[data]\ndb_path = "data/bot.sqlite"\n')
        self.first = self.publish()
        self._git(base, "clone", "-q", str(self.origin), str(self.repo))
        (self.repo / "data").mkdir()
        (self.repo / ".venv/bin").mkdir(parents=True)
        self._script(
            self.repo / ".venv/bin/python",
            f'exec "{sys.executable}" "{self.repo}/src/fake.py" "$@"',
        )
        self.uv = self.repo / "uv"
        self._script(self.uv, f'echo "$@" >> "{self.repo}/uv.calls"\n! test -e src/no-sync')
        with closing(socket.socket()) as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        (self.repo / "port").write_text(str(self.port))
        self.running: list[tuple[Launcher, threading.Thread]] = []

    def _git(self, cwd: Path, *a: str) -> str:
        who = ("-c", "user.name=test", "-c", "user.email=test@example.invalid")
        return subprocess.run(
            [GIT, *who, *a], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()

    def _script(self, path: Path, text: str) -> None:
        path.write_text(f"#!/bin/sh\n{text}\n")
        path.chmod(0o755)

    def publish(self, program: str = PROGRAM, files: dict[str, str] | None = None) -> str:
        """A new version on GitHub."""
        for name, text in {"src/fake.py": program, **(files or {})}.items():
            f = self.work / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text)
        self._git(self.work, "add", "-A")
        self._git(self.work, "commit", "-q", "-m", "version")
        self._git(self.work, "push", "-q", "origin", "HEAD:main")
        return self._git(self.work, "rev-parse", "HEAD")

    @property
    def version(self) -> str:
        return self._git(self.repo, "rev-parse", "HEAD")

    def run(self, times: Times = FAST) -> Launcher:
        x = Launcher(self.repo, self.logs, GIT, str(self.uv), times, self.port)
        t = threading.Thread(target=x.run)
        t.start()
        self.running.append((x, t))
        return x

    def stop(self) -> None:
        for x, t in self.running:
            x.stopping.set()
            t.join(20)
            assert not t.is_alive()
            assert x.market.pid is None and x.dashboard.pid is None
        self.running.clear()

    def starts(self) -> list[str]:
        with closing(sqlite3.connect(self.repo / "data/bot.sqlite")) as c:
            return [r[0] for r in c.execute("SELECT mode FROM starts")]

    def tables(self) -> set[str]:
        with closing(sqlite3.connect(self.repo / "data/bot.sqlite")) as c:
            return {r[0] for r in c.execute("SELECT name FROM sqlite_master")}


@pytest.fixture
def bot(tmp_path: Path) -> Iterator[World]:
    w = World(tmp_path)
    yield w
    w.stop()


def until(what: Callable[[], object], seconds: float = 15) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return
        time.sleep(0.03)
    pytest.fail("it did not happen in time")


def works(x: Launcher) -> bool:
    return x.market_works() and x.dashboard_works()


def mode(name: str) -> str:
    return PROGRAM.replace('MODE = "good"', f'MODE = "{name}"')


def test_both_programs_run_and_come_back_after_a_crash(bot: World) -> None:
    x = bot.run()
    until(lambda: works(x))
    for c in (x.market, x.dashboard):
        before = c.pid
        assert c._process is not None
        c._process.kill()
        until(lambda c=c, before=before: c.pid not in (None, before))  # type: ignore[misc]
    until(lambda: works(x))
    until(lambda: json.loads((bot.repo / "data/launcher.json").read_text())["dashboard"]["works"])
    seen = json.loads((bot.repo / "data/launcher.json").read_text())
    assert bot.first.startswith(seen["version"]) and seen["market_process"]["restarts"] == 1
    bot.stop()  # and it asserts that nothing is left


def test_a_program_that_keeps_ending_is_not_started_all_the_time(bot: World) -> None:
    bot.publish(mode("ends"))
    bot._git(bot.repo, "pull", "-q")
    x = bot.run(Times(**{**vars(FAST), "pause": 0.3, "longest_pause": 100}))
    time.sleep(2.5)  # after 0.3, 0.6 and 1.2 seconds at the earliest
    assert 1 <= x.market.restarts <= 3


def test_a_silent_market_process_is_started_again(bot: World) -> None:
    bot.publish(mode("silent"))
    bot._git(bot.repo, "pull", "-q")
    x = bot.run(Times(**{**vars(FAST), "silent": 0.5, "dashboard_after": 0.2}))
    until(lambda: x.market.restarts)
    assert "was silent" in " ".join(x.state.history)


def test_a_new_version_is_taken_over(bot: World) -> None:
    x = bot.run()
    until(lambda: works(x))
    old = x.market.pid
    new = bot.publish(PROGRAM + "# better\n")
    until(lambda: "runs" in " ".join(x.state.history))
    assert bot.version == new and x.market.pid != old and works(x)
    assert (x.state.updating, x.state.failed, x.state.problem) == (None, {}, "")
    assert (bot.repo / "uv.calls").read_text() == "sync --frozen\n"


def test_texts_alone_restart_nothing(bot: World) -> None:
    x = bot.run()
    until(lambda: works(x))
    before = (x.market.pid, x.dashboard.pid)
    new = bot.publish(files={"README.md": "text", "tests/test_x.py": "pass"})
    until(lambda: bot.version == new)
    until(lambda: "nothing was restarted" in " ".join(x.state.history))
    assert (x.market.pid, x.dashboard.pid) == before


@pytest.mark.parametrize("bad", ["ends", "silent"])
def test_a_version_that_does_not_run_is_taken_back_with_its_database(bot: World, bad: str) -> None:
    x = bot.run(Times(**{**vars(FAST), "healthy_within": 2, "dashboard_after": 0.5}))
    until(lambda: works(x))
    new = bot.publish(
        mode(bad).replace('if MODE == "ends":', 'if MODE == "ends" and time.sleep(0.5) is None:'),
        {"src/btcbot/storage/migrations/0002_new.sql": ""},
    )
    until(lambda: new in x.state.failed, 25)
    until(lambda: works(x))
    assert bot.version == bot.first
    assert "new_table" not in bot.tables() and set(bot.starts()) == {"good"}
    assert not (bot.repo / "data/before-update.sqlite").exists()
    tried = len(x.state.history)
    until(lambda: "tried once more later" in x.state.problem)
    time.sleep(0.8)
    assert len(x.state.history) == tried and x.state.failed[new][0] == 1  # not again at once
    x.state.failed[new][1] -= 3601
    until(lambda: x.state.failed[new][0] == 2, 25)
    x.state.failed[new][1] -= 3601
    until(lambda: "did not run well 2 times" in x.state.problem)
    assert bot.version == bot.first
    better = bot.publish(PROGRAM)
    until(lambda: bot.version == better and "runs" in x.state.history[-1], 25)
    assert "new_table" in bot.tables()


def test_a_version_that_cannot_be_installed_is_taken_back(bot: World) -> None:
    x = bot.run()
    until(lambda: works(x))
    new = bot.publish(files={"src/no-sync": "x"})
    until(lambda: new in x.state.failed and works(x))
    assert bot.version == bot.first
    assert "uv sync" in " ".join(x.state.history)


def test_an_update_that_was_interrupted_is_taken_back_at_the_next_start(bot: World) -> None:
    x = bot.run(Times(**{**vars(FAST), "healthy_within": 60, "steady": 50}))
    until(lambda: works(x))
    new = bot.publish(PROGRAM + "# better\n")
    until(lambda: bot.version == new and works(x))
    bot.stop()
    raw = State.read(bot.repo / "data/launcher.json")
    assert raw.updating == {"from": bot.first, "to": new, "backup": False}
    y = bot.run()
    until(lambda: works(y))
    assert bot.version == bot.first and y.state.updating is None
    y.state.failed[new][1] -= 3601
    until(lambda: bot.version == new and "runs" in y.state.history[-1])


def test_what_was_changed_on_the_computer_is_never_overwritten(bot: World) -> None:
    x = bot.run()
    until(lambda: works(x))
    mine = bot.repo / "config/default.toml"
    mine.write_text(mine.read_text() + "# mine\n")
    bot.publish(PROGRAM + "# better\n")
    until(lambda: "files of the program were changed" in x.state.problem)
    assert bot.version == bot.first and "# mine" in mine.read_text() and works(x)
    mine.write_text(mine.read_text().replace("# mine\n", ""))
    bot._git(bot.repo, "checkout", "-q", "-b", "other")
    until(lambda: "on the branch other" in x.state.problem)
    bot._git(bot.repo, "checkout", "-q", "main")
    bot._git(bot.repo, "commit", "-q", "--allow-empty", "-m", "own")
    until(lambda: "not on GitHub" in x.state.problem)
    assert works(x)


def test_without_a_connection_the_bot_goes_on(bot: World) -> None:
    x = bot.run()
    until(lambda: works(x))
    bot.origin.rename(bot.origin.with_name("gone"))
    until(lambda: "git fetch" in x.state.problem)
    assert works(x)
    bot.origin.with_name("gone").rename(bot.origin)
    until(lambda: x.state.problem == "")


def test_a_long_log_is_shortened(bot: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "MOST_LOG", 100)
    log = bot.logs / "market.log"
    bot.logs.mkdir()
    log.write_text("x" * 101)
    bot.run()
    until(lambda: log.stat().st_size == 0)
    assert (bot.logs / "market.log.1").read_text() == "x" * 101


def test_what_macos_gets(tmp_path: Path) -> None:
    x = plistlib.loads(
        plistlib.dumps(launcher.plist(tmp_path, "/x/python3.13", "/usr/bin/git", "/h/bin/uv"))
    )
    assert x["RunAtLoad"] and x["KeepAlive"]
    assert x["ProgramArguments"][:4] == ["/x/python3.13", "-I", str(launcher.COPY), "run"]
    assert str(tmp_path) in x["ProgramArguments"]
    assert x["EnvironmentVariables"]["PATH"].startswith("/h/bin:")
    assert set(x["EnvironmentVariables"]) == {"PATH", "LANG"}  # no key or login in the file
    assert x["ExitTimeOut"] > Times().stop_market + Times().stop_dashboard


def test_the_python_of_the_launcher_is_not_in_the_program(tmp_path: Path) -> None:
    exact, name = tmp_path / "uv/3.13.18/python3.13", tmp_path / "uv/3.13"
    exact.parent.mkdir(parents=True)
    exact.touch()
    name.symlink_to(exact.parent)
    venv = tmp_path / "repo/.venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python3").symlink_to(name / "python3.13")
    (venv / "bin/python").symlink_to("python3")
    assert launcher.outside(venv) == str(name / "python3.13")


def test_it_needs_nothing_but_python(tmp_path: Path) -> None:
    copy = tmp_path / "launcher.py"
    shutil.copy(launcher.__file__, copy)
    done = subprocess.run(
        [sys.executable, "-I", "-S", str(copy), "status", "--repo", str(tmp_path)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 1 and "has not run here" in done.stderr


def test_a_second_market_process_on_the_same_database_is_refused(tmp_path: Path) -> None:
    db = str(tmp_path / "a.sqlite")
    first = only_one(db)
    with pytest.raises(SystemExit, match="already runs"):
        only_one(db)
    only_one(str(tmp_path / "b.sqlite")).close()
    first.close()
    only_one(db).close()
