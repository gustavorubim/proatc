"""Speed control on the way in: by the miles the aircraft still has to fly and its height, as real arrivals fly.

Measured on 48,400 jet arrivals of one day at 625 airports (ADS-B, indicated airspeed from the aircraft that send
it), by track miles to touchdown, median and the middle half:

    40 nm   250 kt (231 to 269)     9,300 ft above the airport
    30 nm   240 kt (220 to 250)     7,000 ft
    20 nm   218 kt (198 to 233)     4,700 ft
    15 nm   195 kt (181 to 212)     3,700 ft
    12 nm   183 kt (178 to 195)     3,000 ft
    10 nm   179 kt (169 to 185)     2,600 ft
     8 nm   169 kt (161 to 178)     2,100 ft
     6 nm   158 kt (149 to 164)     1,500 ft

Half are at or below 225 knots from 20 miles out (a quarter from 15, a quarter from 30), at or below 185 from 12
(10 to 15) and at or below 165 from 8 (6 to 8). More than 10,000 ft above the airport, 11 in 100 are at or below
225 knots; more than 14,000 ft above it, 3 in 100.

An aircraft held high by the terrain, or one that came down late, is another matter: it is near final with height
still to lose, and at two five zero knots it loses less of it in each mile. It is slowed by its miles like any
other: that is how it gets down. The height that holds a reduction back is the height above the altitude final is
joined at, and only for an aircraft that is not high for the miles it has left.

Where final is joined, real arrivals are at 181 knots (175 to 191) joining 9 to 12 miles out, 186 (180 to 202)
joining 12 to 16, and 204 (183 to 221) beyond 16: nobody is turned onto final at two five zero. On the base leg the
first reduction is given whatever the miles and the height (`on_base`).

A speed is said a few miles before the aircraft is at it: the figures below are where it is said. They differ from
one arrival to the next, inside what was measured (`pace`): no two controllers slow an aircraft at the same mile.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

# Nothing below two five zero is asked of an aircraft with more than this still to lose before the altitude final is
# joined at: 8,000 ft above an airport whose approach is joined 3,000 ft above it. Between 8,000 and 10,000 ft above
# the airport a quarter of real arrivals are at or below 225 knots; between 6,000 and 8,000 ft, four in ten.
SLOW_ABOVE_JOIN_FT = 5000
# Unless it is high for the miles it has left: more than this above a three degree path to touchdown.
PATH_FT_PER_NM = 320
HIGH_BY_FT = 1000
REDUCE_KT = (210, 220, 220)  # the first speed below two five zero
REDUCE_FROM_NM = (24, 26, 28, 30, 32)  # miles to run at which it is said
SLOW_KT = 180
SLOW_FROM_NM = (15, 16, 17, 18)
# With the approach clearance: the speed, and the miles of final it is held to.
FINAL = ((160, 4), (160, 4), (170, 5))
# Cleared for the approach with more miles to run than this, it is one eight zero to ten miles: one six zero from
# fifteen miles out is not asked of an airliner, and at ten miles half of them are still at one eight zero.
FAR_FINAL_NM = 13
FAR_KT, FAR_UNTIL_NM = 180, 10
USUAL_KT = 250  # below flight level one hundred
USUAL_BELOW_FT = 14000  # coming down through this faster than the usual speed, the usual speed is said
SLOWER_BY_KT = 15  # an aircraft this much slower than a speed to be held is not given it: it does not fly that fast
USUAL_UNTIL_NM = 4  # a speed held on final with no distance said is held to here
NUMBER = {4: "four", 5: "five", 10: "ten"}


@dataclass(frozen=True)
class Pace:
    """How one arrival is slowed down: where each speed is said, and which."""

    reduce_kt: int = 220
    reduce_nm: float = 28
    slow_nm: float = 16
    final_kt: int = 160
    final_until_nm: int = 4


def pace(seed: int, airport: str, runway: str, attempt: int = 0) -> Pace:
    """The pace of this arrival. From the flight's seed, so that a replayed flight is slowed where it was; apart
    from the engine's own sequence of chance, so that nothing else changes with it."""
    rng = random.Random(f"{seed}/{airport}/{runway}/{attempt}")
    final_kt, until = rng.choice(FINAL)
    return Pace(rng.choice(REDUCE_KT), rng.choice(REDUCE_FROM_NM), rng.choice(SLOW_FROM_NM), final_kt, until)


def on_the_way(pace: Pace, to_run_nm: float, above_join_ft: float, above_airport_ft: float) -> int | None:
    """The speed for an aircraft being brought round to final with this many miles to run, or None when it is still
    too far out to be slowed below the usual speed, or still has most of its descent to make and the miles for it."""
    high_for_its_miles = above_airport_ft > to_run_nm * PATH_FT_PER_NM + HIGH_BY_FT
    if above_join_ft > SLOW_ABOVE_JOIN_FT and not high_for_its_miles:
        return None
    if to_run_nm <= pace.slow_nm:
        return SLOW_KT
    if to_run_nm <= pace.reduce_nm:
        return pace.reduce_kt
    return None


def on_base(pace: Pace, to_run_nm: float, above_join_ft: float, above_airport_ft: float) -> int:
    """The speed on the base leg: what the miles ask for, and the first reduction at the least. However long final
    is, the aircraft is not turned onto it at the usual speed."""
    return on_the_way(pace, to_run_nm, above_join_ft, above_airport_ft) or pace.reduce_kt


def cleared(pace: Pace, to_run_nm: float) -> tuple[int, int]:
    """The speed given with the approach clearance, and the miles of final it is held to."""
    if to_run_nm > FAR_FINAL_NM:
        return FAR_KT, FAR_UNTIL_NM
    return pace.final_kt, pace.final_until_nm
