"""Review my flight: what a person reading a flight's journal would stop at.

The health report (`health.py`) finds a radio that broke: a frequency nobody answered on, a hand-off that went
nowhere. A flight can pass it and still have gone wrong in ways that only show when someone reads the journal line
by line: sent to the tower at seventeen thousand feet, nine minutes of silence on final approach, a landing with no
clearance, a station called "Eagle County Regl Tower", a level nobody is ever cleared to. Every detector here was
first a fault found that way in a real flight.

`review` runs the health report and these over a flight's records, and says each thing it finds in a sentence.
Like the health report it is pure (records in, findings out) and it prefers silence to a false alarm: a finding
is something to look at, in the app's "Review my flight" or with `proatc review`.

`share` writes an anonymous copy of a flight: the journal with the callsign replaced by a stand-in and every
secret removed, in a zip with the review. It is what a pilot attaches to an issue so that an odd flight becomes
a regression test (`proatc journals keep`). The positions and the words said are kept: a replay needs them.
"""

from __future__ import annotations

import json
import re
import statistics
import zipfile
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from . import health
from . import phraseology as say
from .health import _active_clock, _airborne, _clock, _duration, _finding, _paused, _position, _station, _where, usable
from .navdata import distance_nm
from .outside import read_json

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

FAR_TOWER_FT = 6000  # above the ground: no tower takes an arrival this high
FAR_TOWER_NM, FAR_AND_HIGH_FT = 15, 4500  # nor this far from the destination while still this high
QUIET_S = 360  # airborne with approach or the tower and nothing said, by anyone, for this long
REPEATS = 3  # the same unprompted call this many times
FEED_STOPPED_S = 180  # the real-traffic feed not answering for this long, while the flight goes on
FEED_OLD_S = 180  # an answer older than this is not an answer
LATE_LANDING_FT = 700  # an instrument arrival cleared to land lower than this above the ground: about two miles out
READBACK_WAIT_S = 45  # an instruction with no answer from the pilot this long after it was given

TITLES = {
    **health.TITLES,
    "far_tower": "Sent to the tower far too early",
    "quiet_approach": "A long silence near the airport",
    "no_landing_clearance": "Landed without a landing clearance",
    "no_takeoff_clearance": "Took off without a takeoff clearance",
    "repeated_call": "The same call again and again",
    "odd_name": "A station name that is not how it is said",
    "odd_level": "A level nobody is cleared to",
    "feed_stopped": "Real-world traffic stopped answering",
    "never_heard": "Calls decided and never heard",
    "late_landing_clearance": "A landing clearance given very late",
    "no_readback": "Instructions the copilot did not read back",
}

TO_TOWER = re.compile(r"\bcontact (?P<name>[A-Za-z][A-Za-z' -]*?\bTower)\b")
TERMINAL = re.compile(r"\b(approach|arrival|director|radar|tower|departure)\b", re.I)
TOWER = re.compile(r"\btower\b", re.I)
INFORMATION = re.compile(r"\b(information|traffic|unicom|radio)\b", re.I)
LANDING_CLEARANCE = re.compile(
    r"cleared to land|cleared touch and go|cleared for the option|cleared low approach|at your discretion"
)
TOUCH_AND_GO = re.compile(r"touch and go|the option")
TAKEOFF_CLEARANCE = re.compile(r"cleared for takeoff|cleared for take-off|take off at your discretion")
# Words the sim's data abbreviates and no controller says, left in a station's name.
ABBREVIATION = re.compile(r"\b(Regl|Rgnl|Rgl|Intl|Muni|Fld|Arpt|Twr|Gnd|Clnc|Apch|Ctr|Rdo)\b")
ROLE = r"(?:Center|Centre|Approach|Departure|Tower|Ground|Director)"
TWO_ROLES = re.compile(rf"\b{ROLE} {ROLE}\b")
SPOKEN_DIGIT = r"(?:zero|one|two|three|four|five|six|seven|eight|niner|nine)"
FLIGHT_LEVEL = re.compile(rf"\bflight level ({SPOKEN_DIGIT}) ({SPOKEN_DIGIT}) ({SPOKEN_DIGIT})\b", re.I)
DIGIT = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "niner": 9, "nine": 9}
BUILT = ("copilot", "clicked")  # a pilot's call the app wrote: its words are the app's, not the microphone's
PASSING = re.compile(r"\b(passing|leaving|through|out of)\s*$", re.I)  # before a level: where the aircraft is now
AGAIN = re.compile(r"\bI say again, ", re.I)
# Words of an instruction that is read back. "Radar contact" is not one; "contact Tampa Ground" is.
READ_BACK = re.compile(
    r"\b(climb|descend|turn (left|right)|fly heading|reduce speed|increase speed|maintain \w+( \w+)* knots|squawk|"
    r"cleared (to land|for takeoff|I L S|R N A V|visual|approach)|(?<!radar )contact [A-Z])",
    re.I,
)

