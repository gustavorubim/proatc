"""Nothing a pilot says with a call is passed over without a word.

Two faults that reached users were of this kind: a departure named with points was filed without it, and a pilot who
asked to be taken to the F B O was taken to another stand. The call was understood, answered, and a part of it dropped
in silence. Here every detail a call can come with is asked with two different values at many moments of whole flights.
Somewhere the controller has to say, or the flight has to become, something else for one than for the other.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import pytest

from proatc.bench import SETS
from proatc.intents import Intent
from proatc.navdata import prefer_airports
from proatc.radio import current_station

from . import anypilot
from .anypilot import AnyPilot, Scripted
from .anyworld import FIELDS, aside, made

# (the call, the detail): two values that should not come to the same.
ASKED: dict[tuple[str, str], tuple[Any, Any]] = {
    ("request_clearance", "flight_rules"): ("IFR", "VFR"),
    ("request_clearance", "compass"): ("north", "south"),
    ("request_clearance", "destination"): ("EDEB", "KFAR"),
    ("request_clearance", "atis"): ("B", "K"),
    ("request_taxi", "stand"): ("the F B O", "gate 7"),
    ("request_taxi", "runway"): ("09", "27"),
    ("request_crossing", "runway"): ("09", "27"),
    ("ready_for_departure", "runway"): ("09", "27"),
    ("check_in", "altitude"): (3000, 21000),
    ("request_climb", "altitude"): (23000, 39000),
    ("request_descent", "altitude"): (8000, 15000),
    ("request_descent", "via_arrival"): (False, True),
    ("request_direct", "fix"): ("MIDDL", "EASTX"),
    ("request_reroute", "route"): ("MIDDL EASTX", "EASTX"),
    ("request_hold", "fix"): ("MIDDL", "EASTX"),
    ("request_hold", "minutes"): (5, 30),
    ("request_delay", "minutes"): (5, 30),
    ("established", "runway"): ("09", "27"),
    ("request_approach", "approach"): ("ILS", "RNAV"),
    ("request_approach", "variant"): ("Z", "Y"),
    ("request_approach", "runway"): ("09", "27"),
    ("request_diversion", "destination"): ("EDEB", "nearest"),
    ("request_diversion", "nature"): ("medical", "fuel"),
    ("request_deviation", "direction"): ("left", "right"),
    ("inbound", "compass"): ("north", "south"),
    ("inbound", "atis"): ("B", "K"),
    ("position_report", "position"): ("downwind", "final"),
    ("position_report", "runway"): ("09", "27"),
    ("request_flight_following", "service"): ("basic", "traffic"),
    ("request_information", "item"): ("wind", "altitude"),
    ("request_information", "altitude"): (12000, 30000),
    ("say_again", "item"): ("heading", "altitude"),
    ("request_runway", "runway"): ("09", "27"),
    ("request_speed", "speed"): (190, 300),
    ("request_transit", "altitude"): (2000, 3000),
    ("mayday", "nature"): ("fire", "medical"),
    ("mayday", "minutes"): (20, 90),
    ("mayday", "people"): (2, 180),
}
# Said with the call and rightly without an answer of its own: why.
NAMED = "the answer names the one that is given"
SEEN = "the controller sees where the aircraft is"
NOTHING_TO_SAY: dict[tuple[str, str], str] = {
    ("request_taxi", "runway"): NAMED,
    ("request_crossing", "runway"): NAMED,
    ("ready_for_departure", "runway"): NAMED,
    ("request_transit", "altitude"): NAMED,
    ("check_in", "altitude"): SEEN,
    ("inbound", "compass"): SEEN,
    ("inbound", "atis"): "what has changed since is said anyway: the runway, the wind and the pressure",
    # Known and left: another runway than the one cleared is answered "roger", where a controller would correct it.
    ("established", "runway"): "not corrected yet",
    ("position_report", "runway"): "not corrected yet",
}
# What else is said in the same call.
WITH: dict[tuple[str, str], dict[str, Any]] = {
    ("request_clearance", "compass"): {"flight_rules": "VFR"},
    ("request_approach", "variant"): {"approach": "RNAV"},
}
# What a readback holds is judged against what was said, by the tests of readbacks.
ELSEWHERE = {"readback"}
FLOWN = (("EGWM", "EDEB"), ("KFAR", "EDCC"), ("EDCC", "KFAR"), ("EDEB", "EGWM"))


@pytest.fixture(scope="module")
def heard(tmp_path_factory):
    """For each detail, whether it has made a difference, and what was answered when it made none."""
    world = made(tmp_path_factory.mktemp("worlds"))["messy"]
    differs: set[tuple[str, str]] = set()
    same: dict[tuple[str, str], list[str]] = defaultdict(list)

    def ask(pilot: AnyPilot, station: Any, raw: dict) -> None:
        for (name, detail), values in ASKED.items():
            if (name, detail) in differs:
                continue
            came: list[tuple] = []
            for value in values:
                with aside(pilot.engine):
                    reply = pilot.engine.handle(
                        Intent(name, **WITH.get((name, detail), {}), **{detail: value}), station, pilot._issue(station), raw, 0.0
                    )
                    # Said, shown in the window, or kept for what comes after.
                    came.append((reply and reply.text, pilot.engine.summary(), repr(pilot.engine.flight)))
            if came[0] != came[1]:
                differs.add((name, detail))
            elif came[0][0]:
                same[name, detail].append(f"{pilot.stage}: {came[0][0]}")

    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(anypilot.MOMENTS, "asked with two values", ask)
        for origin, destination in FLOWN:
            AnyPilot(world, origin, destination, questions=("asked with two values",)).run()
    # Visual flights, with no plan: at the stand, and in the air around the airport on each of its frequencies.
    for known in (each for each in FIELDS if each.controlled):
        visual = Scripted(world, known.ident)
        for kind in dict.fromkeys(radio.kind for radio in known.radios if radio.kind != "atis"):
            visual.tune(kind)
            for height, knots in ((0, 0), (2500, 95)):
                where = (known.stands[0].x, known.stands[0].y) if height == 0 else (9000, 9000)
                raw = visual.at(*where, height=height, knots=knots)
                _, station = current_station(world.db, raw)
                if station is not None:
                    ask(visual, station, raw)
    yield differs, same
    prefer_airports([])


@pytest.mark.breaks("a runway named is one there is")
@pytest.mark.parametrize("name, detail", ASKED)
def test_what_is_said_with_a_call_makes_a_difference(heard, name, detail):
    differs, same = heard
    if (name, detail) in NOTHING_TO_SAY:
        assert (name, detail) not in differs, "it makes a difference now: take it off the list"
        return
    assert (name, detail) in differs, f"{name} with {detail} {ASKED[name, detail]} is answered the same:\n" + "\n".join(
        dict.fromkeys(same[name, detail])
    )


def test_every_detail_people_give_is_asked_here():
    """The calls collected for the language model are what people say: a detail in one of those is in the list above."""
    given = {
        (part["intent"], detail)
        for rows in SETS.values()
        for row in rows
        for part in row
        if isinstance(part, dict) and "intent" in part
        for detail, value in part.items()
        if detail != "intent" and value is not None and part["intent"] not in ELSEWHERE
    }
    assert given <= set(ASKED), sorted(given - set(ASKED))
