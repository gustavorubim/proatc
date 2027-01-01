"""The radio session: pilot transmissions in (voice, typed or clicked), controller transmissions out.

A controller only answers when the tuned frequency belongs to a station in range, and the
ATIS plays while an ATIS frequency is tuned. Without a sim connection the session falls
back to a free-talking controller so the audio chain can still be tested.

Everything the session does is reported through `emit` (see events.py), so the same code
drives the terminal and the desktop app.
"""

from __future__ import annotations

import json
import logging
import math
import queue
import re
import threading
import time
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from . import airac, audio_io, flightreview, heard, phrasing, questions, realtraffic, resolver, soundcheck, system_check
from . import report as problem_report
from .airframes import Airframes
from .airspace import open_airspace
from .airways import open_airways
from .atis import AtisBook, forget_observed, real_summary
from .audio_io import MIC_RATE, Player, Recorder
from .builtin import Builtin
from .centers import CenterIndex
from .clock import REAL, Clock
from .config import (
    NO_KEY,
    PROJECT_DIR,
    Config,
    Ptt,
    _apply,
    env_value,
    load_settings,
    openrouter_key,
    save_overrides,
    save_settings,
    validate,
)
from .datalink import Datalink
from .datalink import Service as DatalinkService
from .datis import RealAtis
from .debrief import as_text, review
from .engine import Engine
from .events import Emit, console
from .flightlog import WITH_CONTEXT, FlightLog
from .health import check, for_app
from .hotkeys import Hotkeys
from .intents import Intent, IntentParser, _clean, in_words
from .joystick import JoystickButtons
from .llm import Controller, LlmError, one_call
from .metar import MetarStore
from .navdata import AirportDB, NoXPlane, is_xplane
from .navfix import open_navfix
from .phraseology import filed_callsign
from .procedures import NavaidNames, route_fixes
from .ptt import PushToTalk
from .radio import AtisBroadcaster, SecondRadio, SimClock, briefing, current_station, is_atis, observe, station_voice, transmit
from .radiopower import RadioPower
from .replay import load as load_log
from .replay import snapshot
from .simatis import SimAtis
from .smallmodel import ENOUGH, SmallParser
from .startup import Startup
from .stt import SpeechToText
from .stt import fetch as fetch_speech_model
from .tts import TextToSpeech, download_models, models_present
from .xpbridge import SimUnavailable, XPBridge, describe, magnetic_variation, same_channel, transmit_radio, tuned_khz

if TYPE_CHECKING:
    from typing import Any, Literal

    from .atis import Issue
    from .centers import AnyStation
    from .config import Audio
    from .engine import Reply
    from .flightplan import FlightPlan
    from .mapdata import MapData
    from .routemap import RouteMap
    from .simstate import SimState

log = logging.getLogger(__name__)
NO_MODEL = "Without a language model only standard calls and exact readbacks are understood. The calls to click work."
ADD_KEY = "Add an OpenRouter key or a model on this computer under Settings, Language model."
MAX_TRANSMISSION_S = 90  # the longest a transmission records: a full clearance readback takes about twenty

MIN_SECONDS = 0.4


INSTRUCTOR = (
    "You are a flight instructor sitting next to a pilot in a flight simulator. In plain language and at most three "
    "short sentences, say what the controller's instruction means, what it asks the pilot to do (the level, heading, "
    "speed, frequency, route or runway to go to or set), and what to read back. Do not say how to handle the aircraft "
    "to do it: nothing about power, pitch, flaps, trim or the autopilot, which depend on the aircraft and are the "
    "pilot's own. No markdown, no lists, no lecture on phraseology."
)
DEBRIEFER = (
    "You are a flight instructor debriefing a pilot's radio work after a flight in a flight simulator. You get counts "
    "and a list of events. In at most four short sentences, say what went well, what to work on first, and one concrete "
    "tip. Plain language, no markdown, no lists, no score."
)
TRACE_EVERY_S = 20
TUNE_WAIT_S = 5.0  # how long a written frequency may take to be reported: real sims have taken over 2 s
# Calls on offer that are never "what to say next": questions, and ways out of an instruction.
GENERIC_CALLS = (
    "Say again", "Radio check", "Deviate left", "Deviate right", "Destination weather", "Clear of weather", "Unable",
    "Confirm level", "Verify altitude", "Expected approach", "Wind check", "Return to stand", "Return to gate",
)  # fmt: skip


NEW_FLIGHT = "New flight: clearances and contacts cleared."  # the app clears its contacts on it (store.ts)


def this_flight(entries: list[dict]) -> list[dict]:
    """The records since the last flight began: a debrief is of one flight, not of every flight since the app opened."""
    starts = [i for i, entry in enumerate(entries) if entry.get("type") == "info" and entry.get("text") == NEW_FLIGHT]
    return entries[starts[-1] + 1 :] if starts else entries


def what_to_say(suggestions: list[dict]) -> list[dict]:
    """The calls worth suggesting next: the answers to the controller's question first, never a generic one."""
    answers = [call for call in suggestions if call.get("answers")]
    return answers + [call for call in suggestions if call["label"] not in GENERIC_CALLS and not call.get("answers")]


def audio_options() -> dict:
    """Microphones and speakers to choose from: the devices of the system's default audio interface, by name."""
    return {
        "inputs": [{"id": number, "name": name} for number, name in audio_io.devices("input")],
        "outputs": [{"id": number, "name": name} for number, name in audio_io.devices("output")],
    }


def named_devices(audio: Audio) -> dict:
    """The names of the devices a settings file from before 0.51 has by number, as the system numbers them now."""
    names: dict[str, str | None] = {}
    for kind in ("input", "output"):
        number = getattr(audio, f"{kind}_device")
        if number is None or getattr(audio, f"{kind}_name"):
            continue
        name = next((name for found, name in audio_io.devices(kind) if found == number), None)
        if name:
            names[f"{kind}_name"], names[f"{kind}_device"] = name, None
    return names


@dataclass
class Keyed:
    """One press of the talk key: the frequency it was begun on and what was said. Each keeps its own, so that a
    call made while another is still being answered does not take its place."""

    khz: int | None = None
    press: int | None = None
    recording: bool = False  # the microphone started
    audio: np.ndarray | None = None  # what it heard, once the key was let go
    ended: threading.Event = field(default_factory=threading.Event)
    ended_khz: int | None = None  # the frequency it was ended on
    ended_at: float = 0.0  # when the pilot stopped talking: the wait for the answer counts from here