STAND_IN = "N123AB"  # the callsign of every shared flight
SHARED_README = """Pro ATC: a flight shared for review
====================================

Made by "Review my flight" in Pro ATC on {when}. Attach this file to an issue at
{issue}

What is inside
--------------
flight.jsonl   The flight's journal: every radio call, what was understood, every reply and, every twenty
               seconds, where the aircraft was in the sim and which frequency was tuned.
review.txt     What "Review my flight" found in it.

What it holds about you
-----------------------
The callsign was replaced by {stand_in}. Your OpenRouter key, your SimBrief ID, the pairing code and your home
folder's name are not in it. It does hold the airports and the route, where the aircraft was in the simulator
(not where you are), and the words you said on the radio as the app heard them: a replay of the flight needs them.

For the maintainers: `proatc journals keep flight.jsonl` makes this flight a regression test.
"""


def review(records: list, locate: Callable | None = None) -> list[dict]:
    """Everything worth a look in a flight: the health report's findings and this module's, in time order."""
    records = usable(records)
    clock = _active_clock(records)
    findings = (
        health.check(records, locate)
        + far_tower(records, locate)
        + quiet_approach(records, clock)
        + clearances(records)
        + repeated_calls(records)
        + odd_names(records)
        + odd_levels(records)
        + feed_stopped(records, clock)
        + never_heard(records)
        + late_landing_clearance(records)
        + no_readback(records)
    )
    return sorted(findings, key=lambda f: f["t"])


# ---- the detectors --------------------------------------------------------------------


def _agl(record: dict) -> float | None:
    aircraft = (record.get("context") or {}).get("aircraft") or {}
    feet = aircraft.get("height_agl_ft")
    return float(feet) if isinstance(feet, int | float) else None


def far_tower(records: list[dict], locate: Callable | None = None) -> list[dict]:
    """Handed to a tower while still thousands of feet up: the approach let the flight go long before the airport."""
    destination = health._destination(records, locate)
    findings = []
    for record in records:
        match = TO_TOWER.search(record.get("text", "")) if record.get("type") == "atc" else None
        feet = _agl(record)
        if not match or not _airborne(record) or feet is None:
            continue
        place = _position(record)
        miles = distance_nm(*place, *destination) if place and destination else None
        if feet < FAR_TOWER_FT and not (miles is not None and miles >= FAR_TOWER_NM and feet >= FAR_AND_HIGH_FT):
            continue
        where = f", {miles:.0f} NM from the destination" if miles is not None else ""
        findings.append(_finding(
            "far_tower", record["t"],
            f"Sent to {match.group('name')} at {round(feet / 100) * 100:,.0f} ft above the ground{where}.",
            by=record.get("station", ""), said=record.get("text", ""), position=_where(record),
        ))  # fmt: skip
    return findings


