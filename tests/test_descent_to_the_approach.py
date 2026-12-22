"""An aircraft cleared for its approach far from the fix it begins at is not sent down at once.

Reported of 0.55.0, into Ocean City (26N): cleared from 8,000 to 2,100 ft for an R NAV approach 45 miles out, more than 30
miles before the fix. A controller gives the altitude to cross the fix at, and leaves the descent to the pilot."""

import math

import pytest

from proatc import ifr
from proatc.intents import Intent
from proatc.navdata import distance_nm
from tests.test_ifr import CALLSIGN, at
from tests.test_procedures import FIXES, STAR, WESTERLY
from tests.test_realism import make

APPROACH_ONLY = [line for line in STAR if line.startswith("APPCH")]


def cleared(tmp_path, monkeypatch, miles_north: float, feet: float, faa: bool = False):
    """An arrival with this many miles to the fix Iafne, which is crossed at 4,000 ft, checking in with approach."""
    if faa:
        monkeypatch.setattr(ifr, "uses_faa_style", lambda ident: True)
    _, engine, approach, _ = make(tmp_path, east=APPROACH_ONLY, navfix=FIXES)
    raw = at(51.2 + miles_north / 60, 5.75, feet=feet, heading=180)
    return engine, approach, raw, engine.handle(Intent("check_in"), approach, WESTERLY, raw)


def test_far_from_the_fix_the_pilot_is_given_the_altitude_to_cross_it_at(tmp_path, monkeypatch):
    engine, approach, raw, reply = cleared(tmp_path, monkeypatch, 28, 8000)
    assert reply.text == (
        f"{CALLSIGN}, Eastfield Approach, identified, route direct Iafne, cross Iafne at or above altitude four thousand feet, "
        "Q N H one zero one three, cleared R NAV approach runway two seven via Iafne, report established"
    )
    assert reply.expect == {"altitude": 4000, "runway": "27"} and "descend" not in reply.text
    flight = engine.flight
    assert flight.cleared_ft == 4000 and flight.descent_discretion
    # Level at 8,000 ft for as long as the pilot likes: nothing is said about it.
    flight.pending = None
    for miles in (26, 23, 20, 17):
        assert engine.tick(approach, WESTERLY, at(51.2 + miles / 60, 5.75, feet=8000, heading=180)) is None
    # Asked again, the level is still the pilot's to start down to.
    again = engine.handle(Intent("request_descent"), approach, WESTERLY, at(51.5, 5.75, feet=8000, heading=180))
    assert again.text == f"{CALLSIGN}, when ready, descend, cross Iafne at or above altitude four thousand feet"
    assert again.expect == {"altitude": 4000}


def test_close_to_the_fix_the_descent_is_given_as_before(tmp_path, monkeypatch):
    engine, _, _, reply = cleared(tmp_path, monkeypatch, 20, 8000)
    assert "route direct Iafne, descend altitude four thousand feet" in reply.text and "cross" not in reply.text
    assert not engine.flight.descent_discretion


def test_under_the_faa_it_is_said_as_there(tmp_path, monkeypatch):
    _, _, _, reply = cleared(tmp_path, monkeypatch, 28, 8000, faa=True)
    assert "proceed direct Iafne, cross Iafne at or above four thousand" in reply.text
    assert "cleared R NAV approach runway two seven via Iafne" in reply.text and "descend" not in reply.text


@pytest.mark.parametrize("feet", [5000, 6000, 7000, 8000, 9000, 10000])
def test_a_descent_is_never_given_long_before_it_is_needed(tmp_path, monkeypatch, feet):
    for miles in range(8, 60, 4):
        folder = tmp_path / str(miles)
        folder.mkdir()
        _, _, _, reply = cleared(folder, monkeypatch, miles, feet)
        if "via Iafne" not in reply.text:
            continue  # too high to be down by then: vectors
        spare = miles - (feet - 4000) / 318
        assert ("cross Iafne at or above" in reply.text) == (spare > ifr.EARLY_NM), (miles, reply.text)


def test_the_altitude_must_be_read_back_and_too_low_before_the_fix_is_told(tmp_path, monkeypatch):
    engine, approach, raw, _ = cleared(tmp_path, monkeypatch, 28, 8000)
    wrong = engine.handle(Intent("readback", altitude=3000, runway="27"), approach, WESTERLY, raw)
    assert "negative" in wrong.text and "four thousand" in wrong.text
    engine.handle(Intent("readback", altitude=4000, runway="27"), approach, WESTERLY, raw)
    assert engine.flight.pending is None
    low = at(51.2 + 20 / 60, 5.75, feet=3300, heading=180) | {"vs_fpm": -900.0}
    ifr.watch_level(engine.flight, raw)
    ifr.watch_level(engine.flight, at(51.55, 5.75, feet=4000, heading=180))
    told = engine.tick(approach, WESTERLY, low)
    assert told is not None and told.event == "level_bust"


@pytest.mark.parametrize("ft_per_nm", [0, 318, 700])
def test_a_pilot_still_high_at_the_fix_is_told_only_when_too_high_for_the_approach(tmp_path, monkeypatch, ft_per_nm):
    """The descent is the pilot's to begin: one who never does is asked about it on final, and one who begins at the fix
    and is on the glide path in time is sent to the tower."""
    engine, approach, raw, _ = cleared(tmp_path, monkeypatch, 28, 8000)
    engine.handle(Intent("readback", altitude=4000, runway="27"), approach, WESTERLY, raw)
    here, feet, said, past_fix = (raw["lat"], raw["lon"]), 8000.0, [], False
    for leg in engine.flight.arrival.plan.legs:
        while (miles := distance_nm(*here, *leg.end)) > 0.3 and not said:
            east, north = (leg.end[1] - here[1]) * 0.63, leg.end[0] - here[0]
            here = (here[0] + (leg.end[0] - here[0]) * 0.25 / miles, here[1] + (leg.end[1] - here[1]) * 0.25 / miles)
            if past_fix:
                feet = max(feet - 0.25 * ft_per_nm, 300 + 318 * distance_nm(*here, 51.0, 5.37)) if ft_per_nm else feet
            heading = math.degrees(math.atan2(east, north)) % 360
            told = engine.tick(approach, WESTERLY, at(*here, feet=feet, heading=heading, speed=90))
            said += [told.text] if told else []
        past_fix = True
    assert ("contact Eastfield Tower" if ft_per_nm else "you appear well above the glide path") in said[0]
