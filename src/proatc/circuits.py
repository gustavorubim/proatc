"""Flying circuits with a tower: joining to stay in them, the downwind leg extended, an orbit, a short approach, the last
landing, and the taxi back for another takeoff.

The tower also asks for two of these itself. An aircraft on final between three and seven miles out would meet one turning
base now: the downwind leg goes on, and the tower calls the base turn. One already on base is given an orbit.

Functions over the Engine, like vfr.py. An instrument flight gets none of them: its approach is radar's.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import fitting, traffic, vfr
from . import phraseology as say
from .navdata import distance_nm
from .vectors import locate

if TYPE_CHECKING:
    from collections.abc import Callable

    from .atis import Issue
    from .centers import AirportStation
    from .engine import Engine, Reply
    from .intents import Intent
    from .navdata import Airport
    from .simstate import SimState

CALLS = ("request_circuits", "request_extend_downwind", "request_orbit", "request_short_approach", "request_full_stop")
MEETS_FROM_NM, MEETS_TO_NM = 3.0, 7.0  # traffic this far out on final is in the way of a base turn made now
ORBIT_FROM_NM, ORBIT_TO_NM = 1.5, 4.0  # and this far out, of an aircraft on base already
BASE_BY_NM = 6.0  # the downwind leg is not extended further than this beyond the threshold
SETTLED_NM = 1.0  # this close to the threshold an aircraft on final does not orbit
IN_CIRCUIT_NM = 5.0  # nearer than this a flight asking for circuits is in them, not joining


def _on_final_nm(engine: Engine, airport: Airport, runway: str, raw: SimState) -> float | None:
    """How far out the nearest traffic on final is, or None."""
    if not engine.traffic_enabled:
        return None
    return engine.fit.final(raw, airport, runway, traffic.FINAL_NM, fitting.INFO)


def _past_threshold_nm(engine: Engine, airport: Airport, runway: str, raw: SimState) -> float:
    """How far the aircraft is on the approach side of the threshold: negative beside the runway."""
    course = next(heading for rw in airport.runways for ident, heading in rw.ends() if ident == runway)
    return locate(raw["lat"], raw["lon"], engine._threshold(airport, runway), course).along_nm


def _report(faa: bool) -> str:
    return "report turning base" if faa else "report base"


def _orbit_words(side: str, faa: bool) -> str:
    return f"make one {side} three sixty" if faa else f"orbit {side}"


def _away(side: str) -> str:
    """An orbit is flown away from the runway: on a left-hand circuit, to the right."""
    return "right" if side == "left" else "left"


def handle(
    engine: Engine,
    intent: Intent,
    station: AirportStation,
    issue: Issue | None,
    raw: SimState,
    callsign: str,
    hello: str,
    faa: bool,
    runway: str,
    wind_tail: str,
) -> Reply | None:
    """The tower's answer to a call about the circuit, or None."""
    from .engine import Phase, Reply

    flight, airport, name = engine.flight, station.airport, intent.intent
    if name not in CALLS or "lat" not in raw:
        return None
    spoken, side = say.runway(runway), vfr.pattern_side(engine, airport, runway)
    if name == "request_full_stop":
        flight.circuits = flight.touch_and_go = flight.low_approach = False
        flight.runway = runway
        if flight.phase == Phase.LANDING_CLEARED:
            return Reply(f"{callsign}, {hello}full stop, runway {spoken}, cleared to land{wind_tail}", {"runway": runway})
        return Reply(f"{callsign}, {hello}roger, full stop, report final runway {spoken}", {"runway": runway})
    if flight.rules == "IFR" or flight.arrival:
        return None  # answered as a call that is another controller's, or not possible here
    if name == "request_circuits":
        if not vfr.vmc(issue, faa):
            return vfr.below_minima(engine, intent, station, issue, raw, callsign, hello, faa, entering=True)
        flight.circuits = flight.touch_and_go = True
        flight.rules, flight.runway, flight.transit = flight.rules or "VFR", runway, None
        approved = "closed traffic approved" if faa else "circuits approved"
        if distance_nm(raw["lat"], raw["lon"], *engine._threshold(airport, runway)) > IN_CIRCUIT_NM:
            entry, report = vfr.join(engine, airport, runway, raw, faa)
            return Reply(f"{callsign}, {hello}{approved}, {entry} runway {spoken}, report {report}", {"runway": runway})
        hand = f"{side} traffic" if faa else f"{side} hand"
        return Reply(f"{callsign}, {hello}{approved}, {hand} runway {spoken}, report downwind", {"runway": runway})
    if name == "request_extend_downwind":
        flight.extended = False
        return Reply(f"{callsign}, {hello}{'extended downwind' if faa else 'extend downwind'} approved, {_report(faa)}")
    if name == "request_orbit":
        to_run = distance_nm(raw["lat"], raw["lon"], *engine._threshold(airport, runway))
        if engine._on_final(airport, raw) and to_run < SETTLED_NM:
            return Reply(f"{callsign}, {hello}unable, continue approach runway {spoken}", {"runway": runway})
        turn = intent.direction if intent.direction in ("left", "right") else _away(side)
        if flight.phase == Phase.LANDING_CLEARED:
            flight.phase = Phase.AIRBORNE  # cleared again when it is back
        flight.awaiting_landing = False
        back = "report final" if engine._on_final(airport, raw) else _report(faa)
        done = "approved" if faa else "approved, one orbit"
        words = f"{turn} three sixty" if faa else f"orbit {turn}"
        return Reply(f"{callsign}, {hello}{words} {done}, {back}")
    # A short approach: turned in from where it is, when nobody is in the way.
    if distance_nm(raw["lat"], raw["lon"], *engine._threshold(airport, runway)) > IN_CIRCUIT_NM:
        entry, report = vfr.join(engine, airport, runway, raw, faa)
        return Reply(f"{callsign}, {hello}unable short approach, {entry} runway {spoken}, report {report}", {"runway": runway})
    ahead = _on_final_nm(engine, airport, runway, raw)
    if ahead is not None:
        why = f"traffic on {traffic.mile_final(ahead)}"
        return Reply(
            f"{callsign}, {hello}unable short approach, {why}, number two, report final runway {spoken}", {"runway": runway}
        )
    if engine.traffic_enabled and engine.fit.occupied(raw, airport, runway, fitting.LANDING):
        return Reply(
            f"{callsign}, {hello}short approach approved, continue approach runway {spoken}, traffic on the runway",
            {"runway": runway},
        )
    flight.clear_to_land(runway)
    cleared = "cleared touch and go" if flight.touch_and_go else "cleared to land"
    return Reply(f"{callsign}, {hello}short approach approved, runway {spoken}, {cleared}{wind_tail}", {"runway": runway})


