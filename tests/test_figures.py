"""The window can write the numbers of a call in figures (src/renderer/src/figures.ts). It reads them back from the
words of phraseology.py, so the words it is tested on have to be the ones the engine says."""

import json
from pathlib import Path

import pytest

from proatc import phraseology

FORMS = json.loads((Path(__file__).parent / "figures.json").read_text(encoding="utf-8"))
NO_NUMBER = {"digits", "letter", "spoken_callsign", "join"}  # what the others are made of, and words alone


@pytest.mark.parametrize("form", FORMS, ids=lambda form: f"{form['function']}-{form['values'][0]}")
def test_the_words_the_window_reads_numbers_from_are_the_ones_said(form):
    said = getattr(phraseology, form["function"])(*form["values"])
    assert said == form["words"] and said in form["said"], "said another way now: change figures.json and figures.ts too"


def test_every_kind_of_number_the_engine_says_is_in_the_table():
    says = {
        name
        for name, made in vars(phraseology).items()
        if callable(made) and getattr(made, "__module__", "") == phraseology.__name__
    }
    covered = (
        {form["function"] for form in FORMS}
        | NO_NUMBER
        | {"name_and_number", "named_callsign", "callsign_forms", "airline_callsign"}
    )
    assert says <= covered, f"no example in figures.json of {sorted(says - covered)}"
