"""Radio calls on keys and joystick buttons: what is pressed, how it is recorded, and what goes out."""

import os
import random
import re
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from pynput.keyboard import Key, KeyCode

from proatc import hotkeys
from proatc.config import EDITABLE, still_valid, validate
from proatc.hotkeys import ACTIONS, CHANGED_S, LABELS, NAMES, RECORD_S, REPEAT_S, Hotkeys, key_name, readable
from proatc.hotkeys import types as writes

SRC = Path(__file__).parent.parent / "src" / "proatc"
ONE, TWO, V, B = (KeyCode(vk=vk, char=char) for vk, char in ((0x31, "1"), (0x32, "2"), (0x56, "v"), (0x42, "b")))


def call(label: str, **more) -> dict:
    return {"label": label, "text": f"Tower, {label}", "intent": {"intent": label}, **more}


class Radio:
    """Hotkeys with a clock of their own, and everything they do kept."""

    def __init__(self, *entries, system="win32", talk=None, button=None):
        self.now, self.sent, self.told, self.saved = 100.0, [], [], []
        self.mic = False
        self.keys = Hotkeys(
            act=lambda action, what: self.sent.append((action, what["label"] if isinstance(what, dict) else what)),
            save=self.save, tell=self.told.append, talk_key=lambda key: key == talk, talk_button=lambda: button,
            talking=lambda: self.mic, still_down=lambda key: True, clock=lambda: self.now, system=system,
        )  # fmt: skip
        self.keys.use([{"action": action, "on": on, "label": on} for action, on in entries])

    def save(self, entries):
        assert hotkeys.valid(entries)
        self.saved.append(entries)
        self.keys.use(entries)

    def press(self, *keys, hold=False):
        self.now += 5
        for key in keys:
            self.keys.key_down(key)
        if not hold:
            for key in reversed(keys):
                self.keys.key_up(key)
        self.keys.drain()
        return self

    def record(self, action, *keys, replaces=None):
        self.keys.record(action, replaces)
        return self.press(*keys)


CALLS = [call("Request taxi", primary=True), call("Say again"), call("Radio check")]


# ---- what is pressed ------------------------------------------------------------------


def test_a_key_sends_the_call_it_is_mapped_to_and_only_with_the_same_keys_held():
    radio = Radio(("call:Say again", "key:ctrl:vk49"), ("next", "key::f5"))
    radio.keys.shown(CALLS, None)
    radio.press(Key.ctrl_l, ONE).press(Key.ctrl_r, ONE)
    assert radio.sent == [("call:Say again", "Say again")] * 2
    radio.press(ONE).press(Key.ctrl_l, Key.shift, ONE).press(TWO).press(Key.ctrl_l).press(Key.ctrl_l, Key.f5)
    assert len(radio.sent) == 2
    radio.press(Key.f5)
    assert radio.sent[-1] == ("next", "Request taxi") and not radio.told


def test_a_key_held_down_is_one_press():
    radio = Radio(("next", "key:ctrl:vk49"), ("place:2", "key::vk49"))
    radio.keys.shown(CALLS, None)
    radio.press(Key.ctrl_l, ONE, hold=True)
    for _ in range(200):
        radio.now += 0.03
        radio.keys.key_down(ONE)
    radio.keys.key_up(Key.ctrl_l)  # Ctrl let go first: what is still held is not a press of 1
    radio.now += 0.03
    radio.keys.key_down(ONE)
    radio.keys.drain()
    assert len(radio.sent) == 1


def test_a_release_that_was_not_seen_does_not_leave_a_key_dead():
    radio = Radio(("next", "key::f5"))
    radio.keys.shown(CALLS, None)
    radio.press(Key.f5, hold=True)
    radio.now += REPEAT_S
    radio.press(Key.f5)
    assert len(radio.sent) == 2


def test_a_modifier_whose_release_was_not_seen_is_not_held_for_ever():
    radio = Radio(("next", "key::f5"))
    radio.keys.shown(CALLS, None)
    radio.press(Key.cmd, hold=True)  # Win+L: the release goes to the lock screen
    radio.keys.still_down = lambda key: key != Key.cmd
    radio.press(Key.f5)
    assert len(radio.sent) == 1


