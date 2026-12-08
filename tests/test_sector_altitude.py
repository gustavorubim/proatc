"""The minimum sector altitude is the one of the sectors an arrival flies through, not the highest round the airport.

Found flying between real airports: an arrival from the east into Catania was held at 13,300 ft until 25 miles out
and never came down to its approach. That altitude is Etna's, on the sector north of the airport. Over the sea to the
east, where the aircraft was and where final for runway 26 lies, the published sector is 2,400 ft.
"""

from types import SimpleNamespace

import pytest

from proatc import ifr
from proatc.flights import GateToGate
from proatc.intents import Intent
from proatc.navfix import MSA_NAVAID_NEAR_NM, MSA_NEAR_NM, NavFix, _sectors_at, parse_msa_sectors
from proatc.vectors import locate, place
from tests.test_arrival_star import NM_LON, THRESHOLD
from tests.test_flow import NAVFIX, make
from tests.test_ifr import ISSUE, at

CENTRE = (51.0, 5.35)  # Eastfield: its runway runs east to west, and 27 is landed from the east
# As at Catania. The bearings are magnetic and toward the point: an aircraft east of it is on a bearing of 270.
# East, round to the south-east: 2,400 ft. South and west: 5,800. North: the mountain, 13,300.
MOUNTAIN_NORTH = ((230, 2400, 25), (330, 5800, 25), (120, 13300, 25))
ROUND_THE_AIRPORT = {"LFXX": [("1", "LFXX", MOUNTAIN_NORTH)]}


def out(bearing_from: float, miles: float, centre=CENTRE) -> tuple[float, float]:
    """The position on this bearing from a point, so many miles from it."""
    return place(centre, (bearing_from + 180) % 360, miles)


# ---- the data -------------------------------------------------------------------------------------------------------


def test_every_sector_published_for_an_airport_is_read():
    published = parse_msa_sectors([
        " 3   CTF LI LICC M 230 024 25 330 058 25 120 133 25 000 000  0",
        " 1  LICC LI LICC M 180 133 25 000 000  0",
        "10  RW08 LI LICC M 180 133 25 000 000  0",
        "11 LFXX LF LFXX M 000 042 25 000 000 0",  # a sector that starts at north is a sector, not the end of the row
        " 1  TRUE XX TRUE T 180 050 25 000 000  0",  # true bearings: not read
        " 1  NONE XX NONE M 180 050 00 000 000  0",  # no radius: nothing to cover
        "garbage",
        " 1  HALF XX HALF M 180 abc 25 000 000  0",
    ])  # fmt: skip
    assert published == {
        "LICC": [("3", "CTF", MOUNTAIN_NORTH), ("1", "LICC", ((180, 13300, 25),)), ("10", "RW08", ((180, 13300, 25),))],
        "LFXX": [("11", "LFXX", ((0, 4200, 25),))],
    }


def test_a_sector_runs_clockwise_from_its_bearing_to_the_next():
    assert _sectors_at(MOUNTAIN_NORTH, 270, 0) == [2400]
    assert _sectors_at(MOUNTAIN_NORTH, 231, 0) == [2400] and _sectors_at(MOUNTAIN_NORTH, 229, 0) == [13300]
    assert sorted(_sectors_at(MOUNTAIN_NORTH, 230, 0)) == [2400, 13300]  # on the edge itself, both
    assert _sectors_at(MOUNTAIN_NORTH, 0, 0) == [5800] and _sectors_at(MOUNTAIN_NORTH, 119, 0) == [5800]  # through north
    assert _sectors_at(MOUNTAIN_NORTH, 180, 0) == [13300]
    # Near an edge, the sector on its other side counts as well.
    assert sorted(_sectors_at(MOUNTAIN_NORTH, 236, 8)) == [2400, 13300]
    assert _sectors_at(MOUNTAIN_NORTH, 240, 8) == [2400]
    assert sorted(_sectors_at(MOUNTAIN_NORTH, 325, 8)) == [2400, 5800]
    assert sorted(_sectors_at(MOUNTAIN_NORTH, 115, 8)) == [5800, 13300]
    # Near the point itself the bearing means nothing, and one sector all round is the same from anywhere.
    assert sorted(_sectors_at(MOUNTAIN_NORTH, 270, 180)) == [2400, 5800, 13300]
    assert _sectors_at(((180, 7800, 25),), 42, 0) == [7800]
    # Two sectors that meet at north.
    halves = ((0, 3000, 25), (180, 6000, 25))
    assert _sectors_at(halves, 359, 0) == [6000] and _sectors_at(halves, 1, 0) == [3000]
    assert sorted(_sectors_at(halves, 358, 5)) == [3000, 6000]


