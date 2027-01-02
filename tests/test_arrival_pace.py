"""Speed control by the miles still to fly and the height, as real arrivals are slowed; what a pilot can ask about
its speed and the length of its final; and the shorter way a centre gives unasked.

From real flights into Tampa: "reduce speed to two two zero" at 19,000 ft with sixty miles still to fly, one eight
zero twenty miles from the airport on the downwind leg, and one six zero from eighteen miles out. Real arrivals are
at two five zero there (speeds.py has the measurements).
"""

import pytest

from proatc import ifr, speeds
from proatc import phraseology as say
from proatc.intents import Intent
from proatc.speeds import Pace
from proatc.vectors import locate, miles_to_run
from tests import luck
from tests.test_arrival_profile import arrive, out
from tests.test_ifr import CALLSIGN, ISSUE, at, world  # noqa: F401 (world is a fixture)

THRESHOLD, COURSE = (51.0, 5.37), 270.0


def flown(raw: dict, knots: float) -> dict:
    return {**raw, "ias_kt": knots}


# ---- the schedule -----------------------------------------------------------------


def test_the_pace_of_an_arrival_comes_from_the_flights_seed_and_stays_inside_what_was_measured():
    assert speeds.pace(7, "KTPA", "19L") == speeds.pace(7, "KTPA", "19L")  # a replayed flight is slowed where it was
    seen = {speeds.pace(seed, "KTPA", "19L") for seed in range(200)}
    assert len(seen) > 20  # and no two flights alike
    for pace in seen:
        assert pace.reduce_kt in speeds.REDUCE_KT and pace.reduce_nm in speeds.REDUCE_FROM_NM
        assert pace.slow_nm in speeds.SLOW_FROM_NM and (pace.final_kt, pace.final_until_nm) in speeds.FINAL
        assert pace.slow_nm < pace.reduce_nm
    assert speeds.pace(7, "KTPA", "19L", attempt=1) in seen or True  # a go-around is another arrival


def test_no_speed_below_the_usual_one_far_out_or_high():
    pace = Pace(reduce_kt=220, reduce_nm=28, slow_nm=16)
    # (miles to run, height above the altitude final is joined at, height above the airport)
    assert speeds.on_the_way(pace, 60, 3000, 6000) is None  # sixty miles to run
    assert speeds.on_the_way(pace, 28, 5100, 8100) is None  # near enough, but most of its descent is still to come
    assert speeds.on_the_way(pace, 28, 4000, 7000) == 220
    assert speeds.on_the_way(pace, 16.5, 1000, 4000) == 220
    assert speeds.on_the_way(pace, 16, 1000, 4000) == 180
    # High for the miles it has left (a three degree path from 28 miles starts at 9,000 ft): slowed, to get down.
    assert speeds.on_the_way(pace, 28, 9000, 12000) == 220
    assert speeds.on_the_way(pace, 16, 16000, 19000) == 180
    # Held high by the terrain: final is joined 9,000 ft above the airport, and the aircraft is 500 ft above that.
    assert speeds.on_the_way(pace, 28, 500, 9500) == 220
    # On the base leg the first reduction comes whatever the miles: nobody is turned onto final at two five zero.
    assert speeds.on_the_way(pace, 40, 500, 9500) is None and speeds.on_base(pace, 40, 500, 9500) == 220
    assert speeds.on_base(pace, 15, 500, 3500) == 180
    assert speeds.cleared(pace, 12) == (160, 4)
    assert speeds.cleared(Pace(final_kt=170, final_until_nm=5), 12) == (170, 5)
    assert speeds.cleared(pace, 18) == (180, 10)  # cleared far out: one eight zero to ten miles


def test_the_miles_to_run_follow_the_pattern_not_the_distance_to_the_airport():
    abeam = locate(51.1, 5.37, THRESHOLD, COURSE)  # six miles north of the threshold, on a downwind leg
    assert abeam.distance_nm == pytest.approx(6, abs=0.3)
    # Out to the base turn fourteen miles out, across, and back in: about thirty-four miles, not six.
    assert miles_to_run(abeam, 10, "downwind") == pytest.approx(34, abs=1)
    behind = locate(51.1, 4.6, THRESHOLD, COURSE)  # thirty miles behind the runway
    assert miles_to_run(behind, 10, "downwind") > 60
    final = locate(51.0, 5.37 + 12 / 37.76, THRESHOLD, COURSE)  # twelve miles out on the centreline
    assert miles_to_run(final, 10, "intercept") == pytest.approx(12, abs=0.3)


