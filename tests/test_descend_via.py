"""'Request descent via the arrival' is answered with a "descend via" clearance.

From a real flight into Tampa on the Blfrg three arrival: the centre had said "descend at pilot's discretion, maintain
one three thousand" 90 miles out. The pilot asked for descent via the arrival, as a pilot in the United States would,
and was told "descend and maintain one three thousand": a level of the controller's own, and no longer the pilot's
to start. The engine had no "descend via" to give.
"""

import pytest

from proatc import ifr, restrictions
from proatc import phraseology as say
from proatc.centers import CenterIndex, parse_atc
from proatc.engine import Engine
from proatc.flightplan import FlightPlan
from proatc.intents import Intent, parse_json
from proatc.navdata import AirportDB, build_index
from proatc.navfix import NavFix
from proatc.procedures import parse_cifp
from proatc.traffic import advisory
from tests.test_ifr import APT, ATC, CALLSIGN, CIFP_EAST, CIFP_WEST, ISSUE, at


def row(number: int, name: str, fix: str, descr: str = " ", altitude: str = "     ", lower: str = "     ") -> str:
    """One waypoint of an arrival, with what it publishes there: "+" at or above, "-" at or below, "B" between."""
    leg = "TF" if number else "IF"
    start = f"STAR:{(number + 1) * 10:03d},5,{name}, ,{fix},LF,E,A,E   , ,   ,{leg}, , , , , ,      ,    ,    ,    ,    ,"
    return f"{start}{descr},{altitude:<5},{lower:<5},     , ,   ,    ,   , , , , , , , , ;"


# Each comes up from the south-west, turns east six miles north of the runway and ends twelve miles out.
FIXES = {"INBND": [(50.55, 4.80)], "TURNP": [(51.10, 4.85)], "DWEND": [(51.10, 5.70)], "DELTA": [(51.0, 3.5)],
         "ECHOX": [(51.0, 4.9)], "FARSE": [(50.30, 6.10)], "SOUTH": [(50.60, 5.85)], "ONFIN": [(50.97, 5.75)]}  # fmt: skip
ARRIVALS = [
    *CIFP_EAST,
    # Vias one Alfa publishes altitudes: at or above 6,000 ft at the turn, 4,000 ft at its end.
    row(0, "VIAS1A", "INBND"), row(1, "VIAS1A", "TURNP", "+", "06000"), row(2, "VIAS1A", "DWEND", " ", "04000"),
    # Bare one Alfa publishes none. Tops one Alfa only says how high: at or below flight level 120.
    row(0, "BARE1A", "INBND"), row(1, "BARE1A", "TURNP"), row(2, "BARE1A", "DWEND"),
    row(0, "TOPS1A", "INBND"), row(1, "TOPS1A", "TURNP", "-", "FL120"), row(2, "TOPS1A", "DWEND"),
    # Wide one Alfa: between flight level 110 and 9,000 ft at the turn.
    row(0, "WIDE1A", "INBND"), row(1, "WIDE1A", "TURNP", "B", "FL110", "09000"), row(2, "WIDE1A", "DWEND"),
    # Farr one Alfa comes from the west: flight level 150 at Delta, 67 miles out, then at or above 5,000 ft.
    row(0, "FARR1A", "DELTA", " ", "FL150"), row(1, "FARR1A", "ECHOX", "+", "05000"),
    # Lows one Alfa comes up from the south-east, at or above 5,000 ft at South, and ends beside final.
    row(0, "LOWS1A", "FARSE"), row(1, "LOWS1A", "SOUTH", "+", "05000"), row(2, "LOWS1A", "ONFIN"),
    # Mute one Alfa is the same track with no altitude in the data.
    row(0, "MUTE1A", "FARSE"), row(1, "MUTE1A", "SOUTH"), row(2, "MUTE1A", "ONFIN"),
]  # fmt: skip
CRUISE = at(51.0, 3.0, feet=22000, heading=90)  # 89 miles from Eastfield, with Eastland Control


def flight(tmp_path, name: str, first: str = "INBND", **navfix):
    tmp_path.mkdir(parents=True, exist_ok=True)
    apt = tmp_path / "apt.dat"
    apt.write_text("\n".join(APT), encoding="utf-8")
    build_index(apt, tmp_path / "a.sqlite")
    db = AirportDB(tmp_path / "a.sqlite")
    procedures = {"EGXX": parse_cifp(CIFP_WEST), "LFXX": parse_cifp(ARRIVALS)}
    engine = Engine(db, seed=1, procedures=lambda ident: procedures.get(ident, parse_cifp([])),
                    centers=CenterIndex(parse_atc(ATC)), navfix=NavFix(fixes=FIXES, **navfix))  # fmt: skip
    engine.set_plan(FlightPlan("EGXX", "LFXX", [first, name], 22000, star=name, arrival_runway="27"))
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 22000
    centre = engine.centers.on_frequency(132100, 51.0, 3.0)
    engine.handle(Intent("check_in"), centre, None, CRUISE)
    return db, engine, centre


