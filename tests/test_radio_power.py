"""A radio with no power, or switched off, hears nothing and is not heard (radiopower.py). Reported of 0.55.0: "radios
heard with the aircraft powered down"."""

import random

import pytest

from proatc import config as config_module
from proatc.intents import Intent
from proatc.radio import SecondRadio, current_station
from proatc.radiopower import OFF_FOR_S, ON_FOR_S, RadioPower
from proatc.xpbridge import DATAREFS, XPBridge, other_radio, tuned_khz
from tests.sim import APPROACH, Rig

ON = {"aircraft_file": "Aircraft/Maker/A320/a320.acf", "bus_volts": [28.0, 28.0, 0, 0, 0, 0], "com1_power": 1, "com2_power": 1}
DARK = {**ON, "bus_volts": [0.0] * 6}


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def power(tmp_path):
    made = RadioPower(tmp_path / "data" / "radio-power.json", Clock())
    made.path = tmp_path / "data" / "radio-power.json"
    return made


def later(power, state, seconds=OFF_FOR_S + 1):
    power.off(state)
    power._clock.now += seconds
    return power.off(state)


def powered(power, state=ON):
    """The aircraft has shown for long enough that it reports its power."""
    assert later(power, state, ON_FOR_S + 1) == []


def test_no_volts_silences_both_radios_and_a_switch_its_own(power):
    powered(power)
    assert later(power, DARK) == [1, 2]
    assert power.off(ON) == []  # at once when it is back
    assert later(power, {**ON, "com1_power": 0}) == [1]
    assert later(power, {**ON, "com2_power": 0}) == [2]


def test_an_aircraft_that_never_shows_its_power_as_on_is_heard(power):
    """An add-on with electrics of its own: the sim's values stay at nothing for good."""
    own = {**ON, "bus_volts": [0.0] * 6, "com1_power": 0, "com2_power": 0}
    assert later(power, own, 3600) == []
    assert later(power, {"aircraft_file": "x.acf"}, 3600) == []  # nor one that says nothing of it
    nonsense = {**own, "bus_volts": float("nan"), "com1_power": float("nan"), "com2_power": float("inf")}
    assert later(power, nonsense, 3600) == [] and later(power, own) == []  # nor one that says it in no number
    # Volts that work and switches that do not: the volts alone count.
    assert later(power, {**own, "bus_volts": [28.0]}, ON_FOR_S + 1) == []
    assert later(power, own) == [1, 2]


def test_values_that_stand_only_while_the_aircraft_loads_prove_nothing(power):
    """The sim's own electrics are live for some seconds, and then the add-on writes zeros over them for good."""
    for _ in range(20):  # loaded again and again
        assert later(power, ON, ON_FOR_S / 2) == []
        assert later(power, {**DARK, "com1_power": 0, "com2_power": 0}, 600) == []
    assert not power.path.exists()


def test_a_running_or_moving_aircraft_with_no_radio_at_all_is_not_believed(power):
    powered(power)
    assert later(power, DARK) == [1, 2]
    assert later(power, {**DARK, "groundspeed_ms": 80.0}) == []
    assert later(power, {**DARK, "fuel_flow_kg_s": [0.0, 0.3, 0.0]}) == []
    assert later(power, {**DARK, "groundspeed_ms": 0.1, "fuel_flow_kg_s": [0.0, 0.0]}) == [1, 2]
    # One radio switched off with the other on is the pilot's doing, in the air too.
    assert later(power, {**ON, "com1_power": 0, "groundspeed_ms": 80.0}) == [1]


def test_a_moment_without_power_is_not_noticed(power):
    powered(power)
    assert later(power, DARK, OFF_FOR_S / 2) == [] and power.off(ON) == []
    assert later(power, DARK, OFF_FOR_S / 2) == []  # counted afresh
    assert later(power, {**ON, "bus_volts": [8.5]}, 60) == []  # starting an engine on the battery