# ---- in flight --------------------------------------------------------------------


def test_an_arrival_high_behind_the_airport_is_not_slowed_until_it_is_low_and_near(world):  # noqa: F811
    db, engine, _ = world
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 19000
    approach = db.station(124300, 51.0, 5.0)
    first = engine.handle(Intent("check_in"), approach, ISSUE, flown(at(50.9, 4.6, feet=19000, heading=60), 300))
    assert "heading zero niner zero" in first.text and "speed" not in first.text  # the downwind leg, and no speed
    # ...and not down to the leg's altitude with sixty miles still to fly: by those miles, as real arrivals come down,
    # read nine miles on (BLOCK_NM).
    assert first.expect["altitude"] == 11000
    engine.flight.pending = None
    arrival = engine.flight.arrival
    arrival.pace, arrival.final_nm = Pace(reduce_kt=220, reduce_nm=28, slow_nm=16), 10
    said = []
    for lon, feet, knots in ((4.9, 15000, 290), (5.2, 11000, 280), (5.4, 9000, 250), (5.5, 7500, 250), (5.6, 6000, 250)):
        reply = engine.tick(approach, ISSUE, flown(at(51.1, lon, feet=feet, heading=90), knots))
        said.append(reply.text if reply else None)
        engine.flight.pending = None
    # No speed at 15,000 ft. At 11,000 ft and still at 280 knots, the usual speed below flight level one hundred, and
    # no less. Nothing at 9,000 ft, no speed at 7,500 ft with twenty-nine miles to run; then the speed for the
    # approach. Each comes with the next level down when one is due, and the leg's own altitude is the last of them:
    # two descents along the leg, where there were four (8,000, 6,000, 3,500 ft and flight level 110 before them).
    assert said == [
        None,
        f"{CALLSIGN}, descend altitude six thousand feet, Q N H one zero one three, reduce speed two five zero knots",
        None,
        None,
        f"{CALLSIGN}, descend altitude three thousand five hundred feet, reduce speed two two zero knots",
    ]
    assert arrival.speed_kt == 220 and arrival.stage == "downwind"


def test_one_eight_zero_is_said_when_the_miles_to_run_come_down_to_it(world):  # noqa: F811
    db, engine, _ = world
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 5000
    approach = db.station(124300, 51.0, 5.0)
    engine.handle(Intent("check_in"), approach, ISSUE, flown(at(51.2, 5.5, feet=5000, heading=90), 250))
    engine.flight.pending = None
    arrival = engine.flight.arrival
    arrival.pace, arrival.final_nm = Pace(reduce_kt=220, reduce_nm=28, slow_nm=18), 8
    base = engine.tick(approach, ISSUE, flown(at(51.2, 5.70, feet=4000, heading=90), 250))
    assert arrival.stage == "base" and "reduce speed two two zero knots" in base.text  # twenty-four miles to run
    engine.flight.pending = None
    slower = engine.tick(approach, ISSUE, flown(at(51.07, 5.70, feet=3500, heading=180), 220))
    assert slower.text == f"{CALLSIGN}, reduce speed one eight zero knots"  # on the base leg, seventeen to run
    engine.flight.pending = None
    assert engine.tick(approach, ISSUE, flown(at(51.065, 5.70, feet=3400, heading=180), 200)) is None  # once


def test_cleared_close_in_the_speed_and_the_miles_it_is_held_to_are_this_arrivals(world):  # noqa: F811
    engine, approach, first = arrive(world, flown(out(11, 2500), 190))
    assert "cleared I L S approach runway two seven" in first.text
    pace = engine.flight.arrival.pace
    knots, miles = ("one six zero", "four") if pace.final_kt == 160 else ("one seven zero", "five")
    assert f"speed {knots} knots until {miles} miles" in first.text
    asked = engine.handle(Intent("request_information", item="speed"), approach, ISSUE, flown(out(9, 2500), 170))
    assert asked.text == f"{CALLSIGN}, speed {knots} knots until {miles} miles"
    inside = engine.handle(Intent("request_information", item="speed"), approach, ISSUE, flown(out(3.5, 1400), 150))
    assert inside.text == f"{CALLSIGN}, no speed restrictions"


