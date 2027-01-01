"""Faults found on a real flight into Edinburgh: no hand-off from one centre to the next, so the pilot was left
on a frequency nobody answered with nothing listed to tune; and the descent stepped down far too early."""

from dataclasses import replace
from types import SimpleNamespace

from proatc import config as config_module
from proatc.atis import AtisBook
from proatc.centers import CenterIndex, parse_atc
from proatc.config import Config
from proatc.intents import Intent
from proatc.navdata import distance_nm
from proatc.radio import current_station
from proatc.server import airport_to_list, build_state
from proatc.voice_loop import Session
from tests.test_ifr import CALLSIGN, at, world  # noqa: F401  (a fixture)
from tests.test_radio_loop import FakeBridge

WEST, EAST = 127500, 132100  # Westland Control, west of 2 degrees east; Eastland Control beyond it


def tuned(db, khz, raw):
    """The station the radio loop finds: what the engine is really given, flight after flight."""
    return current_station(db, {**raw, "com1_khz": khz})[1]


def in_the_cruise(world):  # noqa: F811
    db, engine, centers = world
    db.centers = centers
    engine.flight.has_been_airborne, engine.flight.origin_ident = True, "EGXX"
    cruising = at(51.0, 1.0, feet=36000, heading=90, speed=230.0)
    west = tuned(db, WEST, cruising)
    engine.handle(Intent("check_in"), west, None, cruising)
    engine.flight.cleared_ft, engine.flight.pending = 36000, None
    return db, engine


def test_the_next_centre_is_given_before_the_boundary_is_crossed(world):  # noqa: F811
    db, engine = in_the_cruise(world)
    far = at(51.0, 1.5, feet=36000, heading=90, speed=230.0)
    assert engine.tick(tuned(db, WEST, far), None, far) is None  # twenty miles to run: not yet
    # 230 m/s for a minute and a half is eleven miles: the boundary is six ahead.
    nearly = at(51.0, 1.85, feet=36000, heading=90, speed=230.0)
    handed = engine.tick(tuned(db, WEST, nearly), None, nearly)
    assert handed.text == f"{CALLSIGN}, contact Eastland Control one three two decimal one"
    assert handed.expect == {"frequency": "132.100"}
    engine.flight.pending = None
    assert engine.tick(tuned(db, WEST, nearly), None, nearly) is None  # said once
    # Checked in with the next centre before the boundary: it keeps the flight, and does not send it back.
    east = tuned(db, EAST, nearly)
    assert engine.handle(Intent("check_in"), east, None, nearly).text == f"{CALLSIGN}, Eastland Control, identified"
    engine.flight.pending = None
    short_of_it = at(51.0, 1.95, feet=36000, heading=90, speed=230.0)
    assert engine.tick(east, None, short_of_it) is None and engine.flight.sector_ahead == "EASTLAND"
    worked = engine.handle(Intent("request_descent"), east, None, short_of_it)
    assert worked.text.startswith(f"{CALLSIGN}, descend flight level two eight zero")  # its to descend, not to send back
    engine.flight.pending = None
    inside = at(51.0, 2.4, feet=36000, heading=90, speed=230.0)
    assert engine.tick(tuned(db, EAST, inside), None, inside) is None and engine.flight.sector_ahead is None
    # Flying along the boundary, not toward it, nobody is handed anywhere.
    db, engine = in_the_cruise(world)
    engine.flight.descent_given = False  # level again, and not on its way down yet
    along = at(51.0, 1.85, feet=36000, heading=0, speed=230.0)
    assert engine.tick(tuned(db, WEST, along), None, along) is None and engine.flight.sector_ahead is None


def test_just_across_the_boundary_the_last_centre_still_answers_and_hands_over(world):  # noqa: F811
    db, engine = in_the_cruise(world)
    # The aircraft was moved, or the pilot was slow: it is across without having been told.
    across = at(51.0, 2.3, feet=36000, heading=90, speed=230.0)
    west = tuned(db, WEST, across)
    assert west is not None and west.callsign == "Westland Control"  # before: nobody in range, and silence for good
    assert engine.tick(west, None, across).text == f"{CALLSIGN}, contact Eastland Control one three two decimal one"
    # The right centre for a position still wins over one that is merely near.
    assert tuned(db, EAST, across).callsign == "Eastland Control"
    assert tuned(db, EAST, at(51.0, 1.8, feet=36000)).callsign == "Eastland Control"  # near enough to answer
    # Far outside, a centre's frequency is silent.
    assert tuned(db, WEST, at(51.0, 4.0, feet=36000)) is None and tuned(db, EAST, at(51.0, 0.0, feet=36000)) is None