def test_nothing_goes_out_while_the_microphone_is_open_or_a_call_is_typed():
    radio = Radio(("next", "key::vk49"), ("next", "key::f5"), ("next", "button:3:Yoke"))
    radio.keys.shown(CALLS, None)
    radio.mic = True
    radio.press(ONE).press(Key.f5)
    radio.keys.button_down("Yoke", 3)
    radio.keys.drain()
    assert not radio.sent
    radio.mic, radio.keys.typing = False, True
    radio.press(ONE)
    assert not radio.sent
    radio.press(Key.f5)  # writes nothing: it is a call even then
    radio.keys.button_down("Yoke", 3)
    radio.keys.button_down("Other yoke", 3)
    radio.keys.drain()
    assert len(radio.sent) == 2


def test_the_push_to_talk_key_only_talks():
    radio = Radio(("next", "key::f5"), talk=Key.f5)
    radio.keys.shown(CALLS, None)
    radio.press(Key.f5)
    assert not radio.sent


@pytest.mark.parametrize("system", ["win32", "darwin", "linux"])
def test_every_key_has_one_name_on_each_system(system):
    for vk in range(1, 255):
        for char in (None, chr(vk), "é", "!", "\x01", " "):
            named = key_name(KeyCode(vk=vk, char=char), system)
            assert named and named[0] and named[1].strip() and named[1].isprintable()
    names = [key_name(key, system)[0] for key in Key if hotkeys.modifier(key) is None]
    assert len(names) == len(set(names))
    assert key_name(KeyCode(vk=0x61, char="1"), "win32") == ("vk97", "Num 1")
    assert key_name(KeyCode(vk=0x31, char="\x01"), "win32") == ("vk49", "1")
    assert key_name(KeyCode(vk=0x21, char="V"), "linux") == key_name(KeyCode(vk=0x21, char="v"), "linux") == ("=v", "V")
    assert key_name(KeyCode(vk=None, char=None), system) is None


# ---- recording ---------------------------------------------------------------------------


def test_a_combination_is_recorded_and_then_used():
    radio = Radio()
    radio.keys.shown(CALLS, None)
    radio.record("call:Say again", Key.ctrl_l, Key.shift_r, ONE)
    assert radio.keys.entries == [{"action": "call:Say again", "on": "key:ctrl,shift:vk49", "label": "Ctrl+Shift+1"}]
    assert radio.keys.recording is None and not radio.sent and not radio.keys.note
    radio.press(Key.shift, Key.ctrl_r, ONE)
    assert radio.sent == [("call:Say again", "Say again")]


def test_the_press_that_is_recorded_is_not_also_the_call():
    radio = Radio()
    radio.keys.shown(CALLS, None)
    radio.keys.record("next")
    radio.press(Key.f5, hold=True)
    for _ in range(50):
        radio.now += 0.03
        radio.keys.key_down(Key.f5)
        radio.keys.drain()
    assert radio.saved and not radio.sent


def test_a_button_is_recorded():
    radio = Radio()
    radio.keys.record("place:1")
    radio.keys.button_recorded("Yoke: the left one", 11)
    radio.keys.drain()
    assert radio.keys.entries[0]["label"] == "Yoke: the left one, button 12"
    assert radio.keys.buttons() == {("Yoke: the left one", 11)}


def test_escape_and_time_end_a_recording_with_nothing_changed():
    radio = Radio()
    radio.record("next", Key.esc)
    assert radio.keys.recording is None and not radio.saved and not radio.keys.note
    radio.keys.record("next")
    radio.now += RECORD_S - 1
    radio.keys.time_out()
    assert radio.keys.recording
    radio.now += 2
    radio.keys.time_out()
    assert radio.keys.recording is None and "Nothing was pressed" in radio.keys.note
    radio.press(Key.f5)
    assert not radio.saved


def test_the_push_to_talk_key_or_button_cannot_be_a_hotkey():
    radio = Radio(talk=Key.ctrl_r, button=("Yoke", 1))
    radio.record("next", Key.ctrl_r, ONE)
    assert not radio.saved and "push-to-talk" in radio.keys.note
    radio.keys.record("next")
    radio.keys.button_recorded("Yoke", 1)
    radio.keys.drain()
    assert not radio.saved and "push-to-talk" in radio.keys.note
    radio.record("next", Key.ctrl_l, ONE)  # the other Ctrl
    assert radio.saved


