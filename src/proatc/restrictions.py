"""Level restrictions along the STAR.

A STAR's legs carry altitudes at some of its waypoints (cross INPIP at FL260, INREV at
FL200, TARTN at FL70). The centre uses them to descend the flight: each restriction is
issued as "descend flight level two six zero, level by Inpip" when a three degree path to
it begins, and the controller says so if the waypoint is crossed well above the level.
Waypoint positions come from navfix.py; a STAR whose waypoints cannot be placed falls back
to the plain step descent in ifr.py.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from .navdata import Airport, distance_nm
from .procedures import Procedure

if TYPE_CHECKING:
    from .engine import Engine, Flight
    from .simstate import SimState

PASSING_NM = 5  # this close to a waypoint counts as crossing it
LATE_FT = 700  # how far above the restriction at the waypoint before the controller says so
EARTH_NM = 3440.065  # the radius of the earth
RUN_IN_NM = 10  # level this far before the waypoint
# Outside the contiguous United States the descent from the cruise is given no sooner than it takes to read it back and
# start down, and at a waypoint to be crossed slow, or low, with the miles that takes as well (see `ifr.AHEAD_NM`).
AHEAD_NM = 4
SLOW_DOWN_NM = 4
SLOW_BELOW_FT = 10000  # at or below this an aircraft has slowed to 250 knots
# The steepest a jet is asked to come down between two restrictions: the steeper quarter of real descents (US jet
# arrivals between their level-offs, adsb.lol, five days: 320 to 330 ft a track mile from 6,000 ft above the field up).
# Two restrictions that ask for more, one after the other, are given together (`next_due`).
STEEPEST_FT_PER_NM = 330


@dataclass
class Constraint:
    fix: str
    lat: float
    lon: float
    descr: str  # "" at, "-" at or below, "+" at or above, "B" between
    altitude_ft: int  # for "B" on an arrival, the level given in its window (`window_level_ft`)
    issued: bool = False
    passed: bool = False
    floor_ft: int | None = None  # for "B", the lower limit
    speed_kt: int | None = None  # a speed limit at the fix
    speed_said: bool = False  # the speed limit was said on its own, at a waypoint that asked for no descent
    notice_nm: float = 0.0  # how far before the waypoint it was said: said too close in, it is not held against the pilot
    covered: bool = False  # passed over by a descent given to a restriction after it: not said, not held against the pilot
    top_ft: int | None = None  # for "B" on an arrival, the window's upper limit: within it, the restriction is met

    def met_at(self, feet: float) -> bool:
        """A window the aircraft is already within: it asks for no descent. Dulles's GIBBZ6 asks for FL220 to 17,000 ft
        by GYSLO and FL190 to 15,000 by BBONE; given FL190 by GYSLO, an aircraft is within BBONE's window already, and
        "one seven thousand, level by Bbone" was a step of its own that real controllers do not give."""
        return self.top_ft is not None and self.floor_ft is not None and self.floor_ft - 100 <= feet <= self.top_ft + 100

    @property
    def upper(self) -> bool:
        """Whether the aircraft must be at or below the altitude here (at, at or below, between)."""
        return self.descr in ("", "@", "-", "B")

    @property
    def lower_ft(self) -> int | None:
        """The altitude the aircraft must be at or above here, if any."""
        if self.descr == "+":
            return self.altitude_ft
        if self.descr == "B":
            return self.floor_ft
        return self.altitude_ft if self.descr in ("", "@") else None

    def miles(self, raw: SimState) -> float:
        return distance_nm(raw["lat"], raw["lon"], self.lat, self.lon)


def _legs(procedure: Procedure, kind: str, runway: str | None, route: list[str] | None) -> tuple:
    """The legs as flown for this runway and route; every leg of the procedure when that cannot be worked out."""
    flown = procedure.chain(kind, runway, route or [])
    if any(leg.fix for leg in flown):
        return flown, True
    return [leg for legs in procedure.transitions.values() for leg in legs], False


def path(engine: Engine, procedure: Procedure, kind: str, airport: Airport, runway: str | None, route: list[str] | None) -> list:
    """The procedure's track over the ground: the positions of its fixes in the order flown."""
    return [(lat, lon) for _, lat, lon in named_path(engine, procedure, kind, airport, runway, route)]


