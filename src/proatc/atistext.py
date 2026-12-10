"""An airport's real digital ATIS, written out for the pilot to read.

The broadcast is the controllers' own shorthand ("ILS APCH RY 1L GPS APCH RY 1R IN USE. TURBOJET ARRIVALS EXP RY 1L").
Here each broadcast (arrival, departure, or one for both) is set out as the window shows it: what the airport is
landing and departing on, with the approach to each runway and the runway arrivals are told to expect, as `datis.py`
reads them for the controllers; the weather in words; and every other sentence with its abbreviations written out.
The text as broadcast is kept beside it. Nothing here decides what a controller says: that is `datis.runways`.
"""

from __future__ import annotations

import re

from .datis import MAX_TEXT, RealRunways, _old

KINDS = {"arr": "Arrival ATIS", "dep": "Departure ATIS", "combined": "ATIS"}
FAMILY_SHOWN = {"ILS": "ILS", "LOC": "localizer", "RNAV": "RNAV (GPS)", "VOR": "VOR", "NDB": "NDB"}
COVER = {"FEW": "few", "SCT": "scattered", "BKN": "broken", "OVC": "overcast", "VV": "vertical visibility"}

# The shorthand of US ATIS broadcasts, word by word. A word not here is shown as it is.
WRITTEN = {
    "ACFT": "aircraft", "ACTV": "active", "ADVS": "advise", "ALS": "approach lights", "APCH": "approach",
    "APCHS": "approaches", "APCHES": "approaches", "ARPT": "airport", "ARR": "arrival", "ARRS": "arrivals",
    "ARVLS": "arrivals", "AVBL": "available", "BTN": "between", "BTWN": "between", "CLSD": "closed", "CTC": "contact",
    "DEP": "departure", "DEPS": "departures", "DEPG": "departing", "DEPTG": "departing", "DEPTS": "departures",
    "EXP": "expect", "FM": "from", "FREQ": "frequency", "GC": "ground control", "CD": "clearance delivery",
    "HAZD": "hazardous", "INFO": "information", "INST": "instrument", "INTXN": "intersection", "LDG": "landing",
    "LGTS": "lights", "LNDG": "landing", "NOTAMS": "NOTAMs", "OPNG": "operating", "OTS": "out of service",
    "PROG": "progress", "RQRD": "required", "RWY": "runway", "RWYS": "runways", "RY": "runway", "RYS": "runways",
    "SIMUL": "simultaneous", "TPNDR": "transponder", "TPNDRS": "transponders", "TWR": "tower", "TWY": "taxiway",
    "TWYS": "taxiways", "UFN": "until further notice", "UNAVBL": "unavailable", "UNUSBL": "unusable",
    "VCNTY": "vicinity", "VCTR": "vectors", "VIS": "visual", "WX": "weather",
}  # fmt: skip
# Kept in capitals once the rest is written in lower case.
CAPITALS = {"ILS", "LOC", "RNAV", "RNP", "GPS", "VOR", "NDB", "DME", "LDA", "PAPI", "VASI", "REIL", "REILS", "MALSR",
            "CAT", "II", "III", "FSS", "ATIS", "IFR", "VFR", "TDZ", "LAHSO", "CPDLC", "PDC", "UTC", "NOTAMs", "AO2"}  # fmt: skip
WIND = re.compile(r"^(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?KT$")
SKY = re.compile(r"^(FEW|SCT|BKN|OVC|VV)(\d{3})(CB|TCU)?$")
HEADER = re.compile(r"^\s*([A-Z]{3,4})\s+(?:(ARR|DEP)\s+)?(?:ATIS\s+)?INFO(?:RMATION)?\s+([A-Z])\s+(\d{4})Z?(?:\s+(SPECIAL))?")
WEATHER = re.compile(r"\b(?:\d{3}|VRB)\d{2,3}(?:G\d{2,3})?KT\b")


def _sentences(text: str) -> list[str]:
    return [part.strip(" .") for part in re.split(r"\.(?:\s+|$)|\.\.\.", text) if part.strip(" .")]


