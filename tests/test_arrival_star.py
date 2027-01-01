"""An aircraft on its arrival (STAR) is left on it, and a descent given early is the pilot's to start.

From a real flight into Tampa on the Blfrg three arrival, landing south: the arrival runs past the airport on its
east side as a downwind leg (Jstrm, Guzda, Lisaf). Twenty-nine miles out and eleven miles before the arrival turns
onto that leg, approach said "turn right heading zero one zero": a downwind leg of its own, fourteen miles from the
runway where the arrival's is six. And the centre's descent came 115 miles out, sixty track miles before the
aircraft's own top of descent, as an instruction to start down.
"""

from types import SimpleNamespace

import pytest

from proatc import atis, ifr
from proatc.atis import Issue
from proatc.centers import CenterIndex, parse_atc
from proatc.datis import RealRunways
from proatc.engine import Engine
from proatc.flightplan import FlightPlan
from proatc.flights import GateToGate
from proatc.intents import Intent
from proatc.navdata import AirportDB, build_index
from proatc.navfix import NavFix
from proatc.procedures import given_approach, parse_cifp
from proatc.weather import Weather
from tests.test_ifr import APT, ATC, CALLSIGN, CIFP_EAST, CIFP_WEST, ISSUE, at

THRESHOLD, NM_LON = (51.0, 5.37), 1 / 37.76  # runway 27 at Eastfield: final lies east of it, a downwind leg is flown east


def star(name: str, fixes: list[str], runways: dict[str, list[str]] | None = None) -> list[str]:
    """An arrival's rows: a part common to every runway, and a part for each runway given."""
    blank = " , ,   ,{leg}, , , , , ,      ,    ,    ,    ,    , ,     ,     ,     , ,   ,    ,   , , , , , , , , ;"
    rows = []
    for number, fix in enumerate(fixes):
        rows.append(f"STAR:{(number + 1) * 10:03d},5,{name}, ,{fix},LF,E,A,E   ," + blank.format(leg="TF" if number else "IF"))
    for runway, part in (runways or {}).items():
        for number, fix in enumerate(part):
            rows.append(
                f"STAR:{(number + 1) * 10:03d},6,{name},RW{runway},{fix},LF,E,A,E   ,"
                + blank.format(leg="TF" if number else "IF")
            )
    return rows


# Bend one Alfa comes in from the south-west behind the airport, heading north, and turns east six miles north of the
# runway: a downwind leg that ends twelve miles out. Over one Alfa comes from the north and ends over the airport.
# Join one Alfa comes up from the south-east and ends beside final, fourteen miles out.
FIXES = {
    "INBND": [(50.55, 4.80)], "INBNW": [(50.55, 4.80)], "TURNP": [(51.10, 4.85)], "DWEND": [(51.10, 5.70)],
    "NORTH": [(51.60, 5.34)], "FIELD": [(51.00, 5.34)],
    "SPLIT": [(51.10, 4.20)], "LEFTY": [(51.10, 5.70)], "RIGHT": [(51.00, 4.60)],
    "DELTA": [(51.0, 3.5)], "ECHOX": [(51.0, 4.9)],
    "SOUTH": [(50.60, 5.85)], "ONFIN": [(50.97, 5.75)],
}  # fmt: skip
ARRIVALS = [
    *CIFP_EAST,
    *star("BEND1A", ["INBND", "TURNP", "DWEND"]),
    *star("BEND1W", [], {"09": ["INBNW", "TURNP", "DWEND"]}),
    *star("OVER1A", ["NORTH", "FIELD"]),
    *star("JOIN1A", ["SOUTH", "ONFIN"]),
    *star("FORK1A", ["INBND", "SPLIT"], {"27": ["SPLIT", "TURNP", "LEFTY"], "09": ["SPLIT", "RIGHT"]}),
]


@pytest.fixture
def arrivals(tmp_path):
    apt = tmp_path / "apt.dat"
    apt.write_text("\n".join(APT), encoding="utf-8")
    build_index(apt, tmp_path / "a.sqlite")
    db = AirportDB(tmp_path / "a.sqlite")
    procedures = {"EGXX": parse_cifp(CIFP_WEST), "LFXX": parse_cifp(ARRIVALS)}
    engine = Engine(db, seed=1, procedures=lambda ident: procedures.get(ident, parse_cifp([])),
                    centers=CenterIndex(parse_atc(ATC)), navfix=NavFix(fixes=FIXES))  # fmt: skip
    return db, engine


