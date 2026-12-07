"""The AIRAC cycle of the sim's navigation data: which one it is, whether it is the one in force, and whether the
flight plan was made on the same one. Asked for after a plan made on a newer cycle named an arrival the sim did
not have; nothing is downloaded and nothing in X-Plane's folders is written."""

from datetime import date
from types import SimpleNamespace

import pytest

from proatc import airac, cli, replay, server
from proatc import config as config_module
from proatc.airac import NavData
from proatc.config import Config
from proatc.flightplan import FlightPlan, from_simbrief, manual
from proatc.procedures import parse_cifp
from proatc.server import AppServer, build_state
from tests.test_ifr import CIFP_EAST, CIFP_WEST, world  # noqa: F401  (a fixture)
from tests.test_state_errors import PARKED, session_at

DAY = date(2026, 12, 7)
NAVIGRAPH = NavData("2612", "Custom Data", "Navigraph")
SHIPPED = NavData("2406", "Resources/default data", "Navigraph")
HEADER = "I\n1200 Version - data cycle {cycle}, build 20261128, metadata FixXP1200. Copyright (c) 2026 {who}, Datasource X\n\n"


def xplane(tmp_path, custom: str | None = None, shipped: str | None = None, who: str = "Navigraph"):
    """An X-Plane folder with a waypoint file in either place, headed as the real ones are."""
    for folder, cycle in (("Custom Data", custom), ("Resources/default data", shipped)):
        if cycle is not None:
            (tmp_path / folder).mkdir(parents=True, exist_ok=True)
            (tmp_path / folder / "earth_fix.dat").write_text(HEADER.format(cycle=cycle, who=who), encoding="utf-8")
    return tmp_path


def test_the_cycle_in_force_follows_from_the_calendar():
    for day, ident, start, end in (
        ("2026-01-22", "2601", "2026-01-22", "2026-02-18"),
        ("2026-11-26", "2612", "2026-11-26", "2026-12-23"),
        ("2026-12-23", "2612", "2026-11-26", "2026-12-23"),  # its last day
        ("2026-12-24", "2613", "2026-12-24", "2027-01-20"),  # 2026 has thirteen
        ("2027-01-20", "2613", "2026-12-24", "2027-01-20"),  # a cycle keeps the year it began in
        ("2027-01-21", "2701", "2027-01-21", "2027-02-17"),
        ("2024-01-25", "2401", "2024-01-25", "2024-02-21"),  # before the day the count starts from
        ("2020-01-02", "2001", "2020-01-02", "2020-01-29"),
        ("2020-12-31", "2014", "2020-12-31", "2021-01-27"),  # a year with fourteen
    ):
        cycle = airac.on(date.fromisoformat(day))
        assert (cycle.ident, cycle.start.isoformat(), cycle.end.isoformat()) == (ident, start, end), day


def test_a_cycle_is_found_by_its_name():
    assert airac.named("2612").start == date(2026, 11, 26) and airac.named("2613").start == date(2026, 12, 24)
    assert airac.named("2014").start == date(2020, 12, 31) and airac.named("2406").start == date(2024, 6, 13)
    for no_such in ("2614", "2600", "26", "261a", "", "26122", "²612"):
        assert airac.named(no_such) is None, no_such
    assert airac.behind("2612", DAY) == 0 and airac.behind("2611", DAY) == 1 and airac.behind("2613", DAY) == -1
    assert airac.behind("2406", DAY) == 32 and airac.behind("nope", DAY) is None
    for ident in ("2001", "2014", "2401", "2612", "2613", "2701"):  # a name leads back to itself
        assert airac.on(airac.named(ident).start).ident == ident


def test_the_sims_cycle_is_read_from_the_file_the_waypoints_come_from(tmp_path):
    assert airac.installed(None) is None and airac.installed(tmp_path) is None  # no folder, and no data in it
    root = xplane(tmp_path, shipped="2406")
    assert airac.installed(root) == NavData("2406", "Resources/default data", "Navigraph")
    assert not airac.installed(root).custom
    xplane(tmp_path, custom="2612", who="Some Provider")  # an update replaces X-Plane's own data
    found = airac.installed(str(root))
    assert found == NavData("2612", "Custom Data", "Some Provider") and found.custom
    (root / "Custom Data" / "earth_fix.dat").write_text("I\n1200 Version\n\n", encoding="utf-8")
    assert airac.installed(root) == NavData("", "Custom Data", "")  # a file that does not say
    (root / "Custom Data" / "FAACIFP18").write_text("HDR", encoding="utf-8")
    assert airac.installed(root).also == ("FAACIFP18",)


