"""Whole flights in the made-up world to which something happens: the weather turns, a runway is asked for, somebody is in
trouble, the pilot gets something wrong or leaves the route. Every controller met is held to `AnyPilot.judge`."""

from __future__ import annotations

import random
import re
from dataclasses import replace

import pytest

from proatc import navdata
from proatc import phraseology as say
from proatc.datis import RealRunways
from proatc.intents import Intent
from proatc.mistakes import MISTAKES, MistakenPilot
from proatc.navdata import distance_nm, prefer_airports
from proatc.radio import current_station
from proatc.replychecks import RUNWAY
from proatc.unusual import EVENTS, UnusualPilot
from proatc.weather import Weather

from .anypilot import AnyPilot, other_way, told
from .anyworld import BY_IDENT, aside, made


@pytest.fixture(scope="module")
def worlds(tmp_path_factory):
    yield made(tmp_path_factory.mktemp("worlds"))
    prefer_airports([])


# ---- what may happen to anybody ---------------------------------------------------------------------------------------------


class Eventful(AnyPilot, UnusualPilot):
    """To whom something unusual happens: any of `unusual.EVENTS`."""


class Mistaken(AnyPilot, MistakenPilot):
    """Who makes one of `mistakes.MISTAKES`."""


FLOWN = (("EGWM", "EDEB"), ("EDEB", "EGWM"), ("KFAR", "EDCC"), ("XK003M", "26N"), ("EDCC", "KFAR"), ("26N", "XK003M"))


def flights(turn: int) -> list[tuple[int, tuple[str, str]]]:
    """Every other flight of them, the others the next time: each one is flown with half of what can happen."""
    return list(enumerate(FLOWN))[turn % 2 :: 2]


@pytest.mark.parametrize("event", EVENTS)
def test_whatever_happens(worlds, event):
    for number, (origin, destination) in flights(list(EVENTS).index(event)):
        if event == "asks for another departure runway" and origin == "XK003M":
            continue  # its other runway has no taxiway, and this pilot does not taxi over the grass
        pilot = Eventful(worlds["messy"], origin, destination, questions=(), plan={event: 0}, rng=random.Random(number))
        problems, _ = pilot.run()
        assert not told(problems), f"{origin} to {destination}: {told(problems)}"


@pytest.mark.parametrize("mistake", MISTAKES)
def test_whatever_the_pilot_gets_wrong(worlds, mistake):
    for number, (origin, destination) in flights(list(MISTAKES).index(mistake)):
        pilot = Mistaken(
            worlds["messy"], origin, destination, questions=(), plan={mistake: number % 3}, rng=random.Random(number)
        )
        problems, _ = pilot.run()
        assert not told(problems), f"{origin} to {destination}: {told(problems)}"


# ---- the wind ---------------------------------------------------------------------------------------------------------------


class Turning(AnyPilot, UnusualPilot):
    """The wind turns right round once the flight has come this far."""

    def __init__(self, world, origin, destination, turns_at: str) -> None:
        super().__init__(world, origin, destination, questions=(), plan={}, rng=random.Random(1))
        self.first_weather = replace(self.first_weather, wind_dir_true=270, wind_kt=12, clouds=[])
        self.second_weather = None
        self.turns_at, self.turned = turns_at, False

    def _issue(self, station):
        issue = super()._issue(station)
        self.turned = self.turned or self.stage == self.turns_at
        if issue is None or not self.turned:
            return issue
        return replace(issue, letter="W", weather=replace(issue.weather, wind_dir_true=90))


@pytest.mark.parametrize("turns_at", ("push", "taxi request", "taxi out", "ready", "departure", "en route", "arrival"))
def test_the_wind_turns(worlds, turns_at):
    """On whichever runway it leaves and lands, it is not with the wind behind it: `AnyPilot.judge` sees to that."""
    for origin, destination in (("EGWM", "EDEB"), ("KFAR", "EDEB"), ("XK003M", "26N"), ("EDEB", "EGWM")):
        pilot = Turning(worlds["messy"], origin, destination, turns_at)
        problems, _ = pilot.run()
        assert pilot.turned and not told(problems), f"{origin} to {destination}: {told(problems)}"


