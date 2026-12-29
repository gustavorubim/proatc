"""The frequency a flight is sent to a centre on. Reported from 0.62.0 (issue 119): "contact Kansas City Center, one one
eight decimal one two". The sim's data says 11812, which is 118.125 with its last figure left out: 118.120 cannot be
tuned, and 118.125 was the ATIS of an airfield below, because every centre was given the first of its frequencies."""

import pytest

from proatc.centers import CenterIndex, parse_atc
from proatc.engine import Engine
from proatc.intents import Intent
from proatc.navdata import AirportDB, build_index, parse_apt
from proatc.procedures import parse_cifp
from proatc.radio import current_station
from tests.test_ifr import APT, ATC, CIFP_EAST, CIFP_WEST, PLAN, at

EASTLAND = ["FREQ 13210", "FREQ 12860"]


def sky(tmp_path, freqs, airport_rows=()):
    """The two centres of test_ifr, the eastern one with these frequencies, over airports with these rows added to the
    first."""
    apt = list(APT)
    first = next(i for i, line in enumerate(apt) if line.startswith(("1050", "1051", "1052", "1053", "1054")))
    apt[first:first] = airport_rows
    (tmp_path / "apt.dat").write_text("\n".join(apt), encoding="utf-8")
    build_index(tmp_path / "apt.dat", tmp_path / "a.sqlite")
    db = AirportDB(tmp_path / "a.sqlite")
    atc = [line for line in ATC if line != EASTLAND[1]]
    at_row = atc.index(EASTLAND[0])
    atc[at_row : at_row + 1] = freqs
    db.centers = CenterIndex(parse_atc(atc))
    procedures = {"EGXX": parse_cifp(CIFP_WEST), "LFXX": parse_cifp(CIFP_EAST)}
    engine = Engine(db, seed=1, procedures=lambda ident: procedures[ident], centers=db.centers)
    engine.set_plan(PLAN)
    engine.flight.has_been_airborne, engine.flight.origin_ident = True, "EGXX"
    return db, engine


def handed_over(db, engine):
    """What the western centre says just short of the boundary."""
    before, raw = (at(51.0, lon, feet=36000, heading=90, speed=230.0) for lon in (0.5, 2.1))
    west = current_station(db, {**before, "com1_khz": 127500})[1]
    engine.handle(Intent("check_in"), west, None, before)
    engine.flight.cleared_ft, engine.flight.pending = 36000, None
    said = engine.tick(west, None, raw)
    assert said is not None and "contact Eastland" in said.text, said
    return said, raw


@pytest.mark.parametrize(
    "written, khz", [("11812", 118125), ("12997", 129975), ("12752", 127525), ("13205", 132050), ("12750", 127500)]
)
def test_a_frequency_whose_last_figure_is_left_out_is_read_in_full(tmp_path, written, khz):
    db, engine = sky(tmp_path, [f"FREQ {written}"])
    said, raw = handed_over(db, engine)
    assert engine.flight.next_frequency == f"{khz / 1000:.3f}"
    assert khz % 25 == 0, "no radio can be tuned to it"
    # Tuned as it is said, the centre answers.
    assert current_station(db, {**raw, "com1_khz": khz})[1].callsign == "Eastland Control"


def test_an_airports_old_rows_are_read_the_same_way():
    rows = [
        "1 100 1 0 EGZZ Someplace",
        "100 45.00 1 0 0.25 1 2 1 09 51.0 -1.0 0 0 3 0 0 1 27 51.0 -0.97 0 0 3 0 0 1",
        "54 12172 TWR",
    ]
    (airport,) = parse_apt(rows)
    assert [freq.khz for freq in airport.freqs] == [121725]


def test_a_centre_is_not_given_the_frequency_of_an_atis_below(tmp_path):
    db, engine = sky(tmp_path, ["FREQ 11812", "FREQ 12860"], ["1050 118125 AWOS 3"])
    said, raw = handed_over(db, engine)
    assert engine.flight.next_frequency == "128.600", said.text
    assert current_station(db, {**raw, "com1_khz": 128600})[1].callsign == "Eastland Control"


def test_with_no_free_frequency_the_centre_still_answers_on_the_one_it_was_given(tmp_path):
    db, engine = sky(tmp_path, ["FREQ 11812"], ["1050 118125 AWOS 3"])
    _, raw = handed_over(db, engine)
    assert engine.flight.next_frequency == "118.125"
    assert current_station(db, {**raw, "com1_khz": 118125})[1].callsign == "Eastland Control"