def sectors(*rows) -> CenterIndex:
    """Centres as the sim's data has them, each from 49 to 53 north: (name, facility, frequencies, west, east)."""
    lines = ["A", "1000", "ATCFILE", ""]
    for name, facility, freqs, west, east in rows:
        lines += ["CONTROLLER", f"NAME {name}", f"FACILITY_ID {facility}", "ROLE ctr", *(f"FREQ {khz // 10}" for khz in freqs)]
        corners = [f"POINT 53.0 {west}", f"POINT 53.0 {east}", f"POINT 49.0 {east}", f"POINT 49.0 {west}"]
        lines += ["AIRSPACE_POLYGON_BEGIN 0 60000", *corners, "AIRSPACE_POLYGON_END", "CONTROLLER_END", ""]
    return CenterIndex(parse_atc(lines))


def in_the_cruise_over(world, centers):  # noqa: F811
    db, engine, _ = world
    engine.centers = centers
    centers.forget()
    return in_the_cruise((db, engine, centers))


def test_across_a_gap_between_two_centres_the_one_beyond_it_is_given_while_the_last_is_still_heard(world):  # noqa: F811
    # Found machine-flying Bratislava to Vaasa: between Riga's airspace and Helsinki's the sim's data has no centre.
    # Riga, still heard along its boundary, looked for the next centre only where the aircraft was, found none, and
    # the flight came into Helsinki's airspace on Riga's frequency as it went quiet.
    far = sectors(("WESTLAND", "EGTT", [WEST], -3.0, 2.0), ("FARLAND", "LFEE", [133300], 2.5, 8.0))
    db, engine = in_the_cruise_over(world, far)
    gap = at(51.0, 2.1, feet=36000, heading=90, speed=230.0)  # out of Westland, over nobody; Farland fifteen miles on
    west = tuned(db, WEST, gap)
    assert west.callsign == "Westland Control" and engine.tick(west, None, gap) is None
    nearly = at(51.0, 2.3, feet=36000, heading=90, speed=230.0)  # a minute and a half ahead is Farland's
    handed = engine.tick(tuned(db, WEST, nearly), None, nearly)
    assert handed.text == f"{CALLSIGN}, contact Farland Control one three three decimal three"
    assert tuned(db, 133300, nearly).callsign == "Farland Control"  # which answers from before its boundary


LOWER, UPPER = ("EASTLAND", "LFFF", [EAST], 2.0, 3.0), ("EASTLAND", "LFEE", [128600], 3.0, 8.0)  # one name, two sectors


def with_the_first_eastland(world, other):  # noqa: F811
    db, engine = in_the_cruise_over(world, sectors(("WESTLAND", "EGTT", [WEST], -3.0, 2.0), LOWER, other))
    nearly = at(51.0, 1.85, feet=36000, heading=90, speed=230.0)
    assert "contact Eastland Control one three two decimal one" in engine.tick(tuned(db, WEST, nearly), None, nearly).text
    engine.flight.pending = None
    inside = at(51.0, 2.3, feet=36000, heading=90, speed=230.0)
    east = tuned(db, EAST, inside)
    engine.handle(Intent("check_in"), east, None, inside)
    engine.flight.pending = None
    return db, engine, east


def test_the_next_sector_of_the_same_name_on_another_frequency_is_given_as_a_frequency_change(world):  # noqa: F811
    # Found machine-flying out of Dnipro and into Samarkand: Kyiv's lower and upper airspace, and two pieces of
    # Tashkent's, carry one name each and different frequencies. The flight was "with Kyiv already", so no frequency
    # was given, and the one it was on went quiet 45 miles into the other sector.
    db, engine, first = with_the_first_eastland(world, UPPER)
    leaving = at(51.0, 2.85, feet=36000, heading=90, speed=230.0)  # six miles from the other sector
    handed = engine.tick(tuned(db, EAST, leaving), None, leaving)
    assert handed.text == f"{CALLSIGN}, contact Eastland Control one two eight decimal six"
    assert handed.expect == {"frequency": "128.600"}
    other = tuned(db, 128600, leaving)
    assert other.callsign == "Eastland Control" and other.key != first.key  # another controller: checked in with anew


def test_the_next_sector_of_the_same_name_on_the_same_frequency_is_not_announced(world):  # noqa: F811
    # It works the frequency the flight is on: the flight is with that centre already, and nothing is said.
    db, engine, _ = with_the_first_eastland(world, ("EASTLAND", "LFEE", [128600, EAST], 3.0, 8.0))
    leaving = at(51.0, 2.85, feet=36000, heading=90, speed=230.0)
    said = engine.tick(tuned(db, EAST, leaving), None, leaving)
    assert said is None or "contact" not in said.text


