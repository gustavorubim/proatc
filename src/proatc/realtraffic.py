"""Real aircraft around the sim's position, from a public ADS-B service.

X-Plane's own AI aircraft are few. The real sky above the same place is on the internet: adsb.lol republishes what
volunteers' receivers hear, under the Open Database License, and answers without a key (five hundred requests a
day for each address; a key of the user's own, in ADSB_LOL_KEY, raises that). This module asks it for the aircraft
within a radius of where the sim's aircraft is, and keeps them for the controllers (`traffic.py`, `fitting.py`) and
for the map.

It is off unless `[atc] real_traffic` is switched on, because it sends the sim's position to an outside service.
That position is rounded to a tenth of a degree (about six miles) and nothing else is sent: no callsign, no
aircraft, no flight plan. With a flight plan loaded and real-world runways on, the service is also asked, from
two hundred miles out, about the aircraft around the destination airport (`realrunways.py`): the airport's
position, rounded the same way, which says where the flight is going.

Those aircraft are not in the sim and never react to the user. What a controller may and may not do about them
is in `fitting.py`.
"""

from __future__ import annotations

import json
import math
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from . import realrunways
from .config import write_whole
from .navdata import distance_nm, wrap_lon
from .outside import number, read_json

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from typing import Any

    from .simstate import SimState

SERVICE = "adsb.lol"
ATTRIBUTION = "adsb.lol contributors, ODbL 1.0"
HOST = "api.adsb.lol"
PATH = "/v2/point/{lat}/{lon}/{radius}"
KEY_NAME = "ADSB_LOL_KEY"  # optional, in the environment or .env: the user's own key, sent as x-api-key
TIMEOUT_S = 8.0
CONNECT_S = 3.0  # for each of the service's addresses: it has several, and one that is down must not cost the answer
MAX_ADDRESSES = 4
MAX_BODY = 4_000_000  # bytes of one answer read: 250 miles around a busy city is under a megabyte
MAX_AIRCRAFT = 600  # of one answer kept

RADIUS_NM = 40  # asked for around the aircraft; `[atc] real_traffic_radius_nm` changes it
MAX_RADIUS_NM = 250  # the service's own limit
ROUND_DEG = 0.1  # the position sent is rounded to this: about six miles
ROUND_SLACK_NM = 5  # and the radius asked for is this much wider, to cover the rounding

# How often the service is asked. The keyless limit is 500 requests a day: at these rates a three hour flight with
# half an hour at the gate uses about four hundred.
POLL_PARKED_S = 45.0  # standing still on the ground, or paused
POLL_GROUND_S = 20.0  # taxiing
POLL_LOW_S = 15.0  # in the air below LOW_BELOW_FT above the ground: departure, arrival, the circuit
POLL_HIGH_S = 60.0  # in the cruise
LOW_BELOW_FT = 12000
POLL = {"parked": POLL_PARKED_S, "ground": POLL_GROUND_S, "low": POLL_LOW_S, "high": POLL_HIGH_S}
PARKED_BELOW_MS = 0.5  # slower than this on the ground is standing still
PARKED_AFTER_S = 300.0  # and standing still this long is parked: before that it may be holding short of a runway
UNSEEN_S = 30.0  # nobody has read the sim for this long (it is closed, or not connected): nothing is asked
RETRY_S = 45.0  # after a failure
DAILY_REQUESTS = 480  # of the service's 500: stop asking before it refuses
BUDGET_FILE = "real-traffic-budget.json"  # how many requests this computer has made today, kept between runs

# Ageing.
STALE_S = 20.0  # a position older than this when it arrives is not used
COAST_S = 45.0  # an aircraft is moved along its track between answers for at most this long, or longer: coast_s
FORGET_S = 300.0  # what was known of an aircraft that is gone is dropped after this
EXTRAPOLATE_GROUND_KT = 5.0  # a ground target slower than this is left where it was seen
MAX_CLIMB_FT = 3000  # an extrapolated altitude moves no further than this from the one reported

