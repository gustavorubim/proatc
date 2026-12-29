"""Controller-pilot datalink (CPDLC): the same controllers, by text, on the aircraft's own screens.

The aircraft's datalink speaks the protocol of Hoppie's ACARS, a public message network. Pro ATC answers that protocol
itself, on this computer only (`Server`): nothing is sent to the network, and no account is needed. What the aircraft
asks becomes an `Intent`, the rules engine decides as it does on the radio, and its answer is written as a message.

A message between a controller and an aircraft is "/data2/5/3/WU/CLIMB TO FL350": its number, the number of the message
it answers, the answers it takes (WU: wilco or unable, R: roger, Y: any, NE: none) and the text.
"""

from __future__ import annotations

import re
import socketserver
import ssl
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit

from . import aircraftlink, certificate
from . import phraseology as say
from .atis import uses_faa_style
from .engine import Reply, handed_on
from .intents import Intent
from .radio import observe, who_answers
from .xpbridge import magnetic_variation

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from .atis import AtisBook
    from .centers import AnyStation, Center
    from .engine import Engine, Flight
    from .navdata import AirportDB
    from .simstate import SimState
    from .xpbridge import XPBridge

PORT = 8788  # the Zibo's script asks here (xplane/PI_ProATC_Datalink.py)
PATH = "/acars/system/connect.html"
MAX_BODY = 8192
HERE = ("127.0.0.1", "localhost", "www.hoppie.nl", "hoppie.nl")  # the names this server is asked by
GONE_S = 240.0  # an aircraft that has not asked for its messages this long is no longer on the datalink
BY_DATALINK = {"altitude", "frequency"}  # unprompted instructions that are written when the aircraft is logged on
US_CLEARANCE = "KUSA"  # where aircraft in the United States log on for a departure clearance
NAME = re.compile(r"[A-Z0-9-]{2,12}")  # a callsign or a station: anything else would break the messages it is put in
SENT_KEPT = 20  # numbered messages remembered per aircraft, so that a wilco or an unable is taken for the one it names
NOT_SENT = Reply("")  # what a wilco names when its number is none of those: never the instruction waiting

# ---- from the radio's words to a written message ------------------------------------------------------------------

NUMBERS = {**{word: str(i) for i, word in enumerate(say.DIGITS)}, "nine": "9"}
LETTERS = {word.lower(): key for key, word in say.PHONETIC.items() if not key.isdigit()}
SIDES = {"left": "L", "right": "R", "center": "C"}
PHRASES = (
    (r"\bFLIGHT LEVEL (\d+)", r"FL\1"),
    (r"\bALTITUDE (\d+)( FEET)?\b", r"\1 FT"),
    (r"\b([A-Z]) (?=[A-Z]\b)", r"\1"),  # V F R, Q N H
    (r"\bR NAV\b", "RNAV"),
    (r"\b(CLIMB|DESCEND)( AND MAINTAIN)? (?=FL\d|\d)", r"\1 TO "),
    (r"\b(ROUTE|PROCEED) DIRECT (?!TO\b)", "PROCEED DIRECT TO "),
    (r"\bREADBACK CORRECT\b ?", ""),
)


def _number(words: list[str], at: int) -> tuple[str, int]:
    """The number said from `at`, in figures, and where it ends: 'three five zero', 'one two thousand five hundred',
    'one three two decimal four five'."""
    figures = ""
    while at < len(words) and words[at] in NUMBERS:
        figures, at = figures + NUMBERS[words[at]], at + 1
    if at < len(words) and words[at] == "thousand":
        value, at = int(figures) * 1000, at + 1
        if at + 1 < len(words) and words[at] in NUMBERS and words[at + 1] == "hundred":
            value, at = value + int(NUMBERS[words[at]]) * 100, at + 2
        return str(value), at
    if at < len(words) and words[at] == "hundred":
        return str(int(figures) * 100), at + 1
    if at + 1 < len(words) and words[at] == "decimal" and words[at + 1] in NUMBERS:
        decimals, at = _number(words, at + 1)
        return f"{figures}.{decimals.ljust(3, '0') if len(figures) == 3 else decimals}", at
    return figures, at


