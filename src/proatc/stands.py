"""Where an aircraft parks: the name of a stand as a controller says it, and the place a pilot asks to taxi to.

The scenery writes the names of stands as its author liked: "12", "GATE B12", "Ramp 4", "FBO", "New Ramp Start 7". A
code is spelled on the radio and a word is said: "gate Bravo one two", and not "gate Foxtrot Bravo Oscar".
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import phraseology as say

if TYPE_CHECKING:
    from .taxi import Parking

DIRECTIONS = {
    "NORTH": "north", "SOUTH": "south", "EAST": "east", "WEST": "west", "MAIN": "main", "NORTHEAST": "north east",
    "NORTHWEST": "north west", "SOUTHEAST": "south east", "SOUTHWEST": "south west", "CENTRAL": "central", "UPPER": "upper",
    "LOWER": "lower",
}  # fmt: skip
# What a word in a stand's name, or in a pilot's call, is about. The first of these found in a name is what it is.
KINDS = {
    "fbo": ("FBO",),
    "ga": ("GA",),
    "cargo": ("CARGO", "FREIGHT"),
    "fuel": ("FUEL", "GAS"),
    "military": ("MIL", "MILITARY"),
    "helicopter": ("HELI", "HELO", "HELIPAD", "HELICOPTER", "HELICOPTERS", "HELIPORT"),
    "hangar": ("HANGAR", "HANGARS", "HANGER", "HANGERS"),
    "transient": ("TRANSIENT",),
    "terminal": ("TERMINAL",),
    "grass": ("GRASS", "GRAS"),
    "tie-down": ("TIEDOWN", "TIEDOWNS"),
    "ramp": ("RAMP",),
    "apron": ("APRON",),
    "spot": ("SPOT",),
    "bay": ("BAY",),
    "gate": ("GATE", "STAND"),
    "parking": ("PARKING", "PARK"),
}
KIND_OF = {word: kind for kind, words in KINDS.items() for word in words}
SAID = {
    "ga": "general aviation parking", "cargo": "the {}cargo {apron}", "fuel": "the {}fuel station", "military": "the {}military {apron}",
    "helicopter": "{}helicopter parking", "hangar": "the {}hangar", "transient": "{}transient parking", "terminal": "the {}terminal",
    "parking": "{}parking", "grass": "{}grass parking", "tie-down": "the {}tie-downs", "ramp": "the {}ramp", "apron": "the {}apron",
}  # fmt: skip
SURFACES = {"ramp", "apron", "tie-down", "spot", "bay", "gate", "parking"}  # what it stands on; the other kinds are whose it is
NUMBERED = {"cargo", "hangar", "terminal", "ramp", "apron", "spot", "bay"}  # "ramp four"; the others are places, not numbers
# Companies that look after visiting aircraft, by the word that tells them, in the names of the sim's airports.
COMPANIES = {
    "SIGNATURE", "ATLANTIC", "SHELTAIR", "MILLION", "JET AVIATION", "MERIDIAN", "BANYAN", "ODYSSEY", "AVFLIGHT", "FONTAINEBLEAU",
    "CLAY LACY", "LANDMARK", "TAC AIR", "ROSS AVIATION", "WILSON AIR", "MODERN AVIATION", "SKYSERVICE", "HARRODS",
}  # fmt: skip
SHORT_WAYS = {
    "N": "NORTH",
    "S": "SOUTH",
    "E": "EAST",
    "W": "WEST",
    "NE": "NORTHEAST",
    "NW": "NORTHWEST",
    "SE": "SOUTHEAST",
    "SW": "SOUTHWEST",
}
FILLER = {"NEW", "START", "STARTS", "THE", "AND", "OF", "FOR", "SMALL", "LARGE", "AT", "ON", "SIDE", "STATION"}
PHONETIC = {word.upper(): letter for word, letter in zip(say.LETTERS, "ABCDEFGHIJKLMNOPQRSTUVWXYZ")} | {
    "ALPHA": "A",
    "JULIET": "J",
}
LONGEST_CODE = 5


@dataclass(frozen=True)
class Place:
    kind: str = ""  # one of KINDS, "company", or "" for a name that means nothing on the radio
    code: str = ""  # "B12"
    way: str = ""  # "north "
    company: str = ""  # "Signature"


def _words(name: str) -> list[str]:
    """The words and codes of a name, in capitals. "GATE 5 (GA) A" is GATE 5 A, "G.A. RAMP" GA RAMP and "FBO2" FBO 2."""
    text = re.sub(r"\([^)]*\)", " ", name.upper())
    text = re.sub(r"\bTIE[ -]*DOWN", "TIEDOWN", text if text.strip() else name.upper())
    text = re.sub(r"\bGENERAL\s+AVIATION\b|\bGEN\.?\s+AVIA\b\.?|\bG\.\s?A\b\.?", "GA", text)
    text = re.sub(r"\bF\.\s?B\.\s?O\b\.?", "FBO", text)
    text = re.sub(r"\b(GA|[A-Z]{3,})(?=\d)", r"\1 ", text)
    words = re.findall(r"[^\W_]+", text)
    # "N HANGAR" and "SE RAMP": which hangar, and not one called November.
    noun = [word in KIND_OF and KIND_OF[word] not in ("gate", "spot", "bay") for word in words[1:]] + [False]
    return [SHORT_WAYS.get(word, word) if before else word for word, before in zip(words, noun)]


def place(name: str) -> Place:
    """What the name of a stand says, for the radio."""
    words = [word for word in _words(name) if word not in FILLER]
    for at, word in enumerate(words):  # "TERMINAL 3 GATE L1": the gate is what it is called
        if KIND_OF.get(word) == "gate" and at + 1 < len(words) and _is_code(words[at + 1]):
            words = [word, *itertools.takewhile(_is_code, words[at + 1 :])]
            break
    generated = "START" in name.upper() and "RAMP" in words  # the scenery editor's own "New Ramp Start 7": no name at all
    codes = [PHONETIC.get(word, word) for word in words if _is_code(word)]
    others = [word for word in words if not _is_code(word)]
    way = "".join(f"{DIRECTIONS[word]} " for word in others if word in DIRECTIONS)
    names = [word for word in others if word not in DIRECTIONS and word not in KIND_OF]
    kinds = [kind for kind in KINDS if any(KIND_OF.get(word) == kind for word in others)]
    code = "".join(codes)
    code = code if len(code) <= LONGEST_CODE and code.isascii() else ""
    text = " ".join(names)
    company = (
        " ".join(word.title() for word in names if re.search("[AEIOUY]", word))
        if "fbo" in kinds or any(_has(text, known) for known in COMPANIES)
        else ""
    )
    if "fbo" in kinds:
        return Place("fbo", way=way, company=company)
    if company:
        return Place("company", way=way, company=company)
    if kinds[:1] == ["ga"]:
        names = []  # "GA TURBINE" is general aviation's all the same
    if names or (codes and not code) or (generated and not way and kinds in (["ramp"], ["ramp", "parking"])):
        return Place()
    if not kinds:
        return Place("gate", code) if code and not way and "START" not in name.upper() else Place()
    return Place(kinds[0], code, way)


def _is_code(word: str) -> bool:
    """A number or letters to be spelled: "12", "B12", "209R", "NE", "Bravo". Three letters or more are a word."""
    return word in PHONETIC or (word != "GA" and not re.search(r"[^\W\d_]{3}", word))


def _has(text: str, words: str) -> bool:
    return f" {words} " in f" {text} "


def spoken(name: str, faa: bool) -> str:
    """Where to taxi to, as said: "gate one two", "stand Bravo four", "the F B O", "ramp three", "parking"."""
    found, stand = place(name), "gate" if faa else "stand"
    code = say.stand(found.code) if found.code else ""
    if found.kind == "fbo":
        return f"the {found.company + ' ' if found.company else ''}{found.way}F B O"
    if found.kind == "company":
        return f"{found.company} {found.way}".strip()
    if found.kind == "gate":
        return f"{stand} {code}" if code else "parking"
    if found.kind in ("ga", "parking") and code and not found.way:
        # "GA 3"; more than a number and a letter ("GA NE 3") is where it is, and not what it is called.
        return f"{'general aviation' if found.kind == 'ga' else 'parking'} {'spot' if faa else 'stand'} {code}"
    if found.kind in NUMBERED and code:
        return f"{found.way}{found.kind} {code}"
    if found.kind not in SAID:
        return "parking"
    return SAID[found.kind].format(found.way, apron="ramp" if faa else "apron")


def shown(name: str) -> str:
    """The name as it is written on the map: "Stand B12", and "FBO" or "Ramp 4" as the scenery has it."""
    found = place(name)
    return f"Stand {found.code}" if found.kind == "gate" and found.code else " ".join(name.split())


# ---- the place a pilot asks for ----------------------------------------------------------------------------------

GOING = re.compile(
    r"\b(?:taxi|taxiing|park|parking|go|going|heading|head|back|return|returning|proceed|proceeding|request|looking|bound)"
    r"(?: (?!to |at |for |into |runway )\S+){0,3} (?:to|at|for|into) (?:the |our |my |a )*(?P<place>.+)$"
)
NAMED = re.compile(r"(?P<place>\b(?:(?:north|south|east|west) )?(?:fbo|general aviation|cargo ramp|transient parking)\b.*)$")
ENDS = re.compile(r" (?:please|thanks|thank|with|information|via|good|when|if|and|we|were|is|are|over|now)\b.*$")
# Not somewhere to park.
ELSEWHERE = re.compile(
    r"\b(?:runway|departure|depart|takeoff|holding|hold|active|line|vfr|ifr|circuits|pattern|closed|touch|clearance|tower|progressive)\b"
)
NOTHING = {"taxi", "instructions", "you", "ground", "us", "me", "it", "here", "there", "in"}
ASKED_MAX = 40


def asked(words: list[str]) -> tuple[int, str]:
    """Where a call asks to park, and which word that begins at: "request taxi to the fbo please" -> (4, "fbo").
    `words`: the call as heard.tokens gives it. (-1, "") when it names no place."""
    text = " ".join(words)
    found = GOING.search(text) or NAMED.search(text)
    if found is None or ELSEWHERE.search(found["place"]):
        return -1, ""
    where = ENDS.sub("", found["place"])[:ASKED_MAX].strip()
    if not where or set(where.split()) <= NOTHING:
        return -1, ""
    return text[: found.start("place")].count(" "), where


def _about(words: list[str]) -> tuple[set[str], set[str], set[str]]:
    """(kinds, directions, other words) of a name or a call, for one to be compared with the other."""
    kinds = {KIND_OF[word] for word in words if word in KIND_OF}
    ways = {word for word in words if word in DIRECTIONS}
    others = {word for word in words if len(word) >= 4 and word not in KIND_OF and word not in DIRECTIONS and word not in GENERIC}
    return kinds, ways, others


GENERIC = FILLER | set(PHONETIC) | {
    "AVIATION", "FLIGHT", "SUPPORT", "SERVICE", "SERVICES", "PARKING", "AIRPORT", "PRIVATE", "AREA", "SIDE", "POSITION", "NEAREST",
    "CENTER", "CENTRE", "INTERNATIONAL", "JETS", "AIRCRAFT",
}  # fmt: skip


def wanted(asked_for: str, parking: list[Parking]) -> list[Parking]:
    """The stands that are what the pilot asked for, the best matches only; none when the airport has nothing like it.
    A company or an F B O the scenery does not name is general aviation's."""
    text = re.sub(r"\bG A\b", "GA", re.sub(r"\bGENERAL AVIATION\b", "GA", asked_for.upper()))
    text = re.sub(r"\bTIE DOWNS?\b", "TIEDOWN", text)
    words = text.split()
    kinds, ways, others = _about(words)
    numbered = re.search(
        r"\b(GATE|STAND|SPOT|BAY|RAMP|APRON|HANGAR|TERMINAL|CARGO|PARKING)(?: (?:NUMBER|STAND|SPOT))?((?: \S+)+)", text
    )
    codes = [PHONETIC.get(word, word) for word in (numbered[2].split() if numbered else words)]
    code = ""
    for part in codes:  # as far as it is spelled: "gate B 1 2 for the night"
        if len(part) > 1 or not part.isascii():
            break
        code += part
    if code:
        kind = KIND_OF[numbered[1]] if numbered else "gate"
        same = [p for p in parking if _same(place(p.name), kind, code)]
        if same or kind == "gate":
            return same
    company = others & {word for known in COMPANIES for word in known.split()}
    ranked: list[tuple[int, Parking]] = []
    for stand in parking:
        its_kinds, its_ways, its_others = _about(_words(stand.name))
        if stand.operation == "general_aviation":
            its_kinds |= {"ga"}
        elif stand.operation == "cargo":
            its_kinds |= {"cargo"}
        elif stand.operation == "military":
            its_kinds |= {"military"}
        score = 100 * len(others & its_others) + 10 * len((kinds - SURFACES) & its_kinds)
        if not score and (company or kinds - SURFACES):
            continue  # "the cargo ramp" is not any ramp
        score += 2 * len((kinds - {"parking", "gate"}) & SURFACES & its_kinds)
        if score:
            ranked.append((score + len(ways & its_ways), stand))
    if ranked:
        best = max(score for score, _ in ranked)
        return [stand for score, stand in ranked if score == best]
    if company or "fbo" in kinds or "ga" in kinds:
        for likely in (("fbo", "company"), ("ga",)):  # another company's, before a stand that is only for light aircraft
            found = [stand for stand in parking if place(stand.name).kind in likely]
            if found:
                return found
        visitors = [stand for stand in parking if stand.operation == "general_aviation"]
        return visitors or [stand for stand in parking if stand.kind == "tie_down"]
    return []


def _same(found: Place, kind: str, code: str) -> bool:
    # allowed(runway name): the number of a stand, "04" in the scenery and "four" on the radio
    return found.kind == kind and bool(found.code) and found.code.lstrip("0") == code.lstrip("0")
