"""The dashboard on the owner's phone: the names it answers to, and ``scripts/phone.py``.

Tailscale is played by a small program that keeps its settings in a file.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from scripts import phone

from btcbot.api.app import create_app
from btcbot.api.names import NAMES_FILE, read_names

NAME = "desk.fake-net.ts.net"
FAKE = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
home = Path(__file__).parent
state = json.loads((home / "state.json").read_text())
words = sys.argv[1:]
with (home / "calls.txt").open("a") as f:
    f.write(" ".join(words) + "\\n")
assert os.environ["TAILSCALE_BE_CLI"] == "1"
if words == ["status", "--json"]:
    print(json.dumps(state["status"]))
elif words == ["serve", "status", "--json"]:
    print(json.dumps(state["serve"]))
elif state.get("refuses"):
    sys.exit("planted")
elif words == ["serve", "--bg", "--http=80", "http://127.0.0.1:8000"]:
    state["serve"] = {{"TCP": {{"80": {{"HTTP": True}}}}, "Web": {{"{NAME}:80": {{
        "Handlers": {{"/": {{"Proxy": "http://127.0.0.1:8000"}}}}}}}}}}
elif words == ["serve", "--http=80", "off"]:
    state["serve"] = {{}}
else:
    sys.exit("unknown words")
(home / "state.json").write_text(json.dumps(state))
"""


class Fake:
    def __init__(self, home: Path) -> None:
        self.home = home
        self.change(status={"BackendState": "Running", "Self": {"DNSName": NAME + "."}}, serve={})

    def change(self, **new: Any) -> None:
        file = self.home / "state.json"
        old = json.loads(file.read_text()) if file.is_file() else {}
        file.write_text(json.dumps(old | new))

    @property
    def shown(self) -> bool:
        return bool(json.loads((self.home / "state.json").read_text())["serve"])

    @property
    def changes(self) -> list[str]:
        calls = (self.home / "calls.txt").read_text().splitlines()
        return [c for c in calls if not c.endswith("--json")]