class Session:
    """Owns the models, the sim connection and the rules engine for one run of the app."""

    def __init__(self, config: Config, emit: Emit = console, clock: Clock = REAL) -> None:
        self.config, self._sink = config, emit
        self.clock = clock  # every wait and sleep of the radio goes through it (tests/sim.py runs it simulated)
        self.log = FlightLog()
        self.usage: dict = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost": 0.0}
        self.jobs: queue.Queue = queue.Queue()
        self.busy = threading.Event()
        self.ready = False
        self.controller: Controller | None = None
        self.parser: SmallParser | IntentParser | None = None
        self.builtin = Builtin(changed=self._builtin_changed, tell=lambda kind, text: self.emit({"type": kind, "text": text}))
        self._histories: dict[str, list[dict]] = {}  # what was said with each station, for the language model
        self._builtin_seen: tuple[str, str] | None = None  # its address, as last connected to
        self.model_test: dict | None = None  # how the user's own local model did with a few calls (smallmodel.QUICK_TEST)
        self.download_models = False  # the desktop app fetches missing voice files itself
        self.ask_folder = False  # and asks for the X-Plane folder when it is not found
        self._folder_given = threading.Event()
        self.options: dict = {"inputs": [], "outputs": [], "voices": [], "joysticks": []}
        self.capturing = False
        self.joystick: JoystickButtons | None = None
        self.sim_atis: SimAtis | None = None  # X-Plane's own ATIS, silent while this one plays
        self.airframes: Airframes | None = None  # the callsign typed for each aircraft and livery
        self._callsign_lock = threading.RLock()
        # Radio calls on keys and buttons. Everything it is given is looked up when it is needed: most comes later.
        self.hotkeys = Hotkeys(
            act=self._hotkey,
            save=lambda entries: self.apply_settings({"hotkeys": {"keys": entries}}),
            tell=lambda text: self.emit({"type": "info", "text": text}),
            talk_key=lambda key: self.ptt.is_key(key),
            talk_button=lambda: (config.ptt.joystick, config.ptt.joystick_button),
            talking=lambda: self.capturing or self.ptt.pressed.is_set(),
        )
        self.hotkeys.on_change = self._recording
        self.hotkeys.use(config.hotkeys.keys)
        self._traced: tuple | None = None
        self._traced_plan: dict | bool | None = False  # the plan is noted the first time, even when there is none
        self._last_atc: tuple[str, str] | None = None
        self._read_back: tuple | None = None  # (instruction, reminded) the copilot has already read back
        self._followed: tuple | None = None  # (frequency, hand-off number) the copilot has already tuned
        self._asked_of: dict[str, object] = {}  # radio -> the last frequency asked of it: an earlier one is not waited for
        self._speaking: Keyed | None = None  # the call being made: the key is down
        self.computer: list[dict] = []  # what could be checked about this computer (system_check.py)
        self.navdata: airac.NavData | None = None  # the navigation data the sim loads and its AIRAC cycle (airac.py)
        self._plan_warning: tuple = (None, "")  # the plan last checked against it, and what there was to say
        self._left_out: tuple = (None, [])  # the plan last looked through for words nothing has the name of, and those words
        self._checking = False  # a sound check is queued or running
        self._answers: queue.Queue = queue.Queue()  # the person's answers to the sound check's questions
        checked = soundcheck.last(PROJECT_DIR / "logs")
        self.last_sound_check: str = checked.get("verdict", "") if isinstance(checked, dict) else ""
        self._clicked: list[str] = []  # the calls clicked and not yet answered, by their buttons
        self._clicked_lock = threading.Lock()
        self._keying = threading.Lock()  # between the key going down and a finished job letting others talk
        self._tx_timer: threading.Timer | None = None  # ends a transmission MAX_TRANSMISSION_S after key-down
        self._missed: tuple | None = None  # a readback of the copilot's that nobody heard, tried once more
        self.real_traffic: realtraffic.RealTraffic | None = None  # the real aircraft around, while switched on
        self.datalink: DatalinkService | None = None  # CPDLC; answers only while it is switched on
        self._traffic_airports: tuple | None = None  # what the traffic map drew last (server._airports_around)
        self.map_data: MapData | None = None  # the ground under that map (server.map_data)
        self.route_map: RouteMap | None = None  # the plan on it (server.route_map)
        self._traced_runways: dict = {}  # the runways real aircraft were seen using, as last written to the journal

    # ---- events -------------------------------------------------------------

    def emit(self, event: dict) -> None:
        """Report an event to the terminal or the app, and keep it in the flight log."""
        if event.get("type") == "unsaid":
            # A controller's call that was decided and not heard: kept in the journal, not shown or spoken.
            try:
                self.log.note("unsaid", None, **{key: value for key, value in event.items() if key != "type"})
            except Exception:
                pass  # the log must never break the radio
            return
        if event.get("type") == "atc":
            self._last_atc = (event["station"], event["text"])
        elif event.get("type") == "info" and event.get("text") == NEW_FLIGHT:
            self._last_atc = None  # nothing said on the flight before is explained, or told to the model
            self._histories.clear()
        try:
            self.log.record(event, self._context() if event.get("type") in WITH_CONTEXT else None)
        except Exception:
            pass  # the log must never break the radio
        self._sink(event)

    # ---- the journal on disk -----------------------------------------------

    def _start_journal(self) -> None:
        """From here on the flight is written to disk as it happens (see flightlog.py)."""
        from importlib.metadata import PackageNotFoundError, version

        try:
            release = version("proatc")
        except PackageNotFoundError:
            release = "source"
        if self.log.keep_journal(PROJECT_DIR / "logs" / "journal") is None:
            return
        self.log.note("session", version=release, seed=self.engine.seed, model=self.config.llm.model,
                      voice_engine=self.tts.engine_name, copilot=self.config.atc.copilot)  # fmt: skip
        threading.Thread(target=self._trace_loop, name="journal-trace", daemon=True).start()

    def _trace_loop(self) -> None:
        stop = threading.Event()
        while not self.clock.wait(stop, TRACE_EVERY_S):
            try:
                self.trace()
            except Exception:
                pass  # the journal must never break the radio

    def trace(self) -> None:
        """Where the aircraft is and who answers on the tuned frequency; the plan when it changes."""
        plan = self.engine.flight.plan.summary() if self.engine.flight.plan else None
        if plan != self._traced_plan:
            self._traced_plan = plan
            self.log.note("plan", plan=plan)
        context = self._context()
        if context is None:
            return
        if self.engine.runway_watch is not None or self.engine.real_atis is not None:
            # The runways real aircraft are seen using, and the ones the real ATIS gives, when either changes: a replay
            # is given them back (replay.py), and a runway that surprised the pilot can be traced to where it came
            # from. Without the ATIS's, a flight whose runway the real airport turned round could not be replayed.
            seen = self.engine.runway_watch.summary() if self.engine.runway_watch is not None else {}
            note = {"seen": seen, "atis": real_summary()}
            if note != self._traced_runways:
                self._traced_runways = note
                self.log.note("runways", **note, real_weather=bool(self.engine._real_weather))
        if self.real_traffic is not None:
            # The aircraft themselves are left out of a trace; what the feed was doing is kept. Counted from the sim's
            # whole picture: what the log keeps with a call (`replay.snapshot`) is only the aircraft near enough to matter.
            around = self.bridge.snapshot().get("real_traffic")
            context["traffic"] = realtraffic.journal_note(self.real_traffic.status(), around)
            broadcaster = getattr(self, "broadcaster", None)  # allowed(own attribute): none before load()
            if broadcaster is not None and self.config.atc.chatter != "off":
                # Chatter is not written to the journal. What the real aircraft's calls were doing is: a frequency
                # that stayed silent with real-world traffic on could not be explained from a flight's record.
                context["traffic"]["heard"] = broadcaster.party.note()
        context["raw"] = {
            key: value for key, value in context["raw"].items() if not key.startswith("tcas_") and key != "real_traffic"
        }
        mark = (context["tuned"], context["station"], context["raw"].get("lat"), context["raw"].get("lon"),
                context["raw"].get("elevation_m"), json.dumps(context["flight"], sort_keys=True, default=str))  # fmt: skip
        if mark != self._traced:  # a parked aircraft is not written every twenty seconds
            self._traced = mark
            self.log.note("trace", context)

    def _context(self) -> dict | None:
        if not self.ready or not self.bridge.connected:
            return None
        raw = self.bridge.snapshot()
        khz, station = current_station(self.db, raw)
        state = describe(raw)
        keep = ("lat", "lon", "altitude_ft", "height_agl_ft", "heading_mag", "groundspeed_kt", "on_ground", "squawk")
        context = {
            "tuned": f"{khz / 1000:.3f}" if khz else None,
            "station": station.callsign if station else None,
            "aircraft": {key: state[key] for key in keep if key in state},
            "flight": self.engine.summary(),
            "raw": snapshot(raw),  # what a replay of this log feeds back to the engine
        }
        arrival = self.engine.flight.arrival
        if arrival is not None and arrival.plan is not None:
            # The way in as approach last worked it out, for whoever reads the journal: where the legs go, how many
            # miles were left, and how old that is. Nothing in the app or the engine reads it back.
            context["arrival_plan"] = {**arrival.plan.note(), "age_s": round(self.engine.now() - arrival.plan.made_at)}
        return context

    # ---- start-up -----------------------------------------------------------

    def _open_airports(self, startup: Startup) -> AirportDB:
        """X-Plane's airports. A sim the installer's record does not lead to is asked for, and the start goes on."""
        asked = False
        while True:
            try:
                db = AirportDB.open(self.config.sim.xplane_path, progress=startup.part)
            except NoXPlane:
                if not self.ask_folder:
                    raise
                asked = True
                self._folder_given.clear()
                self.emit({"type": "xplane_folder", "wanted": True})
                self._folder_given.wait()
                continue
            if asked:
                self.emit({"type": "xplane_folder", "wanted": False})
            return db

    def use_xplane(self, folder: str) -> None:
        """The X-Plane folder, chosen in the window: kept, and the start goes on with it."""
        chosen = Path(folder)
        if not is_xplane(chosen):
            raise ValueError(
                f"X-Plane 12 is not in {folder}. Choose the folder that holds X-Plane itself and its Resources folder."
            )
        self.apply_settings({"sim": {"xplane_path": str(chosen)}})
        self._folder_given.set()

    def load(self) -> None:
        config, emit = self.config, self.emit
        # The window shows a loading bar from these steps; the status lines go to the engine's log and the journal.
        startup = Startup(emit)
        startup.step("airports")
        emit({"type": "status", "text": "Reading X-Plane airport data..."})
        self.db = self._open_airports(startup)
        startup.step("speech_to_text")
        emit({"type": "status", "text": "Loading speech models (first run downloads the speech-to-text model)..."})
        if self.download_models and fetch_speech_model(config.stt, lambda done: startup.part(0.9 * done), startup.downloading):
            emit({"type": "status", "text": "Speech-to-text model downloaded."})
        self.stt = SpeechToText(config.stt)
        startup.step("voice")
        if self.download_models and not models_present():
            download_models(lambda text: emit({"type": "status", "text": text}), lambda done: startup.part(0.8 * done),
                            startup.downloading)  # fmt: skip
        try:
            self.tts = TextToSpeech(config.tts)
        except Exception as error:
            if config.tts.engine == "kokoro":
                raise
            # The trial engine could not be loaded (its model is fetched the first time): the usual one is used.
            emit({"type": "error", "text": f"The Phonon voice engine could not be loaded ({error}). Using Kokoro."})
            config.tts.engine = "kokoro"
            self.tts = TextToSpeech(config.tts)
        self.tts.speak("Radio check.")  # the first synthesis is several seconds slower than the rest
        emit({"type": "status", "text": f"Speech-to-text on {self.stt.device.upper()}."})
        startup.step("sim")

        self.set_key(openrouter_key())
        if not self.controller and self.builtin.state != "starting":
            emit({"type": "info", "text": f"{NO_MODEL} {ADD_KEY}"})

        self.bridge = XPBridge(config.sim.host, config.sim.port)
        self.bridge.callsign = str(load_settings().get("callsign") or "")
        self.airframes = Airframes(self.bridge, PROJECT_DIR / "data" / "callsigns.json", self._aircraft_changed)
        self.airframes.start()
        self.bridge.power = RadioPower(PROJECT_DIR / "data" / "radio-power.json")
        self.bridge.power.enabled = config.atc.radio_power
        self.bridge.start()
        self.sim_atis = SimAtis(self.bridge, PROJECT_DIR / "data" / "sim-atis-off", config.sim.quiet_atis)
        self.sim_atis.start()
        if self.bridge.wait_for_data(4):
            emit({"type": "status", "text": f"Connected to X-Plane. Aircraft: {describe(self.bridge.snapshot())}"})
        else:
            emit({"type": "status", "text": "X-Plane not connected yet. I will connect when a flight is loaded; "
                                            "until then the controller talks freely."})  # fmt: skip

        startup.step("navigation")
        self._keep_device_names()
        self.player = Player(config.audio.output_device, name=config.audio.output_name, tell=self._device_told)
        self.book = AtisBook()
        root = self.db.xplane_root
        self.centers = CenterIndex.open(root)
        self.db.centers = self.centers
        self.metars = MetarStore(root)
        self.navfix = open_navfix(root)
        self.db.metars = self.metars
        self.engine = Engine(
            self.db, centers=self.centers, navaids=NavaidNames(root), navfix=self.navfix, metars=self.metars,
            holding=config.atc.holding, traffic=config.atc.traffic, airspace=open_airspace(root), clock=SimClock(self.clock),
            airways=open_airways(root), real_atis=RealAtis() if config.atc.real_atis else None,
        )  # fmt: skip
        self.engine.clock = self.engine.now
        self.engine.on_new_flight = lambda: emit({"type": "info", "text": NEW_FLIGHT})
        self.use_real_traffic(config.atc.real_traffic)
        startup.step("radios")
        radio_db = AirportDB()  # the background thread's own connection
        radio_db.centers, radio_db.metars = self.centers, self.metars
        self.broadcaster = AtisBroadcaster(
            self.bridge, radio_db, self.tts, self.player, self.book, config, self.busy, self.engine, emit,
            after=lambda: self.jobs.put(("after", None, None)), clock=self.clock,
        )  # fmt: skip
        self._share_feed()  # real-world traffic was switched on before the radio was made
        link_db = AirportDB()  # the datalink's threads take turns on their own connection
        link_db.centers, link_db.metars = self.centers, self.metars
        link = Datalink(link_db, self.engine, self.book, self.bridge, emit, self.clock.monotonic,
                        after=lambda: self.jobs.put(("after", None, None)))  # fmt: skip
        self.datalink = DatalinkService(link, root, emit, PROJECT_DIR / "datalink")
        self.use_datalink(config.atc.datalink)
        self.broadcaster.start()
        second_db = AirportDB()  # each background thread has its own connection
        second_db.centers, second_db.metars = self.centers, self.metars
        self.second_radio = SecondRadio(
            self.bridge, second_db, self.tts,
            Player(config.audio.output_device, alongside=True, name=config.audio.output_name), self.book, config, emit,
            clock=self.clock, engine=self.engine,
        )  # fmt: skip
        self.second_radio.start()
        self.ptt = PushToTalk(config.ptt.key, on_down=self._key_down, on_up=self._key_up, hotkeys=self.hotkeys)
        self.ptt.start()
        self.hotkeys.start()
        self.navdata = airac.installed(root)
        self.computer = system_check.this_computer(self.ptt.listening())
        self.computer += [check for check in [airac.computer_check(self.navdata)] if check]
        for note in system_check.startup_notes(self.computer):
            emit({"type": "info", "text": note})
        self.joystick = JoystickButtons(self._joystick_button, config.ptt.joystick, config.ptt.joystick_button)
        self.joystick.watch(self.hotkeys.buttons, self.hotkeys.button_down)
        self.joystick.on_state = self._joysticks_seen
        self.joystick.start()
        self.recorder = Recorder(
            config.audio.input_device, limit_s=MAX_TRANSMISSION_S, name=config.audio.input_name, tell=self._device_told
        )
        audio_io.on_look = lambda: self.options.update(audio_options())  # one plugged in later can be chosen too
        try:
            self.options.update(audio_options())
            if not self.options["inputs"]:
                emit({"type": "info", "text": "No microphone was found. The calls to click and typed calls work; one plugged in "
                                              "later is found by itself."})  # fmt: skip
            self.options["voices"] = self.tts.voices()
        except Exception:
            pass  # the settings screen then offers no choices; everything else works
        self.ready = True
        startup.done()
        self._start_journal()
        emit({"type": "status", "text": f"\nReady. Hold [{self.talk_key()}] to talk, release to send. Ctrl+C to quit.\n"})

    def talk_key(self) -> str:
        """What to hold to talk, for the window: the keyboard key, or the joystick's button where there is no key."""
        ptt = self.config.ptt
        if ptt.key != NO_KEY:
            return ptt.key
        return f"button {ptt.joystick_button + 1}" if ptt.joystick and ptt.joystick_button is not None else ""

    def _key_down(self) -> None:
        """The pilot keyed the microphone. From now nobody else talks, the microphone records, and the call is
        for whoever is on this frequency, even while the job that will answer it is still waiting its turn
        (the copilot may be tuning, or a reply still being spoken)."""
        if self._checking:
            # It would take the microphone from the sound check, and what is said into it is not for a controller.
            self.emit({"type": "info", "text": "The sound check is running: the talk key makes no call until it ends."})
            return
        with self._keying:
            self.busy.set()
        # The limit counts from now, when the microphone starts, not from when the radio gets to the call.
        timer = threading.Timer(MAX_TRANSMISSION_S, self._too_long, args=(None,))
        timer.args = (timer,)
        timer.daemon = True
        self._tx_timer = timer
        timer.start()
        khz = tuned_khz(self.bridge.snapshot()) if self.ready and self.bridge.connected else None
        call = self._speaking = Keyed(khz, getattr(self.ptt, "presses", None))
        recorder = getattr(self, "recorder", None)  # allowed(own attribute): none before load()
        if recorder is not None:
            try:
                recorder.start()
                call.recording = True
            except Exception as error:  # the job tries again, and reports what is wrong
                self.emit({"type": "error", "text": f"Microphone: {error}"})
        self.emit({"type": "tx", "on": True})
        self.jobs.put(("voice", call, None))

    def _key_up(self) -> None:
        """The transmission ended: the microphone stops now, even while the job for the call is still waiting
        its turn. What it recorded waits for that job, whatever is said after it."""
        timer, self._tx_timer = self._tx_timer, None
        if timer is not None:
            timer.cancel()
        call, self._speaking = self._speaking, None
        if call is None:
            return  # the press made no call (_key_down): the microphone may be the sound check's
        recorder = getattr(self, "recorder", None)  # allowed(own attribute): none before load()
        if recorder is not None:
            try:
                heard = recorder.stop()
                if call.recording:
                    call.audio = heard
            except Exception as error:
                self.emit({"type": "error", "text": f"Microphone: {error}"})
        self.emit({"type": "tx", "on": False})
        call.ended_khz = tuned_khz(self.bridge.snapshot()) if call.khz is not None and self.bridge.connected else None
        call.ended_at = time.perf_counter()
        call.ended.set()

    def _microphone_again(self, call: Keyed) -> bool:
        """The microphone did not start when the key went down (that was reported): try once more, for that same
        press while it is still held. Under the key's lock, so a release waits for this and then stops it."""
        with getattr(self.ptt, "lock", None) or nullcontext():
            if call.ended.is_set() or call is not self._speaking or not self.ptt.pressed.is_set():
                return False
            try:
                self.recorder.start()
                call.recording = True
                return True
            except Exception as error:
                self.emit({"type": "error", "text": f"Microphone: {error}"})
                return False

    def _too_long(self, timer: Any) -> None:
        """A key left down (a window or a device gone, a key the system never let go): the transmission ends."""
        if self._tx_timer is not timer or not self.ptt.pressed.is_set():
            return
        self.ptt.release()  # and so _key_up: the microphone stops
        self.emit(
            {"type": "info", "text": f"transmission ended after {MAX_TRANSMISSION_S} seconds: release the key between calls"}
        )

    def _joystick_button(self, down: bool) -> None:
        if down and (self.capturing or self.hotkeys.recording):
            return
        self.ptt.press() if down else self.ptt.release()

    def _joysticks_seen(self) -> None:
        """Joysticks were looked for: "This computer" says what was found, or why none can be read."""
        assert self.joystick is not None, "it is the joystick's own reader that calls this"
        check = system_check.joystick(self.joystick.names, self.joystick.error)
        self.computer = [other for other in self.computer if other["id"] != check["id"]] + [check]
        for note in system_check.startup_notes([check]):
            self.emit({"type": "info", "text": note})

    # ---- hotkeys --------------------------------------------------------------

    def record_hotkey(self, action: str, replaces: str | None = None) -> None:
        """Map the next key, combination or joystick button pressed to an action (hotkeys.py)."""
        if not self.ready:
            raise ValueError("Pro ATC is still starting.")
        if self.capturing:
            raise ValueError("A push-to-talk key is being chosen: finish that first.")
        self.hotkeys.record(action, replaces)

    def _recording(self) -> None:
        """A recording began, ended, or changed what there is: the settings show it at once."""
        self.emit({"type": "hotkeys", **self.hotkeys.view()})
        if self.joystick is None:
            return
        if self.hotkeys.recording:
            self.joystick.capture(self.hotkeys.button_recorded)
        else:
            self.joystick.cancel_capture()

    def _hotkey(self, action: str, what: dict | str | None) -> None:
        """Do what a hotkey is mapped to, as its button in the window would."""
        if isinstance(what, str):  # "tune", with the frequency
            self.tune(what)
        elif action == "copilot":
            self.switch_copilot()
        elif what is None:
            self.ask(action)
        else:
            self.submit(what["text"], Intent.from_dict(what["intent"]), what["label"])

    def set_key(self, key: str | None) -> None:
        """Use this OpenRouter key from now on (None: only the calls to click work). A local model needs no key."""
        llm = self.config.llm
        if llm.provider == "builtin":
            self.builtin.use(llm.builtin_model, llm.builtin_graphics)
        else:
            self.builtin.stop()
        self._connect(key)

    def _connect(self, key: str | None) -> None:
        """Have calls read by the model that is set, if it can be asked now."""
        llm = self.config.llm
        builtin, usable = None, key or llm.provider == "local"
        if llm.provider == "builtin":
            builtin = self.builtin.address()
            usable = builtin is not None
        self._builtin_seen = builtin
        controller = Controller(llm, key, self.usage, builtin) if usable else None
        if controller is not None:
            controller.histories = self._histories  # the same conversations, whoever reads them
        parser = None
        if controller is not None:
            parser = SmallParser(controller) if controller.local else IntentParser(controller)
        self.controller, self.parser = controller, parser
        self.model_test = None
        if parser is not None and controller is not None and controller.local:
            threading.Thread(target=self._try_model, args=(parser,), name="model-test", daemon=True).start()

    def _try_model(self, parser: SmallParser) -> None:
        """Get a model on this computer ready for its first call; one the user chose is also tried with a few calls."""
        try:
            parser.warm()
            if parser.controller.builtin or self.parser is not parser:
                return  # those on the list have been measured
            right, of = parser.test()
        except LlmError as error:
            if self.parser is parser and not parser.controller.builtin:
                self.model_test = {"right": 0, "of": 0, "enough": False, "error": str(error)}
            return
        if self.parser is parser:
            self.model_test = {"right": right, "of": of, "enough": right >= of * ENOUGH, "error": ""}

    def _builtin_changed(self) -> None:
        """The built-in model's server is ready, is being started again, or has failed; or a download went on."""
        if self.config.llm.provider == "builtin" and self.builtin.address() != self._builtin_seen:
            self._connect(None)

    def builtin_model(self, do: str, model: str) -> None:
        """What was asked of the built-in language models in the app. One that is not here yet is downloaded, and is used
        from when it is; until then things stay as they are."""
        if do == "use":
            self.builtin.install(
                model, lambda found: self.apply_settings({"llm": {"provider": "builtin", "builtin_model": found.key}})
            )
        elif do == "cancel":
            self.builtin.cancel()
        elif do == "remove":
            in_use = self.config.llm.provider == "builtin" and self.config.llm.builtin_model == model
            if in_use:
                self.apply_settings({"llm": {"provider": "openrouter"}})
            self.builtin.remove(model)
        else:
            raise ValueError("Unknown request for the built-in language model.")

    # ---- settings -----------------------------------------------------------

    def apply_settings(self, changes: dict) -> None:
        """Change settings from the app: checked, remembered, and applied now where that is possible."""
        cleaned = validate(changes)
        copilot = cleaned.get("atc", {}).get("copilot")
        if copilot:
            helps = [mode for mode in (copilot, self.config.atc.copilot) if mode != "off"]
            if helps:
                cleaned["atc"]["copilot_help"] = helps[0]  # switched off, it is remembered for when it is switched on
        _apply(self.config, cleaned)
        save_overrides(cleaned)
        if "hotkeys" in cleaned:
            self.hotkeys.use(self.config.hotkeys.keys)
            self.emit({"type": "hotkeys", **self.hotkeys.view()})
        if {"provider", "local_url", "local_model", "builtin_model", "builtin_graphics"} & set(cleaned.get("llm", {})):
            self.set_key(openrouter_key())
        if not self.ready:
            return
        audio, ptt, atc = cleaned.get("audio", {}), cleaned.get("ptt", {}), cleaned.get("atc", {})
        if "engine" in cleaned.get("tts", {}):
            self._use_voice_engine(cleaned["tts"]["engine"])
        elif "threads" in cleaned.get("tts", {}):
            threading.Thread(target=self._reload_voices, name="voices", daemon=True).start()
        if {"input_name", "input_device"} & set(audio):
            self.recorder.choose(self.config.audio.input_name)
            self.recorder.device = self.config.audio.input_device
        if {"output_name", "output_device"} & set(audio):
            for player in (self.player, self.second_radio.player):
                player.choose(self.config.audio.output_name)
                player.device = self.config.audio.output_device
        if "key" in ptt:
            self.ptt.set_key(ptt["key"])
        if "joystick" in ptt or "joystick_button" in ptt:
            assert self.joystick is not None, "made before the session is ready"
            self.joystick.bind(self.config.ptt.joystick, self.config.ptt.joystick_button)
        if "copilot" in atc:
            self.log.note("copilot", copilot=atc["copilot"])
            self.jobs.put(("after", None, None))  # it may have something to do at once: a readback is being waited for
        if "holding" in atc:
            self.engine.holding = atc["holding"]
        if "radio_power" in atc:
            assert self.bridge.power is not None, "made before the session is ready"
            self.bridge.power.enabled = atc["radio_power"]
        if "quiet_atis" in cleaned.get("sim", {}) and self.sim_atis is not None:
            self.sim_atis.enabled = cleaned["sim"]["quiet_atis"]
        if "traffic" in atc:
            self.engine.traffic_enabled = atc["traffic"]
        if "real_atis" in atc and bool(atc["real_atis"]) != (self.engine.real_atis is not None):
            self.engine.real_atis = RealAtis() if atc["real_atis"] else None
        if "real_traffic" in atc:
            self.use_real_traffic(atc["real_traffic"])
        if "real_atis" in atc or "real_traffic" in atc:
            self.watch_runways()
        if "datalink" in atc:
            self.use_datalink(atc["datalink"])

    def switch_copilot(self) -> None:
        """The copilot off, or on again with as much help as it gave last (Settings has how much)."""
        atc = self.config.atc
        self.apply_settings({"atc": {"copilot": atc.copilot_help if atc.copilot == "off" else "off"}})
        doing = {"off": "off", "readbacks": "on: it reads instructions back", "full": "on: it reads back, tunes and checks in"}
        self.emit({"type": "info", "text": f"Copilot {doing[atc.copilot]}."})

    def _device_told(self, kind: str, text: str) -> None:
        self.emit({"type": kind, "text": text})

    def _keep_device_names(self) -> None:
        """A device chosen in an earlier version was kept by its number: from now on by its name."""
        try:
            chosen = named_devices(self.config.audio)
            _apply(self.config.audio, chosen)
            kept = (load_settings().get("config") or {}).get("audio") or {}
            chosen = {key: value for key, value in chosen.items() if kept.get(f"{key.split('_')[0]}_device") is not None}
            if chosen:
                save_overrides({"audio": chosen})
        except Exception:
            log.exception("the sound devices chosen by number could not be named")  # the numbers are used, as before

    def use_datalink(self, on: bool) -> None:
        """Start or stop answering the aircraft's CPDLC. While it answers, the centre writes what it can."""
        assert self.datalink is not None, "made before the session is ready"
        self.broadcaster.datalink = self.datalink.link if self.datalink.use(on) else None

    def lead_aircraft(self, aircraft: str, on: bool) -> None:
        """Lead an aircraft's datalink to Pro ATC, or let it go, without making the window wait."""

        def work() -> None:
            assert self.datalink is not None, "made before the session is ready"
            try:
                self.datalink.lead(aircraft, on)
            except (OSError, ValueError) as error:
                self.emit({"type": "error", "text": f"Datalink: {error}"})

        threading.Thread(target=work, name="lead-aircraft", daemon=True).start()

    def watch_runways(self) -> None:
        """Let the engine read the runways in use from the real aircraft, while real-world traffic and real-world
        runways are both on; otherwise forget what was read."""
        watch = self.real_traffic.runways if self.real_traffic is not None and self.engine.real_atis is not None else None
        if self.real_traffic is not None:
            self.real_traffic.look_ahead = watch is not None
        if watch is self.engine.runway_watch:
            return
        with self.engine.lock:
            self.engine.runway_watch = watch
            if watch is None:
                forget_observed()
                self._traced_runways = {}
            else:
                self.engine.share_plan_runways()  # the plan's airports are watched from now

    def use_real_traffic(self, on: bool) -> None:
        """Start or stop asking for the real aircraft around the sim's position. Nothing is asked, and nothing
        is sent, unless this is switched on."""
        if bool(on) == (self.real_traffic is not None):
            return
        if not on:
            assert self.real_traffic is not None, "switched off already is answered above"
            self.bridge.overlay = None
            self.real_traffic.stop()
            self.real_traffic = None
            self.watch_runways()
            self._share_feed()
            return
        atc, recording = self.config.atc, None
        if atc.real_traffic_file:
            try:
                recording = realtraffic.Recording(atc.real_traffic_file)
            except (OSError, ValueError) as error:
                # Whoever named a saved feed did not ask for the sim's position to be sent anywhere: nothing is.
                self.emit(
                    {"type": "error", "text": f"The saved traffic could not be read ({error}). Real-world traffic stays off."}
                )
                return
        key = None if recording else env_value(realtraffic.KEY_NAME)
        budget = None if recording or key else realtraffic.Budget(PROJECT_DIR / "logs" / realtraffic.BUDGET_FILE)
        self.real_traffic = realtraffic.RealTraffic(
            radius_nm=atc.real_traffic_radius_nm, key=key, recording=recording, budget=budget, own_callsigns=self._own_callsigns
        )
        self.bridge.overlay = self.real_traffic.observe
        self.real_traffic.start()
        self.watch_runways()
        self._share_feed()
        source = "a saved feed" if recording else f"{realtraffic.SERVICE} ({realtraffic.ATTRIBUTION})"
        self.emit({"type": "info", "text": f"Real-world traffic is on, from {source}."})

    def _share_feed(self) -> None:
        """Tell the radio whether real aircraft are about: they are then the other flights on the frequency."""
        broadcaster = getattr(self, "broadcaster", None)  # allowed(own attribute): none before load()
        if broadcaster is not None:
            broadcaster.traffic_feed = self.real_traffic

    def _own_callsigns(self) -> tuple[str, ...]:
        """The flight number the user flies under: the real flight of that number is not other traffic."""
        plan = self.engine.flight.plan if getattr(self, "engine", None) else None  # allowed(own attribute): none before load()
        callsign = getattr(plan, "callsign", None)
        return (callsign,) if callsign else ()

    def set_callsign(self, callsign: str) -> None:
        """Fly under this callsign from now on, in this flight and the next ones of this aircraft and livery, with a plan
        or without. Empty: the plan's, or the aircraft's registration."""
        with self._callsign_lock:
            kept = self.airframes is not None and self.airframes.remember(callsign)
            self._use_callsign(callsign, kept)

    def _use_callsign(self, callsign: str, kept: bool) -> None:
        self.bridge.callsign = callsign
        # One not kept for any aircraft yet is for the first one seen.
        save_settings({"callsign": callsign, "callsign_kept": bool(callsign and kept)})

    def _aircraft_changed(self, callsign: str) -> None:
        """Another aircraft or livery was loaded, and this was typed for it before, or nothing was."""
        with self._callsign_lock:
            settings = load_settings()
            waiting = str(settings.get("callsign") or "")
            if waiting and not settings.get("callsign_kept"):
                self.set_callsign(waiting)  # typed before an aircraft was there, or in a version that kept only one
                return
            if self._plan_names_itself():
                callsign = ""
            if callsign == self.bridge.callsign:
                return
            self._use_callsign(callsign, True)
        if callsign:
            # Without the callsign itself: a journal is made anonymous by the callsigns flown under, and it may be changed now.
            self.emit({"type": "info", "text": "The callsign last used with this aircraft is back. The Flight card shows it."})

    def _plan_names_itself(self) -> bool:
        plan = self.engine.flight.plan if getattr(self, "engine", None) else None  # allowed(own attribute): none before load()
        return bool(plan and filed_callsign(plan.callsign))

    def set_plan(self, plan: FlightPlan | None) -> None:
        """A plan given in the app, or None once it is cleared. Its callsign, when it has one, is the one flown under, until
        another is typed: the last one given counts. The one typed for the aircraft comes back after it."""
        self.engine.set_plan(plan)
        with self._callsign_lock:
            if self._plan_names_itself():
                if self.bridge.callsign:
                    self._use_callsign("", True)
            elif self.airframes is not None and self.airframes.callsign() and not self.bridge.callsign:
                self._use_callsign(self.airframes.callsign(), True)

    def say_rules(self, rules: str) -> None:
        """V F R or I F R, chosen in the app. Kept in the journal: a replay is given it at the same moment."""
        if self.engine.say_rules(rules):
            self.log.note("rules", rules=rules)
        else:
            text = "The flight has its clearance already: to change between IFR and VFR, ask the controller."
            self.emit({"type": "info", "text": text})

    def _use_voice_engine(self, name: str) -> None:
        """Change the voice engine now. If the new one cannot be loaded, the one in use stays."""
        previous = self.tts.engine_name
        if name == previous:
            return
        self.emit({"type": "info", "text": f"Loading the {name.title()} voices (the first time, they are downloaded)..."})
        try:
            self.tts.use(name)
            self.tts.speak("Radio check.")
        except Exception as error:
            self.tts.use(previous)
            self.config.tts.engine = previous
            save_overrides({"tts": {"engine": previous}})
            self.emit({"type": "error", "text": f"The {name.title()} voices could not be loaded: {error}"})
            return
        self.options["voices"] = self.tts.voices()
        self.emit({"type": "info", "text": f"Voices: {name.title()}."})

    def _reload_voices(self) -> None:
        """The voices again, on another number of processor cores: a second or two, while the old ones still speak."""
        try:
            self.tts.reload()
        except Exception as error:
            self.emit({"type": "error", "text": f"The voices could not be loaded again: {error}"})

    def remove_joystick(self) -> None:
        """Push-to-talk without the joystick's button. The keyboard key comes back when there was none beside it."""
        changes: dict = {"joystick": None, "joystick_button": None}
        if self.config.ptt.key == NO_KEY:
            changes["key"] = Ptt().key
        self.apply_settings({"ptt": changes})

    def capture_ptt(self, seconds: float = 15.0) -> None:
        """Bind push-to-talk to the next keyboard key or joystick button pressed."""
        from pynput import keyboard

        if self.capturing or self.hotkeys.recording or not self.ready:
            return
        joystick = self.joystick
        assert joystick is not None, "made before the session is ready"
        self.capturing = True
        self.emit({"type": "capture", "active": True})
        done = threading.Event()

        def finish(changes: dict | None) -> None:
            if done.is_set():
                return
            done.set()
            listener.stop()
            joystick.cancel_capture()
            self.capturing = False
            if changes:
                try:
                    self.apply_settings({"ptt": changes})
                except ValueError as error:
                    self.emit({"type": "error", "text": str(error)})
            self.emit({"type": "capture", "active": False})

        def taken(by: str) -> None:
            self.emit({"type": "error", "text": f"That is the hotkey for “{by}”: remove it there first, or choose another."})
            finish(None)

        def on_key(key: Any) -> None:
            name = key.char if isinstance(key, keyboard.KeyCode) else key.name
            used = self.hotkeys.uses_key(key)
            if used:
                taken(used)
            elif name and name != "esc":
                finish({"key": name})
            else:
                finish(None)

        def on_button(device: str, button: int) -> None:
            used = self.hotkeys.uses_button(device, button)
            taken(used) if used else finish({"joystick": device, "joystick_button": button})

        listener = keyboard.Listener(on_press=on_key)
        listener.start()
        joystick.capture(on_button)
        timer = threading.Timer(seconds, lambda: finish(None))
        timer.daemon = True
        timer.start()

    # ---- the radio ----------------------------------------------------------

    def tune(self, mhz: str, other: bool = False) -> None:
        """Set the COM radio selected for transmitting to this frequency, at the pilot's request; with
        `other`, the radio that is not: the one to listen on. Comes back once the aircraft has taken it."""
        if not self.config.sim.allow_tuning:
            raise SimUnavailable("Tuning from the app is switched off (sim.allow_tuning in config.toml).")
        asked = float(mhz) * 1000
        khz = int(round(asked)) if math.isfinite(asked) else 0
        if not 118000 <= khz <= 136990:
            raise SimUnavailable(f"{mhz} is not a voice frequency.")
        radio = transmit_radio(self.bridge.snapshot())
        radio = 3 - radio if other else radio
        key: Literal["com1_khz", "com2_khz"] = "com1_khz" if radio == 1 else "com2_khz"
        asking = self._asked_of[key] = object()
        self.bridge.write(key, khz)
        deadline = self.clock.monotonic() + TUNE_WAIT_S
        while self._asked_of[key] is asking:  # another frequency since: there is nothing more to say of this one
            # Looked at once more when the wait is over: a report that came just then is not a failure.
            reported = self.bridge.snapshot().get(key)
            # The sim may report the name of the 8.33 kHz channel it snapped to.
            if reported is not None and same_channel(khz, reported):
                self.emit({"type": "info", "text": f"COM{radio} tuned to {int(reported) / 1000:.3f}"})
                return
            if self.clock.monotonic() >= deadline:
                raise SimUnavailable(
                    f"The aircraft did not take {khz / 1000:.3f} on COM{radio}. Some add-on aircraft manage their own radios; tune it in the cockpit."
                )
            self.clock.sleep(0.1)

    def submit(self, text: str, intent: Intent | None = None, label: str = "") -> bool:
        """Queue a transmission that was typed, or clicked from the suggested calls (which carry their intent). A call
        clicked again before it has been answered is the same call, not a second one: it is left out, whichever window
        or device it was clicked in. False when it was."""
        if intent is None:
            self.jobs.put(("typed", text, None))
            return True
        name = label or text
        with self._clicked_lock:
            if name in self._clicked:
                return False
            self._clicked.append(name)
        self._tell_clicked()
        self.jobs.put(("clicked", text, (name, intent)))
        return True

    def _tell_clicked(self) -> None:
        """The calls on their way to an answer: their buttons wait in every window."""
        with self._clicked_lock:
            self.emit({"type": "calling", "labels": list(self._clicked)})

    def _click_over(self, name: str) -> None:
        with self._clicked_lock:
            if name in self._clicked:
                self._clicked.remove(name)
        self._tell_clicked()

    def ask(self, what: str) -> None:
        """Queue a question for the instructor: 'explain' the last instruction, or 'what_next'."""
        self.jobs.put((what, None, None))

    def phrase(self, wanted: str) -> None:
        """Word what the pilot typed as the proper call. Answered with a "phrase" event; nothing is transmitted."""
        threading.Thread(target=self._phrase, args=(wanted,), name="phrase", daemon=True).start()

    def _phrase(self, wanted: str) -> None:
        result: dict = {"note": "Tune a controller's frequency first; then I can word your call."}
        try:
            if self.bridge.connected:
                raw, station, issue = self._station_and_issue()
                if station is not None and station.kind != "atis":
                    calls = self.engine.suggestions(station, issue, raw)
                    ask = None
                    if self.controller:
                        ask = lambda system, user: self.controller.complete(system, user, max_tokens=160, temperature=0.0)  # noqa: E731
                    said = self.engine.flight.last_said.get(station.key, "")
                    opening = self.engine.opening(station, raw)
                    result = phrasing.phrase(wanted, station.callsign, opening, calls, ask, said)
        except LlmError as error:
            result = {"note": str(error)}
        except Exception as error:
            result = {"note": f"That could not be worded: {type(error).__name__}: {error}"}
        self.emit({"type": "phrase", "said": wanted.strip()[:500], "text": result.get("text", ""),
                   "intent": result.get("intent"), "note": result.get("note", "")})  # fmt: skip

    def debrief(self) -> dict:
        """Review the radio work so far; with a language model, add the instructor's remarks."""
        result = review(this_flight(self.log.entries()))
        if self.controller and result["transmissions"] >= 5:  # too little to say anything useful about
            try:
                facts = {key: result[key] for key in ("minutes", "transmissions", "readbacks", "say_again", "stations")}
                facts["events"] = [f"{f['time']} {f['text']}" for f in result["findings"]][:30]
                result["notes"] = self.controller.complete(DEBRIEFER, json.dumps(facts), max_tokens=260, temperature=0.3)
            except LlmError:
                pass  # the counts stand on their own
        result["health"] = self.health()
        self.emit({"type": "debrief", **result})
        return result

    def health(self) -> list[dict]:
        """What went wrong on the radio that the pilot did not cause (health.py), also noted in the journal."""
        try:
            records = list(self.log.records)
            if self.log.journal is not None:
                records = load_log(self.log.journal)["events"]  # the trace is only on disk
            findings = check(this_flight(records), self._locate if self.ready else None)
        except Exception as error:  # the report must never break the debrief
            self.emit({"type": "error", "text": f"health report: {type(error).__name__}: {error}"})
            return []
        self.log.note("health", findings=findings)
        return for_app(findings)

    def _locate(self, ident: str) -> tuple[float, float] | None:
        airport = self.db.airport(ident)
        return (airport.lat, airport.lon) if airport else None

    def save_log(self) -> None:
        extra: dict[str, Any] = {"flight": self.engine.summary() if self.ready else None, "openrouter_usage": dict(self.usage),
                 "model": self.config.llm.model}  # fmt: skip
        if self.ready:
            extra["seed"] = self.engine.seed
        extra["debrief"] = review(this_flight(self.log.entries()))
        extra["debrief_text"] = "\n" + as_text(extra["debrief"])
        if self.ready and self.engine.flight.plan:
            extra["plan"] = self.engine.flight.plan.summary()
        path = self.log.save(PROJECT_DIR / "logs", extra)
        self.emit({"type": "log_saved", "path": str(path)})

    # ---- the sound check and the problem report -----------------------------

    def _sound_check_refused(self, busy: bool, running: bool) -> str | None:
        connected = self.ready and self.bridge.connected
        state = self.bridge.snapshot() if connected else {}
        if busy and not self.busy.is_set() and connected:
            # The ATIS repeating on the tuned frequency is not someone talking: the check may cut it off.
            _, station = current_station(self.db, state)
            busy = station is not None and station.kind != "atis"
        return soundcheck.refusal(connected, state, busy, running)

    def start_sound_check(self) -> None:
        """Queue the sound check, unless it would talk over a flight. Only ever started by the person."""
        reason = self._sound_check_refused(self.busy.is_set() or getattr(self.player, "playing", False), self._checking)
        if reason:
            self.emit({"type": "sound_check", "state": "refused", "text": reason})
            return
        self._checking = True
        while not self._answers.empty():
            self._answers.get_nowait()  # an answer left from a check that was stopped
        self.jobs.put(("sound_check", None, None))

    def answer_sound_check(self, heard: soundcheck.Answer) -> None:
        """The person's yes or no, or soundcheck.RECORD; None stops the check."""
        if self._checking:
            self._answers.put(heard)

    def _ask(self, step: int, total: int, title: str, shown: str, question: str, again: bool = False, /) -> soundcheck.Answer:
        while not self._answers.empty():
            if self._answers.get_nowait() is None:  # Stop, clicked while something was playing or recording
                return None
            # Anything else was said before this was asked: a second click on the last answer, from another window.
        moving = self._sound_check_refused(busy=False, running=False)
        if moving:  # the aircraft began to move during the check: stop before the next sound
            self.emit({"type": "info", "text": f"Sound check stopped. {moving}"})
            return None
        if question:
            self.emit({"type": "sound_check", "state": "question", "step": step, "total": total, "title": title,
                       "text": shown, "question": question, "again": again})  # fmt: skip
        else:
            self.emit({"type": "sound_check", "state": "record", "step": step, "total": total, "title": title, "text": shown})
        until = time.monotonic() + soundcheck.ANSWER_WAIT_S
        while True:
            try:
                answer: soundcheck.Answer = self._answers.get(timeout=max(until - time.monotonic(), 0.0))
            except queue.Empty:
                return None
            fits = (again or not question) if answer == soundcheck.RECORD else bool(question)
            if answer is None or fits:
                return answer

    def _tell(self, step: int, total: int, title: str, text: str, seconds: float = 0.0, /) -> None:
        self.emit({"type": "sound_check", "state": "running", "step": step, "total": total, "title": title, "text": text,
                   "seconds": seconds})  # fmt: skip

    def _sound_check(self) -> None:
        """Run the check (from the job queue, so nothing else talks meanwhile) and record what it found."""
        try:
            reason = self._sound_check_refused(busy=False, running=False)  # the aircraft may have moved since
            if reason:
                self.emit({"type": "sound_check", "state": "refused", "text": reason})
                return
            self.second_radio.hold.set()
            self.second_radio.player.stop()
            kit = soundcheck.Kit(self.tts, self.player, self.second_radio, self.recorder, self.config,
                                 lambda: soundcheck.load_engines(self.tts, self.config.tts))  # fmt: skip
            outcome = soundcheck.run(kit, self._ask, self._tell)
        except Exception as error:
            self.emit(
                {"type": "sound_check", "state": "done", "verdict": f"The sound check failed: {type(error).__name__}: {error}"}
            )
            return
        finally:
            self.second_radio.hold.clear()
            self._checking = False
        self.log.note("sound_check", result=outcome)
        soundcheck.keep(outcome, PROJECT_DIR / "logs")
        self.last_sound_check = outcome["verdict"]
        self.emit({"type": "sound_check", "state": "done", "verdict": outcome["verdict"],
                   "steps": [{"title": step["title"], "text": step["shown"], "answer": step["answer"],
                              "problems": step["problems"]} for step in outcome["steps"]]})  # fmt: skip

    def write_report(self, hide: bool) -> None:
        """Write the problem report and tell the window where it is."""
        computer = self.computer or system_check.this_computer(None)
        path = problem_report.write(PROJECT_DIR, self.config, hide, computer)
        self.emit({"type": "report_saved", "path": str(path), "issue": problem_report.ISSUE_URL})

    def review_flight(self, name: str | None = None) -> None:
        """Read a flight's journal as a person would and tell the window what there is to look at
        (flightreview.py): this flight's, or an earlier one's by its journal's name."""
        folder = PROJECT_DIR / "logs" / "journal"
        journal = flightreview.pick(folder, name, self.log.journal)
        if journal is None:
            self.emit({"type": "flight_review", "journal": "", "findings": [], "flights": [], **flightreview.summary([])})
            return
        try:
            records = load_log(journal)["events"]
            findings = flightreview.review(records, self._locate if self.ready else None)
        except Exception as error:  # a journal that cannot be read must not take the radio down
            self.emit({"type": "error", "text": f"That flight could not be reviewed: {type(error).__name__}: {error}"})
            return
        self.emit({"type": "flight_review", "journal": journal.name, **flightreview.summary(records),
                   "findings": flightreview.for_app(findings), "flights": flightreview.flights(folder)})  # fmt: skip

    def share_flight(self, name: str | None = None) -> None:
        """Write an anonymous copy of a flight, with its review, and tell the window where it is. Nothing is
        sent anywhere: the person attaches the file to an issue if they choose to."""
        journal = flightreview.pick(PROJECT_DIR / "logs" / "journal", name, self.log.journal)
        if journal is None:
            self.emit({"type": "error", "text": "There is no flight to share yet."})
            return
        try:
            path = flightreview.share(journal, PROJECT_DIR / "logs" / "shared", problem_report.secrets(self.config),
                                      self._locate if self.ready else None)  # fmt: skip
        except Exception as error:
            self.emit({"type": "error", "text": f"That flight could not be shared: {type(error).__name__}: {error}"})
            return
        self.emit({"type": "flight_shared", "path": str(path), "issue": problem_report.ISSUE_URL})

    def run_forever(self) -> None:
        try:
            while True:
                kind, text, intent = self.jobs.get()
                if kind == "copilot" and not self._wait_for_quiet():
                    continue  # the pilot keyed the microphone or made a call meanwhile: that comes first
                if kind != "after":
                    self.busy.set()
                    self.player.stop()
                    try:
                        if kind == "voice":
                            recorded = text.recording or self._microphone_again(text)
                            if not self.clock.wait(text.ended, MAX_TRANSMISSION_S):
                                self.ptt.release()  # a key the system never let go: _too_long did not come either
                            if recorded:
                                _exchange(self.config, self.bridge, self.db, self.book, self.stt, self.tts,
                                          self.controller, self.player, self.ptt, text, self.engine,
                                          self.parser, self.emit)  # fmt: skip
                        elif kind in ("explain", "what_next"):
                            self._instructor(kind)
                        elif kind == "debrief":
                            self.debrief()
                        elif kind == "sound_check":
                            self._sound_check()
                        elif kind == "copilot":
                            self._copilot_speaks()
                        elif kind == "clicked":
                            self._say(text, kind, intent[1])
                        else:
                            self._say(text, kind, intent)
                    except Exception as error:  # one bad exchange must not end the session
                        self.emit({"type": "error", "text": f"{type(error).__name__}: {error}"})
                    finally:
                        if kind == "clicked":
                            self._click_over(intent[0])
                        with self._keying:  # so that a key going down now is not undone
                            if not self.ptt.pressed.is_set():  # keyed again meanwhile: still nobody else talks
                                self.busy.clear()
                try:
                    self._after_transmission()
                except Exception as error:
                    self.emit({"type": "error", "text": f"copilot: {type(error).__name__}: {error}"})
        except KeyboardInterrupt:
            self.emit({"type": "status", "text": "\nBye."})
        finally:
            self.close()

    def _say(self, text: str, kind: str, intent: Intent | None) -> bool:
        """A typed, clicked or copilot call: spoken in a pilot voice, then answered by whoever was listening.
        True if a station heard it."""
        on_khz = tuned_khz(self.bridge.snapshot()) if self.bridge.connected else None
        self._spoken_for_you(text)
        return _respond(text, kind, intent, time.perf_counter(), self.config, self.bridge, self.db, self.book, self.tts,
                        self.controller, self.player, self.ptt, self.engine, self.parser, self.emit, on_khz=on_khz)  # fmt: skip

    def _spoken_for_you(self, text: str) -> None:
        """A clicked, typed or copilot call is read out in a pilot voice, so the exchange still sounds like radio."""
        if not self.config.tts.speak_pilot_text:
            return
        samples, rate = self.tts.speak(text, voice=self.config.tts.pilot_voice)
        ticket = self.player.play(samples, rate)
        self.player.wait(ticket, should_stop=self.ptt.pressed.is_set)

    # ---- the copilot --------------------------------------------------------

    def _station_and_issue(self) -> tuple:
        raw = self.bridge.snapshot()
        _, station = current_station(self.db, raw)
        issue = None
        if station is not None and station.airport is not None:
            weather = observe(self.db, station.airport, raw)
            issue = self.book.current(station.airport, weather, raw.get("zulu_seconds") or 0.0) if weather else None
        return raw, station, issue

    # The copilot looks at the flight afresh each time something happens (a call was made, a controller has
    # spoken, the tuned frequency has changed) and does the one thing that is due, in this order:
    #   1. read back the instruction the controller on frequency is waiting for;
    #   2. tune the hand-off to follow (the engine keeps the latest one: flight.next_frequency);
    #   3. check in on that frequency.
    # Its calls are decided again when it is about to speak: by then a controller may have said something new.

    def _after_transmission(self) -> None:
        """What the copilot does once something has happened on the radio."""
        if not self.ready or not self.bridge.connected or not self.jobs.empty():
            return
        call = self._copilot_call()
        if call is not None:
            self.jobs.put(("copilot", call["text"], Intent.from_dict(call["intent"])))
            return
        self._follow_handoff()

    def _copilot_call(self) -> dict | None:
        """The call the copilot would make now: the readback the controller on frequency is waiting for, or (in
        full) the check-in on the frequency the flight was handed to. None when there is nothing to say."""
        mode, flight = self.config.atc.copilot, self.engine.flight
        if mode == "off":
            return None
        raw, station, issue = self._station_and_issue()
        if station is None or station.kind == "atis":
            return None
        with self.engine.lock:
            pending, reminded = flight.pending, flight.reminded
            handoff, _ = self.engine.heard_handoff()
            waiting = self.engine.waiting_on(station, raw)
        if waiting:
            if self._read_back == (pending, reminded):
                return None  # read back already; a controller who says it again is read back again
            return self._suggested("Read back", station, issue, raw)
        if mode == "full" and handoff and _same_frequency(handoff, tuned_khz(raw)):
            return self._suggested("Check in", station, issue, raw)
        return None

    def _suggested(self, label: str, station: AnyStation, issue: Issue | None, raw: SimState) -> dict | None:
        return next((call for call in self.engine.suggestions(station, issue, raw) if call["label"] == label), None)

    def _follow_handoff(self) -> None:
        """Tune the hand-off to follow, once for each hand-off given. Not before the controller on frequency has
        had the readback it is waiting for; but a hand-off from a controller no longer tuned is followed at once."""
        mode, flight = self.config.atc.copilot, self.engine.flight
        if not (self.config.sim.allow_tuning and (self.config.sim.auto_tune or mode == "full")):
            return
        raw, station, _ = self._station_and_issue()
        with self.engine.lock:
            # A hand-off the controller has decided and not said yet is not followed: nobody has heard it. Nor is the one
            # before it while that controller, still tuned, has something to say.
            (handoff, given), pending = self.engine.heard_handoff(), flight.pending
            if pending is not None and self.engine.not_yet_said() and not (station and self.engine.given_here(station, raw)):
                pending = None  # and will not be heard: the flight has left who decided it
            waiting = station is not None and pending is not None and self.engine.given_here(station, raw)
            waiting = waiting or (pending is not None and pending is flight.linked)  # by datalink: not before the wilco
        if not handoff or _same_frequency(handoff, tuned_khz(raw)) or self._followed == (handoff, given):
            return
        if waiting or (pending is not None and mode != "full"):
            # Read back first. Only the full copilot, which has heard the hand-off, follows one at once that a
            # controller no longer tuned gave: auto-tune alone waits for the pilot's readback, wherever the pilot
            # has since turned the knob.
            return
        if self._keyed():
            return  # not under the pilot's call: looked at again once it is over
        self._followed = (handoff, given)  # tried once: a failure is reported once, and the pilot is not fought
        try:
            self.tune(handoff)
        except (SimUnavailable, ValueError) as error:
            self.emit({"type": "error", "text": str(error)})
            return
        if mode == "full":
            self.clock.sleep(1.5)  # a moment on the new frequency before calling
            self.jobs.put(("after", None, None))  # then look again: something may have been said meanwhile

    def _keyed(self) -> bool:
        ptt = getattr(self, "ptt", None)  # allowed(own attribute): none before load()
        return ptt is not None and ptt.pressed.is_set()

    def _wait_for_quiet(self, longest: float = 30.0) -> bool:
        """The copilot does not talk over a controller or another aircraft. False if the pilot came first."""
        deadline = self.clock.monotonic() + longest
        while getattr(self.player, "playing", False) and self.clock.monotonic() < deadline:
            if not self.jobs.empty() or self._keyed():
                return False
            self.clock.sleep(0.1)
        return self.jobs.empty() and not self._keyed()

    def _copilot_speaks(self) -> None:
        """Make the call that is due now, which may not be the one that was queued."""
        call = self._copilot_call()
        if call is None:
            return
        with self.engine.lock:
            instruction = (self.engine.flight.pending, self.engine.flight.reminded)
        with self._clicked_lock:
            self._clicked.append(call["label"])  # while the copilot makes a call, the pilot's click on it is not a second
        self._tell_clicked()
        try:
            heard = self._say(call["text"], "copilot", Intent.from_dict(call["intent"]))
        finally:
            self._click_over(call["label"])
        if call["label"] != "Read back":
            return
        # A readback nobody heard (the radio was retuned during it) is tried once more, when the controller who
        # is waiting for it is on frequency again; after that, when the controller says it again.
        if heard or self._missed == instruction:
            self._read_back = instruction
        else:
            self._missed = instruction

    def _instructor(self, kind: str) -> None:
        """'What does that mean?' and 'what do I say now?', answered in the log, not on the radio."""
        if kind == "what_next":
            calls: list[dict] = []
            asked: questions.Question | None = None
            if self.bridge.connected:
                raw, station, issue = self._station_and_issue()
                if station is not None and station.kind != "atis":
                    calls = what_to_say(self.engine.suggestions(station, issue, raw))
                    asked = questions.open_question(self.engine, station)
            if calls:
                text = calls[0]["text"].replace("{destination}", "your destination")
                if asked and calls[0].get("answers"):
                    said = f"The controller asked: “{asked.text}”. You could answer: “{text}”"
                    self.emit({"type": "coach", "text": said})
                else:
                    self.emit({"type": "coach", "text": f"You could say: “{text}”"})
            else:
                self.emit({"type": "coach", "text": "Tune a controller's frequency first; then I can tell you what to say."})
            return
        if not self._last_atc:
            self.emit({"type": "coach", "text": "No controller has said anything yet."})
            return
        if not self.controller:
            self.emit({"type": "coach", "text": "Add an OpenRouter key to have instructions explained."})
            return
        station, said = self._last_atc
        flight = json.dumps(self.engine.summary()) if self.ready else "{}"
        answer = self.controller.complete(
            INSTRUCTOR, f"{station} said: {said}\nThe flight so far: {flight}", max_tokens=220, temperature=0.2
        )
        self.emit({"type": "coach", "text": answer})

    def close(self) -> None:
        self.builtin.close()
        if self.sim_atis is not None:  # ready or not: it is switched as soon as the sim is there
            self.sim_atis.close()
        if self.airframes is not None:
            self.airframes.close()
        if not self.ready:
            return
        self.broadcaster.stop()
        self.second_radio.stop()
        self.player.stop()
        self.ptt.stop()
        self.hotkeys.stop()
        if self.joystick:
            self.joystick.stop()
        self.bridge.stop()


