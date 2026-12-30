"""Keys, buttons, microphone and speakers, used in any order: what a pilot does with their hands and hears with their ears.

Each test makes up many runs of ordinary events (a key down, a key let go in another shape, a headset pulled out, a recording
begun in the middle) and holds the engine to what must be true after every one of them. The sound card is made up: nothing is
played and nothing is recorded."""

import itertools
import random
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from pynput.keyboard import Key, KeyCode

from proatc import audio_io, hotkeys, ptt, soundcheck
from proatc.config import Radio, Tts
from proatc.hotkeys import CHANGED_S, NAMES, RECORD_S, RESERVED, Hotkeys
from proatc.tts import FALLBACK, NOVELTY, TextToSpeech, level

# ---- the talk key ------------------------------------------------------------------------------------------------------

V_SHAPES = [KeyCode(vk=0x56, char=char) for char in ("v", "V", "\x16")]  # alone, with Shift, with Ctrl
TALK_KEYS = {"ctrl_r": [Key.ctrl_r], "f13": [Key.f13], "v": V_SHAPES, "none": []}
OTHER_KEYS = [Key.shift, Key.ctrl_l, Key.space, KeyCode(vk=0x42, char="b"), KeyCode(vk=0x31, char="1"), None]


def test_the_microphone_is_open_exactly_while_the_pilot_talks():
    """However the key is let go (with Shift down it is another character), changed or doubled by the window's button."""
    for seed in range(400):
        rng = random.Random(seed)
        heard: list[str] = []
        name = rng.choice(list(TALK_KEYS))
        talk = ptt.PushToTalk(
            name, on_down=lambda heard=heard: heard.append("down"), on_up=lambda heard=heard: heard.append("up")
        )
        steps, on, held = [], False, False
        for _ in range(40):
            what = rng.choice(("down", "up", "down", "up", "other", "button", "button up", "another key"))
            steps.append(what)
            if what in ("down", "up") and TALK_KEYS[name]:
                shape = rng.choice(TALK_KEYS[name][:2] if what == "down" else TALK_KEYS[name])
                (talk._on_press if what == "down" else talk._on_release)(shape)
                if what == "down":
                    on = held = True
                elif held or shape in TALK_KEYS[name][:2]:
                    on = held = False
            elif what == "other":
                key = rng.choice(OTHER_KEYS)
                rng.choice((talk._on_press, talk._on_release))(key)
            elif what in ("button", "button up"):
                on = what == "button"
                talk.press() if on else talk.release()
            elif what == "another key":
                name = rng.choice(list(TALK_KEYS))
                talk.set_key(name)
                on, held = on and not held, False
            assert talk.pressed.is_set() == on, f"talking is {not on} where the pilot meant {on}: {name}, after {steps}"
            assert talk.released.is_set() != on
            assert all(one != other for one, other in itertools.pairwise(["up", *heard])), f"{heard} after {steps}"
            assert talk.presses == heard.count("down")


# ---- calls on keys -----------------------------------------------------------------------------------------------------

LETTERS = [KeyCode(vk=ord(char), char=char.lower()) for char in "ABGN123"]
KEYS = [*LETTERS, Key.f5, Key.space, KeyCode(vk=0x61, char="1")]
HELD = [Key.ctrl_l, Key.shift, Key.alt_l]
FAMILY = {Key.ctrl_l: "ctrl", Key.shift: "shift", Key.alt_l: "alt"}
TALK, BUTTON = Key.ctrl_r, ("Yoke", 0)
LABELS = ("Request taxi", "Say again", "Radio check", "Read back", "Request climb", "Divert to EGXX", "Request direct ALPHA")


class Pilot:
    """Hotkeys with a clock of their own. What they do, say and keep is noted."""

    def __init__(self) -> None:
        self.now, self.open = 100.0, False
        self.done: list = []
        self.told: list[str] = []
        self.kept: list[dict] = []
        self.keys = Hotkeys(
            act=lambda action, what: self.done.append((action, what)), save=self.keep, tell=self.told.append,
            talk_key=lambda key: key == TALK, talk_button=lambda: BUTTON, talking=lambda: self.open,
            still_down=lambda key: True, clock=lambda: self.now, system="win32",
        )  # fmt: skip

    def keep(self, entries: list[dict]) -> None:
        assert hotkeys.valid(entries), f"kept in a form that the next start does not read: {entries}"
        self.kept = entries
        self.keys.use(entries)

    def press(self, on: tuple | str, repeated: int = 0) -> None:
        """A press of a joystick button ("button") or of a key with others held, as the system reports it."""
        self.now += 1
        if isinstance(on, str):
            device, number = on.split("/")
            if self.keys.recording:
                self.keys.button_recorded(device, int(number))
            else:
                self.keys.button_down(device, int(number))
        else:
            *held, key = on
            for one in held:
                self.keys.key_down(one)
            for _ in range(1 + repeated):  # a key held down is reported again and again
                self.keys.key_down(key)
                self.now += 0.03
            for one in reversed(on):
                self.keys.key_up(one)
        self.keys.drain()


