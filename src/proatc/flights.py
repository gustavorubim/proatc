"""Whole flights, anywhere in the world, on this machine's X-Plane data: `proatc verify-flights`.

Unit tests hand the engine the station they mean. A real flight does not: the station is whatever
answers on the tuned frequency where the aircraft is, and that is where flights have gone wrong
(a centre that fell silent at its boundary, a neighbouring airport's approach controller answering,
a runway whose approach was never found). This flies hundreds of flights the way the radio loop and a
copilot do, and checks what must hold on every one of them:

- once in contact, never more than a few miles with nobody on the tuned frequency;
- the flight is sent to the destination's own approach or tower, and that controller sets up the arrival;
- no centre sends the flight to another centre a few miles from the airport;
- no bouncing between the same controllers;
- no sentence with a hole in it, and no exception.

`fly_full` flies the whole flight instead, from a stand at the origin to a stand at the destination: see
`GateToGate` below.
"""

from __future__ import annotations

import math
import os
import random
import re
import time
import traceback
import zlib
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import partial
from multiprocessing import get_context
from typing import TYPE_CHECKING

from . import flown, heard, ifr, restrictions, vfr
from . import phraseology as say
from .airways import open_airways
from .atis import Issue
from .centers import CenterIndex, oceanic
from .engine import ON_RUNWAY_NM, RUNWAY_END_NM, Engine
from .flightplan import FlightPlan
from .intents import Intent
from .navdata import AirportDB, bearing, distance_nm, end_key, wrap_lon
from .navfix import open_navfix
from .procedures import NavaidNames, arrival_to_runway, route_fixes
from .radio import current_station
from .replychecks import ReplyWatch
from .taxi import ON_CENTRELINE_M
from .vectors import locate
from .verify import BAD_TEXT, Report
from .vfr import INFORMATION
from .weather import Cloud, Weather

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any

    from .arrivalplan import Plan
    from .centers import AnyStation
    from .engine import Reply
    from .navdata import Airport, Station
    from .simstate import SimState
    from .taxi import TaxiNetwork
    from .vectors import Position

SPEED_MS = 230.0
WEATHER = Weather(wind_dir_true=270, wind_kt=9, clouds=[Cloud(0.4, 3500)], qnh_hpa=1009)
SILENT_MILES = 6  # this long with nobody on the tuned frequency, after first contact, is a fault
UNWORKED_ABOVE_FT = 10000  # miles flown above this with no controller are counted (`unworked_nm`)
TOO_MANY_HANDOFFS = 14
CLOSE_IN_NM = 30
BOUNCE_WITHIN_NM = 60  # sent to the same controller twice within this distance


def pick_flights(db: AirportDB, count: int | None, seed: int = 1, towered: bool = False) -> list[tuple[str, str]]:
    """Pairs of airports that have a tower or an approach controller, 120 to 1,200 miles apart, worldwide. With
    `towered`, both have a tower that controls traffic (not an information service), to start and end on the ground.
    One flight from each such airport, in an order drawn from `seed`; `count` None: from every one of them. A smaller
    count gives the first flights of the larger, so a sweep of 1,000 is the start of a sweep of every airport."""
    rows = db.db.execute(
        "SELECT a.ident, a.lat, a.lon, f.kind, f.label FROM airports a JOIN freqs f ON f.ident = a.ident "
        "WHERE f.kind IN ('tower', 'approach') ORDER BY a.ident, f.rowid"
    ).fetchall()
    usable = (lambda kind, label: kind == "tower" and not INFORMATION.search(label or "")) if towered else (lambda *_: True)
    rows = list({ident: (ident, lat, lon) for ident, lat, lon, kind, label in rows if usable(kind, label)}.values())
    rng = random.Random(seed)
    rng.shuffle(rows)
    pairs: list[tuple[str, str]] = []
    for ident, lat, lon in rows:
        if count is not None and len(pairs) >= count:
            break
        for _ in range(30):
            other, other_lat, other_lon = rng.choice(rows)
            if other != ident and 120 <= distance_nm(lat, lon, other_lat, other_lon) <= 1200:
                pairs.append((ident, other))
                break
    return pairs


def shared_data(db: AirportDB) -> dict:
    """What every engine of a sweep shares: read once."""
    root = db.xplane_root
    db.centers = CenterIndex.open(root)
    return {"centers": db.centers, "navaids": NavaidNames(root), "navfix": open_navfix(root), "airways": open_airways(root)}


def _known(db: AirportDB, ident: str) -> Airport:
    airport = db.airport(ident)
    assert airport is not None, f"{ident} is not in X-Plane's data"
    return airport


def fly(db: AirportDB, shared: dict, origin_ident: str, destination_ident: str) -> tuple[list[tuple[str, str]], list[str]]:
    """One flight from the climb to the destination controller's first instruction.

    Each hand-off is tuned and checked in on, as a copilot does. Returns (problems as (kind, detail),
    the radio work as lines of text)."""
    origin, destination = _known(db, origin_ident), _known(db, destination_ident)
    engine = Engine(db, seed=1, **shared)
    total = distance_nm(origin.lat, origin.lon, destination.lat, destination.lon)
    cruise = 36000 if total > 300 else 24000 if total > 160 else 12000
    engine.set_plan(FlightPlan(origin_ident, destination_ident, [], cruise))
    engine.flight.has_been_airborne, engine.flight.origin_ident = True, origin_ident
    heading = bearing(origin.lat, origin.lon, destination.lat, destination.lon)
    problems: list[tuple[str, str]] = []
    said: list[str] = []
    khz: int | None = None
    feet, silent, handoffs, in_contact = float(cruise), 0, 0, False
    sent_to: Counter = Counter()
    last_sent: dict[str, float] = {}
    # The short way round: from Alaska (-163) to Anadyr (+177) is 20 degrees west across the date line, not
    # 340 east over Canada, Iceland and Russia while the heading and the distance are the short way's.
    lon_change = wrap_lon(destination.lon - origin.lon)
    for step in range(int(min(40.0, total * 0.25)), int(total) - 3):
        part = step / total
        lat = origin.lat + (destination.lat - origin.lat) * part
        lon = wrap_lon(origin.lon + lon_change * part)
        remaining = total - step
        cleared = engine.flight.cleared_ft or cruise
        feet = max(cleared, feet - 320) if feet > cleared else feet
        raw: SimState = {
            "tail_number": "N123AB", "lat": lat, "lon": lon, "on_ground": 0, "elevation_m": feet * 0.3048,
            "agl_m": max(feet - destination.elev_ft, 500) * 0.3048, "groundspeed_ms": SPEED_MS, "heading_true": heading,
            "heading_mag": heading, "ias_kt": 280.0 if feet > 12000 else 240.0, "aircraft_type": "A20N", "zulu_seconds": 43200.0,
        }  # fmt: skip
        if khz is None:
            # First contact: the centre for where the aircraft is. Where the data has none, nobody is called
            # until the destination is in range, as a pilot would do from the frequency list.
            here = engine.centers.at(lat, lon, feet) if engine.centers else None
            if engine.centers and here and here.freqs_khz:
                khz = engine.centers.station_for(here, (lat, lon, feet), db).khz
            elif remaining <= 45:
                # Tuned from the chart: the engine is not told who should answer.
                khz = _listed_khz(db, destination, "approach", lat, lon) or _listed_khz(db, destination, "tower", lat, lon)
                if not khz:
                    return problems, said
            else:
                continue
        raw["com1_khz"] = khz
        _, station = current_station(db, raw)
        if station is None:
            silent += 1
            if silent == SILENT_MILES and in_contact:
                here = engine.centers.at(lat, lon, feet) if engine.centers else None
                if here and here.freqs_khz and not engine.flight.told_approach:
                    # There is a centre for this airspace and the flight was never sent to it.
                    problems.append(
                        ("left on a dead frequency", f"{khz / 1000:.3f}, {remaining:.0f} NM out, in {here.name}'s airspace")
                    )
                elif engine.flight.told_approach:
                    problems.append(("sent to a frequency nobody answers on", f"{khz / 1000:.3f}, {remaining:.0f} NM out"))
                # Otherwise the sim's data has no centre here. The pilot looks for the next one, as from the side panel.
                khz, in_contact = None, False
            continue
        silent = 0
        reply = None
        issue = Issue("K", WEATHER, 43200.0) if station.airport is not None else None
        if station.key not in engine.flight.contacted:
            reply = engine.handle(Intent("check_in"), station, issue, raw, 0.0)
            in_contact = True
        reply = reply or engine.tick(station, issue, raw)
        if station.airport is not None and station.airport.ident != destination_ident and engine.flight.arrival is not None:
            problems.append(
                ("vectored to another airport", f"{station.callsign} of {station.airport.ident} for {destination_ident}")
            )
            return problems, said
        if station.airport is not None and station.airport.ident == destination_ident:
            # The destination's controller: it must have something to say, and set up the arrival.
            said.append(f"{remaining:5.0f} NM FL{feet / 100:03.0f} {station.callsign}: {reply.text if reply else '(nothing)'}")
            if reply is None or not reply.text:
                problems.append(("the destination's controller gave no instruction", station.callsign))
            elif BAD_TEXT.search(reply.text):
                problems.append(("reads wrong", reply.text))
            elif station.kind in ("approach", "departure") and engine.flight.arrival is None:
                problems.append(("approach did not set up the arrival", f"{station.callsign}: {reply.text[:90]}"))
            return problems, said
        if reply is None or not reply.text:
            continue
        said.append(f"{remaining:5.0f} NM FL{feet / 100:03.0f} {station.callsign}: {reply.text}")
        if BAD_TEXT.search(reply.text):
            problems.append(("reads wrong", reply.text))
        engine.flight.pending = None
        if "altitude" in reply.expect:
            engine.flight.cleared_ft = reply.expect["altitude"]
        if "frequency" in reply.expect:
            handoffs += 1
            khz = round(float(reply.expect["frequency"]) * 1000)
            to = reply.text.split("contact ", 1)[-1]
            sent_to[to] += 1
            if not engine.flight.told_approach and remaining < CLOSE_IN_NM:
                problems.append(("sent to another centre close in", f"{to}, {remaining:.0f} NM out"))
            again_soon = to in last_sent and last_sent[to] - remaining < BOUNCE_WITHIN_NM
            last_sent[to] = remaining
            if handoffs > TOO_MANY_HANDOFFS or again_soon:
                problems.append(("bounced between controllers", "; ".join(f"{name} x{n}" for name, n in sent_to.most_common(3))))
                return problems, said
    if in_contact and khz and (engine._handoff(destination, "approach") or engine._handoff(destination, "tower")):
        problems.append(("never reached the destination's controller", f"last tuned {khz / 1000:.3f}"))
    return problems, said


PROGRESS_EVERY = 25  # flights


def how_far(done: int, total: int, problems: int, seconds: float) -> str:
    """'250 of 1000 flights (25%), 2 with a problem, about 6 min left'."""
    left = seconds / done * (total - done)
    ahead = "done" if done == total else f"about {math.ceil(left / 60)} min left" if left > 60 else "under a minute left"
    return f"{done} of {total} flights ({100 * done // total}%), {problems} with a problem, {ahead}"


def sweep_flights(db: AirportDB, pairs: list[tuple[str, str]], progress: Callable | None = None, workers: int = 1) -> Report:
    """Fly each pair and collect what broke, in the same shape of report as the airport sweep. `workers`: see
    `flights_flown`."""
    report = Report()
    started = time.perf_counter()
    outcomes = flights_flown(db, pairs, partial(_caught, fly), workers)
    for number, (origin, destination, outcome) in enumerate(outcomes):
        if progress and number and number % PROGRESS_EVERY == 0:
            failed = len({name for name, _, _ in report.failures})
            progress(how_far(number, len(pairs), failed, time.perf_counter() - started))
        report.airports += 1
        report.checks["flight"] += 1
        name = f"{origin}-{destination}"
        if isinstance(outcome, str):
            report.failures.append((name, "flight", outcome))
            continue
        for kind, detail in outcome[0]:
            report.failures.append((name, "flight", f"{kind}: {detail}"))
    report.seconds = time.perf_counter() - started
    return report


def _caught(fly: Callable, db: AirportDB, shared: dict, origin: str, destination: str) -> tuple | str:
    """`fly`, or the end of the traceback of what it raised."""
    try:
        return fly(db, shared, origin, destination)
    except Exception:
        return traceback.format_exc(limit=5).strip()


def default_workers() -> int:
    """Flights flown at once when the sweep is not told: one a core, less two for the rest of the machine."""
    return max(1, (os.cpu_count() or 1) - 2)


