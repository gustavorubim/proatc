"""Faults found in an outside review of 0.44.1, each reproduced here before it was fixed."""

import pytest

from proatc.config import Config
from proatc.engine import NOTHING_TO_READ_BACK, READBACK_CORRECT, Engine, Phase
from proatc.flightplan import FlightPlan, PlanError, cruise_level, manual
from proatc.intents import Intent
from proatc.navdata import AirportDB, build_index
from proatc.voice_loop import NEW_FLIGHT, Session, this_flight
from tests.test_phase3 import FIELD, ISSUE, STAND, state

# A second airport, far enough to fly to, whose name is said without its code: "Eastfield".
EASTFIELD = """
1    300 0 0 LFXY Eastfield Intl
1302 icao_code LFXY
100 45.00 1 1 0.25 1 3 0  08 49.0000 2.0000 0 0 3 2 1 0 26 49.0000 2.0500 0 0 3 2 1 0
""".strip().splitlines()


@pytest.fixture
def db(tmp_path):
    apt = tmp_path / "apt.dat"
    apt.write_text("\n".join(FIELD[:-1] + EASTFIELD + FIELD[-1:]), encoding="utf-8")
    build_index(apt, tmp_path / "a.sqlite")
    return AirportDB(tmp_path / "a.sqlite")


def stations(db):
    return (db.station(khz, *STAND) for khz in (121900, 121700, 118100))


# ---- a clearance asked for with no plan loaded ----


@pytest.mark.parametrize("said", ["LFXY", "Eastfield"])
def test_a_clearance_to_an_airport_with_no_plan_loaded_makes_that_airport_the_plan(db, said):
    """Before: 'cleared to Eastfield as filed, squawk', with no altitude and no plan, so that nothing brought the
    flight down at the other end."""
    engine = Engine(db, seed=1)
    delivery, _, _ = stations(db)
    clearance = engine.handle(Intent("request_clearance", destination=said, flight_rules="IFR"), delivery, ISSUE, state())
    plan = engine.flight.plan
    assert plan is not None and (plan.origin, plan.destination, plan.route) == ("EGXX", "LFXY", [])
    assert "cleared to Eastfield" in clearance.text and "climb" in clearance.text, clearance.text
    assert clearance.expect["altitude"] == engine.flight.cleared_ft == 6000
    assert engine.summary()["cleared_level"] == "6,000 ft"


def test_a_place_that_is_no_airport_known_is_cleared_by_name_with_an_initial_altitude(db):
    engine = Engine(db, seed=1)
    delivery, _, _ = stations(db)
    clearance = engine.handle(Intent("request_clearance", destination="Salt Lake City"), delivery, ISSUE, state())
    assert engine.flight.plan is None
    assert "cleared to Salt Lake City as filed, departure runway two seven, climb altitude six thousand feet" in clearance.text
    assert set(clearance.expect) == {"squawk", "altitude"}


def test_an_airport_is_found_by_its_spoken_name_only_when_the_name_is_its_own(db):
    assert db.named("Eastfield").ident == "LFXY" and db.named("eastfield").ident == "LFXY"
    assert db.named("East") is None and db.named("Westfield") is None and db.named("") is None


# ---- the frequency a correct readback sends the flight to ----


def test_the_frequency_given_with_readback_correct_is_the_hand_off_to_follow(db):
    """Before: 'readback correct, contact Ground ... when ready for push and start' set no next frequency, so the
    app offered no tune, and auto-tune and the copilot had nothing to follow."""
    engine = Engine(db, seed=1)
    delivery, ground, _ = stations(db)
    engine.handle(Intent("request_clearance", destination="LFXY"), delivery, ISSUE, state())
    assert engine.summary().get("next_frequency") is None
    done = engine.handle(Intent("readback", squawk=engine.flight.squawk, altitude=engine.flight.cleared_ft), delivery, ISSUE,
                         state())  # fmt: skip
    assert done.text.endswith("contact Testfield Ground one two one decimal seven when ready for push and start")
    assert engine.summary()["next_frequency"] == "121.700"
    assert engine.flight.next_contact == (delivery.key, "Testfield Ground one two one decimal seven")
    # Calling ground is the hand-off made.
    engine.handle(Intent("request_pushback"), ground, ISSUE, state())
    assert engine.flight.next_frequency is None


# ---- held for traffic ----


def test_ready_for_departure_is_not_offered_while_the_tower_holds_the_flight_for_traffic(db):
    engine = Engine(db, seed=1)
    _, _, tower = stations(db)
    at_hold = state(51.0010, -0.9800)
    engine.flight.squawk, engine.flight.rules, engine.flight.phase, engine.flight.runway = "4521", "IFR", Phase.TAXI_OUT, "27"
    engine.flight.contacted.add(tower.key)

    def labels():
        return [item["label"] for item in engine.suggestions(tower, ISSUE, at_hold)]

    assert "Ready for departure" in labels()
    engine.flight.waiting_takeoff = True  # "hold short runway two seven, traffic on a four mile final"
    assert "Ready for departure" not in labels()
    engine.flight.waiting_takeoff = False
    assert "Ready for departure" in labels()