def some_press(rng: random.Random) -> tuple | str:
    if rng.random() < 0.3:
        return rng.choice(("Yoke/3", "Yoke/4", "Throttle/3"))
    on = (*rng.sample(HELD, rng.choice((0, 0, 1, 2))), rng.choice(KEYS))
    return some_press(rng) if as_kept(on) in RESERVED else on


def some_calls(rng: random.Random) -> list[dict]:
    calls = [{"label": label, "text": label, "intent": {"intent": label}} for label in rng.sample(LABELS, rng.randint(0, 6))]
    for call in calls:
        if rng.random() < 0.15:
            call["needs"] = "destination"
    if calls:
        calls[0]["primary"] = True
    return calls


def test_a_press_does_what_was_recorded_on_it_once_and_nothing_else():
    for seed in range(250):
        rng, pilot = random.Random(seed), Pilot()
        mapped: dict[str, tuple] = {}  # as it is kept -> (the press, what it does)
        calls: list[dict] = []
        before: list[dict] = []
        changed, frequency = float("-inf"), None
        for _ in range(30):
            what = rng.random()
            pilot.done.clear()
            pilot.told.clear()
            if what < 0.3:  # record
                action, on = rng.choice(list(NAMES)), some_press(rng)
                pilot.keys.record(action)
                pilot.press(on)
                assert pilot.keys.recording is None and not pilot.done, "the press that is recorded is a call too"
                mapped[as_kept(on)] = (on, action)
                kept_now = {entry["on"]: entry["action"] for entry in pilot.kept}
                assert kept_now == {one: does for one, (_, does) in mapped.items()} and len(kept_now) == len(pilot.kept)
            elif what < 0.35:  # nothing pressed, or a key that cannot be one
                kept = list(pilot.kept)
                pilot.keys.record(rng.choice(list(NAMES)))
                if rng.random() < 0.5:
                    pilot.press(rng.choice(((Key.esc,), (TALK, LETTERS[0]), (Key.ctrl_l, Key.shift, LETTERS[1]))))
                else:
                    pilot.now += RECORD_S
                    pilot.keys.time_out()
                assert pilot.keys.recording is None and pilot.kept == kept, "a recording that was given up changed something"
            elif what < 0.45 and mapped:
                gone = rng.choice(list(mapped))
                del mapped[gone]
                pilot.keys.remove(gone)
                assert len(pilot.kept) == len(mapped)
            elif what < 0.6:  # the calls on the screen change
                new = some_calls(rng)
                if [call["label"] for call in new] != [call["label"] for call in calls]:
                    before, changed = calls, pilot.now
                calls, frequency = new, rng.choice((None, "118.500"))
                pilot.keys.shown(calls, frequency)
                pilot.now += rng.choice((0, 5))
            else:
                on = rng.choice([one for one, _ in mapped.values()] * 3 + [some_press(rng)])
                action = mapped.get(as_kept(on), (None, None))[1]
                pilot.open, pilot.keys.typing = rng.random() < 0.1, rng.random() < 0.1
                silent = pilot.open or (pilot.keys.typing and not isinstance(on, str) and on[-1] is not Key.f5)
                pilot.press(on, repeated=rng.choice((0, 5)))
                pilot.open = pilot.keys.typing = False
                if action is None or silent:
                    assert not pilot.done and not pilot.told, f"{on} did {pilot.done or pilot.told}, and is mapped to {action}"
                    continue
                assert len(pilot.done) + len(pilot.told) == 1, f"one press of {action}: {pilot.done}, {pilot.told}"
                for did, given in pilot.done:
                    right_call(did, given, action, calls, before if pilot.now - changed < CHANGED_S else None, frequency)
                if not pilot.done:
                    assert why_not(action, calls, pilot.now - changed < CHANGED_S + 2, frequency), (
                        f"{NAMES[action]!r} is a call that can be made, and the pilot was told {pilot.told}"
                    )


