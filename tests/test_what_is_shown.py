"""What the window shows is what is so, and when something is wrong it says which thing is.

The sim, its cockpit switches, a joystick and the settings are made up and changed at random; the same is worked out here a
second time in the plainest way, and the two must agree. Whatever goes wrong on the radio, it is free again afterwards."""

import itertools
import json
import random
import sys
import threading
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from websockets.exceptions import ConnectionClosed

from proatc import joystick, server, soundcheck, system_check, voice_loop, xpbridge
from proatc import phraseology as say
from proatc.config import EDITABLE, HOLDING, Config
from proatc.radiopower import OFF_FOR_S, ON_FOR_S, RadioPower
from proatc.server import build_state
from proatc.xpbridge import DATAREFS, PROBLEMS, STALE_S, SimUnavailable, XPBridge

from .hostile import NASTY
from .test_ifr import PLAN, at, world  # noqa: F401
from .test_radio_loop import FakeTts
from .whole_app import COMMANDS, PATIENCE_S, WholeApp, soon

# ---- the link to the sim -------------------------------------------------------------------------------------------------

UP = {"api": {"versions": ["v2", "v3"]}, "x-plane": {"version": "12.4.0"}}


class MadeUpSim:
    """An X-Plane that starts, loads, freezes and is closed as `days` says: one entry for each time it is called on."""

    def __init__(self, days: list[str], after) -> None:
        self.days, self.after, self.day, self.left = days, after, days[0], 0

    def is_set(self) -> bool:  # it stands for the bridge's stop flag too: when this is asked, a day begins or goes on
        return not self.days

    def wait(self, timeout=None) -> bool:
        self.after(self.day)
        self.days.pop(0)
        self.day = self.days[0] if self.days else ""
        return not self.days

    def set(self) -> None:
        self.days.clear()

    def answer(self, status: int, body: object) -> httpx.Response:
        return httpx.Response(status, json=body, request=httpx.Request("GET", "http://localhost:8086/api"))

    def capabilities(self, url, timeout=None):
        if self.day == "closed":
            raise httpx.ConnectError("refused")
        if self.day == "busy":
            raise httpx.ReadTimeout("slow")
        if self.day == "another program":
            return self.answer(404, {})
        return self.answer(200, {**UP, "api": {"versions": ["v1"]}} if self.day == "old" else UP)

    def __call__(self, *args, **more):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get(self, url, params=None):
        if self.day == "refuses":
            return self.answer(403, {})
        if self.day == "no flight":
            return self.answer(200, {"data": []})
        number = list(DATAREFS.values()).index(params["filter[name]"])
        return self.answer(200, {"data": [{"id": number, "value_type": "float"}]})

    def connect(self, url, open_timeout=None):
        if self.day == "no socket":
            raise ConnectionRefusedError("refused")
        self.left = 3
        return self

    def send(self, text):
        asked = json.loads(text)["params"]["datarefs"]
        assert {one["id"] for one in asked} == set(range(len(DATAREFS)))

    def recv(self, timeout=None):
        self.left -= 1
        if self.day == "silent" or not self.left:
            raise ConnectionClosed(None, None)
        return json.dumps({"type": "dataref_update_values", "data": {"0": 51.0, "1": self.left}})


WHY = {"closed": "refused", "busy": "timeout", "another program": "other", "old": "version", "refuses": "other",
       "no flight": "no_flight", "no socket": "refused", "flies": "lost"}  # fmt: skip