# What is not believed.
GROUND_SOURCES = ("adsb", "adsr")  # on the ground, only an aircraft's own GPS position: multilateration wanders
AIR_SOURCES = ("adsb", "adsr", "mlat", "adsc")  # not TIS-B: a rebroadcast radar target, late and often a duplicate
GROUND_JUMP_M = 150.0  # a ground target found this much further away than its speed explains has jumped
JUMP_QUARANTINE_S = 120.0  # and is not believed again for this long
OWN_SPOT_M = 60.0  # a ground target this close to the user's aircraft, on the ground, is on the user's stand
OWN_AIR_NM = 0.15  # in the air, a target this close and within OWN_AIR_FT is the user's own flight as flown for real
OWN_AIR_FT = 300
# A plugin that draws real traffic in the sim shows it a minute or two late: the same aircraft is then behind
# where this feed has it, on its track. A sim target found there is that aircraft, and it is the sim's one that
# counts.
DUPLICATE_LAG_S = 150.0
DUPLICATE_CROSS_NM = 0.5
DUPLICATE_AHEAD_NM = 0.5
DUPLICATE_FT = 3000
DUPLICATE_DEG = 30

FT_PER_HPA = 27.3  # near sea level
SAME_LOOK_S = 0.2  # the sim is read many times a second: the same snapshot within this time gets the same answer
TRANSITION_FT = 18000  # above this a pressure altitude is what everyone flies, and is left alone
REPORT_NM = 60  # targets further from the aircraft than this are not handed on, whatever radius was asked for


@dataclass
class Aircraft:
    """One aircraft as the service reported it."""

    hex: str
    lat: float
    lon: float
    on_ground: bool
    baro_ft: float | None  # pressure altitude; None on the ground
    geom_ft: float | None  # height above the ellipsoid, when given
    track: float | None  # degrees true: the track over the ground in the air, the heading on the ground
    speed_kt: float
    vertical_fpm: float
    callsign: str = ""
    registration: str = ""
    kind: str = ""  # ICAO type designator: B738
    source: str = ""  # adsb_icao, mlat, ...
    seen_at: float = 0.0  # on the feed's clock: when this position was true
    jumped_until: float = 0.0  # a ground position that jumped: not believed before this
    # What the crew have set on the autopilot panel, where the aircraft sends it: the altitude it was last
    # cleared to, near enough, and the heading it was last given (magnetic).
    selected_ft: float | None = None
    selected_heading: float | None = None