def test_the_radio_bars_own_shortcut_cannot_be_taken():
    for system, *keys in (("win32", Key.ctrl_l, Key.shift, B), ("linux", Key.ctrl_l, Key.shift, KeyCode(vk=66, char="B")),
                          ("darwin", Key.cmd, Key.shift, KeyCode(vk=11, char="b"))):  # fmt: skip
        radio = Radio(system=system)
        radio.record("next", *keys)
        assert not radio.saved and "radio bar" in radio.keys.note


def test_a_press_already_used_moves_to_the_new_action_and_says_so():
    radio = Radio(("next", "key::f5"), ("tune", "key::f6"))
    radio.record("call:Say again", Key.f5)
    assert {entry["on"]: entry["action"] for entry in radio.keys.entries} == {"key::f5": "call:Say again", "key::f6": "tune"}
    assert "The highlighted call" in radio.keys.note and "Say again" in radio.keys.note


def test_a_hotkey_is_changed_in_its_place_and_removed():
    radio = Radio(("next", "key::f5"), ("tune", "key::f6"), ("place:3", "key::f7"))
    radio.record("tune", Key.f8, replaces="key::f6")
    assert [entry["on"] for entry in radio.keys.entries] == ["key::f5", "key::f8", "key::f7"]
    radio.record("tune", Key.f7, replaces="key::f8")
    assert [(entry["on"], entry["action"]) for entry in radio.keys.entries] == [("key::f5", "next"), ("key::f7", "tune")]
    radio.record("tune", Key.f7, replaces="key::f7")
    assert len(radio.keys.entries) == 2 and not radio.keys.note
    radio.keys.remove("key::f5")
    radio.keys.remove("key::nothing")
    assert [entry["on"] for entry in radio.keys.entries] == ["key::f7"]


def test_a_recording_that_cannot_be_kept_ends_and_says_why():
    radio = Radio()

    def full(entries):
        raise OSError("the disk is full")

    radio.keys.save = full
    radio.record("next", Key.f5)
    assert radio.keys.recording is None and "the disk is full" in radio.keys.note
    with pytest.raises(ValueError):
        radio.keys.record("call:Nothing like it")


# ---- the calls on the screen ------------------------------------------------------------------


def test_a_place_is_the_call_the_pilot_sees_there_even_as_the_calls_change():
    radio = Radio(("place:1", "key::f5"), ("next", "key::f6"), ("call:Say again", "key::f7"))
    radio.keys.shown(CALLS, None)
    radio.press(Key.f5)
    assert radio.sent.pop() == ("place:1", "Request taxi")
    radio.now += 100
    radio.keys.shown([call("Read back", primary=True), call("Say again")], None)
    radio.now += CHANGED_S / 2 - 5  # press() adds five
    radio.press(Key.f5)
    radio.now += -5
    radio.press(Key.f6)
    assert not radio.sent and all("just changed" in text for text in radio.told) and len(radio.told) == 2
    radio.now += -5
    radio.press(Key.f7)  # by its name: it is the same call wherever it stands
    assert radio.sent.pop()[1] == "Say again"
    radio.press(Key.f5)
    assert radio.sent.pop()[1] == "Read back"


def test_a_press_from_just_before_the_calls_changed_does_not_send_the_new_one():
    radio = Radio(("place:1", "key::f5"))
    radio.keys.shown(CALLS, None)
    radio.now += 50
    radio.keys.key_down(Key.f5)  # its thread was busy tuning
    radio.now += 3
    radio.keys.shown([call("Going around")], None)
    radio.keys.drain()
    assert not radio.sent and "just changed" in radio.told[0]


def test_a_call_that_is_not_on_offer_is_not_sent_and_that_is_said():
    radio = Radio(("call:Request taxi", "key::f5"), ("place:9", "key::f6"), ("tune", "key::f7"), ("call:Request direct", "key::f8"),
                  ("what_next", "key::f9"), ("explain", "key::f10"))  # fmt: skip
    radio.press(Key.f5)
    assert "tune a controller's frequency" in radio.told.pop()
    radio.keys.shown([call("Say again"), call("Direct to…", needs="fix"), call("Divert to…", needs="destination")], None)
    radio.now += 10
    for key, words in ((Key.f5, "“Request taxi” is not a call to make now"), (Key.f6, "“Call 9 on the screen” is not"),
                       (Key.f7, "No new frequency"), (Key.f8, "choose it in the window")):  # fmt: skip
        radio.press(key)
        assert words in radio.told.pop()
    assert not radio.sent
    radio.keys.shown([], "124.300")
    radio.press(Key.f7).press(Key.f9).press(Key.f10)
    assert radio.sent == [("tune", "124.300"), ("what_next", None), ("explain", None)]


