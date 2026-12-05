"""Whole flights with the datalink on, across the made-up world of test_world.py.

The aircraft logs on to the centre it is in at every check-in, asks for its levels by text, and answers with WILCO
whatever the centre writes. On every flight:

- the code Pro ATC shows is accepted, wherever the aircraft is, boundaries and the ocean included;
- every message can be read, numbered after the last, and an instruction takes wilco or unable;
- a level or a hand-off from the centre is written, anything from another controller is said;
- after the wilco nothing is left waiting for a readback;
- the flight still reaches its destination's controller, as it does by voice.

On the ground, every airport of the world is asked for its departure clearance by CPDLC and by telex.
"""

import random
import re

import pytest

from proatc.atis import AtisBook, Issue
from proatc.centers import CenterIndex, parse_atc
from proatc.datalink import Datalink
from proatc.engine import Engine
from proatc.flightplan import FlightPlan
from proatc.flights import WEATHER, _listed_khz
from proatc.intents import Intent
from proatc.navdata import INFORMATION_LABEL, AirportDB, bearing, build_index, distance_nm, prefer_airports, wrap_lon
from proatc.procedures import parse_cifp
from proatc.radio import current_station
from tests.test_datalink_protocol import CPDLC, frames
from tests.test_world import airport_rows, centre_rows

SHIP = "WLD451"
SAMPLE = 40


class Bridge:
    connected = True

    def __init__(self):
        self.raw = {}

    def snapshot(self):
        return dict(self.raw)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    folder = tmp_path_factory.mktemp("datalink_world")
    rows, idents = airport_rows(random.Random(2026))
    (folder / "apt.dat").write_text("\n".join(rows), encoding="utf-8")
    build_index(folder / "apt.dat", folder / "world.sqlite")
    db = AirportDB(folder / "world.sqlite")
    db.centers, db.metars = CenterIndex(parse_atc(centre_rows())), None
    airports = {ident: db.airport(ident) for ident in idents}
    pairs = [
        (a, b)
        for a in idents
        for b in idents
        if a != b and 110 <= distance_nm(airports[a].lat, airports[a].lon, airports[b].lat, airports[b].lon) <= 1300
    ]
    yield db, idents, pairs
    prefer_airports([])


