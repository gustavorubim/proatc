"""Local WebSocket server that lets the desktop app drive the engine.

Listens on 127.0.0.1 only and requires the token the app passed in PROATC_TOKEN, so
another program or a web page on this machine cannot key the microphone or change the key.

Engine -> app: every event from events.py, plus a "state" message about once a second.
App -> engine: {"cmd": "ptt", "down": bool}, {"cmd": "say", "text": str},
               {"cmd": "click", "text": str, "intent": {...}}, {"cmd": "set_key", "key": str},
               {"cmd": "sound_check"}, {"cmd": "sound_check_answer", "heard": bool | "record" | None}, {"cmd": "report", "hide": bool},
               {"cmd": "xplane_folder", "path": str}, {"cmd": "plan_files"}, {"cmd": "plan_file", "file": str, "cruise": str}

The view for other devices (a phone or tablet on the same network) is a second listener, off
until it is switched on in the settings. It serves the app's own page over plain HTTP: what it
shows can be seen by anyone watching the network, so it shows and allows less than the app.
- Pairing: a code shown on the computer for a few minutes, made new each time and good for one
  device. That device is then given a token of its own, kept by its browser; the computer can
  forget every paired device at once. A source that keeps guessing is refused for a while.
- A paired device sends calls (typed, clicked, asked for), tunes, loads a plan and changes the ATC
  and voice settings. It never keys the computer's microphone, captures a key, runs the sound
  check, writes files, or changes the key, the model, push-to-talk, audio devices or its own
  switch. It is not sent the SimBrief ID, the settings or the paths of saved files.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import secrets
import socket
import threading
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

from websockets.datastructures import Headers
from websockets.http11 import Response
from websockets.sync.server import serve

from . import airac, faacharts, leaving, planfile, soundcheck
from . import phraseology as say
from .airspace import CONTROLLED
from .atis import decoded, pressure_shown, runways_in_use, uses_faa_style
from .builtin import BY_KEY
from .config import PROJECT_DIR, Config, editable_values, load_settings, save_settings, write_whole
from .events import failure
from .flightplan import PlanError, callsign_text, cruise_level, fetch_simbrief, manual
from .hotkeys import ACTIONS
from .intents import Intent
from .llm import check_key
from .mapdata import MapData, MapWorker, line_jobs, tile_jobs
from .navdata import AirportDB, distance_nm
from .outside import read_json
from .procedures import load as load_procedures
from .radio import current_station, monitored, observe
from .routemap import RouteMap, words_not_found
from .traffic import sim_targets
from .voice_loop import Session
from .xpbridge import SimUnavailable, describe, magnetic_variation, same_channel, transmit_radio

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from websockets.sync.server import Server, ServerConnection

    from .centers import AnyStation
    from .engine import Engine
    from .flightplan import FlightPlan
    from .navdata import Airport
    from .simstate import SimState

BACKLOG = 200
CALLSIGN_MAX = 40  # characters read of a callsign as typed: "Cirrus four Golf Romeo"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I: the code is typed on a phone
MAX_BAD_CODES = 5  # wrong pairing codes from one source within LOCKOUT_S before it is refused for a while
LOCKOUT_S = 300
MAX_BAD_PAIRING = 40  # wrong codes from anywhere while a pairing window is open before it closes
MAX_SOURCES = 256  # addresses whose wrong codes are remembered; older ones are forgotten first
MAX_REMOTE_CONNECTIONS = 16  # connections from other devices at once, counted from the moment one is accepted
REMOTE_OPEN_TIMEOUT_S = 5  # a connection from another device that has not finished its handshake by then is closed
PAIRING_WINDOW_S = 300  # how long a pairing code shown on the computer is good for
MAX_DEVICES = 8  # paired devices kept; the oldest is forgotten first
DEVICE_DAYS = 30  # a paired device must pair again after this: its token crosses the network in the clear
DEVICE_RECHECK_S = 5  # how often connected devices are checked against the paired ones, on a thread of its own
OUTBOX = BACKLOG + 64  # messages waiting for one connection: a client this far behind is cut off
CLOSE_WAIT_S = 5  # a connection being cut off that does not close by then is dropped
# What a paired device may do. Everything else is the computer's: the microphone, the settings that are not
# about ATC or voices, the key and the model, files, the sound check.
REMOTE_COMMANDS = frozenset(("say", "click", "phrase", "explain", "what_next", "debrief", "tune", "chart", "simbrief",
                             "plan", "callsign", "rules", "clear_plan", "new_flight", "settings", "map_tiles", "map_lines",
                             "map_route", "briefing", "charts", "chart_page", "plan_files", "plan_file"))  # fmt: skip
REMOTE_SETTINGS = frozenset(("atc", "tts", "radio"))
# Calls that may cost the user's OpenRouter credit: a paired device makes no more than this many a minute.
PAID_COMMANDS = frozenset(("say", "click", "phrase", "explain", "what_next", "debrief"))
REMOTE_PAID_PER_MINUTE = 10  # for each paired device, however often it reconnects
REMOTE_PAID_PER_HOUR = 120  # for all paired devices together: what they can spend of the key's credit
# Free to the user but work for the computer (a download, a chart, a settings write): a budget for each device,
# and the downloads and charts one at a time for all of them.
REMOTE_BUSY_COMMANDS = frozenset(("chart", "simbrief", "tune", "settings", "plan", "callsign", "charts", "chart_page",
                                  "rules", "clear_plan", "new_flight", "briefing", "plan_files", "plan_file"))  # fmt: skip
REMOTE_BUSY_PER_MINUTE = 30
# The map has a budget of its own. While it is moved the page asks for tiles every 0.3 s at most, and for its lines when
# it has been still as long (ASK_AFTER_MS in TrafficMap.tsx): 200 a minute of each, if a hand never rested.
REMOTE_MAP_COMMANDS = frozenset(("map_tiles", "map_lines", "map_route"))
REMOTE_MAP_PER_MINUTE = 400
REMOTE_SLOW_COMMANDS = frozenset(("chart", "simbrief"))
# Commands that wait for the network or read much from disk. Each connection does these one after another beside its
# others: the talk button let go of while a plan is fetched was heard only when the plan had come.
SLOW_COMMANDS = frozenset(("chart", "simbrief", "plan", "clear_plan", "set_key", "report", "review_flight", "share_flight",
                           "save_log", "settings", "remove_hotkey", "builtin", "charts", "chart_page", "plan_files", "plan_file",
                           "choose_plan_file"))  # fmt: skip
CHART_COMMANDS = frozenset(("charts", "chart_page"))  # their answer is one the window waits for: a refusal is one too
TUNE_ASKED_S = 0.2  # as long as the sim usually needs to be asked for a frequency, not to take it
SLOW_WAITING = 16  # of those, for one connection: beyond it, it is not read until one is done
# Events for the computer's own window only: they name files on it, or its keys.
PRIVATE_EVENTS = frozenset(("hotkeys", "log_saved", "report_saved", "flight_review", "flight_shared", "xplane_folder"))
# Parts of the state a paired device is not sent: the SimBrief ID, the settings (a local model's address may
# carry a password), this computer's checks, the pairing code, the sound check.
PRIVATE_STATE = ("simbrief_user", "settings", "hotkeys", "computer", "remote", "sound_check", "builtin", "model_test")
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".json": "application/json",
}


def web_dir() -> Path | None:
    """The app's built page, which the desktop app points to. None from a bare `proatc serve`."""
    folder = os.environ.get("PROATC_WEB_DIR")
    return Path(folder) if folder and (Path(folder) / "index.html").exists() else None


def page_files() -> dict[str, Path]:
    """The page's files by the name a browser asks for them: 'index.html', 'assets/app.js'."""
    root = web_dir()
    if root is None:
        return {}
    root = root.resolve()
    if root != _PAGE_FILES[0]:
        files = {}
        for path in root.rglob("*"):
            if path.is_file() and not path.is_symlink() and path.suffix.lower() in CONTENT_TYPES:
                files[path.relative_to(root).as_posix()] = path
        _PAGE_FILES[:] = [root, files]
    return _PAGE_FILES[1]


_PAGE_FILES: list = [None, {}]  # (the folder, its files): the page does not change while the app runs


