"""The briefing SimBrief sends, as the window shows it: what is read, what is left out, and who never gets it."""

import copy
import json
import random

from proatc import briefing, server
from proatc import config as config_module
from proatc.engine import Engine
from proatc.flightplan import from_simbrief, manual
from proatc.server import REMOTE_COMMANDS, AppServer, build_state
from tests.test_ifr import world  # noqa: F401
from tests.test_state_errors import PARKED, session_at

# The shape of a real one (every value is text, a missing one {}), with invented airports.
OFP = {
    "params": {"request_id": "1", "user_id": "7654321", "time_generated": "1797333151", "units": "kgs", "airac": "2612",
               "xml_file": "https://example.invalid/7654321.xml"},
    "general": {"route": "ALFAX UL9 BRAVO UM605 DELTA", "initial_altitude": "36000", "stepclimb_string": "EGXX/0360/BRAVO/0380",
                "costindex": "30", "cruise_mach": ".78", "cruise_tas": "450", "avg_wind_comp": "-12", "avg_temp_dev": "-0",
                "route_distance": "612", "sid_ident": "ALFA1W", "star_ident": {}, "dx_rmk": "NONE"},
    "origin": {"icao_code": "EGXX", "name": "WESTFIELD", "plan_rwy": "27", "elevation": "83", "trans_alt": "06000",
               "trans_level": "07000", "metar": "EGXX 151120Z 25009KT 9999\n Q1013", "taf": {}},
    "destination": {"icao_code": "LFXX", "name": "EASTFIELD", "plan_rwy": "09L", "elevation": "-11", "metar": {}},
    "alternate": [{"icao_code": "EGYY", "name": "NORTHFIELD", "cruise_altitude": "26000", "distance": "185", "ete": "2762",
                   "burn": "1163", "route": "DCT NOVEM DCT"}, {"icao_code": {}}],
    "navlog": {"fix": [
        {"ident": "ALFAX", "name": "ALFAX", "type": "wpt", "stage": "CLB", "via_airway": "ALFA1W", "altitude_feet": "6100",
         "distance": "12", "track_mag": "87", "wind_dir": "248", "wind_spd": "023", "time_total": "240", "fuel_plan_onboard": "8200",
         "frequency": {}},
        {"ident": "TOC", "name": "TOP OF CLIMB", "type": "ltlg", "stage": "CRZ", "via_airway": "UL9", "altitude_feet": "36000",
         "time_total": "1200", "fuel_plan_onboard": "7000"},
    ]},
    "fuel": {"taxi": "200", "enroute_burn": "4100", "contingency": "205", "alternate_burn": "1163", "reserve": "1100", "etops": "0",
             "extra": "0", "plan_ramp": "6768", "plan_takeoff": "6568", "plan_landing": "2468"},
    "weights": {"pax_count": "150", "cargo": "2000", "est_zfw": "58000", "max_zfw": "62500", "est_tow": "64568", "max_tow": "77000",
                "est_ldw": "60468", "max_ldw": "66000"},
    "times": {"est_out": "1797338700", "est_off": "1797339900", "est_on": "1797345000", "est_in": "1797345600",
              "est_time_enroute": "5100", "est_block": "6900"},
    "atc": {"callsign": "BAW123"},
    "aircraft": {"icaocode": "A320", "name": "A320-200", "reg": "G-ABCD"},
}  # fmt: skip


def test_a_briefing_is_read_in_figures_the_window_can_show():
    read = briefing.read(OFP)
    assert read["times"] == {"out": 1797338700, "off": 1797339900, "on": 1797345000, "in": 1797345600, "airborne_s": 5100,
                             "block_s": 6900}  # fmt: skip
    assert read["fuel"]["ramp"] == 6768 and read["fuel"]["etops"] == 0 and read["units"] == "kg"
    assert read["weights"]["tow"] == 64568 and read["weights"]["max_tow"] == 77000
    assert read["cruise"]["steps"] == [{"from": "EGXX", "level_ft": 36000}, {"from": "BRAVO", "level_ft": 38000}]
    assert read["cruise"]["mach"] == 0.78 and read["cruise"]["wind_component_kt"] == -12
    assert read["points"][0] == {
        "ident": "ALFAX", "name": "ALFAX", "via": "ALFA1W", "stage": "CLB", "altitude_ft": 6100, "distance_nm": 12, "track": 87,
        "wind_dir": 248, "wind_kt": 23, "time_s": 240, "fuel": 8200,
    }  # fmt: skip
    assert [each["ident"] for each in read["alternates"]] == ["EGYY"] and read["alternates"][0]["fuel"] == 1163
    assert read["origin"]["metar"] == "EGXX 151120Z 25009KT 9999 Q1013" and "taf" not in read["origin"]
    assert read["destination"]["elevation_ft"] == -11 and read["aircraft"]["registration"] == "G-ABCD"
    assert briefing.read({**OFP, "params": {**OFP["params"], "units": "lbs"}})["units"] == "lb"


