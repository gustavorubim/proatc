"""X-Plane's own ATIS, silent while Pro ATC plays its own: tuned to one frequency, both would be heard at once.

X-Plane has a switch for it (sim/atc/atis_enabled). It is put off once the sim is connected, and again when it is found
on: a sim that was started again has it on. It is put back on as the engine ends. One that was off already is left as it
was found, off.

An engine that crashed could not put it back. So a file says that it was Pro ATC that put it off, from just before until
it is on again, and the next one to end sees to it."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from .xpbridge import SimUnavailable

if TYPE_CHECKING:
    from .xpbridge import XPBridge

log = logging.getLogger(__name__)
KEY = "sim_atis"  # of xpbridge.DATAREFS
LOOK_EVERY_S = 1.0
ANSWER_WITHIN_S = 1.0  # an engine that ends is given two seconds, and may have to wait for a look to finish


class SimAtis(threading.Thread):
    def __init__(self, bridge: XPBridge, note: Path, enabled: bool = True) -> None:
        super().__init__(name="sim-atis", daemon=True)
        self.bridge, self.enabled = bridge, enabled
        self._note = note
        self._halt, self._lock = threading.Event(), threading.Lock()
        self._failed = ""

    def run(self) -> None:
        while not self._halt.wait(LOOK_EVERY_S):
            self.look()

    def look(self) -> None:
        """Put the switch where it belongs, if it is not there."""
        with self._lock:
            if self._halt.is_set() or not self.bridge.connected:
                return
            on = self.bridge.snapshot().get(KEY)
            if on is None:
                return  # a sim without the switch
            try:
                if self.enabled and on:
                    self._note.parent.mkdir(parents=True, exist_ok=True)
                    self._note.touch()  # before, not after: the engine may end in between
                    self.bridge.write(KEY, 0, timeout=ANSWER_WITHIN_S)
                elif not self.enabled and self._note.exists():
                    self._give_back()
            except (SimUnavailable, OSError) as error:
                if str(error) != self._failed:  # the same fault again each second: said once
                    self._failed = str(error)
                    log.warning("X-Plane's own ATIS could not be switched: %s", error)

    def _give_back(self) -> None:
        self.bridge.write(KEY, 1, timeout=ANSWER_WITHIN_S)
        self._note.unlink(missing_ok=True)

    def close(self) -> None:
        """The engine is ending. Nothing is put off after this."""
        self._halt.set()
        with self._lock:
            try:
                if self._note.exists():
                    self._give_back()
            except (SimUnavailable, OSError) as error:  # the sim has gone, most likely: it starts with its ATIS on
                log.info("X-Plane's own ATIS was not switched back on: %s", error)
