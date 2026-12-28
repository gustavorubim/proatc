"""A simulated pilot who makes mistakes: `proatc verify-flights --full --mistakes`.

`flights.GateToGate` flies as a competent pilot does, and always tunes the right frequency. A real pilot does not:
parked at one airport with the radio still on its neighbour's delivery, one was given a clearance from a runway eight
miles away, and thousands of simulated flights had never met it.

Each flight makes one or two mistakes, chosen from the seed and the pair of airports, so that a run can be repeated.
After each one the pilot does what the controller says. The flight must still reach its stand, and every reply is
checked (replychecks.py).
"""

from __future__ import annotations

import random
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from . import vfr
from .atis import AtisBook
from .engine import CRITICAL
from .flights import GateToGate
from .intents import Intent
from .navdata import GROUND_SIDE
from .replychecks import CONTACT, spoken_khz
from .weather import Cloud

if TYPE_CHECKING:
    from .atis import Issue
    from .centers import AnyStation
    from .engine import Reply
    from .navdata import AirportDB, Station
    from .simstate import SimState

# What can go wrong: (the mistake, how many chances to make it pass by first). A hand-off or a readback comes many
# times in a flight; which one it goes wrong on is part of the choice.
MISTAKES = {
    "starts on another airport's frequency": 1,
    "calls the wrong controller": 5,  # one for each call on the ground
    "makes a hand-off late": 5,
    "does not hear a hand-off": 5,
    "forgets a hand-off": 5,
    "dials a wrong frequency": 5,
    "reads back a wrong item": 8,
    "leaves an item out of a readback": 8,
    "calls twice": 5,
    "asks for taxi before the clearance": 1,
    "ready for departure before taxi": 1,
}
# The call each stage of the flight on the ground is waiting to make, as said to whoever is on the frequency.
CALLS = {
    "clearance": ("request I F R clearance", {"intent": "request_clearance", "flight_rules": "IFR"}),
    "push": ("request push and start", {"intent": "request_pushback"}),
    "taxi request": ("request taxi", {"intent": "request_taxi"}),
    "ready": ("ready for departure", {"intent": "ready_for_departure"}),
    "vacated": ("runway vacated", {"intent": "runway_vacated"}),
}
CHECK_IN = ("with you", {"intent": "check_in"})
NEIGHBOURS_NM = 30
LATE_S = (20.0, 150.0)  # a hand-off is made this much later
WRONG_S = 25.0  # a wrong frequency is noticed after this long
NOT_REPEATED_S = 90.0  # an instruction nobody read back is said again well before this
ON_FINAL_S = 20.0  # near the runway, sooner
WEATHER_S = 40.0  # low clouds come and go this often: the ATIS letter must not


