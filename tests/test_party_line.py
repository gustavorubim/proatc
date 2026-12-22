"""Real aircraft heard on the frequency: what a controller of the tuned station says to the real aircraft
around, as each is seen to do it. Sound only. Every aircraft here is made up."""

from __future__ import annotations

import math
import random
import threading
from dataclasses import replace

from proatc import partyline
from proatc.atis import AtisBook
from proatc.config import Config
from proatc.partyline import AGAIN_S, FRESH_S, REMEMBER_S, PartyLine, spoken
from proatc.radio import AtisBroadcaster
from tests.test_ifr import ISSUE, at
from tests.test_radio_loop import FakeBridge, FakePlayer, FakeTts
from tests.test_realism import make

EAST_27 = (51.0, 5.37)  # the threshold of runway 27 at Eastfield, which lands to the west
WEST_27 = (51.0, -0.98)  # and of runway 27 at Westfield
MILE_LON = 1 / (60 * math.cos(math.radians(51.0)))  # a mile east, in degrees of longitude
OWN = at(51.2, 5.0, feet=6000)


class Clock:
    def __init__(self):
        self.seconds = 1000.0

    def __call__(self) -> float:
        return self.seconds


def real(ident: str, lat: float, lon: float, feet: float | None = 3000.0, callsign: str = "BAW123", **more) -> dict:
    """One real aircraft as the feed's snapshot lists it: in the air unless `feet` is None."""
    return {
        "id": ident, "lat": lat, "lon": lon, "altitude_ft": feet, "heading_true": 270.0, "speed_kt": 140, "vertical_fpm": 0,
        "on_ground": feet is None, "kind": "A320", "callsign": callsign, "registration": "", "selected_ft": None,
        "selected_heading": None, "age_s": 1.0, "ignored": "", "distance_nm": 5.0, **more,
    }  # fmt: skip


def final(ident: str, miles: float, threshold=EAST_27, elevation: float = 300.0, **more) -> dict:
    """On a three degree path to runway 27, this many miles out."""
    return real(ident, threshold[0], threshold[1] + miles * MILE_LON, elevation + 320 * miles, vertical_fpm=-700, **more)


class Frequency:
    """One station listened to over time: each `hear` is a later look at the real aircraft."""

    def __init__(self, engine, station, issue=ISSUE, rng=None):
        self.engine, self.station, self.issue = engine, station, issue
        self.clock = Clock()
        self.party = PartyLine(self.clock, rng)

    def hear(self, *aircraft, after: float = 5.0, own: str = "") -> list[str]:
        self.clock.seconds += after
        self.party.listen(self.station, self.issue, self.engine, {**OWN, "real_traffic": list(aircraft)}, own)
        said = []
        while True:
            call = self.party.take()
            if call is None:
                return said
            said += [call.said, call.answered]


# ---- the tower ---------------------------------------------------------------------------------------------------


def test_the_tower_clears_a_real_arrival_to_land_as_it_comes_inside_six_miles_and_only_once(tmp_path):
    _, engine, _, tower = make(tmp_path)
    radio = Frequency(engine, tower)
    assert radio.hear(final("a1", 9.0)) == []  # still approach's
    said = radio.hear(final("a1", 5.0))
    assert said[0].startswith("Speedbird one two three, runway two seven, cleared to land, wind two seven zero")
    assert said[1] == "Cleared to land runway two seven, Speedbird one two three"
    assert radio.hear(final("a1", 3.0)) == [] and radio.hear(final("a1", 1.0)) == []
    assert radio.party.speaking() == {"a1"}  # marked on the map
    assert radio.party.note() == {"on_frequency": 1, "queued": 1, "said": 1, "dropped": 0}


def test_the_second_on_final_is_told_to_continue_and_cleared_when_the_first_is_down(tmp_path):
    _, engine, _, tower = make(tmp_path)
    radio = Frequency(engine, tower)
    radio.hear(final("a1", 9.0), final("a2", 12.0, callsign="DLH456"))
    assert "cleared to land" in radio.hear(final("a1", 3.0), final("a2", 9.0, callsign="DLH456"))[0]
    said = radio.hear(final("a1", 1.5), final("a2", 5.5, callsign="DLH456"))
    assert said[0] == "Lufthansa four five six, continue approach runway two seven, number two"
    landed = real("a1", 51.0, 5.36, None, speed_kt=90)
    said = radio.hear(landed, final("a2", 3.0, callsign="DLH456"), after=AGAIN_S + 1)
    assert said[0].startswith("Lufthansa four five six, runway two seven, cleared to land")


