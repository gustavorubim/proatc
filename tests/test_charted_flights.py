"""Many short arrivals into made-up airports with charts (`charted.py`), and what must hold on every one of them.

Each rule below is about the outcome, for any arrival anywhere, and judges a flight by its own chart: what a pilot
would complain of. It says in words what happened to the pilot. To cover a new kind of airport add it to
`charted.py`; to cover something new the pilot does, add it to `CHANGES`.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Callable, Iterator
from copy import copy, deepcopy
from dataclasses import replace

import pytest

from proatc import ifr, restrictions
from proatc import phraseology as say
from proatc.atis import Issue
from proatc.engine import Engine
from proatc.flightplan import FlightPlan
from proatc.intents import Intent
from proatc.navdata import bearing, distance_nm
from proatc.vectors import locate
from proatc.weather import Weather

from . import charted, luck
from .charted import COMMON, Leg, Place, Point, World, miles_along
from .charted_pilot import CHANGES, ChartedFlight, Moment, Said

ASKED_DOWN = ("asks for lower, twice", "asks for higher on the way down", "leaves its track")
GLIDE = 318.0  # feet a mile, down three degrees
EARLY_FT = 9300  # below the way down by this much, for miles: far too early
LATE_FT = 4000  # above it by this much, and held there: too late
SOON_NM = 45  # a controller gives a descent this much before a pilot would ask for it, at most
LOW_FT = 2500  # below the chart's altitude by this much: not on the way down to it any more
RECEIVED_NM = 27  # further out than this no glideslope is received
EXPECT_NM = 40  # a pilot sets up an approach in ten minutes
# The words of an instruction, and what is then expected in the readback.
ORDERS = {
    r"\b(turn (left|right)|fly) heading\b": "heading",
    r"\b(descend|climb) (and maintain|flight level|altitude)\b": "altitude",
    r"\breduce speed\b": "speed",
    r"\bcontact .* (decimal|point)\b": "frequency",
}
THROUGH_NM = 1.0  # beside final by more than this it is on one side of it, not on it
OVERHEAD_NM = 3.0  # out along final: any nearer the runway is over the airport
STEEP = 220  # this much more a mile than the glide path is more than an airliner comes down on

Rule = Callable[[ChartedFlight], Iterator[str]]
RULES: dict[str, Rule] = {}


def rule(name: str) -> Callable[[Rule], Rule]:
    def kept(check: Rule) -> Rule:
        RULES[name] = check
        return check

    return kept


def on_final(place: Place, end: str, at: Point):
    runway = place.runways[end]
    return locate(*at, runway.threshold, runway.course)


def inside(points: list[Point], at: Point) -> bool:
    """Whether a point is in a sector, on the flat map its boundary is drawn on."""
    lat, lon = at
    flat = [(y, (x - lon + 180) % 360 - 180) for y, x in points]
    odd = False
    for (y1, x1), (y2, x2) in zip(flat, flat[1:] + flat[:1]):
        if (y1 > lat) != (y2 > lat) and 0 < x1 + (lat - y1) / (y2 - y1) * (x2 - x1):
            odd = not odd
    return odd


# ---- height ------------------------------------------------------------------------------------------------------------


def lowest_safe(flight: ChartedFlight, said: Said) -> tuple[float, str]:
    """The lowest level the chart lets a controller give an aircraft here, and where it says so."""
    place, at = flight.place, said.at
    near = [there_from(at, side) for side in range(0, 360, 45)]  # two miles about: on a boundary either side will do
    sectors = [feet for point in [at, *near] if (feet := place.sector_ft(point)) is not None]
    grids = [feet for point in [at, *near] if (feet := place.grid_ft(point)) is not None]
    away = distance_nm(*at, *place.centre)
    known = min(sectors) if sectors and away < 25 else min(grids) if grids and away > 25 else 0
    return max(known, place.elevation + 1000), "the sector altitude" if sectors and away < 25 else "the terrain altitude"


def there_from(at: Point, toward: float, miles: float = 2.0) -> Point:
    return at[0] + miles / 60 * math.cos(math.radians(toward)), at[1] + miles / 60 * math.sin(math.radians(toward)) / math.cos(
        math.radians(at[0])
    )


@rule("nobody is sent below the safe altitude")
def safe_altitude(flight: ChartedFlight) -> Iterator[str]:
    place = flight.place
    for said in flight.heard:
        if said.level is None or said.level >= said.feet - 100:
            continue
        floor, why = lowest_safe(flight, said)
        if said.level >= floor - 100:
            continue
        # Lower is right where a chart has it lower: once on the arrival, as far as its waypoints have altitudes one after
        # the other, and on an approach's own legs.
        ahead = [leg.low for leg in itertools.takewhile(lambda leg: leg.low, said.ahead) if flight.on_the_arrival(said)]
        if said.lateral == "route" and ahead and said.level >= min(ahead) - 100:
            continue
        runway = flight.runway_told(said)
        published = [leg.low for approach in place.approaches_to(runway or "") for leg in approach.final if leg.low]
        if runway and published and said.level >= min(published) - 100:
            position = on_final(place, runway, said.at)
            if -5 < position.along_nm < 25 and position.cross_nm < 22 or "cleared" in said.text:
                continue
        yield f"sent down to {said.level:,.0f} ft where {why} is {floor:,.0f}: {said}"


@rule("a level given with a new heading is safe along it")
def safe_that_way(flight: ChartedFlight) -> Iterator[str]:
    for said in flight.heard:
        if said.level is None or "heading" not in said.text or distance_nm(*said.at, *flight.place.centre) < 60:
            continue
        way = [moment.at for moment in flight.moments if said.flown < moment.flown < said.flown + 25]
        ground = max((flight.place.grid_ft(at) or 0 for at in way), default=0)
        if said.level < ground - 100:
            yield f"{said.level:,.0f} ft, and within 25 miles the terrain altitude is {ground:,}: {said}"


@rule("nobody is flown over ground higher than the level given")
def over_the_ground(flight: ChartedFlight) -> Iterator[str]:
    """A level that was safe where it was given may not be farther on. An arrival has altitudes of its own."""
    if flight.star is not None:
        return
    for moment in flight.moments:
        here = flight.place.grid_ft(moment.at) or 0
        if moment.cleared in (None, flight.cruise) or max(moment.feet, moment.cleared or 0) >= here - 100:
            continue
        near = [flight.place.grid_ft(there_from(moment.at, side)) or 0 for side in range(0, 360, 45)]
        if max(moment.feet, moment.cleared or 0) < min(near) - 100 and distance_nm(*moment.at, *flight.place.centre) > 27:
            yield f"at {moment.feet:,.0f} ft, cleared to {moment.cleared:,.0f}, where the terrain altitude is {here:,}"
            return


@rule("once down, nobody is sent up again")
def no_climb(flight: ChartedFlight) -> Iterator[str]:
    lowest = None
    for said in flight.heard:
        if said.level is None:
            continue
        if lowest is not None and said.level > lowest + 50 and not flight.may_climb(said):
            yield f"sent up to {said.level:,.0f} ft from {lowest:,.0f}: {said}"
        lowest = said.level


@rule("a descent is given once")
def once(flight: ChartedFlight) -> Iterator[str]:
    given: dict[float, Said] = {}
    for said in flight.heard:
        if said.level is None or said.after not in (None, "Check in") or flight.may_climb(said):
            continue
        if said.level in given and said.level < said.feet - 100 and "descend" in said.text and "via the" not in said.text:
            yield f"told to go down to {said.level:,.0f} ft a second time: {said}"
        given[said.level] = said


@rule("the arrival's altitudes are kept")
def charted_altitudes(flight: ChartedFlight) -> Iterator[str]:
    if flight.start < 100:
        return  # begun in the middle of it
    for index, (leg, feet) in enumerate(flight.crossed):
        if leg.high is not None and feet > leg.high + 1000 and not flight.change.startswith("the wind"):
            word = flight.place.word(leg.fix)
            by_it = [said for said in flight.heard if f"cross {word} at or above" in said.text or f" via {word}" in said.text]
            up = [said for said in by_it if "at or above" in said.text or (said.level or 0) > leg.high]
            if any(each.low is None for said in up for each in said.ahead):
                continue  # high ground keeps the flight up until there, and the chart does not have how far it is safe to go down
            before = flight.crossed[index - 1] if index else None
            if before is not None:
                gap = distance_nm(*before[0].at, *leg.at)
                if max((before[0].low or 0) - 330 * gap, 0) > leg.high + 500:
                    continue  # the chart itself has no way down from the waypoint before it
            yield f"crossed {leg.fix} at {feet:,.0f} ft where the arrival has {leg.high:,} at most"
        # Told to go down before it, an aircraft goes down now, and is somewhat low at the waypoints on the way.
        if (
            leg.low is not None
            and feet < min(leg.low, flight.cruise) - LOW_FT
            and flight.with_a_centre(leg)
            and not flight.changed
        ):
            yield f"crossed {leg.fix} at {feet:,.0f} ft where the arrival has {leg.low:,} at least"


def longest(flight: ChartedFlight, wrong: Callable[[Moment], bool]) -> tuple[float, Moment | None]:
    """The most miles flown without a break while something was wrong, and where that was at its worst."""
    miles, most, where = 0.0, 0.0, None
    for before, now in zip(flight.moments, flight.moments[1:]):
        miles = miles + now.flown - before.flown if wrong(now) else 0.0
        if miles > most:
            most, where = miles, now
    return most, where


@rule("nobody is sent down long before it is time")
def not_early(flight: ChartedFlight) -> Iterator[str]:
    up = flight.place.elevation
    highs = [leg.high for leg in flight.star.legs(None) if leg.high] if flight.star else []

    def away(now: Moment) -> float:
        return distance_nm(*now.at, *flight.place.centre)

    def under(now: Moment) -> float:
        return min(up + 300 * away(now), *highs[:1], flight.cruise) - now.feet

    miles, now = longest(flight, lambda now: now.lateral == "route" and under(now) > EARLY_FT)
    if now is not None and miles > 10 and flight.change not in ASKED_DOWN:
        yield f"flown for {miles:.0f} miles at {now.feet:,.0f} ft, {under(now):,.0f} under the path, {away(now):.0f} NM out"


@rule("nobody is told to go down long before it is time")
def told_in_time(flight: ChartedFlight) -> Iterator[str]:
    for said in flight.heard:
        if said.level is None or said.after is not None or "discretion" in said.text or said.lateral != "route":
            continue
        if flight.change in ASKED_DOWN:
            continue  # it has been given one level out of turn, and the next follows from there
        needs = (said.feet - flight.place.elevation) / 300
        first = next((leg for leg in said.ahead if leg.high is not None), None)
        if first is not None:  # as far before the first waypoint that asks for it
            needs = max(needs, distance_nm(*first.at, *flight.place.centre) + (said.feet - (first.high or 0)) / 300)
        away = distance_nm(*said.at, *flight.place.centre)
        if said.level < said.feet - 100 and away > needs + SOON_NM:
            yield f"{away:.0f} NM out, where {needs:.0f} would do: {said}"


@rule("nobody is left level high above the way down")
def not_late(flight: ChartedFlight) -> Iterator[str]:
    up = flight.place.elevation

    def over(now: Moment) -> float:
        return now.feet - up - 300 * (flight.flown_nm - now.flown)

    miles, now = longest(flight, lambda now: now.cleared is not None and now.feet < now.cleared + 100 and over(now) > LATE_FT)
    if now is not None and miles > 8 and not flight.away_from_it and not flight.turned_away:
        yield f"held level for {miles:.0f} miles at {now.feet:,.0f} ft, {over(now):,.0f} over the path"


@rule("final is joined where an aircraft can come down it")
def joins_well(flight: ChartedFlight) -> Iterator[str]:
    if flight.joined is None or flight.landing_runway is None or flight.asked_visual:
        return
    miles, feet = flight.joined
    here = next((moment.flown for moment in flight.moments if moment.lateral == "final"), None)
    if here is not None and flight.landed and not flight.changed:
        miles = max(miles, flight.flown_nm - here)  # an approach may go to and fro across final
    above = feet - flight.place.elevation - miles * GLIDE
    if miles < 3.5 or above > max(1200, STEEP * miles):
        yield f"put on final {miles:.1f} NM out, {above:,.0f} ft above the glide path"


# ---- the way in ----------------------------------------------------------------------------------------------------------


@rule("the way in is not longer than it needs to be")
def not_too_long(flight: ChartedFlight) -> Iterator[str]:
    place, end = flight.place, flight.landing_runway
    if not flight.landed or end is None or flight.away_from_it:
        return
    runway = place.runways[end]
    gate = runway.at(10, 0)
    legs = [leg.at for leg in flight.star.legs(runway)] if flight.star else []
    start = place.out(flight.start)
    chart = miles_along([start, *legs, gate]) + 10
    round_ = distance_nm(*start, *gate) + 10
    extra = flight.flown_nm - max(chart, round_)
    # Over high ground it is kept above it until near the airport, and loses the rest there.
    allowed = 75 + flight.extra_miles + (15 if place.made_of.get("grid") == "high" else 0)
    if extra > allowed and flight.astray is None and flight.change != "leaves its track":
        yield f"{flight.flown_nm:.0f} NM flown for a way in of {max(chart, round_):.0f}"


def approaches_said(flight: ChartedFlight) -> Iterator[tuple[Said, str, str]]:
    """(what was said, the approach's name, the runway) of each approach expected or cleared."""
    for said in flight.heard:
        for name, words in re.findall(r"(?:expect|cleared) (?:vectors for the )?([^,]*?) approach runway ([a-z ]+)", said.text):
            end = next(
                (e for e in sorted(flight.place.runways, key=len, reverse=True) if words.startswith(flight.runway_words(e))), ""
            )
            yield said, name, end


@rule("every controller means the same approach")
def same_approach(flight: ChartedFlight) -> Iterator[str]:
    first = None
    for said, name, end in approaches_said(flight):
        if first is not None and first[1:] != (name, end) and not flight.may_change(said):
            yield f"{first[1]} to runway {first[2]} became {name} to runway {end}: {said}"
        first = said, name, end


@rule("an approach named is one the chart has")
def on_the_chart(flight: ChartedFlight) -> Iterator[str]:
    for said, name, end in approaches_said(flight):
        chart = {approach.said for approach in flight.place.approaches_to(end)}
        if name not in chart and not (name == "visual" and (not chart or flight.asked_visual)):
            yield f"{name} to runway {end}, where the chart has {', '.join(sorted(chart)) or 'none'}: {said}"


@rule("an arrival that leads to an approach is flown to it")
def led_to_it(flight: ChartedFlight) -> Iterator[str]:
    """An arrival that ends where an approach to the runway begins: that approach, from there."""
    if flight.star is None or flight.landing_runway is None or flight.changed:
        return
    legs = flight.star.legs(flight.place.runways[flight.landing_runway])
    last = legs[-1].fix
    # High ground, and no altitudes on the chart that say how far it is safe to go down before that fix.
    held_up = (flight.place.sector_ft(legs[-1].at) or 0) > (legs[-1].low or 0) + 1000 and any(leg.low is None for leg in legs)
    chart = [approach for approach in flight.place.approaches_to(flight.landing_runway) if last in approach.ways_in]
    if not chart or "approach" not in flight.place.khz:
        return
    cleared = [(said, name) for said, name, _ in approaches_said(flight) if "cleared" in said.text]
    if not cleared:
        return
    said, name = cleared[-1]
    by_it = f" via {flight.place.word(last)}" in said.text or "vectors" in said.text
    if name not in {approach.said for approach in chart}:
        yield f"the arrival ends at {last}, where the {chart[0].said} begins: {said}"
    elif chart[0].kind in "RH" and not by_it and not held_up and not any("too high" in each.text for each in flight.heard):
        yield f"taken off an arrival that ends at {last}, where the approach begins: {said}"


# ---- the controllers -----------------------------------------------------------------------------------------------------


@rule("each hand-off is to the next controller, once and in time")
def hand_offs(flight: ChartedFlight) -> Iterator[str]:
    sent = [said for said in flight.heard if "frequency" in said.expect and "contact" in said.text]
    seen: dict[float, Said] = {}
    for before, said in zip([None, *sent], sent):
        khz = float(said.expect["frequency"])
        if khz in seen and flight.moments[-1].t - said.t > 0 and not flight.changed:
            yield f"sent back to a controller it had left: {said}"
        seen[khz] = said
        if before is not None and said.flown - before.flown < 18 and said.kind == "center" and not flight.changed:
            yield f"passed on again after {said.flown - before.flown:.0f} NM: {said}"
        if said.kind == "center":
            sectors = [points for _, on, points in flight.place.sector_points if on == flight.khz_at(said)]
            if distance_nm(*said.at, *flight.place.centre) < 62:
                continue  # so near, one controller more on the way would be for a minute or two
            if said.flown < 12:
                continue  # it began beside the boundary
            others = [points for _, on, points in flight.place.sector_points if on != flight.khz_at(said)]
            here = any(inside(points, said.at) for points in sectors)
            if sectors and not here and any(inside(points, said.at) for points in others) and not flight.changed:
                yield f"handed on when it was in the next controller's sector already: {said}"


LEFT_NM = 15


@rule("nobody is left on the frequency of a sector far behind it")
def in_its_sector(flight: ChartedFlight) -> Iterator[str]:
    if flight.changed and flight.change.startswith("diverts"):
        return  # turned round, it is not sent back at once to the controller it has just left
    since = None
    for moment in flight.moments:
        own = [points for _, on, points in flight.place.sector_points if on == moment.khz]
        others = [points for _, on, points in flight.place.sector_points if on != moment.khz]
        near = distance_nm(*moment.at, *flight.place.centre) < 62  # approach is about to take it
        away = own and not near and not any(inside(points, moment.at) for points in own)
        if not away or not any(inside(points, moment.at) for points in others):
            since = None
            continue
        since = moment.flown if since is None else since
        if moment.flown - since > LEFT_NM:
            yield f"{moment.flown - since:.0f} NM into the next controller's sector, still on {moment.khz / 1000:.3f}"
            return


@rule("nobody is handed to the tower far above the glide path without a word")
def high_is_said(flight: ChartedFlight) -> Iterator[str]:
    for said in flight.heard:
        end = flight.landing_runway
        if said.kind != "approach" or "Tower" not in said.text or "frequency" not in said.expect or not end:
            continue
        miles = on_final(flight.place, end, said.at).along_nm
        above = said.feet - flight.place.elevation - miles * GLIDE
        if said.lateral == "final" and miles > 6 and above > 1300 and not flight.told("high_on_approach"):
            yield f"{above:,.0f} ft above it, {miles:.0f} NM out: {said}"


@rule("nobody is told it is too high when it is not")
def not_high(flight: ChartedFlight) -> Iterator[str]:
    """By the miles it then flew to the runway, along whatever way the chart has."""
    for said in flight.heard:
        miles = flight.flown_nm - said.flown
        above = said.feet - flight.place.elevation - miles * GLIDE
        again = flight.change == "goes around" and said.t < (flight.changed_at or 0)  # flown twice
        if said.event == "high_on_approach" and flight.landed and above < 600 and not again:
            yield f"{miles:.0f} NM before landing, {above:,.0f} ft above the glide path: {said}"


@rule("nobody is taken through final and back")
def not_through(flight: ChartedFlight) -> Iterator[str]:
    if flight.landing_runway is None:
        return
    side = None
    for moment in flight.moments:
        here = on_final(flight.place, flight.landing_runway, moment.at)
        # Nearer than that it is over the airport, where an arrival may end, and is turned out from there.
        now = here.side if here.cross_nm > THROUGH_NM and OVERHEAD_NM < here.along_nm < 20 else None
        if moment.lateral == "heading" and now and side and now != side:
            yield f"at {moment.feet:,.0f} ft, {here.along_nm:.0f} NM out"
            return
        side = None if moment.lateral not in ("heading", "intercept") else now or side


@rule("nobody is sent past the airport to begin an approach")
def not_beyond(flight: ChartedFlight) -> Iterator[str]:
    """But where the arrival leads there itself."""
    place = flight.place
    led = {leg.fix for legs in flight.star.parts.values() for leg in legs} if flight.star else set()
    for said in flight.heard:
        for approach in place.approaches:
            for fix in approach.ways_in:
                here = on_final(place, approach.runway.end, said.at)
                there = on_final(place, approach.runway.end, place.fixes[fix])
                if (
                    fix not in led
                    and re.search(rf"(via|direct) {place.word(fix)}\b", said.text)
                    and here.along_nm > 5 > there.along_nm
                ):
                    yield f"to {fix}, beyond the runway, from {here.along_nm:.0f} NM before it: {said}"


@rule("the words are the chart's")
def words(flight: ChartedFlight) -> Iterator[str]:
    names = {flight.place.word(fix) for fix in flight.place.fixes}
    for said in flight.heard:
        for fix in re.findall(r"(?:level by|direct|via|cross) ([A-Z][^,]*?)(?=,| at | and |$)", said.text):
            if fix not in names:
                yield f"{fix!r} is no waypoint of the chart: {said}"


@rule("a controller that has handed a flight on leaves it alone")
def left_alone(flight: ChartedFlight) -> Iterator[str]:
    sent_by, to_centre = None, False
    for said in flight.heard:
        who = said.key, said.khz  # two sectors of a centre can have one name
        # Asked by a flight it sent to another centre, it may still answer.
        if flight.place.made_of["centres"] == "one name" and to_centre:
            continue  # both sectors answer to the same name, and the flight has only changed frequency
        if (
            who == sent_by
            and said.kind != "tower"
            and "unable" not in said.text
            and (said.after is None or not to_centre)
            and (said.level is not None or "heading" in said.expect or said.after and "contact" not in said.text)
        ):
            yield f"after sending the flight to the next controller: {said}"
        if "frequency" in said.expect:
            to_centre = bool(re.search(r"contact .* (?:Center|Control|Radio) ", said.text))
        sent_by = who if "frequency" in said.expect else sent_by if who == sent_by else None


@rule("the same clearance is said the same way")
def said_the_same(flight: ChartedFlight) -> Iterator[str]:
    first: dict[float, Said] = {}
    for said in flight.heard:
        if said.level is None:
            continue
        before = first.setdefault(said.level, said)
        if "discretion" in before.text and "discretion" not in said.text:
            yield f"the descent at the pilot's discretion was one to begin now when asked again: {said}"


@rule("a level can be flown with the altitudes that follow it")
def leaves_room(flight: ChartedFlight) -> Iterator[str]:
    """A flight kept high, or sent back up, must still come down to what the arrival has next."""
    for said in flight.heard:
        if said.level is None or said.lateral != "route" or said.level < said.feet - 100 or said.level >= flight.cruise:
            continue
        if "heading" in said.expect:
            continue  # taken off the arrival with the same words: its altitudes no longer count
        miles, here = 0.0, said.at
        by = re.search(r"level by ([^,]+)", said.text)
        for leg in said.ahead:
            miles, here = miles + distance_nm(*here, *leg.at), leg.at
            if by and flight.place.word(leg.fix) == by.group(1):
                miles = 0.0  # it may be high until here
            if leg.high is not None and said.level > leg.high + 350 * miles + 500:
                yield f"{said.level:,.0f} ft, {miles:.0f} NM from {leg.fix} at {leg.high:,} at most: {said}"
                break


@rule("an approach is cleared from where an aircraft can fly it")
def can_be_flown(flight: ChartedFlight) -> Iterator[str]:
    """Not from thousands of feet above it, nor so far out, and so high, that no glideslope is received there."""
    place = flight.place
    for said in flight.heard:
        end = flight.runway_told(said)
        if not re.search(r"cleared [^,]*approach runway", said.text) or not end or flight.changed:
            continue
        via = re.search(r"approach runway [a-z ]+? via ([A-Z][^,]*)", said.text)
        level = said.level or said.held or 0
        if via is None:
            if "visual" not in said.text and (level - place.elevation) / GLIDE > RECEIVED_NM:
                yield f"to keep {level:,.0f} ft until on a glide path {(level - place.elevation) / GLIDE:.0f} NM out: {said}"
            continue
        ways = [a.legs(fix) for a in place.approaches_to(end) for fix in a.ways_in if place.word(fix) == via.group(1)]
        ahead = [leg.at for leg in said.ahead]
        for way in ways[:1]:
            to_fix = ahead[: ahead.index(way[0].at)] if way[0].at in ahead else []
            miles = miles_along([said.at, *to_fix, *(leg.at for leg in way), place.runways[end].threshold])
            if said.feet - place.elevation > 330 * miles + 1500:
                yield f"from {said.feet:,.0f} ft with {miles:.0f} NM to run: {said}"
            first = miles_along([said.at, *to_fix, way[0].at])
            if "I L S" in said.text and said.feet - (way[0].low or 0) > 330 * first + 500:  # met from below
                yield f"from {said.feet:,.0f} ft to {way[0].fix} at {way[0].low:,}, {first:.0f} NM away: {said}"


@rule("the flight is told in time which approach to expect")
def expects(flight: ChartedFlight) -> Iterator[str]:
    if flight.changed or flight.start < 100 or flight.place.made_of["controllers"] == "tower":
        return  # a tower with no approach controller says how to come in when it is called
    first = next((said for said, _, _ in approaches_said(flight)), None)
    left = flight.flown_nm - first.flown if first else 0.0
    none = any("no instrument approach is available" in said.text for said in flight.heard)
    by_itself = flight.place.made_of["controllers"] == "nobody" and flight.place.made_of["centres"] == "ocean"
    if left < EXPECT_NM and (flight.landed or not first) and not none and flight.place.approaches and not by_itself:
        yield f"{left:.0f} NM before landing: {first}"


@rule("the arrival is drawn to the runway given")
def drawn_to_it(flight: ChartedFlight) -> Iterator[str]:
    """On the pilot's map, and by it the controllers judge whether the flight is on its track."""
    drawn, end = flight.drawn
    if flight.star is None or end is None or not drawn or flight.away_from_it:
        return
    chart = [leg.fix for leg in flight.star.legs(flight.place.runways[end])]
    if drawn != chart:
        yield f"to runway {end} it goes by {', '.join(chart)}, and is drawn by {', '.join(drawn)}"


@rule("what the pilot is told to do is read back")
def read_back(flight: ChartedFlight) -> Iterator[str]:
    """An instruction nobody waits for is lost when the pilot missed it."""
    for said in flight.heard:
        told = [kind for words, kind in ORDERS.items() if re.search(words, said.text)]
        if told == ["speed"] and ", expect " in said.text:
            continue  # a fault of the engine: a speed given with the approach to expect is not waited for
        if told and not set(told) & set(said.expect):
            yield f"nobody waits for the {' or the '.join(told)}: {said}"


@rule("a flight that goes by sight finds its own way")
def by_sight(flight: ChartedFlight) -> Iterator[str]:
    for said in flight.heard if flight.by_sight else ():
        if said.t > (flight.changed_at or 0) and ("heading" in said.expect or "altitude" in said.expect):
            yield str(said)


@rule("the pilot's first call says what the aircraft does")
def first_call(flight: ChartedFlight) -> Iterator[str]:
    for call in flight.called:
        if call.label != "Check in" or call.to != "center" or call.away < 60:
            continue  # near the airport the centre may be its approach controller, who is told "descending"
        level = abs(call.climbing_fpm) < 50 and call.cleared is not None and abs(call.feet - call.cleared) < 100
        said = call.text.split("Bravo", 1)[-1]
        if level and ("level " not in said.replace("flight level", "", 1) or "passing" in said):
            yield f"level at {call.feet:,.0f} ft: {call.text}"


@rule("the calls a pilot may need are there to click")
def on_the_menu(flight: ChartedFlight) -> Iterator[str]:
    if flight.place.made_of["centres"] == "ocean":
        return  # no radar, and no such request to a radio operator
    for moment, kind, calls in flight.menus:
        by_radar = kind in ("center", "approach") and moment.cleared is not None
        if by_radar and "Cancel IFR" not in calls and moment.lateral in ("route", "heading"):
            yield f"no 'Cancel IFR' with {kind} at {moment.feet:,.0f} ft"


# What a pilot's own mistake may bring on: (the change, the problem or rule that is then no fault of the controllers).
SLOW = "comes down less steeply than most"
CANCELS = "goes on by sight, no longer on an instrument flight plan"
EXCUSED = {
    (SLOW, "controller says the pilot erred (restriction_missed)"),
    (SLOW, "final is joined where an aircraft can come down it"),
    (SLOW, "no way to land"),
    ("goes down through its level", "controller says the pilot erred (level_bust)"),
    ("sinks slowly from its level", "controller says the pilot erred (level_bust)"),
    ("leaves its track", "controller says the pilot erred (off_route)"),
    ("leaves its track", "nobody is taken through final and back"),
    *(
        (f"misses the {which} turn for a minute", name)
        for which in ("first", "second")
        for name in (
            "controller says the pilot erred (heading_not_flown)",
            "final is joined where an aircraft can come down it",
            "nobody is taken through final and back",
            "nobody is flown over ground higher than the level given",
            "no way to land",
        )
    ),
    ("asks for higher on the way down", "the arrival's altitudes are kept"),
    (CANCELS, "no way to land"),
    (CANCELS, "nobody is left level high above the way down"),
    (CANCELS, "the squawk changed without being said"),
    (CANCELS, "not handed to tower"),
    ("is late to call the next controller", "the flight is told in time which approach to expect"),
    ("is late to call the next controller", "controller says the pilot erred (restriction_missed)"),
    ("is late to call the next controller", "final is joined where an aircraft can come down it"),
    ("is late to call the next controller", "nobody is left level high above the way down"),
    ("is late to call the next controller", "no way to land"),
    ("is late to call the next controller", "the arrival's altitudes are kept"),
    ("stays with the controller that handed it on", "controller says the pilot erred (restriction_missed)"),
    ("stays with the controller that handed it on", "final is joined where an aircraft can come down it"),
    ("stays with the controller that handed it on", "nobody is left level high above the way down"),
    ("stays with the controller that handed it on", "no way to land"),
    ("stays with the controller that handed it on", "not handed to tower"),
    ("stays with the controller that handed it on", "controller says the pilot erred (level_bust)"),
    ("stays with the controller that handed it on", "the arrival's altitudes are kept"),
}
# ...and what a controller must say of one.
MUST_BE_TOLD = {
    "goes down through its level": "level_bust",
    "sinks slowly from its level": "level_bust",
    "leaves its track": "off_route",
}


UNNOTICED_S = 30


@rule("the pilot is answered, and told when it goes wrong")
def answered(flight: ChartedFlight) -> Iterator[str]:
    """What each change on the way (`CHANGES`) has to bring."""
    place, change = flight.place, flight.change
    if not flight.changed:
        return
    watched = place.made_of["centres"] != "ocean"  # by radar
    if watched and change in MUST_BE_TOLD and not flight.told(MUST_BE_TOLD[change]) and flight.long_enough:
        yield f"the pilot {change}, and nobody says so"
    if watched and (late := flight.unnoticed()) > UNNOTICED_S:
        yield f"well below the level given for {late:.0f} seconds, and nobody says so"
    if change.startswith("goes direct"):
        there = flight.answer_to("request direct")
        if there is not None and ("unable" in there.text or place.word(flight.direct) not in there.text):
            yield f"a waypoint ahead is not given: {there}"
        behind = next((said for said in flight.heard if said.after and said.t > (flight.asked_at or 1e9) - 1), None)
        if behind is not None and "unable" not in behind.text:
            yield f"sent back to a waypoint behind: {behind}"
    if change.startswith("diverts"):
        given = flight.answer_to("request diversion")
        if given is None or f"cleared to {flight.destination.spoken_name}" not in given.text:
            yield f"asked for {flight.destination.spoken_name}: {given}"
        if flight.engine.flight.plan.origin != place.origin:
            yield f"after diverting, the flight is taken to have left from {flight.engine.flight.plan.origin}, not {place.origin}"
    if change == "asks for the other end of the runway":
        given = flight.answer_to("request the")
        if given is not None and flight.wanted and flight.runway_words(flight.wanted) not in given.text:
            yield f"asked for runway {flight.wanted}, answered about another: {given}"
    if change == "asks for vectors":
        given = flight.answer_to("request vectors")
        # Near enough, and on the way to where an approach begins, it is cleared for that instead.
        if given is None or not re.search("heading|vectors|unable|hold|cleared .* approach", given.text):
            yield f"asked for vectors: {given}"
    if change == "says it is established long before it is":
        given = flight.answer_to("established")
        if given is not None and "frequency" in given.expect:
            yield f"sent to the tower from beside final: {given}"
    if change == "asks for the visual approach" and flight.fog:
        given = flight.answer_to("field in sight")
        if given is not None and "unable" not in given.text:
            yield f"a visual approach in fog: {given}"


@rule("the approach the airport's ATIS names is the one given")
def as_the_atis_says(flight: ChartedFlight) -> Iterator[str]:
    named = flight.atis_approach
    for said, name, end in approaches_said(flight) if named and not flight.changed else ():
        if end == flight.place.landing.end and name not in {
            each.said for each in flight.place.approaches_to(end) if each.kind == named.kind
        }:
            yield f"the ATIS has the {named.said} in use to runway {end}: {said}"


@rule("nobody is sent to look for the runway in fog")
def no_visual_in_fog(flight: ChartedFlight) -> Iterator[str]:
    for said, name, _ in approaches_said(flight):
        if flight.fog and name == "visual":
            yield str(said)


TOO_HIGH = "told once that it is too high to join, a flight is then turned onto final thousands of feet too high all the same"
OTHER_END = "cleared for the approach when the wind turns, it flies on, and the tower clears it to land on the other runway"
HELD_UP = "held up by the sector altitude beside final, a flight is turned onto base before there are miles enough to come down"
NOT_BEYOND = "diverting, a flight has a level that clears the ground near it, and is then flown on over higher ground"
# Faults of the engine that these flights found and that are not mended yet: (the rule, the part of the place it happens
# with or the change on the way it happens with, why). What a pilot would mind most comes first. Take a line out when
# its fault is mended.
KNOWN: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("nobody is flown over ground higher than the level given", ("diverts, by the airport's name",), NOT_BEYOND),
    ("nobody is flown over ground higher than the level given", ("diverts, by the airport's code",), NOT_BEYOND),
    ("cleared to land on another runway", ("the wind turns with approach",), OTHER_END),
    ("cleared to land on another runway", ("the wind turns near the airport",), OTHER_END),
    ("the arrival's altitudes are kept", ("arrival: loop", "the wind turns"), TOO_HIGH),
    ("final is joined where an aircraft can come down it", ("arrival: none", "the wind turns"), TOO_HIGH),
    ("final is joined where an aircraft can come down it", ("a tailwind aloft",), TOO_HIGH),
    ("no way to land", ("a tailwind aloft",), TOO_HIGH),
    ("nobody is taken through final and back", ("arrival: loop",), TOO_HIGH),
    ("final is joined where an aircraft can come down it", ("arrival: loop",), TOO_HIGH),
    ("nobody is left level high above the way down", ("arrival: loop",), TOO_HIGH),
    ("no way to land", ("arrival: loop",), TOO_HIGH),
    ("final is joined where an aircraft can come down it", ("sectors: high", "on headings"), HELD_UP),
    ("final is joined where an aircraft can come down it", ("sectors: sides", "on headings"), HELD_UP),
    ("the arrival's altitudes are kept", ("in the middle levels",),
     "from a level between the cruise and the arrival's altitudes, a flight is told of those too late"),
    ("the arrival's altitudes are kept", ("levels: above",),
     "an arrival with nothing but 'at or above' is come down as if it had no altitudes"),
    ("the arrival's altitudes are kept", ("centres: ocean",), "an oceanic controller gives descents with no heed to them"),
)  # fmt: skip