def written(text: str) -> str:
    """'climb and maintain flight level three five zero' -> 'CLIMB TO FL350'."""
    words = [word.lower() for word in re.findall(r"[\w'/-]+", text)]
    out: list[str] = []
    at = 0
    while at < len(words):
        if words[at] in NUMBERS:
            figures, after = _number(words, at)
            if len(figures) <= 2 and after < len(words) and words[after] in SIDES:  # a runway
                figures, after = figures + SIDES[words[after]], after + 1
            elif words[after + 1 : after + 2] in (["departure"], ["arrival"]) and words[after] in LETTERS:
                figures, after = figures + LETTERS[words[after]], after + 1  # "two Alfa departure"
            out.append(figures)
            at = after
            continue
        end = at
        while end < len(words) and (words[end] in LETTERS or words[end] in NUMBERS):
            end += 1
        spelled = sum(word in LETTERS for word in words[at:end])
        if words[at] in LETTERS and (spelled > 1 or end - at > 1 or (out and out[-1] == "INFORMATION")):
            out.append("".join(LETTERS.get(word) or NUMBERS[word] for word in words[at:end]))
            at = end
            continue
        out.append(words[at].upper())
        at += 1
    line = " ".join(out)
    for pattern, instead in PHRASES:
        line = re.sub(pattern, instead, line)
    return line.strip()


# ---- from the aircraft's message to a call ------------------------------------------------------------------------

LEVEL = r"(?:TO |AT )?(FL ?(?P<fl>\d{2,3})\b|(?<![A-Z0-9])(?P<feet>\d{4,5})(?: ?(?:FT|FEET))?\b)"  # not "1230Z", a time
AIRPORT = r"(?=[A-Z0-9]{0,3}[A-Z])[A-Z0-9]{3,4}"  # "KMIA", "1O2": never a number alone
NOT_A_FIX = r"(?!(?:TO|DUE|VIA|AT|OF|FOR)\b)"  # "DIRECT DUE TO WEATHER" names no fix


def _feet(found: re.Match) -> int:
    return int(found["fl"]) * 100 if found["fl"] else int(found["feet"])


def read(text: str, feet_now: float = 0.0) -> Intent | None:
    """What an aircraft's message asks for. None: nothing the controllers know by datalink."""
    line = " ".join(text.upper().replace("@", " ").replace("_", " ").split())
    if re.search(r"\bCANCEL EMERGENCY\b", line):
        return Intent("cancel_emergency")
    if re.search(r"\bMAYDAY\b", line):
        return Intent("mayday")
    if re.search(r"\bPAN ?PAN\b", line):
        return Intent("pan_pan")
    asks = re.search(r"\bREQ(UEST)?\b", line)
    # "DEPARTURE DELAYED 20 MIN" is news for somebody, not a request: the words of a request are needed.
    clearance = re.search(r"\b(PREDEP|PDC|DCL|RCD)\b", line) or (asks and re.search(r"\b(DEPARTURE|CLEARANCE|CLRNC)\b", line))
    # The ToLiss's clearance request (ATC OTHER REQ, CLEARANCE) names only the route: "REQUEST KMIA-KTPA".
    route = re.search(rf"\bREQUEST {AIRPORT} ?[-/] ?({AIRPORT})\b", line)
    if (clearance or route) and not re.search(r"\bOCEANIC\b", line):
        # Its destination stands for a flight plan when none is loaded in Pro ATC, as when it is said on the radio.
        return Intent("request_clearance", flight_rules="IFR", destination=route[1] if route else None)
    if re.search(r"\bWHEN CAN WE EXPECT BACK ON ROUTE\b", line):
        return None  # a question, not a report: answered on the radio
    if re.search(r"\b(WEATHER DEVIATION|DEVIATE|DEVIATION|OFFSET)\b", line):
        side = re.search(r"\b(LEFT|RIGHT)\b", line)
        return Intent("request_deviation", direction=side[1].lower() if side else None)
    found = re.search(rf"\bDIR(?:ECT)?(?: TO)? {NOT_A_FIX}([A-Z0-9]{{2,7}})\b", line)
    if found:
        return Intent("request_direct", fix=found[1])
    found = re.search(rf"\b(CLIMB|HIGHER|DESCENT|DESCEND|LOWER)\b.*?{LEVEL}", line) or re.search(rf"\bREQUEST {LEVEL}", line)
    if found:
        feet = _feet(found)
        return Intent("request_climb" if feet > feet_now else "request_descent", altitude=feet)
    if re.search(r"\b(CLIMB|HIGHER)\b", line):
        return Intent("request_climb")
    if re.search(r"\b(DESCENT|DESCEND|LOWER)\b", line):
        return Intent("request_descent")
    if re.search(r"\b(BACK ON ROUTE|CLEAR OF WEATHER)\b", line):
        return Intent("clear_of_weather")
    return None


