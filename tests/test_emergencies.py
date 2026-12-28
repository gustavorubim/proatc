"""Emergencies and changes of plan: what is offered and what is asked, the fuel and the people, a radio that fails, holds
and new routes on the way, a diversion by the arrival that leads in, and a visual approach asked of the centre."""

import pytest

from proatc import answers, emergency, holding, ifr, questions, reroute
from proatc.flightplan import FlightPlan
from proatc.intents import Intent, in_words, parse_json
from proatc.navfix import MSA_AIRPORT, Hold, NavFix
from proatc.procedures import Leg
from proatc.routemap import route_points
from proatc.weather import Cloud, Weather
from tests.test_backtrack import THRESHOLD_27L, TOWER, airport, jet
from tests.test_gate import ISSUE as GATE_ISSUE
from tests.test_ifr import CALLSIGN, ISSUE
from tests.test_realism import ground_world, taxiing
from tests.test_unusual import FIXES, cruise, en_route  # noqa: F401 - a fixture


@pytest.fixture
def flying(en_route):  # noqa: F811
    """A flight in the cruise that has checked in with the centre it is under."""

    def make(lon=1.0, **options):
        world = en_route(**options)
        station = world.centers.on_frequency(127500 if lon < 2 else 132100, 51.0, lon)
        world.says(station, cruise(lon), "check_in")
        return world, station

    return make


# ---- what was said ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "found"),
    [
        ("engine failure, two hours thirty fuel, one hundred and fifty souls on board", ("engine", 150, 150)),
        ("due to a sick passenger, 2.5 hours fuel remaining", ("medical", 150, None)),
        ("fuel remaining forty five minutes, 4 on board", (None, 45, 4)),
        ("we have one fifty persons on board and three hours of fuel", (None, 180, 150)),
        ("two and a half hours, 88 people", (None, 150, 88)),
        ("Speedbird one two three, two hours fuel remaining", (None, 120, None)),
        ("request hold at BIBAX for ten minutes", (None, 10, None)),
        ("mayday, loss of cabin pressure, emergency descent", ("descent", None, None)),
        ("smoke in the cockpit", ("fire", None, None)),
        ("request descent flight level two four zero", (None, None, None)),
        ("ready to proceed", (None, None, None)),
    ],
)
def test_the_trouble_the_fuel_and_the_people_are_read_from_the_words(words, found):
    said = emergency.said(words)
    assert (said.get("nature"), said.get("minutes"), said.get("people")) == found
    intent = in_words(Intent("mayday"), words)
    assert (intent.nature, intent.minutes, intent.people) == found


def test_what_a_click_carries_is_checked_like_everything_else():
    clean = Intent.from_dict({"intent": "report_details", "nature": "weather", "minutes": 130, "people": 12})
    assert (clean.nature, clean.minutes, clean.people) == ("weather", 130, 12)
    wrong = Intent.from_dict({"intent": "report_details", "nature": "<b>", "minutes": -4, "people": True, "route": 7})
    assert (wrong.nature, wrong.minutes, wrong.people, wrong.route) == (None, None, None, None)
    assert parse_json('{"intent": "request_reroute", "route": "bibax dct J45, romok"}').route == "BIBAX J45 ROMOK"


def test_fuel_left_is_what_the_engines_burn_now():
    assert emergency.fuel_left_min({"fuel_kg": 7200.0, "fuel_flow_kg_s": [0.5, 0.5, 0.0]}) == 120
    for nothing in ({}, {"fuel_kg": 500.0, "fuel_flow_kg_s": [0.0]}, {"fuel_kg": 500.0}, {"fuel_flow_kg_s": [1.0]}):
        assert emergency.fuel_left_min(nothing) is None
    assert emergency.particulars(None, {"fuel_kg": 7700.0, "fuel_flow_kg_s": [1.0]}) == "two hours fuel remaining"


# ---- declared --------------------------------------------------------------------------------------------------------


