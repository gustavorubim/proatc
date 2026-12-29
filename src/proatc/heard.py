"""What the words of a radio call say by themselves, before any language model is asked.

Most calls are standard ones: said as the button that makes them says them, or a readback of what the controller has
just said. Those are matched here, by rule, at once and with no model at all (`plainly`). Whatever is not certain is
left to the model, which then only has to tell which kind of call it is: the numbers, letters and names in it are read
from the words here too (`values`), because a small model gets them wrong.

Nothing is guessed. A readback is only taken here when it is right and complete; one with a wrong number in it is read
by the model with the numbers the pilot said, and is corrected as ever.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from . import stands
from .emergency import NATURES, TEENS, TENS, UNITS

if TYPE_CHECKING:
    from typing import Any

LETTERS = {
    "alfa": "a", "alpha": "a", "bravo": "b", "charlie": "c", "delta": "d", "echo": "e", "foxtrot": "f", "golf": "g",
    "hotel": "h", "india": "i", "juliett": "j", "juliet": "j", "kilo": "k", "lima": "l", "mike": "m", "november": "n",
    "oscar": "o", "papa": "p", "quebec": "q", "romeo": "r", "sierra": "s", "tango": "t", "uniform": "u", "victor": "v",
    "whiskey": "w", "whisky": "w", "xray": "x", "yankee": "y", "zulu": "z",
}  # fmt: skip
# Written in more than one way, by the app itself and by speech recognition.
_SPELLED = (
    (r"\bi\.? ?f\.? ?r\b\.?", "ifr"), (r"\bv\.? ?f\.? ?r\b\.?", "vfr"), (r"\bq\.? ?n\.? ?h\b\.?", "qnh"),
    (r"\bi\.? ?l\.? ?s\b\.?", "ils"), (r"\b(?:r|are|area)[ -]?nav\b", "rnav"), (r"\br\.? ?n\.? ?p\b\.?", "rnp"),
    (r"\bv\.? ?o\.? ?r\b\.?", "vor"), (r"\bn\.? ?d\.? ?b\b\.?", "ndb"), (r"\ba\.? ?t\.? ?i\.? ?s\b\.?", "atis"),
    (r"\bg\.? ?p\.? ?s\b\.?", "gps"), (r"\bx[ -]ray\b", "xray"), (r"\btake[ -]off\b", "takeoff"),
    (r"\bpush[ -]?back\b", "pushback"), (r"\bpush(?:ing)?\b(?! ?back)", "pushback"), (r"\bstart[ -]?up\b", "start"),
    (r"\blocali[sz]er\b", "localizer"), (r"\bcentre\b", "center"), (r"\btouch[ -]and[ -]go\b", "touchandgo"),
    (r"\bstand ?by\b", "standby"), (r"\bfl ?(?=\d)", "flight level "), (r"\brwy\b", "runway"), (r"\bpan[ -]pan\b", "pan pan"),
    (r"\bf\.? ?b\.? ?o\b\.?", "fbo"),
    (r"\bprogressive taxi(?:ing)?\b", "progressive taxi"), (r"\bmay ?day\b", "mayday"),
)  # fmt: skip
SPELLED = tuple((re.compile(pattern), word) for pattern, word in _SPELLED)

Tokens = list[str]


def tokens(text: str) -> Tokens:
    """The words in lower case, numbers as digits one by one: "27L", "two seven left" and "twenty seven left" agree."""
    text = (text or "").lower().replace("’", "'")
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    for pattern, word in SPELLED:
        text = pattern.sub(word, text)
    text = re.sub(r"(?<=\d)\s*[.]\s*(?=\d)", " decimal ", text)
    text = re.sub(r"\b(\d{1,2})([lrc])\b", lambda m: f"{m[1]} {dict(l='left', r='right', c='center')[m[2]]}", text)
    text = re.sub(r"(\d)", r" \1 ", re.sub(r"'", "", text))
    found: Tokens = []
    words = re.sub(r"[^a-z0-9 ]", " ", text).split()
    for at, word in enumerate(words):
        if word in UNITS and word != "oh":
            found.append(str(UNITS[word]))
        elif word in TEENS:
            found += list(str(TEENS[word]))
        elif word in TENS:
            after = words[at + 1] if at + 1 < len(words) else ""
            found.append(str(TENS[word] // 10))
            if after not in UNITS or UNITS[after] == 0:
                found.append("0")
        elif word == "point" and found and found[-1].isdigit():
            found.append("decimal")
        else:
            found.append(word)
    return found


def _folded(words: Tokens) -> list[str]:
    """Letters said by their names as letters: "november 1 2 3 alfa bravo" and "N123AB" then join to the same."""
    return [LETTERS.get(word, word) for word in words]


def _without(words: Tokens, part: str) -> Tokens:
    """These words with every whole occurrence of `part` (words folded and joined) taken out."""
    folded, kept, at = _folded(words), [], 0
    while at < len(words):
        end, joined = at, ""
        while end < len(words) and len(joined) < len(part) and part.startswith(joined + folded[end]):
            joined += folded[end]
            end += 1
        if joined == part:
            at = end
        else:
            kept.append(words[at])
            at += 1
    return kept


def addressed(text: str, callsign: str = "", station: str = "") -> Tokens:
    """The words of a call without who is calling and who is called: neither is part of what is said."""
    words = tokens(text)
    own = _folded(tokens(callsign))
    if own:
        words = _without(words, "".join(own))
        name = own[: max(1, next((at for at, word in enumerate(own) if len(word) == 1), 1))]  # "king air" of its four words
        for short in (name + own[-3:], own[-3:], name + own[-2:]):  # "Bravo Charlie Delta", "November Alfa Bravo"
            if len(own) > 3 and any(not word.isdigit() for word in short):
                words = _without(words, "".join(short))
    called = tokens(station)
    if called:
        words = _without(words, "".join(_folded(called)))
        if words[:1] == called[-1:]:  # "Tower, request taxi"
            words = words[1:]
        elif len(called) > 1 and words[:1] == called[:1] and words[1:2] in (["tower"], ["ground"], ["radio"]):
            words = words[2:]
    return words


# ---- the numbers, letters and names in a call --------------------------------------------------------------------

D = r"(?:\d)"
RUNWAY = re.compile(
    r"\b(?:runway|(?:final|base|downwind)(?: for| to)?(?: runway)?|localizer|ils) (\d)(?: (\d))?(?: (left|right|center|l|r|c)\b)?"
)
RUNWAY_SIDE = re.compile(r"(?<!\d )\b(\d)(?: (\d))? (left|right|center)\b(?! (?:heading|turn|base|downwind))")
SQUAWK = re.compile(r"\b(?:squawk|squawking|transponder|code)(?: code)? (\d) (\d) (\d) (\d)\b(?! (?:\d|decimal))")
LONE_FOUR = re.compile(r"(?<!\d )\b([0-7]) ([0-7]) ([0-7]) ([0-7])\b(?! (?:\d|decimal|feet|thousand|hundred))")
QNH = re.compile(r"\b(?:qnh|altimeter|pressure)(?: setting)?(?: is)? ((?:\d ?){2,4})(?! ?\d)(?:decimal ((?:\d ?){1,2})(?! ?\d))?")
FREQUENCY = re.compile(r"(?<!\d )\b1 ([123]) (\d) (?:decimal )?((?:\d ?){1,3})(?! ?\d)")
RUNWAY_AND_MORE = re.compile(
    r"\brunway (?:\d ){2,}\d\b(?! (?:\d|decimal|degrees|miles?|minutes?|thousand|hundred|knots)\b)"
)  # "three one one"
LEVEL = re.compile(r"\b(?:flight )?level ((?:\d ){1,2}\d)\b(?! (?:\d|decimal))")
THOUSANDS = re.compile(r"(?<!\d )\b((?:\d ){0,1}\d) thousand(?: (\d) hundred)?")
HUNDREDS = re.compile(r"(?<!thousand )(?<!\d )\b(\d) hundred(?= feet\b)")
FEET = re.compile(r"(?<!\d )(?<!decimal )\b((?:\d ){1,4}0 0)\b(?! (?:\d|decimal|knots|degrees|squawk|thousand|hundred))")
LEVEL_VERB = re.compile(
    r"(?:altitude|climb|climbing|descend|descending|descent|maintain|maintaining|to|level|for|feet|and|at|higher|lower|down|up) $"
)
PASSED = re.compile(r"\b(?:passing|through|leaving|out of|vacating)(?: (?:altitude|flight|level|feet))* $")
HEADING = re.compile(r"\bheading(?: of| to)? ((?:\d ){0,2}\d)\b(?! \d)")
TURN = re.compile(r"\b(?:turn|turning|left|right|fly|flying)(?: (?:left|right))?(?: to)? (\d \d \d)\b(?! (?:\d|decimal|knots))")
SPEED = re.compile(r"(?<!\d )\b(\d \d \d) (?:knots|kts|knot)\b")
SPEED_OF = re.compile(
    r"\b(?:speed(?: of| to| at)?|slow(?:ing)?(?: down)?(?: to)?|reduc\w+(?: to)?) (\d \d \d)\b(?! (?:\d|decimal))"
)
SPEED_UNTIL = re.compile(r"(?<!\d )\b(1 \d \d)\b(?= (?:until|to \d mile|till))")
INFORMATION = re.compile(r"\binformation ([a-z]+)\b")
APPROACH = re.compile(
    r"\b(ils|localizer|loc|rnav|rnp|gps|gnss|gls|vor|ndb|visual)(?: (?:gps|rnp))?(?: (" + "|".join(LETTERS) + r"|[wxyz])\b)?"
)
COMPASS = re.compile(r"\b(north|south)(?: ?(east|west))?(?:bound|ern|erly)?\b|\b(east|west)(?:bound|ern|erly)?\b")
VIA_ARRIVAL = re.compile(r"\bvia (?:the )?(?:star|arrival)\b|\bvia (?:the )?(?:\w+ ){1,4}(?:arrival|star)\b|\bdescend via\b")
SERVICE = re.compile(r"\b(basic|traffic|deconfliction) service\b")
STOP = {
    "with", "information", "as", "due", "because", "squawk", "runway", "via", "ifr", "vfr", "and", "please", "now", "if", "for",
    "we", "flight", "level", "at", "direct", "request", "requesting", "climbing", "climb", "when", "airport", "over", "instead",
}  # fmt: skip
PLACE = re.compile(r"\b(?:clearance to|cleared to|divert(?:ing)? (?:in)?to|diversion (?:in)?to|proceed(?:ing)? to|going to|go to|"
                   r"return(?:ing)? to|land(?:ing)? (?:at|in)|ifr to|vfr to|flight to|to)\b")  # fmt: skip
NO_PLACE = {
    "divert",
    "leave",
    "stay",
    "go",
    "keep",
    "cross",
    "climb",
    "come",
    "the",
    "stand",
    "gate",
    "parking",
    "ramp",
    "apron",
    "field",
    "departure",
    "land",
    "taxi",
    "hold",
    "a",
    "our",
    "be",
    "get",
}
FIX_AFTER = re.compile(
    r"\b(?:direct(?: to)?|hold(?:ing)? (?:at|over)|proceed(?:ing)? to|straight (?:for|to)|head(?:ing)? (?:for|to))\b"
)
ITEMS = (
    ("transition", r"\btransition|\bjoin the approach|\binitial (?:approach )?fix|\biaf\b|\bown navigation|\bvectors or\b"),
    ("distance", r"\bmiles\b|\bdistance|\bhow far\b"),
    ("wind", r"\bwind\b"),
    ("squawk", r"\bsquawk|\btransponder"),
    ("qnh", r"\bqnh\b|\baltimeter|\bpressure"),
    ("heading", r"\bheading"),
    ("speed", r"\bspeed"),
    ("frequency", r"\bfrequency"),
    ("atis", r"\batis\b|\binformation letter"),
    ("clearance", r"\bclearance"),
    ("altitude", r"\baltitude|\blevel\b|\bheight"),
    ("route", r"\btaxi|\broute\b"),
    ("runway", r"\brunway|\blanding\b"),
    ("approach", r"\bapproach"),
)


def _number(said: str) -> int:
    return int(said.replace(" ", ""))


def _runway(number: str, second: str | None, side: str | None) -> str | None:
    whole = int(number + (second or ""))
    return f"{whole:02d}{(side or '')[:1].upper()}" if 1 <= whole <= 36 else None


def _altitude(said: str) -> float | None:
    """The level asked for or read back: not the one being passed."""
    found: list[tuple[int, int, bool]] = []
    for match in LEVEL.finditer(said):
        flight_level = said[: match.end()].rsplit("level", 1)[0].endswith("flight ")
        level = _number(match[1])
        if flight_level or level >= 40:
            found.append((match.start(), level * 100, bool(PASSED.search(said[: match.start()]))))
    for match in THOUSANDS.finditer(said):
        feet = _number(match[1]) * 1000 + int(match[2] or 0) * 100
        found.append((match.start(), feet, bool(PASSED.search(said[: match.start()]))))
    found += [(m.start(), int(m[1]) * 100, bool(PASSED.search(said[: m.start()]))) for m in HUNDREDS.finditer(said)]
    for match in FEET.finditer(said):
        before, feet = said[: match.start()], _number(match[1])
        passed = bool(PASSED.search(before))
        if feet >= 500 and (passed or LEVEL_VERB.search(before) or said[match.end() :].startswith(" feet")):
            found.append((match.start(), feet, passed))
    wanted = [feet for _, feet, passed in sorted(found) if not passed]
    return float(wanted[-1]) if wanted else None


def _key(word: str) -> str:
    """How a name sounds, roughly: "bee backs" and "BIBAX" are the same."""
    word = re.sub(r"[^a-z]", "", word.lower())
    for pattern, sound in (
        (r"x", "ks"),
        (r"ph", "f"),
        (r"ck|q|c(?![eiy])", "k"),
        (r"c|z", "s"),
        (r"[dt]", "t"),
        (r"[aeiouyhw]", ""),
    ):
        word = re.sub(pattern, sound, word)
    return re.sub(r"(.)\1+", r"\1", word)


def _spelled(words: Tokens) -> str:
    """ "echo golf papa foxtrot" -> "EGPF"; "" when the words are not all letters and digits."""
    letters = [LETTERS.get(word, word if len(word) == 1 else "") for word in words]
    return "".join(letters).upper() if words and all(letters) else ""


def name(words: Tokens, known: list[str]) -> str | None:
    """Which of this flight's names these words are, however they were written: as such, spelled out, or as it sounds."""
    for length in range(min(6, len(words)), 0, -1):
        part = words[:length]
        joined, spelled = "".join(part).upper(), _spelled(part)
        for ident in known:
            if ident.upper() in (joined, spelled):
                return ident.upper()
    best: tuple[float, str] | None = None
    for length in range(1, min(3, len(words)) + 1):
        sound = _key("".join(words[:length]))
        for ident in known:
            want = _key(ident)
            if len(want) >= 2 and len(sound) >= 2:
                score = SequenceMatcher(None, sound, want).ratio()
                if best is None or score > best[0]:
                    best = (score, ident.upper())
    return best[1] if best and best[0] >= 0.85 else None


