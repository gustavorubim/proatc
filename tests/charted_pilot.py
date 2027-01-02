"""A pilot who flies the last hour of a flight into one of the places of `charted.py`, with that place's charts.

The simulated flight of `proatc.flights` does as it is told, from gate to gate, and takes its waypoints and altitudes
from what the engine laid out. This one starts in the cruise and looks everything up in its own charts (`Place`): so an
engine that reads a chart wrongly is found out, and not agreed with. All that was said, and where the aircraft was, is
kept for `test_charted_flights.py` to judge.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from proatc import atis, centers, navdata
from proatc import phraseology as say
from proatc.datis import RealRunways
from proatc.flightplan import FlightPlan
from proatc.flights import Aircraft, GateToGate
from proatc.navdata import bearing, distance_nm
from proatc.vectors import locate
from proatc.weather import Cloud, Weather

from .charted import COMMON, Leg, Place, Point, World, miles_along, there

FASTEST_FPM = 3500.0  # with the speed brakes out
MENU_EVERY_S = 120.0  # the calls on offer are looked at this often
LATE_S = 90.0  # how long a busy pilot takes to call the next controller, or to change to their frequency
WRONG_FT = 800  # how far off its level a pilot who has it wrong levels off
BY_SIGHT_BELOW_FT = 17000  # where a flight may go by sight, anywhere
SINKS_FPM = 280  # so slowly that a look at the radar shows it level
STEEPEST_UP = 1200.0  # feet a mile: the made-up departures ask for more than a real one
FAMILIES = {"I": "ILS", "R": "RNAV", "H": "RNAV", "D": "VOR"}  # what an ATIS calls each kind of approach
LONGEST_S = 6000.0  # an arrival takes less than an hour and a half
WIND_KT = 14


@dataclass
class Said:
    """One thing a controller said, with where the aircraft was."""

    t: float
    by: str  # the station's name
    kind: str
    key: str
    text: str
    expect: dict
    event: str | None
    after: str | None  # the pilot's call it answers; None: said unasked
    at: Point
    feet: float
    heading: float
    held: float | None  # the level the flight was cleared to before
    flown: float  # miles
    to_run: float | None  # miles left along the arrival, as the chart has it, while it is flown
    lateral: str  # how the aircraft was finding its way
    khz: int  # the frequency it was said on
    runway: str | None  # the runway to expect, as told before this
    ahead: tuple[Leg, ...]  # the arrival's waypoints still to come

    @property
    def level(self) -> float | None:
        return float(self.expect["altitude"]) if "altitude" in self.expect else None

    def __str__(self) -> str:
        return f"{self.by}, at {self.feet:,.0f} ft: {self.text}"


@dataclass
class Moment:
    t: float
    at: Point
    feet: float
    flown: float
    cleared: float | None
    khz: int | None
    heading: float
    lateral: str


@dataclass
class Called:
    """One thing the pilot said, and what the aircraft was doing."""

    t: float
    label: str
    text: str
    to: str  # the kind of station
    away: float  # miles from the airport
    feet: float
    climbing_fpm: float
    cleared: float | None


@dataclass
class KnownAtis:
    """The real ATIS of the airport, already read."""

    found: RealRunways

    def runways(self, airport) -> RealRunways:
        return self.found


class ChartedFlight(GateToGate):
    """From the cruise, `start` miles out, to the runway."""

    def __init__(self, world: World, place: Place, *, seed: int = 1, start: float = 150, cruise: int = 35000,
                 wind_turned: float = 0, planned: str | None = None, slope: float = 290, stream: int = 0,
                 change: str = "", fog: bool = False, blank: bool = False, warm: float = 0.0, turn_deg_s: float = 3.0,
                 drift: tuple[float, float] | None = None, filed_ft: int | None = None, one_lands: bool = False,
                 atis_names: bool = False) -> None:  # fmt: skip
        """`wind_turned`: the wind on the ground, in degrees from straight down the runway its arrival is drawn to. `planned`: the
        runway in the flight plan. `slope`: how steeply the aircraft comes down when nothing asks for more, in feet a mile.
        `change`: what happens on the way, one of `CHANGES`. `warm`: how much higher the aircraft really is than its
        altimeter shows, as in warm air (0.04: four hundred feet at ten thousand). `turn_deg_s`: how fast it turns.
        `drift`: the wind aloft that carries it off a heading: knots at twenty thousand feet, and where to, from the
        way it lands (0: along with it). `filed_ft`: the level in the
        flight plan, where the flight is still below it.
        `one_lands`: another aircraft is about to land, all the time.
        `blank`: the app was started in the air, and knows of no clearance.
        `atis_names`: the airport's real ATIS is known, and names an approach that is not the most precise one."""
        self.world, self.place, self.start = world, place, start
        self.slope, self.warm, self.turn_deg_s, self.drift = slope, warm, turn_deg_s, drift
        self.extra_miles = 60.0 if drift else 0.0  # blown along, it needs more miles to come down
        assert change in ("", *CHANGES), change
        self.change, self.changed_at, self.asked_at, self.fog = change, None, None, fog
        self.star = place.star
        self.filed_legs = [leg for leg in place.route if distance_nm(*leg.at, *place.centre) < start - 5]
        route = [leg.fix for leg in self.filed_legs]
        route += [self.star.legs(None)[0].fix, self.star.name] if self.star else []
        self.other_end, self.one_lands = wind_turned > 90, one_lands
        if planned == "another":
            planned = next(end for end in place.runways if end != place.landing.end)
        wind = ((place.landing.course + wind_turned) % 360, WIND_KT)
        super().__init__(world.db, world.shared, place.origin, place.ident, seed, route=["", ""], wind=wind,
                         cruise=cruise, stream=stream or one_lands)  # fmt: skip
        self.engine.set_plan(FlightPlan(place.origin, place.ident, route, filed_ft or cruise, star=self.star.name if self.star else None,
                                        arrival_runway=planned, alternate=place.origin))  # fmt: skip
        if fog:
            self.first_weather = Weather(wind[0], wind[1], visibility_sm=1.0, clouds=[Cloud(1.0, 400)], qnh_hpa=1009)
        for memory in (navdata.TALKING_TO, navdata._HELD, centers._HELD):
            memory.clear()  # who answered the flight before this one
        atis._REAL.clear()
        self.atis_approach = place.approaches_to(place.landing.end)[-1] if atis_names else None
        if self.atis_approach is not None:
            end = place.landing.end
            self.engine.real_atis = KnownAtis(RealRunways((end,), (end,), approaches=((end, FAMILIES[self.atis_approach.kind]),)))
        flight = self.engine.flight
        flight.has_been_airborne, flight.origin_ident, flight.rules = True, place.origin, "IFR"
        flight.squawk, flight.cleared_ft = "4271", cruise
        if blank:
            flight.squawk = flight.cleared_ft = flight.rules = None
        self.cleared = float(cruise)
        self.stage = "en route"
        self.asked_for: str | None = None  # the call being answered
        self.heard: list[Said] = []
        self.called: list[Called] = []
        self.menus: list[tuple[Moment, str, set[str]]] = []  # (when, the kind of station, the calls offered)
        self.moments: list[Moment] = []
        self.crossed: list[tuple[Leg, float]] = []  # the arrival's waypoints, and the height each was crossed at
        self.stayed_with: set[str] = set()
        self.with_centres: set[str] = set()
        self.advised = False  # told to change to the frequency where pilots talk to each other
        self.legs: list[Leg] = []
        self.arrival = self.star.legs(None) if self.star else []
        self._fly_along([*self.filed_legs, *self.arrival])

    # ---- the charts ------------------------------------------------------------------------------------------------

    def _parked_at_origin(self) -> Aircraft:
        at = self.place.out(self.start)
        first = self.filed_legs[0].at if self.filed_legs else self.arrival_start()
        return Aircraft(*at, float(self.cruise), bearing(*at, *first), 460.0, False)

    def arrival_start(self) -> Point:
        return self.star.legs(None)[0].at if self.star else self.place.centre

    def _fly_along(self, legs: list[Leg]) -> None:
        """Along these waypoints, from where the aircraft is; the airport comes after the last."""
        here = (self.plane.lat, self.plane.lon)
        ahead = list(legs)
        while len(ahead) > 1:
            (one, two), leg = (ahead[0].at, ahead[1].at), distance_nm(*ahead[0].at, *ahead[1].at)
            behind = distance_nm(*here, *two) < leg or abs((bearing(*here, *one) - bearing(*one, *two) + 180) % 360 - 180) > 110
            if not behind or leg < 0.1:
                break
            ahead.pop(0)
        self.legs = ahead
        self.lateral = ("route", [*(leg.at for leg in ahead), self.place.centre])
        self.star_seen = [] if self.star else None  # an arrival is flown: on past its last waypoint, not to the airport

    def _arrival_to_the_runway(self) -> None:
        """Told which runway to expect, the pilot flies the arrival's part for it."""
        runway = self.place.runways.get(self.approach_runway or self.expected_runway or "")
        if self.star is None or runway is None or self.star_for == runway.end or runway.end not in self.star.parts:
            return
        self.star_for = runway.end
        self.arrival = self.star.legs(runway)
        self._fly_along([*self.filed_legs, *self.arrival])

    star_for: str | None = None
    when_ready = False  # told to go down at its own discretion
    reach: tuple[Leg, float] | None = None  # "level by": the waypoint and the level

    def _final(self):
        runway = self.place.runways.get(self.approach_runway or self.landing_runway or "")
        return (runway.threshold, runway.course) if runway else None

    def _approach_named(self, text: str, fix: str | None = None):
        """The approach of the chart that a clearance names, from the fix it says."""
        runway = self.approach_runway
        named = [approach for approach in self.place.approaches_to(runway or "") if f"cleared {approach.said} approach" in text]
        if fix is not None:
            named = [approach for approach in named if any(self.place.word(each) == fix for each in approach.ways_in)]
        return named[0] if named else None

    def _fly_procedure(self, fix_words: str, runway: str, text: str = "") -> None:
        approach = self._approach_named(text, fix_words.strip())
        if approach is None:
            self.problem("approach not on the chart", f"no such approach begins at {fix_words}: {text}", stop=True)
            return
        fix = next(fix for fix in approach.ways_in if self.place.word(fix) == fix_words.strip())
        legs = approach.legs(fix)
        self.past_iaf, self.iaf, self.windows = False, legs[0].at, []
        way = [leg.at for leg in legs]
        if "descend via the" in text:
            way = [*self._down_the_arrival(legs[0].at), *way]
        self.lateral = ("procedure", way)
        self.legs = [leg for leg in self.legs if leg.at in way]
        self._crossing_said(text)

    def _down_the_arrival(self, fix: Point) -> list[Point]:
        if self.lateral[0] == "route":
            self._arrival_to_the_runway()
        ahead = list(self.legs) if self.lateral[0] == "route" else []
        at = next((n for n, leg in enumerate(ahead) if distance_nm(*leg.at, *fix) < 1.0), None)
        self.windows = [(leg.at, leg.low, leg.high) for leg in ahead[: at + 1] if leg.low or leg.high] if at is not None else []
        if not self.windows or self.windows[-1][0] != ahead[at or 0].at or self.windows[-1][1] is None:
            self.problem("nothing to descend via", "the arrival has no way down to the approach's first fix on the chart")
            self.windows = []
        else:
            self.cleared = float(self.windows[-1][1] or 0)
        return [leg.at for leg in ahead[:at]]

    def _check_altitude(self, feet: float, text: str) -> None:
        """Judged afterwards, with the place's own chart."""

    def _check_intercept(self, heading: float) -> None:
        """Judged afterwards, where final is joined."""

    def _own_descent(self, plane: Aircraft, elevation: float) -> float:
        return plane.feet if self.cleared is None else self.cleared

    # ---- the flight ------------------------------------------------------------------------------------------------

    def _run(self) -> None:
        while not self.stopped and not self.landed and not self.turned_away:
            if self.by_sight:
                if self._away() < 8:
                    return  # it lands as any visual flight does
                if self._away() < 40 and "approach" in self.place.khz:
                    self.khz = self.place.khz["approach"]
            if self.t > LONGEST_S:
                self.problem("no way forward", "the flight did not finish in time", stop=True)
                return
            self.step = self._step_seconds()
            self.t += self.step
            if self.next_khz is not None and self.changed_at is not None and self.t > self.changed_at + 2 * LATE_S:
                self.khz, self.next_khz, self.handed_to = self.next_khz, None, self.waits_for
            before = self.legs[0] if self.legs else None
            self._fly()
            self._waypoint_passed(before)
            plane = self.plane
            self.moments.append(Moment(self.t, (plane.lat, plane.lon), plane.feet, self.flown_nm, self.cleared, self.khz,
                                       plane.heading, self.lateral[0]))  # fmt: skip
            if not self.stopped and not self.landed and not self.advised:
                self._radio(self._raw())

    def _waypoint_passed(self, leg: Leg | None) -> None:
        """Kept with its height, while the aircraft finds its own way along the arrival."""
        if leg is None or self.lateral[0] not in ("route", "procedure"):
            return
        if leg.at not in self.lateral[1] and distance_nm(self.plane.lat, self.plane.lon, *leg.at) < 4:
            self.crossed.append((leg, self.plane.feet))
            if self.station is not None and self.station.kind == "center":
                self.with_centres.add(leg.fix)
            self.legs = self.legs[1:]

    def _step_seconds(self) -> float:
        plane = self.plane
        away = distance_nm(plane.lat, plane.lon, *self.place.centre)
        return 8.0 if plane.feet > 15000 and away > 60 else 4.0

    def _ground_elevation(self) -> float:
        return self.place.elevation if distance_nm(self.plane.lat, self.plane.lon, *self.place.centre) < 40 else 0

    def _raw(self) -> dict:
        raw = super()._raw()
        weather = self.first_weather
        raw.update(pressure_alt_ft=self.plane.feet, wx_source=1, wx_qnh_pas=weather.qnh_hpa * 100, wx_wind_alt_m=[0.0],
                   wx_wind_kt=[weather.wind_kt], wx_wind_dir=[weather.wind_dir_true],
                   wx_visibility_sm=weather.visibility_sm, elevation_m=self.plane.feet * (1 + self.warm) * 0.3048)  # fmt: skip
        return raw

    def _add_stream(self, raw: dict) -> None:
        if self.one_lands:
            self.stream_nm, self.stream_t = [2.0], self.t
        super()._add_stream(raw)

    def _fly_in_the_air(self) -> None:
        """Down on a jet's slope, or steeper where a level is to be reached by a waypoint and that takes it."""
        plane, before, heading = self.plane, self.plane.feet, self.plane.heading
        steepest = self.slope
        if self.lateral[0] == "procedure" and not self.past_iaf and self.cleared is not None:
            steepest = max(steepest, (before - self.cleared) / max(self._miles_to_iaf() - 2.0, 0.1))
        elif self.lateral[0] == "route" and self.reach is not None:
            away = distance_nm(plane.lat, plane.lon, *self.reach[0].at)
            steepest = max(steepest, (before - self.reach[1]) / max(away - 2.0, 0.1))
        elif self.lateral[0] in ("final", "procedure"):
            steepest = 550.0  # down a glide path, slowed and with the gear out
        super()._fly_in_the_air()
        most = self.turn_deg_s * self.step
        plane.heading = (heading + max(-most, min(most, (plane.heading - heading + 180) % 360 - 180))) % 360
        if self.drift and self.lateral[0] in ("heading", "intercept"):  # along a route or on final it allows for it
            knots, toward = self.drift
            miles = knots * min(1.0, plane.feet / 20000) * self.step / 3600
            plane.lat, plane.lon = there((plane.lat, plane.lon), (self.place.landing.course + toward) % 360, miles)
        if self.t < self.sinks_until:  # power on, and the climb begins a moment later
            plane.feet, plane.vs_fpm = before - 700 * self.step / 60, -700.0
        elif plane.feet < before:
            flown = plane.knots * self.step / 3600
            plane.feet = max(before - min(steepest * flown, FASTEST_FPM * self.step / 60), self._target_feet())
            plane.vs_fpm = (plane.feet - before) * 60 / self.step

    def _target_feet(self) -> float:
        target = super()._target_feet()
        if self.when_ready and self.lateral[0] == "route" and self.reach is not None and target < self.plane.feet:
            # Level by a waypoint, when ready: down when a path to that waypoint is reached, not one to the runway.
            away = distance_nm(self.plane.lat, self.plane.lon, *self.reach[0].at)
            return max(target, min(self.plane.feet, self.reach[1] + self.slope * max(away - 2.0, 0.0)))
        if self.when_ready and self.lateral[0] == "route" and target < self.plane.feet:
            # At the pilot's discretion: down when a path to the runway is reached.
            # One it can fly: an aircraft that comes down on a shallower one starts down sooner.
            return max(target, min(self.plane.feet, self.place.elevation + min(self.slope, 300) * self.chart_miles()))
        if self.by_sight:
            return max(self.place.elevation + 2500, min(self.plane.feet, self.place.elevation + 300 * self._away()))
        if self.off_level and target < self.plane.feet + 2 * WRONG_FT and self.lateral[0] == "route":
            return min(self.plane.feet, target + self.off_level)
        return target

    def _joins_final(self) -> bool:
        """Not where an approach only crosses it, with a waypoint to the side still to come."""
        final = self._final()
        aside = final and any(locate(*at, *final).cross_nm > 1.0 for at in self.lateral[1] or ())
        return not aside and super()._joins_final()

    def _wanted_heading(self) -> float:
        if self.told_heading_at + self.slow_to_turn > self.t and self.lateral[0] in ("heading", "intercept"):
            return self.plane.heading
        wanted = super()._wanted_heading()
        return self.astray if self.astray is not None and self.lateral[0] == "route" else wanted

    def chart_miles(self) -> float:
        """Miles to the runway along the arrival as the chart has it, and on by way of a point ten miles out on final."""
        runway = self.place.runways.get(self.expected_runway or "") or self.place.landing
        here = (self.plane.lat, self.plane.lon)
        points = [here, *(leg.at for leg in self.legs), runway.at(10, 0)]
        return miles_along(points) + 10

    def to_run(self) -> float | None:
        """Miles left to the last waypoint of the way the aircraft is following."""
        if self.lateral[0] not in ("route", "procedure"):
            return None
        points = self.lateral[1][:-1] if self.lateral[0] == "route" and self.star else self.lateral[1]
        here = (self.plane.lat, self.plane.lon)
        return sum(distance_nm(*a, *b) for a, b in zip([here, *points], points))

    def _transmit(self, station, issue, raw, call: dict) -> None:
        self.asked_for = call["label"]
        plane = self.plane
        self.called.append(
            Called(self.t, call["label"], call["text"], station.kind, self._away(), plane.feet, plane.vs_fpm, self.cleared)
        )
        try:
            super()._transmit(station, issue, raw, call)
        finally:
            self.asked_for = None

    def _heard(self, station, issue, raw, reply) -> None:
        plane = self.plane
        self.heard.append(
            Said(self.t, station.callsign, station.kind, station.key, reply.text, dict(reply.expect), reply.event, self.asked_for,
                 (plane.lat, plane.lon), plane.feet, plane.heading, self.cleared, self.flown_nm, self.to_run(), self.lateral[0],
                 self.khz or 0, self.approach_runway or self.expected_runway, tuple(self.legs))
        )  # fmt: skip
        if station.kind == "approach":
            self.drawn = [fix for fix, _, _ in self.engine.flight.star_fixes], self.runway_told(self.heard[-1])
        super()._heard(station, issue, raw, reply)

    def _follow(self, station, reply) -> None:
        if self.changed and not self.by_sight and "flight cancelled" in reply.text:
            self.by_sight, self.cleared, self.when_ready, self.reach = True, None, False, None
            self.lateral, self.legs, self.star_seen = ("route", [self.place.centre]), [], None
        if self.by_sight:
            return
        super()._follow(station, reply)
        if "altitude" in reply.expect and "expect vectors" in reply.text:
            self.windows = []  # no longer down the arrival's own altitudes: the level said with the vectors holds
        if "heading" in reply.expect:
            self.headings += station.kind == "approach"
            if self.late_turn in (None, self.headings):
                self.told_heading_at = self.t
        by = re.search(r"level by ([^,]+)", reply.text)
        if "altitude" in reply.expect:
            leg = next((leg for leg in self.legs if by and self.place.word(leg.fix) == by.group(1)), None)
            self.reach = (leg, float(reply.expect["altitude"])) if leg else None
            self.when_ready = "pilot's discretion" in reply.text or "when ready" in reply.text
        if "no instrument approach is available" in reply.text:
            self.turned_away = True  # it has to go somewhere else, and that is another flight
        if "change to advisory frequency" in reply.text or "frequency change approved" in reply.text:
            self.advised = True
            self.turned_away = self.turned_away or not (self.approach_runway or self.landing_runway)  # on its own from here
        if "frequency" in reply.expect:
            self.calls_again = True
            if self.advised:
                return
            if self.change == "is late to call the next controller":
                self.quiet_until = self.t + LATE_S
            elif self.change == "stays with the controller that handed it on" and station.key not in self.stayed_with:
                self.stayed_with.add(station.key)
                self.next_khz, self.khz, self.changed_at = self.khz, station.khz, self.t
                self.asked_again, self.waits_for, self.handed_to = False, self.handed_to, ""

    # ---- the end ---------------------------------------------------------------------------------------------------

    @property
    def controlled(self) -> bool:
        """Whether somebody at the airport clears aircraft to land."""
        return "tower" in self.place.khz

    def _check_destination_controller(self) -> None:
        if self.advised or self.by_sight or self.next_khz or (not self.controlled and "approach" not in self.place.khz):
            return  # the centre brings it in
        super()._check_destination_controller()

    def _check_final(self) -> None:
        if self.advised:
            position = self._final_position()
            if position.along_nm <= 0.2:
                self._land()
            return
        super()._check_final()

    def _land(self) -> None:
        if self.advised:
            self.landing_cleared = self.landing_cleared or self.landing_runway or self.approach_runway
            self.landing_runway = self.landing_cleared
        super()._land()

    # ---- what happens on the way ---------------------------------------------------------------------------------------

    def _due(self, when: bool) -> bool:
        """Whether this is the moment for the change, which happens once."""
        if self.changed_at is not None or not when:
            return False
        self.changed_at = self.t
        return True

    def _away(self) -> float:
        return distance_nm(self.plane.lat, self.plane.lon, *self.place.centre)

    def _say(self, station, words: str, **intent) -> dict:
        return {"label": words, "text": f"{station.callsign}, {words}", "intent": intent}

    def _next_call(self, station, issue, raw) -> dict | None:
        if self.t < self.quiet_until:
            return None  # busy: not called yet
        if station.key in self.engine.flight.contacted and self.t > self.menu_at + MENU_EVERY_S:
            self.menu_at = self.t
            self.menus.append((self.moments[-1], station.kind, set(self.menu(station, issue, raw))))
        if station.key in self.engine.flight.contacted and self.change in CHANGES:
            call = CHANGES[self.change](self, station, issue, raw)
            if call is not None:
                return call
        if self.calls_again and station.kind in ("approach", "tower"):
            self.calls_again = False  # back with a controller it has talked to before
            if station.key in self.engine.flight.contacted:
                return self.menu(station, issue, raw).get("Check in")
        if self.by_sight and station.kind == "approach" and not self.asked_again:
            self.asked_again = True
            return self._say(station, "inbound for landing", intent="inbound", flight_rules="VFR")
        return None if self.by_sight else super()._next_call(station, issue, raw)

    def _shifted(self) -> bool:
        return self.second_weather is not None and self.wind_has_turned

    def told(self, event: str) -> bool:
        return any(said.event == event for said in self.heard)

    def answer_to(self, words: str) -> Said | None:
        """What was answered to the call that begins with these words."""
        return next((said for said in self.heard if said.after and said.after.startswith(words)), None)

    def menu(self, station, issue, raw) -> dict[str, dict]:
        return self._calls(station, issue, raw)

    quiet_until = 0.0
    calls_again = False
    menu_at = 0.0
    waits_for = ""  # the controller it was handed to
    turned_away = False
    away_from_it = False  # on its way to another airport
    wind_has_turned = False
    off_level = 0.0  # feet the pilot levels off beside its level
    asked_again = False
    direct: str | None = None  # the waypoint asked for
    wanted: str | None = None  # the runway asked for
    next_khz: int | None = None  # handed on, and not gone yet
    slow_to_turn = 0.0  # seconds until it does as it is told...
    late_turn: int | None = None  # ...with this one of the headings given; None: with them all
    headings = 0
    drawn: tuple[list[str], str | None] = ([], None)  # the arrival on the pilot's map, and the runway told by then
    sinks_until = 0.0
    by_sight = False  # no longer flying by instruments, and finds its own way
    told_heading_at = -1e9
    astray: float | None = None  # the heading it flies away from its track

    # ---- what the rules ask ------------------------------------------------------------------------------------------

    asked_visual = False
    extra_miles = 0.0

    @property
    def long_enough(self) -> bool:
        """Whether the pilot was wrong for miles, and somebody was there to see it."""
        wrong = [m for m in self.moments if self.changed_at is not None and m.t > self.changed_at and m.lateral == "route"]
        if self.off_level or self.change in ("goes down through its level", "sinks slowly from its level"):
            wrong = [m for m in wrong if m.cleared is not None and m.feet < m.cleared - 450]
            return len(wrong) > 12
        return len(wrong) > 25

    def unnoticed(self) -> float:
        """The longest it was well below the level given, under one clearance, with nobody saying so: seconds."""
        longest, since, level = 0.0, None, None
        for moment in self.moments:
            wrong = moment.lateral == "route" and moment.cleared is not None and moment.feet < moment.cleared - 450
            if not wrong:
                since = None
                continue
            if since is None or moment.cleared != level:
                since, level = moment.t, moment.cleared
            if not any(said.event == "level_bust" and since <= said.t <= moment.t for said in self.heard):
                longest = max(longest, moment.t - since)
        return longest

    @property
    def changed(self) -> bool:
        """Whether something happened on the way that changes what the controllers had planned."""
        return self.changed_at is not None

    def on_the_arrival(self, said: Said) -> bool:
        """Whether it was past the arrival's first waypoint, or about to be: only there do the chart's altitudes hold."""
        first = self.arrival[0] if self.arrival else None
        return first is not None and (first not in said.ahead or distance_nm(*said.at, *first.at) < 10)

    def runway_told(self, said: Said) -> str | None:
        """The runway the flight had been told of, with these words or before them."""
        named = [end for end in self.place.runways if re.search(rf"approach runway {say.runway(end)}(?=,| via|$)", said.text)]
        return named[0] if named else said.runway

    def runway_words(self, end: str) -> str:
        return say.runway(end)

    def with_a_centre(self, leg: Leg) -> bool:
        """Whether a waypoint was crossed before an approach controller, who may take it lower, had the flight."""
        return leg.fix in self.with_centres

    def khz_at(self, said: Said) -> int:
        return said.khz

    def may_climb(self, said: Said) -> bool:
        return said.after in ("Request climb",) or self.changed

    def may_change(self, said: Said) -> bool:
        return self.changed

    # ---- what it looked like ---------------------------------------------------------------------------------------

    def story(self) -> str:
        """The radio work, for a failed test."""
        return "\n".join(["", str(self.place), *self.said[-30:]])


