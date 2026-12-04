"""A pilot who makes mistakes (`proatc verify-flights --full --mistakes`), across test_world_full's made-up world, and
the engine faults that pilot found on real X-Plane data."""

import random
from types import SimpleNamespace

import pytest

from proatc.atis import Issue
from proatc.engine import Engine, Phase, Reply
from proatc.flightplan import FlightPlan
from proatc.intents import Intent
from proatc.mistakes import MISTAKES, MistakenPilot, choose, fly_mistaken
from proatc.navdata import AirportDB, build_index
from proatc.procedures import parse_cifp
from proatc.radio import current_station
from proatc.replychecks import ReplyWatch
from proatc.weather import Weather
from tests.test_realism import taxiing
from tests.test_world_full import full_world, taxiways  # noqa: F401  (a fixture)

FLIGHTS = 33


def test_flights_with_mistakes_still_reach_their_stand(full_world):  # noqa: F811
    db, shared, pairs, _ = full_world
    failed, made = [], set()
    for number, (origin, destination) in enumerate(random.Random(3).sample(pairs, FLIGHTS)):
        mistake = list(MISTAKES)[number % len(MISTAKES)]  # each of them three times, sooner and later in the flight
        plan = {mistake: number // len(MISTAKES) % MISTAKES[mistake]}
        problems, said = fly_mistaken(db, shared, origin, destination, plan=plan)
        made |= {name for name in MISTAKES if any(f"mistake: {name}" in line for line in said)}
        if problems:
            failed.append(f"{origin}-{destination}: " + "\n    ".join(f"{kind}: {detail}" for kind, detail in problems[:3]))
    assert not failed, f"{len(failed)} flights had a problem:\n" + "\n".join(failed[:6])
    assert len(made) >= len(MISTAKES) - 1  # few of its airports have a neighbour in range


def test_the_same_seed_makes_the_same_mistakes():
    assert choose(4, "EGAA", "EGBB")[1] == choose(4, "EGAA", "EGBB")[1]
    chosen = [choose(seed, "EGAA", "EGBB")[1] for seed in range(40)]
    assert {len(plan) for plan in chosen} == {1, 2} and set().union(*chosen) == set(MISTAKES)


# ---- the checks on every reply ------------------------------------------------------------------------------------


def field(ident, name, lat, lon, *frequencies, stands=True):
    runway = f"100 45.00 1 1 0.25 1 3 0  09 {lat} {lon - 0.02:.4f} 0 0 3 2 1 0 27 {lat} {lon + 0.02:.4f} 0 0 3 2 1 0"
    network = [row.replace("MAIN", "09/27") for row in taxiways(lat, lon - 0.02, lon + 0.02)] if stands else []
    return [f"1    100 0 0 {ident} {name}", f"1302 icao_code {ident}", runway, *network, *frequencies, ""]


WORLD = [
    "A", "1200 test", "",
    *field("EGHH", "Home", 51.0, -1.0, "1052 133600 CLNC DEL", "1053 121700 GND", "1054 119500 TWR", "1056 124300 DEP",
           "1055 125700 APP"),
    *field("EGTT", "Towerfield", 53.0, -1.0, "1054 118300 TWR", "1055 126500 APP", "1056 127300 Towerfield Tower"),
    *field("EGFF", "Faraway", 55.0, -1.0, "1054 118900 TWR"),
    *field("EGNN", "Bare", 57.0, -1.0, "1053 121800 GND", "1054 118700 TWR", stands=False),
]  # fmt: skip
ISSUE = Issue("K", Weather(wind_dir_true=270, wind_kt=9, qnh_hpa=1009), 43200.0)
STAND = (50.9905, -1.001)
DELIVERY, GROUND, TOWER, DEPARTURE = 133600, 121700, 119500, 124300


@pytest.fixture
def home(tmp_path):
    (tmp_path / "apt.dat").write_text("\n".join(WORLD), encoding="utf-8")
    build_index(tmp_path / "apt.dat", tmp_path / "apt.sqlite")
    db = AirportDB(tmp_path / "apt.sqlite")
    db.centers = None
    engine = Engine(db, seed=1, procedures=lambda ident: parse_cifp([]))
    engine.set_plan(FlightPlan("EGHH", "EGFF", [], 24000))
    return db, engine


def call(home, khz, name, where=STAND, **state):  # noqa: F811
    db, engine = home
    raw = {**taxiing(*where), "groundspeed_ms": 0.0, "com1_khz": khz, **state}
    reply = engine.handle(Intent(name), current_station(db, raw)[1], ISSUE, raw)
    if engine.flight.pending:
        engine.handle(
            Intent.from_dict(engine._readback_intent(engine.flight.pending.expect)), current_station(db, raw)[1], ISSUE, raw
        )
    return reply.text.split(", ", 1)[1]


def test_what_a_reply_must_not_do_is_found(home):
    db, engine = home
    raw = {**taxiing(*STAND), "groundspeed_ms": 0.0, "com1_khz": GROUND}
    station, found = current_station(db, raw)[1], []
    watch = ReplyWatch(engine, lambda kind, detail: found.append(kind), lambda: db.airport("EGHH"))

    def said(text, change=lambda: None, unasked=False):
        found.clear()

        def answer(*_):
            change()
            return Reply(text)

        watch.engine = SimpleNamespace(
            flight=engine.flight, db=db, now=lambda: 0.0, network=engine.network, procedures=engine.procedures,
            _offset_nm=engine._offset_nm, handle=answer, tick=answer,
        )  # fmt: skip
        watch.tick(station, None, raw) if unasked else watch.handle(Intent("other"), station, None, raw)
        return list(found)

    engine.flight.taxi_airport = "EGHH"
    assert said("G, taxi to holding point runway two seven via Bravo, Alfa and Alfa three, Q N H one zero zero niner") == []
    assert said("G, taxi to holding point runway two seven via Zulu") == ["a taxi route of another airport"]
    assert said("G, taxi to holding point runway one four") == ["a runway of another airport"]
    assert said("G, runway two seven, cleared for takeoff") == ["cleared for takeoff away from the runway"]
    assert said("G, contact Home Tower one one niner decimal five") == []
    assert said("G, contact Home Tower one one niner decimal six") == ["a frequency given is not answered by that controller"]
    assert said("G, roger", lambda: setattr(engine.flight, "squawk", "2141")) == ["the squawk changed without being said"]
    assert said("G, squawk two one four one") == [] and said("G, squawk two one four two") == [
        "a squawk that is not the flight's"
    ]
    assert said("G, roger", lambda: setattr(engine.flight, "cleared_ft", 6000)) == [
        "the cleared level changed without being said"
    ]
    assert said("G, climb flight level one two zero", lambda: setattr(engine.flight, "cleared_ft", 12000)) == []
    assert [said("G, information Kilo is now current", unasked=True) for _ in range(2)][1] == ["a controller repeats itself"]


# ---- engine faults ------------------------------------------------------------------------------------------------


def test_on_its_stand_a_flight_is_sent_for_its_clearance_before_it_taxis(home):
    for khz in (GROUND, TOWER):
        for asked in ("request_pushback", "request_taxi", "ready_for_departure"):
            text = call(home, khz, asked)
            assert text.endswith("contact Home Delivery one three three decimal six for clearance"), (khz, asked)
    assert home[1].flight.phase == Phase.PARKED
    assert "cleared to Faraway" in call(home, DELIVERY, "request_clearance")
    assert "push back and start approved" in call(home, GROUND, "request_pushback")


def test_a_flight_with_no_plan_is_not_held_for_a_clearance(home):
    home[1].set_plan(None)
    assert "taxi to holding point" in call(home, GROUND, "request_taxi")


def test_an_aircraft_on_its_stand_is_not_cleared_for_takeoff(home):
    call(home, DELIVERY, "request_clearance")
    assert call(home, TOWER, "ready_for_departure").endswith("contact Home Ground one two one decimal seven for taxi")
    assert "taxi to holding point" in call(home, GROUND, "request_taxi")
    assert "cleared for takeoff" in call(home, TOWER, "ready_for_departure", (51.0005, -0.98))


def departing(home, ident):
    home[1].set_plan(FlightPlan(ident, "EGFF" if ident != "EGFF" else "EGHH", [], 24000))


def test_a_tower_that_gives_clearances_gives_it_before_the_takeoff_clearance(home):
    departing(home, "EGTT")
    holding = (53.0005, -0.98)
    assert "cleared to Faraway" in call(home, 118300, "ready_for_departure", holding)
    assert "runway two seven, cleared for takeoff" in call(home, 118300, "ready_for_departure", holding)


def test_without_stands_in_the_scenery_a_flight_is_sent_for_its_clearance_before_takeoff(home):
    departing(home, "EGNN")
    apron = (56.995, -1.0)
    assert "taxi to holding point runway two seven" in call(home, 121800, "request_taxi", apron)
    holding = (57.0015, -0.98)
    text = call(home, 118700, "ready_for_departure", holding)
    assert text.endswith("contact Bare Ground one two one decimal eight for clearance")
    assert "cleared to Faraway" in call(home, 121800, "request_clearance", holding)
    assert "runway two seven, cleared for takeoff" in call(home, 118700, "ready_for_departure", holding)


def test_started_on_the_runway_a_flight_gets_its_clearance_from_the_tower_and_then_its_takeoff(home):
    lined_up = {"heading_true": 270.0, "heading_mag": 270.0}
    on_runway = (51.0, -0.981)
    assert "cleared to Faraway" in call(home, TOWER, "ready_for_departure", on_runway, **lined_up)
    assert "runway two seven, cleared for takeoff" in call(home, TOWER, "ready_for_departure", on_runway, **lined_up)


def test_a_clearance_after_the_taxi_keeps_its_runway_and_sends_the_flight_back_to_the_tower(home):
    db, engine = home
    departing(home, "EGNN")
    call(home, 121800, "request_taxi", (56.995, -1.0))
    engine.flight.runway = "09"  # not the one the wind would give now
    raw = {**taxiing(57.0015, -1.02), "groundspeed_ms": 0.0, "com1_khz": 121800}
    station = current_station(db, raw)[1]
    reply = engine.handle(Intent("ready_for_departure"), station, ISSUE, raw)  # ground gives clearances here
    assert "cleared to Faraway" in reply.text and "runway zero niner" in reply.text
    read = engine.handle(Intent.from_dict(engine._readback_intent(reply.expect)), station, ISSUE, raw)
    assert read.text.endswith("contact Bare Tower one one eight decimal seven when ready for departure")


def test_a_visual_flight_with_a_plan_is_cleared_for_takeoff_as_before(home):
    db, engine = home
    departing(home, "EGTT")
    raw = {**taxiing(53.0005, -0.98), "groundspeed_ms": 0.0, "com1_khz": 118300}
    station = current_station(db, raw)[1]
    reply = engine.handle(Intent("request_clearance", flight_rules="VFR"), station, ISSUE, raw)
    engine.handle(Intent.from_dict(engine._readback_intent(reply.expect)), station, ISSUE, raw)
    assert "cleared for takeoff" in engine.handle(Intent("ready_for_departure"), station, ISSUE, raw).text


def test_a_tower_without_a_ground_controller_gives_the_taxi_to_an_aircraft_ready_on_its_stand(home):
    home[1].set_plan(None)
    assert "taxi to holding point" in call(home, 118300, "ready_for_departure", (52.9905, -1.001))


def test_a_departure_that_checks_in_with_the_tower_again_is_not_cleared_to_land(home):
    """It dialled the tower instead of the centre. Cleared to land there, it had no call left to make at its destination."""
    call(home, DELIVERY, "request_clearance")
    flying = {"on_ground": 0, "agl_m": 600.0, "elevation_m": 630.0, "groundspeed_ms": 90.0}
    assert call(home, TOWER, "check_in", (51.02, -1.0), **flying).endswith("contact Home Departure one two four decimal three")
    assert home[1].flight.phase == Phase.AIRBORNE
    # Handed on already: the hand-off is said again.
    assert call(home, TOWER, "check_in", (51.03, -1.0), **flying).endswith("contact Home Departure one two four decimal three")
    # Back to land, it says so.
    assert "two seven" in call(home, TOWER, "inbound", (51.0, -0.9), **flying)


FINAL = {"on_ground": 0, "agl_m": 300.0, "elevation_m": 330.0, "groundspeed_ms": 70.0, "heading_true": 270.0, "vs_fpm": -700.0}
CLIMBING = {"on_ground": 0, "agl_m": 600.0, "elevation_m": 630.0, "groundspeed_ms": 90.0, "heading_true": 270.0, "vs_fpm": 1800.0}


def sent_to_departure(home):
    """Cleared, in the air, and told to contact departure, which the pilot does not do."""
    call(home, DELIVERY, "request_clearance")
    assert "contact Home Departure" in call(home, TOWER, "check_in", (51.0, -1.06), **CLIMBING)


def test_an_arrival_that_never_called_departure_is_answered_by_its_destinations_tower(home):
    sent_to_departure(home)
    assert "runway two seven, cleared to land" in call(home, 118900, "check_in", (55.0, -0.89), **FINAL)


def test_another_tower_far_from_the_controller_it_was_sent_to_does_not_send_a_flight_back_there(home):
    sent_to_departure(home)
    text = call(home, 118300, "check_in", (53.1, -1.2), **FINAL)  # 130 miles on: departure is out of range
    assert "Home Departure" not in text


def test_back_on_final_where_it_took_off_a_flight_is_answered_by_the_tower(home):
    sent_to_departure(home)
    assert "runway two seven, cleared to land" in call(home, TOWER, "check_in", (51.0, -0.89), **FINAL)


def test_back_on_final_without_a_hand_off_a_flight_is_answered_by_the_tower(home):
    call(home, DELIVERY, "request_clearance")
    assert "runway two seven, cleared to land" in call(home, TOWER, "check_in", (51.0, -0.89), **FINAL)


@pytest.mark.parametrize("plain_after", [False, True])
def test_a_pilot_who_says_visual_gets_no_instrument_clearance(home, plain_after):
    departing(home, "EGTT")
    stand, holding = (52.9905, -1.001), (53.0005, -0.98)
    db, engine = home

    def said(name, where, **rules):
        raw = {**taxiing(*where), "groundspeed_ms": 0.0, "com1_khz": 118300}
        reply = engine.handle(Intent(name, **rules), current_station(db, raw)[1], ISSUE, raw)
        engine.flight.pending = None  # read back
        return reply.text

    assert "push back" in said("request_pushback", stand, flight_rules="VFR")
    assert "taxi to holding point" in said("request_taxi", stand, flight_rules="VFR")
    assert "cleared for takeoff" in said("ready_for_departure", holding, **({} if plain_after else {"flight_rules": "VFR"}))


def test_visual_at_a_ground_controller_that_does_not_give_clearances(home):
    db, engine = home
    for name, wanted in (("request_pushback", "push back"), ("request_taxi", "taxi to holding point")):
        raw = {**taxiing(*STAND), "groundspeed_ms": 0.0, "com1_khz": GROUND}
        assert wanted in engine.handle(Intent(name, flight_rules="VFR"), current_station(db, raw)[1], ISSUE, raw).text


def test_an_approach_controller_asked_for_taxi_sends_the_flight_to_the_tower_where_there_is_no_ground(home):
    home[1].set_plan(None)
    for khz in (126500, 127300):
        text = call(home, khz, "request_taxi", (52.9905, -1.001))
        assert text.endswith("contact Towerfield Tower one one eight decimal three for taxi")
    text = call(home, 126500, "request_clearance", (52.9905, -1.001))
    assert text.endswith("contact Towerfield Tower one one eight decimal three for clearance")


def test_the_pilot_notices_a_readback_the_controller_lets_pass(full_world, monkeypatch):  # noqa: F811
    db, shared, pairs, _ = full_world
    monkeypatch.setattr(Engine, "_readback_errors", staticmethod(lambda *_: []))
    pilot = MistakenPilot(db, shared, *pairs[0], {"reads back a wrong item": 0}, random.Random(1))
    assert "a faulty readback is not corrected" in {kind for kind, _ in pilot.run()[0]}
