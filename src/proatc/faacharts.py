"""The FAA's own charts of United States airports: which ones a flight needs, and the pages themselves.

The FAA publishes every departure, arrival, approach and airport diagram free, as PDF files, in a new edition with each
navigation data cycle (the "d-TPP"). One index names them all, with the code each procedure has in navigation data, so
the chart of the arrival a flight is cleared on is found by that code and not by guessing at a title.

Nothing is downloaded until the charts are opened: then the index (0.6 MB), and each chart as it is looked at. Both are
kept in `data/charts/<cycle>` until the next cycle's index is in. Only the FAA's server is asked, and only for files its
index names. The charts are for the pilot to read: the controllers go by the sim's navigation data, as ever.

Left out: take-off and alternate minimums, hot spots and the like, which the FAA publishes as one book for a whole
region, and charts for helicopters' and military high-altitude approaches among the ones a flight needs.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import shutil
import threading
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from . import airac
from .config import PROJECT_DIR
from .countries import in_us
from .navdata import end_key

if TYPE_CHECKING:
    from collections.abc import Callable

    from .engine import Engine

log = logging.getLogger(__name__)

URL = "https://aeronav.faa.gov/d-tpp/{cycle}/{path}"
INDEX = "xml_data/d-TPP_Metafile.xml"
FOLDER = PROJECT_DIR / "data" / "charts"
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
MAX_INDEX = 80_000_000  # bytes, unpacked: a real index is 16 MB
MAX_CHART = 12_000_000  # bytes: a real chart is a few hundred kB, a large airport diagram 2 MB
MIN_AIRPORTS = 1000  # an index with fewer is not a whole one: a real one has over 3,000
KINDS = {"APD": "airport", "DP": "departure", "ODP": "departure", "DAU": "departure", "STR": "arrival", "IAP": "approach"}
ORDER = ("airport", "departure", "arrival", "approach")
FILE = re.compile(r"[A-Z0-9_-]{1,60}\.PDF")
CYCLE = re.compile(r"\d{4}")
CONTINUED = re.compile(r",\s*CONT\.\s*\d+$")
RUNWAY = re.compile(r"\bRWY (\d{1,2})([LRC](?:/[LRC])*)?")
VARIANT = re.compile(r"\b([S-Z])\b(?= RWY| OR )")
# Approaches flown by few, or with equipment and training of their own: not picked for a flight, only listed.
SPECIAL = re.compile(r"^(?:HI-|COPTER|CONVERGING)|TACAN|\bPRM\b|\bCAT\b|\bVISUAL\b")
# The kind of an approach as navigation data has it (procedures.APPROACH_TYPES), and what its chart is titled.
TITLES = {"I": r"\bILS\b", "J": r"\bGLS\b", "L": r"\bLOC\b", "X": r"\bLDA\b", "H": r"\(RNP\)", "R": r"\(GPS\)", "P": r"\bGPS\b",
          "D": r"\bVOR\b", "V": r"\bVOR\b", "S": r"\bVOR\b", "Q": r"\bNDB\b", "N": r"\bNDB\b"}  # fmt: skip
LIKELY = "IJRHLXDN"  # with no approach given yet: the kinds in the order they are likely
MOST_APPROACHES = 4


class ChartError(Exception):
    """The charts cannot be shown, in words for the window."""


# ---- the index ------------------------------------------------------------------------------------------------------


def parse(chunks: Iterable[bytes]) -> dict[str, dict]:
    """The FAA's index as {airport: {"name", "charts": [{"kind", "name", "code", "files"}]}}, by ICAO code where the
    airport has one and by the FAA's own where not. Pages that continue a chart are more files of the same one."""
    parser = ElementTree.XMLPullParser(["end"])
    airports: dict[str, dict] = {}
    for chunk in chunks:
        try:
            parser.feed(chunk)
        except (LookupError, ValueError) as error:  # damaged, it says it is written in an encoding there is not
            raise ElementTree.ParseError(str(error)) from error
        for event in parser.read_events():
            element = event[-1]
            if not isinstance(element, ElementTree.Element):
                continue
            if element.tag == "airport_name":
                ident = (element.get("icao_ident") or element.get("apt_ident") or "").strip().upper()
                charts = _charts(element)
                if ident and charts:
                    airports[ident] = {"name": (element.get("ID") or "").strip(), "charts": charts}
                element.clear()
    parser.close()
    return airports