def test_the_window_says_why_there_is_no_sim_and_shows_nothing_of_the_one_before(monkeypatch):
    """The sim closed, loading, too old, another program in its place, flown and closed: in any order."""
    for seed in range(60):
        rng = random.Random(seed)
        days = [rng.choice([*WHY, "silent"]) for _ in range(12)]
        bridge = XPBridge()

        def looked(day: str, bridge=bridge) -> None:
            shown = bridge.status()
            assert not shown["connected"] and not shown["stale"] and not bridge.snapshot(), f"after {day}: {shown}"
            assert shown["problem"] and shown["problem"]["text"], f"{day}: no reason is given"
            if day in WHY:
                assert shown["problem"]["kind"] == WHY[day], f"the sim was {day}, and the window says {shown['problem']}"
            if shown["problem"]["kind"] in PROBLEMS:
                assert shown["problem"]["text"] == PROBLEMS[shown["problem"]["kind"]]

        sim = MadeUpSim(days, looked)
        handle = bridge._handle

        def handled(message: dict, bridge=bridge, handle=handle) -> None:
            handle(message)
            assert bridge.status()["connected"] and bridge.status()["problem"] is None, "data comes in, and a problem is shown"

        ticks = itertools.count(100)
        monkeypatch.setattr(xpbridge.time, "monotonic", lambda ticks=ticks: float(next(ticks)))
        monkeypatch.setattr(bridge, "_handle", handled)
        monkeypatch.setattr(bridge, "_stop", sim)
        monkeypatch.setattr(xpbridge.httpx, "get", sim.capabilities)
        monkeypatch.setattr(xpbridge.httpx, "Client", sim)
        monkeypatch.setattr(xpbridge, "connect", sim.connect)
        bridge._run()


def test_data_is_called_old_when_it_is_and_only_while_there_is_a_sim(monkeypatch):
    now, bridge = [100.0], XPBridge()
    monkeypatch.setattr(xpbridge.time, "monotonic", lambda: now[0])
    assert bridge.status()["age_s"] is None and not bridge.status()["stale"]
    bridge._refs = {1: xpbridge._Ref("lat", 1, "float")}
    bridge._handle({"type": "dataref_update_values", "data": {"1": 51.0}})
    for passed in (0, STALE_S - 0.1, STALE_S + 0.1, 500):
        now[0] = 100.0 + passed
        assert (bridge.status()["age_s"], bridge.status()["stale"]) == (round(passed, 1), passed > STALE_S)


def test_every_channel_a_pilot_may_ask_for_is_known_again_and_never_taken_for_its_neighbour():
    """All the channel names from 118.000 to 136.990, as a sim gives them back: its own name, or the 25 kHz one."""
    names = [khz for khz in range(118000, 136991, 5) if khz % 25 != 20]
    for khz in names:
        assert xpbridge.same_channel(khz, khz)
        if khz % 25 == 0:
            assert xpbridge.same_channel(khz, khz + 5) and xpbridge.same_channel(khz + 5, khz), "118.100 and 118.105 are one"
    for one, other in itertools.pairwise(names):
        if one % 25:  # .005 and .010 are two channels; so are .010 and .015, .015 and .025
            assert not xpbridge.same_channel(one, other) and not xpbridge.same_channel(other, one), (one, other)
    assert not xpbridge.same_channel(None, 118100) and not xpbridge.same_channel(118100, None)


# ---- the radios' power ------------------------------------------------------------------------------------------------------


def test_a_radio_is_silent_exactly_when_it_was_seen_on_and_is_off(tmp_path):
    """Three aircraft that report their switches or do not, flown one after the other, with the app closed in between."""
    for seed in range(120):
        rng, now = random.Random(seed), [0.0]
        path = tmp_path / f"{seed}.json"
        power = RadioPower(path, lambda now=now: now[0])
        shown: dict[str, set] = {}
        on: dict[str, float] = {}
        off: dict[str, float] = {}
        plane, last = "a", ""
        values = {"volts": 28.0, "com1": 1, "com2": 1}
        for _ in range(60):
            now[0] += rng.choice((0.5, 1, 3, 70))
            if rng.random() < 0.1:
                plane = rng.choice("abc")
            if rng.random() < 0.3:
                values[rng.choice(list(values))] = rng.choice((0, 1, 28.0, 0, None))
            if rng.random() < 0.1:
                power = RadioPower(path, lambda now=now: now[0])
                on, off = {}, {}
            if plane != last:
                on, off, last = {}, {}, plane
            moving = rng.random() < 0.2
            state = {"aircraft_file": f"Aircraft/{plane}.acf", "bus_volts": [values["volts"], 0.0], "com1_power": values["com1"],
                     "com2_power": values["com2"], "groundspeed_ms": 60.0 if moving else 0.0}  # fmt: skip
            live = {"volts": (values["volts"] or 0) >= 5, "com1": values["com1"], "com2": values["com2"]}
            seen, dead = shown.setdefault(plane, set()), set()
            for name, value in live.items():
                if name != "volts" and value is None:
                    on.pop(name, None), off.pop(name, None)
                elif value:
                    off.pop(name, None)
                    if now[0] - on.setdefault(name, now[0]) >= ON_FOR_S:
                        seen.add(name)
                else:
                    on.pop(name, None)
                    if name in seen and now[0] - off.setdefault(name, now[0]) >= OFF_FOR_S:
                        dead.add(name)
            want = [number for number in (1, 2) if {"volts", f"com{number}"} & dead]
            want = [] if len(want) == 2 and moving else want
            assert power.off(state) == want, f"seen on: {seen}, dead: {dead}, moving: {moving}"


