"""The traffic map's data, as the window is sent it, and the session's switch for real traffic."""

import json
from types import SimpleNamespace

from proatc import config as config_module
from proatc import realtraffic
from proatc.atis import AtisBook
from proatc.config import Config, load_config, load_settings, save_overrides, validate
from proatc.server import build_state, for_remote
from proatc.voice_loop import Session
from tests.test_radio_loop import FakeBridge
from tests.test_realism import APRON, ground_world, taxiing


def answer(*records) -> realtraffic.Answer:
    return realtraffic.Answer(realtraffic.parse({"ac": list(records)}, 0.0))


def record(ident: str, lat: float, lon: float, **more) -> dict:
    return {"hex": ident, "type": "adsb_icao", "lat": lat, "lon": lon, "alt_baro": 3000, "gs": 180.0, "track": 270.0,
            "baro_rate": -600, "seen_pos": 1.0, "flight": "TST123 ", "r": "N123AB", "t": "B738", **more}  # fmt: skip


def a_session(tmp_path, monkeypatch, feed=None):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    db, engine, _ = ground_world(tmp_path)
    state = {**taxiing(*APRON), "com1_khz": 121700, "zulu_seconds": 45000.0, "wx_qnh_pas": 101325.0,
             "wx_wind_alt_m": [30.0], "wx_wind_kt": [10.0], "wx_wind_dir": [270.0], "wx_visibility_sm": 10.0,
             "tcas_lat": [0.0, APRON[0] + 0.02], "tcas_lon": [0.0, APRON[1]], "tcas_ele_m": [0.0, 600.0],
             "tcas_heading": [0.0, 90.0], "tcas_on_ground": [0, 0]}  # fmt: skip
    session = Session(Config(), emit=lambda event: None)
    session.bridge, session.db, session.book, session.engine = FakeBridge(state), db, AtisBook(), engine
    session.stt, session.ready = SimpleNamespace(device="cpu"), True
    if feed is not None:
        session.real_traffic = feed
        feed.observe(state)
        feed.poll()
        session.bridge.state = feed.observe(state)
    return session, db, state


def test_while_real_traffic_is_off_the_map_has_no_real_aircraft_and_says_so(tmp_path, monkeypatch):
    session, db, _ = a_session(tmp_path, monkeypatch)
    state = build_state(session, db)
    assert state["traffic"]["status"]["off"] is True and state["traffic"]["status"]["attribution"] == ""
    assert [target["id"] for target in state["traffic"]["targets"]] == ["sim1"]  # the sim's own, as before
    assert session.real_traffic is None  # drawing the map does not switch the feed on (tests/test_route_map.py)
    assert state["settings"]["values"]["atc"]["real_traffic"] is False  # off unless switched on


def test_the_traffic_map_shows_real_aircraft_the_sims_own_and_the_airport(tmp_path, monkeypatch):
    here = APRON
    feed = realtraffic.RealTraffic(
        fetch=lambda *_: answer(
            record("abc001", here[0] + 0.05, here[1] + 0.1),
            record("abc002", here[0], here[1], alt_baro="ground", true_heading=90.0, gs=0.0, flight="TST456"),  # on the stand
        ),
        clock=lambda: 0.0,
    )
    session, db, _ = a_session(tmp_path, monkeypatch, feed)
    view = build_state(session, db)["traffic"]
    json.dumps(view)  # all of it can be sent
    by_id = {target["id"]: target for target in view["targets"]}
    assert by_id["abc001"]["callsign"] == "TST123" and by_id["abc001"]["kind"] == "B738" and by_id["abc001"]["alt"] == 3000
    assert by_id["abc001"]["ignored"] == "" and by_id["abc001"]["hdg"] == 270 and not by_id["abc001"]["ground"]
    assert by_id["abc002"]["ignored"] == "at your position" and by_id["abc002"]["alt"] is None
    assert by_id["sim1"]["sim"] is True and by_id["sim1"]["alt"] == round(600 / 0.3048 / 25) * 25
    assert [target["nm"] for target in view["targets"]] == sorted(target["nm"] for target in view["targets"])
    assert view["own"]["on_ground"] is True and abs(view["own"]["lat"] - here[0]) < 1e-4
    assert view["status"]["source"] == "adsb.lol" and "ODbL" in view["status"]["attribution"] and view["status"]["count"] == 2
    assert view["status"]["waiting"] == {}
    airport = next(airport for airport in view["airports"] if airport["ident"] == "EGXX")
    assert airport["runways"] and len(airport["runways"][0]) == 2 and len(airport["runways"][0][0]) == 3
    assert "traffic" in for_remote(build_state(session, db))  # a phone or tablet shows the map too