# ---- the changes ---------------------------------------------------------------------------------------------------------

Change = Callable[[ChartedFlight, object, object, dict], dict | None]
CHANGES: dict[str, Change] = {}


def change(name: str) -> Callable[[Change], Change]:
    """Something that happens on the way. Called at each look while in contact: what the pilot says, if anything."""

    def kept(what: Change) -> Change:
        CHANGES[name] = what
        return what

    return kept


def wind_turns(miles: float) -> Change:
    def turns(flight: ChartedFlight, station, issue, raw) -> None:
        if flight._due(flight._away() < miles):
            before = flight.first_weather
            flight.second_weather = Weather((before.wind_dir_true + 180) % 360, 16, clouds=list(before.clouds), qnh_hpa=1009)
            flight.first_weather, flight.wind_has_turned, flight.extra_miles = flight.second_weather, True, 40

    return turns


CHANGES["the wind turns far out"] = wind_turns(70)
CHANGES["the wind turns with approach"] = wind_turns(38)
CHANGES["the wind turns near the airport"] = wind_turns(24)


@change("asks for lower, twice")
def asks_lower(flight: ChartedFlight, station, issue, raw) -> dict | None:
    if flight.changed_at is None and flight._away() < 190 and station.kind == "center":
        calls = flight.menu(station, issue, raw)
        if flight._due("Request descent" in calls):
            return calls["Request descent"]
    if flight.changed_at is not None and not flight.asked_again and flight.t - flight.changed_at > 25:
        flight.asked_again = True
        return flight._say(station, "request descent", intent="request_descent")
    return None


