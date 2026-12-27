"""Any pilot, at any moment, in a made-up world: what must always hold.

A flight goes from stand to stand (`flights.GateToGate`), and at every new moment of it a pilot asks "what if I said this,
or that, or nothing": all of it put aside again (`anyworld.aside`), so that the flight goes on as if nothing was asked.
Whether an answer was right is judged by the world as it was written (`anyworld`), never by the engine.

To add a question: a function under `@moment("what always holds")`. It is asked at every new moment of every flight.
To add something no controller may say: a line in `AnyPilot.judge`.
"""

from __future__ import annotations

import inspect
import itertools
import math
import random
import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import pytest

from proatc import atis, centers, navdata, routemap
from proatc import phraseology as say
from proatc.atis import AtisBook
from proatc.datis import RealRunways
from proatc.engine import Reply
from proatc.flights import GateToGate
from proatc.intents import INTENTS, ITEMS, Intent
from proatc.navdata import RANGE_NM, distance_nm, prefer_airports
from proatc.radio import current_station, who_answers
from proatc.replychecks import CONTACT, DIGIT, RUNWAY, SQUAWK, spoken_khz
from proatc.taxi import aircraft_category
from proatc.weather import Cloud, Weather

from .anyworld import AREAS, CROSSFIELD, DATE_LINE, EASTBROOK, FIELDS, MESSY, TIDY, WESTMOOR, Area, Field, World, aside, heard_on

LEVEL = re.compile(
    rf"\b(?:maintain|climb|descend)(?: to)? (flight level(?: {DIGIT})+|{DIGIT}(?: {DIGIT})* (?:thousand(?: {DIGIT} hundred)?|hundred))"
)
BY_IDENT = {known.ident: known for known in FIELDS}
SILENT = {"other", "traffic_call"}  # speech nothing was made of, and a call to nobody: left to the language model
MOMENTS: dict[str, Callable] = {}
# Faults of the engine found here and not mended yet: what is wrong, and how it comes to it.
KNOWN: dict[str, str] = {}


def moment(what: str) -> Callable:
    def add(question: Callable) -> Callable:
        MOMENTS[what] = question
        return question

    return add


class AnyPilot(GateToGate):
    def __init__(
        self, world: World, origin: str, destination: str, questions: tuple[str, ...] | None = None, **more: Any
    ) -> None:
        super().__init__(world.db, world.shared, origin, destination, **more)
        self.engine.set_plan(replace(self.engine.flight.plan, route=BY_IDENT[origin].way_out))
        self.world = world
        self.speeds: set[str] = set()  # as said, each with its readback listened for
        self.questions = {what: MOMENTS[what] for what in (MOMENTS if questions is None else questions)}
        self.asked_at: set[tuple] = set()
        self.answers: list[str] = []  # every word heard, for comparing two worlds
        self.asking = ""

    # ---- asking ----

    def wrong(self, what: str, words: str) -> None:
        self.problem(what, f"{self.asking}: {words}" if self.asking else words)

    def call(self, intent: Intent | dict, station: Any, raw: dict, issue: Any = None) -> Reply | None:
        intent = Intent.from_dict(intent) if isinstance(intent, dict) else intent
        reply = self.engine.handle(intent, station, issue or self._issue(station), raw, 0.0)
        return self.listen(intent.intent, station, raw, reply)

    def look(self, station: Any, raw: dict, issue: Any = None) -> Reply | None:
        return self.listen("", station, raw, self.engine.tick(station, issue or self._issue(station), raw))

    def listen(self, asked: str, station: Any, raw: dict, reply: Reply | None) -> Reply | None:
        self.answers.append(f"{self.stage}/{self.asking}/{asked}: {reply.text or reply.note if reply else None}")
        if reply is not None and reply.text:
            for what, how in self.judge(station, raw, reply):
                self.wrong(what, f"{station.callsign} ({asked or 'unasked'}): {how}: {reply.text}")
        return reply

    @property
    def here(self) -> Field:
        """The airport it is at, on the ground."""
        return BY_IDENT[self._ground_airport().ident]

    def place(self, raw: dict) -> tuple[float, float]:
        return self.world.back((raw["lat"], raw["lon"]))

    # ---- what no controller may say ----

    def judge(self, station: Any, raw: dict, reply: Reply) -> Iterator[tuple[str, str]]:
        text, place = reply.text, self.place(raw)
        slower = re.search(r"reduce speed (?:to )?([a-z ]+?)(?: knots|,|$)", text)
        if slower and "speed" in reply.expect:
            self.speeds.add(slower[1])
        elif slower and slower[1] not in self.speeds:  # one said again has been listened for already
            yield "a speed given, and nobody listens to its readback", text
        feet = raw["elevation_m"] / 0.3048
        for name, words in CONTACT.findall(text):
            khz = spoken_khz(words)
            there = heard_on(khz, place, feet)
            owner = next(
                (known for known in FIELDS for radio in known.radios if radio.khz == khz and name.startswith(radio.name)), None
            )
            if owner and "Tower" in name and distance_nm(*place, owner.lat, owner.lon) > RANGE_NM["tower"] + 1:
                yield "sent to a tower out of range", name
            elif not any(name.startswith(each) and controls for each, (_, controls) in there.items()):
                yield "sent to a controller who is not there", f"{name} on {khz}, where {', '.join(there) or 'nobody'} answers"
            if not 118000 <= khz <= 136990:
                yield "sent to a frequency a civil radio does not have", str(khz)
        if station.airport is None:
            return
        known = BY_IDENT[station.airport.ident]
        runways = {say.runway(end): end for strip in reversed(known.strips) for end in strip.ends}
        named = [runways[words] for words in RUNWAY.findall(text) if words in runways]
        american = known.country.startswith("USA")
        if ("Q N H" if american else "altimeter") in text:
            yield "spoken to as in another country", known.country
        if (
            named
            and "expect visual approach" in text
            and any(f"RW{named[-1].zfill(2)}," in row for row in known.procedures if "APPCH" in row)
        ):
            yield "told to expect a visual approach where there is a published one", named[-1]
        if raw["on_ground"]:
            on, flight = known.on(place), self.engine.flight
            if (
                re.search(r"cleared to \w+.* squawk", text)
                and flight.runway in known.departures.values()
                and not (flight.sid or self.landed)
            ):
                yield "cleared without the departure its runway has", str(flight.runway)
            if "cleared for takeoff" in text and "cancel" not in text and named:
                x, y = known.xy(place)
                strip = known.strip(named[-1])
                threshold, course = strip.ends[named[-1]]
                ahead = strip.length - abs(x - threshold)
                if abs(y - strip.y) < 250 and ahead < strip.length * 0.49 and self.aircraft != "C172" and not self.landed:
                    turned = abs((raw["heading_true"] - course + 180) % 360 - 180) > 90 and on is strip
                    end = ", lined up at its other end" if turned else ""
                    yield f"cleared for takeoff with little of the runway ahead{end}", f"{ahead:.0f} m of {named[-1]}"
                if any(math.dist((x, y), (stand.x, stand.y)) < 45 for stand in known.stands):
                    when = ", after landing" if self.landed else ", its taxi given" if self.stage == "taxi out" else ""
                    yield f"cleared for takeoff on the stand{when}", named[-1]
                if on is not None and named[-1] not in on.ends and on.name not in self.crossing_cleared:
                    when = ", its taxi given" if flight.taxi_goal else ""
                    yield (
                        f"cleared for takeoff from another runway than the one it is on{when}",
                        f"on {on.name}, from {named[-1]}",
                    )
                over = {*self.crossing_cleared, known.strip(named[-1]).name}
                left = [strip.name for strip in known.crossed(self.way(raw)) if strip.name not in over]
                if left:
                    when = ", after landing" if self.landed else ""
                    yield f"cleared for takeoff with a runway still to cross{when}", ", ".join(left)
            if (
                flight.runway
                and not flight.has_been_airborne
                and known.departures.get(flight.sid, flight.runway) != flight.runway
            ):
                yield "a departure of another runway", f"{flight.sid} is not flown from {flight.runway}"
            route = flight.taxi_route.points if flight.taxi_route else []
            if re.search(r"\btaxi (?:to|via)\b", text) and route and "contact" not in text:
                points = [self.world.back(point) for point in route]
                goal = flight.taxi_goal[1] if flight.taxi_goal[0] == "runway" else None
                crossed = {s.name for s in known.crossed([place, *points]) if goal not in s.ends and s is not on}
                told_of = {known.strip(each.split("/")[0]).name for each in flight.crossings}
                if crossed - told_of - self.crossing_cleared:
                    yield "a taxi route over a runway that is not named", ", ".join(crossed - told_of)
                along = [
                    known.on(a)
                    for a, b in zip([place, *points], points, strict=False)
                    if known.on(a) and known.on(a) is known.on(b)
                ]
                if any(goal not in strip.ends and strip is not on for strip in along):
                    yield "a taxi route along a runway", along[0].name
                first = known.on(points[0])
                if on is None and first and self.landing_cleared in first.ends and goal not in first.ends:
                    side = known.xy(place)[1] - first.y
                    ahead = [
                        n for n in known.nodes.values() if (n[1] - first.y) * side > 0 and math.dist(n, known.xy(place)) < 300
                    ]
                    if any(known.on(known.at(*node)) is None for node in ahead):
                        yield "a taxi route that begins on the runway just left", first.name
            stand = next(
                (s for s in known.stands if f"to stand {say.stand(s.name)}" in text or f"to gate {say.stand(s.name)}" in text),
                None,
            )
            if stand and not known.served(stand):
                yield "sent to a stand no taxiway reaches", stand.name
        elif "cleared to land" in text and named:
            strip = known.strip(named[-1])
            x, course = strip.ends[named[-1]]
            miles = math.dist(known.xy(place), (x, strip.y)) / 1852
            if miles > 10.5 and not self.landing_cleared:
                yield "cleared to land from far away", f"{miles:.0f} miles from {named[-1]}"

    def way(self, raw: dict) -> list[tuple[float, float]]:
        """Where the pilot is still to taxi."""
        points = self.lateral[1] if self.lateral[0] == "path" else []
        return [self.place(raw), *(self.world.back(point) for point in points)]

    # ---- the flight ----

    def _radio(self, raw: dict) -> None:
        if self.questions and self.khz and not raw["on_ground"]:
            _, station = current_station(self.db, raw)
            if station is not None and station.key in self.engine.flight.contacted:
                self.put("an instruction the pilot talks over is still given", talked_over, station, raw)
        super()._radio(raw)
        if self.stopped or not self.khz:
            return
        raw = self._raw()
        _, station = current_station(self.db, raw)
        if station is None:
            return
        flight = self.engine.flight
        now = (self.stage, flight.phase, station.key, flight.arrival and flight.arrival.stage, self.holding_short, self.lateral[0],
               flight.awaiting_landing, bool(self.landing_cleared), station.key in flight.contacted)  # fmt: skip
        fresh = now not in self.asked_at
        self.asked_at.add(now)
        for what, question in self.questions.items():
            if fresh or getattr(question, "always", False):
                self.put(what, question, station, raw)

    def _read_back(self, station: Any, issue: Any, raw: dict, reply: Reply) -> None:
        now = (station.kind, *sorted(reply.expect), self.stage)
        if self.questions and now not in self.asked_at:
            self.asked_at.add(now)
            self.put("an instruction is read back", read_back, station, raw, reply)
        super()._read_back(station, issue, raw, reply)

    def _heard(self, station: Any, issue: Any, raw: dict, reply: Reply) -> None:
        self.listen("in flight", station, raw, reply)
        super()._heard(station, issue, raw, reply)
        self.shown(reply.text)

    def shown(self, text: str) -> None:
        """The window shows what was said on the radio."""
        now = self.engine.summary()
        if new := now.keys() - LEFT_OVER - OF_THE_NEXT:
            self.wrong("new in the window: is it forgotten with the flight (LEFT_OVER) or not (OF_THE_NEXT)?", ", ".join(new))
        for code in SQUAWK.findall(text):
            if say.digits(now.get("assigned_squawk", "")) != code.strip():
                self.wrong("the window shows another code than the one said", f"{now.get('assigned_squawk')}: {text}")
        said, level = LEVEL.findall(text), now.get("cleared_level", "")
        words = (
            f"flight level {say.digits(level)}" if level.startswith("FL") else say.altitude(int(re.sub(r"\D", "", level) or 0))
        )
        if said and level and said[-1].strip() != words:
            self.wrong("the window shows another level than the one said", f"{level}: {text}")

    def put(self, what: str, question: Callable, *given: Any) -> None:
        t, self.asking = self.t, what
        with aside(self.engine):
            question(self, *given)
        self.t, self.asking = t, ""


