"""The airport index is read by several threads at once: the radio, the window's state, the ATIS, the traffic.

On one shared connection a lookup could be given another thread's row, or an empty one: an airport without an
ident, which a real flight met as "The traffic map could not be shown: AttributeError: 'NoneType' object has no
attribute 'upper' (procedures.py:290)", at the moment a readback was being answered."""

from __future__ import annotations

import threading
import time

from proatc.navdata import AirportDB, build_index
from tests.test_realism import CROSSING

IDENTS = ("EGXX", "EGYY", "EGZZ")


def index(tmp_path) -> AirportDB:
    sources = []
    for ident in IDENTS:
        path = tmp_path / f"{ident}.dat"
        path.write_text("\n".join(line.replace("EGXX", ident) for line in CROSSING), encoding="utf-8")
        sources.append(path)
    build_index(sources, tmp_path / "threads.sqlite")
    return AirportDB(tmp_path / "threads.sqlite")


def test_each_thread_reads_on_its_own_connection(tmp_path):
    db = index(tmp_path)
    found = {}

    def look(name: str) -> None:
        found[name] = db.db

    threads = [threading.Thread(target=look, args=(name,)) for name in ("radio", "window")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert found["radio"] is not found["window"]
    assert db.db is db.db  # and a thread keeps the one it has
    assert db.db not in found.values()


def test_every_lookup_is_answered_with_its_own_airport_while_others_read(tmp_path):
    db = index(tmp_path)
    wrong: list[str] = []
    done = time.monotonic() + 1.5

    def read(order: tuple[str, ...]) -> None:
        while time.monotonic() < done and not wrong:
            for ident in order:
                try:
                    airport = db.airport(ident)
                    if airport is None or airport.ident != ident or len(airport.runways) != 2:
                        wrong.append(f"asked for {ident}, given {airport.ident if airport else None}")
                except Exception as error:  # a failed read is the fault too
                    wrong.append(f"asked for {ident}: {type(error).__name__}: {error}")

    threads = [threading.Thread(target=read, args=(IDENTS[turn:] + IDENTS[:turn],)) for turn in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not wrong, wrong[:3]
