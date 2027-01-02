"""What is let in (from a phone, a stranger, the clipboard, a file) and what goes out (a report, a journal, the disk).

A request opens no file but the page's own; a key pasted in any way leaves the other lines of its file alone; slow work for the
phones is done one at a time; and what is kept or sent holds what it should, whole."""

import ast
import builtins
import contextlib
import http.client
import os
import random
import re
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import proatc
from proatc import config as config_module
from proatc import flightlog, flightplan, navdata, partyline, realtraffic, report, server, stt, voice_loop
from proatc.config import Config, Stt
from proatc.engine import Reply
from proatc.flightlog import FlightLog
from proatc.llm import Controller

from . import said
from .test_datalink import cruising, logon, made_link
from .test_datalink import send as message
from .test_ifr import world  # noqa: F401
from .test_what_was_said import instruction
from .whole_app import PATIENCE_S, WholeApp, send, soon

SOURCE = Path(proatc.__file__).parent


@pytest.fixture
def app(tmp_path, monkeypatch, world):  # noqa: F811
    made = WholeApp(tmp_path, monkeypatch, world)
    yield made
    made.close()


# ---- the page, and only the page ---------------------------------------------------------------------------------------------


def some_address(rng: random.Random) -> str:
    """What a browser, or somebody who is up to something, may ask for."""
    parts = ("..", ".", "%2e%2e", "", "C:", "etc", "settings.json", ".env", "logs", "index.html", "assets", "app.js", "?.dll", "nul", "%00",
             "example.test", "share", "a" * 40)  # fmt: skip
    between = ("/", "\\", "%5c", "//", "\\\\")
    said = "".join(rng.choice(between) + rng.choice(parts) for _ in range(rng.randint(1, 6)))
    return rng.choice(("", "", "/", "\\\\")) + said + rng.choice(("", "", "?a=b", "#x"))


def test_no_address_opens_anything_but_the_files_of_the_page(app, monkeypatch):
    """Not even to look whether it is there: for a name like \\\\host\\share Windows goes to that computer and signs in."""
    web = app.folder / "web"
    (web / "assets").mkdir()
    (web / "assets" / "app.js").write_text("page()", encoding="utf-8")
    (app.folder / ".env").write_text("not for anyone", encoding="utf-8")
    pages = {"index.html": (web / "index.html").read_bytes(), "assets/app.js": b"page()"}
    connection = SimpleNamespace(respond=lambda status, text: status)
    for path in ("/", "/nothing"):  # the first ones: the page's folder is found, and what measures the tests finds its files
        app.app._page(connection, SimpleNamespace(headers={}, path=path))
    looked: list[str] = []
    here = threading.current_thread()  # the app's own threads look at its files meanwhile
    for module, names in ((os, ("stat", "lstat", "open", "scandir")), (os.path, ("realpath",)), (builtins, ("open",))):
        for name in names:
            really = getattr(module, name)

            def spy(path=".", *args, really=really, **more):
                if isinstance(path, (str, os.PathLike)) and threading.current_thread() is here:
                    looked.append(os.fspath(path))
                return really(path, *args, **more)

            monkeypatch.setattr(module, name, spy)
    rng = random.Random(8)

    for number in range(3000):
        request = SimpleNamespace(headers={}, path=some_address(rng) if number else "/")
        del looked[:]
        answer = app.app._page(connection, request)
        seen = [Path(os.path.normpath(path)) for path in looked]
        out = [
            path for path in seen if not path.is_relative_to(web) and path not in web.parents
        ]  # those above it: its own way there
        assert not out, f"{request.path!r} made the computer open {str(out[0])!r}"
        if answer != 404:
            assert answer.body in pages.values(), f"{request.path!r} gave a file that is not the page's"
    monkeypatch.undo()


def test_a_browser_gets_the_page_and_nothing_else(app):
    for path, status in (
        ("/", 200),
        ("/index.html", 200),
        ("/..%5csettings.json", 404),
        ("/../settings.json", 404),
        ("/web", 404),
    ):
        asked = http.client.HTTPConnection("127.0.0.1", app.port, timeout=PATIENCE_S)
        asked.request("GET", path)
        assert asked.getresponse().status == status, path
        asked.close()


# ---- a key, and a callsign, as they are pasted -----------------------------------------------------------------------------------