def ask(engine, centre, raw=CRUISE, **fields):
    return engine.handle(Intent("request_descent", **fields), centre, None, raw)


@pytest.fixture
def faa(monkeypatch):
    monkeypatch.setattr(ifr, "_centre_faa", lambda station: True)


def test_a_descent_asked_for_via_the_arrival_is_cleared_down_its_published_altitudes(tmp_path, faa):
    db, engine, centre = flight(tmp_path, "VIAS1A")
    reply = ask(engine, centre, via_arrival=True)
    assert reply.text == f"{CALLSIGN}, descend via the Vias one Alfa arrival"
    assert reply.expect == {"via": "VIAS1A"}  # no level is said under the FAA, so none is to be read back
    state = engine.flight
    # Down to the lowest altitude the arrival publishes ahead, and the pilot's to start.
    assert (state.cleared_ft, state.via_arrival, state.descent_discretion, state.star) == (4000, True, True, "VIAS1A")
    # The read back is taken, and the centre then gives no level of its own on top of the arrival's.
    assert engine.handle(Intent("readback"), centre, None, CRUISE).text == ""
    assert engine.flight.pending is None
    for lon in (3.2, 3.6, 4.0):
        assert engine.tick(centre, None, at(51.0, lon, feet=22000, heading=90)) is None
    # Asked again, the same again: not a level worked out from here.
    assert ask(engine, centre).text == f"{CALLSIGN}, descend via the Vias one Alfa arrival"


def test_elsewhere_the_level_is_said_with_it(tmp_path):
    db, engine, centre = flight(tmp_path, "VIAS1A")
    reply = ask(engine, centre, via_arrival=True)
    assert reply.text == f"{CALLSIGN}, descend via the Vias one Alfa arrival, altitude four thousand feet"
    assert reply.expect == {"altitude": 4000}


def test_an_arrival_that_publishes_no_altitude_cannot_be_descended_via(tmp_path, faa):
    for name in ("BARE1A", "TOPS1A"):  # none at all, and one that only says how high
        db, engine, centre = flight(tmp_path / name, name)
        reply = ask(engine, centre, via_arrival=True)
        assert reply.text.startswith(f"{CALLSIGN}, unable descend via, descend and maintain "), reply.text
        assert not engine.flight.via_arrival and engine.flight.cleared_ft == reply.expect["altitude"]


def test_a_descent_given_at_the_pilots_discretion_stays_so_when_asked_for_again(tmp_path, faa):
    # What the flight into Tampa heard was "descend and maintain one three thousand": an instruction to start down,
    # for asking about a descent that had been left to the pilot.
    db, engine, centre = flight(tmp_path, "BARE1A")
    engine.flight.descent_given, engine.flight.descent_discretion, engine.flight.cleared_ft = True, True, 13000
    assert ask(engine, centre).text == f"{CALLSIGN}, descend at pilot's discretion, maintain one three thousand"
    unable = ask(engine, centre, via_arrival=True)
    assert unable.text == f"{CALLSIGN}, unable descend via, descend at pilot's discretion, maintain one three thousand"
    # One given as an instruction is repeated as one.
    engine.flight.descent_discretion = False
    assert ask(engine, centre).text == f"{CALLSIGN}, descend and maintain one three thousand"


def test_it_is_not_given_down_to_an_altitude_below_the_terrain_where_the_aircraft_is(tmp_path, faa):
    # The sim's data does not have every altitude an arrival publishes on the way: a level must be safe where it is given.
    db, engine, centre = flight(tmp_path, "VIAS1A", mora={(51, 3): 9000})
    reply = ask(engine, centre, via_arrival=True)
    assert reply.text.startswith(f"{CALLSIGN}, unable descend via, descend and maintain ")
    assert reply.expect["altitude"] >= 9000 and not engine.flight.via_arrival


def test_a_restriction_of_the_arrival_crossed_too_high_is_said(tmp_path, faa):
    db, engine, centre = flight(tmp_path, "FARR1A", first="DELTA")
    assert ask(engine, centre, via_arrival=True).text == f"{CALLSIGN}, descend via the Farr one Alfa arrival"
    assert engine.flight.cleared_ft == 5000 and all(c.issued for c in engine.flight.constraints)
    engine.handle(Intent("readback"), centre, None, CRUISE)
    assert engine.tick(centre, None, at(51.0, 3.2, feet=21000, heading=90)) is None  # not said again on the way
    high = engine.tick(centre, None, at(51.0, 3.45, feet=19000, heading=90))  # at Delta, 4,000 ft above it
    assert high.text == f"{CALLSIGN}, you were to be level one five thousand by Delta, expedite descent"


def test_a_level_of_the_controllers_own_ends_it(tmp_path, faa):
    db, engine, centre = flight(tmp_path, "VIAS1A")
    ask(engine, centre, via_arrival=True)
    reply = ask(engine, centre, altitude=15000)
    assert reply.text == f"{CALLSIGN}, descend and maintain one five thousand"
    assert (engine.flight.cleared_ft, engine.flight.via_arrival, engine.flight.descent_discretion) == (15000, False, False)