def quiet_approach(records: list[dict], clock: dict) -> list[dict]:
    """Airborne on approach's or the tower's frequency with nothing said, by the pilot or the controller, for
    minutes. In the cruise that is an ordinary sector; near the airport someone has been forgotten."""
    findings: list[dict] = []
    last: dict | None = None  # the last thing said on the radio
    for record in records:
        kind = record.get("type")
        if kind in ("pilot", "atc"):
            if last is not None:
                _quiet(findings, records, clock, last, record)
            last = record
        elif kind == "trace" and last is not None and _airborne(record) is False:
            last = None  # on the ground: the silence that follows is the taxi in
    return findings


def _quiet(findings: list, records: list[dict], clock: dict, since: dict, until: dict) -> None:
    seconds = clock[id(until)] - clock[id(since)]
    station = _station(since)
    if seconds < QUIET_S or not TERMINAL.search(station) or INFORMATION.search(station) or _station(until) != station:
        return
    between = [r for r in records if since["t"] <= r["t"] <= until["t"]]
    if not all(_airborne(r) for r in between if _airborne(r) is not None) or any(_paused(r) for r in between):
        return
    if any(_station(r) != station for r in between if r.get("type") == "trace"):
        return  # tuned away and back: not listening to this controller all that time
    findings.append(_finding(
        "quiet_approach", since["t"],
        f"Nothing was said on {station} for {_duration(seconds)} while airborne.",
        last_said=since.get("text", ""), then=until.get("text", ""), position=_where(since),
    ))  # fmt: skip


def clearances(records: list[dict]) -> list[dict]:
    """A takeoff or a landing made while talking to a tower that never cleared it."""
    findings = []
    landing_words = ""
    flying: bool | None = None  # None until the journal says where the aircraft is: a record may begin in the air
    talked: dict | None = None  # the last exchange with a tower since the flight last left or touched the ground
    cleared_takeoff = cleared_landing = False
    for record in records:
        kind, text = record.get("type"), record.get("text", "")
        airborne = _airborne(record)
        if airborne is not None and flying is not None and airborne != flying:
            # Only on that tower's frequency: an aircraft moved in the sim, or one that left the tower long ago,
            # is not a flight the tower forgot.
            if talked is not None and _station(record) != _station(talked):
                talked = None
            if airborne and talked is not None and not cleared_takeoff:
                findings.append(_finding(
                    "no_takeoff_clearance", record["t"],
                    f"The flight took off while talking to {_station(talked)}, which had not cleared it for takeoff.",
                    last_exchange=talked.get("text", ""), position=_where(record),
                ))  # fmt: skip
            if not airborne and talked is not None and not cleared_landing:
                findings.append(_finding(
                    "no_landing_clearance", record["t"],
                    f"The flight landed while talking to {_station(talked)}, which had not cleared it to land.",
                    last_exchange=talked.get("text", ""), position=_where(record),
                ))  # fmt: skip
            # A touch and go is cleared as one: the takeoff that follows it needs no other clearance.
            cleared_takeoff = not airborne and cleared_landing and bool(TOUCH_AND_GO.search(landing_words))
            talked, cleared_landing = None, False
        if airborne is not None:
            flying = airborne
        if kind in ("pilot", "atc") and TOWER.search(_station(record)) and not INFORMATION.search(_station(record)):
            talked = record
        if kind == "atc":
            cleared_takeoff = cleared_takeoff or bool(TAKEOFF_CLEARANCE.search(text))
            if LANDING_CLEARANCE.search(text):
                cleared_landing, landing_words = True, text
    return findings