def _asks_for_clearance(text: str) -> bool:
    intent = read(text)
    return intent is not None and intent.intent == "request_clearance"


# ---- who answers --------------------------------------------------------------------------------------------------


def station_for(db: AirportDB, engine: Engine, raw: SimState) -> AnyStation | None:
    """Who is behind the aircraft's datalink: at an airport, whoever gives the clearance there; in the air, the centre
    it is under."""
    if "lat" not in raw:
        return None
    if raw.get("on_ground"):
        airport = engine.standing_at(raw)
        if airport is None:
            return None
        for kind in ("delivery", "ground", "tower"):
            for frequency in airport.freqs:
                station = who_answers(db, frequency.khz, raw) if frequency.kind == kind else None
                if station is not None and station.airport is not None and station.airport.ident == airport.ident:
                    return station
        return None
    center = _center(db, raw)
    if db.centers is None or center is None:
        return None
    return db.centers.station_for(center, (raw["lat"], raw["lon"], (raw.get("elevation_m") or 0.0) / 0.3048), db)


def _center(db: AirportDB, raw: SimState) -> Center | None:
    if db.centers is None or "lat" not in raw:
        return None
    return db.centers.at(raw["lat"], raw["lon"], (raw.get("elevation_m") or 0.0) / 0.3048)


def answer(
    db: AirportDB, engine: Engine, book: AtisBook, intent: Intent, raw: SimState, telex: bool = False, about: Reply | None = None
) -> tuple[Reply | None, AnyStation | None]:
    """The engine's answer to a message from the aircraft, and the station it is from. A replay of a flight's journal
    comes through here too (replay.py). `about` is the instruction a wilco or an unable names, when it names one."""
    station = station_for(db, engine, raw)
    with engine.lock:
        flight = engine.flight
        if intent.intent in ("readback", "unable") and (flight.pending is None or flight.pending is not flight.linked):
            return Reply(""), station  # nothing was sent that it could answer; what was said by voice is answered by voice
        if intent.intent in ("readback", "unable") and about is not None and about is not flight.pending:
            return Reply(""), station  # a late answer to an older message: the newer instruction waits for its own
        if intent.intent == "readback":  # wilco
            return _accepted(flight), station
        if station is None:
            return None, None
        issue = None
        if station.airport is not None:
            weather = observe(db, station.airport, raw)
            issue = book.current(station.airport, weather, raw.get("zulu_seconds") or 0.0) if weather else None
        reply = engine.handle(intent, station, issue, raw, magnetic_variation(raw))
        link(engine, reply)
        if telex and reply is not None and flight.pending is reply:
            # A clearance by telex is not answered: it is accepted when it is sent, and says what comes next.
            after = _accepted(flight).text
            reply = Reply(f"{reply.text}, {after}" if after else reply.text)
        return reply, station


def _accepted(flight: Flight) -> Reply:
    pending, flight.pending, flight.linked = flight.pending, None, None
    assert pending is not None, "only an instruction that waits is accepted"
    handed_on(flight, pending)  # "contact ground when ready": the frequency to tune next, as after a voice readback
    return Reply(pending.on_correct)


def link(engine: Engine, reply: Reply | None) -> None:
    """The instruction was written, not spoken: it is answered with wilco, and nobody asks for it to be read back."""
    with engine.lock:
        if reply is not None and engine.flight.pending is reply:
            engine.flight.linked = reply


# ---- the datalink -------------------------------------------------------------------------------------------------


