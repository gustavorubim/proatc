"""Who is on the tuned frequency, what they know, and the continuous ATIS broadcast."""

from __future__ import annotations

import random
import threading
from typing import TYPE_CHECKING

import numpy as np

from . import centers, chatter, navdata, partyline
from . import phraseology as say
from .atis import AtisBook, runways_in_use, uses_faa_style
from .clock import REAL, Clock
from .events import Emit, console, failure
from .navdata import AirportDB, Station
from .radio_fx import radio_effect, radio_stream
from .vfr import service as vfr_service
from .weather import Weather, from_snapshot
from .xpbridge import magnetic_variation, other_radio, tuned_khz

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator
    from typing import Any, TypeGuard

    from .audio_io import Player
    from .centers import AnyStation
    from .config import Config, Radio
    from .datalink import Datalink
    from .engine import Engine, Reply
    from .navdata import Airport
    from .realtraffic import RealTraffic
    from .simstate import SimState
    from .soundcheck import Timed
    from .tts import TextToSpeech
    from .xpbridge import XPBridge


class SimClock:
    """Seconds of simulated flight: it stops while the sim is paused, so a hold or a reminder does not run out."""

    def __init__(self, clock: Clock = REAL) -> None:
        self.running = True
        self._time = clock
        self._total = 0.0
        self._since = clock.monotonic()

    def __call__(self) -> float:
        now = self._time.monotonic()
        if self.running:
            self._total += now - self._since
        self._since = now
        return self._total


def is_atis(station: AnyStation | None) -> TypeGuard[Station]:
    """Whether what is on the frequency is an airport's recorded weather, not a controller."""
    return station is not None and station.kind == "atis"


def current_station(db: AirportDB, state: SimState) -> tuple[int | None, AnyStation | None]:
    """(tuned frequency in kHz, station in range on it)."""
    khz = tuned_khz(state)
    if not khz or "lat" not in state or "lon" not in state:
        return khz, None
    return khz, station_on(db, khz, state)


def station_on(db: AirportDB, khz: int, state: SimState) -> AnyStation | None:
    """Who answers on a frequency where the aircraft is. An airport's station and a centre can share one:
    the station already being talked to stays; otherwise the airport of the flight's plan, then an airport
    station the aircraft is low enough for, then the centre."""
    elevation_m = state.get("elevation_m")
    feet = elevation_m / 0.3048 if elevation_m is not None and not state.get("on_ground", True) else None
    local = db.station(khz, state["lat"], state["lon"], feet)
    centre = db.centers.on_frequency(khz, state["lat"], state["lon"]) if db.centers else None
    found: list[AnyStation] = [station for station in (local, centre) if station is not None]
    if not found:
        navdata.TALKING_TO.pop(khz, None)
        return None
    kept = next((station for station in found if station.key == navdata.TALKING_TO.get(khz)), None)
    planned = local if local is not None and navdata.is_preferred(local.airport.ident) else None
    chosen = kept or planned or found[0]
    navdata.TALKING_TO[khz] = chosen.key
    return chosen


def who_answers(db: AirportDB, khz: int, state: SimState) -> AnyStation | None:
    """`station_on`, without the asking changing who answers there next."""
    memories: tuple[dict[int, Any], ...] = (navdata.TALKING_TO, navdata._HELD, centers._HELD)
    before = [memory.get(khz) for memory in memories]
    try:
        return station_on(db, khz, state)
    finally:
        for memory, kept in zip(memories, before, strict=True):
            if kept is None:
                memory.pop(khz, None)
            else:
                memory[khz] = kept


def observe(db: AirportDB, airport: Airport, state: SimState) -> Weather | None:
    """The airport's weather: its own METAR while the sim is on real weather, else the sim's weather at the aircraft."""
    metars = getattr(db, "metars", None)
    if metars is not None and state.get("wx_source") == 1:
        reported = metars.weather(airport.ident, airport.elev_ft)
        if reported:
            return reported
    return from_snapshot(state, airport.elev_ft)


