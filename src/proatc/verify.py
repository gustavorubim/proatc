"""A sweep of the engine over the real airports of an X-Plane installation.

Unit tests use a handful of invented airports. The sim has about thirty thousand real ones, with
every oddity real data has: runways without numbers, procedures that reference fixes nobody can
place, taxi networks with one-way loops, frequencies with no label. This runs the engine's main
paths at many airports and reports every exception and every controller sentence that reads wrong.

Run it with `proatc verify-data` on a machine with X-Plane installed. Nothing is written to the sim.
"""

# ruff: noqa: B023  (every lambda here is called at once, inside the loop that makes it)
from __future__ import annotations

import json
import math
import random
import re
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import chatter, restrictions, vfr
from .airspace import open_airspace
from .airways import open_airways
from .atis import Issue, compose, runways_in_use
from .centers import CenterIndex
from .engine import Engine, Reply
from .flightplan import FlightPlan
from .intents import Intent
from .navdata import AirportDB, wrap_lon
from .navfix import open_navfix
from .procedures import NavaidNames, choose_approach, route_fixes, spoken_name
from .taxi import assign_stand, route_to_point, route_to_runway
from .weather import Cloud, Weather

if TYPE_CHECKING:
    from collections.abc import Callable

    from .navdata import Airport
    from .procedures import Procedures
    from .simstate import SimState
    from .taxi import TaxiNetwork

WINDS = (0, 90, 180, 270)
# What a controller's sentence must never contain: a value that was not filled in, or broken joins.
BAD_TEXT = re.compile(r"None|\bnan\b|\{|\}|, ,|,,|  |,$|, $|\bat \.|runway ,|heading ,|\(\)")


@dataclass
class Report:
    airports: int = 0
    checks: Counter = field(default_factory=Counter)
    failures: list[tuple[str, str, str]] = field(default_factory=list)  # (airport, check, what went wrong)
    seconds: float = 0.0

    def summary(self) -> str:
        lines = [
            f"{self.airports} airports, {sum(self.checks.values())} checks in {self.seconds:.0f} s, {len(self.failures)} failures"
        ]
        for check, count in sorted(self.checks.items()):
            failed = sum(1 for _, name, _ in self.failures if name == check)
            lines.append(f"  {check:22} {count:6} run {failed:5} failed")
        kinds = Counter((check, what.splitlines()[-1][:110]) for _, check, what in self.failures)
        for (check, what), count in kinds.most_common(25):
            where = [ident for ident, name, text in self.failures if name == check and text.splitlines()[-1][:110] == what][:5]
            lines.append(f"  x{count:<4} {check}: {what}   e.g. {' '.join(where)}")
        return "\n".join(lines)


