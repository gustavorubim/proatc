"""Review my flight: what a person reading a flight's journal would stop at, and the anonymous copy of a flight.

Every detector here was first a fault found by reading the journal of a real flight that the health report had
passed. The flights below are made up: invented times and positions, and the placeholder callsign G-ABCD. As in
the health report's tests, each fault has a test that finds it and tests for the ordinary things that must not be
reported."""

from __future__ import annotations

import json
import zipfile
from datetime import datetime

from proatc import flightreview, report
from proatc.config import Config
from proatc.flightreview import as_text, for_app, review, summary
from proatc.server import AppServer
from tests.test_health import CALLSIGN, DESTINATION, T0, atc, flying, pilot, trace
from tests.test_journal import lines, session_with_journal
from tests.test_report import CODE, KEY, SIMBRIEF, data_folder

TOWER, APPROACH, CENTER = "Eastfield Tower", "Eastfield Approach", "Westland Center"
NEAR = (51.3, 0.0)


def kinds(records, locate=None):
    return [finding["kind"] for finding in review(records, locate)]


def high(record: dict, agl: float) -> dict:
    """The record with the aircraft this many feet above the ground, as the journal writes it with a call."""
    record["context"]["aircraft"] = {"height_agl_ft": agl}
    return record


# ---- sent to the tower far too early ---------------------------------------------------------------------------------


def test_a_hand_off_to_the_tower_thousands_of_feet_up_is_reported_with_how_far_out_it_was():
    handed = high(atc(0, "124.300", APPROACH, "contact Eastfield Tower one one niner decimal one", at=(51.45, 0.0)), 9200)
    found = review([handed])  # no plan: the destination is not known, but the height is enough
    assert found[0]["kind"] == "far_tower"
    assert found[0]["text"] == "Sent to Eastfield Tower at 9,200 ft above the ground."
    plan = {"t": T0 - 5, "type": "plan", "plan": {"origin": "EGXX", "destination": "LFXX"}}
    found = review([plan, handed], lambda ident: DESTINATION)
    assert found[0]["text"] == "Sent to Eastfield Tower at 9,200 ft above the ground, 27 NM from the destination."
    assert found[0]["detail"]["by"] == APPROACH


def test_a_hand_off_to_the_tower_far_out_and_still_high_is_reported_where_the_destination_is_known():
    plan = {"t": T0 - 5, "type": "plan", "plan": {"origin": "EGXX", "destination": "LFXX"}}
    handed = high(atc(0, "124.300", APPROACH, "contact Eastfield Tower one one niner decimal one", at=(51.3, 0.0)), 5000)
    assert kinds([plan, handed], lambda ident: DESTINATION) == ["far_tower"]  # eighteen miles out at five thousand feet
    assert kinds([handed]) == []  # without the destination, five thousand feet alone is not enough
    close = high(atc(0, "124.300", APPROACH, "contact Eastfield Tower one one niner decimal one", at=(51.15, 0.0)), 5000)
    assert kinds([plan, close], lambda ident: DESTINATION) == []


def test_a_hand_off_to_the_tower_on_final_or_on_the_ground_is_not_reported():
    on_final = high(atc(0, "124.300", APPROACH, "contact Eastfield Tower one one niner decimal one"), 2400)
    parked = high(atc(0, "121.700", "Eastfield Ground", "contact Eastfield Tower one one niner decimal one", ground=True), 0)
    to_approach = high(atc(0, "127.100", CENTER, "contact Eastfield Approach one two four decimal three"), 15000)
    assert kinds([on_final]) == [] and kinds([parked]) == [] and kinds([to_approach]) == []


# ---- a long silence near the airport ---------------------------------------------------------------------------------


def quiet(seconds: int, station: str = TOWER, tuned: str = "119.100", **where) -> list[dict]:
    first = atc(0, tuned, station, "continue approach runway two seven", **where)
    last = atc(seconds, tuned, station, "runway two seven, cleared to land", **where)
    return [first, *flying(seconds - 20, tuned, station, start=20, **where), last]


