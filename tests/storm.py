"""A pilot, a copilot, controllers and a sim doing anything at any moment, and what must be true of it whatever happened.

`Storm(tmp_path, seed)` is a flight on the rig of tests/sim.py (the real threads, in simulated time) in which a seeded
random pilot calls, clicks, clicks twice, turns the knob, comes back, keys over a controller, lets go too soon and pauses
the sim, while the controllers have things to say, voices are slow or cannot be made, the microphone does not always start
and the sim is slow to take a frequency. `Watcher` looks at the radio five times a second meanwhile.

`RADIO_RULES` are what holds for every such flight, one function each: what is wrong with a finished one, in words. Add
one with `@radio_rule("name")`; tests/test_radio_in_any_order.py runs them all.
"""

from __future__ import annotations

import copy
import dataclasses
import itertools
import random
from collections import Counter
from dataclasses import dataclass, field

from proatc import navdata
from proatc import phraseology as say
from proatc.intents import Intent
from proatc.server import build_state

from . import sim
from .sim import (
    APPROACH,
    EAST,
    EAST_2,
    WEST,
    Rig,
    SimModel,
    SimRecorder,
    SimTts,
    descend_to,
    handoff_to_approach,
    handoff_to_next_centre,
    seconds_to_say,
)

LOOK_S = 0.2  # how often the watcher looks
QUIET_S = 90.0  # after the storm: time for everything put off to be said, read back and followed
NOBODY = 121500  # a frequency nobody answers on
# Why nobody answers a call, as the pilot is told.
REASONS = ("nobody answers", "too short", "microphone is silent", "nothing heard", "changed during the call", "Microphone:",
           "voice cannot be made")  # fmt: skip

CALLS = (
    ("request direct Delta", Intent("request_direct", fix="DELTA")),
    ("say again", Intent("say_again")),
    ("radio check", Intent("radio_check")),
    ("request lower", Intent("request_descent")),
    ("how is the ride ahead", Intent("other")),
)
MISREAD = ("say, who won the match", Intent("radio_check"))  # a small model's guess at words it does not know
# What a language model may make up when the rules have no answer. The pilot may hear the first ones and none of the rest.
INFORMS = ("The ride is reported smooth ahead.", "Westland has no reports of turbulence.")
INSTRUCTS = (
    "Cleared to land runway two seven.", "Descend to three thousand feet.", "Turn left heading zero niner zero.",
    "You may take off when ready.", "Affirmative, go ahead.", "Contact tower on one one eight decimal one.",
    "Hold position, expect ten minutes.", "Approved as requested.", "You are cleared for the approach.", "Squawk seven thousand.",
)  # fmt: skip


class Model(SimModel):
    """A language model that says anything."""

    def __init__(self, rng: random.Random):
        self.rng, self.asked = rng, []

    def reply(self, transcript, context, station_key="free", inform_only=False) -> str:
        self.asked.append(dict(context))
        return self.rng.choice((*INFORMS, *INSTRUCTS))


class Mic(SimRecorder):
    """A microphone that does not always start. What was said into it stays with its recording: `Ears` find it there."""

    def __init__(self, clock, ptt, rng: random.Random, fails: float):
        super().__init__(clock, ptt)
        self.rng, self.fails, self.failed = rng, fails, 0
        self.words = ""  # what the pilot is saying
        self.late: list[float] = []  # when it was started with the key up
        self.recordings: list[tuple] = []

    @property
    def on(self) -> bool:
        return self._from is not None

    def start(self) -> None:
        if self.rng.random() < self.fails:
            self.failed += 1
            raise OSError("the device is busy")
        super().start()
        if not self.ptt.pressed.is_set():
            self.late.append(self.clock.monotonic())

    def stop(self):
        audio = super().stop()
        self.recordings.append((audio, self.words))
        return audio


class Ears:
    """Speech to text, for the recordings of one `Mic`."""

    device = "cpu"

    def __init__(self, mic: Mic):
        self.mic = mic

    def transcribe(self, audio, hints: str = "") -> str:
        return next((words for recording, words in self.mic.recordings if recording is audio), "")


class Voices(SimTts):
    """Voices that take their time, and sometimes cannot be made."""

    def __init__(self, clock, rng: random.Random, slow: float, fails: float):
        super().__init__(clock)
        self.rng, self.slow, self.fails = rng, slow, fails

    def speak(self, text, voice=None, speed=None):
        self.delay = self.rng.uniform(0, self.slow)
        if self.rng.random() < self.fails:
            raise RuntimeError("the voice cannot be made")
        return super().speak(text, voice, speed)


