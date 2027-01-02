"""Everything that comes from outside: the web's services, the sim, the language model, the aircraft's datalink, the window
and phones, and files on the disk.

`WAYS` has every way in, each with an example of what comes as it should. All of them get the same treatment: one place in
the example spoiled (tests/hostile.py), some hundreds of times. Whatever comes, the answer is there in a moment, nothing is
raised but what the way says it may raise, no number is nan or endless, and in a list the good ones are kept beside the
bad one. `READ_BY` says which way each function that reads something belongs to: a function that begins to read is in
none, and a test says so.
"""

from __future__ import annotations

import ast
import builtins
import gc
import gzip
import io
import json
import os
import pickle
import random
import re
import socket
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

import proatc
from proatc import (
    airspace,
    airways,
    builtin,
    cache,
    centers,
    datalink,
    datis,
    faacharts,
    flightlog,
    flightplan,
    flightreview,
    health,
    llm,
    metar,
    navfix,
    phrasing,
    radiopower,
    realtraffic,
    replay,
    report,
    resolver,
    server,
    soundcheck,
    stt,
    tts,
    xpbridge,
)
from proatc import config as config_module
from proatc import phraseology as say
from proatc.airframes import LIVERY, Airframes
from proatc.centers import CenterIndex
from proatc.config import Config, Llm
from proatc.engine import Engine
from proatc.flightplan import PlanError
from proatc.intents import Intent, parse_json
from proatc.navdata import AirportDB, build_index, distance_nm
from proatc.outside import read_json
from proatc.ptt import PushToTalk
from proatc.xpbridge import DATAREFS, SimUnavailable, XPBridge

from . import test_datalink
from .hostile import NASTY, damaged, not_numbers, spoiled
from .test_datalink import SHIP, cruising, logon, made_link
from .test_datalink import send as by_datalink
from .test_ifr import ISSUE, at, world  # noqa: F401  (a fixture)
from .test_party_line import EAST_27, Frequency, real
from .test_realism import make
from .whole_app import COMMANDS, FLYING, WholeApp, no_network, send

SOURCE = Path(proatc.__file__).parent


@pytest.fixture(autouse=True)
def a_folder_of_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    for name in ("OPENROUTER_API_KEY", "SIMBRIEF_USER", "ADSBLOL_KEY"):
        monkeypatch.delenv(name, raising=False)


# ---- the ways in ---------------------------------------------------------------------------------------------------


@dataclass
class Way:
    sample: Any  # what comes, as it should be
    take: Callable[[str], Any]  # what the engine does with its text
    raises: tuple = ()  # what whoever calls it is ready for
    kept: Callable[[Any], set] | None = None  # which of the records in it came through
    numbers: bool = True  # whether it reads the numbers itself; False: it hands on what it was given


def from_the_web(ask: Callable) -> Callable[[str], Any]:
    """`ask`, with this as what the web answers."""

    def take(text: str) -> Any:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(realtraffic, "_addresses", lambda: [None])
            no_network(patch, lambda request: httpx.Response(200, content=text.encode("utf-8", "surrogatepass"), request=request))
            return ask()

    return take


def from_a_file(name: str, read: Callable[[Path], Any]) -> Callable[[str], Any]:
    def take(text: str) -> Any:
        path = config_module.PROJECT_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8", "surrogatepass"))
        return read(path)

    return take


def callsigns_kept(path: Path) -> dict[str, str]:
    known = Airframes(XPBridge(), path, lambda callsign: None)
    known.name_of = "Aircraft/a.acf | liveries/Blue"
    return {known.name_of: known.callsign()}


def controller() -> llm.Controller:
    return llm.Controller(Llm(), "sk-or-made-up")


def said_by_the_model(use: Callable) -> Callable[[str], Any]:
    return lambda text: use(lambda *args, **more: text)


def the_sim_says(text: str) -> dict:
    bridge = XPBridge()
    bridge._refs = {n: xpbridge._Ref(key, n, "float") for n, key in enumerate(DATAREFS)}
    bridge._handle(json.loads(text))
    return dict(bridge.snapshot())


def the_sims_web_api(text: str) -> Any:
    bridge = XPBridge()

    def ask() -> dict:
        bridge.capabilities()
        bridge.check_version()
        return dict(bridge.read_once())

    return from_the_web(ask)(text)


def journals(path: Path) -> Any:
    """All that reads a journal."""
    entries = report.journal_copy(path, True, ["secret"])
    report.journal_copy(path, False, [])
    flightlog.has_flight(path)
    flightreview.flights(path.parent)
    events = replay.load(path)["events"]
    return [entries.count("\n"), health.check(events), flightreview.review(events), flightreview.summary(events)]


def recording(path: Path) -> Any:
    feed = realtraffic.Recording(path, clock=lambda: 0.0)
    return feed.centre, feed.fetch(51.0, 0.0, 40).aircraft


def settings(path: Path) -> Any:
    config_module.load_settings()
    config = config_module.load_config()
    PushToTalk(config.ptt.key)
    return vars(config)


ONE = {"hex": "4ca001", "type": "adsb_icao", "flight": "BAW123 ", "r": "G-ABCD", "t": "A320", "alt_baro": 9000, "alt_geom": 9300,
       "gs": 250.0, "track": 90.0, "baro_rate": -500, "lat": 51.1, "lon": 0.1, "seen_pos": 1.0, "nav_altitude_mcp": 6000,
       "nav_heading": 90.0, "category": "A3"}  # fmt: skip
SKY = {"ac": [ONE, {**ONE, "hex": "4ca002", "flight": "DLH4", "alt_baro": "ground"}, {**ONE, "hex": "4ca003"}], "now": 1.0}
BRIEFING = {
    "params": {"airac": "2612", "units": "kgs"},
    "general": {"initial_altitude": "36000", "route": "ALFAX M1 BRAVO", "sid_ident": "ALF1A", "star_ident": "BRA2B"},
    "origin": {"icao_code": "EGXX", "plan_rwy": "27", "name": "Westfield", "metar": "EGXX 121150Z 27005KT CAVOK 10/05 Q1013"},
    "destination": {"icao_code": "LFXX", "plan_rwy": "27", "name": "Eastfield"}, "alternate": {"icao_code": "LFYY"},
    "atc": {"callsign": "WLD451"}, "times": {"est_out": "1789000000", "est_time_enroute": "5400"},
    "fuel": {"plan_ramp": "9000", "enroute_burn": "4000"}, "weights": {"est_zfw": "60000"},
    "navlog": {"fix": [{"ident": "ALFAX", "altitude_feet": "20000", "pos_lat": "51.0", "pos_long": "1.0", "time_total": "600"}]},
}  # fmt: skip
CALL = {"intent": "request_descent", "callsign": "Golf Charlie Delta", "runway": "27L", "atis": "K", "destination": "Eastfield",
        "flight_rules": "IFR", "squawk": "4561", "qnh": 1013, "frequency": "118.505", "position": "final", "altitude": 24000,
        "heading": 270, "speed": 210, "direction": "left", "fix": "ALFAX", "route": "ALFAX M1 BRAVO", "service": "basic",
        "compass": "north east", "approach": "RNAV Z", "touch_and_go": False, "via_arrival": True, "item": "altitude"}  # fmt: skip
CHOICES = [
    {"text": "Westfield Tower, ready for departure", "label": "Ready for departure", "intent": {"intent": "ready_departure"}}
]
JOURNAL = [
    {"t": 1789000000.0, "type": "session", "seed": 1, "version": "0"},
    {"t": 1789000001.0, "type": "plan", "plan": {"origin": "EGXX", "destination": "LFXX", "callsign": "WLD451"}},
    {"t": 1789000002.0, "type": "pilot", "text": "Westfield Tower, WLD451, ready", "source": "voice",
     "context": {"tuned": "118.100", "station": "Westfield Tower", "raw": {"lat": 51.0, "lon": -1.0, "on_ground": 1},
                 "flight": {"phase": "ground"}, "aircraft": {"lat": 51.0, "lon": -1.0}}},
    {"t": 1789000003.0, "type": "atc", "text": "WLD451, contact Eastland Control one three two decimal one", "station": "Tower"},
]  # fmt: skip
SETTINGS = {"simbrief_user": "nobody", "callsign": "WLD451", "remote_devices": [{"hash": "aa", "paired": 1.0}],
            "config": {"tts": {"speed": 1.2, "voice": "am_adam"}, "atc": {"holding": "always"}, "ptt": {"key": "f9"}},
            "config_newer": {"atc": {"datalink": True}, "hotkeys": {"keys": [{"action": "what_next", "on": "key f8", "label": "F8"}]}}}  # fmt: skip

