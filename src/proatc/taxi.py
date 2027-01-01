"""Taxi routing over the airport's own taxiway network from apt.dat (rows 1201/1202/1204/1300)."""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .navdata import bearing, distance_nm, end_key, latlon, wrap_lon

if TYPE_CHECKING:
    from typing import Any

CROSSING_PENALTY_M = 3000  # prefer routes that do not cross a runway
# Two taxiways that meet a runway from either side this near each other are one way across it. At Trondheim taxiway B1
# ends on the runway 21 m from A5 on the other side: with no way over, a flight from the south apron was told to
# expect a backtrack along 1,450 m of runway.
OFFSET_CROSSING_M = 100
STAND_REACH_M = 200  # a stand this close to a taxiway node can be taxied to
START_OFF_RUNWAY_M = 300  # a node off the runways this near is where a route starts, rather than one on one
UNNAMED = ("none", "null")  # what some scenery tools write for a taxiway with no name
FULL_LENGTH_M = 400  # runway entries this close to the threshold count as full-length departures
ON_CENTRELINE_M = 25  # an aircraft this near a runway's centreline is on the runway, not beside it
# The runway an intersection departure must leave ahead, by stand category: no less than a type of that kind needs.
BACKTRACK_COST = 3  # a metre of runway backtracked weighs as much as this many of taxiway: it holds the runway
INTERSECTION_NEEDS_M = {"heavy": 2800, "jets": 1800, "turboprops": 1000, "props": 500}


@dataclass
class Edge:
    to: int
    name: str
    length_m: float
    runway: bool
    over: tuple[int, int] | None = None  # straight across a runway: where it goes onto it, and where it leaves it
    onto: str = ""  # ... and the taxiway it goes onto it by


@dataclass
class Parking:
    name: str
    lat: float
    lon: float
    kind: str  # gate, tie_down, hangar or misc
    categories: set[str] = field(default_factory=set)  # heavy, jets, turboprops, props, helos
    operation: str = ""  # airline, cargo, general_aviation or military (row 1301)
    airlines: set[str] = field(default_factory=set)  # ICAO airline codes that use this stand


@dataclass
class TaxiNetwork:
    nodes: dict[int, tuple[float, float]] = field(default_factory=dict)
    edges: dict[int, list[Edge]] = field(default_factory=dict)  # direction as published
    both_ways: dict[int, list[Edge]] = field(default_factory=dict)  # ignoring one-way restrictions
    runway_nodes: dict[str, set[int]] = field(default_factory=dict)  # "09R/27L" -> nodes on that runway
    parking: list[Parking] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return bool(self.nodes) and any(not e.runway for edges in self.edges.values() for e in edges)

    def taxi_nodes(self) -> set[int]:
        """Nodes that touch at least one taxiway (not only a runway)."""
        return {node for node, edges in self.both_ways.items() if any(not e.runway for e in edges)}

    def nearest_node(self, lat: float, lon: float, candidates: set[int] | None = None) -> int | None:
        pool = candidates if candidates is not None else self.taxi_nodes()
        return min(pool, key=lambda n: distance_nm(lat, lon, *self.nodes[n]), default=None)

    def runway_of(self, node: int, excluding: str | None = None) -> str | None:
        for name, nodes in self.runway_nodes.items():
            if node in nodes and name != excluding:
                return name
        return None

    def runways_of(self, node: int, excluding: str | None = None) -> list[str]:
        return [name for name, nodes in self.runway_nodes.items() if node in nodes and name != excluding]


@dataclass
class Route:
    taxiways: list[str]  # names in order, consecutive repeats collapsed
    crossings: list[str]  # other runways crossed on the way
    distance_m: float
    turns: list[str] = field(default_factory=list)  # "left" / "right" / "" onto each taxiway after the first
    points: list[tuple[float, float]] = field(default_factory=list)  # (lat, lon) along the route, for the map
    crossing_index: dict[str, int] = field(default_factory=dict)  # crossed runway -> where in `points` it is met
    available_m: float | None = None  # for a departure from an intersection: the runway left ahead of it
    along: list[str] = field(default_factory=list)  # the taxiway to each of `points` after the first, "" without a name
    backtrack: bool = False  # ends where the runway is entered and taxied along to the threshold (a tower clearance)


