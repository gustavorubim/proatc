"""Many departures from the made-up airports of `charted.py`, from the clearance to the cruise, and what must hold on
every one of them. The arrivals are in `test_charted_flights.py`; a new kind of airport comes into both by itself."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from copy import copy
from dataclasses import replace

import pytest

from .charted import World
from .charted_pilot import ChartedDeparture

HELD_NM = 25  # level below its cruise for longer than this, a flight has been forgotten
PARTS = 4

Rule = Callable[[ChartedDeparture], Iterator[str]]
RULES: dict[str, Rule] = {}


def rule(name: str) -> Callable[[Rule], Rule]:
    def kept(check: Rule) -> Rule:
        RULES[name] = check
        return check

    return kept


@rule("the first level is well above the airport")
def first_level(flight: ChartedDeparture) -> Iterator[str]:
    first = next((said for said in flight.heard if said.level is not None), None)
    if first is None:
        yield "cleared to no level at all"
    elif (first.level or 0) < flight.place.elevation + 2000:
        yield f"{first.level:,.0f} ft from an airport at {flight.place.elevation:,}: {first}"


@rule("a flight on its way up is not sent down")
def upward(flight: ChartedDeparture) -> Iterator[str]:
    for said in flight.heard:
        if said.level is not None and said.held is not None and said.level < said.held:
            yield f"to {said.level:,.0f} ft from {said.held:,.0f}: {said}"


@rule("nobody is left low")
def not_left_low(flight: ChartedDeparture) -> Iterator[str]:
    if flight.place.made_of["centres"] == "ocean":
        return  # without radar a flight asks for its climbs
    level_from = None
    for moment in flight.moments:
        if moment.cleared is None or moment.feet < moment.cleared - 100 or moment.cleared >= flight.cruise:
            level_from = None
            continue
        level_from = moment.flown if level_from is None else level_from
        # Where no centre's airspace lies over the airport, the next climb comes at the edge of the nearest one's.
        if moment.flown - level_from > HELD_NM + (10 if flight.place.made_of["centres"] == "none over it" else 0):
            yield f"level at {moment.feet:,.0f} ft for {moment.flown - level_from:.0f} miles, still below its cruise"
            return


@rule("it is handed on to a centre in time")
def handed_on(flight: ChartedDeparture) -> Iterator[str]:
    """The tower and the departure controller hear it for forty miles or so, and somebody has to have it after them."""
    first = next((said for said in flight.heard if said.kind == "center"), None)
    if flight.flown_nm > 100 and (first is None or first.flown > 80):
        yield f"{first.flown if first else flight.flown_nm:.0f} NM flown before a centre has it"


def faults(flight: ChartedDeparture) -> list[str]:
    found = [(kind, detail) for kind, detail in flight.problems]
    for name, check in RULES.items():
        found += [(name, words) for words in check(flight)]
    return [f"{name}: {words}" for name, words in found]


@pytest.fixture(scope="module")
def world(tmp_path_factory) -> World:
    return World(tmp_path_factory.mktemp("charted"), seed=1)


@pytest.mark.parametrize("part", range(PARTS))
def test_a_departure_is_brought_up_to_its_cruise(world, part):
    wrong = []
    for place in [place for place in world.places if "tower" in place.khz][part::PARTS]:
        flight = ChartedDeparture(world, place)
        flight.run()
        if found := faults(flight):
            wrong.append(f"{place}:\n  " + "\n  ".join(found) + "\n" + "\n".join(flight.said))
    assert not wrong, "\n\n".join(wrong[:3])


@pytest.fixture(scope="module")
def good(world) -> ChartedDeparture:
    flight = ChartedDeparture(
        world,
        next(p for p in world.places if p.sid and p.made_of["controllers"] == "full" and p.made_of["centres"] != "ocean"),
    )
    flight.run()
    assert not faults(flight)
    return flight


# For each rule, what done to a good flight breaks it.
BROKEN: dict[str, Callable[[ChartedDeparture], None]] = {
    "the first level is well above the airport": lambda f: setattr(
        f, "heard", [replace(f.heard[0], expect={"altitude": f.place.elevation + 500})]
    ),
    "a flight on its way up is not sent down": lambda f: f.heard.append(
        replace(f.heard[-1], held=30000.0, expect={"altitude": 9000})
    ),
    "nobody is left low": lambda f: setattr(f, "moments", [replace(m, feet=9000.0, cleared=9000.0) for m in f.moments]),
    "it is handed on to a centre in time": lambda f: setattr(f, "heard", [said for said in f.heard if said.kind != "center"]),
}


@pytest.mark.parametrize("name", RULES)
def test_each_rule_finds_what_breaks_it(good, name):
    """A rule with nothing here that breaks it would go on passing when it no longer finds anything."""
    flight = copy(good)
    for each in ("heard", "moments"):
        setattr(flight, each, list(getattr(good, each)))
    BROKEN[name](flight)
    assert list(RULES[name](flight))