def test_a_call_that_names_a_place_can_be_mapped_whatever_the_place():
    radio = Radio(("call:Request direct", "key::f5"), ("call:Divert", "key::f6"))
    radio.keys.shown([call("Request direct KEEEN"), call("Direct to…", needs="fix"), call("Divert to KDEN")], None)
    radio.now += 10
    radio.press(Key.f5).press(Key.f6)
    assert [label for _, label in radio.sent] == ["Request direct KEEEN", "Divert to KDEN"]


def test_an_error_on_the_way_is_said_and_the_next_press_still_works():
    radio = Radio(("next", "key::f5"))
    radio.keys.shown(CALLS, None)
    sent = radio.keys.act

    def fails(action, what):
        radio.keys.act = sent
        raise RuntimeError("the aircraft did not take 124.300")

    radio.keys.act = fails
    radio.press(Key.f5).press(Key.f5)
    assert radio.told == ["the aircraft did not take 124.300"] and len(radio.sent) == 1


def test_each_button_in_the_window_shows_its_key():
    radio = Radio(("next", "key::f5"), ("place:1", "key::f6"), ("call:Say again", "key::f7"))
    marked = radio.keys.marked(CALLS)
    assert [item.get("hotkey") for item in marked] == ["key::f5 or key::f6", "key::f7", None]
    assert all("hotkey" not in item for item in CALLS)
    assert Radio().keys.marked(CALLS) is CALLS


def test_every_call_with_a_fixed_name_can_be_mapped():
    """A call added to the controllers later must be given its place in hotkeys.CALLS."""
    offered = set()
    for path in SRC.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        offered |= set(re.findall(r'\badd\(\s*"([A-Z][^"]+)"', source))
        if path.name in ("engine.py", "vfr.py", "notower.py", "questions.py"):
            offered |= set(re.findall(r'"label": "([A-Z][^"]+)"', source))
    known = {label for labels in LABELS.values() for label in labels}
    assert len(offered) > 70
    offered.discard("Who gives the IFR clearance?")  # a question to the app: nothing is said on the radio
    made_otherwise = {"Return to gate", "Return to stand", "Request direct *", "Divert to *"}
    assert offered - known == set() and known - offered - made_otherwise == set()
    ids = [action["id"] for action in ACTIONS]
    assert len(ids) == len(set(ids)) and all(action["name"] and action["group"] for action in ACTIONS)


# ---- how they are kept -----------------------------------------------------------------------------


def test_only_mappings_that_can_be_used_are_kept():
    good = {"action": "next", "on": "key:ctrl:vk49", "label": "Ctrl+1"}
    assert validate({"hotkeys": {"keys": [good]}}) == {"hotkeys": {"keys": [good]}}
    assert EDITABLE["hotkeys"] == {"keys": list}
    bad = [None, 5, "x", {}, {**good, "action": "fly"}, {**good, "on": "key:ctrl"}, {**good, "on": "key:shift,ctrl:vk49"},
           {**good, "on": "key:hyper:vk1"}, {**good, "on": "button:x:Yoke"}, {**good, "on": "button:1:"}, {**good, "label": ""},
           {**good, "label": 5}, {**good, "on": ["key"]}, {**good, "action": ["next"]}, {**good, "extra": 1}, {**good, "on": "button:²:Y"}]  # fmt: skip
    for entry in bad:
        with pytest.raises(ValueError):
            validate({"hotkeys": {"keys": [entry]}})
    with pytest.raises(ValueError):
        validate({"hotkeys": {"keys": [good, good]}})
    # From a file, or another version: what can be used stays, and the other settings with it.
    remembered = {"hotkeys": {"keys": [*bad[:-2], good]}, "ptt": {"key": "f13"}}
    assert still_valid(remembered) == {"hotkeys": {"keys": [good]}, "ptt": {"key": "f13"}}
    assert still_valid({"hotkeys": {"keys": "nonsense"}}).get("hotkeys", {}).get("keys", []) == []


def test_a_key_that_also_writes_is_known():
    for on in ("key::vk49", "key:shift:vk49", "key::space", "key::=é"):
        assert writes(on)
    for on in ("key:ctrl:vk49", "key:alt,shift:vk49", "key::f5", "key:shift:f13", "button:1:Yoke"):
        assert not writes(on)


