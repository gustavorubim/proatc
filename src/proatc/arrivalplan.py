"""One plan for the way in: the legs an arrival still has to fly, in order, from where it is to the runway.

The engine works the way in out four times over, each for its own purpose: the miles to run round the pattern
(`vectors.miles_to_run`), the rest of an arrival that is being flown (`ifr._arrival_ahead`), the miles an arrival
adds for the centre's descent (`ifr._extra_track_nm`), and every way the aircraft may still be taken, for the
minimum sector altitude (`ifr._way_in`). They agree because each was written to, not because they are one thing.
This is to be the one thing: plain data and plain arithmetic, the same for the same situation, so that replays hold.

For now the plan is made beside those rules and written to the journal. Nothing a controller says reads it.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from .navdata import bearing, distance_nm
from .vectors import BASE_BEYOND_NM, CLOSE_NM, LATEST_JOIN_NM, joins_at, locate, pattern_miles, place


@dataclass(frozen=True)
class Leg:
    # "arrival" (a leg of the STAR), "downwind", "base", "intercept" or "final"; for an approach flown from an
    # initial fix, "direct" (to the fix) and "approach" (its published legs)
    kind: str
    start: tuple[float, float]  # latitude, longitude
    end: tuple[float, float]
    miles: float


@dataclass(frozen=True)
class Plan:
    """The way in as it stands at one look. It is made again at the next: a person does not fly the plan."""

    runway: str
    stage: str | None  # the stage of the vectors it was made for
    final_nm: float  # where final is joined
    legs: tuple[Leg, ...]  # the path intended, in the order it is flown
    made_at: float = 0.0  # when, on the engine's clock

    @property
    def to_run_nm(self) -> float:
        """The miles still to fly to the runway. Added up one leg after another, as the rules beside it add them:
        `sum` rounds differently from one version of Python to another, and a replay must give the same miles."""
        miles = 0.0
        for leg in self.legs:
            miles += leg.miles
        return miles

    def note(self) -> dict:
        """For the journal: short enough to be written with every trace."""
        return {
            "runway": self.runway,
            "stage": self.stage,
            "final_nm": round(self.final_nm, 1),
            "to_run_nm": round(self.to_run_nm, 1),
            "legs": [[leg.kind, round(leg.miles, 1), round(leg.end[0], 4), round(leg.end[1], 4)] for leg in self.legs],
        }


def _apart(one: float, other: float) -> float:
    """The angle between two directions."""
    return abs((one - other + 180) % 360 - 180)


def pattern(
    here: tuple[float, float], threshold: tuple[float, float], course_true: float, final_nm: float, stage: str | None
) -> tuple[Leg, ...]:
    """`vectors.pattern_miles` laid on the ground, from this place: the same legs, with where each begins and ends."""
    position = locate(*here, threshold, course_true)
    if stage == "intercept":
        corners = [here, place(threshold, course_true, max(joins_at(position), 0.0)), threshold]
    else:
        turn = max(position.along_nm, final_nm + BASE_BEYOND_NM)
        # Already out where base is turned: that corner is where it is (and not that place worked out again).
        corner = here if turn == position.along_nm else place(threshold, course_true, turn, position.cross_nm, position.side)
        corners = [here, corner, place(threshold, course_true, turn), threshold]
    miles = pattern_miles(position, final_nm, stage)
    ends = itertools.pairwise(corners)
    return tuple(Leg(kind, start, end, length) for (kind, length), (start, end) in zip(miles, ends, strict=True))


def vectored(
    runway: str, here: tuple[float, float], threshold: tuple[float, float], course_true: float, final_nm: float, stage: str | None
) -> Plan:  # fmt: skip
    """The plan of an aircraft that is being vectored: the pattern from where it is."""
    return Plan(runway, stage, final_nm, pattern(here, threshold, course_true, final_nm, stage))


def on_arrival(
    runway: str, points: list[tuple[float, float]], threshold: tuple[float, float], course_true: float, final_nm: float,
    downwind_within_deg: float,
) -> Plan:  # fmt: skip
    """The plan of an aircraft that is flying its arrival (STAR) and is left on it. `points`: where it is, then
    the arrival's waypoints still ahead. Along the arrival to where a downwind leg of it comes to the base turn,
    and from there across to final and in; or to the arrival's end, and from there straight onto final where it
    ends beside it, else round the pattern the vectors make from there."""
    reciprocal = (course_true + 180) % 360
    turn_at = final_nm + BASE_BEYOND_NM  # how far out a base leg is turned
    legs: list[Leg] = []
    for a, b in itertools.pairwise(points):
        length = distance_nm(*a, *b)
        if length > 0.1 and _apart(bearing(*a, *b), reciprocal) <= downwind_within_deg:
            start, end = (locate(*point, threshold, course_true) for point in (a, b))
            if start.along_nm >= turn_at:
                # Already beyond where base is turned: across from here, and in.
                turn = (Leg("base", a, place(threshold, course_true, start.along_nm), start.cross_nm),)
                turn += (Leg("final", turn[0].end, threshold, start.along_nm),)
                return Plan(runway, None, final_nm, (*legs, *turn))
            if end.along_nm >= turn_at:
                part = (turn_at - start.along_nm) / (end.along_nm - start.along_nm)
                cross = start.cross_nm + part * (end.cross_nm - start.cross_nm)
                corner = tuple(one + part * (other - one) for one, other in zip(a, b, strict=True))
                on_final = place(threshold, course_true, turn_at)
                legs.append(Leg("arrival", a, corner, part * length))
                turn = (Leg("base", corner, on_final, cross), Leg("final", on_final, threshold, turn_at))
                return Plan(runway, None, final_nm, (*legs, *turn))
        legs.append(Leg("arrival", a, b, length))
    last = locate(*points[-1], threshold, course_true)
    onto_final = last.cross_nm <= CLOSE_NM and last.along_nm >= final_nm - LATEST_JOIN_NM
    stage = "intercept" if onto_final else None
    return Plan(runway, stage, final_nm, (*legs, *pattern(points[-1], threshold, course_true, final_nm, stage)))


def via_fix(
    runway: str, route: list[tuple[float, float]], published: list[tuple[float, float]], threshold: tuple[float, float],
    final_nm: float, direct: bool,
) -> Plan:  # fmt: skip
    """The plan of an aircraft cleared for an approach from one of its initial fixes. `route`: where it is, then
    the way to the fix (the fix alone when it is sent direct, else what is left of its arrival, which ends there).
    `published`: the approach's legs from the fix to the last fix before the runway. Nobody vectors this aircraft:
    the plan is the published track, curved legs taken as straight lines between their fixes."""
    to_fix = tuple(
        Leg("direct" if direct else "arrival", a, b, distance_nm(*a, *b)) for a, b in itertools.pairwise(route) if a != b
    )
    rest = [route[-1], *published, threshold]
    legs = tuple(Leg("approach", a, b, distance_nm(*a, *b)) for a, b in itertools.pairwise(rest) if a != b)
    return Plan(runway, "procedure", final_nm, (*to_fix, *legs))
