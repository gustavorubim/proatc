"""En-route control centres from X-Plane's atc.dat: names, frequencies and airspace boundaries.

CONTROLLER
NAME LONDON
FACILITY_ID EGTT
ROLE ctr
FREQ 12752                      (10 kHz units)
AIRSPACE_POLYGON_BEGIN 0 60000  (floor and ceiling, feet)
POINT 51.5 -0.1
AIRSPACE_POLYGON_END
CONTROLLER_END
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from . import cache as cached
from .config import PROJECT_DIR
from .navdata import FREQ_TOLERANCE_KHZ, Airport, Station, wrap_lon

if TYPE_CHECKING:
    from collections.abc import Iterable

    from typing_extensions import TypeIs

ATC_FILES = (
    "Custom Data/1200 atc data/Earth nav data/atc.dat",
    "Resources/default scenery/1200 atc data/Earth nav data/atc.dat",
)
CACHE = PROJECT_DIR / "data" / "centers-v3.pickle"  # v3: CHAN lines read too


BEYOND_BOUNDARY_DEG = 0.75  # about 45 NM
_HELD: dict[int, str] = {}  # frequency -> the centre last found on it, shared by every index in this process


@dataclass
class Polygon:
    floor_ft: float
    ceiling_ft: float
    points: list[tuple[float, float]]
    box: tuple[float, float, float, float] = (0, 0, 0, 0)  # min lat, max lat, min lon, max lon
    # An area that crosses the date line (the Pacific's oceanic sectors): its longitudes are kept from 0 to
    # 360, and a position is looked up the same way. Without this it would seem to cover half the world.
    wraps: bool = False

    def contains(self, lat: float, lon: float) -> bool:
        lon = wrap_lon(lon)  # a point looked ahead across the date line can be past 180
        if self.wraps and lon < 0:
            lon += 360.0
        if not (self.box[0] <= lat <= self.box[1] and self.box[2] <= lon <= self.box[3]):
            return False
        inside = False
        previous = self.points[-1]
        for point in self.points:
            (lat1, lon1), (lat2, lon2) = previous, point
            # allowed(longitude): both of one area, `wraps` or not
            if (lon1 > lon) != (lon2 > lon) and lat < (lat2 - lat1) * (lon - lon1) / (lon2 - lon1) + lat1:
                inside = not inside
            previous = point
        return inside


@dataclass
class Center:
    name: str
    facility: str
    freqs_khz: list[int] = field(default_factory=list)
    polygons: list[Polygon] = field(default_factory=list)

    @property
    def oceanic(self) -> bool:
        """An oceanic control area: no radar, position reports, clearances by level and waypoint."""
        return "OCEANIC" in self.name.upper()

    @property
    def callsign(self) -> str:
        name = self.name.title()
        if self.oceanic:
            # An oceanic centre is worked by voice as "Radio": Shanwick Radio, Gander Radio.
            return f"{name.replace(' Oceanic', '').strip() or name} Radio"
        if any(word in name.split() for word in ("Control", "Center", "Centre", "Radar", "Radio", "Information")):
            return name
        # United States and Canada say "Center"; the rest of the world says "Control".
        return f"{name} {'Center' if self.facility[:1] in ('K', 'C', 'P') else 'Control'}"

    @property
    def area(self) -> float:
        return sum((p.box[1] - p.box[0]) * (p.box[3] - p.box[2]) for p in self.polygons)

    def contains(self, lat: float, lon: float, altitude_ft: float | None = None) -> bool:
        for polygon in self.polygons:
            if altitude_ft is not None and not polygon.floor_ft <= altitude_ft <= polygon.ceiling_ft:
                continue
            if polygon.contains(lat, lon):
                return True
        return False

    def near(self, lat: float, lon: float, margin_deg: float) -> bool:
        """Roughly within `margin_deg` of the airspace: just across its boundary."""
        wide = margin_deg / max(math.cos(math.radians(lat)), 0.05)
        lon = wrap_lon(lon)
        # Across the date line from an airspace that ends at 180 (or one kept from 0 to 360), -179.9 is
        # beside 180: it is looked for a turn either way as well.
        return any(
            p.box[0] - margin_deg <= lat <= p.box[1] + margin_deg
            and any(p.box[2] - wide <= there <= p.box[3] + wide for there in (lon, lon + 360.0, lon - 360.0))
            for p in self.polygons
        )

    def has_frequency(self, khz: int) -> bool:
        return any(abs(freq - khz) <= FREQ_TOLERANCE_KHZ for freq in self.freqs_khz)


@dataclass
class _OfACentre:
    center: Center
    khz: int

    @property
    def callsign(self) -> str:
        return self.center.callsign

    @property
    def key(self) -> str:
        return f"CTR:{self.center.facility}:{self.center.name}"


@dataclass
class CenterStation(_OfACentre):
    """A centre on a frequency, shaped like navdata.Station where the two are used alike. It has no airport."""

    kind: Literal["center"] = "center"
    airport: None = None
    label: str = ""
    distance_nm: float = 0.0


@dataclass
class CentreApproach(_OfACentre):
    """A centre that works the approach to an airport itself, where nobody else does (notower.working)."""

    airport: Airport
    kind: Literal["approach"] = "approach"
    label: str = ""
    distance_nm: float = 0.0

    @property
    def place(self) -> str:
        """The place it works, as an airport's own controller has it (navdata.Station.place)."""
        return self.airport.spoken_name


# Whoever works an airport: one of its controllers, or a centre in the place of its approach controller.
type AirportStation = Station | CentreApproach
# Whoever is on a frequency. `is_centre` tells the two apart.
type AnyStation = AirportStation | CenterStation


