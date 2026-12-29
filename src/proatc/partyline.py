"""Real aircraft heard on the frequency.

The other flights on the frequency used to be invented (`chatter.py`) while the real aircraft around the sim
(`realtraffic.py`) were silent dots on a map. With real-world traffic on, the two are joined: what a controller
of the tuned station says to another flight is what a real aircraft in that controller's airspace is seen to do,
said to that aircraft's own callsign as it does it.

What an aircraft does is read from two things. Many aircraft send what their crew have set on the autopilot
panel: a new selected altitude is a new cleared level, set as the readback is given, and a new selected heading is
a vector. Everything else is read from where the aircraft is: on final for a runway (cleared to land, or to the
tower), lined up at the start of one (cleared for takeoff), climbing away from it (to departure), slowing on it
after landing (to ground), beginning to taxi. A real aircraft also goes from one controller to the next: a departure
climbing out of the terminal airspace is sent to the centre, one about to cross into the next centre's airspace to
that centre, one coming down to an airport to its approach; and the controller it comes to answers its first call.

It is sound only, like the invented chatter: nothing here changes what a controller tells the user. The
controller's words to the real aircraft are a reconstruction, not a recording: the instruction that explains
what the aircraft did. The readback is in that aircraft's own callsign: the airline's name where it is known,
otherwise spelled out.

Each call is made once, when the thing is seen to happen; a frequency that has just been tuned does not catch
up on what was said before. Calls wait in a short queue for the frequency to be free, and one that has waited
too long to match the map is dropped.
"""

from __future__ import annotations

import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import phraseology as say
from . import realrunways
from .atis import split_runways, uses_faa_style
from .centers import is_centre
from .navdata import bearing, distance_nm
from .realtraffic import move, plain

if TYPE_CHECKING:
    from collections.abc import Callable

    from .atis import Issue
    from .centers import AnyStation
    from .engine import Engine
    from .navdata import Airport
    from .simstate import SimState

FRESH_S = 45.0  # a call that has waited longer than this is no longer what the map shows: dropped
AGAIN_S = 40.0  # between two calls to the same aircraft
LOOK_EVERY_S = 3.0  # the aircraft are looked at this often: they change only when the feed answers
QUEUE = 8  # calls waiting for the frequency
GAP_S = {"some": 20.0, "busy": 8.0}  # between two exchanges, by the chatter setting
SHOWN_S = 20.0  # the map marks the aircraft a call was made to for this long
STATIONS = ("tower", "ground", "approach", "departure", "center")  # the stations real aircraft are heard on
FEED_OLD_S = 150.0  # a feed that last answered longer ago than this is not what is flying now
REMEMBER_S = 300.0  # what was said to an aircraft is remembered this long after it was last seen

# Whose aircraft is whose.
TOWER_NM, TOWER_FT = 6.5, 3500  # from the airport, above it: the tower's
TERMINAL_NM, TERMINAL_FT = 45.0, 17000  # approach's and departure's
CENTER_FROM_FT = 15000  # above sea level: the centre's
GROUND_NM = 4.0
DEPARTING_FPM = 500  # climbing this fast near an airport with a departure controller: on departure's frequency
HANDED_FT = 1500  # a departure climbing through this above the airport has left the tower's frequency

