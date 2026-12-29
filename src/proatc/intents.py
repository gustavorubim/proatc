"""Turn a pilot transmission into a structured intent with the language model.

The model only interprets speech here. What the controller answers is decided by engine.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

from . import heard, stands
from .emergency import NATURES, said
from .outside import number, read_json

if TYPE_CHECKING:
    from typing import Any

INTENTS = {
    "radio_check": "radio check or test call",
    "initial_call": "only a greeting or callsign, no request yet",
    "request_clearance": "asks for an IFR or VFR clearance, on the ground or in the air (to pick up IFR)",
    "request_pushback": "asks for push back, start-up, or both",
    "request_taxi": "asks to taxi (for departure, or to parking after landing)",
    "ready_for_departure": "ready for departure / ready for takeoff / holding short ready / lined up",
    "inbound": "airborne first call wanting to land or join the circuit, or established on an approach",
    "position_report": "reports downwind, base or final, or asks for landing clearance or whether it is cleared to land",
    "check_in": "first call to a departure, approach or en-route controller, giving altitude or level",
    "request_climb": "asks for a higher level",
    "request_descent": "asks for descent",
    "established": "reports established on the localiser, I L S or final approach course",
    "request_direct": "asks to route direct to a waypoint",
    "request_reroute": "asks for a new or different route, naming two or more waypoints or airways (set route)",
    "mayday": "declares an emergency: mayday, or declaring an emergency",
    "pan_pan": "declares an urgency: pan-pan",
    "cancel_emergency": "cancels a mayday or pan-pan",
    "minimum_fuel": "declares minimum fuel, without declaring an emergency",
    "report_details": (
        "tells what the controller asked about an emergency or a diversion: its reason, the fuel remaining, or how many "
        "people are on board"
    ),
    "request_flight_following": "a V F R flight asking for flight following, traffic service or radar service",
    "cancel_flight_following": "cancels flight following or radar service, or leaves the frequency V F R",
    "request_hold": "asks to hold (with fix set when a waypoint is named), or for a delay before the approach",
    "cancel_hold": "in a hold, says ready for the approach, ready to proceed, or asks to leave the hold",
    "request_weather": "asks for the wind, the Q N H or altimeter, or the weather at an airport, in any words",
    "request_deviation": "asks to deviate left or right of track, usually to avoid weather",
    "clear_of_weather": "reports clear of weather or able to resume navigation",
    "request_approach": "asks for a particular type of instrument approach (I L S, R NAV, V O R, localiser, N D B)",
    "request_visual": "reports the field or the runway in sight, or asks for a visual approach",
    "request_diversion": 'asks to divert to another airport, to the alternate, or to the nearest suitable airport (destination "nearest")',
    "request_crossing": "on the ground, holding short of a runway or asking to cross it",
    "request_progressive": "asks for progressive taxi instructions, or is unsure where to taxi",
    "request_transit": "airborne, asks to cross or transit a control zone or controlled airspace without landing",
    "report_leaving": "reports leaving or clear of the zone, or asks for a frequency change or to leave the frequency for a while",
    "request_special_vfr": "asks for special V F R",
    "request_circuits": "asks for circuits, closed traffic, or to remain in the pattern",
    "request_low_approach": "asks for a low approach or a low pass",
    "request_extend_downwind": "in the circuit, asks to extend the downwind leg",
    "request_orbit": "in the circuit, asks for an orbit or a three-sixty turn (set direction when left or right is said)",
    "request_full_stop": "in the circuit, says the next landing is a full stop",
    "request_taxi_back": "after landing, asks to taxi back to the runway for another takeoff or circuit",
    "cancel_ifr": "cancels the I F R flight plan or clearance, or asks to continue V F R instead of I F R",
    "traffic_call": "a blind call or self-announcement to other traffic at an airfield with no controller (addressed to 'traffic')",
    "request_touch_and_go": "asks for a touch and go",
    "going_around": "going around / missed approach",
    "runway_vacated": "reports the runway vacated / clear of the runway",
    "readback": "mainly repeats the controller's last instruction back",
    "say_again": "asks the controller to repeat (with item set when only one thing is to be repeated: 'say again the heading')",
    "request_information": (
        "asks for, or to confirm or verify, one piece of information (set item): the cleared level, heading, speed, "
        "squawk, runway (assigned, expected or in use; which runway to land on; a runway assignment), frequency, Q N H "
        "or altimeter, clearance limit, taxi route, approach (expected or in use), how the approach is joined (the "
        "transition, vectors or own navigation, the initial approach fix), A T I S letter, distance to touchdown, or a wind check"
    ),
    "acknowledge": "only roger, wilco, thank you, good day, standby, disregard or cancel my request, with no instruction to read back",
    "unable": "says unable to comply with the controller's last instruction",
    "request_delay": "not ready yet, or asks to wait a few minutes before the clearance, push, taxi or takeoff",
    "request_return": "asks to return: to the stand or gate on the ground, or to the departure airport once airborne",
    "request_runway": (
        "asks to be given a particular runway it names, or a different one, for departure or for landing (asking which "
        "runway is assigned or expected is request_information)"
    ),
    "affirm": (
        "answers yes to a question the controller asked: affirm, affirmative, correct, yes, still following the "
        "departure, arrival or route, continuing as cleared, now able, will remain outside"
    ),
    "negative": "answers no to a question the controller asked: negative, not following it, not able yet",
    "request_vectors": "asks for radar vectors or a heading: back to the route or the procedure, to final, or to the airport",
    "request_speed": (
        "asks about the speed it flies: to keep its speed up, for high speed, normal speed, its own speed or no speed "
        "restriction, or to slow down or reduce speed (set speed when a number of knots is said); also unable to fly "
        "an assigned speed"
    ),
    "request_short_approach": (
        "being vectored to land or in the circuit, asks for a short approach, short vectors, a shorter final, or an early "
        "turn to base or to final"
    ),
    "other": "anything else",
}
# What a request for information, or a "say again", can be about.
ITEMS = (
    "altitude", "heading", "speed", "squawk", "runway", "frequency", "qnh", "clearance", "route", "approach", "atis",
    "distance", "wind", "transition",
)  # fmt: skip

INTRO = (
    "You convert one pilot radio transmission from a flight simulator into JSON. Output only a JSON object, no other text.\n\n"
)
# The keys of a call and how to fill them: the first reading uses them, and so does the second (resolver.py).
FIELDS_TEMPLATE = """Keys:
- "intent": one of: {intents}
- "callsign": the aircraft callsign as spoken, or null
- "runway": runway mentioned, digits plus optional L/R/C, e.g. "27L", or null
- "atis": the ATIS information letter the pilot says they have, as one capital letter, or null
- "destination": destination airport or city for a clearance request, or null
- "flight_rules": "IFR", "VFR" or null
- "squawk": four digits if a transponder code is said, or null
- "qnh": the pressure setting said, as a number (hPa such as 1006, or inches such as 29.92), or null
- "frequency": a radio frequency said, as a string like "118.505", or null
- "position": one of "downwind", "base", "final", or null
- "altitude": the altitude or level the pilot was CLEARED to or asks for, in feet as a number ("flight level two four zero" is 24000, "six thousand" is 6000), not the altitude being passed; or null
- "heading": a heading said, as a number of degrees, or null
- "speed": a speed in knots the pilot asks for or reads back, as a number ("two one zero knots" is 210), or null
- "direction": "left" or "right" for a requested deviation, or null
- "fix": the waypoint or navaid of a "direct to" or a hold request, as its identifier in capital letters (e.g. "BIBAX"), or null
- "route": the waypoints and airways of a new route, in order, as identifiers separated by spaces (e.g. "BIBAX J45 ROMOK"), or null
- "service": for a radar service request, "basic", "traffic" or "deconfliction" if one of those is named, else null
- "compass": a direction of flight or of the aircraft from the airfield, as "north", "north east", "east", "south east", "south", "south west", "west" or "north west", or null
- "approach": the type of approach asked for or read back: "ILS", "LOC", "RNAV", "VOR", "NDB" or "visual", or null; followed by its letter when one is said ("RNAV Z" for "R NAV Zulu" or "RNAV Z", "ILS Y" for "I L S Yankee")
- "touch_and_go": true if a touch and go is requested or read back, else false
- "via_arrival": true if the pilot asks to descend via the arrival or the STAR ("request descent via the arrival", "can we descend via the Blfrg three"), else false
- "item": for "request_information" or "say_again", the one thing asked about: one of {items}; or null. "Confirm cleared level" is "altitude"; "runway in use", "expected runway", "which runway am I landing on" and "request runway assignment" are "runway"; "current approach in use" is "approach"; "which transition", "how will I join the approach", "vectors or own navigation" and "which initial approach fix" are "transition"; "track miles" is "distance"

