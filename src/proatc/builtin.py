"""The built-in language model: a small one that runs on this computer, with no key, no cost and nothing sent out.

It is off until it is asked for. Then the server that runs it (llama.cpp's own, for this kind of computer) and the model
chosen are downloaded, each checked against the checksum it was published with. The server answers on this computer only,
to the engine only (a key made anew at every start), and ends with the engine however the engine ends.

Only models that read radio calls well enough are on the list: they were measured with `bench.FRESH` and `bench.HELD_OUT`
through `smallmodel.SmallParser`, the way they are used here.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .config import MODELS_DIR

if TYPE_CHECKING:
    from typing import Any

log = logging.getLogger(__name__)

FOLDER = MODELS_DIR / "language"


class BuiltinError(Exception):
    """Something the user can be told as it is."""


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Download:
    url: str
    file: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Model:
    key: str
    name: str
    download: Download
    memory_gb: float  # what the server takes with it, on the processor
    right: int  # of bench.HELD_OUT, calls in words it was never prepared for: understood exactly
    asked: int  # and of the others: not understood, and said so (the rest were taken for another call)
    seconds: float  # a call on four cores of a desktop processor, usually
    licence: str
    page: str


def _hugging_face(repo: str, revision: str, file: str, size: int, sha256: str) -> Download:
    return Download(f"https://huggingface.co/{repo}/resolve/{revision}/{file}", file, size, sha256)


MODELS = (
    Model("gemma-4-e2b", "Gemma 4 E2B", _hugging_face(
        "unsloth/gemma-4-E2B-it-GGUF", "0314792d7f1f7e229411f620751375812bb9faf2", "gemma-4-E2B-it-Q4_K_M.gguf", 3106738272,
        "740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8"),
        3.1, 44, 7, 0.3, "Apache 2.0", "https://huggingface.co/google/gemma-4-E2B-it"),
    Model("nanbeige-4.3-3b", "Nanbeige 4.3 3B", _hugging_face(
        "Nanbeige/Nanbeige4.3-3B-GGUF", "fe50591c889c2beeb957f0bc39a9bec23783846f", "Nanbeige4.3-3B-Q4_K_M.gguf", 2793675360,
        "13e6af49c47760a4f05cb438ca6d0828ff351f937e9f3fd78ae87a54b23c67d8"),
        6.0, 35, 10, 1.4, "Apache 2.0", "https://huggingface.co/Nanbeige/Nanbeige4.3-3B-GGUF"),
    Model("qwen-3.5-2b", "Qwen 3.5 2B", _hugging_face(
        "unsloth/Qwen3.5-2B-GGUF", "f6d5376be1edb4d416d56da11e5397a961aca8ae", "Qwen3.5-2B-Q4_K_M.gguf", 1280835840,
        "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223"),
        2.3, 32, 22, 0.3, "Apache 2.0", "https://huggingface.co/Qwen/Qwen3.5-2B"),
)  # fmt: skip
MEASURED_WITH = 60  # calls in bench.HELD_OUT
BY_KEY = {model.key: model for model in MODELS}

BUILD = "b13368"  # llama.cpp release 1.2.0. The Vulkan builds hold the processor's code too: one download serves both.
SERVERS = {
    ("win32", "x64"): ("win-vulkan-x64.zip", 30696248, "77549767d85ad0fa04d8c5823394baad7b24ee032e2f444b065c65d51e125a07"),
    ("win32", "arm64"): ("win-vulkan-arm64.zip", 18888251, "2ec662c8493b390b331fd7ac5162a7841f8c41555422f30767326817c0947400"),
    ("linux", "x64"): ("ubuntu-vulkan-x64.tar.gz", 29003767, "cf3808175fe69d93f2b5283a9585638603cb61a7b4e6bb7e03fc2f8994ebddd5"),
    ("linux", "arm64"): (
        "ubuntu-vulkan-arm64.tar.gz", 24392530, "fc115b1915440b027e787cbeb323afca71c79f461ac3e264f0df744b0c4f31be"),
    ("darwin", "arm64"): ("macos-arm64.tar.gz", 17629551, "615d610946ca893197d29d6fe4fced29db4a65aafc06c6883617902cdf8b066c"),
}  # fmt: skip

THREADS = 4  # so that the sim keeps the other cores
# The server keeps what it has worked out of a text in the place it was sent to: one each for the instructions on the ground,
# those in the air, and anything else. A call then costs its own few words, not the instructions again.
GROUND_SLOT, AIR_SLOT, FREE_SLOT = 0, 1, 2
CONTEXT = 4096  # for each
READY_WITHIN_S = 120.0
STARTS_AGAIN = 3  # after ending by itself, and no more than that within `STEADY_S`
STEADY_S = 300.0
SPARE_BYTES = 500_000_000  # left free on the disk


def server_download() -> Download | None:
    """The server for this computer; None where there is none (a Mac with an Intel processor)."""
    machine = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower(), "")
    found = SERVERS.get((sys.platform, machine))
    if not found:
        return None
    name, size, sha256 = found
    file = f"llama-{BUILD}-bin-{name}"
    return Download(f"https://github.com/ggml-org/llama.cpp/releases/download/{BUILD}/{file}", file, size, sha256)


# ---- downloads ------------------------------------------------------------------------------------------------------


def fetch(what: Download, folder: Path, arrived: Callable[[int], None] = lambda n: None,
          stop: Callable[[], bool] = lambda: False, client: Any=None) -> Path:  # fmt: skip
    """Download a file into `folder`, and give it its name only when it is whole and as it was published. What an earlier
    try left is carried on with. `arrived` is told how many bytes are there; `stop` ends it, keeping what came."""
    import httpx

    path = folder / what.file
    if path.exists():
        return path
    folder.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    digest, done = hashlib.sha256(), 0
    if partial.exists() and partial.stat().st_size <= what.size:
        with open(partial, "rb") as handle:
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
                done += len(chunk)
                if stop():
                    raise Cancelled
    if shutil.disk_usage(folder).free < what.size - done + SPARE_BYTES:
        raise BuiltinError(f"There is not enough free space on the disk: {what.size / 1e9:.1f} GB are needed.")
    if done < what.size:
        headers = {"Range": f"bytes={done}-"} if done else {}
        with (client or httpx).stream("GET", what.url, headers=headers, follow_redirects=True, timeout=60) as response:
            response.raise_for_status()
            if done and response.status_code != 206:  # the server starts from the beginning: so does the file
                digest, done = hashlib.sha256(), 0
            with open(partial, "ab" if done else "wb") as handle:
                for chunk in response.iter_bytes(1 << 20):
                    if stop():
                        raise Cancelled
                    handle.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if done > what.size:
                        break
                    arrived(done)
    if done < what.size:
        raise BuiltinError(f"The download of {what.file} ended early. Try again: it goes on from where it stopped.")
    if done != what.size or digest.hexdigest() != what.sha256:
        partial.unlink(missing_ok=True)
        raise BuiltinError(f"{what.file} did not download as published (its checksum differs). Try again later.")
    partial.replace(path)
    return path


def unpack(archive: Path, folder: Path) -> None:
    """The server's files, in `folder` once they are all there. Nothing in the archive can be written outside it."""
    fresh = folder.with_name(folder.name + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as packed:
            packed.extractall(fresh)
    else:
        with tarfile.open(archive) as packed:  # the "data" filter keeps every file inside
            packed.extractall(fresh, filter="data")
    if program(fresh) is None:
        shutil.rmtree(fresh, ignore_errors=True)
        raise BuiltinError("The language model's server was not in its download.")
    shutil.rmtree(folder, ignore_errors=True)
    fresh.replace(folder)


def program(folder: Path) -> Path | None:
    name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    return next((path for path in sorted(folder.rglob(name)) if path.is_file()), None) if folder.exists() else None


# ---- ending with the engine -----------------------------------------------------------------------------------------


def _tie_windows(process: subprocess.Popen) -> int | None:
    """Put the server in a job that Windows ends as soon as the engine is gone, a crash included. The handle returned
    is that job: it must be kept."""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("LimitFlags", wintypes.DWORD), ("sizes", ctypes.c_size_t * 2),
                    ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]  # fmt: skip

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    kernel.CreateJobObjectW.restype = ctypes.c_void_p
    kernel.SetInformationJobObject.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    job = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (
        job
        and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
        and kernel.AssignProcessToJobObject(job, int(process._handle))  # type: ignore[attr-defined]  # Windows only
    ):
        log.warning("the language model's server is not tied to the engine (error %s)", ctypes.get_last_error())  # type: ignore[attr-defined]
    return job