def flights_flown(
    db: AirportDB, pairs: list[tuple[str, str]], fly: Callable, workers: int = 1, share: Callable | None = None
) -> Iterator:
    """(origin, destination, what `fly(db, shared, origin, destination)` returned) for each pair, in the order of
    `pairs`, flown `workers` at once (`in_parallel`)."""
    outcomes = in_parallel(db, pairs, partial(_between, fly), workers, share)
    for (origin, destination), outcome in zip(pairs, outcomes, strict=True):
        yield origin, destination, outcome


def _between(fly: Callable, db: AirportDB, shared: dict, pair: tuple[str, str]) -> tuple:
    return fly(db, shared, *pair)


def in_parallel(db: AirportDB, items: list, work: Callable, workers: int = 1, share: Callable | None = None) -> Iterator:
    """What `work(db, shared, item)` returned for each item, in the order of `items`. With `workers` above one the
    items are worked that many at once, each process with its own connection to the index and its own `shared_data`:
    a flight starts afresh (`Engine` forgets the last one's stations), so a flight flies the same in any process and
    in any order. `work` must then be a module's function, or a `functools.partial` of one, and so must `share`:
    what reads the data the flights share (`shared_data`)."""
    share = share or shared_data
    workers = min(workers, len(items))
    if workers <= 1:
        shared = share(db)
        for item in items:
            yield work(db, shared, item)
        return
    context = get_context("spawn")  # the same start on every system: nothing of this process's state is carried
    with ProcessPoolExecutor(workers, mp_context=context, initializer=_start_worker, initargs=(db.path, work, share)) as pool:
        yield from pool.map(_work_in_worker, items, chunksize=1)


_WORKER: dict = {}  # in a worker process of `in_parallel`: its index, shared data and work


def _start_worker(path: Any, work: Any, share: Any) -> None:
    db = AirportDB(path)
    _WORKER.update(db=db, shared=share(db), work=work)


def _work_in_worker(item: Any) -> Any:
    return _WORKER["work"](_WORKER["db"], _WORKER["shared"], item)


# ---- gate to gate -----------------------------------------------------------------------------------------------
#
# `fly` starts in the climb and stops at the destination controller's first instruction. `fly_full` flies the whole
# flight, from a stand at the origin to a stand at the destination, as a competent pilot with a copilot would: the
# engine's suggested calls are the menu, every instruction is read back with the "Read back" call, every hand-off is
# tuned and checked in on, and the aircraft does what it was told. The aircraft is a simple kinematic model: it moves
# along its heading at a plausible speed, turns at rate one, and climbs or descends toward its cleared level.

GROUND_STEP_S = 2.0
AIR_STEP_S = 4.0
CRUISE_STEP_S = 8.0  # high and far from both airports: nothing there needs a finer step
TAXI_KT = 18.0
TURN_DEG_S = 3.0  # a rate one turn
ROTATE_KT = 150.0
LANDING_KT = 140.0
VACATED_NM = 0.03  # this far from a runway's centreline is off it (small fields have taxiways 45 m away)
HOLD_SHORT_NM = 0.05  # where the pilot stops short of a runway: inside the engine's "holding short", outside "on it"
WAYPOINT_NM = 2.0  # a waypoint this close is passed
CAPTURE_NM = 0.6  # the final approach course is captured this close to it
OWN_FINAL_NM = 8.0  # without radar vectors, the pilot joins final this far out
OWN_TURN_NM = 3.0  # and to turn back onto it, first goes this far out to the side
REPORT_FINAL_NM = 6.0
GLIDE_FT_PER_NM = 318.0  # three degrees
TOO_MANY_VECTORS = 12
ASKS = ("Request short approach", "Request normal speed")  # what a pilot who asks asks for, when it is offered
STAR_DETOUR_NM = 30.0  # an arrival is filed when its first waypoint is no further out of the way than this
STAR_DETOUR_SHARE = 0.25  # or than this share of the flight, whichever is more
STAR_BEFORE_NM = 40.0  # and when that waypoint is this far from the origin at least
STREAM_GAP_NM = 5.0  # between the aircraft of a stream on final: two minutes apart at the speed they fly
STREAM_KT = 140.0
STREAM_LANDS_NM = 0.5  # this close to the threshold an aircraft of the stream has landed, and is gone
ARRIVAL_FLOWN_NM = 5.0  # with no more of its arrival left than this, a flight may be given a heading
ARRIVAL_TOO_LONG_NM = 150.0  # flown with the destination's controllers without reaching final
HANDED_BY_NM = 20.0  # this close and still not with the destination's own controller
NOT_VACATED_S = 120.0
STUCK_S = 1800.0  # this long in one stage on the ground
STAND_NM = 0.15  # a taxi route to a stand must end this close to it
RECENT = 5  # lines of radio work given with a problem
JOIN_NM = 8  # flying an approach from its initial fix, the pilot joins final this far out
# Winds a flight may have, (from, knots): light, a strong crosswind for most runways, a tailwind for others.
WINDS = ((270, 9), (90, 14), (200, 30), (330, 22), (45, 18), (160, 25))
AIRCRAFT = "A20N"  # the type every flight says it is, unless told otherwise
DESCENT_FPM = 2500.0  # the model pilot comes down at this rate: at once, and as steeply as an airliner can
# ...and the rate a jet comes down at below 10,000 ft, at 250 knots or less, when nothing hurries it. The sweeps keep
# the steep one, which reaches every level early and so meets the floors first; beside real flights (`realcheck.py`)
# the pilot flies this one, or it would wait level at every step where a real aircraft is still coming down.
JET_LOW_FPM = 1500.0
# The rate a real jet comes down at while it is coming down, by its height above the destination: (from ft, ft a
# minute). Medians of 740,000 stretches of real US jet arrivals between their level-offs (adsb.lol, five days): about
# 250 to 290 ft a track mile at every height, more feet a minute up high only because it is faster there. Beside real
# flights (`realcheck.py`) the pilot comes down at these rates, as a real one reaches a level when a real one would.
JET_DESCENT_FPM = ((26000, 2150), (18000, 1900), (12000, 1700), (9000, 1300), (6000, 1200), (3000, 1050), (0, 900))


def jet_descent_fpm(above_ft: float) -> float:
    """A real jet's rate down at this height above the destination (`JET_DESCENT_FPM`)."""
    return next((fpm for floor, fpm in JET_DESCENT_FPM if above_ft >= floor), JET_DESCENT_FPM[-1][1])


# `--aircraft mixed`: one of these for each flight, by its city pair, so the rules that read the type (the runway
# an aircraft needs, its stand) meet a heavy, a new narrowbody, a turboprop, a business jet and a light single. The
# model aircraft flies the same whatever it says it is: only what the controllers are told changes.
MIXED_AIRCRAFT = ("A20N", "B77W", "B38M", "AT76", "C25C", "C172")


# Events by which a controller says the pilot did something wrong. A pilot that does as told should hear none.
def misheard(expect: dict) -> list[tuple[str, object]]:
    """Each item to read back with another value than was given: what the pilot said is then wrong."""
    wrong: list[tuple[str, object]] = []
    for key, value in expect.items():
        if key in ("runway", "hold_short", "crossing"):
            wrong.append((key, "17C" if "17C" not in str(value) else "05"))
        elif key == "squawk":
            wrong.append((key, "0000" if value != "0000" else "7777"))
        elif key in ("altitude", "speed", "qnh", "frequency", "heading"):
            step = {"altitude": 1000, "speed": 10, "heading": 10, "frequency": 0.025, "qnh": 0.01 if float(value) < 100 else 1}[
                key
            ]
            changed = float(value) + step
            wrong.append((key, f"{changed:.3f}" if isinstance(value, str) else changed))
    return wrong


COMPLAINTS = ("readback_missed", "readback_incomplete", "level_bust", "heading_not_flown", "off_route",
              "runway_incursion", "low_altitude", "restriction_missed")  # fmt: skip


@dataclass
class Aircraft:
    lat: float
    lon: float
    feet: float
    heading: float  # true: the flight is flown with no magnetic variation
    knots: float = 0.0  # ground speed
    on_ground: bool = True
    vs_fpm: float = 0.0


def _moved(lat: float, lon: float, heading: float, miles: float) -> tuple[float, float]:
    track = math.radians(heading)
    east = miles / 60 * math.sin(track) / max(math.cos(math.radians(lat)), 0.05)
    return lat + miles / 60 * math.cos(track), wrap_lon(lon + east)  # across the date line, -181 is 179


def _turned(current: float, wanted: float, most: float) -> float:
    change = (wanted - current + 180) % 360 - 180
    return (current + max(-most, min(most, change))) % 360


def _runway_course(airport: Airport, ident: str | None) -> float | None:
    return next((heading for runway in airport.runways for end, heading in runway.ends() if end == ident), None)


def _on_centreline(threshold: tuple[float, float], course: float, miles_out: float) -> tuple[float, float]:
    return _moved(*threshold, (course + 180) % 360, miles_out)


def _listed_khz(db: AirportDB, airport: Airport, kind: str, lat: float, lon: float) -> int | None:
    """The frequency a pilot reads off the chart for this airport's station of this kind (the sector for where the
    aircraft is): tuned by hand, which tells the engine nothing about who should answer."""
    station = db.station_of(airport, kind, bearing(airport.lat, airport.lon, lat, lon))
    return station.khz if station else None


DIGIT_WORDS = {word: str(number) for number, word in enumerate(say.DIGITS)}
SPOKEN_NUMBER = r"((?:(?:zero|one|two|three|four|five|six|seven|eight|niner) ?)+)"


def _number(words: str) -> int:
    return int("".join(DIGIT_WORDS[word] for word in words.split()))


def _runway_said(text: str, airport: Airport, lead: str) -> str | None:
    """The runway of this airport named in `text` right after `lead` ("approach runway", "cleared to land"...)."""
    found = []
    for end in (end for runway in airport.runways for end in (runway.end1, runway.end2)):
        match = re.search(rf"\b{lead} {say.runway(end)}\b(?! (?:left|right|center)\b)", text)
        if match:
            found.append((match.start(), -len(say.runway(end)), end))
    return min(found)[2] if found else None  # the first one named