def named_path(
    engine: Engine, procedure: Procedure, kind: str, airport: Airport, runway: str | None, route: list[str] | None
) -> list[tuple[str, float, float]]:
    """The same track as (fix, lat, lon): the waypoints a flight that has left it can be sent back to."""
    if not engine.navfix:
        return []
    flown, ordered = _legs(procedure, kind, runway, route)
    if not ordered:
        return []
    points: list[tuple[str, float, float]] = []
    for leg in flown:
        position = engine.navfix.position(leg.fix, airport.lat, airport.lon, 300) if leg.fix else None
        if position and (not points or position != points[-1][1:]):
            points.append((leg.fix, *position))
    return points


def published(procedure: Procedure, kind: str, runway: str | None, route: list[str] | None) -> dict[str, dict[str, int]]:
    """What the chart prints beside each waypoint flown, for the map: "above" and "below" in feet (the same for an "at"),
    "kt" for a speed. As published: what a controller has cancelled or replaced since is still there."""
    flown, ordered = _legs(procedure, kind, runway, route)
    found: dict[str, dict[str, int]] = {}
    for leg in flown if ordered else []:
        limit: dict[str, int] = {}
        upper, lower = leg.altitude_ft, leg.altitude2_ft
        if leg.alt_descr in ("", "@") and upper:
            limit = {"above": upper, "below": upper}
        elif leg.alt_descr == "+" and upper:
            limit = {"above": upper}
        elif leg.alt_descr == "-" and upper:
            limit = {"below": upper}
        elif leg.alt_descr == "B":
            limit = {name: feet for name, feet in (("above", lower), ("below", upper)) if feet}
        if leg.speed_kt:
            limit["kt"] = leg.speed_kt
        if leg.fix and limit:
            found.setdefault(leg.fix, limit)
    return found


NO_LEVEL_FT = 60000  # the level of a restriction that is a speed limit only: above any aircraft, it asks for no descent


def build(
    engine: Engine, star: Procedure, destination: Airport, runway: str | None = None, route: list[str] | None = None
) -> list:
    """The STAR's level and speed restrictions in the order they are flown, for waypoints that can be placed.

    Only the legs for the filed route and the landing runway count, so a restriction that belongs
    to another runway's part of the arrival is not issued."""
    if not engine.navfix:
        return []
    flown, ordered = _legs(star, "STAR", runway, route)
    found: dict[str, Constraint] = {}
    for leg in flown:
        wanted = (leg.altitude_ft and leg.alt_descr != "+") or leg.speed_kt
        if not leg.fix or not wanted or leg.fix in found:
            continue
        position = engine.navfix.position(leg.fix, destination.lat, destination.lon, 300)
        if position:
            # A speed limit with no level, or with only an 'at or above', asks for no descent.
            level = leg.altitude_ft if leg.altitude_ft and leg.alt_descr != "+" else NO_LEVEL_FT
            window = level < NO_LEVEL_FT and leg.alt_descr == "B" and leg.altitude2_ft
            found[leg.fix] = Constraint(
                leg.fix, position[0], position[1], leg.alt_descr if level < NO_LEVEL_FT else "+",
                window_level_ft(leg.altitude_ft, leg.altitude2_ft) if window else level,
                floor_ft=leg.altitude2_ft, speed_kt=leg.speed_kt, top_ft=leg.altitude_ft if window else None,
            )  # fmt: skip
    if ordered:
        return list(found.values())
    # Flown from far to near: the further from the airport, the earlier.
    return sorted(found.values(), key=lambda c: -distance_nm(c.lat, c.lon, destination.lat, destination.lon))


def window_level_ft(upper: int, lower: int) -> int:
    """The level given for a "between" restriction: the middle of its window, rounded down to a level that can be
    said (to 500 ft, or to a thousand at flight levels), and never below its lower limit. Real arrivals cross these
    windows at their middle: 440 of them at US airports, crossed by 20 or more tracks each (adsb.lol, five days), at a
    median of 0 ft from it, the middle half between a tenth and three quarters of the way up. Given at its upper
    limit, a wide window left the aircraft high: Indianapolis's SNKPT2 asks for 15,000 to 11,500 ft by BABNE, where
    real flights cross at 12,900, and the aircraft given 15,000 reached approach 2,000 ft above them."""
    middle = (upper + lower) / 2
    step = 1000 if middle >= 18000 else 500
    return int(max(lower, min(upper, math.floor(middle / step) * step)))


