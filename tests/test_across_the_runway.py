"""The way to the holding point that goes across the runway itself.

Reported from Trondheim (ENVA): parked south of runway 09/27, with both ends reached from the north side only, the
flight was told to expect a backtrack where it had only to cross. Taxiway B1 ends on the runway 21 m from A5 on the
other side, and no way over was seen between them. Where the two do meet, the runway was crossed without a word: it
was "the runway the flight goes to", and nothing was held short of. And an aircraft waiting to cross was not told why.

Every check before had the same blind spot, the pilots who fly the sweeps included: the departure runway was never
taken for one to be crossed."""

from __future__ import annotations

import pytest

from proatc import flights
from proatc.atis import Issue
from proatc.engine import Engine, Phase
from proatc.intents import Intent
from proatc.navdata import AirportDB, build_index
from proatc.procedures import parse_cifp
from proatc.taxi import OFFSET_CROSSING_M, parse_taxi, route_to_point, route_to_runway
from proatc.weather import Weather
from tests.test_next import with_traffic

GROUND, TOWER = 121700, 118100
METRE_N, METRE_E = 1 / 111120, 1 / (111120 * 0.62932)  # at 51 degrees north
SOUTH = (51.0 - 300 * METRE_N, -1.0)  # the stand south of the runway
NORTH = (51.0 + 300 * METRE_N, -1.0)
EAST_WIND = Issue("D", Weather(wind_dir_true=90, wind_kt=8, qnh_hpa=1013.2), 12 * 3600)
WEST_WIND = Issue("D", Weather(wind_dir_true=270, wind_kt=8, qnh_hpa=1013.2), 12 * 3600)
WHO = "November one two three Alfa Bravo"


def rows(ident: str = "ENXX", apart_m: float = 21, way_over: bool = True, one_way: str = "twoway") -> list[str]:
    """One runway, 2,800 m; the parallel taxiway and both its ends north of it, a stand on either side. From the south
    apron taxiway B1 comes to the runway `apart_m` from A5 on the north side: nought is one place for both."""
    x = lambda metres: f"{-1.0 + metres * METRE_E:.7f}"  # noqa: E731
    y = lambda metres: f"{51.0 + metres * METRE_N:.7f}"  # noqa: E731
    meets = 1 if apart_m else 2
    places = [
        (0, -280, 0), (1, apart_m, 0), (2, 0, 0), (3, -1400, 0), (4, 1400, 0), (5, 0, 180), (6, -1400, 180), (7, 1400, 180),
        (8, apart_m, -90), (9, 0, 280), (10, 60, -280),
    ]  # fmt: skip
    at = {0: (x(0), y(-280)), 9: (x(0), y(280)), 10: (x(60), y(-280))}
    at |= {n: (x(east), y(north)) for n, east, north in places if n not in at}
    runway = [(3, 2), (2, 1), (1, 4)] if apart_m else [(3, 2), (2, 4)]
    ways = [(0, 8, "B1"), (8, meets, "B1"), (5, 6, "Y"), (5, 7, "Y"), (6, 3, "A1"), (7, 4, "A8"), (9, 5, "Y1"), (0, 10, "B1")]
    return [
        "A", "1200 test", "", f"1    100 0 0 {ident} Fjordfield", f"1302 icao_code {ident}",
        f"100 45.00 1 1 0.25 1 3 0  09 51.0000000 {x(-1400)} 0 0 3 2 1 0 27 51.0000000 {x(1400)} 0 0 3 2 1 0",
        *(f"1201 {north} {east} both {n} n{n}" for n, (east, north) in at.items() if n != 1 or apart_m),
        *(f"1202 {a} {b} twoway taxiway_E {name}" for a, b, name in ways),
        *([f"1202 2 5 {one_way} taxiway_E A5"] if way_over else []),
        *(f"1202 {a} {b} twoway runway 09/27" for a, b in runway),
        f"1300 {y(-300)} {x(0)} 0.0 gate heavy|jets|turboprops M4", "1301 E airline",
        f"1300 {y(300)} {x(0)} 0.0 gate heavy|jets|turboprops 31", "1301 E airline",
        "1053 121700 Fjordfield Ground", "1054 118100 Fjordfield Tower",
    ]  # fmt: skip