def test_a_mayday_in_the_air_is_offered_the_nearest_airport_that_will_do(flying):
    world, west = flying(0.0)
    said = world.says(west, cruise(0.2, 20000), "mayday", nature="engine")
    assert said == (
        f"{CALLSIGN}, roger mayday, engine failure, squawk seven seven zero zero, nearest suitable airport Westfield, "
        "at your six o'clock, four five miles, longest runway two thousand seven hundred metres, say intentions"
    )
    assert world.flight.offered == "EGXX"
    cleared = world.says(west, cruise(0.2, 20000), "request_diversion", reads_back=False)
    assert "cleared to Westfield" in cleared and "heading" in cleared
    told = world.engine.handle(
        Intent.from_dict(world.engine._readback_intent(world.flight.pending.expect)), west, ISSUE, cruise(0.2, 20000)
    )
    assert told.text.endswith("when able say fuel remaining and persons on board")
    assert world.flight.question.kind == "details"
    assert "emergency services" in world.says(west, cruise(0.2, 20000), "report_details", minutes=90, people=4)
    assert (world.flight.fuel_min, world.flight.people, world.flight.question) == (90, 4, None)


def test_a_mayday_that_names_the_airport_is_cleared_there_at_once(flying):
    world, west = flying(0.0)
    said = world.says(west, cruise(0.2, 20000), "mayday", destination="EGXX", nature="medical")
    assert "roger mayday, medical emergency, squawk seven seven zero zero, cleared to Westfield" in said
    assert world.flight.plan.destination == "EGXX" and world.flight.emergency == "mayday"


def test_an_emergency_descent_is_given_a_floor_and_is_not_sent_back_up(flying, monkeypatch):
    world, west = flying(1.0)
    monkeypatch.setattr(ifr, "safe_floor_ft", lambda engine, raw: 11300)
    said = world.says(west, cruise(1.0, 33000), "mayday", nature="pressurisation", reads_back=False)
    assert "pressurisation failure" in said and "descent approved, not below flight level one two zero" in said
    assert world.flight.pending is None and world.flight.cleared_ft == 12000
    down = cruise(1.05, 12000)
    assert not any("climb" in world.hears(west, down) for _ in range(30))


def test_a_strip_too_short_for_the_aircraft_is_not_offered(flying):
    world, west = flying(0.0)
    raw = {**cruise(0.2, 20000), "aircraft_type": "B744"}
    need = emergency.LANDING_NEEDS_M["heavy"]
    assert emergency.suitable(world.engine, {**raw, "aircraft_type": "C172"})[1].ident == "EGXX"
    longest = max(runway.length_m for runway in world.db.airport("EGXX").runways)
    assert longest > need  # this one will do
    emergency_needs = dict(emergency.LANDING_NEEDS_M, heavy=longest + 100)
    original, emergency.LANDING_NEEDS_M = emergency.LANDING_NEEDS_M, emergency_needs
    try:
        assert emergency.suitable(world.engine, raw) is None
        assert "nearest" not in world.says(west, raw, "mayday")
        assert "no suitable airport" in world.says(west, raw, "request_diversion", destination="nearest")
    finally:
        emergency.LANDING_NEEDS_M = original


def test_minimum_fuel_is_no_emergency_and_leaves_no_hold(flying):
    world, west = flying(1.0)
    assert "hold" in world.says(west, cruise(1.0), "request_hold")
    said = world.says(west, cruise(1.0), "minimum_fuel")
    assert "roger minimum fuel, holding cancelled" in said and world.flight.hold is None
    assert world.flight.emergency is None and world.flight.squawk == "4321"
    world.engine.holding = "always"
    assert not holding.wanted(world.engine, ifr.Arrival("LFXX", "27", "I L S", 2500, 270, (51.0, 5.37)))


