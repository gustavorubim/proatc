"""What a call says by its words alone (heard.py), and a small language model on this computer (smallmodel.py).

Reported of 0.55.0: with a local model of 1.2 billion parameters everything said was taken for a radio check."""

import json
import random

import pytest

from proatc import bench, heard, smallmodel
from proatc.config import Config, Llm
from proatc.flights import misheard
from proatc.intents import INTENTS, Intent
from proatc.llm import Controller
from proatc.voice_loop import NO_MODEL
from tests.sim import APPROACH, Rig

WHO = "November one two three Alfa Bravo"
KNOWN = ["BIBAX", "INPIP", "EGPF", "EGPH"]
OFFERS = [
    {"label": "Request taxi", "text": f"Boston Ground, {WHO}, request taxi, information Bravo", "intent": {"intent": "request_taxi", "atis": "B"}},
    {"label": "Request wind", "text": f"{WHO}, request the wind", "intent": {"intent": "request_weather"}},
    {"label": "Direct", "text": f"{WHO}, request direct INPIP", "intent": {"intent": "request_direct", "fix": "INPIP"}},
    {"label": "Climb", "text": f"{WHO}, request climb flight level 380", "intent": {"intent": "request_climb", "altitude": 38000}},
]  # fmt: skip


def plainly(said, offers=OFFERS, **more):
    return heard.plainly(said, offers, callsign=WHO, station="Boston Ground", known=KNOWN, **more)


# ---- by the words alone ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "said, kind",
    [
        ("Boston Ground, November 123AB, request taxi", "request_taxi"),
        ("Ground, N123AB, we'd like to taxi please", "request_taxi"),
        ("we were told to taxi by someone else", None),
        ("request the wind", "request_weather"),
        ("Request direct INPIP", "request_direct"),
        ("ready for departure", "ready_for_departure"),
        ("say again", "say_again"),
        ("radio check", "radio_check"),
        ("mayday mayday mayday engine failure", "mayday"),
        ("mayday mayday mayday, cancel mayday", None),
        ("could you tell us a joke", None),
        ("Santa Paula traffic, November 123AB, going around runway 22, Santa Paula", None),  # to the other pilots
    ],
)
def test_a_standard_call_needs_no_model(said, kind):
    found = plainly(said)
    assert (found or {}).get("intent") == kind


def test_a_value_the_call_on_offer_has_is_never_made_up():
    assert plainly("request climb") == {"intent": "request_climb"}  # not to the level the button would ask for
    assert plainly("request climb flight level 360")["altitude"] == 36000


INSTRUCTIONS = [
    ("descend and maintain four thousand, turn left heading three four zero", {"altitude": 4000, "heading": 340}),
    ("contact Boston Approach one two four decimal six five", {"frequency": "124.650"}),
    ("cleared to Denver, squawk two seven four one", {"squawk": "2741"}),
    ("runway two two right, line up and wait", {"runway": "22R"}),
    ("taxi via Alfa, hold short runway zero nine", {"hold_short": "09"}),
    ("cross runway one eight", {"crossing": "18"}),
    ("climb flight level two four zero, reduce speed two five zero knots", {"altitude": 24000, "speed": 250}),
    ("descend three thousand feet, Q N H one zero one three", {"altitude": 3000, "qnh": 1013}),
    ("climb and maintain five thousand, altimeter two niner niner two", {"altitude": 5000, "qnh": 29.92}),
]


@pytest.mark.parametrize("text, expect", INSTRUCTIONS)
def test_a_readback_is_taken_when_it_is_right_and_never_when_a_number_is_wrong(text, expect):
    told = f"{WHO}, {text}"
    assert plainly(f"{text}, {WHO}", instruction=told, expect=expect)["intent"] == "readback"
    wrong = misheard(expect)
    assert len(wrong) == len(expect)
    for key, value in wrong:
        assert plainly(f"{text}, {WHO}", instruction=told, expect={**expect, key: value}) is None, key


@pytest.mark.parametrize("text, expect", INSTRUCTIONS)
def test_every_digit_said_wrong_is_noticed(text, expect):
    """One figure after another replaced by another one: not taken for right, and never "corrected" on the pilot's behalf."""
    digits = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "niner")
    words = text.split()
    for at, word in enumerate(words):
        if word.strip(",") not in digits:
            continue
        for other in digits:
            if other == word.strip(","):
                continue
            said = " ".join([*words[:at], other, *words[at + 1 :]])
            assert plainly(said, instruction=text, expect=expect) is None, said