def test_close_in_a_centre_that_is_still_tuned_sends_the_flight_to_approach(world):  # noqa: F811
    db, engine = in_the_cruise(world)
    engine.flight.descent_given = True
    destination = db.airport("LFXX")
    # As it was on the real flight: the last centre's frequency still tuned, well inside approach's airspace.
    close = at(51.0, destination.lon - 0.7, feet=10000, heading=90, speed=120.0)
    assert distance_nm(close["lat"], close["lon"], destination.lat, destination.lon) < 30
    east = tuned(db, EAST, close)
    engine.handle(Intent("check_in"), east, None, close)
    engine.flight.pending = None
    said = engine.tick(east, None, close) or engine.handle(Intent("check_in"), east, None, close)
    assert engine.flight.told_approach and "contact Eastfield Approach one two four decimal three" in (
        said.text if said else engine.flight.last_said[east.key]
    )


def low_cruise(world):  # noqa: F811
    """Cruising at FL300, so that the whole descent is inside the last centre's airspace."""
    db, engine = in_the_cruise(world)
    engine.flight.plan = replace(engine.flight.plan, cruise_ft=30000)
    engine.flight.cleared_ft = 30000
    destination = db.airport("LFXX")
    out = lambda miles, feet: at(51.0, destination.lon - miles / (60 * 0.6293), feet=feet, heading=90, speed=230.0)  # noqa: E731
    start = out(104, 30000)  # (30000 - 13000) / 300 + 45 = 102 miles: the descent is given just before
    station = tuned(db, EAST, start)
    engine.handle(Intent("check_in"), station, None, start)
    engine.flight.pending = None
    first = engine.tick(station, None, start)
    assert first.text.startswith(f"{CALLSIGN}, when ready, descend flight level two zero zero")
    engine.flight.pending = None
    return engine, station, out


def test_the_next_step_down_waits_for_the_distance(world):  # noqa: F811
    engine, station, out = low_cruise(world)
    # Down to FL210 in six miles: far steeper than three degrees. On the real flight the next level came at once.
    assert engine.tick(station, None, out(98, 21000)) is None
    # A three degree path leaves FL200 at (20000 - 13000) / 300 + 45 + 10 = 78 miles; the step comes 5 before.
    assert engine.tick(station, None, out(90, 20200)) is None
    assert engine.tick(station, None, out(83, 20000)).text == f"{CALLSIGN}, descend flight level one three zero"


def test_a_three_degree_descent_is_never_held_up(world):  # noqa: F811
    engine, station, out = low_cruise(world)
    # At 300 ft a mile the aircraft is 1600 ft above its cleared level, still descending, when the next one comes.
    assert engine.tick(station, None, out(85, 22000)) is None
    assert engine.tick(station, None, out(83, 21600)).text == f"{CALLSIGN}, descend flight level one three zero"


def test_the_frequencies_listed_are_the_ones_the_pilot_needs(world):  # noqa: F811
    db, engine = in_the_cruise(world)
    session = SimpleNamespace(engine=engine)
    destination = db.airport("LFXX")
    assert airport_to_list(session, db, at(51.0, destination.lon - 0.1, feet=2000)).ident == "LFXX"  # at the airport
    inbound = at(51.0, destination.lon - 0.7, feet=10000)  # 27 miles out, as on the real flight: nothing was listed
    assert airport_to_list(session, db, inbound).ident == "LFXX"
    assert airport_to_list(session, db, at(51.0, 1.0, feet=36000)) is None  # in the cruise, far from both
    engine.set_plan(None)
    assert airport_to_list(session, db, inbound).ident == "LFXX"  # no plan: the nearest airport with a controller
    assert airport_to_list(session, db, at(51.0, destination.lon - 1.5, feet=10000)) is None