def _following(words: Tokens, said: str, pattern: re.Pattern, last: bool = False) -> Tokens:
    """The words after the first (or last) place the pattern is found."""
    matches = list(pattern.finditer(said))
    if not matches:
        return []
    match = matches[-1] if last else matches[0]
    return said[match.end() :].split()


def values(words: Tokens, instruction: str = "", known: list[str] | None = None) -> dict:
    """Every value the words of a call hold, by the names of `Intent`. What a value is for is not decided here."""
    said, known = " ".join(words), known or []
    found: dict[str, Any] = {}
    asked = " ".join(tokens(instruction))
    runway = RUNWAY.search(said) or RUNWAY_SIDE.search(said)
    if runway:
        found["runway"] = _runway(*runway.groups())
    squawk = SQUAWK.search(said) or ("squawk" in asked and LONE_FOUR.search(said))
    if squawk:
        found["squawk"] = "".join(squawk.groups())
    qnh = QNH.search(said)
    if qnh:
        whole = qnh[1].replace(" ", "")
        if qnh[2]:
            found["qnh"] = float(f"{whole}.{qnh[2].replace(' ', '')}")
        elif len(whole) >= 3:
            found["qnh"] = float(whole) / 100 if 2700 <= int(whole) <= 3200 else float(whole)
    without_pressure = QNH.sub(" ", said)
    frequency = next(
        (
            m
            for m in FREQUENCY.finditer(without_pressure)
            if "decimal" in m[0] or len(m[3].replace(" ", "")) >= 2 and "decimal" in asked
        ),
        None,
    )
    if frequency:
        found["frequency"] = f"1{frequency[1]}{frequency[2]}.{frequency[3].replace(' ', '').ljust(3, '0')}"
        without_pressure = FREQUENCY.sub(" ", without_pressure)
    altitude = _altitude(SQUAWK.sub(" ", without_pressure))
    if altitude is not None:
        found["altitude"] = altitude
    heading = HEADING.search(said) or TURN.search(said)
    if heading and _number(heading[1]) <= 360:
        found["heading"] = float(_number(heading[1]))
    speed = SPEED.search(said) or SPEED_OF.search(said) or SPEED_UNTIL.search(said)
    if speed:
        found["speed"] = float(_number(speed[1]))
    letter = INFORMATION.search(said)
    if letter and (letter[1] in LETTERS or len(letter[1]) == 1):
        found["atis"] = LETTERS.get(letter[1], letter[1]).upper()
    if "vfr" in words or "ifr" in words:
        found["flight_rules"] = "VFR" if "vfr" in words else "IFR"
    found["position"] = next((word for word in ("downwind", "base", "final") if word in words), None)
    compass = COMPASS.search(said)
    if compass:
        found["compass"] = " ".join(part for part in compass.groups() if part)
    side = re.search(r"\b(left|right)\b", RUNWAY_SIDE.sub(" ", RUNWAY.sub(" ", said)))
    if side:
        found["direction"] = side[1]
    service = SERVICE.search(said)
    if service:
        found["service"] = service[1]
    approach = APPROACH.search(said)
    if approach:
        kind = {"localizer": "LOC", "loc": "LOC", "gls": "ILS", "ils": "ILS", "vor": "VOR", "ndb": "NDB", "visual": "visual"}
        found["approach"] = kind.get(approach[1], "RNAV")
        if approach[2] and found["approach"] != "visual":
            found["variant"] = LETTERS.get(approach[2], approach[2]).upper()
    found["touch_and_go"] = "touchandgo" in words
    found["via_arrival"] = bool(VIA_ARRIVAL.search(said))
    after = _following(words, said, FIX_AFTER)
    while after and after[0] in ("the", "to"):
        after = after[1:]
    if after:
        found["fix"] = name(after, known) or _spelled([w for w in after[:5] if w in LETTERS]) or after[0].upper()
    found["destination"] = _place(words, said)
    asks = next((item for item, pattern in ITEMS if re.search(pattern, said)), None)
    found["item"] = asks
    route = [fix for fix in (name([word], known) for word in after or words) if fix]
    if len(route) >= 2:
        found["route"] = " ".join(route)
    return {key: value for key, value in found.items() if value not in (None, False, "")}