def test_little_fuel_left_is_asked_about_and_affirm_declares_it(flying):
    world, west = flying(1.0)
    world.says(west, cruise(1.0), "request_diversion", destination="EGXX")
    said = world.says(west, cruise(1.0), "report_details", nature="weather", minutes=20)
    assert said.endswith("confirm you are declaring minimum fuel")
    assert "roger minimum fuel" in world.says(west, cruise(1.0), "affirm") and world.flight.minimum_fuel


# ---- the transponder -------------------------------------------------------------------------------------------------


def test_seven_seven_zero_zero_set_in_silence_is_asked_about_once(flying):
    world, west = flying(1.0)
    raw = {**cruise(1.0), "squawk": 7700}
    said = [world.hears(west, raw) for _ in range(6)]
    assert [text for text in said if text] == [f"{CALLSIGN}, observe you squawking seven seven zero zero, say intentions"]
    calls = questions.calls(world.engine, west, None, raw, "")
    assert [call["label"] for call in calls] == ["Declare an emergency", "Set in error"]
    assert world.says(west, raw, "negative") == f"{CALLSIGN}, roger, squawk four three two one"
    assert world.flight.emergency is None


def test_a_declared_emergency_and_a_code_still_set_after_it_are_not_asked_about(flying):
    world, west = flying(1.0)
    raw = {**cruise(1.0), "squawk": 7700}
    world.says(west, raw, "mayday")
    assert not any("observe" in world.hears(west, raw) for _ in range(4))
    world.says(west, raw, "cancel_emergency")
    assert not any("observe" in world.hears(west, raw) for _ in range(4))


def test_an_aircraft_without_a_radio_is_sent_its_way_and_never_asked_to_read_back(flying):
    world, east = flying(3.0)
    raw = {**cruise(3.0), "squawk": 7600}
    said = [world.hears(east, raw, reads_back=False) for _ in range(3)]
    assert any("radio failure observed, if you read, squawk ident" in text for text in said)
    assert world.engine.summary()["radio_failure"]
    seen = world.hears(east, {**raw, "ident": 1}, reads_back=False, seconds=1.0)
    assert "ident observed" in seen
    # The descent and the hand-off come on their own; the approach controller takes it without a call.
    heard = list(said)
    for step in range(60):
        lon = 3.0 + step * 0.03
        heard.append(world.hears(east, {**cruise(lon, 36000 if step < 20 else 16000), "squawk": 7600}, reads_back=False))
    words = " | ".join(text for text in heard if text)
    assert "descend" in words and "contact Eastfield Approach" in words and "I say again" not in words
    approach = world.db.station(124300, 51.0, 5.0)
    near = {**cruise(4.9, 9000), "squawk": 7600}
    first = [world.hears(approach, near, reads_back=False, seconds=5.0) for _ in range(6)]
    assert any(text for text in first) and world.flight.arrival is not None


def test_a_call_from_it_ends_the_radio_failure_and_gives_its_code_back(flying):
    world, west = flying(1.0)
    raw = {**cruise(1.0), "squawk": 7600}
    for _ in range(3):
        world.hears(west, raw)
    assert world.flight.no_radio
    said = world.says(west, raw, "radio_check")
    assert said == f"{CALLSIGN}, reading you five, squawk four three two one" and not world.flight.no_radio
    assert not any("radio failure" in world.hears(west, raw) for _ in range(4))  # still turning the knobs


# ---- holds on the way ------------------------------------------------------------------------------------------------


def test_a_hold_at_a_waypoint_of_the_route_with_a_time_for_the_further_clearance(flying):
    world, west = flying(0.5)
    raw = {**cruise(0.5), "zulu_seconds": 12 * 3600.0}
    said = world.says(west, raw, "request_hold", fix="BRAVO", minutes=10)
    assert said.startswith(
        f"{CALLSIGN}, hold west of Bravo, inbound track zero niner zero, right turns, one and a half minute legs, "
        "maintain flight level three six zero, expect further clearance at one two"
    )
    assert world.engine.summary()["holding"] == "BRAVO"
    holding_at = cruise(1.45)
    quiet = [world.hears(west, holding_at, seconds=60.0) for _ in range(10)]
    assert not any(quiet)
    later = [world.hears(west, holding_at, seconds=60.0) for _ in range(12)]
    out = next(text for text in later if text)
    assert out == f"{CALLSIGN}, holding cancelled, route direct Delta, rest of route unchanged"
    assert world.flight.hold is None and world.flight.direct_to == "DELTA"