def test_the_sector_altitude_is_the_one_where_the_aircraft_is():
    navfix = NavFix(sectors=ROUND_THE_AIRPORT)

    def at_most(*points, **more):
        return navfix.sector_safe_ft("LFXX", CENTRE, list(points), **more)

    assert at_most(out(90, 20)) == 2400  # east of the airport, over the sea
    assert at_most(out(0, 20)) == 13300  # north of it, the mountain
    assert at_most(out(180, 20)) == 5800 and at_most(out(270, 20)) == 5800
    # Along a way in, the highest of the sectors it passes through.
    assert at_most(out(90, 20), out(120, 15), out(100, 8)) == 2400
    assert at_most(out(90, 20), out(180, 15)) == 5800
    assert at_most(out(90, 20), out(180, 15), out(350, 9)) == 13300
    # Near an edge the sector beyond it counts too: the edge to the north is at a bearing of 050 from the airport. The
    # point the sectors are drawn from is taken at the airport's centre, and may be a mile or two from there.
    assert at_most(out(56, 20)) == 13300 and at_most(out(56, 20), margin=False) == 2400
    assert at_most(out(70, 20)) == 2400 and at_most(out(70, 5)) == 13300  # the same bearing closer in is nearer the edge
    assert at_most(out(90, MSA_NEAR_NM - 0.5)) == 13300  # at the airport, every sector
    assert at_most(out(90, MSA_NEAR_NM - 0.5), margin=False) == 2400
    # The bearings are magnetic. With 20 degrees between magnetic and true, due east is no longer in the low sector.
    assert at_most(out(60, 20), variation=-20) == 13300 and at_most(out(60, 20), variation=20) == 2400
    assert at_most(out(140, 20), variation=20) == 5800

    # Beyond the circle nothing is published, and so for the whole way in: the caller has the highest then.
    assert at_most(out(90, 26)) is None and at_most(out(90, 20), out(90, 26)) is None
    assert at_most() is None
    assert navfix.sector_safe_ft("EGXX", CENTRE, [out(90, 20)]) is None


def test_several_are_published_and_each_holds_on_its_own():
    # One altitude all round on one chart, sectors round a navaid on another: the lower one is as good where it holds.
    navaid = out(250, 1.3)
    navfix = NavFix(
        fixes={"EFD": [navaid, (10.0, 10.0)], "FAR": [out(90, 60)]},
        sectors={"LFXX": [("1", "LFXX", ((180, 7800, 25),)), ("3", "EFD", MOUNTAIN_NORTH), ("3", "FAR", ((180, 900, 25),))]},
    )

    def at_most(*points, **more):
        return navfix.sector_safe_ft("LFXX", CENTRE, list(points), **more)

    assert at_most(out(90, 20)) == 2400 and at_most(out(180, 20)) == 5800
    assert at_most(out(0, 20)) == 7800  # the mountain's 13,300 on one chart, 7,800 all round on the other
    # A navaid is where the data says it is: the margin round an edge of its sectors is narrower. The edge is at 050
    # from the navaid; ten degrees from it at 20 miles is counted in the one sector, as it is not round an airport.
    assert at_most(out(60, 20, navaid)) == 2400
    assert NavFix(sectors=ROUND_THE_AIRPORT).sector_safe_ft("LFXX", CENTRE, [out(60, 20)]) == 13300
    assert at_most(out(53, 20, navaid)) == 7800
    assert at_most(out(90, MSA_NAVAID_NEAR_NM + 0.3, navaid)) in (2400, 7800)  # near the navaid, bearing by bearing
    assert at_most(out(90, MSA_NAVAID_NEAR_NM - 0.3, navaid)) == 7800  # at it, every sector
    # The navaid is 1.3 miles west of the airport's centre: its circle is taken to reach that much further, so that
    # the last mile inside the airport's 25 is not left to the one altitude all round.
    assert at_most(out(90, 24.8)) == 2400
    # A navaid of that name 60 miles away is another one; and one not in the data at all says nothing.
    assert NavFix(sectors={"LFXX": [("3", "FAR", MOUNTAIN_NORTH)]}, fixes=navfix.fixes).sector_safe_ft(
        "LFXX", CENTRE, [out(90, 20)]
    ) is None  # fmt: skip
    assert NavFix(sectors={"LFXX": [("2", "GONE", MOUNTAIN_NORTH)]}).sector_safe_ft("LFXX", CENTRE, [out(90, 20)]) is None