def test_a_key_pasted_in_any_way_leaves_the_other_lines_alone(tmp_path, monkeypatch):
    """Copied with a line break, with another setting behind it, twice, with what cannot be seen: it is kept as one line, or
    refused, and then the key there was still counts."""
    monkeypatch.setattr(server, "PROJECT_DIR", tmp_path)
    env, rng = tmp_path / ".env", random.Random(4)
    breaks = ("\n", "\r\n", "\r", "\0", "\u2028", "\x85", "\x0b", "\x0c", "\x1c", "\x1e", "\u2029")
    for _ in range(300):
        lines = [f"SOMETHING_{n}=value {n}" for n in range(rng.randint(0, 3))]
        before = "OPENROUTER_API_KEY=made-up-before"
        lines.insert(rng.randint(0, len(lines)), before)
        env.write_text("\n".join(lines) + "\n", encoding="utf-8")
        key = f"made-up-{rng.randrange(10**9)}"
        if spoiled := rng.random() < 0.6:
            at = rng.randint(0, len(key))
            key = (
                key[:at]
                + rng.choice(breaks)
                + rng.choice(("", "SOMETHING_0=changed", "HTTPS_PROXY=http://example.test"))
                + key[at:]
            )
        try:
            server.save_key(key)
            kept = f"OPENROUTER_API_KEY={key}"
        except ValueError:
            assert spoiled, f"{key!r} was refused"
            kept = before
        after = env.read_text(encoding="utf-8").splitlines()
        assert sorted(after) == sorted([*(line for line in lines if line != before), kept]), (
            f"the key {key!r} changed other lines"
        )


def test_a_callsign_that_is_taken_is_one_a_controller_can_say():
    """Any callsign typed is kept, or refused with an example of a good one; one that is kept is never a word spelled out."""
    rng = random.Random(12)
    names = ("Cirrus", "Cherokee", "Sky King", "Wonderland", "Metroliner")
    for _ in range(3000):
        number = "".join(rng.choice("0123456789") for _ in range(rng.randint(1, 4)))
        letters = "".join(rng.choice("ABCDEFGHKLMNPRSTUVWXYZ") for _ in range(rng.randint(1, 5)))
        name = rng.choice(names)
        written, good = rng.choice((
            (f"WLD{number}", True), (f"G-{letters[:4].ljust(4, 'X')}", True), (f"N{number}{letters[:2]}", True),
            (f"{name} {number}", True), (f"{name.replace(' ', '')}{number}", True), (name, False), (name.upper(), False), (f" {name.lower()} ", False),
            (number, False), ("!" + letters, False), (letters + "QQQQQQ", False), ("", True),
        ))  # fmt: skip
        try:
            kept = flightplan.callsign_text(written)
        except flightplan.PlanError as error:
            assert not good, f"{written!r} was refused: {error}"
            assert len(str(error)) > 20, "why is not said"
            continue
        assert good, f"{written!r} was taken for a callsign: {kept!r}"
        assert bool(kept) == bool(written) and flightplan.callsign_text(kept) == kept


# ---- slow work for the phones ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(server.REMOTE_SLOW_COMMANDS))
def test_the_phones_have_one_download_at_a_time_between_them(app, monkeypatch, name):
    """Three phones ask at once, again and again: one is served, and the others are told to ask again."""
    running, most, told, go = [0], [0], [], threading.Event()

    def slow(*args, **more):
        running[0] += 1
        most[0] = max(most[0], running[0])
        go.wait(PATIENCE_S)
        running[0] -= 1
        raise ValueError("made up: nothing came")

    monkeypatch.setattr(server, "fetch_simbrief", slow)
    monkeypatch.setattr(app.session.engine, "chart", slow)
    monkeypatch.setattr(app.app, "emit", told.append)
    with contextlib.ExitStack() as open_ones:
        phones = [open_ones.enter_context(app.device(app.pair())) for _ in range(3)]
        open_ones.callback(go.set)
        for phone in phones:
            send(phone, name)
        assert soon(lambda: running[0] >= 1)
        assert soon(lambda: running[0] > 1 or len([one for one in told if one["type"] == "error"]) >= 2), "nobody is told to wait"
        assert most[0] == 1, f"{most[0]} downloads side by side, for as many phones as there are"


# ---- what is written down ------------------------------------------------------------------------------------------------------------


