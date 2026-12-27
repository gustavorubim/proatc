"""Holding: before the approach, and on the way.

There is no other traffic to wait for, so a hold happens for two reasons: the pilot asks
for one, of approach or of the centre at any waypoint, or the "holding" setting has approach delay some arrivals ("sometimes" is about one
in four) the way a busy airport would. The hold before an approach is the published one at the end of the STAR
(earth_hold.dat); an airport without one never holds you.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import emergency
from . import phraseology as say
from .navdata import bearing, distance_nm

if TYPE_CHECKING:
    from collections.abc import Callable

    from .centers import AirportStation, AnyStation
    from .engine import Engine, Reply
    from .ifr import Arrival
    from .intents import Intent
    from .navdata import Airport
    from .navfix import Hold
    from .simstate import SimState

ENTRY_NM = 6  # the hold's clock starts when the aircraft gets this close to the fix
DELAYS_MIN = (5, 8, 10)
CHANCE = 0.25  # of a hold on arrival, with holding = "sometimes"


@dataclass
class HoldState:
    fix: str
    lat: float
    lon: float
    level_ft: int
    minutes: int | None  # None: until the pilot is ready
    entered_at: float | None = None
    until: float = 0.0  # a hold on the way: when its further clearance is due, on the engine's clock


def candidate(engine: Engine, airport: Airport, raw: SimState) -> tuple[str, tuple[float, float], Hold] | None:
    """(fix, position, published hold) for the hold at the end of the arrival, if the aircraft has not passed it."""
    flight, navfix = engine.flight, engine.navfix
    if not navfix or "lat" not in raw:
        return None
    star = flight.star_procedure
    names = [c.fix for c in reversed(flight.constraints or [])] + (list(reversed(star.fixes())) if star else [])
    here = distance_nm(raw["lat"], raw["lon"], airport.lat, airport.lon)
    for name in dict.fromkeys(names):
        published = navfix.hold(name, airport.ident, flight.cleared_ft)
        position = navfix.position(name, airport.lat, airport.lon, 100)
        if published and position and here > distance_nm(*position, airport.lat, airport.lon) + 3:
            return name, position, published
    return None


def wanted(engine: Engine, arrival: Arrival) -> bool:
    """Whether approach delays this arrival. Decided once per arrival."""
    if arrival.delay_decided:
        return False
    arrival.delay_decided = True
    if emergency.hurried(engine.flight):
        return False  # an emergency, or minimum fuel: no delay
    if engine.holding == "always":
        return True
    return engine.holding == "sometimes" and engine._rng.random() < CHANCE


def issue(
    engine: Engine,
    station: AirportStation,
    raw: SimState,
    callsign: str,
    lead: str,
    found: tuple[str, tuple[float, float], Hold],
    minutes: int | None,
    level_text: Callable[[int], str],
) -> Reply:
    """The holding instruction. `level_text(feet)` renders a level for this airport."""
    from .engine import Reply

    flight, arrival = engine.flight, engine.flight.arrival
    assert arrival is not None, "it is an arrival that is held"
    name, position, published = found
    feet = (raw.get("elevation_m") or 0.0) / 0.3048
    wanted_ft = round((flight.cleared_ft if flight.cleared_ft is not None else feet) / 1000) * 1000
    level = int(min(max(wanted_ft, published.min_ft), published.max_ft or 60000))
    level = int(-(-level // 1000) * 1000) if level % 1000 else level
    verb = "descend" if level < feet - 500 else "climb" if level > feet + 500 else "maintain"
    arrival.hold = HoldState(name, position[0], position[1], level, minutes)
    arrival.stage = None
    flight.cleared_ft = level
    if level < feet - 500:
        flight.descent_given = True
    word = name.title() if len(name) > 3 else " ".join(say.PHONETIC[c] for c in name)
    after, zulu = "advise when ready for the approach", raw.get("zulu_seconds")
    if minutes and zulu is not None:
        from .atis import uses_faa_style

        time = say.zulu_time(zulu + minutes * 60)
        faa = uses_faa_style(station.airport.ident)
        after = f"expect further clearance at {time}" if faa else f"expected approach time {time}"
    elif minutes:
        after = f"expect approach in {say.digits(minutes)} minutes"
    return Reply(f"{callsign}, {lead}hold at {word} as published, {verb} {level_text(level)}, {after}", {"altitude": level})


def progress(engine: Engine, raw: SimState) -> str:
    """'holding' while the hold continues, 'release' when its time is up."""
    arrival = engine.flight.arrival
    assert arrival is not None and arrival.hold is not None, "asked for only while the arrival is held"
    hold = arrival.hold
    if hold.entered_at is None and distance_nm(raw["lat"], raw["lon"], hold.lat, hold.lon) <= ENTRY_NM:
        hold.entered_at = engine.now()
    if hold.minutes and hold.entered_at is not None and engine.now() - hold.entered_at >= hold.minutes * 60:
        return "release"
    return "holding"


# ---- on the way: a hold the pilot asks the centre for ------------------------------------------------------------

FURTHER_MIN = 20  # the further clearance is expected this long after the hold is reached, when no time was asked for
LONGEST_MIN = 120
NOT_BEFORE_NM = 5  # with no waypoint named, the hold is at the first one at least this far ahead
REACH_NM = 250  # a waypoint farther away than this is not one to hold at now
HOLD_SPACE_NM = 20  # an aircraft this near the waypoint it holds at is in the hold
LEG_HIGH_FT = 14000  # above this the outbound leg of an unpublished hold is a minute and a half, not a minute
POINTS = ("north", "north east", "east", "south east", "south", "south west", "west", "north west")


def _fix(engine: Engine, intent: Intent, raw: SimState) -> tuple[str, float, float, tuple[float, float]] | None:
    """(name, lat, lon, the waypoint before it or the aircraft) to hold at: the one named, else the next on the route."""
    here = (raw["lat"], raw["lon"])
    points = engine.route()
    name = (intent.fix or "").upper()
    if name:
        index = next((i for i, point in enumerate(points) if point[0] == name), None)
        if index is not None:
            return (*points[index], points[index - 1][1:] if index else here)
        position = engine.navfix.position(name, *here, REACH_NM) if engine.navfix else None
        return (name, *position, here) if position else None
    from .airways import next_point

    ahead = next_point(points, *here)
    if ahead is None or ahead not in points:
        return None
    for index in range(points.index(ahead), len(points)):
        if distance_nm(*here, *points[index][1:]) >= NOT_BEFORE_NM:
            return (*points[index], points[index - 1][1:] if index else here)
    return None


def en_route(
    engine: Engine, intent: Intent, station: AnyStation, raw: SimState, variation: float, callsign: str, lead: str
) -> Reply | None:
    """'Request hold at BIBAX': the published hold there, or one on the track to it, with the time a further clearance
    is to be expected. None when there is nowhere to hold: no such waypoint near, or no route and none named."""
    from . import ifr

    flight = engine.flight
    found = _fix(engine, intent, raw) if "lat" in raw else None
    if found is None:
        return None
    name, lat, lon, before = found
    miles = distance_nm(raw["lat"], raw["lon"], lat, lon)
    faa, feet = ifr._faa(station), ifr._feet(raw)
    level = int(flight.cleared_ft if flight.cleared_ft is not None else round(feet / 1000) * 1000)
    published = engine.navfix.hold(name, None, level) if engine.navfix else None
    if published and not published.min_ft <= level <= (published.max_ft or 60000):  # allowed(zero): 0 is no upper limit
        published = None
    inbound = bearing(*before, lat, lon) if before != (lat, lon) else raw.get("heading_true") or 0.0
    course = published.inbound_course if published else (inbound + variation) % 360
    side = POINTS[round(((course + 180) % 360) / 45) % 8]
    minutes = min(int(intent.minutes), LONGEST_MIN) if intent.minutes else None
    speed_kt = max((raw.get("groundspeed_ms") or 0.0) * 1.944, 120.0)
    until = engine.now() + miles / speed_kt * 3600 + (minutes or FURTHER_MIN) * 60
    flight.hold = HoldState(name, lat, lon, level, minutes, until=until)
    flight.direct_to, flight.heading_assigned = name, None
    word = ifr._fix_word(engine, name, lat, lon)
    if published:
        pattern = f"hold {side} of {word} as published"
    else:
        track = say.heading(round(course / 5) * 5 % 360 or 360)
        leg = "one and a half minute legs" if level > LEG_HIGH_FT else "one minute legs"
        pattern = f"hold {side} of {word}, inbound track {track}, right turns, {leg}"
    ident = station.airport.ident if station.airport else None
    text = f"{callsign}, {lead}{pattern}, maintain {ifr._level(engine, level, ident, faa)}, {_further(engine, raw, flight.hold)}"
    return ifr._reply(engine, text, {"altitude": level})


def _further(engine: Engine, raw: SimState, hold: HoldState) -> str:
    left = max(hold.until - engine.now(), 0.0)
    zulu = raw.get("zulu_seconds")
    if zulu is not None:
        return f"expect further clearance at {say.zulu_time(zulu + left)}"
    return f"expect further clearance in {say.digits(round(left / 60))} minutes"


def progress_en_route(engine: Engine, station: AnyStation, raw: SimState, callsign: str) -> Reply | None:
    """The further clearance when its time comes: on its way for a hold asked for by the minute, a later time for one
    with no length given, which lasts until the pilot is ready."""
    from . import ifr

    hold = engine.flight.hold
    assert hold is not None, "asked for only while the flight holds"
    if engine.now() < hold.until:
        return None
    if hold.minutes:
        return leave(engine, station, raw, callsign, "")
    hold.until = engine.now() + FURTHER_MIN * 60
    return ifr._reply(engine, f"{callsign}, {_further(engine, raw, hold)}, advise when ready to proceed")


def leave(engine: Engine, station: AnyStation, raw: SimState, callsign: str, lead: str) -> Reply:
    """Out of the hold and on with the route: direct to the waypoint after the one it was at, or to that one when the
    aircraft never got there."""
    from . import ifr
    from .airways import next_point

    flight, hold = engine.flight, engine.flight.hold
    assert hold is not None, "there is a hold to leave"
    flight.hold, flight.heading_assigned, flight.direct_to = None, None, None
    points = engine.route()
    at = next((i for i, point in enumerate(points) if point[0] == hold.fix), None)
    reached = "lat" not in raw or distance_nm(raw["lat"], raw["lon"], hold.lat, hold.lon) <= HOLD_SPACE_NM
    if at is not None:
        onward = [*points[at:], None][1 if reached else 0]
    else:
        onward = next_point(points, raw["lat"], raw["lon"]) if points and "lat" in raw else None
        # A hold off the route: never back to a waypoint of it that is further from the destination than the aircraft is.
        landing = engine.db.airport(flight.plan.destination) if flight.plan and flight.plan.destination else None
        while onward is not None and landing is not None:
            if distance_nm(*onward[1:], landing.lat, landing.lon) < distance_nm(raw["lat"], raw["lon"], landing.lat, landing.lon):
                break
            onward = next(iter(points[points.index(onward) + 1 :]), None)
    go = "proceed" if ifr._faa(station) else "route"
    if onward is None:
        plan = flight.plan
        landing = engine.db.airport(plan.destination) if plan and plan.destination else None
        where = f"direct {landing.spoken_name}" if landing else "as filed"
        return ifr._reply(engine, f"{callsign}, {lead}holding cancelled, {go} {where}")
    flight.direct_to = onward[0]
    word = ifr._fix_word(engine, *onward)
    return ifr._reply(engine, f"{callsign}, {lead}holding cancelled, {go} direct {word}, rest of route unchanged")
