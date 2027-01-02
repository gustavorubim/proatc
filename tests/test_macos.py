"""macOS. The first tests run everywhere, with macOS named in: what a Mac user is told and where files go. The
rest run only on a Mac (the macOS runner in CI): the system's own libraries, permissions and key listener, which
no stand-in can show."""

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from proatc import aircraftlink, cli, system_check
from proatc.config import private
from proatc.traffic import sim_targets
from proatc.xpbridge import XPBridge, _Ref

on_mac = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS itself")


class Devices:
    """sounddevice, with one speaker and one microphone."""

    def query_devices(self, kind=None):
        speaker = {"name": "MacBook Speakers", "max_output_channels": 2, "max_input_channels": 0}
        microphone = {"name": "MacBook Microphone", "max_output_channels": 0, "max_input_channels": 1}
        if kind:
            return speaker if kind == "output" else microphone
        return [speaker, microphone]


# ---- everywhere, with macOS named ------------------------------------------------------------------------------


@pytest.mark.parametrize(("access", "ok"), [("granted", True), ("denied", False), ("unknown", None)])
def test_the_push_to_talk_key_check_follows_input_monitoring(access, ok):
    check = system_check.keyboard(True, "darwin", {}, lambda: access)
    assert check["ok"] is ok
    assert check["fix"] == ("" if ok else system_check.INPUT_MONITORING_FIX)
    assert "Input Monitoring" in system_check.INPUT_MONITORING_FIX


def test_a_key_listener_that_did_not_start_is_said_before_any_permission():
    check = system_check.keyboard(False, "darwin", {}, lambda: "granted")
    assert check["ok"] is False and "Hold to talk" in check["fix"]


def test_a_mac_user_is_told_where_to_allow_the_microphone():
    def silent():
        class NoInputs(Devices):
            def query_devices(self, kind=None):
                return [{"name": "MacBook Speakers", "max_output_channels": 2, "max_input_channels": 0}]

        return NoInputs()

    microphone = {c["id"]: c for c in system_check.sound("darwin", silent)}["microphone"]
    assert microphone["ok"] is False and "Privacy & Security, Microphone" in microphone["fix"]
    assert "Privacy" not in {c["id"]: c for c in system_check.sound("win32", silent)}["microphone"]["fix"]


def test_a_missing_sound_library_on_a_mac_says_to_reinstall():
    def broken():
        raise OSError("PortAudio library not found")

    library = system_check.sound("darwin", broken)[0]
    assert library["ok"] is False and "Reinstall Pro ATC" in library["fix"]


def test_a_mac_is_told_at_start_up_what_failed_and_windows_is_not():
    checks = system_check.this_computer(True, "darwin", {}, lambda: "denied", Devices)
    notes = system_check.startup_notes(checks, "darwin")
    assert len(notes) == 1 and "Input Monitoring" in notes[0]
    assert system_check.startup_notes(checks, "win32") == []


def test_journals_are_looked_for_in_application_support(monkeypatch):
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    folders = cli._journal_folders()
    assert folders[-1] == Path.home() / "Library" / "Application Support" / "Pro ATC" / "engine" / "logs" / "journal"


def test_the_toliss_redirect_is_refused_with_its_reason_on_a_mac(monkeypatch):
    monkeypatch.setattr(aircraftlink.sys, "platform", "darwin")
    assert aircraftlink.redirect_status() == "unavailable"
    with pytest.raises(ValueError, match="only be led to Pro ATC on Windows"):
        aircraftlink.ask_for_redirect(True)


def test_empty_values_from_the_sim_do_not_stop_the_traffic_or_the_atis():
    """Reported from macOS and Linux: null in the sim's values failed the ATIS ('bad operand type for abs():
    NoneType') and every call to the tower when ready for departure."""
    bridge = XPBridge()
    refs = ("tcas_lat", "tcas_lon", "tcas_ele_m", "vs_fpm")
    bridge._refs = {n: _Ref(key, n, "float" if key == "vs_fpm" else "float_array") for n, key in enumerate(refs)}
    update = {"0": [0.0, None, 51.0], "1": [0.0, None, -1.0], "2": [0.0, None, 300.0], "3": None}
    bridge._handle(json.loads(json.dumps({"type": "dataref_update_values", "data": update})))
    raw = bridge.snapshot()
    assert "vs_fpm" not in raw
    assert [target.index for target in sim_targets(raw)] == [2]


# ---- on a Mac ----------------------------------------------------------------------------------------------------


@on_mac
def test_macos_answers_whether_keys_may_be_heard():
    import ctypes

    # A system framework is not a file on disk on current macOS (it is in the shared cache), but it loads.
    assert hasattr(ctypes.cdll.LoadLibrary(system_check.IOKIT), "IOHIDCheckAccess")
    assert system_check.input_monitoring() in ("granted", "denied", "unknown")


@on_mac
def test_the_checks_of_this_mac_run_and_say_something_for_each_item():
    checks = system_check.this_computer(True)
    assert [c["id"] for c in checks] == ["sound_library", "speakers", "microphone", "keyboard"]
    assert all(c["text"] for c in checks)
    assert checks[0]["ok"] is True, checks[0]["text"]  # PortAudio comes with the sounddevice wheel


@on_mac
@pytest.mark.real_keyboard
def test_the_push_to_talk_listener_can_be_made_on_a_mac():
    from proatc.ptt import PushToTalk

    ptt = PushToTalk("ctrl_r")  # made, not started: starting it would ask macOS for Input Monitoring
    ptt.press()
    assert ptt.pressed.is_set()
    ptt.release()
    assert ptt.released.is_set()


@on_mac
def test_private_files_are_kept_to_this_user(tmp_path):
    folder, file = tmp_path / "engine", tmp_path / "settings.json"
    folder.mkdir()
    file.write_text("{}")
    private(folder)
    private(file)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE(file.stat().st_mode) == 0o600


@on_mac
def test_the_journal_folder_is_the_one_the_app_writes_on_a_mac():
    assert cli._journal_folders()[-1].is_relative_to(Path.home() / "Library" / "Application Support")
    assert os.name == "posix"
