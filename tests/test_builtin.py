"""The built-in language model (builtin.py): nothing until it is asked for, a download that is checked, and a server that
ends with the engine. The server here is a stand-in; the real ones were run by hand."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import textwrap
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from proatc import builtin
from proatc.builtin import MODELS, Builtin, BuiltinError, Cancelled, Download, fetch, program, unpack
from proatc.config import Config
from proatc.voice_loop import Session

from .whole_app import PATIENCE_S

FILE = bytes(range(256)) * 9000  # 2.3 MB: more than two pieces
SUM = hashlib.sha256(FILE).hexdigest()


def until(what, seconds=PATIENCE_S):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def site():
    """A site that has FILE under every name. `ranges`: what parts were asked for; `whole`: it gives no parts."""

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            asked = self.headers.get("Range")
            server.ranges.append(asked)
            start = int(asked[6:-1]) if asked and not server.whole else 0
            body = server.body[start:]
            self.send_response(206 if asked and not server.whole else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[: server.cut] if server.cut else body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    server.ranges, server.whole, server.cut, server.body = [], False, 0, FILE
    server.url = f"http://127.0.0.1:{server.server_address[1]}/model"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def test_a_download_is_kept_only_when_it_is_what_was_published(site, tmp_path):
    seen = []
    path = fetch(Download(site.url, "model.gguf", len(FILE), SUM), tmp_path, seen.append)
    assert path.read_bytes() == FILE and seen[-1] == len(FILE) and not list(tmp_path.glob("*.part"))
    fetch(Download(site.url, "model.gguf", len(FILE), SUM), tmp_path)
    assert len(site.ranges) == 1  # it is there: not downloaded again
    site.body = FILE[:-1] + b"x"
    with pytest.raises(BuiltinError, match="checksum"):
        fetch(Download(site.url, "other.gguf", len(FILE), SUM), tmp_path)
    assert [p.name for p in tmp_path.iterdir()] == ["model.gguf"]


@pytest.mark.parametrize("whole", [False, True])
def test_a_download_goes_on_from_where_it_stopped(site, tmp_path, whole):
    what = Download(site.url, "model.gguf", len(FILE), SUM)
    stops = iter([False, True])
    with pytest.raises(Cancelled):
        fetch(what, tmp_path, stop=lambda: next(stops, True))
    kept = (tmp_path / "model.gguf.part").stat().st_size
    assert 0 < kept < len(FILE)
    site.whole = whole  # a site that sends it all again: it is not put behind what is there
    assert fetch(what, tmp_path).read_bytes() == FILE
    assert site.ranges[-1] == f"bytes={kept}-"


def test_a_download_needs_room_on_the_disk(site, tmp_path):
    with pytest.raises(BuiltinError, match="free space"):
        fetch(Download(site.url, "model.gguf", 10**17, SUM), tmp_path)
    assert not site.ranges


def test_nothing_in_an_archive_is_written_outside_its_folder(tmp_path):
    name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    for kind in ("zip", "tar.gz"):
        archive, folder = tmp_path / f"server.{kind}", tmp_path / kind / "server"
        if kind == "zip":
            with zipfile.ZipFile(archive, "w") as packed:
                packed.writestr("../../out.txt", "x")
                packed.writestr(f"build/{name}", "x")
            unpack(archive, folder)
            assert program(folder) is not None
        else:
            with tarfile.open(archive, "w:gz") as packed:
                for path in ("../../out.txt", f"build/{name}"):
                    info = tarfile.TarInfo(path)
                    info.size = 1
                    packed.addfile(info, io.BytesIO(b"x"))
            with pytest.raises(tarfile.FilterError):
                unpack(archive, folder)
            assert program(folder) is None
        assert all(tmp_path / "zip" / "server" in path.parents for path in tmp_path.rglob("out.txt"))


def test_every_download_is_pinned():
    for what in [model.download for model in MODELS]:
        assert "/resolve/" in what.url and "/main/" not in what.url and len(what.sha256) == 64 and what.size > 10**9
    for name, size, sha256 in builtin.SERVERS.values():
        assert name.endswith((".zip", ".tar.gz")) and size > 10**7 and len(sha256) == 64


# ---- the server ------------------------------------------------------------------------------------------------------

STAND_IN = """
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class Page(BaseHTTPRequestHandler):
    def do_GET(self): self.answer({"status": "ok"})
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers["Authorization"] != "Bearer " + os.environ["LLAMA_API_KEY"]: return self.answer({}, 401)
        self.answer({"choices": [{"message": {"content": "request_climb"}}]})
    def answer(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *args): pass