def repeated_calls(records: list[dict]) -> list[dict]:
    """The controller making the same unprompted call three times or more: an instruction that could not be
    answered, or one the engine kept deciding again."""
    seen: dict[tuple[str, str], list[dict]] = {}
    for record in records:
        if record.get("type") == "atc" and record.get("unprompted"):
            words = AGAIN.sub("", record.get("text", "")).strip().lower()
            if words and "traffic" not in words:  # a traffic call is a new call each time, in the same words
                seen.setdefault((record.get("station", ""), words), []).append(record)
    findings = []
    for (station, _), said in seen.items():
        if len(said) >= REPEATS:
            findings.append(_finding(
                "repeated_call", said[0]["t"],
                f"{station or 'The controller'} made the same call {len(said)} times.",
                said=said[0].get("text", ""), times=", ".join(_clock(r["t"]) for r in said[:6]),
            ))  # fmt: skip
    return findings


def odd_names(records: list[dict]) -> list[dict]:
    """A station name with an abbreviation left in it, or with two roles: 'Eagle County Regl Tower', 'Salt Lake
    Center Approach'. Said once for each thing that is wrong, with the names it was heard in."""
    found: dict[str, tuple[dict, list[str]]] = {}  # what is wrong with the name -> (where first, the names)
    for record in records:
        for name in (record.get("station"), _station(record)):
            if not isinstance(name, str) or not name:
                continue
            match = ABBREVIATION.search(name) or TWO_ROLES.search(name)
            if match:
                first, names = found.setdefault(match.group(0), (record, []))
                if name not in names:
                    names.append(name)
    findings = []
    for wrong, (record, names) in found.items():
        more = f' (and {len(names) - 1} more with "{wrong}")' if len(names) > 1 else ""
        findings.append(_finding(
            "odd_name", record["t"], f'A station was called "{names[0]}"{more}.',
            names=", ".join(names[:6]), position=_where(record),
        ))  # fmt: skip
    return findings


def odd_levels(records: list[dict]) -> list[dict]:
    """'Flight level three eight one': a level that is not a multiple of five hundred feet, in what a controller
    said or in a call the app wrote for the pilot. The level an aircraft is passing is whatever it is."""
    found: dict[str, dict] = {}
    for record in records:
        kind = record.get("type")
        if kind != "atc" and not (kind == "pilot" and record.get("source") in BUILT):
            continue
        text = record.get("text", "")
        for match in FLIGHT_LEVEL.finditer(text):
            if PASSING.search(text[: match.start()]):
                continue
            if DIGIT[match.group(3).lower()] % 5 and match.group(0).lower() not in found:
                found[match.group(0).lower()] = record
    return [
        _finding(
            "odd_level", record["t"], f'"{words}" was said: not a level anyone is cleared to.',
            by="the app, for the pilot" if record.get("type") == "pilot" else record.get("station", ""),
            said=record.get("text", ""),
        )
        for words, record in found.items()
    ]  # fmt: skip


def feed_stopped(records: list[dict], clock: dict) -> list[dict]:
    """The real-traffic feed not answering for minutes while the flight went on: nothing real was seen then."""
    findings: list[dict] = []
    stretch: list[dict] = []

    def close() -> None:
        if stretch:
            seconds = clock[id(stretch[-1])] - clock[id(stretch[0])]
            if seconds >= FEED_STOPPED_S:
                errors = list(dict.fromkeys(_feed(r).get("error") or "no answer" for r in stretch))
                findings.append(_finding(
                    "feed_stopped", stretch[0]["t"],
                    f"Real-world traffic did not answer for {_duration(seconds)}: {errors[0]}.",
                    errors=" | ".join(errors[:3]), position=_where(stretch[0]),
                ))  # fmt: skip
        stretch.clear()

    for record in records:
        note = _feed(record)
        if record.get("type") != "trace" or not note:
            continue
        age = note.get("age_s")
        stopped = bool(note.get("error")) or (isinstance(age, int | float) and age > FEED_OLD_S)
        if stopped and not _paused(record):
            stretch.append(record)
        else:
            close()
    close()
    return findings


def _feed(record: dict) -> dict:
    note = (record.get("context") or {}).get("traffic")
    return note if isinstance(note, dict) else {}


def _rules(record: dict) -> str:
    flight = (record.get("context") or {}).get("flight") or {}
    return str(flight.get("flight_rules") or "")