WAYS: dict[str, Way] = {
    "real aircraft": Way(SKY, from_the_web(lambda: realtraffic.fetch(51.0, 0.0, 40)), kept=lambda got: {one.hex for one in got.aircraft or ()}),
    "the real ATIS": Way(
        [{"airport": "KAAA", "type": "combined", "code": "K", "datis": "KAAA ATIS INFO K 1156Z. 27005KT 10SM CLR 10/05 A3002. "
          "ILS RWY 27 APCH IN USE. DEPG RWY 27.", "time": "1156"}],
        from_the_web(lambda: datis.fetch("KAAA")), numbers=False),
    "SimBrief": Way(BRIEFING, from_the_web(lambda: vars(flightplan.fetch_simbrief("nobody"))), (PlanError,)),
    "the model, over the network": Way({"choices": [{"message": {"content": "Roger."}, "finish_reason": "stop"}],
                                        "usage": {"prompt_tokens": 5, "completion_tokens": 2, "cost": 0.001}},
                                       from_the_web(lambda: controller().complete("system", "user")), (llm.LlmError,)),
    "the key, tested": Way({"data": {"label": "x", "limit_remaining": 5.0}}, from_the_web(lambda: llm.check_key("sk-or-made-up"))),
    "a call, read by the model": Way(CALL, lambda text: vars(parse_json(f"Here it is: {text}"))),
    "a call, clicked": Way(CALL, lambda text: vars(Intent.from_dict(read_json(text))), (ValueError,)),
    "a call, read again by the model": Way(
        {"decision": "act", "call": CALL, "why": "it fits"},
        said_by_the_model(lambda say: resolver.read(SimpleNamespace(complete=say), {"situation": "x"}, "lower"))),
    "a phrase, written by the model": Way(
        {"number": 1, "call": "ready for departure", "note": None},
        said_by_the_model(lambda say: phrasing.phrase("I want to go", "Westfield Tower", "Westfield Tower, WLD451", CHOICES, say))),
    "the sim's values": Way({"type": "dataref_update_values", "data": {str(n): 1.0 for n in range(len(DATAREFS))}}, the_sim_says,
                            (Exception,), numbers=False),  # its thread asks the sim for everything again
    "the sim's Web API": Way({"api": {"versions": ["v2", "v3"]}, "x-plane": {"version": "12.4"},
                              "data": [{"id": 5, "value_type": "float", "name": "x"}]}, the_sims_web_api, (Exception,), numbers=False),
    "settings.json": Way(SETTINGS, from_a_file("settings.json", settings)),
    "how much was asked today": Way({"day_start": time.time(), "used": 3}, from_a_file("budget.json", lambda path: vars(realtraffic.Budget(path))["used"])),
    "a journal": Way(JOURNAL, from_a_file("logs/journal/session-20260504-120000.jsonl", journals)),
    "the last sound check": Way({"verdict": "fine", "steps": []}, from_a_file("sound-check.json", lambda path: soundcheck.last(path.parent)), numbers=False),
    "radios that had power": Way({"Aircraft/a.acf": ["com1", "volts"]},
                                 from_a_file("radios.json", lambda path: radiopower.RadioPower(path).off(FLYING))),
    "the callsigns of the aircraft": Way({"Aircraft/a.acf | liveries/Blue": "WLD451"}, from_a_file("callsigns.json", callsigns_kept), numbers=False),
    "the livery": Way({"data": [{"id": 5, "value_type": "data", "name": "x"}]}, from_the_web(lambda: XPBridge().read_text(LIVERY)),
                      (SimUnavailable,), numbers=False),
}  # fmt: skip


def as_text(way: Way, value: Any) -> str:
    return (
        "\n".join(json.dumps(line) for line in value) if way.sample is JOURNAL and isinstance(value, list) else json.dumps(value)
    )


def taken(way: Way, text: str, how: str) -> tuple[Any, str]:
    """(what it made of it, what is wrong with that)."""
    began = time.process_time()  # not the clock: the computer may have more to do
    try:
        got = way.take(text)
    except way.raises:
        return None, ""
    except Exception as error:
        ours = [frame for frame in traceback.extract_tb(error.__traceback__) if Path(frame.filename).parent == SOURCE]
        where = f"{type(error).__name__} in {Path(ours[-1].filename).stem}.{ours[-1].name}" if ours else ""
        return None, f"{how}: {where}: {str(error)[:150]}"
    slow = time.process_time() - began
    if slow > 5:
        return got, f"{how}: it took {slow:.0f} seconds"
    return got, "; ".join(f"{how}: {each}" for each in list(not_numbers(got))[:3]) if way.numbers else ""


@pytest.mark.parametrize("name", WAYS)
def test_whatever_comes_from_outside_is_taken_or_refused_and_never_breaks_what_reads_it(name):
    way, rng, wrong = WAYS[name], random.Random(name), []
    got, trouble = taken(way, as_text(way, way.sample), "as it should be")
    assert got is not None and not trouble, trouble
    for _ in range(250):
        how, value = damaged(way.sample, rng)
        wrong.append(taken(way, as_text(way, value), how)[1])
    for _ in range(60):
        how, text = spoiled(as_text(way, way.sample), rng)
        wrong.append(taken(way, text, how)[1])
    wrong = [each for each in dict.fromkeys(wrong) if each]
    assert not wrong, f"{name}:\n" + "\n".join(wrong[:12])


RECORDS = {"real aircraft": ("ac",)}


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("name", [name for name, way in WAYS.items() if way.kept])
def test_one_bad_record_does_not_take_the_good_ones_with_it(name, seed):
    way, rng, lost = WAYS[name], random.Random(seed), []
    good = way.kept(way.take(json.dumps(way.sample)))
    assert good
    for _ in range(100):
        value = json.loads(json.dumps(way.sample))
        records = value
        for key in RECORDS[name]:
            records = records[key]
        how, bad = damaged({**records[0], "hex": "bad"}, rng)
        records.insert(rng.randrange(len(records) + 1), bad)
        got, trouble = taken(way, json.dumps(value), how)
        if trouble or got is not None and not good <= way.kept(got):
            lost.append(trouble or f"{how}: {good - way.kept(got)} were lost")
    assert not lost, lost[:5]


# ---- the web: answers without end, compressed, late, or none ----------------------------------------------------------


class Endless(httpx.SyncByteStream):
    """An answer that goes on for as long as it is read."""

    def __init__(self, first: bytes = b"[" + b" " * 65535):
        self.first, self.given = first, 0

    def __iter__(self):
        while self.given < 200_000_000:
            self.given += len(self.first)
            yield self.first


SERVICES: dict[str, tuple[Callable, Any]] = {  # what asks a service on the internet, and a good answer
    "real aircraft": (lambda: realtraffic.fetch(51.0, 0.0, 40, clock=lambda: 5.0), SKY),
    "the real ATIS": (lambda: datis.fetch("KAAA"), WAYS["the real ATIS"].sample),
    "SimBrief": (lambda: flightplan.fetch_simbrief("nobody"), BRIEFING),
    "the model": (lambda: controller().complete("system", "user"), WAYS["the model, over the network"].sample),
    "the key, tested": (lambda: llm.check_key("sk-or-made-up"), {"data": {}}),
    "the FAA's charts": (lambda: faacharts.Library(config_module.PROJECT_DIR / "charts").index(), "<x/>"),
}
READ_WHOLE = {"the model", "the key, tested"}  # held to a time (below), and not to a size
SAID = (PlanError, llm.LlmError, faacharts.ChartError)  # what is raised with words for the pilot


def outcome(ask: Callable) -> str:
    try:
        return repr(ask())
    except SAID as error:
        return str(error)


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setattr(realtraffic, "_addresses", lambda: [None])
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    yield lambda answer: no_network(monkeypatch, answer)
    gc.collect()  # an answer left half read is closed while the network is still the made-up one


@pytest.mark.parametrize("name", SERVICES)
def test_an_answer_of_a_service_may_be_anything_and_of_any_size(name, web):
    ask, good = SERVICES[name]
    text = json.dumps(good).encode() if not isinstance(good, str) else good.encode()
    web(lambda request: httpx.Response(200, content=text, request=request))
    plain = outcome(ask)
    for packed in (text, text + b" " * 10_000):
        body = gzip.compress(packed)
        web(lambda request, body=body: httpx.Response(200, headers={"content-encoding": "gzip"}, content=body, request=request))
        assert outcome(ask) == plain, "sent compressed, as most services do, it is not read"
    if name not in READ_WHOLE:
        packed = gzip.compress(b" " * 100_000_000)
        for body, headers in ((Endless(), {}), (Endless(packed), {"content-encoding": "gzip"})):
            web(lambda request, body=body, headers=headers: httpx.Response(200, headers=headers, stream=body, request=request))
            began = time.process_time()  # not the clock: the computer may have more to do
            outcome(ask)
            assert body.given < 100_000_000 and time.process_time() - began < 10, (
                f"{body.given} bytes were read of an answer without end"
            )
    for status in (204, 301, 400, 401, 403, 404, 429, 500, 503):
        web(lambda request, status=status: httpx.Response(status, text="<html>no</html>", request=request))
        outcome(ask)
    for kind in (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError, httpx.ProxyError,
                 httpx.TooManyRedirects, httpx.DecodingError):  # fmt: skip

        def fails(request, kind=kind):
            raise kind("made up", request=request)

        web(fails)
        outcome(ask)