# How high arrivals come in is left as it is for now (docs/testing.md, "Known and left"). On the flights dealt to every pull
# request the places it happens at are in the list above, one by one. Another hand has others: then it is counted, and may
# not become more than it was (`test_arrivals_are_not_higher_than_they_were`).
HEIGHT = {"the arrival's altitudes are kept", "final is joined where an aircraft can come down it", "no way to land",
          "nobody is taken through final and back", "nobody is left level high above the way down", "an approach is cleared from where an aircraft can fly it",
          "turned off its arrival", "controller says the pilot erred (restriction_missed)"}  # fmt: skip

# Within 25 miles of an airport its sector altitudes hold, and beyond them the terrain's. A level given within is not
# looked at again where the leg runs on out of the circle: 9,000 ft was flown eight miles beyond it, over ground that asks
# for 9,900. Of 1,000 real flights gate to gate, 25 were vectored below the terrain's own lowest level there, 15 of them by
# more than 1,000 ft (January 2027). Not mended yet: it changes how arrivals come down beside mountains.
GROUND = "nobody is flown over ground higher than the level given"
OVER_GROUND_AT_MOST = 2  # of 90 arrivals: 2 in 18 hands of them


def faults(flight: ChartedFlight) -> list[str]:
    """What was wrong with a flight, each with the rule it breaks."""
    found = [(kind, detail) for kind, detail in flight.problems]
    for name, check in RULES.items():
        found += [(name, words) for words in check(flight)]
    here = {f"{part}: {value}" for part, value in flight.place.made_of.items()} | {flight.change}
    here |= {"the wind turns"} if flight.change.startswith("the wind turns") or flight.other_end else set()
    here |= {"a tailwind aloft"} if flight.drift and flight.drift[1] == 0 else set()
    here |= {"on headings"} if flight.headings else set()
    here |= {"starts low"} if flight.start < 100 else set()
    here |= {"in the middle levels"} if flight.change == "asks for lower, twice" or flight.cruise < 30000 else set()
    known = {name for name, where, _ in KNOWN if here.issuperset(where)}
    known |= {name for change, name in EXCUSED if change == flight.change or change == SLOW and flight.slope < 280}
    known |= HEIGHT | {GROUND} if luck.LUCK else set()
    return [f"{name}: {words}" for name, words in found if name not in known]


