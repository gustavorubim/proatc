"""A simulated pilot to whom unusual things happen: `proatc verify-flights --unusual`.

`flights.GateToGate` flies an ordinary flight and `mistakes.MistakenPilot` gets ordinary things wrong. Neither ever
goes around, diverts or declares an emergency, and the faults found in those had been there for many releases with
every line of them run by a test: it was the order of things that no test had, a go-around and then a second approach.

Each flight has one or two of the events below, chosen from the seed and the pair of airports. The pilot then does what
the controller says, as the others do, and must still reach a stand, at the airport asked for. What must hold meanwhile:

- no landing clearance is said to an aircraft that is going around;
- no takeoff clearance is given with more tailwind than a runway may be given with, when another has less;
- after a go-around, a diversion or an emergency somebody has an instruction for the flight within `WAY_FORWARD_S`;
- a hand-off decided and not heard, because the pilot called first, is given again;
- a flight that diverts is cleared to the airport it asked for, and is not held to the route it had;
- a hold asked for on the way is given, and ends; a waypoint off the route is cleared, and the way on from it with it;
- an emergency in the air is offered an airport, wherever there is one;
- a runway given has a departure (SID) that leaves from it.
"""

from __future__ import annotations

import random
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from . import phraseology as say
from . import vfr
from .answers import acceptable_runway
from .atis import wind_on_runway
from .flights import CRUISE_STEP_S, GateToGate, _known, _moved, _runway_course
from .intents import Intent
from .navdata import bearing, distance_nm
from .radio import current_station
from .verify import BAD_TEXT

if TYPE_CHECKING:
    from typing import Any

    from .atis import Issue
    from .engine import Reply
    from .navdata import Airport, AirportDB
    from .simstate import SimState

# What may happen: (the event, how many chances to let pass first). One or two in each flight.
EVENTS = {
    "goes around": 1,
    "goes around before the landing clearance": 1,
    "runway occupied on short final": 1,
    "runway occupied on two approaches": 1,
    "diverts by code": 1,
    "diverts by name": 1,
    "declares an emergency and cancels it": 1,
    "declares an emergency and lands": 1,
    "declares an emergency and takes the nearest airport": 1,
    "holds on the way": 1,
    "asks for a waypoint off the route": 1,
    "asks for another departure runway": 1,
    "wind turns before taxi": 1,
    "wind turns at the holding point": 1,
    "calls before a hand-off is heard": 5,
}
# Two of these in one flight are two changes of the same thing, and say nothing more than one does.
EITHER = (
    ("goes around", "goes around before the landing clearance", "runway occupied on short final", "runway occupied on two approaches"),
    ("diverts by code", "diverts by name", "declares an emergency and takes the nearest airport"),
    ("declares an emergency and cancels it", "declares an emergency and lands",
     "declares an emergency and takes the nearest airport"),
    ("holds on the way", "asks for a waypoint off the route", "diverts by code", "diverts by name",
     "declares an emergency and takes the nearest airport"),
    ("asks for another departure runway", "wind turns before taxi", "wind turns at the holding point"),
)  # fmt: skip
ASKED_FIRST = (("request the altimeter", "request_weather"), ("request lower", "request_descent"))
AROUND_NM = 1.2  # from the threshold, where the pilot goes around
OCCUPIED_NM = 3.0  # and where an aircraft turns up on the runway
WAY_FORWARD_S = 240.0  # after something unusual, this long without an instruction is too long
DIVERT_NM = (45.0, 160.0)  # how far from where it is the pilot asks to go
DESCENT_FT_PER_NM = 350.0  # what an airliner loses in a mile at most
OFF_ROUTE_NM = (25.0, 90.0)  # how far ahead a waypoint off the route, or one to hold at, is
OFF_ROUTE_DEG = 25.0  # and how far to the side of the way there
HOLD_MIN = 10  # a hold is asked for this long
HANDED_WITHIN_S = 120.0  # diverted to an airport this close, the flight is with its controller by then
HELD_TOO_LONG_S = 2400.0
TAILWIND_KT = 10.0  # more behind than this is too much for any airliner
TURNED_KT = 20.0
LEADS_ON = ("heading", "altitude", "frequency", "runway")


