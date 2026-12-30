"""Settings: defaults, then config.toml, then what was changed in the app (settings.json).

The API key is not a setting: it is read from the environment or the .env file.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from . import hotkeys
from .outside import read_json

if TYPE_CHECKING:
    from typing import Any

# Where the key, settings, speech models and airport index live. From a source checkout that is the
# project folder; the installed app points PROATC_HOME at its own data folder.
PROJECT_DIR = Path(os.environ["PROATC_HOME"]) if os.environ.get("PROATC_HOME") else Path(__file__).resolve().parents[2]
MODELS_DIR = PROJECT_DIR / "models"

HOLDING = ("never", "sometimes", "always")
COPILOT = ("off", "readbacks", "full")
CHATTER = ("off", "some", "busy")
PROVIDERS = ("openrouter", "builtin", "local")
BUILTIN_MODELS = ("gemma-4-e2b", "nanbeige-4.3-3b", "qwen-3.5-2b")  # what they are: builtin.py


@dataclass
class Sim:
    host: str = "localhost"
    port: int = 8086
    xplane_path: str | None = None  # only needed if the X-Plane folder is not found automatically
    allow_tuning: bool = True  # let a click on a frequency in the app tune the COM radio in the sim
    auto_tune: bool = False  # tune a hand-off frequency without being asked, once it has been read back
    # X-Plane's own ATIS is silent while Pro ATC runs: on the same frequency as Pro ATC's, both would be heard.
    quiet_atis: bool = True


@dataclass
class Ptt:
    key: str = "ctrl_r"  # keyboard key, by its pynput name; "none" for no key (a joystick button, or the window's)
    joystick: str | None = None  # name of the joystick or yoke that carries the push-to-talk button
    joystick_button: int | None = None


@dataclass
class Hotkeys:
    keys: list = field(default_factory=list)  # {"action", "on", "label"} for each, recorded in the app (hotkeys.py)


@dataclass
class Audio:
    # By name: a device's number changes when another is plugged in or out. Without one, the number (written in
    # config.toml by hand), or the system's default.
    input_name: str | None = None
    output_name: str | None = None
    input_device: int | None = None
    output_device: int | None = None


@dataclass
class Stt:
    model: str = "small.en"
    device: str = "auto"  # GPU when available, otherwise CPU
    compute_type: str = "int8"
    beam_size: int = 1


@dataclass
class Llm:
    model: str = "anthropic/claude-haiku-5.5"
    fallback_models: list[str] = field(default_factory=lambda: ["google/gemini-2.5-flash-lite"])
    max_tokens: int = 200
    # "openrouter" (your key, any model); "builtin": a small model the app downloads and runs itself; or "local": a
    # model on this machine or network behind an OpenAI-compatible address, such as Ollama or LM Studio. The last two
    # need no key and cost nothing, and nothing leaves the machine.
    provider: str = "openrouter"
    local_url: str = "http://localhost:11434/v1/chat/completions"
    local_model: str = "llama3.1"
    builtin_model: str = ""  # one of BUILTIN_MODELS, once it is downloaded
    builtin_graphics: bool = False  # run it on the graphics card: faster, with memory the sim may want


@dataclass
class Tts:
    engine: str = "kokoro"  # or "phonon": on trial; it starts speaking sooner (see tts.py)
    voice: str = "am_michael"
    speed: float = 1.15
    atis_voice: str = "af_sarah"
    atis_speed: float = 1.25
    pilot_voice: str = "am_adam"  # reads typed, clicked and copilot calls aloud
    speak_pilot_text: bool = True
    vary_voices: bool = True  # every controller has a voice of their own; off: they all use `voice`
    threads: int = 4  # processor cores making speech may use at once, so that the sim keeps the others; 0: all
    local_accents: bool = True  # in France, Spain, Italy, India, Japan, China...: controllers with the local accent


@dataclass
class Radio:
    enabled: bool = True
    noise: float = 0.012


@dataclass
class Atc:
    # Holding before the approach: "never", "sometimes" (about one arrival in four) or "always".
    # A hold can always be requested by the pilot.
    holding: str = "never"
    # The copilot on the radio: "off", "readbacks" (reads instructions back for you) or "full"
    # (also tunes hand-off frequencies and checks in with the next controller).
    copilot: str = "off"
    copilot_help: str = "readbacks"  # what the copilot does once switched on in the window: what it did last
    traffic: bool = True  # traffic calls and runway sequencing against X-Plane's AI aircraft
    chatter: str = "some"  # other aircraft heard on the frequency: "off", "some" or "busy". Sound only.
    # The COM radio you are not transmitting on is heard too when the aircraft's audio panel has it on:
    # an ATIS on COM2 while you work a controller on COM1.
    second_radio: bool = True
    # A radio with no electrical power, or switched off, hears nothing and is not heard. Switch this off for an
    # aircraft that reports its power wrongly.
    radio_power: bool = True
    # On real weather, use the runways the real airport is using now, where it publishes a digital ATIS (about
    # seventy-five airports in the United States). The airport's code is sent to atis.info, and nothing else.
    real_atis: bool = True
    # Real aircraft around you, from adsb.lol: on a live map, and seen by the controllers, who fit you in among
    # them. Off unless you switch it on: the sim's position, rounded to about six miles, is sent to adsb.lol every
    # 15 to 60 seconds. Nothing else is sent.
    real_traffic: bool = False
    real_traffic_radius_nm: int = 40  # how far around the aircraft real traffic is asked for (5 to 250)
    # A feed saved with `proatc traffic record`: played in a loop instead of asking the service. For trying real
    # traffic without the network, at any time of day.
    real_traffic_file: str = ""
    # CPDLC: the same controllers by text, on the aircraft's own screens. Answered on this computer only.
    datalink: bool = False


@dataclass
class Remote:
    """The app's screen in a browser on another device on your network (a phone or a tablet)."""

    enabled: bool = False
    port: int = 8787


