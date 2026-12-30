"""The flight plan on the traffic map: its points from the departure airport to the destination, how the aircraft
is following them, and the map itself while real-world traffic is switched off."""

import json
import math
import socket
from types import SimpleNamespace

import httpx
import pytest

from proatc import config as config_module
from proatc import realtraffic, restrictions
from proatc.config import Config
from proatc.flightplan import FlightPlan, manual
from proatc.intents import Intent
from proatc.navfix import NavFix
from proatc.procedures import parse_cifp
from proatc.routemap import RouteMap, route_id, route_points
from proatc.server import REMOTE_COMMANDS, AppServer, build_state, for_remote
from tests.test_ifr import ISSUE, at
from tests.test_map_layers import Window
from tests.test_procedures import FIXES, SID, STAR, WESTERLY
from tests.test_realism import APRON, make
from tests.test_traffic_view import a_session, answer, record

# The waypoints of test_procedures, and one in the middle of the filed route.
PLACED = NavFix(fixes={**FIXES.fixes, "BRAVO": [(51.0, 2.5)]})
PLAN = FlightPlan(
    "EGXX", "LFXX", "ALFAX UL9 BRAVO UM605 DELTA".split(), 36000, departure_runway="27", arrival_runway="27"
)  # fmt: skip
WHOLE = ["EGXX", "W27A", "WMID", "WCOM", "ALFAX", "BRAVO", "DELTA", "EJOIN", "ESLOW", "E27", "LFXX"]
GATE = at(51.0, -1.0, on_ground=True)


def flight(tmp_path, plan=PLAN, east=STAR):
    """Westfield to Eastfield, parked at Westfield: a SID to the west, a STAR in from the east."""
    db, engine, approach, _ = make(tmp_path, east=east, navfix=PLACED, plan=plan)
    engine._procedures["EGXX"] = parse_cifp(SID)
    engine.flight.has_been_airborne, engine.flight.cleared_ft = False, None
    return db, engine, approach


def names(points):
    return [point[0] for point in points]


# ---- the points -------------------------------------------------------------------------------------------------


def test_the_route_runs_from_the_departure_airport_through_the_sid_the_route_and_the_star_to_the_destination(tmp_path):
    _, engine, _ = flight(tmp_path)
    points = route_points(engine, GATE)
    assert names(points) == WHOLE
    assert [point[3] for point in points] == ["airport", "sid", "sid", "sid", "route", "route", "star", "star", "star", "star", "airport"]  # fmt: skip
    assert points[0][1:3] == (51.0, -1.0) and points[4][1:3] == (51.0, -2.0)  # each where it is
    # Where the SID ends and the route begins, and where the route ends and the STAR begins, the waypoint is there once.
    assert names(points).count("ALFAX") == 1 and names(points).count("DELTA") == 1
    json.dumps(points)


def test_before_the_clearance_the_sid_is_the_one_filed_and_after_it_the_one_cleared(tmp_path):
    db, engine, _ = flight(tmp_path, FlightPlan("EGXX", "LFXX", "ALFAX UL9 BRAVO UM605 DELTA".split(), 36000))
    # No runway in the plan: the part of the SID that depends on the runway is not guessed at.
    assert names(route_points(engine, GATE))[:4] == ["EGXX", "WMID", "WCOM", "ALFAX"]
    filed = route_id(route_points(engine, GATE))
    engine.handle(Intent("request_clearance", flight_rules="IFR"), db.station(121900, 51.0, -1.0), ISSUE, GATE)
    assert engine.flight.sid == "WEST2A" and engine.flight.runway == "27"
    cleared = route_points(engine, GATE)
    assert names(cleared)[:5] == ["EGXX", "W27A", "WMID", "WCOM", "ALFAX"]  # as cleared, from runway 27
    assert route_id(cleared) != filed  # the window asks for the points again


def test_a_clearance_without_a_sid_draws_none(tmp_path):
    _, engine, _ = flight(tmp_path)
    engine.flight.sid_constraints, engine.flight.sid_fixes = [], []  # cleared, and no SID was given
    assert names(route_points(engine, GATE))[:3] == ["EGXX", "ALFAX", "BRAVO"]


def test_a_flight_sent_elsewhere_from_the_air_is_drawn_without_a_departure(tmp_path):
    _, engine, _ = flight(tmp_path)
    assert names(route_points(engine, GATE))[:5] == ["EGXX", "W27A", "WMID", "WCOM", "ALFAX"]
    engine.flight.diverted_at = (51.0, 1.0)
    assert names(route_points(engine, GATE))[:2] == ["EGXX", "ALFAX"]


