"""Emergencies: what is wrong, the nearest airport that will do, and the priority a flight in trouble gets.

A mayday is answered at once on any frequency, with the code and, in the air, the nearest suitable airport: where it
is, how far, and its longest runway. What the pilot then asks for is the engine's usual business (a diversion, a
return, vectors), with nothing in the way of it: no hold, no speeds, the shortest final. Declaring minimum fuel is not
an emergency: it says only that there is no time for a delay. An aircraft that squawks 7600 cannot be heard, so it is
sent its instructions without waiting for a readback; one that squawks 7700 in silence is asked what is wrong.

Functions over the Engine, like ifr.py; every one runs under its lock. `said` reads a transmission's own words.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from . import phraseology as say
from .centers import is_centre, oceanic
from .navdata import bearing

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from .atis import Issue
    from .centers import AnyStation
    from .engine import Engine, Flight, Reply
    from .intents import Intent
    from .navdata import Airport
    from .simstate import SimState

# What can be wrong, or the reason for a diversion: how a controller says it, and the words that mean it.
NATURES = {
    "descent": ("emergency descent", r"emergency descent"),
    "pressurisation": ("pressurisation failure", r"pressuri[sz]ation|depressuri[sz]|decompression|cabin (?:pressure|altitude)"),
    "fire": ("fire on board", r"\bfire\b|\bsmoke\b|\bfumes\b"),
    "engine": ("engine failure", r"engine (?:failure|out|failed|shut ?down|problem|trouble|is out|has failed)|lost (?:an |the |our |one )?"
                                 r"(?:\w+ )?engine|flame ?out|bird ?strike|single engine"),
    "medical": ("medical emergency", r"medical|\bsick\b|\bill\b|heart attack|unconscious|passenger .*(?:doctor|hospital)|\bpax\b.*\bill\b"),
    "controls": ("flight control problem", r"flight controls?|hydraulic|\bflaps?\b|control problem"),
    "gear": ("landing gear problem", r"landing gear|\bgear\b"),
    "electrical": ("electrical failure", r"electrical|generator"),
    "icing": ("icing", r"\bicing\b|\bice\b"),
    "fuel": ("fuel", r"fuel (?:leak|emergency|shortage|problem|imbalance)|(?:low|short) (?:on|of) fuel|low fuel|due (?:to )?fuel"),
    "weather": ("weather", r"weather|thunderstorm|below minim|windshear|wind shear|crosswind"),
    "technical": ("technical problem", r"technical|mechanical|maintenance"),
    "operational": ("operational reasons", r"operational|company (?:request|reasons)"),
}  # fmt: skip
MEDICAL = ("medical",)
CABIN = ("descent", "pressurisation")  # the aircraft is going down now, whatever it is cleared to

# A runway an aircraft of each kind lands on with something in hand, in metres.
LANDING_NEEDS_M = {"heavy": 2400, "jets": 1800, "turboprops": 1200, "props": 600}
LOOK_NM = (40, 100, 200, 400)  # how far round the aircraft an airport is looked for, until one is found
NO_CONTROLLER_NM = {"heavy": 40, "jets": 40}  # an airport without a tower is taken as this much farther away by those
NO_CONTROLLER_LIGHT_NM = 10  # and as this much by the others, which need no fire engines
NO_APPROACH_NM = 15  # and one without an instrument approach as this much more
STEEPEST_FT_PER_NM = 600.0  # an airliner coming down as fast as it can
CABIN_LEVEL_FT = 10000  # where an aircraft that has lost its cabin pressure levels off, terrain allowing
LOW_FUEL_MIN = 30  # with less than this left a controller asks whether it is minimum fuel
LISTEN_S = 8.0  # a code is looked at once it has been set this long: the pilot may still be turning the knobs
BLIND_S = 12.0  # how long an instruction sent to an aircraft that cannot answer is left before the next


# ---- what was said ----------------------------------------------------------------------------------------------

UNITS = {
    "zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "tree": 3, "four": 4, "fower": 4, "five": 5, "fife": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "niner": 9,
}  # fmt: skip
TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19}  # fmt: skip
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
NUMBER = (
    r"(?:\d+|" + "|".join([*UNITS, *TEENS, *TENS, "hundred", "a hundred"]) + r")\b"
)  # whole words: not the "nine" of "nineteen"
NUMBERS = rf"({NUMBER}(?:[ -](?:and )?{NUMBER})*)"
HOURS = re.compile(rf"\b{NUMBERS}(?: and a (half))? hours?(?:,? (?:and )?(?:(a half)|{NUMBERS}(?: minutes?)?))?")
MINUTES = re.compile(rf"\b{NUMBERS} min(?:ute)?s?\b")
PEOPLE = re.compile(rf"\b{NUMBERS} (?:souls?|people|persons?|passengers?|pax|p ?o ?b\b|on ?board|aboard|of us|crew)")
PEOPLE_AFTER = re.compile(rf"\b(?:souls|persons|people)(?: on board)?,? {NUMBERS}\b")


LONGEST_H = 20  # no aircraft has more fuel than this: a longer time is a callsign run together with one


def number(words: str) -> int | None:
    """'one hundred and fifty', 'one five zero', 'twenty two', '150' -> the number."""
    total, digits = 0, ""
    for word in words.lower().replace("-", " ").split():
        if word in ("and", "a"):
            continue
        if word.isdigit():
            digits += word
        elif word in UNITS:
            if total and not digits:
                total += UNITS[word]
            else:
                digits += str(UNITS[word])
        elif word in TEENS or word in TENS:
            if digits:  # "one fifty"
                total, digits = int(digits) * 100, ""
            total += TEENS.get(word) or TENS[word]
        elif word == "hundred":
            total, digits = (int(digits) if digits else 1) * 100, ""
        else:
            return None
    if digits:
        total = total * 10 ** len(digits) + int(digits) if total and total % 10 else total + int(digits)
    return total if 0 <= total < 100000 else None


def said(transcript: str) -> dict:
    """What a transmission says of the trouble: its nature, how many minutes (of fuel, or to hold), how many people.
    Read from the words themselves: sums are not left to a language model."""
    text = re.sub(r"(\d)\.5(?= hours?\b)", r"\1 and a half", transcript.lower())
    # A comma is kept: it ends a number, as the callsign's in "speedbird 111, 8 minutes of fuel".
    text = " ".join(re.sub(r"[^a-z0-9', -]", " ", text).split()).replace("two point five hours", "two and a half hours")
    found: dict = {}
    plain = " ".join(text.replace(",", " ").split())
    nature = next((key for key, (_, words) in NATURES.items() if re.search(words, plain)), None)
    if nature:
        found["nature"] = nature
    people = PEOPLE.search(text) or PEOPLE_AFTER.search(text)
    if people:
        count = number(people.group(1))
        if count and count < 1000:
            found["people"] = count
        text = text.replace(people.group(0), " ")
    hours = HOURS.search(text)
    if hours:
        whole = number(hours.group(1)) or 0
        if whole > LONGEST_H:  # a callsign said just before it: "speedbird one two three, two hours"
            whole = number(hours.group(1).split()[-1]) or 0
        rest = 30 if hours.group(2) or hours.group(3) else number(hours.group(4)) if hours.group(4) else 0
        found["minutes"] = whole * 60 + (rest or 0)
    else:
        minutes = MINUTES.search(text)
        if minutes:
            # A callsign said just before it is no part of it: "speedbird 457, thirty minutes".
            words = minutes.group(1).split()
            counts = (number(" ".join(words[first:])) or 0 for first in range(len(words)))
            count = next((count for count in counts if count <= LONGEST_H * 60), 0)
            if count:
                found["minutes"] = count
    return found


def duration(minutes: int) -> str:
    """90 -> 'one hour three zero minutes'."""
    hours, rest = divmod(int(minutes), 60)
    parts = [f"{say.digits(hours)} hour{'' if hours == 1 else 's'}"] if hours else []
    if rest or not hours:
        parts.append(f"{say.digits(rest)} minute{'' if rest == 1 else 's'}")
    return " ".join(parts)


def fuel_left_min(raw: SimState) -> int | None:
    """How long the fuel on board lasts at what the engines burn now, from the sim; None where it does not say."""
    total, flow = raw.get("fuel_kg"), raw.get("fuel_flow_kg_s")
    burn = (
        sum(value for value in flow if isinstance(value, (int, float)) and value > 0)
        if isinstance(flow, list)
        else flow
        if isinstance(flow, (int, float))
        else None
    )
    if not isinstance(total, (int, float)) or not burn or burn <= 0 or total <= 0:
        return None
    return int(min(total / burn / 60, 24 * 60))


def particulars(engine: Engine, raw: SimState) -> str:
    """'two hours one zero minutes fuel remaining', for a suggested call; empty where the sim does not give the fuel."""
    minutes = fuel_left_min(raw)
    if minutes is None:
        return ""
    rounded = minutes if minutes < 20 else int(minutes / 10) * 10
    return f"{duration(rounded)} fuel remaining"


# ---- where to go ------------------------------------------------------------------------------------------------


def suitable(engine: Engine, raw: SimState) -> tuple[float, Airport] | None:
    """(miles, airport) of the nearest airport this aircraft can land at: a hard runway long enough for its kind,
    weather it can get in with. One with a controller and an approach is worth a few miles more. None over an ocean."""
    from . import answers, ifr
    from .taxi import aircraft_category

    if "lat" not in raw:
        return None
    category = aircraft_category(raw.get("aircraft_type"), engine._airline() is not None)
    need, alone = LANDING_NEEDS_M[category], NO_CONTROLLER_NM.get(category, NO_CONTROLLER_LIGHT_NM)
    height = (raw.get("elevation_m") or 0.0) / 0.3048
    for radius in LOOK_NM:
        ranked = []
        for miles, airport in engine.db.with_runway(raw["lat"], raw["lon"], radius, need):
            weather = answers.weather_at(engine, airport, raw)
            approaches = bool(engine.procedures(airport.ident).approaches)
            visual = weather is None or ifr.visual_weather(weather)
            if not visual and not approaches:
                continue  # no way down through the cloud
            controlled = any(freq.kind == "tower" for freq in airport.freqs)
            # No airport is reached sooner than the aircraft gets down to it: of two within that, the better one.
            to_fly = max(miles, (height - airport.elev_ft) / STEEPEST_FT_PER_NM)
            cost = to_fly + (0 if controlled else alone) + (0 if approaches else NO_APPROACH_NM)
            ranked.append((round(cost), miles, airport))
        # One a little beyond this circle may still be the better: looked for further out until none can be.
        if ranked and (min(ranked, key=lambda found: found[:2])[0] <= radius or radius == LOOK_NM[-1]):
            _, miles, airport = min(ranked, key=lambda found: found[:2])
            return miles, airport
    return None


def _where(raw: SimState, airport: Airport, miles: float, faa: bool) -> str:
    """'Westfield, at your two o'clock, two five miles, longest runway seven thousand feet'."""
    clock = (
        round(((bearing(raw["lat"], raw["lon"], airport.lat, airport.lon) - (raw.get("heading_true") or 0.0)) % 360) / 30) or 12
    )
    longest = max(runway.length_m for runway in airport.runways)
    length = (
        f"{say.altitude(int(longest / 0.3048 / 100) * 100)} feet" if faa else f"{say.altitude(int(longest / 100) * 100)} metres"
    )
    hour = "one two" if clock == 12 else "one one" if clock == 11 else "one zero" if clock == 10 else say.digits(clock)
    distance = "overhead" if miles < 1.5 else f"at your {hour} o'clock, {say.miles(miles)}"
    return f"{airport.spoken_name}, {distance}, longest runway {length}"