@dataclass
class Aircraft:
    """One aircraft on the datalink: the messages waiting for it, and the controller it is logged on to."""

    callsign: str
    unit: str = ""  # the code it logged on with, "KZMA"; empty when it is not logged on
    waiting: deque = field(default_factory=lambda: deque(maxlen=50))
    number: int = 0  # of the last message sent to it
    asked_at: float = -1e9
    sent: dict[int, Reply] = field(default_factory=dict)  # the instruction each of the last SENT_KEPT messages carried


class Datalink:
    def __init__(
        self,
        db: AirportDB,
        engine: Engine,
        book: AtisBook,
        bridge: XPBridge,
        emit: Callable,
        now: Callable,
        after: Callable | None = None,
    ) -> None:
        self.db, self.engine, self.book, self.bridge, self.emit, self.now = db, engine, book, bridge, emit, now
        self.after = after  # called once a message is dealt with: the copilot may have a hand-off to follow
        self.aircraft: dict[str, Aircraft] = {}
        self.numbered = 0  # the last message's number: never used twice, even for an aircraft forgotten and back
        self.lock = threading.RLock()  # taken before the engine's, never inside it

    # ---- the protocol ---------------------------------------------------------------------------------------------

    def connect(self, asked: dict[str, str]) -> str:
        """Answer one request of the aircraft's datalink. Its logon code is not looked at: there is no account here."""
        callsign, to = asked.get("from", "").strip().upper()[:12], asked.get("to", "").strip().upper()[:12]
        kind, packet = asked.get("type", "").strip().lower(), asked.get("packet", "").strip()[:2000]
        if not NAME.fullmatch(callsign):
            return "error {illegal callsign}"
        if kind in ("telex", "cpdlc") and not NAME.fullmatch(to):
            return "error {illegal recipient}"
        with self.lock:
            plane = self.aircraft.setdefault(callsign, Aircraft(callsign))
            if plane.unit and self.now() - plane.asked_at > GONE_S:
                # Silent this long, it may be another flight by now: what the controller wrote would not be seen.
                plane.unit = ""
                self.emit({"type": "info", "text": f"Datalink: {callsign} was silent for a while and is logged off."})
            plane.asked_at = self.now()
            for other in [one for one, seen in self.aircraft.items() if self.now() - seen.asked_at > GONE_S]:
                del self.aircraft[other]
            if kind == "poll":
                messages = " ".join(plane.waiting)
                plane.waiting.clear()
                return f"ok {messages}".strip()
            if kind == "peek":
                return f"ok {' '.join(plane.waiting)}".strip()
            if kind == "ping":
                codes = self.codes()
                wanted = packet.upper().split()
                return f"ok {{{' '.join(codes if 'ALL-CALLSIGNS' in wanted else [c for c in wanted if c in codes])}}}"
            if kind == "inforeq":
                return f"ok {{server info {{{re.sub(r'[{}]', '', self.information(packet))}}}}}"
            if kind == "telex":
                self._telex(plane, to, packet)
                return "ok"
            if kind == "cpdlc":
                self._message(plane, to, packet)
                return "ok"
            if kind in ("progress", "position", "posreq", "datareq"):
                return "ok"
            return "error {unknown message type}"

    def codes(self) -> list[str]:
        """The controllers an aircraft can log on to from where it is: the centre, and on the ground the airport."""
        raw: SimState = self.bridge.snapshot() if self.bridge.connected else {}
        center, airport = _center(self.db, raw), self.engine.standing_at(raw) if raw else None
        codes = [center.facility] if center else []
        if airport and station_for(self.db, self.engine, raw) is not None:  # not where nobody gives a clearance
            codes += [airport.ident] + ([US_CLEARANCE] if uses_faa_style(airport.ident) else [])
        return codes

    def _send(
        self,
        plane: Aircraft,
        unit: str,
        text: str,
        answers: str = "NE",
        to: str = "",
        telex: bool = False,
        reply: Reply | None = None,
    ) -> None:
        text = re.sub(r"[{}]", "", text)
        if telex:
            plane.waiting.append(f"{{{unit} telex {{{text}}}}}")
            return
        self.numbered += 1
        plane.number = self.numbered
        plane.waiting.append(f"{{{unit} cpdlc {{/data2/{plane.number}/{to}/{answers}/{text}}}}}")
        if reply is not None:
            # Its answer names this number: kept to know which instruction a wilco accepts.
            plane.sent[plane.number] = reply
            while len(plane.sent) > SENT_KEPT:
                del plane.sent[next(iter(plane.sent))]

    # ---- messages from the aircraft -------------------------------------------------------------------------------

    def _telex(self, plane: Aircraft, unit: str, text: str) -> None:
        if _asks_for_clearance(text):  # any other is for somebody else: an airline's dispatch, another pilot
            self._call(plane, unit, text, read(text), "", True)

    def _message(self, plane: Aircraft, unit: str, packet: str) -> None:
        parts = packet.split("/", 5)
        if len(parts) < 6 or parts[1].lower() != "data2":
            return
        number, text = parts[2] if re.fullmatch(r"[0-9]{1,9}", parts[2]) else "", parts[5].strip()
        # The number of the message it answers: a wilco is for that instruction, which may not be the newest.
        about = plane.sent.get(int(parts[3]), NOT_SENT) if re.fullmatch(r"[0-9]{1,9}", parts[3]) else None
        said = " ".join(text.upper().replace("@", " ").split())
        if said.startswith("REQUEST LOGON"):
            self._logon(plane, unit, number)
        elif said.startswith("LOGOFF"):
            plane.unit = ""
            self.emit({"type": "info", "text": f"Datalink: {plane.callsign} logged off {unit}."})
        elif said.startswith("ERROR"):
            # The aircraft could not read what was sent: kept in the journal for a problem report, and not answered.
            self.emit({"type": "error", "text": f"Datalink: {plane.callsign} could not read a message: {text}"})
        elif unit != plane.unit and not (unit in self.codes() and _asks_for_clearance(text)):
            self._send(plane, unit, "SERVICE UNAVAILABLE", to=number)
        elif re.match(r"(WILCO|ROGER|AFFIRM|ACCEPT)\b", said):
            self._call(plane, unit, text, Intent("readback"), number, about=about)
        elif re.match(r"(UNABLE|NEGATIVE)\b", said):
            self._call(plane, unit, text, Intent("unable"), number, about=about)
        elif not said.startswith("STANDBY"):
            raw: SimState = self.bridge.snapshot() if self.bridge.connected else {}
            self._call(plane, unit, text, read(text, (raw.get("elevation_m") or 0.0) / 0.3048), number)

    def _logon(self, plane: Aircraft, unit: str, number: str) -> None:
        codes = self.codes()
        if unit in codes:
            plane.unit = unit
            self._send(plane, unit, "LOGON ACCEPTED", to=number)
            self.emit({"type": "info", "text": f"Datalink: {plane.callsign} is logged on to {unit}."})
            return
        self._send(plane, unit, "LOGON REJECTED", to=number)
        use = f" Log on to {codes[0]}." if codes else ""
        self.emit({"type": "info", "text": f"Datalink: {unit} does not control where the aircraft is.{use}"})

    def _call(
        self,
        plane: Aircraft,
        unit: str,
        text: str,
        intent: Intent | None,
        number: str,
        telex: bool = False,
        about: Reply | None = None,
    ) -> None:
        """A message answered by the rules engine, as a call on the radio is. `about`: the instruction a wilco names."""
        if intent is None:
            # Kept in the journal, so that a problem report shows what an aircraft asked that was not understood.
            self.emit({"type": "info", "text": f"Datalink: {plane.callsign} wrote what Pro ATC does not answer: {text}"})
            self._send(plane, unit, "MESSAGE NOT SUPPORTED BY THIS ATC UNIT", to=number)
            return
        if not self.bridge.connected:
            self._send(plane, unit, "SERVICE UNAVAILABLE", to=number, telex=telex)
            return
        raw = self.bridge.snapshot()
        self.emit({"type": "pilot", "text": text, "source": "datalink"})
        fields = {key: value for key, value in vars(intent).items() if value not in (None, "", False)}
        self.emit({"type": "understood", "intent": intent.intent, "fields": fields, "link": "telex" if telex else "cpdlc"})
        reply, station = answer(self.db, self.engine, self.book, intent, raw, telex, about)
        if reply is not None and reply.text:
            self._reply(plane, unit, station, reply, number, telex)
        else:
            if intent.intent not in ("readback", "unable"):
                self._send(plane, unit, "UNABLE" if reply is None else "ROGER", to=number, telex=telex)
            self.emit({"type": "silent", "text": "Answered by datalink."})
        if self.after:
            self.after()

    def _reply(
        self,
        plane: Aircraft,
        unit: str,
        station: AnyStation | None,
        reply: Reply,
        number: str,
        telex: bool,
        unprompted: bool = False,
    ) -> None:
        line = self.line(reply.text, station)
        instruction = bool(reply.expect) or line.startswith("PROCEED DIRECT")
        self._send(plane, unit, line, "WU" if instruction else "NE", number, telex, reply)
        event = {"type": "atc", "station": station.callsign if station else unit, "text": reply.text, "shown": line,
                 "unprompted": unprompted, "link": "telex" if telex else "cpdlc"}  # fmt: skip
        self.emit(event)

    def line(self, text: str, station: AnyStation | None) -> str:
        """The controller's words as a message: without the callsign and the greeting, and a waypoint by its code."""
        body = self.engine.instruction_body(text, station.callsign if station else "")
        fix, plan = self.engine.flight.direct_to, self.engine.flight.plan
        line = written(body)
        if plan and plan.destination:
            line = re.sub(r"\bCLEARED TO .+? (?=AS FILED|VIA )", f"CLEARED TO {plan.destination} ", line)
        if fix and line.startswith("PROCEED DIRECT TO"):
            return f"PROCEED DIRECT TO {fix}"
        return line

    # ---- messages the controller sends unasked --------------------------------------------------------------------

    def logged_on(self) -> Aircraft | None:
        seen = list(self.aircraft.values())
        return next((one for one in seen if one.unit and self.now() - one.asked_at <= GONE_S), None)

    def takes(self, station: AnyStation, reply: Reply) -> bool:
        """Whether an unprompted call is written instead of spoken: a level or a frequency from the centre, to an
        aircraft logged on. Anything urgent, a correction, a heading or traffic is said."""
        with self.lock:
            return (
                station.kind == "center" and self.logged_on() is not None and not reply.event and not reply.correction
                and bool(reply.expect) and set(reply.expect) <= BY_DATALINK
            )  # fmt: skip

    def tell(self, station: AnyStation, reply: Reply) -> None:
        with self.lock:
            plane = self.logged_on()
            if plane is None:
                return
            self.engine.on_air(reply)
            link(self.engine, reply)
            self._reply(plane, plane.unit, station, reply, "", False, unprompted=True)

    # ---- weather --------------------------------------------------------------------------------------------------

    def information(self, packet: str) -> str:
        """The weather an aircraft asks for: 'METAR KMIA', 'VATATIS KMIA', 'TAF KMIA'."""
        kind, _, rest = packet.upper().strip().partition(" ")
        named = re.match(r"[A-Z0-9]{3,4}", rest.strip())
        ident = named[0] if named else ""
        if kind == "METAR":
            found = self.db.metars.report(ident) if self.db.metars and ident else None
            return found or f"{ident} METAR NOT AVAILABLE"
        if kind.endswith("ATIS"):
            airport = self.db.airport(ident) if ident else None
            raw: SimState = self.bridge.snapshot() if self.bridge.connected else {}
            weather = observe(self.db, airport, raw) if airport and raw else None
            if airport is None or weather is None:
                return f"{ident} ATIS NOT AVAILABLE"
            _, text = self.book.text(airport, weather, raw.get("zulu_seconds") or 0.0, magnetic_variation(raw))
            return written(text)
        return f"{ident} {kind} NOT AVAILABLE"

    def status(self) -> dict:
        """For the app's window: the code to log on to, and whether an aircraft is. Takes no lock: the window's own
        thread asks every second."""
        plane, asked = self.logged_on(), max([one.asked_at for one in list(self.aircraft.values())], default=-1e9)
        return {"codes": self.codes(), "unit": plane.unit if plane else "", "heard": self.now() - asked <= GONE_S}


