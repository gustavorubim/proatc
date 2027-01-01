"""The controller's decisions: a rules engine for delivery, ground and tower.

The language model turns speech into an Intent; this module decides what the controller
says, from the real airport data, the weather and where the flight is in its sequence.
Every instruction is built from templates, so runways, routes, frequencies and pressure
are never invented. `handle` returns None for requests it does not cover, and the caller
may then fall back to a free-form reply.
"""

from __future__ import annotations

import math
import random
import re
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING

from . import answers, chart, circuits, emergency, fitting, ifr, notower, questions, stands, traffic, vfr
from . import phraseology as say
from .atis import (
    RUNWAY_TAILWIND_KT,
    Issue,
    RunwaysInUse,
    close_runways,
    forget_runways,
    observed_runways,
    plan_runways,
    real_expected,
    real_runways,
    really_in_use,
    runways_in_use,
    split_runways,
    uses_faa_style,
    wind_on_runway,
)
from .centers import is_centre
from .countries import in_us
from .intents import Intent
from .navdata import (
    GROUND_SIDE,
    Airport,
    AirportDB,
    bearing,
    between,
    distance_nm,
    end_key,
    expect_station,
    forget_stations,
    prefer_airports,
)
from .procedures import filed_procedure
from .taxi import (
    FULL_LENGTH_M,
    INTERSECTION_NEEDS_M,
    ON_CENTRELINE_M,
    TaxiNetwork,
    aircraft_category,
    assign_stand,
    nearest_parking,
    parse_taxi,
    route_to_point,
    route_to_runway,
    use_airport_runway_names,
)
from .unheard import Unheard, decided
from .vectors import Position, established, locate

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from .airspace import Airspace, AirspaceIndex
    from .airways import Airways
    from .centers import AirportStation, AnyStation, CenterIndex
    from .datis import RealAtis
    from .flightplan import FlightPlan
    from .holding import HoldState
    from .ifr import Arrival
    from .metar import MetarStore
    from .navdata import Runway
    from .navfix import NavFix
    from .procedures import NavaidNames, Procedure, Procedures
    from .questions import Question
    from .realrunways import RunwayWatch
    from .restrictions import Constraint
    from .simstate import SimState
    from .taxi import Parking, Route
    from .weather import Weather

READBACK_WAIT_S = 30  # how long an instruction waits for a readback before it is repeated
# A speed on its own holds the next instruction back only this long: time for the readback, but a descent or a turn
# is not kept waiting for a speed nobody read back.
SPEED_HOLDS_S = 15
# With nothing ahead and the runway clear a tower clears an arrival to land well out, often on first contact; with
# something ahead the clearance waits for it, however near the aircraft comes (down to GO_AROUND_NM).
CONTINUE_BEYOND_NM = 10  # further out than this, tower says "continue approach"
CLEAR_TO_LAND_NM = 9.5  # and the landing clearance follows, unasked, from here in
GO_AROUND_NM = 1.0  # still no landing clearance this close in: go around
# In the United States the clearance need not wait for the aircraft ahead to be off the runway, if the controller sees
# that it will be by the time the next crosses the threshold (FAA JO 7110.65, 3-10-6, anticipating separation): "number
# two, follow the traffic on a three mile final, runway one left, cleared to land". Given when this far behind the one
# ahead, the usual spacing on final; closer than that the clearance waits, as everywhere else.
ANTICIPATE_GAP_NM = 3.0
BACKTRACK_BLOCKS_NM = 8  # traffic on final this close keeps a backtrack off the runway: it holds it for minutes
LINED_UP_NM = 0.22  # this near the threshold (400 m), on the centreline and pointing down the runway, is lined up
LINED_UP_DEG = 20
EXIT_AHEAD_NM = 0.03  # a taxiway joining the runway this far ahead of the aircraft is still a way off it
LATE_GO_AROUND_NM = 2.0  # a runway that becomes occupied after the landing clearance: go around from this close in
# What must be read back. A readback that leaves one of these out is asked for once more.
SPEED_READBACK_KT = 5  # a speed read back this far off the one given is corrected
CRITICAL = ("runway", "squawk", "frequency", "altitude", "heading", "hold_short", "crossing")
READBACK_WORDS = {
    "runway": "the runway",
    "squawk": "the squawk",
    "frequency": "the frequency",
    "altitude": "your cleared level",
    "heading": "the heading",
    "hold_short": "the runway to hold short of",
    "crossing": "the runway to cross",
}
STOPPING_MS = 8.0  # slower than this on the runway, a touch and go has become a landing
JOINING_BEYOND_NM = 5.0  # a visual flight's call to the tower from further out is answered with how to join
PARKED_AT_NM = 5.0  # parked this close to an airport is at it, when it is not standing on any
AT_AIRPORT_NM = 2.0  # on the ground this close to an airport's nearest runway is at that airport
# Calls another airport's controller answers all the same.
ANSWERED_ANYWHERE = ("radio_check", "request_information", "request_weather", "unable", "report_leaving")
REPOSITION_NM = 2.0  # on the ground, then on the ground this far away at the next look: the aircraft was moved
REPOSITION_AIRBORNE_NM = 10.0  # on the ground, then airborne this far away
REPOSITION_NM_PER_S = 0.3  # flying, then parked: further away than this for each second in between (over 1,000 knots)
ON_RUNWAY_NM = 0.022  # this close to a runway's centreline is on it
# A runway the taxi network never names counts as reached when a taxiway comes this near its centreline. Further than
# a holding point (up to 90 m out), so a network that stops at the holding points is not taken for a closed runway.
REACHED_WITHIN_M = 150
RUNWAY_END_NM = 0.008  # 15 m: a taxiway passing further beyond a runway's end does not cross it
HOLDING_SHORT_NM = 0.075  # stopped this close to a runway to be crossed: holding short of it
CROSSING_FINAL_NM = 3.0  # an aircraft on final this close in keeps a crossing waiting
HOLDING_NM = 0.15  # no further than this from the centreline (280 m) is at the holding point of a runway
ON_STAND_NM = 0.03  # this close to a stand (55 m) is on it
REACHABLE_TRIES = 12  # stands tried for one the taxiways reach
CLIMBING_FPM = 300  # faster up than this is climbing: not on final, nor coming back to land
RELEASE_DEPARTURE_NM = 25  # the tower hands a departure on within this distance (its own range is 30)


class Phase(Enum):
    PARKED = "parked"
    TAXI_OUT = "taxiing out"
    TAKEOFF_CLEARED = "cleared for takeoff"
    AIRBORNE = "airborne"
    LANDING_CLEARED = "cleared to land"
    LANDED = "landed"
    TAXI_IN = "taxiing in"


@dataclass
class Reply:
    text: str  # "" means the controller stays silent
    expect: dict = field(default_factory=dict)  # items the pilot must read back: runway, squawk, frequency, qnh
    on_correct: str = ""  # said after a correct readback (delivery's "readback correct")
    correction: bool = False  # a repeat of the pending instruction after a wrong readback
    note: str = ""  # with no text: why nobody answered (a blind call at an airfield without a controller)
    event: str = ""  # what this transmission is, for the debrief: readback_corrected, go_around, level_bust, ...
    asked: bool = False  # the pilot was already asked once to read back what was left out
    asks: dict = field(default_factory=dict)  # with a question: what its answer needs (see questions.py)
    # The frequency on_correct sends the flight to ("Testfield Ground one two one decimal seven", "121.700"): once
    # the readback is correct, it is the hand-off to follow, as one given in an instruction of its own is.
    then: tuple[str, str] | None = None


# Why the controller said nothing, shown in the app in place of an answer.
READBACK_CORRECT = "Readback correct. The controller stays silent."
ACKNOWLEDGED = "Acknowledged. The controller has nothing to add."
NOTHING_TO_READ_BACK = "No instruction is waiting for a readback. The controller stays silent."


def _then(reply: Reply | None, handing: tuple[str, str, str] | None) -> Reply | None:
    """A clearance whose 'readback correct' sends the flight on: the station and frequency it is sent to."""
    if reply is not None and handing and reply.on_correct:
        reply.then = (f"{handing[0]} {handing[1]}", handing[2])
    return reply


def handed_on(flight: Flight, pending: Reply) -> None:
    """A readback found correct: the frequency its answer sends the flight to is the next hand-off, offered in the app
    as a one-click tune and followed by auto-tune and the copilot."""
    if pending.then and pending.then[0] in pending.on_correct:
        flight.next_frequency = pending.then[1]
        flight.next_contact = (flight.pending_key, pending.then[0])
        flight.handoffs += 1


@dataclass
class Flight:
    phase: Phase = Phase.PARKED
    said_rules: str | None = None  # "VFR" or "IFR" as the pilot last said it, cleared or not
    rules: str | None = None
    destination: str | None = None
    squawk: str | None = None
    runway: str | None = None  # runway assigned for departure or landing
    touch_and_go: bool = False
    has_been_airborne: bool = False
    origin: tuple[float, float] | None = None  # where the aircraft was first seen parked
    contacted: set[str] = field(default_factory=set)
    pending: Reply | None = None  # instruction awaiting readback
    last_said: dict[str, str] = field(default_factory=dict)  # per station, for "say again"
    told_departure: bool = False
    told_vacate: bool = False
    # Instrument flight (see ifr.py)
    plan: FlightPlan | None = None
    origin_ident: str | None = None  # the airport the flight is leaving from
    sid: str | None = None
    star: str | None = None
    cleared_ft: int | None = None  # last altitude or level cleared to
    arrival: Arrival | None = None  # once an approach controller has taken the flight
    descent_given: bool = False
    descent_discretion: bool = False  # the last descent was given "at pilot's discretion": when to start is the pilot's
    via_arrival: bool = False  # cleared to "descend via" the arrival: its restrictions are the pilot's to meet
    via_to_ft: int | None = None  # the level approach's "descend via" ends at: good on the arrival only, not off it
    told_approach: bool = False
    told_sector: str | None = None  # last centre the flight was sent to
    approach_told_by: str | None = None  # the station that last said "contact approach"
    left_sector: tuple[str, float, float, int | None] | None = (
        None  # (centre, lat, lon, its kHz): the centre that handed the flight on, and where
    )
    sector_ahead: str | None = None  # the centre the flight was sent to before reaching its boundary
    direct_to: str | None = None
    next_frequency: str | None = None  # the frequency of the last hand-off, until a call is made on it
    handoffs: int = 0  # how many hand-offs have been given: the same frequency given twice is two hand-offs
    next_contact: tuple[str | None, str] | None = None  # (station, "Eastfield Tower one one niner decimal one"): that hand-off
    # (airport, runway, "departure" or "arrival"): asked for and granted, for that purpose only. It is checked
    # against the wind again every time it is used, and dropped once used or once the wind rules it out.
    requested_runway: tuple[str, str, str] | None = None
    heading_assigned: int | None = None  # the last heading given by any instruction, until it no longer stands
    crossing_given: str | None = None  # the runway of the last crossing clearance, to put back if the pilot cannot cross
    crossing_held: str | None = None  # a crossing that waits for traffic, and the pilot has been told so
    crossing_refused: str | None = None  # a crossing the pilot said "unable" to: given again only when asked for
    last_instruction: dict[str, tuple[str, dict, int]] = field(default_factory=dict)  # per station: (text, items, call)
    calls: int = 0  # how many calls the pilot has made: puts the instructions of different stations in order
    away_from: str | None = None  # the station the pilot was allowed to leave for a while; it stays quiet until called
    handoffs_held_until: float = 0.0  # after "unable" to a hand-off, controllers wait before giving another
    level_held_until: float = 0.0  # and after "unable" to a level, before giving the next one unasked
    level_said: tuple[int, bool] | None = None  # the last level given, in feet, and whether it was said as a flight level
    requested_approach: str | None = None  # the approach family asked for before reaching approach ("RNAV")
    requested_variant: str | None = None  # and its letter, when the pilot named one: "Z" for the R NAV Z
    star_procedure: Procedure | None = None
    constraints: list[Constraint] | None = None  # along the STAR; None until looked up
    deviating: bool = False  # off track around weather
    low_altitude_called: bool = False
    emergency: str | None = None  # "mayday" or "pan pan"
    code_before: str | None = None  # the squawk the flight had before it was given 7700
    # What an emergency or a diversion is about (see emergency.py)
    nature: str | None = None  # what is wrong, or the reason for the diversion: one of emergency.NATURES
    fuel_min: int | None = None  # the fuel the pilot said it has, in minutes, and when
    fuel_at: float = 0.0
    people: int | None = None  # on board, as the pilot said
    minimum_fuel: bool = False  # declared: no delay is given
    offered: str | None = None  # the nearest suitable airport, as offered when the emergency was declared
    no_radio: bool = False  # squawks 7600: nothing it says is heard, and nothing it is told is read back
    ident_seen: bool = False
    code_asked: str | None = None  # the code for trouble the controller has remarked on
    code_since: tuple | None = None  # (7600 or 7700, since when it has been set)
    hold: HoldState | None = None  # a hold on the way, given by a centre
    services_told: bool = False
    following: bool = False  # VFR flight following
    push_given: bool = False  # push back approved: not offered again
    waiting_takeoff: bool = False  # held short for traffic; the takeoff clearance follows
    backtrack: bool = False  # the taxi route ends where the runway is entered: the tower clears a backtrack first
    backtracking: bool = False  # cleared to backtrack and line up: the takeoff clearance comes at the threshold
    clearance_runway: str | None = None  # the runway the clearance's departure (SID) was chosen for
    sid_note: str = ""  # why the departure cleared is not the one filed, for the window
    sid_constraints: list[Constraint] | None = None  # the SID's 'at or above' crossings
    atis_seen: dict[str, str] = field(default_factory=dict)  # airport -> information letter last heard
    # The landing: changed only by `clear_to_land`, `continue_approach`, `landing_over` and `go_around` below.
    awaiting_landing: bool = False  # told to continue approach; landing clearance still to come
    cleared_behind: bool = False  # cleared to land behind an aircraft still on final (ANTICIPATE_GAP_NM)
    going_around: bool = False  # going around, told to or not, until the next approach reaches the tower
    touched: bool = False  # the wheels of a touch and go have been on the runway
    squawk_asked: bool = False
    bust_called_for: int | None = None  # the cleared level a bust was already called for
    level_seen: int | None = None  # the cleared level the bust watch has taken note of
    level_from_ft: float | None = None  # where the aircraft was when that level was given; None once it is reached
    seen_ft: float | None = None  # the aircraft's altitude at the last look
    off_level_since: float | None = None  # since when the aircraft has been level away from its cleared level
    pending_at: float = 0.0  # when the pending instruction was given (engine clock)
    unsaid: Reply | None = None  # the pending instruction while its voice is still being made: not yet on the air
    linked: Reply | None = None  # the pending instruction when it was sent by datalink: answered there, not read back
    pending_key: str | None = None  # the station that gave it
    pending_khz: int | None = None  # the frequency it was given on: a station that shares it may answer for it
    reminded: bool = False
    # Taxi (see _taxi_out, _taxi_in)
    crossings: list[str] = field(default_factory=list)  # runways ("09R/27L") still to be crossed, each needing a clearance
    taxi_goal: tuple | None = None  # ("runway", ident) or ("stand", lat, lon, spoken name)
    taxi_route: Route | None = None  # the one last given, for the map
    taxi_airport: str | None = None  # where that route is
    stand: Parking | None = None  # assigned after landing
    stand_asked: tuple[str, str] | None = None  # (airport, what the pilot called the place it wants to park at)
    go_arounds: int = 0
    diverting: bool = False  # on the way to another airport after a missed approach
    diverted_at: tuple[float, float] | None = None  # where it was when it was cleared to another airport
    # Visual flying (see vfr.py)
    service: str | None = None  # the radar service a VFR flight has: flight following, basic, traffic, ...
    circuits: bool = False  # staying in the circuit after takeoff
    extended: bool = False  # told to go on downwind: the tower calls the base turn
    # Without a controller at the airport (see notower.py)
    ifr_cancelled: bool = False  # the I F R flight plan was closed in the air: a visual flight from then on
    released_by: str | None = None  # the radar controller that cleared it on the ground, and releases it
    release_ends: float | None = None  # when the release is void, on the engine's clock
    vfr_from: str | None = None  # the airport a VFR flight is departing from
    told_leaving: bool = False  # frequency change given on leaving the zone
    transit: str | None = None  # the airport whose zone is being crossed
    transit_inside: bool = False
    low_approach: bool = False
    special_vfr: bool = False
    visual_to: str | None = None  # the airport radar expects it at, flying there by itself: given to its tower when near
    airspace_called: set[str] = field(default_factory=set)  # airspaces already warned about
    last_note: str = ""  # why the last call got no answer, for the app
    last_event: str = ""  # the kind of the last controller transmission, for the flight log
    seen_at: tuple | None = None  # (lat, lon, on the ground, when) at the last look at the aircraft
    sid_path: list[tuple[float, float]] = field(default_factory=list)  # the SID's track over the ground, for route watching
    star_path: list[tuple[float, float]] = field(default_factory=list)
    star_runway: str | None = None  # the runway the arrival's track was last laid out to, once approach has given one
    star_looked_at: float | None = None  # when the centre last looked whether the arrival leads to the runway in use
    sid_fixes: list[tuple[str, float, float]] = field(
        default_factory=list
    )  # the SID's waypoints as (name, lat, lon): the way back to it
    star_fixes: list[tuple[str, float, float]] = field(default_factory=list)
    question: Question | None = None  # what a controller asked and the pilot has not answered
    off_route_since: float | None = None
    off_route_called: set[str] = field(default_factory=set)
    shortcut_decided: bool = False  # whether a centre has looked, once, at giving this flight a shorter way
    on_track: set[str] = field(default_factory=set)  # the SID, STAR or route the aircraft has been on: only those are watched
    qnh_told: bool = False  # the destination's pressure was given with a descent to an altitude
    route_points: list[tuple[str, float, float]] | None = None  # the filed route, waypoint by waypoint; None until worked out

    def clear_to_land(self, runway: str, behind: bool = False) -> None:
        self.runway, self.phase, self.cleared_behind = runway, Phase.LANDING_CLEARED, behind
        self.awaiting_landing = self.going_around = False

    def continue_approach(self, runway: str) -> None:
        """No clearance to land yet: it follows unasked."""
        if self.phase == Phase.LANDING_CLEARED:
            self.phase = Phase.AIRBORNE
        self.runway, self.awaiting_landing, self.going_around, self.cleared_behind = runway, True, False, False

    def landing_over(self) -> None:
        """Nothing is left of the landing: no clearance, none to come, and what was asked for has to be asked again."""
        self.phase, self.pending = Phase.AIRBORNE, None
        self.awaiting_landing = self.touch_and_go = self.low_approach = self.touched = self.cleared_behind = False

    def go_around(self) -> None:
        self.landing_over()
        self.going_around = True

    def new_destination(self) -> None:
        """The flight is going somewhere else: what belonged to the way to the first airport is forgotten."""
        fresh = Flight()
        if self.phase == Phase.LANDING_CLEARED:
            self.phase = Phase.AIRBORNE
        for name in OF_THE_WAY_THERE:
            setattr(self, name, getattr(fresh, name))