# ---- this computer ------------------------------------------------------------------------------------------------------------


def test_what_fails_on_this_computer_is_named_with_what_to_do_and_what_works_is_not():
    """Every system, permission and set of sound devices."""

    def devices(outs: int, ins: int, breaks: bool):
        def query(kind=None):
            if kind and breaks:
                raise ValueError("no default device")
            both = [{"name": f"Speaker {n}", "max_output_channels": 2, "max_input_channels": 0} for n in range(outs)]
            both += [{"name": f"Mic {n}", "max_input_channels": 1, "max_output_channels": 0} for n in range(ins)]
            return both[0 if kind == "output" else -1] if kind else both

        return lambda: SimpleNamespace(query_devices=query)

    def broken():
        raise OSError("PortAudio library not found")

    for system, listening, access, env, outs, ins, breaks in itertools.product(
        ("win32", "darwin", "linux"), (True, False, None), ("granted", "denied", "unknown"),
        ({"DISPLAY": ":0"}, {"WAYLAND_DISPLAY": "wayland-0"}, {}), (0, 2), (0, 1), (True, False),
    ):  # fmt: skip
        found = system_check.this_computer(listening, system, env, lambda access=access: access, devices(outs, ins, breaks))
        checks = {check["id"]: check for check in found}
        assert len(checks) == len(found) == 4
        assert checks["speakers"]["ok"] == bool(outs) and checks["microphone"]["ok"] == bool(ins)
        assert not outs or "Speaker 0" in checks["speakers"]["text"]
        assert not ins or "Mic 0" in checks["microphone"]["text"]
        heard = {
            "win32": True,
            "darwin": {"granted": True, "denied": False, "unknown": None}[access],
            "linux": env == {"DISPLAY": ":0"},
        }
        assert checks["keyboard"]["ok"] == (False if listening is False else heard[system]), (system, listening, access, env)
        for check in found:
            assert check["text"] and bool(check["fix"]) == (check["ok"] is not True), check
        told = system_check.startup_notes(found, system)
        assert len(told) == (0 if system == "win32" else sum(check["ok"] is False for check in found))
    nothing = {check["id"]: check for check in system_check.sound("linux", broken)}
    assert [nothing[key]["ok"] for key in ("sound_library", "speakers", "microphone")] == [False, None, None]
    assert "PortAudio library not found" in nothing["sound_library"]["text"]
    assert [system_check.joystick(names, error)["ok"] for names, error in ((["Yoke"], ""), ([], ""), (["Yoke"], "gone"))] == [
        True, None, False,
    ]  # fmt: skip


# ---- the joystick ----------------------------------------------------------------------------------------------------------------


class Sticks:
    """pygame with joysticks that are plugged in and pulled out, their buttons pressed and let go. It is the reader's pause
    too: each time the reader waits, something happens."""

    def __init__(self, happens) -> None:
        self.plugged: dict[str, list[bool]] = {"Yoke": [False] * 4, "Throttle": [False] * 3}
        self.happens = happens
        self.display = self.event = SimpleNamespace(init=lambda: None, pump=lambda: None)
        self.joystick = SimpleNamespace(init=lambda: None, get_count=lambda: len(self.plugged), Joystick=self.stick)

    def stick(self, index: int) -> SimpleNamespace:
        name = list(self.plugged)[index]
        return SimpleNamespace(get_name=lambda: name, get_numbuttons=lambda: len(self.plugged[name]),
                               get_button=lambda number: self.plugged[name][number])  # fmt: skip

    def wait(self, timeout) -> bool:
        return self.happens()