def late_landing_clearance(records: list[dict]) -> list[dict]:
    """An instrument arrival cleared to land only a mile or two from the runway: a tower that held the clearance
    back for traffic long after a real one would have given it. Circuits and visual flights are cleared lower."""
    findings, rules = [], ""
    for record in records:
        rules = _rules(record) or rules
        if record.get("type") != "atc" or not LANDING_CLEARANCE.search(record.get("text", "")):
            continue
        feet = _agl(record) if _agl(record) is not None else _agl(_near(records, record))
        if rules != "IFR" or not _airborne(record) or feet is None or feet >= LATE_LANDING_FT or feet <= 0:
            continue
        findings.append(_finding(
            "late_landing_clearance", record["t"],
            f"Cleared to land at {round(feet / 10) * 10:,.0f} ft above the ground.",
            by=record.get("station", ""), said=record.get("text", ""), position=_where(record),
        ))  # fmt: skip
    return findings


def _near(records: list[dict], record: dict) -> dict:
    """The trace nearest in time to a record, for what the record itself does not say."""
    traces = [r for r in records if r.get("type") == "trace"]
    return min(traces, key=lambda r: abs(r["t"] - record["t"])) if traces else {}


def no_readback(records: list[dict]) -> list[dict]:
    """With the copilot on, an instruction nobody read back: the copilot did not see that it was waited for."""
    session = next((r for r in records if r.get("type") == "session"), {})
    mode = session.get("copilot")
    missed = []
    for index, record in enumerate(records):
        if record.get("type") == "copilot":
            mode = record.get("copilot")  # switched on or off in the flight
        if mode in (None, "", "off"):
            continue
        if record.get("type") != "atc" or not READ_BACK.search(record.get("text", "")) or not _airborne(record):
            continue
        answered = False
        for later in records[index + 1 :]:
            if later["t"] - record["t"] > READBACK_WAIT_S or later.get("type") == "atc":
                break
            if later.get("type") == "pilot":
                answered = True
                break
        if not answered and not any(r.get("type") == "atc" for r in records[index + 1 :] if r["t"] - record["t"] <= 3):
            missed.append(record)
    if not missed:
        return []
    count = "One instruction was" if len(missed) == 1 else f"{len(missed)} instructions were"
    return [_finding(
        "no_readback", missed[0]["t"], f"{count} not read back by the copilot.",
        first=missed[0].get("text", ""), by=missed[0].get("station", ""), times=", ".join(_clock(r["t"]) for r in missed[:6]),
    )]  # fmt: skip


def never_heard(records: list[dict]) -> list[dict]:
    """Calls a controller decided to make that were dropped before anyone heard them."""
    dropped = [r for r in records if r.get("type") == "unsaid" and str(r.get("why", "")).startswith("dropped")]
    if not dropped:
        return []
    count = "One call" if len(dropped) == 1 else f"{len(dropped)} calls"
    return [_finding(
        "never_heard", dropped[0]["t"],
        f"{count} the controller decided to make {'was' if len(dropped) == 1 else 'were'} never heard.",
        first=dropped[0].get("text", ""), by=dropped[0].get("station", ""), why=dropped[0].get("why", ""),
    )]  # fmt: skip


# ---- which flight ---------------------------------------------------------------------------

HEAD_BYTES = 200_000  # of a journal read to find its flight plan: the plan is noted within the first minute
STAMP = re.compile(r"session-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})\d{2}")


def pick(folder: Path, name: str | None, current: Path | None = None) -> Path | None:
    """The journal to review: the one of this name in the app's journal folder, else the running flight's, else
    the newest. Only ever a file of that folder: a name from outside is not a path."""
    found = sorted(folder.glob("session-*.jsonl")) if folder.is_dir() else []
    if name:
        return next((path for path in found if path.name == name), None)
    if current is not None and current in found:
        return current
    return found[-1] if found else None


