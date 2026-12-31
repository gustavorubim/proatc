"""An aircraft flies its arrival (STAR) to the end: no controller turns it off before.

From flights to Lulea (E S P A): "ATC won't let me use the STAR. Instead it tells me to change course before I
reach the STAR." Three things about the airport did it, and a great many airports in Europe are the same:

- each arrival is published for one runway, and the flight plan's was for the other one: with no part of it for the
  runway in use, approach took over with headings thirty miles out;
- the arrivals end on final, at the point the I L S begins or at its final approach fix, and were taken for ones that
  lead nowhere;
- an aircraft that had not come to the arrival's first waypoint yet was taken for one that is off it.

The airport here is made up, with arrivals of the same kinds.
"""

import re

import pytest

from proatc import ifr, restrictions
from proatc.atis import Issue
from proatc.centers import CenterIndex, parse_atc
from proatc.engine import Engine
from proatc.flightplan import FlightPlan
from proatc.intents import Intent
from proatc.navdata import AirportDB, bearing, build_index, distance_nm
from proatc.navfix import NavFix
from proatc.procedures import arrival_to_runway, parse_cifp
from proatc.vectors import Position
from proatc.weather import Weather
from tests.test_arrival_star import star
from tests.test_ifr import APT, ATC, CIFP_WEST, ISSUE, at

NM_LON = 1 / 37.76  # a mile east, at 51 north
EAST, WEST = 5.37, 5.33  # the thresholds of 27 and of 09


def leg(sequence: int, kind: str, name: str, fix: str, role: str, feet: int) -> str:
    return (
        f"APPCH:{sequence:03d},{kind},{name}, ,{fix},LF,P,C,E  {role},"
        f" ,   ,CF, , , , , ,      ,    ,    ,    ,    , ,{feet:05d},     ,     , ,   ,    ,   , , , , , ,0,D,S;"
    )


# The way in is from the west: ENTRY, twenty-odd miles before the runway's own pattern begins.
FIXES = {
    "ENTRY": [(50.60, 4.20)], "OTHER": [(51.50, 4.40)],
    "SOUTH": [(50.85, 5.25)], "CORNR": [(50.85, 5.70)], "STAYS": [(51.00, EAST + 13 * NM_LON)],
    "ROUND": [(50.85, 5.62)], "FINAL": [(51.00, EAST + 6.5 * NM_LON)],
    "WIDEW": [(50.85, 4.70)], "STAYW": [(51.00, WEST - 13 * NM_LON)], "FINLW": [(51.00, WEST - 6.5 * NM_LON)],
    "FIELD": [(51.00, 5.35)], "FARIN": [(52.00, 6.50)], "FAREN": [(51.55, 6.00)],
}  # fmt: skip


def one_runway(name: str, runway: str, fixes: list[str], beacons: bool = False) -> list[str]:
    """An arrival published for this runway and no other."""
    rows = star(name, [], {runway: fixes})
    return [row.replace(",6,", ",3,", 1) for row in rows] if beacons else rows


ARRIVALS = [
    # R NAV arrivals, to the point each I L S begins at: thirteen miles out, on final.
    *one_runway("ENTR1S", "27", ["ENTRY", "SOUTH", "CORNR", "STAYS"]),
    *one_runway("ENTR1T", "09", ["ENTRY", "WIDEW", "STAYW"]),
    # The same way in flown on beacons, to the final approach fix: six and a half miles out.
    *one_runway("ENTR2E", "27", ["ENTRY", "SOUTH", "ROUND", "FINAL"], beacons=True),
    *one_runway("ENTR2F", "09", ["ENTRY", "WIDEW", "FINLW"], beacons=True),
    # From another side, for 27 only: nothing from there leads to 09.
    *one_runway("OTHE1S", "27", ["OTHER", "FIELD"]),
    # And one that ends forty miles out, for either runway.
    *star("FARI1S", ["FARIN", "FAREN"], {}),
    *(leg(10, "I", "I27", "STAYS", "I", 3000), leg(20, "I", "I27", "FINAL", "F", 2100)),
    *(leg(30, "I", "I27", "RW27", "M", 350), leg(40, "I", "I27", "ENTRY", " ", 4000)),
    *(leg(10, "I", "I09", "STAYW", "I", 3000), leg(20, "I", "I09", "FINLW", "F", 2100)),
    *(leg(30, "I", "I09", "RW09", "M", 350), leg(40, "I", "I09", "ENTRY", " ", 4000)),
    *(leg(10, "R", "R27", "STAYS", "I", 3000), leg(20, "R", "R27", "FINAL", "F", 2100), leg(30, "R", "R27", "RW27", "M", 350)),
]  # fmt: skip
ARRIVALS = [row.replace(",LF,P,C,E  M", ",LF,P,G,G  M") if ",RW" in row and row.startswith("APPCH") else row for row in ARRIVALS]
WINDS = {"27": ISSUE, "09": Issue("D", Weather(wind_dir_true=90, wind_kt=10, qnh_hpa=1013.2), 12 * 3600)}
TO_RUNWAY = {("ENTR1S", "09"): "ENTR1T", ("ENTR1T", "27"): "ENTR1S", ("ENTR2E", "09"): "ENTR2F", ("ENTR2F", "27"): "ENTR2E"}
FILED = ("ENTR1S", "ENTR1T", "ENTR2E", "ENTR2F")


