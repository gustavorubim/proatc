"""Local text-to-speech. Two engines: Kokoro (ONNX), the default, and Phonon, which is on trial.

Kokoro makes a whole sentence before any of it can be played. Phonon hands over sound in pieces
while it is still working, so a controller starts to speak a fraction of a second after the reply
is known (see `stream`, and `Player.play_stream`).

Voices are named the same way for both: accent (a American, b British), then f or m, then a name:
`am_michael`, `bf_Maeve`. A voice the current engine does not have is replaced by one of the same
accent and sex, so the settings survive a change of engine.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Iterator
from typing import TYPE_CHECKING, Protocol

import numpy as np

from .config import MODELS_DIR, Tts
from .voices import LOCAL_VOICES, language, voice_for

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

KOKORO_DIR = MODELS_DIR / "kokoro"
MODEL_FILE = KOKORO_DIR / "kokoro-v1.0.onnx"
VOICES_FILE = KOKORO_DIR / "voices-v1.0.bin"
# Installed, selectable by hand, but never picked for a controller. af_nicole whispers: through the radio she is
# four decibels below every other voice, and the breathiest of them.
NOVELTY = ("am_santa", "af_nicole")
LEVEL_DB = -20.0  # how loud every voice's speech is made, before the radio effect (dBFS, over the speech only)
RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
DOWNLOADS = {MODEL_FILE: f"{RELEASE}/kokoro-v1.0.onnx", VOICES_FILE: f"{RELEASE}/voices-v1.0.bin"}
# What each file must be. The release publishes no checksum: these are the files as that release serves them
# (325,532,387 and 28,214,398 bytes). A download that does not match is thrown away, not loaded.
SHA256 = {
    MODEL_FILE: "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    VOICES_FILE: "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
SIZES = {MODEL_FILE: 325_532_387, VOICES_FILE: 28_214_398}  # for the share of the loading bar each file is

ENGINES = ("kokoro", "phonon")
# Apache 2.0 (the larger Phonon models are non-commercial). Pinned to the revision tested, which is also the one
# ptts 0.7.1 defaults to: a change upstream is not downloaded until it is tried and pinned here.
PHONON_MODEL = "hf://gradium/phonon-31m-en@92741c5b07d085ff840e26fea8ce43110b87852f"
# The catalogue's English voices, by accent and sex. Its character voices (pirates, dragons) are left out.
PHONON_VOICES = {
    "af": ("Delia", "Everly", "Hadley", "Harper", "Juniper", "Zoey"),
    "am": ("Easton", "Micah", "Miles", "Preston", "Russell", "Trevor"),
    "bf": ("Elodie-Rose", "Freya", "Imogen", "Lottie", "Maeve", "Pippa"),
    "bm": ("Alfie", "Edwin", "Hugh", "Spencer", "Teddy", "Toby"),
}
# Described by their makers as playful or girlish: selectable by hand, never picked for a controller.
PHONON_NOVELTY = ("af_Zoey", "bf_Freya", "bf_Elodie-Rose", "am_Micah")
FALLBACK = {
    "kokoro": {"af": "af_sarah", "am": "am_michael", "bf": "bf_emma", "bm": "bm_george"},
    "phonon": {"af": "af_Hadley", "am": "am_Preston", "bf": "bf_Maeve", "bm": "bm_Edwin"},
}
PACE_LIMIT = 0.5  # Phonon's duration control, either way


class ModelsMissing(RuntimeError):
    pass


def all_cores() -> int:
    return os.cpu_count() or 1


class Kokoro:
    name = "kokoro"
    streams = False
    novelty = NOVELTY

    def __init__(self, threads: int = 0) -> None:
        """`threads`: how many processor cores making speech may use; 0 for all of them, the runtime's own choice."""
        if not MODEL_FILE.exists() or not VOICES_FILE.exists():
            raise ModelsMissing("Kokoro voice files not found. Run: uv run proatc setup-models")
        # Left to itself the runtime takes every core for a second or two at each sentence, and keeps them turning
        # while they wait for one another: the sim beside it stutters. Measured for one sentence of eight seconds:
        # all 16 cores 1.4 s and 22 core-seconds of work, four cores that do not turn idly 2.2 s and 6.6.
        import onnxruntime
        from kokoro_onnx import Kokoro as Engine

        options = onnxruntime.SessionOptions()
        if threads:
            options.intra_op_num_threads = threads
            options.inter_op_num_threads = 1
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        providers = ["CPUExecutionProvider"]
        session = onnxruntime.InferenceSession(str(MODEL_FILE), options, providers=providers)
        self.engine = Engine.from_session(session, str(VOICES_FILE))
        self.sample_rate = 24000

    def voices(self) -> list[str]:
        """The English voices installed: American (a) and British (b), women (f) and men (m)."""
        return sorted(voice for voice in self.engine.get_voices() if voice[:2] in ("af", "am", "bf", "bm"))

    def local_voices(self) -> list[str]:
        """The voices of other languages installed that may speak for a controller with a local accent (`voices.py`)."""
        return sorted(voice for voice in self.engine.get_voices() if voice in LOCAL_VOICES)

    def pieces(self, text: str, voice: str, speed: float) -> Iterator[np.ndarray]:
        samples, rate = self.engine.create(text, voice=voice, speed=speed, lang=language(voice))
        self.sample_rate = int(rate)
        yield np.asarray(samples, dtype=np.float32)