@change("asks for higher on the way down")
def asks_higher(flight: ChartedFlight, station, issue, raw) -> dict | None:
    lower = flight.cleared is not None and flight.cleared < flight.cruise - 1000 and flight.legs
    if flight.changed_at is not None or not lower or station.kind != "center" or not flight._due(True):
        return None
    return flight.menu(station, issue, raw).get("Request climb")


@change("goes around")
def goes_around(flight: ChartedFlight, station, issue, raw) -> dict | None:
    position = flight._final_position() if flight.lateral[0] == "final" else None
    if position is None or station.kind != "tower" or not flight._due(position.along_nm < 2.0):
        return None
    flight.extra_miles, flight.sinks_until = 80, flight.t + 9
    runway = flight.landing_runway
    course = flight.place.runways[runway].course
    flight.approach_runway = flight.landing_runway = flight.landing_cleared = None
    flight.past_iaf, flight.iaf, flight.windows, flight.side, flight.joined = False, None, [], None, None
    flight.lateral, flight.cleared, flight.speed_kt = ("heading", course), flight.place.elevation + 3000.0, None
    flight.vectors, flight.arrival_nm = 0, 0.0
    if "approach" not in flight.place.khz:  # nobody to vector it: round again by itself
        flight.lateral, flight.landing_runway, flight.turned_out = ("own", None), runway, False
    return flight._say(station, "going around", intent="going_around")