def for_remote(state: dict) -> dict:
    """The state as a paired device is sent it: without what is the computer's own, such as its keyboard's
    push-to-talk key (a device cannot key the computer's microphone)."""
    shown = {key: value for key, value in state.items() if key not in PRIVATE_STATE}
    if isinstance(shown.get("status"), dict):
        shown["status"] = {key: value for key, value in shown["status"].items() if key != "ptt_key"}
    return shown


def lan_address() -> str:
    """This machine's address on the local network. Nothing is sent: connecting a UDP socket only picks a route."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def new_code() -> str:
    """A pairing code: eight characters a person can read off one screen and type on another."""
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _device_entries(now: float | None = None) -> list[dict]:
    """The paired devices still allowed in: the hash of each one's token (what is kept on disk lets nobody in)
    and when it paired. A device paired before pairing had an age (a bare hash) counts from now."""
    now = time.time() if now is None else now
    found = load_settings().get("remote_devices")
    entries = []
    for entry in found if isinstance(found, list) else []:
        if isinstance(entry, str):
            entry = {"hash": entry, "paired": now}
        if isinstance(entry, dict) and isinstance(entry.get("hash"), str) and isinstance(entry.get("paired"), (int, float)):
            if now - entry["paired"] < DEVICE_DAYS * 86400:
                entries.append({"hash": entry["hash"], "paired": entry["paired"]})
    return entries


def paired_devices() -> list[str]:
    """The hashes of the paired devices' tokens that still let them in."""
    return [entry["hash"] for entry in _device_entries()]


def save_key(key: str) -> None:
    """Store the OpenRouter key in .env, replacing any existing one. Readable by this user only."""
    if any(c in key for c in "\r\n\0") or not key.isprintable():
        raise ValueError("That does not look like an OpenRouter key.")
    env = PROJECT_DIR / ".env"
    lines = env.read_text(encoding="utf-8-sig").splitlines() if env.exists() else []
    lines = [line for line in lines if not line.strip().startswith("OPENROUTER_API_KEY")]
    lines.append(f"OPENROUTER_API_KEY={key}")
    write_whole(env, "\n".join(lines) + "\n")  # readable by this user only, as every file written so


def to_intent(data: dict) -> Intent:
    return Intent.from_dict(data)


LIST_WITHIN_NM = 8  # the airport the aircraft is at
DESTINATION_WITHIN_NM = 80  # further out, the destination's frequencies are the ones wanted
CONTROLLED_WITHIN_NM = 40  # with no plan: the nearest airport that has a controller


def airport_to_list(session: Session, db: AirportDB, raw: SimState) -> Airport | None:
    """The airport whose frequencies the app lists while no airport's station is tuned."""
    lat, lon = raw["lat"], raw["lon"]
    close = [airport for _, airport in db.nearest(lat, lon, LIST_WITHIN_NM, 6) if airport.freqs]
    if close:
        return close[0]
    plan = session.engine.flight.plan
    if plan and plan.destination and not raw.get("on_ground", True):
        destination = db.airport(plan.destination)
        if destination and destination.freqs and distance_nm(lat, lon, destination.lat, destination.lon) <= DESTINATION_WITHIN_NM:
            return destination
    for _, airport in db.nearest(lat, lon, CONTROLLED_WITHIN_NM, 40):
        if any(freq.kind in ("tower", "approach") for freq in airport.freqs):
            return airport
    return None


TRAFFIC_SHOWN = 150  # aircraft on the traffic map, the nearest first
TRAFFIC_AIRPORTS = 25  # airports drawn on it
TRAFFIC_RUNWAY_M = 1200  # an airport is drawn when it has a runway this long, or a tower
TRAFFIC_MOVED_NM = 8  # the airports around are looked up again after this much flying


def _airports_around(session: Session, db: AirportDB, lat: float, lon: float, radius_nm: float) -> list[dict]:
    """The airports the traffic map draws, with their runways. Looked up again only after some flying."""
    kept = getattr(session, "_traffic_airports", None)
    if kept and kept[2] == radius_nm and distance_nm(lat, lon, kept[0], kept[1]) < TRAFFIC_MOVED_NM:
        return kept[3]
    found = []
    for _, airport in db.nearest(lat, lon, radius_nm + TRAFFIC_MOVED_NM, 400):
        towered = any(freq.kind == "tower" for freq in airport.freqs)
        if not airport.runways or not (towered or max(runway.length_m for runway in airport.runways) >= TRAFFIC_RUNWAY_M):
            continue
        found.append(
            {
                "ident": airport.ident,
                "name": airport.name,
                "lat": round(airport.lat, 5),
                "lon": round(airport.lon, 5),
                "runways": [
                    [
                        [runway.end1, round(runway.lat1, 5), round(runway.lon1, 5)],
                        [runway.end2, round(runway.lat2, 5), round(runway.lon2, 5)],
                    ]
                    for runway in airport.runways
                ],
            }
        )
        if len(found) >= TRAFFIC_AIRPORTS:
            break
    session._traffic_airports = (lat, lon, radius_nm, found)
    return found


def map_data(session: Session) -> MapData | None:
    """What the traffic map can draw under the aircraft, from this X-Plane's files. None until the session has
    read the sim's data."""
    if not getattr(session, "ready", False) or getattr(session, "db", None) is None:
        return None
    found = getattr(session, "map_data", None)
    if found is None:
        found = session.map_data = MapData(session.db.xplane_root, getattr(session.engine, "airspace", None))
    return found


def route_map(session: Session) -> RouteMap:
    """The flight plan as the traffic map draws it, kept with the session: which leg the aircraft was last on."""
    found = getattr(session, "route_map", None)
    if found is None:
        found = session.route_map = RouteMap()
    return found


# What the map is told of the feed while real-world traffic is switched off: nothing is asked of anyone.
NO_FEED = {"source": "", "attribution": "", "recorded": False, "count": 0, "age_s": None, "error": "", "requests_left": None}


def traffic_view(session: Session, db: AirportDB, raw: SimState) -> dict | None:
    """The map of what is around the user's aircraft: the airports nearby, the sim's own aircraft, the flight plan
    and how it is being followed, and, while real-world traffic is on, the real aircraft and which of them the
    controller is fitting the user in with. With it off the map is drawn all the same, from what is on this
    computer: nothing here starts the feed or asks anything of the network. None until the sim gives a position."""
    if "lat" not in raw:
        return None
    feed = session.real_traffic
    radius_nm = feed.radius_nm if feed is not None else session.config.atc.real_traffic_radius_nm
    layers = map_data(session)
    with session.engine.lock:  # the radio's thread changes these as it decides
        against, waiting = session.engine.fit.against(), session.engine.fit.waiting()
    party = getattr(getattr(session, "broadcaster", None), "party", None)
    talking = party.speaking() if party is not None else set()  # the aircraft just heard on the frequency
    here = (raw["lat"], raw["lon"])
    route = route_map(session).progress(session.engine, raw)
    shown = []
    for entry in raw.get("real_traffic") or []:
        shown.append(
            {
                "id": entry["id"],
                "lat": entry["lat"],
                "lon": entry["lon"],
                "alt": None if entry["altitude_ft"] is None else round(entry["altitude_ft"] / 25) * 25,
                "hdg": None if entry["heading_true"] is None else round(entry["heading_true"]),
                "gs": entry["speed_kt"],
                "vs": round(entry["vertical_fpm"] / 100) * 100,
                "ground": entry["on_ground"],
                "callsign": entry["callsign"],
                "kind": entry["kind"],
                "nm": entry["distance_nm"],
                "ignored": entry["ignored"],
                "role": against.get(entry["id"], ""),
                "talking": entry["id"] in talking,
            }
        )
    for target in sim_targets(raw):
        shown.append(
            {
                "id": target.ident,
                "lat": round(target.lat, 5),
                "lon": round(target.lon, 5),
                "alt": round(target.altitude_ft / 25) * 25,
                "hdg": round(target.heading_true),
                "gs": 0,
                "vs": round(target.vertical_fpm / 100) * 100,
                "ground": target.on_ground,
                "callsign": "",
                "kind": target.kind,
                "nm": round(distance_nm(*here, target.lat, target.lon), 1),
                "ignored": "",
                "role": against.get(target.ident, ""),
                "sim": True,
            }
        )
    shown.sort(key=lambda one: one["nm"] if one["nm"] is not None else 1e9)
    if feed is not None:
        status = {
            **feed.status(),
            "waiting": waiting,
            # The runways real aircraft are seen using, while the controllers read them (realrunways.py).
            "runways": feed.runways.summary() if session.engine.runway_watch is not None else {},
        }
    else:
        status = {**NO_FEED, "radius_nm": round(radius_nm), "waiting": waiting, "runways": {}, "off": True}
    return {
        "status": status,
        "own": {
            "lat": round(raw["lat"], 5),
            "lon": round(raw["lon"], 5),
            "heading": round(raw.get("heading_true", raw.get("heading_mag")) or 0.0) % 360,
            "altitude_ft": round((raw.get("elevation_m") or 0.0) / 0.3048 / 25) * 25,
            "on_ground": bool(raw.get("on_ground", True)),
        },
        "targets": shown[:TRAFFIC_SHOWN],
        # What can be drawn under the aircraft from this X-Plane's own files: the map offers a switch for each.
        # The flight plan is one of them, offered while there is one.
        "layers": {**(layers.has() if layers is not None else {}), "route": route is not None},
        "airports": _airports_around(session, db, raw["lat"], raw["lon"], radius_nm),
        # Which waypoint is next and how far off the track the aircraft is. The points themselves are sent once,
        # when the window asks for them (`map_route`), and asked for again when `id` changes.
        "route": route,
    }