def _place(words: Tokens, said: str) -> str | None:
    if re.search(r"\b(?:nearest|closest)\b", said):
        return "nearest"
    if re.search(r"\balternate\b", said):
        return "alternate"
    for match in reversed(list(PLACE.finditer(said))):
        rest = said[match.end() :].split()
        spelled = 0
        while spelled < len(rest) and rest[spelled] in LETTERS:
            spelled += 1
        if spelled in (3, 4):
            return _spelled(rest[:spelled])
        place: list[str] = []
        for word in rest:
            if word in STOP or word.isdigit() or len(place) == 4:
                break
            place.append(word)
        if place and place[0] not in NO_PLACE:
            return " ".join(place).upper() if len(place) == 1 and len(place[0]) == 4 and place[0][0] in "ekpclz" and not re.search(
                r"[aeiou].*[aeiou]", place[0]) else " ".join(place).title()  # fmt: skip
    return None


# ---- calls that need no language model ------------------------------------------------------------------------------

# Said around a call and no part of its meaning.
FILLER = {
    "a", "an", "the", "please", "sir", "maam", "hello", "good", "morning", "afternoon", "evening", "day", "uh", "um", "er", "okay", "ok",
    "and", "with", "you", "is", "of", "on", "for", "to", "my", "our", "we", "were", "are", "am", "i", "im", "id", "at", "in", "now",
    "currently", "would", "like", "want", "need", "can", "could", "may", "have", "get", "this", "that", "it", "feet",
}  # fmt: skip
SAME = {
    "requesting": "request", "requests": "request", "goaround": "around", "startup": "start", "engines": "start", "engine": "start",
    "takeoff": "departure", "depart": "departure", "vacated": "vacated", "climb": "climb", "reading": "read",
}  # fmt: skip
ASKS = re.compile(r"\b(?:can|could|may) (?:we|i)\b|\b(?:would|id|wed) like\b|\bwant\b")
# The standard words of calls that mean the same whoever is on the frequency, and no others.
STANDARD = {
    "radio_check": ("radio check", "radio check how do you read", "how do you read"),
    "say_again": ("say again", "say again please", "repeat please", "repeat"),
    "request_pushback": ("request push and start", "request pushback", "request pushback and start", "request start", "ready for push and start",
                         "ready for pushback"),
    "request_taxi": ("request taxi", "ready to taxi", "ready for taxi"),
    "ready_for_departure": ("ready for departure", "ready for takeoff"),
    "request_progressive": ("request progressive taxi",),
    "request_climb": ("request higher", "request climb", "request higher level"),
    "request_descent": ("request lower", "request descent", "request lower level"),
    "request_hold": ("request holding", "request hold"),
    "request_vectors": ("request vectors", "request radar vectors"),
    "going_around": ("going around",),
    "runway_vacated": ("runway vacated", "clear of runway", "clear of the active runway"),
    "request_touch_and_go": ("request touch and go",),
    "request_low_approach": ("request low approach",),
    "request_short_approach": ("request short approach",),
    "request_visual": ("field in sight", "runway in sight", "airport in sight", "request visual approach"),
    "cancel_ifr": ("cancel ifr", "cancelling ifr"),
    "cancel_flight_following": ("cancel flight following",),
    "request_flight_following": ("request flight following",),
    "cancel_emergency": ("cancel mayday", "cancel pan", "cancel emergency"),
    "clear_of_weather": ("clear of weather",),
    "request_speed": ("request normal speed", "request high speed"),
    "request_return": ("request return to stand", "request return to gate"),
    "unable": ("unable",),
}  # fmt: skip
# "Santa Paula traffic, ...": said to the other pilots where there is no controller, whatever is said after it.
BROADCAST = re.compile(r"^(?:[a-z]+ ){1,4}traffic\b(?! in sight| service| information)")
ROGER = {"roger", "wilco", "copy", "copied", "will"}
YES = {"affirm", "affirmative", "yes", "correct", "yeah"}
# A readback starts with, or holds, what the pilot was told to do. A call that asks, answers or reports does not.
TOLD = {
    "contact", "monitor", "descend", "descending", "climb", "climbing", "turn", "turning", "heading", "taxi", "hold", "holding", "cross",
    "crossing", "squawk", "squawking", "maintain", "maintaining", "cleared", "continue", "line", "lineup", "reduce", "reducing", "increase",
    "speed", "direct", "proceed", "report", "expect", "fly", "join", "pushback", "start", "runway", "left", "right", "follow", "resume",
}  # fmt: skip
NOT_READ_BACK = {
    "request", "requesting", "unable", "negative", "confirm", "verify", "say", "affirm", "affirmative", "yes", "which", "what", "how", "why",
    "ready", "established", "going", "mayday", "pan", "vacated", "cancel", "final", "downwind", "base", "information", "passing", "inbound",
}  # fmt: skip


