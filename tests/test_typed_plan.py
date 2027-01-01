"""A plan typed in names its destination and not where it leaves from. The charts left the departure airport out until the
first call to a controller, though the aircraft was parked at it; and V F R chosen before the plan was set was lost with it."""

import itertools

import pytest

from proatc import config as config_module
from proatc import faacharts
from proatc.flightplan import manual
from proatc.routemap import route_points
from proatc.server import AppServer, build_state, flight_view, plan_view
from tests.test_ifr import at, world  # noqa: F401  (a fixture)
from tests.test_state_errors import PARKED, session_at

TAXIING = {**PARKED, "groundspeed_ms": 8.0}
CLIMBING = {**at(51.05, -0.9, 3000), "com1_khz": 118100, "zulu_seconds": 43200.0}
FAR = {**at(51.0, 0.5, 13000), "com1_khz": 118100, "zulu_seconds": 43260.0}


@pytest.fixture
def app(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    session, _ = session_at(world, PARKED)
    session.engine.set_plan(None)
    app = AppServer(config_module.Config(), port=0, token="t")
    app.session = session
    return app


def seen(engine, raw):
    """What the radio thread shows the engine every half second, whatever is tuned."""
    engine.parked(raw)
    engine._observe(raw)


def departures(engine, raw) -> set[str]:
    """Every part of the window that names the airport the flight leaves from, and what each of them says."""
    charts = [airport["ident"] for airport in faacharts.flight_airports(engine) if airport["role"] == "Departure"]
    points = route_points(engine, raw)
    return {plan_view(engine).get("origin", "none on the card"), points[0][0] if points else "no route on the map",
            *(charts or ["none in the charts"])}  # fmt: skip


@pytest.mark.parametrize("sooner", (True, False), ids=("before the sim is there", "parked"))
def test_the_departure_airport_is_known_all_the_way_with_no_call_made(app, sooner):
    engine = app.session.engine
    if sooner:
        engine.set_plan(manual("KXAA", "12000"))
    engine.parked(PARKED)  # as the radio thread shows it: nothing tuned, nobody called
    if not sooner:
        engine.set_plan(manual("KXAA", "12000"))
    # KXAA is in none of this world's data: the map has no line to draw to it, the charts still have both airports.
    assert [airport["ident"] for airport in faacharts.flight_airports(engine)] == ["EGXX", "KXAA"]
    named = faacharts.key(engine)
    for raw in (TAXIING, CLIMBING, FAR):
        seen(engine, raw)
        assert [airport["ident"] for airport in faacharts.flight_airports(engine)] == ["EGXX", "KXAA"]
        assert faacharts.key(engine) == named  # and the window does not load the charts again on the way
    assert not engine.flight.contacted and engine.flight.origin_ident is None


def test_every_part_of_the_window_names_the_same_departure_airport(app):
    engine = app.session.engine
    engine.parked(PARKED)
    engine.set_plan(manual("LFXX"))
    for raw in (PARKED, TAXIING, CLIMBING, FAR):
        seen(engine, raw)
        assert departures(engine, raw) == {"EGXX"}
    assert build_state(app.session, app.session.db)["plan"]["origin"] == "EGXX"


def test_the_next_flight_from_the_same_stand_knows_it_too(app):
    engine = app.session.engine
    engine.parked(PARKED)
    engine.reset()  # "new flight": the aircraft has not moved since
    engine.parked(PARKED)
    engine.set_plan(manual("LFXX"))
    seen(engine, CLIMBING)
    assert departures(engine, CLIMBING) == {"EGXX"}


def test_what_the_plan_says_comes_first_and_a_field_far_from_any_airport_is_none(app):
    engine = app.session.engine
    engine.parked(PARKED)
    engine.set_plan(manual("KXAA", origin="LFXX"))
    assert engine.left_from().ident == plan_view(engine)["origin"] == "LFXX"
    engine.reset()
    engine.set_plan(manual("KXAA"))
    engine.parked({**PARKED, "lat": 45.0})
    assert engine.left_from() is None and "origin" not in plan_view(engine)
    assert [airport["ident"] for airport in faacharts.flight_airports(engine)] == ["KXAA"]


# ---- the order things are done in ------------------------------------------------------------------------------------

STEPS = {
    "V F R chosen": lambda app: app._command({"cmd": "rules", "rules": "VFR"}),
    "plan set": lambda app: app._command({"cmd": "plan", "destination": "LFXX", "cruise": "FL360", "route": ""}),
    "a controller called": lambda app: app.session.engine.flight.contacted.add("EGXX:ground"),
}


@pytest.mark.parametrize("order", list(itertools.permutations(STEPS)), ids=", ".join)
def test_the_flight_is_as_chosen_whichever_is_done_first(app, order):
    app.session.engine.parked(PARKED)
    for step in order:
        STEPS[step](app)
    assert app.session.engine.rules_taken() == "VFR"


def test_the_window_can_tell_a_choice_from_what_a_flight_is_taken_for(app):
    """A plan being typed will make the flight an instrument one, unless V F R was chosen: the window shows that ahead."""
    engine = app.session.engine
    engine.parked(PARKED)
    assert flight_view(engine)["rules_taken"] == "VFR" and "rules_said" not in flight_view(engine)
    app._command({"cmd": "rules", "rules": "VFR"})
    assert flight_view(engine)["rules_said"] == "VFR"
    engine.flight.rules = "IFR"  # cleared
    assert not {"rules_taken", "rules_said"} & set(flight_view(engine))


def test_the_next_leg_does_not_take_over_what_the_last_one_was_flown_as(app):
    engine = app.session.engine
    engine.parked(PARKED)
    app._command({"cmd": "rules", "rules": "VFR"})
    engine.flight.has_been_airborne = True
    app._command({"cmd": "plan", "destination": "LFXX", "cruise": "FL360", "route": ""})
    assert engine.rules_taken() == "IFR"