def _number(value: float | str | None) -> float | None:
    return number(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _text(value: str | None, limit: int = 12) -> str:
    return "".join(c for c in str(value).strip().upper() if c.isalnum() or c == "-")[:limit] if isinstance(value, str) else ""


def parse(payload: Any, now: float = 0.0) -> list[Aircraft]:
    """The aircraft in one answer of the service that can be used: a position, an altitude or 'ground', a
    direction, fresh. Anything else is left out, as is whatever is not an aircraft (service vehicles)."""
    records = payload.get("ac") if isinstance(payload, dict) else None
    found: list[Aircraft] = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or len(found) >= MAX_AIRCRAFT:
            continue
        ident = _text(record.get("hex", "").lstrip("~") if isinstance(record.get("hex"), str) else None, 8).lower()
        lat, lon = _number(record.get("lat")), _number(record.get("lon"))
        if not ident or lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        age = _number(record.get("seen_pos"))
        if age is None or age < 0 or age > STALE_S:
            continue  # no telling how old the position is, or too old
        on_ground = record.get("alt_baro") == "ground"
        baro, geom = _number(record.get("alt_baro")), _number(record.get("alt_geom"))
        if not on_ground and baro is None and geom is None:
            continue  # no altitude: where it is in the sky is not known
        source = record["type"].strip().lower()[:16] if isinstance(record.get("type"), str) else ""
        trusted = GROUND_SOURCES if on_ground else AIR_SOURCES
        if not source.startswith(trusted):
            continue
        if _text(record.get("category"), 2).startswith("C"):
            continue  # a surface vehicle or an obstacle, not an aircraft
        order = ("true_heading", "track", "mag_heading") if on_ground else ("track", "true_heading", "mag_heading")
        track = next((value % 360 for key in order if (value := _number(record.get(key))) is not None), None)
        if track is None and not on_ground:
            continue  # which way it is going is not known: it cannot be placed on a final or called as traffic
        rate = _number(record.get("baro_rate"))
        rate = _number(record.get("geom_rate")) if rate is None else rate
        selected = _number(record.get("nav_altitude_mcp"))
        selected = _number(record.get("nav_altitude_fms")) if selected is None else selected
        bug = _number(record.get("nav_heading"))
        found.append(
            Aircraft(
                ident,
                lat,
                lon,
                on_ground,
                None if on_ground else baro,
                geom,
                track,
                max(_number(record.get("gs")) or 0.0, 0.0),
                0.0 if on_ground or rate is None else rate,
                _text(record.get("flight")),
                _text(record.get("r")),
                _text(record.get("t"), 4),
                source,
                now - age,
                selected_ft=selected if selected is not None and 0 < selected <= 60000 else None,
                selected_heading=bug % 360 if bug is not None else None,
            )  # fmt: skip
        )
    return found


def asked_position(lat: float, lon: float, radius_nm: float) -> tuple[float, float, int]:
    """What is sent to the service for an aircraft here: the position rounded, and a radius that still covers
    `radius_nm` around the real one."""
    steps = 1 / ROUND_DEG
    radius = min(int(math.ceil(radius_nm + ROUND_SLACK_NM)), MAX_RADIUS_NM)
    return round(lat * steps) / steps + 0.0, round(lon * steps) / steps + 0.0, radius  # + 0.0: never "-0.0"


@dataclass
class Answer:
    aircraft: list[Aircraft] | None  # None: the request failed
    remaining: int | None = None  # requests left today, when the service says
    wait_s: float | None = None  # the service asked not to be called again for this long
    error: str = ""


_answered: list[str] = []  # the address of the service that last answered: tried first


def _addresses() -> Sequence[str | None]:
    """The service's addresses to try, the one that last answered first. Left to itself the system tries them in
    the order the name service gives, waiting the whole timeout on one that is down. None: the name itself."""
    try:
        found = list(dict.fromkeys(str(info[4][0]) for info in socket.getaddrinfo(HOST, 443, socket.AF_INET, socket.SOCK_STREAM)))
    except OSError:
        return [None]
    found.sort(key=lambda address: address not in _answered)
    return found[:MAX_ADDRESSES] or [None]


def ask(lat: float, lon: float, radius_nm: float, key: str | None = None) -> tuple[int, dict, bytes]:
    """One question to the service: (status, headers, body). Only the rounded position and the radius are sent,
    and the user's own key if they have set one."""
    where = asked_position(lat, lon, radius_nm)
    path = PATH.format(lat=f"{where[0]:.1f}", lon=f"{where[1]:.1f}", radius=where[2])
    headers = {"User-Agent": "ProATC", "Accept": "application/json", "Host": HOST}
    if key:
        headers["x-api-key"] = key
    failure: Exception | None = None
    for address in _addresses():
        try:
            with httpx.Client(timeout=httpx.Timeout(TIMEOUT_S, connect=CONNECT_S), follow_redirects=False) as client:
                # By address, with the certificate still checked against the service's name.
                extensions = {"sni_hostname": HOST} if address else {}
                with client.stream("GET", f"https://{address or HOST}{path}", headers=headers, extensions=extensions) as response:
                    body = b""
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) > MAX_BODY:
                            raise ValueError("the answer was too large")
            if address:
                _answered[:] = [address]
            return response.status_code, dict(response.headers), body
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            failure = error  # this address is down: the next one
    raise failure or httpx.ConnectError("no address")


def fetch(lat: float, lon: float, radius_nm: float, key: str | None = None, clock: Callable = time.monotonic) -> Answer:
    """Ask the service once, and read its answer."""
    try:
        status, headers, body = ask(lat, lon, radius_nm, key)
        remaining = _whole(headers.get("x-ratelimit-remaining"))
        if status == 429:
            wait = _whole(headers.get("retry-after")) or _whole(headers.get("x-ratelimit-reset"))
            return Answer(None, 0, float(wait) if wait else 3600.0, "the service's daily limit is reached")
        if status != 200:
            return Answer(None, remaining, None, f"the service answered {status}")
        return Answer(parse(read_json(body), clock()), remaining)
    except (httpx.HTTPError, ValueError) as error:
        return Answer(
            None, None, None, str(error) if isinstance(error, ValueError) and "too large" in str(error) else type(error).__name__
        )


def _whole(value: str | None) -> int | None:
    found = number(str(value).split(",")[0])
    return None if found is None else int(found)


def move(lat: float, lon: float, track: float, miles: float) -> tuple[float, float]:
    """A point `miles` along `track` from here. Flat-earth: good for the few miles an aircraft coasts."""
    north = miles * math.cos(math.radians(track)) / 60
    east = miles * math.sin(math.radians(track)) / (60 * max(math.cos(math.radians(lat)), 0.05))
    return lat + north, wrap_lon(lon + east)