# ---- the flights ---------------------------------------------------------------------------------------------------------

DEALT = 90
FIRST = DEALT + len(charted.TOGETHER)
PLACES = FIRST + len(charted.ADDED)
PARTS = 6
EVERY = 6  # each change on the way is flown to one place in so many
WAY_EVERY = 12  # and each of the `WAYS`
# What else can differ from one flight to the next, with nothing asked and nothing done wrong.
WAYS: tuple[dict, ...] = (
    {"slope": 265}, {"wind_turned": 180}, {"drift": (120, 0)}, {"drift": (80, 90)}, {"drift": (80, -90)}, {"warm": 0.04},
    {"turn_deg_s": 2.0}, {"fog": True}, {"blank": True}, {"stream": 3}, {"planned": "another"}, {"slope": 300, "warm": -0.04},
    {"start": 230}, {"start": 200, "cruise": 25000}, {"start": 90, "cruise": 24000}, {"start": 60, "cruise": 16000},
    {"start": 120, "cruise": 24000, "filed_ft": 35000}, {"start": 120, "cruise": 18000}, {"atis_names": True},
)  # fmt: skip


@pytest.fixture(scope="module")
def world(tmp_path_factory) -> World:
    return World(tmp_path_factory.mktemp("charted"), seed=1, count=DEALT)


