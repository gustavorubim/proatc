"""A made-up world with the oddities of real scenery data, and what is true of it.

`World` writes the files the app reads (airports, centres, procedures) from a short description, and keeps the
description: who is really called what, where each runway is, which stands the taxiways reach. The tests ask that, never
the engine, whether a controller was right.

The same world can be written in several ways (`Written`): with the labels, runway names and broken rows found in real
data, or tidily; where it is, or half way round the Earth, across the date line. How it is written changes nothing for a
pilot: every flight must hear the same words.

To add an airport: a `Field` in FIELDS. To add an oddity of the data: a second way to write a row in `World.rows`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field, is_dataclass
from pathlib import Path
from typing import Any

from proatc import atis, centers, navdata
from proatc import phraseology as say
from proatc.centers import CenterIndex, parse_atc
from proatc.navdata import AirportDB, build_index
from proatc.navfix import NavFix
from proatc.procedures import Procedures, parse_cifp

METRES_PER_DEG = 111120.0
Point = tuple[float, float]


@dataclass(frozen=True)
class Written:
    """How the data files write the world."""

    messy: bool = True  # the labels, names and broken rows of real scenery; False: all of it said plainly
    shift: float = 0.0  # degrees of longitude everything is moved by


MESSY, TIDY, DATE_LINE = Written(), Written(messy=False), Written(shift=177.62)  # the line just before two centres meet


@dataclass(frozen=True)
class Radio:
    kind: str  # as the scenery lists it
    khz: int
    name: str  # as it is said
    label: str  # as real scenery writes it
    controls: bool = True  # False: an information service, or nobody
    tidy: str = ""  # the label that says it plainly, where the name alone does not
    works: tuple[int, int] | None = None  # the bearings from the airport this controller works, where two share the work

    @property
    def civil(self) -> bool:
        return 118000 <= self.khz <= 136990


@dataclass(frozen=True)
class Strip:
    """A runway along the parallel of latitude: metres from the airport's middle."""

    west: str
    east: str
    x: float
    y: float
    length: float
    surface: int = 1
    in_network: str | None = None  # how the taxi network writes it; None: the scenery left it out
    turned: bool = False  # it lies north and south: "west" is its south end, the way to the north begins there

    @property
    def name(self) -> str:
        return f"{self.west}/{self.east}"

    def off(self, x: float, y: float) -> tuple[float, float]:
        """Metres along it from its middle, and beside it."""
        return (y - self.y, x - self.x) if self.turned else (x - self.x, y - self.y)

    @property
    def ends(self) -> dict[str, tuple[float, float]]:
        """Threshold and course for each end's name: landing on "09" is from the west."""
        return {self.west: (self.x - self.length / 2, 90.0), self.east: (self.x + self.length / 2, 270.0)}


@dataclass(frozen=True)
class Stand:
    name: str
    x: float
    y: float
    kind: str = "gate"
    takes: str = "heavy|jets|turboprops|props"
    written: str = ""
    use: str = "airline"  # or cargo, general_aviation, military


