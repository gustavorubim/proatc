"""What the traffic map can draw under the aircraft, all of it from X-Plane's own files: the ground (terrain.py),
water, borders and airspace. Nothing is downloaded, and nothing is sent anywhere.

Water: `Resources/map data/water/+50-010/+53-002.shp`, one ESRI shapefile of polygons for each one-degree tile
that has land, the sea included and cut at the tile's edges. A tile with no file is open sea.

Borders: `Resources/default data/airspaces/borders.txt`, in the OpenAir format of the airspace file, every
entry of class BRDR: countries, and the states and provinces of the larger ones.

Airspace: the control zones and the class B, C and D airspace the engine already reads (airspace.py).

The map asks for tiles (the ground and the water of one degree by one degree) and for lines (the borders and
the airspace in a box). What is sent is rounded and thinned to what a screen can show.
"""

from __future__ import annotations

import base64
import math
import struct
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .airspace import FOLDERS, POINT, AirspaceIndex
from .terrain import SIZES, Terrain, tile_folder, tile_name

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from typing import Any

    from .airspace import Airspace

WATER = Path("Resources") / "map data" / "water"
OUTLINED = ("B", "C", "D", "CTR")  # the airspace drawn
MOST_TILES = 80  # in one request
MOST_LINES = 600  # borders, and airspaces, in one answer
MOST_POINTS = 4000  # in one polygon or line as sent
WIDEST = 60.0  # degrees of latitude or longitude one request for lines may span


def shapefile_polygons(data: bytes) -> list[list[list[tuple[float, float]]]]:
    """The polygons of an ESRI shapefile: each a list of rings of (lat, lon). Other shapes are left out."""
    found = []
    at = 100  # past the file's header
    while at + 8 <= len(data):
        _, words = struct.unpack_from(">ii", data, at)
        start, stop = at + 8, at + 8 + 2 * words
        at = stop
        if words < 2 or stop > len(data):
            break
        if words < 22 or struct.unpack_from("<i", data, start)[0] not in (5, 15, 25):
            continue  # not a polygon (plain, with heights or with measures): an empty shape, a point, a line
        parts, points = struct.unpack_from("<ii", data, start + 36)
        if parts < 1 or points < 3 or start + 44 + 4 * parts + 16 * points > stop:
            continue
        starts = list(struct.unpack_from(f"<{parts}i", data, start + 44)) + [points]
        flat = struct.unpack_from(f"<{2 * points}d", data, start + 44 + 4 * parts)
        rings = []
        for first, last in zip(starts, starts[1:], strict=False):
            if 0 <= first and first + 3 <= last <= points:
                rings.append([(flat[2 * index + 1], flat[2 * index]) for index in range(first, last)])
        if rings:
            found.append(rings)
    return found


def thinned(points: list[tuple[float, float]], apart: float, closed: bool = False) -> list[tuple[float, float]]:
    """The line with the points left out that are nearer than `apart` degrees to the one kept before them. The
    ends are kept, and a closed ring keeps at least a triangle."""
    if apart <= 0 or len(points) <= (4 if closed else 2):
        return list(points)
    kept = [points[0]]
    for point in points[1:-1]:
        # allowed(longitude): a line that crosses the date line is cut there before it comes here
        if abs(point[0] - kept[-1][0]) >= apart or abs(point[1] - kept[-1][1]) >= apart:
            kept.append(point)
    kept.append(points[-1])
    return kept if len(kept) >= (4 if closed else 2) else list(points)


def flat(points: list[tuple[float, float]], places: int = 4) -> list[float]:
    """Latitudes and longitudes in turn, rounded: four places is eleven metres."""
    out: list[float] = []
    for lat, lon in points[:MOST_POINTS]:
        out += (round(lat, places), round(lon, places))
    return out


@dataclass
class Border:
    name: str
    points: list[tuple[float, float]]
    box: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # south, north, west, east

    def __post_init__(self) -> None:
        lats, lons = [p[0] for p in self.points], [p[1] for p in self.points]
        self.box = (min(lats), max(lats), min(lons), max(lons))


def parse_borders(lines: Iterable[str]) -> list[Border]:
    found: list[Border] = []
    kind: str | None = None
    name = ""
    points: list[tuple[float, float]] = []

    def finish() -> None:
        if kind == "BRDR" and len(points) >= 2:
            found.append(Border(name, list(points)))

    for line in lines:
        tag, _, rest = line.strip().partition(" ")
        if tag == "AC":
            finish()
            kind, name, points = rest.strip().upper(), "", []
        elif tag == "AN":
            name = " ".join(rest.split())
        elif tag == "DP":
            match = POINT.search(rest)
            if match:
                d1, m1, s1, ns, d2, m2, s2, ew = match.groups()
                lat = (int(d1) + int(m1) / 60 + float(s1) / 3600) * (1 if ns == "N" else -1)
                lon = (int(d2) + int(m2) / 60 + float(s2) / 3600) * (1 if ew == "E" else -1)
                if points and abs(lon - points[-1][1]) > 180:  # allowed(longitude): this is the look for the line
                    finish()  # across the date line: two lines, not one drawn round the world
                    points = []
                points.append((lat, lon))
    finish()
    return found