def run(config: Config) -> None:
    session = Session(config)
    session.load()
    session.run_forever()


CHANGED = "the frequency was changed during the call: nobody heard all of it"


def _exchange(config: Config, bridge: XPBridge, db: AirportDB, book: AtisBook, stt: Any, tts: Any, controller: Any, player: Any, ptt: PushToTalk, call: Keyed, engine: Engine | None=None, parser: Any=None,
              emit: Emit = console) -> None:  # fmt: skip
    """One voice transmission, once the key is let go: transcribed, then answered."""
    on_khz, started = call.khz, call.ended_at or time.perf_counter()
    audio = call.audio if call.audio is not None else np.zeros(0, dtype=np.float32)
    if audio.size < MIC_RATE * MIN_SECONDS:
        emit({"type": "info", "text": "too short: keep the key held while you speak"})
        return
    level = float(abs(audio).max())
    if level < 0.01:
        emit({"type": "info", "text": f"microphone is silent, peak level {level:.3f}: check the input device"})
        return
    if on_khz is not None and call.ended_khz is not None and not _same_khz(call.ended_khz, on_khz):
        emit({"type": "info", "text": CHANGED})  # even when the pilot is back on it by now
        return
    if not _someone_listening(bridge, db, emit):
        return
    raw: SimState = bridge.snapshot() if bridge.connected else {}
    hints = engine._callsign(raw) if engine and raw else describe(raw).get("callsign_spoken", "")
    if engine and raw:
        _, station = current_station(db, raw)
        hints = hearing_hints(engine, hints, station)
    transcript = stt.transcribe(audio, hints=hints)
    if not transcript:
        emit({"type": "info", "text": "nothing heard"})
        return
    _respond(transcript, "voice", None, started, config, bridge, db, book, tts, controller, player, ptt, engine, parser, emit,
             on_khz=on_khz)  # fmt: skip


