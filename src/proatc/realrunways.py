"""The runways an airport is really using, read from the real aircraft landing on them and leaving them.

A digital ATIS says which runways are in use at about seventy-five airports in the United States (`datis.py`).
The real aircraft around the sim (`realtraffic.py`) say it wherever there is ADS-B coverage: an aircraft low on
the extended centreline of a runway, flying towards it and coming down, is landing on it; one low over the same
runway or just past its far end, flying along it and climbing, has just left it.

This is evidence, not an announcement, and it is weighed as such:

- an aircraft counts once for a runway, however many times it is seen there;
- what was seen more than an hour ago is forgotten, and so is what was seen on one end of a runway before the
  other end was last used: the airport has turned round;
- two aircraft are enough to say what the airport is doing whatever the wind (`Observed.sure`); one is believed
  only where the wind allows that runway (`atis.runways_in_use`);
- the real ATIS, where there is one, comes first: it is what the airport announces.

Nothing here asks the network. `RealTraffic` hands every answer of the service to `RunwayWatch.see`, and asks
the service about an airport ahead when `RunwayWatch.due` names one (the flight plan's destination, from two
hundred miles out, until the aircraft is near enough for the usual picture to cover it).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .navdata import Airport, distance_nm
from .vectors import locate

if TYPE_CHECKING:
    from collections.abc import Callable

    from .partyline import _Craft
    from .realtraffic import Aircraft

WINDOW_S = 3600.0  # what was seen longer ago than this is forgotten
SURE = 2  # aircraft: this many say what the airport is doing, whatever the wind
AIRPORTS = 8  # how many airports are watched at once: the ones asked about most recently

# An aircraft on final.
FINAL_FROM_NM, FINAL_TO_NM = 0.3, 8.0  # from the threshold
CROSS_NM, CROSS_PER_NM = 0.15, 0.03  # off the centreline: this much, and this much more for each mile out
ALONG_DEG = 12  # its track within this of the runway's direction
SLOPE_FT_PER_NM, ABOVE_FT, BELOW_FT = 400, 1500, 500  # no higher above the airport than a steep path and this
NOT_CLIMBING_FPM = 200
FINAL_KT = (60, 230)  # slower is a helicopter or a glider, faster is not landing

# An aircraft that has just taken off.
ROLLED = 0.25  # of the runway behind it, at least: the first part is where it is still on the ground
DEPARTED_NM = 3.0  # past the far end
DEPARTED_CROSS_NM = 0.3
DEPARTED_DEG = 15
DEPARTED_FT = 3500  # above the airport
CLIMBING_FPM = 300
DEPARTED_KT = 60

# An airport ahead: the service is asked about it on its own.
AHEAD_FROM_NM = 200.0  # from this far out
AHEAD_EVERY_S = 150.0
AHEAD_RADIUS_NM = 12.0  # around the airport: its finals and its climb-outs
AHEAD_MARGIN_NM = 10.0  # the usual picture covers an airport this far inside its edge

LANDING, DEPARTING = "landing", "departing"


@dataclass(frozen=True)
class Observed:
    """What real aircraft show an airport to be doing. The ends are the airport's own names, most used first."""

    landing: tuple[str, ...] = ()
    departing: tuple[str, ...] = ()
    landed: int = 0  # aircraft seen landing
    departed: int = 0  # aircraft seen leaving
    aircraft: int = 0  # different aircraft in all
    sure: bool = False  # enough of them to stand against the wind

    @property
    def in_use(self) -> frozenset:
        return frozenset(self.landing) | frozenset(self.departing)