def plan_warning(session: Session, plan: FlightPlan | None) -> str:
    """What there is to say about a flight plan made on another AIRAC cycle than the sim's navigation data
    (airac.py), worked out once for each plan. The procedures are read from the sim's files and not through the
    engine: this runs on the window's thread as well."""
    checked, text = getattr(session, "_plan_warning", (None, ""))
    if plan is not checked:
        nav = getattr(session, "navdata", None)
        text = airac.plan_warning(nav, plan, lambda ident: load_procedures(session.db.xplane_root, ident)) if plan else ""
        session._plan_warning = (plan, text)
    return text


def navdata_view(session: Session) -> dict | None:
    """The AIRAC cycle of the sim's navigation data against the calendar and the flight plan. None: no data found."""
    nav = getattr(session, "navdata", None)
    if nav is None:
        return None
    plan = session.engine.flight.plan if session.ready else None
    return {**airac.status(nav), "plan": (plan.airac or "") if plan else "", "warning": plan_warning(session, plan)}


def flight_view(engine: Engine) -> dict:
    """The flight as ATC has it and, until a controller has cleared it, whether it is taken for I F R or V F R, and
    whether that was said or is only what a flight like it is taken for."""
    taken = engine.rules_taken()
    said, note = engine.flight.said_rules if taken else None, engine.flight.sid_note
    return {
        **engine.summary(),
        **({"rules_taken": taken} if taken else {}),
        **({"rules_said": said} if said in ("IFR", "VFR") else {}),
        **({"sid_note": note} if note else {}),
    }


def left_out(session: Session) -> list[str]:
    """The words of a route typed in, or read from a file, that nothing in the sim's data has the name of, worked out once for each plan and
    each airport it is taken to leave from."""
    engine = session.engine
    plan = engine.flight.plan
    if plan is None or plan.source not in ("manual", "file") or not plan.route:
        return []
    with engine.lock:
        origin = engine.leaving_from()
        key, words = getattr(session, "_left_out", (None, []))
        now = (id(plan), origin.ident if origin else None)
        if key != now:
            words = words_not_found(engine)
            session._left_out = (now, words)
    return words


def plan_view(engine: Engine, missing: list[str] | None = None) -> dict:
    """The plan card: the plan as ATC has it, the words of its route that were not found, and the names of its briefing
    and of its charts when there are any to open."""
    plan, charts, left = engine.flight.plan, faacharts.key(engine), engine.left_from()
    assert plan is not None, "shown only when there is one"
    return {
        **({"origin": left.ident} if left else {}),  # where the plan itself does not say
        **plan.summary(),
        **({"briefing": plan.briefing["id"]} if plan.briefing else {}),
        **({"charts": charts} if charts else {}),
        **({"not_found": missing} if missing else {}),
    }


def plan_files(session: Session) -> planfile.PlanFiles:
    """The plans the sim's folder has. One for the session, whichever window asks first."""
    return session.__dict__.setdefault("_plan_files", planfile.PlanFiles())


def plan_files_view(session: Session, elsewhere: bool, chosen: str = "") -> dict:
    """The plan files to choose from, each as it would be flown or with the reason why not, the newest first.
    `elsewhere`: with the files chosen from other folders. `chosen`: the one just added, for the window to open."""
    engine, root = session.engine, session.db.xplane_root
    listed, more = plan_files(session).listed(root, engine.airways, engine.navfix, elsewhere)
    here = engine.left_from()
    cruises = load_settings().get("plan_cruise")
    files = []
    for file, name, saved, plan in listed:
        shown: dict[str, Any] = {"file": file, "name": name, "saved": saved}
        if isinstance(plan, PlanError):
            files.append({**shown, "error": str(plan)})
            continue
        origin = session.db.airport(plan.origin) if plan.origin else None
        cruise = planfile.remembered_cruise(cruises, file, plan.cruise_ft)
        files.append({
            **shown, **{key: value for key, value in plan.summary().items() if key not in ("source", "cruise_ft")},
            **({"cruise_ft": cruise} if cruise else {}),
            **({"here": True} if here and origin and origin.ident == here.ident else {}),
        })  # fmt: skip
    folder = bool(root) and (Path(root) / planfile.FOLDER).is_dir()
    return {"type": "plan_files", "folder": folder, "files": files, "more": more,
            **({"at": here.ident} if here else {}), **({"chosen": chosen} if chosen else {})}  # fmt: skip


def load_plan_file(session: Session, file: str, cruise: str, elsewhere: bool) -> FlightPlan:
    """Load one file of the list. `cruise`: as the pilot gave it; empty for the file's own, or the one given for it before."""
    engine, files = session.engine, plan_files(session)
    plan, path, stamp = files.open(file, session.db.xplane_root, engine.airways, engine.navfix, elsewhere)
    kept, written = load_settings().get("plan_cruise"), plan.cruise_ft
    plan.cruise_ft = cruise_level(cruise) or planfile.remembered_cruise(kept, file, written)
    if plan.cruise_ft is None and "VFR" not in (engine.flight.said_rules, engine.flight.rules):
        raise PlanError("The file does not say how high the flight is planned: give the cruise level.")
    files.use(path, stamp)
    session.set_plan(plan)
    if plan.cruise_ft is not None and plan.cruise_ft != planfile.remembered_cruise(kept, file, written):
        try:
            save_settings({"plan_cruise": planfile.remember_cruise(kept, file, plan.cruise_ft, written)})
        except OSError:
            pass  # it is asked for again the next time
    return plan


def _part(failed: list | None, name: str, make: Callable, default: list | str | tuple | None = None) -> Any:
    """One part of the window's state. A part that fails is left out, and the rest is still shown: with `failed`,
    the failure is added to it; without (in the tests), it is raised."""
    if failed is None:
        return make()
    try:
        return make()
    except Exception as error:
        failed.append((name, error))
        return default


def connection(session: Session) -> dict | None:
    """The link to X-Plane as the window shows it: whether data comes in, how old it is, and why not (xpbridge)."""
    bridge = session.bridge if session.ready else None
    status = getattr(bridge, "status", None)
    if bridge is None or status is None:
        return None
    found = dict(status())
    found["paused"] = bool(found["connected"] and bridge.snapshot().get("paused"))
    return found


def model_name(session: Session) -> str:
    """The language model in use, as the app shows it."""
    llm = session.config.llm
    if llm.provider == "builtin":
        return BY_KEY[llm.builtin_model].name if llm.builtin_model in BY_KEY else ""
    return llm.local_model if llm.provider == "local" else llm.model