def bottom_ft(
    engine: Engine, star: Procedure, destination: Airport, runway: str | None, route: list[str] | None, raw: SimState
) -> int | None:
    """The lowest altitude the arrival publishes at a waypoint still ahead: what "descend via" clears down to. An
    "at or above" counts (it is how low the arrival may be flown there), and of a "between" its lower limit. None
    when it publishes none ahead, or the legs flown for this runway and route cannot be told apart from the rest:
    there is then nothing to descend via, and the descent is the controller's to give."""
    if not engine.navfix or "lat" not in raw:
        return None
    flown, ordered = _legs(star, "STAR", runway, route)
    if not ordered:
        return None
    to_go = distance_nm(raw["lat"], raw["lon"], destination.lat, destination.lon)
    lowest = None
    for leg in flown:
        position = engine.navfix.position(leg.fix, destination.lat, destination.lon, 300) if leg.fix and leg.altitude_ft else None
        if not position or leg.alt_descr == "-":
            continue  # an "at or below" says how high, not how low
        here = distance_nm(raw["lat"], raw["lon"], *position)
        if here > PASSING_NM and to_go < distance_nm(*position, destination.lat, destination.lon) - PASSING_NM:
            continue  # behind the aircraft
        level = leg.altitude2_ft if leg.alt_descr == "B" and leg.altitude2_ft else leg.altitude_ft
        lowest = level if lowest is None else min(lowest, level)
    return lowest


def floor_at_ft(
    engine: Engine, star: Procedure, destination: Airport, runway: str | None, route: list[str] | None, at: tuple[float, float]
) -> int | None:
    """The lowest altitude the arrival publishes at the waypoint at this point: an "at", an "at or above", or the lower
    limit of a "between". None when the waypoint publishes none there, or the legs flown cannot be told apart."""
    if not engine.navfix:
        return None
    flown, ordered = _legs(star, "STAR", runway, route)
    if not ordered:
        return None
    for leg in flown:
        if not leg.fix or not leg.altitude_ft or leg.alt_descr == "-":
            continue
        position = engine.navfix.position(leg.fix, destination.lat, destination.lon, 300)
        if position and distance_nm(*position, *at) <= 1.0:
            return leg.altitude2_ft if leg.alt_descr == "B" and leg.altitude2_ft else leg.altitude_ft
    return None


def build_sid(
    engine: Engine, sid: Procedure, airport: Airport, runway: str | None = None, route: list[str] | None = None
) -> list:
    """The SID's crossing restrictions that can be placed, in the order flown: at or above, at or below, at, between."""
    if not engine.navfix:
        return []
    flown, ordered = _legs(sid, "SID", runway, route)
    found: dict[str, Constraint] = {}
    for leg in flown:
        if not leg.fix or not (leg.altitude_ft or leg.speed_kt) or leg.fix in found:
            continue
        if not ordered and leg.alt_descr != "+":
            continue  # without knowing which legs are flown, only the 'at or above' crossings are safe to judge
        position = engine.navfix.position(leg.fix, airport.lat, airport.lon, 80)
        if position:
            found[leg.fix] = Constraint(
                leg.fix, position[0], position[1], leg.alt_descr if leg.altitude_ft else "+", leg.altitude_ft or 0,
                issued=True, floor_ft=leg.altitude2_ft, speed_kt=leg.speed_kt,
            )  # fmt: skip
    if ordered:
        return list(found.values())
    return sorted(found.values(), key=lambda c: distance_nm(c.lat, c.lon, airport.lat, airport.lon))


def climb_through(flight: Flight, target: int) -> None:
    """A climb to `target` cancels the SID's 'at or below' crossings still ahead that are lower: 'at or above' and a speed
    limit stand. New ones take their place, so that a climb never heard on the radio can be taken back."""
    flight.sid_constraints = flight.sid_constraints and [
        each
        if each.passed or not (each.upper and each.altitude_ft < target)
        else replace(each, descr="+", altitude_ft=each.lower_ft or 0, floor_ft=None)
        for each in flight.sid_constraints
    ]


@dataclass
class LegGap:
    """Where the aircraft is against one leg of a track."""

    index: int  # the leg from points[index] to points[index + 1]
    along: float  # how far along it the aircraft is abeam: 0 at its start, 1 at its end, outside those beyond it
    gap_nm: float  # how far to the side of its line
    right: bool  # to the right of it, looking along it
    away_nm: float  # how far from the nearest point of the leg itself


