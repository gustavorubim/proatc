"""Airports nobody controls, the change between instrument and visual rules in the air, and circuits with a tower."""

import pytest

from proatc.centers import CenterIndex, parse_atc
from proatc.engine import Phase
from proatc.flightplan import FlightPlan
from proatc.intents import Intent
from proatc.navfix import NavFix
from tests.test_next import with_traffic
from tests.test_unusual import DOWNWIND, FINAL, ISSUE, World, at, tower_of
from tests.test_vfr import FIELDS, MURK

CENTRES = """A
1000
ATCFILE

CONTROLLER
NAME PLAINS
FACILITY_ID KZPL
ROLE ctr
FREQ 12750
AIRSPACE_POLYGON_BEGIN 0 60000
POINT 43.0 -104.0
POINT 43.0 -96.0
POINT 38.0 -96.0
POINT 38.0 -104.0
AIRSPACE_POLYGON_END
CONTROLLER_END

CONTROLLER
NAME NORTHLAND
FACILITY_ID ESMM
ROLE ctr
FREQ 12830
AIRSPACE_POLYGON_BEGIN 0 60000
POINT 62.0 12.0
POINT 62.0 18.0
POINT 58.0 18.0
POINT 58.0 12.0
AIRSPACE_POLYGON_END
CONTROLLER_END
"""
WHO = "Golf Alfa Bravo Charlie Delta"
CTAF, CENTRE, AFIS = 122800, 127500, 119100
WIND = {"wx_qnh_pas": 101300, "wx_wind_alt_m": [0.0], "wx_wind_kt": [10.0], "wx_wind_dir": [270.0], "zulu_seconds": 43200.0}
PARKED = {**at(41.001, -100.0, feet=2000, on_ground=True), **WIND}  # at Smallville, which nobody controls
CLIMBING = {**at(41.0, -100.1, feet=3000), **WIND}


@pytest.fixture
def plains(tmp_path):
    def make(origin=None, destination=None) -> World:
        world = World(tmp_path, FIELDS, centers=CenterIndex(parse_atc(CENTRES.splitlines())), navfix=NavFix(fixes={}))
        if destination:
            world.engine.set_plan(FlightPlan(origin, destination, [], 12000))
            world.flight = world.engine.flight
        world.centre = world.centers.on_frequency(CENTRE, 41.0, -100.0)
        return world

    return make


def labels(world, station, raw, issue=None):
    return [item["label"] for item in world.engine.suggestions(station, issue, raw)]


# ---- leaving a field with no controller ------------------------------------------------------------------------------


def test_the_advisory_frequency_says_who_gives_the_clearance(plains):
    world = plains("KXAA", "KXBB")
    ctaf = world.db.station(CTAF, 41.0, -100.0)
    assert "Who gives the IFR clearance?" in labels(world, ctaf, PARKED, ISSUE)
    asked = world.engine.handle(Intent("request_clearance"), ctaf, ISSUE, PARKED)
    assert (
        asked.text == "" and asked.note == "No controller at Smallville: call Plains Center on 127.500 for the I F R clearance."
    )
    assert world.flight.next_frequency == "127.500" and world.flight.rules is None  # not made a visual flight by asking


def test_a_clearance_a_release_and_radar_contact_from_the_centre(plains):
    world = plains("KXAA", "KXBB")
    centre = world.centre
    assert labels(world, centre, PARKED)[0] == "Request IFR clearance"
    cleared = world.says(centre, PARKED, "request_clearance", None)
    assert cleared.startswith(
        f"{WHO}, Plains Center, cleared to Deltaville airport, as filed, runway two seven, climb and maintain"
    )
    assert cleared.endswith("hold for release")
    assert "Ready for departure" in labels(world, centre, PARKED)
    released = world.says(centre, PARKED, "ready_for_departure", None)
    assert released == f"{WHO}, released for departure, clearance void if not off by one two one zero, report airborne"
    assert world.hears(centre, PARKED, None, seconds=300) == ""
    assert world.hears(centre, CLIMBING, None) == ""  # it waits for "airborne"
    assert "Plains Center, radar contact, climb and maintain one two thousand" in world.says(centre, CLIMBING, "check_in", None)