def build_state(session: Session, db: AirportDB | None, failed: list | None = None) -> dict:
    """Everything the app shows that is not a one-off event."""
    config = session.config
    state: dict = {
        "type": "state",
        "ready": session.ready,
        "status": {
            "sim": bool(session.ready and session.bridge.connected),
            "has_key": session.controller is not None,
            "model": model_name(session),
            "provider": config.llm.provider,
            "ptt_key": session.talk_key(),
            "stt_device": session.stt.device if session.ready else None,
            "copilot": config.atc.copilot,
            "copilot_help": config.atc.copilot_help,  # here and not only in the settings: a paired device has the button too
        },
        "aircraft": None,
        "radio": None,
        "airport": None,
        "flight": None,
        "plan": None,
        "simbrief_user": _part(failed, "SimBrief name", lambda: str(load_settings().get("simbrief_user") or ""), ""),
        "callsign_set": str(getattr(getattr(session, "bridge", None), "callsign", "") or ""),
        "suggestions": [],
        "airspace": [],
        "centre": None,
        "map": None,
        "traffic": None,
        "datalink": _part(failed, "datalink", lambda: session.datalink.status() if session.datalink else None),
        "navdata": _part(failed, "navigation data", lambda: navdata_view(session)),
        "settings": {"values": editable_values(config), "options": session.options, "capturing": session.capturing},
        "hotkeys": _part(failed, "hotkeys", lambda: session.hotkeys.view()),
        "cost": {**session.usage, "cost": round(session.usage["cost"], 5)},
        "computer": session.computer,
        "builtin": _part(failed, "built-in model", lambda: session.builtin.status()),
        "model_test": session.model_test,
        "sound_check": {"running": session._checking, "last": session.last_sound_check},
    }
    state["status"]["xplane"] = _part(failed, "X-Plane connection", lambda: connection(session), None)
    if session.joystick:
        state["settings"]["options"] = {**session.options, "joysticks": list(session.joystick.names)}
    if session.ready and session.engine.flight.plan:
        state["plan"] = _part(failed, "flight plan", lambda: plan_view(session.engine, left_out(session)))
        if state["plan"] and state["plan"].get("source") == "file":
            again = _part(failed, "plan file", lambda: plan_files(session).saved_again())
            if again:
                state["plan"]["saved_again"] = again
    if not state["status"]["sim"] or db is None:  # none yet: the session became ready a moment ago
        return state
    raw = session.bridge.snapshot()
    khz, station = _part(failed, "aircraft and radio", lambda: _radio(state, session, db, raw), (None, None))
    airport, issue = _part(failed, "airport", lambda: _airport(state, session, db, raw, khz, station), (None, None))
    _part(failed, "centre", lambda: _centre(state, db, raw, khz))
    state["flight"] = _part(failed, "flight", lambda: flight_view(session.engine))
    state["map"] = _part(failed, "airport map", lambda: session.engine.taxi_map(raw))
    state["traffic"] = _part(failed, "traffic map", lambda: traffic_view(session, db, raw))
    state["airspace"] = _part(failed, "airspace", lambda: _airspace(session, raw), [])
    # A hand-off frequency stops being offered once it is tuned. The engine keeps it until a call is made on
    # it (the copilot checks in on it): this thread only reads it.
    pending = (state["flight"] or {}).get("next_frequency")
    if pending and khz and same_channel(int(round(float(pending) * 1000)), khz):
        state["flight"].pop("next_frequency", None)
    state["status"]["can_tune"] = config.sim.allow_tuning
    if station and station.kind != "atis":
        state["suggestions"] = _part(failed, "suggested calls", lambda: session.engine.suggestions(station, issue, raw), [])
    return state


def _radio(state: dict, session: Session, db: AirportDB, raw: SimState) -> tuple:
    """The aircraft and its radios. Returns the tuned frequency and the station on it."""
    config = session.config
    state["aircraft"] = describe(raw)
    filed = session.engine.filed_callsign(raw) if session.ready and "callsign" in state["aircraft"] else None
    if filed:
        state["aircraft"]["callsign"] = filed  # what the controllers call it
    khz, station = current_station(db, raw)
    state["radio"] = {
        "mhz": f"{khz / 1000:.3f}" if khz else None,
        "off": transmit_radio(raw) if transmit_radio(raw) in (raw.get("radios_off") or ()) else None,
        "station": {"callsign": station.callsign, "kind": station.kind,
                    "airport": station.airport.ident if station.airport else None,
                    "distance_nm": round(station.distance_nm, 1)} if station else None,
    }  # fmt: skip
    other, listened = monitored(db, raw)
    if other["khz"]:
        state["radio"]["second"] = {
            "radio": other["radio"],
            "mhz": f"{other['khz'] / 1000:.3f}",
            "listening": other["listening"] and config.atc.second_radio,
            "station": listened.callsign if listened else None,
            "kind": listened.kind if listened else None,
        }
    return khz, station


def _airport(state: dict, session: Session, db: AirportDB, raw: SimState, khz: int, station: AnyStation | None) -> tuple:
    """The airport the aircraft is at or talking to, with its weather. Returns it and its ATIS."""
    # On the ground: the airport the aircraft is at, whatever the radio was left on.
    airport = station.airport if station else None
    airport = session.engine.standing_at(raw, airport) or airport
    if airport is None and "lat" in raw:
        airport = airport_to_list(session, db, raw)
    issue = None
    if airport:
        weather = observe(db, airport, raw)
        issue = session.book.current(airport, weather, raw.get("zulu_seconds") or 0.0) if weather else None
        faa = uses_faa_style(airport.ident)
        info: dict[str, Any] = {
            "ident": airport.ident,
            "name": airport.name,
            "frequencies": [
                {"mhz": f"{f.khz / 1000:.3f}", "kind": f.kind, "label": f.label, "tuned": bool(khz and abs(f.khz - khz) <= 5)}
                for f in sorted(airport.freqs, key=lambda f: ("atis delivery ground tower departure approach unicom".split().index(f.kind), f.khz))
            ],
        }  # fmt: skip
        if issue:
            w = issue.weather
            direction = round(((w.wind_dir_true + magnetic_variation(raw)) % 360) / 10) * 10 or 360
            info.update(
                atis_letter=issue.letter,
                atis_name=say.letter(issue.letter),
                runways_in_use=runways_in_use(airport, w.wind_dir_true, w.wind_kt),
                wind="calm" if w.wind_kt < 1 else f"{direction:03d}° / {round(w.wind_kt)} kt",
                pressure=("" if faa else "QNH ") + pressure_shown(w.qnh_hpa, faa),
                temperature=f"{round(w.temperature_c)}°C",
                atis=decoded(airport, w, issue.letter, issue.zulu_seconds, magnetic_variation(raw)),
            )
        real = session.engine.real_atis_shown(airport, raw)
        if real:
            info["real_atis"] = real
        state["airport"] = info
    return airport, issue


def _centre(state: dict, db: AirportDB, raw: SimState, khz: int) -> None:
    centre = getattr(db, "centers", None)
    if centre and "lat" in raw and not raw.get("on_ground", True):
        # The centre for where the aircraft is: the way back for a pilot left on a frequency nobody answers.
        place = (raw["lat"], raw["lon"], (raw.get("elevation_m") or 0.0) / 0.3048)
        here = centre.at(*place)
        if here and here.freqs_khz:
            tuned = next((f for f in here.freqs_khz if khz and abs(f - khz) <= 5), None)
            working = tuned or centre.station_for(here, place, db).khz
            state["centre"] = {
                "mhz": f"{working / 1000:.3f}",
                "callsign": here.callsign,
                "tuned": bool(khz and abs(working - khz) <= 5),
            }


def _airspace(session: Session, raw: SimState) -> list:
    index = session.engine.airspace
    if not index or "lat" not in raw:
        return []
    feet = (raw.get("elevation_m") or 0.0) / 0.3048
    inside = [space for space in index.at(raw["lat"], raw["lon"], feet) if space.kind in CONTROLLED or space.area <= 1.0]
    return [space.describe() for space in inside[:2]]