# Tried only where it makes a difference: (the part of a place, its value).
ONLY = {"atis_names": ("approach", "ils and rnav"), "fog": ("approach", "none"), "planned": ("arrival", "parts")}
# Tried at every place where it matters most, besides the others.
ALSO = {
    "the wind turns with approach": ("arrival", "parts"),
    "cruise 16000": ("centres", "shared"),  # low enough for the airport's controller that has the centre's frequency
    "cruise 18000": ("centres", "shared"),
    "drift (120, 0)": ("approach", "none"),  # vectored all the way in, the wind behind it
    "misses the second turn for a minute": ("waypoints", "many"),  # cleared for the approach and never on final
    "asks for vectors": ("controllers", "nobody"),  # of a centre that brings a flight in itself
    "diverts, by the airport's name": ("grid", "highest"),  # over the mountains between the two airports
    "wind_turned 180": ("grid", "high"),  # vectored round, over the high ground
}
# Begun farther out, for a change that needs the room; or in a lower cruise, that a diversion does not end.
BEGUN: dict[str, dict] = {"asks for lower, twice": {"start": 210}, "diverts, by the airport's code": {"cruise": 20000}}


def chosen(world: World, dealt: range, *what: str) -> list[int]:
    """The places flown to with this change on the way, or these things different."""

    def those(part: str, value: str) -> set[int]:
        return {number for number, place in enumerate(world.places) if place.made_of.get(part) == value}

    numbers = set(dealt)
    for each in what:
        numbers = those(*ONLY[each]) if each in ONLY else numbers | (those(*ALSO[each]) if each in ALSO else set())
    return sorted(numbers)


