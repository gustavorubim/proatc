"""A made-up world of airports with charts: arrivals, approaches, safe altitudes and centres, written as the real data
writes them, and with the oddities real ones have.

The faults found on real flights into real airports were in the meeting of two things that each look ordinary: an
arrival that ends beyond the runway and an approach that begins there, a sector altitude above the arrival's own, two
sectors of a centre with one name. `test_world.py` has a plain world, where none of that meets. Here every airport is
put together from the lists below (`LISTS`, and `FIELDS`), each gone through in an order of its own, so that all of
each is there and many pairs are. To cover something new, add a line to `ADDED`: the airports there were stay the same.

The rows go through the app's own readers. What a test knows of an airport is in its `Place`, as it was drawn: the
charts a pilot has. Nothing here asks the engine what it made of them.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from pathlib import Path

from proatc import phraseology as say
from proatc.centers import CenterIndex, parse_atc
from proatc.navdata import AirportDB, bearing, build_index, distance_nm, wrap_lon
from proatc.navfix import NavFix, parse_fixes, parse_mora, parse_msa, parse_msa_sectors
from proatc.procedures import NavaidNames, parse_cifp
from proatc.verify import BAD_TEXT

Point = tuple[float, float]

# Where an arrival goes, and the angle between the way it comes from and the final approach (0: straight in, 180: from
# behind the airport).
SHAPES: dict[str, tuple[int, ...]] = {
    "joins": (20, 60, 100),  # ends at the fix the approach begins at
    "downwind": (180, 150, 125),  # passes beside the airport and ends on a downwind leg
    "over": (90, 40, 140),  # ends over the airport
    "short": (0, 90, 170),  # ends thirty-six miles before it
    "beyond": (170, 145),  # ends at an approach's first fix beyond the runway: curved legs lead back
    "across": (15, 25),  # the same, from in front: over final on the way there
    "loop": (60, 85),  # the long way round: out, and back in to the approach's first fix
    "beside": (25, 45),  # ends beside final
    "none": (0, 45, 90, 135, 180),  # no arrival at all
    "parts": (75, 105),  # a part for each runway, that go to different sides
}
LEADS = (75, 105)  # an arrival with a part for each runway, that ends where an approach to it begins
TOWNS = (
    ("Ash", "Birch", "Cold", "Dun", "Elm", "Fair", "Green", "Hazel", "Iron", "King"),
    ("bridge", "bury", "combe", "field", "ford", "haven", "mouth", "port", "stead", "wick", "ton", "well", "stock", "worth"),
)
PLAIN = ("joins", "short", "beside", "none")
LEVELS = ("at", "windows", "none", "above", "below", "close", "speeds", "mixed", "hole", "last")
APPROACHES = (
    "ils",
    "letters",
    "curved",
    "winding",
    "ils and rnav",
    "vor",
    "no heights",
    "bare ils",
    "long",
    "none",
    "data of elsewhere",
)
SECTORS = ("one", "high", "sides", "none", "middling", "unknown side", "unknown", "navaid")
GRIDS = ("low", "high", "none", "one side")
CENTRES = ("one", "two", "late", "gap", "one name", "small", "ocean", "channels", "corner", "shared")
SERVICES = ("full", "sectors", "full", "tower", "full", "approach only", "full", "nobody")
# (first letters, height above the sea, runway heading, whether the airport's data leaves the zero of a runway out)
FIELDS = (
    ("K", 30, 90, True),
    ("ED", 400, 253, False),
    ("K", 5400, 164, False),
    ("LF", 1200, 20, False),
    ("NZ", 60, 55, False),
    ("K", 700, 100, True),
    ("SK", 7300, 132, False),
    ("ES", 100, 300, False),
)
# What a place is put together from: `Place.made_of` has one of each.
LISTS = {"arrival": SHAPES, "levels": LEVELS, "approach": APPROACHES, "sectors": SECTORS, "grid": GRIDS, "centres": CENTRES,
         "controllers": SERVICES}  # fmt: skip
# Each airport has a sky of its own: rows of them round the earth, the first of each row at the date line.
ROWS, APART_DEG = (-46, -33, -20, -7, 6, 19, 32, 45, 58), 13.0
# Parts that matter together, and that the deal may leave apart: a place more for each line.
TOGETHER: tuple[dict[str, str], ...] = (
    # An arrival whose own altitudes are below the sector altitude, up to the last turn and up to final.
    {"arrival": "downwind", "levels": "windows", "approach": "ils", "sectors": "middling"},
    {"arrival": "downwind", "levels": "at", "approach": "letters", "sectors": "middling"},
    {"arrival": "beside", "levels": "windows", "approach": "vor", "sectors": "middling"},
    # Straight to where an I L S begins, with no altitudes on the way that bring a flight down for it.
    {"arrival": "joins", "levels": "none", "approach": "ils", "sectors": "one"},
    {"arrival": "joins", "levels": "last", "approach": "long", "sectors": "none"},
    {"arrival": "joins", "levels": "none", "approach": "winding", "sectors": "one"},
)
# Places after those: what is written here, and the rest dealt. A kind of airport that is new comes in here, and the
# airports there were stay as they are.
ADDED: tuple[dict[str, str], ...] = (
    # An arrival that leads each runway to an approach of its own.
    {"arrival": "leads", "approach": "letters", "levels": "at"},
    {"arrival": "leads", "approach": "ils and rnav", "levels": "windows"},
    {"arrival": "leads", "approach": "curved", "levels": "at", "grid": "high", "departure": "none"},
    {"arrival": "leads", "approach": "letters", "levels": "windows", "sectors": "one mountain"},
    # Waypoints ten miles from each other, most of them with an altitude or a speed.
    {"arrival": "short", "levels": "windows", "waypoints": "many"},
    {"arrival": "downwind", "levels": "at", "waypoints": "many", "grid": "high"},
    {"arrival": "loop", "levels": "mixed", "waypoints": "many", "departure": "none"},
    {"arrival": "parts", "levels": "close", "waypoints": "many", "grid": "highest"},
    {"arrival": "beside", "levels": "speeds", "waypoints": "many"},
    {"arrival": "downwind", "levels": "speeds", "waypoints": "many", "centres": "late"},
    # One mountain, high above the rest and away from every way in.
    {"arrival": "downwind", "levels": "none", "sectors": "one mountain"},
    {"arrival": "none", "levels": "none", "sectors": "one mountain", "approach": "ils", "departure": "none"},
    {"arrival": "short", "levels": "windows", "sectors": "one mountain"},
    {"arrival": "none", "levels": "none", "sectors": "one mountain", "approach": "vor", "grid": "highest"},
    # A range of mountains higher than flight level two four zero, between the way in and the other airport.
    {"arrival": "joins", "levels": "at", "grid": "highest", "departure": "none"},
    {"arrival": "short", "levels": "none", "grid": "highest"},
    # An approach that begins far out and high, and high ground.
    {"arrival": "none", "levels": "none", "approach": "long", "grid": "high"},
    {"arrival": "joins", "levels": "last", "approach": "long", "grid": "high"},
    {"arrival": "short", "levels": "at", "approach": "winding", "grid": "high"},
    # No centre over the airport.
    {"arrival": "short", "levels": "windows", "centres": "none over it"},
    {"arrival": "none", "levels": "none", "centres": "none over it"},
    # An arrival for each runway, as most of Europe has them, from the same waypoint and flown to final: filed for the
    # other runway than the one in use. They end where an approach begins, or at the final approach fix of one that
    # has no first fix in the data.
    {"arrival": "one each", "approach": "ils", "levels": "at"},
    {"arrival": "one each", "approach": "bare ils", "levels": "none"},
    {"arrival": "one each", "approach": "letters", "levels": "windows", "grid": "high"},
    {"arrival": "one each", "approach": "bare ils", "levels": "above", "sectors": "one mountain"},
)

COMMON = "ALL"
HIGHEST_FT = 33000  # no arrival has an altitude above this


def there(start: Point, toward: float, miles: float) -> Point:
    """The point so many miles from here, the shortest way, setting out on this bearing."""
    lat, lon, track, part = math.radians(start[0]), math.radians(start[1]), math.radians(toward), miles / 3440.065
    to_lat = math.asin(math.sin(lat) * math.cos(part) + math.cos(lat) * math.sin(part) * math.cos(track))
    east = math.atan2(math.sin(track) * math.sin(part) * math.cos(lat), math.cos(part) - math.sin(lat) * math.sin(to_lat))
    return math.degrees(to_lat), wrap_lon(math.degrees(lon + east))


def miles_along(points: list[Point]) -> float:
    return sum(distance_nm(*a, *b) for a, b in zip(points, points[1:]))


@dataclass
class Leg:
    """A waypoint of a chart, with what the chart has there."""

    fix: str
    at: Point
    low: int | None = None  # not below
    high: int | None = None  # not above
    knots: int | None = None
    role: str = " "  # as the data has it: A, an initial fix; F, the final approach fix

    def row(self, prefix: str, first: bool) -> str:
        """The altitude columns of the data: how they are to be read, the first, the second."""
        level = lambda feet: f"FL{feet // 100:03d}" if feet >= 18000 else f"{feet:05d}"  # noqa: E731
        how, one, two = " ", "", ""
        if self.low is not None and self.high is not None and self.low != self.high:
            how, one, two = "B", level(self.high), level(self.low)
        elif self.low is not None:
            how, one = " " if self.low == self.high else "+", level(self.low)
        elif self.high is not None:
            how, one = "-", level(self.high)
        path = "IF" if first else "TF"
        speed = f"-,{self.knots:03d}" if self.knots else " ,   "
        return f"{prefix},{self.fix},ZZ,E,A,E  {self.role}, ,   ,{path}, , , , , ,      ,    ,    ,    ,    ,{how},{one:>5},{two:>5},     ,{speed},    ,   , , , , , , , , ;"


@dataclass
class Runway:
    end: str  # as the airport's data names it
    padded: str  # as the procedure data does
    course: float
    threshold: Point

    def at(self, out: float, side: float) -> Point:
        """So many miles out along the approach side, and so many to its left as it is flown."""
        here = there(self.threshold, (self.course + 180) % 360, out) if out else self.threshold
        return there(here, (self.course - 90) % 360, side) if side else here


@dataclass
class Approach:
    name: str  # I27R, R09-Z
    runway: Runway
    ways_in: dict[str, list[Leg]]  # from each initial fix
    final: list[Leg]  # and on to the runway

    @property
    def kind(self) -> str:
        return self.name[0]

    @property
    def letter(self) -> str:
        return self.name.split("-")[-1] if "-" in self.name else self.name[4:] if len(self.name) > 4 else ""

    @property
    def said(self) -> str:
        words = {"I": "I L S", "R": "R NAV", "H": "R N P", "D": "V O R D M E"}[self.kind]
        return f"{words} {say.PHONETIC[self.letter]}" if self.letter else words

    def legs(self, fix: str) -> list[Leg]:
        """From this initial fix to the last fix before the runway."""
        legs: list[Leg] = []
        joined = next((n for n, leg in enumerate(self.final) if leg.fix == fix), 0) if not self.ways_in[fix] else 0
        for leg in [*self.ways_in[fix], *self.final[joined:]]:
            if not legs or legs[-1].fix != leg.fix:
                legs.append(leg)
        return legs


@dataclass
class Star:
    name: str
    parts: dict[str, list[Leg]]  # "ALL", then one for each runway end that has its own
    names: dict[str, str] = field(default_factory=dict)  # an arrival of its own for each runway end: what each is called

    def named(self, runway: Runway) -> str:
        return self.names.get(runway.end, self.name)

    def legs(self, runway: Runway | None) -> list[Leg]:
        """As flown to this runway; to no runway yet, what is common to them all."""
        legs = list(self.parts[COMMON])
        for leg in self.parts.get(runway.end, []) if runway else []:
            if leg.fix != legs[-1].fix:
                legs.append(leg)
        return legs


@dataclass
class Sid:
    """A departure: a part for each runway, and what follows them all."""

    name: str
    parts: dict[str, list[Leg]]

    def legs(self, runway: Runway) -> list[Leg]:
        return [*self.parts[runway.end], *self.parts[COMMON]]


@dataclass
class Place:
    """An airport and everything a pilot's charts have of it."""

    ident: str
    centre: Point
    elevation: int
    made_of: dict[str, str]  # what it was put together from
    runways: dict[str, Runway]
    landing: Runway  # the one its arrival is drawn to
    toward: float  # the direction, from the airport, that its flights come from
    origin: str = ""
    neighbour: str = ""  # another airport beside the way in
    aside: Place | None = None  # and one a long way to the side of it, with charts of its own
    route: list[Leg] = field(default_factory=list)  # the waypoints filed before the arrival
    star: Star | None = None
    sid: Sid | None = None
    approaches: list[Approach] = field(default_factory=list)
    sectors: list[tuple[int, int, int]] = field(default_factory=list)  # (from this bearing to the airport, feet, miles)
    grid: dict[tuple[int, int], int] = field(default_factory=dict)
    fixes: dict[str, Point] = field(default_factory=dict)
    named: dict[str, str] = field(default_factory=dict)  # what a waypoint is called on the radio, where it is not its letters
    centres: list[list[str]] = field(default_factory=list)  # rows
    sector_points: list[tuple[str, int, list[Point]]] = field(default_factory=list)  # (name, kHz, its boundary)
    khz: dict[str, int] = field(default_factory=dict)  # its own stations
    american: bool = False

    def __str__(self) -> str:
        return f"{self.ident} ({', '.join(f'{part}: {value}' for part, value in self.made_of.items())})"

    def out(self, miles: float, side: float = 0.0) -> Point:
        """So many miles out along the way its flights come in, and so many to the left as they fly it."""
        here = there(self.centre, self.toward, miles)
        return there(here, (self.toward + 90) % 360, side) if side else here

    def word(self, fix: str) -> str:
        """How a waypoint is said."""
        if fix in self.named:
            return self.named[fix]
        if len(fix) <= 3 or not fix.isalpha():
            return " ".join(say.PHONETIC[letter] for letter in fix)
        return fix.title()

    def sector_ft(self, at: Point) -> int | None:
        """The minimum sector altitude where an aircraft is; None beyond the circle, or where the chart has none."""
        if not self.sectors or distance_nm(*at, *self.centre) > self.sectors[0][2]:
            return None
        toward = bearing(*at, *self.centre)
        holds = min(self.sectors, key=lambda sector: (toward - sector[0]) % 360)
        return None if holds[1] >= 99000 else holds[1]

    def grid_ft(self, at: Point) -> int | None:
        return self.grid.get((math.floor(at[0]), math.floor(at[1])))

    def approaches_to(self, end: str) -> list[Approach]:
        return [approach for approach in self.approaches if approach.runway.end == end]


