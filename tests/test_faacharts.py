"""The FAA's charts: read from its index, picked for the flight, fetched one at a time. Nothing here goes to the network:
the index is an invented one in the FAA's form."""

import base64
import json
import random
import re
import types
from datetime import date
from pathlib import Path

import httpx
import pytest

from proatc import config as config_module
from proatc import faacharts, server
from proatc.faacharts import ChartError, Library, approaches, key, needed, parse, procedure
from proatc.flightplan import FlightPlan
from proatc.server import REMOTE_COMMANDS, AppServer
from tests.test_ifr import world  # noqa: F401
from tests.test_state_errors import PARKED, session_at

DAY = date(2026, 12, 15)  # in cycle 2612
PDF = b"%PDF-1.6 a chart"


def record(code, name, file, computer="", action=""):
    return (
        f"<record><chart_code>{code}</chart_code><chart_name>{name}</chart_name><useraction>{action}</useraction>"
        f"<pdf_name>{file}</pdf_name><faanfd18>{computer}</faanfd18></record>"
    )


KXAA = [
    record("MIN", "TAKEOFF MINIMUMS", "SW1TO.PDF"),
    record("STR", "ALFAX FOUR (RNAV), CONT.1", "00001ALFAX_C.PDF", "ALFAX.ALFAX4"),
    record("STR", "ALFAX FOUR (RNAV)", "00001ALFAX.PDF", "ALFAX.ALFAX4"),
    record("STR", "ALFAX FOUR (RNAV), CONT.2", "00001ALFAX_C2.PDF", "ALFAX.ALFAX4"),
    record("STR", "DANDD ONE", "00001DANDD.PDF", "DANDD.DANDD1"),
    record("STR", "DANDD ONE, CONT.1", "DELETED_JOB.PDF", "", "D"),
    record("IAP", "ILS OR LOC RWY 04L", "00001IL4L.PDF"),
    record("IAP", "ILS RWY 04L (CAT II - III)", "00001I4LC2_3.PDF"),
    record("IAP", "ILS PRM RWY 04L", "00001IP4L.PDF"),
    record("IAP", "HI-ILS OR LOC RWY 04L", "00001HIL4L.PDF"),
    record("IAP", "COPTER RNAV (GPS) RWY 04L", "00001CR4L.PDF"),
    record("IAP", "RNAV (GPS) Y RWY 04L", "00001RY4L.PDF"),
    record("IAP", "RNAV (RNP) Z RWY 04L", "00001RRZ4L.PDF"),
    record("IAP", "VOR RWY 04L/R", "00001V4LR.PDF"),
    record("IAP", "ILS Z OR LOC Z RWY 22R", "00001ILZ22R.PDF"),
    record("IAP", "ILS Y OR LOC Y RWY 22R", "00001ILY22R.PDF"),
    record("IAP", "VOR-A", "00001VA.PDF"),
    record("APD", "AIRPORT DIAGRAM", "00001AD.PDF"),
    record("DP", "BRAVO TWO", "00001BRAVO.PDF", "BRAVO2.BRV"),
    record("DP", "NAMELESS ONE", "00001NAMELESS.PDF"),
    record("ODP", "../../BAD", "../../SECRET.PDF"),
]


def index(airports: dict[str, list[str]], more: int = 0) -> bytes:
    body = "".join(
        f'<airport_name ID="{ident} FIELD" icao_ident="{ident if len(ident) == 4 else ""}" apt_ident="{ident[-3:]}">{"".join(records)}'
        "</airport_name>"
        for ident, records in airports.items()
    )
    body += "".join(
        f'<airport_name ID="X" icao_ident="" apt_ident="Z{n}">{record("APD", "AIRPORT DIAGRAM", f"{n}AD.PDF")}</airport_name>'
        for n in range(more)
    )
    text = f'<?xml version="1.0" encoding="utf-8"?><digital_tpp cycle="2612"><state_code><city_name>{body}</city_name></state_code></digital_tpp>'
    return b"\xef\xbb\xbf" + text.encode()


WHOLE = index({"KXAA": KXAA, "26N": [record("IAP", "RNAV (GPS) RWY 11", "00002R11.PDF")]}, more=1100)
CHARTS = parse([index({"KXAA": KXAA})])["KXAA"]["charts"]


def names(charts, indexes):
    return [charts[index]["name"] for index in indexes]