@dataclass
class Config:
    sim: Sim = field(default_factory=Sim)
    ptt: Ptt = field(default_factory=Ptt)
    hotkeys: Hotkeys = field(default_factory=Hotkeys)
    audio: Audio = field(default_factory=Audio)
    stt: Stt = field(default_factory=Stt)
    llm: Llm = field(default_factory=Llm)
    tts: Tts = field(default_factory=Tts)
    radio: Radio = field(default_factory=Radio)
    atc: Atc = field(default_factory=Atc)
    remote: Remote = field(default_factory=Remote)


# What the app's settings screen may change, and what each value must look like.
EDITABLE: dict[str, dict[str, Any]] = {
    "audio": {
        "input_name": (str, type(None)),
        "output_name": (str, type(None)),
        "input_device": (int, type(None)),
        "output_device": (int, type(None)),
    },  # fmt: skip
    "ptt": {"key": str, "joystick": (str, type(None)), "joystick_button": (int, type(None))},
    "hotkeys": {"keys": list},
    "tts": {
        "engine": ("kokoro", "phonon"),
        "voice": str,
        "atis_voice": str,
        "pilot_voice": str,
        "speed": (int, float),
        "speak_pilot_text": bool,
        "vary_voices": bool,
        "local_accents": bool,
        "threads": int,
    },  # fmt: skip
    "llm": {
        "model": str,
        "provider": PROVIDERS,
        "local_url": str,
        "local_model": str,
        "builtin_model": BUILTIN_MODELS,
        "builtin_graphics": bool,
    },  # fmt: skip
    "radio": {"enabled": bool},
    "atc": {
        "holding": HOLDING,
        "copilot": COPILOT,
        "copilot_help": COPILOT[1:],
        "traffic": bool,
        "chatter": CHATTER,
        "second_radio": bool,
        "radio_power": bool,
        "real_atis": bool,
        "real_traffic": bool,
        "datalink": bool,
    },  # fmt: skip
    "sim": {"allow_tuning": bool, "auto_tune": bool, "quiet_atis": bool, "xplane_path": (str, type(None))},
    "remote": {"enabled": bool},
}


def _apply(target: Any, values: dict) -> None:
    known = {f.name for f in fields(target)}
    for key, value in values.items():
        if key not in known:
            raise ValueError(f"Unknown setting '{key}' in config.toml")
        current = getattr(target, key)
        if is_dataclass(current):
            _apply(current, value)
        else:
            setattr(target, key, value)


def validate(changes: dict) -> dict:
    """Check changes coming from the app. Returns them cleaned; raises ValueError on anything not allowed."""
    cleaned: dict = {}
    for section, values in changes.items():
        if section not in EDITABLE or not isinstance(values, dict):
            raise ValueError(f"'{section}' cannot be changed from the app.")
        for key, value in values.items():
            rule = EDITABLE[section].get(key)
            if rule is None:
                raise ValueError(f"'{section}.{key}' cannot be changed from the app.")
            if isinstance(rule, tuple) and all(isinstance(option, str) for option in rule):
                ok = value in rule
            else:
                numeric = rule in (int, (int, float), (int, type(None)))
                ok = isinstance(value, rule) and not (isinstance(value, bool) and numeric)
            if ok and isinstance(value, str) and not value.strip():
                ok = False
            if ok and (section, key) == ("tts", "speed"):
                ok = 0.7 <= value <= 1.6
            if ok and (section, key) == ("tts", "threads"):
                ok = 0 <= value <= 64
            if ok and (section, key) == ("llm", "local_url"):
                ok = value.startswith(("http://", "https://"))
            if ok and (section, key) == ("ptt", "key"):
                ok = push_to_talk_key(value)
            if ok and (section, key) == ("hotkeys", "keys"):
                ok = hotkeys.valid(value)
            if not ok:
                raise ValueError(f"'{value}' is not a valid value for {section}.{key}.")
            cleaned.setdefault(section, {})[key] = value
    return cleaned


