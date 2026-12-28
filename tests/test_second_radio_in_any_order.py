"""What is heard on the radio that is only listened to, and what is written for a pilot who types a wish.

The audio panel is changed at random, as pilots do; the same is worked out here in the plainest way. The language model that
puts a typed wish into words is made up and answers anything at all: what the pilot is then given to say must still be a call.
"""

import json
import random

import numpy as np

from proatc import phrasing
from proatc.atis import AtisBook
from proatc.clock import REAL
from proatc.config import Config
from proatc.navdata import AirportDB, build_index
from proatc.radio import SecondRadio

from .hostile import NASTY
from .test_ifr import at

# Two airports ten miles apart, each with a recording of its weather.
APT = """A
1200 test

1    100 0 0 EGXX Westfield
1302 icao_code EGXX
100 45.00 1 1 0.25 1 3 0  09 51.0000 -1.0200 0 0 3 2 1 0 27 51.0000 -0.9800 0 0 3 2 1 0
1050 128600 Westfield ATIS
1054 118100 Westfield Tower

1    300 0 0 EGYY Northwood
1302 icao_code EGYY
100 45.00 1 1 0.25 1 3 0  09 51.1500 -1.0200 0 0 3 2 1 0 27 51.1500 -0.9800 0 0 3 2 1 0
1050 126350 Northwood ATIS
1054 119100 Northwood Tower
""".splitlines()
RECORDED = {128600: "Westfield", 126350: "Northwood"}


class Speaker:
    """A loudspeaker on the test's own clock. `on_air`: the words of what is playing."""

    def __init__(self) -> None:
        self.now, self.ends, self.gain, self.words = 0.0, 0.0, 0.0, ""
        self.made: dict[int, str] = {}

    @property
    def playing(self) -> bool:
        return self.now < self.ends

    def play_stream(self, pieces, rate) -> int:
        samples = np.concatenate(list(pieces))
        self.gain = float(np.max(np.abs(samples)))
        self.words, self.ends = self.made[len(samples)], self.now + len(samples) / rate
        return 1

    def stop(self) -> None:
        self.ends = 0.0

    # the voice

    def speak(self, text, voice=None, speed=None):
        length = 20_000 + len(self.made)
        self.made[length] = text
        return np.ones(length, dtype=np.float32), 1000


class Clock:
    def __init__(self, speaker: Speaker) -> None:
        self.monotonic = lambda: speaker.now
        self.wait = REAL.wait


def test_the_second_radio_plays_the_recording_it_is_tuned_to_and_only_while_it_is_listened_to(tmp_path):
    path = tmp_path / "airports.db"
    (tmp_path / "apt.dat").write_text("\n".join(APT), encoding="utf-8")
    build_index(tmp_path / "apt.dat", path)
    db = AirportDB(path)
    for seed in range(60):
        rng, speaker, told = random.Random(seed), Speaker(), []
        config = Config()
        config.radio.enabled = False
        raw = {**at(51.05, -1.0, 2000), "com1_khz": 118100, "com2_khz": 128600, "com_selection": 6, "com1_listen": 1, "com2_listen": 1,
               "com1_volume": 1.0, "com2_volume": 1.0, "radios_off": [], "paused": 0, "zulu_seconds": 43200.0,
               "wx_wind_dir_true": 270, "wx_wind_kt": 10, "wx_qnh_pa": 101320.0, "wx_qnh_pas": 101320.0}  # fmt: skip
        bridge = type("Bridge", (), {"connected": True, "snapshot": lambda self, raw=raw: dict(raw)})()
        radio = SecondRadio(bridge, db, speaker, speaker, AtisBook(), config, told.append, Clock(speaker), engine=None)
        silent = 0.0
        for _ in range(250):
            speaker.now += 0.5
            if rng.random() < 0.12:
                what = rng.choice(("com1_khz", "com2_khz", "com2_khz", "com_selection", "com1_listen", "com2_listen", "com2_volume",
                                   "radios_off", "paused", "setting", "sim"))  # fmt: skip
                if what == "setting":
                    config.atc.second_radio = not config.atc.second_radio
                elif what == "sim":
                    bridge.connected = not bridge.connected
                else:
                    raw[what] = rng.choice({"com1_khz": (118100, 128600, 126350), "com2_khz": (119100, 128600, 126350, 121500),
                                            "com_selection": (6, 6, 7), "com2_volume": (0.0, 0.2, 1.0), "radios_off": ([], [], [2], [1])}
                                           .get(what, (0, 1, 1) if what != "paused" else (0, 0, 1)))  # fmt: skip
            radio.tick()
            other = 1 if raw["com_selection"] == 7 else 2
            mine = None if 3 - other in raw["radios_off"] else raw[f"com{3 - other}_khz"]  # what is heard already
            khz = raw[f"com{other}_khz"]
            listened = (
                bridge.connected and config.atc.second_radio and not raw["paused"] and raw[f"com{other}_listen"]
                and raw[f"com{other}_volume"] and other not in raw["radios_off"] and khz != mine and khz in RECORDED
            )  # fmt: skip
            if not listened:
                assert not speaker.playing, f"radio {other} is not listened to on {khz}, and {speaker.words[:20]!r} is heard"
                silent = 0.0
                continue
            if speaker.playing:
                assert RECORDED[khz] in speaker.words, f"on {khz}, {speaker.words[:30]!r} is heard and not {RECORDED[khz]}"
                assert 0 < speaker.gain < 1, "it is as loud as the radio that is talked on"
                silent = 0.0
            else:
                silent += 0.5
                assert silent <= 3, (
                    f"radio {other} is on the recording of {RECORDED[khz]}, and nothing has been heard for {silent} s"
                )
        shown = [event for event in told if event["type"] == "atis"]
        assert all(RECORDED[round(float(event["mhz"]) * 1000)] in event["text"] for event in shown), "shown on another frequency"