def test_a_published_hold_is_given_as_published_and_lasts_until_the_pilot_is_ready(flying):
    navfix = NavFix(fixes=dict(FIXES), holds={"BRAVO": [Hold("BRAVO", "ENRT", 180.0, "L", 1.0, 10000, 45000, 265)]})
    world, west = flying(0.5, navfix=navfix)
    said = world.says(west, cruise(0.5), "request_hold")
    assert "hold north of Bravo as published" in said
    longer = [world.hears(west, cruise(1.45), seconds=120.0) for _ in range(25)]
    assert [text for text in longer if text] and all("ready to proceed" in text for text in longer if text)
    out = world.says(west, cruise(1.45), "cancel_hold")
    assert out == f"{CALLSIGN}, roger, holding cancelled, route direct Delta, rest of route unchanged"


def test_no_hold_at_a_waypoint_nobody_knows(flying):
    world, west = flying(0.5)
    assert "unable holding" in world.says(west, cruise(0.5), "request_hold", fix="QWERT")
    assert world.flight.hold is None


# ---- routes ----------------------------------------------------------------------------------------------------------

MORE = {**FIXES, "TOBAK": [(51.5, 2.5)], "ROMOK": [(50.6, 3.2)], "FARFX": [(54.8, 1.0)]}


def test_direct_to_a_waypoint_off_the_route_and_back_to_the_route(flying):
    world, west = flying(0.5, navfix=NavFix(fixes=dict(MORE)))
    said = world.says(west, cruise(0.5), "request_direct", fix="TOBAK")
    assert said == f"{CALLSIGN}, route direct Tobak, then direct Delta, rest of route unchanged"
    assert [name for name, _, _ in world.engine.route()] == ["TOBAK", "DELTA"] and world.flight.direct_to == "TOBAK"
    assert world.flight.plan.destination == "LFXX"


def test_a_waypoint_that_leads_nowhere_near_the_destination_is_turned_down(flying):
    world, west = flying(0.5, navfix=NavFix(fixes=dict(MORE)))
    before = world.engine.route()
    said = world.says(west, cruise(0.5), "request_direct", fix="FARFX")
    assert "unable direct Farfx" in said and world.engine.route() == before
    calls = questions.calls(world.engine, west, None, cruise(0.5), "")
    assert [call["label"] for call in calls] == ["Continue as filed"]


def test_a_new_route_read_by_the_pilot(flying):
    world, west = flying(0.5, navfix=NavFix(fixes=dict(MORE)))
    said = world.says(west, cruise(0.5), "request_reroute", route="TOBAK ROMOK DELTA")
    assert said == f"{CALLSIGN}, cleared to Eastfield via direct Tobak, Romok, Delta, then as filed"
    said = world.says(west, cruise(0.5), "request_reroute", route="TOBAK ROMOK LFXX")
    assert said == f"{CALLSIGN}, cleared to Eastfield via direct Tobak, Romok, then direct Eastfield"
    assert world.flight.plan.route == ["TOBAK", "ROMOK"]
    said = world.says(west, cruise(0.5), "request_reroute", route="TOBAK QWERT")
    assert "is not known here, say the route you request again" in said and world.flight.plan.route == ["TOBAK", "ROMOK"]
    assert "say the route you request" in world.says(west, cruise(0.5), "request_reroute")


# ---- diversions ------------------------------------------------------------------------------------------------------


