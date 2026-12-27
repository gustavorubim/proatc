"""Shared by every test."""

import os
import time

import pytest

from proatc import atis, flightlog, server
from proatc.engine import Engine

from . import contract, invariants


@pytest.fixture(autouse=True)
def no_runways_from_another_test():
    """What one test's engine found of an airport's runways, or its plan's runways, is not another test's world:
    test worlds reuse the same idents (EGXX) with different taxiways."""
    atis.forget_runways()


@pytest.fixture(autouse=True)
def no_secrets_of_this_computer(monkeypatch):
    """The flight log hides the OpenRouter key and the SimBrief username wherever they appear. Tests do not read
    this computer's: a test of the hiding plants placeholders of its own (tests/test_journal.py)."""
    monkeypatch.setattr(flightlog, "known_secrets", lambda: [])


def hours_on(hours: float) -> None:
    """The computer's clock, this many hours on: CI runs the tests at another time of day on each system, so that one
    that passes only in the morning does not wait for the evening to fail."""
    now, utc, local, written = time.time, time.gmtime, time.localtime, time.strftime
    time.time = lambda: now() + hours * 3600
    time.gmtime = lambda seconds=None: utc(time.time() if seconds is None else seconds)
    time.localtime = lambda seconds=None: local(time.time() if seconds is None else seconds)
    time.strftime = lambda shape, when=None: written(shape, time.localtime() if when is None else when)


def pytest_configure(config):
    hours_on(float(os.environ.get("PROATC_TEST_HOURS_ON") or 0))
    config.addinivalue_line("markers", "breaks(*rules): rules of invariants.py this test breaks on purpose")


@pytest.fixture(autouse=True)
def every_reply_is_one_a_controller_would_give(request, monkeypatch):
    """Whatever a test is about, each thing a controller says in it is held to the rules of invariants.py."""
    watch, handle, tick = invariants.Watch(), Engine.handle, Engine.tick

    def watched_handle(self, intent, station, issue, raw, variation=0.0):
        before = watch.before(self)
        reply = handle(self, intent, station, issue, raw, variation)
        watch.look(self, before, intent, station, raw, reply)
        return reply

    def watched_tick(self, station, issue, raw):
        before = watch.before(self)
        reply = tick(self, station, issue, raw)
        watch.look(self, before, None, station, raw, reply)
        return reply

    monkeypatch.setattr(Engine, "handle", watched_handle)
    monkeypatch.setattr(Engine, "tick", watched_tick)
    yield watch
    meant = {name for mark in request.node.iter_markers("breaks") for name in mark.args}
    broken = [f"{name}: {how}" for name, how in watch.broken if name not in meant]
    assert not broken, "a controller said what no controller would:\n" + "\n".join(dict.fromkeys(broken))


@pytest.fixture(autouse=True)
def every_message_is_one_the_window_knows(monkeypatch):
    """Each message made for the window, in any test, is as src/shared/protocol.ts says (contract.py)."""
    faults: list[str] = []
    emit, answer, build_state = server.AppServer.emit, server.AppServer._to, server.build_state

    def seen(message):
        faults.extend(contract.message_faults(message))
        return message

    monkeypatch.setattr(server.AppServer, "emit", lambda self, event: emit(self, seen(event)))
    monkeypatch.setattr(server.AppServer, "_to", lambda self, connection, event: answer(self, connection, seen(event)))
    monkeypatch.setattr(server, "build_state", lambda *args, **more: seen(build_state(*args, **more)))
    yield
    assert not faults, "the window would not understand:\n" + "\n".join(dict.fromkeys(faults))