def stretches(points: list[tuple[float, float]], south: float, north: float, west: float, east: float) -> list[list]:
    """The parts of a line that reach into a box, each from the point before it comes in to the one after it
    leaves: a border is thousands of miles long, and the map shows a few hundred."""
    runs: list[list] = []
    run: list[tuple[float, float]] = []
    for a, b in zip(points, points[1:], strict=False):
        if min(a[0], b[0]) <= north and max(a[0], b[0]) >= south and min(a[1], b[1]) <= east and max(a[1], b[1]) >= west:
            if not run:
                run.append(a)
            run.append(b)
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    return runs


def _overlaps(box: tuple[float, float, float, float], south: float, north: float, west: float, east: float) -> bool:
    return box[0] <= north and box[1] >= south and box[2] <= east and box[3] >= west


@dataclass
class MapData:
    """The map's layers for one X-Plane. Safe to ask from several threads."""

    root: Path | None
    airspace: AirspaceIndex | None = None
    terrain: Terrain | None = None
    _borders: list[Border] | None = None
    _has: dict[str, bool] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if self.terrain is None:
            self.terrain = Terrain(self.root)

    # ---- what there is -------------------------------------------------------------------------------------------

    def has(self) -> dict[str, bool]:
        """Which layers this X-Plane can supply: the map offers only those."""
        if self._has is None:
            root = self.root
            assert self.terrain is not None, "made with the data (__post_init__)"
            self._has = {
                "terrain": bool(self.terrain.folders()),
                "water": bool(root and (root / WATER).is_dir()),
                "borders": self._borders_path() is not None,
                "airspace": bool(self.airspace and self.airspace.spaces),
            }
        return dict(self._has)

    # ---- tiles ---------------------------------------------------------------------------------------------------

    def water(self, lat: int, lon: int) -> list | None:
        """The polygons of water in one tile; [] for a tile with none; None for a tile of open sea (no file)."""
        if self.root is None or not (self.root / WATER).is_dir():
            return []
        path = self.root / WATER / tile_folder(lat, lon) / f"{tile_name(lat, lon)}.shp"
        try:
            return shapefile_polygons(path.read_bytes())
        except FileNotFoundError:
            return None
        except (OSError, struct.error, ValueError):
            return []

    def tile(self, lat: int, lon: int, size: int, terrain: bool, water: bool) -> dict:
        """One tile for the map: its picture of the ground as a PNG in a data URL, and its water as polygons."""
        size = min(SIZES, key=lambda one: (one < size, abs(one - size)))
        answer: dict = {"type": "map_tile", "lat": lat, "lon": lon, "size": size, "terrain": terrain, "image": None,
                        "water": None}  # fmt: skip
        polygons = self.water(lat, lon) if -90 <= lat < 90 and -180 <= lon < 180 else []
        if terrain:
            assert self.terrain is not None, "made with the data (__post_init__)"
            picture = self.terrain.picture(lat, lon, size, polygons or None)
            if picture is not None:
                answer["image"] = "data:image/png;base64," + base64.b64encode(picture).decode("ascii")
        if water:
            if polygons is None:
                answer["water"] = "sea"
            else:
                apart = 1.0 / (2 * size)  # half a pixel of the tile's picture
                answer["water"] = [[flat(thinned(ring, apart, closed=True)) for ring in rings] for rings in polygons]
        return answer

    # ---- lines ---------------------------------------------------------------------------------------------------

    def _borders_path(self) -> Path | None:
        if self.root is None:
            return None
        for folder in FOLDERS:
            path = self.root / folder / "airspaces" / "borders.txt"
            if path.is_file():
                return path
        return None

    def borders(self) -> list[Border]:
        with self._lock:
            if self._borders is None:
                path = self._borders_path()
                if path is None:
                    self._borders = []
                    return self._borders
                try:
                    with open(path, encoding="utf-8", errors="ignore") as handle:
                        self._borders = parse_borders(handle)
                except (OSError, ValueError):
                    self._borders = []
            return self._borders

    def lines(self, south: float, west: float, north: float, east: float, borders: bool, airspace: bool) -> dict:
        """The borders and the airspace that reach into a box, thinned to what a map this wide can show."""
        south, north = max(min(south, north), -90.0), min(max(south, north), 90.0)
        north = min(north, south + WIDEST)
        east = min(east, west + WIDEST) if east >= west else east  # a box over the date line is asked for as two
        apart = max(north - south, east - west) / 1500  # a pixel or so of a map this wide
        answer: dict = {"type": "map_lines", "box": [round(v, 3) for v in (south, west, north, east)], "borders": None,
                        "airspace": None}  # fmt: skip
        if borders:
            found: list[dict] = []
            for one in self.borders():
                if _overlaps(one.box, south, north, west, east):
                    for run in stretches(one.points, south, north, west, east):
                        found.append({"name": one.name, "points": flat(thinned(run, apart))})
            answer["borders"] = found[:MOST_LINES]
        if airspace and self.airspace is not None:
            seen: set[int] = set()
            spaces: list[Airspace] = []
            for lat in range(math.floor(south), math.floor(north) + 1):
                for lon in range(math.floor(west), math.floor(east) + 1):
                    for space in self.airspace.near(lat + 0.5, lon + 0.5):
                        if id(space) in seen or space.kind not in OUTLINED:
                            continue
                        seen.add(id(space))
                        if _overlaps(space.box, south, north, west, east):
                            spaces.append(space)
            spaces.sort(key=lambda space: -space.area)  # the small ones drawn last, on top
            answer["airspace"] = [
                {**space.describe(), "points": flat(thinned(space.points, apart, closed=True))} for space in spaces[:MOST_LINES]
            ]
        return answer