@pytest.mark.parametrize(
    "text, expect, said",
    [
        ("descend three thousand feet, Q N H one zero one three", {"altitude": 3000, "qnh": 1013}, "Q N H one zero one three three"),
        ("altimeter two niner niner two", {"qnh": 29.92}, "altimeter two niner decimal niner two two"),
        ("contact Boston Approach one two four decimal seven two five", {"frequency": "124.725"}, "one two four decimal seven two five five"),
        ("contact Boston Approach one two four decimal seven two five", {"frequency": "124.725"}, "one two four decimal seven two four"),
        ("runway three one, line up and wait", {"runway": "31"}, "runway three one one, line up and wait"),
        ("runway one four, line up and wait", {"runway": "14"}, "runway one four six four, line up and wait"),
    ],
)  # fmt: skip
def test_a_digit_too_many_is_noticed(text, expect, said):
    """Found by saying some hundred thousand garbled readbacks: the digits after a whole number were not looked at."""
    told = said if said.startswith("runway") else f"{text.split(',')[0]}, {said}" if "," in text else said
    assert plainly(told, instruction=text, expect=expect) is None
    assert plainly(text, instruction=text, expect=expect)["intent"] == "readback"


def test_garbled_readbacks_never_pass_with_another_number():
    """A digit changed, added or lost inside a number: refused every time. Words lost or hesitated over change nothing."""
    digits = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "niner")
    rng = random.Random(57)
    for _ in range(3000):
        text, expect = rng.choice(INSTRUCTIONS)
        words = text.replace(",", " ,").split()
        inside = [at for at, word in enumerate(words) if word in digits and words[at - 1] in digits]
        if not inside:
            continue
        at, how = rng.choice(inside), rng.choice(("changed", "added", "lost"))
        other = rng.choice([digit for digit in digits if digit != words[at]])
        words[at : at + 1] = {"changed": [other], "added": [words[at], other], "lost": []}[how]
        said = " ".join(words).replace(" ,", ",")
        if "decimal six five zero" in said:
            continue  # the same frequency
        assert plainly(said, instruction=text, expect=expect) is None, (text, said)


def test_what_is_left_out_of_a_readback_is_not_filled_in():
    text, expect = INSTRUCTIONS[0]
    assert plainly("descend four thousand", instruction=text, expect=expect) is None
    assert plainly("roger", instruction=text, expect=expect) is None
    assert plainly(f"{text}, and request direct INPIP", instruction=text, expect=expect) is None


def test_the_runway_to_hold_short_of_does_not_stand_for_the_one_to_taxi_to():
    text, expect = "runway two two right, taxi via Alfa, hold short runway one eight", {"runway": "22R", "hold_short": "18"}
    assert plainly(text, instruction=text, expect=expect)["runway"] == "22R"
    assert plainly("taxi via Alfa, hold short runway one eight", instruction=text, expect=expect) is None


def test_the_level_said_counts_and_not_the_one_on_the_button():
    offer = {
        "label": "Check in",
        "text": f"{WHO}, climbing flight level 380",
        "intent": {"intent": "check_in", "altitude": 38000},
    }
    assert plainly("climbing flight level 360", [offer]) == {"intent": "check_in", "altitude": 36000}


def test_a_call_to_the_other_pilots_is_not_one_to_a_controller():
    """Found by flying the sweeps' flights with every call spoken: a small field's own name is "Center"."""
    said = f"Center traffic, {WHO}, going around runway three five, Center"
    assert heard.plainly(said, (), callsign=WHO, station="Center Traffic") is None


def rows():
    for name in ("UNDERSTOOD", "FRESH", "HELD_OUT"):
        for row in getattr(bench, name):
            yield row[-3:]


def test_the_words_never_say_another_call_than_was_meant():
    """225 calls and what each means: the rules may leave one to the model, and may not get one wrong."""
    settled = 0
    for said, last, want in rows():
        for question in (True, False):
            found = heard.plainly(said, (), last, None, WHO, "", KNOWN, question=question)
            assert found is None or found["intent"] == want["intent"], said
            for waiting in {bool(last), False}:
                kind = heard.likely(said, last, waiting, question, WHO)
                assert kind in (None, want["intent"]), said
                settled += kind is not None
    assert settled > 100


# ---- a small model ---------------------------------------------------------------------------------------------------