def _off(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def _height(one: Aircraft | _Craft) -> float | None:
    """Feet above sea level, as near as the feed gives it without the pressure: good to a few hundred feet."""
    return one.baro_ft if one.baro_ft is not None else one.geom_ft


def uses(airport: Airport, one: Aircraft | _Craft) -> tuple[str, str] | None:
    """(use, runway end) when this aircraft is landing on or has just left one of the airport's runways."""
    if one.on_ground or one.track is None:
        return None
    feet = _height(one)
    if feet is None:
        return None
    above = feet - airport.elev_ft
    if not -BELOW_FT <= above <= SLOPE_FT_PER_NM * FINAL_TO_NM + ABOVE_FT:
        return None
    if distance_nm(airport.lat, airport.lon, one.lat, one.lon) > FINAL_TO_NM + 6:
        return None
    best: tuple[float, str, str] | None = None  # (off the centreline, use, end)
    for runway in airport.runways:
        length_nm = runway.length_m / 1852
        for (end, course), threshold in zip(runway.ends(), ((runway.lat1, runway.lon1), (runway.lat2, runway.lon2)), strict=True):
            off = _off(one.track, course)
            if off > max(ALONG_DEG, DEPARTED_DEG):
                continue
            found = None
            final = locate(one.lat, one.lon, threshold, course)  # along: miles before the threshold
            if (
                off <= ALONG_DEG
                and FINAL_FROM_NM <= final.along_nm <= FINAL_TO_NM
                and final.cross_nm <= CROSS_NM + CROSS_PER_NM * final.along_nm
                and above <= SLOPE_FT_PER_NM * final.along_nm + ABOVE_FT
                and one.vertical_fpm <= NOT_CLIMBING_FPM
                and FINAL_KT[0] <= one.speed_kt <= FINAL_KT[1]
            ):
                found = (final.cross_nm, LANDING, end)
            rolled = -final.along_nm  # miles past the threshold, down the runway
            if (
                found is None
                and ROLLED * length_nm <= rolled <= length_nm + DEPARTED_NM
                and final.cross_nm <= DEPARTED_CROSS_NM
                and above <= DEPARTED_FT
                and one.vertical_fpm >= CLIMBING_FPM
                and one.speed_kt >= DEPARTED_KT
            ):
                found = (final.cross_nm, DEPARTING, end)
            if found and (best is None or found[0] < best[0]):
                best = found  # of two parallels, the one it is nearer the centreline of
    return (best[1], best[2]) if best else None


def read(airport: Airport, seen: dict[tuple[str, str, str], float], now: float) -> Observed | None:
    """What the airport is doing, from when each aircraft was last seen using each runway end:
    `seen[(use, end, aircraft)]`."""
    opposite = {runway.end1: runway.end2 for runway in airport.runways} | {runway.end2: runway.end1 for runway in airport.runways}
    order = [end for runway in airport.runways for end in (runway.end1, runway.end2)]
    chosen: dict[str, list[str]] = {}
    counted: dict[str, set[str]] = {}
    for use in (LANDING, DEPARTING):
        by_end: dict[str, dict[str, float]] = {}
        for (kind, end, craft), at in seen.items():
            if kind == use and now - at <= WINDOW_S and end in opposite:
                by_end.setdefault(end, {})[craft] = at
        ends: list[tuple[int, str]] = []
        counted[use] = set()
        for end, seen_at in by_end.items():
            turned = max(by_end.get(opposite[end], {}).values(), default=-1e18)  # when the other end was last used
            since = {name for name, at in seen_at.items() if at > turned}
            if since:
                ends.append((len(since), end))
                counted[use] |= since
        ends.sort(key=lambda found: (-found[0], order.index(found[1])))
        chosen[use] = [end for _, end in ends]
    landing, departing = chosen[LANDING], chosen[DEPARTING]
    if not landing and not departing:
        return None
    aircraft = counted[LANDING] | counted[DEPARTING]
    # Landing one way and leaving the other on the same runway is how a few airports work, and how every airport
    # looks while it turns round: each half then has to stand on its own.
    opposed = any(opposite[end] in departing for end in landing)
    if opposed:
        sure = len(counted[LANDING]) >= SURE and len(counted[DEPARTING]) >= SURE
    else:
        sure = len(aircraft) >= SURE
    return Observed(tuple(landing), tuple(departing), len(counted[LANDING]), len(counted[DEPARTING]), len(aircraft), sure)


class RunwayWatch:
    """The airports being watched, and what real aircraft have been seen doing at each."""

    def __init__(self, clock: Callable = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._airports: dict[str, Airport] = {}  # the last asked about last
        self._ahead: set[str] = set()  # asked about before the aircraft is near: the flight plan's destination
        self._seen: dict[str, dict[tuple[str, str, str], float]] = {}
        self._asked_at: dict[str, float] = {}  # when the service was last asked about an airport ahead
        self._last: list = []  # the aircraft of the last answer, for an airport that is asked about just after it

    def runways(self, airport: Airport, ahead: bool = False) -> Observed | None:
        """What this airport is seen to be doing; None while nothing has been seen. Asking starts the watch."""
        ident = airport.ident
        with self._lock:
            new = ident not in self._airports
            self._airports[ident] = self._airports.pop(ident, airport)  # moved to the end: asked about now
            if ahead:
                self._ahead.add(ident)
            for old in list(self._airports)[:-AIRPORTS]:
                if old not in self._ahead:
                    del self._airports[old]
                    self._seen.pop(old, None)
            last = list(self._last) if new else []
        if last:
            self.see(last, only=ident)
        with self._lock:
            return read(airport, self._seen.get(ident, {}), self._clock())

    def ahead(self, idents: list | tuple) -> None:
        """The airports to be watched from far out are these and no others: a new flight plan."""
        with self._lock:
            self._ahead = {ident for ident in idents if ident}

    def see(self, aircraft: list, now: float | None = None, only: str | None = None) -> None:
        """Take in the aircraft of one answer of the service."""
        with self._lock:
            airports = [one for ident, one in self._airports.items() if only in (None, ident)]
            if only is None:
                self._last = list(aircraft)
        found = []
        for airport in airports:
            for one in aircraft:
                use = uses(airport, one)
                if use:
                    found.append((airport.ident, (*use, one.hex), one.seen_at))
        now = self._clock() if now is None else now
        with self._lock:
            for ident, key, at in found:
                seen = self._seen.setdefault(ident, {})
                seen[key] = max(seen.get(key, -1e18), at)
            for seen in self._seen.values():
                for key in [key for key, at in seen.items() if now - at > WINDOW_S]:
                    del seen[key]

    def due(self, where: tuple[float, float], covered_nm: float, now: float) -> Airport | None:
        """An airport ahead that it is time to ask the service about, if any: one being watched from far out,
        within AHEAD_FROM_NM, that the picture around the aircraft does not cover."""
        with self._lock:
            for ident in sorted(self._ahead):
                airport = self._airports.get(ident)
                if airport is None or now - self._asked_at.get(ident, -1e18) < AHEAD_EVERY_S:
                    continue
                miles = distance_nm(*where, airport.lat, airport.lon)
                if covered_nm - AHEAD_MARGIN_NM < miles <= AHEAD_FROM_NM:
                    return airport
        return None

    def asked(self, ident: str, now: float) -> None:
        with self._lock:
            self._asked_at[ident] = now

    def summary(self) -> dict[str, dict]:
        """What is seen at each watched airport where something is: for the map and the flight's journal."""
        with self._lock:
            airports = list(self._airports.values())
            seen = {ident: dict(found) for ident, found in self._seen.items()}
        now = self._clock()
        out = {}
        for airport in airports:
            found = read(airport, seen.get(airport.ident, {}), now)
            if found:
                out[airport.ident] = {
                    "landing": list(found.landing),
                    "departing": list(found.departing),
                    "landed": found.landed,
                    "departed": found.departed,
                    "aircraft": found.aircraft,
                    "sure": found.sure,
                }
        return out
