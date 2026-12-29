"""X-Plane's own ATIS is silent while Pro ATC runs, and is on again afterwards, however Pro ATC ended."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import httpx
import pytest
from websockets.sync.server import serve

from proatc import leaving, simatis, voice_loop
from proatc.config import Config
from proatc.simatis import SimAtis

from .test_ifr import world  # noqa: F401  (a fixture)
from .whole_app import PATIENCE_S, WholeApp, soon
from .xplane import XPlane


@pytest.fixture
def sim():
    sims: list = []

    def make(**values) -> XPlane:
        sims.append(XPlane(**values))
        return sims[-1]

    yield make
    for one in sims:
        one.close()


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Pro ATC's part of it, started as the session starts it."""
    monkeypatch.setattr(simatis, "LOOK_EVERY_S", 0.02)
    parts: list = []

    def make(sim: XPlane, enabled: bool = True) -> SimAtis:
        atis = SimAtis(sim.bridge(), tmp_path / "data" / "sim-atis-off", enabled)
        atis.start()
        parts.append(atis)
        return atis

    yield make
    for atis in parts:
        atis._halt.set()
        atis.bridge.stop()


def crash(atis: SimAtis) -> None:
    """It is gone, and has put nothing back."""
    atis._halt.set()
    atis.join(PATIENCE_S)
    atis.bridge.stop()


def looked(atis: SimAtis, times: int = 5) -> None:
    """Come back when it has had the time to do something, had it wanted to."""
    assert soon(lambda: "sim_atis" in atis.bridge.snapshot())
    for _ in range(times):
        atis.look()


def test_the_sims_atis_is_off_while_pro_atc_runs_and_on_again_after(sim, start):
    xplane = sim()
    atis = start(xplane)
    assert soon(lambda: xplane.values["sim_atis"] == 0)
    atis.close()
    assert xplane.values["sim_atis"] == 1 and not atis._note.exists()
    atis.look()  # a look that was still to come changes nothing
    assert xplane.values["sim_atis"] == 1
    assert {key for key, _ in xplane.written} == {"sim_atis"}


def test_one_that_was_off_already_is_left_off(sim, start):
    xplane = sim(sim_atis=0)
    atis = start(xplane)
    looked(atis)
    atis.close()
    assert xplane.written == []


def test_a_sim_without_the_switch_is_left_alone(sim, start):
    xplane = sim()
    del xplane.values["sim_atis"]
    atis = start(xplane)
    assert soon(lambda: atis.bridge.connected)
    atis.look()
    atis.close()
    assert xplane.written == []


def test_it_is_put_off_again_when_the_sim_has_it_on_again(sim, start):
    xplane = sim()
    start(xplane)
    assert soon(lambda: xplane.values["sim_atis"] == 0)
    xplane.values["sim_atis"] = 1  # another flight loaded, or another plugin
    assert soon(lambda: xplane.values["sim_atis"] == 0)


def test_after_a_crash_the_next_one_puts_it_back(sim, start):
    xplane = sim()
    first = start(xplane)
    assert soon(lambda: xplane.values["sim_atis"] == 0)
    crash(first)
    assert xplane.values["sim_atis"] == 0
    second = start(xplane)
    looked(second)
    second.close()
    assert xplane.values["sim_atis"] == 1 and not second._note.exists()


def test_the_setting_switches_it_in_flight(sim, start):
    xplane = sim()
    atis = start(xplane, enabled=False)
    looked(atis)
    assert xplane.written == []
    for on, value in ((True, 0), (False, 1), (True, 0), (False, 1)):
        atis.enabled = on
        assert soon(lambda value=value: xplane.values["sim_atis"] == value)
        assert soon(lambda value=value: atis.bridge.snapshot()["sim_atis"] == value)


def test_a_sim_that_refuses_or_has_gone_stops_nothing(sim, start, caplog):
    xplane = sim()
    xplane.refuses = True
    atis = start(xplane)
    looked(atis)
    assert atis.is_alive() and xplane.values["sim_atis"] == 1
    assert len([line for line in caplog.records if "could not be switched" in line.message]) == 1
    xplane.refuses = False
    assert soon(lambda: xplane.values["sim_atis"] == 0)
    xplane.close()
    atis.close()


def test_checking_the_sim_changes_nothing_in_it(sim):
    """`proatc check` reads with the same bridge."""
    xplane = sim()
    bridge = xplane.bridge()
    assert bridge.wait_for_data(PATIENCE_S)
    bridge.stop()
    assert xplane.written == []


# ---- the session, and how the app ends it -------------------------------------------------------------------------------


def test_a_session_that_never_got_ready_puts_it_back_too(sim, start):
    xplane = sim()
    session = voice_loop.Session(Config())
    session.sim_atis = start(xplane)
    assert soon(lambda: xplane.values["sim_atis"] == 0)
    assert not session.ready
    session.close()
    assert xplane.values["sim_atis"] == 1


@pytest.fixture
def asked(tmp_path, monkeypatch, world):  # noqa: F811
    """The whole app, listening as it does on the computer. What `get(path)` answers, and whether the engine ended."""
    app = WholeApp(tmp_path / "app", monkeypatch, world)
    ended = threading.Event()
    monkeypatch.setattr(leaving, "leave", lambda close: (close(), ended.set()))
    listener = serve(app.app._handle, "127.0.0.1", 0, process_request=app.app._asked_to_leave)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
    here = f"http://127.0.0.1:{listener.socket.getsockname()[1]}"
    there = f"http://127.0.0.1:{app.port}"
    yield SimpleNamespace(
        app=app, ended=ended, here=lambda path: httpx.get(here + path), there=lambda path: httpx.get(there + path)
    )
    listener.shutdown()
    app.close()


def test_the_app_asks_the_engine_to_leave(asked, sim, start):
    xplane = sim()
    asked.app.session.sim_atis = start(xplane)
    assert soon(lambda: xplane.values["sim_atis"] == 0)
    assert asked.here("/leave?token=app-token").status_code == 200
    assert asked.ended.wait(PATIENCE_S)
    assert xplane.values["sim_atis"] == 1


def test_nobody_else_can(asked):
    for path in ("/leave", "/leave?token=", "/leave?token=wrong"):
        assert asked.here(path).status_code == 403
    device = asked.app.pair()
    assert asked.here(f"/leave?token={device}").status_code == 403
    for token in (device, "app-token"):  # and not from another device, whatever it has
        assert asked.there(f"/leave?token={token}").status_code == 404
    assert not asked.ended.is_set()