def test_a_button_does_what_it_is_for_when_it_goes_down_and_not_because_it_is_down(monkeypatch):
    """The talk button is down as long as it is held; a hotkey's button counts once; and what is asked for in the settings is
    the next button that goes down, never a switch that is on already."""
    for seed in range(120):
        with monkeypatch.context() as patched:
            buttons_pressed(random.Random(seed), patched)


def buttons_pressed(rng: random.Random, monkeypatch) -> None:
    now = [0.0]
    steps: list[str] = []
    talk: list[bool] = []
    pressed: list[tuple] = []
    captured: list[tuple] = []
    want_pressed: list[tuple] = []
    want_captured: list[tuple] = []
    asked = False
    reader = joystick.JoystickButtons(talk.append, "Yoke", rng.choice((0, 1)))
    hot = {("Yoke", 2), ("Throttle", 1)}
    reader.watch(lambda: hot, lambda device, number: pressed.append((device, number)))
    watched_up: set[tuple] = set()

    def happens() -> bool:
        nonlocal asked
        now[0] += 0.02
        if not steps:
            steps.append("begins")  # it has not looked yet
            return False
        yoke, throttle = sticks.plugged["Yoke"], sticks.plugged["Throttle"]
        if steps:
            assert (talk[-1] if talk else False) == bool(yoke[reader.button]), f"the talk button: {steps[-6:]}"
            assert pressed == want_pressed, f"a hotkey: {steps[-6:]}"
            assert captured == want_captured, f"the button asked for: {steps[-6:]}"
        down = {(name, n) for name, held in (("Yoke", yoke), ("Throttle", throttle)) for n, is_down in enumerate(held) if is_down}
        every = {("Yoke", n) for n in range(4)} | {("Throttle", n) for n in range(3)}
        watched_up.clear()
        watched_up.update((every if asked else hot) - down)
        if rng.random() < 0.15 and not asked:
            reader.capture(lambda device, number: captured.append((device, number)))
            asked = True
            steps.append("asked for a button")
            return len(steps) > 60  # it looks once at what is down already
        name, number = rng.choice(sorted(every))
        held = sticks.plugged[name]
        held[number] = not held[number]
        steps.append(f"{name} {number} {'down' if held[number] else 'up'}")
        if held[number] and (name, number) in watched_up:
            if asked:
                want_captured.append((name, number))
                asked = False
            else:
                want_pressed.append((name, number))
        return len(steps) > 60

    sticks = Sticks(happens)
    monkeypatch.setitem(sys.modules, "pygame", sticks)
    monkeypatch.setattr(joystick.time, "monotonic", lambda: now[0])
    reader._halt = sticks  # type: ignore[assignment]
    now[0] = 100.0
    reader.run()
    assert all(one != other for one, other in itertools.pairwise(talk))
    assert sorted(reader.names) == ["Throttle", "Yoke"] and not reader.error


# ---- the state the window draws ---------------------------------------------------------------------------------------------------


@pytest.fixture
def app(tmp_path, monkeypatch, world):  # noqa: F811
    made = WholeApp(tmp_path, monkeypatch, world)
    yield made
    made.close()