@change("is late to call the next controller")
def late_to_call(flight: ChartedFlight, station, issue, raw) -> None:
    """See `_follow`: nothing is said."""


@change("stays with the controller that handed it on")
def lingers(flight: ChartedFlight, station, issue, raw) -> dict | None:
    if flight.next_khz is None or flight.asked_again or flight.t < (flight.changed_at or 0) + LATE_S:
        return None
    flight.asked_again = True
    return flight._say(station, "request descent", intent="request_descent")


@change("asks for the descent it has been given")
def asks_again(flight: ChartedFlight, station, issue, raw) -> dict | None:
    down = (flight.cleared or flight.cruise) < flight.cruise and flight.lateral[0] == "route"
    if station.kind != "center" or not down or not flight._due(True):
        return None
    return flight._say(station, "request descent", intent="request_descent")


@change("goes on by sight, no longer on an instrument flight plan")
def cancels(flight: ChartedFlight, station, issue, raw) -> dict | None:
    high = flight.plane.feet > BY_SIGHT_BELOW_FT
    if station.kind not in ("center", "approach") or high or flight.lateral[0] != "route":
        return None
    call = flight.menu(station, issue, raw).get("Cancel IFR")
    if call is None or not flight._due(True):
        return None
    return call


def turns_late(seconds: float, only: int | None = None) -> Change:
    """Every heading is flown so many seconds late, or `only` the first, the second..."""

    def late(flight: ChartedFlight, station, issue, raw) -> None:
        if flight._due(station.kind == "approach"):
            flight.slow_to_turn, flight.late_turn, flight.extra_miles = seconds, only, 30

    return late