# ---- declared ---------------------------------------------------------------------------------------------------


def note(flight: Flight, intent: Intent, now: float) -> None:
    """Keep what the pilot has said of the trouble, whatever call it came with."""
    if intent.nature:
        flight.nature = intent.nature
    if intent.people:
        flight.people = intent.people
    if intent.minutes is not None and intent.intent != "request_hold":
        flight.fuel_min, flight.fuel_at = intent.minutes, now


def declare(
    engine: Engine, intent: Intent, station: AnyStation, raw: SimState, variation: float, callsign: str, hello: str
) -> Reply:
    """Mayday and pan-pan: acknowledged at once, on any frequency. In the air, with what helps the pilot decide."""
    from . import ifr

    flight = engine.flight
    first, airborne = not flight.emergency, not bool(raw.get("on_ground", True)) and "lat" in raw
    if first:
        flight.code_before = flight.squawk
    flight.emergency = "mayday" if intent.intent == "mayday" else "pan pan"
    flight.squawk, flight.services_told, flight.minimum_fuel = "7700", False, False
    flight.code_asked = "7700"
    note(flight, intent, engine.now())
    nature = f", {NATURES[flight.nature][0]}" if flight.nature in NATURES else ""
    lead = f"roger {flight.emergency}{nature}, squawk seven seven zero zero, "
    radar = station.kind in ifr.RADAR_KINDS and not (oceanic(station))
    if airborne and radar and flight.nature in CABIN:
        return _cabin(engine, station, raw, callsign, f"{hello}{lead}")
    if airborne and radar and intent.destination and engine._destination_airport(" ".join(intent.destination.split())):
        return ifr.divert(engine, intent, station, raw, variation, callsign, f"{hello}{lead}")
    return ifr._reply(engine, f"{callsign}, {hello}{lead}{_offer(engine, station, raw) if airborne else ''}say intentions")