def test_a_diversion_from_far_out_is_by_the_arrival_that_leads_in(flying, monkeypatch):
    monkeypatch.setattr(answers, "weather_at", lambda engine, airport, raw: ISSUE.weather)
    plan = FlightPlan("LFXX", "EGXX", ["DELTA", "BRAVO"], 36000, source="simbrief", alternate="LFXX")
    world, west = flying(1.0, plan=plan)
    said = world.says(west, cruise(1.0), "request_diversion", destination="LFXX", reads_back=False)
    assert "cleared to Eastfield, via direct Delta, Delta one Echo arrival, maintain flight level three six zero" in said
    assert (world.flight.plan.star, world.flight.direct_to) == ("DELT1E", "DELTA")
    told = world.engine.handle(Intent("readback", altitude=36000), west, None, cruise(1.0))
    assert "expect I L S approach runway two seven" in told.text
    assert told.text.endswith("say the reason for your diversion and fuel remaining")
    raw = {**cruise(1.0), "fuel_kg": 7200.0, "fuel_flow_kg_s": [1.0]}
    calls = questions.calls(world.engine, west, None, raw, "")
    assert calls[0]["text"] == "due weather, two hours fuel remaining"
    assert world.says(west, raw, "report_details", nature="weather", minutes=120) == f"{CALLSIGN}, roger"


@pytest.mark.parametrize("trouble", [None, "mayday"])
def test_a_flight_the_centre_diverts_still_comes_from_where_it_took_off(flying, trouble):
    """The plan card showed the airport it was no longer going to as the departure."""
    world, west = flying(1.0, plan=FlightPlan("EHXX", "EGXX", [], 36000))
    if trouble:
        world.says(west, cruise(1.0), trouble)
    world.says(west, cruise(1.0), "request_diversion", destination="LFXX")
    assert (world.flight.plan.origin, world.flight.plan.destination) == ("EHXX", "LFXX")
    # Diverted once more: still from there, and not from the first alternate.
    world.says(west, cruise(1.2), "request_diversion", destination="EGXX")
    assert (world.flight.plan.origin, world.flight.plan.destination) == ("EHXX", "EGXX")


def test_without_a_plan_a_diverted_flight_comes_from_where_it_was_seen_to_leave(flying):
    world, west = flying(1.0, plan=None)
    world.says(west, cruise(1.0), "request_diversion", destination="LFXX")
    assert (world.flight.plan.origin, world.flight.plan.destination) == ("EGXX", "LFXX")


def test_a_return_from_the_centre_is_drawn_from_where_the_flight_turned_back(flying):
    world, west = flying(1.0)
    world.says(west, cruise(1.0), "mayday")
    world.says(west, cruise(1.0), "request_return")
    assert (world.flight.plan.origin, world.flight.plan.destination) == ("EGXX", "EGXX")
    points = route_points(world.engine, cruise(0.8))
    assert [(point[0], point[3]) for point in points] == [("", "start"), ("EGXX", "airport")]
    assert points[0][1:3] == (51.0, 1.0)  # and not where the aircraft is by now
    world.engine.set_plan(FlightPlan("EGXX", "LFXX", [], 36000))
    assert route_points(world.engine, cruise(0.8))[0][0] == "EGXX"


def test_in_an_emergency_the_way_there_is_a_heading(flying):
    world, west = flying(1.0)
    world.says(west, cruise(1.0), "pan_pan")
    said = world.says(west, cruise(1.0), "request_diversion", destination="LFXX")
    assert "heading" in said and "arrival" not in said


# ---- the visual approach ---------------------------------------------------------------------------------------------


def test_a_visual_approach_asked_of_the_centre_is_passed_to_approach(flying):
    world, east = flying(3.0)
    said = world.says(east, cruise(3.0), "request_visual")
    assert said == f"{CALLSIGN}, roger, visual approach request passed to approach"
    approach = world.db.station(124300, 51.0, 5.0)
    world.says(approach, cruise(4.8, 9000), "check_in")
    assert world.flight.arrival.approach == "visual" and not world.flight.arrival.unavailable


