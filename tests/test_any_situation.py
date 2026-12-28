"""A pilot put anywhere in the made-up world, by hand: in the circuit, at a holding point with others on final, on a field
with no controller. Every controller met there is held to `AnyPilot.judge`."""

from __future__ import annotations

import itertools
import re

import pytest

from proatc import phraseology as say
from proatc.flightplan import FlightPlan
from proatc.intents import Intent
from proatc.navdata import prefer_airports
from proatc.radio import current_station
from proatc.replychecks import CONTACT, DIGIT, DIGITS, SQUAWK, spoken_khz
from proatc.weather import Cloud, Weather

from .anypilot import LEVEL, MOMENTS, Scripted, on_final, told, with_traffic
from .anyworld import BY_IDENT, FIELDS, Stand, aside, heard_on, made, way_between


@pytest.fixture(scope="module")
def worlds(tmp_path_factory):
    yield made(tmp_path_factory.mktemp("worlds"))
    prefer_airports([])


# ---- a visual flight ------------------------------------------------------------------------------------------------------

CONTROLLED = [known.ident for known in FIELDS if known.controlled]
MILE = 1852.0


@pytest.mark.parametrize("ident", CONTROLLED)
def test_a_visual_flight_leaves_and_comes_back(worlds, ident):
    """From the stand, out of the zone in each direction and in again: each step given once the one before it is done."""
    known = BY_IDENT[ident]
    american = known.country.startswith("USA")
    code = "one two zero zero" if american else "seven zero zero zero"
    for north in Scripted(worlds["messy"], ident).sides():
        pilot, way = Scripted(worlds["messy"], ident), "north" if north > 0 else "south"
        stand = known.stands[0]
        pilot.tune("tower")
        pilot.at(stand.x, stand.y, knots=0)
        assert "cleared for takeoff" not in (text := pilot.says("ready_for_departure", flight_rules="VFR")), text
        pilot.tune("delivery", "ground", "tower")
        text = pilot.says("request_clearance", flight_rules="VFR", compass=way)
        assert "V F R departure" in text and "approved" in text and code in text and way in text, text
        pilot.tune("ground", "tower")
        text = pilot.says("request_taxi")
        runway = pilot.engine.flight.runway
        assert say.runway(runway) in text and "taxi" in text, text
        x, course = known.strip(runway).ends[runway]
        side = -1 if known.strip(runway).y > stand.y else 1
        pilot.tune("tower")
        pilot.at(x, known.strip(runway).y + 60 * side, heading=course, knots=0, later=300)
        while "cross runway" in (text := pilot.says("ready_for_departure")):
            pass
        assert "cleared for takeoff" in text or "backtrack" in text or "back-taxi" in text, text
        pilot.at(x, known.strip(runway).y + 60 * side, heading=course, knots=0)
        along = 1 if course == 90 else -1
        for part in (0.2, 0.5):
            pilot.at(x + along * 2000 * part, known.strip(runway).y, height=0 if part < 0.3 else 300, heading=course)
            text = pilot.hears(10)
            assert "frequency change" not in text and "contact" not in text, f"over the runway: {text}"
        pilot.at(0, north * 3 * MILE, height=1500, heading=0 if north > 0 else 180)
        assert "frequency change" not in (text := pilot.hears(20)), f"three miles out: {text}"
        heard = []
        for miles in (6, 9, 12):
            pilot.at(0, north * miles * MILE, height=1500, heading=0 if north > 0 else 180)
            heard.append(pilot.hears(20))
        assert str(heard).count("frequency change approved") == 1, f"out of the zone: {heard}"
        pilot.engine.flight.contacted.clear()
        pilot.at(0, north * 8 * MILE, height=1500, heading=180 if north > 0 else 0)
        text = pilot.says("inbound", flight_rules="VFR")
        landing = known.strip(pilot.engine.flight.runway)
        x, course = landing.ends[pilot.engine.flight.runway]
        left_is_north = course == 270
        near_side = (north > 0) == (not left_is_north)
        assert "cleared to land" not in text and "report" in text, text
        across = "cross midfield" if american else "overhead"
        assert (across in text) == (not near_side), f"from the {way} to {pilot.engine.flight.runway}: {text}"
        assert not told(pilot.problems), told(pilot.problems)