class Phonon:
    name = "phonon"
    streams = True
    novelty = PHONON_NOVELTY

    def __init__(self, threads: int = 0) -> None:
        try:
            import ptts
        except ImportError as error:
            raise ModelsMissing("The Phonon voice engine is not installed.") from error
        # The text is already written as it is spoken ("two seven left", "Q N H"): Phonon's own rewriting
        # of numbers would turn a pressure into "one thousand thirteen".
        ptts.set_num_threads(threads or all_cores())
        self.engine = ptts.TTS(PHONON_MODEL, lang="en", quant="q8", rewrites="none")
        self.sample_rate = int(self.engine.sample_rate)

    def voices(self) -> list[str]:
        return sorted(f"{group}_{name}" for group, names in PHONON_VOICES.items() for name in names)

    def pieces(self, text: str, voice: str, speed: float) -> Iterator[np.ndarray]:
        self.engine.set_conditions({"duration_delta": round(pace(speed), 3)})
        with self.engine.stream(text, voice=voice.split("_", 1)[1]) as audio:
            for chunk in audio:
                yield np.asarray(chunk, dtype=np.float32).reshape(-1)


def pace(speed: float) -> float:
    """Phonon's duration change for a speaking speed: 1.25 times as fast is a fifth shorter."""
    return max(-PACE_LIMIT, min(PACE_LIMIT, 1.0 / max(speed, 0.1) - 1.0))


def resolve(voice: str, available: list[str], engine: str) -> str:
    """The voice to use when `voice` was asked for: itself, or one of the same accent and sex."""
    if voice in available:
        return voice
    wanted = FALLBACK[engine].get(voice[:2], FALLBACK[engine]["am"])
    return wanted if wanted in available or not available else available[0]