def _offer(engine: Engine, station: AnyStation, raw: SimState) -> str:
    """'nearest suitable airport Westfield, at your two o'clock, …, '; nothing for one that is landing already."""
    from . import ifr

    flight = engine.flight
    if station.airport and (flight.phase.value == "cleared to land" or flight.awaiting_landing):
        return ""
    found = suitable(engine, raw)
    if found is None:
        return ""
    miles, airport = found
    if not is_centre(station) and station.kind == "tower" and station.airport.ident == airport.ident:
        return ""  # its own tower: there is nothing to tell it
    flight.offered = airport.ident
    return f"nearest suitable airport {_where(raw, airport, miles, ifr._faa(station))}, "


def _cabin(engine: Engine, station: AnyStation, raw: SimState, callsign: str, lead: str) -> Reply:
    """An emergency descent is under way, not asked for: the controller gives the lowest level that is safe, the
    pressure if it is an altitude, and where to go. None of it is read back by a crew on oxygen."""
    from . import ifr

    flight, faa = engine.flight, ifr._faa(station)
    floor = max(int(math.ceil(ifr.safe_floor_ft(engine, raw) / 1000) * 1000), CABIN_LEVEL_FT)
    ident = station.airport.ident if station.airport else None
    if ifr._feet(raw) <= floor + 500:
        return ifr._reply(engine, f"{callsign}, {lead}{_offer(engine, station, raw)}say intentions")
    flight.cleared_ft, flight.descent_given, flight.descent_discretion, flight.via_arrival = floor, True, False, False
    flight.hold = None
    if flight.arrival:
        flight.arrival.hold = None
    level = ifr._level(engine, floor, ident, faa)
    pressure = ifr._pressure_with(engine, station, floor, faa, raw)
    return ifr._reply(
        engine, f"{callsign}, {lead}descent approved, not below {level}{pressure}, {_offer(engine, station, raw)}say intentions"
    )