def file(engine, name: str, first: str, runway: str | None = None, cleared: int = 13000):
    engine.set_plan(FlightPlan("EGXX", "LFXX", [first, name], 24000, star=name, arrival_runway=runway))
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", cleared


def check_in(db, engine, raw):
    approach = db.station(124300, 51.0, 5.0)
    first = engine.handle(Intent("check_in"), approach, ISSUE, raw)
    engine.flight.pending = None  # read back
    return approach, first


def said(engine, approach, raw):
    reply = engine.tick(approach, ISSUE, raw)
    engine.flight.pending = None
    return reply.text if reply else ""


# ---- where an aircraft is on a track ---------------------------------------------------------------------------


def test_the_points_of_a_track_still_ahead_of_an_aircraft():
    track = [(50.55, 4.80), (51.10, 4.85), (51.10, 5.70)]
    assert ifr.points_ahead(track, 50.80, 4.82) == (0, track[1:])  # on the first leg
    assert ifr.points_ahead(track, 51.10, 5.20) == (1, track[2:])  # on the second
    assert ifr.points_ahead(track, 50.50, 4.80) == (0, track)  # short of the first waypoint
    # Round the outside of the corner an aircraft is abeam neither leg: it is on the leg ahead, not off the track.
    assert ifr.points_ahead(track, 51.12, 4.84) == (1, track[2:])
    assert ifr.points_ahead(track, 50.80, 5.00) is None  # seven miles to the side
    assert ifr.points_ahead(track, 51.10, 5.75) is None  # past its end


# ---- left on the arrival ---------------------------------------------------------------------------------------


def test_an_aircraft_is_not_turned_off_its_arrival_before_the_arrivals_own_downwind_leg(arrivals):
    db, engine = arrivals
    file(engine, "BEND1A", "INBND")
    # Twenty-five miles from the runway, behind it, flying north along the arrival towards its turn onto the downwind leg.
    approach, first = check_in(db, engine, at(50.75, 4.82, feet=13000, heading=3))
    assert "heading" not in first.text and "expect I L S approach runway two seven" in first.text
    arrival = engine.flight.arrival
    assert arrival.stage == "descend" and arrival.heading is None
    # Round the corner and along the downwind leg, abeam the airport: still no heading.
    for lat, lon, heading in ((51.0, 4.84, 3), (51.11, 4.87, 45), (51.1, 5.0, 90), (51.1, 5.37, 90)):
        assert "heading" not in said(engine, approach, at(lat, lon, feet=arrival.platform_ft + 2000, heading=heading))
    assert arrival.heading is None
    # Where the base turn is due, on the arrival's downwind leg, it is turned onto base as any aircraft is.
    turn_at = arrival.final_nm + ifr.BASE_BEYOND_NM
    assert turn_at < 12.5  # before the arrival's last waypoint, with this flight's length of final
    base = said(engine, approach, at(51.1, THRESHOLD[1] + (turn_at + 0.3) * NM_LON, feet=arrival.platform_ft + 1000, heading=90))
    assert "turn right heading one eight zero" in base and arrival.stage == "base"


def test_the_same_aircraft_with_no_arrival_filed_is_vectored_from_where_it_is(arrivals):
    db, engine = arrivals
    engine.set_plan(FlightPlan("EGXX", "LFXX", [], 24000))
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 13000
    _, first = check_in(db, engine, at(50.75, 4.82, feet=13000, heading=3))
    assert "heading zero niner zero" in first.text  # a downwind leg of the controller's own