CHANGES["turns late, again and again"] = turns_late(25)
CHANGES["misses the first turn for a minute"] = turns_late(70, only=1)
CHANGES["misses the second turn for a minute"] = turns_late(70, only=2)


def off_its_level(fpm: float) -> Change:
    """Down to the level given and on through it, so fast, until it is told, or ten minutes."""

    def goes_on(flight: ChartedFlight, station, issue, raw) -> None:
        down = (flight.cleared or 0) < flight.cruise - 1000
        there = down and abs(flight.plane.feet - (flight.cleared or 0)) < 50 or fpm > SINKS_FPM
        if flight._due(station.kind == "center" and down and there and flight.lateral[0] == "route"):
            flight.off_level = -1.0
        elif flight.off_level and flight.changed_at is not None:
            since = flight.t - flight.changed_at
            flight.off_level = -min(float(WRONG_FT), fpm * since / 60)
            if since > 700 or flight.told("level_bust"):
                flight.off_level = 0.0

    return goes_on


CHANGES["goes down through its level"] = off_its_level(5000)
CHANGES["sinks slowly from its level"] = off_its_level(SINKS_FPM)


@change("leaves its track")
def leaves_its_track(flight: ChartedFlight, station, issue, raw) -> None:
    legs = flight.star.legs(None) if flight.star else []
    down = (flight.cleared or 0) < flight.cruise
    on_it = down and any(leg in legs for leg, _ in flight.crossed) and flight.lateral[0] == "route" and flight._away() > 55
    if station.kind == "center" and flight._due(on_it):
        onward = flight.legs[0].at if flight.legs else flight.place.centre
        flight.astray = (bearing(flight.plane.lat, flight.plane.lon, *onward) + 40) % 360
    elif (
        flight.astray is not None
        and flight.changed_at is not None
        and (flight.t - flight.changed_at > 360 or flight.told("off_route"))
    ):
        flight.astray = None