def is_centre(station: AnyStation) -> TypeIs[CenterStation]:
    """A centre has no airport; whoever is not one has."""
    return station.kind == "center"


def oceanic(station: AnyStation) -> bool:
    """An oceanic control area: no radar."""
    return is_centre(station) and station.center.oceanic


def parse_atc(lines: Iterable[str]) -> list[Center]:
    centers: list[Center] = []
    current: Center | None = None
    role = ""
    channels: list[int] = []
    polygon: Polygon | None = None
    for line in lines:
        try:
            word, _, rest = line.strip().partition(" ")
            rest = rest.strip()
            if word == "CONTROLLER":
                current, role, channels = Center("", ""), "", []
            elif current is None:
                continue
            elif word == "NAME":
                current.name = rest
            elif word == "FACILITY_ID":
                current.facility = rest
            elif word == "ROLE":
                role = rest.lower()
            elif word == "FREQ" and rest.isdigit():
                current.freqs_khz.append(int(rest) * 10)
            elif word == "CHAN" and rest.isdigit():
                # An 8.33 kHz channel, by its name in kHz (118555 is 118.555): the unit the sim's radio is read in.
                # Some centres (Sweden, Polaris, Rhein) are given only this way. Kept after the FREQ lines, so a
                # centre that has both still gives the frequency it gave before.
                channels.append(int(rest))
            elif word == "AIRSPACE_POLYGON_BEGIN":
                limits = rest.split()
                polygon = Polygon(float(limits[0]) if limits else 0, float(limits[1]) if len(limits) > 1 else 99999, [])
            elif word == "POINT" and polygon is not None:
                lat, lon = rest.split()[:2]
                polygon.points.append((float(lat), float(lon)))
            elif word == "AIRSPACE_POLYGON_END" and polygon is not None:
                if len(polygon.points) >= 3:
                    lons = [p[1] for p in polygon.points]
                    if max(lons) - min(lons) > 180:  # it crosses the date line, it does not span the globe
                        polygon.wraps = True
                        polygon.points = [(lat, lon + 360.0 if lon < 0 else lon) for lat, lon in polygon.points]
                    lats, lons = [p[0] for p in polygon.points], [p[1] for p in polygon.points]
                    polygon.box = (min(lats), max(lats), min(lons), max(lons))
                    current.polygons.append(polygon)
                polygon = None
            elif word == "CONTROLLER_END":
                current.freqs_khz += [khz for khz in channels if not current.has_frequency(khz)]
                if role == "ctr" and current.name and current.freqs_khz and current.polygons:
                    centers.append(current)
                current = None
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    return centers


class CenterIndex:
    def __init__(self, centers: list[Center]) -> None:
        self.centers = centers
        self._working: dict[int, list[Center]] = {}  # frequency -> the centres that work it: asked every second

    @classmethod
    def open(cls, xplane_root: Path | None, cache: Path = CACHE) -> CenterIndex:
        """Load the centres, parsing atc.dat only when it has changed since the last run."""
        path = next((xplane_root / name for name in ATC_FILES if (xplane_root / name).exists()), None) if xplane_root else None
        if path is None:
            return cls([])
        stat = path.stat()
        stamp = f"{path}:{stat.st_size}:{int(stat.st_mtime)}"
        kept: list[Center] | None = cached.load(cache, stamp, Center, Polygon)
        if kept is not None:
            return cls(kept)
        centers = parse_atc(path.read_text(encoding="utf-8", errors="ignore").splitlines())
        cached.save(cache, stamp, centers)
        return cls(centers)

    def at(self, lat: float, lon: float, altitude_ft: float | None = None) -> Center | None:
        """The centre responsible for this position: the smallest airspace that contains it."""
        inside = [c for c in self.centers if c.contains(lat, lon, altitude_ft)]
        if not inside and altitude_ft is not None:
            inside = [c for c in self.centers if c.contains(lat, lon)]
        found = min(inside, key=lambda c: c.area, default=None)
        if found is not None and found.oceanic:
            # The sim's data gives the airspace of Miami Center below flight level 180 to "Miami Oceanic", the same
            # facility on the same frequencies: a departure from Miami was handed to "Miami Radio" and worked by
            # position reports, over Florida. Where the same facility's radar centre covers the place at another
            # level, the place is that centre's.
            radar = [c for c in self.centers if not c.oceanic and c.facility == found.facility and c.contains(lat, lon)]
            found = min(radar, key=lambda c: c.area, default=found)
        return found

    def on_frequency(self, khz: int, lat: float, lon: float) -> CenterStation | None:
        """A centre that covers this position and works this frequency."""
        if khz not in self._working:
            self._working[khz] = [c for c in self.centers if c.has_frequency(khz)]
        working = self._working[khz]
        # A radio does not stop at a line on the map. Several centres can work one frequency: the one that was
        # being talked to, or that the flight was sent to, answers just across its boundary too, and before
        # another centre that also works the frequency where the aircraft is.
        inside = [
            c for c in working if c.name == _HELD.get(khz) and (c.contains(lat, lon) or c.near(lat, lon, BEYOND_BOUNDARY_DEG))
        ]
        inside = inside or [c for c in working if c.contains(lat, lon)]
        best = min(inside, key=lambda c: c.area, default=None)
        if best:
            _HELD[khz] = best.name
        else:
            _HELD.pop(khz, None)
        return CenterStation(best, khz) if best else None

    @staticmethod
    def forget() -> None:
        """A new flight: no centre is held on any frequency."""
        _HELD.clear()

    @staticmethod
    def expect(khz: int, center: Center) -> None:
        """A flight has been sent to this centre on this frequency: it answers from just outside its boundary too."""
        _HELD[khz] = center.name

    def station_for(self, center: Center) -> CenterStation:
        return CenterStation(center, center.freqs_khz[0])