def _vector(lat: float, lon: float) -> tuple[float, float, float]:
    """A place on the earth as a direction from its middle."""
    lat, lon = math.radians(lat), math.radians(lon)
    return math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)


def leg_gaps(points: list[tuple[float, float]], lat: float, lon: float) -> list[LegGap]:
    """The aircraft against every leg of a track, each leg the shortest way between its ends, as it is flown. (A
    straight line on a flat map is four miles from that in the middle of a 300 mile leg.) The one measure of how far
    off a track an aircraft is: the controller's watch (`off_track_nm`) and the map's readout both read it."""
    here = _vector(lat, lon)
    found = []
    for index, (start, end) in enumerate(zip(points, points[1:])):
        a, b = _vector(*start), _vector(*end)
        # The leg's plane through the middle of the earth: an aircraft off the leg is off the plane.
        nx, ny, nz = a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]
        size = math.sqrt(nx * nx + ny * ny + nz * nz)
        to_start, to_end = distance_nm(lat, lon, *start), distance_nm(lat, lon, *end)
        if size < 1e-9:  # two waypoints at one place
            found.append(LegGap(index, 0.0, to_start, False, to_start))
            continue
        nx, ny, nz = nx / size, ny / size, nz / size
        side = here[0] * nx + here[1] * ny + here[2] * nz  # above the plane is to the left, looking along the leg
        gap = abs(math.asin(max(-1.0, min(1.0, side)))) * EARTH_NM
        ahead = (ny * a[2] - nz * a[1], nz * a[0] - nx * a[2], nx * a[1] - ny * a[0])  # along the leg, at its start
        turned = math.atan2(sum(p * q for p, q in zip(here, ahead)), sum(p * q for p, q in zip(here, a)))
        along = turned / math.atan2(size, sum(p * q for p, q in zip(a, b)))
        away = gap if 0.0 <= along <= 1.0 else min(to_start, to_end)
        found.append(LegGap(index, along, gap, side < 0, away))
    return found


def off_track_nm(points: list[tuple[float, float]], lat: float, lon: float) -> float | None:
    """How far the aircraft is from the nearest part of a track, or None beyond its ends."""
    abeam = [leg.gap_nm for leg in leg_gaps(points, lat, lon) if 0.0 <= leg.along <= 1.0]
    return min(abeam) if abeam else None


def update_passed(constraints: list[Constraint], raw: SimState, destination: Airport) -> Constraint | None:
    """Mark waypoints the aircraft has crossed or gone beyond. Returns one crossed just now, if any."""
    to_go = distance_nm(raw["lat"], raw["lon"], destination.lat, destination.lon)
    crossed = None
    for constraint in constraints:
        if constraint.passed:
            continue
        beyond = to_go < distance_nm(constraint.lat, constraint.lon, destination.lat, destination.lon) - PASSING_NM
        if constraint.miles(raw) <= PASSING_NM:
            constraint.passed, crossed = True, constraint
        elif beyond:
            constraint.passed = True
    return crossed


def next_ahead(constraints: list[Constraint], feet: float) -> Constraint | None:
    """The next restriction that asks for a descent. One already given sets the pace until its waypoint is crossed.
    One at or above the aircraft asks for nothing and holds nothing back, whether or not it has a speed limit: that
    is said on its own (`speed_ahead`), and the descent to the restriction after it starts when its own path does."""
    for constraint in constraints:
        if constraint.passed or constraint.covered:
            continue
        if constraint.issued:
            return constraint
        if constraint.altitude_ft >= feet - 500 or constraint.met_at(feet):
            continue
        return constraint
    return None


def speed_ahead(constraints: list[Constraint], feet: float) -> Constraint | None:
    """The next speed limit to say on its own: at a waypoint that asks for no descent, and not said yet. A waypoint
    that asks for a descent has its speed limit in the descent clearance."""
    for constraint in constraints:
        if constraint.passed or constraint.issued or constraint.speed_said or not constraint.speed_kt:
            continue
        if constraint.covered or constraint.altitude_ft >= feet - 500 or constraint.met_at(feet):
            return constraint
    return None