def weather(sentence: str) -> str:
    """'25009KT 10SM FEW012 SCT017 BKN046 24/22 A2996 (TWO NINER NINER SIX) RMK AO2' in words."""
    said = []
    for token in sentence.split(" RMK")[0].split():
        wind, sky = WIND.match(token), SKY.match(token)
        if wind:
            direction = "variable" if wind.group(1) == "VRB" else f"{wind.group(1)}°"
            gusts = f", gusting {int(wind.group(3))} kt" if wind.group(3) else ""
            said.append("wind calm" if wind.group(2).strip("0") == "" else f"wind {direction} at {int(wind.group(2))} kt{gusts}")
        elif re.fullmatch(r"(\d+\s)?\d+(/\d+)?SM", token):
            said.append(f"visibility {token[:-2]} miles")
        elif sky:
            cover = COVER[sky.group(1)]
            said.append(f"{cover} {int(sky.group(2)) * 100:,} ft" + (f" {sky.group(3)}" if sky.group(3) else ""))
        elif token == "CLR" or token == "SKC":
            said.append("sky clear")
        elif re.fullmatch(r"M?\d{2}/M?\d{2}", token):
            temperature, dew = (int(part.replace("M", "-")) for part in token.split("/"))
            said.append(f"temperature {temperature}°C, dew point {dew}°C")
        elif re.fullmatch(r"A\d{4}", token):
            said.append(f"altimeter {token[1:3]}.{token[3:]}")
    text = ", ".join(said)
    return text[:1].upper() + text[1:]


def written(sentence: str, ident: str = "") -> str:
    """A sentence of the broadcast with its shorthand written out: 'RY 19R ALS OTS' is 'Runway 19R approach lights
    out of service'. Runways, frequencies, taxiway letters, the names of approaches and the airport's own code
    (`ident`, 'TPA') stay as they are."""
    kept = CAPITALS | {ident, f"K{ident}"} if ident else CAPITALS
    words = []
    for word in re.split(r"(\s+|,)", sentence):
        bare = word.strip()
        if not bare or bare == ",":
            words.append(word)
            continue
        out = WRITTEN.get(bare, bare)
        if out in kept or bare in kept or any(ch.isdigit() for ch in out) or (len(out) == 1 and out.isalpha()):
            words.append(out if out in kept else out.upper())
        else:
            words.append(out.lower())
    text = "".join(words).strip()
    return text[:1].upper() + text[1:]


def broadcast(entry: dict, now_minutes: int | None = None) -> dict | None:
    """One broadcast as the window shows it: {'kind', 'letter', 'time', 'special', 'weather', 'notes', 'text', 'old'}.
    None for an entry with no text."""
    text = re.sub(r"\s+", " ", str(entry.get("datis") or "")[:MAX_TEXT]).strip()
    if not text:
        return None
    kind = str(entry.get("type") or "combined")
    header = HEADER.match(text)
    sentences = _sentences(text)
    said_weather, notes = "", []
    for index, sentence in enumerate(sentences):
        if index == 0 and header:
            continue  # "TPA ARR INFO D 1414Z SPECIAL": shown as the heading
        if not said_weather and WEATHER.search(sentence):
            said_weather = weather(sentence)
            continue
        if re.fullmatch(r"ADVS? YOU HAVE INFO(?:RMATION)? [A-Z]", sentence) or sentence == "NOTAMS":
            continue
        notes.append(written(sentence, header.group(1) if header else ""))
    time = str(entry.get("time") or (header.group(4) if header else ""))
    return {
        "kind": KINDS.get(kind, "ATIS"),
        "letter": str(entry.get("code") or (header.group(3) if header else "")),
        "time": f"{time}Z" if time else "",
        "special": bool(header and header.group(5)),
        "weather": said_weather,
        "notes": notes,
        "text": text,
        "old": _old(time, now_minutes) if time else False,
    }


def summary(found: RealRunways | None) -> dict:
    """What the controllers take from it: the runways landing, with the approach to each, departing, the runway
    arrivals are told to expect, and the runways closed."""
    if found is None:
        return {"landing": [], "departing": [], "expected": None, "closed": []}
    return {
        "landing": [
            {"runway": runway, "approach": FAMILY_SHOWN.get(found.approach_to(runway) or "", "")} for runway in found.landing
        ],
        "departing": list(found.departing),
        "expected": (f"{found.expected} (jets)" if found.jets_expected else found.expected) if found.expected else None,
        "closed": sorted(found.closed),
    }


def shown(entries: list[dict] | None, found: RealRunways | None, used: bool, now_minutes: int | None = None) -> dict | None:
    """The airport's real ATIS for the window: its broadcasts, what the controllers take from them, and whether they
    do (`used`: on the sim's real weather only). None when there is none."""
    broadcasts = [shown for shown in (broadcast(entry, now_minutes) for entry in entries or []) if shown]
    if not broadcasts:
        return None
    return {"broadcasts": broadcasts, "used": used, **summary(found)}