@pytest.fixture
def net(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fake:
    program = tmp_path / "tailscale"
    program.write_text(FAKE)
    program.chmod(0o755)
    monkeypatch.setattr(phone, "tailscale", lambda: str(program))
    monkeypatch.setattr(phone, "NAMES", tmp_path / "data" / NAMES_FILE)
    monkeypatch.setattr(phone, "PORT", 1)  # nothing listens there
    return Fake(tmp_path)


@pytest.fixture
def desk(net: Fake, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A dashboard that knows the names in the file, at a free port."""

    class Page(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            known = self.headers["Host"] in read_names(phone.NAMES)
            self.send_response(200 if known else 400)
            self.end_headers()

        def log_message(self, *_: object) -> None: ...

    server = HTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(phone, "PORT", server.server_port)
    yield
    server.shutdown()
    server.server_close()


# ------------------------------------------------------------ the dashboard
def test_a_name_in_the_file_opens_the_dashboard_at_once(tmp_path: Path) -> None:
    c, file = TestClient(create_app(db=tmp_path / "x.sqlite")), tmp_path / NAMES_FILE

    def code(host: str) -> int:
        return c.get("/health", headers={"host": host}).status_code

    assert code(NAME) == 400
    file.write_text(f"{NAME.upper()}\ndesk\n")
    assert [code(h) for h in (NAME, "desk", "127.0.0.1:8000")] == [200, 200, 200]
    assert [code(h) for h in ("evil.example", "x." + NAME, "fake-net.ts.net")] == [400, 400, 400]
    good = {"host": NAME, "origin": f"http://{NAME}"}
    with c.websocket_connect("/api/v1/stream", headers=good):
        pass
    file.unlink()
    assert code(NAME) == 400


@pytest.mark.parametrize("text", ["*", "*.ts.net", "", "a b", "http://x", "-x", "x.", "\0"])
def test_a_line_that_is_no_name_opens_nothing(tmp_path: Path, text: str) -> None:
    (tmp_path / NAMES_FILE).write_text(text + "\n")
    assert read_names(tmp_path / NAMES_FILE) == []


def test_an_unreadable_file_opens_nothing(tmp_path: Path) -> None:
    (tmp_path / NAMES_FILE).write_bytes(b"\xff\xfe\xff")
    c = TestClient(create_app(db=tmp_path / "x.sqlite"))
    assert c.get("/health", headers={"host": "127.0.0.1"}).status_code == 200
    assert c.get("/health", headers={"host": NAME}).status_code == 400


# --------------------------------------------------------------- the script
def test_both_sides_use_the_same_file_and_only_this_computer() -> None:
    assert phone.NAMES.name == NAMES_FILE and phone.NAMES.parent.name == "data"
    assert phone.TARGET == "http://127.0.0.1:8000"
    assert "funnel" not in Path(phone.__file__).read_text().lower()  # never to the internet


def test_on_twice_status_and_off(net: Fake, desk: None, capsys: pytest.CaptureFixture[str]) -> None:
    assert phone.main(["status"]) == 0 and "not shown" in capsys.readouterr().out
    assert phone.main(["on"]) == 0 and f"http://{NAME}\n" in capsys.readouterr().out
    assert read_names(phone.NAMES) == [NAME, "desk"] and net.shown
    assert phone.main(["on"]) == 0
    assert phone.main(["status"]) == 0 and NAME in capsys.readouterr().out
    assert phone.main(["off"]) == 0
    assert not phone.NAMES.exists() and not net.shown
    assert phone.main(["off"]) == 0  # nothing left to do
    assert net.changes == ["serve --bg --http=80 http://127.0.0.1:8000", "serve --http=80 off"]


@pytest.mark.parametrize(
    "pages",
    [
        {"/": {"Proxy": "http://127.0.0.1:3000"}},
        {"/files": {"Path": "/x"}},
        {"/": {"Proxy": phone.TARGET}, "/files": {"Path": "/x"}},  # "off" would close both
    ],
)
def test_something_else_that_is_shared_is_left_alone(
    net: Fake, desk: None, capsys: pytest.CaptureFixture[str], pages: dict[str, Any]
) -> None:
    other = {"TCP": {"80": {"HTTP": True}}, "Web": {f"{NAME}:80": {"Handlers": pages}}}
    net.change(serve=other)
    assert phone.main(["on"]) == 1 and "Nothing was changed" in capsys.readouterr().out
    assert phone.main(["off"]) == 0
    assert net.changes == [] and not phone.NAMES.exists()


def test_what_is_wrong_is_said(net: Fake, desk: None, capsys: pytest.CaptureFixture[str]) -> None:
    for status, words in (
        ({"BackendState": "NeedsLogin"}, "log in"),
        ({"BackendState": "Running", "Self": {"DNSName": ""}}, "MagicDNS"),
        ({"BackendState": "Running", "Self": None}, "MagicDNS"),
    ):
        net.change(status=status)
        assert phone.main(["on"]) == 1 and words in capsys.readouterr().out
        assert not phone.NAMES.exists()
    net.change(status={"BackendState": "Running", "Self": {"DNSName": NAME + "."}}, refuses=True)
    assert phone.main(["on"]) == 1 and "did not do it" in capsys.readouterr().out
    assert phone.main([]) == 2


def test_a_dashboard_that_is_old_or_off_is_named(
    net: Fake, desk: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(phone, "dashboard", lambda _: 400)
    assert phone.main(["on"]) == 1 and "15 minutes" in capsys.readouterr().out


def test_a_dashboard_that_does_not_run_is_named(
    net: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    assert phone.main(["on"]) == 1 and "does not run" in capsys.readouterr().out
    assert phone.main(["status"]) == 0 and "does not answer" in capsys.readouterr().out


def test_without_tailscale_it_says_where_to_get_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(phone, "PLACES", ())
    monkeypatch.setenv("PATH", "")
    assert phone.main(["on"]) == 1 and "tailscale.com/download" in capsys.readouterr().out
