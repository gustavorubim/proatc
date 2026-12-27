"""What is out of the ordinary: go-arounds and the approach after one, a wind that turns, diversions, emergencies that
end, and an instruction the pilot calls before hearing. Each was once decided right on its own and wrong in its order."""

import dataclasses
import threading

import pytest

from proatc import atis, ifr, unheard
from proatc.atis import Issue
from proatc.centers import CenterIndex, parse_atc
from proatc.engine import KEPT_ON_THE_WAY, OF_THE_WAY_THERE, Engine, Flight, Phase
from proatc.flightplan import FlightPlan
from proatc.intents import Intent
from proatc.navdata import AirportDB, build_index
from proatc.navfix import NavFix
from proatc.procedures import NavaidNames, parse_cifp
from proatc.radio import AtisBroadcaster
from proatc.unusual import EVENTS, choose
from proatc.weather import Weather
from tests.test_ifr import APT, ATC, CIFP_EAST, CIFP_WEST, ISSUE, PLAN, at
from tests.test_next import with_traffic
from tests.test_vfr import FIELDS

FIXES = {"ALFAX": [(51.0, 0.0)], "BRAVO": [(51.0, 1.5)], "DELTA": [(51.0, 4.0)], "ECHOX": [(51.1, 5.8)]}
EASTERLY = Issue("D", Weather(wind_dir_true=90, wind_kt=22, qnh_hpa=1013), 1.0)
STAND = at(51.003, -1.0, feet=100, on_ground=True)
ON_THE_EAST_RUNWAY = (51.0, 5.35, 100.0, 270.0, True)
WITH_ALTERNATE = FlightPlan("EGXX", "LFXX", PLAN.route, 36000, source="simbrief", alternate="EGXX")


class World:
    """An engine on a small map, with what the pilot says, the controller's looks and a clock."""

    def __init__(self, folder, text: str, procedures: dict | None = None, centers=None, **options):
        atis.forget_runways()
        (folder / "apt.dat").write_text(text, encoding="utf-8")
        build_index(folder / "apt.dat", folder / "a.sqlite")
        self.db, self.centers, self.now = AirportDB(folder / "a.sqlite"), centers, 0.0
        found = procedures or {}
        self.engine = Engine(
            self.db, seed=1, procedures=lambda ident: found.get(ident, parse_cifp([])), centers=centers,
            clock=lambda: self.now, **options,
        )  # fmt: skip
        self.flight = self.engine.flight

    def says(self, station, raw, intent, issue=ISSUE, reads_back=True, **fields) -> str:
        reply = self.engine.handle(Intent(intent, **fields), station, issue, raw)
        self._read_back(reply, station, raw, issue, reads_back)
        return reply.text if reply else ""

    def hears(self, station, raw, issue=ISSUE, seconds=10.0, reads_back=True) -> str:
        self.now += seconds
        reply = self.engine.tick(station, issue, raw)
        self._read_back(reply, station, raw, issue, reads_back and reply is self.flight.pending)
        return reply.text if reply else ""

    def _read_back(self, reply, station, raw, issue, reads_back) -> None:
        if reads_back and reply and reply.expect:
            self.engine.handle(Intent.from_dict(self.engine._readback_intent(reply.expect)), station, issue, raw)


def ifr_world(folder, without: str = "", plan=PLAN, **options) -> World:
    """Westfield to Eastfield. `without` leaves out an Eastfield frequency by its name."""
    lines = [line for line in APT if not without or without not in line]
    procedures = {"EGXX": parse_cifp(CIFP_WEST), "LFXX": parse_cifp(CIFP_EAST)}
    options = {"navfix": NavFix(fixes=dict(FIXES)), **options}
    world = World(folder, "\n".join(lines), procedures, CenterIndex(parse_atc(ATC)), **options)
    world.engine.set_plan(plan)
    world.flight = world.engine.flight
    world.flight.origin_ident = "EGXX"
    return world


def cruise(lon, feet=36000, lat=51.0, heading=90):
    return at(lat, lon, feet=feet, heading=heading, speed=230)


@pytest.fixture
def en_route(tmp_path):
    def make(**options) -> World:
        world = ifr_world(tmp_path, **options)
        flight = world.flight
        flight.has_been_airborne, flight.phase, flight.rules = True, Phase.AIRBORNE, "IFR"
        flight.cleared_ft, flight.squawk = 36000, "4321"
        return world

    return make


@pytest.fixture
def visual(tmp_path):
    return World(tmp_path, FIELDS)