def test_minutes_of_silence_on_the_towers_frequency_in_the_air_are_reported():
    found = review(quiet(520))
    assert [f["kind"] for f in found] == ["quiet_approach"]
    assert found[0]["text"] == "Nothing was said on Eastfield Tower for 8 min 40 s while airborne."
    assert "continue approach" in found[0]["detail"]["last_said"] and "cleared to land" in found[0]["detail"]["then"]


def test_silence_in_the_cruise_on_the_ground_while_paused_or_for_a_short_while_is_not_reported():
    assert kinds(quiet(520, CENTER, "127.100")) == []  # an ordinary sector
    assert kinds(quiet(200)) == []
    assert kinds(quiet(520, ground=True)) == []
    paused = quiet(520)
    paused[5] = trace(100, "119.100", TOWER, paused=True)
    assert kinds(paused) == []
    away = quiet(520)
    away[8] = trace(160, "124.300", APPROACH)  # tuned away and back: not listening all that time
    assert kinds(away) == []
    information = quiet(520, "Eastfield Information")
    assert kinds(information) == []


# ---- taking off and landing with no clearance -----------------------------------------------------------------------


def departure(*said: str) -> list[dict]:
    """A flight that talks to the tower on the ground, hears these calls, and takes off."""
    ground = dict(ground=True, at=DESTINATION, feet=0)
    records = [pilot(0, "119.100", TOWER, "ready for departure", **ground)]
    records += [atc(5 + index, "119.100", TOWER, text, **ground) for index, text in enumerate(said)]
    return [*records, trace(60, "119.100", TOWER, **ground), trace(80, "119.100", TOWER, at=DESTINATION, feet=400)]


def landing(*said: str, station: str = TOWER) -> list[dict]:
    """A flight in the air that talks to the tower, hears these calls, and lands."""
    records = [trace(0, "119.100", station, at=NEAR), pilot(20, "119.100", station, "inbound", at=NEAR)]
    records += [atc(25 + index, "119.100", station, text, at=NEAR) for index, text in enumerate(said)]
    return [*records, trace(200, "119.100", station, ground=True, at=DESTINATION, feet=0, phase="landed")]


def test_a_takeoff_the_tower_never_cleared_is_reported():
    found = review(departure("hold short of runway two seven"))
    assert [f["kind"] for f in found] == ["no_takeoff_clearance"]
    assert found[0]["text"] == "The flight took off while talking to Eastfield Tower, which had not cleared it for takeoff."
    assert kinds(departure("runway two seven, line up and wait", "runway two seven, cleared for takeoff, wind calm")) == []


def test_a_landing_the_tower_never_cleared_is_reported():
    found = review(landing("continue approach runway two seven, number two"))
    assert [f["kind"] for f in found] == ["no_landing_clearance"]
    assert found[0]["text"] == "The flight landed while talking to Eastfield Tower, which had not cleared it to land."
    assert kinds(landing("runway two seven, cleared to land, wind calm")) == []
    assert kinds(landing("runway two seven, cleared touch and go")) == []


def test_a_flight_that_never_spoke_to_a_tower_or_spoke_to_an_information_officer_is_not_reported():
    silent = [trace(0, "119.100", TOWER, at=NEAR), trace(200, "119.100", TOWER, ground=True, at=DESTINATION, feet=0)]
    assert kinds(silent) == []
    assert kinds(landing("no reported traffic, land at your discretion", station="Eastfield Information")) == []
    started_in_the_air = [trace(0, "127.100", CENTER), trace(20, "127.100", CENTER)]
    assert kinds(started_in_the_air) == []
    # Landed, spoke to the tower, went to ground, and is next seen in the air: the aircraft was moved in the sim.
    moved = [*landing("runway two seven, cleared to land"), pilot(230, "119.100", TOWER, "runway vacated", ground=True),
             trace(260, "121.700", "Eastfield Ground", ground=True), trace(400, "121.700", "Eastfield Ground", feet=500)]  # fmt: skip
    assert kinds(moved) == []