def test_any_presses_in_any_order_leave_it_working():
    """Keys and buttons at random, recordings begun and ended among them: nothing raises, nothing unusable is kept, and no
    press sends more than one call."""
    rng = random.Random(59)
    pool = [Key.ctrl_l, Key.ctrl_r, Key.alt_gr, Key.shift, Key.cmd, Key.f5, Key.f13, Key.esc, Key.space, ONE, TWO, V, B, None,
            KeyCode(vk=None, char=None), KeyCode(char=":"), KeyCode(vk=0xBA, char=":"), KeyCode(vk=0xDB, char="\x1b")]  # fmt: skip
    for system in ("win32", "darwin", "linux"):
        radio = Radio(system=system, talk=Key.ctrl_r, button=("Yoke", 0))
        presses = 0
        for _ in range(20_000):
            radio.now += rng.choice((0.001, 0.03, 0.5, 2))
            what = rng.random()
            if what < 0.45:
                radio.keys.key_down(rng.choice(pool))
                presses += 1
            elif what < 0.8:
                radio.keys.key_up(rng.choice(pool))
            elif what < 0.85:
                radio.keys.button_down("Yoke", rng.randrange(4))
                presses += 1
            elif what < 0.88:
                radio.keys.button_recorded("Yoke", rng.randrange(4))
            elif what < 0.92:
                on = rng.choice(radio.keys.entries)["on"] if radio.keys.entries and rng.random() < 0.5 else None
                radio.keys.record(rng.choice(ACTIONS)["id"], on)
            elif what < 0.94:
                radio.keys.time_out()
            elif what < 0.95 and radio.keys.entries:
                radio.keys.remove(rng.choice(radio.keys.entries)["on"])
            else:
                radio.keys.shown(rng.sample(CALLS, rng.randrange(4)), rng.choice((None, "124.300")))
            radio.keys.drain()
            assert readable(radio.keys.entries) == radio.keys.entries
        assert radio.saved and radio.sent and len(radio.sent) + len(radio.told) <= presses
        assert not any(entry["on"] == "button:0:Yoke" or entry["action"] not in NAMES for entry in radio.keys.entries)


# ---- the keyboard listener, the joystick and the session ------------------------------------------------


def test_no_test_hears_the_keyboard_of_this_computer(session):
    """Asked for the next key pressed and then left, a session waits fifteen seconds for it, in the tests after this one."""
    from pynput import keyboard

    assert not issubclass(keyboard.Listener, threading.Thread), "a listener of the system's own: see conftest.py"
    session.capture_ptt()
    assert session.capturing
    session.capture_ptt()  # asked for again while it waits: nothing more happens


def test_push_to_talk_and_hotkeys_share_one_listener(monkeypatch):
    from proatc import ptt as module

    monkeypatch.setattr(module.keyboard, "Listener", lambda **handlers: types.SimpleNamespace(**handlers))
    seen = []
    keys = types.SimpleNamespace(key_down=lambda key: seen.append(key) or recording[0], key_up=seen.append)
    recording = [False]
    talk = module.PushToTalk("ctrl_r", hotkeys=keys)
    talk._listener.on_press(Key.ctrl_r, False)
    assert talk.pressed.is_set() and talk.is_key(Key.ctrl_r) and not talk.is_key(None)
    talk._listener.on_release(Key.ctrl_r, False)
    recording[0] = True
    talk._listener.on_press(Key.ctrl_r)
    assert not talk.pressed.is_set() and seen == [Key.ctrl_r] * 3
    keys.key_down = keys.key_up = lambda key: 1 / 0  # an error does not end the listener, or push-to-talk
    talk._listener.on_press(Key.ctrl_r)
    assert talk.pressed.is_set()
    talk._listener.on_release(Key.ctrl_r)
    assert not talk.pressed.is_set()


class Stick:
    def __init__(self, name, buttons):
        self.name, self.buttons = name, [False] * buttons

    def get_name(self):
        return self.name

    def get_numbuttons(self):
        return len(self.buttons)

    def get_button(self, number):
        return self.buttons[number]


