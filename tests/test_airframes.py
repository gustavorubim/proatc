"""Each aircraft and livery comes back with the callsign it was last flown under. One callsign was kept for all of them: the
airliner's flight number stayed on when the Cessna was loaded."""

from __future__ import annotations

import json

import pytest

from proatc import airframes, voice_loop
from proatc import config as config_module
from proatc.airframes import LIVERY, Airframes
from proatc.config import Config
from proatc.flightplan import manual
from proatc.server import AppServer, build_state
from proatc.voice_loop import Session
from proatc.xpbridge import SimUnavailable, XPBridge

from .test_ifr import world  # noqa: F401  (a fixture)
from .test_state_errors import PARKED, session_at
from .whole_app import PATIENCE_S, soon
from .xplane import XPlane

AIRBUS, CESSNA = "Aircraft/Maker/A320/a320.acf", "Aircraft/Laminar Research/Cessna 172/c172.acf"


class Sim(XPBridge):
    """The app's own bridge, with the sim's state given."""

    def __init__(self) -> None:
        super().__init__()
        self.connected, self.reads, self.answers = True, 0, True
        self.folder = ""
        self.load("", None, "")

    def load(self, aircraft: str, number: int | None, folder: str) -> None:
        self._state = {**PARKED, "aircraft_file": aircraft, "livery": number}
        self.folder = folder

    def read_text(self, name: str) -> str:
        assert name == LIVERY
        self.reads += 1
        if not self.answers:
            raise SimUnavailable("busy")
        return self.folder


class Cockpit:
    """The app from one start to the next, on one data folder."""

    def __init__(self, world, folder) -> None:  # noqa: F811
        self.world, self.folder, self.sim = world, folder, Sim()
        self.start()

    def start(self) -> None:
        session, db = session_at(self.world, PARKED)
        self.told: list = []
        session._sink = self.told.append
        self.sim.callsign = str(config_module.load_settings().get("callsign") or "")
        session.bridge, self.session = self.sim, session
        session.airframes = Airframes(self.sim, self.folder / "data" / "callsigns.json", session._aircraft_changed)
        session.engine.set_plan(None)
        self.app = AppServer(Config(), 0, "token")
        self.app.session, self.app.db = session, db

    def load(self, aircraft: str, livery: str = "", number: int = 0) -> str:
        self.sim.load(aircraft, number, livery)
        return self.flown()

    def flown(self) -> str:
        """The callsign after the app has had the time to look."""
        for _ in range(3):
            self.session.airframes.look()
        state = build_state(self.session, self.app.db)
        json.dumps(state)
        return state["aircraft"]["callsign"]

    def type(self, callsign: str) -> None:
        self.app._command({"cmd": "callsign", "callsign": callsign})