@dataclass(frozen=True)
class Field:
    ident: str
    name: str  # as it is said
    written: str
    lat: float
    lon: float
    elev: int
    country: str
    strips: tuple[Strip, ...]  # the runways a flight is given
    radios: tuple[Radio, ...]
    nodes: dict[str, tuple[float, float]] = field(default_factory=dict)
    ways: tuple[tuple[str, str, str], ...] = ()  # taxiways: from, to, name; "" has none, and is written "None"
    stands: tuple[Stand, ...] = ()
    procedures: tuple[str, ...] = ()
    across: tuple[Strip, ...] = ()  # and those that are only crossed

    def at(self, x: float, y: float) -> Point:
        return self.lat + y / METRES_PER_DEG, self.lon + x / METRES_PER_DEG / math.cos(math.radians(self.lat))

    def radio(self, *kinds: str) -> Radio | None:
        """Who a pilot is sent to for the first of these: the controller, on a frequency a civil radio has."""
        for kind in kinds:
            found = [radio for radio in self.radios if radio.kind == kind and radio.civil]
            if found:
                return min(found, key=lambda radio: not radio.controls)
        return None

    def xy(self, place: Point) -> tuple[float, float]:
        """Metres east and north of the airport's middle."""
        east = navdata.wrap_lon(place[1] - self.lon) * math.cos(math.radians(self.lat))
        return east * METRES_PER_DEG, (place[0] - self.lat) * METRES_PER_DEG

    def strip(self, end: str) -> Strip:
        return next(strip for strip in (*self.strips, *self.across) if end in strip.ends)

    def on(self, place: Point) -> Strip | None:
        """The runway this place is on."""
        for strip in (*self.strips, *self.across):
            along, beside = strip.off(*self.xy(place))
            if abs(beside) < 25 and abs(along) < strip.length / 2 + 1:
                return strip
        return None

    def crossed(self, points: list[Point]) -> list[Strip]:
        """The runways a way over the ground goes across, in order: from one side of them to the other."""
        found: list[Strip] = []
        way = [self.xy(point) for point in points]
        for one, other in zip(way, way[1:], strict=False):
            for strip in (*self.strips, *self.across):
                (along, beside), (then, there) = strip.off(*one), strip.off(*other)
                if beside * there < -1 or abs(there) < 0.5 < abs(beside):
                    at = along + (then - along) * beside / (beside - there)
                    if abs(at) <= strip.length / 2 and strip not in found:
                        found.append(strip)
        return found

    def goes_across(self, strip: Strip, points: list[Point]) -> bool:
        """Whether a way that ends on this runway goes from one side of it to the other first."""
        way = [strip.off(*self.xy(point)) for point in points[:-1]]
        sides = [(along, beside) for along, beside in way if abs(beside) > 25]
        return any(
            one[1] * other[1] < 0 and abs(one[0] + other[0]) < strip.length for one, other in zip(sides, sides[1:], strict=False)
        )

    def led_from(self, stand: Stand) -> set[str]:
        """The nodes one can taxi to from this stand."""
        return self._joined({name for name, at in self.nodes.items() if math.dist(at, (stand.x, stand.y)) < 250})

    def _joined(self, near: set[str]) -> set[str]:
        while more := {end for a, b, _ in self.ways for end in (a, b) if a in near or b in near} - near:
            near |= more
        return near

    def comes_to_the_start(self, place: Point, end: str) -> bool:
        """Whether one can taxi from here to where this runway begins without going along a runway: over one is not along
        it, also where the taxiway on the other side leaves it up to a hundred metres further on."""
        strip, near = self.strip(end), min(math.dist(at, self.xy(place)) for at in self.nodes.values())
        reached = {name for name, at in self.nodes.items() if math.dist(at, self.xy(place)) < near + 5}
        while True:
            before = len(reached)
            self._joined(reached)
            for node in list(reached):
                over = self.on(self.at(*self.nodes[node]))
                reached |= {
                    name for name, at in self.nodes.items()
                    if over and math.dist(at, self.nodes[node]) <= 100 and self.on(self.at(*at)) is over
                }  # fmt: skip
            if len(reached) == before:
                break
        start = -strip.length / 2 if end == strip.west else strip.length / 2
        return any(
            abs(beside) < 1 and abs(along - start) < 60 for along, beside in (strip.off(*self.nodes[name]) for name in reached)
        )

    def at_the_runway(self, stand: Stand) -> bool:
        """Whether the stand is so near a runway that one holds short of it there."""
        offs = [(strip, strip.off(stand.x, stand.y)) for strip in self.strips]
        return any(abs(beside) < 135 and abs(along) < strip.length / 2 + 90 for strip, (along, beside) in offs)

    def served(self, stand: Stand) -> bool:
        """Whether a taxiway comes near the stand and leads on to a runway of the taxi network."""
        return any(self.nodes[name][1] == strip.y for name in self.led_from(stand) for strip in self.strips)

    @property
    def departures(self) -> dict[str, str]:
        """Each departure's runway, as the airport names it."""
        known = [row.split(",") for row in self.procedures if row.startswith("SID")]
        ends = {end.zfill(2 + (not end[-1].isdigit())): end for strip in self.strips for end in strip.ends}
        return {row[2]: ends[row[3][2:]] for row in known if row[3].startswith("RW")}

    @property
    def approaches(self) -> set[tuple[str, str]]:
        """Each approach it publishes, as it is said, and the runway end it leads to."""
        said = {"I": "I L S", "D": "V O R D M E", "R": "R NAV", "L": "localiser"}
        ends = {end.zfill(2 + (not end[-1].isdigit())): end for strip in self.strips for end in strip.ends}
        named = {row.split(",")[2] for row in self.procedures if row.startswith("APPCH")}
        return {(said[name[0]], ends[re.sub("[A-Z]$", "", name[1:]) if name[1:] not in ends else name[1:]]) for name in named}

    def led_to(self, place: Point, names: list[str]) -> set[str]:
        """The nodes one can be at after taxiing by these taxiways, as they are said, in this order, from here. A taxiway
        with no name is not said, and a runway is gone across, not along."""
        spoken = {(a, b): say.taxiway(name) if name else None for a, b, name in self.ways}
        near = min(math.dist(at, self.xy(place)) for at in self.nodes.values())
        reached = {(name, 0) for name, at in self.nodes.items() if math.dist(at, self.xy(place)) < max(near * 2.5, near + 450)}
        if on := self.on(place):  # along the runway it is on to where a taxiway leaves it
            reached |= {(name, 0) for name, at in self.nodes.items() if self.on(self.at(*at)) is on}
        while True:
            more = set()
            for (a, b), name in spoken.items():
                for one, other in ((a, b), (b, a)):
                    for node, said in list(reached):
                        if node != one:
                            continue
                        if name is None or said and names[said - 1] == name:
                            more.add((other, said))
                        if said < len(names) and names[said] == name:
                            more.add((other, said + 1))
            for node, said in reached:  # over a runway, to a taxiway that leaves it a little further along
                strip = self.on(self.at(*self.nodes[node]))
                more |= {
                    (name, said) for name, at in self.nodes.items()
                    if strip and math.dist(at, self.nodes[node]) <= 100 and self.on(self.at(*at)) is strip
                }  # fmt: skip
            if more <= reached:
                return {node for node, said in reached if said == len(names)}
            reached |= more

    @property
    def way_out(self) -> list[str]:
        """The waypoint its departures lead to, as a flight plan files it."""
        return [row.split(",")[4] for row in self.procedures if row.startswith("SID")][-1:]

    @property
    def controlled(self) -> bool:
        tower = self.radio("tower")
        return tower is not None and tower.controls


