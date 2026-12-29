"""Instrument flying where nobody controls the airport, and the change between instrument and visual rules.

- Leaving a field with no controller: the clearance comes from the radar controller heard on the ground, with "hold for
  release". The release follows "ready for departure", and is void ten minutes later.
- Arriving at one: the centre works the approach itself, as an approach controller would, then "change to advisory
  frequency approved". The flight plan is open until the pilot cancels it.
- Cancelling I F R, and being given a clearance in the air.

These are functions over the Engine, like ifr.py, vfr.py and emergency.py.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from . import phraseology as say
from . import vfr
from .atis import Issue, uses_faa_style
from .centers import CentreApproach, is_centre, oceanic
from .navdata import distance_nm
from .weather import from_snapshot

if TYPE_CHECKING:
    from collections.abc import Callable

    from .centers import AnyStation, Center, CenterStation
    from .engine import Engine, Flight, Reply
    from .intents import Intent
    from .navdata import Airport
    from .simstate import SimState
    from .weather import Weather

RELEASE_S = 600  # a release not used by then is void
REPORTS_BY_FT = 1500  # above the airport: a released flight that has not reported airborne by then is called
WEATHER_WITHIN_NM = 60  # an airport with no report of its own is given the nearest one's
CLASS_A_FT = 18000  # where visual flight ends in the United States
VISUAL_TOP_FT = 19500  # and, in most of the rest of the world, above flight level 195
APPROACH_TOP_FT = 10000  # what an approach controller clears a flight up to when it picks up its clearance


def _faa(station: AnyStation) -> bool:
    from . import ifr

    return ifr._faa(station)


# ---- who controls an airport -----------------------------------------------------------------------------------------


def has_tower(engine: Engine, airport: Airport) -> bool:
    """A tower that clears aircraft: an information service listed as one does not."""
    station = engine.db.station_of(airport, "tower")
    return station is not None and vfr.service(station) is None


def uncontrolled(engine: Engine, airport: Airport) -> bool:
    """Neither an approach controller nor a tower: an instrument flight there is the centre's to the end."""
    return engine.db.station_of(airport, "approach") is None and not has_tower(engine, airport)


def clears_nobody(engine: Engine, airport: Airport) -> bool:
    """Nobody on the ground there gives a clearance."""
    return not has_tower(engine, airport) and not any(freq.kind in ("delivery", "ground") for freq in airport.freqs)


def centre_over(engine: Engine, airport: Airport) -> Center | None:
    """The centre whose airspace the airport lies in, when it has radar."""
    centre = engine.centers.at(airport.lat, airport.lon) if engine.centers else None
    return None if centre is None or centre.oceanic else centre


def _works(engine: Engine, station: CenterStation, airport: Airport) -> bool:
    """Whether this centre's frequency works the airspace the airport lies in. The sim's data gives one centre in pieces
    (its lower and upper airspace, say): pieces of one name on one frequency are the same controller."""
    if station.center.contains(airport.lat, airport.lon):
        return True
    over = centre_over(engine, airport)
    return over is not None and over.name == station.center.name and over.has_frequency(station.khz)


def weather_for(engine: Engine, airport: Airport, raw: SimState) -> Weather | None:
    """The airport's weather: its own report, the nearest one's, or the sim's where there is none."""
    from . import answers

    found = answers.weather_at(engine, airport, raw)
    if found is None and engine.metars:
        for miles, other in engine.db.nearest(airport.lat, airport.lon, WEATHER_WITHIN_NM, 12):
            found = engine.metars.weather(other.ident, airport.elev_ft) if miles > 0 else None
            if found is not None:
                break
    return found or from_snapshot(raw, airport.elev_ft)


def centre_brings_in(engine: Engine, airport: Airport) -> bool:
    """Whether the centre works the approach to this airport itself: nobody else does, it lies in a centre's airspace,
    and there is weather to choose a runway by."""
    if not uncontrolled(engine, airport) or centre_over(engine, airport) is None:
        return False
    weather = weather_for(engine, airport, engine.last_raw)
    return weather is not None and bool(engine.active_runways(airport, weather=weather))


# ---- the arrival, worked by the centre -------------------------------------------------------------------------------


