"""What the app remembers is not lost. One save after a settings file that was damaged, or that another program held for a
moment, kept only that save's own change: the callsign, the SimBrief account, the paired devices and every setting were
gone."""

import json
import os
import pathlib

import pytest

from proatc import config, server

EVERYTHING = {"callsign": "BAW123", "simbrief_user": "someone", "remote_devices": [{"hash": "x"}],
              "config": {"tts": {"speed": 1.1}, "ptt": {"key": "f13"}}}  # fmt: skip


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "BUSY_WAIT_S", 0.001)
    monkeypatch.delenv("SIMBRIEF_USER", raising=False)
    config.save_settings(EVERYTHING)
    return tmp_path


@pytest.mark.parametrize("damage", ['{"callsign": "BAW1', "", "[1, 2]", "\0\0\0"])
def test_a_damaged_file_is_made_good_from_the_copy(folder, damage):
    config.settings_path().write_text(damage, encoding="utf-8")
    assert config.load_settings()["callsign"] == "BAW123"
    config.save_overrides({"tts": {"speed": 1.2}})
    kept = json.loads(config.settings_path().read_text(encoding="utf-8"))
    assert kept["callsign"] == "BAW123" and kept["simbrief_user"] == "someone"
    assert kept["config"] == {"tts": {"speed": 1.2}, "ptt": {"key": "f13"}}
    assert "remote_devices" not in kept  # a device forgotten since the copy was made is not let in again


def test_a_file_that_cannot_be_read_is_not_written_over(folder, monkeypatch):
    real, tries = pathlib.Path.read_text, [0]

    def held(self, *args, **kwargs):
        if self.name == "settings.json" and tries[0] > 0:
            tries[0] -= 1
            raise PermissionError(13, "in use")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", held)
    tries[0] = 2  # a moment: waited out
    config.save_settings({"callsign": "N512SR"})
    assert config.load_settings() == {**EVERYTHING, "callsign": "N512SR"}
    tries[0] = 10**6  # for good: said, and nothing lost
    with pytest.raises(OSError):
        config.save_settings({"callsign": "N1"})
    tries[0] = 0
    assert config.load_settings()["callsign"] == "N512SR"


def test_closed_in_the_middle_of_a_save_the_old_file_is_whole(folder, monkeypatch):
    def killed(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        config.save_settings({"callsign": "N1"})
    assert config.load_settings() == EVERYTHING


def test_the_copy_goes_beside_the_file_it_is_a_copy_of(folder, monkeypatch, tmp_path_factory):
    """A test that ended while a save ran in the background left its made-up settings in the project's own folder."""
    elsewhere, write = tmp_path_factory.mktemp("elsewhere"), config.write_whole

    def then_the_folder_changes(path, text):
        write(path, text)
        monkeypatch.setattr(config, "PROJECT_DIR", elsewhere)

    monkeypatch.setattr(config, "write_whole", then_the_folder_changes)
    config.save_settings({"callsign": "N1"})
    assert not list(elsewhere.iterdir()) and (folder / "settings.copy.json").exists()


def test_the_key_is_written_the_same_way(folder, monkeypatch):
    (folder / ".env").write_text("OTHER=1\nOPENROUTER_API_KEY=old\n", encoding="utf-8")
    monkeypatch.setattr(server, "PROJECT_DIR", folder)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    server.save_key("new")
    assert (folder / ".env").read_text(encoding="utf-8") == "OTHER=1\nOPENROUTER_API_KEY=new\n"
    assert sorted(path.name for path in folder.iterdir()) == [".env", "settings.copy.json", "settings.json"]


def test_one_setting_this_version_does_not_know_does_not_take_the_others_with_it(folder):
    config.save_settings({"config": {"ptt": {"key": "f13"}, "tts": {"speed": 9.0, "engine": "kokoro"},
                                     "atc": {"from_the_future": 1, "holding": "never"}, "later": {"x": 1}, "sim": 3}})  # fmt: skip
    loaded = config.load_config()
    assert (loaded.ptt.key, loaded.atc.holding, loaded.tts.engine) == ("f13", "never", "kokoro")
    assert loaded.tts.speed == config.Config().tts.speed


def test_the_key_and_the_settings_are_closed_to_other_users_before_anything_is_in_them(folder, monkeypatch):
    """Before: on macOS and Linux every user of the computer could read the key. Windows has no such permissions, so this
    looks at what is asked for, not at what the disk then says."""
    closed: list[tuple[str, int]] = []
    monkeypatch.setattr(config, "private", lambda path: closed.append((path.name, path.stat().st_size)))
    monkeypatch.setattr(server, "PROJECT_DIR", folder)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    server.save_key("new")
    config.save_settings({"callsign": "N512SR"})
    assert {(".env.new", 0), ("settings.json.new", 0)} <= set(closed)