# ---- drawing one -------------------------------------------------------------------------------------------------------

ODD_NAMES = ("AB999", "CFaaa", "FFaaa", "CIaaa", "D999K", "FIaaa")  # they look like something else


class Names:
    """Waypoint names, none twice; some look like a point on final, or are not a word."""

    def __init__(self, rng: random.Random) -> None:
        self.rng, self.used, self.odd = rng, set[str](), 0

    def new(self, odd: bool = False) -> str:
        if odd:
            self.odd += 1
        while True:
            name = "".join(self.rng.choice("BDGKLMNPRSTV" if n % 2 == 0 else "AEIOU") for n in range(5))
            if odd:
                shape = ODD_NAMES[self.odd % len(ODD_NAMES)]
                name = "".join(self.rng.choice("0123456789" if c == "9" else "AEIOULMNRST") if c in "9a" else c for c in shape)
            if name not in self.used and not BAD_TEXT.search(name.title()):  # the checks take "Nonel" for a hole
                self.used.add(name)
                return name


def _runways(centre: Point, course: int, unpadded: bool, parallel: bool) -> list[tuple[Runway, Runway]]:
    """One runway of two miles, or two of them a mile apart: the two ends of each."""
    found = []
    for side, letters in ((0.5, "LR"), (-0.5, "RL")) if parallel else ((0.0, ("", "")),):
        middle = there(centre, (course - 90) % 360, side) if side else centre
        ends = []
        for heading, letter in ((course, letters[0]), ((course + 180) % 360, letters[1])):
            number = round(heading / 10) % 36 or 36
            padded = f"{number:02d}{letter}"
            end = f"{number}{letter}" if unpadded else padded
            ends.append(Runway(end, padded, float(heading), there(middle, (heading + 180) % 360, 1.0)))
        found.append((ends[0], ends[1]))
    return found