# ---- a wish, typed ---------------------------------------------------------------------------------------------------------

OPENING = "Westfield Tower, World four five one, "
CALLS = [
    {"label": "Request taxi", "text": OPENING + "request taxi", "intent": {"intent": "request_taxi"}},
    {"label": "Flight following", "text": OPENING + "request flight following to {destination}", "needs": "destination",
     "intent": {"intent": "flight_following", "destination": None}},
    {"label": "Yes, ready", "text": OPENING + "affirm", "answers": True, "intent": {"intent": "affirm"}},
    {"label": "No, not ready", "text": OPENING + "negative", "answers": True, "intent": {"intent": "negative"}},
]  # fmt: skip

ANSWERED = (*NASTY, 0, 1, 2, 3, 4, 5, -1, True, "2", "Leeds", "request taxi", OPENING + "request taxi", "")


def test_a_wish_becomes_a_call_or_a_reason_whatever_the_model_answers():
    """Never half a call, another station's name, a blank left open, or the same words with another meaning."""
    before = json.dumps(CALLS)
    for seed in range(4000):
        rng = random.Random(seed)
        answer: object = {
            key: rng.choice(ANSWERED)
            for key in rng.sample(("choice", "destination", "call", "unclear", "other"), rng.randint(0, 4))
        }
        if rng.random() < 0.1:
            answer = rng.choice(ANSWERED)
        try:
            text = json.dumps(answer)
        except (TypeError, ValueError):
            continue
        text = rng.choice(("", "Sure! ", "```json\n")) + text[: rng.choice((None, None, None, 20))]
        got = phrasing.phrase("I want to go", "Westfield Tower", OPENING, CALLS, lambda system, user, text=text: text)
        if "note" in got:
            assert got["note"].strip(), f"no reason is given for {text!r}"
            continue
        said = got["text"]
        assert said.startswith(OPENING) and said[len(OPENING) :].strip(), f"{text!r} became {said!r}"
        assert said.count("Westfield Tower") == 1 and "{destination}" not in said, f"{text!r} became {said!r}"
        if got["intent"] is not None:
            call = next(call for call in CALLS if call["intent"]["intent"] == got["intent"]["intent"])
            place = got["intent"].get("destination")
            assert said == call["text"].replace("{destination}", str(place)), f"{said!r} is taken for {got['intent']}"
        assert json.dumps(CALLS) == before, "the calls offered next are changed by this one"


def test_yes_and_no_are_never_taken_for_one_another():
    for text, meant in (("yes", "affirm"), ("yes we are ready", "affirm"), ("affirmative", "affirm"), ("no", "negative"),
                        ("negative, not ready", "negative"), ("not yet", "negative"), ("no, not correct", "negative")):  # fmt: skip
        got = phrasing.phrase(text, "Westfield Tower", OPENING, CALLS)
        assert got.get("intent", {}).get("intent") == meant, f"{text!r} became {got}"
