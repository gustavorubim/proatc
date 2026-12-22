"""What a tester reported of 0.55.0, each kept fixed: a call that failed, processes left running, calls made twice, a
call not offered, the processor taken from the sim, and the wrong phraseology at small fields in the United States."""

import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest

from proatc import countries, leaving
from proatc.atis import uses_faa_style
from proatc.config import NO_KEY, Config, Ptt, Tts, validate
from proatc.engine import anticipates_separation
from proatc.intents import INTENTS, Intent
from proatc.navdata import AirportDB, build_index
from proatc.questions import PATTERNS, Question
from proatc.routemap import RouteMap
from proatc.voice_loop import Session
from proatc.voices import accent
from tests.sim import APPROACH, Rig
from tests.test_notower import WHO, WIND, arriving, labels, plains  # noqa: F401  (a fixture)
from tests.test_unusual import at

# ---- "request vectors" from the centre that works the approach -------------------------------------------------------


def on_the_approach(world):
    """Cleared for the approach by the centre, which has asked for "established"."""
    inbound, centre = arriving(world), world.centre
    world.says(centre, inbound, "check_in", None)
    where = inbound
    for lon, feet in ((-99.3, 8000), (-99.5, 6000), (-99.6, 5000), (-99.7, 4500)):
        where = {**at(41.0, lon, feet=feet, heading=270), **WIND}
        if "cleared visual approach" in world.hears(centre, where, None, seconds=30):
            return where
    raise AssertionError("never cleared for the approach")


def test_vectors_asked_of_the_centre_after_the_approach_clearance_are_given(plains):  # noqa: F811
    world = plains("KXBB", "KXAA")
    where = on_the_approach(world)
    assert world.flight.question.kind == "established"
    said = world.says(world.centre, where, "request_vectors", None)
    assert said.startswith(f"{WHO}, roger, ") and ("heading" in said or "vectors" in said), said


def test_no_answer_to_any_question_of_a_centre_without_an_airport_fails(plains):  # noqa: F811
    """The centre stands in for the approach controller such a field does not have, and has no airport of its own. A rule
    that forgets it fails on the one call that meets it: so every call is made, to every question."""
    kinds = {kind for _, kind in PATTERNS}
    assert len(kinds) > 10
    world = plains("KXBB", "KXAA")
    where = on_the_approach(world)
    arrival, failed = world.flight.arrival, []
    data = {"track": "route", "what": "established", "why": "weather", "altitude": 4000, "heading": 250}
    for kind in sorted(kinds):
        for intent in INTENTS:
            flight = world.flight = world.engine.flight
            flight.arrival, flight.rules, flight.ifr_cancelled, flight.pending = arrival, "IFR", False, None
            flight.question = Question(kind, world.centre.key, "?", dict(data))
            try:
                world.engine.handle(Intent(intent), world.centre, None, where)
                world.engine.suggestions(world.centre, None, where)
            except Exception as error:
                failed.append(f"{intent} to {kind}: {type(error).__name__}: {error}")
    assert not failed, "\n".join(failed)


# ---- cancelling I F R ------------------------------------------------------------------------------------------------


def test_cancelling_is_offered_all_the_way_and_the_plan_stays(plains):  # noqa: F811
    world = plains("KXBB", "KXAA")
    cruise, centre = arriving(world, lon=-97.0, feet=9000), world.centre
    plan = world.flight.plan
    world.says(centre, cruise, "check_in", None)
    assert world.flight.arrival is None  # long before the arrival
    assert "Cancel IFR" in labels(world, centre, cruise)
    before = RouteMap().progress(world.engine, cruise)
    assert "cancellation received" in world.says(centre, cruise, "cancel_ifr", None)
    assert world.flight.plan is plan and world.flight.rules == "VFR"
    after = RouteMap().progress(world.engine, cruise)
    assert after and after["id"] == before["id"]  # the route is still on the map
    assert "Cancel IFR" not in labels(world, centre, cruise)


def test_where_it_may_not_be_cancelled_the_controller_says_why(plains):  # noqa: F811
    world = plains("KXBB", "KXAA")
    high, centre = arriving(world, lon=-97.0, feet=24000), world.centre
    world.says(centre, high, "check_in", None)
    assert "Cancel IFR" in labels(world, centre, high)
    assert world.says(centre, high, "cancel_ifr", None) == f"{WHO}, unable in class Alpha airspace, maintain I F R"


# ---- a call is made once ---------------------------------------------------------------------------------------------


@pytest.fixture
def rig(tmp_path):
    made = Rig(tmp_path, copilot="off", khz=APPROACH, miles_out=30)
    yield made
    made.stop()


