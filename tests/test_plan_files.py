"""Flight plans from files (planfile.py): what is read from them, what is refused, which are offered to whom, and that a
flight loaded from one is the flight SimBrief would have given.

No file here was written by Navigraph or any other planner, whose data is not ours to publish: `written` writes them the same
way, with the ways each planner is known to go astray."""

import json
import os
import random
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from proatc import config as config_module
from proatc import planfile, server
from proatc.airways import coordinate, expand, parse_airways
from proatc.flightplan import FlightPlan, PlanError, manual
from proatc.navdata import AirportDB
from proatc.navfix import NavFix
from proatc.planfile import PlanFiles, position_name, read
from proatc.server import AppServer, build_state, plan_files_view
from tests.hostile import spoiled
from tests.test_ifr import world  # noqa: F401  (a fixture)
from tests.test_state_errors import PARKED, session_at

FIXES = {"ALFAX": (50.0, 0.0), "BRAVO": (50.0, 1.0), "CHARL": (50.0, 2.0), "DELTA": (50.0, 3.0), "ECHOS": (50.0, 4.0),
         "DM452": (50.5, 2.0)}  # fmt: skip
NAVFIX = NavFix(fixes={name: [place] for name, place in FIXES.items()})


def airway_rows(*ways: tuple[str, str]) -> list[str]:
    """Airways as the sim's `earth_awy.dat` has them: ("J1", "ALFAX BRAVO")."""
    return [f"{a} XX 11 {b} XX 11 N 1 180 450 {name}" for name, along in ways
            for a, b in zip(along.split(), along.split()[1:], strict=False)]  # fmt: skip


AIRWAYS = parse_airways(airway_rows(("J1", "ALFAX BRAVO CHARL DELTA"), ("J2", "DELTA ECHOS")))


def written(points=(), origin="EGXX", destination="LFXX", cycle="2612", count=None, rows_for_airports=True, **said) -> str:
    """A `.fms` file. points: (name, the airway to it, feet, kind, position); the last ones may be left out."""
    rows = []
    for point in points:
        name, via, feet, kind, place = (*point, *("DRCT", 0, 11, None)[len(point) - 1 :])
        lat, lon = place or FIXES[name]
        rows.append(f"{kind} {name} {via} {feet:.6f} {lat:.6f} {lon:.6f}")
    if rows_for_airports:
        rows = [f"1 {origin} ADEP 0.000000 51.0 -1.0", *rows, f"1 {destination} ADES 0.000000 49.0 2.5"]
    head = ["I", "1100 Version", f"CYCLE {cycle}", f"ADEP {origin}", f"ADES {destination}",
            *(f"{name} {value}" for name, value in said.items()), f"NUMENR {len(rows) if count is None else count}"]  # fmt: skip
    return "\n".join(head + rows) + "\n"


# ---- reading --------------------------------------------------------------------------------


def test_everything_the_controllers_use_is_read():
    text = written(
        [("ALFAX",), ("BRAVO", "J1"), ("CHARL", "J1"), ("DELTA", "J1"), ("ECHOS",)],
        DEPRWY="RW09L", SID="ALF1A", SIDTRANS="ALFAX", DESRWY="RW7", STAR="ECH2B", STARTRANS="ECHOS", APP="I07", APPTRANS="ECHOS",
    )  # fmt: skip
    assert read(text, AIRWAYS, NAVFIX) == FlightPlan(
        origin="EGXX", destination="LFXX", route="ALF1A ALFAX J1 DELTA ECHOS ECH2B".split(), cruise_ft=None, sid="ALF1A", star="ECH2B",
        departure_runway="09L", arrival_runway="07", source="file", airac="2612",
    )  # fmt: skip


