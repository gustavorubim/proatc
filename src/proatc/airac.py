"""Which AIRAC cycle the sim's navigation data is from, whether that cycle is the one in force, and whether the
flight plan was made on the same one.

Navigation data changes on the same day everywhere, every 28 days, on dates fixed years ahead (ICAO Annex 15):
the cycle in force on a day follows from the calendar, with nothing to download. A cycle is named by its year and
its number in that year: 2612 is the twelfth of 2026.

The sim's cycle is read from the header of the file the waypoints are read from (navfix.py): `earth_fix.dat` in
`Custom Data` (a provider's update, which replaces X-Plane's own data) or else in `Resources/default data` (what
came with X-Plane, which stays at one cycle for the life of the version). The controllers and the aircraft's FMS
read the same files, so old data is not a fault between them. It is one between the sim and a flight plan made
on another cycle, which can name a waypoint or an arrival the sim does not have: that is what is warned about.

X-Plane can load two more files from `Custom Data` that Pro ATC does not read (`FAACIFP18`, the FAA's procedures
for the United States, and `earth_424.dat`, a whole database): with one of them there, the FMS can have
procedures the controllers do not, and that is said.

The FAA's file is free, and it cannot bring older data up to date. X-Plane merges it only with data of its own
cycle; with one of another cycle it stops while starting ("Loading navigational data failed: Cycle mismatch between
earth_fix.dat (2406) and FAACIFP18 (2604)"), and the FAA publishes only the cycle in force and the next one. So a
file of another cycle found there is a fault, and the way out is said: delete it.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from .navfix import FOLDERS
from .system_check import item

if TYPE_CHECKING:
    from .flightplan import FlightPlan

DAYS = 28
EPOCH = date(2026, 1, 22)  # the day cycle 2601 took effect; every cycle starts a whole number of cycles from it
HEADER = re.compile(r"data cycle (\d{4})\b")
PROVIDER = re.compile(r"Copyright \(c\) \d{4} ([^,.\n]+)")
FAA_HEADER = re.compile(r"HDR01.{30}(\d{4})")  # the first record of the FAA's file: its cycle is in columns 36 to 39
NOT_READ = ("earth_424.dat", "FAACIFP18")  # what X-Plane loads from Custom Data and Pro ATC does not
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")  # fmt: skip
FIX = (
    "For current data, install a navigation data update in X-Plane's Custom Data folder (Navigraph and others publish "
    "one every 28 days). Or plan your flights on the cycle the sim has. The FAA's free file of United States "
    "procedures (FAACIFP18) cannot be used for this: X-Plane accepts it only beside data of the same cycle, and does "
    "not start with one of another."
)
FAA_FIX = (
    "Delete the file FAACIFP18 from X-Plane's Custom Data folder. X-Plane then loads the rest of its navigation data "
    "as before. The FAA's file can be used only beside data of its own cycle."
)


@dataclass(frozen=True)
class Cycle:
    ident: str  # "2612"
    start: date

    @property
    def end(self) -> date:
        """The last day it is in force."""
        return self.start + timedelta(days=DAYS - 1)


@dataclass(frozen=True)
class NavData:
    cycle: str  # "2612"; empty when the file does not say
    folder: str  # "Custom Data" or "Resources/default data"
    provider: str = ""  # "Navigraph"; empty when the file does not say
    also: tuple[str, ...] = ()  # files X-Plane loads as well and Pro ATC does not read
    faa: str = ""  # the cycle of Custom Data/FAACIFP18; empty when there is no such file, or it does not say

    @property
    def refused(self) -> bool:
        """X-Plane does not load this data: the FAA's file is from another cycle than the rest."""
        return bool(self.faa and self.cycle and self.faa != self.cycle and "earth_424.dat" not in self.also)

    @property
    def custom(self) -> bool:
        return self.folder == FOLDERS[0]


def today() -> date:
    return datetime.now(UTC).date()


def on(day: date) -> Cycle:
    """The cycle in force on a day."""
    start = EPOCH + timedelta(days=(day - EPOCH).days // DAYS * DAYS)
    return Cycle(f"{start.year % 100:02d}{(start.timetuple().tm_yday - 1) // DAYS + 1:02d}", start)


def named(ident: str) -> Cycle | None:
    """The cycle of that name; None when there is none (2614: 2026 has thirteen)."""
    if not (len(ident) == 4 and ident.isascii() and ident.isdigit()):
        return None
    year, number = 2000 + int(ident[:2]), int(ident[2:])
    first = on(date(year, 1, 1)).start
    if first.year < year:
        first += timedelta(days=DAYS)
    start = first + timedelta(days=(number - 1) * DAYS)
    return Cycle(ident, start) if number >= 1 and start.year == year else None


def behind(ident: str, day: date) -> int | None:
    """How many cycles a cycle is behind the one in force on a day: 0 for that one, negative for one to come."""
    cycle = named(ident)
    return (on(day).start - cycle.start).days // DAYS if cycle else None


def installed(xplane_root: Path | str | None) -> NavData | None:
    """The navigation data this X-Plane loads, as Pro ATC reads it. None: no X-Plane folder, or no data in it."""
    if not xplane_root:
        return None
    root = Path(xplane_root)
    for folder in FOLDERS:
        path = root / folder / "earth_fix.dat"
        try:
            with path.open(encoding="utf-8", errors="ignore") as file:
                header = "".join(file.readline(600) for _ in range(3))
        except OSError:
            continue
        cycle, provider = HEADER.search(header), PROVIDER.search(header)
        also = tuple(name for name in NOT_READ if (root / FOLDERS[0] / name).is_file())
        faa = _faa_cycle(root / FOLDERS[0] / "FAACIFP18") if "FAACIFP18" in also else ""
        return NavData(cycle.group(1) if cycle else "", folder, provider.group(1).strip() if provider else "", also, faa)
    return None


def _faa_cycle(path: Path) -> str:
    """The cycle the FAA's file says it is, from its first record; empty when it does not say."""
    try:
        with path.open(encoding="ascii", errors="ignore") as file:
            found = FAA_HEADER.match(file.readline(200))
    except OSError:
        return ""
    return found.group(1) if found else ""


def day_text(day: date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]} {day.year}"