@pytest.fixture
def lulea(tmp_path):
    """(the airports, an engine) of an airport whose arrivals are for one runway each."""
    apt = tmp_path / "apt.dat"
    apt.write_text("\n".join(APT), encoding="utf-8")
    build_index(apt, tmp_path / "a.sqlite")
    db = AirportDB(tmp_path / "a.sqlite")
    procedures = {"EGXX": parse_cifp(CIFP_WEST), "LFXX": parse_cifp(ARRIVALS)}
    engine = Engine(db, seed=1, procedures=lambda ident: procedures.get(ident, parse_cifp([])),
                    centers=CenterIndex(parse_atc(ATC)), navfix=NavFix(fixes=FIXES))  # fmt: skip
    return db, engine


def file(engine, name: str, first: str, runway: str | None = None, cleared: int = 11000) -> None:
    engine.set_plan(FlightPlan("EGXX", "LFXX", [first, name], 24000, star=name, arrival_runway=runway))
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", cleared


def flown_in(db, engine, issue, start: tuple[float, float], step: float = 0.7) -> list[tuple[float, str, str]]:
    """Checked in with approach at `start` and flown along the arrival the controllers have for the flight, as cleared:
    (miles of it left, the waypoint ahead, what was said) for each thing said, until a heading or the arrival's end."""
    approach, clock = db.station(124300, 51.0, 5.0), [1000.0]
    engine.now = lambda: clock[0]
    (lat, lon), feet, heard, begun = start, 11000.0, [], False
    passed: set[str] = set()
    while True:
        ahead = [fix for fix in engine.flight.star_fixes if fix[0] not in passed] if begun else [("", *FIXES["ENTRY"][0])]
        if not ahead:
            return heard
        name, *target = ahead[0]
        heading = bearing(lat, lon, *target)
        left = sum(distance_nm(*a, *b) for a, b in zip([(lat, lon), *(f[1:] for f in ahead)], [f[1:] for f in ahead]))
        engine.last_raw = raw = at(lat, lon, feet=feet, heading=heading)
        reply = engine.tick(approach, issue, raw) if begun else engine.handle(Intent("check_in"), approach, issue, raw)
        engine.flight.pending, begun = None, True  # read back
        if reply is not None:
            heard.append((left, name, reply.text))
            if "heading" in reply.text:
                return heard
        feet = max(feet - 300 * step, engine.flight.cleared_ft or feet)
        miles = distance_nm(lat, lon, *target)
        if miles <= step:
            passed.add(name)
            lat, lon = target
        else:
            lat, lon = lat + (target[0] - lat) * step / miles, lon + (target[1] - lon) * step / miles
        clock[0] += step / 250 * 3600


# ---- the user's flight, to both runways and with either arrival filed ----------------------------------------------------