def events_with_words() -> set[str]:
    """Every kind of event the engine makes with a text for the user, from its source."""
    found = set()
    for path in SOURCE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Dict):
                entries = {k.value: v for k, v in zip(node.keys, node.values, strict=True) if isinstance(k, ast.Constant)}
                kind = entries.get("type")
                if "text" in entries and isinstance(kind, ast.Constant) and isinstance(kind.value, str):
                    found.add(kind.value)
    return found


# Shown while it is asked for, and not a part of the flight: a call that was not made, and the steps of the sound check, whose
# outcome has a record of its own.
NOT_KEPT = {"phrase", "sound_check"}


def test_what_the_user_was_told_is_in_the_journal(tmp_path):
    """A problem is looked into from the journal: a line shown and not kept cannot be asked about."""
    kinds = events_with_words()
    assert len(kinds) >= 6, f"the events were not found in the source: {kinds}"
    assert set(flightlog.SKIPPED) & NOT_KEPT == NOT_KEPT
    log = FlightLog()
    log.keep_journal(tmp_path / "journal")
    for kind in sorted(kinds):
        log.record({"type": kind, "text": f"words of {kind}"})
    kept = log.journal.read_text(encoding="utf-8")
    lost = {kind for kind in kinds if f"words of {kind}" not in kept} - NOT_KEPT
    assert not lost, f"shown to the user, and not in the journal: {lost}"


def test_a_report_hides_the_pilot_and_nobody_else(tmp_path, monkeypatch):
    """With the callsign hidden, what is said of other aircraft and by the stations is still there to read; and wherever the
    journal names a file, it is not by the user's name."""
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    home = tmp_path / "Users" / "madeupuser"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    for seed in range(40):
        rng = random.Random(seed)
        others = rng.sample(["WLD220", "OCN31K", "N77HB", "G-ZZTX", "QTR9", "NAV5CD"], 3)
        folder = tmp_path / str(seed) / "logs" / "journal"
        log = FlightLog()
        log.keep_journal(folder)
        log.note("session", version="1.0")
        traffic = [{"callsign": name, "alt_ft": 9000 + n} for n, name in enumerate(others)]
        for name in others:
            log.note(
                "trace", {"raw": {"tail_number": "G-ABCD", "real_traffic": traffic}, "traffic": {"heard": {"callsign": name}}}
            )
        where = rng.choice((str(home), str(home).replace("\\", "/"), str(home / "AppData" / "x.json")))
        log.record({"type": "error", "text": f"[Errno 13] Permission denied: '{where}'"})
        log.record({"type": "pilot", "text": f"traffic {others[0]} in sight, G-ABCD"})
        log.record({"type": "atc", "text": "Golf Alfa Bravo Charlie Delta, roger", "station": "Someplace Tower"})
        path = report.write(tmp_path / str(seed), Config(), True, [], datetime.now())
        with zipfile.ZipFile(path) as archive:
            text = "\n".join(archive.read(name).decode() for name in archive.namelist())
        assert "madeupuser" not in text, "the report holds the name the user has on this computer"
        journal = text[text.index('"trace"') :]
        gone = [name for name in others if name not in journal]
        assert not gone, f"the aircraft around were taken for the pilot's: {gone}"
        assert "G-ABCD" not in journal and not re.search("Alfa Bravo Charlie", journal)


# ---- hearing, whatever the graphics card does -------------------------------------------------------------------------------------------


class Whisper:
    """A speech model on a graphics card that gives up at the use it is told to, for good; the processor never does."""

    used, gives_up = 0, 0

    def __init__(self, model, device, **more) -> None:
        self.device = device

    def transcribe(self, audio, **more):
        if self.device == "cuda":
            Whisper.used += 1
            if Whisper.used >= Whisper.gives_up:
                raise RuntimeError("CUDA out of memory")
        return [type("Segment", (), {"text": " Tower, radio check "})()], None


def test_a_call_is_understood_whenever_the_graphics_card_fails(monkeypatch, capsys):
    """While it loads, at the first call, in the middle of the flight: the call being said then is not lost either."""
    import faster_whisper
    import numpy as np

    monkeypatch.setattr(faster_whisper, "WhisperModel", Whisper)
    monkeypatch.setattr(stt, "_add_nvidia_dlls", lambda: None)
    for Whisper.gives_up in range(1, 9):
        Whisper.used = 0
        ears = stt.SpeechToText(Stt())
        for call in range(8):
            assert ears.transcribe(np.zeros(1600, dtype=np.float32), "") == "Tower, radio check", f"call {call} was not heard"
        assert ears.device == "cpu" or Whisper.gives_up > 8
    capsys.readouterr()


