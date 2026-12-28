"""The flight plan as the traffic map draws it, and how the aircraft is following it.

The points are every waypoint from the departure airport to the destination: the SID, the filed route with its
airways expanded (`Engine.route`), the STAR, and the approach once an approach controller has given one. Before
the clearance the SID is the one the plan files, as delivery would choose it; from the clearance on it is the one
that was given. The same holds for the arrival. Nothing here changes the flight: it only reads it.

The window is sent the points once, when it asks (`map_route`), and again only when they change: with every
position it gets no more than which waypoint is next, how far it is, and how far off the track the aircraft is.
That distance is measured by `restrictions.leg_gaps`, as the controller's own watch on the track is.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from . import restrictions
from .navdata import bearing, distance_nm
from .procedures import choose_sid, choose_star, route_fixes

if TYPE_CHECKING:
    from typing import Any

    from .engine import Engine
    from .navdata import Airport
    from .restrictions import LegGap
    from .simstate import SimState

LEGS_AHEAD = 3  # the leg being flown is looked for among this many, from the one last flown
SOONER_NM = 0.05  # the next leg is the one being flown once it is this much nearer than the one before it
AS_NEAR_NM = 2.0  # legs within this of the nearest are as near as it: two that lie over each other, bent or not
ALONG_DEG, AGAINST_DEG = 60, 120  # pointing within this of a leg is flying it; beyond this, flying away from it
ELSEWHERE_NM = 3.0  # the aircraft is taken to be on another part of the route only when that is this much nearer
PARKED_AT_NM = 5  # an aircraft parked this close to an airport is at it
NO_RUNWAY = "-"  # a runway no procedure names: the part of a SID that depends on the runway is left out
AIRPORT, SID, ROUTE, STAR, APPROACH, RUNWAY, START = "airport", "sid", "route", "star", "approach", "runway", "start"
VECTORED = ("downwind", "base", "intercept")  # stages of an arrival flown on headings

Point = tuple[str, float, float, str]  # name, latitude, longitude, what part of the route it belongs to


def _joined(path: list[Point], part: list[Point]) -> list[Point]:
    """`path` with `part` after it. Where the two share a waypoint (a SID ends at the route's first, a STAR begins
    at one of its last) they are joined there, and what the path had after it is left out."""
    names = {point[0]: index for index, point in enumerate(path)}  # the last place each name is on the path
    for index, point in enumerate(part):
        if point[0] and point[0] in names and path[names[point[0]]][3] != AIRPORT:
            return [*path[: names[point[0]]], *part[index:]]
    return [*path, *part]


def _sid(engine: Engine, origin: Airport | None, fixes: list[str]) -> list:
    """The departure's waypoints: as cleared, or before the clearance as the plan files it."""
    flight, plan = engine.flight, engine.flight.plan
    if flight.sid_constraints is not None:  # the clearance has been given, with a SID or without one
        return list(flight.sid_fixes)
    if origin is None:
        return []
    assert plan is not None, "route_points begins with a plan"
    runway = engine._planned_runway(origin, "departure")
    sid = choose_sid(engine.procedures(origin.ident), runway, plan.route, plan.sid)
    return restrictions.named_path(engine, sid, "SID", origin, runway or NO_RUNWAY, fixes) if sid else []


def _star(engine: Engine, destination: Airport, fixes: list[str]) -> list:
    """The arrival's waypoints: the ones the centre descends the flight along, or will."""
    flight, plan = engine.flight, engine.flight.plan
    if flight.constraints is not None:  # looked up already (ifr._star)
        return list(flight.star_fixes)
    assert plan is not None, "route_points begins with a plan"
    star = choose_star(engine.procedures(destination.ident), plan.route, plan.star)
    return restrictions.named_path(engine, star, "STAR", destination, plan.arrival_runway, fixes) if star else []


def _approach(engine: Engine, destination: Airport) -> list[Point]:
    """The approach an approach controller has given: its legs from the initial fix it was cleared via, or its
    final segment when it is flown on vectors, and the runway."""
    from .ifr import procedure_fixes

    arrival = engine.flight.arrival
    if arrival is None or arrival.airport != destination.ident:
        return []
    legs = procedure_fixes(engine, arrival.procedure, arrival.via, destination) if arrival.procedure else []
    return [*((name, lat, lon, APPROACH) for name, lat, lon in legs), (f"RW{arrival.flown}", *arrival.threshold, RUNWAY)]