@pytest.mark.parametrize("runway", ["27", "09"])
@pytest.mark.parametrize("filed", FILED)
def test_an_arrival_is_flown_to_its_end_whichever_runway_is_in_use(lulea, filed, runway):
    db, engine = lulea
    file(engine, filed, "ENTRY")
    heard = flown_in(db, engine, WINDS[runway], (50.45, 3.95))  # thirteen miles before the arrival's first waypoint
    story = "\n".join(f"{left:4.0f} NM left, to {fix}: {text}" for left, fix, text in heard)
    given = TO_RUNWAY.get((filed, runway), filed)
    assert engine.flight.arrival.runway == runway
    assert engine.flight.star_procedure.name == given, story
    early = [text for left, _, text in heard if "heading" in text and left > ifr.STAR_FLOWN_NM]
    assert not early, story
    # It joins the approach where the arrival ends, and is cleared for it while still on the arrival.
    cleared = [(left, text) for left, _, text in heard if "cleared I L S approach" in text]
    assert cleared and cleared[0][0] > ifr.STAR_FLOWN_NM, story
    assert "proceed direct" not in cleared[0][1] and "route direct" not in cleared[0][1], story
    # Another arrival than the one filed is said, once.
    name = r"cleared E[^,]* one [A-Z]\w+ arrival|cleared E[^,]* two [A-Z]\w+ arrival"
    changes = [text for _, _, text in heard if re.search(name, text)]
    assert len(changes) == (given != filed), story


def test_an_aircraft_on_its_way_to_the_first_waypoint_is_not_turned(lulea):
    # The user's words: "before I reach the STAR". Not on any leg of it, and pointing at where it begins.
    db, engine = lulea
    file(engine, "ENTR1S", "ENTRY")
    approach = db.station(124300, 51.0, 5.0)
    for lat, lon in ((50.80, 4.55), (50.75, 4.45), (50.68, 4.33)):  # within thirty-odd miles of the airport, flying out to it
        raw = engine.last_raw = at(lat, lon, feet=9000, heading=bearing(lat, lon, *FIXES["ENTRY"][0]))
        reply = engine.handle(Intent("check_in"), approach, ISSUE, raw) if not engine.flight.arrival else None
        reply = reply or engine.tick(approach, ISSUE, raw)
        engine.flight.pending = None
        assert reply is None or "heading" not in reply.text, reply.text
    assert engine.flight.arrival.heading is None


def test_past_the_airport_on_the_way_to_the_first_waypoint_an_aircraft_is_not_turned_onto_final(lulea):
    # From the east to an arrival that begins in the west: down the final of runway 27 as it goes, and over the field.
    db, engine = lulea
    file(engine, "ENTR1S", "ENTRY")
    heard = flown_in(db, engine, WINDS["27"], (51.10, EAST + 24 * NM_LON))
    story = "\n".join(f"{left:4.0f} NM left, to {fix}: {text}" for left, fix, text in heard)
    assert not [text for left, _, text in heard if "heading" in text and left > ifr.STAR_FLOWN_NM], story
    # Nor brought down to land, or cleared for the approach, with a hundred miles to fly.
    assert not [text for left, _, text in heard if left > 90 and re.search("descend|cleared", text)], story
    assert any("cleared I L S approach" in text for _, _, text in heard), story


def test_an_aircraft_low_on_final_is_cleared_to_land_whatever_arrival_its_plan_has(lulea):
    # A flight begun ten miles out, say. Its arrival begins on the other side of the airport; nobody sends it there.
    db, engine = lulea
    file(engine, "ENTR1S", "ENTRY")
    approach = db.station(124300, 51.0, 5.0)
    raw = engine.last_raw = at(51.0, EAST + 14 * NM_LON, feet=3000, heading=265)
    said = [engine.handle(Intent("check_in"), approach, ISSUE, raw)]
    engine.flight.pending = None
    said += [engine.tick(approach, ISSUE, raw) for _ in range(2)]
    assert any("cleared I L S approach runway two seven" in reply.text for reply in said if reply), said


def test_an_r_nav_approach_is_joined_from_the_arrival_and_not_direct_past_it(lulea):
    # An R NAV approach is flown direct to its first fix. From the arrival's beginning that cuts all of the arrival off.
    db, engine = lulea
    file(engine, "ENTR1S", "ENTRY")
    engine.flight.requested_approach = "RNAV"
    heard = flown_in(db, engine, ISSUE, (50.45, 3.95))
    story = "\n".join(f"{left:4.0f} NM left, to {fix}: {text}" for left, fix, text in heard)
    assert not [text for left, _, text in heard if left > ifr.STAR_FLOWN_NM and ("heading" in text or " direct " in text)], story