class Faa:
    """Stands in for the FAA's server, and remembers what it was asked for."""

    def __init__(self, index=WHOLE, pages=PDF):
        self.index, self.pages, self.asked = index, pages, []

    def __call__(self, cycle, path, limit):
        self.asked.append((cycle, path))
        answer = self.index if path == faacharts.INDEX else self.pages
        if isinstance(answer, Exception):
            raise answer
        yield from (answer[i : i + 5000] for i in range(0, len(answer), 5000))


def flight(origin="KXAA", destination="KXAA", arrival=None, **plan):
    plan = FlightPlan(origin=origin, destination=destination, **plan)
    return types.SimpleNamespace(
        flight=types.SimpleNamespace(plan=plan, arrival=arrival, sid=None, star=None, origin_ident=origin),
        left_from=lambda: None,
    )


# ---- the index ------------------------------------------------------------------------------------------------------


def test_a_charts_pages_are_one_chart_in_their_order_and_a_withdrawn_page_is_none():
    found = {chart["name"]: chart for chart in CHARTS}
    assert found["ALFAX FOUR (RNAV)"]["files"] == ["00001ALFAX.PDF", "00001ALFAX_C.PDF", "00001ALFAX_C2.PDF"]
    assert found["DANDD ONE"]["files"] == ["00001DANDD.PDF"]
    assert found["ALFAX FOUR (RNAV)"]["code"] == "ALFAX4" and found["BRAVO TWO"]["code"] == "BRAVO2"
    assert "TAKEOFF MINIMUMS" not in found and not any("BAD" in name for name in found)


def test_the_index_is_read_the_same_however_the_network_cuts_it():
    whole = parse([WHOLE])
    assert whole["26N"]["charts"][0]["files"] == ["00002R11.PDF"]
    assert parse(WHOLE[i : i + 977] for i in range(0, len(WHOLE), 977)) == whole


# ---- the charts a flight needs --------------------------------------------------------------------------------------


def test_the_chart_of_the_approach_given_is_picked_and_no_special_one():
    assert names(CHARTS, approaches(CHARTS, "4L", "I")) == ["ILS OR LOC RWY 04L"]
    assert names(CHARTS, approaches(CHARTS, "04L", "H", "Z")) == ["RNAV (RNP) Z RWY 04L"]
    assert names(CHARTS, approaches(CHARTS, "22R", "I", "Y")) == ["ILS Y OR LOC Y RWY 22R"]
    assert names(CHARTS, approaches(CHARTS, "4R", "V")) == ["VOR RWY 04L/R"]


def test_with_no_letter_known_both_charts_are_given_and_with_no_approach_the_likely_ones():
    assert len(approaches(CHARTS, "22R", "I")) == 2
    likely = names(CHARTS, approaches(CHARTS, "4L"))
    assert likely == ["ILS OR LOC RWY 04L", "RNAV (GPS) Y RWY 04L", "RNAV (RNP) Z RWY 04L", "VOR RWY 04L/R"]
    assert names(CHARTS, approaches(CHARTS, "4L", "N")) == likely  # no NDB approach here: not left with nothing
    assert approaches(CHARTS, "13", "I") == []


def test_a_procedure_is_found_by_its_code_and_a_renumbered_one_says_so():
    assert names(CHARTS, procedure(CHARTS, "arrival", "ALFAX4")[0]) == ["ALFAX FOUR (RNAV)"]
    assert procedure(CHARTS, "arrival", "ALFAX4")[1] == ""
    found, note = procedure(CHARTS, "arrival", "ALFAX3")
    assert names(CHARTS, found) == ["ALFAX FOUR (RNAV)"] and "ALFAX4" in note and "ALFAX3" in note
    assert procedure(CHARTS, "departure", "ALFAX4")[0] == []  # an arrival is no departure
    found, note = procedure(CHARTS, "departure", "OTHER1")
    assert found == [] and "OTHER1" in note


def test_the_charts_come_in_the_order_they_are_used():
    out = needed(CHARTS, {"role": "Departure", "ident": "KXAA", "sid": "BRAVO2"})
    assert names(CHARTS, [need["chart"] for need in out]) == ["AIRPORT DIAGRAM", "BRAVO TWO"]
    back = needed(CHARTS, {"role": "Destination", "ident": "KXAA", "star": "ALFAX4", "runway": "04L", "kind": "I", "variant": ""})
    assert names(CHARTS, [need["chart"] for need in back]) == ["ALFAX FOUR (RNAV)", "ILS OR LOC RWY 04L", "AIRPORT DIAGRAM"]


