"""The departure and the arrival a pilot files, however they are written. A tester typed WLDKT4.HOTTT for Tucson, was cleared
"as filed" with no departure, and saw none on the map: the word with a point in it was dropped without a sound."""

from __future__ import annotations

import threading

import pytest

from proatc import restrictions
from proatc.atis import AtisBook, Issue, forget_runways, runways_in_use, split_runways
from proatc.config import Config
from proatc.engine import Engine
from proatc.flightplan import FlightPlan, manual, route_words
from proatc.intents import Intent
from proatc.navfix import NavFix
from proatc.procedures import choose_sid, choose_star, filed_procedure, parse_cifp
from proatc.radio import AtisBroadcaster
from proatc.routemap import route_limits, route_points, words_not_found
from proatc.server import AppServer, build_state
from proatc.voice_loop import Session
from proatc.weather import Weather

from .test_procedures import leg
from .test_radio_loop import FakeBridge, FakePlayer, FakeTts
from .test_runway_choice import DELIVERY, parked, world

# Testville (1L/19R, 1R/19L, 8L/26R, 8R/26L) has a departure from the 26s and one from the 8s to the same waypoint, one that
# leaves from every runway to another, and one for a single runway as they are named outside the United States.
KXXX = [
    leg("SID", 10, "5", "WILDK4", "RW26B", "WILDK", "+", "06700"),
    leg("SID", 10, "6", "WILDK4", "HOTTT", "WILDK", "+", "06700"),
    leg("SID", 20, "6", "WILDK4", "HOTTT", "HOTTT", "B", "FL190", "15000", speed="280"),
    leg("SID", 10, "5", "BURRO5", "RW08B", "BURRO", "-", "05000", speed="250"),
    leg("SID", 10, "6", "BURRO5", "HOTTT", "BURRO"),
    leg("SID", 20, "6", "BURRO5", "HOTTT", "HOTTT"),
    leg("SID", 10, "1", "TOWN9", "ALL", "TOWNN"),
    leg("SID", 10, "1", "BPK7F", "RW26L", "BPKKK"),
]
KYYY = [
    leg("STAR", 10, "1", "PINNG1", "HOTTT", "HOTTT"),
    leg("STAR", 20, "1", "PINNG1", "HOTTT", "PINNG", "", "FL200"),
    leg("STAR", 10, "2", "PINNG1", "ALL", "PINNG", "", "FL200"),
    leg("STAR", 20, "2", "PINNG1", "ALL", "LOWWW", "+", "07000", speed="210"),
]
FIXES = NavFix(fixes={
    "WILDK": [(36.0, -115.2)], "BURRO": [(36.0, -114.8)], "HOTTT": [(35.5, -115.6)], "TOWNN": [(36.2, -115.0)], "BPKKK": [(36.0, -115.3)],
    "PINNG": [(34.6, -117.0)], "LOWWW": [(34.2, -117.6)],
})  # fmt: skip
HERE = parked(36.002, -115.0)
CALM, WEST, EAST = Weather(), Weather(wind_dir_true=270, wind_kt=12), Weather(wind_dir_true=90, wind_kt=15)


@pytest.fixture
def engine(tmp_path):
    db, _ = world(tmp_path)
    made = Engine(db, seed=1, navfix=FIXES, procedures=lambda ident: parse_cifp({"KXXX": KXXX, "KYYY": KYYY}.get(ident, [])))
    made.last_raw = HERE
    yield made
    forget_runways()


def cleared(engine: Engine, plan: FlightPlan, weather: Weather = WEST) -> str:
    engine.set_plan(plan)
    issue = Issue("A", weather, 12 * 3600)
    call = Intent("request_clearance", flight_rules="IFR")
    return engine.handle(call, engine.db.station(DELIVERY, 36.002, -115.0), issue, HERE).text


@pytest.mark.parametrize("route", [
    "WILDK4.HOTTT", "WILDK4 HOTTT", "wildk4.hottt", "KXXX WILDK4.HOTTT.PINNG1 KYYY", "KXXX..WILDK4.HOTTT..PINNG", "WILDK4, HOTTT",
    "WILDK3.HOTTT",  # filed before the departure was revised
])  # fmt: skip
def test_a_departure_typed_with_its_transition_is_the_one_cleared_and_drawn(engine, route):
    assert "Wildk four departure" in cleared(engine, manual("KYYY", "240", route))
    assert engine.flight.sid == "WILDK4" and engine.flight.runway in ("26L", "26R") and not engine.flight.sid_note
    names = [point[0] for point in route_points(engine, HERE)]
    assert names.index("HOTTT") == names.index("WILDK") + 1
    assert words_not_found(engine) == []


