"""The app in the situations it is used in, one after another, for a real browser to look at.

    npm run build
    npm run look                      # every scene in every window: scripts/look.mjs
    uv run python -m tests.scenes     # only the engine's side: reads the name of a scene from each line of its input

A scene is the real server and session with a flight on it, on made-up airports, as in `tests/try_app.py`. What can differ
between two people who use the app is in `SCENES`, so that each way a plan is given, each place on the way and the copilot
on and off are met in the app's window, the radio bar, a phone and a tablet. Most faults that reached users were in a
combination of these that nobody had tried. To cover something new, add it to a scene rather than a scene for it.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from proatc import flightlog, server
from proatc.config import Config
from proatc.datis import RealAtis
from proatc.flightplan import FlightPlan

from .test_atistext import TPA, TPA_DEP
from .test_fitting import final, real
from .test_ifr import PLAN, a_world, at
from .test_radio_loop import FakePlayer, FakeTts
from .test_runway_choice import world as american_world
from .whole_app import WholeApp, no_connection, no_network, send

PAGE = Path(__file__).resolve().parents[1] / "out" / "renderer"
COCKPIT = {"com1_khz": 121900, "com2_khz": 118100, "com_selection": 6, "zulu_seconds": 43200.0, "ias_kt": 0.0, "vs_fpm": 0.0}
STAND = {**at(51.001, -1.0, on_ground=True), **COCKPIT}
CRUISE = {**at(51.0, 0.5, 36000, heading=90.0, speed=230.0), **COCKPIT, "com1_khz": 127500, "ias_kt": 270.0}
DOWN = {**at(51.02, 2.4, 9000, heading=90.0, speed=130.0), **COCKPIT, "com1_khz": 127500, "ias_kt": 240.0, "vs_fpm": -1200.0}

TYPED = {"destination": "LFXX", "cruise": "360", "route": "ALFAX UL9 BRAVO UM605 DELTA"}


@dataclass
class Scene:
    raw: dict[str, Any]
    plan: FlightPlan | None = None
    typed: dict[str, str] | None = None  # the plan as it is typed into the form
    copilot: str = "off"
    american: bool = False  # at an airport of the United States, with its real ATIS
    others: int = 0  # real aircraft around
    says: tuple[str, ...] = ()  # the calls made so far, each by its intent
    connected: bool = True  # X-Plane is running
    atc: dict[str, Any] = field(default_factory=dict)


SCENES = {
    "nothing loaded": Scene(STAND),
    "the sim is closed": Scene({}, PLAN, connected=False),
    "a plan from SimBrief, the copilot off": Scene(STAND, PLAN, says=("radio_check", "request_clearance")),
    "a plan from SimBrief, the copilot on": Scene(STAND, PLAN, copilot="full", says=("request_clearance", "readback")),
    "a plan typed in, the copilot off": Scene(STAND, typed=TYPED, says=("request_clearance",)),
    "a plan typed in with a word nobody knows": Scene(STAND, typed={**TYPED, "route": "QQQQQ DCT NOWHERE"}, copilot="readbacks"),
    "a plan from a file": Scene(STAND, replace(PLAN, source="file"), copilot="readbacks"),
    "visual rules with no plan": Scene({**STAND, **at(51.0, -1.2, 2500)}, says=("initial_call", "request_transit"), others=2),
    "the cruise with others around": Scene(
        CRUISE, PLAN, copilot="full", others=40, says=("check_in", "request_descent", "mayday")
    ),
    "on the way down, no copilot": Scene(DOWN, PLAN, others=3, says=("check_in", "request_information")),
    "an American airport and its real ATIS": Scene(
        STAND, typed={"destination": "KXXX", "cruise": "350", "route": ""}, american=True, says=("request_clearance",)
    ),
}


class Stage:
    """Where one scene at a time is played."""

    def __init__(self) -> None:
        self.app: WholeApp | None = None
        self.folder: tempfile.TemporaryDirectory | None = None
        self.patch = pytest.MonkeyPatch()

    def play(self, name: str) -> dict[str, Any]:
        """The scene begins; where its windows connect to, and with what."""
        self.clear()
        scene = SCENES[name]
        self.folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        # As deep as X-Plane's own files lie: its folder is found from theirs (`AirportDB.xplane_root`).
        folder = Path(self.folder.name) / "X-Plane 12" / "Global Scenery" / "Global Airports" / "Earth nav data"
        folder.mkdir(parents=True)
        for secret in ("OPENROUTER_API_KEY", "SIMBRIEF_USER", "ADSBLOL_KEY"):
            self.patch.delenv(secret, raising=False)
        self.patch.setattr(flightlog, "known_secrets", lambda: [])
        no_network(self.patch, no_connection)
        config = Config()
        config.atc.copilot = scene.copilot
        for key, value in scene.atc.items():
            setattr(config.atc, key, value)
        raw = dict(scene.raw)
        if scene.american:
            db, engine = american_world(folder)
            airport = db.airport("KXXX")
            raw |= {"lat": airport.lat + 0.002, "lon": airport.lon, "wx_source": 1}
            now = time.strftime("%H%M", time.gmtime())
            entries = [
                {"type": "arr", "code": "D", "time": now, "datis": TPA},
                {"type": "dep", "code": "Q", "time": now, "datis": TPA_DEP},
            ]
            engine.real_atis = RealAtis(lambda ident: entries, background=False)
            world = (db, engine, None)
        else:
            world = a_world(folder)
        app = self.app = WholeApp(folder, self.patch, world, config)
        session = app.session
        session.tts, session.player = FakeTts(), FakePlayer()
        self.patch.setenv("PROATC_WEB_DIR", str(PAGE))
        self.patch.setattr(server, "AirportDB", lambda: world[0])
        session.engine.set_plan(scene.plan)
        if scene.others:
            raw = real(raw, *(final(2 + n, ident=f"abc{n:03}") for n in range(scene.others)))
        session.bridge.state, session.bridge.connected = raw, scene.connected
        for loop in (app.app._state_loop, session.run_forever):
            threading.Thread(target=loop, daemon=True).start()
        with app.window() as window:
            time.sleep(0.2)
            if scene.typed:
                send(window, "plan", **scene.typed)
                time.sleep(0.3)
            for intent in scene.says:
                send(window, "click", text=intent.replace("_", " ").capitalize(), label=intent, intent={"intent": intent})
                time.sleep(0.3)  # as a person would: one call after another
        return {
            "scene": name,
            "port": app.listener.socket.getsockname()[1],
            "token": "app-token",
            "remote": app.port,
            "device": app.pair(),
        }

    def clear(self) -> None:
        if self.app is not None:
            self.app.close()
        self.patch.undo()
        self.app, self.folder = None, None


def main() -> int:
    if not (PAGE / "index.html").is_file():
        print("The page is not built yet: npm run build", file=sys.stderr)
        return 1
    stage = Stage()
    print(json.dumps({"scenes": list(SCENES)}), flush=True)
    for line in sys.stdin:
        print(json.dumps(stage.play(line.strip())), flush=True)
    stage.clear()
    return 0


if __name__ == "__main__":
    sys.exit(main())