def flights(folder: Path, most: int = 12) -> list[dict]:
    """The flights that can be reviewed, newest first: when each began and, where it had a plan, its route."""
    found = sorted(folder.glob("session-*.jsonl"), reverse=True)[:most] if folder.is_dir() else []
    listed = []
    for path in found:
        stamp = STAMP.search(path.name)
        started = "{}-{}-{} {}:{}".format(*stamp.groups()) if stamp else path.stem
        origin = destination = ""
        try:
            with path.open("rb") as file:
                head = file.read(HEAD_BYTES).decode("utf-8", errors="replace")
            for line in head.splitlines():
                if '"plan"' in line:
                    try:
                        event = read_json(line)
                    except ValueError:
                        continue
                    plan = event.get("plan") if isinstance(event, dict) else None
                    if not isinstance(plan, dict):
                        continue
                    if plan.get("origin") or plan.get("destination"):
                        origin, destination = str(plan.get("origin") or ""), str(plan.get("destination") or "")
        except OSError:
            continue
        listed.append({"journal": path.name, "started": started, "origin": origin, "destination": destination})
    return listed


# ---- the flight, in a line ----------------------------------------------------------------


def summary(records: list) -> dict:
    """When the flight was, from where to where, and how long: what tells one flight from another."""
    records = usable(records)
    plans = [r["plan"] for r in records if r.get("type") == "plan" and r.get("plan")]
    plan = plans[-1] if plans else {}
    flown = [r for r in records if _airborne(r)]
    calls = [r for r in records if r.get("type") == "pilot"]
    return {
        "started": datetime.fromtimestamp(records[0]["t"]).strftime("%Y-%m-%d %H:%M") if records else "",
        "origin": str(plan.get("origin") or ""),
        "destination": str(plan.get("destination") or ""),
        "minutes": round((records[-1]["t"] - records[0]["t"]) / 60) if records else 0,
        "airborne_minutes": round((flown[-1]["t"] - flown[0]["t"]) / 60) if flown else 0,
        "calls": len(calls),
        "response": response(records),
    }


def response(records: list) -> dict | None:
    """How long the pilot waited for an answer, from letting go of the key to the controller's first word. The
    clicked calls are counted only when none was spoken: they need no listening."""
    kept = [r for r in records if r.get("type") == "response" and isinstance(r.get("seconds"), int | float)]
    spoken = sorted(r["seconds"] for r in kept if r.get("source") == "voice")
    waits = spoken or sorted(r["seconds"] for r in kept if r.get("source") in ("clicked", "typed"))
    if not waits:
        return None
    return {
        "typical": round(statistics.median(waits), 1),
        "slowest": round(waits[-1], 1),
        "calls": len(waits),
        "spoken": bool(spoken),
    }


def response_text(wait: dict) -> str:
    what = "spoken" if wait["spoken"] else "clicked or typed"
    calls = f"{wait['calls']} {what} call{'s' if wait['calls'] != 1 else ''}"
    return f"Time to the answer: usually {wait['typical']} s, {wait['slowest']} s at the slowest ({calls})"


def for_app(findings: list[dict]) -> list[dict]:
    """The findings as the app shows them: plain strings, nothing to compute."""
    return [
        {
            "time": f["time"],
            "kind": f["kind"],
            "title": TITLES.get(f["kind"], f["kind"]),
            "text": f["text"],
            "detail": "; ".join(f"{key.replace('_', ' ')}: {value}" for key, value in f["detail"].items()),
        }
        for f in findings
    ]