def _hundreds(feet: float, step: int = 100) -> int:
    return int(math.ceil(feet / step) * step)


def _approaches(place: Place, runway: Runway, kind: str, side: int, names: Names) -> tuple[list[Approach], Leg | None]:
    """The approaches to one runway end, and the initial fix an arrival from this side ends at."""
    up, found = place.elevation, []
    if kind == "none":
        return [], None

    def leg(
        out: float, across: float, above: float, role: str = " ", exact: bool = True, odd: bool = False, like: str = ""
    ) -> Leg:
        feet = _hundreds(up + above)
        name = names.new(odd)  # `like`: named as a fix near the runway often is, and far from it
        made = Leg(
            f"{like}{name[:3]}" if like else name, runway.at(out, across), low=feet, high=feet if exact else None, role=role
        )
        place.fixes[made.fix] = made.at
        return made

    course = Leg(f"CF{runway.padded}", runway.at(9.5, 0), low=_hundreds(up + 2800), role=" ")
    faf = leg(5.5, 0, 1800, "F", odd=side > 0)
    place.fixes[course.fix] = course.at
    final = [course, faf]
    left, right = leg(15, 7, 4300, "A", exact=False, odd=side < 0), leg(15, -7, 4300, "A", exact=False)
    near, far = (left, right) if side > 0 else (right, left)
    both = {each.fix: [each, course] for each in (far, near)}  # the one on the other side comes first in the data
    ident = runway.padded
    letter = lambda what: f"{what}" if ident[-1] in "LRC" else f"-{what}"  # noqa: E731
    if kind in ("ils", "ils and rnav"):
        found = [Approach(f"I{ident}", runway, both, final)]
        if kind == "ils and rnav":
            found.append(Approach(f"R{ident}{letter('Y')}", runway, {far.fix: both[far.fix]}, final))
            found.append(Approach(f"R{ident}{letter('Z')}", runway, {near.fix: both[near.fix]}, final))
    elif kind == "letters":
        found = [
            Approach(f"R{ident}{letter('X')}", runway, {far.fix: both[far.fix]}, final),
            Approach(f"R{ident}{letter('Z')}", runway, {near.fix: both[near.fix]}, final),
        ]
    elif kind == "curved":
        # From beyond the runway, back past it and round onto final.
        near = leg(-9, 6 * side, 7200, "A", exact=False, like="FF")
        way = [near, leg(0, 6 * side, 5000, exact=False), leg(7.5, 5.5 * side, 3000, exact=False), leg(9.5, 2.5 * side, 2300)]
        low = leg(-7, -8 * side, 3900, "A", exact=False)  # and one that a flight could get down from, on the other side
        round_ = [low, leg(6, -8 * side, 3000, exact=False), leg(9.5, -2.5 * side, 2300)]
        found = [Approach(f"H{ident}{letter('Z')}", runway, {near.fix: way, low.fix: round_}, [faf])]
    elif kind == "winding":  # across final and back: the way along it is much longer than the miles to the runway
        near = leg(18, 5 * side, 7400, "A", exact=False, like="CI")
        way = [near, leg(9, -1.2 * side, 4900), leg(8, 5 * side, 3300), leg(4.5, 0, 1500, "F")]
        found = [Approach(f"H{ident}{letter('Y')}", runway, {near.fix: way}, [way[-1]])]
    elif kind in ("vor", "bare ils"):
        found = [Approach(f"{'D' if kind == 'vor' else 'I'}{ident}", runway, {}, final)]
        if place.made_of["arrival"] == "one each":
            found[0].ways_in[faf.fix] = []  # the arrivals end at it
            return found, faf
    elif kind == "no heights":
        bare = [Leg(each.fix, each.at, role=each.role) for each in final]
        found = [Approach(f"I{ident}", runway, {}, bare)]
    elif kind == "long":  # over high ground: a high fix far out on final
        steps = [leg(18, 0, 5600), leg(12, 0, 3900)]
        high = steps[0] if side < 0 else leg(29, 0, 9000, like="FF")
        high.role = "A"
        near = far = high
        steps = steps if side < 0 else [high, *steps]
        found = [Approach(f"I{ident}", runway, {high.fix: steps[:-1]}, [*steps, faf])]
    elif kind == "data of elsewhere":  # drawn for a field at the height of the sea
        low = [Leg(each.fix, each.at, low=1800, high=1800, role=each.role) for each in final]
        found = [Approach(f"I{ident}", runway, {}, low)]
    has_way_in = any(approach.ways_in for approach in found)
    return found, near if has_way_in else None