def test_the_route_drawn_is_the_one_the_controllers_watch(tmp_path):
    _, engine, _ = flight(tmp_path)
    points = route_points(engine, GATE)
    assert [point[:3] for point in points if point[3] == "route"] == [point for point in engine.route() if point[0] != "DELTA"]
    assert engine.flight.constraints is None  # looking at the map decides nothing for the flight
    assert engine.flight.sid is None and engine.flight.star is None


def test_the_map_does_not_make_the_engine_keep_a_route_found_from_nowhere(tmp_path):
    # A plan typed in the app names no departure airport. Asked for before the engine has seen the aircraft, the
    # route would be looked for from 0 north 0 east, not found, and kept like that for the controllers.
    _, engine, _ = flight(tmp_path, manual("LFXX", 360, "ALFAX BRAVO DELTA"))
    engine.last_raw = {}
    route_points(engine, GATE)
    assert engine.flight.route_points is None
    engine.last_raw = GATE
    assert "BRAVO" in names(route_points(engine, GATE))


def test_an_approach_flown_from_its_initial_fix_is_drawn_to_the_runway(tmp_path):
    _, engine, approach = flight(tmp_path, east=[line for line in STAR if line.startswith("APPCH")])
    engine.flight.has_been_airborne = True
    assert names(route_points(engine, GATE))[-2:] == ["DELTA", "LFXX"]  # no approach yet: to the airport
    inbound = at(51.3, 6.2, feet=7000, heading=230)
    cleared = engine.handle(Intent("check_in"), approach, WESTERLY, inbound)
    assert "cleared R NAV approach runway two seven via Iafne" in cleared.text
    points = route_points(engine, inbound)
    assert names(points)[-5:] == ["DELTA", "IAFNE", "IF27", "FF27", "RW27"]
    assert [point[3] for point in points[-4:]] == ["approach", "approach", "approach", "runway"]
    assert points[-1][1:3] == (51.0, 5.37)  # the threshold, not the middle of the airport


def test_an_approach_on_vectors_is_drawn_from_the_arrival_to_the_runway_and_said_to_be_on_vectors(tmp_path):
    from proatc.ifr import Arrival

    _, engine, _ = flight(tmp_path)
    engine.flight.has_been_airborne = True
    engine.flight.arrival = Arrival("LFXX", "27", "I L S", 3000, 270.0, (51.0, 5.37), stage="downwind", heading=90)
    points = route_points(engine, GATE)
    assert names(points)[-3:] == ["ESLOW", "E27", "RW27"] and points[-1][3] == "runway"
    view = RouteMap().progress(engine, at(51.1, 5.9, feet=4000, heading=270))
    assert (view["note"], view["off_nm"], view["to"]) == ("vectors", None, "RW27")


def test_a_clearance_that_changes_the_points_leaves_the_flight_where_it_was_on_them(tmp_path):
    from proatc.ifr import Arrival

    _, engine, _ = flight(tmp_path)
    engine.flight.has_been_airborne = True
    kept = RouteMap()
    before = kept.progress(engine, at(51.0, 6.2, feet=9000))  # on the arrival, westbound toward its last waypoint
    assert (before["to"], kept.leg) == ("E27", 8)
    engine.flight.arrival = Arrival("LFXX", "27", "I L S", 3000, 270.0, (51.0, 5.37), stage="downwind", heading=90)
    # Downwind, eastbound: the cruise leg passes overhead going the same way, and the arrival is still the one flown.
    after = kept.progress(engine, at(51.1, 5.9, feet=4000, heading=90))
    assert after["id"] != before["id"] and (after["to"], after["note"]) == ("RW27", "vectors")


def test_a_plan_with_only_a_destination_is_a_line_from_where_the_flight_began(tmp_path):
    _, engine, _ = flight(tmp_path)
    engine.set_plan(manual("LFXX"))
    engine.flight.origin = (51.0, -1.0)  # first seen parked at Westfield
    points = route_points(engine, GATE)
    assert [point[0::3] for point in points] == [("EGXX", "airport"), ("LFXX", "airport")]
    view = RouteMap().progress(engine, at(51.2, 2.0, feet=30000, heading=90))
    assert (view["next"], view["to"], view["off_nm"]) == (1, "LFXX", None)  # a line on the map, not a track to be off
    assert 125 < view["to_next_nm"] < 128