def as_text(findings: list[dict], about: dict | None = None) -> str:
    """The review for the terminal, and for the file that goes with a shared flight."""
    lines = []
    if about:
        route = (
            f"{about['origin']} to {about['destination']}"
            if about.get("origin") and about.get("destination")
            else "no flight plan"
        )
        lines.append(f"Flight of {about['started']}, {route}: {about['minutes']} min, {about['calls']} calls by the pilot")
        if about.get("response"):
            lines.append(response_text(about["response"]))
    if not findings:
        return "\n".join([*lines, "Flight review: nothing to look at.", ""])
    lines.append(f"Flight review: {len(findings)} thing{'s' if len(findings) != 1 else ''} to look at")
    for kind, title in TITLES.items():
        group = [f for f in findings if f["kind"] == kind]
        if not group:
            continue
        lines += ["", f"{title} ({len(group)})"]
        for finding in group:
            lines.append(f"  {finding['time']}  {finding['text']}")
            lines += [f"            {key.replace('_', ' ')}: {value}" for key, value in finding["detail"].items()]
    return "\n".join(lines) + "\n"


# ---- an anonymous copy to share -----------------------------------------------------------


def _without_traffic(value: Any) -> Any:
    """A journal entry without the real aircraft kept with it."""
    if isinstance(value, dict):
        return {key: _without_traffic(inner) for key, inner in value.items() if key != "real_traffic"}
    if isinstance(value, list):
        return [_without_traffic(inner) for inner in value]
    return value


def anonymous(events: list, hidden: list[str]) -> list[str]:
    """The journal's lines with the callsign replaced by a stand-in, everywhere and however it is written, and
    every secret removed. Positions and words are kept."""
    from .callsigns import Partial
    from .report import OWN_WORDS, callsigns, scrub

    # The pilot's own callsign only: the real aircraft around have callsigns too, and keep them.
    names = callsigns([_without_traffic(event) for event in events if isinstance(event, dict)])
    spoken = {said.lower() for name in names for said in say.callsign_forms(name)}
    swaps = []
    for name in names:  # longest first, as `callsigns` gives them
        said = name.lower() in spoken or (" " in name.strip() and not say.name_and_number(name))
        swaps.append((re.compile(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", re.I),
                      say.spoken_callsign(STAND_IN) if said else STAND_IN))  # fmt: skip

    parts = Partial(names)

    def swap(value: Any, partial: Partial | None = None) -> Any:
        if isinstance(value, dict):
            partial = parts if value.get("type") in OWN_WORDS else None if "type" in value else partial
            return {key: swap(inner, partial) for key, inner in value.items()}
        if isinstance(value, list):
            return [swap(inner, partial) for inner in value]
        if isinstance(value, str):
            # Marked first and named after: the stand-in's own letters must not be taken for a part of the callsign.
            for number, (pattern, _) in enumerate(swaps):
                value = pattern.sub(f"\x00{number}\x01", value)
            value = partial.sub(STAND_IN, value) if partial else value
            value = re.sub("\x00(\\d+)\x01", lambda found: swaps[int(found.group(1))][1], value)
        return value

    return [scrub(json.dumps(swap(event), ensure_ascii=False), hidden) for event in events if isinstance(event, dict)]


def share(journal: Path, folder: Path, hidden: list[str], locate: Callable | None = None, now: datetime | None = None) -> Path:
    """Write the anonymous copy of this journal, with its review, to a zip in `folder`. Returns the zip's path."""
    from .config import private, private_folder
    from .replay import load
    from .report import ISSUE_URL

    now = now or datetime.now()
    lines = anonymous(load(journal)["events"], hidden)
    events = [json.loads(line) for line in lines]
    about = summary(events)
    route = "-".join(re.sub(r"[^A-Z0-9]", "", part.upper()) or "XXXX" for part in (about["origin"], about["destination"]))
    private_folder(folder)
    path = folder / f"proatc-flight-{now:%Y%m%d-%H%M%S}-{route}.zip"
    path.touch()
    private(path)  # before anything is written into it
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", SHARED_README.format(when=f"{now:%Y-%m-%d %H:%M}", issue=ISSUE_URL, stand_in=STAND_IN))
        archive.writestr("flight.jsonl", "\n".join(lines) + "\n")
        archive.writestr("review.txt", as_text(review(events, locate), about))
    return path