def test_the_points_of_a_route_are_only_another_way_of_writing_a_space():
    assert route_words(" ktus..WLDKT4.HOTTT.J50,PXR. ") == ["KTUS", "WLDKT4", "HOTTT", "J50", "PXR"]
    assert route_words("ALFAX/N0450F350 UL9") == ["ALFAX/N0450F350", "UL9"] and route_words(" . ") == route_words("") == []


def test_an_arrival_typed_with_a_point_is_found():
    stars = parse_cifp(KYYY)
    for route in ("HOTTT.PINNG1", "WILDK4.HOTTT.PINNG1", "PINNG2"):
        found = choose_star(stars, manual("KYYY", route=route).route)
        assert found is not None and found.name == "PINNG1", route
    assert choose_star(stars, ["NOWHR"]) is None


def test_the_same_departure_revised_is_found_and_another_runways_is_not():
    sids = parse_cifp(KXXX).sids
    for name, found in (
        ("WILDK4", "WILDK4"),
        ("WILDK9", "WILDK4"),
        ("BPK6F", "BPK7F"),
        ("BPK7G", None),
        ("WILDX4", None),
        ("J50", None),
    ):
        procedure = filed_procedure(sids, [], name)
        assert (procedure.name if procedure else None) == found, name
    both = parse_cifp([leg("SID", 10, "1", name, "ALL", "AAAAA") for name in ("AAAAA3", "AAAAA5")])
    assert filed_procedure(both.sids, ["AAAAA3"]).name == "AAAAA3" and filed_procedure(both.sids, ["AAAAA1"]).name == "AAAAA5"


# ---- the runway it leaves from ------------------------------------------------------------------------------------------


def in_use(engine: Engine, weather: Weather) -> list[str]:
    return runways_in_use(engine.db.airport("KXXX"), weather.wind_dir_true, weather.wind_kt)


def test_with_no_runway_in_the_plan_the_airport_uses_one_the_departure_leaves_from_where_the_wind_allows_it(engine):
    engine.set_plan(manual("KYYY", route="HOTTT"))
    assert in_use(engine, CALM)[0].startswith("8")  # what a calm wind gives by itself
    for plan in (manual("KYYY", route="WILDK4.HOTTT"), FlightPlan("KXXX", "KYYY", ["HOTTT"], sid="WILDK4")):
        assert "Wildk four" in cleared(engine, plan, CALM)
        assert in_use(engine, CALM) == ["26L", "26R"] and engine.flight.runway in ("26L", "26R")  # and the ATIS says the same
        engine.reset()


def test_the_atis_heard_before_any_controller_is_already_of_the_runway_the_departure_leaves_from(engine):
    """A plan typed in does not say where it leaves from. The engine was shown the aircraft with the first call to a
    controller or a frequency of one tuned: the ATIS before it was of the other runway, and the map had no departure."""
    engine.last_raw = {}
    engine.set_plan(manual("KYYY", route="WILDK4.HOTTT"))
    assert in_use(engine, CALM)[0].startswith("8")
    spoken = FakeTts()
    calm = {"wx_qnh_pas": 101300.0, "wx_visibility_sm": 10.0, "wx_wind_alt_m": [0.0], "wx_wind_kt": [0.0], "wx_wind_dir": [0.0]}
    atis = {**HERE, **calm, "com1_khz": 132400, "com_selection": 6, "zulu_seconds": 43200.0}
    caster = AtisBroadcaster(FakeBridge(atis), engine.db, spoken, FakePlayer(), AtisBook(), Config(), threading.Event(), engine)
    caster._halt.set()  # no pause between repeats
    caster._tick()
    assert "two six" in spoken.spoken[0].lower() and "runway eight" not in spoken.spoken[0].lower(), spoken.spoken
    assert [point[0] for point in route_points(engine, HERE)][:3] == ["KXXX", "WILDK", "HOTTT"]
    # The aircraft put at the other airport in the sim: the departure is not one of its own.
    engine.parked(parked(34.0, -118.0))
    assert engine.leaving_from().ident == "KYYY" and in_use(engine, CALM)[0].startswith("8")
    engine.parked({**HERE, "groundspeed_ms": 9.0})  # rolling: not parked anywhere
    assert engine.leaving_from().ident == "KYYY"


def test_a_departure_the_wind_rules_out_is_changed_and_the_window_says_why(engine):
    assert "Burro five departure" in cleared(engine, manual("KYYY", route="WILDK4.HOTTT"), EAST)
    runway = engine.flight.runway
    assert runway in ("8L", "8R")
    assert (
        engine.flight.sid_note == f"The departure filed, WILDK4, does not leave from runway {runway}: BURRO5 was given instead."
    )
    engine.reset()
    assert (
        "as filed" in cleared(engine, manual("KYYY", route="BPK7F"), EAST) and "none was given instead" in engine.flight.sid_note
    )