@change("goes direct to a waypoint, then asks for one behind")
def goes_direct(flight: ChartedFlight, station, issue, raw) -> dict | None:
    if station.kind != "center" or flight.lateral[0] != "route" or not flight.filed_legs:
        return None
    first, last = flight.filed_legs[0], flight.filed_legs[-1]
    if len(flight.filed_legs) > 1 and flight.legs[:1] == [first] and flight._due(True):
        flight.direct = last.fix
        flight._fly_along(flight.legs[1:])
        return flight._say(station, f"request direct {flight.place.word(last.fix)}", intent="request_direct", fix=last.fix)
    if flight.direct and not flight.asked_again and flight.crossed:
        flight.asked_again, flight.asked_at = True, flight.t
        return flight._say(station, f"request direct {flight.place.word(first.fix)}", intent="request_direct", fix=first.fix)
    return None


def diverts(by_name: bool) -> Change:
    def turns_away(flight: ChartedFlight, station, issue, raw) -> dict | None:
        place = flight.place
        if station.kind != "center" or station.center.oceanic or not flight._due(flight._away() < 130):
            return None
        other = flight.db.airport(place.aside.ident)
        flight.away_from_it, flight.destination, flight.place = True, other, place.aside
        flight.heard, flight.called, flight.menus, flight.moments, flight.crossed = [], [], [], flight.moments[-1:], []
        said = other.spoken_name if by_name else other.ident
        flight.lateral = ("route", [(other.lat, other.lon)])
        flight.legs, flight.star_seen, flight.star = [], None, None
        return flight._say(station, f"request diversion to {said}", intent="request_diversion", destination=said)

    return turns_away