def _weathers(origin: str, destination: str) -> tuple[Weather, Weather | None]:
    """The wind for this flight, and for one flight in three a different wind from the middle of the flight on: so
    runway choice is flown in crosswinds, tailwinds and a change of runway, not only in one wind."""
    pick = zlib.crc32(f"{origin}-{destination}".encode())
    first = WINDS[pick % len(WINDS)]
    second = WINDS[(pick // len(WINDS)) % len(WINDS)] if pick % 3 == 0 else None
    weather = lambda wind: Weather(wind_dir_true=wind[0], wind_kt=wind[1], clouds=[Cloud(0.4, 3500)], qnh_hpa=1009)  # noqa: E731
    return weather(first), (weather(second) if second and second != first else None)


def _main_taxiways(network: TaxiNetwork) -> set[int]:
    """The nodes of the largest group of taxiways connected to each other."""
    seen: set[int] = set()
    best: set[int] = set()
    for first in network.taxi_nodes():
        if first in seen:
            continue
        group, stack = set(), [first]
        while stack:
            node = stack.pop()
            if node not in group:
                group.add(node)
                stack += [edge.to for edge in network.both_ways.get(node, []) if not edge.runway]
        seen |= group
        best = max(best, group, key=len)
    return best


class GateToGate:
    """One flight from a stand at the origin to a stand at the destination. `run()` gives (problems, transcript).

    The pilot acts on what it hears: headings, levels, speeds, the approach, the runways and the frequencies come from
    the controllers' words and the readback items, never from the engine's state. It tunes by frequency, from what
    it was told or from the chart, and reads charts for what a pilot has them for (taxi route on the map, the fixes of
    an approach, the minimum safe altitudes). A problem is (kind, detail); the detail names the stage of the flight
    and ends with the last radio work."""

    def __init__(
        self, db: AirportDB, shared: dict, origin_ident: str, destination_ident: str, seed: int = 1, asks: bool = False,
        stream: int = 0, stars: bool = False, aircraft: str = AIRCRAFT, cruise: int | None = None,
        route: list[str] | None = None, wind: tuple[float, float] | None = None, low_fpm: float | None = None,
        jet: bool = False,
    ) -> None:  # fmt: skip
        """`aircraft`: the ICAO type the flight says it is ("mixed": one of several, by the city pair). `cruise`,
        `route` ([first waypoint, arrival]) and `wind` ((from, knots), the same for the whole flight) fly one given
        flight instead of the sweep's own: `proatc bench-real`. `jet`: the pilot comes down at a real jet's rates
        (`JET_DESCENT_FPM`), not at `DESCENT_FPM` all the way. `low_fpm`: the rate down below 10,000 ft, either way."""
        self.db = db
        self.low_fpm, self.jet = low_fpm, jet
        pair = f"{origin_ident}-{destination_ident}"
        self.aircraft = MIXED_AIRCRAFT[zlib.crc32(pair.encode()) % len(MIXED_AIRCRAFT)] if aircraft == "mixed" else aircraft
        # A flight that files an arrival (STAR) where the destination has one from its side, and flies it as
        # published, to the runway it is told to expect, until it is given a heading.
        self.stars = stars
        self.star_seen: list[tuple[float, float]] | None = None
        # A sky that is not empty: this many aircraft kept on final for the runway the arrival is vectored to.
        self.stream, self.stream_t = stream, 0.0
        self.stream_nm: list[float] | None = None
        # A pilot who asks: for a short approach and for normal speed, once each, when the engine offers the call.
        self.asks = ASKS if asks else ()
        self.asked: set[str] = set()
        self.origin, self.destination = _known(db, origin_ident), _known(db, destination_ident)
        self.t = 0.0
        # The seed decides what differs from one flight to the next: the squawk, the stand, where final is joined
        # and where the arrival is slowed down. The same seed flies the same flight.
        self.engine = Engine(db, seed=seed, clock=lambda: self.t, **shared)
        self.total = distance_nm(self.origin.lat, self.origin.lon, self.destination.lat, self.destination.lon)
        self.cruise = cruise or (36000 if self.total > 300 else 24000 if self.total > 160 else 12000)
        route = list(route) if route else self._star_route() if stars else []
        self.stars = self.stars or bool(route)  # a route given is an arrival filed
        self.filed = route
        self.engine.set_plan(FlightPlan(origin_ident, destination_ident, route, self.cruise, star=route[1] if route else None))
        self.first_weather, self.second_weather = _weathers(origin_ident, destination_ident)
        if wind is not None:
            given = Weather(wind_dir_true=wind[0], wind_kt=wind[1], clouds=[Cloud(0.4, 3500)], qnh_hpa=1009)
            self.first_weather, self.second_weather = given, None
        self.problems: list[tuple[str, str]] = []
        self.said: list[str] = []
        self.stage, self.stage_since = "clearance", 0.0  # what the pilot is doing: see _next_call
        self.stopped = False
        self.step = GROUND_STEP_S
        self.khz: int | None = None
        self.station: AnyStation | None = None  # the last station that answered
        self.handed_to = ""  # the station named in the last hand-off, until somebody answers
        self.cleared: float | None = None  # the level read back last
        self.speed_kt: float | None = None  # the last speed limit given
        # ("path", points) on the ground; ("route", points), ("heading", h), ("intercept", h), ("procedure", points),
        # ("own", None) or ("final", None) in the air
        self.lateral: tuple = ("hold", None)
        self.holding_short: str | None = None  # the runway ("09R/27L") the aircraft is stopped short of
        self.hold_short_said: set[str] = set()  # runways the controller said to hold short of
        self.crossing_cleared: set[str] = set()  # runways the controller cleared it to cross
        self.departure_runway: str | None = None  # as said in the taxi clearance
        self.takeoff_cleared = False
        self.backtrack_in: bool | str = False  # told to backtrack after landing (via the taxiway said): once stopped
        self.backtrack_said: bool | str = False
        self.approach_runway: str | None = None  # the runway of the approach it was cleared for, as said
        self.landing_runway: str | None = None  # the runway it is to land on, as said (a circling runway, say)
        self.expected_runway: str | None = None  # "expect ... approach runway X"
        self.landing_cleared: str | None = None
        self.turned_out = False  # flying its own approach, it has gone out to turn back in
        self.past_iaf = False  # cleared via an initial approach fix, and past it: down the procedure's profile
        self.iaf: tuple[float, float] | None = None  # that fix
        # "Descend via the arrival": (waypoint, lowest, highest) as the arrival publishes them, to the initial fix.
        self.windows: list[tuple[tuple[float, float], float | None, float | None]] = []
        self.side: str | None = None  # side of the final approach course while intercepting it
        self.silent_nm = 0.0
        # Miles flown in the climb, cruise or descent (above UNWORKED_ABOVE_FT) with nobody answering on the radio:
        # where the sim's data has no controller, or one the engine did not load (Sweden and Norway through 0.47.0,
        # a whole country silent and never counted as a problem).
        self.unworked_nm = 0.0
        self.in_contact = False
        self.vectors = 0
        self.arrival_nm = 0.0
        self.stopped_at: float | None = None  # when the landing roll ended
        self.seen_kinds: set[tuple[str, str]] = set()
        # What the flight looked like, for the measures (`flown.py`): none of it changes what the pilot does.
        self.track: list[tuple[float, float, float]] = []  # (seconds, feet, miles flown) while airborne
        self.planned: list[tuple[float, float]] = []  # (miles flown, the plan's miles to run) at each new plan
        self._plan_seen: Plan | None = None
        self.flown_nm = 0.0
        # (kind of station, feet when said, level given, level held before, seconds)
        self.descents: list[tuple[str, float, float, float, float]] = []
        self.joined: tuple[float, float] | None = None  # (miles out, feet) where final was joined
        self.above_path_ft: float | None = None  # above a three degree path when cleared for the approach
        self.cleared_now: float | None = None  # the level in the instruction being followed
        self.crossing: float | None = None  # and one to cross the approach's first fix at, when to go down being ours
        self.spoken: set[tuple] = set()  # calls whose words have been read once (_said_aloud)
        self.high_said = 0  # "you appear well above the glide path"
        self.landed = False
        self.plane = self._parked_at_origin()
        self.watch = ReplyWatch(self.engine, self.problem, self._ground_airport)  # between the pilot and the controllers

    def _star_route(self) -> list[str]:
        """The arrival to file, as ['first waypoint', 'its name']: the one that starts least out of the flight's
        way. None is filed where the destination has none, or none that begins on this flight's side of it."""
        navfix = self.engine.navfix
        if not navfix:
            return []
        found = []
        for star in self.engine.procedures(self.destination.ident).stars.values():
            for fix in star.start_fixes():
                place = navfix.position(fix, self.destination.lat, self.destination.lon, 300)
                if place is None:
                    continue
                out = distance_nm(self.origin.lat, self.origin.lon, *place)
                detour = out + distance_nm(*place, self.destination.lat, self.destination.lon) - self.total
                if out >= STAR_BEFORE_NM and detour <= max(STAR_DETOUR_NM, STAR_DETOUR_SHARE * self.total):
                    found.append((round(detour, 1), star.name, fix))
        for _, name, fix in sorted(found):
            # Filed from where the arrival begins: not from the first waypoint of its part for one runway, which
            # is half way along it (the controller then sees the flight off the arrival's first legs).
            star = self.engine.procedures(self.destination.ident).stars[name]
            laid = restrictions.named_path(self.engine, star, "STAR", self.destination, None, [fix])
            if laid and laid[0][0] == fix:
                return [fix, name]
        return []

    def _filed_route(self) -> list[tuple[float, float]]:
        """The waypoints to fly once airborne: the SID, the filed route and the arrival, then the destination. (With
        approach, a flight that has flown its arrival does not turn for the airport: see `_wanted_heading`.)"""
        flight = self.engine.flight
        points = [point for point in flight.sid_path[1:]] if flight.sid_path else []
        if not self.stars or not flight.plan or not flight.plan.star:
            return [*points, (self.destination.lat, self.destination.lon)]
        ifr._star(self.engine, self.destination)
        self.star_seen = flight.star_path
        points += [(lat, lon) for _, lat, lon in self.engine.route()]
        destination = (self.destination.lat, self.destination.lon)
        return [*points, *(point for point in flight.star_path if point not in points), destination]

    def _arrival_to_the_runway(self) -> None:
        """Told which runway to expect, the pilot flies the arrival's part for that runway from where it is."""
        path = self.engine.flight.star_path
        if not self.stars or path is self.star_seen:
            return
        same, self.star_seen = path == self.star_seen, path
        if same:
            return  # laid again as it was: nothing to fly differently (and not back to a waypoint behind)
        airport = (self.destination.lat, self.destination.lon)
        ahead = ifr.points_ahead(path, self.plane.lat, self.plane.lon) if len(path) > 1 else None
        if ahead is not None:
            self.lateral = ("route", [*ahead[1], airport])
            return
        # Not on it yet: from the waypoint it is sent direct to, or along the route to where the arrival begins.
        direct = next((n for n, fix in enumerate(self.engine.flight.star_fixes) if fix[0] == self.engine.flight.direct_to), None)
        begins = next((n for n, at in enumerate(self.lateral[1]) if path and distance_nm(at[0], at[1], *path[0]) < 1.0), None)
        if direct is not None:
            self.lateral = ("route", [*path[direct:], airport])
        elif begins is not None:
            self.lateral = ("route", [*self.lateral[1][:begins], *path, airport])

    # ---- what went wrong ------------------------------------------------------------------------------------------

    def problem(self, kind: str, detail: str, stop: bool = False) -> None:
        if (kind, detail) in self.seen_kinds:
            return
        self.seen_kinds.add((kind, detail))
        recent = "".join(f"\n      {line}" for line in self.said[-RECENT:])
        self.problems.append((kind, f"{self.stage}: {detail}{recent}"))
        self.stopped = self.stopped or stop

    def note(self, who: str, text: str) -> None:
        plane = self.plane
        where = "ground" if plane.on_ground else f"{plane.feet:,.0f} ft"
        miles = distance_nm(plane.lat, plane.lon, self.destination.lat, self.destination.lon)
        self.said.append(f"{self.stage:<12} {where:>9} {miles:5.0f} NM  {who}: {text}")

    def set_stage(self, stage: str) -> None:
        self.stage, self.stage_since = stage, self.t

    # ---- the start ------------------------------------------------------------------------------------------------

    def _parked_at_origin(self) -> Aircraft:
        """At a stand for jets when the scenery has one, else any stand, else the airport's reference point."""
        airport = self.origin
        network = self.engine.network(airport)
        stands = sorted(network.parking, key=lambda p: (p.kind != "gate", "jets" not in p.categories, p.name))
        if stands and network.usable:
            return Aircraft(stands[0].lat, stands[0].lon, airport.elev_ft, 0.0)
        return Aircraft(airport.lat, airport.lon, airport.elev_ft, 0.0)

    # ---- the loop -------------------------------------------------------------------------------------------------

    def run(self) -> tuple[list[tuple[str, str]], list[str]]:
        try:
            self._run()
        except Exception:
            self.problem("exception", traceback.format_exc(limit=6).strip(), stop=True)
        return self.problems, self.said

    def _run(self) -> None:
        first = self._first_station()
        if first is None:
            self.problem("no way forward", f"{self.origin.ident} has no delivery, ground or tower", stop=True)
            return
        self.khz = self._starts_on(first)
        limit = (self.total / 250 + 2) * 3600
        while self.stage != "parked" and not self.stopped:
            if self.t > limit:
                self.problem("no way forward", "the flight did not finish in time", stop=True)
                return
            if self.plane.on_ground and self.t - self.stage_since > STUCK_S:
                self.problem("no way forward", f"stuck on the ground ({self.stage})", stop=True)
                return
            self.step = self._step_seconds()
            self.t += self.step
            self._fly()
            if not self.stopped:
                self._radio(self._raw())
        if self.stage == "parked":
            self._check_parked()

    def _first_station(self) -> Station | None:
        """The station that gives the clearance; None: nobody to start with."""
        return next((s for s in (self.db.station_of(self.origin, k) for k in ("delivery", "ground", "tower")) if s), None)

    def _starts_on(self, first: Station) -> int:
        """The frequency the radio is on when the flight starts: the station that gives the clearance."""
        return first.khz

    def _step_seconds(self) -> float:
        plane = self.plane
        if plane.on_ground:
            return GROUND_STEP_S
        near = min(
            distance_nm(plane.lat, plane.lon, self.origin.lat, self.origin.lon),
            distance_nm(plane.lat, plane.lon, self.destination.lat, self.destination.lon),
        )
        return CRUISE_STEP_S if plane.feet > 15000 and near > 60 else AIR_STEP_S

    def _ground_elevation(self) -> float:
        plane = self.plane
        to_origin = distance_nm(plane.lat, plane.lon, self.origin.lat, self.origin.lon)
        to_destination = distance_nm(plane.lat, plane.lon, self.destination.lat, self.destination.lon)
        return self.origin.elev_ft if to_origin < to_destination else self.destination.elev_ft

    def _raw(self) -> SimState:
        plane, flight = self.plane, self.engine.flight
        raw: SimState = {
            "tail_number": "N123AB", "lat": plane.lat, "lon": plane.lon, "on_ground": int(plane.on_ground),
            "elevation_m": plane.feet * 0.3048, "agl_m": max(plane.feet - self._ground_elevation(), 0.0) * 0.3048,
            "groundspeed_ms": plane.knots / 1.944, "heading_true": plane.heading, "heading_mag": plane.heading,
            "ias_kt": plane.knots if plane.on_ground else self._ias(), "vs_fpm": plane.vs_fpm, "aircraft_type": self.aircraft,
            "zulu_seconds": 43200.0 + self.t,
        }  # fmt: skip
        if self.khz:
            raw["com1_khz"] = self.khz
        if flight.squawk:
            raw["squawk"] = int(flight.squawk)  # set as soon as it is given
        if self.stream:
            self._add_stream(raw)
        return raw

    def _add_stream(self, raw: SimState) -> None:
        """The sim's other aircraft: a stream on final for the runway the arrival is being vectored to, STREAM_GAP_NM
        apart and flying down to it. One that lands is followed by another further out, until the pilot is cleared
        for the approach: from then on those ahead land and nobody joins final behind them."""
        arrival = self.engine.flight.arrival
        if arrival is None or arrival.airport != self.destination.ident or self.plane.on_ground:
            return
        if self.stream_nm is None:
            self.stream_nm = [1.0 + STREAM_GAP_NM * (number + 0.5) for number in range(self.stream)]
        else:
            flown = STREAM_KT * (self.t - self.stream_t) / 3600
            self.stream_nm = [miles - flown for miles in self.stream_nm if miles - flown > STREAM_LANDS_NM]
            joining = arrival.stage not in ifr.ON_APPROACH and arrival.stage != "tower"
            while joining and len(self.stream_nm) < self.stream:
                self.stream_nm.append(max(self.stream_nm, default=1.0) + STREAM_GAP_NM)
        self.stream_t = self.t
        places = [_on_centreline(arrival.threshold, arrival.course_true, miles) for miles in self.stream_nm]
        elevation = self.destination.elev_ft
        raw["tcas_lat"] = [raw["lat"]] + [lat for lat, _ in places]
        raw["tcas_lon"] = [raw["lon"]] + [lon for _, lon in places]
        raw["tcas_ele_m"] = [raw["elevation_m"]] + [(elevation + GLIDE_FT_PER_NM * miles) * 0.3048 for miles in self.stream_nm]
        raw["tcas_heading"] = [raw["heading_true"]] + [arrival.course_true] * len(places)
        raw["tcas_vs_fpm"] = [raw["vs_fpm"]] + [-700.0] * len(places)
        raw["tcas_on_ground"] = [raw["on_ground"]] + [0] * len(places)

    # ---- the radio ------------------------------------------------------------------------------------------------

    def _shifted(self) -> bool:
        """Past the middle of the flight, for a flight whose wind changes."""
        if self.second_weather is None:
            return False
        plane = self.plane
        return distance_nm(plane.lat, plane.lon, self.destination.lat, self.destination.lon) < self.total / 2

    def _issue(self, station: AnyStation) -> Issue | None:
        if station.airport is None:
            return None
        if self._shifted() and self.second_weather is not None:
            return Issue("L", self.second_weather, 43200.0)
        return Issue("K", self.first_weather, 43200.0)

    def _radio(self, raw: SimState) -> None:
        _, station = current_station(self.db, raw) if self.khz else (None, None)
        if station is None:
            if not self.plane.on_ground and self.plane.feet > UNWORKED_ABOVE_FT:
                self.unworked_nm += self.plane.knots * self.step / 3600
            self._silent(raw)
            return
        self._answered(station)
        if self.stopped:
            return
        flight = self.engine.flight
        issue, tuned = self._issue(station), self.khz
        reply = self.watch.tick(station, issue, raw)
        if reply is not None and reply.text:
            self._heard(station, issue, raw, reply)
        if self.stopped or self.khz != tuned or flight.pending is not None:
            return
        call = self._next_call(station, issue, raw)
        if call is not None:
            self._transmit(station, issue, raw, call)

    def _answered(self, station: AnyStation) -> None:
        """A station answers on the tuned frequency: it must be the one the flight was sent to."""
        self.silent_nm, self.in_contact, self.station = 0.0, True, station
        if self.handed_to and not self.handed_to.startswith(station.callsign):
            self.problem(
                "handed to one controller, another answers", f"sent to {self.handed_to}, {station.callsign} answers", stop=True
            )
        self.handed_to = ""
        airport = station.airport
        if not self.plane.on_ground and airport is not None and airport.ident not in (self.origin.ident, self.destination.ident):
            if station.kind in ("approach", "departure") and self.stage == "arrival":
                self.problem("vectored to another airport", f"{station.callsign} of {airport.ident}", stop=True)
        if not self.plane.on_ground and self.stage in ("departure", "en route"):
            if airport is not None and airport.ident == self.destination.ident:
                self.set_stage("arrival")
            elif station.kind == "center" and self.stage == "departure":
                self.set_stage("en route")

    def _silent(self, raw: SimState) -> None:
        """Nobody on the tuned frequency. After a hand-off that is a fault, and the flight stops there. In a gap the
        sim's data leaves between controllers, the pilot looks for whoever works this airspace, from the side panel."""
        plane = self.plane
        if plane.on_ground:
            self.problem("sent to a frequency nobody answers on", f"{(self.khz or 0) / 1000:.3f} on the ground", stop=True)
            return
        if self.khz is not None:
            self.silent_nm += plane.knots * self.step / 3600
            if self.silent_nm < SILENT_MILES or not self.in_contact:
                if not self.in_contact and self.silent_nm >= SILENT_MILES:
                    self._look_for_a_station()  # tuned by the pilot, and nobody there: look again
                return
            here = self.engine.centers.at(plane.lat, plane.lon, plane.feet) if self.engine.centers else None
            if self.handed_to:
                self.problem("sent to a frequency nobody answers on", f"{self.khz / 1000:.3f}, to {self.handed_to}", stop=True)
                return
            if here and here.freqs_khz and not self.engine.flight.told_approach:
                self.problem("left on a dead frequency", f"{self.khz / 1000:.3f}, in {here.name}'s airspace", stop=True)
                return
            self.khz, self.in_contact, self.handed_to = None, False, ""
        self._look_for_a_station()

    def _look_for_a_station(self) -> None:
        """From the chart and the side panel, as a pilot does: nothing the engine is told."""
        plane, engine = self.plane, self.engine
        self.silent_nm = 0.0
        remaining = distance_nm(plane.lat, plane.lon, self.destination.lat, self.destination.lon)
        if remaining <= 45:
            khz = _listed_khz(self.db, self.destination, "approach", plane.lat, plane.lon)
            if khz is None and remaining <= 25:
                khz = _listed_khz(self.db, self.destination, "tower", plane.lat, plane.lon)
            if khz:
                self.khz = khz
                return
        here = engine.centers.at(plane.lat, plane.lon, plane.feet) if engine.centers else None
        if engine.centers and here and here.freqs_khz:
            self.khz = engine.centers.station_for(here, (plane.lat, plane.lon, plane.feet), self.db).khz

    def _calls(self, station: AnyStation, issue: Issue | None, raw: SimState) -> dict[str, dict]:
        calls = self.engine.suggestions(station, issue, raw)
        for call in calls:
            if BAD_TEXT.search(call["text"].replace(f"{{{call.get('needs')}}}", "")):  # {fix}: filled in by the pilot
                self.problem("a suggested call reads wrong", call["text"])
        self._said_aloud(calls, station, raw)
        return {call["label"]: call for call in calls}

    def _said_aloud(self, calls: list[dict], station: AnyStation, raw: SimState) -> None:
        """What the words of these calls say by themselves (heard.py), when the pilot speaks them and does not click. They
        may be too little, and are then left to a language model; they must not be taken for another call."""
        callsign = self.engine._callsign(raw)
        question = any(call.get("answers") for call in calls)
        for call in calls:
            kind = (call.get("intent") or {}).get("intent")
            if call.get("needs") or kind in (None, "readback") or (kind, call["label"], question) in self.spoken:
                continue
            self.spoken.add((kind, call["label"], question))
            read = heard.plainly(call["text"], calls, question=question, known=[], callsign=callsign, station=station.callsign)
            if read is not None and read["intent"] != kind:
                self.problem("a spoken call is taken for another", f"'{call['text']}': {read['intent']}, not {kind}")

    def _read_aloud(self, text: str, reply: Reply, station: AnyStation, raw: SimState) -> None:
        """A readback spoken: never taken for a right one when one item in it is wrong."""
        read_as = partial(
            heard.plainly, text, (), reply.text, known=[], callsign=self.engine._callsign(raw), station=station.callsign
        )
        read = read_as(expect=reply.expect)
        if read is not None and read["intent"] != "readback":
            self.problem("a spoken call is taken for another", f"'{text}': {read['intent']}, not a readback")
        for key, wrong in misheard(reply.expect):
            if read_as(expect={**reply.expect, key: wrong}) is not None:
                self.problem("a wrong readback is taken for a right one", f"{key} {wrong}: {text}")

    def _transmit(self, station: AnyStation, issue: Issue | None, raw: SimState, call: dict) -> None:
        self.note("pilot", call["text"])
        reply = self.watch.handle(Intent.from_dict(call["intent"]), station, issue, raw)
        if reply is None:
            self.problem("a suggested call is not answered", f"'{call['label']}' to {station.callsign}", stop=True)
            return
        if reply.text:
            self._heard(station, issue, raw, reply)

    def _heard(self, station: AnyStation, issue: Issue | None, raw: SimState, reply: Reply) -> None:
        """A controller's transmission: checked, read back if it must be, and done."""
        flight = self.engine.flight
        self.note(station.callsign, reply.text)
        if BAD_TEXT.search(reply.text):
            self.problem("reads wrong", reply.text)
        if reply.event in COMPLAINTS:
            self.problem(f"controller says the pilot erred ({reply.event})", reply.text)
        if reply.event == "high_on_approach":
            self.high_said += 1
        if reply.correction:
            self.problem("a correct readback is refused", reply.text)
            flight.pending = None
            return
        if reply.expect and flight.pending is reply:
            self._read_back(station, issue, raw, reply)
            if self.stopped:
                return
        self._follow(station, reply)

    def _read_back(self, station: AnyStation, issue: Issue | None, raw: SimState, reply: Reply) -> None:
        readback = self._calls(station, issue, raw).get("Read back")
        if readback is None:
            self.problem("no way forward", f"no 'Read back' offered for: {reply.text}", stop=True)
            return
        self.note("pilot", readback["text"])
        self._read_aloud(readback["text"], reply, station, raw)
        answer = self.watch.handle(Intent.from_dict(readback["intent"]), station, issue, raw)
        if answer is not None and answer.text:
            self.note(station.callsign, answer.text)
            if answer.correction:
                self.problem("a correct readback is refused", answer.text)
                self.engine.flight.pending = None

    # ---- doing what was said --------------------------------------------------------------------------------------

    def _follow(self, station: AnyStation, reply: Reply) -> None:
        expect, text, plane = reply.expect, reply.text, self.plane
        self.cleared_now = float(expect["altitude"]) if "altitude" in expect else None
        if self.cleared_now is not None:
            self.crossing = None  # a new level: the last one's fix no longer counts
        if not plane.on_ground:
            self._approach_words(station, text)
        if "altitude" in expect:
            if self.windows and "descend via the" in text:
                self._check_level_at_fix(float(expect["altitude"]), text)
            else:
                self._check_altitude(float(expect["altitude"]), text)
            given, held = float(expect["altitude"]), self.cleared if self.cleared is not None else plane.feet
            if not plane.on_ground and self.engine.flight.has_been_airborne and given < min(held, plane.feet) - 100:
                self.descents.append((station.kind, plane.feet, given, held, self.t))
            self.cleared = given
        # A speed limit at a waypoint ("speed two five zero knots or less at Kelto", "cross Haven at two five zero
        # knots or less") is flown from where it is said: slow early, never fast at the waypoint.
        said = (
            rf"(?:reduce speed(?: to)?|\bspeed) {SPOKEN_NUMBER}|maintain {SPOKEN_NUMBER}knots|\bat {SPOKEN_NUMBER}knots or less"
        )
        speed = re.search(said, text)
        if speed and not plane.on_ground and "speed restriction" not in text:
            limit = float(_number(next(group for group in speed.groups() if group)))
            # "Or less" is a ceiling: it never speeds up an aircraft already slowed for a lower limit further on (a
            # descent given to Lohni at 250 knots, then "cross Busac at two niner zero knots or less" before it).
            ceiling = "knots or less" in text
            self.speed_kt = min(limit, self.speed_kt) if ceiling and self.speed_kt is not None else limit
        elif "resume normal speed" in text or "no speed restrictions" in text:
            self.speed_kt = None
        if "heading" in expect and not plane.on_ground:
            heading = float(expect["heading"])
            ours = station.airport is not None and station.airport.ident == self.destination.ident
            if ours and station.kind in ("approach", "departure"):
                self.vectors += 1
                self._check_arrival_flown(text)
                if self.vectors > TOO_MANY_VECTORS:
                    self.problem("vectors never converge", f"{self.vectors} headings from {station.callsign}", stop=True)
            if self.approach_runway and re.search(r"cleared .*approach runway", text):
                self._check_intercept(heading)
                self.lateral, self.side = ("intercept", heading), None
            else:
                self.lateral = ("heading", heading)
        if "frequency" in expect:
            self.khz = round(float(expect["frequency"]) * 1000)
            self.handed_to = text.split("contact ", 1)[-1]
        self._ground_instruction(reply)

    def _check_arrival_flown(self, text: str) -> None:
        """A heading to a flight still flying its arrival (STAR): it was cleared for all of it. Right where the arrival
        is flown, on a downwind leg of it (the base turn), where it runs in along final and the heading comes with the
        clearance for the approach, and where nothing leads from its first waypoint to the runway."""
        engine, flight, expected = self.engine, self.engine.flight, self.expected_runway
        arrival, star, plan = flight.arrival, flight.star_procedure, flight.plan
        if self.lateral[0] != "route" or self.star_seen is None or not (expected and arrival and star and plan):
            return
        if arrival.go_arounds or flight.emergency or arrival.vectored or arrival.short or flight.deviating:
            return
        points = [(self.plane.lat, self.plane.lon), *self.lateral[1][:-1]]
        left = sum(distance_nm(*a, *b) for a, b in zip(points, points[1:]))
        if left <= ARRIVAL_FLOWN_NM:
            return
        if arrival_to_runway(engine.procedures(self.destination.ident), star, expected, route_fixes(plan.route)) is None:
            return
        away = abs((bearing(*points[0], *points[1]) - self._course(self.destination, expected)) % 360 - 180)
        onto_final = away >= 120 and "cleared" in text  # beside final already, and cleared for the approach
        if away > ifr.DOWNWIND_WITHIN_DEG and not onto_final:
            self.problem("turned off its arrival", f"{left:.0f} NM of it still to fly: {text}")

    def _approach_words(self, station: AnyStation, text: str) -> None:
        """The approach and the runways, as the controller names them."""
        airport = self.destination
        expected = _runway_said(text, airport, r"expect [^,]*approach runway")
        if expected:
            self.expected_runway = expected
        cleared = _runway_said(text, airport, r"cleared [^,]*approach runway")
        if cleared and re.search(r"cleared [^,]*approach runway", text):
            self.approach_runway = cleared
            self.landing_runway = _runway_said(text, airport, "circle to land runway") or cleared
            via = re.search(r" via ([A-Za-z -]+?), report", text)
            if via and self.lateral[0] not in ("procedure", "final"):
                self._fly_procedure(via.group(1), cleared, text)
            elif "visual approach" in text and self.lateral[0] not in ("own", "final"):
                self.lateral = ("own", None)
        if station.kind == "tower" and self.approach_runway is None:
            # No approach clearance: the tower's runway, flown as the pilot's own approach.
            given = _runway_said(text, airport, "continue approach runway") or _runway_said(text, airport, "runway")
            if given and self.lateral[0] not in ("own", "final"):
                self.landing_runway = given
                self.lateral = ("own", None)
        if "cleared to land" in text:
            self.landing_cleared = _runway_said(text, airport, "runway")
            if self.landing_runway and self.landing_cleared != self.landing_runway:
                self.problem("cleared to land on another runway", f"approach runway {self.landing_runway}: {text}", stop=True)

    def _fly_procedure(self, fix_words: str, runway: str, text: str = "") -> None:
        """Cleared for the approach via its initial fix: the fix, from the approach chart, then the chart's legs from
        there onto final, of the approach named (the R NAV Zulu, when the runway has a Y and a Z)."""
        engine, airport = self.engine, self.destination
        found = None
        for approach in engine.procedures(airport.ident).approaches.values():
            named = f"{approach.spoken} {say.PHONETIC[approach.variant]}" if approach.variant else approach.spoken
            for fix, _ in approach.ways_in() if approach.runway == runway else []:
                if ifr._fix_word(engine, fix, airport.lat, airport.lon) == fix_words.strip():
                    if found is None or f"cleared {named} approach" in text:
                        found = (approach, fix)
        where = engine.navfix.position(found[1], airport.lat, airport.lon, 80) if found and engine.navfix else None
        if where is None or found is None:
            self.problem("approach fix not on the chart", f"via {fix_words} for runway {runway}", stop=True)
            return
        if " direct " in text:
            self._check_arrival_flown(text)
        threshold, course = engine._threshold(airport, runway), self._course(airport, runway)
        legs = ifr.procedure_points(engine, found[0], found[1], airport)
        legs = legs if legs and legs[0] == where else [where, _on_centreline(threshold, course, JOIN_NM)]
        self.past_iaf, self.iaf, self.windows = False, where, []
        if "descend via the" in text:
            legs = [*self._down_the_arrival(where), *legs]
        elif " arrival, " in text and self.lateral[0] == "route":
            self._arrival_to_the_runway()
            ahead: list[tuple[float, float]] = self.lateral[1]
            at_fix = next((index for index, point in enumerate(ahead) if distance_nm(*point, *where) < 1.0), None)
            legs = [*ahead[:at_fix], *legs] if at_fix is not None else legs
        self.lateral = ("procedure", legs)
        self._crossing_said(text)

    def _crossing_said(self, text: str) -> None:
        """The level that comes with a clearance for the approach from its first fix: one to go down to now, or one to
        cross the fix at. Given the choice, this pilot goes down when a path of three degrees to the fix is reached."""
        given = self.cleared_now
        if given is None or given >= self.plane.feet - 100 or "descend via the" in text:
            return
        if "at or above" in text:
            self.crossing = given
            return
        spare = self._miles_to_iaf() - (self.plane.feet - given) / GLIDE_FT_PER_NM
        if spare > ifr.EARLY_NM + 3:
            self.problem("sent down long before the approach begins", f"{given:,.0f} ft with {spare:.0f} NM to spare: {text}")

    def _miles_to_iaf(self) -> float:
        miles = 0.0
        here: tuple[float, float] = (self.plane.lat, self.plane.lon)
        for point in self.lateral[1]:
            miles, here = miles + distance_nm(*here, *point), point
            if point == self.iaf:
                break
        return miles

    def _down_the_arrival(self, fix: tuple[float, float]) -> list[tuple[float, float]]:
        """Cleared to "descend via the arrival": on along it to the fix the approach begins at, at the altitudes the
        chart has at its waypoints. Returns the waypoints still to fly before the fix."""
        engine, plane, plan = self.engine, self.plane, self.engine.flight.plan
        star, navfix = engine.flight.star_procedure, engine.navfix
        assert navfix is not None, "the approach's first fix was found with it (`_fly_procedure`)"
        if self.lateral[0] == "route":
            self._arrival_to_the_runway()  # the runway may have been given with this very clearance
            ahead: list[tuple[float, float]] = self.lateral[1]
            if not any(distance_nm(*point, *fix) < 1.0 for point in ahead):
                # Told the runway before the arrival's first waypoint, when its new part could not be laid yet.
                self.star_seen = None
                self._arrival_to_the_runway()
        route: list[tuple[float, float]] = list(self.lateral[1]) if self.lateral[0] == "route" else []
        at_fix = next((index for index, point in enumerate(route) if distance_nm(*point, *fix) < 1.0), None)
        legs = star.chain("STAR", self.approach_runway, plan.route or []) if star and plan else []
        before = route[:at_fix] if at_fix is not None else []
        for point in [*before, fix]:
            for leg in legs:
                where = navfix.position(leg.fix, self.destination.lat, self.destination.lon, 300) if leg.fix else None
                if not where or not leg.altitude_ft or distance_nm(*where, *point) > 1.0:
                    continue
                lowest = {"-": None, "B": leg.altitude2_ft}.get(leg.alt_descr, leg.altitude_ft)
                self.windows.append((point, lowest, None if leg.alt_descr == "+" else leg.altitude_ft))
                break
        if at_fix is None or not self.windows or self.windows[-1][0] != fix or self.windows[-1][1] is None:
            self.problem("nothing to descend via", "the arrival has no way down to the approach's first fix on the chart")
            self.windows = []
            return before
        given, held = float(self.windows[-1][1]), self.cleared if self.cleared is not None else plane.feet
        self.descents.append(("approach", plane.feet, given, held, self.t))
        self.cleared = given
        return before

    def _published_feet(self) -> float:
        """Coming down the arrival at its own altitudes: on a path worked out back from the runway, as a flight
        management computer does, no higher than each waypoint ahead allows and no lower than one asks for."""
        plane, miles, last = self.plane, 0.0, (self.plane.lat, self.plane.lon)
        above = plane.feet - self.destination.elev_ft
        rate = jet_descent_fpm(above) if self.jet else DESCENT_FPM
        # What the aircraft comes down at with its speed, a little in hand, and no steeper than a glide path.
        slope = min(300.0, 0.9 * rate / max(plane.knots / 60, 1.0))
        highest, floor = plane.feet, 0.0
        for point, lower, upper in self.windows:
            miles += distance_nm(*last, *point)
            last = point
            floor = max(floor, lower or 0.0)
            if upper is not None:
                highest = min(highest, upper + max(miles - WAYPOINT_NM, 0.0) * slope)
        final = self._final()
        assert final is not None, "an approach is flown to a runway"
        after = [*self.lateral[1], final[0]]
        after = after[after.index(last) :] if last in after else after
        to_run = miles + sum(distance_nm(*a, *b) for a, b in zip(after, after[1:]))
        highest = min(highest, self.destination.elev_ft + 50 + to_run * slope)
        return max(highest, min(floor, plane.feet))

    def _check_altitude(self, feet: float, text: str) -> None:
        """No descent below the minimum safe altitude where the aircraft is: the sector altitude near an airport
        (or the approach's own published altitude for the runway expected), the terrain below further out."""
        plane = self.plane
        if plane.on_ground or feet >= plane.feet - 200:
            return
        navfix, engine = self.engine.navfix, self.engine
        airport = self.destination if self.engine.flight.has_been_airborne else self.origin
        near = distance_nm(plane.lat, plane.lon, airport.lat, airport.lon) <= 27  # the sector altitude's 25, and its runways
        if near:
            # The sector the aircraft is in, where the airport's sectors are published: read here from the position
            # alone, with no allowance to either side, apart from how the engine arrives at the altitude it gives.
            here = [(plane.lat, plane.lon)]
            sector = navfix.sector_safe_ft(airport.ident, (airport.lat, airport.lon), here, margin=False) if navfix else None
            sector = sector or (navfix.airport_safe_ft(airport.ident) if navfix else None) or 0
            runway = self.approach_runway or self.expected_runway
            approaches = engine.procedures(airport.ident).approaches.values() if runway else []
            # The lowest altitude an approach to the runway publishes before it: at its final approach fix.
            heights = [a.faf_ft or a.platform_ft for a in approaches if a.runway == runway and a.platform_ft]
            published = min(heights) if heights else None  # any approach to that runway publishes it
            floor: float = min(sector, published) if published and sector else (sector or published or 0)
            floor = max(floor, airport.elev_ft + 1000)
        else:
            floor = (navfix.grid_safe_ft(plane.lat, plane.lon) if navfix else None) or 0
            if self.engine.flight.has_been_airborne:
                # On its arrival, the altitude the arrival publishes at its next waypoint, where the data gives one:
                # the grid's cell can hold mountains far from the arrival's track.
                published = ifr._published_floor_ft(engine, self.destination, {"lat": plane.lat, "lon": plane.lon})
                floor = min(floor, published) if published is not None else floor
        if feet < floor - 100:
            self.problem("cleared below the minimum safe altitude", f"{feet:,.0f} ft where the minimum is {floor:,.0f}: {text}")

    def _check_level_at_fix(self, feet: float, text: str) -> None:
        """The level said with "descend via the arrival" is for the fix the approach begins at: not below what the chart
        has there. The altitudes before it hold until then, and are checked as each waypoint is passed."""
        point, lower, upper = self.windows[-1]
        if lower is not None and feet < lower - 100:
            self.problem("cleared below the minimum safe altitude", f"{feet:,.0f} ft where the chart has {lower:,.0f}: {text}")
        self.windows[-1] = (point, max(lower or 0.0, feet), None if upper is None else max(upper, feet))

    def _check_intercept(self, heading: float) -> None:
        """An intercept must join final with room to settle, and not far above the glide path."""
        final = self._final()
        if final is None:
            return
        position = locate(self.plane.lat, self.plane.lon, *final)
        angle = abs((heading - final[1] + 180) % 360 - 180)
        joins = position.along_nm if angle < 5 else position.along_nm - position.cross_nm / math.tan(math.radians(angle))
        feet = min(self.cleared or self.plane.feet, self.plane.feet)
        above = feet - self.destination.elev_ft - max(joins, 0.0) * GLIDE_FT_PER_NM
        self.above_path_ft = above
        if joins < 4 or above > 1000:
            self.problem("intercept too close or too high", f"joins final {joins:.1f} NM out, {above:,.0f} ft above the path")

    def _ground_instruction(self, reply: Reply) -> None:
        """What the pilot does on the ground with what was said: push, taxi, cross, line up, vacate."""
        text, airport = reply.text, self._ground_airport()
        # "Cross runway two seven" is not a clearance to cross runway two.
        whole = rf"\b(?! (?:left|right|center|{'|'.join(say.DIGITS)})\b)"
        for end in [end for runway in airport.runways for end in (runway.end1, runway.end2)]:
            name = self._runway_name(airport, end)
            if re.search(rf"\bhold short runway {say.runway(end)}{whole}", text):
                self.hold_short_said.add(name)
            if re.search(rf"\bcross runway {say.runway(end)}{whole}", text):
                self.crossing_cleared.add(name)
        if self.stage == "clearance" and "squawk" in reply.expect:
            self.set_stage("push")
        elif self.stage == "push" and "push back" in text:
            self.set_stage("taxi request")
        elif self.stage == "taxi request" and re.search(r"(?<!unable )(?<!for )\btaxi\b", text):
            self.departure_runway = _runway_said(text, airport, "runway")
            self._start_taxi("runway")
        elif self.stage in ("ready", "taxi out") and "cleared for takeoff" in text:
            self.takeoff_cleared = True
            self.set_stage("lining up")
        elif self.stage == "ready" and re.search(r"\b(?:backtrack runway|back-taxi)\b", text):
            self._backtrack()
        elif self.stage == "lined up" and "cleared for takeoff" in text:
            self.takeoff_cleared = True
            self.set_stage("takeoff")
        elif self.stage == "landing roll" and re.search(r"\b(?:backtrack runway|back-taxi runway)\b", text):
            # Once stopped: back along the runway to the taxiway said ("via Charlie"), or the first one, and off there.
            said = re.search(r"\b(?:vacate|exit) via ([A-Za-z -]+?)(?:,| and |$)", text)
            self.backtrack_in = said.group(1).strip() if said else True
        elif self.stage == "landing roll" and "vacate" in text:
            self._vacate()
        elif self.stage == "vacated" and "taxi to" in text:
            self._start_taxi("stand")

    @staticmethod
    def _course(airport: Airport, runway: str) -> float:
        course = _runway_course(airport, runway)
        assert course is not None, f"{airport.ident} has a runway {runway}: it was named by its own runways"
        return course

    @staticmethod
    def _runway_name(airport: Airport, end: str) -> str:
        runway = next(runway for runway in airport.runways if end in (runway.end1, runway.end2))
        return f"{runway.end1}/{runway.end2}"

    def _next_call(self, station: AnyStation, issue: Issue | None, raw: SimState) -> dict | None:
        """The call that moves the flight on from here, from the engine's menu; None when there is nothing to say."""
        flight, plane = self.engine.flight, self.plane
        wanted: str | None = None
        if self.stage == "clearance":
            wanted = "Request IFR clearance"
        elif self.stage == "push":
            standing = self.engine._standing_on(self.origin, raw)
            if standing:
                # Lined up on a runway from the start (an airfield with no stand in the scenery, whose reference point
                # is on its runway): no push back and no taxi. Ready where it stands, to the tower.
                self.departure_runway, self.lateral = standing, ("path", [])
                self.set_stage("ready")
                if station.kind != "tower" and self.db.station_of(self.origin, "tower"):
                    self._tune_own("tower")  # "contact tower when ready for departure"
                    return None
                wanted = "Ready for departure"
            elif station.kind == "delivery" or station.kind == "tower" and self.db.station_of(self.origin, "ground"):
                self._tune_own("ground", "tower")  # "contact ground when ready for push and start"
                return None
            else:
                wanted = "Request push and start"
        elif self.stage == "taxi request":
            wanted = "Request taxi"
        elif self.stage in ("taxi out", "taxi in") and self.holding_short and self.holding_short not in self.crossing_cleared:
            if self.holding_short not in self.hold_short_said:
                # A runway on the route that the controller never named: a pilot does not cross it unasked.
                self.problem("taxi route crosses a runway not given as a crossing", self.holding_short, stop=True)
                return None
            wanted = "Holding short"
        elif self.stage == "ready":
            wanted = "Ready for departure"
        elif self.stage == "vacated":
            wanted = "Runway vacated"
        elif not plane.on_ground and station.key not in flight.contacted:
            calls = self._calls(station, issue, raw)
            if station.kind == "tower":
                found = calls.get("Check in") or calls.get("Inbound for landing") or calls.get("Inbound")  # AFIS: "Inbound"
                if found is None:
                    self.problem("no way forward", f"no call to check in with {station.callsign}", stop=True)
                return found
            # Oceanic airspace has no radar: the first call there is a position report.
            wanted = "Position report" if oceanic(station) else "Check in"
        elif not plane.on_ground and station.kind == "tower" and self._ready_to_report_final():
            wanted = "Final"
        if wanted is None:
            return self._asks(station, issue, raw) if self.asks and not plane.on_ground else None
        calls = self._calls(station, issue, raw)
        if wanted not in calls:
            self.problem("no way forward", f"no '{wanted}' call offered by {station.callsign}", stop=True)
        return calls.get(wanted)

    def _asks(self, station: AnyStation, issue: Issue | None, raw: SimState) -> dict | None:
        """A request the pilot makes because it may: the first of `asks` on the engine's menu here, once a flight."""
        if station.key not in self.engine.flight.contacted or len(self.asked) == len(self.asks):
            return None
        calls = self._calls(station, issue, raw)
        for label in self.asks:
            if label in calls and label not in self.asked:
                self.asked.add(label)
                return calls[label]
        return None

    def _tune_own(self, *kinds: str) -> None:
        """The pilot tunes the airport's next station from the chart."""
        for kind in kinds:
            station = self.db.station_of(self.origin, kind)
            if station:
                self.khz = station.khz
                return
        self.problem("no way forward", f"{self.origin.ident} has no {' or '.join(kinds)}", stop=True)

    def _ready_to_report_final(self) -> bool:
        """Flying its own approach, with no landing clearance yet: the pilot reports final once established on it."""
        if self.lateral[0] != "final" or self.landing_cleared or self.approach_runway:
            return False
        if self.said and "continue approach" in self.said[-1]:
            return False  # told to continue, already: the landing clearance comes by itself
        position = self._final_position()
        return position is not None and position.cross_nm < 0.5 and position.along_nm < REPORT_FINAL_NM

    # ---- on the ground --------------------------------------------------------------------------------------------

    def _runway_out(self) -> str:
        """The departure runway, for what is done only once it is known."""
        assert self.departure_runway is not None, "said in the taxi clearance: without it the flight stops there"
        return self.departure_runway

    def _ground_airport(self) -> Airport:
        return self.origin if not self.engine.flight.has_been_airborne else self.destination

    def _start_taxi(self, goal: str) -> None:
        """Follow the taxi route the controller gave, as the map shows it; without a taxiway network, straight on."""
        flight, engine = self.engine.flight, self.engine
        airport = self._ground_airport()
        route = flight.taxi_route
        usable = engine.network(airport).usable
        points: list[tuple[float, float]] = list(route.points) if route and route.points else []
        if goal == "runway":
            if self.departure_runway is None:
                self.problem("no way forward", "the taxi clearance names no runway", stop=True)
                return
            if not points and usable:
                self.problem("no taxi route", f"to runway {self.departure_runway} at {airport.ident}", stop=True)
                return
            if not points:
                points = [engine._threshold(airport, self.departure_runway)]
            else:
                self._check_reaches_runway(airport, points[-1])
            self.set_stage("taxi out")
        else:
            stand = flight.stand
            if not points and usable and stand is not None:
                self.problem("no taxi route", f"to the stand at {airport.ident}", stop=True)
                return
            if points and stand is not None and len(points) > 1:
                gap = distance_nm(*points[-2], stand.lat, stand.lon)
                if gap > STAND_NM:
                    self.problem("taxi route does not reach its goal", f"ends {gap * 1852:.0f} m from stand {stand.name}")
            self.set_stage("taxi in")
        self.lateral, self.holding_short = ("path", points), None
        self.hold_short_said, self.crossing_cleared = set(self.hold_short_said), set()  # this airport's, from now on

    def _check_reaches_runway(self, airport: Airport, end: tuple[float, float]) -> None:
        runway = self._runway_out()
        offset = self.engine._offset_nm(airport, runway, {"lat": end[0], "lon": end[1]})
        if offset is None or offset > 0.03:
            far = distance_nm(*end, *self.engine._threshold(airport, runway)) * 1852
            self.problem("taxi route does not reach its goal", f"ends {far:.0f} m from the threshold of {runway}, off the runway")

    def _runway_ahead(self, lat: float, lon: float, target: tuple[float, float]) -> str | None:
        """The runway the next bit of taxiing would enter without a clearance to: any runway the route goes onto, not
        cleared to cross, and the departure runway until cleared for takeoff."""
        engine, airport = self.engine, self._ground_airport()
        for runway in airport.runways:
            name = f"{runway.end1}/{runway.end2}"
            if name in self.crossing_cleared:
                continue
            if self.stage in ("lining up", "backtracking"):
                break  # cleared onto the runway: along it, wherever other runways meet it there
            # A runway the controller said to hold short of is held short of wherever its end is; any other is
            # entered only on its pavement (not a blast pad beyond its end).
            beyond = 0.05 if name in self.hold_short_said else RUNWAY_END_NM
            onto = engine._offset_nm(airport, name, {"lat": target[0], "lon": target[1]}, beyond)
            if onto is None or onto > ON_RUNWAY_NM:
                # Straight over it, between two points of the route: seen only where the controller has named it.
                ahead = [(self.plane.lat, self.plane.lon), target, target]
                if name not in self.hold_short_said or engine._passes_over(runway, ahead) is None:
                    continue  # the route does not go onto this runway here
            after = engine._offset_nm(airport, name, {"lat": lat, "lon": lon})
            now = engine._offset_nm(airport, name, {"lat": self.plane.lat, "lon": self.plane.lon})
            if after is not None and after < HOLD_SHORT_NM and (now is None or after < now):
                return name
        return None

    def _across_departure(self, points: list[tuple[float, float]]) -> bool:
        """Whether the taxi still to come goes across the departure runway: a pilot who reaches it there is not at its
        holding point, and crosses it only when told to, as any other runway. Worked out here from the two sides of
        it, not asked of the engine: a crossing the engine does not see is what this pilot is to find."""
        runway = self._runway_out()
        threshold, course = self.engine._threshold(self.origin, runway), self._course(self.origin, runway)
        way = [locate(*point, threshold, course) for point in [(self.plane.lat, self.plane.lon), *points[:-1]]]
        sides = [(at.side, -at.along_nm) for at in way if at.cross_nm * 1852 > ON_CENTRELINE_M]
        length = distance_nm(
            *threshold, *self.engine._threshold(self.origin, self.engine._other_end(self.origin, runway) or runway)
        )
        return any(
            one != other and -0.01 < (here + there) / 2 < length + 0.01
            for (one, here), (other, there) in zip(sides, sides[1:], strict=False)
        )

    def _on(self, runway: str) -> bool:
        offset = self.engine._offset_nm(self.origin, runway, {"lat": self.plane.lat, "lon": self.plane.lon})
        return offset is not None and offset * 1852 <= ON_CENTRELINE_M

    def _taxi(self) -> None:
        plane, points = self.plane, self.lateral[1]
        budget = TAXI_KT * self.step / 3600
        self.holding_short = None
        while budget > 1e-6 and points:
            gap = distance_nm(plane.lat, plane.lon, *points[0])
            if gap < 1e-5:
                points.pop(0)
                continue
            piece = min(budget, gap, 0.005)  # about ten metres at a time, so no hold line is passed
            heading = bearing(plane.lat, plane.lon, *points[0])
            lat, lon = points[0] if piece >= gap else _moved(plane.lat, plane.lon, heading, piece)
            blocking = self._runway_ahead(lat, lon, points[0])
            if blocking:
                self.holding_short = blocking
                break
            plane.lat, plane.lon, plane.heading = lat, lon, heading
            budget -= piece
        plane.knots = 0.0 if self.holding_short or not points else TAXI_KT
        departure = self.stage == "taxi out" and self._runway_name(self.origin, self._runway_out())
        across = departure and self._across_departure(points)
        if departure and not across and departure in self.crossing_cleared and not self._on(self._runway_out()):
            # Across it: cleared to cross is not cleared onto it again, at its holding point.
            self.crossing_cleared.discard(departure)
        if self.stage == "taxi out" and (not points or self.holding_short == departure and not across):
            self.holding_short = None
            self.set_stage("ready")
        elif self.stage == "lining up" and not points:
            self._line_up()
        elif self.stage == "backtracking" and not points:
            self._line_up()
            if self.stage == "takeoff":
                self.set_stage("lined up")  # turned round at the threshold: the takeoff clearance is the tower's
        elif self.stage == "taxi in" and not points:
            self.set_stage("parked")

    def _backtrack(self) -> None:
        """Cleared to backtrack: onto the runway and along it to the threshold, then turned round to wait."""
        runway = self._runway_out()
        self.crossing_cleared.add(self._runway_name(self.origin, runway))
        # Turned round on the runway a little way in from its end, as on a turn pad: not exactly on the threshold.
        threshold = self.engine._threshold(self.origin, runway)
        turn = _moved(*threshold, self._course(self.origin, runway), TURN_PAD_NM)
        self.lateral = ("path", [turn])
        self.set_stage("backtracking")

    def _line_up(self) -> None:
        """At the end of the taxi route, on the runway: turned onto its heading, where the aircraft is."""
        plane, runway = self.plane, self._runway_out()
        course = self._course(self.origin, runway)
        if self.engine._offset_nm(self.origin, runway, {"lat": plane.lat, "lon": plane.lon}) is None:
            self.problem("lined up off the runway", f"runway {runway}", stop=True)
            return
        plane.heading, plane.knots = course, 0.0
        self.set_stage("takeoff")

    def _take_off(self) -> None:
        plane = self.plane
        plane.knots += 6.0 * self.step
        plane.lat, plane.lon = _moved(plane.lat, plane.lon, plane.heading, plane.knots * self.step / 3600)
        if plane.knots >= ROTATE_KT:
            plane.on_ground, plane.feet = False, self.origin.elev_ft + 50
            self.lateral = ("route", self._filed_route())
            self.set_stage("departure")

    def _landing_roll(self) -> None:
        plane = self.plane
        if plane.knots > 0:
            plane.lat, plane.lon = _moved(plane.lat, plane.lon, plane.heading, plane.knots * self.step / 3600)
            plane.knots = max(0.0, plane.knots - 5.0 * self.step)
            return
        if self.backtrack_in:
            self.backtrack_said, self.backtrack_in = self.backtrack_in, False
            self._backtrack_to_exit()
            return
        if self.stopped_at is None:
            self.stopped_at = self.t
        elif self.t - self.stopped_at > NOT_VACATED_S:
            self.problem("not told to vacate", f"stopped on runway {self.landing_cleared} for two minutes", stop=True)

    def _backtrack_to_exit(self) -> None:
        """Turned round on the runway and back along it to the nearest taxiway that leaves it behind the aircraft."""
        plane, network = self.plane, self.engine.network(self.destination)
        runway = self.landing_cleared
        assert runway is not None, "it was cleared to land by the tower that tells it to backtrack"
        name = next((n for n in network.runway_nodes if end_key(runway) in map(end_key, n.split("/"))), "")
        nodes = [n for n in network.runway_nodes.get(name, ()) if n in network.taxi_nodes()]
        if isinstance(self.backtrack_said, str):  # only where the taxiway the tower named leaves the runway
            nodes = [n for n in nodes if any(say.taxiway(e.name) == self.backtrack_said for e in network.both_ways.get(n, []))]
        behind = [
            n for n in nodes if abs((bearing(plane.lat, plane.lon, *network.nodes[n]) - plane.heading + 180) % 360 - 180) > 90
        ]
        node = min(behind, key=lambda n: distance_nm(plane.lat, plane.lon, *network.nodes[n]), default=None)
        if node is None:
            self.problem("no way forward", f"told to backtrack on {self.landing_cleared}, no taxiway behind", stop=True)
            return
        self.lateral = ("path", [network.nodes[node]])
        self.set_stage("backtracking in")

    def _vacate(self) -> None:
        """Off the runway to the nearest taxiway node clear of every runway; without a taxiway network, to the side."""
        plane, engine = self.plane, self.engine
        network = engine.network(self.destination)
        on_runways = set().union(*network.runway_nodes.values()) if network.runway_nodes else set()
        runways = [f"{runway.end1}/{runway.end2}" for runway in self.destination.runways]

        def clear_of_runways(node: int) -> bool:
            lat, lon = network.nodes[node]
            offsets = (engine._offset_nm(self.destination, name, {"lat": lat, "lon": lon}) for name in runways)
            return all(offset is None or offset > VACATED_NM for offset in offsets)

        main = _main_taxiways(network)  # an exit that leads somewhere: not a stub or a turn pad
        beside = [node for node in main - on_runways if clear_of_runways(node)]
        node = min(beside, key=lambda n: distance_nm(plane.lat, plane.lon, *network.nodes[n]), default=None)
        target = network.nodes[node] if node is not None else _moved(plane.lat, plane.lon, (plane.heading + 90) % 360, 0.1)
        self.lateral = ("path", [target])
        self.set_stage("vacating")

    def _fly_on_ground(self) -> None:
        if self.stage in ("taxi out", "taxi in", "lining up", "backtracking"):
            self._taxi()
        elif self.stage == "takeoff":
            self._take_off()
        elif self.stage == "landing roll":
            self._landing_roll()
        elif self.stage == "backtracking in":
            plane, target = self.plane, self.lateral[1][0]
            gap = distance_nm(plane.lat, plane.lon, *target)
            plane.heading = bearing(plane.lat, plane.lon, *target)
            step = TAXI_KT * self.step / 3600
            plane.lat, plane.lon = target if gap <= step else _moved(plane.lat, plane.lon, plane.heading, step)
            plane.knots = TAXI_KT
            if gap <= step:
                self._vacate()  # off the runway from where the taxiway leaves it
        elif self.stage == "vacating":
            plane, points = self.plane, self.lateral[1]
            target = points[0]
            gap = distance_nm(plane.lat, plane.lon, *target)
            plane.heading = bearing(plane.lat, plane.lon, *target)
            step = TAXI_KT * self.step / 3600
            plane.lat, plane.lon = target if gap <= step else _moved(plane.lat, plane.lon, plane.heading, step)
            plane.knots = TAXI_KT
            if gap <= step:
                plane.knots = 0.0
                self.set_stage("vacated")
        else:
            self.plane.knots = 0.0

    def _check_parked(self) -> None:
        stand, plane = self.engine.flight.stand, self.plane
        if stand is not None and distance_nm(plane.lat, plane.lon, stand.lat, stand.lon) > STAND_NM:
            self.problem(
                "not parked at the end",
                f"{distance_nm(plane.lat, plane.lon, stand.lat, stand.lon) * 1852:.0f} m from {stand.name}",
            )
        self.note("pilot", "parked")

    # ---- in the air -----------------------------------------------------------------------------------------------

    def _fly(self) -> None:
        if self.plane.on_ground:
            self._fly_on_ground()
        else:
            self._fly_in_the_air()

    def _final(self) -> tuple[tuple[float, float], float] | None:
        """(threshold, course) of the final approach being flown: the runway the approach clearance named, or for
        an approach of the pilot's own, the runway the tower gave."""
        runway = self.approach_runway or self.landing_runway
        course = _runway_course(self.destination, runway)
        if runway is None or course is None:
            return None
        return self.engine._threshold(self.destination, runway), course

    def _final_position(self) -> Position | None:
        final = self._final()
        return locate(self.plane.lat, self.plane.lon, *final) if final else None

    def _to_final(self) -> tuple[tuple[float, float], float]:
        """`_final`, for a flight that is on an approach: it has a runway."""
        final = self._final()
        assert final is not None, "an approach is flown to a runway"
        return final

    def _from_final(self) -> Position:
        """`_final_position`, for a flight that is on an approach."""
        return locate(self.plane.lat, self.plane.lon, *self._to_final())

    def _wanted_heading(self) -> float:
        if self.lateral[0] == "route":
            self._arrival_to_the_runway()
        plane, (mode, value) = self.plane, self.lateral
        if mode in ("route", "procedure"):
            while value and distance_nm(plane.lat, plane.lon, *value[0]) < WAYPOINT_NM:
                passed = value.pop(0)
                self.past_iaf = self.past_iaf or (mode == "procedure" and (not self.windows or passed == self.iaf))
                if self.windows and passed == self.windows[0][0]:
                    _, lower, upper = self.windows.pop(0)
                    if lower is not None and plane.feet < lower - 300:
                        self.problem(
                            "too low for the arrival's altitudes", f"{plane.feet:,.0f} ft where it asks for {lower:,.0f}"
                        )
                    if (
                        upper is not None and plane.feet > upper + restrictions.LATE_FT + WAYPOINT_NM * 300
                    ):  # passed that far before it
                        self.problem(
                            "too high for the arrival's altitudes", f"{plane.feet:,.0f} ft where it asks for {upper:,.0f}"
                        )
            # Not before the initial fix: the way to it can cross final, and the procedure begins at the fix.
            if mode == "procedure" and ((self.past_iaf and self._joins_final()) or not value):
                self.lateral = ("final", None)
                return self._wanted_heading()
            if not value:
                return plane.heading
            flown = self.star_seen is not None and len(value) == 1 and mode == "route"
            if flown and self.station is not None and self.station.kind == "approach" and self.stage == "arrival":
                # Past its arrival's last waypoint, with approach: on as it is heading, as the arrival says ("expect
                # vectors"). With nobody who vectors (a tower, a centre), the pilot makes for the airport.
                return plane.heading
            return bearing(plane.lat, plane.lon, *value[0])
        if mode == "heading":
            return value
        if mode == "intercept":
            position = self._from_final()
            if position.cross_nm < CAPTURE_NM or (self.side is not None and position.side != self.side):
                self.lateral = ("final", None)
                return self._wanted_heading()
            self.side = position.side
            return value
        if mode == "own":
            return self._own_approach_heading()
        if mode == "final":
            final, position = self._to_final(), self._from_final()
            toward = 1 if position.side == "left" else -1
            return (final[1] + toward * min(30.0, position.cross_nm * 40)) % 360
        return plane.heading

    def _joins_final(self) -> bool:
        final, position = self._to_final(), self._from_final()
        inbound = abs((self.plane.heading - final[1] + 180) % 360 - 180) < 90  # not crossing it outbound
        return inbound and position.cross_nm < 3 and 2 < position.along_nm <= JOIN_NM + 0.5

    def _own_approach_heading(self) -> float:
        """No vectors: to a point on the extended centreline, then down final."""
        final, position = self._final(), self._final_position()
        if final is None or position is None:
            return self.plane.heading
        inbound = abs((self.plane.heading - final[1] + 180) % 360 - 180) < 60  # not flying out along it
        if position.along_nm >= 4 and position.cross_nm < 1.5 and inbound:
            self.lateral = ("final", None)
            return self._wanted_heading()
        gate = _on_centreline(final[0], final[1], OWN_FINAL_NM)
        if distance_nm(self.plane.lat, self.plane.lon, *gate) < 1.0 and inbound:
            self.lateral = ("final", None)
            return self._wanted_heading()
        if not inbound and position.along_nm > -1 and position.cross_nm < OWN_TURN_NM and not self.turned_out:
            # Over the field or out along final the wrong way: out to the side and further out, then back in.
            side = (final[1] + (90 if position.side == "left" else -90)) % 360
            outer = _moved(*_on_centreline(final[0], final[1], OWN_FINAL_NM + 4), (side + 180) % 360, OWN_TURN_NM)
            if distance_nm(self.plane.lat, self.plane.lon, *outer) > 1.5:
                return bearing(self.plane.lat, self.plane.lon, *outer)
            self.turned_out = True
        return bearing(self.plane.lat, self.plane.lon, *gate)

    def _ias(self) -> float:
        plane = self.plane
        ias = 250.0 if plane.feet < 10000 else 290.0
        if self.speed_kt and self.stage in ("arrival", "en route"):
            ias = min(ias, self.speed_kt)
        if self.lateral[0] == "final":
            position = self._final_position()
            ias = 160.0 if position is None or position.along_nm > 4 else LANDING_KT
        elif self.lateral[0] == "own":
            ias = min(ias, 200.0)
        return ias

    def _target_feet(self) -> float:
        """The cleared level; on the approach, the glide path, but never below what was cleared before established."""
        plane = self.plane
        target = self.cleared if self.cleared is not None else plane.feet
        elevation = self.destination.elev_ft
        if not self.in_contact and not plane.on_ground and self.engine.flight.has_been_airborne:
            target = min(target, self._own_descent(plane, elevation))
        if self.windows and self.lateral[0] == "procedure":
            return self._published_feet()
        if self.crossing is not None and self.lateral[0] == "procedure" and not self.past_iaf:
            return min(plane.feet, max(target, self.crossing + (self._miles_to_iaf() - 1) * GLIDE_FT_PER_NM))
        if self.lateral[0] == "own":
            target = min(target, elevation + 3000)
        elif self.lateral[0] == "procedure" and self.past_iaf:
            # Past the initial fix, cleared for the approach: down the procedure's profile, about three degrees, over
            # the track miles of its legs still to fly.
            path = [(plane.lat, plane.lon), *self.lateral[1], self._to_final()[0]]
            remaining = sum(distance_nm(*a, *b) for a, b in zip(path, path[1:]))
            target = min(target, elevation + 50 + remaining * GLIDE_FT_PER_NM)
        elif self.lateral[0] == "final":
            position = self._from_final()
            if position.cross_nm < 1.0:
                target = min(target, elevation + 50 + max(position.along_nm, 0.0) * GLIDE_FT_PER_NM)
            elif self.past_iaf:
                # Off a procedure's curved legs onto a short final at an angle: still down the path to the runway.
                remaining = distance_nm(plane.lat, plane.lon, *self._to_final()[0])
                target = min(target, elevation + 50 + remaining * GLIDE_FT_PER_NM)
            elif self.approach_runway is None:
                target = min(target, elevation + 3000)
        return target

    def _own_descent(self, plane: Aircraft, elevation: float) -> float:
        """Where the sim's data has no controller (a hole in the centres' coverage), nobody gives a descent: the pilot
        starts down on its own on a three degree path, to the minimum safe altitude around the destination."""
        navfix = self.engine.navfix
        safe = (navfix.airport_safe_ft(self.destination.ident) if navfix else None) or 0
        floor = max(elevation + 4000, safe + 500)
        remaining = distance_nm(plane.lat, plane.lon, self.destination.lat, self.destination.lon)
        if remaining > (plane.feet - floor) / GLIDE_FT_PER_NM + 15:
            return plane.feet if self.cleared is None else self.cleared
        return floor + max(remaining - 15, 0) * GLIDE_FT_PER_NM

    def _fly_in_the_air(self) -> None:
        plane, step = self.plane, self.step
        plane.heading = _turned(plane.heading, self._wanted_heading(), TURN_DEG_S * step)
        plane.knots = min(480.0, self._ias() * (1 + plane.feet / 1000 * 0.017))
        miles = plane.knots * step / 3600
        plane.lat, plane.lon = _moved(plane.lat, plane.lon, plane.heading, miles)
        self.flown_nm += miles
        if self.lateral[0] == "final" and self.joined is None:
            position = self._final_position()
            if position is not None:
                self.joined = (position.along_nm, plane.feet)
        target = self._target_feet()
        climbing = 2500.0 if plane.feet < 10000 else 1800.0
        if self.low_fpm is not None and plane.feet < 10000:
            descending = self.low_fpm
        elif self.jet:
            descending = jet_descent_fpm(plane.feet - self.destination.elev_ft)
        else:
            descending = DESCENT_FPM
        if self.lateral[0] == "final":
            descending = min(descending, 1500.0)  # no more than a stable approach allows
        if self.jet and (self.lateral[0] == "final" or (self.lateral[0] == "procedure" and self.past_iaf)):
            descending = 1500.0  # down a glide path, at the speed of the approach: not a jet's rate to a level
            if self.lateral[0] == "procedure":
                # Faster than that on the way round to final: what a path of 3.4 degrees takes at the speed flown.
                descending = max(descending, plane.knots * 6.0)
        change = max(-descending * step / 60, min(climbing * step / 60, target - plane.feet))
        plane.feet += change
        plane.vs_fpm = change * 60 / step
        self.track.append((self.t, plane.feet, self.flown_nm))
        arrival = self.engine.flight.arrival
        if arrival is not None and arrival.plan is not None and arrival.plan is not self._plan_seen:
            self._plan_seen = arrival.plan
            self.planned.append((self.flown_nm, arrival.plan.to_run_nm))
        if plane.feet - self._ground_elevation() < 0:
            self.problem("flown into the ground", f"{plane.feet:,.0f} ft, as cleared", stop=True)
        if self.stage == "arrival":
            self.arrival_nm += miles
            path = self.engine.flight.star_path if self.stars else []  # an arrival is flown to its end first
            longest = ARRIVAL_TOO_LONG_NM + sum(distance_nm(*a, *b) for a, b in zip(path, path[1:]))
            if self.arrival_nm > longest and self.lateral[0] != "final":
                self.problem(
                    "vectors never converge", f"{self.arrival_nm:.0f} NM with the destination without reaching final", stop=True
                )
        self._check_destination_controller()
        if self.lateral[0] == "final":
            self._check_final()

    def _check_destination_controller(self) -> None:
        """Close in, the flight must be with the destination's own approach or tower."""
        plane, station = self.plane, self.station
        remaining = distance_nm(plane.lat, plane.lon, self.destination.lat, self.destination.lon)
        ours = station is not None and station.airport is not None and station.airport.ident == self.destination.ident
        if remaining > HANDED_BY_NM or ours or self.handed_to:
            return
        where = station.callsign if station else "nobody"
        self.problem("never handed to the destination", f"still with {where} {remaining:.0f} NM out", stop=True)

    def _check_final(self) -> None:
        position = self._from_final()
        station = self.station
        if position.along_nm < 4 and position.cross_nm < 1 and station is not None and station.kind != "tower":
            self.problem("not handed to tower", f"{position.along_nm:.1f} NM out, still with {station.callsign}", stop=True)
            return
        if self.landing_runway and self.landing_runway != self.approach_runway and self.approach_runway:
            if position.along_nm < 2:
                self._land()  # circling: not flown, see the docs
            return
        if position.along_nm <= 0.2:
            low = self.plane.feet < self.destination.elev_ft + 500
            if position.along_nm > -0.5 and position.cross_nm < 0.5 and low:
                self._land()
            else:
                # Over the threshold off the centreline or high: the approach did not bring the aircraft to the runway.
                self.problem(
                    "no way to land",
                    f"over the threshold {position.cross_nm:.1f} NM off, at {self.plane.feet:,.0f} ft",
                    stop=True,
                )

    def _land(self) -> None:
        plane = self.plane
        information = self.station is not None and vfr.service(self.station) is not None  # lands at its own discretion
        runway = self.landing_runway
        if self.landing_cleared is None and not information:
            self.problem("landed without a landing clearance", f"runway {runway}", stop=True)
            return
        course = _runway_course(self.destination, runway)
        if runway is None or course is None:
            self.problem("no runway to land on", f"runway {runway} at {self.destination.ident}", stop=True)
            return
        if runway != self.approach_runway and self.approach_runway:
            # Circling to another runway is not flown: the aircraft is put on that runway's threshold.
            plane.lat, plane.lon = _moved(*self.engine._threshold(self.destination, runway), course, 0.15)
        plane.heading, plane.feet, plane.on_ground, plane.vs_fpm = course, self.destination.elev_ft, True, 0.0
        plane.knots = LANDING_KT - 10
        self.lateral = ("hold", None)
        self.landed = True
        self.note("pilot", f"landed runway {runway}")
        self.set_stage("landing roll")

    # ---- what the flight looked like --------------------------------------------------------------------------------

    def record(self) -> dict[str, Any]:
        """The flight in one line: its problems by kind and, when it landed, its measures and findings (`flown.py`)."""
        found: dict[str, Any] = {
            "flight": f"{self.origin.ident}-{self.destination.ident}", "aircraft": self.aircraft, "cruise": self.cruise,
            "problems": sorted({kind for kind, _ in self.problems}), "landed": self.landed,
        }  # fmt: skip
        if self.filed:
            found["arrival"] = self.filed[1]
        if not self.landed:
            return found
        found.update(flown.measure(self.track, self.cruise, self.destination.elev_ft))
        found.update(flown.planned(self.planned, self.track[-1][2] if self.track else 0.0))
        found["clearances"] = len(self.descents)
        found["from_approach"] = sum(1 for kind, *_ in self.descents if kind != "center")
        found.update(flown.descents([(given, held, t) for _, _, given, held, t in self.descents], self.destination.elev_ft))
        found["runway"] = self.landing_runway
        if self.joined is not None:
            found["final_nm"], found["join_ft"] = round(self.joined[0], 1), round(self.joined[1] - self.destination.elev_ft)
        if self.above_path_ft is not None:
            found["above_path_ft"] = round(self.above_path_ft)
        found["high_said"] = self.high_said
        found["unworked_nm"] = round(self.unworked_nm)
        found["findings"] = flown.findings(found)
        return found


TURN_PAD_NM = 0.08  # where the pilot turns round at the end of a backtrack: 150 m in from the threshold


def fly_full(
    db: AirportDB, shared: dict, origin_ident: str, destination_ident: str, seed: int = 1, asks: bool = False, stream: int = 0,
    stars: bool = False,
) -> tuple[list[tuple[str, str]], list[str]]:  # fmt: skip
    """One flight from a stand at the origin to a stand at the destination: (problems as (kind, detail), radio work)."""
    return GateToGate(db, shared, origin_ident, destination_ident, seed, asks, stream, stars).run()


def fly_recorded(
    db: AirportDB, shared: dict, origin_ident: str, destination_ident: str, **how: Any
) -> tuple[list, list[str], dict]:
    """`fly_full`, and the flight's record with it: (problems, radio work, record). `how` is what `GateToGate` takes."""
    flight = GateToGate(db, shared, origin_ident, destination_ident, **how)
    problems, said = flight.run()
    return problems, said, flight.record()


def sweep_full(
    db: AirportDB,
    pairs: list[tuple[str, str]],
    progress: Callable | None = None,
    fly: Callable | None = None,
    records: list[dict] | None = None,
    workers: int = 1,
) -> tuple[list[tuple[str, list, list]], float]:
    """Fly each pair gate to gate. Returns ([(flight, problems, radio work)], seconds). `fly` flies one flight:
    `fly_full`, `fly_recorded`, or `mistakes.fly_mistaken` for a pilot who makes mistakes. `records` is filled with
    one record a flight (`GateToGate.record`; the problems alone from a `fly` that gives no record). `workers`: see
    `flights_flown`."""
    started = time.perf_counter()
    results: list[tuple[str, list, list]] = []
    for number, (origin, destination, outcome) in enumerate(flights_flown(db, pairs, fly or fly_full, workers)):
        if progress and number and number % PROGRESS_EVERY == 0:
            failed = sum(1 for _, problems, _ in results if problems)
            progress(how_far(number, len(pairs), failed, time.perf_counter() - started))
        problems, said, *record = outcome
        results.append((f"{origin}-{destination}", problems, said))
        if records is not None:
            kinds = sorted({kind for kind, _ in problems})
            records.append(record[0] if record else {"flight": f"{origin}-{destination}", "problems": kinds})
    return results, time.perf_counter() - started


def full_summary(results: list[tuple[str, list, list]], seconds: float) -> str:
    """Problems grouped by kind, most common first, with example flights and the first one's detail."""
    failed = sum(1 for _, problems, _ in results if problems)
    lines = [f"{len(results)} flights gate to gate in {seconds:.0f} s, {failed} with a problem"]
    kinds = Counter(kind for _, problems, _ in results for kind in {kind for kind, _ in problems})
    for kind, count in kinds.most_common():
        flights = [(name, detail) for name, problems, _ in results for found, detail in problems if found == kind]
        names = list(dict.fromkeys(name for name, _ in flights))
        lines.append(f"  x{count:<4} {kind}   e.g. {' '.join(names[:6])}")
        lines.append("        " + flights[0][1].replace("\n", "\n  "))
    return "\n".join(lines)
