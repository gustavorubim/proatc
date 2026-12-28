"""Radar vectors to final approach: where the aircraft is relative to the runway, and what to say next.

The pattern depends on where the aircraft comes from. From behind or abeam the airport it is a
downwind leg, a base leg and a 30 degree intercept. An aircraft already well out along the
approach is not turned through 90 degrees: it closes the centreline on a 45 degree dogleg. One
nearly lined up goes straight in. How far out final is joined differs from arrival to arrival
(`final_nm`), and a downwind leg is extended while other traffic is on final.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .navdata import bearing, distance_nm, wrap_lon

FINAL_NM = 10  # where the final approach course is joined, from the threshold
BASE_AT_NM = 12  # how far out a downwind leg runs before the base turn
CLOSE_NM = 3.5  # lateral distance at which base becomes the intercept heading
VECTOR_RANGE_NM = 30  # further out than this, only a descent is given
INTERCEPT_DEG = 30
ON_COURSE_NM = 0.3  # this close to the centreline the aircraft is on it, and the final course is its heading
NEARLY_NM = 0.7  # nearly on it: a shallow cut, not the final course, on which it would fly on beside the centreline
SHALLOW_DEG = 20
DOGLEG_DEG = 45
DOGLEG_BEYOND_NM = 4  # this much further out than the joining point, a dogleg replaces the base leg
LATEST_JOIN_NM = 2  # an intercept joins final no closer in than this inside where it is usually joined
BASE_DRIFT_NM = 1  # on a base leg that drifted in, one more mile: the heading is rounded, the turn takes room
# A 30 degree intercept from CLOSE_NM off the centreline meets it this far further in: base is turned that much
# further out, so that the intercept joins final where it should, not a mile from the runway far above the path.
BASE_BEYOND_NM = CLOSE_NM / math.tan(math.radians(INTERCEPT_DEG)) - LATEST_JOIN_NM
GLIDE_FT_PER_NM = 318.4  # a three degree glide path
# How steeply arrivals come down toward the altitude final is joined at, by the miles they still have to fly. Real
# jets inside 60 miles are well under a three degree path to the runway, and close to a straight line of 225 ft a
# mile from about 600 ft: 2,900 ft above the airport with 10 miles to fly, 5,000 with 20, 7,300 with 30, 9,600 with
# 40, 14,100 with 60 (21,000 arrivals in the United States, ADS-B tracks, one day in 2026). It was 300 ft a mile to a
# point five miles before final: lower than the real ones inside 30 miles, by a median of 1,100 ft with 20 to fly,
# then level for miles, and higher than them further out.
APPROACH_FT_PER_NM = 225
DESCENT_FT_PER_NM = 400  # a little over three degrees: the steepest descent counted on to reach the glide path
# On a downwind or base leg the line is read this many miles further on than the aircraft is, and the leg's own
# altitude is given once the line is within this many feet of it (`with_the_miles`).
PATTERN_LEAD_NM = 7
PATTERN_STEP_FT = 2000
# A descent given on the way in is to the level the line reaches this many miles further on: fewer, larger steps, as
# real approach controllers give them (adsb.lol: two below 11,000 ft in Florida, against five before).
BLOCK_NM = 9


@dataclass
class Position:
    """The aircraft in the runway's frame of reference."""

    distance_nm: float  # straight-line distance from the threshold
    along_nm: float  # distance out along the extended centreline (negative: past the threshold)
    cross_nm: float  # distance from the centreline, always positive
    side: str  # "left" or "right" of the final approach course, looking in the landing direction


def locate(lat: float, lon: float, threshold: tuple[float, float], course_true: float) -> Position:
    distance = distance_nm(*threshold, lat, lon)
    offset = math.radians(bearing(*threshold, lat, lon) - (course_true + 180))
    along, cross = distance * math.cos(offset), distance * math.sin(offset)
    return Position(distance, along, abs(cross), "left" if cross > 0 else "right")


def _moved(lat: float, lon: float, heading: float, miles: float) -> tuple[float, float]:
    track = math.radians(heading)
    east = miles / 60 * math.sin(track) / max(math.cos(math.radians(lat)), 0.05)
    return lat + miles / 60 * math.cos(track), wrap_lon(lon + east)


def place(
    threshold: tuple[float, float], course_true: float, along_nm: float, cross_nm: float = 0.0, side: str = "left"
) -> tuple[float, float]:
    """Where a position in the runway's frame of reference is on the ground: `locate` the other way round."""
    out = (course_true + 180) % 360
    on_centreline = _moved(*threshold, out, along_nm)
    return _moved(*on_centreline, (out + (90 if side == "left" else -90)) % 360, cross_nm)


