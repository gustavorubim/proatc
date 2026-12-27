"""The altitude that comes with a heading goes by the miles still to fly.

A downwind or base leg was given its own altitude whatever its length: a flight turned onto a base leg thirty miles
from the centreline flew all of it at the altitude final is joined at, seven minutes level, where real arrivals are
7,700 ft above the airport. The sweeps did not count it, because the flight lands; their measures did.
"""

from types import SimpleNamespace

from proatc.ifr import _held_up_further_out
from proatc.intents import Intent
from proatc.vectors import (
    APPROACH_FT_PER_NM,
    BASE_BEYOND_NM,
    PATTERN_LEAD_NM,
    PATTERN_STEP_FT,
    Position,
    Vector,
    miles_to_run,
    next_vector,
    pattern_ft,
    with_the_miles,
)
from tests.test_ifr import CALLSIGN, ISSUE, at, world  # noqa: F401 (world is a fixture)

PLATFORM, FINAL = 3000, 10


def base_leg(cross_nm: float) -> Position:
    """On a base leg, this far from the centreline, where base legs are turned."""
    along = FINAL + BASE_BEYOND_NM
    return Position((along**2 + cross_nm**2) ** 0.5, along, cross_nm, "left")


def downwind_leg(along_nm: float, cross_nm: float = 6.0) -> Position:
    return Position((along_nm**2 + cross_nm**2) ** 0.5, along_nm, cross_nm, "left")


def test_the_pattern_most_aircraft_fly_is_given_as_it_was():
    base, downwind = Vector("base", 180.0, PLATFORM), Vector("downwind", 90.0, pattern_ft(PLATFORM))
    # A base leg turned six miles from the centreline, and a downwind leg coming up to the base turn: the leg's own.
    assert with_the_miles(base, base_leg(6), PLATFORM, FINAL, 9000) == PLATFORM
    assert with_the_miles(downwind, downwind_leg(12), PLATFORM, FINAL, 9000) == pattern_ft(PLATFORM)
    # Abeam the runway on that downwind leg it is six miles from the airport and thirty-four from landing: higher.
    assert with_the_miles(downwind, downwind_leg(0), PLATFORM, FINAL, 9000) == 7000


def test_a_long_leg_is_flown_higher_by_the_miles_still_to_fly():
    base = Vector("base", 180.0, PLATFORM)
    far = base_leg(30)
    to_join = miles_to_run(far, FINAL, "base") - FINAL
    assert round(to_join) == 34  # thirty miles of base leg, and the four of final beyond where it is joined
    level = with_the_miles(base, far, PLATFORM, FINAL, 12000)
    assert level == 10000  # 225 ft a mile for the 27 miles beyond the lead, above 3,000 ft, rounded up
    assert level >= PLATFORM + APPROACH_FT_PER_NM * (to_join - PATTERN_LEAD_NM)
    # Never a climb: an aircraft below the line keeps the level it has.
    assert with_the_miles(base, far, PLATFORM, FINAL, 7000) == 7000
    assert with_the_miles(base, far, PLATFORM, FINAL, 6400) == 7000  # rounded up to a level that can be said
    # The levels come down with the miles, and the leg's own altitude is the last step, a large one.
    levels = [with_the_miles(base, base_leg(cross), PLATFORM, FINAL, 12000) for cross in range(30, 0, -1)]
    assert levels == sorted(levels, reverse=True) and levels[-1] == PLATFORM
    above = [level for level in levels if level > PLATFORM]
    assert min(above) > PLATFORM + PATTERN_STEP_FT


def test_far_out_the_descent_goes_by_the_miles_to_fly_not_the_distance():
    # Forty miles out on the extended centreline, and forty miles out behind the airport: the same distance, but the
    # second has the airport to pass, a downwind leg and a base turn before it lands.
    ahead = Position(40.0, 40.0, 0.5, "left")
    behind = Position(40.0, -40.0, 0.5, "left")
    straight_in = next_vector(ahead, 270.0, PLATFORM, 20000)
    the_long_way = next_vector(behind, 270.0, PLATFORM, 20000)
    assert straight_in.stage == the_long_way.stage == "descend"
    assert straight_in.due_ft == 10000  # 225 ft a mile for the thirty miles beyond where final is joined
    assert straight_in.altitude_ft == 8000  # given: the level due nine miles (BLOCK_NM) further on
    assert the_long_way.altitude_ft > straight_in.altitude_ft + 5000
    assert next_vector(behind, 270.0, PLATFORM, 9000).altitude_ft == 9000  # and never a climb


def test_a_leg_that_leaves_the_circle_for_higher_ground_is_given_its_own_altitude_inside_it():
    # Over high ground final is long, and the base turn lies outside the sector altitude's circle, where the floor
    # is the terrain's. An aircraft kept high on its downwind leg for the miles it has to fly was held up by that
    # floor out there, and turned onto final thousands of feet above it.
    class Floors:
        def __init__(self, outside_ft):
            self.outside_ft = outside_ft

        def grid_safe_ft(self, lat, lon):
            return self.outside_ft

    threshold, course = (51.0, 5.37), 270.0
    airport = SimpleNamespace(lat=51.0, lon=5.35)
    downwind = Vector("downwind", 90.0, 9000)
    abeam = downwind_leg(5.0, cross_nm=8.0)

    def held_up(final_nm: float, outside_ft: int, safe: float = 0) -> bool:
        arrival = SimpleNamespace(final_nm=final_nm, threshold=threshold, course_true=course)
        return _held_up_further_out(SimpleNamespace(navfix=Floors(outside_ft)), arrival, airport, abeam, downwind, safe)

    assert held_up(26, 12900)  # the base turn thirty miles out, and 12,900 ft below it: down to the leg's altitude now
    assert not held_up(26, 5000)  # flat out there: by the miles
    assert not held_up(10, 12900)  # a base turn inside the circle: the sector altitude is the floor all the way
    assert held_up(26, 5000, safe=9500)  # the sector altitude itself is above the leg's
    arrival = SimpleNamespace(final_nm=26, threshold=threshold, course_true=course)
    assert not _held_up_further_out(SimpleNamespace(navfix=None), arrival, airport, abeam, downwind, 0)  # no terrain data


def test_a_descent_on_the_leg_being_flown_leaves_the_heading_as_it_was_given(world):  # noqa: F811
    db, engine, _ = world
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 12000
    approach = db.station(124300, 51.0, 5.0)
    # From out on the approach side, high: a leg slanting in to final, at 45 degrees to it.
    engine.handle(Intent("check_in"), approach, ISSUE, at(51.25, 6.1, feet=12000, heading=270))
    engine.flight.pending = None
    # Flight level 90 given at the check-in already (the level due nine miles on): the turn has no level to add.
    slanting = engine.tick(approach, ISSUE, at(51.23, 6.07, feet=11000, heading=270))
    assert slanting.expect == {"heading": 225, "speed": 210} and engine.flight.arrival.stage == "base"
    engine.flight.pending = None
    # Along it, the next level down, and nothing else. The leg is worked out afresh at every look, and for an
    # aircraft already on a base leg it is one square to final: said with the descent, that turned the aircraft away
    # from final ("turn left heading zero three five") and back again, and it joined final ten miles further out.
    lower = engine.tick(approach, ISSUE, at(51.17, 5.99, feet=9000, heading=225))
    assert lower.text == f"{CALLSIGN}, descend altitude five thousand feet, Q N H one zero one three" and lower.expect == {
        "altitude": 5000
    }
    assert engine.flight.arrival.heading == 225
