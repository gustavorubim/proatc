"""What a pilot can send by datalink, and what each is answered.

The texts are the standard CPDLC downlink messages (ICAO Doc 4444's), as the ToLiss and the Zibo send them, with the
free text pilots add. Each is read as the request it is, or as none: a report or a question the controllers do not
answer by text gets "MESSAGE NOT SUPPORTED", and the pilot asks on the radio. A report must never be taken for a
request: "CLIMBING TO FL350" asks for nothing.
"""

import dataclasses
import re
from pathlib import Path

import pytest

from proatc.datalink import read, written
from proatc.engine import Reply
from tests.test_datalink import SHIP, cruising, logon, made_link, send
from tests.test_datalink_protocol import CPDLC, frames
from tests.test_ifr import at

GOLDEN = Path(__file__).parent / "golden"


@pytest.fixture
def link(tmp_path):
    return made_link(tmp_path)


# (text, cruising at, intent or None, the fields that must be read)
REQUESTS = [
    # levels (DM6 to DM13, DM52 to DM54)
    ("REQUEST FL350", 30000, "request_climb", {"altitude": 35000}),
    ("REQUEST FL 350", 30000, "request_climb", {"altitude": 35000}),
    ("REQUEST CLIMB TO FL350", 30000, "request_climb", {"altitude": 35000}),
    ("REQUEST CRUISE CLIMB TO FL390", 30000, "request_climb", {"altitude": 39000}),
    ("REQUEST DESCENT TO FL240", 30000, "request_descent", {"altitude": 24000}),
    ("REQUEST DESCENT TO 8000 FT", 30000, "request_descent", {"altitude": 8000}),
    ("REQUEST DESCENT TO 8000FT", 30000, "request_descent", {"altitude": 8000}),
    ("REQUEST DESCENT TO @8000@ @FT@", 30000, "request_descent", {"altitude": 8000}),
    ("AT WESTA REQUEST CLIMB TO FL350", 30000, "request_climb", {"altitude": 35000}),
    ("AT 1230Z REQUEST CLIMB TO FL350", 30000, "request_climb", {"altitude": 35000}),
    ("REQUEST CLIMB AT 1230Z", 30000, "request_climb", {"altitude": None}),  # a time, not a level
    ("REQUEST CLIMB TO FL350 DUE TO AIRCRAFT PERFORMANCE", 30000, "request_climb", {"altitude": 35000}),
    ("REQUEST DESCENT TO FL280 DUE TO WEATHER", 30000, "request_descent", {"altitude": 28000}),
    ("REQUEST HIGHER", 30000, "request_climb", {"altitude": None}),
    ("REQUEST LOWER DUE TO TURBULENCE", 30000, "request_descent", {"altitude": None}),
    ("WHEN CAN WE EXPECT HIGHER ALTITUDE", 30000, "request_climb", {"altitude": None}),
    ("WHEN CAN WE EXPECT LOWER ALTITUDE", 30000, "request_descent", {"altitude": None}),
    ("WHEN CAN WE EXPECT CRUISE CLIMB TO FL390", 30000, "request_climb", {"altitude": 39000}),
    ("request climb to fl350", 30000, "request_climb", {"altitude": 35000}),
    ("REQUEST\nCLIMB  TO\tFL350", 30000, "request_climb", {"altitude": 35000}),
    # route (DM15, DM22, DM26, DM27, DM41)
    ("REQUEST DIRECT TO WESTA", 30000, "request_direct", {"fix": "WESTA"}),
    ("REQUEST DIRECT TO @WESTA@", 30000, "request_direct", {"fix": "WESTA"}),
    ("REQUEST DIR TO WESTA", 30000, "request_direct", {"fix": "WESTA"}),
    ("REQUEST DIRECT WESTA", 30000, "request_direct", {"fix": "WESTA"}),
    ("REQUEST DIRECT TO WESTA DUE TO WEATHER", 30000, "request_direct", {"fix": "WESTA"}),
    ("REQUEST DIRECT TO", 30000, None, {}),  # names no fix
    ("REQUEST WEATHER DEVIATION UP TO 20NM LEFT OF ROUTE", 30000, "request_deviation", {"direction": "left"}),
    ("REQUEST WEATHER DEVIATION UP TO 15 NM RIGHT OF ROUTE", 30000, "request_deviation", {"direction": "right"}),
    ("REQUEST WEATHER DEVIATION TO WESTA VIA DIRECT", 30000, "request_deviation", {"direction": None}),
    ("REQUEST WEATHER DEVIATION TO WESTA VIA DIRECT DUE TO WEATHER", 30000, "request_deviation", {"direction": None}),
    ("REQUEST OFFSET 5NM RIGHT OF ROUTE", 30000, "request_deviation", {"direction": "right"}),
    ("BACK ON ROUTE", 30000, "clear_of_weather", {}),
    ("CLEAR OF WEATHER", 30000, "clear_of_weather", {}),
    # emergencies (DM55, DM56, DM58)
    ("MAYDAY MAYDAY MAYDAY", 30000, "mayday", {}),
    ("PAN PAN PAN", 30000, "pan_pan", {}),
    ("CANCEL EMERGENCY", 30000, "cancel_emergency", {}),
    # the departure clearance: the Zibo's telex, the ToLiss's request, and others pilots type
    ("REQUEST PREDEP CLEARANCE WLD451 B738 TO LFXX AT EGXX STAND 12 ATIS K", 0, "request_clearance", {"destination": None}),
    ("REQUEST KMIA-KTPA", 0, "request_clearance", {"destination": "KTPA"}),
    ("REQUEST KMIA/KTPA", 0, "request_clearance", {"destination": "KTPA"}),
    ("REQUEST KMIA - KTPA KMIA.WESTA.KTPA", 0, "request_clearance", {"destination": "KTPA"}),
    ("REQUEST DEPARTURE CLEARANCE", 0, "request_clearance", {}),
    ("REQ CLRNC TO LFXX", 0, "request_clearance", {}),
    ("PDC REQUEST", 0, "request_clearance", {}),
    ("REQUEST CLEARANCE", 0, "request_clearance", {}),
    # reports and questions: nothing to answer by text (DM20, DM28 to DM37, DM51, DM57, DM65 to DM82)
    ("REQUEST VOICE CONTACT", 30000, None, {}),
    ("REQUEST VOICE CONTACT 132.100", 30000, None, {}),
    ("REQUEST HEADING 090", 30000, None, {}),
    ("REQUEST M.78", 30000, None, {}),
    ("REQUEST 280 KT", 30000, None, {}),
    ("REQUEST BLOCK FL350 TO FL370", 30000, None, {}),
    ("REQUEST 1000-2000", 30000, "request_descent", {"destination": None}),  # a level, not two airports
    ("LEAVING FL350", 30000, None, {}),
    ("CLIMBING TO FL350", 30000, None, {}),
    ("DESCENDING TO FL240", 30000, None, {}),
    ("MAINTAINING FL350", 30000, None, {}),
    ("PRESENT LEVEL FL350", 30000, None, {}),
    ("WE CAN ACCEPT FL370 AT 1230Z", 30000, None, {}),
    ("WE CANNOT ACCEPT FL370", 30000, None, {}),
    ("DEVIATING 10NM LEFT OF ROUTE", 30000, None, {}),
    ("WHEN CAN WE EXPECT BACK ON ROUTE", 30000, None, {}),
    ("45 MINUTES OF FUEL REMAINING AND 150 SOULS ON BOARD", 30000, None, {}),
    ("DUE TO WEATHER", 30000, None, {}),
    ("DEPARTURE DELAYED 20 MIN", 0, None, {}),
    ("OCEANIC CLEARANCE REQUEST KZNY ENTRY CYMON AT 1230 FL350 M080", 30000, None, {}),
    ("", 30000, None, {}),
]