# What counts as a new instruction.
LEVEL_CHANGE_FT = 300  # the selected altitude moved by this much
LEVEL_APART_FT = 400  # and the aircraft is this far from it
AGAINST_FPM = 300  # a selected altitude above an aircraft coming down this fast, or below one climbing, is not a clearance
LOWEST_FT = 1500  # nor is one this close to the airport's elevation: the crew set it for the landing
HEADING_CHANGE_DEG = 10  # the selected heading moved by this much
HEADING_ROUND_DEG = 1.5  # to within this of a heading a controller gives (a multiple of five)
HEADING_OFF_TRACK_DEG = 8  # and the aircraft is not already flying it
INTERCEPT_DEG = (15, 50)  # a heading this far off a final approach course joins it
INTERCEPT_NM = (4.0, 22.0)  # for an aircraft this far out along it
INTERCEPT_FT = 7000  # and no higher above the airport
LAND_NM = 6.0  # on final inside this: the tower clears it to land
LINED_UP = 0.4  # on the runway within this part of its length from the start: about to take off, not rolling out
LINED_UP_KT = 80
ON_RUNWAY_NM = 0.03
ALONG_DEG = 20
VACATING_KT = 35
STOPPED_KT, TAXIING_KT = 2, 5
# Going from one controller to the next.
TO_CENTRE_FT, TO_CENTRE_NM = 10000, 35.0  # a departure this far above the airport, or this far out, is the centre's next
NEXT_CENTRE_S = 90.0  # to the next centre, this long before the boundary
TO_APPROACH_NM = (20.0, 60.0)  # from an airport it is coming down to
TO_APPROACH_FT = 17000  # above the airport, or lower
TOWARDS_DEG = 40  # and pointing at it to within this
LOW_FT = 5000  # an aircraft lower than this above the airport is not sent to the centre: it is going somewhere near
MAIN_RUNWAY_M = (2400, 1800)  # an airport airliners come down to has a runway this long; the second where none has the first
SEEN_BEFORE_S = 30.0  # an aircraft new on the frequency was among those looked at this recently, on another's
RADAR_FT = (HANDED_FT, 6000)  # above the airport: a departure's first call to the departure controller

ONWARD = ("to_centre", "to_next_centre", "to_approach")  # sent on: this station talks to it no more
WAITS = (*ONWARD, "to_tower")  # made a little later when the aircraft has just been spoken to, and not left out


@dataclass
class Heard:
    """What is remembered of one real aircraft between two looks."""

    selected_ft: float | None = None
    selected_heading: float | None = None
    flown: bool = False  # seen in the air
    stopped: bool = False  # seen standing still on the ground
    said: set = field(default_factory=set)  # the calls already made to it: each is made once
    spoke_at: float = -1e9
    seen_at: float = -1e9  # when it was last among the aircraft looked at
    ours: bool | None = None  # at the last look from the station tuned now: on its frequency; None: not looked at yet
    left: str = ""  # the station that has sent it to the next one, and talks to it no more


@dataclass
class Call:
    at: float  # when the aircraft was seen to do it
    ident: str  # the aircraft: its address, for the map
    callsign: str
    said: str  # the controller
    answered: str  # the aircraft


class _Craft:
    """A real aircraft as the feed's snapshot lists it, shaped as `realrunways.uses` reads one."""

    def __init__(self, entry: dict) -> None:
        self.hex, self.lat, self.lon = entry["id"], entry["lat"], entry["lon"]
        self.on_ground, self.track = bool(entry["on_ground"]), entry.get("heading_true")
        self.baro_ft, self.geom_ft = entry.get("altitude_ft"), None
        self.speed_kt, self.vertical_fpm = float(entry.get("speed_kt") or 0.0), float(entry.get("vertical_fpm") or 0.0)