def _charts(airport: ElementTree.Element) -> list[dict]:
    charts: dict[tuple[str, str], dict] = {}
    for record in airport.iter("record"):
        kind = KINDS.get(_text(record, "chart_code"))
        file, name = _text(record, "pdf_name").upper(), _text(record, "chart_name")
        if not kind or not name or not FILE.fullmatch(file) or _text(record, "useraction") == "D" or file == "DELETED_JOB.PDF":
            continue
        title = CONTINUED.sub("", name)
        chart = charts.setdefault((kind, title), {"kind": kind, "name": title, "code": "", "files": []})
        if title == name:
            chart["files"].insert(0, file)
        else:
            chart["files"].append(file)
        chart["code"] = chart["code"] or _code(kind, _text(record, "faanfd18"))
    return sorted(charts.values(), key=lambda chart: ORDER.index(chart["kind"]))


def _text(record: ElementTree.Element, tag: str) -> str:
    return (record.findtext(tag) or "").strip()


def _code(kind: str, computer_code: str) -> str:
    """The procedure's name in navigation data: a departure is coded DOTSS2.DOTSS, an arrival AALLE.AALLE4."""
    first, dot, last = computer_code.upper().partition(".")
    if not dot:
        return ""
    return first if kind == "departure" else last if kind == "arrival" else ""


# ---- the charts a flight needs --------------------------------------------------------------------------------------


def _runways(name: str) -> set[str]:
    """The runways a chart's title names, without a leading zero: 'VOR RWY 04L/R' is 4L and 4R."""
    found = RUNWAY.search(name)
    if not found:
        return set()
    number = str(int(found.group(1)))
    return {number + side for side in (found.group(2) or "").split("/")}


def approaches(charts: list[dict], runway: str, kind: str | None = None, variant: str | None = None) -> list[int]:
    """The charts of the approach given (its kind as navigation data has it, 'I', and its letter, 'Z'); with none
    given, or none that fits it, those a flight to that runway is likely to be given."""
    runway = end_key(runway)
    here = [
        (index, chart["name"])
        for index, chart in enumerate(charts)
        if chart["kind"] == "approach" and runway in _runways(chart["name"]) and not SPECIAL.search(chart["name"])
    ]

    def titled(kind: str) -> list[tuple[int, str]]:
        return [(index, name) for index, name in here if re.search(TITLES[kind], name)]

    if kind in TITLES:
        fits = titled(kind)
        exact = [
            index
            for index, name in fits
            if (found := VARIANT.search(name)) and found.group(1) == variant or not found and not variant
        ]
        if exact or fits:
            return exact or [index for index, _ in fits]
    likely = dict.fromkeys(index for kind in LIKELY for index, _ in titled(kind))
    return list(likely)[:MOST_APPROACHES]


def procedure(charts: list[dict], kind: str, name: str) -> tuple[list[int], str]:
    """The chart of a departure or arrival by its name in navigation data, and what to say when the FAA has it under
    another number: a procedure is renumbered when it changes, and the plan or the sim can be of another cycle."""
    name = name.upper()
    coded = [(index, chart["code"]) for index, chart in enumerate(charts) if chart["kind"] == kind and chart["code"]]
    exact = [index for index, code in coded if code == name]
    if exact:
        return exact, ""
    stem = name.rstrip("0123456789")
    other = [(index, code) for index, code in coded if code.rstrip("0123456789") == stem and stem != name]
    if other:
        return [index for index, _ in other], f"The FAA's chart is of {other[0][1]}, the flight has {name}"
    return [], f"The FAA has no chart of {name} in this cycle"