def parse_taxi(lines: list[str]) -> TaxiNetwork:
    net = TaxiNetwork()
    pending: list[tuple[int, int, bool, bool, str]] = []
    for line in lines:
        try:
            if line.startswith("1201 "):
                t = line.split()
                if len(t) >= 5:
                    net.nodes[int(t[4])] = latlon(t[1], t[2])
            elif line.startswith("1202 "):
                t = line.split(None, 5)
                if len(t) >= 5:
                    name = t[5].strip() if len(t) > 5 else ""
                    name = "" if name.lower() in UNNAMED else name  # not "via November Oscar November Echo"
                    pending.append((int(t[1]), int(t[2]), t[3] == "twoway", t[4] == "runway", name))
            elif line.startswith("1300 "):
                t = line.split(None, 6)
                if len(t) >= 6:
                    categories = set(t[5].split("|")) if len(t) > 5 else set()
                    net.parking.append(Parking(t[6].strip() if len(t) > 6 else "", *latlon(t[1], t[2]), t[4], categories))
            elif line.startswith("1301 ") and net.parking:
                t = line.split()
                if len(t) >= 3:
                    net.parking[-1].operation = t[2]
                    net.parking[-1].airlines = {code.upper() for code in t[3:]}
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    for a, b, twoway, runway, name in pending:
        if a not in net.nodes or b not in net.nodes:
            continue
        length = distance_nm(*net.nodes[a], *net.nodes[b]) * 1852
        net.edges.setdefault(a, []).append(Edge(b, name, length, runway))
        if twoway:
            net.edges.setdefault(b, []).append(Edge(a, name, length, runway))
        net.both_ways.setdefault(a, []).append(Edge(b, name, length, runway))
        net.both_ways.setdefault(b, []).append(Edge(a, name, length, runway))
        if runway:
            net.runway_nodes.setdefault(name, set()).update((a, b))
    return net


def use_airport_runway_names(net: TaxiNetwork, idents: list[str]) -> TaxiNetwork:
    """Name the runways in a taxi network the way the airport does.

    In the United States the airport calls a runway '4R' or '9' while its taxi network may say '04R/22L' or
    '09/27'. Left as they are, no taxi route is ever found to such a runway, and a runway crossed on the way is
    not recognised as one."""
    names = {f"0{ident}": ident for ident in idents if len(ident) - len(ident.lstrip("0123456789")) == 1}
    if not names:
        return net

    def renamed(name: str) -> str:
        return "/".join(names.get(part, part) for part in name.split("/"))

    net.runway_nodes = {renamed(name): nodes for name, nodes in net.runway_nodes.items()}
    for graph in (net.edges, net.both_ways):
        for edges in graph.values():
            for edge in edges:
                if edge.runway:
                    edge.name = renamed(edge.name)
    return net


def _shortest(net: TaxiNetwork, graph: dict[int, list[Edge]], start: int) -> tuple:
    """Dijkstra over taxiways only. Returns (cost, previous-step) maps."""
    cost = {start: 0.0}
    previous: dict[int, tuple[int, Edge]] = {}
    queue = [(0.0, start)]
    while queue:
        dist, node = heapq.heappop(queue)
        if dist > cost.get(node, float("inf")):
            continue
        for edge in graph.get(node, []):
            if edge.runway:
                continue
            step = edge.length_m
            # The departure runway too: a way to the threshold on this side of it comes before one that crosses it.
            if edge.over or net.runway_of(edge.to):
                step += CROSSING_PENALTY_M
            if dist + step < cost.get(edge.to, float("inf")):
                cost[edge.to] = dist + step
                previous[edge.to] = (node, edge)
                heapq.heappush(queue, (dist + step, edge.to))
    return cost, previous


def _build(net: TaxiNetwork, previous: dict, start: int, goal: int, target_runway: str | None) -> Route:
    steps: list[tuple[str, float]] = []  # (taxiway, direction of travel) per edge, goal first
    path = [goal]
    distance = 0.0
    node = goal
    while node != start:
        prior, edge = previous[node]
        distance += edge.length_m
        steps.append((edge.name, bearing(*net.nodes[edge.over[1] if edge.over else prior], *net.nodes[node])))
        if edge.over:  # across a runway: onto it by one taxiway, off it by the other
            path += reversed(edge.over)
            steps += [
                ("", bearing(*net.nodes[prior], *net.nodes[node])),
                (edge.onto, bearing(*net.nodes[prior], *net.nodes[edge.over[0]])),
            ]
        node = prior
        path.append(node)
    steps.reverse()
    path.reverse()
    # In the order the runways are met, every runway at each node: where two runways cross, both are crossed.
    crossing_index: dict[str, int] = {}
    for index, node in enumerate(path[1:-1], start=1):
        for crossed in net.runways_of(node, excluding=target_runway):
            crossing_index.setdefault(crossed, index)
    crossings = list(crossing_index)
    names: list[str] = []
    turns: list[str] = []
    heading = None
    for name, direction in steps:
        if name and (not names or names[-1] != name):
            if names:
                change = (direction - heading + 180) % 360 - 180 if heading is not None else 0.0
                turns.append("right" if change > 25 else "left" if change < -25 else "")
            names.append(name)
        heading = direction
    along = [name for name, _ in steps]
    return Route(names, crossings, distance, turns, [net.nodes[n] for n in path], crossing_index, along=along)


