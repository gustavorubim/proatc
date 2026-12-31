"""Cleared for the approach from the arrival: "descend via the arrival, cleared I L S approach".

Measured on real city pairs. Reno's TARVR2 publishes an altitude at each waypoint down to SPOON (11,000 ft), where the
I L S to runway 35L begins. Approach cleared the I L S from 45 miles out, and held the aircraft to SPOON at 13,300 ft,
the terrain grid's altitude for the whole cell: every such arrival came to final well above the glide path. So did
Denver's LONGZ4 to 16R and Palm Springs's SIZLR4 to 31L. Real arrivals cross those fixes at the arrival's altitudes.
"""

from types import SimpleNamespace

import pytest

from proatc import flights, ifr
from proatc.centers import CenterIndex, parse_atc
from proatc.engine import Engine
from proatc.flightplan import FlightPlan
from proatc.intents import Intent
from proatc.navdata import AirportDB, build_index
from proatc.navfix import NavFix
from proatc.procedures import parse_cifp
from proatc.replychecks import ReplyWatch
from tests.test_descend_via import row
from tests.test_ifr import APT, ATC, CALLSIGN, CIFP_EAST, CIFP_WEST, ISSUE, at

# From the west along 51 north to Echox, where the I L S to runway 27 is published to begin (at 4,000 ft).
FIXES = {"STRTT": [(51.0, 3.8)], "MIDDL": [(51.0, 4.6)], "ECHOX": [(51.0, 4.9)], "OTHER": [(50.7, 4.6)]}
ARRIVALS = [
    *CIFP_EAST,
    row(0, "DOWN1A", "STRTT"), row(1, "DOWN1A", "MIDDL", "+", "06000"), row(2, "DOWN1A", "ECHOX", " ", "04000"),
    # The same track, with no altitude in the data at the waypoint on the way.
    row(0, "HOLE1A", "STRTT"), row(1, "HOLE1A", "MIDDL"), row(2, "HOLE1A", "ECHOX", " ", "04000"),
    # Round by a waypoint eighteen miles to the south: fifty miles to Echox where straight there is twenty-five.
    row(0, "LOOP1A", "STRTT"), row(1, "LOOP1A", "MIDDL", "+", "06000"), row(2, "LOOP1A", "OTHER", "+", "06000"),
    row(3, "LOOP1A", "ECHOX", " ", "04000"),
]  # fmt: skip
GRID = {(51, 4): 9000, (51, 3): 9000}  # the terrain's floor, for the whole of each cell
HERE = at(51.0, 4.25, feet=9800, heading=90)  # 25 miles before Echox, 42 from the runway


def arrive(tmp_path, name="DOWN1A", runway: str | None = "27", extra=(), raw=HERE, fixes=FIXES):
    tmp_path.mkdir(parents=True, exist_ok=True)
    apt = tmp_path / "apt.dat"
    apt.write_text("\n".join(APT), encoding="utf-8")
    build_index(apt, tmp_path / "a.sqlite")
    db = AirportDB(tmp_path / "a.sqlite")
    procedures = {"EGXX": parse_cifp(CIFP_WEST), "LFXX": parse_cifp([*ARRIVALS, *extra])}
    engine = Engine(db, seed=1, procedures=lambda ident: procedures.get(ident, parse_cifp([])),
                    centers=CenterIndex(parse_atc(ATC)), navfix=NavFix(fixes=fixes, mora=GRID), holding="never")  # fmt: skip
    engine.set_plan(FlightPlan("EGXX", "LFXX", ["STRTT", name], 22000, star=name, arrival_runway=runway))
    flight = engine.flight
    flight.has_been_airborne, flight.origin_ident, flight.cleared_ft, flight.descent_given = True, "EGXX", 10000, True
    station = db.station(124300, 51.0, 5.0)
    return engine, station, engine.handle(Intent("check_in"), station, ISSUE, raw)


@pytest.fixture
def faa(monkeypatch):
    monkeypatch.setattr(ifr, "uses_faa_style", lambda ident: True)


def test_the_approach_is_cleared_down_the_arrivals_own_altitudes(tmp_path, faa):
    engine, _, reply = arrive(tmp_path)
    assert "descend via the Down one Alfa arrival" in reply.text and "descend and maintain" not in reply.text
    assert reply.text.endswith("cleared I L S approach runway two seven via Echox, report established")
    assert reply.expect == {"via": "DOWN1A", "runway": "27"}  # no level is said under the FAA
    flight = engine.flight
    # Down to Echox's own altitude, not the 9,000 ft of the terrain's grid, which is what was given.
    assert (flight.cleared_ft, flight.via_arrival, flight.arrival.via, flight.direct_to) == (4000, True, "ECHOX", None)


def test_elsewhere_the_level_is_said_too(tmp_path):
    _, _, reply = arrive(tmp_path)
    assert "descend via the Down one Alfa arrival, altitude four thousand feet, Q N H" in reply.text
    assert reply.expect == {"altitude": 4000, "runway": "27"}


