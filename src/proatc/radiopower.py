"""Whether the aircraft's radios have power. One that has none hears nothing and is heard by nobody.

The sim says how many volts there are on the electrical buses, and whether each COM radio's own switch is on. An add-on
aircraft that simulates its own electrics may leave either at zero for good, with everything in the cockpit working. So a
zero counts only for an aircraft that has shown the same value as on at some time: what has been seen is kept, by aircraft,
and a flight that begins cold and dark is then silent from its first moment."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)
LIVE_VOLTS = 5.0  # a bus below this feeds nothing: starting an engine takes a battery down to 8 or 9
OFF_FOR_S = 2.0  # a bus that changes from one source to another is dead for a moment
KNOWN = 200  # aircraft remembered


def _volts(value) -> float | None:
    numbers = value if isinstance(value, list) else [value]
    found = [float(one) for one in numbers if isinstance(one, (int, float)) and not isinstance(one, bool)]
    return max(found) if found else None


def aircraft_of(state: dict) -> str:
    """The aircraft as the sim files it; two makers' A320 are not the same one."""
    return str(state.get("aircraft_file") or state.get("aircraft_type") or "").replace("\\", "/").strip()


class RadioPower:
    def __init__(self, path: Path | None = None, clock=time.monotonic):
        self.enabled = True
        self._path, self._clock, self._lock = path, clock, threading.Lock()
        self._off_since: dict[str, float] = {}  # "volts", "com1", "com2" -> since when it has been at nothing
        self._aircraft = ""
        self._shown: dict[str, list[str]] = {}  # aircraft -> which of the three it has shown as on
        try:
            kept = json.loads(path.read_text(encoding="utf-8")) if path and path.exists() else {}
            self._shown = {str(name): [str(one) for one in seen] for name, seen in kept.items() if isinstance(seen, list)}
        except (OSError, ValueError, AttributeError):
            log.warning("what is known of the aircraft's radios could not be read: it is learned again")

    def off(self, state: dict) -> list[int]:
        """The COM radios (1, 2) that have no power now."""
        aircraft = aircraft_of(state)
        if not self.enabled or not aircraft:
            return []
        now, volts = self._clock(), _volts(state.get("bus_volts"))
        on = {"volts": None if volts is None else volts >= LIVE_VOLTS}
        for number in (1, 2):
            switch = state.get(f"com{number}_power")
            on[f"com{number}"] = None if switch is None else bool(switch)
        with self._lock:
            if aircraft != self._aircraft:
                self._aircraft, self._off_since = aircraft, {}
            shown = self._shown.get(aircraft, [])
            new = [name for name, state_now in on.items() if state_now and name not in shown]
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
        return [number for number in (1, 2) if "volts" in dead or f"com{number}" in dead]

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