def test_the_call_is_offered_only_where_it_can_be_given(tmp_path, faa):
    def offered(engine, centre):
        return {call["label"]: call for call in engine.suggestions(centre, None, CRUISE)}

    db, engine, centre = flight(tmp_path / "a", "VIAS1A")
    call = offered(engine, centre)["Descend via arrival"]
    assert call["text"].endswith("request descent via the Vias one Alfa arrival")
    reply = engine.handle(Intent.from_dict(call["intent"]), centre, None, CRUISE)
    assert reply.text == f"{CALLSIGN}, descend via the Vias one Alfa arrival"
    assert "Descend via arrival" not in offered(engine, centre)  # given: not offered again
    db, engine, centre = flight(tmp_path / "b", "BARE1A")
    assert "Descend via arrival" not in offered(engine, centre)


def test_the_lowest_altitude_published_ahead(tmp_path):
    db, engine, centre = flight(tmp_path, "VIAS1A")
    airport, stars = db.airport("LFXX"), engine.procedures("LFXX").stars

    def bottom(name: str, raw=CRUISE, route=("INBND",)):
        return restrictions.bottom_ft(engine, stars[name], airport, "27", list(route), raw)

    assert bottom("VIAS1A") == 4000
    assert bottom("WIDE1A") == 9000  # of a "between", its lower limit
    assert bottom("BARE1A") is None and bottom("TOPS1A") is None  # an "at or below" says how high, not how low
    # Past the arrival's last published altitude there is nothing left to descend via.
    assert bottom("VIAS1A", at(51.02, 5.50, feet=3000, heading=270)) is None


def test_the_model_only_says_that_it_was_asked_for():
    assert parse_json('{"intent": "request_descent", "via_arrival": true}').via_arrival is True
    assert parse_json('{"intent": "request_descent", "via_arrival": "yes"}').via_arrival is False
    assert Intent.from_dict({"intent": "request_descent"}).via_arrival is False


def test_one_mile_is_not_one_miles():
    # "Traffic, three o'clock, one miles", heard after take-off on the same flight.
    assert say.miles(1) == "one mile" and say.miles(0.6) == "one mile"
    assert say.miles(5) == "five miles" and say.miles(12) == "one two miles"
    own = {**at(51.0, 3.0, feet=5000, heading=90), "tcas_num": 2}
    other = (51.0 + 0.9 / 60, 3.0)
    own |= {"tcas_lat": [51.0, other[0]], "tcas_lon": [3.0, other[1]], "tcas_ele_m": [1524.0, 1524.0],
            "tcas_psi": [90.0, 90.0], "tcas_gs": [100.0, 100.0], "tcas_wow": [0, 0]}  # fmt: skip
    call = advisory(own, {}, 0.0)
    assert call is not None and ", one mile, " in call and "miles" not in call


def test_on_its_arrival_beyond_the_sector_circle_the_floor_is_the_arrivals_own_altitude_not_the_terrain_grid(tmp_path):
    # San Diego on LUCKI1: beyond 25 miles approach held arrivals at the terrain grid's 8,900 ft, where the arrival
    # allows 8,000 by AZTEK. Level there until inside the circle, they were 1,500 ft above real ones 20 miles out.
    here = at(50.55, 5.89, feet=10000, heading=330)  # 33 miles from Eastfield, short of South, under a 9,000 ft grid
    approach_first = {}
    for name in ("LOWS1A", "MUTE1A"):
        db, engine, _ = flight(tmp_path / name, name, first="FARSE", mora={(50, 5): 9000, (50, 6): 9000})
        engine.flight.cleared_ft = 10000
        approach = db.station(124300, 51.0, 5.0)
        approach_first[name] = engine.handle(Intent("check_in"), approach, ISSUE, here).expect["altitude"]
    # Down by the miles it has to fly, to no lower than the 5,000 ft the arrival publishes at South.
    assert 5000 <= approach_first["LOWS1A"] < 9000
    # Where the arrival's next waypoint publishes nothing, the terrain below still sets the floor.
    assert approach_first["MUTE1A"] == 9000


def test_on_its_arrival_an_aircraft_is_let_down_to_the_arrivals_own_altitude_under_the_sector_altitude(tmp_path):
    """Before: approach held it at the sector altitude, and it came to final 3,000 ft above the glide path."""
    db, engine, _ = flight(tmp_path, "VIAS1A", msa={"LFXX": 5000})
    approach = db.station(124300, 51.0, 5.0)
    engine.flight.cleared_ft = 9000
    engine.handle(Intent("check_in"), approach, ISSUE, at(50.95, 4.835, feet=9000, heading=3))
    for lon, feet in ((4.95, 7000), (5.1, 7000), (5.2, 6500), (5.3, 6000)):  # along the downwind leg to Dwend
        engine.flight.pending = None
        engine.tick(approach, ISSUE, at(51.1, lon, feet=feet, heading=90))
    assert engine.flight.cleared_ft == 4000  # as published at Dwend