@pytest.mark.parametrize("name", ["the model", "the key, tested"])
@pytest.mark.parametrize("how", ["nothing comes", "a byte at a time"])
def test_what_the_pilot_waits_for_is_given_up_in_time(name, how, web, monkeypatch):
    done = threading.Event()

    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            while not done.wait(0.02):
                yield b" "

    def answer(request):
        if how == "nothing comes":
            done.wait(60)
        return httpx.Response(200, stream=Drip(), request=request)

    web(answer)
    monkeypatch.setattr(llm, "LIMIT_S", 0.2)
    asking = threading.Thread(target=outcome, args=(SERVICES[name][0],), daemon=True)
    asking.start()
    asking.join(20)
    late = asking.is_alive()
    done.set()
    asking.join(60)
    assert not late, "the pilot waits for as long as the service likes: nothing is heard, and nothing says why"


# ---- the source: whatever reads something is on the list -----------------------------------------------------------------

READING = ("read_json", "json.loads", "json.load", "tomllib.loads", "tomllib.load", "open", "sqlite3.connect", "zipfile.ZipFile", "np.load", "connect",
           "urlopen", "ElementTree.fromstring", "ElementTree.XMLPullParser")  # fmt: skip
READING_ENDS = (".read_text", ".read_bytes", ".recv", ".json", ".client.get", ".client.post", ".rfile.read", ".accept", ".iter_bytes", ".iter_lines",
                ".iter_text", "client.get")  # fmt: skip

OURS = "written by Pro ATC itself, whole"
INSTALLED = "X-Plane's or the program's own files: nothing else on the computer is trusted more"
WRITES = "only writes"
DEVELOPERS = "run by a developer"
READ_BY = {  # module.function: the way it belongs to, a test of this file, or why it is on none
    "outside.read_json": "for all the others",
    "realtraffic.ask": "real aircraft", "realtraffic.fetch": "real aircraft", "realtraffic.record": DEVELOPERS,
    "realtraffic.Recording.__init__": DEVELOPERS, "realtraffic.Budget.__init__": "how much was asked today",
    "datis.fetch": "the real ATIS", "flightplan._download": "SimBrief", "planfile._text": "test_plan_files", "planfile._looks_like_one": "test_plan_files",
    "flightplan.fetch_simbrief": "SimBrief",
    "llm._answered": "the model, over the network", "llm.Controller.__init__": "the model, over the network",
    "llm.Controller._ask": "the model, over the network", "llm.check_key": "the key, tested",
    "intents.parse_json": "a call, read by the model", "resolver._json": "a call, read again by the model",
    "smallmodel.SmallParser._filled": "a call, clicked", "phrasing._answer": "a phrase, written by the model",
    "faacharts._get": "SERVICES", "faacharts.Library._read": OURS, "faacharts.Library.page": OURS, "faacharts.parse": "SERVICES",
    "xpbridge.XPBridge.capabilities": "the sim's Web API", "xpbridge.XPBridge.resolve": "the sim's Web API",
    "xpbridge.XPBridge.read_once": "the sim's Web API", "xpbridge.XPBridge.write": WRITES, "xpbridge.XPBridge._run": "the sim's values",
    "server.AppServer._serve": "test_the_window", "server.AppServer._page": INSTALLED, "server.save_key": OURS,
    "datalink._Handler": "test_the_datalink", "datalink._Handler.do_POST": "test_the_datalink",
    "config._parsed": "settings.json", "config.load_config": "settings.json", "config._env_text": "test_the_key_is_found", "config.write_whole": WRITES,
    "airframes.Airframes.__init__": "the callsigns of the aircraft", "airframes.Airframes.look": "the livery", "xpbridge.XPBridge.read_text": "the livery",
    "radiopower.RadioPower.__init__": "radios that had power", "soundcheck.last": "the last sound check",
    "report.journal_copy": "a journal", "report.write": WRITES, "replay.load": "a journal", "flightlog.has_flight": "a journal",
    "flightlog.FlightLog.keep_journal": WRITES, "flightreview.flights": "a journal", "flightreview.share": "a journal",
    "journals.read_accepted": DEVELOPERS, "journals.keep": DEVELOPERS, "realcheck.load_cases": DEVELOPERS, "verify.sweep": DEVELOPERS,
    "flown.dump": DEVELOPERS, "flown.load": DEVELOPERS,
    "cache._OnlyThese": "test_a_cache", "cache.load": "test_a_cache",
    "metar.MetarStore._refresh": "test_the_weather", "metar.MetarStore._older_wind": "test_the_weather",
    **dict.fromkeys(("airspace.open_airspace", "airways.open_airways", "centers.CenterIndex.open", "mapdata.MapData.borders",
                     "mapdata.MapData.water", "navdata.AirportDB.db", "navdata.AirportDB.open", "navdata.AirportDB.record_lines",
                     "navdata.build_index", "navdata.find_apt_dat", "navdata.scenery_sources", "navfix._lines", "procedures.load",
                     "procedures.NavaidNames._load", "terrain.Terrain._read", "aircraftlink.script_status"), INSTALLED),
    **dict.fromkeys(("aircraftlink.redirect_status", "aircraftlink.ask_for_redirect", "aircraftlink.main"), "tests/test_datalink_aircraft.py"),
    "aircraftlink.SecureWatch._run": "tests/test_datalink_aircraft.py",
    "certificate.authority": OURS, "certificate.revoked": OURS,
    "builtin.fetch": "checked against its sum (test_what_is_downloaded)", "builtin.unpack": "checked against its sum (test_what_is_downloaded)",
    "builtin.Builtin._start": WRITES, "builtin.Builtin._healthy": "the program's own server", "sevenzip.unpack": INSTALLED,
    "tts.download_models": "test_what_is_downloaded",
}  # fmt: skip


def readers(source: str, module: str) -> set[str]:
    """The functions of a module that read something from outside it."""
    found: set[str] = set()

    def walk(node: ast.AST, name: str) -> None:
        for inner in ast.iter_child_nodes(node):
            here = f"{name}.{inner.name}" if isinstance(inner, (ast.FunctionDef, ast.ClassDef)) else name
            if isinstance(inner, ast.Call):
                called = ast.unparse(inner.func)
                web = called.startswith("httpx.") and not called.endswith(("Timeout", "Error"))
                if called in READING or called.endswith(READING_ENDS) or web:
                    found.add(name)
            if isinstance(inner, ast.ClassDef) and any(
                re.search("Handler$|Unpickler$", ast.unparse(base)) for base in inner.bases
            ):
                found.add(here)
            walk(inner, here)

    walk(ast.parse(source), module)
    return found


def test_whatever_reads_something_is_on_the_list():
    found = set()
    for path in SOURCE.glob("*.py"):
        if path.stem not in ("bench", "cli"):  # a developer's
            found |= readers(path.read_text(encoding="utf-8"), path.stem)
    new, gone = found - set(READ_BY), set(READ_BY) - found
    assert not new, f"{sorted(new)} read something from outside: give each a way in WAYS, with an example, and add it to READ_BY"
    assert not gone, f"{sorted(gone)} read nothing any more: take them out of READ_BY"
    assert readers("class A:\n def f(self):\n  return json.loads(x)", "m") == {"m.A.f"}
    assert readers("def f():\n return httpx.get(x)", "m") == {"m.f"}


# ---- the sim --------------------------------------------------------------------------------------------------------

EVERYTHING = {
    **FLYING, "pressure_alt_ft": 13000.0, "groundspeed_ms": 120.0, "heading_mag": 90.0, "heading_true": 90.0, "squawk": 4561,
    "tail_number": "GCDEF", "aircraft_type": "A320", "paused": 0, "fuel_kg": 5000.0, "fuel_flow_kg_s": [0.4, 0.4], "ident": 0,
    "com1_listen": 1, "com2_listen": 1, "com1_volume": 1.0, "com2_volume": 1.0, "com1_power": 1, "com2_power": 1,
    "bus_volts": [28.0, 28.0], "aircraft_file": "Aircraft/a.acf", "wx_qnh_pas": 101300.0, "wx_visibility_sm": 10.0,
    "wx_wind_alt_m": [0.0, 3000.0], "wx_wind_kt": [10.0, 30.0], "wx_wind_dir": [270.0, 280.0], "wx_cloud_cover": [0.5, 0.0, 0.0],
    "wx_cloud_base_m": [1500.0, 0.0, 0.0], "wx_cloud_type": [2.0, 0.0, 0.0], "wx_dewpoint_c": [5.0], "wx_oat_c": -10.0,
    "wx_sealevel_temp_c": 15.0, "wx_rain": 0.0, "tcas_lat": [51.0, 51.1], "tcas_lon": [0.5, 0.6], "tcas_ele_m": [4000.0, 3000.0],
    "tcas_heading": [90.0, 180.0], "tcas_vs_fpm": [0.0, -500.0], "tcas_on_ground": [0, 0], "wx_source": 1,
}  # fmt: skip
PARKED = {**EVERYTHING, **at(51.003, -1.0, on_ground=True), "com1_khz": 118100, "groundspeed_ms": 0.0}


