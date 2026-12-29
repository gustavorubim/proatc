"""Airports, runways and frequencies from X-Plane's own apt.dat files, indexed into SQLite.

Using the sim's data guarantees that ATC and scenery agree. Custom scenery comes first, in the
order of `Custom Scenery/scenery_packs.ini`, exactly as the sim itself decides which version of
an airport to draw: an add-on airport's taxiways, stands and frequencies replace the default ones.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import countries
from .config import PROJECT_DIR

if TYPE_CHECKING:
    from typing import Any

    from .centers import CenterIndex
    from .metar import MetarStore

    type _Rows = tuple[tuple[Any, ...], tuple[tuple[Any, ...], ...], tuple[tuple[Any, ...], ...]]  # airport, runways, freqs

DB_PATH = PROJECT_DIR / "data" / "airports-v4.sqlite"  # bump the name when the schema changes
SCENERY_LIST = Path("Custom Scenery/scenery_packs.ini")
APT_RELATIVE = Path("Global Scenery/Global Airports/Earth nav data/apt.dat")

# apt.dat row codes: 1050-1056 are 8.33 kHz-capable (value in kHz), 50-56 legacy (value in 10 kHz).
FREQ_KINDS = {
    "1050": "atis",
    "1051": "unicom",
    "1052": "delivery",
    "1053": "ground",
    "1054": "tower",
    "1055": "approach",
    "1056": "departure",
}
FREQ_KINDS.update({code[2:]: kind for code, kind in list(FREQ_KINDS.items())})

# How far from the airport each kind of station can be worked, in nautical miles.
RANGE_NM = {"atis": 60, "unicom": 30, "delivery": 10, "ground": 10, "tower": 30, "approach": 60, "departure": 60}
# How high above the airport each kind of station is heard and worked. An airliner in the cruise that is
# tuned to a centre is not talking to the tower of an airfield six miles below that shares the frequency.
CEILING_FT = {
    "atis": 60000,
    "unicom": 10000,
    "delivery": 3000,
    "ground": 3000,
    "tower": 10000,
    "approach": 19500,
    "departure": 19500,
}
STATION_WORD = {
    "atis": "Information",
    "unicom": "Traffic",
    "delivery": "Delivery",
    "ground": "Ground",
    "tower": "Tower",
    "approach": "Approach",
    "departure": "Departure",
}
FREQ_TOLERANCE_KHZ = 5
AREA_DEG = 0.5  # the squares `AirportDB.station` reads a frequency's stations for, once each
AREAS_KEPT = 4096
HEARD_IN_CRUISE_NM = 150.0
AIRBAND_KHZ = (118000, 136990)  # 118.000 to 136.975, and 136.990, the name of its last 8.33 kHz channel
GROUND_SIDE = ("delivery", "ground", "tower")  # who an aircraft on the ground talks to
INFORMATION_LABEL = re.compile(r"\bAFIS\b|\bInfo(rmation)?\b|\bRadio\b|\bFISO?\b", re.I)  # information, not control
SECTOR = re.compile(r"\((\d{3})\s*-\s*(\d{3})\)")  # "APP (091-240)": the bearings from the airport a sector works

# Around a large city one approach frequency is listed at several airports. Two things decide which of them
# the pilot is talking to, ahead of mere distance: the airports of the flight's own plan, and the station
# already found on that frequency. Shared by every connection to the index in this process.
_PREFERRED: tuple[str, ...] = ()
_HELD: dict[int, tuple[str, str]] = {}


# frequency -> key of the station being talked to on it. A centre and an airport's controller can share a
# frequency: the one in contact stays, and a flight that is handed to a station is answered by that station.
TALKING_TO: dict[int, str] = {}


def from_10khz(value: int) -> int:
    """A frequency the sim's files give in units of 10 kHz, in kHz. Those are 25 kHz apart and their last figure is left
    out: 11812 is 118.125, and 118.120 is no frequency a radio can be tuned to."""
    return value * 10 + (5 if value % 5 == 2 else 0)


def expect_station(khz: int, key: str) -> None:
    """A flight has been sent to this station on this frequency."""
    TALKING_TO[khz] = key


def forget_stations() -> None:
    """A new flight: nobody is being talked to, and nobody has been sent to."""
    TALKING_TO.clear()
    _HELD.clear()


def is_preferred(ident: str) -> bool:
    return ident in _PREFERRED


def prefer_airports(idents: list) -> None:
    """The airports of the flight's plan: on a frequency several airports share, theirs is the station meant."""
    global _PREFERRED
    _PREFERRED = tuple(ident.upper() for ident in idents if ident)
    _HELD.clear()
    TALKING_TO.clear()