HTTPServer(("127.0.0.1", int(sys.argv[1])), Page).serve_forever()
"""


def stand_in(folder: Path, monkeypatch=None) -> None:
    """Have `builtin` run the stand-in in place of llama.cpp's server, with a model of a few bytes."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "server.py").write_text(STAND_IN, encoding="utf-8")
    for model in MODELS:
        (folder / model.download.file).write_bytes(b"x")
    run = lambda server, model, port, graphics: [sys.executable, str(folder / "server.py"), str(port)]  # noqa: E731
    found = lambda self: Path(sys.executable)  # noqa: E731
    if monkeypatch:
        monkeypatch.setattr(builtin, "command", run)
        monkeypatch.setattr(Builtin, "_server", found)
        # The app gives way to the sim; the stand-in must not give way to the other tests: on a computer with every core
        # busy with them it got no turn within a minute.
        monkeypatch.setattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0, raising=False)
    else:
        builtin.command, Builtin._server = run, found


def alive(pid: int) -> bool:
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        state = Path(f"/proc/{pid}/stat")
        return not (state.exists() and state.read_text().rsplit(")", 1)[1].split()[0] == "Z")
    listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True)
    return f'"{pid}"' in listed.stdout


@pytest.fixture
def models(tmp_path, monkeypatch):
    stand_in(tmp_path / "language", monkeypatch)
    made = Builtin(tmp_path / "language")
    yield made
    made.close()


def test_the_server_runs_only_while_it_is_wanted(models):
    assert models.address() is None and models.status()["state"] == "off" and models._process is None
    assert models.use(MODELS[0].key)
    assert until(lambda: models.state == "ready")
    url, key = models.address()
    assert url.startswith("http://127.0.0.1:") and len(key) > 20
    pid = models._process.pid
    assert models.use(MODELS[0].key) and models._process.pid == pid  # in use already: left alone
    assert models.use(MODELS[1].key) and models._process.pid != pid and until(lambda: not alive(pid))
    pid = models._process.pid
    models.stop()
    assert models.address() is None and until(lambda: not alive(pid))


def test_a_server_that_ends_is_started_again_but_not_for_ever(models):
    told = []
    models.tell = lambda kind, text: told.append(text)
    models.use(MODELS[0].key)
    for _ in range(builtin.STARTS_AGAIN):
        assert until(lambda: models.state == "ready")
        before, address = models._process, models.address()
        before.kill()
        assert until(lambda b=before: models._process is not b)
        assert until(lambda a=address: models.address() not in (None, a))
    models._process.kill()
    assert until(lambda: models.state == "failed") and models.address() is None
    assert "keeps stopping" in told[-1] and models.status()["note"] == told[-1]