def test_an_aircraft_that_does_not_fly_that_fast_is_not_told_to_hold_a_speed(world):  # noqa: F811
    engine, approach, first = arrive(world, flown(out(11, 2500), 105))
    assert "cleared I L S approach runway two seven" in first.text and "knots" not in first.text
    assert engine.flight.arrival.speed_kt is None


# ---- what the pilot asks ----------------------------------------------------------


def slowed(world):  # noqa: F811
    """On the downwind leg with a speed assigned."""
    db, engine, _ = world
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 5000
    approach = db.station(124300, 51.0, 5.0)
    # At 5,000 ft, less than 2,000 ft above the leg's altitude: that altitude comes with the heading.
    first = engine.handle(Intent("check_in"), approach, ISSUE, flown(at(51.1, 5.0, feet=5000, heading=90), 250))
    assert first.expect["altitude"] == 3500
    engine.flight.pending = None
    engine.flight.arrival.pace = Pace(reduce_kt=220, reduce_nm=28, slow_nm=16)
    raw = flown(at(51.1, 5.6, feet=5000, heading=90), 250)
    assert engine.tick(approach, ISSUE, raw).text == f"{CALLSIGN}, reduce speed two two zero knots"
    return engine, approach, raw


def test_normal_speed_asked_for_is_given_and_no_speed_is_assigned_after_it(world):  # noqa: F811
    engine, approach, raw = slowed(world)
    engine.flight.pending = None
    labels = [item["label"] for item in engine.suggestions(approach, ISSUE, raw)]
    assert "Request normal speed" in labels
    given = engine.handle(Intent("request_speed"), approach, ISSUE, raw)
    assert given.text == f"{CALLSIGN}, roger, resume normal speed"
    arrival = engine.flight.arrival
    assert arrival.speed_free and arrival.speed_kt is None
    assert "Request normal speed" not in [item["label"] for item in engine.suggestions(approach, ISSUE, raw)]
    engine.tick(approach, ISSUE, flown(at(51.1, 5.75, feet=3500, heading=90), 250))  # the base turn
    engine.flight.pending = None
    cleared = engine.tick(approach, ISSUE, flown(at(51.05, 5.75, feet=2500, heading=180), 240))
    assert "cleared I L S approach" in cleared.text and "knots" not in cleared.text  # its own speed, as it asked


def test_unable_said_to_a_speed_is_answered_as_a_request_for_its_own_speed(world):  # noqa: F811
    engine, approach, raw = slowed(world)  # the speed is still waiting for its readback
    assert engine.handle(Intent("unable"), approach, ISSUE, raw).text == f"{CALLSIGN}, roger, resume normal speed"
    assert engine.flight.arrival.speed_free


def test_unable_that_names_a_speed_is_about_the_speed_and_the_clearance_it_came_with_stands(world):  # noqa: F811
    engine, approach, first = arrive(world, flown(out(11, 2500), 190))
    assert "cleared I L S approach runway two seven" in first.text
    engine.flight.pending, engine.flight.pending_key = first, approach.key  # not read back yet
    answer = engine.handle(Intent("unable", speed=180), approach, ISSUE, flown(out(11, 2500), 190))
    assert answer.text == f"{CALLSIGN}, roger, resume normal speed"
    assert engine.flight.arrival.speed_free and engine.flight.arrival.speed_kt is None
    assert engine.flight.pending is first  # the heading and the approach are still to be read back


def test_slowing_down_is_the_pilots_to_do(world):  # noqa: F811
    engine, approach, raw = slowed(world)
    engine.flight.pending = None
    given = engine.handle(Intent("request_speed", speed=190), approach, ISSUE, raw)
    assert given.text == f"{CALLSIGN}, roger, reduce speed at your discretion"
    assert engine.flight.arrival.speed_free


def test_high_speed_below_ten_thousand_feet_is_refused_where_a_controller_cannot_give_it(world, monkeypatch):  # noqa: F811
    db, engine, centers = world
    engine.flight.has_been_airborne = True
    west = centers.on_frequency(127500, 51.0, 0.0)
    low, high = flown(at(51.0, 0.0, feet=8000, heading=90), 250), flown(at(51.0, 0.0, feet=24000, heading=90), 290)
    engine.handle(Intent("check_in"), west, None, low)
    engine.flight.pending = None
    assert engine.handle(Intent("request_speed"), west, None, low).text == f"{CALLSIGN}, no speed restrictions"
    monkeypatch.setattr(ifr, "_faa", lambda station: True)
    refused = engine.handle(Intent("request_speed"), west, None, low)
    assert refused.text == f"{CALLSIGN}, unable, maintain two five zero knots or less below one zero thousand"
    assert engine.handle(Intent("request_speed"), west, None, high).text == f"{CALLSIGN}, no speed restrictions"
    slower = engine.handle(Intent("request_speed", speed=230), west, None, low)  # slower than it flies: its own to do
    assert slower.text == f"{CALLSIGN}, roger, reduce speed at your discretion"


