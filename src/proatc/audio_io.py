"""Microphone capture while push-to-talk is held, and blocking playback."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import sounddevice as sd

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from typing import Any, Literal

MIC_RATE = 16000  # what speech-to-text models expect


# PortAudio lists the devices once, when it starts: one plugged in later is found only by starting it again, which
# ends every stream in the app. So the streams are counted, and it is started again only while there is none.
LOOK_AGAIN_S = 10.0  # at most this often, while a device is missing
STUCK_S = 5.0  # a tenth of a second of sound that takes this long to hand over: the device has gone
_card = threading.RLock()
_in_use = 0
_looked_at = float("-inf")
on_look: Callable[[], None] | None = (
    None  # called after the devices were listed again (the session's choices for the settings window)
)


class _stream_open:
    """While a stream is open, the devices are not listed again."""

    def __enter__(self) -> None:
        global _in_use
        with _card:
            _in_use += 1

    def __exit__(self, *error: Any) -> Literal[False]:
        global _in_use
        with _card:
            _in_use -= 1
        return False


def devices(kind: str) -> list[tuple[int, str]]:
    """(number, name) of the "input" or "output" devices of the system's default sound interface. Windows lists
    each device once for every interface it has."""
    with _card:
        try:
            interface = sd.query_devices(kind="input")["hostapi"]
        except Exception:
            interface = 0
        found = enumerate(sd.query_devices())
        return [(n, str(d["name"])) for n, d in found if d["hostapi"] == interface and d[f"max_{kind}_channels"] > 0]


def look_again() -> bool:
    """List the sound devices afresh. False when that cannot be done now: a sound is playing or being recorded, or
    it was done a moment ago."""
    global _looked_at
    with _card:
        if _in_use or time.monotonic() - _looked_at < LOOK_AGAIN_S:
            return False
        try:
            if sd.get_stream().active:
                return False
        except Exception:
            pass  # nothing was played yet
        _looked_at = time.monotonic()
        try:
            sd.stop()
            sd._terminate()
            sd._initialize()
        except Exception:
            return False
    if on_look is not None:
        try:
            on_look()
        except Exception:
            pass  # the list in the settings window stays as it was
    return True


class Chosen:
    """The device to use: the one chosen by name, wherever it is in the system's list now. Its number changes when
    another is plugged in or out. Without a name, the number, or the system's default."""

    kind = "output"
    what = "speakers or headset"

    def __init__(
        self, device: int | None = None, name: str | None = None, tell: Callable[[str, str], None] | None = None
    ) -> None:
        self.device, self.name = device, name
        self.tell = tell  # called with ("info" or "error", what to say) when the device is lost and when it is back
        self.lost = ""  # "other": the system's default stands in for it; "all": nothing works

    def choose(self, name: str | None) -> None:
        self.device, self.name, self.lost = None, name, ""

    def _places(self) -> Iterator:
        """The devices to try, one after another: what comes next is looked for only when the last did not work."""
        for again in (False, True):
            if again and not look_again():
                break
            if self.name is None:
                yield self.device, ""
            else:
                number = next((n for n, name in self._listed() if name == self.name), None)
                if number is not None:
                    yield number, ""
        if self.name is not None or self.device is not None:
            yield None, "other"  # the system's default

    def _listed(self) -> list[tuple[int, str]]:
        try:
            return devices(self.kind)
        except Exception:
            return []

    def _now(self, lost: str, why: object = "") -> None:
        """What became of the device: said once, when it changes."""
        before, self.lost = self.lost, lost
        if lost == before or self.tell is None:
            return
        named = f"“{self.name}”" if self.name else f"the {self.what}"
        if lost == "other":
            self.tell("info", f"{named} cannot be used: the system's default is used until it is back.")
        elif lost == "all":
            self.tell("error", self._nothing(why))
        else:
            self.tell("info", f"The {self.what} can be used again{f': {named}' if self.name else ''}.")

    def _nothing(self, why: object) -> str:
        return f"No sound can be played ({why}). What the controllers say is still written here."


