"""Why the sim cannot be read, as the window is told it: the bridge's `problem` and `status()`.

Nothing here reaches a real X-Plane: the Web API's answers and the WebSocket are fakes, and each connection
attempt runs once, on the test's own thread."""

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from websockets.exceptions import ConnectionClosed

from proatc import xpbridge
from proatc.xpbridge import DATAREFS, STALE_S, SimUnavailable, XPBridge, _Ref

V3 = {"api": {"versions": ["v1", "v2", "v3"]}, "x-plane": {"version": "12.4.0"}}


class _OneAttempt(threading.Event):
    """A stop flag that lets `_run` try once: it is not set until the wait after a failure, which ends the run."""

    def is_set(self) -> bool:
        return False

    def wait(self, timeout=None) -> bool:
        return True


def _answer(status: int, body, url: str = "http://localhost:8086/api/capabilities") -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("GET", url))


class _FakeClient:
    """httpx.Client for the dataref lookups: every name gets the same answer."""

    def __init__(self, status: int, body, lookups: list):
        self.status, self.body, self.lookups = status, body, lookups

    def __call__(self, *args, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None):
        self.lookups.append(params)
        return _answer(self.status, self.body, url)


class _FakeSocket:
    def __init__(self, messages: list):
        self.messages = list(messages)
        self.sent: list = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send(self, text):
        self.sent.append(json.loads(text))

    def recv(self, timeout=None):
        if not self.messages:
            raise ConnectionClosed(None, None)  # the sim went away
        return json.dumps(self.messages.pop(0))


@pytest.fixture
def sim(monkeypatch):
    """A fake Web API: set `caps` (or an exception), the lookups' answer and the socket's messages, then `attempt()`."""
    state = SimpleNamespace(caps=V3, caps_calls=0, lookup=(200, {"data": [{"id": 7, "value_type": "float"}]}),
                            lookups=[], connect=None, messages=[])  # fmt: skip

    def get(url, timeout=None):
        state.caps_calls += 1
        if isinstance(state.caps, BaseException):
            raise state.caps
        return state.caps if isinstance(state.caps, httpx.Response) else _answer(200, state.caps, url)

    def client(*args, **kwargs):
        return _FakeClient(*state.lookup, state.lookups)

    def connect(url, open_timeout=None):
        if state.connect is not None:
            raise state.connect
        return _FakeSocket(state.messages)

    monkeypatch.setattr(xpbridge.httpx, "get", get)
    monkeypatch.setattr(xpbridge.httpx, "Client", client)
    monkeypatch.setattr(xpbridge, "connect", connect)
    bridge = XPBridge()
    bridge._stop = _OneAttempt()

    def attempt():
        bridge._run()
        return bridge

    state.bridge, state.attempt = bridge, attempt
    return state


def test_a_sim_without_web_api_v3_is_named_as_too_old(sim):
    """Before, every lookup failed on a sim without v3, and the window said no flight was loaded."""
    sim.caps = {"api": {"versions": ["v1", "v2"]}, "x-plane": {"version": "12.1.4"}}
    bridge = sim.attempt()
    assert bridge.problem["kind"] == "version"
    assert bridge.problem["text"] == "X-Plane 12.1.4 is too old for Pro ATC: it needs X-Plane 12.4 or newer (Web API v3)."
    assert sim.lookups == []  # no dataref asked for
    assert bridge.status() == {"connected": False, "age_s": None, "stale": False, "problem": bridge.problem}
    sim.caps = {"api": {"versions": ["v1"]}}  # no version given
    assert sim.attempt().problem["text"].startswith("This X-Plane is too old for Pro ATC")


def test_capabilities_with_keys_missing_do_not_stop_the_lookup(sim):
    for caps in ({}, {"api": {}}, {"api": "v3"}, {"x-plane": {"version": "12.4.4"}}):
        sim.bridge._caps = None
        sim.caps = caps
        sim.bridge.check_version()  # does not raise: the lookup will tell
    sim.bridge._caps = None
    sim.caps = ["not", "an", "object"]
    assert sim.bridge.capabilities() == {}


def test_nothing_listening_is_refused(sim):
    sim.caps = httpx.ConnectError("[WinError 10061] No connection could be made")
    bridge = sim.attempt()
    assert bridge.problem == {"kind": "refused", "text": xpbridge.PROBLEMS["refused"]}
    assert "Settings > Network" in bridge.problem["text"]
    # The same from the WebSocket, once the lookups worked.
    sim.caps, sim.connect = V3, ConnectionRefusedError(10061, "refused")
    assert sim.attempt().problem["kind"] == "refused"