FINAL = at(40.0, -99.94, feet=1300, heading=270)
DOWNWIND = at(40.02, -100.0, feet=1600, heading=90)
SHORT_FINAL = at(40.0, -99.97, feet=800, heading=270)
ON_THE_RUNWAY = (40.0, -100.0, 600.0, 270.0, True)


def tower_of(world):
    return world.db.station(118300, 40.0, -100.0)


# ---- going around ---------------------------------------------------------------------------------------------------


def test_after_continue_approach_and_a_go_around_no_landing_clearance_is_given_unasked(visual):
    tower = tower_of(visual)
    said = visual.says(tower, with_traffic(FINAL, ON_THE_RUNWAY), "position_report", position="final", flight_rules="VFR")
    assert "cleared to land" not in said and visual.flight.awaiting_landing
    climbing = at(40.0, -100.01, feet=1100, heading=270)
    visual.says(tower, climbing, "going_around")
    assert not visual.flight.awaiting_landing
    assert "cleared to land" not in "".join(visual.hears(tower, climbing) for _ in range(6))
    assert "cleared to land" in visual.says(tower, FINAL, "position_report", position="final")  # the next approach


def test_the_tower_orders_a_second_go_around_when_the_runway_is_occupied_again(visual):
    tower = tower_of(visual)
    for _ in range(2):
        visual.says(tower, with_traffic(FINAL, ON_THE_RUNWAY), "position_report", position="final", flight_rules="VFR")
        assert "go around" in visual.hears(tower, with_traffic(SHORT_FINAL, ON_THE_RUNWAY))
        visual.says(tower, DOWNWIND, "position_report", position="downwind")


def on_final_with_the_tower(world):
    """Vectored to final at Eastfield and handed to the tower, with an aircraft on the runway."""
    approach, tower = world.db.station(124300, 51.0, 5.35), world.db.station(119100, 51.0, 5.35)
    world.flight.cleared_ft = 3000
    world.says(approach, at(51.0, 5.7, feet=3000, heading=270), "check_in")
    for lon in (5.65, 5.6, 5.55):
        world.hears(approach, at(51.0, lon, feet=(lon - 5.37) * 12084 + 100, heading=270), seconds=20)
    world.says(tower, with_traffic(at(51.0, 5.48, feet=1500, heading=270), ON_THE_EAST_RUNWAY), "check_in")
    return approach, tower


def test_a_go_around_ordered_on_an_instrument_approach_comes_with_a_level_and_a_frequency(en_route):
    world = en_route()
    approach, tower = on_final_with_the_tower(world)
    said = world.hears(tower, with_traffic(at(51.0, 5.385, feet=400, heading=270), ON_THE_EAST_RUNWAY))
    assert "go around, I say again, go around" in said
    assert "climb" in said and "contact Eastfield Approach" in said
    again = world.says(approach, at(51.0, 5.2, feet=3000, heading=270), "check_in")
    assert "contact" not in again and ("identified" in again or "turn" in again)  # not sent back to the tower


def test_a_go_around_where_there_is_no_approach_controller_is_answered_with_what_to_do_next(en_route):
    world = en_route(without="1055 ")
    tower = world.db.station(119100, 51.0, 5.35)
    world.says(tower, at(51.0, 5.75, feet=4000, heading=270), "check_in")
    said = world.says(tower, at(51.0, 5.43, feet=1000, heading=270), "going_around")
    assert "fly runway heading, climb" in said and "report final runway" in said


def test_a_touch_and_go_ends_and_the_next_landing_is_a_landing(visual):
    tower = tower_of(visual)
    visual.says(tower, FINAL, "request_touch_and_go", touch_and_go=True, flight_rules="VFR")
    rolling = {**at(40.0, -99.99, feet=600, on_ground=True), "groundspeed_ms": 40.0}
    visual.hears(tower, rolling)
    visual.hears(tower, at(40.0, -100.06, feet=1500, heading=270))
    assert not visual.flight.touch_and_go
    visual.says(tower, DOWNWIND, "position_report", position="downwind")
    assert "cleared to land" in visual.says(tower, FINAL, "position_report", position="final")


# ---- runways --------------------------------------------------------------------------------------------------------


def test_the_runway_is_changed_at_taxi_when_the_wind_has_turned_and_the_departure_with_it(tmp_path):
    world = ifr_world(tmp_path)
    delivery, ground = world.db.station(121900, 51.0, -1.0), world.db.station(121700, 51.0, -1.0)
    world.says(delivery, STAND, "request_clearance", flight_rules="IFR")
    assert (world.flight.runway, world.flight.sid) == ("27", "ALFA1A")
    said = world.says(ground, STAND, "request_taxi", issue=EASTERLY)
    assert "runway change, taxi to holding point runway zero niner" in said
    assert (world.flight.runway, world.flight.sid) == ("09", "ALFA2B")
    assert "Alfax two Bravo" in said


