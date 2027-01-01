"""The app's real page in a browser, with a flight on it, and no X-Plane, no key and no sound.

    npm run build
    uv run python -m tests.try_app             # parked at an airport, nothing loaded
    uv run python -m tests.try_app --plan      # the same, with a flight plan loaded
    uv run python -m tests.try_app --flying    # in the cruise, with the plan loaded

Each call there is a button for is answered by the rules, as in the app. It is the real server and session on the made-up
airports of tests/test_ifr.py, with stand-ins for the sim, the sound card and the talk key (tests/whole_app.py). Open the
address it prints and type the code: the page is the one a paired phone or tablet gets, so what only the app's own window
shows (Settings, Hotkeys) is not there. Everything it writes is in a folder that is removed at the end. It ends by itself
after half an hour, or with Ctrl+C.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from proatc import flightlog, server

from .test_ifr import PLAN, a_world, at
from .test_radio_loop import FakePlayer, FakeTts
from .whole_app import FLYING, WholeApp, no_connection, no_network

PAGE = Path(__file__).resolve().parents[1] / "out" / "renderer"
PARKED = {**at(51.001, -1.0, on_ground=True), "com1_khz": 121900, "com2_khz": 118100, "com_selection": 6,
          "zulu_seconds": 43200.0, "ias_kt": 0.0, "vs_fpm": 0.0}  # fmt: skip


def open_app(folder: Path, patch: pytest.MonkeyPatch, plan: bool = False, flying: bool = False) -> WholeApp:
    """The app, with its page and its state kept up to date as when it runs."""
    for secret in ("OPENROUTER_API_KEY", "SIMBRIEF_USER", "ADSBLOL_KEY"):
        patch.delenv(secret, raising=False)
    patch.setattr(flightlog, "known_secrets", lambda: [])
    no_network(patch, no_connection)
    world = a_world(folder)
    app = WholeApp(folder, patch, world)
    app.session.tts, app.session.player = FakeTts(), FakePlayer()  # a call is answered, and nothing sounds
    patch.setenv("PROATC_WEB_DIR", str(PAGE))
    patch.setattr(server, "AirportDB", lambda: world[0])
    app.session.engine.set_plan(PLAN if plan or flying else None)
    app.session.bridge.state = dict(FLYING if flying else PARKED)
    for loop in (app.app._state_loop, app.session.run_forever):
        threading.Thread(target=loop, daemon=True).start()
    return app


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.try_app", description=__doc__.splitlines()[0])
    parser.add_argument("--plan", action="store_true", help="with a flight plan loaded")
    parser.add_argument("--flying", action="store_true", help="in the cruise, with the plan loaded")
    parser.add_argument("--minutes", type=float, default=30.0, help="how long it stays open")
    given = parser.parse_args(argv)
    if not (PAGE / "index.html").is_file():
        print("The page is not built yet: npm run build")
        return 1
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, pytest.MonkeyPatch.context() as patch:
        app = open_app(Path(folder), patch, given.plan, given.flying)
        try:
            print(f"Open http://127.0.0.1:{app.port}", flush=True)
            end, code = time.monotonic() + given.minutes * 60, ""
            while time.monotonic() < end:
                if not app.app.pairing_open():  # a code is good for one device, and for a few minutes
                    app.app.open_pairing()
                if (now := app.app.remote_info()["code"]) != code:
                    code = now
                    print(f"Code {code}", flush=True)
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