def test_a_release_not_used_in_time_is_void_and_given_again(plains):
    world = plains("KXAA", "KXBB")
    centre = world.centre
    world.says(centre, PARKED, "request_clearance", None)
    world.says(centre, PARKED, "ready_for_departure", None)
    assert "your release is void, hold for release" in world.hears(centre, PARKED, None, seconds=601)
    assert world.hears(centre, PARKED, None) == ""  # said once
    assert "released for departure" in world.says(centre, PARKED, "ready_for_departure", None)


def test_ready_before_the_clearance_is_given_the_clearance_first(plains):
    world = plains("KXAA", "KXBB")
    assert "hold for release" in world.says(world.centre, PARKED, "ready_for_departure", None)


def test_a_centre_gives_no_clearance_on_the_ground_where_a_tower_does(plains):
    world = plains("KXBB", "KXAA")
    at_the_tower = {**at(40.001, -100.0, feet=600, on_ground=True), **WIND}
    said = world.says(world.centre, at_the_tower, "request_clearance", None)
    assert "cleared to" not in said and world.flight.rules is None


def test_an_information_service_sends_the_pilot_to_the_controller_that_clears(plains):
    world = plains("ESXX", "KXBB")
    stand = {**at(60.001, 15.0, feet=100, on_ground=True), **WIND}
    said = world.says(world.db.station(AFIS, 60.0, 15.0), stand, "request_clearance")
    assert said.endswith("contact Northland Control one two eight decimal three for I F R clearance")


# ---- arriving at one -------------------------------------------------------------------------------------------------


def arriving(world, lat=41.0, lon=-99.2, feet=9000):
    flight = world.flight
    flight.has_been_airborne, flight.phase, flight.rules, flight.origin_ident = True, Phase.AIRBORNE, "IFR", "KXBB"
    flight.cleared_ft, flight.squawk = feet, "4321"
    return {**at(lat, lon, feet=feet, heading=270), **WIND}


def test_the_centre_works_the_approach_and_sends_the_flight_to_the_advisory_frequency(plains):
    world = plains("KXBB", "KXAA")
    inbound, centre = arriving(world), world.centre
    assert "radar contact" in world.says(centre, inbound, "check_in", None)
    assert world.flight.arrival.airport == "KXAA"
    said = []
    for lon, feet in ((-99.3, 8000), (-99.5, 6000), (-99.6, 5000), (-99.7, 4500), (-99.8, 3800), (-99.85, 3400), (-99.9, 3000)):
        said.append(world.hears(centre, {**at(41.0, lon, feet=feet), **WIND}, None, seconds=30))
    text = " / ".join(said)
    assert "cleared visual approach runway two seven" in text
    assert "radar service terminated, change to advisory frequency one two two decimal eight approved" in text
    assert "report I F R cancellation on this frequency" in text and "contact" not in text


def test_with_no_weather_known_the_centre_says_so_by_releasing_it(plains):
    world = plains("KXBB", "KXAA")
    inbound = {key: value for key, value in arriving(world, lon=-99.6).items() if not key.startswith("wx")}
    assert "frequency change approved" in world.says(world.centre, inbound, "check_in", None)


def test_the_flight_plan_is_closed_after_landing(plains):
    world = plains("KXBB", "KXAA")
    arriving(world)
    ctaf = world.db.station(CTAF, 41.0, -100.0)
    noted = world.engine.handle(Intent("cancel_ifr"), ctaf, ISSUE, PARKED)
    assert noted.text == "" and "cancel I F R with Plains Center on 127.500" in noted.note and world.flight.rules == "IFR"
    assert "Cancel IFR" in labels(world, world.centre, PARKED)
    assert world.says(world.centre, PARKED, "cancel_ifr", None) == f"{WHO}, Plains Center, I F R cancellation received, good day"
    assert world.flight.rules == "VFR"


# ---- cancelling, and a clearance in the air --------------------------------------------------------------------------


def test_cancelled_in_the_air_it_is_a_visual_flight_and_left_alone(plains):
    world = plains("KXBB", "KXAA")
    inbound, centre = arriving(world), world.centre
    world.says(centre, inbound, "check_in", None)
    high = {**inbound, "elevation_m": 19000 * 0.3048}
    assert world.says(centre, high, "cancel_ifr", None) == f"{WHO}, unable in class Alpha airspace, maintain I F R"
    said = world.says(centre, inbound, "cancel_ifr", None)
    assert said.endswith(
        "I F R cancellation received, radar service terminated, squawk one two zero zero, frequency change approved"
    )
    flight = world.flight
    assert (flight.rules, flight.squawk, flight.arrival, flight.cleared_ft) == ("VFR", "1200", None, None)
    for lon in (-99.4, -99.6, -99.8):
        assert world.hears(centre, {**at(41.0, lon, feet=4000), **WIND}, None, seconds=60) == ""
    assert world.says(centre, inbound, "cancel_ifr", None).endswith("you are V F R already")