def leg(kind: str, number: int, part: str, name: str, runway: str, fix: str, altitude: str = "", how: str = "TF") -> str:
    """One row of a procedure, as the sim's CIFP files write it."""
    return (f"{kind}:{number:03d},{part},{name},{runway},{fix},EG,E,A,E   , ,   ,{how}, , , , , ,      ,    ,    ,    ,    , ,"
            f"{altitude:<5},     ,     , ,   ,    ,   , , , , , ,0,D,S;")  # fmt: skip


def departures(fix: str, *known: tuple[str, str, int], by: str = "") -> tuple[str, ...]:
    """A departure to this waypoint for each (name, runway, first level), `by` another: every runway has its own."""
    if not by:
        return tuple(leg("SID", 10, "2", name, f"RW{runway}", fix, f"{feet:05d}") for name, runway, feet in known)
    first = [leg("SID", 10, "2", name, f"RW{runway}", by, f"{feet:05d}") for name, runway, feet in known]
    return (
        *first,
        *(row for name, _, _ in known for row in (leg("SID", 10, "5", name, "ALL", by), leg("SID", 20, "5", name, "ALL", fix))),
    )


def arrivals(name: str, *way: tuple[str, str]) -> tuple[str, ...]:
    """An arrival to every runway, along these waypoints, each with the level it is crossed at (or none)."""
    return tuple(leg("STAR", 10 * number, "5", name, "ALL", fix, level, "TF" if number > 1 else "IF")
                 for number, (fix, level) in enumerate(way, 1))  # fmt: skip


def approaches(fix: str, west: str, east: str) -> tuple[str, ...]:
    """An I L S from the east with a fix it begins at, and a V O R approach from the west."""
    return (
        leg("APPCH", 10, "A", f"I{east}", fix, fix, "04000", "IF"),
        leg("APPCH", 20, "A", f"I{east}", fix, f"CF{east}", "02500", "CF"),
        leg("APPCH", 10, "I", f"I{east}", " ", f"CF{east}", "02500", "IF"),
        leg("APPCH", 20, "I", f"I{east}", " ", f"RW{east}", "00350", "CF"),
        leg("APPCH", 10, "D", f"D{west}", " ", f"RW{west}", "00350", "CF"),
    )


