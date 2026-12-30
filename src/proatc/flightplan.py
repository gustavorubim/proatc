"""The filed flight plan: imported from SimBrief or entered by hand."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace

import httpx

from . import briefing
from . import phraseology as say
from .callsigns import LONGEST_NAME, NOT_A_NAME, typed
from .outside import read_json

SIMBRIEF_URL = "https://www.simbrief.com/api/xml.fetcher.php"


class PlanError(RuntimeError):
    pass


@dataclass
class FlightPlan:
    origin: str | None = None
    destination: str | None = None
    route: list[str] = field(default_factory=list)
    cruise_ft: int | None = None
    sid: str | None = None
    star: str | None = None
    departure_runway: str | None = None
    arrival_runway: str | None = None
    callsign: str | None = None  # as filed, e.g. BAW123
    alternate: str | None = None
    source: str = "manual"
    airac: str | None = None  # the navigation data cycle it was made on, "2612", when the planner says
    briefing: dict | None = field(default=None, repr=False, compare=False)  # what the pilot reads (briefing.py), never ATC

    def summary(self) -> dict:
        """What ATC works with, as the window, the journal, a saved log and the language model get it."""
        data = asdict(replace(self, briefing=None))
        data["route"] = " ".join(self.route)
        return {key: value for key, value in data.items() if value not in (None, "", [])}


def _text(value: dict | str | None) -> str | None:
    """SimBrief gives missing values as {} or empty strings."""
    return value.strip() if isinstance(value, str) and value.strip() else None


def route_words(written: str) -> list[str]:
    """A route as its words. The points between them are only another way of writing a space: a departure and its
    transition are filed as WLDKT4.HOTTT, and "KTUS..HOTTT.J50" is how the FAA writes a whole route."""
    return re.split(r"[\s.,]+", written.upper().strip(" .,\t\r\n")) if written.strip(" .,\t\r\n") else []


def from_simbrief(data: dict) -> FlightPlan:
    """Read the parts of a SimBrief briefing (its JSON form) that ATC needs."""
    if not isinstance(data, dict):
        raise PlanError("SimBrief sent something that is not a briefing.")
    general, origin, destination, atc = (
        part if isinstance(part := data.get(name), dict) else {} for name in ("general", "origin", "destination", "atc")
    )
    if not _text(origin.get("icao_code")) or not _text(destination.get("icao_code")):
        raise PlanError("The SimBrief briefing has no origin or destination.")
    cruise = _text(str(general.get("initial_altitude", "")))
    alternate = data.get("alternate")
    alternate = alternate[0] if isinstance(alternate, list) and alternate else alternate
    alternate = _text(alternate.get("icao_code")) if isinstance(alternate, dict) else None
    params = data.get("params")
    airac = _text(params.get("airac")) if isinstance(params, dict) else None
    return FlightPlan(
        origin=origin["icao_code"].upper(),
        destination=destination["icao_code"].upper(),
        route=route_words(_text(general.get("route")) or ""),
        cruise_ft=int(cruise) if cruise and cruise.isdecimal() and len(cruise) <= 5 else None,
        sid=_text(general.get("sid_ident")),
        star=_text(general.get("star_ident")),
        departure_runway=_text(origin.get("plan_rwy")),
        arrival_runway=_text(destination.get("plan_rwy")),
        callsign=_text(atc.get("callsign")),
        alternate=alternate.upper() if alternate else None,
        source="simbrief",
        airac=airac if airac and len(airac) == 4 and airac.isascii() and airac.isdigit() else None,
        briefing=briefing.read(data),
    )


SIMBRIEF_MAX_BYTES = 16_000_000  # a briefing with its whole navigation log is a few megabytes


def _download(params: dict) -> tuple[int, bytes]:
    """SimBrief's status and the briefing, already decompressed, read no further than SIMBRIEF_MAX_BYTES. The
    bytes are returned as they are: wrapped in a new response with SimBrief's headers, a briefing sent compressed
    (as SimBrief sends it) would be decompressed a second time and fail."""
    with httpx.stream("GET", SIMBRIEF_URL, params=params, timeout=20, follow_redirects=True) as response:
        body = bytearray()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > SIMBRIEF_MAX_BYTES:
                raise PlanError("SimBrief sent more than a briefing holds.")
        return response.status_code, bytes(body)


def fetch_simbrief(user: str) -> FlightPlan:
    """Download the user's latest briefing. `user` is their SimBrief username or numeric pilot ID."""
    user = user.strip()
    if not user:
        raise PlanError("Enter your SimBrief username or pilot ID.")
    params = {"json": "1", "userid" if user.isdigit() else "username": user}
    try:
        status, body = _download(params)
    # httpx's own messages can quote the request, username and all: what went wrong is said in plain words,
    # since the message is shown, written to the journal and saved with the log.
    except httpx.TimeoutException as error:
        raise PlanError("SimBrief did not answer in time. Try again in a moment.") from error
    except httpx.HTTPError as error:
        raise PlanError("SimBrief could not be reached. Check the internet connection.") from error
    if status != 200:
        raise PlanError(f"SimBrief returned {status}. Check the username, and that a flight is planned.")
    try:
        return from_simbrief(read_json(body))
    except ValueError as error:
        raise PlanError("SimBrief sent something that is not a briefing.") from error