def some_moment(rng: random.Random) -> dict:
    """The sim's state somewhere on or above the two airports, with any radios."""
    ground = rng.random() < 0.4
    lon = rng.choice((-1.0, 0.5, 5.35)) + rng.uniform(-0.01, 0.01)
    feet = 300 if ground else rng.choice((900, 3000, 13000, 34000))
    frequencies = (118100, 121700, 125500, 128800, 119100, 124300, 127500, 132100, 128600, 118105, 121500, None)
    state = {
        **at(51.0, lon, feet, on_ground=ground), "com1_khz": rng.choice(frequencies), "com2_khz": rng.choice(frequencies),
        "com_selection": rng.choice((6, 7)), "com1_listen": rng.choice((0, 1)), "com2_listen": rng.choice((0, 1)),
        "com1_volume": rng.choice((0.0, 1.0)), "com2_volume": rng.choice((0.0, 1.0)), "zulu_seconds": 43200.0,
        "radios_off": rng.choice(([], [], [], [1], [2], [1, 2])), "paused": rng.choice((0, 1)), "ias_kt": 200.0, "vs_fpm": 0.0,
        "wx_wind_dir_true": 270, "wx_wind_kt": 10, "wx_qnh_pa": 101320.0,
    }  # fmt: skip
    return {key: value for key, value in state.items() if value is not None}


def test_the_window_shows_the_radios_and_the_flight_as_they_are(app):
    session, db = app.session, app.session.db
    session.bridge.status = lambda: {"connected": session.bridge.connected}
    for seed in range(400):
        rng = random.Random(seed)
        raw = some_moment(rng)
        session.engine.flight.plan = replace(PLAN, callsign=rng.choice((None, "WLD451", "CIRRUS 4GR")))
        if rng.random() < 0.3:
            raw["callsign"] = "OCN77"  # given in the app
        session.bridge.state, session.bridge.connected = raw, rng.random() < 0.95
        session.config.atc.second_radio, session.config.sim.allow_tuning = rng.random() < 0.5, rng.random() < 0.5
        session.engine.flight.next_frequency = rng.choice((None, "132.100", "118.105", "124.300"))
        failed: list = []
        shown = build_state(session, db, failed)
        assert not failed, failed
        assert shown["status"]["sim"] == session.bridge.connected
        if not session.bridge.connected:
            left = [key for key in ("aircraft", "radio", "airport", "flight", "map", "traffic", "centre") if shown[key]]
            assert not left and not shown["suggestions"], f"there is no sim, and the window shows {left}"
            continue
        mine, other = (2, 1) if raw["com_selection"] == 7 else (1, 2)
        off, tuned = raw["radios_off"], raw.get(f"com{mine}_khz")
        assert shown["radio"]["off"] == (mine if mine in off else None)
        assert shown["radio"]["mhz"] == (f"{tuned / 1000:.3f}" if tuned and mine not in off else None)
        station = shown["radio"]["station"]
        assert not (mine in off and station), "a radio without power hears somebody"
        second, listened = shown["radio"].get("second"), raw.get(f"com{other}_khz")
        assert bool(second) == bool(listened)
        if second:
            on = raw[f"com{other}_listen"] and raw[f"com{other}_volume"] and other not in off and session.config.atc.second_radio
            assert (second["radio"], second["mhz"], bool(second["listening"])) == (other, f"{listened / 1000:.3f}", bool(on))
        assert shown["status"]["can_tune"] == session.config.sim.allow_tuning
        if station is None or station["kind"] == "atis":
            assert not shown["suggestions"], "calls are offered to a frequency where nobody listens"
        else:
            assert shown["suggestions"], f"nothing can be said to {station}"
        if shown["airport"] and tuned:
            heard = {f["mhz"] for f in shown["airport"]["frequencies"] if f["tuned"]}
            assert heard <= {f"{tuned / 1000:.3f}", f"{(tuned - 5) / 1000:.3f}"} and not (heard and mine in off), heard
        if raw["on_ground"]:
            near = "EGXX" if raw["lon"] < 0 else "LFXX" if raw["lon"] > 5 else None
            assert near is None or shown["airport"]["ident"] == near, "on the ground, another airport is shown"
        called = session.engine._callsign(raw)
        written = shown["aircraft"]["callsign"]
        assert (say.filed_callsign(written) or say.spoken_callsign(written)) == called, (
            "the window has another callsign than the controllers"
        )
        next_one = session.engine.flight.next_frequency
        there = bool(next_one and tuned and mine not in off and xpbridge.same_channel(round(float(next_one) * 1000), tuned))
        assert ("next_frequency" in shown["flight"] and bool(shown["flight"]["next_frequency"])) == bool(next_one and not there)
        assert shown["aircraft"]["on_ground"] == bool(raw["on_ground"]) and shown["status"]["xplane"]["paused"] == bool(
            raw["paused"]
        )