def test_a_frequency_just_tuned_does_not_catch_up_on_what_was_said_before(tmp_path):
    _, engine, _, tower = make(tmp_path)
    radio = Frequency(engine, tower)
    assert radio.hear(final("a1", 3.0)) == []  # cleared to land before this frequency was tuned
    assert radio.hear(final("a1", 2.0)) == []
    assert radio.party.talking_to == 1  # but it is the tower's aircraft
    # The journal can tell this silence from an empty frequency: an aircraft was on it, and no call was made.
    assert radio.party.note() == {"on_frequency": 1, "queued": 0, "said": 0, "dropped": 0}


def test_a_call_is_not_made_again_to_an_aircraft_the_feed_lost_for_a_moment(tmp_path):
    db, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, db.station(118100, 51.0, -1.0))
    radio.hear(final("a1", 9.0, WEST_27, 100.0))
    assert "cleared to land" in radio.hear(final("a1", 5.0, WEST_27, 100.0))[0]
    assert radio.hear(after=AGAIN_S + 1) == []  # an answer of the feed without it, or none in time
    assert radio.hear(final("a1", 2.0, WEST_27, 100.0)) == []  # it is back: cleared to land already
    # An arrival is still one after a gap: sent to ground as it slows on the runway, not cleared for takeoff.
    assert radio.hear() == []
    slow = real("a1", 51.0, -0.985, None, speed_kt=30)  # in the first part of the runway, as a departure would be
    assert radio.hear(slow, after=AGAIN_S + 1)[0] == "Speedbird one two three, contact Westfield Ground one two one decimal seven"
    # Gone for good, what was said to it is forgotten: the same airframe, later in the day, is another flight.
    assert radio.hear(after=REMEMBER_S + 1) == [] and radio.party._heard == {}
    assert "cleared for takeoff" in radio.hear(real("a1", 51.0, -0.983, None, speed_kt=8))[0]
    # As it is where nothing listened for a long while (no station tuned): what is remembered is too old to use.
    radio.hear(final("a2", 9.0, WEST_27, 100.0))
    radio.clock.seconds += REMEMBER_S + 1
    assert "cleared to land" in radio.hear(final("a2", 5.0, WEST_27, 100.0))[0]
    radio.clock.seconds += REMEMBER_S + 1
    assert "cleared to land" in radio.hear(final("a2", 4.0, WEST_27, 100.0))[0]


def test_the_tower_clears_a_real_departure_for_takeoff_and_sends_it_to_departure(tmp_path):
    db, engine, _, _ = make(tmp_path)
    tower = db.station(118100, 51.0, -1.0)  # Westfield, which has a departure controller and a ground controller
    radio = Frequency(engine, tower)
    holding = real("d1", 51.004, -0.985, None, speed_kt=0)
    assert radio.hear(holding) == []
    lined_up = real("d1", 51.0, -0.983, None, speed_kt=8)  # on the runway, near its start, pointing along it
    said = radio.hear(lined_up)
    assert said[0].startswith("Speedbird one two three, runway two seven, cleared for takeoff, wind")
    assert said[1] == "Cleared for takeoff runway two seven, Speedbird one two three"
    assert radio.hear(real("d1", 51.0, -1.0, None, speed_kt=120)) == []  # rolling
    climbing = real("d1", 51.0, -1.04, 1300.0, speed_kt=165, vertical_fpm=2400)
    said = radio.hear(climbing, after=AGAIN_S + 1)
    assert said == [
        "Speedbird one two three, contact Westfield Departure one two five decimal five",
        "One two five decimal five, Speedbird one two three",
    ]


