"""One plan for the way in, made beside the rules that work the way in out for themselves.

Nothing a controller says reads the plan yet. These tests hold it to the rules it stands beside, to the last digit
that matters: the miles round the pattern (`vectors.miles_to_run`) and the rest of an arrival that is being flown
(`ifr._arrival_ahead`). When those rules are made to read the plan, nothing may change.
"""

import itertools

import pytest

from proatc import arrivalplan, flown, ifr
from proatc.navdata import distance_nm
from proatc.vectors import BASE_BEYOND_NM, Position, locate, miles_to_run, pattern_miles, place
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
        assert plan.to_run_nm == pytest.approx(ahead.to_run_nm, abs=1e-9), name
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