def test_the_line_under_this_computer_says_the_cycle_and_whether_it_is_in_force():
    assert airac.computer_check(None) is None
    current = airac.computer_check(NAVIGRAPH, DAY)
    assert current == {
        "id": "navdata",
        "label": "Navigation data",
        "ok": True,
        "text": "AIRAC 2612, from X-Plane's Custom Data folder (Navigraph): in force until 23 December 2026.",
        "fix": "",
    }
    old = airac.computer_check(SHIPPED, DAY)
    assert old["ok"] is None  # not a fault: the sim flies on it as it is
    assert old["text"].startswith(
        "AIRAC 2406, the data that came with X-Plane: 32 cycles behind the one in force (2612, since 26 November 2026)."
    )
    assert "A flight plan made on a newer cycle" in old["text"] and old["fix"] == airac.FIX
    one = airac.computer_check(NavData("2611", "Custom Data"), DAY)
    assert one["text"].startswith("AIRAC 2611, from X-Plane's Custom Data folder: 1 cycle behind")
    early = airac.computer_check(NavData("2613", "Custom Data", "Navigraph"), DAY)
    assert early["ok"] is True and early["fix"] == ""
    assert early["text"].endswith("it takes effect on 24 December 2026. In force today: 2612.")
    undated = airac.computer_check(NavData("", "Custom Data", ""), DAY)
    assert undated["ok"] is None and "does not say which AIRAC cycle" in undated["text"]


def test_a_file_x_plane_loads_and_pro_atc_does_not_read_is_said():
    faa = airac.computer_check(NavData("2612", "Custom Data", "Navigraph", ("FAACIFP18",)), DAY)
    assert faa["ok"] is None and "in force until 23 December 2026." in faa["text"]
    assert "X-Plane also loads Custom Data/FAACIFP18" in faa["text"] and "Pro ATC does not read it" in faa["text"]
    whole = airac.computer_check(NavData("2612", "Custom Data", "Navigraph", ("earth_424.dat", "FAACIFP18")), DAY)
    assert "earth_424.dat in place of these files" in whole["text"] and "FAACIFP18" not in whole["text"]


def test_the_window_is_given_the_cycle_its_dates_and_how_far_behind_it_is():
    assert airac.status(NAVIGRAPH, DAY) == {
        "cycle": "2612", "from": "2026-11-26", "to": "2026-12-23", "current": "2612", "behind": 0, "source": "custom",
    }  # fmt: skip
    assert airac.status(SHIPPED, DAY) == {
        "cycle": "2406", "from": "2024-06-13", "to": "2024-07-10", "current": "2612", "behind": 32, "source": "default",
    }  # fmt: skip
    assert airac.status(NavData("", "Custom Data"), DAY) == {
        "cycle": "", "from": "", "to": "", "current": "2612", "behind": None, "source": "custom",
    }  # fmt: skip


def plan(cycle: str | None, **more) -> FlightPlan:
    return FlightPlan("EGXX", "LFXX", ["ALFAX", "UL9", "BRAVO"], 36000, source="simbrief", airac=cycle, **more)


def sim_procedures(ident: str):
    return parse_cifp({"EGXX": CIFP_WEST, "LFXX": CIFP_EAST}.get(ident, []))


def test_a_plan_made_on_another_cycle_than_the_sims_data_is_warned_about():
    assert airac.plan_warning(NAVIGRAPH, plan("2612")) == ""  # the same cycle
    assert airac.plan_warning(NAVIGRAPH, plan(None)) == "" and airac.plan_warning(NAVIGRAPH, None) == ""
    assert airac.plan_warning(NAVIGRAPH, manual("LFXX", "360")) == ""  # typed in: no cycle to compare
    assert airac.plan_warning(None, plan("2613")) == ""  # no data found
    assert airac.plan_warning(NavData("", "Custom Data"), plan("2613")) == ""  # data that does not say
    assert airac.plan_warning(NAVIGRAPH, plan("2614")) == ""  # not a cycle
    assert airac.plan_warning(NAVIGRAPH, plan("2613")) == (
        "This flight plan was made on AIRAC 2613, newer than the sim's navigation data (AIRAC 2612). "
        "A waypoint or a procedure in the plan can be missing or different in the sim."
    )
    assert "AIRAC 2003, older than the sim's navigation data (AIRAC 2612)" in airac.plan_warning(NAVIGRAPH, plan("2003"))