def cancel(engine: Engine, callsign: str, hello: str) -> Reply:
    from .engine import Reply

    flight = engine.flight
    if not flight.emergency:
        return Reply(f"{callsign}, {hello}roger")  # nothing declared: nothing to cancel
    flight.emergency, flight.squawk, flight.code_before = None, flight.code_before, None
    flight.nature = flight.offered = None
    flight.code_asked = "7700"  # still set for a moment: not asked about
    if not flight.squawk:
        return Reply(f"{callsign}, roger, emergency cancelled")
    code = f"squawk {say.digits(flight.squawk)}"
    return Reply(f"{callsign}, roger, emergency cancelled, {code}", {"squawk": flight.squawk})


def minimum_fuel(
    engine: Engine, station: AnyStation, issue: Issue | None, raw: SimState, variation: float, callsign: str, hello: str
) -> Reply:
    """'Minimum fuel': no emergency and no priority, but nothing that would add a delay."""
    from . import ifr

    flight = engine.flight
    flight.minimum_fuel = True
    note(flight, _named(nature="fuel"), engine.now())
    if flight.hold:
        from . import holding

        return holding.leave(engine, station, raw, callsign, f"{hello}roger minimum fuel, ")
    arrival = flight.arrival
    if arrival and arrival.hold and not is_centre(station) and arrival.airport == station.airport.ident:
        return ifr._leave_hold(engine, station, issue, raw, variation, callsign, f"{hello}roger minimum fuel, ")
    return ifr._reply(engine, f"{callsign}, {hello}roger minimum fuel, no delay expected")