def test_without_a_plan_there_is_no_route(tmp_path):
    _, engine, _ = flight(tmp_path, plan=None)
    kept = RouteMap()
    assert route_points(engine, GATE) == [] and kept.progress(engine, GATE) is None
    assert kept.message(engine, GATE) == {"type": "map_route", "id": "", "points": []}


# ---- following it -----------------------------------------------------------------------------------------------


def test_the_next_waypoint_and_the_distance_off_the_track_are_given_as_the_flight_goes(tmp_path):
    _, engine, _ = flight(tmp_path)
    kept = RouteMap()
    parked = kept.progress(engine, GATE)
    assert (parked["next"], parked["to"], parked["to_next_nm"]) == (1, "W27A", 3.8)
    assert parked["off_nm"] is None and parked["id"] == route_id(kept.points, kept.limits)
    # Westbound between Wmid and Wcom, three miles north of the track: to its right.
    north = kept.progress(engine, at(51.05, -1.45, feet=5000))
    assert (north["to"], north["off_nm"], north["side"], north["note"]) == ("WCOM", 3.0, "right", "")
    south = kept.progress(engine, at(50.95, -1.5, feet=5000))
    assert (south["to"], south["off_nm"], south["side"]) == ("WCOM", 3.0, "left")
    on_it = kept.progress(engine, at(51.0, -1.55, feet=5000))
    assert (on_it["off_nm"], on_it["side"], on_it["to_next_nm"]) == (0.0, "", 1.9)
    passed = kept.progress(engine, at(51.0, -1.7, feet=6000))
    assert (passed["next"], passed["to"]) == (4, "ALFAX")
    # Eastbound in the cruise, south of the track: to its right again. The shortest way along a parallel lies north of
    # it, so this is more than the six miles to the parallel. Far out the distance is in whole miles.
    cruise = kept.progress(engine, at(50.9, 4.0, feet=36000, heading=90))
    assert (cruise["to"], cruise["off_nm"], cruise["side"], cruise["to_next_nm"]) == ("DELTA", 7.4, "right", 136.0)


def test_the_distance_off_the_track_is_the_controllers_own_measure(tmp_path):
    _, engine, _ = flight(tmp_path)
    track = [(lat, lon) for _, lat, lon in engine.route()]
    for lat, lon in ((51.2, 0.0), (50.7, 1.3), (51.01, 4.0)):
        view = RouteMap().progress(engine, at(lat, lon, feet=36000, heading=90))
        assert view["off_nm"] == round(restrictions.off_track_nm(track, lat, lon), 1)


def test_one_measure_of_a_track_says_how_far_and_to_which_side():
    track = [(51.0, 0.0), (51.0, 1.0), (52.0, 1.0)]  # east, then north
    east, north = restrictions.leg_gaps(track, 51.1, 0.5)
    # North of an eastbound leg: six miles to its left, half way along it.
    assert (east.index, round(east.along, 2), round(east.gap_nm, 1), east.right) == (0, 0.5, 5.9, False)
    assert north.along < 0.2 and north.right is False and round(north.away_nm) == round(north.gap_nm) == 19
    assert restrictions.leg_gaps(track, 50.9, 0.5)[0].right is True
    assert restrictions.off_track_nm(track, 51.1, 0.5) == east.gap_nm
    beyond = restrictions.leg_gaps(track, 51.0, -0.5)[0]
    assert beyond.along < 0 and beyond.gap_nm < 0.5 < 18 < beyond.away_nm  # on the line, short of its start
    assert restrictions.off_track_nm(track[:2], 51.0, -0.5) is None and restrictions.leg_gaps(track[:1], 51.0, 0.0) == []


def test_an_aircraft_flying_the_shortest_way_along_a_long_leg_is_on_its_track():
    # On a flat map the middle of an ocean leg is six miles from its straight line, and that of a 3,000 mile one
    # nearly four hundred; across the date line there was no line at all.
    def middle(a, b):
        (x, y, z) = (p + q for p, q in zip(restrictions._vector(*a), restrictions._vector(*b)))
        return math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))

    for leg in ([(53.0, -30.0), (53.0, -20.0)], [(40.6, -73.8), (51.5, -0.5)], [(50.0, 175.0), (50.0, -175.0)]):
        lat, lon = middle(*leg)
        assert restrictions.off_track_nm(leg, lat, lon) < 0.01
        (gap,) = restrictions.leg_gaps(leg, lat - 0.1, lon)
        assert 5.5 < gap.gap_nm < 6.1 and gap.right is True and 0.45 < gap.along < 0.55  # six miles south, eastbound


