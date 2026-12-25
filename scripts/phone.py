"""Show the dashboard on your own phone, through your own Tailscale network.

    .venv/bin/python scripts/phone.py on
    .venv/bin/python scripts/phone.py off
    .venv/bin/python scripts/phone.py status

The dashboard keeps listening on this computer only. Tailscale passes it on to the devices of
your own network, encrypted, and never to the internet: this program has no option for that.
It uses http inside that network, because https would put the name of this computer in a
public register. The dashboard can only be looked at.
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

NAMES = Path(__file__).resolve().parent.parent / "data" / "dashboard_names.txt"
PLACES = (
    "/usr/local/bin/tailscale",
    "/opt/homebrew/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
)
PORT = 8000
TARGET = f"http://127.0.0.1:{PORT}"


class PhoneError(Exception):
    """What is wrong, and what to do about it."""


def tailscale() -> str:
    found = shutil.which("tailscale") or next((p for p in PLACES if Path(p).is_file()), None)
    if found is None:
        raise PhoneError(
            "Tailscale is not on this computer yet. Install it from "
            "https://tailscale.com/download, open it, log in, and run this again."
        )
    return found


def ask(*words: str) -> dict[str, Any]:
    """The answer of Tailscale as JSON. Changes nothing."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed commands, no shell
            [tailscale(), *words, "--json"],
            env={**os.environ, "TAILSCALE_BE_CLI": "1"},  # else the app opens its window
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False,
        )  # fmt: skip
        answer = json.loads(done.stdout or "null")
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise PhoneError(f"Tailscale gave no answer: {e}") from None
    if done.returncode:
        raise PhoneError(f"Open Tailscale and log in first. It said: {done.stderr.strip()[:300]}")
    return answer if isinstance(answer, dict) else {}


def my_name() -> str:
    found = ask("status")
    if found.get("BackendState") != "Running":
        raise PhoneError("Tailscale is not connected. Open it, log in, and run this again.")
    name = str((found.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
    if "." not in name:
        raise PhoneError("Tailscale gives this computer no name. Turn on MagicDNS in its settings.")
    return name


def shared(name: str) -> str | None:
    """What Tailscale shows at the address now: a target, or None."""
    now = ask("serve", "status")
    if "80" not in (now.get("TCP") or {}):
        return None
    pages = ((now.get("Web") or {}).get(f"{name}:80") or {}).get("Handlers") or {}
    target = (pages.get("/") or {}).get("Proxy")
    return str(target) if target and len(pages) == 1 else "something else"


def serve(*words: str) -> None:
    """Its output is shown, because it may ask for a permission with a link."""
    try:
        code = subprocess.run(  # noqa: S603 - fixed commands, no shell
            [tailscale(), "serve", *words],
            env={**os.environ, "TAILSCALE_BE_CLI": "1"},
            timeout=300, check=False,
        ).returncode  # fmt: skip
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PhoneError(f"Tailscale did not do it: {e}") from None
    if code:
        raise PhoneError("Tailscale did not do it. What it said is above.")


def dashboard(name: str) -> int | None:
    """How the dashboard answers under this name. None: it does not run."""
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    try:
        c.request("GET", "/health", headers={"Host": name})
        return c.getresponse().status
    except OSError:
        return None
    finally:
        c.close()


def on() -> str:
    name = my_name()
    now = shared(name)
    if now not in (None, TARGET):
        raise PhoneError(f"Tailscale already shows {now} at http://{name}. Nothing was changed.")
    NAMES.parent.mkdir(exist_ok=True)
    NAMES.write_text(f"{name}\n{name.split('.')[0]}\n", encoding="utf-8")
    if now is None:
        serve("--bg", "--http=80", TARGET)
        if shared(name) != TARGET:
            raise PhoneError("Tailscale does not show the dashboard yet. Run this again.")
    answer = dashboard(name)
    if answer == 400:
        raise PhoneError(
            "The dashboard still runs an older version. It updates by itself; "
            "run this again in 15 minutes."
        )
    if answer != 200:
        raise PhoneError("Tailscale is ready, but the dashboard does not run at the moment.")
    return (
        f"It works. Open this on your phone, with Tailscale on:\n\n    http://{name}\n\n"
        "Only devices in your own Tailscale network can see it."
    )


def off() -> str:
    NAMES.unlink(missing_ok=True)  # first, so that it is closed also if Tailscale fails
    if shared(my_name()) == TARGET:
        serve("--http=80", "off")
    return "The dashboard is no longer shown on your phone."


def status() -> str:
    name = my_name()
    if shared(name) != TARGET or not NAMES.is_file():
        return "The dashboard is not shown on your phone."
    if dashboard(name) != 200:
        return f"Shared at http://{name}, but the dashboard does not answer at the moment."
    return f"The dashboard is at http://{name}"


def main(words: list[str]) -> int:
    actions = {"on": on, "off": off, "status": status}
    if len(words) != 1 or words[0] not in actions:
        print("use: phone.py on | off | status")
        return 2
    try:
        print(actions[words[0]]())
    except PhoneError as e:
        print(e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
