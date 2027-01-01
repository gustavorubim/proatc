"""Any pilot, at any moment, in a made-up world: what must always hold.

A flight goes from stand to stand (`flights.GateToGate`), and at every new moment of it a pilot asks "what if I said this,
or that, or nothing": all of it put aside again (`anyworld.aside`), so that the flight goes on as if nothing was asked.
Whether an answer was right is judged by the world as it was written (`anyworld`), never by the engine.

To add a question: a function under `@moment("what always holds")`. It is asked at every new moment of every flight.
To add something no controller may say: a line in `AnyPilot.judge`.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

from proatc import navdata, vfr
from proatc import phraseology as say
from proatc.centers import is_centre
from proatc.engine import Reply
from proatc.flights import GateToGate
from proatc.intents import INTENTS, ITEMS, Intent
from proatc.navdata import RANGE_NM, bearing, distance_nm, prefer_airports
from proatc.radio import current_station, who_answers
from proatc.replychecks import CONTACT, DIGIT, DIGITS, RUNWAY, SQUAWK, spoken_khz
from proatc.weather import Cloud, Weather

from .anyworld import AREAS, BY_IDENT, FIELDS, Area, Field, World, aside, heard_on, way_between

LEVEL = re.compile(
    rf"\b(?:maintain|climb|descend)(?: to)?(?: altitude)? (flight level(?: {DIGIT})+|{DIGIT}(?: {DIGIT})* (?:thousand(?: {DIGIT} hundred)?|hundred))"
)
APPROACH = re.compile(  # "no" before it: said not to be there
    rf"(\bno )?\b(I L S|G L S|localiser|R NAV|V O R D M E|V O R|N D B)(?: [A-Z][a-z-]+)? approach runway ({DIGIT}(?: {DIGIT})?(?: (?:left|right|center))?)\b"
)
SUITABLE = re.compile(r"([A-Z]\w+), at your ([a-z ]+) o'clock, ([a-z ]+) miles?, longest runway ([a-z ]+) (feet|metres)")
PRESSURE = re.compile(rf"\b(?:Q N H|altimeter) ({DIGIT}(?: {DIGIT})*)")
WIND = re.compile(rf"\bwind ({DIGIT}(?: {DIGIT})+)(?: degrees| at) ({DIGIT}(?: {DIGIT})*)")
HEIGHT = rf"flight level(?: {DIGIT})+|{DIGIT}(?: {DIGIT})* (?:thousand(?: {DIGIT} hundred)?|hundred)"
LEVEL_BY = re.compile(rf"({HEIGHT})(?: feet)?, level by ([A-Z][a-z]+)")
LEFT_OF_IT = re.compile(r"([\d,]+) (feet|metres) available")
TRAFFIC = re.compile(r"traffic, ([a-z ]+) o'clock, ([a-z ]+) miles?, ([a-z ]+), ([a-z ]+)")
SILENT = {"other", "traffic_call"}  # speech nothing was made of, and a call to nobody: left to the language model
MOMENTS: dict[str, Callable] = {}
# Faults of the engine found here and not mended yet: what is wrong, and how it comes to it.
KNOWN: dict[str, str] = {}


HOURS = {"nine": 9, "ten": 10, "eleven": 11, "twelve": 12}  # as the hour of a clock is said


def number(words: str) -> int:
    return HOURS.get(words) or int("".join(DIGITS[word] for word in words.split()))


def feet_said(words: str, plain: bool = False) -> int:
    """'one two thousand five hundred', or '1,470'."""
    if plain:
        return int(words.replace(",", ""))
    thousands, _, rest = words.rpartition(" thousand")
    hundreds = rest.replace(" hundred", "").strip()
    return (number(thousands) if thousands else 0) * 1000 + (number(hundreds) if hundreds else 0) * 100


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
        self.engine.set_plan(replace(self.engine.flight.plan, route=way_between(origin, destination)))
        self.world = world
        self.speeds: set[str] = set()  # as said, each with its readback listened for
        self.questions = {what: MOMENTS[what] for what in (MOMENTS if questions is None else questions)}
        self.asked_at: set[tuple] = set()
        self.answers: list[str] = []  # every word heard, for comparing two worlds
        self.asking = ""
        self.expected = ""  # the landing runway, as last said

    def _filed_route(self) -> list[tuple[float, float]]:
        """The departure, then the waypoints of the plan, whether or not an arrival is filed."""
        points = super()._filed_route()
        for point in ((lat, lon) for _, lat, lon in self.engine.route()):
            if all(distance_nm(*point, *other) > 1 for other in points):
                points.insert(-1, point)
        return points

    # ---- asking ----

    def amiss(self, what: str, words: str) -> None:
        self.problem(what, f"{self.asking}: {words}" if self.asking else words)

    def call(self, intent: Intent | dict, station: Any, raw: dict, issue: Any = None) -> Reply | None:
        intent = Intent.from_dict(intent) if isinstance(intent, dict) else intent
        issue = issue or self._issue(station)
        return self.listen(intent.intent, station, raw, self.engine.handle(intent, station, issue, raw, 0.0), issue)

    def look(self, station: Any, raw: dict, issue: Any = None) -> Reply | None:
        issue = issue or self._issue(station)
        return self.listen("", station, raw, self.engine.tick(station, issue, raw), issue)

    def listen(self, asked: str, station: Any, raw: dict, reply: Reply | None, issue: Any) -> Reply | None:
        self.answers.append(f"{self.stage}/{self.asking}/{asked}: {reply.text or reply.note if reply else None}")
        if reply is not None and reply.text:
            for what, how in (*self.judge(station, raw, reply), *self.facts(station, raw, reply, issue)):
                self.amiss(what, f"{station.callsign} ({asked or 'unasked'}): {how}: {reply.text}")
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
            elif not any(
                name.startswith(each) and (controls or isinstance(whose, Field) and not whose.controlled)
                for each, (whose, controls) in there.items()
            ):
                yield "sent to a controller who is not there", f"{name} on {khz}, where {', '.join(there) or 'nobody'} answers"
            elif (found := who_answers(self.db, khz, {**raw, "com1_khz": khz})) is not None and not name.startswith(
                found.callsign
            ):
                same = found.airport is not None and owner is not None and found.airport.ident == owner.ident
                kind = (
                    "to another controller on the same frequency, and the first one" if same else "to one controller, and another"
                )
                passed_on = re.search(rf"{re.escape(name)} {re.escape(words)} for ", text) and not same
                what = ", for a call that is that one's" if passed_on else ""
                yield f"sent {kind} answers there{what}", f"{name} on {khz}, where {found.callsign} answers"
            shared = (
                [radio for radio in owner.radios if radio.works and radio.khz == khz and name.startswith(radio.name)]
                if owner
                else []
            )
            if shared:
                off = bearing(owner.lat, owner.lon, *place)
                first, last = shared[0].works
                if (off - first) % 360 > (last + 1 - first) % 360 + 3 and (first - off) % 360 > 3:
                    yield "sent to the controller of the other side", f"{name} on {khz}, {off:.0f} degrees from {owner.name}"
            if not 118000 <= khz <= 136990:
                yield "sent to a frequency a civil radio does not have", str(khz)
        if station.airport is None:
            return
        known = BY_IDENT[station.airport.ident]
        if not is_centre(station) and not any(r.controls and station.callsign.startswith(r.name) for r in known.radios):
            if re.search(r"(?<!not )\b(cleared|approved|line up|hold short|unable(?!, no information))\b", text):
                yield "a clearance from one who gives none", text
        runways = {say.runway(end): end for strip in (*known.across, *reversed(known.strips)) for end in strip.ends}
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
            if re.search(r"\bcleared to \w+.* squawk", text) and "altitude" not in reply.expect:
                yield "cleared with no altitude", text
            waits = (
                flight.plan is not None and flight.squawk is None and flight.said_rules != "VFR" and not flight.has_been_airborne
            )
            stand = min(math.dist(known.xy(place), (s.x, s.y)) for s in known.stands) if known.stands else 999
            elsewhere = known.radio("delivery") is not None and station.kind != "delivery"
            if (
                waits
                and elsewhere
                and stand < 45
                and re.search(r"push back .*approved|\btaxi (to|via)\b", text)
                and "contact" not in text
            ):
                yield "on its way before it is cleared", text
            if (
                re.search(r"cleared to \w+.* squawk", text)
                and flight.runway in known.departures.values()
                and not (flight.sid or self.landed)
                and flight.plan is not None
                and flight.plan.route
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
                parked = [stand for stand in known.stands if math.dist((x, y), (stand.x, stand.y)) < 45]
                if parked and not (flight.taxi_goal and known.at_the_runway(parked[0])):  # there it is ready where it stood
                    when = ", after landing" if self.landed else ", its taxi given" if self.stage == "taxi out" else ""
                    yield f"cleared for takeoff on the stand{when}", f"{named[-1]}, at {x:.0f}, {y:.0f}"
                if on is not None and named[-1] not in on.ends and on.name not in self.crossing_cleared:
                    when = ", its taxi given" if flight.taxi_goal else ""
                    yield (
                        f"cleared for takeoff from another runway than the one it is on{when}",
                        f"on {on.name}, from {named[-1]}",
                    )
                over = {*self.crossing_cleared, known.strip(named[-1]).name}
                left = [strip.name for strip in known.crossed(self.way(raw)) if strip.name not in over]
                own = known.strip(named[-1])  # the runway it goes from can lie across the way to its own threshold
                left += [own.name] if known.goes_across(own, self.way(raw)) else []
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
                last = [
                    s for s in (*known.strips, *known.across) if abs(s.off(*known.xy(points[-1]))[1]) < 1
                ]  # comes to it, not over it
                crossed = {
                    s.name for s in known.crossed([place, *points]) if goal not in s.ends and s is not on and s not in last
                }
                crossed |= {
                    s.name for s in known.strips if goal in s.ends and s is not on and known.goes_across(s, [place, *points])
                }
                if goal and "expect back" in text and on is None and known.comes_to_the_start(place, goal):
                    yield "told to backtrack where a taxiway leads to the start of the runway", goal
                told_of = {known.strip(each.split("/")[0]).name for each in flight.crossings}
                if crossed - told_of - self.crossing_cleared:
                    yield "a taxi route over a runway that is not named", ", ".join(crossed - told_of)
                stops = {known.strip(end).name for words in re.findall(rf"hold short {RUNWAY.pattern}", text) for end in runways.values()
                         if say.runway(end) == words}  # fmt: skip
                stops -= {
                    s.name for s in known.strips if abs(s.off(*known.xy(place))[1]) < 30 and s is not on
                }  # rolled past its end
                if stops - crossed:
                    yield (
                        "told to hold short of a runway that is not on the way",
                        f"{', '.join(stops - crossed)}, from {[round(c) for c in known.xy(place)]}",
                    )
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
            size = {"C172": "props", "AT76": "turboprops", "B77W": "heavy"}.get(self.aircraft, "jets")
            light = size in ("props", "turboprops")
            fits = [s for s in known.stands if size in s.takes.split("|") and known.served(s)]
            fits = [
                s for s in fits if s.use == ("general_aviation" if light else "airline") and (light or s.kind == "gate")
            ] or fits
            if stand and stand not in fits and self.landed:
                yield "sent to a stand that is not for this aircraft", f"{stand.name}: {stand.kind}, {stand.takes}, {stand.use}"
        elif "cleared to land" in text and named:
            strip = known.strip(named[-1])
            x, course = strip.ends[named[-1]]
            miles = math.dist(known.xy(place), (x, strip.y)) / 1852
            if miles > 10.5 and not self.landing_cleared and not self.engine.flight.emergency:
                yield "cleared to land from far away", f"{miles:.0f} miles from {named[-1]}"

    def facts(self, station: Any, raw: dict, reply: Reply, issue: Any) -> Iterator[tuple[str, str]]:
        """What is said of the world is so: the weather, the approaches there are, the way over the taxiways."""
        text, place = reply.text, self.place(raw)
        self.published(text)
        there = station.airport or self.engine._destination_airport(
            self.engine.flight.plan.destination if self.engine.flight.plan else None
        )
        known = BY_IDENT[there.ident] if there else None
        if known:
            for refused, name, words in APPROACH.findall(text):
                end = next((end for strip in reversed(known.strips) for end in strip.ends if say.runway(end) == words), None)
                published = (name, end) in known.approaches
                if bool(refused) == published:
                    yield (
                        "an approach there is not" if not published else "an approach there is, said not to be",
                        f"{name} to {end} at {known.name}",
                    )
        for name, hour, miles, length, unit in SUITABLE.findall(text):
            field = next((each for each in FIELDS if each.name == name), None)
            if field is None:
                yield "an airport there is not", name
                continue
            away = distance_nm(*place, field.lat, field.lon)
            clock = ((bearing(*place, field.lat, field.lon) - raw["heading_true"]) % 360) / 30 or 12
            longest = max(strip.length for strip in field.strips) / (0.3048 if unit == "feet" else 1)
            if min(abs(number(hour) - clock), 12 - abs(number(hour) - clock)) > 0.6:
                yield "an airport is not where it is said to be", f"{name} at {clock:.1f} o'clock"
            if abs(number(miles) - away) > 1:
                yield "an airport is not where it is said to be", f"{name} is {away:.1f} miles away"
            if not longest - 101 <= feet_said(length) <= longest + 1:
                yield "a runway is not as long as it is said to be", f"{longest:.0f} {unit} at {name}"
        if station.airport is None or issue is None:
            return
        american, weather = known.country.startswith("USA"), issue.weather
        pressure = PRESSURE.search(text)
        if pressure:
            wanted = weather.qnh_hpa * 2.953 if american else weather.qnh_hpa
            if abs(number(pressure[1]) - wanted) >= 1:
                yield "a pressure that is not the airport's", f"{wanted:.1f}"
        self.others(known, raw, text)
        wind = WIND.search(text)
        if wind and (
            abs((number(wind[1]) - weather.wind_dir_true + 180) % 360 - 180) > 5 or abs(number(wind[2]) - weather.wind_kt) > 0.5
        ):
            yield "a wind that is not the airport's", f"{weather.wind_dir_true} at {weather.wind_kt}"
        if "wind calm" in text and weather.wind_kt >= 1:
            yield "a wind that is not the airport's", f"{weather.wind_dir_true} at {weather.wind_kt}"
        runways = {say.runway(end): end for strip in reversed(known.strips) for end in strip.ends}
        cleared = re.search(rf"{RUNWAY.pattern}[^,]*, cleared (for takeoff|to land|touch and go)", text)
        if cleared and cleared[1] in runways:
            course = known.strip(runways[cleared[1]]).ends[runways[cleared[1]]][1]
            behind = -weather.wind_kt * math.cos(math.radians(weather.wind_dir_true - course))
            on = known.on(place) if raw["on_ground"] else None
            began = on is not None and runways[cleared[1]] in on.ends and not self.engine.flight.taxi_goal
            if behind > (7.5 if cleared[2] != "for takeoff" else 5.5) and not self.landing_cleared and not began:
                yield f"cleared {cleared[2]} with the wind behind it", f"{behind:.0f} knots"
        flight = self.engine.flight
        if (
            re.search(r"\btaxi\b", text)
            and "contact" not in text
            and " via " not in text
            and raw["on_ground"]
            and flight.taxi_goal
            and flight.taxi_goal[0] == "runway"
        ):
            strip = known.strip(flight.taxi_goal[1])
            nodes = {node for node, at in known.nodes.items() if known.on(known.at(*at)) is strip}
            here = [node for node, at in known.nodes.items() if math.dist(at, known.xy(place)) < 250]
            if strip.in_network and nodes & known._joined(set(here)) and not nodes & set(here):
                yield "sent to a runway, and not told the way there is", flight.taxi_goal[1]
        via = re.search(r"\btaxi\b[^,]* via (.+)", text)
        if via and raw["on_ground"] and flight.taxi_goal and "contact" not in text:
            called = {say.taxiway(name) for _, _, name in known.ways if name}
            names = list(itertools.takewhile(called.__contains__, re.split(r", | and ", via[1])))
            if flight.taxi_goal[0] == "runway":
                strip = known.strip(flight.taxi_goal[1])
                ends = {node for node, at in known.nodes.items() if known.on(known.at(*at)) is strip}
            else:
                stand = known.xy(self.world.back(flight.taxi_goal[1:3]))
                ends = {node for node, at in known.nodes.items() if math.dist(at, stand) < 160}
            reached = known.led_to(place, names)
            if not reached & ends:
                yield (
                    "a taxi route that does not lead there",
                    f"via {names} from {[round(c) for c in known.xy(place)]} comes to {sorted(reached)}",
                )
            left = LEFT_OF_IT.search(text)
            if left and flight.taxi_goal[0] == "runway":
                x, course = strip.ends[flight.taxi_goal[1]]
                shown = feet_said(left[1], plain=True) * (0.3048 if left[2] == "feet" else 1)
                lengths = [strip.length - abs(known.nodes[node][0] - x) for node in reached & ends]
                if not any(abs(shown - length) < 40 for length in lengths):
                    yield "less or more runway left than is said", f"{left[0]}: {[round(length) for length in lengths]}"

    def published(self, text: str) -> None:
        """A level to reach by a waypoint of the arrival is the one the chart has there."""
        for said, fix in LEVEL_BY.findall(text):
            level = number(said.removeprefix("flight level ")) * 100 if "level" in said else feet_said(said)
            rows = [row.split(",") for row in BY_IDENT[self.destination.ident].procedures if row.startswith("STAR")]
            chart = {
                int(at[2:]) * 100 if at.startswith("FL") else int(at)
                for row in rows
                if row[4] == fix.upper()
                if (at := row[23].strip())
            }
            if level not in chart:
                self.amiss("another level at a waypoint than the chart has", f"{level} at {fix}, {chart or 'none'}: {text}")

    def others(self, known: Field, raw: dict, text: str) -> None:
        """An aircraft said to be on final is there, and it is said as it is spoken."""
        for article, miles in re.findall(r"\b(an?) ([a-z ]+?) mile final", text):
            if (article == "an") != miles.startswith(("eight", "eleven")):
                self.amiss("not as it is spoken", text)
            east = [
                known.xy(self.world.back(at)) for at in zip(raw.get("tcas_lat", ())[1:], raw.get("tcas_lon", ())[1:], strict=True)
            ]
            away = [
                abs(x - strip.ends[end][0]) / 1852
                for x, y in east
                for strip in known.strips
                for end in strip.ends
                if abs(y - strip.y) < 900
            ]
            if raw.get("tcas_lat") and not any(
                abs(number(miles.replace("half", "").strip() or "one") - each) <= 1 for each in away
            ):
                self.amiss("an aircraft is not where it is said to be", f"{[round(each, 1) for each in away]} miles out: {text}")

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
        self.listen("in flight", station, raw, reply, issue)
        for how, words in re.findall(rf"\b(expect|cleared)\b[^,]*? {RUNWAY.pattern}", reply.text) if not raw["on_ground"] else ():
            if (
                self.expected
                and words != self.expected
                and not re.search("change|unable|roger, expect", reply.text)
                and not station.kind == "tower"
            ):
                self.amiss("another runway than the one it was told to expect", f"{self.expected}, then {how}: {reply.text}")
            self.expected = words
        super()._heard(station, issue, raw, reply)
        self.on_the_window(reply.text)

    def on_the_window(self, text: str) -> None:
        """The window shows what was said on the radio."""
        now = self.engine.summary()
        if new := now.keys() - LEFT_OVER - OF_THE_NEXT:
            self.amiss("new in the window: is it forgotten with the flight (LEFT_OVER) or not (OF_THE_NEXT)?", ", ".join(new))
        for code in SQUAWK.findall(text):
            if say.digits(now.get("assigned_squawk", "")) != code.strip():
                self.amiss("the window shows another code than the one said", f"{now.get('assigned_squawk')}: {text}")
        said, level = LEVEL.findall(text), now.get("cleared_level", "")
        words = (
            f"flight level {say.digits(level)}" if level.startswith("FL") else say.altitude(int(re.sub(r"\D", "", level) or 0))
        )
        if said and level and said[-1].strip() != words:
            self.amiss("the window shows another level than the one said", f"{level}: {text}")

    def put(self, what: str, question: Callable, *given: Any) -> None:
        t, self.asking = self.t, what
        with aside(self.engine):
            question(self, *given)
        self.t, self.asking = t, ""


# What the window shows of a flight that has only just been cleared has none of these but the runway.
LEFT_OVER = {
    "phase", "assigned_runway", "star", "approach", "heading", "approach_cleared", "speed_kt", "direct_to", "stand", "hold_short",
    "holding", "holding_for_traffic", "emergency", "minimum_fuel", "radio_failure", "trouble", "service",
}  # fmt: skip
# These belong to the flight just cleared.
OF_THE_NEXT = {
    "assigned_squawk", "cleared_altitude_ft", "cleared_level", "destination", "flight_rules", "next_frequency", "question", "sid",
}  # fmt: skip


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
                pilot.amiss("a call the window offers is not answered", f"'{call['label']}' to {station.callsign}")
            elif not call["intent"]["intent"].startswith(("request", "cancel")) and re.search(NOT_BELIEVED, reply.text):
                pilot.amiss("a report the window offers is not believed", f"'{call['label']}': {reply.text}")
            elif call["label"] == "Request hold" and "unable to hold" in reply.text:
                pilot.amiss("a hold is offered where there is none", reply.text)


NOT_BELIEVED = r"\bunable\b|\bnot yet\b|\balready\b|\bnegative\b"  # a request may be refused, a report offered is true
# What a pilot can ask for on every leg of an instrument flight is on the window at each of them.
ALWAYS_OFFERED = {"cancel_ifr", "radio_check"}


@moment("what can be asked at any time is offered at any time")
def always_offered(pilot: AnyPilot, station: Any, raw: dict) -> None:
    offered = {call["intent"]["intent"] for call in pilot.engine.suggestions(station, pilot._issue(station), raw)}
    if not raw["on_ground"] and ALWAYS_OFFERED - offered:
        pilot.amiss(
            "a call that can always be made is not offered", f"{', '.join(ALWAYS_OFFERED - offered)} to {station.callsign}"
        )


@moment("whatever a pilot says is answered")
def anything(pilot: AnyPilot, station: Any, raw: dict) -> None:
    for name in INTENTS:
        with aside(pilot.engine):
            reply = pilot.call(Intent(name), station, raw)
            if name not in SILENT and (reply is None or not (reply.text or reply.note)):
                pilot.amiss("a call is not answered, and nothing says why", f"{name} to {station.callsign}")


@moment("the same question gets the same answer")
def asked_twice(pilot: AnyPilot, station: Any, raw: dict) -> None:
    for item in ITEMS:
        with aside(pilot.engine):
            answers = [pilot.call(Intent("request_information", item=item), station, raw) for _ in range(3)]
            first, second, third = (each.text.replace(f"{station.callsign}, ", "", 1) if each else "" for each in answers)
            if second != third or first != second:
                pilot.amiss("the same question gets another answer", f"{item}: '{first}', then '{second}', then '{third}'")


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
                    pilot.amiss("nobody answers where somebody is", f"{khz}: {name}")
            continue
        if found.callsign not in there:
            pilot.amiss("somebody answers who is not there", f"{khz}: {found.callsign}, not {', '.join(there) or 'nobody'}")
            continue
        whose = there[found.callsign][0]
        near = [each for each, _ in there.values() if isinstance(each, Field) and distance_nm(*place, each.lat, each.lon) < 9]
        low = feet < 2500  # above that a radar controller's range, further than a tower's, can decide
        if low and isinstance(whose, Field) and whose.ident not in mine and any(each.ident in mine for each in near):
            pilot.amiss("another airport answers in place of the flight's own", f"{khz}: {found.callsign}")
        radar = found.kind in ("approach", "departure") and "Tower" not in found.callsign  # an approach may be called that too
        if ground and radar and any("Tower" in name for name in there):
            pilot.amiss("a radar controller answers an aircraft on the ground for the tower", f"{khz}: {found.callsign}")
        if isinstance(whose, Field) and found.kind in ("tower", "ground", "delivery") and feet > 20000:
            pilot.amiss("a tower answers in the cruise", f"{khz}: {found.callsign} at {feet:,.0f} ft")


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
                        pilot.amiss(
                            "another airport's controller works the flight", f"{other.callsign}, at {here.name}: {reply.text}"
                        )
                    if reply and here.controlled and not CONTACT.search(reply.text):
                        pilot.amiss("another airport's controller does not say who to call", f"{other.callsign}: {reply.text}")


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
                pilot.amiss("cleared for takeoff with the wind behind it", f"runway {runway}: {reply.text}")
            sid, now = pilot.engine.flight.sid, pilot.engine.flight.runway
            if reply and now != runway and sid and pilot.here.departures.get(sid) not in (None, now):
                pilot.amiss("the runway is changed and the departure is not", f"{sid} from {now}: {reply.text}")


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
                pilot.amiss("an emergency cancelled is still one", str(now["emergency"]))
            if now.get("assigned_squawk") != code:
                pilot.amiss("the code from before is not given back", f"{code} before, {now.get('assigned_squawk')} after")
            if code and name == "mayday" and say.digits(code) not in (reply.text if reply else ""):
                pilot.amiss("the code to go back to is not said", reply.text if reply else "nothing said")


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
            pilot.amiss("told of a new A T I S when it is about to land or take off", reply.text)
        if not raw["on_ground"] and station.kind != "tower" and pilot.stage in ("departure", "en route"):
            pilot.amiss("told of a new A T I S of the airport it has left", reply.text)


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
                pilot.amiss(f"a flight on its way out is worked as one coming in{how}", f"{name}: {reply.text}")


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


# What a controller asks for again when it is not read back. (A pressure and a speed are let go.)
MUST_BE_SAID = {"runway", "squawk", "frequency", "altitude", "heading", "hold_short", "crossing"}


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
                pilot.amiss("a wrong readback is not corrected", f"{key}: {wrong} for {reply.expect}: {reply.text}")
    with aside(engine):
        answer = pilot.call(right, station, raw)
        if answer is None or answer.correction or engine.flight.pending is not None:
            pilot.amiss("a right readback is not taken", f"{right}: {answer and answer.text}")
        said = f"{reply.text} {answer.text if answer else ''}"
        contact = [spoken_khz(words) for _, words in CONTACT.findall(said)]
        shown = round(float(engine.summary().get("next_frequency", 0)) * 1000)
        if contact and contact[-1] != raw["com1_khz"] and abs(shown - contact[-1]) > 6:
            pilot.amiss("the frequency said is not the one offered to tune", f"{shown} shown: {said}")
    for key in reply.expect.keys() & MUST_BE_SAID:
        with aside(engine):
            left = {
                name: value for name, value in right.items() if name != ("runway" if key in ("hold_short", "crossing") else key)
            }
            answer = pilot.call(left, station, raw)
            if answer is None or not answer.correction:
                pilot.amiss("what was left out of a readback is not asked for", f"{key}: {left}: {reply.text}")
    others = {khz for known in FIELDS for khz in [radio.khz for radio in known.radios if radio.civil]} | {
        k for a in AREAS for k in a.khz
    }
    for khz in sorted(others - {raw["com1_khz"]}):
        there = {**raw, "com1_khz": khz}
        other = who_answers(pilot.db, khz, there)
        if other is not None and vfr.service(other) is None and other.key != station.key:
            with aside(engine):
                answer = pilot.call(right, other, there)
                if engine.flight.pending is None and f"{khz / 1000:.3f}" != reply.expect.get("frequency"):
                    pilot.amiss("read back to somebody else, and taken", f"{other.callsign}: {reply.text}")
            break
    with aside(engine):
        t, given = pilot.t, engine.summary()
        answer = pilot.call(Intent("unable"), station, raw)
        here = reply.expect.get("frequency") == f"{raw['com1_khz'] / 1000:.3f}"  # sent to another controller on the same one
        if answer is None or not answer.text or "say again" in answer.text and not here:
            pilot.amiss("a pilot who is unable is not heard", f"{reply.text}: {answer and answer.text}")
        now = engine.summary()
        for key, shown in (("frequency", "next_frequency"), ("heading", "heading"), ("crossing", "hold_short")):
            of_two = key == "heading" and "altitude" in reply.expect  # which of the two it cannot do was not said
            if (
                key in reply.expect
                and not (key == "frequency" and raw["on_ground"])
                and not of_two
                and (now.get(shown) == given.get(shown))
            ):
                pilot.amiss("what the pilot is unable to do still stands", f"{shown} {now.get(shown)}: {reply.text}")
        engine.flight.pending = None
        for _ in range(4):
            pilot.t += 5
            again = pilot.look(station, raw)
            if (
                again is not None
                and again.text
                and engine.instruction_body(again.text, station.callsign) == engine.instruction_body(reply.text, station.callsign)
            ):
                pilot.amiss(
                    f"what the pilot is unable to do is told again: {', '.join(reply.expect)}",
                    f"{answer and answer.text}, then {again.text}",
                )
        pilot.t = t
    with aside(engine):
        t = pilot.t
        for later in (5, 14) if set(reply.expect) == {"speed"} else (5, 15, 28):
            pilot.t = t + later
            another = pilot.look(station, raw)
            if another is not None and another.expect and another.expect != reply.expect:
                pilot.amiss(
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
                    pilot.amiss("a question the window has no answer to", f"{how}: {heard.text}")
                for call in answers if not any(call.get("needs") for call in answers) else ():
                    with aside(pilot.engine):
                        reply = pilot.call(call["intent"], station, there)
                        if reply is None or not reply.text:
                            pilot.amiss(
                                "a question answered as offered, and nothing said to it", f"{heard.text} '{call['text']}'"
                            )
                        elif reply.text == heard.text:
                            pilot.amiss("a question answered as offered, and asked again", f"{heard.text} '{call['text']}'")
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


def beside_the_runway(pilot: AnyPilot, known: Field, end: str) -> list[tuple[float, float, float, float, bool]]:
    """Waiting to go onto the runway, all along it."""
    strip = known.strip(end)
    return [
        (*pilot.world.moved(known.at(strip.x + part * strip.length, strip.y + side * 62)), known.elev, 180.0 if side > 0 else 0.0, True)
        for part in (-0.49, -0.2, 0.0, 0.3, 0.49) for side in (1, -1)
    ]  # fmt: skip


@moment("a runway in use by another is not given, and one that is not is")
def traffic_on_departure(pilot: AnyPilot, station: Any, raw: dict) -> None:
    runway, known = pilot.engine.flight.runway, pilot.here
    if pilot.stage != "ready" or station.kind != "tower" or runway is None:
        return
    ready = Intent("ready_for_departure")
    with aside(pilot.engine):
        alone = pilot.call(ready, station, raw)
    if alone is not None and re.search("backtrack|back-taxi", alone.text):
        for miles in (2.0, 5.0, 8.0, 14.0):  # it takes minutes: what is far out is in the way too
            with aside(pilot.engine):
                reply = pilot.call(ready, station, with_traffic(raw, on_final(pilot, known, runway, miles)))
                held = reply is None or "backtrack runway" not in reply.text and "back-taxi" not in reply.text
                if held != (miles < 10):
                    pilot.amiss(
                        "a backtrack in front of another aircraft" if miles < 10 else "held for traffic far away",
                        f"{miles}: {reply and reply.text}",
                    )
    if alone is None or "cleared for takeoff" not in alone.text:
        return
    with aside(pilot.engine):
        pilot.call(ready, station, raw)
        for pending in (True, False):  # before the clearance is read back, and after
            with aside(pilot.engine):
                if not pending:
                    pilot.engine.flight.pending = None
                pilot.t += 6
                reply = pilot.look(station, with_traffic(raw, on_final(pilot, known, runway, -0.4)))
                if reply is None or "cancel" not in reply.text:
                    pilot.amiss("a runway taken after the takeoff clearance", f"{reply.text if reply else 'nothing said'}")
                pilot.t -= 6
    for where in (-0.4, 2.0):
        with aside(pilot.engine):
            busy = with_traffic(raw, on_final(pilot, known, runway, where))
            reply = pilot.call(ready, station, busy)
            if reply is None or "cleared for takeoff" in reply.text:
                pilot.amiss("cleared for takeoff in front of another aircraft", f"{where} miles from {runway}")
                continue
            offered_now = [call["label"] for call in pilot.engine.suggestions(station, pilot._issue(station), busy)]
            if "Ready for departure" in offered_now:
                pilot.amiss("offered to say what is waited on", f"held for traffic, and offered: {', '.join(offered_now)}")
            pilot.engine.flight.pending = None
            unasked = ""
            for _ in range(12):
                pilot.t += 5
                again = pilot.look(station, raw)
                unasked += again.text if again else ""
            if "cleared for takeoff" not in unasked:
                pilot.amiss("held for traffic that has gone, and never cleared", unasked)
            pilot.t -= 60
    own = (raw["lat"], raw["lon"], raw["elevation_m"] / 0.3048, raw["heading_true"])
    beside = [end for strip in known.strips for end, (_, course) in strip.ends.items()
              if strip is not known.strip(runway) and course == known.strip(runway).ends[runway][1] and strip.surface == 1]  # fmt: skip
    harmless = {
        f"on final for {end}": [on_final(pilot, known, end, 2.0)] for end in beside if known.strip(end).length > 1500
    } | {
        "at the stands": [(*pilot.world.moved(known.at(s.x, s.y)), known.elev, 0.0, wheels) for s in known.stands for wheels in (True, False)],
        "on the ground under the final": [(*on_final(pilot, known, runway, 2.0)[:2], known.elev, course, False) for course in (90.0, 270.0)],
        "holding short of it": beside_the_runway(pilot, known, runway),
        "where the user is": [(*own, True), (*own, False)],
    }  # fmt: skip
    for what, others in harmless.items():
        with aside(pilot.engine):
            reply = pilot.call(ready, station, with_traffic(raw, *others))
            if reply is None or reply.text != alone.text:
                pilot.amiss("held for an aircraft that is in nobody's way", f"one {what}: {reply and reply.text}")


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
            waiting = with_traffic(at(miles), *beside_the_runway(pilot, known, runway))
            reply = pilot.look(station, waiting)
            if reply is not None and re.search("go around|cancel", reply.text):
                pilot.amiss("sent around with nothing on the runway", reply.text)
        pilot.t += 20
        reply = pilot.look(station, at(1.6, busy=True))
        if reply is None or "go around" not in reply.text:
            pilot.amiss(
                "a runway taken after the landing clearance",
                f"go-around {go_around + 1}: {reply.text if reply else 'nothing said'}",
            )
            return
        pilot.engine.flight.pending = None
        for miles in (9.0, 7.0, 5.0):
            pilot.t += 60
            reply = pilot.look(station, at(miles))
            if reply is not None and "cleared to land" in reply.text:
                pilot.amiss("cleared to land again without asking, after a go-around", reply.text)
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
                pilot.amiss("cleared to land while going around", reply.text)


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
                pilot.amiss(
                    "an instruction talked over is lost",
                    f"{name} over '{given.text}': '{first and first.text}', then {[each.text for each in unasked]}",
                )


# ---- asking twice, taking back, saying it wrong --------------------------------------------------------------------------

MORE_EACH_TIME = ("request_climb", "request_descent", "check_in", "request_direct")  # "request higher" twice is higher twice
REFUSED = r"\bunable\b|\bnot yet\b|\bsay again\b|\bcannot\b"


def offers(pilot: AnyPilot, station: Any, raw: dict) -> Iterator[tuple[str, dict]]:
    """What the window offers now, with a value put where one has to be typed in."""
    for call in pilot.engine.suggestions(station, pilot._issue(station), raw):
        intent = dict(call["intent"])
        if call.get("needs"):
            intent[call["needs"]] = {"destination": "EGWM", "fix": "MIDDL", "route": "MIDDL EASTX"}[call["needs"]]
        yield call["label"], intent


def differ(before: dict, now: dict, but: tuple[str, ...] = ()) -> dict:
    """What the window shows otherwise. A call on a frequency always settles the question there and the hand-off to it."""
    keys = (before.keys() | now.keys()) - {"question", "next_frequency", *but}
    return {key: (before.get(key), now.get(key)) for key in keys if before.get(key) != now.get(key)}


def words_of(reply: Reply | None, station: Any) -> str:
    """The reply without the name a station says on the first call only."""
    return (reply.text or reply.note).replace(f", {station.callsign}, ", ", ", 1) if reply else "nothing"


@moment("a call made again changes nothing")
def asked_again(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """The controller did not seem to hear, and the pilot says it again; and asks what was said."""
    engine = pilot.engine
    for label, intent in offers(pilot, station, raw):
        with aside(engine):
            first, shown = pilot.call(intent, station, raw), engine.summary()
            if first is None or not first.text or first.correction:
                continue
            with aside(engine):
                again = pilot.call(Intent("say_again"), station, raw)
                if again is None or words_of(again, station) != words_of(first, station) or again.expect != first.expect:
                    pilot.amiss(
                        "asked to say it again, and something else is said",
                        f"'{label}': {first.text} THEN {again and again.text}",
                    )
            second, now = pilot.call(intent, station, raw), engine.summary()
            if (
                intent["intent"] not in MORE_EACH_TIME
                and re.search(REFUSED, words_of(second, station))
                and not re.search(REFUSED, first.text)
            ):
                pilot.amiss(
                    f"granted, and refused when it is asked again: {intent['intent']}", f"{first.text} THEN {second.text}"
                )
            next_one = "cross runway" in first.text  # said at the next runway
            if intent["intent"] == "ready_for_departure" and " taxi to holding point " in first.text:
                x, y = pilot.here.xy((raw["lat"], raw["lon"]))
                near = [stand for stand in pilot.here.stands if math.dist((x, y), (stand.x, stand.y)) < 45]
                next_one = bool(near) and pilot.here.at_the_runway(near[0])  # the taxi there is no way at all: then it goes
            if changed := differ(shown, now) if intent["intent"] not in MORE_EACH_TIME and not next_one else {}:
                pilot.amiss(
                    "the same call made twice changes the flight",
                    f"'{label}' {changed}: {first.text} THEN {words_of(second, station)}",
                )


@moment("what is refused changes nothing")
def refused(pilot: AnyPilot, station: Any, raw: dict) -> None:
    if station.key not in pilot.engine.flight.contacted:
        return  # the first call sets up the arrival, whatever it asks for
    for name in INTENTS:
        with aside(pilot.engine):
            before = pilot.engine.summary()
            reply = pilot.call(Intent(name), station, raw)
            now = pilot.engine.summary()
            if reply is None or not (reply.text and re.search(REFUSED, reply.text) or not reply.text and reply.note):
                continue
            if changed := differ(before, now):
                pilot.amiss("refused, and changed all the same", f"{name}: {changed}: {reply.text or reply.note}")


ENDED_BY = {
    "mayday": "cancel_emergency", "pan_pan": "cancel_emergency", "request_hold": "cancel_hold", "request_deviation": "clear_of_weather",
    "request_flight_following": "cancel_flight_following", "request_circuits": "request_full_stop",
}  # fmt: skip


@moment("what a pilot has begun can be ended")
def begun(pilot: AnyPilot, station: Any, raw: dict) -> None:
    for label, intent in offers(pilot, station, raw):
        end = ENDED_BY.get(intent["intent"])
        if end is None:
            continue
        with aside(pilot.engine):
            first = pilot.call(intent, station, raw)
            if first is None or not first.text or re.search(REFUSED, first.text):
                continue
            pilot.engine.flight.pending = None
            now = {each["intent"]: (name, each) for name, each in offers(pilot, station, raw)}
            if intent["intent"] in now and now[intent["intent"]][1] == intent:
                pilot.amiss("what is given already is offered again", f"'{label}': {first.text}")
            if end not in now:
                pilot.amiss("what is begun cannot be ended", f"'{label}': {first.text} OFFERED {list(now)}")
                continue
            last = pilot.call(now[end][1], station, raw)
            if last is None or not last.text or re.search(REFUSED, last.text):
                pilot.amiss("what is begun is not ended", f"'{label}', '{now[end][0]}': {last and last.text}")
            pilot.engine.flight.pending = None
            if end in {each["intent"] for _, each in offers(pilot, station, raw)}:
                pilot.amiss("what is ended is offered to be ended again", f"'{label}', '{now[end][0]}': {last and last.text}")


def other_way(end: str) -> str:
    """The same runway, as others write it: "9" and "09"."""
    return end[1:] if end.startswith("0") else end.zfill(2 + (not end[-1].isdigit()))


@moment("a runway asked for is given where it can be used")
def another_runway(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Every runway end of the airport it is at, or going to, each in both ways of writing it."""
    airport = station.airport or pilot.destination
    if (
        not raw["on_ground"]
        and airport.ident != pilot.destination.ident
        or raw["on_ground"]
        and airport.ident != pilot.here.ident
    ):
        return
    known, engine, issue = BY_IDENT[airport.ident], pilot.engine, pilot._issue(station)
    wind = issue.weather if issue else pilot.first_weather
    longest = max(strip.length for strip in known.strips)
    for strip in known.strips:
        for end, (_, course) in strip.ends.items():
            if known.strip(end) is not strip:
                continue
            with aside(engine):
                reply = pilot.call(Intent("request_runway", runway=other_way(end)), station, raw)
            with aside(engine):
                same = pilot.call(Intent("request_runway", runway=end), station, raw)
                if reply is None or same is None or reply.text != same.text:
                    pilot.amiss(
                        "a runway written another way gets another answer", f"{end}: {same and same.text}, {reply and reply.text}"
                    )
                    continue
                why = re.search(
                    r"unable runway [\w ]+, (tailwind|crosswind|no such|runway too short|runway closed|wind not known)",
                    reply.text,
                )
                behind = -wind.wind_kt * math.cos(math.radians(wind.wind_dir_true - course))
                across = wind.wind_kt * abs(math.sin(math.radians(wind.wind_dir_true - course)))
                fits = behind < 4 and across < 24 and strip.length >= min(1800, 0.6 * longest)
                if why and fits and station.airport is not None:
                    pilot.amiss("a runway that can be used is refused", f"{end} at {known.name}: {reply.text}")
                if not why and not re.search(REFUSED, reply.text) and (behind > 8 or strip.length < 900):
                    pilot.amiss("a runway that cannot be used is given", f"{end} at {known.name}: {reply.text}")
                if re.search(REFUSED, reply.text):
                    continue
                engine.flight.pending = None
                if raw["on_ground"] and not pilot.landed:
                    if engine.summary().get("assigned_runway") != end:
                        pilot.amiss(
                            "a runway given, and another one shown",
                            f"{end}: {engine.summary().get('assigned_runway')}: {reply.text}",
                        )
                    for name in ("request_information", "request_taxi", "ready_for_departure", "request_clearance"):
                        with aside(engine):
                            then = pilot.call(Intent(name, item="runway"), station, raw)
                            for words in RUNWAY.findall(then.text if then else ""):
                                if (
                                    words != say.runway(end)
                                    and f"hold short runway {words}" not in then.text
                                    and f"cross runway {words}" not in then.text
                                ):
                                    pilot.amiss("a runway given, and another one said next", f"{end}, then {name}: {then.text}")
                elif not raw["on_ground"] and not raw.get("landed"):
                    pilot.call(Intent("check_in"), station, raw)
                    then = pilot.call(Intent("request_information", item="runway"), station, raw)
                    if then and "say again" not in then.text and say.runway(end) not in then.text and "landing" not in reply.text:
                        pilot.amiss(
                            "a runway given, and another one said next",
                            f"{end}, then asked which: {then.text} AFTER {reply.text}",
                        )