def route_points(engine: Engine, raw: SimState) -> list[Point]:
    """The whole route in the order it is flown; empty without a plan. With a destination and no route, the
    departure airport and the destination. Called with the engine's lock held."""
    flight, plan = engine.flight, engine.flight.plan
    if plan is None or not plan.destination:
        return []
    origin = engine.db.airport(plan.origin or flight.origin_ident or "")
    if origin is None and flight.origin:
        # A plan that names only its destination: the flight leaves from the airport it was first seen parked at.
        origin = next((airport for _, airport in engine.db.nearest(*flight.origin, PARKED_AT_NM, 1)), None)
    destination = engine.db.airport(plan.destination)
    fixes = route_fixes(plan.route)
    path: list[Point] = []
    if flight.diverted_at and origin and destination and origin.ident == destination.ident:
        # Back to where it took off: the way there begins where it turned back, not at the airport it ends at.
        path.append(("", *flight.diverted_at, START))
    elif origin is not None:
        path.append((origin.ident, origin.lat, origin.lon, AIRPORT))
    elif flight.origin:
        path.append(("", flight.origin[0], flight.origin[1], START))  # where the aircraft was first seen parked
    if not flight.diverted_at:  # sent elsewhere from the air: its way there begins with no departure
        path = _joined(path, [(name, lat, lon, SID) for name, lat, lon in _sid(engine, origin, fixes)])
    # The engine works the route out once and keeps it for the controllers, from the departure airport or else from
    # where it last saw the aircraft: not asked for before it knows either, or it would keep a route found from nowhere.
    placed = flight.route_points is not None or engine.db.airport(plan.origin or "") or "lat" in engine.last_raw
    path = _joined(path, [(name, lat, lon, ROUTE) for name, lat, lon in (engine.route() if placed else [])])
    if destination is not None:
        path = _joined(path, [(name, lat, lon, STAR) for name, lat, lon in _star(engine, destination, fixes)])
        approach = _approach(engine, destination)
        path = _joined(path, approach or [(destination.ident, destination.lat, destination.lon, AIRPORT)])
    shown: list[Point] = []
    for name, lat, lon, kind in path:
        point = (name, round(lat, 5), round(lon, 5), kind)
        if not shown or point[1:3] != shown[-1][1:3]:
            shown.append(point)
    return shown if len(shown) > 1 else []


def route_id(points: list[Point]) -> str:
    """A name for these points: the window asks for them again when it changes."""
    return hashlib.sha256(json.dumps(points).encode()).hexdigest()[:12]


def _leg(points: list[Point], lat: float, lon: float, last: int | None, heading: float | None = None) -> LegGap | None:
    """The leg the aircraft is flying. From the one it was last on, the legs are taken in order: the next one once
    the aircraft is abeam the end of this one, or nearer to the next (a turn begun before the waypoint), so that a
    route that turns back over itself is followed out and then back. The nearest leg of all is taken instead when
    there is none before, or when that one is plainly somewhere else: a plan loaded in flight, a shortcut, an
    aircraft moved in the sim. Of legs as near as each other, the one that goes the way the aircraft is going
    (`heading`, in flight), else the earliest."""
    gaps = restrictions.leg_gaps([point[1:3] for point in points], lat, lon)
    if not gaps:
        return None
    nearest = min(leg.away_nm for leg in gaps)
    near = [leg for leg in gaps if leg.away_nm <= nearest + AS_NEAR_NM]

    def off(leg: LegGap) -> float:
        """How far from the leg's direction the aircraft is pointing; nothing when that is not known."""
        if heading is None:
            return 0.0
        start, end = points[leg.index], points[leg.index + 1]
        # The way to its end from here; from beyond that end, the way the leg goes.
        course = bearing(lat, lon, *end[1:3]) if 0.0 <= leg.along < 0.98 else bearing(*start[1:3], *end[1:3])
        return abs((course - heading + 180) % 360 - 180)

    anywhere = min(near, key=off)  # of legs equally well pointed along, or with no heading known, the earliest
    if last is None or last >= len(gaps):
        return anywhere

    here = gaps[last]
    for following in gaps[last + 1 : last + LEGS_AHEAD]:
        if here.along < 1.0 and following.away_nm >= here.away_nm - SOONER_NM:
            # Not yet abeam the waypoint, and no nearer to the leg after it. It has still been turned onto when it
            # lies as near (a course reversal: back along the leg just flown) and the aircraft is flying it.
            turned = following.away_nm <= here.away_nm + AS_NEAR_NM and off(following) < ALONG_DEG and off(here) > AGAINST_DEG
            if not turned:
                break
        here = following
    return here if here.away_nm <= anywhere.away_nm + ELSEWHERE_NM else anywhere