def _where(nav: NavData) -> str:
    if not nav.custom:
        return "the data that came with X-Plane"
    return f"from X-Plane's Custom Data folder ({nav.provider})" if nav.provider else "from X-Plane's Custom Data folder"


def _also(nav: NavData) -> str:
    if "earth_424.dat" in nav.also:
        return (" X-Plane loads Custom Data/earth_424.dat in place of these files, and Pro ATC does not read it: the "
                "aircraft's FMS can have waypoints and procedures the controllers do not.")  # fmt: skip
    if "FAACIFP18" in nav.also:
        return (" X-Plane also loads Custom Data/FAACIFP18 (the FAA's procedures for the United States), and Pro ATC "
                "does not read it: the aircraft's FMS can have procedures there the controllers do not.")  # fmt: skip
    return ""


def computer_check(nav: NavData | None, day: date | None = None) -> dict | None:
    """The line under "This computer": the cycle, where it is from, and whether it is the one in force. Old data is
    not marked as failed (the sim flies on it as it is); data Pro ATC cannot date, or does not read, is a question."""
    if nav is None:
        return None
    day, label = day or today(), "Navigation data"
    cycle = named(nav.cycle)
    if cycle is None:
        text = f"The sim's navigation data ({_where(nav)}) does not say which AIRAC cycle it is from."
        return item("navdata", label, None, text + _also(nav))
    if nav.refused:
        text = (f"X-Plane will not load its navigation data. Custom Data/FAACIFP18 (the FAA's procedures for the "
                f"United States) is from AIRAC {nav.faa}, and the rest of the data, {_where(nav)}, is from AIRAC "
                f"{nav.cycle}. X-Plane merges the two only when they are from the same cycle: with these it stops "
                'while starting, with "Loading navigational data failed".')  # fmt: skip
        return item("navdata", label, False, text, FAA_FIX)
    late, now = behind(nav.cycle, day), on(day)
    assert late is not None, "the cycle has a name (above), so it can be counted from"
    text = f"AIRAC {nav.cycle}, {_where(nav)}"
    if late == 0:
        text += f": in force until {day_text(cycle.end)}."
    elif late < 0:
        text += f": it takes effect on {day_text(cycle.start)}. In force today: {now.ident}."
    else:
        text += (f": {late} cycle{'s' if late != 1 else ''} behind the one in force ({now.ident}, since "
                 f"{day_text(now.start)}). The controllers and the aircraft's FMS read the same data, so they agree "
                 "with each other. A flight plan made on a newer cycle can name a waypoint or a procedure this data "
                 "does not have.")  # fmt: skip
    return item("navdata", label, True if late <= 0 and not nav.also else None, text + _also(nav), FIX if late > 0 else "")


def status(nav: NavData, day: date | None = None) -> dict:
    """The same, for the window: dates as "2026-11-26", empty when the data does not say its cycle."""
    day = day or today()
    cycle = named(nav.cycle)
    return {
        "cycle": nav.cycle if cycle else "",
        "from": cycle.start.isoformat() if cycle else "",
        "to": cycle.end.isoformat() if cycle else "",
        "current": on(day).ident,
        "behind": behind(nav.cycle, day),
        "source": "custom" if nav.custom else "default",
    }


def plan_warning(nav: NavData | None, plan: FlightPlan | None, procedures: Callable | None = None) -> str:
    """What to know about a flight plan made on another cycle than the sim's data; empty when there is nothing to
    say (the same cycle, or a plan or data that does not say). `procedures(ident)` gives an airport's procedures
    as the sim has them: a filed departure or arrival that is not among them is named."""
    planned = getattr(plan, "airac", None)
    if nav is None or plan is None or not planned or planned == nav.cycle:
        return ""
    theirs, ours = named(planned), named(nav.cycle)
    if theirs is None or ours is None:
        return ""
    age = "newer" if theirs.start > ours.start else "older"
    text = (f"This flight plan was made on AIRAC {planned}, {age} than the sim's navigation data (AIRAC {nav.cycle}). "
            "A waypoint or a procedure in the plan can be missing or different in the sim.")  # fmt: skip
    absent = []
    for ident, name, kind, table in (
        (plan.origin, plan.sid, "departure", "sids"),
        (plan.destination, plan.star, "arrival", "stars"),
    ):
        if procedures and ident and name and name.upper() not in getattr(procedures(ident), table):
            absent.append(f"the {kind} {name.upper()} at {ident}")
    return text + (f" Not in the sim's data: {' and '.join(absent)}." if absent else "")