def test_a_real_arrival_slowing_on_the_runway_is_sent_to_ground_and_not_cleared_for_takeoff(tmp_path):
    db, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, db.station(118100, 51.0, -1.0))
    radio.hear(final("a1", 9.0, WEST_27, 100.0))
    radio.hear(final("a1", 4.0, WEST_27, 100.0))  # cleared to land
    rolling = real("a1", 51.0, -0.99, None, speed_kt=95)  # in the first part of the runway, as a departure would be
    assert radio.hear(rolling, after=AGAIN_S + 1) == []
    slow = real("a1", 51.0, -1.01, None, speed_kt=25)
    assert radio.hear(slow, after=AGAIN_S + 1)[0] == "Speedbird one two three, contact Westfield Ground one two one decimal seven"


# ---- approach, departure and the centre --------------------------------------------------------------------------


def test_a_new_selected_altitude_is_a_new_level_from_approach(tmp_path):
    _, engine, approach, _ = make(tmp_path)
    radio = Frequency(engine, approach)
    there = (51.3, 5.9)
    assert radio.hear(real("a1", *there, 9000.0, selected_ft=9000)) == []
    said = radio.hear(real("a1", *there, 9000.0, selected_ft=5000))
    assert said == [
        "Speedbird one two three, descend altitude five thousand feet",
        "Descend altitude five thousand feet, Speedbird one two three",
    ]
    assert radio.hear(real("a1", *there, 8200.0, selected_ft=5000, vertical_fpm=-1500)) == []  # the same level: said once
    # Rationed: a second instruction to the same aircraft within forty seconds is not heard.
    assert radio.hear(real("a1", *there, 7000.0, selected_ft=4000, vertical_fpm=-1500)) == []
    said = radio.hear(real("a1", *there, 5200.0, selected_ft=3000, vertical_fpm=-1500), after=AGAIN_S + 1)
    assert said[0] == "Speedbird one two three, descend altitude three thousand feet"
    # A selected altitude the aircraft is already at is not an instruction, and one that appears is not a change.
    assert radio.hear(real("a1", *there, 3000.0, selected_ft=3300), after=AGAIN_S + 1) == []
    assert radio.hear(real("a2", *there, 6000.0, selected_ft=4000, callsign="AFR90"), after=AGAIN_S + 1) == []


def test_an_altitude_set_for_the_landing_or_for_a_go_around_is_not_a_clearance(tmp_path):
    _, engine, approach, _ = make(tmp_path)
    radio = Frequency(engine, approach)
    there = (51.1, 5.9)
    radio.hear(real("a1", *there, 4000.0, selected_ft=3000, vertical_fpm=-800))
    # On the way down, the crew set the altitude a go-around climbs to: nobody told it to climb.
    assert radio.hear(real("a1", *there, 3600.0, selected_ft=5000, vertical_fpm=-800)) == []
    # Or the airport's elevation, for the landing (Eastfield is at 300 ft).
    assert radio.hear(real("a1", *there, 3200.0, selected_ft=500, vertical_fpm=-800), after=AGAIN_S + 1) == []


def test_a_new_selected_heading_is_a_vector_and_one_that_joins_final_comes_with_the_approach(tmp_path):
    _, engine, approach, _ = make(tmp_path)
    radio = Frequency(engine, approach)
    north = (51.08, 5.37 + 12 * MILE_LON)  # twelve miles out along the final of runway 27, five miles north of it
    radio.hear(real("a1", *north, 4000.0, heading_true=180.0, selected_heading=180))
    said = radio.hear(real("a1", *north, 4000.0, heading_true=180.0, selected_heading=240))
    assert said == [
        "Speedbird one two three, turn right heading two four zero, cleared I L S approach runway two seven",
        "Right heading two four zero, cleared I L S approach runway two seven, Speedbird one two three",
    ]
    far = (51.5, 6.2)
    radio.hear(real("a2", *far, 9000.0, heading_true=200.0, selected_heading=200, callsign="DLH456"))
    said = radio.hear(real("a2", *far, 9000.0, heading_true=200.0, selected_heading=150, callsign="DLH456"))
    assert said[0] == "Lufthansa four five six, turn left heading one five zero"
    # A heading the autopilot is merely following, or one the aircraft already flies, is not a vector.
    radio.hear(real("a3", *far, 9000.0, heading_true=90.0, selected_heading=90, callsign="AFR90"))
    assert radio.hear(real("a3", *far, 9000.0, heading_true=117.0, selected_heading=117, callsign="AFR90")) == []
    assert radio.hear(real("a3", *far, 9000.0, heading_true=120.0, selected_heading=133, callsign="AFR90")) == []