def prime(pieces: Iterator) -> Generator:
    """Wait for the first piece of sound, then give all of them: what follows starts playing at once."""
    first = next(pieces, None)

    def all_of_them() -> Generator:
        try:
            if first is not None:
                yield first
            yield from pieces
        finally:
            close = getattr(pieces, "close", None)
            if close:
                close()

    return all_of_them()


def transmit(
    tts: TextToSpeech | Timed,
    player: Player,
    text: str,
    voice: dict,
    radio: Radio,
    on_sound: Callable | None = None,
    go: Callable | None = None,
) -> int | None:
    """Say `text` on the frequency. With a voice engine that gives sound in pieces, it is played as it is made:
    the controller starts speaking before the sentence is finished. Returns the player's ticket.

    Making the voice takes seconds. `go`, asked once it is ready: whether the frequency is still free. If not,
    nothing is played and None is returned."""
    if getattr(tts, "streams", False) and hasattr(player, "play_stream"):
        pieces, rate = tts.stream(text, **voice)
        if radio.enabled:
            pieces = radio_stream(pieces, rate, radio.noise)
        primed = prime(pieces)
        if go and not go():
            primed.close()
            return None
        if on_sound:
            on_sound()
        return player.play_stream(primed, rate)
    samples, rate = tts.speak(text, **voice)
    if radio.enabled:
        samples = radio_effect(samples, rate, radio.noise)
    if go and not go():
        return None
    if on_sound:
        on_sound()
    return player.play(samples, rate)


def station_voice(tts: Any, station: AnyStation | None) -> dict:
    """The arguments for `tts.speak` that give this station its own voice."""
    pick = getattr(tts, "for_station", None)
    if station is None or pick is None:
        return {}
    airport = getattr(station, "airport", None)
    ident = airport.ident if airport else getattr(getattr(station, "center", None), "facility", None)
    return pick(station.key, ident)


def briefing(station: AnyStation, weather: Weather | None, letter: str | None, variation: float) -> dict:
    """Facts the controller is allowed to use. Everything here comes from the sim's own data."""
    airport = station.airport
    if airport is None:
        return {"you_are": station.callsign, "station_type": "en-route centre"}
    facts: dict = {
        "you_are": station.callsign,
        "station_type": station.kind,
        "airport": airport.ident,
        "airport_name": airport.spoken_name,
        "field_elevation_ft": round(airport.elev_ft),
        "aircraft_distance_nm": round(station.distance_nm, 1),
        "all_runways": sorted(ident for runway in airport.runways for ident, _ in runway.ends()),
        "frequencies": {
            f"{freq.kind} ({freq.label})" if freq.label else freq.kind: f"{freq.khz / 1000:.3f}"
            for freq in sorted(airport.freqs, key=lambda f: (f.kind, f.khz))
        },
    }
    if weather:
        facts["runway_in_use"] = runways_in_use(airport, weather.wind_dir_true, weather.wind_kt)
        direction = round(((weather.wind_dir_true + variation) % 360) / 10) * 10 or 360
        facts["surface_wind"] = "calm" if weather.wind_kt < 1 else f"{direction:03d} degrees {round(weather.wind_kt)} knots"
        if uses_faa_style(airport.ident):
            facts["altimeter_inhg"] = f"{weather.qnh_hpa * 0.02953:.2f}"
        else:
            facts["qnh_hpa"] = int(weather.qnh_hpa)
    if letter:
        facts["current_atis"] = say.letter(letter)
    return facts


SECOND_RADIO_GAIN = 0.5  # the second radio is heard under the first, as with its volume turned down


def monitored(db: AirportDB, state: SimState) -> tuple[dict, AnyStation | None]:
    """(the radio that is not transmitted on, the station in range on it). The same station as on the
    transmitting radio counts as none: it is already heard."""
    other = other_radio(state)
    if not other["khz"] or "lat" not in state or other["khz"] == tuned_khz(state):
        return other, None
    return other, station_on(db, other["khz"], state)


