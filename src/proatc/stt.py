"""Local speech-to-text with faster-whisper."""

from __future__ import annotations

import os
from collections.abc import Callable
from fnmatch import fnmatch
from typing import TYPE_CHECKING

import numpy as np

from .config import MODELS_DIR, Stt

if TYPE_CHECKING:
    from typing import Any

# Biases the recogniser toward radio phraseology instead of everyday English.
BASE_PROMPT = (
    "Air traffic control radio. Tower, ground, approach, departure, clearance delivery. "
    "Runway two seven left, taxi via alpha, hold short, line up and wait, cleared for takeoff, "
    "cleared to land, squawk, QNH, altimeter, flight level, heading, descend and maintain, "
    "wilco, roger, niner."
)


def _add_nvidia_dlls() -> None:
    """Make the pip-installed NVIDIA libraries (the `gpu` extra) loadable on Windows."""
    import importlib.util
    import os
    from pathlib import Path

    if os.name != "nt":
        return

    spec = importlib.util.find_spec("nvidia")
    if not spec or not spec.submodule_search_locations:
        return
    for root in spec.submodule_search_locations:
        for bin_dir in Path(root).glob("*/bin"):
            os.add_dll_directory(str(bin_dir))  # type: ignore[attr-defined]  # Windows only, as the function is
            os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"


# The commit of each speech model the app has been tested with, on Hugging Face. Another model name is fetched as
# it is now.
REVISIONS = {"small.en": "d1d751a5f8271d482d14ca55d9e2deeebbae577f"}
# The files faster-whisper takes from a model's repository (faster_whisper.utils.download_model).
MODEL_FILES = ("config.json", "preprocessor_config.json", "model.bin", "tokenizer.json", "vocabulary.*")


def _repository(name: str) -> str | None:
    """The Hugging Face repository of a model name, or None for a folder on this computer."""
    if os.path.isdir(name):
        return None
    if "/" in name:
        return name
    from faster_whisper.utils import _MODELS

    return _MODELS.get(name)


def _expected_bytes(repository: str, revision: str | None) -> int:
    """The size of the files faster-whisper takes from the repository, or 0 when the hub does not say."""
    try:
        from huggingface_hub import HfApi

        info = HfApi().model_info(repository, revision=revision, files_metadata=True)
        return sum(
            file.size or 0 for file in info.siblings or [] if any(fnmatch(file.rfilename, pattern) for pattern in MODEL_FILES)
        )
    except Exception:
        return 0


def fetch(settings: Stt, progress: Callable[[float], None], size: Callable[[float], None] = lambda mb: None) -> bool:
    """Download the speech-to-text model when it is not on this computer yet, telling `progress` how much of it is
    on disk (0 to 1) as it arrives. False when there was nothing to fetch. Loading the model (`SpeechToText`) would
    fetch it too, but says nothing while it does: on a first run that is minutes."""
    from faster_whisper.utils import download_model

    repository = _repository(settings.model)
    revision = REVISIONS.get(settings.model)
    if repository is None:
        return False
    try:
        download_model(settings.model, local_files_only=True, cache_dir=str(MODELS_DIR / "whisper"), revision=revision)
        return False
    except Exception:
        pass  # not downloaded yet (or the name is wrong, which the download says)
    import huggingface_hub
    from tqdm import tqdm

    expected = _expected_bytes(repository, revision)
    if expected:
        size(expected / 1e6)
    # snapshot_download (huggingface_hub 2.x) keeps two byte counts: what has arrived from the network, many times a
    # second, and what is written to disk, in large pieces. The bar follows whichever is further on.
    counted = {"arrived": 0, "written": 0}
    written_bar: list = []  # its total grows by each file's size as the file starts

    class Counted(tqdm):
        """Stands in for snapshot_download's progress bars: shows nothing, and passes on the bytes counted."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["disable"] = True
            desc = str(kwargs.get("desc", "")) if kwargs.get("unit") == "B" else ""
            self.kind = "written" if desc.startswith("Reconstructing") else "arrived" if desc.startswith("Downloading") else None
            super().__init__(*args, **kwargs)
            if self.kind == "written":
                written_bar.append(self)

        def update(self, n: int = 1) -> None:
            if self.kind and n:
                counted[self.kind] += n
                # Until every file has started, the hub's own sum is the whole.
                whole = max(expected, max((bar.total or 0 for bar in written_bar), default=0))
                if whole:
                    progress(max(counted["arrived"], counted["written"]) / whole)
            return super().update(n)

    huggingface_hub.snapshot_download(
        repository,
        allow_patterns=list(MODEL_FILES),
        cache_dir=str(MODELS_DIR / "whisper"),
        revision=revision,
        tqdm_class=Counted,
    )
    progress(1.0)
    return True


class SpeechToText:
    def __init__(self, settings: Stt) -> None:
        self.settings = settings
        if settings.device in ("auto", "cuda"):
            try:
                _add_nvidia_dlls()
                self._load("cuda", "float16" if settings.device == "auto" else settings.compute_type)
                return
            except Exception as error:
                if settings.device == "cuda":
                    raise
                print(f"GPU speech-to-text unavailable ({str(error)[:80]}); using CPU.")
        self._load("cpu", "int8" if settings.device == "auto" else settings.compute_type)

    def _load(self, device: str, compute_type: str) -> None:
        from faster_whisper import WhisperModel  # imported late: slow to load

        self.model = WhisperModel(
            self.settings.model,
            device=device,
            compute_type=compute_type,
            download_root=str(MODELS_DIR / "whisper"),
            revision=REVISIONS.get(self.settings.model),  # a known model: exactly the files it was tested with
        )
        # Missing GPU libraries only fail on first use, and the first call is slow: do it now.
        self._transcribe(np.zeros(8000, dtype=np.float32), "")
        self.device = device

    def transcribe(self, audio: np.ndarray, hints: str = "") -> str:
        try:
            return self._transcribe(audio, hints)
        except Exception as error:
            # The graphics card can fail in flight too: its memory taken by the sim, its driver started again.
            if self.device != "cuda" or self.settings.device == "cuda":
                raise
            print(f"GPU speech-to-text failed ({str(error)[:80]}); using CPU from now on.")
            self._load("cpu", "int8")
            return self._transcribe(audio, hints)

    def _transcribe(self, audio: np.ndarray, hints: str) -> str:
        segments, _ = self.model.transcribe(
            audio,
            language="en",
            beam_size=self.settings.beam_size,
            vad_filter=False,
            initial_prompt=f"{BASE_PROMPT} {hints}".strip(),
            condition_on_previous_text=False,
        )
        return " ".join(segment.text.strip() for segment in segments).strip()