class Model:
    """Answers with what it is told to, and keeps what it was asked."""

    builtin = local = True

    def __init__(self, answer="other", sure=1.0):
        self.answer, self.sure, self.asked, self.histories = answer, sure, [], {}

    def pick(self, system, user, answer, max_tokens):
        self.asked.append((system, user, answer))
        return self.answer, self.sure

    def complete(self, *args, **kwargs):
        raise AssertionError("the built-in model only tells kinds of call")

    reply = complete

    def remember(self, *args):
        pass


def test_every_kind_of_call_is_known_to_the_small_model_and_offered_where_it_can_be_made():
    assert set(smallmodel.EXAMPLES) == set(INTENTS)
    ground, air = smallmodel.kinds(True), smallmodel.kinds(False)
    assert set(ground) | set(air) == set(INTENTS)
    assert "request_pushback" not in air and "request_descent" not in ground
    assert len(smallmodel.system(False)) < 7000  # the long instructions are 10,000 characters


def allowed(model):
    return model.asked[-1][2]["grammar"]


def test_a_request_can_not_be_read_as_a_radio_check():
    model = Model("radio_check")
    for said in ("we would like a lower level", "can we go straight to inpip", "we have the field"):
        assert smallmodel.SmallParser(model).parse(said, on_ground=False).intent == "other"
        assert '"radio_check"' not in allowed(model)
    assert smallmodel.SmallParser(model).parse("can you hear us on this radio", on_ground=False).intent == "radio_check"


def test_a_model_that_is_not_sure_makes_the_controller_ask_again():
    said = "we would like a lower level"
    assert smallmodel.SmallParser(Model("request_descent", 0.9)).parse(said, on_ground=False).intent == "request_descent"
    assert smallmodel.SmallParser(Model("request_descent", 0.3)).parse(said, on_ground=False).intent == "other"


def test_the_values_are_those_said_whatever_the_model_answers():
    found = smallmodel.SmallParser(Model("request_climb")).parse(
        "it is bumpy, any chance of flight level three seven zero", on_ground=False
    )
    assert (found.intent, found.altitude) == ("request_climb", 37000)


def test_a_waypoint_written_as_it_sounds_is_found():
    found = smallmodel.SmallParser(Model("request_direct")).parse("can we go direct in pip", known=KNOWN, on_ground=False)
    assert found.fix == "INPIP"


def test_a_wrong_readback_keeps_its_wrong_number():
    """It must reach the engine as it was said, which then corrects it."""
    model = Model()
    found = smallmodel.SmallParser(model).parse(
        "climbing five thousand",
        "November one two three Alfa Bravo, climb and maintain six thousand",
        on_ground=False,
        waiting=True,
    )
    assert (found.intent, found.altitude) == ("readback", 5000) and not model.asked


class Answer:
    def __init__(self, status, text="", logprobs=None):
        self.status_code, self.text = status, text
        self.logprobs = logprobs

    def json(self):
        return {
            "choices": [
                {"message": {"content": self.text}, "logprobs": {"content": [{"logprob": p} for p in self.logprobs or []]}}
            ]
        }


def test_a_server_that_knows_no_schemas_is_asked_without_one():
    controller, sent = Controller(Llm(provider="local"), None), []

    def post(url, json):
        sent.append(dict(json))
        return Answer(400, "unknown field") if "response_format" in json else Answer(200, '{"call": "request_climb"}')

    controller.client.post = post
    parser = smallmodel.SmallParser(controller)
    assert parser.parse("could we have something higher", on_ground=False).intent == "request_climb"
    assert parser.parse("we could use a bit more altitude", on_ground=False).intent == "request_climb"
    assert [("response_format" in body) for body in sent] == [True, False, False]


def test_how_sure_the_built_in_model_is_comes_from_its_server():
    controller, sent = Controller(Llm(provider="builtin"), None, None, ("http://127.0.0.1:1/v1", "secret")), []

    def post(url, json):
        sent.append((url, json))
        return Answer(200, "request_climb", [-0.1, -0.4])

    controller.client.post = post
    text, sure = controller.pick("system", "user", smallmodel.one_of(["request_climb"], 1), 10)
    assert text == "request_climb" and sure == pytest.approx(0.6065, abs=0.001)
    assert sent[0][0] == "http://127.0.0.1:1/v1" and sent[0][1]["id_slot"] == 1 and controller.usage["cost"] == 0
    assert controller.client.headers["Authorization"] == "Bearer secret"


# ---- on the radio ----------------------------------------------------------------------------------------------------


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path, copilot="off", khz=APPROACH, miles_out=30)
    yield rig
    rig.stop()