WESTMOOR = Field(
    "EGWM", "Westmoor", "Westmoor Regl", 51.0, 0.0, 200, "United Kingdom",
    strips=(
        Strip("09L", "27R", 0, 1200, 3000, in_network="09L/27R"), Strip("09C", "27C", 0, 0, 2700, in_network="09C/27C"),
        Strip("09R", "27L", 0, -600, 1900, in_network="09R/27L"), Strip("08", "26", 1900, -900, 700, surface=3),
    ),
    radios=(
        Radio("atis", 127025, "Westmoor Information", "ATIS"),
        Radio("delivery", 121900, "Westmoor Delivery", "WESTMOOR CLNC DEL"),
        Radio("ground", 121700, "Westmoor Ground", "GND"),
        Radio("tower", 257800, "Westmoor Tower", "WESTMOOR TWR"), Radio("tower", 118100, "Westmoor Tower", "WESTMOOR  TWR"),
        Radio("approach", 124300, "Westmoor Approach", "APP DEP"), Radio("departure", 125500, "Westmoor Departure", "WESTMOOR DEP"),
    ),
    nodes={
        "l_w": (-1500, 1200), "l_e": (1500, 1200), "d_w": (-1500, 1000), "d_m": (0, 1000), "d_e": (1500, 1000),
        "c_w": (-1350, 0), "c_m": (0, 0), "c_e": (1350, 0), "b_w": (-1350, -200), "b_m": (0, -200), "b_e": (1350, -200),
        "r_w": (-950, -600), "r_m": (0, -600), "r_e": (950, -600), "a_w": (-950, -800), "a_m": (0, -800), "a_e": (950, -800),
        "apron": (0, -950),
    },
    ways=(
        ("d_w", "d_m", "D"), ("d_m", "d_e", "D"), ("l_w", "d_w", "D1"), ("l_e", "d_e", "D3"), ("d_m", "c_m", "E"),
        ("c_m", "b_m", "E"), ("c_w", "b_w", "B1"), ("c_e", "b_e", "B3"), ("b_w", "b_m", "B"), ("b_m", "b_e", "B"),
        ("b_m", "r_m", "C"), ("r_m", "a_m", "C"), ("a_w", "a_m", "A"), ("a_m", "a_e", "A"), ("r_w", "a_w", "A1"),
        ("r_e", "a_e", "A3"), ("a_m", "apron", ""),
    ),
    stands=(Stand("1", 40, -960), Stand("2", -65, -960), Stand("Cargo West", 80, -970, written="Cargo  West", use="cargo"),
            Stand("61", 20, -975, takes="props|turboprops"), Stand("62", -20, -975, kind="tie_down", takes="jets|props", use="general_aviation")),
    procedures=departures("ALFAX", ("ALFA1L", "09L", 4000), ("ALFA1C", "09C", 5000), ("ALFA1R", "09R", 6000),
                          ("BRVO2L", "27R", 4000), ("BRVO2C", "27C", 6000), ("BRVO2R", "27L", 5000), by="BENDX"),
)  # fmt: skip
EASTBROOK = Field(
    "EDEB", "Eastbrook", "Eastbrook Intl", 51.2, 4.0, 300, "Germany",
    # A short runway the scenery's taxi network does not know lies across the way to the main one, and the main one is
    # reached in its middle and at its east end only.
    strips=(Strip("9", "27", 0, 0, 2600, in_network="09/27"), Strip("8", "26", 100, -500, 1000)),
    radios=(
        Radio("tower", 122500, "Eastbrook Information", "EASTBROOK INFO", controls=False),
        Radio("tower", 119100, "Eastbrook Tower", "EDEB TWR"), Radio("ground", 121800, "Eastbrook Ground", "EASTBROOK GND"),
        Radio("departure", 119100, "Eastbrook Departure", "EASTBROOK DEP"),
        Radio("approach", 126400, "Eastbrook Approach", "EASTBROOK  APP (090-269)", tidy="Eastbrook Approach (090-269)", works=(90, 269)),
        Radio("approach", 134100, "Eastbrook Approach", "EASTBROOK APP (270-089)", tidy="Eastbrook Approach (270-089)", works=(270, 89)),
    ),
    nodes={
        "r_w": (-1300, 0), "r_m": (100, 0), "r_e": (1300, 0), "a_m": (100, -200), "a_e": (1300, -200), "south": (100, -800),
        "apron": (100, -950), "island_a": (-300, -250), "island_b": (-500, -250),
    },
    ways=(("r_m", "a_m", "B"), ("r_e", "a_e", "A2"), ("a_m", "a_e", "A"), ("a_m", "south", "C"), ("south", "apron", "C"),
          ("island_a", "island_b", "Z")),
    stands=(Stand("Ga Ramp", 140, -960, "tie_down", "props|turboprops|jets", "Ga  Ramp", use="general_aviation"), Stand("7", 60, -960), Stand("99", -400, -270)),
    procedures=(*departures("DELTX", ("DELT1A", "09", 5000), ("ECHO2B", "27", 7000)), *approaches("EASTX", "09", "27"),
                *arrivals("ALFA3E", ("ALFAX", ""), ("DELTX", "FL110"), ("EASTX", "06000"))),
)  # fmt: skip
CROSSFIELD = Field(
    "EDCC", "Crossfield", "Crossfield Muni", 51.33, 4.02, 250, "Germany",
    strips=(Strip("09", "27", 0, 0, 1500, in_network="09/27"),),
    radios=(
        Radio("tower", 119100, "Crossfield Tower", "CROSSFIELD TWR"), Radio("ground", 121800, "Crossfield Ground", "GND"),
        Radio("approach", 126400, "Crossfield Approach", "CROSSFIELD APP"),
    ),
    nodes={"r_w": (-750, 0), "r_e": (750, 0), "a_w": (-750, -150), "a_m": (0, -150), "a_e": (750, -150), "apron": (0, -260)},
    ways=(("r_w", "a_w", "A1"), ("r_e", "a_e", "A2"), ("a_w", "a_m", "A"), ("a_m", "a_e", "A"), ("a_m", "apron", "B")),
    stands=(Stand("4", 30, -270), Stand("5", -55, -270)),
    procedures=approaches("EASTX", "09", "27")[:4],  # none to runway 09
)  # fmt: skip
LONGACRE = Field(
    "XK003M", "Longacre", "Longacre Fld", 52.6, 1.8, 400, "Germany",
    strips=(Strip("09", "27", 0, 0, 2000, in_network="09/27"), Strip("08", "26", 0, 120, 1900, surface=3)),
    radios=(Radio("tower", 120300, "Longacre Tower", "LONGACRE TWR DEP"),),
    nodes={"r_w": (-1000, 0), "r_e": (1000, 0), "a_w": (-1000, -200), "a_m": (0, -200), "a_e": (1000, -200), "apron": (0, -300)},
    ways=(("r_w", "a_w", "A1"), ("r_e", "a_e", "A2"), ("a_w", "a_m", "A"), ("a_m", "a_e", "A"), ("a_m", "apron", "")),
    stands=(Stand("12", 30, -310), Stand("14", -55, -310)),
    procedures=arrivals("ALFA1X", ("ALFAX", ""), ("LONGX", "05000")),
)  # fmt: skip
MILLPOND = Field(
    "26N", "Millpond", "Millpond Muni", 47.3, 4.4, 700, "USA United States",
    # The way to the main runway goes over a short one, which the taxi network writes in its own way too.
    strips=(Strip("9", "27", 0, 0, 2100, in_network="09/27"), Strip("8", "26", 0, -400, 800, in_network="08/26")),
    radios=(
        # A second approach frequency, which the scenery calls the tower as well. No ground.
        Radio("tower", 118300, "Millpond Tower", "26N TWR"),
        Radio("approach", 132100, "Southsea Center", "SOUTHSEA CNTR APP", tidy="Southsea Center App"),
        Radio("approach", 127300, "Millpond Tower", "MILLPOND TWR"),
    ),
    nodes={
        "r_w": (-1050, 0), "r_e": (1050, 0), "a_w": (-1050, -200), "a_m": (0, -200), "a_e": (1050, -200), "s_w": (-400, -400),
        "s_m": (0, -400), "s_e": (400, -400), "south": (0, -560), "apron": (0, -640),
    },
    ways=(("r_w", "a_w", "A1"), ("r_e", "a_e", "A2"), ("a_w", "a_m", "A"), ("a_m", "a_e", "A"), ("a_m", "s_m", "B"),
          ("s_m", "south", "B"), ("south", "apron", "")),
    stands=(Stand("21", 30, -650), Stand("22", -55, -650)),
    procedures=arrivals("ALFA4M", ("ALFAX", ""), ("MIDDL", "FL120")),  # it begins where the departures from Westmoor end
)  # fmt: skip
FARPOINT = Field(
    "KFAR", "Farpoint", "Farpoint International", 47.0, 1.0, 100, "USA United States",
    # The longest runway has no taxiway to it.
    strips=(Strip("9", "27", 0, 0, 2600, in_network="09/27"), Strip("10", "28", 0, 1500, 2700)),
    # The way to the stands passes just beyond its end, and does not cross it.
    across=(Strip("12", "30", -445, -270, 710, surface=3),),
    radios=(
        Radio("delivery", 118900, "Farpoint Delivery", "CLNC DEL"), Radio("ground", 121750, "Farpoint Ground", "FAR GND"),
        Radio("tower", 118600, "Farpoint Tower", "FARPOINT TOWER"),
        Radio("approach", 119800, "Farpoint Approach", "FARPOINT APP"), Radio("departure", 119800, "Farpoint Departure", "DEP"),
    ),
    nodes={"r_w": (-1300, 0), "r_e": (1300, 0), "a_w": (-1300, -200), "a_m": (0, -200), "a_e": (1300, -200), "apron": (0, -345)},
    ways=(("r_w", "a_w", "A1"), ("r_e", "a_e", "A2"), ("a_w", "a_m", "A"), ("a_m", "a_e", "A"), ("a_m", "apron", "B")),
    stands=(Stand("A4", 30, -355), Stand("A5", -55, -355)),
    procedures=(
        *departures("FOXTX", ("FOXT1", "09", 5000), ("GOLF2", "27", 4000)),
        *arrivals("MIDD3", ("MIDDL", ""), ("NORTX", "14000"), ("CLOSX", "07000")),
    ),
)  # fmt: skip
AUFIELD = Field(
    "EDAF", "Aufield", "Aufield", 52.4, 4.6, 150, "Germany", strips=(Strip("09", "27", 0, 0, 1200),),
    radios=(Radio("tower", 122850, "Aufield Information", "AFIS", controls=False),),
)  # fmt: skip
LONELY = Field(
    "KLON", "Lonely", "Lonely [Private]", 46.4, 2.42, 900, "USA United States", strips=(Strip("9", "27", 0, 0, 1100),),
    radios=(Radio("unicom", 122800, "Lonely Traffic", "UNICOM", controls=False),),
)  # fmt: skip
CROSSWICK = Field(
    "EDCW", "Crosswick", "Crosswick Arpt", 54.2, 6.8, 80, "Germany",
    # The way to the main runway goes over the place where two others meet.
    strips=(Strip("09", "27", 0, 0, 2400, in_network="09/27"), Strip("08", "26", 0, -700, 1200, in_network="08/26")),
    across=(Strip("18", "36", 0, -700, 900, in_network="18/36", turned=True),),
    radios=(Radio("tower", 124850, "Crosswick Tower", "CROSSWICK TWR"), Radio("ground", 121650, "Crosswick Ground", "CROSSWICK GND")),
    nodes={"r_w": (-1200, 0), "r_e": (1200, 0), "a_w": (-1200, -200), "a_e": (1200, -200), "a_m": (-300, -200), "meet": (0, -700),
           "south": (300, -1000), "s_w": (-600, -700), "s_e": (600, -700), "x_s": (0, -1150), "x_n": (0, -250)},
    ways=(("r_w", "a_w", "A1"), ("r_e", "a_e", "A2"), ("a_w", "a_m", "A"), ("a_m", "a_e", "A"), ("a_m", "meet", "C"), ("meet", "south", "C")),
    stands=(Stand("31", 320, -1010), Stand("32", 270, -1030)),
)  # fmt: skip
NARROWS = Field(
    "EDNS", "Narrows", "Narrows Fld", 53.6, 8.2, 60, "Germany",
    # So little room that the only stand is where one holds short of the runway: parked and ready are one place.
    strips=(Strip("09", "27", 0, 0, 1300, in_network="09/27"),),
    radios=(Radio("tower", 119650, "Narrows Tower", "NARROWS TWR"), Radio("ground", 121925, "Narrows Ground", "NARROWS GND")),
    nodes={"r_w": (-650, 0), "r_e": (650, 0), "a_w": (-650, -110), "a_e": (650, -110)},
    ways=(("r_w", "a_w", "A"), ("r_e", "a_e", "A"), ("a_w", "a_e", "A")),
    stands=(Stand("1", -640, -110),),
)  # fmt: skip
BAREHAM = Field(
    "EDBH", "Bareham", "Bareham Fld", 50.6, 7.4, 420, "Germany",
    # A tower and no taxiways in the scenery; the stand is between the runway and a grass one, half way along them.
    strips=(Strip("09", "27", 0, 60, 1200), Strip("08", "26", 0, -60, 700, surface=3)),
    radios=(Radio("tower", 118750, "Bareham Tower", "BAREHAM TWR"),),
    stands=(Stand("1", 0, 0),),
)  # fmt: skip
FJORDFIELD = Field(
    "ENFJ", "Fjordfield", "Fjordfield Arpt", 54.3, 3.2, 50, "Norway",
    # The stands are on the far side of the runway from its taxiway, and the way over goes onto the runway a little
    # further along than it leaves it (Trondheim's).
    strips=(Strip("09", "27", 0, 0, 2800, in_network="09/27"),),
    radios=(Radio("tower", 119400, "Fjordfield Tower", "FJORDFIELD TWR"), Radio("ground", 121825, "Fjordfield Ground", "FJORDFIELD GND")),
    nodes={"r_w": (-1400, 0), "r_a": (0, 0), "r_b": (21, 0), "r_e": (1400, 0), "a_w": (-1400, 180), "a_m": (0, 180),
           "a_e": (1400, 180), "b": (21, -150), "apron": (21, -290)},
    ways=(("r_w", "a_w", "A1"), ("r_e", "a_e", "A8"), ("a_w", "a_m", "Y"), ("a_m", "a_e", "Y"), ("a_m", "r_a", "A5"),
          ("r_b", "b", "B1"), ("b", "apron", "B1")),
    stands=(Stand("M4", 40, -300), Stand("M5", -50, -300)),
)  # fmt: skip
FIELDS = (WESTMOOR, EASTBROOK, CROSSFIELD, LONGACRE, MILLPOND, FARPOINT, AUFIELD, LONELY, CROSSWICK, NARROWS, BAREHAM, FJORDFIELD)
BY_IDENT = {known.ident: known for known in FIELDS}