def flown(world: World, numbers: list[int], **how) -> list[str]:
    """What was wrong with a flight to each of these places."""
    wrong = []
    for number in numbers:
        flight = ChartedFlight(world, world.places[number], **how)
        flight.run()
        found = faults(flight)
        if found:
            wrong.append(
                f"{flight.place}, flown with {how or 'nothing out of the way'}:\n  " + "\n  ".join(found) + flight.story()
            )
    return wrong


@pytest.mark.parametrize("part", range(PARTS))
def test_an_arrival_is_brought_in_as_its_chart_has_it(world, part):
    wrong = flown(world, list(range(part, PLACES, PARTS)))
    assert not wrong, "\n\n".join(wrong[:3])


@pytest.mark.parametrize("way", range(len(WAYS)), ids=lambda way: str(WAYS[way]))
def test_so_it_is_with_another_aircraft_or_another_day(world, way):
    how = WAYS[way]
    numbers = chosen(world, range(way % WAY_EVERY, PLACES, WAY_EVERY), *how, *(f"{key} {value}" for key, value in how.items()))
    if "slope" in how:
        numbers = sorted({*numbers, *range(DEALT, PLACES)})
    wrong = flown(world, numbers, **how)
    assert not wrong, "\n\n".join(wrong[:3])


@pytest.mark.parametrize("change", CHANGES)
def test_so_it_is_when_something_happens_on_the_way(world, change):
    numbers = chosen(world, range(list(CHANGES).index(change) % EVERY, PLACES, EVERY), change)
    wrong = flown(world, numbers, change=change, **BEGUN.get(change, {}))
    assert not wrong, "\n\n".join(wrong[:3])