# What a free-form reply must not say: an instruction, or a permission in any words ("you're good to land",
# "you may depart", "affirmative"). Nothing else checks a reply the model makes up, so this errs on refusing:
# refused, the pilot hears "unable, say again" and a way to ask that the rules engine answers.
INSTRUCTION = re.compile(
    r"\b(cleared|clearance|climb|descend|turn (left|right)|fly heading|heading \w+ \w+ \w+|taxi|cross|line up|take ?off|"
    r"cleared to land|contact|squawk|hold|maintain|approved|proceed|direct|vectors?|reduce speed|"
    r"increase speed|expect|push ?back|start ?up|go around|enter|join|report|"
    r"land|depart|wait|stop|expedite|slow|speed|remain|stay|leave|resume|vacate|follow|orbit|extend|monitor|"
    r"change to|switch to|set|make (a |an )?(left|right|three sixty|360|orbit|short)|number (one|two|three|four|\d)|"
    r"go ahead|permission|authori[sz]ed|granted|affirm(ative)?|you('| a)re (good|ok|okay|fine|free|clear|set|able|all set)|"
    r"you (may|can|should|must|need to|will|are to)|use runway|assigned)\b",
    re.I,
)


def informational(text: str) -> bool:
    """Whether a free-form reply only informs. Anything that reads like a clearance or an instruction is refused."""
    return not INSTRUCTION.search(text)


