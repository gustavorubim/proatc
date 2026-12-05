"""Aircraft a plugin draws in the sim and writes into X-Plane's TCAS slots, as LiveTraffic does with real aircraft.

A report from a user: the tower would not clear a runway backtrack while LiveTraffic controlled the TCAS, and did
as soon as it no longer did. LiveTraffic draws its aircraft with XPMP2, which leaves the targets' weight on wheels
at zero, so each of its aircraft parked at a stand or holding short looked as if it were in the air: one on the
extended centreline near either end of the runway, pointing roughly along it, was "on final", and one holding
short within 74 metres of the centreline was "on the runway".

What counts now, for the sim's own aircraft and a plugin's alike: on the runway is on its surface; on final is in
the air above the ground before the threshold, nearer this runway than a parallel one. Aircraft really there still
hold the user, wheels flag or not."""

from __future__ import annotations

import pytest

from proatc import traffic
from proatc.intents import Intent
from proatc.realtraffic import move
from tests.test_backtrack import APRON, GROUND, ISSUE, TOWER, airport, jet
from tests.test_fitting import (
    CALLSIGN,
    EAST_27,
    GO_AROUND,
    TWIN_27R,
    WEST_27,
    WIND,
    approaching,
    arrival,
    departure,
    on_final_call,
    ready,
    twin_world,
)
from tests.test_fitting import HOLDING as HOLDING_WEST
from tests.test_next import with_traffic

ENTRY = (50.9993, -0.999)  # where taxiway C meets 27L, half way along it: the backtrack starts here
THRESHOLD_27L, THRESHOLD_09R = (51.0, -0.98), (51.0, -1.02)
GROUND_FT = 100.0  # Testfield's elevation: a plugin's aircraft on the ground is about there


def drawn(lat, lon, feet=GROUND_FT, heading=0.0) -> tuple:
    """One of a plugin's aircraft, for `with_traffic`: its weight on wheels is always zero, on the ground or not."""
    return (lat, lon, feet, heading, False)


def beyond(threshold, course, miles, aside_m=0.0) -> tuple[float, float]:
    """This far out from a threshold on the extended centreline of a runway used on `course`, `aside_m` to its right."""
    lat, lon = move(*threshold, (course + 180) % 360, miles)
    return move(lat, lon, (course + 90) % 360, aside_m / 1852)


def beside(miles_in, aside_m, threshold=THRESHOLD_27L, course=270.0) -> tuple[float, float]:
    """This far down 27L from its threshold, `aside_m` to the right of its centreline (north is right)."""
    lat, lon = move(*threshold, course, miles_in)
    return move(lat, lon, (course + 90) % 360, aside_m / 1852)


NOT_IN_THE_WAY = {
    # Parked on a stand on the extended centreline past the 27L threshold, nose roughly west.
    "parked past the threshold": drawn(*beyond(THRESHOLD_27L, 270.0, 0.3), heading=255.0),
    # Parked past the far end, nose roughly east: "on final" for 09R, the other end, which a backtrack looks at too.
    "parked past the far end": drawn(*beyond(THRESHOLD_09R, 90.0, 0.4, aside_m=150.0), heading=80.0),
    # On the ground at another airfield nine miles out on the extended centreline, nose along it.
    "on the ground at another airfield": drawn(*beyond(THRESHOLD_27L, 270.0, 9.0), feet=180.0, heading=270.0),
    # Holding short of 27L on the north side, 60 metres from the centreline.
    "holding short of the runway": drawn(*beside(1.2, 60.0), heading=180.0),
    # At the holding point by the threshold, 55 metres out, turning to line up.
    "at the holding point by the threshold": drawn(*beside(0.03, 55.0), heading=225.0),
}


@pytest.mark.parametrize("where", NOT_IN_THE_WAY)
def test_a_plugins_aircraft_parked_or_holding_short_does_not_hold_up_a_backtrack(tmp_path, where):
    db, engine = airport(tmp_path)
    engine.traffic_enabled = True
    engine.handle(Intent("request_taxi"), db.station(GROUND, *APRON), ISSUE, jet(*APRON))
    raw = with_traffic(jet(*ENTRY), NOT_IN_THE_WAY[where])
    reply = engine.handle(Intent("ready_for_departure"), db.station(TOWER, *APRON), ISSUE, raw)
    assert reply.text.endswith("backtrack runway two seven left, line up and wait"), (where, reply.text)
    assert engine.flight.backtracking


def test_with_a_whole_airport_of_a_plugins_aircraft_about_the_backtrack_is_cleared(tmp_path):
    db, engine = airport(tmp_path)
    engine.traffic_enabled = True
    engine.handle(Intent("request_taxi"), db.station(GROUND, *APRON), ISSUE, jet(*APRON))
    raw = with_traffic(jet(*ENTRY), *NOT_IN_THE_WAY.values())
    reply = engine.handle(Intent("ready_for_departure"), db.station(TOWER, *APRON), ISSUE, raw)
    assert reply.text.endswith("backtrack runway two seven left, line up and wait"), reply.text


