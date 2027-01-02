"""What a flight looked like on the way down (`flown.py`), the sweep's record of it, and the engine's flights beside
real ones (`realcheck.py`).

A sweep counted problems. These measure a flight that had none: where it left the cruise, how high it was with so
many miles to fly, how often and how long it flew level, how many descents it was given.
"""

import itertools
import json

from proatc import flights, flown, realcheck
from proatc.flights import DESCENT_FPM, JET_LOW_FPM, MIXED_AIRCRAFT, GateToGate, fly_recorded
from tests import luck
from tests.test_world_full import WITH_PROCEDURES, full_world  # noqa: F401  (a fixture)


def track(*legs: tuple[float, float, float]) -> list[tuple[float, float, float]]:
    """A track from legs of (seconds, feet at the end, miles): a point every four seconds, the height changing
    evenly over each leg. Starts in the cruise at 30,000 ft."""
    points, t, feet, flown_nm = [(0.0, 30000.0, 0.0)], 0.0, 30000.0, 0.0
    for seconds, to_feet, miles in legs:
        steps = int(seconds // 4)
        for step in range(1, steps + 1):
            points.append((t + 4 * step, feet + (to_feet - feet) * step / steps, flown_nm + miles * step / steps))
        t, feet, flown_nm = t + seconds, to_feet, flown_nm + miles
    return points


def test_a_descent_is_measured_by_the_miles_still_to_fly():
    # 20 miles in the cruise, down to 12,000 ft over 60 miles, level there for two minutes (10 miles), down to
    # 3,000 ft over 40 miles, level for four minutes (14 miles) to where final is joined, 6 miles of final.
    flight = track((240, 30000, 20), (720, 12000, 60), (120, 12000, 10), (480, 3000, 40), (240, 3000, 14), (160, 100, 6))
    found = flown.measure(flight, 30000, 100)
    assert found["tod_nm"] == 130  # the cruise was left with 130 miles to fly
    assert found["level_offs"] == 1 and found["level_s"] == 120  # the two minutes at 12,000 ft
    assert found["levels"] == [[12000, 70.0, 60.0, 120]]
    assert found["level_offs_last"] == 0  # it ended with 60 miles to fly: not close in
    # The four minutes at 3,000 ft end 6 miles out, where final begins: the joining altitude is not a level-off.
    assert found["ft_60"] == 11900 and found["ft_20"] == 2900
    assert 6500 < found["ft_40"] < 8500


def test_a_level_off_close_in_is_counted_apart_and_the_cruise_is_not_one():
    flight = track((600, 30000, 60), (600, 9000, 50), (96, 9000, 6), (300, 3000, 24), (300, 100, 14))
    found = flown.measure(flight, 30000, 100)
    assert found["level_offs"] == 1 and found["level_offs_last"] == 1 and found["level_s_last"] == 96
    assert flown.measure(track((600, 30000, 60), (900, 100, 94)), 30000, 100)["level_offs"] == 0


def test_a_hop_that_never_reaches_its_filed_level_is_measured_from_its_highest():
    flight = [(0.0, 5000.0, 0.0), (60.0, 9000.0, 5.0), (120.0, 9000.0, 10.0), (600.0, 100.0, 50.0)]
    assert flown.measure(flight, 24000, 100)["tod_nm"] == 40


def test_findings_name_the_flights_worth_reading():
    quiet = {"level_offs": 1, "level_s": 200, "clearances": 5, "final_nm": 11.0, "above_path_ft": 100, "high_said": 0}
    quiet["unworked_nm"] = 20
    assert flown.findings(quiet) == []
    loud = {"level_offs": 4, "level_s": 700, "clearances": 9, "final_nm": 24.0, "above_path_ft": 800, "high_said": 1}
    loud["unworked_nm"] = 150
    assert len(flown.findings(loud)) == 7
    assert "levelled off 3 times or more on the way down" in flown.findings({"level_offs": 3})


@luck.usual_hand  # the made-up world has a hole in its coverage, and this flight does not cross it
def test_a_flight_gate_to_gate_leaves_a_record(full_world):  # noqa: F811
    db, shared, pairs, taxied = full_world
    origin = next(a for a, b in pairs if b == WITH_PROCEDURES)
    problems, said, record = fly_recorded(db, shared, origin, WITH_PROCEDURES)
    assert problems == [] and record["problems"] == [] and record["landed"]
    assert record["flight"] == f"{origin}-{WITH_PROCEDURES}" and record["aircraft"] == "A20N"
    descents = [line for line in said if "descend" in line and "pilot:" not in line]
    assert record["clearances"] == len(descents) >= 2  # every descent a controller gave, and no other
    assert 0 <= record["from_approach"] <= record["clearances"]
    assert record["tod_nm"] > 40 and 2 < record["final_nm"] < 30 and record["join_ft"] > 500
    assert record["level_offs"] == len(record["levels"]) and record["findings"] == flown.findings(record)
    assert record["unworked_nm"] == 0  # a controller answered all the way
    # The same flight again is the same flight: the record does not change what is flown.
    assert fly_recorded(db, shared, origin, WITH_PROCEDURES)[2] == record
    assert flights.fly_full(db, shared, origin, WITH_PROCEDURES)[1] == said


def test_a_flight_says_which_aircraft_it_is(full_world):  # noqa: F811
    db, shared, pairs, taxied = full_world
    origin, destination = pairs[0]
    assert GateToGate(db, shared, origin, destination, aircraft="B38M")._raw()["aircraft_type"] == "B38M"
    assert GateToGate(db, shared, origin, destination)._raw()["aircraft_type"] == "A20N"
    mixed = {GateToGate(db, shared, a, b, aircraft="mixed").aircraft for a, b in pairs[:40]}
    assert len(mixed) >= 4 and mixed <= set(MIXED_AIRCRAFT)  # several types over a sweep
    again = GateToGate(db, shared, origin, destination, aircraft="mixed").aircraft
    assert again == GateToGate(db, shared, origin, destination, aircraft="mixed").aircraft  # and the same each time


@luck.usual_hand
def test_beside_real_flights_the_pilot_comes_down_as_a_jet_does(full_world):  # noqa: F811
    db, shared, pairs, taxied = full_world
    origin = next(a for a, b in pairs if b == WITH_PROCEDURES)

    def steepest_below_ten_thousand(**how) -> float:
        flight = GateToGate(db, shared, origin, WITH_PROCEDURES, **how)
        assert flight.run()[0] == []
        down = [(a, b) for a, b in itertools.pairwise(flight.track) if b[1] < a[1] < 10000 and b[0] > a[0]]
        return max((a[1] - b[1]) * 60 / (b[0] - a[0]) for a, b in down)

    assert round(steepest_below_ten_thousand()) == DESCENT_FPM  # the sweeps' pilot: as steeply as an airliner can
    assert round(steepest_below_ten_thousand(low_fpm=JET_LOW_FPM)) == JET_LOW_FPM
    case = {"origin": origin, "dest": WITH_PROCEDURES}
    slow, steep = realcheck.fly_case(db, shared, case, 1)[0], realcheck.fly_case(db, shared, case, 1, DESCENT_FPM)[0]
    assert slow["landed"] and steep["landed"] and slow["level_s"] <= steep["level_s"]  # less time spent waiting at a level


def test_a_sweep_fills_a_record_for_every_flight(monkeypatch):
    pairs = [("AAAA", "BBBB"), ("CCCC", "DDDD")]
    monkeypatch.setattr(flights, "shared_data", lambda db: {})

    def recorded(db, shared, origin, destination):
        return [], [], {"flight": f"{origin}-{destination}", "problems": [], "landed": True}

    records: list[dict] = []
    flights.sweep_full(None, pairs, fly=recorded, records=records)
    assert [record["flight"] for record in records] == ["AAAA-BBBB", "CCCC-DDDD"]
    # A pilot that gives no record (the one who makes mistakes): the problems by kind are kept all the same.
    plain = lambda db, shared, origin, destination: ([("no taxi route", "x"), ("no taxi route", "y")], [])  # noqa: E731
    records = []
    flights.sweep_full(None, pairs, fly=plain, records=records)
    assert records[0] == {"flight": "AAAA-BBBB", "problems": ["no taxi route"]}  # and nothing said of how it was flown


def test_two_sweeps_are_compared_flight_by_flight(tmp_path):
    def flight(name, problems=(), **measures):
        return {"flight": name, "problems": list(problems), "landed": not problems, "findings": [], **measures}

    before = [
        flight("A-B", level_offs=3, clearances=6),
        flight("C-D", ["no way to land"]),
        flight("E-F", ["no taxi route"]),
        flight("G-H", level_offs=2, clearances=7),
    ]
    now = [
        flight("A-B", level_offs=1, clearances=4),
        flight("C-D", level_offs=1, clearances=5),
        flight("E-F", ["vectors never converge"]),
        flight("G-H", ["no way to land"]),
    ]
    path = tmp_path / "before.jsonl"
    flown.dump(before, path)
    assert flown.load(path) == before
    text = flown.against(now, flown.load(path))
    assert "4 flights in both, 1 with the same result" in text
    assert "a problem now, none before: 1\n    G-H: no way to land" in text
    assert "no problem now, one before: 1\n    C-D: no way to land" in text
    assert "another problem: 1\n    E-F: no taxi route -> vectors never converge" in text
    assert "level-offs of a minute or more on the way down     3 -> 1   (1 flights differ)" in text  # A-B alone landed twice


def test_the_summary_gives_the_measures_and_the_findings():
    records = [
        {"flight": f"A{n}-B{n}", "problems": [], "landed": True, "clearances": 5 + n % 3, "level_offs": n % 4, "level_s": 100 * n}
        for n in range(8)
    ]
    for record in records:
        record["findings"] = flown.findings(record)
    records.append({"flight": "X-Y", "problems": ["no taxi route"], "landed": False})
    text = flown.measures_summary(records)
    assert "measures of the 8 flights that landed" in text
    assert "descent clearances" in text and "6 (5 to 7)" in text
    assert "flights that levelled off twice or more            4 of 8" in text
    assert "x2    levelled off 3 times or more on the way down   e.g. A3-B3 A7-B7" in text
    assert flown.measures_summary(records[-1:]) == "no flight landed: nothing to measure"


def test_the_engine_is_set_beside_real_flights(full_world, tmp_path):  # noqa: F811
    db, shared, pairs, taxied = full_world
    origin = next(a for a, b in pairs if b == WITH_PROCEDURES)
    case = {
        "label": "into the city", "origin": origin, "dest": WITH_PROCEDURES, "cruise": 20000, "wind": [270, 9], "seeds": [1, 2],
        "real": {"n": 12, "tod_nm": 60, "level_offs": 1, "final_nm": 9.0},
    }  # fmt: skip
    record, said = realcheck.fly_case(db, shared, case, 1)
    assert record["landed"] and record["label"] == "into the city" and record["cruise"] == 20000
    assert any("flight level two zero zero" in line or "two zero thousand" in line for line in said)  # the level given was filed
    assert any("runway two seven" in line for line in said)  # and the wind given decided the runway
    records = [record, realcheck.fly_case(db, shared, case, 2)[0]]
    assert realcheck.fly_cases(db, [case], share=lambda db: shared) == records  # each seed of each case, in order
    rows = {row["key"]: row for row in realcheck.compare([case], records)}
    assert rows["tod_nm"]["real"] == [60] and len(rows["tod_nm"]["engine"]) == 1
    label, difference = rows["tod_nm"]["differences"][0]
    assert label == "into the city" and difference == rows["tod_nm"]["engine"][0] - 60
    assert rows["clearances"]["real"] == [] and rows["clearances"]["engine"]  # measured, with nothing real to set it beside
    text = realcheck.summary("made up for the test", [case], records)
    assert "1 city pairs, 2 flights by the model pilot, 2 landed" in text
    assert "real flights of those pairs: 12 (made up for the test)" in text
    assert "cruise left, miles to fly" in text and "furthest out: into the city" in text
    # The file: with its source, or a bare list of cases.
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"source": "made up", "cases": [case]}), encoding="utf-8")
    assert realcheck.load_cases(path) == ("made up", [case])
    path.write_text(json.dumps([case]), encoding="utf-8")
    assert realcheck.load_cases(path) == ("", [case])


def test_descents_low_down_and_close_together_are_counted_as_real_ones_are():
    # (level given, level held before, seconds): an airport at 1,000 ft.
    given = [(24000, 36000, 0), (12000, 24000, 300), (9000, 12000, 600), (6000, 9000, 700), (4600, 6000, 730),
             (3600, 4600, 760), (2200, 3600, 900)]  # fmt: skip
    found = flown.descents(given, 1000)
    # From 12,000 ft (11,000 above the airport) down: 9,000, 6,000, 4,600 and 3,600. Not 2,200: 1,200 ft above it,
    # where real pilots set the final approach fix's altitude and the minimums.
    assert found == {"low_descents": 4, "soon_descents": 2}
    assert flown.descents([], 0) == {"low_descents": 0, "soon_descents": 0}