def _fields(intent: Intent) -> dict:
    """An intent as plain data, without what was not said: what the flight log keeps, to replay the call."""
    return {key: value for key, value in asdict(intent).items() if value is not None and value is not False}


def known_names(engine: Engine) -> list[str]:
    """Identifiers this flight is likely to mention: its airports, its route's waypoints, its procedures."""
    flight, plan = engine.flight, engine.flight.plan
    names: list[str] = []
    if plan:
        left = engine.left_from()
        names += [name for name in (plan.origin or (left.ident if left else ""), plan.destination, plan.alternate) if name]
        names += route_fixes(plan.route)
        names += [name for name, _, _ in engine.route()]
    for procedure in (flight.star_procedure,):
        if procedure:
            names += [fix for fix in procedure.fixes() if fix.isalpha()]
    names += [name for name in (flight.sid, flight.star, flight.direct_to) if name]
    if flight.arrival and flight.arrival.hold:
        names.append(flight.arrival.hold.fix)
    return list(dict.fromkeys(names))


def hearing_hints(engine: Engine, callsign: str, station: AnyStation | None) -> str:
    """Words the speech recogniser should expect: the callsign, who is being called, and the flight's own names.

    Waypoints are five-letter inventions that no recogniser knows; seeing them written makes it far
    more likely to write "BIBAX" than "bee backs"."""
    parts = [callsign]
    if station is not None:
        parts.append(station.callsign)
    plan = engine.flight.plan
    if plan and plan.destination:
        airport = engine.db.airport(plan.destination)
        if airport:
            parts.append(airport.spoken_name)
    names = [name.title() if len(name) > 3 else name for name in known_names(engine) if name.isalpha()][:24]
    if names:
        parts.append("Waypoints: " + ", ".join(names))
    return ". ".join(part for part in parts if part) + "."