def test_off_its_arrival_or_asking_for_vectors_an_aircraft_is_given_a_heading(arrivals):
    db, engine = arrivals
    file(engine, "BEND1A", "INBND")
    _, first = check_in(db, engine, at(50.75, 5.00, feet=13000, heading=3))  # seven miles east of the arrival
    assert "heading zero niner zero" in first.text

    engine.reset()
    file(engine, "BEND1A", "INBND")
    approach, first = check_in(db, engine, at(50.75, 4.82, feet=13000, heading=3))
    assert "heading" not in first.text
    asked = engine.handle(Intent("request_vectors"), approach, ISSUE, at(50.8, 4.82, feet=13000, heading=3))
    assert "heading zero niner zero" in asked.text and engine.flight.arrival.vectored

    engine.reset()
    file(engine, "BEND1A", "INBND")
    _, first = check_in(db, engine, at(51.10, 5.45, feet=13000, heading=270))  # on the arrival's line, the other way
    assert "heading" in first.text


def test_an_arrival_that_ends_over_the_airport_is_flown_there_and_the_vectors_begin_from_it(arrivals):
    # It used to be left at once, twenty miles out, as one that leads nowhere: the pilot had been cleared for it.
    db, engine = arrivals
    file(engine, "OVER1A", "NORTH")
    approach, first = check_in(db, engine, at(51.33, 5.34, feet=9000, heading=180))
    assert "heading" not in first.text
    for lat in (51.25, 51.17, 51.09, 51.055):
        assert "heading" not in said(engine, approach, at(lat, 5.34, feet=5000, heading=180))
    assert "heading" in said(engine, approach, at(51.03, 5.34, feet=5000, heading=180))  # flown: less than three miles left


def test_a_turn_flown_wide_does_not_take_an_aircraft_off_its_arrival(arrivals):
    db, engine = arrivals
    clock = [1000.0]
    engine.now = lambda: clock[0]
    file(engine, "BEND1A", "INBND")
    approach, first = check_in(db, engine, at(50.95, 4.84, feet=9000, heading=3))
    assert "heading" not in first.text
    clock[0] += 40
    assert "heading" not in said(engine, approach, at(51.19, 4.88, feet=9000, heading=30))  # five miles past the corner
    clock[0] += 40
    assert "heading" not in said(engine, approach, at(51.12, 5.00, feet=9000, heading=100))  # and back on it
    # Off it for good, it is not flying it.
    clock[0] += ifr.STRAYED_S + 30
    assert "heading" in said(engine, approach, at(51.25, 5.00, feet=9000, heading=0))


def test_on_its_arrival_an_aircraft_comes_down_by_the_miles_it_has_to_fly_not_the_distance_to_the_airport(arrivals):
    db, engine = arrivals
    file(engine, "BEND1A", "INBND", cleared=24000)
    here = at(50.75, 4.82, feet=24000, heading=3)
    approach, first = check_in(db, engine, here)
    arrival = engine.flight.arrival
    ahead = ifr._arrival_ahead(engine, arrival, db.airport("LFXX"), here)
    # North to the corner, east along the downwind leg to the base turn, across and in: far more than the 25 miles
    # the runway is away in a straight line.
    turn_at = arrival.final_nm + ifr.BASE_BEYOND_NM
    assert ahead.to_run_nm == pytest.approx(21 + 19.6 + turn_at + 6 + turn_at, abs=1.5)
    by_track = first.expect["altitude"]
    by_miles = ifr.APPROACH_FT_PER_NM * (ahead.to_run_nm - arrival.final_nm - ifr.STEP_LEAD_NM - ifr.BLOCK_NM)
    assert by_track == pytest.approx(arrival.platform_ft + by_miles, abs=1000)

    engine.reset()
    engine.set_plan(FlightPlan("EGXX", "LFXX", [], 24000))
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 24000
    _, vectored = check_in(db, engine, here)
    # With no arrival it is vectored round a pattern, which is shorter than the arrival's track: lower, by those
    # miles, and not down to the downwind leg's altitude with fifty miles still to fly, as it was.
    assert arrival.platform_ft + 5000 < vectored.expect["altitude"] < by_track


def test_the_arrival_is_flown_to_the_runway_approach_gives_not_the_one_in_the_flight_plan(arrivals):
    db, engine = arrivals
    file(engine, "FORK1A", "INBND", runway="09")  # filed to runway 09: the arrival's part for it goes to RIGHT
    airport = db.airport("LFXX")
    ifr._star(engine, airport)
    assert engine.flight.star_fixes[-1][0] == "RIGHT"
    check_in(db, engine, at(50.75, 4.50, feet=13000, heading=320))  # the wind is from the west: runway 27 is given
    assert engine.flight.arrival.runway == "27"
    assert [name for name, _, _ in engine.flight.star_fixes] == ["INBND", "SPLIT", "TURNP", "LEFTY"]