def test_one_part_of_the_window_that_fails_leaves_the_others(app, monkeypatch):
    """Each part in turn: the rest is as it was, and the part is named once."""
    session = app.session
    session.bridge.state = some_moment(random.Random(4))
    whole = build_state(session, session.db, [])
    parts: list[str] = []
    really = server._part

    def spy(failed, name, make, default=None):
        parts.append(name)
        return really(failed, name, make, default)

    monkeypatch.setattr(server, "_part", spy)
    build_state(session, session.db, [])
    assert len(parts) >= 10

    for broken in parts:

        def fails(failed, name, make, default=None, broken=broken):
            def breaks():
                raise RuntimeError("something nobody thought of")

            return really(failed, name, breaks if name == broken else make, default)

        monkeypatch.setattr(server, "_part", fails)
        failed: list = []
        shown = build_state(session, session.db, failed)
        assert broken in {name for name, _ in failed}, f"{broken} failed, and nobody is told"
        lost = {key for key in whole if whole[key] and not shown[key]}
        assert len(lost) <= (3 if broken == "aircraft and radio" else 2 if broken == "airport" else 1), (
            f"{broken} took {lost} along"
        )
        json.dumps(shown)


# ---- after anything goes wrong ------------------------------------------------------------------------------------------------------


class Jobs(voice_loop.queue.Queue):
    def get(self, *args, **more):
        job = super().get(*args, **more)
        if job is None:
            raise KeyboardInterrupt
        return job


def test_the_radio_is_free_again_after_whatever_went_wrong(app, monkeypatch):
    """The voices, the speakers, the model, the rules engine and the sim fail in turn, in the middle of any call: each
    clicked button comes back, nobody is left talking, and the next call is made."""
    session, told = app.session, []
    monkeypatch.setattr(session, "_sink", told.append)
    session.tts, session.jobs = FakeTts(), Jobs()
    session.second_radio.hold = threading.Event()
    session.tts.engine_name, session.tts.voices = "kokoro", list
    session.config.atc.copilot = "off"
    parts = [(session.tts, "speak"), (session.engine, "handle"), (session.engine, "suggestions"), (session.bridge, "snapshot"),
             (voice_loop, "current_station"), (voice_loop, "review"), (soundcheck, "run"), (session.log, "record")]  # fmt: skip
    asks = [
        lambda: session.submit("Radio check", None),
        lambda: session.submit("Radio check", server.to_intent({"intent": "radio_check"}), "Radio check"),
        lambda: session.ask("explain"), lambda: session.ask("what_next"), lambda: session.ask("debrief"),
        lambda: session.start_sound_check(),
    ]  # fmt: skip

    def over() -> bool:
        session.answer_sound_check(None)  # it asks whether that was heard, and is stopped
        return not session._checking and not session._clicked and session.jobs.empty() and not session.busy.is_set()

    radio = threading.Thread(target=session.run_forever, daemon=True)
    radio.start()
    try:
        for seed in range(90):
            rng = random.Random(seed)
            session.bridge.state = {**some_moment(rng), "com1_khz": 118100, "radios_off": []}
            thing, name = parts[seed % len(parts)]
            error = rng.choice((OSError, ValueError, RuntimeError, KeyError))
            with monkeypatch.context() as broken:

                def fails(*args, error=error, **more):
                    raise error("made up")

                broken.setattr(thing, name, fails)
                for ask in rng.sample(asks, 3):
                    ask_failed = None
                    try:
                        ask()
                    except (OSError, ValueError, RuntimeError, KeyError) as told_so:
                        ask_failed = told_so  # told to whoever asked
                    assert ask_failed is None or name == "snapshot"
                assert soon(over), f"a button waits for ever: {name}, {told[-3:]}"
                assert radio.is_alive(), "the radio has stopped"
        calls = [event["labels"] for event in told if event["type"] == "calling"]
        assert calls and calls[-1] == []
        assert not session.second_radio.hold.is_set(), "the second radio is silent for ever"
        del told[:]
        session.bridge.state = {**some_moment(random.Random(1)), **at(51.0, -1.0, 300, on_ground=True), "com1_khz": 118100,
                                "com_selection": 6, "radios_off": []}  # fmt: skip
        session.submit("Radio check", server.to_intent({"intent": "radio_check"}), "Radio check")
        assert soon(lambda: any(event["type"] == "atc" for event in told)), f"nobody answers any more: {told}"
    finally:
        session.jobs.put(None)
        radio.join(PATIENCE_S)