def _named(**fields: Any) -> Intent:
    from .intents import Intent

    return Intent(**fields)


def details(engine: Engine, intent: Intent, raw: SimState, callsign: str, hello: str) -> Reply:
    """The reason for a diversion, the fuel left, the people on board: noted, and acted on where it calls for it."""
    from . import ifr

    flight = engine.flight
    note(flight, intent, engine.now())
    if flight.emergency:
        tail = ", medical assistance will meet you" if flight.nature in MEDICAL else ", emergency services have been informed"
        return ifr._reply(engine, f"{callsign}, {hello}roger{tail}")
    low = flight.fuel_min is not None and flight.fuel_min < LOW_FUEL_MIN and not flight.minimum_fuel
    if low and intent.minutes is not None and not bool(raw.get("on_ground", True)):
        reply = ifr._reply(engine, f"{callsign}, {hello}roger, confirm you are declaring minimum fuel")
        reply.asks = {"intent": {"intent": "minimum_fuel"}}
        return reply
    tail = ", medical assistance will meet you" if intent.nature in MEDICAL else ""
    return ifr._reply(engine, f"{callsign}, {hello}roger{tail}")


def ask(flight: Flight) -> str:
    """What is still wanted of a flight on its way somewhere else, to be said once it has read its clearance back."""
    if flight.emergency:
        wanted = [] if flight.fuel_min is not None else ["fuel remaining"]
        wanted += [] if flight.people else ["persons on board"]
        return f"when able say {' and '.join(wanted)}" if wanted else ""
    wanted = [] if flight.nature else ["the reason for your diversion"]
    wanted += [] if flight.fuel_min is not None else ["fuel remaining"]
    return f"say {' and '.join(wanted)}" if wanted else ""


def hurried(flight: Flight) -> bool:
    """Whether the flight is to be given no delay: it declared an emergency, or minimum fuel."""
    return bool(flight.emergency or flight.minimum_fuel)


# ---- what its transponder says ----------------------------------------------------------------------------------


