"""The runways an airport is really using, read from the real aircraft landing on them and leaving them.

The real ATIS says it at about seventy-five airports. Everywhere else the wind and the flight plan decided, and
where the real airport was landing the other way the user was held behind real aircraft coming at them. Every
aircraft here is made up, and nothing reaches the network."""

from __future__ import annotations

import pytest

from proatc import atis, realtraffic, replay
from proatc.atis import runways_in_use, split_runways
from proatc.intents import Intent
from proatc.realrunways import AHEAD_EVERY_S, AHEAD_RADIUS_NM, DEPARTING, LANDING, WINDOW_S, Observed, RunwayWatch, read, uses
from proatc.realtraffic import Aircraft, Answer, RealTraffic, move
from tests.test_datis import REAL_WEATHER, SOUTH, real_world
from tests.test_ifr import at
from tests.test_journal import lines, session_with_journal
from tests.test_runway_choice import DELIVERY, NORTH_WEST, PLAN, issue, parked


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test asked the real service")

    monkeypatch.setattr(realtraffic, "ask", refuse)


class Clock:
    def __init__(self, seconds: float = 10_000.0):
        self.seconds = seconds

    def __call__(self) -> float:
        return self.seconds


def threshold(airport, end: str):
    """((lat, lon) of the runway end, the direction it is used in, the runway's length in miles)."""
    for runway in airport.runways:
        for (name, course), place in zip(runway.ends(), ((runway.lat1, runway.lon1), (runway.lat2, runway.lon2)), strict=True):
            if name == end:
                return place, course, runway.length_m / 1852
    raise AssertionError(end)


def landing(airport, end: str, ident: str = "a1", miles: float = 4.0, seen_at: float = 10_000.0, **changes) -> Aircraft:
    """An aircraft on a three degree path to this runway end."""
    place, course, _ = threshold(airport, end)
    lat, lon = move(*place, (course + 180) % 360, miles)
    fields = {"baro_ft": airport.elev_ft + 320 * miles, "track": course, "speed_kt": 140.0, "vertical_fpm": -700.0, **changes}
    return Aircraft(ident, lat, lon, False, fields["baro_ft"], None, fields["track"], fields["speed_kt"], fields["vertical_fpm"],
                    seen_at=seen_at)  # fmt: skip


def leaving(airport, end: str, ident: str = "d1", past: float = 1.0, seen_at: float = 10_000.0) -> Aircraft:
    """An aircraft that took off from this runway end, a mile past the far end and climbing."""
    place, course, length = threshold(airport, end)
    lat, lon = move(*place, course, length + past)
    return Aircraft(ident, lat, lon, False, airport.elev_ft + 1500, None, course, 165.0, 2200.0, seen_at=seen_at)


def watched(tmp_path, *aircraft, clock=None):
    """The world of test_runway_choice, on real weather with no real ATIS, and a watch that has seen these aircraft."""
    db, engine, _ = real_world(tmp_path, {})
    watch = RunwayWatch(clock or Clock())
    engine.runway_watch = watch
    for ident in ("KXXX", "KYYY"):
        watch.runways(db.airport(ident))
    watch.see(list(aircraft))
    return db, engine, watch


def cleared_runway(db, engine, weather, state=REAL_WEATHER) -> str:
    delivery = db.station(DELIVERY, 36.002, -115.0)
    here = {**parked(36.002, -115.0), **state}
    engine.handle(Intent("request_clearance", flight_rules="IFR"), delivery, issue(weather), here)
    return engine.flight.runway


# ---- one aircraft ----------------------------------------------------------------------------------------------