def test_a_centre_keeps_the_frequency_it_was_given_on(tmp_path):
    db, _ = sky(tmp_path, ["FREQ 13210", "FREQ 12860"])
    east = db.centers.at(51.0, 4.0, 36000)
    assert db.centers.station_for(east).khz == 132100
    db.centers.expect(128600, east)
    assert db.centers.station_for(east, (51.0, 4.0, 36000.0), db).khz == 128600


def test_the_window_shows_the_frequency_the_controller_gives(tmp_path):
    from proatc.server import _centre

    db, engine = sky(tmp_path, ["FREQ 11812", "FREQ 12860"], ["1050 118125 AWOS 3"])
    raw, state = at(51.0, 2.1, feet=36000, heading=90, speed=230.0), {}
    _centre(state, db, raw, 127500)
    _, _ = handed_over(db, engine)
    assert state["centre"]["mhz"] == engine.flight.next_frequency == "128.600"


def test_every_frequency_of_the_sims_own_centres_can_be_tuned():
    from proatc.centers import ATC_FILES
    from proatc.navdata import APT_RELATIVE, find_apt_dat

    try:
        root = find_apt_dat().parents[len(APT_RELATIVE.parts) - 1]
    except FileNotFoundError:
        pytest.skip("X-Plane is not installed here")
    path = next((root / name for name in ATC_FILES if (root / name).exists()), None)
    if path is None:
        pytest.skip("no atc.dat here")
    channels = {0, 5, 10, 15, 25, 30, 35, 40, 50, 55, 60, 65, 75, 80, 85, 90}  # 25 kHz apart, and the names of 8.33's
    for center in parse_atc(path.read_text(encoding="utf-8", errors="ignore").splitlines()):
        assert not [khz for khz in center.freqs_khz if khz % 100 not in channels], center.name


# The United States' centres, whose real radio sites are known (centresites.py).
KANSAS_CITY = """CONTROLLER
NAME KANSAS CITY
FACILITY_ID KZKC
ROLE ctr
FREQ 11812
FREQ 12430
FREQ 12745
FREQ 13322
FREQ 13505
AIRSPACE_POLYGON_BEGIN 0 60000
POINT 40.0 -102.0
POINT 40.0 -88.2
POINT 36.0 -88.2
POINT 36.0 -102.0
AIRSPACE_POLYGON_END
CONTROLLER_END""".splitlines()


@pytest.mark.parametrize("feet, khz", [(12000, 124300), (34000, 135050), (39000, 133225), (24000, 135050), (0, 124300)])
def test_a_centre_in_the_united_states_is_called_on_the_frequency_used_there(feet, khz):
    # Between COWES and TILMN, south of Mattoon: the site at Effingham, 18 miles away.
    index = CenterIndex(parse_atc(KANSAS_CITY))
    center = index.at(39.4, -88.3, feet)
    station = index.station_for(center, (39.4, -88.3, feet))
    assert (station.callsign, station.khz) == ("Kansas City Center", khz)
    assert index.station_for(center, (38.0, -101.0, feet)).khz != khz, "another part of the country has another one"


def test_a_centre_whose_nearest_site_the_sim_does_not_know_is_called_on_one_it_does():
    index = CenterIndex(parse_atc([line for line in KANSAS_CITY if line not in ("FREQ 13505", "FREQ 13322", "FREQ 12430")]))
    center = index.at(39.4, -88.3, 34000)
    station = index.station_for(center, (39.4, -88.3, 34000))
    assert station.khz in center.freqs_khz and index.on_frequency(station.khz, 39.4, -88.3) is not None


def test_the_table_of_radio_sites_is_one_a_radio_can_be_tuned_to():
    from proatc.centers import _sites

    found = _sites()
    assert len(found) >= 22 and {"KZKC", "KZAU", "KZLA", "KZNY", "PAZA"} <= set(found)
    for facility, rows in found.items():
        for lat, lon, khz, levels in rows:
            assert 118000 <= khz < 137000 and khz % 25 == 0 and levels in ("L", "H", "LH", "U"), (facility, khz, levels)
            assert 13 < lat < 72 and (-180 <= lon < -60 or lon > 140), (facility, lat, lon)