@pytest.mark.parametrize(
    "what, points, route",
    (
        ("an airway from where the departure leads to", [("BRAVO", "J1"), ("CHARL", "J1")], "ALF1A ALFAX J1 CHARL"),
        ("two airways in turn", [("ALFAX",), ("BRAVO", "J1"), ("DELTA", "J1"), ("ECHOS", "J2")], "ALF1A ALFAX J1 DELTA J2 ECHOS"),
        ("an airway the sim does not have", [("ALFAX",), ("BRAVO", "Z9"), ("CHARL", "Z9")], "ALF1A ALFAX BRAVO CHARL"),
        ("an airway that runs another way", [("ALFAX",), ("ECHOS", "J1"), ("CHARL", "J1")], "ALF1A ALFAX ECHOS CHARL"),
        ("the same airway left and joined again", [("ALFAX",), ("BRAVO", "J1"), ("ECHOS",), ("DELTA", "J2")],
         "ALF1A ALFAX J1 BRAVO ECHOS J2 DELTA"),
    ),
)  # fmt: skip
def test_airways_are_joined_again_only_where_the_sim_has_them(what, points, route):
    plan = read(written(points, SID="ALF1A", SIDTRANS="ALFAX"), AIRWAYS, NAVFIX)
    assert plan.route == route.split()
    named = [point[0] for point in points]
    flown = [name for name, _, _ in expand(plan.route, AIRWAYS, NAVFIX, (51.0, -1.0))]
    assert [name for name in flown if name in named] == named, "a waypoint of the file is not flown"


@pytest.mark.parametrize("kind", (11, 28))
@pytest.mark.parametrize(
    "name, place, filed",
    (
        ("5320N", (53.0, -20.0), "53N020W"),
        ("25N70", (25.006111, -170.006944), "25N170W"),  # both are whole degrees: it is written shorter
        ("FAK237020", (49.5, 8.25), "4930N00815E"),
        ("+52.50_-020.00", (52.5, -20.0), "5230N02000W"),
    ),
)
def test_a_point_without_a_name_goes_by_its_position_whatever_kind_it_says_it_is(kind, name, place, filed):
    plan = read(written([("ALFAX",), (name, "DRCT", 0, kind, place)]), AIRWAYS, NAVFIX)
    assert plan.route == ["ALFAX", filed]


def test_a_waypoint_with_figures_in_its_name_keeps_it_where_the_sim_knows_it():
    assert read(written([("DM452",)]), AIRWAYS, NAVFIX).route == ["DM452"]
    far = read(written([("DM452", "DRCT", 0, 11, (10.0, 10.0))]), AIRWAYS, NAVFIX)
    assert far.route == ["10N010E"]  # another waypoint of the same name, on the other side of the world


def test_a_position_is_written_as_it_is_read():
    rng = random.Random(7)
    for lat, lon in [(rng.uniform(-90, 90), rng.uniform(-180, 180)) for _ in range(500)] + [
        (0.0, 0.0),
        (-0.001, 179.9999),
        (90, -180),
    ]:
        back = coordinate(position_name(lat, lon))
        assert back and abs(back[0] - lat) < 0.01 and abs(back[1] - lon) < 0.01


@pytest.mark.parametrize(
    "feet, cruise",
    (
        ((0, 0, 0, 0), None),
        ((37000, 37000, 37000, 37000), 37000),
        ((12000, 35000, 37000, 37000), 37000),  # a climb on the way
        ((0, 0, 0, 11000), None),  # a limit of the arrival, and no cruise level
        ((240, 240, 240, 240), None),  # not feet
        ((99000, 99000, 99000, 99000), None),
    ),
)
def test_a_cruise_level_is_taken_from_the_file_only_where_it_is_one(feet, cruise):
    names = ("ALFAX", "BRAVO", "CHARL", "DELTA")
    plan = read(written([(name, "DRCT", high) for name, high in zip(names, feet, strict=True)]), AIRWAYS, NAVFIX)
    assert plan.cruise_ft == cruise


