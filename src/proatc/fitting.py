"""Fitting the user's flight in among real aircraft.

Real aircraft (`realtraffic.py`) are not in the sim. They never give way, and the real controllers who spaced them
did not know the user was there. So a controller here treats them as a stream to find a gap in, and never lets them
stop the flight:

- **A wait has an end.** A departure held for real aircraft on final, a runway crossing held for one landing, a
  downwind leg extended for one on final: each is held for so long (`WAIT_S`) and then given anyway. From then
  on real aircraft are not counted for that runway until the flight has moved on.
- **A clearance stands.** Once cleared to land or to take off, a real aircraft on the runway does not take the
  clearance back: real controllers would have kept it off.
- **No go-around for a real aircraft.** A landing clearance waits for a real aircraft ahead or on the runway, as
  it would ("number two", "continue approach"), down to `LAND_ANYWAY_NM` from the threshold, and is then given.
- **Traffic calls are rationed** (`CALL_GAP_S`, `CALLS_PER_WINDOW`) while real aircraft are about, and a real
  aircraft is called only when it is converging (`traffic.converging`).

What real aircraft are looked at in the first place is narrower too (`traffic.py`, `realtraffic.screen`): the
same direction of the same runway, the nearer of two parallels, not the user's own flight number, not a ground
target on the user's stand or one whose position jumps, none without an altitude or with an old position.

The sim's own aircraft are untouched by all of this: with real traffic off, every answer here is the one
`traffic.on_final` and `traffic.on_runway` gave before.
"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

from . import traffic
from .navdata import Airport

if TYPE_CHECKING:
    from collections.abc import Callable

    from .simstate import SimState

# How long real aircraft may keep the user waiting, by what is waiting. Seconds.
WAIT_S = {
    "departure": 120.0,  # holding short or lined up, real aircraft on final or on the runway
    "crossing": 90.0,  # holding short of a runway on the taxi route, a real aircraft landing on it
    "extend": 150.0,  # a downwind leg run on past the base turn, a real aircraft on final
}
GIVEN_UP_S = 600.0  # after a wait ran out, real aircraft are not counted for that runway for this long
GAP_RESETS_S = 60.0  # a wait begins again when nothing real has been in the way for this long
# An aircraft on final holds a base turn back only where the user would meet it: from this far inside the
# point where final is joined, outward. One closer in is ahead, and the user follows it. (The sim's own aircraft
# used to hold it back from anywhere on final, down to one about to touch down.)
EXTEND_INSIDE_NM = 1.0
LAND_ANYWAY_NM = 1.5  # inside this distance of the threshold a real aircraft no longer holds the landing clearance back
WITHDRAWS_CLEARANCE = False  # whether a real aircraft on the runway takes back a clearance to land or take off
CALL_GAP_S = 75.0  # between two traffic calls, while real aircraft are about
CALLS_PER_WINDOW = 4  # traffic calls in any CALL_WINDOW_S
CALL_WINDOW_S = 600.0
SHOWN_S = 25.0  # the map marks an aircraft the controller acted on for this long after

# What a look at the traffic is for.
DEPARTURE, CROSSING, EXTEND, LANDING, WATCH, INFO = "departure", "crossing", "extend", "landing", "watch", "info"
ROLE = {
    DEPARTURE: "holding you",
    CROSSING: "holding you",
    EXTEND: "ahead of you",
    LANDING: "ahead of you",
    WATCH: "on your runway",
    INFO: "traffic",
}


class Fit:
    """One flight's dealings with the aircraft around it. The engine asks it instead of `traffic` directly."""

    def __init__(self, clock: Callable) -> None:
        self._clock = clock
        self.reset()

    def reset(self) -> None:
        self._since: dict[tuple[str, str], float] = {}  # (what waits, runway) -> when real aircraft began to hold it
        self._last: dict[tuple[str, str], float] = {}  # ... -> when one last did
        self._gave_up: dict[tuple[str, str], float] = {}  # ... -> when the wait ran out
        self._calls: deque = deque(maxlen=CALLS_PER_WINDOW)  # when the last traffic calls were made
        self._against: dict[str, tuple[str, float]] = {}  # aircraft -> (what it is to the user, when last)

    # ---- what the engine asks -------------------------------------------------

    def final(
        self, raw: SimState, airport: Airport, ident: str, reach_nm: float, purpose: str, own_nm: float | None = None,
        from_nm: float = 0.0,
    ) -> float | None:  # fmt: skip
        """Distance from the threshold of the nearest aircraft on final for this runway that counts for
        `purpose`, if any. `own_nm`: how far the user is from the threshold, for a landing. `from_nm`: aircraft
        nearer the threshold than this are not in the way (the sim's own as well as real ones)."""
        found = traffic.final_target(raw, airport, ident, reach_nm, real=False, from_nm=from_nm)
        key = self._key(purpose, airport, ident)
        if self._counts(key, own_nm):
            real = traffic.final_target(raw, airport, ident, reach_nm, real=True, from_nm=from_nm)
            if real is not None and self._patient(key) and (found is None or real[0] < found[0]):
                found = real
        if found is not None:
            self._note(found[1], purpose)
        return found[0] if found else None

    def stream(self, raw: SimState, airport: Airport, ident: str, reach_nm: float) -> int:
        """How many aircraft are on final for this runway out to `reach_nm`: what an arrival is fitted in behind.
        Real aircraft are counted while they are counted for a downwind leg at all (not after a wait for them ran
        out). Nothing waits on this number, so it starts no wait of its own."""
        count = len(traffic.final_targets(raw, airport, ident, reach_nm, real=False))
        if self._counts(self._key(EXTEND, airport, ident), None):
            count += len(traffic.final_targets(raw, airport, ident, reach_nm, real=True))
        return count

    def occupied(self, raw: SimState, airport: Airport, ident: str, purpose: str, own_nm: float | None = None) -> bool:
        """Whether an aircraft that counts for `purpose` is on this runway."""
        return self.on_it(raw, airport, ident, purpose, own_nm) is not None

    def on_it(
        self, raw: SimState, airport: Airport, ident: str, purpose: str, own_nm: float | None = None
    ) -> traffic.Target | None:
        """The aircraft on this runway that counts for `purpose`, if any."""
        found = traffic.runway_target(raw, airport, ident, real=False)
        key = self._key(purpose, airport, ident)
        if found is None and self._counts(key, own_nm):
            real = traffic.runway_target(raw, airport, ident, real=True, either_way=purpose == CROSSING)
            if real is not None and self._patient(key):
                found = real
        if found is not None:
            self._note(found, purpose)
        return found

    def advisory(self, raw: SimState, seen: dict[int, float], now: float) -> str | None:
        """A traffic call, if one is due. With real aircraft about, calls are rationed."""
        rationed = bool(raw.get("real_traffic"))
        if rationed:
            recent = [at for at in self._calls if now - at < CALL_WINDOW_S]
            if (recent and now - recent[-1] < CALL_GAP_S) or len(recent) >= CALLS_PER_WINDOW:
                return None
        called: list = []
        call = traffic.advisory(raw, seen, now, called)
        if call:
            self._calls.append(now)
            for target in called:
                self._note(target, INFO, "traffic called")
        return call

    def against(self) -> dict[str, str]:
        """The aircraft the controller is acting on for this flight now, and what each is to it: for the map."""
        now = self._clock()
        self._against = {ident: (role, at) for ident, (role, at) in self._against.items() if now - at <= SHOWN_S}
        return {ident: role for ident, (role, _) in self._against.items()}

    def waiting(self) -> dict[str, int]:
        """What is being held for real aircraft, and the seconds left before it is given anyway."""
        now = self._clock()
        return {
            f"{purpose} {runway}": max(round(WAIT_S[purpose] - (now - since)), 0)
            for (purpose, runway), since in self._since.items()
            if now - self._last.get((purpose, runway), -1e9) < 5 and (purpose, runway) not in self._gave_up
        }

    # ---- the rules ------------------------------------------------------------

    @staticmethod
    def _key(purpose: str, airport: Airport, ident: str) -> tuple[str, str]:
        """What is waiting, and for which runway: both ends of a runway are one runway."""
        runway = next((r for r in airport.runways if ident in (r.end1, r.end2)), None)
        return purpose, f"{airport.ident} {runway.end1}/{runway.end2}" if runway else f"{airport.ident} {ident}"

    def _counts(self, key: tuple[str, str], own_nm: float | None) -> bool:
        """Whether real aircraft are looked at at all for this."""
        purpose = key[0]
        if purpose == WATCH:
            return WITHDRAWS_CLEARANCE
        if purpose == LANDING and own_nm is not None and own_nm <= LAND_ANYWAY_NM:
            return False
        gave_up = self._gave_up.get(key)
        if gave_up is not None:
            if self._clock() - gave_up < GIVEN_UP_S:
                return False
            del self._gave_up[key]
        return True

    def _patient(self, key: tuple[str, str]) -> bool:
        """A real aircraft is in the way of this. Whether the controller still waits for it."""
        limit = WAIT_S.get(key[0])
        if limit is None:
            return True
        now = self._clock()
        if key not in self._since or now - self._last.get(key, -1e9) > GAP_RESETS_S:
            self._since[key] = now  # a new wait
        self._last[key] = now
        if now - self._since[key] < limit:
            return True
        self._gave_up[key] = now
        del self._since[key]
        return False

    def _note(self, target: traffic.Target, purpose: str, role: str | None = None) -> None:
        if target.ident:
            self._against[target.ident] = (role or ROLE.get(purpose, "traffic"), self._clock())
