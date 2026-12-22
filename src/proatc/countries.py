"""Which airports are in the United States, as X-Plane's airport data says it.

An airport's identifier says so only where it is an ICAO one ("KACY", "PANC"). Small fields have the FAA's own ("26N",
"3W8", "S88"), which look like nothing in particular: they were given the phraseology used elsewhere ("Q N H", a
transition level) until 0.55.0. Every airport read from the index is noted here, so that a rule given only an
identifier knows.
"""

from __future__ import annotations

import re

TERRITORIES = ("PA", "PH", "PG", "TJ")  # Alaska, Hawaii, Guam, Puerto Rico
STATED = re.compile(r"\s*(?:USA?\b|UNITED ?S)", re.I)  # "USA United States", "US", and the misspelt ones in the data
REGION = re.compile(r"K\d|PA|PH|PG|TJ")  # the ICAO region, where no country is given

_KNOWN: set[str] = set()


FAA_CODE = re.compile(r"(?=.*\d)[A-Z0-9]{3}")  # "26N": Canada's small fields have four characters, Mexico's others
MAINLAND = (24.5, 49.0, -125.0, -66.9)  # south, north, west, east


def stated(ident: str, country: str, region: str, lat: float, lon: float) -> bool:
    """Whether an airport's own record puts it in the United States. A few say neither country nor region: those are
    known by an FAA code and by where they are."""
    if country.strip():
        return bool(STATED.match(country))
    if region.strip():
        return bool(REGION.fullmatch(region.strip().upper()))
    south, north, west, east = MAINLAND
    return bool(FAA_CODE.fullmatch(ident.upper())) and south <= lat <= north and west <= lon <= east


def note(ident: str) -> None:
    """This airport is in the United States, by its record."""
    _KNOWN.add(ident.upper())


def in_us(ident: str) -> bool:
    ident = ident.upper()
    return ident in _KNOWN or len(ident) == 4 and (ident[0] == "K" or ident[:2] in TERRITORIES)