def test_one_alternate_and_one_waypoint_are_given_as_themselves_not_as_lists():
    single = {**OFP, "alternate": OFP["alternate"][0], "navlog": {"fix": OFP["navlog"]["fix"][0]}}
    read = briefing.read(single)
    assert len(read["alternates"]) == len(read["points"]) == 1
    none = briefing.read({**OFP, "alternate": {}, "navlog": {}})
    assert "alternates" not in none and "points" not in none


def test_the_account_it_came_from_is_not_in_it():
    assert "7654321" not in json.dumps(briefing.read(OFP))


def test_its_id_changes_with_what_it_says_and_only_then():
    first = briefing.read(OFP)["id"]
    assert briefing.read(copy.deepcopy(OFP))["id"] == first
    assert briefing.read({**OFP, "fuel": {**OFP["fuel"], "plan_ramp": "7000"}})["id"] != first


def test_a_briefing_with_nothing_more_than_a_route_has_nothing_to_open():
    bare = {"general": {"route": "ALFAX"}, "origin": {"icao_code": "EGXX"}, "destination": {"icao_code": "LFXX"}}
    assert briefing.read(bare) is None and from_simbrief(bare).briefing is None
    assert briefing.read(None) is None and briefing.read([]) is None and manual("LFXX", "360").briefing is None


JUNK = (None, {}, [], "", " ", "NaN", "inf", "-1e400", "99999999999999999999", -1, 0, 1.5, True, [{}], {"a": 1}, "x" * 50000, "M", "P",
        [None], "0/0/0", "\x00", [[1]])  # fmt: skip


def _paths(value, path=()):
    yield path
    if isinstance(value, dict | list):
        for key, inner in value.items() if isinstance(value, dict) else enumerate(value):
            yield from _paths(inner, (*path, key))


def _numbers_are_real(value) -> bool:
    if isinstance(value, dict | list):
        return all(_numbers_are_real(inner) for inner in (value.values() if isinstance(value, dict) else value))
    return value is not None and (not isinstance(value, float) or abs(value) < 1e9)


def test_whatever_a_field_holds_the_plan_still_loads_and_the_rest_is_shown():
    """Every field in turn, and then thousands at random, holds something it never should."""
    paths = [path for path in _paths(OFP) if path]
    rng = random.Random(7)
    broken = [[(path, junk)] for path in paths for junk in JUNK]
    broken += [[(rng.choice(paths), rng.choice(JUNK)) for _ in range(rng.randint(2, 12))] for _ in range(3000)]
    for changes in broken:
        data = copy.deepcopy(OFP)
        for path, junk in changes:
            inside = data
            try:
                for key in path[:-1]:
                    inside = inside[key]
                inside[path[-1]] = junk
            except (KeyError, IndexError, TypeError):
                continue  # an earlier change took away what this one would have changed
        read = briefing.read(data)
        text = json.dumps(read, allow_nan=False)
        assert len(text) < 60_000 and (read is None or _numbers_are_real(read)), changes


def test_the_controllers_the_journal_and_the_model_never_get_it(world):  # noqa: F811
    db, engine, _ = world
    plan = from_simbrief(OFP)
    assert plan.briefing and "briefing" not in plan.summary() and "briefing" not in repr(plan)
    without = from_simbrief({key: OFP[key] for key in ("params", "general", "origin", "destination", "alternate", "atc")})
    assert plan.summary() == without.summary() and plan == without  # a plan is the same with it or without
    assert isinstance(engine, Engine)
    engine.set_plan(plan)
    assert "briefing" not in json.dumps(engine.summary())


def test_the_window_is_told_there_is_one_and_gets_it_when_it_asks(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    session, db = session_at(world, PARKED)
    session.engine.set_plan(manual("LFXX", "360"))
    assert "briefing" not in build_state(session, db)["plan"]
    plan = from_simbrief(OFP)
    session.engine.set_plan(plan)
    state = build_state(session, db)
    assert state["plan"]["briefing"] == plan.briefing["id"] and "points" not in json.dumps(state["plan"])

    app = AppServer(config_module.Config(), port=0, token="t")
    app.session = session
    sent, window = [], object()
    monkeypatch.setattr(app, "_to", lambda connection, message: sent.append((connection, message)))
    app._command({"cmd": "briefing"}, connection=window)
    assert sent == [(window, {"type": "briefing", **plan.briefing})]  # to the window that asked, and to no other
    session.engine.set_plan(None)
    app._command({"cmd": "briefing"}, connection=window)
    assert len(sent) == 1
    assert "briefing" in REMOTE_COMMANDS  # a tablet beside the sim is where it is read
    assert "briefing" in server.for_remote(state)["plan"]