SPOKEN_LABEL = re.compile(
    r"([A-Za-z][A-Za-z' ]*?) "
    r"(Tower|Twr|Ground|Gnd|Approach|App|Departure|Dep|Delivery|Del|Clearance|Information|Info|ATIS|Control|Radar|Director|Arrival|Radio)"
    # "Heathrow Tower 1", "De Gaulle Twr North 2", "De Gaulle Arrival NE/NW": the position is not spoken.
    r"(?:[ /]+(?:\d+|North|South|East|West|[NSEW]{1,2}))*",
    re.I,
)
# A label that names the facility giving the service ("Salt Lake Center App") is called by that name alone.
FACILITY_WORDS = ("Center", "Centre", "Control", "Radar", "Radio")
ROLE_WORDS = {
    "Info": "Information",
    "Twr": "Tower",
    "Gnd": "Ground",
    "App": "Approach",
    "Dep": "Departure",
    "Del": "Delivery",
    "Atis": "Information",
}
# Words of a label that say what the station does, or what kind of place it is at, and never where it is:
# "CLNC DEL", "GROUND CONTROL", "ATC Tower", "TWR DEP", "INTL TWR". A label made of these alone names nobody.
NOT_A_PLACE = frozenset(
    "CLNC CLR CLN CD CLEARANCE CLEARENCE DEL DELIVERY GND GROUND TWR TOWER APP APPROACH DEP DEPARTURE ARR ARRIVAL "
    "ATIS AFIS FIS INFO INFORMATION ATC FIR CTAF UNICOM RADIO RADAR CONTROL CTL TRML TERMINAL ARPT APRT AIRPORT "
    "INTL RGNL N S E W NE NW SE SW NORTH SOUTH EAST WEST AND CALLED PHONEY FAKE TEST".split()
)
# Abbreviations beside a real place are not said: "TAMPA CLNC DEL" is Tampa Delivery, "ATC GILA BEND TOWER" is
# Gila Bend Tower. One that names the station's own kind decides the role: "ANCHORAGE APP DEP", listed as an
# approach frequency, is Anchorage Approach.
UNSPOKEN = frozenset("CLNC CLR CLN TWR GND APP DEP ATC ATIS AFIS CTAF FIR ARPT APRT TRML RGNL INTL CTL".split())
KIND_ABBREVIATION = {"atis": "ATIS", "ground": "GND", "tower": "TWR", "approach": "APP", "departure": "DEP"}


@dataclass
class Runway:
    end1: str
    lat1: float
    lon1: float
    end2: str
    lat2: float
    lon2: float
    length_m: float
    surface: int

    def ends(self) -> list[tuple[str, float]]:
        """(ident, true heading when using that end) for both directions."""
        heading = bearing(self.lat1, self.lon1, self.lat2, self.lon2)
        return [(self.end1, heading), (self.end2, (heading + 180) % 360)]


@dataclass
class Freq:
    khz: int
    kind: str
    label: str


@dataclass
class Airport:
    ident: str
    name: str
    lat: float
    lon: float
    elev_ft: float
    runways: list[Runway] = field(default_factory=list)
    freqs: list[Freq] = field(default_factory=list)
    offset: int = 0  # byte range of this airport's record in apt.dat, for loading taxiways on demand
    length: int = 0
    us: bool = False  # in the United States, by its own record (countries.py)

    @property
    def spoken_name(self) -> str:
        return clean_name(self.name)


