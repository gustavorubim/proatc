"""Four rules set against how real jets arrived: 21,000 arrivals in the United States, ADS-B tracks of one day in 2026.

1. From a cruise below flight level 240 the first descent came ten miles later than the rule gave it.
2. Arrivals that fly further than the straight line reach approach higher: 81 ft for each mile more.
3. Inside 60 miles they come down along 225 ft a mile, not 300 ft a mile to a point five miles before final.
4. Six runway ends were joined at 4,000 to 9,000 ft above the airport on finals of 13 to 29 miles, where the real
   ones join at 1,700 to 3,350 ft on 5 to 10: the altitude of a waypoint far out, or of a fix behind the aircraft.
"""

import math
from types import SimpleNamespace

import pytest

from proatc import ifr
from proatc.flightplan import FlightPlan
from proatc.navfix import NavFix
from proatc.procedures import parse_cifp
from proatc.vectors import APPROACH_FT_PER_NM, BLOCK_NM, Position, next_vector
from tests.test_arrival_star import NM_LON, THRESHOLD, arrivals, file  # noqa: F401 (arrivals is a fixture)
from tests.test_ifr import CALLSIGN, at
from tests.test_procedures import leg

# ---- 1 and 2: the centre's descent ---------------------------------------------------------------------------------


def level(engine, db, name: str, first: str, runway: str | None):
    """The miles an arrival adds to the straight line, and the level the centre descends to with it."""
    engine.reset()
    file(engine, name, first, runway, cleared=24000)
    destination = db.airport("LFXX")
    return ifr._extra_track_nm(engine, destination), ifr._descent_target(engine, destination)


def test_the_level_handed_to_approach_goes_up_with_the_miles_the_arrival_adds(arrivals, monkeypatch):  # noqa: F811
    db, engine = arrivals
    # Straight to the airport from the north, no runway known: nothing added, and the level it always was.
    assert level(engine, db, "OVER1A", "NORTH", None) == (pytest.approx(0, abs=0.5), 13000)
    # Up from the south-east to a point beside final: seven miles more than the straight line, a thousand feet.
    extra, handed = level(engine, db, "JOIN1A", "SOUTH", "27")
    assert 5 < extra < 9 and handed == 14000
    # Round the airport on a downwind leg, then base and final: fifty miles more. Three thousand feet, and no more.
    extra, handed = level(engine, db, "BEND1A", "INBND", "27")
    assert extra > 40 and handed == 13000 + ifr.HIGHER_AT_MOST_FT
    assert ifr._descent_target(engine, db.airport("LFXX"), track=False) == 13000
    # The same arrival to the other runway is a shorter way round.
    assert level(engine, db, "FORK1A", "INBND", "09")[0] < level(engine, db, "FORK1A", "INBND", "27")[0] - 10

    # No arrival filed: where the flight will be turned is not known, and nothing is added.
    engine.reset()
    engine.set_plan(FlightPlan("EGXX", "LFXX", [], 24000, arrival_runway="27"))
    assert ifr._extra_track_nm(engine, db.airport("LFXX")) == 0
    # Handed to a tower 25 miles out, there is no long way round left to fly from there.
    level(engine, db, "BEND1A", "INBND", "27")
    hand_off = engine._handoff
    monkeypatch.setattr(
        engine, "_handoff", lambda airport, kind, *more: None if kind == "approach" else hand_off(airport, kind, *more)
    )
    assert ifr._descent_target(engine, db.airport("LFXX")) == 8000


def test_an_arrival_that_ends_sixty_miles_out_adds_nothing(arrivals):  # noqa: F811
    db, engine = arrivals
    engine.reset()
    engine.set_plan(FlightPlan("EGXX", "LFXX", ["DELTA", "DELT1E"], 24000, star="DELT1E", arrival_runway="27"))
    destination = db.airport("LFXX")
    ifr._star(engine, destination)
    assert engine.flight.star_path  # Delta, 70 miles west, and Echox, 17 miles west: it comes inside
    assert ifr._extra_track_nm(engine, destination) > 20  # and the runway is landed westward, from the far side
    engine.flight.star_path = engine.flight.star_path[:1]  # the same arrival ending at Delta
    assert ifr._extra_track_nm(engine, destination) == 0