@pytest.fixture
def sticks(monkeypatch):
    """A joystick reader on made-up joysticks, read once for each step() instead of fifty times a second."""
    from proatc import joystick as module

    found = [Stick("Yoke", 12), Stick("Throttle", 6)]
    nothing = types.SimpleNamespace(init=lambda: None)
    fake = types.SimpleNamespace(
        display=nothing, event=types.SimpleNamespace(pump=lambda: None),
        joystick=types.SimpleNamespace(init=lambda: None, get_count=lambda: len(found), Joystick=lambda i: found[i]),
    )  # fmt: skip
    monkeypatch.setitem(sys.modules, "pygame", fake)
    go, done = threading.Semaphore(0), threading.Semaphore(0)
    talked, pressed = [], []
    reader = module.JoystickButtons(talked.append, "Yoke", 0)

    class Halt:
        over, first = False, True

        def wait(self, _):
            if not self.first:
                done.release()
            self.first = False
            go.acquire()
            return self.over

        def set(self):
            self.over = True

    reader._halt = Halt()
    reader.watch(lambda: watched, lambda device, number: pressed.append((device, number)))
    watched: set = set()
    reader.start()

    def step():
        go.release()
        assert done.acquire(timeout=5)

    yield types.SimpleNamespace(yoke=found[0], throttle=found[1], step=step, reader=reader, talked=talked, pressed=pressed,
                                watched=watched)  # fmt: skip
    reader.stop()
    go.release()


def test_buttons_are_heard_beside_the_push_to_talk_one(sticks):
    sticks.watched |= {("Yoke", 3), ("Throttle", 1), ("Gone", 2), ("Yoke", 99)}
    sticks.step()
    sticks.yoke.buttons[3] = sticks.throttle.buttons[1] = sticks.yoke.buttons[5] = sticks.yoke.buttons[0] = True
    for _ in range(5):
        sticks.step()
    assert sorted(sticks.pressed) == [("Throttle", 1), ("Yoke", 3)] and sticks.talked == [True]


def test_a_switch_that_is_always_on_is_not_a_press(sticks):
    """The magneto and gear switches of a yoke or throttle hold their buttons down. One was taken as the push-to-talk
    button the moment "Change" was clicked."""
    sticks.throttle.buttons[1] = True
    sticks.watched.add(("Throttle", 1))
    taken = []
    sticks.step()
    sticks.reader.capture(lambda *button: taken.append(button))
    sticks.step()
    sticks.step()
    assert not taken and not sticks.pressed
    sticks.yoke.buttons[7] = True
    sticks.step()
    assert taken == [("Yoke", 7)]
    sticks.watched.add(("Yoke", 7))
    for _ in range(3):
        sticks.step()
    assert not sticks.pressed  # still held from being recorded
    sticks.yoke.buttons[7] = False
    sticks.step()
    sticks.yoke.buttons[7] = True
    sticks.step()
    assert sticks.pressed == [("Yoke", 7)]


def test_joysticks_that_cannot_be_read_say_why(monkeypatch):
    from proatc import joystick, system_check

    monkeypatch.setitem(sys.modules, "pygame", types.SimpleNamespace())
    told = []
    reader = joystick.JoystickButtons(lambda down: None)
    reader.on_state = lambda: told.append(reader.error)
    reader.run()
    assert len(told) == 1 and "AttributeError" in told[0]
    check = system_check.joystick(reader.names, reader.error)
    assert check["ok"] is False and "AttributeError" in check["text"] and "problem report" in check["fix"]
    assert system_check.startup_notes([check], "darwin") and not system_check.startup_notes([check], "win32")
    assert system_check.joystick(["Yoke"], "")["ok"] and system_check.joystick([], "")["ok"] is None


@pytest.fixture
def session(monkeypatch, tmp_path):
    from proatc import config, voice_loop
    from proatc.config import Config

    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    events = []
    made = (
        voice_loop.Session(Config(), emit=events.append) if "emit" in voice_loop.Session.__init__.__code__.co_varnames else None
    )
    assert made is not None
    made.ready = True
    made.ptt = types.SimpleNamespace(is_key=lambda key: key == Key.ctrl_r, pressed=threading.Event())
    made.joystick = types.SimpleNamespace(capture=lambda callback: None, cancel_capture=lambda: None, names=["Yoke"], error="")
    made.events = events
    return made


