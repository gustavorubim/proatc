"""The names of stands as a controller says them, and the place a pilot asks to park at. From a user's report: ground
answered a request to taxi to the FBO with "taxi to gate Foxtrot Bravo Oscar"."""

import re

import pytest

from proatc import heard, stands
from proatc import phraseology as say
from proatc.engine import Phase
from proatc.intents import Intent, _clean, in_words
from proatc.taxi import Parking, parse_taxi
from tests.test_gate import ISSUE
from tests.test_realism import ground_world, taxiing

SAID = {
    # as the scenery writes it: (in the United States, elsewhere)
    "12": ("gate one two", "stand one two"),
    "B12": ("gate Bravo one two", "stand Bravo one two"),
    "Gate 5": ("gate five", "stand five"),
    "Gate 08 (GA) A": ("gate zero eight Alfa", "stand zero eight Alfa"),
    "Terminal 3 Gate L1": ("gate Lima one", "stand Lima one"),
    "FBO": ("the F B O", "the F B O"),
    "FBO2": ("the F B O", "the F B O"),
    "Signature FBO": ("the Signature F B O", "the Signature F B O"),
    "Signature Flight FBO West": ("the Signature Flight west F B O", "the Signature Flight west F B O"),
    "Atlantic Aviation": ("Atlantic Aviation", "Atlantic Aviation"),
    "GA": ("general aviation parking", "general aviation parking"),
    "G.A. Ramp Start": ("general aviation parking", "general aviation parking"),
    "GA 3": ("general aviation spot three", "general aviation stand three"),
    "Ramp": ("the ramp", "the ramp"),
    "Ramp 4": ("ramp four", "ramp four"),
    "Ramp A": ("ramp Alfa", "ramp Alfa"),
    "South  Ramp": ("the south ramp", "the south ramp"),
    "N Hangar": ("the north hangar", "the north hangar"),
    "Apron": ("the apron", "the apron"),
    "Cargo": ("the cargo ramp", "the cargo apron"),
    "Cargo 3": ("cargo three", "cargo three"),
    "MIL": ("the military ramp", "the military apron"),
    "Tie-Down 7": ("the tie-downs", "the tie-downs"),
    "New Ramp Start 7": ("parking", "parking"),  # the scenery editor's own: no name at all
    "RPT": ("parking", "parking"),
    "": ("parking", "parking"),
}


@pytest.mark.parametrize("name", SAID)
def test_a_word_is_said_and_a_code_is_spelled(name):
    assert (stands.spoken(name, True), stands.spoken(name, False)) == SAID[name]


WORDS = (
    "FBO",
    "RAMP",
    "GATE",
    "APRON",
    "FUEL",
    "HELI",
    "MIL",
    "CARGO",
    "GRASS",
    "PARK",
    "RPT",
    "ANG",
    "UPS",
    "WEST",
    "STAND",
    "HANGAR",
    "XYZ",
)


@pytest.mark.parametrize("shape", ("{}", "{} 4", "{}4", "4 {}", "{} A", "A {}", "New {} Start 4", "{} ({})", "{}-{}", "{}_B2"))
def test_no_word_in_a_name_is_ever_spelled_letter_by_letter(shape):
    for word in WORDS:
        name = shape.replace("{}", word)
        spelled = " ".join(say.letter(letter) for letter in word)
        for faa in (True, False):
            said = stands.spoken(name, faa)
            assert spelled not in said, (name, said)
            assert said and "  " not in said and said == said.strip(), (name, said)


ASKS = {
    "ground, november one two three, request taxi to the FBO": "fbo",
    "request taxi to the F.B.O., please": "fbo",
    "clear of runway two seven, taxi to Signature": "signature",
    "clear of two seven, we're going to Atlantic Aviation": "atlantic aviation",
    "request taxi to general aviation parking with information Charlie": "general aviation parking",
    "request taxi to gate bravo twelve": "gate bravo 1 2",
    "request taxi to the north ramp": "north ramp",
    "request FBO parking": "fbo parking",
    # and nowhere to park in these
    "request taxi": "",
    "request taxi to runway two seven left": "",
    "request taxi for VFR departure to the north": "",
    "ready to taxi, information Bravo": "",
    "request taxi to the active": "",
    "clear of runway two seven": "",
    "thank you, good day": "",
}


@pytest.mark.parametrize("call", ASKS)
def test_where_to_park_is_read_from_the_call(call):
    assert stands.asked(heard.tokens(call))[1] == ASKS[call]
    assert in_words(Intent("request_taxi"), call).stand == (ASKS[call] or None)
    assert in_words(Intent("ready_for_departure"), call).stand is None


@pytest.mark.parametrize("place", ("the FBO", "Signature", "gate bravo twelve", "general aviation"))
def test_a_taxi_to_a_place_is_understood_without_a_language_model(place):
    assert (heard.plainly(f"request taxi to {place}", callsign="November one two three") or {}).get("intent") == "request_taxi"


def test_the_place_is_kept_in_a_call_read_back_from_the_log():
    assert _clean({"intent": "request_taxi", "stand": "fbo"}).stand == "fbo"