def test_a_button_clicked_twice_makes_one_call_and_waits_for_the_answer(rig):
    session, told = rig.session, []
    emit = session.emit
    session.emit = lambda event: (told.append(event["labels"]) if event["type"] == "calling" else None, emit(event))
    rig.start()
    check = Intent("radio_check")
    assert session.submit("Radio check", check, "Radio check") is True
    assert session.submit("Radio check", check, "Radio check") is False
    rig.run_until(2)
    assert session.submit("Radio check, again", check, "Radio check") is False  # its words may change meanwhile
    rig.run_until(60)
    assert len(rig.said("pilot")) == 1, rig.transcript()
    assert told[0] == ["Radio check"] and told[-1] == []  # the button waits, and is given back
    assert session.submit("Radio check", check, "Radio check") is True  # answered: it can be made again
    rig.run_until(120)
    assert len(rig.said("pilot")) == 2


def test_the_button_comes_back_after_a_call_that_failed(rig):
    rig.session.engine.handle = None  # any fault on the way
    rig.start()
    rig.session.submit("Radio check", Intent("radio_check"), "Radio check")
    rig.run_until(30)
    assert rig.errors() and rig.session._clicked == []


# ---- the processor is left to the sim --------------------------------------------------------------------------------


def test_the_voices_are_made_on_a_few_cores(monkeypatch, tmp_path):
    import kokoro_onnx
    import onnxruntime

    from proatc import tts

    asked = []
    monkeypatch.setattr(tts, "MODEL_FILE", tmp_path / "m.onnx")
    monkeypatch.setattr(tts, "VOICES_FILE", tmp_path / "v.bin")
    for path in (tts.MODEL_FILE, tts.VOICES_FILE):
        path.write_bytes(b"x")
    monkeypatch.setattr(onnxruntime, "InferenceSession", lambda path, options, providers: asked.append(options))
    monkeypatch.setattr(kokoro_onnx.Kokoro, "from_session", classmethod(lambda cls, session, voices: object()))
    voice = tts.TextToSpeech(Tts())
    assert Tts().threads == 4 and asked[-1].intra_op_num_threads == 4
    assert asked[-1].get_session_config_entry("session.intra_op.allow_spinning") == "0"
    voice.settings.threads = 2
    voice.reload()
    assert asked[-1].intra_op_num_threads == 2
    voice.settings.threads = 0
    voice.reload()
    assert asked[-1].intra_op_num_threads == 0  # the runtime's own choice: every core


def test_the_number_of_cores_is_checked():
    assert validate({"tts": {"threads": 2}}) == {"tts": {"threads": 2}}
    for wrong in (-1, 65, True, "4"):
        with pytest.raises(ValueError):
            validate({"tts": {"threads": wrong}})


# ---- push-to-talk without a keyboard key -----------------------------------------------------------------------------


def test_the_keyboard_key_can_be_left_out():
    from pynput import keyboard

    from proatc.ptt import PushToTalk

    assert validate({"ptt": {"key": NO_KEY}}) == {"ptt": {"key": NO_KEY}}
    ptt = PushToTalk(NO_KEY)
    for key in (keyboard.Key.ctrl_r, keyboard.KeyCode.from_char("n"), None):
        ptt._on_press(key)
        assert not ptt.pressed.is_set()
    ptt.press()  # the joystick's button, or the window's
    assert ptt.pressed.is_set()


def test_the_window_says_what_to_hold_and_the_key_comes_back_with_the_joystick_gone(monkeypatch):
    changes = []
    config = Config()
    config.ptt = Ptt(NO_KEY, "Yoke", 2)
    session = Session(config, emit=lambda event: None)
    assert session.talk_key() == "button 3"
    monkeypatch.setattr(session, "apply_settings", changes.append)
    session.remove_joystick()
    assert changes == [{"ptt": {"joystick": None, "joystick_button": None, "key": "ctrl_r"}}]
    config.ptt = Ptt("f13", "Yoke", 2)
    session.remove_joystick()
    assert "key" not in changes[-1]["ptt"] and session.talk_key() == "f13"


# ---- the United States beyond the airports with a K ------------------------------------------------------------------

RUNWAY = "100 45.0 1 0 0.25 0 2 1 09 {lat} {west} 0 0 2 0 0 0 27 {lat} {east} 0 0 2 0 0 0"
SMALL = [
    ("26N", 39.26, -74.6, ["country USA United States", "region_code K6"]),
    ("5U7", 45.0, -110.0, ["region_code K1"]),  # no country: the region says it
    ("2J2", 32.0, -81.0, []),  # neither: an FAA code, where it is
    ("N14", 40.0, -75.0, ["country USA"]),  # "N…" is New Zealand's elsewhere
    ("CPE6", 43.0, -80.0, ["country CAN Canada", "region_code CY"]),
    ("XRP1", 9.4, 122.6, ["country PHL Philippines"]),
    ("3AB", 48.0, 7.0, []),
    ("XK003M", 35.0, -101.7, ["country USA United States"]),
]


