"""Changes to the route in the air: direct to a waypoint that is not on it, a new route read by the pilot, and the way
in to another airport for a flight that diverts.

A change is worked out from the navigation data before it is cleared: every name is one that can be placed, near enough
to be on the way, and the route goes on from there to the destination. Functions over the Engine, like ifr.py.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from . import phraseology as say
from .navdata import bearing, distance_nm

if TYPE_CHECKING:
    from .centers import AnyStation
    from .engine import Engine, Reply
    from .intents import Intent
    from .navdata import Airport
    from .procedures import Leg, Procedure
    from .simstate import SimState

NEAR_NM = 400  # a waypoint farther from the aircraft than this is another one of the same name, or a misheard one
DETOUR = 1.5  # a route may be this many times the straight line to the destination,
DETOUR_NM = 100  # and this many miles besides, before it is more likely misheard than meant
JOINS_AHEAD_NM = 5  # the route is joined again at a waypoint at least this much nearer the destination
DOWN_FT_PER_NM = 300  # what the descent to an arrival's waypoint may ask for
ARRIVAL_FROM_NM = 70  # a diversion to an airport nearer than this is flown on vectors: no arrival to join
ARRIVAL_DETOUR = 1.3  # an arrival is given when the way along it is not longer than this many times the straight line
ARRIVAL_TURN_DEG = 70  # and begins ahead of the aircraft on its way there


def _destination(engine: Engine) -> Airport | None:
    plan = engine.flight.plan
    return engine.db.airport(plan.destination) if plan and plan.destination else None


def take(engine: Engine, points: list[tuple[str, float, float]], keep_arrival: bool) -> None:
    """The flight's route from here on is these waypoints. What was worked out for the old one is forgotten: the
    track that is watched, and the arrival when the route no longer ends where it did."""
    flight, plan = engine.flight, engine.flight.plan
    assert plan is not None, "a flight with no plan has no route to change"
    flight.plan = replace(plan, route=[point[0] for point in points], star=plan.star if keep_arrival else None)
    flight.route_points = list(points)
    flight.on_track.discard("route")
    flight.off_route_called.discard("route")
    flight.off_route_since, flight.shortcut_decided = None, True
    flight.heading_assigned, flight.hold, flight.deviating = None, None, False
    if not keep_arrival:
        flight.star = flight.star_procedure = flight.constraints = flight.star_runway = None
        flight.star_path, flight.star_fixes, flight.via_arrival = [], [], False


def _ahead(engine: Engine, raw: SimState) -> list[tuple[str, float, float]]:
    """The waypoints of the route still in front of the aircraft."""
    from .airways import next_point

    points = engine.route()
    ahead = next_point(points, raw["lat"], raw["lon"])
    return points[points.index(ahead) :] if ahead is not None and ahead in points else []


def _length(track: list[tuple[float, float]]) -> float:
    return sum(distance_nm(*a, *b) for a, b in zip(track, track[1:], strict=False))


def _too_far(raw: SimState, points: list[tuple[str, float, float]], landing: Airport | None) -> bool:
    if landing is None:
        return False
    here, end = (raw["lat"], raw["lon"]), (landing.lat, landing.lon)
    return _length([here, *[point[1:] for point in points], end]) > distance_nm(*here, *end) * DETOUR + DETOUR_NM


def _spelled(token: str) -> str:
    return " ".join(say.PHONETIC[c] for c in token if c in say.PHONETIC)


def direct(engine: Engine, intent: Intent, station: AnyStation, raw: SimState, callsign: str) -> Reply | None:
    """'Request direct TOBAK', which the filed route does not pass: direct there, and back to the route beyond it.
    None for a waypoint the navigation data does not have near here: a name misheard, most likely."""
    from . import ifr

    flight, fix = engine.flight, (intent.fix or "").upper()
    if not fix or not engine.navfix or "lat" not in raw:
        return None
    position = engine.navfix.position(fix, raw["lat"], raw["lon"], NEAR_NM)
    if position is None:
        return None
    landing, ahead = _destination(engine), _ahead(engine, raw)
    word = ifr._fix_word(engine, fix, *position)
    joins = []
    if landing:
        left = distance_nm(*position, landing.lat, landing.lon)
        joins = [p for p in ahead if distance_nm(*p[1:], landing.lat, landing.lon) < left - JOINS_AHEAD_NM]
    rejoin = min(joins, key=lambda p: distance_nm(*position, *p[1:])) if joins else None
    points = [(fix, *position), *(ahead[ahead.index(rejoin) :] if rejoin else [])]
    if _too_far(raw, points, landing):
        return ifr._reply(engine, f"{callsign}, unable direct {word}, it is too far off your route, say intentions")
    take(engine, points, keep_arrival=rejoin is not None)
    flight.direct_to = fix
    then = ""
    if rejoin:
        then = f", then direct {ifr._fix_word(engine, *rejoin)}, rest of route unchanged"
    elif landing:
        then = f", then direct {landing.spoken_name}"
    return ifr._reply(engine, f"{callsign}, {'proceed' if ifr._faa(station) else 'route'} direct {word}{then}")


def new_route(engine: Engine, intent: Intent, station: AnyStation, raw: SimState, callsign: str, lead: str) -> Reply | None:
    """'Request reroute via BIBAX, J45, ROMOK': cleared as asked when every name is known and it leads to the
    destination, joining the filed route again where the two meet; else what was wrong with it."""
    from . import ifr
    from .airways import expand

    flight, tokens = engine.flight, (intent.route or intent.fix or "").upper().split()
    landing = _destination(engine)
    if landing is None or not engine.navfix or flight.rules == "VFR" or "lat" not in raw:
        return None
    to_the_end = bool(tokens) and tokens[-1] == landing.ident  # "…, direct Reno": the filed route is not joined again
    if to_the_end:
        tokens = tokens[:-1]
    if not tokens:
        return ifr._reply(engine, f"{callsign}, {lead}say the route you request, waypoint by waypoint")
    points = expand(tokens, engine.airways, engine.navfix, (raw["lat"], raw["lon"]))
    placed = {point[0]: point for point in points}
    airways = {token for token in tokens if engine.airways and token in engine.airways}
    unknown = [token for token in tokens if token not in placed and token not in airways]
    if unknown or not points:
        name = _spelled((unknown or tokens)[0])
        return ifr._reply(engine, f"{callsign}, {lead}unable, {name} is not known here, say the route you request again")
    filed = engine.route()
    at = None if to_the_end else next((i for i, point in enumerate(filed) if point[0] == points[-1][0]), None)
    whole = points + (filed[at + 1 :] if at is not None else [])
    if _too_far(raw, whole, landing):
        return ifr._reply(
            engine, f"{callsign}, {lead}unable that route, it does not lead to {landing.spoken_name}, say intentions"
        )
    take(engine, whole, keep_arrival=at is not None)
    flight.direct_to = points[0][0]
    names = [f"direct {ifr._fix_word(engine, *points[0])}"]
    names += [ifr._fix_word(engine, *placed[token]) if token in placed else _spelled(token) for token in tokens[1:]]
    end = "then as filed" if at is not None else f"then direct {landing.spoken_name}"
    return ifr._reply(engine, f"{callsign}, {lead}cleared to {landing.spoken_name} via {', '.join(names)}, {end}")


def _gets_down(
    feet: float, here: tuple[float, float], at: tuple[float, float], placed: list[tuple[Leg, tuple[float, float]]]
) -> bool:
    """Whether an aircraft at `feet` can be as low as each waypoint of an arrival wants it by the time it is there."""
    miles, last = distance_nm(*here, *at), at
    for leg, where in placed:
        miles, last = miles + distance_nm(*last, *where), where
        if leg.altitude_ft and leg.alt_descr != "+" and feet - leg.altitude_ft > miles * DOWN_FT_PER_NM:
            return False
    return True


def way_in(engine: Engine, raw: SimState, target: Airport) -> tuple[Procedure, tuple[str, float, float]] | None:
    """(arrival, its first waypoint as (name, lat, lon)) for a flight diverting to `target`: the one that begins ahead
    and costs the fewest miles. None for an airport too near, or one no arrival leads to from here."""
    if not engine.navfix or "lat" not in raw:
        return None
    here, there = (raw["lat"], raw["lon"]), (target.lat, target.lon)
    straight = distance_nm(*here, *there)
    if straight < ARRIVAL_FROM_NM:
        return None
    best: tuple[tuple[float, str, str], Procedure, tuple[str, float, float]] | None = None
    for star in engine.procedures(target.ident).stars.values():
        for name in star.start_fixes():
            at = engine.navfix.position(name, *there, 300)
            if at is None or distance_nm(*here, *at) < 10:
                continue
            if abs((bearing(*here, *at) - bearing(*here, *there) + 180) % 360 - 180) > ARRIVAL_TURN_DEG:
                continue
            chain = [leg for leg in star.chain("STAR", None, [name]) if leg.fix]
            placed = [(leg, where) for leg in chain if (where := engine.navfix.position(leg.fix, *there, 300))]
            if not _gets_down((raw.get("elevation_m") or 0.0) / 0.3048, here, at, placed):
                continue
            length = _length([here, at, *[where for _, where in placed], there])
            if length <= straight * ARRIVAL_DETOUR and (best is None or (length, star.name, name) < best[0]):
                best = (length, star.name, name), star, (name, *at)
    return best[1:] if best else None