def test_an_aircraft_low_on_the_centreline_coming_down_is_landing_and_one_climbing_past_the_far_end_has_left(tmp_path):
    db, _, _ = real_world(tmp_path, {})
    endtown = db.airport("KYYY")
    assert uses(endtown, landing(endtown, "24")) == (LANDING, "24")
    assert uses(endtown, landing(endtown, "24", miles=7.5)) == (LANDING, "24")
    assert uses(endtown, leaving(endtown, "24")) == (DEPARTING, "24")
    assert uses(endtown, leaving(endtown, "33", past=2.5)) == (DEPARTING, "33")
    # Not landing: far above the path, crossing the centreline, climbing, too far out, on the ground, or a helicopter.
    assert uses(endtown, landing(endtown, "24", baro_ft=15000.0)) is None
    assert uses(endtown, landing(endtown, "24", track=300.0)) is None
    assert uses(endtown, landing(endtown, "24", miles=11.0)) is None
    assert uses(endtown, landing(endtown, "24", speed_kt=35.0)) is None
    grounded = landing(endtown, "24", miles=0.4)
    grounded.on_ground = True
    assert uses(endtown, grounded) is None
    # An aircraft flying along the runway and climbing has left it, whichever way it came: a go-around too.
    assert uses(endtown, landing(endtown, "24", miles=-1.5, vertical_fpm=1800.0)) == (DEPARTING, "24")


def test_of_two_parallel_runways_an_aircraft_is_on_final_for_the_one_it_is_nearer(tmp_path):
    db, _, _ = real_world(tmp_path, {})
    testville = db.airport("KXXX")  # 26R and 26L are a fifth of a mile apart
    assert uses(testville, landing(testville, "26R")) == (LANDING, "26R")
    assert uses(testville, landing(testville, "26L")) == (LANDING, "26L")


# ---- what an airport is doing ----------------------------------------------------------------------------------


def test_an_aircraft_counts_once_and_two_are_enough_to_be_sure(tmp_path):
    db, _, watch = watched(tmp_path)
    endtown = db.airport("KYYY")
    for miles in (6.0, 4.0, 2.0):  # the same aircraft, three answers of the service
        watch.see([landing(endtown, "24", "a1", miles)])
    found = watch.runways(endtown)
    assert (found.landing, found.departing, found.aircraft, found.sure) == (("24",), (), 1, False)
    watch.see([landing(endtown, "24", "a2")])
    found = watch.runways(endtown)
    assert (found.landing, found.landed, found.aircraft, found.sure) == (("24",), 2, 2, True)
    assert watch.summary()["KYYY"] == {
        "landing": ["24"], "departing": [], "landed": 2, "departed": 0, "aircraft": 2, "sure": True,
    }  # fmt: skip


def test_one_landing_and_one_leaving_the_same_way_are_two_aircraft_that_agree(tmp_path):
    db, _, watch = watched(tmp_path)
    endtown = db.airport("KYYY")
    watch.see([landing(endtown, "24", "a1"), leaving(endtown, "24", "d1")])
    found = watch.runways(endtown)
    assert (found.landing, found.departing, found.sure) == (("24",), ("24",), True)


def test_an_airport_that_has_turned_round_is_read_from_the_aircraft_since(tmp_path):
    clock = Clock()
    db, _, watch = watched(tmp_path, clock=clock)
    endtown = db.airport("KYYY")
    watch.see([landing(endtown, "24", "a1", seen_at=clock.seconds), landing(endtown, "24", "a2", seen_at=clock.seconds)])
    clock.seconds += 900
    watch.see([landing(endtown, "6", "a3", seen_at=clock.seconds)])
    found = watch.runways(endtown)
    assert (found.landing, found.aircraft, found.sure) == (("6",), 1, False)  # the two before the change no longer count
    clock.seconds += WINDOW_S + 1
    watch.see([])
    assert watch.runways(endtown) is None  # an hour with nobody: nothing is known


def test_landing_one_way_and_leaving_the_other_needs_two_aircraft_for_each(tmp_path):
    seen = {(LANDING, "15", "a1"): 0.0, (DEPARTING, "33", "d1"): 0.0}
    db, _, _ = real_world(tmp_path, {})
    endtown = db.airport("KYYY")
    assert read(endtown, seen, 10.0).sure is False
    seen |= {(LANDING, "15", "a2"): 5.0, (DEPARTING, "33", "d2"): 5.0}
    found = read(endtown, seen, 10.0)
    assert (found.landing, found.departing, found.sure) == (("15",), ("33",), True)


# ---- what the controllers do with it ---------------------------------------------------------------------------