def as_kept(on: tuple | str) -> str:
    if isinstance(on, str):
        device, number = on.split("/")
        return f"button:{number}:{device}"
    named = hotkeys.key_name(on[-1], "win32")
    assert named is not None
    families = [name for name in hotkeys.MODIFIERS if name in {FAMILY[held] for held in on[:-1]}]
    return f"key:{','.join(families)}:{named[0]}"


def matching(action: str, calls: list[dict]) -> list[dict]:
    """The calls an action may stand for."""
    if action == "next":
        return [call for call in calls if call.get("primary")]
    if action.startswith("place:"):
        return calls[int(action[6:]) - 1 : int(action[6:])]
    return [
        call for label in hotkeys.LABELS.get(action, ()) for call in calls
        if call["label"] == label or (label.endswith("*") and call["label"].startswith(label[:-1]))
    ]  # fmt: skip


def right_call(did: str, given: object, action: str, calls: list, before: list | None, frequency: str | None) -> None:
    assert did == action
    if action in ("what_next", "explain", "copilot"):  # no radio call
        assert given is None
    elif action == "tune":
        assert given == frequency
    else:
        assert isinstance(given, dict) and given in matching(action, calls), f"{NAMES[action]!r} sent {given}, of {calls}"
        assert not given.get("needs"), "a call that names no place was sent"
        if before is not None and action.startswith(("place:", "next")) and matching(action, before):
            assert matching(action, before)[0]["label"] == given["label"], "the pilot saw another call there a moment ago"


def why_not(action: str, calls: list[dict], just_changed: bool, frequency: str | None) -> bool:
    if action in ("what_next", "explain", "copilot"):  # no radio call
        return False
    if action == "tune":
        return not frequency
    fits = matching(action, calls)
    return not fits or bool(fits[0].get("needs")) or (just_changed and action.startswith(("place:", "next")))


def test_a_recording_that_changes_nothing_says_why():
    for on in RESERVED:
        assert RESERVED[on]
    for on, why in (
        ((Key.ctrl_l, Key.shift, LETTERS[1]), "radio bar"),
        ((TALK, LETTERS[0]), "push-to-talk"),
        ("Yoke/0", "push-to-talk"),
    ):
        pilot = Pilot()
        pilot.keys.record("next")
        pilot.press(on)
        assert not pilot.kept and why in pilot.keys.view()["note"], pilot.keys.view()


# ---- the sound card ------------------------------------------------------------------------------------------------------


class Gone(Exception):
    pass


class Card:
    """PortAudio as it behaves: devices are listed when it starts, by number; one that has gone fails when it is used; and
    starting it again ends every stream there is."""

    CallbackStop = type("CallbackStop", (Exception,), {})

    def __init__(self) -> None:
        self.plugged = {"output": ["Speakers"], "input": ["Built-in microphone"]}  # what is there; the first is the default
        self.listed = {kind: list(names) for kind, names in self.plugged.items()}
        self.streams: set = set()
        self.played: list[tuple[str, int]] = []  # (device, how many samples)
        self.cut: list[str] = []  # streams ended by starting PortAudio again
        self.microphone: list = []
        card = self

        class OutputStream:
            def __init__(self, samplerate, channels, dtype, device) -> None:
                self.name = card.find("output", device)

            def __enter__(self):
                card.streams.add(self)
                return self

            def __exit__(self, *_):
                card.streams.discard(self)

            def write(self, block):
                card.find("output", self.name)
                card.played.append((self.name, len(block)))
                return False

            def abort(self):
                pass

        class InputStream:
            def __init__(self, samplerate, channels, dtype, device, callback) -> None:
                self.name, self.callback, self.running = card.find("input", device), callback, False
                card.streams.add(self)
                card.microphone.append(self)

            def start(self):
                card.find("input", self.name)
                self.running = True

            def stop(self):
                self.running = False

            def close(self):
                self.running = False
                card.streams.discard(self)

            def hear(self, samples: np.ndarray) -> None:
                if self.running:
                    try:
                        self.callback(samples.reshape(-1, 1), len(samples), None, None)
                    except card.CallbackStop:
                        self.running = False

        self.OutputStream, self.InputStream = OutputStream, InputStream

    def find(self, kind: str, device: int | str | None) -> str:
        """The device's name; an error when it has gone."""
        names = self.listed[kind]
        name = (
            device if isinstance(device, str) else (names[0] if names else "") if device is None else self.numbered(kind, device)
        )
        if name not in self.plugged[kind]:
            raise Gone(f"device {device} is unavailable")
        return name

    def numbered(self, kind: str, number: int) -> str:
        every = [name for names in self.listed.values() for name in names]
        assert every[number] in self.listed[kind], f"{every[number]} is no {kind} device"
        return every[number]

    def query_devices(self, device=None, kind=None):
        rows = [
            {"name": name, "hostapi": 0, "max_output_channels": 2 * (of == "output"), "max_input_channels": int(of == "input")}
            for of, names in self.listed.items() for name in names
        ]  # fmt: skip
        if kind is None:
            return rows
        if not self.listed[kind]:
            raise Gone("no default device")
        return {"name": self.listed[kind][0], "hostapi": 0} if device is None else rows[device]

    def play(self, samples, rate, device=None):
        self.played.append((self.find("output", device), len(samples)))

    def stop(self):
        pass

    def get_stream(self):
        return SimpleNamespace(active=False)

    def _terminate(self):
        self.cut += [stream.name for stream in self.streams]

    def _initialize(self):
        self.listed = {kind: list(names) for kind, names in self.plugged.items()}