@pytest.fixture
def app(tmp_path, monkeypatch, world):  # noqa: F811
    made = WholeApp(tmp_path, monkeypatch, world)
    yield made
    made.close()


@pytest.mark.parametrize("where", ["flying", "parked"])
def test_a_reading_the_sim_cannot_give_is_as_if_it_had_not_said_it(app, where):
    """X-Plane writes what is not a number as null. The rest of the window is shown, and the controllers go on."""
    session, wrong = app.session, []
    bridge = XPBridge()
    keys = list(DATAREFS)
    bridge._refs = {
        n: xpbridge._Ref(key, n, "float_array" if isinstance(EVERYTHING.get(key), list) else "float")
        for n, key in enumerate(keys)
    }
    session.bridge = bridge
    values = EVERYTHING if where == "flying" else PARKED
    good = {str(n): values.get(key) for n, key in enumerate(keys) if key in values}
    for n, key in enumerate(keys):
        for nothing in (None, [None], [None, None]) if isinstance(values.get(key), list) else (None,):
            bridge._handle({"type": "dataref_update_values", "data": good})
            bridge._handle({"type": "dataref_update_values", "data": {str(n): nothing}})
            raw = bridge.snapshot()
            if any(value is None for value in raw.values()):
                wrong.append(f"{key} is kept as None")
            failed: list = []
            try:
                json.dumps(server.build_state(session, session.db, failed), allow_nan=False)
                session.engine.tick(session.db.station(118100, 51.0, -1.0), ISSUE, raw)
            except Exception as error:
                failed.append(("rest", error))
            wrong += [f"without {key} the {part} fails: {error!r}" for part, error in failed]
    assert not wrong, "\n".join(dict.fromkeys(wrong))


def test_every_error_the_pilot_is_shown_says_what_it_was_and_where(app, monkeypatch):
    """With only its kind ("state: TypeError"), a report from a pilot says nothing."""
    said: list[str] = []
    app.session.emit = lambda event: said.append(event.get("text", ""))
    parts, real, failing = [], server._part, [""]

    def part(failed, name, make, default=None):
        parts.append(name)

        def broken():
            raise ValueError(f"made up for the {name}")

        return real(failed, name, broken if name == failing[0] else make, default)

    monkeypatch.setattr(server, "_part", part)
    server.build_state(app.session, app.session.db, [])
    assert len(set(parts)) > 8
    for name in list(dict.fromkeys(parts)):
        failing[0], failed = name, []
        state = server.build_state(app.session, app.session.db, failed)
        assert state["type"] == "state" and [each for each, _ in failed] == [name], "one part that fails takes others with it"
        app.app._report(failed)
        assert re.search(rf"{name}.*ValueError.*made up for the {name}.*\w+\.py:\d+", said[-1]), (
            f"nobody can tell from {said[-1]!r} what failed"
        )


# ---- the window and phones ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("part", range(3))
def test_the_window_and_phones_may_send_anything(app, monkeypatch, part):
    """A command with one thing in it spoiled is done, or refused in words: "command failed" is a fault nobody foresaw."""
    no_network(monkeypatch, lambda request: httpx.Response(404, request=request))
    monkeypatch.setattr(app.app, "_send_charts", lambda command, connection: None)
    rng, wrong = random.Random(part), []
    monkeypatch.setattr(app.app, "emit", lambda event: wrong.append((how, event.get("text", ""))))
    for name in sorted(COMMANDS)[part::3]:
        for _ in range(60):
            how, command = damaged({"cmd": name, **COMMANDS[name]}, rng)
            if isinstance(command, dict) and command.get("cmd") == name:
                app.app._try(command, False, None)
                json.dumps(app.app.remote_info())
    failed = [f"{how}: {text}" for how, text in wrong if "command failed" in text]
    assert not failed, "\n".join(dict.fromkeys(failed))


def test_the_window_stays_connected_whatever_it_sent(app):
    texts = ["", "{", "null", "[]", "5", '"x"', '{"cmd": null}', '{"cmd": []}', '{"cmd": "nothing"}', '{"cmd": "say", "text": {}}', "\x00", b"\xff\xfe",
             "9" * 5000, "[" * 100_000]  # fmt: skip
    lost = []
    for text in texts:
        with app.window() as window:
            window.send(text)
            send(window, "hotkey_actions")
            try:
                while json.loads(window.recv(timeout=60))["type"] != "hotkey_actions":
                    pass
            except Exception as error:
                lost.append(f"{text[:20]!r}: {error!r}")
    assert not lost, lost


# ---- the aircraft's datalink ---------------------------------------------------------------------------------------------

NAMED = r"[A-Z0-9-]{2,12}"
CPDLC = re.compile(r"/data2/(\d+)/(\d{0,9})/(NE|WU|R|Y|AN|N)/([^{}]*)")
STRIP = """
1    50 0 0 EGSS Lonely Strip
1302 icao_code EGSS
100 20.00 1 1 0.25 1 3 0  09 51.5000 -1.0100 0 0 3 2 1 0 27 51.5000 -0.9900 0 0 3 2 1 0
1051 123000 Lonely UNICOM""".splitlines()


def as_an_aircraft_reads_it(answer: str) -> list[tuple[str, str, str]]:
    """The messages in an answer, as (from, kind, packet). Raises ValueError for one an aircraft cannot take apart."""
    if re.fullmatch(r"error \{[a-z ]+\}|ok", answer) or re.fullmatch(r"ok \{[A-Z0-9 -]*\}", answer):
        return []
    if re.fullmatch(r"ok \{server info \{[^{}]*\}\}", answer):
        return []
    rest, found = answer.removeprefix("ok "), []
    if rest == answer:
        raise ValueError(answer)
    while rest:
        one = re.match(rf"\{{({NAMED}) (telex|cpdlc) \{{([^{{}}]*)\}}\}} ?", rest)
        if one is None or one[2] == "cpdlc" and not CPDLC.fullmatch(one[3]):
            raise ValueError(rest[:200])
        found.append(one.groups())
        rest = rest[one.end() :]
    return found


FIXES, LEVELS, SIDES = ("ALFAX", "ECHOX", "BRV", "LFXX"), ("FL360", "FL240", "@FL380@", "12000 FT", "FL 200"), ("LEFT", "RIGHT")
# What an aircraft may write (the standard's messages, as the Zibo and the ToLiss put them) -> what it asks for.
REQUESTS = {
    "REQUEST {level}": {"request_climb", "request_descent"},
    "REQUEST CLIMB TO {level}": {"request_climb", "request_descent"},
    "REQUEST DESCENT TO {level}": {"request_climb", "request_descent"},
    "REQUEST HIGHER": {"request_climb"}, "REQUEST LOWER": {"request_descent"},
    "REQUEST DIRECT TO {fix}": {"request_direct"}, "REQUEST DIR TO @{fix}@": {"request_direct"}, "REQUEST DIRECT {fix}": {"request_direct"},
    "REQUEST WEATHER DEVIATION UP TO 20 NM {side} OF ROUTE": {"request_deviation"},
    "REQUEST OFFSET 10 NM {side} OF ROUTE": {"request_deviation"},
    "BACK ON ROUTE": {"clear_of_weather"}, "CLEAR OF WEATHER": {"clear_of_weather"},
    "MAYDAY MAYDAY MAYDAY": {"mayday"}, "PAN PAN PAN": {"pan_pan"}, "CANCEL EMERGENCY": {"cancel_emergency"},
    "REQUEST PREDEP CLEARANCE WLD451 A320 TO LFXX AT EGXX STAND 4 ATIS K": {"request_clearance"},
    "REQUEST DEPARTURE CLEARANCE": {"request_clearance"}, "REQUEST CLEARANCE": {"request_clearance"}, "REQUEST CLRNC": {"request_clearance"},
    "REQUEST EGXX-LFXX": {"request_clearance"}, "REQUEST KMIA-KTPA": {"request_clearance"}, "REQUEST EGXX/LFXX": {"request_clearance"},
}  # fmt: skip
WHY = ("", " DUE TO WEATHER", " DUE TO AIRCRAFT PERFORMANCE", " DUE TO TURBULENCE", " AT PILOTS DISCRETION")
# After a request to go round the weather, what comes next is part of it.
THEN = ("", " THEN DIRECT TO ALFAX", " THEN DIRECT ALFAX", " AND CLIMB TO FL380", " UNABLE HIGHER", " DUE TO WEATHER AT FL340")
NOT_ANSWERED = ("ERROR UNKNOWN MESSAGE", "ERROR", "STANDBY", "LOGOFF")  # these ask nothing
WORDS = sorted({word for text in (*REQUESTS, *WHY, *THEN) for word in re.findall(r"[A-Z]{2,}", re.sub(r"\{\w+\}", "", text))}
               - {*FIXES, "KMIA", "KTPA", "EGXX", "WLD", "FL"} | {"VIA", "FOR", "OF", "DUE"})  # fmt: skip