def test_two_real_aircraft_landing_against_the_wind_and_the_plan_decide_the_runway(tmp_path):
    db, engine, watch = watched(tmp_path)
    testville = db.airport("KXXX")
    engine.set_plan(PLAN)  # the plan says 26R, and the wind allows it; runway 1 has eight knots behind it
    assert cleared_runway(db, engine, SOUTH) == "26R"
    engine.reset()
    watch.see([landing(testville, "1L", "a1"), landing(testville, "1L", "a2")])
    assert cleared_runway(db, engine, SOUTH) in ("1L", "1R")
    # With only two aircraft seen, the parallel is not ruled out. Nobody was seen leaving: departures follow.
    assert split_runways(runways_in_use(testville, 200, 8)) == (["1L", "1R"], ["1L", "1R"])
    assert atis.really_in_use("KXXX") == {"1L"}  # and it is given on request whatever the wind


def test_one_real_aircraft_is_believed_only_where_the_wind_allows_its_runway(tmp_path):
    db, engine, watch = watched(tmp_path)
    testville = db.airport("KXXX")
    engine.set_plan(PLAN)
    watch.see([landing(testville, "1L", "a1")])
    assert cleared_runway(db, engine, SOUTH) == "26R"  # eight knots behind runway 1: one aircraft is not enough
    engine.reset()
    assert cleared_runway(db, engine, NORTH_WEST) in ("1L", "1R")  # a headwind on both: the one seen in use


def test_with_weather_the_pilot_has_set_real_aircraft_do_not_send_the_flight_downwind(tmp_path):
    db, engine, watch = watched(tmp_path)
    testville = db.airport("KXXX")
    engine.set_plan(PLAN)
    watch.see([landing(testville, "1L", "a1"), landing(testville, "1L", "a2"), landing(testville, "1L", "a3")])
    assert cleared_runway(db, engine, SOUTH, {"wx_source": 0}) == "26R"
    engine.reset()
    assert cleared_runway(db, engine, NORTH_WEST, {"wx_source": 0}) in ("1L", "1R")  # where the sim's wind allows it


def test_many_aircraft_on_one_runway_leave_its_parallel_out_and_keep_landing_and_leaving_apart(tmp_path):
    db, engine, watch = watched(tmp_path)
    testville = db.airport("KXXX")
    watch.see([landing(testville, "26L", f"a{n}") for n in range(3)] + [leaving(testville, "26R", f"d{n}") for n in range(3)])
    engine.active_runways(testville, issue(SOUTH), raw={**parked(36.002, -115.0), **REAL_WEATHER})
    assert split_runways(runways_in_use(testville, 200, 8)) == (["26L"], ["26R"])


def test_the_real_atis_comes_before_what_the_aircraft_show(tmp_path):
    from tests.test_datis import LAS

    db, engine, _ = real_world(tmp_path, {"KXXX": [{"type": "combined", "datis": LAS}]})
    testville = db.airport("KXXX")
    watch = RunwayWatch(Clock())
    engine.runway_watch = watch
    watch.runways(testville)
    watch.see([landing(testville, "8L", "a1"), landing(testville, "8L", "a2")])
    engine.active_runways(testville, issue(SOUTH), raw={**parked(36.002, -115.0), **REAL_WEATHER})
    assert split_runways(runways_in_use(testville, 200, 8)) == (["26L", "1L"], ["1R", "1L"])


def test_a_runway_too_short_to_be_in_use_is_not_taken_from_a_light_aircraft_landing_on_it(tmp_path):
    from tests.test_runway_choice import GRASS, world

    db, _ = world(tmp_path, GRASS)  # a long paved runway and a grass strip beside it
    grassfield = db.airport("EGWW")
    watch = RunwayWatch(Clock())
    watch.runways(grassfield)
    watch.see([landing(grassfield, "33L", "a1", speed_kt=70.0), landing(grassfield, "33L", "a2", speed_kt=70.0)])
    atis.observed_runways("EGWW", watch.runways(grassfield), True)
    assert runways_in_use(grassfield, 150, 10) == ["15"]  # the wind's choice of the paved runway stands


# ---- asking about the destination before it is near -------------------------------------------------------------