def due(constraint: Constraint, raw: SimState, feet: float, close: bool = False) -> bool:
    """Time to start down: a three degree path (300 ft a mile) plus a level run-in."""
    return ahead_nm(constraint, raw, feet) <= (run_in_nm(constraint) + AHEAD_NM if close else RUN_IN_NM)


def ahead_nm(constraint: Constraint, raw: SimState, feet: float) -> float:
    """How many miles are left before a three degree path down to the waypoint begins."""
    return constraint.miles(raw) - (feet - constraint.altitude_ft) / 300


def run_in_nm(constraint: Constraint) -> int:
    """How far before the waypoint a descent from the cruise is to be level, outside the contiguous United States."""
    slow = bool(constraint.speed_kt) or constraint.altitude_ft <= SLOW_BELOW_FT
    return SLOW_DOWN_NM if slow else 0


def next_due(constraints: list[Constraint], raw: SimState, feet: float, close: bool = False) -> Constraint | None:
    """The restriction to give now, or None. The next that asks for a descent (`next_ahead`), when its descent is due
    (`due`); and a later one instead when waiting for the waypoint before it would ask for more than
    `STEEPEST_FT_PER_NM` after it, and its own descent is due. Given one at a time, each only once the last is crossed,
    two close restrictions ask for more than a jet does (Dallas's VKTRY2: FL300 by BELFR, then FL190 by LETNN 30 miles
    on, 370 ft a mile). Only while every restriction before it allows it: an aircraft starting down now at 300 ft a
    mile is still above that one's floor at its waypoint. The ones passed over are `covered`.
    `close`: given no sooner than it is needed (`AHEAD_NM`), not `RUN_IN_NM` ahead of the path."""
    first = next_ahead(constraints, feet)
    if first is None:
        return None
    ahead = [constraint for constraint in constraints if not constraint.passed]
    chain = [first]
    for later in ahead[ahead.index(first) + 1 :]:
        if later.altitude_ft >= NO_LEVEL_FT:
            continue  # a speed limit only
        last = chain[-1]
        between = distance_nm(last.lat, last.lon, later.lat, later.lon)
        if last.top_ft is None and last.altitude_ft - later.altitude_ft <= STEEPEST_FT_PER_NM * between:
            break  # there is room after the waypoint before it: its turn comes then
        # A window before it can be crossed anywhere within it: the later one may be given in its place, when due and
        # when the window allows it (`_allows`). Given window by window at their middles, Washington National's
        # CAPSS4 was five descents of 2,500 to 4,000 ft where real controllers give two or three.
        chain.append(later)
    # One passed over by a descent given to a later waypoint is not given after it: that would send the aircraft back
    # up (Los Angeles's BIGBR3: 15,500 ft by TOLLA, then "flight level two one zero, level by Kaoss").
    open_ = [
        constraint
        for constraint in chain
        if not (constraint.covered or constraint.issued or constraint.altitude_ft >= feet - 500 or constraint.met_at(feet))
    ]
    # The lowest that every restriction before it allows, once its own descent or one before it is due: real
    # controllers give few descents and large ones.
    for at, constraint in reversed(list(enumerate(open_))):
        if not any(due(earlier, raw, feet, close) for earlier in open_[: at + 1]):
            continue
        if all(
            earlier.covered or _allows(earlier, raw, feet, constraint.altitude_ft) for earlier in ahead[: ahead.index(constraint)]
        ):
            return constraint
    return None


def _allows(constraint: Constraint, raw: SimState, feet: float, level: float) -> bool:
    """Whether a descent to `level`, given for a later waypoint, keeps the aircraft above this restriction's floor at
    its waypoint. A level at or above the floor always does: Baltimore's ANTHM5 asks for FL180 to 15,000 ft by BUBBI
    and 15,000 at or below by SHEPH, one descent, not "one six thousand five hundred, level by Bubbi" first."""
    floor = constraint.lower_ft
    return floor is None or floor >= NO_LEVEL_FT or level >= floor or feet - 300 * constraint.miles(raw) >= floor


def late(constraint: Constraint, feet: float, miles: float = 0.0) -> bool:
    """Whether a level given is missed. A waypoint counts as crossed `PASSING_NM` before it: an aircraft on its way
    down is still to lose what it can in the `miles` left to it, and is not told that it was to be level by then."""
    top = (constraint.top_ft or constraint.altitude_ft) + LATE_FT
    return constraint.issued and constraint.upper and feet > top + 300 * miles