def test_the_app_is_told_the_centre_for_where_the_aircraft_is(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    db, engine = in_the_cruise(world)
    destination = db.airport("LFXX")
    # Still on the last centre's frequency, far past where it answers.
    lost = {**at(51.0, destination.lon - 0.7, feet=10000, heading=90), "com1_khz": WEST, "zulu_seconds": 43200.0}
    session = Session(Config(), emit=lambda event: None)
    session.bridge, session.db, session.book, session.engine = FakeBridge(lost), db, AtisBook(), engine
    session.stt, session.ready = SimpleNamespace(device="cpu"), True
    state = build_state(session, db)
    assert state["radio"]["station"] is None
    assert state["centre"] == {"mhz": "132.100", "callsign": "Eastland Control", "tuned": False}
    assert state["airport"]["ident"] == "LFXX"
    assert [f["mhz"] for f in state["airport"]["frequencies"] if f["kind"] == "approach"] == ["124.300"]

    session.bridge = FakeBridge({**lost, "com1_khz": 128600})  # Eastland's other frequency
    assert build_state(session, db)["centre"] == {"mhz": "128.600", "callsign": "Eastland Control", "tuned": True}
    session.bridge = FakeBridge({**lost, "on_ground": 1})
    assert build_state(session, db)["centre"] is None


def test_a_centre_given_by_8_33_channels_is_on_the_radio():
    # Reported flying Lulea to Oslo: after Lulea's approach handed off, nobody answered. The sim's data gives Sweden
    # Control and Polaris (and Rhein, Hannover, Vilnius, Ljubljana) only as CHAN lines, 8.33 kHz channels named in
    # kHz, with no FREQ line, and a centre with no frequency was dropped: the whole country had no centre.
    lines = ["CONTROLLER", "NAME SWEDEN", "FACILITY_ID ESAA", "ROLE ctr", "ALT_REPORT FL", "CHAN 118205", "CHAN 124855"]
    lines += ["AIRSPACE_POLYGON_BEGIN 0 60000", "POINT 69.0 11.0", "POINT 69.0 24.0", "POINT 55.0 24.0"]
    lines += ["POINT 55.0 11.0", "AIRSPACE_POLYGON_END", "CONTROLLER_END"]
    index = CenterIndex(parse_atc(lines))
    sweden = index.at(63.8, 19.0, 24000)
    assert sweden is not None and sweden.callsign == "Sweden Control"
    assert sweden.freqs_khz == [118205, 124855]
    station = index.on_frequency(124855, 63.8, 19.0)
    assert station is not None and station.center is sweden
    # A centre with both keeps giving its FREQ frequency first; a channel it already has is not listed twice.
    both = ["CONTROLLER", "NAME MUNICH", "FACILITY_ID EDMM", "ROLE ctr", "CHAN 118235", "FREQ 12580", "CHAN 125805"]
    both += lines[7:]
    munich = CenterIndex(parse_atc(both)).at(63.8, 19.0, 24000)
    assert munich is not None and munich.freqs_khz == [125800, 118235]


def test_every_centre_in_the_sims_own_data_is_loaded():
    # Run where X-Plane is installed (skipped elsewhere): each en-route centre the sim's atc.dat gives, with an
    # airspace and a frequency of either kind, is one the engine loads. Sweden, Polaris, Rhein, Hannover, Vilnius
    # and Ljubljana were dropped through 0.47.0, and no test or sweep noticed: their airspace was simply silent.
    import pytest

    from proatc.centers import ATC_FILES
    from proatc.navdata import APT_RELATIVE, find_apt_dat

    try:
        apt = find_apt_dat()
    except FileNotFoundError:
        pytest.skip("X-Plane is not installed here")
    root = apt.parents[len(APT_RELATIVE.parts) - 1]
    checked = 0
    for relative in ATC_FILES:
        path = root / relative
        if not path.exists():
            continue
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        expected, block = set(), []
        for line in lines:
            word = line.strip().split(" ")[0]
            block = [] if word == "CONTROLLER" else block + [line.strip()]
            if word == "CONTROLLER_END":
                fields = {row.split(" ")[0] for row in block}
                name = next((row[5:].strip() for row in block if row.startswith("NAME ")), "")
                facility = next((row[12:].strip() for row in block if row.startswith("FACILITY_ID ")), "")
                if "ROLE ctr" in block and name and {"FREQ", "CHAN"} & fields and "POINT" in fields:
                    expected.add((facility, name))
        loaded = {(center.facility, center.name) for center in parse_atc(lines)}
        assert expected - loaded == set(), f"centres in {relative} not loaded"
        checked += len(expected)
    if checked == 0:
        pytest.skip("no atc.dat in this X-Plane")


def test_a_hand_off_tuned_by_the_pilot_is_still_there_for_the_copilot_to_check_in_on(world, tmp_path, monkeypatch):  # noqa: F811
    """Before: drawing the window once the new frequency was tuned forgot the hand-off, and nobody ever checked in."""
    monkeypatch.setattr(config_module, "PROJECT_DIR", tmp_path)
    db, engine = in_the_cruise(world)
    engine.flight.next_frequency = "132.100"
    session = Session(Config(), emit=lambda event: None)
    session.bridge = FakeBridge({**at(51.0, 2.3, feet=36000, heading=90), "com1_khz": EAST, "zulu_seconds": 43200.0})
    session.db, session.book, session.engine = db, AtisBook(), engine
    session.stt, session.ready = SimpleNamespace(device="cpu"), True
    assert "next_frequency" not in build_state(session, db)["flight"]  # tuned: no longer offered
    assert engine.flight.next_frequency == "132.100"  # and not yet followed: that takes a call