def plain(name: str | None) -> str:
    """A callsign or registration as compared: 'G-ABCD', 'gabcd' and 'G ABCD ' are one."""
    return "".join(c for c in str(name or "").upper() if c.isalnum())


class Recording:
    """A feed saved to a file, played back in a loop: the sky of one place for a few minutes, without the network.

    One JSON object a line. The first says where and when; each of the others is one answer of the service, `t`
    seconds after the first."""

    VERSION = 1

    def __init__(self, path: Path | str, clock: Callable = time.monotonic) -> None:
        self.path, self._clock = Path(path), clock
        self.header: dict = {}
        self.frames: list[tuple[float, list]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if "proatc_traffic" in entry:
                self.header = entry
            elif isinstance(entry.get("ac"), list) and isinstance(entry.get("t"), int | float):
                self.frames.append((float(entry["t"]), entry["ac"]))
        if not self.frames:
            raise ValueError(f"{self.path.name} holds no recorded traffic")
        self.frames.sort(key=lambda frame: frame[0])
        gaps = [later[0] - earlier[0] for earlier, later in zip(self.frames, self.frames[1:], strict=False)]
        self.interval_s = max(sum(gaps) / len(gaps), 1.0) if gaps else POLL_LOW_S
        self.length_s = self.frames[-1][0] - self.frames[0][0] + self.interval_s
        self._started: float | None = None
        self.lap = 0  # how many times the recording has started again

    @property
    def centre(self) -> tuple[float, float] | None:
        lat, lon = _number(self.header.get("lat")), _number(self.header.get("lon"))
        return (lat, lon) if lat is not None and lon is not None else None

    def frame_at(self, elapsed: float) -> tuple[int, list]:
        """(lap, the answer current this long after playback began)."""
        lap, into = divmod(max(elapsed, 0.0), self.length_s)
        start = self.frames[0][0]
        current = self.frames[0][1]
        for at, aircraft in self.frames:
            if at - start <= into:
                current = aircraft
        return int(lap), current

    def fetch(self, lat: float, lon: float, radius_nm: float, key: str | None = None, clock: Callable | None = None) -> Answer:
        now = self._clock()
        if self._started is None:
            self._started = now
        self.lap, aircraft = self.frame_at(now - self._started)
        return Answer(parse({"ac": aircraft}, now))


def write_recording(
    path: Path | str, lat: float, lon: float, radius_nm: float, frames: list[tuple[float, list]], when: str = ""
) -> None:
    """Save answers of the service as a recording. Only what `parse` reads of each aircraft is kept."""
    keep = ("hex", "type", "flight", "r", "t", "category", "alt_baro", "alt_geom", "gs", "track", "true_heading",
            "mag_heading", "baro_rate", "geom_rate", "lat", "lon", "seen_pos", "nav_altitude_mcp", "nav_altitude_fms",
            "nav_heading")  # fmt: skip
    where = asked_position(lat, lon, radius_nm)
    lines = [json.dumps({"proatc_traffic": Recording.VERSION, "service": SERVICE, "license": ATTRIBUTION, "lat": where[0],
                         "lon": where[1], "radius_nm": where[2], "recorded": when})]  # fmt: skip
    for at, aircraft in frames:
        trimmed = [{key: one[key] for key in keep if key in one} for one in aircraft if isinstance(one, dict)]
        lines.append(json.dumps({"t": round(at, 1), "ac": trimmed}, separators=(",", ":")))
    # allowed(write): a recording, kept once at its end
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def record(path: Path | str, lat: float, lon: float, radius_nm: float, minutes: float, every_s: float = POLL_LOW_S,
           key: str | None = None, say: Any=print, sleep: Any=time.sleep) -> int:  # fmt: skip
    """Save the real traffic around a place for a few minutes. Returns how many answers were saved."""
    started = time.monotonic()
    frames: list[tuple[float, list]] = []
    count = max(int(minutes * 60 / every_s), 1)
    for index in range(count):
        at = time.monotonic() - started
        try:
            status, headers, body = ask(lat, lon, radius_nm, key)
            if status != 200:
                raise ValueError(f"the service answered {status}")
            aircraft = json.loads(body).get("ac") or []
            frames.append((at, aircraft))
            say(f"{index + 1}/{count}: {len(aircraft)} aircraft, {headers.get('x-ratelimit-remaining', '?')} requests left today")
        except (httpx.HTTPError, ValueError, AttributeError) as error:
            say(f"{index + 1}/{count}: no answer ({type(error).__name__})")
        if index + 1 < count:
            sleep(max(every_s - (time.monotonic() - started - at), 0.0))
    if frames:
        write_recording(path, lat, lon, radius_nm, frames, time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()))
    return len(frames)