def _meaning(words: Tokens) -> list[str]:
    """The words that tell what a call is, without its values, courtesies and small words."""
    said = " ".join(words)
    if ASKS.search(said):
        said = "request " + ASKS.sub(" ", said)
    for pattern in (SQUAWK, QNH, FREQUENCY, LEVEL, THOUSANDS, HUNDREDS, FEET, HEADING, SPEED, RUNWAY, RUNWAY_SIDE, INFORMATION):
        said = pattern.sub(" ", said)
    kept = [SAME.get(word, word) for word in said.split() if word not in FILLER and not word.isdigit()]
    return [word for at, word in enumerate(kept) if word not in kept[:at]]


STANDARD_MEANINGS = {tuple(sorted(_meaning(tokens(words)))): name for name, calls in STANDARD.items() for words in calls}
NEEDED = ("altitude", "heading", "speed", "squawk", "frequency", "qnh")  # an offer that names one is not made without it


def plainly(transcript: str, offers: list | tuple=(), instruction: str = "", expect: dict | None = None, callsign: str = "", station: str = "",
            known: list[str] | None = None, question: bool = False) -> dict | None:  # fmt: skip
    """The intent of a call that can only mean one thing, as data; None when a model has to read it.

    `offers`: the calls that fit now (`Engine.suggestions`). `expect`: what a readback of `instruction` must hold, when the
    controller waits for one. `question`: whether the controller has asked something."""
    words = addressed(transcript, callsign, station)
    if not words:
        return None
    said = values(words, instruction, known)
    if words[0] == "mayday" or words[:2] == ["pan", "pan"]:
        # What the trouble is, is read from the words in any case (emergency.said). Where to go with it is for the model.
        if set(words) & {"cancel", "cancelling"} or PLACE.search(" ".join(words)):
            return None
        return {"intent": "mayday" if words[0] == "mayday" else "pan_pan"}
    if expect:
        return _read_back(words, said, instruction, expect)
    parks = stands.asked(words)[0]
    if parks > 0:
        words = words[:parks]  # "request taxi to the FBO" is a request to taxi: where to is kept with it (intents.in_words)
    meaning = tuple(sorted(_meaning(words)))
    if question:
        if words[0] in YES and all(word in YES or word in FILLER for word in words):
            return {"intent": "affirm"}
        if words == ["negative"] or words == ["no"]:
            return {"intent": "negative"}
        # An answer in the words of an answer on offer is one; anything else said to a question is for the model.
        offers = [offer for offer in offers if offer.get("answers")]
    elif meaning in STANDARD_MEANINGS and not BROADCAST.search(" ".join(tokens(transcript))):
        return _with_values(STANDARD_MEANINGS[meaning], {}, said)
    if not meaning or meaning == ("request",):
        return None
    fits: dict[str, dict] = {}
    for offer in offers:
        intent = offer.get("intent") or {}
        if offer.get("needs") or intent.get("intent") in (None, "readback"):
            continue
        body = addressed(offer.get("text", ""), callsign, station)
        if _alike(meaning, tuple(sorted(_meaning(body)))):
            lacks = [key for key in NEEDED if intent.get(key) is not None and said.get(key) is None]
            if lacks:
                return None
            fits.setdefault(str(intent["intent"]), intent)
    if len(fits) != 1:
        return None
    kind, intent = next(iter(fits.items()))
    return _with_values(kind, intent, said)


