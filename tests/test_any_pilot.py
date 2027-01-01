"""Flights in the made-up world, with every question asked at every new moment of them (`anypilot`), and what must hold of
the world itself. What a pilot runs into on the way (weather, traffic, trouble) is in test_any_situation.py."""

from __future__ import annotations

import inspect
import itertools
import random
import re
import threading
from dataclasses import replace
from typing import Any

import pytest

from proatc import atis, centers, faacharts, navdata, planfile, routemap
from proatc.atis import AtisBook
from proatc.datis import RealRunways
from proatc.engine import Reply
from proatc.intents import Intent
from proatc.navdata import distance_nm, prefer_airports
from proatc.radio import current_station, who_answers
from proatc.replychecks import CONTACT
from proatc.server import plan_view
from proatc.taxi import aircraft_category
from proatc.voice_loop import known_names
from proatc.weather import Cloud, Weather

from .anypilot import LEFT_OVER, AnyPilot, told, wind_from, with_traffic
from .anyworld import BY_IDENT, CROSSFIELD, EASTBROOK, FIELDS, WESTMOOR, Field, World, aside, heard_on, made
from .test_plan_files import written


@pytest.fixture(scope="module")
def worlds(tmp_path_factory):
    yield made(tmp_path_factory.mktemp("worlds"))
    prefer_airports([])


PAIRS = (
    ("EGWM", "EDEB"),
    ("EDEB", "EGWM"),
    ("EDCC", "KFAR"),
    ("XK003M", "EDCC"),
    ("KFAR", "26N"),
    ("26N", "XK003M"),
    ("EDNS", "EDCC"),
    ("EDBH", "EDCC"),
)


def through_a_file(engine):
    """The flight's plan written as an X-Plane plan file and read again, with the cruise level the pilot gives for it."""
    plan = engine.flight.plan
    points = [(name, "DRCT", 0, 11, engine.navfix.fixes[name][0]) for name in plan.route if name in engine.navfix.fixes]
    said = {"SID": plan.sid, "STAR": plan.star, "DEPRWY": plan.departure_runway, "DESRWY": plan.arrival_runway}
    text = written(points, plan.origin, plan.destination, **{name: value for name, value in said.items() if value})
    return replace(planfile.read(text, engine.airways, engine.navfix), cruise_ft=plan.cruise_ft)


@pytest.mark.parametrize("origin, destination", PAIRS)
def test_at_any_moment(worlds, origin, destination):
    """One flight, with every question asked at every new moment of it."""
    pilot = AnyPilot(worlds["messy"], origin, destination, seed=5)
    problems, _ = pilot.run()
    assert not told(problems), told(problems)


@pytest.mark.parametrize("origin, destination", PAIRS)
def test_a_plan_is_flown_the_same_however_it_was_given(worlds, origin, destination):
    """The app is given a plan in three ways: loaded from SimBrief, read from a file, or typed in, which does not say where
    the flight leaves from. The controllers say the same words to all, and all the way the window and the words listened for
    have the same departure airport."""
    heard, shown = {}, {}
    for how in ("loaded", "file", "typed"):
        pilot = AnyPilot(worlds["messy"], origin, destination, seed=5, questions=())
        if how == "typed":
            pilot.engine.set_plan(replace(pilot.engine.flight.plan, origin=None))
        if how == "file":
            pilot.engine.set_plan(through_a_file(pilot.engine))
        step, seen = pilot._radio, []

        def radio(raw: dict, pilot=pilot, step=step, seen=seen) -> None:
            step(raw)
            engine = pilot.engine
            charts = faacharts.flight_airports(engine)[0]
            seen.append((plan_view(engine).get("origin"), charts["role"], charts["ident"], origin in known_names(engine)))

        pilot._radio = radio
        problems, heard[how] = pilot.run()
        shown[how] = dict.fromkeys(seen)
        assert not told(problems), f"{how}: {told(problems)}"
    for how in ("file", "typed"):
        differ = next(((a, b) for a, b in zip(heard["loaded"], heard[how], strict=False) if a != b), None)
        assert differ is None and len(heard["loaded"]) == len(heard[how]), f"{how}: {differ}"
        assert list(shown["loaded"]) == list(shown[how]) == [(origin, "Departure", origin, True)]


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
                    self.amiss("another instruction before the last was read back", f"'{another.text}' after '{reply.text}'")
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
    ("tower", ON_RUNWAY, "wind one one one degrees four five knots", "a wind that is not the airport's"),
    ("ground", ON_STAND, "Q N H niner zero zero", "a pressure that is not the airport's"),
    ("ground", ON_STAND, "expect V O R approach runway zero niner left", "an approach there is not"),
    ("tower", ON_RUNWAY, "hold position, traffic on a eight mile final", "not as it is spoken"),
    ("delivery", ON_STAND, "cleared to Eastbrook as filed, squawk one two three four", "cleared with no altitude"),
    ("ground", ON_STAND, "push back and start approved", "on its way before it is cleared"),
    (
        "ground",
        ON_STAND,
        "Atlantis, at your two o'clock, one zero miles, longest runway eight thousand feet",
        "an airport there is not",
    ),
    (
        "ground",
        ON_STAND,
        "Eastbrook, at your two o'clock, one zero miles, longest runway eight thousand feet",
        "an airport is not where it is said to be",
    ),
)