class Budget:
    """How many requests this computer has made in the service's current day, kept in a file so that closing and
    opening the app does not start the count again. What the service itself says is left takes its place."""

    def __init__(self, path: Path | None, limit: int = DAILY_REQUESTS, clock: Callable = time.time) -> None:
        self.path, self.limit, self._clock = path, limit, clock
        self.day_start, self.used = clock(), 0
        try:
            saved = read_json(path.read_text(encoding="utf-8")) if path and path.exists() else {}
            if isinstance(saved.get("day_start"), int | float) and isinstance(saved.get("used"), int):
                if 0 <= clock() - saved["day_start"] < 86400:
                    self.day_start, self.used = float(saved["day_start"]), saved["used"]
        except (OSError, ValueError, AttributeError, OverflowError):
            pass  # a file that cannot be read: the count starts again

    def spent(self) -> bool:
        if self._clock() - self.day_start >= 86400:
            self.day_start, self.used = self._clock(), 0
        return self.used >= self.limit

    def count(self, remaining: int | None = None, service_limit: int = 500) -> None:
        self.used = self.used + 1 if remaining is None else max(service_limit - remaining, 0)
        if self.path:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                write_whole(self.path, json.dumps({"day_start": self.day_start, "used": self.used}))
            except OSError:
                pass  # counted in memory all the same

    @property
    def left(self) -> int:
        return max(self.limit - self.used, 0)