@dataclass(frozen=True)
class Area:
    """A centre's airspace: a rectangle."""

    name: str  # as it is said
    khz: tuple[int, ...]
    facility: str
    south: float
    north: float
    west: float
    east: float

    def holds(self, lat: float, lon: float, more: float = 0.0) -> bool:
        return self.south - more <= lat <= self.north + more and self.west - more <= lon <= self.east + more


AREAS = (
    Area("Westland Control", (127500,), "EGWW", 48.6, 55.0, -4.0, 2.4),
    Area("Eastland Control", (128605, 129210), "EDEE", 48.6, 55.0, 2.4, 9.0),  # 8.33 kHz channels: known by CHAN rows alone
    # Two on one frequency, side by side.
    Area("Southsea Center", (133200,), "KZSS", 44.0, 48.6, -4.0, 2.6),
    Area("Midsea Center", (133200, 134700), "KZMS", 44.0, 48.6, 2.6, 9.0),
)
FIXES = {
    "BENDX": (50.95, 0.6),
    "ALFAX": (50.9, 1.2),
    "DELTX": (50.9, 3.2),
    "FOXTX": (47.4, 1.7),
    "EASTX": (51.2, 4.42),
    "LONGX": (52.4, 1.6),
    "NORTX": (48.4, 2.1),
    "CLOSX": (47.9, 2.05),
    "MIDDL": (49.5, 2.2),
}


