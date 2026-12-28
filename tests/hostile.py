"""Values nobody meant to send: what a broken service, a file cut short, another program or a stranger may give.

`damaged` takes something as it should be and spoils one place in it; `spoiled` does it to its text. The same seed spoils it
the same way.
"""

from __future__ import annotations

import copy
import math
import random
import re
from collections.abc import Iterator
from dataclasses import fields, is_dataclass
from typing import Any

NASTY: tuple = (
    None, True, False, 0, -1, 1, 1.5, 1e308, -1e308, math.nan, math.inf, -math.inf, 10**400, "", " ", "null", "NaN", "-0", "1e999",
    "9" * 5000, "x" * 20000, "\x00\x07\x1b", "two\nlines\r\n", "\u2028\u2029", "{}", "{intent}", "%s %d", "{{{", "}", "²", "٣", "é\u0301",
    "\u202eabc", "\ud800", "../../secret", "'; --", [], {}, [None], [[]], [{}], {"": None}, [1] * 3000, {"a": {"a": {"a": []}}},
)  # fmt: skip

# An OpenRouter key, or a name and password in an address: in no message made in any test (conftest.py).
SECRET = re.compile(r"sk-or-[\w-]{8,}|Bearer [\w-]{8,}|//[^/@\s'\"]+:[^/@\s'\"]+@")


def places(value: Any, at: tuple = ()) -> Iterator[tuple]:
    """Every place in it, as the way there."""
    yield at
    inside = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, inner in inside:
        yield from places(inner, (*at, key))


def damaged(sample: Any, rng: random.Random) -> tuple[str, Any]:
    """(what was done, the sample with one place in it spoiled)."""
    made = copy.deepcopy(sample)
    where = rng.choice(list(places(made)))
    nasty = copy.deepcopy(rng.choice(NASTY))
    if not where:
        return f"{str(nasty)[:40]!r} instead of it all", nasty
    holder = made
    for key in where[:-1]:
        holder = holder[key]
    if isinstance(holder, dict) and rng.random() < 0.25:
        del holder[where[-1]]
        return f"no {'.'.join(map(str, where))}", made
    holder[where[-1]] = nasty
    return f"{'.'.join(map(str, where))} = {str(nasty)[:40]!r}", made


def spoiled(text: str, rng: random.Random) -> tuple[str, str]:
    """(what was done, the text cut, doubled, or with something else in the middle)."""
    at, to = sorted(rng.randrange(len(text) + 1) for _ in range(2))
    nasty = str(rng.choice([each for each in NASTY if isinstance(each, str)]))
    return rng.choice((
        (f"cut at {at}", text[:at]),
        (f"without {at} to {to}", text[:at] + text[to:]),
        (f"{nasty[:20]!r} at {at}", text[:at] + nasty + text[at:]),
        ("twice", text + text),
        ("nested without end", text[:at] + "[" * 100_000),
        ("nothing", ""),
    ))  # fmt: skip


def not_numbers(value: Any, at: str = "it") -> Iterator[str]:
    """Where there is a number that is none: nan, or without end."""
    if isinstance(value, float) and not math.isfinite(value):
        yield f"{at} is {value}"
    elif is_dataclass(value) and not isinstance(value, type):
        for each in fields(value):
            yield from not_numbers(getattr(value, each.name), f"{at}.{each.name}")
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield from not_numbers(inner, f"{at}.{key}")
    elif isinstance(value, (list, tuple, set)):
        for number, inner in enumerate(value):
            yield from not_numbers(inner, f"{at}.{number}")