def flight_airports(engine: Engine) -> list[dict]:
    """The airports of the flight, each with what is known of how it is left or reached."""
    flight, plan = engine.flight, engine.flight.plan
    if plan is None:
        return []
    arrival = flight.arrival
    left = engine.left_from()
    origin, destination = (plan.origin or (left.ident if left else "")).upper(), (plan.destination or "").upper()
    found = [{"role": "Departure", "ident": origin, "sid": flight.sid or plan.sid or ""}]
    landing = {
        "role": "Destination",
        "ident": destination,
        "star": flight.star or plan.star or "",
        "runway": plan.arrival_runway or "",
    }
    if arrival is not None and arrival.airport == destination:
        landing["runway"] = arrival.approach_runway or arrival.runway or landing["runway"]
        if arrival.procedure is not None:
            landing |= {"kind": arrival.procedure.kind, "variant": arrival.procedure.variant or ""}
    found.append(landing)
    others = [("Diversion", arrival.airport)] if arrival is not None and arrival.airport not in (origin, destination) else []
    alternates = [alternate.get("ident") for alternate in (plan.briefing or {}).get("alternates") or []] or [plan.alternate]
    others += [("Alternate", ident) for ident in alternates]
    known = {airport["ident"] for airport in found}
    for role, ident in others:
        if ident and ident.upper() not in known:
            known.add(ident.upper())
            found.append({"role": role, "ident": ident.upper()})
    return [airport for airport in found if airport["ident"]]


def key(engine: Engine) -> str:
    """Names what the flight needs charts for: another one when that changes, empty when no airport is in the United
    States. The window asks for the charts again when it changes."""
    airports = flight_airports(engine)
    if not any(in_us(airport["ident"]) for airport in airports):
        return ""
    return hashlib.sha256(json.dumps(airports, sort_keys=True).encode()).hexdigest()[:12]


def needed(charts: list[dict], airport: dict) -> list[dict]:
    """The charts of this airport the flight needs, in the order they are used, with a note where one is not quite
    the procedure the flight has."""
    found: list[dict] = []
    diagram = [index for index, chart in enumerate(charts) if chart["kind"] == "airport"]
    if airport["role"] == "Departure":
        found += [{"chart": index} for index in diagram]
    for kind, name in (("departure", airport.get("sid")), ("arrival", airport.get("star"))):
        if name:
            indexes, note = procedure(charts, kind, name)
            found += [{"chart": index, **({"note": note} if note else {})} for index in indexes] or [{"note": note}]
    if airport.get("runway"):
        found += [
            {"chart": index} for index in approaches(charts, airport["runway"], airport.get("kind"), airport.get("variant"))
        ]
    if airport["role"] != "Departure":
        found += [{"chart": index} for index in diagram]
    return found


# ---- the files ------------------------------------------------------------------------------------------------------


def _get(cycle: str, path: str, limit: int) -> Iterator[bytes]:
    """A file of the FAA's, in pieces. Nothing about the user or the app is sent."""
    size = 0
    with httpx.stream("GET", URL.format(cycle=cycle, path=path), timeout=TIMEOUT) as answer:
        if answer.status_code != 200:
            raise ChartError(f"The FAA's chart server answered {answer.status_code}. Try again later.")
        for piece in answer.iter_bytes():
            size += len(piece)
            if size > limit:
                raise ChartError("The FAA's chart server sent far more than a chart. Try again later.")
            yield piece


