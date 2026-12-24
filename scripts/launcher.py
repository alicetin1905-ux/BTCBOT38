"""Keeps the bot running on a Mac, and up to date.

    uv run python scripts/launcher.py install      once, with the bot stopped
    uv run python scripts/launcher.py status
    uv run python scripts/launcher.py uninstall    stops the bot; all data stay

After ``install`` macOS starts it when you log in. It starts the market process and the
dashboard, starts them again if they stop, and looks every ten minutes whether there is a new
version on the branch ``main``. A new version that does not run well within ten minutes is
taken back, together with the database if that had been changed.

It only starts, stops and updates. It knows nothing of trades and changes no setting. PAPER ONLY.
``install`` makes a copy of this file outside the program, and that copy does the work: so a
broken new version can always be taken back. The copy itself changes only by ``install``.
Therefore it uses nothing but Python's own library.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import plistlib
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any

LABEL = "local.btcbot"
BRANCH = "main"
#: Only a change in these needs new programs. Texts and tests do not.
RESTART = ("src/", "config/", "pyproject.toml", "uv.lock", ".python-version")
MIGRATIONS = "src/btcbot/storage/migrations/"
TRIES = 2  # per version, at least RETRY apart
MOST_LOG = 20_000_000  # bytes


@dataclass(frozen=True)
class Times:
    """Seconds."""

    tick: float = 5
    check: float = 600
    retry: float = 3600
    healthy_within: float = 600  # after an update
    steady: float = 60  # and it has to stay so
    silent: float = 600  # a market process without a heartbeat is started again
    dashboard_after: float = 60  # at the latest; the market process prepares the database
    stop_market: float = 100  # it finishes what it is doing
    stop_dashboard: float = 10
    pause: float = 5  # before a restart, doubled every time
    longest_pause: float = 300
    command: float = 900


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def say(text: str) -> None:
    print(f"{now()} {text}", flush=True)


class CommandError(RuntimeError):
    pass


class Child:
    """One of the two programs."""

    def __init__(self, name: str, command: Sequence[str], cwd: Path, log: Path, t: Times) -> None:
        self.name, self._command, self._cwd, self._log, self._t = name, list(command), cwd, log, t
        self._process: subprocess.Popen[bytes] | None = None
        self.started = 0.0  # time.time()
        self._since = self._not_before = 0.0  # time.monotonic()
        self._pause = t.pause
        self.restarts = 0

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    @property
    def age(self) -> float:
        return time.monotonic() - self._since

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process and self.alive else None

    def start(self) -> None:
        self._log.parent.mkdir(parents=True, exist_ok=True)
        self.started, self._since = time.time(), time.monotonic()
        try:
            with self._log.open("ab") as out:
                self._process = subprocess.Popen(  # noqa: S603 - fixed command, no shell
                    self._command, cwd=self._cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=out
                )
        except OSError as e:
            self._process = None
            say(f"{self.name} cannot be started: {e}")
            return
        say(f"{self.name} started, process {self._process.pid}")

    def keep(self) -> None:
        """Starts it again after a stop, with a longer pause every time."""
        if self.alive:
            if self.age > 2 * self._t.longest_pause:
                self._pause = self._t.pause
            return
        if self._since > self._not_before:  # it has just stopped
            code = self._process.returncode if self._process else None
            say(f"{self.name} stopped by itself with code {code}; again in {self._pause:.0f} s")
            self._not_before = time.monotonic() + self._pause
            self._pause = min(2 * self._pause, self._t.longest_pause)
        elif time.monotonic() >= self._not_before:
            self.restarts += 1
            self.start()

    def stop(self, wait: float) -> None:
        p = self._process
        if p is None or p.poll() is not None:
            return
        p.terminate()
        try:
            p.wait(wait)
        except subprocess.TimeoutExpired:
            say(f"{self.name} did not stop within {wait:.0f} s and is ended")
            p.kill()
            p.wait()

    def shorten_log(self) -> None:
        """The program goes on writing at the new end."""
        if self._log.is_file() and self._log.stat().st_size > MOST_LOG:
            shutil.copyfile(self._log, self._log.with_name(self._log.name + ".1"))
            os.truncate(self._log, 0)


@dataclass
class State:
    """What must survive a stop, and what ``status`` shows."""

    updating: dict[str, Any] | None = None  # {"from", "to", "backup"}
    failed: dict[str, list[Any]] = field(default_factory=dict)  # version: [times, last]
    problem: str = ""
    checked_at: str = ""
    history: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, path: Path) -> State:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})
        except (OSError, ValueError, TypeError):
            return cls()


class Launcher:
    def __init__(
        self,
        repo: Path,
        logs: Path,
        git: str = "git",
        uv: str = "uv",
        times: Times | None = None,
        port: int = 8000,
    ) -> None:
        self.repo, self._git_, self._uv, self.t, self._port = repo, git, uv, times or Times(), port
        python = str(repo / ".venv" / "bin" / "python")
        self.market = Child(
            "the market process", [python, "-m", "btcbot.orchestrator"], repo,
            logs / "market.log", self.t,
        )  # fmt: skip
        self.dashboard = Child(
            "the dashboard", [python, "-m", "btcbot.api"], repo, logs / "dashboard.log", self.t
        )
        self.stopping = threading.Event()
        self._file = repo / "data" / "launcher.json"
        self.state = State.read(self._file)
        self._next_check = 0.0
        self._silent_since: float | None = None

    # -------------------------------------------------------------- commands
    def _run(self, *command: str) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        try:
            done = subprocess.run(  # noqa: S603 - fixed commands, no shell
                command, cwd=self.repo, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=self.t.command, check=False,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired) as e:
            raise CommandError(f"{Path(command[0]).name} {command[1]}: {e}") from e
        if done.returncode:
            why = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no reason given"]
            raise CommandError(f"{Path(command[0]).name} {command[1]}: {why[0][:300]}")
        return done.stdout.strip()

    def git(self, *a: str) -> str:
        return self._run(self._git_, *a)

    def _sync(self) -> None:
        self._run(self._uv, "sync", "--frozen")

    @property
    def db(self) -> Path:
        with (self.repo / "config" / "default.toml").open("rb") as f:
            return self.repo / str(tomllib.load(f)["data"]["db_path"])

    # ---------------------------------------------------------------- health
    def heartbeat(self) -> float:
        """When the market process last said that it works; 0 if that cannot be read."""
        try:
            uri = f"{self.db.resolve().as_uri()}?mode=ro"
            with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=5)) as c:
                row = c.execute(
                    "SELECT MAX(at_ms) FROM latest_views WHERE component='heartbeat:market'"
                ).fetchone()
            return float(row[0] or 0) / 1000
        except (sqlite3.Error, OSError, KeyError, ValueError):
            return 0.0

    def market_works(self) -> bool:
        return self.market.alive and self.heartbeat() > self.market.started

    def dashboard_works(self) -> bool:
        if not self.dashboard.alive:
            return False
        c = http.client.HTTPConnection("127.0.0.1", self._port, timeout=5)
        try:
            c.request("GET", "/health")
            return c.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            c.close()

    # -------------------------------------------------------------- programs
    def start(self) -> None:
        self._silent_since = None
        self.market.start()
        end = time.monotonic() + self.t.dashboard_after
        while time.monotonic() < end and self.market.alive and not self.market_works():
            if self.stopping.wait(min(1.0, self.t.tick)):
                return
        self.dashboard.start()

    def stop(self) -> None:
        self.dashboard.stop(self.t.stop_dashboard)
        self.market.stop(self.t.stop_market)

    def look_after(self) -> None:
        self.market.keep()
        self.dashboard.keep()
        beat = self.heartbeat()
        if not self.market.alive or time.time() - beat < self.t.silent:
            self._silent_since = None
        elif self._silent_since is None:  # also after the computer slept: give it time
            self._silent_since = time.monotonic()
        elif time.monotonic() - self._silent_since > self.t.silent:
            self._note("the market process was silent and is started again")
            self._silent_since = None
            self.market.stop(self.t.stop_market)
        for c in (self.market, self.dashboard):
            c.shorten_log()

    def _runs_well(self) -> bool:
        """Both programs work, and still do a minute later, without having been restarted."""
        end, good = time.monotonic() + self.t.healthy_within, None
        while time.monotonic() < end and self.market.alive and self.dashboard.alive:
            if self.market_works() and self.dashboard_works():
                good = good or time.monotonic()
                if time.monotonic() - good >= self.t.steady:
                    return True
            else:
                good = None
            if self.stopping.wait(min(1.0, self.t.tick)):
                return False
        return False

    # ---------------------------------------------------------------- update
    def _note(self, text: str) -> None:
        say(text)
        self.state.history = [*self.state.history, f"{now()} {text}"][-30:]

    def save(self) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        try:
            version = self.git("rev-parse", "--short", "HEAD")
        except CommandError as e:
            version = f"unknown: {e}"
        shown = {
            "written_at": now(),
            "version": version,
            "market_process": {
                "works": self.market_works(), "process": self.market.pid,
                "restarts": self.market.restarts,
            },
            "dashboard": {
                "works": self.dashboard_works(), "process": self.dashboard.pid,
                "restarts": self.dashboard.restarts,
            },
        }  # fmt: skip
        part = self._file.with_name(self._file.name + ".part")
        part.write_text(json.dumps(shown | vars(self.state), indent=1), encoding="utf-8")
        part.replace(self._file)

    def _new_version(self) -> tuple[str, str] | None:
        """(now, new), or None with the reason in ``problem``."""
        s = self.state
        s.problem = ""
        if (branch := self.git("rev-parse", "--abbrev-ref", "HEAD")) != BRANCH:
            s.problem = f"no updates: the program is on the branch {branch}, not on {BRANCH}"
            return None
        self.git("fetch", "--quiet", "origin", BRANCH)
        old, new = self.git("rev-parse", "HEAD"), self.git("rev-parse", "FETCH_HEAD")
        s.checked_at = now()
        if old == new:
            return None
        times, last = s.failed.get(new, [0, 0.0])
        if times >= TRIES:
            s.problem = f"version {new[:7]} did not run well {times} times; {old[:7]} goes on"
            return None
        if times and time.time() - last < self.t.retry:
            s.problem = f"version {new[:7]} did not run well; it is tried once more later"
            return None
        if self.git("merge-base", old, new) != old:
            s.problem = "no updates: this computer has a version that is not on GitHub"
            return None
        if self.git("status", "--porcelain", "--untracked-files=no"):
            s.problem = "no updates: files of the program were changed on this computer"
            return None
        return old, new

    def update(self) -> None:
        found = self._new_version()
        if found is None:
            return
        old, new = found
        changed = self.git("diff", "--name-only", "--no-renames", old, new).splitlines()
        if not any(f.startswith(RESTART) for f in changed):
            self.git("merge", "--ff-only", "--quiet", new)
            self._note(f"version {new[:7]}: only texts and tests, nothing was restarted")
            return
        self._note(f"version {new[:7]} is there; the programs stop for a moment")
        self.state.updating = {"from": old, "to": new, "backup": False}
        self.save()
        self.stop()
        try:
            if any(f.startswith(MIGRATIONS) for f in changed) and self.db.is_file():
                self._backup()
                self.state.updating["backup"] = True
                self.save()
            self.git("merge", "--ff-only", "--quiet", new)
            self._sync()
        except (CommandError, OSError, sqlite3.Error) as e:
            self._take_back(str(e))
            return
        self.start()
        if self._runs_well():
            self.state.updating = None
            self._saved.unlink(missing_ok=True)
            self._note(f"version {new[:7]} runs")
        elif not self.stopping.is_set():
            self._take_back("it did not run well")
        # Stopped in the middle: the next start takes it back and tries again later.

    @property
    def _saved(self) -> Path:
        return self.db.with_name("before-update.sqlite")

    def _backup(self) -> None:
        """Only while both programs are stopped. On a Mac the copy takes no time and, at first,
        no room."""
        with contextlib.closing(sqlite3.connect(self.db)) as c:
            if c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise CommandError("another program is using the database")
        part = self._saved.with_name(self._saved.name + ".part")
        if sys.platform == "darwin":
            self._run("/bin/cp", "-c", str(self.db), str(part))
        else:
            shutil.copyfile(self.db, part)
        part.replace(self._saved)

    def _take_back(self, why: str) -> None:
        u = self.state.updating
        if u is None:
            return
        self._note(f"version {u['to'][:7]} is taken back: {why}")
        self.stop()
        try:
            self.git("reset", "--quiet", "--keep", u["from"])
            if u["backup"] and self._saved.is_file():
                for end in ("-wal", "-shm"):
                    self.db.with_name(self.db.name + end).unlink(missing_ok=True)
                self._saved.replace(self.db)
                self._note("the database of before the update is back")
            self._sync()
        except (CommandError, OSError) as e:
            self._note(f"taking it back was not complete: {e}")
        times = self.state.failed.get(u["to"], [0, 0.0])[0]
        self.state.failed = {u["to"]: [times + 1, time.time()]}
        self.state.updating = None
        self.save()
        self.start()

    # ------------------------------------------------------------------ run
    def run(self) -> None:
        if self.state.updating is not None:
            self._take_back("the update was interrupted")
        else:
            self.start()
        self._next_check = time.monotonic() + min(60.0, self.t.check)
        while not self.stopping.wait(self.t.tick):
            try:
                self.look_after()
                if time.monotonic() >= self._next_check:
                    self._next_check = time.monotonic() + self.t.check
                    self.update()
            except CommandError as e:  # no connection, for example: later again
                self.state.problem = str(e)
                say(str(e))
            except Exception as e:  # the bot must go on whatever happens here
                self.state.problem = f"{type(e).__name__}: {e}"
                say(self.state.problem)
            with contextlib.suppress(OSError):
                self.save()
        self.stop()
        say("stopped")


# ------------------------------------------------------------------ installation
HOME = Path.home()
PLIST = HOME / "Library" / "LaunchAgents" / f"{LABEL}.plist"
COPY = HOME / "Library" / "Application Support" / "BTCBOT" / "launcher.py"
LOGS = HOME / "Library" / "Logs" / "BTCBOT"


def plist(repo: Path, python: str, git: str, uv: str) -> dict[str, Any]:
    places = dict.fromkeys(
        (
            str(Path(uv).parent), str(HOME / ".local" / "bin"), str(Path(git).parent),
            "/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin",
        )
    )  # fmt: skip
    log = str(LOGS / "launcher.log")
    return {
        "Label": LABEL,
        "ProgramArguments": [
            python, "-I", str(COPY), "run", "--repo", str(repo), "--git", git, "--uv", uv,
        ],
        "EnvironmentVariables": {"PATH": ":".join(places), "LANG": "en_US.UTF-8"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "ExitTimeOut": 150,
        "ProcessType": "Interactive",  # else macOS slows it down
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }  # fmt: skip


def outside(venv: Path) -> str:
    """The Python behind ``.venv``. An update makes ``.venv`` new, so the launcher may not depend
    on it. Followed no further than needed: behind it uv keeps a name that stays when it installs
    a newer Python."""
    p = venv / "bin" / "python"
    while p.is_symlink() and p.is_relative_to(venv):
        p = Path(os.path.normpath(p.parent / p.readlink()))
    return str(p)


def _launchctl(*a: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed command, no shell
        ["/bin/launchctl", *a], capture_output=True, text=True, check=False
    )


def _unload() -> None:
    target = f"gui/{os.getuid()}/{LABEL}"
    if _launchctl("print", target).returncode:
        return
    print("Stopping what runs now (two minutes at most) ...")
    _launchctl("bootout", target)
    end = time.monotonic() + 160
    while time.monotonic() < end and not _launchctl("print", target).returncode:
        time.sleep(1)


def install(repo: Path) -> int:
    git, uv = shutil.which("git"), shutil.which("uv")
    if sys.platform != "darwin":
        return _no("this is only for a Mac; elsewhere use Docker (OPERATIONS.md)")
    if not git or not uv:
        return _no("git or uv was not found")
    if not (repo / ".venv" / "bin" / "python").exists():
        return _no("run `uv sync` first")
    _unload()
    busy = subprocess.run(
        ["/usr/bin/pgrep", "-f", r"btcbot\.(orchestrator|api)( |$)"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if busy.returncode == 0:
        return _no("the bot still runs in another window: stop it there with control + C first")
    for d in (COPY.parent, LOGS, PLIST.parent):
        d.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).resolve(), COPY)
    with PLIST.open("wb") as f:
        plistlib.dump(plist(repo, outside(repo / ".venv"), git, uv), f)
    begun = now()
    done = _launchctl("bootstrap", f"gui/{os.getuid()}", str(PLIST))
    if done.returncode:
        return _no(f"macOS did not accept it: {done.stderr.strip()}")
    if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        print("Note: the token of Claude Code in this window is not stored, so the bot does not")
        print("have it. Log in once with `claude auth login`.")
    print("Installed. Waiting until both programs work ...")
    end = time.monotonic() + 600
    while time.monotonic() < end:
        time.sleep(3)
        x = _shown(repo)
        if x and x["written_at"] >= begun and all(
            x[k]["works"] for k in ("market_process", "dashboard")
        ):  # fmt: skip
            print("Both programs work: http://127.0.0.1:8000")
            print("They start by themselves from now on. You can close every window.")
            return 0
    return _no(f"they do not both work after ten minutes; look in {LOGS}")


def _no(why: str) -> int:
    print(f"Not ready: {why}", file=sys.stderr)
    return 1


def uninstall() -> int:
    _unload()
    for f in (PLIST, COPY):
        f.unlink(missing_ok=True)
    print("Removed. The bot does not run any more; its data were kept.")
    return 0


def _shown(repo: Path) -> dict[str, Any] | None:
    try:
        found: dict[str, Any] = json.loads(
            (repo / "data" / "launcher.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    return found


def status(repo: Path) -> int:
    x = _shown(repo)
    if x is None:
        return _no("the launcher has not run here")
    age = datetime.now(UTC) - datetime.fromisoformat(x["written_at"])
    if age.total_seconds() > 1200:
        print(f"The launcher does not run: its last sign of life was {x['written_at']}")
    print(json.dumps(x, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Keeps the bot running on a Mac, and up to date.")
    p.add_argument("command", choices=["install", "uninstall", "status", "run"])
    p.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--git", default="git")
    p.add_argument("--uv", default="uv")
    a = p.parse_args(argv)
    if a.command == "install":
        return install(a.repo)
    if a.command == "uninstall":
        return uninstall()
    if a.command == "status":
        return status(a.repo)
    launcher = Launcher(a.repo, LOGS, a.git, a.uv)

    def stop(_: int, __: FrameType | None) -> None:
        launcher.stopping.set()

    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, stop)
    launcher.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
