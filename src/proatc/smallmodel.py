"""Reading a call with a small language model on this computer.

A model of one to four billion parameters cannot follow the long instructions a large one is given (intents.SYSTEM): it
fills in every key, takes seconds over it, and gets most of them wrong. It can do one thing well: say which of a short
list of calls a sentence is. So that is all it is asked. The list holds only calls that can be made where the aircraft is,
each with words it is said in, the answer is held to one of them (a JSON schema, which Ollama, LM Studio and llama.cpp
all keep to), and the values are read from the words by rule (heard.py).

A kind that the words cannot be is not on the list. When none fits, the controller asks again.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from . import heard
from .builtin import AIR_SLOT, GROUND_SLOT
from .intents import INTENTS, Intent, _clean, in_words

if TYPE_CHECKING:
    from .llm import Controller

# The kinds of call, with words each is said in. Where: "g" on the ground, "a" in the air; "v": under visual flight rules.
EXAMPLES = {
    "request_clearance": ("ga", "request IFR clearance to Edinburgh; request VFR departure to the north; request clearance, information Bravo"),
    "request_pushback": ("g", "request push and start; ready to push; request start up"),
    "request_taxi": ("g", "request taxi; ready to taxi; request taxi to parking"),
    "request_progressive": ("g", "request progressive taxi; we are lost on the taxiways; we took the wrong taxiway, guide us; which way do we turn now"),
    "request_crossing": ("g", "holding short of runway 27L, request crossing; ready to cross"),
    "ready_for_departure": ("g", "ready for departure; holding short, ready; ready for takeoff; lined up and ready"),
    "request_delay": ("g", "not ready yet; need two more minutes; a few minutes before we can start; stand by for taxi"),
    "request_return": ("ga", "request return to the stand; we need to go back to the gate; return to the departure airport"),
    "runway_vacated": ("g", "runway vacated; clear of the runway; we are off the runway"),
    "request_taxi_back": ("g", "request taxi back for another circuit"),
    "check_in": ("a", "with you, passing 2,500 climbing 5,000; checking in, level at flight level 350; good day, out of 9,000 for 12,000; descending to 4,000 with information Kilo"),
    "request_climb": ("a", "request higher; request climb flight level 380; can we go up; any chance of higher"),
    "request_descent": ("a", "request lower; request descent; can we go down; ready to descend; request descent via the arrival; descend via the STAR"),
    "request_direct": ("a", "request direct BIBAX; can we go straight to INPIP; negative, request direct BAF"),
    "request_reroute": ("a", "request a new route via BIBAX and INPIP"),
    "request_vectors": ("a", "request vectors; request a heading; negative, we lost it, request vectors back"),
    "request_deviation": ("a", "request 20 degrees left for weather; request deviation around a storm; there are clouds ahead, we need to go left around them"),
    "clear_of_weather": ("a", "clear of weather; able to resume navigation"),
    "request_speed": ("a", "request normal speed; request high speed; can we slow to 210 knots"),
    "request_hold": ("a", "request holding; we need time to sort out a problem, can we hold"),
    "cancel_hold": ("a", "done holding, ready for the approach; ready to leave the hold"),
    "request_approach": ("a", "request the ILS approach; can we have the RNAV instead"),
    "request_visual": ("a", "field in sight; we can see the airport; runway in sight; request visual approach"),
    "established": ("a", "established; we are fully established; established on the localizer; established ILS runway 27L"),
    "request_short_approach": ("a", "request short approach; can we have an early turn onto final"),
    "position_report": ("a", "downwind runway 21; turning base; final runway 21; are we cleared to land"),
    "going_around": ("a", "going around; missed approach; we are breaking off"),
    "request_runway": ("ga", "request runway 27L; can we have the longer runway; request a different runway"),
    "request_diversion": ("a", "request diversion to Glasgow; we want to divert; we are changing our destination; land at the nearest airport"),
    "inbound": ("a", "eight miles south, inbound for landing; inbound with information Kilo"),
    "request_touch_and_go": ("a", "request touch and go"),
    "request_low_approach": ("a", "request low approach; request a low pass"),
    "request_circuits": ("ga", "request circuits; request closed traffic; remain in the pattern"),
    "request_extend_downwind": ("a", "request extend downwind"),
    "request_orbit": ("a", "request a left orbit; request a three sixty"),
    "request_full_stop": ("a", "this one is a full stop"),
    "request_transit": ("a", "request zone transit; request to cross your airspace"),
    "request_special_vfr": ("ga", "request special VFR"),
    "report_leaving": ("ga", "leaving the zone to the north; request frequency change; request to leave the frequency for a minute"),
    "request_flight_following": ("ga", "request flight following; request traffic service; request basic service"),
    "cancel_flight_following": ("a", "cancel flight following; terminate radar service; no more radar service, thank you"),
    "cancel_ifr": ("ga", "cancel IFR; we can continue VFR"),
    "traffic_call": ("ga", "Santa Paula traffic, Cessna 123AB, left downwind runway 22, Santa Paula"),
    "mayday": ("ga", "mayday mayday mayday, engine failure; declaring an emergency"),
    "pan_pan": ("ga", "pan pan pan pan, medical problem; passenger is ill, we need to land soon"),
    "cancel_emergency": ("ga", "cancel mayday; the problem is solved, cancel the emergency"),
    "minimum_fuel": ("a", "minimum fuel"),
    "report_details": ("ga", "two hours of fuel and 80 people on board; the reason is a hydraulic problem"),
    "request_information": ("ga", "which runway are we landing on; confirm cleared level; verify squawk; how many miles to touchdown; "
                                  "which approach should we expect; what is my heading; how do we join the approach"),
    "request_weather": ("ga", "request the wind; how is the weather at Dulles; request the altimeter"),
    "say_again": ("ga", "say again; say again the heading; I missed that"),
    "readback": ("ga", "the pilot repeats what the controller has just said: contact Tower 118.5; descend flight level 120; heading 090; roger; wilco"),
    "affirm": ("ga", "affirm; yes; that is correct; now able"),
    "negative": ("ga", "negative; no; not yet"),
    "unable": ("ga", "unable; unable, we are too heavy; we can not do that"),
    "acknowledge": ("ga", "thank you; good day; stand by; disregard"),
    "initial_call": ("ga", "only the names, and nothing else: Heathrow Tower, Speedbird 123"),
    "radio_check": ("ga", "radio check; how do you read"),
    "other": ("ga", "none of these: something no controller answers"),
}  # fmt: skip
FEW_TOKENS = 24
# Below this the built-in model's answer is not taken, and the controller asks again: a call answered as another one is worse.
# With bench.FRESH and UNDERSTOOD it stops 5 of 13 wrong readings of the best model and none of the 90 right ones.
SURE = 0.5
IN_JSON = 'Answer with JSON only: {{"call": "<kind>"}}'

# Ordinary calls, none of them settled by its words alone (heard.likely): whether a model somebody chose is up to the job.
QUICK_TEST = (
    (True, "good morning, we are at gate 14 and would like our clearance to Madrid", "", "request_clearance"),
    (True, "we have to go back to the gate, somebody is not well", "", "request_return"),
    (True, "we are ready to roll out to the runway now", "", "request_taxi"),
    (True, "number one at the holding point, good to go", "", "ready_for_departure"),
    (False, "we would like to go up to flight level three six zero", "", "request_climb"),
    (False, "can we start down now", "", "request_descent"),
    (False, "there is a storm ahead, we would like to go ten degrees right of it", "", "request_deviation"),
    (False, "we have the airport in sight and can take it from here", "", "request_visual"),
    (False, "we would like to go to Lyon instead, the weather is bad", "", "request_diversion"),
    (False, "that did not work out, we are going around", "", "going_around"),
    (False, "could you give us a heading to the localizer", "", "request_vectors"),
    (False, "we can not do that speed", "Speedbird one two three, reduce speed one six zero knots", "unable"),
)
ENOUGH = 0.7  # of them: below it, the user is warned

SYSTEM = """A pilot said something on the radio to air traffic control. Tell which kind of call it is.
Answer with JSON only: {{"call": "<kind>"}}