def test_with_an_altitude_missing_on_the_way_the_terrains_floor_holds(tmp_path, faa):
    engine, _, reply = arrive(tmp_path, "HOLE1A")
    assert "descend via" not in reply.text and engine.flight.cleared_ft >= 9000


def test_an_aircraft_already_below_a_waypoints_altitude_is_not_cleared_via_it(tmp_path, faa):
    _, _, reply = arrive(tmp_path, raw=at(51.0, 4.25, feet=5500, heading=90))
    assert "descend via" not in reply.text


def test_not_where_the_way_down_is_steeper_than_a_jet_descends(tmp_path, faa):
    # Grenoble: cleared down the arrival to 7,000 ft by Riptu, from 15,000 ft and less than a mile before it.
    engine, _, _ = arrive(tmp_path)
    airport, arrival = engine.db.airport("LFXX"), engine.flight.arrival
    published = lambda raw: ifr._published_to(engine, airport, arrival, raw, FIXES["ECHOX"][0])  # noqa: E731
    assert published(at(51.0, 4.25, feet=12000, heading=90)) == 4000  # 8,000 ft in 25 miles
    assert published(at(51.0, 4.25, feet=12600, heading=90)) is None
    assert published(at(51.0, 4.8, feet=6000, heading=90)) is None  # 2,000 ft in four


def test_not_the_long_way_round(tmp_path, faa):
    # Guadalajara's arrival goes round the arc of a point merge: 155 miles to the fix, where it is 64 straight there.
    _, _, reply = arrive(tmp_path, "LOOP1A")
    assert "descend via" not in reply.text


def test_off_the_arrival_the_level_it_was_cleared_to_no_longer_stands(tmp_path, faa):
    # 4,000 ft is good on the arrival's track. Taken off it under a 9,000 ft floor, the aircraft is told a level again.
    engine, station, _ = arrive(tmp_path)
    vectors = engine.handle(Intent("request_vectors"), station, ISSUE, at(51.0, 4.3, feet=9450, heading=90))
    assert "maintain niner thousand five hundred" in vectors.text and vectors.expect["altitude"] == 9500
    assert (engine.flight.cleared_ft, engine.flight.via_arrival) == (9500, False)

    engine, station, _ = arrive(tmp_path / "low")
    low = engine.handle(Intent("request_vectors"), station, ISSUE, at(51.0, 4.4, feet=7000, heading=90))
    assert "climb and maintain niner thousand" in low.text and engine.flight.cleared_ft == 9000


def test_an_r_nav_reached_down_the_arrival_is_not_cleared_direct(tmp_path, faa):
    # Palm Springs: "proceed direct Fernn, descend and maintain one two thousand eight hundred", from 44 miles out over
    # mountains, on an arrival that goes to Fernn and publishes every altitude to it.
    engine, station, _ = arrive(tmp_path)
    arrival, raw = engine.flight.arrival, at(51.0, 4.25, feet=9800, heading=90)
    begins = lambda: [("ECHOX", 4000)]  # noqa: E731
    arrival.procedure = SimpleNamespace(kind="R", initial_fixes=begins, ways_in=begins, transitions={}, final=[])
    arrival.stage, arrival.via = "descend", None
    position = ifr.locate(raw["lat"], raw["lon"], arrival.threshold, arrival.course_true)
    reply = ifr._via_initial_fix(engine, station, ISSUE, raw, CALLSIGN, "", position, 9000, True)
    assert reply.text.startswith(f"{CALLSIGN}, descend via the Down one Alfa arrival") and "direct" not in reply.text


def test_the_altitudes_are_those_of_the_runway_approach_gives(tmp_path, faa):
    # Denver's LONGZ4 has a part for each runway. With no runway in the flight plan, its altitudes were looked up on the
    # first part in the data, whose waypoints are elsewhere, and the arrival seemed to publish none.
    def part(number: int, runway: str, fix: str, altitude: str) -> str:
        return row(number, "PART1A", fix, " ", altitude).replace(",5,PART1A, ,", f",6,PART1A,{runway},")

    parts = [row(0, "PART1A", "STRTT"), part(0, "RW09", "OTHER", "07000"), part(0, "RW27", "MIDDL", "06000"),
             part(1, "RW27", "ECHOX", "04000")]  # fmt: skip
    engine, _, reply = arrive(tmp_path, "PART1A", runway=None, extra=parts)
    assert engine.flight.star_runway == "27"
    assert "descend via the Part one Alfa arrival" in reply.text and engine.flight.cleared_ft == 4000


def test_on_the_curved_legs_of_an_approach_the_miles_are_those_along_them(tmp_path, faa):
    # Palm Springs's R NAV Y: published 5,000 ft at a waypoint eight miles from the runway and twelve along the legs.
    engine, _, _ = arrive(tmp_path)
    arrival, airport = engine.flight.arrival, engine.db.airport("LFXX")
    legs = [(51.0, 4.9), (51.2, 5.4), (51.2, 5.7), (51.0, 5.7)]  # round to the north, and back in from the east
    raw = at(51.2, 5.55, feet=5000, heading=90)
    real, ifr.procedure_points = ifr.procedure_points, lambda *_: legs
    try:
        assert 24 < ifr._published_to_run_nm(engine, arrival, airport, raw) < 33
        arrival.stage = "intercept"  # vectored to final: the distance to the runway is what counts
        assert ifr._published_to_run_nm(engine, arrival, airport, raw) == 0
    finally:
        ifr.procedure_points = real