class RealTraffic:
    """The real aircraft near the sim's aircraft, asked for in the background and aged between answers.

    `observe` is what the rest of the app calls, through the bridge, each time it reads the sim: it notes where
    the aircraft is, and returns the same snapshot with the real aircraft added under `real_traffic`. It never
    waits for the network."""

    def __init__(self, fetch: Callable | None=fetch, radius_nm: float = RADIUS_NM, clock: Callable=time.monotonic, key: str | None = None,
                 recording: Recording | None = None, budget: Budget | None = None, own_callsigns: Callable | None=None) -> None:  # fmt: skip
        self.recording = recording
        asked = recording.fetch if recording else fetch
        assert asked is not None, "a feed with no recording asks the service"
        self._fetch = asked
        self.radius_nm = min(max(float(radius_nm), 5.0), MAX_RADIUS_NM)
        self._clock, self._key = clock, key
        self.budget = None if recording else budget
        self.own_callsigns = own_callsigns or (lambda: ())  # the user's flight number, from the flight plan
        self._lock = threading.Lock()
        self._known: dict[str, Aircraft] = {}
        self._where: tuple[float, float] | None = None
        self._observed_at = -1e9  # when the sim's position was last read
        self._regime = "parked"
        self._still_since: float | None = None  # since when the aircraft has stood still on the ground
        self._next_at = 0.0
        self._last_ok: float | None = None
        self._answered_every = 0.0  # the rate the service was being asked at when it last answered: see coast_s
        self._lap = 0
        self.error = ""
        self.requests = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._looked: tuple | None = None  # (what was asked, when, the answer): see SAME_LOOK_S
        # The runways the real aircraft are seen using at the airports the engine asks about (realrunways.py).
        self.runways = realrunways.RunwayWatch(clock)
        self.look_ahead = True  # whether the service may be asked about the destination before it is near

    # ---- asking -------------------------------------------------------------

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="real-traffic", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.poll()
            except Exception as error:  # the feed must never take the radio down with it
                self.error = type(error).__name__
                self._next_at = self._clock() + RETRY_S

    def interval_s(self) -> float:
        if self.recording:
            return self.recording.interval_s
        return POLL[self._regime]

    def poll(self) -> bool:
        """Ask the service if it is time to. True when it was asked."""
        now = self._clock()
        with self._lock:
            where = self._where
        if where is None or now < self._next_at or now - self._observed_at > UNSEEN_S:
            return False
        if self.budget is not None and self.budget.spent():
            self.error, self._next_at = "today's requests are used up", now + 600.0
            return False
        answer = self._fetch(where[0], where[1], self.radius_nm, self._key, self._clock)
        self.requests += 1
        if self.budget is not None and answer.wait_s is None:
            self.budget.count(answer.remaining)  # a refusal that says when to ask again is waited out, not counted
        if answer.aircraft is None:
            self.error, self._next_at = answer.error or "no answer", now + (answer.wait_s or RETRY_S)
            return True
        self.error, self._next_at, self._last_ok = "", now + self.interval_s(), now
        self._answered_every = self.interval_s()
        self.update(answer.aircraft, now)
        self._ahead(where, now)
        return True

    def _ahead(self, where: tuple[float, float], now: float) -> None:
        """Ask about the aircraft around an airport ahead, when the runway watch wants one looked at: the flight
        plan's destination, too far off yet for the picture around the aircraft to show who is landing there."""
        if self.recording or not self.look_ahead or self._regime == "parked":
            return
        airport = self.runways.due(where, self.radius_nm, now)
        if airport is None or (self.budget is not None and self.budget.spent()):
            return
        self.runways.asked(airport.ident, now)
        answer = self._fetch(airport.lat, airport.lon, realrunways.AHEAD_RADIUS_NM, self._key, self._clock)
        self.requests += 1
        if self.budget is not None and answer.wait_s is None:
            self.budget.count(answer.remaining)
        if answer.aircraft is not None:
            self.runways.see(answer.aircraft, now, only=airport.ident)

    def update(self, aircraft: list[Aircraft], now: float) -> None:
        """Take in one answer: new positions, a ground target that jumped marked, the long gone forgotten."""
        with self._lock:
            self._looked = None
            if self.recording and self.recording.lap != self._lap:
                self._lap, self._known = self.recording.lap, {}  # the recording began again: nobody jumped
            for one in aircraft:
                before = self._known.get(one.hex)
                if before is not None:
                    one.jumped_until = before.jumped_until
                    if before.seen_at >= one.seen_at:
                        continue  # the same position, or an older one
                    if one.on_ground and before.on_ground:
                        moved_m = distance_nm(before.lat, before.lon, one.lat, one.lon) * 1852
                        could_m = max(before.speed_kt, one.speed_kt) * 0.5144 * (one.seen_at - before.seen_at) * 1.5
                        if moved_m > GROUND_JUMP_M + could_m:
                            one.jumped_until = now + JUMP_QUARANTINE_S
                self._known[one.hex] = one
            for ident in [ident for ident, one in self._known.items() if now - one.seen_at > FORGET_S]:
                del self._known[ident]
        self.runways.see(aircraft, now)

    # ---- reading ------------------------------------------------------------

    def coast_s(self) -> float:
        """For how long an aircraft is believed after its position was true. By the rate the service is asked at
        now, and by the rate the answer in hand was asked for at: when the rate quickens (unpaused, starting to
        taxi, leaving the cruise) the next answer is still as far off as the slow rate left it, and until it is
        here the answer in hand is the picture. Dropping it at once left the controllers no aircraft at all."""
        return max(COAST_S, 1.5 * max(self.interval_s(), self._answered_every))

    def observe(self, raw: SimState) -> SimState:
        """The sim's snapshot with the real aircraft added. Called from any thread, often."""
        if "lat" not in raw or "lon" not in raw:
            return raw
        with self._lock:
            self._where, self._observed_at = (raw["lat"], raw["lon"]), self._clock()
            regime = regime_of(raw)
            if regime == "parked" and not bool(raw.get("paused")):
                if self._still_since is None:
                    self._still_since = self._clock()
                if self._clock() - self._still_since < PARKED_AFTER_S:
                    regime = "ground"  # stopped a moment ago: at a holding point as likely as at a stand
            elif regime != "parked":
                self._still_since = None
            if regime != self._regime:
                # Starting to taxi, or leaving the cruise: the picture is wanted sooner than the next slow look.
                self._next_at = min(self._next_at, self._clock() + POLL[regime])
                self._regime = regime
        own = tuple(self.own_callsigns())
        lats, lons = raw.get("tcas_lat"), raw.get("tcas_lon")
        asked = (
            raw["lat"], raw["lon"], raw.get("on_ground"), raw.get("elevation_m"), raw.get("tail_number"), raw.get("callsign"),
            raw.get("wx_qnh_pas"),
            tuple(lats) if isinstance(lats, list) else None,
            tuple(lons) if isinstance(lons, list) else None,
            own,
        )  # fmt: skip
        looked, now = self._looked, self._clock()
        if looked is not None and looked[0] == asked and 0 <= now - looked[1] < SAME_LOOK_S:
            entries = looked[2]
        else:
            entries = screen(self.current(raw), raw, own)
            self._looked = (asked, now, entries)
        out = raw.copy()
        out["real_traffic"] = entries
        return out

    def current(self, raw: SimState | None = None) -> list[dict]:
        """Every aircraft still believed, where it is now: moved along its track since it was last seen."""
        now, coast = self._clock(), self.coast_s()
        qnh = (raw or {}).get("wx_qnh_pas")
        qnh_hpa = qnh / 100 if isinstance(qnh, int | float) and 85000 < qnh < 110000 else None
        with self._lock:
            known = list(self._known.values())
        entries = []
        for one in known:
            age = now - one.seen_at
            if age > coast:
                continue
            lat, lon = one.lat, one.lon
            moving = one.track is not None and (not one.on_ground or one.speed_kt >= EXTRAPOLATE_GROUND_KT)
            if moving and age > 0 and one.track is not None:
                lat, lon = move(lat, lon, one.track, one.speed_kt * age / 3600)
            entries.append(
                {
                    "id": one.hex,
                    "lat": round(lat, 5),
                    "lon": round(lon, 5),
                    "altitude_ft": None if one.on_ground else round(_altitude(one, age, qnh_hpa)),
                    "heading_true": None if one.track is None else round(one.track, 1),
                    "speed_kt": round(one.speed_kt),
                    "vertical_fpm": round(one.vertical_fpm),
                    "on_ground": one.on_ground,
                    "kind": one.kind,
                    "callsign": one.callsign or one.registration,
                    "registration": one.registration,
                    "selected_ft": None if one.selected_ft is None else round(one.selected_ft),
                    "selected_heading": None if one.selected_heading is None else round(one.selected_heading),
                    "age_s": round(age, 1),
                    "ignored": "position jumps" if now < one.jumped_until else "",
                }
            )
        return entries

    def status(self) -> dict:
        """For the map's caption."""
        now = self._clock()
        with self._lock:
            count = sum(1 for one in self._known.values() if now - one.seen_at <= self.coast_s())
        return {
            "source": "recording" if self.recording else SERVICE,
            "attribution": ATTRIBUTION,
            "recorded": bool(self.recording),
            "count": count,
            "age_s": None if self._last_ok is None else round(now - self._last_ok),
            "error": self.error,
            "radius_nm": round(self.radius_nm),
            "requests_left": None if self.budget is None else self.budget.left,
        }