def world(tmp_path, **more):
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "apt.dat").write_text("\n".join(rows(**more)), encoding="utf-8")
    build_index(tmp_path / "apt.dat", tmp_path / "w.sqlite")
    db = AirportDB(tmp_path / "w.sqlite")
    return db, Engine(db, seed=1, procedures=lambda ident: parse_cifp([]))


def jet(place, heading=0.0, speed=0.0, **more):
    return {
        "tail_number": "N123AB", "aircraft_type": "A320", "lat": place[0], "lon": place[1], "on_ground": 1, "agl_m": 0.0,
        "groundspeed_ms": speed, "elevation_m": 30.0, "heading_true": heading, **more,
    }  # fmt: skip


def metres(north: float, east: float) -> tuple[float, float]:
    return 51.0 + north * METRE_N, -1.0 + east * METRE_E


def taxi(db, engine, issue=EAST_WIND, place=SOUTH, **more) -> str:
    text = engine.handle(Intent("request_taxi"), db.station(GROUND, *SOUTH), issue, jet(place, **more)).text
    engine.flight.pending = None  # read back
    return text


SHORT = metres(-90, 21)  # where B1 comes to the runway
ROLLING_09 = (*metres(0, -1250), 100.0, 90.0, True)  # lined up at the start of runway 09
LANDED = (*metres(0, 300), 100.0, 90.0, True)  # half way along it
ON_FINAL = (*metres(0, -4600), 600.0, 90.0, False)


@pytest.mark.parametrize("apart_m", [0, 21, 60, 95])
@pytest.mark.parametrize(("issue", "runway", "said", "last"), [
    (EAST_WIND, "09", "zero niner", "Alfa one"), (WEST_WIND, "27", "two seven", "Alfa eight"),
])  # fmt: skip
def test_from_the_far_side_the_runway_is_crossed_and_not_backtracked(tmp_path, apart_m, issue, runway, said, last):
    db, engine = world(tmp_path, apart_m=apart_m)
    text = taxi(db, engine, issue)
    assert "backtrack" not in text and not engine.flight.backtrack
    assert f"taxi to holding point runway {said} via Bravo one, Alfa five, Yankee and {last}, " in text
    # Where to stop is said: "hold short runway zero niner" alone is what the holding point is as well.
    assert f"hold short runway {said} at Bravo one" in text
    assert engine.summary()["hold_short"] == runway and engine.flight.crossings == ["09/27"]


def test_taxiways_that_meet_the_runway_far_apart_are_not_a_way_across(tmp_path):
    db, engine = world(tmp_path, apart_m=OFFSET_CROSSING_M + 30)
    assert "expect backtrack" in taxi(db, engine)  # a hundred metres along a runway is not across it


def test_from_the_side_the_holding_point_is_on_nothing_is_crossed(tmp_path):
    db, engine = world(tmp_path)
    text = taxi(db, engine, place=NORTH)
    assert "hold short" not in text and "backtrack" not in text and engine.flight.crossings == []