def _alike(one: tuple[str, ...], other: tuple[str, ...]) -> bool:
    """The same words, but for a letter or two that speech recognition got wrong in a long one."""
    if len(one) != len(other):
        return False
    left = list(other)
    for word in one:
        close = next((w for w in left if w == word), None) or next(
            (w for w in left if len(word) >= 6 and len(w) >= 6 and SequenceMatcher(None, w, word).ratio() >= 0.85), None
        )
        if close is None:
            return False
        left.remove(close)
    return True


def _with_values(kind: str, offered: dict, said: dict) -> dict:
    """The call with what the pilot said, and with what the offer holds that is part of its words (a waypoint, a side)."""
    intent = {key: value for key, value in offered.items() if key not in ("runway", "atis", *NEEDED)}
    return {**intent, **{key: said[key] for key in FIELDS_OF.get(kind, ()) if key in said and key not in intent}, "intent": kind}


def _read_back(words: Tokens, said: dict, instruction: str, expect: dict) -> dict | None:
    """A readback that is right and complete. A wrong or a partial one is not decided here."""
    if words[0] in NOT_READ_BACK or not (set(words) & TOLD or any(word.isdigit() for word in words)):
        return None
    told = set(tokens(instruction))
    ours = [word for word in words if word not in FILLER and word not in ROGER and not word.isdigit() and word != "decimal"]
    if sum(word in told for word in ours) < 0.7 * len(ours):
        return None  # something else is said as well
    if RUNWAY_AND_MORE.search(" ".join(words)):
        return None  # a digit too many
    runways = {_runway(*match.groups()) for match in (*RUNWAY.finditer(" ".join(words)), *RUNWAY_SIDE.finditer(" ".join(words)))}
    for key, want in expect.items():
        if key in ("runway", "hold_short", "crossing"):
            if not runways or not runways <= {
                part for k in ("runway", "hold_short", "crossing") for part in str(expect.get(k, "")).split("/")
            }:
                return None
            if key == "runway" and want not in runways:
                return None
        elif key == "heading":
            if said.get(key) is None or (said[key] - float(want)) % 360:
                return None
        elif key in ("altitude", "speed", "qnh", "frequency"):
            if said.get(key) is None or abs(float(said[key]) - float(want)) > 0.0005:
                return None
        elif key == "squawk":
            if said.get(key) != want:
                return None
        else:
            return None  # something this does not know how to compare
    if not expect:
        return None
    intent = {
        "intent": "readback",
        **{key: said[key] for key in ("squawk", "frequency", "qnh", "altitude", "heading", "speed") if key in said},
    }
    runway = expect.get("runway") or next(iter(runways), None)
    return {**intent, "runway": runway} if runway and runways else intent


