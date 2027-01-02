"""The instrument flight from clearance to the approach: SID, departure, en-route centres,
descent with the STAR, radar vectors and the approach clearance.

These are the rules engine's decisions for radar controllers (departure, centre, approach)
and for the IFR clearance. They are functions over the Engine rather than methods so that
engine.py stays readable; every one runs under the engine's lock.

How the levels work:
- climbs and descents are given in steps of about 10,000 ft, the next one as you approach
  the level you were cleared to;
- the departure controller works up to FL240 (or your cruise level if lower), the centre to
  your cruise level;
- descent starts so that a three degree path reaches the level for the hand-off to approach.

What the controller watches: a level bust, a heading not flown, and the wrong squawk.

Arrivals: the vectoring pattern depends on where the aircraft comes from (vectors.py), the
approach is the best one published unless the pilot asks for another type or reports the field
in sight, a runway without an approach is reached by circling from another one, and a change
of runway in use re-plans an arrival that is not yet on final. A missed approach goes back to
approach control for another try, or for a diversion to the alternate.
"""

from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from . import arrivalplan, fitting, holding, notower, restrictions, speeds, vfr
from . import atis as atis_text
from . import phraseology as say
from .atis import RunwaysInUse, split_runways, uses_faa_style
from .centers import is_centre, oceanic
from .intents import Intent
from .navdata import Airport, bearing, between, distance_nm, expect_station, prefer_airports, wrap_lon
from .procedures import (
    APPROACH_FAMILIES,
    arrival_to_runway,
    choose_approach,
    choose_sid,
    choose_star,
    circling_approach,
    filed_procedure,
    given_approach,
    route_fixes,
    spoken_name,
)
from .vectors import (
    APPROACH_FT_PER_NM,
    BASE_BEYOND_NM,
    BLOCK_NM,
    CLOSE_NM,
    DESCENT_FT_PER_NM,
    FINAL_NM,
    GLIDE_FT_PER_NM,
    LATEST_JOIN_NM,
    PATTERN_LEAD_NM,
    Vector,
    established,
    joins_at,
    locate,
    miles_to_run,
    next_vector,
    pattern_ft,
    place,
    too_high_ft,
    turn_direction,
    turn_out,
    with_the_miles,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .atis import Issue
    from .centers import AirportStation, AnyStation, Center, CenterStation
    from .engine import Engine, Flight, Reply
    from .flightplan import FlightPlan
    from .holding import HoldState
    from .procedures import Approach, Leg, Procedure, Procedures
    from .restrictions import Constraint
    from .simstate import SimState
    from .vectors import Position
    from .weather import Weather

RADAR_KINDS = ("departure", "approach", "center")
CHECK_IN = ("check_in", "initial_call", "position_report", "inbound")
# What a centre answers with "contact approach" once the flight is close in and should be with approach.
TO_APPROACH = (*CHECK_IN, "request_descent", "request_approach", "request_visual", "request_vectors", "other", "unknown")
DEPARTURE_TOP_FT = 24000  # the departure controller's highest level
DEPARTURE_HANDOFF_NM = 30
NEAR_DEG = 0.25  # about fifteen miles: a centre takes a flight sent to it this close to its boundary
DEPARTURE_LOOK_NM = 40  # a tower with no centre over its airport hands a departure to the one this far ahead
APPROACH_HANDOFF_NM = 45
STEP_FT = 10000  # the size of one climb or descent clearance
STEP_LEAD_NM = 5  # the next step down comes this far before a three degree path leaves the cleared level
# Measured on real flights: 13,000 in Swedish airspace with their clearances (the SCAT dataset, 2016) and 1,250
# arrivals at Tampa and Atlanta from ADS-B tracks (2026). A descent step from the cruise had a median of 8,000 to
# 10,000 ft, and half were between 5,000 and 14,000.
DESCENT_STEPS_FT = (6000, 8000, 10000, 10000, 14000)
# A centre's step that would leave less than the smallest of those to its hand-off level goes all the way down to it:
# FL240 to 14,000 in one clearance, not to 18,000 and then 14,000 two minutes later (found flying Miami to Tampa).
DESCENT_REST_FT = DESCENT_STEPS_FT[0]
# Swedish arrivals were cleared down about where a three degree path with the margin below begins, and so were
# arrivals at the busiest airports elsewhere, Canada included (37,000 arrivals at 100 airports, ADS-B tracks, 2026).
# At the 45 airports in the contiguous United States the cruise was left a median of 20 miles before that: 40 to 70
# around Chicago and the north-east, none on the west coast and in Texas.
# How much earlier goes with the level the descent starts from (24,200 arrivals there, the same day): beyond what a
# three degree path needs, the cruise was left a median of 19 miles out below flight level 260, 27 from there to 300,
# 30 to 340 and 45 above. The rule already leaves 13 or so of that everywhere (ten in hand, and the level rounded up).
# Each pair: from below this level, this many miles more.
# Measured against the rule itself (21,000 jet arrivals in the United States, one day in 2026): from flight level 260
# to 340 the first descent was where the rule puts it. From a cruise below 260 the real ones left it later than the
# rule: ten miles later below flight level 240, where the rule's lead is now a little less than none, and later
# still the further the arrival takes them round (see HIGHER_FT_PER_TRACK_NM).
# Elsewhere the cruise is left later: from below flight level 300 about where the path begins, or after it, and some ten
# miles before it only from 380 up. The ten miles in hand are then ten too many, and were heard as such (an arrival at
# Trondheim, 2027). Crews in Europe selected their first lower level 14 miles after the rule below puts it from under
# flight level 260, 8 to 11 after it from there to 340, and 2 to 8 before it from higher (240 arrivals of five days);
# Swedish controllers gave it a median of 14 track miles ahead, and the crews started down two and a half minutes later.
# So it is given this far ahead of the path, as long as it takes to read it back, and is the pilot's to start.
AHEAD_NM = 3
US_DESCENT_EARLY_NM = ((24000, -3), (26000, 7), (30000, 14), (34000, 17), (99000, 20))
LOW_CRUISE_FT = 26000  # a cruise below this leaves its level later when the arrival adds miles; a higher one does not
# An arrival that flies further than the straight line is higher when it reaches approach: it has those miles to
# come down in. 45 miles out, real arrivals were 81 ft higher for every mile their track from 60 miles out to the
# runway was longer than 60 (56 ft in Florida, 125 from a low cruise). The level the centre descends to goes up by
# this, in whole thousands, and by no more than HIGHER_AT_MOST_FT: the later start that goes with it was measured up
# to 30 miles added, and no further.
TRACK_FROM_NM = 60
HIGHER_FT_PER_TRACK_NM = 90
HIGHER_AT_MOST_FT = 3000
# The level a centre in the contiguous United States clears an arrival down to before approach takes it: 11,000 ft,
# or 8,000 above a field higher than 3,000 ft. Real arrivals that levelled off 25 to 70 miles out did so there whatever
# the miles their arrival added: within 1,000 ft of it at Atlanta, Denver, Dallas, San Francisco and Tampa for 67 to 82
# in 100 (89,000 jet arrivals, ADS-B tracks of five days in 2026), and Tampa's arrivals had 11,000 selected 45 miles
# out on each of the five days. The level the descent is timed for stays `_descent_target`'s: real crews leave the
# cruise there.
US_HANDOFF_FT = 11000
US_HANDOFF_ABOVE_FT = 8000
BOUNDARY_AHEAD_S = 90  # a centre hands the flight on this long before it leaves the sector
BOUNDARY_AHEAD_NM = 8  # and never closer to the boundary than this
TOWER_HANDOFF_NM = 25  # an airport with a tower and no approach controller: within the tower's range
CLIP_NM = 45  # back in this centre's airspace this far ahead: the next sector's corner is only being clipped
MIN_STAY_NM = 20  # after a hand-off between centres, no other for this distance
BACK_AGAIN_NM = 60  # a flight is not handed back to the centre it came from within this distance of leaving it
APPROACH_SOON_NM = 25  # this close to the hand-off to approach, a centre does not send the flight to another centre
NEXT_STEP_WITHIN_FT = 2000  # the next step is given this close to the cleared level
PROFILE_CROSS_NM = 1.5  # this near the centreline, inside the joining point, is on the final approach
LONG_FINAL_NM = 25  # on the centreline and on the glide path this far out, the aircraft is on its final approach
THROUGH_FINAL_NM = 3.0  # beside final by more than this and going away from it: it has been flown through
THROUGH_FINAL_VISUAL_NM = 8.0  # the same for a visual approach, which is flown by eye: no circuit is this wide
PAST_RUNWAY_NM = 1.0
NOT_ON_IT_FT = 6000  # this far above the glide path nobody is established, wherever it is on the map
REPORTED_CROSS_NM = 2.0  # a pilot who reports established this near the centreline, flying in along it, is believed
PROFILE_MARGIN_FT = 300  # below a three degree path by more than this is low, cleared for the approach or not
# Down the arrival to the approach's first fix at most this much further than straight there. The arrivals that lead on
# to it add 8 miles or less; those that go round a trombone or a point merge (Milan, Venice, Guadalajara) add 30 to 90,
# and a controller takes the aircraft off those.
ROUNDABOUT_NM = 15
# Cleared for an approach from its initial fix with this many miles more to the fix than the descent takes, the pilot is
# given the altitude to cross it at, and not a descent now: see `_early`.
EARLY_NM = 10.0
IAF_FT_PER_NM = 400  # a little over three degrees: the steepest an approach from its initial fix is given
MSA_RADIUS_NM = 25  # a minimum sector altitude covers this far from the airport
WAY_IN_EVERY_NM = 2.5  # the ways an aircraft may be taken to the runway are looked at this often along them
DRIFTS_TO_NM = 4  # an aircraft closer to the centreline than this is taken this far off it for its downwind leg
LOW_AGL_FT = 1000  # descending below this height above the ground, away from the approach, draws an alert
FIX_REACHED_NM = 2.5  # this close to an approach's initial fix, the aircraft has reached it (turns are anticipated)
BUST_FT = 400  # how far through a cleared level before the controller says something
# Level, and off its cleared level by more than BUST_FT on the wrong side, for this long: a bust too, though it is no
# longer climbing or descending through anything (an altitude set wrong in the autopilot; a sim sped up, through the
# level between two looks).
LEVEL_OFF_S = 15.0
LEVEL_RATE_FPM = 300  # slower than this, up or down, the aircraft is level
HEADING_GRACE_S = 45  # time to roll onto an assigned heading before being asked about it
TURN_DEG_PER_S = 3  # and the time the turn itself takes, at rate one: a turn back the other way takes a minute
STAGES = ["descend", "downwind", "base", "intercept", "procedure", "tower"]
ON_APPROACH = ("intercept", "procedure")  # cleared for the approach: by vectors, or by its own initial fix
PROCEDURAL_KINDS = "RHP"  # R NAV, R N P and G P S approaches are flown from an initial fix when one is published
PROCEDURE_WITHIN_NM = 45
# And with no more of the arrival than this still to fly before the approach begins: an aircraft on its way past the
# airport to where its arrival starts is near it with a hundred miles to go.
CLEARED_WITHIN_NM = 70
JOINED_NM = 2.0  # within this distance of a track, the aircraft has joined it
OFF_TRACK_NM = 4.0
OFF_TRACK_AFTER_S = 45
EN_ROUTE_OFF_TRACK_NM = 10.0  # in the cruise, between waypoints that may be far apart
EN_ROUTE_OFF_TRACK_S = 120
CROSSING_NM = 2.5
SPEED_MARGIN_KT = 15
HIGHER_ROOM_NM = 40  # a higher level is refused when the descent from it to the arrival's next restriction starts within this
SPEED_NOTICE_NM = 10  # a speed limit said on its own nearer the waypoint than this is not called when crossed fast
SPEED_SAID_WITHIN_NM = 25  # a speed limit at a waypoint that asks for no descent is said this far before it
TURN_SOON_S = 60  # a turn this soon after a descent carries no small further step down (less than STEP_DOWN_FT)
STEP_DOWN_FT = 2000  # on the way in, a further descent is given when it is at least this much lower
FAR_TOO_HIGH_FT = 1500  # this much more height than the miles in can lose: the leg out goes on,
LOSES_HEIGHT_BY_NM = 45  # but no farther out than this
TURN_OUT_WITHIN_NM = 2  # too high to join the glide path this close to the joining point: turned out for the descent
HIGH_ON_FINAL_FT = 1000  # cleared, on the localiser, and this far above the glide path: the controller says so
CIRCLE_MARGIN_NM = 1  # final joined this far inside the sector altitude's circle is joined inside it
HIGH_TOLD_BEYOND_NM = 6  # but not inside this distance, where it is the tower's and the pilot's to sort out
# How far out final is joined: by the aircraft on final for the runway, and differing from one arrival to the next.
# Measured on 20,370 real jet arrivals that came round a downwind leg (where the controller chooses the turn; one
# adsb.lol day, 590 airports), by the aircraft that landed on the same runway direction in the five minutes before:
#   nobody  9.3 nm (the middle half 7.2 to 11.1, one in ten under 5.6 or over 12.9)
#   one    10.5 nm (8.5 to 12.7; 6.5, 15.3)      two  11.7 nm (9.1 to 14.4; 7.2, 16.9)
#   three or more  12.1 nm (9.1 to 15.2; 7.5, 17.9)
# Each row is that distribution at its 10th to 90th percentile; an arrival keeps its place in the row (`join_rank`)
# while the row changes with the traffic. It was one row, 9 to 18 miles, whatever the traffic: the busy one.
JOIN_NM = (
    (6, 7, 8, 9, 9, 10, 11, 12, 13),
    (7, 8, 9, 10, 11, 11, 12, 14, 15),
    (7, 9, 10, 11, 12, 13, 14, 15, 17),
    (8, 9, 10, 11, 12, 13, 15, 16, 18),
)
# Over high ground, where the downwind leg is flown at the sector altitude far above the altitude final is joined at,
# the long final is what gets an aircraft down: there it is as long as it was, whatever the traffic. High ground is a
# downwind leg more than this above the joining altitude: what a base leg and the first miles of final cannot lose.
# (Around an ordinary airport the sector altitude is a thousand or two above it: 1,500 ft at Washington Dulles.)
HIGH_GROUND_ABOVE_FT = 3000
HIGH_GROUND_JOIN_NM = (9, 10, 10, 11, 12, 13, 14, 16, 18)
JOIN_WITHIN_NM = 1  # a fix of the final approach this little beyond where final is joined is still to be crossed
ON_COURSE_WITHIN_NM = 2  # a fix of an approach this near the runway's extended centreline is on the final approach course
STREAM_NM = 20  # aircraft on final for the runway out to here are the ones an arrival is fitted in behind
FINAL_MAX_NM = 30  # but never so close in that the joining altitude is above a three degree path, up to this
EXTEND_UP_TO_NM = 8  # a downwind leg is extended at most this far beyond the usual base turn
TOWER_BY_NM = 5  # an aircraft flying in beside final is with the tower by here, however short its final
CHART_FT_PER_NM = 300  # the way down to a waypoint of the arrival that has an altitude
AWAY_WITHIN_DEG = 135  # pointing further than this from the final course, an aircraft is flying away from the runway
LINED_UP_DEG = 20
PATTERN_ABOVE_FT = 1000  # above the altitude final is joined at, as a downwind leg is flown
TURN_BACK_NM = 2.4  # how much further to the side it is once it has turned round
CHART_STEP_FT = 500  # a descent for the chart's sake is given however small, from this on
CHART_LEAD_NM = 8  # and this far before it, the aircraft is told
TURN_BEGINS_S = 8  # from the controller's word to the turn
STAR_LOOKED_AT_S = 60.0  # how often the centre looks whether the arrival filed is one for the runway in use
JOINS_WITHIN_DEG = 60  # sent direct to a waypoint of another arrival, an aircraft turns no more than this
TOWARD_DEG = 30  # an aircraft pointing this close to a waypoint is on its way there
# This long off its arrival, an aircraft is no longer taken to be flying it. A turn right round at a waypoint takes a
# minute, and more when it is begun late.
STRAYED_S = 90.0
ONTO_FINAL_DEG = 100  # an arrival that ends on the final approach course joins it with no sharper turn than this
STAR_FLOWN_NM = 3  # with less of its arrival than this left to fly, an aircraft has flown it: vectors from there
DOWNWIND_WITHIN_DEG = 60  # a leg of an arrival within this of the reciprocal of final is flown as a downwind leg
DOWNWIND_APART_NM = 2  # and an arrival ends on a downwind leg only this far to the side of the runway's line at least
SHORT_FINAL_NM = 6  # a short approach asked for joins final no closer in than this
SHORT_PATTERN_ABOVE_FT = 1000  # no short approach where the downwind leg is flown more than this above the joining altitude
SHORT_PROMISED_ABOVE_FT = 1500  # a length of final is said only to an aircraft this near the joining altitude
SHORTCUT_CHANCE = 0.5  # of the flights with a shorter way to give, how many are given it
SHORTCUT_TURN_DEG = 25  # a shortcut turns the aircraft no more than this
SHORTCUT_SAVES_NM = 2  # and saves at least this many miles
SHORTCUT_WITHIN_NM = 250  # to a waypoint no farther away than this
SHORTCUT_NOT_NEAR_NM = 80  # and not one this close to the destination: the arrival is flown as filed
VISUAL_WITHIN_NM = 25
VISUAL_VISIBILITY_SM = 5
VISUAL_CEILING_FT = 3000
CIRCLING_VISIBILITY_SM = 3
CIRCLING_CEILING_FT = 1500
MAX_TAILWIND_KT = 7  # an approach to the other end is used straight in with no more tailwind than this
DIVERSION_TOP_FT = 24000
DIVERSION_CLEARS_NM = (10, 20, 30)  # and the terrain is looked at this far along the way there
FAMILY_WORDS = {"ILS": "I L S", "LOC": "localiser", "RNAV": "R NAV", "VOR": "V O R", "NDB": "N D B"}


@dataclass
class Arrival:
    airport: str
    runway: str
    approach: str  # as spoken: "I L S"
    platform_ft: int
    course_true: float
    threshold: tuple[float, float]
    stage: str | None = None
    qnh_given: bool = False
    heading: int | None = None  # last heading assigned, magnetic
    heading_at: float = 0.0  # when it was assigned (engine clock)
    heading_turn: float = 0.0  # how many degrees the aircraft had to turn onto it
    cleared_nm: float = 0.0  # how far out along final the aircraft was when cleared for the approach
    heading_asked: bool = False
    speed_kt: int | None = None
    speed_until_nm: int | None = None  # the miles of final the speed given with the approach clearance is held to
    speed_free: bool = False  # the pilot asked to fly its own speed, and was given it: no speed is assigned again
    pace: speeds.Pace = speeds.Pace()  # where this arrival is slowed down, and to what
    short: bool = False  # the pilot asked for a short approach, and was given one
    hold: HoldState | None = None  # while holding
    delay_decided: bool = False
    final_nm: float = FINAL_NM  # where final is joined
    join_rank: int = 4  # its place among arrivals, shortest final to longest (JOIN_NM), drawn once
    ahead: int = 0  # the aircraft on final for the runway when the length of final was last chosen
    approach_runway: str | None = None  # the runway the approach is flown to, when circling to `runway`
    missed_ft: int | None = None  # the published missed approach altitude
    go_arounds: int = 0
    extended: bool = False  # told the downwind leg is being extended for traffic
    circling_given: bool = False
    procedure: Approach | None = None  # the approach being flown, with its initial fixes
    via_reached: bool = False  # the aircraft has reached the initial fix it was cleared via
    via: str | None = None  # the initial approach fix an approach flown as a procedure starts at
    unavailable: bool = False  # no instrument approach, and weather that rules out a visual one
    unavailable_told: bool = False
    high_told: bool = False  # told it is well above the glide path on final
    closing: bool = False  # turned toward final beyond the sector altitude's circle, the approach clearance to come
    turned_out: bool = False  # turned out once already for being too high to join the glide path
    variant: str | None = None  # the approach's letter, when it has one: Z of the R NAV Z runway 21
    vectored: bool = False  # the pilot asked for vectors: the approach is not cleared from an initial fix again
    plan: arrivalplan.Plan | None = None  # the way in as it stands (the journal's; nothing a controller says reads it)
    descended_at: float | None = None  # when approach last gave a descent (engine clock)
    # Came to approach below the line arrivals come down along (`APPROACH_FT_PER_NM`), with many miles still to fly:
    # set at the first descent looked at. Such an arrival is not held at its level until the line is far below it.
    low: bool | None = None
    on_star_at: float | None = None  # when it was last seen on its arrival, or on its way to it (engine clock)
    star_joined: bool = False  # it has been on its arrival: not on its way to the first waypoint any more
    star_flown: bool = False  # it has flown its arrival to the end, or left it for a hold: vectors from there

    @property
    def named(self) -> str:
        """The approach as a controller names it: 'R NAV Zulu', so that the R NAV Y and Z to one runway are told apart."""
        return f"{self.approach} {say.PHONETIC[self.variant]}" if self.variant in say.PHONETIC else self.approach

    @property
    def flown(self) -> str:
        """The runway the approach itself leads to."""
        return self.approach_runway or self.runway

    def words(self) -> str:
        """'I L S approach runway two seven right', with the circling runway when there is one."""
        text = f"{self.named} approach runway {say.runway(self.flown)}"
        return f"{text}, circle to land runway {say.runway(self.runway)}" if self.approach_runway else text


def _feet(raw: SimState) -> float:
    """The aircraft's altitude as the controller's radar shows it (`radar_feet`), once the engine has worked it out;
    else its true altitude."""
    radar = raw.get("radar_ft")
    if radar is not None:
        return radar
    return (raw.get("elevation_m") or 0.0) / 0.3048


def radar_feet(raw: SimState, transition_ft: int) -> float | None:
    """The altitude radar shows from the transponder's pressure altitude: a flight level at and above the transition
    altitude, and below it the altitude on the local QNH, as the pilot's altimeter reads it. Not the true altitude:
    in air warmer than standard an aircraft level at flight level two five zero is a thousand feet higher than that,
    and was told it had not descended. None where the sim gives no pressure altitude."""
    pressure = raw.get("pressure_alt_ft")
    if pressure is None:
        return None
    qnh_pas = raw.get("wx_qnh_pas")
    if pressure >= transition_ft or not qnh_pas:
        return pressure
    qnh_hpa = qnh_pas / 100
    # Standard atmosphere: the pressure altitude of the QNH, the zero of an altimeter set to it.
    return pressure - 145366.45 * (1 - (qnh_hpa / 1013.25) ** 0.190284)


def _heading_true(raw: SimState, unknown: float) -> float:
    """Where the aircraft points; `unknown` when the sim does not say."""
    heading = raw.get("heading_true")
    return unknown if heading is None else heading


def _heading_mag(raw: SimState, unknown: float) -> float:
    heading = raw.get("heading_mag")
    return unknown if heading is None else heading


def _transition_ft(engine: Engine, ident: str | None, faa: bool) -> int:
    if faa:
        return 18000
    procedures = engine.procedures(ident) if ident else None
    return (procedures.transition_altitude_ft if procedures else None) or 6000


def _level(engine: Engine, feet: int, ident: str | None, faa: bool) -> str:
    return say.level(feet, _transition_ft(engine, ident, faa), faa)


def _centre_faa(station: CenterStation) -> bool:
    return station.center.facility[:1] in ("K", "P")


def _faa(station: AnyStation) -> bool:
    return _centre_faa(station) if is_centre(station) else uses_faa_style(station.airport.ident)


def _reply(engine: Engine, text: str, expect: dict | None = None, event: str = "") -> Reply:
    from .engine import Reply

    return Reply(text, expect or {}, event=event)


def _variation(raw: SimState) -> float:
    """Magnetic minus true, where the aircraft is."""
    true = raw.get("heading_true")
    return 0.0 if true is None else _heading_mag(raw, 0.0) - true


def _way_in(engine: Engine, raw: SimState, threshold: tuple[float, float], course_true: float) -> arrivalplan.Ways:
    """Every way the aircraft may still be taken from where it is to the runway (`arrivalplan.Ways`): the rest of
    its arrival if it is on one, and from there the legs of every final a controller here may choose, the shortest
    to the longest. The minimum sector altitude that holds for the aircraft is the one that holds along all of them."""
    here = (raw["lat"], raw["lon"])
    route = [here]
    ahead = points_ahead(engine.flight.star_path, *here) if engine.flight.star_path else None
    if ahead:
        route += ahead[1]
    shortest = min(row[0] for row in JOIN_NM)
    longest = max(max(row) for row in (*JOIN_NM, HIGH_GROUND_JOIN_NM))
    return arrivalplan.ways(route, threshold, course_true, shortest, longest, DRIFTS_TO_NM, 2 * WAY_IN_EVERY_NM)


def _safe_ft(
    engine: Engine,
    airport: Airport,
    raw: SimState | None = None,
    threshold: tuple[float, float] | None = None,
    course_true: float | None = None,
) -> int:
    """The minimum sector altitude for an aircraft on its way to this runway: the highest of the sectors it is in
    and may still be taken through, where the airport's sectors are published. Etna puts 13,300 ft on the sector
    north of Catania, and an aircraft coming in from the east over the sea is in one of 2,400 ft.

    The highest sector altitude round the airport when the sectors are not known, the aircraft's position is not,
    or part of its way in lies where nothing published covers it."""
    navfix = engine.navfix
    highest = (navfix.airport_safe_ft(airport.ident) if navfix else None) or 0
    if not navfix or not highest or not raw or "lat" not in raw or threshold is None or course_true is None:
        return highest
    centre = (airport.lat, airport.lon)
    ways = _way_in(engine, raw, threshold, course_true)
    points = [p for p in ways.positions(WAY_IN_EVERY_NM) if distance_nm(*p, *centre) <= MSA_RADIUS_NM]
    found = navfix.sector_safe_ft(airport.ident, centre, points, _variation(raw)) if points else None
    return highest if found is None else min(found, highest)


def safe_floor_ft(engine: Engine, raw: SimState) -> int:
    """The lowest level that may be given where the aircraft is: the minimum off-route altitude of the terrain below."""
    if not engine.navfix or "lat" not in raw:
        return 0
    return int(engine.navfix.grid_safe_ft(raw["lat"], raw["lon"]) or 0)


def _contact_word(faa: bool) -> str:
    return "radar contact" if faa else "identified"


def _fix_word(engine: Engine, fix: str, lat: float, lon: float) -> str:
    """A waypoint as spoken: a five-letter name as a word, a navaid by its name."""
    from .airways import spoken_coordinate

    coordinate = spoken_coordinate(fix)
    if coordinate:
        return coordinate
    if len(fix) <= 3:
        name = engine.navaids.name(fix, lat, lon) if engine.navaids else None
        return name or " ".join(say.PHONETIC[c] for c in fix if c in say.PHONETIC)
    if any(c.isdigit() for c in fix):
        return " ".join(say.PHONETIC[c] for c in fix.upper() if c in say.PHONETIC)  # "AA690" is spelled, not read as a word
    return fix.title()


# ---- clearance --------------------------------------------------------------


def standard_initial_ft(airport: Airport, faa: bool) -> int:
    """The initial altitude given with no departure procedure to say one. It is above the airport: at a field 5,500 ft
    high, 5,000 ft would be under the runway."""
    return max(5000 if faa else 6000, int(math.ceil((airport.elev_ft + 3000) / 1000) * 1000))


def climb_words(engine: Engine, feet: int, ident: str | None, faa: bool) -> str:
    """'climb and maintain five thousand' (FAA), 'climb altitude six thousand feet' (ICAO)."""
    return f"climb and maintain {_level(engine, feet, ident, faa)}" if faa else f"climb {_level(engine, feet, ident, faa)}"


def clearance(
    engine: Engine,
    airport: Airport,
    issue: Issue | None,
    raw: SimState,
    callsign: str,
    hello: str,
    faa: bool,
    atis_part: str,
    on_correct: str,
) -> Reply:
    """IFR clearance from the filed plan: destination, SID, initial altitude, squawk."""
    from .engine import Reply, _squawk

    flight, plan = engine.flight, engine.flight.plan
    assert plan is not None and plan.destination is not None, "cleared as filed: to the plan's destination"
    runway = engine._departure_runway(airport, issue, raw)  # the one asked for, else the plan's where the wind allows
    destination = engine.db.airport(plan.destination)
    where = destination.spoken_name if destination else say.spoken_callsign(plan.destination)
    sid, initial = _departure_from(engine, airport, runway, faa)
    flight.rules, flight.destination, flight.runway = "IFR", where, runway
    flight.squawk = flight.squawk if flight.squawk and flight.squawk not in ("1200", "7000") else _squawk(engine._rng)

    level = _level(engine, initial, airport.ident, faa)
    runway_part = f", runway {say.runway(runway)}" if runway else ""
    squawk = f"squawk {say.digits(flight.squawk)}"
    if sid:
        name = spoken_name(sid, engine.navaids, airport.lat, airport.lon)
        route = f"{name} departure, then as filed" if faa else f"{name} departure"
    else:
        route = "as filed"
    if faa:
        departure = engine._handoff(airport, "departure")
        frequency = f", departure frequency {departure[1]}" if departure else ""
        text = f"{callsign}, {hello}cleared to {where} airport, {route}{runway_part}, climb and maintain {level}{frequency}, {squawk}"
    else:
        joiner = " via the " if sid else " "
        text = f"{callsign}, {hello}cleared to {where}{joiner}{route}{runway_part}, climb {level}, {squawk}"
    return Reply(f"{text}{atis_part}", {"squawk": flight.squawk, "altitude": initial}, on_correct)


def _departure_from(engine: Engine, airport: Airport, runway: str | None, faa: bool) -> tuple[Procedure | None, int]:
    """The departure (SID) of a cleared flight from this runway, and the level it climbs to first."""
    flight, plan = engine.flight, engine.flight.plan
    assert plan is not None, "cleared as filed"
    sid = choose_sid(engine.procedures(airport.ident), runway, plan.route, plan.sid)
    # The initial climb is to the first level the SID holds the flight down to on the legs it will fly;
    # failing that, the SID's highest such restriction; failing that, a standard initial altitude.
    flown = sid.chain("SID", runway, route_fixes(plan.route)) if sid else []
    held = next((leg.altitude_ft for leg in flown if leg.altitude_ft and leg.alt_descr in ("", "@", "-", "B")), None)
    initial = held or (sid.top_altitude() if sid else None) or standard_initial_ft(airport, faa)
    if plan.cruise_ft:
        initial = min(initial, plan.cruise_ft)
    flight.sid, flight.cleared_ft, flight.clearance_runway = (sid.name if sid else None), initial, runway
    filed = filed_procedure(engine.procedures(airport.ident).sids, plan.route, plan.sid)
    flight.sid_note = ""
    if filed and runway and not filed.serves(runway):
        instead = f"{sid.name} was given instead" if sid else "none was given instead"
        flight.sid_note = f"The departure filed, {filed.name}, does not leave from runway {runway}: {instead}."
    fixes = route_fixes(plan.route)
    flight.sid_constraints = restrictions.build_sid(engine, sid, airport, runway, fixes) if sid else []
    flight.sid_fixes = restrictions.named_path(engine, sid, "SID", airport, runway, fixes) if sid else []
    track = [(lat, lon) for _, lat, lon in flight.sid_fixes]
    # Only the SID's own waypoints. A departure usually begins on a heading (runway heading, then a turn to
    # intercept): a straight line from the airport to the first waypoint is not where it goes.
    flight.sid_path = track
    return sid, initial


def reclear(engine: Engine, airport: Airport, runway: str, faa: bool) -> tuple[str, dict]:
    """What another departure runway changes in a clearance already given: (", amended clearance, the Testa two
    departure, climb and maintain five thousand", what to read back), or nothing when the departure and its first level
    are the same. A departure that does not leave from the new runway is not left standing."""
    flight = engine.flight
    if flight.rules != "IFR" or not flight.plan or not flight.clearance_runway or flight.clearance_runway == runway:
        return "", {}
    before = flight.sid, flight.cleared_ft
    sid, initial = _departure_from(engine, airport, runway, faa)
    if (flight.sid, initial) == before:
        return "", {}
    route = f"{spoken_name(sid, engine.navaids, airport.lat, airport.lon)} departure" if sid else "as filed"
    word = "amended clearance" if faa else "recleared"
    return f", {word}, {route}, {climb_words(engine, initial, airport.ident, faa)}", {"altitude": initial}


# ---- who is this controller to us -------------------------------------------


def role(engine: Engine, station: AnyStation, intent: Intent | None = None) -> str:
    """'departure', 'center' or 'arrival'."""
    if is_centre(station):
        return "center"
    flight, ident = engine.flight, station.airport.ident
    if intent is not None and intent.intent in ("inbound", "established"):
        return "arrival"
    if notower.on_its_own(flight):
        return "passing"  # its flight plan is closed: not an arrival to vector
    if flight.arrival and flight.arrival.airport == ident:
        return "arrival"
    plan = flight.plan
    if plan and plan.destination == ident and flight.origin_ident != ident:
        return "arrival"
    if flight.diverting and plan and plan.destination == ident:
        return "arrival"  # sent back to where it took off
    if flight.origin_ident == ident or flight.released_by == station.key:
        return "departure"  # from here, or released by it from a field nearby that has no controller
    if plan and plan.destination and plan.destination != ident and not flight.diverting and flight.rules != "VFR":
        # An instrument flight on its way somewhere else: this airport's radar controller is not its
        # approach controller, and does not vector it to land here because it checked in.
        return "passing"
    return "arrival"


def handle(
    engine: Engine,
    intent: Intent,
    station: AnyStation,
    issue: Issue | None,
    raw: SimState,
    variation: float,
    callsign: str,
    hello: str,
) -> Reply | None:
    """A pilot transmission on a departure, centre or approach frequency."""
    if bool(raw.get("on_ground", True)):
        return None
    if intent.intent == "cancel_ifr":
        return notower.cancel(engine, station, issue, raw, callsign, hello)
    if intent.intent == "request_clearance":
        cleared = notower.pick_up(engine, intent, station, raw, callsign, hello)
        if cleared is not None:
            return cleared
    if engine.flight.release_ends is not None and intent.intent in CHECK_IN:
        engine.flight.release_ends, hello = None, f"{station.callsign}, "  # "report airborne": seen on radar from here
    station, issue = notower.working(engine, station, issue, raw)
    part = role(engine, station, intent)
    flight = engine.flight
    if intent.flight_rules == "VFR" and flight.rules != "IFR" and flight.arrival and intent.intent in CHECK_IN:
        vfr.own_way(flight)  # "inbound V F R": no more vectors, whatever it was taken for until now
    visual = vfr.visual(flight, raw)
    reply: Reply | None
    by_sight = None  # what a visual flight is told by the controller of the airport it is coming to
    if visual and part == "arrival" and not flight.arrival and not is_centre(station):
        by_sight = vfr.on_radar(engine, intent, station, issue, raw, callsign, hello, _faa(station), _contact_word(_faa(station)))
    if by_sight is not None:
        reply = by_sight
    elif intent.intent == "report_leaving":
        from . import answers

        reply = answers.leave_frequency(engine, station, raw, callsign, hello, _faa(station))
    elif intent.intent == "request_direct":
        reply = _direct(engine, intent, station, raw, callsign, part)
    elif intent.intent == "request_weather":
        reply = weather_request(engine, station, issue, raw, variation, callsign, hello)
    elif intent.intent in ("request_deviation", "clear_of_weather"):
        reply = _deviation(engine, intent, callsign, part)
    elif intent.intent in ("request_flight_following", "cancel_flight_following"):
        reply = _flight_following(engine, intent, station, issue, callsign, hello)
    elif intent.intent == "request_transit" and station.airport and engine.flight.rules != "IFR":
        reply = vfr.transit(engine, intent, station, issue, raw, callsign, hello, _faa(station))
    elif intent.intent == "request_diversion":
        reply = divert(engine, intent, station, raw, variation, callsign, f"{hello}roger, ", hello)
    elif intent.intent == "request_reroute":
        reply = _reroute(engine, intent, station, raw, callsign, hello, part)
    elif intent.intent == "request_hold" and part != "arrival" and _may_hold(engine, station):
        reply = holding.en_route(engine, intent, station, raw, variation, callsign, hello)
    elif intent.intent == "cancel_hold" and engine.flight.hold:
        reply = holding.leave(engine, station, raw, callsign, f"{hello}roger, ")
    elif intent.intent == "request_speed":
        reply = speed_request(engine, intent, station, raw, callsign, hello)
    elif intent.intent == "request_vectors" and part != "arrival":
        reply = _center(engine, intent, station, raw, callsign, hello) if is_centre(station) else None
        reply = reply or _vectors_to_track(engine, station, raw, variation, callsign, hello, part)
    elif visual and part != "arrival" and intent.intent in CHECK_IN:
        reply = _visual_check_in(engine, station, callsign, hello)
    elif is_centre(station):
        reply = _center(engine, intent, station, raw, callsign, hello)
    elif part == "departure":
        reply = _departure(engine, intent, station, raw, callsign, hello)
    elif part == "passing":
        word = _contact_word(_faa(station))
        lead = f"{hello}{word}, " if hello else ""
        if intent.intent in ("request_climb", "request_descent"):
            reply = _level_request(engine, intent, station, raw, callsign, lead, _faa(station))
        elif intent.intent in CHECK_IN:
            reply = _reply(engine, f"{callsign}, {hello}{word}" if hello else f"{callsign}, roger")
        else:
            reply = None
    else:
        reply = _arrival(engine, intent, station, issue, raw, variation, callsign, hello)
    return _with_squawk_check(engine, reply, raw, hello)


def _visual_check_in(engine: Engine, station: AnyStation, callsign: str, hello: str) -> Reply:
    """A visual flight that calls a radar controller is given no levels to climb to: it is known to a controller that
    gives it a service, and asked what it wants by one that does not."""
    faa = _faa(station)
    if not hello:
        return _reply(engine, f"{callsign}, roger")
    word = _contact_word(faa) if engine.flight.following else "go ahead" if faa else "pass your message"
    return _reply(engine, f"{callsign}, {hello}{word}")


def _with_squawk_check(engine: Engine, reply: Reply | None, raw: SimState, hello: str) -> Reply | None:
    """On first contact, a radar controller who sees the wrong code says so."""
    flight, code = engine.flight, raw.get("squawk")
    if not reply or not reply.text or not hello or not flight.squawk or flight.squawk_asked or code is None:
        return reply
    if "squawk" in reply.expect:
        return reply  # the reply gives the code already (a radar service just started)
    if f"{int(code):04d}" == flight.squawk:
        return reply
    flight.squawk_asked = True
    reply.text += f", squawk {say.digits(flight.squawk)}"
    reply.expect = {**reply.expect, "squawk": flight.squawk}
    return reply


# ---- levels -----------------------------------------------------------------


def _next_level(current_cleared: float, feet: float, goal: int, size: int = STEP_FT, rest: int = 3000) -> int:
    """One step from where the aircraft is (or is cleared to) toward the goal. A step that would leave less than
    `rest` to the goal goes all the way: no separate clearance for the last sliver."""
    if goal > feet:
        step = math.ceil((max(current_cleared, feet) + size) / 1000) * 1000
        return int(step) if goal - step >= rest else goal
    step = math.floor((min(current_cleared, feet) - size) / 1000) * 1000
    return int(step) if step - goal >= rest else goal


def _descent_step_ft(engine: Engine, from_ft: float) -> int:
    """The size of the descent step given from this level: it differs from one clearance to the next, as it does
    with real controllers. Drawn from the flight's seed and the level, not from the engine's sequence, so that a
    replayed flight gets the same step and nothing drawn after it (a stand, a squawk) changes."""
    return random.Random(f"{engine.seed}:{round(from_ft / 1000)}").choice(DESCENT_STEPS_FT)


def _level_request(
    engine: Engine,
    intent: Intent,
    station: AnyStation,
    raw: SimState,
    callsign: str,
    lead: str,
    faa: bool,
    floor: int = 0,
    ceiling: int = 45000,
) -> Reply:
    """'Request higher', 'request flight level three eight zero': the level asked for (or two thousand feet either way)
    when it is above the terrain and within what this controller works, else 'unable' and the level to keep."""
    flight, feet = engine.flight, _feet(raw)
    ident = station.airport.ident if station.airport else None
    if flight.rules == "VFR" or (flight.rules != "IFR" and not flight.plan):
        # A visual flight is not assigned levels outside controlled airspace: its altitude is its own.
        word = "altitude" if faa else "level"
        return _reply(engine, f"{callsign}, {lead}{word} at your discretion, maintain V F R")
    cleared = flight.cleared_ft if flight.cleared_ft is not None else int(round(feet / 1000) * 1000)
    step = 2000 if intent.intent == "request_climb" else -2000
    target = int(intent.altitude) if intent.altitude else cleared + step
    lowest = max(floor, int(math.ceil(safe_floor_ft(engine, raw) / 1000) * 1000), 2000)
    keep = f"maintain {_level(engine, cleared, ident, faa)}"
    if abs(target - cleared) < 100:
        return _reply(engine, f"{callsign}, {lead}{keep}")
    if target > ceiling:
        return _reply(engine, f"{callsign}, {lead}unable higher, {keep}")
    if target < lowest:
        if lowest >= cleared - 100:
            return _reply(engine, f"{callsign}, {lead}unable lower, {keep}")
        target = lowest
    flight.cleared_ft = target
    # The verb is from where the aircraft is, not from the level it was cleared to: a climbing aircraft asking for
    # lower is still climbing, to a lower level.
    if target > feet + 200:
        verb = "climb and maintain" if faa else "climb"
        restrictions.climb_through(flight, target)
    elif target < feet - 200:
        verb = "descend and maintain" if faa else "descend"
    else:
        verb = "maintain"
    tail = _pressure_with(engine, station, target, faa, raw) if target < feet - 200 else ""
    return _reply(engine, f"{callsign}, {lead}{verb} {_level(engine, target, ident, faa)}{tail}", {"altitude": target})


def _pressure_with(engine: Engine, station: AnyStation, target: int, faa: bool, raw: SimState) -> str:
    """', Q N H one zero one three' with a descent to an altitude, once: the pressure the pilot now needs."""
    from .answers import destination, weather_at

    flight, arrival = engine.flight, engine.flight.arrival
    airport = station.airport or destination(engine)
    if airport is None or target > _transition_ft(engine, airport.ident, faa):
        return ""
    if (arrival and arrival.qnh_given) or flight.qnh_told:
        return ""
    weather = weather_at(engine, airport, raw)
    if weather is None:
        return ""
    flight.qnh_told = True
    if arrival:
        arrival.qnh_given = True
    return f", {_sentences(atis_text._pressure(weather, faa))}"


AT_LEVEL_FT = 300  # nearer its level than this, an aircraft is at it: what an altimeter and a transponder differ by


def _climb(engine: Engine, target: int, ident: str | None, faa: bool, callsign: str, lead: str) -> Reply:
    engine.flight.cleared_ft, engine.flight.via_arrival, engine.flight.descent_discretion = target, False, False
    verb = "climb and maintain" if faa else "climb"
    feet = _feet(engine.last_raw) if engine.last_raw else None
    if feet is not None and feet > target + AT_LEVEL_FT:  # above it already: it stays where it is
        target, verb = round(feet / 1000) * 1000, "maintain"
        engine.flight.cleared_ft = target
    elif feet is not None and abs(target - feet) <= AT_LEVEL_FT:
        verb = "maintain"  # there already: an aircraft that checks in level at its cruise is not told to climb to it
    restrictions.climb_through(engine.flight, target)
    return _reply(engine, f"{callsign}, {lead}{verb} {_level(engine, target, ident, faa)}", {"altitude": target})


def _destination_pressure(engine: Engine, ident: str | None, target: int, faa: bool) -> str:
    """', Q N H one zero zero niner' with the first descent to an altitude, from the destination's own weather report."""
    flight, raw = engine.flight, engine.last_raw
    if not ident or flight.qnh_told or not engine.metars or raw.get("wx_source") != 1:
        return ""
    airport = engine.db.airport(ident)
    if airport is None or target > _transition_ft(engine, ident, faa):
        return ""
    reported = engine.metars.weather(ident, airport.elev_ft)
    if not reported:
        return ""
    flight.qnh_told = True
    return f", {_sentences(atis_text._pressure(reported, faa))}"


def _descend(
    engine: Engine, target: int, ident: str | None, faa: bool, callsign: str, lead: str, tail: str = "", discretion: bool = False
) -> Reply:
    flight = engine.flight
    flight.cleared_ft, flight.descent_given = target, True
    flight.descent_discretion, flight.via_arrival = discretion, False  # a level of the controller's own ends a "descend via"
    tail = f"{_destination_pressure(engine, ident, target, faa)}{tail}"
    verb = _descend_verb(faa, discretion)
    return _reply(engine, f"{callsign}, {lead}{verb} {_level(engine, target, ident, faa)}{tail}", {"altitude": target})


def _level_by(engine: Engine, limit: restrictions.Constraint) -> str:
    """', level by Inpip, speed two five zero knots or less at Inpip'."""
    word = _fix_word(engine, limit.fix, limit.lat, limit.lon)
    return f", level by {word}" + (f", speed {say.digits(limit.speed_kt)} knots or less at {word}" if limit.speed_kt else "")


def _descend_verb(faa: bool, discretion: bool) -> str:
    if discretion:
        return "descend at pilot's discretion, maintain" if faa else "when ready, descend"
    return "descend and maintain" if faa else "descend"


def _via(engine: Engine, raw: SimState, destination: Airport | None) -> tuple[Procedure, int] | None:
    """The arrival and the altitude a "descend via" would clear down to, or None when it cannot be given."""
    plan = engine.flight.plan
    if not destination or not plan or "lat" not in raw:
        return None
    star = _star(engine, destination)
    if not star:
        return None
    bottom = restrictions.bottom_ft(engine, star, destination, _star_runway(engine), route_fixes(plan.route), raw)
    if bottom is None or bottom >= _feet(raw) - 500 or bottom < safe_floor_ft(engine, raw) - 100:
        return None
    return star, bottom


def _descend_via(engine: Engine, raw: SimState, callsign: str, lead: str, faa: bool, destination: Airport | None) -> Reply | None:
    """'Descend via the Blfrg three arrival': down the arrival to the lowest altitude it publishes ahead, every
    restriction on the way the pilot's to meet and the start of the descent the pilot's to choose. Elsewhere than
    under the FAA the level is said too ("descend via the Inpip one Echo arrival, flight level seven zero").

    None when there is nothing to descend via: no arrival, none of its waypoints ahead has a published altitude, the
    aircraft is already down to it, or that altitude is below what the terrain allows where the aircraft is now (a
    level must be safe where it is given: the arrival's own altitudes on the way are not all in the sim's data)."""
    flight = engine.flight
    via = _via(engine, raw, destination)
    if via is None or destination is None:
        return None
    star, bottom = via
    for constraint in flight.constraints or []:
        if not constraint.passed and not constraint.issued:
            # Given with the clearance, all of them: none is said again, and one crossed too high or too fast is.
            constraint.issued, constraint.notice_nm = True, constraint.miles(raw)
    flight.cleared_ft, flight.descent_given, flight.descent_discretion, flight.via_arrival = bottom, True, True, True
    flight.star = star.name
    name = spoken_name(star, engine.navaids, destination.lat, destination.lon)
    level = "" if faa else f", {_level(engine, bottom, destination.ident, faa)}"
    level += _for_runway(engine, destination)
    pressure = _destination_pressure(engine, destination.ident, bottom, faa)
    # Under the FAA no level is said, so there is none to read back: the arrival is.
    expect: dict = {"via": star.name} if faa else {"altitude": bottom}
    return _reply(engine, f"{callsign}, {lead}descend via the {name} arrival{level}{pressure}", expect)


def _climb_goal(engine: Engine) -> int:
    """How high the departure controller climbs the flight."""
    plan = engine.flight.plan
    cruise = plan.cruise_ft if plan else None
    return min(cruise, DEPARTURE_TOP_FT) if cruise else DEPARTURE_TOP_FT


def _near_cleared(engine: Engine, raw: SimState) -> bool:
    """Near enough to its level for the next one to be given, and not a pilot who was just unable to take one."""
    cleared = engine.flight.cleared_ft
    if cleared is None or engine.now() < engine.flight.level_held_until:
        return False
    return abs(_feet(raw) - cleared) <= NEXT_STEP_WITHIN_FT


# ---- departure and en-route -------------------------------------------------


def _departure(engine: Engine, intent: Intent, station: AirportStation, raw: SimState, callsign: str, hello: str) -> Reply | None:
    flight = engine.flight
    faa = uses_faa_style(station.airport.ident)
    top = _climb_goal(engine)
    lead = f"{hello}{_contact_word(faa)}, " if hello else ""
    if intent.intent == "request_descent" or (intent.intent == "request_climb" and intent.altitude and intent.altitude <= top):
        return _level_request(engine, intent, station, raw, callsign, lead, faa, ceiling=top)
    if intent.intent not in (*CHECK_IN, "request_climb"):
        return None
    if flight.cleared_ft and flight.cleared_ft >= top:
        if intent.intent == "request_climb":
            return _reply(engine, f"{callsign}, {lead}unable higher, maintain {_level(engine, flight.cleared_ft, None, faa)}")
        # A check-in with nothing new to give is still answered: silence here went to the free-form fallback.
        return _reply(engine, f"{callsign}, {hello}{_contact_word(faa)}" if hello else f"{callsign}, roger")
    target = _next_level(flight.cleared_ft or 0, _feet(raw), top)
    return _climb(engine, target, station.airport.ident, faa, callsign, lead)


def _extra_track_nm(engine: Engine, destination: Airport) -> float:
    """How many miles more than the straight line the arrival takes over the last TRACK_FROM_NM miles to the runway:
    along the STAR from where it comes within that distance of the airport, then round the pattern to the runway
    the plan names (straight to the airport when it names none). Nothing without a STAR, and nothing for one that
    ends further out: where such a flight will be turned is not known yet."""
    if not engine.flight.plan:
        return 0.0
    _star(engine, destination)
    path = engine.flight.star_path
    if not path:
        return 0.0
    runway = engine._planned_runway(destination, "arrival")
    threshold: tuple[float, float] | None = None
    course: float | None = None
    if runway:
        course = next(heading for rw in destination.runways for ident, heading in rw.ends() if ident == runway)
        threshold = engine._threshold(destination, runway)
    found = arrivalplan.counted(path, (destination.lat, destination.lon), TRACK_FROM_NM, threshold, course, FINAL_NM)
    if found is None:
        return 0.0
    legs, straight = found
    return max(arrivalplan.miles(legs) - straight, 0.0)


def _descent_target(engine: Engine, destination: Airport | None, raw: SimState | None = None, track: bool = True) -> int:
    """The level to be at when handed to approach: about 9000 ft above where the approach is joined, higher for an
    arrival that still has a long way round to fly from there (not counted without `track`), and never below the
    minimum off-route altitude of the terrain being crossed."""
    return _above_terrain(engine, destination, raw, _clear_target(engine, destination, track))


def _clear_target(engine: Engine, destination: Airport | None, track: bool = True) -> int:
    """`_descent_target` where no terrain is in the way."""
    platform = 3000 + (destination.elev_ft if destination else 0)
    # To approach at 45 miles: 9000 ft above the platform. To a tower at 25: lower, or it cannot get down.
    to_approach = not destination or engine._handoff(destination, "approach")
    target = platform + (9000 if to_approach else 4000)
    if track and destination and to_approach:
        higher = min(HIGHER_AT_MOST_FT, HIGHER_FT_PER_TRACK_NM * _extra_track_nm(engine, destination))
        target = math.ceil(target / 1000) * 1000 + round(higher / 1000) * 1000
    return int(math.ceil(target / 1000) * 1000)


def _above_terrain(engine: Engine, destination: Airport | None, raw: SimState | None, target: float) -> int:
    """`target` raised to the minimum off-route altitude at the destination and where the aircraft is, in thousands."""
    if engine.navfix:
        cells = [(destination.lat, destination.lon)] if destination else []
        if raw and "lat" in raw:
            cells.append((raw["lat"], raw["lon"]))
        target = max([target, *(engine.navfix.grid_safe_ft(*cell) or 0 for cell in cells)])
    return int(math.ceil(target / 1000) * 1000)


def _handoff_level(engine: Engine, destination: Airport | None, raw: SimState | None = None) -> int:
    """The level the centre clears an arrival down to, to be handed to approach at. In the contiguous United States
    the measured one (see US_HANDOFF_FT); elsewhere the level the descent is timed for."""
    if not destination or not destination.ident.startswith("K") or len(destination.ident) != 4:
        return _descent_target(engine, destination, raw)
    if not engine._handoff(destination, "approach"):
        return _descent_target(engine, destination, raw)
    level = max(US_HANDOFF_FT, round((destination.elev_ft + US_HANDOFF_ABOVE_FT) / 1000) * 1000)
    return _above_terrain(engine, destination, raw, level)


def _star(engine: Engine, destination: Airport) -> Procedure | None:
    """Choose the STAR and place its level restrictions, once."""
    flight, plan = engine.flight, engine.flight.plan
    if flight.constraints is None:
        star = choose_star(engine.procedures(destination.ident), plan.route, plan.star) if plan else None
        flight.star_procedure = star
        fixes = route_fixes(plan.route) if plan else []
        runway = plan.arrival_runway if plan else None
        flight.constraints = restrictions.build(engine, star, destination, runway, fixes) if star else []
        flight.star_fixes = restrictions.named_path(engine, star, "STAR", destination, runway, fixes) if star else []
        flight.star_path = [(lat, lon) for _, lat, lon in flight.star_fixes]
    return flight.star_procedure


def _star_in_use(engine: Engine, destination: Airport, raw: SimState) -> None:
    """The arrival (STAR), and until the pilot has been told it, the one for the runway in use there: where the one
    filed is published for other runways only, the one from the same waypoint that leads to this one. Said with the
    first descent, a hundred miles out, it is flown as any other; found out by approach, forty miles from landing on
    another runway, the flight was turned off its arrival instead (Lulea, whose arrivals are for one runway each)."""
    from . import answers

    flight = engine.flight
    star = _star(engine, destination)
    if star is None or flight.star or flight.star_runway:
        return
    if flight.star_looked_at is not None and engine.now() - flight.star_looked_at < STAR_LOOKED_AT_S:
        return
    flight.star_looked_at = engine.now()
    active = answers.runways_at(engine, destination, None, raw)
    if not active:
        return
    runway = answers.landing_runway(engine, destination, active, answers.weather_at(engine, destination, raw))
    if not star.leads_to(runway):
        _star_to_runway(engine, destination, runway)


def _announce_star(engine: Engine, destination: Airport) -> str:
    """', Inpip one Echo arrival', the first time a descent is given."""
    flight = engine.flight
    star = _star(engine, destination)
    if not star or flight.star:
        return ""
    flight.star = star.name
    return f", {spoken_name(star, engine.navaids, destination.lat, destination.lon)} arrival{_for_runway(engine, destination)}"


def _filed_star(engine: Engine, destination: Airport) -> Procedure | None:
    """The arrival as the plan has it, whatever runway is in use."""
    plan = engine.flight.plan
    return choose_star(engine.procedures(destination.ident), plan.route, plan.star) if plan else None


def _for_runway(engine: Engine, destination: Airport) -> str:
    """', expect runway three two' after an arrival that is not the one filed: why it is another."""
    flight = engine.flight
    filed = _filed_star(engine, destination)
    other = filed is not None and flight.star_procedure is not None and filed.name != flight.star_procedure.name
    return f", expect runway {say.runway(flight.star_runway)}" if other and flight.star_runway else ""


def _new_star(engine: Engine, airport: Airport) -> str:
    """'cleared Gosdi one Tango arrival, ' when the arrival is not the one the pilot was told, or filed if it was told
    none: for another runway than that one is. First direct to where it is joined, when it does not begin ahead."""
    flight = engine.flight
    star = flight.star_procedure
    filed = _filed_star(engine, airport)
    told = flight.star or (filed.name if filed else None)
    if star is None or star.name == told:
        return ""
    flight.star = star.name
    name = spoken_name(star, engine.navaids, airport.lat, airport.lon)
    at = next((each for each in flight.star_fixes if each[0] == flight.direct_to), None)
    direct = f"{'proceed' if uses_faa_style(airport.ident) else 'route'} direct {_fix_word(engine, *at)}, " if at else ""
    return f"{direct}cleared {name} arrival, "


def _descent(
    engine: Engine, station: CenterStation, raw: SimState, callsign: str, lead: str, faa: bool, discretion: bool = False
) -> Reply | None:
    """The first descent clearance from the centre, with the arrival. `discretion`: given earlier than the descent
    needs, so the pilot starts down when ready."""
    flight, plan = engine.flight, engine.flight.plan
    destination = engine.db.airport(plan.destination) if plan and plan.destination else None
    goal = _handoff_level(engine, destination, raw)
    if goal >= _feet(raw) - 500:
        return None
    target = _next_level(_feet(raw), _feet(raw), goal, _descent_step_ft(engine, _feet(raw)), DESCENT_REST_FT)
    tail = _announce_star(engine, destination) if destination and plan else ""
    del flight
    return _descend(engine, target, destination.ident if destination else None, faa, callsign, lead, tail, discretion)


def _oceanic(engine: Engine, intent: Intent, station: CenterStation, raw: SimState, callsign: str, hello: str) -> Reply | None:
    """Oceanic airspace has no radar: the controller takes position reports and clears levels, nothing else."""
    from .airways import next_ahead

    flight = engine.flight
    feet = _feet(raw)
    ahead = next_ahead(engine.route(), raw["lat"], raw["lon"]) if "lat" in raw else None
    report = f", report {_fix_word(engine, ahead, raw['lat'], raw['lon'])}" if ahead else ""
    if intent.intent in ("request_climb", "request_descent"):
        step = 2000 if intent.intent == "request_climb" else -2000
        target = int(intent.altitude) if intent.altitude else int(flight.cleared_ft or round(feet / 1000) * 1000) + step
        climbing = target > feet
        if not 20000 <= target <= 45000 or abs(target - feet) < 500:
            return _reply(engine, f"{callsign}, {hello}unable, maintain {say.level(flight.cleared_ft or feet, 0)}")
        flight.cleared_ft = target
        verb = "climb" if climbing else "descend"
        return _reply(engine, f"{callsign}, {hello}{verb} {say.level(target, 0)}, report reaching", {"altitude": target})
    if intent.intent in CHECK_IN:
        level = say.level(flight.cleared_ft or round(feet / 1000) * 1000, 0)
        return _reply(engine, f"{callsign}, {hello}roger, maintain {level}{report}")
    return None


def _capped_by_arrival(
    engine: Engine, intent: Intent, destination: Airport | None, raw: SimState, callsign: str, lead: str, faa: bool
) -> Reply | None:
    """'Request higher' with the arrival's next restriction close ahead and below the level asked for: the climb
    would be turned into a descent within minutes. Refused, with the restriction as the reason."""
    flight, plan = engine.flight, engine.flight.plan
    if not destination or not plan or "lat" not in raw:
        return None
    feet = _feet(raw)
    cleared = flight.cleared_ft if flight.cleared_ft is not None else int(round(feet / 1000) * 1000)
    cruise = plan.cruise_ft or 0
    wanted = int(intent.altitude) if intent.altitude else (cruise if cruise > max(cleared, feet) else cleared + 2000)
    if wanted <= cleared:
        return None  # not a climb
    _star(engine, destination)
    for limit in flight.constraints or []:
        top = limit.top_ft or limit.altitude_ft  # a window's upper limit: higher than the level given, but allowed
        if limit.passed or not limit.upper or top >= wanted:
            continue
        if limit.miles(raw) > (wanted - top) / 300 + restrictions.RUN_IN_NM + HIGHER_ROOM_NM:
            return None  # far enough off for the higher level to be worth having; the ones after it are further
        word = _fix_word(engine, limit.fix, limit.lat, limit.lon)
        by = f"you need to be at {_level(engine, top, destination.ident, faa)} by {word}"
        keep = f"maintain {_level(engine, cleared, destination.ident, faa)}"
        return _reply(engine, f"{callsign}, {lead}unable higher, {by}, {keep}")
    return None


def _center(engine: Engine, intent: Intent, station: CenterStation, raw: SimState, callsign: str, hello: str) -> Reply | None:
    flight, plan = engine.flight, engine.flight.plan
    if station.center.oceanic:
        return _oceanic(engine, intent, station, raw, callsign, hello)
    faa = _centre_faa(station)
    cruise = plan.cruise_ft if plan else None
    lead = f"{hello}{_contact_word(faa)}, " if hello else ""
    destination = engine.db.airport(plan.destination) if plan and plan.destination else None
    near = (
        destination
        and "lat" in raw
        and distance_nm(raw["lat"], raw["lon"], destination.lat, destination.lon) <= _handoff_nm(engine, destination)
    )
    if (
        destination
        and near
        and flight.arrival is None
        and (flight.told_approach or intent.intent in CHECK_IN)
        and intent.intent in TO_APPROACH
    ):
        # Close in and still on a centre: whatever is asked, the answer is approach's to give.
        return _to_approach(engine, station, destination, raw, callsign, lead)
    if intent.intent == "request_visual" or (intent.intent == "request_approach" and intent.approach == "visual"):
        return _visual_later(engine, destination, raw, callsign, lead)
    if intent.intent == "request_approach":
        from . import answers

        return answers.approach_preference(engine, intent, station, raw, callsign, lead, faa)
    if intent.intent == "request_descent":
        if intent.via_arrival or (flight.via_arrival and not intent.altitude):
            # Asked for by name, or asked again once cleared: the arrival, not a level of the controller's own.
            via = _descend_via(engine, raw, callsign, lead, faa, destination)
            if via:
                return via
            if intent.via_arrival:
                lead = f"{lead}unable descend via, "  # nothing published to descend via: the controller's own descent
        if intent.altitude and intent.altitude < _feet(raw) - 500:
            # A level the pilot asks for is checked against the terrain like any other.
            wanted, floor = int(intent.altitude), int(math.ceil(safe_floor_ft(engine, raw) / 1000) * 1000)
            if wanted >= floor:
                return _descend(engine, wanted, None, faa, callsign, lead)
            low = _level(engine, floor, None, faa)
            if floor >= _feet(raw) - 500:
                return _reply(engine, f"{callsign}, {lead}unable lower, the minimum safe altitude in your area is {low}")
            return _descend(engine, floor, None, faa, callsign, f"{lead}unable {_level(engine, wanted, None, faa)} due terrain, ")
        if flight.descent_given and flight.cleared_ft is not None and flight.cleared_ft < _feet(raw) - 500:
            # Already cleared down and not there yet: the same level again, not a new one worked out from here.
            # Given at the pilot's discretion, it still is: asking does not turn it into "start down now". And where it
            # is to be reached by a waypoint, it still is: said without, the waypoint was no longer part of it.
            level = _level(engine, flight.cleared_ft, destination.ident if destination else None, faa)
            verb = _descend_verb(faa, flight.descent_discretion)
            waiting = [c for c in flight.constraints or [] if c.issued and not (c.passed or c.covered)]
            by = next((_level_by(engine, c) for c in waiting if c.altitude_ft == flight.cleared_ft), "")
            return _reply(engine, f"{callsign}, {lead}{verb} {level}{by}", {"altitude": flight.cleared_ft})
        return _descent(engine, station, raw, callsign, lead, faa) or _level_request(
            engine, intent, station, raw, callsign, lead, faa
        )
    if intent.intent == "request_climb":
        capped = _capped_by_arrival(engine, intent, destination, raw, callsign, lead, faa)
        if capped:
            return capped
        target = int(intent.altitude) if intent.altitude else cruise
        if target and target <= 45000 and target > _feet(raw) and target > (flight.cleared_ft or 0):
            flight.descent_given = False
            return _climb(engine, target, None, faa, callsign, lead)
        return _level_request(engine, intent, station, raw, callsign, lead, faa)
    if intent.intent not in CHECK_IN:
        return None
    if not flight.descent_given and cruise and (flight.cleared_ft or 0) < cruise and _in_airspace(station, raw):
        return _climb(engine, _next_level(flight.cleared_ft or 0, _feet(raw), cruise), None, faa, callsign, lead)
    # A check-in with nothing new to give is still answered: silence here went to the free-form fallback.
    return _reply(engine, f"{callsign}, {hello}{_contact_word(faa)}" if hello else f"{callsign}, roger")


def _visual_later(engine: Engine, destination: Airport | None, raw: SimState, callsign: str, lead: str) -> Reply | None:
    """'Request the visual approach' of a centre: it is approach's to clear, and is passed on to it. Not where the
    weather at the airport rules one out."""
    from . import answers

    if destination is None:
        return None
    weather = answers.weather_at(engine, destination, raw)
    if weather is not None and not visual_weather(weather):
        expected = answers.expected_approach(engine, destination, None, raw)
        tail = f", expect {expected}" if expected else ""
        return _reply(engine, f"{callsign}, {lead}unable visual approach due weather at {destination.spoken_name}{tail}")
    engine.flight.requested_approach, engine.flight.requested_variant = "visual", None
    return _reply(engine, f"{callsign}, {lead}roger, visual approach request passed to approach")


def visual_weather(weather: Weather) -> bool:
    """Whether this weather allows a visual approach."""
    return _good_enough(weather, VISUAL_VISIBILITY_SM, VISUAL_CEILING_FT)


def _may_hold(engine: Engine, station: AnyStation) -> bool:
    """Whether a hold on the way is this controller's to give: not over the ocean, and not to a visual flight."""
    return engine.flight.rules != "VFR" and not oceanic(station)


def _reroute(
    engine: Engine, intent: Intent, station: AnyStation, raw: SimState, callsign: str, hello: str, part: str
) -> Reply | None:
    """A new route, on the way only: an aircraft being brought in to land is flown on vectors."""
    from . import reroute

    if part == "arrival" or not engine.flight.plan or oceanic(station):
        return None
    if engine.flight.told_approach:
        return _reply(engine, f"{callsign}, {hello}unable, expect vectors from approach")
    return reroute.new_route(engine, intent, station, raw, callsign, hello)


def _direct(engine: Engine, intent: Intent, station: AnyStation, raw: SimState, callsign: str, part: str) -> Reply | None:
    """'Request direct BIBAX': granted for a waypoint on the filed route, or one near it, outside radar vectors."""
    flight, plan = engine.flight, engine.flight.plan
    fix = (intent.fix or "").upper()
    known = set(route_fixes(plan.route)) | {name for name, _, _ in engine.route()} if plan else set()
    if plan and fix and fix not in known and part != "arrival" and not flight.told_approach and flight.rules != "VFR":
        from . import reroute

        return None if oceanic(station) else reroute.direct(engine, intent, station, raw, callsign)
    if not plan or not fix or fix not in known:
        return None
    if part == "arrival" and flight.arrival and flight.arrival.stage in ("downwind", "base", "intercept"):
        return _reply(engine, f"{callsign}, unable direct, continue present heading")
    if _passed(engine, fix, raw):
        word = _fix_word(engine, fix, raw["lat"], raw["lon"])
        return _reply(engine, f"{callsign}, unable direct {word}, it is behind you on your route, say intentions")
    flight.direct_to, flight.heading_assigned, flight.hold = fix, None, None
    return _reply(engine, f"{callsign}, route direct {_fix_word(engine, fix, raw.get('lat', 0.0), raw.get('lon', 0.0))}")


def _passed(engine: Engine, fix: str, raw: SimState) -> bool:
    """Whether a waypoint of the route has been flown past: before the next one ahead, and behind the aircraft."""
    from .airways import next_point

    points, heading = engine.route(), raw.get("heading_true")
    index = next((i for i, point in enumerate(points) if point[0] == fix), None)
    if index is None or "lat" not in raw or heading is None:
        return False
    ahead = next_point(points, raw["lat"], raw["lon"])
    if ahead is not None and ahead in points and points.index(ahead) <= index:
        return False
    return _apart(bearing(raw["lat"], raw["lon"], *points[index][1:3]), heading) > 90


# ---- weather ----------------------------------------------------------------


def _sentences(*parts: str) -> str:
    """ATIS sentences as one radio phrase: lower case, commas instead of full stops."""

    def soften(part: str) -> str:
        part = part.rstrip(".")
        return part[0].lower() + part[1:] if part[1:2].islower() else part  # "Q N H" stays as it is

    return ", ".join(soften(part) for part in parts if part)


def weather_request(
    engine: Engine, station: AnyStation, issue: Issue | None, raw: SimState, variation: float, callsign: str, hello: str
) -> Reply | None:
    """Wind and pressure at this controller's airport, or the destination's weather from a centre."""
    if station.airport and issue:
        faa = uses_faa_style(station.airport.ident)
        wind = engine._wind(issue, variation, faa)
        return _reply(engine, f"{callsign}, {hello}{wind}, {engine._pressure(issue, faa)[0]}")
    plan = engine.flight.plan
    destination = engine.db.airport(plan.destination) if plan and plan.destination else None
    from .answers import weather_at

    reported = weather_at(engine, destination, raw) if destination else None
    if not reported or not destination:
        return None
    faa = uses_faa_style(destination.ident)
    summary = _sentences(
        atis_text._wind(reported, variation),
        atis_text._visibility(reported, faa),
        "Thunderstorm" if reported.thunderstorm else "",
        atis_text._clouds(reported, faa),
        atis_text._pressure(reported, faa),
    )
    return _reply(engine, f"{callsign}, {hello}{destination.spoken_name} weather, {summary}")


def _deviation(engine: Engine, intent: Intent, callsign: str, part: str) -> Reply | None:
    """Leaving the cleared track to go around weather, and coming back."""
    flight = engine.flight
    if intent.intent == "clear_of_weather":
        if not flight.deviating:
            return None
        flight.deviating = False
        direct = f" direct {flight.direct_to.title()}" if flight.direct_to else ""
        return _reply(engine, f"{callsign}, roger, resume own navigation{direct}")
    if part == "arrival" and flight.arrival and flight.arrival.stage in ("base", "intercept"):
        return _reply(engine, f"{callsign}, unable, continue present heading")
    flight.deviating = True
    side = f"{intent.direction} of track" if intent.direction else "left or right of track"
    return _reply(engine, f"{callsign}, deviation {side} approved, report clear of weather")


def _flight_following(
    engine: Engine, intent: Intent, station: AnyStation, issue: Issue | None, callsign: str, hello: str
) -> Reply | None:
    """Radar service for a VFR flight: a code, identification, and traffic calls from then on."""

    flight = engine.flight
    faa = _faa(station)
    if intent.intent == "cancel_flight_following":
        if not flight.following:
            return None
        flight.following = False
        code = "1200" if faa else "7000"
        flight.squawk = code
        return _reply(engine, f"{callsign}, radar service terminated, squawk {say.digits(code)}, frequency change approved")
    if flight.rules == "IFR":
        return None
    ident = station.center.facility if is_centre(station) else station.airport.ident
    return vfr.radar_service(engine, intent, station, issue, callsign, hello, faa, ident)


# ---- arrival: vectors and the approach clearance ----------------------------


def _setup_arrival(engine: Engine, station: AirportStation, issue: Issue | None, raw: SimState, intent: Intent) -> Arrival | None:
    flight, airport = engine.flight, station.airport
    active = engine.active_runways(airport, issue)
    if not active:
        return None
    planned = engine._planned_runway(airport, "arrival")
    runway: str | None
    if engine.requested_runway(airport, issue):
        runway = engine.requested_runway(airport, issue)
    elif planned in (split_runways(active)[0] if isinstance(active, RunwaysInUse) else active):
        runway = planned  # the plan's, when it is one of those landing: with a real ATIS, not one that only departs
    else:
        runway = engine._landing_runway(airport, issue, raw, intent)
    assert runway is not None, "one of those in use, at the least"
    procedures = engine.procedures(airport.ident)
    wanted, fixes = flight.requested_approach, arrival_fixes(engine, airport, runway)
    in_use = atis_text.real_approach(airport.ident, runway)
    approach = given_approach(procedures, runway, wanted, flight.requested_variant, in_use, fixes)
    flown = runway
    unavailable = False
    visual = wanted == "visual" and _weather_allows(issue, VISUAL_VISIBILITY_SM, VISUAL_CEILING_FT)
    if visual:
        approach = None  # asked of the centre, which passed it on
    elif approach is None:
        # No approach to the runway in use. In order: circle from another runway's approach if the weather
        # allows circling; land straight in from that approach if the tailwind is acceptable; a visual
        # approach if the weather allows one; otherwise there is no way in, and the pilot is told so.
        others = [ident for rw in airport.runways for ident, _ in rw.ends() if ident != runway]
        other = circling_approach(procedures, others)
        if other and _weather_allows(issue, CIRCLING_VISIBILITY_SM, CIRCLING_CEILING_FT):
            approach, flown = other, other.runway
        elif other and _tailwind_kt(airport, other.runway, issue) <= MAX_TAILWIND_KT:
            approach, flown, runway = other, other.runway, other.runway
        elif issue is not None and not _weather_allows(issue, VISUAL_VISIBILITY_SM, VISUAL_CEILING_FT):
            unavailable = True
    course = next(heading for rw in airport.runways for ident, heading in rw.ends() if ident == flown)
    rank = engine._rng.choice(range(len(JOIN_NM[0])))
    if flight.emergency:
        rank = 0  # the shortest final there is
    ahead = _on_final_ahead(engine, raw, airport, flown)
    threshold = engine._threshold(airport, flown)
    safe = _safe_ft(engine, airport, raw, threshold, course)
    platform, final_nm = _fit_final(engine, approach, airport, threshold, course, rank, ahead, safe)
    flight.runway, flight.diverting = runway, False
    flight.arrival = Arrival(
        airport.ident, runway, approach.spoken if approach else "visual", platform, course, threshold,
        final_nm=final_nm, join_rank=rank, ahead=ahead,
        approach_runway=flown if flown != runway else None,
        missed_ft=approach.missed_ft if approach else None, go_arounds=flight.go_arounds, unavailable=unavailable,
        procedure=approach, variant=approach.variant if approach else None,
        pace=speeds.pace(engine.seed, airport.ident, runway, flight.go_arounds), speed_free=bool(flight.emergency),
    )  # fmt: skip
    return flight.arrival


def _platform(approach: Approach | None, airport: Airport, safe: float = 0) -> int:
    """The altitude final is joined at: the approach's own, else 3,000 ft above the airport, but then no lower than
    the minimum sector altitude `safe` (nothing published says lower is safe). Never less than 1,500 ft above the
    airport: procedure data that does not match the airport's elevation would put the flight in the ground."""
    floor = int(math.ceil((airport.elev_ft + 1500) / 100) * 100)
    if approach and approach.platform_ft:
        return max(approach.platform_ft, floor)
    return max(int(math.ceil((airport.elev_ft + 3000) / 500) * 500), int(math.ceil(safe / 100) * 100))


def _published_ft(
    engine: Engine,
    approach: Approach | None,
    airport: Airport,
    threshold: tuple[float, float],
    course_true: float,
    final_nm: float,
) -> int | None:
    """The altitude the approach publishes for final joined `final_nm` out: the highest of the one at its final
    approach fix and those at the fixes of its final segment the aircraft still has to cross from there.

    A fix on the final approach course further out than the joining point is behind an aircraft turned onto final
    inside it, and its altitude with it. Such a step is published for aircraft flying the whole procedure: 4,000 ft
    13 miles out at New Orleans 11, where the glide path is met at 2,000. A fix away from the course (an approach that
    curves in) counts wherever it is: nothing says a straight final is clear of what it was published for. None when
    the approach names no altitude at its final approach fix, or there is no waypoint data to place its fixes with."""
    if not approach or not approach.faf_ft or not engine.navfix:
        return None
    heights = [approach.faf_ft]
    for leg in approach.final:
        if (leg.fix or "").startswith("RW") or leg.role == "M":
            break  # the runway, or the missed approach point: what follows is the missed approach
        if not leg.fix or not leg.altitude_ft:
            continue
        where = engine.navfix.position(leg.fix, airport.lat, airport.lon, 80)
        # A fix that cannot be placed counts: nothing says it is behind.
        at = locate(*where, threshold, course_true) if where else None
        if at is None or at.cross_nm > ON_COURSE_WITHIN_NM or at.along_nm <= final_nm + JOIN_WITHIN_NM:
            heights.append(leg.altitude_ft)
    return max(heights)


def _fit_final(
    engine: Engine,
    approach: Approach | None,
    airport: Airport,
    threshold: tuple[float, float],
    course_true: float,
    rank: int,
    ahead: int,
    safe: float,
) -> tuple[int, float]:
    """The altitude final is joined at and how far out it is joined, which go together: the further out, the more of
    the approach's published altitudes are still ahead, and the higher the altitude, the further out it has to be.

    It starts from the altitude at the final approach fix and the length of final that goes with it, and goes up to
    what is published for that joining point until the two agree: an altitude is taken only with a length of final
    that has nothing higher left to cross. The highest altitude the approach publishes before the runway holds
    wherever final is joined, and is what is used when the fixes cannot be placed.

    Over high ground (a sector altitude more than HIGH_GROUND_ABOVE_FT above the altitude at the final approach fix)
    the highest altitude is kept too. An aircraft there comes off a leg flown at the sector altitude, and the high,
    long final is what gets it down: joined low and close in, it would arrive far above the glide path."""
    highest = _platform(approach, airport, safe)
    floor = int(math.ceil((airport.elev_ft + 1500) / 100) * 100)
    platform = max(approach.faf_ft, floor) if approach and approach.faf_ft else highest
    high_ground = pattern_ft(int(platform), int(safe)) > platform + HIGH_GROUND_ABOVE_FT
    for _ in range(6):
        if platform >= highest or high_ground:
            break
        final_nm = _join_nm(rank, ahead, platform, airport, safe)
        published = _published_ft(engine, approach, airport, threshold, course_true, final_nm)
        if published is None:
            break
        if published <= platform:
            return platform, final_nm
        platform = published
    return highest, _join_nm(rank, ahead, highest, airport, safe)


def _tailwind_kt(airport: Airport, runway: str, issue: Issue | None) -> float:
    if issue is None:
        return 0.0
    course = next(heading for rw in airport.runways for ident, heading in rw.ends() if ident == runway)
    return -issue.weather.wind_kt * math.cos(math.radians(issue.weather.wind_dir_true - course))


def _weather_allows(issue: Issue | None, visibility_sm: float, ceiling_ft: float) -> bool:
    """Whether the reported weather is at least this good: for a visual approach, or for circling."""
    return issue is not None and _good_enough(issue.weather, visibility_sm, ceiling_ft)


def _good_enough(weather: Weather, visibility_sm: float, ceiling_ft: float) -> bool:
    ceiling = min((cloud.base_ft_agl for cloud in weather.clouds if cloud.coverage >= 0.5), default=None)
    return weather.visibility_sm >= visibility_sm and (ceiling is None or ceiling >= ceiling_ft) and not weather.fog


def _speed(arrival: Arrival, stage: str | None, raw: SimState, faa: bool, to_run_nm: float, above_ft: float) -> str | None:
    """Speed control as the aircraft is brought onto final: by the miles it still has to fly and its height above
    the airport (speeds.py), not by the leg it is on. Not said if already that slow, or to a pilot given its own who is not high for its miles."""
    if arrival.speed_free:
        if above_ft <= to_run_nm * speeds.PATH_FT_PER_NM + speeds.HIGH_BY_FT:
            return None
        # Given its own speed, and now high for the miles it has left: slowing down is how it gets down, and it is
        # slowed like anyone else. Asked for then, its own speed would have been refused.
        arrival.speed_free = False
    target: int | None
    until: int | None = None
    if stage == "intercept":
        target, until = speeds.cleared(arrival.pace, to_run_nm)
    else:
        by_miles = speeds.on_base if stage == "base" else speeds.on_the_way
        target = by_miles(arrival.pace, to_run_nm, _feet(raw) - arrival.platform_ft, above_ft)
        if target is None:
            # Not yet where it is slowed for the approach. Coming down fast towards flight level one hundred, on any
            # leg, it is brought back to the usual speed there.
            if not ((raw.get("ias_kt") or 0.0) > speeds.USUAL_KT + 10 and _feet(raw) < speeds.USUAL_BELOW_FT):
                return None  # still high, or already at the usual speed below flight level one hundred
            target = speeds.USUAL_KT
    if not target or (arrival.speed_kt and arrival.speed_kt <= target and until is None):
        return None
    if until is not None and arrival.speed_kt and arrival.speed_kt < target:
        target = arrival.speed_kt  # slower already than the clearance would ask: that speed is the one held
    flown = raw.get("ias_kt")
    if until is not None and flown is not None and flown < target - speeds.SLOWER_BY_KT:
        return None  # an aircraft that does not fly that fast is not told to
    arrival.speed_kt, arrival.speed_until_nm = target, until
    spoken = say.digits(target)
    if until is not None:
        miles = speeds.NUMBER[until]
        return f"maintain {spoken} knots until {miles} mile final" if faa else f"speed {spoken} knots until {miles} miles"
    if flown is not None and flown <= target + 5:
        return None
    return f"reduce speed to {spoken}" if faa else f"reduce speed {spoken} knots"


def _only_speed(
    engine: Engine, arrival: Arrival, airport: Airport, position: Position, raw: SimState, faa: bool, callsign: str, lead: str, first: bool,
    to_run: float | None = None,
) -> Reply | None:  # fmt: skip
    """No new heading or level is due: the next speed on its own, when the aircraft has come to where it is said."""
    if to_run is None:
        to_run = miles_to_run(position, arrival.final_nm, arrival.stage)
    speed = (
        _speed(arrival, arrival.stage, raw, faa, to_run, _feet(raw) - airport.elev_ft) if arrival.stage != "intercept" else None
    )
    if speed:
        # A speed is read back as a level or a heading is (ICAO Doc 4444, 4.5.7.5.1): without it in `expect`, nobody
        # waited for the readback and the copilot never gave one.
        return _reply(engine, f"{callsign}, {lead}{speed}", {"speed": arrival.speed_kt})
    return None if not first else _reply(engine, f"{callsign}, {lead.rstrip(', ')}") if lead else None


def _joins_inside_circle(airport: Airport, arrival: Arrival, position: Position) -> bool:
    """Whether an intercept from here meets final inside the sector altitude's circle, which is centred on the airport."""
    centre = locate(airport.lat, airport.lon, arrival.threshold, arrival.course_true)
    return math.hypot(joins_at(position) - centre.along_nm, centre.cross_nm) < MSA_RADIUS_NM - CIRCLE_MARGIN_NM


def _on_final_ahead(engine: Engine, raw: SimState, airport: Airport, runway: str) -> int:
    """The aircraft on final for the runway now: the sim's own, and real ones when they are switched on."""
    if not engine.traffic_enabled or "lat" not in raw:
        return 0
    return engine.fit.stream(raw, airport, runway, STREAM_NM)


def _join_nm(rank: int, ahead: int, platform_ft: float, airport: Airport, safe_ft: float = 0) -> float:
    """Where final is joined, for an arrival of this rank behind this many aircraft: never so close in that the
    joining altitude is above a three degree path. `safe_ft`: the minimum safe altitude round the airport."""
    high_ground = pattern_ft(int(platform_ft), int(safe_ft)) > platform_ft + HIGH_GROUND_ABOVE_FT
    drawn = HIGH_GROUND_JOIN_NM[rank] if high_ground else JOIN_NM[min(ahead, len(JOIN_NM) - 1)][rank]
    return min(max(drawn, math.ceil((platform_ft - airport.elev_ft) / 320)), FINAL_MAX_NM)


def _refit_final(engine: Engine, arrival: Arrival, airport: Airport, raw: SimState) -> None:
    """Until the base turn is given, the length of final follows the aircraft on final for the runway: an arrival
    is turned in early behind nobody and further out behind three, as real ones are. Not once the pilot was given
    a short approach, and not while the number is what it was when the length was last chosen."""
    if arrival.stage not in (None, "descend", "downwind") or arrival.short:
        return
    ahead = _on_final_ahead(engine, raw, airport, arrival.flown)
    if ahead != arrival.ahead:
        arrival.ahead = ahead
        safe = _safe_ft(engine, airport, raw, arrival.threshold, arrival.course_true)
        arrival.platform_ft, arrival.final_nm = _fit_final(
            engine, arrival.procedure, airport, arrival.threshold, arrival.course_true, arrival.join_rank, ahead, safe
        )


@dataclass
class ArrivalAhead:
    """What is left of its arrival (STAR) for an aircraft that is flying it."""

    leg_true: float  # the direction of the leg it is on
    plan: arrivalplan.Plan  # the way to the runway: along the arrival to where it is left, across to final and in
    closes: bool = False  # it ends on final: flown round to there, not turned in from its downwind leg
    points: tuple[tuple[float, float], ...] = ()  # where the aircraft is, and the waypoints still ahead

    @property
    def to_run_nm(self) -> float:
        return self.plan.to_run_nm


def _apart(one: float, other: float) -> float:
    """The angle between two directions."""
    return abs((one - other + 180) % 360 - 180)


def points_ahead(path: list[tuple[float, float]], lat: float, lon: float) -> tuple[int, list[tuple[float, float]]] | None:
    """The leg of a track an aircraft is on (the index of its first point) and the points of the track still ahead
    of it. None for an aircraft that is not within the distance a controller lets it stray, or is past the end."""
    legs = restrictions.leg_gaps(path, lat, lon)
    if not legs:
        return None
    # Round a corner an aircraft is abeam neither leg: the nearer leg counts, and of two as near, the one ahead.
    leg = min(legs, key=lambda found: (round(found.away_nm, 1), -found.index))
    if leg.away_nm > OFF_TRACK_NM or leg.along >= 1:
        return None
    before = leg.index == 0 and leg.along < 0  # not yet at the first waypoint
    return leg.index, list(path[leg.index if before else leg.index + 1 :])


def _published_floor_ft(engine: Engine, airport: Airport, raw: SimState) -> int | None:
    """The lowest altitude the arrival (STAR) publishes at the next waypoint ahead of an aircraft flying it, or None
    when that waypoint has none in the sim's data. On its arrival an aircraft is kept to the arrival's own altitudes,
    not to the minimum off-route altitude of the terrain below: that grid held arrivals to San Diego on LUCKI1 at
    8,900 ft beyond 25 miles, where the arrival allows 8,000 by AZTEK and 6,100 by JEEVS, and left them 1,500 ft above
    real ones 20 miles out. Only the next waypoint counts: one further on, with a waypoint between that has no
    altitude in the data, says nothing of the ground before it."""
    plan, star = engine.flight.plan, engine.flight.star_procedure
    found = points_ahead(engine.flight.star_path, raw["lat"], raw["lon"]) if "lat" in raw and plan and star else None
    if not found or not found[1] or not star or not plan:
        return None
    return restrictions.floor_at_ft(engine, star, airport, _star_runway(engine), route_fixes(plan.route), found[1][0])


def _arrival_ahead(engine: Engine, arrival: Arrival, airport: Airport, raw: SimState) -> ArrivalAhead | None:
    """The rest of the arrival (STAR) of an aircraft that is flying it, or is on its way to it. Such an aircraft is
    left to fly it, wherever it ends: it was cleared for the arrival, the arrival is published for the runway, and the
    vectors begin where the arrival does not go on. It used to be left only on one that ends beside final or on a
    downwind leg, and from its first waypoint on: of 67 flights with an arrival, 38 were turned off it early.

    None for an aircraft that is off its arrival or has flown it, has been given a heading or has asked for vectors;
    and, on an arrival that is not published for this runway, with no other there that is, for one that ends where an
    aircraft could only be turned away again, or over high ground. Those are vectored from further out, as a flight
    with no arrival is."""
    path = engine.flight.star_path
    way = _on_its_star(engine, arrival, airport, raw)
    if way is None:
        return None
    leg_true, ahead = way
    points = [(raw["lat"], raw["lon"]), *ahead]
    reciprocal = (arrival.course_true + 180) % 360
    turn_at = arrival.final_nm + BASE_BEYOND_NM  # how far out a base leg is turned
    last = locate(*path[-1], arrival.threshold, arrival.course_true)
    onto_final = last.cross_nm <= CLOSE_NM and last.along_nm >= arrival.final_nm - LATEST_JOIN_NM
    ends_downwind = (
        _apart(bearing(*path[-2], *path[-1]), reciprocal) <= DOWNWIND_WITHIN_DEG and last.cross_nm >= DOWNWIND_APART_NM
    )
    if not _led_to_the_runway(engine, arrival):
        # Over high ground the downwind leg is flown at the sector altitude, thousands of feet above the altitude final
        # is joined at, and the long way round the controller's own pattern is what gets the aircraft down.
        safe = _safe_ft(engine, airport, raw, arrival.threshold, arrival.course_true)
        if pattern_ft(arrival.platform_ft, safe) > arrival.platform_ft + HIGH_GROUND_ABOVE_FT:
            return None
        if not (ends_downwind or last.along_nm >= turn_at or onto_final):
            return None
    # An arrival that goes on from its downwind leg to final is flown round it: no base turn cuts it short.
    closes = last.cross_nm <= CLOSE_NM and last.along_nm > 0
    # The way to the runway: along the arrival to where a downwind leg of it comes to the base turn, or to its end,
    # and from there straight onto final where it ends beside it, else round the pattern the vectors make from there.
    plan = arrivalplan.on_arrival(
        arrival.flown, points, arrival.threshold, arrival.course_true, arrival.final_nm, DOWNWIND_WITHIN_DEG, closes
    )
    return ArrivalAhead(leg_true, plan, closes, tuple(points))


def _chart_line_ft(engine: Engine, star: ArrivalAhead, lead_nm: float) -> float:
    """The highest an aircraft may be `lead_nm` further on, to cross the waypoints of its arrival still ahead no higher
    than the chart has them. Left on an arrival that goes a long way round, one came down by the miles to the runway
    alone, and crossed them thousands of feet high."""
    line, floor, along = math.inf, 0.0, 0.0
    for before, point in zip(star.points, star.points[1:]):
        along += distance_nm(*before, *point)
        at = next((c for c in engine.flight.constraints or [] if distance_nm(c.lat, c.lon, *point) < 1.0), None)
        if at is None or at.altitude_ft >= restrictions.NO_LEVEL_FT:
            continue
        if at.upper:  # and never below what a waypoint before it asks for
            line = min(line, max((at.top_ft or at.altitude_ft) + CHART_FT_PER_NM * max(along - lead_nm, 0.0), floor))
        floor = max(floor, at.lower_ft or 0)
    return line


def _held_up_further_out(
    engine: Engine, arrival: Arrival, airport: Airport, position: Position, vector: Vector, safe: float
) -> bool:
    """Whether the leg takes the aircraft out of the sector altitude's circle, to where the terrain's floor is above
    the leg's altitude, before it turns in. Such an aircraft comes down to the leg's altitude inside the circle,
    while it may: kept high for the miles it still has to fly, it is held up by the floor out there and turned
    onto a long final thousands of feet above it (Mazatlan, runway 08: 12,900 ft outside the circle, and a final
    joined at 8,000)."""
    turn = max(position.along_nm, arrival.final_nm + BASE_BEYOND_NM)
    corner = place(arrival.threshold, arrival.course_true, turn, position.cross_nm, position.side)
    if distance_nm(*corner, airport.lat, airport.lon) <= MSA_RADIUS_NM:
        return False
    out_there = (engine.navfix.grid_safe_ft(*corner) if engine.navfix else None) or 0
    return max(safe, out_there) > vector.altitude_ft


def _plan(
    engine: Engine,
    arrival: Arrival,
    airport: Airport,
    raw: SimState,
    position: Position,
    stage: str | None,
    star: ArrivalAhead | None,
    safe: int,
) -> arrivalplan.Plan:
    """The way in as it stands at this look: the rest of the arrival and the turn onto final from it for an aircraft
    left on its arrival, else the pattern the vectors make from where it is (`arrivalplan`). Kept on the arrival,
    for the journal and for the sweeps, which set its miles to run beside the miles then flown.

    An aircraft still coming in, whose approach will be flown from an initial fix once it is close enough to be
    cleared for it, has that way in already: the controller has told it which approach to expect."""
    if stage in (None, "descend"):
        found = _initial_fix(engine, airport, arrival, raw, position, _floor_to_fix(engine, airport, raw, safe))
        if found and arrival.procedure:
            on_star = _led_to_the_runway(engine, arrival) and _on_its_star(engine, arrival, airport, raw) is not None
            direct = (arrival.procedure.kind in PROCEDURAL_KINDS and not found[3] and not on_star) or not _star(engine, airport)
            return _plan_via(engine, arrival, airport, raw, found[0], found[2], direct)
    if star is not None:
        plan = star.plan
    else:
        here = (raw["lat"], raw["lon"])
        plan = arrivalplan.vectored(arrival.flown, here, arrival.threshold, arrival.course_true, arrival.final_nm, stage)
    return replace(plan, made_at=engine.now())


def _plan_via(
    engine: Engine, arrival: Arrival, airport: Airport, raw: SimState, fix: str, where: tuple[float, float], direct: bool
) -> arrivalplan.Plan:
    """The way in of an aircraft cleared for its approach from the initial fix `fix`: to the fix, direct or along
    what is left of its arrival, and the approach's published legs from there. Kept as `_plan` keeps the others."""
    here = (raw["lat"], raw["lon"])
    assert arrival.procedure is not None, "the initial fix is one of its procedure's"
    route = [here, where]
    ahead = None if direct else _way_along(engine, engine.flight.star_path, raw)
    if ahead:
        # Along the arrival to the fix: to the waypoint of it that is the fix, or to its end and on to the fix.
        at_fix = next((index for index, point in enumerate(ahead[1]) if distance_nm(*point, *where) < 1.0), None)
        route = [here, *(ahead[1] if at_fix is None else ahead[1][:at_fix]), where]
    published = procedure_points(engine, arrival.procedure, fix, airport)
    if published and distance_nm(*published[0], *where) < 1.0:
        published = published[1:]  # the fix itself: the route ends there
    plan = arrivalplan.via_fix(arrival.flown, route, published, arrival.threshold, arrival.final_nm, direct)
    return replace(plan, made_at=engine.now())


def _star_runway(engine: Engine) -> str | None:
    """The runway the arrival is flown to: the one approach gave, once it has, else the flight plan's. An arrival's
    altitudes are published for each runway's part of it: read for a plan that names no runway, Denver's LONGZ4 to
    16R was looked up on its part for runway 7, whose waypoints are elsewhere."""
    plan = engine.flight.plan
    return engine.flight.star_runway or (plan.arrival_runway if plan else None)


def _star_to_runway(engine: Engine, airport: Airport, runway: str) -> None:
    """The arrival's track to the runway approach gives: its part for that runway, when it has one, in place of the
    part for the runway the flight plan named. The pilot flies the arrival to the runway it is told to expect.

    An arrival that is not published for that runway gives way to the one that is (`arrival_to_runway`), when the
    aircraft can still join it: ahead of it as it flies, or direct to the first of its waypoints that is."""
    flight, plan = engine.flight, engine.flight.plan
    star = flight.star_procedure
    if not star or not plan or flight.star_runway == runway:
        return
    route = route_fixes(plan.route)
    other = arrival_to_runway(engine.procedures(airport.ident), star, runway, route)
    raw, direct = engine.last_raw, None
    if other is not None and other is not star:
        fixes = restrictions.named_path(engine, other, "STAR", airport, runway, route)
        path = [(lat, lon) for _, lat, lon in fixes]
        if "lat" not in raw or len(path) < 2 or flight.heading_assigned or (flight.arrival and flight.arrival.vectored):
            other = None
        elif _way_along(engine, path, raw) is None:
            direct = next((fix for fix in fixes[:-1] if _ahead_of(raw, (fix[1], fix[2]), JOINS_WITHIN_DEG)), None)
            other = other if direct else None
    flight.star_runway = runway
    if other is not None and other is not star:
        star = flight.star_procedure = other
        flight.constraints = restrictions.build(engine, star, airport, runway, route)
        restrictions.update_passed(flight.constraints, raw, airport)
        flight.direct_to = direct[0] if direct else flight.direct_to
    fixes = restrictions.named_path(engine, star, "STAR", airport, runway, route)
    if fixes and fixes != flight.star_fixes:  # the same track is left as it is
        flight.star_fixes, flight.star_path = fixes, [(lat, lon) for _, lat, lon in fixes]


def _ahead_of(raw: SimState, point: tuple[float, float], within_deg: float) -> bool:
    """Whether the aircraft is flying toward this place."""
    toward = bearing(raw["lat"], raw["lon"], *point)
    return _apart(_heading_true(raw, toward), toward) <= within_deg


def _way_along(engine: Engine, path: list[tuple[float, float]], raw: SimState) -> tuple[float, list[tuple[float, float]]] | None:
    """(the direction of the leg it is on, the points still ahead) of an aircraft flying this arrival, or on its way
    to it: along the filed route to where it begins, or making for that waypoint or for the one it was sent direct
    to. None for any other. An arrival begins where its first waypoint is, not where the track happens to be near: an
    aircraft that has not reached it yet is not off it, and was given vectors as if it were."""
    here = (raw["lat"], raw["lon"])
    flight = engine.flight
    found = points_ahead(path, *here)
    if found is not None:
        leg_true = bearing(*path[found[0]], *path[found[0] + 1])
        if _apart(_heading_true(raw, leg_true), leg_true) <= 90:
            return leg_true, found[1]
    at = next((index for index, fix in enumerate(flight.star_fixes) if fix[0] == flight.direct_to), 0)
    if at < len(path) and flight.star_path == path and at and _ahead_of(raw, path[at], TOWARD_DEG):
        return bearing(*here, *path[at]), path[at:]
    if flight.arrival and flight.arrival.star_joined:
        return None  # it was on it, and has left it or turned back
    if _ahead_of(raw, path[0], TOWARD_DEG):
        return bearing(*here, *path[0]), list(path)
    route = [(lat, lon) for _, lat, lon in engine.route()]
    if route and distance_nm(*route[-1], *path[0]) < 1.0:
        coming = points_ahead(route, *here)
        if coming is not None:
            leg_true = bearing(*route[coming[0]], *route[coming[0] + 1])
            if _apart(_heading_true(raw, leg_true), leg_true) <= 90:
                return leg_true, [*coming[1][:-1], *path]
    return None


def _on_its_star(
    engine: Engine, arrival: Arrival, airport: Airport, raw: SimState
) -> tuple[float, list[tuple[float, float]]] | None:
    """`_way_along` its arrival (STAR) for an aircraft left to fly it: one that nobody has taken off it and that has
    not asked to be, with some of it still to fly."""
    flight, plan = engine.flight, engine.flight.plan
    path = flight.star_path
    if not plan or plan.destination != airport.ident or len(path) < 2 or "lat" not in raw:
        return None
    if arrival.stage not in (None, "descend") or arrival.heading is not None or arrival.vectored or arrival.short:
        return None
    if arrival.go_arounds or arrival.hold or flight.deviating or flight.emergency or flight.heading_assigned:
        return None
    if arrival.star_flown:
        return None
    way = _way_along(engine, path, raw)
    if way is None:
        return None
    points = [(raw["lat"], raw["lon"]), *way[1]]
    if sum(distance_nm(*a, *b) for a, b in zip(points, points[1:])) < STAR_FLOWN_NM:
        arrival.star_flown = True
        return None
    arrival.on_star_at = engine.now()
    arrival.star_joined = arrival.star_joined or len(way[1]) < len(path)
    return way


def _led_to_the_runway(engine: Engine, arrival: Arrival) -> bool:
    """Whether the arrival it flies is published for the runway it is landing on."""
    star = engine.flight.star_procedure
    return star is not None and star.leads_to(arrival.flown)


def _low_descent(
    engine: Engine, arrival: Arrival, position: Position, raw: SimState, vector: Vector, star: ArrivalAhead | None, safe: int
) -> Vector:
    """A descent for an arrival that came in below the line: given as soon as the line comes down to its level.

    The level due now waited for the line to fall 2,000 ft below the level held (`STEP_DOWN_FT`). For an arrival
    handed over below it that was a long level run: 9,000 ft held from 50 to 35 track miles at Tampa, then a steep
    descent. Real arrivals 8,000 to 10,000 ft above the field with 50 track miles to fly are a median 7,300 ft at 40,
    5,300 at 30 and 3,500 at 20, and only one in six is still at its level at 40. Real controllers give few descents,
    and large ones (two below 11,000 ft, the median): the level given is the one the line comes to twice BLOCK_NM
    further on, about 4,000 ft lower. An arrival that came in above the line keeps the rule it had: real arrivals
    higher up stay above the line, not below it."""
    flight = engine.flight
    held = flight.cleared_ft if flight.cleared_ft is not None else _feet(raw)
    if star:
        to_join = star.to_run_nm - arrival.final_nm - STEP_LEAD_NM
    else:
        to_join = miles_to_run(position, arrival.final_nm, None) - arrival.final_nm
    line = arrival.platform_ft + APPROACH_FT_PER_NM * to_join
    if arrival.low is None:
        arrival.low = held < line
    if not arrival.low or line > held:
        return vector
    further = arrival.platform_ft + APPROACH_FT_PER_NM * max(to_join - 2 * BLOCK_NM, 0.0)
    level = int(max(pattern_ft(arrival.platform_ft, safe), math.ceil(further / 1000) * 1000))
    return Vector("descend", None, level, due_ft=level)


def _due(vector: Vector) -> int:
    """The level a vector says is due now: the trigger for the next descent on the way in."""
    return vector.due_ft if vector.due_ft is not None else vector.altitude_ft


def _vector(
    engine: Engine,
    station: AirportStation,
    issue: Issue | None,
    raw: SimState,
    variation: float,
    callsign: str,
    lead: str,
    first: bool,
) -> Reply | None:
    """The next vector, descent or approach clearance, or None when nothing new is due."""
    flight, arrival, airport = engine.flight, engine.flight.arrival, station.airport
    assert arrival is not None, "set up before it is vectored"
    faa = uses_faa_style(airport.ident)
    position = locate(raw["lat"], raw["lon"], arrival.threshold, arrival.course_true)
    if arrival.hold:
        return None
    if arrival.unavailable:
        # Nothing can be cleared: no vectors toward an approach that does not exist.
        if arrival.unavailable_told:
            return None
        arrival.unavailable_told = True
        runway = say.runway(arrival.runway)
        text = f"no instrument approach is available for runway {runway} and the weather is below visual minima, say intentions"
        return _reply(engine, f"{callsign}, {lead}{text}", event="no_approach")
    _refit_final(engine, arrival, airport, raw)
    safe = _safe_ft(engine, airport, raw, arrival.threshold, arrival.course_true)
    held = _off_the_descend_via(engine, airport, raw, safe)
    if arrival.stage in (None, "descend") and position.distance_nm <= PROCEDURE_WITHIN_NM:
        procedural = _via_initial_fix(engine, station, issue, raw, callsign, lead, position, safe, faa, held)
        if procedural:
            return procedural
    # Another aircraft on final where this one would turn in: the downwind leg runs on.
    extend = (
        engine.traffic_enabled
        and position.along_nm < arrival.final_nm + EXTEND_UP_TO_NM
        and engine.fit.final(
            raw, airport, arrival.flown, arrival.final_nm + 4, fitting.EXTEND,
            from_nm=max(arrival.final_nm - fitting.EXTEND_INSIDE_NM, 0.0),
        )
        is not None
    )  # fmt: skip
    inbound = arrival.stage in (None, "descend")
    # Flying away from the airport at the end of its arrival, it is turned in however far out that is: nothing else will
    # turn it. One that is still coming nearer goes on until it is near enough for vectors.
    led_away = arrival.star_flown and not _ahead_of(raw, (airport.lat, airport.lon), 90)
    on_base, vectored = arrival.stage == "base", arrival.stage in ("downwind", "base") or led_away
    vector = next_vector(
        position, arrival.course_true, arrival.platform_ft, _feet(raw), safe, arrival.final_nm, extend, inbound, on_base, vectored
    )
    if arrival.stage == "downwind" and vector.stage in ("base", "intercept") and _far_too_high(arrival, position, vector, raw):
        # It has come down too little on the leg out to be turned in: on as it is, until the miles back are enough.
        vector = Vector("downwind", None, pattern_ft(arrival.platform_ft, safe))
    if arrival.stage == "downwind" and vector.stage == "intercept" and _no_room_to_turn_back(arrival, position, raw):
        vector = Vector("downwind", None, pattern_ft(arrival.platform_ft, safe))
    star = _arrival_ahead(engine, arrival, airport, raw)
    if star is None and vector.stage == "downwind" and arrival.stage in (None, "descend"):
        side = _side_turned_to(position, raw, arrival.course_true)
        vector = turn_out(replace(position, side=side), arrival.course_true, vector.altitude_ft)
    if star is None and not first and _strayed_a_moment(engine, arrival):
        return None
    published = None  # on the arrival: the altitude it publishes at its next waypoint
    chart_ft = math.inf  # and how high it may be by now to cross the waypoints ahead as the chart has them
    if star:
        # On its arrival, which takes it where the vectors would. It leaves it for the base turn off a downwind leg
        # of the arrival, and for final where the arrival brings it onto it; until then no heading is given.
        on_downwind = _apart(star.leg_true, (arrival.course_true + 180) % 360) <= DOWNWIND_WITHIN_DEG
        base = vector.stage == "base" and on_downwind and not star.closes
        # An arrival that only crosses final, or leads away from it, is flown on: one that is coming onto it is left.
        # So is the way to its first waypoint flown on, which may lead right past the airport: unless the aircraft is
        # lined up with the runway and low enough to land on it, whatever arrival its plan has.
        off = math.radians(star.leg_true - arrival.course_true)
        coming_onto = math.cos(off) >= 0.5 and math.sin(off) * (1 if position.side == "left" else -1) >= -0.1
        if base or (
            vector.stage == "intercept" and coming_onto and (arrival.star_joined or _coming_in_to_land(arrival, position, raw))
        ):
            star = None
        else:
            # Down as the miles it still has to fly allow, round the arrival, not as the distance to the airport
            # would: abeam the runway on the arrival's downwind leg it is five miles away and thirty from landing.
            # A level is given the miles it takes to get down to it before it is due, so the aircraft is at it then.
            # Left on it, the aircraft is kept to the altitudes the arrival publishes, not to the sector altitude, which
            # the arrival's own may lie below: Las Vegas's RNDRZ4 allows 10,000 ft by RUMLY and 8,000 by SLOTS, under a
            # sector altitude of 12,800 ft, and real arrivals cross them there. Held at 12,800 ft from 45 miles out,
            # arrivals came to final 3,000 ft above the glide path.
            published = _published_floor_ft(engine, airport, raw)
            if published is not None:
                safe = min(safe, published)
            to_join = star.to_run_nm - arrival.final_nm - STEP_LEAD_NM
            chart_ft = _chart_line_ft(engine, star, CHART_LEAD_NM)
            target = arrival.platform_ft + APPROACH_FT_PER_NM * to_join
            pattern = pattern_ft(arrival.platform_ft, safe)
            due = int(max(pattern, min(math.ceil(target / 1000) * 1000, math.ceil(_feet(raw) / 1000) * 1000, chart_ft)))
            ahead = arrival.platform_ft + APPROACH_FT_PER_NM * max(to_join - BLOCK_NM, 0.0)
            level = min(math.ceil(ahead / 1000) * 1000, due, _chart_line_ft(engine, star, CHART_LEAD_NM + BLOCK_NM))
            level = level // 100 * 100
            vector = Vector("descend", None, int(max(pattern, level)), due_ft=due)
    if vector.stage == "descend":
        vector = _low_descent(engine, arrival, position, raw, vector, star, safe)
    on_star = star.to_run_nm if star else None
    arrival.plan = _plan(engine, arrival, airport, raw, position, vector.stage, star, safe)
    floor = 0
    # The sector altitude's circle is centred on the airport, not on the runway's threshold, which at a large airport
    # is miles away from it: measured from the threshold, a vector just outside the circle went below the terrain.
    beyond = distance_nm(raw["lat"], raw["lon"], airport.lat, airport.lon) > MSA_RADIUS_NM
    if beyond:
        # Outside the minimum sector altitude's circle, the terrain below sets the floor for any vector; on the arrival,
        # the altitude it publishes at its next waypoint does, as it does for the aircraft flying it.
        ground = published if published is not None else safe_floor_ft(engine, raw)
        floor = int(math.ceil(max(safe, ground) / 100) * 100)
        due_ft = max(vector.due_ft, floor) if vector.due_ft is not None else None
        vector = replace(vector, altitude_ft=max(vector.altitude_ft, floor), due_ft=due_ft)
    feet = _feet(raw)
    cleared = flight.cleared_ft if flight.cleared_ft is not None else feet
    if vector.stage in ("downwind", "base") and not _held_up_further_out(engine, arrival, airport, position, vector, safe):
        # A leg with many miles still to fly is flown higher than the leg's own altitude, by those miles: the level
        # due now decides whether a descent is said, and the one given is due BLOCK_NM further on.
        ceiling = min(feet, cleared)
        due = with_the_miles(vector, position, arrival.platform_ft, arrival.final_nm, ceiling)
        level = with_the_miles(vector, position, arrival.platform_ft, arrival.final_nm, ceiling, PATTERN_LEAD_NM + BLOCK_NM)
        if vector.altitude_ft < due and due > cleared - STEP_DOWN_FT:
            due = level = int(math.ceil(cleared / 1000) * 1000)  # too small a step to say with the turn: it keeps its level
        vector = replace(vector, altitude_ft=level, due_ft=due)
    if (
        vector.stage in ("downwind", "base")
        and arrival.descended_at is not None
        and engine.now() - arrival.descended_at < TURN_SOON_S
        and cleared - STEP_DOWN_FT < vector.altitude_ft < cleared
    ):
        # A turn just after a descent was given: the small step further down waits for the next turn or the approach
        # clearance. Said at once, it was three descents in half a minute (5,000, 3,600 and 2,600 ft at Tampa).
        vector = replace(vector, altitude_ft=int(cleared))
    # Held up by the terrain's floor beyond the circle, above the altitude the approach is joined at inside it.
    raised = beyond and vector.altitude_ft > arrival.platform_ft
    excess = too_high_ft(position, feet, vector.altitude_ft, airport.elev_ft) if vector.stage == "intercept" else 0
    # No answer: the glide path is below the joining altitude where final would be joined. At the floor out here that
    # is too high, and the approach's own altitude waits inside the circle. At the approach's own altitude it is the
    # approach as published over high ground, flown as it is.
    high = vector.stage == "intercept" and (excess > 0 if excess is not None else raised)
    if excess is None and vector.stage == "intercept" and not raised:
        # Final joined inside where the glide path comes down to the joining altitude (a short final, or a joining
        # altitude above the path, as at Los Angeles 24L from the east), and nothing above says how high is too high.
        # An aircraft that cannot even be down at that altitude where it would join final is too high for it: it flies
        # on, and its height decides how long its final is. Without this, a jet 4,000 ft above the path, just turned
        # out for it, was turned straight back and cleared for the ILS.
        to_join = math.hypot(position.along_nm - joins_at(position), position.cross_nm)
        high = feet - vector.altitude_ft > to_join * DESCENT_FT_PER_NM
    # Held at the floor, the aircraft would meet the glide path far out (7,800 ft is on it 24 miles from the runway),
    # where no glideslope is received: it flies level through the path and is high from there on. The approach is
    # not cleared from the floor. It waits for the circle, and the descent to the approach's own altitude.
    waits = vector.stage == "intercept" and raised
    lower = max(pattern_ft(arrival.platform_ft, safe), floor)  # what a leg flown out again is flown at
    closing = False
    if (high or waits) and inbound and (position.along_nm > arrival.final_nm + TURN_OUT_WITHIN_NM or beyond):
        # Too high to get down to the glide path from here, with miles still to go: down first, and cleared for the
        # approach once it can make it. Never cleared from where it could only meet the path from above.
        vector = Vector("descend", None, vector.altitude_ft)
    elif high and arrival.stage == "downwind":
        # Turned out already, or on a downwind leg: it flies on, away from the airport and down to the level it was
        # given, until an intercept from where it is can make the glide path. Nothing new to say meanwhile.
        return _only_speed(engine, arrival, airport, position, raw, faa, callsign, lead, first, on_star)
    elif waits and _joins_inside_circle(airport, arrival, position):
        # On a base leg, beyond the circle: turned toward final at the floor, once, without the approach clearance.
        # That comes inside the circle, with the descent to the altitude the approach is joined at. Where final is
        # joined beyond the circle (high ground all round), there is nothing to wait for: cleared as it is.
        closing = True
        vector = Vector("base", vector.heading_true, vector.altitude_ft, again=not arrival.closing)
    elif high and lower < feet - 200 and not arrival.turned_out:
        # Close in, or turning in from a base leg: out again, once, to lose the height, for a new base. Not where the
        # leg out is no lower than the aircraft is now (high ground): nothing would be lost on it.
        arrival.turned_out = True
        vector = turn_out(position, arrival.course_true, lower, again=True)
        lead = f"{lead}too high to join the glide path, "
    # On the way in, the next descent as the aircraft comes down to the last one given; on a downwind or base leg given
    # beyond the sector altitude's circle, the lower level due inside it.
    least = CHART_STEP_FT if chart_ft <= cleared - CHART_STEP_FT else STEP_DOWN_FT
    step = (
        vector.stage == arrival.stage
        and engine.now() >= flight.level_held_until
        and vector.stage in ("descend", "downwind", "base")
        and vector.altitude_ft < cleared
        and (high or (_due(vector) <= cleared - least and feet <= cleared + NEXT_STEP_WITHIN_FT))
    )
    if (
        extend
        and arrival.stage == "downwind"
        and not arrival.extended
        and position.along_nm >= arrival.final_nm - 2
        and position.cross_nm > CLOSE_NM
    ):
        arrival.extended = True
        return _reply(engine, f"{callsign}, extending your downwind for traffic on final, I will call your base turn")
    if arrival.stage is not None and STAGES.index(vector.stage) <= STAGES.index(arrival.stage) and not vector.again and not step:
        return _only_speed(engine, arrival, airport, position, raw, faa, callsign, lead, first, on_star)
    arrival.stage = vector.stage
    arrival.closing = closing

    parts: list[str] = []
    expect: dict = {}
    if vector.heading_true is not None:
        heading = round(((vector.heading_true + variation) % 360) / 5) * 5 % 360 or 360
        current = _heading_mag(raw, heading)
        # A further descent on the leg it is flying: the heading it has is not said again, and is not changed. (A
        # leg slanting in to final is worked out afresh at every look, as a base leg square to it once the aircraft
        # is on one: said with a descent, that turned the aircraft away from final and back.)
        if not (step and arrival.heading is not None):
            if abs((heading - current + 180) % 360 - 180) < 8:
                parts.append(f"fly heading {say.heading(heading)}")  # already pointing that way
            else:
                parts.append(f"turn {turn_direction(current, heading)} heading {say.heading(heading)}")
            expect["heading"] = heading
            arrival.heading, arrival.heading_at, arrival.heading_asked = heading, engine.now(), False
            arrival.heading_turn = abs((heading - current + 180) % 360 - 180)
    if vector.altitude_ft < min(cleared, feet + 200):
        flight.cleared_ft, flight.descent_given = vector.altitude_ft, True
        arrival.descended_at = engine.now()
        transition = _transition_ft(engine, airport.ident, faa)
        text = f"descend {'and maintain ' if faa else ''}{say.level(vector.altitude_ft, transition, faa)}"
        if vector.altitude_ft <= transition and not arrival.qnh_given and issue:
            arrival.qnh_given = True
            text += f", {engine._pressure(issue, faa)[0]}"
        parts.append(text)
        expect["altitude"] = vector.altitude_ft
    elif held is not None:
        parts.append(_hold_level(engine, airport, feet, held, faa))
        expect["altitude"] = held
    to_run = on_star if on_star is not None else miles_to_run(position, arrival.final_nm, vector.stage)
    speed = _speed(arrival, vector.stage, raw, faa, to_run, feet - airport.elev_ft)
    if speed:
        expect["speed"] = arrival.speed_kt  # read back as one given alone is (`_only_speed`)
    if vector.stage == "intercept":
        parts.append(f"{say.miles(position.distance_nm)} from touchdown")
        parts.append(f"cleared {arrival.words()}")
        arrival.cleared_nm = position.along_nm
        if speed:
            parts.append(speed)
        parts.append("report established")
        if not arrival.approach_runway:  # with a circling runway two runways are said: neither is checked
            expect["runway"] = arrival.runway
        else:
            arrival.circling_given = True
    else:
        if first and not arrival.qnh_given and issue and cleared <= _transition_ft(engine, airport.ident, faa):
            arrival.qnh_given = True
            parts.append(engine._pressure(issue, faa)[0])
        if speed:
            parts.append(speed)
        if first:
            parts.append(f"expect {arrival.words()}")
    if not parts:
        return None
    return _reply(engine, f"{callsign}, {lead}{', '.join(parts)}", expect)


def _side_turned_to(position: Position, raw: SimState, course_true: float) -> str:
    """The side of final an aircraft is on once it has turned onto the downwind leg: the side for that leg. One coming
    over the airport at the end of its arrival may be carried across the centreline by the turn itself; given the leg
    on the side it began on, it was taken back through final."""
    off = math.radians(_heading_true(raw, course_true) - course_true)
    knots = (raw.get("groundspeed_ms") or 0.0) * 1.944
    radius = knots / 188.5  # of a turn of three degrees a second
    turn = 1 if math.sin(off) >= 0 else -1  # the short way round to the reciprocal of final: to the right, or the left
    right = position.cross_nm * (1 if position.side == "right" else -1)
    right += knots * TURN_BEGINS_S / 3600 * math.sin(off) + turn * radius * (1 + math.cos(off))
    return "right" if right > 0 else "left"


def _coming_in_to_land(arrival: Arrival, position: Position, raw: SimState) -> bool:
    """Whether an aircraft is lined up with the runway, and low enough to join the approach from where it is."""
    lined_up = _apart(_heading_true(raw, arrival.course_true), arrival.course_true) <= LINED_UP_DEG
    to_join = position.along_nm - arrival.final_nm
    return lined_up and _feet(raw) <= arrival.platform_ft + max(to_join, 0.0) * DESCENT_FT_PER_NM + PATTERN_ABOVE_FT


def _strayed_a_moment(engine: Engine, arrival: Arrival) -> bool:
    """Whether an aircraft that was on its arrival a moment ago is not there now: turning at a waypoint, or blown wide
    of it. One look is no reason to take it off the arrival for good; `STRAYED_S` of them are."""
    if arrival.on_star_at is None or arrival.star_flown or arrival.stage not in (None, "descend") or arrival.heading is not None:
        return False
    flight = engine.flight
    taken_off = arrival.vectored or arrival.short or arrival.go_arounds or arrival.hold or flight.heading_assigned
    if taken_off or flight.deviating or flight.emergency:
        return False
    return engine.now() - arrival.on_star_at < STRAYED_S


def _far_too_high(arrival: Arrival, position: Position, vector: Vector, raw: SimState) -> bool:
    """Whether the miles left to the runway, turned in now, are far too few for the height: after an emergency in the
    cruise over the airport, say. Turned out once and then in again at the usual place, such a flight was cleared for
    the approach from 18,700 ft 31 miles out."""
    down = _feet(raw) - arrival.platform_ft - miles_to_run(position, arrival.final_nm, vector.stage) * DESCENT_FT_PER_NM
    return down > FAR_TOO_HIGH_FT and position.along_nm < LOSES_HEIGHT_BY_NM


def _no_room_to_turn_back(arrival: Arrival, position: Position, raw: SimState) -> bool:
    """Whether an aircraft still flying away from the runway close beside final would join it too far in, turned back
    now: it comes out of the turn a turn's width further from final. One that was late to turn out was cleared for the
    approach half a mile beside final, and joined it 2.6 miles from the runway, 1,000 ft above the glide path."""
    if _apart(_heading_true(raw, arrival.course_true), arrival.course_true) <= AWAY_WITHIN_DEG:
        return False
    after = replace(position, cross_nm=position.cross_nm + TURN_BACK_NM)
    return joins_at(after) < arrival.final_nm - LATEST_JOIN_NM


def _off_the_descend_via(engine: Engine, airport: Airport, raw: SimState, safe: float) -> int | None:
    """The level to keep for an aircraft that was coming down its arrival's own altitudes to the approach and is taken
    off it (vectors asked for, another approach, another runway); None for any other. The level it was cleared down
    to is good on the arrival's track only: off it, the terrain's floor counts again, and the aircraft keeps its
    altitude, or climbs to that floor."""
    flight = engine.flight
    if flight.via_to_ft is None:
        return None
    assert flight.arrival is not None, "looked at while it is vectored"
    ended, flight.via_to_ft = flight.cleared_ft == flight.via_to_ft, None  # any other level was given since
    if not ended:
        return None
    held = int(math.ceil(max(_feet(raw), _floor_to_fix(engine, airport, raw, safe)) / 100) * 100)
    flight.cleared_ft, flight.via_arrival, flight.descent_discretion, flight.arrival.stage = held, False, False, None
    return held


def _hold_level(engine: Engine, airport: Airport, feet: float, level_ft: int, faa: bool) -> str:
    level = say.level(level_ft, _transition_ft(engine, airport.ident, faa), faa)
    if level_ft <= feet + 300:
        return f"maintain {level}"
    return f"climb and maintain {level}" if faa else f"climb {level}"


def _on_arrival(engine: Engine, raw: SimState) -> bool:
    """Whether the aircraft is on the track of the arrival it was given: within the distance a controller lets it
    stray before saying so."""
    path = engine.flight.star_path
    if not path or "lat" not in raw:
        return False
    gap = restrictions.off_track_nm(path, raw["lat"], raw["lon"])
    return gap is not None and gap <= OFF_TRACK_NM


def arrival_fixes(engine: Engine, airport: Airport, runway: str | None = None) -> set[str]:
    """The fixes of the arrival (STAR) the flight was given into this airport; none when it has none. With `runway`,
    those of the arrival it is given for that runway: the approach is chosen before the arrival is changed to it."""
    plan = engine.flight.plan
    if not plan or plan.destination != airport.ident:
        return set()
    star = _star(engine, airport)
    if star and runway:
        star = arrival_to_runway(engine.procedures(airport.ident), star, runway, route_fixes(plan.route)) or star
    return set(star.fixes()) if star else set()


def procedure_fixes(engine: Engine, approach: Approach, fix: str | None, airport: Airport) -> list[tuple[str, float, float]]:
    """The fixes of the published legs from the initial approach fix `fix` to the last fix before the runway, as
    (name, lat, lon): the transition, then the final segment. Without `fix`, the final segment alone."""
    legs: list[Leg] | None = []
    final = approach.final
    if fix is not None:
        ways = approach.transitions.values()
        legs = next((legs for legs in ways if next((leg.fix for leg in legs if leg.fix), None) == fix), None)
        joined = next((index for index, leg in enumerate(final) if leg.fix == fix), None)
        if legs is None and joined is not None:
            legs, final = [], final[joined:]  # joined on its final segment, where the arrival ends
    if legs is None or not engine.navfix:
        return []
    points: list[tuple[str, float, float]] = []
    for leg in (*legs, *final):
        if leg.fix.startswith("RW"):
            break  # the runway: what follows is the missed approach
        if not leg.fix:
            continue
        where = engine.navfix.position(leg.fix, airport.lat, airport.lon, 80)
        if where and where in [point[1:] for point in points[:-1]]:
            break  # back to a fix already passed: the missed approach, where the data has no runway fix to end on
        if where and (not points or where != points[-1][1:]):
            points.append((leg.fix, *where))
        if leg.role == "M":
            break  # the missed approach point ends the final segment
    return points


def procedure_points(engine: Engine, approach: Approach, fix: str, airport: Airport) -> list[tuple[float, float]]:
    """Where the published legs from the initial approach fix `fix` go, to the last fix before the runway: the
    transition, then the final segment. Curved legs are taken as straight lines between their fixes."""
    return [(lat, lon) for _, lat, lon in procedure_fixes(engine, approach, fix, airport)]


def _track_nm(points: list[tuple[float, float]], threshold: tuple[float, float]) -> float:
    path = [*points, threshold]
    return sum(distance_nm(*a, *b) for a, b in zip(path, path[1:]))


def _initial_fix(
    engine: Engine, airport: Airport, arrival: Arrival, raw: SimState, position: Position, floor: float = 0
) -> tuple[str, int | None, tuple[float, float], bool] | None:
    """(fix, crossing altitude, position, whether down the arrival) of the published initial approach fix that suits
    where the aircraft is: one it can get down from to the runway, given the floor it must be held at until the fix.
    The one the flight's arrival leads to comes first, as a controller clears it: the arrival and the approach's
    transitions are published to meet there. That one may lie beyond the runway: its published legs curve round onto
    final. Where the floor is above the fix's own altitude and the arrival publishes the altitudes all the way to it,
    the aircraft comes down those instead (`_published_to`)."""
    approach = arrival.procedure
    if not approach or not engine.navfix:
        return None
    leads_to = arrival_fixes(engine, airport)
    on_arrival = {fix for fix, _ in approach.ways_in() if fix in leads_to}
    initial = {fix for fix, _ in approach.initial_fixes()}
    # What is left of its arrival, for an aircraft left to fly it: it joins the approach from there or not yet.
    way = _on_its_star(engine, arrival, airport, raw) if _led_to_the_runway(engine, arrival) else None
    left = way[1] if way else []
    # An I L S is vectored, except for a flight still on an arrival published to meet it at an initial fix: that one
    # stays on the arrival and is cleared from the fix, as the two procedures are drawn. Not once it has asked for
    # vectors, nor from so high that it could not be down at the fix.
    procedural = approach.kind in PROCEDURAL_KINDS
    if not procedural:
        # Only a fix on the arrival as this flight flies it, for the runway it filed: the same arrival's legs to
        # another runway end somewhere else, and the pilot's route does not go there.
        on_arrival &= {name for name, _, _ in engine.flight.star_fixes or []}
        if arrival.vectored or not on_arrival or not (left or _on_arrival(engine, raw)):
            return None
    best: tuple[tuple[bool, float], str, int | None, tuple[float, float], bool] | None = None
    for fix, altitude in approach.ways_in():
        where = engine.navfix.position(fix, airport.lat, airport.lon, 80)
        if not where:
            continue
        joined = fix in on_arrival
        at_fix = next((index for index, point in enumerate(left) if distance_nm(*point, *where) < 1.0), None)
        if fix not in initial and (not joined or at_fix is None or not _turns_onto_final(arrival, raw, left[: at_fix + 1])):
            continue  # a fix on final is a way in only where the arrival ends at it, and not from beyond it
        if left and at_fix is None:
            continue  # it has its arrival to fly first
        to_fly = [(raw["lat"], raw["lon"]), *left[: at_fix + 1]] if at_fix is not None else []
        if sum(distance_nm(*a, *b) for a, b in zip(to_fly, to_fly[1:])) > CLEARED_WITHIN_NM:
            continue  # and too much of it to be cleared for the approach yet
        out = distance_nm(*where, *arrival.threshold)
        if out < 5 or (position.distance_nm < out - 3 and at_fix is None):
            continue  # too close in to be a way in, or already behind the aircraft
        held, crossing = floor, altitude
        if joined and floor > (altitude or arrival.platform_ft):
            published = _published_to(engine, airport, arrival, raw, where)
            if published is not None:
                held, crossing = 0, max(altitude or arrival.platform_ft, published)
        if not procedural:
            # Down to the fix on the arrival at no more than the steeper quarter of real jet descents: at 400 ft a mile,
            # Cleveland's TRYBE4 was cleared from 15,000 ft 44 miles out, and the aircraft came to final 700 ft high.
            down = _feet(raw) - max(crossing or arrival.platform_ft, held)
            if not joined or down > distance_nm(raw["lat"], raw["lon"], *where) * restrictions.STEEPEST_FT_PER_NM:
                continue
        if not joined and locate(*where, arrival.threshold, arrival.course_true).along_nm < 3:
            continue  # beyond the runway, with no arrival leading there: the long way round, over the airport
        track = _track_nm(procedure_points(engine, approach, fix, airport), arrival.threshold) if joined else out
        all_the_way = distance_nm(raw["lat"], raw["lon"], *where) + max(out, track)
        if _feet(raw) - airport.elev_ft > all_the_way * DESCENT_FT_PER_NM + FAR_TOO_HIGH_FT:
            continue  # not to be lost on the way in by that fix: vectors, out and down first
        if max(crossing or arrival.platform_ft, held) - airport.elev_ft > max(out, track) * IAF_FT_PER_NM:
            continue  # held at the sector altitude to the fix, the flight could not get down from it in time
        miles = distance_nm(raw["lat"], raw["lon"], *where)
        if best is None or (not joined, miles) < best[0]:
            best = ((not joined, miles), fix, crossing, where, held != floor)
    return best[1:] if best else None


def _turns_onto_final(arrival: Arrival, raw: SimState, left: list[tuple[float, float]]) -> bool:
    """Whether an arrival that joins the approach on its final segment comes to it from abeam or from further out."""
    before = left[-2] if len(left) > 1 else (raw["lat"], raw["lon"])
    return _apart(bearing(*before, *left[-1]), arrival.course_true) <= ONTO_FINAL_DEG


def _published_to(engine: Engine, airport: Airport, arrival: Arrival, raw: SimState, where: tuple[float, float]) -> int | None:
    """The altitude the arrival publishes at `where`, an initial fix on it, for an aircraft flying the arrival that can
    come down its published altitudes all the way there: one at every waypoint ahead, none of them above the aircraft,
    no steeper than a jet descends, and not the long way round (`ROUNDABOUT_NM`). Else None, and the aircraft is kept
    to the floor of the terrain below.

    That floor is the highest ground of a whole grid cell, and the arrival is drawn between the mountains. Reno's
    TARVR2 allows 11,000 ft by SPOON, where the I L S begins; the grid there gives 13,300, and arrivals held at it to
    the fix came to final well above the glide path. Real ones cross SPOON at 11,000. A waypoint with no altitude in
    the data may have one on the chart, so it ends the search."""
    flight, plan, star = engine.flight, engine.flight.plan, _star(engine, airport)
    if not star or not plan or arrival.vectored or arrival.go_arounds or arrival.heading is not None:
        return None
    if flight.heading_assigned or flight.deviating or flight.emergency:
        return None
    ahead = points_ahead(flight.star_path, raw["lat"], raw["lon"])
    at_fix = next((index for index, point in enumerate(ahead[1]) if distance_nm(*point, *where) < 1.0), None) if ahead else None
    if ahead is None or at_fix is None:
        return None
    lowest: int | None = None
    miles, last = 0.0, (raw["lat"], raw["lon"])
    for point in ahead[1][: at_fix + 1]:
        miles += distance_nm(*last, *point)
        last = point
        lowest = restrictions.floor_at_ft(engine, star, airport, _star_runway(engine), route_fixes(plan.route), point)
        if lowest is None or lowest > _feet(raw) + 200:
            return None
    if miles > distance_nm(raw["lat"], raw["lon"], *where) + ROUNDABOUT_NM:
        return None
    return lowest if lowest is not None and _feet(raw) - lowest <= miles * restrictions.STEEPEST_FT_PER_NM else None


def _floor_to_fix(engine: Engine, airport: Airport, raw: SimState, safe: float) -> float:
    """The floor on the way direct to an initial fix from wherever the aircraft is: never below the minimum sector
    altitude, nor, beyond its 25 miles, below the minimum off-route altitude of the terrain under the aircraft;
    never below the field."""
    return max(
        safe,
        safe_floor_ft(engine, raw) if distance_nm(raw["lat"], raw["lon"], airport.lat, airport.lon) > MSA_RADIUS_NM else 0,
        airport.elev_ft + 1500,
    )


def _via_initial_fix(
    engine: Engine,
    station: AirportStation,
    issue: Issue | None,
    raw: SimState,
    callsign: str,
    lead: str,
    position: Position,
    safe: int,
    faa: bool,
    held: int | None = None,
) -> Reply | None:
    """An R NAV approach is not vectored: direct to its initial approach fix, and cleared for the procedure. `held`:
    the level an aircraft taken off a "descend via" has to be told (`_off_the_descend_via`)."""
    flight, arrival, airport = engine.flight, engine.flight.arrival, station.airport
    assert arrival is not None, "an arrival is cleared for its approach"
    floor = _floor_to_fix(engine, airport, raw, safe)
    found = _initial_fix(engine, airport, arrival, raw, position, floor)
    if not found or not arrival.procedure:
        return None
    fix, crossing_ft, where, down_star = found
    word = _fix_word(engine, fix, *where)
    # An I L S joined from the arrival: the flight stays on the arrival, which ends at the fix. So does any approach
    # reached down the arrival's own altitudes. Any other is direct.
    along = arrival.procedure.kind not in PROCEDURAL_KINDS or (
        _led_to_the_runway(engine, arrival) and _on_its_star(engine, arrival, airport, raw) is not None
    )
    star = _star(engine, airport) if down_star or along else None
    arrival.stage, arrival.via, arrival.heading, flight.direct_to = "procedure", fix, None, None if star else fix
    flight.heading_assigned = None
    arrival.plan = _plan_via(engine, arrival, airport, raw, fix, where, direct=not star)
    if down_star:
        assert star is not None and crossing_ft is not None, "down the arrival's altitudes, the last of them at the fix"
        return _down_the_arrival(engine, issue, raw, callsign, lead, star, crossing_ft, word, faa)
    altitude = max(crossing_ft or arrival.platform_ft, int(math.ceil(floor / 100) * 100))
    if star:
        name = spoken_name(star, engine.navaids, airport.lat, airport.lon)
        # Cleared for another arrival in this same call: that is said once.
        parts = [] if f"cleared {name} arrival, " in lead else [f"continue on the {name} arrival"]
    else:
        parts = [f"{'proceed' if faa else 'route'} direct {word}"]
    expect: dict = {}
    cleared = flight.cleared_ft if flight.cleared_ft is not None else _feet(raw)
    if altitude < min(cleared, _feet(raw) + 200):
        early = _early(raw, arrival.plan, where, altitude)
        flight.cleared_ft, flight.descent_given, flight.descent_discretion = altitude, True, early
        transition = _transition_ft(engine, airport.ident, faa)
        text = f"descend {'and maintain ' if faa else ''}{say.level(altitude, transition, faa)}"
        if early:
            text = f"cross {word} at or above {say.level(altitude, transition, faa)}"
        if altitude <= transition and not arrival.qnh_given and issue:
            arrival.qnh_given = True
            text += f", {engine._pressure(issue, faa)[0]}"
        parts.append(text)
        expect["altitude"] = altitude
    elif held is not None:
        parts.append(_hold_level(engine, airport, _feet(raw), held, faa))
        expect["altitude"] = held
    parts.append(f"cleared {arrival.words()} via {word}")
    parts.append("report established")
    if not arrival.approach_runway:
        expect["runway"] = arrival.runway
    return _reply(engine, f"{callsign}, {lead}{', '.join(parts)}", expect)


def _early(raw: SimState, plan: arrivalplan.Plan, where: tuple[float, float], altitude: float) -> bool:
    """Whether a descent now would leave the aircraft level and low for miles before the fix the approach begins at. The
    altitude is then one to cross the fix at, and the pilot chooses when to go down to it, as a controller clears an
    aircraft that is not on a published leg yet ("proceed direct Sea Isle, cross Sea Isle at or above two thousand one
    hundred, cleared ..."). A flight into Ocean City was sent from 8,000 to 2,100 ft with 45 miles to the fix."""
    miles, here = 0.0, (raw["lat"], raw["lon"])
    for leg in plan.legs:
        miles += distance_nm(*here, *leg.end)
        here = leg.end
        if distance_nm(*here, *where) < 1.0:
            break
    else:
        miles = distance_nm(raw["lat"], raw["lon"], *where)
    return miles > (_feet(raw) - altitude) / GLIDE_FT_PER_NM + EARLY_NM


def _down_the_arrival(
    engine: Engine,
    issue: Issue | None,
    raw: SimState,
    callsign: str,
    lead: str,
    star: Procedure,
    bottom_ft: int,
    word: str,
    faa: bool,
) -> Reply:
    """'Descend via the Tarvr two arrival, cleared I L S approach runway three five left via Spoon': down the
    arrival's published altitudes to the fix the approach begins at, and the approach from there. The altitudes on
    the way are the pilot's to meet. As in `_descend_via`, the level is said too elsewhere than under the FAA."""
    flight, arrival = engine.flight, engine.flight.arrival
    assert arrival is not None, "an arrival is cleared down its STAR"
    airport = engine.db.airport(arrival.airport)
    assert airport is not None, "an arrival is set up for an airport of the scenery"
    flight.cleared_ft, flight.descent_given, flight.descent_discretion, flight.via_arrival = bottom_ft, True, True, True
    flight.star, flight.via_to_ft = star.name, bottom_ft
    transition = _transition_ft(engine, airport.ident, faa)
    text = f"descend via the {spoken_name(star, engine.navaids, airport.lat, airport.lon)} arrival"
    expect: dict = {"via": star.name} if faa else {"altitude": bottom_ft}
    parts = [text if faa else f"{text}, {say.level(bottom_ft, transition, faa)}"]
    if bottom_ft <= transition and not arrival.qnh_given and issue:
        arrival.qnh_given = True
        parts.append(engine._pressure(issue, faa)[0])
    parts += [f"cleared {arrival.words()} via {word}", "report established"]
    if not arrival.approach_runway:
        expect["runway"] = arrival.runway
    return _reply(engine, f"{callsign}, {lead}{', '.join(parts)}", expect)


def _on_final(arrival: Arrival, raw: SimState) -> Position | None:
    """Where the aircraft is on final, when it is flying in along it; else None."""
    position = locate(raw["lat"], raw["lon"], arrival.threshold, arrival.course_true)
    # Inside the joining point counts only near the centreline: abeam the airport, forty miles to the side, the
    # flight is not on final, and the tower is out of range.
    # Not later than five miles out, however short final is: a short final is joined six miles out, and an aircraft
    # coming in beside the centreline was left with approach until two.
    inside = 0 < position.along_nm < max(arrival.final_nm - 4, TOWER_BY_NM) and position.cross_nm < CLOSE_NM
    # Flying in along final, not across or away from it on the way to an initial fix beyond the airport.
    inbound = abs((_heading_true(raw, arrival.course_true) - arrival.course_true + 180) % 360 - 180) < 90
    return position if inbound and (established(position, arrival.final_nm) or inside) else None


def on_the_approach(engine: Engine, arrival: Arrival | None, raw: SimState) -> bool:
    """Whether a pilot who reports established is believed: cleared for the approach and, on the radar, flying in
    near the final approach course, or, on an approach flown from its own initial fix, past that fix, and not a mile or
    more above either (one at 26,000 ft was sent to the tower from sixteen miles out). The report is
    taken wider than the hand-off the controller makes unasked (`_on_final`): a localiser coming in counts. Thirty
    miles to the side of final, on the way to the initial fix, does not."""
    if arrival is None or arrival.stage not in ON_APPROACH or "lat" not in raw:
        return False
    position = locate(raw["lat"], raw["lon"], arrival.threshold, arrival.course_true)
    airport = engine.db.airport(arrival.airport)
    to_run = max(position.distance_nm, _published_to_run_nm(engine, arrival, airport, raw) if airport else 0.0)
    if airport and _feet(raw) - (airport.elev_ft + to_run * GLIDE_FT_PER_NM) > NOT_ON_IT_FT:
        return False
    if _flying_procedure(engine, arrival, raw):
        return True
    inbound = abs((_heading_true(raw, arrival.course_true) - arrival.course_true + 180) % 360 - 180) < 90
    limit = max(arrival.final_nm + 3, LONG_FINAL_NM, arrival.cleared_nm + 1)
    return inbound and position.cross_nm < REPORTED_CROSS_NM and 0 < position.along_nm <= limit


def _not_established(engine: Engine, arrival: Arrival, callsign: str) -> Reply:
    """The answer to 'established' from an aircraft that is not: where it still has to get to, and the report again."""
    if arrival.stage == "procedure" and arrival.via and not arrival.via_reached:
        where = f"not yet at {_fix_word(engine, arrival.via, *arrival.threshold)}"
    else:
        where = "not yet on final"
    return _reply(engine, f"{callsign}, radar shows you {where}, continue, report established")


def _to_tower(engine: Engine, station: AirportStation, callsign: str) -> Reply:
    arrival = engine.flight.arrival
    assert arrival is not None, "an arrival is handed to the tower"
    arrival.stage = "tower"
    engine.flight.going_around = False  # the next approach, if the last was flown away from
    target = engine._handoff(station.airport, "tower", to_aircraft=True)
    if not target:
        words, expect = notower.advisory_words(engine, station.airport)
        return _reply(engine, f"{callsign}, {words}", expect)
    return _reply(engine, f"{callsign}, contact {target[0]} {target[1]}", {"frequency": target[2]})


def _arrival(
    engine: Engine,
    intent: Intent,
    station: AirportStation,
    issue: Issue | None,
    raw: SimState,
    variation: float,
    callsign: str,
    hello: str,
) -> Reply | None:
    flight = engine.flight
    faa = uses_faa_style(station.airport.ident)
    if "lat" not in raw:
        return None
    arrival = flight.arrival
    if arrival and arrival.airport == station.airport.ident and arrival.stage == "tower" and not flight.diverting:
        if intent.intent == "going_around":
            return go_around(engine, station, callsign, here=True)
        if intent.intent in (*CHECK_IN, "established", "request_climb", "request_descent", "request_hold", "request_visual"):
            target = engine._handoff(station.airport, "tower", to_aircraft=True)
            if target:  # handed on already: the tower has the flight
                return _reply(engine, f"{callsign}, contact {target[0]} {target[1]}", {"frequency": target[2]})
    final = intent.intent == "position_report" and intent.position == "final"
    if final and flight.arrival and flight.arrival.stage in ON_APPROACH:
        engine.flight.handoffs_held_until = 0.0
        return _to_tower(engine, station, callsign)  # on final with approach: over to the tower now
    if intent.intent == "established":
        if flight.arrival and flight.arrival.stage in ON_APPROACH:
            if not on_the_approach(engine, flight.arrival, raw):
                return _not_established(engine, flight.arrival, callsign)
            return _to_tower(engine, station, callsign)
        if flight.arrival and flight.arrival.airport == station.airport.ident:
            # Not cleared for the approach yet: the next vector if one is due, else an acknowledgement.
            return _vector(engine, station, issue, raw, variation, callsign, "", first=False) or _reply(
                engine, f"{callsign}, roger"
            )
        return None
    if intent.intent == "cancel_hold":
        if flight.arrival and flight.arrival.hold:
            return _leave_hold(engine, station, issue, raw, variation, callsign)
        return None
    # Going around: back from the tower. "Request lower" on first contact is a check-in: the descent comes with it.
    wanted = (*CHECK_IN, "going_around", "request_hold", "request_visual", "request_approach", "request_climb", "request_descent",
              "request_vectors", "request_short_approach")  # fmt: skip
    if intent.intent not in wanted:
        return None
    own = None
    if not flight.arrival or flight.arrival.airport != station.airport.ident:
        if vfr.visual(flight, raw) and intent.intent in ("request_approach", "request_short_approach"):
            own = flight.arrival, flight.runway
        if _setup_arrival(engine, station, issue, raw, intent) is None:
            return None
    arrival = flight.arrival
    assert arrival is not None, "set up above"
    lead = f"{hello}{_contact_word(faa)}, " if hello else ""
    if flight.plan and flight.plan.destination == station.airport.ident:
        _star(engine, station.airport)
        _star_to_runway(engine, station.airport, arrival.flown)
        lead += _new_star(engine, station.airport)
    if intent.intent == "request_visual" or (intent.intent == "request_approach" and intent.approach == "visual"):
        return _visual(engine, station, issue, raw, callsign, lead)
    if intent.intent == "request_approach":
        from . import answers

        other = answers.approach_to_runway(engine, intent, station, issue, raw, callsign, hello, faa, arrival.runway)
        return _or_on_its_own(flight, own, other or _other_approach(engine, intent, station, callsign, lead))
    if intent.intent == "request_climb" or (intent.intent == "request_descent" and not hello):
        return _arrival_level(engine, intent, station, raw, callsign, hello, faa)
    if intent.intent == "request_vectors" and not hello:
        return vectors_again(engine, station, issue, raw, variation, callsign, "")
    if intent.intent == "request_short_approach":
        return _or_on_its_own(flight, own, _short_approach(engine, station, issue, raw, variation, callsign, lead))
    asked = intent.intent == "request_hold"
    if not arrival.hold and arrival.stage in (None, "descend") and (asked or holding.wanted(engine, arrival)):
        found = holding.candidate(engine, station.airport, raw)
        if found:
            minutes = None if asked else engine._rng.choice(holding.DELAYS_MIN)

            def level_text(feet: int) -> str:
                return _level(engine, feet, station.airport.ident, faa)

            return holding.issue(engine, station, raw, callsign, lead, found, minutes, level_text)
        if asked:
            return _reply(engine, f"{callsign}, {lead}unable to hold, expect vectors")
    if asked and not arrival.hold:
        return _reply(engine, f"{callsign}, {lead}unable to hold" + (", continue present heading" if arrival.heading else ""))
    if arrival.hold:
        return _reply(engine, f"{callsign}, {lead.rstrip(', ')}" if lead else f"{callsign}, roger")
    # A call with nothing new to give is still answered: "roger" rather than the free-form fallback.
    return _vector(engine, station, issue, raw, variation, callsign, lead, first=True) or _reply(engine, f"{callsign}, roger")


def _or_on_its_own(flight: Flight, own: tuple[Arrival | None, str | None] | None, reply: Reply | None) -> Reply | None:
    """The answer to a visual flight's request for an approach. Refused one, and told to expect no other, it goes on
    by itself: `own` is what it had before the arrival was set up for the request."""
    if own is not None and (reply is None or ("unable" in reply.text and "expect" not in reply.text)):
        flight.arrival, flight.runway = own
    return reply


def _arrival_level(
    engine: Engine, intent: Intent, station: AirportStation, raw: SimState, callsign: str, hello: str, faa: bool
) -> Reply:
    """A level asked for while being vectored: lower down to where the approach is joined, never higher."""
    flight, arrival = engine.flight, engine.flight.arrival
    assert arrival is not None, "asked by an arrival"
    lead = f"{hello}{_contact_word(faa)}, " if hello else ""
    if arrival.stage in ON_APPROACH or arrival.stage == "tower":
        lower = intent.intent == "request_descent" and flight.cleared_ft is not None and flight.cleared_ft < _feet(raw) - 200
        if (
            lower
            and flight.cleared_ft is not None
            and arrival.via
            and flight.descent_discretion
            and _before_initial_fix(engine, arrival, raw)
        ):
            # It has been given lower, to cross the fix at: said again, as what it is.
            word = _fix_word(engine, arrival.via, raw["lat"], raw["lon"])
            level = _level(engine, flight.cleared_ft, station.airport.ident, faa)
            verb = "descend at pilot's discretion" if faa else "when ready, descend"
            return _reply(engine, f"{callsign}, {lead}{verb}, cross {word} at or above {level}", {"altitude": flight.cleared_ft})
        # Cleared for the approach: its own levels apply, and no other level is given now.
        return _reply(engine, f"{callsign}, {lead}unable, continue the {arrival.words()}")
    ceiling = flight.cleared_ft if flight.cleared_ft is not None else int(_feet(raw))
    return _level_request(engine, intent, station, raw, callsign, lead, faa, floor=arrival.platform_ft, ceiling=ceiling)


def _visual(
    engine: Engine, station: AirportStation, issue: Issue | None, raw: SimState, callsign: str, lead: str
) -> Reply | None:
    """'Field in sight': a visual approach when the weather and the distance allow it, and over to the tower."""
    arrival, airport = engine.flight.arrival, station.airport
    assert arrival is not None, "asked by an arrival"
    if arrival.stage == "tower":
        return None
    miles = distance_nm(raw["lat"], raw["lon"], *engine._threshold(airport, arrival.runway))
    if miles > VISUAL_WITHIN_NM or not _weather_allows(issue, VISUAL_VISIBILITY_SM, VISUAL_CEILING_FT):
        if arrival.approach == "visual":
            return _reply(engine, f"{callsign}, {lead}roger, continue present heading")
        return _reply(engine, f"{callsign}, {lead}unable visual approach, expect {arrival.words()}")
    arrival.approach, arrival.approach_runway, arrival.hold, arrival.heading = "visual", None, None, None
    engine.flight.heading_assigned = None
    arrival.procedure = None
    arrival.course_true = next(heading for rw in airport.runways for ident, heading in rw.ends() if ident == arrival.runway)
    arrival.threshold, arrival.stage = engine._threshold(airport, arrival.runway), "tower"
    text = f"{callsign}, {lead}cleared visual approach runway {say.runway(arrival.runway)}"
    expect: dict = {"runway": arrival.runway}
    target = engine._handoff(airport, "tower", to_aircraft=True)
    if target:
        text += f", contact {target[0]} {target[1]}"
        expect["frequency"] = target[2]
    else:
        words, advisory = notower.advisory_words(engine, airport)
        text, expect = f"{text}, {words}", {**expect, **advisory}
    return _reply(engine, text, expect)


def _traffic_on_final(engine: Engine, arrival: Arrival, airport: Airport, raw: SimState) -> bool:
    """Whether another aircraft is on final where this one would join it: the reason a controller keeps a speed or
    a longer final. Only with traffic switched on."""
    if not engine.traffic_enabled:
        return False
    return engine.fit.final(raw, airport, arrival.flown, arrival.final_nm + 4, fitting.EXTEND) is not None


def speed_said(text: str) -> bool:
    """Whether an instruction gave a speed to fly."""
    return "reduce speed" in text or " knots until " in text


def _speed_needed(arrival: Arrival, airport: Airport, raw: SimState) -> str | None:
    """Why a speed given for the approach is not taken off for the asking: the aircraft is on its base leg, about to
    be turned onto final, or it is high for the miles it has left, and slowing down is how it gets down."""
    if arrival.stage == "base":
        return "for the turn onto final"
    if arrival.stage != "tower" and "lat" in raw:
        position = locate(raw["lat"], raw["lon"], arrival.threshold, arrival.course_true)
        to_run = miles_to_run(position, arrival.final_nm, arrival.stage)
        if _feet(raw) - airport.elev_ft > to_run * speeds.PATH_FT_PER_NM + speeds.HIGH_BY_FT:
            return "for the descent"
    return None


def speed_request(
    engine: Engine, intent: Intent, station: AnyStation, raw: SimState, callsign: str, hello: str, unable: bool = False
) -> Reply | None:
    """'Request high speed', 'request normal speed', 'unable one six zero knots', 'request to slow down'.

    Slowing down is the pilot's own to do when no speed is being held, and is given. A speed assigned for the
    approach is taken off when nobody is on final ahead; with traffic there, it stands, and the pilot is told why.
    So it does on the base leg and for an aircraft that is high for its miles, where the speed is what the turn onto
    final or the descent needs; a pilot who is `unable` to fly it is not held to it.
    More than two five zero knots below ten thousand feet is refused where the rules do not let a controller give it."""
    flight, faa = engine.flight, _faa(station)
    lead = f"{hello}{_contact_word(faa)}, " if hello else ""
    arrival, airport = flight.arrival, station.airport
    mine = arrival if arrival and airport and arrival.airport == airport.ident and not flight.diverting else None
    if bool(raw.get("on_ground", True)):
        return None
    given = mine.speed_kt if mine else None
    flown = raw.get("ias_kt")
    slower = intent.speed is not None and intent.speed < (given or flown or intent.speed) - 5
    if slower:
        if mine:
            mine.speed_free, mine.speed_kt, mine.speed_until_nm = True, None, None
        return _reply(engine, f"{callsign}, {lead}roger, reduce speed at your discretion")
    if mine and airport and given:
        if _traffic_on_final(engine, mine, airport, raw):
            knots = say.digits(given)
            return _reply(engine, f"{callsign}, {lead}unable, traffic ahead on final, maintain {knots} knots")
        needed = None if unable else _speed_needed(mine, airport, raw)
        if needed:
            return _reply(engine, f"{callsign}, {lead}unable, maintain {say.digits(given)} knots {needed}")
        mine.speed_free, mine.speed_kt, mine.speed_until_nm = True, None, None
        return _reply(engine, f"{callsign}, {lead}roger, resume normal speed")
    if mine and mine.speed_free and intent.speed is None and not unable:
        return _reply(engine, f"{callsign}, {lead}roger, resume normal speed")  # given already
    fast = intent.speed is None or intent.speed > speeds.USUAL_KT
    if fast and faa and _feet(raw) < 10000:
        # Not a controller's to give in the United States: two five zero knots below ten thousand feet is the rule.
        return _reply(engine, f"{callsign}, {lead}unable, maintain two five zero knots or less below one zero thousand")
    if mine:
        mine.speed_free = True
    return _reply(engine, f"{callsign}, {lead}no speed restrictions")


def _short_approach(
    engine: Engine, station: AirportStation, issue: Issue | None, raw: SimState, variation: float, callsign: str, lead: str
) -> Reply:
    """'Request short approach': final is joined as close in as the approach's own altitude allows, when the
    aircraft is not yet on it and nobody is on final where it would turn in."""
    arrival, airport = engine.flight.arrival, station.airport
    assert arrival is not None, "asked by an arrival"
    if arrival.stage in ON_APPROACH or arrival.stage == "tower":
        return _reply(engine, f"{callsign}, {lead}unable, continue the {arrival.words()}")
    if arrival.hold or arrival.unavailable:
        return _reply(engine, f"{callsign}, {lead}unable short approach")
    safe = _safe_ft(engine, airport, raw, arrival.threshold, arrival.course_true)
    if pattern_ft(arrival.platform_ft, safe) > arrival.platform_ft + SHORT_PATTERN_ABOVE_FT:
        # High ground: the downwind leg is flown far above the altitude final is joined at, and the miles of a long
        # final are what gets the aircraft down from there. None of them are given away.
        return _reply(engine, f"{callsign}, {lead}unable short approach due to terrain")
    # No closer than a three degree path from the joining altitude allows: closer in, the path is below it.
    shortest = max(SHORT_FINAL_NM, math.ceil((arrival.platform_ft - airport.elev_ft) / 320))
    if _traffic_on_final(engine, arrival, airport, raw):
        return _reply(engine, f"{callsign}, {lead}unable short approach, traffic on final")
    # A length of final is promised only to an aircraft that can be turned onto it: on the downwind or the base leg
    # and down near the altitude final is joined at. Further out or higher, its height decides where it is turned in.
    near = arrival.stage in ("downwind", "base") and _feet(raw) <= arrival.platform_ft + SHORT_PROMISED_ABOVE_FT
    if shortest >= arrival.final_nm:
        if not near:  # given already, or as short as it gets
            return _reply(engine, f"{callsign}, {lead}{'roger,' if arrival.short else 'unable'} short approach")
        return _reply(engine, f"{callsign}, {lead}unable shorter, expect a {say.digits(round(arrival.final_nm))} mile final")
    arrival.final_nm, arrival.short = shortest, True
    given = _vector(engine, station, issue, raw, variation, callsign, f"{lead}roger, short approach, ", first=False)
    expect = f", expect a {say.digits(shortest)} mile final" if near else ""
    return given or _reply(engine, f"{callsign}, {lead}roger, short approach{expect}")


def _other_approach(engine: Engine, intent: Intent, station: AirportStation, callsign: str, lead: str) -> Reply | None:
    """'Request the R NAV approach': given when one is published for the runway and final has not been joined."""
    arrival = engine.flight.arrival
    assert arrival is not None, "asked by an arrival"
    family = intent.approach
    if family not in FAMILY_WORDS:
        return None
    if arrival.stage in ("intercept", "tower"):
        return _reply(engine, f"{callsign}, {lead}unable, continue the {arrival.named} approach")
    fixes = arrival_fixes(engine, station.airport)
    found = choose_approach(engine.procedures(station.airport.ident), arrival.flown, family, intent.variant, fixes)
    if not found:
        runway = say.runway(arrival.flown)
        return _reply(
            engine, f"{callsign}, {lead}unable, no {FAMILY_WORDS[family]} approach runway {runway}, expect {arrival.words()}"
        )
    engine.flight.requested_approach, engine.flight.requested_variant = family, intent.variant
    arrival.approach, arrival.missed_ft, arrival.procedure = found.spoken, found.missed_ft, found
    arrival.variant = found.variant
    # The next tick starts again for this approach: by its initial fix if it has one, otherwise by vectors.
    arrival.stage, arrival.heading = ("descend" if arrival.stage else None), None
    if found.platform_ft and arrival.short:
        arrival.platform_ft = _platform(found, station.airport)  # the short final it was given stays
    elif found.platform_ft:
        safe = _safe_ft(engine, station.airport, engine.last_raw, arrival.threshold, arrival.course_true)
        arrival.platform_ft, arrival.final_nm = _fit_final(
            engine, found, station.airport, arrival.threshold, arrival.course_true, arrival.join_rank, arrival.ahead, safe
        )
    return _reply(engine, f"{callsign}, {lead}roger, expect {arrival.words()}")


def replan(engine: Engine, station: AirportStation, issue: Issue | None, raw: SimState) -> Arrival | None:
    """The arrival planned again from where it is, for the runway now wanted. None when nothing changes."""
    flight = engine.flight
    old = flight.arrival
    assert old is not None, "there is an arrival to plan again"
    flight.runway = None
    new = _setup_arrival(engine, station, issue, raw, Intent())
    if new is None or new.runway == old.runway:
        flight.arrival, flight.runway = old, old.runway
        return None
    new.qnh_given, new.delay_decided = old.qnh_given, True
    new.stage = "descend" if old.stage else None  # the next tick gives the vectors for the new runway
    new.star_joined, new.star_flown = old.star_joined, old.star_flown or old.heading is not None
    _star_to_runway(engine, station.airport, new.flown)  # and the arrival is flown to it
    return new


def _runway_change(engine: Engine, station: AirportStation, issue: Issue | None, raw: SimState, callsign: str) -> Reply | None:
    """The runway in use has changed under an arrival that is not yet on final: a new approach, new vectors."""
    flight = engine.flight
    old = flight.arrival
    assert old is not None, "there is an arrival to change"
    flight.runway, flight.arrival = None, None  # chosen afresh, not kept from the arrival being replaced
    new = _setup_arrival(engine, station, issue, raw, Intent())
    if new is None or new.runway == old.runway:
        flight.arrival, flight.runway = old, old.runway
        return None
    new.qnh_given, new.delay_decided = old.qnh_given, True
    new.stage = "descend"  # already being worked by this controller: the next tick gives the new vectors
    new.star_joined, new.star_flown = old.star_joined, old.star_flown or old.heading is not None
    # The arrival is flown to the new runway: its part for that runway in place of the old one's. Kept on the old
    # part, which leads nowhere near the new runway's pattern, the aircraft was taken off its arrival at once.
    _star_to_runway(engine, station.airport, new.flown)
    arrival = _new_star(engine, station.airport)
    return _reply(engine, f"{callsign}, runway change, {arrival}expect {new.words()}", {"runway": new.runway})


def divert(
    engine: Engine,
    intent: Intent,
    station: AnyStation,
    raw: SimState,
    variation: float,
    callsign: str,
    lead: str,
    hello: str = "",
) -> Reply:
    """A diversion: cleared to the alternate, the nearest suitable airport or the one asked for, and handed on. From far
    enough out it is by way of the arrival that leads in from there; nearer, or in an emergency, on a heading. Once that
    is read back the pilot is told the approach to expect, and asked what the controllers there will want to know."""
    from . import emergency, reroute

    flight, plan = engine.flight, engine.flight.plan
    asked = " ".join((intent.destination or "").split())
    emergency.note(flight, intent, engine.now())
    offered = engine.db.airport(flight.offered) if flight.offered else None
    if NEAREST.search(asked.lower()) or (not asked and flight.emergency and flight.offered):
        near = None if flight.offered else emergency.suitable(engine, raw)
        asked = flight.offered or (near[1].ident if near else "")
        if not asked:
            return _reply(engine, f"{callsign}, {hello}no suitable airport within range, say intentions")
    alternate = engine.db.airport(plan.alternate) if plan and plan.alternate else None
    # Named, it is that airport or a question, never another one; "request diversion" alone is to the alternate filed.
    target = engine._destination_airport(asked) if asked else alternate
    if offered and asked.lower() in (offered.ident.lower(), offered.spoken_name.lower()):
        target = offered  # also one whose code or name would not be enough by itself
    if target is None and alternate and (asked.lower() in (alternate.spoken_name.lower(), "alternate", "the alternate")):
        target = alternate
    if target is None or "lat" not in raw:
        return _reply(engine, f"{callsign}, {lead}say the four letter code of the airport you are diverting to")
    faa = _faa(station)
    feet = _feet(raw)
    miles = distance_nm(raw["lat"], raw["lon"], target.lat, target.lon)
    safe = _safe_toward(engine, raw, target, miles)
    level = max(miles * 150 + target.elev_ft + 3000, safe + 1000)
    level = int(max(min(math.ceil(level / 1000) * 1000, DIVERSION_TOP_FT), math.ceil(safe / 1000) * 1000))
    on_vectors = flight.emergency or oceanic(station)
    way = None if on_vectors else reroute.way_in(engine, raw, target)
    if way and feet > level:
        level = int(round(feet / 1000) * 1000)  # the descent is the arrival's, when it comes to it
    elif flight.emergency and flight.nature in emergency.CABIN and flight.cleared_ft:
        level = min(level, max(flight.cleared_ft, int(math.ceil(safe / 1000) * 1000)))  # not back up without its cabin
    left_from = station.airport.ident if station.airport else (plan.destination if plan else None)
    base = plan or _blank_plan()
    # An airport's controller takes the flight on as one that leaves there. With a centre it still comes from where it
    # took off: the airport it is no longer going to is not one it has been to.
    came_from = station.airport.ident if station.airport else base.origin or flight.origin_ident
    flight.plan = replace(
        base, origin=came_from, destination=target.ident, route=[way[1][0]] if way else [], sid=None,
        star=way[0].name if way else None, departure_runway=None, arrival_runway=None, cruise_ft=level, alternate=None,
    )  # fmt: skip
    # On a frequency several airports share, it is now this one's station that is meant.
    prefer_airports([left_from, target.ident])
    engine.share_plan_runways()  # the new plan names no runway: the old one's no longer sets any airport's runways
    flight.new_destination()
    flight.rules, flight.destination, flight.diverting = "IFR", target.spoken_name, True
    flight.diverted_at = (raw["lat"], raw["lon"])
    if station.airport:
        flight.origin_ident = station.airport.ident
    flight.cleared_ft = level
    flight.descent_given = way is None and level < feet - 500  # the centre's next one is below it, not from up here
    heading = round(((bearing(raw["lat"], raw["lon"], target.lat, target.lon) + variation) % 360) / 5) * 5 % 360 or 360
    current = _heading_mag(raw, heading)
    turn = "fly" if abs((heading - current + 180) % 360 - 180) < 8 else f"turn {turn_direction(current, heading)}"
    ident = station.airport.ident if station.airport else None
    spoken = _level(engine, level, ident, faa)
    if level > feet + 500:
        vertical = f"{'climb and maintain' if faa else 'climb'} {spoken}"
    elif level < feet - 500:
        vertical = f"{'descend and maintain' if faa else 'descend'} {spoken}"
    else:
        vertical = f"maintain {spoken}"
    if way:
        star, first = way
        flight.route_points, flight.direct_to = [first], first[0]
        _star(engine, target)
        flight.star = star.name
        named = spoken_name(star, engine.navaids, target.lat, target.lon)
        route, expect = f"via direct {_fix_word(engine, *first)}, {named} arrival", {"altitude": level}
    else:
        route, expect = f"{turn} heading {say.heading(heading)}", {"heading": heading, "altitude": level}
    reply = _reply(engine, f"{callsign}, {lead}cleared to {target.spoken_name}, {route}, {vertical}", expect)
    reply.on_correct = _after_divert(engine, target, raw)
    return reply


def _safe_toward(engine: Engine, raw: SimState, target: Airport, miles: float) -> int:
    """The level that clears the terrain here and over the next miles of a straight line to `target`."""
    steps = [min(step, miles) / max(miles, 1.0) for step in (0, *DIVERSION_CLEARS_NM)]
    along = [between(raw["lat"], raw["lon"], target.lat, target.lon, part) for part in steps]
    here = max(safe_floor_ft(engine, {"lat": lat, "lon": lon}) for lat, lon in along)
    round_it = (engine.navfix.airport_safe_ft(target.ident) if engine.navfix and miles <= MSA_RADIUS_NM + 5 else None) or 0
    return max(here, round_it)


NEAREST = re.compile(r"\b(nearest|closest)\b")


def _after_divert(engine: Engine, target: Airport, raw: SimState) -> str:
    """Said once the new clearance is read back: the approach to expect there, and what is still to be told."""
    from . import answers, emergency

    expected = answers.expected_approach(engine, target, None, raw)
    wanted = emergency.ask(engine.flight)
    return ", ".join(([f"expect {expected}"] if expected else []) + ([wanted] if wanted else []))


def vectors_again(
    engine: Engine, station: AnyStation, issue: Issue | None, raw: SimState, variation: float, callsign: str, hello: str
) -> Reply | None:
    """'Request vectors' while on the arrival: out of a hold or off the approach, and onto vectors for final again."""
    arrival = engine.flight.arrival
    if arrival is None or is_centre(station) or arrival.airport != station.airport.ident or arrival.stage == "tower":
        return None
    if arrival.hold:
        return _leave_hold(engine, station, issue, raw, variation, callsign)
    arrival.vectored = True
    if arrival.stage in ON_APPROACH:
        # Not able to join it as cleared: the approach is flown from vectors instead, not from an initial fix.
        arrival.stage, arrival.via, engine.flight.direct_to = "descend", None, None
        arrival.procedure = None if arrival.procedure and arrival.procedure.kind in PROCEDURAL_KINDS else arrival.procedure
    given = _vector(engine, station, issue, raw, variation, callsign, f"{hello}roger, ", first=False)
    if given:
        if not re.search("heading|vectors|approach", given.text):  # a level alone does not answer the question
            given.text += f", expect vectors for the {arrival.words()}"
        return given
    if arrival.heading is not None:
        heading = arrival.heading
        return _reply(engine, f"{callsign}, {hello}roger, fly heading {say.heading(heading)}", {"heading": heading})
    return _reply(engine, f"{callsign}, {hello}roger, expect vectors for the {arrival.words()}")


def _vectors_to_track(
    engine: Engine, station: AnyStation, raw: SimState, variation: float, callsign: str, hello: str, part: str
) -> Reply | None:
    """'Request vectors' off the arrival: a heading back to the departure or to the filed route."""
    if oceanic(station):
        return None  # no radar over the ocean: nobody to give a heading
    flight = engine.flight
    track = "departure" if part == "departure" and flight.sid_fixes else "route"
    return rejoin(engine, track, raw, variation, callsign, hello, heading=True, faa=_faa(station))


def rejoin(
    engine: Engine, track: str, raw: SimState, variation: float, callsign: str, hello: str, heading: bool, faa: bool
) -> Reply | None:
    """Back to a track the flight has left: direct to its next waypoint, or a heading toward it when vectors
    are asked for. None when the engine knows no waypoint of that track."""
    from . import questions
    from .airways import next_point

    if "lat" not in raw:
        return None
    ahead = next_point(questions.track_points(engine, track), raw["lat"], raw["lon"])
    if ahead is None:
        return None
    name, lat, lon = ahead
    flight = engine.flight
    if heading or not name:
        target = questions.heading_to(raw, lat, lon, variation)
        current = _heading_mag(raw, target)
        turn = "fly" if abs((target - current + 180) % 360 - 180) < 8 else f"turn {turn_direction(current, target)}"
        what = "your filed route" if track == "route" else f"the {track}"
        if name:
            word = _fix_word(engine, name, lat, lon)
            text = f"roger, {turn} heading {say.heading(target)}, vectors to rejoin {what}, direct {word} when able"
        else:
            text = f"roger, {turn} heading {say.heading(target)}, vectors to rejoin {what}"
        return _reply(engine, f"{callsign}, {hello}{text}", {"heading": target})
    flight.direct_to = name
    word = _fix_word(engine, name, lat, lon)
    return _reply(engine, f"{callsign}, {hello}roger, {'proceed' if faa else 'route'} direct {word}")


def _blank_plan() -> FlightPlan:
    from .flightplan import FlightPlan

    return FlightPlan()


def _leave_hold(
    engine: Engine, station: AirportStation, issue: Issue | None, raw: SimState, variation: float, callsign: str, lead: str = ""
) -> Reply:
    """End the hold and go straight to vectors."""
    arrival = engine.flight.arrival
    assert arrival is not None, "there is an arrival to take out of its hold"
    arrival.hold, arrival.stage, arrival.star_flown = None, None, True  # vectors from the hold, not the rest of its arrival
    reply = _vector(engine, station, issue, raw, variation, callsign, f"{lead}leave the hold, ", first=False)
    return reply or _reply(engine, f"{callsign}, {lead}leave the hold, expect vectors")


def go_around(engine: Engine, station: AirportStation, callsign: str, here: bool = False, order: str = "") -> Reply:
    """Tower's reply to an instrument flight going around: climb, back to approach for new vectors. `order`: the
    tower's own, which sends it around. `here`: said by approach itself, to a flight it had sent to the tower: it
    keeps the flight. So does a tower with no approach controller, where the pilot flies the approach again."""
    flight, airport = engine.flight, station.airport
    arrival = flight.arrival if flight.arrival and flight.arrival.airport == airport.ident else None
    target = None if here else engine._handoff(airport, "approach", to_aircraft=True)
    faa = uses_faa_style(airport.ident)
    said_before = flight.going_around  # ordered a moment ago, and now the pilot says it too: one go-around, not two
    flight.go_around()
    flight.direct_to = None
    if arrival:
        arrival.stage, arrival.heading, arrival.speed_kt, arrival.extended = None, None, None, False
        arrival.via = None
        arrival.go_arounds += 0 if said_before else 1
        flight.go_arounds = arrival.go_arounds
    # The published missed approach when the sim's data has one, otherwise straight ahead to the joining altitude.
    if arrival:
        missed_ft = arrival.missed_ft if arrival.approach != "visual" else None
        feet = max(missed_ft or 0, arrival.platform_ft)
    else:
        # Never with an approach controller: the pilot's own approach, to the runway the tower gave.
        approach = choose_approach(engine.procedures(airport.ident), flight.runway) if flight.runway else None
        missed_ft = approach.missed_ft if approach else None
        feet = missed_ft or int(math.ceil((airport.elev_ft + 3000) / 1000) * 1000)
    published = bool(missed_ft)
    # From where the aircraft is: a go-around called high (above the missed approach altitude) is not told to climb.
    now_ft = _feet(engine.last_raw)
    # And on its way there from here, also when it is the level it left for the approach: not a level it has bust.
    flight.cleared_ft = flight.level_seen = feet
    flight.level_from_ft, flight.bust_called_for = now_ft, None
    level = _level(engine, feet, airport.ident, faa)
    if now_ft > feet + 300:
        verb = "descend and maintain" if faa else "descend"
    elif now_ft > feet - 300:
        verb = "maintain"
    else:
        verb = "climb and maintain" if faa else "climb"
    if published:
        how = "fly the published missed approach" if faa else "standard missed approach"
    else:
        how = "fly runway heading"
    flight.heading_assigned = None
    if here:
        return _reply(engine, f"{callsign}, roger, {how}, {verb} {level}", {"altitude": feet})
    if not target:
        again = f", report final runway {say.runway(flight.runway)}" if flight.runway else ", report final"
        return _reply(engine, f"{callsign}, {order or 'roger'}, {how}, {verb} {level}{again}", {"altitude": feet})
    text = f"{callsign}, {order or 'roger'}, {how}, {verb} {level}, contact {target[0]} {target[1]}"
    return _reply(engine, text, {"altitude": feet, "frequency": target[2]})


# ---- calls the controller makes unprompted ----------------------------------


def after_takeoff(engine: Engine, airport: Airport, raw: SimState) -> tuple[str, str, str] | None:
    """Who the tower hands a departing IFR flight to: departure, else approach, else the centre."""
    for kind in ("departure", "approach"):
        target = engine._handoff(airport, kind, raw)
        if target:
            return target
    if engine.centers and "lat" in raw:
        # The centre here, or where no centre covers the airport, the one the flight is climbing into.
        place = _centre_place(engine, raw)
        center = engine.centers.at(*place, _feet(raw)) if place else None
        if center and place != (raw["lat"], raw["lon"]):
            engine.flight.sector_ahead = engine.flight.told_sector = center.name  # sent on before reaching it
        if center and place:
            station = engine.centers.station_for(center, (*place, _feet(raw)), engine.db)
            engine.centers.expect(station.khz, center)
            expect_station(station.khz, station.key)
            return station.callsign, say.frequency(station.khz), f"{station.khz / 1000:.3f}"
    return None


def _centre_place(engine: Engine, raw: SimState) -> tuple[float, float] | None:
    """Where to look for the centre to hand a departure to: where the aircraft is, or, where no centre covers that
    (the sim's data has holes), the first place ahead on its heading that one does."""
    if not engine.centers or "lat" not in raw:
        return None
    here = (raw["lat"], raw["lon"])
    # Along the way the flight is going (toward its destination), not the heading of the moment: a climb-out turns.
    plan = engine.flight.plan
    destination = engine.db.airport(plan.destination) if plan and plan.destination else None
    track = bearing(*here, destination.lat, destination.lon) if destination else _heading_true(raw, 0.0)
    onward = raw.copy()
    onward["heading_true"] = track
    places = [here, *(_ahead(onward, miles) for miles in range(10, DEPARTURE_LOOK_NM + 1, 10))]
    return next((place for place in places if engine.centers.at(*place, _feet(raw))), None)


def _in_airspace(station: CenterStation, raw: SimState) -> bool:
    """In the centre's airspace, or just short of its boundary (sent on a little before it)."""
    return station.center.contains(raw["lat"], raw["lon"]) or station.center.near(raw["lat"], raw["lon"], NEAR_DEG)


def _ahead(raw: SimState, miles: float | None = None) -> tuple[float, float]:
    """Where the aircraft will be in a minute and a half, or `miles` further on, on its present heading."""
    if miles is None:
        miles = max(BOUNDARY_AHEAD_NM, (raw.get("groundspeed_ms") or 0.0) * 1.944 * BOUNDARY_AHEAD_S / 3600)
    track = math.radians(_heading_true(raw, 0.0))
    lat = raw["lat"] + miles / 60 * math.cos(track)
    lon = wrap_lon(raw["lon"] + miles / 60 * math.sin(track) / max(math.cos(math.radians(raw["lat"])), 0.05))
    return lat, lon


def _handoff_nm(engine: Engine, destination: Airport) -> float:
    """How far out the centre hands the flight to the destination: to approach at 45 miles; to a tower with
    no approach controller only once it is in the tower's range."""
    approach = engine._handoff(destination, "approach") or notower.centre_brings_in(engine, destination)
    return APPROACH_HANDOFF_NM if approach else TOWER_HANDOFF_NM


def _to_approach(
    engine: Engine, station: AnyStation, destination: Airport, raw: SimState, callsign: str, lead: str = ""
) -> Reply:
    """'Contact approach', from a centre. Said once by each centre: if the pilot turns up on another centre
    without having reached approach, that one says it too."""
    flight = engine.flight
    if notower.centre_brings_in(engine, destination):
        its_own = notower.to_its_centre(engine, station, destination, raw, callsign, lead)
        if its_own is not None:
            flight.told_approach, flight.approach_told_by = True, station.key
            return its_own
    target = engine._handoff(destination, "approach", raw) or engine._handoff(destination, "tower", raw)
    flight.told_approach, flight.approach_told_by, flight.sector_ahead = True, station.key, None
    if not target:
        # Nobody to hand the flight to: an airfield without a controller. The pilot is released to its frequency.
        return _reply(engine, f"{callsign}, {lead}radar service terminated, frequency change approved")
    return _reply(engine, f"{callsign}, {lead}contact {target[0]} {target[1]}", {"frequency": target[2]})


def _approach_missed(engine: Engine, station: CenterStation) -> bool:
    """Told to contact approach, not with approach yet, and now talking to a centre that did not say it."""
    flight = engine.flight
    return flight.told_approach and flight.arrival is None and flight.approach_told_by != station.key


def _centre_handoff(
    engine: Engine,
    raw: SimState,
    callsign: str,
    exclude: Center | None = None,
    where: tuple[float, float] | None = None,
    khz: int | None = None,
) -> Reply | None:
    """'Contact the next centre': the one at `where`, or where the aircraft is. `khz` is the frequency the
    flight is on, when it is with a centre."""
    if not engine.centers:
        return None
    lat, lon = where or (raw["lat"], raw["lon"])
    center = engine.centers.at(lat, lon, _feet(raw))
    if center is None or center is exclude:
        return None
    # Two sectors can carry one name with different frequencies (a centre's lower and upper airspace, or a
    # piece of it apart): the flight is with that centre already only if the frequency it is on is worked there.
    if engine.flight.told_sector == center.name and (khz is None or center.has_frequency(khz)):
        return None
    left = engine.flight.left_sector
    if left:
        since = distance_nm(raw["lat"], raw["lon"], left[1], left[2])
        came_from = left[0] == center.name and (len(left) < 4 or left[3] is None or center.has_frequency(left[3]))
        # Along a ragged boundary, or where sectors are split by level: not back to the centre it has just
        # come from, and no second hand-off on the heels of the first.
        if since < MIN_STAY_NM or (came_from and since < BACK_AGAIN_NM):
            return None
    if exclude is not None:
        engine.flight.left_sector = (exclude.name, raw["lat"], raw["lon"], khz)
    engine.flight.told_sector = center.name
    engine.flight.sector_ahead = center.name if where else None
    station = engine.centers.station_for(center, (lat, lon, _feet(raw)), engine.db)
    engine.centers.expect(station.khz, center)
    expect_station(station.khz, station.key)  # and not an airport's controller that shares the frequency
    text = f"{callsign}, contact {station.callsign} {say.frequency(station.khz)}"
    return _reply(engine, text, {"frequency": f"{station.khz / 1000:.3f}"})


def _contiguous_us(ident: str) -> bool:
    return len(ident) == 4 and ident.startswith("K")


def _descent_lead_nm(ident: str, feet: float = 45000) -> int:
    """How much sooner than elsewhere a descent to this airport begins, from this level: in the contiguous United
    States only, and the more the higher the cruise."""
    if not _contiguous_us(ident):
        return 0
    return next(miles for below, miles in US_DESCENT_EARLY_NM if feet < below)


def _descent_due(
    engine: Engine,
    station: CenterStation,
    raw: SimState,
    callsign: str,
    destination: Airport,
    remaining: float,
    gate: float,
    faa: bool,
) -> Reply | None:
    """The first descent, or the next step down, when a three degree path to the hand-off needs it; else None."""
    flight = engine.flight
    cleared = flight.cleared_ft or 0
    goal = _handoff_level(engine, destination, raw)
    # Three degrees is about 300 ft per mile; where descents begin early, ten miles in hand for slowing down and more.
    ident, feet = destination.ident, _feet(raw)
    in_hand, early = (10, _descent_lead_nm(ident, feet)) if _contiguous_us(ident) else (0, AHEAD_NM)
    # The later start below flight level 240 is of flights that cruise there: one on its way down from higher is
    # stepped down through those levels with the lead it had above them.
    margin = gate + 10 + _descent_lead_nm(ident, max(feet, US_DESCENT_EARLY_NM[0][0]))
    if not flight.descent_given:
        # From a low cruise the level is left later when the arrival adds miles, as the level it goes down to is
        # higher. From a high one it is not: real crews start down where they would for the straight line.
        start = _descent_target(engine, destination, raw, track=feet < LOW_CRUISE_FT)
        if gate < APPROACH_HANDOFF_NM and start > _clear_target(engine, destination, track=feet < LOW_CRUISE_FT):
            # High ground holds it up, and a tower takes it 25 miles out: what is left to lose there takes all of those.
            in_hand = 10  # so it is down to that level in good time (Zhob to Qazvin, over the threshold at 5,300 ft)
        needed = (feet - start) / 300 + gate + in_hand
        if remaining <= needed + early:
            # Given before the path needs it: when to start down is the pilot's to choose.
            return _descent(engine, station, raw, callsign, "", faa, discretion=remaining > needed)
    elif cleared > goal and _near_cleared(engine, raw):
        # The next step waits for the distance too: an aircraft that came down quickly is held at its
        # level until a three degree path needs the next one, not sent lower a hundred miles out.
        if remaining <= (cleared - goal) / 300 + margin + STEP_LEAD_NM:
            target = _next_level(cleared, _feet(raw), goal, _descent_step_ft(engine, cleared), DESCENT_REST_FT)
            return _descend(engine, target, destination.ident, faa, callsign, "")
    return None


def _crossing_missed(engine: Engine, crossing: Constraint, raw: SimState, ident: str, faa: bool, callsign: str) -> Reply | None:
    """What the controller says when a SID crossing is flown outside its restriction: too low, too high or too fast."""
    feet = _feet(raw)
    word = _fix_word(engine, crossing.fix, crossing.lat, crossing.lon)
    lower = crossing.lower_ft
    if crossing.altitude_ft and lower and feet < lower - 400:
        level = _level(engine, lower, ident, faa)
        return _reply(
            engine, f"{callsign}, you were to cross {word} at or above {level}, expedite climb", event="restriction_missed"
        )
    if crossing.altitude_ft and crossing.upper and feet > crossing.altitude_ft + 400:
        level = _level(engine, crossing.altitude_ft, ident, faa)
        return _reply(engine, f"{callsign}, you were to cross {word} at or below {level}", event="restriction_missed")
    if crossing.speed_kt and (raw.get("ias_kt") or 0.0) > crossing.speed_kt + SPEED_MARGIN_KT:
        text = f"{callsign}, speed restriction {say.digits(crossing.speed_kt)} knots at {word}, reduce speed"
        return _reply(engine, text, event="restriction_missed")
    return None


def _shortcut(
    engine: Engine, station: CenterStation, raw: SimState, callsign: str, destination: Airport | None, faa: bool
) -> Reply | None:
    """A shorter way, given unasked: direct to a waypoint further along the filed route. Looked at once a flight,
    level in the cruise and on its route, and given to about half of the flights that have one to give: a waypoint
    that saves miles for a small turn, still in the cruise's part of the route, with no restriction passed over."""
    from .airways import next_point

    flight, plan = engine.flight, engine.flight.plan
    if flight.shortcut_decided or flight.direct_to or flight.deviating or flight.emergency or flight.heading_assigned:
        return None
    if not plan or not plan.cruise_ft or abs(_feet(raw) - plan.cruise_ft) > AT_LEVEL_FT or "route" not in flight.on_track:
        return None
    points, here = engine.route(), (raw["lat"], raw["lon"])
    gap = restrictions.off_track_nm([(lat, lon) for _, lat, lon in points], *here)
    if gap is None or gap > JOINED_NM:
        return None  # not on its route now: nothing is offered to an aircraft that is being asked where it is going
    flight.shortcut_decided = True
    if random.Random(f"{engine.seed}/shortcut/{plan.origin}/{plan.destination}").random() >= SHORTCUT_CHANCE:
        return None
    ahead = next_point(points, *here)
    if ahead is None or ahead not in points:
        return None
    if destination:
        _star(engine, destination)
    restricted = {constraint.fix for constraint in flight.constraints or []}
    first = points.index(ahead)
    along = distance_nm(*here, ahead[1], ahead[2])
    onward = bearing(*here, ahead[1], ahead[2])
    found = None
    for index in range(first + 1, len(points)):
        name, lat, lon = points[index]
        before = points[index - 1]
        along += distance_nm(before[1], before[2], lat, lon)
        direct = distance_nm(*here, lat, lon)
        if direct > SHORTCUT_WITHIN_NM or (
            destination and distance_nm(lat, lon, destination.lat, destination.lon) < SHORTCUT_NOT_NEAR_NM
        ):
            break
        turn = abs((bearing(*here, lat, lon) - onward + 180) % 360 - 180)
        if turn <= SHORTCUT_TURN_DEG and along - direct >= SHORTCUT_SAVES_NM and name.isalpha():
            found = (name, lat, lon)
        if name in restricted:
            break  # a restriction at this waypoint: nothing beyond it is given
    if found is None:
        return None
    flight.direct_to = found[0]
    word = _fix_word(engine, found[0], found[1], found[2])
    return _reply(engine, f"{callsign}, {'proceed' if faa else 'route'} direct {word}")


def _route_watch(
    engine: Engine,
    raw: SimState,
    callsign: str,
    points: list[tuple[float, float]],
    name: str | None,
    kind: str,
    limit: float = OFF_TRACK_NM,
    after: float = OFF_TRACK_AFTER_S,
) -> Reply | None:
    """Tell a flight that has left the track of its SID, its STAR or its route, once, after it has been off it for a while."""
    flight = engine.flight
    if not points or not name or name in flight.off_route_called or flight.direct_to or flight.deviating or flight.emergency:
        return None
    gap = restrictions.off_track_nm(points, raw["lat"], raw["lon"])
    if name not in flight.on_track:
        # A track is watched from the moment the aircraft is on it. Before that it is on a heading after
        # take-off, or on its way to the first waypoint, and is not "off" a track it has not reached.
        if gap is not None and gap <= JOINED_NM:
            flight.on_track.add(name)
        return None
    if gap is None or gap <= limit:
        flight.off_route_since = None
        return None
    if flight.off_route_since is None:
        flight.off_route_since = engine.now()
        return None
    if engine.now() - flight.off_route_since < after:
        return None
    flight.off_route_called.add(name)
    flight.off_route_since = None
    miles = say.digits(round(gap))
    if kind == "route":
        text = f"{callsign}, you appear to be {miles} miles off your filed route, confirm your routing"
    else:
        text = f"{callsign}, you appear to be {miles} miles off the {kind} track, confirm you are following the {kind}"
    return _reply(engine, text, event="off_route")


def alerts(engine: Engine, station: AnyStation, raw: SimState, callsign: str) -> Reply | None:
    """What a radar controller says at once even while waiting for a readback: a level bust, a low altitude
    alert, traffic. None of it is an instruction to read back."""
    if bool(raw.get("on_ground", True)) or "lat" not in raw or station.key not in engine.flight.contacted:
        return None
    if oceanic(station):
        return None  # no radar
    return _safety(engine, station, raw, callsign) or _traffic(engine, raw, callsign)


def _traffic(engine: Engine, raw: SimState, callsign: str) -> Reply | None:
    """Traffic information. A Basic Service gives none; every other service, and every IFR flight, gets it."""
    flight = engine.flight
    if not engine.traffic_enabled or (flight.following and flight.service == "basic"):
        return None
    call = engine.fit.advisory(raw, engine._traffic_seen, engine.now())
    return _reply(engine, f"{callsign}, {call}") if call else None


def _on_profile(arrival: Arrival, raw: SimState) -> bool:
    """On the final approach segment, near the centreline, and no lower than a three degree path less a margin."""
    height_m = raw.get("agl_m")
    if "lat" not in raw or height_m is None:
        return False
    position = locate(raw["lat"], raw["lon"], arrival.threshold, arrival.course_true)
    # A final joined farther out than planned, or cleared from farther out, is flown on the same path: the height
    # check below is what keeps it safe.
    limit = max(arrival.final_nm + 2, LONG_FINAL_NM, arrival.cleared_nm + 1)
    on_final = position.cross_nm < PROFILE_CROSS_NM and 0 < position.along_nm <= limit
    return on_final and height_m / 0.3048 >= position.along_nm * 318 - PROFILE_MARGIN_FT


def _watch(engine: Engine, station: AnyStation, raw: SimState, callsign: str) -> Reply | None:
    """Things a radar controller notices: a level bust, an assigned heading not being flown."""
    arrival, heading = engine.flight.arrival, raw.get("heading_mag")
    alert = _safety(engine, station, raw, callsign)
    if alert:
        return alert
    if (
        arrival
        and arrival.heading is not None
        and arrival.stage in ("downwind", "base")
        and not arrival.heading_asked
        and engine.now() - arrival.heading_at > HEADING_GRACE_S + arrival.heading_turn / TURN_DEG_PER_S
        and heading is not None
        and abs((heading - arrival.heading + 180) % 360 - 180) > 25
    ):
        arrival.heading_asked = True
        return _reply(
            engine, f"{callsign}, fly heading {say.heading(arrival.heading)}", {"heading": arrival.heading}, "heading_not_flown"
        )
    return _traffic(engine, raw, callsign) or vfr.airspace_watch(engine, station, raw, callsign, _faa(station))


def _flying_procedure(engine: Engine, arrival: Arrival, raw: SimState) -> bool:
    """Cleared for an approach via its initial fix, and past that fix: the aircraft descends with the published
    procedure, and the altitude it was last given no longer applies. Before the fix it still does."""
    if arrival.stage != "procedure" or not arrival.via or not engine.navfix or "lat" not in raw:
        return False
    fix = engine.navfix.position(arrival.via, arrival.threshold[0], arrival.threshold[1], 100)
    if fix is None:
        return False
    if not arrival.via_reached:
        # Reached once is reached for good: a procedure's legs may curve round the airport, so being nearer the
        # runway than the fix is not a test of having passed it.
        here = distance_nm(raw["lat"], raw["lon"], *arrival.threshold)
        near = distance_nm(raw["lat"], raw["lon"], *fix) <= FIX_REACHED_NM
        # Nor of having reached it, with the fix still ahead: the way to a fix beyond the runway passes nearer
        # the runway than the fix is, and across final.
        to_fix = bearing(raw["lat"], raw["lon"], *fix)
        behind = abs((to_fix - _heading_true(raw, to_fix + 180) + 180) % 360 - 180) > 90
        arrival.via_reached = near or (behind and here < distance_nm(*fix, *arrival.threshold) - 1.0)
    return arrival.via_reached


def _published_to_run_nm(engine: Engine, arrival: Arrival, airport: Airport, raw: SimState) -> float:
    """The miles still to fly along the published legs of an approach flown from its initial fix; 0 for any other, and
    off those legs. Where they curve round onto final, the runway is nearer than it is along them: on Palm Springs's
    R NAV Y to 31L an aircraft is eight miles out at 5,000 ft, as published, with twelve to fly."""
    if arrival.stage != "procedure" or not arrival.via or not arrival.procedure:
        return 0.0
    ahead = points_ahead(procedure_points(engine, arrival.procedure, arrival.via, airport), raw["lat"], raw["lon"])
    return _track_nm([(raw["lat"], raw["lon"]), *ahead[1]], arrival.threshold) if ahead else 0.0


def _before_initial_fix(engine: Engine, arrival: Arrival, raw: SimState) -> bool:
    """Cleared via an initial fix and not there yet. On the way to it the aircraft is not on final, even where its
    track crosses final: the procedure begins at the fix."""
    if arrival.stage != "procedure" or not arrival.via or not engine.navfix:
        return False
    if engine.navfix.position(arrival.via, arrival.threshold[0], arrival.threshold[1], 100) is None:
        return False
    return not _flying_procedure(engine, arrival, raw)


def watch_level(flight: Flight, raw: SimState) -> None:
    """Note where the aircraft was when its cleared level changed, at every look at the sim. Between there and the
    new level it is on its way; outside that band, going further out, is a bust (`_safety`). An aircraft climbing
    when it is told to descend needs the readback and the turn-round before it comes down, and one just given a level
    far away is not through it because its vertical speed twitched the other way."""
    if "radar_ft" not in raw and "elevation_m" not in raw:
        return
    feet = _feet(raw)
    if flight.cleared_ft != flight.level_seen:
        # Given since the last look: the altitude at that look is where it was given from. With no look before, the
        # level stands alone, as when the watch begins on an aircraft already level.
        flight.level_seen, flight.level_from_ft, flight.off_level_since = flight.cleared_ft, flight.seen_ft, None
    if flight.cleared_ft is not None and abs(feet - flight.cleared_ft) <= BUST_FT:
        flight.level_from_ft = None  # reached: any way out of it from here is a bust
    flight.seen_ft = feet


def _safety(engine: Engine, station: AnyStation, raw: SimState, callsign: str) -> Reply | None:
    """A level bust or a low altitude alert."""
    flight, arrival = engine.flight, engine.flight.arrival
    feet, rate, cleared = _feet(raw), (raw.get("vs_fpm") or 0.0), flight.cleared_ft
    faa = _faa(station)
    ident = station.airport.ident if station.airport else None
    # Cleared for the approach and on its final segment, at or above a three degree path, the aircraft descends below
    # its last level on the approach's own profile. Anywhere else, low is low.
    cleared_approach = arrival is not None and arrival.stage in (*ON_APPROACH, "tower") and _on_profile(arrival, raw)
    if cleared is not None and flight.bust_called_for != cleared:
        start = flight.level_from_ft if flight.level_from_ft is not None and flight.level_seen == cleared else cleared
        gone_above = feet > max(cleared, start) + BUST_FT
        climbing_through = gone_above and rate > LEVEL_RATE_FPM
        on_procedure = arrival is not None and _flying_procedure(engine, arrival, raw)
        gone_below = feet < min(cleared, start) - BUST_FT
        descending_through = gone_below and rate < -LEVEL_RATE_FPM and not cleared_approach and not on_procedure
        level_off = (gone_above or (gone_below and not cleared_approach and not on_procedure)) and abs(rate) < LEVEL_RATE_FPM
        if not level_off:
            flight.off_level_since = None
        elif flight.off_level_since is None:
            flight.off_level_since = engine.now()
        since = flight.off_level_since
        held_off = since is not None and engine.now() - since >= LEVEL_OFF_S
        if climbing_through or descending_through or held_off:
            flight.bust_called_for = cleared
            text = f"{callsign}, check your {'altitude' if faa else 'level'}, cleared {_level(engine, cleared, ident, faa)}"
            return _reply(engine, text, event="level_bust")  # a prompt to correct, not an instruction to read back
    height_m = raw.get("agl_m")
    if height_m is not None:
        height = height_m / 0.3048
        # Going around, it is low because it was landing: no alert unless it goes on down from there.
        climbing_away = flight.going_around and flight.level_from_ft is not None and feet > flight.level_from_ft - BUST_FT
        on_approach = cleared_approach or climbing_away
        if height > 2.5 * LOW_AGL_FT:
            flight.low_altitude_called = False
        elif height < LOW_AGL_FT and rate < -500 and not on_approach and not flight.low_altitude_called:
            flight.low_altitude_called = True
            safe = engine.navfix.grid_safe_ft(raw["lat"], raw["lon"]) if engine.navfix else None
            tail = f", minimum safe altitude {say.altitude(safe)} feet" if safe else ""
            return _reply(engine, f"{callsign}, low altitude alert, check your altitude immediately{tail}", event="low_altitude")
    return None


def tick(
    engine: Engine, station: AnyStation, issue: Issue | None, raw: SimState, variation: float, callsign: str
) -> Reply | None:
    """Hand-offs, the next level, the descent clearance and the next vector, as the flight progresses."""
    flight, plan = engine.flight, engine.flight.plan
    if bool(raw.get("on_ground", True)) or "lat" not in raw:
        return notower.watch_release(engine, station, raw, callsign)
    if station.key not in flight.contacted or notower.awaiting_airborne(engine, station, raw):
        return None  # the controller speaks first only to an aircraft that has checked in
    centre, (station, issue) = station, notower.working(engine, station, issue, raw)
    part = role(engine, station)
    if is_centre(station) and station.center.oceanic:
        # No radar: nothing is watched. The next sector is given at the boundary; the destination, when
        # the flight comes within its range while still on the oceanic frequency.
        landing = engine.db.airport(plan.destination) if plan and plan.destination else None
        if landing and not flight.arrival and (not flight.told_approach or _approach_missed(engine, station)):
            miles, gate = distance_nm(raw["lat"], raw["lon"], landing.lat, landing.lon), _handoff_nm(engine, landing)
            if miles <= gate:
                return _to_approach(engine, station, landing, raw, callsign)
            # Without radar the descent is still given, or the flight reaches its destination in the cruise.
            descent = _descent_due(engine, station, raw, callsign, landing, miles, gate, _centre_faa(station))
            if descent:
                return descent
        if not station.center.contains(raw["lat"], raw["lon"]):
            return _centre_handoff(engine, raw, callsign, exclude=station.center, khz=station.khz)
        return None
    noticed = _watch(engine, station, raw, callsign)
    if noticed:
        return noticed
    faa = _faa(station)
    visual = vfr.visual(flight, raw)
    if visual and flight.visual_to and station.airport:
        near = vfr.tick_radar(engine, station, issue, raw, callsign, faa)
        if near:
            return near
    if notower.on_its_own(flight):
        return None  # its levels, its way and whom it calls next are its own
    if flight.hold and part != "arrival":
        if is_centre(station) and not station.center.contains(raw["lat"], raw["lon"]):
            # The waypoint lies in the next centre's airspace: it keeps the flight in the hold, and ends it.
            over = _centre_handoff(engine, raw, callsign, exclude=station.center, khz=station.khz)
            if over:
                return over
        return holding.progress_en_route(engine, station, raw, callsign)  # nothing else until it is on its way again

    if visual and not flight.arrival and part in ("departure", "arrival"):
        return None  # it finds its own way, out and in: no levels and no headings, until it asks for vectors
    if part == "departure" and not is_centre(station):
        airport = station.airport
        for crossing in flight.sid_constraints or []:
            if not crossing.passed and crossing.miles(raw) <= CROSSING_NM:
                crossing.passed = True
                missed = _crossing_missed(engine, crossing, raw, airport.ident, faa, callsign)
                if missed:
                    return missed
        strayed = _route_watch(engine, raw, callsign, flight.sid_path, flight.sid, "departure")
        if strayed:
            return strayed
        if flight.diverting and plan and plan.destination and not flight.told_approach:
            # A short diversion never reaches a centre: straight to the other airport's approach.
            other = engine.db.airport(plan.destination)
            if other and distance_nm(raw["lat"], raw["lon"], other.lat, other.lon) <= APPROACH_HANDOFF_NM + 10:
                target = engine._handoff(other, "approach", raw) or engine._handoff(other, "tower", raw)
                if target and distance_nm(raw["lat"], raw["lon"], airport.lat, airport.lon) > 8:
                    flight.told_approach = True
                    return _reply(engine, f"{callsign}, contact {target[0]} {target[1]}", {"frequency": target[2]})
        top = _climb_goal(engine)
        away = distance_nm(raw["lat"], raw["lon"], airport.lat, airport.lon)
        cleared = flight.cleared_ft or 0
        if cleared < top and _near_cleared(engine, raw) and away <= DEPARTURE_HANDOFF_NM:
            return _climb(engine, _next_level(cleared, _feet(raw), top), airport.ident, faa, callsign, "")
        if away > DEPARTURE_HANDOFF_NM or (cleared >= top and _feet(raw) >= cleared - 1500):
            place = _centre_place(engine, raw)
            here = place == (raw["lat"], raw["lon"])
            return _centre_handoff(engine, raw, callsign, where=None if here or place is None else place)
        return None

    if part == "passing":
        # A radar controller of an airport on the way. Close to the destination, it sends the flight there.
        destination = engine.db.airport(plan.destination) if plan and plan.destination else None
        if destination and not flight.arrival and (not flight.told_approach or flight.approach_told_by != station.key):
            if distance_nm(raw["lat"], raw["lon"], destination.lat, destination.lon) <= _handoff_nm(engine, destination):
                return _to_approach(engine, station, destination, raw, callsign)
        return None

    if is_centre(station):
        destination = engine.db.airport(plan.destination) if plan and plan.destination else None
        remaining = distance_nm(raw["lat"], raw["lon"], destination.lat, destination.lon) if destination else None
        gate = _handoff_nm(engine, destination) if destination else APPROACH_HANDOFF_NM
        if (
            destination
            and remaining is not None
            and remaining <= gate
            and (not flight.told_approach or _approach_missed(engine, station))
        ):
            return _to_approach(engine, station, destination, raw, callsign)
        if flight.told_approach:
            return None  # handed to approach: the flight is no longer this controller's to descend
        # The next centre is given a little before the boundary: once across it, this controller's frequency
        # is out of range. An aircraft that has left the sector is the next controller's to climb or descend.
        if flight.sector_ahead and flight.sector_ahead != station.center.name:
            return None  # sent on to the next centre: this controller has nothing more to say
        inside = station.center.contains(raw["lat"], raw["lon"])
        if inside and flight.sector_ahead == station.center.name:
            flight.sector_ahead = None  # arrived in the sector it was sent to
        # Sent here before the boundary and not across it yet: this controller keeps the flight.
        inside = inside or flight.sector_ahead == station.center.name
        ahead = _ahead(raw)
        # About to be handed to approach: not sent to another centre for the last few miles. Two hand-offs
        # seconds apart leave the pilot on the wrong one.
        soon = remaining is not None and remaining <= gate + APPROACH_SOON_NM
        leaving = not soon and (not inside or not station.center.contains(*ahead))
        if leaving and station.center.contains(*_ahead(raw, CLIP_NM)):
            leaving = False  # only crossing a corner of the next centre's airspace: nobody is called for that
        if leaving:
            mine, khz, centers = station.center, station.khz, engine.centers
            handed = _centre_handoff(engine, raw, callsign, mine, ahead if inside else None, khz)
            if handed is None and not inside and centers and centers.at(raw["lat"], raw["lon"], _feet(raw)) is None:
                # Out of the sector and over nobody's: a gap the sim's data leaves between two centres. The one
                # beyond it is given before its boundary too, while this controller is still heard.
                handed = _centre_handoff(engine, raw, callsign, mine, ahead, khz)
            if handed or not inside:
                return handed
        cruise = plan.cruise_ft if plan else None
        cleared = flight.cleared_ft or 0
        if visual:
            return None  # its levels are its own
        if not _in_airspace(station, raw):
            return None  # a centre gives no level to an aircraft outside its airspace
        if not flight.descent_given and cruise and cleared < cruise and _near_cleared(engine, raw):
            return _climb(engine, _next_level(cleared, _feet(raw), cruise), None, faa, callsign, "")
        if plan and not flight.descent_given:
            shorter = _shortcut(engine, station, raw, callsign, destination, faa)
            if shorter:
                return shorter
            # In the cruise the whole filed route is the track, airways included.
            track = [(lat, lon) for _, lat, lon in engine.route()]
            strayed = _route_watch(engine, raw, callsign, track, "route", "route", EN_ROUTE_OFF_TRACK_NM, EN_ROUTE_OFF_TRACK_S)
            if strayed:
                return strayed
        if destination and plan:
            _star_in_use(engine, destination, raw)
            constraints = flight.constraints or []
            crossed = restrictions.update_passed(constraints, raw, destination)
            if crossed and restrictions.late(crossed, _feet(raw), crossed.miles(raw)):
                level = _level(engine, crossed.altitude_ft, destination.ident, faa)
                word = _fix_word(engine, crossed.fix, crossed.lat, crossed.lon)
                return _reply(
                    engine, f"{callsign}, you were to be level {level} by {word}, expedite descent", event="restriction_missed"
                )
            # A limit said on its own counts only when it was said far enough out to slow down for.
            told = crossed if crossed and (crossed.issued or crossed.notice_nm >= SPEED_NOTICE_NM) else None
            if told and told.speed_kt and (raw.get("ias_kt") or 0.0) > told.speed_kt + SPEED_MARGIN_KT:
                word = _fix_word(engine, told.fix, told.lat, told.lon)
                text = f"{callsign}, speed restriction {say.digits(told.speed_kt)} knots at {word}, reduce speed"
                return _reply(engine, text, event="restriction_missed")
            if flight.star and not (flight.arrival and flight.arrival.stage):
                strayed = _route_watch(engine, raw, callsign, flight.star_path, flight.star, "arrival")
                if strayed:
                    return strayed
            # A restriction below the terrain's floor where the aircraft is now is not given from here: a level must be
            # safe where it is given, not only where it is due (three thousand feet by an approach's first fix, said
            # in the cruise 118 miles out over mountains). The centre's own descent comes instead, and the
            # restriction once the aircraft is over lower ground.
            floor = safe_floor_ft(engine, raw) - 100
            left = [c for c in constraints if c.issued or c.altitude_ft >= floor]
            # Only the descent from the cruise is given closer: on the way down the next one follows in good time.
            close = not flight.descent_given and not _contiguous_us(destination.ident)
            due = restrictions.next_due(left, raw, _feet(raw), close)
            if due:
                for constraint in left[: left.index(due)]:
                    constraint.covered = constraint.covered or not (constraint.passed or constraint.issued)
                due.issued = True
                tail = f"{_level_by(engine, due)}{_announce_star(engine, destination)}"
                spare = restrictions.ahead_nm(due, raw, _feet(raw)) - restrictions.run_in_nm(due)
                return _descend(engine, due.altitude_ft, destination.ident, faa, callsign, "", tail, close and spare > 0)
            limit = restrictions.speed_ahead(constraints, _feet(raw))
            if limit and limit.speed_kt and limit.miles(raw) <= SPEED_SAID_WITHIN_NM:
                # A speed limit where no descent is asked for: said as the waypoint comes up. It holds back nothing:
                # the descent to the restriction after it is given when its own path begins, before or after this.
                limit.speed_said, limit.notice_nm = True, limit.miles(raw)
                word = _fix_word(engine, limit.fix, limit.lat, limit.lon)
                star = _announce_star(engine, destination)
                return _reply(engine, f"{callsign}, cross {word} at {say.digits(limit.speed_kt)} knots or less{star}")
            if any(not c.passed and c.altitude_ft < restrictions.NO_LEVEL_FT for c in left):
                return None  # the arrival's restrictions set the pace
            # Only speed limits are left on the arrival, or it has no other restriction at all: they ask for no
            # descent, so the descent is the controller's to give, as on a route with no arrival.
        if destination and remaining is not None:
            return _descent_due(engine, station, raw, callsign, destination, remaining, gate, faa)
        return None

    arrival = flight.arrival
    if arrival is None and station is not centre:
        # The centre begins the arrival itself where there is no approach controller to check in with.
        return _arrival(engine, Intent("check_in"), station, issue, raw, variation, callsign, "")
    if arrival and arrival.airport == station.airport.ident and arrival.hold:
        if holding.progress(engine, raw) == "release":
            return _leave_hold(engine, station, issue, raw, variation, callsign)
        return None
    if not arrival or arrival.airport != station.airport.ident or arrival.stage in (None, "tower"):
        return None
    if arrival.stage in ON_APPROACH:
        position = None if _before_initial_fix(engine, arrival, raw) else _on_final(arrival, raw)
        if position is not None:
            to_run = max(position.along_nm, _published_to_run_nm(engine, arrival, station.airport, raw))
            above = _feet(raw) - (station.airport.elev_ft + to_run * GLIDE_FT_PER_NM)
            if above > HIGH_ON_FINAL_FT and position.along_nm > HIGH_TOLD_BEYOND_NM:
                # Well above the glide path: said once, and the tower waits until the pilot answers ("established",
                # or "request vectors") or the aircraft comes down to the path.
                if arrival.high_told:
                    return None
                arrival.high_told = True
                return _reply(
                    engine, f"{callsign}, you appear well above the glide path, say intentions", event="high_on_approach"
                )
            return _to_tower(engine, station, callsign)
        if _through_final(engine, arrival, raw):
            return _vector_again(engine, station, issue, raw, variation, callsign)
        return None
    asked = engine.requested_runway(station.airport, issue)  # checked against the wind again: dropped if it fails
    if issue is not None and arrival.runway not in engine.active_runways(station.airport, issue) and arrival.runway != asked:
        changed = _runway_change(engine, station, issue, raw, callsign)
        if changed:
            return changed
    return _vector(engine, station, issue, raw, variation, callsign, "", first=False)


def _through_final(engine: Engine, arrival: Arrival, raw: SimState) -> bool:
    """Turned onto final by radar, and never turned: past the runway, or through final and going farther from it. Nobody
    said a word to one that missed its last turn, and it flew on for three hundred miles, cleared for the approach.

    Cleared for a visual approach, a pilot finds the way to the runway alone, and passes beside it or wide of final as
    seems best: only one that is going away from it, wider than any circuit, has missed it."""
    if arrival.stage != "intercept" or "lat" not in raw or raw.get("on_ground"):
        return False
    if engine.now() - arrival.heading_at < HEADING_GRACE_S + arrival.heading_turn / TURN_DEG_PER_S:
        return False  # still turning
    position = locate(raw["lat"], raw["lon"], arrival.threshold, arrival.course_true)
    if arrival.approach == "visual":
        wide = max(position.cross_nm, -position.along_nm) > THROUGH_FINAL_VISUAL_NM
        return wide and not _ahead_of(raw, arrival.threshold, 100)
    if position.along_nm < -PAST_RUNWAY_NM:
        return True
    off = math.radians(_heading_true(raw, arrival.course_true) - arrival.course_true)
    closing = math.sin(off) * (1 if position.side == "left" else -1)
    return position.cross_nm > THROUGH_FINAL_NM and closing < -0.1


def _vector_again(
    engine: Engine, station: AirportStation, issue: Issue | None, raw: SimState, variation: float, callsign: str
) -> Reply | None:
    """The approach is taken back, and the aircraft vectored round to it once more."""
    arrival = engine.flight.arrival
    assert arrival is not None, "cleared for an approach"
    arrival.stage, arrival.heading, arrival.speed_kt, arrival.extended, arrival.high_told = None, None, None, False, False
    lead = "you are through final, approach clearance cancelled, "
    return _vector(engine, station, issue, raw, variation, callsign, lead, first=False)


def _approach_choices(procedures: Procedures, arrival: Arrival, family: str | None) -> list[tuple[str, str, str | None]]:
    """(label, words, letter) of each approach of `family` to the runway that could be asked for instead of the one
    expected: one for each letter when there are several ('RNAV Z', 'R NAV Zulu'), else the family's own."""
    if family is None:
        return []
    kinds = APPROACH_FAMILIES[family]
    found = [a for a in procedures.approaches.values() if a.runway == arrival.flown and a.kind in kinds]
    letters = sorted({a.variant for a in found if a.variant})
    if len(letters) < 2:
        return [] if not found or arrival.procedure in found else [(family, FAMILY_WORDS[family], None)]
    flying = arrival.procedure is not None and arrival.procedure.kind in kinds
    return [
        (f"{family} {letter}", f"{FAMILY_WORDS[family]} {say.PHONETIC[letter]}", letter)
        for letter in letters
        if not (flying and arrival.variant == letter)
    ]


def suggestions(engine: Engine, station: AnyStation, raw: SimState, add: Callable[..., None], callsign: str) -> None:
    """Click-to-transmit calls for radar frequencies."""
    flight, plan = engine.flight, engine.flight.plan
    if bool(raw.get("on_ground", True)):
        return notower.ground_suggestions(engine, station, raw, add)
    station, _ = notower.working(engine, station, None, raw)
    feet = _feet(raw)
    faa = _faa(station)
    ident = station.airport.ident if station.airport else None
    passing = _level(engine, int(round(feet / 100) * 100), ident, faa)
    part = role(engine, station)
    cleared = flight.cleared_ft
    if oceanic(station):
        from .airways import next_ahead

        ahead = next_ahead(engine.route(), raw["lat"], raw["lon"]) if "lat" in raw else None
        estimate = f", estimating {_fix_word(engine, ahead, raw['lat'], raw['lon'])}" if ahead else ""
        level = say.level(cleared or round(feet / 1000) * 1000, 0)
        add("Position report", f"position, {level}{estimate}", "position_report")
        add("Request climb", "request climb", "request_climb", altitude=int((cleared or feet) + 2000))
        return
    visual = vfr.visual(flight, raw)
    joining = part == "arrival" and visual and not flight.arrival
    if joining:
        part = "passing"  # a visual flight is not brought in by this controller: it gets the en-route calls
    if part == "arrival":
        add("Check in", f"descending {_level(engine, cleared, ident, faa)}" if cleared else f"passing {passing}", "check_in")
        if flight.arrival and flight.arrival.hold:
            add("Ready for approach", "ready for the approach", "cancel_hold")
        elif (not flight.arrival or flight.arrival.stage in (None, "descend")) and (
            station.airport and holding.candidate(engine, station.airport, raw)
        ):
            add("Request hold", "request holding", "request_hold")
        arrival = flight.arrival
        if arrival and on_the_approach(engine, arrival, raw):
            add("Established", f"established {arrival.named} runway {say.runway(arrival.flown)}", "established")
        if arrival and arrival.stage in ("descend", "downwind", "base", "intercept") and arrival.approach != "visual":
            add("Field in sight", "field in sight, request visual approach", "request_visual")
        if arrival and arrival.stage in (None, "descend", "downwind") and not arrival.hold and station.airport:
            other = "RNAV" if arrival.approach in ("I L S", "G L S", "localiser") else "ILS"
            procedures = engine.procedures(station.airport.ident)
            for family in (other, "RNAV" if other == "ILS" else None):
                for label, words, variant in _approach_choices(procedures, arrival, family):
                    add(f"Request {label} approach", f"request the {words} approach", "request_approach",
                        approach=family, variant=variant)  # fmt: skip
        vectoring = arrival and arrival.stage in ("descend", "downwind", "base") and not arrival.hold
        if arrival and vectoring and not arrival.short and not arrival.unavailable:
            add("Request short approach", "request short approach", "request_short_approach")
        if arrival and arrival.speed_kt and not arrival.speed_free and arrival.stage not in ("base", "tower"):
            add("Request normal speed", "request normal speed", "request_speed")
        if (flight.go_arounds or (arrival and arrival.unavailable)) and plan and plan.alternate:
            add(f"Divert to {plan.alternate}", f"request diversion to {plan.alternate}", "request_diversion",
                destination=plan.alternate)  # fmt: skip
        if visual:
            add("Own navigation", "will resume own navigation, V F R", "cancel_ifr")
        elif not (arrival and arrival.stage == "tower"):
            notower.air_suggestions(engine, station, None, raw, add)
        return
    if cleared and abs(cleared - feet) > 300:
        verb = "climbing" if cleared > feet else "descending"
        add("Check in", f"passing {passing} {verb} {_level(engine, cleared, ident, faa)}", "check_in")
    else:
        # At the cleared level, give or take what an altimeter shows: the level itself, never "level three eight one".
        # With no level given yet (the app was started in the air), an aircraft flying level at a whole thousand
        # says so; one that is climbing or descending says what it is passing.
        whole = int(round(feet / 1000) * 1000)
        steady = abs(raw.get("vs_fpm") or 0.0) < 300 and abs(feet - whole) <= AT_LEVEL_FT
        if cleared or steady:
            add("Check in", f"level {_level(engine, cleared or whole, ident, faa)}", "check_in")
        else:
            add("Check in", f"passing {passing}", "check_in")
    if joining:
        add("Inbound for landing", "inbound for landing", "inbound", flight_rules="VFR")
        add("Request vectors", "request vectors to final", "request_vectors")
    if cleared:
        if faa:
            add("Verify altitude", "verify assigned altitude", "request_information", item="altitude")
        else:
            add("Confirm level", "confirm cleared level", "request_information", item="altitude")
    if part == "center" and flight.descent_given and plan and plan.destination:
        add("Expected approach", "request the expected approach and runway", "request_information", item="approach")
    if is_centre(station):
        if not flight.descent_given:
            add("Request descent", "request descent", "request_descent")
        destination = engine.db.airport(plan.destination) if plan and plan.destination else None
        via = None if flight.via_arrival or station.center.oceanic else _via(engine, raw, destination)
        if via and destination:
            name = spoken_name(via[0], engine.navaids, destination.lat, destination.lon)
            add("Descend via arrival", f"request descent via the {name} arrival", "request_descent", via_arrival=True)
        add("Request climb", "request higher", "request_climb")
    if flight.following:
        add("Cancel radar service", "cancel radar service" if not faa else "cancel flight following", "cancel_flight_following")
    elif not plan and flight.rules != "IFR":
        if faa:
            add("Request flight following", "request flight following", "request_flight_following")
        elif (station.center.facility if is_centre(station) else ident or "").startswith("EG"):
            add("Request basic service", "request basic service", "request_flight_following", service="basic")
            add("Request traffic service", "request traffic service", "request_flight_following", service="traffic")
        else:
            add("Request flight information", "request flight information service", "request_flight_following")
        if station.airport:
            add("Request zone transit", "request zone transit", "request_transit")
    notower.air_suggestions(engine, station, None, raw, add)
    if flight.deviating:
        add("Clear of weather", "clear of weather", "clear_of_weather")
    else:
        add("Deviate left", "request deviation left of track due weather", "request_deviation", direction="left")
        add("Deviate right", "request deviation right of track due weather", "request_deviation", direction="right")
    if part == "center" and plan and plan.destination:
        add("Destination weather", "request the weather at destination", "request_weather")
    if part == "center" and flight.descent_given and plan and plan.destination and flight.requested_approach != "visual":
        add("Request visual approach", "request the visual approach", "request_visual")
    if plan and plan.destination and not visual:
        if flight.hold:
            add("Ready to proceed", "ready to proceed", "cancel_hold")
        else:
            add("Request hold", "request holding at the next waypoint", "request_hold")
        if not flight.told_approach:
            add("Direct to…", "request direct {fix}", "request_direct", needs="fix")
            add("New route…", "request reroute via {route}", "request_reroute", needs="route")
    fixes = route_fixes(plan.route) if plan else []
    if fixes and flight.direct_to != fixes[-1]:
        word = _fix_word(engine, fixes[-1], raw.get("lat", 0.0), raw.get("lon", 0.0))
        add(f"Request direct {fixes[-1]}", f"request direct {word}", "request_direct", fix=fixes[-1])