def transmit(rig, said, controller=None, parser=None):
    """One spoken call to the controller on frequency: (what is answered, the events)."""
    from proatc import voice_loop

    session, events = rig.session, []
    raw, station, issue = session._station_and_issue()
    context = {"station": {"you_are": station.callsign}}
    text = voice_loop._answer(
        said, None, context, station.key, station, issue, raw, controller, rig.engine, parser, events.append
    )
    return text, events, context


def understood(events):
    return [(event["intent"], event.get("by")) for event in events if event["type"] == "understood"]


def test_with_no_model_at_all_standard_calls_are_answered(rig):
    text, events, _ = transmit(rig, "radio check")
    assert text and understood(events) == [("radio_check", "words")]
    text, events, _ = transmit(rig, "we were wondering about the scenery")
    assert text == "" and not understood(events) and rig.engine.flight.last_note == NO_MODEL


def test_a_standard_call_does_not_wait_for_the_model(rig):
    class Never:
        def parse(self, *args, **kwargs):
            raise AssertionError("asked")

    _, events, _ = transmit(rig, "radio check", Model(), Never())
    assert understood(events) == [("radio_check", "words")]


def test_a_radio_check_nobody_made_is_not_answered_with_one(rig):
    class Large:
        def parse(self, transcript, last="", known=None, situation=""):
            return Intent("radio_check")

    class Free:
        histories: dict = {}  # noqa: RUF012

        def complete(self, *args, **kwargs):
            return "{}"

        def reply(self, *args, **kwargs):
            return "Say again"

        def remember(self, *args):
            pass

    text, events, _ = transmit(rig, "we would like something lower when able", Free(), Large())
    assert understood(events)[0] == ("other", "model") and "read you" not in text.lower()


def test_the_built_in_model_says_nothing_of_its_own(rig):
    model = Model("other")
    text, events, context = transmit(rig, "the coffee is very good today", model, smallmodel.SmallParser(model))
    assert text.endswith("unable, say again your request") and context["fallback"] and context["way_out"]
    assert understood(events) == [("other", "model")] and len(model.asked) == 1


def test_the_quick_test_is_of_calls_a_model_has_to_read():
    for ground, said, last, kind in smallmodel.QUICK_TEST:
        assert heard.likely(said, last) is None and heard.plainly(said, (), last) is None, said
        assert kind in smallmodel.kinds(ground)
        assert smallmodel.possible(kind, said, last, heard.tokens(said)), said


def test_the_calls_of_a_simulated_flight_are_told_by_their_words(rig):
    """The calls on offer, as they stand: each its own, or left to a model. The sweeps do the same with every flight."""
    raw, station, issue = rig.session._station_and_issue()
    calls = [c for c in rig.engine.suggestions(station, issue, raw) if not c.get("needs") and c["intent"]["intent"] != "readback"]
    told = [heard.plainly(c["text"], calls, callsign=rig.engine._callsign(raw), station=station.callsign) for c in calls]
    assert len(calls) > 5
    assert all(found is None or found["intent"] == c["intent"]["intent"] for found, c in zip(told, calls, strict=True))
    assert sum(found is not None for found in told) >= len(calls) * 0.6


def test_numbers_are_read_however_they_are_written():
    rng = random.Random(3)
    names = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "niner")
    for _ in range(300):
        level = rng.randrange(60, 430, 10)
        spoken = " ".join(names[int(d)] for d in f"{level:03d}")
        for said in (f"climb flight level {level:03d}", f"climb flight level {spoken}", f"climb FL{level:03d}"):
            assert heard.values(heard.tokens(said))["altitude"] == level * 100, said
        runway = f"{rng.randint(1, 36):02d}"
        assert heard.values(heard.tokens(f"runway {runway}L"))["runway"] == f"{runway}L"
        assert (
            heard.values(heard.tokens(f"runway {names[int(runway[0])]} {names[int(runway[1])]} left"))["runway"] == f"{runway}L"
        )


def test_settings_know_the_built_in_model():
    from proatc.builtin import BY_KEY
    from proatc.config import BUILTIN_MODELS, validate

    assert set(BUILTIN_MODELS) == set(BY_KEY)
    assert validate({"llm": {"provider": "builtin", "builtin_model": BUILTIN_MODELS[0], "builtin_graphics": True}})
    with pytest.raises(ValueError):
        validate({"llm": {"builtin_model": "../../else"}})
    assert Config().llm.provider == "openrouter"  # never on by itself
    assert json.dumps(Llm().__dict__)