def working(engine: Engine, station: AnyStation, issue: Issue | None, raw: SimState) -> tuple[AnyStation, Issue | None]:
    """(station, issue) as the rules of an approach controller want them: the centre itself, standing in for the approach
    controller its flight's destination does not have. Both as they are for anybody else."""
    from . import ifr

    flight, plan = engine.flight, engine.flight.plan
    if not is_centre(station) or station.center.oceanic or not plan or not plan.destination or "lat" not in raw:
        return station, issue
    if (flight.rules == "VFR" and not flight.emergency) or flight.hold or not flight.has_been_airborne:
        return station, issue
    airport = engine.db.airport(plan.destination)
    if airport is None or not uncontrolled(engine, airport) or not _works(engine, station, airport):
        return station, issue
    begun = flight.arrival is not None and flight.arrival.airport == airport.ident
    if not begun and distance_nm(raw["lat"], raw["lon"], airport.lat, airport.lon) > ifr.APPROACH_HANDOFF_NM:
        return station, issue
    weather = weather_for(engine, airport, raw)
    if weather is None or not engine.active_runways(airport, weather=weather):
        return station, issue  # nothing to choose a runway by
    return CentreApproach(station.center, station.khz, airport), Issue("", weather, raw.get("zulu_seconds") or 0.0)


def to_its_centre(
    engine: Engine, station: AnyStation, destination: Airport, raw: SimState, callsign: str, lead: str
) -> Reply | None:
    """'Contact Denver Center', for a destination with no controller of its own in another centre's airspace. None when
    there is no such centre."""
    from . import ifr

    centre, centers = centre_over(engine, destination), engine.centers
    if centre is None or centers is None or (is_centre(station) and _works(engine, station, destination)):
        return None
    flight, target = engine.flight, centers.station_for(centre, (destination.lat, destination.lon, 0.0), engine.db)
    centers.expect(target.khz, centre)
    ifr.expect_station(target.khz, target.key)
    flight.told_sector = flight.sector_ahead = centre.name
    text = f"{callsign}, {lead}contact {target.callsign} {say.frequency(target.khz)}"
    return ifr._reply(engine, text, {"frequency": f"{target.khz / 1000:.3f}"})


def advisory_words(engine: Engine, airport: Airport) -> tuple[str, dict]:
    """On final with nobody to clear it to land: over to the frequency where pilots talk to each other."""
    flight = engine.flight
    advisory = engine._handoff(airport, "ctaf", to_aircraft=True) or engine._handoff(airport, "unicom", to_aircraft=True)
    on = f" {advisory[1]}" if advisory else ""
    still_open = (
        ", report I F R cancellation on this frequency" if flight.rules == "IFR" and uses_faa_style(airport.ident) else ""
    )
    words = f"radar service terminated, change to advisory frequency{on} approved{still_open}"
    return words, {"frequency": advisory[2]} if advisory else {}


# ---- cancelling I F R ------------------------------------------------------------------------------------------------