def test_an_arrival_laid_again_as_it_was_is_the_same_track_and_the_model_pilot_does_not_turn_back(arrivals):
    # Found by the flights that file an arrival (into Chicago Executive): told the runway it had filed, the same
    # arrival was laid again as a new track, and the model pilot began it again at a waypoint behind the aircraft.
    db, engine = arrivals
    file(engine, "FORK1A", "INBND", runway="27")
    ifr._star(engine, db.airport("LFXX"))
    track = engine.flight.star_path
    check_in(db, engine, at(50.75, 4.50, feet=13000, heading=320))  # runway 27, as filed: the same legs
    assert engine.flight.arrival.runway == "27" and engine.flight.star_path is track
    pilot = SimpleNamespace(
        stars=True, star_seen=list(track), lateral=("route", [track[-1]]), plane=SimpleNamespace(lat=51.1, lon=5.0),
        destination=SimpleNamespace(lat=51.0, lon=5.35), engine=SimpleNamespace(flight=SimpleNamespace(star_path=list(track))),
    )  # fmt: skip
    GateToGate._arrival_to_the_runway(pilot)  # equal, though not the same list: nothing to fly differently
    assert pilot.lateral == ("route", [track[-1]])
    other = [(50.55, 4.80), (51.10, 4.20), (51.00, 4.60)]  # the part for the other runway: flown from where it is
    pilot.engine.flight.star_path, pilot.plane = other, SimpleNamespace(lat=50.83, lon=4.49)
    GateToGate._arrival_to_the_runway(pilot)
    assert pilot.lateral == ("route", [(51.10, 4.20), (51.00, 4.60), (51.0, 5.35)])


def test_an_arrival_that_ends_beside_final_is_flown_to_its_end_and_counted_straight_in_from_there(arrivals):
    # Found by the flights that file an arrival: from the end of an arrival beside final the miles were counted round a
    # whole pattern, nine too many, and the aircraft was still thousands of feet up where it was turned onto final.
    db, engine = arrivals
    file(engine, "JOIN1A", "SOUTH")
    here = at(50.75, 5.81, feet=13000, heading=350)  # thirteen miles short of the arrival's end, flying up to final
    _, first = check_in(db, engine, here)
    assert "heading" not in first.text
    ahead = ifr._arrival_ahead(engine, engine.flight.arrival, db.airport("LFXX"), here)
    assert ahead.to_run_nm == pytest.approx(13.3 + 14.5, abs=1.5)  # to its end, and in along final from there


class HighGround:
    """The same waypoints, under a minimum sector altitude far above the altitude final is joined at."""

    def __init__(self, navfix):
        self.navfix = navfix

    def airport_safe_ft(self, ident):
        return 9000

    def __getattr__(self, name):
        return getattr(self.navfix, name)


def test_over_high_ground_an_arrival_to_another_runway_is_left_for_vectors(arrivals):
    # Found by the flights that file an arrival, at airports in the mountains: the downwind leg is flown at the sector
    # altitude, and the long way round the controller's own pattern is what gets the aircraft down. Left on an arrival
    # that ends beside final, it came to final at the sector altitude (over the threshold 1,300 ft up). That is for an
    # arrival not published for the runway: one that is leads there over the same ground, and is flown.
    db, engine = arrivals
    engine.navfix = HighGround(engine.navfix)
    here = at(50.75, 4.82, feet=13000, heading=3)
    file(engine, "BEND1A", "INBND")
    _, first = check_in(db, engine, here)
    assert "heading" not in first.text
    engine.reset()
    file(engine, "BEND1W", "INBNW")  # the same track, published for runway 09 only
    _, first = check_in(db, engine, here)
    assert "heading" in first.text
    assert ifr._arrival_ahead(engine, engine.flight.arrival, db.airport("LFXX"), here) is None
    # And its final is as long as it was before finals followed the traffic.
    arrival = engine.flight.arrival
    assert arrival.final_nm >= ifr.HIGH_GROUND_JOIN_NM[arrival.join_rank]