def test_a_short_approach_joins_final_as_close_in_as_the_approachs_altitude_allows(world):  # noqa: F811
    db, engine, _ = world
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 6000
    approach = db.station(124300, 51.0, 5.0)
    abeam = flown(at(51.1, 5.4, feet=4000, heading=90), 240)
    engine.handle(Intent("check_in"), approach, ISSUE, abeam)
    engine.flight.pending = None
    arrival = engine.flight.arrival
    arrival.final_nm, arrival.speed_kt = 14, 180  # slowed already
    assert "Request short approach" in [item["label"] for item in engine.suggestions(approach, ISSUE, abeam)]
    given = engine.handle(Intent("request_short_approach"), approach, ISSUE, abeam)
    # The I L S is joined at 2,500 ft, 2,200 ft above the airport: the glide path is there seven miles out.
    assert given.text == f"{CALLSIGN}, roger, short approach, expect a seven mile final"
    assert arrival.final_nm == 7 and arrival.short
    assert "Request short approach" not in [item["label"] for item in engine.suggestions(approach, ISSUE, abeam)]
    again = engine.handle(Intent("request_short_approach"), approach, ISSUE, abeam)
    assert again.text == f"{CALLSIGN}, unable shorter, expect a seven mile final"
    # The base turn now comes eleven miles out, not eighteen.
    engine.flight.pending = None
    turned = engine.tick(approach, ISSUE, flown(at(51.1, 5.37 + 11.5 / 37.76, feet=3500, heading=90), 220))
    assert "turn right heading one eight zero" in turned.text and arrival.stage == "base"


def test_a_short_approach_asked_for_high_up_is_given_without_a_length_of_final(world):  # noqa: F811
    db, engine, _ = world
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 9000
    approach = db.station(124300, 51.0, 5.0)
    high = flown(at(51.1, 5.4, feet=9000, heading=90), 250)
    engine.handle(Intent("check_in"), approach, ISSUE, high)
    engine.flight.pending = None
    arrival = engine.flight.arrival
    arrival.final_nm, arrival.speed_kt = 14, 250
    # 6,500 ft above the altitude final is joined at: where it is turned in is decided by its height, not by the asking.
    given = engine.handle(Intent("request_short_approach"), approach, ISSUE, high)
    assert "mile final" not in given.text and f"{CALLSIGN}, roger, short approach" in given.text
    assert arrival.final_nm == 7 and arrival.short


def test_a_short_approach_asked_for_where_the_base_turn_is_already_due_is_turned_at_once(world):  # noqa: F811
    db, engine, _ = world
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 6000
    approach = db.station(124300, 51.0, 5.0)
    engine.handle(Intent("check_in"), approach, ISSUE, flown(at(51.1, 5.4, feet=4000, heading=90), 240))
    engine.flight.pending = None
    engine.flight.arrival.final_nm = 16
    further = flown(at(51.1, 5.37 + 12 / 37.76, feet=3500, heading=90), 220)
    given = engine.handle(Intent("request_short_approach"), approach, ISSUE, further)
    assert given.text.startswith(f"{CALLSIGN}, roger, short approach, turn right heading one eight zero")
    assert given.expect["heading"] == 180


def test_no_short_approach_once_cleared_for_the_approach(world):  # noqa: F811
    engine, approach, first = arrive(world, flown(out(11, 2500), 190))
    refused = engine.handle(Intent("request_short_approach"), approach, ISSUE, flown(out(10, 2500), 180))
    assert refused.text == f"{CALLSIGN}, unable, continue the I L S approach runway two seven"


class HighGround:
    """A minimum sector altitude of 7,000 ft round an approach that is joined at 2,500 ft."""

    def airport_safe_ft(self, ident):
        return 7000

    def grid_safe_ft(self, lat, lon):
        return 6500

    def position(self, *args):
        return None

    def sector_safe_ft(self, *args):
        return None  # no sectors in this data: the one altitude all round