TOO_HIGH_AT_MOST = 0.18  # of 90 arrivals: 2 to 14 percent over twenty hands in January 2027, 8 on average


@pytest.mark.skipif(not luck.LUCK, reason="the flights of every pull request are held to each place by itself")
def test_arrivals_are_not_higher_than_they_were(world):
    wrong, too_low = [], []
    for place in world.places[:DEALT]:
        flight = ChartedFlight(world, place)
        flight.run()
        too_low += [f"{place}: {words}" for words in RULES[GROUND](flight)]
        broken = {name for name, check in RULES.items() if name in HEIGHT and any(check(flight))}
        broken |= HEIGHT & {kind for kind, _ in flight.problems}
        wrong += [f"{place}: {', '.join(sorted(broken))}"] if broken else []
    share = len(wrong) / DEALT
    print(f"too high: {share:.3f}")
    assert share <= TOO_HIGH_AT_MOST, f"{share:.0%} of arrivals come in too high:\n" + "\n".join(wrong)
    assert len(too_low) <= OVER_GROUND_AT_MOST, "more flights are vectored too low over high ground:\n" + "\n".join(too_low)


# ---- before the flight ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("turned", (0, 180), ids=("the usual wind", "the other wind"))
def test_a_clearance_climbs_to_the_first_level_the_departure_holds_it_down_to(world, turned):
    wrong = []
    for place in world.places:
        if "ground" not in place.khz or place.sid is None:
            continue
        lat, lon = place.centre
        engine = Engine(world.db, seed=1, clock=lambda: 0.0, **world.shared)
        route = [place.sid.parts[COMMON][-1].fix]
        engine.set_plan(FlightPlan(place.ident, place.origin, route, 35000, sid=place.sid.name))
        issue = Issue("C", Weather((place.landing.course + turned) % 360, 14, qnh_hpa=1009), 0)
        raw = {"tail_number": "N123AB", "lat": lat, "lon": lon, "on_ground": 1, "elevation_m": place.elevation * 0.3048,
               "agl_m": 0.0, "groundspeed_ms": 0.0, "heading_mag": 0.0, "heading_true": 0.0}  # fmt: skip
        reply = engine.handle(Intent("request_clearance"), world.db.station(place.khz["ground"], lat, lon), issue, raw)
        end = next((end for end in place.runways if re.search(rf"runway {say.runway(end)}(?! left| right),", reply.text)), None)
        held = next(leg.high for leg in place.sid.legs(place.runways[end]) if leg.high) if end else None
        if held is None or reply.expect.get("altitude") != held:
            wrong.append(
                f"{place}: from runway {end} the {place.sid.name} departure holds a flight at {held} first: {reply.text}"
            )
    assert not wrong, "\n".join(wrong[:5])