def _same_frequency(mhz: str, khz: int | None) -> bool:
    return khz is not None and same_channel(int(round(float(mhz) * 1000)), khz)


def _same_khz(one: int | None, other: int | None) -> bool:
    """Within 5 kHz: a sim may report 118.425 for the 118.420 that was written, or the other way round."""
    return one is not None and other is not None and abs(one - other) <= 5


def _someone_listening(bridge: XPBridge, db: AirportDB, emit: Emit) -> bool:
    """False, with a note, when the tuned frequency has no controller in range."""
    if not bridge.connected:
        return True  # no sim: free-talk mode
    raw = bridge.snapshot()
    khz, station = current_station(db, raw)
    if transmit_radio(raw) in (raw.get("radios_off") or ()):
        emit({"type": "info", "text": f"nobody answers: COM{transmit_radio(raw)} is off or has no power"})
        return False
    tuned = f"{khz / 1000:.3f}" if khz else "no frequency"
    if station is None:
        emit({"type": "info", "text": f"nobody answers: no station in range on {tuned}"})
        return False
    if is_atis(station):
        emit({"type": "info", "text": f"{tuned} is the {station.airport.ident} ATIS: nobody is listening on it"})
        return False
    return True


def _respond(transcript: str, source: str, intent: Intent | None, started: float, config: Config, bridge: XPBridge, db: AirportDB, book: AtisBook, tts: Any, controller: Any, player: Any, ptt: Any,
             engine: Engine | None=None, parser: Any=None, emit: Emit = console, on_khz: int | None = None) -> bool:  # fmt: skip
    """Answer one pilot transmission, whatever way it arrived. `on_khz`: the frequency it was begun on.
    True if a station heard it (whether or not it answered)."""
    if on_khz is not None and bridge.connected and not _same_khz(tuned_khz(bridge.snapshot()), on_khz):
        # Retuned in the middle of the call: the station it was meant for heard half of it, the new one the rest.
        emit({"type": "info", "text": CHANGED})
        return False
    if not bridge.connected and engine is not None and engine.last_raw:
        # The sim was there and is gone (closed after landing, or the link dropped): nobody is on the frequency. Free
        # talk is for a session that never had a sim; here it would answer a flight it knows nothing about.
        emit({"type": "info", "text": "nobody answers: X-Plane is not connected"})
        return False
    if source != "voice" and not _someone_listening(bridge, db, emit):
        return False
    raw: SimState = bridge.snapshot() if bridge.connected else {}
    context = dict(describe(raw))
    if engine is not None and "callsign_spoken" in context:
        # The language model is given the callsign the controllers use: the one given in the app, or the plan's.
        context["callsign"] = engine.filed_callsign(raw) or context["callsign"]
        context["callsign_spoken"] = engine._callsign(raw)
    station_key = "free"
    station: AnyStation | None = None
    issue: Issue | None = None
    if raw:
        _, station = current_station(db, raw)
        if station is None or station.kind == "atis":
            return False  # retuned while transmitting
        weather = observe(db, station.airport, raw) if station.airport else None
        # The controller works from the same observation the ATIS is broadcasting.
        issue = book.current(station.airport, weather, raw.get("zulu_seconds") or 0.0) if weather and station.airport else None
        context["station"] = briefing(
            station, issue.weather if issue else None, issue.letter if issue else None, magnetic_variation(raw)
        )
        station_key = station.key

    heard = time.perf_counter()
    emit({"type": "pilot", "text": transcript, "source": source})
    unread = False
    try:
        with one_call(local=config.llm.provider != "openrouter"):
            answer = _answer(transcript, intent, context, station_key, station, issue, raw, controller, engine, parser, emit)
    except LlmError as error:
        emit({"type": "error", "text": str(error)})
        if station is None or engine is None:
            return True
        # Nobody read the call: the pilot hears so, as from a controller who did not catch it, and nothing is decided.
        answer, unread = f"{engine._callsign(raw)}, say again", True
    thought = time.perf_counter()
    if not answer:
        note = engine.flight.last_note if engine is not None else ""
        emit({"type": "silent", "text": note} if note else {"type": "silent"})
        return True
    label = context["station"]["you_are"] if "station" in context else "ATC"
    event = {"type": "atc", "station": label, "text": answer, "unprompted": False}
    if context.get("fallback"):
        event["fallback"] = True  # the rules engine had no answer: the health report counts these (health.py)
    if engine is not None and engine.flight.last_event:
        event["event"] = engine.flight.last_event
        engine.flight.last_event = ""
    if unread:
        event["unread"] = True
    emit(event)
    if unread and source != "copilot":
        emit({"type": "coach", "text": "The language model did not read that call. The calls to click need no model."})
    if context.get("way_out"):
        emit({"type": "coach", "text": f"The controller has no instruction for that. Here you could say: “{context['way_out']}”"})

    def timings() -> None:  # when the first sound is ready to play
        voiced = time.perf_counter()
        emit({"type": "timings", "listen": heard - started, "think": thought - heard, "voice": voiced - thought,
              "total": voiced - started, "source": source})  # fmt: skip

    khz = tuned_khz(raw) if raw else None

    def tuned_away() -> bool:
        return khz is not None and bridge.connected and not _same_khz(tuned_khz(bridge.snapshot()), khz)

    ticket = transmit(tts, player, answer, station_voice(tts, station), config.radio, timings, go=lambda: not tuned_away())
    # Pressing the key again cuts the controller off, and the rest is not heard on another frequency.
    if ticket is not None:
        player.wait(ticket, should_stop=lambda: ptt.pressed.is_set() or tuned_away())
    return True