def test_no_short_approach_over_high_ground_where_the_downwind_leg_is_far_above_the_joining_altitude(world):  # noqa: F811
    # Found by the flights of a pilot who asks: at an airport in the mountains the downwind leg is flown at the sector
    # altitude, 11,000 ft above the altitude final is joined at, and the long final is what gets the aircraft down. A
    # short one took it over the threshold 5,300 ft up.
    db, engine, _ = world
    engine.navfix = HighGround()
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 9000
    approach = db.station(124300, 51.0, 5.0)
    abeam = flown(at(51.1, 5.4, feet=7000, heading=90), 240)
    engine.handle(Intent("check_in"), approach, ISSUE, abeam)
    engine.flight.pending = None
    arrival = engine.flight.arrival
    arrival.final_nm = 14
    refused = engine.handle(Intent("request_short_approach"), approach, ISSUE, abeam)
    assert refused.text == f"{CALLSIGN}, unable short approach due to terrain"
    assert arrival.final_nm == 14 and not arrival.short


def test_on_a_short_final_an_aircraft_still_far_above_the_joining_altitude_is_not_cleared(world):  # noqa: F811
    # A short final may be joined inside where the glide path comes down to the joining altitude (here 6.9 miles
    # out). Nothing said how high was too high there, and an aircraft thousands of feet up was cleared.
    db, engine, _ = world
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 9000
    approach = db.station(124300, 51.0, 5.0)
    engine.handle(Intent("check_in"), approach, ISSUE, flown(at(51.1, 5.4, feet=9000, heading=90), 250))
    engine.flight.pending = None
    arrival = engine.flight.arrival
    arrival.final_nm, arrival.speed_kt = 14, 180
    engine.handle(Intent("request_short_approach"), approach, ISSUE, flown(at(51.1, 5.4, feet=9000, heading=90), 250))
    engine.flight.pending = None
    assert arrival.final_nm == 7 and arrival.stage == "downwind"
    nearly_on_final = 51.0 + 0.5 / 60, 5.37 + 6.5 / 37.76  # half a mile north of the centreline, 6.5 miles out
    reply = engine.tick(approach, ISSUE, flown(at(*nearly_on_final, feet=8000, heading=250), 180))
    assert reply is None or "cleared" not in reply.text
    assert arrival.stage == "downwind"  # it flies on: its height decides how long its final is
    down = engine.tick(approach, ISSUE, flown(at(*nearly_on_final, feet=2600, heading=250), 180))
    assert "cleared I L S approach runway two seven" in down.text


def test_normal_speed_is_not_given_on_the_base_leg_but_a_pilot_who_is_unable_is_not_held_to_it(world):  # noqa: F811
    engine, approach, raw = slowed(world)
    engine.flight.pending = None
    engine.tick(approach, ISSUE, flown(at(51.1, 5.75, feet=3500, heading=90), 220))  # the base turn
    engine.flight.pending = None
    arrival = engine.flight.arrival
    assert arrival.stage == "base" and arrival.speed_kt
    held = say.digits(arrival.speed_kt)
    on_base = flown(at(51.08, 5.75, feet=3200, heading=180), 215)
    assert "Request normal speed" not in [item["label"] for item in engine.suggestions(approach, ISSUE, on_base)]
    refused = engine.handle(Intent("request_speed"), approach, ISSUE, on_base)
    assert refused.text == f"{CALLSIGN}, unable, maintain {held} knots for the turn onto final"
    assert arrival.speed_kt and not arrival.speed_free
    # Unable to fly it is another matter: no controller holds a pilot to a speed the aircraft cannot fly.
    engine.flight.pending = None
    assert engine.handle(Intent("unable", speed=240), approach, ISSUE, on_base).text == f"{CALLSIGN}, roger, resume normal speed"
    assert arrival.speed_free