# Outlives both by a second at most: it ends the server when the engine is gone, and itself when the server is.
WATCHER = 'while kill -0 "$1" 2>/dev/null; do kill -0 "$2" 2>/dev/null || exit 0; sleep 1; done; kill -9 "$2" 2>/dev/null'


def tie(process: subprocess.Popen) -> int | subprocess.Popen | None:
    """See that the server ends when this process does, however it does. What is returned must be kept."""
    try:
        if sys.platform == "win32":
            return _tie_windows(process)
        return subprocess.Popen(["/bin/sh", "-c", WATCHER, "sh", str(os.getpid()), str(process.pid)], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)  # fmt: skip
    except OSError:
        log.exception("could not tie the language model's server to the engine")
        return None


# ---- the model in use -----------------------------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def command(server: Path, model: Path, port: int, graphics: bool) -> list[str]:
    return [
        str(server), "-m", str(model), "--host", "127.0.0.1", "--port", str(port),
        "-c", str(CONTEXT * 3), "-np", "3", "--no-kv-unified", "--swa-full", "-t", str(max(1, min(THREADS, (os.cpu_count() or 2) - 1))),
        "--cache-ram", "0",
        "--reasoning-budget", "0", "--jinja", "--no-ui", "--no-slots", "--offline",
        *(("-ngl", "99") if graphics else ("-ngl", "0", "--device", "none")),
    ]  # fmt: skip


