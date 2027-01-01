"""Other aircraft: X-Plane's AI traffic, as the sim reports it on its TCAS datarefs, and, when the user has
switched it on, the real aircraft around the same place (`realtraffic.py`).

The TCAS datarefs also carry what a plugin draws in the sim when it takes over the TCAS: LiveTraffic's real
aircraft, an online network's. LiveTraffic (through XPMP2) leaves their weight on wheels at zero, so on the
ground or not is told from where an aircraft is too: on a runway is on its surface (`SIM_ON_RUNWAY_NM`), and on
final is above the ground before the threshold (`FINAL_FLOOR_FT`). Without that, aircraft parked near either end
of a runway were taken to be on final and aircraft holding short to be on it, and a backtrack was never cleared.

The app does not control those aircraft. It sees them, so a controller can call traffic, hold a departure for an
aircraft on final, tell an arrival it is number two, and send it around if the runway is still occupied.

A real aircraft is not in the sim and was never spaced for the user. It is looked at more narrowly than one of
the sim's (the same direction of the same runway, the nearer of two parallels, converging before it is called),
and `fitting.py` decides how long a controller lets it hold the user up.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import phraseology as say
from .navdata import Airport, Runway, bearing, distance_nm, wrap_lon
from .vectors import locate

if TYPE_CHECKING:
    from .simstate import SimState, Slots

ADVISORY_NM = 6
ADVISORY_FT = 1500
REPEAT_AFTER_S = 180
FINAL_NM = 6  # how far out an aircraft on final matters to a departure
FINAL_BLOCKS_NM = 4
# The sim's aircraft, and a plugin's in its TCAS slots.
SIM_ON_RUNWAY_NM = 0.02  # 37 m from the centreline: on the surface of a runway up to 60 m wide, short of a holding point
FINAL_FLOOR_FT = 20  # on final is at least this high over the airport, and FINAL_FLOOR_FT_PER_NM more a mile out:
FINAL_FLOOR_FT_PER_NM = 100  # a third of a three degree path. Lower is an aircraft on the ground (or a wheels flag of 0)
OWN_ECHO_M = 30  # a target this close to the user's aircraft, and OWN_ECHO_FT, is the user's own drawn again by a plugin
OWN_ECHO_FT = 100
CLOCK = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]

# Real aircraft only.
REAL_INDEX = 1_000_000  # a real aircraft's number among the targets: this plus its 24-bit address
REAL_ON_RUNWAY_NM = 0.025  # 46 m from the centreline: its own GPS position, so no nearer taxiway is taken for the runway
REAL_OVER_RUNWAY_FT = 300  # in the air this low over the runway and along it: touching down, or lifting off
REAL_OVER_RUNWAY_NM = 0.05  # of the centreline, for one in the air
DEPARTING_WITHIN_NM = 0.35  # lined up no further than this along the runway: it is taking off, not landing
REAL_ALONG_DEG = 20  # on a runway and pointing within this of its direction: using it, not crossing it (a fast exit leaves at 30)
PARALLEL_DEG = 12  # runways within this of each other's direction are parallels
CONVERGING_NM = 2.0  # a real aircraft is called as traffic when it will pass this close
CONVERGING_S = 150  # within this time
CLOSE_NM = 2.0  # or is this close already


@dataclass
class Target:
    index: int
    lat: float
    lon: float
    altitude_ft: float
    heading_true: float
    vertical_fpm: float
    on_ground: bool
    kind: str = ""  # ICAO type, when the sim gives one
    real: bool = False  # from the real-traffic feed: not in the sim
    ident: str = ""  # what the map knows it by: "sim3", or a real aircraft's address
    callsign: str = ""
    speed_kt: float = 0.0
    heading_known: bool = True


def _slots(value: Slots | None) -> list[float | None]:
    return value if isinstance(value, list) else []


def _slot(slots: list[float | None], index: int) -> float:
    value = slots[index] if index < len(slots) else 0.0
    return 0.0 if value is None else value


def _heading(raw: SimState) -> float:
    """The user's heading, true if the sim gives it, else magnetic."""
    true = raw.get("heading_true")
    return true if true is not None else raw.get("heading_mag") or 0.0