class SecondRadio(threading.Thread):
    """The COM radio the pilot is not transmitting on, when the audio panel has it on: its ATIS is heard
    under whatever happens on the first radio. Listening only: nobody on it is talking to this aircraft."""

    def __init__(
        self,
        bridge: XPBridge,
        db: AirportDB,
        tts: TextToSpeech,
        player: Player,
        book: AtisBook,
        config: Config,
        emit: Emit = console,
        clock: Clock = REAL,
        *,
        engine: Engine | None,
    ) -> None:
        super().__init__(name="second-radio", daemon=True)
        self.engine = engine
        self.bridge, self.db, self.tts, self.player, self.book, self.config = bridge, db, tts, player, book, config
        self.emit = emit
        self.clock = clock
        self._halt = threading.Event()
        self.hold = threading.Event()  # set while the sound check uses the second radio itself
        self._text = ""
        self._audio: tuple[np.ndarray, int] | None = None  # the voice of `_text`
        self._again_at = 0.0
        self._playing: tuple[int, str] | None = None  # the frequency and the airport of the recording being heard

    def stop(self) -> None:
        self._halt.set()
        self.player.stop()

    def broadcast(self, samples: np.ndarray, rate: int, gain: float) -> int:
        """Play a recording on this radio, under whatever the first radio is saying. Returns the player's ticket."""
        return self.player.play_stream(iter([samples * gain]), rate)

    def run(self) -> None:
        while not self.clock.wait(self._halt, 0.5):
            try:
                self.tick()
            except Exception as error:
                self.emit({"type": "error", "text": f"Second radio: {error}"})
                self.clock.wait(self._halt, 5)

    def heard(self, state: SimState) -> tuple[int, Station, float] | None:
        """(frequency, ATIS station, loudness) the second radio is playing now, or None."""
        if not self.config.atc.second_radio or state.get("paused"):
            return None
        other, station = monitored(self.db, state)
        if not other["listening"] or not is_atis(station):
            return None
        return other["khz"], station, SECOND_RADIO_GAIN * min(1.0, other["volume"] / 0.55)

    def tick(self) -> None:
        if self.hold.is_set():
            return  # the sound check is playing its own recording on this radio: leave it alone
        state: SimState = self.bridge.snapshot() if self.bridge.connected else {}
        heard = self.heard(state)
        if heard is None:
            if self.player.playing:
                self.player.stop()  # tuned away, turned down, or switched off
            self._again_at = 0.0
            return
        khz, station, gain = heard
        if self._playing != (khz, station.airport.ident):
            if self.player.playing:
                self.player.stop()  # tuned from one recording straight to another
            self._again_at = 0.0
        if self.player.playing or self.clock.monotonic() < self._again_at:
            return
        weather = observe(self.db, station.airport, state)
        if weather is None:
            return
        if self.engine is not None:
            self.engine.real_runways(station.airport, state)  # the airport's real runways, before its ATIS is put together
        variation = round(magnetic_variation(state))
        _, text = self.book.text(station.airport, weather, state.get("zulu_seconds") or 0.0, variation, station.place)
        if text != self._text:
            samples, rate = self.tts.speak(text, voice=self.config.tts.atis_voice, speed=self.config.tts.atis_speed)
            if self.config.radio.enabled:
                samples = radio_effect(samples, rate, self.config.radio.noise)
            self._text, self._audio = text, (samples, rate)
            radio = other_radio(state)["radio"]
            self.emit(
                {"type": "atis", "airport": station.airport.ident, "mhz": f"{khz / 1000:.3f}", "text": text, "radio": radio}
            )
        assert self._audio is not None, "made with the text, above or at an earlier look"
        samples, rate = self._audio
        self.broadcast(samples, rate, gain)
        self._playing = khz, station.airport.ident
        self._again_at = self.clock.monotonic() + len(samples) / rate + 2  # a pause between repeats