def test_a_hotkey_makes_the_same_call_as_its_button(session):
    session.record_hotkey("call:Say again")
    session.hotkeys.key_down(Key.f5)
    session.hotkeys.drain()
    assert session.config.hotkeys.keys == [{"action": "call:Say again", "on": "key::f5", "label": "F5"}]
    session.hotkeys.shown([{**call("Say again"), "intent": {"intent": "say_again"}}], None)
    session.hotkeys.key_up(Key.f5)
    session.hotkeys.key_down(Key.f5)
    session.hotkeys.drain()
    kind, text, (label, intent) = session.jobs.get_nowait()
    assert (kind, text, label, intent.intent) == ("clicked", "Tower, Say again", "Say again", "say_again")
    session.hotkeys.key_up(Key.f5)
    session.hotkeys.key_down(Key.f5)  # again before it is answered: the same call
    session.hotkeys.drain()
    assert session.jobs.empty()


def test_what_was_recorded_is_there_after_a_restart(session):
    from proatc.config import load_config

    session.record_hotkey("next")
    session.hotkeys.button_recorded("Yoke", 4)
    session.hotkeys.drain()
    assert load_config().hotkeys.keys == [{"action": "next", "on": "button:4:Yoke", "label": "Yoke, button 5"}]


def test_a_recording_waits_for_push_to_talk_to_be_chosen_and_the_other_way_round(session):
    session.capturing = True
    with pytest.raises(ValueError):
        session.record_hotkey("next")
    session.capturing = False
    session.record_hotkey("next")
    session.capture_ptt()  # does nothing: a listener of its own would hear the same press
    assert not session.capturing


def test_the_joystick_found_is_among_what_is_checked_of_this_computer(session):
    session._joysticks_seen()
    session.joystick.error = "error: no audio"
    session._joysticks_seen()
    assert [check["ok"] for check in session.computer if check["id"] == "joystick"] == [False]


def test_a_key_is_not_a_call_while_another_is_recorded():
    radio = Radio(("next", "button:3:Yoke"))
    radio.keys.shown(CALLS, None)
    radio.keys.record("tune")
    radio.keys.button_down("Yoke", 3)
    radio.keys.drain()
    assert not radio.sent


def test_the_second_of_two_keys_pressed_together_is_not_recorded():
    radio = Radio()
    radio.keys.record("next")
    radio.keys.key_down(ONE)
    radio.keys.key_down(TWO)
    radio.keys.drain()
    assert [entry["on"] for entry in radio.keys.entries] == ["key::vk49"]


def test_a_hotkey_recorded_again_on_its_own_key_for_the_same_action_says_nothing():
    radio = Radio(("next", "key::f5"), ("tune", "key::f6"))
    radio.record("next", Key.f5, replaces="key::f5")
    assert [entry["on"] for entry in radio.keys.entries] == ["key::f5", "key::f6"]


def test_the_first_of_two_mappings_on_one_key_is_kept():
    first, second = ({"action": action, "on": "key::f5", "label": "F5"} for action in ("next", "tune"))
    assert readable([first, second]) == [first]


def test_a_recording_ends_by_itself_on_its_own_thread():
    ended = threading.Event()
    radio = Radio()
    radio.keys.clock = time.monotonic
    radio.keys.start()
    radio.keys.record("next")
    radio.keys._until = 0.0
    radio.keys.on_change = ended.set
    assert ended.wait(5) and radio.keys.recording is None
    radio.keys.stop()
    radio.keys._thread.join(5)
    assert not radio.keys._thread.is_alive()


def test_a_switch_moved_while_nobody_watched_is_not_a_press_later(sticks):
    taken = []
    for _ in range(2):
        sticks.reader.capture(lambda *button: taken.append(button))
        sticks.step()
        sticks.reader.cancel_capture()
        sticks.step()
        sticks.throttle.buttons[2] = True  # switched on between the two
        sticks.step()
    assert not taken


def test_the_joystick_listens_for_a_recording_and_the_talk_button_waits(session):
    asked = []
    session.joystick.capture = asked.append
    session.joystick.cancel_capture = lambda: asked.append(None)
    keyed = []
    session.ptt.press, session.ptt.release = (lambda: keyed.append("down")), (lambda: keyed.append("up"))
    session.record_hotkey("next")
    assert asked == [session.hotkeys.button_recorded]
    session._joystick_button(True)
    session._joystick_button(False)
    assert keyed == ["up"]  # let go of is always let go of
    session.hotkeys.cancel()
    assert asked[-1] is None
    session._joystick_button(True)
    assert keyed == ["up", "down"]