def test_an_aircraft_seen_powered_once_is_silent_from_the_start_when_cold_and_dark(power):
    powered(power)
    again = RadioPower(power.path, Clock())
    assert later(again, DARK) == [1, 2]
    other = {**DARK, "aircraft_file": "Aircraft/Other/A320/a320.acf"}
    assert later(again, other) == []  # another maker's aircraft has shown nothing yet
    for broken in ("not json", "[]", '{"a": 3}', '"x"', "", '{"Aircraft/Maker/A320/a320.acf": [null, 4]}'):
        power.path.write_text(broken, encoding="utf-8")
        assert later(RadioPower(power.path, Clock()), DARK) == []


def test_it_can_be_switched_off(power):
    powered(power)
    power.enabled = False
    assert later(power, DARK) == []
    power.enabled = True
    assert later(power, DARK) == [1, 2]


ODD = [None, "", "28", True, -1, 0, 1, 28.0, float("nan"), float("inf"), [], [None], ["x", 24.0], [0.0] * 6, [28.0] * 6, {}]


def test_whatever_the_sim_says_only_an_aircraft_known_to_be_powered_down_is_silent(tmp_path):
    """Twenty thousand steps of an aircraft whose values come and go at random, true to the rules it must keep."""
    rng, clock = random.Random(7), Clock()
    power = RadioPower(tmp_path / "power.json", clock)
    files = ["a.acf", "b.acf", None, 5]
    last_on: dict = {}  # (aircraft, value) -> since when it has been on, as an outside witness sees it
    known, current, silent = set(), None, 0
    state = dict(ON)
    for _ in range(20000):
        if rng.random() < 0.3:
            key = rng.choice(["bus_volts", "com1_power", "com2_power", "groundspeed_ms", "fuel_flow_kg_s", "aircraft_file"])
            state[key] = rng.choice(files) if key == "aircraft_file" else rng.choice([*ODD, ON.get(key), ON.get(key)])
        clock.now += rng.choice([0.2, 1, 5, 40])
        off = power.off(state)
        assert set(off) <= {1, 2}
        name = str(state["aircraft_file"] or "")
        if name != current:
            current, last_on = name, {}
        for value in ("bus_volts", "com1_power", "com2_power"):
            given = state[value]
            live = [one for one in (given if isinstance(given, list) else [given]) if type(one) in (int, float) and one == one]
            is_on = any(5 <= one < 1e9 for one in live) if value == "bus_volts" else bool(live) and 0 < abs(live[0]) < 1e9
            if not is_on:
                last_on.pop(value, None)
            elif clock.now - last_on.setdefault(value, clock.now) >= ON_FOR_S:
                known.add((name, value))
        for number in off:
            silent += 1
            assert name and ((name, "bus_volts") in known or (name, f"com{number}_power") in known)
            assert "bus_volts" not in last_on or f"com{number}_power" not in last_on  # live and switched on: never silent
    assert silent > 500  # it was not all heard


def test_the_sim_is_asked_and_the_snapshot_says_which_radios_are_off():
    assert {"com1_power", "com2_power", "bus_volts", "aircraft_file"} <= set(DATAREFS)
    bridge = XPBridge()
    bridge.power = RadioPower(None, Clock())
    bridge._state = dict(ON)
    assert bridge.snapshot()["radios_off"] == []
    bridge.power._clock.now += ON_FOR_S + 1
    assert bridge.snapshot()["radios_off"] == []
    bridge._state = dict(DARK)
    bridge.snapshot()
    bridge.power._clock.now += 10
    assert bridge.snapshot()["radios_off"] == [1, 2]