# ---- a kind of call told by a model, with the words' own values -----------------------------------------------------

RADAR = ("altitude", "heading", "speed", "frequency")
FIELDS_OF = {
    "mayday": ("destination", "altitude", "heading"),
    "pan_pan": ("destination", "altitude", "heading"),
    "readback": ("runway", "squawk", "qnh", "approach", "variant", *RADAR),
    "request_clearance": ("destination", "flight_rules", "atis", "altitude", "compass", "runway"),
    "request_pushback": ("atis",),
    "request_taxi": ("atis", "runway"),
    "ready_for_departure": ("runway",),
    "inbound": ("runway", "atis", "compass", "altitude", "touch_and_go"),
    "position_report": ("position", "runway", "touch_and_go"),
    "check_in": ("altitude", "heading", "atis", "speed"),
    "request_climb": ("altitude",),
    "request_descent": ("altitude", "via_arrival"),
    "established": ("runway", "approach", "variant"),
    "request_direct": ("fix",),
    "request_reroute": ("route",),
    "request_flight_following": ("service", "destination", "altitude"),
    "request_hold": ("fix",),
    "request_weather": ("destination",),
    "request_deviation": ("direction", "heading"),
    "request_approach": ("approach", "variant", "runway"),
    "request_visual": ("runway",),
    "request_diversion": ("destination",),
    "request_crossing": ("runway",),
    "request_transit": ("altitude", "compass"),
    "report_leaving": ("compass",),
    "request_special_vfr": ("compass",),
    "request_orbit": ("direction",),
    "say_again": ("item",),
    "request_information": ("item", "altitude", "heading", "runway", "frequency", "squawk"),
    "request_runway": ("runway",),
    "affirm": ("altitude",),
    "request_vectors": ("runway",),
    "request_speed": ("speed",),
    "unable": (),
    "runway_vacated": ("runway",),
    "traffic_call": ("runway", "position", "touch_and_go"),
}  # fmt: skip