def test_and_turned_down_where_the_weather_rules_it_out(flying, monkeypatch):
    world, east = flying(3.0)
    low = Weather(wind_dir_true=270, wind_kt=8, qnh_hpa=1009, clouds=[Cloud(1.0, 800)])
    monkeypatch.setattr(answers, "weather_at", lambda engine, airport, raw: low)
    said = world.says(east, cruise(3.0), "request_visual")
    assert "unable visual approach due weather at Eastfield" in said and world.flight.requested_approach is None


def test_the_emergency_is_flown_with_no_speeds_and_the_shortest_final(flying):
    world, east = flying(3.0)
    world.says(east, cruise(3.0), "mayday")
    approach = world.db.station(124300, 51.0, 5.0)
    world.says(approach, cruise(4.8, 9000), "check_in")
    assert world.flight.arrival.speed_free and world.flight.arrival.join_rank == 0


# ---- found by the sweep of unusual flights ---------------------------------------------------------------------------


@pytest.mark.parametrize("meant", ["lfxx", "EASTFIELD"])
def test_the_airport_offered_is_the_one_meant_by_its_code_or_its_name(flying, monkeypatch, meant):
    world, east = flying(3.0)
    world.flight.offered = "LFXX"
    monkeypatch.setattr(world.engine, "_destination_airport", lambda said: None)  # its code or name not enough by itself
    assert "cleared to Eastfield" in world.says(east, cruise(3.0), "request_diversion", destination=meant)


def test_an_arrival_that_begins_too_low_for_the_aircraft_is_not_joined():
    here, at = (51.0, 0.0), (51.0, 0.8)  # 30 miles
    leg = lambda feet, kind="": [(Leg("ALPHA", kind, feet), at)]  # noqa: E731
    assert reroute._gets_down(20000, here, at, leg(14000))
    assert not reroute._gets_down(36000, here, at, leg(14000))
    assert reroute._gets_down(36000, here, at, leg(14000, "+"))  # at or above
    later = [*leg(None), (Leg("BRAVO", "", 14000), (51.0, 1.0))]  # the second waypoint, 38 miles out
    assert not reroute._gets_down(36000, here, at, later)


def test_a_sector_altitude_the_data_does_not_have_is_not_a_height():
    nothing = NavFix(msa={"ZKPY": 99900}, sectors={"ZKPY": [(MSA_AIRPORT, "ZKPY", ((0, 99900, 25),))]})
    assert nothing.airport_safe_ft("ZKPY") is None
    assert nothing.sector_safe_ft("ZKPY", (39.2, 125.7), [(39.3, 125.7)]) is None


def test_lined_up_on_another_runway_than_its_own_is_no_takeoff_clearance(tmp_path):
    db, engine = airport(tmp_path)
    tower = db.station(TOWER, 51.0, -1.0)
    on_27l = jet(*THRESHOLD_27L, heading=270.0)
    engine.flight.runway = "27R"
    said = engine.handle(Intent("ready_for_departure"), tower, GATE_ISSUE, on_27l).text
    assert "runway change, taxi to holding point runway two seven right" in said and "cleared for takeoff" not in said
    assert "hold short runway two seven left" not in said  # it stands on it


@pytest.mark.parametrize("off_nm", [0.0, 0.003], ids=["on the centreline", "five metres from it"])
def test_sent_to_another_runway_an_aircraft_is_told_to_cross_the_one_it_stands_on(tmp_path, monkeypatch, off_nm):
    """Before: it was told to hold short of the runway it was on. The first fix left out an aircraft exactly on the
    centreline."""
    _, engine, ground = ground_world(tmp_path)
    engine.flight.runway = "27R"
    monkeypatch.setattr(engine, "_offset_nm", lambda *_, **__: off_nm)
    said = engine.handle(Intent("request_taxi"), ground, ISSUE, taxiing(51.0)).text
    assert "cross runway zero niner right" in said and "hold short" not in said
    assert engine.flight.crossings == []
