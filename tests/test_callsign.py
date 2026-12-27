"""The callsign typed in the app. It could only be given on the form for a flight plan typed by hand, which asks for a
destination too: a tester changed the registration in each aircraft's file instead."""

import json

import pytest

from proatc import config as config_module
from proatc import flightreview, heard, journals, realtraffic, replay, report, voice_loop
from proatc import phraseology as say
from proatc.atis import AtisBook
from proatc.callsigns import Partial
from proatc.config import Config
from proatc.flightplan import PlanError, callsign_text, manual
from proatc.intents import Intent
from proatc.server import REMOTE_COMMANDS, AppServer, build_state
from proatc.xpbridge import XPBridge, describe
from tests.test_ifr import ISSUE, world  # noqa: F401  (a fixture)
from tests.test_radio_loop import FakeBridge, FakePlayer, FakePtt, FakeTts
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


# ---- a name and a number: "Cirrus 4 Golf Romeo" ------------------------------------------------------------------


@pytest.mark.parametrize(
    "written, kept, spoken",
    [
        ("Cirrus 4 GR", "CIRRUS 4GR", "Cirrus four Golf Romeo"),  # a tester's: the field took ten characters
        ("Cirrus 4 Golf Romeo", "CIRRUS 4GR", "Cirrus four Golf Romeo"),
        ("cirrus four golf romeo", "CIRRUS 4GR", "Cirrus four Golf Romeo"),
        ("Cirrus4GR", "CIRRUS 4GR", "Cirrus four Golf Romeo"),
        ("Cirrus N4GR", "CIRRUS N4GR", "Cirrus November four Golf Romeo"),
        ("King Air 4GR", "KING AIR 4GR", "King Air four Golf Romeo"),
        ("Air Force One", "AIR FORCE 1", "Air Force one"),
        ("Medevac 12", "MEDEVAC 12", "Medevac one two"),
        # An airline by its name on the radio is its flight number: its gates and its runways go with it.
        ("Speedbird 123", "BAW123", "Speedbird one two three"),
        ("Air Canada 12", "ACA12", "Air Canada one two"),
        ("K L M 123", "KLM123", "K L M one two three"),
        ("Delta 45", "DAL45", "Delta four five"),
        # Letters said as words, with no name.
        ("Delta Echo Alfa Bravo Charlie", "DEABC", "Delta Echo Alfa Bravo Charlie"),
        ("November 512 Sierra Romeo", "N512SR", "November five one two Sierra Romeo"),
        # As before: a code with no known name, and registrations.
        ("XQZ 77", "XQZ77", "X-ray Quebec Zulu seven seven"),
        ("N 512 SR", "N512SR", "November five one two Sierra Romeo"),
        ("VH-ABC", "VH-ABC", "Victor Hotel Alfa Bravo Charlie"),
        ("RA-12345", "RA-12345", "Romeo Alfa one two three four five"),
    ],
)
def test_it_may_be_typed_as_it_is_said(written, kept, spoken):
    assert callsign_text(written) == kept and say.filed_callsign(kept) == spoken
    assert callsign_text(kept) == kept  # typed again as the app shows it


@pytest.mark.parametrize(
    "wrong", ["Cirrus", "Mayday 1", "Runway 27", "Cirrus 1234567", "Cirrus $4", "Cirrus \u00e94", "A" * 21 + " 1"]
)
def test_a_name_that_would_be_no_callsign_is_refused_with_the_reason(wrong):
    with pytest.raises(PlanError):
        callsign_text(wrong)


def test_a_name_is_used_shown_and_kept(app):
    app._command({"cmd": "callsign", "callsign": "Cirrus 4 Golf Romeo"})
    assert shown(app) == ("CIRRUS 4GR", "CIRRUS 4GR") and said(app).startswith("Cirrus four Golf Romeo, ")
    assert config_module.load_settings()["callsign"] == "CIRRUS 4GR"
    assert app.session.engine._airline() is None  # not parked and cleared as an airliner
    app.session.set_plan(manual("LFXX", callsign="King Air four Golf Romeo"))
    assert shown(app) == ("KING AIR 4GR", "") and said(app).startswith("King Air four Golf Romeo, ")


def test_a_name_is_taken_out_of_what_the_pilot_says():
    for own, calls in {
        "CIRRUS 4GR": ("Cirrus 4 Golf Romeo, request taxi", "Request taxi, Cirrus 4GR", "Cirrus Golf Romeo request taxi",
                       "request taxi, four golf romeo"),
        "KING AIR 4GR": ("King Air 4GR request taxi", "Request taxi, King Air Golf Romeo"),
    }.items():  # fmt: skip
        for call in calls:
            assert heard.addressed(call, say.filed_callsign(own)) == ["request", "taxi"], call


def test_a_name_is_hidden_in_a_copy_to_share_and_the_copy_still_replays():
    raw = {**PARKED, "callsign": "CIRRUS 4GR"}
    events = [
        {"type": "atc", "text": "Cirrus four Golf Romeo, taxi via Golf", "context": {"raw": raw}},
        {"type": "pilot", "text": "taxi via Golf, Cirrus 4 golf romeo"},
        {"type": "pilot", "text": "Cirrus Golf Romeo, ready"},
    ]
    copy = "".join(flightreview.anonymous(events, []))
    assert not {"cirrus", "4gr", "golf romeo"} & {part for part in ("cirrus", "4gr", "golf romeo") if part in copy.lower()}
    assert "via Golf" in copy
    stand_in = json.loads(flightreview.anonymous(events, [])[0])["context"]["raw"]["callsign"]
    assert stand_in == flightreview.STAND_IN  # a callsign as filed, not the words it is said with
    names = report.callsigns(events)
    assert {"CIRRUS 4GR", "Cirrus four Golf Romeo"} <= set(names) and {"CIRRUS 4GR"} <= set(journals.callsigns(events))
    assert "irrus" not in Partial(names).sub("#", "Cirrus, four golf romeo")


def test_a_free_reply_is_given_the_callsign_the_pilot_flies_under_not_the_registration(world, tmp_path):  # noqa: F811
    """Before: the language model was told the sim aircraft's registration, and answered the flight by it."""
    session, db = session_at(world, PARKED)
    session.engine.set_plan(manual("LFXX", callsign="Cirrus 4GR"))
    raw, asked = {**PARKED, "com1_khz": 118100}, []

    class Model:
        def reply(self, transcript, context, station_key="free", **more):
            asked.append(context)
            return "Roger."

        def remember(self, station_key, transcript, answer):
            pass

    session.engine.handle = lambda *args, **more: None  # not a standard call: left to the model
    voice_loop._respond("how is your day", "typed", None, 0.0, Config(), FakeBridge(raw), db, AtisBook(), FakeTts(), Model(),
                        FakePlayer(), FakePtt, engine=session.engine, emit=lambda event: None)  # fmt: skip
    assert (asked[0]["callsign"], asked[0]["callsign_spoken"]) == ("CIRRUS 4GR", "Cirrus four Golf Romeo")