def descents(arrivals, monkeypatch, name: str, first: str, runway: str | None, feet: int):  # noqa: F811
    """What a centre in the United States says to this flight, in the cruise at `feet`, so many miles from the airport."""
    db, engine = arrivals
    engine.reset()
    file(engine, name, first, runway, cleared=feet)
    centre, destination = engine.centers.on_frequency(127500, 51.0, 0.0), db.airport("LFXX")
    raw = at(51.0, 2.0, feet=feet, heading=90)
    engine.last_raw = raw
    lead = ifr._descent_lead_nm
    monkeypatch.setattr(ifr, "_descent_lead_nm", lambda ident, feet=45000: lead("KTPA", feet))  # as if it were there
    monkeypatch.setattr(ifr, "_contiguous_us", lambda ident: True)

    def due(remaining: float, given: bool = False, cleared: int = feet):
        engine.flight.descent_given, engine.flight.cleared_ft, engine.flight.pending = given, cleared, None
        return ifr._descent_due(engine, centre, raw, CALLSIGN, destination, remaining, ifr.APPROACH_HANDOFF_NM, True)

    return due


def test_from_a_cruise_below_flight_level_240_the_descent_is_not_given_early(arrivals, monkeypatch):  # noqa: F811
    assert ifr._descent_lead_nm("KTPA", 22000) == ifr._descent_lead_nm("KTPA", 23900) == -3
    assert ifr._descent_lead_nm("KTPA", 24000) == 7 and ifr._descent_lead_nm("EGLL", 22000) == 0
    due = descents(arrivals, monkeypatch, "OVER1A", "NORTH", None, 22000)
    needed = (22000 - 13000) / 300 + ifr.APPROACH_HANDOFF_NM + 10  # 85 miles: where a three degree path needs it
    assert due(needed + 6) is None  # it was given here, seven miles early, as the pilot's to start
    assert due(needed - 2) is None
    late = due(needed - 4)  # real crews left such a cruise a median of 79 miles out
    assert "descend and maintain" in late.text and "discretion" not in late.text


def test_from_a_low_cruise_a_long_arrival_is_started_down_later_still(arrivals, monkeypatch):  # noqa: F811
    due = descents(arrivals, monkeypatch, "BEND1A", "INBND", "27", 22000)
    needed = (22000 - 16000) / 300 + ifr.APPROACH_HANDOFF_NM + 10  # 75 miles: it goes down to 16,000 ft, not 13,000
    assert due(needed - 2) is None
    late = due(needed - 4)  # 71 miles out: real ones with 20 to 30 miles added, a median of 68 to 73
    assert late.expect["altitude"] >= 16000 and "discretion" not in late.text


def test_from_a_high_cruise_a_long_arrival_is_started_down_where_it_was(arrivals, monkeypatch):  # noqa: F811
    due = descents(arrivals, monkeypatch, "BEND1A", "INBND", "27", 28000)
    straight = (28000 - 13000) / 300 + ifr.APPROACH_HANDOFF_NM + 10  # 105 miles, by the level of a straight arrival
    assert ifr._descent_lead_nm("KTPA", 28000) == 14
    assert due(straight + 15) is None
    early = due(straight + 13)
    assert "descend at pilot's discretion, maintain" in early.text and early.expect["altitude"] >= 16000


def test_a_flight_coming_down_from_higher_is_stepped_through_the_low_levels_as_before(arrivals, monkeypatch):  # noqa: F811
    due = descents(arrivals, monkeypatch, "OVER1A", "NORTH", None, 20000)
    step_at = (20000 - 13000) / 300 + ifr.APPROACH_HANDOFF_NM + 10 + 7 + ifr.STEP_LEAD_NM
    assert due(step_at + 1, given=True) is None
    assert due(step_at - 1, given=True).expect["altitude"] < 20000


# ---- 3: the descent inside approach's airspace ---------------------------------------------------------------------