def test_with_a_short_final_an_aircraft_coming_in_beside_it_is_with_the_tower_by_five_miles(arrivals):
    # Found by the flights that file an arrival: the tower was given an aircraft flying in beside the centreline only
    # four miles inside where final is joined. With a final of six or eight miles that was two or four miles out, and
    # an aircraft converging on a published approach was still with approach at four.
    db, engine = arrivals
    engine.set_plan(FlightPlan("EGXX", "LFXX", [], 24000))
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 4000
    approach, _ = check_in(db, engine, at(51.1, 5.4, feet=4000, heading=90))
    arrival = engine.flight.arrival
    arrival.final_nm, arrival.stage = 6, "intercept"  # cleared for the approach, on a short final
    beside = 51.0 + 1.5 / 60  # a mile and a half north of the centreline, flying in along it
    assert "Tower" not in said(engine, approach, at(beside, THRESHOLD[1] + 5.6 * NM_LON, feet=2200, heading=270))
    assert "contact Eastfield Tower" in said(engine, approach, at(beside, THRESHOLD[1] + 4.6 * NM_LON, feet=1900, heading=270))


# ---- the descent from the cruise --------------------------------------------------------------------------------


def test_descents_into_the_contiguous_united_states_begin_earlier_the_higher_the_cruise():
    lead = ifr._descent_lead_nm
    assert 0 < lead("KTPA", 24000) < lead("KTPA", 28000) < lead("KTPA", 32000) < lead("KTPA", 36000)
    assert lead("KTPA", 36000) == lead("KTPA", 41000) == lead("KTPA")  # no earlier than before, from any level
    assert lead("EGLL", 36000) == lead("CYYZ", 24000) == lead("K34", 36000) == 0


def test_a_descent_given_before_it_is_needed_is_the_pilots_to_start(arrivals, monkeypatch):
    db, engine = arrivals
    file(engine, "BEND1A", "INBND", cleared=24000)
    centre = engine.centers.on_frequency(127500, 51.0, 0.0)
    destination = db.airport("LFXX")
    raw = at(51.0, 2.0, feet=24000, heading=90)
    engine.last_raw = raw
    needed = (24000 - ifr._descent_target(engine, destination, raw)) / 300 + ifr.APPROACH_HANDOFF_NM + 10

    def due(remaining: float, faa: bool):
        engine.flight.descent_given, engine.flight.cleared_ft = False, 24000
        return ifr._descent_due(engine, centre, raw, CALLSIGN, destination, remaining, ifr.APPROACH_HANDOFF_NM, faa)

    # Elsewhere than in the contiguous United States it is given three miles before a three degree path begins, with no
    # ten miles in hand.
    assert due(needed - 6, False) is None
    assert "when ready, descend" in due(needed - 8, False).text
    assert "discretion" not in due(needed - 11, True).text and "when ready" not in due(needed - 11, False).text
    # There it comes earlier, and is then the pilot's to start: "at pilot's discretion".
    monkeypatch.setattr(ifr, "_contiguous_us", lambda ident: True)
    monkeypatch.setattr(ifr, "_descent_lead_nm", lambda ident, feet=45000: 7)
    assert due(needed + 8, True) is None
    early = due(needed + 5, True)
    assert "descend at pilot's discretion, maintain" in early.text and early.expect["altitude"] < 24000
    assert "when ready, descend" in due(needed + 5, False).text
    assert "discretion" not in due(needed - 1, True).text  # no longer early: an instruction


