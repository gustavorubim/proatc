"""One plan for the way in, which the rules read.

The way in was worked out four times over: the miles round the pattern (`vectors.miles_to_run`), the rest of an
arrival that is being flown (`ifr._arrival_ahead`), the miles an arrival adds for the centre's descent
(`ifr._extra_track_nm`) and every way the aircraft may still be taken, for the floors (`ifr._way_in`). Each is now
legs made in `arrivalplan`. These tests hold the legs to what those rules gave before they were.
"""

import itertools

import pytest

from proatc import arrivalplan, flown, ifr
from proatc.navdata import distance_nm
from proatc.vectors import BASE_BEYOND_NM, FINAL_NM, Position, locate, miles_to_run, pattern_miles, place
from tests.test_arrival_star import arrivals, check_in, file, said  # noqa: F401 (arrivals is a fixture)
from tests.test_ifr import at

THRESHOLD, COURSE = (51.0, 5.37), 270.0


def positions():
    """Behind the airport, abeam it, out on the approach side, close to the centreline and far from it."""
    for along, cross, side in itertools.product((-40, -14, 0, 5, 12, 14.06, 20, 33), (0.2, 0.6, 3, 6, 15, 30), ("left", "right")):
        yield Position((along**2 + cross**2) ** 0.5, along, cross, side)


def test_the_patterns_legs_add_up_to_the_miles_to_run():
    for position, final_nm, stage in itertools.product(
        positions(), (7, 10, 18), (None, "descend", "downwind", "base", "intercept")
    ):
        legs = pattern_miles(position, final_nm, stage)
        assert [kind for kind, _ in legs] == (["intercept", "final"] if stage == "intercept" else ["downwind", "base", "final"])
        assert all(miles >= 0 for _, miles in legs)
        assert sum(miles for _, miles in legs) == pytest.approx(miles_to_run(position, final_nm, stage), abs=1e-9)


def test_the_legs_lie_on_the_ground_where_the_miles_say_end_to_end_to_the_runway():
    for position, stage in itertools.product(positions(), (None, "base", "intercept")):
        here = place(THRESHOLD, COURSE, position.along_nm, position.cross_nm, position.side)
        legs = arrivalplan.pattern(here, THRESHOLD, COURSE, 10, stage)
        assert legs[0].start == here and legs[-1].kind == "final" and legs[-1].end == THRESHOLD
        assert all(one.end == other.start for one, other in itertools.pairwise(legs))
        seen = locate(*here, THRESHOLD, COURSE)
        assert sum(leg.miles for leg in legs) == pytest.approx(miles_to_run(seen, 10, stage), abs=1e-9)
        for leg in legs:  # on a flat map of a round earth: to within a hundredth of the leg, or a quarter of a mile
            assert distance_nm(*leg.start, *leg.end) == pytest.approx(leg.miles, rel=0.01, abs=0.25)
    abeam = place(THRESHOLD, COURSE, -14, 6, "left")
    plan = arrivalplan.vectored("27", abeam, THRESHOLD, COURSE, 10, "downwind")
    # Abeam, fourteen miles behind the threshold: out to the base turn, across, and in.
    assert [(leg.kind, round(leg.miles)) for leg in plan.legs] == [("downwind", 28), ("base", 6), ("final", 14)]
    assert plan.to_run_nm == pytest.approx(48.1, abs=0.1) and plan.runway == "27" and plan.stage == "downwind"
    note = plan.note()
    assert note["to_run_nm"] == round(plan.to_run_nm, 1) and [leg[0] for leg in note["legs"]] == ["downwind", "base", "final"]
    turn = place(THRESHOLD, COURSE, 10 + BASE_BEYOND_NM)
    assert note["legs"][1][2:] == [round(turn[0], 4), round(turn[1], 4)]  # the base leg ends on final, where it is joined


def test_approach_keeps_the_plan_of_an_aircraft_it_is_vectoring_and_says_what_it_said(arrivals):  # noqa: F811
    db, engine = arrivals
    engine.flight.has_been_airborne, engine.flight.origin_ident, engine.flight.cleared_ft = True, "EGXX", 5000
    here = at(51.1, 5.0, feet=5000, heading=90)
    approach, first = check_in(db, engine, here)
    arrival = engine.flight.arrival
    assert arrival.stage == "downwind" and arrival.plan is not None and arrival.plan.stage == "downwind"
    position = locate(here["lat"], here["lon"], arrival.threshold, arrival.course_true)
    assert arrival.plan.to_run_nm == pytest.approx(miles_to_run(position, arrival.final_nm, "downwind"), abs=1e-9)
    assert arrival.plan.runway == "27" and arrival.plan.final_nm == arrival.final_nm
    before = arrival.plan
    said(engine, approach, at(51.1, 5.3, feet=3500, heading=90))
    assert arrival.plan is not before and arrival.plan.to_run_nm < before.to_run_nm - 10  # made again at every look