@pytest.fixture
def cockpit(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    return Cockpit(world, tmp_path)


def test_each_aircraft_and_livery_comes_back_with_its_own_callsign(cockpit):
    assert cockpit.load(AIRBUS, "Aircraft/Maker/A320/liveries/British/", 1) == "G-ABCD"  # nothing typed: its registration
    cockpit.type("BAW123")
    assert cockpit.load(AIRBUS, "Aircraft/Maker/A320/liveries/EasyJet/", 2) == "G-ABCD"
    cockpit.type("EZY45")
    assert cockpit.load(CESSNA) == "G-ABCD"
    cockpit.type("Cirrus 4 GR")
    assert cockpit.load(AIRBUS, "Aircraft\\Maker\\A320\\liveries\\British\\", 1) == "BAW123"
    assert "last used" in cockpit.told[-1]["text"] and "BAW123" not in cockpit.told[-1]["text"]  # it is kept in the journal
    cockpit.start()
    assert cockpit.flown() == "BAW123"  # after a restart too
    assert cockpit.load(CESSNA) == "CIRRUS 4GR"
    cockpit.type("")
    assert cockpit.flown() == "G-ABCD"
    assert cockpit.load(AIRBUS, "Aircraft/Maker/A320/liveries/EasyJet/", 2) == "EZY45"
    assert cockpit.load(CESSNA) == "G-ABCD"  # forgotten where it was taken away, and only there


def test_one_kept_by_an_older_version_or_typed_before_the_sim_was_there_is_for_the_first_aircraft(cockpit):
    config_module.save_settings({"callsign": "N512SR"})
    cockpit.start()
    assert cockpit.load(CESSNA) == "N512SR" and cockpit.load(AIRBUS) == "G-ABCD" and cockpit.load(CESSNA) == "N512SR"


def test_a_plans_own_callsign_is_flown_under_and_the_aircrafts_is_not_lost(cockpit):
    cockpit.load(CESSNA)
    cockpit.type("N512SR")
    cockpit.session.set_plan(manual("LFXX", callsign="EZY45"))
    assert cockpit.flown() == "EZY45"
    cockpit.type("N900AB")  # typed after it: the last one given counts
    assert cockpit.flown() == "N900AB"
    cockpit.session.set_plan(manual("LFXX", callsign="EZY46"))
    assert cockpit.load(AIRBUS) == "EZY46" and cockpit.load(CESSNA) == "EZY46"  # the plan's, whatever is loaded
    cockpit.app._command({"cmd": "clear_plan"})
    assert cockpit.flown() == "N900AB"
    cockpit.session.set_plan(manual("LFXX", callsign="EZY46"))
    cockpit.session.set_plan(manual("LFXX"))  # another, with none of its own
    assert cockpit.flown() == "N900AB"


def test_the_livery_is_asked_for_once_and_only_when_the_aircraft_has_settled(cockpit):
    sim, look = cockpit.sim, cockpit.session.airframes.look
    sim.load(AIRBUS, 0, "old/")
    look()
    assert sim.reads == 0
    sim.load(AIRBUS, 3, "new/")  # the number a moment after the file
    look()
    assert sim.reads == 0
    sim.answers = False
    look()
    assert sim.reads == 1 and cockpit.session.airframes.name_of == ""  # no answer: nothing is taken for known
    sim.answers = True
    for _ in range(20):
        look()
    assert sim.reads == 2 and cockpit.session.airframes.name_of == f"{AIRBUS} | new"
    sim.connected = False
    look()
    assert cockpit.session.airframes.name_of  # the sim gone for a moment: the same aircraft


@pytest.mark.parametrize("text", ["", "[1, 2]", "{", '{"a": 1, "b": ""}', "null"])
def test_a_damaged_file_is_no_reason_to_stop(tmp_path, text):
    (tmp_path / "callsigns.json").write_text(text, encoding="utf-8")
    known = Airframes(Sim(), tmp_path / "callsigns.json", lambda callsign: None)
    assert known.callsign() == "" and not known.remember("BAW123")  # no aircraft yet
    known.name_of = "x"
    assert (
        known.remember("BAW123")
        and Airframes(Sim(), tmp_path / "callsigns.json", lambda callsign: None)._callsigns["x"] == "BAW123"
    )


def test_over_a_real_connection_as_the_session_makes_it(tmp_path, monkeypatch):
    monkeypatch.setattr(airframes, "LOOK_EVERY_S", 0.02)
    sim = XPlane(livery=1)
    sim.texts[LIVERY] = "Aircraft/x/liveries/Blue/"
    bridge = sim.bridge()
    told: list = []
    known = Airframes(bridge, tmp_path / "data" / "callsigns.json", told.append)
    known.start()
    try:
        monkeypatch.setitem(bridge.__dict__, "snapshot", lambda: {"aircraft_file": "x.acf", "livery": sim.values["livery"]})
        assert soon(lambda: told == [""], PATIENCE_S) and known.name_of == "x.acf | Aircraft/x/liveries/Blue"
        known.remember("BAW123")
        sim.texts[LIVERY], sim.values["livery"] = "Aircraft/x/liveries/Red/", 2
        assert soon(lambda: known.name_of.endswith("Red"), PATIENCE_S)
        sim.texts[LIVERY], sim.values["livery"] = "Aircraft/x/liveries/Blue/", 1
        assert soon(lambda: told[-1] == "BAW123", PATIENCE_S) and sim.read == [LIVERY] * 3
        assert bridge.read_text("sim/no/such/thing") == ""
    finally:
        known.close()
        bridge.stop()
        sim.close()


def test_the_session_starts_it_and_ends_it(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    session = Session(Config(), emit=lambda event: None)
    session.airframes = Airframes(Sim(), tmp_path / "c.json", session._aircraft_changed)
    session.airframes.start()
    session.close()
    session.airframes.join(PATIENCE_S)
    assert not session.airframes.is_alive() and voice_loop.Airframes is Airframes