def journal_note(status: dict, entries: list | None) -> dict:
    """What a flight's journal keeps of the feed with each trace of the flight: whether it was answering, and how
    many aircraft the controllers had from it. Counts only: enough to tell afterwards, from a flight where nothing
    was said about traffic, a quiet sky from a feed that had stopped."""
    listed = [entry for entry in entries or [] if isinstance(entry, dict)]
    used = [entry for entry in listed if not entry.get("ignored")]
    miles = [entry["distance_nm"] for entry in used if isinstance(entry.get("distance_nm"), int | float)]
    return {
        "aircraft": len(used),
        "on_ground": sum(1 for entry in used if entry.get("on_ground")),
        "left_out": len(listed) - len(used),
        "nearest_nm": round(min(miles), 1) if miles else None,
        "age_s": status.get("age_s"),
        "error": status.get("error") or "",
        "requests_left": status.get("requests_left"),
    }


def regime_of(raw: SimState) -> str:
    """How often the picture is wanted for an aircraft in this state: 'parked', 'ground', 'low' or 'high'."""
    if bool(raw.get("paused")):
        return "parked"
    if bool(raw.get("on_ground", True)):
        return "parked" if (raw.get("groundspeed_ms") or 0.0) < PARKED_BELOW_MS else "ground"
    return "low" if (raw.get("agl_m") or 0.0) / 0.3048 < LOW_BELOW_FT else "high"


def _altitude(one: Aircraft, age: float, qnh_hpa: float | None) -> float:
    """An airborne aircraft's altitude above sea level, as near as the feed allows: its pressure altitude corrected
    with the sim's pressure below the transition altitude, or its GPS height, carried on at its vertical speed."""
    if one.baro_ft is not None and (qnh_hpa is not None or one.geom_ft is None):
        feet = one.baro_ft
        if qnh_hpa is not None and feet < TRANSITION_FT:
            feet += (qnh_hpa - 1013.25) * FT_PER_HPA
    else:
        feet = one.geom_ft if one.geom_ft is not None else 0.0
    change = one.vertical_fpm * age / 60
    return feet + max(-MAX_CLIMB_FT, min(MAX_CLIMB_FT, change))