# ---- the server ---------------------------------------------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    server: Server
    _headers_buffer: list[bytes]  # the library's own: see `_send`
    timeout = 10

    def _respond(self, body: str = "") -> None:
        asked = urlsplit(self.path)
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        # Only the aircraft asks: a page open in a browser must not be able to speak for it.
        if host not in HERE or self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site"):
            self.send_error(404)
            return
        if asked.path == certificate.REVOKED_PATH and self.command == "GET" and self.server.revoked:
            self._send(self.server.revoked, "application/pkix-crl")  # Windows may ask while it checks the certificate
            return
        if asked.path != PATH:
            self.send_error(404)
            return
        pairs = parse_qsl(asked.query, keep_blank_values=True) + parse_qsl(body, keep_blank_values=True)
        try:
            text = self.server.datalink.connect(dict(pairs))
        except Exception as error:  # one bad message must not end the datalink
            self.server.datalink.emit({"type": "error", "text": f"Datalink: {type(error).__name__}: {error}"})
            text = "error {internal error}"
        self._send(text.encode("utf-8", "replace"), "text/html; charset=utf-8")

    def _send(self, data: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        # The headers and the body in one piece: the ToLiss reads what has arrived once the headers are in, and over
        # https a body written after them came as a second piece it took for an empty answer.
        self._headers_buffer.append(b"\r\n" + data)
        self.flush_headers()

    def do_GET(self) -> None:
        self._respond()

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length", "0")
        if not (length.isascii() and length.isdigit()) or len(length) > 9 or int(length) > MAX_BODY:
            self.send_error(413)
            return
        self._respond(self.rfile.read(int(length)).decode("utf-8", "replace"))

    def log_message(self, *args: Any) -> None:
        pass  # a request carries the aircraft's logon code: never written anywhere


class Server(ThreadingHTTPServer):
    """The datalink on this computer only: plain, or secure with `context` (certificate.py). `revoked` is the
    certificate authority's list of withdrawn certificates, given to whoever asks for it; `refused` is called when an
    aircraft does not accept the certificate."""

    daemon_threads = True
    request_queue_size = 64  # calls that wait while the computer is busy: the library's own 5 turns the others away
    allow_reuse_address = sys.platform != "win32"  # on Windows it would let two programs share the port

    def __init__(self, datalink: Datalink, address: str = "127.0.0.1", port: int = PORT,
                 context: ssl.SSLContext | None = None, revoked: bytes | None = None, refused: Callable | None=None) -> None:  # fmt: skip
        super().__init__((address, port), _Handler)
        self.datalink, self.context, self.revoked, self.refused = datalink, context, revoked, refused
        threading.Thread(target=self.serve_forever, name=f"datalink-{port}", daemon=True).start()

    def get_request(self) -> tuple:
        client, address = super().get_request()
        if self.context is None:
            return client, address
        # The handshake is made on the request's own thread (finish_request), so that a slow one holds up nobody.
        return self.context.wrap_socket(client, server_side=True, do_handshake_on_connect=False), address

    def finish_request(self, request: Any, client_address: tuple[str, int]) -> None:
        if self.context is None:
            super().finish_request(request, client_address)
            return
        request.settimeout(_Handler.timeout)
        try:
            try:
                request.do_handshake()
            except ConnectionResetError:
                # An aircraft that does not trust the certificate closes at once: on Windows its reset can arrive
                # before the alert that says why.
                refused = True
            except ssl.SSLError as error:
                refused = bool(re.search(r"CERTIFICATE|UNKNOWN_CA", error.reason or ""))
            else:
                super().finish_request(request, client_address)
                return
            if refused and self.refused:
                self.refused()
        except OSError:
            pass  # it went away

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # a connection that breaks off is no news, and must not print the request

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # HTTPServer's own looks the address's name up, which can take seconds
        host, port = self.server_address[:2]
        self.server_name, self.server_port = str(host), port

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


# ---- the datalink of a running app --------------------------------------------------------------------------------


class Service:
    """The datalink as the app has it: switched on or off, with the aircraft led to it (aircraftlink.py). `folder`
    keeps the certificate the ToLiss is answered with (certificate.py)."""

    LOOK_EVERY_S = 5.0  # how often the files that lead an aircraft here are looked at for the app's window

    def __init__(self, link: Datalink, root: Any, emit: Callable, folder: Path) -> None:
        self.link, self.root, self.emit, self.folder = link, root, emit, folder
        self.lock = threading.RLock()
        self.server: Server | None = None  # what the Zibo's script asks
        self.redirected: list[Server | aircraftlink.SecureWatch] = []  # what listens in place of Hoppie's server
        self.secure = False  # an aircraft asked over a secure connection, and could not be answered
        self._files: dict[str, str] = {}
        self._looked = -1e9

    def use(self, on: bool) -> bool:
        """Start or stop answering. True while it answers."""
        with self.lock:
            if on and self.server is None:
                try:
                    self.server = Server(self.link, port=PORT)
                except OSError as error:
                    self.emit({"type": "error", "text": f"The datalink could not start: port {PORT} is in use ({error})."})
                    return False
                self._listen_for_redirected()
            elif not on and self.server is not None:
                self.server.stop()
                self.server = None
                self._listen_for_redirected()
            return self.server is not None

    def _trusted(self) -> bool:
        """Is the certificate kept here the one whose authority Windows trusts?"""
        authority = certificate.authority(self.folder)
        return authority is not None and aircraftlink.trusted(authority)

    def _listen_for_redirected(self, again: bool = False) -> None:
        wanted = self.server is not None and aircraftlink.redirect_status() == "on"
        if wanted == bool(self.redirected) and not again:
            return
        for listener in self.redirected:
            listener.stop()
        self.redirected, self.secure = [], False
        if not wanted:
            return
        try:
            self.redirected.append(Server(self.link, aircraftlink.ADDRESS, aircraftlink.PORT,
                                          revoked=certificate.revoked(self.folder)))  # fmt: skip
        except OSError as error:
            text = f"The ToLiss datalink could not start: another program uses port {aircraftlink.PORT} ({error})."
            self.emit({"type": "error", "text": text})
            return
        try:
            context = certificate.context(self.folder) if self._trusted() else None
        except (OSError, ssl.SSLError) as error:
            self.emit({"type": "error", "text": f"The ToLiss datalink's certificate could not be read: {error}"})
            context = None
        try:
            if context is not None:
                self.redirected.append(Server(self.link, aircraftlink.ADDRESS, aircraftlink.SECURE_PORT,
                                              context=context, refused=self._noticed_secure))  # fmt: skip
            else:
                self.redirected.append(aircraftlink.SecureWatch(self._noticed_secure, aircraftlink.ADDRESS,
                                                                aircraftlink.SECURE_PORT))  # fmt: skip
        except OSError as error:
            text = f"The ToLiss datalink could not start: another program uses port {aircraftlink.SECURE_PORT} ({error})."
            self.emit({"type": "error", "text": text})

    def _noticed_secure(self) -> None:
        if not self.secure:
            self.secure = True
            text = ("The ToLiss asked over a secure connection and was not answered: press Connect for the ToLiss "
                    "again in Settings, Datalink.")  # fmt: skip
            self.emit({"type": "error", "text": text})

    def lead(self, aircraft: str, on: bool) -> None:
        """Lead the Zibo or the ToLiss here, or let it go. The ToLiss needs an administrator's permission, asked by
        Windows: this waits for the answer, so it is not called from a thread that others wait for."""
        if aircraft == "zibo":
            (aircraftlink.install_script if on else aircraftlink.remove_script)(self.root)
            self.emit({"type": "info", "text": "Restart X-Plane for the change to its scripts to take effect."})
        elif aircraft == "toliss":
            made = certificate.make() if on else None
            aircraftlink.ask_for_redirect(on, made.authority if made else b"")
            if made:
                certificate.keep(made, self.folder)
            else:
                certificate.forget(self.folder)
            with self.lock:
                self._listen_for_redirected(again=True)
        self._looked = -1e9

    def status(self) -> dict:
        if time.monotonic() - self._looked > self.LOOK_EVERY_S:
            toliss = aircraftlink.redirect_status()
            if toliss == "on" and not self._trusted():
                toliss = "old"  # led here by an older Pro ATC, which could not answer over https
            self._files = {"zibo": aircraftlink.script_status(self.root), "toliss": toliss}
            self._looked = time.monotonic()
        return {"on": self.server is not None, "secure": self.secure, **self._files, **self.link.status()}
