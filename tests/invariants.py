"""What must hold for everything a controller says, in every test there is.

Most faults found in flight were not crashes. The controller said something no controller would: a climb to the level the
aircraft was at, a takeoff clearance to a flight with no clearance, a frequency no civil radio has, "one miles". A test
written for one such fault finds that one again. These rules are for the kind.

`conftest.py` puts `Watch` between every test and `Engine.handle` and `Engine.tick`, so each rule is held to in every
unit test, golden flight, random call and simulated flight. A rule that a test breaks on purpose is named by the test:

    @pytest.mark.breaks("climbs and descents go the right way")

To add a rule: a function that takes a `Said` and yields what is wrong, under `@rule("what always holds")`. Write what
no controller may do in any state, not what one flight wanted. tests/test_invariants.py shows that each finds its fault.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from proatc import ifr
from proatc import phraseology as say
from proatc.engine import Phase
from proatc.navdata import AIRBAND_KHZ, distance_nm
from proatc.replychecks import CONTACT, RUNWAY, SQUAWK, spoken_khz
from proatc.verify import BAD_TEXT

RULES: dict[str, Callable[[Said], Iterator[str]]] = {}
OF_A_FLIGHT: list[str] = []


def rule(name: str, of_a_flight: bool = False) -> Callable:
    """`of_a_flight`: it holds from one moment of a flight to the next, not where a test moves the aircraft at random."""

    def keep(check: Callable[[Said], Iterator[str]]) -> Callable:
        assert name not in RULES
        RULES[name] = check
        if of_a_flight:
            OF_A_FLIGHT.append(name)
        return check

    return keep


@dataclass
class Before:
    """What the flight had when the controller was asked, or looked."""

    cleared_ft: int | None
    squawk: str | None
    phase: Phase
    going_around: bool
    rules: str | None
    contacted: set[str]
    owed: dict[str, Any]  # what the pilot still has to read back


@dataclass
class Said:
    text: str
    expect: dict[str, Any]
    engine: Any
    station: Any
    raw: dict[str, Any]
    before: Before
    intent: Any = None  # None: said by itself
    feet: float | None = None  # as radar reads it
    airports: list[Any] = field(default_factory=list)  # those the flight has to do with

    @property
    def flight(self) -> Any:
        return self.engine.flight

    @property
    def repeated(self) -> bool:
        """Said again, word for word: right when it was said first, whatever has happened since."""
        return "I say again" in self.text or getattr(self.intent, "intent", "") == "say_again"

    @property
    def on_ground(self) -> bool:
        return bool(self.raw.get("on_ground"))

    @property
    def airborne(self) -> bool:
        return "on_ground" in self.raw and not self.on_ground


# ---- how it reads ------------------------------------------------------------------------------------------------------

ONE = re.compile(r"(?<!zero )(?<!one )(?<!two )(?<!three )(?<!four )(?<!five )(?<!six )(?<!seven )(?<!eight )(?<!niner )"
                 r"(?<!decimal )\bone (miles|minutes|hours|knots|degrees|aircraft are)\b")  # fmt: skip
ARTICLE = re.compile(r"\ba (eight|eleven|eighteen|ILS|I L S|R NAV|N D B|hour|instrument|intersection|approach|arrival)\b")
TWICE = re.compile(r"\b([A-Za-z]{3,}) \1\b", re.I)
SAID_TWICE = {"mayday", "pan"} | set(say.DIGITS) | set(say.LETTERS)
# A role after another role, or an abbreviation nobody says: how the sim's own labels leak into a name.
ROLES = r"(?:Tower|Ground|Delivery|Approach|Departure|Center|Control|Information|Radio|Radar)"
TWO_ROLES = re.compile(rf"\b(?:Tower|Ground|Approach|Departure|Center) {ROLES}\b")
ABBREVIATED = re.compile(
    r"\b(Clnc|Clr|Cln|Regl|Rgl|Rgnl|Intl|Arpt|Aprt|Twr|Gnd|Cntr|Ctr|Atis|Afis|Ctaf|Dep|App|Del|Muni|Fld|Co)\b"
)


@rule("what is said can be said")
def reads_right(said: Said) -> Iterator[str]:
    if found := BAD_TEXT.search(said.text):
        yield f"{found.group(0)!r}"
    if found := re.search(r"(?<!Sector )(?<!\d,)\b\d+\b(?!,\d{3} metres)", said.text):  # a test's airports may be called EDA0
        yield f"{found.group(0)}, not spelled out"
    if said.text.count("(") != said.text.count(")") or said.text.count('"') % 2:
        yield "a bracket or a quotation mark left open"
    if found := ONE.search(said.text) or ARTICLE.search(said.text):
        yield f"{found.group(0)!r}"
    for word in TWICE.findall(said.text):
        if word.lower() not in {each.lower() for each in SAID_TWICE}:
            yield f"'{word} {word}'"


@rule("a station has a place and one role")
def named_as_said(said: Said) -> Iterator[str]:
    names = [said.station.callsign, *(name for name, _ in CONTACT.findall(said.text))]
    for name in names:
        if found := ABBREVIATED.search(name) or TWO_ROLES.search(name):
            yield f"{found.group(0)!r} in {name!r}"
        if re.fullmatch(ROLES, name):
            yield f"{name!r} names no place"


# ---- what a pilot can do with it ----------------------------------------------------------------------------------------


@rule("a frequency given is one the radio has")
def in_the_airband(said: Said) -> Iterator[str]:
    given = [spoken_khz(words) for _, words in CONTACT.findall(said.text)]
    if "frequency" in said.expect:
        given.append(round(float(said.expect["frequency"]) * 1000))
    for khz in given:
        if not AIRBAND_KHZ[0] <= khz <= AIRBAND_KHZ[1]:
            yield f"{khz / 1000:.3f}"


@rule("what has to be read back was said", of_a_flight=True)
def readback_was_said(said: Said) -> Iterator[str]:
    ways: dict[str, Callable[[Any], list[str]]] = {
        "altitude": lambda feet: [say.altitude(feet), f"flight level {say.digits(f'{round(feet / 100):03d}')}"],
        "heading": lambda degrees: [say.heading(degrees)],
        "squawk": lambda code: [say.digits(code), "seven thousand"] if code == "7000" else [say.digits(code)],
        "frequency": lambda mhz: [say.frequency(round(float(mhz) * 1000))],
        "runway": lambda ident: [say.runway(ident)],
    }
    for item, spoken in ways.items():
        value = said.expect.get(item)
        if (
            value is not None
            and "read back your" not in said.text  # asked for what was said before, by now put aside for something else
            and said.before.owed.get(item) != value
            and not any(way.lower() in said.text.lower() for way in spoken(value))
        ):
            yield f"{item} {value}"


@rule("a runway named is one there is")
def runway_exists(said: Said) -> Iterator[str]:
    ends = {say.runway(end) for airport in said.airports for each in airport.runways for end in (each.end1, each.end2)}
    if not ends or getattr(said.intent, "runway", None):
        return  # nowhere to look, or the pilot's own words said back: "unable runway three five"
    for named in RUNWAY.findall(re.sub(r"longest runway|unable runway", "", said.text)):
        if named not in ends:
            yield f"runway {named}"


# ---- levels -------------------------------------------------------------------------------------------------------------

TO_CLIMB = re.compile(r"(?<!when )(?<!own )\bclimb (?:and maintain|to|flight level|altitude)\b")
TO_DESCEND = re.compile(r"(?<!when )(?<!own )\bdescend (?:and maintain|to|flight level|altitude)\b")
LEVEL_FT = 300


@rule("climbs and descents go the right way", of_a_flight=True)
def right_way(said: Said) -> Iterator[str]:
    feet, given = said.feet, said.expect.get("altitude")
    if feet is None or given is None or not said.airborne or said.repeated:
        return
    if TO_CLIMB.search(said.text) and given < feet - LEVEL_FT:
        yield f"a climb to {given} at {feet:.0f}"
    if TO_DESCEND.search(said.text) and given > feet + LEVEL_FT:
        yield f"a descent to {given} at {feet:.0f}"
    if TO_CLIMB.search(said.text) and abs(given - feet) < LEVEL_FT / 3 and abs(said.raw.get("vs_fpm") or 0) < 100:
        yield f"a climb to {given} by an aircraft level there"


@rule("a level given is above the ground", of_a_flight=True)
def above_the_field(said: Said) -> Iterator[str]:
    given = said.expect.get("altitude")
    if given is None or not said.airports or "lat" not in said.raw:
        return
    near = [a for a in said.airports if distance_nm(said.raw["lat"], said.raw["lon"], a.lat, a.lon) < 15]
    for airport in near:
        if given < airport.elev_ft + 500:
            yield f"{given} ft at {airport.ident}, {airport.elev_ft:.0f} ft high"
    if given > 60000:
        yield f"{given} ft"


@rule("a pilot is not blamed for a level kept", of_a_flight=True)
def no_false_bust(said: Said) -> Iterator[str]:
    if "check your altitude" in said.text or "check your level" in said.text:
        level = said.before.cleared_ft
        if level is not None and said.feet is not None and abs(said.feet - level) < 200 and "low altitude" not in said.text:
            yield f"at {said.feet:.0f} ft, cleared to {level}"


@rule("the cleared level and the squawk change only when said", of_a_flight=True)
def changes_are_said(said: Said) -> Iterator[str]:
    flight, before = said.flight, said.before
    if flight.squawk != before.squawk and flight.squawk and before.squawk and said.text:
        if say.digits(flight.squawk) not in said.text and not (flight.squawk == "7000" and "seven thousand" in said.text):
            yield f"squawk {before.squawk} to {flight.squawk}"
    for code in SQUAWK.findall(said.text):
        if flight.squawk and not said.repeated and code.strip() != say.digits(flight.squawk):
            yield f"squawk {code.strip()} said, {flight.squawk} kept"


# ---- clearances ---------------------------------------------------------------------------------------------------------


@rule("a clearance fits where the aircraft is", of_a_flight=True)
def fits_the_place(said: Said) -> Iterator[str]:
    text = said.text
    if said.repeated:
        return
    if said.airborne:
        for words in (
            "cleared for takeoff",
            "line up and wait",
            "push and start approved",
            "push back approved",
            "taxi to holding",
        ):
            if words in text and "touch" not in text and (said.raw.get("agl_m") or 0) > 60:
                yield f"'{words}' in the air"
        for name, _ in CONTACT.findall(text):
            if name.endswith((" Delivery", " Ground")) and (said.raw.get("agl_m") or 0) > 60:
                yield f"sent to {name} in the air"
    elif said.on_ground:
        if "cleared to land" in text and (said.raw.get("groundspeed_ms") or 0) < 15:
            yield "'cleared to land' on the ground"
        if "heading" in said.expect and "departure" not in text and "runway heading" not in text and "after" not in text:
            if (said.raw.get("groundspeed_ms") or 0) < 5 and "cleared for takeoff" not in text and "climb" not in text:
                yield "a heading to a parked aircraft"


@rule("no takeoff clearance before the I F R clearance", of_a_flight=True)
def cleared_before_takeoff(said: Said) -> Iterator[str]:
    flight = said.flight
    if "cleared for takeoff" not in said.text or flight.rules == "VFR" or flight.has_been_airborne or flight.said_rules == "VFR":
        return
    plan = flight.plan
    if plan and plan.origin and flight.squawk is None and flight.rules != "IFR":
        if any(airport.ident == plan.origin for airport in said.airports[:1]):
            yield f"{plan.origin} to {plan.destination}, never cleared"


@rule("a landing clearance stands until the approach is broken off", of_a_flight=True)
def landing_stands(said: Said) -> Iterator[str]:
    if said.before.phase == Phase.LANDING_CLEARED and said.airborne and "continue approach" in said.text:
        yield "'continue approach' to a flight cleared to land"


@rule("a visual flight finds its own way", of_a_flight=True)
def visual_is_left_alone(said: Said) -> Iterator[str]:
    flight = said.flight
    if flight.rules != "VFR" or said.before.rules != "VFR" or flight.emergency or not said.airborne:
        return
    asked = getattr(said.intent, "intent", "") or ""
    if "heading" in said.expect and not said.flight.arrival and "vector" not in asked and "return" not in asked:
        yield f"heading {said.expect['heading']}"


# ---- the watch ----------------------------------------------------------------------------------------------------------


SILENCE = "a silence has its reason"  # every one was shown as "Readback correct"


class Watch:
    """Between the tests and the engine: every reply is held to every rule."""

    def __init__(self) -> None:
        self.broken: list[tuple[str, str]] = []  # (the rule, what was said and how it broke it)
        self.heard = 0

    def before(self, engine: Any) -> Before:
        flight = engine.flight
        owed = dict(flight.pending.expect) if flight.pending else {}
        return Before(
            flight.cleared_ft, flight.squawk, flight.phase, flight.going_around, flight.rules, set(flight.contacted), owed
        )

    def look(self, engine: Any, before: Before, intent: Any, station: Any, raw: dict[str, Any], reply: Any) -> None:
        if reply is not None and not reply.text and not reply.note and intent is not None:
            self.broken.append((SILENCE, f"nothing said to {intent.intent!r}, and no word of why (Reply.note)"))
        if reply is None or not reply.text:
            return
        self.heard += 1
        idents = [getattr(station.airport, "ident", None), getattr(engine.flight.plan, "origin", None)]
        idents += [getattr(engine.flight.plan, "destination", None), engine.flight.destination, engine.flight.origin_ident]
        airports = {}
        for ident in idents:
            airport = engine.db.airport(ident) if ident and engine.db is not None else None
            if airport is not None:
                airports.setdefault(airport.ident, airport)
        if getattr(station, "airport", None) is not None:
            airports.setdefault(station.airport.ident, station.airport)
        feet = ifr._feet(raw) if raw.get("elevation_m") is not None or raw.get("pressure_alt_ft") is not None else None
        said = Said(reply.text, reply.expect or {}, engine, station, raw, before, intent, feet, list(airports.values()))
        for name, check in RULES.items():
            for wrong in check(said):
                self.broken.append((name, f"{wrong}\n      {station.callsign}: {reply.text}"))