# ---- which arrival leads to a runway -----------------------------------------------------------------------------------


def test_the_arrival_for_a_runway_is_the_one_from_the_same_waypoint_and_of_the_same_kind():
    east = parse_cifp(ARRIVALS)
    for (filed, runway), given in TO_RUNWAY.items():
        assert arrival_to_runway(east, east.stars[filed], runway, ["ENTRY"]).name == given
    for name, runway in (("ENTR1S", "27"), ("ENTR2F", "09"), ("OTHE1S", "27")):
        assert arrival_to_runway(east, east.stars[name], runway, []) is east.stars[name]
    assert arrival_to_runway(east, east.stars["OTHE1S"], "09", ["OTHER"]) is None  # nothing from there leads to it


def test_an_arrival_common_to_all_runways_or_to_both_parallels_leads_to_each():
    found = parse_cifp([*star("COMM1A", ["ENTRY", "FIELD"]), *star("BOTH1A", [], {"27B": ["ENTRY", "FIELD"]})]).stars
    assert found["COMM1A"].leads_to("27") and found["COMM1A"].leads_to("9")
    assert found["BOTH1A"].leads_to("27L") and found["BOTH1A"].leads_to("27R") and not found["BOTH1A"].leads_to("09")


def test_the_centre_gives_the_arrival_for_the_runway_in_use_with_the_descent(lulea):
    # Long before approach has the flight: the pilot has the time to put the other arrival in.
    db, engine = lulea
    file(engine, "ENTR1S", "ENTRY", cleared=24000)
    destination = db.airport("LFXX")
    raw = engine.last_raw = at(50.75, 2.5, feet=24000, heading=100)
    ifr._star_in_use(engine, destination, raw)
    assert engine.flight.star_procedure.name == "ENTR1S"  # nothing is known of the weather there: as filed
    raw.update(WIND_FROM_THE_EAST)
    engine.flight.star_looked_at = None
    ifr._star_in_use(engine, destination, raw)
    assert engine.flight.star_procedure.name == "ENTR1T" and engine.flight.star_fixes[-1][0] == "STAYW"
    said = ifr._announce_star(engine, destination)
    assert re.fullmatch(r", E\w+ one Tango arrival, expect runway zero niner", said), said
    assert ifr._announce_star(engine, destination) == ""
    # Told an arrival, the pilot keeps it: the centre does not look again.
    ifr._star_in_use(engine, destination, raw)
    assert engine.flight.star_procedure.name == "ENTR1T"


WIND_FROM_THE_EAST = {"wx_source": 2, "wx_qnh_pas": 101320.0, "wx_wind_alt_m": [0.0], "wx_wind_kt": [12.0],
                      "wx_wind_dir": [90.0], "wx_visibility_sm": 10.0}  # fmt: skip


# ---- and when an aircraft is taken off it after all ---------------------------------------------------------------------


@pytest.mark.parametrize(("onward", "turned"), [((51.00, 5.35), False), ((51.55, 4.00), False), ((52.30, 6.60), True)])
def test_from_an_arrival_that_ends_far_out_only_an_aircraft_led_away_is_turned_in_at_once(lulea, onward, turned):
    # Washington Dulles: at the end of its arrival, forty miles out and coming nearer, one was turned onto base there.
    db, engine = lulea
    file(engine, "FARI1S", "FARIN")
    approach, (lat, lon) = db.station(124300, 51.0, 5.0), FIXES["FAREN"][0]
    raw = engine.last_raw = at(lat + 0.03, lon + 0.03, feet=11000, heading=bearing(lat + 0.03, lon + 0.03, lat, lon))
    first = engine.handle(Intent("check_in"), approach, ISSUE, raw)
    engine.flight.pending = None
    raw = engine.last_raw = at(lat, lon, feet=11000, heading=bearing(lat, lon, *onward))
    said = [reply.text for reply in (engine.tick(approach, ISSUE, raw), engine.tick(approach, ISSUE, raw)) if reply]
    assert engine.flight.arrival.star_flown and "heading" not in first.text
    assert any("heading" in text for text in said) == turned, said