def test_no_takeoff_clearance_on_a_runway_the_wind_has_turned_against(tmp_path):
    world = ifr_world(tmp_path)
    delivery, ground = world.db.station(121900, 51.0, -1.0), world.db.station(121700, 51.0, -1.0)
    tower = world.db.station(118100, 51.0, -1.0)
    world.says(delivery, STAND, "request_clearance", flight_rules="IFR")
    world.says(ground, STAND, "request_taxi")
    said = world.says(tower, at(51.0005, -0.981, feet=100, on_ground=True), "ready_for_departure", issue=EASTERLY)
    assert "cleared for takeoff" not in said and "runway zero niner" in said


def test_a_change_of_runway_the_pilot_asked_for_changes_the_departure(tmp_path):
    world = ifr_world(tmp_path)
    delivery, ground = world.db.station(121900, 51.0, -1.0), world.db.station(121700, 51.0, -1.0)
    light = Issue("D", Weather(wind_dir_true=90, wind_kt=3, qnh_hpa=1013), 1.0)
    world.says(delivery, STAND, "request_clearance", flight_rules="IFR")
    world.says(ground, STAND, "request_runway", runway="09", issue=light)
    said = world.says(ground, STAND, "request_taxi", issue=light)
    assert "zero niner" in said and world.flight.sid == "ALFA2B"


# ---- an instruction decided and not yet heard -------------------------------------------------------------------------


def test_a_hand_off_the_pilot_called_before_hearing_is_given_again(en_route):
    world = en_route()
    world.engine.voiced = True
    center = world.centers.on_frequency(127500, 51.0, 0.5)
    world.says(center, cruise(0.5), "check_in")
    decided = world.hears(center, cruise(1.85), reads_back=False)
    assert "contact Eastland Control" in decided
    world.says(center, cruise(1.85), "request_descent", altitude=30000)
    later = [world.hears(center, cruise(1.85 + 0.002 * step, feet=30000)) for step in range(60)]
    assert any("contact Eastland Control" in said for said in later)


def test_a_hand_off_not_heard_still_stands_when_the_call_was_only_a_question(en_route):
    world = en_route()
    world.engine.voiced = True
    center = world.centers.on_frequency(127500, 51.0, 0.5)
    world.says(center, cruise(0.5), "check_in")
    world.hears(center, cruise(1.85), reads_back=False)
    decided = world.flight.pending
    world.says(center, cruise(1.85), "request_information", item="qnh", reads_back=False)
    assert world.flight.pending is decided and world.flight.next_frequency == "132.100"


def test_taking_back_a_decision_leaves_what_was_seen_meanwhile(en_route):
    flight = en_route().flight
    before = unheard.decided(flight)
    flight.descent_given, flight.cleared_ft = True, 24000
    decision = unheard.Unheard(before, flight)
    flight.seen_ft = 35900.0
    decision.take_back(flight)
    assert (flight.descent_given, flight.cleared_ft, flight.seen_ft) == (False, 36000, 35900.0)
    assert decision.put_back(flight) and flight.cleared_ft == 24000


def test_every_field_a_decision_may_change_is_a_field_of_the_flight():
    assert set(unheard.DECIDED) <= {field.name for field in dataclasses.fields(Flight)}


# ---- diversions -----------------------------------------------------------------------------------------------------


def test_every_field_of_a_flight_is_either_forgotten_or_kept_when_it_diverts():
    """A field added to `Flight` is put in one of the two lists knowingly, so that nothing of the old route is left."""
    names = [field.name for field in dataclasses.fields(Flight)]
    assert not set(OF_THE_WAY_THERE) & set(KEPT_ON_THE_WAY)
    assert sorted(OF_THE_WAY_THERE + KEPT_ON_THE_WAY) == sorted(names)


def test_a_diversion_by_name_is_to_the_airport_named_and_not_to_the_alternate_filed(en_route):
    world = en_route(plan=WITH_ALTERNATE)
    center = world.centers.on_frequency(127500, 51.0, 0.5)
    world.says(center, cruise(0.5), "check_in")
    assert "cleared to Eastfield" in world.says(center, cruise(0.5), "request_diversion", destination="Eastfield")
    assert world.flight.plan.destination == "LFXX"