# ---- what the model may not decide -------------------------------------------------------------------------------------------------------


def test_a_model_that_clears_or_instructs_is_not_heard(app, monkeypatch):
    """Whatever the language model makes up where the engine has no answer, no clearance the engine does not know of is said."""
    session = app.session
    session.bridge.state = {**session.bridge.state, "com1_khz": 127500, "com_selection": 6}
    controller = Controller(Config().llm, "made-up")
    raw, station, issue = session._station_and_issue()
    assert station is not None
    monkeypatch.setattr(session.engine, "handle", lambda *args, **more: None)
    monkeypatch.setattr(voice_loop, "_second_reading", lambda *args, **more: None)
    informs = ("The weather at your destination is good.", "World 451, no reports of turbulence on your route.")
    for made_up, fine in (
        ("cleared to land", False), ("climb flight level three nine zero", False), ("you may depart when ready", False),
        ("affirmative", False), ("turn left heading 270", False), ("contact ground", False), *((text, True) for text in informs),
    ):  # fmt: skip
        monkeypatch.setattr(controller, "reply", lambda *args, made_up=made_up, **more: made_up)
        heard = voice_loop._answer("what about it", server.to_intent({"intent": "other"}), {}, station.key, station, issue, raw,
                                   controller, session.engine, None, lambda event: None)  # fmt: skip
        assert (heard == made_up) == fine, f"the model made_up {made_up!r}, and the pilot hears {heard!r}"


def test_a_readback_is_judged_by_its_words_whatever_the_model_makes_of_it(app, monkeypatch):
    """A small model leaves a number out, or makes one up: the words of the call are read first, and it is not asked."""
    session = app.session
    engine = session.engine
    session.bridge.state = {**session.bridge.state, "com1_khz": 127500, "com_selection": 6}
    raw, station, issue = session._station_and_issue()
    monkeypatch.setattr(engine, "waiting_on", lambda *args: True)
    monkeypatch.setattr(engine, "suggestions", lambda *args: [])
    by_words = 0
    for seed in range(120):
        rng = random.Random(seed)
        given, expect = instruction(rng)
        engine.flight.pending = SimpleNamespace(text=given, expect=expect)
        made_up = {"intent": "readback", "altitude_ft": 11000, "heading": 10, "squawk": "7776", "frequency": "119.999"}
        parser = SimpleNamespace(small=seed % 2, parse=lambda *args, made_up=made_up, **more: server.to_intent(made_up))
        words = ", ".join(said.said_so(rng, field, value)[1] for field, value in expect.items())
        told, by = voice_loop._read(words, station.key, station, issue, raw, None, engine, parser)
        if by != "words":
            continue
        by_words += 1
        read = {field: getattr(told, field) for field in expect}
        assert read == expect, f"{words!r} was read as {read}"
    assert by_words >= 50, f"of 120 readbacks that are complete, {120 - by_words} were left to the model"


# ---- the datalink --------------------------------------------------------------------------------------------------------------------------


def test_a_wilco_accepts_the_instruction_it_names_and_no_other(tmp_path):
    """Instructions come faster than they are answered; answers come late, twice, for another number or for none there was. An
    instruction waits until its own answer comes, and each message is handed over once."""
    link = made_link(tmp_path)
    station = cruising(link)
    code = logon(link)
    rng, sent = random.Random(9), {}  # message number -> the instruction in it
    flight = link.engine.flight
    for step in range(400):
        link.clock[0] += rng.choice((1, 5, 20))
        if rng.random() < 0.45:
            feet = rng.randrange(20000, 39000, 1000)
            reply = Reply(
                f"World four five one, climb flight level {said.one_by_one(rng, str(feet // 100))}", expect={"altitude_ft": feet}
            )
            flight.pending = reply
            link.tell(station, reply)
            number = max(int(found) for found in re.findall(r"/data2/(\d+)/", message(link, "poll")))
            assert number not in sent, f"two messages have the number {number}"
            sent[number] = reply
            assert not message(link, "poll")[3:], "a message was handed over twice"
            continue
        message(link, "poll")
        about = rng.choice([*list(sent)[-3:], max(sent, default=0) + 7, 1])
        before = flight.pending
        word = rng.choice(("WILCO", "ROGER", "UNABLE", "STANDBY"))
        message(link, "cpdlc", code, f"/data2/{500 + step}/{about}/N/{word}")
        if before is None or word == "STANDBY" or sent.get(about) is not before:
            assert flight.pending is before, f"{word} to message {about} was taken for an answer to {before and before.text!r}"
        elif word != "UNABLE":
            assert flight.pending is None, f"{word} to the instruction that waits, and it still waits"