def test_when_the_airport_turns_round_the_arrival_is_flown_to_the_new_runway_and_not_vectored_off(arrivals):
    # Found flying into Tampa on the Blfrg three arrival, filed to runway 1L: the real airport turned round to 19L
    # while approach was working the flight. The arrival's part for 19L is a downwind leg east of the airport, but the
    # track kept was the part for 1L, which leads nowhere near 19L's pattern: approach took the aircraft off its
    # arrival with "turn right heading zero one zero" six miles before the arrival's own turn.
    db, engine = arrivals
    easterly = Issue("D", Weather(wind_dir_true=90, wind_kt=10, qnh_hpa=1013.2), 12 * 3600)
    file(engine, "FORK1A", "INBND", runway="09")
    approach = db.station(124300, 51.0, 5.0)
    on_arrival = at(50.80, 4.53, feet=13000, heading=320)  # between Inbnd and Split, flying along the arrival
    first = engine.handle(Intent("check_in"), approach, easterly, on_arrival)
    engine.flight.pending = None
    assert engine.flight.arrival.runway == "09" and engine.flight.star_fixes[-1][0] == "RIGHT"
    changed = engine.tick(approach, ISSUE, on_arrival)  # the wind, and the runway in use, have turned to 27
    engine.flight.pending = None
    assert "runway change" in first.text or changed is not None
    assert engine.flight.arrival.runway == "27"
    assert [name for name, _, _ in engine.flight.star_fixes] == ["INBND", "SPLIT", "TURNP", "LEFTY"]
    # On the way to Split and round the arrival's turn onto its downwind leg: left on it, no heading.
    for lat, lon, heading in ((50.95, 4.36, 320), (51.08, 4.23, 330), (51.10, 4.50, 90), (51.10, 4.85, 90)):
        assert "heading" not in said(engine, approach, at(lat, lon, feet=9000, heading=heading))
    assert engine.flight.arrival.heading is None


def test_a_runway_the_pilot_asks_for_on_the_way_in_is_flown_to_along_its_own_part_of_the_arrival(arrivals):
    # The same with the runway changed at the pilot's request (`ifr.replan`): the arrival is flown to the new runway.
    db, engine = arrivals
    file(engine, "FORK1A", "INBND", runway="27")
    approach = db.station(124300, 51.0, 5.0)
    on_arrival = at(50.80, 4.53, feet=13000, heading=320)
    engine.handle(Intent("check_in"), approach, ISSUE, on_arrival)
    engine.flight.pending = None
    assert engine.flight.arrival.runway == "27" and engine.flight.star_fixes[-1][0] == "LEFTY"
    light = Issue("E", Weather(wind_dir_true=270, wind_kt=3, qnh_hpa=1013.2), 12 * 3600)
    reply = engine.handle(Intent("request_runway", runway="09"), approach, light, on_arrival)
    engine.flight.pending = None
    assert "expect" in reply.text and engine.flight.arrival.runway == "09"
    assert [name for name, _, _ in engine.flight.star_fixes] == ["INBND", "SPLIT", "RIGHT"]


def _first_descent(db, engine, cleared: int) -> tuple[float, float, int]:
    """Flies BEND1A from its first fix, level at `cleared`, until approach gives a descent: (miles of track still to
    fly then, the line's level there, the level given)."""
    file(engine, "BEND1A", "INBND", cleared=cleared)
    approach, _ = check_in(db, engine, at(50.56, 4.80, feet=cleared, heading=3))
    arrival, airport = engine.flight.arrival, db.airport("LFXX")
    north = [(50.56 + n / 60, 4.80 + n / 60 * 0.09, 3) for n in range(1, 32)]  # a mile each look, to the corner
    east = [(51.10, 4.85 + n * NM_LON, 90) for n in range(1, 30)]  # and along the arrival's downwind leg
    for lat, lon, heading in north + east:
        here = at(lat, lon, feet=cleared, heading=heading)
        text = said(engine, approach, here)
        if "descend" in text:
            to_run = ifr._arrival_ahead(engine, arrival, airport, here).to_run_nm
            line = arrival.platform_ft + ifr.APPROACH_FT_PER_NM * (to_run - arrival.final_nm - ifr.STEP_LEAD_NM)
            return to_run, line, engine.flight.cleared_ft
    raise AssertionError("no descent was given on the arrival")


def test_an_arrival_handed_over_below_the_line_comes_down_as_the_line_reaches_it_not_2000_ft_later(arrivals):
    # Tampa, 0.47.1: handed over at 9,000 ft with 50 miles of its arrival to fly, it was held there until the line
    # was 2,000 ft below it (35 miles to fly), then brought down steeply. Real arrivals at that height and distance
    # are a median 7,300 ft with 40 miles to fly; one in six is still at its level.
    db, engine = arrivals
    to_run, line, given = _first_descent(db, engine, 9000)
    assert engine.flight.arrival.low
    assert line >= 9000 - ifr.STEP_DOWN_FT / 2  # given as the line comes down to 9,000 ft, not once it is at 7,000
    assert given <= 9000 - 3000  # few descents, and large ones, as real controllers give them


