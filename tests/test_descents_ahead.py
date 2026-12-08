"""The altitude that comes with a heading goes by the miles still to fly.

A downwind or base leg was given its own altitude whatever its length: a flight turned onto a base leg thirty miles
from the centreline flew all of it at the altitude final is joined at, seven minutes level, where real arrivals are
7,700 ft above the airport. The sweeps did not count it, because the flight lands; their measures did.
"""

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
    assert straight_in.altitude_ft == 10000  # 225 ft a mile for the thirty miles beyond where final is joined
    assert the_long_way.altitude_ft > straight_in.altitude_ft + 5000
    assert next_vector(behind, 270.0, PLATFORM, 9000).altitude_ft == 9000  # and never a climb