def spaced(
    engine: Engine, intent: Intent, station: AirportStation, raw: SimState, callsign: str, hello: str, faa: bool, runway: str
) -> Reply | None:
    """What the tower does about traffic on final when a visual flight reports downwind or base: the downwind leg goes
    on, or an orbit. None where it can simply follow, or there is nobody."""
    from .engine import Reply

    flight, airport = engine.flight, station.airport
    if flight.rules == "IFR" or flight.arrival or "lat" not in raw or flight.emergency:
        return None
    ahead = _on_final_nm(engine, airport, runway, raw)
    if ahead is None:
        return None
    seen = f"traffic on {traffic.mile_final(ahead)}"
    if intent.position == "downwind" and MEETS_FROM_NM <= ahead <= MEETS_TO_NM:
        if _past_threshold_nm(engine, airport, runway, raw) > BASE_BY_NM - 1:
            return None  # as far out as it goes already
        flight.runway, flight.extended = runway, True
        return Reply(f"{callsign}, {hello}extend downwind, number two, {seen}, I will call your base")
    if intent.position == "base" and ORBIT_FROM_NM <= ahead <= ORBIT_TO_NM:
        flight.runway = runway
        turn = _orbit_words(_away(vfr.pattern_side(engine, airport, runway)), faa)
        return Reply(f"{callsign}, {hello}{turn}, {seen}, {_report(faa)}")
    return None


def watch(engine: Engine, station: AirportStation, raw: SimState, callsign: str) -> Reply | None:
    """The base turn the tower said it would call: once the traffic is past, or the leg is as long as it gets."""
    from .engine import Reply

    flight, airport = engine.flight, station.airport
    if not flight.extended or "lat" not in raw:
        return None
    runway = flight.runway
    if bool(raw.get("on_ground", True)) or not runway or engine._on_final(airport, raw):
        flight.extended = False
        return None
    out = _past_threshold_nm(engine, airport, runway, raw)
    ahead = _on_final_nm(engine, airport, runway, raw)
    if ahead is not None and ahead > max(out, 0.0) - 0.5 and out < BASE_BY_NM:
        return None  # still to come past
    flight.extended = False
    follow = f"number two, follow the traffic on {traffic.mile_final(ahead)}" if ahead is not None else "number one"
    return Reply(f"{callsign}, turn base, {follow}, report final runway {say.runway(runway)}", {"runway": runway})


def taxi_back(
    engine: Engine,
    station: AirportStation,
    issue: Issue | None,
    raw: SimState,
    callsign: str,
    hello: str,
    faa: bool,
    pressure_tail: str,
) -> Reply | None:
    """'Request taxi back': landed, and off again. A new departure, with the code and the circuits it had."""
    from .engine import Flight, Reply

    last, airport = engine.flight, station.airport
    if engine.on_runway(airport, raw):
        return Reply(f"{callsign}, {hello}vacate the runway first, then report vacated")
    engine.flight = flight = Flight(plan=last.plan)
    for name in ("squawk", "contacted", "atis_seen", "last_said", "last_instruction", "calls", "destination", "special_vfr"):
        setattr(flight, name, getattr(last, name))
    flight.rules = flight.said_rules = "VFR"
    flight.circuits, flight.vfr_from, flight.origin_ident = True, airport.ident, airport.ident
    flight.squawk = flight.squawk or ("1200" if faa else "7000")
    return engine._taxi_out(station, issue, raw, callsign, hello, faa, pressure_tail)


def suggestions(engine: Engine, station: AirportStation, raw: SimState, add: Callable[..., None]) -> None:
    """The calls of a visual flight on a tower's frequency, in the air."""
    flight = engine.flight
    if flight.rules == "IFR" or flight.arrival or "lat" not in raw:
        return
    airport, runway = station.airport, flight.runway
    if not flight.circuits:
        add("Join the circuit", "request to join for circuits", "request_circuits", flight_rules="VFR")
        if not flight.touch_and_go:
            return
    add("Full stop", "this will be a full stop", "request_full_stop")
    if runway and any(runway in (rw.end1, rw.end2) for rw in airport.runways) and not engine._on_final(airport, raw):
        if distance_nm(raw["lat"], raw["lon"], *engine._threshold(airport, runway)) <= IN_CIRCUIT_NM:
            add("Short approach", "request short approach", "request_short_approach")
        add("Extend downwind", "request extended downwind", "request_extend_downwind")
        add("Orbit", "request an orbit", "request_orbit")