class Library:
    """The charts of the cycle in force, downloaded as they are asked for. One download at a time."""

    def __init__(self, folder: Path = FOLDER, get: Callable = _get, today: Callable = airac.today) -> None:
        self.folder, self.get, self.today = folder, get, today
        self.lock = threading.Lock()
        self.cycle = ""
        self.airports: dict[str, dict] = {}

    def _saved(self) -> list[str]:
        """The cycles there is a folder for, newest first."""
        if not self.folder.is_dir():
            return []
        return sorted((path.name for path in self.folder.iterdir() if CYCLE.fullmatch(path.name) and path.is_dir()), reverse=True)

    def _read(self, cycle: str) -> bool:
        """Take the index of this cycle from the disk. False: it is not there, or not whole."""
        try:
            airports = json.loads((self.folder / cycle / "index.json").read_text("utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(airports, dict) or not airports:
            return False
        self.cycle, self.airports = cycle, airports
        return True

    def _keep(self, path: Path, data: bytes) -> None:
        """Whole or not at all. A disk that is full costs the next flight a download, not this one its chart."""
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fresh = path.with_suffix(".part")
            fresh.write_bytes(data)
            fresh.replace(path)
        except OSError as error:
            log.warning("a chart file was not kept: %s", error)

    def index(self) -> str:
        """Have the index of the cycle in force, and say which cycle it is. With no connection the last one saved
        serves: its number is shown."""
        with self.lock:
            current = airac.on(self.today()).ident
            if self.cycle == current or self._read(current):
                return self.cycle
            try:
                airports = parse(self.get(current, INDEX, MAX_INDEX))
                if len(airports) < MIN_AIRPORTS:
                    raise ChartError("The FAA's list of charts did not arrive whole. Try again later.")
            except (httpx.HTTPError, ElementTree.ParseError, ChartError) as error:
                log.warning("the FAA's chart index was not read: %s", error)
                if self.cycle or any(self._read(cycle) for cycle in self._saved()):
                    return self.cycle
                raise (
                    error
                    if isinstance(error, ChartError)
                    else ChartError("The FAA's charts could not be downloaded. Check the internet connection and try again.")
                ) from error
            self.cycle, self.airports = current, airports
            self._keep(self.folder / current / "index.json", json.dumps(airports, separators=(",", ":")).encode())
            for cycle in self._saved():
                if cycle != current:
                    shutil.rmtree(self.folder / cycle, ignore_errors=True)
            return current

    def airport(self, ident: str) -> dict:
        """An airport's charts. The sim has some small fields by the FAA's code and the FAA by an ICAO one, or the
        other way round."""
        names = (ident, ident[1:] if len(ident) == 4 and ident[0] == "K" else f"K{ident}")
        return next((self.airports[name] for name in names if name in self.airports), {"name": "", "charts": []})

    def flight(self, engine: Engine, sim_cycle: str = "") -> dict:
        """What the window shows: the airports of the flight, the charts it needs of each, and all of them."""
        name, airports = key(engine), flight_airports(engine)
        cycle = self.index()
        shown = []
        for airport in airports:
            ident, us = airport["ident"], in_us(airport["ident"])
            found = self.airport(ident) if us else {"name": "", "charts": []}
            shown.append({"ident": ident, "role": airport["role"], "name": found["name"], "us": us, "charts": found["charts"],
                          "needed": needed(found["charts"], airport) if found["charts"] else []})  # fmt: skip
        return {"type": "charts", "id": name, "cycle": cycle, "current": cycle == airac.on(self.today()).ident,
                "sim_cycle": sim_cycle, "airports": shown}  # fmt: skip

    def page(self, ident: str, file: str) -> dict:
        """One file of an airport's charts, for the window to draw. Only a file the index names is fetched."""
        cycle = self.index()
        if not any(file in chart["files"] for chart in self.airport(ident)["charts"]):
            raise ChartError("The FAA has no such chart in this cycle.")
        path = self.folder / cycle / file
        with self.lock:
            try:
                data = path.read_bytes()
            except OSError:
                data = b""
            if not data.startswith(b"%PDF-"):
                try:
                    data = b"".join(self.get(cycle, file, MAX_CHART))
                except httpx.HTTPError as error:
                    raise ChartError("The chart could not be downloaded. Check the internet connection and try again.") from error
                if not data.startswith(b"%PDF-"):
                    raise ChartError("The FAA's server sent something that is not a chart. Try again later.")
                self._keep(path, data)
        return {"type": "chart_page", "cycle": cycle, "file": file, "pdf": base64.b64encode(data).decode("ascii")}