# ---- answering the map ------------------------------------------------------------------------------------------


def tile_jobs(command: dict) -> list[tuple]:
    """The tiles a `map_tiles` command asks for, as jobs: the nearest to the middle of the view come first in it."""
    size, terrain, water = command.get("size"), bool(command.get("terrain")), bool(command.get("water"))
    size = size if isinstance(size, int) and not isinstance(size, bool) else SIZES[-2]
    jobs: list[tuple] = []
    if not (terrain or water):
        return jobs
    for one in (command.get("tiles") or [])[:MOST_TILES]:
        if not (isinstance(one, list) and len(one) == 2 and all(isinstance(v, int) and not isinstance(v, bool) for v in one)):
            continue
        lat, lon = one
        if -90 <= lat < 90 and -180 <= lon < 180:
            jobs.append(("tile", lat, lon, size, terrain, water))
    return jobs


def line_jobs(command: dict) -> list[tuple]:
    box, borders, airspace = command.get("box"), bool(command.get("borders")), bool(command.get("airspace"))
    if not isinstance(box, list) or len(box) != 4 or not (borders or airspace):
        return []
    if not all(isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) for v in box):
        return []
    south, west, north, east = (float(v) for v in box)
    if not (-90 <= south <= 90 and -90 <= north <= 90 and -360 <= west <= 360 and -360 <= east <= 360):
        return []
    return [("lines", south, west, north, east, borders, airspace)]


def nothing(job: tuple) -> dict:
    """The answer to a request that could not be made: what was asked for, with nothing in it."""
    if job[0] == "tile":
        _, lat, lon, size, terrain, water = job
        return {"type": "map_tile", "lat": lat, "lon": lon, "size": size, "terrain": terrain, "image": None,
                "water": [] if water else None}  # fmt: skip
    _, south, west, north, east, borders, airspace = job
    return {"type": "map_lines", "box": [south, west, north, east], "borders": [] if borders else None,
            "airspace": [] if airspace else None}  # fmt: skip


class MapWorker:
    """Answers the map's requests on a thread of its own, so that unpacking scenery never holds up the radio.
    A new request from a window replaces what that window was still waiting for: the map has moved on."""

    def __init__(self) -> None:
        self._waiting: dict[tuple, tuple[list, MapData, object]] = {}  # (who, what) -> (jobs, the data, how to answer)
        self._wake = threading.Condition()
        self._thread: threading.Thread | None = None

    def ask(self, who: Any, what: str, jobs: list[tuple], data: MapData, send: Callable) -> None:
        with self._wake:
            self._waiting.pop((who, what), None)
            if jobs:
                self._waiting[(who, what)] = (list(jobs), data, send)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="app-map", daemon=True)
                self._thread.start()
            self._wake.notify()

    def forget(self, who: Any) -> None:
        """A window that has closed is owed nothing."""
        with self._wake:
            for key in [key for key in self._waiting if key[0] is who]:
                del self._waiting[key]

    def idle(self) -> bool:
        with self._wake:
            return not self._waiting

    def _next(self) -> tuple:
        with self._wake:
            while not self._waiting:
                self._wake.wait()
            key = next(iter(self._waiting))  # the request that has waited longest
            jobs, data, send = self._waiting.pop(key)
            job = jobs.pop(0)
            if jobs:
                self._waiting[key] = (jobs, data, send)  # at the back: every window gets its turn
            return key, job, data, send

    def _run(self) -> None:
        while True:
            key, job, data, send = self._next()
            try:
                answer = data.tile(*job[1:]) if job[0] == "tile" else data.lines(*job[1:])
            except Exception:  # one tile that cannot be made must not end the map, nor be asked for again and again
                answer = nothing(job)
            try:
                delivered = send(answer)
            except Exception:
                delivered = False
            if delivered is False:
                with self._wake:
                    self._waiting.pop(key, None)  # nobody is reading: the rest is not made