def way_between(origin: str, destination: str) -> list[str]:
    """The waypoints a flight plan files: where the departure leads, and one more on the way."""
    one, other = BY_IDENT[origin], BY_IDENT[destination]
    middle = ["MIDDL"] if (one.lat - 49.5) * (other.lat - 49.5) < 0 else other.way_out
    return list(dict.fromkeys([*one.way_out, *middle]))


BETWEEN = ("1", "1    x y z", "1    12 0 0", "50 12345", "100 45.00 1 1", "1302 icao_code")  # rows that belong to no airport
RUBBISH = ("100 45.00 1 1", "100 45.00 1 1 0.25 1 3 0  09 north west 0 0 3 2 1 0 27 51.0 0.0 0 0 3 2 1 0",
           "1054", "1054 abc Tower", "1054 1181OO Tower", "1302", "1302 datum_lat", "1201 a b both 1 x", "1202 1", "1300 91.0 500.0 x y z",
           "50 999999999999 nobody", "100 45 one two 0.25 1 3 0 09 51.0 0.1 0 0 3 2 1 0 27 51.0 0.2 0 0 3 2 1 0")  # fmt: skip


# What the default scenery has where an add-on has been installed over it: the airport as it was, all of it out of date.
REPLACED = {
    "EGWM": ("1    50 0 0 EGWM Westmoor Old", "1302 country United Kingdom", "100 30.00 1 1 0.25 1 3 0 05 50.990 -0.010 0 0 3 2 1 0 23 51.010 0.010 0 0 3 2 1 0",
             "1054 119999 WESTMOOR OLD TWR", "1201 50.990 -0.010 both 0 a", "1201 51.010 0.010 both 1 b", "1202 0 1 twoway taxiway_E Q",
             "1300 51.000 0.000 0.0 gate jets Old 9", "1301 E airline"),
    "KFAR": ("1    900 0 0 KFAR Farpoint Old", "1302 country USA United States", "100 30.00 1 1 0.25 1 3 0 18 47.010 1.000 0 0 3 2 1 0 36 46.990 1.000 0 0 3 2 1 0",
             "1054 119997 FARPOINT OLD TWR"),
}  # fmt: skip
# Nowhere to go to: an airport that is closed, with the longest runway there is, one for helicopters and one on water.
NOWHERE = (
    "1    100 0 0 XCLO [X] Oldmoor", "100 45.00 1 1 0.25 1 3 0 09 50.60 1.60 0 0 3 2 1 0 27 50.60 1.67 0 0 3 2 1 0",
    "17   100 0 0 XHEL [H] Westmoor Hospital", "102 H1 51.01 0.02 0 20 20 1 0 0 0", "1054 118100 HOSPITAL",
    "16   0 0 0 XSEA [S] Eastbrook Bay", "101 49 1 08 51.21 4.00 26 51.21 4.05", "1054 119100 BAY TWR",
)  # fmt: skip