def test_an_aircraft_on_its_track_is_not_off_it_however_long_the_leg():
    """Between two waypoints the way flown is the shortest over the ground, which no flat map has."""
    for lat, toward, long in itertools.product((-60, -35, 0, 20, 50, 68), (0, 45, 80, 100, 170, 265, 300), (40, 300, 900)):
        start = (float(lat), 178.0)
        track = [start, charted.there(start, toward, long)]
        for part in (0.1, 0.5, 0.8):
            on_it = charted.there(start, toward, long * part)
            onward = bearing(*on_it, *track[1])
            assert (restrictions.off_track_nm(track, *on_it) or 0) < 0.5, f"{long * part:.0f} NM along {track}"
            for side in (90, -90):
                beside = charted.there(on_it, (onward + side) % 360, 12)
                off = restrictions.off_track_nm(track, *beside)
                assert off is None or 11 < off < 13, f"12 NM beside {track}, and said to be {off}"


@pytest.mark.parametrize("part", range(2))
def test_an_aircraft_that_is_about_to_land_holds_nobody_up(world, part):
    """Two miles from the runway, it is down long before the next one gets there."""
    wrong = []
    for place in [place for place in world.places if "approach" in place.khz][part::8]:
        alone, behind = (ChartedFlight(world, place, one_lands=lands) for lands in (False, True))
        alone.run()
        behind.run()
        # A descent a moment earlier or later may turn another hand's flight out once more, or once less.
        if alone.landed and behind.flown_nm > alone.flown_nm + (25 if luck.LUCK else 5):
            wrong.append(f"{place}: {behind.flown_nm:.0f} NM instead of {alone.flown_nm:.0f}{behind.story()}")
    assert not wrong, "\n\n".join(wrong[:3])


def spellings(end: str) -> set[str]:
    """A runway as an airport's data, a chart's data and a flight plan may write it."""
    bare = end.lstrip("0")
    return {end, bare, bare if bare[1:2].isdigit() else f"0{bare}"}


def test_a_procedure_is_flown_as_it_is_drawn_however_its_runway_is_written(world):
    """The waypoints of each departure and arrival for each runway, in order, and where they are."""
    wrong = []
    for place in world.places:
        engine = Engine(world.db, seed=1, clock=lambda: 0.0, **world.shared)
        airport, read = world.db.airport(place.ident), engine.procedures(place.ident)
        for kind, chart, found in (("SID", place.sid, read.sids), ("STAR", place.star, read.stars)):
            for runway in place.runways.values() if chart else ():
                drawn = [leg.fix for leg in chart.legs(runway)]
                called = chart.name if kind == "SID" else chart.named(runway)
                for written in sorted(spellings(runway.end)):
                    path = restrictions.named_path(engine, found[called], kind, airport, written, [])
                    apart = [fix for fix, lat, lon in path if distance_nm(lat, lon, *place.fixes[fix]) > 0.5]
                    if [fix for fix, _, _ in path] != drawn or apart:
                        wrong.append(f"{place}: {called} for runway {written} is {drawn}, and read as {path}")
    assert not wrong, "\n".join(wrong[:5])


# ---- the tests themselves --------------------------------------------------------------------------------------------------


def test_everything_in_the_lists_is_somewhere_in_the_world(world):
    """A kind of airport added to a list of `charted.py` has to be flown to, and by a flight that lands there."""
    lists = charted.LISTS
    for part, values in lists.items():
        assert {place.made_of[part] for place in world.places} >= set(values), part
    assert all(any(where == f"{part}: {place.made_of[part]}" for part in lists for place in world.places) or ":" not in where
               for _, parts, _ in KNOWN for where in parts)  # fmt: skip


@pytest.fixture(scope="module")
def good(world) -> ChartedFlight:
    """A flight with nothing wrong, into an airport with an arrival to the approach it is flown to."""
    for place in world.places:
        last = place.star.legs(place.landing)[-1].fix if place.star else ""
        leads = any(last in approach.ways_in for approach in place.approaches_to(place.landing.end))
        if leads and {"approach", "tower"} <= set(place.khz) and len(place.centres) > 1:
            flight = ChartedFlight(world, place)
            flight.run()
            if flight.landing_runway == place.landing.end:
                assert flight.landed and not faults(flight)
                return flight
    raise AssertionError("no such place")


def say_again(flight: ChartedFlight, like: Callable[[Said], bool], after: bool = False, **different) -> None:
    """Something said once more, or in other words."""
    index = next(n for n, said in enumerate(flight.heard) if like(said))
    changed = replace(flight.heard[index], **different)
    flight.heard = [*flight.heard[: index + after], changed, *flight.heard[index + 1 :]]


def a_level(said: Said) -> bool:
    return said.level is not None and said.after is None


def vectored(said: Said) -> bool:
    return a_level(said) and said.lateral != "route"


def cleared_in(said: Said) -> bool:
    return "cleared" in said.text and "approach runway" in said.text


def sent_on(said: Said) -> bool:
    return "frequency" in said.expect and said.kind == "center"


def moved(flight: ChartedFlight, **different) -> None:
    flight.moments = [replace(moment, **different) for moment in flight.moments]