def test_a_route_that_turns_back_over_itself_is_followed_out_and_then_back(tmp_path):
    # The SID leaves to the west and the route then goes east, back over the airport: parked at the airport the
    # flight is on its first leg, not on the one that passes overhead two hundred miles later.
    _, engine, _ = flight(tmp_path)
    kept = RouteMap()
    assert kept.progress(engine, GATE)["to"] == "W27A"
    assert kept.progress(engine, at(51.0, -1.2, feet=3000))["to"] == "WMID"  # outbound, though the way back is as near
    assert kept.progress(engine, at(51.0, -1.95, feet=9000))["to"] == "ALFAX"
    assert kept.progress(engine, at(51.0, -1.9, feet=12000, heading=90))["to"] == "BRAVO"  # round the turn, eastbound
    assert kept.progress(engine, at(51.0, -1.2, feet=20000, heading=90))["to"] == "BRAVO"


def test_a_plan_loaded_in_flight_is_joined_where_the_aircraft_is(tmp_path):
    _, engine, _ = flight(tmp_path)
    view = RouteMap().progress(engine, at(51.0, 7.0, feet=20000))
    assert (view["to"], view["next"]) == ("EJOIN", 7)  # westbound, on the arrival
    # Where two legs lie over each other the one that goes the aircraft's way is the one it is on.
    assert RouteMap().progress(engine, at(51.0, 7.0, feet=36000, heading=90))["to"] == "DELTA"
    stopped = {**at(51.0, 7.0, on_ground=True), "heading_true": 270.0}
    assert RouteMap().progress(engine, stopped)["to"] == "DELTA"  # not flying: the earlier of the two
    kept = RouteMap()
    kept.progress(engine, GATE)
    assert kept.progress(engine, at(51.0, 7.0, feet=20000))["to"] == "EJOIN"  # and an aircraft moved in the sim


def test_cleared_direct_the_waypoint_named_is_next_and_nothing_is_off_track(tmp_path):
    _, engine, _ = flight(tmp_path)
    kept = RouteMap()
    kept.progress(engine, at(51.0, -1.7, feet=6000))
    engine.flight.direct_to = "DELTA"
    view = kept.progress(engine, at(51.3, -1.0, feet=9000, heading=90))
    assert (view["to"], view["next"], view["note"], view["off_nm"]) == ("DELTA", 6, "direct", None)
    assert kept.progress(engine, at(51.3, 0.0, feet=20000, heading=90))["to"] == "DELTA"  # and stays so on the way
    engine.flight.direct_to = None
    engine.flight.deviating = True
    assert kept.progress(engine, at(51.2, 3.0, feet=36000, heading=90))["note"] == "deviating"


def test_the_points_are_worked_out_again_only_when_the_plan_or_a_clearance_changes_them(tmp_path):
    _, engine, _ = flight(tmp_path)
    kept = RouteMap()
    first = kept.progress(engine, GATE)["id"]
    assert kept.progress(engine, at(51.0, 3.0, feet=36000))["id"] == first  # flying on changes nothing
    message = kept.message(engine, GATE)
    assert message["id"] == first and [point[:4] for point in message["points"]] == [list(p) for p in route_points(engine, GATE)]
    assert ["W27A", 51.0, -1.1, "sid", {"above": 2000}] in message["points"]  # and what is published there
    engine.set_plan(FlightPlan("EGXX", "LFXX", ["BRAVO"], 36000))
    again = kept.progress(engine, GATE)
    assert again["id"] != first and kept.leg == 0 and names(kept.points) == ["EGXX", "BRAVO", "LFXX"]


# ---- the map as the window is sent it ----------------------------------------------------------------------------