LOWEST_CRUISE_FT, HIGHEST_CRUISE_FT = 1000, 60000


def cruise_level(said: str | int | None) -> int | None:
    """The cruise altitude in feet from what was typed: 'FL350', '350' (a flight level), '35000' or '35,000 ft'
    (feet). Anything else is refused rather than read in part: 'FL35O' is not 3,500 ft."""
    text = " ".join(str(said if said is not None else "").split()).upper()
    if not text:
        return None
    level = re.fullmatch(r"(?:FL ?)?(\d{2,3})", text)
    feet = re.fullmatch(r"(\d{1,2},?\d{3})(?: ?(?:FT|FEET))?", text)
    if level:
        cruise = int(level.group(1)) * 100
    elif feet:
        cruise = int(feet.group(1).replace(",", ""))
    else:
        raise PlanError("The cruise level must be a flight level such as FL350 or 350, or feet such as 35000.")
    if not LOWEST_CRUISE_FT <= cruise <= HIGHEST_CRUISE_FT:
        raise PlanError("The cruise level must be between FL010 and FL600.")
    return cruise


def callsign_text(written: str) -> str:
    """A callsign typed in the app, as it is kept: 'baw 123' -> 'BAW123', 'Cirrus 4 GR' -> 'CIRRUS 4GR'. Empty when
    none was typed."""
    callsign = typed(written)
    named = say.name_and_number(callsign)
    if named:
        if len(named[0]) > LONGEST_NAME:
            raise PlanError(f"The name in a callsign can have {LONGEST_NAME} letters at most.")
        if NOT_A_NAME & set(named[0].split()):
            raise PlanError(f"{named[0].title()} means something else on the radio: it cannot be a callsign.")
        return callsign
    if callsign.isalpha() and len(callsign) > 5 and callsign.isascii():  # no registration is that long with letters alone
        raise PlanError(f"A name needs a number after it to be a callsign, such as {callsign.title()} 4GR.")
    plain = callsign.replace("-", "")
    if callsign and not (2 <= len(callsign) <= 8 and plain.isalnum() and plain.isascii() and any(c.isalpha() for c in plain)):
        raise PlanError(
            "The callsign must be a flight number or a registration, such as BAW123 or N512SR, or a name and a number, such as Cirrus 4GR."
        )
    return callsign


def manual(
    destination: str, cruise_fl: str | int | None = None, route: str = "", origin: str | None = None, callsign: str = ""
) -> FlightPlan:
    destination = destination.strip().upper()
    callsign = callsign_text(callsign)
    if not (3 <= len(destination) <= 4 and destination.isalnum()):
        raise PlanError("The destination must be an airport code such as LFPG.")
    cruise = cruise_level(cruise_fl)
    return FlightPlan(origin=origin, destination=destination, route=route_words(route), cruise_ft=cruise,
                      callsign=callsign or None)  # fmt: skip