# What a flight that diverts forgets, and what it keeps. Every field is in one of the two: a new one is put in one
# knowingly (tests/test_unusual.py), not left over from the old route because nobody thought of diversions.
OF_THE_WAY_THERE = (
    "runway", "touch_and_go", "touched", "low_approach", "awaiting_landing", "cleared_behind", "going_around", "go_arounds", "told_vacate",
    "sid", "sid_note", "sid_constraints", "sid_path", "sid_fixes", "clearance_runway", "star", "star_procedure", "star_path", "star_fixes",
    "star_runway", "star_looked_at", "constraints", "route_points", "direct_to", "on_track", "off_route_since", "off_route_called",
    "shortcut_decided", "deviating", "arrival", "descent_given", "descent_discretion", "via_arrival", "via_to_ft", "qnh_told",
    "told_approach", "approach_told_by", "told_sector", "left_sector", "sector_ahead", "next_frequency", "next_contact",
    "handoffs_held_until", "level_held_until", "heading_assigned", "requested_runway", "requested_approach", "requested_variant", "pending",
    "pending_at", "pending_key", "pending_khz", "unsaid", "linked", "reminded", "question", "push_given", "waiting_takeoff", "backtrack",
    "backtracking", "crossings", "crossing_given", "crossing_refused", "crossing_held", "taxi_goal", "taxi_route", "taxi_airport", "stand",
    "stand_asked",
    "circuits", "extended", "transit", "transit_inside", "low_altitude_called", "services_told", "offered", "hold",
    "visual_to",
)  # fmt: skip
KEPT_ON_THE_WAY = (
    "phase", "said_rules", "rules", "destination", "squawk", "squawk_asked", "has_been_airborne", "origin", "origin_ident",
    "contacted", "last_said", "last_instruction", "calls", "told_departure", "told_leaving", "plan", "cleared_ft", "level_said", "handoffs",
    "away_from", "emergency", "code_before", "service", "following", "atis_seen", "bust_called_for", "level_seen",
    "level_from_ft", "seen_ft", "off_level_since", "diverting", "diverted_at", "vfr_from", "special_vfr", "airspace_called",
    "last_note", "last_event", "seen_at", "nature", "fuel_min", "fuel_at", "people", "minimum_fuel", "no_radio", "ident_seen",
    "code_asked", "code_since", "ifr_cancelled", "released_by", "release_ends",
)  # fmt: skip


def anticipates_separation(ident: str) -> bool:
    """Whether this airport's tower clears an arrival to land behind one still ahead (ANTICIPATE_GAP_NM): the United
    States and its territories. Not Canada, which otherwise speaks as the FAA does."""
    return in_us(ident)


def _taxiway_near(network: TaxiNetwork, taxi: set[int], runway: Runway) -> bool:
    """Whether a taxiway node lies within REACHED_WITHIN_M of the runway's centreline."""
    scale = math.cos(math.radians(runway.lat1))  # a degree of longitude in degrees of latitude, near enough
    ax, ay, bx, by = runway.lon1 * scale, runway.lat1, runway.lon2 * scale, runway.lat2
    dx, dy = bx - ax, by - ay
    for node in taxi:
        lat, lon = network.nodes[node]
        along = max(0.0, min(1.0, ((lon * scale - ax) * dx + (lat - ay) * dy) / (dx * dx + dy * dy or 1.0)))
        if distance_nm(lat, lon, ay + along * dy, (ax + along * dx) / scale) * 1852 <= REACHED_WITHIN_M:
            return True
    return False


def _runway_nm(airport: Airport, lat: float, lon: float) -> float:
    """Distance to the airport's nearest runway: to its ends and its middle."""
    points = [
        point for r in airport.runways for point in ((r.lat1, r.lon1), (r.lat2, r.lon2), between(r.lat1, r.lon1, r.lat2, r.lon2))
    ]
    return min((distance_nm(lat, lon, *point) for point in points), default=99.0)


def _squawk(rng: random.Random) -> str:
    while True:
        code = "".join(str(rng.randint(0, 7)) for _ in range(4))
        if code not in ("7500", "7600", "7700", "7000", "1200", "2000") and not code.endswith("00"):
            return code