def watch(engine: Engine, station: AnyStation, raw: SimState, callsign: str) -> Reply | None:
    """A code for trouble set without a word: 7700 is asked about; 7600 is an aircraft that cannot be heard."""
    from . import ifr

    flight = engine.flight
    squawk = raw.get("squawk")
    if squawk is None or bool(raw.get("on_ground", True)):
        return None
    code = f"{int(squawk):04d}"
    if code != flight.code_asked and flight.code_asked:
        flight.code_asked = None  # set back: should it come again, it is asked about again
    if code not in ("7600", "7700"):
        flight.code_since = None
        if flight.no_radio:
            flight.no_radio = False
        return None
    if flight.code_since is None or flight.code_since[0] != code:
        flight.code_since = (code, engine.now())
        return None
    if engine.now() - flight.code_since[1] < LISTEN_S or flight.code_asked == code:
        return None
    if code == "7700":
        if flight.emergency or station.key not in flight.contacted:
            return None
        flight.code_asked = code
        return ifr._reply(engine, f"{callsign}, observe you squawking seven seven zero zero, say intentions", event="code_seen")
    flight.code_asked, flight.no_radio, flight.pending = code, True, None
    flight.contacted.add(station.key)
    return ifr._reply(
        engine, f"{callsign}, {station.callsign}, radio failure observed, if you read, squawk ident", event="code_seen"
    )


def blind(engine: Engine, station: AnyStation, issue: Issue | None, raw: SimState, variation: float, callsign: str) -> tuple:
    """(whether the flight cannot be heard, what is sent to it now). It cannot check in and cannot read back: each
    controller it tunes takes it as having called, and each instruction as taken, at its ident or after a while."""
    from . import ifr

    flight = engine.flight
    if not flight.no_radio or bool(raw.get("on_ground", True)):
        return False, None
    ident = bool(raw.get("ident"))
    if flight.code_asked == "7600" and ident and not flight.ident_seen:
        flight.ident_seen = True
        return True, ifr._reply(engine, f"{callsign}, ident observed, acknowledge all instructions with ident")
    if flight.pending is not None and (ident or engine.now() - flight.pending_at > BLIND_S):
        from .engine import handed_on

        pending, flight.pending = flight.pending, None
        handed_on(flight, pending)
    if flight.pending is not None:
        return True, None
    if station.key not in flight.contacted and (station.kind in ifr.RADAR_KINDS or station.kind == "tower"):
        name = "inbound" if station.kind == "tower" else "check_in"
        return True, engine._decide(_named(intent=name), station, issue, raw, variation, callsign)
    return False, None


def heard_again(engine: Engine, intent: Intent, reply: Reply | None, callsign: str) -> Reply | None:
    """A call from a flight taken for one without a radio: it is heard, and gets its code back."""
    from .engine import Reply

    flight = engine.flight
    flight.no_radio = flight.ident_seen = False
    code = f"squawk {say.digits(flight.squawk)}" if flight.squawk and flight.squawk != "7600" else ""
    if not code:
        return reply
    if reply is None or not reply.text or intent.intent in ("radio_check", "initial_call"):
        return Reply(f"{callsign}, reading you five, {code}", {"squawk": flight.squawk})
    if "squawk" not in reply.expect and not reply.correction:
        reply.text += f", {code}"
        reply.expect = {**reply.expect, "squawk": flight.squawk}
    return reply


# ---- the calls offered ------------------------------------------------------------------------------------------


def suggestions(engine: Engine, raw: SimState, add: Callable[..., None]) -> None:
    """The calls of a flight in trouble, and at the end of the list the ones that declare it."""
    flight = engine.flight
    fuel = particulars(engine, raw)
    if flight.emergency:
        if flight.offered and not flight.diverting and not (flight.plan and flight.plan.destination == flight.offered):
            add(f"Divert to {flight.offered}", f"request diversion to {flight.offered}", "request_diversion",
                destination=flight.offered)  # fmt: skip
        if fuel:
            add("Fuel remaining", fuel, "report_details", minutes=fuel_left_min(raw))
        add("Cancel emergency", "cancel emergency", "cancel_emergency")
        return
    if not flight.minimum_fuel:
        add("Minimum fuel", "minimum fuel", "minimum_fuel")
    add("Declare an emergency", "mayday, mayday, mayday, declaring an emergency", "mayday")
    add("Pan-pan", "pan pan, pan pan, pan pan", "pan_pan")