@pytest.mark.parametrize("text, feet, intent, fields", REQUESTS, ids=[row[0][:40] or "empty" for row in REQUESTS])
def test_each_message_is_read_as_what_it_asks(text, feet, intent, fields):
    found = read(text, feet)
    if intent is None:
        assert found is None, found
        return
    assert found is not None and found.intent == intent, found
    for key, value in fields.items():
        assert getattr(found, key) == value, found


ASKED_IN_THE_AIR = [row for row in REQUESTS if row[1] and row[0]]


@pytest.mark.parametrize("text", [row[0] for row in ASKED_IN_THE_AIR], ids=[row[0][:40] for row in ASKED_IN_THE_AIR])
def test_each_message_in_the_air_is_answered_once_and_readably(link, text):
    """Through the controllers: one message back, answering the one sent, and an instruction takes wilco or unable."""
    cruising(link)
    code = logon(link)
    plan = link.engine.flight.plan  # shared with other tests (test_ifr.PLAN): changed on a copy only
    link.engine.flight.plan = dataclasses.replace(plan, route=["WESTA", *plan.route])  # a fix to go direct to
    before = len(link.said)
    assert send(link, "cpdlc", code, f"/data2/7//Y/{text}") == "ok"
    answer = send(link, "poll")
    (message,) = frames(answer)
    found = CPDLC.fullmatch(message[2])
    assert found and found["answers_to"] == "7", answer
    assert not [event for event in link.said[before:] if event["type"] == "error"], link.said[before:]
    shown = found["text"]
    if read(text, 30000) is None:
        assert shown == "MESSAGE NOT SUPPORTED BY THIS ATC UNIT"
    else:
        assert shown not in ("MESSAGE NOT SUPPORTED BY THIS ATC UNIT", "SERVICE UNAVAILABLE"), answer
        if re.match(r"(CLIMB|DESCEND) TO", shown):
            assert found["answers"] == "WU" and link.engine.flight.pending is not None  # it waits for the wilco
    assert not re.search(r"\b(ONE|TWO|THREE|FOUR|FIVE|SIX|SEVEN|EIGHT|NINE|NINER|ZERO|DECIMAL)\b", shown), shown