# A runway along the north, the exit at its middle, and a taxiway south past every place to park.
FIELD = """1201 52.0000 -1.0000 both 0 exit
1201 51.9980 -1.0000 both 1 a
1201 51.9960 -1.0000 both 2 b
1201 51.9940 -1.0000 both 3 c
1201 51.9920 -1.0000 both 4 d
1202 0 1 twoway taxiway_E A
1202 1 2 twoway taxiway_E A
1202 2 3 twoway taxiway_E B
1202 3 4 twoway taxiway_E C
1300 51.9980 -1.0005 0.0 gate heavy|jets Gate 12
1301 C airline
1300 51.9960 -1.0005 0.0 gate heavy|jets B12
1301 C airline
1300 51.9940 -1.0005 0.0 tie_down jets|props FBO
1300 51.9920 -1.0005 0.0 tie_down jets|props Signature Ramp 1
1300 51.9960 -0.9995 0.0 tie_down props GA 3
1301 A general_aviation
1300 51.9980 -0.9995 0.0 misc heavy Cargo 3
1301 D cargo""".splitlines()


def landed(tmp_path, monkeypatch, rows=FIELD, kind="C25A"):
    _, engine, ground = ground_world(tmp_path)
    network = parse_taxi(rows)
    monkeypatch.setattr(engine, "network", lambda airport: network)
    engine.flight.has_been_airborne, engine.flight.phase = True, Phase.LANDED
    return engine, ground, {**taxiing(52.0), "aircraft_type": kind}


@pytest.mark.parametrize(
    "call, said",
    {
        "request taxi to the FBO": "taxi to the F B O via Alfa",
        "request taxi to Signature": "taxi to Signature via Alfa",
        "request taxi to gate bravo twelve": "taxi to stand Bravo one two via Alfa",
        "request taxi to gate twelve": "taxi to stand one two via Alfa",
        "request taxi to general aviation parking": "taxi to general aviation stand three via Alfa",
        "request taxi to the cargo ramp": "taxi to cargo three via Alfa",
    }.items(),
)
def test_ground_sends_the_flight_where_it_asked_to_park(tmp_path, monkeypatch, call, said):
    engine, ground, raw = landed(tmp_path, monkeypatch)
    reply = engine.handle(in_words(Intent("request_taxi"), call), ground, ISSUE, raw)
    assert said in reply.text, reply.text
    # Asked again without the place, it is still the same one.
    assert said in engine.handle(Intent("request_taxi"), ground, ISSUE, raw).text


def test_the_place_is_shown_by_its_name(tmp_path, monkeypatch):
    engine, ground, raw = landed(tmp_path, monkeypatch)
    engine.handle(in_words(Intent("request_taxi"), "request taxi to the FBO"), ground, ISSUE, raw)
    assert engine.flight.stand is not None and stands.shown(engine.flight.stand.name) == "FBO"
    assert stands.shown("Gate B12") == "Stand B12" and stands.shown("Ramp  4") == "Ramp 4"


def test_a_company_the_scenery_does_not_name_is_general_aviations(tmp_path, monkeypatch):
    rows = [row for row in FIELD if "FBO" not in row and "Signature" not in row]
    engine, ground, raw = landed(tmp_path, monkeypatch, rows, "C172")
    reply = engine.handle(in_words(Intent("request_taxi"), "request taxi to Signature"), ground, ISSUE, raw)
    assert "taxi to general aviation stand three" in reply.text


def test_a_place_the_airport_does_not_have_leaves_the_choice_to_ground(tmp_path, monkeypatch):
    for place in ("gate ninety nine", "the swimming pool"):
        engine, ground, raw = landed(tmp_path, monkeypatch)
        reply = engine.handle(in_words(Intent("request_taxi"), f"request taxi to {place}"), ground, ISSUE, raw)
        assert re.search(r"taxi to stand (one two|Bravo one two)\b", reply.text), reply.text


def test_a_place_said_to_the_tower_counts_when_ground_is_called(tmp_path, monkeypatch):
    engine, ground, raw = landed(tmp_path, monkeypatch)
    tower = next(s for khz in range(118000, 137000, 5) if (s := engine.db.station(khz, 51.0, -1.0)) and s.kind == "tower")
    told = engine.handle(in_words(Intent("runway_vacated"), "clear of two seven, going to the FBO"), tower, ISSUE, raw)
    assert "contact" in told.text
    assert "taxi to the F B O" in engine.handle(Intent("request_taxi"), ground, ISSUE, raw).text


def test_the_place_that_takes_the_aircraft_is_preferred_to_a_nearer_one():
    small, large = Parking("FBO 1", 0, 0, "tie_down", {"props"}), Parking("FBO 2", 1, 1, "tie_down", {"heavy"})
    assert stands.wanted("fbo", [small, large]) == [small, large]  # both are what was asked for; the engine sorts them
    assert stands.wanted("fbo", [Parking("12", 0, 0, "gate", {"jets"})]) == []


def test_another_company_comes_before_a_stand_that_is_only_for_light_aircraft():
    other, light = Parking("Tac Air FBO", 0, 0, "tie_down"), Parking("12", 1, 1, "gate", operation="general_aviation")
    assert stands.wanted("signature", [light, other]) == [other] and stands.wanted("signature", [light]) == [light]


def test_a_kind_of_ramp_is_not_any_ramp():
    ramp, cargo = Parking("North Ramp", 0, 0, "tie_down"), Parking("Cargo 3", 1, 1, "misc")
    assert stands.wanted("cargo ramp", [ramp, cargo]) == [cargo] and stands.wanted("cargo ramp", [ramp]) == []
    assert stands.wanted("north ramp", [Parking("South Ramp", 0, 0, "tie_down"), ramp]) == [ramp]
    assert (
        stands.wanted("gate 4", [Parking("Gate 04", 0, 0, "gate")])
        and stands.wanted("gate 4", [Parking("Gate 14", 0, 0, "gate")]) == []
    )