def cancel(engine: Engine, station: AnyStation, issue: Issue | None, raw: SimState, callsign: str, hello: str) -> Reply:
    """'Cancel I F R': a visual flight from now on, where visual flight is allowed."""
    from . import ifr
    from .engine import Reply

    flight, faa = engine.flight, _faa(station)
    on_ground, feet = bool(raw.get("on_ground", True)), (raw.get("elevation_m") or 0.0) / 0.3048
    # A flight that was never cleared, and that radar has been treating as an instrument one because of its flight plan
    # or its height, cancels like any other: it was told "you are V F R already" and vectored on.
    if flight.rules != "IFR" and (on_ground or vfr.visual(flight, raw)):
        if on_ground:
            flight.said_rules = flight.said_rules if flight.rules else "VFR"
            return Reply(f"{callsign}, {hello}roger")
        if flight.arrival is None:
            return Reply(f"{callsign}, {hello}you are V F R already")
        vfr.own_way(flight)  # it had asked for vectors, and wants no more of them
        return Reply(f"{callsign}, {hello}roger, resume own navigation, maintain V F R")
    if not on_ground and feet >= (CLASS_A_FT if faa else VISUAL_TOP_FT):
        where = "in class Alpha airspace" if faa else "above flight level one niner five"
        return Reply(f"{callsign}, {hello}unable {where}, maintain I F R")
    at_tower = station.kind == "tower" and vfr.service(station) is None
    if not is_centre(station) and at_tower and not on_ground and not vfr.vmc(issue, faa):
        return Reply(f"{callsign}, {hello}unable, the weather at {station.place} is below V F R minima, maintain I F R")
    said = "I F R cancellation received"
    if not faa:
        zulu = raw.get("zulu_seconds")
        at = f" at {say.zulu_time(zulu)}" if zulu is not None else ""
        said = f"I F R flight cancelled{at}"
    before_departure = on_ground and not flight.has_been_airborne
    flight.rules = flight.said_rules = "VFR"
    flight.ifr_cancelled, flight.cleared_ft, flight.released_by, flight.release_ends = not on_ground, None, None, None
    flight.pending = None
    if before_departure:
        flight.squawk = None
        return Reply(f"{callsign}, {hello}{said}")
    if on_ground:
        return Reply(f"{callsign}, {hello}{said}, good day")
    if station.kind not in ifr.RADAR_KINDS:
        flight.arrival = None  # the tower has it: the runway and the landing clearance stand
        return Reply(f"{callsign}, {hello}{said}")
    flight.new_destination()
    flight.squawk = "1200" if faa else "7000"
    code = say.digits(flight.squawk) if faa else "seven thousand"
    radar = "radar service terminated, " if faa else ""
    return Reply(f"{callsign}, {hello}{said}, {radar}squawk {code}, frequency change approved", {"squawk": flight.squawk})


def on_its_own(flight: Flight) -> bool:
    """Closed its I F R flight plan in the air, and needs nothing: not an arrival to bring in. In an emergency, or sent to
    another airport since, it is brought in like any other."""
    return flight.ifr_cancelled and flight.rules == "VFR" and not flight.emergency and not flight.diverting


# ---- a clearance in the air ------------------------------------------------------------------------------------------


def _going_to(engine: Engine, intent: Intent) -> Airport | None:
    """The airport a clearance is asked to: the one said, else the plan's, else the one given before."""
    plan = engine.flight.plan
    return engine._destination_airport(intent.destination or (plan.destination if plan else None) or engine.flight.destination)


def pick_up(engine: Engine, intent: Intent, station: AnyStation, raw: SimState, callsign: str, hello: str) -> Reply | None:
    """'Request I F R clearance' from a flight in the air: the code, where to, how, and a level that clears the ground."""
    from . import ifr
    from .engine import Reply, _squawk

    flight, faa = engine.flight, _faa(station)
    if intent.flight_rules == "VFR" or "lat" not in raw:
        return None
    instruments_only = ifr._feet(raw) >= (CLASS_A_FT if faa else VISUAL_TOP_FT)  # the app was started in the cruise
    if flight.rules == "IFR" or (flight.rules is None and instruments_only):
        filed = engine.db.airport(flight.plan.destination) if flight.plan and flight.plan.destination else None
        where = flight.destination or (filed.spoken_name if filed else None)
        to = f" to {where}" if where else ""
        return Reply(f"{callsign}, {hello}you are cleared I F R{to} already")
    going = _going_to(engine, intent)
    if going is None:
        return Reply(f"{callsign}, {hello}say destination")
    if not is_centre(station) and station.kind not in ifr.RADAR_KINDS:
        target = who_clears(engine, station.airport, raw)
        if target is None:
            return None
        return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]} for I F R clearance", {"frequency": target[2]})
    if oceanic(station):
        return None
    if not flight.plan or flight.plan.destination != going.ident:
        engine._plan_from_clearance(flight.origin_ident, going.ident)
    plan, feet = flight.plan, ifr._feet(raw)
    assert plan is not None, "made above when there was none"
    floor = int(math.ceil(ifr.safe_floor_ft(engine, raw) / 1000) * 1000)
    wanted = int(intent.altitude or plan.cruise_ft or math.ceil(feet / 1000) * 1000)
    if station.kind != "center":
        wanted = min(wanted, max(APPROACH_TOP_FT, floor))
    goal = max(wanted, floor)
    level = ifr._next_level(feet, feet, goal) if goal > feet + 200 else goal
    flight.new_destination()
    flight.rules, flight.said_rules, flight.ifr_cancelled = "IFR", "IFR", False
    flight.following, flight.service, flight.vfr_from, flight.special_vfr = False, None, None, False
    flight.squawk, flight.cleared_ft, flight.destination = _squawk(engine._rng), level, going.spoken_name
    ident = station.airport.ident if station.airport else None
    if level > feet + 200:
        verb = "climb and maintain" if faa else "climb"
    elif level < feet - 200:
        verb = "descend and maintain" if faa else "descend"
    else:
        verb = "maintain"
    seen, code = ("radar contact" if faa else "identified"), f"squawk {say.digits(flight.squawk)}"
    route = "as filed" if plan.route else "via direct"
    where = f"{going.spoken_name} airport" if faa else going.spoken_name
    text = f"{callsign}, {hello}{code}, {seen}, cleared to {where} {route}, {verb} {ifr._level(engine, level, ident, faa)}"
    if feet < floor - 100:
        text += f", maintain own terrain clearance until reaching {ifr._level(engine, floor, ident, faa)}"
    return Reply(text, {"squawk": flight.squawk, "altitude": level}, "readback correct")