def test_an_aircraft_the_controller_is_acting_on_is_marked_on_the_map(tmp_path, monkeypatch):
    here = APRON
    feed = realtraffic.RealTraffic(fetch=lambda *_: answer(record("abc001", here[0] + 0.05, here[1] + 0.1)), clock=lambda: 0.0)
    session, db, _ = a_session(tmp_path, monkeypatch, feed)
    session.engine.fit._against["abc001"] = ("holding you", session.engine.now())
    view = build_state(session, db)["traffic"]
    assert next(target for target in view["targets"] if target["id"] == "abc001")["role"] == "holding you"


def test_real_traffic_is_a_setting_the_app_may_change_and_starts_off():
    assert Config().atc.real_traffic is False
    assert validate({"atc": {"real_traffic": True}}) == {"atc": {"real_traffic": True}}


def test_switching_real_traffic_on_and_off_adds_and_removes_it_from_what_is_read(tmp_path, monkeypatch):
    session, _, _ = a_session(tmp_path, monkeypatch)
    said = []
    session._sink = said.append
    monkeypatch.setattr(realtraffic.RealTraffic, "start", lambda self: None)  # no thread, and so no request
    session.use_real_traffic(True)
    assert session.real_traffic is not None and session.bridge.overlay == session.real_traffic.observe
    assert any("adsb.lol" in event.get("text", "") for event in said)
    assert session.real_traffic.budget is not None  # without a key, the day's requests are counted
    session.use_real_traffic(False)
    assert session.real_traffic is None and session.bridge.overlay is None


def test_a_saved_feed_is_played_instead_of_asking_the_service(tmp_path, monkeypatch):
    session, _, _ = a_session(tmp_path, monkeypatch)
    saved = tmp_path / "feed.jsonl"
    realtraffic.write_recording(saved, APRON[0], APRON[1], 40, [(0.0, [record("abc001", APRON[0] + 0.05, APRON[1])])])
    session.config.atc.real_traffic_file = str(saved)
    monkeypatch.setattr(realtraffic.RealTraffic, "start", lambda self: None)
    session.use_real_traffic(True)
    assert session.real_traffic.recording is not None and session.real_traffic.budget is None
    assert session.real_traffic.status()["recorded"] is True


def test_the_switch_is_remembered_where_an_older_app_sharing_the_folder_does_not_trip_on_it(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    save_overrides({"atc": {"real_traffic": True, "chatter": "off"}})
    settings = load_settings()
    assert settings["config"] == {"atc": {"chatter": "off"}}  # all an app that does not know real traffic reads
    assert settings["config_newer"] == {"atc": {"real_traffic": True}}
    config = load_config()
    assert config.atc.real_traffic is True and config.atc.chatter == "off"
    save_overrides({"atc": {"real_traffic": False}})
    assert load_config().atc.real_traffic is False and load_settings()["config"] == {"atc": {"chatter": "off"}}


def test_a_saved_feed_and_the_switch_can_be_given_for_one_run_without_touching_any_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    assert load_config().atc.real_traffic is False and load_config().atc.real_traffic_file == ""
    monkeypatch.setenv("PROATC_REAL_TRAFFIC", "1")
    monkeypatch.setenv("PROATC_REAL_TRAFFIC_FILE", "somewhere/feed.jsonl")
    config = load_config()
    assert config.atc.real_traffic is True and config.atc.real_traffic_file == "somewhere/feed.jsonl"
    assert not (tmp_path / "settings.json").exists()