# ---- the questions -----------------------------------------------------------------------------------------------------


@moment("whatever the window offers is answered")
def offered(pilot: AnyPilot, station: Any, raw: dict) -> None:
    issue = pilot._issue(station)
    for call in pilot.engine.suggestions(station, issue, raw):
        intent = dict(call["intent"])
        if call.get("needs"):
            intent[call["needs"]] = {"destination": "EGWM", "fix": "MIDDL", "route": "MIDDL EASTX"}[call["needs"]]
        with aside(pilot.engine):
            reply = pilot.call(intent, station, raw)
            if reply is None or not (reply.text or reply.note):
                pilot.wrong("a call the window offers is not answered", f"'{call['label']}' to {station.callsign}")
            elif not call["intent"]["intent"].startswith(("request", "cancel")) and re.search(NOT_BELIEVED, reply.text):
                pilot.wrong("a report the window offers is not believed", f"'{call['label']}': {reply.text}")


NOT_BELIEVED = r"\bunable\b|\bnot yet\b|\balready\b|\bnegative\b"  # a request may be refused, a report offered is true
# What a pilot can ask for on every leg of an instrument flight is on the window at each of them.
ALWAYS_OFFERED = {"cancel_ifr", "radio_check"}


@moment("what can be asked at any time is offered at any time")
def always_offered(pilot: AnyPilot, station: Any, raw: dict) -> None:
    offered = {call["intent"]["intent"] for call in pilot.engine.suggestions(station, pilot._issue(station), raw)}
    if not raw["on_ground"] and ALWAYS_OFFERED - offered:
        pilot.wrong(
            "a call that can always be made is not offered", f"{', '.join(ALWAYS_OFFERED - offered)} to {station.callsign}"
        )


@moment("whatever a pilot says is answered")
def anything(pilot: AnyPilot, station: Any, raw: dict) -> None:
    for name in INTENTS:
        with aside(pilot.engine):
            reply = pilot.call(Intent(name), station, raw)
            if name not in SILENT and (reply is None or not (reply.text or reply.note)):
                pilot.wrong("a call is not answered, and nothing says why", f"{name} to {station.callsign}")


@moment("the same question gets the same answer")
def asked_twice(pilot: AnyPilot, station: Any, raw: dict) -> None:
    for item in ITEMS:
        with aside(pilot.engine):
            answers = [pilot.call(Intent("request_information", item=item), station, raw) for _ in range(3)]
            first, second, third = (each.text.replace(f"{station.callsign}, ", "", 1) if each else "" for each in answers)
            if second != third or first != second:
                pilot.wrong("the same question gets another answer", f"{item}: '{first}', then '{second}', then '{third}'")