# ---- leaving a field with no controller ------------------------------------------------------------------------------


def who_clears(engine: Engine, airport: Airport, raw: SimState) -> tuple[str, str, str] | None:
    """(callsign, spoken frequency, 'nnn.nnn') of the radar controller that clears a flight where nobody on the ground
    does: the one listed for the airport, else the centre over it."""
    from . import ifr

    for kind in ("departure", "approach"):
        found = engine._handoff(airport, kind, to_aircraft=True)
        if found:
            return found
    centre, centers = centre_over(engine, airport), engine.centers
    if centre is None or centers is None:
        return None
    station = centers.station_for(centre, (airport.lat, airport.lon, 0.0), engine.db)
    centers.expect(station.khz, centre)
    ifr.expect_station(station.khz, station.key)
    return station.callsign, say.frequency(station.khz), f"{station.khz / 1000:.3f}"


def field(engine: Engine, raw: SimState) -> Airport | None:
    """The airport the aircraft is on the ground at, when nobody there gives a clearance."""
    airport = engine.standing_at(raw)
    return airport if airport is not None and clears_nobody(engine, airport) else None


def _minutes_words(engine: Engine, raw: SimState) -> str:
    """'one four three two', the time ten minutes from now; or 'in one zero minutes' where the sim gives no time."""
    zulu = raw.get("zulu_seconds")
    if zulu is not None:
        return f"by {say.zulu_time(zulu + RELEASE_S)}"
    return f"in {say.digits(str(RELEASE_S // 60))} minutes"


def on_the_ground(engine: Engine, intent: Intent, station: AnyStation, raw: SimState, callsign: str, hello: str) -> Reply | None:
    """A call to a radar controller from the ground: a clearance and a release where the field has nobody to give them.
    None where it has, and for a call that is not about either."""
    from . import ifr
    from .engine import Phase, Reply

    flight, faa = engine.flight, _faa(station)
    if intent.intent == "cancel_ifr":
        return cancel(engine, station, None, raw, callsign, hello)
    airport = field(engine, raw)
    if airport is None or oceanic(station):
        return None
    if intent.intent == "initial_call":
        return Reply(f"{callsign}, {hello}{'go ahead' if faa else 'pass your message'}")
    name = intent.intent
    if name == "ready_for_departure" and (flight.rules != "IFR" or flight.released_by != station.key):
        name = "request_clearance"  # the clearance comes first
    if name == "request_clearance":
        if intent.flight_rules == "VFR":
            return Reply(f"{callsign}, {hello}V F R departure at your discretion, call again when airborne")
        if flight.has_been_airborne:
            engine.reset()  # landed, and asking for the next leg
            flight = engine.flight
            flight.contacted.add(station.key)
        going = _going_to(engine, intent)
        if going is None or going.ident == airport.ident:
            return Reply(f"{callsign}, {hello}say destination")
        if not flight.plan or flight.plan.destination != going.ident:
            engine._plan_from_clearance(airport.ident, going.ident)
        flight.origin_ident, flight.said_rules, flight.ifr_cancelled = airport.ident, "IFR", False
        weather = weather_for(engine, airport, raw)
        issue = Issue("", weather, raw.get("zulu_seconds") or 0.0) if weather is not None else None
        reply = ifr.clearance(
            engine, airport, issue, raw, callsign, hello, uses_faa_style(airport.ident), "",
            "readback correct, report ready for departure",
        )  # fmt: skip
        flight.released_by, flight.release_ends = station.key, None
        reply.text += ", hold for release"
        return reply
    if name == "ready_for_departure":
        flight.release_ends, flight.phase = engine.now() + RELEASE_S, Phase.TAXI_OUT
        until = _minutes_words(engine, raw)
        if faa:
            return Reply(f"{callsign}, {hello}released for departure, clearance void if not off {until}, report airborne")
        return Reply(f"{callsign}, {hello}released for departure, release expires if not airborne {until}, report airborne")
    return None