@dataclass
class Vector:
    stage: str  # "descend", "downwind", "base" or "intercept"
    heading_true: float | None
    altitude_ft: int
    again: bool = False  # turned out from a base leg for a new one
    due_ft: int | None = None  # on the way in, the level due now: a further descent is given when it is lower


def _round_up(feet: float, step: int = 1000) -> int:
    return int(math.ceil(feet / step) * step)


def next_vector(
    position: Position, course_true: float, platform_ft: int, current_ft: float, safe_ft: int = 0,
    final_nm: float = FINAL_NM, extend: bool = False, inbound: bool = False, on_base: bool = False, vectored: bool = False,
) -> Vector:  # fmt: skip
    """The instruction that fits where the aircraft is now.

    `safe_ft` is the minimum safe altitude around the airport: nothing above the published
    approach's own joining altitude is given below it. `final_nm` is where final is joined.
    `extend` keeps the aircraft on its downwind leg (traffic on final). `inbound` says it has not
    flown a downwind leg: it is coming from outside, and may close the centreline on a dogleg. `on_base` says it
    is flying the base leg it was given, `vectored` that it is on a downwind or base leg already.
    """
    pattern = pattern_ft(platform_ft, safe_ft)
    reciprocal = (course_true + 180) % 360
    toward = 1 if position.side == "left" else -1  # sign of the turn, from the course, that points at the centreline

    if position.distance_nm > VECTOR_RANGE_NM and not vectored:
        # Not yet vectored: only a descent this far out. One already on a downwind leg is turned onto base however
        # wide the leg is, or it would fly on with nothing more said.
        # As real arrivals come down: so many feet for every mile beyond the point where final is joined.
        # The miles are the ones it will fly: an aircraft coming from behind the airport is thirty miles from the
        # runway and sixty from landing, and by the distance alone it was brought down to its last level there.
        to_join = miles_to_run(position, final_nm, None) - final_nm
        due = max(pattern, min(_round_up(platform_ft + APPROACH_FT_PER_NM * to_join), _round_up(current_ft)))
        ahead = platform_ft + APPROACH_FT_PER_NM * max(to_join - BLOCK_NM, 0.0)
        return Vector("descend", None, max(pattern, min(_round_up(ahead), due)), due_ft=due)

    far_enough = position.along_nm >= final_nm + BASE_BEYOND_NM
    latest = final_nm - LATEST_JOIN_NM - (BASE_DRIFT_NM if on_base else 0)
    if position.cross_nm <= CLOSE_NM and joins_at(position) >= latest:
        turn = 0 if position.cross_nm < ON_COURSE_NM else SHALLOW_DEG if position.cross_nm < NEARLY_NM else INTERCEPT_DEG
        return Vector("intercept", (course_true + toward * turn) % 360, platform_ft)
    if on_base and position.along_nm < latest:
        # Drifted in so far that no intercept from here would join final in time: out again, for a new base.
        return turn_out(position, course_true, pattern, again=True)
    if far_enough and not extend:
        # At 45 degrees the aircraft comes in as far as it is from the centreline: far off to the side, that would
        # take it past the joining point, so it gets a base leg instead.
        room = position.along_nm - position.cross_nm >= final_nm
        dogleg = inbound and position.along_nm >= final_nm + BASE_BEYOND_NM + DOGLEG_BEYOND_NM and room
        return Vector("base", (course_true + toward * (DOGLEG_DEG if dogleg else 90)) % 360, platform_ft)
    if far_enough:
        return Vector("downwind", reciprocal, pattern)
    # Not far enough out: fly away from the airport, parallel to the runway, drifting off the
    # centreline first if the aircraft is close to it so there is room for the base turn.
    return turn_out(position, course_true, pattern)