@moment("nobody crosses a runway in use")
def traffic_on_crossing(pilot: AnyPilot, station: Any, raw: dict) -> None:
    if not pilot.holding_short or not raw["on_ground"] or station.airport is None or raw["groundspeed_ms"] > 1:
        return
    known, engine = pilot.here, pilot.engine
    strip = known.strip(pilot.holding_short.split("/")[0])
    asking = Intent("request_crossing")
    with aside(engine):
        alone = pilot.call(asking, station, raw)
    if alone is None or "cross runway" not in alone.text:
        return
    for end in strip.ends:
        for miles in (-0.2, 0.9):
            busy = with_traffic(raw, on_final(pilot, known, end, miles))
            with aside(engine):
                t, reply = pilot.t, pilot.call(asking, station, busy)
                if reply is None or "cross runway" in reply.text:
                    pilot.amiss("sent across a runway in use", f"one {miles} miles from {end}: {reply and reply.text}")
                unasked = ""
                for there in (busy, busy, raw, raw, raw):
                    pilot.t += 10
                    unasked = ((said := pilot.look(station, there)) and said.text) or ""
                    if there is busy and "cross runway" in unasked:
                        pilot.amiss("sent across a runway in use", f"unasked, one {miles} miles from {end}: {unasked}")
                    if "cross runway" in unasked:
                        break
                else:
                    pilot.amiss("held for traffic that has gone, and never sent across", f"{reply and reply.text}")
                pilot.t = t


