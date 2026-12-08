"""A WILCO or an UNABLE names the message it answers (its MRN): it is taken for that message, never for a newer one.

The controller waits READBACK_WAIT_S for an answer and then carries on: a newer instruction can be sent while the
aircraft's answer to an older one is still on its way. That late answer must not accept, or refuse, the newer one.
"""

import pytest

from proatc.engine import READBACK_WAIT_S, Reply
from tests.test_datalink import cruising, logon, made_link, send
from tests.test_datalink_protocol import CPDLC, frames


@pytest.fixture
def link(tmp_path):
    return made_link(tmp_path)


def climb_asked(link, code) -> int:
    """The aircraft asks for FL340 and the centre gives it by datalink: the number of that instruction."""
    send(link, "cpdlc", code, "/data2/2//Y/REQUEST CLIMB TO FL340")
    ((_, _, text),) = frames(send(link, "poll"))
    assert text.endswith("/WU/CLIMB TO FL340"), text
    return int(CPDLC.fullmatch(text)["number"])


def newer_told(link, station) -> tuple[Reply, int]:
    """After the wait for the answer, the controller sends another instruction unasked: it and its number."""
    link.clock[0] += READBACK_WAIT_S + 5
    newer = Reply("Westland four five one, climb flight level three six zero", {"altitude": 36000}, "good day")
    link.engine.flight.pending = newer
    link.tell(station, newer)
    ((_, _, text),) = frames(send(link, "poll"))
    assert text.endswith("/WU/CLIMB TO FL360"), text
    assert link.engine.flight.pending is newer and link.engine.flight.linked is newer
    return newer, int(CPDLC.fullmatch(text)["number"])


def test_a_late_wilco_to_an_older_instruction_does_not_accept_the_newer_one(link):
    station = cruising(link)
    code = logon(link)
    older = climb_asked(link, code)
    newer, _ = newer_told(link, station)
    send(link, "cpdlc", code, f"/data2/3/{older}/N/WILCO")
    flight = link.engine.flight
    assert flight.pending is newer and flight.linked is newer
    assert send(link, "poll") == "ok"  # nothing is answered for it


def test_a_wilco_to_the_newer_instruction_accepts_it(link):
    station = cruising(link)
    code = logon(link)
    climb_asked(link, code)
    _, number = newer_told(link, station)
    send(link, "cpdlc", code, f"/data2/3/{number}/N/WILCO")
    flight = link.engine.flight
    assert flight.pending is None and flight.linked is None
    ((_, _, text),) = frames(send(link, "poll"))
    message = CPDLC.fullmatch(text)
    assert message["answers_to"] == "3" and message["text"] == "GOOD DAY", text


def test_a_late_unable_to_an_older_instruction_does_not_cancel_the_newer_one(link):
    station = cruising(link)
    code = logon(link)
    older = climb_asked(link, code)
    newer, _ = newer_told(link, station)
    send(link, "cpdlc", code, f"/data2/3/{older}/N/UNABLE")
    flight = link.engine.flight
    assert flight.pending is newer and flight.linked is newer
    assert send(link, "poll") == "ok"


@pytest.mark.parametrize("word", ["WILCO", "UNABLE"])
def test_an_answer_naming_a_message_never_sent_answers_nothing(link, word):
    station = cruising(link)
    code = logon(link)
    climb_asked(link, code)
    newer, _ = newer_told(link, station)
    send(link, "cpdlc", code, f"/data2/3/999/N/{word}")
    assert link.engine.flight.pending is newer and link.engine.flight.linked is newer


def test_a_wilco_without_a_number_is_taken_for_the_instruction_waiting(link):
    station = cruising(link)
    code = logon(link)
    climb_asked(link, code)
    newer_told(link, station)
    send(link, "cpdlc", code, "/data2/3//N/WILCO")
    flight = link.engine.flight
    assert flight.pending is None and flight.linked is None
    assert "/NE/GOOD DAY" in send(link, "poll")