class Engine:
    def __init__(
        self, db: AirportDB, seed: int | None = None, procedures: Callable[[str], Procedures] | None = None,
        centers: CenterIndex | None = None, navaids: NavaidNames | None = None, clock: Callable[[], float] | None = None,
        navfix: NavFix | None = None, metars: MetarStore | None = None, holding: str = "never", traffic: bool = True,
        airspace: AirspaceIndex | None = None, airways: Airways | None = None, real_atis: RealAtis | None = None,
    ) -> None:  # fmt: skip
        self.db = db
        # datis.RealAtis: the runways airports are really using, from their real digital ATIS. Used on real weather
        # only: with weather the pilot has set, the real airport's runways are not this one's.
        self.real_atis = real_atis
        self._real_weather = False  # whether the sim was last seen on real weather
        # realrunways.RunwayWatch: the runways real aircraft are seen landing on and leaving, wherever the real
        # traffic feed reaches. Set by the session while real-world traffic and real-world runways are both on.
        self.runway_watch: RunwayWatch | None = None
        self.airways = airways  # airways.Airways: the waypoints along each airway
        self.airspace = airspace  # airspace.AirspaceIndex: control zones, class B/C/D, restricted areas
        self._zones: dict[str, Airspace | None] = {}  # airport -> its control zone
        self._patterns: dict[str, dict[str, str]] = {}  # airport -> {runway: "left" | "right"}
        self.traffic_enabled = traffic  # traffic calls and runway sequencing against the sim's other aircraft
        self._traffic_seen: dict[int, float] = {}  # target -> when it was last called
        # How real aircraft, when the feed is on, are fitted around: they never give way (fitting.py).
        self.fit = fitting.Fit(lambda: self.now())
        self.navfix = navfix  # navfix.NavFix: waypoint positions, holds, minimum safe altitudes
        self.metars = metars  # metar.MetarStore: reported weather at any airport
        self.holding = holding  # "never", "sometimes" or "always": holds before the approach
        self.now = clock or time.monotonic  # seconds; tests pass their own
        self.clock: Callable[[], float]  # set by the session: `now`, which the radio stops while the sim is paused
        self._load_procedures = procedures  # ident -> procedures.Procedures; default reads X-Plane's CIFP
        self._procedures: dict[str, Procedures] = {}
        self.centers = centers  # centers.CenterIndex or None
        self.navaids = navaids  # procedures.NavaidNames or None
        self.flight = Flight()
        # Set by the radio: the calls `tick` decides are spoken by a voice that takes seconds to make, and are not
        # open to a readback until `on_air` says the voice has started. Without it they count as heard at once.
        self.voiced = False
        self._unheard: Unheard | None = None  # with `flight.unsaid`: what was decided with it
        forget_runways()  # a new session: no plan yet, and nothing known of any airport's taxiways
        if centers:
            centers.forget()  # nor a centre to be called again on the frequency it was last given
        self.last_raw: SimState = {}  # the latest sim snapshot the engine was shown
        self._first_seen: tuple[tuple[float, float], Airport | None] | None = None  # where the flight began, and its airport
        self._parked_at = ""  # the airport the aircraft was last seen parked at
        self.lock = threading.RLock()
        self._networks: dict[str, TaxiNetwork] = {}
        self._closed: dict[str, set[str]] = {}  # airport -> runway ends no taxiway reaches
        self._charts: dict[str, dict] = {}
        self._map_airport: tuple[float, float, Airport | None] | None = None
        self._rerouted_at: tuple[float, float] | None = None
        # The seed is kept, and saved with the flight log, so that a log can be replayed with the same
        # squawk codes, stands and delays.
        self.seed = seed if seed is not None else random.SystemRandom().randrange(2**31)
        self._rng = random.Random(self.seed)
        self.on_new_flight: Callable[[], None] | None = (
            None  # called once a new flight begins (`reset`): the app clears what it showed of the last
        )

    # ---- helpers ------------------------------------------------------------

    def procedures(self, ident: str) -> Procedures:
        """SIDs, STARs and approaches of an airport (empty when the sim has none for it)."""
        if ident not in self._procedures:
            if self._load_procedures:
                self._procedures[ident] = self._load_procedures(ident)
            else:
                from .procedures import load

                self._procedures[ident] = load(self.db.xplane_root, ident)
            airport = self.db.airport(ident)
            if airport:
                from .procedures import use_airport_runway_names

                use_airport_runway_names(self._procedures[ident], [end for runway in airport.runways for end, _ in runway.ends()])
        return self._procedures[ident]

    def set_plan(self, plan: FlightPlan | None) -> None:
        """A new plan for a flight that has not started, or has ended, begins a new flight. One stopped on its way
        out (at a holding point, in a queue) has started: its clearance and contacts are kept."""
        with self.lock:
            flight = self.flight
            stopped = bool(self.last_raw.get("on_ground", True)) and (self.last_raw.get("groundspeed_ms") or 0.0) < 1
            on_its_way = not flight.has_been_airborne and flight.phase not in (Phase.PARKED, Phase.TAXI_IN)
            if stopped and not on_its_way and (flight.has_been_airborne or flight.squawk or flight.contacted):
                said = None if flight.has_been_airborne or flight.rules else flight.said_rules
                self.reset()
                self.flight.said_rules = said  # chosen for this flight before its plan was given: still what it is
            self.flight.plan = plan
            self.flight.route_points = self.flight.diverted_at = None
            prefer_airports([plan.origin, plan.destination, plan.alternate] if plan else [])
            self.share_plan_runways()

    def say_rules(self, rules: str) -> bool:
        """V F R or I F R as chosen in the app, for a flight no controller has cleared either way: who works it from now
        on knows. A clearance settles the matter, and is changed on the radio: then nothing changes, and False."""
        with self.lock:
            flight = self.flight
            if rules not in ("VFR", "IFR") or flight.rules:
                return False
            flight.said_rules = rules
            if rules == "VFR":
                vfr.own_way(flight)
            else:
                flight.visual_to = None
            return True

    def rules_taken(self) -> str | None:
        """What the controllers take a flight for that none of them has cleared either way yet; None once one has."""
        with self.lock:
            return None if self.flight.rules else "VFR" if vfr.visual(self.flight, self.last_raw) else "IFR"

    def share_plan_runways(self) -> None:
        """Give the ATIS the runways the plan names, so that the airport is taken to use them where the wind allows."""
        plan = self.flight.plan
        if plan is None:
            plan_runways(None, None, None, None)
            if self.runway_watch is not None:
                self.runway_watch.ahead(())
            return
        origin, destination = self.leaving_from(), self.db.airport(plan.destination or "")
        if self.runway_watch is not None:
            self.runway_watch.ahead([destination.ident] if destination else ())
        for airport in (origin, destination):
            if airport:
                self.closed_runways(airport)  # so that their ATIS leaves them out from the first time it is heard
                if self.real_atis is not None:
                    self.real_atis.runways(airport)  # asked for now, so that it is known by the time it is needed
                if self.runway_watch is not None:
                    # Watched from now: the destination from far out, so that its runway is known by the descent.
                    self.runway_watch.runways(airport, ahead=airport is destination)
        plan_runways(
            origin.ident if origin else None,
            self._planned_runway(origin, "departure"),
            plan.destination,
            self._planned_runway(destination, "arrival"),
            self._sid_runways(origin),
        )

    def parked(self, raw: SimState) -> None:
        """The aircraft, shown to the engine whatever is tuned. A plan typed in does not say where it leaves from, and the
        ATIS and the map, which go by that, are often there before the first call to a controller."""
        if "lat" not in raw or not raw.get("on_ground") or (raw.get("groundspeed_ms") or 0.0) >= 1:
            return
        with self.lock:
            airport = self.standing_at(raw)
            ident = airport.ident if airport else ""
            if ident != self._parked_at:
                self._parked_at = ident
                self._observe(raw)
                self.share_plan_runways()
            elif self.flight.origin is None and not self.flight.has_been_airborne:
                self._observe(raw)  # a new flight from the same place, or from a field with no frequencies

    def leaving_from(self) -> Airport | None:
        """The airport the plan leaves from; for one typed in, which does not say, the one the aircraft is parked at."""
        plan, flight = self.flight.plan, self.flight
        if plan is not None and plan.origin:
            return self.db.airport(plan.origin)
        if plan is None or flight.has_been_airborne:
            return self.db.airport(flight.origin_ident) if flight.origin_ident else None
        return self.standing_at(self.last_raw)

    def left_from(self) -> Airport | None:
        """The airport the flight leaves from, or left from, as far as anything tells: the plan, the controller called
        there, or where the aircraft was parked. A plan typed in names none, and its first call may be a long way off."""
        with self.lock:
            flight, plan = self.flight, self.flight.plan
            named = self.db.airport((plan.origin if plan else None) or flight.origin_ident or "")
            if named or not flight.origin:
                return named or self.leaving_from()
            if self._first_seen is None or self._first_seen[0] != flight.origin:
                lat, lon = flight.origin
                near = next((airport for _, airport in self.db.nearest(lat, lon, PARKED_AT_NM, 1)), None)
                here = self.standing_at({"lat": lat, "lon": lon, "on_ground": True})
                self._first_seen = (flight.origin, here or near)
            return self._first_seen[1]

    def _sid_runways(self, airport: Airport | None) -> frozenset[str]:
        """The runways the departure (SID) named in the plan leaves from; none when it names none, or leaves from all."""
        plan, origin = self.flight.plan, self.leaving_from()
        if plan is None or airport is None or origin is None or airport.ident != origin.ident:
            return frozenset()
        sid = filed_procedure(self.procedures(airport.ident).sids, plan.route, plan.sid)
        return frozenset((sid.runways() if sid else None) or ())

    def route(self) -> list[tuple[str, float, float]]:
        """The filed route as every waypoint it passes, with positions. Worked out once per plan."""
        from .airways import expand

        flight, plan = self.flight, self.flight.plan
        if flight.route_points is None:
            origin = self.db.airport(plan.origin) if plan and plan.origin else None
            start = (origin.lat, origin.lon) if origin else (self.last_raw.get("lat", 0.0), self.last_raw.get("lon", 0.0))
            flight.route_points = expand(plan.route, self.airways, self.navfix, start) if plan else []
        return flight.route_points

    def reset(self) -> None:
        """Start a new flight: every clearance, contact and counter is forgotten. The plan is kept."""
        with self.lock:
            plan = self.flight.plan
            self.flight = Flight(plan=plan)
            self._traffic_seen.clear()
            self.fit.reset()
            forget_stations()  # who the last flight was sent to on a shared frequency does not carry over
            if self.centers:
                self.centers.forget()
            self._rng = random.Random(self.seed)  # a new flight begins the same sequence again
            if self.on_new_flight is not None:
                self.on_new_flight()

    def active_runways(
        self, airport: Airport, issue: Issue | None = None, weather: Weather | None = None, raw: SimState | None = None
    ) -> list[str]:
        """The runways in use, as the ATIS gives them: the ones the airport's real ATIS gives where that is known;
        never one no taxiway reaches while another remains. `raw`: the sim's state, from a caller the engine has
        not been shown it by (the ATIS broadcast)."""
        weather = issue.weather if issue else weather
        if weather is None:
            return []
        self.closed_runways(airport)  # known before the choice, and from then on to the ATIS too
        self.real_runways(airport, raw)
        return runways_in_use(airport, weather.wind_dir_true, weather.wind_kt)

    def real_atis_shown(self, airport: Airport, raw: SimState | None = None) -> dict | None:
        """The airport's real digital ATIS for the window (`atistext.shown`): its broadcasts written out, what the
        controllers take from them and whether they do. None where the real ATIS is off or the airport has none."""
        from . import atistext
        from .datis import publishes

        if self.real_atis is None or not publishes(airport.ident):
            return None
        self.real_runways(airport, raw)  # asks for it when it is missing or old, and notes the sim's weather
        found = self.real_atis.runways(airport)
        entries = self.real_atis.entries(airport) if hasattr(self.real_atis, "entries") else []
        now = time.gmtime()
        return atistext.shown(entries, found, self._real_weather, now.tm_hour * 60 + now.tm_min)

    def real_runways(self, airport: Airport, raw: SimState | None = None) -> None:
        """Tell the ATIS what is known of the runways the real airport is using: what its real ATIS says, on real
        weather, where it has one; and what real aircraft are seen doing there, while the traffic feed is on."""
        if self.real_atis is None:
            real_runways(airport.ident, None)  # switched off: what was known of it is no longer used
            return
        raw = raw if raw is not None else self.last_raw
        if "wx_source" in raw:
            self._real_weather = raw["wx_source"] == 1
        found = self.real_atis.runways(airport)  # never waits: what is known now, and asked for when it is not
        real_runways(airport.ident, found if self._real_weather else None)
        if self.runway_watch is not None:
            seen = self.runway_watch.runways(airport)
            # Enough aircraft, on real weather, stand against the wind. With weather the pilot has set, or one
            # aircraft alone, the runway is taken only where the sim's wind allows it.
            observed_runways(airport.ident, seen, bool(seen and seen.sure and self._real_weather))

    def closed_runways(self, airport: Airport) -> set[str]:
        """Runway ends the scenery's taxiways do not reach: a runway drawn but closed, or one left out of the taxi
        network. A runway the network has as a runway with no taxiway joining it is one; so is a runway the network
        never names with no taxiway near it. One the network does not name but a taxiway comes near is not: many
        sceneries leave runways untagged. With no taxi network at all, no runway is known to be closed.
        apt.dat has no mark for a closed runway: a runway closed for good is taken out of the scenery or drawn
        without the taxiways that joined it, which is what is looked for here."""
        if airport.ident not in self._closed:
            network = self.network(airport)
            closed: set[str] = set()
            if network.usable:
                taxi = network.taxi_nodes()
                joined = {
                    end_key(end): bool(nodes & taxi) for name, nodes in network.runway_nodes.items() for end in name.split("/")
                }
                for runway in airport.runways:
                    known = [joined[end_key(end)] for end in (runway.end1, runway.end2) if end_key(end) in joined]
                    if not (any(known) if known else _taxiway_near(network, taxi, runway)):
                        closed.update((runway.end1, runway.end2))
            self._closed[airport.ident] = closed
            close_runways(airport.ident, closed)
        return self._closed[airport.ident]

    def _planned_runway(self, airport: Airport | None, purpose: str) -> str | None:
        """The plan's departure runway at its origin, or its arrival runway at its destination, as the airport names
        it: a plan's '01L' is the airport's '1L'."""
        plan = self.flight.plan
        if plan is None or airport is None:
            return None
        ident, runway = (
            (plan.origin, plan.departure_runway) if purpose == "departure" else (plan.destination, plan.arrival_runway)
        )
        if not runway or (ident or "").upper() != airport.ident:
            return None
        return next((end for rw in airport.runways for end in (rw.end1, rw.end2) if end_key(end) == end_key(runway)), None)

    def _long_enough(self, airport: Airport, idents: list[str], raw: SimState) -> list[str]:
        """Of these runways, those as long as an aircraft of this kind needs; all of them when none is."""
        need = INTERSECTION_NEEDS_M[aircraft_category(raw.get("aircraft_type"), self._airline() is not None)]
        lengths = {end: rw.length_m for rw in airport.runways for end in (rw.end1, rw.end2)}
        return [ident for ident in idents if lengths.get(ident, 0.0) >= need] or idents

    def network(self, airport: Airport) -> TaxiNetwork:
        if airport.ident not in self._networks:
            ends = [end for runway in airport.runways for end in (runway.end1, runway.end2)]
            self._networks[airport.ident] = use_airport_runway_names(parse_taxi(self.db.record_lines(airport)), ends)
        return self._networks[airport.ident]

    def filed_callsign(self, raw: SimState | None = None) -> str | None:
        """The callsign the flight goes by as written ('BAW123', 'N512SR'): the one the pilot gave in the app, else the
        plan's, when it has one that can be said. `raw`: the sim's state, from a caller that has it."""
        plan = self.flight.plan
        given = (self.last_raw if raw is None else raw).get("callsign") or ""
        for written in (given, plan.callsign if plan and plan.callsign else ""):
            filed = written.strip().upper()
            if say.filed_callsign(filed):
                return filed
        return None

    def _callsign(self, raw: SimState, intent: Intent | None = None) -> str:
        """The callsign given in the app or filed in the plan, an airline's flight number or not; with neither, the
        aircraft's registration. Those come first: they are what the pilot chose to fly under, and the registration
        is whatever the aircraft file in the sim carries."""
        filed = say.filed_callsign(self.filed_callsign(raw))
        if filed:
            return filed
        registration = raw.get("tail_number")
        if registration:
            return say.spoken_callsign(registration)
        return intent.callsign if intent and intent.callsign else "Station calling"

    @staticmethod
    def _wind(issue: Issue | None, variation: float, faa: bool) -> str:
        if issue is None:
            return ""
        weather = issue.weather
        if weather.wind_kt < 1:
            return "wind calm"
        direction = round(((weather.wind_dir_true + variation) % 360) / 10) * 10 or 360
        spoken = say.digits(f"{direction:03d}")
        knots = say.digits(round(weather.wind_kt))
        gust = weather.gust_kt if weather.gust_kt and weather.gust_kt >= weather.wind_kt + 5 else None
        if faa:
            return f"wind {spoken} at {knots}" + (f" gust {say.digits(round(gust))}" if gust else "")
        return f"wind {spoken} degrees {knots}" + (f" gusting {say.digits(round(gust))}" if gust else "") + " knots"

    @staticmethod
    def _pressure(issue: Issue | None, faa: bool) -> tuple[str, float | None]:
        if issue is None:
            return "", None
        if faa:
            inches = round(issue.weather.qnh_hpa * 0.02953, 2)
            return f"altimeter {say.digits(f'{round(inches * 100):04d}')}", inches
        return say.qnh(issue.weather.qnh_hpa), float(int(issue.weather.qnh_hpa))

    def _spoken_destination(self, said: str | None) -> str | None:
        """A destination as the controller says it in a clearance. An airport's code is said as its name; anything
        else must read as a place's name (letters, at most three words), because it is spoken as it was heard:
        what the language model returned is never put into a clearance as it is. None: ask for it again."""
        said = " ".join((said or "").split())
        known = self.db.airport(said.upper()) if 3 <= len(said) <= 8 and said.isalnum() else None
        if known is not None:
            return known.spoken_name
        if re.fullmatch(r"[A-Za-z][A-Za-z'-]*(?: [A-Za-z][A-Za-z'-]*){0,2}", said) and len(said) <= 32:
            return said
        return None

    def _destination_airport(self, said: str | None) -> Airport | None:
        """The airport a destination said with no plan stands for: its code, or a name only one place has."""
        said = " ".join((said or "").split())
        if 3 <= len(said) <= 8 and said.isalnum():  # X-Plane's own for a field with no code: "XK003M"
            known = self.db.airport(said.upper())
            if known is not None:
                return known
        return self.db.named(said) if said else None

    def _plan_from_clearance(self, origin: str | None, destination: str) -> None:
        from .flightplan import FlightPlan

        self.flight.plan = FlightPlan(origin=origin, destination=destination, source="clearance")
        self.flight.route_points = None
        prefer_airports([origin, destination])
        self.share_plan_runways()

    def requested_runway(self, airport: Airport, issue: Issue | None = None, weather: Weather | None = None) -> str | None:
        """The runway the pilot asked for at this airport and was granted, for what the flight is doing now:
        departing (never landed or airborne yet) or arriving. With the weather, it is checked against the wind
        again and forgotten when the wind no longer allows it."""
        asked = self.flight.requested_runway
        purpose = "arrival" if self.flight.has_been_airborne else "departure"
        if not asked or asked[0] != airport.ident or asked[2] != purpose:
            return None
        weather = issue.weather if issue else weather
        if weather is not None and answers.acceptable_runway(
            airport, asked[1], weather, self.last_raw, self._airline() is not None
        ):
            self.flight.requested_runway = None  # the wind has changed: back to the runway in use
            return None
        return asked[1]

    def _departure_runway(self, airport: Airport, issue: Issue | None, raw: SimState) -> str | None:
        """The runway the pilot asked for, else the one the aircraft already stands lined up on, else the plan's when
        it is in use, else the departure runway whose threshold is nearest the aircraft, of those long enough for it."""
        if self.requested_runway(airport, issue):
            return self.requested_runway(airport, issue)
        standing = self._standing_on(airport, raw)
        if standing:
            return standing  # started lined up on a runway: that is the one it leaves from
        if self._taxiing_out(airport) and self.flight.runway:
            return self.flight.runway  # given its clearance after its taxi: not another runway
        return self._runway_for_departure(airport, issue, raw)

    def _runway_for_departure(self, airport: Airport, issue: Issue | None, raw: SimState) -> str | None:
        """The plan's runway when it is in use, else the nearest of those in use that is long enough."""
        # Runways no taxiway reaches (a grass strip beside the main runway, a closed one) are already left out.
        active = self.active_runways(airport, issue)
        planned = self._planned_runway(airport, "departure")
        # The plan's runway, when it is one of those departing: with a real ATIS, not one that only lands.
        if planned in (split_runways(active)[1] if isinstance(active, RunwaysInUse) else active):
            return planned
        departing, filed = split_runways(active)[1], self._sid_runways(airport)
        active = self._long_enough(airport, [ident for ident in departing if ident in filed] or departing, raw)
        if not active:
            return None
        if "lat" not in raw:
            return active[0]
        return min(active, key=lambda ident: distance_nm(raw["lat"], raw["lon"], *self._threshold(airport, ident)))

    @staticmethod
    def _threshold(airport: Airport, ident: str) -> tuple[float, float]:
        for runway in airport.runways:
            if ident == runway.end1:
                return runway.lat1, runway.lon1
            if ident == runway.end2:
                return runway.lat2, runway.lon2
        return airport.lat, airport.lon

    def _handoff(
        self, airport: Airport, kind: str, raw: SimState | None = None, to_aircraft: bool = False
    ) -> tuple[str, str, str] | None:
        """(spoken callsign, spoken frequency, 'nnn.nnn') of the airport's station of this kind. With the
        aircraft's position, the sector that works its side of the airport. With the position or `to_aircraft`,
        the flight is being sent there: on that frequency it is this station that answers."""
        bearing_from = None
        if raw and "lat" in raw:
            true = raw.get("heading_true")
            variation = (raw.get("heading_mag") or 0.0) - true if true is not None else 0.0
            bearing_from = (bearing(airport.lat, airport.lon, raw["lat"], raw["lon"]) + variation) % 360
        station = self.db.station_of(airport, kind, bearing_from)
        if not station:
            return None
        if raw is not None or to_aircraft:
            # Said to an aircraft: on that frequency it is this station that answers, even where a centre,
            # another airport or another of this airport's controllers shares it.
            expect_station(station.khz, station.key)
        return station.callsign, say.frequency(station.khz), f"{station.khz / 1000:.3f}"

    def _greeting(self, station: AnyStation) -> str:
        """The station names itself on the pilot's first call only."""
        key = station.key
        if key in self.flight.contacted:
            return ""
        self.flight.contacted.add(key)
        return f"{station.callsign}, "

    @staticmethod
    def _route_words(route: Route | None) -> str:
        return f" via {say.join([say.taxiway(name) for name in route.taxiways])}" if route and route.taxiways else ""

    @staticmethod
    def _crossings(route: Any) -> str:
        if not route or not route.crossings:
            return ""
        return "".join(f", cross runway {say.runway(name.split('/')[0])}" for name in route.crossings)

    # ---- readbacks ----------------------------------------------------------

    @staticmethod
    def _readback_heard(expect: dict, intent: Intent) -> set[str]:
        """The expected items the pilot said something for, right or wrong."""
        said = {
            "runway": intent.runway,
            "squawk": intent.squawk,
            "frequency": intent.frequency,
            "qnh": intent.qnh,
            "altitude": intent.altitude,
            "heading": intent.heading,
            "speed": intent.speed,
            "hold_short": intent.runway,
            "crossing": intent.runway,
        }
        return {key for key in expect if said.get(key) is not None}

    @staticmethod
    def _readback_errors(expect: dict, intent: Intent, own_runway: str | None = None) -> list[str]:
        """Items the pilot read back wrongly. What was left out is handled separately (see _check_readback)."""
        errors = []
        if "runway" in expect and intent.runway and intent.runway != expect["runway"]:
            errors.append("runway")
        for key in ("hold_short", "crossing"):
            # 'Hold short runway 27L' on the way to 27R: either of those runways is a correct thing to say back.
            if (
                key in expect
                and intent.runway
                and end_key(intent.runway) not in map(end_key, (*expect[key].split("/"), own_runway or ""))
            ):
                errors.append("runway")
        if "squawk" in expect and intent.squawk and intent.squawk != expect["squawk"]:
            errors.append("squawk")
        if "frequency" in expect and intent.frequency and abs(float(intent.frequency) - float(expect["frequency"])) > 0.006:
            errors.append("frequency")
        if "qnh" in expect and intent.qnh and abs(intent.qnh - expect["qnh"]) > (0.011 if expect["qnh"] < 100 else 0.5):
            errors.append("qnh")
        if "altitude" in expect and intent.altitude is not None and abs(intent.altitude - expect["altitude"]) > 50:
            errors.append("altitude")
        # Heading zero is north, not a missing value.
        if "heading" in expect and intent.heading is not None and abs((intent.heading - expect["heading"] + 180) % 360 - 180) > 2:
            errors.append("heading")
        if "speed" in expect and intent.speed is not None and abs(intent.speed - expect["speed"]) > SPEED_READBACK_KT:
            errors.append("speed")
        return errors

    @staticmethod
    def instruction_body(text: str, station_callsign: str) -> str:
        """An instruction without the callsign, the station's self-introduction and 'identified'."""
        body = text.split(", ", 1)[1] if ", " in text else text
        for lead in (f"{station_callsign}, ", "identified, ", "radar contact, "):
            if body.startswith(lead):
                body = body[len(lead) :]
        return body

    @staticmethod
    def _readback_intent(expect: dict) -> dict:
        """A complete, correct readback of these items, as the 'Read back' button and the copilot send it."""
        intent = {"intent": "readback", **expect}
        for key in ("hold_short", "crossing"):
            if key in expect:
                intent["runway"] = expect[key].split("/")[0]
        return intent

    def _check_readback(self, intent: Intent, callsign: str, station: AnyStation, raw: SimState) -> Reply | None:
        pending = self.flight.pending
        # A request that happens to carry a number (a level asked for, a runway named) is not a readback.
        if pending is None or intent.intent not in ("readback", "other"):
            return None
        if not self.waiting_on(station, raw):
            return None  # read back to someone else: the controller who gave the instruction has not heard it
        values = (intent.runway, intent.squawk, intent.frequency, intent.qnh, intent.altitude, intent.heading, intent.speed)
        if intent.intent != "readback" and all(value is None for value in values):
            return None
        errors = self._readback_errors(pending.expect, intent, self.flight.runway)
        if errors:
            body = self.instruction_body(pending.text, station.callsign)
            return Reply(
                f"{callsign}, negative, {body}", pending.expect, pending.on_correct, correction=True, event="readback_corrected"
            )
        if intent.intent != "readback":
            return None  # something else that happens to mention a correct value
        # "Roger" is not a readback. What was left out is asked for, once: after that the readback is
        # taken as given, because speech recognition does drop words and a loop helps nobody.
        heard = self._readback_heard(pending.expect, intent)
        missing = [key for key in pending.expect if key in CRITICAL and key not in heard]
        if missing and not pending.asked:
            pending.asked = True
            items = say.join([READBACK_WORDS[key] for key in missing])
            return Reply(
                f"{callsign}, read back {items}", pending.expect, pending.on_correct, correction=True, event="readback_incomplete"
            )
        self.flight.pending = None
        handed_on(self.flight, pending)
        return Reply(f"{callsign}, {pending.on_correct}") if pending.on_correct else Reply("", note=READBACK_CORRECT)

    # ---- main entry ---------------------------------------------------------

    def handle(
        self, intent: Intent, station: AnyStation, issue: Issue | None, raw: SimState, variation: float = 0.0
    ) -> Reply | None:
        """The answer to a pilot's call. An instruction decided and not heard yet is put aside while it is worked out,
        and stands again after it, unless the call brought another or changed what the first was about."""
        with self.lock:
            cut_off = self.flight.no_radio
            reply = self._answer(intent, station, issue, raw, variation)
            return emergency.heard_again(self, intent, reply, self._callsign(raw, intent)) if cut_off else reply

    def _answer(self, intent: Intent, station: AnyStation, issue: Issue | None, raw: SimState, variation: float) -> Reply | None:
        with self.lock:
            flight, unheard = self.flight, self._unheard
            if unheard is None or flight.unsaid is None:
                return self._handle(intent, station, issue, raw, variation)
            by, by_khz = flight.pending_key, flight.pending_khz
            unheard.take_back(flight)
            handed_to = flight.next_frequency
            reply = self._handle(intent, station, issue, raw, variation)
            # Called where the flight was handed to: who gave that hand-off has the flight no more, and says nothing further.
            made = handed_to if flight.next_frequency is None else None
            left = made is not None and self._on(made, station.khz) and by != station.key and not self._on(made, by_khz)
            if self.flight is not flight or left or not unheard.put_back(flight):
                self._unheard = None
            return reply

    @staticmethod
    def _on(mhz: str, khz: int | None) -> bool:
        return khz is not None and abs(float(mhz) * 1000 - khz) <= 6

    def heard_handoff(self) -> tuple[str | None, int]:
        """The frequency of the last hand-off, and how many there were: one decided and not said yet is not counted."""
        flight = self.flight
        if self.not_yet_said() and self._unheard is not None:
            heard = self._unheard.before["flight"]
            return heard["next_frequency"], heard["handoffs"]
        return flight.next_frequency, flight.handoffs

    def _handle(self, intent: Intent, station: AnyStation, issue: Issue | None, raw: SimState, variation: float) -> Reply | None:
        with self.lock:
            self._observe(raw)
            key = station.key
            callsign = self._callsign(raw, intent)
            intent = self._runway_as_written(intent, station)
            intent, instead = questions.confirmed(self, intent, station, callsign)
            if instead is not None:
                return self._said(instead, key)
            intent = self._meaning(intent, station, raw)
            self.flight.calls += 1
            if self.flight.away_from == key:
                self.flight.away_from = None  # back on frequency
            told = self.flight.next_frequency
            if told and self._on(told, station.khz):
                self.flight.next_frequency = None  # the hand-off is made: the pilot is calling that station
            answered = questions.answer(self, intent, station, issue, raw, variation, callsign, self._greeting_if(station))
            if answered is not None:
                self.flight.contacted.add(key)
                return self._said(answered, key)
            if intent.intent in ("affirm", "negative"):
                # Nothing was asked: "negative" to an instruction is "unable"; otherwise there is nothing to answer.
                waiting = self.flight.pending and self.flight.pending_key == key
                intent = replace(intent, intent="unable" if intent.intent == "negative" and waiting else "acknowledge")
            if intent.intent == "say_again":
                previous = self.flight.last_said.get(key)
                if previous:
                    pending = self.flight.pending  # to be read back only if it is these words that gave it
                    return Reply(previous, pending.expect if pending is not None and pending.text == previous else {})
                if station.airport is None or vfr.service(station) not in ("ctaf", "unicom"):
                    return Reply(f"{callsign}, {self._greeting(station)}no instructions for you")
            if intent.intent == "acknowledge":
                return Reply("", note=ACKNOWLEDGED)  # "thank you", "good day", "standby": nothing to answer
            if intent.intent in ("mayday", "pan_pan", "cancel_emergency"):
                hello = self._greeting(station)
                if intent.intent == "cancel_emergency":
                    return self._said(emergency.cancel(self, callsign, hello), key)
                return self._said(emergency.declare(self, intent, station, raw, variation, callsign, hello), key)
            if intent.intent in ("minimum_fuel", "report_details"):
                questions.settle(self, intent, station)
                hello = self._greeting(station)
                if intent.intent == "report_details":
                    return self._said(emergency.details(self, intent, raw, callsign, hello), key)
                return self._said(emergency.minimum_fuel(self, station, issue, raw, variation, callsign, hello), key)

            self._reached(station, raw)
            reply = self._check_readback(intent, callsign, station, raw)
            if reply is None:
                if intent.intent == "readback":
                    # An acknowledgement with nothing outstanding.
                    reply = Reply("", note=self._not_for(station, raw) or NOTHING_TO_READ_BACK)
                else:
                    contacted = set(self.flight.contacted)
                    reply = self._decide(intent, station, issue, raw, variation, callsign)
                    if reply is None:
                        # No rule for this call: the controller still says who can help, or what it can do.
                        self.flight.contacted = set(contacted)
                        reply = answers.way_out(self, intent, station, raw, callsign, self._greeting(station))
                    if reply is None:
                        self.flight.contacted = contacted  # the free-form fallback will do the greeting
            if reply is None:
                return None
            if reply.correction:
                return reply  # the original instruction stays pending and is what "say again" repeats
            questions.settle(self, intent, station)
            return self._said(reply, key)

    def confirm_request(self, intent: Intent, station: AnyStation, raw: SimState) -> Reply | None:
        """'Confirm you request descent to flight level two zero zero': asked when a call was understood only on a
        second reading (resolver.py). None when the call cannot be put as a question; the caller then answers
        as it would have without it."""
        with self.lock:
            intent = self._runway_as_written(intent, station)
            words = answers.confirm_words(self, intent, station, raw)
            if not words:
                return None
            callsign = self._callsign(raw, intent)
            reply = Reply(f"{callsign}, {self._greeting(station)}confirm {words}")
            said = {key: value for key, value in asdict(intent).items() if value is not None and value is not False}
            reply.asks = {"intent": {key: value for key, value in said.items() if value != ""}}
            return self._said(reply, station.key)

    def _runway_as_written(self, intent: Intent, station: AnyStation) -> Intent:
        """A runway the pilot said, written the way the airport writes it. The language model writes '04R' and '09';
        an airport in the United States calls them '4R' and '9'. Compared as they came, a correct readback of
        "runway four right" was refused and a request for it was not found."""
        if not intent.runway:
            return intent
        plan = self.flight.plan
        idents = [station.airport.ident] if station.airport else []
        idents += [ident for ident in (plan.destination, plan.origin) if ident] if plan else []
        if self.flight.arrival:
            idents.append(self.flight.arrival.airport)
        for ident in dict.fromkeys(idents):
            airport = self.db.airport(ident) if not (station.airport and station.airport.ident == ident) else station.airport
            for runway in airport.runways if airport else []:
                for end in (runway.end1, runway.end2):
                    if end_key(end) == end_key(intent.runway):
                        return replace(intent, runway=end) if end != intent.runway else intent
        return intent

    def _said(self, reply: Reply, key: str) -> Reply:
        """What the controller said is remembered: for a readback, for "say again", and as a question to answer."""
        if reply.expect:
            self._await_readback(reply, key)
        if reply.text:
            self.flight.last_said[key] = reply.text
            questions.record(self, key, reply)
        return reply

    def _greeting_if(self, station: AnyStation) -> str:
        """The station's name when this is the first call to it, without counting the call as made yet."""
        return "" if station.key in self.flight.contacted else f"{station.callsign}, "

    def _meaning(self, intent: Intent, station: AnyStation, raw: SimState) -> Intent:
        """Calls that mean another call where the aircraft is: 'request delay' in the air is a hold,
        'request return' in the air a diversion back, a check-in on the ground a first call."""
        name, airborne = intent.intent, not bool(raw.get("on_ground", True))
        if name == "say_again" and intent.item:
            return replace(intent, intent="request_information")
        if name == "acknowledge" and self.flight.pending:
            return replace(intent, intent="readback")  # "wilco" to an instruction: it is still to be read back
        if name == "check_in" and not airborne:
            return replace(intent, intent="initial_call")
        if name == "request_delay" and airborne:
            return replace(intent, intent="request_hold")
        if name == "request_return" and airborne:
            if station.airport and station.airport.ident == self.flight.origin_ident and station.kind not in ifr.RADAR_KINDS:
                return replace(intent, intent="inbound")  # the tower of the airport the flight left: back to land
            # Anywhere else it is a diversion back to where the flight came from: radar's to give.
            return replace(intent, intent="request_diversion", destination=self.flight.origin_ident)
        if name == "request_return" and vfr.service(station) == "afis":
            return replace(intent, intent="runway_vacated")  # to parking at the pilot's discretion
        return intent

    def _common(
        self, intent: Intent, station: AnyStation, issue: Issue | None, raw: SimState, variation: float, callsign: str
    ) -> Reply | None:
        """Calls every controller answers alike: a radio check, a question, 'unable', a runway, 'not ready yet'."""
        name, on_ground = intent.intent, bool(raw.get("on_ground", True))
        faa = answers.faa_for(station)
        if name not in ("radio_check", "request_information", "unable", "request_runway", "request_delay", "report_leaving",
                        "request_return"):  # fmt: skip
            return None
        informing = vfr.service(station) if station.airport else None
        if informing == "afis" and name not in ("radio_check", "request_information", "request_runway"):
            return None  # an information service gives no instructions: its own rules, or a plain "roger"
        if informing == "afis" and name == "request_runway" and not is_centre(station):
            return answers.afis_runway(self, intent, station, issue, raw, variation, callsign, self._greeting(station))
        if name in ("request_delay", "report_leaving", "request_return") and not on_ground:
            return None
        if name == "request_return":
            kinds = {freq.kind for freq in station.airport.freqs} if station.airport else set()
            if is_centre(station) or station.kind != "ground" and (station.kind != "tower" or "ground" in kinds):
                return None  # another controller's: the way out sends the pilot there
            if self.flight.phase == Phase.PARKED and not self.flight.has_been_airborne:
                return Reply(f"{callsign}, {self._greeting(station)}roger")  # at the stand already
            if self.flight.phase not in (Phase.TAXI_OUT, Phase.TAXI_IN) or self.flight.has_been_airborne:
                return None  # cleared for takeoff (the tower's to cancel), or arrived: the way out answers
            self.flight.runway, self.flight.waiting_takeoff = None, False
            self.flight.backtrack = self.flight.backtracking = False
            self._parking_asked(intent, station.airport)
            return self._taxi_in(station, raw, callsign, f"{self._greeting(station)}roger, ", faa)
        hello = self._greeting(station)
        if name == "radio_check":
            return Reply(f"{callsign}, {hello}reading you five")
        if name == "request_information":
            return answers.information(self, intent, station, issue, raw, variation, callsign, hello)
        if name == "unable":
            return answers.unable(self, station, raw, callsign, hello, faa, intent)
        if name == "request_runway":
            return answers.runway_request(self, intent, station, issue, raw, callsign, hello, faa)
        if name == "request_delay":
            return answers.delay(self, station, raw, callsign, hello, faa)
        return answers.leave_frequency(self, station, raw, callsign, hello, faa)

    def on_runway(self, airport: Airport, raw: SimState) -> bool:
        """Whether the aircraft is on one of the airport's runways (within its length, near the centreline)."""
        if "lat" not in raw:
            return False
        for runway in airport.runways:
            heading = runway.ends()[0][1]
            position = locate(raw["lat"], raw["lon"], (runway.lat2, runway.lon2), heading)
            along = -RUNWAY_END_NM < position.along_nm < runway.length_m / 1852 + RUNWAY_END_NM
            if along and position.cross_nm < ON_RUNWAY_NM:
                return True
        return False

    def _gives_clearance(self, station: AnyStation, kinds: set[str], raw: SimState) -> bool:
        """Delivery gives clearances; without one, ground does; without either, tower. A flight that
        starts on the runway (as X-Plane likes to place them) gets it from tower rather than being
        sent back to delivery."""
        if is_centre(station):
            return False
        if station.kind == "delivery":
            return True
        if station.kind == "ground":
            return "delivery" not in kinds
        if station.kind == "tower":
            return not kinds & {"delivery", "ground"} or self.on_runway(station.airport, raw)
        return False

    def _uncleared(self, airport: Airport) -> bool:
        """Filed from this airport, and given no clearance yet, not even a V F R one. Not a pilot who said V F R."""
        flight, plan = self.flight, self.flight.plan
        if flight.said_rules == "VFR":
            return False
        if flight.rules is not None or plan is None or not plan.destination or plan.destination.upper() == airport.ident:
            return False
        return (plan.origin or airport.ident).upper() == airport.ident  # a plan typed in may have no origin

    def _taxiing_out(self, airport: Airport) -> bool:
        return self.flight.phase == Phase.TAXI_OUT and self.flight.taxi_airport == airport.ident

    def _at_stand(self, airport: Airport, raw: SimState) -> bool:
        """On the stand where it was first seen parked, whatever it has been given since. A small field may have a stand
        beside the runway: lined up from there, or with its taxi done there, a flight is at the runway."""
        flight = self.flight
        if (
            flight.phase not in (Phase.PARKED, Phase.TAXI_OUT)
            or flight.has_been_airborne
            or flight.origin is None
            or "lat" not in raw
        ):
            return False
        stand = nearest_parking(self.network(airport), raw["lat"], raw["lon"])
        near = lambda lat, lon: distance_nm(raw["lat"], raw["lon"], lat, lon) < ON_STAND_NM  # noqa: E731
        if stand is None or not near(stand.lat, stand.lon) or not near(*flight.origin):
            return False
        return not (self.on_runway(airport, raw) or self._standing_on(airport, raw) or self._taxied(airport, raw))

    def _taxied(self, airport: Airport, raw: SimState) -> bool:
        """Whether the taxi given has brought it to its runway: it holds short of it, or of where the way goes onto it."""
        goal, route = self.flight.taxi_goal, self.flight.taxi_route
        if goal is None or goal[0] != "runway":
            return False
        beside = self._offset_nm(airport, goal[1], raw)
        if beside is not None and beside <= HOLDING_SHORT_NM:
            return True
        end = route.points[-1] if route and route.points else self._threshold(airport, goal[1])
        return distance_nm(raw["lat"], raw["lon"], end[0], end[1]) <= HOLDING_SHORT_NM

    def waiting_on(self, station: AnyStation, raw: SimState) -> bool:
        """Whether the controller on frequency is the one waiting for a readback: the station that gave the
        instruction, or whoever answers on the frequency it was given on (where a centre and an airport share
        one, which of them answers can change while the pilot has not touched the radio)."""
        flight = self.flight
        if flight.pending is None or flight.pending is flight.unsaid or flight.pending is flight.linked:
            return False  # nothing given, not heard yet, or sent by datalink: there is nothing to read back
        return self.given_here(station, raw)

    def given_here(self, station: AnyStation, raw: SimState) -> bool:
        """Whether the last instruction, heard or not, is this station's, or was given on the frequency tuned now."""
        from .xpbridge import tuned_khz

        flight = self.flight
        if flight.pending_key == station.key:
            return True
        khz = tuned_khz(raw)
        return flight.pending_khz is not None and khz is not None and abs(khz - flight.pending_khz) <= 5

    def _reached(self, station: AnyStation, raw: SimState) -> None:
        """A call on the frequency the flight was handed to completes the hand-off: there is no frequency left
        to follow, and a hand-off not yet read back to the controller who gave it has been obeyed instead."""
        flight, khz = self.flight, getattr(station, "khz", None)
        if khz is None:
            return
        if flight.next_frequency and abs(float(flight.next_frequency) * 1000 - khz) <= 5:
            flight.next_frequency = None
        handed = flight.pending.expect.get("frequency") if flight.pending else None
        if handed and not self.waiting_on(station, raw) and abs(float(handed) * 1000 - khz) <= 5:
            flight.pending = None

    def _not_for(self, station: AnyStation, raw: SimState) -> str:
        """Why a readback got no answer: the instruction it reads back was another controller's."""
        if self.flight.pending is None or self.flight.pending is self.flight.linked or self.waiting_on(station, raw):
            return ""
        return f"That readback was not for {station.callsign}: read it back to the controller who gave the instruction."

    def _await_readback(self, reply: Reply, key: str) -> None:
        flight = self.flight
        if "frequency" in reply.expect:
            flight.next_frequency = reply.expect["frequency"]  # offered in the app as a one-click tune
            flight.handoffs += 1
            told = re.search(r"contact ([^,]+)", reply.text)
            flight.next_contact = (key, told.group(1)) if told else None
        if "heading" in reply.expect:
            flight.heading_assigned = reply.expect["heading"]
        if "altitude" in reply.expect:
            feet = reply.expect["altitude"]
            flight.level_said = feet, f"flight level {say.digits(f'{round(feet / 100):03d}')}" in reply.text
        # Kept after the readback: "unable" said a moment later is about this instruction.
        flight.last_instruction[key] = (reply.text, dict(reply.expect), flight.calls)
        flight.pending, flight.pending_key, flight.pending_at, flight.reminded = reply, key, self.now(), False
        from .xpbridge import tuned_khz

        flight.pending_khz = tuned_khz(self.last_raw)

    def _decide(
        self, intent: Intent, station: AnyStation, issue: Issue | None, raw: SimState, variation: float, callsign: str
    ) -> Reply | None:
        self.flight.said_rules = intent.flight_rules or self.flight.said_rules
        redirected = self._wrong_airport(intent, station, raw, callsign)
        if redirected is not None:
            return redirected
        if station.airport is None or vfr.service(station) not in ("ctaf", "unicom"):
            common = self._common(intent, station, issue, raw, variation, callsign)
            if common is not None:
                return common
        if station.kind in ifr.RADAR_KINDS:
            if not bool(raw.get("on_ground", True)):
                return ifr.handle(self, intent, station, issue, raw, variation, callsign, self._greeting(station))
            released = notower.on_the_ground(self, intent, station, raw, callsign, self._greeting_if(station))
            if released is not None:
                self.flight.contacted.add(station.key)
                return released
        if is_centre(station):
            return None
        airport, flight = station.airport, self.flight
        faa = uses_faa_style(airport.ident)
        on_ground = bool(raw.get("on_ground", True))
        kinds = {freq.kind for freq in airport.freqs}
        informing = vfr.service(station)
        if informing in ("ctaf", "unicom"):
            return vfr.ctaf(self, intent, station, issue, raw, variation, callsign, informing)
        hello = self._greeting(station)
        if intent.intent == "cancel_ifr":
            return notower.cancel(self, station, issue, raw, callsign, hello)
        if intent.intent == "request_clearance" and not on_ground:
            return notower.pick_up(self, intent, station, raw, callsign, hello)
        if informing == "afis":
            if on_ground and not flight.has_been_airborne:
                flight.origin_ident = airport.ident
            return vfr.afis(self, intent, station, issue, raw, variation, callsign, hello)
        if on_ground and not flight.has_been_airborne:
            flight.origin_ident = airport.ident
        pressure, pressure_value = self._pressure(issue, faa)
        pressure_tail = f", {pressure}" if pressure else ""

        if intent.intent == "radio_check":
            return Reply(f"{callsign}, {hello}reading you five")
        if intent.intent == "request_weather":
            return ifr.weather_request(self, station, issue, raw, variation, callsign, hello)
        if intent.intent == "initial_call":
            return Reply(f"{callsign}, {hello}{'go ahead' if faa else 'pass your message'}")

        # Clearance: delivery, or the next station down when the airport has no delivery.
        gives_clearance = self._gives_clearance(station, kinds, raw)
        if on_ground and station.kind in GROUND_SIDE and self._uncleared(airport):
            # The clearance comes first: given here, or "contact ... for clearance". Takeoff always waits for it. Push
            # and taxi wait only on the stand, when the controller called is not the one who gives it.
            early = intent.intent in ("request_pushback", "request_taxi") and not gives_clearance
            if intent.intent == "ready_for_departure" or (early and self._at_stand(airport, raw)):
                intent = replace(intent, intent="request_clearance", flight_rules="IFR")
        stopped = (raw.get("groundspeed_ms") or 0.0) < 1
        if intent.intent == "request_clearance" and on_ground and flight.has_been_airborne and stopped:
            # Landed, parked, and asking for a clearance: this is the next leg.
            self.reset()
            flight = self.flight
            flight.contacted.add(station.key)
            flight.origin_ident = airport.ident
        if intent.intent in ("request_circuits", "request_special_vfr") and on_ground:
            # Both are VFR departure clearances with something extra.
            if not gives_clearance and station.kind in ("ground", "tower"):
                target = self._handoff(airport, "delivery", to_aircraft=True) or self._handoff(
                    airport, "ground", to_aircraft=True
                )
                assert target is not None, "the tower or the ground gives it where the airport has nobody below them"
                return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]} for clearance", {"frequency": target[2]})
            if gives_clearance:
                flight.runway = self._departure_runway(airport, issue, raw)
                runway_part = f", departure runway {say.runway(flight.runway)}" if flight.runway else ""
                return vfr.departure(
                    self, intent, station, issue, raw, callsign, hello, faa, runway_part, pressure_tail,
                    "readback correct" + (", report ready for departure" if station.kind == "tower" else ""),
                )  # fmt: skip
        if intent.intent == "request_clearance" and on_ground:
            if station.kind in ("ground", "tower") and not gives_clearance:
                target = self._handoff(airport, "delivery", to_aircraft=True) or self._handoff(
                    airport, "ground", to_aircraft=True
                )
                assert target is not None, "the tower or the ground gives it where the airport has nobody below them"
                return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]} for clearance", {"frequency": target[2]})
            if not gives_clearance:
                return None
            runway = self._departure_runway(airport, issue, raw)
            runway_part = f", departure runway {say.runway(runway)}" if runway else ""
            atis_part = f", information {say.letter(issue.letter)} is current" if issue and intent.atis != issue.letter else ""
            has_plan = bool(flight.plan and flight.plan.destination)
            visual = intent.flight_rules == "VFR" or (intent.flight_rules is None and not intent.destination and not has_plan)
            flight.runway = runway
            next_station = self._handoff(airport, "ground", to_aircraft=True) if station.kind == "delivery" else None
            # Started on the runway, or given its taxi already: the next call is the tower's.
            taxied = self._standing_on(airport, raw) is not None or self._taxiing_out(airport)
            tower = self._handoff(airport, "tower", to_aircraft=True) if taxied and station.kind != "tower" else None
            handing = tower or next_station
            on_correct = "readback correct" + (
                f", contact {tower[0]} {tower[1]} when ready for departure"
                if tower
                else f", contact {next_station[0]} {next_station[1]} when ready for push and start"
                if next_station
                else ", report ready for departure"
                if station.kind == "tower"
                else ""
            )
            if visual:
                return _then(
                    vfr.departure(
                        self, intent, station, issue, raw, callsign, hello, faa, runway_part, f"{pressure_tail}{atis_part}",
                        on_correct,
                    ),
                    handing,
                )  # fmt: skip
            if has_plan:
                return _then(ifr.clearance(self, airport, issue, raw, callsign, hello, faa, atis_part, on_correct), handing)
            asked = self._spoken_destination(intent.destination)
            if not asked and not flight.destination:
                return Reply(f"{callsign}, {hello}say destination")
            going = self._destination_airport(intent.destination or flight.destination)
            if going is not None and going.ident != airport.ident:
                # No plan was loaded, but the destination is an airport: the plan is the two airports and no route,
                # so that the flight is cleared, climbed and brought down to it as one with a plan filed is.
                self._plan_from_clearance(airport.ident, going.ident)
                return _then(ifr.clearance(self, airport, issue, raw, callsign, hello, faa, atis_part, on_correct), handing)
            flight.rules, flight.destination = "IFR", asked or flight.destination
            flight.squawk = flight.squawk if flight.squawk and flight.squawk not in ("1200", "7000") else _squawk(self._rng)
            flight.cleared_ft = ifr.standard_initial_ft(airport, faa)
            climb = ifr.climb_words(self, flight.cleared_ft, airport.ident, faa)
            text = (
                f"{callsign}, {hello}cleared to {flight.destination} as filed{runway_part}, {climb}, "
                f"squawk {say.digits(flight.squawk)}{atis_part}"
            )
            return _then(Reply(text, {"squawk": flight.squawk, "altitude": flight.cleared_ft}, on_correct), handing)

        if station.kind == "delivery":
            if intent.intent in ("request_pushback", "request_taxi", "ready_for_departure"):
                target = self._handoff(airport, "ground", to_aircraft=True) or self._handoff(airport, "tower", to_aircraft=True)
                if target:
                    return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]}", {"frequency": target[2]})
            return None

        if on_ground and station.kind in ("ground", "tower"):
            if intent.intent == "request_crossing" and (flight.crossings or self._given_not_crossed(airport, raw)):
                return self._crossing(station, raw, callsign, hello, faa, asked=True)
            if intent.intent == "request_progressive":
                return self._progressive(station, raw, callsign, hello, faa)
        if station.kind == "ground":
            return self._ground(intent, station, issue, raw, callsign, hello, faa, pressure_tail, on_ground)
        if station.kind == "tower":
            return self._tower(intent, station, issue, raw, variation, callsign, hello, faa, pressure_tail, on_ground, kinds)
        return None

    # ---- ground -------------------------------------------------------------

    def _taxi_out(
        self,
        station: AirportStation,
        issue: Issue | None,
        raw: SimState,
        callsign: str,
        hello: str,
        faa: bool,
        pressure_tail: str,
    ) -> Reply | None:
        airport, flight = station.airport, self.flight
        better = self._better_runway(airport, issue, raw)
        runway = better or flight.runway or self._departure_runway(airport, issue, raw)
        if not runway:
            return None
        hello = f"{hello}runway change, " if better else hello
        flight.runway, flight.phase, flight.waiting_takeoff = runway, Phase.TAXI_OUT, False
        route = None
        if "lat" in raw:
            category = aircraft_category(raw.get("aircraft_type"), self._airline() is not None)
            route = route_to_runway(
                self.network(airport), raw["lat"], raw["lon"], runway, self._threshold(airport, runway), category
            )
            self._airport_names(airport, route, exclude=runway, start=(raw["lat"], raw["lon"]))
        via = self._route_words(route)
        crossings = list(route.crossings) if route else []
        over = None
        off = self._offset_nm(airport, crossings[0], raw) if crossings else None
        if off is not None and off < ON_RUNWAY_NM:
            over = crossings.pop(0)  # on that runway now, sent to another one: there is nothing to hold short of
        flight.taxi_goal, flight.crossings, flight.crossing_given = ("runway", runway), crossings, None
        flight.crossing_held = None
        flight.taxi_route, flight.taxi_airport = route, airport.ident
        flight.backtrack, flight.backtracking = bool(route and route.backtrack), False
        limit = (f", cross runway {say.runway(over.split('/')[0])}" if over else "") + self._limit()
        if flight.backtrack:
            limit = f"{limit}, expect {'back-taxi' if faa else 'backtrack'}"  # the tower clears it at the runway
        # From an intersection, the pilot is told so and how much runway is left: they may refuse it.
        if route and route.available_m and route.taxiways:
            entry = say.taxiway(route.taxiways[-1])
            left = f"{round(route.available_m / 0.3048, -2):,.0f} feet" if faa else f"{round(route.available_m, -1):,.0f} metres"
            limit = f", intersection departure at {entry}, {left} available{limit}"
        if faa:
            text = f"{callsign}, {hello}runway {say.runway(runway)}, taxi{via}{limit}{pressure_tail}"
        else:
            text = f"{callsign}, {hello}taxi to holding point runway {say.runway(runway)}{via}{limit}{pressure_tail}"
        recleared, expect = ifr.reclear(self, airport, runway, faa)
        # With a runway to hold short of, two runways are said: the readback is not checked against one of them.
        given = {"hold_short": flight.crossings[0]} if flight.crossings else {"runway": runway}
        return Reply(f"{text}{recleared}", {**given, **expect})

    def _better_runway(self, airport: Airport, issue: Issue | None, raw: SimState) -> str | None:
        """The runway to change to, when the wind has turned against the one given for departure: never out with more
        behind than a runway may be given with while another has less. None where the one given stands; where the
        flight began on that runway, lined up; or where the real airport is using it all the same."""
        flight = self.flight
        ends = {end: course for runway in airport.runways for end, course in runway.ends()}
        if issue is None or flight.has_been_airborne or flight.runway not in ends:
            return None
        behind = lambda end: wind_on_runway(ends[end], issue.weather.wind_dir_true, issue.weather.wind_kt)[0]  # noqa: E731
        if issue.weather.wind_kt < 1 or behind(flight.runway) <= RUNWAY_TAILWIND_KT:
            return None
        began_here = self._standing_on(airport, raw) and not flight.taxi_goal
        if flight.runway in really_in_use(airport.ident) or began_here:
            return None
        given = flight.runway
        found = self.requested_runway(airport, issue) or self._runway_for_departure(airport, issue, raw)
        return found if found in ends and found != given and behind(found) < behind(given) else None

    def _still_to_cross(self, airport: Airport, runway: str, raw: SimState) -> bool:
        """Whether a runway not cleared to be crossed still lies between the aircraft and its departure runway. One passed
        some other way than the route given is no longer to be crossed."""
        flight = self.flight
        if not flight.crossings or "lat" not in raw or self._standing_on(airport, raw):
            return False
        category = aircraft_category(raw.get("aircraft_type"), self._airline() is not None)
        route = route_to_runway(self.network(airport), raw["lat"], raw["lon"], runway, self._threshold(airport, runway), category)
        self._airport_names(airport, route, exclude=runway, start=(raw["lat"], raw["lon"]))
        flight.crossings = [name for name in flight.crossings if route and name in route.crossings]
        return bool(flight.crossings)

    def _taxi_in(self, station: AirportStation, raw: SimState, callsign: str, hello: str, faa: bool) -> Reply:
        airport, flight = station.airport, self.flight
        flight.phase = Phase.TAXI_IN
        network = self.network(airport)
        stand, route = self._stand_asked_for(airport, network, raw) or (None, None)
        if stand is not None:
            self._airport_names(airport, route, start=(raw["lat"], raw["lon"]))
        elif "lat" in raw and network.usable:
            # Back to where the flight started if that was here, otherwise the nearest stand.
            home = flight.origin if flight.origin and distance_nm(*flight.origin, airport.lat, airport.lon) < 5 else None
            if home:
                stand = nearest_parking(network, *home)
            else:
                airline = self._airline()
                category = aircraft_category(raw.get("aircraft_type"), bool(airline))
                stand = flight.stand or assign_stand(network, category, airline, (raw["lat"], raw["lon"]), self._rng)
                stand = stand or nearest_parking(network, raw["lat"], raw["lon"])
            if stand:
                route = self._route_to_stand(network, raw, (stand.lat, stand.lon))
            if stand and route is None and not home:
                # No way there over the taxiways from where the aircraft left the runway: the nearest stand that
                # fits and that it can taxi to.
                category = aircraft_category(raw.get("aircraft_type"), self._airline() is not None)
                stand, route = self._reachable_stand(network, raw, stand, category) or (stand, None)
            self._airport_names(airport, route, start=(raw["lat"], raw["lon"]))
        flight.taxi_route, flight.taxi_airport = route, airport.ident
        destination = stands.spoken(stand.name, faa) if stand else "parking"
        flight.stand = stand
        flight.crossings, flight.crossing_given, flight.push_given = list(route.crossings) if route else [], None, False
        flight.crossing_held = None
        flight.taxi_goal = ("stand", stand.lat, stand.lon, destination) if stand else None
        limit = self._limit()
        return Reply(
            f"{callsign}, {hello}taxi to {destination}{self._route_words(route)}{limit}",
            {"hold_short": flight.crossings[0]} if flight.crossings else {},
        )

    def _parking_asked(self, intent: Intent, airport: Airport) -> None:
        """Remembers where the pilot asks to park: for this call, and for the next ones that do not say it again."""
        if intent.stand:
            self.flight.stand_asked = (airport.ident, intent.stand)

    def _stand_asked_for(self, airport: Airport, network: TaxiNetwork, raw: SimState) -> tuple[Parking, Route] | None:
        """(stand, route) for the nearest place like the one the pilot asked for, that a route reaches: one that takes
        this aircraft, if there is one. None where nothing was asked for, or the airport has nothing like it."""
        asked = self.flight.stand_asked
        if asked is None or asked[0] != airport.ident or "lat" not in raw or not network.usable:
            return None
        category = aircraft_category(raw.get("aircraft_type"), self._airline() is not None)
        found = stands.wanted(asked[1], network.parking)
        found.sort(key=lambda p: (category not in p.categories, distance_nm(raw["lat"], raw["lon"], p.lat, p.lon)))
        for stand in found[:REACHABLE_TRIES]:
            route = self._route_to_stand(network, raw, (stand.lat, stand.lon))
            if route is not None:
                return stand, route
        return None

    # ---- runway crossings and progressive taxi ------------------------------

    def _limit(self) -> str:
        """', hold short runway two seven left' while a runway on the route has not been cleared for crossing. The
        runway the flight departs from, where the route goes across it first, with the taxiway: "hold short runway zero
        niner at Bravo one" is not the holding point it taxis to."""
        crossings, route = self.flight.crossings, self.flight.taxi_route
        if not crossings:
            return ""
        limit = f", hold short runway {say.runway(self._to_cross(crossings[0]))}"
        index = route.crossing_index.get(crossings[0], 0) if route and self._departs_from(crossings[0]) else 0
        by = route.along[index - 1] if route and 0 < index <= len(route.along) else ""
        return f"{limit} at {say.taxiway(by)}" if by else limit

    def _departs_from(self, name: str) -> bool:
        """Whether the runway called this ("09/27") is the one the flight is taxiing to."""
        goal = self.flight.taxi_goal
        return goal is not None and goal[0] == "runway" and end_key(goal[1]) in map(end_key, name.split("/"))

    def _to_cross(self, name: str) -> str:
        """The end a runway to be crossed ("09/27") is called by: the one in use where the flight departs from it."""
        goal = self.flight.taxi_goal
        return goal[1] if goal is not None and self._departs_from(name) else name.split("/")[0]

    def _goal_words(self, faa: bool) -> str:
        goal = self.flight.taxi_goal
        if not goal:
            return ""
        if goal[0] == "runway":
            return f"runway {say.runway(goal[1])}" if faa else f"holding point runway {say.runway(goal[1])}"
        return goal[3]

    @staticmethod
    def _runway_named(airport: Airport, name: str) -> Runway | None:
        ends = {end_key(end) for end in name.split("/")}  # the network's '04R/22L' is the airport's '4R'
        return next((r for r in airport.runways if end_key(r.end1) in ends or end_key(r.end2) in ends), None)

    def _offset_nm(self, airport: Airport, name: str, raw: SimState, beyond_nm: float = 0.05) -> float | None:
        """Distance from the centreline of this runway, while abeam it (or no further than `beyond_nm` past an end);
        None when not beside it. To tell whether a point is on the runway, `RUNWAY_END_NM`: beyond its end there is
        at most a blast pad, which is not runway."""
        runway = self._runway_named(airport, name)
        if not runway or "lat" not in raw:
            return None
        position = locate(raw["lat"], raw["lon"], (runway.lat2, runway.lon2), runway.ends()[0][1])
        if not -beyond_nm < position.along_nm < runway.length_m / 1852 + beyond_nm:
            return None
        return position.cross_nm

    def _given_not_crossed(self, airport: Airport, raw: SimState) -> bool:
        """Whether the runway it was last cleared to cross is still between the aircraft and where it taxis to."""
        flight, goal = self.flight, self.flight.taxi_goal
        runway = self._runway_named(airport, flight.crossing_given) if flight.crossing_given else None
        if runway is None or goal is None or "lat" not in raw:
            return False
        if self._departs_from(flight.crossing_given or ""):
            route = self._route_from(airport, raw)  # its threshold is on neither side: the way there says
            return route is not None and flight.crossing_given in route.crossings
        to = self._threshold(airport, goal[1]) if goal[0] == "runway" else (goal[1], goal[2])
        end, course = (runway.lat2, runway.lon2), runway.ends()[0][1]
        return locate(raw["lat"], raw["lon"], end, course).side != locate(to[0], to[1], end, course).side

    def _crossing(
        self, station: AirportStation, raw: SimState, callsign: str, hello: str, faa: bool, asked: bool
    ) -> Reply | None:
        """Clearance to cross the next runway on the taxi route, unless traffic is using it."""
        flight, airport = self.flight, station.airport
        if not flight.crossings and flight.crossing_given:
            flight.crossings = [flight.crossing_given]  # asked again before it is crossed: looked at again, and said again
        if not flight.crossings:
            return None
        name = flight.crossings[0]
        runway = self._runway_named(airport, name)
        spoken = say.runway(self._to_cross(name))
        if self.traffic_enabled and runway:
            landing = any(
                self.fit.final(raw, airport, end, CROSSING_FINAL_NM, fitting.CROSSING) is not None
                for end in (runway.end1, runway.end2)
            )
            on_it = None if landing else self.fit.on_it(raw, airport, runway.end1, fitting.CROSSING)
            if landing or on_it is not None:
                if not asked and flight.crossing_held == name:
                    return None  # told already: the crossing follows when the runway is clear
                flight.crossing_held = name
                leaving = on_it is not None and traffic.departing(on_it, runway)
                why = "landing traffic" if landing else "departing traffic" if leaving else "traffic on the runway"
                return Reply(f"{callsign}, {hello}hold short runway {spoken}, {why}")
        flight.crossings.pop(0)
        flight.crossing_given, flight.crossing_refused, flight.crossing_held = name, None, None
        goal = self._goal_words(faa)
        tail = self._limit() or (f", continue to {goal}" if goal else "")
        expect = {"hold_short": flight.crossings[0]} if flight.crossings else {"crossing": name}
        return Reply(f"{callsign}, {hello}cross runway {spoken}{tail}", expect)

    def _crossing_watch(self, station: AirportStation, raw: SimState, callsign: str, faa: bool) -> Reply | None:
        """Unprompted: the crossing clearance for an aircraft stopped at the runway, what it waits for where traffic is
        using the runway, and a word to one that did not stop."""
        flight = self.flight
        offset = self._offset_nm(station.airport, flight.crossings[0], raw)
        if offset is None:
            return None
        spoken = say.runway(self._to_cross(flight.crossings[0]))
        if offset < ON_RUNWAY_NM:
            flight.crossings.pop(0)
            flight.pending = None
            return Reply(f"{callsign}, you were to hold short of runway {spoken}, expedite crossing", event="runway_incursion")
        refused = flight.crossing_refused == flight.crossings[0]
        speed = raw.get("groundspeed_ms")
        if offset < HOLDING_SHORT_NM and speed is not None and speed < 1.0 and flight.pending is None and not refused:
            return self._crossing(station, raw, callsign, "", faa, asked=False)
        return None

    def _airline(self) -> str | None:
        """The airline's ICAO code ('BAW' of BAW123) in the callsign given or filed, or None for a registration."""
        filed = self.filed_callsign() or ""
        return filed[:3] if say.airline_callsign(filed) else None

    def _airport_names(
        self, airport: Airport, route: Route | None, exclude: str | None = None, start: tuple[float, float] | None = None
    ) -> Route | None:
        """The runways a route crosses, named as the airport names them ('4R/22L', said "four right"), not as its
        taxi network may write them ('04R/22L'). `start` is where the aircraft is: a runway between it and where
        the route begins is crossed too, and the runway it is standing on is not."""
        if route is None:
            return None
        renamed = {}
        for name in route.crossings:
            runway = self._runway_named(airport, name)
            renamed[name] = f"{runway.end1}/{runway.end2}" if runway else name
        route.crossings = [renamed[name] for name in route.crossings]
        route.crossing_index = {renamed.get(name, name): index for name, index in route.crossing_index.items()}
        # A runway the scenery's taxi network does not tag as one is crossed all the same where the route goes over it.
        for runway in airport.runways:
            name = f"{runway.end1}/{runway.end2}"
            excluded = exclude is not None and end_key(exclude) in (end_key(runway.end1), end_key(runway.end2))
            if name not in route.crossing_index and not excluded:
                points = [start, *route.points] if start else route.points
                index = self._passes_over(runway, points)
                if index is not None:
                    route.crossing_index[name] = max(index - 1, 0) if start else index
            elif name not in route.crossing_index:
                # The runway it goes to: crossed where the way to its holding point begins on the other side.
                index = self._goes_across(runway, [start, *route.points] if start else route.points)
                if index is not None:
                    route.crossing_index[name] = max(index - 1, 0) if start else index
        route.crossings = sorted(route.crossing_index, key=route.crossing_index.__getitem__)
        return route

    @staticmethod
    def _passes_over(runway: Runway, points: list[tuple[float, float]]) -> int | None:
        """Where a route first goes onto or across a runway (not counting where it starts or ends), or None."""
        heading, length = runway.ends()[0][1], runway.length_m / 1852
        first = locate(*points[0], (runway.lat2, runway.lon2), heading) if points else None
        if first and -RUNWAY_END_NM < first.along_nm < length + RUNWAY_END_NM and first.cross_nm < ON_RUNWAY_NM:
            return None  # starting on it: leaving the runway is not crossing it
        before = None
        for index, (lat, lon) in enumerate(points[:-1]):
            position = locate(lat, lon, (runway.lat2, runway.lon2), heading)
            abeam = -RUNWAY_END_NM < position.along_nm < length + RUNWAY_END_NM
            if index > 0 and abeam and (position.cross_nm < ON_RUNWAY_NM or (before and before != position.side)):
                return index
            before = position.side if abeam else None
        return None

    @staticmethod
    def _goes_across(runway: Runway, points: list[tuple[float, float]]) -> int | None:
        """Where a route that ends on this runway first goes across it, from one side to the other, or None."""
        heading, length = runway.ends()[0][1], runway.length_m / 1852
        before: Position | None = None
        onto: int | None = None
        for index, (lat, lon) in enumerate(points[:-1]):
            here = locate(lat, lon, (runway.lat2, runway.lon2), heading)
            if here.cross_nm * 1852 <= ON_CENTRELINE_M:
                onto = index if onto is None else onto
                continue
            if before and before.side != here.side:
                share = before.cross_nm / (before.cross_nm + here.cross_nm)
                at = before.along_nm + share * (here.along_nm - before.along_nm)
                if -RUNWAY_END_NM < at < length + RUNWAY_END_NM:
                    return index if onto is None else onto
            before, onto = here, None
        return None

    def _reachable_stand(
        self, network: TaxiNetwork, raw: SimState, given: Parking, category: str
    ) -> tuple[Parking, Route] | None:
        """(stand, route) for the nearest stand of the same kind, that takes this aircraft, that a route reaches."""
        alike = [p for p in network.parking if p.name and p.kind == given.kind and category in p.categories]
        alike.sort(key=lambda p: distance_nm(raw["lat"], raw["lon"], p.lat, p.lon))
        for stand in alike[:REACHABLE_TRIES]:
            route = self._route_to_stand(network, raw, (stand.lat, stand.lon))
            if route is not None:
                return stand, route
        return None

    @staticmethod
    def _route_to_stand(network: TaxiNetwork, raw: SimState, stand: tuple[float, float]) -> Route | None:
        route = route_to_point(network, raw["lat"], raw["lon"], stand)
        if route:
            route.points.append(stand)  # the last few metres, off the taxiway, are shown on the map too
        return route

    def _route_from(self, airport: Airport, raw: SimState) -> Route | None:
        """The route to the flight's taxi goal from where the aircraft is now."""
        goal = self.flight.taxi_goal
        assert goal is not None, "asked for only while taxiing somewhere"
        network = self.network(airport)
        if goal[0] == "runway":
            category = aircraft_category(raw.get("aircraft_type"), self._airline() is not None)
            route = route_to_runway(network, raw["lat"], raw["lon"], goal[1], self._threshold(airport, goal[1]), category)
        else:
            route = self._route_to_stand(network, raw, (goal[1], goal[2]))
        return self._airport_names(airport, route, exclude=goal[1] if goal[0] == "runway" else None)

    def _progressive(self, station: AirportStation, raw: SimState, callsign: str, hello: str, faa: bool) -> Reply | None:
        """The next part of the taxi route, from where the aircraft is now."""
        flight, airport = self.flight, station.airport
        goal = flight.taxi_goal
        if not goal or "lat" not in raw:
            return None
        route = self._route_from(airport, raw)
        flight.taxi_route, flight.taxi_airport = route, airport.ident
        where = self._goal_words(faa)
        if not route or not route.taxiways:
            return Reply(f"{callsign}, {hello}continue straight ahead to {where}")
        text = f"continue on {say.taxiway(route.taxiways[0])}"
        if len(route.taxiways) > 1:
            turn = route.turns[0] if route.turns else ""
            text += f", then {f'turn {turn} onto' if turn else 'continue onto'} {say.taxiway(route.taxiways[1])}"
        else:
            text += f" to {where}"
        return Reply(f"{callsign}, {hello}{text}{self._limit()}")

    def _ground(
        self,
        intent: Intent,
        station: AirportStation,
        issue: Issue | None,
        raw: SimState,
        callsign: str,
        hello: str,
        faa: bool,
        pressure_tail: str,
        on_ground: bool,
    ) -> Reply | None:
        airport, flight = station.airport, self.flight
        if not on_ground:
            return None
        arrived = flight.has_been_airborne
        if intent.intent in ("request_pushback", "request_taxi") and not arrived and self._standing_on(airport, raw):
            # Lined up on the runway already: there is no push back or taxi to give.
            target = self._handoff(airport, "tower", to_aircraft=True)
            if target:
                return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]}", {"frequency": target[2]})
        if intent.intent == "request_pushback" and not arrived:
            return self._pushback(callsign, hello, faa, pressure_tail)
        if intent.intent == "request_taxi_back" and arrived:
            return circuits.taxi_back(self, station, issue, raw, callsign, hello, faa, pressure_tail)
        if intent.intent == "runway_vacated" or (intent.intent == "request_taxi" and arrived):
            self._parking_asked(intent, airport)
            return self._taxi_in(station, raw, callsign, hello, faa)
        if intent.intent in ("request_taxi", "request_taxi_back"):
            return self._taxi_out(station, issue, raw, callsign, hello, faa, pressure_tail)
        if intent.intent == "ready_for_departure":
            target = self._handoff(airport, "tower", to_aircraft=True)
            if target:
                return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]}", {"frequency": target[2]})
        return None

    def _backtrack(self, airport: Airport, runway: str, raw: SimState, callsign: str, hello: str, faa: bool) -> Reply:
        """Onto the runway where the taxiways reach it, and along it to the threshold: cleared only with nobody on
        final for long enough to do it, and the takeoff clearance once the aircraft has turned round (`tick`)."""
        flight = self.flight
        flight.runway = runway
        why = self._backtrack_blocked(airport, runway, raw)
        if why:
            flight.waiting_takeoff = True
            return Reply(f"{callsign}, {hello}hold short runway {say.runway(runway)}, {why}", {"runway": runway})
        flight.waiting_takeoff, flight.backtracking = False, True
        spoken = say.runway(runway)
        words = f"runway {spoken}, back-taxi, line up and wait" if faa else f"backtrack runway {spoken}, line up and wait"
        return Reply(f"{callsign}, {hello}{words}", {"runway": runway})

    def _exit_behind(self, airport: Airport, raw: SimState) -> str | None:
        """After landing, when no taxiway leaves the runway ahead of the aircraft: the name of the nearest one behind
        it ('' when it has none). None when there is a way off ahead, or nothing is known about the taxiways."""
        runway, network = self.flight.runway, self.network(airport)
        if not runway or "lat" not in raw or not network.usable:
            return None
        name = next((n for n in network.runway_nodes if end_key(runway) in map(end_key, n.split("/"))), None)
        course = next((heading for rw in airport.runways for ident, heading in rw.ends() if ident == runway), None)
        if name is None or course is None:
            return None
        threshold = self._threshold(airport, runway)
        here = locate(raw["lat"], raw["lon"], threshold, course).along_nm
        exits = {node: locate(*network.nodes[node], threshold, course).along_nm for node in network.runway_nodes[name]}
        exits = {node: along for node, along in exits.items() if node in network.taxi_nodes()}
        # `along` is measured out from the threshold as on final: past it, down the runway, it falls below zero.
        if not exits or any(along < here - EXIT_AHEAD_NM for along in exits.values()):
            return None
        last = min(exits, key=exits.__getitem__)  # the nearest behind
        return next((edge.name for edge in network.both_ways.get(last, []) if not edge.runway and edge.name), "")

    def _backtrack_blocked(self, airport: Airport, runway: str, raw: SimState) -> str:
        """Why a backtrack cannot be cleared now ('' when it can): it holds the runway for as long as it takes to
        taxi to the threshold, so traffic on final for either end is kept clear by that much more (at 15 knots on
        the ground against 140 in the air, ten miles of final for each mile of runway)."""
        if not self.traffic_enabled:
            return ""
        miles = distance_nm(raw["lat"], raw["lon"], *self._threshold(airport, runway)) if "lat" in raw else 0.0
        reach = max(BACKTRACK_BLOCKS_NM, traffic.FINAL_BLOCKS_NM + 10 * miles)
        for end in (runway, self._other_end(airport, runway)):
            final = self.fit.final(raw, airport, end, reach, fitting.DEPARTURE) if end else None
            if final is not None:
                return f"traffic on {traffic.mile_final(final)}"
        return "traffic on the runway" if self.fit.occupied(raw, airport, runway, fitting.DEPARTURE) else ""

    def _departure_blocked(self, airport: Airport, runway: str, raw: SimState) -> str:
        """Why an aircraft lined up cannot be cleared for takeoff now ('' when it can)."""
        if not self.traffic_enabled:
            return ""
        final = self.fit.final(raw, airport, runway, traffic.FINAL_BLOCKS_NM, fitting.DEPARTURE)
        if final is not None:
            return f"traffic on {traffic.mile_final(final)}"
        return "traffic on the runway" if self.fit.occupied(raw, airport, runway, fitting.DEPARTURE) else ""

    @staticmethod
    def _other_end(airport: Airport, runway: str) -> str | None:
        for rw in airport.runways:
            if runway in (rw.end1, rw.end2):
                return rw.end2 if runway == rw.end1 else rw.end1
        return None

    def _lined_up(self, airport: Airport, runway: str, raw: SimState, anywhere: bool = False) -> bool:
        """On the centreline of `runway`, pointing down it and stopped: at its threshold (a turn pad or a long
        aircraft may leave it a little way in), or with `anywhere`, wherever the pilot has chosen to line up."""
        if "lat" not in raw:
            return False
        course = next((heading for rw in airport.runways for ident, heading in rw.ends() if ident == runway), None)
        if course is None:
            return False
        position = locate(raw["lat"], raw["lon"], self._threshold(airport, runway), course)
        true = raw.get("heading_true")
        heading = true if true is not None else course
        on_it = position.along_nm < LINED_UP_NM if anywhere else abs(position.along_nm) < LINED_UP_NM
        return (
            on_it
            and position.cross_nm < ON_RUNWAY_NM
            and abs((heading - course + 180) % 360 - 180) < LINED_UP_DEG
            and (raw.get("groundspeed_ms") or 0.0) < 3.0
        )

    def _standing_on(self, airport: Airport, raw: SimState) -> str | None:
        """The runway a flight that has not flown yet stands lined up on, anywhere along it: where the sim puts an
        aircraft started on the runway instead of at a stand. None on a taxiway, at a holding point or on the apron."""
        if self.flight.has_been_airborne or "lat" not in raw or not bool(raw.get("on_ground", True)):
            return None
        if "heading_true" not in raw:
            return None  # which way it points is what tells one end of the runway from the other
        for runway in airport.runways:
            for ident, course in runway.ends():
                along = locate(raw["lat"], raw["lon"], self._threshold(airport, ident), course).along_nm
                if -along * 1852 <= runway.length_m and self._lined_up(airport, ident, raw, anywhere=True):
                    return ident
        return None

    def _pushback(self, callsign: str, hello: str, faa: bool, pressure_tail: str) -> Reply:
        self.flight.push_given = True
        approved = "push back and start approved" if not faa else "push back approved"
        return Reply(f"{callsign}, {hello}{approved}{pressure_tail}")

    # ---- tower --------------------------------------------------------------

    def _tower(
        self,
        intent: Intent,
        station: AirportStation,
        issue: Issue | None,
        raw: SimState,
        variation: float,
        callsign: str,
        hello: str,
        faa: bool,
        pressure_tail: str,
        on_ground: bool,
        kinds: set,
    ) -> Reply | None:
        airport, flight = station.airport, self.flight
        wind = self._wind(issue, variation, faa)
        wind_tail = f", {wind}" if wind else ""

        if on_ground:
            arrived = flight.has_been_airborne and flight.phase in (Phase.LANDED, Phase.TAXI_IN, Phase.LANDING_CLEARED)
            if intent.intent == "request_taxi_back" and "ground" not in kinds:
                if arrived:
                    return circuits.taxi_back(self, station, issue, raw, callsign, hello, faa, pressure_tail)
                return self._taxi_out(station, issue, raw, callsign, hello, faa, pressure_tail)
            if intent.intent in ("runway_vacated", "request_taxi_back") or (intent.intent == "request_taxi" and arrived):
                self._parking_asked(intent, airport)  # said to the tower, it still counts once ground is called
                target = self._handoff(airport, "ground", to_aircraft=True)
                if target:
                    return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]}", {"frequency": target[2]})
                return self._taxi_in(station, raw, callsign, hello, faa)
            if intent.intent in ("request_pushback", "request_taxi") and "ground" in kinds:
                target = self._handoff(airport, "ground", to_aircraft=True)
                assert target is not None, "the airport lists a ground controller"
                return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]}", {"frequency": target[2]})
            if intent.intent in ("request_pushback", "request_taxi") and not arrived and self._standing_on(airport, raw):
                return Reply(f"{callsign}, {hello}report ready for departure")  # on the runway already
            if intent.intent == "request_pushback" and not flight.has_been_airborne:
                # No ground controller: the tower works the apron too, and offers this call.
                return self._pushback(callsign, hello, faa, pressure_tail)
            if intent.intent == "request_taxi":
                return self._taxi_out(station, issue, raw, callsign, hello, faa, pressure_tail)
            if intent.intent == "ready_for_departure":
                parked = self._at_stand(airport, raw)
                if parked or (arrived and "lat" in raw and not self.on_runway(airport, raw)):
                    # Ready on the stand, or off the runway after landing: the taxi comes first.
                    target = self._handoff(airport, "ground", to_aircraft=True)
                    if target and flight.taxi_goal and not arrived:
                        return Reply(f"{callsign}, {hello}report ready at the holding point")  # its taxi is given already
                    if target:
                        return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]} for taxi", {"frequency": target[2]})
                    if arrived:
                        return circuits.taxi_back(self, station, issue, raw, callsign, hello, faa, pressure_tail)
                    return self._taxi_out(station, issue, raw, callsign, hello, faa, pressure_tail)
                runway = flight.runway or self._departure_runway(airport, issue, raw)
                if not runway:
                    return None
                on = self._standing_on(airport, raw)
                elsewhere = on is not None and self._runway_named(airport, on) is not self._runway_named(airport, runway)
                off = self._offset_nm(airport, runway, raw)
                if elsewhere and (not flight.taxi_goal or off is None or off > HOLDING_NM):
                    # On one runway and going from another: sent there, not cleared to go from here. Not after a taxi
                    # that has brought it to its runway: a holding point where two runways cross can lie on the other.
                    return self._taxi_out(station, issue, raw, callsign, f"{hello}runway change, ", faa, pressure_tail)
                if not flight.backtracking and self._better_runway(airport, issue, raw):
                    return self._taxi_out(station, issue, raw, callsign, hello, faa, pressure_tail)
                if self._still_to_cross(airport, runway, raw):
                    return self._crossing(station, raw, callsign, hello, faa, asked=True)
                if self._departs_from(flight.crossing_given or "") and self._given_not_crossed(airport, raw):
                    return Reply(f"{callsign}, {hello}report ready at the holding point")  # still on the far side of it
                if flight.backtracking:
                    if not self._lined_up(airport, runway, raw, anywhere=True):
                        return Reply(f"{callsign}, {hello}roger, report lined up")
                    # Lined up on the runway, where the pilot chose to: the takeoff clearance, when nothing is in the way.
                    why = self._departure_blocked(airport, runway, raw)
                    if why:
                        flight.waiting_takeoff = True
                        return Reply(f"{callsign}, {hello}hold position, {why}")
                elif flight.backtrack or (on is not None and on == self._other_end(airport, runway)):
                    # Lined up the wrong way round counts too: it is at the far end of the runway it is to go from.
                    near = distance_nm(raw["lat"], raw["lon"], *self._threshold(airport, runway)) * 1852 if "lat" in raw else 1e9
                    if near > FULL_LENGTH_M:
                        return self._backtrack(airport, runway, raw, callsign, hello, faa)
                    flight.backtrack = False  # at the threshold already, whatever the taxi network shows
                if self.traffic_enabled:
                    final = self.fit.final(raw, airport, runway, traffic.FINAL_BLOCKS_NM, fitting.DEPARTURE)
                    if final is not None or self.fit.occupied(raw, airport, runway, fitting.DEPARTURE):
                        flight.runway, flight.waiting_takeoff = runway, True
                        why = f"traffic on {traffic.mile_final(final)}" if final is not None else "traffic on the runway"
                        if self._standing_on(airport, raw) == runway:
                            return Reply(f"{callsign}, {hello}hold position, {why}")  # on it already
                        return Reply(f"{callsign}, {hello}hold short runway {say.runway(runway)}, {why}", {"runway": runway})
                flight.runway, flight.phase, flight.waiting_takeoff = runway, Phase.TAKEOFF_CLEARED, False
                flight.backtrack = flight.backtracking = False
                after = ", report downwind" if flight.circuits else ""
                return Reply(
                    f"{callsign}, {hello}runway {say.runway(runway)}, cleared for takeoff{wind_tail}{after}", {"runway": runway}
                )
            return None

        # Airborne.
        if intent.intent == "request_transit":
            return vfr.transit(self, intent, station, issue, raw, callsign, hello, faa)
        if intent.intent == "report_leaving":
            left = vfr.leaving(self, station, raw, callsign, faa, asked=True)
            if left:
                return left
            if flight.rules == "IFR" and airport.ident == flight.origin_ident and not flight.told_departure:
                # An instrument departure asking to change: the hand-off to departure that was coming anyway.
                target = ifr.after_takeoff(self, airport, raw)
                if target:
                    flight.told_departure, flight.handoffs_held_until = True, 0.0
                    return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]}", {"frequency": target[2]})
            return answers.leave_frequency(self, station, raw, callsign, hello, faa)
        says_where = intent.intent == "position_report" and not intent.position
        if (intent.intent == "check_in" or says_where) and flight.rules == "IFR" and not flight.emergency:
            sent_on = self._not_this_towers(station, raw, callsign, hello)
            if sent_on is not None:
                return sent_on
        runway = self._landing_runway(airport, issue, raw, intent)
        if not runway:
            return None
        spoken = say.runway(runway)
        if (
            flight.going_around
            and intent.intent in ("check_in", "inbound")
            and (flight.rules == "IFR" or flight.arrival)
            and self._handoff(airport, "approach")
            and not self._on_final(airport, raw)
        ):
            return ifr.go_around(self, station, callsign)  # still here, climbing away: approach has the next one
        flight.low_approach = flight.low_approach or intent.intent == "request_low_approach"
        if intent.intent == "request_special_vfr":
            if flight.transit == airport.ident:
                return vfr.transit(self, intent, station, issue, raw, callsign, hello, faa)
            return vfr.inbound(self, intent, station, issue, raw, callsign, hello, faa, runway, pressure_tail)
        in_circuit = circuits.handle(self, intent, station, issue, raw, callsign, hello, faa, runway, wind_tail)
        if in_circuit is not None:
            return in_circuit
        staying = flight.circuits and flight.rules != "IFR"  # every landing in the circuit, until the pilot says full stop
        wants = intent.touch_and_go or intent.intent == "request_touch_and_go"
        flight.touch_and_go = flight.touch_and_go or wants or staying
        if intent.intent == "going_around":
            flight.runway = runway
            if flight.rules == "IFR" or flight.arrival:
                return ifr.go_around(self, station, callsign)
            flight.go_around()
            return Reply(f"{callsign}, roger, rejoin the circuit runway {spoken}, report downwind", {"runway": runway})
        # A landing clearance stands until tower takes it back: whatever the pilot calls next, it is said again.
        # (Flying touch and goes, the flight stays "cleared" from one circuit to the next: there every call is new.)
        cleared = flight.phase == Phase.LANDING_CLEARED and flight.runway == runway and not flight.touch_and_go
        rules = intent.flight_rules or flight.rules
        # "With you", "final" or "request touch and go", from a visual flight still well out: it is told how to join, as
        # one that says "inbound" is, and not cleared to land from twelve miles.
        alone = not flight.arrival and (rules == "VFR" or (rules is None and vfr.visual(flight, raw)))
        says_final = intent.intent == "established" or (intent.intent == "position_report" and intent.position == "final")
        joining = (
            ((intent.intent == "check_in" or says_where) and (rules == "VFR" or alone))
            or (says_final and alone)
            or (intent.intent in ("request_touch_and_go", "request_low_approach") and rules != "IFR" and not flight.arrival)
        ) and ("lat" in raw and distance_nm(raw["lat"], raw["lon"], *self._threshold(airport, runway)) > JOINING_BEYOND_NM)
        calling_in = intent.intent == "inbound" or joining
        if calling_in and (intent.position != "final" or joining) and not flight.emergency and not cleared:
            if says_final and flight.runway == runway and self._on_final(airport, raw):  # told how to join, and doing it
                return Reply(f"{callsign}, {hello}continue approach runway {spoken}, report three mile final", {"runway": runway})
            flight.runway = runway
            if rules != "IFR":
                return vfr.inbound(self, intent, station, issue, raw, callsign, hello, faa, runway, pressure_tail)
            miles = distance_nm(raw["lat"], raw["lon"], *self._threshold(airport, runway)) if "lat" in raw else 0.0
            if miles > CONTINUE_BEYOND_NM:
                flight.continue_approach(runway)  # and the landing clearance follows unasked, as for any other call
                return Reply(f"{callsign}, {hello}continue approach runway {spoken}{pressure_tail}", {"runway": runway})
            # Nearer than that the call is answered as "final" is: cleared to land, or told what is in the way.
        if intent.intent == "position_report" and intent.position in ("downwind", "base"):
            apart = circuits.spaced(self, intent, station, raw, callsign, hello, faa, runway)
            if apart is not None:
                return apart
            flight.runway, flight.extended = runway, False
            ahead = self.fit.final(raw, airport, runway, traffic.FINAL_NM, fitting.INFO) if self.traffic_enabled else None
            if ahead is not None:
                follow = f"number two, follow the traffic on {traffic.mile_final(ahead)}"
                return Reply(f"{callsign}, {hello}{follow}, report final runway {spoken}", {"runway": runway})
            return Reply(f"{callsign}, {hello}number one, report final runway {spoken}", {"runway": runway})
        landing_calls = ("position_report", "inbound", "request_touch_and_go", "established", "check_in", "request_low_approach")
        if intent.intent in landing_calls:
            # An instrument arrival still well out is told to continue; the landing clearance follows.
            miles = distance_nm(raw["lat"], raw["lon"], *self._threshold(airport, runway)) if "lat" in raw else 0.0
            occupied = self.traffic_enabled and self.fit.occupied(raw, airport, runway, fitting.LANDING, miles)
            ahead = (
                self.fit.final(raw, airport, runway, max(miles - 0.5, 0.0), fitting.LANDING, miles)
                if self.traffic_enabled
                else None
            )
            instrument = flight.rules == "IFR" or flight.arrival or not vfr.visual(flight, raw)
            far = miles > CONTINUE_BEYOND_NM and instrument and not flight.touch_and_go
            behind = ahead if miles <= CLEAR_TO_LAND_NM and not far and self._anticipates(airport, miles, ahead) else None
            if behind is None and ((far and not flight.emergency and not cleared) or occupied or ahead is not None):
                flight.continue_approach(runway)
                number = "number two, " if ahead is not None else ""
                reason = ", traffic on the runway" if occupied else wind_tail
                return Reply(f"{callsign}, {hello}{number}continue approach runway {spoken}{reason}", {"runway": runway})
            flight.clear_to_land(runway, behind is not None)
            to_do = "cleared touch and go" if flight.touch_and_go else "cleared to land"
            follow = f"number two, follow the traffic on {traffic.mile_final(behind)}, " if behind is not None else ""
            if flight.low_approach:
                to_do, flight.low_approach, flight.phase = "cleared low approach", False, Phase.AIRBORNE
            services = ""
            if flight.emergency and not flight.services_told:
                flight.services_told, services = True, ", emergency services standing by"
            return Reply(f"{callsign}, {hello}{follow}runway {spoken}, {to_do}{wind_tail}{services}", {"runway": runway})
        return None

    def _not_this_towers(self, station: AirportStation, raw: SimState, callsign: str, hello: str) -> Reply | None:
        """An instrument flight on its way somewhere else that checks in with a tower instead of the controller it was
        sent to, or with the tower it took off from, is sent on: checking in is not asking to land there."""
        from .radio import who_answers

        flight, airport = self.flight, station.airport
        going = flight.plan.destination if flight.plan else None
        if going == airport.ident or (flight.arrival and flight.arrival.airport == airport.ident) or self._on_final(airport, raw):
            return None  # arriving here
        told = flight.next_contact
        if flight.next_frequency and told and not told[1].startswith(f"{station.callsign} "):
            # Still the one to call only where it can be reached: a hand-off the pilot never made is not forgotten.
            reached = who_answers(self.db, round(float(flight.next_frequency) * 1000), raw)
            # A hand-off to a ground controller (delivery's "contact ground") is left behind once the flight is flying.
            left_behind = reached is not None and reached.kind in ("delivery", "ground") and not raw.get("on_ground", True)
            if reached is not None and told[1].startswith(f"{reached.callsign} ") and not left_behind:
                return Reply(f"{callsign}, {hello}contact {told[1]}", {"frequency": flight.next_frequency})
        if airport.ident != flight.origin_ident or going is None or flight.arrival or flight.diverting:
            return None
        if not self._flying_out(airport, raw):
            return None
        target = ifr.after_takeoff(self, airport, raw)
        if target is None:
            return None
        flight.told_departure = True
        return Reply(f"{callsign}, {hello}contact {target[0]} {target[1]}", {"frequency": target[2]})

    def _on_final(self, airport: Airport, raw: SimState) -> bool:
        """On the extended centreline of one of the airport's runways or turning onto it, and not climbing away."""
        if "lat" not in raw or (raw.get("vs_fpm") or 0.0) > CLIMBING_FPM:
            return False
        true = raw.get("heading_true")
        for runway in airport.runways:
            for ident, course in runway.ends():
                off = abs(((true if true is not None else course) - course + 180) % 360 - 180)
                if off <= 90 and established(locate(raw["lat"], raw["lon"], self._threshold(airport, ident), course)):
                    return True
        return False

    @staticmethod
    def _flying_out(airport: Airport, raw: SimState) -> bool:
        """Climbing, or flying away from the airport: not coming back to it."""
        true = raw.get("heading_true")
        if "lat" not in raw or true is None or (raw.get("vs_fpm") or 0.0) > CLIMBING_FPM:
            return True
        back = bearing(raw["lat"], raw["lon"], airport.lat, airport.lon)
        return abs((true - back + 180) % 360 - 180) > 90

    def expected_by_atis(self, airport: Airport, landing: list[str], raw: SimState | None = None) -> str | None:
        """The runway the airport's real ATIS tells arrivals to expect, when it is one of those landing: "TURBOJET
        ARRIVALS EXP RY 1L" at Tampa, said to jets only. Not the nearest threshold, which sent a jet to 1R."""
        from .taxi import aircraft_category

        raw = raw if raw is not None else self.last_raw
        jet = aircraft_category(raw.get("aircraft_type"), self._airline() is not None) in ("jets", "heavy")
        told = real_expected(airport.ident, jet)
        return told if told in landing else None

    def _landing_runway(self, airport: Airport, issue: Issue | None, raw: SimState, intent: Intent) -> str | None:
        """The runway the pilot asked for; the one the approach brought the flight to; the one already given or named;
        the plan's when it is in use; else the landing runway whose threshold is nearest, of those long enough."""
        active = self.active_runways(airport, issue)
        if not active:
            return None
        if self.requested_runway(airport, issue):
            return self.requested_runway(airport, issue)
        arrival = self.flight.arrival
        if (
            arrival is not None
            and arrival.airport == airport.ident
            and ifr._tailwind_kt(airport, arrival.runway, issue) <= ifr.MAX_TAILWIND_KT
        ):
            # The runway approach brought the flight to, even one not in use: straight in to the other end with
            # little tailwind, where the runway in use has no approach. Not once the wind has turned against it.
            return arrival.runway
        if self.flight.runway in active:
            return self.flight.runway
        if intent.runway in active:
            return intent.runway
        planned = self._planned_runway(airport, "arrival")
        if planned in (split_runways(active)[0] if isinstance(active, RunwaysInUse) else active):
            return planned
        landing = self._long_enough(airport, split_runways(active)[0], raw)
        told = self.expected_by_atis(airport, landing, raw)
        if told:
            return told
        if "lat" not in raw:
            return landing[0]
        return min(landing, key=lambda ident: distance_nm(raw["lat"], raw["lon"], *self._threshold(airport, ident)))

    # ---- sim-driven state and unprompted calls ------------------------------

    def _radar(self, raw: SimState) -> None:
        """Put in the sim's state the altitude the controller's radar shows (`ifr.radar_feet`), against the transition
        altitude of the airport the flight is leaving, or, once descending, the one it is going to."""
        flight, plan = self.flight, self.flight.plan
        left = None if flight.origin_ident or (plan and plan.origin) else self.left_from()
        ident = flight.origin_ident or (plan.origin if plan else None) or (left.ident if left else None)
        if flight.descent_given and plan:
            ident = plan.destination
        faa = uses_faa_style(ident) if ident else False
        feet = ifr.radar_feet(raw, ifr._transition_ft(self, ident, faa))
        if feet is not None:
            raw["radar_ft"] = feet

    def _observe(self, raw: SimState) -> None:
        """Follow the flight from the sim: takeoff, landing, and where it was parked."""
        flight = self.flight
        self._radar(raw)
        self.last_raw = raw
        ifr.watch_level(flight, raw)
        if "on_ground" not in raw:
            return
        on_ground = bool(raw["on_ground"])
        speed, height_m = raw.get("groundspeed_ms") or 0.0, raw.get("agl_m") or 0.0
        if "lat" in raw:
            # On the ground in one look and somewhere else on the ground (or far away in the air) in the next, or flying
            # and then parked further off than it can have flown: the pilot moved the aircraft in the sim. That is a
            # new flight.
            before, flight.seen_at = flight.seen_at, (raw["lat"], raw["lon"], on_ground, self.now())
            if before and (before[2] or (on_ground and speed < 1)):
                moved = distance_nm(before[0], before[1], raw["lat"], raw["lon"])
                allowed = REPOSITION_NM if on_ground else REPOSITION_AIRBORNE_NM
                if not before[2]:
                    allowed = REPOSITION_AIRBORNE_NM + max(self.now() - before[3], 0.0) * REPOSITION_NM_PER_S
                if moved > allowed:
                    seen = flight.seen_at
                    self.reset()
                    flight = self.flight
                    flight.seen_at = seen
        if on_ground and flight.origin is None and speed < 1 and "lat" in raw and not flight.has_been_airborne:
            flight.origin = (raw["lat"], raw["lon"])
        if flight.touch_and_go and on_ground and flight.has_been_airborne:
            # Rolling, it is a touch and go; slowed right down, the pilot has landed after all.
            flight.touched, flight.touch_and_go = speed >= STOPPING_MS, speed >= STOPPING_MS
        elif flight.touched and not on_ground and height_m > 15:
            flight.landing_over()  # off again: the next circuit is a new one, to be cleared as it is asked for
        if not on_ground and height_m > 15:
            if flight.phase != Phase.LANDING_CLEARED and flight.phase != Phase.AIRBORNE:
                # New airborne segment: the departure runway no longer applies.
                flight.phase, flight.runway, flight.pending = Phase.AIRBORNE, None, None
                if flight.has_been_airborne:
                    flight.arrival = None  # off again after landing: the last arrival is over
                flight.crossings, flight.taxi_goal, flight.taxi_route = [], None, None
                flight.heading_assigned = None
                if flight.requested_runway and flight.requested_runway[2] == "departure":
                    flight.requested_runway = None  # used
                flight.told_leaving = False
                flight.told_vacate = False
            flight.has_been_airborne = True
        elif on_ground and flight.has_been_airborne and flight.phase in (Phase.AIRBORNE, Phase.LANDING_CLEARED):
            if not flight.touch_and_go:
                flight.phase, flight.heading_assigned = Phase.LANDED, None
                if flight.requested_runway and flight.requested_runway[2] == "arrival":
                    flight.requested_runway = None  # used

    def tick(self, station: AnyStation, issue: Issue | None, raw: SimState) -> Reply | None:
        """Calls the controller makes without being asked. Call about once a second."""
        with self.lock:
            self._observe(raw)
            before = decided(self.flight) if self.voiced else None
            reply = self._tick(station, issue, raw)
            if reply is not None and before is not None and self.flight.pending is reply:
                # Decided, and seconds away from being heard: nothing to read back or to answer until `on_air`.
                if self._unheard is not None:  # another was waiting to be said, and this one takes its place
                    before = self._unheard.replaced(self.flight, before, reply)
                self.flight.unsaid = reply
                self._unheard = Unheard(before, self.flight)
            elif reply is not None and not reply.correction:
                questions.record(self, station.key, reply)
            return reply

    def on_air(self, reply: Reply) -> None:
        """The controller's voice has started on this call: the wait for its readback starts now."""
        with self.lock:
            flight = self.flight
            if flight.pending is reply:
                flight.pending_at = self.now()
                if flight.unsaid is reply and not reply.correction and flight.pending_key is not None:
                    questions.record(self, flight.pending_key, reply)
            if flight.unsaid is reply:
                flight.unsaid = self._unheard = None

    def not_yet_said(self) -> bool:
        """Whether the instruction waiting for a readback has not been heard yet: its voice is still being made, or
        the frequency was taken when it was ready."""
        flight = self.flight
        return flight.pending is not None and flight.pending is flight.unsaid

    def _tick(self, station: AnyStation, issue: Issue | None, raw: SimState) -> Reply | None:
        with self.lock:
            flight, airport = self.flight, station.airport
            if not raw.get("tail_number") and not raw.get("callsign"):
                return None
            from .xpbridge import magnetic_variation

            callsign = self._callsign(raw)
            key = station.key
            reply = None
            if flight.away_from == key:
                return None  # the pilot has stepped away from this frequency and will call back
            if station.kind in (*ifr.RADAR_KINDS, "tower") and (airport is None or vfr.service(station) is None):
                reply = emergency.watch(self, station, raw, callsign)
                cut_off = reply is not None
                if reply is None:
                    cut_off, reply = emergency.blind(self, station, issue, raw, magnetic_variation(raw), callsign)
                if cut_off:
                    return self._said(reply, key) if reply is not None and reply.text else None
            # A new ATIS: tell an aircraft on frequency, as a controller would broadcast it.
            if airport is not None and issue is not None:
                heard = flight.atis_seen.get(airport.ident)
                flight.atis_seen[airport.ident] = issue.letter
                # Not to an aircraft cleared to land or to take off, or waiting on final for its landing clearance:
                # nothing is said to it then that can wait.
                busy = (
                    flight.phase == Phase.TAKEOFF_CLEARED
                    or flight.awaiting_landing
                    or (flight.phase == Phase.LANDING_CLEARED and not flight.touch_and_go)
                )
                # Nor to one that has taken off from here and is on its way: this airport's weather is behind it.
                gone = (
                    station.kind in ifr.RADAR_KINDS
                    and not bool(raw.get("on_ground", True))
                    and flight.has_been_airborne
                    and flight.origin_ident == airport.ident
                    and not flight.circuits
                    and not (flight.arrival and flight.arrival.airport == airport.ident)
                    and not (flight.plan and flight.plan.destination == airport.ident)
                )
                if heard and heard != issue.letter and key in flight.contacted and not busy and not gone:
                    pressure = self._pressure(issue, uses_faa_style(airport.ident))[0]
                    return Reply(f"{callsign}, information {say.letter(issue.letter)} is now current, {pressure}")
            # An instruction nobody read back is said once more.
            waiting = self.waiting_on(station, raw)
            if waiting and not flight.reminded and self.now() - flight.pending_at > READBACK_WAIT_S:
                flight.reminded, flight.pending_at = True, self.now()  # and the pilot has as long again to answer
                assert flight.pending is not None, "it is waited for"
                body = self.instruction_body(flight.pending.text, station.callsign)
                return Reply(
                    f"{callsign}, {station.callsign}, I say again, {body}", flight.pending.expect, correction=True,
                    event="readback_missed",
                )  # fmt: skip
            if station.kind in ifr.RADAR_KINDS:
                linked = flight.pending is not None and flight.pending is flight.linked  # by datalink: wilco is awaited
                only_speed = flight.pending is not None and set(flight.pending.expect) == {"speed"}
                holds = SPEED_HOLDS_S if only_speed else READBACK_WAIT_S
                if (waiting or linked) and self.now() - flight.pending_at <= holds:
                    # One instruction at a time: the next waits for the readback of the last, or a new one would
                    # take its place and that readback would never be asked for. Not for ever: once the last has
                    # been said again and still not answered, the controller carries on. What needs no readback
                    # (a level bust, a low altitude alert, traffic) is said at once.
                    reply = ifr.alerts(self, station, raw, callsign)
                    if reply:
                        flight.last_said[key] = reply.text
                    return reply
                if self.now() < flight.handoffs_held_until:
                    return None  # the pilot could not take the last hand-off: it is given again a little later
                reply = ifr.tick(self, station, issue, raw, magnetic_variation(raw), callsign)
                if reply:
                    flight.last_said[key] = reply.text
                    if reply.expect:
                        self._await_readback(reply, key)
                return reply
            airborne = not bool(raw.get("on_ground", True))
            if is_centre(station):
                return None
            airport = station.airport
            if station.kind in ("ground", "tower") and flight.crossings and not airborne and key in flight.contacted:
                reply = self._crossing_watch(station, raw, callsign, uses_faa_style(airport.ident))
                if reply:
                    flight.last_said[key] = reply.text
                    if reply.expect:
                        self._await_readback(reply, key)
                    return reply
            if station.kind != "tower":
                return None
            miles = (  # to its runway, when that is one of this airport's and not one another tower gave
                distance_nm(raw["lat"], raw["lon"], *self._threshold(airport, flight.runway))
                if flight.runway and "lat" in raw and any(flight.runway in (rw.end1, rw.end2) for rw in airport.runways)
                else None
            )
            wind = self._wind(issue, magnetic_variation(raw), uses_faa_style(airport.ident))
            wind_tail = f", {wind}" if wind else ""
            if vfr.service(station) is None and key in flight.contacted:
                left = vfr.tick_tower(self, station, raw, callsign, uses_faa_style(airport.ident))
                if left:
                    flight.last_said[key] = left.text
                    return left
                turned = circuits.watch(self, station, raw, callsign)
                if turned:
                    flight.last_said[key] = turned.text
                    self._await_readback(turned, key)
                    return turned
            # A clearance already given is watched against the sim's own aircraft: a real one would have been kept off.
            occupied = (
                self.traffic_enabled
                and flight.runway is not None
                and self.fit.occupied(raw, airport, flight.runway, fitting.WATCH)
            )
            speed = raw.get("groundspeed_ms")
            if (
                flight.phase == Phase.LANDING_CLEARED
                and airborne
                and occupied
                and miles is not None
                and miles <= (GO_AROUND_NM if flight.cleared_behind else LATE_GO_AROUND_NM)
            ):
                # Cleared to land, and now something is on the runway: the clearance does not stand.
                reply = self._send_around(station, callsign)
            elif flight.phase == Phase.TAKEOFF_CLEARED and not airborne and occupied and (speed or 0.0) < 15:
                flight.phase, flight.waiting_takeoff, flight.pending = Phase.TAXI_OUT, True, None
                reply = Reply(
                    f"{callsign}, hold position, cancel takeoff clearance, I say again, cancel takeoff clearance, "
                    "traffic on the runway",
                    event="takeoff_cancelled",
                )
            elif flight.awaiting_landing and airborne and flight.runway and miles is not None and miles <= CLEAR_TO_LAND_NM:
                ahead = (
                    self.fit.final(raw, airport, flight.runway, max(miles - 0.5, 0.0), fitting.LANDING, miles)
                    if self.traffic_enabled
                    else None
                )
                blocked = self.traffic_enabled and (
                    self.fit.occupied(raw, airport, flight.runway, fitting.LANDING, miles) or ahead is not None
                )
                behind = ahead if blocked and self._anticipates(airport, miles, ahead) else None
                if not blocked or behind is not None:
                    flight.clear_to_land(flight.runway, behind is not None)
                    follow = f"number two, follow the traffic on {traffic.mile_final(behind)}, " if behind is not None else ""
                    reply = Reply(
                        f"{callsign}, {follow}runway {say.runway(flight.runway)}, cleared to land{wind_tail}",
                        {"runway": flight.runway},
                    )
                elif miles <= GO_AROUND_NM:
                    reply = self._send_around(station, callsign)
            elif flight.backtracking and not airborne and flight.runway and self._lined_up(airport, flight.runway, raw):
                # Backtracked and turned round at the threshold: the takeoff clearance, as for any departure.
                if not self._departure_blocked(airport, flight.runway, raw):
                    flight.backtrack = flight.backtracking = flight.waiting_takeoff = False
                    flight.phase = Phase.TAKEOFF_CLEARED
                    reply = Reply(
                        f"{callsign}, runway {say.runway(flight.runway)}, cleared for takeoff{wind_tail}",
                        {"runway": flight.runway},
                    )
            elif flight.waiting_takeoff and not airborne and flight.runway and flight.backtrack and not flight.backtracking:
                if not self._backtrack_blocked(airport, flight.runway, raw):
                    reply = self._backtrack(airport, flight.runway, raw, callsign, "", uses_faa_style(airport.ident))
            elif flight.waiting_takeoff and not airborne and self._better_runway(airport, issue, raw):
                reply = self._taxi_out(station, issue, raw, callsign, "", uses_faa_style(airport.ident), "")
            elif flight.waiting_takeoff and not airborne and flight.runway:
                clear = self.fit.final(
                    raw, airport, flight.runway, traffic.FINAL_BLOCKS_NM, fitting.DEPARTURE
                ) is None and not self.fit.occupied(raw, airport, flight.runway, fitting.DEPARTURE)
                if clear:
                    flight.waiting_takeoff, flight.phase = False, Phase.TAKEOFF_CLEARED
                    reply = Reply(
                        f"{callsign}, runway {say.runway(flight.runway)}, cleared for takeoff{wind_tail}",
                        {"runway": flight.runway},
                    )
            elif (
                flight.phase == Phase.AIRBORNE
                and flight.rules == "IFR"
                and not flight.told_departure
                and self.now() >= flight.handoffs_held_until
                and airport.ident == flight.origin_ident  # a departure: not an arrival at another tower
                and (raw.get("agl_m") or 0.0) > 300
                and distance_nm(raw["lat"], raw["lon"], airport.lat, airport.lon) < RELEASE_DEPARTURE_NM
            ):
                # Where no centre covers the airport itself, the tower keeps looking as the flight climbs out, and
                # hands it over once it is in a centre's airspace, rather than letting it fly out of range unheard.
                target = ifr.after_takeoff(self, airport, raw)
                if target:
                    flight.told_departure = True
                    reply = Reply(f"{callsign}, contact {target[0]} {target[1]}", {"frequency": target[2]})
            elif flight.phase == Phase.LANDED and not flight.told_vacate and speed is not None and speed < 20:
                flight.told_vacate = True
                target = self._handoff(airport, "ground", to_aircraft=True)
                tail = f", when vacated contact {target[0]} {target[1]}" if target else " and taxi to parking"
                way_off = self._exit_behind(airport, raw)
                expect = {"frequency": target[2]} if target else {}
                if way_off is None or not flight.runway:
                    vacate = "vacate at the next available exit"
                else:
                    # No way off the runway ahead: back along it to the last taxiway passed, read back.
                    spoken, faa = say.runway(flight.runway), uses_faa_style(airport.ident)
                    where = f"via {say.taxiway(way_off)}" if way_off else "at the first taxiway"
                    vacate = f"back-taxi runway {spoken}, exit {where}" if faa else f"backtrack runway {spoken}, vacate {where}"
                    expect["runway"] = flight.runway
                    final = (
                        self.fit.final(raw, airport, flight.runway, BACKTRACK_BLOCKS_NM, fitting.INFO)
                        if self.traffic_enabled
                        else None
                    )
                    if final is not None:
                        vacate += f", expedite, traffic on {traffic.mile_final(final)}"
                reply = Reply(f"{callsign}, {vacate}{tail}", expect)
            if reply:
                flight.last_said[key] = reply.text
                if reply.expect:
                    self._await_readback(reply, key)
            return reply

    @staticmethod
    def _anticipates(airport: Airport, miles: float, ahead: float | None) -> bool:
        """Whether a US tower clears this arrival to land behind the aircraft ahead on final, before that one is down
        and off the runway (ANTICIPATE_GAP_NM). Whatever is on the runway now will be gone before the one ahead
        lands. Not with nobody ahead: what is on the runway may be a departure still to roll, or one going nowhere."""
        return ahead is not None and miles - ahead >= ANTICIPATE_GAP_NM and anticipates_separation(airport.ident)

    def _send_around(self, station: AirportStation, callsign: str) -> Reply:
        """The tower sends an arrival around, and says with it where to go: the missed approach and whom to call, or back
        into the circuit. An order to go around with nothing after it left an instrument flight with no level, no
        heading and nobody to call."""
        order, flight = "go around, I say again, go around, traffic on the runway", self.flight
        if flight.rules == "IFR" or flight.arrival:
            reply = ifr.go_around(self, station, callsign, order=order)
        else:
            assert flight.runway is not None, "it was cleared to land on it, or told to continue to it"
            flight.go_around()
            back = f"rejoin the circuit runway {say.runway(flight.runway)}, report downwind"
            reply = Reply(f"{callsign}, {order}, {back}", {"runway": flight.runway})
        reply.event = "go_around"
        return reply

    def opening(self, station: AnyStation, raw: SimState) -> str:
        """How a call to this station begins: its name on first contact, then the callsign alone."""
        with self.lock:
            callsign = self._callsign(raw)
            return f"{callsign}, " if station.key in self.flight.contacted else f"{station.callsign}, {callsign}, "

    def suggestions(self, station: AnyStation, issue: Issue | None, raw: SimState) -> list[dict]:
        """Calls the pilot could make right now, for the app's click-to-transmit buttons.

        Each has a short label, the full transmission, and the intent it stands for, so a
        clicked call skips speech recognition and the language model. `needs` names a value
        the app must ask for and put in place of {destination}. The answers to a question the
        controller asked come first and carry `answers`; `primary` marks the call most expected now.
        """
        with self.lock:
            self._radar(raw)
            items = self._suggestions(station, issue, raw)
            return questions.arrange(self, station, issue, raw, items, self.opening(station, raw))

    def _suggestions(self, station: AnyStation, issue: Issue | None, raw: SimState) -> list[dict]:
        with self.lock:
            flight, airport = self.flight, station.airport
            callsign = self._callsign(raw)
            key = station.key
            opening = f"{callsign}, " if key in flight.contacted else f"{station.callsign}, {callsign}, "
            on_ground = bool(raw.get("on_ground", True))
            kinds = {freq.kind for freq in airport.freqs} if airport else set()
            information = f"information {say.letter(issue.letter)}, " if issue else ""
            items: list[dict] = []
            informing = vfr.service(station) if airport else None
            if informing in ("ctaf", "unicom") and not is_centre(station):
                return vfr.ctaf_suggestions(self, station, issue, raw, callsign, informing)

            def add(label: str, body: str, intent: str, **fields: Any) -> None:
                needs = fields.pop("needs", None)
                item = {"label": label, "text": f"{opening}{body}", "intent": {"intent": intent, **fields}}
                if needs:
                    item["needs"] = needs
                items.append(item)

            if self.waiting_on(station, raw):  # read back to the controller who gave it
                assert flight.pending is not None, "it is waited for"
                said = self.instruction_body(flight.pending.text, station.callsign)
                said = re.sub(r", information [\w-]+ is current", "", said)  # the pilot does not read that back
                items.append(
                    {
                        "label": "Read back",
                        "text": f"{said[0].upper()}{said[1:]}, {callsign}",
                        "intent": self._readback_intent(flight.pending.expect),
                        "primary": True,
                    }
                )

            if informing == "afis" and not is_centre(station):
                vfr.afis_suggestions(self, station, issue, raw, add)
                add("Wind and pressure", "request the wind and Q N H", "request_weather")
                add("Radio check", "radio check", "radio_check")
                return items
            if is_centre(station) or station.kind in ifr.RADAR_KINDS:
                ifr.suggestions(self, station, raw, add, callsign)
                if not on_ground:
                    emergency.suggestions(self, raw, add)
                if flight.pending:
                    add("Unable", "unable", "unable")  # the controller cancels the instruction or gives another
                if flight.last_said.get(key):
                    add("Say again", "say again", "say_again")
                add("Radio check", "radio check", "radio_check")
                return items
            airport = station.airport
            arrived = flight.has_been_airborne and on_ground
            if on_ground and not arrived:
                # Offered on every ground-side frequency: the right station gives the clearance,
                # any other one says who to call (and the app offers to tune it).
                if station.kind in ("delivery", "ground", "tower") and not flight.squawk:
                    if flight.plan and flight.plan.destination:
                        add("Request IFR clearance", f"{information}request I F R clearance to {flight.plan.destination}",
                            "request_clearance", flight_rules="IFR")  # fmt: skip
                    elif flight.destination:
                        add("Request IFR clearance", f"{information}request I F R clearance to {flight.destination}",
                            "request_clearance", flight_rules="IFR", destination=flight.destination)  # fmt: skip
                    else:
                        add("Request IFR clearance…", f"{information}request I F R clearance to {{destination}}",
                            "request_clearance", flight_rules="IFR", needs="destination")  # fmt: skip
                    add("Request VFR departure", f"{information}request V F R departure", "request_clearance", flight_rules="VFR")
                handles_ground = station.kind == "ground" or (station.kind == "tower" and "ground" not in kinds)
                back_at_stand = flight.phase == Phase.TAXI_IN  # returned to the stand before departing
                standing = self._standing_on(airport, raw)  # started on the runway: no push back, no taxi
                if handles_ground and (flight.phase == Phase.PARKED or back_at_stand) and not standing:
                    if not flight.push_given:
                        add("Request push and start", "request push and start", "request_pushback")
                    add("Request taxi", "request taxi", "request_taxi")
                if (handles_ground and (flight.phase == Phase.TAXI_OUT or standing)) or station.kind == "tower":
                    holding = (
                        f"holding short runway {say.runway(flight.runway)}, " if flight.runway and station.kind == "tower" else ""
                    )
                    if (flight.waiting_takeoff or flight.phase == Phase.TAKEOFF_CLEARED) and station.kind == "tower":
                        pass  # given, or held for traffic and follows unasked: nothing is offered to ask for it
                    elif standing and not flight.backtracking:
                        add("Ready for departure", f"lined up runway {say.runway(standing)}, ready for departure",
                            "ready_for_departure")  # fmt: skip
                    elif flight.backtracking and station.kind == "tower":
                        assert flight.runway is not None, "it is backtracking along it"
                        add("Lined up", f"lined up runway {say.runway(flight.runway)}", "ready_for_departure")
                    else:
                        add("Ready for departure", f"{holding}ready for departure", "ready_for_departure")
            elif arrived:
                if station.kind in ("tower", "ground"):
                    add("Runway vacated", "runway vacated", "runway_vacated")
                    if flight.rules != "IFR":
                        add("Taxi back", "request taxi back for another circuit", "request_taxi_back")
            if on_ground and station.kind in ("tower", "ground"):
                if flight.crossings:
                    short = say.runway(self._to_cross(flight.crossings[0]))
                    add("Holding short", f"holding short runway {short}, request crossing", "request_crossing")
                if flight.taxi_goal and flight.phase in (Phase.TAXI_OUT, Phase.TAXI_IN):
                    add("Progressive taxi", "request progressive taxi", "request_progressive")
                handles_ground = station.kind == "ground" or (station.kind == "tower" and "ground" not in kinds)
                if handles_ground and flight.phase == Phase.TAXI_OUT and not flight.has_been_airborne:
                    faa = uses_faa_style(airport.ident)
                    add(f"Return to {'gate' if faa else 'stand'}", f"request return to {'the gate' if faa else 'stand'}",
                        "request_return")  # fmt: skip
            elif station.kind == "tower":
                runway = f" runway {say.runway(flight.runway)}" if flight.runway else ""
                # Cleared to land already: the calls that ask to land are not offered again.
                cleared = flight.phase == Phase.LANDING_CLEARED and not flight.touch_and_go
                if flight.arrival and flight.arrival.stage == "tower" and not cleared:
                    add("Check in", f"established {flight.arrival.named}{runway}", "established")
                if not cleared:
                    add("Inbound for landing", f"{information}inbound for landing", "inbound")
                add("Downwind", f"downwind{runway}", "position_report", position="downwind")
                add("Final", f"final{runway}", "position_report", position="final")
                add("Touch and go", "request touch and go", "request_touch_and_go", touch_and_go=True)
                add("Going around", "going around", "going_around")
                add("Wind check", "request wind check", "request_information", item="wind")

            if station.kind == "tower":
                vfr.tower_suggestions(self, station, issue, raw, add)
                if not on_ground:
                    circuits.suggestions(self, station, raw, add)
                    notower.air_suggestions(self, station, issue, raw, add)
            if flight.pending:
                add("Unable", "unable", "unable")  # the controller cancels the instruction or gives another
            if flight.last_said.get(key):
                add("Say again", "say again", "say_again")
            add("Radio check", "radio check", "radio_check")
            return items

    def _level_label(self, flight: Flight) -> str | None:
        """The cleared level as the controller means it: as it was said, or, where it was not said in so many words, a
        flight level above the transition altitude, else feet."""
        if flight.cleared_ft is None:
            return None
        if flight.level_said and flight.level_said[0] == flight.cleared_ft:
            return f"FL{flight.cleared_ft // 100:03d}" if flight.level_said[1] else f"{flight.cleared_ft:,} ft"
        near = flight.arrival.airport if flight.arrival else flight.origin_ident
        if flight.descent_given and flight.plan and flight.plan.destination:
            near = flight.plan.destination
        faa = uses_faa_style(near or "")
        procedures = self.procedures(near) if near else None
        transition = 18000 if faa else ((procedures.transition_altitude_ft if procedures else None) or 6000)
        if flight.cleared_ft > transition:
            return f"FL{flight.cleared_ft // 100:03d}"
        return f"{flight.cleared_ft:,} ft"

    # ---- the airport map ----------------------------------------------------

    def chart(self, ident: str) -> dict | None:
        """The map of an airport: what does not change while taxiing."""
        with self.lock:
            if ident not in self._charts:
                airport = self.db.airport(ident)
                if airport is None:
                    return None
                self._charts[ident] = chart.build_chart(airport, self.db.record_lines(airport), self.network(airport))
            return self._charts[ident]

    def standing_at(self, raw: SimState, tuned: Airport | None = None) -> Airport | None:
        """The airport the aircraft is on the ground at, when it has frequencies. None in the air or away from one.
        Where two lie side by side, or one field is listed twice, it is the one whose frequency is tuned."""
        if "lat" not in raw or not raw.get("on_ground"):
            return None
        if tuned and _runway_nm(tuned, raw["lat"], raw["lon"]) <= AT_AIRPORT_NM:
            return tuned
        with self.lock:
            airport = self._airport_under(raw["lat"], raw["lon"])
        if airport is None or _runway_nm(airport, raw["lat"], raw["lon"]) > AT_AIRPORT_NM:
            return None
        return airport if airport.freqs else None

    def _wrong_airport(self, intent: Intent, station: AnyStation, raw: SimState, callsign: str) -> Reply | None:
        """Another airport's delivery, ground or tower gives an aircraft on the ground nothing: it says who to call."""
        if is_centre(station) or station.kind not in GROUND_SIDE or intent.intent in ANSWERED_ANYWHERE:
            return None
        here = self.standing_at(raw, station.airport)
        if here is None or here.ident == station.airport.ident:
            return None
        wanted = answers.BELONGS.get(intent.intent, station.kind)
        order = {"tower": ("tower", "ground"), "ground": ("ground", "tower")}.get(wanted, ("delivery", "ground", "tower"))
        if wanted in ("clearance", "delivery") and self.on_runway(here, raw):
            order = ("tower", "ground")  # started on the runway: the tower gives the clearance
        target = next((found for kind in order if (found := self._handoff(here, kind, to_aircraft=True))), None)
        if target is None:
            return None  # nobody controls the airport it is at: the neighbour's controller may well help
        hello = self._greeting(station)
        text = f"{callsign}, {hello}you are at {here.spoken_name}, contact {target[0]} {target[1]}"
        return Reply(text, {"frequency": target[2]})

    def _airport_under(self, lat: float, lon: float) -> Airport | None:
        """The airport the aircraft is standing on: the one whose runway is nearest, not whose reference point is."""
        cached = self._map_airport
        if cached and distance_nm(lat, lon, cached[0], cached[1]) < 0.3:
            return cached[2]
        best: Airport | None = None
        best_nm = 99.0
        for _, airport in self.db.nearest(lat, lon, 5, 6):
            gap = _runway_nm(airport, lat, lon)
            if gap < best_nm:
                best, best_nm = airport, gap
        self._map_airport = (lat, lon, best)
        return best

    def taxi_map(self, raw: SimState) -> dict | None:
        """Where the aircraft is on the airport's map, and the taxi route it was given: what is still ahead,
        cleared as far as the next runway it must hold short of."""
        if "lat" not in raw or not raw.get("on_ground"):
            return None
        with self.lock:
            airport = self._airport_under(raw["lat"], raw["lon"])
            if airport is None:
                return None
            origin = (airport.lat, airport.lon)
            here = chart.project(origin, raw["lat"], raw["lon"])
            view: dict = {"ident": airport.ident, "position": list(here), "heading": round(raw.get("heading_true") or 0.0) % 360}
            flight = self.flight
            taxiing, goal = flight.phase in (Phase.TAXI_OUT, Phase.TAXI_IN), flight.taxi_goal
            if not taxiing or not goal or flight.taxi_airport != airport.ident:
                return view
            route = flight.taxi_route
            path = [chart.project(origin, *point) for point in route.points] if route else []
            moved = self._rerouted_at is None or distance_nm(raw["lat"], raw["lon"], *self._rerouted_at) * 1852 > 50
            if moved and (not path or chart.next_point(path, here)[1] > chart.OFF_ROUTE_M):
                # Off the route that was given (a wrong turn, or pushed back somewhere else): show the way from here.
                self._rerouted_at = (raw["lat"], raw["lon"])
                # None where the taxiways lead there no more from here: the route that was given stays on the map.
                found = self._route_from(airport, raw)
                if found:
                    route = flight.taxi_route = found
                    path = [chart.project(origin, *point) for point in route.points]
            if route is None or not path:
                return view
            hold = route.crossing_index.get(flight.crossings[0]) if flight.crossings else None
            cleared, beyond, stop = chart.split_route(path, here, hold)
            if goal[0] == "runway":
                label = f"Holding point {goal[1]}"
            else:
                label = stands.shown(flight.stand.name) if flight.stand and flight.stand.name else "Parking"
            view["route"] = {
                "cleared": [list(point) for point in cleared],
                "beyond": [list(point) for point in beyond],
                "goal": {"label": label, "at": list(path[-1])},
            }
            if stop:
                view["route"]["hold"] = {"runway": self._to_cross(flight.crossings[0]), "at": list(stop)}
            return view

    def summary(self) -> dict:
        """What the engine knows, for the app and for the free-form fallback's context."""
        with self.lock:  # read while another thread answers a call, it would show half of a change
            return self._summary()

    def _summary(self) -> dict:
        flight = self.flight
        hold = (flight.arrival.hold if flight.arrival else None) or flight.hold
        facts = {
            "phase": flight.phase.value,
            "flight_rules": flight.rules,
            "destination": flight.destination,
            "assigned_squawk": flight.squawk,
            "assigned_runway": flight.runway,
            "sid": flight.sid,
            "star": flight.star,
            "cleared_altitude_ft": flight.cleared_ft,
            "approach": f"{flight.arrival.named} runway {flight.arrival.approach_runway or flight.arrival.runway}"
            if flight.arrival
            else None,
            "heading": flight.arrival.heading
            if flight.arrival and flight.arrival.stage in ("downwind", "base", "intercept")
            else None,
            # The approach named is the one to expect until it is cleared (by vectors or from its initial fix).
            "approach_cleared": bool(flight.arrival and flight.arrival.stage in (*ifr.ON_APPROACH, "tower")),
            "holding_for_traffic": flight.waiting_takeoff,
            "speed_kt": flight.arrival.speed_kt if flight.arrival else None,
            "direct_to": flight.direct_to,
            "emergency": flight.emergency,
            "trouble": emergency.NATURES[flight.nature][0] if flight.nature else None,
            "minimum_fuel": flight.minimum_fuel,
            "radio_failure": flight.no_radio,
            "next_frequency": flight.next_frequency,
            "holding": hold.fix if hold else None,
            "service": flight.service if flight.following else None,
            "cleared_level": self._level_label(flight),
            "stand": stands.shown(flight.stand.name) if flight.stand and flight.stand.name else None,
            "hold_short": self._to_cross(flight.crossings[0]) if flight.crossings else None,
            "question": flight.question.text if flight.question else None,
        }
        return {key: value for key, value in facts.items() if value}