def feed_with_calls(clock):
    calls = []

    def fetch(lat, lon, radius_nm, key=None, clock=None):
        calls.append((round(lat, 2), round(lon, 2), radius_nm))
        return Answer([])

    return RealTraffic(fetch=fetch, clock=clock), calls


def test_the_destination_is_asked_about_from_far_out_and_not_once_it_is_in_the_picture(tmp_path):
    clock = Clock()
    db, _, _ = real_world(tmp_path, {})
    endtown = db.airport("KYYY")  # 34.0, -118.0
    feed, calls = feed_with_calls(clock)
    feed.runways.runways(endtown, ahead=True)

    feed.observe(at(36.0, -118.0, feet=30000))  # 120 miles out
    assert feed.poll()
    assert calls == [(36.0, -118.0, feed.radius_nm), (round(endtown.lat, 2), round(endtown.lon, 2), AHEAD_RADIUS_NM)]
    clock.seconds += 70  # the next look around the aircraft: the airport was asked about a moment ago
    feed.observe(at(35.9, -118.0, feet=30000))
    assert feed.poll() and len(calls) == 3
    clock.seconds += AHEAD_EVERY_S
    feed.observe(at(35.7, -118.0, feet=30000))
    assert feed.poll() and len(calls) == 5 and calls[-1][2] == AHEAD_RADIUS_NM

    clock.seconds += AHEAD_EVERY_S  # twenty miles out: the picture around the aircraft covers the airport
    feed.observe(at(34.33, -118.0, feet=6000))
    assert feed.poll() and len(calls) == 6 and calls[-1][2] == feed.radius_nm


def test_an_airport_ahead_is_not_asked_about_too_far_out_or_parked_or_when_it_is_not_the_destination(tmp_path):
    clock = Clock()
    db, _, _ = real_world(tmp_path, {})
    endtown = db.airport("KYYY")
    feed, calls = feed_with_calls(clock)
    feed.runways.runways(endtown)  # asked about, but not from far out: the airport of a station that was tuned
    feed.observe(at(36.0, -118.0, feet=30000))
    assert feed.poll() and len(calls) == 1

    feed.runways.runways(endtown, ahead=True)
    clock.seconds += 70
    feed.observe(at(39.0, -118.0, feet=30000))  # three hundred miles out
    assert feed.poll() and len(calls) == 2
    clock.seconds += 70
    feed.observe({**at(36.0, -118.0, on_ground=True), "paused": 1})  # paused: nothing ahead is asked about
    assert feed.poll() and len(calls) == 3

    feed.runways.ahead(())  # a plan to somewhere else
    clock.seconds += 70
    feed.observe(at(36.0, -118.0, feet=30000))
    assert feed.poll() and len(calls) == 4


def test_what_is_seen_around_the_destination_is_read_for_that_airport(tmp_path):
    clock = Clock()
    db, _, _ = real_world(tmp_path, {})
    endtown = db.airport("KYYY")
    seen = [landing(endtown, "24", "a1", seen_at=clock.seconds), landing(endtown, "24", "a2", seen_at=clock.seconds)]

    def fetch(lat, lon, radius_nm, key=None, clock=None):
        return Answer(seen if radius_nm == AHEAD_RADIUS_NM else [])

    feed = RealTraffic(fetch=fetch, clock=clock)
    feed.runways.runways(endtown, ahead=True)
    feed.observe(at(36.0, -118.0, feet=30000))
    feed.poll()
    assert feed.runways.runways(endtown).landing == ("24",)
    assert feed.current() == []  # they are not aircraft around the user: not on the map, not for the controllers


# ---- the journal, and a replay ---------------------------------------------------------------------------------