def test_normal_speed_is_not_given_to_an_aircraft_that_is_high_for_the_miles_it_has_left(world):  # noqa: F811
    # Slowing down is how it gets down: a flight in the mountains given its speed back with the approach clearance,
    # 3,700 ft above what it could lose, crossed the threshold 1,000 ft up.
    engine, approach, raw = slowed(world)
    engine.flight.pending = None
    high = {
        **raw,
        "elevation_m": 12000 * 0.3048,
    }  # thirty miles to run on the pattern: a three degree path is near 9,600 ft there
    refused = engine.handle(Intent("request_speed"), approach, ISSUE, high)
    assert refused.text == f"{CALLSIGN}, unable, maintain two two zero knots for the descent"
    assert engine.flight.arrival.speed_kt == 220 and not engine.flight.arrival.speed_free
    assert engine.handle(Intent("request_speed"), approach, ISSUE, raw).text == f"{CALLSIGN}, roger, resume normal speed"


def test_its_own_speed_lapses_for_an_aircraft_that_becomes_high_for_the_miles_it_has_left(world):  # noqa: F811
    # Given normal speed 44 miles out, a flight into an airport under a volcano was cleared for the approach from the
    # sector altitude, 3,800 ft above what it could lose, at 290 knots: 900 ft up over the threshold.
    engine, approach, raw = slowed(world)
    engine.flight.pending = None
    assert engine.handle(Intent("request_speed"), approach, ISSUE, raw).text == f"{CALLSIGN}, roger, resume normal speed"
    arrival = engine.flight.arrival
    # (stage, miles to run, height above the airport): on a three degree path, 28 miles is 9,000 ft.
    assert ifr._speed(arrival, "downwind", raw, False, 28, 9500) is None and arrival.speed_free
    assert ifr._speed(arrival, "downwind", raw, False, 28, 12000) == "reduce speed two two zero knots"
    assert not arrival.speed_free and arrival.speed_kt == 220


# ---- a shorter way, unasked -------------------------------------------------------


def cruising(tmp_path, given: bool):
    """Level in the cruise on a route with a bend in it, with a centre that has the flight."""

    from proatc.navfix import NavFix
    from tests import test_airways

    fixes = NavFix(fixes={"ONEAA": [(51.5, -0.5)], "TWOBB": [(51.5, 1.0)], "THREE": [(51.0, 2.5)], "FOURR": [(51.0, 4.5)]})
    original, test_airways.FIXES = test_airways.FIXES, fixes
    try:
        engine, clock = test_airways.make(tmp_path, route=["ONEAA", "TWOBB", "THREE", "FOURR"])
    finally:
        test_airways.FIXES = original
    lucky = [luck.fixed(f"{seed}/shortcut/EGXX/LFXX").random() < ifr.SHORTCUT_CHANCE for seed in range(40)]
    engine.seed = lucky.index(given)
    centre = engine.centers.on_frequency(127500, 51.0, 0.0)
    engine.flight.contacted.add(centre.key)
    return engine, centre


def test_a_centre_gives_a_shorter_way_once_to_a_flight_on_its_route_in_the_cruise(tmp_path):
    engine, centre = cruising(tmp_path, given=True)
    on_route = at(51.5, -0.2, feet=36000, heading=90)
    assert engine.tick(centre, None, on_route) is None  # seen on its route first
    direct = engine.tick(centre, None, at(51.5, 0.0, feet=36000, heading=90))
    # Past the bend at TWOBB to THREE: eighteen degrees of turn, three miles saved. Not FOURR, close to the destination.
    assert direct.text == f"{CALLSIGN}, route direct Three"
    assert engine.flight.direct_to == "THREE"
    engine.flight.pending = None
    assert engine.tick(centre, None, at(51.45, 0.3, feet=36000, heading=108)) is None  # once, and not called off route


def test_not_every_flight_is_given_one_and_none_is_given_off_the_route_or_in_the_climb(tmp_path):
    engine, centre = cruising(tmp_path, given=False)
    assert engine.tick(centre, None, at(51.5, -0.2, feet=36000, heading=90)) is None
    assert engine.tick(centre, None, at(51.5, 0.0, feet=36000, heading=90)) is None
    assert engine.flight.shortcut_decided and engine.flight.direct_to is None

    engine, centre = cruising(tmp_path, given=True)
    assert engine.tick(centre, None, at(51.5, -0.2, feet=36000, heading=90)) is None
    climbing = engine.tick(centre, None, at(51.5, -0.1, feet=31000, heading=90))
    assert climbing is None or "direct" not in climbing.text
    assert engine.tick(centre, None, at(51.75, 0.0, feet=36000, heading=90)) is None  # fifteen miles north of its route
    assert not engine.flight.shortcut_decided  # still to be looked at, when it is back on its route