class MistakenPilot(GateToGate):
    """A pilot who makes the mistakes in `plan`: {mistake: how many chances to let pass first}."""

    def __init__(
        self, db: AirportDB, shared: dict, origin_ident: str, destination_ident: str, plan: dict[str, int], rng: random.Random
    ) -> None:
        self.plan, self.rng = dict(plan), rng  # still to be made
        self.made: list[str] = []
        self.book = AtisBook()
        self.later: tuple[float, int, str] | None = None  # (when, frequency, station): a hand-off not made yet
        self.forgotten = False  # it will have to be asked for
        self.unheard: Reply | None = None  # an instruction the pilot did not hear, until it is said again
        self.unheard_at = 0.0
        self.wrong: tuple[str, int] | None = None  # (stage, right frequency) while calling the wrong station
        self.sent_on = False  # told who to call instead
        self.called_wrong = False  # somebody answered on a wrongly dialled frequency, and was called
        self.has_clearance = False
        super().__init__(db, shared, origin_ident, destination_ident)

    # ---- making a mistake -----------------------------------------------------------------------------------------

    def _due(self, mistake: str) -> bool:
        """Whether this is the moment for it: each time the chance comes by, one is let pass until none are left."""
        if mistake not in self.plan:
            return False
        self.plan[mistake] -= 1
        return self.plan[mistake] < 0

    def _make(self, mistake: str, detail: str = "") -> None:
        del self.plan[mistake]
        self.made.append(mistake)
        self.note("mistake", f"{mistake}{': ' if detail else ''}{detail}")

    def problem(self, kind: str, detail: str, stop: bool = False) -> None:
        super().problem(kind, f"{detail}\n      (mistakes made: {', '.join(self.made) or 'none yet'})", stop)

    def _issue(self, station: AnyStation) -> Issue | None:
        """The airport's ATIS as the app keeps it, under clouds that come and go."""
        if station.airport is None:
            return None
        weather = self.second_weather if self.second_weather is not None and self._shifted() else self.first_weather
        passing = [Cloud(0.3, 1800)] if int(self.t / WEATHER_S) % 2 else []
        now = replace(weather, clouds=[*passing, *weather.clouds])
        return self.book.current(station.airport, now, 43200.0 + self.t)

    def _who_answers(self, khz: int) -> AnyStation | None:
        return self.watch.answering(self._raw(), khz)

    # ---- at the start ---------------------------------------------------------------------------------------------

    def _starts_on(self, first: Station) -> int:
        mistake = "starts on another airport's frequency"
        if mistake in self.plan:
            plane, options = self.plane, []
            for _, airport in self.db.nearest(plane.lat, plane.lon, NEIGHBOURS_NM, 12):
                for freq in airport.freqs if airport.ident != self.origin.ident else ():
                    station = self._who_answers(freq.khz) if freq.kind in GROUND_SIDE else None
                    if station and station.key == f"{airport.ident}:{freq.kind}" and vfr.service(station) is None:
                        options.append(station)
            if options:
                left_on = self.rng.choice(options)
                self._make(mistake, left_on.callsign)
                return left_on.khz
            del self.plan[mistake]  # nobody else in range
        return first.khz

    # ---- calls ----------------------------------------------------------------------------------------------------

    def _say(self, station: AnyStation, raw: SimState, call: tuple[str, dict]) -> dict:
        """A call the pilot makes of their own accord, not from the app's menu."""
        return {"label": call[0], "text": f"{self.engine.opening(station, raw)}{call[0]}", "intent": dict(call[1])}

    def _next_call(self, station: AnyStation, issue: Issue | None, raw: SimState) -> dict | None:
        if self.unheard is not None:
            return None  # waiting for nothing: the pilot does not know anything was said
        if self.later is not None:
            return self._while_late(station, raw)
        if self.wrong is not None:
            return self._say(station, raw, CALLS[self.wrong[0]])  # what is answered is followed (`_transmit`)
        if self.stage == "clearance" and not self.has_clearance:
            for mistake, stage, kinds in (
                ("asks for taxi before the clearance", "taxi request", ("ground", "tower")),
                ("ready for departure before taxi", "ready", ("tower",)),
            ):
                if mistake in self.plan and self._call_early(mistake, stage, kinds):
                    return None
        if self.stage in CALLS and self._due("calls the wrong controller"):
            tuned = self._tuned()
            others: list[Station] = []
            for kind in (*GROUND_SIDE, "approach", "departure"):
                other = self.db.station_of(self._ground_airport(), kind)
                answers = self._who_answers(other.khz) if other and abs(other.khz - tuned) > 5 else None
                if other is not None and answers is not None and answers.key == other.key:
                    others.append(other)
            if others:
                wrong = self.rng.choice(others)
                self._make("calls the wrong controller", f"{wrong.callsign} for '{CALLS[self.stage][0]}'")
                self.wrong, self.khz = (self.stage, tuned), wrong.khz
                return None
        return super()._next_call(station, issue, raw)

    def _call_early(self, mistake: str, stage: str, kinds: tuple[str, ...]) -> bool:
        """Tune the controller a later stage would call, to make that stage's call now."""
        other = next((found for kind in kinds if (found := self.db.station_of(self.origin, kind))), None)
        if other is None or self._who_answers(other.khz) is None:
            del self.plan[mistake]
            return False
        self._make(mistake, f"to {other.callsign}")
        self.wrong, self.khz = (stage, self._tuned()), other.khz
        return True

    def _tuned(self) -> int:
        """The frequency the pilot is on, while a station answers there."""
        assert self.khz is not None, "somebody answered on it"
        return self.khz

    def _transmit(self, station: AnyStation, issue: Issue | None, raw: SimState, call: dict) -> None:
        if self.wrong is not None:
            (stage, right), self.wrong = self.wrong, None
            before = self.stage
            self.set_stage(stage)  # so that what the controller grants is done
            self.sent_on = False
            super()._transmit(station, issue, raw, call)
            if self.stopped or self.stage != stage:
                return  # granted: the flight goes on from there
            if before == "clearance" and self.has_clearance:
                self.set_stage("push")  # given its clearance first, whatever was asked for
                return
            self.set_stage(before)
            if not self.sent_on and self.unheard is None:
                self.problem("the wrong controller does not say who to call", f"{station.callsign}, asked '{call['text']}'")
                self.khz = right
            return
        if self.forgotten:
            self._ask_again(station, issue, raw, call)
            return
        tuned = self.khz
        super()._transmit(station, issue, raw, call)
        if not self.stopped and self.khz == tuned and self.unheard is None and self._due("calls twice"):
            self._make("calls twice", call["label"])
            super()._transmit(station, issue, raw, call)

    def _ask_again(self, station: AnyStation, issue: Issue | None, raw: SimState, call: dict) -> None:
        """The hand-off this controller gave is said again, and made."""
        self.forgotten = False
        super()._transmit(station, issue, raw, call)
        said = CONTACT.search(self.said[-1])
        if self.later is not None and (said is None or spoken_khz(said.group(2)) != self.later[1]):
            self.problem("a hand-off asked for again is not given", self.said[-1])
        if self.later is not None:
            self._tune_at_last()

    def _ground_instruction(self, reply: Reply) -> None:
        if "cleared for takeoff" in reply.text and not self.has_clearance:
            self.problem("cleared for takeoff without an I F R clearance", reply.text, stop=True)
            return
        if self.stage == "ready" and self.departure_runway is None and re.search(r"\btaxi (?:to|via)\b|, taxi,", reply.text):
            self.set_stage("taxi request")  # ready on the stand, and told to taxi first
        super()._ground_instruction(reply)

    # ---- readbacks ------------------------------------------------------------------------------------------------

    def _read_back(self, station: AnyStation, issue: Issue | None, raw: SimState, reply: Reply) -> None:
        for mistake, spoil, noticed in (
            ("reads back a wrong item", self._wrong_item, set(reply.expect) - {"qnh"}),
            ("leaves an item out of a readback", self._missing_item, set(reply.expect) & {*CRITICAL}),  # what is asked for
        ):
            if noticed and self._due(mistake):
                item, intent = spoil(reply.expect)
                self._make(mistake, item)
                answer = self.watch.handle(Intent.from_dict(intent), station, issue, raw)
                if answer is None or not answer.correction:
                    said = answer.text if answer is not None else "(left to the language model)"
                    self.problem(
                        "a faulty readback is not corrected", f"{mistake} ({item}) of '{reply.text}': {said or '(nothing)'}"
                    )
                    if self.engine.flight.pending is not reply:
                        return
                else:
                    self.note(station.callsign, answer.text)
                break
        super()._read_back(station, issue, raw, reply)

    def _wrong_item(self, expect: dict) -> tuple[str, dict]:
        intent = self.engine._readback_intent(expect)
        item = self.rng.choice(sorted(expect))
        if item in ("runway", "hold_short", "crossing"):
            airport, own = self._ground_airport(), {self.engine.flight.runway, *str(expect[item]).split("/")}
            others = [end for runway in airport.runways for end in (runway.end1, runway.end2) if end not in own]
            intent["runway"] = self.rng.choice(others) if others else ("18" if "09" in own else "09")
        elif item == "squawk":
            intent["squawk"] = expect["squawk"][1:] + expect["squawk"][0]
            if intent["squawk"] == expect["squawk"]:
                intent["squawk"] = "0" + expect["squawk"][1:]
        elif item == "frequency":
            khz = round(float(expect["frequency"]) * 1000)
            intent["frequency"] = f"{(khz + (1000 if khz < 135000 else -1000)) / 1000:.3f}"
        elif item == "altitude":
            intent["altitude"] = expect["altitude"] + 1000
        elif item == "heading":
            intent["heading"] = (expect["heading"] + 30) % 360
        elif item == "qnh":
            intent["qnh"] = expect["qnh"] + (0.3 if expect["qnh"] < 100 else 10)
        return item, intent

    def _missing_item(self, expect: dict) -> tuple[str, dict]:
        item = self.rng.choice(sorted(set(expect) & {*CRITICAL}))
        kept = {key: value for key, value in expect.items() if key != item}
        return item, self.engine._readback_intent(kept)

    # ---- hand-offs ------------------------------------------------------------------------------------------------

    def _heard(self, station: AnyStation, issue: Issue | None, raw: SimState, reply: Reply) -> None:
        flight = self.engine.flight
        if (
            self.unheard is None
            and "frequency" in reply.expect
            and flight.pending is reply
            and self._due("does not hear a hand-off")
        ):
            self._make("does not hear a hand-off", reply.text)
            self.unheard, self.unheard_at = reply, self.t
            return
        if self.unheard is not None and reply.event == "readback_missed":
            missed, self.unheard = self.unheard, None
            self.note(station.callsign, reply.text)
            self._read_back(station, issue, raw, missed)
            if not self.stopped:
                self._follow(station, missed)
            return
        super()._heard(station, issue, raw, reply)

    def _radio(self, raw: SimState) -> None:
        if self.unheard is not None and self.t - self.unheard_at > NOT_REPEATED_S:
            self.problem("an instruction nobody read back is not said again", self.unheard.text, stop=True)
            return
        if self.later is not None and self.t >= self.later[0] and not self.forgotten:
            self._tune_at_last()
            raw = self._raw()  # on the new frequency
        super()._radio(raw)

    def _tune_at_last(self) -> None:
        assert self.later is not None, "asked for only while a hand-off is still to be made"
        (_, self.khz, self.handed_to), self.later = self.later, None
        self.silent_nm = 0.0

    def _follow(self, station: AnyStation, reply: Reply) -> None:
        self.has_clearance = self.has_clearance or "squawk" in reply.expect
        tuned = self.khz
        if "frequency" in reply.expect:
            self.later, self.forgotten, self.sent_on = None, False, True  # a new one takes the place of one not made yet
        super()._follow(station, reply)
        if self.stopped or self.khz == tuned or "frequency" not in reply.expect:
            return
        right, name = self._tuned(), self.handed_to
        low = not self.plane.on_ground and self.plane.feet < self.destination.elev_ft + 8000 and self.stage == "arrival"
        soon = ON_FINAL_S if low else self.rng.uniform(*LATE_S) if not self.plane.on_ground else 30.0
        if self._due("makes a hand-off late"):
            self._make("makes a hand-off late", f"{soon:.0f} seconds")
        elif self._due("forgets a hand-off"):
            self._make("forgets a hand-off", name)
            self.forgotten = True
        elif self._due("dials a wrong frequency"):
            self._dial_wrong(right, name)
            return
        else:
            return
        self.khz, self.handed_to, self.later = tuned, "", (self.t + soon, right, name)

    def _dial_wrong(self, right: int, name: str) -> None:
        """A frequency somebody else works here, when there is one a pilot could mistake it for; else a dead one."""
        plane, others = self.plane, []
        for _, airport in self.db.nearest(plane.lat, plane.lon, NEIGHBOURS_NM, 8):
            others += [f.khz for f in airport.freqs if f.kind in (*GROUND_SIDE, "approach") and abs(f.khz - right) > 10]
        khz = self.rng.choice(others) if others else right + 1000
        self.khz, self.handed_to, self.later, self.called_wrong = khz, "", (self.t + WRONG_S, right, name), False
        answering = self._who_answers(khz)
        self._make("dials a wrong frequency", f"{khz / 1000:.3f}, {answering.callsign if answering else 'nobody'} for {name}")

    def _while_late(self, station: AnyStation, raw: SimState) -> dict | None:
        """A hand-off is still to be made: the pilot has not changed frequency, or is on a wrong one."""
        assert self.later is not None, "asked for only while a hand-off is still to be made"
        when, right, name = self.later
        if self.forgotten:
            if self.t < when:
                return None
            # "Confirm the frequency?" The controller who gave the hand-off says it again.
            return self._say(station, raw, ("say again the frequency", {"intent": "request_information", "item": "frequency"}))
        if self.made and self.made[-1] == "dials a wrong frequency" and not self.called_wrong:
            self.called_wrong = True
            return self._say(station, raw, CHECK_IN if not self.plane.on_ground else CALLS.get(self.stage, CHECK_IN))
        return None

    def _silent(self, raw: SimState) -> None:
        if self.later is not None:
            if self.forgotten or self.khz != self.later[1] and self.made[-1] == "makes a hand-off late":
                self.forgotten = False
                self._tune_at_last()  # out of range of the last controller: the pilot notices
            return
        super()._silent(raw)

    def _answered(self, station: AnyStation) -> None:
        if self.later is not None or self.wrong is not None:
            self.silent_nm, self.in_contact, self.station = 0.0, True, station
            return
        super()._answered(station)

    def _check_destination_controller(self) -> None:
        if self.later is None and self.unheard is None:
            super()._check_destination_controller()