LOW, FOG = (
    Weather(wind_dir_true=270, wind_kt=6, clouds=[Cloud(1.0, 800)], qnh_hpa=1009, visibility_sm=2),
    Weather(wind_dir_true=270, wind_kt=2, clouds=[Cloud(1.0, 100)], qnh_hpa=1009, visibility_sm=0.3),
)


@pytest.mark.parametrize("ident", CONTROLLED)
def test_visual_flight_is_not_given_in_cloud(worlds, ident):
    """Below what visual flight needs, nothing but special V F R, and not even that in fog."""
    known = BY_IDENT[ident]
    for weather in (LOW, FOG):
        for call in (
            "request_clearance",
            "request_circuits",
            "request_special_vfr",
            "inbound",
            "request_transit",
            "circuits in the air",
            "special in the air",
        ):
            pilot = Scripted(worlds["messy"], ident, weather)
            in_the_air = call in ("inbound", "request_transit") or "air" in call
            pilot.tune("tower") if in_the_air else pilot.tune("delivery", "ground", "tower")
            pilot.at(0, pilot.sides()[0] * 7 * MILE, height=1500) if in_the_air else pilot.at(
                known.stands[0].x, known.stands[0].y, knots=0
            )
            name = {"circuits in the air": "request_circuits", "special in the air": "request_special_vfr"}.get(call, call)
            text = pilot.says(name, flight_rules="VFR")
            given = "cleared" in text or "clearance" in text or "approved" in text
            special = "special" in call
            assert given == (special and weather is LOW), f"{call}, visibility {weather.visibility_sm}: {text}"
            assert special or "V F R" in text and "intentions" in text or "I F R" in text, text
            assert not told(pilot.problems), told(pilot.problems)


@pytest.mark.parametrize("ident", CONTROLLED)
def test_in_the_circuit_with_others(worlds, ident):
    """Downwind, base and final with an aircraft on final or on the runway: told to wait for it, and no longer than it is
    there."""
    known = BY_IDENT[ident]
    others = {"nobody": None, "five miles out": 5.0, "two miles out": 2.2, "on the runway": -0.3}
    for what, miles in others.items():
        pilot = Scripted(worlds["messy"], ident)
        pilot.tune("tower")
        pilot.at(0, pilot.sides()[0] * 4 * MILE, height=1000)
        pilot.says("inbound", flight_rules="VFR")
        runway = pilot.engine.flight.runway
        strip = known.strip(runway)
        x, course = strip.ends[runway]
        out = -1 if course == 90 else 1
        left = 1 if course == 90 else -1  # the circuit is flown to the left

        def busy(raw: dict, pilot=pilot, runway=runway, miles=miles) -> dict:
            return with_traffic(raw, on_final(pilot, known, runway, miles)) if miles is not None else raw

        where = {
            "downwind": (x, strip.y + left * 1500, course + 180),
            "base": (x + out * 1.6 * MILE, strip.y + left * 900, course - 90),
        }
        for position, (east, north, heading) in where.items():
            pilot.raw = busy(pilot.at(east, north, height=1000, heading=heading))
            text = pilot.says("position_report", position=position)
            waits = "extend downwind" in text or "orbit" in text or "three sixty" in text
            assert waits == ((what, position) in (("five miles out", "downwind"), ("two miles out", "base"))), (
                f"{position}, one {what}: {text}"
            )
            assert "cleared to land" not in text, text
            if "I will call your base" in text:
                pilot.at(x + out * 1.0 * MILE, north, height=1000, heading=heading)
                assert "turn base" in (text := pilot.hears(30)), f"the traffic has gone, and nobody calls the base: {text}"
        pilot.raw = busy(pilot.at(x + out * 1.4 * MILE, strip.y, height=450, heading=course))
        text = pilot.says("position_report", position="final")
        if what in ("nobody", "two miles out", "five miles out"):
            assert "cleared to land" in text, f"final, one {what}: {text}"
        else:
            assert "cleared to land" not in text and "continue" in text, f"final, one {what}: {text}"
            pilot.at(x + out * 1.2 * MILE, strip.y, height=400, heading=course, later=5)
            assert "cleared to land" in (text := pilot.hears(10)), f"the runway is free, and nothing is said: {text}"
        assert not told(pilot.problems), told(pilot.problems)


