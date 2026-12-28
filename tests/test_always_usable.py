"""What leaves a radio without sound, without an answer, or with a key stuck down, and what the pilot has then: a
headset pulled out, a model that does not answer, a network that is gone, a call made while another is answered."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from pynput import keyboard
from websockets.sync.client import connect

from proatc import audio_io, datis, flightreview, llm, metar, navdata, voice_loop
from proatc import config as config_module
from proatc import server as server_module
from proatc.audio_io import Player, Recorder
from proatc.config import Audio, Config, Llm, Stt
from proatc.flightlog import FlightLog
from proatc.ptt import PushToTalk
from proatc.server import AppServer
from proatc.startup import Startup
from proatc.stt import SpeechToText
from proatc.voice_loop import Keyed, Session
from tests.test_transmission_limit import Microphone, key

from .whole_app import PATIENCE_S

# ---- sound devices --------------------------------------------------------------------------------------------


class Card:
    """A sound card whose devices come and go. Like the real library it keeps the list it made when it started."""

    def __init__(self, *names: str):
        self.there = list(names)
        self.listed = list(names)
        self.written: dict[str, int] = {}
        self.restarts = 0
        self.full = None  # the device goes after this many blocks

    def query_devices(self, device=None, kind=None):
        if kind is not None:
            return {"hostapi": 0, "name": self.listed[0] if self.listed else ""}
        return [{"name": n, "hostapi": 0, "max_output_channels": 2, "max_input_channels": 1} for n in self.listed]

    def get_stream(self):
        raise RuntimeError("play() was not called")

    def _terminate(self):
        self.listed = []

    def _initialize(self):
        self.restarts += 1
        self.listed = list(self.there)

    def stop(self):
        pass

    def _open(self, device):
        names = self.listed
        name = names[device] if device is not None else (names[0] if names else None)
        if name is None or name not in self.there:
            raise OSError("Error opening stream: device unavailable")
        return name

    def OutputStream(self, samplerate, channels, dtype, device):
        card, name = self, self._open(device)

        class Stream:
            def __enter__(self):
                return self

            def __exit__(self, *error):
                return False

            def write(self, block):
                if name not in card.there:
                    raise OSError("the device is gone")
                card.written[name] = card.written.get(name, 0) + len(block)
                if card.full is not None and card.written[name] >= card.full:
                    card.there.remove(name)
                    card.full = None

            def abort(self):
                pass

        return Stream()


@pytest.fixture
def card(monkeypatch):
    card = Card("Speakers", "Headset")
    monkeypatch.setattr(audio_io, "sd", card)
    monkeypatch.setattr(audio_io, "_looked_at", float("-inf"))
    monkeypatch.setattr(audio_io, "_in_use", 0)  # a test of a device that hangs leaves it in use
    monkeypatch.setattr(audio_io, "LOOK_AGAIN_S", 0.0)
    monkeypatch.setattr(audio_io, "on_look", None)
    return card


def say(player: Player, seconds: float = 0.3) -> bool:
    piece = np.zeros(int(seconds * 24000), dtype=np.float32)
    return player.wait(player.play_stream(iter([piece]), 24000))


def test_a_headset_is_found_by_name_wherever_it_is_in_the_list(card):
    player = Player(name="Headset")
    say(player)
    card.there = card.listed = ["Monitor", "Speakers", "Headset"]
    say(player)
    assert card.written == {"Headset": 14400} and player.lost == ""


def test_a_headset_pulled_out_is_replaced_by_the_default_and_taken_up_again(card):
    said: list[tuple[str, str]] = []
    player = Player(name="Headset", tell=lambda kind, text: said.append((kind, text)))
    say(player)
    card.there.remove("Headset")
    say(player)
    say(player)
    assert card.written["Speakers"] == 14400 and player.lost == "other"
    assert [kind for kind, _ in said] == ["info"] and "“Headset” cannot be used" in said[0][1]  # said once
    card.there.append("Headset")
    say(player)
    assert card.written["Headset"] == 14400 and player.lost == "" and "can be used again" in said[-1][1]


def test_a_device_that_goes_in_the_middle_of_a_sentence_hands_the_rest_to_the_next(card):
    card.full = 4800
    player = Player(name="Headset")
    assert say(player) is True
    assert card.written["Headset"] + card.written["Speakers"] == 7200


def test_with_no_device_at_all_the_call_takes_its_time_and_the_pilot_is_told_once(card):
    card.there = []
    said: list[tuple[str, str]] = []
    player = Player(tell=lambda kind, text: said.append((kind, text)))
    started = time.monotonic()
    assert say(player) is True and say(player) is True
    assert time.monotonic() - started > 0.5  # nobody answers on top of it
    assert len(said) == 1 and said[0][0] == "error" and "still written here" in said[0][1]
    card.there = ["Speakers"]
    say(player)
    assert "can be used again" in said[-1][1] and card.written["Speakers"] > 0


def test_the_devices_are_not_listed_again_while_a_stream_is_open_nor_again_and_again(card, monkeypatch):
    with audio_io._stream_open():
        assert audio_io.look_again() is False
    assert audio_io.look_again() is True and card.restarts == 1
    monkeypatch.setattr(audio_io, "LOOK_AGAIN_S", 60.0)
    assert audio_io.look_again() is False


def test_a_sound_card_that_stops_taking_sound_does_not_hold_the_radio(card, monkeypatch):
    monkeypatch.setattr(audio_io, "STUCK_S", 0.2)
    gone = threading.Event()
    stream = SimpleNamespace(write=lambda block: gone.wait(20), abort=lambda: None)
    stuck = type("Stuck", (), {"__enter__": lambda self: stream, "__exit__": lambda self, *e: False})
    card.OutputStream = lambda **settings: stuck()
    player = Player()
    started = time.monotonic()
    say(player)
    assert time.monotonic() - started < 5 and player.lost == "all"
    gone.set()


def test_a_microphone_plugged_in_later_is_found_when_the_key_is_pressed(card):
    card.there = card.listed = ["Speakers"]
    opened = []

    def stream(**settings):
        opened.append(card._open(settings["device"]))
        return SimpleNamespace(start=lambda: None, stop=lambda: None, close=lambda: None)

    card.InputStream = stream
    recorder = Recorder(name="Headset")
    recorder.start()
    card.there.append("Headset")
    recorder.halt()
    recorder.start()
    assert opened == ["Speakers", "Headset"]


def test_a_device_kept_by_number_is_kept_by_its_name_from_now_on(card):
    assert voice_loop.named_devices(Audio(output_device=1)) == {"output_name": "Headset", "output_device": None}
    assert voice_loop.named_devices(Audio(output_device=9)) == {}
    assert voice_loop.named_devices(Audio(output_name="Speakers", output_device=1)) == {}


# ---- the key and what was said --------------------------------------------------------------------------------


def test_a_letter_let_go_with_shift_or_ctrl_down_is_let_go():
    ptt = key(lambda: None, lambda: None)
    ptt.key, ptt._held = keyboard.KeyCode.from_char("v"), None
    for pressed, released in (("v", "V"), ("V", "v")):
        ptt._on_press(keyboard.KeyCode.from_char(pressed))
        assert ptt.pressed.is_set()
        ptt._on_release(keyboard.KeyCode.from_char(released))
        assert not ptt.pressed.is_set()
    ptt._on_press(keyboard.KeyCode(vk=86, char="v"))
    ptt._on_release(keyboard.KeyCode(vk=86, char="\x16"))  # with Ctrl it is another character: the same key
    assert not ptt.pressed.is_set()
    ptt._on_press(keyboard.KeyCode.from_char("b"))
    assert not ptt.pressed.is_set()


def test_a_key_changed_while_it_is_held_is_let_go():
    ptt = key(lambda: None, lambda: None)
    ptt.key, ptt._held = keyboard.KeyCode.from_char("v"), None
    ptt._on_press(keyboard.KeyCode.from_char("v"))
    PushToTalk.set_key(ptt, "b")
    assert not ptt.pressed.is_set() and ptt.key == keyboard.KeyCode.from_char("b")


class Speaking(Microphone):
    """A microphone that records something else each time."""

    def __init__(self):
        super().__init__()
        self.said = 0

    def stop(self):
        self.halt()
        self.said += 1
        return np.full(16000, self.said / 10, dtype=np.float32)


def test_calls_made_while_another_is_answered_are_each_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    session = Session(Config(), emit=lambda event: None)
    session.recorder = Speaking()
    session.ptt = key(session._key_down, session._key_up)
    for _ in range(3):  # nothing takes the jobs meanwhile
        session.ptt.press()
        session.ptt.release()
    calls = [session.jobs.get(block=False)[1] for _ in range(3)]
    assert [round(float(call.audio[0]), 1) for call in calls] == [0.1, 0.2, 0.3]
    assert all(call.ended.is_set() and call.ended_at for call in calls)


# ---- the language model ---------------------------------------------------------------------------------------


def test_a_model_that_does_not_answer_is_given_up_on(monkeypatch):
    monkeypatch.setattr(llm, "LIMIT_S", 0.3)
    controller = llm.Controller(Llm(), "key")
    held = threading.Event()
    controller.client = SimpleNamespace(post=lambda url, json: held.wait(20))
    started = time.monotonic()
    with pytest.raises(llm.LlmSlow):
        controller.complete("system", "user")
    with llm.one_call():  # three questions for one call wait no longer than one
        for _ in range(3):
            with pytest.raises(llm.LlmSlow):
                controller.complete("system", "user")
    assert time.monotonic() - started < 2
    held.set()


@pytest.mark.parametrize(
    "status, body, said",
    [
        (200, {"error": {"message": "Provider returned error", "code": 502}}, "Provider returned error"),
        (200, {"choices": []}, "no text in it"),
        (200, None, "could not be read"),
        (401, {}, "the key is not valid"),
        (402, {}, "no credit left"),
        (404, {}, "does not exist"),
    ],
)
def test_trouble_at_the_service_is_said_in_plain_words(status, body, said):
    controller = llm.Controller(Llm(), "key")
    text = "<html>" if body is None else json.dumps(body)
    controller.client = SimpleNamespace(post=lambda url, json: httpx.Response(status, text=text))
    with pytest.raises(llm.LlmError, match=said):
        controller.complete("system", "user")


@pytest.mark.parametrize(
    "status, body, works",
    [
        (200, {"data": {"limit_remaining": None}}, True),
        (200, {"data": {"limit_remaining": 0}}, True),
        (401, {}, False),
        (500, {}, None),
    ],
)
def test_a_key_is_tested_when_it_is_entered(monkeypatch, status, body, works):
    monkeypatch.setattr(llm.httpx, "get", lambda url, **kw: httpx.Response(status, json=body))
    assert llm.check_key("sk-or-test")[0] is works


def test_a_key_that_cannot_be_tested_is_kept(monkeypatch):
    def offline(url, **kw):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(llm.httpx, "get", offline)
    works, text = llm.check_key("sk-or-test")
    assert works is None and "without being tested" in text


def test_a_call_nobody_read_is_asked_for_again_and_changes_nothing(tmp_path):
    from tests.test_radio_loop import FakeBridge, FakePlayer, FakePtt, FakeStt, FakeTts, make_db

    state = {"lat": 51.88, "lon": -0.37, "elevation_m": 160.0, "tail_number": "G-ABCD", "com1_khz": 132555, "on_ground": 1,
             "heading_mag": 250.0, "heading_true": 250.0, "zulu_seconds": 50400.0, "wx_qnh_pas": 101300.0,
             "wx_visibility_sm": 10.0, "wx_wind_alt_m": [150.0], "wx_wind_kt": [12.0], "wx_wind_dir": [260.0]}  # fmt: skip
    db = make_db(tmp_path)
    engine = voice_loop.Engine(db)

    class Silent:
        def __init__(self) -> None:
            self.histories: dict = {}

        def remember(self, *args):
            raise AssertionError("nothing was understood")

    class Parser:
        def parse(self, *args):
            raise llm.LlmSlow("The language model did not answer in time.")

    events: list[dict] = []
    before = json.dumps(engine.summary(), default=str)
    tts, player = FakeTts(), FakePlayer()
    call = Keyed(khz=132555, audio=np.full(16000, 0.2, dtype=np.float32), recording=True, ended_at=time.perf_counter())
    voice_loop._exchange(Config(), FakeBridge(state), db, voice_loop.AtisBook(), FakeStt("we are all set to leave you"), tts, Silent(),
                         player, FakePtt(), call, engine, Parser(), events.append)  # fmt: skip
    kinds = [event["type"] for event in events]
    assert kinds[:4] == ["pilot", "error", "atc", "coach"]
    said = events[2]
    assert said["text"].endswith("say again") and said["unread"] is True and player.played == 1
    assert "click" in events[3]["text"] and json.dumps(engine.summary(), default=str) == before


# ---- the app's server -----------------------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(server_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(voice_loop, "PROJECT_DIR", tmp_path)
    app = AppServer(Config(), 0, "token")
    server = server_module.serve(app._handle, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    app.address = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/?token=token"
    yield app
    server.shutdown()


def until(what, seconds: float = PATIENCE_S) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.01)
    return False


def test_the_talk_button_is_let_go_of_while_a_plan_is_fetched(app, monkeypatch):
    arrived = threading.Event()

    def fetch(user):
        arrived.wait(10)
        raise server_module.PlanError("no plan")

    monkeypatch.setattr(server_module, "fetch_simbrief", fetch)
    app.session.ready = True
    app.session.ptt = key(lambda: None, lambda: None)
    with connect(app.address) as window:
        window.send(json.dumps({"cmd": "ptt", "down": True}))
        assert until(app.session.ptt.pressed.is_set)
        window.send(json.dumps({"cmd": "simbrief", "user": "somebody"}))
        window.send(json.dumps({"cmd": "ptt", "down": False}))
        assert until(app.session.ptt.released.is_set) and not arrived.is_set()
        arrived.set()
        assert json.loads(window.recv(5)) == {"type": "error", "text": "no plan"}


def test_a_key_that_is_refused_is_not_kept(app, monkeypatch, tmp_path):
    kept = []
    monkeypatch.setattr(server_module, "save_key", kept.append)
    monkeypatch.setattr(app.session, "set_key", kept.append)
    for works in (False, None, True):
        monkeypatch.setattr(server_module, "check_key", lambda key, works=works: (works, "said"))
        with connect(app.address) as window:
            window.send(json.dumps({"cmd": "set_key", "key": f"sk-{works}"}))
            while (checked := json.loads(window.recv(5)))["type"] != "key_checked":
                pass
        assert checked["works"] is works and checked["saved"] is (works is not False)
    assert kept == ["sk-None", "sk-None", "sk-True", "sk-True"]


def test_the_start_asks_for_the_x_plane_folder_and_goes_on_with_it(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    sim = tmp_path / "X-Plane 12"
    (sim / navdata.APT_RELATIVE).parent.mkdir(parents=True)
    (sim / navdata.APT_RELATIVE).write_text("", encoding="utf-8")

    def open_airports(path, progress=None):
        if path != str(sim):
            raise navdata.NoXPlane("not found")
        return "airports"

    monkeypatch.setattr(voice_loop.AirportDB, "open", staticmethod(open_airports))
    events: list[dict] = []
    session = Session(Config(), emit=events.append)
    with pytest.raises(navdata.NoXPlane):  # from a terminal nobody could answer
        session._open_airports(Startup(events.append))
    session.ask_folder, opened = True, []
    thread = threading.Thread(target=lambda: opened.append(session._open_airports(Startup(events.append))), daemon=True)
    thread.start()
    assert until(lambda: {"type": "xplane_folder", "wanted": True} in events)
    with pytest.raises(ValueError, match="X-Plane 12 is not in"):
        session.use_xplane(str(tmp_path))
    session.use_xplane(str(sim))
    thread.join(5)
    assert opened == ["airports"] and events[-1] == {"type": "xplane_folder", "wanted": False}
    assert config_module.load_settings()["config"]["sim"]["xplane_path"] == str(sim)


# ---- how long the answers take --------------------------------------------------------------------------------


def test_the_review_says_how_long_the_answers_took(tmp_path):
    log = FlightLog()
    log.keep_journal(tmp_path)
    for seconds, source in ((2.0, "voice"), (6.04, "voice"), (2.4, "voice"), (0.3, "clicked"), (9.0, "copilot")):
        log.record({"type": "timings", "listen": 0.1, "think": 0.1, "voice": 0.1, "total": seconds, "source": source})
    records = [json.loads(line) for line in log.journal.read_text(encoding="utf-8").splitlines()]
    wait = flightreview.summary(records)["response"]
    assert wait == {"typical": 2.4, "slowest": 6.0, "calls": 3, "spoken": True}
    assert flightreview.response_text(wait) == "Time to the answer: usually 2.4 s, 6.0 s at the slowest (3 spoken calls)"
    assert flightreview.summary([])["response"] is None
    clicked = flightreview.response([{"type": "response", "seconds": 0.5, "source": "clicked"}])
    assert "1 clicked or typed call)" in flightreview.response_text(clicked)


def test_the_bar_says_how_much_is_downloaded_only_while_it_is():
    events: list[dict] = []
    startup = Startup(events.append)
    startup.step("speech_to_text")
    startup.downloading(484.2)
    startup.part(0.5)
    startup.step("voice")
    assert [event.get("download_mb") for event in events] == [None, 484, 484, None]
    assert [event["percent"] for event in events] == sorted(event["percent"] for event in events)


# ---- data that is wrong, half written or gone ----------------------------------------------------------------


def test_a_graphics_card_that_fails_in_flight_is_replaced_by_the_processor(monkeypatch):
    used: list[str] = []

    class Model:
        def __init__(self, device):
            self.device = device

        def transcribe(self, audio, **kw):
            used.append(self.device)
            if self.device == "cuda":
                raise RuntimeError("CUDA out of memory")
            return [SimpleNamespace(text=" request taxi ")], None

    def load(self, device, compute_type):
        self.model, self.device = Model(device), device

    monkeypatch.setattr(SpeechToText, "_load", load)
    stt = SpeechToText(Stt())
    stt._load("cuda", "float16")
    assert stt.transcribe(np.zeros(16000, dtype=np.float32)) == "request taxi"
    assert stt.transcribe(np.zeros(16000, dtype=np.float32)) == "request taxi" and used == ["cuda", "cpu", "cpu"]
    forced = SpeechToText(Stt(device="cuda"))
    with pytest.raises(RuntimeError):  # asked for by name: said, not replaced
        forced.transcribe(np.zeros(16000, dtype=np.float32))


def test_an_atis_that_expects_an_impossible_runway_says_nothing_of_it():
    assert datis.notes("TURBOJET ARRIVALS EXP RY 88.")[1] is None


def test_a_weather_file_read_while_it_is_written_is_read_again(tmp_path):
    folder = tmp_path / metar.FOLDER
    folder.mkdir(parents=True)
    file = folder / "metar-2026-12-16-10.00.txt"
    file.write_text("EGLL 161020Z 27010KT 9999 SCT030 10/05 Q1013\n", encoding="utf-8")
    store = metar.MetarStore(tmp_path)
    assert store.report("EGLL") and store.report("LFPG") is None
    with file.open("a", encoding="utf-8") as more:
        more.write("LFPG 161030Z 25008KT 9999 BKN020 09/04 Q1014\n")
    assert store.report("LFPG")


def test_a_headset_plugged_in_after_the_start_is_found_though_the_sound_library_has_an_old_list(card):
    """Before: it was found only after the app was started again: the library lists the devices once, when it starts."""
    card.there, card.listed = ["Speakers"], ["Speakers"]
    player = Player(name="Headset")
    card.there.append("Headset")
    say(player)
    assert card.written == {"Headset": 7200} and card.restarts == 1 and player.lost == ""