@pytest.fixture
def no_network(monkeypatch):
    """Anything that would leave this computer is noted and refused."""
    asked = []

    def refuse(self, address, *rest):
        asked.append(address)
        raise OSError("no network in this test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket.socket, "sendto", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *rest, **more: refuse(None, host))
    monkeypatch.setattr(httpx.Client, "send", lambda self, request, **more: refuse(None, str(request.url)))
    return asked


def test_with_real_traffic_off_the_map_is_shown_all_the_same_and_asks_nothing_of_the_network(tmp_path, monkeypatch, no_network):
    session, db, _ = a_session(tmp_path, monkeypatch)
    started = []
    monkeypatch.setattr(realtraffic.RealTraffic, "start", lambda self: started.append(self))
    monkeypatch.setattr(realtraffic.RealTraffic, "poll", lambda self: started.append(self))
    for _ in range(3):
        view = build_state(session, db)["traffic"]
    json.dumps(view)
    assert view["status"]["off"] is True and view["status"]["count"] == 0 and view["status"]["source"] == ""
    assert view["status"]["radius_nm"] == 40 and view["status"]["age_s"] is None and view["status"]["waiting"] == {}
    assert [target["id"] for target in view["targets"]] == ["sim1"]  # the sim's own aircraft, and no real one
    assert view["own"]["on_ground"] is True and abs(view["own"]["lat"] - APRON[0]) < 1e-4
    assert "EGXX" in [airport["ident"] for airport in view["airports"]]
    assert view["route"] is None and view["layers"]["route"] is False  # no plan: no route, and no switch for one
    # Showing it started nothing: the feed is still off, and not one address was asked for.
    assert session.real_traffic is None and getattr(session.bridge, "overlay", None) is None and started == []
    assert session.config.atc.real_traffic is False
    assert no_network == []
    assert for_remote(build_state(session, db))["traffic"]["status"]["off"] is True  # a phone or tablet shows it too


def test_before_the_sim_gives_a_position_there_is_no_map(tmp_path, monkeypatch):
    session, db, state = a_session(tmp_path, monkeypatch)
    session.bridge.state = {key: value for key, value in state.items() if key not in ("lat", "lon")}
    assert build_state(session, db)["traffic"] is None


def test_the_map_is_told_of_the_route_with_real_traffic_off_and_with_it_on(tmp_path, monkeypatch, no_network):
    session, db, _ = a_session(tmp_path, monkeypatch)
    db, session.engine, _ = flight(tmp_path)  # the same session, at Westfield with a plan to Eastfield
    session.db, session.bridge.state = db, {**session.bridge.state, **GATE}
    view = build_state(session, db)["traffic"]
    assert view["layers"]["route"] is True and view["status"]["off"] is True
    assert (view["route"]["to"], view["route"]["next"], view["route"]["to_next_nm"]) == ("W27A", 1, 3.8)
    assert view["route"]["id"] and "points" not in view["route"]  # the points are not sent with every position
    assert no_network == []
    session.engine.set_plan(None)
    assert build_state(session, db)["traffic"]["route"] is None  # the plan cleared: the route goes with it

    feed = realtraffic.RealTraffic(fetch=lambda *_: answer(record("abc001", 51.05, -0.9)), clock=lambda: 0.0)
    session, db, _ = a_session(tmp_path, monkeypatch, feed)
    db, session.engine, _ = flight(tmp_path)
    session.db, session.bridge.state = db, {**session.bridge.state, **GATE}
    view = build_state(session, db)["traffic"]
    assert "off" not in view["status"] and view["route"]["to"] == "W27A" and view["layers"]["route"] is True


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr("proatc.server.PROJECT_DIR", tmp_path)
    _, engine, _ = flight(tmp_path)
    made = AppServer(Config(), 0, "token")
    made.session.engine, made.session.bridge = engine, SimpleNamespace(snapshot=lambda: GATE)
    made.session.ready = True
    return made


def test_the_points_are_sent_once_to_the_window_that_asks_for_them(app):
    desk, other = Window(app), Window(app)
    app._command({"cmd": "map_route"}, connection=desk)
    assert len(desk.got) == 1 and other.got == []
    sent = desk.got[0]
    assert sent["type"] == "map_route" and [point[0] for point in sent["points"]] == WHOLE
    assert sent["points"][1] == ["W27A", 51.0, -1.1, "sid", {"above": 2000}]
    assert sent["id"] == app.session.route_map.progress(app.session.engine, GATE)["id"]  # the one the state names
    assert not [event for event in app.backlog if event.get("type") == "map_route"]  # asked for, not kept for later
    app._command({"cmd": "map_route"})  # from no window: nobody to answer


def test_a_paired_device_may_ask_for_the_route_too(app, monkeypatch):
    assert "map_route" in REMOTE_COMMANDS
    phone = Window(app)
    with app.lock:
        app.remote_clients.add(phone)
    monkeypatch.setattr(app, "_still_paired", lambda connection: True)
    app._command({"cmd": "map_route"}, remote=True, connection=phone)
    assert [event["type"] for event in phone.got] == ["map_route"]
