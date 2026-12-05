"""A fault in one part of the window's state left the whole window without a state, with only "state: TypeError"
to show for it and nothing in the journal: no plan, no radio, no airport, and no way to tell what had failed."""

import json
from types import SimpleNamespace

import pytest

from proatc import config as config_module
from proatc.atis import AtisBook
from proatc.config import Config
from proatc.events import failure
from proatc.flightplan import PlanError, manual
from proatc.intents import Intent
from proatc.server import AppServer, build_state
from proatc.traffic import sim_targets
from proatc.voice_loop import Session
from proatc.xpbridge import XPBridge, _Ref, decode_value
from tests.test_ifr import ISSUE, at, world  # noqa: F401  (a fixture)
from tests.test_radio_loop import FakeBridge

PARKED = {**at(51.003, -1.0, on_ground=True), "com1_khz": 118100, "zulu_seconds": 43200.0}


def session_at(world, raw):  # noqa: F811
    db, engine, centers = world
    db.centers = centers
    session = Session(Config(), emit=lambda event: None)
    session.bridge, session.db, session.book, session.engine = FakeBridge(raw), db, AtisBook(), engine
    session.stt, session.ready = SimpleNamespace(device="cpu"), True
    return session, db


def test_a_part_that_fails_is_left_out_and_the_rest_is_shown(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    session, db = session_at(world, PARKED)
    session.engine.set_plan(manual("LFXX", "360"))

    def broken(raw):
        return abs(raw.get("not_sent"))

    session.engine.taxi_map = lambda raw: broken({"not_sent": None})
    failed: list = []
    state = build_state(session, db, failed)
    json.dumps(state)
    assert state["map"] is None  # the part that failed
    assert state["plan"]["destination"] == "LFXX" and state["radio"]["station"]["callsign"] == "Westfield Tower"
    assert state["airport"]["ident"] == "EGXX" and state["flight"] is not None
    assert [name for name, _ in failed] == ["airport map"]
    text = failure(failed[0][1])
    assert text.startswith("TypeError: bad operand type for abs(): 'NoneType' (server.py:")  # the last line of Pro ATC's
    # Without a list to collect them (the tests), a failure is raised as before.
    with pytest.raises(TypeError):
        build_state(session, db)


def test_what_failed_is_said_once_and_kept_in_the_journal(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    server = AppServer(Config(), port=0, token="t")
    said = []
    server.session.emit = said.append
    try:
        raise TypeError("bad operand type for abs(): 'NoneType'")
    except TypeError as error:
        fault = error
    for _ in range(3):  # every 0.7 s while it lasts
        server._report([("airport map", fault)])
    assert len(said) == 1 and said[0]["type"] == "error"
    assert said[0]["text"].startswith("The airport map could not be shown: TypeError: bad operand type for abs()")
    assert "test_state_errors.py:" in said[0]["text"]
    for n in range(50):  # a fault whose text changes each time: not said for ever
        server._report([("traffic map", ValueError(str(n)))])
    assert len(said) == 20


def test_a_value_x_plane_cannot_write_is_not_kept_as_none():
    """X-Plane writes a reading that is not a number as null. Kept as None, it reached code that expects a number
    ('bad operand type for abs(): NoneType' in the ATIS on a Mac); as if not sent, that code takes its default."""
    bridge = XPBridge()
    bridge._refs = {7: _Ref("vs_fpm", 7, "float"), 8: _Ref("ias_kt", 8, "float")}
    bridge._handle({"type": "dataref_update_values", "data": {"7": -500.0, "8": 142.0}})
    bridge._handle({"type": "dataref_update_values", "data": {"7": None}})
    assert bridge.snapshot() == {"ias_kt": 142.0}
    assert abs(bridge.snapshot().get("vs_fpm", 0.0)) == 0.0
    # In a list (the traffic the sim tracks), such an item is an empty slot, as zero is.
    assert decode_value("float_array", [0.0, None, 51.2]) == [0.0, 0, 51.2]
    assert decode_value("float_array", [None]) is None
    lats, lons, eles = [0.0, None, 51.2], [0.0, None, -1.0], [0.0, None, 300.0]
    raw = {
        key: decode_value("float_array", value) for key, value in (("tcas_lat", lats), ("tcas_lon", lons), ("tcas_ele_m", eles))
    }
    assert [target.index for target in sim_targets(raw)] == [2]


def test_a_callsign_can_be_given_without_simbrief(world):  # noqa: F811
    """Without a SimBrief plan, the controllers could only use the registration of the aircraft in the sim."""
    db, engine, _ = world
    plan = manual("LFXX", "360", callsign=" baw 123 ")
    assert plan.callsign == "BAW123" and plan.summary()["callsign"] == "BAW123"
    assert manual("LFXX").callsign is None  # none given: the aircraft's registration, as before
    assert manual("LFXX", callsign="N-512SR").callsign == "N-512SR"
    for bad in ("1234", "B", "BAW123456", "BAW/12"):
        with pytest.raises(PlanError):
            manual("LFXX", callsign=bad)
    engine.set_plan(plan)
    tower = db.station(118100, 51.0, -1.0)
    reply = engine.handle(Intent("radio_check"), tower, ISSUE, at(51.003, -1.0, on_ground=True)).text
    assert reply == "Speedbird one two three, Westfield Tower, reading you five"