@pytest.mark.parametrize(
    "what, text",
    (
        ("line ends of Windows", written([("ALFAX",)]).replace("\n", "\r\n")),
        ("a mark at the start", "\ufeff" + written([("ALFAX",)])),
        ("empty lines", written([("ALFAX",)]).replace("\n", "\n\n")),
        ("tabs", written([("ALFAX",)]).replace(" ", "\t")),
        ("small letters", written([("ALFAX",)]).replace("EGXX", "egxx").replace("ALFAX", "alfax")),
        ("airports left out of the count", written([("ALFAX",)], count=1)),
        ("no rows for the airports", written([("ALFAX",)], rows_for_airports=False)),
        ("airports only in the rows", "\n".join(line for line in written([("ALFAX",)]).splitlines() if line[:5] not in ("ADEP ", "ADES "))),
        ("no runways or procedures said", written([("ALFAX",)], SID="NONE", DEPRWY="ALL", STAR="NULL")),
    ),
)  # fmt: skip
def test_the_same_plan_written_in_other_ways_is_the_same(what, text):
    plan = read(text, AIRWAYS, NAVFIX)
    assert (plan.origin, plan.destination, plan.route, plan.sid, plan.departure_runway) == (
        "EGXX",
        "LFXX",
        ["ALFAX"],
        None,
        None,
    ), what


@pytest.mark.parametrize(
    "text, why",
    (
        ("", "not an X-Plane flight plan"),
        ("<?xml version='1.0'?><SimBase.Document/>", "not an X-Plane flight plan"),
        ("\x00\x01\x02" * 100, "not an X-Plane flight plan"),
        ("I\n3 version\n1\n1\n1 EGXX 0 51 0\n1 LFXX 0 49 2\n", "old format"),
        (written([("ALFAX",)], destination="?"), "no destination"),
        (written([("ALFAX", "DRCT", 0, 11, (95.0, 0.0))]), "nowhere on earth"),
        (written([("ALFAX", "DRCT", 0, 11, (float("nan"), 0.0))]), "nowhere on earth"),
        (written([("ALFAX",), ("BRAVO",), ("CHARL",)], count=12), "the end of it is missing"),
        (written([("ALFAX",)] * (planfile.MAX_POINTS + 1)), "more waypoints"),
        (written([("ALFAX",)]).replace(" 50.000000 0.000000", ""), "cannot be read"),
    ),
)
def test_what_is_no_plan_is_refused_with_the_reason(text, why):
    with pytest.raises(PlanError, match=why):
        read(text, AIRWAYS, NAVFIX)


@pytest.mark.parametrize("seed", range(4))
def test_a_file_spoiled_anywhere_is_read_or_refused_and_nothing_else(seed):
    """Cut short, doubled, or with something else in the middle: a plan that can be flown, or the reason why not."""
    rng = random.Random(seed)
    points = [("ALFAX",), ("BRAVO", "J1", 37000), ("DELTA", "J1", 37000), ("5320N", "DRCT", 37000, 28, (53.0, -20.0))]
    good = written(points, SID="ALF1A", SIDTRANS="ALFAX", DEPRWY="RW09", STAR="ECH2B", DESRWY="RW27")
    for _ in range(400):
        how, text = spoiled(good, rng)
        try:
            plan = read(text, AIRWAYS, NAVFIX)
        except PlanError as error:
            assert str(error).endswith("."), how
            continue
        assert plan.destination and plan.destination.isalnum() and len(plan.route) < 2 * planfile.MAX_POINTS, how
        assert all(word and word.isascii() and len(word) <= 11 for word in plan.route), how
        assert plan.cruise_ft is None or 1000 <= plan.cruise_ft <= 60000, how