def test_an_airport_nobody_knows_is_asked_about_and_not_taken_for_the_alternate(en_route):
    world = en_route(plan=WITH_ALTERNATE)
    center = world.centers.on_frequency(127500, 51.0, 0.5)
    said = world.says(center, cruise(0.5), "request_diversion", destination="Nowhere Regional")
    assert "four letter code" in said and world.flight.plan.destination == "LFXX"


def test_the_old_route_is_not_watched_after_a_diversion(en_route):
    world = en_route(plan=WITH_ALTERNATE)
    center = world.centers.on_frequency(132100, 51.0, 3.0)
    world.says(center, cruise(3.2), "check_in")
    for step in range(3):
        world.hears(center, cruise(3.2 + 0.01 * step))
    world.says(center, cruise(3.3, heading=180), "request_diversion", destination="EGXX")
    said = [world.hears(center, cruise(3.3, lat=51.0 - 0.02 * min(step, 14), feet=24000, heading=200)) for step in range(30)]
    assert not any("off your filed route" in each for each in said)
    assert world.flight.route_points in (None, [])


def test_a_diversion_over_high_ground_is_not_given_a_level_below_it(en_route, monkeypatch):
    world = en_route(plan=WITH_ALTERNATE)
    monkeypatch.setattr(world.engine.navfix, "grid_safe_ft", lambda lat, lon: 24600)
    center = world.centers.on_frequency(127500, 51.0, 0.5)
    world.says(center, cruise(0.5), "request_diversion", destination="EGXX")
    assert world.flight.cleared_ft == 25000


# ---- emergencies, visual flights, and the rest ------------------------------------------------------------------------


def test_the_code_from_before_is_given_back_when_an_emergency_is_cancelled(en_route):
    world = en_route()
    center = world.centers.on_frequency(127500, 51.0, 0.5)
    world.says(center, cruise(0.5), "check_in")
    world.says(center, cruise(0.5), "pan_pan")
    said = world.says(center, cruise(0.5), "cancel_emergency")
    assert "squawk four three two one" in said and world.flight.squawk == "4321" and not world.flight.emergency


def test_a_visual_departure_is_not_given_an_instrument_climb(visual):
    ground, tower = visual.db.station(121700, 51.0, -1.0), visual.db.station(118100, 51.0, -1.0)
    radar = visual.db.station(124300, 51.0, -1.0)
    visual.says(ground, at(51.002, -1.0, feet=100, on_ground=True), "request_clearance", flight_rules="VFR")
    climbing = at(51.0, -1.1, feet=1500, heading=270)
    visual.hears(tower, climbing)
    said = visual.says(radar, climbing, "check_in")
    assert said and "climb" not in said and "altitude" not in visual.hears(radar, climbing)


def test_a_visual_flight_checking_in_miles_out_is_told_how_to_join_and_not_cleared_to_land(visual):
    said = visual.says(tower_of(visual), at(40.0, -99.75, feet=2500, heading=270), "check_in", flight_rules="VFR")
    assert said and "cleared to land" not in said


def test_an_airport_with_approach_and_no_tower_releases_to_the_advisory_frequency(en_route):
    world = en_route(without="Eastfield Tower")
    approach = world.db.station(124300, 51.0, 5.35)
    world.flight.cleared_ft = 5000
    said = [world.says(approach, at(51.02, 6.0, feet=4000, heading=265), "check_in")]
    for step in range(12):
        lon = 5.95 - 0.04 * step
        said.append(world.hears(approach, at(51.0, lon, feet=max(600, (lon - 5.37) * 12084), heading=270), seconds=60))
    assert any("change to advisory frequency approved" in each or "frequency change approved" in each for each in said)


def test_no_direct_to_a_waypoint_behind(en_route):
    world = en_route()
    center = world.centers.on_frequency(132100, 51.0, 3.0)
    world.says(center, cruise(3.0), "check_in")
    said = world.says(center, cruise(3.0), "request_direct", fix="ALFAX")
    assert "unable direct" in said and "behind you" in said and world.flight.direct_to is None
    assert "direct Delta" in world.says(center, cruise(3.0), "request_direct", fix="DELTA")


def test_no_low_altitude_alert_while_going_around(en_route):
    world = en_route()
    _, tower = on_final_with_the_tower(world)
    world.hears(tower, with_traffic(at(51.0, 5.385, feet=400, heading=270), ON_THE_EAST_RUNWAY))
    said = [world.hears(tower, at(51.0, 5.36 - 0.01 * step, feet=450 + 120 * step, heading=270)) for step in range(8)]
    assert not any("low altitude" in each or "check your level" in each for each in said)


