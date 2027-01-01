"""Where a flight is first told to come down, outside the United States.

Reported from Norway: "the A T C tells you to descend about 10 to 20 miles too early". The rule kept ten miles in hand
before the path everywhere, and the same before every waypoint with a level. It had been set against real arrivals in
the United States, where descents begin early; elsewhere crews leave the cruise where the path begins or after it, and
a clearance that comes before that says "when ready"."""

from __future__ import annotations

import pytest

from proatc import ifr, restrictions
from proatc.intents import Intent
from tests.test_arrival_restrictions import here, on_a_line
from tests.test_arrival_star import arrivals, file  # noqa: F401 (arrivals is a fixture)
from tests.test_flow import NAVFIX, make
from tests.test_ifr import CALLSIGN, at

GATE = ifr.APPROACH_HANDOFF_NM
# Where crews at European airports selected their first lower level, in straight-line miles before (+) or after (-) a
# three degree path to 12,000 ft above the airport, 45 miles out: medians of five days of 2026, by cruising level.
EUROPE = {24000: -14, 28000: -11, 32000: -8, 36000: 2, 40000: 8}


def centre_says(arrivals, feet: int, ident: str = "LFXX"):  # noqa: F811
    db, engine = arrivals
    engine.reset()
    file(engine, "OVER1A", "NORTH", None, cleared=feet)
    centre, destination = engine.centers.on_frequency(127500, 51.0, 0.0), db.airport(ident)
    raw = at(51.0, 2.0, feet=feet, heading=90)
    engine.last_raw = raw

    def due(miles: float):
        engine.flight.descent_given, engine.flight.cleared_ft, engine.flight.pending = False, feet, None
        return ifr._descent_due(engine, centre, raw, CALLSIGN, destination, miles, GATE, False)

    return due


def first_called(due, feet: int) -> tuple[float, str]:
    for tenths in range(3000, 300, -1):
        reply = due(tenths / 10)
        if reply:
            return tenths / 10, reply.text
    raise AssertionError(f"never brought down from {feet}")


@pytest.mark.parametrize("feet", EUROPE)
def test_the_first_descent_comes_where_real_crews_in_europe_are_cleared(arrivals, feet):  # noqa: F811
    miles, text = first_called(centre_says(arrivals, feet), feet)
    beyond = miles - ((feet - 12000) / 300 + GATE)
    assert abs(beyond - EUROPE[feet]) <= 15 and beyond <= 1, f"{beyond:+.1f} miles, real {EUROPE[feet]:+}"
    assert ", when ready, descend flight level" in text  # before the path needs it: theirs to start


@pytest.mark.parametrize("feet", EUROPE)
def test_it_is_no_further_ahead_of_the_path_than_it_takes_to_read_it_back(arrivals, feet):  # noqa: F811
    due = centre_says(arrivals, feet)
    path = (feet - ifr._descent_target(arrivals[1], arrivals[0].airport("LFXX"), track=feet < ifr.LOW_CRUISE_FT)) / 300 + GATE
    assert due(path + 10) is None  # where it was given
    assert due(path + ifr.AHEAD_NM + 0.5) is None
    assert "when ready" in due(path + 1).text
    late = due(path - 1).text  # first seen past it (a centre just called): now
    assert "when ready" not in late and "descend flight level" in late


def test_the_united_states_keep_the_earlier_descent_measured_there(arrivals, monkeypatch):  # noqa: F811
    outside, _ = first_called(centre_says(arrivals, 36000), 36000)
    monkeypatch.setattr(ifr, "_contiguous_us", lambda ident: True)
    inside, _ = first_called(centre_says(arrivals, 36000), 36000)
    assert inside - outside == pytest.approx(10 + 20 - ifr.AHEAD_NM, abs=0.2)


def test_what_is_and_is_not_the_contiguous_united_states():
    assert [ident for ident in ("KTPA", "ENVA", "CYYZ", "PANC", "PHNL", "K1", "TJSJ") if ifr._contiguous_us(ident)] == ["KTPA"]