def test_any_route_comes_back_from_a_file_as_it_was_filed():
    """Made-up airways by the hundred: whatever is filed along them, written out waypoint by waypoint and read back, passes
    the same waypoints."""
    rng = random.Random(11)
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    fixes = {"".join(rng.sample(letters, 5)): (rng.uniform(40, 48), rng.uniform(-4, 4)) for _ in range(150)}
    navfix, names = NavFix(fixes={name: [place] for name, place in fixes.items()}), sorted(fixes)
    ways = {f"{rng.choice('JQVL')}{number}": " ".join(rng.sample(names, rng.randint(3, 9))) for number in range(60)}
    airways = parse_airways(airway_rows(*ways.items()))
    for _ in range(300):
        filed, points, here = [], [], None
        for _ in range(rng.randint(1, 5)):
            way = rng.choice(sorted(ways))
            on = ways[way].split()
            at, to = sorted(rng.sample(range(len(on)), 2))
            if on[at] != here:
                filed.append(on[at])
                points.append((on[at], "DRCT"))
            path = airways.between(way, on[at], on[to])
            filed += [way, on[to]]
            points += [(name, way) for name in path]
            here = on[to]
        text = written([(name, via, 0, 11, fixes[name]) for name, via in points])
        start = fixes[points[0][0]]
        assert expand(read(text, airways, navfix).route, airways, navfix, start) == expand(filed, airways, navfix, start)


# ---- the files there are --------------------------------------------------------------------