def with_values(kind: str, transcript: str, instruction: str = "", known: list[str] | None = None, callsign: str = "",
                station: str = "") -> dict:  # fmt: skip
    """An intent as data: the kind a model told, and the values its words hold."""
    said = values(addressed(transcript, callsign, station), instruction, known)
    return {"intent": kind, **{key: said[key] for key in FIELDS_OF.get(kind, ()) if key in said}}


# ---- a call for a small model that the words settle after all -------------------------------------------------------

READ_BACK_TOO = {"established", "information", "passing"}  # begins a report, and a readback of having to make it
STEMS = {"climbing": "climb", "descending": "descend", "turning": "turn", "squawking": "squawk", "holding": "hold", "crossing": "cross",
         "reducing": "reduce", "maintaining": "maintain", "taxiing": "taxi", "contacting": "contact", "down": "descend", "up": "climb",
         "center": "centre"}  # fmt: skip
WANTS = {"request", "requesting", "like", "want", "need", "can", "could", "may", "would", "divert", "direct", "vectors", "able"}
ASKED = re.compile(r"^(?:and |so |sorry |hey )?(?:what|whats|which|how many|how far|how long|confirm|verify|say(?! again))\b")
AGAIN = re.compile(
    r"\bsay (?:that |it )?again\b|\brepeat\b|\b(?:missed|didnt (?:get|catch|copy|hear)|did not (?:get|catch|copy|hear))\b(?!.*\bapproach\b)"
)
WEATHER = re.compile(r"\bweather\b|\bwind\b|\bqnh\b|\baltimeter\b|\bvisibility\b|\bcloud")


