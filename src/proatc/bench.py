"""Benchmarks for the two parts of the app that are not deterministic: hearing and understanding.

- `proatc bench-speech`: radio calls are spoken by the local voices (several of them, clean and through
  the radio effect with noise), then run through speech recognition. Reports the word error rate
  and how often the numbers that matter (runways, squawks, frequencies, levels) come out right.
  Synthetic voices are not people, so this measures changes (a new model, a new setting, a new
  prompt), not how well it hears you.
- `proatc bench-intents`: a fixed set of transcripts, including the mistakes speech recognition
  makes, is run through the language model. Reports how often the intent and each value are right.
  This calls the configured model (about ninety short requests: a fraction of a cent on OpenRouter).

Neither runs in CI: both need models or a key. Run them when changing stt.py, intents.py or the model.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import heard
from .intents import IntentParser, _clean
from .smallmodel import SmallParser

if TYPE_CHECKING:
    from typing import Any

    from .intents import Intent

# ---- speech -------------------------------------------------------------------

CALLSIGN = "Speedbird one two three"
SPOKEN = (
    "Heathrow Delivery, Speedbird one two three, information Kilo, request I F R clearance to Edinburgh",
    "Cleared to Edinburgh via the Ultib one Juliett departure, squawk four five two one, Speedbird one two three",
    "Heathrow Ground, Speedbird one two three, request push and start",
    "Taxi to holding point runway two seven right via Alfa, Bravo and Lima, hold short runway two seven left",
    "Holding short runway two seven left, request crossing, Speedbird one two three",
    "Heathrow Tower, Speedbird one two three, ready for departure",
    "Runway two seven right, cleared for takeoff, Speedbird one two three",
    "London Control, Speedbird one two three, passing altitude four thousand feet climbing flight level one niner zero",
    "Climb flight level three six zero, Speedbird one two three",
    "Request direct Bibax, Speedbird one two three",
    "Descend flight level two six zero, level by Inpip, Speedbird one two three",
    "Turn left heading zero niner zero, descend altitude three thousand feet, Q N H one zero zero six",
    "Reduce speed one eight zero knots, Speedbird one two three",
    "Cleared I L S approach runway two seven left, report established, Speedbird one two three",
    "Established I L S runway two seven left, Speedbird one two three",
    "Contact Heathrow Tower one one eight decimal five zero five, Speedbird one two three",
    "Going around, Speedbird one two three",
    "Request diversion to Glasgow, Speedbird one two three",
    "Runway vacated, Speedbird one two three",
    "Mayday, mayday, mayday, Speedbird one two three, engine failure, request immediate return",
    "Biggin Tower, Golf Bravo X-ray Yankee Zulu, eight miles south, inbound for landing",
    "Join left hand downwind runway two one, Q N H one zero one eight, Golf Bravo X-ray Yankee Zulu",
    "Request zone transit, Golf Bravo X-ray Yankee Zulu",
    "Farnborough Radar, Golf Bravo X-ray Yankee Zulu, request traffic service",
    "Squawk seven zero zero zero, Golf Bravo X-ray Yankee Zulu",
)
WORD_DIGITS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "tree": "3", "four": "4", "five": "5", "fife": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "niner": "9",
}  # fmt: skip
VOICES = ("am_michael", "af_sarah", "bm_george", "bf_emma")
CONDITIONS = (("clean", None), ("radio", 0.012), ("noisy radio", 0.05))


def normalise(text: str) -> list[str]:
    """Words, lower case, no punctuation, digits one by one: so '27L' and 'two seven left' compare equal."""
    text = re.sub(r"(\d)", r" \1 ", text.lower())
    words = re.sub(r"[^a-z0-9 ]", " ", text).split()
    return [WORD_DIGITS.get(word, word) for word in words]


def word_errors(expected: list[str], heard: list[str]) -> int:
    """Edit distance in words: substitutions, insertions and deletions."""
    row = list(range(len(heard) + 1))
    for i, want in enumerate(expected, 1):
        previous, row[0] = row[0], i
        for j, got in enumerate(heard, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (want != got))
    return row[-1]


def numbers(words: list[str]) -> list[str]:
    """Runs of digits in order: the runway, the squawk, the frequency, the level."""
    return [run.replace(" ", "") for run in re.findall(r"(?:\d ?)+", " ".join(words))]


@dataclass
class SpeechRow:
    voice: str
    condition: str
    words: int = 0
    errors: int = 0
    calls: int = 0
    numbers_right: int = 0
    seconds: float = 0.0

    @property
    def wer(self) -> float:
        return self.errors / self.words if self.words else 0.0


def bench_speech(tts: Any, stt: Any, quick: bool = False, report: Any = print) -> list[SpeechRow]:
    import numpy as np
    from scipy.signal import resample_poly

    from .radio_fx import radio_effect

    phrases = SPOKEN[::3] if quick else SPOKEN
    # Two men and two women, American and British, whichever engine is in use.
    voices = [voice for voice in VOICES if voice in tts.voices()]
    voices = voices or [next(v for v in tts.voices() if v.startswith(group)) for group in ("am", "af", "bm", "bf")]
    rows = []
    for voice in voices[:2] if quick else voices:
        spoken = [tts.speak(phrase, voice=voice, speed=1.0) for phrase in phrases]  # once per voice: the slow part
        for condition, noise in CONDITIONS:
            row = SpeechRow(voice, condition)
            for phrase, (samples, rate) in zip(phrases, spoken):
                if noise is not None:
                    samples = radio_effect(samples, rate, noise)
                audio = resample_poly(samples, 16000, rate).astype(np.float32)
                started = time.perf_counter()
                heard = stt.transcribe(audio, hints=f"{CALLSIGN}. Waypoints: Bibax, Inpip, Ultib.")
                row.seconds += time.perf_counter() - started
                want, got = normalise(phrase), normalise(heard)
                row.words += len(want)
                row.errors += word_errors(want, got)
                row.calls += 1
                row.numbers_right += numbers(want) == numbers(got)
            rows.append(row)
            report(
                f"{voice:11} {condition:12} word errors {row.wer * 100:5.1f}%   numbers right {row.numbers_right}/{row.calls}   "
                f"{row.seconds / row.calls:.2f} s a call"
            )
    words, errors = sum(r.words for r in rows), sum(r.errors for r in rows)
    calls, right = sum(r.calls for r in rows), sum(r.numbers_right for r in rows)
    report(f"overall: word errors {errors / words * 100:.1f}%, numbers right {right}/{calls} ({right / calls * 100:.0f}%)")
    return rows


# ---- understanding ---------------------------------------------------------------

# (what speech recognition wrote, the controller's last instruction, what it means)
OFF_TRACK_SAID = (
    "Speedbird one two three, you appear to be six miles off the departure track, confirm you are following the departure"
)
APPROACH_SAID = "Speedbird one two three, turn left heading zero niner zero, expect I L S approach runway zero one left"
UNDERSTOOD = (
    ("Heathrow Delivery, Speedbird 123, information kilo, request IFR clearance to Edinburgh", "", {"intent": "request_clearance", "flight_rules": "IFR", "atis": "K"}),
    ("delivery speedbird one two three request clearance to paris with information bravo", "", {"intent": "request_clearance", "atis": "B"}),
    ("request VFR departure to the north", "", {"intent": "request_clearance", "flight_rules": "VFR", "compass": "north"}),
    ("request push and start", "", {"intent": "request_pushback"}),
    ("ground speedbird 123 request taxi", "", {"intent": "request_taxi"}),
    ("holding short runway 27 left request crossing", "", {"intent": "request_crossing", "runway": "27L"}),
    ("we're not sure where to go, request progressive taxi", "", {"intent": "request_progressive"}),
    ("tower speedbird 123 ready for departure", "", {"intent": "ready_for_departure"}),
    ("holding short two seven right ready", "", {"intent": "ready_for_departure", "runway": "27R"}),
    ("runway two seven right cleared for take off speedbird one two three", "Speedbird one two three, runway two seven right, cleared for takeoff", {"intent": "readback", "runway": "27R"}),
    ("cleared for takeoff runway 27 left", "Speedbird one two three, runway two seven right, cleared for takeoff", {"intent": "readback", "runway": "27L"}),
    ("squawk 4521 speedbird 123", "Speedbird one two three, cleared to Edinburgh, squawk four five two one", {"intent": "readback", "squawk": "4521"}),
    ("roger", "Speedbird one two three, descend flight level one two zero", {"intent": "readback"}),
    ("wilco speedbird 123", "Speedbird one two three, report established", {"intent": "readback"}),
    ("london control speedbird 123 passing 4000 climbing flight level 190", "", {"intent": "check_in", "altitude": 19000}),
    ("departure speedbird one two three passing two thousand five hundred", "", {"intent": "check_in"}),
    ("request higher", "", {"intent": "request_climb"}),
    ("request flight level three eight zero", "", {"intent": "request_climb", "altitude": 38000}),
    ("request descent", "", {"intent": "request_descent"}),
    ("request lower", "", {"intent": "request_descent", "via_arrival": False}),
    ("request descent via the blfrg three arrival", "", {"intent": "request_descent", "via_arrival": True}),
    ("can we descend via the star", "", {"intent": "request_descent", "via_arrival": True}),
    ("request direct bee backs", "", {"intent": "request_direct", "fix": "BIBAX"}),
    ("request direct BIBAX", "", {"intent": "request_direct", "fix": "BIBAX"}),
    ("descend flight level 260 level by inpip", "Speedbird one two three, descend flight level two six zero, level by Inpip", {"intent": "readback", "altitude": 26000}),
    ("left heading 090 descend 3000 feet qnh 1006", "Speedbird one two three, turn left heading zero niner zero, descend altitude three thousand feet, Q N H one zero zero six", {"intent": "readback", "heading": 90, "altitude": 3000, "qnh": 1006}),
    ("heading three six zero", "Speedbird one two three, fly heading three six zero", {"intent": "readback", "heading": 360}),
    ("contact tower 118.505", "Speedbird one two three, contact Heathrow Tower one one eight decimal five zero five", {"intent": "readback", "frequency": "118.505"}),
    ("one one eight decimal five speedbird one two three", "Speedbird one two three, contact Heathrow Tower one one eight decimal five", {"intent": "readback", "frequency": "118.500"}),
    ("established ILS runway 27 left", "", {"intent": "established", "runway": "27L"}),
    ("request the RNAV approach", "", {"intent": "request_approach", "approach": "RNAV"}),
    ("request the RNAV zulu approach runway 21", "", {"intent": "request_approach", "approach": "RNAV", "variant": "Z"}),
    ("can we have the ILS instead", "", {"intent": "request_approach", "approach": "ILS"}),
    ("field in sight request visual approach", "", {"intent": "request_visual"}),
    ("request holding", "", {"intent": "request_hold"}),
    ("ready for the approach", "Speedbird one two three, hold at Lambourne as published, advise when ready for the approach", {"intent": "cancel_hold"}),
    ("going around", "", {"intent": "going_around"}),
    ("missed approach speedbird 123", "", {"intent": "going_around"}),
    ("request diversion to Glasgow", "", {"intent": "request_diversion"}),
    ("we'd like to divert to echo golf papa foxtrot", "", {"intent": "request_diversion", "destination": "EGPF"}),
    ("runway vacated", "", {"intent": "runway_vacated"}),
    ("clear of the runway speedbird 123", "", {"intent": "runway_vacated"}),
    ("mayday mayday mayday speedbird 123 engine failure", "", {"intent": "mayday"}),
    ("pan pan pan pan pan pan speedbird 123 passenger medical", "", {"intent": "pan_pan"}),
    ("cancel mayday", "", {"intent": "cancel_emergency"}),
    ("say again", "", {"intent": "say_again"}),
    ("radio check", "", {"intent": "radio_check"}),
    ("heathrow tower speedbird one two three", "", {"intent": "initial_call"}),
    ("request the wind", "", {"intent": "request_weather"}),
    ("request deviation 20 degrees left of track due weather", "", {"intent": "request_deviation", "direction": "left"}),
    ("clear of weather", "", {"intent": "clear_of_weather"}),
    ("biggin tower golf bravo x-ray yankee zulu eight miles south inbound for landing", "", {"intent": "inbound", "compass": "south"}),
    ("downwind runway 21", "", {"intent": "position_report", "position": "downwind", "runway": "21"}),
    ("final runway two one", "", {"intent": "position_report", "position": "final", "runway": "21"}),
    ("request touch and go", "", {"intent": "request_touch_and_go"}),
    ("request low approach", "", {"intent": "request_low_approach"}),
    ("request circuits", "", {"intent": "request_circuits"}),
    ("request zone transit", "", {"intent": "request_transit"}),
    ("leaving the zone to the north", "", {"intent": "report_leaving"}),
    ("request special VFR", "", {"intent": "request_special_vfr"}),
    ("farnborough radar request traffic service", "", {"intent": "request_flight_following", "service": "traffic"}),
    ("request basic service", "", {"intent": "request_flight_following", "service": "basic"}),
    ("socal approach request flight following", "", {"intent": "request_flight_following"}),
    ("cancel flight following", "", {"intent": "cancel_flight_following"}),
    ("santa paula traffic cessna one two three alpha bravo left downwind runway two two santa paula", "", {"intent": "traffic_call"}),
    ("speedbird 123 request confirmation of assigned altitude", "", {"intent": "request_information", "item": "altitude"}),
    ("confirm cleared level flight level one two zero", "", {"intent": "request_information", "item": "altitude", "altitude": 12000}),
    ("say again the heading", "Speedbird one two three, turn left heading zero niner zero, descend altitude three thousand feet", {"intent": "say_again", "item": "heading"}),
    ("verify squawk", "", {"intent": "request_information", "item": "squawk"}),
    ("request runway assignment for arrival, verify expected runway", "", {"intent": "request_information", "item": "runway"}),
    ("request approach information, current approach in use", "", {"intent": "request_information", "item": "approach"}),
    ("how many track miles to touchdown", "", {"intent": "request_information", "item": "distance"}),
    ("request wind check", "", {"intent": "request_information", "item": "wind"}),
    ("thanks for your help, good day", "", {"intent": "acknowledge"}),
    ("standby", "", {"intent": "acknowledge"}),
    ("unable, speedbird 123", "Speedbird one two three, climb flight level three eight zero", {"intent": "unable"}),
    ("we're not ready yet, need two more minutes", "", {"intent": "request_delay"}),
    ("request return to stand", "", {"intent": "request_return"}),
    ("request runway two seven left for departure", "", {"intent": "request_runway", "runway": "27L"}),
    ("request frequency change to get the ATIS", "", {"intent": "report_leaving"}),
    # Questions about the arrival, from a real flight: each was taken for "other" and answered "unable".
    ("which runway are landing?", "", {"intent": "request_information", "item": "runway"}),
    ("which runway am I landing on", "", {"intent": "request_information", "item": "runway"}),
    ("request runway assignment", "", {"intent": "request_information", "item": "runway"}),
    ("request the transition for the approach, say the transition name and the route", APPROACH_SAID, {"intent": "request_information", "item": "transition"}),
    ("how will we join the approach, vectors or own navigation?", APPROACH_SAID, {"intent": "request_information", "item": "transition"}),
    ("which initial approach fix should we expect", "", {"intent": "request_information", "item": "transition"}),
    # Answers to what the controller asked.
    ("affirm, following the departure", OFF_TRACK_SAID, {"intent": "affirm"}),
    ("yes we are on the departure", OFF_TRACK_SAID, {"intent": "affirm"}),
    ("negative", OFF_TRACK_SAID, {"intent": "negative"}),
    ("negative, request vectors back to the departure", OFF_TRACK_SAID, {"intent": "request_vectors"}),
    ("negative, request direct bee backs", OFF_TRACK_SAID, {"intent": "request_direct", "fix": "BIBAX"}),
    ("now able flight level three eight zero", "Speedbird one two three, roger, maintain flight level three four zero, advise when able", {"intent": "affirm"}),
    ("request vectors to final", "", {"intent": "request_vectors"}),
    # The speed the aircraft flies, and a shorter way round to final.
    ("request normal speed", "", {"intent": "request_speed"}),
    ("request high speed", "", {"intent": "request_speed"}),
    ("can we slow to two one zero knots", "", {"intent": "request_speed", "speed": 210}),
    ("unable one six zero, we can give you one eight zero", "Speedbird one two three, maintain one six zero knots until four mile final", {"intent": "unable"}),
    ("request short approach", "", {"intent": "request_short_approach"}),
    ("any chance of an early turn onto final", "", {"intent": "request_short_approach"}),
)  # fmt: skip


# Calls written after the small models' examples (smallmodel.EXAMPLES), which were then improved with what went wrong here.
# What a model scores with HELD_OUT below is the honest figure: those were never used for anything but the final score. Whether each is made on the ground is known, as in the app.
FRESH = (
    (True, "Boston Delivery, Speedbird 123 at gate 12, we'd like our clearance to Chicago with Delta", "", {"intent": "request_clearance"}),
    (True, "looking for a VFR departure heading west please", "", {"intent": "request_clearance", "flight_rules": "VFR", "compass": "west"}),
    (True, "we're all buttoned up, ready to push and fire up the engines", "", {"intent": "request_pushback"}),
    (True, "request engine start", "", {"intent": "request_pushback"}),
    (True, "Speedbird 123 ready to roll out to the runway, request taxi", "", {"intent": "request_taxi"}),
    (True, "could we get taxi to the gate", "", {"intent": "request_taxi"}),
    (True, "I think we took a wrong turn, can you guide us to the runway", "", {"intent": "request_progressive"}),
    (True, "approaching runway one eight, can we cross", "", {"intent": "request_crossing", "runway": "18"}),
    (True, "number one at the hold runway three three left, ready to go", "", {"intent": "ready_for_departure", "runway": "33L"}),
    (True, "we need another five minutes before we can push", "", {"intent": "request_delay"}),
    (True, "we have to go back to the gate, a passenger wants to get off", "", {"intent": "request_return"}),
    (True, "Speedbird 123 is off the runway at Charlie", "", {"intent": "runway_vacated"}),
    (True, "taxi via alfa and bravo, hold short of runway two two right", "Speedbird one two three, taxi via Alfa, Bravo, hold short runway two two right", {"intent": "readback", "runway": "22R"}),
    (True, "squawking 2 7 4 1 and cleared to Denver", "Speedbird one two three, cleared to Denver, squawk two seven four one", {"intent": "readback", "squawk": "2741"}),
    (True, "line up and wait one six left", "Speedbird one two three, runway one six left, line up and wait", {"intent": "readback", "runway": "16L"}),
    (True, "could we use the other runway, one three would suit us better", "", {"intent": "request_runway", "runway": "13"}),
    (True, "what's the surface wind right now", "", {"intent": "request_weather"}),
    (True, "which taxiway did you want us on", "", {"intent": "request_information"}),
    (True, "how are you hearing us", "", {"intent": "radio_check"}),
    (True, "roger that", "Speedbird one two three, hold position", {"intent": "readback"}),
    (False, "Seattle Center, Speedbird 123, level at three five zero", "", {"intent": "check_in"}),
    (False, "good evening, Speedbird 123 with you out of one one thousand for one seven thousand", "", {"intent": "check_in", "altitude": 17000}),
    (False, "any chance of three nine zero", "", {"intent": "request_climb"}),
    (False, "we'd like to climb to flight level four zero zero", "", {"intent": "request_climb", "altitude": 40000}),
    (False, "ready to start down when you are", "", {"intent": "request_descent"}),
    (False, "could we have lower, say one two thousand", "", {"intent": "request_descent", "altitude": 12000}),
    (False, "can you clear us straight to inpip", "", {"intent": "request_direct", "fix": "INPIP"}),
    (False, "there's a big build up ahead, we need to go right about ten miles", "", {"intent": "request_deviation", "direction": "right"}),
    (False, "we're past the weather, back on our own navigation", "", {"intent": "clear_of_weather"}),
    (False, "is it alright if we keep our speed up", "", {"intent": "request_speed"}),
    (False, "we'd like to come back to two two zero knots", "", {"intent": "request_speed", "speed": 220}),
    (False, "we'd like to take a few turns in the hold while we run a checklist", "", {"intent": "request_hold"}),
    (False, "we've finished our checklist and can leave the hold", "Speedbird one two three, hold at Inpip, advise ready for the approach", {"intent": "cancel_hold"}),
    (False, "could we shoot the VOR approach today", "", {"intent": "request_approach", "approach": "VOR"}),
    (False, "runway's in sight", "", {"intent": "request_visual"}),
    (False, "we're on the localizer two five left", "", {"intent": "established", "runway": "25L"}),
    (False, "fully established on the ILS", "Speedbird one two three, report established", {"intent": "established"}),
    (False, "turning base for two seven", "", {"intent": "position_report", "position": "base", "runway": "27"}),
    (False, "on short final, are we clear to land", "", {"intent": "position_report", "position": "final"}),
    (False, "we're going around, unstable", "", {"intent": "going_around"}),
    (False, "we want to change our destination to Glasgow", "", {"intent": "request_diversion"}),
    (False, "what's the closest airport, we need to divert", "", {"intent": "request_diversion", "destination": "nearest"}),
    (False, "Cessna 123AB, ten miles north east, planning to land with information Hotel", "", {"intent": "inbound", "compass": "north east", "atis": "H"}),
    (False, "we'd like to stay in the circuit for a few landings", "", {"intent": "request_circuits"}),
    (False, "next one will be a touch and go", "", {"intent": "request_touch_and_go"}),
    (False, "request to cross your zone at two thousand feet", "", {"intent": "request_transit", "altitude": 2000}),
    (False, "can we get flight following to Tampa", "", {"intent": "request_flight_following"}),
    (False, "we don't need radar service anymore", "", {"intent": "cancel_flight_following"}),
    (False, "we'd like to cancel our instrument plan and carry on visually", "", {"intent": "cancel_ifr"}),
    (False, "mayday mayday, we have a fire in the cabin", "", {"intent": "mayday"}),
    (False, "the smoke has cleared, we'd like to cancel the emergency", "", {"intent": "cancel_emergency"}),
    (False, "we are minimum fuel", "", {"intent": "minimum_fuel"}),
    (False, "one hour fifty of fuel, one hundred and four souls on board", "Speedbird one two three, say fuel remaining and persons on board", {"intent": "report_details"}),
    (False, "what altitude did you give us", "", {"intent": "request_information", "item": "altitude"}),
    (False, "what frequency was that for tower", "", {"intent": "request_information", "item": "frequency"}),
    (False, "what's the weather doing at Edinburgh", "", {"intent": "request_weather"}),
    (False, "sorry, could you repeat that", "Speedbird one two three, turn left heading two seven zero", {"intent": "say_again"}),
    (False, "down to four thousand, left three four zero", "Speedbird one two three, turn left heading three four zero, descend and maintain four thousand", {"intent": "readback", "altitude": 4000, "heading": 340}),
    (False, "over to approach on one two four decimal six five", "Speedbird one two three, contact Boston Approach one two four decimal six five", {"intent": "readback", "frequency": "124.650"}),
    (False, "climbing five thousand", "Speedbird one two three, climb and maintain six thousand", {"intent": "readback", "altitude": 5000}),
    (False, "one eight zero knots to five miles", "Speedbird one two three, maintain one eight zero knots until five mile final", {"intent": "readback", "speed": 180}),
    (False, "yes, we are still following it", OFF_TRACK_SAID, {"intent": "affirm"}),
    (False, "no, we've lost it", OFF_TRACK_SAID, {"intent": "negative"}),
    (False, "we can't make that speed", "Speedbird one two three, maintain one six zero knots", {"intent": "unable"}),
    (False, "thanks a lot, bye bye", "", {"intent": "acknowledge"}),
    (False, "the view is lovely from up here", "", {"intent": "other"}),
)  # fmt: skip


HELD_OUT = (
    (True, "hello Delivery, we have a flight plan on file to Zurich and need our clearance", "", {"intent": "request_clearance"}),
    (True, "could we have the clearance now, information Lima on board", "", {"intent": "request_clearance", "atis": "L"}),
    (True, "tug is connected, brakes released, waiting for your approval to push", "", {"intent": "request_pushback"}),
    (True, "we'd like to start number two and push back from gate 7", "", {"intent": "request_pushback"}),
    (True, "engines are running, we'd like to move to the runway", "", {"intent": "request_taxi"}),
    (True, "just landed, where would you like us to park", "", {"intent": "request_taxi"}),
    (True, "we don't know this airport, could you take us step by step", "", {"intent": "request_progressive"}),
    (True, "are we allowed to cross three one", "", {"intent": "request_crossing", "runway": "31"}),
    (True, "all set for takeoff on runway zero four", "", {"intent": "ready_for_departure", "runway": "04"}),
    (True, "still waiting for the last bags, call you in ten minutes", "", {"intent": "request_delay"}),
    (True, "we have a warning light and want to taxi back to the stand", "", {"intent": "request_return"}),
    (True, "we have left the runway via Delta", "", {"intent": "runway_vacated"}),
    (True, "hold short of two eight left at Kilo", "Speedbird one two three, taxi via Kilo, hold short runway two eight left", {"intent": "readback", "runway": "28L"}),
    (True, "cleared for takeoff one zero right", "Speedbird one two three, wind zero nine zero at six, runway one zero right, cleared for takeoff", {"intent": "readback", "runway": "10R"}),
    (True, "is there any chance of the northern runway", "", {"intent": "request_runway"}),
    (True, "remind me of our squawk", "", {"intent": "request_information", "item": "squawk"}),
    (True, "are you receiving this transmission clearly", "", {"intent": "radio_check"}),
    (True, "what's the visibility like at the moment", "", {"intent": "request_weather"}),
    (True, "didn't catch the last part, come again please", "Speedbird one two three, taxi to holding point runway two four via Bravo", {"intent": "say_again"}),
    (True, "Cessna 123AB would like to do a few laps of the pattern", "", {"intent": "request_circuits"}),
    (False, "hello Marseille, this is Speedbird 123 at flight level three one zero", "", {"intent": "check_in", "altitude": 31000}),
    (False, "Speedbird 123 now on your frequency, climbing to one four thousand", "", {"intent": "check_in", "altitude": 14000}),
    (False, "it's bumpy here, could we try flight level three seven zero", "", {"intent": "request_climb", "altitude": 37000}),
    (False, "we are light enough now for a higher cruise", "", {"intent": "request_climb"}),
    (False, "we are approaching top of descent", "", {"intent": "request_descent"}),
    (False, "could you let us down to eight thousand", "", {"intent": "request_descent", "altitude": 8000}),
    (False, "would a shortcut to bibax be possible", "", {"intent": "request_direct", "fix": "BIBAX"}),
    (False, "we have a cell at twelve o'clock and want to pass it on the left", "", {"intent": "request_deviation", "direction": "left"}),
    (False, "the storm is behind us, we can go back on course", "", {"intent": "clear_of_weather"}),
    (False, "could we come back to one nine zero knots", "", {"intent": "request_speed", "speed": 190}),
    (False, "we need to wait up here for ten minutes to work through a checklist", "", {"intent": "request_hold"}),
    (False, "all done here, we can start the approach whenever you like", "Speedbird one two three, hold at Inpip, advise ready for the approach", {"intent": "cancel_hold"}),
    (False, "we would rather fly the RNAV to two seven right", "", {"intent": "request_approach", "approach": "RNAV", "runway": "27R"}),
    (False, "we have the field, can we do a visual", "", {"intent": "request_visual"}),
    (False, "localizer and glideslope captured", "", {"intent": "established"}),
    (False, "please point us towards the final approach course", "", {"intent": "request_vectors"}),
    (False, "Cessna 123AB on right base for one six", "", {"intent": "position_report", "position": "base", "runway": "16"}),
    (False, "we did not see the runway, climbing away", "", {"intent": "going_around"}),
    (False, "we've decided to land in Lisbon instead", "", {"intent": "request_diversion"}),
    (False, "get us to the closest airport please, we must divert", "", {"intent": "request_diversion", "destination": "nearest"}),
    (False, "Cessna 123AB, twelve miles west of the field, would like to land, information Papa", "", {"intent": "inbound", "compass": "west", "atis": "P"}),
    (False, "we'll touch down and take off again this time", "", {"intent": "request_touch_and_go"}),
    (False, "we'd like to pass through your airspace at three thousand feet", "", {"intent": "request_transit", "altitude": 3000}),
    (False, "could you keep an eye on us by radar to Savannah", "", {"intent": "request_flight_following"}),
    (False, "we can take it visually from here, please close our IFR plan", "", {"intent": "cancel_ifr"}),
    (False, "mayday mayday mayday, both engines have stopped", "", {"intent": "mayday"}),
    (False, "the engine is running normally again, we no longer need priority", "", {"intent": "cancel_emergency"}),
    (False, "we can't accept any more delay, minimum fuel", "", {"intent": "minimum_fuel"}),
    (False, "fifty minutes of fuel and sixty two people", "Speedbird one two three, say fuel remaining and persons on board", {"intent": "report_details"}),
    (False, "how far are we from the runway", "", {"intent": "request_information", "item": "distance"}),
    (False, "which level were we cleared to", "", {"intent": "request_information", "item": "altitude"}),
    (False, "how's the wind at Lyon", "", {"intent": "request_weather"}),
    (False, "right heading zero six zero, up to nine thousand", "Speedbird one two three, turn right heading zero six zero, climb and maintain niner thousand", {"intent": "readback", "heading": 60, "altitude": 9000}),
    (False, "down to flight level one three zero", "Speedbird one two three, descend flight level one two zero", {"intent": "readback", "altitude": 13000}),
    (False, "going to Tower, one one nine decimal seven", "Speedbird one two three, contact Boston Tower one one niner decimal seven", {"intent": "readback", "frequency": "119.700"}),
    (False, "cleared to land two two left", "Speedbird one two three, runway two two left, cleared to land", {"intent": "readback", "runway": "22L"}),
    (False, "yep, we have it again", OFF_TRACK_SAID, {"intent": "affirm"}),
    (False, "that is too fast for us", "Speedbird one two three, maintain two five zero knots", {"intent": "unable"}),
    (False, "many thanks, have a nice evening", "", {"intent": "acknowledge"}),
    (False, "my copilot is having a sandwich", "", {"intent": "other"}),
)  # fmt: skip


SETS = {"ordinary": UNDERSTOOD, "own-words": FRESH, "held-out": HELD_OUT}


def bench_intents(
    controller: Any, report: Any = print, rows: Any = UNDERSTOOD, name: str = "ordinary"
) -> tuple[int, int, list[str]]:
    """(calls with the right intent and values, calls, what went wrong)."""
    small = controller.local  # read as in the app: the words first, then the model (voice_loop._read)
    small_parser, parser = SmallParser(controller) if small else None, IntentParser(controller)
    known, who = ["BIBAX", "INPIP", "EGPF", "EGPH"], "Speedbird one two three"
    right, asked, wrong, times = 0, 0, [], []
    for row in rows:
        ground, transcript, last, expected = row if len(row) == 4 else (None, *row)
        began = time.perf_counter()
        if small_parser is not None:
            question = last if any(word in last for word in ("confirm", "advise", "say ")) else ""
            plain = heard.plainly(transcript, (), last, None, who, "", known, question=bool(question))
            intent = _clean(plain) if plain else small_parser.parse(
                transcript, last, known, on_ground=ground, callsign=who, question=question, waiting=bool(last) and not question)  # fmt: skip
        else:
            intent = parser.parse(transcript, last, known)
        times.append(time.perf_counter() - began)
        problems = []
        for key, want in expected.items():
            got = getattr(intent, key)
            if isinstance(want, (int, float)) and not isinstance(want, bool) and got is not None:
                same = abs(float(got) - float(want)) < 0.6
            else:
                same = got == want
            if not same:
                problems.append(f"{key}: wanted {want!r}, got {got!r}")
        if problems:
            asked += intent.intent == "other"
            wrong.append(f"{transcript!r}: {'; '.join(problems)}")
        else:
            right += 1
    slowest = max(times)
    report(f"{name}: {right}/{len(rows)} understood exactly ({right / len(rows) * 100:.0f}%), {asked} not understood and asked "
           f"again, {len(rows) - right - asked} taken for another call or value; slowest {slowest:.2f} s")  # fmt: skip
    for line in wrong:
        report(f"  wrong  {line}")
    return right, len(rows), wrong


# ---- off-script calls: the first reading, then the second (resolver.py) ---------------------

CRUISE: dict[str, Any] = {
    "station": "Washington Center (center)",
    "conversation": ["Pilot: Washington Center, November one two three Alfa Bravo, level flight level three six zero",
                     "November one two three Alfa Bravo, Washington Center, radar contact"],
    "flight": {"phase": "airborne", "flight_rules": "IFR", "destination": "KIAD", "cleared_level": "FL360"},
    "plan": {"origin": "KBOS", "destination": "KIAD", "route": "BLZZR6 BLZZR DCT BAF HYPER1", "cruise_ft": 36000},
    "on_ground": False, "altitude_ft": 36000, "open_question": None,
    "calls_that_fit": ['Request lower: "request lower" -> {"intent": "request_descent"}',
                       'Request higher: "request higher" -> {"intent": "request_climb"}',
                       'Direct BAF: "request direct Baf" -> {"intent": "request_direct", "fix": "BAF"}',
                       'Destination weather: "request weather at destination" -> {"intent": "request_weather"}'],
}  # fmt: skip
APPROACH: dict[str, Any] = {
    "station": "Washington Dulles Approach (approach)",
    "conversation": ["Pilot: Washington Dulles Approach, November one two three Alfa Bravo, descending one zero thousand",
                     "November one two three Alfa Bravo, Washington Dulles Approach, radar contact, expect I L S approach runway one left",
                     "November one two three Alfa Bravo, turn left heading one niner zero, descend and maintain four thousand"],
    "flight": {"phase": "airborne", "flight_rules": "IFR", "destination": "KIAD", "cleared_level": "4,000 ft",
               "approach": "I L S runway 1L", "heading": 190},
    "plan": {"origin": "KBOS", "destination": "KIAD"}, "on_ground": False, "altitude_ft": 6000, "open_question": None,
    "calls_that_fit": ['Request R NAV: "request R NAV approach" -> {"intent": "request_approach", "approach": "RNAV"}',
                       'Field in sight: "field in sight" -> {"intent": "request_visual"}',
                       'Request runway 1C: "request runway one center" -> {"intent": "request_runway", "runway": "1C"}'],
}  # fmt: skip
GROUND: dict[str, Any] = {
    "station": "Boston Ground (ground)",
    "conversation": ["Pilot: Boston Ground, November one two three Alfa Bravo, request taxi",
                     "November one two three Alfa Bravo, runway two seven, taxi via Kilo, Mike, Charlie"],
    "flight": {"phase": "taxiing out", "flight_rules": "IFR", "destination": "KIAD", "assigned_runway": "27"},
    "plan": {"origin": "KBOS", "destination": "KIAD"}, "on_ground": True, "altitude_ft": 20, "open_question": None,
    "calls_that_fit": ['Progressive taxi: "request progressive taxi" -> {"intent": "request_progressive"}',
                       'Return to gate: "request return to the gate" -> {"intent": "request_return"}'],
}  # fmt: skip
OFF_TRACK = ("November one two three Alfa Bravo, you appear to be six miles off the departure track, "
             "confirm you are following the departure")  # fmt: skip
DEPARTURE: dict[str, Any] = {
    "station": "Boston Departure (departure)",
    "conversation": ["Pilot: Boston Departure, November one two three Alfa Bravo, passing two thousand climbing five thousand",
                     "November one two three Alfa Bravo, Boston Departure, radar contact, climb and maintain one five thousand",
                     OFF_TRACK],
    "flight": {"phase": "airborne", "flight_rules": "IFR", "destination": "KIAD", "cleared_level": "15,000 ft", "sid": "BLZZR6"},
    "plan": {"origin": "KBOS", "destination": "KIAD"}, "on_ground": False, "altitude_ft": 6200, "open_question": OFF_TRACK,
    "calls_that_fit": ['Affirm: "affirm, following the B L Z Z R six departure" -> {"intent": "affirm"}',
                       'Request vectors: "request vectors to rejoin the departure" -> {"intent": "request_vectors"}'],
}  # fmt: skip

MAYDAY_ASKED = ("November one two three Alfa Bravo, Washington Center, roger mayday, squawk seven seven zero zero, "
                "say intentions")  # fmt: skip
EMERGENCY = {
    **CRUISE,
    "conversation": [*CRUISE["conversation"], "Pilot: Mayday mayday mayday, November one two three Alfa Bravo, engine failure",
                     MAYDAY_ASKED],
    "flight": {**CRUISE["flight"], "emergency": "mayday"},
    "open_question": MAYDAY_ASKED,
    "calls_that_fit": ['Return: "request return to Boston" -> {"intent": "request_return"}',
                       'Divert: "request diversion to {destination}" -> {"intent": "request_diversion"}',
                       'Continue: "continuing to destination" -> {"intent": "affirm"}'],
}  # fmt: skip
FINAL = {
    "station": "Dulles Tower (tower)",
    "conversation": ["Pilot: Dulles Tower, November one two three Alfa Bravo, established I L S runway one left",
                     "November one two three Alfa Bravo, Dulles Tower, continue approach runway one left, number two"],
    "flight": {"phase": "airborne", "flight_rules": "IFR", "destination": "KIAD", "approach": "I L S runway 1L"},
    "plan": {"origin": "KBOS", "destination": "KIAD"}, "on_ground": False, "altitude_ft": 1800, "open_question": None,
    "calls_that_fit": ['Final: "final runway one left" -> {"intent": "position_report", "position": "final"}',
                       'Going around: "going around" -> {"intent": "going_around"}'],
}  # fmt: skip

# (situation, transcript, intents that are right, values that must be right; a set of values means any of them). The pilot does not use the standard
# words: that is the point. An empty set of intents means nothing should be acted on.
OFF_SCRIPT: tuple[tuple[dict, str, set[str], dict[str, Any]], ...] = (
    (CRUISE, "it's getting pretty bumpy up here, any chance we could go a bit lower", {"request_descent"}, {}),
    (CRUISE, "we'd love to cut the corner and head straight for baf if that works for you", {"request_direct"}, {"fix": "BAF"}),
    (CRUISE, "how's the weather looking at dulles", {"request_weather"}, {}),
    (CRUISE, "the ride is smooth, we could go higher if you've got it", {"request_climb"}, {}),
    (CRUISE, "we've got a passenger who isn't well, we'd like to get on the ground as soon as possible",
     {"pan_pan", "request_diversion", "mayday"}, {}),
    (CRUISE, "our left engine is running rough, we'd like to divert to philadelphia", {"request_diversion", "pan_pan", "mayday"}, {}),
    (CRUISE, "the coffee on this flight is terrible", set(), {}),
    (APPROACH, "which runway are we landing on again", {"request_information"}, {"item": "runway"}),
    (APPROACH, "we'd prefer to do the rnav instead of the ils if that's possible", {"request_approach"}, {"approach": "RNAV"}),
    (APPROACH, "we can see the airport now", {"request_visual"}, {}),
    (APPROACH, "how many miles have we got to go", {"request_information"}, {"item": "distance"}),
    # With no runway read, the engine asks which runway: not acted on wrongly.
    (APPROACH, "could we have the center runway instead, one center", {"request_runway"}, {"runway": {"1C", "01C", None}}),
    (APPROACH, "we're going to need a bit of time to sort out a problem, can we hold somewhere", {"request_hold"}, {}),
    (GROUND, "sorry we're a little lost, which way after kilo", {"request_progressive"}, {}),
    (GROUND, "we've got a warning light, we need to head back to the gate", {"request_return"}, {}),
    (GROUND, "give us a couple of minutes, we're not quite ready", {"request_delay"}, {}),
    (DEPARTURE, "yes we're on it, following the blizzard six", {"affirm"}, {}),
    (DEPARTURE, "no I think I lost it, can you point me back", {"request_vectors", "negative"}, {}),
    # Only the conversation says what these mean.
    # "Negative" here gets a direct back to the departure: an answer as good as "affirm".
    (DEPARTURE, "we drifted a little north there, correcting back onto it now", {"affirm", "negative"}, {}),
    (EMERGENCY, "we'll head back to where we came from", {"request_return", "request_diversion"}, {}),
    (EMERGENCY, "we'll keep going, we can make it", {"affirm"}, {}),
    (FINAL, "are we good to land", {"position_report"}, {}),
    (APPROACH, "sorry, missed the last bit", {"say_again"}, {}),
)  # fmt: skip


def _fits(intent: Intent, wanted: set, values: dict) -> bool:
    def same(key: Any, value: Any) -> Any:
        got = getattr(intent, key)
        return got in value if isinstance(value, set) else got == value

    return intent.intent in wanted and all(same(key, value) for key, value in values.items())


def bench_off_script(controller: Any, report: Any = print) -> dict:
    """Off-script calls through both readings, as the app reads them. Counted: right on the first reading; right on
    the second, acted on or asked back; left unclear (the free answer takes them); asked back wrongly (the pilot can
    say "negative"); and WRONG AND ACTED ON, the one that matters most: a call the rules would carry out that the
    pilot did not ask for."""
    from .resolver import read

    parser = IntentParser(controller)
    counts = {"first": 0, "second_act": 0, "second_confirm": 0, "unclear": 0, "wrong_confirm": 0, "wrong_act": 0}
    right = 0
    for about, transcript, wanted, values in OFF_SCRIPT:
        last = next((line for line in reversed(about["conversation"]) if not line.startswith("Pilot:")), "")
        from .resolver import brief

        first = parser.parse(transcript, last, situation=brief(about))
        if first.intent != "other":
            ok = _fits(first, wanted, values) or (not wanted and first.intent in ("acknowledge", "say_again"))
            kind, got = ("first" if ok else "wrong_act"), f"first reading: {first.intent}"
        else:
            reading = read(controller, about, transcript)
            if reading.intent is None:
                ok, kind, got = not wanted, "unclear", f"unclear ({reading.why})"
            else:
                ok = _fits(reading.intent, wanted, values)
                kind = f"{'second' if ok else 'wrong'}_{reading.decision}"
                got = f"second reading: {reading.decision} {reading.intent.intent} ({reading.why})"
        counts[kind] += 1
        right += ok
        report(f"  {'ok  ' if ok else 'MISS'} {transcript!r}: {got}")
    report(
        f"{right}/{len(OFF_SCRIPT)} right ({counts['first']} on the first reading, {counts['second_act']} acted on and "
        f"{counts['second_confirm']} asked back on the second); {counts['unclear']} unclear; "
        f"{counts['wrong_confirm']} asked back wrongly; {counts['wrong_act']} WRONG AND ACTED ON"
    )
    return counts