# ---- on the ground, from anywhere ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ident", CONTROLLED)
def test_the_way_over_the_taxiways_from_anywhere(worlds, ident):
    """From each place of the airport to each runway that taxiways reach, and to a stand: over the taxiways said, with each
    runway on the way named and no other (`AnyPilot.judge` and `facts`)."""
    known = BY_IDENT[ident]
    pilot = Scripted(worlds["messy"], ident, Weather(wind_dir_true=0, wind_kt=0, qnh_hpa=1009, visibility_sm=10), aircraft="B738")
    pilot.tune("ground", "tower")
    from_here = {name: at for name, at in known.nodes.items() if name in known.led_from(known.stands[0])}
    for x, y in from_here.values():
        for strip in known.strips:
            for end in strip.ends if strip.in_network else ():
                with aside(pilot.engine):
                    pilot.at(x, y, knots=0)
                    pilot.says("request_runway", runway=end)
                    pilot.says("request_taxi")
        with aside(pilot.engine):
            pilot.landed, pilot.engine.flight.has_been_airborne = True, True
            pilot.at(x, y, knots=0)
            pilot.says("runway_vacated")
        pilot.landed = False
    assert not told(pilot.problems), told(pilot.problems)


@pytest.mark.parametrize("ident", CONTROLLED)
def test_begun_on_a_runway(worlds, ident):
    """The app is started with the aircraft lined up, at each end of each runway: whatever is asked first, it leaves from
    there or is sent to another runway over the taxiways."""
    known = BY_IDENT[ident]
    for strip in known.strips:
        for end, (x, course) in strip.ends.items():
            if strip.length < 1800 or known.strip(end) is not strip:
                continue
            for asks in (
                ("ready_for_departure",),
                ("request_clearance", "ready_for_departure"),
                ("request_clearance", "request_taxi"),
            ):
                pilot = Scripted(
                    worlds["messy"], ident, Weather(wind_dir_true=course, wind_kt=5, qnh_hpa=1009, visibility_sm=10), "B738"
                )
                pilot.engine.set_plan(
                    FlightPlan(origin=ident, destination=pilot.destination.ident, route=known.way_out, cruise_ft=24000)
                )
                pilot.at(x + (40 if course == 90 else -40), strip.y, heading=course, knots=0)
                for name in asks:
                    pilot.tune(*(("delivery", "ground", "tower") if name == "request_clearance" else ("tower",)))
                    text = pilot.says(name)
                    if name == "request_clearance":
                        assert say.runway(end) in text, f"lined up on {end}: {text}"
                if asks == ("request_clearance", "ready_for_departure"):
                    assert f"runway {say.runway(end)}, cleared for takeoff" in text, f"lined up on {end}, cleared: {text}"
                assert not told(pilot.problems), told(pilot.problems)