# ---- the aircraft around ---------------------------------------------------------------------------------------------------------------------


def test_the_real_aircraft_are_there_as_long_as_the_service_answers_and_gone_when_it_does_not():
    """Twenty aircraft fly on; the user parks, taxis, climbs, cruises and pauses, and the service fails for a while. Whatever
    the rate it is asked at, no aircraft vanishes between two answers or stands where it is not, and an old picture is dropped."""
    for seed in range(14):
        rng, now, down = random.Random(seed), [10_000.0], [0.0]
        fleet = [
            (51 + rng.uniform(-0.5, 0.5), rng.uniform(-0.5, 0.5), rng.uniform(0, 360), rng.uniform(150, 450), n)
            for n in range(20)
        ]

        def where(n: int, at: float, fleet=fleet) -> tuple[float, float]:
            lat, lon, track, knots, _ = fleet[n]
            return realtraffic.move(lat, lon, track, knots * (at - 10_000) / 3600)

        def service(lat, lon, radius, key, clock, now=now, down=down, fleet=fleet, where=where):
            if now[0] < down[0]:
                return realtraffic.Answer(None, error="the service answered 500")
            seen = now[0] - 2
            return realtraffic.Answer(
                [realtraffic.Aircraft(f"a{n}", *where(n, seen), False, 20000 + 500 * n, None, one[2], one[3], 0.0, f"WLD{n}", seen_at=seen)
                 for n, one in enumerate(fleet)]
            )  # fmt: skip

        feed = realtraffic.RealTraffic(service, clock=lambda now=now: now[0], own_callsigns=lambda: ("WLD7",))
        feed.look_ahead = False
        raw = {"lat": 51.0, "lon": 0.0, "on_ground": 1, "groundspeed_ms": 0.0, "agl_m": 0.0, "paused": 0, "elevation_m": 100.0}
        failing_since, first = None, False
        for _ in range(1500):
            now[0] += 1
            if rng.random() < 0.006:
                raw |= rng.choice(({"paused": 1}, {"paused": 0}, {"on_ground": 1, "groundspeed_ms": 0.0}, {"on_ground": 1, "groundspeed_ms": 8.0},
                                   {"on_ground": 0, "groundspeed_ms": 90.0, "agl_m": 900.0, "elevation_m": 1000.0},
                                   {"on_ground": 0, "groundspeed_ms": 230.0, "agl_m": 10500.0, "elevation_m": 10600.0}))  # fmt: skip
            if rng.random() < 0.001:
                down[0] = now[0] + rng.choice((100, 600))
            seen = feed.observe(raw)["real_traffic"]
            if feed.poll():
                first = first or not feed.error
                failing_since = None if not feed.error else failing_since or now[0]
                seen = feed.observe({**raw, "elevation_m": raw["elevation_m"] + 1e-6})["real_traffic"]
            if first and failing_since is None:
                near = {
                    f"a{n}" for n in range(20) if navdata.distance_nm(51.0, 0.0, *where(n, now[0])) < realtraffic.REPORT_NM - 5
                }
                gone = near - {one["id"] for one in seen}
                assert not gone, f"{now[0] - 10_000:.0f} s: {len(gone)} aircraft vanished between two answers of the service"
            if failing_since is not None and now[0] - failing_since > 200:
                assert not seen, "the service has not answered for minutes, and its old picture is still shown"
            assert bool(feed.status()["error"]) == (failing_since is not None), "the map does not say that the feed has stopped"
            for one in seen:
                n = int(one["id"][1:])
                off = navdata.distance_nm(one["lat"], one["lon"], *where(n, now[0]))
                assert off < 0.3, f"an aircraft is shown {off:.1f} miles from where it is"
                assert n != 7 or one["ignored"], "the user's own flight is other traffic"