@moment("traffic is where it is said to be")
def traffic_around(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """One other aircraft near, in each direction: a radar controller says where, and says nothing of one far away."""
    if raw["on_ground"] or station.kind == "tower" or station.key not in pilot.engine.flight.contacted:
        return
    feet = raw["elevation_m"] / 0.3048
    for hour, miles, above, turned in ((2, 4, 600, 180), (9, 3, -700, 90), (12, 4, 0, 0), (6, 30, 0, 0), (3, 3, 9000, 0)):
        angle = math.radians(raw["heading_true"] + hour * 30)
        lat = raw["lat"] + miles / 60 * math.cos(angle)
        lon = raw["lon"] + miles / 60 * math.sin(angle) / math.cos(math.radians(lat))
        other = (lat, navdata.wrap_lon(lon), feet + above, (raw["heading_true"] + turned) % 360, False)
        with aside(pilot.engine):
            t, told_of = pilot.t, None
            pilot.engine.flight.pending = None
            for _ in range(8):
                pilot.t += 5
                reply = pilot.look(station, with_traffic(raw, other))
                pilot.engine.flight.pending = None
                if reply is not None and (told_of := TRAFFIC.search(reply.text)):
                    break
            pilot.t = t
        near = miles < 5 and abs(above) < 1000
        if near != bool(told_of):
            pilot.amiss(
                "traffic near is not said" if near else "traffic far away is said",
                f"{hour} o'clock, {miles} miles, {above} ft: {told_of and told_of[0]}",
            )
        elif told_of:
            level = "same altitude" if not above else f"{say.altitude(abs(above))} feet {'above' if above > 0 else 'below'}"
            way = {180: "opposite direction", 90: "crossing", 0: "same direction"}[turned]
            if (number(told_of[1]), number(told_of[2]), told_of[3], told_of[4]) != (hour, miles, way, level):
                pilot.amiss(
                    "traffic is not where it is said to be", f"{hour} o'clock, {miles} miles, {way}, {level}: {told_of[0]}"
                )


@moment("the plan loaded again is the same plan")
def plan_again(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Once the flight has begun, and until it has ended: loaded at the stand, a plan begins a new flight."""
    if pilot.stage in ("clearance", "push", "taxi request", "vacated", "taxi in", "parked"):
        return
    with aside(pilot.engine):
        before, offered_before = pilot.engine.summary(), [label for label, _ in offers(pilot, station, raw)]
        pilot.engine.set_plan(replace(pilot.engine.flight.plan))
        now, offered_now = pilot.engine.summary(), [label for label, _ in offers(pilot, station, raw)]
        if (changed := differ(before, now)) or offered_now != offered_before:
            pilot.amiss("the same plan loaded again changes the flight", f"{changed}, {set(offered_before) ^ set(offered_now)}")
    with aside(pilot.engine):
        flight = pilot.engine.flight
        keep = ("squawk", "contacted", "taxi_goal", "crossings", "phase", "has_been_airborne", "runway", "rules")
        before = {name: getattr(flight, name) for name in keep}
        pilot.engine.set_plan(replace(flight.plan, route=["MIDDL", *flight.plan.route], cruise_ft=flight.plan.cruise_ft + 2000))
        now = {name: getattr(pilot.engine.flight, name) for name in keep}
        if changed := {name: (before[name], now[name]) for name in keep if before[name] != now[name]}:
            pilot.amiss("another route loaded on the way takes back what was given", f"{changed}")


@moment("one who cancels I F R is left to fly")
def cancels(pilot: AnyPilot, station: Any, raw: dict) -> None:
    """Whether it was ever cleared or not (the app was started in the air), and whatever it has asked for since."""
    if raw["on_ground"]:
        return
    engine = pilot.engine
    for known_to_them in (True, False):
        for asks in (None, Intent("request_vectors"), Intent("inbound")):
            with aside(engine):
                if not known_to_them:
                    plan = engine.flight.plan
                    engine.reset()
                    engine.set_plan(plan)
                    engine.flight.has_been_airborne = True
                if asks is not None:
                    pilot.call(asks, station, raw)
                    engine.flight.pending = None
                reply = pilot.call(Intent("cancel_ifr"), station, raw)
                if reply is None or re.search(REFUSED, reply.text):
                    continue
                engine.flight.pending = None
                t = pilot.t
                for _ in range(10):
                    pilot.t += 15
                    then = pilot.look(station, raw)
                    engine.flight.pending = None
                    if then is not None and (
                        then.expect.keys() & {"heading", "altitude", "speed"} or "approach runway" in then.text
                    ):
                        pilot.amiss("cancelled I F R, and still told how to fly", f"{reply.text} THEN {then.text}")
                        break
                pilot.t = t


# What is asked for once: given, it is not on the window again.
ONCE = {"request_clearance", "request_pushback", "request_taxi", "ready_for_departure", "inbound", "established"}


@moment("what is given is not offered again")
def given_already(pilot: AnyPilot, station: Any, raw: dict) -> None:
    for label, intent in offers(pilot, station, raw):
        if intent["intent"] not in ONCE:
            continue
        with aside(pilot.engine):
            reply = pilot.call(intent, station, raw)
            if (
                reply is None
                or not re.search(r"\bcleared\b|\bapproved\b|\btaxi (?:to|via)\b", reply.text)
                or re.search(REFUSED, reply.text)
                or (intent["intent"] == "ready_for_departure" and "cleared" not in reply.text)  # ready on the stand: the taxi
            ):
                continue
            pilot.engine.flight.pending = None
            if label in [name for name, _ in offers(pilot, station, raw)]:
                pilot.amiss(f"what is given already is offered again: {intent['intent']}", f"'{label}': {reply.text}")


@moment("a pilot who says nothing is not talked at")
def left_alone(pilot: AnyPilot, station: Any, raw: dict) -> None:
    if not raw["on_ground"]:
        return
    with aside(pilot.engine):
        heard = []
        for _ in range(90):
            pilot.t += 10
            reply = pilot.look(station, raw)
            if reply is not None and reply.text:
                heard.append(reply.text)
        if len(heard) > 3 or len(set(heard)) < len(heard):
            pilot.amiss("talked at over and over", f"in 15 minutes: {heard}")


class Scripted(AnyPilot):
    """A flight of a light aircraft that is put where the test wants it, with no plan."""

    def __init__(self, world: World, at: str, weather: Weather | None = None, aircraft: str = "C172") -> None:
        other = "EGWM" if at != "EGWM" else "EDEB"
        super().__init__(world, at, other, questions=(), aircraft=aircraft)
        self.known, self.raw = BY_IDENT[at], {}
        self.engine.set_plan(None)
        prefer_airports([])
        self.first_weather = weather or Weather(
            wind_dir_true=270, wind_kt=6, clouds=[Cloud(0.4, 4500)], qnh_hpa=1009, visibility_sm=10
        )
        self.second_weather = None

    def _ground_airport(self) -> Any:
        return self.origin

    def at(
        self, x: float, y: float, height: float = 0.0, heading: float = 180.0, knots: float = 95, later: float = 40, **more: Any
    ) -> dict:
        """Metres east and north of the airport's middle, feet above it."""
        lat, lon = self.world.moved(self.known.at(x, y))
        self.t += later
        self.raw = {**self._raw(), "lat": lat, "lon": lon, "on_ground": int(not height), "elevation_m": (self.known.elev + height) * 0.3048,
                    "agl_m": height * 0.3048, "heading_true": heading % 360, "heading_mag": heading % 360, "groundspeed_ms": knots / 1.944,
                    "ias_kt": knots, "vs_fpm": 0.0, "com1_khz": self.khz, "callsign": "", **more}  # fmt: skip
        return self.raw

    def sides(self) -> list[int]:
        """North (1) and south (-1), where nobody else is on the tower's frequency."""
        tower = self.known.radio("tower")
        same = [
            f
            for f in FIELDS
            if f is not self.known and any(r.khz == tower.khz for r in f.radios) and abs(f.lat - self.known.lat) < 0.5
        ]
        return [side for side in (1, -1) if not any((f.lat > self.known.lat) == (side > 0) for f in same)]

    def tune(self, *kinds: str) -> str:
        """The first of these the airport has. What is said there is judged as the controller's."""
        radio = self.known.radio(*kinds)
        assert radio is not None, f"{self.known.name} has none of {kinds}"
        self.khz = radio.khz
        return radio.name

    def says(self, name: str, **more: Any) -> str:
        """The answer, read back as it has to be."""
        self.raw["com1_khz"] = self.khz
        station = current_station(self.db, self.raw)[1]
        assert station is not None, f"nobody answers on {self.khz} for '{name}'"
        assert station.airport is None or station.airport.ident == self.known.ident, f"{station.callsign} answers for '{name}'"
        reply = self.call(Intent(name, **more), station, self.raw)
        text = self.answers_it(station, reply)
        if reply is not None and reply.expect.get("frequency") == f"{self.khz / 1000:.3f}":  # to another controller on this one
            station = current_station(self.db, self.raw)[1]
            text = self.answers_it(station, self.call(Intent(name, **more), station, self.raw))
        return text

    def answers_it(self, station: Any, reply: Reply | None) -> str:
        if reply is None:
            return ""
        text = reply.text or reply.note
        if reply.expect:
            then = self.call(self.engine._readback_intent(reply.expect), station, self.raw)
            text += f" | {then.text}" if then and then.text else ""
        return text

    def hears(self, seconds: float = 30) -> str:
        """What is said unasked in this time, the aircraft staying where it is."""
        self.raw["com1_khz"] = self.khz
        heard = []
        for _ in range(int(seconds / 5)):
            self.t += 5
            station = current_station(self.db, self.raw)[1]
            if station is not None:
                heard.append(self.answers_it(station, self.look(station, self.raw)))
        return " / ".join(text for text in heard if text)


def told(problems: list[tuple[str, str]]) -> str:
    return "\n".join(f"{kind}: {how}" for kind, how in problems if kind not in KNOWN)