def sim_targets(raw: SimState) -> list[tuple[float, float, float, float | None]]:
    """(lat, lon, feet, heading) of the aircraft the sim itself tracks: its AI aircraft, or a plugin's."""
    lats, lons, eles = raw.get("tcas_lat"), raw.get("tcas_lon"), raw.get("tcas_ele_m")
    if not isinstance(lats, list) or not isinstance(lons, list) or not isinstance(eles, list):
        return []
    given = raw.get("tcas_heading")
    headings = given if isinstance(given, list) else []
    found = []
    for index in range(1, min(len(lats), len(lons), len(eles))):
        lat, lon, ele = lats[index], lons[index], eles[index]
        if lat is None or lon is None or ele is None:
            continue  # a number the sim could not write (null): nothing to place
        if abs(lat) > 1e-6 or abs(lon) > 1e-6:
            found.append((lat, lon, ele / 0.3048, headings[index] if index < len(headings) else None))
    return found


def _in_sim(entry: dict, sim: list[tuple[float, float, float, float | None]]) -> bool:
    """Whether the sim already shows this aircraft: one of its targets is where this one is, or was up to
    DUPLICATE_LAG_S ago, going the same way."""
    track = entry["heading_true"]
    for lat, lon, feet, heading in sim:
        miles = distance_nm(entry["lat"], entry["lon"], lat, lon)
        if entry["on_ground"] or track is None:
            if miles * 1852 < 2 * OWN_SPOT_M:
                return True
            continue
        if abs(feet - entry["altitude_ft"]) > DUPLICATE_FT:
            continue
        if heading is not None and abs((heading - track + 180) % 360 - 180) > DUPLICATE_DEG:
            continue
        reach = entry["speed_kt"] * DUPLICATE_LAG_S / 3600 + DUPLICATE_AHEAD_NM
        if miles > reach:
            continue
        # The sim's target in this aircraft's own frame: how far behind it on its track, and how far to the side.
        north = (lat - entry["lat"]) * 60
        east = wrap_lon(lon - entry["lon"]) * 60 * math.cos(math.radians(entry["lat"]))
        along = north * math.cos(math.radians(track)) + east * math.sin(math.radians(track))
        across = abs(east * math.cos(math.radians(track)) - north * math.sin(math.radians(track)))
        if -reach <= along <= DUPLICATE_AHEAD_NM and across <= DUPLICATE_CROSS_NM:
            return True
    return False


def screen(entries: list[dict], raw: SimState, own_callsigns: tuple = ()) -> list[dict]:
    """Mark the aircraft a controller must not act on, with the reason: the user's own flight as it is flown for
    real, a ground target on the user's stand or one whose position jumps, and one the sim already shows. They
    stay in the list, for the map; `traffic.targets` leaves them out."""
    own = {plain(name) for name in (raw.get("tail_number"), raw.get("callsign"), *own_callsigns)} - {""}
    here = (raw["lat"], raw["lon"]) if "lat" in raw and "lon" in raw else None
    on_ground = bool(raw.get("on_ground", True))
    own_ft = (raw.get("elevation_m") or 0.0) / 0.3048
    sim = sim_targets(raw)
    shown = []
    for entry in entries:
        entry = dict(entry)
        miles = distance_nm(*here, entry["lat"], entry["lon"]) if here else None
        if miles is not None and miles > REPORT_NM:
            continue
        entry["distance_nm"] = None if miles is None else round(miles, 1)
        if not entry["ignored"]:
            if own and (plain(entry["callsign"]) in own or plain(entry.get("registration")) in own):
                entry["ignored"] = "your callsign"
            elif entry["on_ground"] and entry["heading_true"] is None and entry["speed_kt"] >= EXTRAPOLATE_GROUND_KT:
                entry["ignored"] = "no heading"
            elif miles is not None and on_ground and entry["on_ground"] and miles * 1852 < OWN_SPOT_M:
                entry["ignored"] = "at your position"
            elif (
                miles is not None and not on_ground and not entry["on_ground"] and miles < OWN_AIR_NM
                and abs(entry["altitude_ft"] - own_ft) < OWN_AIR_FT
            ):  # fmt: skip
                entry["ignored"] = "at your position"
            elif sim and _in_sim(entry, sim):
                entry["ignored"] = "already in the sim"
        shown.append(entry)
    return shown
