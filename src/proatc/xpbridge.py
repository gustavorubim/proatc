"""Bridge to the X-Plane 12 Web API.

Resolves dataref names to session ids over REST, then keeps a live snapshot
updated from a WebSocket subscription running on a background thread.
It reads the sim's state. It writes two things only, through `write`: a COM frequency, when the pilot clicks one in the
app, and the switch of X-Plane's own ATIS (simatis.py).
"""

from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import httpx
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from .outside import read_json
from .phraseology import filed_callsign, spoken_callsign

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from .radiopower import RadioPower
    from .simstate import SimState

# key -> dataref name. All verified against X-Plane 12.4.4.
DATAREFS = {
    "lat": "sim/flightmodel/position/latitude",
    "lon": "sim/flightmodel/position/longitude",
    "elevation_m": "sim/flightmodel/position/elevation",
    "pressure_alt_ft": "sim/flightmodel2/position/pressure_altitude",  # what the transponder reports, as radar sees it
    "agl_m": "sim/flightmodel/position/y_agl",
    "groundspeed_ms": "sim/flightmodel/position/groundspeed",
    "ias_kt": "sim/flightmodel/position/indicated_airspeed",
    "heading_mag": "sim/flightmodel/position/mag_psi",
    "vs_fpm": "sim/flightmodel/position/vh_ind_fpm",
    "on_ground": "sim/flightmodel/failures/onground_any",
    "com1_khz": "sim/cockpit2/radios/actuators/com1_frequency_hz_833",
    "com2_khz": "sim/cockpit2/radios/actuators/com2_frequency_hz_833",
    "squawk": "sim/cockpit2/radios/actuators/transponder_code",
    "tail_number": "sim/aircraft/view/acf_tailnum",
    "aircraft_type": "sim/aircraft/view/acf_ICAO",
    "paused": "sim/time/paused",
    # For an emergency: how long the fuel lasts, and the ident button, which answers for a radio that has failed.
    "fuel_kg": "sim/flightmodel/weight/m_fuel_total",
    "fuel_flow_kg_s": "sim/cockpit2/engine/indicators/fuel_flow_kg_sec",
    "ident": "sim/cockpit2/radios/indicators/transponder_id",
    "heading_true": "sim/flightmodel/position/true_psi",
    "com_selection": "sim/cockpit2/radios/actuators/audio_com_selection",  # 6 = COM1, 7 = COM2
    # The audio panel: which radios are being listened to, and how loud.
    "com1_listen": "sim/cockpit2/radios/actuators/audio_selection_com1",
    "com2_listen": "sim/cockpit2/radios/actuators/audio_selection_com2",
    "com1_volume": "sim/cockpit2/radios/actuators/audio_volume_com1",
    "com2_volume": "sim/cockpit2/radios/actuators/audio_volume_com2",
    # Whether they have power (radiopower.py).
    "com1_power": "sim/cockpit2/radios/actuators/com1_power",
    "com2_power": "sim/cockpit2/radios/actuators/com2_power",
    "bus_volts": "sim/cockpit2/electrical/bus_volts",
    "aircraft_file": "sim/aircraft/view/acf_relative_path",
    "livery": "sim/aircraft/view/acf_livery_index",  # its number; its folder is read apart (airframes.py)
    "zulu_seconds": "sim/time/zulu_time_sec",
    # Weather at the aircraft (names from the sim's DataRefs.txt).
    "wx_qnh_pas": "sim/weather/aircraft/qnh_pas",
    "wx_visibility_sm": "sim/weather/aircraft/visibility_reported_sm",
    "wx_wind_alt_m": "sim/weather/aircraft/wind_altitude_msl_m",
    "wx_wind_kt": "sim/weather/aircraft/wind_speed_kts",
    "wx_wind_dir": "sim/weather/aircraft/wind_direction_degt",
    "wx_cloud_cover": "sim/weather/aircraft/cloud_coverage_percent",
    "wx_cloud_base_m": "sim/weather/aircraft/cloud_base_msl_m",
    "wx_cloud_type": "sim/weather/aircraft/cloud_type",
    "wx_dewpoint_c": "sim/weather/aircraft/dewpoint_deg_c",
    "wx_oat_c": "sim/weather/aircraft/temperature_ambient_deg_c",
    "wx_sealevel_temp_c": "sim/weather/region/sealevel_temperature_c",
    "wx_rain": "sim/weather/region/rain_percent",
    # Other aircraft, as the sim tracks them for TCAS. Slot 0 is the user's own.
    "tcas_lat": "sim/cockpit2/tcas/targets/position/lat",
    "tcas_lon": "sim/cockpit2/tcas/targets/position/lon",
    "tcas_ele_m": "sim/cockpit2/tcas/targets/position/ele",
    "tcas_heading": "sim/cockpit2/tcas/targets/position/psi",
    "tcas_vs_fpm": "sim/cockpit2/tcas/targets/position/vertical_speed",
    "tcas_on_ground": "sim/cockpit2/tcas/targets/position/weight_on_wheels",
    "wx_source": "sim/weather/region/weather_source",  # 0 preset, 1 real weather, 2 controlpad, 3 plugin
    "sim_atis": "sim/atc/atis_enabled",  # X-Plane's own ATIS, text and sound (simatis.py)
}