def with_the_miles(
    vector: Vector, position: Position, platform_ft: int, final_nm: float, ceiling_ft: float, lead_nm: float = PATTERN_LEAD_NM
) -> int:
    """The altitude that comes with a downwind or base leg: the leg's own, or, on a leg with many miles still to
    fly, the line real arrivals come down along (`APPROACH_FT_PER_NM`), read `lead_nm` further on, so that
    the aircraft has the room to get down to it. Never a climb: no higher than `ceiling_ft`, where the aircraft
    is or is cleared to.

    The leg's own altitude is given as soon as the line is within `PATTERN_STEP_FT` of it, and at once to an
    aircraft that is less than that above it: the last step is a large one, said on its own, and a small one comes
    with the turn as it always did. On the pattern most aircraft fly (a base turn ten miles from final) nothing
    changes.

    A leg was given its own altitude whatever its length: an aircraft turned onto a base leg thirty miles from
    the centreline flew all of it at the altitude final is joined at, seven minutes level, where real arrivals
    are 7,700 ft above the airport."""
    to_join = miles_to_run(position, final_nm, vector.stage) - final_nm
    line = _round_up(platform_ft + APPROACH_FT_PER_NM * max(to_join - lead_nm, 0.0))
    if line <= vector.altitude_ft + PATTERN_STEP_FT or ceiling_ft < vector.altitude_ft + PATTERN_STEP_FT:
        return vector.altitude_ft
    return max(vector.altitude_ft, min(line, _round_up(ceiling_ft)))


def turn_out(position: Position, course_true: float, altitude_ft: int, again: bool = False) -> Vector:
    """Away from the airport, parallel to final, drifting off the centreline first when close to it: a downwind leg."""
    toward = 1 if position.side == "left" else -1
    drift = 20 if position.cross_nm < 4 else 0
    return Vector("downwind", ((course_true + 180) % 360 + toward * drift) % 360, altitude_ft, again=again)


def pattern_ft(platform_ft: int, safe_ft: int = 0) -> int:
    """The altitude of a downwind leg: above the joining altitude, and no lower than the minimum safe altitude."""
    return max(platform_ft + 1000, int(math.ceil(safe_ft / 100) * 100))


def too_high_ft(position: Position, current_ft: float, joining_ft: int, elevation_ft: float) -> float | None:
    """How far above what an intercept from here can get down from, in feet; negative when it can make it.

    Cleared now, the aircraft descends to `joining_ft` and meets the glide path from below where the path comes
    down to that altitude. It has the miles to the joining point, and along final to where the path meets the
    joining altitude, at no more than DESCENT_FT_PER_NM. None when the joining altitude is itself above the path
    where final is joined: no aircraft could meet the path from below there, whatever its height now."""
    join = joins_at(position)
    meets = (joining_ft - elevation_ft) / GLIDE_FT_PER_NM  # how far out the glide path is at the joining altitude
    if meets > join:
        return None
    miles = math.hypot(position.along_nm - join, position.cross_nm) + (join - meets)
    return current_ft - joining_ft - miles * DESCENT_FT_PER_NM


def joins_at(position: Position) -> float:
    """How far out a 30 degree intercept given now meets the final approach course (straight in when nearly on it)."""
    if position.cross_nm < NEARLY_NM:
        return position.along_nm
    return position.along_nm - position.cross_nm / math.tan(math.radians(INTERCEPT_DEG))


def miles_to_run(position: Position, final_nm: float, stage: str | None) -> float:
    """The miles the aircraft still has to fly to the runway, along the pattern the vectors make from where it is:
    out to where base is turned if it is not that far out yet, across to the centreline, and in along final.
    Speed control goes by this, not by the distance to the airport: abeam the runway on a downwind leg an aircraft
    is five miles from it and thirty from landing."""
    miles = 0.0
    for _, length in pattern_miles(position, final_nm, stage):
        miles += length
    return miles if stage == "intercept" else max(miles, position.distance_nm)


def pattern_miles(position: Position, final_nm: float, stage: str | None) -> tuple[tuple[str, float], ...]:
    """The legs the vectors make from where the aircraft is, and the miles of each, in the order they are flown:
    out to where base is turned if it is not that far out yet, across to the centreline, and in along final; or,
    on an intercept heading, to where that meets final and in. `miles_to_run` is their sum, and `arrivalplan` lays
    them on the ground: the pattern is worked out here and nowhere else."""
    if stage == "intercept":
        join = max(joins_at(position), 0.0)
        return (("intercept", math.hypot(position.along_nm - join, position.cross_nm)), ("final", join))
    turn = max(position.along_nm, final_nm + BASE_BEYOND_NM)  # where the base leg is turned
    return (("downwind", turn - position.along_nm), ("base", position.cross_nm), ("final", turn))


def turn_direction(current: float, target: float) -> str:
    return "right" if (target - current) % 360 <= 180 else "left"


def established(position: Position, final_nm: float = FINAL_NM) -> bool:
    return position.cross_nm < 0.6 and 0 < position.along_nm < final_nm + 3