@pytest.fixture
def card(monkeypatch):
    made = Card()
    monkeypatch.setattr(audio_io, "sd", made)
    monkeypatch.setattr(audio_io, "LOOK_AGAIN_S", 0.0)
    monkeypatch.setattr(audio_io, "on_look", None)
    assert audio_io._in_use == 0, "another test left a stream open"
    yield made
    assert audio_io._in_use == 0, "a stream is counted as open for ever: a device plugged in later is never found"
    assert not made.streams, "a stream was left open"


RATE = 80000
CLOCK_STEP_S = time.get_clock_info("monotonic").resolution  # 16 ms on Windows: a wait can end that much early
HEADSET = "Headset"


def finished(player: audio_io.Player, ticket: int) -> bool:
    until = time.monotonic() + 30
    while threading.active_count() and any(thread.name == "speech" for thread in threading.enumerate()):
        assert time.monotonic() < until, "the voice never ends"
        time.sleep(0.002)
    return player.wait(ticket)


@pytest.mark.parametrize("streamed", [False, True], ids=["whole", "in pieces"])
def test_a_transmission_is_heard_on_the_device_chosen_or_on_the_one_there_is(card, streamed):
    """The headset is pulled out and put back in any order. What is said is always heard where it can be, the pilot is told
    once when it moves and once when it is back, and with no device at all the radio goes on in silence."""
    for seed in range(15):
        rng, told = random.Random(seed), []
        card.plugged = {"output": ["Speakers", HEADSET], "input": ["Built-in microphone"]}
        card._initialize()
        card.played.clear()
        player = audio_io.Player(name=HEADSET, tell=lambda kind, text, told=told: told.append((kind, text)))
        was = HEADSET
        for _ in range(8):
            there = rng.choice((["Speakers", HEADSET], ["Speakers"], [HEADSET, "Speakers"], [HEADSET], []))
            card.plugged["output"] = list(there)
            card.played.clear()
            told.clear()
            samples = np.full(rng.choice((40, 900, 4000)), 0.1, dtype=np.float32)
            pieces = iter(np.array_split(samples, 3))
            began = time.perf_counter()
            ticket = player.play_stream(pieces, RATE) if streamed else player.play(samples, RATE)
            assert finished(player, ticket), "a transmission nobody cut off is said to have been"
            took = time.perf_counter() - began
            now = HEADSET if HEADSET in there else there[0] if there else ""
            assert now or took >= 0.8 * len(samples) / RATE - CLOCK_STEP_S, (
                "with nothing to play on, the next call begins in the middle of this one"
            )
            assert {device for device, _ in card.played} == ({now} if now else set()), f"{there}: played on {card.played}"
            assert not now or sum(count for _, count in card.played) == len(samples), "a part of it was lost, or said twice"
            assert bool(told) == (now != was), f"from {was!r} to {now!r} the pilot was told {told}"
            assert len(told) <= 1 and all((kind == "error") == (not now) for kind, _ in told), told
            was = now
        assert not card.cut, "looking for devices ended a sound that was playing"