@pytest.mark.parametrize("kind, spot, text, fault", FALSE)
def test_a_wrong_instruction_is_noticed(worlds, kind, spot, text, fault):
    pilot = AnyPilot(worlds["messy"], "EGWM", "EDEB", questions=())
    pilot.plane.lat, pilot.plane.lon = pilot.world.moved(WESTMOOR.at(*spot))
    pilot.plane.heading = 90.0
    station, reply = pilot.db.station_of(pilot.origin, kind), Reply(f"November one, {text}")
    pilot.listen("", station, pilot._raw(), reply, pilot._issue(station))
    found = [what for what, _ in pilot.problems]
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
            self.destination, self.lateral = self.db.airport(to), ("route", [(there.lat, there.lon)])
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
            self.amiss("the map leads somewhere else", f"to {points[-1][0]}, diverted to {self.destination.ident}")
        if any(point[3] == routemap.SID for point in points):
            self.amiss("the map draws a departure for a flight diverted in the air", str([point[0] for point in points]))
        shown = self.engine.summary()
        if shown.get("destination") not in (None, BY_IDENT[self.destination.ident].name):
            self.amiss("the window shows the destination left behind", str(shown["destination"]))


@pytest.mark.parametrize(
    "origin, destination, to",
    (
        ("EGWM", "EDEB", "XK003M"),
        ("EGWM", "EDEB", "26N"),
        ("EGWM", "EDEB", "EGWM"),
        ("KFAR", "EDEB", "XK003M"),
        ("EDEB", "EGWM", "KFAR"),
    ),
)
def test_a_flight_that_diverts_is_worked_to_the_other_airport(worlds, origin, destination, to):
    """Another airport, or back to where it came from: worked by its controllers, and nothing left of the way before."""
    pilot = Diverted(worlds["messy"], origin, destination, to)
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
            for miles, height, way in (
                (1, 0, 0),
                (4, 1500, 0),
                (4, 1500, -1),
                (4, 1500, 1),
                (5.5, 1500, 0),
                (3, 28000, 0),
                (100, 5000, 0),
            ):
                for planned in ([], [known.ident]):  # 5.5: nearer to a neighbour
                    prefer_airports(planned)
                    navdata.forget_stations()
                    place = known.at(way * miles * 1852, 0 if way else -miles * 1852)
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
    plan = pilot.engine.flight.plan
    assert plan is not None and plan.destination == ident, "cleared there, and its controllers will not know it is coming"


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


@pytest.mark.parametrize("wind", ((90, 8), (270, 8), (180, 0), (90, 3), (270, 3)))
def test_the_plans_runway_is_the_one_in_use_where_the_wind_allows(worlds, wind):
    """The runway a flight plan is made for is the one given, at either end, unless the wind is behind it. A runway no
    taxiway reaches is given to nobody, and one the real A T I S tells jets to expect to jets alone."""
    world = worlds["messy"]
    course = wind[0] if wind[1] > 5 else None  # with less, either end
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
    "chart", "confirm_request", "handle", "left_from", "on_air", "opening", "parked", "reset", "rules_taken", "say_rules", "set_plan", "standing_at",
    "suggestions", "summary", "taxi_map", "tick",
}  # fmt: skip
FREE = {
    "active_runways", "closed_runways", "expected_by_atis", "filed_callsign", "given_here", "heard_handoff", "instruction_body",
    "leaving_from", "network", "not_yet_said", "on_runway", "procedures", "real_atis_shown", "real_runways", "requested_runway", "route", "share_plan_runways", "waiting_on",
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
            for found in (world.db.nearest(*world.moved(place), 150, 9), world.db.with_runway(*world.moved(place), 150, 1)):
                assert [known.ident for _, known in found if known.ident in BY_IDENT] == wanted, f"near {here.name}"


def test_a_place_past_the_date_line_is_the_same_place(worlds):
    """Ahead of an aircraft at 179.9 degrees east is 180.1: whoever is there is there, however the longitude is written."""
    world = worlds["moved"]
    for lat, lon in itertools.product((44.5, 47.0, 50.0, 52.0), (-3.5, 0.0, 2.3, 2.39, 2.7, 6.0)):
        lat, lon = world.moved((lat, lon))
        who = world.centers.at(lat, lon, 20000)
        for turned in (lon + 360, lon - 360):
            assert world.centers.at(lat, turned, 20000) == who, f"{who and who.name} at {lat}, {lon}, not at {turned}"
            near = [[a.ident for _, a in world.db.nearest(lat, each, 60, 5)] for each in (lon, turned)]
            assert near[0] == near[1], f"{near} at {lat}, {lon} and {turned}"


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