def still_valid(remembered: dict) -> dict:
    """The remembered changes this version knows and allows. One it does not, from another version or written by
    hand, is left out by itself: it used to take every other one with it."""
    kept: dict = {}
    for section, values in remembered.items() if isinstance(remembered, dict) else ():
        for key, value in values.items() if isinstance(values, dict) else ():
            if (section, key) == ("hotkeys", "keys"):
                value = hotkeys.readable(value)  # one of them that is not known does not take the others with it
            try:
                kept.setdefault(section, {}).update(validate({section: {key: value}})[section])
            except (ValueError, TypeError):
                continue
    return {section: values for section, values in kept.items() if values}


NO_KEY = "none"  # push-to-talk with no keyboard key


def push_to_talk_key(name: str) -> bool:
    """Whether a push-to-talk key name is one the keyboard listener knows: one character, or a key's name such
    as ctrl_r or f13. A name it does not know would stop the engine from starting, every time."""
    if name == NO_KEY:
        return True
    if len(name) == 1:
        return name.isprintable()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,15}", name):
        return False
    try:
        from pynput import keyboard
    except Exception:
        return True  # no keyboard listener here to ask: the name has the right form
    return hasattr(keyboard.Key, name)


def private(path: Path) -> None:
    """Make a file (or a folder, and so all in it) readable by this user only. Windows keeps a user's AppData to
    that user already; elsewhere a new file is often readable by every user of the machine."""
    if os.name != "nt":
        try:
            path.chmod(0o700 if path.is_dir() else 0o600)
        except OSError:
            pass  # a file system without permissions: nothing more can be done


def private_folder(folder: Path) -> Path:
    """A folder for what is about this user's flights (journals, logs, reports), made if missing and readable by
    this user only, with the logs folder it is in."""
    folder.mkdir(parents=True, exist_ok=True)
    for path in (folder, folder.parent) if folder.parent.name == "logs" else (folder,):
        private(path)
    return folder


TOKEN_LIKE = 16  # a part of an address's path this long may be a token (".../v1/chat/completions" has none)


def safe_url(url: str) -> str:
    """An address as logs and reports show it: the scheme, host and port only. A user name, password, query or
    path could carry a token."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return urlunsplit((parts.scheme, f"{host}:{parts.port}" if parts.port else host, "", "", ""))
    except ValueError:
        return "(not shown)"


def url_secrets(url: str) -> set[str]:
    """What in an address could let someone in: a user name, a password, query values, a token-like part of the
    path, and then the whole address too."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return {url} if url else set()
    found = {value for value in (parts.username, parts.password) if value}
    found |= {value for pair in parts.query.split("&") for value in pair.split("=")[1:] if len(value) >= 4}
    found |= {piece for piece in parts.path.split("/") if len(piece) >= TOKEN_LIKE}
    if found:
        found.add(url)
    return found


# settings.json is read, changed and written back from several threads (the app's commands, pairing, "Forget
# all"): one at a time, or a save that read the file before another wrote it puts back what that one removed.
SETTINGS_LOCK = threading.RLock()


def settings_path() -> Path:
    return PROJECT_DIR / "settings.json"


def write_whole(path: Path, text: str) -> None:
    """Write a file so that it is either the old one or the new one, whole, whenever the app is closed or killed:
    the text goes to a file beside it, which then takes its place."""
    new = path.with_name(path.name + ".new")
    with open(new, "w", encoding="utf-8") as file:
        private(new)  # before anything is in it
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    for left in range(BUSY_TRIES - 1, -1, -1):
        try:
            os.replace(new, path)
            return
        except PermissionError:  # Windows: another program (a virus scanner, a backup) has the file open
            if not left:
                raise
            time.sleep(BUSY_WAIT_S)


BUSY_TRIES, BUSY_WAIT_S = 10, 0.05
# A copy of settings.json is kept beside it, for when the file itself is damaged. The devices paired with this
# computer are not taken from a copy: one forgotten since must not be let in again.
NOT_FROM_COPY = ("remote_devices", "remote_code")


def settings_copy_path() -> Path:
    return settings_path().with_name("settings.copy.json")