@dataclass
class Station:
    airport: Airport
    kind: str
    khz: int
    label: str
    distance_nm: float

    @property
    def callsign(self) -> str:
        """The name in the sim's data when it is a real callsign ('Luton Tower'), else built from the airport name."""
        match = SPOKEN_LABEL.fullmatch(self.label.strip())
        role = match.group(2).title() if match else ""
        role = ROLE_WORDS.get(role, role)
        listed = match.group(1).upper().split() if match else []  # labels in the sim's data sometimes carry doubled spaces
        words = ["CENTER" if word == "CNTR" else word for word in listed if word not in UNSPOKEN]
        if KIND_ABBREVIATION.get(self.kind) in listed:
            role = STATION_WORD[self.kind]
        # "CLNC DEL" has no place in it, and neither has "LFSB ATIS" at LFSB or "FDK TWR" at KFDK: the airport's
        # own name is the place.
        ident = self.airport.ident.upper()
        if all(word in NOT_A_PLACE for word in words) or words in ([ident], [ident[1:]] if ident.startswith("K") else []):
            if self.kind in ("tower", "unicom"):  # an information service is not called a tower: "AFIS", "ARPT RADIO"
                if re.search(r"\bAFIS\b|\bFISO?\b", self.label, re.I):
                    return f"{self.airport.spoken_name} Information"
                if role in ("Information", "Radio"):
                    return f"{self.airport.spoken_name} {role}"
            return f"{self.airport.spoken_name} {STATION_WORD[self.kind]}"
        place = " ".join(words).title()
        if place.rsplit(" ", 1)[-1] in (role, *FACILITY_WORDS):
            return place  # "Salt Lake Center App" is Salt Lake Center, and "Aspen Tower Twr" is Aspen Tower
        return f"{place} {role}"

    @property
    def key(self) -> str:
        return f"{self.airport.ident}:{self.kind}"

    @property
    def place(self) -> str:
        """Callsign without the role word: 'Luton'."""
        return self.callsign.rsplit(" ", 1)[0]


def clean_name(name: str) -> str:
    name = re.sub(r"\[.*?\]|\(.*?\)|[-/]", " ", name)
    name = re.sub(
        r"\b(Intl|International|Airport|Airfield|Regional|Rgnl|Regl|Rgl|Municipal|Muni|Field|Fld|Arpt|Aprt)\b\.?",
        " ",
        name,
        flags=re.I,
    )
    return " ".join(name.split()) or name.strip()


def latlon(lat: str, lon: str) -> tuple[float, float]:
    """A latitude and longitude from a data file. Raises ValueError for anything that is not a place on Earth."""
    place = (float(lat), float(lon))
    if not (-90.0 <= place[0] <= 90.0 and -180.0 <= place[1] <= 180.0):  # also false for NaN and infinity
        raise ValueError(f"not a position: {lat} {lon}")
    return place


def end_key(ident: str) -> str:
    """A runway end by what it is, not by how it is written: the airport's '4R' is '04R' to the taxi network, the
    procedures and many flight plans. Names from two sources are only ever compared by this."""
    return ident.strip().upper().lstrip("0") or "0"


def distance_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(a))


def wrap_lon(lon: float) -> float:
    """A longitude put back between -180 and 180: one worked out across the date line can be past either."""
    return (lon + 180.0) % 360.0 - 180.0


def between(lat1: float, lon1: float, lat2: float, lon2: float, part: float = 0.5) -> tuple[float, float]:
    """The point this part of the way from the first to the second."""
    return lat1 + (lat2 - lat1) * part, wrap_lon(lon1 + wrap_lon(lon2 - lon1) * part)


def lon_bands(lon: float, half_width: float) -> tuple[tuple[float, float], tuple[float, float]]:
    """The longitudes within `half_width` of `lon`, as two ranges (the same one twice unless the date line
    cuts it): a box that runs past 180 goes on from -180, and one past -180 from 180."""
    lon = wrap_lon(lon)
    if half_width >= 180:
        return (-180.0, 180.0), (-180.0, 180.0)
    west, east = lon - half_width, lon + half_width  # allowed(longitude): put right just below
    if west < -180:
        return (west + 360.0, 180.0), (-180.0, east)
    if east > 180:
        return (west, 180.0), (-180.0, east - 360.0)
    return (west, east), (west, east)


def airband(khz: int) -> bool:
    """A civil VHF voice frequency, the only kind a civil aircraft is sent to: not a military UHF one."""
    return AIRBAND_KHZ[0] <= khz <= AIRBAND_KHZ[1]


def bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360


# ---- parsing ----------------------------------------------------------------