class AtisBroadcaster(threading.Thread):
    """Plays the ATIS in a loop for as long as an ATIS frequency is tuned."""

    def __init__(
        self,
        bridge: XPBridge,
        db: AirportDB,
        tts: Any,
        player: Any,
        book: AtisBook,
        config: Config,
        busy: threading.Event,
        engine: Engine | None = None,
        emit: Emit = console,
        after: Callable | None = None,
        clock: Clock = REAL,
    ) -> None:
        super().__init__(name="atis", daemon=True)
        self.bridge, self.db, self.tts, self.player, self.book, self.config = bridge, db, tts, player, book, config
        self.emit = emit
        self.clock = clock
        self.after = after  # called after an unprompted transmission (the copilot may want to answer)
        self.engine = engine  # rules engine, for calls the controller makes unprompted
        if engine is not None:
            engine.voiced = True  # what it decides is heard only once this thread has made the voice
        self.busy = busy  # set while the pilot is transmitting or the controller is replying
        self._halt = threading.Event()
        self._text = ""
        self._audio: tuple[np.ndarray, int] | None = None  # the voice of `_text`
        self._rng = random.Random()
        self._chatter_key: str | None = None  # the station whose frequency the chatter is on
        self._chatter_at = 0.0  # when the next exchange is due
        self._chatter_until = 0.0  # while an exchange is playing
        # With real-world traffic on, the other flights heard are the real aircraft around (partyline.py).
        self.party = partyline.PartyLine(clock.monotonic, self._rng)
        self.traffic_feed: RealTraffic | None = None  # set by the session while it is on
        self.datalink: Datalink | None = None  # set by the session while it is on
        self._tuned: int | None = None  # the frequency at the last tick
        self._unsaid: tuple[str, Reply] | None = None  # (station key, reply) decided but not yet said: the frequency was taken

    def stop(self) -> None:
        self._halt.set()

    def run(self) -> None:
        while not self.clock.wait(self._halt, 0.5):
            try:
                self._tick()
            except Exception as error:  # never let the broadcast thread die silently
                self.emit({"type": "error", "text": f"ATIS error: {failure(error)}"})
                self.clock.wait(self._halt, 5)

    def _tick(self) -> None:
        if not self.bridge.connected or self.busy.is_set():
            return
        state: SimState = self.bridge.snapshot()
        clock = getattr(self.engine, "clock", None) if self.engine else None
        if clock is not None:
            clock.running = not state.get("paused")
        if self.engine is not None:
            self.engine.parked(state)
        if state.get("paused"):
            return  # the sim is paused: controllers do not carry on without the aircraft
        khz, station = current_station(self.db, state)
        if khz != self._tuned:
            self._tuned = khz
            if self.after:
                self.after()  # a new frequency: the copilot may have a call to make on it
        if station and station.kind != "atis" and self.engine:
            if not self._unprompted(station, state):
                self._chatter(station, state)
        elif self._chatter_key:
            self._quiet()
        if not is_atis(station):
            return
        assert khz is not None, "a station was found on it"
        weather = observe(self.db, station.airport, state)
        if weather is None:
            return
        if self.engine is not None:
            self.engine.real_runways(station.airport, state)  # the airport's real runways, before its ATIS is put together
        variation = round(magnetic_variation(state))
        _, text = self.book.text(station.airport, weather, state.get("zulu_seconds") or 0.0, variation, station.place)
        if text != self._text:
            samples, rate = self.tts.speak(text, voice=self.config.tts.atis_voice, speed=self.config.tts.atis_speed)
            if self.config.radio.enabled:
                samples = radio_effect(samples, rate, self.config.radio.noise)
            self._text, self._audio = text, (samples, rate)
            self.emit({"type": "atis", "airport": station.airport.ident, "mhz": f"{khz / 1000:.3f}", "text": text})
        assert self._audio is not None, "made with the text, above or at an earlier look"
        ticket = self.player.play(*self._audio)
        self.player.wait(
            ticket, should_stop=lambda: self._halt.is_set() or self.busy.is_set() or tuned_khz(self.bridge.snapshot()) != khz
        )
        self.clock.wait(self._halt, 2)  # pause between repeats

    def _unprompted(self, station: AnyStation, state: SimState) -> bool:
        """Say what the controller has to say without being asked. True when something was said."""
        airport = station.airport
        weather = observe(self.db, airport, state) if airport else None
        issue = self.book.current(airport, weather, state.get("zulu_seconds") or 0.0) if airport and weather else None
        assert self.engine is not None, "only a controller with rules speaks unasked"
        reply = self._still_to_say(station) or self.engine.tick(station, issue, state)
        if not reply or not reply.text:
            return False
        self._chatter_until = 0.0
        datalink = self.datalink
        if datalink is not None and datalink.takes(station, reply):
            datalink.tell(station, reply)  # written on the aircraft's own screen, not spoken
            return True
        event: dict[str, Any] = {"type": "atc", "station": station.callsign, "text": reply.text, "unprompted": True}
        if reply.event:
            event["event"] = reply.event
        khz = tuned_khz(state)
        free = lambda: not (self._halt.is_set() or self.busy.is_set() or self._retuned(khz))  # noqa: E731
        began = self.clock.monotonic()
        try:
            ticket = transmit(self.tts, self.player, reply.text, station_voice(self.tts, station), self.config.radio,
                              on_sound=lambda: self._saying(reply, event, began), go=free)  # fmt: skip
        except Exception:
            self._unsaid = (station.key, reply)  # the voice could not be made: tried again, not lost
            raise
        if ticket is None:
            # The pilot keyed the microphone, or a call began, or the radio was retuned, while the voice was being
            # made: the controller waits, and says it when the frequency is next free.
            self._unsaid = (station.key, reply)
            self._not_said(station.callsign, reply, "the frequency was taken while the voice was being made", began)
            return True
        # Tuned away mid-sentence: the rest is not heard on the new frequency.
        self.player.wait(ticket, should_stop=lambda: self._halt.is_set() or self.busy.is_set() or self._retuned(khz))
        if self.after:
            self.after()
        return True

    def _still_to_say(self, station: AnyStation) -> Reply | None:
        """A call that was decided and not said, if it is still this station's to say. An instruction that has
        been replaced, or a station that is no longer tuned, drops it: the engine says it again if it must."""
        if self._unsaid is None:
            return None
        key, reply = self._unsaid
        same = key == station.key
        if reply.expect:
            assert self.engine is not None, "the reply is one of its own"
            with self.engine.lock:
                pending = self.engine.flight.pending
                # Still the instruction in force, or the "I say again" of the one that is.
                wanted = pending is reply or (reply.correction and pending is not None and pending.expect == reply.expect)
            if not wanted:
                self._unsaid = None
                self._not_said(station.callsign, reply, "dropped: another instruction or a readback came first")
                return None
            # Two controllers may share a frequency, and which of them answers on it changes as the aircraft flies on:
            # the pilot has not touched the radio, and hears it.
            given_on = self.engine.flight.pending_khz
            same = same or (given_on is not None and abs(given_on - station.khz) <= 5)
            if not same:
                return None  # kept for when that controller is tuned again: an instruction nobody heard is not lost
        self._unsaid = None
        return reply if same else None

    def _saying(self, reply: Reply, event: dict, began: float | None = None) -> None:
        """The call is heard from now: it goes in the log, and the wait for its readback starts now."""
        assert self.engine is not None, "the reply is one of its own"
        self.engine.on_air(reply)
        if began is not None:
            event["voice_s"] = round(self.clock.monotonic() - began, 1)  # how long the voice took to make
        self.emit(event)

    def _not_said(self, callsign: str, reply: Reply, why: str, began: float | None = None) -> None:
        """For the journal only: a call that was decided and has not been heard, so that it can be found later."""
        note: dict[str, Any] = {"type": "unsaid", "station": callsign, "text": reply.text, "why": why}
        if began is not None:
            note["voice_s"] = round(self.clock.monotonic() - began, 1)
        self.emit(note)

    def _retuned(self, khz: int | None) -> bool:
        now = tuned_khz(self.bridge.snapshot())
        return now is None or khz is None or abs(now - khz) > 5  # a sim that settles 118.420 to 118.425 has not

    # ---- other aircraft on the frequency (sound only) -----------------------

    def _quiet(self) -> None:
        """The frequency was left: an exchange still playing belongs to it and stops."""
        if self.clock.monotonic() < self._chatter_until:
            self.player.stop()
        self._chatter_key, self._chatter_until = None, 0.0

    def _real_voices(self, station: AnyStation) -> bool:
        """Whether the other flights on this frequency are the real aircraft around: real-world traffic is on,
        its feed is answering, and the station is one whose traffic the feed shows. A clearance delivery's
        flights are parked and say nothing to the feed, and an airfield with no controller has light aircraft
        the feed seldom sees: those stay invented."""
        feed = self.traffic_feed
        if feed is None or station.kind not in partyline.STATIONS:
            return False
        if station.airport is not None and vfr_service(station):
            return False  # an information officer or a common frequency: no controller gives instructions here
        status = feed.status()
        return not status["error"] and status["age_s"] is not None and status["age_s"] <= partyline.FEED_OLD_S

    def _chatter(self, station: AnyStation, state: SimState) -> None:
        mode = self.config.atc.chatter
        now = self.clock.monotonic()
        if self._chatter_key != station.key:
            self._quiet()
            self._chatter_key = station.key
            self._chatter_at = now + self._rng.uniform(*chatter.FIRST_AFTER_S)
            return
        if mode not in ("some", "busy"):
            if now < self._chatter_until:  # switched off in the settings: an exchange that is playing stops too
                self.player.stop()
                self._chatter_until = 0.0
            return
        airport = station.airport
        weather = observe(self.db, airport, state) if airport else None
        issue = self.book.current(airport, weather, state.get("zulu_seconds") or 0.0) if airport and weather else None
        real = self._real_voices(station)
        assert self.engine is not None, "only a frequency with a controller, or with rules, has other flights on it"
        if real:
            # Looked at on every tick, speaking or not: a call is made when the aircraft is seen to act.
            self.party.listen(station, issue, self.engine, state, self.engine._callsign(state))
        if now < self._chatter_at or now < self._chatter_until:
            return
        if self.engine.waiting_on(station, state) or getattr(self.player, "playing", False):
            self._chatter_at = now + 4  # the controller is waiting for your readback, or someone is talking
            return
        call = self.party.take() if real else None
        if call is not None:
            self._chatter_at = now + partyline.GAP_S[mode]
            found: tuple[str, str, str] | None = (call.callsign, call.said, call.answered)
        elif real:
            return  # the real aircraft are the traffic on this frequency: when none acts, it is quiet
        else:
            self._chatter_at = now + chatter.gap_seconds(station.kind, mode, self._rng)
            found = chatter.exchange(station, issue, self.engine, self._rng, self.engine._callsign(state))
        if not found:
            return
        callsign, said, answered = found
        voice = station_voice(self.tts, station)
        first, rate = self.tts.speak(said, **voice) if answered else (None, 0)
        others = [n for n in getattr(self.tts, "voices", list)() if n != voice.get("voice") and "santa" not in n]
        other = {"voice": self._rng.choice(others)} if others else {}
        if answered:
            second, _ = self.tts.speak(answered, **other)
            samples = np.concatenate([first, np.zeros(int(rate * 0.35), dtype=np.float32), second])
        else:
            samples, rate = self.tts.speak(said, **other)  # a blind call: it is another pilot speaking, not the station
        if self.config.radio.enabled:
            samples = radio_effect(samples, rate, self.config.radio.noise * 1.5)
        if self.busy.is_set() or self._halt.is_set() or getattr(self.player, "playing", False):
            return  # you keyed the microphone, or a controller started talking, while this was being prepared
        event: dict[str, Any] = {
            "type": "chatter",
            "station": station.callsign,
            "callsign": callsign,
            "said": said,
            "answered": answered,
        }
        if call is not None:
            event["real"] = True  # a real aircraft, doing what was said: not an invented flight
        self.emit(event)
        self.player.play(samples * 0.6, rate)
        self._chatter_until = self.clock.monotonic() + len(samples) / rate