def ifr(record: dict) -> dict:
    record["context"]["flight"]["flight_rules"] = "IFR"
    return record


def test_an_instrument_arrival_cleared_to_land_a_mile_or_two_out_is_reported():
    late = high(ifr(atc(25, "119.100", TOWER, "runway two seven, cleared to land, wind calm", at=NEAR)), 520)
    found = review([ifr(trace(0, "119.100", TOWER, at=NEAR)), late])
    assert [f["kind"] for f in found] == ["late_landing_clearance"]
    assert found[0]["text"] == "Cleared to land at 520 ft above the ground."
    in_time = high(ifr(atc(25, "119.100", TOWER, "runway two seven, cleared to land, wind calm", at=NEAR)), 1800)
    assert kinds([ifr(trace(0, "119.100", TOWER, at=NEAR)), in_time]) == []
    circuit = high(atc(25, "119.100", TOWER, "runway two seven, cleared to land, wind calm", at=NEAR), 520)
    assert kinds([trace(0, "119.100", TOWER, at=NEAR), circuit]) == []  # a visual circuit is cleared on final


def with_copilot(*records: dict, mode: str = "full") -> list[dict]:
    return [{"t": T0 - 5, "type": "session", "copilot": mode}, *records]


def test_an_instruction_the_copilot_never_read_back_is_reported():
    speed = atc(0, "124.300", APPROACH, "reduce speed to two one zero", unprompted=True)
    descent = atc(60, "124.300", APPROACH, "descend and maintain three thousand", unprompted=True)
    read_back = pilot(70, "124.300", APPROACH, "descend and maintain three thousand")
    found = review(with_copilot(speed, descent, read_back))
    assert [f["kind"] for f in found] == ["no_readback"]
    assert found[0]["text"] == "One instruction was not read back by the copilot."
    assert found[0]["detail"]["first"].endswith("reduce speed to two one zero")
    assert kinds(with_copilot(speed, descent, read_back, mode="off")) == []  # the pilot's own radio: not the copilot's
    answered = pilot(10, "124.300", APPROACH, "reduce speed to two one zero")
    assert kinds(with_copilot(speed, answered, descent, read_back)) == []
    switched = {"t": T0 - 1, "type": "copilot", "copilot": "off"}
    assert kinds(with_copilot(switched, speed, descent, read_back)) == []  # switched off in the flight
    assert kinds(with_copilot({**switched, "copilot": "full"}, speed, descent, read_back, mode="off")) == ["no_readback"]
    radar = atc(0, "124.300", APPROACH, "Eastfield Approach, radar contact", unprompted=True)
    traffic = atc(0, "124.300", APPROACH, "traffic, twelve o'clock, two miles, same direction", unprompted=True)
    assert kinds(with_copilot(radar)) == [] and kinds(with_copilot(traffic)) == []


# ---- the same call again and again -----------------------------------------------------------------------------------


def test_an_unprompted_call_made_three_times_is_reported_once():
    said = [atc(index * 40, "119.100", TOWER, "hold position", unprompted=True, ground=True) for index in range(4)]
    found = review(said)
    assert [f["kind"] for f in found] == ["repeated_call"]
    assert found[0]["text"] == "Eastfield Tower made the same call 4 times."
    assert kinds(said[:2]) == []
    again = [atc(index * 40, "119.100", TOWER, "I say again, contact Eastfield Ground" if index else "contact Eastfield Ground",
                 unprompted=True, ground=True) for index in range(3)]  # fmt: skip
    assert "repeated_call" in kinds(again)  # "I say again" is the same call
    traffic = [atc(index * 200, "124.300", APPROACH, "traffic, two o'clock, five miles, same altitude", unprompted=True)
               for index in range(4)]  # fmt: skip
    assert kinds(traffic) == []  # each is a new call, in the same words
    answers = [atc(index * 40, "119.100", TOWER, "say again") for index in range(4)]
    assert "repeated_call" not in kinds(answers)  # replies to the pilot, not calls of the controller's own


