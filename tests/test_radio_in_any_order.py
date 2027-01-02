"""The microphone, the key, the voices and the threads of the radio, with everything happening in any order.

The timing tests (tests/test_session_timing.py) each hold one sequence that went wrong once. Here the sequences are made
up: a pilot, a copilot and controllers do anything at any moment (tests/storm.py), sound devices come and go, buttons are
in any position, and the rules must hold whatever happened.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from proatc import audio_io, flightlog, joystick, leaving, server, tts, voice_loop
from proatc import config as config_module
from proatc import phraseology as say
from proatc.config import Tts
from proatc.engine import Reply

from . import storm
from .sim import EAST, WEST, Heard
from .storm import Call, Click, Storm
from .test_ifr import world  # noqa: F401  (a fixture)
from .whole_app import COMMANDS, WholeApp, no_network, send, soon


@pytest.fixture(autouse=True)
def nothing_of_this_computer(tmp_path, monkeypatch):
    for module in (config_module, server, voice_loop):
        monkeypatch.setattr(module, "PROJECT_DIR", tmp_path)


# ---- a flight in which anything happens at any moment ------------------------------

WEATHERS = {
    "plain": {},
    "slow voices": {"slow_voice": 4.0},
    "voices that fail": {"voice_fails": 0.35, "slow_voice": 1.0},
    "a microphone that fails": {"microphone_fails": 0.4},
    "a slow radio": {"tune_delay": 3.8},
    "a radio slower than anybody waits for": {"tune_delay": 7.0},
    "a pilot who never tunes": {"knob": False, "slow_voice": 3.0},
    "no copilot": {"copilot": "off", "slow_voice": 4.0, "seconds": 220.0},
    "a copilot who reads back": {"copilot": "readbacks", "slow_voice": 1.0},
    "a pilot who tunes away from a call": {"restless": 0.8, "slow_voice": 3.0},
    "a frequency two centres work": {"shared": True, "copilot": "readbacks", "slow_voice": 3.0},
    "a pilot who leaves once the hand-off is said": {"leaves": True, "slow_voice": 1.0},
}
FLIGHTS = 8  # of each
# Where to start: flights in which rare faults of the past showed. Any other number must do as well.
FIRST = {"a microphone that fails": 13, "a pilot who tunes away from a call": 21, "a frequency two centres work": 8}


@pytest.mark.parametrize("part", range(2))
@pytest.mark.parametrize("weather", WEATHERS)
def test_whatever_happens_on_the_radio_its_rules_hold(tmp_path, weather, part):
    each = FLIGHTS // 2
    first = FIRST.get(weather, 0) + part * each
    for seed in range(first, first + each):
        flight = Storm(tmp_path, 1000 * list(WEATHERS).index(weather) + seed, **WEATHERS[weather])
        try:
            flight.fly()
        finally:
            flight.rig.stop()
        wrong = storm.broken(flight)
        assert not wrong, f"seed {flight.seed}, {weather}:\n" + "\n".join(wrong) + "\n\n" + flight.story()


def heard(flight: Storm, t: float, kind: str, text: str, **event) -> None:
    flight.rig.heard.append(Heard(t, kind, text, "Westland Control", {"type": kind, "text": text, **event}))


def hand_off(flight: Storm, t: float) -> None:
    text = f"contact Eastland Control {say.frequency(EAST)}"
    flight.decided.append((t, Reply(text)))
    heard(flight, t, "atc", text, unprompted=True)


def tuned_away_in_the_middle(flight: Storm) -> None:
    flight.knob_turns.append((30.0, EAST))
    heard(flight, 28.0, "atc", "turn left", unprompted=True)
    for look in flight.looks:
        look.saying = "turn left" if 28 <= look.t < 35 else None
        look.khz = EAST if look.t > 30 else look.khz


def checked_in_too_soon(flight: Storm) -> None:
    heard(flight, 20.0, "atc", "descend")
    flight.checked_in.append((25.0, "Westland Control", "descend"))


def paused_and_flown_on(flight: Storm) -> None:
    for look in flight.looks:
        look.paused = 20 < look.t < 60


SPOILED = {  # each rule of storm.py, and something done to a quiet flight that breaks it
    "the microphone is on exactly while the key is held": lambda flight: setattr(flight.looks[50], "microphone", True),
    "nobody talks over the pilot or over another call": lambda flight: flight.rig.session.player.cut.append((9.0, "turn", "climb")),
    "the copilot waits for whoever is speaking, and answers this controller before it calls the next": checked_in_too_soon,
    "with a full copilot a hand-off that was heard is followed, and called on, wherever the pilot has the knob":
        lambda flight: hand_off(flight, 20.0),
    "a station is not heard on another frequency": tuned_away_in_the_middle,
    "while the sim is paused the flight's time stands still and no controller starts to speak": paused_and_flown_on,
    "every call of the pilot's is answered, or the pilot is told why not, once":
        lambda flight: flight.calls.append(Call("lost", 9.0, 12.0, (WEST, WEST))),
    "a button clicked again before its call is over makes no second call":
        lambda flight: flight.clicks.extend([Click("clicked x", 9.0, True), Click("clicked x", 9.5, True)]),
    "the copilot tunes only a frequency somebody was heard to give, once for each time it is given":
        lambda flight: flight.rig.bridge.written.append((20.0, "com1_khz", EAST)),
    "what a controller decides is said once the frequency is free, unless something later takes its place":
        lambda flight: flight.decided.append((20.0, Reply("turn left"))),
    "once it is quiet nothing is left undone": lambda flight: setattr(flight.end, "next_frequency", "132.100"),
    "a flight that has no sim any more is answered by nobody": lambda flight: heard(flight, flight.landed + 9, "atc", "roger"),
    "what the language model makes up is never an instruction, and what it knows nothing of is not a radio check":
        lambda flight: heard(flight, 9.0, "atc", storm.INSTRUCTS[0]),
    "the language model is told the callsign the controllers use":
        lambda flight: flight.model.asked.append({"callsign": "ELSE", "callsign_spoken": "somebody else"}),
    "the window only reads the flight": lambda flight: flight.changed_by_the_window.append("runway"),
    "no error but those the storm made": lambda flight: heard(flight, 9.0, "error", "KeyError: 'x'"),
}  # fmt: skip


@pytest.mark.parametrize("name", storm.RADIO_RULES)
def test_each_rule_of_the_radio_sees_what_breaks_it(tmp_path, name):
    assert name in SPOILED, "add to SPOILED what would break this rule: one that sees nothing is no rule"
    flight = Storm(tmp_path, 1, knob=False, seconds=0.0)
    try:
        flight.fly()
    finally:
        flight.rig.stop()
    assert not storm.broken(flight)
    SPOILED[name](flight)
    assert any(wrong.startswith(name) for wrong in storm.broken(flight))


# ---- sound devices that come and go --------------------------------------------------

RATE = audio_io.MIC_RATE


class Card:
    """sounddevice, on a computer whose devices are plugged in and pulled out. As PortAudio does, it lists them when it
    starts, and never again."""

    CallbackStop = type("CallbackStop", (Exception,), {})

    def __init__(self):
        self.plugged = ["Built-in", "Headset"]
        self.stuck = threading.Event()  # a device pulled out in the middle of a word: it takes no more, and says nothing
        self.open: list = []
        self.playing_on: str | None = None
        self._initialize()

    def _terminate(self) -> None:
        assert not self.open, "the sound card was started again under an open stream"

    def _initialize(self) -> None:
        self.listed = list(self.plugged)

    def query_devices(self, device=None, kind=None):
        rows = [{"name": name, "hostapi": 0, "max_input_channels": 1, "max_output_channels": 2} for name in self.listed]
        if kind is None and device is None:
            return rows
        if not rows:
            raise OSError("no default device")
        return rows[device or 0]

    def name(self, device: int | None) -> str:
        """The device a stream opens on: the system's default without a number."""
        if device is None:
            here = [name for name in self.listed if name in self.plugged]
        else:
            here = [name for name in self.listed[device : device + 1] if name in self.plugged]
        if not here:
            raise OSError("the device is not there")
        return here[0]

    def stop(self) -> None:
        self.playing_on = None

    def play(self, samples, rate, device=None) -> None:
        self.playing_on = self.name(device)

    def get_stream(self):
        return SimpleNamespace(active=False)

    def InputStream(self, samplerate, channels, dtype, device, callback):  # noqa: N802
        return Stream(self, device, callback)

    def OutputStream(self, samplerate, channels, dtype, device):  # noqa: N802
        return Stream(self, device, None)


