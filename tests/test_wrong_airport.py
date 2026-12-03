"""Parked at one airport with the radio left on another's frequency. On a real flight the app then listed the other
airport's frequencies, and its delivery gave the clearance, from a runway eight miles away."""

from types import SimpleNamespace

from proatc import config as config_module
from proatc.atis import AtisBook
from proatc.config import Config
from proatc.engine import Engine
from proatc.intents import Intent
from proatc.navdata import AirportDB, build_index
from proatc.procedures import parse_cifp
from proatc.radio import current_station
from proatc.server import build_state
from proatc.voice_loop import Session
from tests.test_radio_loop import FakeBridge
from tests.test_realism import taxiing

RUNWAY = "100 45.00 1 1 0.25 1 3 0  09 {lat:.4f} {west:.4f} 0 0 3 2 1 0 27 {lat:.4f} {east:.4f} 0 0 3 2 1 0"


def field(ident, name, lat, lon, *frequencies):
    runway = RUNWAY.format(lat=lat, west=lon - 0.02, east=lon + 0.02)
    return [f"1    100 0 0 {ident} {name}", f"1302 icao_code {ident}", runway, *frequencies, ""]


# Away is 8 miles east of Home, Beside half a mile north of it, and Strip, with no controller, 5 miles south.
WORLD = [
    "A", "1200 test", "",
    *field("EGHH", "Home", 51.0, -1.0, "1052 133600 CLNC DEL", "1053 121700 GND", "1054 119500 TWR"),
    *field("EGAA", "Away", 51.0, -0.79, "1052 120600 CLNC DEL", "1053 121900 GND", "1054 118300 TWR", "1055 125300 APP"),
    *field("EGBB", "Beside", 51.01, -1.0, "1053 121600 GND"),
    *field("EGSS", "Strip", 50.91, -1.0, "1051 122800 UNICOM"),
]  # fmt: skip
STAND, RUNWAY_27, IN_STRIP = (50.996, -1.0), (51.0, -0.981), (50.909, -1.0)
CLEARANCE = Intent("request_clearance", flight_rules="IFR", destination="Faraway")
ME = "Golf Alfa Bravo Charlie Delta"


def world(tmp_path):
    (tmp_path / "apt.dat").write_text("\n".join(WORLD), encoding="utf-8")
    build_index(tmp_path / "apt.dat", tmp_path / "apt.sqlite")
    db = AirportDB(tmp_path / "apt.sqlite")
    db.centers = None
    return db, Engine(db, seed=1, procedures=lambda ident: parse_cifp([]))


def call(db, engine, khz, intent, where=STAND, **state):
    raw = {**taxiing(*where), "com1_khz": khz, **state}
    return engine.handle(intent, current_station(db, raw)[1], None, raw)


def test_another_airports_controllers_say_who_to_call(tmp_path):
    db, engine = world(tmp_path)
    sent = call(db, engine, 120600, CLEARANCE)
    assert sent.text == f"{ME}, Away Delivery, you are at Home, contact Home Delivery one three three decimal six"
    assert sent.expect == {"frequency": "133.600"}  # the app offers to tune it
    assert (engine.flight.squawk, engine.flight.runway, engine.flight.origin_ident) == (None, None, None)
    given = call(db, engine, 133600, CLEARANCE)
    assert given.text.startswith(f"{ME}, Home Delivery, cleared to Faraway") and engine.flight.origin_ident == "EGHH"
    engine.flight.pending = None
    for khz, asked, expected in (
        (121900, "request_pushback", "Home Ground one two one decimal seven"),
        (118300, "request_taxi", "Home Ground one two one decimal seven"),
        (118300, "ready_for_departure", "Home Tower one one niner decimal five"),
        (118300, "initial_call", "Home Tower one one niner decimal five"),
        (120600, "other", "Home Delivery one three three decimal six"),  # "we are at Home, not Away"
    ):
        assert call(db, engine, khz, Intent(asked)).text.endswith(f"you are at Home, contact {expected}"), asked
        engine.flight.pending = None
    assert call(db, engine, 118300, Intent("radio_check")).text.endswith("reading you five")


def test_started_on_the_runway_the_tower_is_called_for_the_clearance(tmp_path):
    db, engine = world(tmp_path)
    assert call(db, engine, 120600, CLEARANCE, RUNWAY_27).expect == {"frequency": "119.500"}


def test_who_is_not_sent_away(tmp_path):
    db, engine = world(tmp_path)
    # Two airports side by side: either may be where the aircraft is.
    assert "you are at" not in call(db, engine, 121600, Intent("request_taxi")).text
    engine.flight.pending = None
    # Nobody controls the strip: the neighbour's delivery gives the clearance, as in reality.
    assert "cleared to Faraway" in call(db, engine, 133600, CLEARANCE, IN_STRIP).text
    engine.flight.pending = None
    # In the air the tower being called is the one wanted.
    flying = {"on_ground": 0, "agl_m": 400.0, "elevation_m": 430.0, "groundspeed_ms": 60.0}
    assert "you are at" not in call(db, engine, 118300, Intent("inbound"), **flying).text


def test_the_frequencies_listed_are_those_of_the_airport_the_aircraft_is_at(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    db, engine = world(tmp_path)
    session = Session(Config(), emit=lambda event: None)
    session.db, session.book, session.engine = db, AtisBook(), engine
    session.stt, session.ready = SimpleNamespace(device="cpu"), True

    def listed(**state):
        session.bridge = FakeBridge({**taxiing(*STAND), "zulu_seconds": 45000.0, "com1_khz": 118300, **state})
        return build_state(session, db)

    state = listed()
    assert state["radio"]["station"]["callsign"] == "Away Tower"  # left there by the last flight
    assert state["airport"]["ident"] == "EGHH"
    assert [f["mhz"] for f in state["airport"]["frequencies"]] == ["133.600", "121.700", "119.500"]
    assert listed(com1_khz=125300)["airport"]["ident"] == "EGHH"  # an approach frequency, listed at Away
    assert listed(com1_khz=121600)["airport"]["ident"] == "EGBB"  # side by side: the one that is tuned
    flying = {"on_ground": 0, "agl_m": 400.0, "elevation_m": 430.0, "groundspeed_ms": 60.0}
    assert listed(**flying)["airport"]["ident"] == "EGAA"  # in the air: whoever is being talked to
