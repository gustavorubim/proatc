"""A visual flight and the radar controllers: it finds its own way to the field and is handed to the tower. Up to 0.58.0
approach vectored it like an instrument one: six miles from the runway, it was sent eighteen miles out."""

import math
import re

import pytest

from proatc import replay, vfr
from proatc.engine import Engine
from proatc.flightplan import FlightPlan
from proatc.intents import Intent
from proatc.navdata import distance_nm
from tests.test_ifr import CALLSIGN, at
from tests.test_vfr import ISSUE, MURK, labels, world  # noqa: F401  (a fixture)

NEAR, FAR = (40.0, -100.13), (40.0, -100.6)  # six miles west of Deltaville, whose runway in use is 27, and twenty-eight
TO_TOWER = "contact Deltaville Tower one one eight decimal three"


@pytest.fixture
def deltaville(world):  # noqa: F811
    db, engine = world
    engine.flight.has_been_airborne = True
    return engine, db.station(125000, 40.0, -100.0)


def flying(where, feet=2500, heading=90):
    return {**at(*where, feet=feet, heading=heading, speed=55), "ias_kt": 110, "vs_fpm": 0, "squawk": 1200}


def departed_vfr(engine):
    engine.flight.rules = engine.flight.said_rules = "VFR"


def said_nothing(engine):
    pass


def filed(engine):
    engine.flight.plan = FlightPlan(origin="KXAA", destination="KXBB", cruise_ft=3500)
    departed_vfr(engine)


def cancelled(engine):
    engine.flight.plan = FlightPlan(origin="KXAA", destination="KXBB", cruise_ft=5000)
    engine.flight.rules = "IFR"
    station = engine.db.station(125000, 40.0, -100.0)
    assert "cancellation received" in engine.handle(Intent("cancel_ifr"), station, ISSUE, flying(FAR)).text
    engine.flight.pending = None  # the squawk, read back


def is_vectored(text: str) -> bool:
    return bool(re.search(r"heading (?!to)|report established|descend|climb|from touchdown|expect .* approach", text))


@pytest.mark.parametrize("flight", [departed_vfr, said_nothing, filed, cancelled])
@pytest.mark.parametrize("call", [{}, {"flight_rules": "VFR"}])
def test_near_the_field_it_is_told_how_to_join_and_given_to_the_tower(deltaville, flight, call):
    engine, approach = deltaville
    flight(engine)
    reply = engine.handle(Intent("inbound", **call), approach, ISSUE, flying(NEAR))
    assert reply.text.endswith(f"roger, enter right downwind runway two seven, altimeter two niner niner two, {TO_TOWER}")
    assert reply.expect == {"runway": "27", "frequency": "118.300"}
    assert engine.flight.arrival is None and engine.flight.rules == "VFR"


@pytest.mark.parametrize("flight", [departed_vfr, said_nothing, filed, cancelled])
def test_flown_to_the_field_it_is_never_vectored_and_never_taken_away_from_it(deltaville, flight):
    engine, approach = deltaville
    flight(engine)
    clock = [0.0]
    engine.now = lambda: clock[0]
    raw, heard = flying(FAR), []
    heard.append(engine.handle(Intent("inbound"), approach, ISSUE, raw).text)
    assert "proceed to the field V F R, expect runway two seven" in heard[0]
    for _ in range(1200):
        clock[0] += 1
        raw = {**raw, "lon": raw["lon"] + 55 / 1852 / 60 / math.cos(math.radians(40))}
        reply = engine.tick(approach, ISSUE, raw)
        if reply is not None:
            heard.append(reply.text)
            if TO_TOWER in reply.text:
                break
    assert len(heard) == 2 and heard[1].startswith(f"{CALLSIGN}, enter right downwind runway two seven")
    assert not any(map(is_vectored, heard)), heard
    assert distance_nm(raw["lat"], raw["lon"], 40.0, -100.0) == pytest.approx(vfr.TO_TOWER_NM, abs=0.1)


def test_an_instrument_flight_is_still_vectored(deltaville):
    engine, approach = deltaville
    engine.flight.plan = FlightPlan(origin="KXAA", destination="KXBB", cruise_ft=5000)
    engine.flight.rules = "IFR"
    assert is_vectored(engine.handle(Intent("check_in"), approach, ISSUE, flying(FAR, 5000)).text)