def _levels(place: Place, points: list[Point], onward: float, how: str, rng: random.Random) -> list[dict[str, int]]:
    """What the chart has at each waypoint of an arrival, on a path an airliner flies down to the runway. `onward`: the
    miles from its last waypoint to the runway."""
    found: list[dict[str, int]] = []
    count = len(points)
    for index in range(count):
        to_go = miles_along(points[index:]) + onward
        path = min(place.elevation + 265 * to_go, HIGHEST_FT)
        thousands = int(math.ceil(path / 1000) * 1000)
        kind = how
        if how == "mixed":
            kind = ("windows", "speeds", "above", "at", "below")[index % 5]
        if how == "hole":
            kind = "none" if index == count - 2 else "at"
        if how == "last":
            kind = "at" if index == count - 1 else "none"
        if how == "close":  # one of them held high until a steep way down to the next: too steep to be given on its own
            kind = "at"
            if index == 1 and count > 2:
                kind = "below"  # so that a flight told of both in time can come down to them
                after = min(place.elevation + 265 * (miles_along(points[2:]) + onward), HIGHEST_FT)
                thousands = min(int((after + 385 * distance_nm(*points[1], *points[2])) / 1000) * 1000 - 1000, HIGHEST_FT)
        entry: dict[str, int] = {}
        if kind == "at":
            entry = {"low": thousands, "high": thousands}
        elif kind == "windows":
            entry = {"low": max(thousands - 3000, place.elevation + 3000), "high": thousands + 1000}
        elif kind == "above":
            entry = {"low": max(thousands - 2000, place.elevation + 3000)}
        elif kind == "below":
            entry = {"high": thousands + 1000}
        if kind == "speeds" or (how == "mixed" and index == count - 1):
            entry["knots"] = rng.choice((210, 250, 280)) if index else 280
        found.append(entry)
    return found