def test_an_arrival_handed_over_on_or_above_the_line_comes_down_as_it_did(arrivals):
    db, engine = arrivals
    file(engine, "BEND1A", "INBND", cleared=24000)
    check_in(db, engine, at(50.56, 4.80, feet=24000, heading=3))
    assert engine.flight.arrival.low is False  # real arrivals higher up stay above the line: nothing changes for them


def test_an_approach_asked_for_to_another_runway_is_a_request_for_that_runway(arrivals):
    # From a real flight into Tampa: approach changed the runway to 1R when the real ATIS turned the airport round,
    # with its localiser approach. "Request I L S runway one niner left" was answered "unable, no I L S approach
    # runway one right": about the runway the pilot had not asked for, and 19L, which has one, was never given.
    # Here 09 is expected, with no I L S, and the pilot asks for the I L S to 27, which has one.
    db, engine = arrivals
    file(engine, "FORK1A", "INBND", runway="09")
    approach = db.station(124300, 51.0, 5.0)
    on_arrival = at(50.80, 4.53, feet=13000, heading=320)
    easterly = Issue("E", Weather(wind_dir_true=90, wind_kt=3, qnh_hpa=1013.2), 12 * 3600)
    engine.handle(Intent("check_in"), approach, easterly, on_arrival)
    engine.flight.pending = None
    assert engine.flight.arrival.runway == "09"
    reply = engine.handle(Intent("request_approach", runway="27", approach="ILS"), approach, easterly, on_arrival)
    engine.flight.pending = None
    assert "runway zero niner" not in reply.text and "no I L S" not in reply.text
    assert reply.text.endswith("expect I L S approach runway two seven"), reply.text
    assert engine.flight.arrival.runway == "27" and engine.flight.arrival.procedure.ident == "I27"

    # Refused, it is refused about the runway asked for, with the reason, and the approach expected is unchanged.
    engine.reset()
    file(engine, "FORK1A", "INBND", runway="09")
    gusty = Issue("E", Weather(wind_dir_true=90, wind_kt=25, qnh_hpa=1013.2), 12 * 3600)
    engine.handle(Intent("check_in"), approach, gusty, on_arrival)
    engine.flight.pending = None
    refused = engine.handle(Intent("request_approach", runway="27", approach="ILS"), approach, gusty, on_arrival)
    assert "unable runway two seven, tailwind" in refused.text, refused.text
    assert engine.flight.arrival.runway == "09" and engine.flight.requested_approach is None


def test_the_approach_the_real_atis_gives_to_the_runway_is_the_one_given(arrivals):
    # Found at Tampa: its real ATIS gave "ILS APCH RY 1L, GPS APCH RY 1R" and a flight sent to 1R was given the
    # localiser approach, the most precise published for 1R. Here 27 has an I L S and an R NAV approach, and the
    # real ATIS gives the R NAV one as in use.
    db, engine = arrivals
    file(engine, "FORK1A", "INBND", runway="27")
    approach = db.station(124300, 51.0, 5.0)
    on_arrival = at(50.80, 4.53, feet=13000, heading=320)
    engine.real_atis = SimpleNamespace(runways=lambda airport: RealRunways(("27",), ("27",), approaches=(("27", "RNAV"),)))
    engine._real_weather = True
    try:
        first = engine.handle(Intent("check_in"), approach, ISSUE, on_arrival)
        assert "expect R NAV approach runway two seven" in first.text, first.text
        assert engine.flight.arrival.procedure.ident == "R27"
        # The pilot's own choice still comes first.
        engine.flight.pending = None
        asked = engine.handle(Intent("request_approach", approach="ILS"), approach, ISSUE, on_arrival)
        assert asked.text.endswith("expect I L S approach runway two seven"), asked.text
    finally:
        atis.forget_runways()
    # With no real ATIS, the most precise.
    assert given_approach(engine.procedures("LFXX"), "27", None, None, None).ident == "I27"
