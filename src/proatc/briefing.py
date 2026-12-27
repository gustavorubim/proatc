"""What a SimBrief briefing holds for the pilot to read: times, fuel, weights, the levels, each waypoint, the alternates
and the weather it was planned on. The window shows it ("Open plan"); the controllers never read it.

It is a planner's file, not ours: a value that is missing (SimBrief writes `{}`), out of range or not a number is left
out, and the rest is shown. Nothing that says whose account it is (`user_id`, the links to its files) is read. It is
kept with the plan it came with (`FlightPlan.briefing`), in memory only: not in the journal, a saved log, a report or
what the language model is told.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

MAX_POINTS = 600  # waypoints: the longest flights have about two hundred
MAX_ALTERNATES = 4
MAX_TEXT = 200
MAX_ROUTE = 3000
MAX_WEATHER = 3000  # a METAR or a TAF
LONGEST_S = 48 * 3600  # no flight takes longer: a duration beyond it is not one
FIRST_TIME, LAST_TIME = 1_000_000_000, 10_000_000_000  # Unix times that can be a flight's
STAGES = ("CLB", "CRZ", "DSC")


def _dict(value: dict | list | str | None) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    """SimBrief gives one thing as itself, several as a list, none as {}."""
    return value if isinstance(value, list) else [value] if value else []


def _text(value: dict | str | None, longest: int = MAX_TEXT) -> str:
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return ""
    return " ".join(str(value).split())[:longest]


def _number(value: str | None, low: float, high: float) -> float | None:
    """A number SimBrief writes as text, "0380" or "-12.5" or "M071" (minus) or "P06"; None when it is not one, or is
    outside what the thing can be."""
    text = _text(value)
    if text[:1] in ("M", "P"):
        text = ("-" if text[0] == "M" else "") + text[1:]
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) and low <= number <= high else None


def _whole(value: str | None, low: float, high: float) -> int | None:
    number = _number(value, low, high)
    return None if number is None else round(number)


def _amount(value: str | None) -> int | None:
    return _whole(value, 0, 2_000_000)  # fuel or weight, in the plan's unit


def _duration(value: str | None) -> int | None:
    return _whole(value, 0, LONGEST_S)


def _time(value: Any) -> int | None:
    return _whole(value, FIRST_TIME, LAST_TIME)


def _said(values: dict) -> dict:
    """Without what the briefing does not say."""
    return {key: value for key, value in values.items() if value not in (None, "", [])}


def _airport(data: dict) -> dict:
    return _said({
        "ident": _text(data.get("icao_code"), 8).upper(),
        "name": _text(data.get("name")),
        "runway": _text(data.get("plan_rwy"), 4).upper(),
        "elevation_ft": _whole(data.get("elevation"), -2000, 20000),
        "transition_altitude_ft": _whole(data.get("trans_alt"), 1000, 30000),
        "transition_level_ft": _whole(data.get("trans_level"), 1000, 30000),
        "metar": _text(data.get("metar"), MAX_WEATHER),
        "taf": _text(data.get("taf"), MAX_WEATHER),
    })  # fmt: skip


def _alternate(data: dict) -> dict:
    return {**_airport(data), **_said({
        "distance_nm": _whole(data.get("distance"), 0, 12000),
        "level_ft": _whole(data.get("cruise_altitude"), 0, 60000),
        "time_s": _duration(data.get("ete")),
        "fuel": _amount(data.get("burn")),
        "route": _text(data.get("route"), MAX_ROUTE),
    })}  # fmt: skip


def _point(data: dict) -> dict:
    """One waypoint of the navigation log: how it is reached, and what is left when it is."""
    stage = _text(data.get("stage"), 4).upper()
    return _said({
        "ident": _text(data.get("ident"), 12).upper(),
        "name": _text(data.get("name"), 60),
        "via": _text(data.get("via_airway"), 12).upper(),
        "stage": stage if stage in STAGES else "",
        "altitude_ft": _whole(data.get("altitude_feet"), -2000, 60000),
        "distance_nm": _whole(data.get("distance"), 0, 12000),
        "track": _whole(data.get("track_mag"), 0, 360),
        "wind_dir": _whole(data.get("wind_dir"), 0, 360),
        "wind_kt": _whole(data.get("wind_spd"), 0, 400),
        "time_s": _duration(data.get("time_total")),
        "fuel": _amount(data.get("fuel_plan_onboard")),
    })  # fmt: skip


def _steps(text: str) -> list[dict]:
    """The levels of the cruise and where each begins: "KLAX/0360/DAG/0380" is 36,000 ft from KLAX, 38,000 from DAG.
    Empty when it is written any other way."""
    parts = text.split("/")
    steps = []
    for ident, level in zip(parts[::2], parts[1::2], strict=False):
        hundreds = _whole(level, 10, 600)
        if not ident or hundreds is None:
            return []
        steps.append({"from": ident[:20].upper(), "level_ft": hundreds * 100})
    return steps if len(parts) % 2 == 0 else []


def read(data: dict | list | None) -> dict | None:
    """The briefing as the window shows it, or None when it has nothing beyond the route the plan card already has.
    `id` changes when anything in it does."""
    data = _dict(data)
    general, times, fuel, weights = (_dict(data.get(part)) for part in ("general", "times", "fuel", "weights"))
    aircraft, params = _dict(data.get("aircraft")), _dict(data.get("params"))
    points = [_point(_dict(fix)) for fix in _list(_dict(data.get("navlog")).get("fix"))[:MAX_POINTS]]
    units = _text(params.get("units"), 4).lower()
    parts: dict[str, dict[str, Any]] = {
        "times": {
            **{name: _time(times.get(f"est_{name}")) for name in ("out", "off", "on", "in")},
            "airborne_s": _duration(times.get("est_time_enroute")),
            "block_s": _duration(times.get("est_block")),
        },
        "fuel": {
            "taxi": _amount(fuel.get("taxi")),
            "trip": _amount(fuel.get("enroute_burn")),
            "contingency": _amount(fuel.get("contingency")),
            "alternate": _amount(fuel.get("alternate_burn")),
            "reserve": _amount(fuel.get("reserve")),
            "etops": _amount(fuel.get("etops")),
            "extra": _amount(fuel.get("extra")),
            "ramp": _amount(fuel.get("plan_ramp")),
            "takeoff": _amount(fuel.get("plan_takeoff")),
            "landing": _amount(fuel.get("plan_landing")),
        },
        "weights": {
            "passengers": _whole(weights.get("pax_count"), 0, 2000),
            "cargo": _amount(weights.get("cargo")),
            "payload": _amount(weights.get("payload")),
            **{name: _amount(weights.get(f"est_{name}")) for name in ("zfw", "tow", "ldw")},
            **{f"max_{name}": _amount(weights.get(f"max_{name}")) for name in ("zfw", "tow", "ldw")},
        },
        "cruise": {
            "steps": _steps(_text(general.get("stepclimb_string"), 1000)),
            "level_ft": _whole(general.get("initial_altitude"), 1000, 60000),
            "mach": _number(general.get("cruise_mach"), 0.1, 3),
            "tas_kt": _whole(general.get("cruise_tas"), 30, 2000),
            "cost_index": _whole(general.get("costindex"), 0, 9999),
            "wind_component_kt": _whole(general.get("avg_wind_comp"), -400, 400),
            "isa_dev_c": _whole(general.get("avg_temp_dev"), -60, 60),
            "distance_nm": _whole(general.get("route_distance"), 0, 15000),
        },
    }
    made = _said({name: _said(part) or None for name, part in parts.items()} | {
        "points": [point for point in points if "ident" in point],
        "alternates": [each for each in map(_alternate, map(_dict, _list(data.get("alternate"))[:MAX_ALTERNATES])) if "ident" in each],
        "aircraft": _said({"type": _text(aircraft.get("icaocode"), 8).upper(), "name": _text(aircraft.get("name"), 60),
                           "registration": _text(aircraft.get("reg"), 12).upper()}) or None,
        "remarks": _text(general.get("dx_rmk"), 1000),
        "made": _time(params.get("time_generated")),
        "airac": _text(params.get("airac"), 4),
    })  # fmt: skip
    if not any(name in made for name in ("times", "fuel", "weights", "points")):
        return None
    made |= {"origin": _airport(_dict(data.get("origin"))), "destination": _airport(_dict(data.get("destination")))}
    made["units"] = "lb" if units.startswith("lb") else "kg" if units.startswith("kg") else ""
    made["callsign"] = _text(_dict(data.get("atc")).get("callsign"), 12).upper()
    made["route"] = _text(general.get("route"), MAX_ROUTE).upper()
    return {"id": hashlib.sha256(json.dumps(made, sort_keys=True).encode()).hexdigest()[:12], **made}