def test_a_mayday_by_datalink_is_taken_as_one_said_on_the_radio(link):
    cruising(link)
    code = logon(link)
    send(link, "cpdlc", code, "/data2/2//Y/MAYDAY MAYDAY MAYDAY")
    assert "ROGER MAYDAY SQUAWK 7700" in send(link, "poll")
    assert link.engine.flight.emergency == "mayday"
    send(link, "cpdlc", code, "/data2/3//Y/CANCEL EMERGENCY")
    assert "EMERGENCY CANCELLED" in send(link, "poll") and not link.engine.flight.emergency


def test_an_error_from_the_aircraft_is_kept_and_not_answered(link):
    """It could not read a message: answering would make another it cannot read."""
    cruising(link)
    code = logon(link)
    send(link, "cpdlc", code, "/data2/2/5/N/ERROR UNRECOGNIZED MESSAGE")
    assert send(link, "poll") == "ok"
    assert link.said[-1]["type"] == "error" and "could not read" in link.said[-1]["text"]


def test_a_clearance_asked_in_the_air_does_not_clear_a_departure(link):
    cruising(link)
    code = logon(link)
    send(link, "cpdlc", code, "/data2/2//Y/REQUEST CLEARANCE")
    answer = send(link, "poll")
    assert "SQUAWK" not in answer and "CLEARED TO" not in answer, answer


@pytest.mark.parametrize("text", ["REQUEST CLIMB TO FL340", "REQUEST DIRECT TO DELTA", "MAYDAY MAYDAY MAYDAY"])
def test_on_the_ground_a_request_for_the_air_gets_a_sensible_answer(link, text):
    airport = link.db.airport("EGXX")
    link.bridge.raw = at(airport.lat, airport.lon, feet=0, on_ground=True, speed=0.0)
    code = logon(link)
    send(link, "cpdlc", code, f"/data2/2//Y/{text}")
    (message,) = frames(send(link, "poll"))
    assert CPDLC.fullmatch(message[2]), message