def _with_ways_over(net: TaxiNetwork, graph: dict[int, list[Edge]]) -> dict[int, list[Edge]]:
    """The graph, and the ways across a runway from a taxiway on one side to one that leaves it on the other side no
    further along than `OFFSET_CROSSING_M`. Each is one edge, `over` the two places on the runway."""
    more: dict[int, list[Edge]] = {}
    for name, on_it in net.runway_nodes.items():
        line = _centreline(net, name)
        if line is None:
            continue
        # Where each taxiway leaves the runway, and on which side: for a one-way one, only the way it goes.
        side = {n: _side_m(line, net.nodes[n]) for node in on_it for n in (e.to for e in net.both_ways.get(node, []))}
        off = {node: [e for e in graph.get(node, []) if not e.runway and e.to not in on_it] for node in on_it}
        onto: dict[int, list[tuple[int, Edge]]] = {}
        for node in on_it:
            for near in {e.to for e in net.both_ways.get(node, []) if not e.runway and e.to not in on_it}:
                onto.setdefault(node, []).extend((near, e) for e in graph.get(near, []) if e.to == node and not e.runway)
        for a, ways_on in onto.items():
            for b, ways_off in off.items():
                gap = distance_nm(*net.nodes[a], *net.nodes[b]) * 1852
                if a == b or not ways_off or gap > OFFSET_CROSSING_M:
                    continue
                for near, first in ways_on:
                    for last in ways_off:
                        if side[near] * side[last.to] < 0:
                            length = first.length_m + gap + last.length_m
                            more.setdefault(near, []).append(Edge(last.to, last.name, length, False, (a, b), first.name))
    return {node: [*graph.get(node, []), *more.get(node, [])] for node in {*graph, *more}}


def _route(net: TaxiNetwork, start: int, goals: dict[int, float], target_runway: str | None) -> Route | None:
    """Best route to any goal; `goals` maps node -> extra cost. One-way rules are dropped only if they block every route.
    A route is never made along a runway (a backtrack needs its own clearance from the tower): where the taxiways
    alone do not connect, the only other way is straight over a runway, between two that meet it opposite each other."""
    for graph in (net.edges, net.both_ways, _with_ways_over(net, net.edges), _with_ways_over(net, net.both_ways)):
        cost, previous = _shortest(net, graph, start)
        reachable = [(cost[g] + extra, g) for g, extra in goals.items() if g in cost]
        if reachable:
            return _build(net, previous, start, min(reachable)[1], target_runway)
    return None


def route_to_runway(
    net: TaxiNetwork, lat: float, lon: float, runway_end: str, threshold: tuple[float, float], category: str = "jets"
) -> Route | None:
    """Taxi route from the aircraft to the holding point of `runway_end` (e.g. '27L'). `category` is the aircraft's
    stand category: a departure from an intersection leaves at least the runway a type of that kind needs."""
    if not net.usable:
        return None
    runway_name = next((name for name in net.runway_nodes if end_key(runway_end) in map(end_key, name.split("/"))), None)
    start = _start_node(net, lat, lon)
    if runway_name is None or start is None:
        return None
    entries = net.runway_nodes[runway_name] & net.taxi_nodes()
    if not entries:
        return None
    gap = {n: distance_nm(*threshold, *net.nodes[n]) * 1852 for n in entries}
    full_length = {n: 0.0 for n in entries if gap[n] <= FULL_LENGTH_M}
    # Without an entry at the threshold that the taxiways reach, take the one that leaves the most runway ahead: one
    # in the half of the runway nearer the threshold that leaves what the aircraft needs, never one at its far end.
    route = _route(net, start, full_length, runway_name) if full_length else None
    if route is not None:
        return route
    span = max(distance_nm(*threshold, *net.nodes[n]) * 1852 for n in net.runway_nodes[runway_name])
    needs = min(INTERSECTION_NEEDS_M.get(category, INTERSECTION_NEEDS_M["jets"]), 0.9 * span)
    intersections = {n: gap[n] * 10 for n in entries if gap[n] <= span / 2 and span - gap[n] >= needs}
    route = _route(net, start, intersections, runway_name) if intersections else None
    if route is not None:
        route.available_m = span - distance_nm(*threshold, *route.points[-1]) * 1852
        return route
    # Otherwise the runway is entered where the taxiways reach it and taxied along to the threshold: a backtrack,
    # which the tower clears when the runway is free. The entry nearest the threshold, as long as the way there is
    # not much longer.
    route = _route(net, start, {n: gap[n] * BACKTRACK_COST for n in entries}, runway_name)
    if route is not None:
        route.backtrack = True
    return route