class UnusualPilot(GateToGate):
    """A pilot to whom the events in `plan` happen: {event: how many chances to let pass first}."""

    def __init__(
        self, db: AirportDB, shared: dict, origin_ident: str, destination_ident: str, plan: dict[str, int], rng: random.Random
    ) -> None:
        self.plan, self.rng = dict(plan), rng
        self.made: list[str] = []
        self.around = False  # going around: until the next approach clearance
        self.occupied = 0  # approaches on which the runway is still to be occupied
        self.blocked = False  # an aircraft is on the runway now
        self.check_in = False  # sent to a controller it has talked to before: the pilot checks in there again
        self.waiting_since: float | None = None  # since when the pilot has had nothing to go by
        self.wind_turned = False
        self.unheard: tuple[str, Reply] | None = None  # (station, reply): an instruction decided and not yet said
        self.in_emergency = False
        self.code_before: str | None = None
        self.round_again = False
        self.given_runway: str | None = None  # the departure runway as first given
        self.emergency_at = 0.0
        self.offer_asked = False  # an emergency declared, and the airport offered still to be asked for
        self.held_since: float | None = None
        self.diverted_at = -HANDED_WITHIN_S
        super().__init__(db, shared, origin_ident, destination_ident)
        self._file_a_departure()
        self.began_on = self.engine._standing_on(self.origin, self._raw())  # a flight begun on a runway leaves from it
        self.engine.voiced = True  # as in the app: what the controller decides is heard a moment later

    def _file_a_departure(self) -> None:
        """A SID that leaves toward the destination, filed with the waypoint it ends at: what a change of runway
        changes with it."""
        plan, navfix = self.engine.flight.plan, self.engine.navfix
        assert plan is not None, "every simulated flight files one"
        onward = bearing(self.origin.lat, self.origin.lon, self.destination.lat, self.destination.lon)
        sids = self.engine.procedures(self.origin.ident).sids
        # Where a departure with restrictions on the way also ends: this pilot flies straight to where it is going, and
        # would meet none of them.
        restricted = {
            fix for sid in sids.values() for fix in sid.end_fixes()
            if any(leg.altitude_ft or leg.speed_kt for legs in sid.transitions.values() for leg in legs)
        }  # fmt: skip
        for name, sid in sorted(sids.items()):
            for fix in sorted(sid.end_fixes() - restricted):
                place = navfix.position(fix, self.origin.lat, self.origin.lon, 150) if navfix else None
                if place and abs((bearing(self.origin.lat, self.origin.lon, *place) - onward + 180) % 360 - 180) < 50:
                    self.engine.set_plan(replace(plan, route=[fix], sid=name))
                    return

    # ---- an event -------------------------------------------------------------------------------------------------

    def _due(self, event: str) -> bool:
        if event not in self.plan:
            return False
        self.plan[event] -= 1
        return self.plan[event] < 0

    def _make(self, event: str, detail: str = "") -> None:
        self.plan.pop(event, None)
        self.made.append(event)
        self.note("event", f"{event}{': ' if detail else ''}{detail}")

    def problem(self, kind: str, detail: str, stop: bool = False) -> None:
        super().problem(kind, f"{detail}\n      (happened: {', '.join(self.made) or 'nothing yet'})", stop)

    def _say(self, station: Any, raw: SimState, words: str, **intent: Any) -> dict:
        return {"label": words, "text": f"{self.engine.opening(station, raw)}{words}", "intent": intent}

    # ---- the world ------------------------------------------------------------------------------------------------

    def _issue(self, station: Any) -> Any:
        issue = super()._issue(station)
        if issue is None or not self.wind_turned or station.airport.ident != self.origin.ident:
            return issue
        # From behind on the runway the flight was given: a wind that makes another one the right one.
        assert self.given_runway is not None, "the wind turns only once a runway is given"
        course = self._course(self.origin, self.given_runway)
        return replace(issue, letter="M", weather=replace(issue.weather, wind_dir_true=(course + 180) % 360, wind_kt=TURNED_KT))

    def _raw(self) -> SimState:
        raw = super()._raw()
        runway = self.landing_runway or self.approach_runway
        if self.blocked and runway and not self.plane.on_ground:
            threshold, course = self.engine._threshold(self.destination, runway), self._course(self.destination, runway)
            length = next(rw.length_m for rw in self.destination.runways if runway in (rw.end1, rw.end2)) / 1852
            lat, lon = _moved(*threshold, course, min(0.3, length / 2))
            raw["tcas_lat"], raw["tcas_lon"] = [raw["lat"], lat], [raw["lon"], lon]
            raw["tcas_ele_m"] = [raw["elevation_m"], self.destination.elev_ft * 0.3048]
            raw["tcas_heading"], raw["tcas_vs_fpm"] = [raw["heading_true"], course], [raw["vs_fpm"], 0.0]
            raw["tcas_on_ground"] = [raw["on_ground"], 1]
        return raw

    def _step_seconds(self) -> float:
        # Nothing is missed for want of a look while the pilot waits to be told what to do.
        waits = self.waiting_since is not None or self.unheard is not None  # what is decided is heard seconds later
        return min(super()._step_seconds(), 4.0 if waits else CRUISE_STEP_S)

    # ---- the radio ------------------------------------------------------------------------------------------------

    def _radio(self, raw: SimState) -> None:
        """As `GateToGate._radio`, with what the controller decides heard only at the next look: until then the pilot
        may call first."""
        _, station = current_station(self.db, raw) if self.khz else (None, None)
        unheard, self.unheard = self.unheard, None
        flight = self.engine.flight
        if unheard is not None and station is not None and (unheard[0] == station.key or flight.pending_khz == station.khz):
            reply = unheard[1]
            self._answered(station)
            if self.stopped:
                return
            issue = self._issue(station)
            if (
                "frequency" in reply.expect
                and self.engine.flight.pending is reply
                and self._due("calls before a hand-off is heard")
            ):
                self._make("calls before a hand-off is heard", reply.text)
                self._waits()
                words, intent = self.rng.choice(ASKED_FIRST)
                self._transmit(station, issue, raw, self._say(station, raw, words, intent=intent))
                if flight.unsaid is reply and self.unheard is None:
                    self.unheard = unheard  # it still stands, and is said next
                return
            if not self._still_said(reply):
                return  # dropped: the radio says nothing, and the controller decides again
            self.engine.on_air(reply)
            self._heard(station, issue, raw, reply)
            return
        if self._late():
            return
        super()._radio(raw)

    def _still_said(self, reply: Reply) -> bool:
        """Whether the radio still says a call that was decided: `radio.AtisBroadcaster._still_to_say`."""
        pending = self.engine.flight.pending
        return (
            not reply.expect or pending is reply or (reply.correction and pending is not None and pending.expect == reply.expect)
        )

    def _late(self) -> bool:
        if self.waiting_since is None or self.t - self.waiting_since < WAY_FORWARD_S:
            return False
        who = self.station.callsign if self.station else "nobody"
        self.problem("nothing to go by after something unusual", f"{who} said nothing for {WAY_FORWARD_S:.0f} seconds", stop=True)
        return True

    def _waits(self) -> None:
        self.waiting_since = self.t

    def _heard(self, station: Any, issue: Issue | None, raw: SimState, reply: Reply) -> None:
        if self.engine.flight.unsaid is reply and self.unheard is None and not reply.correction:
            self.unheard = (station.key, reply)  # decided this moment: heard at the next look, if nothing comes first
            return
        self._check(station, issue, raw, reply)
        if not self.stopped:
            super()._heard(station, issue, raw, reply)

    def _follow(self, station: Any, reply: Reply) -> None:
        super()._follow(station, reply)
        if reply.expect.keys() & set(LEADS_ON) or self.plane.on_ground:
            self.waiting_since = None
        if "frequency" in reply.expect and not self.plane.on_ground:
            self.check_in = True  # to a controller it may have talked to before, perhaps on this same frequency
        if reply.event == "go_around" and not self.plane.on_ground:
            self._go_around_now(reply)
        if self.around and "report final" in reply.text:
            self.round_again = True

    # ---- what must hold -------------------------------------------------------------------------------------------

    def _check(self, station: Any, issue: Issue | None, raw: SimState, reply: Reply) -> None:
        text, plane = reply.text, self.plane
        if self.held_since is not None and "holding cancelled" in text:
            self.held_since = None
            self.lateral = ("route", [(self.destination.lat, self.destination.lon)])
        elif self.held_since is not None and self.t - self.held_since > HELD_TOO_LONG_S:
            self.problem("a hold that does not end", text, stop=True)
        if self.around and "cleared to land" in text:
            self.problem("cleared to land while going around", text, stop=True)
        if re.search(r"cleared [^,]*approach", text):
            self.around = False
        if "off your filed route" in text and any(event.startswith("diverts") for event in self.made):
            self.problem("held to the route it had before it diverted", text)
        if "cleared for takeoff" in text and issue is not None:
            self._check_tailwind(station, issue, text)
        flight = self.engine.flight
        if plane.on_ground and not flight.has_been_airborne and flight.sid and flight.runway and "cleared for takeoff" in text:
            sid = self.engine.procedures(self.origin.ident).sids.get(flight.sid)
            runways = sid.runways() if sid is not None and hasattr(sid, "runways") else None
            if runways and flight.runway not in runways:
                self.problem("a departure that does not leave from the runway", f"{flight.sid}, runway {flight.runway}: {text}")

    def _check_tailwind(self, station: Any, issue: Issue, text: str) -> None:
        ends = {end: course for runway in self.origin.runways for end, course in runway.ends()}
        named = next(
            (end for end in sorted(ends, key=lambda e: -len(say.runway(e))) if f"runway {say.runway(end)}" in text), None
        )
        if named is None or issue.weather.wind_kt < 1 or named == self.began_on:
            return
        behind = lambda end: wind_on_runway(ends[end], issue.weather.wind_dir_true, issue.weather.wind_kt)[0]  # noqa: E731
        usable = [end for end in ends if end not in self.engine.closed_runways(self.origin)]
        if behind(named) > TAILWIND_KT and min(map(behind, usable), default=99.0) < TAILWIND_KT:
            self.problem("cleared for takeoff with too much tailwind", f"{behind(named):.0f} knots: {text}", stop=True)

    # ---- on the ground --------------------------------------------------------------------------------------------

    def _next_call(self, station: Any, issue: Issue | None, raw: SimState) -> dict | None:
        flight, plane = self.engine.flight, self.plane
        if plane.on_ground and not flight.has_been_airborne:
            if flight.runway and not self.wind_turned:
                self.given_runway = flight.runway
                turns = self.stage in ("push", "taxi request") and "wind turns before taxi"
                turns = turns or (self.stage == "ready" and "wind turns at the holding point")
                if turns and self._due(turns):
                    self._make(turns, f"on runway {flight.runway}")
                    self.wind_turned = True
                    return None
            if self.stage in ("push", "taxi request") and station.kind in ("ground", "tower"):
                other = (
                    self._another_runway(issue) if "asks for another departure runway" in self.plan and flight.runway else None
                )
                if other:
                    self._make("asks for another departure runway", f"{other} for {flight.runway}")
                    return self._say(station, raw, f"request runway {say.runway(other)}", intent="request_runway", runway=other)
                self.plan.pop("asks for another departure runway", None)
            return super()._next_call(station, issue, raw)
        if plane.on_ground:
            return super()._next_call(station, issue, raw)
        if self.check_in:
            self.check_in = False
            if station.key in flight.contacted:
                return self._again(station, issue, raw)
        call = self._event_in_the_air(station, raw)
        return call or super()._next_call(station, issue, raw)

    def _again(self, station: Any, issue: Issue | None, raw: SimState) -> dict | None:
        """Back with a controller the flight has talked to before: checked in with as the first time."""
        if station.kind == "tower":
            calls = self._calls(station, issue, raw)
            return calls.get("Check in") or calls.get("Final") or calls.get("Inbound for landing")
        return self._say(station, raw, "with you", intent="check_in")

    def _another_runway(self, issue: Issue | None) -> str | None:
        given = self.engine.flight.runway
        ends = [
            end for runway in self.origin.runways for end in (runway.end1, runway.end2) if given not in (runway.end1, runway.end2)
        ]
        closed = self.engine.closed_runways(self.origin)
        raw: SimState = {"aircraft_type": self.aircraft}
        fits = [
            e for e in ends if e not in closed and not acceptable_runway(self.origin, e, issue.weather if issue else None, raw)
        ]
        return self.rng.choice(sorted(fits)) if fits else None

    def _ground_instruction(self, reply: Reply) -> None:
        """A change of runway after the taxi has begun: the new route, from where the aircraft is."""
        airport = self._ground_airport()
        if (
            self.stage in ("ready", "taxi out")
            and airport is self.origin
            and re.search(r"\btaxi(?: via| to holding|,)", reply.text)
        ):
            super()._ground_instruction(reply)
            runway = next(
                (end for rw in airport.runways for end in (rw.end1, rw.end2) if reply.expect.get("runway") == end), None
            )
            runway = runway or self.engine.flight.runway
            if runway != self.departure_runway or self.stage == "ready":
                self.departure_runway, crossing = runway, self.crossing_cleared
                self._start_taxi("runway")
                # "Taxi to ..., cross runway one two right": the crossing came with the new route.
                self.crossing_cleared = crossing if "cross runway" in reply.text else set()
            return
        super()._ground_instruction(reply)

    # ---- in the air -----------------------------------------------------------------------------------------------

    def _fly_in_the_air(self) -> None:
        back_on_final = self.lateral[0] == "final"
        at_its_level = self.cleared is not None and self.plane.feet > self.cleared - 200
        if self.round_again and self.around and (back_on_final or at_its_level):
            # Nobody to vector it: at its level, the pilot flies the approach again as it flew the first.
            self.round_again, self.around = False, False
            self.landing_runway = self.engine.flight.runway
            if not back_on_final:
                self.lateral = ("own", None)
        super()._fly_in_the_air()

    def _wanted_heading(self) -> float:
        """Its own way to final from far above the path, as after an emergency in the cruise: round and round, down."""
        plane, there = self.plane, self.destination
        high = plane.feet - there.elev_ft - 4000
        if self.lateral[0] == "own" and high > DESCENT_FT_PER_NM * distance_nm(plane.lat, plane.lon, there.lat, there.lon):
            return (plane.heading + 90) % 360
        return super()._wanted_heading()

    def _ready_to_report_final(self) -> bool:
        return not self.around and super()._ready_to_report_final()

    def _event_in_the_air(self, station: Any, raw: SimState) -> dict | None:
        flight, plane = self.engine.flight, self.plane
        if station.key not in flight.contacted or self.stage not in ("en route", "departure"):
            return None
        if self.in_emergency and "cancels" in self.made[-1] and self.t - self.emergency_at > 60:
            self.in_emergency = False
            return self._say(station, raw, "cancel emergency", intent="cancel_emergency")
        if station.kind != "center" or plane.feet < 10000 or getattr(station.center, "oceanic", False):
            return None
        left = distance_nm(plane.lat, plane.lon, self.destination.lat, self.destination.lon)
        if self.offer_asked:
            return self._takes_the_offer(station, raw)
        if self.held_since is not None:
            return None
        near = "declares an emergency and takes the nearest airport"
        if near in self.plan and left < self.total * 0.7 and self._due(near):
            self._make(near)
            self.offer_asked = True
            return self._say(station, raw, "mayday, mayday, mayday, engine failure", intent="mayday", nature="engine")
        for event in ("holds on the way", "asks for a waypoint off the route"):
            if event in self.plan and OFF_ROUTE_NM[1] + 60 < left < self.total * 0.8 and not self.in_emergency:
                there = self._waypoint_ahead()
                if there is None:
                    del self.plan[event]
                    return None
                self._make(event, there[0])
                if event == "holds on the way":
                    self.held_since = self.t
                    self._holds_at(there[1:])
                    return self._say(station, raw, f"request hold at {there[0]}", intent="request_hold", fix=there[0],
                                     minutes=HOLD_MIN)  # fmt: skip
                self.lateral = ("route", [there[1:], (self.destination.lat, self.destination.lon)])
                return self._say(station, raw, f"request direct {there[0]}", intent="request_direct", fix=there[0])
        for event in ("declares an emergency and cancels it", "declares an emergency and lands"):
            if event in self.plan and left < self.total * 0.8 and self._due(event):
                self._make(event)
                self.in_emergency, self.emergency_at, self.code_before = True, self.t, flight.squawk
                return self._say(station, raw, "pan pan, pan pan, pan pan, engine trouble", intent="pan_pan")
        for event in ("diverts by code", "diverts by name"):
            if event in self.plan and left < self.total * 0.7 and not self.in_emergency:
                other = self._somewhere_else(by_name=event.endswith("name"))
                if other is None:
                    del self.plan[event]
                    return None
                self._make(event, f"{other.ident} ({other.spoken_name})")
                self._diverts_to(other)
                said = other.ident if event.endswith("code") else other.spoken_name
                return self._say(station, raw, f"request diversion to {said}", intent="request_diversion", destination=said)
        return None

    def _takes_the_offer(self, station: Any, raw: SimState) -> dict | None:
        """The airport the controller offered, asked for. With none in reach the flight goes on to its own."""
        self.offer_asked = False
        offered = self.engine.flight.offered
        airport = self.db.airport(offered) if offered else None
        tower = self.db.station_of(airport, "tower") if airport else None
        if (
            airport is None
            or tower is None
            or vfr.service(tower) is not None
            or airport.ident in (self.origin.ident, self.destination.ident)
        ):  # no controller there
            return None
        self._diverts_to(airport)
        return self._say(station, raw, f"request diversion to {offered}", intent="request_diversion", destination=offered)

    def _waypoint_ahead(self) -> tuple[str, float, float] | None:
        """A waypoint ahead, to one side of the way there: a name only one place near here has."""
        plane, navfix = self.plane, self.engine.navfix
        if not navfix:
            return None
        onward = bearing(plane.lat, plane.lon, self.destination.lat, self.destination.lon)
        found = []
        for name, places in navfix.fixes.items():
            if not (len(name) == 5 and name.isalpha()):
                continue
            for lat, lon in places:
                if (
                    abs(lat - plane.lat) > 1.6
                    or not OFF_ROUTE_NM[0] <= distance_nm(plane.lat, plane.lon, lat, lon) <= OFF_ROUTE_NM[1]
                ):
                    continue
                turn = abs((bearing(plane.lat, plane.lon, lat, lon) - onward + 180) % 360 - 180)
                if 5 < turn < OFF_ROUTE_DEG and navfix.position(name, plane.lat, plane.lon) == (lat, lon):
                    found.append((name, lat, lon))
        return self.rng.choice(sorted(found)) if found else None

    def _holds_at(self, fix: tuple[float, float]) -> None:
        """To the waypoint and round it, until the further clearance comes."""
        plane = self.plane
        back = (bearing(plane.lat, plane.lon, *fix) + 180) % 360
        self.lateral = ("route", [fix, *[point for _ in range(40) for point in (_moved(*fix, back, 12), fix)]])

    def _somewhere_else(self, by_name: bool) -> Any:
        plane, found = self.plane, []
        nearest = max(DIVERT_NM[0], plane.feet / DESCENT_FT_PER_NM + 10)  # one the aircraft can still descend to
        rows = self.db.db.execute(
            "SELECT DISTINCT a.ident, a.lat, a.lon FROM airports a JOIN freqs f ON f.ident = a.ident WHERE f.kind = 'tower' "
            "AND a.lat BETWEEN ? AND ? ORDER BY a.ident",
            (plane.lat - DIVERT_NM[1] / 60, plane.lat + DIVERT_NM[1] / 60),
        ).fetchall()
        for ident, lat, lon in rows:
            if not nearest <= distance_nm(plane.lat, plane.lon, lat, lon) <= DIVERT_NM[1]:
                continue
            if ident in (self.origin.ident, self.destination.ident):
                continue
            if not by_name and not (len(ident) == 4 and ident.isalpha()):
                continue  # no code a pilot could say
            airport = _known(self.db, ident)
            tower = self.db.station_of(airport, "tower")
            if tower is None or vfr.service(tower) is not None or max(rw.length_m for rw in airport.runways) < 1800:
                continue
            named = self.db.named(airport.spoken_name)
            if by_name and (named is None or named.ident != airport.ident):
                continue
            found.append(airport)
        return self.rng.choice(found) if found else None

    def _diverts_to(self, airport: Airport) -> None:
        """Another airport to fly to, and nothing left of the way to the first."""
        # The alternate filed is another airport again: the one asked for is the one to be cleared to.
        plan = self.engine.flight.plan
        assert plan is not None, "every simulated flight files one"
        self.engine.flight.plan = replace(plan, alternate=self.origin.ident)
        self.destination, self.diverted_at = airport, self.t
        self._forget_the_approach()
        self.expected_runway, self.stars, self.star_seen, self.vectors, self.arrival_nm = None, False, None, 0, 0.0
        self.lateral = ("route", [(airport.lat, airport.lon)])
        self._waits()

    def _check_destination_controller(self) -> None:
        # Diverted to an airport a few miles off: the hand-off comes with the next instructions, not at that moment.
        if self.t - self.diverted_at > HANDED_WITHIN_S:
            super()._check_destination_controller()

    def _forget_the_approach(self) -> None:
        self.approach_runway = self.landing_runway = self.landing_cleared = None
        self.past_iaf, self.iaf, self.windows, self.side, self.joined, self.turned_out = False, None, [], None, None, False

    def _heads_for_it(self, text: str) -> None:
        if f"cleared to {self.destination.spoken_name}" not in text:
            detail = f"asked for {self.destination.ident}: {text}"
            self.problem("cleared to another airport than the one asked for", detail, stop=True)

    def _flies_the_arrival(self, text: str) -> None:
        """Cleared by way of an arrival: its track, from the waypoint it begins at."""
        flight = self.engine.flight
        if " arrival, " in text and flight.star_fixes:
            points = [*(point[1:] for point in self.engine.route()), *(point[1:] for point in flight.star_fixes)]
            self.lateral = ("route", [*dict.fromkeys(points), (self.destination.lat, self.destination.lon)])

    def _transmit(self, station: Any, issue: Issue | None, raw: SimState, call: dict) -> None:
        if BAD_TEXT.search(call["text"]):
            self.problem("a suggested call reads wrong", call["text"])
        self.note("pilot", call["text"])
        reply = self.watch.handle(Intent.from_dict(call["intent"]), station, issue, raw)
        if reply is None:
            self.problem("a suggested call is not answered", f"'{call['label']}' to {station.callsign}", stop=True)
            return
        if reply.text:
            if call["intent"]["intent"] == "request_diversion":
                self._heads_for_it(reply.text)
                self._flies_the_arrival(reply.text)
            if call["intent"]["intent"] == "request_hold" and "expect further clearance" not in reply.text:
                self.problem("a hold on the way is not given", reply.text, stop=True)
            if call["intent"]["intent"] == "request_direct" and "unable" in reply.text:
                self.problem("a waypoint ahead is not given", reply.text, stop=True)
            if call["intent"]["intent"] == "mayday" and "nearest suitable airport" not in reply.text:
                self.note("event", f"no airport offered: {reply.text}")
            if call["intent"]["intent"] == "cancel_emergency" and self.engine.flight.squawk != self.code_before:
                self.problem("the emergency code is kept after the emergency", f"{self.engine.flight.squawk}: {reply.text}")
            if not self.stopped:
                self._heard(station, issue, raw, reply)

    def _check_final(self) -> None:
        position, station = self._final_position(), self.station
        miles = position.along_nm if position is not None else 99.0
        on_final = position is not None and position.cross_nm < 0.5 and station is not None and station.kind == "tower"
        circling = self.approach_runway and self.landing_runway != self.approach_runway
        if on_final and not circling and not self.around:
            both = "runway occupied on two approaches"
            if miles < OCCUPIED_NM + 6 and not self.occupied and not self.blocked:
                for event, times in (("runway occupied on short final", 1), (both, 2)):
                    if event in self.plan:
                        self._make(event)
                        self.occupied = times
            if self.occupied and miles < OCCUPIED_NM:
                self.blocked, self.occupied = True, self.occupied - 1
            if not self.blocked and miles < AROUND_NM and self.landing_cleared and self._due("goes around"):
                return self._goes_around("goes around")
            early = "goes around before the landing clearance"
            if not self.blocked and early in self.plan and self.engine.flight.awaiting_landing and miles < 14:
                return self._goes_around(early)
        if self.blocked and not self.around and miles < 0.4:
            self.problem("no go-around with the runway occupied", f"{miles:.1f} NM out", stop=True)
            return
        super()._check_final()

    def _goes_around(self, event: str) -> None:
        self._make(event)
        raw = self._raw()
        _, station = current_station(self.db, raw)
        self._climb_away()
        if station is not None:
            self._transmit(station, self._issue(station), raw, self._say(station, raw, "going around", intent="going_around"))

    def _go_around_now(self, reply: Reply) -> None:
        """Told to go around: the pilot climbs away, and does what came with it."""
        self._climb_away(reply)

    def _climb_away(self, reply: Any = None) -> None:
        course = _runway_course(self.destination, self.landing_runway or self.approach_runway) or self.plane.heading
        self._forget_the_approach()
        self.around, self.blocked, self.vectors, self.arrival_nm = True, False, 0, 0.0
        self.lateral = ("heading", course)
        if reply is None or "altitude" not in reply.expect:
            self.cleared = self.destination.elev_ft + 3000
            self._waits()
        self.speed_kt = None