class Outbox:
    """What waits to be sent to one connection, sent by a thread of its own: a client that stops reading holds up
    only itself, never the others or the checks of paired devices, and is cut off once OUTBOX messages wait."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.queue: queue.Queue = queue.Queue(maxsize=OUTBOX)
        threading.Thread(target=self._send, name="app-outbox", daemon=True).start()

    def _send(self) -> None:
        while (text := self.queue.get()) is not None:
            try:
                self.connection.send(text)
            except Exception:
                return  # closed: its handler tidies up

    def put(self, text: str) -> bool:
        try:
            self.queue.put_nowait(text)
            return True
        except queue.Full:
            return False

    def end(self) -> None:
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass  # stuck on a client that does not read: dropping the connection ends it


def _drop(connection: Any) -> None:
    """End a connection at once, without the closing handshake a client that does not read would never finish."""
    try:
        connection.socket.shutdown(socket.SHUT_RDWR)
    except (OSError, AttributeError):
        pass  # gone already


def _cut_off(connection: Any, reason: str) -> None:
    """Close a connection with a reason the page can show, without waiting for it here; dropped if it hangs."""

    def close() -> None:
        closer = threading.Thread(target=_quietly, args=(lambda: connection.close(1008, reason),), daemon=True, name="cut-off")
        closer.start()
        closer.join(CLOSE_WAIT_S)
        if closer.is_alive():
            _drop(connection)

    threading.Thread(target=close, name="app-cut-off", daemon=True).start()


def _quietly(action: Callable) -> None:
    try:
        action()
    except Exception:
        pass  # a connection gone already


class AppServer:
    def __init__(self, config: Config, port: int, token: str) -> None:
        self.port, self.token = port, token
        self.session = Session(config, emit=self.emit)
        self.session.download_models = self.session.ask_folder = True
        self.clients: set = set()
        self.backlog: deque = deque(maxlen=BACKLOG)
        self._loading: dict | None = None  # the last loading percentage sent
        self.lock = threading.Lock()
        self._last_state = ""
        self._reported: set[str] = set()  # faults in the window's state already said, each said once
        self.remote: Server | None = None  # the listener for other devices, while it is switched on
        self.remote_clients: set = set()  # connections from paired devices
        self._bad_codes: dict[str, deque] = {}  # source address -> when its wrong codes came
        self._remote_slots = threading.BoundedSemaphore(MAX_REMOTE_CONNECTIONS)
        self._busy: dict[str, deque] = {}  # paired device -> when its busy commands came
        self._mapped: dict[str, deque] = {}  # paired device -> when its map asked for something
        self._slow_work = threading.Lock()  # a download or a chart for another device, one at a time
        self.charts = faacharts.Library()  # the FAA's charts, downloaded when they are first opened
        self._map = MapWorker()  # the ground, water, borders and airspace under the traffic map, made off this thread
        self._bad_pairing = 0  # wrong codes from anywhere while the pairing window is open
        self._code = ""  # the pairing code while a pairing window is open
        self._pairing_until = 0.0
        self._paid: dict[str, deque] = {}  # paired device (its token's hash) -> when its paid calls came
        self._paid_all: deque = deque(maxlen=REMOTE_PAID_PER_HOUR)  # every paired device's paid calls
        self._device_of: dict = {}  # paired connection -> its device (the hash of its token)
        self._expires: dict = {}  # paired connection -> when its device must pair again (time.time())
        self._outbox: dict = {}  # every connection -> what waits to be sent to it
        self._typing: set = set()  # the windows with the keyboard in a text field: letters there are not hotkeys
        self._ptt_owner: ServerConnection | None = None  # the connection that keyed the microphone, while it is keyed
        self._last_remote_state: str | None = ""
        self._address = lan_address()
        if load_settings().get("remote_devices"):
            try:
                save_settings({"remote_devices": _device_entries()})  # an age for each, and the expired gone
            except OSError:
                pass  # done at the next start: the expired are not let in meanwhile either
        # The paired devices, held in memory: signing in reads no file. Read again by the check every few seconds
        # (which also notices a change made outside the app) and set when a device pairs or all are forgotten.
        self._entries: list[dict] = _device_entries()

    # ---- outgoing -----------------------------------------------------------

    def emit(self, event: dict) -> None:
        if event.get("type") == "loading":
            self._loading = event  # a window that opens later is told only how far start-up is now
        elif event.get("type") not in ("tx", "calling", "hotkeys"):  # about this moment: nothing to a window that opens later
            self.backlog.append(event)
        self._broadcast(json.dumps(event), None if event.get("type") in PRIVATE_EVENTS else json.dumps(event))
        if event.get("type") in ("status", "error", "info"):
            print(event["text"].strip(), flush=True)  # also in the engine's own log

    def _flush(self, timeout: float = 2.0) -> None:
        """Wait, a little, for what waits to be sent to every window to have gone: the engine is about to stop."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self.lock:
                waiting = any(not outbox.queue.empty() for outbox in self._outbox.values())
            if not waiting:
                break
            time.sleep(0.05)
        time.sleep(0.1)  # the last one may still be on its way out

    def _to(self, connection: Any, event: dict) -> bool:
        """An answer for one window only, and not kept for windows that open later. False when it has gone, or
        is not reading."""
        with self.lock:
            outbox = self._outbox.get(connection)
        return outbox is not None and bool(outbox.put(json.dumps(event)))

    def _broadcast(self, message: str, remote_message: str | None = None) -> None:
        """`message` to the computer's window, `remote_message` to paired devices (None: not to them)."""
        with self.lock:
            targets = [(client, self._outbox[client], client in self.remote_clients) for client in self.clients]
        behind = []
        for client, outbox, remote in targets:
            text = remote_message if remote else message
            if text is not None and not outbox.put(text):
                behind.append(client)
        for client in behind:  # stopped reading: cut off, without waiting on it
            with self.lock:
                self._unregister(client)
            _drop(client)

    def _unregister(self, connection: Any) -> None:
        """Nothing more is sent to a connection or taken from it as a paired device. Called with the lock held."""
        self.clients.discard(connection)
        self.remote_clients.discard(connection)
        self._map.forget(connection)
        self._device_of.pop(connection, None)
        self._expires.pop(connection, None)
        outbox = self._outbox.pop(connection, None)
        if outbox is not None:
            outbox.end()

    def _sweep_loop(self) -> None:
        """Check connected devices against the paired ones, apart from sending: a client that does not read
        cannot hold it up."""
        stop = threading.Event()
        while not stop.wait(DEVICE_RECHECK_S):
            try:
                self.cut_off_unpaired()
            except Exception as error:
                print(f"device check: {type(error).__name__}", flush=True)

    def _state_loop(self) -> None:
        db = None
        stop = threading.Event()
        while not stop.wait(0.7):
            failed: list = []
            shown: tuple = ([], None)
            message: str | None
            remote_message: str | None
            try:
                if self.session.ready and db is None:
                    db = AirportDB()
                    db.centers, db.metars = self.session.centers, self.session.metars
                state = build_state(self.session, db, failed)
                state["remote"] = self.remote_info()
                remote_message = json.dumps(for_remote(state))
                shown = (state["suggestions"], (state["flight"] or {}).get("next_frequency"))
                state["suggestions"] = self.session.hotkeys.marked(state["suggestions"])
                message = json.dumps(state)
            except Exception as error:
                failed.append(("window", error))
                message = remote_message = None
            self._report(failed)
            if message is None:
                continue  # the window keeps what it last had; what failed has been said
            self.session.hotkeys.shown(*shown)
            if message != self._last_state or remote_message != self._last_remote_state:
                self._last_state, self._last_remote_state = message, remote_message
                self._broadcast(message, remote_message)

    def _report(self, failed: list) -> None:
        """Say what part of the window could not be updated, and why, once for each fault: in the window, and in
        the flight's journal, so that a problem report holds it."""
        for name, error in failed:
            text = f"The {name} could not be shown: {failure(error)}"
            if text not in self._reported and len(self._reported) < 20:  # a fault whose text keeps changing: not every 0.7 s
                self._reported.add(text)
                self.session.emit({"type": "error", "text": text})

    # ---- incoming -----------------------------------------------------------

    def _allowed(self, token: str, remote: bool, source: str = "") -> bool | str:
        """Whether a connection may come in: the app's token from this computer; from another device, its
        own token, or the pairing code while the window for it is open ('paired': give it a token)."""
        if not remote:
            return hmac.compare_digest(token.encode(), self.token.encode())
        digest = _digest(token)
        if token and any(hmac.compare_digest(digest, known) for known in self._paired_now()):
            return "device"
        now = time.monotonic()
        if source not in self._bad_codes and len(self._bad_codes) >= MAX_SOURCES:
            self._forget_old_sources(now)
        bad = self._bad_codes.setdefault(source, deque(maxlen=MAX_BAD_CODES))
        if len(bad) == MAX_BAD_CODES and now - bad[0] < LOCKOUT_S:
            return False  # this source keeps guessing: refused for a while; other devices are not
        if self.pairing_open() and hmac.compare_digest(token.upper().encode(), self._code.encode()):
            self.close_pairing()  # one device per code
            return "paired"
        bad.append(now)
        if self.pairing_open():
            self._bad_pairing += 1
            if self._bad_pairing >= MAX_BAD_PAIRING:
                self.close_pairing()  # guessed at from many places: open it again on the computer
        return False

    def _paired_now(self) -> list[str]:
        """The paired devices whose month is not up, from memory: an attempt to sign in reads no file."""
        now = time.time()
        return [entry["hash"] for entry in self._entries if now - entry["paired"] < DEVICE_DAYS * 86400]

    def reload_devices(self) -> None:
        """Read the paired devices again from settings.json."""
        self._entries = _device_entries()

    def _forget_old_sources(self, now: float) -> None:
        """Wrong codes from long ago are forgotten, and only the newest addresses are kept."""
        recent = {source: times for source, times in self._bad_codes.items() if times and now - times[-1] < LOCKOUT_S}
        newest = sorted(recent.items(), key=lambda item: item[1][-1])[-(MAX_SOURCES - 1) :]
        self._bad_codes = dict(newest)

    @staticmethod
    def _same_origin(connection: Any) -> bool:
        """A browser says which page opened a connection: only the page this server gave may connect."""
        headers = connection.request.headers
        origin = headers.get("Origin")
        return origin is None or urlparse(origin).netloc == headers.get("Host", "")

    def _handle(self, connection: Any, remote: bool = False) -> None:
        self._serve(connection, remote)

    def _bounded(self, listener: Any) -> None:
        """No more than MAX_REMOTE_CONNECTIONS from other devices at once, counted from the moment one is accepted:
        one over is closed before anything it sends is read, page request and handshake alike. Each accepted
        socket is given to `listener.handler` on a thread of its own (websockets' sync server); a refused one
        is taken off the list of those threads, as websockets' own handler does when it finishes."""
        inner = listener.handler

        def bounded(sock: Any, address: tuple[str, int]) -> None:
            if self._remote_slots.acquire(blocking=False):
                try:
                    inner(sock, address)
                finally:
                    self._remote_slots.release()
                return
            _quietly(sock.close)
            with listener.lock:
                listener.handler_threads.discard(threading.current_thread())

        listener.handler = bounded

    def _serve(self, connection: Any, remote: bool) -> None:
        query = parse_qs(urlparse(connection.request.path).query)
        source = str((connection.remote_address or ("",))[0])
        token, device = query.get("token", [""])[0], None
        with self.lock:
            granted = (self._same_origin(connection) or not remote) and self._allowed(token, remote, source)
            if granted:
                if granted == "paired":
                    device = self._new_device()
                    self.reload_devices()
                outbox = self._outbox[connection] = Outbox(connection)
                # What it has missed goes first, and is in its outbox before anything sent from now on.
                if device:
                    outbox.put(json.dumps({"type": "paired", "device": device}))
                for event in list(self.backlog):
                    if not (remote and event.get("type") in PRIVATE_EVENTS):
                        outbox.put(json.dumps(event))
                if self._loading:
                    outbox.put(json.dumps(self._loading))
                last = self._last_remote_state if remote else self._last_state
                if last:
                    outbox.put(last)
                self.clients.add(connection)
                if remote:
                    digest = _digest(device or token)
                    paired = next((e["paired"] for e in _device_entries() if e["hash"] == digest), time.time())
                    self.remote_clients.add(connection)
                    self._device_of[connection] = digest
                    self._expires[connection] = paired + DEVICE_DAYS * 86400
        if not granted:
            connection.close(1008, "bad token")
            return
        slow: queue.Queue = queue.Queue(SLOW_WAITING)
        worker = None
        try:
            for message in connection:
                try:
                    command = read_json(message)
                    if not isinstance(command, dict) or not isinstance(command.get("cmd"), str):
                        raise ValueError("That is not a command.")
                except ValueError as error:
                    self.emit({"type": "error", "text": str(error)})
                    continue
                # mypy 1.18 does not see, inside a try with a finally, that the `continue` above skips this
                if command["cmd"] in SLOW_COMMANDS:  # type: ignore[possibly-undefined]
                    if worker is None:
                        worker = threading.Thread(target=self._slowly, args=(slow, remote, connection), name="slow", daemon=True)
                        worker.start()
                    slow.put(command)
                elif command["cmd"] == "tune":
                    # The aircraft has seconds to take a frequency, and the talk button is heard on this thread. It waits
                    # here only until the radio was asked, so that two frequencies are asked for in the order they came.
                    tuning = threading.Thread(target=self._try, args=(command, remote, connection), name="tune", daemon=True)
                    tuning.start()
                    tuning.join(TUNE_ASKED_S)
                else:
                    self._try(command, remote, connection)
        finally:
            if worker is not None:
                threading.Thread(target=slow.put, args=(None,), name="slow-end", daemon=True).start()  # it may be full
            with self.lock:
                self._unregister(connection)
            if connection in self._typing:
                self._typing.discard(connection)
                self.session.hotkeys.typing = bool(self._typing)
            if self._ptt_owner is connection and getattr(self.session, "ptt", None) is not None:
                # The window that keyed the microphone has gone: the transmission ends, the microphone stops.
                self._ptt_owner = None
                self.session.ptt.release()

    def _slowly(self, waiting: queue.Queue, remote: bool, connection: Any) -> None:
        while (command := waiting.get()) is not None:
            self._try(command, remote, connection)

    def _try(self, command: dict, remote: bool, connection: Any) -> None:
        """Do a command, and say what went wrong when it did."""
        try:
            self._command(command, remote, connection)
        except OSError as error:
            self.emit({"type": "error", "text": f"The change could not be kept: {error.strerror or failure(error)}."})
        except (PlanError, SimUnavailable, ValueError) as error:
            self.emit({"type": "error", "text": str(error) or "That did not work."})
        except Exception as error:
            self.emit({"type": "error", "text": f"command failed: {failure(error)}"})

    # ---- pairing --------------------------------------------------------------

    def pairing_open(self) -> bool:
        return bool(self._code) and time.monotonic() < self._pairing_until

    def open_pairing(self) -> None:
        """A new code, good for one device for a few minutes."""
        self._code, self._pairing_until, self._bad_pairing = new_code(), time.monotonic() + PAIRING_WINDOW_S, 0

    def close_pairing(self) -> None:
        self._code, self._pairing_until = "", 0.0

    @staticmethod
    def _new_device() -> str:
        """A token for a device that has just paired. Only its hash is kept."""
        token = secrets.token_urlsafe(24)
        entries = [*_device_entries(), {"hash": _digest(token), "paired": time.time()}]
        save_settings({"remote_devices": entries[-MAX_DEVICES:]})
        return token

    def forget_devices(self) -> None:
        """Every paired device must pair again; those connected now are cut off."""
        with self.lock:  # no device is let in while this runs: each is either cut off below or refused
            save_settings({"remote_devices": []})
            self._entries = []
            self._busy.clear()
            self._mapped.clear()
            self.close_pairing()
            connected = list(self.remote_clients)
            for client in connected:
                self._unregister(client)
            self._paid.clear()
        for client in connected:
            _cut_off(client, "forgotten")

    def cut_off_unpaired(self) -> None:
        """Close the connections of devices no longer paired: their month is up, or they were forgotten. A device
        is let in while it is paired; it does not stay in after."""
        now = time.time()
        with self.lock:  # the same lock as letting a device in: one pairing now is either in this list or not yet in
            paired = set(paired_devices())
            self.reload_devices()
            gone = [connection for connection, device in self._device_of.items()
                    if device not in paired or now >= self._expires.get(connection, 0)]  # fmt: skip
            for connection in gone:
                self._unregister(connection)
        for connection in gone:
            _cut_off(connection, "pair again")

    def _still_paired(self, connection: Any) -> bool:
        """A paired device's command is taken only while it is paired and its month is not up."""
        with self.lock:
            return connection in self._device_of and time.time() < self._expires.get(connection, 0)

    def _paid_allowed(self, connection: Any) -> bool:
        """A paired device's calls that may cost credit: REMOTE_PAID_PER_MINUTE a minute for each device, counted
        by device so that reconnecting does not start the count again, and REMOTE_PAID_PER_HOUR for all of them."""
        now = time.monotonic()
        with self.lock:
            device = self._device_of.get(connection, "")
            times = self._paid.setdefault(device, deque(maxlen=REMOTE_PAID_PER_MINUTE))
            if len(times) == REMOTE_PAID_PER_MINUTE and now - times[0] < 60:
                return False
            if len(self._paid_all) == REMOTE_PAID_PER_HOUR and now - self._paid_all[0] < 3600:
                return False
            times.append(now)
            self._paid_all.append(now)
        return True

    def _busy_allowed(self, connection: Any) -> bool:
        """A paired device's commands that are work for this computer: REMOTE_BUSY_PER_MINUTE a minute each."""
        return self._within(self._busy, REMOTE_BUSY_PER_MINUTE, connection)

    def _within(self, asked: dict[str, deque], most: int, connection: Any) -> bool:
        now = time.monotonic()
        with self.lock:
            times = asked.setdefault(self._device_of.get(connection, ""), deque(maxlen=most))
            if len(times) == most and now - times[0] < 60:
                return False
            times.append(now)
        return True

    def _send_charts(self, command: dict, connection: ServerConnection) -> None:
        """The FAA's charts for the flight, or one of them: to the window that asked, and why not when they cannot be had."""
        session = self.session
        try:
            if command["cmd"] == "charts":
                nav = getattr(session, "navdata", None)
                answer = self.charts.flight(session.engine, nav.cycle if nav else "")
            else:
                answer = self.charts.page(str(command.get("ident", "")).upper()[:8], str(command.get("file", ""))[:80])
        except faacharts.ChartError as error:
            return self._no_chart(command, connection, str(error))
        self._to(connection, answer)

    def _no_chart(self, command: dict, connection: ServerConnection | None, why: str) -> None:
        page = {"file": str(command.get("file", ""))[:80]} if command["cmd"] == "chart_page" else {}
        self._to(connection, {"type": command["cmd"], **page, "error": why})

    def _command(
        self, command: dict, remote: bool = False, connection: ServerConnection | None = None, slot_held: bool = False
    ) -> None:
        session, name = self.session, command.get("cmd")
        if remote and name in REMOTE_SLOW_COMMANDS and not slot_held:
            # A download or a chart for another device: one at a time, never queued behind another.
            if not self._slow_work.acquire(blocking=False):
                raise ValueError("Busy with another download: try again in a moment.")
            try:
                return self._command(command, remote, connection, slot_held=True)
            finally:
                self._slow_work.release()
        if remote and not self._still_paired(connection):
            if connection is not None:
                _cut_off(connection, "pair again")
            raise ValueError("This device must pair again: on the computer, Settings, Phone or tablet, Pair a device.")
        if remote and name == "set_key":
            raise ValueError("The key can only be changed in the app on the computer.")
        if remote and name not in REMOTE_COMMANDS:
            raise ValueError("That can only be done in the app on the computer.")
        if remote and name in PAID_COMMANDS and not self._paid_allowed(connection):
            raise ValueError("Too many requests from other devices: wait a minute, or use the app on the computer.")
        if remote and name in REMOTE_BUSY_COMMANDS and not self._busy_allowed(connection):
            refusal = "Too many requests from this device: wait a minute, or use the app on the computer."
            if name in CHART_COMMANDS:
                return self._no_chart(command, connection, refusal)
            raise ValueError(refusal)
        if remote and name in REMOTE_MAP_COMMANDS and not self._within(self._mapped, REMOTE_MAP_PER_MINUTE, connection):
            raise ValueError("Too many requests from this device's map: wait a minute.")
        if name == "pair_device":
            self.open_pairing()
            return
        if name == "forget_devices":
            self.forget_devices()
            return
        if name == "settings":
            # Before the engine is ready too: the model and the view for other devices do not need it.
            changes = command.get("changes") or {}
            if not isinstance(changes, dict) or not all(isinstance(values, dict) for values in changes.values()):
                raise ValueError("Those are not settings.")
            if remote:
                changes = {section: values for section, values in changes.items() if section in REMOTE_SETTINGS}
            switched_on = bool((changes.get("remote") or {}).get("enabled")) and not self.remote
            session.apply_settings(changes)
            if "remote" in changes:
                self.set_remote(session.config.remote.enabled)
                if switched_on and self.remote:
                    self.open_pairing()  # switched on now: a code to pair the first device with
            return
        if name == "set_key":
            key = str(command.get("key", "")).strip()
            if key:
                works, text = check_key(key)
                if works is not False:
                    save_key(key)
                    session.set_key(key)
                    self.emit({"type": "status", "text": "OpenRouter key saved."})
                if connection is not None:
                    self._to(connection, {"type": "key_checked", "saved": works is not False, "works": works, "text": text})
            return
        if name == "builtin":
            # Before the engine is ready too: a download may as well go on while it starts.
            session.builtin_model(str(command.get("do", "")), str(command.get("model", "")))
            return
        if name == "xplane_folder":
            # Before the engine is ready: it waits for this.
            session.use_xplane(str(command.get("path", "")).strip())
            return
        if name == "report":
            # Before the engine is ready too: a report is most wanted when something went wrong at start.
            session.write_report(command.get("hide") is True)
            return
        if name in ("review_flight", "share_flight"):
            # Before the engine is ready too: an earlier flight can be read while this one starts.
            journal = command.get("journal")
            journal = journal if isinstance(journal, str) and journal else None
            (session.review_flight if name == "review_flight" else session.share_flight)(journal)
            return
        if name == "hotkey_actions":  # these two while it still starts too: a window says them once
            if connection is not None:
                self._to(connection, {"type": "hotkey_actions", "actions": ACTIONS})
            return
        if name == "typing":
            (self._typing.add if command.get("on") else self._typing.discard)(connection)
            session.hotkeys.typing = bool(self._typing)
            return
        if not session.ready:
            return
        if name == "sound_check":
            session.start_sound_check()
        elif name == "lead_aircraft":
            if command.get("aircraft") not in ("zibo", "toliss"):
                raise ValueError("Unknown aircraft.")
            session.lead_aircraft(command["aircraft"], command.get("on") is True)
        elif name == "sound_check_answer":
            heard = command.get("heard")
            known = isinstance(heard, bool) or heard == soundcheck.RECORD
            session.answer_sound_check(heard if known else None)
        elif name == "simbrief":
            user = str(command.get("user", "")).strip()
            plan = fetch_simbrief(user)
            save_settings({"simbrief_user": user})
            session.set_plan(plan)
            self.emit({"type": "info", "text": f"Flight plan loaded from SimBrief: {plan.origin} to {plan.destination}."})
            warning = plan_warning(session, plan)
            if warning:
                self.emit({"type": "info", "text": warning})
        elif name == "plan":
            plan = manual(str(command.get("destination", "")), command.get("cruise"), str(command.get("route", "")),
                          callsign=str(command.get("callsign", ""))[:CALLSIGN_MAX])  # fmt: skip
            session.set_plan(plan)
            self.emit({"type": "info", "text": f"Flight plan set: destination {plan.destination}."})
        elif name == "plan_files":
            if connection is not None:
                self._to(connection, plan_files_view(session, elsewhere=not remote))
        elif name == "choose_plan_file":
            chosen = plan_files(session).choose(Path(str(command.get("path", ""))))
            if connection is not None:
                self._to(connection, plan_files_view(session, elsewhere=True, chosen=chosen))
        elif name == "plan_file":
            plan = load_plan_file(session, str(command.get("file", "")), str(command.get("cruise") or ""), elsewhere=not remote)
            self.emit({"type": "info", "text": f"Flight plan loaded from a file: {plan.origin or 'here'} to {plan.destination}."})
            warning = plan_warning(session, plan)
            if warning:
                self.emit({"type": "info", "text": warning})
        elif name == "callsign":
            callsign = callsign_text(str(command.get("callsign") or "")[:CALLSIGN_MAX])
            session.set_callsign(callsign)
            if callsign:
                self.emit({"type": "info", "text": f"Callsign set. On the radio: {say.filed_callsign(callsign)}."})
        elif name == "rules":
            session.say_rules(str(command.get("rules", "")))
        elif name == "clear_plan":
            session.set_plan(None)
        elif name == "new_flight":
            session.engine.reset()  # which says so in the app (Session: engine.on_new_flight)
        elif name == "chart":
            found = session.engine.chart(str(command.get("ident", "")).strip().upper()[:8])
            if found:
                self.emit({"type": "chart", **found})
        elif name in ("map_tiles", "map_lines"):
            data = map_data(session)
            if data is not None and connection is not None:
                jobs = tile_jobs(command) if name == "map_tiles" else line_jobs(command)
                self._map.ask(connection, name, jobs, data, lambda answer: self._to(connection, answer))
        elif name == "map_route":
            if connection is not None:
                self._to(connection, route_map(session).message(session.engine, session.bridge.snapshot()))
        elif name == "briefing":
            filed = session.engine.flight.plan
            if connection is not None and filed is not None and filed.briefing:
                self._to(connection, {"type": "briefing", **filed.briefing})
        elif name in CHART_COMMANDS:
            if connection is not None:
                self._send_charts(command, connection)
        elif name == "tune":
            session.tune(str(command.get("mhz", "")), other=command.get("radio") == "other")
        elif name == "capture_ptt":
            session.capture_ptt()
        elif name == "record_hotkey":
            replaces = command.get("replaces")
            session.record_hotkey(str(command.get("action", "")), replaces if isinstance(replaces, str) else None)
        elif name == "cancel_hotkey":
            session.hotkeys.cancel()
        elif name == "remove_hotkey":
            session.hotkeys.remove(str(command.get("on", "")))
        elif name == "clear_joystick":
            session.remove_joystick()
        elif name in ("explain", "what_next", "debrief"):
            session.ask(name)
        elif name == "save_log":
            session.save_log()
        elif name == "reset_cost":
            session.usage.update(calls=0, prompt_tokens=0, completion_tokens=0, cost=0.0)
        elif name == "ptt":
            if command.get("down"):
                session.ptt.press()
                self._ptt_owner = connection
            else:
                self._ptt_owner = None
                session.ptt.release()
        elif name == "phrase" and str(command.get("text", "")).strip():
            session.phrase(str(command["text"]))
        elif name == "say" and str(command.get("text", "")).strip():
            session.submit(str(command["text"]).strip()[:500])
        elif name == "click" and str(command.get("text", "")).strip():
            label = str(command.get("label") or "")[:80]
            session.submit(str(command["text"]).strip()[:500], Intent.from_dict(command.get("intent") or {}), label)

    # ---- the view for other devices ------------------------------------------

    def remote_info(self) -> dict:
        config = self.session.config.remote
        return {
            "available": web_dir() is not None,
            "enabled": config.enabled,
            "running": self.remote is not None,
            "url": f"http://{self._address}:{config.port}",
            "code": self._code if config.enabled and self.pairing_open() else "",
            "pairing_s": max(0, round(self._pairing_until - time.monotonic())) if self.pairing_open() else 0,
            "devices": len(paired_devices()),
        }

    def set_remote(self, on: bool) -> None:
        """Start or stop listening for other devices on the network."""
        if not on:
            self.close_pairing()
            if self.remote:
                self.remote.shutdown()
                self.remote = None
            return
        if self.remote:
            return
        if web_dir() is None:
            raise ValueError("The view for other devices needs the desktop app: its page was not found.")
        port = self.session.config.remote.port
        try:
            self.remote = serve(lambda connection: self._handle(connection, True), "0.0.0.0", port,
                                process_request=self._page, open_timeout=REMOTE_OPEN_TIMEOUT_S)  # fmt: skip
            self._bounded(self.remote)
        except OSError as error:
            raise ValueError(f"Port {port} could not be opened for other devices: {error}") from error
        threading.Thread(target=self.remote.serve_forever, name="remote-view", daemon=True).start()
        self._address = lan_address()

    @staticmethod
    def _page(connection: Any, request: Any) -> None:
        """Serve the app's page to a browser; let WebSocket requests through. Only the files of the page are
        served, looked up by name in a list made from its folder: the request never reaches the disk, so a name
        like \\\\host\\share (which Windows would go and open, sending the user's login) is simply not found."""
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return None
        name = urlparse(request.path).path.lstrip("/") or "index.html"
        target = page_files().get(name)
        if target is None:
            return connection.respond(404, "Not found\n")
        body = target.read_bytes()
        headers = Headers(
            {
                "Content-Type": CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream"),
                "Content-Length": str(len(body)),
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
                # Never inside another site's frame, where a click could be steered; and no address sent on.
                "Content-Security-Policy": "frame-ancestors 'none'",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
            }
        )
        return Response(200, "OK", headers, body)

    # ---- lifecycle ----------------------------------------------------------

    def _selftest(self) -> None:
        """For the packaged-app test: prove every dependency is installed and loadable, without
        downloading speech models or needing a microphone, then stay up until the app has seen it."""
        import tempfile

        import cryptography
        import ctranslate2
        import faster_whisper
        import kokoro_onnx
        import onnxruntime
        import ptts
        import pygame
        import pynput
        import scipy
        import sounddevice

        from proatc import certificate

        with tempfile.TemporaryDirectory() as folder:  # the ToLiss's certificate is made, kept and read
            certificate.keep(certificate.make(), Path(folder))
            if certificate.context(Path(folder)) is None:
                raise RuntimeError("the datalink's certificate could not be read")
        loaded = (cryptography, ctranslate2, faster_whisper, onnxruntime, scipy, sounddevice)
        versions = {m.__name__: getattr(m, "__version__", "ok") for m in loaded}
        del kokoro_onnx, pynput, pygame, ptts
        self.emit({"type": "status", "text": f"SELFTEST OK {json.dumps(versions)}"})
        threading.Event().wait(60)

    def close(self) -> None:
        """Let go of the radio, the microphone and the sim: the engine is about to end."""
        self.session.close()
        self.set_remote(False)

    def _asked_to_leave(self, connection: Any, request: Any) -> Any:
        """The app's request to end, with its token: `/leave?token=…`, on this computer only. Anything else goes on."""
        asked = urlparse(request.path)
        if asked.path != "/leave":
            return None
        if not self._allowed(parse_qs(asked.query).get("token", [""])[0], remote=False):
            return connection.respond(403, "Not allowed\n")
        threading.Thread(target=leaving.leave, args=(self.close,), name="leaving", daemon=True).start()
        return connection.respond(200, "Leaving\n")

    def run(self) -> None:
        server = serve(self._handle, "127.0.0.1", self.port, process_request=self._asked_to_leave)
        threading.Thread(target=server.serve_forever, name="app-server", daemon=True).start()
        threading.Thread(target=self._state_loop, name="app-state", daemon=True).start()
        threading.Thread(target=self._sweep_loop, name="app-devices", daemon=True).start()
        print(f"SERVING ws://127.0.0.1:{self.port}", flush=True)
        if os.environ.get("PROATC_SELFTEST"):
            self._selftest()
            return
        if self.session.config.remote.enabled:
            try:
                self.set_remote(True)
            except ValueError as error:
                self.emit({"type": "error", "text": str(error)})
        try:
            try:
                self.session.load()
            except Exception as error:
                # The window shows a loading bar, not the engine's lines: what stopped it is said in plain words.
                self.emit({"type": "error", "text": f"Pro ATC could not start: {str(error) or type(error).__name__}"})
                self._flush()
                raise
            self.session.run_forever()
        finally:
            if self.session.sim_atis is not None:
                self.session.sim_atis.close()
            self.set_remote(False)
            server.shutdown()


def serve_app(config: Config, port: int) -> None:
    token = os.environ.get("PROATC_TOKEN", "")
    if not token:
        raise SystemExit("PROATC_TOKEN is not set. The desktop app sets it when it starts the engine.")
    app = AppServer(config, port, token)
    leaving.on_stop(app.close)
    app.run()
