"""How far the engine has got in starting, as a percentage for the window's loading bar.

The percentage comes from the real steps of `Session.load`, each given a share of the bar about the time it takes on
a first run. A step that downloads a model moves through its share as the bytes arrive. What each step is doing is
still said in a `status` line, which goes to the engine's log and the journal; the window shows only the bar.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

# In the order `Session.load` takes them. Most of a first run is one-off: indexing X-Plane's airports (about a
# minute), and downloading the speech models (about 480 MB for speech-to-text, 340 MB for the voice).
STEPS: dict[str, int] = {
    "airports": 15,
    "speech_to_text": 40,
    "voice": 25,
    "sim": 8,
    "navigation": 7,
    "radios": 5,
}


class Startup:
    """Sends `{"type": "loading", "percent": n}` each time the whole percentage grows. It never goes back."""

    def __init__(self, emit: Callable[[dict], None], steps: dict[str, int] = STEPS) -> None:
        self.emit, self.steps = emit, steps
        self.total = sum(steps.values())
        self._lock = threading.Lock()
        self._start = 0  # where the current step's share begins
        self._share = 0  # the current step's share
        self._sent = -1
        self._download = 0  # MB the current step is fetching, for the line under the bar

    def step(self, name: str) -> None:
        """`name` begins: every step before it is done."""
        names = list(self.steps)
        with self._lock:
            self._start = sum(self.steps[before] for before in names[: names.index(name)])
            self._share = self.steps[name]
            told, self._download = self._download, 0
        self._send(self._start, again=bool(told))

    def downloading(self, megabytes: float) -> None:
        """The current step downloads this much: said under the bar, as it is why the first start is slow."""
        self._download = round(megabytes)
        self._send(self._start, again=True)

    def part(self, fraction: float) -> None:
        """The current step is `fraction` of the way through (a download's bytes, from another thread too)."""
        with self._lock:
            where = self._start + self._share * min(max(fraction, 0.0), 1.0)
        self._send(where)

    def done(self) -> None:
        self._send(self.total, over=True)

    def _send(self, where: float, over: bool = False, again: bool = False) -> None:
        percent = 100 if over else min(int(where * 100 / self.total), 99)
        with self._lock:
            if percent <= self._sent and not again:
                return
            self._sent = percent = max(percent, self._sent)
            event = {"type": "loading", "percent": percent}
            if self._download:
                event["download_mb"] = self._download
        self.emit(event)