def choose(seed: int, origin: str, destination: str) -> tuple[random.Random, dict[str, int]]:
    """One or two events for this flight, and which chance for each is taken."""
    rng = random.Random(f"unusual-{seed}-{origin}-{destination}")
    names = rng.sample(sorted(EVENTS), rng.choice((1, 2)))
    if any(len(set(names) & set(group)) > 1 for group in EITHER):
        names = names[:1]
    return rng, {name: rng.randrange(EVENTS[name]) for name in names}


def fly_unusual(
    db: AirportDB, shared: dict, origin: str, destination: str, seed: int = 1, plan: dict[str, int] | None = None
) -> Any:
    """One flight gate to gate with unusual events: (problems as (kind, detail), radio work)."""
    rng, chosen = choose(seed, origin, destination)
    return UnusualPilot(db, shared, origin, destination, chosen if plan is None else plan, rng).run()


def unusual_summary(results: list[tuple[str, list, list]]) -> str:
    """How often each event happened, and on how many of those flights something then went wrong."""
    lines = ["unusual events (flights with a problem after it):"]
    for event in EVENTS:
        marks = (f"event: {event}", f"event: {event}:")
        flights = [problems for _, problems, said in results if any(line.endswith(marks[0]) or marks[1] in line for line in said)]
        lines.append(f"  {len(flights):>4} ({sum(bool(problems) for problems in flights)})  {event}")
    return "\n".join(lines)