def _distance(miles: float) -> float:
    """As the map writes it: tenths close in, whole miles further out."""
    return round(miles, 1) if miles < 20 else float(round(miles))


class RouteMap:
    """The route for one session's map: the points last worked out, and which leg the aircraft was last on."""

    def __init__(self) -> None:
        self.id = ""
        self.points: list[Point] = []
        self.leg: int | None = None

    def _read(self, engine: Engine, raw: SimState) -> None:
        points = route_points(engine, raw)
        ident = route_id(points) if points else ""
        if ident != self.id:
            # A clearance changed the points (the SID as given, an approach): the flight is where it was on them.
            # The leg it was on is found again by the waypoint it began at, else by the one it led to.
            was = self.points[self.leg : self.leg + 2] if self.leg is not None else []
            places = {point[:3]: index for index, point in enumerate(points)}
            leg = None
            if was and was[0][:3] in places and places[was[0][:3]] < len(points) - 1:
                leg = places[was[0][:3]]
            elif len(was) == 2 and places.get(was[1][:3], 0) > 0:
                leg = places[was[1][:3]] - 1
            self.id, self.points, self.leg = ident, points, leg

    def progress(self, engine: Engine, raw: SimState) -> dict | None:
        """What changes as the flight goes on: the waypoint being flown to, how far it is, and how far to which
        side of the track the aircraft is. None without a plan."""
        with engine.lock:
            self._read(engine, raw)
            flight = engine.flight
            direct, arrival = flight.direct_to, flight.arrival
            vectored = flight.heading_assigned is not None or bool(
                arrival and arrival.heading is not None and arrival.stage in VECTORED
            )
            deviating = flight.deviating
        points = self.points
        if not points:
            return None
        view: dict[str, Any] = {"id": self.id, "next": None, "to": "", "to_next_nm": None, "off_nm": None, "side": "", "note": ""}
        if "lat" not in raw:
            return view
        lat, lon = raw["lat"], raw["lon"]
        airborne = not raw.get("on_ground", True)
        leg = _leg(points, lat, lon, self.leg, raw.get("heading_true") if airborne else None)
        if leg is None:
            return view
        self.leg, index = leg.index, leg.index + 1
        named = next((i for i in range(len(points) - 1, leg.index, -1) if direct and points[i][0] == direct), None)
        if named is not None:
            # Cleared direct to a waypoint further on: that one is next, and the legs before it are not flown.
            self.leg, index = max(named - 1, 0), named
        view["next"], view["to"] = index, points[index][0]
        view["to_next_nm"] = _distance(distance_nm(lat, lon, points[index][1], points[index][2]))
        if not airborne:
            return view
        if named is not None or vectored or deviating:
            view["note"] = "direct" if named is not None else "vectors" if vectored else "deviating"
            return view
        # A line from an airport to the first waypoint, or from the last to an airport, is not where a flight goes:
        # it leaves on a heading and arrives on vectors. Beyond a leg's ends the aircraft is not beside it.
        ends = {points[leg.index][3], points[index][3]}
        if not ends & {AIRPORT, START} and 0.0 <= leg.along <= 1.0:
            view["off_nm"] = round(leg.gap_nm, 1)
            view["side"] = ("right" if leg.right else "left") if view["off_nm"] >= 0.1 else ""
        return view

    def message(self, engine: Engine, raw: SimState) -> dict:
        """The points, for the window that asked. Each is [name, latitude, longitude, kind]."""
        with engine.lock:
            self._read(engine, raw)
        return {"type": "map_route", "id": self.id, "points": [list(point) for point in self.points]}
