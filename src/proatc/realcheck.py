"""The engine's flights beside real ones of the same city pairs: `proatc bench-real <file>`.

The sweeps prove a flight can be completed. Whether it looks like a real one (where the cruise is left, how high
it is with thirty miles to fly, how often it levels off, how long its final is) shows only beside real flights.
This command flies given city pairs gate to gate with the model pilot, measures each flight as `flown.py` does,
and prints each measure beside the real one: the engine's median, the real median, the difference, and the pairs
furthest out. The pairs furthest out are the ones to read.

The file is the user's own and is not part of the app: nothing here downloads or ships flight data. It holds the
flights to fly and, for each, what real flights of that pair did (medians, however they were measured):

    {"source": "where the real figures are from, in a line",
     "cases": [{"label": "KATL-KTPA 1L", "origin": "KATL", "dest": "KTPA", "cruise": 33000,
                "route": ["HONID", "MAATY6"],      (first waypoint and arrival to file; left out: none filed)
                "wind": [360, 9],                  (from, knots: decides the runway)
                "seeds": [1, 2, 3],                (one flight for each; left out: 1, 2, 3)
                "descent_fpm": 1500,               (the rate down below 10,000 ft; left out: 1,500)
                "real": {"n": 17, "tod_nm": 121, "ft_60": 14200, "ft_40": 9800, "ft_30": 7300, "ft_20": 4600,
                         "level_offs": 1, "level_s": 180, "level_offs_last": 1, "level_s_last": 90,
                         "final_nm": 9.5, "join_ft": 2600}}]}

Every key of "real" is optional, and so is "real": a pair with none is flown and measured, and compared with nothing.
The keys are those of `flown.MEASURES`.

The model pilot does what it is told at once: 290 knots above 10,000 ft and 250 below, no wind aloft, and down at a
real jet's rate for its height (`flights.JET_DESCENT_FPM`, about 250 to 290 ft a track mile all the way). The sweeps'
own pilot comes down at 2,500 ft a minute all the way, about half as steep again as a jet: it reaches each level early
and waits, and beside real flights that would count level time a real aircraft spends still coming down. A case may
give its own rate below 10,000 ft ("descent_fpm"), and `--descent` gives one for all of them.
"""

from __future__ import annotations

import json
import statistics
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from . import flown
from .flights import GateToGate, in_parallel
from .navdata import AirportDB

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

FURTHEST = 3  # the pairs furthest from the real figure, named for each measure


def load_cases(path: str | Path) -> tuple[str, list[dict]]:
    """(where the real figures are from, the cases). A bare list of cases is taken too."""
    with open(path, encoding="utf-8") as source:
        data = json.load(source)
    if isinstance(data, list):
        return "", data
    return str(data.get("source", "")), list(data.get("cases", []))


def fly_case(db: AirportDB, shared: dict, case: dict, seed: int, low_fpm: float | None = None) -> tuple[dict, list[str]]:
    """One flight of a case: (its record, the radio work). `low_fpm`: the pilot's rate down below 10,000 ft, when it
    is not the case's own or a real jet's."""
    low_fpm = low_fpm or case.get("descent_fpm")
    wind = tuple(case["wind"]) if case.get("wind") else None
    flight = GateToGate(
        db, shared, case["origin"], case["dest"], seed, cruise=case.get("cruise"), route=case.get("route"), wind=wind,
        low_fpm=low_fpm, jet=True,
    )  # fmt: skip
    _, said = flight.run()
    record = flight.record()
    record["label"], record["seed"] = case.get("label") or record["flight"], seed
    return record, said


def fly_cases(
    db: AirportDB,
    cases: list[dict],
    progress: Any = None,
    low_fpm: float | None = None,
    workers: int = 1,
    share: Callable | None = None,
) -> list[dict]:
    """Every case, once for each of its seeds: the records, in order. `workers`, `share`: flights flown at once, and
    what reads the data they share (`flights.in_parallel`)."""
    flights = [(case, seed) for case in cases for seed in case.get("seeds", (1, 2, 3))]
    records = []
    for record in in_parallel(db, flights, partial(_fly_record, low_fpm=low_fpm), workers, share):
        records.append(record)
        if progress:
            state = "landed" if record["landed"] else "did not land: " + ", ".join(record["problems"])
            progress(f"{record['label']:<28} seed {record['seed']}: {state}")
    return records


def _fly_record(db: AirportDB, shared: dict, flight: tuple[dict, int], low_fpm: float | None = None) -> dict:
    case, seed = flight
    return fly_case(db, shared, case, seed, low_fpm)[0]


def compare(cases: list[dict], records: list[dict]) -> list[dict]:
    """For each measure: the engine's figures, the real ones, and the difference pair by pair. One row a measure:
    {key, name, decimals, engine: [a median per pair], real: [...], differences: [(label, engine - real)]}."""
    by_label: dict[str, list[dict]] = {}
    for record in records:
        if record.get("landed"):
            by_label.setdefault(record["label"], []).append(record)
    rows = []
    for key, name, decimals in flown.MEASURES:
        engine, real, differences = [], [], []
        for case in cases:
            label = case.get("label") or f"{case['origin']}-{case['dest']}"
            values = [record[key] for record in by_label.get(label, []) if record.get(key) is not None]
            if not values:
                continue
            ours = statistics.median(values)
            engine.append(ours)
            theirs = (case.get("real") or {}).get(key)
            if theirs is not None:
                real.append(theirs)
                differences.append((label, ours - theirs))
        rows.append({"key": key, "name": name, "decimals": decimals, "engine": engine, "real": real, "differences": differences})
    return rows


def summary(source: str, cases: list[dict], records: list[dict]) -> str:
    landed = [record for record in records if record.get("landed")]
    real_flights = sum(int((case.get("real") or {}).get("n", 0)) for case in cases)
    lines = [f"{len(cases)} city pairs, {len(records)} flights by the model pilot, {len(landed)} landed"]
    if real_flights:
        lines.append(f"real flights of those pairs: {real_flights}" + (f" ({source})" if source else ""))
    lines.append("")
    lines.append(f"{'measure (a median for each pair; then over the pairs)':<54} {'engine':<28} {'real':<28} engine minus real")
    for row in compare(cases, records):
        if not row["engine"]:
            continue
        decimals = row["decimals"]
        difference = flown.spread([value for _, value in row["differences"]], decimals) if row["differences"] else "-"
        lines.append(
            f"{row['name']:<54} {flown.spread(row['engine'], decimals):<28} {flown.spread(row['real'], decimals):<28} {difference}"
        )
        far = sorted(row["differences"], key=lambda item: -abs(item[1]))[:FURTHEST]
        if far and any(value for _, value in far):
            lines.append("    furthest out: " + ", ".join(f"{label} {value:+,.{decimals}f}" for label, value in far))
    failed = [record for record in records if not record.get("landed")]
    if failed:
        lines.append("")
        lines.append("did not land:")
        lines += [
            f"  {record['label']} seed {record['seed']}: {', '.join(record['problems']) or 'no problem named'}"
            for record in failed
        ]
    found = flown.measures_summary([{**record, "flight": f"{record['label']} ({record['seed']})"} for record in records])
    lines.append("")
    lines.append(found[found.index("findings") :] if "findings" in found else "no findings")
    return "\n".join(lines)