def test_a_transmission_cut_off_makes_way_for_the_next(card):
    for seed in range(30):
        rng, player = random.Random(seed), audio_io.Player()
        closed: list[int] = []

        def speech(number: int, closed=closed):
            try:
                while True:
                    yield np.zeros(200, dtype=np.float32)
                    time.sleep(0.001)
            finally:
                closed.append(number)

        last = player.play_stream(speech(0), RATE)
        for number in range(1, 4):
            if rng.random() < 0.3:
                player.stop()
                assert not player.playing and not player.wait(last), "it was cut off, and is said to have been heard"
            ticket = player.play_stream(speech(number), RATE)
            assert not player.wait(last), "the transmission before was cut off, and is said to have been heard"
            last = ticket
        assert player.wait(last, should_stop=lambda: True) is False and not player.playing
        finished(player, last)
        assert sorted(closed) == [0, 1, 2, 3], "a voice nobody hears goes on being made"


def test_a_recording_holds_what_was_said_while_the_key_was_down_and_nothing_else(card):
    for seed in range(60):
        rng = random.Random(seed)
        card.plugged = {"output": ["Speakers"], "input": ["Built-in microphone", HEADSET]}
        card._initialize()
        limit = rng.choice((None, 2000))
        recorder = audio_io.Recorder(limit_s=limit and limit / audio_io.MIC_RATE, name=rng.choice((None, HEADSET)))
        for turn in range(5):
            card.plugged["input"] = rng.choice((["Built-in microphone", HEADSET], ["Built-in microphone"], []))
            said = np.arange(rng.randint(0, 3000), dtype=np.float32) + 10000 * turn
            try:
                recorder.start()
            except Exception:
                assert not card.plugged["input"], "there is a microphone, and it was not used"
                assert not recorder.stop().size, "with no microphone something was recorded: what was said before"
                continue
            for piece in np.array_split(said, rng.randint(1, 5)):
                if piece.size:
                    card.microphone[-1].hear(piece)
            if rng.random() < 0.2:
                recorder.start()  # keyed again before the first was asked for
                said = said[:0]
            heard = recorder.stop()
            card.microphone[-1].hear(np.ones(50, dtype=np.float32))  # after the key was let go
            assert np.array_equal(heard, said[:limit]), f"{said.size} samples were said and {heard.size} heard"
            assert np.array_equal(recorder.stop(), heard), "asked for once more it is another recording"
    assert not card.cut


# ---- the voices --------------------------------------------------------------------------------------------------------