# Feet above the airport, by the miles still to fly: the medians of the real arrivals.
REAL_FT = {40: 9617, 60: 14072}


def test_far_out_approach_brings_an_arrival_down_as_the_real_ones_come_down():
    assert APPROACH_FT_PER_NM == 225
    for miles, real in REAL_FT.items():
        straight_in = Position(miles, miles, 0.0, "left")  # an airport at sea level, final joined at 3,000 ft ten miles out
        vector = next_vector(straight_in, 270.0, 3000, 30000, final_nm=10)
        assert 0 <= vector.due_ft - real <= 1000  # due now: the next thousand above them (it was 11,000 and 17,000 ft)
        # Given: the level due BLOCK_NM further on, so that the next descent is a large step some miles on.
        ahead = 3000 + APPROACH_FT_PER_NM * (miles - 10 - BLOCK_NM)
        assert vector.altitude_ft == math.ceil(ahead / 1000) * 1000 < vector.due_ft
    # No level stretch before final: one mile beyond where vectors begin it is not yet due at the joining altitude,
    # and is given the downwind leg's altitude, a thousand feet above it, not the joining altitude itself.
    vector = next_vector(Position(31, 31, 0.0, "left"), 270.0, 3000, 30000, final_nm=26)
    assert (vector.due_ft, vector.altitude_ft) == (5000, 4000)


# ---- 4: the altitude final is joined at -----------------------------------------------------------------------------

# An ILS to runway 27 whose transition starts at a waypoint named Ffist, at 9,000 ft; an intermediate fix at 4,500 ft
# fourteen miles out, and the final approach fix at 2,500 ft seven miles out.
STEPPED = [
    leg("APPCH", 10, "A", "I27", "FFIST", "FFIST", "+", "09000", role="A", path="IF"),
    leg("APPCH", 20, "A", "I27", "FFIST", "IF27", "+", "04500"),
    leg("APPCH", 10, "I", "I27", "", "IF27", "+", "04500", role="I", path="IF"),
    leg("APPCH", 20, "I", "I27", "", "FF27", "+", "02500", role="F"),
    leg("APPCH", 30, "I", "I27", "", "RW27", "", "00350", role="M"),
]
FIELD = SimpleNamespace(elev_ft=300.0, lat=51.0, lon=5.34)


def out(miles: float, north: float = 0.0) -> list[tuple[float, float]]:
    """A point `miles` out on the final approach course of runway 27, or `north` miles beside it."""
    return [(THRESHOLD[0] + north / 60, THRESHOLD[1] + miles * NM_LON)]


def fitted(fixes: dict | None, rank: int = 0, ahead: int = 0):
    engine = SimpleNamespace(navfix=NavFix(fixes=fixes) if fixes is not None else None)
    return ifr._fit_final(engine, parse_cifp(STEPPED).approaches["I27"], FIELD, THRESHOLD, 270.0, rank, ahead, 0)


def test_a_waypoint_whose_name_begins_like_a_course_fix_is_not_on_the_final_approach():
    approach = parse_cifp(STEPPED).approaches["I27"]
    assert approach.platform_ft == 4500  # was 9,000 ft: Ffist read as a final approach course fix, "FF" and a runway
    assert approach.faf_ft == 2500
    course_fix = [row.replace("FFIST", "CF27 ") if "IF27" not in row else row for row in STEPPED]
    assert parse_cifp(course_fix).approaches["I27"].platform_ft == 9000  # a point named for the runway still counts


def test_final_is_joined_at_the_altitude_published_for_where_it_is_joined():
    placed = {"IF27": out(14), "FF27": out(7)}
    # Joined seven miles out, the fix at 4,500 ft is seven miles behind the aircraft: 2,500 ft, the final approach fix's.
    assert fitted(placed) == (2500, 7)
    # A long final behind traffic reaches back past that fix: its altitude, and the final that goes with it.
    assert fitted(placed, rank=8, ahead=9) == (4500, ifr._join_nm(8, 9, 4500, FIELD))
    assert ifr._join_nm(8, 9, 2500, FIELD) > 14


