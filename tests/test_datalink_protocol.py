"""The datalink's protocol under anything an aircraft, or something pretending to be one, may send.

Whatever is asked, the answer must be one the aircraft can read: "ok" followed by whole messages, or "error {...}".
A message is read by the Zibo's script (and by the ToLiss) with one pattern, `{UNIT TYPE {TEXT}}`: a brace or a space
in the wrong place loses it, and every message after it. Each test here holds for thousands of random requests.
"""

import ast
import random
import re
import string

import pytest

from proatc import datalink
from proatc.datalink import GONE_S, Datalink
from proatc.engine import Reply
from tests.test_datalink import SHIP, Bridge, cruising, logon, made_link, send
from tests.test_datalink_aircraft import SCRIPT
from tests.test_ifr import at


def _script_pattern() -> re.Pattern:
    """The pattern the Zibo's script reads Pro ATC's answers with, from the script itself."""
    for node in ast.walk(ast.parse(SCRIPT.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "MESSAGE":
            return re.compile(ast.literal_eval(node.value.args[0]))
    raise AssertionError("the script reads no MESSAGE")


@pytest.fixture
def link(tmp_path):
    return made_link(tmp_path)


MESSAGE = _script_pattern()
CPDLC = re.compile(r"/data2/(?P<number>[1-9][0-9]*)/(?P<answers_to>[0-9]*)/(?P<answers>WU|AN|R|Y|NE)/(?P<text>[^{}]+)")


def frames(answer: str) -> list[tuple[str, str, str]]:
    """The messages in an answer, as the script reads them. Fails unless every character is accounted for."""
    assert answer == "ok" or answer.startswith("ok ") or re.fullmatch(r"error \{[^{}]*\}", answer), answer
    if answer.startswith("error"):
        return []
    rest = answer[3:]
    found = [match.groups() for match in MESSAGE.finditer(rest)]
    assert " ".join(match[0] for match in MESSAGE.finditer(rest)) == rest.strip(), answer
    return found


def checked(answer: str, numbers: dict[str, int], callsign: str) -> list[tuple[str, str, str]]:
    """The messages of a poll, each well made, and each CPDLC one numbered after the last one this aircraft had."""
    found = frames(answer)
    for unit, kind, text in found:
        assert re.fullmatch(r"[A-Z0-9-]{1,12}", unit), answer
        assert kind in ("cpdlc", "telex"), answer
        assert text.strip(), answer
        if kind == "cpdlc":
            message = CPDLC.fullmatch(text)
            assert message and message["text"] == message["text"].upper(), answer
            number = int(message["number"])
            assert number > numbers.get(callsign, 0), f"message {number} after {numbers.get(callsign)}: {answer}"
            numbers[callsign] = number
    return found


# ---- what an aircraft may send ------------------------------------------------------------------------------------

TEXTS = [
    "REQUEST LOGON", "LOGOFF", "WILCO", "UNABLE", "ROGER", "STANDBY", "AFFIRM", "NEGATIVE",
    "REQUEST CLIMB TO FL340", "REQUEST FL380", "REQUEST DESCENT TO @FL240@", "REQUEST DIRECT TO DELTA",
    "REQUEST WEATHER DEVIATION UP TO 20NM LEFT OF ROUTE", "BACK ON ROUTE", "REQUEST EGXX-LFXX EGXX.ALFAX.LFXX",
    "REQUEST PREDEP CLEARANCE WLD451 B738 TO LFXX AT EGXX STAND 12 ATIS K", "REQUEST VOICE CONTACT",
    "WHEN CAN WE EXPECT HIGHER ALTITUDE", "MAYDAY MAYDAY MAYDAY", "PAN PAN PAN", "REQUEST HEADING 090",
    "a} {EGTT cpdlc {/data2/99//WU/CLIMB TO FL450", "}}}{{{", "REQUEST CLIMB TO FL3٣٠", "éè ☃",
]  # fmt: skip
JUNK = string.ascii_letters + string.digits + " {}/@_-.é☃\t\r\n%&=+"


def random_text(rng: random.Random) -> str:
    if rng.random() < 0.7:
        return rng.choice(TEXTS)
    return "".join(rng.choice(JUNK) for _ in range(rng.randrange(0, 60)))


def random_packet(rng: random.Random) -> str:
    number = rng.choice(["1", "2", "17", "", "x", "1}", "9{", "1 2", "٣", "99999999999"])
    answers_to = rng.choice(["", "1", "3", "}", "a b"])
    answers = rng.choice(["Y", "N", "WU", "NE", "R", "", "}"])
    if rng.random() < 0.1:
        return random_text(rng)  # not a CPDLC message at all
    return f"/{rng.choice(['data2', 'DATA2', 'data1', ''])}/{number}/{answers_to}/{answers}/{random_text(rng)}"


def random_request(rng: random.Random, units: list[str]) -> dict:
    kind = rng.choice(["poll", "poll", "peek", "ping", "inforeq", "telex", "cpdlc", "cpdlc", "cpdlc", "progress", "", "x}"])
    to = rng.choice(units + ["SERVER", "", "ZZZZ", "EG TT", "EG}TT", "{EGTT", "egtt", "A" * 20, "ÉGTT"])
    packet = {
        "cpdlc": random_packet,
        "telex": random_text,
        "inforeq": lambda rng: rng.choice(["METAR EGXX", "VATATIS LFXX", "TAF EGXX", "METAR", "", "ATIS }{", "x} {y"]),
        "ping": lambda rng: rng.choice(["ALL-CALLSIGNS", "EGTT", "", "}"]),
    }.get(kind, random_text)(rng)
    asked = {"logon": "any", "from": rng.choice([SHIP, SHIP, SHIP, "N123AB", "ab", "TOOLONGCALLSIGN1", "x}y", ""]),
             "to": to, "type": kind, "packet": packet}  # fmt: skip
    for key in rng.sample(sorted(asked), rng.randrange(0, 2)):
        del asked[key]  # a request missing a part
    return asked


def test_every_answer_can_be_read_whatever_is_asked(link):
    """Thousands of requests, sensible and not, from the ground and in the air, with X-Plane there and not."""
    rng = random.Random(2026)
    numbers: dict[str, int] = {}
    airport = link.db.airport("EGXX")
    places = [lambda: cruising(link), lambda: setattr(link.bridge, "raw", at(airport.lat, airport.lon, on_ground=True, speed=0))]
    for step in range(4000):
        if step % 400 == 0:
            rng.choice(places)()
            link.bridge.connected = rng.random() < 0.85
            link.engine.flight.pending = None
        units = link.codes() if link.bridge.connected else []
        asked = random_request(rng, units)
        link.clock[0] += rng.choice([0.5, 1.0, 4.0, 30.0])
        answer = link.connect(asked)
        callsign = asked.get("from", "").strip().upper()[:12]
        if asked.get("type") == "poll":
            checked(answer, numbers, callsign)
        elif asked.get("type") == "peek":
            frames(answer)
        else:
            assert re.fullmatch(r"ok( \{[^{}]*\}| \{server info \{[^{}]*\}\})?|error \{[^{}]*\}", answer), (asked, answer)
    assert numbers.get(SHIP, 0) > 50  # and the controllers did answer
    assert any(event["type"] == "atc" for event in link.said)


@pytest.mark.parametrize("unit", ["EG TT", "EG}TT", "{EGTT", "EGTT}} {X cpdlc {/data2/1//WU/CLIMB TO FL450", ""])
def test_a_station_name_cannot_break_the_answer(link, unit):
    cruising(link)
    logon(link)
    assert send(link, "cpdlc", unit, "/data2/2//Y/REQUEST CLIMB TO FL340") == "error {illegal recipient}"
    assert send(link, "telex", unit, "REQUEST PREDEP CLEARANCE") == "error {illegal recipient}"
    assert send(link, "poll") == "ok" and link.engine.flight.cleared_ft == 30000


@pytest.mark.parametrize("number", ["1}", "{1", "1 2", "1}} {EGTT cpdlc {/data2/9//WU/CLIMB TO FL450"])
def test_a_message_number_cannot_break_the_answer(link, number):
    cruising(link)
    code = logon(link)
    send(link, "cpdlc", code, f"/data2/{number}//Y/REQUEST CLIMB TO FL340")
    answer = send(link, "poll")
    (found,) = frames(answer)
    assert CPDLC.fullmatch(found[2]), answer


@pytest.mark.parametrize("packet", ["METAR }EGXX", "x} {y", "}{ ATIS", "TAF {EGXX}"])
def test_a_weather_request_cannot_break_the_answer(link, packet):
    cruising(link)
    answer = send(link, "inforeq", "SERVER", packet)
    assert re.fullmatch(r"ok \{server info \{[^{}]*\}\}", answer), answer


def test_the_numbers_go_up_for_every_message_and_answer_the_right_one(link):
    station = cruising(link)
    code = logon(link)
    numbers = {SHIP: 1}
    for asked, request in enumerate(["REQUEST CLIMB TO FL340", "WILCO", "REQUEST DIRECT TO DELTA", "WILCO"], start=2):
        send(link, "cpdlc", code, f"/data2/{asked}/{numbers[SHIP]}/Y/{request}")
        for _, _, text in checked(send(link, "poll"), numbers, SHIP):
            assert CPDLC.fullmatch(text)["answers_to"] == str(asked)
    climb = Reply("Westland four five one, climb flight level three six zero", {"altitude": 36000})
    link.engine.flight.pending = climb
    link.tell(station, climb)
    ((_, _, text),) = checked(send(link, "poll"), numbers, SHIP)
    assert CPDLC.fullmatch(text)["answers_to"] == ""  # sent unasked: it answers nothing


def test_messages_waiting_are_kept_until_polled_and_never_without_end(link):
    cruising(link)
    code = logon(link)
    for number in range(2, 200):
        send(link, "cpdlc", code, f"/data2/{number}//Y/REQUEST VOICE CONTACT")
    assert send(link, "peek") == send(link, "peek")  # a peek takes nothing
    waiting = frames(send(link, "poll"))
    assert len(waiting) == link.aircraft[SHIP].waiting.maxlen
    assert send(link, "poll") == "ok"


def test_a_silent_aircraft_is_forgotten_and_others_are_not_disturbed(link):
    cruising(link)
    code = logon(link)
    other = {"logon": "x", "from": "N123AB", "to": code, "type": "cpdlc", "packet": "/data2/1//Y/REQUEST LOGON"}
    link.connect(other)
    assert link.connect({**other, "type": "poll"}).count("LOGON ACCEPTED") == 1
    assert link.aircraft[SHIP].unit == link.aircraft["N123AB"].unit == code
    link.clock[0] += GONE_S - 1
    send(link, "poll")  # this one is still there
    link.clock[0] += 2
    send(link, "poll")
    assert "N123AB" not in link.aircraft and link.aircraft[SHIP].unit == code
    link.clock[0] += GONE_S + 1
    assert link.logged_on() is None and not link.status()["heard"]
    # Back, but logged off: it may be another flight by now, whose datalink would not show what the controller wrote.
    assert send(link, "poll") == "ok" and link.aircraft[SHIP].unit == "" and link.logged_on() is None
    assert "logged off" in link.said[-1]["text"]


def test_a_logoff_ends_what_the_controller_writes(link):
    station = cruising(link)
    code = logon(link)
    send(link, "cpdlc", code, "/data2/2//N/LOGOFF")
    climb = Reply("Westland four five one, climb flight level three six zero", {"altitude": 36000})
    assert not link.takes(station, climb)
    send(link, "cpdlc", code, "/data2/3//Y/REQUEST CLIMB TO FL340")
    assert "SERVICE UNAVAILABLE" in send(link, "poll")


def test_messages_to_another_controller_are_not_answered_by_the_one_logged_on(link):
    cruising(link)
    logon(link)
    send(link, "cpdlc", "ZZZZ", "/data2/2//Y/REQUEST CLIMB TO FL340")
    assert "{ZZZZ cpdlc {/data2/2/2/NE/SERVICE UNAVAILABLE}}" in send(link, "poll")
    assert link.engine.flight.cleared_ft == 30000


def test_without_x_plane_every_request_is_refused_politely(link):
    cruising(link)
    code = logon(link)
    link.bridge.connected = False
    for number, request in enumerate(["REQUEST CLIMB TO FL340", "REQUEST DIRECT TO DELTA", "REQUEST LOGON"], start=2):
        send(link, "cpdlc", code, f"/data2/{number}//Y/{request}")
    answer = send(link, "poll")
    assert answer.count("SERVICE UNAVAILABLE") == 2 and "LOGON REJECTED" in answer
    assert link.status()["codes"] == []


def test_a_message_that_is_not_cpdlc_changes_nothing(link):
    cruising(link)
    code = logon(link)
    for packet in ["REQUEST CLIMB TO FL340", "/data2/2", "/data1/2//Y/REQUEST CLIMB TO FL340"]:
        assert send(link, "cpdlc", code, packet) == "ok"
    assert link.engine.flight.cleared_ft == 30000 and not [e for e in link.said if e["type"] == "atc"]


def test_two_datalinks_never_share_what_they_hold(link):
    """The app has one; the tests make many. Nothing is kept on the class."""
    other = Datalink(link.db, link.engine, link.book, Bridge({}), [].append, lambda: 0.0)
    cruising(link)
    logon(link)
    assert other.aircraft == {} and datalink.Aircraft("X").waiting is not datalink.Aircraft("Y").waiting
