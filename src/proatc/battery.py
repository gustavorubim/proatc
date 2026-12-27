"""Every flight check in one go: `proatc verify-battery --out <folder> [--against <folder>]`.

Each sweep of `verify-flights` finds a different kind of fault: the climb and the hand-offs, a whole flight gate to
gate with another seed (another final, another pace on the way in), a filed arrival flown as published, the pilot who
asks, traffic kept on final, other aircraft types, the pilot who makes mistakes and the one who goes around, diverts or
declares an emergency. The battery runs them all, each
from every airport with a tower (the mistakes on fewer flights), one after another with every core, and writes into
the folder, for each sweep, its report (`<sweep>.txt`) and one line a flight (`<sweep>.jsonl`), and a table of them
all (`battery.txt`).

`--against` is the folder of an earlier battery: each sweep is then compared with that one's flight by flight
(`<sweep>.against.txt`, as `verify-flights --against` does), and the table says, sweep by sweep, how many flights have
a problem now and had none. The two must be of the same flights: the same sweeps on the same X-Plane data. A change
of the engine is checked by a battery on its branch against one of the release it starts from.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from . import flown
from .alone import fly_alone
from .alone import pick_flights as pick_alone
from .flights import fly_recorded, full_summary, pick_flights, shared_data, sweep_flights, sweep_full
from .mistakes import fly_mistaken, mistakes_summary
from .navdata import AirportDB
from .unusual import fly_unusual, unusual_summary

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any


@dataclass(frozen=True)
class Sweep:
    name: str
    what: str
    how: dict = field(default_factory=dict)  # what `GateToGate` takes: seed, asks, stream, stars, aircraft
    climb: bool = False  # `verify-flights`: from the climb to the destination's controller
    mistakes: int | None = None  # the seed of the pilot who makes mistakes
    unusual: int | None = None  # the seed of the pilot to whom unusual things happen
    alone: int | None = None  # the seed of the flights between airports with no controller
    flights: int | None = None  # None: from every airport


SWEEPS = (
    Sweep("climb", "the climb to the destination's controller", climb=True),
    *(Sweep(f"full-{seed}", f"gate to gate, seed {seed}", {"seed": seed}) for seed in (1, 2, 3)),
    *(Sweep(f"stars-{seed}", f"filing a STAR, seed {seed}", {"seed": seed, "stars": True}) for seed in (1, 2, 3)),
    Sweep("asks", "a pilot who asks for a short approach and normal speed", {"asks": True}),
    Sweep("stream", "three other aircraft kept on final", {"stream": 3}),
    Sweep("mixed", "one of several aircraft types for each flight", {"aircraft": "mixed"}),
    *(Sweep(f"mistakes-{seed}", f"a pilot who makes mistakes, seed {seed}", mistakes=seed, flights=1000) for seed in (1, 2)),
    *(
        Sweep(f"unusual-{seed}", f"go-arounds, diversions, emergencies, seed {seed}", unusual=seed, flights=1000)
        for seed in (1, 2)
    ),
    Sweep("alone", "between airports with no controller", alone=1),
)


def chosen(only: str | None) -> list[Sweep]:
    """The sweeps named in `only` ("stars,mistakes": every sweep whose name starts so), else all of them."""
    if not only:
        return list(SWEEPS)
    starts = [part.strip() for part in only.split(",") if part.strip()]
    return [sweep for sweep in SWEEPS if any(sweep.name.startswith(start) for start in starts)]


def run_sweep(db: AirportDB, sweep: Sweep, workers: int, progress: Any = None) -> tuple[str, list[dict], float]:
    """(its report, one record a flight, seconds)."""
    if sweep.climb:
        pairs = pick_flights(db, sweep.flights)
        report = sweep_flights(db, pairs, progress=progress, workers=workers)
        kinds: dict[str, set[str]] = {f"{origin}-{destination}": set() for origin, destination in pairs}
        for name, _, what in report.failures:
            kinds[name].add(what.split(":")[0] if ": " in what.splitlines()[0] else "exception")
        climbed = [{"flight": name, "problems": sorted(found)} for name, found in kinds.items()]
        return report.summary().replace(" airports,", " flights,", 1), climbed, report.seconds
    if sweep.alone is not None:
        shared_data(db)  # the centres: which airports lie under one
        pairs = pick_alone(db, sweep.flights)
    else:
        pairs = pick_flights(db, sweep.flights, towered=True)  # both ends on the ground, with a tower to talk to
    if sweep.alone is not None:
        fly, measures = partial(fly_alone, seed=sweep.alone), None
    elif sweep.unusual is not None:
        fly, measures = partial(fly_unusual, seed=sweep.unusual), unusual_summary
    elif sweep.mistakes is not None:
        fly, measures = partial(fly_mistaken, seed=sweep.mistakes), mistakes_summary
    else:
        fly, measures = partial(fly_recorded, **sweep.how), None
    records: list[dict] = []
    results, seconds = sweep_full(db, pairs, progress=progress, fly=fly, records=records, workers=workers)
    text = (
        full_summary(results, seconds) + "\n" + (measures(results) if measures is not None else flown.measures_summary(records))
    )
    return text, records, seconds


def compared(records: list[dict], before: list[dict]) -> dict:
    """How this sweep's flights fare beside the same flights of an earlier one."""
    old = {record["flight"]: record for record in before}
    both = [(old[record["flight"]], record) for record in records if record["flight"] in old]
    return {
        "both": len(both),
        "worse": sum(1 for was, now in both if now["problems"] and not was["problems"]),
        "better": sum(1 for was, now in both if was["problems"] and not now["problems"]),
        "other": sum(1 for was, now in both if was["problems"] and now["problems"] and was["problems"] != now["problems"]),
        "before": sum(1 for was, _ in both if was["problems"]),
    }