CHANGES["diverts, by the airport's code"] = diverts(False)
CHANGES["diverts, by the airport's name"] = diverts(True)


@change("asks for the other end of the runway")
def asks_other_runway(flight: ChartedFlight, station, issue, raw) -> dict | None:
    if station.kind != "approach" or not flight.expected_runway or flight.lateral[0] not in ("route", "heading"):
        return None
    wanted = next((a for a in flight.place.approaches if a.runway.end != flight.expected_runway and a.kind in "IR"), None)
    if wanted is None or not flight._due(True):
        return None
    flight.wanted = wanted.runway.end
    family = {"I": "ILS", "R": "RNAV"}[wanted.kind]
    words = f"request the {'I L S' if family == 'ILS' else 'R NAV'} approach runway {say.runway(wanted.runway.end)}"
    return flight._say(station, words, intent="request_approach", approach=family, runway=wanted.runway.end)


@change("asks for the visual approach")
def asks_visual(flight: ChartedFlight, station, issue, raw) -> dict | None:
    if station.kind != "approach" or flight.lateral[0] not in ("route", "heading") or flight._away() > 25:
        return None
    if flight.plane.feet > flight.place.elevation + 300 * flight._away() or not flight._due(True):
        return None  # not to be reached from here
    flight.asked_visual = True
    return flight._say(station, "field in sight, request visual approach", intent="request_visual")


