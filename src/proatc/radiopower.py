"""Whether the aircraft's radios have power. One that has none hears nothing and is heard by nobody.

The sim says how many volts there are on the electrical buses, and whether each COM radio's own switch is on. An add-on
aircraft that simulates its own electrics may leave either at zero for good, with everything in the cockpit working. So a
zero counts only for an aircraft that has shown the same value as on, for a minute without a break (the sim's own values
stand for a moment while an aircraft loads, before the add-on takes them over). What has been seen is kept, by aircraft, and
a flight that begins cold and dark is then silent from its first moment.

A silence that is wrong is worse than a voice that is wrong. So an aircraft that is moving, or has an engine running,
and seems to have no radio at all is not believed: it is heard."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .outside import read_json

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from .simstate import SimState

log = logging.getLogger(__name__)
LIVE_VOLTS = 5.0  # a bus below this feeds nothing: starting an engine takes a battery down to 8 or 9
ON_FOR_S = 60.0  # on for this long without a break: the aircraft reports it, and a zero will mean off
BURNING_KG_S = 0.0002  # an engine at idle burns more: a Cessna 172 about 0.0008
MOVING_MS = 15.0  # as fast as this it is taking off, flying or landing
OFF_FOR_S = 2.0  # a bus that changes from one source to another is dead for a moment
KNOWN = 200  # aircraft remembered


def _number(value: Any) -> float | None:
    """A value of the sim's as a number, or None for anything else, "not a number" included."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _volts(value: Any) -> float | None:
    found = [one for one in map(_number, value if isinstance(value, list) else [value]) if one is not None]
    return max(found) if found else None


def _alive(state: SimState) -> bool:
    """Moving, or with an engine running: an aircraft that is not powered down."""
    flow = state.get("fuel_flow_kg_s")
    burning = [_number(one) or 0.0 for one in (flow if isinstance(flow, list) else [flow])]
    return (_number(state.get("groundspeed_ms")) or 0.0) >= MOVING_MS or max(burning, default=0.0) > BURNING_KG_S


def aircraft_of(state: SimState) -> str:
    """The aircraft as the sim files it; two makers' A320 are not the same one."""
    return str(state.get("aircraft_file") or state.get("aircraft_type") or "").replace("\\", "/").strip()


class RadioPower:
    def __init__(self, path: Path | None = None, clock: Callable = time.monotonic) -> None:
        self.enabled = True
        self._path, self._clock, self._lock = path, clock, threading.Lock()
        self._off_since: dict[str, float] = {}  # "volts", "com1", "com2" -> since when it has been at nothing
        self._on_since: dict[str, float] = {}
        self._aircraft = ""
        self._shown: dict[str, list[str]] = {}  # aircraft -> which of the three it has shown as on
        try:
            kept = read_json(path.read_text(encoding="utf-8")) if path and path.exists() else {}
            self._shown = {str(name): [str(one) for one in seen] for name, seen in kept.items() if isinstance(seen, list)}
        except (OSError, ValueError, AttributeError):
            log.warning("what is known of the aircraft's radios could not be read: it is learned again")

    def off(self, state: SimState) -> list[int]:
        """The COM radios (1, 2) that have no power now."""
        aircraft = aircraft_of(state)
        if not self.enabled or not aircraft:
            return []
        now, volts = self._clock(), _volts(state.get("bus_volts"))
        on = {"volts": None if volts is None else volts >= LIVE_VOLTS}
        for number, power in ((1, state.get("com1_power")), (2, state.get("com2_power"))):
            switch = _number(power)
            on[f"com{number}"] = None if switch is None else switch != 0
        with self._lock:
            if aircraft != self._aircraft:
                self._aircraft, self._off_since, self._on_since = aircraft, {}, {}
            shown = self._shown.get(aircraft, [])
            new = []
            for name, state_now in on.items():
                if not state_now:
                    self._on_since.pop(name, None)
                elif now - self._on_since.setdefault(name, now) >= ON_FOR_S and name not in shown:
                    new.append(name)
            if new:
                self._shown.pop(aircraft, None)
                self._shown[aircraft] = shown = [*shown, *new]
                self._shown = dict(list(self._shown.items())[-KNOWN:])
                self._keep()
            dead = set()
            for name, state_now in on.items():
                if state_now is not False or name not in shown:
                    self._off_since.pop(name, None)
                elif now - self._off_since.setdefault(name, now) >= OFF_FOR_S:
                    dead.add(name)
        off = [number for number in (1, 2) if "volts" in dead or f"com{number}" in dead]
        return [] if len(off) == 2 and _alive(state) else off

    def _keep(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self._path.with_suffix(".new")
            fresh.write_text(json.dumps(self._shown, indent=1), encoding="utf-8")
            fresh.replace(self._path)
        except OSError:
            log.warning("what is known of the aircraft's radios could not be kept")
