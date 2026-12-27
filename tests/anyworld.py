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
from collections.abc import Iterator
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass, field, is_dataclass
from pathlib import Path
from typing import Any

from proatc import atis, centers, navdata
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


MESSY, TIDY, DATE_LINE = Written(), Written(messy=False), Written(shift=177.5)


@dataclass(frozen=True)
class Radio:
    kind: str  # as the scenery lists it
    khz: int
    name: str  # as it is said
    label: str  # as real scenery writes it
    controls: bool = True  # False: an information service, or nobody
    tidy: str = ""  # the label that says it plainly, where the name alone does not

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

    @property
    def name(self) -> str:
        return f"{self.west}/{self.east}"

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


@dataclass(frozen=True)
class Field:
    ident: str
    name: str  # as it is said
    written: str
    lat: float
    lon: float
    elev: int
    country: str
    strips: tuple[Strip, ...]
    radios: tuple[Radio, ...]
    nodes: dict[str, tuple[float, float]] = field(default_factory=dict)
    ways: tuple[tuple[str, str, str], ...] = ()  # taxiways: from, to, name; "" has none, and is written "None"
    stands: tuple[Stand, ...] = ()
    procedures: tuple[str, ...] = ()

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
        return next(strip for strip in self.strips if end in strip.ends)

    def on(self, place: Point) -> Strip | None:
        """The runway this place is on."""
        x, y = self.xy(place)
        return next((strip for strip in self.strips if abs(y - strip.y) < 25 and abs(x - strip.x) <= strip.length / 2), None)

    def crossed(self, points: list[Point]) -> list[Strip]:
        """The runways a way over the ground goes across, in order: from one side of them to the other."""
        found: list[Strip] = []
        way = [self.xy(point) for point in points]
        for (x1, y1), (x2, y2) in zip(way, way[1:], strict=False):
            for strip in self.strips:
                if (y1 - strip.y) * (y2 - strip.y) < 0 or y2 == strip.y != y1:
                    across = x1 + (x2 - x1) * (strip.y - y1) / (y2 - y1)
                    if abs(across - strip.x) <= strip.length / 2 and strip not in found:
                        found.append(strip)
        return found

    def served(self, stand: Stand) -> bool:
        """Whether a taxiway comes near the stand and leads on to a runway of the taxi network."""
        near = {name for name, at in self.nodes.items() if math.dist(at, (stand.x, stand.y)) < 250}
        while True:
            more = {end for a, b, _ in self.ways for end in (a, b) if a in near or b in near} - near
            if not more:
                break
            near |= more
        return any(self.nodes[name][1] == strip.y for name in near for strip in self.strips)

    @property
    def departures(self) -> dict[str, str]:
        """Each departure's runway, as the airport names it."""
        known = [row.split(",") for row in self.procedures if row.startswith("SID")]
        ends = {end.zfill(2 + (not end[-1].isdigit())): end for strip in self.strips for end in strip.ends}
        return {row[2]: ends[row[3][2:]] for row in known}

    @property
    def way_out(self) -> list[str]:
        """The waypoint its departures lead to, as a flight plan files it."""
        return [row.split(",")[4] for row in self.procedures if row.startswith("SID")][:1]

    @property
    def controlled(self) -> bool:
        tower = self.radio("tower")
        return tower is not None and tower.controls


def leg(kind: str, number: int, part: str, name: str, runway: str, fix: str, altitude: str = "", how: str = "TF") -> str:
    """One row of a procedure, as the sim's CIFP files write it."""
    return (f"{kind}:{number:03d},{part},{name},{runway},{fix},EG,E,A,E   , ,   ,{how}, , , , , ,      ,    ,    ,    ,    , ,"
            f"{altitude:<5},     ,     , ,   ,    ,   , , , , , ,0,D,S;")  # fmt: skip