def sim_targets(raw: SimState) -> list[Target]:
    """The other aircraft the sim is tracking. Slot 0 is the user's own, and so is one a plugin draws where the
    user is."""
    lats, lons, eles = raw.get("tcas_lat"), raw.get("tcas_lon"), raw.get("tcas_ele_m")
    if not isinstance(lats, list) or not isinstance(lons, list) or not isinstance(eles, list):
        return []
    headings, rates = _slots(raw.get("tcas_heading")), _slots(raw.get("tcas_vs_fpm"))
    wheels = _slots(raw.get("tcas_on_ground"))
    found = []
    own_lat, own_lon, own_ele = raw.get("lat"), raw.get("lon"), raw.get("elevation_m") or 0.0
    for index in range(1, min(len(lats), len(lons), len(eles))):
        lat, lon, ele = lats[index], lons[index], eles[index]
        if lat is None or lon is None or ele is None:
            continue  # a number the sim could not write (null): nothing to place
        if abs(lat) < 1e-6 and abs(lon) < 1e-6:
            continue  # an empty slot
        if (
            isinstance(own_lat, int | float)
            and isinstance(own_lon, int | float)
            and abs(ele - own_ele) / 0.3048 < OWN_ECHO_FT
            and distance_nm(own_lat, own_lon, lat, lon) * 1852 < OWN_ECHO_M
        ):
            continue  # the user's own aircraft
        found.append(
            Target(
                index,
                lat,
                lon,
                ele / 0.3048,
                _slot(headings, index),
                _slot(rates, index),
                bool(wheels[index]) if index < len(wheels) else False,
                ident=f"sim{index}",
            )
        )
    return found