def written(rng: random.Random, text: str) -> tuple[str, dict]:
    used = {"level": rng.choice(LEVELS), "fix": rng.choice(FIXES), "side": rng.choice(SIDES)}
    return text.format(**used), used


@pytest.mark.parametrize("text", REQUESTS)
def test_the_datalink_reads_what_an_aircraft_writes(text):
    rng = random.Random(text)
    for _ in range(12):
        line, used = written(rng, text)
        line += rng.choice(THEN if "DEVIATION" in text or "OFFSET" in text else WHY)
        line = rng.choice((line, line.replace(" ", "_"), line.replace(" ", "  "), line.lower()))
        now = rng.choice((5000.0, 30000.0))
        got = datalink.read(line, now)
        assert got is not None and got.intent in REQUESTS[text], f"{line!r} is answered as {got and got.intent}"
        if got.intent in ("request_climb", "request_descent") and "{level}" in text:
            assert (got.intent == "request_climb") == ((got.altitude or 0) > now), f"{line!r} at {now:.0f} ft is a {got.intent}"
        if "{fix}" in text:
            assert got.fix == used["fix"], f"{line!r} goes to {got.fix}"
        if "{side}" in text:
            assert got.direction == used["side"].lower(), f"{line!r} goes {got.direction}"


@pytest.mark.parametrize("what", ["BACK ON ROUTE", "HIGHER ALTITUDE", "LOWER ALTITUDE", "CLIMB TO FL380", "DESCENT TO FL240"])
def test_a_question_is_not_taken_for_a_report(what):
    got = datalink.read(f"WHEN CAN WE EXPECT {what}", 30000.0)
    assert got is None or got.intent.startswith("request_"), (
        f"asked when, the controller takes it that the pilot has done it: {got.intent}"
    )


def test_a_word_is_not_taken_for_a_waypoint():
    rng = random.Random(4)
    for _ in range(4000):
        line = " ".join(rng.choices(WORDS, k=rng.randrange(1, 8)))
        got = datalink.read(line)
        known_word = got is not None and got.fix in KNOWN_WORDS_FLOWN_TO
        assert got is None or got.fix is None or known_word, f"{line!r} was cleared to {got.fix}"


# Any other word after DIRECT is taken for a waypoint: only these are known to be none (datalink.NOT_A_FIX).
KNOWN_WORDS_FLOWN_TO = set(WORDS) - {"TO", "DUE", "VIA", "AT", "OF", "FOR"}