def _start_node(net: TaxiNetwork, lat: float, lon: float) -> int | None:
    """Where a route starts: the nearest taxiway node, but not one on a runway when one off the runways is about as
    near (an aircraft that has vacated is not put back on the runway to start its taxi). Never one on the far side
    of that runway from an aircraft beside it: the route would cross the runway with no hold short."""
    nearest = net.nearest_node(lat, lon)
    on_runways = set().union(*net.runway_nodes.values()) if net.runway_nodes else set()
    if nearest is None or nearest not in on_runways:
        return nearest
    line = _centreline(net, net.runway_of(nearest))
    here = _side_m(line, (lat, lon)) if line else 0.0
    beside = [
        n for n in net.taxi_nodes() - on_runways
        if abs(here) < ON_CENTRELINE_M or (line and _side_m(line, net.nodes[n]) * here > 0)
    ]  # fmt: skip
    off = net.nearest_node(lat, lon, set(beside))
    if off is not None and distance_nm(lat, lon, *net.nodes[off]) * 1852 <= START_OFF_RUNWAY_M:
        return off
    return nearest


def _centreline(net: TaxiNetwork, name: str | None) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """The two runway nodes farthest apart: the runway's centreline as the taxi network draws it."""
    points = [net.nodes[n] for n in net.runway_nodes.get(name, ())] if name else []
    if len(points) < 2:
        return None
    return max(((a, b) for a in points for b in points), key=lambda pair: distance_nm(*pair[0], *pair[1]))


def _side_m(line: tuple[tuple[float, float], tuple[float, float]], point: tuple[float, float]) -> float:
    """Signed distance of `point` from the centreline, in metres: positive on one side, negative on the other."""
    (lat1, lon1), (lat2, lon2) = line
    scale = math.cos(math.radians(lat1))
    ax, ay = wrap_lon(lon2 - lon1) * scale, lat2 - lat1
    bx, by = wrap_lon(point[1] - lon1) * scale, point[0] - lat1
    length = math.hypot(ax, ay) or 1e-12
    return (ax * by - ay * bx) / length * 60 * 1852


def nearest_parking(net: TaxiNetwork, lat: float, lon: float) -> Parking | None:
    return min(net.parking, key=lambda p: distance_nm(lat, lon, p.lat, p.lon), default=None)