Rules:
- The speech-to-text may contain errors; pick the most plausible aviation meaning.
- "niner" is 9, "tree" is 3, "fife" is 5, "decimal" or "point" separates a frequency.
- If the transmission repeats back the controller's last instruction (given below), the intent is "readback", and you still fill runway, squawk, qnh, frequency, altitude and heading with what the PILOT said, even if it differs from the instruction.
- A pilot who reports "final" or asks for landing clearance ("are we cleared to land", "good to land?") is "position_report" with position "final".
- "How's the weather at <airport>" is "request_weather", not "request_information".
- "Roger" or "wilco" after an instruction is "readback"; with no instruction to repeat it is "acknowledge".
- When the controller's last transmission asks something ("confirm ...", "say intentions", "advise when able", "check your level"), a yes is "affirm" and a no is "negative"; a no that asks for a way back is "request_vectors" or "request_direct".
- A question about the runway, the approach or how to join it is "request_information", never "request_runway" or "request_approach"."""

PROMPT = INTRO + FIELDS_TEMPLATE
_NAMES = {
    "intents": "; ".join(f'"{name}" ({meaning})' for name, meaning in INTENTS.items()),
    "items": ", ".join(f'"{item}"' for item in ITEMS),
}
SYSTEM = PROMPT.format(**_NAMES)
FIELDS = FIELDS_TEMPLATE.format(**_NAMES)


@dataclass
class Intent:
    intent: str = "other"
    callsign: str | None = None
    runway: str | None = None
    atis: str | None = None
    destination: str | None = None
    flight_rules: str | None = None
    squawk: str | None = None
    qnh: float | None = None
    frequency: str | None = None
    position: str | None = None
    touch_and_go: bool = False
    via_arrival: bool = False  # a descent asked for "via the arrival": down its published altitudes
    altitude: float | None = None
    heading: float | None = None
    speed: float | None = None  # knots
    fix: str | None = None
    route: str | None = None  # a new route asked for: "BIBAX J45 ROMOK"
    direction: str | None = None
    approach: str | None = None
    variant: str | None = None  # the approach's letter, when one is named: "Z" for "R NAV Zulu"
    service: str | None = None
    compass: str | None = None
    item: str | None = None  # what a request for information is about: one of ITEMS
    # Read from the words of the call rather than by the model (emergency.said):
    nature: str | None = None  # what is wrong, or the reason for a diversion: one of emergency.NATURES
    minutes: int | None = None  # of fuel remaining, or to hold
    people: int | None = None  # on board
    stand: str | None = None  # where it asks to park: "the F B O", "gate B 1 2" (stands.asked)

    @classmethod
    def from_dict(cls, data: dict) -> Intent:
        """An intent carried by a suggested call (a click needs no language model), or kept in a log. Cleaned as
        the model's answers are: a click may come from another device, and nothing in it is taken as it is."""
        return _clean(data if isinstance(data, dict) else {})