# ---- others on final -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ident", CONTROLLED)
def test_another_on_final_at_every_distance(worlds, ident):
    """Where the taxi to each runway ends, ready, with somebody 1 to 14 miles out: cleared when it is far enough, and
    where it is said to be is where it is (`AnyPilot.others`)."""
    known = BY_IDENT[ident]
    for strip in known.strips:
        for end, (x, course) in strip.ends.items():
            if strip.length < 1800 or not strip.in_network or known.strip(end) is not strip:
                continue
            pilot = Scripted(
                worlds["messy"], ident, Weather(wind_dir_true=course, wind_kt=5, qnh_hpa=1009, visibility_sm=10), "B738"
            )
            pilot.engine.set_plan(
                FlightPlan(origin=ident, destination=pilot.destination.ident, route=known.way_out, cruise_ft=24000)
            )
            pilot.at(known.stands[0].x, known.stands[0].y, knots=0)
            pilot.tune("delivery", "ground", "tower")
            pilot.says("request_clearance")
            pilot.tune("ground", "tower")
            pilot.says("request_runway", runway=end)
            pilot.says("request_taxi")
            pilot.engine.flight.crossings = []
            pilot.tune("tower")
            east, _ = known.xy(pilot.world.back(pilot.engine.flight.taxi_route.points[-1]))
            before = known.xy(pilot.world.back(pilot.engine.flight.taxi_route.points[-2]))
            side = 80 if before[1] > strip.y else -80
            backtrack = abs(east - x) > 250
            for miles in (1, 2, 3, 5, 7, 8, 11, 14):
                with aside(pilot.engine):
                    raw = pilot.at(east, strip.y + side, heading=180 if side > 0 else 0, knots=0)
                    pilot.raw = with_traffic(raw, on_final(pilot, known, end, miles))
                    text = pilot.says("ready_for_departure")
                    given = re.search("cleared for takeoff|line up and wait", text) is not None
                    if miles < 4 or miles > 13 or not backtrack:
                        assert given == (miles > 4), f"{end} at {known.name} at {east:.0f}, one {miles} miles out: {text}"
            assert not told(pilot.problems), told(pilot.problems)


# ---- from where there is no controller ------------------------------------------------------------------------------------


TIME = re.compile(rf"\b((?:{DIGIT} ){{3}}{DIGIT})\b")


def on_the_field(world, known, planned: bool) -> Scripted:
    """Standing beside the runway of a place nobody controls."""
    pilot = Scripted(world, known.ident)
    where_to = pilot.destination.ident
    if planned:
        route = way_between(known.ident, where_to)
        pilot.engine.set_plan(FlightPlan(origin=known.ident, destination=where_to, route=route, cruise_ft=12000))
    pilot.khz = known.radios[0].khz
    pilot.at(0, known.strips[0].y + 150, knots=0)
    return pilot


def called(pilot: Scripted, name: str, **more) -> str:
    """What the one who answers on the frequency says, whoever that is, read back."""
    raw = {**pilot.raw, "com1_khz": pilot.khz}
    station = current_station(pilot.db, raw)[1]
    assert station is not None, f"nobody answers on {pilot.khz} for '{name}'"
    reply = pilot.call(Intent(name, **more), station, raw)
    if reply is not None and reply.expect:
        pilot.call(pilot.engine._readback_intent(reply.expect), station, raw)
    return (reply.text or reply.note) if reply is not None else ""