def test_with_no_arrival_to_the_runway_an_aircraft_is_vectored_as_one_without(lulea):
    db, engine = lulea
    file(engine, "OTHE1S", "OTHER")
    approach = db.station(124300, 51.0, 5.0)
    raw = engine.last_raw = at(51.30, 4.79, feet=9000, heading=130)  # on it, flying to the airport
    first = engine.handle(Intent("check_in"), approach, WINDS["09"], raw)
    assert engine.flight.star_procedure.name == "OTHE1S" and "heading" in first.text


def test_an_arrival_that_can_no_longer_be_joined_is_not_given(lulea):
    # Past the waypoint both begin at, and flying away from what the other one has: headings, not a turn right round.
    db, engine = lulea
    file(engine, "ENTR1S", "ENTRY")
    approach = db.station(124300, 51.0, 5.0)
    raw = engine.last_raw = at(50.85, 5.45, feet=6000, heading=90)
    first = engine.handle(Intent("check_in"), approach, WINDS["09"], raw)
    assert engine.flight.star_procedure.name == "ENTR1S" and "arrival" not in first.text


# ---- the parts it is made of -----------------------------------------------------------------------------------------------


def test_the_approach_chosen_is_the_one_the_arrival_for_the_runway_leads_to(lulea):
    """It is chosen before the arrival is changed to the runway's own: by the one filed, another approach was given."""
    db, engine = lulea
    airport = db.airport("LFXX")
    file(engine, "ENTR1S", "ENTRY")
    assert "STAYS" in ifr.arrival_fixes(engine, airport)
    assert "STAYW" in ifr.arrival_fixes(engine, airport, "09") and "STAYS" not in ifr.arrival_fixes(engine, airport, "09")


@pytest.mark.parametrize(
    ("cross_nm", "side", "heading", "turned_to"),
    [
        (0.2, "left", 0, "right"),  # northbound over the airport, landing west: carried across by the turn itself
        (4.0, "left", 0, "left"),  # with room to turn, it stays on the side it is on
        (0.2, "right", 180, "left"),
        (4.0, "right", 180, "right"),
        (1.0, "right", 90, "right"),  # on the downwind leg's own heading already
    ],
)
def test_the_downwind_side_is_the_one_the_turn_brings_the_aircraft_to(cross_nm, side, heading, turned_to):
    flying = at(51.0, 5.35, feet=5000, heading=heading) | {"groundspeed_ms": 120.0}
    position = Position(1.0, 1.0, cross_nm, side)
    assert ifr._side_turned_to(position, flying, 270.0) == turned_to


def test_an_aircraft_flying_away_beside_final_is_not_turned_straight_back_onto_it():
    arrival = ifr.Arrival("LFXX", "27", "I L S", 3000, 270.0, (51.0, EAST), final_nm=8.0)
    outbound, across = at(51.0, 5.6, feet=4000, heading=90), at(51.0, 5.6, feet=4000, heading=0)
    beside = Position(8.0, 8.0, 0.7, "right")
    assert ifr._no_room_to_turn_back(arrival, beside, outbound)
    assert not ifr._no_room_to_turn_back(arrival, beside, across)  # not flying away: the turn takes no such room
    assert not ifr._no_room_to_turn_back(arrival, Position(14.0, 14.0, 0.7, "right"), outbound)


def test_no_descent_is_given_later_than_the_arrivals_own_altitudes_need(lulea):
    _, engine = lulea
    points = ((50.85, 4.20), (50.85, 4.70), (50.85, 5.70))
    ahead = ifr.ArrivalAhead(90.0, plan=None, points=points)
    miles = distance_nm(*points[0], *points[1])
    engine.flight.constraints = [
        restrictions.Constraint("CORNR", *points[2], "", 5000),
        restrictions.Constraint("WIDEW", *points[1], "", 9000),
    ]
    assert ifr._chart_line_ft(engine, ahead, 0.0) == pytest.approx(9000 + 300 * miles)
    assert ifr._chart_line_ft(engine, ahead, miles) == pytest.approx(9000)
    engine.flight.constraints = []
    assert ifr._chart_line_ft(engine, ahead, 0.0) == float("inf")