def _second_reading(
    transcript: str,
    station_key: str,
    station: AnyStation,
    issue: Issue | None,
    raw: SimState,
    controller: Any,
    engine: Engine,
    emit: Emit,
) -> Reply | None:
    """A call the first reading could not place, read again with the whole conversation and the flight's state
    (resolver.py). The engine still decides the answer: the reading only says what the pilot asked for."""
    history = controller.histories.get(station_key, [])
    try:
        about = resolver.situation(engine, station, issue, raw, history)
    except Exception:  # without the situation there is nothing to read the call against: the free answer takes it
        log.exception("could not describe the situation for the second reading")
        return None
    reading = resolver.read(controller, about, transcript)
    if reading.intent is None:
        if reading.why:
            emit({"type": "coach", "text": f"The controller could not tell what you meant ({reading.why})."})
        return None
    # A second "understood" for the same call: what it was taken to mean, and how sure the reading was. A replay
    # of the journal repeats it the same way (replay.py).
    emit({"type": "understood", "intent": reading.intent.intent, "fields": _fields(reading.intent), "resolved": reading.decision})
    if reading.decision == "confirm":
        asked = engine.confirm_request(reading.intent, station, raw)
        if asked is not None or reading.intent.intent not in resolver.HARMLESS:
            return asked  # a doubtful call that cannot be asked about is not made: the free answer takes it
    return engine.handle(reading.intent, station, issue, raw, magnetic_variation(raw))