The kinds of call, each with examples of what the pilot says:
{kinds}

Judge by what the pilot wants, not by single words. A question is "request_information", not a request for the thing it asks about.
If the controller has just given an instruction and the pilot repeats it, with the same or other numbers, it is "readback"."""


def kinds(on_ground: bool | None) -> list[str]:
    """The calls that can be made on the ground, or in the air. None: not known, all of them."""
    where = "" if on_ground is None else "g" if on_ground else "a"
    return [kind for kind, (places, _) in EXAMPLES.items() if where in places]


def system(on_ground: bool | None, bare: bool = False) -> str:
    """One text for the ground and one for the air: the model keeps what it has worked out of each, and starts from there."""
    text = SYSTEM.replace(IN_JSON, "Answer with the name of the kind and nothing else.") if bare else SYSTEM
    return text.format(kinds="\n".join(f"- {kind}: {EXAMPLES[kind][1]}" for kind in kinds(on_ground)))


def one_of(allowed: list[str], slot: int) -> dict:
    """The built-in model's answer is the bare name: in JSON it wrote 22 tokens in place of 4, and took three times as long
    for a call (1.2 s against 0.4 s on four cores). `slot`: where its server keeps these instructions worked out."""
    return {"grammar": "root ::= " + " | ".join(f'"{kind}"' for kind in allowed), "id_slot": slot,
            "chat_template_kwargs": {"enable_thinking": False}}  # fmt: skip


def answer_format(allowed: list[str]) -> dict:
    """The form of an answer for a server the user chose: a JSON schema, which most of them know."""
    schema = {"type": "object", "properties": {"call": {"type": "string", "enum": allowed}}, "required": ["call"],
              "additionalProperties": False}  # fmt: skip
    return {"response_format": {"type": "json_schema", "json_schema": {"name": "call", "strict": True, "schema": schema}}}


def chosen(text: str, allowed: list[str]) -> str:
    """The kind in a model's answer; "other" when it is none of them."""
    found = re.search(r'"(?:call|intent)"\s*:\s*"(\w+)"', text or "")
    kind = found[1] if found else (text or "").strip().strip('"')
    return kind if kind in allowed else "other"


