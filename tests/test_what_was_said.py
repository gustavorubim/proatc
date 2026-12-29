"""Whatever a pilot says, a value in it is read whole or not at all: never a part of it, never another, never one nobody said.

The calls are made up (tests/said.py): any value, said in any of the ways pilots and speech recognition use, among others,
with the names around it. What the words cannot settle is left to a language model, so "nothing" is a right answer; a wrong
number is not, because the controller acts on it, or corrects a readback that was right."""

import dataclasses
import random
import re

import pytest

from proatc import callsigns, datalink, emergency, flightreview, health, heard, intents, phraseology, phrasing, report, smallmodel
from proatc.intents import Intent
from tests import said

GLUE = (", ", " and ", ", then ", " with ")
STATIONS = ("Someplace Tower", "Northfield Approach", "Eastland Control", "Someplace Ground")
CALLS = 6000


def spoken_name(filed: str) -> str:
    return phraseology.filed_callsign(filed) or phraseology.spoken_callsign(filed)


def a_call(rng: random.Random, most: int = 3) -> tuple[str, dict, str, str]:
    """(the call, the values in it, the callsign as the engine says it, the station)."""
    values = {field: said.VALUES[field](rng) for field in rng.sample(list(said.VALUES), rng.randint(1, most))}
    body = rng.choice(GLUE).join(words for _, words in values.values())
    (filed, name), station = said.callsign(rng), rng.choice(STATIONS)
    text = rng.choice((f"{body}, {name}", f"{name}, {body}", f"{station}, {name}, {body}"))
    return text, {field: value for field, (value, _) in values.items()}, spoken_name(filed), station


def read(text: str, name: str = "", station: str = "", instruction: str = "") -> dict:
    found = heard.values(heard.addressed(text, name, station), instruction, [])
    return {field: found[field] for field in said.VALUES if field in found}


# ---- the values of a call ----------------------------------------------------------------------------------------------


def test_a_value_is_read_whole_or_not_at_all():
    rng, missed = random.Random(1), 0
    for _ in range(CALLS):
        text, values, name, station = a_call(rng)
        found = read(text, name, station)
        wrong = {field: value for field, value in found.items() if value != values.get(field)}
        assert not wrong, f"the pilot said {text!r}: that holds {values}, and was heard as {wrong}"
        missed += len(values) - len(found)
    assert missed < 0.02 * CALLS, "values said plainly are not read any more: every one of them then waits for a model"