def test_approach_sends_a_real_arrival_on_final_to_the_tower(tmp_path):
    _, engine, approach, _ = make(tmp_path)
    radio = Frequency(engine, approach)
    radio.hear(real("a1", 51.1, 5.8, 4000.0))
    said = radio.hear(final("a1", 7.5))
    assert said == [
        "Speedbird one two three, contact Eastfield Tower one one niner decimal one",
        "One one niner decimal one, Speedbird one two three",
    ]
    assert radio.hear(final("a1", 4.0), after=AGAIN_S + 1) == []  # the tower's from here: not heard on approach


def test_an_arrival_just_cleared_for_the_approach_is_still_sent_to_the_tower(tmp_path):
    """From nine minutes of real traffic around New York: not one arrival was, each had been spoken to on the way in."""
    _, engine, approach, _ = make(tmp_path)
    radio = Frequency(engine, approach)
    radio.hear(real("a1", 51.1, 5.8, 4500.0, selected_ft=5000))
    assert "descend" in radio.hear(final("a1", 9.0, selected_ft=2000))[0]
    assert radio.hear(final("a1", 7.6, selected_ft=2000), after=20) == []
    assert "contact Eastfield Tower" in radio.hear(final("a1", 6.9, selected_ft=2000), after=25)[0]


def test_an_arrival_whose_way_in_curves_round_to_the_runway_is_sent_to_the_tower_too(tmp_path):
    """Runway 13L at Kennedy: lined up with the runway in the last mile only."""
    _, engine, approach, _ = make(tmp_path)
    radio = Frequency(engine, approach)
    north = {"heading_true": 180.0, "speed_kt": 180, "vertical_fpm": -900}  # at right angles to runway 27
    radio.hear(real("a1", 51.25, 5.33, 4500.0, **north), real("a2", 51.25, 5.33, 4500.0, **north, callsign="AFR90"))
    said = radio.hear(
        real("a1", 51.12, 5.33, 2300.0, **north),
        real("a2", 51.12, 5.33, 2300.0, **{**north, "heading_true": 0.0}, callsign="AFR90"),  # flying away
        after=60,
    )
    assert said[0].startswith("Speedbird one two three, contact Eastfield Tower") and len(said) == 2


def test_departure_identifies_a_real_departure_and_climbs_it(tmp_path):
    db, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, db.station(125500, 51.0, -1.0))
    radio.hear(real("x9", 51.4, -1.6, 9000.0, callsign="AFR90"))  # the frequency has been tuned for a while
    said = radio.hear(real("d1", 51.0, -1.09, 2600.0, speed_kt=190, vertical_fpm=2500, selected_ft=12000))
    assert said == [
        "Speedbird one two three, radar contact, climb flight level one two zero",
        "Climb flight level one two zero, Speedbird one two three",
    ]
    level = real("a1", 51.2, -1.3, 5000.0, callsign="DLH456")  # not climbing: an arrival, on approach's frequency
    assert radio.hear(level) == [] and radio.party.talking_to == 0


def test_the_centre_is_heard_changing_the_levels_of_real_aircraft_in_the_cruise(tmp_path):
    _, engine, _, _ = make(tmp_path)
    centre = engine.centers.station_for(engine.centers.at(51.0, 0.0, 30000))
    radio = Frequency(engine, centre, issue=None)
    radio.hear(real("c1", 51.5, 0.5, 34000.0, selected_ft=34000), real("low", 51.2, 0.2, 4000.0, selected_ft=4000))
    said = radio.hear(real("c1", 51.5, 0.5, 34000.0, selected_ft=30000), real("low", 51.2, 0.2, 4000.0, selected_ft=2000))
    assert said == [
        "Speedbird one two three, descend flight level three zero zero",
        "Descend flight level three zero zero, Speedbird one two three",
    ]  # the one at four thousand feet is not the centre's