# ---- names and levels ------------------------------------------------------------------------------------------------


def test_a_station_name_with_an_abbreviation_or_two_roles_is_reported_once_for_each_fault():
    records = [
        atc(0, "118.200", "Eagle County Regl Delivery", "cleared as filed", ground=True),
        atc(60, "121.800", "Eagle County Regl Ground", "taxi to runway two five", ground=True),
        atc(120, "119.800", "Eagle County Regl Tower", "runway two five, cleared for takeoff", ground=True),
        atc(900, "133.600", "Salt Lake Center Approach", "descend and maintain one seven thousand"),
        atc(1200, "118.070", "Jackson Hole Tower", "runway one, cleared to land"),
    ]
    found = [f for f in review(records) if f["kind"] == "odd_name"]
    assert [f["text"] for f in found] == [
        'A station was called "Eagle County Regl Delivery" (and 2 more with "Regl").',
        'A station was called "Salt Lake Center Approach".',
    ]
    assert "Eagle County Regl Tower" in found[0]["detail"]["names"]


def test_a_level_nobody_is_cleared_to_is_reported_from_the_controller_and_from_a_call_the_app_wrote():
    built = pilot(0, "127.100", CENTER, f"Westland Center, {CALLSIGN}, level flight level three eight one")
    found = review([built])
    assert [f["kind"] for f in found] == ["odd_level"]
    assert found[0]["text"] == '"flight level three eight one" was said: not a level anyone is cleared to.'
    assert found[0]["detail"]["by"] == "the app, for the pilot"
    assert kinds([atc(0, "127.100", CENTER, "climb flight level three three three")]) == ["odd_level"]

    spoken = {**pilot(0, "127.100", CENTER, "level flight level three eight one"), "source": "voice"}
    assert kinds([spoken]) == []  # the pilot's own words, as the microphone heard them
    passing = pilot(0, "127.100", CENTER, "passing flight level two three three climbing flight level two four zero")
    assert kinds([passing]) == []  # the level an aircraft is passing is whatever it is
    assert kinds([atc(0, "127.100", CENTER, "climb flight level three eight zero")]) == []
    assert kinds([atc(0, "127.100", CENTER, "descend flight level two three five")]) == []


# ---- the feed, and calls nobody heard --------------------------------------------------------------------------------


def with_feed(record: dict, **note) -> dict:
    record["context"]["traffic"] = {"aircraft": 0, "age_s": 10, "error": "", **note}
    return record


def test_a_real_traffic_feed_that_stops_answering_for_minutes_is_reported():
    good = [with_feed(record) for record in flying(100)]
    stopped = [with_feed(record, error="ConnectTimeout", age_s=None) for record in flying(240, start=120)]
    found = review([*good, *stopped])
    assert [f["kind"] for f in found] == ["feed_stopped"]
    assert found[0]["text"] == "Real-world traffic did not answer for 4 min: ConnectTimeout."
    old = [with_feed(record, age_s=400) for record in flying(240)]
    assert kinds(old) == ["feed_stopped"]  # no error, but the last answer is minutes old

    assert kinds(good) == []
    assert kinds([with_feed(record, error="ConnectTimeout") for record in flying(100)]) == []  # a short gap
    paused = [with_feed(record, error="ConnectTimeout") for record in flying(240, paused=True)]
    assert kinds(paused) == []
    assert kinds(flying(240)) == []  # real-world traffic was off: the journal says nothing of a feed


def test_calls_the_controller_decided_and_dropped_are_reported():
    dropped = {"t": T0 + 5, "type": "unsaid", "station": TOWER, "text": f"{CALLSIGN}, go around",
               "why": "dropped: another instruction or a readback came first"}  # fmt: skip
    waited = {"t": T0 + 9, "type": "unsaid", "station": TOWER, "text": f"{CALLSIGN}, wind calm",
              "why": "the frequency was taken while the voice was being made"}  # fmt: skip
    found = review([dropped, waited])
    assert [f["kind"] for f in found] == ["never_heard"]
    assert found[0]["text"] == "One call the controller decided to make was never heard."
    assert kinds([waited]) == []  # said a moment later: not lost


