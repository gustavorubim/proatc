"""The date line, and frequencies a civil aircraft cannot tune.

Found by the real-data sweeps: the test flight from Golovin, Alaska (-163) to Anadyr (+177) went 340 degrees
the long way round, east over Canada, Iceland and Russia, while its heading and its distance were the short
way's; a gate-to-gate flight from Alaska to Bering Island flew on past -180 to -194, where no station is, and
was "sent to a frequency nobody answers on"; and Decimomannu's tower sent a departure to "Cagliari Approach
three seven two decimal four two five", a military UHF frequency listed before the VHF one.
"""

import pytest

from proatc import flights
from proatc.centers import CenterIndex, parse_atc
from proatc.engine import Engine
from proatc.flights import _moved, fly
from proatc.navdata import AirportDB, airband, build_index, lon_bands, prefer_airports, wrap_lon
from proatc.procedures import parse_cifp


def centre(name: str, facility: str, freq: str, west: float, east: float) -> list[str]:
    return [
        "CONTROLLER", f"NAME {name}", f"FACILITY_ID {facility}", "ROLE ctr", f"FREQ {freq}", "AIRSPACE_POLYGON_BEGIN 0 60000",
        f"POINT 55.0 {west}", f"POINT 72.0 {west}", f"POINT 72.0 {east}", f"POINT 55.0 {east}",
        "AIRSPACE_POLYGON_END", "CONTROLLER_END", "",
    ]  # fmt: skip


def airport(ident: str, lat: float, lon: float, *freqs: str) -> list[str]:
    return [
        f"1    100 0 0 {ident} Field {ident}",
        f"1302 icao_code {ident}",
        f"100 45.00 1 1 0.25 1 3 0  09 {lat:.4f} {lon - 0.02:.4f} 0 0 3 2 1 0 27 {lat:.4f} {lon + 0.02:.4f} 0 0 3 2 1 0",
        *freqs,
        "",
    ]


@pytest.fixture(scope="module")
def bering(tmp_path_factory):
    """Alaska and Chukotka: a centre each side of the date line, and airports on both sides of it."""
    folder = tmp_path_factory.mktemp("bering")
    rows = ["A", "1200 test", ""]
    rows += airport("PAXA", 64.5, -163.0, "1054 118100 Tower", "1055 119100 Approach")
    rows += airport("UHXA", 64.7, 177.5, "1054 118200 Tower", "1055 119200 Approach")
    rows += airport("PAXE", 60.0, -179.9, "1054 118300 Tower")  # a mile or two east of the line
    # A military field: its UHF frequencies are listed first.
    rows += airport("LIXM", 39.35, 8.97, "1054 232700 Tower", "1054 122100 Tower", "1055 372425 APP", "1055 119275 APP")
    rows += airport("LIXU", 40.0, 9.5, "1054 257800 Tower")  # only a UHF tower
    (folder / "apt.dat").write_text("\n".join(rows), encoding="utf-8")
    build_index(folder / "apt.dat", folder / "bering.sqlite")
    db = AirportDB(folder / "bering.sqlite")
    db.centers = CenterIndex(
        parse_atc(centre("ANCHORAGE", "PAZA", "13300", -180.0, -150.0) + centre("ANADYR", "UHMM", "13400", 160.0, 180.0))
    )
    yield db, {"centers": db.centers, "procedures": lambda ident: parse_cifp([])}
    prefer_airports([])


def test_a_longitude_is_put_back_between_minus_180_and_180():
    assert wrap_lon(-194.0) == pytest.approx(166.0)
    assert wrap_lon(181.0) == pytest.approx(-179.0)
    assert wrap_lon(-163.0) == -163.0 and wrap_lon(177.0) == 177.0
    assert wrap_lon(177.0 - -163.0) == pytest.approx(-20.0)  # Alaska to Anadyr: twenty degrees west, not 340 east
    assert lon_bands(10.0, 2.0) == ((8.0, 12.0), (8.0, 12.0))
    assert lon_bands(179.5, 2.0) == ((177.5, 180.0), (-180.0, -178.5))
    assert lon_bands(-179.5, 2.0) == ((178.5, 180.0), (-180.0, -177.5))


def test_the_test_flight_goes_the_short_way_across_the_date_line(bering, monkeypatch):
    db, shared = bering
    looked_up: list[float] = []
    lookup = flights.current_station

    def watched(db, raw):
        looked_up.append(raw["lon"])
        return lookup(db, raw)

    monkeypatch.setattr(flights, "current_station", watched)
    problems, said = fly(db, shared, "PAXA", "UHXA")
    assert looked_up and all(-180.0 <= lon <= 180.0 for lon in looked_up)
    assert all(lon <= -163.0 or lon >= 177.0 for lon in looked_up)  # over the Bering Sea, never over Canada
    assert problems == []
    assert any("Anadyr Control" in line for line in said)


def test_the_model_aircraft_flies_on_across_the_date_line():
    lat, lon = _moved(60.0, 179.9, 90.0, 10.0)
    assert -180.0 < lon < -179.0 and lat == pytest.approx(60.0)
    lat, lon = _moved(55.0, -179.95, 270.0, 30.0)
    assert 179.0 < lon < 180.0


def test_a_station_across_the_date_line_answers(bering):
    db, _ = bering
    # Two or three miles west of the line, tuned to a tower a mile east of it.
    station = db.station(118300, 60.0, 179.95, 1500.0)
    assert station is not None and station.airport.ident == "PAXE"
    assert [found.ident for _, found in db.nearest(60.0, 179.95)] == ["PAXE"]
    # A position worked out past the line is the same place.
    assert db.station(118300, 60.0, -180.05, 1500.0).airport.ident == "PAXE"


def test_a_centre_is_found_from_a_point_looked_ahead_past_180(bering):
    db, _ = bering
    assert db.centers.at(65.0, 181.0, 36000).name == "ANCHORAGE"  # 179 west
    assert db.centers.at(65.0, -181.0, 36000).name == "ANADYR"  # 179 east
    anadyr = next(found for found in db.centers.centers if found.name == "ANADYR")
    assert anadyr.near(65.0, -179.9, 0.75) and anadyr.near(65.0, 180.1, 0.75)  # just across the line from it
    assert not anadyr.near(65.0, -170.0, 0.75) and not anadyr.near(65.0, 10.0, 0.75)


def test_a_civil_aircraft_is_sent_only_to_vhf_frequencies(bering):
    db, shared = bering
    assert airband(118000) and airband(136975) and airband(136990)
    assert not airband(372425) and not airband(117950) and not airband(137000)
    field = db.airport("LIXM")
    assert db.station_of(field, "approach").khz == 119275
    assert db.station_of(field, "tower").khz == 122100
    assert db.station_of(db.airport("LIXU"), "tower") is None  # nobody a civil radio can call
    engine = Engine(db, seed=1, **shared)
    target = engine._handoff(field, "approach", to_aircraft=True)
    assert target is not None and target[2] == "119.275" and "three seven two" not in target[1]
