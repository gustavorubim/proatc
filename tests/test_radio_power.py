"""A radio with no power, or switched off, hears nothing and is not heard (radiopower.py). Reported of 0.55.0: "radios
heard with the aircraft powered down"."""

import pytest

from proatc import config as config_module
from proatc.intents import Intent
from proatc.radio import SecondRadio, current_station
from proatc.radiopower import OFF_FOR_S, RadioPower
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


def test_no_volts_silences_both_radios_and_a_switch_its_own(power):
    assert power.off(ON) == []
    assert later(power, DARK) == [1, 2]
    assert power.off(ON) == []  # at once when it is back
    assert later(power, {**ON, "com1_power": 0}) == [1]
    assert later(power, {**ON, "com2_power": 0}) == [2]


def test_an_aircraft_that_never_shows_its_power_as_on_is_heard(power):
    """An add-on with electrics of its own: the sim's values stay at nothing for good."""
    own = {**ON, "bus_volts": [0.0] * 6, "com1_power": 0, "com2_power": 0}
    assert later(power, own, 3600) == []
    assert later(power, {"aircraft_file": "x.acf"}, 3600) == []  # nor one that says nothing of it
    # Volts that work and switches that do not: the volts alone count.
    assert later(power, {**own, "bus_volts": [28.0]}, 60) == []
    assert later(power, own) == [1, 2]


def test_a_moment_without_power_is_not_noticed(power):
    power.off(ON)
    assert later(power, DARK, OFF_FOR_S / 2) == [] and power.off(ON) == []
    assert later(power, DARK, OFF_FOR_S / 2) == []  # counted afresh
    assert later(power, {**ON, "bus_volts": [8.5]}, 60) == []  # starting an engine on the battery


def test_an_aircraft_seen_powered_once_is_silent_from_the_start_when_cold_and_dark(power):
    power.off(ON)
    again = RadioPower(power.path, Clock())
    assert later(again, DARK) == [1, 2]
    other = {**DARK, "aircraft_file": "Aircraft/Other/A320/a320.acf"}
    assert later(again, other) == []  # another maker's aircraft has shown nothing yet
    power.path.write_text("not json", encoding="utf-8")
    assert later(RadioPower(power.path, Clock()), DARK) == []


def test_it_can_be_switched_off(power):
    power.off(ON)
    power.enabled = False
    assert later(power, DARK) == []


def test_the_sim_is_asked_and_the_snapshot_says_which_radios_are_off():
    assert {"com1_power", "com2_power", "bus_volts", "aircraft_file"} <= set(DATAREFS)
    bridge = XPBridge()
    bridge.power = RadioPower(None, Clock())
    bridge._state = dict(ON)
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