# ---- the review as a whole -------------------------------------------------------------------------------------------


def test_the_review_holds_the_health_report_too_and_reads_in_time_order():
    silent = flying(200, tuned="118.420", station=None)  # the health report's: a frequency nobody answers on
    late = [atc(600 + index * 40, "119.100", TOWER, "go around", unprompted=True) for index in range(3)]
    found = review([*late, *silent])
    assert [f["kind"] for f in found] == ["silent_frequency", "repeated_call"]
    shown = for_app(found)
    assert shown[1]["title"] == "The same call again and again" and shown[0]["title"] == "Nobody answered on the tuned frequency"
    about = summary([*silent, *late])
    assert (about["minutes"], about["calls"], about["origin"]) == (11, 0, "")
    text = as_text(found, {**about, "origin": "EGXX", "destination": "LFXX"})
    assert "EGXX to LFXX: 11 min" in text and "Flight review: 2 things to look at" in text
    assert as_text([], about).splitlines()[-1] == "Flight review: nothing to look at."
    assert review([]) == [] and summary([])["minutes"] == 0


# ---- an anonymous copy to share --------------------------------------------------------------------------------------


def test_the_shared_copy_has_a_stand_in_for_the_callsign_no_secret_and_the_flight_as_it_was(tmp_path, monkeypatch):
    data_folder(tmp_path, monkeypatch)
    journal = tmp_path / "logs" / "journal" / "session-20261117-100000.jsonl"
    path = flightreview.share(journal, tmp_path / "logs" / "shared", report.secrets(Config()), now=datetime(2026, 11, 17, 12, 0))
    assert path.name == "proatc-flight-20261117-120000-EGLL-LFPG.zip" and path.parent == tmp_path / "logs" / "shared"
    with zipfile.ZipFile(path) as archive:
        assert sorted(archive.namelist()) == ["README.txt", "flight.jsonl", "review.txt"]
        whole = "".join(archive.read(name).decode("utf-8") for name in archive.namelist())
        flight = [json.loads(line) for line in archive.read("flight.jsonl").decode("utf-8").splitlines()]
        readme = archive.read("README.txt").decode("utf-8")
    for secret in (
        KEY,
        SIMBRIEF,
        CODE,
        CODE.lower(),
        "G-ABCD",
        "Golf Alfa Bravo Charlie Delta",
        "BAW123",
        "Speedbird one two three",
    ):
        assert secret not in whole, secret
    said = next(event for event in flight if event["type"] == "atc")
    assert said["text"] == "November one two three Alfa Bravo, taxi to holding point"
    assert said["context"]["raw"]["tail_number"] == "N123AB" and said["context"]["aircraft"]["callsign"] == "N123AB"
    assert said["context"]["raw"]["lat"] == 51.47123  # a replay needs the flight where it was: positions are kept
    assert next(event for event in flight if event["type"] == "plan")["plan"]["callsign"] == "N123AB"
    assert "The callsign was replaced by N123AB" in readme and "journals keep" in readme
    assert "G-ABCD" in journal.read_text(encoding="utf-8")  # the journal on disk is not touched


def test_the_real_aircraft_around_keep_their_callsigns_in_the_shared_copy():
    raw = {"tail_number": "G-ABCD", "lat": 51.0, "lon": 0.0, "real_traffic": [{"id": "abc001", "callsign": "DLH456"}]}
    events = [{"t": 1.0, "type": "atc", "station": "Eastfield Tower", "text": "Golf Alfa Bravo Charlie Delta, traffic, Lufthansa",
               "context": {"raw": raw}}]  # fmt: skip
    copy = json.loads(flightreview.anonymous(events, [])[0])
    assert copy["context"]["raw"]["tail_number"] == "N123AB" and copy["text"].startswith("November one two three Alfa Bravo, ")
    assert copy["context"]["raw"]["real_traffic"] == [{"id": "abc001", "callsign": "DLH456"}]


