"""The callsign typed in the app. It could only be given on the form for a flight plan typed by hand, which asks for a
destination too: a tester changed the registration in each aircraft's file instead."""

import json

import pytest

from proatc import config as config_module
from proatc import flightreview, journals, realtraffic, replay
from proatc.config import Config
from proatc.flightplan import PlanError, callsign_text, manual
from proatc.intents import Intent
from proatc.server import REMOTE_COMMANDS, AppServer, build_state
from proatc.xpbridge import XPBridge, describe
from tests.test_ifr import ISSUE, world  # noqa: F401  (a fixture)
from tests.test_state_errors import PARKED, session_at


class Bridge(XPBridge):
    """The app's own bridge, with the sim's state given."""

    def __init__(self, state):
        super().__init__()
        self._state, self.connected = dict(state), True


@pytest.fixture
def app(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    session, db = session_at(world, PARKED)
    session.bridge = Bridge(PARKED)
    app = AppServer(Config(), 0, "token")
    app.session, app.db = session, db
    return app


def shown(app) -> tuple[str, str]:
    state = build_state(app.session, app.db)
    json.dumps(state)
    return state["aircraft"]["callsign"], state["callsign_set"]


def said(app) -> str:
    raw = app.session.bridge.snapshot()
    station = app.db.station(118100, raw["lat"], raw["lon"])
    return app.session.engine.handle(Intent("radio_check"), station, ISSUE, raw).text


def test_it_is_used_with_no_flight_plan_and_kept_for_the_next_run(app):
    assert shown(app) == ("G-ABCD", "") and said(app).startswith("Golf Alfa Bravo Charlie Delta")
    app._command({"cmd": "callsign", "callsign": "baw 123"})
    assert shown(app) == ("BAW123", "BAW123") and said(app).startswith("Speedbird one two three")
    assert config_module.load_settings()["callsign"] == "BAW123"
    assert app.session.engine._airline() == "BAW"
    app.session.engine.reset()  # "new flight" keeps it
    assert said(app).startswith("Speedbird one two three")
    app._command({"cmd": "callsign", "callsign": ""})
    assert shown(app) == ("G-ABCD", "") and said(app).startswith("Golf Alfa Bravo Charlie Delta")


def test_the_last_one_given_counts(app):
    app._command({"cmd": "callsign", "callsign": "N512SR"})
    app.session.set_plan(manual("LFXX"))  # a plan with none of its own
    assert shown(app) == ("N512SR", "N512SR")
    app.session.set_plan(manual("LFXX", callsign="EZY45"))
    assert shown(app) == ("EZY45", "") and config_module.load_settings()["callsign"] == ""
    app._command({"cmd": "callsign", "callsign": "N512SR"})  # typed after the plan was loaded
    assert shown(app) == ("N512SR", "N512SR") and said(app).startswith("November five one two Sierra Romeo")


def test_one_that_cannot_be_a_callsign_is_refused(app):
    for wrong in ("123", "B", "BAW 12345678", "BA$12"):
        with pytest.raises(PlanError):
            app._command({"cmd": "callsign", "callsign": wrong})
    assert shown(app) == ("G-ABCD", "")
    assert callsign_text(" g-abcd ") == "G-ABCD" and callsign_text("") == ""


def test_a_paired_phone_may_give_it():
    assert "callsign" in REMOTE_COMMANDS


def test_the_sim_unread_has_no_callsign_and_an_aircraft_with_no_registration_can_have_one():
    bridge = XPBridge()
    bridge.callsign = "BAW123"
    assert bridge.snapshot() == {}  # nothing read yet: not a state with a callsign alone in it
    assert describe({"callsign": "BAW123"}) == {"callsign": "BAW123", "callsign_spoken": "Speedbird one two three"}
    assert describe({"callsign": "", "tail_number": "G-ABCD"})["callsign"] == "G-ABCD"


def test_a_journal_keeps_it_for_the_replay_and_the_copy_to_share_hides_it():
    raw = {**PARKED, "callsign": "BAW123"}
    assert replay.snapshot(raw)["callsign"] == "BAW123"
    event = {"type": "atc", "text": "Speedbird one two three, hello", "context": {"raw": raw}}
    assert {"BAW123", "Speedbird one two three"} <= set(journals.callsigns([event]))
    copy = "".join(flightreview.anonymous([event], []))
    assert "BAW123" not in copy and "Speedbird" not in copy


def test_the_real_flight_of_that_number_is_not_other_traffic():
    other = {"id": "abc001", "callsign": "BAW123", "registration": "", "lat": 51.1, "lon": -1.0, "on_ground": False,
             "heading_true": 90.0, "speed_kt": 200.0, "altitude_ft": 5000.0, "ignored": ""}  # fmt: skip
    assert realtraffic.screen([other], {**PARKED, "callsign": "BAW123"})[0]["ignored"] == "your callsign"