IN_THE_WAY = {
    "rolling down the runway": (drawn(*beside(0.6, 0.0), heading=270.0), "traffic on the runway"),
    "stopped on the runway a little off its centreline": (drawn(*beside(0.9, -15.0), heading=270.0), "traffic on the runway"),
    "crossing the runway": (drawn(*beside(1.0, 5.0), heading=0.0), "traffic on the runway"),
    "lined up at the far end": (drawn(*beside(1.48, 0.0), heading=90.0), "traffic on the runway"),
    "on a three mile final": (
        drawn(*beyond(THRESHOLD_27L, 270.0, 2.9), feet=GROUND_FT + 900, heading=270.0),
        "traffic on a three mile final",
    ),  # fmt: skip
    "on short final": (
        drawn(*beyond(THRESHOLD_27L, 270.0, 0.3), feet=GROUND_FT + 140, heading=272.0),
        "traffic on a one mile final",
    ),  # fmt: skip
    "on final for the far end": (
        drawn(*beyond(THRESHOLD_09R, 90.0, 3.9), feet=GROUND_FT + 1200, heading=90.0),
        "traffic on a four mile final",
    ),  # fmt: skip
}


@pytest.mark.parametrize("what", IN_THE_WAY)
def test_a_plugins_aircraft_really_on_the_runway_or_on_final_still_holds_a_backtrack(tmp_path, what):
    db, engine = airport(tmp_path)
    engine.traffic_enabled = True
    engine.handle(Intent("request_taxi"), db.station(GROUND, *APRON), ISSUE, jet(*APRON))
    other, why = IN_THE_WAY[what]
    raw = with_traffic(jet(*ENTRY), other)
    reply = engine.handle(Intent("ready_for_departure"), db.station(TOWER, *APRON), ISSUE, raw)
    assert reply.text.endswith(f"hold short runway two seven left, {why}"), (what, reply.text)
    assert not engine.flight.backtracking
    # Gone: the backtrack follows by itself.
    follows = engine.tick(db.station(TOWER, *APRON), ISSUE, jet(*ENTRY))
    assert follows.text.endswith("backtrack runway two seven left, line up and wait")


def test_the_users_own_aircraft_is_never_traffic_even_where_a_plugin_draws_it_again(tmp_path):
    """Slot 0 is the user's. A plugin that also draws the user's aircraft in a slot of its own puts it where the
    user is: lined up on the runway, it must not be the traffic that holds the takeoff."""
    engine, tower, _ = departure(tmp_path)
    lined_up = {
        **HOLDING_WEST,
        "lat": WEST_27[0],
        "lon": WEST_27[1] - 0.0005,
        "heading_true": 270.0,
        "elevation_m": GROUND_FT * 0.3048,
    }
    again = with_traffic(lined_up, drawn(lined_up["lat"], lined_up["lon"] + 0.0001, heading=270.0))
    assert ready(engine, tower, again) == f"{CALLSIGN}, Westfield Tower, runway two seven, cleared for takeoff, {WIND}"


def test_a_takeoff_is_not_held_by_a_plugins_aircraft_holding_short_and_is_by_one_lined_up(tmp_path):
    engine, tower, _ = departure(tmp_path)
    short = with_traffic(HOLDING_WEST, drawn(*beside(0.5, -60.0, WEST_27), heading=0.0))
    assert ready(engine, tower, short) == f"{CALLSIGN}, Westfield Tower, runway two seven, cleared for takeoff, {WIND}"
    (tmp_path / "on").mkdir()
    engine, tower, _ = departure(tmp_path / "on")
    on_it = with_traffic(HOLDING_WEST, drawn(*beside(0.5, 0.0, WEST_27), heading=270.0))
    assert ready(engine, tower, on_it) == f"{CALLSIGN}, Westfield Tower, hold short runway two seven, traffic on the runway"


def test_an_arrival_is_cleared_to_land_past_a_plugins_aircraft_holding_short_and_not_sent_around(tmp_path):
    engine, tower, _ = arrival(tmp_path)
    holding = drawn(*beside(0.4, 60.0, EAST_27), feet=300.0, heading=180.0)
    parked = drawn(*beyond(EAST_27, 270.0, 0.2, aside_m=-100.0), feet=300.0, heading=280.0)  # a stand past the threshold
    told = on_final_call(engine, tower, with_traffic(approaching(3.0), holding, parked))
    assert told == f"{CALLSIGN}, Eastfield Tower, runway two seven, cleared to land, {WIND}"
    for miles in (1.9, 1.2, 0.7, 0.3):
        assert engine.tick(tower, ISSUE, with_traffic(approaching(miles), holding, parked)) is None, miles
    assert not engine.flight.go_around_told
    # One that taxis onto the runway does send the arrival around.
    on_it = drawn(*beside(0.4, 0.0, EAST_27), feet=300.0, heading=270.0)
    assert engine.tick(tower, ISSUE, with_traffic(approaching(0.6), on_it)).text == GO_AROUND


def test_a_plugins_aircraft_on_final_for_the_parallel_runway_does_not_hold_a_departure(tmp_path):
    for_the_right = with_traffic(
        {**HOLDING_WEST, "lat": 51.0012, "lon": -0.979},
        drawn(*beyond(TWIN_27R, 270.0, 1.9), feet=GROUND_FT + 600, heading=270.0),
    )
    engine, tower = twin_world(tmp_path, "27L")
    assert "runway two seven left, cleared for takeoff" in ready(engine, tower, for_the_right)
    (tmp_path / "right").mkdir()
    engine, tower = twin_world(tmp_path / "right", "27R")
    assert ready(engine, tower, for_the_right).endswith("hold short runway two seven right, traffic on a two mile final")
    twin = engine.db.airport("EGQQ")
    assert traffic.on_final(for_the_right, twin, "27L") is None and traffic.on_final(for_the_right, twin, "27R")
