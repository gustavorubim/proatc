"""An instruction the controller has decided and nobody has heard.

What a controller says unasked is spoken by a voice that takes seconds to make, and until it starts the pilot may call
first. The instruction is then answered around, and often dropped: another has taken its place. What had been noted
when it was decided stayed noted: the centre had "sent" the flight on, the descent was "given", and neither was ever
said again. Here the flight is put back to what it was before the decision while the pilot's call is answered, and
the decision stands again only if that call left it open. Otherwise the controller decides afresh at its next look.
"""

from __future__ import annotations

from copy import copy
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

    from .engine import Flight, Reply

# What deciding an instruction may change in a flight. Not what was seen of the aircraft in the same look: that stands.
DECIDED = (
    "phase", "runway", "cleared_ft", "level_said", "arrival", "star", "star_procedure", "star_path", "star_fixes", "star_runway",
    "constraints",
    "descent_given", "descent_discretion", "via_arrival", "via_to_ft", "told_approach", "approach_told_by", "told_sector",
    "left_sector", "sector_ahead", "told_departure", "told_vacate", "told_leaving", "direct_to", "next_frequency",
    "next_contact", "handoffs", "heading_assigned", "qnh_told", "shortcut_decided", "awaiting_landing", "cleared_behind", "going_around",
    "touch_and_go", "low_approach", "go_arounds", "waiting_takeoff", "backtrack", "backtracking", "crossings",
    "crossing_given", "crossing_refused", "crossing_held", "taxi_goal", "taxi_route", "sid", "sid_note", "sid_path", "sid_fixes", "sid_constraints",
    "clearance_runway", "squawk", "squawk_asked", "last_said", "last_instruction", "pending", "pending_key", "pending_khz",
    "pending_at", "reminded", "unsaid", "level_from_ft", "bust_called_for", "extended",
    "release_ends",
)  # fmt: skip

WAITED = ("pending", "pending_key", "pending_khz", "pending_at", "reminded")  # the instruction to be read back
GIVEN = ("next_frequency", "cleared_ft", "heading_assigned", "squawk", "runway")  # what the words of an instruction give


def _copied(value: Any) -> Any:
    return copy(value) if isinstance(value, (dict, list, set)) else value


def decided(flight: Flight) -> dict:
    """What has been decided for this flight, as it stands."""
    arrival = flight.arrival
    return {
        "flight": {name: _copied(getattr(flight, name)) for name in DECIDED},
        "arrival": (arrival, dict(vars(arrival)) if arrival else {}),
        "restrictions": [(each, dict(vars(each))) for each in flight.constraints or []],
    }


def change(flight: Flight, now: dict, then: dict) -> None:
    """Make what is as in `now` as it is in `then`. What has changed since `now` is left as it has become."""
    for name in DECIDED:
        if _same(getattr(flight, name), now["flight"][name]):
            setattr(flight, name, _copied(then["flight"][name]))
    pairs = [(now["arrival"], then["arrival"]), *zip(now["restrictions"], then["restrictions"], strict=False)]
    for (item, after), (other, before) in pairs:
        if item is None or item is not other:
            continue  # set up, or let go, by the decision itself
        for name, value in after.items():
            if name in before and _same(getattr(item, name), value):
                setattr(item, name, before[name])


def _same(one: Any, other: Any) -> bool:
    if isinstance(one, (dict, list, set, str, int, float, bool, tuple)) or one is None:
        return one == other
    return one is other


class Unheard:
    """One such instruction: the flight before it was decided, and after."""

    def __init__(self, before: dict, flight: Flight) -> None:
        self.before, self.after = before, decided(flight)

    def take_back(self, flight: Flight) -> None:
        change(flight, self.after, self.before)

    def put_back(self, flight: Flight) -> bool:
        """Whether it still stands: no other instruction has been given meanwhile, and none was read back."""
        before, after = self.before["flight"], self.after["flight"]
        if flight.pending is not before["pending"]:
            return False
        without = decided(flight)
        change(flight, self.before, self.after)
        if after["handoffs"] != before["handoffs"]:
            # A hand-off of its own: the call may have ended the one before it, which cleared the frequency to tune.
            flight.next_frequency, flight.next_contact = after["next_frequency"], after["next_contact"]
        self.before, self.after = without, decided(flight)
        return True

    def replaced(self, flight: Flight, before: dict, reply: Reply) -> dict:
        """Another instruction, decided from `before`, takes its place: the flight is as if this one had never been
        decided. The same for `before`, which is given back."""
        now = {name: getattr(flight, name) for name in GIVEN}
        waited = {name: getattr(flight, name) for name in WAITED}
        self.take_back(flight)
        for name, value in waited.items():
            setattr(flight, name, value)
        for name, value in now.items():
            if value is not None and value in reply.expect.values():
                setattr(flight, name, value)  # both gave the same level, or frequency: the new one stands
        undone = {
            name: self.before["flight"][name] if _same(value, self.after["flight"][name]) else value
            for name, value in before["flight"].items()
        }
        pairs = zip(before["restrictions"], self.after["restrictions"], self.before["restrictions"], strict=False)
        return {
            "flight": undone,
            "arrival": _undone(before["arrival"], self.after["arrival"], self.before["arrival"]),
            "restrictions": [_undone(*three) for three in pairs],
        }


def _undone(noted: tuple, after: tuple, before: tuple) -> tuple:
    """An arrival, or a restriction, as `noted`, without what changed from `before` to `after`."""
    (item, values), (made, given), (had, was) = noted, after, before
    if item is None or item is not made:
        return noted
    if item is not had:
        return before  # set up by the decision itself
    return item, {name: was[name] if name in was and _same(value, given.get(name)) else value for name, value in values.items()}