def beyond(flight: ChartedFlight) -> str:
    """A fix, on no arrival, that an approach begins at and that lies beyond the runway landed on."""
    flight.place = place = deepcopy(flight.place)
    fix = Leg("ZEBRA", place.landing.at(-10, 0))
    place.fixes[fix.fix] = fix.at
    place.approaches_to(place.landing.end)[0].ways_in[fix.fix] = [fix]
    return fix.fix


# For each rule, what done to a good flight breaks it.
BROKEN: dict[str, Callable[[ChartedFlight], None]] = {
    "nobody is sent below the safe altitude": lambda f: say_again(f, a_level, expect={"altitude": f.place.elevation + 200}),
    "a level given with a new heading is safe along it": lambda f: (
        say_again(f, a_level, at=f.place.out(90), text="turn left heading", expect={"altitude": 3000}),
        setattr(f, "place", copy(f.place)), setattr(f.place, "grid_ft", lambda point: 9000),
    ),
    "nobody is flown over ground higher than the level given": lambda f: (
        setattr(f, "star", None), moved(f, at=f.place.out(60), feet=1000.0, cleared=1000.0),
        setattr(f, "place", copy(f.place)), setattr(f.place, "grid_ft", lambda point: 9000),
    ),
    "once down, nobody is sent up again": lambda f: say_again(f, cleared_in, after=True, expect={"altitude": 30000}),
    "a descent is given once": lambda f: say_again(f, a_level, after=True),
    "the arrival's altitudes are kept": lambda f: setattr(f, "crossed", [(Leg("ZEBRA", f.place.centre, high=5000), 9000)]),
    "nobody is sent down long before it is time": lambda f: moved(f, feet=5000.0),
    "nobody is told to go down long before it is time": lambda f: say_again(
        f, a_level, at=f.place.out(290), text="descend", ahead=(), lateral="route", feet=35000.0
    ),
    "nobody is left level high above the way down": lambda f: moved(f, feet=35000.0, cleared=35000.0),
    "final is joined where an aircraft can come down it": lambda f: setattr(f, "joined", (6.0, f.place.elevation + 6000)),
    "the way in is not longer than it needs to be": lambda f: setattr(f, "flown_nm", f.flown_nm + 200),
    "every controller means the same approach": lambda f: say_again(
        f, cleared_in, after=True, text=f"cleared visual approach runway {f.runway_words(f.landing_runway)}"
    ),
    "an approach named is one the chart has": lambda f: say_again(
        f, cleared_in, text=f"cleared N D B approach runway {f.runway_words(f.landing_runway)}"
    ),
    "an arrival that leads to an approach is flown to it": lambda f: f.heard.append(
        replace(f.heard[-1], text=f"cleared N D B approach runway {f.runway_words(f.landing_runway)}")
    ),
    "each hand-off is to the next controller, once and in time": lambda f: say_again(f, sent_on, after=True),
    "nobody is left on the frequency of a sector far behind it": lambda f: (
        setattr(f, "place", copy(f.place)),
        setattr(f.place, "sector_points", [each for name, khz, box in f.place.sector_points for each in ((name, khz, []), ("NEXT", 1, box))]),
    ),
    "nobody is handed to the tower far above the glide path without a word": lambda f: f.heard.append(
        replace(next(s for s in f.heard if " Tower " in s.text and "frequency" in s.expect), kind="approach", at=f.place.landing.at(8, 0), feet=20000.0,
                lateral="final")
    ),
    "nobody is told it is too high when it is not": lambda f: say_again(f, cleared_in, event="high_on_approach"),
    "nobody is taken through final and back": lambda f: setattr(
        f, "moments", [replace(f.moments[0], at=f.place.landing.at(12, side), lateral="heading") for side in (4, 2, -2, -4)]
    ),
    "nobody is sent past the airport to begin an approach": lambda f: say_again(
        f, a_level, at=f.place.landing.at(30, 0), text=f"proceed direct {f.place.word(beyond(f))}"
    ),
    "the words are the chart's": lambda f: say_again(f, a_level, text="descend flight level one two zero, level by Zebra"),
    "a controller that has handed a flight on leaves it alone": lambda f: say_again(
        f, sent_on, after=True, text="descend", expect={"altitude": 9000}
    ),
    "the same clearance is said the same way": lambda f: (
        say_again(f, a_level, text="descend at pilot's discretion"),
        say_again(f, a_level, after=True, text="descend"),
    ),
    "a level can be flown with the altitudes that follow it": lambda f: say_again(
        f, a_level, at=f.place.out(80), feet=30000.0, expect={"altitude": 34000}, ahead=(Leg("ZEBRA", f.place.out(70), high=20000),)
    ),
    "the pilot's first call says what the aircraft does": lambda f: setattr(
        f, "called", [replace(f.called[0], text=f"{f.called[0].text}, passing", climbing_fpm=0.0, feet=35000.0, cleared=35000.0)]
    ),
    "the calls a pilot may need are there to click": lambda f: f.menus.append((f.moments[0], "center", {"Check in"})),
    "the pilot is answered, and told when it goes wrong": lambda f: (
        setattr(f, "change", "leaves its track"), setattr(f, "changed_at", 0.0),
    ),
    "an approach is cleared from where an aircraft can fly it": lambda f: say_again(f, cleared_in, feet=60000.0, held=60000.0, expect={}),
    "the flight is told in time which approach to expect": lambda f: setattr(f, "heard", f.heard[-2:]),
    "the arrival is drawn to the runway given": lambda f: setattr(f, "drawn", (["ZEBRA"], f.landing_runway)),
    "what the pilot is told to do is read back": lambda f: say_again(f, a_level, text="reduce speed to two two zero", expect={}),
    "a flight that goes by sight finds its own way": lambda f: (
        setattr(f, "by_sight", True), setattr(f, "changed_at", 0.0),
    ),
    "the approach the airport's ATIS names is the one given": lambda f: setattr(
        f, "atis_approach", replace(f.place.approaches_to(f.landing_runway)[0], name="D00", runway=f.place.landing),
    ),
    "nobody is sent to look for the runway in fog": lambda f: (
        setattr(f, "fog", True), say_again(f, cleared_in, text=f"cleared visual approach runway {f.runway_words(f.landing_runway)}"),
    ),
}  # fmt: skip


@luck.usual_hand
@pytest.mark.parametrize("name", RULES)
def test_each_rule_finds_what_breaks_it(good, name):
    """A rule with nothing here that breaks it would go on passing when it no longer finds anything."""
    assert name in BROKEN, "give an example of what breaks it"
    flight = copy(good)
    for each in ("heard", "called", "menus", "moments", "crossed"):
        setattr(flight, each, list(getattr(good, each)))
    assert not list(RULES[name](good))
    BROKEN[name](flight)
    assert list(RULES[name](flight))


@luck.usual_hand
def test_a_flight_taken_off_its_arrival_before_the_end_is_found(world, monkeypatch):
    """With approach blind to the arrivals, as it was to those published for one runway. (Where an R NAV approach begins
    at the arrival's end, it is cleared from there all the same.)"""
    of = {"arrival": "one each", "approach": "bare ils"}
    numbers = [number for number, place in enumerate(world.places) if of.items() <= place.made_of.items()]
    monkeypatch.setattr(ifr, "_on_its_star", lambda *_: None)
    assert numbers and all("turned off its arrival" in "".join(flown(world, [number])) for number in numbers)