# ---- a runway asked for ---------------------------------------------------------------------------------------------------


class Asking(AnyPilot):
    """Asks for this runway at this stage of the flight, and flies on."""

    def __init__(self, world, origin, destination, runway: str, stage: str, **more) -> None:
        super().__init__(world, origin, destination, questions=(), **more)
        self.runway, self.asks_at, self.heard = runway, stage, None

    def _next_call(self, station, issue, raw):
        coming = self.asks_at == "coming in" and not raw["on_ground"]
        if self.heard is None and (self.stage == self.asks_at or coming) and station.key in self.engine.flight.contacted:
            if (
                self.stage in ("push", "taxi request")
                or station.kind == "approach"
                and station.airport.ident == self.destination.ident
            ):
                self.heard = ""
                return {
                    "label": "Runway",
                    "text": f"request runway {self.runway}",
                    "intent": {"intent": "request_runway", "runway": self.runway},
                }
        return super()._next_call(station, issue, raw)

    def _heard(self, station, issue, raw, reply):
        self.heard = self.heard or reply.text if self.heard is not None else None
        super()._heard(station, issue, raw, reply)


@pytest.mark.parametrize("turn", (0, 1))
def test_the_runway_asked_for_is_the_one_used(worlds, turn):
    """Each runway of the airport a taxiway reaches, asked for before the taxi or on the way in, in nearly no wind."""
    wrong, count = [], 0
    for origin, destination, stage in (
        ("EGWM", "EDEB", "push"),
        ("26N", "EDCC", "push"),
        ("KFAR", "EGWM", "coming in"),
        ("EDCC", "KFAR", "coming in"),
        ("EGWM", "EDEB", "coming in"),
    ):
        known = BY_IDENT[origin if stage == "push" else destination]
        for strip in known.strips:
            for end in strip.ends if strip.in_network and strip.length > 1800 else ():
                count += 1
                if count % 2 != turn:
                    continue
                wind = ((0, 0), (90, 3))[count // 2 % 2]
                pilot = Asking(worlds["messy"], origin, destination, end, stage, wind=wind)
                problems, _ = pilot.run()
                used = pilot.departure_runway if stage == "push" else pilot.landing_cleared
                if told(problems) or used != end:
                    wrong.append(f"{end} at {known.name} asked for, '{pilot.heard}', and {used} used: {told(problems)}")
    assert not wrong, "\n".join(wrong)


# ---- the plan --------------------------------------------------------------------------------------------------------------


class Curious(AnyPilot):
    """Asks each controller on the way which runway and which approach to expect, where every airport's weather is known."""

    def __init__(self, *given, **more) -> None:
        super().__init__(*given, **more)
        self.told_to_expect: dict[tuple[str, str], str] = {}
        self.engine.metars = self

    def _raw(self) -> dict:
        return {**super()._raw(), "wx_source": 1}  # real weather

    def weather(self, ident: str, elevation: float) -> Weather:
        """The report of any airport, as the engine asks for it."""
        return self._issue(self.db.station_of(self.db.airport(ident), "tower")).weather

    def _radio(self, raw: dict) -> None:
        super()._radio(raw)
        raw = self._raw()
        _, station = current_station(self.db, raw) if self.khz else (None, None)
        if raw["on_ground"] or station is None or station.key not in self.engine.flight.contacted or self.stage == "departure":
            return
        for item in ("runway", "approach"):
            with aside(self.engine):
                reply = self.call(Intent("request_information", item=item), station, raw)
            for words in RUNWAY.findall(reply.text.split("departure runway")[0] if reply else ""):
                self.told_to_expect.setdefault((item, words), f"{station.callsign}: {reply.text}")

    def otherwise_told(self) -> list[str]:
        """What it was told to expect that did not come."""
        given = say.runway(self.landing_cleared)
        for (item, words), said in self.told_to_expect.items():
            if item == "runway" and words != given:
                self.amiss("a landing runway in use, and another one given", f"{self.landing_cleared}: {said}")
        return [said for (item, words), said in self.told_to_expect.items() if item != "runway" and words != given]


@pytest.mark.parametrize("origin, destination", (("EDEB", "EGWM"), ("EGWM", "EDEB"), ("KFAR", "26N")))
def test_the_plans_landing_runway_is_expected_and_given(worlds, origin, destination):
    """Written in either way, by every controller from the centre to the tower, unless the wind is behind it."""
    for number, strip in enumerate(BY_IDENT[destination].strips):
        for end, (_, course) in strip.ends.items():
            if strip.length < 1800 or not strip.in_network:
                continue
            written = other_way(end) if (number + course // 90) % 2 else end
            pilot = Curious(worlds["messy"], origin, destination, questions=(), wind=((course + 180) % 360, 3))
            pilot.engine.set_plan(replace(pilot.engine.flight.plan, arrival_runway=written))
            problems, _ = pilot.run()
            other = pilot.otherwise_told()
            assert not told(problems), told(problems)
            assert not other, f"cleared to land on {pilot.landing_cleared}, and told to expect {other}"
            if course == 270 or BY_IDENT[destination].approaches and (("I L S", end) in BY_IDENT[destination].approaches):
                assert pilot.landing_cleared == end, f"planned for {written} and cleared to land on {pilot.landing_cleared}"


@pytest.mark.parametrize("planned", ("27R", "27C", None))
def test_one_landing_runway_is_expected_where_several_are_in_use(worlds, planned):
    """The real A T I S lands on two runways: the plan's where it is one of them, and the same from the centre on."""
    pilot = Curious(worlds["messy"], "EDEB", "EGWM", questions=(), wind=(270, 8))
    found = RealRunways(landing=("27C", "27R"), departing=("27C",))
    pilot.engine.real_atis = type("Known", (), {"runways": lambda self, airport: found if airport.ident == "EGWM" else None})()
    pilot.engine.set_plan(replace(pilot.engine.flight.plan, arrival_runway=planned))
    problems, _ = pilot.run()
    other = pilot.otherwise_told()
    assert not told(problems), told(problems)
    assert pilot.landing_cleared in ({planned} if planned else {"27C", "27R"}), f"plan {planned}: {pilot.landing_cleared}"
    assert not other, f"cleared to land on {pilot.landing_cleared}, and told to expect {other}"


CALLSIGNS = {
    "BAW123": "Speedbird one two three", "N512SR": "November five one two Sierra Romeo", "GABCD": "Golf Alfa Bravo Charlie Delta",
    "D-EFGH": "Delta Echo Foxtrot Golf Hotel", "CIRRUS 4GR": "Cirrus four Golf Romeo", "DLH4AB": "Lufthansa four Alfa Bravo", "123": "", "": "",
}  # fmt: skip


@pytest.mark.parametrize("filed", CALLSIGNS)
def test_the_callsign_is_the_one_filed(worlds, filed):
    """Filed in the plan or typed in the app, said by everybody; the aircraft's own only where none is filed."""
    own = "November one two three Alfa Bravo"
    for typed, planned in ((filed, None), (None, filed), (filed, "N999ZZ")):
        pilot = AnyPilot(worlds["messy"], "EGWM", "EDEB", questions=())
        pilot.engine.set_plan(replace(pilot.engine.flight.plan, callsign=planned))
        station = pilot.db.station_of(pilot.origin, "delivery")
        raw = {**pilot._raw(), "callsign": typed or "", "tail_number": "N123AB"}
        wanted = CALLSIGNS[filed] or ("November niner niner niner Zulu Zulu" if planned == "N999ZZ" else own)
        for name in ("request_clearance", "request_pushback"):
            reply = pilot.call(Intent(name), station, raw)
            assert reply.text.startswith(f"{wanted}, "), f"filed as '{planned}', typed '{typed}': {reply.text}"


# ---- off the way -----------------------------------------------------------------------------------------------------------


class Straying(AnyPilot):
    """Leaves its route in the cruise for a while, and answers as told when the controller asks about it."""

    def __init__(self, world, origin, destination, answer: str) -> None:
        super().__init__(world, origin, destination, questions=())
        self.answer, self.left_at, self.asked_about, self.back = answer, None, [], None

    def _radio(self, raw: dict) -> None:
        plane = self.plane
        level = self.stage == "en route" and abs(plane.feet - (self.cleared or 0)) < 100
        if self.left_at is None and level and "route" in self.engine.flight.on_track:
            self.left_at, self.way = self.t, self.lateral
            self.lateral = ("heading", (plane.heading + 70) % 360)
        elif self.left_at is not None and self.way and (self.asked_about or self.t - self.left_at > 900):
            self.lateral, self.way = self.way, None
        super()._radio(raw)

    def _heard(self, station, issue, raw, reply) -> None:
        super()._heard(station, issue, raw, reply)
        if "you appear to be" not in reply.text:
            return
        self.asked_about.append(reply.text)
        miles = int(re.search(r"appear to be ([a-z ]+) miles", reply.text)[1].count(" ")) + 1
        assert miles <= 2, reply.text
        for said in ("affirm", "negative", "unable", "request_vectors"):
            with aside(self.engine):
                answer = self.call(Intent(said), station, raw)
                assert answer is not None and answer.text, f"'{said}' to '{reply.text}': no answer"
                if said == "request_vectors":
                    assert "heading" in answer.expect, f"vectors asked for, back to the route: {answer.text}"
                if said == "negative":
                    assert re.search("direct|heading|intentions", answer.text), f"off the route, and no way back: {answer.text}"
        self.call(Intent(self.answer), station, raw)


@pytest.mark.parametrize("answer", ("affirm", "negative"))
@pytest.mark.parametrize("origin, destination", (("EGWM", "EDEB"), ("EDEB", "EGWM"), ("KFAR", "EDCC")))
def test_off_its_route_and_back(worlds, origin, destination, answer):
    """Far off its route it is asked about it once, whatever it answers is answered, and it is brought in like any other."""
    pilot = Straying(worlds["messy"], origin, destination, answer)
    problems, _ = pilot.run()
    assert pilot.left_at is not None, "never came to its route"
    assert len(pilot.asked_about) == 1, f"off its route, and asked about it {len(pilot.asked_about)} times: {pilot.asked_about}"
    problems = [each for each in problems if "off_route" not in " ".join(each)]
    assert not told(problems) and pilot.stage == "parked", told(problems) or f"ended {pilot.stage}"


# ---- begun in the air ------------------------------------------------------------------------------------------------------


class Begun(AnyPilot):
    """The app is started in the air, this part of the way along: no controller knows the flight."""

    def __init__(self, world, origin, destination, part: float, feet: float) -> None:
        super().__init__(world, origin, destination, questions=())
        plane = self.plane
        plane.lat = self.origin.lat + (self.destination.lat - self.origin.lat) * part
        plane.lon = navdata.wrap_lon(self.origin.lon + navdata.wrap_lon(self.destination.lon - self.origin.lon) * part)
        plane.on_ground, plane.feet, plane.speed = False, feet, 300.0
        self.cleared, self.lateral = (
            feet,
            ("route", [point for point in self._filed_route() if self.to_go(*point) < self.to_go(plane.lat, plane.lon)]),
        )
        self.takeoff_cleared = True
        self.set_stage("en route")
        centre = world.centers.at(plane.lat, plane.lon, feet)
        self.khz = world.centers.station_for(centre).khz

    def to_go(self, lat: float, lon: float) -> float:
        return distance_nm(lat, lon, self.destination.lat, self.destination.lon)


@pytest.mark.parametrize("part", (0.3, 0.6))
@pytest.mark.parametrize("origin, destination", (("EGWM", "EDEB"), ("EDCC", "KFAR"), ("KFAR", "26N"), ("26N", "XK003M")))
def test_begun_in_the_air(worlds, origin, destination, part):
    """It is taken as it is, and brought down and to a stand like any other."""
    pilot = Begun(worlds["messy"], origin, destination, part, 17000)
    problems, _ = pilot.run()
    assert not told(problems), told(problems)
    assert pilot.stage == "parked", f"ended {pilot.stage}"
