"""What must never leave the computer, and what another device on the network may do to it.

Three kinds of test, none about one leak or one command:

- Everything a phone is sent, may ask and may set is on a list here, with a word on why. A new one is on none, and a test
  says so: decide.
- Secrets that belong to nobody (`CANARIES`) are put wherever a setting can come from, everything that can go wrong is made
  to, and they are looked for in every place something is written, shown or sent.
- Everything that can be done from the network has a limit: in number, in time and in size.
"""

from __future__ import annotations

import builtins
import contextlib
import dataclasses
import io
import itertools
import json
import os
import queue
import random
import re
import socket
import threading
import time
import zipfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from websockets.exceptions import ConnectionClosed, InvalidHandshake
from websockets.sync.client import connect

from proatc import certificate, flightlog, flightreview, report, server, soundcheck
from proatc import config as config_module
from proatc import phraseology as say
from proatc.config import EDITABLE, Config
from proatc.flightlog import FlightLog, known_secrets  # the real one: conftest.py puts another in its place

from . import contract
from .hostile import SECRET
from .test_ifr import world  # noqa: F401  (a fixture)
from .test_radio_loop import FakeTts
from .whole_app import COMMANDS, PATIENCE_S, WholeApp, no_network, send, soon

# ---- what a phone may see and do ------------------------------------------------------------

# The state of the window, part by part. A phone is sent the first ones, and never the second.
STATE_FOR_PHONES = {"type", "ready", "status", "aircraft", "radio", "airport", "flight", "plan", "callsign_set", "suggestions",
                    "airspace", "centre", "map", "traffic", "datalink", "navdata", "cost"}  # fmt: skip
STATE_OF_THE_COMPUTER = {
    "simbrief_user": "an account name",
    "settings": "a local model's address may hold a password; the names of the user's devices",
    "hotkeys": "the computer's own keys",
    "computer": "what was checked about this computer",
    "remote": "the pairing code",
    "sound_check": "asks the person at the computer",
    "builtin": "files of the computer",
    "model_test": "the computer's own model",
    "status.ptt_key": "a phone cannot key the computer's microphone",
}
STATUS_FOR_PHONES = {"sim", "has_key", "model", "provider", "stt_device", "copilot", "copilot_help", "xplane", "can_tune"}

MESSAGES_FOR_PHONES = {"state", "atc", "atis", "briefing", "calling", "capture", "chart", "chart_page", "charts", "chatter", "coach",
                       "debrief", "error", "hotkey_actions", "info", "key_checked", "loading", "map_lines", "map_route", "map_tile",
                       "phrase", "pilot", "plan_files", "silent", "sound_check", "status", "timings", "tx", "understood"}  # fmt: skip
MESSAGES_OF_THE_COMPUTER = {"log_saved", "report_saved", "flight_review", "flight_shared", "xplane_folder", "hotkeys"}

# What a paired phone may ask, and the most of it that gets through in a minute.
PAID = server.REMOTE_PAID_PER_MINUTE  # may cost the user's credit
WORK = server.REMOTE_BUSY_PER_MINUTE  # a download, a chart, a file written
MAP = server.REMOTE_MAP_PER_MINUTE  # more than a hand that never rests asks for (TrafficMap.tsx)
PHONES_MAY = {
    "say": PAID, "click": PAID, "phrase": PAID, "explain": PAID, "what_next": PAID, "debrief": PAID,
    "tune": WORK, "chart": WORK, "simbrief": WORK, "plan": WORK, "callsign": WORK, "settings": WORK, "charts": WORK, "chart_page": WORK,
    "plan_files": WORK, "plan_file": WORK, "rules": WORK, "clear_plan": WORK, "new_flight": WORK, "briefing": WORK, "map_tiles": MAP, "map_lines": MAP, "map_route": MAP,
}  # fmt: skip
ONLY_THE_COMPUTER = {"ptt", "set_key", "xplane_folder", "capture_ptt", "record_hotkey", "cancel_hotkey", "remove_hotkey",
                     "hotkey_actions", "typing", "clear_joystick", "save_log", "reset_cost", "review_flight", "share_flight",
                     "lead_aircraft", "choose_plan_file", "sound_check", "builtin", "sound_check_answer", "report", "pair_device",
                     "forget_devices"}  # fmt: skip
SETTINGS_FOR_PHONES = {"atc", "tts", "radio"}  # how the flight sounds and goes
SETTINGS_OF_THE_COMPUTER = {"audio", "ptt", "hotkeys", "llm", "sim", "remote"}  # its devices, keys, files, accounts and doors

DECIDE = "decide whether a phone on the network may have it, and put it in one of the two lists at the top of this file"


def commands_of_the_server() -> set[str]:
    """The commands the server knows, as its own source names them."""
    source = re.sub(r"\s+", " ", Path(server.__file__).read_text(encoding="utf-8"))
    body = source[source.index("def _command(") : source.index("# ---- the view for other devices")]
    named = re.findall(r"name (?:==|in) (\"\w+\"|\([^)]*\))", body)
    return {name for names in named for name in re.findall(r'"(\w+)"', names)} | server.CHART_COMMANDS