def parse_apt(lines: Iterable[str], position: Callable | None = None) -> Iterator[Airport]:
    """Yield land airports that have at least one runway.

    `position`, when given, returns the byte offset of the line being processed.
    """
    current: Airport | None = None
    meta: dict[str, str] = {}

    def finish() -> Airport | None:
        if current is None or not current.runways:
            return None
        if position:
            current.length = position() - current.offset
        if "datum_lat" in meta and "datum_lon" in meta:
            current.lat, current.lon = float(meta["datum_lat"]), float(meta["datum_lon"])
        else:
            points = [(r.lat1, r.lon1) for r in current.runways] + [(r.lat2, r.lon2) for r in current.runways]
            current.lat = sum(p[0] for p in points) / len(points)
            current.lon = sum(p[1] for p in points) / len(points)
        if meta.get("icao_code"):
            current.ident = meta["icao_code"]
        current.us = countries.stated(
            current.ident, meta.get("country", ""), meta.get("region_code", ""), current.lat, current.lon
        )
        # Legacy rows (10 kHz precision) often repeat an 8.33 kHz row: keep the precise one.
        seen: dict[tuple[str, int], Freq] = {}
        for freq in sorted(current.freqs, key=lambda f: f.khz % 10 == 0):
            seen.setdefault((freq.kind, round(freq.khz / 25)), freq)
        current.freqs = list(seen.values())
        return current

    for line in lines:
        try:
            if not line or line[0] not in "15":
                continue
            code, _, rest = line.partition(" ")
            if code in ("1", "16", "17"):
                done = finish()
                if done:
                    yield done
                current, meta = None, {}
                if code == "1":
                    parts = rest.split(None, 4)
                    if len(parts) >= 4:
                        current = Airport(parts[3], parts[4].strip() if len(parts) > 4 else parts[3], 0.0, 0.0, float(parts[0]))
                        current.offset = position() if position else 0
            elif current is None:
                continue
            elif code == "100":
                t = line.split()
                if len(t) >= 20:
                    (lat1, lon1), (lat2, lon2) = latlon(t[9], t[10]), latlon(t[18], t[19])
                    current.runways.append(
                        Runway(t[8], lat1, lon1, t[17], lat2, lon2, distance_nm(lat1, lon1, lat2, lon2) * 1852, int(t[2]))
                    )
            elif code == "1302":
                parts = rest.split(None, 1)
                if len(parts) == 2:
                    meta[parts[0]] = parts[1].strip()
            elif code in FREQ_KINDS:
                parts = rest.split(None, 1)
                if parts and parts[0].isdigit():
                    khz = int(parts[0]) if len(code) == 4 else from_10khz(int(parts[0]))
                    current.freqs.append(Freq(khz, FREQ_KINDS[code], parts[1].strip() if len(parts) > 1 else ""))
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    done = finish()
    if done:
        yield done


class NoXPlane(FileNotFoundError):
    """The X-Plane folder was not found where its installer says, or where the settings say."""


def is_xplane(folder: Path) -> bool:
    return (folder / APT_RELATIVE).is_file()


def find_apt_dat(xplane_path: str | None = None) -> Path:
    candidates = []
    if xplane_path:
        candidates.append(Path(xplane_path))
    # X-Plane's installer records where it put the sim: in a different place on each system.
    for install_file in (
        Path(os.environ.get("LOCALAPPDATA", "")) / "x-plane_install_12.txt",  # Windows
        Path.home() / "Library" / "Preferences" / "x-plane_install_12.txt",  # macOS
        Path.home() / ".x-plane" / "x-plane_install_12.txt",  # Linux
    ):
        if install_file.is_file():
            candidates += [
                Path(line.strip())
                for line in install_file.read_text(encoding="utf-8", errors="ignore").splitlines()
                if line.strip()
            ]
    for root in candidates:
        if (root / APT_RELATIVE).exists():
            return root / APT_RELATIVE
    raise NoXPlane("Could not find X-Plane's apt.dat. Set sim.xplane_path in config.toml to your X-Plane 12 folder.")


def scenery_sources(global_apt: Path) -> list[Path]:
    """Every apt.dat the sim reads, highest priority first: custom scenery packs in the order of
    scenery_packs.ini, with the default airports where that file places them."""
    root = global_apt.parents[3]
    listing = root / SCENERY_LIST
    sources: list[Path] = []
    if listing.exists():
        for line in listing.read_text(encoding="utf-8", errors="ignore").splitlines():
            if not line.startswith("SCENERY_PACK "):
                continue  # SCENERY_PACK_DISABLED and headers
            entry = line[len("SCENERY_PACK ") :].strip()
            if entry == "*GLOBAL_AIRPORTS*":
                sources.append(global_apt)
                continue
            folder = Path(entry) if Path(entry).is_absolute() else root / entry
            apt = folder / "Earth nav data" / "apt.dat"
            if apt.exists():
                sources.append(apt)
    if global_apt not in sources:
        sources.append(global_apt)
    return sources


