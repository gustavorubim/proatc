"""Everything the tests draw at random: the same on every run, or another hand.

A pull request is tried with the same flights each time, so that it fails for what it changed and not for its luck. What
those flights do not meet is then never met. `.github/workflows/hunt.yml` runs the same tests every night with another
number in PROATC_TEST_LUCK, and each number is another hand: other airports, charts, weather, calls and moments. What one
finds is found again with its number:

    PROATC_TEST_LUCK=123 uv run pytest tests/test_charted_flights.py -n auto

Nothing has to be done for it in a test: `random.Random(7)` written in any file of this folder is dealt anew. A draw that
must stay as it is, because the test is about that one, is written `luck.fixed(7)`, and a test of one flight of the usual
hand is marked `@luck.usual_hand`.
"""

from __future__ import annotations

import os
import random
import sys

import pytest

LUCK = int(os.environ.get("PROATC_TEST_LUCK") or 0)
HERE = os.path.dirname(os.path.abspath(__file__))
Random = random.Random


class Dealt(Random):
    """Drawn from its seed and from tonight's number, when a test asks for it; the program's own draws are left alone."""

    def __init__(self, seed=None) -> None:
        asked_by = os.path.abspath(sys._getframe(1).f_code.co_filename)
        mine = seed is not None and os.path.dirname(asked_by) == HERE
        super().__init__(f"{seed!r}, hand {LUCK}" if mine else seed)


# For a test about one flight of the usual hand: a flight that it spoils, to see that a rule finds it.
usual_hand = pytest.mark.skipif(bool(LUCK), reason="about a flight of the usual hand")


def fixed(seed: int | str) -> Random:
    """The same draw on every night."""
    return Random(seed)


def deal() -> None:
    if LUCK:
        random.Random = Dealt  # type: ignore[misc]
