"""An arrival's level restrictions are given so that a jet coming down at a real jet's rate can make them.

Found on the wide benchmark (4,526 US city pairs beside 61,000 real arrivals): flown by a pilot who comes down as real
jets do, about 285 ft a track mile, Dallas's VKTRY2 drew "you were to be level ... expedite descent" at three
waypoints in a row. Each restriction was given only once the one before it was crossed, and FL190 by LETNN, 30 miles
after FL300 by BELFR, then asks for 370 ft a mile.
"""

from __future__ import annotations

import math

from proatc import restrictions
from proatc.restrictions import Constraint

NM_LAT = 1 / 60  # a mile north, in degrees


def on_a_line(*fixes: tuple[str, str, int, int | None, float]) -> list[Constraint]:
    """Restrictions along a line due south of 33N 97W, as (name, kind, altitude, floor, miles from the airport)."""
    return [
        Constraint(name, 33.0 + miles * NM_LAT, -97.0, kind, altitude, floor_ft=floor)
        for name, kind, altitude, floor, miles in fixes
    ]


VKTRY2 = (  # Dallas's: the windows and the miles from the airport, as the sim's data has them
    ("BELFR", "B", 30000, 24000, 102),
    ("LETNN", "B", 19000, 17000, 72),
    ("ZUBOV", "B", 16000, 13000, 57),
    ("VKTRY", "B", 11000, 10000, 42),
)


def here(miles: float) -> dict:
    return {"lat": 33.0 + miles * NM_LAT, "lon": -97.0}


def test_a_restriction_too_close_after_the_one_before_is_given_in_its_place_when_its_descent_is_due():
    belfr, letnn, zubov, vktry = on_a_line(*VKTRY2)
    found = [belfr, letnn, zubov, vktry]
    assert restrictions.next_due(found, here(150), 37000) is None  # nothing due yet
    # FL370 at 141 miles: FL300 by BELFR is not due yet, and FL190 by LETNN is, 69 miles before it.
    assert restrictions.next_due(found, here(141), 37000) is letnn
    # From FL190 by LETNN there is room for FL160 by ZUBOV, 3,000 ft in 15 miles: it comes after LETNN, when due.
    letnn.issued, belfr.covered = True, True
    assert restrictions.next_due(found, here(90), 25000) is None
    letnn.passed = True
    # But 11,000 ft by VKTRY, 15 miles after ZUBOV, is 5,000 ft in 15 miles, 333 ft a mile: given in ZUBOV's place.
    assert restrictions.next_due(found, here(70), 19000) is vktry
    vktry.altitude_ft = 12000  # 4,000 ft in 15 miles: ZUBOV first
    assert restrictions.next_due(found, here(70), 19000) is zubov
    # Given one at a time from FL300 at BELFR, LETNN would be 11,000 ft in 30 miles.
    assert (30000 - 19000) / 30 > restrictions.STEEPEST_FT_PER_NM


def test_two_restrictions_a_jet_can_fly_one_after_the_other_are_given_one_after_the_other():
    # 8,000 ft in 26.4 miles, 303 ft a mile: within what jets fly. The first is given, the second after it.
    first, second = on_a_line(("DELTA", "B", 20000, 16000, 60), ("EJOIN", "-", 12000, None, 33.6))
    assert restrictions.next_due([first, second], here(80), 36000) is first


def test_a_later_restriction_is_not_given_where_the_window_before_it_would_be_left_below():
    # Starting down now at 300 ft a mile, BELFR would be crossed below its floor, FL240: the first is given instead.
    belfr, letnn = on_a_line(("BELFR", "B", 30000, 28000, 102), ("LETNN", "B", 19000, 17000, 72))
    assert restrictions.next_due([belfr, letnn], here(141), 37000) is None  # neither: BELFR is not due yet
    assert restrictions.next_due([belfr, letnn], here(135), 37000) is belfr


def test_a_restriction_passed_over_is_not_held_against_the_pilot_and_its_speed_is_said_on_its_own():
    belfr, letnn = on_a_line(("BELFR", "B", 30000, 24000, 102), ("LETNN", "B", 19000, 17000, 72))
    belfr.speed_kt = 290
    belfr.covered, letnn.issued = True, True
    assert not restrictions.late(belfr, 33000)  # crossed above FL300: it was never said
    assert restrictions.speed_ahead([belfr, letnn], 33000) is belfr  # "cross Belfr at 290 knots or less"
    assert restrictions.next_ahead([belfr, letnn], 33000) is letnn
    assert math.isclose(belfr.miles(here(112)), 10, abs_tol=0.1)