def test_the_level_not_said_in_a_descend_via_is_not_held_against_the_controller(tmp_path, faa):
    engine, station, _ = arrive(tmp_path)
    engine.flight.arrival, engine.flight.cleared_ft, engine.flight.contacted = None, 10000, set()
    engine.flight.via_arrival, engine.flight.via_to_ft, engine.flight.pending = False, None, None
    found = []
    watch = ReplyWatch(engine, lambda kind, detail: found.append(kind), lambda: engine.db.airport("LFXX"))
    assert "descend via" in watch.handle(Intent("check_in"), station, ISSUE, HERE).text
    assert "the cleared level changed without being said" not in found


def test_the_model_pilot_comes_down_the_published_altitudes():
    def feet(lon: float, now: float, upper: int | None = 4000) -> float:
        fix = (51.0, 4.9)
        return flights.GateToGate._published_feet(
            SimpleNamespace(
                windows=[((51.0, 4.6), 6000, None), (fix, 4000, upper)], jet=False, destination=SimpleNamespace(elev_ft=100),
                lateral=("procedure", [(51.0, 4.6), fix]), _final=lambda: ((51.0, 5.37), 90.0),
                plane=SimpleNamespace(lat=51.0, lon=lon, feet=now, knots=250.0),
            )
        )  # fmt: skip

    assert feet(4.25, 9800) == 9800  # 25 miles before Echox: the path down to it has not begun
    assert 6300 < feet(4.55, 9000) == feet(4.55, 8000) < 8000  # on a path of 300 ft a mile to 4,000 ft at Echox
    assert feet(4.59, 6100) == 6100 and feet(4.59, 5800) == 5800  # and not below what the waypoint before asks for
    # A window is crossed where the path back from the runway meets it, not at its top: San Jose's arrivals allow
    # 7,000 ft 17 miles from the runway, two thousand feet above the glide path there. Here the top alone would allow
    # 11,700 ft 29 miles out.
    assert 7900 < feet(4.6, 12000, upper=9000) < 9000


def test_the_level_of_a_descend_via_is_checked_at_the_fix_it_is_for():
    # "Descend via the arrival, altitude four thousand feet" ten miles before a waypoint at 10,000 ft or above: the
    # 4,000 ft is for the fix at the end, and was reported as below the minimum where the aircraft is.
    def check(feet: float) -> tuple[list, list]:
        found = []
        pilot = SimpleNamespace(windows=[((51.0, 4.6), 10000, None), ((51.0, 4.9), 4000, None)],
                                problem=lambda kind, detail: found.append(kind))  # fmt: skip
        flights.GateToGate._check_level_at_fix(pilot, feet, "")
        return found, pilot.windows

    assert check(4000)[0] == []
    assert check(3000)[0] == ["cleared below the minimum safe altitude"]
    # A level above the chart's (the approach's own altitude at the fix) is the one flown to.
    assert check(5000) == ([], [((51.0, 4.6), 10000, None), ((51.0, 4.9), 5000, None)])


def test_an_aircraft_on_a_curved_approach_is_not_told_that_it_is_high(tmp_path, faa, monkeypatch):
    """Before: nine miles from the runway and fourteen along the published legs, on the path those legs make, the pilot
    was told "you appear well above the glide path"."""
    engine, approach, _ = arrive(tmp_path)
    legs = [(51.0, 5.62), (51.08, 5.55), (51.0, 5.46)]  # out to the north of final, and back to it
    monkeypatch.setattr(ifr, "procedure_points", lambda *_: legs)
    engine.flight.pending, engine.flight.arrival.via_reached = None, True
    said = engine.tick(approach, ISSUE, at(51.005, 5.615, feet=4800, heading=330)).text
    assert "glide path" not in said and "contact Eastfield Tower" in said


@pytest.mark.parametrize("fix_passed", [True, False])
def test_a_visual_approach_the_pilot_cannot_leave_approach_for_goes_on_with_approach(tmp_path, faa, fix_passed):
    """Before: cleared via an initial fix, then for the visual, then "unable" to the tower's frequency: the engine
    failed at every look from then on, and the pilot heard nothing more. With the fix not reached yet, approach
    waited for the aircraft to fly to it, and never sent it to the tower."""
    engine, approach, _ = arrive(tmp_path)
    engine.flight.arrival.via_reached = fix_passed
    near = at(51.0, 5.62, feet=3000, heading=270)
    assert "cleared visual approach" in engine.handle(Intent("request_visual"), approach, ISSUE, near).text
    stay = engine.handle(Intent("unable"), approach, ISSUE, near)
    assert "remain this frequency" in stay.text
    engine.flight.pending, engine.flight.handoffs_held_until = None, 0.0  # a minute later
    said = engine.tick(approach, ISSUE, at(51.0, 5.6, feet=2700, heading=270))
    assert said is not None and "contact Eastfield Tower" in said.text