def tuned_khz(state: SimState) -> int | None:
    """Frequency of the COM radio selected for transmitting; None while it is off, as if none were tuned."""
    if transmit_radio(state) in (state.get("radios_off") or ()):
        return None
    value = state.get("com2_khz") if state.get("com_selection") == 7 else state.get("com1_khz")
    return int(value) if value else None


# Where a channel name lies in its 25 kHz block, in Hz. With 8.33 kHz spacing a block holds the 25 kHz name
# (.000) and three 8.33 kHz names: .005 (the same frequency as .000), .010 and .015. .020 names nothing; it is
# taken at face value, between .015 and the next block's .025/.030.
_IN_BLOCK_HZ = {0: 0, 5: 0, 10: 8333, 15: 16667, 20: 20000}


def channel_hz(khz: float) -> int:
    """The frequency, in Hz, of a channel name given in kHz (118425 for 118.425)."""
    khz = int(round(khz))
    return (khz - khz % 25) * 1000 + _IN_BLOCK_HZ.get(khz % 25, (khz % 25) * 1000)


def same_channel(wanted_khz: int | float | None, reported_khz: int | float | None) -> bool:
    """Whether the radio reporting `reported_khz` is on the channel asked for as `wanted_khz`.

    A sim snaps a frequency to the nearest 8.33 kHz channel, and reports its name, which may not be the one
    that was asked for: 118.420 comes back as 118.415, 118.425 or 118.430, all within 5 kHz of it. The names
    themselves can be 5 kHz apart and the same channel (118.100 and 118.105), or 5 kHz apart and different
    channels (118.105 and 118.110): names are compared by the frequency they stand for."""
    if not wanted_khz or not reported_khz:
        return False
    return abs(channel_hz(wanted_khz) - channel_hz(reported_khz)) <= 5000


def transmit_radio(state: SimState) -> int:
    """The COM radio selected for transmitting: 1 or 2."""
    return 2 if state.get("com_selection") == 7 else 1


def other_radio(state: SimState) -> dict:
    """The COM radio that is not transmitted on: its number, its frequency, and whether it is being listened to.

    It is listened to when the aircraft's audio panel has its reception on and its volume up. An aircraft
    that does not report its audio panel is taken as not listening."""
    number = 3 - transmit_radio(state)
    if number == 1:
        khz, volume, listen = state.get("com1_khz"), state.get("com1_volume"), state.get("com1_listen")
    else:
        khz, volume, listen = state.get("com2_khz"), state.get("com2_volume"), state.get("com2_listen")
    listening = bool(khz) and bool(listen) and (volume is None or volume > 0.05)
    listening = listening and number not in (state.get("radios_off") or ())
    return {"radio": number, "khz": int(khz) if khz else None, "listening": listening,
            "volume": 1.0 if volume is None else max(0.0, min(1.0, float(volume)))}  # fmt: skip


def magnetic_variation(state: SimState) -> float:
    """Magnetic minus true heading, in degrees."""
    magnetic, true = state.get("heading_mag"), state.get("heading_true")
    if magnetic is not None and true is not None:
        return (magnetic - true + 180) % 360 - 180
    return 0.0


# No value from the sim for this long, with the socket still open: the data shown is stale. X-Plane is taken to
# send only values that change (not verified against the sim), so a paused sim may go quiet as a frozen one does;
# the snapshot's "paused" tells the two apart.
STALE_S = 5.0

# The Web API version the dataref names and messages are written for: X-Plane 12.4 and newer.
API_VERSION = "v3"
NEEDS = "X-Plane 12.4 or newer (Web API v3)"