def test_a_value_said_by_itself_is_read():
    rng = random.Random(2)
    for _ in range(CALLS // 2):
        text, values, name, station = a_call(rng, most=1)
        assert read(text, name, station) == values, f"the pilot said {text!r}"


FIGURES = {"heading": 3, "speed": 3, "squawk": 4, "frequency": 6}


@pytest.mark.parametrize("field", FIGURES)
def test_a_digit_too_many_makes_a_value_nobody_said(field):
    rng = random.Random(3)
    lead = {"heading": "fly heading", "speed": "reduce speed", "squawk": "squawk", "frequency": "contact"}[field]
    for _ in range(300):
        value = said.VALUES[field](rng)[0]
        figures = re.sub(r"\D", "", f"{value:03.0f}" if isinstance(value, float) else value) + rng.choice("0123456789")
        digits = said.one_by_one(rng, figures)
        if field == "frequency":
            digits = f"{said.one_by_one(rng, figures[:3])} decimal {said.one_by_one(rng, figures[3:])}"
        text = f"{lead} {digits}{' knots' if field == 'speed' else ''}"
        assert field not in read(text), f"{text!r} was heard as {read(text)}: a digit was dropped"


def test_the_digits_of_a_callsign_are_no_value():
    rng = random.Random(4)
    for _ in range(1500):
        filed, name = said.callsign(rng)
        station = rng.choice(STATIONS)
        text = f"{station}, {name}, {rng.choice(('request taxi', 'ready', 'with you', 'request climb', 'say again'))}"
        assert not read(text, spoken_name(filed), station), (
            f"{text!r} was heard to hold {read(text, spoken_name(filed), station)}"
        )


def test_what_the_controller_says_is_heard_as_it_was_meant():
    """Every number a controller can say, in the engine's own words, and read back in those words."""
    rng = random.Random(5)
    for _ in range(1500):
        feet, degrees = 100 * rng.randrange(10, 450), rng.randint(1, 360)
        khz = said.VALUES["frequency"](rng)[0]
        for transition, faa in ((6000, False), (18000, True)):
            level = phraseology.level(feet, transition, faa)
            told = round(feet, -2) if feet >= transition else feet
            assert read(f"climb {level}").get("altitude") == told, f"{feet} ft is said {level!r}"
        assert read(f"heading {phraseology.heading(degrees)}")["heading"] == degrees
        words = phraseology.frequency(int(khz.replace(".", "")))
        assert read(f"contact Someplace Tower {words}")["frequency"] == khz, words
        heard_in_review = health.HANDOFF.search(f"contact Someplace Tower {words}")
        assert heard_in_review and health._spoken_frequency(heard_in_review["freq"]) == int(khz.replace(".", "")), (
            f"the review of a flight does not know the frequency in {words!r}"
        )
        runway = said.VALUES["runway"](rng)[0]
        assert read(f"runway {phraseology.runway(runway)}")["runway"] == runway
        pressure = rng.randint(940, 1050)
        assert read(phraseology.qnh(pressure))["qnh"] == pressure


# ---- readbacks ---------------------------------------------------------------------------------------------------------

READ_BACK = ("altitude", "heading", "speed", "squawk", "qnh", "frequency", "runway")


def instruction(rng: random.Random) -> tuple[str, dict]:
    values = {field: said.VALUES[field](rng) for field in rng.sample(READ_BACK, rng.randint(1, 3))}
    return ", ".join(words for _, words in values.values()), {field: value for field, (value, _) in values.items()}


def test_a_readback_is_taken_as_right_only_when_all_of_it_is():
    """A value changed, left out, or for another thing: the controller corrects it, and so it must not pass as right."""
    rng, taken = random.Random(6), 0
    for _ in range(CALLS // 2):
        given, expect = instruction(rng)
        filed, name = said.callsign(rng)
        who = {"callsign": spoken_name(filed), "station": "Someplace Tower"}
        parts = {field: said.VALUES[field](rng) for field in expect}
        for field, value in expect.items():
            while parts[field][0] != value:  # the same value, said in some other way
                parts[field] = said.said_so(rng, field, value)
        right = f"{', '.join(words for _, words in parts.values())}, {name}"
        found = heard.plainly(right, (), given, expect, **who)
        if found is not None:
            taken += 1
            assert {field: found[field] for field in expect} == expect, f"{given!r} read back {right!r}: heard as {found}"
        field = rng.choice(list(expect))
        other = said.VALUES[field](rng)
        while other[0] == expect[field]:
            other = said.VALUES[field](rng)
        for what, words in (("another value", other[1]), ("nothing", "")):
            wrong = f"{', '.join(filter(None, (words if one == field else said_ for one, (_, said_) in parts.items())))}, {name}"
            passed = heard.plainly(wrong, (), given, expect, **who)
            assert not (passed and passed["intent"] == "readback"), (
                f"{given!r} was read back {wrong!r}, with {what} for the {field}: taken as right"
            )
    assert taken > 0.5 * CALLS // 2, "readbacks that are right and complete wait for a language model"


@pytest.mark.parametrize("kind", sorted(heard.FIELDS_OF))
def test_a_call_told_by_a_model_holds_only_what_was_said(kind):
    """A small model tells which call it is. Its values are those of the words, whichever call that is."""
    rng = random.Random(7)
    for _ in range(150):
        text, values, name, station = a_call(rng)
        data = heard.with_values(kind, text, "", [], name, station)
        made = smallmodel.SmallParser._filled(kind, text, "", [], name, station)
        for field in said.VALUES:
            assert data.get(field) in (None, values.get(field)), f"{text!r} as {kind}: {field} is {data.get(field)}"
            assert getattr(made, field) in (None, values.get(field)), f"{text!r} as {kind}: {field} is {getattr(made, field)}"
            if data.get(field) is not None:
                assert getattr(made, field) == values[field], f"the {field} of {text!r} was heard, and lost on the way"


# ---- a model's answer --------------------------------------------------------------------------------------------------

LIMITS = {"altitude": (0, 60000), "heading": (0, 360), "speed": (60, 400), "qnh": (20, 1100)}


def test_a_value_of_a_models_answer_is_kept_whole_or_dropped():
    rng = random.Random(8)
    for _ in range(3000):
        values = {field: said.VALUES[field](rng)[0] for field in said.VALUES}
        made = intents._clean({"intent": "readback", **values})
        assert {field: getattr(made, field) for field in values} == values, "an answer that is right was changed"
        again = intents._clean(dataclasses.asdict(made))
        assert again == made, "a call read once more from a journal, or clicked on a phone, is another call"
        spoiled = {
            "squawk": values["squawk"] + "1", "frequency": values["frequency"] + "5", "runway": "4" + values["runway"],
            "altitude": 1e6 + values["altitude"], "heading": 361 + values["heading"], "speed": 400 + values["speed"],
            "qnh": 2000 + values["qnh"],
        }  # fmt: skip
        made = intents._clean({"intent": "readback", **spoiled})
        kept = {field: getattr(made, field) for field in spoiled if getattr(made, field) is not None}
        assert not kept, f"of {spoiled} a part was taken for the value: {kept}"


def test_every_kind_of_value_survives_being_written_down():
    """A click, a journal and a replay carry a call as data: each field of it comes back as it was."""
    samples = {
        "callsign": "Speedbird 123", "destination": "Someplace", "fix": "ALPHA", "flight_rules": "IFR", "position": "downwind",
        "touch_and_go": True, "via_arrival": True, "route": "ALPHA J45 BRAVO", "direction": "left", "approach": "RNAV", "variant": "Z",
        "service": "basic", "compass": "north east", "item": "runway", "nature": next(iter(emergency.NATURES)), "minutes": 90,
        "people": 3, "runway": "09L", "atis": "K", "squawk": "0421", "qnh": 1013.0, "frequency": "118.505", "altitude": 6000.0,
        "heading": 270.0, "speed": 210.0, "intent": "request_approach", "stand": "gate b 1 2",
    }  # fmt: skip
    assert set(samples) == {field.name for field in dataclasses.fields(Intent)}, "a new field: add one like those here"
    assert dataclasses.asdict(Intent.from_dict(samples)) == samples


# ---- fuel and people ---------------------------------------------------------------------------------------------------


def test_the_fuel_and_the_people_on_board_are_those_said():
    rng = random.Random(9)
    for _ in range(3000):
        hours, minutes, people = rng.randint(0, 9), rng.randint(1, 59), rng.randint(1, 400)
        many = rng.choice((str(people), said.under_hundred(people) if people < 100 else said.one_by_one(rng, str(people))))
        short = rng.choice((str(minutes), said.under_hundred(minutes)))
        total = 60 * hours + minutes
        time = (
            f"{said.DIGITS[hours]} hour{'s' if hours > 1 else ''} {rng.choice(('', 'and '))}{short} minutes"
            if hours
            else f"{short} minutes"
        )
        fuel = f"{time} {rng.choice(('of fuel', 'fuel remaining', 'endurance'))}"
        board = f"{many} {rng.choice(('souls on board', 'people on board', 'persons on board', 'on board'))}"
        calling = f"Speedbird {rng.randint(100, 999)}, "
        text = rng.choice((f"{fuel}, {board}", f"{board}, {fuel}", f"{calling}{fuel}, {board}"))
        found = emergency.said(text)
        assert (found.get("minutes"), found.get("people")) == (total, people), f"{text!r} was heard as {found}"
        for one, other in ((fuel, "people"), (board, "minutes")):
            assert other not in emergency.said(one), f"{one!r} was heard to say the {other} too"
        assert emergency.said(f"{emergency.duration(total)} of fuel")["minutes"] == total, "not heard as the controller says it"


# ---- callsigns ---------------------------------------------------------------------------------------------------------


def test_a_callsign_typed_in_any_way_is_one_and_the_same():
    rng = random.Random(10)
    for _ in range(2000):
        filed, name = said.callsign(rng)
        for written in (filed, filed.lower(), f" {filed} ", spoken_name(filed), spoken_name(filed).upper()):
            assert callsigns.typed(written) == filed, f"{written!r} was kept as {callsigns.typed(written)!r}, not {filed!r}"
        assert not heard.addressed(f"Someplace Tower, {name}", spoken_name(filed), "Someplace Tower"), (
            f"{name!r} is the flight's own callsign, and a part of it was taken for a call"
        )


def test_no_part_of_a_callsign_is_left_in_a_copy_for_others():
    rng = random.Random(11)
    for _ in range(1500):
        filed, name = said.callsign(rng)
        names = report.callsigns([{"callsign": filed, "callsign_spoken": spoken_name(filed)}])
        text = f"Someplace Tower, {name}, request taxi"
        masked = report.mask({"type": "pilot", "text": text}, report.any_of(names), callsigns.Partial(names))["text"]
        assert masked == f"Someplace Tower, {report.MASK}, request taxi", f"{text!r} was sent as {masked!r}"


# ---- written messages --------------------------------------------------------------------------------------------------


def test_a_number_written_for_the_datalink_is_the_one_said():
    rng = random.Random(12)
    for _ in range(3000):
        feet, khz = 100 * rng.randrange(10, 450), said.VALUES["frequency"](rng)[0]
        level = phraseology.level(feet, 18000, True)
        line = datalink.written(f"climb and maintain {level}")
        shown = f"FL{feet // 100:03d}" if feet > 18000 else str(feet)
        assert re.search(rf"\b{shown}\b", line), f"{level!r} was written {line!r}"
        assert khz in datalink.written(f"contact Eastland Control {phraseology.frequency(int(khz.replace('.', '')))}")
        runway = said.VALUES["runway"](rng)[0]
        assert runway in datalink.written(f"cleared to land runway {phraseology.runway(runway)}")
        asked = datalink.read(
            f"REQUEST {rng.choice(('', 'CLIMB TO ', 'DESCENT TO '))}{shown if shown[0] == 'F' else shown + ' FT'}"
        )
        if feet >= 4000:
            assert asked is not None and asked.altitude == feet, f"{shown} was asked for in writing, and read as {asked}"


def test_a_written_message_is_read_whole_or_not_at_all():
    rng = random.Random(13)
    for _ in range(2000):
        figures = str(rng.randint(100000, 9999999))
        lines = [f"REQUEST CLIMB TO FL{figures}", f"REQUEST CLIMB TO {figures} FT", f"REQUEST CLIMB AT {figures[:4]}Z"]
        for line in lines:
            found = datalink.read(line)
            assert found is None or found.altitude is None, f"{line!r} was read as a climb to {found.altitude} ft"


def test_an_odd_level_is_found_in_any_words_and_no_level_is_odd_that_is_not():
    for hundreds in range(180, 460):
        level = phraseology.level(hundreds * 100, 18000, True)
        event = {"t": 1e9, "type": "atc", "station": "Eastland Center", "text": f"climb and maintain {level}"}
        found = flightreview.odd_levels([event])
        assert bool(found) == bool(hundreds % 5), f"{level}: {found}"


# ---- a call worded for the pilot -----------------------------------------------------------------------------------------


def test_a_call_worded_for_the_pilot_is_the_one_on_the_list_and_nothing_is_added():
    rng = random.Random(14)
    for _ in range(300):
        calls = []
        for number in range(rng.randint(1, 8)):
            feet, words = said.VALUES["altitude"](rng)
            text = f"Eastland Control, November one two three, request {words}"
            calls.append({"label": f"Call {number}", "text": text, "intent": {"intent": "request_climb", "altitude": feet}})
        choice = rng.randint(-2, 12)
        found = phrasing.phrase(
            "higher please", "Eastland Control", "", calls, lambda *_, choice=choice: f'{{"choice": {choice}}}'
        )
        if 1 <= choice <= len(calls):
            wanted = calls[choice - 1]
            assert found == {"text": wanted["text"], "intent": wanted["intent"]}, f"number {choice} was chosen, and another made"
            assert found["intent"] is not wanted["intent"], "what the pilot is offered must not change with what is sent"
        else:
            assert set(found) == {"note"} and found["note"], f"there is no number {choice}, and {found} was made of it"