class SmallParser:
    """Reads a call as `intents.IntentParser` does, with a model that need only be small."""

    small = True

    def __init__(self, controller: Controller) -> None:
        self.controller = controller

    def warm(self) -> None:
        """Have the model work through its instructions, for the air and for the ground: the first call is then as quick
        as the others."""
        for on_ground in (False, True):
            self.parse("we are nearly there", on_ground=on_ground)

    def test(self) -> tuple[int, int]:
        """How many of a few ordinary calls the model tells right, and of how many. See `ENOUGH`."""
        right = sum(self.parse(said, last, on_ground=ground).intent == kind for ground, said, last, kind in QUICK_TEST)
        return right, len(QUICK_TEST)

    def parse(self, transcript: str, last_instruction: str = "", known: list[str] | None = None, situation: str = "",
              on_ground: bool | None = None, offers: list | tuple=(), callsign: str = "", station: str = "", question: str = "",
              waiting: bool = False) -> Intent:  # fmt: skip
        words = heard.addressed(transcript, callsign, station)
        allowed = [kind for kind in kinds(on_ground) if possible(kind, transcript, last_instruction, words)]
        lines = []
        if last_instruction:
            lines.append(f"The controller has just said: {last_instruction}")
        if question:
            lines.append("The controller is waiting for an answer to that question.")
        settled = heard.likely(transcript, last_instruction, waiting, bool(question), callsign, station)
        if settled in allowed:
            return self._filled(settled, transcript, last_instruction, known, callsign, station)
        likely = [offer for offer in offers if (offer.get("intent") or {}).get("intent") in allowed][:12]
        if likely:
            lines.append("Calls that fit now: " + "; ".join(
                f'{" ".join(heard.addressed(offer["text"], callsign, station))} = {offer["intent"]["intent"]}' for offer in likely))  # fmt: skip
        lines.append(f"The pilot said: {transcript}")
        ask = "\n".join(lines)
        if getattr(self.controller, "builtin", False):
            form = one_of(allowed, AIR_SLOT if on_ground is False else GROUND_SLOT)
            text, sure = self.controller.pick(system(on_ground, bare=True), ask, form, FEW_TOKENS)
            if sure < SURE:
                text = "other"
        else:
            text = self.controller.complete(
                system(on_ground), ask, max_tokens=FEW_TOKENS, temperature=0, answer=answer_format(allowed)
            )
        return self._filled(chosen(text, allowed), transcript, last_instruction, known, callsign, station)

    @staticmethod
    def _filled(kind: str, transcript: str, last_instruction: str, known: list | None, callsign: str, station: str) -> Intent:
        data = heard.with_values(kind, transcript, last_instruction, known, callsign, station)
        return in_words(_clean(json.loads(json.dumps(data))), transcript)


def possible(kind: str, transcript: str, last_instruction: str, words: list[str]) -> bool:
    """Whether these words can be a call of this kind. The model is not offered those they cannot be: a model that does not
    know picks one all the same, and with the impossible ones gone it is more often the right one, or "other"."""
    if kind == "readback" and (not last_instruction or words[:1] and words[0] in heard.NOT_READ_BACK - heard.READ_BACK_TOO):
        return False
    if kind == "initial_call" and len(words) > 6:
        return False
    return heard.sounds_like(kind, transcript)


assert not set(EXAMPLES) ^ set(INTENTS), set(EXAMPLES) ^ set(INTENTS)
