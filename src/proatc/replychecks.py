"""What must hold for everything a controller says, whatever the pilot does.

`flights.GateToGate` sends every call and every look of its simulated pilot through a `ReplyWatch`, which compares
the controller's words with where the aircraft is and with what the engine has changed behind them:

- a runway, taxi route or SID named to an aircraft on the ground is of the airport it is at;
- nobody is cleared for takeoff away from the runway;
- on the ground, a frequency given is answered there, by the controller it was said to be;
- the squawk and the cleared level do not change without being said;
- a controller does not say the same thing over and over by itself, nor a new ATIS letter every few minutes.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import phraseology as say
from .radio import who_answers

if TYPE_CHECKING:
    from collections.abc import Callable

    from .atis import Issue
    from .centers import AnyStation
    from .engine import Engine, Reply
    from .intents import Intent
    from .navdata import Airport
    from .simstate import SimState

DIGIT = "(?:zero|one|two|three|four|five|six|seven|eight|niner)"
FREQUENCY = rf"({DIGIT}(?: {DIGIT})* decimal {DIGIT}(?: {DIGIT})*)"
CONTACT = re.compile(rf"\bcontact ([^,]+?) {FREQUENCY}")
RUNWAY = re.compile(rf"\brunway ({DIGIT}(?: {DIGIT})?(?: (?:left|right|center))?)\b")
SQUAWK = re.compile(rf"\bsquawk ((?:{DIGIT} ?){{4}})")
TAXI_VIA = re.compile(r"(?<!-)\btaxi\b.*? via ([^,]+(?:, [^,]+)*? and [^,]+|[^,]+)")
NEW_ATIS = re.compile(r"information [\w-]+ is now current")
DIGITS = {word: str(number) for number, word in enumerate(say.DIGITS)}

REPEATED_S = 600.0  # the same words, unasked, this many times within this long, is over and over
REPEATED = 3
LETTERS = 2  # and this many new ATIS letters of one airport, with one change of wind in a flight
AT_RUNWAY_NM = 0.15  # holding short of a runway or on it: a takeoff clearance means something here
RUNWAY_AHEAD_NM = 0.3  # past the runway's end, on a blast pad or beside it


def spoken_khz(words: str) -> int:
    """'one two one decimal niner' -> 121900."""
    whole, decimals = words.split(" decimal ")
    number = lambda part: "".join(DIGITS[word] for word in part.split())  # noqa: E731
    return int(number(whole)) * 1000 + int(number(decimals).ljust(3, "0")[:3])


class ReplyWatch:
    """Between the simulated pilot and the engine. `problem(kind, detail)` is told what was wrong; `airport()` gives
    the airport the aircraft is really at (its origin until it has flown, its destination from then on)."""

    def __init__(self, engine: Engine, problem: Callable[[str, str], None], airport: Callable[[], Airport]) -> None:
        self.engine, self.problem, self.airport = engine, problem, airport
        self.unasked: list[tuple[float, str, str]] = []  # (when, station, words) of what a controller said by itself

    def tick(self, station: AnyStation, issue: Issue | None, raw: SimState) -> Reply | None:
        return self._watched(station, raw, lambda: self.engine.tick(station, issue, raw), asked=False)

    def handle(self, intent: Intent, station: AnyStation, issue: Issue | None, raw: SimState) -> Reply | None:
        return self._watched(station, raw, lambda: self.engine.handle(intent, station, issue, raw, 0.0), asked=True)

    def _watched(self, station: AnyStation, raw: SimState, call: Callable[[], Reply | None], asked: bool) -> Reply | None:
        flight = self.engine.flight
        squawk, level = flight.squawk, flight.cleared_ft
        reply = call()
        text = reply.text if reply is not None else ""
        now = self.engine.flight
        if now.squawk != squawk:
            self._changed("the squawk changed without being said", squawk, now.squawk, text, [say.digits(now.squawk or "")])
        # "Descend via the arrival" says no level under the FAA: the altitudes are the arrival's own.
        cancelled = now.rules == "VFR" and now.cleared_ft is None  # a visual flight has no cleared level
        if now.cleared_ft != level and not cancelled and not (now.via_arrival and "descend via the" in text):
            self._changed(
                "the cleared level changed without being said", level, now.cleared_ft, text, self._levels(now.cleared_ft)
            )
        if not text:
            return reply
        for code in SQUAWK.findall(text):
            if code.strip() != say.digits(now.squawk or ""):
                self.problem("a squawk that is not the flight's", f"{now.squawk}: {text}")
        if bool(raw.get("on_ground")):
            self._on_the_ground(station, raw, text)
        if not asked:
            self._repeated(station, text)
        return reply

    def _changed(self, kind: str, before: int | str | None, after: int | str | None, text: str, words: list[str]) -> None:
        if after is None or not any(said and said in text for said in words):
            self.problem(kind, f"from {before} to {after}: {text or '(nothing said)'}")

    @staticmethod
    def _levels(feet: int | None) -> list[str]:
        """The ways a level may be said, above and below the transition altitude."""
        return [] if feet is None else [say.altitude(feet), f"flight level {say.digits(f'{round(feet / 100):03d}')}"]

    def _on_the_ground(self, station: AnyStation, raw: SimState, text: str) -> None:
        engine, airport, flight = self.engine, self.airport(), self.engine.flight
        ends = {say.runway(end): end for runway in airport.runways for end in (runway.end1, runway.end2)}
        for named in RUNWAY.findall(text):
            if named not in ends:
                self.problem("a runway of another airport", f"at {airport.ident}, from {station.callsign}: {text}")
        via = TAXI_VIA.search(text)
        if via and engine.network(airport).usable:
            # The taxiways said: "Alfa, Bravo and Charlie", up to whatever follows them.
            edges = engine.network(airport).both_ways.values()
            known = {say.taxiway(edge.name) for joined in edges for edge in joined if edge.name}
            unknown = [name for name in re.split(r", | and ", via.group(1).split(", altimeter ")[0]) if name not in known]
            if flight.taxi_airport != airport.ident or unknown:
                self.problem("a taxi route of another airport", f"at {airport.ident}, {', '.join(unknown)}: {text}")
        if "departure" in text and flight.sid and not flight.has_been_airborne:
            if flight.sid not in {sid.name for sid in engine.procedures(airport.ident).sids.values()}:
                self.problem("a SID of another airport", f"{flight.sid} at {airport.ident}: {text}")
        if "cleared for takeoff" in text:
            named = next((ends[name] for name in RUNWAY.findall(text) if name in ends), None)
            gap = engine._offset_nm(airport, named, raw, RUNWAY_AHEAD_NM) if named else None
            if gap is None or gap > AT_RUNWAY_NM:
                self.problem("cleared for takeoff away from the runway", f"{station.callsign}: {text}")
        for name, words in CONTACT.findall(text):
            answering = self.answering(raw, spoken_khz(words))
            if answering is None or not name.startswith(answering.callsign):
                who = answering.callsign if answering else "nobody"
                self.problem("a frequency given is not answered by that controller", f"{who} answers: {text}")

    def answering(self, raw: SimState, khz: int) -> AnyStation | None:
        return who_answers(self.engine.db, khz, raw)

    def _repeated(self, station: AnyStation, text: str) -> None:
        now = self.engine.now()
        letter = NEW_ATIS.search(text) is not None
        words = "new ATIS letter" if letter else text
        self.unasked = [said for said in self.unasked if now - said[0] < REPEATED_S]
        self.unasked.append((now, station.key, words))
        times = sum(said[1:] == (station.key, words) for said in self.unasked)
        if times >= (LETTERS if letter else REPEATED):
            self.problem("a controller repeats itself", f"{times} times in ten minutes, {station.callsign}: {text}")