def test_a_radio_that_is_off_has_no_frequency():
    state = {"com1_khz": 118505, "com2_khz": 121755, "com_selection": 6, "com2_listen": 1, "com2_volume": 1.0}
    assert tuned_khz(state) == 118505 and other_radio(state)["listening"]
    assert tuned_khz({**state, "radios_off": [1]}) is None and other_radio({**state, "radios_off": [1]})["listening"]
    assert tuned_khz({**state, "radios_off": [2]}) == 118505 and not other_radio({**state, "radios_off": [2]})["listening"]


@pytest.fixture
def rig(tmp_path):
    made = Rig(tmp_path, copilot="full", chatter="busy", khz=APPROACH, miles_out=30)
    yield made
    made.stop()


def test_nobody_is_heard_and_nobody_answers_with_the_power_off(rig):
    """The whole radio loop: chatter, controllers, the ATIS, the copilot and a call of the pilot's."""
    rig.bridge.override["radios_off"] = [1, 2]
    rig.run_until(180)
    assert not rig.said("atc") and not rig.said("chatter") and not rig.said("atis") and not rig.said("pilot")
    rig.click("Radio check", Intent("radio_check"))
    rig.run_until(200)
    assert not rig.said("atc")
    assert any("COM1 is off or has no power" in event.text for event in rig.said("info"))
    rig.bridge.override.clear()
    rig.click("Radio check", Intent("radio_check"))
    rig.run_until(230)
    assert rig.said("atc")


def test_no_station_is_shown_while_it_is_off(rig):
    raw = rig.bridge.snapshot()
    assert current_station(rig.db, raw)[1] is not None
    assert current_station(rig.db, {**raw, "radios_off": [1]}) == (None, None)
    assert isinstance(rig.session.second_radio, SecondRadio)


def test_the_setting_is_applied_to_the_running_app(rig, tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    rig.bridge.power, rig.session.ready = RadioPower(), True
    for on in (False, True):
        rig.session.apply_settings({"atc": {"radio_power": on}})
        assert rig.bridge.power.enabled is on and rig.session.config.atc.radio_power is on


def flaky(tmp_path, seed: int, copilot: str = "full", seconds: float = 480.0) -> list[str]:
    """A flight coming in to land whose radios lose their power and get it back at random moments: during calls, readbacks,
    hand-offs and retuning. What is wrong, if anything."""
    rng = random.Random(seed)
    if copilot == "off":  # nobody follows a hand-off: with approach from the start
        rig = Rig(tmp_path, miles_out=40, khz=APPROACH, copilot=copilot, chatter="busy", seed=seed)
    else:
        rig = Rig(tmp_path, copilot=copilot, auto_tune=True, chatter="busy", seed=seed)
        rig.check_in_first()
    problems, dead = [], []
    try:
        now = 0.0
        while now < seconds:
            now += rng.uniform(2, 40)
            rig.run_until(now)
            off = rng.choice([[1, 2], [1, 2], [1], [2]])
            rig.bridge.override["radios_off"] = off
            if rng.random() < 0.5:
                rig.click("Radio check", Intent("radio_check"))
            start, now = now, now + rng.choice([0.5, 3, 20, 60])
            rig.run_until(now)
            rig.bridge.override.clear()
            if 1 in off:
                dead.append((start, now))
        rig.run_until(now + 60)
        before = len(rig.said("atc"))
        rig.click("Radio check", Intent("radio_check"))
        rig.run_until(now + 100)
        if len(rig.said("atc")) == before:
            problems.append("nobody answers once the power is back")
        for item in rig.said("atc") + rig.said("chatter"):
            if any(start + 1.5 < item.t < end for start, end in dead):  # what had begun as the power went is allowed
                problems.append(f"{item.type} at {item.t:.1f} s on a dead radio: {item.text}")
        return problems + rig.errors()
    finally:
        rig.stop()


@pytest.mark.parametrize("seed", range(6))
def test_power_lost_at_any_moment_of_a_flight_leaves_nothing_stuck(tmp_path, seed):
    assert flaky(tmp_path, seed, copilot=("full", "off")[seed % 2]) == []