class World:
    """The world written one way, and read as the app reads it."""

    def __init__(self, folder: Path, written: Written = MESSY) -> None:
        self.written = written
        folder.mkdir(parents=True, exist_ok=True)
        added = tuple(known for known in FIELDS if written.messy and known.ident in REPLACED)
        default = [
            "A",
            "1200 made up",
            "",
            *(NOWHERE if written.messy else ()),
            *(row for each in REPLACED.values() for row in each if added),
        ]
        default_file, pack = folder / navdata.APT_RELATIVE, "Custom Scenery/{}/Earth nav data/apt.dat"
        files = {folder / pack.format("Added"): self.rows(added), folder / pack.format("Switched off"): [*REPLACED["KFAR"], *REPLACED["EGWM"]],
                 default_file: default + self.rows(tuple(known for known in FIELDS if known not in added))[3:]}  # fmt: skip
        for file, rows in files.items():
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("\n".join(rows), encoding="utf-8")
        packs = ["I", "1000 Version", "SCENERY", "", "SCENERY_PACK_DISABLED Custom Scenery/Switched off/", "SCENERY_PACK Custom Scenery/Gone/",
                 "SCENERY_PACK Custom Scenery/Added/", "SCENERY_PACK *GLOBAL_AIRPORTS*"]  # fmt: skip
        if written.messy:
            (folder / navdata.SCENERY_LIST).write_text("\n".join(packs), encoding="utf-8")
        build_index(navdata.scenery_sources(default_file), folder / "world.sqlite")
        self.db = AirportDB(folder / "world.sqlite")
        self.centers = self.db.centers = CenterIndex(parse_atc(self.atc()))
        self.fields = {each.ident: each for each in FIELDS}
        self.navfix = NavFix(fixes={name: [self.moved(place)] for name, place in FIXES.items()})

    def moved(self, place: Point) -> Point:
        """A place of the description, where this world has it."""
        return place[0], navdata.wrap_lon(round(place[1] + self.written.shift, 7))

    def back(self, place: Point) -> Point:
        """A place in this world, where the description has it."""
        return place[0], navdata.wrap_lon(place[1] - self.written.shift)

    @property
    def shared(self) -> dict[str, Any]:
        """What an Engine takes besides the index."""
        return {"centers": self.centers, "navfix": self.navfix, "procedures": self.procedures}

    def procedures(self, ident: str) -> Procedures:
        """A new copy each time: an engine names their runways as the airport does."""
        known = self.fields.get(ident)
        return parse_cifp(list(known.procedures if known else ()))

    def _place(self, known: Field, x: float, y: float) -> str:
        lat, lon = self.moved(known.at(x, y))
        return f"{lat:.7f} {lon:.7f}"

    def rows(self, fields: tuple[Field, ...]) -> list[str]:
        messy = self.written.messy
        out = ["A", "1200 made up", ""]
        for number, known in enumerate(fields):
            if messy:
                out += BETWEEN[number % 3 :: 3]
            out += [f"1    {known.elev} 0 0 {known.ident} {known.written if messy else known.name}",
                    f"1302 country {known.country}"]  # fmt: skip
            for strip in (*known.strips, *known.across):
                half = strip.length / 2
                at = (
                    {strip.west: (strip.x, strip.y - half), strip.east: (strip.x, strip.y + half)}
                    if strip.turned
                    else {strip.west: (strip.x - half, strip.y), strip.east: (strip.x + half, strip.y)}
                )
                ends = [f"{end} {self._place(known, *place)} 0 0 3 2 1 0" for end, place in at.items()]
                out.append(f"100 45.00 {strip.surface} 1 0.25 1 3 0 {ends[0]} {ends[1]}")
            out += self._radios(known)
            if messy:
                out += RUBBISH
            out += self._ground(known)
            out.append("")
        return out

    def _radios(self, known: Field) -> list[str]:
        codes = {kind: code for code, kind in navdata.FREQ_KINDS.items() if len(code) == 4}
        if self.written.messy:
            return [f"{codes[radio.kind]} {radio.khz} {radio.label}" for radio in known.radios]
        tidy = sorted((radio for radio in known.radios if radio.civil), key=lambda radio: not radio.controls)
        return [f"{codes[radio.kind]} {radio.khz} {radio.tidy or radio.name}" for radio in tidy]

    def _ground(self, known: Field) -> list[str]:
        numbers = {name: index for index, name in enumerate(known.nodes)}
        out = [f"1201 {self._place(known, *at)} both {numbers[name]} {name}" for name, at in known.nodes.items()]
        for a, b, name in known.ways:
            out.append(
                f"1202 {numbers[a]} {numbers[b]} twoway taxiway_E {name or ('None' if self.written.messy else '')}".rstrip()
            )
        for strip in (*known.strips, *known.across):
            if strip.in_network is None:
                continue
            offs = {name: strip.off(*at) for name, at in known.nodes.items()}
            on = sorted((along, name) for name, (along, beside) in offs.items() if beside == 0 and abs(along) <= strip.length / 2)
            written = strip.in_network if self.written.messy else strip.name
            out += [f"1202 {numbers[a]} {numbers[b]} twoway runway {written}" for (_, a), (_, b) in zip(on, on[1:], strict=False)]
        for stand in known.stands:
            name = (stand.written or stand.name) if self.written.messy else stand.name
            out += [f"1300 {self._place(known, stand.x, stand.y)} 0.0 {stand.kind} {stand.takes} {name}", f"1301 E {stand.use}"]
        return out

    def atc(self) -> list[str]:
        out: list[str] = []
        for area in AREAS:
            place, role = area.name.rsplit(" ", 1)
            levels = [(place.upper(), 0, 60000)]
            if self.written.messy and role == "Center":
                # The sim's data gives the lower airspace of a radar centre to an oceanic one, of the same facility.
                levels = [(place.upper(), 18000, 60000), (f"{place.upper()} OCEANIC", 0, 18000)]
            for name, floor, ceiling in levels:
                out += ["CONTROLLER", f"NAME {name}", f"FACILITY_ID {area.facility}", "ROLE ctr"]
                out += [f"CHAN {khz}" if khz % 10 else f"FREQ {khz // 10}" for khz in area.khz]
                out += ["FREQ none", "CHAN"] if self.written.messy else []
                out.append(f"AIRSPACE_POLYGON_BEGIN {floor} {ceiling}")
                corners = [(area.south, area.west), (area.south, area.east), (area.north, area.east), (area.north, area.west)]
                out += [f"POINT {lat:.6f} {lon:.6f}" for lat, lon in map(self.moved, corners)]
                out += ["AIRSPACE_POLYGON_END", "CONTROLLER_END", ""]
        return out