def likely(transcript: str, instruction: str = "", waiting: bool = False, question: bool = False, callsign: str = "",
           station: str = "") -> str | None:  # fmt: skip
    """The kind of a call that is not certain enough to go past a good model, and is still told better by its words than by
    a small one. `waiting`: the controller waits for a readback of `instruction`; `question`: for an answer to it."""
    words = addressed(transcript, callsign, station)
    said, wants = " ".join(words), bool(set(words) & WANTS)
    if not words:
        return None
    if words[0] == "mayday" and "cancel" not in words:
        return "mayday"
    if words[:2] == ["pan", "pan"] and "cancel" not in words:
        return "pan_pan"
    if AGAIN.search(said):
        return "say_again"
    if words[0] == "unable":
        return "unable"
    if "established" in words and not wants and not ASKED.search(said):
        return "established"
    if question and not wants:
        if words[0] in YES:
            return "affirm"
        if words[0] in ("no", "negative", "nope"):
            return "negative"
    if ASKED.search(said) and not re.search(r"\bdiver|\bneed\b", said):
        if WEATHER.search(said):
            return "request_weather"
        if any(re.search(pattern, said) for _, pattern in ITEMS):
            return "request_information"
    if waiting and not wants and words[0] not in NOT_READ_BACK - READ_BACK_TOO:
        told = {STEMS.get(word, word) for word in tokens(instruction)}
        ours = [STEMS.get(word, word) for word in words if word not in FILLER and word not in ROGER and word != "decimal"]
        spoken = [word for word in ours if not word.isdigit()]
        if not ours and set(words) & ROGER:
            return "readback"
        if len(spoken) < len(ours) and sum(word in told for word in spoken) >= 0.6 * len(spoken):
            return "readback"  # its numbers are compared as they were said: a wrong one is corrected
    return None


# ---- what a reading must sound like ---------------------------------------------------------------------------------

TROUBLE = "|".join(words for _, words in NATURES.values())
SOUNDS_LIKE = {
    "radio_check": r"\bradio|\bcheck|\bread\b|\breading|\bhear|\btest|\bloud\b|\bmic\b|\bmicrophone|\bsignal|\bcomm",
    "mayday": rf"\bmayday|\bemergenc|{TROUBLE}",
    "pan_pan": rf"\bpan\b|\burgen|{TROUBLE}",
    "cancel_emergency": r"\bcancel|\bno longer\b|\bresolved|\bover\b|\bnormal",
    "minimum_fuel": r"\bfuel",
    "going_around": r"\baround\b|\bmissed\b|\babort|\bbreaking off",
    "cancel_ifr": r"\bcancel|\bvfr\b|\bvisual",
    "cancel_flight_following": r"\bcancel|\bterminat|\bleav|\bfrequency|\bneed|\bend\b|\bstop\b",
    "request_diversion": r"\bdiver|\balternate|\bnearest|\bland at\b|\binstead|\banother airport|\bclosest|\bdestination|\bland\b",
    "request_return": r"\breturn|\bback\b",
    "affirm": r"\baffirm|\byes|\byeah|\bcorrect|\bcontinu|\bstill\b|\bfollow|\bable\b|\bwill\b|\broger|\bon it\b|\bkeep",
    "negative": r"\bnegative|\bno\b|\bnot\b|\bunable|\blost|\bdrift",
    "unable": r"\bunable|\bcannot|\bcant|\bnot\b|\bnegative|\bwont",
    "readback": r"",
}


def sounds_like(kind: str, transcript: str) -> bool:
    """Whether a call of this kind can have been said in these words. A model that does not know picks one of the kinds
    all the same, and what it picked most was a radio check."""
    return re.search(SOUNDS_LIKE.get(kind, ""), " ".join(tokens(transcript))) is not None
