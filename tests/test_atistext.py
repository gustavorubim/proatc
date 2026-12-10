"""An airport's real digital ATIS, written out for the window: the Tampa broadcasts of the morning its runways
turned round, and what the window is given of them."""

import time

from proatc import atistext
from proatc.datis import RealAtis
from proatc.engine import Engine
from proatc.procedures import parse_cifp
from tests.test_datis import REAL_WEATHER, TPA
from tests.test_runway_choice import world

TPA_DEP = (
    "TPA DEP INFO Q 1414Z SPECIAL. 25009KT 10SM FEW012 SCT017 BKN046 24/22 A2996 (TWO NINER NINER SIX) RMK AO2 "
    "T02390222. DEPG RY 1R, RY 1L. NOTAMS... TWY E BETWEEN TWY J AND AIRBORN SOUTH. ALL AIRCRAFT ADVISE GROUND CONTROL "
    "PRIOR TO PUSHBACK. ...ADVS YOU HAVE INFO Q."
)


def test_the_weather_is_written_in_words():
    said = atistext.weather("25009KT 10SM FEW012 SCT017 BKN046 24/22 A2996 (TWO NINER NINER SIX) RMK AO2 T02390222")
    assert said == (
        "Wind 250° at 9 kt, visibility 10 miles, few 1,200 ft, scattered 1,700 ft, broken 4,600 ft, "
        "temperature 24°C, dew point 22°C, altimeter 29.96"
    )
    assert atistext.weather("30013G20KT 3SM OVC008CB M02/M04 A3012").startswith("Wind 300° at 13 kt, gusting 20 kt")
    assert atistext.weather("00000KT 10SM CLR") == "Wind calm, visibility 10 miles, sky clear"


def test_the_shorthand_is_written_out_and_runways_letters_and_approaches_are_kept():
    assert atistext.written("ILS APCH RY 1L GPS APCH RY 1R IN USE") == "ILS approach runway 1L GPS approach runway 1R in use"
    assert atistext.written("RY 19R ALS OTS, RY 19L, 01R, 28 PAPI OTS") == (
        "Runway 19R approach lights out of service, runway 19L, 01R, 28 PAPI out of service"
    )
    assert atistext.written("TWY E BETWEEN TWY J AND AIRBORN SOUTH") == "Taxiway E between taxiway J and airborn south"
    assert atistext.written("HAZD WX INFO FOR TPA AREA AVBL FM FSS", "TPA") == (
        "Hazardous weather information for TPA area available from FSS"
    )


def test_each_broadcast_is_set_out_with_its_heading_weather_and_notes():
    arrival = atistext.broadcast({"type": "arr", "code": "D", "time": "1414", "datis": TPA}, now_minutes=14 * 60 + 20)
    assert (arrival["kind"], arrival["letter"], arrival["time"], arrival["special"], arrival["old"]) == (
        "Arrival ATIS", "D", "1414Z", True, False
    )  # fmt: skip
    assert arrival["weather"].startswith("Wind 250° at 9 kt")
    assert arrival["notes"][:2] == [
        "ILS approach runway 1L GPS approach runway 1R in use",
        "Turbojet arrivals expect runway 1L for noise abatement",
    ]
    assert not any("YOU HAVE INFO" in note.upper() or note == "NOTAMs" for note in arrival["notes"])
    assert arrival["text"].startswith("TPA ARR INFO D 1414Z SPECIAL")
    # Without the service's own fields, the heading of the text gives them; four hours on, it is old.
    departure = atistext.broadcast({"type": "dep", "datis": TPA_DEP}, now_minutes=18 * 60 + 30)
    assert (departure["kind"], departure["letter"], departure["time"], departure["old"]) == ("Departure ATIS", "Q", "1414Z", True)
    assert departure["notes"][0] == "Departing runway 1R, runway 1L"
    assert atistext.broadcast({"type": "arr", "datis": ""}) is None


def test_the_window_is_given_the_broadcasts_and_what_the_controllers_take_from_them(tmp_path):
    db, _ = world(tmp_path)
    # Issued now: an ATIS more than three hours old is not used, and this test runs at any hour of the day.
    issued = time.strftime("%H%M", time.gmtime())
    entries = [
        {"type": "arr", "code": "D", "time": issued, "datis": TPA},
        {"type": "dep", "code": "Q", "time": issued, "datis": TPA_DEP},
    ]
    engine = Engine(
        db, seed=1, procedures=lambda ident: parse_cifp([]), real_atis=RealAtis(lambda ident: entries, background=False)
    )
    testville = db.airport("KXXX")
    shown = engine.real_atis_shown(testville, REAL_WEATHER)
    assert [each["kind"] for each in shown["broadcasts"]] == ["Arrival ATIS", "Departure ATIS"]
    assert shown["landing"] == [{"runway": "1L", "approach": "ILS"}, {"runway": "1R", "approach": "RNAV (GPS)"}]
    assert shown["departing"] == ["1R", "1L"] and shown["expected"] == "1L (jets)" and shown["used"]
    # On the sim's own weather it is shown, and said not to be used.
    assert engine.real_atis_shown(testville, {"wx_source": 0})["used"] is False
    # Switched off, or an airport with no digital ATIS: nothing.
    assert Engine(db, seed=1, procedures=lambda ident: parse_cifp([])).real_atis_shown(testville) is None
    assert engine.real_atis_shown(db.airport("KXXX").__class__(**{**testville.__dict__, "ident": "EGLL"})) is None