def level(samples: np.ndarray) -> np.ndarray:
    """Every voice as loud as the others. Kokoro's differ by up to ten decibels (af_nova the quietest): the radio
    effect evens most of that out, plain speech does not. Measured over the parts with speech, so that pauses do
    not count, and kept below clipping."""
    frame = 480
    if samples.size < frame:
        return samples
    frames = samples[: samples.size // frame * frame].astype(np.float64).reshape(-1, frame)
    rms = np.sqrt((frames**2).mean(axis=1))
    if rms.max() <= 0:
        return samples
    speech = rms[rms > rms.max() * 0.1]
    gain = 10 ** (LEVEL_DB / 20) / float(np.sqrt((speech**2).mean()))
    gain = min(gain, 0.95 / float(np.max(np.abs(samples))))
    return (samples * gain).astype(np.float32)


class Backend(Protocol):
    """A voice engine: Kokoro, Phonon, or what a test puts in their place."""

    name: str
    streams: bool
    sample_rate: int

    @property
    def novelty(self) -> tuple[str, ...]: ...

    def voices(self) -> list[str]: ...

    def pieces(self, text: str, voice: str, speed: float) -> Iterator[np.ndarray]: ...


class TextToSpeech:
    def __init__(self, settings: Tts, backend: Backend | None = None) -> None:
        self.settings = settings
        self._lock = threading.Lock()  # the controller and the ATIS thread share one engine
        self.backend: Backend = backend or self._load(settings.engine)

    def _load(self, name: str) -> Backend:
        return (Phonon if name == "phonon" else Kokoro)(self.settings.threads)

    @property
    def engine_name(self) -> str:
        return self.backend.name

    @property
    def streams(self) -> bool:
        """Whether sound comes in pieces while the rest is still being made."""
        return self.backend.streams

    def use(self, name: str) -> None:
        """Change the engine. The one in use stays if the new one cannot be loaded."""
        if name != self.backend.name:
            self.reload(name)

    def reload(self, name: str | None = None) -> None:
        """Load the engine again, for another number of cores (or another engine)."""
        fresh = self._load(name or self.backend.name)
        with self._lock:
            self.backend = fresh

    def stream(self, text: str, voice: str | None = None, speed: float | None = None) -> tuple[Iterator[np.ndarray], int]:
        """(pieces of sound as they are made, sample rate). Close the iterator to stop the work."""
        backend = self.backend
        chosen = resolve(voice or self.settings.voice, backend.voices(), backend.name)

        def pieces() -> Iterator[np.ndarray]:
            with self._lock:
                yield from backend.pieces(text, chosen, speed or self.settings.speed)

        return pieces(), backend.sample_rate

    def speak(self, text: str, voice: str | None = None, speed: float | None = None) -> tuple[np.ndarray, int]:
        pieces, _ = self.stream(text, voice, speed)
        parts = list(pieces)
        samples = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        return level(samples), self.backend.sample_rate

    def voices(self) -> list[str]:
        return self.backend.voices()

    def for_station(self, key: str, ident: str | None) -> dict:
        """The voice and pace of one controller, as arguments for `speak`."""
        if not self.settings.vary_voices:
            return {}
        taken = [
            resolve(name, self.voices(), self.backend.name) for name in (self.settings.atis_voice, self.settings.pilot_voice)
        ]
        local = getattr(self.backend, "local_voices", None)  # Phonon has English voices only
        accents = tuple(local()) if local and self.settings.local_accents else ()
        chosen = voice_for(key, ident, self.voices(), (*taken, *self.backend.novelty), accents)
        return {"voice": chosen[0], "speed": self.settings.speed + chosen[1]} if chosen else {}


def models_present() -> bool:
    return MODEL_FILE.exists() and VOICES_FILE.exists()


def download_models(report: Callable = print, progress: Callable | None = None, size: Any = None) -> None:
    """Fetch the Kokoro voice files that are missing. `report` receives progress lines; `progress`, when given, how
    much of the missing files is on disk (0 to 1) as they arrive."""
    import httpx

    sizes = {path: SIZES.get(path, 0) for path in DOWNLOADS if not path.exists()}
    whole, before = sum(sizes.values()), 0
    if size and whole:
        size(whole / 1e6)
    for path, url in DOWNLOADS.items():
        if path.exists():
            report(f"Already present: {path.name}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        report(f"Downloading {path.name}...")
        partial = path.with_suffix(path.suffix + ".part")
        digest = hashlib.sha256()
        with httpx.stream("GET", url, follow_redirects=True, timeout=60) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))
            done, last = 0, -1
            with open(partial, "wb") as handle:
                for chunk in response.iter_bytes(1 << 20):
                    handle.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    percent = done * 100 // total if total else 0
                    if total and percent // 10 != last:
                        last = percent // 10
                        report(f"Downloading {path.name}: {percent}% of {total / 1e6:.0f} MB")
                    if progress and whole:
                        progress(min((before + done) / whole, 1.0))
        if digest.hexdigest() != SHA256[path]:
            partial.unlink(missing_ok=True)
            raise RuntimeError(f"{path.name} did not download as published (its checksum differs). Try again later.")
        partial.replace(path)
        report(f"Saved {path.name} ({path.stat().st_size / 1e6:.0f} MB)")
        before += sizes[path]