# What the window is told when the sim cannot be read, by kind. "version" and "other" carry their own text.
PROBLEMS = {
    "refused": "X-Plane is not running, or its Web API is off (Settings > Network: incoming traffic must be allowed).",
    "no_flight": "X-Plane is running, but no flight is loaded: it lists no datarefs until one is.",
    "timeout": "X-Plane did not answer in time: it may be loading or busy.",
    "lost": "The connection to X-Plane was lost: the sim was closed or restarted. Trying again.",
}


class SimUnavailable(RuntimeError):
    """The sim cannot be read or written. `kind` says why, for the window: a key of PROBLEMS, "version" or "other"."""

    def __init__(self, message: str = "", kind: str = "other") -> None:
        super().__init__(message)
        self.kind = kind


def _short(text: str, limit: int = 160) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return line if len(line) <= limit else line[: limit - 3].rstrip() + "..."


def problem_of(error: BaseException, data_flowed: bool = False) -> dict:
    """What went wrong with the sim, as a kind the window can act on and a sentence it can show."""
    if isinstance(error, SimUnavailable):
        return {"kind": error.kind, "text": str(error)}
    # Data had come in on this connection: whatever broke it, the sim was there and has gone.
    if data_flowed and isinstance(error, (ConnectionClosed, OSError, httpx.TransportError)):
        return {"kind": "lost", "text": PROBLEMS["lost"]}
    if isinstance(error, (httpx.ConnectError, ConnectionRefusedError)):
        return {"kind": "refused", "text": PROBLEMS["refused"]}
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return {"kind": "timeout", "text": PROBLEMS["timeout"]}
    return {"kind": "other", "text": f"Could not read X-Plane: {_short(str(error)) or type(error).__name__}."}


def _unavailable(error: BaseException) -> SimUnavailable:
    problem = problem_of(error)
    return SimUnavailable(problem["text"], kind=problem["kind"])


@dataclass
class _Ref:
    key: str
    id: int
    value_type: str


def decode_value(value_type: str, raw: Any) -> float | list | str | None:
    """Turn a Web API value into a plain Python value."""
    if value_type == "data":
        if not isinstance(raw, str):
            return raw
        return base64.b64decode(raw).split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
    if isinstance(raw, list) and len(raw) == 1:
        return raw[0]
    if isinstance(raw, list) and value_type.endswith("_array"):
        # An item X-Plane cannot write as a number comes as null: zero, as an empty slot in its lists is.
        return [0 if item is None else item for item in raw]
    return raw


def describe(state: SimState) -> dict:
    """Convert raw sim units into the units pilots and controllers use."""
    out: dict = {}
    given, tail = filed_callsign(state.get("callsign")), state.get("tail_number")
    if given or tail:
        out["callsign"] = state["callsign"] if given else tail
        out["callsign_spoken"] = given or spoken_callsign(tail or "")
    if "aircraft_type" in state:
        out["aircraft_type"] = state["aircraft_type"]
    if "lat" in state and "lon" in state:
        out["lat"] = round(state["lat"], 5)
        out["lon"] = round(state["lon"], 5)
    if (elevation_m := state.get("elevation_m")) is not None:
        out["altitude_ft"] = round(elevation_m * 3.28084 / 10) * 10
    if (agl_m := state.get("agl_m")) is not None:
        out["height_agl_ft"] = round(agl_m * 3.28084)
    if (ias_kt := state.get("ias_kt")) is not None:
        out["airspeed_kt"] = round(ias_kt)
    if (groundspeed_ms := state.get("groundspeed_ms")) is not None:
        out["groundspeed_kt"] = round(groundspeed_ms * 1.94384)
    if (heading_mag := state.get("heading_mag")) is not None:
        out["heading_mag"] = round(heading_mag) % 360
    if (vs_fpm := state.get("vs_fpm")) is not None:
        out["vertical_speed_fpm"] = round(vs_fpm / 50) * 50
    if "on_ground" in state:
        out["on_ground"] = bool(state["on_ground"])
    for name, khz in (("com1_mhz", state.get("com1_khz")), ("com2_mhz", state.get("com2_khz"))):
        if khz is not None:
            out[name] = f"{khz / 1000:.3f}"
    if (squawk := state.get("squawk")) is not None:
        out["squawk"] = f"{int(squawk):04d}"
    return out