@pytest.fixture
def link(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.test_datalink.APT", [*test_datalink.APT[:-1], *STRIP, ""])
    return made_link(tmp_path)


@pytest.mark.parametrize("seed", range(8))
def test_the_datalink_answers_any_message_with_one_the_aircraft_can_read(link, seed):
    """The aircraft's own calls, with something in them spoiled, any time apart. Kept beside it: whether it is logged on, by
    the rules of a logon, and every number it was sent."""
    rng = random.Random(seed)
    cruising(link)
    unit, asked_at, numbers = "", -1e9, set()
    nasty = [text for text in NASTY if isinstance(text, str)]
    for step in range(120):
        link.clock[0] += rng.choice((1.0, 20.0, 20.0, 100.0, datalink.GONE_S + 5)) if step else 0.0
        code = rng.choice(link.codes() or ["EGTT"])
        if link.clock[0] - asked_at > datalink.GONE_S:
            unit = ""
        if rng.random() < 0.3:  # another aircraft, whose calls do not count for this one
            as_an_aircraft_reads_it(link.connect({"from": "OTH1", "type": "poll", "to": "SERVER", "packet": ""}))
        text = rng.choice(("REQUEST LOGON", "REQUEST LOGON", "REQUEST LOGON", "WILCO", "UNABLE", "ROGER", *NOT_ANSWERED,
                           written(rng, rng.choice(list(REQUESTS)))[0], rng.choice(nasty)))  # fmt: skip
        said = {"from": SHIP, "type": rng.choice(("cpdlc", "cpdlc", "poll", "telex", "peek", "ping", "inforeq", "nothing")), "to": code,
                "packet": f"/data2/{step}/{rng.choice(('', '1', '7'))}/Y/{text}"}  # fmt: skip
        if rng.random() < 0.4:
            key = rng.choice(("to", "packet", "type", "number", "answers"))
            if key in ("number", "answers"):
                given = [str(step), "3"]
                given[key == "answers"] = rng.choice(nasty)
                said["packet"] = f"/data2/{given[0]}/{given[1]}/Y/{text}"
            else:
                said[key] = rng.choice(nasty)
        for asked in (said, {"from": SHIP, "type": "poll", "to": "SERVER", "packet": ""}):
            answer = link.connect(asked)
            try:
                messages = as_an_aircraft_reads_it(answer)
            except ValueError:
                raise AssertionError(f"{asked} was answered with what no aircraft can read: {answer[:200]!r}") from None
            asked_at = link.clock[0]
            for sender, kind, packet in messages:
                if kind == "cpdlc" and asked["type"] == "poll":
                    number, _, _, line = CPDLC.fullmatch(packet).groups()
                    assert number not in numbers, f"two messages have the number {number}: a wilco to one is taken for the other"
                    numbers.add(number)
                    unit = sender if line == "LOGON ACCEPTED" else unit
        if (
            said["type"] == "cpdlc"
            and re.match(r"/data2(/[^/]*){3}/LOGOFF", said["packet"])
            and re.fullmatch(NAMED, said["to"].strip().upper()[:12])
        ):
            unit = ""
        assert link.status()["unit"] == unit, (
            f"the aircraft is logged on to {unit or 'nobody'}, and Pro ATC writes to {link.status()['unit'] or 'nobody'}"
        )


@pytest.mark.parametrize(
    "text",
    [
        *REQUESTS,
        *NOT_ANSWERED,
        "WILCO",
        "UNABLE",
        "ROGER",
        "HELLO THERE",
        "REQUEST OCEANIC CLEARANCE",
        "WHEN CAN WE EXPECT BACK ON ROUTE",
    ],
)
def test_a_message_is_answered_if_it_asks_something_and_always_leaves_a_trace(link, text):
    """The trace is what a problem report shows of what an aircraft wrote and nobody understood."""
    cruising(link)
    code = logon(link)
    line, _ = written(random.Random(1), text)
    link.said.clear()
    by_datalink(link, "cpdlc", code, f"/data2/9//Y/{line}")
    answers = [packet for _, _, packet in as_an_aircraft_reads_it(by_datalink(link, "poll"))]
    if text in REQUESTS:
        assert answers and not any("NOT SUPPORTED" in answer or "UNAVAILABLE" in answer for answer in answers), (
            f"{line!r}: {answers}"
        )
    if text in NOT_ANSWERED:
        assert not answers, f"{line!r} was answered with {answers}, which the aircraft did not ask for"
    traces = " ".join(str(event.get("text", "")) for event in link.said)
    if text not in ("STANDBY", "LOGOFF"):
        assert line in traces, f"{line!r} left no trace"
    else:
        assert "LOGOFF" not in text or link.said


@pytest.mark.parametrize("lat, lon", [(51.003, -1.0), (51.5, -1.0), (51.002, 5.35), (50.5, 0.0)])
def test_a_controller_offered_by_datalink_answers(link, lat, lon):
    """Each code an aircraft is told it can log on to: somebody there gives it a clearance."""
    link.bridge.raw = at(lat, lon, on_ground=True)
    for code in link.codes():
        if link.db.centers.at(lat, lon, 0) and code == link.db.centers.at(lat, lon, 0).facility:
            continue  # the centre is there for later: on the ground it gives nothing
        by_datalink(link, "cpdlc", code, "/data2/1//Y/REQUEST LOGON")
        by_datalink(link, "cpdlc", code, "/data2/2//Y/REQUEST PREDEP CLEARANCE WLD451 A320 TO LFXX")
        answers = [packet for _, _, packet in as_an_aircraft_reads_it(by_datalink(link, "poll"))]
        assert "LOGON ACCEPTED" in answers[0] and re.search(r"CLEARED|STANDBY|/WU/", answers[1]), (
            f"{code} is offered, and answers {answers}"
        )


def test_the_datalinks_server_answers_whatever_is_sent_to_it(link):
    made = datalink.Server(link, port=0)
    try:
        port, lost = made.server_address[1], []
        for length in ("0", "5", "-1", "x", "9" * 30, "", "5, 5", "1e3", "\xb2", "9" * 5000):
            with socket.create_connection(("127.0.0.1", port), timeout=60) as aircraft:
                aircraft.sendall(
                    f"POST {datalink.PATH} HTTP/1.0\r\nHost: www.hoppie.nl\r\nContent-Length: {length}\r\n\r\nfrom=".encode(
                        "latin-1"
                    )
                )
                aircraft.settimeout(60)
                if not aircraft.recv(100).startswith(b"HTTP/1.0 "):
                    lost.append(length)
        assert not lost
    finally:
        made.stop()


# ---- the weather's files ----------------------------------------------------------------------------------------------------

GROUPS = {
    "wind": "27012KT",
    "visibility": "9999",
    "weather": "-RA",
    "cloud": "BKN012",
    "temperature": "10/08",
    "pressure": "Q1008",
}


def weather_folder(root: Path) -> Path:
    folder = root / metar.FOLDER
    folder.mkdir(parents=True)
    return folder


def test_the_weather_of_a_report_with_a_group_missing_is_what_the_rest_of_it_says(tmp_path):
    """A sensor is out: the station leaves that group out, and only that is not known. The wind is then the last one given."""
    folder = weather_folder(tmp_path)
    older, newer = folder / "metar-2026-05-04-12.00.txt", folder / "metar-2026-05-04-12.15.txt"
    cases = {
        f"EG{chr(65 + n // 26)}{chr(65 + n % 26)}": left for n, left in enumerate(product((True, False), repeat=len(GROUPS)))
    }
    older.write_text("".join(f"{ident} 041150Z 18009KT CAVOK 12/04 Q1020\n" for ident in cases), encoding="utf-8")
    newer.write_text("".join(f"{ident} 041215Z {' '.join(group for group, there in zip(GROUPS.values(), left, strict=True) if there)}\n"
                             for ident, left in cases.items()), encoding="utf-8")  # fmt: skip
    now = time.time()
    os.utime(older, (now - 900, now - 900))
    os.utime(newer, (now, now))
    store = metar.MetarStore(tmp_path)
    for ident, left in cases.items():
        there = dict(zip(GROUPS, left, strict=True))
        got = store.weather(ident)
        if not there["pressure"]:
            continue  # nothing is guessed for it
        assert got is not None, f"{store.report(ident)!r}: the airport has no weather at all"
        assert (got.wind_dir_true, got.wind_kt) == ((270.0, 12.0) if there["wind"] else (180.0, 9.0))
        assert got.qnh_hpa == 1008 and bool(got.clouds) == there["cloud"]
        assert (got.temperature_c == 10.0) or not there["temperature"]


@pytest.mark.parametrize("seed", range(10))
def test_the_weather_is_read_whole_however_slowly_x_plane_writes_it(tmp_path, seed):
    rng, folder = random.Random(seed), weather_folder(tmp_path)
    store, idents = metar.MetarStore(tmp_path), [f"EG{chr(65 + n // 26)}{chr(65 + n % 26)}" for n in range(300)]
    for quarter in range(3):
        text = "".join(f"{ident} 0412{quarter * 15:02d}Z 27012KT 9999 10/08 Q10{10 + quarter}\n" for ident in idents)
        path, at_byte = folder / f"metar-2026-05-04-12.{quarter * 15:02d}.txt", 0
        while at_byte < len(text):
            to = at_byte + rng.randrange(1, len(text))
            with path.open("a", encoding="utf-8", newline="") as file:
                file.write(text[at_byte:to])
            at_byte = to
            when = time.time() + quarter * 900 + at_byte / 1e4
            os.utime(path, (when, when))
            for ident in rng.sample(idents, 3):  # read meanwhile
                store.weather(ident)
        missing = [ident for ident in idents if (got := store.weather(ident)) is None or got.qnh_hpa != 1010 + quarter]
        assert not missing, f"{len(missing)} airports have no report, or an old one, until the next file comes"


# ---- caches ----------------------------------------------------------------------------------------------------------------------


class Runs:
    """Read back by `pickle`, this calls a function."""

    def __init__(self, function: Callable, *given: Any):
        self.what = (function, given)

    def __reduce__(self):
        return self.what


@pytest.mark.parametrize("seed", range(8))
def test_a_cache_file_runs_nothing_whoever_wrote_it(tmp_path, seed):
    rng, path, flag = random.Random(seed), tmp_path / "c.pickle", tmp_path / "it ran"
    kinds = (airspace.Airspace, airways.Airways, centers.Center, centers.Polygon, navfix.NavFix, navfix.Hold)
    made = [
        Runs(os.mkdir, str(flag)), Runs(eval, f"__import__('os').mkdir({str(flag)!r})"), Runs(exec, f"open({str(flag)!r}, 'w').close()"),
        Runs(getattr, "x", "join"), Runs(Path.mkdir, flag),
    ]  # fmt: skip
    for evil in made:
        inside = rng.choice((evil, [evil], {"a": evil}, (1, [2, {"b": [evil]}])))
        for text in (pickle.dumps(("stamp", inside)), pickle.dumps(inside), pickle.dumps((inside, []))):
            path.write_bytes(text)
            assert cache.load(path, "stamp", *kinds) is None
            assert not flag.exists(), "a file in the data folder ran code of its writer"
    good = {"a": [1, 2.5, "x", (1, None)]}
    cache.save(path, "stamp", good)
    assert cache.load(path, "stamp", *kinds) == good and cache.load(path, "another", *kinds) is None
    whole = path.read_bytes()
    for _ in range(60):
        at_byte = rng.randrange(len(whole))
        path.write_bytes(rng.choice((whole[:at_byte], whole[:at_byte] + bytes([rng.randrange(256)]) + whole[at_byte + 1 :], b"")))
        cache.load(path, "stamp", *kinds)  # nothing is raised


def test_nothing_but_the_cache_reads_a_pickle():
    reading = re.compile(r"\bpickle\.loads?\(|\bUnpickler\b|\bnp\.load\(|\bmarshal\.|\bshelve\.|\beval\(|\bexec\(")
    found = [
        path.name for path in SOURCE.rglob("*.py") if path.name != "cache.py" and reading.search(path.read_text(encoding="utf-8"))
    ]
    assert not found, f"{found}: a file someone else wrote could run code"


# ---- what is downloaded to be run or loaded ---------------------------------------------------------------------------------------

REVISION = r"[0-9a-f]{40}"


def test_what_is_downloaded_is_exactly_what_was_tested(monkeypatch, tmp_path):
    """Another person's repository may hold something else tomorrow: a model is named by its revision, a file by its sum."""
    asked: list[tuple] = []

    def noted(name: str, fails: bool = False) -> Callable:
        def call(*args: Any, **more: Any) -> Any:
            asked.append((name, args, more.get("revision")))
            if fails:
                raise OSError("not there yet")
            return SimpleNamespace(siblings=[], transcribe=lambda *_, **__: ([], None), model_info=noted("model_info"))

        return call

    whisper = SimpleNamespace(WhisperModel=noted("WhisperModel"))
    utils = SimpleNamespace(
        download_model=noted("download_model", fails=True), _MODELS={name: f"made-up/{name}" for name in stt.REVISIONS}
    )
    hub = SimpleNamespace(
        snapshot_download=noted("snapshot_download"), HfApi=lambda: SimpleNamespace(model_info=noted("model_info"))
    )
    for name, module in (("faster_whisper", whisper), ("faster_whisper.utils", utils), ("huggingface_hub", hub)):
        monkeypatch.setitem(sys.modules, name, module)
    chosen = Config().stt
    chosen.device = "cpu"
    stt.fetch(chosen, lambda done: None)
    stt.SpeechToText(chosen)
    assert {name for name, _, _ in asked} == {"WhisperModel", "download_model", "snapshot_download", "model_info"}
    loose = [name for name, _, revision in asked if not re.fullmatch(REVISION, str(revision))]
    assert not loose, f"{loose} take whatever the repository holds that day"
    for path in SOURCE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            text = node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""
            if re.match(r"hf://|https://\S+/resolve/", text) and " " not in text:
                assert re.search(rf"@{REVISION}|/resolve/{REVISION}/", text) or "{" in text, (
                    f"{path.name}: {text} names no revision"
                )
    for model in builtin.MODELS:
        assert re.fullmatch(r"[0-9a-f]{64}", model.download.sha256) and re.search(rf"/resolve/{REVISION}/", model.download.url)
    assert set(tts.SHA256) == set(tts.DOWNLOADS) and all(re.fullmatch(r"[0-9a-f]{64}", known) for known in tts.SHA256.values())


# ---- the settings, on a disk that fails ----------------------------------------------------------------------------------------------


class Killed(BaseException):
    """The app is closed, or the computer goes off."""


class Disk:
    """Each thing done to a file by config.py, counted. At the chosen one `happens` is called: before it is done, or for a
    write with half of it done."""

    def __init__(self, monkeypatch, happens: Callable[[], None], at_step: int):
        self.steps, self.happens, self.at_step = 0, happens, at_step
        opened, replaced, synced = io.open, os.replace, os.fsync

        def step() -> bool:
            self.steps += 1
            return self.steps == self.at_step

        def open_(path, mode="r", *args, **more):
            if set(mode) & set("wa+x") and step():
                self.happens()
            file = opened(path, mode, *args, **more)
            if set(mode) & set("wa+x"):
                write = file.write

                def half(text):
                    if step():
                        write(text[: len(text) // 2])
                        file.flush()
                        self.happens()
                        write(text[len(text) // 2 :])
                        return len(text)
                    return write(text)

                return Written(file, half)
            return file

        def then(real):
            def done(*args, **more):
                if step():
                    self.happens()
                return real(*args, **more)

            return done

        monkeypatch.setattr(builtins, "open", open_)
        monkeypatch.setattr(io, "open", open_)
        monkeypatch.setattr(os, "replace", then(replaced))
        monkeypatch.setattr(os, "fsync", then(synced))


class Written:
    def __init__(self, file, write):
        self.file, self.write = file, write

    def __enter__(self):
        self.file.__enter__()
        return self

    def __exit__(self, *raised):
        return self.file.__exit__(*raised)

    def __getattr__(self, name):
        return getattr(self.file, name)


BEFORE = {"simbrief_user": "nobody", "callsign": "WLD451", "config": {"tts": {"speed": 1.2}}}
ALSO = {"callsign": "WLD9"}


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(config_module, "BUSY_WAIT_S", 0.0)


@pytest.mark.parametrize("step", range(1, 12))
@pytest.mark.parametrize("what", ["killed", "refused", "moved"])
def test_a_save_that_is_stopped_at_any_moment_loses_no_setting(tmp_path, monkeypatch, quick, what, step):
    """Killed, refused by the disk, or with the data folder changed meanwhile (as at the end of a test): afterwards the
    settings are the old ones or the new ones, whole, and nothing is in the other folder."""
    here, other = tmp_path / "here", tmp_path / "other"
    here.mkdir(), other.mkdir()
    monkeypatch.setattr(config_module, "PROJECT_DIR", here)
    before = {**BEFORE, "remote_devices": [{"hash": "aa", "paired": 1.0}]}  # these are in no copy
    config_module.save_settings(before)

    def happens() -> None:
        if what == "killed":
            raise Killed
        if what == "refused":
            raise PermissionError(13, "another program has it open")
        config_module.PROJECT_DIR = other

    with pytest.MonkeyPatch.context() as patch:
        disk = Disk(patch, happens, step)
        try:
            config_module.save_settings(ALSO)
        except (Killed, OSError):
            pass
    config_module.PROJECT_DIR = here
    if step == 1:
        assert disk.steps >= 1, "the settings are written in a way this test does not see: teach it to `Disk`"
    kept = config_module.load_settings()
    assert kept in (before, {**before, **ALSO}), f"after a save {what} at step {step} the settings are {kept}"
    assert not list(other.iterdir()), "settings were written to another folder than the one they are of"
    config_module.save_settings({"new": 1})
    assert config_module.load_settings() == {**kept, "new": 1}


@pytest.mark.parametrize("seed", range(12))
def test_settings_that_are_damaged_or_held_by_another_program_are_not_taken_for_none(tmp_path, monkeypatch, quick, seed):
    rng = random.Random(seed)
    config_module.save_settings({**BEFORE, "remote_devices": [{"hash": "aa", "paired": 1.0}]})
    path = config_module.settings_path()
    if seed % 2:
        how, text = spoiled(path.read_text(encoding="utf-8"), rng)
        while parses(text):
            how, text = spoiled(path.read_text(encoding="utf-8"), rng)
        path.write_bytes(text.encode("utf-8", "surrogatepass"))
        assert {key: value for key, value in config_module.load_settings().items() if key != "remote_devices"} == BEFORE, how
        config_module.save_settings(ALSO)
    else:
        how, read, left = "held by another program", Path.read_text, [rng.choice((1, 3, 10**6))]

        def held(self, *args, **more):
            if self == path and left[0]:
                left[0] -= 1
                raise PermissionError(13, "another program has it open")
            return read(self, *args, **more)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Path, "read_text", held)
            try:
                config_module.save_settings(ALSO)
            except OSError:
                pass  # said to the pilot, and nothing is written over
    kept = {key: value for key, value in config_module.load_settings().items() if key != "remote_devices"}
    assert kept in (BEFORE, {**BEFORE, **ALSO}), f"{how}: at the next save the settings became {kept}"


@pytest.mark.parametrize("beside", [b"", b"# caf\xe9\n", b"\xff\xfe\x00", b"\xef\xbb\xbf", b"OTHER=\x00\n", b"=\n\n==\n"])
def test_the_key_is_found_whatever_else_is_in_its_file_and_when_another_program_reads_it(tmp_path, monkeypatch, quick, beside):
    """Without it no spoken call is understood. The file is one people edit, in editors that write what they like."""
    path, read, left = tmp_path / ".env", Path.read_text, [3]
    path.write_bytes(beside + b"\nOPENROUTER_API_KEY=made-up\r\n" + beside)

    def held(self, *args, **more):
        if self == path and left[0]:
            left[0] -= 1
            raise PermissionError(13, "another program has it open")
        return read(self, *args, **more)

    assert config_module.openrouter_key() == "made-up"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "read_text", held)
        assert config_module.openrouter_key() == "made-up" and not left[0]
    if beside in (b"", b"\xef\xbb\xbf"):
        path.write_bytes(beside + b"OPENROUTER_API_KEY=made-up")
        monkeypatch.setattr(server, "PROJECT_DIR", tmp_path)
        server.save_key("another")
        assert config_module.openrouter_key() == "another", "a new key is entered, and the old one goes on being used"


def parses(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except (ValueError, RecursionError):
        return False


def test_a_setting_that_may_be_saved_does_not_stop_the_next_start():
    """The talk key: names the listener knows, names it does not, and what people may type."""
    from pynput import keyboard

    names = [*(key.name for key in keyboard.Key), "none", "a", "5", ".", "é", "f99", "ctrl", "hyper", "right ctrl", "caps", "space bar", "Ctrl_R", "ab",
             "_", "__class__", *(text for text in NASTY if isinstance(text, str))]  # fmt: skip
    allowed, broken = 0, []
    for name in names:
        try:
            changes = config_module.validate({"ptt": {"key": name}})
        except ValueError:
            continue
        allowed += 1
        try:
            PushToTalk(changes["ptt"]["key"])
        except Exception as error:
            broken.append(f"{name!r}: {error!r}")
    assert allowed > 30 and not broken, f"saved, and Pro ATC never starts again: {broken}"


# ---- what is read of an approach ---------------------------------------------------------------------------------------------------------

LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@pytest.mark.parametrize("kind", ["ILS", "LOC", "RNAV", "VOR", "NDB"])
def test_the_letter_of_an_approach_is_read_however_it_is_written(kind):
    words = {letter: [letter, say.PHONETIC[letter], say.PHONETIC[letter].upper()] for letter in LETTERS}
    for letter, forms in words.items():
        for form in forms:
            for text in (
                f"{kind} {form}",
                f"{kind}-{form}",
                f"{kind.lower()} {form}",
                *([f"RNAV (GPS) {form}", f"RNP {form}"] if kind == "RNAV" else []),
            ):
                got = Intent.from_dict({"intent": "request_approach", "approach": text})
                assert (got.approach, got.variant) == (kind, letter), (
                    f"{text!r} is read as {got.approach} {got.variant or 'with no letter'}"
                )
                again = Intent.from_dict(vars(got))
                assert again == got, "read back from the journal, it is another call"


@pytest.mark.parametrize("seed", range(5))
def test_a_call_read_twice_is_the_same_call(seed):
    """A call is cleaned as it comes from the model, and again from a click, the journal or a replay."""
    rng = random.Random(seed)
    for _ in range(300):
        value = dict(CALL)
        for _ in range(rng.randrange(4)):
            value = damaged(value, rng)[1]
            value = value if isinstance(value, dict) else dict(CALL)
        try:
            once = Intent.from_dict(value)
        except (TypeError, OverflowError):
            continue  # known, above
        assert Intent.from_dict(vars(once)) == once
        assert all(text.isprintable() and len(text) <= 200 for text in vars(once).values() if isinstance(text, str))


# ---- what the window lists --------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(6))
def test_the_window_lists_frequencies_to_tune_wherever_the_aircraft_is(tmp_path, monkeypatch, seed):
    """Made-up airports, some with no frequency at all, close together: the list is of the one the aircraft stands at, and
    in the air of one that has something to tune."""
    rng, lines = random.Random(seed), ["A", "1200 test"]
    fields_ = []
    for n in range(14):
        lat, lon = 51.0 + rng.uniform(-0.5, 0.5), rng.uniform(-0.8, 0.8)
        tuned = (
            [("1054", "Tower"), ("1053", "Ground")] if rng.random() < 0.35 else [("1051", "UNICOM")] if rng.random() < 0.2 else []
        )
        ident = f"EG{chr(65 + n)}{chr(65 + n)}"
        fields_.append((ident, lat, lon, bool(tuned)))
        lines += ["", f"1    100 0 0 {ident} Field{chr(65 + n)}",
                  f"100 45.00 1 1 0.25 1 3 0  09 {lat:.4f} {lon - 0.02:.4f} 0 0 3 2 1 0 27 {lat:.4f} {lon + 0.02:.4f} 0 0 3 2 1 0",
                  *(f"{code} {118000 + n * 200 + 25 * k} Field{chr(65 + n)} {name}" for k, (code, name) in enumerate(tuned))]  # fmt: skip
    (tmp_path / "apt.dat").write_text("\n".join([*lines, ""]), encoding="utf-8")
    build_index(tmp_path / "apt.dat", tmp_path / "a.sqlite")
    db = AirportDB(tmp_path / "a.sqlite")
    db.centers, db.metars = CenterIndex([]), None
    whole = WholeApp(tmp_path, monkeypatch, (db, Engine(db, seed=1, centers=db.centers), db.centers))
    try:
        session, tunable = whole.session, [each for each in fields_ if each[3]]
        for _ in range(40):
            standing = rng.random() < 0.5
            ident, lat, lon, _ = rng.choice(tunable)
            if not standing:
                lat, lon = lat + rng.uniform(-0.1, 0.1), lon + rng.uniform(-0.1, 0.1)
            khz = db.airport(rng.choice(tunable)[0]).freqs[0].khz if rng.random() < 0.6 else 135000
            session.bridge.state = {
                **at(lat, lon, 100 if standing else 3000, on_ground=standing),
                "com1_khz": khz,
                "zulu_seconds": 43200.0,
            }
            shown = server.build_state(session, db)["airport"]
            near = [each for each in tunable if distance_nm(lat, lon, each[1], each[2]) < 7.5]
            assert shown is not None or not near, (
                f"nothing to tune is shown {distance_nm(lat, lon, near[0][1], near[0][2]):.0f} miles from {near[0][0]}"
            )
            assert shown is None or shown["frequencies"], (
                f"{shown['ident']} is shown, which has no frequency, and {near and near[0][0]} is close"
            )
            # Of two fields side by side it is the one whose frequency is tuned.
            beside = [each[0] for each in tunable if distance_nm(lat, lon, each[1], each[2]) < 3]
            here = [each for each in beside if each == ident or khz == db.airport(each).freqs[0].khz]
            assert not standing or shown["ident"] in here, (
                f"standing at {ident}, the window lists the frequencies of {shown['ident']}"
            )
    finally:
        whole.close()


# ---- the record of a flight, and its review -------------------------------------------------------------------------------------------------------

LABELS = ("1050 {n} ATIS", "1051 {n} UNICOM", "1051 {n} CTAF", "1051 {n} TRAFFIC", "1054 {n} INFORMATION", "1054 {n} AFIS", "1054 {n} RADIO",
          "1054 {n} FISO", "1054 {n} MULTICOM", "1054 {n} TOWER", "1055 {n} APP", "1055 {n} DIRECTOR", "1055 {n} RADAR")  # fmt: skip


@pytest.mark.parametrize("label", LABELS)
def test_the_review_misses_a_controller_only_where_there_was_one(tmp_path, label):
    """The airport's stations as they are named in the sim's data: a flight that spoke to whoever is there is complete."""
    code, name = label.format(n="FIELD").split(" ", 1)
    text = ["A", "1200 test", "", "1    100 0 0 LFZZ Field", "100 45.00 1 1 0.25 1 3 0  09 51.0 5.33 0 0 3 2 1 0 27 51.0 5.37 0 0 3 2 1 0",
            f"{code} 118500 {name}", ""]  # fmt: skip
    (tmp_path / "apt.dat").write_text("\n".join(text), encoding="utf-8")
    build_index(tmp_path / "apt.dat", tmp_path / "a.sqlite")
    station = AirportDB(tmp_path / "a.sqlite").station(118500, 51.0, 5.3)
    if station is None or station.kind == "atis":
        return
    calls, records = [], [{"t": 1000.0, "type": "plan", "plan": {"origin": "EGXX", "destination": "LFZZ"}}]
    for n in range(20):
        lon, ground = 4.0 + n * 0.075, n >= 18
        context = {"tuned": "118.500", "station": station.callsign, "raw": {"lat": 51.0, "lon": lon, "on_ground": ground, "elevation_m": 900.0},
                   "aircraft": {"on_ground": ground}, "flight": {"phase": "arrival", "destination": "LFZZ"}}  # fmt: skip
        records.append({"t": 1000.0 + 30 * n, "type": "trace", "context": context})
        if n in (10, 15):
            calls.append({"t": 1001.0 + 30 * n, "type": "pilot", "text": "inbound", "source": "voice", "context": context})
    findings = [found["kind"] for found in health.check([*records, *calls], lambda ident: (51.0, 5.35))]
    assert not findings, f"the flight spoke to {station.callsign}, the only station there is, and is told: {findings}"


@pytest.mark.parametrize("seed", range(4))
def test_the_record_of_a_flight_says_what_the_real_traffic_was_doing(app, seed):
    """A sky with nobody in it, or a feed that had stopped: afterwards only the record can tell."""
    rng, session, kept = random.Random(seed), app.session, []
    session.log.note = lambda kind, context=None, **more: kept.append((kind, context))
    session.broadcaster.party = SimpleNamespace(note=dict)
    feed = session.real_traffic = realtraffic.RealTraffic(fetch=lambda *_: None, clock=lambda: 100.0)
    for n in range(8):
        feed.error, feed._last_ok = rng.choice(("", "the service answered 500", "ReadTimeout")), rng.choice((None, 40.0, 99.0))
        seen = [real(f"a{k}", 51.0, 0.5 + k / 10) for k in range(rng.randrange(4))]
        session.bridge.state = {**FLYING, "lat": 51.0 + n / 100, "real_traffic": seen}
        session.trace()
        told = kept[-1][1].get("traffic") or {}
        assert told.get("aircraft") == len(seen) and told.get("error") == feed.error, (
            f"{len(seen)} aircraft, {feed.error!r}: the record says {told}"
        )
        assert "age_s" in told and told["age_s"] == feed.status()["age_s"]


# ---- real aircraft, from a feed that comes and goes ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(12))
def test_a_real_aircraft_is_there_from_one_answer_to_the_next(seed):
    """The service has the same aircraft in every answer, and is asked more or less often as the flight goes."""
    rng, now = random.Random(seed), [1000.0]
    one = {**ONE, "seen_pos": 0.5, "gs": 0.0, "lat": 51.0, "lon": 0.0}
    feed = realtraffic.RealTraffic(
        fetch=lambda *_: realtraffic.Answer(realtraffic.parse({"ac": [one]}, now[0])), clock=lambda: now[0]
    )
    ways = {"high": at(51.0, 0.1, 35000), "low": at(51.0, 0.1, 5000), "ground": {**at(51.0, 0.1, on_ground=True), "groundspeed_ms": 8.0},
            "parked": {**at(51.0, 0.1, on_ground=True), "groundspeed_ms": 0.0}}  # fmt: skip
    raw, paused = ways["parked"], 0
    feed.observe(raw)
    feed.poll()
    for _ in range(900):
        now[0] += 1.0
        if rng.random() < 0.02:
            raw = ways[rng.choice(list(ways))]
        if rng.random() < 0.01:
            paused = 1 - paused
        seen = feed.observe({**raw, "paused": paused})["real_traffic"]
        assert seen, f"every real aircraft was gone from the map {now[0] - feed._last_ok:.0f} seconds after an answer that had it"
        if rng.random() < 0.7:
            feed.poll()


def arrival(rng: random.Random, off: float) -> list[tuple[float, float, float, float]]:
    """(lat, lon, feet, track) every fifteen seconds of a way in to runway 27 at Eastfield, that joins the final at a
    mile or two from `off` degrees to the side."""
    joins, step = rng.uniform(1.0, 2.0), 150 / 3600 * 15
    path, lat, lon = [], EAST_27[0], EAST_27[1]
    miles, track = 0.0, 270.0
    while miles < 24:
        path.append((lat, lon, 300 + 320 * miles, track))
        track = 270.0 if miles < joins else 270.0 + off
        lat, lon = realtraffic.move(lat, lon, (track + 180) % 360, step)
        miles += step
    return path[::-1]


@pytest.mark.parametrize("seed", range(16))
def test_a_real_arrival_is_sent_to_the_tower_once_and_cleared_to_land_once(tmp_path, seed):
    """Whatever way in it flies, and with answers of the feed that come without it."""
    rng = random.Random(seed)
    db, engine, approach, tower = make(tmp_path)
    path = arrival(rng, rng.choice((-1, 1)) * rng.choice((0.0, 30.0, 60.0, 90.0)))
    for station, words in ((approach, "contact Eastfield Tower"), (tower, "cleared to land")):
        radio, said, gone = Frequency(engine, station), [], 0
        for lat, lon, feet, track in path:
            # Low over the airport it is seen: what is not seen on its last miles nobody can clear to land.
            gone = gone - 1 if gone else rng.choice((0, 0, 0, 0, 0, 1, 2)) if feet > 2500 else 0
            there = [] if gone else [real("a1", lat, lon, feet, heading_true=track % 360, speed_kt=150, vertical_fpm=-800)]
            said += radio.hear(*there, after=15.0)[::2]
        made = sum(words in line for line in said)
        assert made == 1, f"a real arrival was told {words!r} {made} times: {said}"