def departures(fix: str, *known: tuple[str, str, int]) -> tuple[str, ...]:
    """A departure to this waypoint for each (name, runway, first level): every runway has its own."""
    return tuple(leg("SID", 10, "2", name, f"RW{runway}", fix, f"{feet:05d}") for name, runway, feet in known)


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
    stands=(Stand("1", 40, -960), Stand("2", -65, -960), Stand("Cargo West", 80, -970, written="Cargo  West")),
    procedures=departures("ALFAX", ("ALFA1L", "09L", 4000), ("ALFA1C", "09C", 5000), ("ALFA1R", "09R", 6000),
                          ("BRVO2L", "27R", 4000), ("BRVO2C", "27C", 6000), ("BRVO2R", "27L", 5000)),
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
        Radio("approach", 126400, "Eastbrook Approach", "EASTBROOK  APP"),
    ),
    nodes={
        "r_w": (-1300, 0), "r_m": (100, 0), "r_e": (1300, 0), "a_m": (100, -200), "a_e": (1300, -200), "south": (100, -800),
        "apron": (100, -950), "island_a": (-300, -250), "island_b": (-500, -250),
    },
    ways=(("r_m", "a_m", "B"), ("r_e", "a_e", "A2"), ("a_m", "a_e", "A"), ("a_m", "south", "C"), ("south", "apron", "C"),
          ("island_a", "island_b", "Z")),
    stands=(Stand("Ga Ramp", 140, -960, written="Ga  Ramp"), Stand("7", 60, -960), Stand("99", -400, -270)),
    procedures=(*departures("DELTX", ("DELT1A", "09", 5000), ("ECHO2B", "27", 7000)), *approaches("EASTX", "09", "27")),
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
)  # fmt: skip
FARPOINT = Field(
    "KFAR", "Farpoint", "Farpoint International", 47.0, 1.0, 100, "USA United States",
    # The longest runway has no taxiway to it.
    strips=(Strip("9", "27", 0, 0, 2600, in_network="09/27"), Strip("10", "28", 0, 1500, 2700)),
    radios=(
        Radio("delivery", 118900, "Farpoint Delivery", "CLNC DEL"), Radio("ground", 121750, "Farpoint Ground", "FAR GND"),
        Radio("tower", 118600, "Farpoint Tower", "FARPOINT TOWER"),
        Radio("approach", 119800, "Farpoint Approach", "FARPOINT APP"), Radio("departure", 119800, "Farpoint Departure", "DEP"),
    ),
    nodes={"r_w": (-1300, 0), "r_e": (1300, 0), "a_w": (-1300, -200), "a_m": (0, -200), "a_e": (1300, -200), "apron": (0, -300)},
    ways=(("r_w", "a_w", "A1"), ("r_e", "a_e", "A2"), ("a_w", "a_m", "A"), ("a_m", "a_e", "A"), ("a_m", "apron", "B")),
    stands=(Stand("A4", 30, -310), Stand("A5", -55, -310)),
    procedures=departures("FOXTX", ("FOXT1", "09", 5000), ("GOLF2", "27", 4000)),
)  # fmt: skip
AUFIELD = Field(
    "EDAF", "Aufield", "Aufield", 52.4, 4.6, 150, "Germany", strips=(Strip("09", "27", 0, 0, 1200),),
    radios=(Radio("tower", 122850, "Aufield Information", "AFIS", controls=False),),
)  # fmt: skip
LONELY = Field(
    "KLON", "Lonely", "Lonely [Private]", 46.4, 2.8, 900, "USA United States", strips=(Strip("9", "27", 0, 0, 1100),),
    radios=(Radio("unicom", 122800, "Lonely Traffic", "UNICOM", controls=False),),
)  # fmt: skip
FIELDS = (WESTMOOR, EASTBROOK, CROSSFIELD, LONGACRE, MILLPOND, FARPOINT, AUFIELD, LONELY)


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
    Area("Southsea Center", (133200,), "KZSS", 44.0, 48.6, -4.0, 9.0),
)
FIXES = {"ALFAX": (50.9, 1.2), "DELTX": (50.9, 3.2), "FOXTX": (47.4, 1.7), "EASTX": (51.2, 4.42), "MIDDL": (49.5, 2.2)}
BETWEEN = ("1", "1    x y z", "1    12 0 0", "50 12345", "100 45.00 1 1", "1302 icao_code")  # rows that belong to no airport
RUBBISH = ("100 45.00 1 1", "100 45.00 1 1 0.25 1 3 0  09 north west 0 0 3 2 1 0 27 51.0 0.0 0 0 3 2 1 0",
           "1054", "1054 abc Tower", "1054 1181OO Tower", "1302", "1302 datum_lat", "1201 a b both 1 x", "1202 1", "1300 91.0 500.0 x y z",
           "50 999999999999 nobody", "100 45 one two 0.25 1 3 0 09 51.0 0.1 0 0 3 2 1 0 27 51.0 0.2 0 0 3 2 1 0")  # fmt: skip


class World:
    """The world written one way, and read as the app reads it."""

    def __init__(self, folder: Path, written: Written = MESSY) -> None:
        self.written = written
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "apt.dat").write_text("\n".join(self.rows()), encoding="utf-8")
        build_index(folder / "apt.dat", folder / "world.sqlite")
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

    def rows(self) -> list[str]:
        messy = self.written.messy
        out = ["A", "1200 made up", ""]
        for number, known in enumerate(FIELDS):
            if messy:
                out += BETWEEN[number % 3 :: 3]
            out += [f"1    {known.elev} 0 0 {known.ident} {known.written if messy else known.name}",
                    f"1302 country {known.country}"]  # fmt: skip
            for strip in known.strips:
                ends = [f"{end} {self._place(known, x, strip.y)} 0 0 3 2 1 0" for end, (x, _) in strip.ends.items()]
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
        for strip in known.strips:
            if strip.in_network is None:
                continue
            on = sorted(
                (at[0], name) for name, at in known.nodes.items() if at[1] == strip.y and abs(at[0] - strip.x) <= strip.length / 2
            )
            written = strip.in_network if self.written.messy else strip.name
            out += [f"1202 {numbers[a]} {numbers[b]} twoway runway {written}" for (_, a), (_, b) in zip(on, on[1:], strict=False)]
        for stand in known.stands:
            name = (stand.written or stand.name) if self.written.messy else stand.name
            out += [f"1300 {self._place(known, stand.x, stand.y)} 0.0 {stand.kind} {stand.takes} {name}", "1301 E airline"]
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