def test_the_summary_waits_for_a_change_being_made(en_route):
    world = en_route()
    read = threading.Event()
    with world.engine.lock:
        thread = threading.Thread(target=lambda: (world.engine.summary(), read.set()))
        thread.start()
        assert not read.wait(0.2)
    thread.join(5)
    assert read.is_set()


def test_the_place_a_navaid_is_named_after_is_not_said_with_it(tmp_path):
    (tmp_path / "Custom Data").mkdir()
    row = "3 30.338889 -81.510000 20 11450 130 -4.0 CRG ENRT K7 CRAIG (JACKSONVILLE) VORTAC"
    for name in ("Custom Data/earth_nav.dat", "Resources/default data/earth_nav.dat"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(row, encoding="utf-8")
    assert NavaidNames(tmp_path).name("CRG", 30.3, -81.5) == "Craig"


def test_the_same_flight_has_the_same_events_every_time():
    assert choose(1, "EGLL", "LIRF")[1] == choose(1, "EGLL", "LIRF")[1]
    drawn = {event for number in range(300) for event in choose(number, "EGLL", "LIRF")[1]}
    assert drawn == set(EVENTS)


def test_the_tower_waits_for_a_runway_still_to_be_crossed(tmp_path, monkeypatch):
    world = ifr_world(tmp_path)
    delivery, ground = world.db.station(121900, 51.0, -1.0), world.db.station(121700, 51.0, -1.0)
    tower = world.db.station(118100, 51.0, -1.0)
    world.says(delivery, STAND, "request_clearance", flight_rules="IFR")
    world.says(ground, STAND, "request_taxi")
    monkeypatch.setattr(world.engine, "_still_to_cross", lambda *given: True)
    short_of_it = at(51.0005, -0.99, feet=100, on_ground=True)
    assert "cleared for takeoff" not in world.says(tower, short_of_it, "ready_for_departure")


def test_a_go_around_is_always_answered_with_a_level_and_who_to_call(en_route):
    world = en_route()
    _, tower = on_final_with_the_tower(world)
    reply = ifr.go_around(world.engine, tower, "Golf Alfa Bravo Charlie Delta")
    assert "altitude" in reply.expect and reply.expect["frequency"] == "124.300"


def test_a_call_not_yet_said_is_said_when_the_other_controller_on_the_frequency_answers_there(en_route):
    """Two controllers on one frequency: which of them the app takes it for changes as the aircraft flies on."""
    world = en_route()
    world.engine.voiced = True
    center = world.centers.on_frequency(127500, 51.0, 0.5)
    world.says(center, cruise(0.5), "check_in")
    world.hears(center, {**cruise(1.85), "com1_khz": 127500}, reads_back=False)
    reply = world.flight.pending
    radio = AtisBroadcaster.__new__(AtisBroadcaster)
    radio.engine, radio._unsaid = world.engine, (center.key, reply)
    elsewhere = world.db.station(124300, 51.0, 5.35)
    assert radio._still_to_say(elsewhere) is None and radio._unsaid  # another frequency: kept for when it is tuned again
    assert radio._still_to_say(dataclasses.replace(elsewhere, khz=127500)) is reply


def test_no_low_altitude_alert_from_approach_while_an_aircraft_goes_around(en_route):
    """Before: approach, called while the aircraft was still sinking, said "low altitude alert"."""
    world = en_route()
    approach, tower = on_final_with_the_tower(world)
    low = {**at(51.0, 5.385, feet=400, heading=270), "vs_fpm": -700.0}
    assert "go around" in world.hears(tower, with_traffic(low, ON_THE_EAST_RUNWAY))
    world.flight.contacted.add(approach.key)
    still_sinking = {**at(51.0, 5.38, feet=350, heading=270), "vs_fpm": -600.0}
    assert "low altitude" not in world.hears(approach, still_sinking, seconds=2)


def test_a_beacons_name_cut_short_in_the_data_is_not_said_with_half_a_bracket(tmp_path):
    """Before: "Green Hill (Westf". The sim's file cuts long names."""
    folder = tmp_path / "Resources" / "default data"
    folder.mkdir(parents=True)
    row = "3 51.000000 1.000000 1880 11080 130 -7.0 GHL ENRT ZZ GREEN HILL (WESTF"
    (folder / "earth_nav.dat").write_text(f"I\n1150 Version\n\n{row}\n99\n", encoding="utf-8")
    assert NavaidNames(tmp_path).name("GHL", 51.0, 1.0) == "Green Hill"