def awaiting_airborne(engine: Engine, station: AnyStation, raw: SimState) -> bool:
    """Released, off the ground, and its "airborne" still to come: the controller lets it speak first."""
    flight = engine.flight
    if flight.release_ends is None or flight.released_by != station.key:
        return False
    origin = engine.db.airport(flight.origin_ident) if flight.origin_ident else None
    if origin is not None and (raw.get("elevation_m") or 0.0) / 0.3048 < origin.elev_ft + REPORTS_BY_FT:
        return True
    flight.release_ends = None
    return False


def watch_release(engine: Engine, station: AnyStation, raw: SimState, callsign: str) -> Reply | None:
    """The release that was not used in time is void: the pilot is told, and asks for another when ready."""
    from .engine import Reply

    flight = engine.flight
    if flight.release_ends is None or flight.released_by != station.key:
        return None
    if engine.now() < flight.release_ends or (raw.get("groundspeed_ms") or 0.0) > 15:
        return None  # in time, or on its takeoff roll
    flight.release_ends = None
    return Reply(f"{callsign}, your release is void, hold for release, report ready for departure", event="release_void")


# ---- the calls offered -----------------------------------------------------------------------------------------------


def clearance_call(engine: Engine, add: Callable[..., None]) -> None:
    """'Request I F R clearance' to where the flight is known to go, or with the destination to be asked for."""
    flight = engine.flight
    to = flight.plan.destination if flight.plan and flight.plan.destination else flight.destination
    if to:
        add("Request IFR clearance", f"request I F R clearance to {to}", "request_clearance", flight_rules="IFR", destination=to)
    else:
        add("Request IFR clearance…", "request I F R clearance to {destination}", "request_clearance", flight_rules="IFR",
            needs="destination")  # fmt: skip


def ground_suggestions(engine: Engine, station: AnyStation, raw: SimState, add: Callable[..., None]) -> None:
    """On a radar controller's frequency, on the ground."""
    flight = engine.flight
    if flight.has_been_airborne:
        if flight.rules == "IFR":
            add("Cancel IFR", "cancel I F R", "cancel_ifr")
        return
    if field(engine, raw) is None:
        return
    if flight.rules != "IFR" or flight.released_by != station.key:
        clearance_call(engine, add)
        return
    if flight.release_ends is None:
        runway = f"runway {say.runway(flight.runway)}, " if flight.runway else ""
        add("Ready for departure", f"{runway}ready for departure", "ready_for_departure")
    add("Cancel IFR", "cancel I F R", "cancel_ifr")


def air_suggestions(engine: Engine, station: AnyStation, issue: Issue | None, raw: SimState, add: Callable[..., None]) -> None:
    """In the air: a clearance for a visual flight, and the end of one for an instrument flight. That is offered all the
    way, not only on the arrival: where it cannot be had yet (`cancel`), the controller says why."""
    flight = engine.flight
    if vfr.visual(flight, raw):
        if is_centre(station) or station.kind != "tower" or (flight.plan and flight.plan.destination != station.airport.ident):
            clearance_call(engine, add)
        return
    if not flight.emergency:
        add("Cancel IFR", "cancel I F R", "cancel_ifr")