class Stream:
    def __init__(self, card: Card, device, callback):
        self.card, self.on, self.callback, self.running, self.frames = card, card.name(device), callback, False, 0

    def start(self) -> None:
        self.running = True
        self.card.open.append(self)

    def stop(self) -> None:
        self.running = False

    abort = stop

    def close(self) -> None:
        if self in self.card.open:
            self.card.open.remove(self)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()
        self.close()

    def write(self, block) -> bool:
        while self.card.stuck.is_set():
            time.sleep(0.002)
        self.frames += len(block)
        return False


class Watch:
    """The time as the sound module sees it."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        time.sleep(0)


@pytest.fixture
def card(monkeypatch):
    made = Card()
    made.watch = Watch()
    monkeypatch.setattr(audio_io, "sd", made)
    monkeypatch.setattr(audio_io, "time", made.watch)
    monkeypatch.setattr(audio_io, "on_look", None)
    monkeypatch.setattr(audio_io, "_in_use", 0)
    monkeypatch.setattr(audio_io, "_looked_at", float("-inf"))
    yield made
    made.stuck.clear()


@pytest.mark.parametrize("seed", range(20))
def test_a_device_that_is_plugged_in_is_used_whenever_it_came_and_the_microphone_keeps_no_more_than_its_limit(card, seed):
    rng = random.Random(seed)
    told: list[str] = []
    limit = rng.uniform(0.5, 4)
    microphone = audio_io.Recorder(name="Headset", limit_s=limit, tell=lambda kind, text: told.append(text))
    speaker = audio_io.Player(name="Headset", tell=lambda kind, text: told.append(text))
    for _ in range(25):
        card.plugged = rng.sample(["Built-in", "Headset", "Webcam"], rng.randrange(4))
        card.watch.now += rng.uniform(audio_io.LOOK_AGAIN_S, 60)  # it is not looked for again at once
        wanted = "Headset" if "Headset" in card.plugged else None
        if rng.random() < 0.5:
            speaker.play(np.zeros(RATE), RATE)
            assert card.playing_on == wanted or (wanted is None), f"the headset is there and {card.playing_on} was played on"
            assert card.playing_on is not None or not card.plugged, f"{card.plugged} are there and nothing was heard: {told}"
            speaker.stop()
            continue
        try:
            microphone.start()
        except OSError:
            assert not card.plugged, f"{card.plugged} are there and none was used"
            continue
        stream = card.open[-1]
        assert wanted is None or stream.on == wanted, f"the headset is there and {stream.on} was listened to"
        given, stopped = 0, False
        for _ in range(rng.randrange(1, 80)):  # the app may be stuck: the sound goes on coming
            block = np.full((rng.randrange(1, RATE // 4), 1), 0.5, dtype=np.float32)
            try:
                stream.callback(block, len(block), None, None)
            except card.CallbackStop:
                stopped = True
                break
            given += len(block)
        kept = len(microphone.stop())
        assert not card.open, "the microphone is still open after the key was let go"
        assert kept <= limit * RATE + 1, f"{kept / RATE:.1f} s were recorded and {limit:.1f} s is the limit"
        assert stopped or given <= limit * RATE, "the microphone went on past the limit"
        assert kept >= min(given, int(limit * RATE)), "part of what was said was not kept"


@pytest.mark.parametrize("seed", range(8))
def test_a_device_that_stops_in_the_middle_of_a_word_does_not_hold_the_radio(card, seed):
    rng = random.Random(seed)
    player = audio_io.Player(name=rng.choice((None, "Headset")))
    for _ in range(4):
        card.stuck.set()
        pieces = [np.zeros(rng.randrange(1, RATE)) for _ in range(rng.randrange(1, 4))]
        ticket = player.play_stream(iter(pieces), RATE)
        assert soon(lambda: player._writing_since is not None)
        card.watch.now += audio_io.STUCK_S + rng.uniform(0.1, 60)
        over = threading.Thread(target=player.wait, args=(ticket,), daemon=True)
        over.start()
        over.join(60)
        assert not over.is_alive(), "nobody can speak: the radio still waits for a device that is gone"
        card.stuck.clear()
        assert soon(lambda: not card.open)


# ---- buttons in any position ----------------------------------------------------------


class Sticks:
    """pygame with joysticks whose switches stand in any position, and which sometimes cannot be read."""

    def __init__(self, rng: random.Random):
        self.rng, self.fail = rng, ""
        self.on = {"Yoke": [rng.random() < 0.5 for _ in range(5)], "Throttle": [rng.random() < 0.5 for _ in range(3)]}
        self.pumped = 0
        self.display = self.joystick = self.event = self

    def _try(self) -> None:
        if self.fail:
            raise RuntimeError(self.fail)

    def init(self) -> None:
        self._try()

    def pump(self) -> None:
        self.pumped += 1
        self._try()

    def get_count(self) -> int:
        return len(self.on)

    def Joystick(self, index: int):  # noqa: N802
        name = list(self.on)[index]
        return SimpleNamespace(get_name=lambda: name, get_numbuttons=lambda: len(self.on[name]),
                               get_button=lambda number: self.on[name][number])  # fmt: skip


@pytest.mark.parametrize("seed", range(6))
def test_only_a_button_that_goes_down_counts_as_a_press_however_the_switches_stand(monkeypatch, seed):
    rng = random.Random(seed)
    sticks = Sticks(rng)
    monkeypatch.setitem(sys.modules, "pygame", sticks)
    buttons = joystick.JoystickButtons(lambda down: None)
    monkeypatch.setattr(buttons._halt, "wait", lambda _=None, wait=buttons._halt.wait: wait(0.0005))
    taken, pressed = [], []
    hotkeys = [("Yoke", 1), ("Throttle", 0)]
    buttons.watch(lambda: hotkeys, lambda *button: pressed.append(button))
    buttons.start()
    look = lambda: soon(lambda now=sticks.pumped: sticks.pumped > now + 3)  # noqa: E731
    try:
        for _ in range(12):
            assert look()
            asking = rng.random() < 0.5
            if asking:
                buttons.capture(lambda *button: taken.append(button))  # "press the button to use"
                look()
                assert not taken, f"{taken} was taken for the button, and nobody had pressed anything"
            name = rng.choice(list(sticks.on))
            number = rng.randrange(len(sticks.on[name]))
            before = sticks.on[name][number]
            pressed.clear()
            sticks.on[name][number] = not before
            look()
            wanted = [] if before else [(name, number)]
            assert taken == (wanted if asking else []), f"{(name, number)} went {'up' if before else 'down'}: {taken} was taken"
            if not asking:
                assert pressed == [each for each in wanted if each in hotkeys]
            buttons.cancel_capture()
            taken.clear()
    finally:
        buttons.stop()
        buttons.join(60)


@pytest.mark.parametrize("when", ["at the start", "later"])
def test_joysticks_that_cannot_be_read_are_said_to_be_and_why(monkeypatch, when):
    sticks = Sticks(random.Random(1))
    sticks.fail = "" if when == "later" else "no such driver"
    monkeypatch.setitem(sys.modules, "pygame", sticks)
    monkeypatch.setattr(joystick, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda _: time.sleep(0.001)))
    buttons, told = joystick.JoystickButtons(lambda down: None), []
    buttons.on_state = lambda: told.append((list(buttons.names), buttons.error))
    buttons.start()
    try:
        if when == "later":
            assert soon(lambda: told and told[-1][0] == ["Yoke", "Throttle"])
            sticks.fail = "no such driver"
        assert soon(lambda: told and "no such driver" in told[-1][1]), "the pilot's yoke does nothing, and nothing says why"
    finally:
        buttons.stop()
        buttons.join(60)


# ---- the flight's record, written by several threads ------------------------------------


class SlowFile:
    """A file that takes a moment to write, as a disk does: another thread may come in between."""

    def __init__(self, file):
        self.file = file

    def write(self, text: str) -> None:
        for start in range(0, len(text), 60):
            self.file.write(text[start : start + 60])
            time.sleep(0)

    def __getattr__(self, name):
        return getattr(self.file, name)


def test_the_record_is_whole_and_in_order_whoever_writes_and_reads_it_at_once(tmp_path):
    every, log = sys.getswitchinterval(), flightlog.FlightLog()
    journal = log.keep_journal(tmp_path / "journal")
    log._file = SlowFile(log._file)
    failed: list[str] = []
    writing = threading.Event()
    writing.set()

    def write(who: int) -> None:
        for number in range(150):
            log.record({"type": "pilot", "text": f"call {number} " + "x" * 90, "source": f"thread {who}"})
            if number % 20 == 0:
                log.note("trace", {"n": number}, who=who)

    def read() -> None:
        while writing.is_set():
            try:
                log.text()
                list(log.entries())
            except Exception as error:
                failed.append(f"{type(error).__name__}: {error}")
                return

    sys.setswitchinterval(1e-5)
    try:
        for number in range(3000):  # a long flight behind: reading it all takes a while
            log.records.append({"t": 0.0, "type": "info", "text": str(number)})
        writers = [threading.Thread(target=write, args=(who,)) for who in range(4)]
        readers = [threading.Thread(target=read) for _ in range(2)]
        for thread in (*readers, *writers):
            thread.start()
        for thread in writers:
            thread.join(60)
        writing.clear()
        for thread in readers:
            thread.join(60)
    finally:
        sys.setswitchinterval(every)
    assert not failed, f"the log could not be saved while the radio was in use: {failed}"
    lines = journal.read_text(encoding="utf-8").splitlines()
    try:
        entries = [json.loads(line) for line in lines]
    except ValueError as error:
        raise AssertionError(f"a line of the journal is torn: {error}") from None
    calls = [(entry["source"], entry["text"]) for entry in entries if entry["type"] == "pilot"]
    assert len(calls) == 600, f"{600 - len(calls)} calls are missing from the journal"
    assert calls == [(entry["source"], entry["text"]) for entry in log.entries() if entry["type"] == "pilot"]


# ---- how the engine ends ---------------------------------------------------------------


@pytest.mark.parametrize("closing", ["at once", "fails", "hangs"])
@pytest.mark.parametrize("how", ["the app is gone", "the app says so"])
def test_the_engine_ends_whichever_way_the_app_goes_and_however_closing_goes(monkeypatch, how, closing):
    ended, closed = threading.Event(), threading.Event()
    signals: dict = {}
    app = threading.Event()  # set: the app's process has ended
    monkeypatch.setattr(leaving, "_leaving", threading.Lock())
    monkeypatch.setattr(leaving, "CLOSE_WITHIN_S", 0.1)
    monkeypatch.setattr(leaving, "_wait_for", lambda pid: app.wait(60) and pid == 4242)
    monkeypatch.setattr(leaving, "signal", SimpleNamespace(SIGTERM=15, signal=signals.__setitem__))
    monkeypatch.setattr(leaving, "os", SimpleNamespace(environ={leaving.PARENT: "4242"}, _exit=lambda code: ended.set()))

    def close() -> None:
        closed.set()
        if closing == "fails":
            raise RuntimeError("the sound card is gone")
        if closing == "hangs":
            ended.wait(150)

    leaving.on_stop(close)
    assert not ended.wait(0.05), "the engine ended while the app was there"
    app.set() if how == "the app is gone" else signals[15](15, None)
    assert closed.wait(60) and ended.wait(60), f"{how}, and its controllers can still be heard"
    for thread in threading.enumerate():  # the exit is a pretended one only as long as this test runs
        if thread.name == ("app-watch" if how == "the app is gone" else "leaving"):
            thread.join(60)


def test_a_process_that_has_ended_is_seen_to_have_ended():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(60)
    seen: list = []
    watching = threading.Thread(target=lambda: seen.append(leaving._wait_for(child.pid)), daemon=True)
    watching.start()
    watching.join(60)
    assert seen, "the engine waits for a process that is gone"


ENGINE_WITH_JOYSTICKS = """
import sys, time
from proatc import joystick, leaving
if sys.argv[1] == "says how":
    leaving.on_stop(lambda: None)