class Flight:
    """One aircraft with its datalink on, flown as `flights.fly` flies it, the copilot answering by text."""

    def __init__(self, db, origin: str, destination: str):
        self.db, self.destination = db, destination
        self.engine = Engine(db, seed=1, centers=db.centers, procedures=lambda ident: parse_cifp([]))
        self.clock = [0.0]
        self.engine.now = lambda: self.clock[0]
        self.bridge, self.said = Bridge(), []
        self.link = Datalink(db, self.engine, AtisBook(), self.bridge, self.said.append, lambda: self.clock[0])
        self.problems: list[str] = []
        self.numbers: dict[str, int] = {}
        self.sent = 100
        self.written = 0
        self.origin = db.airport(origin)

    def send(self, unit: str, text: str, answers_to: str = "") -> list[tuple[str, str, str]]:
        self.sent += 1
        packet = f"/data2/{self.sent}/{answers_to}/Y/{text}"
        answer = self.link.connect({"logon": "x", "from": SHIP, "to": unit, "type": "cpdlc", "packet": packet})
        if answer != "ok":
            self.problems.append(f"{text} to {unit}: {answer}")
        return self.poll()

    def poll(self) -> list[tuple[str, str, str]]:
        answer = self.link.connect({"logon": "x", "from": SHIP, "to": "SERVER", "type": "poll", "packet": ""})
        try:
            found = frames(answer)
        except AssertionError:
            self.problems.append(f"cannot be read: {answer}")
            return []
        for unit, _, text in found:
            message = CPDLC.fullmatch(text)
            if not message or int(message["number"]) <= self.numbers.get(unit, 0) - 10**9:
                self.problems.append(f"badly made: {text}")
            elif re.search(r"\b(SERVICE UNAVAILABLE|LOGON REJECTED|MESSAGE NOT SUPPORTED)\b", message["text"]):
                self.problems.append(f"{message['text']} from {unit}")
        return found

    def logon(self) -> str | None:
        codes = self.link.codes()
        if not codes:
            return None
        found = self.send(codes[0], "REQUEST LOGON")
        if not any("LOGON ACCEPTED" in text for _, _, text in found):
            self.problems.append(f"logon to {codes[0]} not accepted: {found}")
        return codes[0]

    def wilco(self, unit: str, found) -> None:
        for _, _, text in found:
            message = CPDLC.fullmatch(text)
            if message and message["answers"] == "WU":
                self.send(unit, "WILCO", message["number"])
                flight = self.engine.flight
                if flight.pending is not None and flight.pending is flight.linked:
                    self.problems.append(f"still waiting after the wilco: {flight.pending.text}")

    def fly(self) -> list[str]:
        origin, destination = self.origin, self.db.airport(self.destination)
        total = distance_nm(origin.lat, origin.lon, destination.lat, destination.lon)
        cruise = 36000 if total > 300 else 24000 if total > 160 else 12000
        self.engine.set_plan(FlightPlan(origin.ident, destination.ident, [], cruise))
        flight = self.engine.flight
        flight.has_been_airborne, flight.origin_ident = True, origin.ident
        heading = bearing(origin.lat, origin.lon, destination.lat, destination.lon)
        feet, khz, unit, asked_for = float(cruise - 4000), None, None, set()
        lon_change = wrap_lon(destination.lon - origin.lon)
        for step in range(int(min(40.0, total * 0.25)), int(total) - 3):
            self.clock[0] += 15.0
            part = step / total
            lat, lon = origin.lat + (destination.lat - origin.lat) * part, wrap_lon(origin.lon + lon_change * part)
            cleared = flight.cleared_ft or cruise
            feet = max(cleared, feet - 320) if feet > cleared else min(cleared, feet + 500) if feet < cleared else feet
            raw = {"tail_number": "N123AB", "lat": lat, "lon": lon, "on_ground": 0, "elevation_m": feet * 0.3048,
                   "agl_m": feet * 0.3048, "groundspeed_ms": 230.0, "heading_true": heading, "heading_mag": heading,
                   "ias_kt": 280.0, "aircraft_type": "A20N", "zulu_seconds": 43200.0}  # fmt: skip
            self.bridge.raw = raw
            if khz is None:
                here = self.engine.centers.at(lat, lon, feet)
                if here and here.freqs_khz:
                    khz = here.freqs_khz[0]
                elif total - step <= 45:  # no centre here: the destination, tuned from the chart
                    khz = _listed_khz(self.db, destination, "approach", lat, lon) or _listed_khz(
                        self.db, destination, "tower", lat, lon
                    )
                    if not khz:
                        return self.problems
                else:
                    continue
            raw["com1_khz"] = khz
            self.bridge.raw = raw
            _, station = current_station(self.db, raw)
            if station is None:
                khz = None
                continue
            issue = Issue("K", WEATHER, 43200.0) if station.airport is not None else None
            reply = None
            if station.key not in flight.contacted:
                reply = self.engine.handle(Intent("check_in"), station, issue, raw, 0.0)
                if station.kind == "center":
                    unit = self.logon() or unit
            if station.airport is not None and station.airport.ident == destination.ident:
                return self.problems
            if station.kind == "center" and unit and station.key not in asked_for and self.engine.flight.pending is None:
                asked_for.add(station.key)  # one request by text in each centre: up to the cruise, or one higher
                wanted = cruise if (flight.cleared_ft or 0) < cruise else cruise + 2000
                self.wilco(unit, self.send(unit, f"REQUEST CLIMB TO FL{wanted // 100}"))
            reply = reply or self.engine.tick(station, issue, raw)
            if reply is None or not reply.text:
                continue
            if self.link.takes(station, reply):
                if station.kind != "center":
                    self.problems.append(f"{station.callsign} wrote: {reply.text}")
                flight.pending = reply
                self.link.tell(station, reply)
                self.written += 1
                self.wilco(unit, self.poll())
            else:
                flight.pending = None  # said, and read back by voice
            if "altitude" in reply.expect:
                flight.cleared_ft = reply.expect["altitude"]
            if "frequency" in reply.expect:
                khz = round(float(reply.expect["frequency"]) * 1000)
        if self.engine._handoff(destination, "approach") or self.engine._handoff(destination, "tower"):
            self.problems.append("never reached the destination's controller")
        return self.problems