ROUTE_MAX = 200
TEXT_MAX = 40  # a callsign, a destination or a fix as said on the radio
# An approach as named, its letter included: "RNAV Z", "RNAV (GPS) Y", "ILS ZULU". Spaces and brackets are gone first.
LETTER_WORDS = {word.upper(): letter for letter, word in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "Alpha Bravo Charlie Delta Echo Foxtrot Golf Hotel India Juliett Kilo Lima Mike November Oscar Papa Quebec Romeo "
    "Sierra Tango Uniform Victor Whiskey Xray Yankee Zulu").split())}  # fmt: skip
LETTER_WORDS |= {"ALFA": "A", "JULIET": "J"}
APPROACH_SAID = re.compile(
    r"(ILS|LOC|LOCALI[SZ]ER|RNAV|RNP|GPS|GNSS|GLS|VOR|NDB)(GPS|RNP|GNSS)?(" + "|".join(LETTER_WORDS) + r"|[A-Z])?"
)


def _clean(data: dict) -> Intent:
    """Normalise whatever the model returned; unknown or malformed values become defaults."""
    intent = Intent()
    known = {f.name for f in fields(Intent)}
    data = {k: v for k, v in data.items() if k in known and v not in (None, "", "null")}
    if isinstance(data.get("intent"), str) and data["intent"] in INTENTS:
        intent.intent = data["intent"]
    for key in ("callsign", "destination", "fix", "stand"):
        if isinstance(data.get(key), str):  # one line of ordinary text, as it would be said
            text = " ".join("".join(c if c.isprintable() else " " for c in data[key]).split())[:TEXT_MAX]
            setattr(intent, key, text or None)
    runway = re.fullmatch(
        r"0?(\d{1,2})\s*([LRC])?",
        str(data.get("runway", ""))
        .upper()
        .replace("LEFT", "L")
        .replace("RIGHT", "R")
        .replace("CENTER", "C")
        .replace("CENTRE", "C")
        .strip(),
    )
    if runway and 1 <= int(runway.group(1)) <= 36:
        intent.runway = f"{int(runway.group(1)):02d}{runway.group(2) or ''}"
    atis = str(data.get("atis", "")).strip().upper()
    if atis and atis[0].isalpha():
        intent.atis = atis[0]
    rules = str(data.get("flight_rules", "")).upper()
    intent.flight_rules = rules if rules in ("IFR", "VFR") else None
    squawk = re.sub(r"\D", "", str(data.get("squawk", "")))
    intent.squawk = squawk if len(squawk) == 4 else None
    intent.qnh = number(data.get("qnh"))
    if intent.qnh is not None and not (20 <= intent.qnh <= 1100):  # inches or hectopascals; never NaN or infinite
        intent.qnh = None
    frequency = re.fullmatch(r"(1[123]\d)[.,]?(\d{0,3})", str(data.get("frequency", "")).replace(" ", ""))
    if frequency:
        intent.frequency = f"{frequency.group(1)}.{frequency.group(2).ljust(3, '0')}"
    if isinstance(data.get("route"), str):
        tokens = [token for token in re.split(r"[^A-Z0-9]+", data["route"].upper()[:ROUTE_MAX]) if 2 <= len(token) <= 7]
        intent.route = " ".join(token for token in tokens if token not in ("DCT", "DIRECT", "VIA")) or None
    if isinstance(data.get("nature"), str) and data["nature"] in NATURES:
        intent.nature = data["nature"]
    for key, most in (("minutes", 24 * 60), ("people", 999)):
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= most:
            setattr(intent, key, value)
    if data.get("direction") in ("left", "right"):
        intent.direction = data["direction"]
    if data.get("position") in ("downwind", "base", "final"):
        intent.position = data["position"]
    approach = re.sub(r"[\s.()-]", "", str(data.get("approach", "")).upper())
    named = APPROACH_SAID.fullmatch(approach)
    if named:
        approach = named.group(1)
        letter = named.group(3) or ""
        intent.variant = LETTER_WORDS.get(letter, letter if len(letter) == 1 else None)
    approach = {"RNP": "RNAV", "GPS": "RNAV", "GNSS": "RNAV", "LOCALISER": "LOC", "LOCALIZER": "LOC", "GLS": "ILS"}.get(
        approach, approach
    )
    if approach in ("ILS", "LOC", "RNAV", "VOR", "NDB"):
        intent.approach = approach
        variant = str(data.get("variant", "")).upper()
        if len(variant) == 1 and variant.isalpha():  # a suggested call names it on its own
            intent.variant = variant
    else:
        intent.variant = None  # a letter only goes with an instrument approach
        if approach == "VISUAL":
            intent.approach = "visual"
    if data.get("service") in ("basic", "traffic", "deconfliction"):
        intent.service = data["service"]
    points = str(data.get("compass", "")).lower().replace("-", " ").replace("northeast", "north east")
    points = points.replace("northwest", "north west").replace("southeast", "south east").replace("southwest", "south west")
    if points.strip() in ("north", "north east", "east", "south east", "south", "south west", "west", "north west"):
        intent.compass = points.strip()
    intent.touch_and_go = data.get("touch_and_go") is True
    intent.via_arrival = data.get("via_arrival") is True
    item = str(data.get("item", "")).lower().strip()
    item = {"level": "altitude", "cleared level": "altitude", "altimeter": "qnh", "pressure": "qnh", "taxi": "route",
            "taxi route": "route", "clearance limit": "clearance", "track miles": "distance", "information": "atis",
            "initial approach fix": "transition", "initial fix": "transition", "iaf": "transition", "vectors": "transition",
            "approach transition": "transition", "join": "transition"}.get(item, item)  # fmt: skip
    intent.item = item if item in ITEMS else None
    for key, low, high in (("altitude", 0, 60000), ("heading", 0, 360), ("speed", 60, 400)):
        value = number(data.get(key))
        setattr(intent, key, value if value is not None and low <= value <= high else None)
    return intent