class Recorder(Chosen):
    kind = "input"
    what = "microphone"

    def __init__(
        self, device: int | None = None, limit_s: float | None = None, name: str | None = None, tell: Any = None
    ) -> None:
        super().__init__(device, name, tell)
        self.limit_s = limit_s  # the most one recording keeps: then the microphone stops by itself
        self._chunks: list[np.ndarray] = []
        self._room: int | None = None  # samples still to record before the limit
        self._lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._stream: sd.InputStream | None = None
        self._using: _stream_open | None = None

    def _callback(self, indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
        with self._lock:
            take = indata[:, 0]
            if self._room is not None:
                take = take[: max(self._room, 0)]
                self._room -= take.size
            if take.size:
                self._chunks.append(take.copy())
            full = self._room is not None and self._room <= 0
        if full:
            raise sd.CallbackStop  # at the limit the microphone stops, whatever else the app is doing

    def start(self) -> None:
        with self._lock:
            self._chunks = []
            self._room = int(self.limit_s * MIC_RATE) if self.limit_s else None
        with self._stream_lock:
            self._close()  # one left open
            failed: Exception | None = None
            for device, lost in self._places():
                try:
                    self._open(device)
                except Exception as error:
                    failed = error
                    continue
                self._now(lost)
                return
            raise failed or OSError("there is no microphone")

    def _open(self, device: int | None) -> None:
        using = _stream_open()
        using.__enter__()
        try:
            stream = sd.InputStream(samplerate=MIC_RATE, channels=1, dtype="float32", device=device, callback=self._callback)
            try:
                stream.start()
            except Exception:
                stream.close()
                raise
        except Exception:
            using.__exit__()
            raise
        self._stream, self._using = stream, using

    def halt(self) -> None:
        """Stop the microphone now. What it recorded is kept for stop()."""
        with self._stream_lock:
            self._close()

    def _close(self) -> None:
        stream, self._stream = self._stream, None
        using, self._using = self._using, None
        try:
            if stream:
                try:
                    stream.stop()
                finally:
                    stream.close()
        finally:
            if using:
                using.__exit__()

    def stop(self) -> np.ndarray:
        self.halt()
        with self._lock:
            if not self._chunks:
                return np.zeros(0, dtype=np.float32)
            return np.concatenate(self._chunks)


def play(samples: np.ndarray, sample_rate: int, device: int | None = None) -> None:
    sd.play(samples, sample_rate, device=device)
    sd.wait()


STREAM_STEP_S = 0.1


@dataclass
class Meter:
    """What a player can tell about its own sound without anyone listening: for the sound check."""

    opened: int = 0  # output streams (or plays) that started
    frames: int = 0  # samples handed to the sound card
    underruns: int = 0  # times the sound card ran out of sound to play
    failed: str = ""  # why a stream could not be opened or written, if one could not


def play_underruns() -> int:
    """Whether the last `sd.play` ran out of sound, as PortAudio reports it (1 or 0)."""
    try:
        return int(bool(sd.get_status().output_underflow))
    except Exception:
        return 0  # nothing was played yet, or a stand-in sound card that does not report it


def device_name(device: int | None, kind: str) -> str:
    """The name of a sound device ("input" or "output"); the system's default when `device` is None."""
    try:
        return str(sd.query_devices(device, kind)["name"])
    except Exception:
        return "unknown"


class _NoVoice(Exception):
    """The voice engine failed, not the sound card."""


class Player(Chosen):
    """One voice at a time on the speakers; a new transmission cuts off the previous one.

    A device that has gone does not stop the radio: the sound goes to the system's default one until it is back, and
    with no device at all each transmission takes the time it would have, in silence. What was said is in the window."""

    def __init__(
        self, device: int | None = None, alongside: bool = False, name: str | None = None, tell: Callable | None = None
    ) -> None:
        super().__init__(device, name, tell)
        # A second radio plays alongside the first: its sound has its own stream and stops nobody else's.
        self.alongside = alongside
        self._lock = threading.Lock()
        self._generation = 0
        self._ends_at = 0.0
        self._writing_since: float | None = None  # since when the sound card has been taking the last piece
        self.meter: Meter | None = None  # set by the sound check to count what is played, on the chosen device alone

    def play(self, samples: np.ndarray, sample_rate: int) -> int:
        """Start playing and return a ticket for `wait`."""
        with self._lock:
            self._generation += 1
            if self.meter is not None:
                sd.stop()
                sd.play(samples, sample_rate, device=self.device)
                self.meter.opened += 1
                self.meter.frames += len(samples)
            else:
                self._play(samples, sample_rate)
            self._ends_at = time.monotonic() + len(samples) / sample_rate
            return self._generation

    def _play(self, samples: np.ndarray, sample_rate: int) -> None:
        failed: object = "there is no device"
        for device, lost in self._places():
            try:
                with _card:
                    sd.stop()
                    sd.play(samples, sample_rate, device=device)
            except Exception as error:
                failed = error
                continue
            self._now(lost)
            return
        self._now("all", failed)

    def play_stream(self, pieces: Iterable, sample_rate: int) -> int:
        """Play sound that is still being made: each piece as it arrives. Returns a ticket for `wait`."""
        with self._lock:
            self._generation += 1
            ticket = self._generation
            if not self.alongside:
                sd.stop()
            self._ends_at = float("inf")  # not known until the last piece has come
            self._writing_since = None
        threading.Thread(target=self._feed, args=(ticket, pieces, sample_rate), name="speech", daemon=True).start()
        return ticket

    def _feed(self, ticket: int, pieces: Iterable, sample_rate: int) -> None:
        blocks = self._blocks(pieces, max(int(sample_rate * STREAM_STEP_S), 1))
        places = [(self.device, "")] if self.meter is not None else self._places()
        failed: object = "there is no device"
        block = None  # the one a device did not take is given to the next device
        try:
            for device, lost in places:
                try:
                    with (
                        _stream_open(),
                        sd.OutputStream(samplerate=sample_rate, channels=1, dtype="float32", device=device) as out,
                    ):
                        if self.meter is not None:
                            self.meter.opened += 1
                        told = False
                        while True:
                            block = next(blocks, None) if block is None else block
                            if block is None:
                                return
                            if self._generation != ticket:
                                out.abort()
                                return
                            self._write(out, block, ticket)
                            block = None
                            if not told and self.meter is None:
                                self._now(lost)
                                told = True
                except _NoVoice:
                    raise
                except Exception as error:
                    failed = error
                    if self._generation != ticket:
                        return
            if self.meter is not None:
                self.meter.failed = f"{type(failed).__name__}: {failed}"
                return
            self._now("all", failed)
            while block is not None or (block := next(blocks, None)) is not None:
                if self._generation != ticket:
                    return
                time.sleep(len(block) / sample_rate)  # the transmission takes its time, unheard
                block = None
        except _NoVoice as error:
            if self.meter is not None:
                self.meter.failed = str(error)
            elif self.tell is not None:
                self.tell("error", f"The voice could not be made ({error}). What the controllers say is still written here.")
        finally:
            close = getattr(pieces, "close", None)
            if close:
                close()  # stops the voice engine if it was cut off
            with self._lock:
                if self._generation == ticket:
                    self._ends_at, self._writing_since = time.monotonic(), None

    @staticmethod
    def _blocks(pieces: Iterable, step: int) -> Iterator:
        """The sound in short steps, so a cut-off is heard at once."""
        coming = iter(pieces)
        while True:
            try:
                piece = next(coming)
            except StopIteration:
                return
            except Exception as error:
                raise _NoVoice(f"{type(error).__name__}: {error}") from error
            piece = np.ascontiguousarray(piece, dtype=np.float32).reshape(-1, 1)
            for start in range(0, len(piece), step):
                yield piece[start : start + step]

    def _write(self, out: Any, block: np.ndarray, ticket: int) -> None:
        if self._generation == ticket:
            self._writing_since = time.monotonic()
        underflowed = out.write(block)
        if self._generation == ticket:
            self._writing_since = None
        if self.meter is not None:
            self.meter.frames += len(block)
            self.meter.underruns += bool(underflowed)  # PortAudio filled a gap with silence

    def _unstick(self) -> None:
        """A device that went in the middle of a word can keep the sound card waiting for ever: the radio goes on."""
        since = self._writing_since
        if since is None or time.monotonic() - since < STUCK_S:
            return
        with self._lock:
            if self._writing_since != since:
                return
            self._generation += 1
            self._ends_at, self._writing_since = 0.0, None
        self._now("all", "the device stopped taking sound")

    @property
    def playing(self) -> bool:
        self._unstick()
        return time.monotonic() < self._ends_at

    def stop(self) -> None:
        with self._lock:
            self._generation += 1
            self._ends_at = 0.0
            self._writing_since = None
            if not self.alongside:
                sd.stop()

    def wait(self, ticket: int, should_stop: Callable = lambda: False) -> bool:
        """Block until this transmission ends. False if it was cut off or `should_stop` fired."""
        while self.playing:
            if self._generation != ticket:
                return False
            if should_stop():
                self.stop()
                return False
            time.sleep(0.05)
        return self._generation == ticket


def list_devices() -> str:
    return str(sd.query_devices())