# ---- the controllers' words, written ------------------------------------------------------------------------------


def golden_lines() -> list[str]:
    lines = []
    for path in sorted(GOLDEN.glob("*.txt")):
        for line in path.read_text(encoding="utf-8").splitlines():
            found = re.match(r"\s+ATC\*?\s+(.*)", line)
            if found:
                lines.append(found[1])
    return lines


@pytest.mark.parametrize("said", golden_lines())
def test_whatever_a_controller_says_is_written_in_figures_and_codes(said):
    """Every line of the golden flights, as it would be written: numbers in figures, nothing a frame cannot carry."""
    shown = written(said)
    assert shown and shown == shown.upper() and not re.search(r"[{}]", shown), shown
    assert not re.search(r"\b(ZERO|ONE|TWO|THREE|FOUR|FIVE|SIX|SEVEN|EIGHT|NINE|NINER|DECIMAL|HUNDRED|THOUSAND)\b", shown), shown
    assert not re.search(
        r"\b(ALFA|ALPHA|BRAVO|CHARLIE|DELTA|ECHO|FOXTROT|GOLF|HOTEL|JULIETT|KILO|LIMA|MIKE|NOVEMBER|"
        r"OSCAR|PAPA|QUEBEC|ROMEO|SIERRA|TANGO|UNIFORM|VICTOR|WHISKEY|XRAY|X-RAY|YANKEE|ZULU) "
        r"(ALFA|ALPHA|BRAVO|CHARLIE|DELTA|ECHO|FOXTROT|GOLF|HOTEL|JULIETT|KILO|LIMA|MIKE|NOVEMBER|"
        r"OSCAR|PAPA|QUEBEC|ROMEO|SIERRA|TANGO|UNIFORM|VICTOR|WHISKEY|XRAY|X-RAY|YANKEE|ZULU)\b",
        shown,
    ), shown


@pytest.mark.parametrize(
    "said, shown",
    [
        ("climb flight level one zero zero", "CLIMB TO FL100"),
        ("descend and maintain three thousand", "DESCEND TO 3000"),
        ("descend altitude one thousand five hundred feet", "DESCEND TO 1500 FT"),
        ("contact Westland Control one two seven decimal five", "CONTACT WESTLAND CONTROL 127.500"),
        ("contact Eastland Control one three two decimal one two five", "CONTACT EASTLAND CONTROL 132.125"),
        ("squawk seven seven zero zero", "SQUAWK 7700"),
        ("runway three six right", "RUNWAY 36R"),
        ("runway niner", "RUNWAY 9"),
        ("proceed direct Delta", "PROCEED DIRECT TO DELTA"),
        ("route direct Alfa Lima Foxtrot Alfa X-ray", "PROCEED DIRECT TO ALFAX"),
        ("maintain flight level three six zero", "MAINTAIN FL360"),
    ],
)
def test_more_of_the_controllers_words_written(said, shown):
    assert written(said) == shown


def test_an_unprompted_level_from_the_centre_is_written_and_waits_for_the_wilco(link):
    station = cruising(link)
    logon(link)
    descent = Reply("Westland four five one, descend flight level two four zero", {"altitude": 24000})
    link.engine.flight.pending = descent
    link.tell(station, descent)
    (message,) = frames(send(link, "poll"))
    assert CPDLC.fullmatch(message[2])["answers"] == "WU" and message[2].endswith("/DESCEND TO FL240")
    send(link, "cpdlc", link.codes()[0], f"/data2/9/{link.aircraft[SHIP].number}/N/WILCO")
    assert link.engine.flight.pending is None and link.engine.flight.linked is None