def test_what_the_controllers_gave_comes_before_what_was_planned():
    engine = flight(destination="KXAB", star="ALFAX4", arrival_runway="22R")
    before = key(engine)
    approach = types.SimpleNamespace(kind="I", variant=None)
    engine.flight.arrival = types.SimpleNamespace(airport="KXAB", runway="4L", approach_runway=None, procedure=approach)
    engine.flight.star = "DANDD1"
    landing = faacharts.flight_airports(engine)[1]
    assert (landing["star"], landing["runway"], landing["kind"]) == ("DANDD1", "4L", "I")
    assert key(engine) != before  # the window asks again


def test_a_diversion_and_the_alternate_are_among_the_airports():
    engine = flight(destination="KXAB", alternate="KXAC")
    engine.flight.arrival = types.SimpleNamespace(airport="KXAD", runway="9", approach_runway=None, procedure=None)
    assert [(a["role"], a["ident"]) for a in faacharts.flight_airports(engine)] == [
        ("Departure", "KXAA"), ("Destination", "KXAB"), ("Diversion", "KXAD"), ("Alternate", "KXAC")]  # fmt: skip


def test_a_flight_outside_the_united_states_has_no_charts_to_open():
    assert key(flight("EGXX", "LFXX")) == ""
    assert key(flight("EGXX", "KXAA")) != ""
    assert key(types.SimpleNamespace(flight=types.SimpleNamespace(plan=None))) == ""


# ---- the files ------------------------------------------------------------------------------------------------------


def test_the_index_is_downloaded_once_a_cycle_and_the_old_cycle_goes_when_the_new_is_in(tmp_path):
    faa, today = Faa(), [DAY]
    library = Library(tmp_path, faa, lambda: today[0])
    assert library.index() == "2612" and library.index() == "2612" and len(faa.asked) == 1
    assert Library(tmp_path, Faa(index=OSError()), lambda: DAY).index() == "2612"  # from the disk, with nothing asked
    (tmp_path / "notes").mkdir()  # not a cycle: not ours to delete
    today[0] = date(2026, 12, 24)
    assert library.index() == "2613" and faa.asked[-1][0] == "2613"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["2613", "notes"]