def parse_json(text: str) -> Intent:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return Intent()
    try:
        data = read_json(match.group(0))
    except ValueError:
        return Intent()
    return _clean(data) if isinstance(data, dict) else Intent()


class IntentParser:
    def __init__(self, controller: Any) -> None:
        self.controller = controller  # reuses the OpenRouter client, retries and fallback models

    def parse(self, transcript: str, last_instruction: str = "", known: list[str] | None = None, situation: str = "") -> Intent:
        """`known` lists waypoint and airport identifiers of this flight, so a misheard name can be matched.
        `situation` is where the flight is and what was said before (resolver.brief): what the words refer to."""
        user = f"Controller's last instruction: {last_instruction or '(none)'}\nPilot transmission: {transcript}"
        if situation:
            user = f"{situation}\n{user}"
        if known:
            user = f"Waypoints and airports of this flight: {' '.join(known[:40])}\n{user}"
        return in_words(parse_json(self.controller.complete(SYSTEM, user, max_tokens=200, temperature=0)), transcript)


def in_words(intent: Intent, transcript: str) -> Intent:
    """The intent with what the words themselves say of a trouble: its nature, the minutes, the people on board; and of
    where to park."""
    for key, value in said(transcript).items():
        setattr(intent, key, value)
    if intent.intent in ("request_taxi", "runway_vacated", "request_return"):
        intent.stand = stands.asked(heard.tokens(transcript))[1] or None
    return intent
