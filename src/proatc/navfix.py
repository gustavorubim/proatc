"""Waypoint positions, published holds and minimum safe altitudes from X-Plane's navigation data.

Files, looked for in `Custom Data` first (Navigraph) and then in `Resources/default data`:

    earth_fix.dat   lat lon IDENT area region ...                       waypoints
    earth_nav.dat   type lat lon elev freq range var IDENT area region  navaids
    earth_hold.dat  IDENT region area type inbound legtime legdist L|R min max speed
    earth_msa.dat   type IDENT region airport M (bearing alt radius)... 000 000 0
    earth_mora.dat  +LL +LLL then thirty one-degree cells, hundreds of feet

Everything is parsed once and cached in data/navfix-v2.pickle until a source file changes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from . import cache as cached
from .config import PROJECT_DIR
from .navdata import bearing, distance_nm

if TYPE_CHECKING:
    from collections.abc import Iterable

FOLDERS = ("Custom Data", "Resources/default data")
UNKNOWN_FT = 60000  # the data writes 99,900 ft for a sector altitude it does not have (Pyongyang)
FILES = ("earth_fix.dat", "earth_nav.dat", "earth_hold.dat", "earth_msa.dat", "earth_mora.dat")
CACHE = PROJECT_DIR / "data" / "navfix-v2.pickle"
# A minimum sector altitude is published round a point: the airport, a runway, a navaid or a waypoint.
MSA_AIRPORT, MSA_RUNWAY = "1", "10"
MSA_CENTRE_WITHIN_NM = 30  # a navaid or waypoint further from the airport than this is not the one meant
# A position is counted in every sector within so many miles of it, and so many degrees to either side. Round an
# airport or a runway the point the sectors are drawn from is known to a mile or two only (it is taken at the
# airport's centre). A navaid or a waypoint is where the data says it is, and what is left is the bearing: the sectors
# are drawn with the station's own magnetic variation, read here as the one where the aircraft is.
MSA_NEAR_NM, MSA_BEARING_DEG = 2.5, 5
MSA_NAVAID_NEAR_NM, MSA_NAVAID_BEARING_DEG = 1.0, 3


@dataclass
class Hold:
    fix: str
    area: str  # airport ident for terminal holds, ENRT otherwise
    inbound_course: float  # magnetic
    turn: str  # "L" or "R"
    leg_minutes: float
    min_ft: int
    max_ft: int
    speed_kt: int


@dataclass
class NavFix:
    fixes: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    holds: dict[str, list[Hold]] = field(default_factory=dict)
    msa: dict[str, int] = field(default_factory=dict)  # airport -> highest sector altitude, feet
    # airport -> what is published round each point: (kind of point, its name, ((from bearing, feet, miles), ...)).
    # A sector runs clockwise from its bearing to the next one's; the bearings are magnetic, toward the point.
    sectors: dict[str, list[tuple[str, str, tuple[tuple[int, int, int], ...]]]] = field(default_factory=dict)
    mora: dict[tuple[int, int], int] = field(default_factory=dict)  # (lat, lon) of a cell's south-west corner -> feet

    # ---- lookups ------------------------------------------------------------

    def position(self, ident: str, lat: float, lon: float, within_nm: float = 400) -> tuple[float, float] | None:
        """The waypoint or navaid with this name nearest to a position."""
        options = self.fixes.get(ident.upper())
        if not options:
            return None
        best = min(options, key=lambda p: distance_nm(lat, lon, *p))
        return best if distance_nm(lat, lon, *best) <= within_nm else None

    def hold(self, ident: str, airport: str | None = None, level_ft: float | None = None) -> Hold | None:
        """The published hold at a fix: the airport's own if there is one, and the one that fits the level."""
        options = self.holds.get(ident.upper(), [])
        if not options:
            return None

        def rank(hold: Hold) -> tuple:
            fits = level_ft is None or hold.min_ft <= level_ft <= (hold.max_ft or 99999)  # allowed(zero): 0 is no upper limit
            return (hold.area != airport, not fits, hold.min_ft)

        return min(options, key=rank)

    def airport_safe_ft(self, airport: str) -> int | None:
        """The highest minimum sector altitude within 25 NM of the airport."""
        feet = self.msa.get(airport.upper())
        return feet if feet is not None and feet < UNKNOWN_FT else None

    def sector_safe_ft(
        self,
        airport: str,
        centre: tuple[float, float],
        points: Iterable[tuple[float, float]],
        variation: float = 0.0,
        margin: bool = True,
    ) -> int | None:
        """The minimum sector altitude that holds at every one of these positions: the highest of the sectors they
        are in. `centre` is the airport, `variation` magnetic minus true where the aircraft is. With a margin, a
        position near the edge of a sector is counted in the one next to it as well; without, it is in one sector.

        An airport can have several published, round different points and cut into different sectors: each holds
        on its own, so a position has the lowest of those that cover it. None when one of the positions is covered
        by nothing published, or none is: the caller then has only the highest altitude round the airport.

        The circle is drawn round a navaid a mile or two from the airport's centre, and the engine counts its 25
        miles from the centre: a circle is taken to reach as far beyond its radius as its point lies from the
        centre, up to `MSA_NEAR_NM`, so that the two cover the same ground. Every sector altitude clears the terrain
        for four or five miles beyond its edge."""
        published = []
        for kind, name, sectors in self.sectors.get(airport.upper(), []):
            if kind in (MSA_AIRPORT, MSA_RUNWAY):
                published.append((centre, sectors, 0.0, MSA_NEAR_NM, MSA_BEARING_DEG))
                continue
            where = self.position(name, *centre, MSA_CENTRE_WITHIN_NM)
            if where:
                reach = min(distance_nm(*where, *centre), MSA_NEAR_NM)
                published.append((where, sectors, reach, MSA_NAVAID_NEAR_NM, MSA_NAVAID_BEARING_DEG))
        highest = None
        for point in points:
            covering = []
            for where, sectors, reach, near_nm, either_side_deg in published:
                miles = distance_nm(*point, *where)
                if miles > max(radius for _, _, radius in sectors) + reach:
                    continue
                if not margin:
                    spread = 0.0
                elif miles <= near_nm:
                    spread = 180.0
                else:
                    spread = either_side_deg + math.degrees(math.asin(near_nm / miles))
                toward = (bearing(*point, *where) + variation) % 360
                if (feet := max(_sectors_at(sectors, toward, spread))) < UNKNOWN_FT:
                    covering.append(feet)
            if not covering:
                return None
            highest = max(highest or 0, min(covering))
        return highest

    def grid_safe_ft(self, lat: float, lon: float) -> int | None:
        """The minimum off-route altitude of the one-degree cell containing a position."""
        return self.mora.get((math.floor(lat), math.floor(lon)))