def test_a_way_round_on_this_side_comes_before_one_across_the_runway_and_back():
    # The far side is the shorter way, and the same runway lies across it twice.
    net = parse_taxi([
        "1201 51.0000 -1.0000 both 0 on", "1201 51.0000 -0.9800 both 1 end", "1201 50.9990 -1.0000 both 2 start",
        "1201 51.0010 -1.0000 both 3 far", "1201 51.0010 -0.9800 both 4 far_end", "1201 50.9900 -1.0000 both 5 low",
        "1201 50.9900 -0.9800 both 6 low_end", "1202 2 0 twoway taxiway_E N", "1202 0 3 twoway taxiway_E N",
        "1202 3 4 twoway taxiway_E N", "1202 4 1 twoway taxiway_E N", "1202 2 5 twoway taxiway_E S",
        "1202 5 6 twoway taxiway_E S", "1202 6 1 twoway taxiway_E S", "1202 0 1 twoway runway 09/27",
    ])  # fmt: skip
    assert route_to_runway(net, 50.9990, -1.0, "27", (51.0, -0.98)).taxiways == ["S"]


def test_a_one_way_taxiway_is_followed_over_the_runway_only_where_it_leads(tmp_path):
    # A5 leads from the runway to the north: the way out takes it. Nothing else leads back, so then it is taken too.
    net = parse_taxi(rows(one_way="oneway"))
    out = route_to_runway(net, *SOUTH, "09", metres(0, -1400))
    assert out.taxiways == ["B1", "A5", "Y", "A1"] and not out.backtrack
    assert route_to_point(net, *NORTH, SOUTH).taxiways == ["Y1", "A5", "B1"]


def test_the_way_across_is_drawn_over_the_runway_and_held_short_of_on_the_map(tmp_path):
    db, engine = world(tmp_path)
    taxi(db, engine)
    route = engine.flight.taxi_route
    index = route.crossing_index["09/27"]
    assert route.points[index] == pytest.approx(metres(0, 21), abs=1e-6)
    assert route.points[index + 1] == pytest.approx(metres(0, 0), abs=1e-6)
    assert len(route.along) == len(route.points) - 1 and route.along[index - 1 : index + 2] == ["B1", "", "A5"]


def test_the_crossing_then_the_takeoff_each_has_its_own_clearance(tmp_path):
    db, engine = world(tmp_path)
    taxi(db, engine)
    ground, tower = db.station(GROUND, *SOUTH), db.station(TOWER, *SOUTH)
    assert engine.tick(ground, EAST_WIND, jet(SHORT, speed=5.0)) is None  # still rolling
    crossing = engine.tick(ground, EAST_WIND, jet(SHORT))
    assert crossing.text == f"{WHO}, cross runway zero niner, continue to holding point runway zero niner"
    assert crossing.expect == {"crossing": "09/27"}
    engine.flight.pending = None
    # Called ready before it has crossed: it is not at its holding point.
    early = engine.handle(Intent("ready_for_departure"), tower, EAST_WIND, jet(SHORT))
    assert early.text.endswith("report ready at the holding point") and engine.flight.phase == Phase.TAXI_OUT
    assert engine.tick(ground, EAST_WIND, jet(metres(0, 10), speed=6.0)) is None  # on it, and cleared to be
    ready = engine.handle(Intent("ready_for_departure"), tower, EAST_WIND, jet(metres(90, -1400)))
    assert "runway zero niner, cleared for takeoff" in ready.text


def test_ready_called_on_the_wrong_side_of_the_runway_is_never_a_takeoff_clearance(tmp_path):
    db, engine = world(tmp_path)
    taxi(db, engine)
    reply = engine.handle(Intent("ready_for_departure"), db.station(TOWER, *SOUTH), EAST_WIND, jet(SHORT))
    assert "cross runway zero niner" in reply.text and "takeoff" not in reply.text


@pytest.mark.parametrize(("other", "why"), [
    (ROLLING_09, "departing traffic"), (LANDED, "traffic on the runway"), (ON_FINAL, "landing traffic"),
])  # fmt: skip
def test_an_aircraft_waiting_to_cross_is_told_what_for_once_and_crosses_when_it_is_gone(tmp_path, other, why):
    db, engine = world(tmp_path)
    taxi(db, engine)
    ground, waiting = db.station(GROUND, *SOUTH), jet(SHORT)
    busy = with_traffic(waiting, other)
    assert engine.tick(ground, EAST_WIND, busy).text == f"{WHO}, hold short runway zero niner, {why}"
    assert [engine.tick(ground, EAST_WIND, busy) for _ in range(5)] == [None] * 5
    asked = engine.handle(Intent("request_crossing"), ground, EAST_WIND, busy)
    assert asked.text == f"{WHO}, hold short runway zero niner, {why}"
    assert "cross runway zero niner" in engine.tick(ground, EAST_WIND, waiting).text