def _begin_at_navaid(place: Place, legs: list[Leg], number: int) -> str:
    """The arrival begins at a radio navaid, said by its name; the data has where it is behind the name, or part of it."""
    word = f"{legs[0].fix.title()} Hill"
    old, ident = legs[0].fix, "".join("BDGKLMNPRSTV"[number // 12**n % 12] for n in (1, 0)) + "Q"
    legs[0].fix, place.named[ident] = ident, word
    place.fixes[ident] = place.fixes.pop(old)
    lat, lon = legs[0].at
    where = "(TOWNVILLE)" if number % 8 == 1 else "(TOWNVI"
    return f"3 {lat:.6f} {lon:.6f} 100 11500 130 0.0 {ident} ENRT ZZ {word.upper()} {where} VOR/DME"


def _more(points: list[Point]) -> list[Point]:
    """The same way, with a waypoint more wherever two are far apart."""
    found = points[:1]
    for one, two in zip(points, points[1:]):
        miles = distance_nm(*one, *two)
        pieces = max(1, round(miles / 11))
        found += [there(one, bearing(*one, *two), miles * piece / pieces) for piece in range(1, pieces)] + [two]
    return found


def _arrival(place: Place, side: int, ways_in: dict[str, Leg | None], names: Names, rng: random.Random) -> Star | None:
    """The arrival, drawn to the runway the place lands on."""
    runway, shape, how = place.landing, place.made_of["arrival"], place.made_of["levels"]
    iaf = ways_in[runway.end]
    if shape == "none":
        return None
    outer = [place.out(78), place.out(56)]
    ends_at = iaf.at if iaf else runway.at(15, 7 * side)
    tails: dict[str, list[Point]] = {
        "joins": [place.out(36), ends_at],
        "downwind": [runway.at(-14, 7 * side), runway.at(0, 7 * side), runway.at(13, 7 * side)],
        "over": [place.out(20), place.centre],
        "short": [place.out(36)],
        "beyond": [place.out(32), ends_at],
        "across": [runway.at(25, -6 * side), ends_at],
        "loop": [runway.at(4, 17 * side), runway.at(29, 17 * side), runway.at(29, 8 * side), ends_at],
        "beside": [runway.at(30, 6 * side), runway.at(15, 2 * side)],
        "parts": [place.out(40)],
        "leads": [place.out(40)],
        "one each": [place.out(40)],
    }
    spaced = _more if place.made_of.get("waypoints") == "many" else list
    points = spaced([*outer, *tails[shape]])
    onward = {
        "downwind": 22.0,
        "over": 45.0,
        "short": 42.0,
        "beyond": 31.0,
        "across": 31.0,
        "beside": 16.0,
        "parts": 50.0,
        "leads": 50.0,
        "one each": 50.0,
    }.get(shape, 19.0)
    joins = iaf is not None and shape in ("joins", "loop", "beyond", "across")

    def drawn(points: list[Point], onward: float, last: Leg | None) -> list[Leg]:
        legs = []
        for index, (at, levels) in enumerate(zip(points, _levels(place, points, onward, how, rng))):
            final = last is not None and index == len(points) - 1
            name = last.fix if final and last else names.new(odd=index == 1)
            if final and last and levels.get("low"):
                levels = {"low": last.low or 0, "high": last.low or 0}
            legs.append(Leg(name, at, levels.get("low"), levels.get("high"), levels.get("knots")))
            place.fixes[name] = at
        return legs

    parts = {COMMON: drawn(points, onward, iaf if joins else None)}
    if shape in ("parts", "leads", "one each"):
        splits = parts[COMMON][-1]
        for end in place.runways.values():
            here = 1 if distance_nm(*end.at(0, 9), *splits.at) < distance_nm(*end.at(0, -9), *splits.at) else -1
            behind = distance_nm(*end.at(-14, 7 * here), *splits.at) < distance_nm(*end.at(14, 7 * here), *splits.at)
            way = [end.at(0, 8 * here), end.at(14, 7 * here)] if behind else [end.at(24, 7 * here), end.at(15, 3 * here)]
            last = ways_in[end.end] if shape != "parts" else None
            if last is not None:
                here = 1 if distance_nm(*end.at(15, 7), *last.at) < distance_nm(*end.at(15, -7), *last.at) else -1
                way = [end.at(-3, 9 * here), end.at(8, 9 * here), last.at] if behind else [last.at]
            parts[end.end] = [splits, *drawn(spaced([splits.at, *way]), 22.0 if last is None else 19.0, last)[1:]]
    star = Star(f"{parts[COMMON][0].fix[:4]}{rng.randrange(1, 9)}{'A' if not place.american else ''}", parts)
    if shape == "one each":
        star.names = {end: f"{star.name[:5]}{letter}" for end, letter in zip(place.runways, "STUV")}
        star.name = next(name for end, name in star.names.items() if end != runway.end)
    return star


def _departure(place: Place, number: int, names: Names) -> Sid:
    """The departure. Each runway's part holds a flight down at a level of its own, lower than what follows does."""
    parts: dict[str, list[Leg]] = {}
    for index, runway in enumerate(place.runways.values()):
        held = _hundreds(place.elevation + 3000 + 1000 * ((number + index) % 4), 1000)
        kinds = ({"low": held, "high": held}, {"high": held}, {"low": held - 1000, "high": held})
        parts[runway.end] = [
            Leg(names.new(), runway.at(-5, 0), low=_hundreds(place.elevation + 1500)),
            Leg(names.new(), runway.at(-10, 0), **kinds[(number + index) % 3]),
        ]
    highest = _hundreds(place.elevation + 9000, 1000)
    parts[COMMON] = [
        Leg(names.new(), there(place.centre, (place.toward + 90) % 360, 30), low=highest - 2000, high=highest),
        Leg(names.new(), there(place.centre, (place.toward + 90) % 360, 45), low=highest + 1000),
    ]
    place.fixes.update({leg.fix: leg.at for legs in parts.values() for leg in legs})
    return Sid(f"{parts[COMMON][-1].fix[:4]}{number % 9 + 1}{'A' if not place.american else ''}", parts)


def _safe_altitudes(place: Place, kind: str, grid: str, side: int) -> None:
    """The sector altitudes round the airport, and the terrain grid beyond them."""
    up = place.elevation
    low, high = _hundreds(up + 2300), _hundreds(up + 8300)
    # Sectors run by the bearing toward the airport. "sides": high ground on the side away from the landing pattern.
    toward = round((place.landing.course + (90 if side > 0 else -90)) / 10) * 10 % 360  # to the airport from that side
    start, opposite = (toward - 90) % 360, (toward + 90) % 360
    # A mountain where nobody comes by: as far as can be from the way in, from final and from the pattern beside it.
    used = [
        (way + 180) % 360 for way in (place.toward, place.landing.course + 180, place.landing.course + (90 if side < 0 else -90))
    ]
    apart = lambda middle: min(abs((middle - way + 180) % 360 - 180) for way in used)  # noqa: E731
    peak = (max(range(0, 360, 10), key=apart) - 35) % 360
    place.sectors = {
        "none": [],
        "one": [(0, low, 25)],
        "navaid": [(0, low, 25)],
        "high": [(0, high, 25)],
        "middling": [(0, _hundreds(up + 5200), 25)],  # above an arrival's own altitudes, and not above the way the vectors go
        "sides": [(start, low, 25), (opposite, high, 25)],
        "unknown side": [(start, low, 25), (opposite, 99900, 25)],
        "unknown": [(0, 99900, 25)],
        "one mountain": [(peak, _hundreds(up + 11000), 25), ((peak + 70) % 360, low, 25)],
    }[kind]
    if grid == "none":
        return
    lat, lon = math.floor(place.centre[0]), math.floor(place.centre[1])
    for row in range(-6, 7):
        for column in range(-9, 10):
            cell = (lat + row, int((lon + column + 180) % 360 - 180))
            middle = (cell[0] + 0.5, cell[1] + 0.5)
            away = distance_nm(*middle, *place.centre)
            mountain = grid == "high" and away > 40
            if grid == "one side":
                mountain = away > 30 and abs((bearing(*place.centre, *middle) - place.toward + 180) % 360 - 180) < 60
            place.grid[cell] = _hundreds(up + (9200 if mountain else 2600))
            beside_it = min(distance_nm(*middle, *place.out(miles, 0)) for miles in range(0, 160, 10))
            if grid == "highest" and beside_it > 45 and distance_nm(*middle, *place.out(100, 60)) < 45:
                place.grid[cell] = 25700  # a range between the way in and the other airport


ASIDE = (90, 150)  # where the other airport is: miles out along the way in, and to the side of it


def _centres(place: Place, kind: str, number: int) -> None:
    """The centres its flights come through. Miles are along the way in: positive before the airport, negative past it."""
    first, second = 132000 + number * 25 % 1000, 133000 + number * 25 % 1000
    name = CENTRE_NAMES[number % len(CENTRE_NAMES)]
    facility = "KZ" if place.american else "EC"

    def box(near: float, far: float, ragged: float | None = None) -> list[Point]:
        """From side to side across the way in; the edge at `ragged` miles runs in a zigzag."""
        sides = [step * 45.0 for step in range(-5, 6)]
        edge = lambda miles: [miles + (0 if miles != ragged else 8 if n % 2 else -4) for n in range(len(sides))]  # noqa: E731
        one = [place.out(miles, across) for miles, across in zip(edge(near), sides)]
        return one + [place.out(miles, across) for miles, across in zip(edge(far), sides)][::-1]

    def centre(title: str, khz: int, points: list[Point], channel: bool = False) -> None:
        line = f"CHAN {khz}" if channel else f"FREQ {khz // 10}"
        place.centres.append(
            ["CONTROLLER", f"NAME {title}", f"FACILITY_ID {facility}{number:02d}", "ROLE ctr", line,
             "AIRSPACE_POLYGON_BEGIN 0 60000", *(f"POINT {lat:.5f} {lon:.5f}" for lat, lon in points),
             "AIRSPACE_POLYGON_END", "CONTROLLER_END", ""]
        )  # fmt: skip
        place.sector_points.append((title, khz, points))

    behind, before = -170.0, 260.0
    if kind == "one":
        centre(name, first, box(behind, before))
    elif kind == "channels":
        centre(name, first + 5, box(behind, 92), channel=True)
        centre(f"UPPER {name}", second + 15, box(92, before), channel=True)
    elif kind in ("two", "shared"):  # shared: on the frequency of an approach controller of an airport on the way
        centre(name, place.khz["neighbour"] if kind == "shared" else first, box(behind, 96, ragged=96))
        centre(f"UPPER {name}", second, box(96, before, ragged=96))
    elif kind == "late":  # the boundary a few miles before approach takes the flight
        centre(name, first, box(behind, 53))
        centre(f"UPPER {name}", second, box(53, before))
    elif kind == "gap":
        centre(name, first, box(behind, 80))
        centre(f"UPPER {name}", second, box(104, before))
    elif kind == "one name":  # three sectors
        centre(name, first, box(behind, 88))
        centre(name, second, box(88, 122))
        centre(name, second + 500, box(122, before))
    elif kind == "small":  # the airport's own, and no more than that
        centre(name, first, box(behind, 30))
        centre(f"UPPER {name}", second, box(30, before))
    elif kind == "none over it":  # a hole in the data round the airport
        centre(name, first, box(38, before))
    elif kind == "ocean":
        centre(f"{name} OCEANIC", first, box(behind, 97))
        centre(f"UPPER {name}", second, box(97, before))
    elif kind == "corner":  # a corner of the next sector lies across the way in
        notch = [place.out(84, -225), place.out(97, 40), place.out(110, -225)]
        rest = [(before, -225), (before, 225), (behind, 225), (behind, -225)]
        centre(name, first, [*notch, *(place.out(*corner) for corner in rest)])
        centre(f"UPPER {name}", second, notch)


CENTRE_NAMES = ("NORDMARK", "WESTFOLD", "SUDERLAND", "OSTWALD", "MITTELAND", "HOCHTAL", "GRANVALE", "SANTORA")


class World:
    """The places drawn from a seed, and the sim's data for them."""

    def __init__(self, folder: Path, seed: int = 1, count: int = 90) -> None:
        self.rng = random.Random(seed)
        self.names = Names(self.rng)
        self.places: list[Place] = []
        steps = {lat: APART_DEG / math.cos(math.radians(lat)) for lat in ROWS}
        self.slots = [(lat + 0.4, wrap_lon(179.6 + step * n)) for lat, step in steps.items() for n in range(int(360 / step))]
        self.rng.shuffle(self.slots)
        self.airports: list[str] = ["A", "1200 test", ""]
        self.cifp: dict[str, list[str]] = {}
        self.msa: list[str] = []
        self.navaids: list[str] = []
        self.asides: list[Place] = []
        chosen = {part: self._dealt(list(values), count) for part, values in LISTS.items()}
        for number in range(count):
            self.places.append(self._place(number, {key: values[number] for key, values in chosen.items()}))
        for number, fixed in enumerate(TOGETHER, count):
            made_of = {part: self.rng.choice(tuple(values)) for part, values in LISTS.items()}
            made_of |= {"controllers": "full", "centres": "one", "grid": "low"} | fixed
            self.places.append(self._place(number, made_of))
        for number, fixed in enumerate(ADDED, len(self.places)):
            made_of = {part: self.rng.choice(tuple(values)) for part, values in LISTS.items()}
            made_of |= {"controllers": "full", "centres": "one", "grid": "low", "sectors": "one"} | fixed
            self.places.append(self._place(number, made_of))
        for number, place in enumerate(self.places):
            if place.made_of.get("departure") == "none":
                continue
            place.sid = _departure(place, number, self.names)
            for part, legs in place.sid.parts.items():
                kind, part_of = (5, "ALL") if part == COMMON else (4, f"RW{place.runways[part].padded}")
                self.cifp[place.ident] += [
                    "SID:" + leg.row(f"{(index + 1) * 10:03d},{kind},{place.sid.name},{part_of}", index == 0)
                    for index, leg in enumerate(legs)
                ]
        for number, place in enumerate(self.places):
            place.aside = self._aside(place, number)
        self._load(folder)

    def _dealt(self, values: list[str], count: int) -> list[str]:
        """Each of the values as often as the others, in an order of its own."""
        cards: list[str] = []
        while len(cards) < count:
            hand = list(values)
            self.rng.shuffle(hand)
            cards += hand
        return cards[:count]

    def _place(self, number: int, made_of: dict[str, str]) -> Place:
        rng, names = self.rng, self.names
        prefix, elevation, course, unpadded = FIELDS[number % len(FIELDS)]
        if made_of["approach"] == "data of elsewhere" and elevation < 1000:
            elevation = 3300
        letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
        ident = (prefix + letters[number % 24] + letters[number // 24] + "X")[:4]
        centre = self.slots.pop()
        course = (course + number // len(FIELDS) * 70) % 360
        strips = _runways(centre, course, unpadded, parallel=number % 3 == 0)
        runways = {end.end: end for strip in strips for end in strip}
        landing = list(runways.values())[rng.randrange(len(runways))]
        shape, side = made_of["arrival"], rng.choice((1, -1))
        if shape in ("beyond", "across"):
            made_of["approach"] = "curved"  # an arrival ends beyond the runway where an approach begins there
        if made_of["controllers"] in ("tower", "nobody") and shape not in PLAIN:
            shape = made_of["arrival"] = PLAIN[number % len(PLAIN)]  # nobody there gives the vectors the others end with
        if made_of["controllers"] in ("tower", "nobody") and made_of["approach"] == "winding":
            made_of["approach"] = "letters"  # nor clears anybody by such a way
        angle = rng.choice(SHAPES.get(shape, LEADS))
        toward = (landing.course + 180 + side * -angle) % 360
        place = Place(ident, centre, elevation, made_of, runways, landing, toward, american=prefix == "K")
        self._stations(place, number, made_of["controllers"], strips)
        _centres(place, made_of["centres"], number)
        ways: dict[str, Leg | None] = {}
        for runway in runways.values():
            kind = made_of["approach"]
            if kind == "none" and runway is not landing:
                kind = "vor" if number % 2 else "none"
            # On the side the arrival comes from, as seen landing this way.
            same_way = abs((runway.course - landing.course + 180) % 360 - 180) < 90
            found, way_in = _approaches(place, runway, kind, side if same_way else -side, names)
            place.approaches += found
            ways[runway.end] = way_in
        for miles, across in ((131, -5 * side), (106, 0)):
            place.route.append(Leg(names.new(), place.out(miles, across)))
            place.fixes[place.route[-1].fix] = place.route[-1].at
        place.star = _arrival(place, side, ways, names, rng)
        if place.star and number % 4 == 1:
            self.navaids.append(_begin_at_navaid(place, place.star.parts[COMMON], number))
            begins = place.star.parts[COMMON][0].fix
            place.star.name = begins + place.star.name[4:]
            place.star.names = {end: begins + name[4:] for end, name in place.star.names.items()}
        _safe_altitudes(place, made_of["sectors"], made_of["grid"], side)
        self._rows(place, number)
        return place

    def _stations(self, place: Place, number: int, kind: str, strips: list[tuple[Runway, Runway]]) -> None:
        """Its controllers, the airport the flights come from, and one beside the way in."""
        step = number * 25 % 900
        tower, approach, other = 118000 + step, 119000 + step, 124000 + step
        rows = {"tower": f"1054 {tower} {place.ident} Tower", "ground": f"1053 {121000 + step} Ground"}
        place.khz = {"tower": tower, "ground": 121000 + step, "neighbour": 125000 + step}
        if kind in ("full", "sectors", "approach only"):
            rows["approach"] = f"1055 {approach} APP" + (" (271-090)" if kind == "sectors" else "")
            place.khz["approach"] = approach
        if kind == "sectors":
            rows["other"] = f"1055 {other} APP (091-270)"
            place.khz["other approach"] = other
        if kind == "nobody":
            rows = {}
        if kind in ("approach only", "nobody"):
            for each in ("tower", "ground"):
                rows.pop(each, None)
                place.khz.pop(each, None)
            rows["unicom"] = "1051 122800 UNICOM"
            place.khz["unicom"] = 122800
        place.origin, place.neighbour = f"O{number:03d}", f"N{number:03d}"
        self._airport(place.ident, f"Field {place.ident}", place.elevation, strips, list(rows.values()))
        away = there(place.centre, place.toward, 330)
        beside = place.out(84, 14)
        for ident, at, rows_of in (
            (place.origin, away, ["1054 118900 Tower"]),
            (place.neighbour, beside, [f"1054 {126000 + step} Tower", f"1055 {place.khz['neighbour']} APP"]),
        ):
            self._airport(ident, f"Field {ident}", 100, _runways(at, 90, False, False), rows_of)

    def _aside(self, place: Place, number: int) -> Place:
        """The airport a flight may divert to: with charts of its own, and its approach controller on the frequency of
        another airport that lies nearer to where the flight turns away."""
        letters, step = "ABCDEFGHJKLMNPQRSTUV", number * 25 % 900
        ident, at = f"VQ{letters[number // 10]}{letters[number % 10]}", place.out(*ASIDE)
        elevation, kind = (100, 4900, 1500)[number % 3], ("letters", "ils", "vor", "ils and rnav")[number % 4]
        strips = _runways(at, (number * 50 + 10) % 360, False, False)
        runways = {end.end: end for strip in strips for end in strip}
        landing = max(runways.values(), key=lambda end: math.cos(math.radians(end.course - place.landing.course)))
        made_of = place.made_of | {"arrival": "none", "approach": kind, "sectors": "one", "controllers": "full"}
        other = Place(ident, at, elevation, made_of, runways, landing, (place.toward + 90) % 360, place.origin,
                      grid=place.grid, sector_points=place.sector_points)  # fmt: skip
        other.khz = {"tower": 118500 + step // 25 * 5, "approach": 127000 + step}
        for runway in runways.values():
            other.approaches += _approaches(other, runway, kind, 1, self.names)[0]
        other.sectors = [(0, _hundreds(elevation + 2300), 25)]
        rows = [f"1054 {other.khz['tower']} Tower", f"1055 {other.khz['approach']} APP"]
        # Its name is a town's, that nobody would take for a code.
        self._airport(ident, f"{TOWNS[0][number % 10]}{TOWNS[1][number // 10]}", elevation, strips, rows)
        self._airport(f"S{number:03d}", f"Field S{number:03d}", 100, _runways(place.out(88, 105), 90, False, False),
                      [f"1054 {other.khz['tower']} Tower", f"1055 {other.khz['approach']} APP"])  # fmt: skip
        self._rows(other, 100 + number)
        self.asides.append(other)
        return other

    def _airport(self, ident: str, name: str, elevation: int, pairs: list[tuple[Runway, Runway]], stations: list[str]) -> None:
        self.airports += [f"1    {elevation} 0 0 {ident} {name}", f"1302 icao_code {ident}"]
        for one, two in pairs:
            ends = " ".join(f"{e.end} {e.threshold[0]:.6f} {e.threshold[1]:.6f} 0 0 3 2 1 0" for e in (one, two))
            self.airports.append(f"100 45.00 1 1 0.25 1 3 0  {ends}")
        self.airports += [*stations, ""]

    def _rows(self, place: Place, number: int) -> None:
        """The place's charts as the sim's files have them."""
        rows: list[str] = []
        if place.star and place.star.names:
            for end, called in place.star.names.items():
                rows += [
                    "STAR:" + leg.row(f"{(index + 1) * 10:03d},5,{called},RW{place.runways[end].padded}", index == 0)
                    for index, leg in enumerate(place.star.legs(place.runways[end]))
                ]
        elif place.star:
            for part, legs in place.star.parts.items():
                name = place.runways[part].padded if part in place.runways else ""
                part_of = f"RW{name}" if name else "ALL"
                for index, leg in enumerate(legs):
                    kind = 6 if name else 5
                    rows.append("STAR:" + leg.row(f"{(index + 1) * 10:03d},{kind},{place.star.name},{part_of}", index == 0))
        for approach in place.approaches:
            for fix, legs in approach.ways_in.items():
                rows += [
                    "APPCH:" + leg.row(f"{(index + 1) * 10:03d},A,{approach.name},{fix}", index == 0)
                    for index, leg in enumerate(legs)
                ]
            down = Leg(
                f"RW{approach.runway.padded}", approach.runway.threshold, low=place.elevation + 50, high=place.elevation + 50
            )
            missed = Leg(self.names.new(), approach.runway.at(-12, 0), low=place.elevation + 4000)
            place.fixes[missed.fix] = missed.at
            down.role = "G"
            rows += [
                "APPCH:" + leg.row(f"{(index + 1) * 10:03d},{approach.kind},{approach.name}, ", index == 0)
                for index, leg in enumerate([*approach.final, down, missed])
            ]
        self.cifp[place.ident] = rows
        if place.sectors:
            round_a_navaid = place.made_of["sectors"] == "navaid"
            navaid = f"V{number:02d}"
            sectors = " ".join(f"{start:03d} {feet // 100:03d} {miles}" for start, feet, miles in place.sectors)
            about = f"3 {navaid}" if round_a_navaid else f"1 {place.ident}"
            self.msa.append(f"{about} ZZ {place.ident} M {sectors} 000 000 0")
            if round_a_navaid:
                lat, lon = place.landing.at(1, 2)
                self.navaids.append(f"3 {lat:.6f} {lon:.6f} 100 11500 130 0.0 {navaid} ENRT ZZ NAVAID {navaid} VOR/DME")

    def _load(self, folder: Path) -> None:
        """Through the app's own readers."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "apt.dat").write_text("\n".join(self.airports), encoding="utf-8")
        build_index(folder / "apt.dat", folder / "world.sqlite")
        self.db = AirportDB(folder / "world.sqlite")
        self.db.centers = CenterIndex(parse_atc([line for place in self.places for rows in place.centres for line in rows]))
        fixes = [
            f"{at[0]:.6f} {at[1]:.6f} {fix} ENRT ZZ"
            for place in [*self.places, *self.asides]
            for fix, at in place.fixes.items()
            if fix not in place.named
        ]  # and the same names again a long way off, as waypoints are named all over the world
        fixes += [f"{-at[0] / 2:.6f} {wrap_lon(at[1] + 40):.6f} {fix} ENRT ZZ"
                  for place in self.places for fix, at in list(place.fixes.items())[::3] if fix not in place.named]  # fmt: skip
        data = folder / "Custom Data"
        data.mkdir(exist_ok=True)
        (data / "earth_nav.dat").write_text("\n".join(["I", "1200 test", *self.navaids]), encoding="utf-8")
        grid: list[str] = []
        for place in self.places:
            grid += [f"{lat:+03d} {lon:+04d} {feet // 100:03d}" for (lat, lon), feet in place.grid.items()]
        navfix = NavFix(
            fixes=parse_fixes(fixes, self.navaids),
            msa=parse_msa(self.msa),
            sectors=parse_msa_sectors(self.msa),
            mora=parse_mora(grid),
        )
        read = {ident: rows for ident, rows in self.cifp.items()}
        self.shared = {
            "centers": self.db.centers, "navfix": navfix, "navaids": NavaidNames(folder),
            "procedures": lambda ident: parse_cifp(read.get(ident, [])),
        }  # fmt: skip