def test_a_filed_arrival_or_departure_the_sim_does_not_have_is_named():
    filed = plan("2613", sid="ALFA1A", star="delt1e")  # both in the sim's data, whatever the case
    assert "Not in the sim's data" not in airac.plan_warning(NAVIGRAPH, filed, sim_procedures)
    renamed = plan("2613", sid="ALFA1A", star="DELT2E")
    assert airac.plan_warning(NAVIGRAPH, renamed, sim_procedures).endswith(
        "in the sim. Not in the sim's data: the arrival DELT2E at LFXX."
    )
    both = plan("2613", sid="ALFA9W", star="DELT2E")
    assert airac.plan_warning(NAVIGRAPH, both, sim_procedures).endswith(
        "Not in the sim's data: the departure ALFA9W at EGXX and the arrival DELT2E at LFXX."
    )
    assert "Not in the sim's data" not in airac.plan_warning(NAVIGRAPH, both)  # nothing to look them up in
    assert airac.plan_warning(NAVIGRAPH, plan("2612", star="DELT2E"), sim_procedures) == ""  # the same cycle: not asked


def test_simbriefs_cycle_is_kept_with_the_plan():
    briefing = {
        "general": {"route": "ALFAX UL9 BRAVO", "initial_altitude": "36000"},
        "origin": {"icao_code": "EGXX"},
        "destination": {"icao_code": "LFXX"},
    }
    made = from_simbrief({**briefing, "params": {"airac": "2612", "units": "kgs"}})
    assert made.airac == "2612" and made.summary()["airac"] == "2612"
    for junk in ({}, {"params": {}}, {"params": {"airac": {}}}, {"params": {"airac": "current"}}, {"params": "2612"},
                 {"params": {"airac": "26120"}}, {"params": {"airac": " "}}):  # fmt: skip
        made = from_simbrief({**briefing, **junk})
        assert made.airac is None and "airac" not in made.summary(), junk
    assert manual("LFXX", "360").airac is None


def test_a_saved_flight_is_replayed_with_or_without_a_cycle_in_its_plan(world):  # noqa: F811
    _, engine, _ = world
    replay._set_plan(engine, {"origin": "EGXX", "destination": "LFXX", "route": "ALFAX UL9 BRAVO", "source": "simbrief"})
    assert engine.flight.plan.airac is None and engine.flight.plan.route == ["ALFAX", "UL9", "BRAVO"]
    replay._set_plan(engine, {"origin": "EGXX", "destination": "LFXX", "route": "ALFAX", "airac": "2612"})
    assert engine.flight.plan.airac == "2612"


