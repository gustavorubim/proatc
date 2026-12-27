"""One plan for the way in: the legs an arrival still has to fly, in order, from where it is to the runway.

The engine worked the way in out four times over, each for its own purpose: the miles to run round the pattern
(`vectors.miles_to_run`), the rest of an arrival that is being flown (`ifr._arrival_ahead`), the miles an arrival
adds for the centre's descent (`ifr._extra_track_nm`), and every way the aircraft may still be taken, for the
minimum sector altitude (`ifr._way_in`). They agreed because each was written to, not because they were one thing.
Here they are one thing: legs, each with its kind, its ends and its miles. Plain data and plain arithmetic, the
same for the same situation, so that replays hold.

- `Plan`: the path the controller intends, from where the aircraft is to the runway. `vectored` for an aircraft
  on headings, `on_arrival` for one left on its arrival (STAR), `via_fix` for one that flies its approach from an
  initial fix.
- `counted`: the path the centre counts the miles of, before anyone has turned the aircraft: the arrival from a
  circle round the airport, and the pattern from its end.
- `Ways`: every leg the aircraft may still be taken along, for the floors. Where a base leg will be turned is not
  decided until it is turned.

The rules that decide (whether an aircraft is left on its arrival, what the floor is, what is said) are in `ifr`.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

from .navdata import bearing, distance_nm
from .vectors import BASE_BEYOND_NM, CLOSE_NM, LATEST_JOIN_NM, Position, joins_at, locate, pattern_miles, place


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
        """The miles still to fly to the runway."""
        return miles(self.legs)

    def note(self) -> dict:
        """For the journal: short enough to be written with every trace."""
        return {
            "runway": self.runway,
            "stage": self.stage,
            "final_nm": round(self.final_nm, 1),
            "to_run_nm": round(self.to_run_nm, 1),
            "legs": [[leg.kind, round(leg.miles, 1), round(leg.end[0], 4), round(leg.end[1], 4)] for leg in self.legs],
        }


def miles(legs: tuple[Leg, ...]) -> float:
    """The miles of these legs. Added up one after another: `sum` rounds differently from one version of Python
    to another, and a replay must give the same miles."""
    total = 0.0
    for leg in legs:
        total += leg.miles
    return total


def track(points: list[tuple[float, float]]) -> tuple[Leg, ...]:
    """The legs of a track through these points: an arrival (STAR), or what is left of one."""
    return tuple(Leg("arrival", a, b, distance_nm(*a, *b)) for a, b in itertools.pairwise(points))


def _between(a: tuple[float, float], b: tuple[float, float], part: float) -> tuple[float, float]:
    """The place this part of the way from `a` to `b`."""
    return a[0] + part * (b[0] - a[0]), a[1] + part * (b[1] - a[1])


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
    lengths = pattern_miles(position, final_nm, stage)
    ends = itertools.pairwise(corners)
    return tuple(Leg(kind, start, end, length) for (kind, length), (start, end) in zip(lengths, ends, strict=True))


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
                base = Leg("base", a, place(threshold, course_true, start.along_nm), start.cross_nm)
                turn = (base, Leg("final", base.end, threshold, start.along_nm))
                return Plan(runway, None, final_nm, (*legs, *turn))
            if end.along_nm >= turn_at:
                part = (turn_at - start.along_nm) / (end.along_nm - start.along_nm)
                cross = start.cross_nm + part * (end.cross_nm - start.cross_nm)
                corner = _between(a, b, part)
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


def counted(
    path: list[tuple[float, float]], centre: tuple[float, float], from_nm: float, threshold: tuple[float, float] | None,
    course_true: float | None, final_nm: float,
) -> tuple[tuple[Leg, ...], float] | None:  # fmt: skip
    """The path the centre counts the miles of for an arrival (STAR), before the aircraft has been turned: along
    the arrival from where it comes within `from_nm` of the airport, then round the pattern to the runway (straight
    onto final from an arrival that ends lined up with it), or straight to the airport when no runway is known.
    With it, the straight line it is set against: `from_nm`, or the distance of the arrival's first point when it
    begins closer in. None for an arrival that ends further out: where such a flight will be turned is not known."""
    out = [distance_nm(*point, *centre) for point in path]
    outside = [index for index, away in enumerate(out) if away >= from_nm]
    if outside and outside[-1] == len(path) - 1:
        return None
    legs: tuple[Leg, ...] = ()
    if outside:
        last = outside[-1]  # the leg from this point crosses the circle: counted from where it does
        share = (from_nm - out[last + 1]) / (out[last] - out[last + 1])
        crosses = _between(path[last + 1], path[last], share)
        legs = (Leg("arrival", crosses, path[last + 1], distance_nm(*path[last], *path[last + 1]) * share),)
        straight, rest = float(from_nm), path[last + 1 :]
    else:
        straight, rest = out[0], path  # the arrival begins closer in: counted from its first point
    legs += track(rest)
    if threshold is None or course_true is None:
        return (*legs, Leg("direct", rest[-1], centre, out[-1])), straight
    end = locate(*rest[-1], threshold, course_true)
    lined_up = end.cross_nm <= CLOSE_NM and end.along_nm > 0
    return (*legs, *pattern(rest[-1], threshold, course_true, final_nm, "intercept" if lined_up else None)), straight


@dataclass(frozen=True)
class Ways:
    """Every leg an aircraft may still be taken along from where it is to the runway: the rest of its arrival if
    it is on one, then a downwind leg on its side out to where the longest final is turned onto, a base leg from
    anywhere along that, a straight or slanting line to final from out on the approach side, and final in to where
    the shortest one is joined. Further in the aircraft is on the approach, at the altitudes it publishes.

    An aircraft close to the runway's extended centreline may yet be taken round either side of the airport: it
    has the legs of both."""

    route: tuple[tuple[float, float], ...]  # where it is, then the waypoints of its arrival still ahead
    # Each leg from the end of that: its kind, and where it begins and ends in the runway's frame of reference,
    # (miles out, miles off the centreline).
    legs: tuple[tuple[str, tuple[float, float], tuple[float, float]], ...]
    sides: tuple[str, ...]
    threshold: tuple[float, float]
    course_true: float

    def positions(self, every_nm: float) -> list[tuple[float, float]]:
        """Places along all of them, this often."""
        points: list[tuple[float, float]] = []
        for first, second in itertools.pairwise(self.route):
            steps = max(int(distance_nm(*first, *second) / every_nm), 1)
            for step in range(steps):
                points.append(
                    (first[0] + (second[0] - first[0]) * step / steps, first[1] + (second[1] - first[1]) * step / steps)
                )
        for _, (out, off), (out_to, off_to) in self.legs:
            steps = max(int(math.hypot(out_to - out, off_to - off) / every_nm), 1)
            for step in range(steps + 1):
                at = out + (out_to - out) * step / steps, off + (off_to - off) * step / steps
                points += [place(self.threshold, self.course_true, *at, side) for side in self.sides]
        return points


def ways(
    route: list[tuple[float, float]], threshold: tuple[float, float], course_true: float, shortest_nm: float, longest_nm: float,
    drifts_to_nm: float, base_every_nm: float,
) -> Ways:  # fmt: skip
    """The ways in from the end of `route` (where the aircraft is, then what is left of its arrival), for finals
    joined between `shortest_nm` and `longest_nm` out. An aircraft closer to the centreline than `drifts_to_nm` is
    taken that far off it for its downwind leg; a base leg is looked at every `base_every_nm` along the downwind."""
    start: Position = locate(*route[-1], threshold, course_true)
    along, cross = start.along_nm, start.cross_nm
    nearest = shortest_nm + BASE_BEYOND_NM  # the closest in a base leg is turned
    furthest = longest_nm + BASE_BEYOND_NM
    legs = []
    if along < furthest:
        wide = cross if along >= nearest else max(cross, drifts_to_nm)
        legs.append(("downwind", (along, cross), (furthest, wide)))
        turn = max(along, nearest)
        while turn <= furthest:
            legs.append(("base", (turn, wide), (turn, 0.0)))
            turn += base_every_nm
    if along >= nearest:
        legs += [("intercept", (along, cross), (join, 0.0)) for join in (along, (along + shortest_nm) / 2, shortest_nm)]
    legs.append(("final", (max(along, furthest), 0.0), (shortest_nm, 0.0)))
    sides = ("left", "right") if cross < drifts_to_nm else (start.side,)
    return Ways(tuple(route), tuple(legs), sides, threshold, course_true)