@moment("whoever is called is who is there")
def who_is_there(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Every frequency of the world, tried from here."""
    place, feet, ground = pilot.place(raw), raw["elevation_m"] / 0.3048, bool(raw["on_ground"])
    mine = {pilot.origin.ident, pilot.destination.ident}
    for khz in sorted(
        {radio.khz for known in FIELDS for radio in known.radios if radio.civil} | {khz for area in AREAS for khz in area.khz}
    ):
        there, found = heard_on(khz, place, feet), who_answers(pilot.db, khz, raw)
        if found is None:
            talking = 0.6 if khz == pilot.khz else 0.0  # a centre is still heard a little beyond its boundary
            for name, (whose, _) in there.items():
                near = whose.holds(*place, talking) if isinstance(whose, Area) else distance_nm(*place, whose.lat, whose.lon) < 8
                if near and (isinstance(whose, Area) or feet < 3000):
                    pilot.wrong("nobody answers where somebody is", f"{khz}: {name}")
            continue
        if found.callsign not in there:
            pilot.wrong("somebody answers who is not there", f"{khz}: {found.callsign}, not {', '.join(there) or 'nobody'}")
            continue
        whose = there[found.callsign][0]
        near = [each for each, _ in there.values() if isinstance(each, Field) and distance_nm(*place, each.lat, each.lon) < 9]
        low = feet < 2500  # above that a radar controller's range, further than a tower's, can decide
        if low and isinstance(whose, Field) and whose.ident not in mine and any(each.ident in mine for each in near):
            pilot.wrong("another airport answers in place of the flight's own", f"{khz}: {found.callsign}")
        radar = found.kind in ("approach", "departure") and "Tower" not in found.callsign  # an approach may be called that too
        if ground and radar and any("Tower" in name for name in there):
            pilot.wrong("a radar controller answers an aircraft on the ground for the tower", f"{khz}: {found.callsign}")
        if isinstance(whose, Field) and found.kind in ("tower", "ground", "delivery") and feet > 20000:
            pilot.wrong("a tower answers in the cruise", f"{khz}: {found.callsign} at {feet:,.0f} ft")


@moment("another airport's controllers give nothing away")
def neighbours(pilot: AnyPilot, station: Any, raw: dict) -> None:
    if not raw["on_ground"]:
        return
    here = pilot.here
    for known in FIELDS:
        if known is here or distance_nm(known.lat, known.lon, here.lat, here.lon) > 20:
            continue
        for kind in ("delivery", "ground", "tower"):
            other = pilot.db.station_of(pilot.db.airport(known.ident), kind)
            for name in (
                ("request_clearance", "request_pushback", "request_taxi", "ready_for_departure", "inbound") if other else ()
            ):
                with aside(pilot.engine):
                    reply = pilot.call(Intent(name, flight_rules="IFR"), other, {**raw, "com1_khz": other.khz})
                    if reply and re.search(r"cleared|approved|taxi (?:to|via)|\bsquawk", reply.text):
                        pilot.wrong(
                            "another airport's controller works the flight", f"{other.callsign}, at {here.name}: {reply.text}"
                        )
                    if reply and here.controlled and not CONTACT.search(reply.text):
                        pilot.wrong("another airport's controller does not say who to call", f"{other.callsign}: {reply.text}")


def wind_from(issue: Any, degrees: float, knots: float) -> Any:
    return replace(issue, letter="W", weather=replace(issue.weather, wind_dir_true=degrees % 360, wind_kt=knots))


@moment("no takeoff before its time")
def ready_too_early(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Ready, to the tower, wherever it is by now; and the same after the wind has turned round."""
    tower = pilot.db.station_of(pilot.origin, "tower")
    if not raw["on_ground"] or pilot.landed or pilot.stage in ("takeoff", "lining up") or tower is None:
        return
    raw = {**raw, "com1_khz": tower.khz}
    with aside(pilot.engine):
        pilot.call(Intent("ready_for_departure"), tower, raw)
    runway = pilot.engine.flight.runway
    if runway is None:
        return
    course = pilot.here.strip(runway).ends[runway][1]
    turned = wind_from(pilot._issue(tower), course + 180, 14)
    for given in (("ready_for_departure",), ("say_again", "ready_for_departure"), ("request_taxi",)):
        with aside(pilot.engine):
            for name in given:
                reply = pilot.call(Intent(name), tower if name != "request_taxi" else station, raw, turned)
            if reply and "cleared for takeoff" in reply.text and pilot.stage != "lined up":
                pilot.wrong("cleared for takeoff with the wind behind it", f"runway {runway}: {reply.text}")
            sid, now = pilot.engine.flight.sid, pilot.engine.flight.runway
            if reply and now != runway and sid and pilot.here.departures.get(sid) not in (None, now):
                pilot.wrong("the runway is changed and the departure is not", f"{sid} from {now}: {reply.text}")


ready_too_early.always = True


@moment("an emergency can be declared and cancelled")
def emergency(pilot: AnyPilot, station: Any, raw: dict) -> None:
    code = pilot.engine.flight.squawk
    for name in ("mayday", "pan_pan"):
        with aside(pilot.engine):
            pilot.call(Intent(name), station, raw)
            set_to = {**raw, "squawk": int(pilot.engine.flight.squawk or 1200)}
            pilot.look(station, set_to)
            reply = pilot.call(Intent("cancel_emergency"), station, set_to)
            now = pilot.engine.summary()
            if now.get("emergency"):
                pilot.wrong("an emergency cancelled is still one", str(now["emergency"]))
            if now.get("assigned_squawk") != code:
                pilot.wrong("the code from before is not given back", f"{code} before, {now.get('assigned_squawk')} after")
            if code and name == "mayday" and say.digits(code) not in (reply.text if reply else ""):
                pilot.wrong("the code to go back to is not said", reply.text if reply else "nothing said")


@moment("a new A T I S is told to those it is for")
def new_atis(pilot: AnyPilot, station: Any, raw: dict) -> None:
    issue = pilot._issue(station)
    if issue is None:
        return
    with aside(pilot.engine):
        for letter in (issue.letter, *"XXXX"):  # what the controller had to say first is read back in between
            reply = pilot.look(station, raw, replace(issue, letter=letter))
            pilot.engine.flight.pending = None
            if reply is not None and "information X-ray" in reply.text:
                break
        else:
            return
        last = next((line for line in reversed(pilot.said) if "pilot:" not in line), "")
        landing = not raw["on_ground"] and ("cleared to land" in last or "continue approach" in last)
        if landing or raw["on_ground"] and "cleared for takeoff" in last:
            pilot.wrong("told of a new A T I S when it is about to land or take off", reply.text)
        if not raw["on_ground"] and station.kind != "tower" and pilot.stage in ("departure", "en route"):
            pilot.wrong("told of a new A T I S of the airport it has left", reply.text)


@moment("one who has left is not cleared to land")
def calls_the_tower_again(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Back on the frequency it took off on, only saying who it is."""
    tower = pilot.db.station_of(pilot.origin, "tower")
    if raw["on_ground"] or pilot.stage not in ("departure", "en route") or tower is None or raw["vs_fpm"] < 300:
        return
    raw = {**raw, "com1_khz": tower.khz}
    if who_answers(pilot.db, tower.khz, raw) is None:
        return
    for name in ("check_in", "initial_call", "position_report", "radio_check"):
        with aside(pilot.engine):
            reply = pilot.call(Intent(name), tower, raw)
            if reply and re.search("cleared to land|continue approach|report final|downwind", reply.text):
                how = ", when it says where it is" if name == "position_report" else ""
                pilot.wrong(f"a flight on its way out is worked as one coming in{how}", f"{name}: {reply.text}")


def readings(expect: dict[str, Any], known: Field | None) -> Iterator[tuple[str, dict[str, Any]]]:
    """Each item of an instruction, heard wrong. An item nobody has told here how to get wrong stops the test."""
    for key, given in expect.items():
        ends = [end for strip in known.strips for end in strip.ends] if known else []
        if key in ("runway", "hold_short", "crossing"):
            allowed = str(given).split("/")
            wrong: list[Any] = [end for end in ends if end not in allowed and end not in expect.get("own", ())][:3]
            yield from ((key, {"runway": end}) for end in wrong)
        elif key == "heading":
            yield from ((key, {key: off}) for off in (0, given + 30, given - 10) if 5 < abs(off - given) % 360 < 355)
        else:
            wrong_by = {"squawk": "0000", "frequency": f"{float(given) + 0.1:.3f}" if key == "frequency" else "", "altitude": 0}
            more = {"qnh": 1 if isinstance(given, (int, float)) and given < 100 else 10, "altitude": 1000, "speed": 40}
            assert key in {**wrong_by, **more}, f"an instruction holds '{key}': say here how a pilot gets it wrong"
            yield key, {key: given + more[key] if key in more else wrong_by[key]}


def read_back(pilot: AnyPilot, station: Any, raw: dict, reply: Reply) -> None:
    """An instruction, before it is answered: heard wrong, not answered, and answered."""
    engine, known = pilot.engine, BY_IDENT[station.airport.ident] if station.airport else None
    right = engine._readback_intent(reply.expect)
    own = engine.flight.runway
    for key, wrong in readings(reply.expect, known):
        if wrong.get("runway") == own and own is not None and key != "runway":
            continue  # its own runway, said with the one to hold short of, is right as well
        with aside(engine):
            answer = pilot.call({**right, **wrong}, station, raw)
            if answer is None or not answer.correction:
                pilot.wrong("a wrong readback is not corrected", f"{key}: {wrong} for {reply.expect}: {reply.text}")
    with aside(engine):
        answer = pilot.call(right, station, raw)
        if answer is None or answer.correction or engine.flight.pending is reply:
            pilot.wrong("a right readback is not taken", f"{right}: {answer and answer.text}")
        said = f"{reply.text} {answer.text if answer else ''}"
        contact = [spoken_khz(words) for _, words in CONTACT.findall(said)]
        shown = round(float(engine.summary().get("next_frequency", 0)) * 1000)
        if contact and contact[-1] != raw["com1_khz"] and abs(shown - contact[-1]) > 6:
            pilot.wrong("the frequency said is not the one offered to tune", f"{shown} shown: {said}")
    with aside(engine):
        t = pilot.t
        for later in (5, 14) if set(reply.expect) == {"speed"} else (5, 15, 28):
            pilot.t = t + later
            another = pilot.look(station, raw)
            if another is not None and another.expect and another.expect != reply.expect:
                pilot.wrong(
                    "another instruction before the first is read back", f"{reply.text}, then {later} s later {another.text}"
                )
        pilot.t = t


@moment("what a controller asks can be answered")
def asked(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Off its way, off its level, or with a code set in error: whatever the controller asks then, each of the answers the
    window offers settles it."""
    if raw["on_ground"]:
        return
    lat = raw["lat"]
    astray = {
        "far to the left": {"lat": lat + 0.2}, "far to the right": {"lat": lat - 0.2}, "too high": {"elevation_m": raw["elevation_m"] + 400},
        "too low": {"elevation_m": max(raw["elevation_m"] - 400, 250.0)}, "7700 set": {"squawk": 7700}, "too fast": {"ias_kt": 330.0},
    }  # fmt: skip
    for how, change in astray.items():
        with aside(pilot.engine):
            t, there, heard = pilot.t, {**raw, **change}, None
            for _ in range(8):
                pilot.t += 15
                reply = pilot.look(station, there)
                if pilot.engine.flight.question is not None:
                    heard = reply
                    break
                if reply is not None and reply.expect:
                    with aside(pilot.engine):
                        read_back(pilot, station, there, reply)
                pilot.engine.flight.pending = None
            if heard is not None:
                answers = [
                    call for call in pilot.engine.suggestions(station, pilot._issue(station), there) if call.get("answers")
                ]
                if not answers:
                    pilot.wrong("a question the window has no answer to", f"{how}: {heard.text}")
                for call in answers if not any(call.get("needs") for call in answers) else ():
                    with aside(pilot.engine):
                        reply = pilot.call(call["intent"], station, there)
                        if reply is None or not reply.text:
                            pilot.wrong(
                                "a question answered as offered, and nothing said to it", f"{heard.text} '{call['text']}'"
                            )
                        elif reply.text == heard.text:
                            pilot.wrong("a question answered as offered, and asked again", f"{heard.text} '{call['text']}'")
            pilot.t = t


@moment("off the runway, the way to the stand begins off the runway")
def just_vacated(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Called clear of the runway from a little way down each taxiway that leaves it."""
    if (
        not pilot.landed
        or not raw["on_ground"]
        or station.airport is None
        or pilot.stage not in ("vacating", "vacated", "landing roll")
    ):
        return
    known = pilot.here
    controller = pilot.db.station_of(pilot.destination, "ground") or pilot.db.station_of(pilot.destination, "tower")
    strip = known.strip(pilot.landing_cleared)
    for a, b, _ in known.ways:
        one, other = sorted((known.nodes[a], known.nodes[b]), key=lambda at: abs(at[1] - strip.y))
        if one[1] == strip.y != other[1]:
            part = 60 / abs(other[1] - one[1])
            lat, lon = pilot.world.moved(known.at(one[0], one[1] + (other[1] - one[1]) * part))
            with aside(pilot.engine):
                there = {**raw, "lat": lat, "lon": lon, "com1_khz": controller.khz, "groundspeed_ms": 0.0}
                pilot.engine.tick(controller, pilot._issue(controller), there)
                pilot.engine.flight.pending = None
                pilot.call(Intent("runway_vacated"), controller, there)


# ---- other aircraft ------------------------------------------------------------------------------------------------------


def with_traffic(raw: dict, *others: tuple[float, float, float, float, bool]) -> dict:
    """The sim's aircraft, the user's own first: latitude, longitude, feet, heading, on the ground."""
    own = (raw["lat"], raw["lon"], raw["elevation_m"] / 0.3048, raw["heading_true"], bool(raw["on_ground"]))
    all_of_them = [own, *others]
    return {
        **raw,
        "tcas_lat": [each[0] for each in all_of_them],
        "tcas_lon": [each[1] for each in all_of_them],
        "tcas_ele_m": [each[2] * 0.3048 for each in all_of_them],
        "tcas_heading": [each[3] for each in all_of_them],
        "tcas_vs_fpm": [0.0 if each[4] else -700.0 for each in all_of_them],
        "tcas_on_ground": [int(each[4]) for each in all_of_them],
    }


def on_final(
    pilot: AnyPilot, known: Field, end: str, miles: float, wheels: bool = False
) -> tuple[float, float, float, float, bool]:
    """On the way down to this runway; with negative miles, on it."""
    strip = known.strip(end)
    x, course = strip.ends[end]
    out = -1 if course == 90 else 1
    place = pilot.world.moved(known.at(x + out * miles * 1852, strip.y))
    return (*place, known.elev + max(miles, 0.0) * 318, course, wheels or miles <= 0)


@moment("a runway in use by another is not given, and one that is not is")
def traffic_on_departure(pilot: AnyPilot, station: Any, raw: dict) -> None:
    runway, known = pilot.engine.flight.runway, pilot.here
    if pilot.stage != "ready" or station.kind != "tower" or runway is None:
        return
    ready = Intent("ready_for_departure")
    with aside(pilot.engine):
        alone = pilot.call(ready, station, raw)
    if alone is None or "cleared for takeoff" not in alone.text:
        return
    for where in (-0.4, 2.0):
        with aside(pilot.engine):
            busy = with_traffic(raw, on_final(pilot, known, runway, where))
            reply = pilot.call(ready, station, busy)
            if reply is None or "cleared for takeoff" in reply.text:
                pilot.wrong("cleared for takeoff in front of another aircraft", f"{where} miles from {runway}")
                continue
            offered_now = [call["label"] for call in pilot.engine.suggestions(station, pilot._issue(station), busy)]
            if "Ready for departure" in offered_now:
                pilot.wrong("offered to say what is waited on", f"held for traffic, and offered: {', '.join(offered_now)}")
            pilot.engine.flight.pending = None
            unasked = ""
            for _ in range(12):
                pilot.t += 5
                again = pilot.look(station, raw)
                unasked += again.text if again else ""
            if "cleared for takeoff" not in unasked:
                pilot.wrong("held for traffic that has gone, and never cleared", unasked)
            pilot.t -= 60
    own = (raw["lat"], raw["lon"], raw["elevation_m"] / 0.3048, raw["heading_true"])
    beside = [end for strip in known.strips for end, (_, course) in strip.ends.items()
              if strip is not known.strip(runway) and course == known.strip(runway).ends[runway][1] and strip.surface == 1]  # fmt: skip
    harmless = {
        f"on final for {end}": [on_final(pilot, known, end, 2.0)] for end in beside if known.strip(end).length > 1500
    } | {
        "at the stands": [(*pilot.world.moved(known.at(s.x, s.y)), known.elev, 0.0, wheels) for s in known.stands for wheels in (True, False)],
        "on the ground under the final": [(*on_final(pilot, known, runway, 2.0)[:2], known.elev, course, False) for course in (90.0, 270.0)],
        "where the user is": [(*own, True), (*own, False)],
    }  # fmt: skip
    for what, others in harmless.items():
        with aside(pilot.engine):
            reply = pilot.call(ready, station, with_traffic(raw, *others))
            if reply is None or reply.text != alone.text:
                pilot.wrong("held for an aircraft that is in nobody's way", f"one {what}: {reply and reply.text}")


@moment("a landing clearance holds until the runway is taken")
def traffic_on_landing(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Down final, sent around, back again, and sent around again."""
    if not pilot.landing_cleared or raw["on_ground"] or station.kind != "tower":
        return
    known, runway = BY_IDENT[station.airport.ident], pilot.landing_cleared

    def at(miles: float, busy: bool = False) -> dict:
        lat, lon, feet, course, _ = on_final(pilot, known, runway, miles)
        there = {
            **raw,
            "lat": lat,
            "lon": lon,
            "elevation_m": feet * 0.3048,
            "agl_m": (feet - known.elev) * 0.3048,
            "heading_true": course,
        }
        return with_traffic(there, on_final(pilot, known, runway, -0.3)) if busy else there

    for go_around in range(2):
        for miles in (6.0, 4.0, 3.0):
            pilot.t += 30
            reply = pilot.look(station, at(miles))
            if reply is not None and re.search("go around|cancel", reply.text):
                pilot.wrong("sent around with nothing on the runway", reply.text)
        pilot.t += 20
        reply = pilot.look(station, at(1.6, busy=True))
        if reply is None or "go around" not in reply.text:
            pilot.wrong(
                "a runway taken after the landing clearance",
                f"go-around {go_around + 1}: {reply.text if reply else 'nothing said'}",
            )
            return
        pilot.engine.flight.pending = None
        for miles in (9.0, 7.0, 5.0):
            pilot.t += 60
            reply = pilot.look(station, at(miles))
            if reply is not None and "cleared to land" in reply.text:
                pilot.wrong("cleared to land again without asking, after a go-around", reply.text)
        pilot.t += 30
        pilot.call(Intent("position_report", position="final"), station, at(7.0))
        pilot.engine.flight.pending = None


@moment("one that has gone around is not cleared to land unasked")
def goes_around(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """The pilot breaks off the approach, before or after the landing clearance, and climbs away along the runway."""
    airport = station.airport
    if raw["on_ground"] or station.kind != "tower" or airport.ident != pilot.destination.ident or not pilot.engine.flight.arrival:
        return
    with aside(pilot.engine):
        runway = pilot.engine.flight.runway
        pilot.call(Intent("going_around"), station, raw)
        for miles in (2.0, 1.0, 0.0, -1.0):
            pilot.engine.flight.pending = None
            pilot.t += 20
            lat, lon, _, course, _ = on_final(pilot, BY_IDENT[airport.ident], runway, miles)
            climbing = {"vs_fpm": 1500.0, "agl_m": 500.0, "elevation_m": airport.elev_ft * 0.3048 + 500, "heading_true": course}
            reply = pilot.look(station, {**raw, **climbing, "lat": lat, "lon": lon})
            if reply is not None and "cleared to land" in reply.text:
                pilot.wrong("cleared to land while going around", reply.text)


def talked_over(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """The controller has decided, its voice is still being made, and the pilot calls first."""
    engine = pilot.engine
    engine.voiced = True
    given = pilot.look(station, raw)
    if given is None or not given.expect or given.correction:
        return
    for name, more in (
        ("radio_check", {}),
        ("request_climb", {}),
        ("request_information", {"item": "altitude"}),
        ("request_speed", {}),
    ):
        with aside(engine):
            first = pilot.call(Intent(name, **more), station, raw)
            if engine.not_yet_said():
                continue  # still to be said
            unasked = [first] if first else []
            for _ in range(10):
                if engine.flight.pending is not None:
                    engine.on_air(engine.flight.pending)
                    pilot.call(engine._readback_intent(engine.flight.pending.expect), station, raw)
                pilot.t += 20
                reply = pilot.look(station, raw)
                unasked += [reply] if reply else []
            pilot.t -= 200
            if "frequency" in given.expect and not any(
                each.expect.get("frequency") == given.expect["frequency"] for each in unasked
            ):
                pilot.wrong(
                    "an instruction talked over is lost",
                    f"{name} over '{given.text}': '{first and first.text}', then {[each.text for each in unasked]}",
                )


# ---- the flights ---------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def worlds(tmp_path_factory):
    folder = tmp_path_factory.mktemp("worlds")
    yield {name: World(folder / name, written) for name, written in {"messy": MESSY, "tidy": TIDY, "moved": DATE_LINE}.items()}
    prefer_airports([])


PAIRS = (("EGWM", "EDEB"), ("EDEB", "EGWM"), ("EDCC", "KFAR"), ("XK003M", "EDCC"), ("KFAR", "26N"), ("26N", "XK003M"))


def told(problems: list[tuple[str, str]]) -> str:
    return "\n".join(f"{kind}: {how}" for kind, how in problems if kind not in KNOWN)


@pytest.mark.parametrize("origin, destination", PAIRS)
def test_at_any_moment(worlds, origin, destination):
    """One flight, with every question asked at every new moment of it."""
    pilot = AnyPilot(worlds["messy"], origin, destination, seed=5)
    problems, _ = pilot.run()
    assert not told(problems), told(problems)


@pytest.mark.parametrize("origin, destination", PAIRS)
def test_how_the_data_is_written_changes_nothing(worlds, origin, destination):
    """Labels as real scenery has them or plain ones, runway "9" or "09" in the taxi network, rubbish between the rows, or
    all of it moved across the date line: the same flight hears the same words, and so does whoever it asks."""
    heard = {}
    for name, world in worlds.items():
        pilot = AnyPilot(
            world, origin, destination, questions=("whoever is called is who is there", "whatever the window offers is answered")
        )
        problems, said = pilot.run()
        assert not told(problems), f"{name}: {told(problems)}"
        heard[name] = said + pilot.answers
    for name in ("tidy", "moved"):
        differ = next(((a, b) for a, b in zip(heard["messy"], heard[name], strict=False) if a != b), None)
        assert differ is None and len(heard["messy"]) == len(heard[name]), (
            f"{name}:\n{differ and differ[1]}\nand not\n{differ and differ[0]}"
        )


def test_asking_leaves_no_trace(worlds):
    """The questions are put aside again: a flight that is asked them flies as one that is not. (When this fails, the app
    has a new memory that `anyworld.aside` does not know.)"""
    said = [AnyPilot(worlds["messy"], "EGWM", "EDEB", questions=which).run()[1] for which in ((), None)]
    assert said[0] == said[1]


class SlowPilot(AnyPilot):
    """Reads each instruction back only after a while. The controller waits for it: one instruction at a time."""

    given: tuple[float, Any, Reply] | None = None

    def _read_back(self, station: Any, issue: Any, raw: dict, reply: Reply) -> None:
        self.given = (self.t, station, reply)

    def _radio(self, raw: dict) -> None:
        if self.given is not None:
            since, station, reply = self.given
            flight = self.engine.flight
            if self.t - since < (11 if set(reply.expect) == {"speed"} else 25) and flight.pending is reply:
                another = self.look(station, raw)
                if another is not None and another.expect and not another.correction:
                    self.wrong("another instruction before the last was read back", f"'{another.text}' after '{reply.text}'")
                return
            self.given = None
            if flight.pending is reply:
                super()._read_back(station, self._issue(station), raw, reply)
        super()._radio(raw)

    def _step_seconds(self) -> float:
        return min(super()._step_seconds(), 5.0)


@pytest.mark.parametrize("origin, destination", (("EGWM", "EDEB"), ("KFAR", "EDCC")))
def test_the_next_instruction_waits_for_the_readback_of_the_last(worlds, origin, destination):
    pilot = SlowPilot(worlds["messy"], origin, destination, questions=())
    problems, _ = pilot.run()
    assert not told(problems), told(problems)


@pytest.mark.parametrize("clouds", (3500, 700))
@pytest.mark.parametrize("wind", ((90, 4), (270, 4), (90, 9), (0, 0)))
def test_brought_to_a_runway_and_cleared_to_land_on_it(worlds, wind, clouds):
    """Where only one end of the runway has an approach, the wind and the clouds decide which end it is flown to. The tower
    clears the flight for that end, and ground gives it a stand it can taxi to."""
    for origin, destination, seed in (("EGWM", "EDEB", 1), ("XK003M", "EDEB", 2), ("KFAR", "EDCC", 3), ("EGWM", "EDCC", 4)):
        pilot = AnyPilot(worlds["messy"], origin, destination, questions=(), wind=wind, seed=seed)
        pilot.first_weather = replace(pilot.first_weather, clouds=[Cloud(1.0, clouds)])
        if (wind, clouds, destination) == ((90, 9), 700, "EDCC"):
            continue  # no way in: the wind is too strong behind the only approach, and the clouds too low for another
        problems, _ = pilot.run()
        assert not told(problems), told(problems)
        brought = pilot.landing_runway or pilot.approach_runway
        assert pilot.landing_cleared == brought, f"brought to runway {brought}, cleared to land on {pilot.landing_cleared}"


# ---- the judge itself ---

ON_STAND, ON_RUNWAY = (40, -960), (-1300, 0)  # at Westmoor: beside stand 1, and at the beginning of runway 09C
FALSE = (  # what a controller there might say, and what is wrong with it
    ("tower", ON_STAND, "runway zero niner center, cleared for takeoff", "cleared for takeoff on the stand"),
    (
        "tower",
        ON_RUNWAY,
        "runway zero niner left, cleared for takeoff",
        "cleared for takeoff from another runway than the one it is on",
    ),
    ("tower", ON_RUNWAY, "runway two seven center, cleared for takeoff", "cleared for takeoff with little of the runway ahead"),
    ("ground", ON_STAND, "contact Eastbrook Tower one one niner decimal one", "sent to a tower out of range"),
    ("ground", ON_STAND, "contact Westmoor Radar one one niner decimal one", "sent to a controller who is not there"),
    (
        "ground",
        ON_STAND,
        "contact Westmoor Tower two five seven decimal eight",
        "sent to a frequency a civil radio does not have",
    ),
    ("ground", ON_STAND, "altimeter two niner niner two", "spoken to as in another country"),
)


@pytest.mark.parametrize("kind, spot, text, fault", FALSE)
def test_a_wrong_instruction_is_noticed(worlds, kind, spot, text, fault):
    pilot = AnyPilot(worlds["messy"], "EGWM", "EDEB", questions=())
    pilot.plane.lat, pilot.plane.lon = pilot.world.moved(WESTMOOR.at(*spot))
    pilot.plane.heading = 90.0
    found = [
        what for what, _ in pilot.judge(pilot.db.station_of(pilot.origin, kind), pilot._raw(), Reply(f"November one, {text}"))
    ]
    assert fault in {what.split(",")[0] for what in found}, f"'{text}': {found or 'nothing noticed'}"


def test_a_right_instruction_is_not_taken_for_a_wrong_one(worlds):
    pilot = AnyPilot(worlds["messy"], "EGWM", "EDEB", questions=())
    for kind, text in (("ground", "contact Westmoor Tower one one eight decimal one"), ("ground", "Q N H one zero one three")):
        assert not list(pilot.judge(pilot.db.station_of(pilot.origin, kind), pilot._raw(), Reply(f"November one, {text}")))


# ---- a flight after another ------------------------------------------------------------------------------------------------


def flown_until(world: World, origin: str, destination: str, stage: str) -> AnyPilot:
    """A flight left where it is once it has come this far."""
    pilot = AnyPilot(world, origin, destination, questions=())
    step = pilot._radio

    def radio(raw: dict) -> None:
        step(raw)
        pilot.stopped = pilot.stopped or pilot.stage == stage

    pilot._radio = radio
    problems, _ = pilot.run()
    assert not told(problems) and pilot.stage == stage, told(problems) or f"never came to '{stage}'"
    return pilot


def next_flight(world: World, last: AnyPilot, origin: str, destination: str, order: str) -> AnyPilot:
    """The next flight, with the engine of the last one: `order` is what the pilot does first, and what then."""
    engine, memories = last.engine, [dict(memory) for memory in (navdata.TALKING_TO, navdata._HELD, centers._HELD)]
    pilot = AnyPilot(world, origin, destination, questions=())
    for memory, kept in zip((navdata.TALKING_TO, navdata._HELD, centers._HELD), memories, strict=True):
        memory.update(kept)
    plan, pilot.engine, pilot.watch.engine = pilot.engine.flight.plan, engine, engine
    pilot.t = pilot.stage_since = last.t
    engine.now = lambda: pilot.t
    if order == "the plan, then the aircraft":
        engine.set_plan(plan)
    pilot.khz = (pilot._first_station() or last.station).khz
    raw = pilot._raw()
    engine.tick(current_station(pilot.db, raw)[1], None, raw)  # the app looks once a second
    if order != "the plan, then the aircraft":
        engine.set_plan(plan)
    return pilot


LEFT_AT = ("parked", "taxi out", "lining up", "taxi in")


@pytest.mark.parametrize(
    "left_at, order",
    [(left_at, order) for left_at in LEFT_AT for order in ("the plan, then the aircraft", "the aircraft, then the plan")]
    + [("en route", "the aircraft, then the plan"), pytest.param("en route", "the plan, then the aircraft")],
)
def test_a_new_flight_is_like_the_first(worlds, left_at, order):
    """Whatever the last flight came to, the next one hears what a pilot who has just started the app hears. Its airport
    is the neighbour of the last one, on the same frequencies, or the same one where the last flight has landed."""
    world = worlds["messy"]
    for start in ("EDEB", "EDCC") if left_at == "parked" else ("EDEB",):
        last = flown_until(world, "XK003M", "EDCC", left_at)
        fresh = AnyPilot(world, start, "EGWM", questions=())
        fresh.t = fresh.stage_since = last.t
        problems, wanted = fresh.run()
        assert not told(problems), told(problems)
        prefer_airports([])
        last = flown_until(world, "XK003M", "EDCC", left_at)
        problems, said = next_flight(world, last, start, "EGWM", order).run()
        assert not told(problems), told(problems)
        assert said == wanted, next(
            f"heard '{a}', and a pilot who has just started '{b}'" for a, b in zip(said, wanted) if a != b
        )


def test_a_new_flight_forgets_who_was_talked_to(worlds):
    """On every frequency of every airport the one who answers is who would answer a pilot who has just started."""
    world = worlds["messy"]
    pilot = AnyPilot(world, "XK003M", "KFAR", questions=())  # neither is on a frequency that others have too

    def answers(known: Field, khz: int, started: bool) -> str | None:
        lat, lon = world.moved(known.at(0, -300))
        if started:
            navdata.forget_stations()
            world.centers.forget()
        station = current_station(world.db, {**pilot._raw(), "lat": lat, "lon": lon, "com1_khz": khz})[1]
        return station and station.callsign

    for last, following in itertools.permutations(FIELDS, 2):
        for khz in {radio.khz for radio in last.radios}:
            with aside(pilot.engine):
                answers(last, khz, started=True)
                pilot.engine.reset()
                heard = answers(following, khz, started=False)
                assert heard == answers(following, khz, started=True), f"{heard} on {khz} at {following.name}, after {last.name}"


@pytest.mark.parametrize("origin, destination", (("EDEB", "EGWM"), ("KFAR", "EDCC")))
def test_the_next_leg_begins_with_its_clearance(worlds, origin, destination):
    """Landed, on the stand, no new plan: a clearance asked for begins a new flight, with nothing left of the last one."""
    last = flown_until(worlds["messy"], origin, destination, "parked")
    last.engine.flight.plan = None
    known, raw = BY_IDENT[destination], last._raw()
    station = next(s for kind in ("delivery", "ground", "tower") if (s := last.db.station_of(last.destination, kind)))
    raw["com1_khz"] = station.khz
    reply = last.call(Intent("request_clearance", flight_rules="IFR", destination=origin), station, raw)
    assert reply and f"cleared to {BY_IDENT[origin].name}" in reply.text, reply and reply.text
    left = {name: value for name, value in last.engine.summary().items() if name in LEFT_OVER}
    assert left.get("assigned_runway") in (None, *(end for strip in known.strips for end in strip.ends)), left
    assert left.get("phase") == "parked" and not left.keys() - {"phase", "assigned_runway"}, f"left of the flight before: {left}"
    offered_now = {call["label"] for call in last.engine.suggestions(station, last._issue(station), raw)}
    assert "Runway vacated" not in offered_now, f"offered after the clearance for the next leg: {offered_now}"


# What the window shows of a flight that has only just been cleared has none of these but the runway.
LEFT_OVER = {
    "phase", "assigned_runway", "star", "approach", "heading", "approach_cleared", "speed_kt", "direct_to", "stand", "hold_short",
    "holding", "holding_for_traffic", "emergency", "minimum_fuel", "radio_failure", "trouble", "service",
}  # fmt: skip
# These belong to the flight just cleared.
OF_THE_NEXT = {
    "assigned_squawk", "cleared_altitude_ft", "cleared_level", "destination", "flight_rules", "next_frequency", "question", "sid",
}  # fmt: skip


# ---- a flight that goes elsewhere ------------------------------------------------------------------------------------------


class Diverted(AnyPilot):
    """On the way, the pilot asks for another airport, and flies there."""

    def __init__(self, world: World, origin: str, destination: str, to: str) -> None:
        super().__init__(world, origin, destination, questions=())
        self.to, self.checked_in = to, False

    @property
    def at(self) -> tuple[float, float]:
        return self.plane.lat, self.plane.lon

    def _next_call(self, station: Any, issue: Any, raw: dict) -> dict | None:
        flight = self.engine.flight
        there = self.db.airport(self.to) if self.to else None
        if not self.to and station.kind == "tower" and not self.checked_in and not raw["on_ground"]:
            self.checked_in = True  # also with the tower it left from, when it comes back
            return self._calls(station, issue, raw).get("Check in")
        if (
            there
            and self.stage == "en route"
            and station.key in flight.contacted
            and distance_nm(*self.at, there.lat, there.lon) > 45
        ):
            to, self.to = self.to, ""
            self.destination, self.lateral = self.db.airport(to), ("route", [])
            text = f"request diversion to {to}"
            return {"label": "Divert", "text": text, "intent": {"intent": "request_diversion", "destination": to}}
        return super()._next_call(station, issue, raw)

    def _radio(self, raw: dict) -> None:
        super()._radio(raw)
        plan = self.engine.flight.plan
        if self.to or plan is None or raw["on_ground"]:
            return
        points = routemap.route_points(self.engine, raw)
        if points and points[-1][0] not in (self.destination.ident, f"RW{self.landing_runway or self.expected_runway}"):
            self.wrong("the map leads somewhere else", f"to {points[-1][0]}, diverted to {self.destination.ident}")
        if any(point[3] == routemap.SID for point in points):
            self.wrong("the map draws a departure for a flight diverted in the air", str([point[0] for point in points]))
        shown = self.engine.summary()
        if shown.get("destination") not in (None, BY_IDENT[self.destination.ident].name):
            self.wrong("the window shows the destination left behind", str(shown["destination"]))


@pytest.mark.parametrize("to", ("XK003M", "26N", pytest.param("EGWM")))
def test_a_flight_that_diverts_is_worked_to_the_other_airport(worlds, to):
    """Another airport, or back to where it came from: worked by its controllers, and nothing left of the way before."""
    pilot = Diverted(worlds["messy"], "EGWM", "EDEB", to)
    problems, _ = pilot.run()
    assert not told(problems), told(problems)


# ---- a flight that begins on the runway ------------------------------------------------------------------------------------


def test_on_the_runway_there_is_nothing_to_push_back_from(worlds):
    """The sim starts many flights lined up. No push back and no taxi is offered or given there, and no takeoff from any
    runway but that one."""
    world, wrong = worlds["messy"], []
    for known in FIELDS:
        for strip in known.strips if known.controlled else ():
            for end, (x, course) in strip.ends.items():
                pilot = AnyPilot(world, known.ident, "EDEB" if known is not EASTBROOK else "EGWM", questions=())
                inside = 60 if course == 90 else -60
                pilot.plane.lat, pilot.plane.lon = world.moved(known.at(x + inside, strip.y))
                pilot.plane.heading, pilot.stage = course, "ready"
                for kind in ("ground", "tower"):
                    station = pilot.db.station_of(pilot.origin, kind)
                    if station is None:
                        continue
                    pilot.khz = station.khz
                    raw = pilot._raw()
                    labels = [call["label"] for call in pilot.engine.suggestions(station, pilot._issue(station), raw)]
                    wrong += [f"on {end}: '{label}' offered" for label in labels if re.search("push|taxi$", label)]
                    for name in ("request_pushback", "request_taxi"):
                        with aside(pilot.engine):
                            reply = pilot.call(Intent(name), station, raw)
                            if reply and re.search("push back approved|, taxi (?:to|via)", reply.text):
                                wrong.append(f"on {end}, {name}: {reply.text}")
                other = next(each for each in reversed(known.strips) if each is not strip) if len(known.strips) > 1 else strip
                for runway in (None, *strip.ends, *other.ends):
                    with aside(pilot.engine):
                        pilot.call(Intent("request_clearance", flight_rules="IFR"), station, raw)
                        pilot.engine.flight.pending = None
                        if runway:
                            pilot.call(Intent("request_runway", runway=runway), station, raw)
                            pilot.engine.flight.pending = None
                        heard = pilot.call(Intent("ready_for_departure"), station, raw)
                    if runway is None:
                        # A plugin that draws the user's aircraft again puts another one where the user is.
                        again = with_traffic(raw, (raw["lat"], raw["lon"], raw["elevation_m"] / 0.3048, course, True))
                        with aside(pilot.engine):
                            pilot.call(Intent("request_clearance", flight_rules="IFR"), station, again)
                            pilot.engine.flight.pending = None
                            drawn = pilot.call(Intent("ready_for_departure"), station, again)
                        if drawn != heard and (drawn is None or drawn.text != heard.text):
                            wrong.append(f"on {end}, drawn twice: {drawn and drawn.text}")
                wrong += [f"{known.name}, on {end}: {told([problem])}" for problem in pilot.problems if told([problem])]
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("ident", [known.ident for known in FIELDS if known.controlled])
def test_whoever_is_asked_on_the_ground_gives_it_or_says_who_does(worlds, ident):
    """Each of the airport's controllers, asked on the stand for what a departure needs."""
    pilot, wrong = AnyPilot(worlds["messy"], ident, "EGWM" if ident != "EGWM" else "EDEB", questions=()), []
    for radio in BY_IDENT[ident].radios:
        raw = {**pilot._raw(), "com1_khz": radio.khz}
        station = current_station(pilot.db, raw)[1]
        if not (radio.civil and radio.controls) or radio.kind == "atis" or station is None:
            continue
        for name in ("request_clearance", "request_pushback", "request_taxi", "ready_for_departure"):
            with aside(pilot.engine):
                reply = pilot.call(Intent(name), station, raw)
            if reply is None or "unable" in reply.text and not CONTACT.search(reply.text):
                wrong.append(f"{name} to {station.callsign} on {radio.khz}: {reply and reply.text}")
            if reply and f"{radio.khz / 1000:.3f}" == reply.expect.get("frequency"):
                wrong.append(f"{name} to {station.callsign}: sent to the frequency it is on: {reply.text}")
    assert not wrong + pilot.problems, "\n".join([*wrong, told(pilot.problems)])


@pytest.mark.parametrize("ident", [known.ident for known in FIELDS if known.controlled and known.radio("delivery") is None])
def test_the_runway_taxied_to_stays_when_the_clearance_comes_late(worlds, ident):
    """Taxi first, then the clearance, with the wind turned round meanwhile: another runway only where it is said that the
    runway has changed."""
    pilot = AnyPilot(worlds["messy"], ident, "EGWM" if ident != "EGWM" else "EDEB", questions=())
    ground = pilot.db.station_of(pilot.origin, "ground") or pilot.db.station_of(pilot.origin, "tower")
    raw = {**pilot._raw(), "com1_khz": ground.khz}
    pilot.call(Intent("request_taxi"), ground, raw)
    given, pilot.engine.flight.pending = pilot.engine.flight.runway, None
    turned = wind_from(pilot._issue(ground), pilot.here.strip(given).ends[given][1] + 180, 14)
    for name in ("request_clearance", "ready_for_departure"):
        with aside(pilot.engine):
            reply = pilot.call(Intent(name, flight_rules="IFR"), ground, raw, turned)
            now = pilot.engine.flight.runway
            assert now == given or "runway change" in reply.text or "taxi" in reply.text, (
                f"{given}, then without a word {now}: {reply.text}"
            )


# ---- a visual flight -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ident", ("XK003M", "26N", "EDCC"))
def test_a_visual_flight_joins_and_goes_round(worlds, ident):
    """In from twelve miles, round the circuit with a touch and go, a go-around and a landing."""
    world, known = worlds["messy"], BY_IDENT[ident]
    prefer_airports([])
    pilot = AnyPilot(world, "EGWM" if ident != "EGWM" else "EDEB", ident, questions=())
    engine = pilot.engine
    engine.set_plan(None)
    prefer_airports([ident])
    station = pilot.db.station_of(pilot.destination, "tower")
    pilot.khz, pilot.landed = station.khz, False
    pilot.destination = pilot.db.airport(ident)

    def at(x: float, y: float, height: float, heading: float = 180.0, knots: float = 95, wheels: bool = False) -> dict:
        lat, lon = world.moved(known.at(x, y))
        pilot.t += 40
        return {**pilot._raw(), "lat": lat, "lon": lon, "on_ground": int(wheels), "elevation_m": (known.elev + height) * 0.3048,
                "agl_m": height * 0.3048, "heading_true": heading, "heading_mag": heading, "groundspeed_ms": knots / 1.944, "ias_kt": knots,
                "vs_fpm": 0.0, "aircraft_type": "C172", "com1_khz": station.khz, "callsign": ""}  # fmt: skip

    def say_it(name: str, raw: dict, **more: Any) -> str:
        reply = pilot.call(Intent(name, **more), station, raw)
        engine.flight.pending = None
        return reply.text if reply else ""

    for miles in (12, 9, 7):
        for name in ("check_in", "inbound", "request_touch_and_go", "request_low_approach"):
            with aside(engine):
                text = say_it(name, at(0, miles * 1852, 1800), flight_rules="VFR")
                assert "cleared to land" not in text and "touch and go" not in text, (
                    f"{name}, {miles} miles out, not in the circuit: {text}"
                )
    say_it("inbound", at(0, 9 * 1852, 1800), flight_rules="VFR")
    runway = engine.flight.runway
    strip = known.strip(runway)
    x, course = strip.ends[runway]
    out = -1 if course == 90 else 1

    def round_again(call: str, **more: Any) -> str:
        """Downwind and final, with this call on final."""
        say_it("position_report", at(x, 1500, 1000, course + 180), position="downwind")
        for part in (0.6, 0.3):
            pilot.look(station, at(x + out * 2600 * (1 - part), 1500 * part, 700, course + 90))
            engine.flight.pending = None
        return say_it(call, at(x + out * 2400, 0, 400, course), **more)

    def land(then_off: bool) -> None:
        for along, knots in ((100, 60), (500, 55 if then_off else 20), (700, 60 if then_off else 0)):
            pilot.look(station, at(x - out * along, 0, 0, course, knots, wheels=True))
            engine.flight.pending = None
        if then_off:
            for along, height in ((1500, 200), (2500, 500)):
                pilot.look(station, at(x - out * along, 0, height, course))

    assert "cleared touch and go" in (text := round_again("request_touch_and_go", touch_and_go=True)), text
    land(then_off=True)
    assert "cleared to land" in (text := round_again("position_report", position="final")), f"after a touch and go, final: {text}"
    say_it("going_around", at(x + out * 500, 0, 200, course))
    assert "cleared touch and go" in (text := round_again("request_touch_and_go", touch_and_go=True)), text
    say_it("going_around", at(x + out * 500, 0, 200, course))
    assert "cleared to land" in (text := round_again("position_report", position="final")), f"after a go-around, final: {text}"
    land(then_off=False)
    assert not told(pilot.problems), told(pilot.problems)


# ---- who answers -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ("messy", "moved"))
def test_a_frequency_is_answered_by_who_works_it_there(worlds, name):
    """Every frequency of every airport, from beside it to far away and high above, with a flight planned from there, to
    there, or to neither."""
    world, wrong = worlds[name], []
    for known in FIELDS:
        for radio in known.radios:
            if not radio.civil or radio.kind == "atis":
                continue
            for miles, height in ((1, 0), (4, 1500), (5.5, 1500), (3, 28000), (100, 5000)):  # 5.5: nearer to a neighbour
                for planned in ([], [known.ident]):
                    prefer_airports(planned)
                    navdata.forget_stations()
                    place = known.at(0, -miles * 1852)
                    lat, lon = world.moved(place)
                    raw = {"lat": lat, "lon": lon, "on_ground": int(not height), "elevation_m": (known.elev + height) * 0.3048}
                    found = who_answers(world.db, radio.khz, {**raw, "com1_khz": radio.khz})
                    said = found.callsign if found else None
                    there = heard_on(radio.khz, place, known.elev + height)
                    at = f"{radio.khz}, {miles} NM from {known.name}, {height} ft above it, {'planned' if planned else 'not planned'}: {said}"
                    if said is not None and said not in there:
                        wrong.append(f"{at}, who is not there")
                    elif (
                        miles < 6
                        and height < 2000
                        and (said is None or not said.startswith((known.name, radio.name)) and planned)
                    ):
                        wrong.append(f"{at}, not {radio.name}")
                    elif height > 20000 and not planned and found and found.kind in ("tower", "ground", "delivery", "unicom"):
                        wrong.append(f"{at}: a tower in the cruise")
    assert not wrong, "\n".join(wrong)


def test_who_answers_does_not_change_on_the_way(worlds):
    """Two airports share three frequencies: whoever answered first answers all the way to the other, whichever is nearer."""
    world, shared = worlds["messy"], {radio.khz for radio in CROSSFIELD.radios}
    for one, other in ((EASTBROOK, CROSSFIELD), (CROSSFIELD, EASTBROOK)):
        for khz in shared - {121800}:  # ground is not heard as far as the other one
            looks = (
                lambda lat, lon, khz=khz: world.db.station(khz, lat, lon, 2300.0),
                lambda lat, lon, khz=khz: current_station(
                    world.db, {"lat": lat, "lon": lon, "on_ground": 0, "elevation_m": 700.0, "agl_m": 600.0, "com1_khz": khz}
                )[1],
            )
            for look in looks:
                prefer_airports([])
                navdata.forget_stations()
                way = [world.moved((one.lat + (other.lat - one.lat) * part / 10, one.lon)) for part in range(11)]
                heard = [look(*place).callsign for place in way]
                assert len(set(heard)) == 1 and heard[0].startswith(one.name), f"on {khz}, flying from {one.name}: {heard}"


# ---- words, kinds and threads ----------------------------------------------------------------------------------------------


def asks_for_clearance(world: World, destination: str) -> tuple[AnyPilot, str]:
    """With no plan, the destination is what was heard."""
    pilot = AnyPilot(world, "EGWM", "EDEB", questions=())
    station = pilot.db.station_of(pilot.origin, "delivery")
    pilot.engine.set_plan(None)
    reply = pilot.call(Intent("request_clearance", flight_rules="IFR", destination=destination), station, pilot._raw())
    return pilot, reply.text


@pytest.mark.parametrize("ident", [pytest.param(k.ident) for k in FIELDS if k is not WESTMOOR])
def test_a_flight_with_no_plan_is_cleared_to_any_airport(worlds, ident):
    pilot, heard = asks_for_clearance(worlds["messy"], ident)
    assert f"cleared to {BY_IDENT[ident].name}" in heard, f"asked for {ident}: {heard}"
    assert pilot.engine.flight.plan.destination == ident, "cleared there, and its controllers will not know it is coming"


@pytest.mark.parametrize("ident", [known.ident for known in FIELDS if known is not WESTMOOR and known.ident.isalpha()])
def test_a_place_said_by_its_name_is_that_airport(worlds, ident):
    pilot, heard = asks_for_clearance(worlds["messy"], BY_IDENT[ident].name)
    assert f"cleared to {BY_IDENT[ident].name}" in heard and pilot.engine.flight.plan.destination == ident, heard


@pytest.mark.parametrize(
    "words", ("um, the place we said before", "EDEB via direct {fix}", "NOCALL 12", "north of the river and then on")
)
def test_what_is_no_place_is_not_said_in_a_clearance(worlds, words):
    _, heard = asks_for_clearance(worlds["messy"], words)
    assert words.lower() not in heard.lower() and "cleared to" not in heard, heard


# Types as they are really certified and used.
KINDS = {
    "heavy": ("B77W", "B744", "A388", "A332", "MD11", "B763"),
    "jets": ("A20N", "B738", "E190", "CRJ9", "BCS3", "C56X", "F100"),
    "turboprops": ("AT76", "DH8D", "B350", "B190", "E120", "SF34", "PC12"),
    "props": ("C172", "PA28", "DA40", "SR22", "BE58", "C152"),
}


@pytest.mark.parametrize("kind", KINDS)
def test_each_kind_of_aircraft_gets_a_runway_and_a_stand_it_fits(worlds, kind):
    """From Westmoor, where a short runway lies beside two long ones and nearest to the stands."""
    needs = {"heavy": 2800, "jets": 1800}.get(kind, 0)
    for aircraft in KINDS[kind]:
        assert aircraft_category(aircraft) == kind, f"{aircraft} is taken for one of the {aircraft_category(aircraft)}"
    pilot = AnyPilot(worlds["messy"], "EGWM", "EDEB", questions=(), aircraft=KINDS[kind][0])
    problems, _ = pilot.run()
    assert not told(problems), told(problems)
    strip = BY_IDENT["EGWM"].strip(pilot.departure_runway)
    assert strip.length >= needs, f"{KINDS[kind][0]} sent to runway {pilot.departure_runway}, {strip.length} m"


@pytest.mark.parametrize("wind", ((90, 8), (270, 8), (180, 0)))
def test_the_plans_runway_is_the_one_in_use_where_the_wind_allows(worlds, wind):
    """The runway a flight plan is made for is the one given, at either end, unless the wind is behind it. A runway no
    taxiway reaches is given to nobody, and one the real A T I S tells jets to expect to jets alone."""
    world = worlds["messy"]
    course = wind[0] if wind[1] else None
    for origin, destination in (("EGWM", "EDEB"), ("KFAR", "26N"), ("EDEB", "EGWM")):
        for end, (_, towards) in (
            (e, v) for s in BY_IDENT[origin].strips if s.in_network and s.length > 2500 for e, v in s.ends.items()
        ):
            pilot = AnyPilot(world, origin, destination, questions=(), wind=wind)
            plan = replace(pilot.engine.flight.plan, departure_runway=end.zfill(2 + (not end[-1].isdigit())))
            pilot.engine.set_plan(plan)
            station, raw = pilot._first_station(), pilot._raw()
            pilot.call(Intent("request_clearance", flight_rules="IFR"), station, raw)
            given = pilot.engine.flight.runway or pilot.engine._departure_runway(pilot.origin, pilot._issue(station), raw)
            if course is None or towards == course:
                assert given == end, f"{origin}: runway {end} is planned, wind {wind}, and {given} is given"
            else:
                assert BY_IDENT[origin].strip(given).ends[given][1] == course, (
                    f"{origin}: {given}, with the wind {wind} behind it"
                )
        for engine_ident in (origin, destination):
            airport = world.db.airport(engine_ident)
            shut = {e for s in BY_IDENT[engine_ident].strips if s.in_network is None and not s.y == -500 for e in s.ends}
            assert not shut & set(pilot.engine.active_runways(airport, pilot._issue(world.db.station_of(airport, "tower"))))


@pytest.mark.parametrize("aircraft", ("A20N", "C172"))
def test_what_the_real_atis_tells_jets_is_for_jets(worlds, aircraft):
    for told_to_expect in ("09L", "09C"):
        atis.forget_runways()
        found = RealRunways(landing=("09C", "09L"), departing=("09C",), expected=told_to_expect, jets_expected=True)
        pilot = AnyPilot(worlds["messy"], "EDEB", "EGWM", questions=(), aircraft=aircraft, wind=(90, 8))
        pilot.engine.real_atis = type(
            "Known", (), {"runways": lambda self, airport, real=found: real if airport.ident == "EGWM" else None}
        )()
        pilot.engine._real_weather = True
        problems, _ = pilot.run()
        assert not told(problems), told(problems)
        if aircraft == "A20N":
            assert pilot.landing_runway == told_to_expect, (
                f"a jet told to expect {told_to_expect} was brought to {pilot.landing_runway}"
            )
        else:
            first = pilot.landing_runway if told_to_expect == "09L" else first  # noqa: F821
            assert pilot.landing_runway == first, "what jets are told to expect changed the runway of a light aircraft"


def test_showers_do_not_each_bring_a_new_letter(worlds):
    """Weather that comes and goes for an hour, by a little or a lot, with the runway staying the same: a pilot hears no
    more than one new letter each ten minutes, and what changed for good is told within half an hour."""
    airport, rng = worlds["messy"].db.airport("EGWM"), random.Random(5)
    for swing in (0.5, 3, 12):
        book, letters = AtisBook(), []
        for minute in range(60):
            wet = rng.random() < 0.5
            weather = Weather(wind_dir_true=90 + rng.uniform(-4, 4) * swing, wind_kt=12 + rng.uniform(-0.6, 0.6) * swing, rain=0.5 * wet,
                              visibility_sm=3 if wet else 10, clouds=[Cloud(0.8, 1400 if wet else 4000)], qnh_hpa=1009)  # fmt: skip
            letters.append((minute, book.current(airport, weather, 36000 + minute * 60).letter))
        changes = [b[0] for a, b in zip(letters, letters[1:], strict=False) if a[1] != b[1]]
        assert all(later - sooner >= 10 for sooner, later in zip([0, *changes], changes, strict=False)), (
            f"new letters at {changes}"
        )
        settled = Weather(wind_dir_true=130, wind_kt=22, visibility_sm=1, clouds=[Cloud(1.0, 400)], qnh_hpa=996)
        last = letters[-1][1]
        assert book.current(airport, settled, 36000 + 90 * 60).letter != last


# What the window or another thread asks of the engine waits for a call being answered. These do not: they change nothing
# and look at one thing only, or are the engine's own, called while it is already held.
WAITS = {
    "chart", "confirm_request", "handle", "on_air", "opening", "reset", "rules_taken", "say_rules", "set_plan", "standing_at",
    "suggestions", "summary", "taxi_map", "tick",
}  # fmt: skip
FREE = {
    "active_runways", "closed_runways", "expected_by_atis", "filed_callsign", "instruction_body", "network", "not_yet_said",
    "on_runway", "procedures", "real_atis_shown", "real_runways", "requested_runway", "route", "share_plan_runways", "waiting_on",
}  # fmt: skip


def test_what_the_engine_is_asked_waits_for_a_change_being_made(worlds):
    """The window asks while the radio thread is answering a call: what it reads must not be half of a change."""
    pilot = flown_until(worlds["messy"], "XK003M", "EDCC", "taxi in")
    engine = pilot.engine
    asked = {name for name in vars(type(engine)) if not name.startswith("_") and callable(getattr(engine, name))}
    assert not asked - WAITS - FREE, (
        f"new to the engine: does it wait for a change being made (WAITS), or need it not (FREE)? {asked - WAITS - FREE}"
    )
    given = {"raw": pilot._raw(), "station": pilot.station, "issue": None, "intent": Intent("radio_check"), "ident": "EDCC",
             "plan": engine.flight.plan, "rules": "IFR", "reply": Reply("")}  # fmt: skip
    late = []
    for name in sorted(WAITS & asked):
        method = getattr(engine, name)
        needed = [given[each.name] for each in inspect.signature(method).parameters.values() if each.default is each.empty]
        done = threading.Event()
        with engine.lock:
            thread = threading.Thread(
                target=lambda ask, words, end: (ask(*words), end.set()), args=(method, needed, done), daemon=True
            )
            thread.start()
            if done.wait(0.05):
                late.append(name)
        thread.join(5)
        assert done.is_set(), name
    assert not late, f"answered while another thread was changing the flight: {', '.join(late)}"


def test_the_world_has_every_kind_of_station():
    """A kind the engine knows and no made-up airport has is tried by none of these tests: give `anyworld` one."""
    assert set(navdata.STATION_WORD) == {radio.kind for known in FIELDS for radio in known.radios}


@pytest.mark.parametrize("written", ("messy", "moved"))
def test_the_airports_nearby_are_those_of_the_world(worlds, written):
    """Beside the date line too, where the next airport is at the other end of the longitudes."""
    world = worlds[written]
    for here in FIELDS:
        for east in (-0.2, 0.0, 0.2):
            place = (here.lat, here.lon + east)
            miles = {known.ident: distance_nm(*place, known.lat, known.lon) for known in FIELDS}
            wanted = [ident for ident in sorted(miles, key=miles.get) if miles[ident] < 150]
            for found in (world.db.nearest(*world.moved(place), 150, 8), world.db.with_runway(*world.moved(place), 150, 1)):
                assert [known.ident for _, known in found] == wanted, f"near {here.name}"


def test_the_index_is_read_from_any_thread(worlds):
    """The radio, the window and the voice each look things up, at the same moment."""
    db, wrong = worlds["messy"].db, []

    def read() -> None:
        try:
            for _ in range(40):
                for known in FIELDS:
                    if db.airport(known.ident).ident != known.ident or not db.nearest(known.lat, known.lon, 60, 5):
                        wrong.append(known.ident)
        except Exception as error:
            wrong.append(repr(error))

    threads = [threading.Thread(target=read) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not wrong, wrong[:3]
