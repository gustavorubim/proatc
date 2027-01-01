"""Flight plans from files: X-Plane's own `.fms` plans, as Navigraph Charts, SimBrief, Little Navmap and the sim save them.

They are kept in the sim's `Output/FMS plans`, where the aircraft reads them from. The format is Laminar's "v11":

    I
    1100 Version
    CYCLE 2612
    ADEP KCUB
    DEPRWY RW13
    ADES KRDU
    DESRWY RW05L
    STAR ALDAN2
    NUMENR 3
    1 KCUB ADEP 0.0 33.970470 -80.995247
    11 FOVUS J1 0.0 34.1 -79.9        kind, name, the airway to it (DRCT: none), feet, latitude, longitude
    1 KRDU ADES 435.0 35.877640 -78.787476

It has no callsign, no alternate and no cruise level. Some planners write the level beside every waypoint, others 0: where
it is not there the pilot is asked, since without it a flight is climbed to the wrong level.

A file is another program's: one that is cut short, too large or not a plan is refused with the reason (`PlanError`), in
words that do not name it, since they are written to the journal. Nothing in the sim's folder is ever written.
"""

from __future__ import annotations

import hashlib
import math
import re
import stat
import threading
import time
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from .airways import coordinate
from .flightplan import HIGHEST_CRUISE_FT, LOWEST_CRUISE_FT, FlightPlan, PlanError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .airways import Airways
    from .navfix import NavFix

FOLDER = Path("Output") / "FMS plans"
MAX_BYTES = 500_000  # a plan round the world is a few tens of kilobytes
MAX_POINTS = 600
MOST_LISTED = 200  # of the plans in the folder, the newest
MOST_CHOSEN = 10  # files from elsewhere that are kept in the list
LOOK_AGAIN_S = 2.0  # how often it is looked whether the plan in use was saved again
NEAR_NM = 30  # a waypoint of the sim's data this near to where the file has one of the same name is the same one

AIRPORT, BY_POSITION = 1, (13, 28)  # the kinds of waypoint that matter here: 28 (13 before it) has a position for a name
IDENT = re.compile(r"[A-Z0-9]{2,7}")
NAME = re.compile(r"[A-Z0-9]{1,8}")
PROCEDURE = re.compile(r"(?!NONE$|NULL$)[A-Z0-9-]{2,8}")
TRANSITION = re.compile(r"(?!NONE$|NULL$|ALL$|RW\d)[A-Z0-9]{2,5}")
RUNWAY = re.compile(r"(?:RW)?(\d{1,2})([LRCT]?)B?")
CYCLE = re.compile(r"\d{4}")


@dataclass(frozen=True)
class Point:
    kind: int
    name: str
    via: str
    feet: float
    lat: float
    lon: float


def _point(words: list[str]) -> Point:
    try:
        kind, feet, lat, lon = int(words[0]), float(words[3]), float(words[4]), float(words[5])
    except (ValueError, IndexError):
        raise PlanError("a waypoint in it cannot be read.") from None
    if not (math.isfinite(feet) and abs(lat) <= 90 and abs(lon) <= 180):  # not a number is not in range either
        raise PlanError("a waypoint in it is nowhere on earth.")
    return Point(kind, words[1].upper(), words[2].upper(), feet, lat, lon)


def _take(pattern: re.Pattern, written: str | None) -> str | None:
    return written.upper() if written and pattern.fullmatch(written.upper()) else None


def _runway(written: str | None) -> str | None:
    found = RUNWAY.fullmatch((written or "").upper())
    return found[1].zfill(2) + found[2] if found and 1 <= int(found[1]) <= 36 else None


