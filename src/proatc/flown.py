"""What a flight looked like on its way down: measures, where the sweeps had only problems.

A sweep says whether a flight could be completed. It did not say how: a flight held level for ten minutes, or
given a descent every six miles, passed like any other. This module measures a flown flight the way real ones
were measured (the cruise left with so many miles to fly, the height with 60, 40, 30 and 20 miles to fly, level
flight of a minute or more on the way down, where final was joined) and counts what the controllers said (descent
clearances, "you appear well above the glide path").

Two commands use it. `proatc verify-flights --full` prints the measures and the findings beside its problems, and
`--dump` writes one line a flight for comparing two versions flight by flight (`--against`). `proatc bench-real`
flies given city pairs and sets the same measures beside those of real flights (`realcheck.py`).

A finding is not a problem: the flight was flown and landed. It is a flight worth reading.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

LEVEL_S = 60  # level flight this long is a level-off
LEVEL_WITHIN_FT = 150  # of the height it began at
SETTLED_FT = 50  # between two points: more than this is still a climb or a descent
BELOW_CRUISE_FT = 1000  # a level-off on the way down is this far below the cruise at least
BEFORE_FINAL_NM = 8  # and ends with more than this to fly: the level final is joined at is not one
LAST_NM = 50  # "close in": the miles a flight is usually with approach for
MARKS_NM = (60, 40, 30, 20)  # the height is read with this many miles still to fly

# What makes a flight worth reading though nothing went wrong.
MANY_LEVEL_OFFS = 3
LONG_LEVEL_S = 600
MANY_CLEARANCES = 9
LONG_FINAL_NM = 20
UNWORKED_NM = 100  # flown this far en route with no controller: a gap in the sim's data, or centres not loaded
ABOVE_PATH_FT = 500  # cleared for the approach this far above a three degree path (1,000 ft is a problem)
# A descent "low down": from a level no more than this above the airport, as real ones are counted from the altitudes
# pilots select (atc-study, adsb.lol): a drop of 1,000 ft or more, to a level at least 1,500 ft above the airport.
LOW_FT = 11000
LOW_STEP_FT = 1000
LOW_ABOVE_FT = 1500
SOON_S = 60  # a descent this soon after the one before it

# (key, what it is, decimals), in the order they are printed.
MEASURES = (
    ("clearances", "descent clearances", 0),
    ("from_approach", "of which from approach", 0),
    ("low_descents", f"of which from {LOW_FT:,} ft above the airport or lower", 0),
    ("soon_descents", f"descents within {SOON_S} s of the one before", 0),
    ("level_offs", "level-offs of a minute or more on the way down", 0),
    ("level_s", "seconds level on the way down", 0),
    ("level_offs_last", f"level-offs in the last {LAST_NM} miles to fly", 0),
    ("level_s_last", f"seconds level in the last {LAST_NM} miles to fly", 0),
    ("tod_nm", "cruise left, miles to fly", 0),
    ("ft_60", "ft above the airport, 60 miles to fly", 0),
    ("ft_40", "ft above the airport, 40 miles to fly", 0),
    ("ft_30", "ft above the airport, 30 miles to fly", 0),
    ("ft_20", "ft above the airport, 20 miles to fly", 0),
    ("final_nm", "final joined, miles out", 1),
    ("join_ft", "ft above the airport where final was joined", 0),
    ("plan_nm", "the plan's miles to run, minus the miles then flown", 1),
    ("plan_off_nm", "the same, whichever way it was out", 1),
)


def measure(track: list[tuple[float, float, float]], cruise_ft: float, elevation_ft: float) -> dict:
    """The descent of a flight that landed. `track`: (seconds, feet, miles flown so far) from the climb to
    touchdown, in order. Miles to fly are along the track that was then flown, not the straight line."""
    if len(track) < 2:
        return {}
    total = track[-1][2]
    togo = [total - flown for _, _, flown in track]
    # The cruise: the level filed, or the highest one reached on a hop too short to get there.
    top = min(cruise_ft, max(feet for _, feet, _ in track))
    last = max(i for i, (_, feet, _) in enumerate(track) if feet >= top - LEVEL_WITHIN_FT)
    while last > 0 and track[last][1] < track[last - 1][1] - 1:
        last -= 1  # already on its way down, though still within a level's width of the cruise
    found: dict[str, Any] = {"tod_nm": round(togo[last], 1)}
    for mark in MARKS_NM:
        height = _height_at(track, togo, mark)
        if height is not None and togo[last] >= mark:
            found[f"ft_{mark}"] = round(height - elevation_ft)
    levels = []
    i = last + 1
    while i < len(track):
        j = i
        while j + 1 < len(track) and abs(track[j + 1][1] - track[i][1]) <= LEVEL_WITHIN_FT:
            j += 1
        start = i
        while start < j and abs(track[start + 1][1] - track[start][1]) > SETTLED_FT:
            start += 1  # still coming down to the level
        seconds = track[j][0] - track[start][0]
        if seconds >= LEVEL_S and track[j][1] < top - BELOW_CRUISE_FT and togo[j] > BEFORE_FINAL_NM:
            levels.append((round(track[j][1], -2), round(togo[start], 1), round(togo[j], 1), round(seconds)))
        i = j + 1
    close = [level for level in levels if level[2] < LAST_NM]
    found["level_offs"], found["level_s"] = len(levels), sum(level[3] for level in levels)
    found["level_offs_last"], found["level_s_last"] = len(close), sum(level[3] for level in close)
    found["levels"] = [list(level) for level in levels]
    return found


def descents(given: list[tuple[float, float, float]], elevation_ft: float) -> dict:
    """How the descents were given: (level given, level held before, seconds) for each, in order."""
    low = [
        (to, held)
        for to, held, _ in given
        if held - elevation_ft <= LOW_FT and held - to >= LOW_STEP_FT and to - elevation_ft >= LOW_ABOVE_FT
    ]
    soon = sum(1 for (_, _, before), (_, _, t) in zip(given, given[1:]) if t - before < SOON_S)
    return {"low_descents": len(low), "soon_descents": soon}


def planned(plans: list[tuple[float, float]], flown_nm: float) -> dict:
    """How the way in that approach worked out (`arrivalplan`) agreed with the way that was then flown. `plans`:
    (the miles flown so far, the plan's miles to run) each time a plan was made; `flown_nm`: the miles flown at
    touchdown. The median over the plans of a flight of the plan's miles minus the miles then flown, and the
    median of how far out it was either way. A plan is the controller's intention at one look, not a promise:
    a downwind leg extended for traffic or a final refitted makes the later miles longer than an earlier plan."""
    if not plans:
        return {}
    out = [to_run - (flown_nm - at) for at, to_run in plans]
    return {
        "plan_nm": round(statistics.median(out), 1),
        "plan_off_nm": round(statistics.median(abs(miles) for miles in out), 1),
    }


def _height_at(track: list, togo: list[float], mark: float) -> float | None:
    """The height with `mark` miles still to fly, between the two points either side of it."""
    for i in range(len(track) - 1):
        if togo[i] >= mark >= togo[i + 1]:
            span = togo[i] - togo[i + 1]
            share = (togo[i] - mark) / span if span > 0 else 0.0
            return track[i][1] + (track[i + 1][1] - track[i][1]) * share
    return None


def findings(record: dict) -> list[str]:
    """What is worth reading in a flight that landed: kinds, as short as a problem's."""
    found = []
    if record.get("level_offs", 0) >= MANY_LEVEL_OFFS:
        found.append(f"levelled off {MANY_LEVEL_OFFS} times or more on the way down")
    if record.get("level_s", 0) >= LONG_LEVEL_S:
        found.append(f"level for {LONG_LEVEL_S // 60} minutes or more on the way down")
    if record.get("clearances", 0) >= MANY_CLEARANCES:
        found.append(f"{MANY_CLEARANCES} descent clearances or more")
    if record.get("final_nm", 0) > LONG_FINAL_NM:
        found.append(f"final joined more than {LONG_FINAL_NM} miles out")
    if record.get("above_path_ft", 0) >= ABOVE_PATH_FT:
        found.append(f"cleared for the approach {ABOVE_PATH_FT} ft or more above the glide path")
    if record.get("high_said"):
        found.append("told it was well above the glide path")
    if record.get("unworked_nm", 0) >= UNWORKED_NM:
        found.append(f"{UNWORKED_NM} miles or more flown with no controller")
    return found


def spread(values: list[float], decimals: int = 0) -> str:
    """The median, and the middle half in brackets."""
    values = sorted(value for value in values if value is not None)
    if not values:
        return "-"
    show = lambda value: f"{value:,.{decimals}f}"  # noqa: E731
    if len(values) < 4:
        return show(statistics.median(values))
    return f"{show(statistics.median(values))} ({show(values[len(values) // 4])} to {show(values[3 * len(values) // 4])})"


def measures_summary(records: list[dict]) -> str:
    """The measures over the flights that landed, then the findings by kind with example flights."""
    landed = [record for record in records if record.get("landed")]
    if not landed:
        return "no flight landed: nothing to measure"
    if len(landed) == 1:
        lines = ["measures of the flight:"]
    else:
        lines = [f"measures of the {len(landed)} flights that landed (the median, the middle half in brackets):"]
    for key, name, decimals in MEASURES:
        values = [record[key] for record in landed if record.get(key) is not None]
        if values:
            lines.append(f"  {name:<50} {spread(values, decimals)}")
    twice = sum(1 for record in landed if record.get("level_offs", 0) >= 2)
    if len(landed) > 1:
        lines.append(f"  {'flights that levelled off twice or more':<50} {twice} of {len(landed)}")
    kinds = Counter(kind for record in landed for kind in record.get("findings", ()))
    if kinds:
        lines.append("findings (flights that landed, and are worth reading):")
    for kind, count in kinds.most_common():
        names = [record["flight"] for record in landed if kind in record.get("findings", ())]
        lines.append(f"  x{count:<4} {kind}   e.g. {' '.join(names[:6])}")
    return "\n".join(lines)


def dump(records: list[dict], path: str | Path) -> None:
    """One line a flight: its problems by kind, its measures and its findings."""
    with open(path, "w", encoding="utf-8") as target:  # allowed(write): a developer's measurements
        for record in records:
            target.write(json.dumps(record, ensure_ascii=False) + "\n")


def load(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def against(records: list[dict], before: list[dict]) -> str:
    """This sweep beside an earlier one of the same flights, flight by flight: which have a problem now and had
    none, which had one and have none, which have another, and how the measures moved."""
    old = {record["flight"]: record for record in before}
    both = [(old[record["flight"]], record) for record in records if record["flight"] in old]
    worse = [(was, now) for was, now in both if now["problems"] and not was["problems"]]
    better = [(was, now) for was, now in both if was["problems"] and not now["problems"]]
    other = [(was, now) for was, now in both if was["problems"] and now["problems"] and was["problems"] != now["problems"]]
    lines = [
        f"against the earlier sweep: {len(both)} flights in both, {len(both) - len(worse) - len(better) - len(other)} with the same result"
    ]
    for title, pairs, show in (
        ("a problem now, none before", worse, lambda was, now: ", ".join(now["problems"])),
        ("no problem now, one before", better, lambda was, now: ", ".join(was["problems"])),
        ("another problem", other, lambda was, now: f"{', '.join(was['problems'])} -> {', '.join(now['problems'])}"),
    ):
        if pairs:
            lines.append(f"  {title}: {len(pairs)}")
            lines += [f"    {now['flight']}: {show(was, now)}" for was, now in pairs]
    landed = [(was, now) for was, now in both if was.get("landed") and now.get("landed")]
    if landed:
        shared = [key for key, _, _ in MEASURES if any(key in was and key in now for was, now in landed)]
        same = sum(1 for was, now in landed if all(was.get(key) == now.get(key) for key in shared))
        lines.append(f"  flights that landed in both with every measure the same: {same} of {len(landed)}")
        lines.append(f"  measures of the {len(landed)} flights that landed in both (before -> now):")
        for key, name, decimals in MEASURES:
            values = [(was[key], now[key]) for was, now in landed if was.get(key) is not None and now.get(key) is not None]
            if values:
                changed = sum(1 for was, now in values if was != now)
                held, held_now = spread([was for was, _ in values], decimals), spread([now for _, now in values], decimals)
                lines.append(f"    {name:<50} {held} -> {held_now}   ({changed} flights differ)")
    return "\n".join(lines)