@pytest.mark.parametrize(
    "fault", [httpx.ConnectError("no"), WHOLE[: len(WHOLE) // 2], b"<html>busy</html>", b"", index({"KXAA": KXAA})]
)
def test_with_no_whole_index_the_last_one_serves_or_it_is_said_why(tmp_path, fault):
    bad = Faa(index=fault)
    with pytest.raises(ChartError):
        Library(tmp_path, bad, lambda: DAY).index()
    assert not list(tmp_path.rglob("*.json"))  # nothing half read is kept
    Library(tmp_path, Faa(), lambda: DAY).index()
    later = Library(tmp_path, bad, lambda: date(2026, 12, 24))
    answer = later.flight(flight())
    assert answer["cycle"] == "2612" and answer["current"] is False and answer["airports"][0]["charts"]


def test_a_damaged_index_on_the_disk_is_downloaded_again(tmp_path):
    Library(tmp_path, Faa(), lambda: DAY).index()
    (tmp_path / "2612" / "index.json").write_text("{half", "utf-8")
    faa = Faa()
    assert Library(tmp_path, faa, lambda: DAY).index() == "2612" and len(faa.asked) == 1


def test_a_chart_is_fetched_once_and_only_one_the_index_names(tmp_path):
    faa = Faa()
    library = Library(tmp_path, faa, lambda: DAY)
    page = library.page("KXAA", "00001AD.PDF")
    assert base64.b64decode(page["pdf"]) == PDF and page["file"] == "00001AD.PDF"
    library.page("KXAA", "00001AD.PDF")
    assert [path for _, path in faa.asked] == [faacharts.INDEX, "00001AD.PDF"]
    for file in ("../../../settings.json", "index.json", "00002R11.PDF", "", "..\\x.PDF"):
        with pytest.raises(ChartError):
            library.page("KXAA", file)
    assert len(faa.asked) == 2


def test_what_is_not_a_chart_is_not_kept(tmp_path):
    faa = Faa(pages=b"<html>busy</html>")
    library = Library(tmp_path, faa, lambda: DAY)
    with pytest.raises(ChartError):
        library.page("KXAA", "00001AD.PDF")
    faa.pages = httpx.ReadTimeout("slow")
    with pytest.raises(ChartError):
        library.page("KXAA", "00001AD.PDF")
    faa.pages = PDF
    assert library.page("KXAA", "00001AD.PDF")["pdf"]


def test_a_download_stops_at_its_limit_and_at_a_refusal(monkeypatch):
    def answers(status, body):
        transport = httpx.MockTransport(lambda request: httpx.Response(status, content=body))
        monkeypatch.setattr(httpx, "stream", httpx.Client(transport=transport).stream)

    answers(200, b"x" * 1000)
    assert b"".join(faacharts._get("2612", "A.PDF", 1000)) == b"x" * 1000
    with pytest.raises(ChartError):
        list(faacharts._get("2612", "A.PDF", 999))
    for status in (302, 404, 503):
        answers(status, b"")
        with pytest.raises(ChartError):
            list(faacharts._get("2612", "A.PDF", 1000))


def test_a_small_field_is_found_by_either_of_its_codes(tmp_path):
    library = Library(tmp_path, Faa(), lambda: DAY)
    library.index()
    assert library.airport("26N")["charts"] and library.airport("K26N")["charts"] and not library.airport("KZZZ")["charts"]


def test_an_index_in_an_encoding_nobody_knows_is_refused():
    with pytest.raises(faacharts.ElementTree.ParseError):
        parse([index({"KXAA": KXAA}).replace(b"utf-8", b"utf-q")])


def test_whatever_the_index_holds_it_is_read_or_refused():
    rng = random.Random(58)
    body = index({"KXAA": KXAA})
    for _ in range(400):
        broken = bytearray(body)
        for _ in range(rng.randint(1, 4)):
            broken[rng.randrange(len(broken))] = rng.randrange(256)
        try:
            airports = parse([bytes(broken)])
        except (faacharts.ElementTree.ParseError, ValueError):
            continue
        for airport in airports.values():
            assert all(faacharts.FILE.fullmatch(file) for chart in airport["charts"] for file in chart["files"])
            needed(airport["charts"], {"role": "Destination", "ident": "KXAA", "star": "ALFAX4", "runway": "4L"})


# ---- the window -----------------------------------------------------------------------------------------------------


@pytest.fixture
def window(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    session, _ = session_at(world, PARKED)
    session.engine.set_plan(FlightPlan(origin="KXAA", destination="LFXX", sid="BRAVO2"))
    app = AppServer(config_module.Config(), port=0, token="t")
    app.session, app.charts = session, Library(tmp_path / "charts", Faa(), lambda: DAY)
    sent = []
    monkeypatch.setattr(app, "_to", lambda connection, event: sent.append((connection, event)))
    return app, session, sent


def test_the_window_is_told_there_are_charts_and_gets_them_when_it_asks(window):
    app, session, sent = window
    assert server.plan_view(session.engine)["charts"] == key(session.engine)
    app._command({"cmd": "charts"}, connection="a")
    app._command({"cmd": "chart_page", "ident": "kxaa", "file": "00001AD.PDF"}, connection="a")
    assert [(who, event["type"]) for who, event in sent] == [("a", "charts"), ("a", "chart_page")]
    charts = sent[0][1]
    assert charts["id"] == key(session.engine) and [airport["us"] for airport in charts["airports"]] == [True, False]
    assert json.dumps(charts)


def test_a_refusal_is_an_answer_so_that_the_window_does_not_wait_for_ever(window):
    app, _, sent = window
    app.charts = Library(app.charts.folder / "none", Faa(index=httpx.ConnectError("no")), lambda: DAY)
    app._command({"cmd": "charts"}, connection="a")
    app._command({"cmd": "chart_page", "ident": "KXAA", "file": "00001AD.PDF"}, connection="a")
    assert sent[0][1]["error"] and sent[1][1]["error"] and sent[1][1]["file"] == "00001AD.PDF"


def test_a_paired_tablet_may_read_the_charts_within_its_budget(window, monkeypatch):
    app, _, sent = window
    assert {"charts", "chart_page"} <= REMOTE_COMMANDS and {"charts", "chart_page"} <= server.SLOW_COMMANDS
    monkeypatch.setattr(app, "_still_paired", lambda connection: True)
    monkeypatch.setattr(app, "_busy_allowed", lambda connection: False)
    app._command({"cmd": "charts"}, remote=True, connection="tablet")
    assert sent[-1][1]["type"] == "charts" and "Too many" in sent[-1][1]["error"]


def test_the_page_that_draws_charts_is_served_as_a_script():
    assert server.CONTENT_TYPES[".mjs"].startswith("text/javascript")  # a browser runs no worker of another type


def test_the_controllers_never_read_a_chart():
    source = Path(faacharts.__file__).parent
    users = [
        path.name
        for path in source.glob("*.py")
        if re.search(r"import .*\bfaacharts\b|from \.faacharts", path.read_text("utf-8"))
    ]
    assert users == ["server.py"]