# ---- from one controller to the next -----------------------------------------------------------------------------


def centre_at(engine, lat: float, lon: float):
    return engine.centers.station_for(engine.centers.at(lat, lon, 30000))


def test_departure_sends_a_real_departure_to_the_centre_once_and_talks_to_it_no_more(tmp_path):
    db, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, db.station(125500, 51.0, -1.0))
    climbing = {"speed_kt": 280, "vertical_fpm": 2200, "callsign": "AFR90"}
    radio.hear(real("d1", 51.0, -1.15, 5000.0, selected_ft=12000, **climbing))
    assert radio.hear(real("d1", 51.0, -1.25, 9000.0, selected_ft=12000, **climbing), after=AGAIN_S + 1) == []  # not yet
    said = radio.hear(real("d1", 51.0, -1.4, 11000.0, selected_ft=12000, **climbing), after=AGAIN_S + 1)
    assert said == [
        "Air France niner zero, contact Westland Control one two seven decimal five",
        "One two seven decimal five, Air France niner zero",
    ]
    # A new level after that is the centre's to give.
    assert radio.hear(real("d1", 51.0, -1.5, 13000.0, selected_ft=33000, **climbing), after=AGAIN_S + 1) == []


def test_a_low_aircraft_far_from_the_airport_is_not_sent_to_the_centre(tmp_path):
    db, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, db.station(125500, 51.0, -1.0))
    light = {"speed_kt": 110, "vertical_fpm": 600}
    radio.hear(real("d1", 51.0, -1.9, 3000.0, **light))
    assert radio.hear(real("d1", 51.0, -2.0, 3600.0, **light), after=AGAIN_S + 1) == []  # 37 miles out
    assert "contact Westland" in radio.hear(real("d1", 51.0, -2.02, 7000.0, **light), after=AGAIN_S + 1)[0]


def test_a_hand_off_waits_until_the_last_call_is_over_and_is_not_left_out(tmp_path):
    db, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, db.station(125500, 51.0, -1.0))
    climbing = {"speed_kt": 280, "vertical_fpm": 2200}
    radio.hear(real("d1", 51.0, -1.15, 9500.0, selected_ft=10000, **climbing))
    assert "climb" in radio.hear(real("d1", 51.0, -1.2, 9900.0, selected_ft=24000, **climbing), after=AGAIN_S + 1)[0]
    assert radio.hear(real("d1", 51.0, -1.25, 10800.0, selected_ft=24000, **climbing)) == []  # five seconds later
    said = radio.hear(real("d1", 51.0, -1.3, 11500.0, selected_ft=24000, **climbing), after=AGAIN_S)
    assert "contact Westland Control" in said[0]


def test_the_centre_sends_a_real_aircraft_to_the_next_one_before_the_boundary(tmp_path):
    _, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, centre_at(engine, 51.0, 0.0), issue=None)
    east = {"heading_true": 90.0, "speed_kt": 450, "callsign": "DLH456"}  # the boundary is at two degrees east
    assert radio.hear(real("c1", 51.0, 1.0, 34000.0, **east)) == []
    assert radio.hear(real("c1", 51.0, 1.4, 34000.0, **east), after=60) == []  # 23 miles before it
    said = radio.hear(real("c1", 51.0, 1.8, 34000.0, **east), after=60)  # 8 miles
    assert said == [
        "Lufthansa four five six, contact Eastland Control one three two decimal one",
        "One three two decimal one, Lufthansa four five six",
    ]
    assert radio.hear(real("c1", 51.0, 1.9, 34000.0, **east), after=60) == []
    west = {"heading_true": 270.0, "speed_kt": 450, "callsign": "AFR90"}  # and one flying away from it is not sent there
    assert radio.hear(real("c2", 51.0, 1.8, 34000.0, **west), after=60) == []