def run(db: AirportDB, out: str | Path, against: str | Path | None = None, workers: int = 1, only: str | None = None,
        say: Callable=print) -> int:  # fmt: skip
    """Run the sweeps into `out`. 1 when a flight has a problem now and had none in `against`, else 0."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    earlier = Path(against) if against else None
    rows, worse = [], 0
    for sweep in chosen(only):
        say(f"{sweep.name}: {sweep.what}")
        text, records, seconds = run_sweep(db, sweep, workers, progress=lambda line, name=sweep.name: say(f"{name}: {line}"))
        (out / f"{sweep.name}.txt").write_text(text + "\n", encoding="utf-8")
        flown.dump(records, out / f"{sweep.name}.jsonl")
        row: dict[str, Any] = {"sweep": sweep.name, "flights": len(records), "problems": sum(1 for record in records if record["problems"]),
               "seconds": round(seconds)}  # fmt: skip
        before = earlier / f"{sweep.name}.jsonl" if earlier else None
        if before is not None and before.exists():
            old = flown.load(before)
            (out / f"{sweep.name}.against.txt").write_text(flown.against(records, old) + "\n", encoding="utf-8")
            row.update(compared(records, old))
            worse += row["worse"]
        rows.append(row)
        say(f"{sweep.name}: {row['flights']} flights, {row['problems']} with a problem, {row['seconds']} s")
        (out / "battery.json").write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    table = summary(rows, earlier)
    (out / "battery.txt").write_text(table + "\n", encoding="utf-8")
    say(table)
    return 1 if worse else 0


def summary(rows: list[dict], earlier: Path | None) -> str:
    lines = [f"{'sweep':<12} {'flights':>7} {'with a problem':>15} {'seconds':>8}"]
    if earlier:
        lines[0] += f"   against {earlier}: before, a problem now and none before, none now, another"
    for row in rows:
        line = f"{row['sweep']:<12} {row['flights']:>7} {row['problems']:>15} {row['seconds']:>8}"
        if "both" in row:
            line += (
                f"   {row['before']:>6} {row['worse']:>6} {row['better']:>6} {row['other']:>6}   ({row['both']} flights in both)"
            )
        elif earlier:
            line += "   (not in the earlier battery)"
        lines.append(line)
    total = sum(row["seconds"] for row in rows)
    lines.append(f"{sum(row['flights'] for row in rows)} flights in {total // 60} min {total % 60} s")
    return "\n".join(lines)