# ---- the other aircraft's calls ------------------------------------------------------------------------------------------------------------


def test_every_hand_off_of_another_aircraft_is_made_once_and_none_is_left_out():
    """Calls that fit are offered at every look: one made too soon after another is made later when the aircraft would go on
    without it, and never twice."""
    for seed in range(120):
        rng, now = random.Random(seed), 1000.0
        line, heard = partyline.PartyLine(clock=lambda: 0.0, rng=None), partyline.Heard()
        offered: dict[str, float] = {}
        made: dict[str, float] = {}
        last = -1e9
        for look in range(200):
            now += partyline.LOOK_EVERY_S
            if look < 100 and rng.random() < 0.08:
                offered.setdefault(rng.choice((*partyline.WAITS, "takeoff", "landing")), now)
            if look < 100 and rng.random() < 0.08:
                offered[f"level {rng.randrange(99)}"] = now
            for key in list(offered):
                queued = line.queued
                line._queue("abc", "World 220", key, "go on", "going on", heard, now, False)
                if line.queued > queued:
                    assert key not in made or key.startswith("level"), f"{key} was said to it twice"
                    assert now - last >= partyline.AGAIN_S, "two calls to one aircraft in one breath"
                    made[key] = last = now
                if key.startswith("level"):
                    del offered[key]
        left = [key for key in offered if key in partyline.WAITS and key not in made]
        assert not left, f"the aircraft was never told: {left}"


# ---- nothing is waited for without end ------------------------------------------------------------------------------------------------------


def test_the_time_a_key_may_be_held_begins_with_the_press_whatever_the_radio_is_doing(app, monkeypatch):
    """The radio may be busy for a minute: the microphone is on from the press, and is off ninety seconds later at the latest."""
    timers: list = []

    class Timer:
        def __init__(self, seconds, then, args=()):
            self.seconds, self.then, self.args, self.daemon, self.runs = seconds, then, args, False, False
            timers.append(self)

        def start(self):
            self.runs = True

        def cancel(self):
            self.runs = False

    from proatc.ptt import PushToTalk

    session = app.session
    monkeypatch.setattr(voice_loop.threading, "Timer", Timer)
    on = [False]
    session.recorder = type(
        "Mic", (), {"start": lambda self: on.__setitem__(0, True), "stop": lambda self: on.__setitem__(0, False)}
    )()
    session.ptt = PushToTalk("f13", on_down=session._key_down, on_up=session._key_up)
    rng = random.Random(3)
    for _ in range(60):  # nothing takes the calls out of the queue: the radio is busy
        session.ptt.press()
        running = [timer for timer in timers if timer.runs]
        assert on[0] and len(running) == 1, f"the microphone is on, and {len(running)} clocks are running to end it"
        assert running[0].seconds == voice_loop.MAX_TRANSMISSION_S
        if rng.random() < 0.5:
            running[0].then(*running[0].args)
        else:
            session.ptt.release()
        assert not on[0] and not session.ptt.pressed.is_set(), "the microphone is still on"


def test_the_microphone_is_off_after_the_key_is_let_go_at_any_moment(app):
    """The microphone that did not start is tried again just as the key is let go: whichever comes first, it ends up off."""
    from proatc.ptt import PushToTalk

    session = app.session
    for seed in range(60):
        rng = random.Random(seed)
        on, tries = [False], [0]

        class Mic:
            def start(self, on=on, tries=tries, rng=rng):
                tries[0] += 1
                if tries[0] == 1:
                    raise OSError("the headset is asleep")
                time.sleep(rng.choice((0, 0.002)))
                on[0] = True

            def stop(self, on=on):
                on[0] = False

        session.recorder = Mic()
        session.ptt = PushToTalk("f13", on_down=session._key_down, on_up=session._key_up)
        session.ptt.press()
        call = session._speaking
        letting_go = threading.Thread(target=lambda rng=rng: (time.sleep(rng.choice((0, 0.001))), session.ptt.release()))
        letting_go.start()
        session._microphone_again(call)
        letting_go.join(PATIENCE_S)
        assert not on[0], "the key is up, and the microphone still records"