def test_a_position_in_the_runways_frame_is_put_back_on_the_ground():
    for along, cross, side in ((12.0, 0.0, "left"), (20.0, 6.0, "left"), (3.0, 9.0, "right"), (-8.0, 4.0, "right")):
        found = locate(*place(THRESHOLD, 270.0, along, cross, side), THRESHOLD, 270.0)
        assert found.along_nm == pytest.approx(along, abs=0.15) and found.cross_nm == pytest.approx(cross, abs=0.15)
        assert cross == 0 or found.side == side
    # Runway 27 is landed westward: out on final is east of it, and left of final, looking in, is south.
    lat, lon = place(THRESHOLD, 270.0, 10.0, 5.0, "left")
    assert lat == pytest.approx(51.0 - 5 / 60, abs=0.01) and lon == pytest.approx(THRESHOLD[1] + 10 * NM_LON, abs=0.01)


# ---- the engine -----------------------------------------------------------------------------------------------------


def mountain(tmp_path, sectors=ROUND_THE_AIRPORT, feet: int = 14000):
    """Eastfield with a mountain north of it, the highest sector altitude 13,300 ft, and an arrival coming down."""
    navfix = NavFix(fixes=NAVFIX.fixes, msa={"LFXX": 13300}, sectors=sectors, mora={(51, 5): 13300, (50, 5): 13300})
    db, engine, _centers, clock = make(tmp_path, navfix=navfix)
    engine.flight.cleared_ft = feet
    return db, engine, clock


def south_east(feet: float = 14000):
    """On a downwind leg for runway 27 south-east of the airport: twelve miles out, ten south of final."""
    lat, lon = place(THRESHOLD, 270.0, 12.0, 10.0, "left")
    return at(lat, lon, feet=feet, heading=90)


def north(feet: float = 14000):
    """Abeam the runway on a downwind leg, twelve miles north of it."""
    lat, lon = place(THRESHOLD, 270.0, 2.0, 12.0, "right")
    return at(lat, lon, feet=feet, heading=90)


def test_the_altitude_for_an_arrival_is_the_one_along_its_way_in(tmp_path):
    db, engine, _ = mountain(tmp_path)
    airport = db.airport("LFXX")

    def safe(raw):
        return ifr._safe_ft(engine, airport, raw, THRESHOLD, 270.0)

    assert safe(south_east()) == 2400  # in from the east: the sea
    assert safe(north()) == 13300  # round the north side: the mountain
    lat, lon = place(THRESHOLD, 270.0, 2.0, 12.0, "left")
    assert safe(at(lat, lon, feet=14000, heading=90)) == 5800  # a downwind leg south of the airport
    # Behind the runway the aircraft is taken round one side or the other, past whatever is there.
    # It is the mountain's from either side of the centreline there, and the south's alone from well south of it.
    for side in ("right", "left"):
        lat, lon = place(THRESHOLD, 270.0, -20.0, 1.0, side)
        assert safe(at(lat, lon, feet=14000, heading=90)) == 13300
    lat, lon = place(THRESHOLD, 270.0, -18.0, 8.0, "left")
    assert safe(at(lat, lon, feet=14000, heading=90)) == 5800
    # Still 40 miles out: the part of the way in that is inside the circle is what counts.
    lat, lon = place(THRESHOLD, 270.0, 40.0, 3.0, "left")
    assert safe(at(lat, lon, feet=14000, heading=270)) == 2400

    # Without a position, a runway or the sectors, the highest round the airport, as it always was.
    assert ifr._safe_ft(engine, airport) == 13300
    assert ifr._safe_ft(engine, airport, {}, THRESHOLD, 270.0) == 13300
    assert ifr._safe_ft(engine, airport, south_east(), None, None) == 13300
    engine.navfix.sectors = {}
    assert safe(south_east()) == 13300
    # Never above the highest: a sector altitude all round on one chart that the other charts do not reach.
    engine.navfix.sectors = {"LFXX": [("1", "LFXX", ((180, 15000, 25),))]}
    assert safe(south_east()) == 13300
    engine.navfix = None
    assert safe(south_east()) == 0