@pytest.fixture
def small_fields(tmp_path):
    countries._KNOWN.clear()
    lines = ["A", "1200 test", ""]
    for ident, lat, lon, record in SMALL:
        lines += [f"1    10 0 0 {ident} Field {ident}", RUNWAY.format(lat=lat, west=lon - 0.01, east=lon + 0.01)]
        lines += [f"1302 {entry}" for entry in record] + ["1051 122800 CTAF", ""]
    (tmp_path / "small.dat").write_text("\n".join(lines), encoding="utf-8")
    build_index(tmp_path / "small.dat", tmp_path / "small.sqlite")
    yield AirportDB(tmp_path / "small.sqlite")
    countries._KNOWN.clear()


def test_a_small_field_is_spoken_to_as_its_country_does(small_fields):
    american = {ident for ident, *_ in SMALL if small_fields.airport(ident).us}
    assert american == {"26N", "5U7", "2J2", "N14", "XK003M"}
    for ident in american:
        assert uses_faa_style(ident) and anticipates_separation(ident) and accent(ident) == "a", ident
    assert uses_faa_style("CPE6") and not anticipates_separation("CPE6")  # Canada: as the FAA, but for that
    assert not uses_faa_style("XRP1") and not uses_faa_style("3AB")
    for ident in ("KSEA", "PANC", "PHNL", "TJSJ"):
        assert uses_faa_style(ident) and anticipates_separation(ident)
    assert not uses_faa_style("EGLL") and accent("NZAA") == "b"


def test_a_flight_filed_to_a_field_with_a_long_identifier_is_cleared_there(plains, small_fields):  # noqa: F811
    engine = plains("KXAA", "KXBB").engine
    engine.db = small_fields
    assert engine._destination_airport("XK003M").ident == "XK003M"  # "say destination" was all it ever heard


# ---- nothing is left running -----------------------------------------------------------------------------------------

ENGINE = """
import os, queue, sys, threading, time
from proatc import leaving
from proatc.joystick import JoystickButtons  # it takes the signals for itself, unless it is told not to

def close():
    print("closing", flush=True)
    {close}

leaving.on_stop(close)
JoystickButtons(lambda down: None).start()
time.sleep(1.5)
print("up", flush=True)
queue.Queue().get()  # as the radio waits for its next call
"""


def engine(close: str = "pass", parent: int | None = None):
    env = {**os.environ}
    env.pop(leaving.PARENT, None)
    if parent is not None:
        env[leaving.PARENT] = str(parent)
    code = textwrap.dedent(ENGINE).format(close=close)
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=env)
    for line in child.stdout:
        if line.strip() == "up":
            return child
    raise AssertionError("the engine did not start")


def ended(child, within: float) -> float:
    began = time.monotonic()
    try:
        child.wait(within)
    finally:
        child.kill()
    return time.monotonic() - began


@pytest.mark.skipif(os.name == "nt", reason="on Windows the app ends the whole process tree")
@pytest.mark.parametrize("close", ["pass", "raise RuntimeError('no')", "time.sleep(60)"], ids=["closes", "fails", "hangs"])
def test_the_engine_ends_when_it_is_told_to(close):
    child = engine(close)
    os.kill(child.pid, signal.SIGTERM)
    ended(child, leaving.CLOSE_WITHIN_S + 3)
    assert child.returncode == 0  # by itself, not by the signal


def test_the_engine_ends_when_the_app_is_gone():
    app = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    child = engine(parent=app.pid)
    time.sleep(1.5)
    assert child.poll() is None  # not while the app is there
    app.kill()
    app.wait()
    ended(child, leaving.LOOK_EVERY_S + leaving.CLOSE_WITHIN_S + 3)
    assert child.returncode == 0


def test_an_engine_whose_app_is_gone_already_does_not_stay():
    app = subprocess.Popen([sys.executable, "-c", ""])
    app.wait()
    env = {**os.environ, leaving.PARENT: str(app.pid)}
    code = "import time; from proatc import leaving; leaving.on_stop(lambda: None); time.sleep(30)"
    child = subprocess.Popen([sys.executable, "-c", code], env=env)
    ended(child, 15)
    assert child.returncode == 0