def test_the_centre_sends_a_real_arrival_to_the_approach_of_the_airport_it_comes_down_to(tmp_path):
    _, engine, approach, _ = make(tmp_path)
    radio = Frequency(engine, centre_at(engine, 51.0, 5.0), issue=None)
    down = {"heading_true": 270.0, "speed_kt": 320, "vertical_fpm": -1800, "callsign": "KLM12"}
    radio.hear(real("a1", 51.0, 7.4, 26000.0, **down))
    assert radio.hear(real("a1", 51.0, 6.6, 21000.0, **down), after=60) == []  # too high yet
    said = radio.hear(real("a1", 51.0, 6.3, 16500.0, **down), after=60)
    assert said[0].startswith("K L M one two, contact Eastfield Approach ")
    # One that comes down past the airport, and one that only comes a little lower, stay with the centre.
    past = {**down, "heading_true": 0.0, "callsign": "SWR5"}
    level = {**down, "vertical_fpm": 0, "callsign": "SWR6"}
    assert radio.hear(real("p1", 51.0, 6.3, 16600.0, **past), real("p2", 51.0, 6.3, 16600.0, **level)) == []
    assert radio.hear(real("p1", 51.05, 6.3, 16500.0, **past), real("p2", 51.0, 6.28, 16600.0, **level), after=60) == []


def test_of_two_airports_ahead_the_arrival_is_coming_down_to_the_main_one(tmp_path, monkeypatch):
    _, engine, approach, _ = make(tmp_path)
    main = approach.airport
    short = [replace(runway, length_m=1900) for runway in main.runways]
    named = [replace(freq, label="SMALLTOWN APP", khz=119900) for freq in main.freqs if freq.kind == "approach"]
    small = replace(main, ident="LFSM", name="Smalltown", lon=main.lon + 0.1, runways=short, freqs=named)
    monkeypatch.setattr(engine.db, "with_runway", lambda lat, lon, radius, length, limit=12: [(31.0, small), (35.0, main)])
    radio = Frequency(engine, centre_at(engine, 51.0, 5.0), issue=None)
    down = {"heading_true": 270.0, "speed_kt": 320, "vertical_fpm": -1800}
    radio.hear(real("a1", 51.0, 6.5, 19500.0, **down))
    assert "contact Eastfield Approach" in radio.hear(real("a1", 51.0, 6.3, 16500.0, **down), after=60)[0]


def test_the_first_call_on_the_new_frequency_is_answered_only_when_it_was_seen_on_the_old_one(tmp_path):
    _, engine, approach, _ = make(tmp_path)
    radio = Frequency(engine, approach)
    down = {"heading_true": 270.0, "speed_kt": 300, "vertical_fpm": -1800}
    radio.hear(real("a1", 51.0, 6.3, 18500.0, **down))  # with the centre
    said = radio.hear(real("a1", 51.0, 6.25, 16900.0, **down))
    assert said == [
        "Speedbird one two three, radar contact, expect vectors runway two seven",
        "Expecting vectors runway two seven, Speedbird one two three",
    ]
    # Around a city most of the aircraft that come near are going somewhere else: level, or not towards this airport.
    level, past = {**down, "vertical_fpm": 0, "callsign": "SWR5"}, {**down, "heading_true": 0.0, "callsign": "SWR6"}
    radio.hear(real("o1", 51.0, 6.3, 18500.0, **level), real("o2", 51.0, 6.3, 18500.0, **past), after=60)
    assert radio.hear(real("o1", 51.0, 6.25, 16900.0, **level), real("o2", 51.05, 6.3, 16900.0, **past)) == []
    # New in the feed, but nobody saw it come: it may have been on the frequency all along.
    assert radio.hear(real("a2", 51.0, 6.2, 9000.0, callsign="AFR90", **down), after=60) == []