def _read(
    transcript: str,
    station_key: str,
    station: AnyStation,
    issue: Issue | None,
    raw: SimState,
    controller: Any,
    engine: Engine,
    parser: SmallParser | None,
) -> tuple[Intent | None, str]:
    """What the pilot meant, and who told: "words" when the words of the call are enough, else "model". None when they are
    not and there is no model."""
    flight, known = engine.flight, known_names(engine)
    try:
        offers = engine.suggestions(station, issue, raw)
    except Exception:  # a help, not a condition
        log.exception("could not list the calls that fit, to read one against")
        offers = []
    waiting = engine.waiting_on(station, raw)
    pending = flight.pending if waiting else None
    said = pending.text if pending is not None else flight.last_said.get(station_key, "")
    question = any(offer.get("answers") for offer in offers)
    names = {"callsign": engine._callsign(raw), "station": station.callsign}
    data = heard.plainly(
        transcript, offers, said, pending.expect if pending is not None else None, known=known, question=question, **names
    )
    if data is None and parser is None:
        kind = heard.likely(transcript, said, waiting, question, **names)
        data = heard.with_values(kind, transcript, said, known, **names) if kind else None
    if data is not None:
        return in_words(_clean(data), transcript), "words"
    if parser is None:
        return None, ""
    if getattr(parser, "small", False):
        return parser.parse(transcript, said, known, on_ground=bool(raw.get("on_ground", True)), offers=offers,
                            question=said if question else "", waiting=waiting, **names), "model"  # fmt: skip
    # The first reading is given the situation too: what the flight is doing, the controller's open question,
    # the last few exchanges. "We'll head back" after a mayday is a return, not a request for vectors.
    history = controller.histories.get(station_key, []) if controller is not None else []
    try:
        about = resolver.brief(resolver.situation(engine, station, issue, raw, history))
    except Exception:  # the context is a help, not a condition: the call is still read without it
        log.exception("could not describe the situation for the first reading")
        about = ""
    intent = parser.parse(transcript, flight.last_said.get(station_key, ""), known, about)
    if intent.intent == "radio_check" and not heard.sounds_like("radio_check", transcript):
        intent = Intent("other")  # what a model says that does not know: "read you five" is no answer to a request
    return intent, "model"


def _answer(
    transcript: str,
    intent: Intent | None,
    context: dict,
    station_key: str,
    station: AnyStation | None,
    issue: Issue | None,
    raw: SimState,
    controller: Any,
    engine: Engine | None,
    parser: SmallParser | None,
    emit: Emit,
) -> str:
    """The controller's words: from the rules engine when it covers the request, else a free-form reply."""
    # A clicked call carries its own intent: it needs no language model at all.
    read_by, builtin = "", getattr(controller, "builtin", False)
    if station and engine and intent is None:
        intent, read_by = _read(transcript, station_key, station, issue, raw, controller, engine, parser)
    if station and engine and intent is not None:
        understood = {"type": "understood", "intent": intent.intent, "fields": _fields(intent)}
        emit({**understood, "by": read_by} if read_by else understood)
        reply = engine.handle(intent, station, issue, raw, magnetic_variation(raw))
        if reply is None and intent.intent == "other" and controller is not None and not builtin:
            reply = _second_reading(transcript, station_key, station, issue, raw, controller, engine, emit)
        engine.flight.last_note = reply.note if reply is not None else ""
        engine.flight.last_event = reply.event if reply is not None else ""
        if reply is not None:
            if controller:
                controller.remember(station_key, transcript, reply.text)
            return reply.text
        context["flight"] = engine.summary()
    if not controller:
        if station and engine:  # nobody read the call: the pilot is told why, and nothing is made of it
            engine.flight.last_note = NO_MODEL
            return ""
        return f"Readback check. {transcript}"  # no flight: the audio chain can still be tried
    if station and engine:
        # The rules engine has no answer. The model may inform or decline; it may not clear or instruct,
        # because nothing it says would be known to the engine or checked against the airport's data.
        # The built-in one is too small for that: it reads calls and says nothing of its own.
        text = "" if builtin else controller.reply(transcript, context, station_key, inform_only=True)
        context["fallback"] = True  # set after the model has read the context: it is for the journal
        # A controller without an instruction to give is a dead end for the pilot: say what would work here.
        calls = what_to_say(engine.suggestions(station, issue, raw))
        if calls:
            context["way_out"] = calls[0]["text"].replace("{destination}", "your destination")
        return text if text and informational(text) else f"{engine._callsign(raw)}, unable, say again your request"
    return controller.reply(transcript, context, station_key)