def _stamp(sources: list[Path]) -> str:
    return "|".join(f"{path}:{path.stat().st_size}:{int(path.stat().st_mtime)}" for path in sources)


# ---- index ------------------------------------------------------------------

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE sources (id INTEGER PRIMARY KEY, path TEXT);
CREATE TABLE airports (ident TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL, elev_ft REAL, offset INT, length INT, source INT,
    us INT);
CREATE TABLE runways (ident TEXT, end1 TEXT, lat1 REAL, lon1 REAL, end2 TEXT, lat2 REAL, lon2 REAL, length_m REAL, surface INT);
CREATE TABLE freqs (ident TEXT, khz INT, kind TEXT, label TEXT);
CREATE INDEX airports_lat ON airports (lat);
CREATE INDEX runways_ident ON runways (ident);
CREATE INDEX freqs_ident ON freqs (ident);
CREATE INDEX freqs_khz ON freqs (khz);
"""


def build_index(apt_path: Path | list[Path], db_path: Path = DB_PATH, progress: Callable[[float], None] | None = None) -> int:
    """Index one apt.dat, or several in priority order (the first to define an airport wins). `progress`, when
    given, is told how much of the files has been read (0 to 1) as it goes."""
    sources = apt_path if isinstance(apt_path, list) else [apt_path]
    sizes = [source.stat().st_size for source in sources]
    whole, read = sum(sizes) or 1, 0
    apt_path = sources[-1]  # the default airports: the X-Plane folder is found from this path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    temp = db_path.with_suffix(".building")
    temp.unlink(missing_ok=True)
    db = sqlite3.connect(temp)
    db.executescript(SCHEMA)
    count = 0
    offset = 0  # byte offset of the line parse_apt is looking at

    def decoded(handle: Any) -> Iterator:
        nonlocal offset
        position = 0
        for raw in handle:
            offset = position
            position += len(raw)
            yield raw.decode("utf-8", "ignore").rstrip()
        offset = position

    for number, source in enumerate(sources):
        db.execute("INSERT INTO sources VALUES (?,?)", (number, str(source)))
        with open(source, "rb") as handle:
            for airport in parse_apt(decoded(handle), position=lambda: offset):
                cursor = db.execute(
                    "INSERT OR IGNORE INTO airports VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        airport.ident,
                        airport.name,
                        airport.lat,
                        airport.lon,
                        airport.elev_ft,
                        airport.offset,
                        airport.length,
                        number,
                        airport.us,
                    ),
                )
                if not cursor.rowcount:
                    continue  # already defined by a scenery pack of higher priority
                db.executemany(
                    "INSERT INTO runways VALUES (?,?,?,?,?,?,?,?,?)",
                    [
                        (airport.ident, r.end1, r.lat1, r.lon1, r.end2, r.lat2, r.lon2, r.length_m, r.surface)
                        for r in airport.runways
                    ],
                )
                db.executemany(
                    "INSERT INTO freqs VALUES (?,?,?,?)", [(airport.ident, f.khz, f.kind, f.label) for f in airport.freqs]
                )
                count += 1
                if progress and count % 500 == 0:
                    progress((read + offset) / whole)
        read += sizes[number]
    db.executemany("INSERT INTO meta VALUES (?,?)", [("source", str(apt_path)), ("stamp", _stamp(sources))])
    db.commit()
    db.close()
    temp.replace(db_path)
    return count


class AirportDB:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        # A connection for each thread that reads (the radio, the window's state, the ATIS, the traffic): one
        # connection read by two threads at once gives a lookup the other's row or an empty one, an airport
        # without an ident among them.
        self.path = db_path  # the index file: another process opens its own `AirportDB` on it
        self._local = threading.local()
        self.centers: CenterIndex | None = None  # set by the session: en-route stations on the radio
        self.metars: MetarStore | None = None  # set by the session: reported weather for any airport
        self._airports: dict[str, _Rows | None] = {}  # ident -> its rows (`_airport_rows`)
        self._on_khz: dict[tuple[int, float, float], list[tuple]] = {}  # (kHz, area) -> rows (`_freq_rows`)
        self._used: dict[tuple[float, float], dict[int, float]] = {}  # area -> `used_around`

    @property
    def db(self) -> sqlite3.Connection:
        """This thread's own connection to the index. It is only ever read."""
        found = getattr(self._local, "db", None)
        if found is None:
            found = self._local.db = sqlite3.connect(self.path)
        return found

    @classmethod
    def open(
        cls, xplane_path: str | None = None, db_path: Path = DB_PATH, progress: Callable[[float], None] | None = None
    ) -> AirportDB:
        """Open the index, building it on first use or when apt.dat has changed (telling `progress` how far)."""
        apt_path = find_apt_dat(xplane_path)
        sources = scenery_sources(apt_path)
        stamp = _stamp(sources)
        current = None
        if db_path.exists():
            try:
                probe = sqlite3.connect(db_path)
                row = probe.execute("SELECT value FROM meta WHERE key='stamp'").fetchone()
                probe.close()  # an open handle would block replacing the file on Windows
                current = row[0] if row else None
            except sqlite3.Error:
                current = None
        if current != stamp:
            print("Indexing X-Plane airports (one-off, about a minute)...")
            print(f"  {build_index(sources, db_path, progress)} airports indexed.")
        return cls(db_path)

    def airport(self, ident: str) -> Airport | None:
        rows = self._airport_rows(ident.upper())
        if rows is None:
            return None
        (code, name, lat, lon, elev_ft, offset, length, us), runways, freqs = rows
        # A new object each time, as before the rows were kept: a caller may change its copy.
        airport = Airport(code, name, lat, lon, elev_ft, offset=offset, length=length, us=bool(us))
        airport.runways = [Runway(*r) for r in runways]
        airport.freqs = [Freq(*f) for f in freqs]
        return airport

    def _indexed(self, ident: str) -> Airport:
        """The airport of a row of the index: it is there."""
        airport = self.airport(ident)
        assert airport is not None, "the ident was read from this index"
        return airport

    def _airport_rows(self, ident: str) -> _Rows | None:
        """An airport's rows in the index, read once: the index does not change while it is open, and the same few
        airports are looked up many times a second (the radio, the ATIS, the engine)."""
        if ident in self._airports:
            return self._airports[ident]
        found: _Rows | None = None
        row = self.db.execute(
            "SELECT ident, name, lat, lon, elev_ft, offset, length, us FROM airports WHERE ident = ?", (ident,)
        ).fetchone()
        if row:
            runways = tuple(self.db.execute(
                "SELECT end1, lat1, lon1, end2, lat2, lon2, length_m, surface FROM runways WHERE ident = ?", (row[0],)
            ))  # fmt: skip
            freqs = tuple(self.db.execute("SELECT khz, kind, label FROM freqs WHERE ident = ? ORDER BY rowid", (row[0],)))
            found = (row, runways, freqs)
            if row[7]:
                countries.note(row[0])
        self._airports[ident] = found
        return found

    def named(self, said: str) -> Airport | None:
        """The airport a place's name stands for, as a pilot says it with no code: 'Tampa', 'London Heathrow'. Its
        spoken name is that name; of several, the one with the longest runway. None when none is called that: 'London'
        or 'New York' does not say which, and a clearance to the wrong airport is worse than one to a name alone."""
        said = " ".join(said.split()).lower()
        if len(said) < 3:
            return None
        rows = self.db.execute(
            "SELECT a.ident, a.name, MAX(r.length_m) FROM airports a JOIN runways r ON r.ident = a.ident "
            "WHERE a.name LIKE ? AND a.ident GLOB '[A-Z][A-Z][A-Z][A-Z]' GROUP BY a.ident",
            (f"%{said.split()[0]}%",),
        ).fetchall()
        exact = [(length or 0.0, ident) for ident, name, length in rows if clean_name(name).lower() == said]
        return self.airport(max(exact)[1]) if exact else None

    def record_lines(self, airport: Airport) -> list[str]:
        """This airport's raw apt.dat rows (taxiways, stands), read straight from the file that defines it."""
        source = self.db.execute(
            "SELECT s.path FROM airports a JOIN sources s ON s.id = a.source WHERE a.ident = ?", (airport.ident,)
        ).fetchone()[0]
        with open(source, "rb") as handle:
            handle.seek(airport.offset)
            return handle.read(airport.length).decode("utf-8", "ignore").splitlines()

    @property
    def xplane_root(self) -> Path:
        """The X-Plane folder this index was built from."""
        source = self.db.execute("SELECT value FROM meta WHERE key='source'").fetchone()[0]
        return Path(source).parents[3]

    def station_of(self, airport: Airport, kind: str, bearing_from: float | None = None) -> Station | None:
        """The airport's own station of this kind, for hand-offs: the sector that works the bearing the
        aircraft is on when the frequencies are labelled by sector, otherwise the first listed."""
        # A military airfield lists UHF frequencies beside VHF ones (Decimomannu's approach on 372.425 and
        # 119.275): a civil aircraft is sent only to the VHF ones.
        listed = [f for f in airport.freqs if f.kind == kind and airband(f.khz)]
        # An airport can list an information service as a tower ("BREMEN INFO") beside its real tower: the
        # flight is sent to the one that controls traffic.
        listed.sort(key=lambda f: bool(INFORMATION_LABEL.search(f.label or "")))
        freq = listed[0] if listed else None
        if bearing_from is not None:
            for candidate in listed:
                sector = SECTOR.search(candidate.label or "")
                if sector:
                    start, end = int(sector.group(1)), int(sector.group(2))
                    inside = start <= bearing_from <= end if start <= end else bearing_from >= start or bearing_from <= end
                    if inside:
                        freq = candidate
                        break
        return Station(airport, kind, freq.khz, freq.label, 0.0) if freq else None

    def nearest(self, lat: float, lon: float, radius_nm: float = 30, limit: int = 5) -> list[tuple[float, Airport]]:
        dlat = radius_nm / 60
        dlon = dlat / max(math.cos(math.radians(lat)), 0.05)
        west_side, east_side = lon_bands(lon, dlon)
        rows = self.db.execute(
            "SELECT ident, lat, lon FROM airports WHERE lat BETWEEN ? AND ? AND (lon BETWEEN ? AND ? OR lon BETWEEN ? AND ?)",
            (lat - dlat, lat + dlat, *west_side, *east_side),
        ).fetchall()
        ranked = sorted((distance_nm(lat, lon, a_lat, a_lon), ident) for ident, a_lat, a_lon in rows)
        return [(dist, self._indexed(ident)) for dist, ident in ranked[:limit] if dist <= radius_nm]

    def with_runway(
        self, lat: float, lon: float, radius_nm: float, length_m: float, limit: int = 12
    ) -> list[tuple[float, Airport]]:
        """(miles, airport) of the nearest airports with a paved runway at least this long, nearest first. One marked
        closed in the scenery ("[X] Old Field"), and a heliport or a seaplane base ("[H]", "[S]"), is not one of them."""
        from .atis import SOFT_SURFACES

        dlat = radius_nm / 60
        west_side, east_side = lon_bands(lon, dlat / max(math.cos(math.radians(lat)), 0.05))
        rows = self.db.execute(
            "SELECT DISTINCT a.ident, a.name, a.lat, a.lon FROM airports a JOIN runways r ON r.ident = a.ident "
            "WHERE a.lat BETWEEN ? AND ? AND (a.lon BETWEEN ? AND ? OR a.lon BETWEEN ? AND ?) AND r.length_m >= ? "
            f"AND r.surface NOT IN ({','.join(str(code) for code in sorted(SOFT_SURFACES))})",
            (lat - dlat, lat + dlat, *west_side, *east_side, length_m),
        ).fetchall()
        ranked = sorted((distance_nm(lat, lon, *at), ident) for ident, name, *at in rows if not name.startswith("["))
        return [(miles, self._indexed(ident)) for miles, ident in ranked[:limit] if miles <= radius_nm]

    def _near_on(self, khz: int, lat: float, lon: float) -> list[tuple]:
        """(ident, lat, lon, kHz, kind, label, elevation) of the airports listing this frequency within a degree or so
        of the position: the ones `station` weighs."""
        dlat = 61 / 60
        dlon = dlat / max(math.cos(math.radians(lat)), 0.05)
        west_side, east_side = lon_bands(lon, dlon)  # an airport across the date line is as near as any
        south, north = lat - dlat, lat + dlat
        return [
            row for row in self._freq_rows(khz, lat, lon)
            if south <= row[1] <= north and (west_side[0] <= row[2] <= west_side[1] or east_side[0] <= row[2] <= east_side[1])
        ]  # fmt: skip

    def _freq_rows(self, khz: int, lat: float, lon: float) -> list[tuple]:
        """The stations on this frequency around a square of `AREA_DEG` holding the position, far enough out for any
        position in that square (`station` keeps those near it): read once for each square, not at every look."""
        lon = wrap_lon(lon)
        south, west = math.floor(lat / AREA_DEG) * AREA_DEG, math.floor(lon / AREA_DEG) * AREA_DEG
        key = (khz, south, west)
        found = self._on_khz.get(key)
        if found is not None:
            return found
        dlat = 61 / 60
        widest = min(90.0, max(abs(south), abs(south + AREA_DEG)))  # the side of the square furthest from the equator
        dlon = dlat / max(math.cos(math.radians(widest)), 0.05)
        west_side, east_side = lon_bands(west + AREA_DEG / 2, AREA_DEG / 2 + dlon)
        found = self.db.execute(
            "SELECT a.ident, a.lat, a.lon, f.khz, f.kind, f.label, a.elev_ft FROM freqs f JOIN airports a ON a.ident = f.ident "
            "WHERE f.khz BETWEEN ? AND ? AND a.lat BETWEEN ? AND ? AND (a.lon BETWEEN ? AND ? OR a.lon BETWEEN ? AND ?)",
            (khz - FREQ_TOLERANCE_KHZ, khz + FREQ_TOLERANCE_KHZ, south - dlat, south + AREA_DEG + dlat, *west_side, *east_side),
        ).fetchall()
        if len(self._on_khz) >= AREAS_KEPT:
            self._on_khz.clear()  # a flight round the world: start again rather than keep every square it crossed
        self._on_khz[key] = found
        return found

    def used_around(self, lat: float, lon: float) -> dict[int, float]:
        """kHz -> how many miles away the nearest airport with a station on it is, as far as an ATIS is heard from the
        cruise. Read once for each square of `AREA_DEG`."""
        lat, lon = (math.floor(lat / AREA_DEG) + 0.5) * AREA_DEG, wrap_lon((math.floor(lon / AREA_DEG) + 0.5) * AREA_DEG)
        found = self._used.get((lat, lon))
        if found is None:
            dlat = HEARD_IN_CRUISE_NM / 60
            west_side, east_side = lon_bands(lon, dlat / max(math.cos(math.radians(lat)), 0.05))
            found = {}
            for khz, *at in self.db.execute(
                "SELECT f.khz, a.lat, a.lon FROM freqs f JOIN airports a ON a.ident = f.ident "
                "WHERE a.lat BETWEEN ? AND ? AND (a.lon BETWEEN ? AND ? OR a.lon BETWEEN ? AND ?)",
                (lat - dlat, lat + dlat, *west_side, *east_side),
            ):
                found[khz] = min(distance_nm(lat, lon, *at), found.get(khz, HEARD_IN_CRUISE_NM))
            if len(self._used) >= AREAS_KEPT:
                self._used.clear()
            self._used[lat, lon] = found
        return found

    def station(self, khz: int, lat: float, lon: float, feet: float | None = None) -> Station | None:
        """The in-range station transmitting on this frequency, if any: within its distance, and, when the
        aircraft's altitude is given, within its height above the airport."""
        rows = self._near_on(khz, lat, lon)
        in_range = []
        for ident, a_lat, a_lon, f_khz, kind, label, elev_ft in rows:
            dist = distance_nm(lat, lon, a_lat, a_lon)
            too_high = feet is not None and feet - (elev_ft or 0.0) > CEILING_FT[kind] and ident not in _PREFERRED
            if dist <= RANGE_NM[kind] and not too_high:
                in_range.append((dist, ident, f_khz, kind, label))
        if not in_range:
            _HELD.pop(khz, None)
            return None
        held = _HELD.get(khz)
        sent_to = [found for found in in_range if f"{found[1]}:{found[3]}" == TALKING_TO.get(khz)]
        if feet is None:
            sent_to = [found for found in sent_to if found[3] in GROUND_SIDE]  # parked: tower or ground, never departure
        planned = [found for found in in_range if found[1] in _PREFERRED]
        kept = [found for found in in_range if held == (found[1], found[3])]
        # The station the flight was sent to, else the flight's own airport, else the station already being talked
        # to, else the nearest. One airport can list a frequency twice (tower and departure): on the ground it is
        # the tower, ground or delivery that answers.
        ground_side = feet is None
        best = min(
            sent_to or planned or kept or in_range,
            key=lambda found: (found[0], found[1], ground_side and found[3] not in GROUND_SIDE, found[2:]),
        )
        _HELD[khz] = (best[1], best[3])
        dist, ident, f_khz, kind, label = best
        return Station(self._indexed(ident), kind, f_khz, label, dist)