def test_where_the_fixes_cannot_be_placed_or_the_approach_curves_in_the_highest_altitude_is_kept():
    highest = (4500, 14)  # as it was: the highest altitude published before the runway
    assert fitted(None) == highest  # no waypoint data
    assert fitted({"FF27": out(7)}) == highest  # the fix at 4,500 ft is not in it
    assert fitted({"IF27": out(14, north=3), "FF27": out(7)}) == highest  # three miles off the course: not behind
    no_faf = [row for row in STEPPED if "FF27" not in row]  # no altitude at a final approach fix to start from
    engine = SimpleNamespace(navfix=NavFix(fixes={"IF27": out(14)}))
    assert ifr._fit_final(engine, parse_cifp(no_faf).approaches["I27"], FIELD, THRESHOLD, 270.0, 0, 0, 0) == highest
    assert ifr._fit_final(engine, None, FIELD, THRESHOLD, 270.0, 0, 0, 0) == (3500, 10)  # nothing published


def test_over_high_ground_final_is_joined_at_the_highest_altitude_as_before():
    # Found by the flights between real airports, at Rio's Afonsos and at Catania under Etna: the aircraft comes in at
    # a sector altitude of 9,500 or 13,300 ft, and joined at the final approach fix's altitude on a short final it was
    # thousands of feet above the glide path. There the high, long final is what gets it down.
    placed = {"IF27": out(14), "FF27": out(7)}
    engine = SimpleNamespace(navfix=NavFix(fixes=placed))
    approach = parse_cifp(STEPPED).approaches["I27"]
    assert ifr._fit_final(engine, approach, FIELD, THRESHOLD, 270.0, 0, 0, 5400) == (2500, 7)  # not high ground
    over_it = ifr._fit_final(engine, approach, FIELD, THRESHOLD, 270.0, 0, 0, 9500)
    assert over_it == (4500, ifr._join_nm(0, 0, 4500, FIELD, 9500)) and over_it[1] >= 14


# ---- the level a centre in the United States hands an arrival to approach at ----------------------------------------


def test_a_us_centre_clears_an_arrival_down_to_eleven_thousand_whatever_its_arrival_adds():
    """Real arrivals into Tampa, Atlanta, Dallas and Phoenix levelled off at 11,000 ft before approach took them, the
    long way round or not; into Denver, 8,000 ft above the field. Flown from Miami to Tampa, the centre took them to
    14,000 ft."""
    from proatc.navdata import Airport

    engine = SimpleNamespace(_handoff=lambda airport, kind, *more: "approach", navfix=None)
    tampa = Airport("KTPA", "Tampa Intl", 27.98, -82.53, 26.0)
    denver = Airport("KDEN", "Denver Intl", 39.86, -104.67, 5434.0)
    assert ifr._handoff_level(engine, tampa) == 11000
    assert ifr._handoff_level(engine, denver) == 13000
    # Over high ground the terrain still sets it.
    engine.navfix = SimpleNamespace(grid_safe_ft=lambda lat, lon: 12400)
    assert ifr._handoff_level(engine, tampa) == 13000
    # From flight level 240 that is one clearance, not 14,000 and then 11,000.
    assert ifr._next_level(24000, 24000, 11000, 10000, ifr.DESCENT_REST_FT) == 11000


def test_outside_the_united_states_and_to_a_tower_the_level_is_the_one_the_descent_is_timed_for(arrivals, monkeypatch):  # noqa: F811
    db, engine = arrivals
    file(engine, "BEND1A", "INBND", "27", cleared=24000)
    destination = db.airport("LFXX")
    assert ifr._handoff_level(engine, destination) == ifr._descent_target(engine, destination) == 16000
    hand_off = engine._handoff
    monkeypatch.setattr(
        engine, "_handoff", lambda airport, kind, *more: None if kind == "approach" else hand_off(airport, kind, *more)
    )
    from dataclasses import replace

    american = replace(destination, ident="KLFX")
    assert ifr._handoff_level(engine, american) == ifr._descent_target(engine, american)