# ---- parsing ----------------------------------------------------------------


def parse_fixes(fix_lines: list, nav_lines: list) -> dict[str, list[tuple[float, float]]]:
    fixes: dict[str, list[tuple[float, float]]] = {}
    for line in fix_lines:
        try:
            t = line.split(None, 3)
            if len(t) >= 3:
                try:
                    fixes.setdefault(t[2], []).append((float(t[0]), float(t[1])))
                except ValueError:
                    continue
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    for line in nav_lines:
        try:
            t = line.split(None, 8)
            # NDB (2), VOR (3) and DME (12, 13) rows carry the ident in the eighth column.
            if len(t) >= 8 and t[0] in ("2", "3", "12", "13"):
                try:
                    point = (float(t[1]), float(t[2]))
                except ValueError:
                    continue
                if point not in fixes.setdefault(t[7], []):
                    fixes[t[7]].append(point)
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    return fixes


def parse_holds(lines: list) -> dict[str, list[Hold]]:
    holds: dict[str, list[Hold]] = {}
    for line in lines:
        try:
            t = line.split()
            if len(t) < 11 or t[7] not in ("L", "R"):
                continue
            try:
                hold = Hold(
                    t[0], t[2], float(t[4]), t[7], float(t[5]) or 1.0, int(float(t[8])), int(float(t[9])), int(float(t[10]))
                )
            except ValueError:
                continue
            holds.setdefault(t[0], []).append(hold)
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    return holds