def test_after_landing_the_way_to_a_stand_on_the_far_side_crosses_the_runway_too(tmp_path):
    db, engine = world(tmp_path)
    engine.flight.has_been_airborne, engine.flight.runway = True, "09"
    engine.flight.stand_asked = ("ENXX", "M 4")
    off = jet(metres(180, 0))
    reply = engine.handle(Intent("runway_vacated"), db.station(GROUND, *SOUTH), EAST_WIND, off)
    assert "taxi to stand Mike four via Alfa five and Bravo one, hold short runway zero niner" in reply.text, reply.text


def test_in_the_united_states_it_is_said_their_way(tmp_path):
    db, engine = world(tmp_path, ident="KXXX")
    text = taxi(db, engine)
    assert "runway niner, taxi via" in text or "runway zero niner, taxi via" in text, text
    assert "at Bravo one" in text and "back-taxi" not in text


def test_the_pilot_who_flies_the_sweeps_finds_a_crossing_nobody_named(tmp_path, monkeypatch):
    """The guardrail itself: with the engine blind to it again, the flight stops with a problem, and does not go on
    to be cleared for takeoff half way along the runway, on the wrong side of it."""
    (tmp_path / "apt.dat").write_text(
        "\n".join([*rows(), *[line.replace("51.0", "53.0") for line in rows(ident="EHXX")[3:]]]), encoding="utf-8"
    )
    build_index(tmp_path / "apt.dat", tmp_path / "w.sqlite")
    db = AirportDB(tmp_path / "w.sqlite")
    shared = {"procedures": lambda ident: parse_cifp([])}

    def taxied_from_the_south() -> tuple[list, list[str]]:
        flight = flights.GateToGate(db, shared, "ENXX", "EHXX")
        flight.plane.lat, flight.plane.lon = SOUTH
        return flight.run()

    problems, said = taxied_from_the_south()
    told = "\n".join(said)
    assert "crosses" not in str(problems) and "cleared for takeoff" in told
    assert told.index("at Bravo one") < told.index("cross runway") < told.index("cleared for takeoff")
    monkeypatch.setattr(Engine, "_goes_across", staticmethod(lambda runway, points: None))
    problems, said = taxied_from_the_south()
    assert [kind for kind, _ in problems] == ["taxi route crosses a runway not given as a crossing"]
    assert "cleared for takeoff" not in "\n".join(said)


def test_the_pilot_who_flies_the_sweeps_does_not_take_two_seven_for_two():
    """At Hagerstown runways 2/20 and 9/27 are crossed one after the other: "cross runway two seven, hold short runway
    two" was heard as a clearance to cross both."""
    from types import SimpleNamespace

    names = {"2": "2/20", "20": "2/20", "9": "9/27", "27": "9/27"}
    strips = [SimpleNamespace(end1="2", end2="20"), SimpleNamespace(end1="9", end2="27")]
    pilot = SimpleNamespace(
        _ground_airport=lambda: SimpleNamespace(runways=strips), _runway_name=lambda airport, end: names[end],
        hold_short_said=set(), crossing_cleared=set(), stage="taxi out",
    )  # fmt: skip
    said = SimpleNamespace(text=f"{WHO}, cross runway two seven, hold short runway two", expect={})
    flights.GateToGate._ground_instruction(pilot, said)
    assert pilot.crossing_cleared == {"9/27"} and pilot.hold_short_said == {"2/20"}