def test_on_its_arrival_the_plan_is_the_rest_of_the_arrival_and_the_turn_onto_final(arrivals):  # noqa: F811
    db, engine = arrivals
    for name, first_fix, here, kinds in (
        # Heading north up the first leg: the corner, the arrival's downwind leg to the base turn, across, and in.
        ("BEND1A", "INBND", at(50.75, 4.82, feet=24000, heading=3), ["arrival", "arrival", "base", "final"]),
        # Coming up from the south-east to a point beside final: along it, onto final there, and in.
        ("JOIN1A", "SOUTH", at(50.70, 5.82, feet=9000, heading=345), ["arrival", "intercept", "final"]),
    ):
        engine.reset()
        file(engine, name, first_fix, cleared=24000)
        check_in(db, engine, here)
        arrival = engine.flight.arrival
        ahead = ifr._arrival_ahead(engine, arrival, db.airport("LFXX"), here)
        assert ahead is not None, name
        plan = arrival.plan
        assert [leg.kind for leg in plan.legs] == kinds, name
        # The plan approach keeps is the one the rule that leaves the aircraft on its arrival goes by.
        assert plan.legs == ahead.plan.legs and ahead.to_run_nm == plan.to_run_nm, name
        assert plan.to_run_nm == pytest.approx(sum(distance_nm(*leg.start, *leg.end) for leg in plan.legs), rel=0.01), name
        assert plan.legs[0].start == (here["lat"], here["lon"]) and plan.legs[-1].end == arrival.threshold
        assert all(one.end == other.start for one, other in itertools.pairwise(plan.legs))


def test_the_sweeps_set_the_plans_miles_beside_the_miles_then_flown():
    # Three plans in a flight that then flew 100 miles to touchdown: 50 miles to run with 52 still to fly, 30 with
    # 30, 12 with 10.
    assert flown.planned([(48.0, 50.0), (70.0, 30.0), (90.0, 12.0)], 100.0) == {"plan_nm": 0.0, "plan_off_nm": 2.0}
    assert flown.planned([], 100.0) == {}
    before = [{"flight": "A-B", "problems": [], "landed": True, "level_s": 100, "ft_30": 7000}]
    now = [{"flight": "A-B", "problems": [], "landed": True, "level_s": 100, "ft_30": 7000, "plan_nm": 0.4}]
    assert "every measure the same: 1 of 1" in flown.against(now, before)  # a measure the earlier sweep had not is not a change
    now[0]["ft_30"] = 7100
    assert "every measure the same: 0 of 1" in flown.against(now, before)


def test_the_centre_counts_the_miles_of_the_arrival_from_the_circle_and_the_pattern_from_its_end(arrivals):  # noqa: F811
    db, engine = arrivals
    airport = db.airport("LFXX")
    centre = (airport.lat, airport.lon)

    def counted(name: str, first: str, runway: str | None):
        engine.reset()
        file(engine, name, first, runway, cleared=24000)
        extra = ifr._extra_track_nm(engine, airport)
        threshold = engine._threshold(airport, runway) if runway else None
        course = next((heading for rw in airport.runways for ident, heading in rw.ends() if ident == runway), None)
        return extra, arrivalplan.counted(engine.flight.star_path, centre, ifr.TRACK_FROM_NM, threshold, course, FINAL_NM)

    # Round the airport on a downwind leg to runway 27: the arrival, then out to the base turn, across, and in.
    extra, (legs, straight) = counted("BEND1A", "INBND", "27")
    kinds = [leg.kind for leg in legs]
    assert set(kinds[:-3]) == {"arrival"} and kinds[-3:] == ["downwind", "base", "final"]
    assert extra == pytest.approx(arrivalplan.miles(legs) - straight, abs=1e-9) and extra > 40
    assert legs[-1].end == engine._threshold(airport, "27")
    assert all(one.end == other.start for one, other in itertools.pairwise(legs))  # one path, end to end
    # An arrival that begins inside the circle is counted from its first point, against that point's distance.
    assert legs[0].start == engine.flight.star_path[0] and straight == pytest.approx(distance_nm(*legs[0].start, *centre))
    # Up to a point beside final: the arrival, onto final there, and in.
    extra, (legs, straight) = counted("JOIN1A", "SOUTH", "27")
    assert [leg.kind for leg in legs][-2:] == ["intercept", "final"] and 5 < extra < 9
    # No runway known: straight to the airport from the arrival's end.
    extra, (legs, straight) = counted("OVER1A", "NORTH", None)
    assert legs[-1].kind == "direct" and legs[-1].end == centre and extra == pytest.approx(0, abs=0.5)

    # From outside the circle the first leg is counted from where it crosses it, and the straight line is the circle's.
    west = [(51.0, 5.35 - 70 / 37.76), (51.0, 5.35 - 17 / 37.76)]  # 70 and 17 miles west of the airport
    legs, straight = arrivalplan.counted(west, centre, 60, None, None, FINAL_NM)
    assert straight == 60 and distance_nm(*legs[0].start, *centre) == pytest.approx(60, abs=0.2)
    assert legs[0].miles == pytest.approx(43, abs=0.5) and legs[0].end == west[1]
    # An arrival that ends outside it: where such a flight will be turned is not known.
    assert arrivalplan.counted(west[:1], centre, 60, None, None, FINAL_NM) is None