class XPBridge:
    def __init__(self, host: str = "localhost", port: int = 8086) -> None:
        self.rest = f"http://{host}:{port}/api/v3"
        self.ws_url = f"ws://{host}:{port}/api/v3"
        self.capabilities_url = f"http://{host}:{port}/api/capabilities"
        self._refs: dict[int, _Ref] = {}
        self._state: dict[str, Any] = {}  # by the names of DATAREFS
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.missing: list[str] = []
        self.last_update = 0.0
        self.connected = False
        # Why the sim cannot be read, as {"kind", "text"} (see problem_of); None once data comes in.
        self.problem: dict | None = None
        # The sim's answer to /api/capabilities, kept for one connection attempt only: the sim may be another
        # version after a restart.
        self._caps: dict | None = None
        # What is added to every snapshot that does not come from the sim: the real aircraft around it, when
        # the user has switched them on (realtraffic.RealTraffic.observe). Nothing of it goes into the sim.
        self.overlay: Callable[[SimState], SimState] | None = None
        # The callsign the pilot gave in the app: the sim's state carries it beside the aircraft's registration.
        self.callsign = ""
        self.power: RadioPower | None = None  # radiopower.RadioPower: adds to every snapshot which radios are off

    # ---- REST -------------------------------------------------------------

    def capabilities(self) -> dict:
        """What the sim's Web API says about itself, asked once per connection attempt."""
        if self._caps is not None:
            return self._caps
        try:
            response = httpx.get(self.capabilities_url, timeout=3)
            response.raise_for_status()
            caps = response.json()
        except httpx.HTTPStatusError as error:
            raise SimUnavailable(
                f"Something answered at {self.capabilities_url}, but not as X-Plane's Web API "
                f"(HTTP {error.response.status_code}).",
                kind="other",
            ) from error
        except httpx.HTTPError as error:
            raise _unavailable(error) from error
        except ValueError as error:  # an answer that is not JSON
            raise SimUnavailable(
                f"Something answered at {self.capabilities_url}, but not as X-Plane's Web API.", kind="other"
            ) from error
        self._caps = caps if isinstance(caps, dict) else {}
        return self._caps

    def check_version(self) -> None:
        """Refuse a sim whose Web API has no v3: every dataref lookup would fail, and look like no flight loaded."""
        caps = self.capabilities()
        api = caps.get("api")
        versions = api.get("versions") if isinstance(api, dict) else None
        if not isinstance(versions, list) or API_VERSION in versions:
            return  # v3, or the sim does not say: the lookup will tell
        sim = caps.get("x-plane")
        version = sim.get("version") if isinstance(sim, dict) else None
        who = f"X-Plane {version}" if version else "This X-Plane"
        raise SimUnavailable(f"{who} is too old for Pro ATC: it needs {NEEDS}.", kind="version")

    def resolve(self) -> None:
        """Look up the session id of every dataref we need. Ids change each sim launch."""
        self._refs.clear()
        self.missing.clear()
        self.check_version()
        refused: list[int] = []  # HTTP codes of lookups the sim turned down, as opposed to found nothing for
        with httpx.Client(timeout=5, headers={"Accept": "application/json"}) as client:
            for key, name in DATAREFS.items():
                try:
                    response = client.get(f"{self.rest}/datarefs", params={"filter[name]": name})
                except httpx.HTTPError as error:
                    raise _unavailable(error) from error
                if response.status_code != 200:
                    refused.append(response.status_code)
                if response.status_code != 200 or not response.json().get("data"):
                    self.missing.append(name)
                    continue
                item = response.json()["data"][0]
                self._refs[item["id"]] = _Ref(key, item["id"], item["value_type"])
        if not self._refs:
            if len(refused) == len(DATAREFS):  # not one lookup answered: that is not an empty sim
                raise SimUnavailable(f"X-Plane's Web API refused the dataref lookup (HTTP {refused[0]}).", kind="other")
            raise SimUnavailable(PROBLEMS["no_flight"], kind="no_flight")

    def write(self, key: str, value: Any, timeout: float = 5) -> None:
        """Set one dataref: a COM radio's frequency when the pilot asks for it in the app, or the switch of X-Plane's ATIS."""
        ref_id = next((ref.id for ref in self._refs.values() if ref.key == key), None)
        if ref_id is None:
            raise SimUnavailable("X-Plane is not connected.")
        try:
            response = httpx.patch(f"{self.rest}/datarefs/{ref_id}/value", json={"data": value}, timeout=timeout,
                                   headers={"Accept": "application/json"})  # fmt: skip
        except httpx.HTTPError as error:
            raise SimUnavailable(f"X-Plane did not answer: {error}") from error
        if response.status_code != 200:
            raise SimUnavailable(f"X-Plane refused the change ({response.status_code}).")

    def read_text(self, name: str) -> str:
        """One dataref by its own name, read once: for text the sim is slow to give. Empty when the sim has none so called."""
        try:
            response = httpx.get(f"{self.rest}/datarefs", params={"filter[name]": name}, timeout=5)
            found = read_json(response.text)["data"] if response.status_code == 200 else []
            if not found:
                return ""
            response = httpx.get(f"{self.rest}/datarefs/{int(found[0]['id'])}/value", timeout=5)
            text = decode_value(found[0]["value_type"], read_json(response.text)["data"])
            return text if isinstance(text, str) else ""
        except httpx.HTTPError as error:
            raise _unavailable(error) from error
        except (ValueError, LookupError, AttributeError, TypeError, OverflowError) as error:  # no answer the sim gives
            raise SimUnavailable(f"X-Plane did not give {name}.") from error

    def read_once(self) -> SimState:
        """One REST read of every dataref; used by `proatc check`."""
        if not self._refs:
            self.resolve()
        state: dict[str, Any] = {}
        with httpx.Client(timeout=5, headers={"Accept": "application/json"}) as client:
            for ref in self._refs.values():
                response = client.get(f"{self.rest}/datarefs/{ref.id}/value")
                value = decode_value(ref.value_type, response.json()["data"]) if response.status_code == 200 else None
                if value is not None:
                    state[ref.key] = value
        return cast("SimState", state)  # its keys are the names of DATAREFS

    # ---- WebSocket ---------------------------------------------------------

    def start(self) -> None:
        """Start streaming. Safe to call before the sim is up: it keeps trying in the background."""
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="xpbridge", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def snapshot(self) -> SimState:
        with self._lock:
            state = cast("SimState", dict(self._state))  # its keys are the names of DATAREFS
        if "lat" not in state or "lon" not in state:  # half a position is none: whoever finds the one uses both
            state.pop("lat", None)
            state.pop("lon", None)
        if state and self.callsign:
            state["callsign"] = self.callsign
        if state and self.power is not None:
            state["radios_off"] = self.power.off(state)
        overlay = self.overlay
        return overlay(state) if overlay is not None and state else state

    def status(self) -> dict:
        """The connection as the window shows it. `connected` keeps its meaning (data has come in on the open
        socket); `stale` adds that nothing has come for STALE_S seconds, as when the sim freezes or pauses."""
        connected = self.connected
        age = time.monotonic() - self.last_update if self.last_update else None
        return {
            "connected": connected,
            "age_s": None if age is None else round(age, 1),
            "stale": bool(connected and age is not None and age > STALE_S),
            "problem": self.problem,
        }

    def wait_for_data(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.last_update:
                return True
            time.sleep(0.05)
        return False

    def _run(self) -> None:
        while not self._stop.is_set():
            before = self.last_update  # moved by the time it fails: data had flowed, so the sim was lost
            try:
                if not self._refs:
                    self.resolve()
                with connect(self.ws_url, open_timeout=5) as socket:
                    socket.send(
                        json.dumps(
                            {
                                "req_id": 1,
                                "type": "dataref_subscribe_values",
                                "params": {"datarefs": [{"id": ref_id} for ref_id in self._refs]},
                            }
                        )
                    )
                    while not self._stop.is_set():
                        try:
                            message = json.loads(socket.recv(timeout=1))
                        except TimeoutError:
                            continue
                        self._handle(message)
            except Exception as error:
                # Sim closed, restarted or not up yet: ids are per session, so look them up again.
                self.problem = problem_of(error, data_flowed=self.last_update != before)
                self.connected = False
                self._refs.clear()
                self._caps = None
                with self._lock:
                    self._state.clear()
                if self._stop.wait(3):
                    return

    def _handle(self, message: dict) -> None:
        if message.get("type") != "dataref_update_values":
            return
        with self._lock:
            for ref_id, raw in message.get("data", {}).items():
                ref = self._refs.get(int(ref_id))
                if ref:
                    value = decode_value(ref.value_type, raw)
                    if value is None:
                        # Not a number (X-Plane sends one it cannot write as null): as if the sim had not said it,
                        # so that what reads it takes its own default instead of failing on None.
                        self._state.pop(ref.key, None)
                    else:
                        self._state[ref.key] = value
        self.last_update = time.monotonic()
        self.connected = True
        self.problem = None