def real_targets(raw: SimState) -> list[Target]:
    """The real aircraft a controller may act on: those the feed gave that nothing rules out (`realtraffic.screen`)."""
    entries = raw.get("real_traffic")
    found = []
    for entry in entries if isinstance(entries, list) else []:
        try:
            if entry.get("ignored"):
                continue
            on_ground = bool(entry["on_ground"])
            heading = entry.get("heading_true")
            numbers = (entry["lat"], entry["lon"], 0.0 if on_ground else entry["altitude_ft"], heading or 0.0)
            if not all(math.isfinite(float(number)) for number in numbers):
                continue
            found.append(
                Target(
                    REAL_INDEX + int(str(entry["id"]), 16),
                    float(entry["lat"]),
                    float(entry["lon"]),
                    0.0 if on_ground else float(entry["altitude_ft"]),
                    float(heading) if heading is not None else 0.0,
                    float(entry.get("vertical_fpm") or 0.0),
                    on_ground,
                    str(entry.get("kind") or ""),
                    True,
                    str(entry["id"]),
                    str(entry.get("callsign") or ""),
                    float(entry.get("speed_kt") or 0.0),
                    heading is not None,
                )
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            continue  # an entry that is not what the feed writes: left out
    return found


def targets(raw: SimState, real: bool | None = None) -> list[Target]:
    """Every other aircraft: the sim's, then the real ones. `real` False is the sim's only, True the real only."""
    return ([] if real else sim_targets(raw)) + ([] if real is False else real_targets(raw))


def _clock(own_heading: float, bearing_to: float) -> int:
    hour = round(((bearing_to - own_heading) % 360) / 30) % 12
    return hour or 12


def converging(raw: SimState, target: Target, miles: float) -> bool:
    """Whether an aircraft is a conflict worth a call: close already, or on its way to pass close. In a busy
    terminal area most of what is within six miles is on its way somewhere else."""
    if miles <= CLOSE_NM:
        return True
    own_kt = (raw.get("groundspeed_ms") or 0.0) * 1.94384
    own_track = _heading(raw)
    # Positions in miles east and north of the user's aircraft, speeds in miles a second.
    x = wrap_lon(target.lon - raw["lon"]) * 60 * math.cos(math.radians(raw["lat"]))
    y = (target.lat - raw["lat"]) * 60
    vx = (target.speed_kt * math.sin(math.radians(target.heading_true)) - own_kt * math.sin(math.radians(own_track))) / 3600
    vy = (target.speed_kt * math.cos(math.radians(target.heading_true)) - own_kt * math.cos(math.radians(own_track))) / 3600
    speed2 = vx * vx + vy * vy
    if speed2 < 1e-12:
        return False  # keeping station: as far apart later as now
    when = -(x * vx + y * vy) / speed2
    if not 0 <= when <= CONVERGING_S:
        return False  # moving apart, or a long way off yet
    return math.hypot(x + vx * when, y + vy * when) <= CONVERGING_NM


def advisory(raw: SimState, seen: dict[int, float], now: float, called: list | None = None) -> str | None:
    """'traffic, two o'clock, five miles, opposite direction, one thousand feet above', for the nearest conflict.
    `called`, when given, is handed the aircraft that was called."""
    if "lat" not in raw or bool(raw.get("on_ground", True)):
        return None
    own_ft = (raw.get("elevation_m") or 0.0) / 0.3048
    heading = _heading(raw)
    nearest = None
    for target in targets(raw):
        if target.on_ground or now - seen.get(target.index, -1e9) < REPEAT_AFTER_S:
            continue
        miles = distance_nm(raw["lat"], raw["lon"], target.lat, target.lon)
        if miles <= ADVISORY_NM and abs(target.altitude_ft - own_ft) <= ADVISORY_FT and (nearest is None or miles < nearest[0]):
            if target.real and not converging(raw, target, miles):
                continue
            nearest = (miles, target)
    if nearest is None:
        return None
    miles, target = nearest
    seen[target.index] = now
    if called is not None:
        called.append(target)
    hour = _clock(heading, bearing(raw["lat"], raw["lon"], target.lat, target.lon))
    crossing = abs((target.heading_true - heading + 180) % 360 - 180)
    direction = "same direction" if crossing < 45 else "opposite direction" if crossing > 135 else "crossing"
    gap = round((target.altitude_ft - own_ft) / 100) * 100
    if abs(gap) < 300:
        level = "same altitude"
    else:
        level = f"{say.altitude(abs(gap))} feet {'above' if gap > 0 else 'below'}"
    return f"traffic, {CLOCK[hour]} o'clock, {say.miles(max(1, round(miles)))}, {direction}, {level}"


def _runway_for(airport: Airport, ident: str) -> Runway | None:
    return next((r for r in airport.runways if ident in (r.end1, r.end2)), None)


def _threshold_and_course(runway: Runway, ident: str) -> tuple[tuple[float, float], float]:
    (end1, heading1), (end2, heading2) = runway.ends()
    if ident == end1:
        return (runway.lat1, runway.lon1), heading1
    return (runway.lat2, runway.lon2), heading2


def _nearer_parallel(airport: Airport, runway: Runway, course: float, target: Target, cross_nm: float) -> bool:
    """Whether the aircraft is nearer the centreline of another runway in the same direction: on final for 28R,
    not for 28L, though both are within half a mile of it."""
    for other in airport.runways:
        if other is runway:
            continue
        for end, heading in other.ends():
            if abs((heading - course + 180) % 360 - 180) > PARALLEL_DEG:
                continue
            threshold, _ = _threshold_and_course(other, end)
            if locate(target.lat, target.lon, threshold, heading).cross_nm < cross_nm:
                return True
    return False


def final_targets(
    raw: SimState,
    airport: Airport,
    ident: str,
    exclude_beyond_nm: float = FINAL_NM,
    real: bool | None = None,
    from_nm: float = 0.0,
) -> list[tuple[float, Target]]:
    """The other aircraft on final for this runway, each with its distance from the threshold, nearest first. With
    `from_nm`, those that are at least that far out."""
    runway = _runway_for(airport, ident)
    if not runway:
        return []
    threshold, course = _threshold_and_course(runway, ident)
    found = []
    for target in targets(raw, real):
        if target.on_ground:
            continue
        position = locate(target.lat, target.lon, threshold, course)
        aligned = abs((target.heading_true - course + 180) % 360 - 180) < 40
        low = target.altitude_ft < airport.elev_ft + 400 * max(position.along_nm, 1) + 800
        if from_nm < position.along_nm <= exclude_beyond_nm and position.cross_nm < 0.5 and aligned and low:
            floor = airport.elev_ft + FINAL_FLOOR_FT + FINAL_FLOOR_FT_PER_NM * position.along_nm
            if not target.real and target.altitude_ft < floor:
                continue  # on the ground, whatever its wheels flag says: a stand, a holding point, another airfield
            if _nearer_parallel(airport, runway, course, target, position.cross_nm):
                continue
            found.append((position.along_nm, target))
    return sorted(found, key=lambda one: one[0])


def final_target(
    raw: SimState,
    airport: Airport,
    ident: str,
    exclude_beyond_nm: float = FINAL_NM,
    real: bool | None = None,
    from_nm: float = 0.0,
) -> tuple[float, Target] | None:
    """The nearest other aircraft on final for this runway, with its distance from the threshold, if any. With
    `from_nm`, the nearest that is at least that far out."""
    found = final_targets(raw, airport, ident, exclude_beyond_nm, real, from_nm)
    return found[0] if found else None


def on_final(
    raw: SimState, airport: Airport, ident: str, exclude_beyond_nm: float = FINAL_NM, real: bool | None = None
) -> float | None:
    """Distance from the threshold of the nearest other aircraft on final for this runway, if any."""
    found = final_target(raw, airport, ident, exclude_beyond_nm, real)
    return found[0] if found else None


def runway_target(
    raw: SimState, airport: Airport, ident: str, real: bool | None = None, either_way: bool = False
) -> Target | None:
    """Another aircraft on this runway, on the ground, if any. A real one counts only while it uses the runway
    the way `ident` is used (or, with `either_way`, in either direction): one crossing it, or using it the other
    way at an airport that is really landing the other way, is not this airport's traffic. One in the air low
    over the runway and along it counts too: between two answers of the feed an arrival is carried on past the
    threshold still flying, and it is no longer on final."""
    runway = _runway_for(airport, ident)
    if not runway:
        return None
    threshold, course = _threshold_and_course(runway, ident)
    length_nm = runway.length_m / 1852
    for target in targets(raw, real):
        if not target.on_ground and target.altitude_ft > airport.elev_ft + (REAL_OVER_RUNWAY_FT if target.real else 60):
            continue
        # Along the runway from its threshold, in the landing direction.
        position = locate(target.lat, target.lon, threshold, (course + 180) % 360)
        if not -0.05 < position.along_nm < length_nm + 0.05:
            continue
        if not target.real:
            if position.cross_nm < SIM_ON_RUNWAY_NM:
                return target  # whichever way it points: lined up, rolling, or crossing
            continue
        off = abs((target.heading_true - course + 180) % 360 - 180)
        along = off < REAL_ALONG_DEG or (either_way and off > 180 - REAL_ALONG_DEG)
        near = REAL_ON_RUNWAY_NM if target.on_ground else REAL_OVER_RUNWAY_NM
        if position.cross_nm < near and target.heading_known and along:
            return target
    return None


def departing(target: Target, runway: Runway) -> bool:
    """Whether an aircraft on this runway is lined up at the start of it, or has begun to roll: it is taking off."""
    for ident, course in runway.ends():
        threshold, _ = _threshold_and_course(runway, ident)
        along = -locate(target.lat, target.lon, threshold, course).along_nm
        lined_up = target.heading_known and abs((target.heading_true - course + 180) % 360 - 180) < REAL_ALONG_DEG
        if lined_up and -0.05 < along < DEPARTING_WITHIN_NM:
            return True
    return False


def on_runway(raw: SimState, airport: Airport, ident: str, real: bool | None = None) -> bool:
    """Whether another aircraft is on this runway, on the ground."""
    return runway_target(raw, airport, ident, real) is not None


def miles_word(miles: float) -> str:
    return say.digits(max(1, math.ceil(miles)))


def mile_final(miles: float) -> str:
    """'a three mile final', and 'an eight mile final'."""
    word = miles_word(miles)
    return f"{'an' if word.startswith('eight') else 'a'} {word} mile final"