def test_proatc_check_hears_the_same_reason(sim):
    sim.caps = httpx.ConnectError("refused")
    with pytest.raises(SimUnavailable, match="not running, or its Web API is off") as failed:
        sim.bridge.capabilities()
    assert failed.value.kind == "refused"
    assert "12.1.1" not in str(failed.value)


def test_no_answer_in_time_is_a_timeout(sim):
    sim.caps = httpx.ConnectTimeout("timed out")
    assert sim.attempt().problem["kind"] == "timeout"
    sim.caps, sim.connect = V3, TimeoutError("timed out during opening handshake")
    assert sim.attempt().problem["kind"] == "timeout"


def test_an_empty_dataref_list_means_no_flight(sim):
    sim.lookup = (200, {"data": []})
    bridge = sim.attempt()
    assert bridge.problem == {"kind": "no_flight", "text": xpbridge.PROBLEMS["no_flight"]}
    assert len(bridge.missing) == len(DATAREFS)


def test_lookups_the_sim_turns_down_are_not_taken_for_no_flight(sim):
    sim.lookup = (404, {"error": "not found"})
    problem = sim.attempt().problem
    assert problem["kind"] == "other" and "HTTP 404" in problem["text"]


def test_something_else_on_the_port_is_not_taken_for_x_plane(sim):
    sim.caps = _answer(404, {"error": "no such page"})
    problem = sim.attempt().problem
    assert problem["kind"] == "other" and "not as X-Plane's Web API (HTTP 404)" in problem["text"]


def test_any_other_fault_keeps_its_text_short(sim):
    sim.connect = RuntimeError("boom " + "x" * 500 + "\nsecond line")
    problem = sim.attempt().problem
    assert problem["kind"] == "other"
    assert problem["text"].startswith("Could not read X-Plane: boom")
    assert "second line" not in problem["text"] and len(problem["text"]) < 200


def test_capabilities_are_asked_once_per_attempt(sim):
    sim.lookup = (200, {"data": []})
    with pytest.raises(SimUnavailable):
        sim.bridge.resolve()
    with pytest.raises(SimUnavailable):
        sim.bridge.resolve()
    assert sim.caps_calls == 1
    sim.attempt()  # fails, and forgets the answer: the sim may be another version after a restart
    sim.attempt()
    assert sim.caps_calls == 2
    assert sim.bridge._caps is None


def test_data_clears_the_problem_and_a_drop_after_it_is_lost(sim):
    sim.caps = httpx.ConnectError("refused")
    bridge = sim.attempt()
    assert bridge.problem["kind"] == "refused"
    sim.caps = V3
    sim.messages = [{"type": "dataref_update_values", "data": {"7": 142.0}}]
    seen = []
    handle = bridge._handle
    bridge._handle = lambda message: (handle(message), seen.append((bridge.problem, bridge.status())))
    bridge._run()  # one update, then the socket closes
    problem, status = seen[0]
    assert problem is None
    assert status["connected"] is True and status["problem"] is None and not status["stale"]
    assert 0 <= status["age_s"] < 1
    assert bridge.problem == {"kind": "lost", "text": xpbridge.PROBLEMS["lost"]}
    assert bridge.connected is False


def test_a_socket_that_closes_before_any_data_is_not_lost(sim):
    sim.messages = []
    assert sim.attempt().problem["kind"] == "other"


def test_no_data_for_longer_than_stale_s_is_stale(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(xpbridge, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=time.sleep))
    bridge = XPBridge()
    bridge._refs = {7: _Ref("ias_kt", 7, "float")}
    assert bridge.status() == {"connected": False, "age_s": None, "stale": False, "problem": None}
    bridge._handle({"type": "dataref_update_values", "data": {"7": 142.0}})
    assert bridge.status() == {"connected": True, "age_s": 0.0, "stale": False, "problem": None}
    clock[0] += STALE_S
    assert bridge.status()["stale"] is False
    clock[0] += 0.5
    assert bridge.status() == {"connected": True, "age_s": STALE_S + 0.5, "stale": True, "problem": None}
    assert bridge.connected is True  # `connected` keeps its meaning: the socket is still open
    bridge._handle({"type": "dataref_update_values", "data": {"7": 143.0}})
    assert bridge.status()["stale"] is False


def test_sim_unavailable_raised_elsewhere_keeps_working():
    error = SimUnavailable("X-Plane refused the change (403).")
    assert str(error) == "X-Plane refused the change (403)." and error.kind == "other"
    assert xpbridge.problem_of(SimUnavailable("x", kind="no_flight")) == {"kind": "no_flight", "text": "x"}
