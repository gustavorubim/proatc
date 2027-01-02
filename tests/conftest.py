"""Shared by every test."""

import os
import socket
import sys
import time

import pytest

from proatc import atis, config, faacharts, flightlog, navfix, replay, server
from proatc.engine import Engine

from . import contract, invariants, luck
from .hostile import SECRET


@pytest.fixture(autouse=True)
def no_runways_from_another_test():
    """What one test's engine found of an airport's runways, or its plan's runways, is not another test's world:
    test worlds reuse the same idents (EGXX) with different taxiways."""
    atis.forget_runways()


@pytest.fixture(autouse=True)
def nobody_on_the_radio_from_another_test():
    """Nor who was on a frequency: a centre is called again on the one it was last given."""
    replay.forget_stations()


@pytest.fixture(autouse=True)
def no_secrets_of_this_computer(monkeypatch):
    """The flight log hides the OpenRouter key and the SimBrief username wherever they appear. Tests do not read
    this computer's: a test of the hiding plants placeholders of its own (tests/test_journal.py)."""
    monkeypatch.setattr(flightlog, "known_secrets", lambda: [])


PROJECT = str(config.PROJECT_DIR.resolve()).lower()
written_here: list[str] = []  # what a test wrote among the program's own files


def note_a_file_written(event: str, given: tuple) -> None:
    """A test that writes to the program's own folders (data, logs, settings) changes the next one, and at a
    developer's computer their own settings and journals: it writes under `tmp_path`."""
    if event != "open" or not isinstance(given[0], str) or not given[2] & (os.O_WRONLY | os.O_RDWR):
        return
    path = os.path.abspath(given[0]).lower()
    if path.startswith(PROJECT + os.sep) and "cache" not in path and ".coverage" not in path:
        written_here.append(given[0])


sys.addaudithook(note_a_file_written)


@pytest.fixture(autouse=True)
def nothing_is_written_among_the_programs_own_files():
    written_here.clear()
    yield
    assert not written_here, f"written outside tmp_path: {written_here}"


HERE = ("localhost", "127.", "::1", "0.0.0.0", "::", "")
gone_out: list[str] = []  # where a test went on the network


def note_a_call_out(event: str, given: tuple) -> None:
    """A test that asks a service on the internet passes or fails with the service, and tells it of whoever runs it:
    the answers are made up. It is stopped on its way out, and fails."""
    if event == "socket.getaddrinfo":
        host = given[0]
    elif event == "socket.connect" and isinstance(given[1], tuple) and given[0].type & socket.SOCK_STREAM:
        host = given[1][0]
    else:
        return
    host = host.decode() if isinstance(host, bytes) else str(host or "")
    if host in HERE or host.startswith("127."):
        return
    gone_out.append(host)
    raise ConnectionRefusedError(f"no network in the tests: {host}")


sys.addaudithook(note_a_call_out)


@pytest.fixture(autouse=True)
def nobody_on_the_internet_is_asked():
    gone_out.clear()
    yield
    assert not gone_out, f"asked on the network: {gone_out}"


class NobodyAtTheKeyboard:
    """A listener that hears nothing. The real one hears whoever works at this computer: a test that had asked for "the
    next key pressed" saved the Windows key as their push-to-talk key, minutes later and in another test."""

    def __init__(self, on_press=None, on_release=None, **_) -> None:
        self.on_press, self.on_release, self.running = on_press, on_release, False

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def is_alive(self) -> bool:
        return self.running

    def join(self, timeout=None) -> None:
        pass


@pytest.fixture(autouse=True)
def nobody_is_at_the_real_keyboard(request, monkeypatch):
    if request.node.get_closest_marker("real_keyboard"):
        return
    try:
        from pynput import keyboard
    except ImportError:  # no screen here, and so no keyboard to listen to
        return
    monkeypatch.setattr(keyboard, "Listener", NobodyAtTheKeyboard)


@pytest.fixture(autouse=True)
def the_navigation_data_read_is_kept_elsewhere(monkeypatch, tmp_path_factory):
    """Not in the program's data folder: a fresh checkout has no such file yet, and a test would be the one to make it."""
    monkeypatch.setattr(navfix, "CACHE", tmp_path_factory.getbasetemp() / "navfix.pickle")


@pytest.fixture(autouse=True)
def the_charts_downloaded_are_kept_elsewhere(monkeypatch, tmp_path_factory):
    _, *others = faacharts.Library.__init__.__defaults__
    monkeypatch.setattr(faacharts.Library.__init__, "__defaults__", (tmp_path_factory.getbasetemp() / "charts", *others))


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
    luck.deal()
    config.addinivalue_line("markers", "real_keyboard: makes the system's own keyboard listener, and does not start it")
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
    """Each message made for the window, in any test, is as src/shared/protocol.ts says (contract.py), and holds no key
    and no password: it goes to every paired phone, and into the journal and reports."""
    faults: list[str] = []
    emit, answer, build_state = server.AppServer.emit, server.AppServer._to, server.build_state

    def seen(message):
        faults.extend(contract.message_faults(message))
        faults.extend(f"{message.get('type')} holds a secret: {found[:12]}..." for found in SECRET.findall(repr(message)))
        return message

    monkeypatch.setattr(server.AppServer, "emit", lambda self, event: emit(self, seen(event)))
    monkeypatch.setattr(server.AppServer, "_to", lambda self, connection, event: answer(self, connection, seen(event)))
    monkeypatch.setattr(server, "build_state", lambda *args, **more: seen(build_state(*args, **more)))
    yield
    assert not faults, "the window would not understand:\n" + "\n".join(dict.fromkeys(faults))


# ---- that the tests were run at all ------------------------------------------------------------------------------------------

# A test that is skipped, or not found any more, passes: on GitHub, where nobody reads the list, it has to be one of these.
ABSENT_ON_GITHUB = {
    "X-Plane is not installed here",
    "about a flight of the usual hand",
    "the flights of every pull request are held to each place by itself",
    "this Python cannot even offer TLS 1.1",
    "no joysticks can be read on this computer",
    *(() if sys.platform == "darwin" else ("needs macOS itself",)),
    *(() if sys.platform == "win32" else ("Windows' certificate stores",)),
    *(
        ()
        if os.name != "nt"
        else (
            "Windows keeps a user's AppData to that user already",
            "Windows ends a program without asking it",
            "on Windows the app ends the whole process tree",
        )
    ),
}
FEWEST = 3700  # tests in the whole suite; raised now and then. Fewer: a file is not collected, or a list of cases is empty


def not_run(passed: int, skipped: list[str], everything: bool) -> list[str]:
    """What is wrong with a run on GitHub, whatever its tests say."""
    found = [f"skipped, and nobody said it may be here: {why}" for why in sorted(set(skipped) - ABSENT_ON_GITHUB)]
    if everything and passed < FEWEST:
        found.append(f"only {passed} tests were run, of {FEWEST} at least")
    return found


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    """On GitHub only, and once: by the process that hears of every test."""
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if not os.environ.get("GITHUB_ACTIONS") or hasattr(session.config, "workerinput") or reporter is None or exitstatus:
        return
    skipped = [str(report.longrepr[-1]).removeprefix("Skipped: ") for report in reporter.stats.get("skipped", [])]
    everything = not session.config.option.keyword and session.config.args in (["tests"], session.config.getini("testpaths"))
    wrong = not_run(len(reporter.stats.get("passed", [])), skipped, everything)
    for each in wrong:
        reporter.write_line(each, red=True)
    if wrong:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
