"""Real aircraft heard on the frequency: what a controller of the tuned station says to the real aircraft
around, as each is seen to do it. Sound only. Every aircraft here is made up."""

from __future__ import annotations

import math
import threading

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

    def __init__(self, engine, station, issue=ISSUE):
        self.engine, self.station, self.issue = engine, station, issue
        self.clock = Clock()
        self.party = PartyLine(self.clock)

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