def test_after_cancelling_an_emergency_is_still_brought_in(plains):
    world = plains("KXBB", "KXAA")
    inbound, centre = arriving(world, lon=-98.0), world.centre
    world.says(centre, inbound, "check_in", None)
    world.says(centre, inbound, "cancel_ifr", None)
    assert "mayday" in world.says(centre, inbound, "mayday", None, nature="engine")
    world.says(centre, inbound, "request_diversion", None, destination="KXBB")
    place = {**at(40.1, -99.3, feet=6000), **WIND}
    heard = " / ".join([world.says(centre, place, "request_descent", None), world.hears(centre, place, None)])
    assert "Deltaville Approach" in heard or "descend" in heard, heard


def test_outside_the_united_states_the_time_is_given_and_the_squawk_is_seven_thousand(plains):
    world = plains("KXBB", "ESXX")
    arriving(world)
    over = {**at(60.3, 15.0, feet=6000), **WIND}
    said = world.says(world.centers.on_frequency(128300, 60.3, 15.0), over, "cancel_ifr", None)
    assert "I F R flight cancelled at one two zero zero, squawk seven thousand, frequency change approved" in said


def test_a_tower_accepts_a_cancellation_only_in_visual_weather(plains):
    world = plains("KXAA", "KXBB")
    arriving(world)
    tower = tower_of(world)
    assert "below V F R minima, maintain I F R" in world.says(tower, DOWNWIND, "cancel_ifr", MURK)
    assert world.flight.rules == "IFR"
    assert world.says(tower, DOWNWIND, "cancel_ifr") == f"{WHO}, I F R cancellation received"
    assert "cleared to land" in world.says(tower, FINAL, "position_report", position="final")


def test_a_clearance_is_picked_up_in_the_air(plains):
    world = plains()
    centre = world.centre
    world.flight.has_been_airborne, world.flight.phase, world.flight.rules = True, Phase.AIRBORNE, "VFR"
    assert "say destination" in world.says(centre, CLIMBING, "request_clearance", None, flight_rules="IFR")
    said = world.says(centre, CLIMBING, "request_clearance", None, flight_rules="IFR", destination="KXBB", altitude=8000)
    assert ", radar contact, cleared to Deltaville airport via direct, climb and maintain eight thousand" in said
    flight = world.flight
    assert flight.rules == "IFR" and flight.cleared_ft == 8000 and f"squawk {' '.join(spoken(flight.squawk))}" in said
    assert flight.plan.destination == "KXBB"
    assert "you are cleared I F R to Deltaville already" in world.says(centre, CLIMBING, "request_clearance", None)


def test_a_flight_first_heard_in_the_cruise_is_cleared_already(plains):
    world = plains("KXBB", "ESXX")
    world.flight.has_been_airborne, world.flight.phase = True, Phase.AIRBORNE
    said = world.says(world.centre, {**CLIMBING, "elevation_m": 10000.0}, "request_clearance", None, flight_rules="IFR")
    assert said.endswith("you are cleared I F R to Fjordby already")


def spoken(digits: str) -> list[str]:
    from proatc import phraseology as say

    return say.digits(digits).split()


# ---- circuits --------------------------------------------------------------------------------------------------------

SIX_OUT, TWO_OUT, SHORT = (
    (40.0, -99.87, 1700.0, 270.0, False),
    (40.0, -99.93, 1200.0, 270.0, False),
    (40.0, -99.95, 900.0, 270.0, False),
)
JOINING = at(40.1, -100.1, feet=2500, heading=180)


def test_circuits_are_joined_flown_again_and_ended(plains):
    world = plains()
    tower = tower_of(world)
    assert "Join the circuit" in labels(world, tower, JOINING, ISSUE)
    said = world.says(tower, JOINING, "request_circuits", flight_rules="VFR")
    assert said.endswith("closed traffic approved, enter right downwind runway two seven, report downwind")
    for _ in range(2):  # every landing is a touch and go, without asking again
        assert "number one, report final" in world.says(tower, DOWNWIND, "position_report", position="downwind")
        assert "cleared touch and go" in world.says(tower, FINAL, "position_report", position="final")
        world.hears(tower, at(40.0, -100.0, feet=600, on_ground=True, speed=40.0))
        world.hears(tower, at(40.0, -100.03, feet=1200))
    assert world.says(tower, DOWNWIND, "request_full_stop").endswith("roger, full stop, report final runway two seven")
    assert "cleared to land" in world.says(tower, FINAL, "position_report", position="final")