def _off(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


WORD_CALLSIGN = re.compile(r"([A-Z]{4,})(\d{1,4}[A-Z]?)")  # REACH123, SHARK51: a word and a number


def spoken(entry: dict) -> str | None:
    """The aircraft's callsign as a controller says it: 'Delta one two three'; a word and a number as the word
    and the number ('Shark five one'); otherwise spelled out, as a registration is and as an airline is that this
    app has no name for. None when it has none that can be said."""
    name = plain(entry.get("callsign"))
    if not 3 <= len(name) <= 8:
        return None
    airline = say.airline_callsign(name)
    if airline:
        return airline
    word = WORD_CALLSIGN.fullmatch(name)
    if word:
        return f"{word.group(1).capitalize()} {' '.join(say.PHONETIC[c] for c in word.group(2))}"
    return say.spoken_callsign(name) if len(name) <= 7 else None


def _level(feet: float, faa: bool) -> str:
    return say.level(feet, 18000 if faa else 6000, faa)


class PartyLine:
    """The real aircraft on the tuned frequency: what each is seen to do, and the calls that explain it."""

    def __init__(self, clock: Callable = time.monotonic, rng: random.Random | None = None) -> None:
        self._clock = clock
        self._rng = rng  # which of the usual ways an instruction is put; None: always the first
        self._heard: dict[str, Heard] = {}
        self._calls: deque[Call] = deque(maxlen=QUEUE)
        self._station: str | None = None
        self._looked_at = -1e9
        self._spoke: dict[str, float] = {}  # aircraft -> when a call to it was last played
        self.talking_to = 0  # how many real aircraft the tuned station has: with any, nothing is invented
        self.queued = self.taken = self.dropped = 0  # calls since the app started, for the journal

    def note(self) -> dict:
        """For the flight's journal: how many real aircraft the tuned station has, and the calls to them so far.
        Counts only. A frequency that stayed silent can then be told apart: no aircraft on it, aircraft that did
        nothing new, or calls that were made and never played."""
        return {"on_frequency": self.talking_to, "queued": self.queued, "said": self.taken, "dropped": self.dropped}

    def reset(self) -> None:
        self._calls.clear()
        self._station, self._looked_at, self.talking_to = None, -1e9, 0

    # ---- for the radio ----------------------------------------------------------

    def listen(self, station: AnyStation, issue: Issue | None, engine: Engine, raw: SimState, own_callsign: str = "") -> None:
        """Look at the real aircraft now, and queue what the tuned station would just have said to each."""
        now = self._clock()
        tuned = station.key != self._station
        if not tuned and now - self._looked_at < LOOK_EVERY_S:
            return
        self._looked_at = now
        if tuned:
            # A frequency that was just tuned: what was said on it before is not heard now.
            self._station = station.key
            self._calls.clear()
            for heard in self._heard.values():
                heard.ours, heard.left = None, ""
        entries = [entry for entry in raw.get("real_traffic") or [] if isinstance(entry, dict) and not entry.get("ignored")]
        scene = _Scene(station, issue, engine, raw, self._rng)
        talking = 0
        for entry in entries:
            try:
                ident = str(entry["id"])
                known = self._heard.get(ident)
                if known is None or now - known.seen_at > REMEMBER_S:
                    known = self._heard[ident] = Heard()
                heard = known
                came = heard.ours is False and now - heard.seen_at <= SEEN_BEFORE_S
                heard.seen_at = now
                craft = _Craft(entry)
                heard.ours = scene.owns(craft)
                if heard.ours and heard.left != station.key:
                    talking += 1
                    name = spoken(entry)
                    if name and name != own_callsign:
                        for key, said, answered in scene.calls(craft, entry, heard, entries, came):
                            if self._queue(ident, name, key, said, answered, heard, now, quiet=tuned) and key in ONWARD:
                                heard.left = station.key
                self._remember(heard, entry, craft)
            except (KeyError, TypeError, ValueError):
                continue  # an entry that is not what the feed writes: left out
        self.talking_to = talking
        # An aircraft missing from one look is not forgotten: the feed loses one for a moment (an answer without
        # it, an answer that is late), and it would be cleared to land a second time when it came back.
        for ident in [ident for ident, heard in self._heard.items() if now - heard.seen_at > REMEMBER_S]:
            del self._heard[ident]

    def take(self) -> Call | None:
        """The next call to play, if one is waiting and still matches the map."""
        now = self._clock()
        while self._calls:
            call = self._calls.popleft()
            if now - call.at <= FRESH_S:
                self._spoke[call.ident] = now
                self.taken += 1
                return call
            self.dropped += 1
        return None

    def speaking(self) -> set[str]:
        """The aircraft a call was just made to: for the map."""
        now = self._clock()
        self._spoke = {ident: at for ident, at in self._spoke.items() if now - at <= SHOWN_S}
        return set(self._spoke)

    # ---- inside -------------------------------------------------------------------

    def _queue(self, ident: str, name: str, key: str, said: str, answered: str, heard: Heard, now: float, quiet: bool) -> bool:
        """True when the call was made, or had been before this frequency was tuned."""
        if key in WAITS and not quiet and now - heard.spoke_at < AGAIN_S:
            return False  # it is still talking to it: the hand-off is made a little later, not left out
        once = not key.startswith(("level", "heading"))  # a new level or heading is a new call each time
        if once and key in heard.said:
            return False
        if once:
            heard.said.add(key)
        if quiet or now - heard.spoke_at < AGAIN_S:
            return quiet  # said before this frequency was tuned, or too soon after the last call to this aircraft
        heard.spoke_at = now
        self.queued += 1
        reply = f"{answered[0].upper()}{answered[1:]}, {name}"
        if self._rng is not None and answered != said and self._rng.random() < 0.25:
            reply = f"{name}, {answered}"  # some say who they are first; not where it would be the controller's own words
        self._calls.append(Call(now, ident, name, f"{name}, {said}", reply))
        return True

    @staticmethod
    def _remember(heard: Heard, entry: dict, craft: _Craft) -> None:
        heard.selected_ft, heard.selected_heading = entry.get("selected_ft"), entry.get("selected_heading")
        heard.flown = heard.flown or not craft.on_ground
        heard.stopped = craft.on_ground and craft.speed_kt < STOPPED_KT


class _Scene:
    """One look at the aircraft from one station: what is the same for every aircraft in it."""

    def __init__(
        self, station: AnyStation, issue: Issue | None, engine: Engine, raw: SimState, rng: random.Random | None = None
    ) -> None:
        self._rng = rng
        self.station, self.issue, self.engine, self.raw = station, issue, engine, raw
        self.kind = station.kind
        self.airport: Airport | None = getattr(station, "airport", None)
        ident = self.airport.ident if self.airport else getattr(getattr(station, "center", None), "facility", "")
        self.faa = uses_faa_style(ident or "")
        # The feed gives tracks in degrees true, and selected headings as the crew set them: magnetic.
        true = raw.get("heading_true")
        self.variation = (raw.get("heading_mag") or 0.0) - true if true is not None else 0.0
        self.landing: list[str] = []
        self.departing: list[str] = []
        self.has_departure = False
        if self.airport is not None:
            active = engine.active_runways(self.airport, issue) if issue else []
            self.landing, self.departing = split_runways(active) if active else ([], [])
            self.has_departure = engine.db.station_of(self.airport, "departure") is not None
        self.wind = engine._wind(issue, 0.0, self.faa) if issue else ""

    # ---- whose aircraft ---------------------------------------------------------

    def owns(self, craft: _Craft) -> bool:
        """Whether this aircraft is on this station's frequency."""
        kind, airport = self.kind, self.airport
        if kind == "center":
            return not craft.on_ground and (craft.baro_ft or 0.0) >= CENTER_FROM_FT
        if airport is None:
            return False
        miles = distance_nm(airport.lat, airport.lon, craft.lat, craft.lon)
        if craft.on_ground:
            on_runway = self._on_runway(craft) is not None
            return miles <= GROUND_NM and ((kind == "tower" and on_runway) or (kind == "ground" and not on_runway))
        above = (craft.baro_ft or 0.0) - airport.elev_ft
        leaving = craft.vertical_fpm >= DEPARTING_FPM
        towers = miles <= TOWER_NM and above <= TOWER_FT and not (leaving and above >= HANDED_FT)
        if kind == "tower":
            return towers
        if kind not in ("approach", "departure") or towers or miles > TERMINAL_NM or above > TERMINAL_FT:
            return False
        if kind == "departure":
            return leaving
        return not (leaving and self.has_departure)  # approach works the departures too where nobody else does

    def _on_runway(self, craft: _Craft) -> tuple[str, float, float] | None:
        """(the end it is using, how far down the runway as a part of its length, the runway's direction) for an
        aircraft on the ground on a runway and pointing along it."""
        from .vectors import locate

        if craft.track is None:
            return None
        assert self.airport is not None, "a centre owns nobody on the ground"
        for runway in self.airport.runways:
            length_nm = runway.length_m / 1852
            for (end, course), threshold in zip(
                runway.ends(), ((runway.lat1, runway.lon1), (runway.lat2, runway.lon2)), strict=True
            ):
                if _off(craft.track, course) > ALONG_DEG:
                    continue
                place = locate(craft.lat, craft.lon, threshold, (course + 180) % 360)  # along: down the runway
                if -0.03 <= place.along_nm <= length_nm + 0.03 and place.cross_nm <= ON_RUNWAY_NM:
                    return end, place.along_nm / max(length_nm, 0.1), course
        return None

    # ---- what was just said -----------------------------------------------------

    def _one_of(self, *ways: tuple[str, str]) -> tuple[str, str]:
        """One of the ways (the instruction, the readback) the same thing is said on the radio."""
        return self._rng.choice(ways) if self._rng is not None else ways[0]

    def _to(self, key: str, callsign: str, khz: int) -> tuple[str, str, str]:
        """'Contact Eastfield Tower one one niner decimal one'."""
        on = say.frequency(khz)
        return key, *self._one_of(
            (f"contact {callsign} {on}", on),
            (f"contact {callsign} on {on}", f"{on} for {callsign}"),
            (f"contact {callsign} {on}, good day", f"{on}, good day"),
            (f"{callsign} now on {on}", f"over to {callsign} on {on}"),
        )

    def _station_to(
        self, key: str, kind: str, airport: Airport | None = None, bearing_from: float | None = None
    ) -> list[tuple[str, str, str]]:
        """The hand-off to this kind of station of the airport, when it has one on another frequency."""
        of = airport or self.airport
        assert of is not None, "a centre names the airport"
        target = self.engine.db.station_of(of, kind, bearing_from)
        return [self._to(key, target.callsign, target.khz)] if target and target.khz != self.station.khz else []

    def _centre_to(self, key: str, lat: float, lon: float, feet: float) -> list[tuple[str, str, str]]:
        """The hand-off to the centre that works this place, when it is not the one tuned."""
        centers = self.engine.centers
        center = centers.at(lat, lon, feet) if centers else None
        if centers is None or center is None or center.oceanic or center is getattr(self.station, "center", None):
            return []
        target = centers.station_for(center, (lat, lon, feet), self.engine.db)
        same = target.khz == self.station.khz or target.callsign == self.station.callsign
        return [] if same else [self._to(key, target.callsign, target.khz)]

    def _onward(self, craft: _Craft) -> list[tuple[str, str, str]]:
        """The hand-off of an aircraft in the air that is about to leave this controller's airspace."""
        feet, airport = craft.baro_ft or 0.0, self.airport
        if craft.track is None:
            return []
        if self.kind == "center":
            coming = self._coming_down_to(craft)
            if coming:
                return coming
            ahead = move(craft.lat, craft.lon, craft.track, craft.speed_kt * NEXT_CENTRE_S / 3600)
            assert is_centre(self.station), "by its kind"
            center = self.station.center
            if center.contains(craft.lat, craft.lon) and not center.contains(*ahead):
                return self._centre_to("to_next_centre", *ahead, feet)
            return []
        if airport is None or craft.vertical_fpm < DEPARTING_FPM:
            return []
        miles = distance_nm(airport.lat, airport.lon, craft.lat, craft.lon)
        above = feet - airport.elev_ft
        if above < LOW_FT or (above < TO_CENTRE_FT and miles < TO_CENTRE_NM):
            return []
        return self._centre_to("to_centre", craft.lat, craft.lon, max(feet, CENTER_FROM_FT))

    def _nearly_there(self, craft: _Craft) -> bool:
        """About to come into the tower's airspace to land, on a way in that lines up with the runway only at the end."""
        airport = self.airport
        assert airport is not None, "asked by an approach controller"
        miles = distance_nm(airport.lat, airport.lon, craft.lat, craft.lon)
        above = (craft.baro_ft or 0.0) - airport.elev_ft
        if miles > TOWER_NM + 2 or above > TOWER_FT or craft.vertical_fpm > -AGAINST_FPM or not self._points_at(craft, airport):
            return False
        nearest = self.engine.db.with_runway(craft.lat, craft.lon, TOWER_NM + 2, MAIN_RUNWAY_M[-1], limit=1)
        return not nearest or nearest[0][1].ident == airport.ident  # and not to the next airport over

    def _points_at(self, craft: _Craft, airport: Airport) -> bool:
        return (
            craft.track is not None and _off(bearing(craft.lat, craft.lon, airport.lat, airport.lon), craft.track) <= TOWARDS_DEG
        )

    def _coming_down_to(self, craft: _Craft) -> list[tuple[str, str, str]]:
        """To the approach controller of the airport it is coming down to: the main one of those ahead of it."""
        if craft.vertical_fpm > -AGAINST_FPM:
            return []
        for length_m in MAIN_RUNWAY_M:
            near = self.engine.db.with_runway(craft.lat, craft.lon, TO_APPROACH_NM[1], length_m)
            ahead = [
                airport for miles, airport in near
                if miles >= TO_APPROACH_NM[0] and (craft.baro_ft or 0.0) - airport.elev_ft <= TO_APPROACH_FT
                and self._points_at(craft, airport)
            ]  # fmt: skip
            for airport in sorted(ahead, key=lambda one: -max(runway.length_m for runway in one.runways)):
                side = (bearing(airport.lat, airport.lon, craft.lat, craft.lon) + self.variation) % 360
                found = self._station_to("to_approach", "approach", airport, side)
                if found:
                    return found
        return []

    def _first_call(self, craft: _Craft) -> list[tuple[str, str, str]]:
        """What an aircraft that has just come to this frequency is told on its first call. Approach has many around it that
        are going somewhere else: only one coming down towards its airport is spoken to."""
        known = "radar contact" if self.faa else self._one_of(("radar contact", ""), ("identified", ""))[0]
        if self.kind == "center":
            return [("first", known, "roger")]
        if not self.landing or craft.vertical_fpm > -AGAINST_FPM:
            return []
        assert self.airport is not None, "it has runways that are landed on"
        if not self._points_at(craft, self.airport):
            return []
        runway = say.runway(self.landing[0])
        return [("first", f"{known}, expect vectors runway {runway}", f"expecting vectors runway {runway}")]

    def calls(
        self, craft: _Craft, entry: dict, heard: Heard, entries: list[dict], came: bool = False
    ) -> list[tuple[str, str, str]]:
        """(what it is, the instruction, the readback) of each call this station has just made to this aircraft. `came`:
        it was on another controller's frequency at the last look."""
        if self.kind == "tower":
            return self._tower(craft, heard, entries)
        if self.kind == "ground":
            return self._ground(craft, heard)
        found = self._radar(craft, entry, heard)
        if self.kind == "approach" and self.airport is not None:
            use = realrunways.uses(self.airport, craft)
            if (use and use[0] == realrunways.LANDING) or self._nearly_there(craft):
                return found + self._station_to("to_tower", "tower")
        if not found and came and self.kind in ("approach", "center"):
            found = self._first_call(craft)
        return found or self._onward(craft)

    def _final_nm(self, craft: _Craft, end: str) -> float:
        from .vectors import locate

        assert self.airport is not None, "asked by a tower"
        for runway in self.airport.runways:
            for (name, course), threshold in zip(
                runway.ends(), ((runway.lat1, runway.lon1), (runway.lat2, runway.lon2)), strict=True
            ):
                if name == end:
                    return locate(craft.lat, craft.lon, threshold, course).along_nm
        return 0.0

    def _tower(self, craft: _Craft, heard: Heard, entries: list[dict]) -> list[tuple[str, str, str]]:
        airport, tail = self.airport, f", {self.wind}" if self.wind else ""
        if craft.on_ground:
            place = self._on_runway(craft)
            if place is None:
                return []
            end, part, _ = place
            runway = say.runway(end)
            if not heard.flown and part <= LINED_UP and craft.speed_kt <= LINED_UP_KT:
                said = (f"runway {runway}, cleared for takeoff{tail}", f"cleared for takeoff runway {runway}")
                first = f"{self.wind}, runway {runway}, cleared for takeoff" if self.wind else said[0]
                return [("takeoff", *self._one_of(said, (first, f"runway {runway}, cleared for takeoff")))]
            return self._station_to("vacated", "ground") if heard.flown and craft.speed_kt <= VACATING_KT else []
        assert airport is not None, "a tower is an airport's"
        use = realrunways.uses(airport, craft)
        if use is None:
            return []
        runway = say.runway(use[1])
        if use[0] == realrunways.DEPARTING:
            above = (craft.baro_ft or 0.0) - airport.elev_ft
            return self._station_to("departed", "departure") if above >= 400 else []
        miles = self._final_nm(craft, use[1])
        if miles > LAND_NM:
            return []
        ahead = any(
            other["id"] != craft.hex
            and not other.get("ignored")
            and realrunways.uses(airport, _Craft(other)) == use
            and self._final_nm(_Craft(other), use[1]) < miles
            for other in entries
            if not other.get("on_ground") and other.get("heading_true") is not None and other.get("altitude_ft") is not None
        )
        if ahead and not self.faa:
            return [("continue", f"continue approach runway {runway}, number two", f"continue approach runway {runway}")]
        number = "number two, " if ahead else ""
        said = (f"{number}runway {runway}, cleared to land{tail}", f"cleared to land runway {runway}")
        first = f"{number}{self.wind}, runway {runway}, cleared to land" if self.wind else said[0]
        return [("land", *self._one_of(said, (first, f"runway {runway}, cleared to land")))]

    def _ground(self, craft: _Craft, heard: Heard) -> list[tuple[str, str, str]]:
        if craft.speed_kt < TAXIING_KT:
            return []
        if heard.flown:
            where = "the ramp" if self.faa else "the apron"
            return [("taxi_in", f"taxi to {where}", f"taxi to {where}")]
        if heard.stopped and self.departing:
            # Which runway it was given is not known: the departing runway nearest to it, by the airport's own
            # taxiways from where it stands.
            airport, engine = self.airport, self.engine
            assert airport is not None, "it has runways that are left from"
            end = min(self.departing, key=lambda one: distance_nm(craft.lat, craft.lon, *engine._threshold(airport, one)))
            via = ""
            try:
                from .taxi import route_to_runway

                route = route_to_runway(engine.network(airport), craft.lat, craft.lon, end, engine._threshold(airport, end))
                if route and route.taxiways:
                    via = f" via {say.join([say.taxiway(name) for name in route.taxiways[:4]])}"
            except Exception:
                pass  # an airport with no taxiways in the scenery: the runway alone
            runway = say.runway(end)
            text = f"runway {runway}, taxi{via}" if self.faa else f"taxi to holding point runway {runway}{via}"
            return [("taxi_out", text, text)]
        return []

    def _radar(self, craft: _Craft, entry: dict, heard: Heard) -> list[tuple[str, str, str]]:
        """Approach, departure and the centre: a new level, a new heading, a departure's first call."""
        found: list[tuple[str, str, str]] = []
        feet = craft.baro_ft or 0.0
        selected = entry.get("selected_ft")
        climb, descend = ("climb and maintain", "descend and maintain") if self.faa else ("climb", "descend")
        airport = self.airport

        def level_call(to: float) -> tuple[str, str] | None:
            if abs(to - feet) < LEVEL_APART_FT:
                return None
            rate = craft.vertical_fpm
            if (to > feet and rate <= -AGAINST_FPM) or (to < feet and rate >= AGAINST_FPM):
                return None  # the altitude for a go-around, set on the way down; not where it was sent
            if airport is not None and to < airport.elev_ft + LOWEST_FT:
                return None
            verb, level = climb if to > feet else descend, _level(to, self.faa)
            down = verb.split()[0]
            now = f"{verb} {level}" if self.faa else f"{down} now {level}"
            return self._one_of(
                (f"{verb} {level}", f"{down} {level}"),
                (f"{verb} {level}", f"{down}ing {level}"),
                (
                    now,
                    f"{level}, {'leaving' if down == 'descend' else 'climbing from'} {_level(round(feet / 100) * 100, self.faa)}",
                ),
            )

        first_call = (
            self.kind == "departure"
            and airport is not None
            and "radar" not in heard.said
            and RADAR_FT[0] <= feet - airport.elev_ft <= RADAR_FT[1]
        )
        if first_call:
            # The departure's first call: identified, and climbed to the level it has set, in one transmission.
            words = level_call(selected) if selected is not None and selected > feet else None
            said = f"radar contact, {words[0]}" if words else "radar contact"
            found.append(("radar", said, words[1] if words else "roger"))
        elif selected is not None and heard.selected_ft is not None and abs(selected - heard.selected_ft) >= LEVEL_CHANGE_FT:
            words = level_call(selected)
            if words:
                found.append((f"level {round(selected)}", *words))
        bug, track = entry.get("selected_heading"), craft.track
        if (
            bug is not None
            and heard.selected_heading is not None
            and track is not None
            and _off(bug, heard.selected_heading) >= HEADING_CHANGE_DEG
            and abs(bug - round(bug / 5) * 5) <= HEADING_ROUND_DEG
        ):
            turn = (bug - (track + self.variation) + 180) % 360 - 180
            if abs(turn) >= HEADING_OFF_TRACK_DEG:
                side, heading = "right" if turn > 0 else "left", say.heading(round(bug / 5) * 5)
                said, answered = self._one_of(
                    (f"turn {side} heading {heading}", f"{side} heading {heading}"),
                    (f"turn {side} heading {heading}", f"{side} turn, heading {heading}"),
                    (f"{side} turn heading {heading}", f"{side} heading {heading}"),
                )
                joined = self._joins(craft, round(bug / 5) * 5) if self.kind == "approach" else None
                if joined:
                    said, answered = f"{said}, cleared {joined}", f"{answered}, cleared {joined}"
                found.append((f"heading {round(bug)}", said, answered))
        return found

    def _joins(self, craft: _Craft, heading_mag: float) -> str | None:
        """'I L S approach runway two seven' when this heading takes the aircraft onto the final of a runway that
        is landing: the turn onto final comes with the approach clearance."""
        from .procedures import choose_approach
        from .vectors import locate

        airport = self.airport
        if airport is None or (craft.baro_ft or 0.0) - airport.elev_ft > INTERCEPT_FT:
            return None
        for runway in airport.runways:
            for (end, course), threshold in zip(
                runway.ends(), ((runway.lat1, runway.lon1), (runway.lat2, runway.lon2)), strict=True
            ):
                if end not in self.landing:
                    continue
                place = locate(craft.lat, craft.lon, threshold, course)
                angle = _off(heading_mag - self.variation, course)
                if INTERCEPT_DEG[0] <= angle <= INTERCEPT_DEG[1] and INTERCEPT_NM[0] <= place.along_nm <= INTERCEPT_NM[1]:
                    approach = choose_approach(self.engine.procedures(airport.ident), end)
                    kind = approach.spoken if approach else "visual"
                    return f"{kind} approach runway {say.runway(end)}"
        return None
