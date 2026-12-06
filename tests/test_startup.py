"""The loading bar while the engine starts: a percentage from the real steps of start-up, the downloads' bytes
within them, and the detailed lines kept out of the window but in the journal."""

from __future__ import annotations

import hashlib
import sys
import types

import httpx
import pytest

from proatc import config as config_module
from proatc import server, startup, stt, tts
from proatc.config import Config, Stt
from proatc.flightlog import FlightLog
from proatc.server import AppServer


def percents(events: list[dict]) -> list[int]:
    return [event["percent"] for event in events if event["type"] == "loading"]


# ---- the steps ------------------------------------------------------------------------------------------------


def test_each_step_moves_the_bar_to_where_its_share_begins_and_the_end_is_100():
    sent: list[dict] = []
    progress = startup.Startup(sent.append, {"one": 10, "two": 30, "three": 60})
    progress.step("one")
    progress.step("two")
    progress.step("three")
    progress.done()
    assert percents(sent) == [0, 10, 40, 100]


def test_a_download_moves_the_bar_through_its_step_and_never_back():
    sent: list[dict] = []
    progress = startup.Startup(sent.append, {"before": 20, "download": 50, "after": 30})
    progress.step("before")
    progress.step("download")
    for fraction in (0.0, 0.1, 0.1, 0.5, 0.3, 1.0, 2.0):  # repeated, backwards and past the end
        progress.part(fraction)
    progress.step("after")
    assert percents(sent) == [0, 20, 25, 45, 70]
    assert percents(sent) == sorted(set(percents(sent)))


def test_the_bar_says_100_only_when_start_up_is_over():
    sent: list[dict] = []
    progress = startup.Startup(sent.append, {"only": 1})
    progress.step("only")
    progress.part(1.0)
    assert percents(sent) == [0, 99]
    progress.done()
    assert percents(sent)[-1] == 100


def test_the_steps_are_the_ones_load_takes_in_its_order():
    source = (config_module.PROJECT_DIR / "src" / "proatc" / "voice_loop.py").read_text(encoding="utf-8")
    load = source[source.index("    def load(self)") :]
    load = load[: load.index("\n    def ", 10)]
    places = [load.index(f'startup.step("{name}")') for name in startup.STEPS]
    assert places == sorted(places)
    assert "startup.done()" in load


# ---- the downloads --------------------------------------------------------------------------------------------


class Served:
    def __init__(self, body: bytes, pieces: int = 4):
        self.body, self.pieces = body, pieces
        self.headers = {"content-length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        return None

    def iter_bytes(self, size):
        step = len(self.body) // self.pieces
        for start in range(0, len(self.body), step):
            yield self.body[start : start + step]


def test_the_voice_files_report_how_much_of_them_is_on_disk(tmp_path, monkeypatch):
    model, voices = tmp_path / "model.onnx", tmp_path / "voices.bin"
    bodies = {model: b"m" * 300, voices: b"v" * 100}
    monkeypatch.setattr(tts, "DOWNLOADS", {model: "https://example.invalid/m", voices: "https://example.invalid/v"})
    monkeypatch.setattr(tts, "SHA256", {path: hashlib.sha256(body).hexdigest() for path, body in bodies.items()})
    monkeypatch.setattr(tts, "SIZES", {path: len(body) for path, body in bodies.items()})
    monkeypatch.setattr(httpx, "stream", lambda method, url, **kwargs: Served(bodies[model if url.endswith("m") else voices]))
    seen: list[float] = []
    tts.download_models(report=lambda line: None, progress=seen.append)
    assert seen == sorted(seen) and seen[0] > 0 and seen[-1] == 1.0
    assert seen[3] == 0.75  # the model is three quarters of the bytes


def test_a_voice_file_already_there_is_not_counted(tmp_path, monkeypatch):
    model, voices = tmp_path / "model.onnx", tmp_path / "voices.bin"
    model.write_bytes(b"m" * 300)
    body = b"v" * 100
    monkeypatch.setattr(tts, "DOWNLOADS", {model: "https://example.invalid/m", voices: "https://example.invalid/v"})
    monkeypatch.setattr(tts, "SHA256", {voices: hashlib.sha256(body).hexdigest()})
    monkeypatch.setattr(tts, "SIZES", {model: 300, voices: 100})
    monkeypatch.setattr(httpx, "stream", lambda *args, **kwargs: Served(body))
    seen: list[float] = []
    tts.download_models(report=lambda line: None, progress=seen.append)
    assert seen == [0.25, 0.5, 0.75, 1.0]


@pytest.fixture
def hub(monkeypatch):
    """faster-whisper and the Hugging Face hub, stood in for: nothing is downloaded."""
    calls: dict = {"cached": False, "snapshot": []}

    def download_model(name, local_files_only=False, cache_dir=None, revision=None):
        if local_files_only and not calls["cached"]:
            raise FileNotFoundError("not in the cache")
        return cache_dir

    def snapshot_download(repository, tqdm_class=None, **kwargs):
        calls["snapshot"].append((repository, kwargs))
        # As huggingface_hub 2.x does: a bar for the files, one for the bytes arrived, one for those written, which
        # each file adds its size to as it starts. The network's are counted often, the disk's in large pieces.
        files = tqdm_class(total=2, desc="Fetching 2 files")
        arrived = tqdm_class(desc="Downloading bytes", total=0, initial=0, unit="B")
        written = tqdm_class(desc="Reconstructing (incomplete total...)", total=0, initial=0, unit="B")
        written.total = 400  # the small file starts first
        arrived.update(100)
        written.total = 1000
        for _ in range(3):
            arrived.update(300)
        written.update(900)
        written.update(100)
        files.update(2)
        return "folder"

    utils = types.ModuleType("faster_whisper.utils")
    utils.download_model = download_model
    utils._MODELS = {"small.en": "Systran/faster-whisper-small.en"}
    package = types.ModuleType("faster_whisper")
    package.utils = utils
    monkeypatch.setitem(sys.modules, "faster_whisper", package)
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", utils)
    hub_module = types.ModuleType("huggingface_hub")
    hub_module.snapshot_download = snapshot_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub_module)
    monkeypatch.setattr(stt, "_expected_bytes", lambda repository, revision: calls.get("expected", 0))
    return calls