def test_a_frequency_tuned_again_starts_afresh(tmp_path):
    """An aircraft the centre has sent on is not forgotten as one it may talk to when the user comes back to it."""
    _, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, centre_at(engine, 51.0, 0.0), issue=None)
    east = {"heading_true": 90.0, "speed_kt": 450}
    radio.hear(real("c1", 51.0, 1.0, 34000.0, **east))
    assert "contact Eastland" in radio.hear(real("c1", 51.0, 1.85, 34000.0, **east), after=60)[0]
    radio.station = centre_at(engine, 51.0, 5.0)
    radio.hear(real("c1", 51.0, 2.1, 34000.0, selected_ft=34000, **east))
    said = radio.hear(real("c1", 51.0, 2.3, 34000.0, selected_ft=36000, **east), after=AGAIN_S + 1)
    assert said[0] == "Speedbird one two three, climb flight level three six zero"
    # Turned back to the first centre, and the user with it: that one talks to it again.
    radio.station = centre_at(engine, 51.0, 0.0)
    radio.hear(real("c1", 51.0, 1.0, 36000.0, selected_ft=36000, **{**east, "heading_true": 270.0}), after=60)
    said = radio.hear(real("c1", 51.0, 0.9, 36000.0, selected_ft=32000, **{**east, "heading_true": 270.0}), after=60)
    assert said[0] == "Speedbird one two three, descend flight level three two zero"


def test_the_same_instruction_is_put_in_more_than_one_way_and_always_carries_its_numbers(tmp_path):
    _, engine, _, tower = make(tmp_path)
    centre = centre_at(engine, 51.0, 0.0)
    landing, levels, onward = set(), set(), set()
    for seed in range(40):
        radio = Frequency(engine, tower, rng=random.Random(seed))
        radio.hear(final("a1", 7.0))
        said, answered = radio.hear(final("a1", 5.0))
        assert "runway two seven, cleared to land" in said and "Speedbird one two three" in answered
        assert "land" in answered and "two seven" in answered
        landing.add((said, answered))
        radio = Frequency(engine, centre, issue=None, rng=random.Random(seed))
        radio.hear(real("c1", 51.5, 0.5, 34000.0, selected_ft=34000))
        said, answered = radio.hear(real("c1", 51.5, 0.5, 34000.0, selected_ft=30000))
        assert "flight level three zero zero" in said and "flight level three zero zero" in answered.replace("Flight", "flight")
        assert said != answered
        levels.add((said, answered))
        said, answered = radio.hear(
            real("c1", 51.0, 1.85, 34000.0, selected_ft=30000, heading_true=90.0, speed_kt=450), after=AGAIN_S + 1
        )
        assert "Eastland Control" in said and all("one three two decimal one" in line.lower() for line in (said, answered))
        onward.add((said, answered))
    assert len(landing) >= 3 and len(levels) >= 3 and len(onward) >= 4


# ---- the ground --------------------------------------------------------------------------------------------------


def test_ground_taxies_a_real_aircraft_out_when_it_begins_to_move_and_in_when_it_has_landed(tmp_path):
    db, engine, _, _ = make(tmp_path)
    radio = Frequency(engine, db.station(121700, 51.0, -1.0))
    stand = (51.004, -1.0)
    radio.hear(real("g1", *stand, None, speed_kt=0))
    assert radio.hear(real("g1", *stand, None, speed_kt=0)) == []
    said = radio.hear(real("g1", *stand, None, speed_kt=12))
    assert said == [
        "Speedbird one two three, taxi to holding point runway two seven",
        "Taxi to holding point runway two seven, Speedbird one two three",
    ]
    assert radio.hear(real("g1", 51.003, -0.99, None, speed_kt=15), after=AGAIN_S + 1) == []  # once

    radio.hear(final("a1", 2.0, WEST_27, 100.0, callsign="DLH456"))  # seen in the air: it is an arrival
    said = radio.hear(real("a1", 51.002, -1.0, None, speed_kt=14, callsign="DLH456"))
    assert said[0] == "Lufthansa four five six, taxi to the apron"


# ---- who is spoken to, and when ---------------------------------------------------------------------------------