def test_the_window_is_sent_the_cycle_the_plans_cycle_and_the_warning(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    monkeypatch.setattr(airac, "today", lambda: DAY)
    read = []
    monkeypatch.setattr(server, "load_procedures", lambda root, ident: read.append(ident) or sim_procedures(ident))
    session, db = session_at(world, PARKED)
    assert build_state(session, db)["navdata"] is None  # no data found: the rest of the window is as before
    session.navdata = NAVIGRAPH
    session.engine.set_plan(manual("LFXX", "360"))
    assert build_state(session, db)["navdata"] == {
        "cycle": "2612", "from": "2026-11-26", "to": "2026-12-23", "current": "2612", "behind": 0, "source": "custom",
        "plan": "", "warning": "",
    }  # fmt: skip
    session.engine.set_plan(plan("2613", star="DELT2E"))
    for _ in range(3):
        state = build_state(session, db)
    assert state["plan"]["airac"] == "2613" and state["navdata"]["plan"] == "2613"
    assert state["navdata"]["warning"].endswith("Not in the sim's data: the arrival DELT2E at LFXX.")
    assert read == ["LFXX"]  # worked out once for a plan, not with every state
    session.engine.set_plan(None)
    assert build_state(session, db)["navdata"]["warning"] == ""
    assert "navdata" in server.for_remote(state)  # a phone shows the plan card too


def test_a_simbrief_plan_on_another_cycle_is_said_when_it_is_loaded(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    db, engine, _ = world
    app = AppServer(Config(), port=0, token="t")
    app.session.db, app.session.engine, app.session.ready = db, engine, True
    app.session.navdata = NAVIGRAPH
    said = []
    app.emit = lambda event, *rest, **more: said.append(event)
    monkeypatch.setattr(server, "save_settings", lambda changes: None)
    monkeypatch.setattr(server, "load_procedures", lambda root, ident: sim_procedures(ident))
    monkeypatch.setattr(server, "fetch_simbrief", lambda user: plan("2613", star="DELT2E"))
    app._command({"cmd": "simbrief", "user": "someone"})
    assert [event["text"] for event in said] == [
        "Flight plan loaded from SimBrief: EGXX to LFXX.",
        "This flight plan was made on AIRAC 2613, newer than the sim's navigation data (AIRAC 2612). A waypoint or a "
        "procedure in the plan can be missing or different in the sim. Not in the sim's data: the arrival DELT2E at LFXX.",
    ]
    said.clear()
    monkeypatch.setattr(server, "fetch_simbrief", lambda user: plan("2612", star="DELT2E"))
    app._command({"cmd": "simbrief", "user": "someone"})
    assert [event["text"] for event in said] == ["Flight plan loaded from SimBrief: EGXX to LFXX."]  # the same cycle


def test_the_command_line_says_the_same_sentence(tmp_path, monkeypatch, capsys):
    from proatc import navdata

    root = xplane(tmp_path, shipped="2406")
    apt = root / "Global Scenery" / "Global Airports" / "Earth nav data" / "apt.dat"
    monkeypatch.setattr(navdata, "find_apt_dat", lambda path=None: apt)
    monkeypatch.setattr(airac, "today", lambda: DAY)
    config = SimpleNamespace(sim=SimpleNamespace(xplane_path=None))
    assert cli.cmd_airac(config) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("AIRAC 2406, the data that came with X-Plane: 32 cycles behind") and airac.FIX in printed
    (root / "Resources" / "default data" / "earth_fix.dat").unlink()
    assert cli.cmd_airac(config) == 1 and "No navigation data found" in capsys.readouterr().out

    def missing(path=None):
        raise FileNotFoundError("Could not find X-Plane's apt.dat.")

    monkeypatch.setattr(navdata, "find_apt_dat", missing)
    assert cli.cmd_airac(config) == 1


@pytest.mark.parametrize("day", ["2026-12-07", "2031-03-03", "2001-06-06"])
def test_every_day_is_in_exactly_one_cycle_of_twenty_eight_days(day):
    cycle = airac.on(date.fromisoformat(day))
    assert cycle.start <= date.fromisoformat(day) <= cycle.end and (cycle.end - cycle.start).days == 27
    assert airac.named(cycle.ident) == cycle


FAA_FILE = "HDR01FAACIFP18      001P01320397409{cycle}  05-NOV-202612:30:21  U.S.A. DOT FAA\nHDR02\n"


def test_the_faas_file_of_another_cycle_is_a_fault_because_x_plane_does_not_start_with_it(tmp_path):
    # X-Plane 12.4.2, with the FAA's current file put beside the data it came with, as X-Plane's own read-me says to:
    # "Loading navigational data failed: Cycle mismatch between earth_fix.dat (2406) and FAACIFP18 (2604)".
    root = xplane(tmp_path, shipped="2406")
    (root / "Custom Data").mkdir()
    (root / "Custom Data" / "FAACIFP18").write_text(FAA_FILE.format(cycle="2604"), encoding="ascii")
    found = airac.installed(root)
    assert (found.cycle, found.faa, found.also, found.refused) == ("2406", "2604", ("FAACIFP18",), True)
    check = airac.computer_check(found, DAY)
    assert check["ok"] is False and check["fix"] == airac.FAA_FIX and "Delete the file FAACIFP18" in check["fix"]
    assert check["text"] == (
        "X-Plane will not load its navigation data. Custom Data/FAACIFP18 (the FAA's procedures for the United "
        "States) is from AIRAC 2604, and the rest of the data, the data that came with X-Plane, is from AIRAC 2406. "
        "X-Plane merges the two only when they are from the same cycle: with these it stops while starting, with "
        '"Loading navigational data failed".'
    )
    # Beside an update that has lapsed, the same.
    lapsed = airac.computer_check(NavData("2610", "Custom Data", "Navigraph", ("FAACIFP18",), "2612"), DAY)
    assert lapsed["ok"] is False and "from X-Plane's Custom Data folder (Navigraph), is from AIRAC 2610" in lapsed["text"]


def test_the_faas_file_of_the_same_cycle_is_not_a_fault(tmp_path):
    root = xplane(tmp_path, custom="2612")
    (root / "Custom Data" / "FAACIFP18").write_text(FAA_FILE.format(cycle="2612"), encoding="ascii")
    found = airac.installed(root)
    assert found.faa == "2612" and not found.refused
    check = airac.computer_check(found, DAY)
    assert check["ok"] is None and "X-Plane also loads Custom Data/FAACIFP18" in check["text"]
    # One that does not say its cycle is left as a question, and so is one X-Plane does not read: with a whole
    # database in earth_424.dat it loads nothing else.
    assert not NavData("2612", "Custom Data", "Navigraph", ("FAACIFP18",), "").refused
    assert not NavData("2406", "Custom Data", "", ("earth_424.dat", "FAACIFP18"), "2612").refused
    assert not NavData("", "Custom Data", "", ("FAACIFP18",), "2612").refused


def test_old_data_is_told_the_faas_free_file_is_no_way_to_update_it():
    old = airac.computer_check(SHIPPED, DAY)
    assert "FAACIFP18" in old["fix"] and "only beside data of the same cycle" in old["fix"]
