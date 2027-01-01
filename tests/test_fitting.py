"""Fitting the user's flight in among real aircraft: every rule of `fitting.py`, where it can be heard in what a
controller says, and at the level of `Fit` and `traffic` otherwise.

Real aircraft never give way and were never spaced for the user. So a wait for them has an end, a clearance once
given stands, nobody is sent around for one, they count only for the runway and direction they are really using,
and traffic calls are rationed. The sim's own aircraft are treated as before; the last tests say so."""

from __future__ import annotations

import json
import random
from types import SimpleNamespace

import pytest

from proatc import fitting, ifr, traffic
from proatc.engine import Engine, Phase
from proatc.fitting import CROSSING, DEPARTURE, EXTEND, INFO, LANDING, WATCH, Fit
from proatc.intents import INTENTS, Intent
from proatc.navdata import AirportDB, build_index
from proatc.procedures import parse_cifp
from proatc.realtraffic import Answer, RealTraffic, Recording, move, parse, regime_of
from proatc.verify import BAD_TEXT
from tests.invariants import OF_A_FLIGHT
from tests.test_flow import make
from tests.test_ifr import APT, CALLSIGN, ISSUE, at
from tests.test_next import with_traffic
from tests.test_real_traffic import FIXTURES, entry, on_the_ground, record
from tests.test_realism import APRON, ground_world, taxiing
from tests.test_realism import make as arrival_world
from tests.test_robust import ISSUES, check_text, random_intent, random_raw

WEST_27, WEST_09 = (51.0, -0.98), (51.0, -1.02)  # Westfield's runway, 100 feet up
EAST_27 = (51.0, 5.37)  # Eastfield's, 300 feet up
HOLDING = at(51.001, -0.98, on_ground=True)  # short of Westfield's runway 27
LINED_UP = at(*WEST_27, heading=270.0, on_ground=True)
WIND = "wind two seven zero degrees one zero knots"
CLEARED_FOR_TAKEOFF = f"{CALLSIGN}, runway two seven, cleared for takeoff, {WIND}"
CLEARED_TO_LAND = f"{CALLSIGN}, runway two seven, cleared to land, {WIND}"
GO_AROUND = (
    f"{CALLSIGN}, go around, I say again, go around, traffic on the runway, rejoin the circuit runway two seven, report downwind"
)
WAIT = fitting.WAIT_S["departure"]
PURPOSES = (DEPARTURE, CROSSING, EXTEND, LANDING, WATCH, INFO)

# Two runways side by side, 0.15 miles (280 metres) between their centrelines.
TWIN = """A
1200 test

1    100 0 0 EGQQ Twinfield
1302 icao_code EGQQ
100 45.00 1 1 0.25 1 3 0  09L 51.0025 -1.0200 0 0 3 2 1 0 27R 51.0025 -0.9800 0 0 3 2 1 0
100 45.00 1 1 0.25 1 3 0  09R 51.0000 -1.0200 0 0 3 2 1 0 27L 51.0000 -0.9800 0 0 3 2 1 0
1054 118300 Twinfield Tower
""".splitlines()
TWIN_27L, TWIN_27R = (51.0, -0.98), (51.0025, -0.98)


def final(miles, threshold=WEST_27, course=270.0, elev_ft=100.0, ident="abc001", **more) -> dict:
    """A real aircraft this many miles out on final, on a three degree path."""
    lat, lon = move(*threshold, (course + 180) % 360, miles)
    return entry(ident, lat, lon, **{"feet": elev_ft + 300 * miles, "heading": course, "speed": 140, **more})


def rolling(miles_in=0.5, threshold=WEST_27, course=270.0, offset_m=0.0, ident="abc002", **more) -> dict:
    """A real aircraft on the ground this far down the runway from its threshold, `offset_m` right of the centreline."""
    lat, lon = move(*threshold, course, miles_in)
    lat, lon = move(lat, lon, (course + 90) % 360, offset_m / 1852)
    return entry(ident, lat, lon, **{"on_ground": True, "heading": course, "speed": 30, **more})


def real(raw: dict, *entries: dict) -> dict:
    """The sim's snapshot with these real aircraft around."""
    return {**raw, "real_traffic": list(entries)}


def sim_final(miles, threshold=WEST_27, course=270.0, elev_ft=100.0) -> tuple:
    """One of the sim's own aircraft this far out on final, for `with_traffic`."""
    return (*move(*threshold, (course + 180) % 360, miles), elev_ft + 300 * miles, course, False)


def sim_rolling(miles_in=0.5, threshold=WEST_27, course=270.0, offset_m=0.0, heading=None, elev_ft=100.0) -> tuple:
    lat, lon = move(*threshold, course, miles_in)
    return (*move(lat, lon, (course + 90) % 360, offset_m / 1852), elev_ft, course if heading is None else heading, True)


def approaching(miles, threshold=EAST_27, elev_ft=300.0) -> dict:
    """The user's aircraft this far out on final for runway 27."""
    return at(*move(*threshold, 90.0, miles), feet=elev_ft + 300 * miles, heading=270.0)


def departure(tmp_path):
    """A flight at Westfield with its clearance that has not flown yet, its tower, and the engine's clock."""
    db, engine, _, clock = make(tmp_path)
    engine.flight.has_been_airborne, engine.flight.rules = False, "IFR"
    return engine, db.station(118100, 51.0, -1.0), clock


def arrival(tmp_path):
    """A flight arriving at Eastfield, its tower, and the engine's clock."""
    db, engine, _, clock = make(tmp_path)
    return engine, db.station(119100, 51.0, 5.3), clock


def ready(engine, tower, raw):
    reply = engine.handle(Intent("ready_for_departure"), tower, ISSUE, raw)
    engine.flight.pending = None  # read back
    return reply.text


def on_final_call(engine, tower, raw):
    reply = engine.handle(Intent("position_report", position="final"), tower, ISSUE, raw)
    engine.flight.pending = None
    return reply.text


def ticks(engine, station, clock, raw, until, step=10.0, issue=ISSUE) -> list[tuple[float, str]]:
    """What the controller says unasked, looking every `step` seconds up to `until`: [(when, what)]. `raw` may be a
    function of the time. Whatever is said is taken as read back."""
    said = []
    while clock[0] + step <= until:
        clock[0] += step
        reply = engine.tick(station, issue, raw(clock[0]) if callable(raw) else raw)
        if reply is not None:
            said.append((clock[0], reply.text))
            engine.flight.pending = None
    return said


@pytest.fixture(scope="module")
def airports(tmp_path_factory):
    folder = tmp_path_factory.mktemp("fitting")
    (folder / "apt.dat").write_text("\n".join(APT) + "\n\n" + "\n".join(TWIN[3:]), encoding="utf-8")
    build_index(folder / "apt.dat", folder / "a.sqlite")
    db = AirportDB(folder / "a.sqlite")
    return {ident: db.airport(ident) for ident in ("EGXX", "LFXX", "EGQQ")}


def a_fit() -> tuple[Fit, list[float]]:
    now = [0.0]
    return Fit(lambda: now[0]), now


def first_clear(now: list[float], blocked, until: float, step: float = 10.0) -> float | None:
    """Asking every `step` seconds, as the engine does every second, the first moment the answer is no. None: the
    answer is still yes at `until`."""
    while now[0] + step <= until:
        now[0] += step
        if not blocked():
            return now[0]
    return None


# ---- the limits -------------------------------------------------------------------


def test_the_limits_fit_together():
    from proatc import engine as tower

    assert set(fitting.WAIT_S) == {DEPARTURE, CROSSING, EXTEND}  # what has a limit in seconds; a landing has one in miles
    assert all(limit > fitting.GAP_RESETS_S > 0 for limit in fitting.WAIT_S.values())
    assert fitting.GIVEN_UP_S > max(fitting.WAIT_S.values())  # or a flight would wait again before it had gone
    # Cleared to land before the distance at which an arrival with no clearance is sent around: otherwise a real
    # aircraft on the runway would end in a go-around after all.
    assert tower.GO_AROUND_NM < fitting.LAND_ANYWAY_NM < tower.CLEAR_TO_LAND_NM
    assert fitting.WITHDRAWS_CLEARANCE is False
    assert fitting.CALL_GAP_S * (fitting.CALLS_PER_WINDOW - 1) < fitting.CALL_WINDOW_S  # or the window would never bind
    assert fitting.EXTEND_INSIDE_NM >= 0 and fitting.SHOWN_S > 0
    assert set(fitting.ROLE) == set(PURPOSES)
    # A real aircraft is looked at more narrowly than one of the sim's.
    assert traffic.REAL_ON_RUNWAY_NM < 0.04 and traffic.REAL_ALONG_DEG < 90 and traffic.CONVERGING_NM <= traffic.ADVISORY_NM


# ---- a wait has an end: a departure -----------------------------------------------


