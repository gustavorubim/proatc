"""The callsign of each aircraft: what was typed for it last, by the aircraft's file and its livery.

A pilot who flies several aircraft gives each its own callsign once. It comes back with the aircraft, and another aircraft
does not fly under it. A callsign typed before the sim was there is for the first aircraft seen.

The sim numbers the liveries of an aircraft, and gives the folder of the one in use. X-Plane's own list of datarefs says of
the folder: "slow dataref, don't read a lot". So the number is watched, and the folder is asked for only when the aircraft
or the number has changed and has stayed so for two looks: while an aircraft loads, one changes before the other."""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from .outside import read_json
from .radiopower import aircraft_of
from .xpbridge import SimUnavailable

if TYPE_CHECKING:
    from collections.abc import Callable

    from .xpbridge import XPBridge

log = logging.getLogger(__name__)
LIVERY = "sim/aircraft/view/acf_livery_path"
LOOK_EVERY_S = 1.0
KNOWN = 500  # aircraft remembered


class Airframes(threading.Thread):
    """`changed` is told the callsign of the aircraft each time another one, or another livery, is loaded."""

    def __init__(self, bridge: XPBridge, path: Path, changed: Callable[[str], None]) -> None:
        super().__init__(name="airframes", daemon=True)
        self.bridge, self.changed = bridge, changed
        self._path = path
        self._halt, self._lock = threading.Event(), threading.Lock()
        self._seen: tuple | None = None  # the aircraft and the number of its livery at the last look
        self._known: tuple | None = None  # those the name below is of
        self.name_of = ""  # the aircraft and its livery, as remembered; empty until one is seen
        self._callsigns: dict[str, str] = {}
        try:
            kept = read_json(path.read_text(encoding="utf-8")) if path.exists() else {}
            self._callsigns = {str(name): str(callsign) for name, callsign in kept.items() if callsign}
        except (OSError, ValueError, AttributeError):
            log.warning("the callsigns of the aircraft could not be read: they are asked for again")

    def run(self) -> None:
        while not self._halt.wait(LOOK_EVERY_S):
            try:
                self.look()
            except Exception:
                log.exception("the callsign of this aircraft could not be looked up")

    def close(self) -> None:
        self._halt.set()

    def look(self) -> None:
        if not self.bridge.connected:
            return
        state = self.bridge.snapshot()
        now = (aircraft_of(state), state.get("livery"))
        if not now[0] or now == self._known:
            return
        if now != self._seen:
            self._seen = now
            return
        try:
            livery = self.bridge.read_text(LIVERY)
        except SimUnavailable:
            return  # asked again at the next look
        self._known, self.name_of = now, f"{now[0]} | {livery.replace(chr(92), '/').strip('/ ')}"
        self.changed(self.callsign())

    def callsign(self) -> str:
        """What was typed for this aircraft; empty when nothing was, or none is known yet."""
        with self._lock:
            return self._callsigns.get(self.name_of, "")

    def remember(self, callsign: str) -> bool:
        """Keep this callsign for the aircraft there is; an empty one forgets it. False while none is known."""
        if not self.name_of:
            return False
        with self._lock:
            self._callsigns.pop(self.name_of, None)
            if callsign:
                self._callsigns[self.name_of] = callsign
            self._callsigns = dict(list(self._callsigns.items())[-KNOWN:])
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                fresh = self._path.with_suffix(".new")
                fresh.write_text(json.dumps(self._callsigns, indent=1), encoding="utf-8")
                fresh.replace(self._path)
            except OSError:
                log.warning("the callsign of this aircraft could not be kept")
        return True
