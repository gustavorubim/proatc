"""Whole flights between airports nobody controls, for `proatc verify-flights --alone`.

The pilot of `flights.py`, at fields with no delivery, ground, tower or approach. On the ground at the origin it calls the
radar controller for its clearance and its release. The centre works the approach and sends it to the advisory frequency;
it lands there at its own discretion, leaves the runway, and cancels I F R with the centre on the ground.
"""

from __future__ import annotations

import random
from types import SimpleNamespace
from typing import TYPE_CHECKING

from . import notower
from .atis import SOFT_SURFACES
from .flights import GateToGate
from .ifr import ON_APPROACH, RADAR_KINDS
from .navdata import AirportDB, distance_nm

if TYPE_CHECKING:
    from typing import Any

    from .atis import Issue
    from .engine import Reply
    from .simstate import SimState

CONTROLLED = ("delivery", "ground", "tower", "approach", "departure")
LONG_ENOUGH_M = 1500
NEAREST_NM, FURTHEST_NM = 120, 600
NOT_RELEASED_NM = 3.0  # this close to the threshold, still with the centre


def pick_flights(db: AirportDB, count: int | None, seed: int = 1) -> list[tuple[str, str]]:
    """Pairs of airports with a paved runway, a frequency of their own and no controller, under a centre with radar.
    `db.centers` must be open (`flights.shared_data`).

    One in five is between fields whose identifier is not an ICAO one ("26N", "S88"). They were left out until 0.55.0,
    and what was wrong at them only was not found: they were spoken to as airports outside the United States are."""
    if count is None:
        return [*_pairs(db, None, seed, short=False), *_pairs(db, None, seed, short=True)]
    return [*_pairs(db, count - count // 5, seed, short=False), *_pairs(db, count // 5, seed, short=True)]


def _pairs(db: AirportDB, count: int | None, seed: int, short: bool) -> list[tuple[str, str]]:
    rows = db.db.execute(
        "SELECT DISTINCT a.ident, a.name, a.lat, a.lon FROM airports a JOIN runways r ON r.ident = a.ident "
        "JOIN freqs f ON f.ident = a.ident WHERE r.length_m >= ? AND f.kind IN ('ctaf', 'unicom') "
        f"AND r.surface NOT IN ({','.join(str(code) for code in sorted(SOFT_SURFACES))}) "
        f"AND a.ident NOT IN (SELECT ident FROM freqs WHERE kind IN ({','.join('?' * len(CONTROLLED))})) ORDER BY a.ident",
        (LONG_ENOUGH_M, *CONTROLLED),
    ).fetchall()
    rows = [(ident, lat, lon) for ident, name, lat, lon in rows if not name.startswith("[")]
    rows = [row for row in rows if (len(row[0]) != 4) == short]
    rng = random.Random(seed)
    rng.shuffle(rows)
    centers = db.centers
    assert centers is not None, "opened with `shared_data`, before the airports are picked"
    under = lambda lat, lon: (centre := centers.at(lat, lon)) is not None and not centre.oceanic  # noqa: E731
    pairs: list[tuple[str, str]] = []
    for ident, lat, lon in rows:
        if count is not None and len(pairs) >= count:
            break
        if not under(lat, lon):
            continue
        for _ in range(60):
            other, *there = rng.choice(rows)
            if other != ident and NEAREST_NM <= distance_nm(lat, lon, *there) <= FURTHEST_NM and under(*there):
                pairs.append((ident, other))
                break
    return pairs


class Alone(GateToGate):
    def __init__(self, *args: Any, **how: Any) -> None:
        super().__init__(*args, **how)
        self.released = False  # for departure
        # One flight in two asks the centre for vectors once it is cleared for the approach. No flight did until
        # 0.55.0, and the call failed every time.
        self.wants_vectors = random.Random(f"{self.origin.ident}-{self.destination.ident}").random() < 0.5
        self.on_its_own = False  # sent to the advisory frequency
        self.centre_khz: int | None = None  # the last radar frequency, to cancel on

    def _first_station(self) -> Any:
        found = notower.who_clears(self.engine, self.origin, self._raw())
        return SimpleNamespace(khz=round(float(found[2]) * 1000)) if found else None

    def _raw(self) -> SimState:
        """The sim's own weather with it: no controller at these airports has any to give."""
        weather = self.first_weather
        return {
            **super()._raw(), "wx_qnh_pas": weather.qnh_hpa * 100, "wx_wind_alt_m": [0.0], "wx_wind_kt": [weather.wind_kt],
            "wx_wind_dir": [weather.wind_dir_true], "wx_visibility_sm": weather.visibility_sm,
        }  # fmt: skip

    def _silent(self, raw: SimState) -> None:
        if not self.on_its_own:
            super()._silent(raw)  # else out of range of a frequency with nobody on it: nothing is missed

    def _radio(self, raw: SimState) -> None:
        if self.on_its_own and self.khz is None:
            return  # an airport with no frequency of its own: nothing to say, and nobody to say it to
        super()._radio(raw)
        if self.station is not None and self.station.kind in RADAR_KINDS:
            self.centre_khz = self.khz if not self.on_its_own else self.centre_khz
        if self.stage == "en route" and not raw.get("on_ground") and self.engine.flight.arrival is not None:
            self.set_stage("arrival")

    def _follow(self, station: Any, reply: Reply) -> None:
        radar = self.khz
        super()._follow(station, reply)
        if "change to advisory frequency" in reply.text:
            self.on_its_own, self.handed_to, self.centre_khz = True, "", radar
            if "frequency" not in reply.expect:
                self.khz = None
        if self.stage == "ready" and "released for departure" in reply.text:
            self.released = True
            self.set_stage("takeoff")

    def _next_call(self, station: Any, issue: Issue | None, raw: SimState) -> dict | None:
        flight = self.engine.flight
        if self.stage == "push":
            # Cleared. It taxies by itself and holds short of the runway of its clearance.
            self.departure_runway = flight.runway or self.origin.runways[0].end1
            threshold = self.engine._threshold(self.origin, self.departure_runway)
            self.plane.lat, self.plane.lon = threshold
            self.plane.heading = self._course(self.origin, self.departure_runway)
            self.set_stage("ready")
            return None
        calls: dict[str, dict] | None = None
        wanted = ""
        if self.released and not self.plane.on_ground:
            self.released = False
            calls, wanted = self._calls(station, issue, raw), "Check in"  # "report airborne"
        elif self.stage == "vacated":
            if self.khz != self.centre_khz:
                self.khz = self.centre_khz
                return None
            if flight.rules != "IFR":
                self.set_stage("parked")  # closed on the advisory frequency, which the centre works too
                return None
            calls, wanted = self._calls(station, issue, raw), "Cancel IFR"
        elif self.on_its_own:
            if self.plane.on_ground or station.key in flight.contacted:
                return None
            calls, wanted = self._calls(station, issue, raw), "Inbound"
        elif self.wants_vectors and flight.arrival and flight.arrival.stage in ON_APPROACH and not flight.pending:
            self.wants_vectors = False
            return {"label": "Request vectors", "text": "request vectors", "intent": {"intent": "request_vectors"}}
        if calls is None:
            return super()._next_call(station, issue, raw)
        if wanted not in calls:
            self.problem("no way forward", f"no '{wanted}' call offered by {station.callsign}", stop=True)
        return calls.get(wanted)

    def _heard(self, station: Any, issue: Issue | None, raw: SimState, reply: Reply) -> None:
        super()._heard(station, issue, raw, reply)
        if self.stage == "vacated" and ("cancellation received" in reply.text or "flight cancelled" in reply.text):
            self.set_stage("parked")

    def _check_destination_controller(self) -> None:
        if not self.on_its_own and (self.station is None or self.station.kind != "center"):
            super()._check_destination_controller()

    def _check_final(self) -> None:
        position = self._from_final()
        if not self.on_its_own and position.along_nm < NOT_RELEASED_NM and position.cross_nm < 1:
            self.problem("not released to the advisory frequency", f"{position.along_nm:.1f} NM out", stop=True)
            return
        if position.along_nm <= 0.2:
            off = f"over the threshold {position.cross_nm:.1f} NM off, at {self.plane.feet:,.0f} ft"
            if position.cross_nm < 0.5 and self.plane.feet < self.destination.elev_ft + 500:
                self.landing_cleared = self.landing_runway
                self._land()
            else:
                self.problem("no way to land", off, stop=True)

    def _fly_on_ground(self) -> None:
        if self.stage == "landing roll" and self.plane.knots <= 0:
            self._vacate()
        super()._fly_on_ground()


def fly_alone(db: AirportDB, shared: dict, origin_ident: str, destination_ident: str, **how: Any) -> tuple[list, list[str], dict]:
    """One flight between two airports with no controller: (problems, radio work, record)."""
    flight = Alone(db, shared, origin_ident, destination_ident, **how)
    problems, said = flight.run()
    return problems, said, flight.record()