def test_a_departure_held_for_real_aircraft_on_final_is_cleared_when_the_wait_runs_out(tmp_path):
    engine, tower, clock = departure(tmp_path)

    def stream(now: float) -> dict:
        """A busy final: a new aircraft inside four miles every time the tower looks, and one behind it."""
        number = int(now // 10)
        return real(HOLDING, final(1.5 + number % 3, ident=f"abc{number:03x}"), final(3.5, ident="abc0ff"))

    assert ready(engine, tower, stream(0.0)) == (
        f"{CALLSIGN}, Westfield Tower, hold short runway two seven, traffic on a two mile final"
    )
    assert engine.flight.waiting_takeoff and engine.fit.waiting() == {"departure EGXX 09/27": WAIT}
    assert ticks(engine, tower, clock, stream, WAIT - 10) == []  # still held, ten seconds before the limit
    assert engine.flight.waiting_takeoff and engine.fit.waiting() == {"departure EGXX 09/27": 10}
    assert ticks(engine, tower, clock, stream, WAIT) == [(WAIT, CLEARED_FOR_TAKEOFF)]  # though the final is as busy as it was
    assert engine.flight.phase == Phase.TAKEOFF_CLEARED and not engine.flight.waiting_takeoff
    assert engine.fit.waiting() == {}
    assert ticks(engine, tower, clock, stream, WAIT + 60) == []  # said once


def test_a_departure_held_for_a_real_aircraft_on_the_runway_is_cleared_when_the_wait_runs_out(tmp_path):
    engine, tower, clock = departure(tmp_path)
    backed_up = real(HOLDING, rolling(0.8), rolling(1.2, ident="abc003"))  # a queue that does not move
    assert ready(engine, tower, backed_up) == f"{CALLSIGN}, Westfield Tower, hold short runway two seven, traffic on the runway"
    assert ticks(engine, tower, clock, backed_up, WAIT + 30) == [(WAIT, CLEARED_FOR_TAKEOFF)]


def test_the_sims_own_aircraft_hold_a_departure_for_as_long_as_they_are_there(tmp_path):
    engine, tower, clock = departure(tmp_path)
    sims = with_traffic(HOLDING, sim_final(1.9))
    assert ready(engine, tower, sims) == f"{CALLSIGN}, Westfield Tower, hold short runway two seven, traffic on a two mile final"
    assert ticks(engine, tower, clock, sims, 3 * WAIT) == []  # no limit: the sim's aircraft do land
    # With real aircraft on final as well, the wait for those runs out and the sim's one still holds the departure.
    both = real(sims, final(1.5), final(3.0, ident="abc003"))
    assert ticks(engine, tower, clock, both, 6 * WAIT) == []
    on_the_runway = real(with_traffic(HOLDING, sim_rolling(0.8)), final(1.5))
    assert ticks(engine, tower, clock, on_the_runway, 7 * WAIT) == []
    assert ticks(engine, tower, clock, HOLDING, 7 * WAIT + 10) == [(7 * WAIT + 10, CLEARED_FOR_TAKEOFF)]


def test_a_gap_in_the_real_stream_releases_the_departure_before_the_wait_runs_out(tmp_path):
    engine, tower, clock = departure(tmp_path)
    assert "hold short runway two seven, traffic on a two mile final" in ready(engine, tower, real(HOLDING, final(1.5)))
    assert ticks(engine, tower, clock, real(HOLDING, final(0.5)), 30) == []
    # It has landed and left; the next one is five miles out, beyond what holds a departure.
    gap = real(HOLDING, final(5.0, ident="abc003"), rolling(0.9, offset_m=150.0))
    assert ticks(engine, tower, clock, gap, 40) == [(40.0, CLEARED_FOR_TAKEOFF)]
    assert 40 < WAIT


def test_after_the_wait_ran_out_real_aircraft_do_not_hold_that_runway_again(tmp_path):
    engine, tower, clock = departure(tmp_path)
    busy = real(HOLDING, final(1.5))
    ready(engine, tower, busy)
    assert ticks(engine, tower, clock, busy, WAIT) == [(WAIT, CLEARED_FOR_TAKEOFF)]
    # The pilot was slow to roll, and calls ready again a minute later with another on short final and one landed.
    clock[0] += 60.0
    crowded = real(HOLDING, final(0.9, ident="abc003"), rolling(0.6, ident="abc004"))
    assert "runway two seven, cleared for takeoff" in ready(engine, tower, crowded)
    clock[0] = WAIT + fitting.GIVEN_UP_S - 1
    assert "runway two seven, cleared for takeoff" in ready(engine, tower, crowded)
    # One of the sim's own on final is another matter, then as ever.
    assert "hold short runway two seven, traffic on a two mile final" in ready(
        engine, tower, with_traffic(HOLDING, sim_final(1.9))
    )
    # Ten minutes after the wait ran out, the real aircraft count again.
    clock[0] = WAIT + fitting.GIVEN_UP_S
    assert "hold short runway two seven, traffic on a one mile final" in ready(engine, tower, crowded)


def test_a_new_flight_waits_for_real_aircraft_again(tmp_path):
    engine, tower, clock = departure(tmp_path)
    busy = real(HOLDING, final(1.5))
    ready(engine, tower, busy)
    assert ticks(engine, tower, clock, busy, WAIT) == [(WAIT, CLEARED_FOR_TAKEOFF)]
    engine.reset()
    engine.flight.rules = "IFR"
    assert engine.fit.waiting() == {} and engine.fit.against() == {}
    assert "hold short runway two seven, traffic on a two mile final" in ready(engine, tower, busy)


def test_a_short_gap_does_not_start_the_wait_again_and_a_long_one_does(airports):
    west = airports["EGXX"]
    busy, quiet = real(HOLDING, final(1.5)), real(HOLDING, final(5.5))

    def blocked(fit: Fit, raw: dict) -> bool:
        return fit.final(raw, west, "27", traffic.FINAL_BLOCKS_NM, DEPARTURE) is not None

    fit, now = a_fit()
    assert blocked(fit, busy)
    assert first_clear(now, lambda: blocked(fit, busy), 50.0) is None
    assert not blocked(fit, quiet)
    now[0] = 50.0 + fitting.GAP_RESETS_S  # a minute with nobody in the way is not yet a new wait
    assert blocked(fit, busy) and fit.waiting() == {"departure EGXX 09/27": WAIT - 50.0 - fitting.GAP_RESETS_S}
    assert first_clear(now, lambda: blocked(fit, busy), 300.0) == WAIT  # two minutes after the first one

    fit, now = a_fit()
    assert blocked(fit, busy)
    assert first_clear(now, lambda: blocked(fit, busy), 50.0) is None
    now[0] = began = 50.0 + fitting.GAP_RESETS_S + 1  # more than a minute clear, and nobody took the gap: it begins again
    assert blocked(fit, busy) and fit.waiting() == {"departure EGXX 09/27": WAIT}
    assert first_clear(now, lambda: blocked(fit, busy), 500.0, step=1.0) == began + WAIT


def test_a_wait_that_ran_out_is_for_one_runway_and_one_reason(airports):
    west, twin = airports["EGXX"], airports["EGQQ"]
    fit, now = a_fit()
    busy = real(HOLDING, final(1.5), final(1.5, WEST_09, 90.0, ident="abc003"), rolling(0.8, ident="abc004"))
    assert fit.final(busy, west, "27", 4, DEPARTURE) == pytest.approx(1.5, abs=0.01) and fit.occupied(busy, west, "27", DEPARTURE)
    assert first_clear(now, lambda: fit.final(busy, west, "27", 4, DEPARTURE), 300.0) == WAIT
    assert not fit.occupied(busy, west, "27", DEPARTURE)
    # Both ends of a runway are one runway: not for the other end either.
    assert fit.final(busy, west, "09", 4, DEPARTURE) is None and not fit.occupied(busy, west, "09", DEPARTURE)
    # For another reason, and at another runway, real aircraft count as before.
    assert fit.final(busy, west, "27", 4, CROSSING) is not None and fit.occupied(busy, west, "27", CROSSING)
    assert fit.final(busy, west, "27", 4, INFO) is not None and fit.final(busy, west, "27", 4, LANDING, 3.0) is not None
    assert fit.final(real(HOLDING, final(1.5, TWIN_27L)), twin, "27L", 4, DEPARTURE) is not None
    # Until ten minutes have gone by.
    now[0] = WAIT + fitting.GIVEN_UP_S - 1
    assert fit.final(busy, west, "27", 4, DEPARTURE) is None and not fit.occupied(busy, west, "27", DEPARTURE)
    now[0] = WAIT + fitting.GIVEN_UP_S
    assert fit.final(busy, west, "27", 4, DEPARTURE) is not None
    assert fit.waiting() == {"departure EGXX 09/27": WAIT}  # and a wait for them is a new wait
    fit.reset()
    assert fit.waiting() == {}


def test_the_wait_rules_hold_whatever_the_constants_are_tuned_to(airports, monkeypatch):
    monkeypatch.setattr(fitting, "GIVEN_UP_S", 30.0)
    west = airports["EGXX"]
    fit, now = a_fit()
    busy = real(HOLDING, final(1.5))
    held = []
    for now[0] in range(0, 400, 10):
        held.append(fit.final(busy, west, "27", 4, DEPARTURE) is not None)
    assert held[:12] == [True] * 12 and held[12:15] == [False] * 3  # held two minutes, let go for thirty seconds
    assert held[15:27] == [True] * 12  # and held again, for two minutes


# ---- a wait has an end: a runway on the taxi route --------------------------------


def crossing(tmp_path):
    clock = [0.0]
    _, engine, ground = ground_world(tmp_path, clock=lambda: clock[0])
    engine.handle(Intent("request_taxi"), ground, ISSUE, taxiing(*APRON))
    engine.flight.pending = None
    return engine, ground, clock


def test_a_crossing_held_for_real_aircraft_landing_is_given_when_the_wait_runs_out(tmp_path):
    engine, ground, clock = crossing(tmp_path)
    short = taxiing(50.9990)
    landing = real(short, final(1.5, elev_ft=100.0))  # for 27L, the runway in the way
    why = f"{CALLSIGN}, hold short runway zero niner right, landing traffic"
    assert engine.tick(ground, ISSUE, landing).text == why  # what it waits for is said, once
    held = engine.handle(Intent("request_crossing"), ground, ISSUE, landing)
    assert held.text == why
    limit = fitting.WAIT_S["crossing"]
    assert engine.fit.waiting() == {"crossing EGXX 09R/27L": limit}
    assert ticks(engine, ground, clock, landing, limit - 10) == []
    cross = f"{CALLSIGN}, cross runway zero niner right, continue to holding point runway two seven right"
    assert ticks(engine, ground, clock, landing, limit + 30) == [(limit, cross)]
    assert engine.flight.crossings == []


def test_a_crossing_waits_for_the_sims_own_aircraft_however_long(tmp_path):
    engine, ground, clock = crossing(tmp_path)
    short = taxiing(50.9990)
    landing = real(with_traffic(short, sim_final(1.5)), final(2.5))
    why = f"{CALLSIGN}, hold short runway zero niner right, landing traffic"
    said = ticks(engine, ground, clock, landing, 4 * fitting.WAIT_S["crossing"])
    assert [text for _, text in said] == [why]  # once in all that time, and no crossing
    held = engine.handle(Intent("request_crossing"), ground, ISSUE, landing)
    assert held.text == why


def test_a_crossing_is_held_by_a_real_aircraft_using_the_runway_either_way_and_not_by_one_crossing_it(tmp_path):
    db, _, _ = ground_world(tmp_path)
    field = db.airport("EGXX")
    short = taxiing(50.9990)
    for name, heading, in_the_way in (("landing 27L", 270.0, True), ("departing 09R", 90.0, True), ("crossing", 0.0, False),
                                      ("crossing back", 180.0, False)):  # fmt: skip
        fit, _ = a_fit()
        on_it = real(short, rolling(0.9, heading=heading))
        assert fit.occupied(on_it, field, "09R", CROSSING) is in_the_way, name
        assert fit.occupied(on_it, field, "27L", CROSSING) is in_the_way, name
    # For a departure from 27L only the one going its way counts.
    fit, _ = a_fit()
    assert fit.occupied(real(short, rolling(0.9, heading=270.0)), field, "27L", DEPARTURE)
    assert not fit.occupied(real(short, rolling(0.9, heading=90.0)), field, "27L", DEPARTURE)
    # Landing on either end holds a crossing, for the same ninety seconds in all.
    fit, now = a_fit()
    other_end = real(short, final(2.0, (51.0, -1.02), 90.0))
    assert fit.final(other_end, field, "09R", 3.0, CROSSING) == pytest.approx(2.0, abs=0.01)
    this_end = real(short, final(2.0))
    assert first_clear(now, lambda: fit.final(this_end, field, "27L", 3.0, CROSSING), 300.0) == fitting.WAIT_S["crossing"]
    assert fit.final(other_end, field, "09R", 3.0, CROSSING) is None


# ---- a wait has an end: a downwind leg --------------------------------------------


def downwind(tmp_path):
    clock = [0.0]
    _, engine, approach, _ = arrival_world(tmp_path, clock=lambda: clock[0])
    engine.handle(Intent("check_in"), approach, ISSUE, at(51.1, 5.0, feet=5000, heading=90))
    assert engine.flight.arrival.stage == "downwind"
    engine.flight.pending = None
    engine.flight.arrival.speed_kt = 180  # slowed already: these tests are about the turn, not the speed before it
    return engine, approach, clock, at(51.1, 5.75, feet=3500, heading=90)  # where the base turn would be


def test_a_downwind_leg_extended_for_real_aircraft_on_final_is_turned_in_when_the_wait_runs_out(tmp_path):
    engine, approach, clock, turning_point = downwind(tmp_path)
    joins = engine.flight.arrival.final_nm  # where the user will meet final
    stream = real(
        turning_point, final(joins + 1.0, EAST_27, elev_ft=300.0), final(joins + 3.5, EAST_27, elev_ft=300.0, ident="abc003")
    )
    extended = engine.tick(approach, ISSUE, stream)
    assert extended.text == f"{CALLSIGN}, extending your downwind for traffic on final, I will call your base turn"
    limit = fitting.WAIT_S["extend"]
    assert engine.fit.waiting() == {"extend LFXX 09/27": limit}
    assert ticks(engine, approach, clock, stream, limit - 10) == []
    ((when, base),) = ticks(engine, approach, clock, stream, limit + 30)
    assert when == limit and "heading one eight zero" in base and engine.flight.arrival.stage == "base"


def test_with_real_aircraft_on_final_a_speed_stands_and_a_short_approach_is_refused(tmp_path):
    engine, approach, _, turning_point = downwind(tmp_path)
    arrival = engine.flight.arrival
    arrival.speed_kt, arrival.final_nm = 180, 14
    stream = real(turning_point, final(arrival.final_nm + 1.0, EAST_27, elev_ft=300.0))
    kept = engine.handle(Intent("request_speed"), approach, ISSUE, stream)
    assert kept.text == f"{CALLSIGN}, unable, traffic ahead on final, maintain one eight zero knots"
    assert arrival.speed_kt == 180 and not arrival.speed_free
    refused = engine.handle(Intent("request_short_approach"), approach, ISSUE, stream)
    assert refused.text == f"{CALLSIGN}, unable short approach, traffic on final"
    assert arrival.final_nm == 14
    # Nobody on final: both are given.
    assert (
        engine.handle(Intent("request_speed"), approach, ISSUE, turning_point).text == f"{CALLSIGN}, roger, resume normal speed"
    )
    assert "short approach" in engine.handle(Intent("request_short_approach"), approach, ISSUE, turning_point).text
    assert arrival.final_nm == 7


def test_a_real_aircraft_well_inside_where_final_is_joined_does_not_extend_the_downwind_leg(tmp_path):
    engine, approach, _, turning_point = downwind(tmp_path)
    ahead = real(turning_point, final(3.0, EAST_27, elev_ft=300.0))  # it will have landed: the user follows it
    base = engine.tick(approach, ISSUE, ahead)
    assert "heading one eight zero" in base.text and engine.flight.arrival.stage == "base"

    # Nor one of the sim's own there; where the user would join final, it does.
    (tmp_path / "sim").mkdir()
    engine, approach, _, turning_point = downwind(tmp_path / "sim")
    base = engine.tick(approach, ISSUE, with_traffic(turning_point, sim_final(3.0, EAST_27, elev_ft=300.0)))
    assert "heading one eight zero" in base.text and engine.flight.arrival.stage == "base"
    (tmp_path / "meets").mkdir()
    engine, approach, _, turning_point = downwind(tmp_path / "meets")
    joins = engine.flight.arrival.final_nm
    stream = with_traffic(
        turning_point, sim_final(joins + 1.0, EAST_27, elev_ft=300.0), sim_final(joins + 3.5, EAST_27, elev_ft=300.0)
    )
    extended = engine.tick(approach, ISSUE, stream)
    assert extended.text == f"{CALLSIGN}, extending your downwind for traffic on final, I will call your base turn"


def test_an_extension_looks_at_real_aircraft_from_where_final_is_joined_outward(airports):
    east = airports["LFXX"]
    own = at(51.1, 5.75, feet=3500, heading=90)
    near, far = final(3.0, EAST_27, elev_ft=300.0), final(10.0, EAST_27, elev_ft=300.0, ident="abc003")
    fit, now = a_fit()
    assert fit.final(real(own, near), east, "27", 14, EXTEND, from_nm=9.0) is None
    assert fit.waiting() == {}  # and no wait was begun for it
    assert fit.final(real(own, far), east, "27", 14, EXTEND, from_nm=9.0) == pytest.approx(10.0, abs=0.02)
    assert fit.final(real(own, near, far), east, "27", 14, EXTEND, from_nm=9.0) == pytest.approx(10.0, abs=0.02)
    assert fit.final(real(own, near), east, "27", 14, EXTEND) == pytest.approx(3.0, abs=0.02)  # unless told, from the threshold
    assert fit.against() == {"abc001": "ahead of you", "abc003": "ahead of you"}
    # The sim's own are counted from there outward too: one about to land is not in the way of a base turn.
    sim = with_traffic(own, sim_final(3.0, EAST_27, elev_ft=300.0))
    assert fit.final(real(sim, far), east, "27", 14, EXTEND, from_nm=9.0) == pytest.approx(10.0, abs=0.02)
    assert fit.final(sim, east, "27", 14, EXTEND, from_nm=9.0) is None
    assert fit.final(sim, east, "27", 14, EXTEND) == pytest.approx(3.0, abs=0.02)
    assert traffic.on_final(real(own, near, far), east, "27", 14, real=True) == pytest.approx(3.0, abs=0.02)
    assert traffic.final_target(real(own, near, far), east, "27", 14, real=True, from_nm=9.0)[1].ident == "abc003"
    # The wait for those further out has its end too.
    further = real(own, far)
    assert first_clear(now, lambda: fit.final(further, east, "27", 14, EXTEND, from_nm=9.0), 300.0) == fitting.WAIT_S["extend"]
    assert fit.final(real(sim, far), east, "27", 14, EXTEND, from_nm=9.0) is None  # the wait ran out, and the sim's is ahead


# ---- the length of final follows the aircraft on final ----------------------------


def test_finals_are_longer_the_more_aircraft_are_on_final_and_never_inside_the_glide_path():
    # Real arrivals that came round a downwind leg: 9.3 miles with nobody landing in the five minutes before, 10.5
    # behind one, 11.7 behind two, 12.1 behind three or more (docs/how-it-works.md). It was 9 to 18 whatever the traffic.
    assert [row[4] for row in ifr.JOIN_NM] == [9, 11, 12, 12]  # the medians
    assert all(list(row) == sorted(row) and len(row) == len(ifr.JOIN_NM[0]) for row in ifr.JOIN_NM)
    for rank in range(len(ifr.JOIN_NM[0])):  # an arrival keeps its place: more aircraft never shorten its final
        assert [row[rank] for row in ifr.JOIN_NM] == sorted(row[rank] for row in ifr.JOIN_NM)
        assert ifr.JOIN_NM[3][rank] >= ifr.JOIN_NM[0][rank] + 2
    field = SimpleNamespace(elev_ft=300.0)  # only the elevation is looked at
    assert ifr._join_nm(0, 0, 2500, field) == 7  # joined at 2,500 ft, 2,200 above the field: the path is there at 7
    assert ifr._join_nm(0, 0, 4500, field) == 14 and ifr._join_nm(8, 9, 2500, field) == 18
    # Over high ground, where the downwind leg is flown at a sector altitude far above the joining altitude, the long
    # final is what gets an aircraft down: there it is as long as it was, whatever the traffic.
    assert ifr._join_nm(0, 0, 2500, field, 7000) == 9 and ifr._join_nm(4, 0, 2500, field, 7000) == 12
    assert ifr._join_nm(0, 0, 2500, field, 5500) == 7  # a sector altitude within 3,000 ft of it is not high ground


def test_a_final_grows_behind_aircraft_on_final_and_shrinks_as_they_land_until_the_base_turn(tmp_path):
    engine, approach, clock, _ = downwind(tmp_path)
    arrival = engine.flight.arrival
    rank = arrival.join_rank

    def length(ahead):
        return max(ifr.JOIN_NM[ahead][rank], 7)

    assert arrival.ahead == 0 and arrival.final_nm == length(0)
    abeam = at(51.1, 5.4, feet=4000, heading=90)
    planes = [final(miles, EAST_27, elev_ft=300.0, ident=f"abc00{n}") for n, miles in enumerate((4.0, 8.0, 12.0))]
    engine.tick(approach, ISSUE, real(abeam, *planes))
    assert arrival.ahead == 3 and arrival.final_nm == length(3) > length(0)
    engine.tick(approach, ISSUE, real(abeam, planes[0]))  # two have landed
    assert arrival.ahead == 1 and arrival.final_nm == length(1)
    engine.tick(approach, ISSUE, abeam)
    assert arrival.ahead == 0 and arrival.final_nm == length(0)
    # The sim's own aircraft count as real ones do.
    engine.tick(
        approach, ISSUE, with_traffic(abeam, sim_final(5.0, EAST_27, elev_ft=300.0), sim_final(9.0, EAST_27, elev_ft=300.0))
    )
    assert arrival.ahead == 2 and arrival.final_nm == length(2)
    # One further out than the stream that counts, one on the ground and one flying the other way are not ahead.
    others = real(
        abeam, final(24.0, EAST_27, elev_ft=300.0), rolling(0.5, EAST_27, ident="abc008"),
        final(6.0, EAST_27, elev_ft=300.0, ident="abc009", heading=90.0),
    )  # fmt: skip
    engine.tick(approach, ISSUE, others)
    assert arrival.ahead == 0 and arrival.final_nm == length(0)
    # Turned onto base for that final: what joins final afterwards does not move it.
    engine.flight.pending = None
    turned = engine.tick(approach, ISSUE, at(51.1, 5.37 + (length(0) + 4.5) / 37.76, feet=3500, heading=90))
    assert "heading one eight zero" in turned.text and arrival.stage == "base"
    engine.flight.pending = None
    engine.tick(approach, ISSUE, real(at(51.07, 5.37 + (length(0) + 4.5) / 37.76, feet=3300, heading=180), *planes))
    assert arrival.final_nm == length(0)


def test_the_length_of_final_is_left_alone_with_traffic_switched_off_and_after_a_short_approach(tmp_path):
    engine, approach, clock, _ = downwind(tmp_path)
    arrival = engine.flight.arrival
    quiet = arrival.final_nm
    abeam = at(51.1, 5.4, feet=4000, heading=90)
    planes = [final(miles, EAST_27, elev_ft=300.0, ident=f"abc00{n}") for n, miles in enumerate((4.0, 8.0, 12.0))]
    engine.traffic_enabled = False
    engine.tick(approach, ISSUE, real(abeam, *planes))
    assert arrival.ahead == 0 and arrival.final_nm == quiet
    engine.traffic_enabled = True
    arrival.final_nm, arrival.short = 7, True  # a short approach was asked for and given
    engine.tick(approach, ISSUE, real(abeam, planes[2]))  # one, far out: not in the way of the turn
    assert arrival.final_nm == 7


# ---- a clearance stands, and nobody is sent around --------------------------------


def test_cleared_to_land_a_real_aircraft_on_the_runway_sends_nobody_around(tmp_path):
    engine, tower, _ = arrival(tmp_path)
    assert (
        on_final_call(engine, tower, approaching(3.0))
        == f"{CALLSIGN}, Eastfield Tower, runway two seven, cleared to land, {WIND}"
    )
    for miles in (1.9, 1.2, 0.7, 0.3):
        on_it = real(approaching(miles), rolling(0.5, EAST_27), rolling(0.1, EAST_27, ident="abc003"))
        assert engine.tick(tower, ISSUE, on_it) is None, miles
    assert engine.flight.phase == Phase.LANDING_CLEARED and not engine.flight.going_around
    assert fitting.WITHDRAWS_CLEARANCE is False


def test_cleared_to_land_one_of_the_sims_aircraft_on_the_runway_still_means_a_go_around(tmp_path):
    engine, tower, _ = arrival(tmp_path)
    on_final_call(engine, tower, approaching(3.0))
    on_it = real(with_traffic(approaching(0.7), sim_rolling(0.5, EAST_27, elev_ft=300.0)), rolling(0.9, EAST_27))
    assert engine.tick(tower, ISSUE, on_it).text == GO_AROUND
    assert engine.fit.against()["sim1"] == "on your runway"


def test_a_real_aircraft_on_the_runway_does_take_the_clearance_back_where_that_is_switched_on(tmp_path, monkeypatch):
    monkeypatch.setattr(fitting, "WITHDRAWS_CLEARANCE", True)
    engine, tower, _ = arrival(tmp_path)
    on_final_call(engine, tower, approaching(3.0))
    assert engine.tick(tower, ISSUE, real(approaching(1.9), rolling(0.5, EAST_27))).text == GO_AROUND


def test_an_arrival_waits_for_a_real_aircraft_on_the_runway_and_is_cleared_to_land_close_in(tmp_path):
    engine, tower, _ = arrival(tmp_path)
    on_it = rolling(0.5, EAST_27)
    told = on_final_call(engine, tower, real(approaching(3.0), on_it))
    assert told == f"{CALLSIGN}, Eastfield Tower, continue approach runway two seven, traffic on the runway"
    assert engine.flight.awaiting_landing
    said = []
    for hundredths in range(295, 5, -10):  # down final, a tenth of a mile at a time, and the runway never clears
        reply = engine.tick(tower, ISSUE, real(approaching(hundredths / 100), on_it))
        if reply is not None:
            said.append((hundredths / 100, reply.text))
            engine.flight.pending = None
    assert said == [(fitting.LAND_ANYWAY_NM - 0.05, CLEARED_TO_LAND)]  # the first look inside the distance; no go-around
    assert engine.flight.phase == Phase.LANDING_CLEARED and not engine.flight.going_around


def test_an_arrival_calling_close_in_is_cleared_to_land_whatever_real_aircraft_are_on_the_runway(tmp_path):
    engine, tower, _ = arrival(tmp_path)
    close = real(
        approaching(fitting.LAND_ANYWAY_NM - 0.2), rolling(0.5, EAST_27), final(0.4, EAST_27, elev_ft=300.0, ident="abc003")
    )
    assert on_final_call(engine, tower, close) == f"{CALLSIGN}, Eastfield Tower, runway two seven, cleared to land, {WIND}"


def test_an_arrival_with_one_of_the_sims_aircraft_on_the_runway_is_still_sent_around(tmp_path):
    engine, tower, _ = arrival(tmp_path)
    on_it = sim_rolling(0.5, EAST_27, elev_ft=300.0)
    told = on_final_call(engine, tower, with_traffic(approaching(3.0), on_it))
    assert told == f"{CALLSIGN}, Eastfield Tower, continue approach runway two seven, traffic on the runway"
    assert engine.tick(tower, ISSUE, with_traffic(approaching(1.4), on_it)) is None
    assert engine.tick(tower, ISSUE, with_traffic(approaching(0.9), on_it)).text == GO_AROUND


def test_a_real_aircraft_ahead_on_final_makes_the_user_number_two_until_close_in(tmp_path):
    engine, tower, _ = arrival(tmp_path)
    told = on_final_call(engine, tower, real(approaching(4.0), final(1.5, EAST_27, elev_ft=300.0)))
    assert told == f"{CALLSIGN}, Eastfield Tower, number two, continue approach runway two seven, {WIND}"
    assert engine.fit.against() == {"abc001": "ahead of you"}
    # It is slow: still ahead, and then on the runway, as the user comes down final.
    assert engine.tick(tower, ISSUE, real(approaching(3.0), final(0.8, EAST_27, elev_ft=300.0))) is None
    assert engine.tick(tower, ISSUE, real(approaching(2.0), final(0.2, EAST_27, elev_ft=300.0))) is None
    assert engine.tick(tower, ISSUE, real(approaching(1.6), rolling(0.3, EAST_27, ident="abc001"))) is None
    cleared = engine.tick(tower, ISSUE, real(approaching(1.4), rolling(0.6, EAST_27, ident="abc001")))
    assert cleared.text == CLEARED_TO_LAND


def test_joining_the_circuit_the_user_is_told_of_a_real_aircraft_on_final_for_the_same_runway(tmp_path):
    db, engine, _, _ = make(tmp_path)
    tower = db.station(118100, 51.0, -1.0)
    on_the_downwind_leg = at(51.02, -1.0, feet=1100, heading=90)
    reply = engine.handle(Intent("position_report", position="downwind"), tower, ISSUE, real(on_the_downwind_leg, final(2.9)))
    assert reply.text == (
        f"{CALLSIGN}, Westfield Tower, number two, follow the traffic on a three mile final, report final runway two seven"
    )
    assert engine.fit.against() == {"abc001": "traffic"} and engine.fit.waiting() == {}

    (tmp_path / "other").mkdir()
    db, engine, _, _ = make(tmp_path / "other")
    elsewhere = real(on_the_downwind_leg, final(2.9, WEST_09, 90.0), rolling(0.5))  # for the other end; on the runway
    reply = engine.handle(Intent("position_report", position="downwind"), tower, ISSUE, elsewhere)
    assert reply.text == f"{CALLSIGN}, Westfield Tower, number one, report final runway two seven"


def test_a_real_aircraft_landing_behind_the_user_does_not_delay_the_landing_clearance(tmp_path):
    engine, tower, _ = arrival(tmp_path)
    behind = real(approaching(3.0), final(5.0, EAST_27, elev_ft=300.0), final(3.3, EAST_27, elev_ft=300.0, ident="abc003"))
    assert on_final_call(engine, tower, behind) == f"{CALLSIGN}, Eastfield Tower, runway two seven, cleared to land, {WIND}"

    (tmp_path / "later").mkdir()
    engine, tower, _ = arrival(tmp_path / "later")
    told = on_final_call(engine, tower, real(approaching(3.0), rolling(0.5, EAST_27)))
    assert "continue approach runway two seven, traffic on the runway" in told
    # The runway clears; the one behind is closing, and is still behind.
    gone = real(approaching(2.5), final(3.2, EAST_27, elev_ft=300.0, ident="abc003"), rolling(0.9, EAST_27, offset_m=200.0))
    assert engine.tick(tower, ISSUE, gone).text == CLEARED_TO_LAND


def test_a_landing_clearance_waits_for_real_aircraft_however_long_until_close_in(airports):
    east = airports["LFXX"]
    fit, now = a_fit()
    on_it = real(approaching(3.0), rolling(0.5, EAST_27), final(1.0, EAST_27, elev_ft=300.0, ident="abc003"))
    for now[0] in (0.0, 50.0, 100.0, 150.0, 200.0, 600.0):  # no limit in seconds: the distance is the limit
        assert fit.occupied(on_it, east, "27", LANDING, 3.0) and fit.final(on_it, east, "27", 2.5, LANDING, 3.0) is not None
    assert fit.waiting() == {}
    just_outside, inside = fitting.LAND_ANYWAY_NM + 0.01, fitting.LAND_ANYWAY_NM
    assert fit.occupied(on_it, east, "27", LANDING, just_outside) and not fit.occupied(on_it, east, "27", LANDING, inside)
    assert fit.final(on_it, east, "27", 1.2, LANDING, just_outside) is not None
    assert fit.final(on_it, east, "27", 1.2, LANDING, inside) is None
    assert fit.occupied(on_it, east, "27", LANDING)  # asked without the user's distance: counted
    sims = with_traffic(approaching(1.0), sim_rolling(0.5, EAST_27, elev_ft=300.0), sim_final(0.5, EAST_27, elev_ft=300.0))
    assert fit.occupied(sims, east, "27", LANDING, 1.0) and fit.final(sims, east, "27", 0.9, LANDING, 1.0) is not None


def test_cleared_for_takeoff_a_real_aircraft_on_the_runway_does_not_cancel_it(tmp_path):
    engine, tower, _ = departure(tmp_path)
    assert ready(engine, tower, HOLDING) == f"{CALLSIGN}, Westfield Tower, runway two seven, cleared for takeoff, {WIND}"
    for on_it in (rolling(0.8), rolling(0.2, heading=90.0), rolling(1.4, speed=0)):
        assert engine.tick(tower, ISSUE, real(LINED_UP, on_it, final(1.0, ident="abc003"))) is None
    assert engine.flight.phase == Phase.TAKEOFF_CLEARED and not engine.flight.waiting_takeoff


def test_cleared_for_takeoff_one_of_the_sims_aircraft_on_the_runway_still_cancels_it(tmp_path):
    engine, tower, _ = departure(tmp_path)
    ready(engine, tower, HOLDING)
    cancelled = engine.tick(tower, ISSUE, real(with_traffic(LINED_UP, sim_rolling(0.8)), rolling(0.4)))
    assert cancelled.text == (
        f"{CALLSIGN}, hold position, cancel takeoff clearance, I say again, cancel takeoff clearance, traffic on the runway"
    )
    assert engine.flight.phase == Phase.TAXI_OUT and engine.flight.waiting_takeoff


def test_watching_a_clearance_looks_at_the_sims_aircraft_only(airports, monkeypatch):
    west = airports["EGXX"]
    fit, _ = a_fit()
    assert not fit.occupied(real(LINED_UP, rolling(0.8)), west, "27", WATCH)
    assert fit.final(real(LINED_UP, final(1.0)), west, "27", 4, WATCH) is None
    assert fit.against() == {}  # and none is marked as acted on
    assert fit.occupied(with_traffic(LINED_UP, sim_rolling(0.8)), west, "27", WATCH)
    assert fit.final(with_traffic(LINED_UP, sim_final(1.0)), west, "27", 4, WATCH) == pytest.approx(1.0, abs=0.01)
    monkeypatch.setattr(fitting, "WITHDRAWS_CLEARANCE", True)
    assert fit.occupied(real(LINED_UP, rolling(0.8)), west, "27", WATCH)


# ---- runways not in use -----------------------------------------------------------

ELSEWHERE = {
    "on the runway, pointing the other way": rolling(0.8, heading=90.0),
    "crossing the runway": rolling(0.8, heading=0.0),
    "crossing it the other way": rolling(0.8, heading=180.0),
    "on the runway at an angle": rolling(0.8, heading=270.0 + traffic.REAL_ALONG_DEG + 5),
    "on the runway, heading unknown": rolling(0.8, heading=None, speed=0),
    "on final for the other end": final(2.0, WEST_09, 90.0),
    "on short final for the other end": final(0.5, WEST_09, 90.0),
    "overhead, across the final": final(2.0, heading=180.0),
    "on final, far too high": final(2.0, feet=6000.0),
    "beside the final": entry("abc001", *move(*move(*WEST_27, 90.0, 2.0), 0.0, 0.7), feet=700.0, heading=270.0),
    "low over the far end, climbing away": entry("abc001", *move(*WEST_27, 270.0, 1.7), feet=400.0, heading=270.0, speed=150),
    "ignored by the feed": final(1.5, ignored="already in the sim"),
    "on the runway, ignored by the feed": rolling(0.8, ignored="position jumps"),
}


@pytest.mark.parametrize("where", ELSEWHERE)
def test_a_real_aircraft_not_using_the_runway_the_users_way_does_not_hold_a_departure(tmp_path, where):
    engine, tower, _ = departure(tmp_path)
    assert ready(engine, tower, real(HOLDING, ELSEWHERE[where])) == (
        f"{CALLSIGN}, Westfield Tower, runway two seven, cleared for takeoff, {WIND}"
    ), where
    assert engine.fit.against() == {}


def test_a_real_aircraft_using_the_runway_the_users_way_does_hold_a_departure(tmp_path):
    for number, (other, why) in enumerate(
        [
            (rolling(0.8), "traffic on the runway"),
            (rolling(0.8, heading=270.0 + traffic.REAL_ALONG_DEG - 5), "traffic on the runway"),
            (rolling(1.4, speed=0), "traffic on the runway"),  # stopped, facing down the runway
            (final(1.9), "traffic on a two mile final"),
            (final(3.9, heading=300.0), "traffic on a four mile final"),
        ]
    ):
        (tmp_path / str(number)).mkdir()
        engine, tower, _ = departure(tmp_path / str(number))
        assert ready(engine, tower, real(HOLDING, other)) == f"{CALLSIGN}, Westfield Tower, hold short runway two seven, {why}"
        assert engine.fit.against() == {other["id"]: "holding you"}


def test_one_of_the_sims_aircraft_on_the_runway_holds_a_departure_whichever_way_it_points(tmp_path):
    for number, heading in enumerate((90.0, 0.0, 270.0)):
        (tmp_path / str(number)).mkdir()
        engine, tower, _ = departure(tmp_path / str(number))
        on_it = with_traffic(HOLDING, sim_rolling(0.8, heading=heading))
        assert ready(engine, tower, on_it) == f"{CALLSIGN}, Westfield Tower, hold short runway two seven, traffic on the runway"


def twin_world(tmp_path, runway):
    (tmp_path / "twin.dat").write_text("\n".join(TWIN), encoding="utf-8")
    build_index(tmp_path / "twin.dat", tmp_path / "twin.sqlite")
    db = AirportDB(tmp_path / "twin.sqlite")
    engine = Engine(db, seed=1, procedures=lambda ident: parse_cifp([]))
    engine.flight.runway = runway
    return engine, db.station(118300, 51.0, -1.0)


def test_a_real_aircraft_on_final_counts_for_the_nearer_of_two_parallel_runways_only(tmp_path, airports):
    twin = airports["EGQQ"]
    own = at(51.0012, -0.979, on_ground=True)  # between the two holding points
    for_the_right = real(own, final(1.9, TWIN_27R))
    for_the_left = real(own, final(1.9, TWIN_27L))
    assert traffic.on_final(for_the_right, twin, "27R") == pytest.approx(1.9, abs=0.01)
    assert traffic.on_final(for_the_right, twin, "27L") is None  # 0.15 miles from its centreline, and nearer the other
    assert traffic.on_final(for_the_left, twin, "27L") == pytest.approx(1.9, abs=0.01)
    assert traffic.on_final(for_the_left, twin, "27R") is None
    # A little off its own centreline, it is still the nearer runway's.
    drifting = real(own, final(2.0, (51.0019, -0.98)))
    assert traffic.on_final(drifting, twin, "27R") is not None and traffic.on_final(drifting, twin, "27L") is None
    # One of the sim's own there too: the sim's aircraft and a plugin's (LiveTraffic's) come in the same slots.
    sims = with_traffic(own, sim_final(2.0, TWIN_27R))
    assert traffic.on_final(sims, twin, "27R") is not None and traffic.on_final(sims, twin, "27L") is None
    # And on the ground: 280 metres away is the other runway.
    landed = real(own, rolling(0.6, TWIN_27R))
    assert traffic.on_runway(landed, twin, "27R") and not traffic.on_runway(landed, twin, "27L")

    engine, tower = twin_world(tmp_path, "27L")
    assert "runway two seven left, cleared for takeoff" in ready(engine, tower, for_the_right)
    (tmp_path / "right").mkdir()
    engine, tower = twin_world(tmp_path / "right", "27R")
    assert ready(engine, tower, for_the_right) == (
        f"{CALLSIGN}, Twinfield Tower, hold short runway two seven right, traffic on a two mile final"
    )


def test_an_airport_with_one_runway_has_no_nearer_parallel(airports):
    west = airports["EGXX"]
    off_centre = entry("abc001", *move(*move(*WEST_27, 90.0, 2.0), 0.0, 0.4), feet=700.0, heading=270.0)
    assert traffic.on_final(real(HOLDING, off_centre), west, "27") == pytest.approx(2.0, abs=0.01)


def test_a_real_ground_target_is_on_the_runway_only_within_46_metres_of_its_centreline(tmp_path, airports):
    west = airports["EGXX"]
    assert traffic.REAL_ON_RUNWAY_NM * 1852 == pytest.approx(46.3)
    for side in (1, -1):
        assert traffic.on_runway(real(HOLDING, rolling(0.5, offset_m=side * 40.0)), west, "27")
        assert not traffic.on_runway(real(HOLDING, rolling(0.5, offset_m=side * 60.0)), west, "27")  # a parallel taxiway
        # The sim's own is on the runway out to 37 metres (0.02 miles), on its surface, whichever way it points.
        assert traffic.SIM_ON_RUNWAY_NM * 1852 == pytest.approx(37.0, abs=0.1)
        assert traffic.on_runway(with_traffic(HOLDING, sim_rolling(0.5, offset_m=side * 30.0, heading=0.0)), west, "27")
        assert not traffic.on_runway(with_traffic(HOLDING, sim_rolling(0.5, offset_m=side * 45.0)), west, "27")
    # Along the runway: from just before the threshold to just past the far end.
    assert traffic.on_runway(real(HOLDING, rolling(0.02)), west, "27") and traffic.on_runway(
        real(HOLDING, rolling(1.5)), west, "27"
    )
    assert not traffic.on_runway(real(HOLDING, rolling(-0.1)), west, "27")
    assert not traffic.on_runway(real(HOLDING, rolling(1.62)), west, "27")
    # Low over it and along it, a real aircraft is on it: touching down, carried on between two answers of the feed.
    over_it = entry("abc001", *move(*WEST_27, 270.0, 0.5), feet=120.0, heading=270.0)
    assert traffic.on_runway(real(HOLDING, over_it), west, "27")
    # High over it, across it, or with a heading nobody knows, it is not.
    high = west.elev_ft + traffic.REAL_OVER_RUNWAY_FT + 50
    assert not traffic.on_runway(
        real(HOLDING, entry("abc001", *move(*WEST_27, 270.0, 0.5), feet=high, heading=270.0)), west, "27"
    )
    assert not traffic.on_runway(
        real(HOLDING, entry("abc001", *move(*WEST_27, 270.0, 0.5), feet=120.0, heading=180.0)), west, "27"
    )
    assert not traffic.on_runway(real(HOLDING, rolling(0.5, heading=None)), west, "27")
    assert traffic.runway_target(real(HOLDING, rolling(0.5)), west, "27").ident == "abc002"
    assert traffic.runway_target(real(HOLDING, rolling(0.5)), west, "09") is None
    assert traffic.runway_target(real(HOLDING, rolling(0.5)), west, "09", either_way=True).ident == "abc002"
    assert traffic.runway_target(real(HOLDING, rolling(0.5, heading=0.0)), west, "09", either_way=True) is None

    engine, tower, _ = departure(tmp_path)
    assert "cleared for takeoff" in ready(engine, tower, real(HOLDING, rolling(0.5, offset_m=60.0)))
    (tmp_path / "on").mkdir()
    engine, tower, _ = departure(tmp_path / "on")
    assert "hold short runway two seven, traffic on the runway" in ready(
        engine, tower, real(HOLDING, rolling(0.5, offset_m=40.0))
    )
    (tmp_path / "sim").mkdir()
    engine, tower, _ = departure(tmp_path / "sim")
    edge = with_traffic(HOLDING, sim_rolling(0.5, offset_m=30.0))
    assert "hold short runway two seven, traffic on the runway" in ready(engine, tower, edge)
    (tmp_path / "beside").mkdir()
    engine, tower, _ = departure(tmp_path / "beside")
    holding_short = with_traffic(HOLDING, sim_rolling(0.5, offset_m=60.0, heading=180.0))
    assert "cleared for takeoff" in ready(engine, tower, holding_short)


def test_a_real_aircraft_over_the_runway_about_to_touch_down_still_holds_a_departure(tmp_path):
    engine, tower, clock = departure(tmp_path)
    assert "hold short runway two seven, traffic on a one mile final" in ready(engine, tower, real(HOLDING, final(0.5)))
    flaring = entry("abc001", *move(*WEST_27, 270.0, 0.1), feet=130.0, heading=270.0, speed=135)  # 200 m in, 30 feet up
    assert ticks(engine, tower, clock, real(HOLDING, flaring), 10) == []


def test_one_of_the_sims_aircraft_over_the_runway_about_to_touch_down_holds_a_departure(tmp_path):
    engine, tower, clock = departure(tmp_path)
    ready(engine, tower, with_traffic(HOLDING, sim_final(0.5)))
    flaring = (*move(*WEST_27, 270.0, 0.1), 130.0, 270.0, False)
    assert ticks(engine, tower, clock, with_traffic(HOLDING, flaring), 10) == []


# ---- what is said about real aircraft, and how often ------------------------------

CRUISE = at(51.0, 0.0, feet=10000, heading=90)  # eastbound at 233 knots
FOUR_MILES_AHEAD = (51.0, 0.1)


def radar(tmp_path):
    _, engine, centers, clock = make(tmp_path)
    west = centers.on_frequency(127500, 51.0, 0.0)
    engine.flight.cleared_ft = 10000
    engine.set_plan(None)
    engine.handle(Intent("check_in"), west, None, CRUISE)
    return engine, west, clock


def test_a_real_aircraft_is_called_only_when_it_is_converging(tmp_path):
    engine, west, _ = radar(tmp_path)
    pulling_away = entry("abc001", *FOUR_MILES_AHEAD, feet=11000.0, heading=90.0, speed=300)  # ahead, faster, same way
    going_north = entry("abc002", 51.07, 0.0, feet=10500.0, heading=0.0, speed=200)  # four miles abeam, leaving
    passing_behind = entry("abc003", 50.95, -0.1, feet=9500.0, heading=180.0, speed=250)
    assert engine.tick(west, None, real(CRUISE, pulling_away, going_north, passing_behind)) is None
    assert engine.fit.against() == {}
    head_on = entry("abc004", *FOUR_MILES_AHEAD, feet=11000.0, heading=270.0, speed=250)
    called = engine.tick(west, None, real(CRUISE, pulling_away, going_north, passing_behind, head_on))
    assert called.text == f"{CALLSIGN}, traffic, twelve o'clock, four miles, opposite direction, one thousand feet above"
    assert engine.fit.against() == {"abc004": "traffic called"}
    assert engine.tick(west, None, real(CRUISE, pulling_away, going_north, passing_behind, head_on)) is None  # called once


def test_one_of_the_sims_aircraft_is_called_wherever_it_is_going(tmp_path):
    engine, west, _ = radar(tmp_path)
    pulling_away = with_traffic(CRUISE, (*FOUR_MILES_AHEAD, 11000, 90, False))
    assert engine.tick(west, None, pulling_away).text == (
        f"{CALLSIGN}, traffic, twelve o'clock, four miles, same direction, one thousand feet above"
    )


def test_what_converging_means():
    def miles(target: traffic.Target) -> float:
        return traffic.distance_nm(CRUISE["lat"], CRUISE["lon"], target.lat, target.lon)

    def converging(**fields) -> bool:
        (target,) = traffic.real_targets({"real_traffic": [entry("abc001", **fields)]})
        return traffic.converging(CRUISE, target, miles(target))

    ahead = dict(zip(("lat", "lon"), FOUR_MILES_AHEAD))
    assert converging(**ahead, heading=270.0, speed=250)  # head on: half a minute away
    assert not converging(**ahead, heading=90.0, speed=300)  # pulling away
    assert not converging(**ahead, heading=90.0, speed=233)  # keeping station: as far apart later as now
    assert converging(**ahead, heading=90.0, speed=120)  # being caught up
    assert not converging(**ahead, heading=90.0, speed=225)  # being caught up, in half an hour
    assert converging(lat=51.02, lon=0.0, heading=90.0, speed=233)  # alongside and close already, wherever it goes
    assert converging(lat=51.03, lon=0.0, heading=0.0, speed=250)
    assert not converging(lat=51.07, lon=0.0, heading=0.0, speed=200)  # four miles abeam, going away
    assert converging(lat=51.07, lon=0.1, heading=180.0, speed=233)  # crossing ahead, to meet
    assert not converging(lat=51.07, lon=-0.1, heading=180.0, speed=233)  # crossing behind
    assert not converging(lat=51.09, lon=0.25, heading=270.0, speed=250)  # opposite direction, passing five miles to the side
    assert (traffic.CLOSE_NM, traffic.CONVERGING_NM, traffic.CONVERGING_S) == (2.0, 2.0, 150)


def crowd(count: int = 6) -> dict:
    """The sim's own aircraft, each a mile further ahead than the last, all near enough to call."""
    return with_traffic(CRUISE, *[(51.0, 0.025 * number, 10000, 270, False) for number in range(1, count + 1)])


def test_traffic_calls_are_rationed_while_real_aircraft_are_about():
    fit, _ = a_fit()
    seen: dict = {}
    far_away = entry("abc001", 51.5, 3.0, feet=30000.0)  # nobody's conflict, but real aircraft are about
    busy = real(crowd(), far_away)
    gap, window = fitting.CALL_GAP_S, fitting.CALL_WINDOW_S
    assert fit.advisory(busy, seen, 0.0) == "traffic, twelve o'clock, one mile, opposite direction, same altitude"
    for too_soon in (1.0, 30.0, gap - 1):
        assert fit.advisory(busy, seen, too_soon) is None
    assert seen == {1: 0.0}  # and an aircraft not called is not taken as called
    called = [when for when in (gap, 2 * gap, 3 * gap) if fit.advisory(busy, seen, when)]
    assert called == [gap, 2 * gap, 3 * gap] and 1 + len(called) == fitting.CALLS_PER_WINDOW
    # Four in ten minutes is the most, however long since the last.
    before = dict(seen)
    for when in (4 * gap, 5 * gap, 400.0, window - 1):
        assert fit.advisory(busy, seen, when) is None, when
    assert seen == before
    assert fit.advisory(busy, seen, window) is not None  # the first has left the window
    assert fit.advisory(busy, seen, window + gap - 1) is None
    assert fit.advisory(busy, seen, window + gap) is not None  # and the second


def test_traffic_calls_are_not_rationed_with_the_sims_aircraft_only():
    for sims in (crowd(), real(crowd()), {**crowd(), "real_traffic": None}):  # the feed off, or on with an empty sky
        fit, _ = a_fit()
        seen: dict = {}
        calls = [fit.advisory(sims, seen, float(when)) for when in range(0, 30, 5)]
        assert all(calls) and len(set(calls)) == 6 and len(seen) == 6
        assert calls[0] == "traffic, twelve o'clock, one mile, opposite direction, same altitude"
        assert calls[5] == "traffic, twelve o'clock, six miles, opposite direction, same altitude"
        assert fit.advisory(sims, seen, 31.0) is None  # all called, none again yet


def test_a_real_conflict_is_called_at_once_when_nothing_was_said_lately():
    fit, _ = a_fit()
    seen: dict = {}
    head_on = entry("abc004", *FOUR_MILES_AHEAD, feet=11000.0, heading=270.0, speed=250)
    assert fit.advisory(real(CRUISE, head_on), seen, 1000.0) == (
        "traffic, twelve o'clock, four miles, opposite direction, one thousand feet above"
    )
    assert seen == {traffic.REAL_INDEX + 0xABC004: 1000.0}
    assert fit.advisory(real(CRUISE), seen, 1001.0) is None  # nobody there


# ---- for the map ------------------------------------------------------------------


def test_the_aircraft_being_acted_on_is_named_with_what_it_is_to_the_user(airports):
    west = airports["EGXX"]
    fit, now = a_fit()
    assert fit.against() == {}
    raw = real(HOLDING, final(2.0), rolling(0.8))
    assert fit.final(raw, west, "27", traffic.FINAL_BLOCKS_NM, DEPARTURE) == pytest.approx(2.0, abs=0.01)
    assert fit.against() == {"abc001": "holding you"}  # the nearest on final, the one the tower names
    assert fit.occupied(real(HOLDING, rolling(0.8)), west, "27", CROSSING)
    assert fit.against() == {"abc001": "holding you", "abc002": "holding you"}
    now[0] = 10.0
    assert fit.final(real(HOLDING, final(1.4, ident="abc003")), west, "27", 2.5, LANDING, 3.0) is not None
    assert fit.final(real(HOLDING, final(3.0, ident="abc004")), west, "27", traffic.FINAL_NM, INFO) is not None
    assert fit.occupied(with_traffic(HOLDING, sim_rolling(0.5)), west, "27", WATCH)
    assert fit.final(real(HOLDING, final(5.0, ident="abc005")), west, "27", 8, EXTEND) is not None
    assert fit.against() == {
        "abc001": "holding you", "abc002": "holding you", "abc003": "ahead of you", "abc004": "traffic",
        "sim1": "on your runway", "abc005": "ahead of you",
    }  # fmt: skip
    # Each is forgotten when nothing has been done about it for a while.
    now[0] = fitting.SHOWN_S
    assert set(fit.against()) == {"abc001", "abc002", "abc003", "abc004", "sim1", "abc005"}
    now[0] = fitting.SHOWN_S + 0.1
    assert set(fit.against()) == {"abc003", "abc004", "sim1", "abc005"}
    now[0] = 10.0 + fitting.SHOWN_S + 0.1
    assert fit.against() == {}
    # One that is still in the way is still shown.
    for now[0] in (100.0, 120.0, 140.0, 160.0):
        fit.final(raw, west, "27", traffic.FINAL_BLOCKS_NM, DEPARTURE)
    assert fit.against() == {"abc001": "holding you"}
    json.dumps(fit.against())


def test_what_is_held_for_real_aircraft_is_reported_with_the_seconds_left(airports):
    west, east = airports["EGXX"], airports["LFXX"]
    fit, now = a_fit()
    assert fit.waiting() == {}
    busy = real(HOLDING, final(2.0), rolling(0.8))
    departure_s, crossing_s, extend_s = (fitting.WAIT_S[what] for what in ("departure", "crossing", "extend"))
    fit.final(busy, west, "27", traffic.FINAL_BLOCKS_NM, DEPARTURE)
    assert fit.waiting() == {"departure EGXX 09/27": departure_s}
    now[0] = 30.0
    fit.occupied(busy, west, "27", DEPARTURE)  # either question keeps the wait going
    fit.final(busy, west, "09", 3.0, CROSSING)  # nothing on final for 09: no wait
    fit.occupied(busy, west, "09", CROSSING)
    assert fit.waiting() == {"departure EGXX 09/27": departure_s - 30, "crossing EGXX 09/27": crossing_s}
    now[0] = 34.0
    fit.final(real(at(51.1, 5.75, feet=3500, heading=90), final(10.0, EAST_27, elev_ft=300.0)), east, "27", 14, EXTEND)
    assert fit.waiting() == {
        "departure EGXX 09/27": departure_s - 34, "crossing EGXX 09/27": crossing_s - 4, "extend LFXX 09/27": extend_s,
    }  # fmt: skip
    now[0] = 36.0  # the tower has not looked for six seconds: the departure is no longer waiting
    assert fit.waiting() == {"extend LFXX 09/27": extend_s - 2}
    # What has no limit in seconds is not a wait: a landing clearance, information, a sim aircraft in the way.
    fit.final(busy, west, "27", 2.5, LANDING, 3.0)
    fit.final(busy, west, "27", traffic.FINAL_NM, INFO)
    fit.final(with_traffic(HOLDING, sim_final(2.0)), west, "27", traffic.FINAL_BLOCKS_NM, DEPARTURE)
    assert fit.waiting() == {"extend LFXX 09/27": extend_s - 2}
    # Asked every second, as the engine asks, the seconds left count down to the moment it is given anyway.
    left = []
    while fit.final(busy, west, "27", traffic.FINAL_BLOCKS_NM, DEPARTURE) is not None:
        left.append(fit.waiting()["departure EGXX 09/27"])
        now[0] += 1.0
    assert now[0] == departure_s and left == list(range(int(departure_s) - 36, 0, -1))
    assert fit.waiting() == {} and all(isinstance(seconds, int) for seconds in left)


# ---- the feed off: everything as it was -------------------------------------------


def ends_of(airport) -> list[tuple[str, tuple[float, float], float]]:
    """(end, its threshold, the course flown from it) for every runway end."""
    found = []
    for runway in airport.runways:
        thresholds = ((runway.lat1, runway.lon1), (runway.lat2, runway.lon2))
        found += [(end, threshold, course) for (end, course), threshold in zip(runway.ends(), thresholds)]
    return found


def random_place(rng: random.Random, airport) -> tuple[float, float, float, float, bool]:
    """Somewhere an aircraft matters to a runway, or nearly: (lat, lon, feet, heading, on the ground)."""
    _, threshold, course = rng.choice(ends_of(airport))
    kind = rng.random()
    if kind < 0.4:  # on final, or beside it, or above it, or across it
        lat, lon = move(*threshold, (course + 180) % 360, rng.uniform(-0.5, 9.0))
        lat, lon = move(lat, lon, (course + 90) % 360, rng.uniform(-0.7, 0.7))
        return lat, lon, airport.elev_ft + rng.uniform(0, 4500), (course + rng.uniform(-60, 60)) % 360, rng.random() < 0.1
    if kind < 0.75:  # on the runway, or beside it, or just above it
        lat, lon = move(*threshold, course, rng.uniform(-0.2, 1.8))
        lat, lon = move(lat, lon, (course + 90) % 360, rng.uniform(-0.07, 0.07))
        return lat, lon, airport.elev_ft + rng.choice((0.0, 30.0, 200.0)), rng.uniform(0, 360), rng.random() < 0.8
    feet = airport.elev_ft + rng.uniform(0, 8000)
    return airport.lat + rng.uniform(-0.15, 0.15), airport.lon + rng.uniform(-0.2, 0.2), feet, rng.uniform(0, 360), False


def random_own(rng: random.Random, airport) -> dict:
    if rng.random() < 0.4:
        return at(airport.lat + rng.uniform(-0.01, 0.01), airport.lon + rng.uniform(-0.03, 0.03), on_ground=True)
    feet = airport.elev_ft + rng.choice((600, 2000, 5000))
    return at(
        airport.lat + rng.uniform(-0.1, 0.1), airport.lon + rng.uniform(-0.15, 0.15), feet=feet, heading=rng.uniform(0, 360)
    )


def random_sim_raw(rng: random.Random, airport) -> dict:
    return with_traffic(random_own(rng, airport), *[random_place(rng, airport) for _ in range(rng.randint(0, 4))])


@pytest.mark.parametrize("seed", range(4))
def test_with_the_sims_aircraft_only_every_answer_is_the_one_traffic_gave(airports, seed):
    rng = random.Random(seed)
    fit, now = a_fit()
    seen: dict = {}
    on_final = on_runway = called = 0
    for _ in range(100):
        airport = airports[rng.choice(("EGXX", "LFXX", "EGQQ"))]
        raw = random_sim_raw(rng, airport)
        if rng.random() < 0.3:
            raw["real_traffic"] = rng.choice(([], None))  # the feed on, and nothing in the sky
        now[0] += rng.uniform(0.0, 40.0)
        for end, _, _ in ends_of(airport):
            for purpose in PURPOSES:
                reach = rng.choice((0.0, 2.5, traffic.FINAL_BLOCKS_NM, traffic.FINAL_NM, 8.0, 14.0))
                own_nm = rng.choice((None, 0.5, 1.5, 3.0))
                expected = traffic.on_final(raw, airport, end, reach)
                assert fit.final(raw, airport, end, reach, purpose, own_nm) == expected
                beyond = traffic.final_target(raw, airport, end, reach, from_nm=9.0)
                assert fit.final(raw, airport, end, reach, purpose, own_nm, from_nm=9.0) == (beyond[0] if beyond else None)
                assert fit.occupied(raw, airport, end, purpose, own_nm) is traffic.on_runway(raw, airport, end)
                on_final += expected is not None
                on_runway += traffic.on_runway(raw, airport, end)
        before = dict(seen)
        said = fit.advisory(raw, seen, now[0])
        assert said == traffic.advisory(raw, before, now[0]) and seen == before
        called += said is not None
        assert fit.waiting() == {}  # nothing is ever held for real aircraft
        assert all(ident.startswith("sim") for ident in fit.against())
    # The test did look at aircraft on final and on runways. Fewer are on final than were: one lower than a third of
    # a glide path is on the ground, whatever its wheels flag says (`traffic.FINAL_FLOOR_FT`).
    assert on_final > 15 and on_runway > 20 and called > 5


def test_with_the_feed_off_the_tower_says_what_it_always_said(tmp_path):
    engine, tower, clock = departure(tmp_path)
    arriving = with_traffic(HOLDING, (51.0, -0.93, 800, 270, False))
    assert (
        ready(engine, tower, arriving) == f"{CALLSIGN}, Westfield Tower, hold short runway two seven, traffic on a two mile final"
    )
    assert ticks(engine, tower, clock, arriving, 1200) == []  # twenty minutes: no limit ever applies
    assert engine.fit.waiting() == {}
    rolling_out = with_traffic(HOLDING, (51.0, -1.0, 100, 270, True))
    assert ticks(engine, tower, clock, rolling_out, 1260) == []
    vacated = with_traffic(HOLDING, (51.003, -1.0, 100, 0, True))
    assert ticks(engine, tower, clock, vacated, 1270) == [(1270.0, CLEARED_FOR_TAKEOFF)]


# ---- a recorded feed, through the engine ------------------------------------------


def test_a_departure_is_held_by_a_recorded_arrival_and_goes_when_it_has_left_the_runway(tmp_path, airports):
    west = airports["EGXX"]
    engine, tower, clock = departure(tmp_path)
    feed = RealTraffic(recording=Recording(FIXTURES / "final_27.jsonl", clock=lambda: clock[0]), clock=lambda: clock[0])

    def look() -> dict:
        """The sim's snapshot as the app's radio thread gets it: read, the feed given its turn, read again."""
        feed.observe(HOLDING)
        feed.poll()
        return feed.observe(HOLDING)

    def where(raw: dict) -> str:
        if traffic.on_final(raw, west, "27", real=True) is not None:
            return "final"
        return "runway" if traffic.on_runway(raw, west, "27", real=True) else "clear"

    raw = look()
    assert [(one["id"], one["callsign"], one["ignored"]) for one in raw["real_traffic"]] == [
        ("abc001", "TST123", ""), ("abc002", "TST456", ""), ("abc0f3", "TST900", ""),
    ]  # fmt: skip
    assert traffic.on_final(raw, west, "27") == pytest.approx(2.33, abs=0.05)
    assert ready(engine, tower, raw) == f"{CALLSIGN}, Westfield Tower, hold short runway two seven, traffic on a three mile final"
    assert engine.fit.against() == {"abc001": "holding you"}

    story = []
    while clock[0] < 130.0:
        clock[0] += 5.0
        raw = look()
        reply = engine.tick(tower, ISSUE, raw)
        story.append((clock[0], where(raw), reply.text if reply else None))
        if reply:
            break
    assert [(place, said) for _, place, said in story[:-1]] == [("final", None)] * 11 + [("runway", None)] * 6
    assert story[-1] == (90.0, "clear", CLEARED_FOR_TAKEOFF)  # it has turned off: the departure goes
    assert story[-1][0] < WAIT  # for the gap, not because the wait ran out
    assert engine.flight.phase == Phase.TAKEOFF_CLEARED and feed.status()["recorded"] and feed.status()["error"] == ""


def test_a_recorded_feed_played_round_and_round_never_holds_a_departure_past_the_wait(tmp_path):
    engine, tower, clock = departure(tmp_path)
    feed = RealTraffic(recording=Recording(FIXTURES / "final_27.jsonl", clock=lambda: clock[0]), clock=lambda: clock[0])
    released = []
    for flight in range(12):  # twelve departures, each calling ready at another moment of the recording
        clock[0] += 20.0 + 13.0 * flight
        engine.reset()
        engine.flight.has_been_airborne, engine.flight.rules = False, "IFR"
        feed.observe(HOLDING)
        feed.poll()
        called_at = clock[0]
        text = ready(engine, tower, feed.observe(HOLDING))
        while "cleared for takeoff" not in text:
            assert "hold short runway two seven, traffic on" in text, text
            assert clock[0] - called_at <= WAIT, flight
            clock[0] += 1.0
            feed.observe(HOLDING)
            feed.poll()
            reply = engine.tick(tower, ISSUE, feed.observe(HOLDING))
            if reply is not None:
                text = reply.text
        released.append(clock[0] - called_at)
    assert max(released) <= WAIT and min(released) == 0.0 and max(released) > 30.0  # some went at once, some waited
    assert feed.recording.lap >= 3


def landing(seconds: float) -> dict:
    """A real arrival as the service reports it this long after it was a mile and a half out for Westfield's 27, at
    140 knots: over the threshold at 38 seconds, on the runway until 90, on the apron after that."""
    if seconds < 38.0:
        miles = 1.5 - 140 * seconds / 3600
        lat, lon = move(*WEST_27, 90.0, miles)
        return record(lat=lat, lon=lon, alt_baro=round(100 + 300 * miles), gs=140.0, track=270.0, baro_rate=-700, seen_pos=0.5)
    if seconds < 90.0:
        lat, lon = move(*WEST_27, 270.0, min(0.1 + (seconds - 38.0) * 0.015, 0.8))
        return on_the_ground("abc001", lat=lat, lon=lon, gs=50.0, true_heading=270.0, seen_pos=0.5)
    return on_the_ground("abc001", lat=51.003, lon=-0.996, gs=5.0, true_heading=0.0, seen_pos=0.5)


def test_a_departure_is_not_released_while_the_real_arrival_it_waited_for_is_touching_down(tmp_path):
    engine, tower, clock = departure(tmp_path)
    feed = RealTraffic(fetch=lambda *asked: Answer(parse({"ac": [landing(clock[0])]}, clock[0])), clock=lambda: clock[0])
    assert regime_of(HOLDING) == "parked"

    def look() -> dict:
        feed.observe(HOLDING)
        feed.poll()
        return feed.observe(HOLDING)

    assert "hold short runway two seven, traffic on a two mile final" in ready(engine, tower, look())
    released = None
    while released is None and clock[0] < 200.0:
        clock[0] += 1.0
        reply = engine.tick(tower, ISSUE, look())
        if reply is not None:
            assert reply.text == CLEARED_FOR_TAKEOFF
            released = clock[0]
    assert 90.0 <= released <= WAIT


# ---- nothing breaks ---------------------------------------------------------------

ODD = (None, "", "north", [], {}, -1, 0, 1e9, True, 51.0, "abc001", [51.0], {"lat": 51.0})


def random_real(rng: random.Random, airport, count: int) -> list:
    """Real aircraft as the feed writes them, where they matter, and entries that are not what the feed writes."""
    entries: list = []
    for number in range(count):
        lat, lon, feet, heading, on_ground = random_place(rng, airport)
        good = entry(f"{0xABC000 + number:06x}", lat, lon, feet=feet, heading=heading, speed=rng.choice((0, 15, 140, 480)),
                     on_ground=on_ground, ignored=rng.choice(("", "", "", "", "already in the sim")))  # fmt: skip
        fate = rng.random()
        if fate < 0.6:
            entries.append(good)
        elif fate < 0.7:
            entries.append({key: value for key, value in good.items() if key != rng.choice(list(good))})  # a key missing
        elif fate < 0.8:
            entries.append({**good, "altitude_ft": None, "on_ground": False})  # in the air, and no altitude
        elif fate < 0.95:
            entries.append({**good, rng.choice(list(good)): rng.choice(ODD)})
        else:
            entries.append(rng.choice(ODD))
    return entries


@pytest.mark.parametrize("seed", range(4))
def test_random_real_traffic_never_breaks_the_questions_the_engine_asks(airports, seed):
    rng = random.Random(100 + seed)
    fit, now = a_fit()
    seen: dict = {}
    answers = 0
    for step in range(150):
        airport = airports[rng.choice(("EGXX", "LFXX", "EGQQ"))]
        raw = random_sim_raw(rng, airport)
        raw["real_traffic"] = random_real(rng, airport, rng.randint(0, 6))
        if rng.random() < 0.05:
            raw["real_traffic"] = rng.choice(ODD)  # not a list at all
        now[0] += rng.uniform(0.0, 45.0)
        where = f"seed {seed} step {step}"
        found = traffic.targets(raw)
        assert all(isinstance(target, traffic.Target) for target in found), where
        assert found == traffic.sim_targets(raw) + traffic.real_targets(raw), where
        for end, _, _ in ends_of(airport):
            for purpose in PURPOSES:
                own_nm = rng.choice((None, 0.5, 3.0))
                miles = fit.final(raw, airport, end, rng.choice((2.5, 4.0, 6.0, 14.0)), purpose, own_nm, rng.choice((0.0, 9.0)))
                assert miles is None or miles > 0, where
                assert fit.occupied(raw, airport, end, purpose, own_nm) in (True, False), where
                answers += miles is not None
        call = fit.advisory(raw, seen, now[0])
        assert call is None or not BAD_TEXT.search(call), f"{where}: {call!r}"
        assert all(isinstance(left, int) and 0 <= left <= 150 for left in fit.waiting().values()), where
        json.dumps([fit.against(), fit.waiting()])
        if rng.random() < 0.03:
            fit.reset()
    assert answers > 50  # the test did find aircraft on final (fewer when only those nine miles out and beyond count)


@pytest.mark.breaks(*OF_A_FLIGHT)  # the aircraft is moved at random between calls
@pytest.mark.parametrize("block", range(3))
def test_random_calls_among_random_real_traffic_never_break_the_engine(tmp_path, block):
    db, _, centers, _ = make(tmp_path)
    stations = [db.station_of(db.airport(ident), kind) for ident, kind in
                (("EGXX", "ground"), ("EGXX", "tower"), ("EGXX", "departure"), ("LFXX", "tower"), ("LFXX", "approach"))]  # fmt: skip
    stations.append(centers.on_frequency(127500, 51.0, 0.0))
    spoken = 0
    for seed in range(block * 15, block * 15 + 15):
        rng = random.Random(1000 + seed)
        (tmp_path / str(seed)).mkdir()
        _, engine, _, clock = make(tmp_path / str(seed))
        engine.flight.has_been_airborne = rng.random() < 0.5
        station = rng.choice(stations)
        for step in range(40):
            if rng.random() < 0.2:
                station = rng.choice(stations)
            where = f"seed {seed} step {step} {station.callsign}"
            raw = random_raw(rng, station, rng.random() < 0.3)
            airport = getattr(station, "airport", None) or db.airport("EGXX")
            if rng.random() < 0.85:
                raw["real_traffic"] = random_real(rng, airport, rng.randint(0, 6))
            issue = rng.choice(ISSUES) if getattr(station, "airport", None) else None
            clock[0] += rng.uniform(0, 60)
            intent = random_intent(rng)
            if rng.random() < 0.5:  # the calls that look at traffic, more often than chance would make them
                intent = Intent(rng.choice(("ready_for_departure", "position_report", "inbound", "request_crossing", "check_in")),
                                position=rng.choice(("final", "downwind", "base", None)))  # fmt: skip
            reply = engine.handle(intent, station, issue, raw, rng.uniform(-20, 20))
            if reply is not None:
                check_text(reply.text, f"{where} {intent.intent}")
                spoken += bool(reply.text)
            said = engine.tick(station, issue, raw)
            if said is not None:
                check_text(said.text, f"{where} unprompted")
                spoken += 1
            for item in engine.suggestions(station, issue, raw):
                assert item["label"] and item["text"] and item["intent"]["intent"] in INTENTS, where
            json.dumps([engine.fit.against(), engine.fit.waiting(), engine.taxi_map(raw)])
            if rng.random() < 0.03:
                engine.reset()
    assert spoken > 100  # the flights were not all silence