def test_a_filed_flight_that_said_nothing_is_an_instrument_one_until_it_says_otherwise(deltaville):
    engine, approach = deltaville
    engine.flight.plan = FlightPlan(origin="KXAA", destination="KXBB", cruise_ft=5000)
    assert engine.rules_taken() == "IFR" and "Cancel IFR" in labels(engine, approach, flying(NEAR))
    assert is_vectored(engine.handle(Intent("check_in"), approach, ISSUE, flying(NEAR)).text)
    assert engine.flight.arrival is not None
    reply = engine.handle(Intent("inbound", flight_rules="VFR"), approach, ISSUE, flying(NEAR))
    assert TO_TOWER in reply.text and engine.flight.arrival is None and engine.flight.heading_assigned is None


def test_cancelling_ifr_ends_the_vectors_of_a_flight_that_was_never_cleared(deltaville):
    engine, approach = deltaville
    engine.flight.plan = FlightPlan(origin="KXAA", destination="KXBB", cruise_ft=5000)
    engine.handle(Intent("check_in"), approach, ISSUE, flying(NEAR))
    reply = engine.handle(Intent("cancel_ifr"), approach, ISSUE, flying(NEAR))
    assert "I F R cancellation received" in reply.text and engine.flight.arrival is None  # and not "you are V F R already"
    for miles in range(60):
        assert engine.tick(approach, ISSUE, flying((40.0, -100.13 + miles / 1000))) is None


def test_cancel_ifr_is_offered_while_approach_is_vectoring(deltaville):
    engine, approach = deltaville
    engine.flight.plan, engine.flight.rules = FlightPlan(origin="KXAA", destination="KXBB", cruise_ft=5000), "IFR"
    engine.handle(Intent("check_in"), approach, ISSUE, flying(NEAR))
    assert engine.flight.arrival is not None and "Cancel IFR" in labels(engine, approach, flying(NEAR))


def test_vectors_are_there_for_the_asking_and_can_be_ended(deltaville):
    engine, approach = deltaville
    departed_vfr(engine)
    assert "Request vectors" in labels(engine, approach, flying(NEAR))
    assert is_vectored(engine.handle(Intent("request_vectors"), approach, ISSUE, flying(NEAR)).text)
    assert engine.flight.arrival is not None and "Own navigation" in labels(engine, approach, flying(NEAR))
    ended = engine.handle(Intent("cancel_ifr"), approach, ISSUE, flying(NEAR)).text
    assert ended == f"{CALLSIGN}, roger, resume own navigation, maintain V F R" and engine.flight.arrival is None


def test_an_instrument_approach_is_there_for_the_asking(deltaville):
    engine, approach = deltaville
    departed_vfr(engine)
    engine.handle(Intent("request_approach", approach="ILS"), approach, ISSUE, flying(FAR))
    assert engine.flight.arrival is not None


def test_levels_and_holds_are_its_own(deltaville):
    engine, approach = deltaville
    departed_vfr(engine)
    engine.flight.contacted.add(approach.key)
    for name in ("request_climb", "request_descent"):
        assert engine.handle(Intent(name), approach, ISSUE, flying(FAR)).text == (
            f"{CALLSIGN}, altitude at your discretion, maintain V F R"
        )
    assert "at your discretion" in engine.handle(Intent("request_hold"), approach, ISSUE, flying(FAR)).text
    assert engine.flight.arrival is None and engine.flight.cleared_ft is None and engine.flight.hold is None


def test_an_emergency_is_brought_in_whatever_it_flew_as(deltaville):
    engine, approach = deltaville
    departed_vfr(engine)
    engine.handle(Intent("mayday"), approach, ISSUE, flying(FAR))
    assert engine.flight.emergency and not vfr.visual(engine.flight, flying(FAR))


def test_in_weather_below_minima_it_is_asked_what_it_wants(deltaville):
    engine, approach = deltaville
    departed_vfr(engine)
    assert "say intentions" in engine.handle(Intent("inbound"), approach, MURK, flying(NEAR)).text
    assert engine.flight.arrival is None