# ---- why the controller said nothing ----


def test_silence_says_why(db):
    """Before: every silent answer showed 'Readback correct. The controller stays silent.', even to 'thank you'."""
    engine = Engine(db, seed=1)
    delivery, ground, _ = stations(db)
    thanks = engine.handle(Intent("acknowledge"), delivery, ISSUE, state())
    assert thanks.text == "" and thanks.note.startswith("Acknowledged")
    nothing = engine.handle(Intent("readback"), delivery, ISSUE, state())
    assert nothing.text == "" and nothing.note == NOTHING_TO_READ_BACK
    engine.handle(Intent("request_taxi"), ground, ISSUE, state())
    read = engine.handle(Intent("readback", runway="27"), ground, ISSUE, state())
    assert read.text == "" and read.note == READBACK_CORRECT


# ---- a second flight without restarting ----


def test_a_new_plan_while_stopped_on_the_way_out_keeps_the_clearance(db):
    """Before: any stop (a holding point, a queue) counted as parked, and loading a plan there wiped the squawk, the
    taxi clearance and every contact."""
    engine = Engine(db, seed=1)
    delivery, ground, _ = stations(db)
    began = []
    engine.on_new_flight = lambda: began.append(True)
    engine.handle(Intent("request_clearance", destination="LFXY"), delivery, ISSUE, state())
    engine.handle(Intent("readback", squawk=engine.flight.squawk, altitude=6000), delivery, ISSUE, state())
    engine.handle(Intent("request_taxi"), ground, ISSUE, state())
    engine.handle(Intent("readback", runway="27"), ground, ISSUE, state())
    squawk = engine.flight.squawk
    at_hold = state(51.0010, -0.9800)
    engine._observe(at_hold)  # stopped at the holding point
    assert engine.flight.phase == Phase.TAXI_OUT
    engine.set_plan(manual("LFXY", "FL240"))
    assert engine.flight.squawk == squawk and ground.key in engine.flight.contacted and not began


def test_a_new_plan_at_the_stand_or_after_landing_begins_a_new_flight(db):
    engine = Engine(db, seed=1)
    delivery, _, _ = stations(db)
    began = []
    engine.on_new_flight = lambda: began.append(True)
    engine.handle(Intent("request_clearance", destination="LFXY"), delivery, ISSUE, state())
    engine._observe(state())
    engine.set_plan(manual("LFXY", "FL240"))
    assert engine.flight.squawk is None and not engine.flight.contacted and began == [True]

    engine.flight.has_been_airborne, engine.flight.phase = True, Phase.TAXI_IN  # landed, and stopped on the way in
    engine.set_plan(FlightPlan("LFXY", "EGXX"))
    assert not engine.flight.has_been_airborne and began == [True, True]


def test_a_debrief_is_of_the_flight_since_the_last_new_flight():
    entries = [
        {"t": 1, "type": "pilot", "text": "first flight"},
        {"t": 2, "type": "info", "text": NEW_FLIGHT},
        {"t": 3, "type": "pilot", "text": "second flight"},
        {"t": 4, "type": "info", "text": "New flight plan loaded"},  # not the marker
        {"t": 5, "type": "atc", "text": "answer"},
    ]
    assert [entry["t"] for entry in this_flight(entries)] == [3, 4, 5]
    assert this_flight(entries[:1]) == entries[:1]  # no new flight yet: the whole run


# ---- the cruise level typed in the plan form ----


@pytest.mark.parametrize(
    "typed, feet",
    [("FL350", 35000), ("350", 35000), ("fl 350", 35000), ("35000", 35000), ("35,000 ft", 35000), ("FL90", 9000),
     (36000, 36000), ("", None), (None, None)],
)  # fmt: skip
def test_a_cruise_level_is_read_as_a_flight_level_or_feet(typed, feet):
    assert cruise_level(typed) == feet


@pytest.mark.parametrize("typed", ["FL35O", "350.0", "-50", "FL 3S0", "5", "700", "FL005", "35 000 feet please"])
def test_a_cruise_level_that_is_not_one_is_refused_not_read_in_part(typed):
    """Before: only the digits were kept: 'FL35O' became 3,500 ft and '350.0' 3,500 ft."""
    with pytest.raises(PlanError):
        cruise_level(typed)
    with pytest.raises(PlanError):
        manual("LFXY", typed)


def test_the_debrief_does_not_count_the_calls_of_the_flight_before(tmp_path, monkeypatch):
    """Before: it counted every call since the app was opened."""
    monkeypatch.setattr("proatc.config.PROJECT_DIR", tmp_path)
    monkeypatch.setattr("proatc.voice_loop.PROJECT_DIR", tmp_path)
    session = Session(Config(), emit=lambda event: None)
    for _ in range(3):
        session.emit({"type": "pilot", "text": "radio check", "source": "typed"})
    session.emit({"type": "info", "text": NEW_FLIGHT})
    session.emit({"type": "pilot", "text": "request taxi", "source": "typed"})
    assert session.debrief()["transmissions"] == 1