def test_a_hotkey_cannot_become_the_push_to_talk_key_or_button(session, monkeypatch):
    from pynput import keyboard

    heard = []
    monkeypatch.setattr(keyboard, "Listener", lambda on_press: heard.append(on_press) or types.SimpleNamespace(
        start=lambda: None, stop=lambda: None))  # fmt: skip
    buttons = []
    session.joystick.capture, session.joystick.bind = buttons.append, lambda *bound: None
    session.ptt.set_key = lambda name: None
    session.apply_settings({"hotkeys": {"keys": [{"action": "next", "on": "key:ctrl:f5", "label": "Ctrl+F5"},
                                                 {"action": "tune", "on": "button:4:Yoke", "label": "Yoke, button 5"}]}})  # fmt: skip
    before = (session.config.ptt.key, session.config.ptt.joystick)
    session.capture_ptt()
    heard[-1](Key.f5)
    session.capture_ptt()
    buttons[-1]("Yoke", 4)
    errors = [event["text"] for event in session.events if event["type"] == "error"]
    assert "The highlighted call" in errors[0] and "Tune the frequency given" in errors[1]
    assert (session.config.ptt.key, session.config.ptt.joystick) == before and not session.capturing
    session.capture_ptt()
    heard[-1](Key.f6)
    session.capture_ptt()
    buttons[-1]("Yoke", 5)
    assert (session.config.ptt.key, session.config.ptt.joystick, session.config.ptt.joystick_button) == ("f6", "Yoke", 5)


def test_the_window_shows_the_keys_and_tells_when_something_is_typed(session, tmp_path, monkeypatch):
    """Through the app's real server: what a window is sent, and what is left when it closes."""
    import json

    from websockets.sync.client import connect

    from proatc import server as module

    monkeypatch.setattr(module, "PROJECT_DIR", tmp_path)
    app = module.AppServer(session.config, 0, "app-token")
    app.session.apply_settings({"hotkeys": {"keys": [{"action": "call:Say again", "on": "key::f5", "label": "F5"}]}})
    real = module.build_state
    monkeypatch.setattr(module, "build_state", lambda *args: {
        **real(*args), "suggestions": [call("Say again")], "flight": {"next_frequency": "124.300"}})  # fmt: skip
    private = module.for_remote({"hotkeys": app.session.hotkeys.view(), "suggestions": []})
    assert private == {"suggestions": []}  # a paired device has nothing to press them on
    threading.Thread(target=app._state_loop, daemon=True).start()  # ends with the tests

    def until(true):
        end = time.monotonic() + 60
        while not true() and time.monotonic() < end:
            time.sleep(0.02)
        return true()

    server = module.serve(app._handle, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with connect(f"ws://127.0.0.1:{server.socket.getsockname()[1]}/?token=app-token") as window:
            state = {}
            while state.get("type") != "state" or not state.get("suggestions"):
                state = json.loads(window.recv(timeout=5))
            assert state["suggestions"][0]["hotkey"] == "F5" and state["hotkeys"]["keys"][0]["name"] == "Say again"
            assert until(lambda: app.session.hotkeys._frequency == "124.300")
            assert [shown["label"] for shown in app.session.hotkeys._calls] == ["Say again"]
            window.send(json.dumps({"cmd": "hotkey_actions"}))  # it is still starting: asked once, and answered
            while (answer := json.loads(window.recv(timeout=5)))["type"] != "hotkey_actions":
                pass
            assert answer["actions"] == ACTIONS
            window.send(json.dumps({"cmd": "typing", "on": True}))
            assert until(lambda: app.session.hotkeys.typing)
            window.send(json.dumps({"cmd": "typing", "on": False}))
            assert until(lambda: not app.session.hotkeys.typing)
            window.send(json.dumps({"cmd": "typing", "on": True}))
            assert until(lambda: app.session.hotkeys.typing)
        assert until(lambda: not app.session.hotkeys.typing)  # the window closed with the cursor in a field
    finally:
        server.shutdown()


def test_reading_joysticks_does_not_keep_the_engine_from_ending_with_the_window(monkeypatch):
    """Before: on Linux the joystick library took the signal that ends the engine, which ran on after the window had
    closed. The library is told not to, before it is first loaded."""
    import runpy

    from proatc import joystick

    monkeypatch.setenv("SDL_NO_SIGNAL_HANDLERS", "0")  # what is there now is put back after the test
    monkeypatch.delenv("SDL_NO_SIGNAL_HANDLERS")
    runpy.run_path(joystick.__file__)
    assert os.environ.get("SDL_NO_SIGNAL_HANDLERS") == "1"