def test_up_where_only_instrument_flights_go_a_flight_with_no_plan_is_one(deltaville):
    engine, _ = deltaville
    assert vfr.visual(engine.flight, flying(FAR, 9500)) and not vfr.visual(engine.flight, flying(FAR, 31000))


def test_a_visual_departure_is_given_no_levels_by_departure(deltaville):
    engine, approach = deltaville
    departed_vfr(engine)
    engine.flight.origin_ident, engine.flight.vfr_from = "KXBB", "KXBB"
    engine.handle(Intent("request_flight_following"), approach, ISSUE, flying(NEAR))
    engine.flight.pending = None
    for step in range(120):
        reply = engine.tick(approach, ISSUE, flying((40.0, -100.13 - step / 100), heading=270))
        assert reply is None or not is_vectored(reply.text), reply.text


# ---- chosen in the app -------------------------------------------------------------------------


def test_the_choice_in_the_window_is_what_the_controllers_go_by(deltaville):
    engine, approach = deltaville
    engine.flight.plan = FlightPlan(origin="KXAA", destination="KXBB", cruise_ft=5000)
    engine.handle(Intent("check_in"), approach, ISSUE, flying(NEAR))
    assert engine.say_rules("VFR") and engine.rules_taken() == "VFR" and engine.flight.arrival is None
    assert engine.tick(approach, ISSUE, flying(NEAR)) is None
    assert TO_TOWER in engine.handle(Intent("inbound"), approach, ISSUE, flying(NEAR)).text
    assert not engine.say_rules("IFR")  # it is a visual flight now, on the radio: the controller is asked
    assert engine.summary()["flight_rules"] == "VFR" and engine.rules_taken() is None


def test_chosen_ifr_with_no_plan_it_is_vectored(deltaville):
    engine, approach = deltaville
    assert engine.say_rules("IFR") and not engine.say_rules("SVFR")
    assert is_vectored(engine.handle(Intent("inbound"), approach, ISSUE, flying(FAR)).text)


def test_a_cleared_flight_is_not_changed_by_the_window(deltaville):
    engine, _ = deltaville
    engine.flight.rules = "IFR"
    assert not engine.say_rules("VFR") and engine.flight.rules == "IFR" and engine.flight.said_rules is None


def test_a_replay_is_given_the_choice_at_the_same_moment(world):  # noqa: F811
    db, engine = world

    def entry(t, kind, raw=None, **fields):
        return {"t": t, "type": kind, **fields, **({"context": {"raw": raw}} if raw else {})}

    where = {**flying(NEAR), "com1_khz": 125000, "com1_hz_833": 125000}
    call = [
        entry(2.0, "pilot", where, text="inbound"),
        entry(2.1, "understood", where, intent=Intent("inbound").__dict__),
        entry(2.2, "atc", where, text="(as it was)"),
    ]
    for chosen, vectored in ((None, True), ("VFR", False)):
        events = [entry(1.0, "rules", rules=chosen)] if chosen else []
        plan = {"origin": "KXAA", "destination": "KXBB", "cruise_ft": 5000}
        made = []

        def make(seed, made=made):
            made.append(Engine(db, seed=1, airspace=engine.airspace, procedures=engine.procedures))
            return made[-1]

        replay.replay({"plan": plan, "events": [*events, *call]}, db, make)
        assert (made[0].flight.said_rules == "VFR") is not vectored


def test_at_a_field_with_radar_and_no_tower_it_goes_over_to_the_advisory_frequency(tmp_path):
    from proatc.navdata import AirportDB, build_index
    from tests.test_vfr import FIELDS

    (tmp_path / "apt.dat").write_text(
        FIELDS.replace("1054 118300 Deltaville Tower", "1051 122700 Deltaville CTAF"), encoding="utf-8"
    )
    build_index(tmp_path / "apt.dat", tmp_path / "a.sqlite")
    for following in (False, True):
        engine = Engine(AirportDB(tmp_path / "a.sqlite"), seed=1)
        engine.flight.has_been_airborne, engine.flight.following = True, following
        reply = engine.handle(Intent("inbound"), engine.db.station(125000, 40.0, -100.0), ISSUE, flying(NEAR))
        assert reply.text.endswith("change to advisory frequency one two two decimal seven approved")
        assert ("radar service terminated" in reply.text) is following and not engine.flight.following
