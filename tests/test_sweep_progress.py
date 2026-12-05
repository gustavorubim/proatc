"""The long flight checks say how far they are while they run."""

import io
import sys

from proatc import cli, flights


def test_a_sweep_says_how_far_it_is(monkeypatch):
    pairs = [(f"A{i}", f"B{i}") for i in range(60)]
    monkeypatch.setattr(flights, "shared_data", lambda db: {})
    broken = lambda db, shared, origin, destination: ([("kind", "x"), ("kind", "y")] if origin == "A3" else [], [])  # noqa: E731
    monkeypatch.setattr(flights, "fly", broken)
    monkeypatch.setattr(flights, "fly_full", broken)
    for sweep in (flights.sweep_flights, flights.sweep_full):
        said = []
        sweep(None, pairs, progress=said.append)
        assert said == [
            "25 of 60 flights (41%), 1 with a problem, under a minute left",
            "50 of 60 flights (83%), 1 with a problem, under a minute left",
        ]
    assert flights.how_far(250, 1000, 2, 110.0) == "250 of 1000 flights (25%), 2 with a problem, about 6 min left"


def test_progress_reaches_a_file_at_once(monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(io.BufferedWriter(raw, 8192), encoding="utf-8"))
    cli._say_now("25 of 60 flights")
    assert raw.getvalue().strip() == b"25 of 60 flights"