def test_the_tower_extends_the_downwind_leg_and_calls_the_base_turn(plains):
    world = plains()
    tower = tower_of(world)
    world.says(tower, JOINING, "request_circuits", flight_rules="VFR")
    said = world.says(tower, with_traffic(DOWNWIND, SIX_OUT), "position_report", position="downwind")
    assert "extend downwind, number two, traffic on a" in said and said.endswith("I will call your base")
    assert world.hears(tower, with_traffic(at(40.02, -99.95, feet=1600, heading=90), SIX_OUT)) == ""
    turn = world.hears(tower, with_traffic(at(40.02, -99.9, feet=1600, heading=90), SHORT))
    assert "turn base, number two, follow the traffic" in turn and not world.flight.extended
    assert world.hears(tower, at(40.02, -99.9, feet=1600, heading=90)) == ""  # called once


def test_on_base_with_traffic_close_in_an_orbit_is_given_away_from_the_runway(plains):
    world = plains()
    tower = tower_of(world)
    base = at(40.02, -99.93, feet=1500, heading=180)
    said = world.says(tower, with_traffic(base, TWO_OUT), "position_report", position="base", flight_rules="VFR")
    assert "make one left three sixty" in said and said.endswith("report turning base")


def test_a_short_approach_an_extension_and_an_orbit_for_the_asking(plains):
    world = plains()
    tower = tower_of(world)
    world.says(tower, JOINING, "request_circuits", flight_rules="VFR")
    assert {"Full stop", "Short approach", "Extend downwind", "Orbit"} <= set(labels(world, tower, DOWNWIND, ISSUE))
    assert "unable short approach, traffic on a" in world.says(tower, with_traffic(DOWNWIND, SIX_OUT), "request_short_approach")
    assert "extended downwind approved" in world.says(tower, DOWNWIND, "request_extend_downwind")
    assert "short approach approved, runway two seven, cleared touch and go" in world.says(
        tower, DOWNWIND, "request_short_approach"
    )
    assert "right three sixty approved" in world.says(tower, DOWNWIND, "request_orbit", direction="right")
    assert world.flight.phase != Phase.LANDING_CLEARED  # cleared again when it is back
    close = at(40.0, -99.97, feet=800)
    assert "unable, continue approach" in world.says(tower, close, "request_orbit")


def test_taxi_back_begins_another_departure(plains):
    world = plains()
    tower = tower_of(world)
    world.says(tower, FINAL, "position_report", position="final", flight_rules="VFR")
    world.hears(tower, at(40.0, -99.985, feet=600, on_ground=True))
    assert "vacate the runway first" in world.says(tower, at(40.0, -99.99, feet=600, on_ground=True), "request_taxi_back")
    off = at(40.003, -99.99, feet=600, on_ground=True)
    assert "Taxi back" in labels(world, tower, off, ISSUE)
    assert "runway two seven" in world.says(tower, off, "request_taxi_back")
    assert "Ready for departure" in labels(world, tower, off, ISSUE) and not world.engine.flight.has_been_airborne
    assert "cleared for takeoff" in world.says(tower, off, "ready_for_departure")


def test_an_instrument_flight_gets_none_of_the_circuit_calls(plains):
    world = plains("KXAA", "KXBB")
    arriving(world)
    tower = tower_of(world)
    assert not {"Orbit", "Extend downwind", "Join the circuit"} & set(labels(world, tower, DOWNWIND, ISSUE))
    assert "approved" not in world.says(tower, DOWNWIND, "request_orbit")


def test_a_visual_flight_coming_in_in_bad_weather_is_answered_by_the_centre_that_works_the_airport(plains):
    """Before: with no tower at the airport the engine failed on the call, and nobody answered."""
    world = plains("KXBB", "KXAA")
    raw = {**arriving(world, lon=-99.8, feet=3000), "wx_visibility_sm": 2.0}
    world.flight.rules = None  # not said yet: the call says it
    said = world.says(world.centre, raw, "inbound", None, flight_rules="VFR")
    assert said == f"{WHO}, Plains Center, Smallville is I F R, say intentions"