def test_the_runway_in_the_plan_comes_before_the_one_its_departure_leaves_from(engine):
    cleared(engine, FlightPlan("KXXX", "KYYY", ["HOTTT"], sid="WILDK4", departure_runway="8R"), CALM)
    assert engine.flight.runway == "8R" and engine.flight.sid == "BURRO5"


def test_a_departure_from_one_of_two_parallels_leaves_from_that_one(engine):
    cleared(engine, manual("KYYY", route="BPK7F"), WEST)
    assert (engine.flight.runway, engine.flight.sid) == ("26L", "BPK7F") and split_runways(in_use(engine, WEST))[1] == ["26L"]


def test_one_that_leaves_from_every_runway_changes_nothing(engine):
    engine.set_plan(manual("KYYY", route="HOTTT"))
    before = [in_use(engine, weather) for weather in (CALM, WEST, EAST)]
    engine.set_plan(manual("KYYY", route="TOWN9 HOTTT"))
    assert [in_use(engine, weather) for weather in (CALM, WEST, EAST)] == before


# ---- what was not found ---------------------------------------------------------------------------------------------------


def test_a_word_nothing_has_the_name_of_is_named_on_the_plan_card(engine):
    session = Session(Config(), emit=lambda event: None)
    session.bridge, session.db, session.engine, session.ready = FakeBridge(HERE), engine.db, engine, True
    session.stt = type("Stt", (), {"device": "cpu"})()
    app = AppServer(Config(), 0, "token")
    app.session, app.db = session, engine.db
    session.set_plan(manual("KYYY", route="WILDK4.HOTTT XQZQX DCT PINNG/N0450F350 N0450F350 5230N02000W BLAHH9 XQZQX"))
    assert build_state(session, engine.db)["plan"]["not_found"] == ["XQZQX", "BLAHH9"]
    session.set_plan(manual("KYYY", route="WILDK4.HOTTT"))
    assert "not_found" not in build_state(session, engine.db)["plan"]
    engine.last_raw = {}  # the aircraft is not there yet: WILDK4 may well be a departure of where it will be
    session.set_plan(manual("KYYY", route="WILDK4.HOTTT XQZQX"))
    assert words_not_found(engine) == ["XQZQX"]


# ---- what is published on the way -------------------------------------------------------------------------------------------


def test_the_map_is_given_what_the_departure_and_the_arrival_publish_at_their_waypoints(engine):
    cleared(engine, manual("KYYY", route="WILDK4.HOTTT.PINNG1"))
    points = route_points(engine, HERE)
    limits = {points[index][0]: limit for index, limit in route_limits(engine, points).items()}
    assert limits == {
        "WILDK": {"above": 6700}, "HOTTT": {"above": 15000, "below": 19000, "kt": 280}, "PINNG": {"above": 20000, "below": 20000},
        "LOWWW": {"above": 7000, "kt": 210},
    }  # fmt: skip


def test_before_the_clearance_the_runways_part_is_shown_only_when_it_is_the_same_from_each(engine):
    def shown() -> dict:
        points = route_points(engine, HERE)
        return {points[index][0]: limit for index, limit in route_limits(engine, points).items()}

    engine.parked(HERE)
    engine.set_plan(manual("KYYY", route="WILDK4.HOTTT"))
    assert shown()["WILDK"] == {"above": 6700}  # from 26L and 26R alike
    apart = [leg("SID", 10, "5", "SPLIT1", f"RW26{side}", f"BPKK{side}") for side in "LR"]
    engine._procedures["KXXX"] = parse_cifp([*KXXX, *apart, leg("SID", 10, "6", "SPLIT1", "HOTTT", "TOWNN")])
    engine.set_plan(manual("KYYY", route="SPLIT1.HOTTT"))
    assert [point[0] for point in route_points(engine, HERE)][:3] == ["KXXX", "TOWNN", "HOTTT"]


def test_what_is_published_is_that_of_the_departure_cleared_not_of_the_one_filed(engine):
    cleared(engine, manual("KYYY", route="WILDK4.HOTTT LOWWW"), EAST)
    points = route_points(engine, HERE)
    limits = {points[index][0]: limit for index, limit in route_limits(engine, points).items()}
    assert limits["BURRO"] == {"below": 5000, "kt": 250}
    assert "HOTTT" not in limits and "WILDK" not in limits  # BURRO5 ends at HOTTT too, and publishes nothing there


def test_nothing_is_published_where_the_legs_flown_are_not_known():
    sid = choose_sid(parse_cifp(KXXX), None, ["HOTTT"], "WILDK4")
    assert sid is not None and restrictions.published(sid, "SID", "26L", ["HOTTT"])["WILDK"] == {"above": 6700}
    assert restrictions.published(parse_cifp([]).sids.get("X") or type(sid)("EMPTY"), "SID", "26L", []) == {}