def test_only_a_journal_of_the_apps_own_folder_is_reviewed_or_shared(tmp_path):
    folder = tmp_path / "journal"
    folder.mkdir()
    for name in ("session-20261116-090000.jsonl", "session-20261117-100000.jsonl"):
        (folder / name).write_text('{"t": 1.0, "type": "session"}\n', encoding="utf-8")
    outside = tmp_path / "session-20261118-110000.jsonl"
    outside.write_text('{"t": 1.0, "type": "session"}\n', encoding="utf-8")
    assert flightreview.pick(folder, None).name == "session-20261117-100000.jsonl"  # the newest
    assert flightreview.pick(folder, None, folder / "session-20261116-090000.jsonl").name == "session-20261116-090000.jsonl"
    assert flightreview.pick(folder, "session-20261116-090000.jsonl").name == "session-20261116-090000.jsonl"
    assert (
        flightreview.pick(folder, str(outside)) is None and flightreview.pick(folder, "../session-20261118-110000.jsonl") is None
    )
    assert flightreview.pick(tmp_path / "nothing", None) is None


def test_the_flights_that_can_be_reviewed_are_listed_newest_first_with_their_routes(tmp_path):
    folder = tmp_path / "journal"
    folder.mkdir()
    plan = {"t": 2.0, "type": "plan", "plan": {"origin": "EGXX", "destination": "LFXX"}}
    (folder / "session-20261116-090000.jsonl").write_text(
        json.dumps({"t": 1.0, "type": "plan", "plan": None}) + "\n" + json.dumps(plan) + "\n", encoding="utf-8"
    )
    (folder / "session-20261117-100000.jsonl").write_text('{"t": 1.0, "type": "session"}\ncut sho', encoding="utf-8")
    assert flightreview.flights(folder) == [
        {"journal": "session-20261117-100000.jsonl", "started": "2026-11-17 10:00", "origin": "", "destination": ""},
        {"journal": "session-20261116-090000.jsonl", "started": "2026-11-16 09:00", "origin": "EGXX", "destination": "LFXX"},
    ]
    assert flightreview.flights(tmp_path / "nothing") == []


# ---- in the app ------------------------------------------------------------------------------------------------------


def test_the_app_reviews_the_running_flight_and_writes_its_anonymous_copy(tmp_path, monkeypatch):
    monkeypatch.setattr("proatc.voice_loop.TRACE_EVERY_S", 3600)
    events = []
    session, _, ground, _ = session_with_journal(tmp_path, monkeypatch)
    session._sink = events.append
    session._start_journal()
    for _ in range(3):
        session.emit({"type": "atc", "station": "Testfield Regl Ground", "text": "G-ABCD, hold position", "unprompted": True})
    written = len(lines(session.log.journal))

    session.review_flight()
    shown = events[-1]
    assert shown["type"] == "flight_review" and shown["journal"] == session.log.journal.name
    assert [finding["kind"] for finding in shown["findings"]] == ["repeated_call", "odd_name"]
    assert shown["flights"][0]["journal"] == session.log.journal.name
    assert len(lines(session.log.journal)) == written  # the review is shown, not written into the flight

    session.share_flight()
    assert events[-1]["type"] == "flight_shared" and events[-1]["issue"].endswith("/issues/new")
    assert tmp_path / "logs" / "shared" in __import__("pathlib").Path(events[-1]["path"]).parents

    session.review_flight("session-19990101-000000.jsonl")  # no such flight: an empty review, not an error
    assert events[-1]["type"] == "flight_review" and events[-1]["journal"] == "" and events[-1]["findings"] == []


def test_a_paired_device_cannot_ask_for_a_review_or_a_copy_of_a_flight():
    from proatc.server import PRIVATE_EVENTS, REMOTE_COMMANDS

    assert not {"review_flight", "share_flight"} & REMOTE_COMMANDS  # they read and write files on the computer
    assert {"flight_review", "flight_shared"} <= PRIVATE_EVENTS
    assert AppServer is not None
