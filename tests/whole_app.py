"""The engine's server with a flight on it, its windows and paired phones, and an example of every command there is.

`WholeApp` is the real `AppServer` and `Session`, on made-up airports (tests/test_ifr.py), with stand-ins for the sim, the
sound card and the talk key. Its folder is the test's own. `COMMANDS` has one example of each command of
src/shared/protocol.ts: a new one fails tests/test_private.py until it is here.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
from websockets.sync.client import connect
from websockets.sync.server import serve

from proatc import config as config_module
from proatc import server, voice_loop
from proatc.atis import AtisBook
from proatc.config import Config
from proatc.faacharts import Library
from proatc.server import AppServer

from .test_ifr import PLAN, at

FLYING = {**at(51.0, 0.5, 13000), "com1_khz": 127500, "com2_khz": 118100, "com_selection": 6, "zulu_seconds": 43200.0,
          "ias_kt": 240.0, "vs_fpm": 0.0}  # fmt: skip


def no_connection(*_):
    raise httpx.ConnectError("no connection in the tests")


COMMANDS: dict[str, dict] = {
    "ptt": {"down": True},
    "say": {"text": "Westland Control, request lower"},
    "phrase": {"text": "I want to go lower"},
    "click": {"text": "Radio check", "intent": {"intent": "radio_check"}, "label": "Radio check"},
    "set_key": {"key": "sk-or-made-up-for-the-tests"},
    "xplane_folder": {"path": "C:/no such folder"},
    "simbrief": {"user": "nobody"},
    "plan": {"destination": "LFXX", "cruise": "360", "route": "ALFAX BRAVO"},
    "plan_files": {},
    "plan_file": {"file": "no such file", "cruise": "360"},
    "choose_plan_file": {"path": "no such file.fms"},
    "callsign": {"callsign": "WLD451"},
    "rules": {"rules": "IFR"},
    "clear_plan": {},
    "tune": {"mhz": "132.100"},
    "settings": {"changes": {"atc": {"holding": True}}},
    "capture_ptt": {},
    "record_hotkey": {"action": "what_next"},
    "cancel_hotkey": {},
    "remove_hotkey": {"on": "key f9"},
    "hotkey_actions": {},
    "typing": {"on": True},
    "clear_joystick": {},
    "explain": {},
    "what_next": {},
    "save_log": {},
    "reset_cost": {},
    "debrief": {},
    "review_flight": {},
    "share_flight": {},
    "new_flight": {},
    "chart": {"ident": "EGXX"},
    "map_tiles": {"tiles": [[51, 0]], "size": 32, "terrain": True, "water": True},
    "map_lines": {"box": [50, -1, 52, 1], "borders": True, "airspace": True},
    "map_route": {},
    "briefing": {},
    "charts": {},
    "chart_page": {"ident": "EGXX", "file": "00001AD.PDF"},
    "lead_aircraft": {"aircraft": "zibo", "on": True},
    "sound_check": {},
    "builtin": {"do": "use", "model": "no such model"},
    "sound_check_answer": {"heard": None},
    "report": {"hide": True},
    "pair_device": {},
    "forget_devices": {},
}


class Key:
    """The talk key, as the session holds it."""

    def __init__(self):
        self.pressed = threading.Event()

    def press(self) -> None:
        self.pressed.set()

    def release(self) -> None:
        self.pressed.clear()

    def is_key(self, key) -> bool:
        return False

    def set_key(self, name: str) -> None:
        pass

    def stop(self) -> None:
        pass


class Sim:
    """An aircraft that hangs where it is and takes any frequency."""

    host, port, connected, callsign = "127.0.0.1", 8086, True, ""

    def __init__(self, state: dict):
        self.state, self.takes, self.power = dict(state), True, SimpleNamespace(enabled=False)

    def snapshot(self) -> dict:
        return dict(self.state)

    def write(self, key: str, value) -> None:
        if self.takes:
            self.state[key] = value

    def stop(self) -> None:
        pass


class Idle:
    """A part of the session that does nothing here."""

    names: tuple = ()
    error, player, party = "", None, None
    playing = False

    def __getattr__(self, name: str):
        return lambda *args, **more: None


PATIENCE_S = 60.0  # what comes in a moment is waited for this long: on a computer with much else to do it is no fault


def soon(true, seconds: float = PATIENCE_S) -> bool:
    """Whether it becomes true in a moment: for what another thread is about to do. `seconds`: for what should not."""
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            return False
        time.sleep(0.002)
    return True


class WholeApp:
    def __init__(self, folder: Path, monkeypatch, world, config: Config | None = None):
        web = folder / "web"
        web.mkdir(parents=True, exist_ok=True)
        (web / "index.html").write_text("<!doctype html><title>Pro ATC</title>", encoding="utf-8")
        for module in (config_module, server, voice_loop):
            monkeypatch.setattr(module, "PROJECT_DIR", folder)
        monkeypatch.setenv("PROATC_WEB_DIR", str(web))
        self.folder = folder
        config = config or Config()
        config.remote.port, config.remote.enabled = 0, True  # any port the system gives
        self.app = app = AppServer(config, 0, "app-token")
        app.charts = Library(folder / "charts", no_connection)
        db, engine, centers = world
        db.centers, db.metars = centers, None
        session = self.session = app.session
        session.bridge, session.db, session.book, session.engine = Sim(FLYING), db, AtisBook(), engine
        session.centers, session.metars, session.navdata = centers, None, None
        session.stt, session.tts = SimpleNamespace(device="cpu"), SimpleNamespace(engine_name="kokoro", voices=list)
        session.player, session.recorder, session.joystick, session.broadcaster = Idle(), Idle(), Idle(), Idle()
        session.second_radio, session.datalink = SimpleNamespace(player=Idle(), stop=lambda: None), Idle()
        session.ptt = Key()
        engine.set_plan(PLAN)
        session.ready = True
        self.listener = serve(app._handle, "127.0.0.1", 0)
        threading.Thread(target=self.listener.serve_forever, daemon=True).start()
        app.set_remote(True)
        self.port = app.remote.socket.getsockname()[1]

    def close(self) -> None:
        self.app.set_remote(False)
        self.listener.shutdown()

    def window(self, token: str = "app-token"):
        """The app's own window, on this computer."""
        return connect(
            f"ws://127.0.0.1:{self.listener.socket.getsockname()[1]}/?token={token}", max_queue=None, open_timeout=PATIENCE_S
        )

    def device(self, token: str, **more):
        """Another device that comes with this token, or code."""
        return connect(f"ws://127.0.0.1:{self.port}/?token={token}", **{"max_queue": None, "open_timeout": PATIENCE_S, **more})

    def pair(self) -> str:
        """A phone is paired; what it gets to come back with."""
        self.app.open_pairing()
        with self.device(self.app.remote_info()["code"]) as phone:
            while (message := json.loads(phone.recv(timeout=PATIENCE_S))).get("type") != "paired":
                pass
        return message["device"]


def send(connection, name: str, **more) -> None:
    connection.send(json.dumps({"cmd": name, **{**COMMANDS.get(name, {}), **more}}))


def no_network(monkeypatch, answer) -> None:
    """Whatever would go out on the network is given to `answer(request)` instead: a response, or an exception."""
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, request: answer(request))
    # Nothing is opened, so nothing is made ready for it either: reading the certificates takes a third of a second each time.
    for name in ("__init__", "close", "__exit__"):
        monkeypatch.setattr(httpx.HTTPTransport, name, lambda self, *args, **more: None)
    monkeypatch.setattr(httpx.HTTPTransport, "__enter__", lambda self: self)