# ---- a setting changed in flight ----------------------------------------------------------------------------------------------------


class Part:
    """A part of the session that keeps what it is told."""

    def __init__(self, **has) -> None:
        self.__dict__.update(device=None, name="", **has)

    def choose(self, name) -> None:
        self.name = name

    def bind(self, device, button) -> None:
        self.bound = (device, button)

    def set_key(self, key) -> None:
        self.key = key

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *args, **more: None


def test_a_setting_changed_in_flight_reaches_the_part_it_is_for(app, monkeypatch):
    """Any settings in any order: each part ends with the last value it was given, and with no other."""
    session = app.session
    monkeypatch.setattr(voice_loop, "RealAtis", lambda: "the real ATIS")
    monkeypatch.setattr(session, "_use_voice_engine", lambda name: setattr(session.tts, "engine_name", name))
    monkeypatch.setattr(session, "use_real_traffic", lambda on: setattr(session, "traffic_is", on))
    monkeypatch.setattr(session, "watch_runways", lambda: None)
    answers = [False]
    session.datalink = SimpleNamespace(link="the link", use=lambda on: answers.__setitem__(0, on) or on, status=dict)
    session.broadcaster, session.recorder, session.player = Part(), Part(), Part()
    session.second_radio, session.joystick, session.ptt = Part(player=Part()), Part(names=[]), Part()
    session.bridge.power = SimpleNamespace(enabled=True)
    session.engine.real_atis = None
    session.sim_atis = SimpleNamespace(enabled=True)
    parts = {
        ("audio", "input_name"): ((None, "Headset", "Webcam"), lambda: session.recorder.name),
        ("audio", "input_device"): ((None, 3, 4), lambda: session.recorder.device),
        ("audio", "output_name"): ((None, "Headset", "Speakers"), lambda: session.player.name),
        ("audio", "output_device"): ((None, 5, 6), lambda: session.second_radio.player.device),
        ("ptt", "key"): (("f13", "v", "none"), lambda: session.ptt.key),
        ("ptt", "joystick"): ((None, "Yoke"), lambda: session.joystick.bound[0]),
        ("ptt", "joystick_button"): ((None, 0, 7), lambda: session.joystick.bound[1]),
        ("atc", "holding"): (HOLDING, lambda: session.engine.holding),
        ("atc", "traffic"): ((True, False), lambda: session.engine.traffic_enabled),
        ("atc", "radio_power"): ((True, False), lambda: session.bridge.power.enabled),
        ("atc", "real_atis"): ((True, False), lambda: session.engine.real_atis is not None),
        ("atc", "real_traffic"): ((True, False), lambda: session.traffic_is),
        ("atc", "datalink"): ((True, False), lambda: answers[0] and session.broadcaster.datalink == "the link"),
        ("sim", "quiet_atis"): ((True, False), lambda: session.sim_atis.enabled),
        ("tts", "engine"): (("kokoro", "phonon"), lambda: session.tts.engine_name),
    }
    parts = {place: how for place, how in parts.items() if place[1] in EDITABLE[place[0]]}
    assert len(parts) >= 13
    rng, given = random.Random(2), {}
    for _ in range(100):
        changes: dict = {}
        for place in rng.sample(list(parts), rng.randint(1, 4)):
            changes.setdefault(place[0], {})[place[1]] = given[place] = rng.choice(parts[place][0])
        session.apply_settings(changes)
        for place, value in given.items():
            assert parts[place][1]() == value, f"{'.'.join(place)} was set to {value}, and its part has {parts[place][1]()}"


