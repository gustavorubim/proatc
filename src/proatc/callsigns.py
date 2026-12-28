"""Reading a callsign as a pilot types it, and finding one where only part of it was said, so that a copy meant for
others does not hold it.

A callsign written whole is easily found. A pilot says "Speedbird 123", "one twenty three", "Charlie Delta" or is
heard as "speed bird one two three", and none of those is the callsign as filed."""

from __future__ import annotations

import re

from . import phraseology as say

WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*|\d+")
SAID = {word.lower(): char for char, word in say.PHONETIC.items()}
SAID |= {"alpha": "A", "juliet": "J", "xray": "X", "whisky": "W", "nine": "9", "tree": "3", "fife": "5", "oh": "0"}
TENS = {"ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14", "fifteen": "15", "sixteen": "16",
        "seventeen": "17", "eighteen": "18", "nineteen": "19", "twenty": "2", "thirty": "3", "forty": "4", "fifty": "5",
        "sixty": "6", "seventy": "7", "eighty": "8", "ninety": "9"}  # fmt: skip
NOT_A_CALLSIGN = re.compile(r"\s*(?:decimal|point|thousand|hundred|knots|feet)\b", re.I)  # "one two three decimal four"


AIRLINES = {name.upper().replace(" ", ""): code for code, name in say.TELEPHONY.items()}
LONGEST_NAME = 20
# Names that would be heard as something else on the radio.
NOT_A_NAME = {"MAYDAY", "PAN", "EMERGENCY", "RUNWAY", "TOWER", "GROUND", "APPROACH", "DEPARTURE", "RADAR", "HEADING", "SQUAWK",
              "TRAFFIC", "LEVEL"}  # fmt: skip


def typed(written: str) -> str:
    """A callsign as it is kept: 'baw 123' and 'Speedbird 123' -> 'BAW123', 'cirrus 4 golf romeo' -> 'CIRRUS 4GR',
    'november 512 sr' -> 'N512SR'. Whether the result can be a callsign is for the caller to check."""
    words = re.sub(r"\bX[- ]RAY\b", "XRAY", written.upper()).split()
    compact = "".join(words)
    if say.airline_callsign(compact):
        return compact
    split = re.sub(r"^([A-Z]{4,})(?=\d)", r"\1 ", " ".join(words).replace("-", " ")).split()  # "CIRRUS4GR"
    for size in (3, 2, 1):  # the longest name: "Air Canada 12"
        airline, number = AIRLINES.get("".join(split[:size])), _joined(split[size:])
        if airline and say.airline_callsign(airline + number):
            return airline + number
    size = 0
    while size < len(split) and len(split[size]) > 1 and split[size].isalpha() and split[size].lower() not in SAID:
        size += 1
    named = f"{' '.join(split[:size])} {_joined(split[size:])}"
    if say.name_and_number(named):
        return named
    return _joined(words) if len(words) > 1 else compact


def _joined(words: list[str]) -> str:
    """'4', 'GOLF', 'ROMEO' -> '4GR'."""
    return "".join(SAID.get(word.lower(), word) for word in words)


class Partial:
    """Finds what was said of any of these callsigns: its flight number, its airline's name, two or more of its
    letters in order."""

    def __init__(self, names: list[str]) -> None:
        self.whole, self.airlines, self.numbers = set(), set(), set()
        for name in names:
            named = say.name_and_number(name)
            if named:
                self.airlines.add(named[0].lower().replace(" ", ""))
                self.numbers.add(named[1])
                self.whole.add(named[1])  # "Golf Romeo" of 4GR, as of a registration
                continue
            compact = re.sub(r"[^A-Z0-9]", "", name.upper()) if " " not in name.strip() else ""
            if not any(char.isalpha() for char in compact) or len(compact) > 8:
                continue
            if say.airline_callsign(compact):
                self.airlines.add(say.TELEPHONY[compact[:3]].lower().replace(" ", ""))
                self.numbers.add(compact[3:])
            else:
                self.whole.add(compact)

    def _is_part(self, said: str) -> bool:
        if any(said == number or (len(said) >= 3 and said in number) for number in self.numbers if len(number) >= 2):
            return True
        letters = any(char.isalpha() for char in said)
        return len(said) >= (2 if letters else 3) and any(said in whole for whole in self.whole)

    def sub(self, mask: str, text: str) -> str:
        words = [(found.start(), found.end(), _chars(found.group())) for found in WORD.finditer(text)]
        out, at, index = [], 0, 0
        while index < len(words):
            last = self._airline(text, words, index)
            if last is None:
                last = self._longest(text, words, index)
            if last is None:
                index += 1
                continue
            out += [text[at : words[index][0]], mask]
            at, index = words[last][1], last + 1
        masked = "".join(out) + text[at:]
        doubled = re.escape(mask)
        return re.sub(rf"{doubled}(?:[\s-]+{doubled})+", mask, masked)  # the airline's name and its number: one mask

    def _airline(self, text: str, words: list, index: int) -> int | None:
        """The last word of an airline's name that begins here ("Speedbird", "speed bird", "Air Canada")."""
        said = ""
        for last in range(index, min(index + 3, len(words))):
            said += text[words[last][0] : words[last][1]].lower()
            if said in self.airlines:
                return last
        return None

    def _longest(self, text: str, words: list, index: int) -> int | None:
        said, found = "", None
        for last in range(index, len(words)):
            chars = words[last][2]
            between = text[words[last - 1][1] : words[last][0]] if last > index else ""
            if not chars or between.strip(" -"):  # another word, or a comma: "via Charlie, Delta" is two taxiways
                break
            said += chars
            round_ten = text[words[last][0] : words[last][1]].lower() in TENS  # 730 said "seven thirty"
            if (self._is_part(said) or (round_ten and self._is_part(said + "0"))) and not NOT_A_CALLSIGN.match(
                text, words[last][1]
            ):
                found = last
        return found


def _chars(word: str) -> str:
    """What a word stands for in a callsign: "Charlie" is C, "123" itself, "twenty" 2 (of "twenty three"); "" for
    an ordinary word."""
    low = word.lower()
    if word.isdigit():
        return word
    if low in SAID or low in TENS:
        return SAID.get(low) or TENS[low]
    joined = [SAID.get(part) or TENS.get(part) for part in low.split("-")]
    digits = [part for part in joined if part]
    if len(joined) > 1 and len(digits) == len(joined):
        return "".join(digits)  # "twenty-three"
    return word if word.isupper() and len(word) <= 8 and low not in ("a", "i") else ""