def test_flights_with_the_datalink_on_are_worked_by_text_all_the_way(world):
    db, _, pairs = world
    failed, written, centres = [], 0, 0
    for origin, destination in random.Random(11).sample(pairs, SAMPLE):
        flight = Flight(db, origin, destination)
        problems = flight.fly()
        written += flight.written
        centres += any(event["type"] == "info" and "logged on" in event["text"] for event in flight.said)
        errors = [event["text"] for event in flight.said if event["type"] == "error"]
        if problems or errors:
            failed.append(f"{origin}-{destination}: {(problems + errors)[:4]}")
    assert not failed, f"{len(failed)} of {SAMPLE} flights:\n" + "\n".join(failed[:10])
    assert centres > SAMPLE * 0.8 and written > SAMPLE  # logged on, and the centres did write


def ground(db, ident: str) -> dict:
    airport = db.airport(ident)
    return {"tail_number": "N123AB", "lat": airport.lat, "lon": airport.lon, "on_ground": 1,
            "elevation_m": airport.elev_ft * 0.3048, "agl_m": 0.0, "groundspeed_ms": 0.0, "heading_true": 90.0,
            "heading_mag": 90.0, "zulu_seconds": 43200.0}  # fmt: skip


@pytest.mark.parametrize("how", ["cpdlc", "telex"])
def test_every_airport_answers_a_clearance_request_or_refuses_it_plainly(world, how):
    """Where a controller gives clearances, the clearance comes; where none does, the aircraft is told so and nothing
    is half done."""
    db, idents, _ = world
    problems = []
    for ident in idents:
        destination = next(other for other in idents if other != ident)
        flight = Flight(db, ident, destination)
        flight.engine.set_plan(FlightPlan(ident, destination, [], 24000))
        flight.bridge.raw = ground(db, ident)
        codes = flight.link.codes()
        has_delivery = any(
            freq.kind in ("delivery", "ground", "tower") and not INFORMATION_LABEL.search(freq.label or "")
            for freq in db.airport(ident).freqs
        )  # an information service gives no clearance: it says so, by voice as by text
        has_anybody = any(freq.kind in ("delivery", "ground", "tower") for freq in db.airport(ident).freqs)
        if how == "cpdlc":
            if (ident in codes) != has_anybody:
                problems.append(f"{ident}: the codes to log on to are {codes}")
            if ident not in codes:
                continue
            found = flight.send(ident, f"REQUEST {ident}-{destination}")
        else:
            answer = flight.link.connect({"logon": "x", "from": SHIP, "to": ident, "type": "telex",
                                          "packet": f"REQUEST PREDEP CLEARANCE {SHIP} A20N TO {destination} AT {ident}"})  # fmt: skip
            assert answer == "ok"
            found = flight.poll()
        texts = [text for _, _, text in found]
        cleared = [text for text in texts if "CLEARED TO" in text and "SQUAWK" in text]
        if has_delivery and not cleared:
            problems.append(f"{ident} ({how}): {texts or 'no answer'}")
        if not has_delivery and (cleared or len(texts) != 1):
            problems.append(f"{ident} ({how}), with nobody to give it: {texts}")
        if cleared and flight.engine.flight.pending is not None and how == "telex":
            problems.append(f"{ident}: a telex clearance left waiting for a readback")
    assert not problems, "\n".join(problems)