def choose(seed: int, origin: str, destination: str) -> tuple[random.Random, dict[str, int]]:
    """One or two mistakes for this flight, and when in it each is made."""
    rng = random.Random(f"{seed}-{origin}-{destination}")
    return rng, {mistake: rng.randrange(MISTAKES[mistake]) for mistake in rng.sample(sorted(MISTAKES), rng.choice((1, 2)))}


def fly_mistaken(
    db: AirportDB, shared: dict, origin: str, destination: str, seed: int = 1, plan: dict[str, int] | None = None
) -> tuple:
    """One flight gate to gate by a pilot who makes mistakes: (problems as (kind, detail), radio work)."""
    rng, chosen = choose(seed, origin, destination)
    pilot = MistakenPilot(db, shared, origin, destination, chosen if plan is None else plan, rng)
    return pilot.run()


def mistakes_summary(results: list[tuple[str, list, list]]) -> str:
    """How often each mistake was made, and on how many of those flights something then went wrong."""
    lines = ["mistakes made (flights with a problem after it):"]
    for mistake in MISTAKES:
        flights = [problems for _, problems, said in results if any(f"mistake: {mistake}" in line for line in said)]
        lines.append(f"  {len(flights):>4} ({sum(bool(problems) for problems in flights)})  {mistake}")
    return "\n".join(lines)