def test_a_talk_key_is_asked_for_once_and_nothing_changes_unless_one_is_given(app, monkeypatch):
    """Escape, no key at all, a key that is somebody's hotkey, a joystick button, two keys at once."""
    from pynput import keyboard

    session, told = app.session, []
    monkeypatch.setattr(session, "_sink", told.append)
    listeners: list = []

    class Listener:
        def __init__(self, on_press):
            self.press, self.stopped = on_press, False
            listeners.append(self)

        def start(self):
            pass

        def stop(self):
            self.stopped = True

    timers: list = []
    monkeypatch.setattr(keyboard, "Listener", Listener)
    monkeypatch.setattr(
        voice_loop.threading, "Timer", lambda seconds, then: timers.append(then) or SimpleNamespace(start=lambda: None)
    )
    buttons: list = []
    session.joystick = SimpleNamespace(names=[], capture=buttons.append, cancel_capture=lambda: buttons.append(None), stop=lambda: None,
                                       bind=lambda *args: None)  # fmt: skip
    session.apply_settings({"hotkeys": {"keys": [{"action": "what_next", "on": "key::f9", "label": "F9"}]}})
    rng, talk = random.Random(6), (session.config.ptt.key, session.config.ptt.joystick)
    for _ in range(80):
        del told[:]
        session.capture_ptt()
        session.capture_ptt()  # clicked twice
        assert session.capturing and buttons[-1] is not None
        what = rng.choice(("esc", "nothing", "a key", "a hotkey", "a button"))
        if what == "nothing":
            timers[-1]()
        elif what == "a button":
            buttons[-1]("Yoke", 3)
            talk = (talk[0], "Yoke")
        else:
            key = {"esc": keyboard.Key.esc, "a hotkey": keyboard.Key.f9}.get(what) or rng.choice(
                (keyboard.Key.f13, keyboard.KeyCode(char="v"))
            )
            listeners[-1].press(key)
            if what == "a key":
                talk = (key.char if isinstance(key, keyboard.KeyCode) else key.name, talk[1])
            listeners[-1].press(keyboard.Key.f14)  # one more, too late
        assert not session.capturing and listeners[-1].stopped and buttons[-1] is None, f"after {what} it still listens"
        assert (session.config.ptt.key, session.config.ptt.joystick) == talk, f"{what} gave {session.config.ptt}"
        assert [event["active"] for event in told if event["type"] == "capture"] == [True, False]
        assert ("error" in {event["type"] for event in told}) == (what == "a hotkey")


# ---- a command that cannot be carried out ---------------------------------------------------------------------------------------------


def test_whoever_asks_for_what_cannot_be_done_is_told_why(app, monkeypatch):
    """Each refusal names its own reason: the same sentence for two causes sends the user to the wrong place."""
    session = app.session
    session.config.sim.allow_tuning = False
    with pytest.raises(SimUnavailable) as off:
        session.tune("132.100")
    session.config.sim.allow_tuning = True
    with pytest.raises(SimUnavailable) as wrong:
        session.tune("140.000")
    session.bridge.takes = False
    monkeypatch.setattr(voice_loop, "TUNE_WAIT_S", 0.01)
    with pytest.raises(SimUnavailable) as refused:
        session.tune("132.100")
    assert len({str(off.value), str(wrong.value), str(refused.value)}) == 3
    for nasty in (*NASTY, "118.1.0", "nan"):
        if isinstance(nasty, (str, float)):
            with pytest.raises((SimUnavailable, ValueError)):
                session.tune(nasty)
    reasons = {soundcheck.refusal(*case) for case in ((True, {"on_ground": True}, False, True), (True, {"on_ground": True}, True, False),
                                                     (True, {"on_ground": False}, False, False))}  # fmt: skip
    assert len(reasons) == 3 and None not in reasons
    assert soundcheck.refusal(False, {}, False) is None and soundcheck.refusal(True, {"on_ground": 1}, False) is None
    assert set(COMMANDS) and Config().sim.allow_tuning is not None