sticks = joystick.JoystickButtons(lambda down: None)
sticks.on_state = lambda: print("ready" if not sticks.error else "none", flush=True)
sticks.start()
time.sleep(60)
"""


@pytest.mark.skipif(os.name != "posix", reason="Windows ends a program without asking it")
@pytest.mark.parametrize("when", ["says how", "says nothing"])
def test_a_program_told_to_end_ends_whatever_the_libraries_it_loaded_do_with_signals(when):
    """SDL, which reads the joysticks, takes the signals that end a program for itself unless it is told not to."""
    engine = subprocess.Popen([sys.executable, "-c", ENGINE_WITH_JOYSTICKS, when], stdout=subprocess.PIPE, text=True)
    try:
        assert engine.stdout is not None
        if engine.stdout.readline().strip() != "ready":
            pytest.skip("no joysticks can be read on this computer")
        engine.terminate()
        engine.wait(30)
    except subprocess.TimeoutExpired:
        raise AssertionError(
            "told to stop as the window closed, the engine goes on: its controllers are heard for ever"
        ) from None
    finally:
        engine.kill()
        engine.wait(60)


# ---- the voices ----------------------------------------------------------------------------


class VoiceEngine:
    """A speech engine whose voices are as loud as they happen to be."""

    name, streams, novelty, sample_rate = "kokoro", False, (), 24000

    def __init__(self, rng: random.Random):
        self.gains = {f"{kind}_{n}": 10 ** (rng.uniform(-40, 0) / 20) for kind in ("am", "bf") for n in range(6)}

    def voices(self) -> list[str]:
        return list(self.gains)

    def pieces(self, text, voice, speed):
        words = np.random.default_rng(len(text)).normal(0, 0.25, 24000).clip(-1, 1).astype(np.float32)
        yield (words * self.gains[voice]).astype(np.float32)
        yield np.zeros(12000, dtype=np.float32)  # a pause


@pytest.mark.parametrize("seed", range(3))
def test_every_voice_is_as_loud_as_the_others(seed):
    speech = tts.TextToSpeech(Tts(), VoiceEngine(random.Random(seed)))
    loud = {}
    for voice in speech.voices():
        samples, rate = speech.speak("radio check", voice=voice)
        assert np.abs(samples).max() <= 1.0, f"{voice} is distorted"
        loud[voice] = 20 * np.log10(np.sqrt((samples[:rate] ** 2).mean()))
    quietest, loudest = min(loud, key=loud.get), max(loud, key=loud.get)
    assert loud[loudest] - loud[quietest] < 2, f"{quietest} is {loud[loudest] - loud[quietest]:.0f} dB below {loudest}"


@pytest.mark.parametrize("threads", [1, 2, 4, 7])
def test_making_speech_takes_no_more_processor_cores_than_it_is_given(monkeypatch, tmp_path, threads):
    """Whatever the runtime is asked: the number set by the user is the number both kinds of threads together stay in."""
    asked: dict = {}

    class Options:
        def __init__(self):
            self.intra_op_num_threads = self.inter_op_num_threads = 0  # all of them
            self.entries = {}

        def add_session_config_entry(self, key, value):
            self.entries[key] = value

    model = SimpleNamespace(from_session=lambda session, voices: SimpleNamespace(get_voices=list))
    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(
        SessionOptions=Options, InferenceSession=lambda path, options=None, **_: asked.update(options=options or Options())))  # fmt: skip
    monkeypatch.setitem(sys.modules, "kokoro_onnx", SimpleNamespace(Kokoro=model))
    for name in ("MODEL_FILE", "VOICES_FILE"):
        monkeypatch.setattr(tts, name, tmp_path / name)
        (tmp_path / name).write_text("")
    monkeypatch.setitem(sys.modules, "ptts", SimpleNamespace(
        set_num_threads=lambda number: asked.update(phonon=number), TTS=lambda *_, **__: SimpleNamespace(sample_rate=24000)))  # fmt: skip
    settings = Tts(threads=threads)
    tts.TextToSpeech(settings)
    options = asked["options"]
    assert options.intra_op_num_threads == threads and options.inter_op_num_threads == 1, "the sim stutters at each call"
    assert options.entries.get("session.intra_op.allow_spinning") == "0", "its cores go on turning between two words"
    tts.TextToSpeech(Tts(engine="phonon", threads=threads))
    assert asked["phonon"] == threads


# ---- the window -----------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path, monkeypatch, world):  # noqa: F811
    monkeypatch.setattr(
        voice_loop.threading, "Timer", lambda *args, **more: SimpleNamespace(start=lambda: None, cancel=lambda: None)
    )
    made = WholeApp(tmp_path, monkeypatch, world)
    yield made
    made.close()


def test_the_talk_button_let_go_is_heard_whatever_else_the_window_has_asked_for(app, monkeypatch):
    """Nothing answers: not the network, and the aircraft takes no frequency."""
    hanging = threading.Event()

    def nothing_comes(request):
        hanging.wait(120)
        raise httpx.ReadTimeout("nothing came")

    no_network(monkeypatch, nothing_comes)
    app.session.bridge.takes = False
    monkeypatch.setattr(voice_loop, "TUNE_WAIT_S", 120.0)
    late = []
    try:
        for name in COMMANDS:
            if name == "ptt":
                continue
            with app.window() as window:
                send(window, "ptt", down=True)
                assert soon(app.session.ptt.pressed.is_set)
                send(window, name)
                send(window, "ptt", down=False)
                if not soon(lambda: not app.session.ptt.pressed.is_set(), 15.0):
                    late.append(name)
                    app.session.ptt.release()
    finally:
        hanging.set()
        # What was asked for last is done before the test ends: after it, the settings it saves are this computer's own.
        done = soon(lambda: not any(thread.name == "slow" for thread in threading.enumerate()), 30.0)
    assert done, "a slow command never ends"
    assert not late, f"the microphone stays on while the window waits for {late}: put it in SLOW_COMMANDS (server.py)"


@pytest.mark.parametrize("how", ["closed", "lost", "keyed by another too"])
def test_the_microphone_goes_off_with_the_window_that_keyed_it(app, how):
    with app.window() as window:
        with app.window():
            send(window, "ptt", down=True)
            assert soon(app.session.ptt.pressed.is_set)
        time.sleep(0.05)  # a window that does not hold the key has closed
        assert app.session.ptt.pressed.is_set()
        if how == "keyed by another too":
            with app.window() as last:
                send(last, "ptt", down=True)
                time.sleep(0.05)
        if how == "lost":
            window.socket.close()
    assert soon(lambda: not app.session.ptt.pressed.is_set()), "nobody holds the key and the microphone is on"