def _parsed(path: Path) -> dict:
    """The settings in a file. Raises FileNotFoundError, another OSError when it cannot be read, ValueError when
    what is in it is not settings."""
    found: Any = None
    for left in range(BUSY_TRIES - 1, -1, -1):
        try:
            found = read_json(path.read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            raise
        except OSError:  # held by another program for a moment
            if not left:
                raise
            time.sleep(BUSY_WAIT_S)
    if not isinstance(found, dict):
        raise ValueError("not settings")
    return found


def _stored_settings() -> dict:
    """The settings as they are on disk; from the copy when the file is damaged. Raises OSError when there is a
    file that cannot be read: what is in it must not be taken for nothing, and then be written over."""
    try:
        return _parsed(settings_path())
    except FileNotFoundError:
        return {}
    except ValueError:
        pass
    try:
        return {key: value for key, value in _parsed(settings_copy_path()).items() if key not in NOT_FROM_COPY}
    except (OSError, ValueError):
        return {}


def load_settings() -> dict:
    """What the app remembers between runs (not secrets): setting changes and the SimBrief username."""
    with SETTINGS_LOCK:
        try:
            settings = _stored_settings()
        except OSError:
            settings = {}
    # SIMBRIEF_USER in .env is the default until another account is used in the app.
    if not settings.get("simbrief_user") and env_value("SIMBRIEF_USER"):
        settings["simbrief_user"] = env_value("SIMBRIEF_USER")
    return settings


def save_settings(changes: dict) -> None:
    """Change what the app remembers; everything else in it stays. Raises OSError, with the file as it was, when
    it cannot be read or written."""
    with SETTINGS_LOCK:
        path, copy = settings_path(), settings_copy_path()  # both now: the copy goes beside the file it is a copy of
        text = json.dumps({**_stored_settings(), **changes}, indent=2)
        write_whole(path, text)
        try:
            write_whole(copy, text)
        except OSError:
            pass  # the settings themselves are saved


# Settings a released version of the app does not know yet. A version that finds one key it does not know among
# the remembered changes ignores all of them, and this data folder may be shared with an installed, older app
# while a newer one is tried from source: these are remembered apart, where the older one does not look.
NEWER: dict[str, tuple[str, ...]] = {"atc": ("real_traffic", "datalink", "copilot_help"), "hotkeys": ("keys",)}


def save_overrides(changes: dict) -> None:
    """Remember setting changes made in the app, on top of earlier ones."""
    with SETTINGS_LOCK:
        settings = _stored_settings()
        stored, newer = settings.get("config", {}), settings.get("config_newer", {})
        for section, values in changes.items():
            for key, value in values.items():
                kept = newer if key in NEWER.get(section, ()) else stored
                kept.setdefault(section, {})[key] = value
        save_settings({"config": stored, "config_newer": newer} if newer else {"config": stored})


def load_config(path: Path | None = None) -> Config:
    config = Config()
    path = path or PROJECT_DIR / "config.toml"
    if path.exists():
        _apply(config, tomllib.loads(path.read_text(encoding="utf-8")))
    settings = load_settings()
    for remembered in ("config", "config_newer"):
        _apply(config, still_valid(settings.get(remembered, {})))
    # For trying real-world traffic from source on the data folder of an installed app, without writing a key
    # into its config.toml that the installed app would not know: a saved feed to play, and the switch itself.
    if os.environ.get("PROATC_REAL_TRAFFIC_FILE"):
        config.atc.real_traffic_file = os.environ["PROATC_REAL_TRAFFIC_FILE"]
    if os.environ.get("PROATC_REAL_TRAFFIC") in ("0", "1"):
        config.atc.real_traffic = os.environ["PROATC_REAL_TRAFFIC"] == "1"
    return config


def editable_values(config: Config) -> dict:
    """The current value of everything the settings screen shows."""
    return {section: {key: getattr(getattr(config, section), key) for key in keys} for section, keys in EDITABLE.items()}


def env_value(name: str) -> str | None:
    """A setting from the environment or the .env file. Values are never logged."""
    value = os.environ.get(name)
    if value and value.strip():
        return value.strip()
    for line in _env_text(PROJECT_DIR / ".env").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == name and value.strip():
            return value.strip().strip('"').strip("'")
    return None


def _env_text(path: Path) -> str:
    """What is in the .env file: nothing without one. Bytes that are no text are passed over, and the lines around them
    kept. Raises OSError when it cannot be read, tried for as long as the settings are."""
    for left in range(BUSY_TRIES - 1, -1, -1):
        try:
            return path.read_text(encoding="utf-8-sig", errors="replace")
        except FileNotFoundError:
            break
        except OSError:  # held by another program for a moment
            if not left:
                raise
            time.sleep(BUSY_WAIT_S)
    return ""


def openrouter_key() -> str | None:
    return env_value("OPENROUTER_API_KEY")