def test_a_between_window_is_given_at_its_middle_and_met_anywhere_in_it():
    # Real arrivals cross "between" windows at their middle (440 at US airports, a median of 0 ft from it). Given at
    # its upper limit, Indianapolis's SNKPT2 window at BABNE, 15,000 to 11,500 ft, left aircraft 2,000 ft above real
    # ones when they reached approach.
    assert restrictions.window_level_ft(15000, 11500) == 13000  # rounded down to a level that can be said
    assert restrictions.window_level_ft(9000, 8000) == 8500
    assert restrictions.window_level_ft(24000, 19000) == 21000  # to a thousand at flight levels
    assert restrictions.window_level_ft(7000, 6800) == 6800  # never below the window
    given = restrictions.Constraint("BABNE", 0.0, 0.0, "B", 13000, issued=True, floor_ft=11500, top_ft=15000)
    # Above the level given but within the window it is met: late only above the window's own upper limit.
    assert not restrictions.late(given, 15500)
    assert restrictions.late(given, 15800)


def test_a_restriction_passed_over_by_a_later_one_already_given_is_not_given_after_it():
    # Los Angeles's BIGBR3 at the levels it is given: FL260 by ANJLL, FL210 by KAOSS 15 miles on, 15,500 ft by TOLLA
    # 13.6 miles after that. With FL260 by ANJLL given and still ahead, 15,500 by TOLLA came in KAOSS's place, and
    # then "flight level two one zero, level by Kaoss": 5,500 ft above the level just given.
    anjll, kaoss, tolla = on_a_line(("ANJLL", "B", 26000, 24000, 72.7), ("KAOSS", "B", 21000, 19000, 57.7),
                                    ("TOLLA", "B", 15500, 14000, 44.1))  # fmt: skip
    found = [anjll, kaoss, tolla]
    anjll.issued = True
    assert restrictions.next_due(found, here(79), 26000) is tolla
    tolla.issued, kaoss.covered = True, True
    assert restrictions.next_due(found, here(78), 26000) is None


def test_a_window_the_aircraft_is_already_within_asks_for_no_descent():
    # Dulles's GIBBZ6: FL220 to 17,000 ft by GYSLO, given at FL190; FL190 to 15,000 by BBONE, 10 miles on; 11,000 ft
    # by KILMR 22 miles after that. Level at FL190, the aircraft is within BBONE's window: KILMR's descent is the next.
    gyslo, bbone, kilmr = on_a_line(("GYSLO", "B", 19000, 17000, 92), ("BBONE", "B", 17000, 15000, 82),
                                    ("KILMR", "", 11000, None, 60))  # fmt: skip
    gyslo.top_ft, bbone.top_ft = 22000, 19000
    gyslo.issued = gyslo.passed = True
    found = [gyslo, bbone, kilmr]
    assert bbone.met_at(19000) and not bbone.met_at(20000) and not kilmr.met_at(11000)
    # The descent to KILMR is the next, and given when due: not "one seven thousand, level by Bbone" first.
    assert restrictions.next_due(found, here(110), 19000) is None
    assert restrictions.next_due(found, here(88), 19000) is kilmr
    # Above the window, a descent is due: KILMR's, which BBONE's window allows, in its place.
    assert restrictions.next_due(found, here(86), 21000) is kilmr


def test_a_window_whose_floor_is_the_later_level_is_not_given_on_its_own():
    # Baltimore's ANTHM5: FL180 to 15,000 ft by BUBBI, then 15,000 at or below by SHEPH 27 miles on. Cleared to
    # 15,000, the aircraft cannot be below BUBBI's window, however soon it starts down: SHEPH's descent is the one given.
    bubbi, sheph = on_a_line(("BUBBI", "B", 16500, 15000, 102), ("SHEPH", "-", 15000, None, 75))
    bubbi.top_ft = 18000
    assert restrictions.next_due([bubbi, sheph], here(128), 22000) is sheph  # 13,600 ft at BUBBI at 300 ft a mile