def made(folder: Path) -> dict[str, World]:
    """The same world, written in each of the ways."""
    return {name: World(folder / name, written) for name, written in {"messy": MESSY, "tidy": TIDY, "moved": DATE_LINE}.items()}


# ---- a flight put aside ------------------------------------------------------------------------------------------------

# What the app keeps outside the engine. A new memory of this kind has to be here, or asking "what if" changes the
# flight: test_asking_leaves_no_trace then fails.
MEMORIES: tuple[tuple[Any, str], ...] = (
    (navdata, "TALKING_TO"), (navdata, "_HELD"), (navdata, "_PREFERRED"), (centers, "_HELD"), (atis, "_CLOSED"), (atis, "_REAL"),
    (atis, "_SEEN"), (atis, "_PLANNED_DEPARTURE"), (atis, "_PLANNED_ARRIVAL"),
)  # fmt: skip
# What a call can change in place, by the module that defines it: copied. The rest (procedures, plans) is shared.
CHANGED_IN = ("proatc.engine", "proatc.vectors", "proatc.holding", "proatc.questions", "proatc.taxi", "proatc.unheard", "proatc.fitting",
              "proatc.restrictions", "proatc.ifr")  # fmt: skip


PLAIN = {str, int, float, bool, tuple, type(None)}  # never changed in place: most of what is met


def copied(value: Any, seen: dict[int, Any]) -> Any:
    if type(value) in PLAIN:
        return value
    if id(value) in seen:
        return seen[id(value)]
    if isinstance(value, dict):
        out = type(value)() if type(value) is dict else copy(value)
        seen[id(value)] = out
        out.update((key, copied(each, seen)) for key, each in value.items())
        return out
    if isinstance(value, list):
        out = seen[id(value)] = copy(value)
        out[:] = [copied(each, seen) for each in value]
        return out
    if isinstance(value, set):
        return copy(value)
    if (is_dataclass(value) or type(value).__name__ in ("Fit", "Unheard")) and type(value).__module__ in CHANGED_IN:
        out = seen[id(value)] = copy(value)
        for name, each in vars(value).items():
            object.__setattr__(out, name, copied(each, seen))
        return out
    return value


@contextmanager
def aside(engine: Any) -> Iterator[None]:
    """What if? Whatever is asked of the engine inside is forgotten after it."""
    kept = dict(vars(engine))
    random_state = engine._rng.getstate()
    memories = [(module, name, copy(getattr(module, name))) for module, name in MEMORIES]
    seen: dict[int, Any] = {}
    for name in ("flight", "fit", "_unheard", "_traffic_seen", "last_raw", "_closed"):
        setattr(engine, name, copied(kept[name], seen))
    try:
        yield
    finally:
        vars(engine).clear()
        vars(engine).update(kept)
        engine._rng.setstate(random_state)
        for module, name, value in memories:
            now = getattr(module, name)
            if isinstance(now, dict):
                now.clear()
                now.update(value)
            else:
                setattr(module, name, value)


def heard_on(khz: int, place: Point, feet: float) -> dict[str, tuple[Field | Area, bool]]:
    """Everybody a radio on this frequency can be heard by here: name, whose they are, and whether they control."""
    found: dict[str, tuple[Field | Area, bool]] = {}
    for known in FIELDS:
        miles = navdata.distance_nm(*place, known.lat, known.lon)
        for radio in known.radios:
            if radio.khz == khz and miles <= navdata.RANGE_NM.get(radio.kind, 60) + 3:
                found[radio.name] = (known, radio.controls)
    for area in AREAS:
        if khz in area.khz and area.holds(*place, 2 * centers.BEYOND_BOUNDARY_DEG):
            found[area.name] = (area, True)
    return found