class Voices:
    """An engine whose sound says which voice made it, and at which rate."""

    streams, novelty = False, NOVELTY

    def __init__(self, name: str, rate: int, names: list[str]) -> None:
        self.name, self.sample_rate, self.names = name, rate, names

    def voices(self) -> list[str]:
        return self.names

    def pieces(self, text, voice, speed):
        assert voice in self.names, f"{self.name} has no voice {voice}"
        assert 0.5 < speed < 2.0
        yield np.full(self.sample_rate // 10, 0.1, dtype=np.float32)


ENGLISH = [f"{group}_{name}" for group in ("af", "am", "bf", "bm") for name in ("ada", "bea", "cyd")]


def test_every_controller_has_one_voice_that_the_engine_has_and_that_is_nobody_elses():
    for seed in range(200):
        rng = random.Random(seed)
        names = sorted({*rng.sample(ENGLISH, rng.randint(6, 12)), *FALLBACK["kokoro"].values(), *NOVELTY})
        settings = Tts(
            atis_voice=rng.choice([*names, "af_gone"]), pilot_voice=rng.choice([*names, "am_gone"]), voice=rng.choice(names)
        )
        tts = TextToSpeech(settings, backend=Voices("kokoro", 24000, names))
        for number in range(12):
            key, ident = f"tower:{number}", rng.choice(("EGXX", "KZZZ", None))
            chosen = tts.for_station(key, ident)
            assert chosen == tts.for_station(key, ident), "a controller changes voice from one call to the next"
            tts.speak("Someplace Tower", **chosen)
            if chosen:
                assert chosen["voice"] in names and chosen["voice"] not in NOVELTY
                assert chosen["voice"] not in (settings.atis_voice, settings.pilot_voice), "a controller sounds like the pilot"
        settings.vary_voices = False
        assert tts.for_station("tower:1", "EGXX") == {}


def test_loudness_is_evened_and_never_clipped():
    rng = np.random.default_rng(1)
    heard = []
    for gain in (0.003, 0.05, 0.4, 1.0):
        speech = np.concatenate([np.zeros(4800), gain * rng.uniform(-1, 1, 24000), np.zeros(4800)]).astype(np.float32)
        made = level(speech)
        assert made.size == speech.size and np.abs(made).max() <= 0.951
        heard.append(float(np.sqrt((made[4800:28800].astype(np.float64) ** 2).mean())))
    assert max(heard) / min(heard) < 1.2, f"the same words are heard as loud as {heard}"
    assert not level(np.zeros(9600, dtype=np.float32)).any()


# ---- the sound check ---------------------------------------------------------------------------------------------------


def measured(rng: random.Random) -> dict:
    """What a sound card and a voice engine may do, right or wrong."""
    failed = rng.choice(("", "", "", "PortAudioError: gone"))
    played = 0 if failed and rng.random() < 0.7 else 9000
    slow = rng.random() < 0.2
    return {
        "engine": "kokoro", "device": "Speakers", "opened": int(bool(played)), "frames": played, "failed": failed,
        "underruns": rng.choice((0, 0, 0, 2)), "first_sound_s": 0.4 if played else None, "sound_s": 3.0, "making_s": 1.0,
        "times_faster": 0.5 if slow else 3.0, "breaks": int(slow), "faster_than_real_time": not slow,
    }  # fmt: skip


def went_well(one: dict) -> bool:
    return bool(one["frames"] and one["opened"] and not one["failed"] and not one["underruns"])


def test_the_sound_check_passes_when_all_was_heard_and_names_whatever_was_not(monkeypatch):
    for seed in range(600):
        rng = random.Random(seed)
        plays, asked = [], []
        monkeypatch.setattr(
            soundcheck, "controller", lambda kit, tts, rng=rng, plays=plays: plays.append(measured(rng)) or plays[-1]
        )
        both = {"first": measured(rng), "second": measured(rng)}
        monkeypatch.setattr(soundcheck, "both_radios", lambda kit, both=both: both)
        mic = rng.choice((
            {"device": "Microphone", "failed": "", "seconds": 2.0, "peak": 0.4, "level_db": -30.0, "heard": True},
            {"device": "Microphone", "failed": "", "seconds": 2.0, "peak": 0.0, "level_db": None, "heard": False},
            {"device": "Microphone", "failed": "OSError: gone", "seconds": 0.0, "peak": 0.0, "level_db": None, "heard": False},
        ))  # fmt: skip
        monkeypatch.setattr(soundcheck, "microphone", lambda kit, recording, mic=mic: mic)
        engines: list = rng.sample([("kokoro", object()), ("phonon", "ImportError: not installed"), ("phonon", object())], 2)
        answers = [rng.choice((True, True, True, True, False, None if rng.random() < 0.3 else True)) for _ in range(6)]

        def ask(step, total, title, shown, question, again=False, /, *, asked=asked, answers=answers, rng=rng):
            assert shown and 1 <= step <= total
            if not question or (again and rng.random() < 0.3):
                return soundcheck.RECORD  # ready to speak, or once more
            asked.append(answers[len(asked)])
            return asked[-1]

        kit = SimpleNamespace(engines=lambda engines=engines: engines, tts=object(), config=SimpleNamespace(radio=Radio()))
        outcome = soundcheck.run(kit, ask, lambda *_: None)
        stopped = None in asked
        assert outcome["finished"] == (not stopped), outcome["verdict"]
        good = [went_well(one) and one["faster_than_real_time"] for one in plays[1:]] + [went_well(one) for one in plays[:1]]
        well = all(good) and all(map(went_well, both.values())) and mic["heard"] and all(asked)
        verdict = outcome["verdict"]
        if stopped:
            assert "stopped" in verdict and f"of {outcome['steps'] and 3 + len(engines)} steps" in verdict, verdict
        else:
            assert ("passed" in verdict) == well, f"{verdict}: {plays}, {both}, {mic}, {asked}"
        for step in outcome["steps"]:
            one = step["measured"]
            parts = [one["first"], one["second"]] if step["id"] == "both_radios" else [one]
            for part in parts:
                if part.get("failed") and not part.get("frames"):
                    assert part["failed"] in step["shown"], f"why it did not play is not said: {step['shown']}"
            if step["answer"] is False:
                assert step["problems"], f"the pilot said no to {step['question']!r}, and nothing is noted"