def test_the_journal_notes_the_runways_seen_and_a_replay_is_given_them_back(tmp_path, monkeypatch):
    monkeypatch.setattr("proatc.voice_loop.TRACE_EVERY_S", 3600)
    session, engine, _, _ = session_with_journal(tmp_path, monkeypatch)
    (tmp_path / "other").mkdir()
    db, _, _ = real_world(tmp_path / "other", {})
    endtown = db.airport("KYYY")
    watch = RunwayWatch(Clock())
    watch.runways(endtown)
    watch.see([landing(endtown, "6", "a1"), landing(endtown, "6", "a2")])
    engine.runway_watch, engine._real_weather = watch, True
    session._start_journal()
    session.trace()
    session.trace()
    notes = [line for line in lines(session.log.journal) if line["type"] == "runways"]
    assert len(notes) == 1  # written when it changes, not every twenty seconds
    assert notes[0]["seen"]["KYYY"]["landing"] == ["6"] and notes[0]["real_weather"] is True
    assert "a1" not in str(notes[0])  # the runways, not the aircraft

    atis.forget_runways()
    assert runways_in_use(endtown, 240, 12) == ["24"]  # the wind's choice
    replay.seen_runways(notes[0])
    assert runways_in_use(endtown, 240, 12) == ["6"]
    replay.seen_runways({"type": "runways", "seen": {}, "real_weather": True})
    assert runways_in_use(endtown, 240, 12) == ["24"]


def test_the_journal_notes_the_runways_the_real_atis_gives_and_a_replay_turns_round_with_it(tmp_path, monkeypatch):
    # Found flying into Tampa: the real airport turned round from 1L to 19L while approach was working the flight,
    # read from its real ATIS. The journal kept only the runways real aircraft were seen using, so a replay of the
    # flight never changed runway, and could not show what approach did after the change.
    from proatc.datis import RealRunways

    monkeypatch.setattr("proatc.voice_loop.TRACE_EVERY_S", 3600)
    session, engine, _, _ = session_with_journal(tmp_path, monkeypatch)
    (tmp_path / "other").mkdir()
    db, _, _ = real_world(tmp_path / "other", {})
    endtown = db.airport("KYYY")
    gives = {"KYYY": RealRunways(("6",), ("6",), frozenset(), (("6", "RNAV"),), "6", True)}

    class Atis:
        def runways(self, airport):
            return gives.get(airport.ident)

    engine.real_atis, engine._real_weather = Atis(), True
    engine.real_runways(endtown, {"wx_source": 1})
    session._start_journal()
    session.trace()
    session.trace()
    notes = [line for line in lines(session.log.journal) if line["type"] == "runways"]
    assert len(notes) == 1  # written when it changes, not every twenty seconds
    assert notes[0]["atis"]["KYYY"] == {
        "landing": ["6"], "departing": ["6"], "closed": [], "approaches": [["6", "RNAV"]], "expected": "6",
        "jets_expected": True,
    }  # fmt: skip

    atis.forget_runways()
    assert runways_in_use(endtown, 240, 12) == ["24"]  # the wind's choice
    stand_in = replay.JournalAtis()
    replay.seen_runways(notes[0], stand_in)
    assert runways_in_use(endtown, 240, 12) == ["6"]  # what the real ATIS gave
    # and the replay's engine reads it from there, with the approach the ATIS named and the runway jets expect
    assert stand_in.runways(endtown) == gives["KYYY"]
    gives["KYYY"] = RealRunways(("24",), ("24",))  # the airport turns round
    engine.real_runways(endtown, {"wx_source": 1})
    session.trace()
    notes = [line for line in lines(session.log.journal) if line["type"] == "runways"]
    assert len(notes) == 2 and notes[1]["atis"]["KYYY"]["landing"] == ["24"]
    replay.seen_runways(notes[1], stand_in)
    assert runways_in_use(endtown, 60, 12) == ["24"]


def test_switching_real_traffic_or_real_runways_off_forgets_what_was_seen(tmp_path, monkeypatch):
    session, engine, _, _ = session_with_journal(tmp_path, monkeypatch)
    from proatc.datis import RealAtis

    engine.real_atis = RealAtis(lambda ident: [], background=False)
    session.real_traffic = RealTraffic(fetch=lambda *args, **kwargs: Answer([]))
    session.watch_runways()
    assert engine.runway_watch is session.real_traffic.runways and session.real_traffic.look_ahead
    atis.observed_runways("KYYY", Observed(("6",), (), 2, 0, 2, True), True)
    engine.real_atis = None  # real-world runways switched off
    session.watch_runways()
    assert engine.runway_watch is None and not session.real_traffic.look_ahead and atis.really_in_use("KYYY") == frozenset()