@pytest.mark.parametrize("ends", ["os._exit(3)", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"])
def test_the_server_ends_with_an_engine_that_crashes(tmp_path, ends):
    script = f"""
        import os, sys, time
        from pathlib import Path
        from proatc.builtin import MODELS, Builtin
        from tests.test_builtin import stand_in
        folder = Path(sys.argv[1])
        stand_in(folder)
        models = Builtin(folder)
        models.use(MODELS[0].key)
        while models.state != "ready": time.sleep(0.02)
        print(models._process.pid, flush=True)
        {ends}
        time.sleep(30)
    """
    root = Path(__file__).resolve().parents[1]
    path = os.pathsep.join([str(root / "src"), str(root)])
    ran = subprocess.run([sys.executable, "-c", textwrap.dedent(script), str(tmp_path / "language")], capture_output=True, text=True,
                         timeout=180, cwd=root, env={**os.environ, "PYTHONPATH": path})  # fmt: skip
    pid = int(ran.stdout.split()[0])
    assert until(lambda: not alive(pid))


def test_a_model_is_removed_and_the_server_with_the_last_one(models):
    models.server_folder.mkdir()
    models.use(MODELS[0].key)
    assert until(lambda: models.state == "ready")
    models.remove(MODELS[0].key)
    assert models.state == "off" and not (models.folder / MODELS[0].download.file).exists() and models.server_folder.exists()
    for model in MODELS[1:]:
        models.remove(model.key)
    assert not models.server_folder.exists()


# ---- in the app ------------------------------------------------------------------------------------------------------


@pytest.fixture
def session(tmp_path, monkeypatch):
    from proatc import config

    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(config, "openrouter_key", lambda: None)
    stand_in(tmp_path / "language", monkeypatch)
    events: list[dict] = []
    made = Session(Config(), emit=events.append)
    made.builtin.folder, made.events = tmp_path / "language", events
    yield made
    made.close()


def test_a_model_is_used_once_it_is_downloaded_and_not_before(session, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(Builtin, "_download", lambda self, model: go.wait(10))
    session.builtin_model("use", MODELS[0].key)
    assert session.builtin.status()["fetching"] == MODELS[0].key
    assert session.config.llm.provider == "openrouter" and session.builtin._process is None
    with pytest.raises(ValueError, match="already"):
        session.builtin_model("use", MODELS[1].key)
    go.set()
    assert until(lambda: session.controller is not None)
    assert session.config.llm.provider == "builtin" and session.controller.builtin and session.parser.small
    assert session.parser.parse("we could do with something higher", on_ground=False).intent == "request_climb"
    pid = session.builtin._process.pid
    session.builtin_model("remove", MODELS[0].key)
    assert session.config.llm.provider == "openrouter" and session.controller is None and until(lambda: not alive(pid))


def test_a_download_that_fails_changes_nothing(session, monkeypatch):
    def fail(self, model):
        raise BuiltinError("There is not enough free space on the disk.")

    monkeypatch.setattr(Builtin, "_download", fail)
    session.builtin_model("use", MODELS[0].key)
    assert until(lambda: session.builtin.fetching is None)
    assert session.config.llm.provider == "openrouter" and session.builtin.status()["note"].startswith("There is not enough")
    assert {"type": "error", "text": "There is not enough free space on the disk."} in session.events


def test_calls_are_read_again_after_the_server_was_started_again(session):
    session.apply_settings({"llm": {"provider": "builtin", "builtin_model": MODELS[0].key}})
    assert until(lambda: session.controller is not None)
    first = session.controller
    first.histories["tower"] = [{"role": "user", "content": "x"}]
    session.builtin._process.kill()
    assert until(lambda: session.controller is not None and session.controller is not first)
    assert session.controller.url != first.url and session.controller.histories["tower"]


def test_a_model_of_the_users_own_is_tried_and_a_poor_one_is_told(session, site):
    answer = {"choices": [{"message": {"content": '{"call": "acknowledge"}'}}]}

    class Page(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session.apply_settings({"llm": {"provider": "local", "local_url": f"http://127.0.0.1:{server.server_address[1]}/v1"}})
    assert until(lambda: session.model_test is not None)
    server.shutdown()
    assert session.model_test["enough"] is False and session.model_test["right"] == 0 and session.model_test["of"] == 12


def test_another_device_can_not_download_or_remove_a_model():
    from proatc.server import PRIVATE_STATE, REMOTE_COMMANDS, SLOW_COMMANDS

    assert "builtin" not in REMOTE_COMMANDS and {"builtin", "model_test"} <= set(PRIVATE_STATE) and "builtin" in SLOW_COMMANDS


def test_a_language_model_whose_program_was_taken_away_is_said_to_have_failed(models, monkeypatch):
    """Before: with the program gone (an antivirus program takes it) the app said for ever that the model was starting."""
    told = []
    models.tell = lambda kind, text: told.append(text)
    models.use(MODELS[0].key)
    assert until(lambda: models.state == "ready")
    monkeypatch.setattr(Builtin, "_server", lambda self: None)
    models._process.kill()
    assert until(lambda: models.state == "failed"), models.state
    assert "could not be started" in models.status()["note"] and models.address() is None