def test_the_ways_an_aircraft_may_still_be_taken_are_legs_too():
    def ways(along: float, cross: float, side: str = "left", route=()):
        here = place(THRESHOLD, COURSE, along, cross, side)
        return arrivalplan.ways([*route, here], THRESHOLD, COURSE, 8, 18, 4, 5)

    # Abeam the runway, six miles south of it: a downwind leg out to where the longest final is turned onto, a base
    # leg from anywhere along it, and final in to where the shortest is joined. Its own side only.
    abeam = ways(0, 6)
    kinds = [kind for kind, _, _ in abeam.legs]
    assert kinds[0] == "downwind" and kinds[-1] == "final" and set(kinds[1:-1]) == {"base"} and abeam.sides == ("left",)
    downwind, final = abeam.legs[0], abeam.legs[-1]
    assert downwind[2] == (18 + BASE_BEYOND_NM, pytest.approx(6, abs=0.05)) and final[1:] == (
        (18 + BASE_BEYOND_NM, 0.0),
        (8, 0.0),
    )
    turns = [start[0] for kind, start, _ in abeam.legs if kind == "base"]
    assert turns[0] == 8 + BASE_BEYOND_NM and turns == sorted(turns) and turns[-1] <= 18 + BASE_BEYOND_NM
    # Behind the airport and close to the centreline it may be taken round either side, four miles off.
    behind = ways(-20, 1)
    assert behind.sides == ("left", "right") and behind.legs[0][2] == (18 + BASE_BEYOND_NM, 4)
    # Out on the approach side, beyond every base turn: straight in, slanting in, or to the shortest final. No downwind.
    out = ways(40, 3)
    assert [kind for kind, _, _ in out.legs] == ["intercept", "intercept", "intercept", "final"]
    assert [end for _, _, end in out.legs[:3]] == [
        (pytest.approx(40, abs=0.1), 0.0),
        (pytest.approx(24, abs=0.1), 0.0),
        (8, 0.0),
    ]

    # On the ground: every place lies on a leg, the first is where the aircraft is, and both sides are there.
    places = abeam.positions(2.5)
    assert places[0] == pytest.approx(place(THRESHOLD, COURSE, 0, 6, "left"), abs=1e-3)
    assert all(
        locate(*point, THRESHOLD, COURSE).side == "left" or locate(*point, THRESHOLD, COURSE).cross_nm < 0.5 for point in places
    )
    both = [locate(*point, THRESHOLD, COURSE) for point in behind.positions(2.5)]
    assert {here.side for here in both if here.cross_nm > 1} == {"left", "right"}
    # With an arrival still ahead, the ways begin at its end, and the arrival itself is looked along.
    fix = place(THRESHOLD, COURSE, 30, 20, "right")
    via = arrivalplan.ways([fix, place(THRESHOLD, COURSE, 0, 6, "left")], THRESHOLD, COURSE, 8, 18, 4, 5)
    assert via.legs == abeam.legs and via.positions(2.5)[0] == fix
    assert len(via.positions(2.5)) > len(places) + 10


def test_the_sector_altitude_is_looked_for_along_the_plans_ways(arrivals):  # noqa: F811
    db, engine = arrivals
    here = at(51.1, 5.0, feet=5000, heading=90)
    ways = ifr._way_in(engine, here, THRESHOLD, COURSE)
    assert isinstance(ways, arrivalplan.Ways) and ways.route == ((here["lat"], here["lon"]),)
    shortest = min(row[0] for row in ifr.JOIN_NM)
    assert ways.legs[-1][0] == "final" and ways.legs[-1][2] == (shortest, 0.0)