def position_name(lat: float, lon: float) -> str:
    """A position as it is filed, to the minute: 53N020W, 5230N02000W."""

    def part(degrees: float, width: int, letters: str) -> tuple[str, str, str]:
        whole, minutes = divmod(round(abs(degrees) * 60), 60)
        return f"{whole:0{width}d}", f"{minutes:02d}", letters[degrees < 0]

    (north, north_minutes, ns), (east, east_minutes, ew) = part(lat, 2, "NS"), part(lon, 3, "EW")
    if north_minutes == east_minutes == "00":
        return f"{north}{ns}{east}{ew}"
    return f"{north}{north_minutes}{ns}{east}{east_minutes}{ew}"


def _filed(point: Point, navfix: NavFix | None) -> str:
    """A waypoint as a word of the route. One without a name of its own (an ocean position such as 5150N, a bearing and
    distance from a beacon such as FAK237020) goes by its position, whatever kind the planner wrote that it is."""
    if point.kind in BY_POSITION or not NAME.fullmatch(point.name):
        return position_name(point.lat, point.lon)
    if point.name.isalpha() or point.kind == AIRPORT or navfix is None or coordinate(point.name):
        return point.name
    return point.name if navfix.position(point.name, point.lat, point.lon, NEAR_NM) else position_name(point.lat, point.lon)


def _in_order(names: list[str], path: list[str]) -> bool:
    """Whether `path` passes all the names, one after another."""
    rest = iter(path)
    return all(name in rest for name in names)


def _route(points: list[Point], airways: Airways | None, navfix: NavFix | None, onto: str | None = None) -> list[str]:
    """The waypoints as a route is filed: an airway and where it is left, for the waypoints along it. An airway that the
    sim's data does not have, or that runs another way there, is left out, and its waypoints stay. `onto`: the waypoint the
    departure leads to, from which the first airway may run."""
    names = [_filed(point, navfix) for point in points]
    route = [onto] if onto else []
    at = 1 if onto and names[:1] == [onto] else 0
    while at < len(points):
        via, to = points[at].via, at
        if via in ("DRCT", "DCT", "") or not route:
            route.append(names[at])
            at += 1
            continue
        while to + 1 < len(points) and points[to + 1].via == via:
            to += 1
        along = names[at : to + 1]
        path = airways.between(via, route[-1], along[-1]) if airways is not None else along
        route += [via, along[-1]] if path and _in_order(along, path) else along
        at = to + 1
    return route


def _cruise(points: list[Point]) -> int | None:
    """The cruise level, where the planner wrote it beside the waypoints: the highest that more than one of them has. A
    single level is as likely a limit of a procedure."""
    levels = Counter(round(point.feet / 100) * 100 for point in points if point.feet >= LOWEST_CRUISE_FT)
    held = [level for level, times in levels.items() if (times > 1 or len(points) == 1) and level <= HIGHEST_CRUISE_FT]
    return max(held, default=None)


def read(text: str, airways: Airways | None = None, navfix: NavFix | None = None) -> FlightPlan:
    """The flight plan in a `.fms` file. Raises PlanError with the reason when it is none."""
    lines = [words for line in text.lstrip("\ufeff").splitlines() if (words := line.split())]
    if (
        len(lines) < 2
        or lines[0][0].upper() not in ("I", "A")
        or len(lines[0]) > 1
        or lines[1][1:2] not in (["Version"], ["version"])
    ):
        raise PlanError("it is not an X-Plane flight plan.")
    if lines[1][0] != "1100":
        raise PlanError("it is in X-Plane's old format. Export it again for X-Plane 11 or 12.")
    said: dict[str, str] = {}
    points: list[Point] = []
    for words in lines[2:]:
        if words[0].isdecimal():
            points.append(_point(words))
            if len(points) > MAX_POINTS:
                raise PlanError("it has more waypoints than a flight plan.")
        elif len(words) > 1:
            said.setdefault(words[0].upper(), words[1])
    ends = {point.via: point.name for point in points if point.via in ("ADEP", "ADES")}
    origin, destination = (_take(IDENT, said.get(end) or ends.get(end)) for end in ("ADEP", "ADES"))
    if destination is None:
        raise PlanError("it names no destination airport.")
    count = said.get("NUMENR", "")
    if count.isdecimal() and len(count) < 6 and len(points) < int(count) - 2:  # planners count the two airports, or not
        raise PlanError("the end of it is missing.")
    between = [point for point in points if point.via not in ("ADEP", "ADES")]
    sid, star = _take(PROCEDURE, said.get("SID")), _take(PROCEDURE, said.get("STAR"))
    onto, off = (_take(TRANSITION, said.get(name)) for name in ("SIDTRANS", "STARTRANS"))
    route = _route(between, airways, navfix, onto if sid else None)
    if star and off and route[-1:] != [off]:
        route.append(off)
    return FlightPlan(
        origin=origin,
        destination=destination,
        route=[*([sid] if sid else []), *route, *([star] if star else [])],
        cruise_ft=_cruise(between),
        sid=sid,
        star=star,
        departure_runway=_runway(said.get("DEPRWY")),
        arrival_runway=_runway(said.get("DESRWY")),
        source="file",
        airac=_take(CYCLE, said.get("CYCLE")),
    )