def _sectors_at(sectors: tuple, toward: float, spread: float) -> list[int]:
    """The altitudes of the sectors a bearing toward the point lies in, give or take `spread` degrees."""
    if len(sectors) == 1 or spread >= 180:
        return [feet for _, feet, _ in sectors]
    found = []
    for index, (start, feet, _) in enumerate(sectors):
        width = (sectors[(index + 1) % len(sectors)][0] - start) % 360 or 360
        # In the sector, or within the spread of one of its two edges.
        inside = (toward - start) % 360 < width
        near_edge = min((toward - start) % 360, (start - toward) % 360, abs((toward - start - width + 180) % 360 - 180))
        if inside or near_edge <= spread:
            found.append(feet)
    return found or [feet for _, feet, _ in sectors]


def parse_msa_sectors(lines: list) -> dict[str, list[tuple[str, str, tuple[tuple[int, int, int], ...]]]]:
    """Every minimum sector altitude published for an airport, with its sectors."""
    published: dict[str, list] = {}
    for line in lines:
        try:
            t = line.split()
            if len(t) < 8 or t[4] != "M":
                continue
            sectors = []
            for index in range(5, len(t) - 2, 3):
                start, altitude, radius = t[index : index + 3]
                if start == "000" and altitude == "000":
                    break
                sectors.append((int(start) % 360, int(altitude) * 100, int(radius)))
            if sectors and all(radius > 0 for _, _, radius in sectors):
                published.setdefault(t[3], []).append((t[0], t[1], tuple(sectors)))
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    return published


def parse_msa(lines: list) -> dict[str, int]:
    msa: dict[str, int] = {}
    for line in lines:
        try:
            t = line.split()
            if len(t) < 8 or t[4] != "M":
                continue
            sectors = t[5:]
            altitudes = []
            for index in range(0, len(sectors) - 2, 3):
                bearing, altitude, radius = sectors[index : index + 3]
                if bearing == "000" and altitude == "000":
                    break
                if altitude.isdigit():
                    altitudes.append(int(altitude) * 100)
            if altitudes:
                msa[t[3]] = max(msa.get(t[3], 0), max(altitudes))
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    return msa


def parse_mora(lines: list) -> dict[tuple[int, int], int]:
    mora: dict[tuple[int, int], int] = {}
    for line in lines:
        try:
            t = line.split()
            if len(t) < 3 or t[0][0] not in "+-" or t[1][0] not in "+-":
                continue
            try:
                lat, lon = int(t[0]), int(t[1])
            except ValueError:
                continue
            for offset, value in enumerate(t[2:32]):
                if value.isdigit():
                    mora[(lat, lon + offset)] = int(value) * 100  # allowed(longitude): cells of one row
        except (ValueError, IndexError, KeyError, OverflowError):
            continue  # a malformed row is skipped, not fatal
    return mora


def _find(root: Path, name: str) -> Path | None:
    return next((root / folder / name for folder in FOLDERS if (root / folder / name).exists()), None)


def _lines(path: Path | None) -> list[str]:
    return path.read_text(encoding="utf-8", errors="ignore").splitlines() if path else []


def open_navfix(xplane_root: Path | None, cache: Path | None = None) -> NavFix:
    cache = cache or CACHE
    if xplane_root is None:
        return NavFix()
    paths = {name: _find(xplane_root, name) for name in FILES}
    stamp = "|".join(f"{p}:{p.stat().st_size}:{int(p.stat().st_mtime)}" if p else "-" for p in paths.values())
    data = cached.load(cache, stamp, NavFix, Hold)
    if data is not None:
        return data
    data = NavFix(
        fixes=parse_fixes(_lines(paths["earth_fix.dat"]), _lines(paths["earth_nav.dat"])),
        holds=parse_holds(_lines(paths["earth_hold.dat"])),
        msa=parse_msa(_lines(paths["earth_msa.dat"])),
        sectors=parse_msa_sectors(_lines(paths["earth_msa.dat"])),
        mora=parse_mora(_lines(paths["earth_mora.dat"])),
    )
    cached.save(cache, stamp, data)
    return data