@pytest.fixture(autouse=True)
def nothing_of_this_computer(monkeypatch):
    for name in ("OPENROUTER_API_KEY", "SIMBRIEF_USER", "ADSBLOL_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def app(tmp_path, monkeypatch, world):  # noqa: F811
    made = WholeApp(tmp_path, monkeypatch, world)
    yield made
    made.close()


def told(connection, until, seconds: float = PATIENCE_S) -> list[dict]:
    """What comes on a connection, up to the message `until` is true of."""
    got, end = [], time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            got.append(json.loads(connection.recv(timeout=0.5)))
        except TimeoutError:
            continue
        except ConnectionClosed:
            break
        if until(got[-1]):
            return got
    raise AssertionError(f"it never came; there was {[message.get('type') for message in got]}")


def test_everything_there_is_is_on_one_list_and_only_one():
    messages, commands = contract.PROTOCOL["messages"], commands_of_the_server()
    state = {name.rstrip("?") for name in messages["state"]["fields"]}
    status = {name.rstrip("?") for name in messages["state"]["fields"]["status"]["fields"]}
    for what, there_is, shared, private in (
        ("part of the state", state, STATE_FOR_PHONES, {name for name in STATE_OF_THE_COMPUTER if "." not in name}),
        ("part of the status", status, STATUS_FOR_PHONES, {"ptt_key"}),
        ("message", set(messages), MESSAGES_FOR_PHONES, MESSAGES_OF_THE_COMPUTER),
        ("command", commands, set(PHONES_MAY), ONLY_THE_COMPUTER),
        ("section of the settings", set(EDITABLE), SETTINGS_FOR_PHONES, SETTINGS_OF_THE_COMPUTER),
    ):
        assert not there_is - shared - private, f"a new {what}: {there_is - shared - private}. {DECIDE}"
        assert not shared & private and not (shared | private) - there_is, f"no such {what}: {(shared | private) - there_is}"
    assert commands == set(COMMANDS), "tests/whole_app.py needs an example of each command"
    assert server.REMOTE_COMMANDS == set(PHONES_MAY), DECIDE


def test_a_phone_is_sent_the_parts_of_the_state_that_are_for_phones(app):
    state = server.build_state(app.session, app.session.db)
    state["remote"] = app.app.remote_info()
    new = set(state) - STATE_FOR_PHONES - set(STATE_OF_THE_COMPUTER)
    assert not new, f"the window is sent {new}: {DECIDE}"
    sent = server.for_remote(state)
    assert set(sent) == STATE_FOR_PHONES & set(state), "a phone is sent what is the computer's own"
    assert set(sent["status"]) == STATUS_FOR_PHONES & set(state["status"]), "a phone is sent what is the computer's own"


def test_the_window_is_told_what_a_phone_goes_without():
    """The copilot's button read the settings, which a phone is not sent, and its page went blank. What may be missing is
    optional in protocol.ts: then the window does not compile where it takes it for granted."""
    fields = contract.PROTOCOL["messages"]["state"]["fields"]
    always = {name for name in server.PRIVATE_STATE if name in fields}
    always |= {name for name in fields["status"]["fields"] if not name.endswith("?") and name not in STATUS_FOR_PHONES}
    assert not always, f"not sent to a phone, and protocol.ts has it as always there: {always}"


def test_a_phone_is_told_what_is_for_phones_whether_it_was_there_or_comes_later(app):
    rng, token = random.Random(5), app.pair()

    def tell(when: str) -> None:
        app.app.emit({"type": "info", "text": f"begin {when}"})
        for kind, shape in contract.PROTOCOL["messages"].items():
            if kind != "state":
                app.app.emit({**contract.example(shape, rng), "type": kind})  # some kinds share a shape
        app.app.emit({"type": "info", "text": f"end {when}"})

    def kinds(messages: list[dict], when: str) -> set[str]:
        first = next(n for n, message in enumerate(messages) if message.get("text") == f"begin {when}")
        return {message["type"] for message in messages[first:]}

    tell("before")
    with app.device(token) as phone:
        before = kinds(told(phone, lambda message: message.get("text") == "end before"), "before")
        tell("now")
        now = kinds(told(phone, lambda message: message.get("text") == "end now"), "now")
    for sent in (before, now):
        assert not sent & MESSAGES_OF_THE_COMPUTER, f"a phone was told {sent & MESSAGES_OF_THE_COMPUTER}"
    assert now | {"state"} >= MESSAGES_FOR_PHONES, f"a phone was not told {MESSAGES_FOR_PHONES - now}, which it shows"


class Phone:
    """A connection of a paired phone, as the server's own methods take it."""

    remote_address = ("10.0.0.9", 1)

    def __init__(self, app: WholeApp, device: str = "a device"):
        self.sent: list[dict] = []
        app.app._device_of[self], app.app._expires[self] = device, time.time() + 1000

    def send(self, text: str) -> None:
        self.sent.append(json.loads(text))


def test_a_phone_can_ask_what_is_on_its_list_and_nothing_else(app, monkeypatch):
    no_network(monkeypatch, lambda request: httpx.Response(404))
    phone, may, before = Phone(app), set(), dataclasses.asdict(app.session.config)
    config_module.save_settings({"remote_devices": [{"hash": "a device", "paired": time.time()}]})
    for name in COMMANDS:
        if name != "settings":  # the next test
            try:
                app.app._command({"cmd": name, **COMMANDS[name]}, True, phone)
                may.add(name)
            except Exception as error:
                if "in the app on the computer" not in str(error):
                    may.add(name)
    assert may | {"settings"} == set(PHONES_MAY), DECIDE
    assert not app.session.ptt.pressed.is_set(), "a phone keyed the computer's microphone"
    assert dataclasses.asdict(app.session.config) == before, "a phone changed the computer's settings"
    assert server.paired_devices() and not app.app.pairing_open(), "a phone let another in, or shut it out"


def other_value(value, rule):
    """Another value the settings screen could send."""
    if isinstance(rule, tuple) and all(isinstance(each, str) for each in rule):
        return next(each for each in rule if each != value)
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value + (0.05 if isinstance(value, float) else 1)
    if isinstance(value, list):
        return [{"action": "what_next", "on": "key f9", "label": "F9"}]
    return (
        "f9"
        if value == "ctrl_r"
        else "http://10.0.0.1/v1"
        if str(value).startswith("http")
        else "changed"
        if rule is str
        else None
    )


def test_a_phone_changes_only_the_settings_that_are_for_phones(app):
    config = app.session.config
    phone = Phone(app)
    wanted = {section: {key: other_value(getattr(getattr(config, section), key), rule) for key, rule in keys.items()
                        if other_value(getattr(getattr(config, section), key), rule) is not None}
              for section, keys in EDITABLE.items()}  # fmt: skip
    wanted["atc"].pop("real_traffic"), wanted["tts"].pop("engine")  # these start things
    for changes in (wanted, *({section: values} for section, values in wanted.items())):
        before = dataclasses.asdict(config)
        try:
            app.app._command({"cmd": "settings", "changes": changes}, True, phone)
        except ValueError:
            pass
        after = dataclasses.asdict(config)
        changed = {section for section in after if after[section] != before[section]}
        assert not changed - SETTINGS_FOR_PHONES, f"a phone changed the computer's {changed - SETTINGS_FOR_PHONES}"
    assert dataclasses.asdict(config)["atc"]["copilot"] != Config().atc.copilot  # and those it may change, it did


# ---- secrets, wherever they were put and whatever goes wrong ---------------------------------


@pytest.mark.parametrize("text", ["key sk-or-v1-0011223344 refused", "Bearer abcdefgh12", "http://me:secret@10.0.0.9:1234/v1"])
def test_a_secret_in_a_message_is_seen_by_the_watch_over_every_test(text):
    assert SECRET.search(repr({"type": "error", "text": text}))
    assert not SECRET.search(repr({"type": "info", "text": "see https://openrouter.ai/keys, or COM1: 118.300 @ 12:30"}))


CANARIES = {
    "the OpenRouter key": "sk-or-v1-canary-of-the-key-0011223344",
    "the SimBrief name": "canarypilot77",
    "the name in the local model's address": "canaryuser",
    "the password in the local model's address": "canary-password",
    "the token in the local model's address": "canarytoken0123456789",
    "the home folder": "CanaryHome",
}
ADDRESS = "http://canaryuser:canary-password@10.1.2.3:11434/v1/canarytoken0123456789/chat/completions?key=canary-password"


def found(text: str, but: tuple[str, ...] = ()) -> list[str]:
    return [what for what, value in CANARIES.items() if what not in but and value.lower() in text.lower()]


def trouble(kind: str):
    """What the network answers, with the address and what was asked in it, as errors have."""

    def answer(request: httpx.Request):
        said = f"{request.method} {request.url} {request.content[:4000]!r}"
        if kind == "refused":
            raise httpx.ConnectError(f"[Errno 111] refused: {said}")
        if kind == "no answer":
            raise httpx.ReadTimeout(f"timed out: {said}")
        if kind == "cut off":
            raise httpx.RemoteProtocolError(f"peer closed: {said}")
        if kind == "not allowed":
            return httpx.Response(401, json={"error": {"message": "User not found.", "code": 401}}, request=request)
        if kind == "broken":
            return httpx.Response(500, text="<html>oops", request=request)
        return httpx.Response(200, text="{not json", request=request)

    return answer


class Jobs(queue.Queue):
    """The session's jobs, until there is one that says stop."""

    def get(self, *args, **more):
        job = super().get(*args, **more)
        if job is None:
            raise KeyboardInterrupt
        return job


@pytest.mark.parametrize("provider", ["openrouter", "local"])
def test_no_secret_is_shown_sent_written_or_printed_whatever_goes_wrong(tmp_path, monkeypatch, world, capsys, provider):  # noqa: F811
    home = tmp_path / "CanaryHome"
    folder = home / "data"
    folder.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(flightlog, "known_secrets", known_secrets)
    (folder / ".env").write_text(f"OPENROUTER_API_KEY={CANARIES['the OpenRouter key']}\n", encoding="utf-8")
    (folder / "settings.json").write_text(
        json.dumps({"simbrief_user": CANARIES["the SimBrief name"], "config": {}}), encoding="utf-8"
    )
    config = Config()
    config.llm.provider, config.llm.local_url = provider, ADDRESS
    whole = WholeApp(folder, monkeypatch, world, config)
    session = whole.session
    session.tts = FakeTts()
    session.tts.engine_name, session.tts.voices = "kokoro", list
    session.jobs = Jobs()
    monkeypatch.setattr("proatc.llm.time.sleep", lambda _: None)
    no_network(monkeypatch, trouble("refused"))
    session._start_journal()
    session.set_key(CANARIES["the OpenRouter key"])

    def run() -> None:
        with contextlib.suppress(KeyboardInterrupt):  # how `Jobs` ends it
            session.run_forever()

    radio = threading.Thread(target=run, daemon=True)
    radio.start()
    token = whole.pair()
    seen: dict[str, str] = {}
    asked, done, carried_out = [0], [], whole.app._try
    monkeypatch.setattr(whole.app, "_try", lambda *command: (carried_out(*command), done.append(1)))

    def ask(connection, name: str, **more) -> None:
        asked[0] += 1
        send(connection, name, **more)

    try:
        with whole.device(token) as phone, whole.window() as window:
            for kind in ("refused", "no answer", "cut off", "not allowed", "broken", "not json"):
                no_network(monkeypatch, trouble(kind))
                whole.app._paid.clear(), whole.app._busy.clear(), whole.app._paid_all.clear()
                for name in ("simbrief", "charts", "chart_page", "say", "phrase", "explain", "debrief", "settings", "plan"):
                    more = {"user": CANARIES["the SimBrief name"]} if name == "simbrief" else {}
                    ask(phone, name, **more)
                ask(window, "set_key", key=CANARIES["the OpenRouter key"])
                ask(window, "simbrief", user=CANARIES["the SimBrief name"])
                # The disk too: an error of the system's names the file.
                with monkeypatch.context() as broken:

                    def refuse(path, text):
                        raise PermissionError(13, "Permission denied", str(path))

                    broken.setattr(server, "save_settings", lambda changes: refuse(folder / "settings.json", ""))
                    broken.setattr(server, "write_whole", refuse)
                    ask(phone, "callsign", callsign=f"WLD{random.Random(kind).randrange(100, 999)}")
                    assert soon(lambda: len(done) == asked[0] and session.jobs.empty())
                    time.sleep(0.1)
            session.bridge.connected = False
            session.save_log()
            session.write_report(False)
            session.write_report(True)
            whole.app.emit({"type": "info", "text": "the end"})
            seen["sent to a phone"] = json.dumps(told(phone, lambda message: message.get("text") == "the end"))
            shown = told(window, lambda message: message.get("text") == "the end")
        session.share_flight()
    finally:
        session.jobs.put(None)
        radio.join(PATIENCE_S)
        whole.close()
    paths_are_fine = ("the home folder",)
    seen["shown in the window"] = json.dumps(shown)
    for file in (folder / "logs").rglob("*"):
        if file.is_file() and file.suffix != ".zip":
            shared = "shared" in file.parts
            seen[f"written to {file.relative_to(folder)}" + ("" if shared else " (kept here)")] = file.read_text(encoding="utf-8")
    for number, file in enumerate((folder / "logs" / "reports").glob("*.zip")):
        with zipfile.ZipFile(file) as archive:
            seen[f"in the problem report ({number})"] = "\n".join(archive.read(name).decode() for name in archive.namelist())
    printed = capsys.readouterr()
    seen["printed"] = printed.out + printed.err
    assert any("problem report" in where for where in seen) and any("written to" in where for where in seen)
    leaks = [f"{what} is {where}" for where, text in seen.items()
             for what in found(text, paths_are_fine if where.endswith(("window", "here)", "printed")) else ())]  # fmt: skip
    assert not leaks, "\n".join(leaks)


@pytest.mark.parametrize("seed", range(6))
def test_what_is_recorded_never_holds_a_secret_wherever_in_it_the_secret_is(tmp_path, monkeypatch, seed):
    rng, planted = random.Random(seed), {what: CANARIES[what] for what in ("the OpenRouter key", "the SimBrief name")}
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(flightlog, "known_secrets", known_secrets)
    (tmp_path / ".env").write_text(
        f"OPENROUTER_API_KEY='{planted['the OpenRouter key']}'\nSIMBRIEF_USER={planted['the SimBrief name']}\n"
    )

    def anything(depth: int = 0):
        secret = rng.choice(list(planted.values()))
        secret = rng.choice((secret, secret.upper()))
        text = rng.choice((secret, f"could not open https://x.example/?user={secret}&json=1", f"a{secret}b", "nothing"))
        if depth > 3 or rng.random() < 0.4:
            return rng.choice((text, text, 1.5, None, OSError(text), Path(text.replace("?", ""))))
        if rng.random() < 0.5:
            return [anything(depth + 1) for _ in range(3)]
        return {rng.choice((text, "key", "error")): anything(depth + 1) for _ in range(3)}

    log = FlightLog()
    log.keep_journal(tmp_path / "journal")
    for kind in ("pilot", "atc", "info", "error", "coach", "understood"):
        text = str(anything(4))
        log.record(
            {"type": kind, "text": text, "station": text, "intent": text, "more": anything()}, {"tuned": text, "all": anything()}
        )
        log.note("trace", {"all": anything()}, plan=anything())
    log.save(tmp_path / "logs", {"plan": anything(), "debrief_text": str(anything(4))})
    for file in [*(tmp_path / "journal").iterdir(), *(tmp_path / "logs").iterdir()]:
        text = file.read_text(encoding="utf-8")
        assert "INSTRUCTOR" in text or "coach" in text
        assert not found(text), f"{found(text)} in {file.name}, which is attached to public reports"


@pytest.mark.parametrize("hide", [True, False])
@pytest.mark.parametrize("where", ["settings", "config", "both"])
def test_a_problem_report_holds_no_secret_that_is_in_the_settings_or_the_journal(tmp_path, monkeypatch, where, hide):
    """The journal of an older version, or an error that quoted an address: a report is attached to a public issue."""
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(flightlog, "known_secrets", known_secrets)
    monkeypatch.setattr(report, "known_secrets", known_secrets, raising=False)
    secrets = {what: value for what, value in CANARIES.items() if what != "the home folder"}
    (tmp_path / ".env").write_text(f"OPENROUTER_API_KEY={secrets['the OpenRouter key']}\n", encoding="utf-8")
    config = Config()
    kept: dict = {"simbrief_user": secrets["the SimBrief name"], "config": {}}
    if where != "settings":
        config.llm.local_url = ADDRESS
    if where != "config":
        kept["config"] = {"llm": {"local_url": ADDRESS}}
    (tmp_path / "settings.json").write_text(json.dumps(kept), encoding="utf-8")
    entries: list[dict] = [{"t": 1.0, "type": "session"}]
    for n, (what, secret) in enumerate(secrets.items()):
        entries.append(
            {
                "t": 2.0 + n,
                "type": "error",
                "text": f"401 for {what}: {secret}",
                "context": {"asked": [ADDRESS, {secret: secret}]},
            }
        )
    now = datetime(2026, 5, 4, 12, 0, 0)
    journal(tmp_path / "logs" / "journal", now - timedelta(hours=1), entries)
    with zipfile.ZipFile(report.write(tmp_path, config, hide, [f"at {ADDRESS}"], now)) as archive:
        inside = {name: archive.read(name).decode() for name in archive.namelist()}
    assert any("401 for" in text for text in inside.values())
    leaks = [f"{what} is in {name}" for name, text in inside.items() for what in found(text)]
    assert not leaks, "\n".join(leaks)


# ---- files for the owner only -------------------------------------------------------------------

# What is written and holds nothing of the user's: everybody on the machine may read it.
FOR_EVERYBODY = ("budget", "datalink.pem", "authority.cer", "datalink.crl")  # certificates are for showing; their key is not


def test_every_file_with_something_of_the_users_is_the_owners_only_before_anything_is_in_it(tmp_path, monkeypatch, world):  # noqa: F811
    """On every system: what is looked at is that the file was handed to `config.private`, and what was in it then."""
    kept: dict[int, int] = {}  # the file (its number on the disk) -> its size as it was made the owner's only
    real = config_module.private

    def noted(path: Path) -> None:
        kept.setdefault(os.stat(path).st_ino, 0 if Path(path).is_dir() else os.stat(path).st_size)
        real(path)

    opened, changed = os.open, os.chmod

    def open_noted(path, flags, mode=0o777, **more):
        there_before, descriptor = os.path.exists(path), opened(path, flags, mode, **more)
        if mode & 0o077 == 0 and not there_before:
            kept.setdefault(os.fstat(descriptor).st_ino, 0)
        return descriptor

    def chmod_noted(path, mode, **more):
        if mode & 0o077 == 0:
            kept.setdefault(os.stat(path).st_ino, os.stat(path).st_size)
        changed(path, mode, **more)

    monkeypatch.setattr(os, "open", open_noted)
    monkeypatch.setattr(os, "chmod", chmod_noted)
    for module in (config_module, server, flightlog, report, soundcheck, certificate, flightreview):
        if hasattr(module, "private"):
            monkeypatch.setattr(module, "private", noted)
    whole = WholeApp(tmp_path, monkeypatch, world)
    seen = {path for path in tmp_path.rglob("*")}
    session, open_to_all, files = whole.session, [], 0
    steps: list[Callable] = [
        session._start_journal,
        lambda: session.emit({"type": "pilot", "text": "radio check", "source": "voice"}),
        lambda: session.log.note("trace", {"raw": {"lat": 51.0}}),
        whole.pair,
        lambda: server.save_key("sk-or-made-up"),
        lambda: session.set_callsign("WLD451"),
        session.save_log,
        lambda: soundcheck.keep({"verdict": "fine", "steps": []}, tmp_path / "logs"),
        lambda: session.write_report(True),
        session.share_flight,
        lambda: certificate.keep(certificate.make(), tmp_path / "datalink"),
    ]
    try:
        for step in steps:
            step()
            # As it is after this step: a folder that a later one closes was open until then.
            for path in [path for path in tmp_path.rglob("*") if path not in seen]:
                seen.add(path)
                files += path.is_file()
                if path.is_dir() or any(name in path.name for name in FOR_EVERYBODY):
                    continue
                size = kept.get(path.stat().st_ino)
                if any(folder.stat().st_ino in kept for folder in path.parents if folder != tmp_path) or size == 0:
                    continue
                when = (
                    "can be read by every user of the machine"
                    if size is None
                    else "could be read by every user while it was written"
                )
                open_to_all.append(f"{path.relative_to(tmp_path)} {when}")
    finally:
        whole.close()
    assert files >= 10
    assert not open_to_all, "\n".join(open_to_all) + "\nuse config.write_whole or config.private, or put it in FOR_EVERYBODY"


# ---- the report for a public issue ----------------------------------------------------------------

LAT, LON = 51.23456, -1.98765


def journal(folder: Path, when: datetime, entries: list[dict]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"session-{when:%Y%m%d-%H%M%S}.jsonl"
    path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
    return path


def ways_to_say(callsign: str, rng: random.Random) -> list[str]:
    """How a pilot says a callsign, whole and in part."""
    forms = [form for form in say.callsign_forms(callsign) if form]
    if say.airline_callsign(callsign):
        number = callsign[3:]
        digits = " ".join(say.digits(digit) for digit in number)
        return [*forms, f"{say.TELEPHONY[callsign[:3]]} {number}", number, digits]
    words = [say.PHONETIC.get(char, say.digits(char) if char.isdigit() else char) for char in callsign]
    part = rng.randrange(2, len(words))
    return [
        *forms,
        " ".join(words),
        " ".join(words[-part:]),
        callsign[-part:],
    ]


@pytest.mark.parametrize("seed", range(12))
def test_a_report_with_the_callsign_and_positions_hidden_holds_neither_however_they_were_written(tmp_path, monkeypatch, seed):
    rng = random.Random(seed)
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    callsign = rng.choice(("GVXYZ", "BAW472", "N618QT", "DLH83"))
    near = lambda: (round(LAT + rng.uniform(-0.04, 0.04), 5), round(LON + rng.uniform(-0.04, 0.04), 5))  # noqa: E731
    said = ways_to_say(callsign, rng)

    def place():
        lat, lon = near()
        return rng.choice(([lat, lon], {"lat": lat, "lon": lon}, {"y": lat, "x": lon}, f"at {lat}, {lon}", f"{lat} {lon}",
                           [[lat, lon, 3000.0], [lat, lon, 2000.0]], {"at": [lon, lat]}, {"path": [{"p": [lat, lon]}]}))  # fmt: skip

    entries: list[dict] = [{"t": 1.0, "type": "session", "version": "0"}]
    for number in range(30):
        kind = rng.choice(("pilot", "info", "coach", "trace", "atc", "note"))
        entry: dict = {
            "t": 1789000000.25 + number,
            "type": kind,
            "text": "roger",
            "what": place(),
            "legs": [place() for _ in range(3)],
        }
        if kind in ("pilot", "coach", "info"):
            entry["text"] = f"Westfield Tower, {rng.choice(said)}, request taxi"
        if kind == "atc":
            entry["text"] = f"{say.filed_callsign(callsign) or say.spoken_callsign(callsign)}, taxi to holding point"
        entry["context"] = {"raw": {"tail_number": callsign, **dict(zip(("lat", "lon"), near(), strict=True))}, "seen": place()}
        entries.append(entry)
    now = datetime(2026, 5, 4, 12, 0, 0)
    journal(tmp_path / "logs" / "journal", now - timedelta(hours=1), entries)
    path = report.write(tmp_path, Config(), True, [], now)
    with zipfile.ZipFile(path) as archive:
        text = next(archive.read(name).decode() for name in archive.namelist() if name.startswith("journal/"))
    fine = [number for number in re.findall(r"-?\d+\.\d+", text) if len(number.split(".")[1]) > 1 and abs(float(number)) < 360]
    assert not fine, f"exact positions are still there: {fine[:5]}"
    left = [form for form in said if re.search(rf"(?<!\w){re.escape(form)}(?!\w)", text, re.I)]
    assert not left, f"{callsign} can still be read: {left}"


@pytest.mark.parametrize("seed", range(30))
def test_a_report_holds_the_last_flight_however_often_the_app_was_opened_since(tmp_path, monkeypatch, seed):
    rng = random.Random(seed)
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    now = datetime(2026, 5, 4, 12, 0, 0)
    at, last = now - timedelta(days=2), None
    folder = tmp_path / "logs" / "journal"
    for _ in range(rng.randrange(1, 7)):
        flew = rng.random() < 0.5
        entries = [{"t": 1.0, "type": "session"}, {"t": 2.0, "type": "plan", "plan": None}]
        if flew:
            entries += [{"t": 3.0, "type": rng.choice(("pilot", "atc", "trace")), "text": "roger", "station": "Tower"}]
        path = journal(folder, at, entries)
        last = path if flew else last
        at += timedelta(seconds=rng.choice((5, 30, 90, 4000)))
    with zipfile.ZipFile(report.write(tmp_path, Config(), rng.random() < 0.5, [], at)) as archive:
        inside = {Path(name).name for name in archive.namelist()}
    assert last is None or last.name in inside, f"the flight the pilot reports is not in the report: {inside}"


# ---- limits: from the network, without being paired -------------------------------------------------


class Time:
    """The time as the server sees it."""

    def __init__(self, monkeypatch):
        self.offset = 0.0
        monkeypatch.setattr(server, "time", SimpleNamespace(
            time=lambda: time.time() + self.offset, monotonic=lambda: time.monotonic() + self.offset, sleep=time.sleep,
            perf_counter=time.perf_counter))  # fmt: skip


def in_one_go(app: WholeApp, monkeypatch):
    """The time stands still, so that a slow computer does not give the phone another minute."""
    now, wall = time.monotonic(), time.time()
    monkeypatch.setattr(server, "time", SimpleNamespace(time=lambda: wall, monotonic=lambda: now, sleep=time.sleep,
                                                        perf_counter=time.perf_counter))  # fmt: skip


def strangers(app: WholeApp, many: int) -> list[socket.socket]:
    """Sockets that say nothing, half a request, or the wrong thing."""
    said = itertools.cycle((b"", b"GET / HT", b"GET /?token=x HTTP/1.1\r\nHost: a\r\n", b"\x16\x03\x01"))
    sockets = []
    for words in itertools.islice(said, many):
        sockets.append(socket.create_connection(("127.0.0.1", app.port), timeout=PATIENCE_S))
        with contextlib.suppress(OSError):  # closed before it could say a word
            sockets[-1].sendall(words)
    return sockets


def still_open(stranger: socket.socket) -> bool:
    stranger.settimeout(0.001)
    try:
        return stranger.recv(10) != b""
    except TimeoutError:
        return True
    except OSError:
        return False


@pytest.mark.parametrize("what", ["at once", "for long"])
def test_no_more_than_a_few_strangers_are_listened_to_at_once_and_none_for_long(tmp_path, monkeypatch, world, what):  # noqa: F811
    """With fewer allowed, and for a shorter or a longer time, than the server has it: a test opens few sockets."""
    assert server.MAX_REMOTE_CONNECTIONS <= 32 and server.REMOTE_OPEN_TIMEOUT_S <= 10
    most = 4 if what == "at once" else 8
    monkeypatch.setattr(server, "MAX_REMOTE_CONNECTIONS", most)
    monkeypatch.setattr(server, "REMOTE_OPEN_TIMEOUT_S", 10 * PATIENCE_S if what == "at once" else 0.3)
    app = WholeApp(tmp_path, monkeypatch, world)
    sockets = strangers(app, 8)
    try:
        left = most if what == "at once" else 0
        fewer = soon(lambda: sum(map(still_open, sockets)) <= left)
        assert fewer, f"{sum(map(still_open, sockets))} strangers are listened to {what}"
    finally:
        for stranger in sockets:
            stranger.close()
    try:
        # The server notices in its own time that they have left: on a busy computer, after the next one has knocked.
        assert soon(lambda: app.app._remote_slots._value == most), "those who have left are still counted"
        with app.device(app.pair()):  # there is room again
            pass
    finally:
        app.close()


def test_a_guesser_is_stopped_and_nobody_else_is(app, monkeypatch):
    clock = Time(monkeypatch)
    rng = random.Random(8)
    app.app.open_pairing()
    code = app.app.remote_info()["code"]
    guessers = [f"10.0.0.{n}" for n in range(3)]
    for source in guessers:
        for _ in range(server.MAX_BAD_CODES):
            assert not app.app._allowed("".join(rng.choices(server.CODE_ALPHABET, k=8)), True, source)
        assert not app.app._allowed(code, True, source), "a guesser is let in on one more guess"
    assert app.app._allowed(code, True, "10.0.0.99") == "paired", "a guesser has locked everybody else out"
    # A guess at a time from everywhere closes the window for pairing: it is not guessed at for ever.
    app.app.open_pairing()
    tries = 0
    while app.app.pairing_open() and tries < 2000:
        app.app._allowed("AAAAAAAA", True, f"10.1.{tries // 200}.{tries % 200}")
        tries += 1
    assert tries <= 100, f"{tries} wrong codes and the code is still good"
    app.app.open_pairing()
    code = app.app.remote_info()["code"]
    clock.offset += server.PAIRING_WINDOW_S + 1
    assert not app.app._allowed(code, True, "10.0.0.98"), "a code is good for ever"


def sizes(thing: object) -> dict[str, int]:
    """How much each part of the server holds."""
    return {name: len(value) for name, value in vars(thing).items() if hasattr(value, "__len__") and not isinstance(value, str)}


def test_strangers_do_not_fill_the_memory(app):
    before = sizes(app.app)
    for n in range(3000):
        app.app._allowed(f"wrong {n}", True, f"10.{n % 7}.{n // 250}.{n % 250}")
    grown = {name: size for name, size in sizes(app.app).items() if size > max(before[name], 300)}
    assert not grown, f"every address that ever tried is kept: {grown}"


def test_signing_in_does_not_touch_the_disk(app, monkeypatch):
    app.app._allowed("a first one", True, "10.0.0.1")
    here, touched = threading.current_thread(), []

    def watch(module, name):
        real = getattr(module, name)

        def noted(*args, **more):
            if threading.current_thread() is here:
                touched.append(f"{name}{args[:1]}")
            return real(*args, **more)

        monkeypatch.setattr(module, name, noted)

    for module, name in (
        (os, "stat"),
        (os, "open"),
        (os, "scandir"),
        (os, "listdir"),
        (io, "open"),
        (builtins, "open"),
        (os.path, "exists"),
    ):
        watch(module, name)
    for n in range(20):
        app.app._allowed(f"wrong {n}", True, f"10.0.1.{n}")
    monkeypatch.undo()
    assert not touched, f"anyone on the network keeps the disk busy: {touched[:3]}"


@pytest.mark.parametrize("origin, may", [
    (None, True), ("http://{host}", True), ("https://{host}", True), ("http://evil.example", False), ("null", False),
    ("http://{host}.evil.example", False), ("http://127.0.0.1:1", False), ("http://evil.example/{host}", False),
    ("file://", False), ("http://{host}@evil.example", False),
])  # fmt: skip
def test_only_the_page_this_server_gave_may_connect(app, origin, may):
    token = app.pair()
    origin = origin and origin.format(host=f"127.0.0.1:{app.port}")
    app.app.emit({"type": "info", "text": "hello"})
    with app.device(token, origin=origin) as phone:
        try:
            got = json.loads(phone.recv(timeout=PATIENCE_S))
        except ConnectionClosed:
            got = None
    assert (got is not None) == may, f"a page of {origin} {'cannot' if may else 'can'} fly the aircraft"


# ---- limits: a paired phone ---------------------------------------------------------------------------


def asked_for(app: WholeApp, phone: object, name: str, times: int, refused: list) -> int:
    """How many of them were done."""
    before, failed = len(refused), 0
    for _ in range(times):
        try:
            app.app._command({"cmd": name, **COMMANDS[name]}, True, phone)
        except Exception as error:
            failed += "Too many requests" in str(error)
    return times - failed - (len(refused) - before)


@pytest.mark.parametrize("name", sorted(PHONES_MAY))
def test_a_phone_gets_no_more_than_its_share_of_a_minute_however_often_it_connects(app, monkeypatch, name):
    no_network(monkeypatch, lambda request: httpx.Response(404))
    monkeypatch.setattr(app.app, "_send_charts", lambda command, connection: None)
    refused: list = []
    monkeypatch.setattr(app.app, "_no_chart", lambda *args: refused.append(args))
    in_one_go(app, monkeypatch)
    limit = PHONES_MAY[name]
    done = sum(asked_for(app, Phone(app), name, limit // 2 + 1, refused) for _ in range(4))
    assert 0 < done <= limit, f"a phone had {done} of {name!r} done in a minute"
    assert asked_for(app, Phone(app, "another"), name, 1, refused), "one phone has used up the share of another"


def test_a_phone_that_connects_again_is_the_same_phone(app, monkeypatch):
    in_one_go(app, monkeypatch)
    token, done = app.pair(), 0
    for _ in range(2):
        with app.device(token):
            assert soon(lambda: app.app.remote_clients)
            done += asked_for(app, next(iter(app.app.remote_clients)), "map_route", MAP // 2 + 1, [])
        assert soon(lambda: not app.app.remote_clients)
    assert done == MAP, "a phone that connects again has its share of the minute again"


def test_all_phones_together_spend_no_more_than_an_hours_share(app, monkeypatch):
    clock = Time(monkeypatch)
    phones = [Phone(app, f"device {n}") for n in range(6)]
    spent = 0
    for _ in range(30):  # half an hour
        for phone in phones:
            spent += sum(app.app._paid_allowed(phone) for _ in range(20))
        clock.offset += 60
    assert spent <= server.REMOTE_PAID_PER_HOUR, f"phones made {spent} calls that cost the user's credit in half an hour"


@pytest.mark.parametrize("speaks", [True, False], ids=["speaks", "only listens"])
@pytest.mark.parametrize("day", [1, server.DEVICE_DAYS - 1, server.DEVICE_DAYS + 1, 10 * server.DEVICE_DAYS])
def test_a_phone_is_let_in_and_listened_to_for_its_month_and_no_longer(app, monkeypatch, day, speaks):
    clock = Time(monkeypatch)
    token, ours = app.pair(), day < server.DEVICE_DAYS
    with app.device(token) as phone:
        send(phone, "callsign", callsign="WLD100")
        assert soon(lambda: app.session.bridge.callsign == "WLD100")
        clock.offset += day * 86400
        if speaks:
            send(phone, "callsign", callsign="WLD200")
            said = soon(lambda: app.session.bridge.callsign == "WLD200", PATIENCE_S if ours else 0.3)
            assert said == ours, "its month is up and it still commands"
        app.app.cut_off_unpaired()
        assert soon(lambda: not app.app.remote_clients, PATIENCE_S if not ours else 0.2) != ours, (
            "its month is up and it stays connected"
        )
    assert bool(app.app._allowed(token, True, "10.0.0.5")) == ours
    app.app.reload_devices()
    assert bool(app.app._allowed(token, True, "10.0.0.6")) == ours
    assert (server._digest(token) in server.paired_devices()) == ours


def test_a_phone_that_stops_reading_holds_up_nobody_and_is_let_go(app):
    token = app.pair()
    with app.device(token, max_queue=1) as deaf, app.window() as window:
        deaf.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        assert soon(lambda: len(app.app.remote_clients) == 1)
        text = random.Random(1).randbytes(10000).hex()  # nothing that can be made shorter on its way
        shown = {"type": "atc", "station": "Westland Control", "text": text, "unprompted": True}
        assert shown["type"] not in server.PRIVATE_EVENTS, "this is not sent to phones: the test shows nothing"
        said, done, got, waited = 3 * server.OUTBOX, threading.Event(), [], [0.0]

        def read() -> None:
            while len(got) < said:
                message = window.recv(timeout=PATIENCE_S)
                if text in message:
                    got.append(len(message))

        def talk() -> None:
            for n in range(said):
                began = time.monotonic()
                app.app.emit(shown)
                waited[0] = max(waited[0], time.monotonic() - began)
                soon(lambda n=n: n - len(got) < 20)  # no faster than a window that reads
            done.set()

        reading = threading.Thread(target=read, daemon=True)
        reading.start()
        threading.Thread(target=talk, daemon=True).start()
        assert done.wait(PATIENCE_S), "the radio waits for a phone that does not read"
        # The connection itself gives a silent phone up after twenty seconds and more: it is not to be waited for either.
        assert waited[0] < 10, f"the radio waited {waited[0]:.0f} s for a phone that does not read"
        reading.join(PATIENCE_S)
        assert len(got) == said, "the window waits for a phone that does not read"
        assert not app.app.remote_clients, "a phone that does not read is kept, with all that waits for it"
        deaf.socket.close()


# ---- pairing, forgetting and checking at the same moment --------------------------------------------------


def slowed(monkeypatch, rng: random.Random, *names: str) -> None:
    """These functions of the server take a moment, as they do on a busy disk: another thread comes in between."""
    for name in names:
        real = getattr(server, name)

        def slow(*args, real=real, **more):
            time.sleep(rng.choice((0, 0, 0.001, 0.004)))
            try:
                return real(*args, **more)
            finally:
                time.sleep(rng.choice((0, 0, 0.001, 0.004)))

        monkeypatch.setattr(server, name, slow)


@pytest.mark.parametrize("against", ["forget", "check", "both"])
def test_a_phone_that_pairs_at_any_moment_is_either_in_or_out(app, monkeypatch, against):
    """In: connected and paired. Out: neither. Never connected without being paired, and never cut off while paired."""
    rng = random.Random(against)
    slowed(monkeypatch, rng, "_device_entries", "paired_devices", "save_settings", "_digest", "Outbox")
    stop, begun = threading.Event(), threading.Event()
    began = time.monotonic()
    app.pair()
    usual = time.monotonic() - began  # how long pairing takes on this computer, as busy as it is

    def forget() -> None:  # once for each phone, somewhere from before it asks until after it is in
        while not stop.is_set():
            if begun.wait(0.05):
                begun.clear()
                stop.wait(rng.uniform(0, 2 * usual))
                app.app.forget_devices()

    def check() -> None:
        while not stop.wait(rng.uniform(0, 0.01)):
            app.app.cut_off_unpaired()

    others = [
        threading.Thread(target=each, daemon=True)
        for each in {"forget": [forget], "check": [check]}.get(against, [forget, check])
    ]
    for other in others:
        other.start()
    wrong, paired_phones = [], 0
    try:
        for n in range(25):
            with app.app.lock:
                app.app.open_pairing()
                code = app.app._code
                # A phone that asks just after everything was forgotten has a wrong code, and five of those shut all out.
                app.app._bad_codes.clear()
            begun.set()
            try:
                with app.device(code) as phone:
                    message = json.loads(phone.recv(timeout=PATIENCE_S))
                    if message.get("type") != "paired":
                        continue
                    paired_phones += 1
                    time.sleep(rng.uniform(0, 0.03))
                    if against == "check":
                        send(phone, "callsign", callsign=f"WLD{n + 1}")
                        if not soon(lambda n=n: app.session.bridge.callsign == f"WLD{n + 1}"):
                            wrong.append("a phone that had just paired was cut off")
                    with app.app.lock:
                        connected, paired = set(app.app._device_of.values()), set(server.paired_devices())
                    if connected - paired:
                        wrong.append("a phone is connected and was forgotten")
            except (ConnectionClosed, InvalidHandshake):
                if against == "check":
                    wrong.append("a phone that had just paired was cut off")
    finally:
        stop.set()
        for other in others:
            other.join(PATIENCE_S)
    assert not wrong, wrong[0]
    assert paired_phones > 3, "hardly any phone got in: this looked at nothing"


@pytest.mark.parametrize("moment", ["before it is looked up", "after it is looked up", "a little later"])
def test_a_phone_that_connects_as_everything_is_forgotten_does_not_stay(app, monkeypatch, moment):
    """It was let in before, or is refused after. In between, it must not come in on what was true a moment ago."""
    allowed, forgetting = app.app._allowed, []

    def forget() -> None:
        other = threading.Thread(target=app.app.forget_devices, daemon=True)
        other.start()
        forgetting.append(other)
        other.join(0.05)  # it may have to wait for this phone

    def looked_up(*args, **more):
        if moment == "before it is looked up":
            forget()
        found = allowed(*args, **more)
        assert bool(found) == (moment != "before it is looked up")
        if moment == "after it is looked up":
            forget()
        elif moment == "a little later":
            threading.Timer(0.003, forget).start()
        return found

    monkeypatch.setattr(app.app, "_allowed", looked_up)
    for n in range(5):
        token = app.app._new_device()
        app.app.reload_devices()
        try:
            with app.device(token):
                assert soon(lambda n=n: len(forgetting) > n), "the phone was let in and nobody looked up its token"
                forgetting[-1].join(PATIENCE_S)
                time.sleep(0.1)  # whoever looked it up has now acted on it
                assert soon(lambda: not app.app._device_of), "all phones were forgotten, and one is connected"
        except (ConnectionClosed, InvalidHandshake):
            assert soon(lambda n=n: len(forgetting) > n)
            forgetting[-1].join(PATIENCE_S)


def test_a_settings_change_as_everything_is_forgotten_brings_no_phone_back(app, monkeypatch):
    """Any two that write the settings at once: what each of them wrote is there afterwards."""
    rng = random.Random(1)
    real = config_module._stored_settings

    def slow() -> dict:
        found = real()
        time.sleep(rng.choice((0, 0.002, 0.005)))
        return found

    monkeypatch.setattr(config_module, "_stored_settings", slow)
    for n in range(20):
        app.app._new_device()
        both = [threading.Thread(target=app.app.forget_devices),
                threading.Thread(target=config_module.save_settings, args=({"callsign": f"WLD{n}"},)),
                threading.Thread(target=config_module.save_overrides, args=({"radio": {"enabled": bool(n % 2)}},))]  # fmt: skip
        rng.shuffle(both)
        for each in both:
            each.start()
        for each in both:
            each.join(PATIENCE_S)
        kept = config_module.load_settings()
        assert not kept["remote_devices"], "a forgotten phone may connect again"
        assert kept["callsign"] == f"WLD{n}" and kept["config"]["radio"]["enabled"] == bool(n % 2), "a setting was lost"


def test_the_addresses_a_phone_uses_are_the_ones_the_page_uses(app):
    """The helpers of this file knock where a real phone does."""
    with connect(f"ws://127.0.0.1:{app.port}/?token=nothing") as stranger, pytest.raises(ConnectionClosed):
        stranger.recv(timeout=PATIENCE_S)