# ---- the files ----------------------------------------------------------------------------


Stamp = tuple[int, int]


def _stamp(path: Path) -> Stamp:
    """When a file was saved and how long it is. Raises OSError when it is not there, or is not a file."""
    found = path.stat()
    if not stat.S_ISREG(found.st_mode):
        raise OSError("not a file")
    return found.st_mtime_ns, found.st_size


def _name(path: Path) -> str:
    """What a file is called elsewhere than on this computer: nothing of where it is."""
    return hashlib.sha256(str(path).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _text(path: Path, size: int) -> str:
    if size > MAX_BYTES:
        raise PlanError("it is too large to be a flight plan.")
    try:
        with open(path, "rb") as file:
            return file.read(MAX_BYTES + 1).decode("utf-8", "replace")
    except OSError:
        raise PlanError("it could not be opened.") from None


def _content(path: Path, stamp: Stamp) -> str:
    """What is in a file, to tell whether it is still the same; empty when it cannot be read."""
    try:
        return _text(path, stamp[1])
    except PlanError:
        return ""


def _looks_like_one(path: Path) -> bool:
    """A plan saved with no `.fms` at the end of its name, as happens with Navigraph Charts, has its first lines."""
    try:
        with open(path, "rb") as file:
            return file.read(40).split()[1:3] == [b"1100", b"Version"]
    except OSError:
        return False


class PlanFiles:
    """The plans there are to choose from, and the one in use. Used from the threads of every window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._read: dict[Path, tuple[Stamp, FlightPlan | PlanError]] = {}
        self._chosen: list[Path] = []  # from elsewhere, by the person at the computer; the last one first
        self._used: tuple[Path, Stamp, str] | None = None  # the file, when it was saved and what was in it
        self._looked: tuple[float, dict | None] = (-math.inf, None)

    def _in_folder(self, root: Path | None) -> Iterator[tuple[Path, Stamp]]:
        try:
            found = list((Path(root) / FOLDER).iterdir()) if root else []
        except OSError:
            return
        for path in found:
            try:
                stamp = _stamp(path)
            except OSError:
                continue  # a folder, or gone since
            if path.suffix.lower() == ".fms" or (not path.suffix and _looks_like_one(path)):
                yield path, stamp

    def _plan(self, path: Path, stamp: Stamp, airways: Airways | None, navfix: NavFix | None) -> FlightPlan | PlanError:
        with self._lock:
            kept = self._read.get(path)
        if kept and kept[0] == stamp:
            return kept[1]
        try:
            plan: FlightPlan | PlanError = read(_text(path, stamp[1]), airways, navfix)
        except PlanError as error:
            plan = error
        with self._lock:
            self._read[path] = (stamp, plan)
        return plan

    def choose(self, path: Path) -> str:
        """Add a file from anywhere on the computer to the list. Returns its name in it."""
        try:
            _stamp(path)
        except (OSError, ValueError):
            raise PlanError("That file could not be opened.") from None
        with self._lock:
            self._chosen = [path, *(other for other in self._chosen if other != path)][:MOST_CHOSEN]
        return _name(path)

    def listed(
        self, root: Path | None, airways: Airways | None, navfix: NavFix | None, elsewhere: bool
    ) -> tuple[list[tuple[str, str, float, FlightPlan | PlanError]], int]:
        """([(name in the list, file name, when it was saved, the plan or why it is none)], how many more there are), the
        newest first. `elsewhere`: with the files chosen from other folders, which are for the computer's window only."""
        found = dict(self._in_folder(root))
        if elsewhere:
            with self._lock:
                chosen = list(self._chosen)
            for path in chosen:
                try:
                    found.setdefault(path, _stamp(path))
                except OSError:
                    continue
        newest = sorted(found.items(), key=lambda each: (-each[1][0], each[0].name))
        shown = [
            (_name(path), path.name[:120], stamp[0] / 1e9, self._plan(path, stamp, airways, navfix))
            for path, stamp in newest[:MOST_LISTED]
        ]
        with self._lock:
            self._read = {path: kept for path, kept in self._read.items() if path in found}
        return shown, max(0, len(newest) - MOST_LISTED)

    def open(
        self, name: str, root: Path | None, airways: Airways | None, navfix: NavFix | None, elsewhere: bool
    ) -> tuple[FlightPlan, Path, Stamp]:
        """The plan of one file of the list, as it is now. The one in use may be opened again from any window."""
        paths = [path for path, _ in self._in_folder(root)]
        with self._lock:
            paths += self._chosen if elsewhere else []
            paths += [self._used[0]] if self._used else []
        path = next((path for path in paths if _name(path) == name), None)
        try:
            stamp = _stamp(path) if path else None
        except OSError:
            stamp = None
        if path is None or stamp is None:
            raise PlanError("That plan file is no longer there.")
        plan = self._plan(path, stamp, airways, navfix)
        if isinstance(plan, PlanError):
            raise PlanError(f"That plan file cannot be used: {plan}")
        return replace(plan, route=list(plan.route)), path, stamp

    def use(self, path: Path, stamp: Stamp) -> None:
        """The plan of this file is the flight's from now on."""
        text = _content(path, stamp)
        with self._lock:
            self._used, self._looked = (path, stamp, text), (-math.inf, None)

    def saved_again(self) -> dict | None:
        """The file of the plan in use, when it was saved again since it was loaded, with something else in it."""
        with self._lock:
            used, (looked, found) = self._used, self._looked
        now = time.monotonic()
        if used is None or now - looked < LOOK_AGAIN_S:
            return found
        path, loaded, text = used
        try:
            stamp = _stamp(path)
        except OSError:
            stamp = loaded  # deleted, or being written
        same = stamp == loaded or _content(path, stamp) == text
        found = None if same else {"file": _name(path), "name": path.name[:120], "saved": stamp[0] / 1e9}
        with self._lock:
            if self._used == used:
                self._looked = (now, found)
        return found


# ---- the cruise level the pilot gave for a file --------------------------------------------

REMEMBERED = 100


def remembered_cruise(kept: object, name: str, written: int | None) -> int | None:
    """The cruise level to offer for a file: the one the pilot gave it last, unless the file says another than it did then."""
    given = kept.get(name) if isinstance(kept, dict) else None
    if isinstance(given, list) and len(given) == 2 and given[1] == written and type(given[0]) is int:
        return given[0] if LOWEST_CRUISE_FT <= given[0] <= HIGHEST_CRUISE_FT else written
    return written


def remember_cruise(kept: object, name: str, cruise: int, written: int | None) -> dict:
    others = {each: value for each, value in kept.items() if each != name} if isinstance(kept, dict) else {}
    return dict([*others.items(), (name, [cruise, written])][-REMEMBERED:])