# ICAO type designators by the stand category of apt.dat. The longest prefix that matches decides: "A310" is a
# heavy, and "A318" and "A319", which begin the same way, are not; "B350" is a King Air and "B38M" a 737 MAX; "C17"
# is a Globemaster and "C172" is not. Two letters were too few: they made an A319 a heavy and a 737 MAX a turboprop,
# and a Challenger, a Falcon or a Citation a piston single, to be given an intersection departure from 800 metres.
AIRCRAFT_KINDS = {
    "heavy": (
        "A30", "A310", "A33", "A34", "A35", "A38", "A3ST", "A124", "A225", "A400", "B74", "B75", "B76", "B77", "B78",
        "B52", "BLCF", "C5M", "C17", "CONC", "DC10", "IL62", "IL76", "IL86", "IL96", "K35", "KC10", "L101", "MD11",
    ),
    "jets": (
        "A14", "A15", "A19N", "A2", "A318", "A319", "A32", "AJ27", "B37M", "B38M", "B39M", "B3XM", "B46", "B70",
        "B71", "B72", "B73", "BCS", "BE40", "C25", "C50", "C51", "C52", "C55", "C56", "C65", "C68", "C70", "C75",
        "C919", "CL", "CRJ", "DC8", "DC9", "E13", "E14", "E17", "E19", "E29", "E35", "E45", "E50P", "E55P", "E545",
        "E550", "E75", "EA50", "F1", "F2", "F3", "F4", "F70", "F900", "FA", "G150", "G280", "G450", "G550", "G650",
        "GA5C", "GA6C", "GA7C", "GA8C", "GALX", "GL5", "GL6", "GL7", "GLEX", "GLF", "H25", "HA4T", "HDJT", "J328",
        "L39", "LJ", "MD8", "MD9", "MU30", "PC24", "PRM1", "RJ", "SF50", "SU", "T134", "T154", "T204", "YK4",
    ),
    "turboprops": (
        "A748", "AN12", "AN24", "AN26", "AN28", "AN32", "AT", "ATP", "B190", "B350", "BE10", "BE20", "BE30", "BE9",
        "C130", "C208", "C212", "C27J", "C295", "C30J", "C425", "C441", "CN35", "D228", "D328", "DH8", "DHC6", "DHC7",
        "E110", "E120", "EPIC", "EVOT", "F27", "F406", "F50", "IL18", "JS", "KODI", "L188", "L410", "M600", "MU2",
        "P180", "P46T", "PAY", "PC12", "PC21", "PC6", "PC7", "PC9", "SB20", "SF34", "SW3", "SW4", "TBM",
    ),
    # Named only where a jet's or a turboprop's prefix, or an airline's callsign, would take them for something else.
    "props": (
        "AA5", "BE23", "BE33", "BE35", "BE36", "BE55", "BE58", "BE60", "BE76", "C15", "C170", "C172", "C175", "C177",
        "C18", "C20", "C21", "C310", "C340", "C402", "C414", "C421", "C72R", "C77R", "C82", "DA4", "DA6", "DHC2",
        "DR4", "G109", "G115", "G120", "M20", "P28", "P32", "PA", "RV", "SR2", "TB1", "TB2",
    ),
}  # fmt: skip
_KIND_OF = {prefix: kind for kind, prefixes in AIRCRAFT_KINDS.items() for prefix in prefixes}


def aircraft_category(icao_type: str | None, airline: bool = False) -> str:
    """The apt.dat stand category an aircraft belongs to, from its ICAO type. A type the table does not know is a
    jet when the flight has an airline's callsign (`airline`), else a light aircraft."""
    kind = (icao_type or "").upper().strip()
    for length in range(len(kind), 0, -1):
        found = _KIND_OF.get(kind[:length])
        if found:
            return found
    return "jets" if airline else "props"


def assign_stand(net: TaxiNetwork, category: str, airline: str | None, near: tuple[float, float], rng: Any) -> Parking | None:
    """A stand for an arriving aircraft: one that takes its size, its airline's if the scenery says so,
    otherwise one of the nearer suitable ones (not always the same, as at a real airport)."""
    stands = [p for p in net.parking if p.kind in ("gate", "tie_down") and p.name]
    fits = [p for p in stands if category in p.categories]
    if not fits:
        return None
    wanted = "airline" if category in ("heavy", "jets") else "general_aviation"
    for pool in (
        [p for p in fits if airline and airline in p.airlines],
        [p for p in fits if p.operation == wanted and (category == "props" or p.kind == "gate")],
        [p for p in fits if p.operation == wanted],
        fits,
    ):
        if pool:
            nearest = sorted(pool, key=lambda p: distance_nm(*near, p.lat, p.lon))[:6]
            # A stand out on an apron the taxiway network does not come near cannot be taxied to: one that it does.
            served = [p for p in nearest if _reaches(net, p)]
            return rng.choice(served or nearest)
    return None


def _reaches(net: TaxiNetwork, stand: Parking) -> bool:
    node = net.nearest_node(stand.lat, stand.lon)
    return node is not None and distance_nm(stand.lat, stand.lon, *net.nodes[node]) * 1852 <= STAND_REACH_M


def route_to_point(net: TaxiNetwork, lat: float, lon: float, target: tuple[float, float]) -> Route | None:
    """Taxi route from the aircraft to the taxiway node nearest `target` (a stand or apron)."""
    if not net.usable:
        return None
    start = _start_node(net, lat, lon)
    goal = net.nearest_node(*target)
    if start is None or goal is None:
        return None
    if start == goal:
        return Route([], [], 0.0, points=[net.nodes[start]])
    return _route(net, start, {goal: 0.0}, None)