def test_the_magnetic_variation_is_the_one_the_sim_gives(tmp_path):
    db, engine, _ = mountain(tmp_path)
    raw = south_east()
    assert ifr._variation(raw) == 0
    # Ten degrees east: the low sector lies between true bearings of 060 and 160 from the airport, final well inside.
    raw["heading_true"], raw["heading_mag"] = 300.0, 290.0
    assert ifr._variation(raw) == -10
    assert ifr._safe_ft(engine, db.airport("LFXX"), raw, THRESHOLD, 270.0) == 2400
    # Thirty degrees east: between 080 and 180, and final, due east, runs along the mountain's edge of it.
    raw["heading_mag"] = 270.0
    assert ifr._safe_ft(engine, db.airport("LFXX"), raw, THRESHOLD, 270.0) == 13300
    assert ifr._variation({"lat": 51.0, "lon": 5.0}) == 0  # a position with no heading


def checks_in(tmp_path, raw, sectors=ROUND_THE_AIRPORT) -> str:
    db, engine, _ = mountain(tmp_path, sectors)
    approach = db.station(124300, 51.0, 5.0)
    return engine.handle(Intent("check_in"), approach, ISSUE, raw).text


def test_an_arrival_from_the_low_side_is_not_held_at_the_mountains_altitude(tmp_path):
    for number, sectors in enumerate(({}, {"LFXX": [("1", "LFXX", ((180, 13300, 25),))]})):
        # One altitude all round: 13,300 ft, wherever the aircraft comes from.
        folder = tmp_path / str(number)
        folder.mkdir()
        assert "descend flight level one three three" in checks_in(folder, south_east(), sectors)
    # With the sectors: down to the altitude a downwind leg is flown at, a thousand feet above the approach's.
    said = checks_in(tmp_path, south_east())
    assert "descend altitude three thousand five hundred feet" in said and "one three three" not in said
    # Round the north side it is the mountain's, as before; round the south side, the south's.
    assert "descend flight level one three three" in checks_in(tmp_path, north())
    lat, lon = place(THRESHOLD, 270.0, 2.0, 12.0, "left")
    assert "descend altitude five thousand eight hundred feet" in checks_in(tmp_path, at(lat, lon, feet=7000, heading=90))
    # From 14,000 ft there it comes down by the miles it has to fly, read nine miles on (BLOCK_NM): here that is the
    # south sector's altitude, and no lower.
    assert "descend altitude five thousand eight hundred feet" in checks_in(tmp_path, at(lat, lon, feet=14000, heading=90))


# ---- the flights that check the engine ------------------------------------------------------------------------------


def test_the_check_of_a_cleared_altitude_reads_the_sector_the_aircraft_is_in(tmp_path):
    db, engine, _ = mountain(tmp_path)
    engine.flight.has_been_airborne = True
    airport = db.airport("LFXX")
    problems = []

    def check(position, feet, sectors=ROUND_THE_AIRPORT):
        engine.navfix.sectors = sectors
        problems.clear()
        flight = SimpleNamespace(
            plane=SimpleNamespace(lat=position[0], lon=position[1], feet=14000, on_ground=False), engine=engine,
            destination=airport, origin=db.airport("EGXX"), approach_runway=None, expected_runway=None,
            problem=lambda kind, detail, **more: problems.append((kind, detail)),
        )  # fmt: skip
        GateToGate._check_altitude(flight, feet, "descend")
        return [kind for kind, _ in problems]

    below = ["cleared below the minimum safe altitude"]
    assert check(out(90, 20), 2400) == [] and check(out(90, 20), 2000) == below
    assert check(out(0, 20), 13300) == [] and check(out(0, 20), 5800) == below
    assert check(out(180, 20), 5800) == [] and check(out(180, 20), 2400) == below
    # Read from the position alone: the margin the engine keeps round an edge is not the check's to give away.
    assert check(out(56, 20), 2400) == [] and check(out(44, 20), 2400) == below
    # No sectors in the data: the highest, wherever the aircraft is.
    assert check(out(90, 20), 2400, {}) == below and check(out(90, 20), 13300, {}) == []