def test_a_level_by_a_waypoint_is_given_close_to_its_path_and_not_ten_miles_ahead():
    (high,) = on_a_line(("DELTA", "B", 24000, 20000, 60))
    path = 60 + (36000 - 24000) / 300
    for miles, given, at_home in ((path + 9, None, high), (path + 4.5, None, high), (path + 3.5, high, high)):
        assert restrictions.next_due([high], here(miles), 36000, close=True) is given
        assert restrictions.next_due([high], here(miles), 36000) is at_home
    assert restrictions.AHEAD_NM < restrictions.RUN_IN_NM
    # Low, where it has to have slowed down, or at a waypoint with a speed: the miles that takes as well.
    for kind in (on_a_line(("LOWER", "B", 10000, 8000, 40)), on_a_line(("QUICK", "B", 24000, 20000, 60))):
        (slow,) = kind
        slow.speed_kt = 250 if slow.altitude_ft > 10000 else None
        path = slow.miles(here(0)) + (36000 - slow.altitude_ft) / 300
        assert restrictions.next_due([slow], here(path + 8.5), 36000, close=True) is None
        assert restrictions.next_due([slow], here(path + 7.5), 36000, close=True) is slow


def test_an_aircraft_still_coming_down_to_the_waypoint_is_not_told_it_was_to_be_level():
    """A waypoint counts as crossed from five miles before it: on a good path down there, 1,500 ft are still to go."""
    (given,) = on_a_line(("DELTA", "B", 24000, 20000, 60))
    given.issued = True
    assert not restrictions.late(given, 24000 + 1500 + 600, given.miles(here(65)))
    assert restrictions.late(given, 24000 + 1500 + 900, given.miles(here(65)))  # it can no longer make it
    assert restrictions.late(given, 24800, given.miles(here(60)))


def test_a_descent_asked_for_again_still_has_its_waypoint(tmp_path):
    """Asked again once it was given, the level was said without "level by": the waypoint was no longer part of it, and
    the flight was told off for missing it."""
    _, engine, centers, _ = make(tmp_path, navfix=NAVFIX)
    engine.flight.cleared_ft = 36000
    west = centers.on_frequency(127500, 51.0, 0.0)
    engine.handle(Intent("check_in"), west, None, at(51.0, 0.5, feet=36000, heading=90))
    here = at(51.0, 1.2, feet=36000, heading=90)
    assert "flight level one zero zero, level by Delta" in engine.tick(west, None, here).text
    engine.flight.pending = None
    again = engine.handle(Intent("request_descent"), west, None, here)
    assert again.text.endswith("descend flight level one zero zero, level by Delta")
    assert again.expect == {"altitude": 10000}


def test_over_high_ground_to_a_tower_the_ten_miles_are_kept(arrivals, monkeypatch):  # noqa: F811
    """Flown by the sweep from Zhob to Qazvin: held up by high ground until 27 miles out and handed to a tower at 25,
    the flight had no miles left to lose the rest in, and came over the threshold at 5,300 ft."""
    due = centre_says(arrivals, 36000)
    tower = 25
    low = (36000 - 13000) / 300 + tower
    assert ifr._clear_target(arrivals[1], arrivals[0].airport("LFXX")) == 13000  # 12,300, rounded up
    monkeypatch.setitem(due.__globals__, "GATE", tower)
    assert due(low + 4) is None and "when ready" in due(low + 2).text  # level ground: as everywhere
    monkeypatch.setattr(ifr, "_above_terrain", lambda engine, destination, raw, target: 20000)
    high = (36000 - 20000) / 300 + tower
    assert due(high + 14) is None and "when ready" in due(high + 12).text
    assert "when ready" not in due(high + 9).text
    monkeypatch.setitem(due.__globals__, "GATE", ifr.APPROACH_HANDOFF_NM)  # to approach there are miles enough
    high = (36000 - 20000) / 300 + ifr.APPROACH_HANDOFF_NM
    assert due(high + 5) is None and "when ready" in due(high + 2).text