@change("asks for vectors")
def asks_vectors(flight: ChartedFlight, station, issue, raw) -> dict | None:
    """Of whoever brings it in: on the arrival still, or cleared for the approach."""
    by_centre = station.kind == "center" and "approach" not in flight.place.khz and flight.approach_runway is not None
    if flight.lateral[0] not in ("route", "procedure", "intercept") or not (station.kind == "approach" or by_centre):
        return None
    if not flight._due(flight.approach_runway is not None or flight._away() < 30):
        return None
    flight.extra_miles = 40
    return flight._say(station, "request vectors", intent="request_vectors")


@change("says it is established long before it is")
def says_established(flight: ChartedFlight, station, issue, raw) -> dict | None:
    position = flight._final_position()
    if station.kind != "approach" or flight.lateral[0] not in ("intercept", "procedure") or position is None:
        return None
    if not flight._due(position.cross_nm > 2.5):
        return None
    return flight._say(station, "established", intent="established")


class ChartedDeparture(GateToGate):
    """From the runway of a made-up airport up to its cruise, `STOP_NM` miles on."""

    STOP_NM = 170.0

    def __init__(self, world: World, place: Place, *, wind_turned: float = 0, cruise: int = 35000) -> None:
        self.world, self.place = world, place
        for memory in (navdata.TALKING_TO, navdata._HELD, centers._HELD, atis._REAL):
            memory.clear()  # who answered the flight before this one
        wind = ((place.landing.course + wind_turned) % 360, WIND_KT)
        super().__init__(world.db, world.shared, place.ident, place.origin, 1, wind=wind, cruise=cruise)
        sid = place.sid
        route = [sid.parts[COMMON][-1].fix] if sid else []
        self.engine.set_plan(FlightPlan(place.ident, place.origin, route, cruise, sid=sid.name if sid else None))
        self.asked_for: str | None = None
        self.heard: list[Said] = []
        self.moments: list[Moment] = []

    def _take_off(self) -> None:
        super()._take_off()
        if self.stage != "departure" or self.place.sid is None:
            return
        legs = self.place.sid.legs(self.place.runways[self._runway_out()])
        self.lateral = ("route", [*(leg.at for leg in legs), (self.destination.lat, self.destination.lon)])

    def _fly_in_the_air(self) -> None:
        plane, before, flown = self.plane, self.plane.feet, self.flown_nm
        super()._fly_in_the_air()
        if plane.feet > before and before < self.place.elevation + 10000:  # as steeply as any of the departures asks
            plane.feet = min(self._target_feet(), before + STEEPEST_UP * (self.flown_nm - flown))
            plane.vs_fpm = (plane.feet - before) * 60 / self.step
        at = (plane.lat, plane.lon)
        self.moments.append(Moment(self.t, at, plane.feet, self.flown_nm, self.cleared, self.khz, plane.heading, self.lateral[0]))
        self.stopped = self.stopped or self.flown_nm > self.STOP_NM

    def _heard(self, station, issue, raw, reply) -> None:
        plane = self.plane
        self.heard.append(
            Said(self.t, station.callsign, station.kind, station.key, reply.text, dict(reply.expect), reply.event, self.asked_for,
                 (plane.lat, plane.lon), plane.feet, plane.heading, self.cleared, self.flown_nm, None, self.lateral[0],
                 self.khz or 0, self.departure_runway, ())
        )  # fmt: skip
        super()._heard(station, issue, raw, reply)
