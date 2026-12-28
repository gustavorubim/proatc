"""Numbers, letters and names as pilots say them, for tests of what is made of a call's words.

Every value comes with its truth: `(270.0, "turn left heading two seventy")`. The ways of saying a number are those pilots
and speech recognition use: digit by digit, in pairs, in figures, with and without "niner"."""

from __future__ import annotations

import random

DIGITS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
ALSO = {"3": "tree", "5": "fife", "9": "niner"}
TEENS = dict(
    zip(range(10, 20), "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), strict=True)
)
TENS = dict(zip(range(2, 10), "twenty thirty forty fifty sixty seventy eighty ninety".split(), strict=True))
LETTERS = (
    "Alfa Bravo Charlie Delta Echo Foxtrot Golf Hotel India Juliett Kilo Lima Mike November Oscar Papa Quebec Romeo Sierra "
    "Tango Uniform Victor Whiskey X-ray Yankee Zulu"
).split()
SIDES = {"L": "left", "R": "right", "C": "center", "": ""}


def one_by_one(rng: random.Random, figures: str) -> str:
    return " ".join(ALSO[c] if c in ALSO and rng.random() < 0.4 else DIGITS[int(c)] for c in figures)


def under_hundred(number: int) -> str:
    if number < 10:
        return DIGITS[number]
    return TEENS[number] if number < 20 else f"{TENS[number // 10]} {DIGITS[number % 10] if number % 10 else ''}".strip()


def in_pairs(figures: str) -> str:
    """'270' -> 'two seventy', '0915' -> 'zero nine fifteen'."""
    first, pairs = figures[: len(figures) % 2], figures[len(figures) % 2 :]
    said = [DIGITS[int(first)]] if first else []
    for at in range(0, len(pairs), 2):
        pair = pairs[at : at + 2]
        said.append(f"zero {DIGITS[int(pair[1])]}" if pair[0] == "0" else under_hundred(int(pair)))
    return " ".join(said)


def number(rng: random.Random, figures: str) -> str:
    return rng.choice((figures, one_by_one(rng, figures), one_by_one(rng, figures), in_pairs(figures), " ".join(figures)))


def level(rng: random.Random) -> tuple[float, str]:
    if rng.random() < 0.45:
        figures = f"{rng.randrange(40, 460):03d}"
        return float(figures) * 100, rng.choice((f"FL{figures}", f"FL {figures}", f"flight level {number(rng, figures)}"))
    feet = rng.randrange(5, 180) * 100
    thousands, hundreds = feet // 1000, feet % 1000 // 100
    if not thousands:
        return float(feet), rng.choice((f"{feet} feet", f"{DIGITS[hundreds]} hundred feet"))
    many = rng.choice((str(thousands), one_by_one(rng, str(thousands)), under_hundred(thousands)))
    words = f"{many} thousand" + (f" {DIGITS[hundreds]} hundred" if hundreds else "")
    return float(feet), rng.choice((str(feet), f"{feet} feet", f"{thousands},{hundreds}00", words, f"{words} feet"))


def altitude(rng: random.Random) -> tuple[float, str]:
    feet, words = level(rng)
    return feet, f"{rng.choice(('climb and maintain', 'climbing to', 'descend', 'descending to', 'maintain'))} {words}"


def heading(rng: random.Random) -> tuple[float, str]:
    degrees = 5 * rng.randint(1, 72)
    verb = rng.choice(("heading", "fly heading", "turn left heading", "turn right heading", "turn left", "turn right"))
    return float(degrees), f"{verb} {number(rng, f'{degrees:03d}')}"


def speed(rng: random.Random) -> tuple[float, str]:
    knots = 10 * rng.randint(12, 33)
    return float(knots), f"{rng.choice(('reduce speed', 'speed', 'reduce speed to'))} {number(rng, str(knots))} knots"


def squawk(rng: random.Random) -> tuple[str, str]:
    code = "".join(rng.choice("01234567") for _ in range(4))
    return code, f"{rng.choice(('squawk', 'squawking'))} {number(rng, code)}"


def qnh(rng: random.Random) -> tuple[float, str]:
    if rng.random() < 0.5:
        hectopascals = rng.randint(960, 1045)
        return float(hectopascals), f"QNH {number(rng, str(hectopascals))}"
    figures = str(rng.randint(2850, 3090))
    parted = f"{one_by_one(rng, figures[:2])} decimal {one_by_one(rng, figures[2:])}"
    said = rng.choice((number(rng, figures), f"{figures[:2]}.{figures[2:]}", parted))
    return int(figures) / 100, f"altimeter {said}"


def frequency(rng: random.Random) -> tuple[str, str]:
    khz = 25 * rng.randrange(4720, 5479) + rng.choice((0, 5, 10, 15))
    whole, decimals = str(khz // 1000), f"{khz % 1000:03d}"
    said = rng.choice((decimals, decimals.rstrip("0") or "0"))
    words = f"{number(rng, whole)} {rng.choice(('decimal', 'point'))} {one_by_one(rng, said)}"
    return f"{whole}.{decimals}", f"{rng.choice(('contact', 'monitor', 'over to'))} {rng.choice((f'{whole}.{said}', words))}"


def runway(rng: random.Random) -> tuple[str, str]:
    figures, side = f"{rng.randint(1, 36):02d}", rng.choice(tuple(SIDES))
    short = rng.choice((figures, figures.lstrip("0")))
    said = rng.choice((short + side, f"{short} {SIDES[side]}", f"{one_by_one(rng, short)} {SIDES[side]}",
                       f"{under_hundred(int(figures))} {SIDES[side]}"))  # fmt: skip
    return figures + side, f"runway {said}".strip()


def atis(rng: random.Random) -> tuple[str, str]:
    letter = rng.choice(LETTERS)
    return letter[0], f"information {rng.choice((letter, letter[0]))}"


VALUES = {"altitude": altitude, "heading": heading, "speed": speed, "squawk": squawk, "qnh": qnh, "frequency": frequency,
          "runway": runway, "atis": atis}  # fmt: skip


def callsign(rng: random.Random) -> tuple[str, str]:
    """(as filed, as said), of nobody: an airline's name with a number no airline uses, a registration, a type and a number."""
    letters = "".join(rng.choice("BCDFGHJKLMNPQRSTVWXYZ") for _ in range(2))
    figures = str(rng.randint(100, 999))
    kind = rng.randrange(3)
    spelled = " ".join(LETTERS[ord(letter) - 65] for letter in letters)
    if kind == 0:
        return f"BAW{figures}", f"Speedbird {number(rng, figures)}"
    if kind == 1:
        return f"N{figures}{letters}", f"November {number(rng, figures)} {spelled}"
    return f"CIRRUS {figures[0]}{letters}", f"Cirrus {DIGITS[int(figures[0])]} {spelled}"


def said_so(rng: random.Random, field: str, value: object) -> tuple:
    """The value said in one of the ways there are for it."""
    if field == "altitude":
        assert isinstance(value, float)
        return value, f"descend {value:.0f} feet"
    if field == "qnh":
        assert isinstance(value, float)
        return value, f"altimeter {value:.2f}" if value < 100 else f"QNH {number(rng, f'{value:.0f}')}"
    if field in ("heading", "speed"):
        figures = number(rng, f"{value:03.0f}")
        return value, f"heading {figures}" if field == "heading" else f"speed {figures} knots"
    if field == "runway":
        assert isinstance(value, str)
        return value, f"runway {one_by_one(rng, value[:2])} {SIDES[value[2:]]}".strip()
    return value, f"{'squawk' if field == 'squawk' else 'contact'} {value}"