class Builtin:
    """The models on this computer and the server that runs the one in use."""

    def __init__(
        self,
        folder: Path = FOLDER,
        changed: Callable[[], None] = lambda: None,
        tell: Callable[[str, str], None] = lambda *_: None,
    ) -> None:
        self.folder = folder
        self.changed = changed  # the address or the state changed
        self.tell = tell  # ("info" | "error", what happened)
        self.state = "off"  # or "starting", "ready", "failed"
        self.model: Model | None = None  # the one in use, or being started
        self.graphics = False
        self.url = self.key = ""
        self.fetching: Model | None = None
        self.progress = 0.0
        self.note = ""  # why it failed, or why a download did
        self._lock = threading.RLock()
        self._stop_fetch = threading.Event()
        self._process: subprocess.Popen | None = None
        self._tied: int | subprocess.Popen | None = None
        self._found: Path | None = None
        self._run = 0  # counts the starts: a watcher of an earlier one has nothing to say any more
        self._ended: list[float] = []
        self._closed = False

    # -- what is here --

    @property
    def server_folder(self) -> Path:
        return self.folder / f"server-{BUILD}"

    def _server(self) -> Path | None:
        """The server's program. Looked for once: the app asks what is installed every second."""
        if self._found is None or not self._found.exists():
            self._found = program(self.server_folder)
        return self._found

    def installed(self, model: Model) -> bool:
        return (self.folder / model.download.file).exists() and self._server() is not None

    def status(self) -> dict:
        return {
            "available": server_download() is not None,
            "state": self.state,
            "model": self.model.key if self.model else None,
            "fetching": self.fetching.key if self.fetching else None,
            "progress": round(self.progress, 3),
            "note": self.note,
            "measured_with": MEASURED_WITH,
            "models": [
                {"key": m.key, "name": m.name, "size_gb": round(m.download.size / 1e9, 1), "memory_gb": m.memory_gb, "right": m.right, "asked": m.asked,
                 "seconds": m.seconds, "licence": m.licence, "page": m.page, "installed": self.installed(m)}
                for m in MODELS
            ],
        }  # fmt: skip

    # -- downloading --

    def install(self, key: str, then: Callable[[Model], None]) -> None:
        """Download what is missing for this model, in the background, and then call `then`."""
        model = BY_KEY.get(key)
        if model is None:
            raise ValueError("There is no built-in model of that name.")
        with self._lock:
            if self.fetching:
                raise ValueError("A language model is being downloaded already.")
            self.fetching, self.progress, self.note = model, 0.0, ""
            self._stop_fetch.clear()
        threading.Thread(target=self._install, args=(model, then), name="language-model", daemon=True).start()

    def _install(self, model: Model, then: Callable[[Model], None]) -> None:
        note, done = "", False
        try:
            self._download(model)
            done = True
        except Cancelled:
            pass
        except BuiltinError as error:
            note = str(error)
        except Exception as error:  # the network, the disk
            log.exception("the language model could not be downloaded")
            note = f"The download did not finish ({type(error).__name__}). Try again: it goes on from where it stopped."
        with self._lock:
            self.fetching, self.note = None, note
        if note:
            self.tell("error", note)
        self.changed()
        if done and not self._closed:
            then(model)

    def _download(self, model: Model) -> None:
        server = server_download()
        if server is None:
            raise BuiltinError("There is no built-in language model for this kind of computer.")
        parts = ([server] if self._server() is None else []) + [model.download]
        whole, before, shown = sum(part.size for part in parts), 0, -1

        def arrived(done: int) -> None:
            nonlocal shown
            self.progress = min((before + done) / whole, 1.0)
            if int(self.progress * 100) != shown:
                shown = int(self.progress * 100)
                self.changed()

        for part in parts:
            path = fetch(part, self.folder, arrived, self._stop_fetch.is_set)
            if part is server:
                unpack(path, self.server_folder)
                path.unlink(missing_ok=True)
            before += part.size

    def cancel(self) -> None:
        self._stop_fetch.set()

    def remove(self, key: str) -> None:
        """Delete a model from this computer, and the server with the last of them."""
        model = BY_KEY.get(key)
        if model is None:
            raise ValueError("There is no built-in model of that name.")
        if self.fetching is model:
            raise ValueError("Stop the download first.")
        if self.model is model:
            self.stop()
        path = self.folder / model.download.file
        for file in (path, path.with_name(path.name + ".part")):
            self._unlink(file)
        if not self.fetching and not any((self.folder / m.download.file).exists() for m in MODELS):
            shutil.rmtree(self.server_folder, ignore_errors=True)
        self.changed()

    @staticmethod
    def _unlink(path: Path) -> None:
        for attempt in range(20):  # Windows lets go of a file a moment after the program that had it open has ended
            try:
                path.unlink(missing_ok=True)
                return
            except PermissionError:
                if attempt == 19:
                    raise BuiltinError(f"{path.name} is in use and could not be deleted.") from None
                time.sleep(0.1)

    # -- running --

    def use(self, key: str, graphics: bool = False) -> bool:
        """Start the server with this model, in the background. False when it is not on this computer."""
        model = BY_KEY.get(key)
        if model is None or not self.installed(model):
            self.stop()
            return False
        with self._lock:
            if self.model is model and self.graphics == graphics and self.state in ("starting", "ready"):
                return True
            self.stop()
            self.model, self.graphics, self._ended = model, graphics, []
            self._start()
        return True

    def _start(self) -> None:
        if self._closed or self.model is None:
            return
        port, self.key = free_port(), secrets.token_urlsafe(24)
        self.url = f"http://127.0.0.1:{port}/v1/chat/completions"
        self.state, self.note = "starting", ""
        self._run += 1
        flags = 0
        if sys.platform == "win32":  # no window, and the sim goes first when the processor is busy
            flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        server, log_file = self._server(), self.folder / "server.log"
        try:
            if server is None:  # taken away while it ran, by an antivirus program for one
                raise FileNotFoundError("its program is gone")
            with open(log_file, "wb") as out:  # allowed(write): the program's own log
                self._process = subprocess.Popen(
                    command(server, self.folder / self.model.download.file, port, self.graphics), stdin=subprocess.DEVNULL, stdout=out,
                    stderr=subprocess.STDOUT, creationflags=flags, cwd=str(server.parent),
                    env={**os.environ, "LLAMA_API_KEY": self.key})  # not on the command line, which others can read  # fmt: skip
            self._tied = tie(self._process)
        except OSError as error:
            log.exception("the language model's server could not be started")
            self._process, self.state, self.note = None, "failed", f"The built-in language model could not be started ({error})."
            self.changed()
            return
        threading.Thread(target=self._watch, args=(self._process, self._run, port), name="language-server", daemon=True).start()
        self.changed()

    def _healthy(self, port: int) -> bool:
        import httpx

        try:
            # allowed(whole answer): the program this app started, on this computer
            return httpx.get(f"http://127.0.0.1:{port}/health", timeout=2, trust_env=False).status_code == 200
        except httpx.HTTPError:
            return False

    def _watch(self, process: subprocess.Popen, run: int, port: int) -> None:
        """Say when the server is ready, and start it again if it ends by itself."""
        until = time.monotonic() + READY_WITHIN_S
        while process.poll() is None and time.monotonic() < until and not self._healthy(port):
            time.sleep(0.2)
        with self._lock:
            if run != self._run:
                return
            if process.poll() is None:
                if time.monotonic() >= until:
                    process.kill()
                else:
                    self.state = "ready"
        if self.state == "ready":
            self.changed()
        process.wait()
        with self._lock:
            if run != self._run or self._closed:
                return
            now = time.monotonic()
            self._ended = [at for at in self._ended if now - at < STEADY_S] + [now]
            log.warning("the language model's server ended by itself (code %s)", process.returncode)
            if len(self._ended) <= STARTS_AGAIN:
                self._start()
                return
            self.state, self._process = "failed", None
            self.note = "The built-in language model keeps stopping. There may be too little memory for it: try a smaller one."
        self.tell("error", self.note)
        self.changed()

    def address(self) -> tuple[str, str] | None:
        """Where it can be asked, and the key to ask with; None while it cannot."""
        with self._lock:
            return (self.url, self.key) if self.state == "ready" else None

    def stop(self) -> None:
        """End the server. Nothing is asked of it: it holds nothing that is worth keeping."""
        with self._lock:
            process, self._process = self._process, None
            self._run += 1
            self.state, self.model, self.url, self.key = "off", None, "", ""
        if process and process.poll() is None:
            process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(1.5)

    def close(self) -> None:
        self._closed = True
        self.cancel()
        self.stop()