def test_callsigns_are_said_as_a_controller_says_them_and_the_users_own_flight_is_never_heard(tmp_path):
    assert spoken({"callsign": "DAL1063"}) == "Delta one zero six three"
    assert spoken({"callsign": "SKW3052"}) == "SkyWest three zero five two"  # a regional airline
    assert spoken({"callsign": "XQZ77"}) == "X-ray Quebec Zulu seven seven"  # an airline with no known name: spelled
    assert spoken({"callsign": "N123AB"}) == "November one two three Alfa Bravo"
    assert spoken({"callsign": "REACH123"}) == "Reach one two three"  # a word and a number: said as they are
    assert spoken({"callsign": "GABCD"}) == "Golf Alfa Bravo Charlie Delta"  # a registration with no number: spelled
    assert spoken({"callsign": ""}) is None and spoken({"callsign": "AB"}) is None

    _, engine, _, tower = make(tmp_path)
    radio = Frequency(engine, tower)
    twin = {"ignored": "your callsign"}
    radio.hear(final("a1", 9.0, **twin), final("a2", 9.5, callsign=""), final("a3", 10.0), own="Speedbird one two three")
    said = radio.hear(final("a1", 4.0, **twin), final("a2", 4.5, callsign=""), final("a3", 5.0), own="Speedbird one two three")
    assert said == []  # the real flight with the user's callsign, one with no callsign, and one that would sound like the user


def test_a_call_that_has_waited_too_long_to_match_the_map_is_dropped(tmp_path):
    _, engine, _, tower = make(tmp_path)
    clock = Clock()
    party = PartyLine(clock)
    party.listen(tower, ISSUE, engine, {**OWN, "real_traffic": [final("a1", 9.0)]})
    clock.seconds += 5
    party.listen(tower, ISSUE, engine, {**OWN, "real_traffic": [final("a1", 5.0)]})
    clock.seconds += FRESH_S + 1  # the frequency was busy all that time
    assert party.take() is None


# ---- on the radio ------------------------------------------------------------------------------------------------


class Feed:
    def __init__(self, error: str = "", age_s: float | None = 10):
        self.error, self.age_s = error, age_s

    def status(self) -> dict:
        return {"error": self.error, "age_s": self.age_s}


def caster_on(tmp_path, feed, traffic=()):
    db, engine, _, tower = make(tmp_path)
    state = {**at(51.0, 5.3, feet=3000), "com1_khz": 119100, "zulu_seconds": 43200.0, "wx_qnh_pas": 101300.0,
             "real_traffic": list(traffic)}  # fmt: skip
    events, tts, player = [], FakeTts(), FakePlayer()
    config = Config()
    config.atc.chatter = "some"
    caster = AtisBroadcaster(FakeBridge(state), db, tts, player, AtisBook(), config, threading.Event(), engine, events.append)
    caster.traffic_feed = feed
    return caster, tower, state, events, player, db


def test_with_real_traffic_on_the_real_aircraft_are_the_chatter_and_a_quiet_sky_is_quiet(tmp_path):
    caster, tower, state, events, player, _ = caster_on(tmp_path, Feed(), [final("a1", 9.0)])
    caster._chatter(tower, state)  # first sight of the frequency
    for _ in range(5):
        caster._chatter_at = 0.0
        caster._chatter(tower, state)
    assert player.played == 0 and not events  # nothing real happened: nothing is invented

    caster.party._looked_at = -1e9
    state["real_traffic"] = [final("a1", 5.0)]
    caster._chatter_at = 0.0
    caster._chatter(tower, state)
    assert player.played == 1
    assert events[-1]["type"] == "chatter" and events[-1]["real"] is True
    assert events[-1]["callsign"] == "Speedbird one two three" and "cleared to land" in events[-1]["said"]
    assert caster._chatter_at >= partyline.GAP_S["some"] - 1


def test_a_feed_that_has_stopped_and_a_station_with_no_real_voices_keep_the_invented_chatter(tmp_path):
    caster, tower, state, events, player, db = caster_on(tmp_path, Feed(error="ConnectTimeout"))
    caster._chatter(tower, state)
    caster._chatter_at = 0.0
    caster._chatter(tower, state)
    assert player.played == 1 and "real" not in events[-1]

    caster.traffic_feed = Feed(age_s=None)  # no answer yet
    caster._chatter_at = caster._chatter_until = 0.0
    caster._chatter(tower, state)
    assert player.played == 2

    caster.traffic_feed = Feed()
    delivery = db.station(121900, 51.0, -1.0)  # a clearance delivery: its flights are parked, and say nothing to the feed
    caster._chatter(delivery, state)
    caster._chatter_at = caster._chatter_until = 0.0
    caster._chatter(delivery, state)
    assert player.played == 3 and "real" not in events[-1]