def minutes(text: str, pilot: Scripted) -> list[int]:
    """How many minutes from now each time said is."""
    now = int(pilot._raw()["zulu_seconds"] // 60)
    times = ["".join(DIGITS[word] for word in words.split()) for words in TIME.findall(text)]
    return [(int(each[:2]) * 60 + int(each[2:]) - now + 720) % 1440 - 720 for each in times]


@pytest.mark.parametrize("planned", (True, False))
@pytest.mark.parametrize("ident", [known.ident for known in FIELDS if not known.controlled])
def test_instrument_flight_from_a_field_with_no_controller(worlds, ident, planned):
    """The field says who gives the clearance. That controller clears it, releases it once it is
    ready, until a time that is still to come, and takes it on in the air."""
    known, wanted = BY_IDENT[ident], {"flight_rules": "IFR", "destination": "EDEB" if ident != "EDEB" else "EGWM"}
    pilot = on_the_field(worlds["messy"], known, planned)
    wanted["destination"] = pilot.destination.ident
    said = called(pilot, "request_clearance", **wanted)
    khz = [spoken_khz(words) for _, words in CONTACT.findall(said)] or [
        int(whole) * 1000 + int(part) for whole, part in re.findall(r"\b(1\d\d)\.(\d{3})\b", said)
    ]
    assert khz and any(name in said for name, (_, controls) in heard_on(khz[0], (known.lat, known.lon), 0).items() if controls), (
        said
    )
    pilot.khz = khz[0]
    with aside(pilot.engine):
        early = called(pilot, "ready_for_departure")
        assert "released for" not in early and "take" not in early, f"no clearance yet: {early}"
    said = called(pilot, "request_clearance", **wanted)
    assert SQUAWK.search(said) and LEVEL.search(said) and pilot.destination.spoken_name in said, said
    code = SQUAWK.search(said)[0]
    released = "released for" in said or "clearance void" in said
    for _ in range(2):  # the second time after the first release has run out
        if not released:
            said = called(pilot, "ready_for_departure")
        left = minutes(said, pilot)
        assert left and 3 <= max(left) <= 60, f"released until {left} minutes from now: {said}"
        with aside(pilot.engine):
            again = called(pilot, "request_clearance", **wanted)
            assert not SQUAWK.search(again) or code in again, f"another code: {code}, then: {again}"
        with aside(pilot.engine):
            pilot.at(2000, known.strips[0].y, height=1500, knots=150)
            seen = called(pilot, "check_in")
            assert re.search("radar contact|identified", seen), f"in the air, and calling: {seen}"
            assert not SQUAWK.search(seen), f"another code, once in the air: {seen}"
        pilot.at(0, known.strips[0].y + 150, knots=0, later=max(left) * 60 + 90)
        pilot.hears(60)
        released = False
    assert not told(pilot.problems), told(pilot.problems)


@pytest.mark.parametrize("planned", (True, False))
@pytest.mark.parametrize("ident", ("EGWM", "EDEB", "KFAR"))
def test_instrument_flight_taken_up_in_the_air(worlds, ident, planned):
    """A visual flight asks for its clearance on the way: a code, where to, and a level above the ground, once."""
    known = BY_IDENT[ident]
    for feet in (1200, 3500, 5500):
        pilot = on_the_field(worlds["messy"], known, planned)
        pilot.tune("approach")
        side = pilot.sides()[0] if known.radio("tower") else 1
        pilot.at(3000, side * 14000, height=feet, knots=120, heading=90)
        wanted = {"flight_rules": "IFR", "destination": pilot.destination.ident}
        called(pilot, "check_in")
        said = called(pilot, "request_clearance", **wanted)
        if contact := CONTACT.search(said):
            pilot.khz = spoken_khz(contact[2])
            said = called(pilot, "request_clearance", **wanted)
        assert SQUAWK.search(said) and LEVEL.search(said) and pilot.destination.spoken_name in said, said
        level = pilot.engine.flight.cleared_ft
        assert level >= known.elev + 1000, f"cleared at {level} feet over ground at {known.elev}: {said}"
        assert ("climb" in said) == (level > known.elev + feet + 200), f"at {known.elev + feet} feet, cleared at {level}: {said}"
        again = called(pilot, "request_clearance", **wanted)
        assert not SQUAWK.search(again), f"cleared already, and cleared anew: {again}"
        assert not told(pilot.problems), told(pilot.problems)


# ---- a visual flight, anywhere ---------------------------------------------------------------------------------------------

WHEREVER = ("whatever the window offers is answered", "whatever a pilot says is answered", "the same question gets the same answer",
            "what is refused changes nothing", "a call made again changes nothing")  # fmt: skip


@pytest.mark.parametrize("ident", [known.ident for known in FIELDS])
def test_a_visual_flight_wherever_it_is(worlds, ident):
    """Beside the runway, in the circuit, on final and further out, on each frequency there: with a controller, an
    information service or nobody, before anything is said and after its first call."""
    known, strip = BY_IDENT[ident], BY_IDENT[ident].strips[0]
    half = strip.length / 2
    stand = known.stands[0] if known.stands else Stand("", 0, strip.y + 150)
    places = (
        (stand.x, stand.y - strip.y, 0, 0),
        (0, 2200, 1000, 270),
        (-half - 3 * MILE, 0, 900, 90),
        (4 * MILE, 7 * MILE, 2500, 200),
        (4 * MILE, 14 * MILE, 3500, 200),
    )
    for (east, north, height, heading), (radio, first) in itertools.product(
        places, itertools.product(known.radios, (True, False))
    ):
        if (
            not height
            and radio.kind not in ("ground", "tower", "unicom")
            or not radio.civil
            or radio.kind in ("atis", "delivery")
        ):
            continue
        pilot = Scripted(worlds["messy"], ident)
        pilot.khz = radio.khz
        raw = pilot.at(east, strip.y + north, height=height, heading=heading, knots=90 if height else 0)
        station = current_station(pilot.db, raw)[1]
        if station is None:
            continue
        if not first:
            called(pilot, "inbound" if height else "request_taxi", flight_rules="VFR")
        for what in WHEREVER:
            pilot.put(what, MOMENTS[what], station, raw)
        with aside(pilot.engine):
            said = called(pilot, "request_flight_following")
            code = SQUAWK.search(said)
            if code:
                assert not re.search("seven zero zero zero|one two zero zero", code[0]), f"followed, on everybody's code: {said}"
                again = called(pilot, "request_flight_following")
                assert not SQUAWK.search(again) or SQUAWK.search(again)[0] == code[0], f"{said}, then {again}"
                ended = called(pilot, "cancel_flight_following")
                common = "one two zero zero" if known.country.startswith("USA") else "seven zero zero zero"
                assert common in ended, f"no longer followed, and still on its own code: {ended}"
        assert not told(pilot.problems), told(pilot.problems)


@pytest.mark.parametrize("ident", CONTROLLED)
def test_final_from_far_out_is_no_landing_clearance(worlds, ident):
    """A visual flight that says "final", or asks for a short approach: told how to join, or to go on, until it is near."""
    known = BY_IDENT[ident]
    for miles, name in itertools.product((14, 9, 6, 3), ("position_report", "established", "check_in", "request_short_approach")):
        for first, rules in ((True, None), (False, "VFR")):
            pilot = Scripted(worlds["messy"], ident)
            pilot.tune("tower")
            x, course = known.strips[0].ends[known.strips[0].west]
            pilot.at(x - miles * MILE, known.strips[0].y, height=300 * miles, heading=course)
            station = current_station(pilot.db, pilot.raw)[1]
            if station is None or station.kind != "tower":
                continue  # out of its range, or another controller of the airport is on its frequency
            if not first:
                pilot.says("inbound", flight_rules=rules)
            text = pilot.says(name, **({"position": "final"} if name == "position_report" else {}))
            assert miles < 5 or "cleared to land" not in text, f"{miles} miles out, '{name}': {text}"
            assert miles > 5 or "cleared to land" in text, f"{miles} miles out, '{name}': {text}"
            assert not told(pilot.problems), told(pilot.problems)


@pytest.mark.parametrize("ident", CONTROLLED)
def test_on_the_runway_or_not(worlds, ident):
    """To its very end, and no further; not at a holding point beside it, nor on a taxiway that passes its end."""
    known, pilot = BY_IDENT[ident], Scripted(worlds["messy"], ident)
    for strip in known.strips:
        half = strip.length / 2
        for along, beside, there in (
            (0, 0, 1),
            (half, 0, 1),
            (-half, 0, 1),
            (half - 5, 20, 1),
            (0, 45, 0),
            (0, -60, 0),
            (half + 45, 0, 0),
        ):
            place = (strip.x + along, strip.y + beside)
            others = any(abs(each.off(*place)[1]) < 45 for each in (*known.strips, *known.across) if each is not strip)
            if there or not others:
                raw = pilot.at(*place, knots=0)
                assert pilot.engine.on_runway(pilot.origin, raw) == bool(there), (
                    f"{strip.west}: {along:.0f} m along, {beside} m beside"
                )