@pytest.fixture
def app(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    (tmp_path / "sim" / planfile.FOLDER).mkdir(parents=True)
    monkeypatch.setattr(AirportDB, "xplane_root", property(lambda self: tmp_path / "sim"))
    session, _ = session_at(world, PARKED)
    session.engine.set_plan(None)
    session.engine.parked(PARKED)
    app = AppServer(config_module.Config(), port=0, token="t")
    app.session = session
    app.folder = tmp_path / "sim" / planfile.FOLDER
    app.told = []
    app._to = lambda connection, event: app.told.append(event)
    app.emit = lambda event: app.told.append(event)
    return app


def save(folder: Path, name: str, text: str, ago: float = 0.0) -> Path:
    path = folder / name
    path.write_text(text, encoding="utf-8")
    os.utime(path, (time.time() - ago, time.time() - ago))
    return path


def listed(app, elsewhere=True) -> dict:
    view = plan_files_view(app.session, elsewhere)
    json.dumps(view)
    return view


def by_name(app, name: str, elsewhere=True) -> dict:
    return next(file for file in listed(app, elsewhere)["files"] if file["name"] == name)


def command(app, name: str, remote=False, **more) -> list[dict]:
    app.told.clear()
    app._still_paired = lambda connection: True
    app._command({"cmd": name, **more}, remote, object())
    return list(app.told)


def test_several_plans_are_listed_the_newest_first_with_what_is_in_them(app):
    save(app.folder, "old.fms", written([("ALFAX",)], origin="LFXX", destination="EGXX"), ago=9000)
    save(app.folder, "new.fms", written([("ALFAX",), ("BRAVO",)], SID="ALF1A", DEPRWY="RW27"), ago=10)
    save(app.folder, "Morning trip.FMS", written([("BRAVO",)]), ago=500)
    save(app.folder, "no ending", written([("DELTA",)]), ago=700)  # Navigraph Charts, now and then
    save(app.folder, "broken.fms", "I\n1100 Version\n", ago=20)
    for other in ("b738x.xml", "readme.txt", "notes"):  # other programs' files
        save(app.folder, other, "not a plan")
    (app.folder / "folder.fms").mkdir()
    view = listed(app)
    assert [file["name"] for file in view["files"]] == ["new.fms", "broken.fms", "Morning trip.FMS", "no ending", "old.fms"]
    assert view["folder"] and view["more"] == 0 and view["at"] == "EGXX"
    new, broken, *_, old = view["files"]
    assert new["here"] and "here" not in old and "error" not in new
    assert (new["origin"], new["destination"], new["route"], new["sid"]) == ("EGXX", "LFXX", "ALF1A ALFAX BRAVO", "ALF1A")
    assert new["departure_runway"] == "27" and new["airac"] == "2612" and abs(new["saved"] - time.time()) < 60
    assert broken["error"] == "it names no destination airport." and "destination" not in broken


def test_no_folder_no_plans_and_very_many_are_all_answered(app, monkeypatch, tmp_path):
    assert listed(app)["files"] == [] and listed(app)["folder"]
    monkeypatch.setattr(planfile, "MOST_LISTED", 5)
    for number in range(8):
        save(app.folder, f"{number}.fms", written([("ALFAX",)]), ago=number * 100)
    view = listed(app)
    assert [file["name"] for file in view["files"]] == ["0.fms", "1.fms", "2.fms", "3.fms", "4.fms"] and view["more"] == 3
    monkeypatch.setattr(AirportDB, "xplane_root", property(lambda self: tmp_path / "nowhere"))
    assert listed(app)["files"] == [] and not listed(app)["folder"]


def test_a_file_too_large_or_that_cannot_be_opened_is_listed_with_the_reason(app, monkeypatch):
    save(app.folder, "large.fms", "x" * (planfile.MAX_BYTES + 1))
    assert "too large" in by_name(app, "large.fms")["error"]

    def refused(*_, **__):
        raise PermissionError

    save(app.folder, "locked.fms", written([("ALFAX",)]))
    monkeypatch.setattr("builtins.open", refused)
    view = plan_files_view(app.session, True)
    assert "could not be opened" in next(file for file in view["files"] if file["name"] == "locked.fms")["error"]


def test_a_plan_saved_again_is_read_again(app):
    path = save(app.folder, "a.fms", written([("ALFAX",)]), ago=100)
    first = by_name(app, "a.fms")
    save(app.folder, "a.fms", written([("BRAVO",)], destination="KXAA"))
    again = by_name(app, "a.fms")
    assert again["file"] == first["file"] and (again["route"], again["destination"]) == ("BRAVO", "KXAA")
    path.unlink()
    assert listed(app)["files"] == []
    with pytest.raises(PlanError, match="no longer there"):
        command(app, "plan_file", file=first["file"], cruise="360")


# ---- loading one ----------------------------------------------------------------------------


@pytest.mark.parametrize("remote", (False, True), ids=("the app's window", "a phone"))
def test_loading_one_makes_it_the_flight(app, remote):
    save(app.folder, "My trip.fms", written([("ALFAX",), ("BRAVO",)], DEPRWY="RW27", cycle="2610"))
    file = by_name(app, "My trip.fms", elsewhere=not remote)["file"]
    told = command(app, "plan_file", remote, file=file, cruise="FL360")
    plan = app.session.engine.flight.plan
    assert (plan.origin, plan.destination, plan.route, plan.cruise_ft) == ("EGXX", "LFXX", ["ALFAX", "BRAVO"], 36000)
    assert (plan.departure_runway, plan.airac, plan.source) == ("27", "2610", "file")
    state = build_state(app.session, app.session.db)
    assert state["plan"]["source"] == "file" and "saved_again" not in state["plan"]
    assert any("EGXX to LFXX" in message.get("text", "") for message in told)
    assert not any("My trip" in json.dumps(message) for message in told)  # the log and the journal do not name the file


@pytest.mark.parametrize("remote", (False, True), ids=("the app's window", "a phone"))
def test_without_a_cruise_level_it_is_asked_for_and_then_remembered(app, remote):
    """A flight planned at FL120 was climbed to FL240 without it, and one planned at FL240 was left at FL160."""
    save(app.folder, "a.fms", written([("ALFAX",)]))
    file = by_name(app, "a.fms")["file"]
    with pytest.raises(PlanError, match="cruise level"):
        command(app, "plan_file", remote, file=file, cruise="")
    assert app.session.engine.flight.plan is None
    with pytest.raises(PlanError, match="flight level"):
        command(app, "plan_file", remote, file=file, cruise="high")
    command(app, "plan_file", remote, file=file, cruise="120")
    assert app.session.engine.flight.plan.cruise_ft == 12000
    assert by_name(app, "a.fms")["cruise_ft"] == 12000
    assert "a.fms" not in json.dumps(config_module.load_settings())  # remembered by a name that says nothing
    app.session.engine.set_plan(None)
    command(app, "plan_file", remote, file=file, cruise="")
    assert app.session.engine.flight.plan.cruise_ft == 12000


def test_a_flight_by_visual_rules_needs_no_cruise_level(app):
    save(app.folder, "a.fms", written([("ALFAX",)]))
    app.session.engine.say_rules("VFR")
    command(app, "plan_file", file=by_name(app, "a.fms")["file"], cruise="")
    assert app.session.engine.flight.plan.cruise_ft is None and app.session.engine.flight.said_rules == "VFR"


def test_the_level_in_the_file_is_offered_unless_the_pilot_gave_another_for_it(app):
    points = lambda feet: [("ALFAX", "DRCT", feet), ("BRAVO", "DRCT", feet)]  # noqa: E731
    save(app.folder, "a.fms", written(points(37000)))
    file = by_name(app, "a.fms")
    assert file["cruise_ft"] == 37000
    command(app, "plan_file", file=file["file"], cruise="")
    assert app.session.engine.flight.plan.cruise_ft == 37000 and "plan_cruise" not in config_module.load_settings()
    command(app, "plan_file", file=file["file"], cruise="FL350")
    assert by_name(app, "a.fms")["cruise_ft"] == 35000
    save(app.folder, "a.fms", written(points(39000)), ago=-5)  # planned again, at another level
    assert by_name(app, "a.fms")["cruise_ft"] == 39000


@pytest.mark.parametrize("kept", (None, [], "x", {"f": 5}, {"f": []}, {"f": ["x", None]}, {"f": [True, None]}, {"f": [5, None]},
                                  {"f": [10**9, None]}, {"f": [35000, 1]}))  # fmt: skip
def test_settings_gone_wrong_give_no_level(kept):
    assert planfile.remembered_cruise(kept, "f", None) is None and planfile.remembered_cruise(kept, "f", 37000) == 37000
    assert planfile.remember_cruise(kept, "f", 35000, None)["f"] == [35000, None]


def test_levels_are_remembered_for_the_last_files_only():
    kept: dict = {}
    for number in range(planfile.REMEMBERED + 20):
        kept = planfile.remember_cruise(kept, str(number), 10000, None)
    assert len(kept) == planfile.REMEMBERED and "0" not in kept and str(planfile.REMEMBERED + 19) in kept


def test_a_plan_that_cannot_be_used_leaves_the_flight_as_it_is(app):
    save(app.folder, "broken.fms", "I\n1100 Version\n")
    app.session.set_plan(manual("LFXX", "360"))
    before = app.session.engine.flight.plan
    for file in (by_name(app, "broken.fms")["file"], "", "no such", "../../secret", str(app.folder / "broken.fms")):
        with pytest.raises(PlanError) as refused:
            command(app, "plan_file", file=file, cruise="360")
        assert "broken.fms" not in str(refused.value)
    assert app.session.engine.flight.plan is before


def test_the_file_of_the_flight_saved_again_is_said_and_can_be_loaded_again(app, monkeypatch):
    monkeypatch.setattr(planfile, "LOOK_AGAIN_S", 0)
    state = lambda: build_state(app.session, app.session.db)["plan"]  # noqa: E731
    path = save(app.folder, "a.fms", written([("ALFAX",)]), ago=100)
    command(app, "plan_file", file=by_name(app, "a.fms")["file"], cruise="360")
    assert "saved_again" not in state()
    save(app.folder, "a.fms", written([("ALFAX",)]), ago=50)  # by the aircraft, say: nothing in it has changed
    assert "saved_again" not in state()
    save(app.folder, "a.fms", written([("BRAVO",)]))
    again = state()["saved_again"]
    assert again["name"] == "a.fms" and app.session.engine.flight.plan.route == ["ALFAX"]  # nothing changes by itself
    command(app, "plan_file", True, file=again["file"], cruise="")
    assert app.session.engine.flight.plan.route == ["BRAVO"] and app.session.engine.flight.plan.cruise_ft == 36000
    assert "saved_again" not in state()
    path.unlink()
    assert "saved_again" not in state()
    save(app.folder, "a.fms", written([("DELTA",)]), ago=-50)
    app.session.set_plan(manual("LFXX", "360"))  # another plan, typed in: the file is nothing to it any more
    assert "saved_again" not in state()


# ---- files from elsewhere, and who may have them ----------------------------------------------


def test_a_file_from_elsewhere_is_added_for_the_computers_window_only(app, tmp_path):
    away = tmp_path / "Private folder"
    away.mkdir()
    path = save(away, "b.fms", written([("DELTA",)]), ago=50)
    save(app.folder, "a.fms", written([("ALFAX",)]))
    (answer,) = command(app, "choose_plan_file", path=str(path))
    chosen = next(file for file in answer["files"] if file["file"] == answer["chosen"])
    assert chosen["name"] == "b.fms" and len(answer["files"]) == 2
    assert "Private folder" not in json.dumps(answer)
    (phone,) = command(app, "plan_files", True)
    assert [file["name"] for file in phone["files"]] == ["a.fms"]
    with pytest.raises(PlanError, match="no longer there"):
        command(app, "plan_file", True, file=chosen["file"], cruise="360")
    command(app, "plan_file", file=chosen["file"], cruise="360")
    assert app.session.engine.flight.plan.route == ["DELTA"]


@pytest.mark.parametrize("path", ("", "no such file.fms", "\x00", ".", "x" * 5000))
def test_a_file_that_is_not_there_is_not_added(app, path):
    with pytest.raises(PlanError, match="could not be opened"):
        command(app, "choose_plan_file", path=path)
    assert listed(app)["files"] == []


def test_a_phone_cannot_add_a_file(app):
    with pytest.raises(ValueError, match="in the app on the computer"):
        command(app, "choose_plan_file", True, path="a.fms")
    assert {"plan_files", "plan_file", "choose_plan_file"} <= server.SLOW_COMMANDS  # they read the disk


def test_nothing_is_written_in_the_sims_folder(app):
    save(app.folder, "a.fms", written([("ALFAX",)]))
    there = lambda: {path: path.read_bytes() for path in app.folder.parents[1].rglob("*") if path.is_file()}  # noqa: E731
    before = there()
    command(app, "plan_file", file=by_name(app, "a.fms")["file"], cruise="360")
    assert there() == before


def test_the_list_is_read_from_many_threads_at_once(app):
    files, wrong = PlanFiles(), []
    for number in range(20):
        save(app.folder, f"{number}.fms", written([("ALFAX",)]))
    root = app.session.db.xplane_root

    def look():
        try:
            for _ in range(15):
                shown, _more = files.listed(root, None, None, True)
                assert len(shown) == 20
                plan, path, stamp = files.open(shown[0][0], root, None, None, False)
                files.use(path, stamp)
                files.saved_again()
                assert plan.destination == "LFXX"
        except Exception as error:
            wrong.append(error)

    threads = [threading.Thread(target=look) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not wrong


def test_the_words_of_a_file_the_sim_does_not_know_are_said(app):
    app.session.engine.navfix = NAVFIX
    save(app.folder, "a.fms", written([("ALFAX",), ("ZZZZZ", "DRCT", 0, 11, (50.0, 1.5))]))
    command(app, "plan_file", file=by_name(app, "a.fms")["file"], cruise="360")
    assert build_state(app.session, app.session.db)["plan"]["not_found"] == ["ZZZZZ"]


def test_what_the_list_gives_is_not_what_the_engine_changes(app):
    save(app.folder, "a.fms", written([("ALFAX",), ("BRAVO",)]))
    command(app, "plan_file", file=by_name(app, "a.fms")["file"], cruise="360")
    app.session.engine.flight.plan.route.clear()
    assert by_name(app, "a.fms")["route"] == "ALFAX BRAVO"
    assert replace(app.session.engine.flight.plan).source == "file"
