"""Each rule of invariants.py finds the fault it is for, and lets the right call through: a rule that finds nothing any
more would go on passing."""

from __future__ import annotations

from types import SimpleNamespace as Some

import pytest

from proatc import phraseology as say
from proatc.engine import Phase, Reply

from . import invariants
from .invariants import RULES, SILENCE, Before, Said

FIELD = Some(ident="EGXX", lat=51.0, lon=0.0, elev_ft=400, runways=[Some(end1="09", end2="27")])
ALOFT = {"on_ground": False, "agl_m": 900.0, "lat": 51.0, "lon": 0.05}
PARKED = {"on_ground": True, "agl_m": 0.0, "groundspeed_ms": 0.0, "lat": 51.0, "lon": 0.0}


def said(text, raw=ALOFT, feet=3000.0, station="Westfield Approach", expect=None, before=None, asked=None, **flight):
    now = {"squawk": "4501", "rules": "IFR", "said_rules": None, "has_been_airborne": False, "plan": None} | flight
    now = {"emergency": False, "arrival": None} | now
    then = {"cleared_ft": 3000, "squawk": now["squawk"], "phase": Phase.PARKED, "going_around": False}
    then |= {"rules": now["rules"], "contacted": set(), "owed": {}} | (before or {})
    engine = Some(flight=Some(**now))
    intent = asked and Some(intent=asked, runway=None)
    return Said(text, expect or {}, engine, Some(callsign=station), raw, Before(**then), intent, feet, [FIELD])


CLIMB, DOWN = "climb and maintain five thousand", "descend and maintain two thousand"
PLAN = Some(origin="EGXX", destination="EGYY")
SQUAWK = say.digits("4501")

CASES = {  # the rule: (what breaks it, what does not)
    "what is said can be said": (
        [said("traffic, one miles"), said("runway None"), said("climb to 5000"), said("a ILS"), said("cleared cleared to land"),
         said("wind (calm")],
        [said("traffic, two one miles"), said("mayday mayday mayday"), said("an I L S approach")],
    ),
    "a station has a place and one role": (
        [said("contact Westfield Tower Approach one one eight decimal one"), said("hello", station="Tower"),
         said("hello", station="Westfield Rgnl Tower")],
        [said("contact Westfield Tower one one eight decimal one")],
    ),
    "a frequency given is one the radio has": (
        [said("", expect={"frequency": 141.2}), said("contact Westfield Tower one zero one decimal one")],
        [said("", expect={"frequency": 121.5})],
    ),
    "what has to be read back was said": (
        [said("roger", expect={"altitude": 5000}), said("turn left", expect={"heading": 90}), said("", expect={"runway": "27"})],
        [said(CLIMB, expect={"altitude": 5000}), said("", expect={"altitude": 5000}, before={"owed": {"altitude": 5000}})],
    ),
    "a runway named is one there is": ([said("cleared to land runway one eight")], [said("cleared to land runway two seven")]),
    "climbs and descents go the right way": (
        [said(CLIMB, feet=9000.0, expect={"altitude": 5000}), said(DOWN, feet=1000.0, expect={"altitude": 2000}),
         said(CLIMB, feet=5000.0, expect={"altitude": 5000})],
        [said(CLIMB, expect={"altitude": 5000}), said(DOWN, expect={"altitude": 2000}),
         said(CLIMB, feet=9000.0, expect={"altitude": 5000}, asked="say_again")],
    ),
    "a level given is above the ground": (
        [said("", expect={"altitude": 600}), said("", expect={"altitude": 61000})], [said("", expect={"altitude": 2000})]
    ),
    "a pilot is not blamed for a level kept": (
        [said("check your altitude", feet=3050.0)], [said("check your altitude", feet=3900.0)]
    ),
    "the cleared level and the squawk change only when said": (
        [said("roger", before={"squawk": "1234"}), said("squawk one two three four")],
        [said(f"squawk {SQUAWK}", before={"squawk": "1234"})],
    ),
    "a clearance fits where the aircraft is": (
        [said("runway two seven, cleared for takeoff"), said("contact Westfield Ground one two one decimal eight"),
         said("cleared to land", raw=PARKED), said("turn left heading zero nine zero", raw=PARKED, expect={"heading": 90})],
        [said("cleared for takeoff", raw=PARKED), said("cleared to land"), said("cleared touch and go, cleared for takeoff")],
    ),
    "no takeoff clearance before the I F R clearance": (
        [said("cleared for takeoff", raw=PARKED, plan=PLAN, squawk=None, rules=None)],
        [said("cleared for takeoff", raw=PARKED, plan=PLAN), said("cleared for takeoff", raw=PARKED, plan=PLAN, rules="VFR")],
    ),
    "a landing clearance stands until the approach is broken off": (
        [said("continue approach", before={"phase": Phase.LANDING_CLEARED})], [said("continue approach")]
    ),
    "a visual flight finds its own way": (
        [said("turn left", rules="VFR", expect={"heading": 90})],
        [said("turn left", rules="VFR", expect={"heading": 90}, asked="request_vectors"), said("turn left", expect={"heading": 90})],
    ),
}  # fmt: skip


def test_every_rule_is_shown_at_work():
    assert set(CASES) == set(RULES)


@pytest.mark.parametrize("name", CASES)
def test_the_rule_finds_its_fault_and_nothing_else(name):
    wrong, right = CASES[name]
    for each in wrong:
        assert list(RULES[name](each)), f"not found: {each.text!r} {each.expect}"
    for each in right:
        assert not list(RULES[name](each)), f"nothing wrong with it: {each.text!r} {each.expect}"


def test_a_silence_with_no_reason_is_found():
    watch, asked = invariants.Watch(), Some(intent="request_taxi")
    then, station = said("").before, Some(callsign="Westfield Tower")
    watch.look(Some(), then, asked, station, ALOFT, Reply("", note="No controller here."))
    watch.look(Some(), then, None, station, ALOFT, Reply(""))  # nobody spoke to it
    assert not watch.broken
    watch.look(Some(), then, asked, station, ALOFT, Reply(""))
    assert [name for name, _ in watch.broken] == [SILENCE]