def test_the_speech_model_already_on_this_computer_is_not_fetched(hub):
    hub["cached"] = True
    seen: list[float] = []
    assert stt.fetch(Stt(), seen.append) is False
    assert hub["snapshot"] == [] and seen == []


def test_the_speech_model_reports_the_bytes_written_as_it_downloads(hub):
    seen: list[float] = []
    assert stt.fetch(Stt(), seen.append) is True
    repository, kwargs = hub["snapshot"][0]
    assert repository == "Systran/faster-whisper-small.en" and kwargs["revision"] == stt.REVISIONS["small.en"]
    assert kwargs["allow_patterns"] == list(stt.MODEL_FILES)
    assert seen == [0.25, 0.4, 0.7, 1.0, 1.0, 1.0, 1.0]


def test_the_hubs_size_of_the_model_keeps_the_bar_from_running_ahead(hub):
    # The first file to start may be a small one: until every file has added its size, the hub's sum is the whole.
    hub["expected"] = 2000
    seen: list[float] = []
    stt.fetch(Stt(), seen.append)
    assert seen == [0.05, 0.2, 0.35, 0.5, 0.5, 0.5, 1.0]


def test_a_model_in_a_folder_is_not_fetched(hub, tmp_path):
    assert stt.fetch(Stt(model=str(tmp_path)), lambda done: None) is False
    assert hub["snapshot"] == []


# ---- the window and the journal -------------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(server, "PROJECT_DIR", tmp_path)
    return AppServer(Config(), 0, "token")


def test_a_window_that_opens_late_is_told_only_how_far_start_up_is(app):
    for percent in range(0, 60, 5):
        app.emit({"type": "loading", "percent": percent})
    assert not any(event["type"] == "loading" for event in app.backlog)
    assert app._loading == {"type": "loading", "percent": 55}


def test_a_failed_start_is_said_plainly_in_the_window(app, monkeypatch):
    def load():
        raise RuntimeError("model.bin did not download as published (its checksum differs). Try again later.")

    monkeypatch.setattr(app.session, "load", load)
    monkeypatch.setattr(app, "_state_loop", lambda: None)
    monkeypatch.setattr(app, "_sweep_loop", lambda: None)
    with pytest.raises(RuntimeError):
        app.run()
    errors = [event["text"] for event in app.backlog if event["type"] == "error"]
    assert errors == ["Pro ATC could not start: model.bin did not download as published (its checksum differs). Try again later."]


def test_the_start_up_lines_are_kept_in_the_journal_and_the_percentages_are_not():
    log = FlightLog()
    log.record({"type": "status", "text": "Speech-to-text on CUDA."})
    log.record({"type": "loading", "percent": 40})
    assert [entry["type"] for entry in log.entries()] == ["status"]


def test_indexing_the_airports_reports_how_much_of_the_files_is_read(tmp_path):
    from proatc.navdata import build_index

    def airports(first: int) -> str:
        rows = ["A", "1100 Version", ""]
        for number in range(first, first + 1200):
            rows += [f"1 100 0 0 X{number:04d} Field {number}",
                     "100 30.00 1 0 0.00 0 0 0 09 10.0 20.0 0 0 0 0 0 0 27 10.0 20.01 0 0 0 0 0 0", ""]  # fmt: skip
        return "\n".join(rows) + "99\n"

    first, second = tmp_path / "custom.dat", tmp_path / "apt.dat"
    first.write_text(airports(0), encoding="utf-8")
    second.write_text(airports(5000), encoding="utf-8")
    seen: list[float] = []
    assert build_index([first, second], tmp_path / "index.sqlite", seen.append) == 2400
    assert len(seen) == 4 and seen == sorted(seen) and 0 < seen[0] < 0.5 < seen[-1] <= 1