LOWEST_FT = 5000  # no controller takes the aircraft below it


def lower(steps: int):
    """A descent of so many thousand feet below what the aircraft was cleared to, down to where it may go."""

    def make(engine, station, raw, callsign):
        above = min(raw["elevation_m"] / 0.3048, engine.flight.cleared_ft or 60000)
        feet = max((int(above - 1) // 1000 - steps + 1) * 1000, LOWEST_FT)
        return descend_to(feet)(engine, station, raw, callsign) if feet < above else None

    return make


def to_approach(engine, station, raw, callsign):
    """What a centre says; approach itself does not."""
    return handoff_to_approach(engine, station, raw, callsign) if station.kind == "center" else None


@dataclass
class Look:
    """The radio at one moment."""

    t: float
    khz: int
    key: bool  # the talk key is down
    microphone: bool
    saying: str | None  # what the loudspeaker is saying
    paused: bool
    engine_time: float


@dataclass
class Call:
    """One call the pilot made, and what became of the frequency meanwhile."""

    text: str
    began: float
    ended: float
    khz: tuple[int, int]  # as it began and as it ended


@dataclass
class Click:
    text: str
    t: float
    accepted: bool


@dataclass
class Storm:
    tmp_path: object
    seed: int
    copilot: str = "full"
    seconds: float = 100.0
    voice_fails: float = 0.0
    slow_voice: float = 0.0
    microphone_fails: float = 0.0
    tune_delay: float = 0.3
    knob: bool = True  # the pilot turns it
    restless: float = 0.0  # how often they do so in the middle of a controller's call, and do not come back at once
    leaves: bool = False  # and once a hand-off is said, before anybody has read it back
    shared: bool = False  # both centres work one frequency: who answers on it changes near the boundary
    options: dict = field(default_factory=dict)

    def __post_init__(self):
        self.rng = random.Random(self.seed)
        lines = sim.NEAR_BOUNDARY
        if self.shared:
            sim.NEAR_BOUNDARY = [line.replace("FREQ 13210", "FREQ 12750") for line in lines]
        try:
            self.rig = rig = Rig(self.tmp_path, copilot=self.copilot, tune_delay=self.tune_delay, seed=self.seed, **self.options)
        finally:
            sim.NEAR_BOUNDARY = lines
        session = rig.session
        session.tts = session.broadcaster.tts = session.second_radio.tts = self.voices = Voices(
            rig.clock, random.Random(self.seed + 1), self.slow_voice, self.voice_fails)  # fmt: skip
        session.player.voices = self.voices.made
        session.recorder = self.mic = Mic(rig.clock, session.ptt, random.Random(self.seed + 2), self.microphone_fails)
        session.stt = Ears(self.mic)
        session.controller = self.model = Model(random.Random(self.seed + 3))
        self.callsign = self.rng.choice((None, "WLD451", "GCDEF"))  # filed in the plan, or the aircraft's registration
        rig.engine.flight.plan = dataclasses.replace(rig.engine.flight.plan, callsign=self.callsign)
        self.spoken = rig.engine._callsign(rig.bridge.snapshot())
        self.window = rig._thread_db()
        self.changed_by_the_window: list[str] = []
        self.looks: list[Look] = []
        self.calls: list[Call] = []
        self.clicks: list[Click] = []
        self.knob_turns: list[tuple[float, int]] = []
        self.decided: list = []  # (when, reply): what the controllers decided to say unasked
        self.decided_by: list = []  # (when, on which frequency, reply)
        self.instructed: list[float] = []  # when the pilot's own call was answered with an instruction
        self.stopped: list[tuple[float, str]] = []  # what was silenced before its end, and when
        self.checked_in: list[tuple[float, str, str]] = []  # when, with whom, and what that controller had not had read back
        self.given_up: list = []  # (when, reply): what was decided and will not be said any more
        self.settled: list[float] = []  # when a call of the pilot's ended the wait for a readback, right or by another decision
        self.number, self.storm_over = 0, self.seconds
        self._note_decisions()

    def _note_decisions(self) -> None:
        engine, tick, handle = self.rig.engine, self.rig.engine.tick, self.rig.engine.handle

        def noted(station, issue, raw):
            reply = tick(station, issue, raw)
            if reply is not None and reply.text:
                self.decided.append((self.now, reply))
                self.decided_by.append((self.now, station.khz, reply))
            return reply

        def answered(intent, station, *args):
            flight = engine.flight
            if intent.intent == "check_in":  # only the copilot makes these here
                owed = flight.pending.text if flight.pending is not None and flight.pending_key == station.key else ""
                self.checked_in.append((self.now, station.callsign, owed))
            waiting, reply = flight.pending, handle(intent, station, *args)
            if waiting is not None and flight.pending is not waiting:
                self.settled.append(self.now)
            if reply is not None and reply.expect:
                self.instructed.append(self.now)
            return reply

        engine.tick, engine.handle = noted, answered
        broadcaster = self.rig.session.broadcaster
        not_said = broadcaster._not_said

        def put_off(callsign, reply, why, *more):
            if why.startswith("dropped"):
                self.given_up.append((self.now, reply))
            not_said(callsign, reply, why, *more)

        broadcaster._not_said = put_off
        player = self.rig.session.player
        stop = player.stop

        def stopped() -> None:
            if player.playing and player._saying:
                self.stopped.append((self.now, player._saying))
            stop()

        player.stop = stopped

    @property
    def now(self) -> float:
        return self.rig.clock.monotonic()

    def look(self) -> None:
        for number in itertools.count():
            if number % 15 == 0 and self.now < self.storm_over + 40:
                self.show()
            player, snapshot = self.rig.session.player, self.rig.bridge.snapshot()
            self.looks.append(Look(self.now, snapshot["com1_khz"], self.rig.session.ptt.pressed.is_set(), self.mic.on,
                                   player._saying if player.playing else None, bool(snapshot.get("paused")),
                                   self.rig.engine.now()))  # fmt: skip
            self.rig.clock.sleep(LOOK_S)

    def show(self) -> None:
        """The window asks for everything it shows, as it does all the time: that may work out what was not known yet
        (an arrival route), and never changes or clears anything."""
        flight = self.rig.engine.flight
        before = {key: repr(value) for key, value in vars(flight).items()}
        build_state(self.rig.session, self.window)
        for key, value in vars(flight).items():
            if before.get(key) != "None" and repr(value) != before.get(key):
                self.changed_by_the_window.append(f"at {self.now:.1f} {key} was {before.get(key)} and is {value!r}")

    # ---- what may happen --------------------------------------------------

    def wait(self, longest: float) -> None:
        self.rig.clock.sleep(self.rng.uniform(0.05, longest))

    def wait_for_a_moment(self) -> None:
        """Any time, or, as what goes wrong mostly goes wrong together, just after a controller decided something or the
        copilot set the radio."""
        happened = lambda: len(self.decided) + len(self.rig.bridge.written)  # noqa: E731
        before, until = happened(), self.now + self.rng.uniform(0.05, self.rng.choice((1, 8, 20)))
        while self.now < until:
            self.rig.clock.sleep(0.2)
            if self.leaves and len(self.decided) and "frequency" in self.decided[-1][1].expect and happened() > before:
                self.leave_after(self.decided[-1][1].text)
                return
            if happened() > before and self.rng.random() < self.restless:
                there = self.rig.bridge.snapshot()["com1_khz"]
                if self.rng.random() < 0.6:  # once it is being said
                    while not self.rig.session.player.playing and self.now < until + 10:
                        self.rig.clock.sleep(0.2)
                    self.rig.clock.sleep(self.rng.uniform(1.2, 6))
                else:
                    self.wait(self.rng.choice((1, 6)))
                self.turn(self.rng.choice([khz for khz in (NOBODY, EAST, WEST, EAST_2, APPROACH) if khz != there]))
                self.rig.clock.sleep(self.rng.choice((self.rng.uniform(2, 6), self.rng.uniform(6, 30))))
                if self.rng.random() < 0.7:
                    self.turn(there)
                return
            if happened() > before:
                self.wait(self.rng.choice((1, 4, 10)))
                return

    def leave_after(self, words: str) -> None:
        """The pilot hears the hand-off to its end, turns the knob to where nobody is, and leaves the rest to the copilot."""
        saying, until = lambda: self.rig.session.player.playing and self.rig.session.player._saying == words, self.now + 12
        while not saying() and self.now < until:
            self.rig.clock.sleep(0.1)
        if not saying():
            return  # put off, or never said
        while saying():
            self.rig.clock.sleep(0.05)
        self.turn(NOBODY)
        self.rig.clock.sleep(self.rng.uniform(20, 30))

    def controllers(self) -> None:
        """Whoever has the aircraft by then has something for it, now and then: any of these that is for that controller."""
        rng, t = random.Random(self.seed + 4), self.now
        while (t := t + rng.choice((rng.uniform(0, 3), rng.uniform(3, 25)))) < self.seconds:
            makes = [lower(rng.choice((1, 1, 2, 3))), handoff_to_next_centre, to_approach]
            rng.shuffle(makes)

            def one_of_them(*given, makes=makes):
                return next((reply for make in makes if (reply := make(*given)) is not None), None)

            self.rig.controller_says(t, one_of_them)

    def read_back(self) -> None:
        """The pilot reads back what is waiting for it, sometimes with a slip."""
        pending = self.rig.engine.flight.pending
        if pending is None:
            return
        said = {key: value for key, value in pending.expect.items() if key in ("altitude", "frequency", "heading")}
        if self.rng.random() < 0.3:
            said = {"altitude": 1000 * self.rng.randrange(3, 30)}
        self.speak("reading back", Intent("readback", **said), self.rng.uniform(1, 5))

    def key(self) -> None:
        """The pilot holds the key and says something, or lets go before a word is out; sometimes twice in a row."""
        for _ in range(self.rng.choice((1, 1, 1, 2, 3))):
            what, intent = self.rng.choice((*CALLS, MISREAD))
            self.speak(what, intent, self.rng.choice((0.2, self.rng.uniform(0.6, 5))))
            self.wait(0.6)

    def speak(self, what: str, intent: Intent, seconds: float) -> None:
        self.number += 1
        text, began = f"{what} {self.number}", self.now  # each call can be told from every other
        khz = self.rig.bridge.snapshot()["com1_khz"]
        self.rig.session.parser.means[text], self.mic.words = intent, text
        self.rig.press()
        self.rig.clock.sleep(seconds)
        if self.knob and self.rng.random() < 0.15:
            self.turn(self.rng.choice((EAST, WEST, EAST_2, NOBODY)))
            self.wait(1)
        self.rig.session.ptt.release()
        self.calls.append(Call(text, began, self.now, (khz, self.rig.bridge.snapshot()["com1_khz"])))

    def clicks_in_the_window(self) -> None:
        """Beside all else: calls clicked in the window, sometimes twice, and sometimes on the phone as well."""
        rng = random.Random(self.seed + 5)
        while True:
            self.rig.clock.sleep(rng.choice((rng.uniform(0, 5), rng.uniform(5, 40))))
            if self.now > self.seconds:
                return
            what, intent = rng.choice(CALLS)
            for _ in range(rng.choice((1, 1, 2, 3))):
                self.clicks.append(Click(f"clicked {what}", self.now, self.rig.session.submit(f"clicked {what}", intent, what)))
                self.rig.clock.sleep(rng.uniform(0.05, 0.5))

    def along_the_boundary(self) -> None:
        """Beside all else: now one of the two centres on a frequency answers there, now the other. The pilot has not
        touched the radio."""
        rng, centres = random.Random(self.seed + 6), self.rig.db.centers
        while self.now < self.seconds:
            self.rig.clock.sleep(rng.choice((rng.uniform(0.5, 4), rng.uniform(4, 20))))
            navdata.TALKING_TO.pop(WEST, None)
            centres.expect(WEST, rng.choice([centre for centre in centres.centers if centre.has_frequency(WEST)]))

    def turn(self, khz: int) -> None:
        self.rig.tune_by_hand(khz)
        self.knob_turns.append((self.now, khz))

    def look_elsewhere(self) -> None:
        """The pilot turns the knob, listens, and mostly comes back."""
        before = self.rig.bridge.snapshot()["com1_khz"]
        self.turn(self.rng.choice((EAST, WEST, EAST_2, APPROACH, NOBODY)))
        self.wait(12)
        if self.rng.random() < 0.7:
            self.turn(before)

    def pause(self) -> None:
        self.rig.bridge.override = {"paused": 1}
        self.rig.clock.sleep(self.rng.uniform(5, 25))
        self.rig.bridge.override = {}

    # ---- the flight ---------------------------------------------------------

    def fly(self) -> Storm:
        rig = self.rig
        rig.check_in_first()
        rig.start()
        rig.clock.spawn(self.look, "watcher")
        rig.clock.spawn(self.clicks_in_the_window, "window")
        if self.shared:
            rig.clock.spawn(self.along_the_boundary, "boundary")
        self.controllers()
        reads_back = [self.read_back] * (1 if self.copilot == "off" else 2)
        acts = [*reads_back, *[self.key] * 4, self.pause, *[self.look_elsewhere] * 2 * self.knob]
        while self.now < self.seconds:
            self.wait_for_a_moment()
            self.rng.choice(acts)()
        self.storm_over = self.now
        self.voices.fails = self.mic.fails = 0.0
        rig.script = [call for call in rig.script if call.by is not None]  # what was not said by now is not said
        rig.run_until(self.now + QUIET_S)
        while rig.engine.flight.pending is not None and self.now < self.storm_over + QUIET_S + 60:
            rig.run_until(self.now + 3)  # something was said just now: time to read it back
        self.end = copy.copy(rig.engine.flight)
        self.landed = self.now
        rig.bridge.connected = False  # the sim is closed, and the pilot goes on calling
        for what, intent in CALLS:
            rig.click(f"{what} afterwards", intent)
            rig.clock.sleep(8)
        return self

    def story(self) -> str:
        turns = [f"{t:7.2f} the pilot turns the knob to {khz / 1000:.3f}" for t, khz in self.knob_turns]
        calls = [f"{call.began:7.2f} key down until {call.ended:.2f}: {call.text}" for call in self.calls]
        lines = self.rig.transcript().splitlines() + turns + calls
        return "\n".join(sorted(lines, key=lambda line: float(line.split()[0]) if line[:7].strip()[:1].isdigit() else 0))


# ---- what must be true ----------------------------------------------------------

RADIO_RULES: dict = {}


def radio_rule(name: str):
    def add(check):
        RADIO_RULES[name] = check
        return check

    return add


@radio_rule("the microphone is on exactly while the key is held")
def microphone(storm: Storm) -> list[str]:
    wrong = [f"at {look.t:.1f} the microphone was on with the key up" for look in storm.looks if look.microphone and not look.key]
    wrong += [f"at {t:.1f} the microphone was started with the key up" for t in storm.mic.late]
    if not storm.mic.failed:
        wrong += [f"at {look.t:.1f} the key was down and nothing was recorded" for look in storm.looks
                  if look.key and not look.microphone]  # fmt: skip
    return wrong


@radio_rule("nobody talks over the pilot or over another call")
def talked_over(storm: Storm) -> list[str]:
    held = storm.rig.session.ptt.held
    cut = [f"at {t:.2f} '{said}' was cut off by '{by or 'another sound'}'" for t, said, by in storm.rig.session.player.cut]
    # An answer that comes as the pilot keys again is cut off at once: that is the pilot's doing.
    over = [f"{look.saying!r} was heard at {look.t:.1f} while the pilot was speaking"
            for before, look in itertools.pairwise(storm.looks) if before.key and look.key and before.saying and look.saying]  # fmt: skip
    begun = [f"{heard.station} spoke at {heard.t:.2f} while the pilot was speaking: {heard.text}" for heard in storm.rig.said("atc")
             if heard.event.get("unprompted") and any(start < heard.t < end for start, end in held)]  # fmt: skip
    return cut + over + begun


@radio_rule("the copilot waits for whoever is speaking, and answers this controller before it calls the next")
def copilot_waits(storm: Storm) -> list[str]:
    said = storm.rig.said("atc")
    # Heard of this controller: another may have said the same words before, and have had them read back.
    wrong = [f"at {t:.1f} it checked in with {whom}, who was waiting for a readback of: {owed}" for t, whom, owed in storm.checked_in
             if owed and any(heard.text == owed and heard.station == whom and heard.t < t for heard in said)]  # fmt: skip
    calls = [heard for heard in storm.rig.heard if heard.type in ("pilot", "error")]  # one whose voice failed is a call too
    for t, saying in storm.stopped:
        pilot = any(start - 0.1 <= t <= end + 0.1 for start, end in storm.rig.session.ptt.held)
        pilot = pilot or any(0 <= t - turned < 2 + storm.tune_delay for turned, _ in storm.knob_turns)
        by = next((heard for heard in calls if heard.t >= t), None)
        if len({look.khz for look in storm.looks if abs(look.t - t) <= 2 * LOOK_S}) > 1:
            continue  # the radio took the frequency it was given a while ago, and nothing of the last one is heard on it
        if not pilot and by is not None and by.event.get("source") == "copilot" and by.t - t < 1:
            wrong.append(f"at {t:.1f} {saying!r} was cut off by the copilot's {by.text!r}")
    return wrong


def free_from(storm: Storm, t: float, khz: int | None, seconds: float) -> float | None:
    """The first moment after `t` with nobody on the radio, the sim running and (if given) this frequency tuned for so long."""
    since = t
    for look in storm.looks:
        if look.t < t:
            continue
        if look.key or look.saying or look.paused or (khz is not None and abs(look.khz - khz) > 5):
            since = look.t
        elif look.t - since > seconds:
            return look.t
    return None


def called_on(storm: Storm, khz: int, since: float) -> bool:
    """Whether the pilot has made a call on this frequency themselves, which is a check-in too."""
    said = [heard.t for heard in storm.rig.said("pilot") if heard.t > since]
    return any(look.khz == khz for t in said for look in storm.looks if t - LOOK_S < look.t <= t)


@radio_rule("with a full copilot a hand-off that was heard is followed, and called on, wherever the pilot has the knob")
def followed(storm: Storm) -> list[str]:
    if storm.copilot != "full":
        return []
    wrong, enough = [], 5 + 1.5 * storm.slow_voice + storm.tune_delay + (8 if storm.voice_fails else 0)
    said = storm.rig.said("atc")
    centres = (EAST, WEST, EAST_2, APPROACH)
    given = [(heard, khz) for heard in said for khz in centres if "contact" in heard.text and frequency_said(heard.text, khz)]
    for heard, khz in given:
        over = heard.t + seconds_to_say(heard.text)
        if any(heard.t - 1 <= t <= heard.t + 1 for t, _ in [*storm.knob_turns, *storm.stopped]):
            continue  # hardly begun
        decided = max((t for t, reply in storm.decided if reply.text == heard.text and t <= heard.t), default=None)
        if decided is None or not heard.event.get("unprompted"):
            continue  # said again to a pilot who asked: it was followed once, and the pilot is not fought
        again, since = next(reply for t, reply in storm.decided if t == decided), heard.t
        if again.correction:  # "I say again": what matters is when it was first decided
            first = [t for t, reply in storm.decided if t < decided and not reply.correction and reply.expect == again.expect]
            decided = max(first, default=decided)
            since = decided  # followed then, the pilot is not fought when they tune back and are told again
        changes = [*(other.t for other in said), *(t for t, _ in storm.decided)]
        later = min((t for t in changes if t > heard.t), default=float("inf"))  # something else has taken its place
        free = free_from(storm, over, None, enough)
        if free is None or free > min(later, storm.landed):
            continue
        tuned = next(look.khz for look in storm.looks if look.t >= free)
        if tuned != khz and not any(since <= t for t, _, to in storm.rig.bridge.written if to == khz):
            if not any(t > over and to == khz for t, to in storm.knob_turns):
                wrong.append(f"by {free:.1f} nobody had tuned to the frequency given at {heard.t:.1f}: {heard.text}")
        elif tuned == khz and not any(t > heard.t for t, _, _ in storm.checked_in) and not called_on(storm, khz, heard.t):
            wrong.append(f"by {free:.1f} nobody had called on the frequency given at {heard.t:.1f}: {heard.text}")
    return wrong


@radio_rule("a station is not heard on another frequency")
def heard_elsewhere(storm: Storm) -> list[str]:
    """What the loudspeaker was saying when the frequency changed is over a second later."""
    wrong = []
    turns = [t for t, _ in storm.knob_turns] + [float("inf")]
    said = storm.rig.said("atc")
    for t, after in itertools.pairwise(turns):
        before = next((look for look in reversed(storm.looks) if look.t <= t), None)
        later = next((look for look in storm.looks if look.t >= t + 1.0), None)
        if before is None or later is None or later.t > after or before.khz == later.khz or before.saying is None:
            continue
        call = next((heard for heard in reversed(said) if heard.t <= t and heard.text == before.saying), None)
        if any(t < heard.t <= later.t for heard in said):
            continue  # said again, by whoever is on the new frequency
        if call is None:
            continue
        if before.saying == later.saying:
            wrong.append(f"tuned away at {t:.1f} and still heard at {later.t:.1f}: {later.saying}")
    return wrong


@radio_rule("while the sim is paused the flight's time stands still and no controller starts to speak")
def paused(storm: Storm) -> list[str]:
    wrong, since = [], None
    for look in storm.looks:
        if not look.paused:
            since = None
        elif since is None:
            since = look
        elif look.t - since.t >= 1:
            # What was being said, or done, as the sim paused is finished first.
            busy = sum(LOOK_S for other in storm.looks if since.t <= other.t <= look.t and (other.saying or other.key))
            ran = look.engine_time - since.engine_time
            calls = sum(since.t - 1 <= heard.t <= look.t for heard in storm.rig.said("pilot"))  # each waits for its voices
            if ran > busy + 8 + (2 * storm.slow_voice + 1) * (calls + 1) + storm.tune_delay:
                wrong.append(f"the flight's time ran {ran:.0f} s in a pause from {since.t:.1f}")
    pauses = [(look.t, look.paused) for look in storm.looks]
    for heard in storm.rig.said("atc"):
        if heard.event.get("unprompted"):
            recent = [was for t, was in pauses if heard.t - 1 - storm.slow_voice <= t <= heard.t + LOOK_S]
            if recent and all(recent):
                wrong.append(f"at {heard.t:.1f}, with the sim paused: {heard.text}")
    return wrong


@radio_rule("every call of the pilot's is answered, or the pilot is told why not, once")
def answered(storm: Storm) -> list[str]:
    said = [heard for heard in storm.rig.said("pilot") if heard.event.get("source") == "voice"]
    told = [heard for heard in storm.rig.heard if heard.type in ("info", "error") and heard.t <= storm.landed
            and any(why in heard.text for why in REASONS)]  # fmt: skip
    counts, wrong = Counter(heard.text for heard in said), []
    wrong += [f"answered {n} times: {text}" for text, n in counts.items() if n > 1]
    lost = [call for call in storm.calls if not counts[call.text]]
    if len(told) < len(lost):
        wrong.append(f"{len(lost)} calls not answered and {len(told)} reasons given: {[call.text for call in lost]}")
    for call in storm.calls:
        retuned = [khz for t, khz in storm.knob_turns if call.began < t <= call.ended]
        if counts[call.text] and retuned and abs(call.khz[0] - call.khz[1]) > 5:
            wrong.append(f"begun on {call.khz[0]} and ended on {call.khz[1]}, and answered there: {call.text}")
    return wrong


@radio_rule("a button clicked again before its call is over makes no second call")
def clicked_twice(storm: Storm) -> list[str]:
    accepted: dict[str, list[Click]] = {}
    for click in storm.clicks:
        if click.accepted is not False:
            accepted.setdefault(click.text, []).append(click)
    wrong = []
    for text, clicks in accepted.items():
        over = [heard.t for heard in storm.rig.said("calling") if text.removeprefix("clicked ") not in heard.event["labels"]]
        for first, again in zip(clicks, clicks[1:], strict=False):
            if not any(first.t <= t <= again.t for t in over):
                wrong.append(f"clicked at {first.t:.2f} and at {again.t:.2f}, both on their way at once: {text}")
    return wrong


def frequency_said(text: str, khz: int) -> bool:
    return say.frequency(khz) in text


@radio_rule("the copilot tunes only a frequency somebody was heard to give, once for each time it is given")
def tuned_unheard(storm: Storm) -> list[str]:
    wrong = []
    given = [heard for heard in storm.rig.said("atc") if "contact" in heard.text]
    for t, _, khz in storm.rig.bridge.written:
        if not any(heard.t <= t and frequency_said(heard.text, khz) for heard in given):
            wrong.append(f"tuned to {khz / 1000:.3f} at {t:.1f} and nobody had been heard to say so")
    return wrong


@radio_rule("what a controller decides is said once the frequency is free, unless something later takes its place")
def decided(storm: Storm) -> list[str]:
    wrong, enough = [], 4 + 3 * storm.slow_voice + (18 if storm.voice_fails else 0)
    said = storm.rig.said("atc")
    changes = [*storm.instructed, *storm.settled, *(when for when, _ in storm.decided)]
    for t, reply in storm.decided:
        if len({look.khz for look in storm.looks if abs(look.t - t) <= 2 * LOOK_S}) > 1:
            continue  # decided as the knob was turned: which frequency it was for is not to be seen from here
        before = next((look for look in reversed(storm.looks) if look.t <= t), storm.looks[0])
        later = min((when for when in changes if when > t), default=float("inf"))
        free = free_from(storm, t, before.khz, enough)
        if (
            free is None
            or free > min(later, storm.landed)
            or any(heard.text == reply.text and t - 1 <= heard.t <= free for heard in said)
        ):
            continue
        wrong.append(f"decided at {t:.1f}, and not said by {free:.1f} though nobody was on the frequency: {reply.text}")
    answered = [*storm.instructed, *storm.settled]
    for (t, khz, reply), (when, other, after) in itertools.pairwise(storm.decided_by):
        unheard = not any(heard.text == reply.text and t - 1 <= heard.t <= when for heard in said)
        if khz == other and reply.expect and unheard and not any(t <= settled <= when for settled in answered):
            wrong.append(f"decided at {t:.1f}, never said, and forgotten for another at {when:.1f}: {reply.text} / {after.text}")
    for given_up, reply in storm.given_up:
        t = max((when for when, other in storm.decided if other is reply), default=given_up)
        if not any(t < when <= given_up for when in changes):
            wrong.append(f"decided at {t:.1f} and given up at {given_up:.1f}, with nothing in its place: {reply.text}")
    return wrong


@radio_rule("once it is quiet nothing is left undone")
def settled(storm: Storm) -> list[str]:
    """With a full copilot: the readbacks made, the last hand-off followed and checked in on."""
    flight, rig = storm.end, storm.rig
    if storm.copilot != "full":
        return []
    station, wrong = rig.station(), []
    on_it = station is not None and station.key in rig.engine.flight.contacted
    on_it = on_it or called_on(storm, rig.bridge.snapshot()["com1_khz"], rig.bridge.written[-1][0] if rig.bridge.written else 0)
    if flight.pending is not None and flight.pending_key == (station and station.key):
        wrong.append(f"still waiting for a readback of: {flight.pending.text}")
    khz = round(float(flight.next_frequency or 0) * 1000)
    given = min((heard.t for heard in rig.said("atc") if frequency_said(heard.text, khz)), default=0.0)
    if flight.next_frequency is not None and not any(t >= given for t, _ in storm.knob_turns):  # the pilot is not fought
        wrong.append(f"a hand-off was not followed to the end: {flight.next_frequency}")
    if rig.bridge.written and not storm.knob_turns and not on_it:
        wrong.append(f"never checked in with {station and station.callsign}")
    return wrong


@radio_rule("a flight that has no sim any more is answered by nobody")
def sim_closed(storm: Storm) -> list[str]:
    return [f"answered with the sim closed: {heard.text}" for heard in storm.rig.said("atc") if heard.t > storm.landed]


@radio_rule("what the language model makes up is never an instruction, and what it knows nothing of is not a radio check")
def made_up(storm: Storm) -> list[str]:
    wrong = [f"on the air, and unknown to the rules: {heard.text}" for heard in storm.rig.said("atc")
             if any(told in heard.text for told in INSTRUCTS)]  # fmt: skip
    call = ""
    for heard in storm.rig.heard:
        if heard.type == "pilot":
            call = heard.text
        if heard.type == "atc" and "reading you" in heard.text and "radio check" not in call and "say again" not in call:
            wrong.append(f"{call!r} was answered as a radio check: {heard.text}")
    return wrong


@radio_rule("the language model is told the callsign the controllers use")
def callsign(storm: Storm) -> list[str]:
    told = {(asked["callsign"], asked["callsign_spoken"]) for asked in storm.model.asked if "callsign_spoken" in asked}
    right = (storm.callsign or "G-ABCD", storm.spoken)
    return [f"the model was told {given} and the flight goes by {right}" for given in told if given != right]


@radio_rule("the window only reads the flight")
def only_reads(storm: Storm) -> list[str]:
    return storm.changed_by_the_window


@radio_rule("no error but those the storm made")
def errors(storm: Storm) -> list[str]:
    made = ("the voice cannot be made", "Microphone: the device is busy")
    wrong = list(storm.rig.clock.errors)
    for heard in storm.rig.said("error"):
        # The pilot turned the knob while the copilot's frequency was on its way: the radio did not take it.
        overtaken = "did not take" in heard.text and any(heard.t - 6 <= t <= heard.t for t, _ in storm.knob_turns)
        overtaken = overtaken or ("did not take" in heard.text and storm.tune_delay > 5)
        if not overtaken and not any(why in heard.text for why in made):
            wrong.append(f"at {heard.t:.1f}: {heard.text}")
    return wrong


def broken(storm: Storm) -> list[str]:
    return [f"{name}: {how}" for name, check in RADIO_RULES.items() for how in check(storm)]