def pick_airports(db: AirportDB, count: int, seed: int = 1) -> list[str]:
    """Half the airports with the most frequencies (the big ones), half at random from the rest that have any."""
    rows = db.db.execute("SELECT ident, COUNT(*) FROM freqs GROUP BY ident ORDER BY COUNT(*) DESC, ident").fetchall()
    idents = [ident for ident, _ in rows]
    big = idents[: count // 2]
    rest = idents[count // 2 :]
    random.Random(seed).shuffle(rest)
    return big + rest[: count - len(big)]


def _raw(airport: Airport, north_nm: float, east_nm: float, feet: float, heading: float, ground: bool = False) -> SimState:
    lat = airport.lat + north_nm / 60
    lon = wrap_lon(airport.lon + east_nm / (60 * max(math.cos(math.radians(airport.lat)), 0.05)))
    return {
        "tail_number": "N123AB", "lat": lat, "lon": lon, "on_ground": int(ground), "elevation_m": feet * 0.3048,
        "agl_m": 0.0 if ground else max(feet - airport.elev_ft, 100) * 0.3048, "groundspeed_ms": 0.0 if ground else 90.0,
        "heading_mag": heading, "heading_true": heading, "ias_kt": 0.0 if ground else 210.0, "aircraft_type": "A20N",
        "zulu_seconds": 43200.0,
    }  # fmt: skip


def sweep(db: AirportDB, idents: list[str], progress: Callable[[str], None] | None = None) -> Report:
    report = Report()
    root = db.xplane_root
    centers, navaids, navfix = CenterIndex.open(root), NavaidNames(root), open_navfix(root)
    airspace, airways = open_airspace(root), open_airways(root)
    started = time.perf_counter()

    def new_engine(seed: int) -> Engine:
        return Engine(db, seed=seed, centers=centers, navaids=navaids, navfix=navfix, airspace=airspace, airways=airways)

    def check[Found](ident: str, name: str, action: Callable[[], Found]) -> Found | None:
        report.checks[name] += 1
        try:
            return action()
        except Exception:
            report.failures.append((ident, name, traceback.format_exc(limit=4).strip()))
            return None

    def said(ident: str, name: str, reply: Reply | str | None) -> None:
        text = (reply.text if isinstance(reply, Reply) else reply) or ""
        if text and BAD_TEXT.search(text):
            report.failures.append((ident, name, f"reads wrong: {text}"))

    for number, ident in enumerate(idents):
        found_airport = check(ident, "airport", lambda: db.airport(ident))
        if found_airport is None or not found_airport.runways:
            continue
        airport: Airport = found_airport
        report.airports += 1
        if progress and number % 50 == 0:
            progress(f"{number}/{len(idents)} {ident}")
        rng = random.Random(ident)
        wind = rng.choice(WINDS)
        weather = Weather(wind_dir_true=wind, wind_kt=9, clouds=[Cloud(0.4, 3500)], qnh_hpa=1009)
        issue = Issue("K", weather, 43200.0)
        for direction in WINDS:
            check(ident, "runways in use", lambda: runways_in_use(airport, direction, 12) or 1 / 0)
        said(ident, "atis", check(ident, "atis", lambda: compose(airport, weather, "K", 43200.0, 0.0)))

        engine = new_engine(1)
        drawn = check(ident, "map", lambda: json.loads(json.dumps(engine.chart(ident))))
        if drawn is not None and not all(math.isfinite(value) and abs(value) < 30_000 for value in drawn["bounds"]):
            report.failures.append((ident, "map", f"bounds {drawn['bounds']}"))
        found_procedures = check(ident, "procedures", lambda: engine.procedures(ident))
        active = runways_in_use(airport, wind, 9)
        if found_procedures is not None:
            procedures: Procedures = found_procedures
            for kind, table in (("SID", procedures.sids), ("STAR", procedures.stars)):
                for procedure in list(table.values())[:5]:
                    route = sorted(procedure.end_fixes() | procedure.start_fixes())
                    for runway in active[:2]:
                        check(ident, f"{kind} legs", lambda: procedure.chain(kind, runway, route))
                        build = restrictions.build_sid if kind == "SID" else restrictions.build
                        check(
                            ident,
                            f"{kind} restrictions",
                            lambda: build(engine, procedure, airport, runway, route),
                        )
                    said(
                        ident,
                        f"{kind} name",
                        check(ident, f"{kind} name", lambda: spoken_name(procedure, navaids, airport.lat, airport.lon)),
                    )
            for runway in active[:2]:
                approach = check(ident, "approach", lambda: choose_approach(procedures, runway))
                if approach is not None:
                    check(ident, "approach fixes", approach.initial_fixes)

        found_network = check(ident, "taxi network", lambda: engine.network(airport))
        if found_network is not None and found_network.usable and found_network.parking:
            network: TaxiNetwork = found_network
            for stand in rng.sample(network.parking, min(2, len(network.parking))):
                for runway in active[:2]:
                    check(
                        ident,
                        "taxi route",
                        lambda: route_to_runway(network, stand.lat, stand.lon, runway, engine._threshold(airport, runway)),
                    )
                check(ident, "taxi to stand", lambda: route_to_point(network, airport.lat, airport.lon, (stand.lat, stand.lon)))
            check(ident, "stand", lambda: assign_stand(network, "jets", "BAW", (airport.lat, airport.lon), rng))
        check(ident, "zone", lambda: vfr.zone(engine, airport))
        for runway in active[:1]:
            check(ident, "circuit", lambda: vfr.pattern_side(engine, airport, runway))

        # A departure and an arrival through whatever stations the airport has, IFR then VFR.
        far = db.airport("EGLL" if ident != "EGLL" else "LFPG")
        stations = {
            kind: works
            for kind in ("delivery", "ground", "tower", "approach", "departure", "unicom")
            if (works := db.station_of(airport, kind)) is not None
        }
        parked = _raw(airport, 0.0, 0.0, airport.elev_ft, 0.0, ground=True)
        if found_network is not None and found_network.parking:
            stand = found_network.parking[0]
            parked["lat"], parked["lon"] = stand.lat, stand.lon
        for rules in ("IFR", "VFR"):
            engine = new_engine(2)
            if rules == "IFR" and far is not None:
                engine.set_plan(FlightPlan(ident, far.ident, [], 34000, callsign="BAW123"))
            for kind in ("delivery", "ground", "tower", "unicom"):
                if kind not in stations:
                    continue
                station = stations[kind]
                for name in (
                    "request_clearance",
                    "request_pushback",
                    "request_taxi",
                    "request_progressive",
                    "ready_for_departure",
                ):
                    intent = Intent(name, flight_rules=rules)
                    reply = check(ident, f"{rules} ground calls", lambda: engine.handle(intent, station, issue, parked, 0.0))
                    said(ident, f"{rules} ground calls", reply)
                    engine.flight.pending = None
                    check(ident, "suggestions", lambda: engine.suggestions(station, issue, parked))
                    said(ident, "unprompted", check(ident, "unprompted", lambda: engine.tick(station, issue, parked)))
            airborne = new_engine(3)
            airborne.flight.has_been_airborne = True
            if rules == "IFR" and far is not None:
                airborne.set_plan(FlightPlan(far.ident, ident, [], 34000, callsign="BAW123"))
                airborne.flight.origin_ident, airborne.flight.rules, airborne.flight.cleared_ft = far.ident, "IFR", 9000
            for kind in ("approach", "tower", "unicom"):
                if kind not in stations:
                    continue
                station = stations[kind]
                for north, east, feet, heading, name in (
                    (-28.0, 6.0, airport.elev_ft + 8000, 350.0, "check_in"),
                    (-20.0, 6.0, airport.elev_ft + 6000, 350.0, "inbound"),
                    (-12.0, 8.0, airport.elev_ft + 4000, 350.0, "request_visual"),
                    (-6.0, 3.0, airport.elev_ft + 2500, 340.0, "position_report"),
                    (-3.0, 0.5, airport.elev_ft + 1000, 0.0, "going_around"),
                    (-9.0, -4.0, airport.elev_ft + 2500, 60.0, "request_transit"),
                ):
                    raw = _raw(airport, north, east, feet, heading)
                    intent = Intent(name, flight_rules=rules, position="final" if name == "position_report" else None)
                    reply = check(ident, f"{rules} air calls", lambda: airborne.handle(intent, station, issue, raw, 0.0))
                    said(ident, f"{rules} air calls", reply)
                    airborne.flight.pending = None
                    said(ident, "unprompted", check(ident, "unprompted", lambda: airborne.tick(station, issue, raw)))
                    airborne.flight.pending = None
                    check(ident, "suggestions", lambda: airborne.suggestions(station, issue, raw))
                    check(ident, "summary", airborne.summary)
        for station in stations.values():
            found = check(ident, "chatter", lambda: chatter.exchange(station, issue, engine, rng, "Speedbird one two three"))
            if found:
                said(ident, "chatter", found[1])
                said(ident, "chatter", found[2])
    report.seconds = time.perf_counter() - started
    return report


def route_names(plan: FlightPlan) -> list[str]:
    return route_fixes(plan.route)
