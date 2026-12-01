"""Real aircraft around the sim's position: what is kept of the service's answer, what is sent to it, how an
aircraft ages between answers, how often the service is asked, a feed played back from a file, what a controller
must not act on, and how the real aircraft join the sim's own.

Nothing here reaches the network: the service is a function the test hands in, and `realtraffic.ask` is replaced
for every test by one that fails. Every aircraft is made up."""

from __future__ import annotations

import json
import random
import socket
from pathlib import Path

import httpx
import pytest

from proatc import realtraffic, traffic
from proatc.config import Config
from proatc.flightplan import FlightPlan
from proatc.navdata import distance_nm
from proatc.realtraffic import Aircraft, Answer, Budget, RealTraffic, Recording, move, regime_of
from proatc.replay import REAL_TRAFFIC_NM, snapshot
from proatc.xpbridge import XPBridge
from tests.test_ifr import at
from tests.test_journal import lines, session_with_journal
from tests.test_next import with_traffic
from tests.test_radio_loop import FakeBridge
from tests.test_realism import APRON

FIXTURES = Path(__file__).parent / "fixtures" / "real_traffic"
ASK, CLIENT = realtraffic.ask, httpx.Client  # the real ones, for the tests that give `ask` a transport of their own

PARKED = at(51.0, 0.0, on_ground=True)
TAXIING = {**PARKED, "groundspeed_ms": 6.0}
CLIMBING = at(51.0, 0.0, feet=5000)
CRUISING = at(51.0, 0.0, feet=36000)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test asked the real service")

    monkeypatch.setattr(realtraffic, "ask", refuse)


def answer(name: str) -> dict:
    """One answer of the service, as saved in tests/fixtures/real_traffic."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def record(ident: str = "abc001", **fields) -> dict:
    """One aircraft as the service sends it: an airliner in the air, unless told otherwise."""
    return {
        "hex": ident, "type": "adsb_icao", "flight": "TST123  ", "r": "N123AB", "t": "B738", "category": "A3",
        "alt_baro": 3000, "gs": 180.0, "track": 90.0, "baro_rate": 0, "lat": 51.0, "lon": 0.0, "seen_pos": 0.0,
        **fields,
    }  # fmt: skip


def without(one: dict, *keys: str) -> dict:
    return {key: value for key, value in one.items() if key not in keys}


def on_the_ground(ident: str = "abc002", **fields) -> dict:
    standing = {"alt_baro": "ground", "gs": 10.0, "true_heading": 180.0}
    return {**without(record(ident), "track", "baro_rate"), **standing, **fields}


def plane(ident="abc001", lat=51.0, lon=0.0, feet=3000.0, track=90.0, speed=180.0, rate=0.0, on_ground=False,
          geom=None, seen_at=0.0) -> Aircraft:  # fmt: skip
    """One aircraft as `parse` hands it to the feed."""
    return Aircraft(ident, lat, lon, on_ground, None if on_ground else feet, geom, track, speed,
                    0.0 if on_ground else rate, "TST123", "N123AB", "B738", "adsb_icao", seen_at)  # fmt: skip


def entry(ident="abc001", lat=51.0, lon=0.1, feet=3000.0, heading=270.0, speed=140, on_ground=False, **more) -> dict:
    """One aircraft as the feed writes it into the sim's snapshot, under `real_traffic`."""
    return {
        "id": ident, "lat": lat, "lon": lon, "altitude_ft": None if on_ground else feet, "heading_true": heading,
        "speed_kt": speed, "vertical_fpm": 0 if on_ground else -700, "on_ground": on_ground, "kind": "B738",
        "callsign": "TST123", "registration": "N123AB", "age_s": 3.0, "ignored": "", "distance_nm": 4.2,
        **more,
    }  # fmt: skip


class Service:
    """Stands in for the service: gives the answer it was last handed, and remembers what it was asked."""

    def __init__(self):
        self.asked: list[tuple] = []
        self.answer = Answer([])

    def __call__(self, lat, lon, radius_nm, key=None, clock=None):
        self.asked.append((lat, lon, radius_nm, key))
        return self.answer


def a_feed(**options) -> tuple[RealTraffic, list[float], Service]:
    """A feed on a clock the test moves, asking a service the test answers for."""
    now, service = [0.0], Service()
    return RealTraffic(fetch=service, clock=lambda: now[0], **options), now, service


def looked(feed: RealTraffic, now: list[float], raw: dict, until: float) -> list[float]:
    """The seconds at which the service was asked, with the sim read and the feed looking once a second, as in the app."""
    times = []
    while now[0] <= until:
        feed.observe(raw)
        if feed.poll():
            times.append(now[0])
        now[0] += 1.0
    return times


def shown(feed: RealTraffic, raw: dict | None = None) -> dict[str, dict]:
    return {one["id"]: one for one in feed.current(raw)}


# ---- what is kept of an answer ----------------------------------------------------


def test_an_answer_keeps_the_aircraft_that_can_be_placed_and_leaves_out_the_rest():
    found = {one.hex: one for one in realtraffic.parse(answer("overhead.json"), now=100.0)}
    # Left out: a TIS-B target, a multilaterated one on the ground, a service vehicle, one with no altitude, one last
    # seen 45 seconds ago, one with no position, one in the air with no track.
    assert sorted(found) == ["abc001", "abc002", "abc00a", "abc00b", "abc00c"]

    airliner = found["abc001"]
    assert (airliner.callsign, airliner.registration, airliner.kind) == ("TST123", "N123AB", "B738")
    assert (airliner.lat, airliner.lon, airliner.on_ground) == (51.0, -0.85023, False)
    assert (airliner.baro_ft, airliner.geom_ft, airliner.speed_kt, airliner.vertical_fpm) == (1600.0, 1675.0, 151.3, -704.0)
    assert airliner.track == 269.8  # in the air: the track over the ground, not where the nose points
    assert airliner.seen_at == pytest.approx(100.0 - 0.412)  # when the position was true, not when it arrived

    taxiing = found["abc002"]
    assert (taxiing.callsign, taxiing.registration) == ("TST456", "X-TSTA")  # as written on the aircraft, in capitals
    assert taxiing.on_ground and taxiing.baro_ft is None and taxiing.vertical_fpm == 0.0
    assert (taxiing.track, taxiing.speed_kt) == (92.8, 12.5)  # on the ground: the heading

    multilaterated = found["abc00a"]  # in the air a multilaterated position is good enough
    assert (multilaterated.source, multilaterated.callsign, multilaterated.registration) == ("mlat", "", "X-TSTB")
    assert airliner.source.startswith("adsb")
    assert (multilaterated.baro_ft, multilaterated.geom_ft, multilaterated.vertical_fpm) == (4300.0, None, 320.0)

    by_gps_height = found["abc00b"]  # the address in small letters, the callsign without its space, the track in 0-360
    assert (by_gps_height.callsign, by_gps_height.track) == ("TST55", 45.0)
    assert (by_gps_height.baro_ft, by_gps_height.geom_ft, by_gps_height.vertical_fpm) == (None, 4100.0, 640.0)

    standing = found["abc00c"]  # parked with its transponder on: no heading, and none is needed
    assert standing.on_ground and standing.track is None and standing.speed_kt == 0.0


DROPPED = {
    "no position": without(record(), "lat", "lon"),
    "no latitude": without(record(), "lat"),
    "a latitude off the globe": record(lat=91.0),
    "a longitude off the globe": record(lon=-180.5),
    "a position in words": record(lat="51.0"),
    "a position that is true or false": record(lat=True),
    "a position that is not a number": record(lon=float("nan")),
    "no address": without(record(), "hex"),
    "an address that is a number": record(hex=11259375),
    "an empty address": record(hex="~"),
    "no age of the position": without(record(), "seen_pos"),
    "an age in words": record(seen_pos="1.0"),
    "a position from the future": record(seen_pos=-1.0),
    "an old position": record(seen_pos=realtraffic.STALE_S + 0.1),
    "no altitude": without(record(), "alt_baro"),
    "an altitude in words": record(alt_baro="unknown"),
    "TIS-B": record(type="tisb_icao"),
    "TIS-B, tracked": record(type="tisb_trackfile"),
    "Mode S only": record(type="mode_s"),
    "no source": without(record(), "type"),
    "multilaterated, on the ground": on_the_ground(type="mlat"),
    "by satellite, on the ground": on_the_ground(type="adsc"),
    "a service vehicle": on_the_ground(category="C2"),
    "an emergency vehicle": on_the_ground(category="C1"),
    "an obstacle": record(category="c3"),
    "no track in the air": without(record(), "track"),
}


@pytest.mark.parametrize("why", DROPPED)
def test_what_is_left_out_of_an_answer(why):
    assert len(realtraffic.parse({"ac": [record(), on_the_ground()]})) == 2  # as they stand, both are kept
    assert realtraffic.parse({"ac": [DROPPED[why]]}) == [], why


def test_what_is_kept_of_an_answer_all_the_same():
    def one(sent: dict) -> Aircraft:
        (kept,) = realtraffic.parse({"ac": [sent]}, now=50.0)
        return kept

    assert one(record(seen_pos=realtraffic.STALE_S)).seen_at == 50.0 - realtraffic.STALE_S  # just fresh enough
    assert [one(record(type=source)).source[:4] for source in ("adsr_icao", "mlat", "adsc", "ADSB_ICAO")] == [
        "adsr",
        "mlat",
        "adsc",
        "adsb",
    ]
    assert one(without(record(), "category")).kind == "B738" and one(record(category="B1")).hex == "abc001"
    assert one(record(alt_baro=None, alt_geom=4100)).geom_ft == 4100.0  # a GPS height will do
    # The direction: the track in the air, the heading on the ground, whichever of the others is there otherwise.
    assert one(record(track=90.0, true_heading=120.0, mag_heading=121.0)).track == 90.0
    assert one(without(record(true_heading=120.0), "track")).track == 120.0
    assert one(without(record(mag_heading=121.0), "track")).track == 121.0
    assert one(on_the_ground(track=90.0)).track == 180.0 and one(without(on_the_ground(track=90.0), "true_heading")).track == 90.0
    assert one(record(track=360.0)).track == 0.0 and one(record(track=-10.0)).track == 350.0
    # The speeds: none is nought, and a climb rate by GPS stands in for one by pressure.
    assert one(without(record(), "gs")).speed_kt == 0.0 and one(record(gs=-5.0)).speed_kt == 0.0
    assert one(without(record(geom_rate=-900), "baro_rate")).vertical_fpm == -900.0
    assert one(without(record(), "baro_rate")).vertical_fpm == 0.0 and one(on_the_ground(baro_rate=-64)).vertical_fpm == 0.0
    # The names: trimmed, in capitals, letters, digits and a dash only, and no longer than a callsign is.
    named = one(record(flight=" tst-12/3 \n", r="n123ab", t="b738x", hex="~ABC001"))
    assert (named.callsign, named.registration, named.kind, named.hex) == ("TST-123", "N123AB", "B738", "abc001")
    assert one(record(flight="A" * 40)).callsign == "A" * 12
    assert (one(record(flight=None, r=7)).callsign, one(record(flight=None, r=7)).registration) == ("", "")


def test_the_source_is_kept_as_the_service_writes_it():
    (kept,) = realtraffic.parse({"ac": [record(type="adsb_icao")]})
    assert kept.source == "adsb_icao"


@pytest.mark.parametrize("payload", [None, "ac", 7, [], {}, {"ac": None}, {"ac": "abc001"}, {"ac": {"hex": "abc001"}},
                                     {"ac": [None, 3, "abc001", [], [record()]]}])  # fmt: skip
def test_an_answer_that_is_not_one_holds_no_aircraft(payload):
    assert realtraffic.parse(payload) == []


def test_no_more_of_one_answer_is_kept_than_the_feed_can_use():
    crowd = {"ac": [record(f"{number:06x}") for number in range(realtraffic.MAX_AIRCRAFT + 100)]}
    kept = realtraffic.parse(crowd)
    assert len(kept) == realtraffic.MAX_AIRCRAFT and kept[-1].hex == f"{realtraffic.MAX_AIRCRAFT - 1:06x}"


# ---- what is sent -----------------------------------------------------------------


def test_the_position_sent_is_rounded_and_the_radius_widened_to_cover_it():
    assert realtraffic.asked_position(51.4775, -0.4614, 40) == (51.5, -0.5, 45)
    assert realtraffic.asked_position(-33.9461, 151.1772, 40) == (-33.9, 151.2, 45)
    assert realtraffic.asked_position(51.0, -1.0, 12.2) == (51.0, -1.0, 18)  # a whole number of miles, rounded up
    assert realtraffic.asked_position(51.0, -1.0, 244)[2] == 249
    assert realtraffic.asked_position(51.0, -1.0, 246)[2] == 250 == realtraffic.MAX_RADIUS_NM  # the service's limit
    assert realtraffic.asked_position(51.0, -1.0, 9999)[2] == 250
    # Wherever the aircraft is, the place sent is on the tenth-of-a-degree grid, and near enough to the real one
    # that the wider radius still covers what was asked for.
    rng = random.Random(1)
    for _ in range(500):
        lat, lon = rng.uniform(-80, 80), rng.uniform(-179.9, 179.9)
        sent_lat, sent_lon, radius = realtraffic.asked_position(lat, lon, 40)
        assert abs(sent_lat - lat) <= 0.05 + 1e-9 and abs(sent_lon - lon) <= 0.05 + 1e-9
        assert f"{sent_lat:.1f}" == str(sent_lat) and f"{sent_lon:.1f}" == str(sent_lon)  # one decimal, nothing after it
        assert distance_nm(lat, lon, sent_lat, sent_lon) <= realtraffic.ROUND_SLACK_NM
        assert radius - realtraffic.ROUND_SLACK_NM >= 40


def offline(monkeypatch, handler, addresses=(None,)) -> None:
    """Give `ask` a service of the test's own: every request goes to `handler`, none to the network."""
    monkeypatch.setattr(realtraffic, "_addresses", lambda: list(addresses))
    monkeypatch.setattr(realtraffic, "_answered", [])
    monkeypatch.setattr(httpx, "Client", lambda **options: CLIENT(transport=httpx.MockTransport(handler), **options))


def test_only_the_rounded_position_and_the_radius_are_sent(monkeypatch):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, headers={"x-ratelimit-remaining": "499"}, json={"ac": [record()]})

    offline(monkeypatch, handler)
    status, headers, body = ASK(51.4775, -0.4614, 40)
    assert (status, headers["x-ratelimit-remaining"], json.loads(body)["ac"][0]["hex"]) == (200, "499", "abc001")
    (request,) = requests
    assert str(request.url) == f"https://{realtraffic.HOST}/v2/point/51.5/-0.5/45" and request.method == "GET"
    assert request.content == b"" and request.url.query == b""
    assert request.headers["user-agent"] == "ProATC" and "x-api-key" not in request.headers
    assert set(request.headers) <= {"host", "user-agent", "accept", "accept-encoding", "connection"}  # and nothing else
    for told in ("51.47", "0.46", "4614", "4775"):
        assert told not in str(request.url) + str(dict(request.headers))  # where the aircraft really is stays here

    ASK(51.4775, -0.4614, 40, key="a-key-of-the-users-own")
    assert requests[-1].headers["x-api-key"] == "a-key-of-the-users-own"  # their own key, when they have set one


def test_an_address_of_the_service_that_is_down_does_not_cost_the_answer(monkeypatch):
    tried = []

    def handler(request: httpx.Request) -> httpx.Response:
        tried.append(request.url.host)
        if request.url.host == "192.0.2.1":
            raise httpx.ConnectTimeout("down")
        return httpx.Response(200, json={"ac": []})

    offline(monkeypatch, handler, addresses=("192.0.2.1", "192.0.2.2"))
    assert ASK(51.0, -1.0, 40)[0] == 200 and tried == ["192.0.2.1", "192.0.2.2"]
    assert realtraffic._answered == ["192.0.2.2"]  # and the one that answered is tried first from now on

    def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    offline(monkeypatch, dead, addresses=("192.0.2.1", "192.0.2.2"))
    with pytest.raises(httpx.ConnectError):
        ASK(51.0, -1.0, 40)


def test_the_addresses_are_tried_with_the_one_that_last_answered_first(monkeypatch):
    def name_service(host, port, *rest):
        assert host == realtraffic.HOST
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"192.0.2.{last}", port)) for last in (1, 2, 2, 3, 4, 5, 6)]

    monkeypatch.setattr(socket, "getaddrinfo", name_service)
    monkeypatch.setattr(realtraffic, "_answered", [])
    assert realtraffic._addresses() == ["192.0.2.1", "192.0.2.2", "192.0.2.3", "192.0.2.4"][: realtraffic.MAX_ADDRESSES]
    monkeypatch.setattr(realtraffic, "_answered", ["192.0.2.3"])
    assert realtraffic._addresses()[:2] == ["192.0.2.3", "192.0.2.1"]

    def no_name_service(*args):
        raise OSError("no network")

    monkeypatch.setattr(socket, "getaddrinfo", no_name_service)
    assert realtraffic._addresses() == [None]  # the name itself: the system finds it, or does not


def test_an_answer_too_large_to_be_one_is_not_read_to_the_end(monkeypatch):
    monkeypatch.setattr(realtraffic, "MAX_BODY", 200)
    offline(monkeypatch, lambda request: httpx.Response(200, content=b" " * 5000))
    with pytest.raises(ValueError, match="too large"):
        ASK(51.0, -1.0, 40)


def test_the_services_answer_is_read_and_its_refusals_understood(monkeypatch):
    reply: list = []

    def ask(lat, lon, radius_nm, key=None):
        if isinstance(reply[0], Exception):
            raise reply[0]
        return reply[0]

    def fetched(*said) -> Answer:
        reply[:] = [said[0] if len(said) == 1 else said]
        return realtraffic.fetch(51.4775, -0.4614, 40, clock=lambda: 100.0)

    monkeypatch.setattr(realtraffic, "ask", ask)
    good = fetched(200, {"x-ratelimit-remaining": "499"}, json.dumps(answer("overhead.json")).encode())
    assert len(good.aircraft) == 5 and (good.remaining, good.wait_s, good.error) == (499, None, "")
    assert good.aircraft[0].seen_at == pytest.approx(100.0 - 0.412)  # on the feed's own clock
    assert fetched(200, {}, b'{"ac": []}') == Answer([], None)  # an empty sky is an answer

    assert fetched(429, {"retry-after": "120"}, b"") == Answer(None, 0, 120.0, "the service's daily limit is reached")
    assert fetched(429, {"x-ratelimit-reset": "900"}, b"").wait_s == 900.0
    assert fetched(429, {}, b"").wait_s == 3600.0  # it did not say for how long: an hour
    assert fetched(503, {}, b"") == Answer(None, None, None, "the service answered 503")
    assert fetched(httpx.ConnectTimeout("no answer")) == Answer(None, None, None, "ConnectTimeout")
    assert fetched(httpx.ReadError("cut off")).error == "ReadError"
    assert fetched(200, {}, b"<html>busy</html>") == Answer(None, None, None, "JSONDecodeError")
    assert fetched(ValueError("the answer was too large")).error == "the answer was too large"


# ---- ageing -----------------------------------------------------------------------


def test_between_answers_an_aircraft_is_moved_along_its_track():
    feed, now, _ = a_feed()
    feed.update([plane(speed=180.0, track=90.0), plane("abc002", 51.5, 0.0, speed=240.0, track=180.0)], 0.0)
    assert (shown(feed)["abc001"]["lat"], shown(feed)["abc001"]["lon"], shown(feed)["abc001"]["age_s"]) == (51.0, 0.0, 0.0)
    now[0] = 20.0
    east, south = shown(feed)["abc001"], shown(feed)["abc002"]
    assert east["lat"] == 51.0 and east["lon"] > 0 and distance_nm(51.0, 0.0, 51.0, east["lon"]) == pytest.approx(1.0, abs=0.01)
    assert south["lon"] == 0.0 and south["lat"] == pytest.approx(51.5 - (240 * 20 / 3600) / 60, abs=1e-5)
    assert (east["age_s"], east["heading_true"], east["speed_kt"]) == (20.0, 90.0, 180)
    # What the feed says of it besides: who it is, and nothing held against it.
    assert (east["callsign"], east["registration"], east["kind"], east["ignored"]) == ("TST123", "N123AB", "B738", "")
    assert (east["on_ground"], east["altitude_ft"], east["vertical_fpm"]) == (False, 3000, 0)


def test_an_aircraft_not_heard_of_again_is_dropped_after_the_coast_time():
    feed, now, _ = a_feed()
    feed.update([plane()], 0.0)
    coast = feed.coast_s()
    assert coast >= realtraffic.COAST_S
    now[0] = coast
    assert "abc001" in shown(feed) and feed.status()["count"] == 1
    now[0] = coast + 0.1
    assert shown(feed) == {} and feed.status()["count"] == 0
    feed.update([plane(lon=0.2, seen_at=now[0])], now[0])  # heard of again: it is back
    assert shown(feed)["abc001"]["lon"] == 0.2


def test_the_coast_time_is_longer_where_the_service_is_asked_less_often():
    feed, now, _ = a_feed()
    feed.observe(CLIMBING)
    assert feed.coast_s() == realtraffic.COAST_S
    feed.observe(CRUISING)
    assert feed.coast_s() == 1.5 * realtraffic.POLL["high"] > realtraffic.COAST_S
    feed.update([plane(lat=52.0)], 0.0)
    now[0] = realtraffic.POLL["high"] + 10.0  # an answer a little late does not empty the cruise's sky
    assert "abc001" in shown(feed)


@pytest.mark.parametrize(("slow", "quick"), [("parked", "ground"), ("high", "low")])
def test_an_answer_taken_at_a_slow_rate_is_kept_until_the_next_one_when_the_rate_quickens(slow, quick):
    # From a real session: X-Plane was paused, so the service was asked every 45 seconds. It was unpaused, and for
    # the seconds until the next answer the controllers had no real aircraft at all: 40 of them, then none, then 41.
    before, after = {"parked": (PAUSED, PARKED), "high": (CRUISING, CLIMBING)}[slow]
    every, sooner = realtraffic.POLL[slow], realtraffic.POLL[quick]
    assert 1.5 * sooner <= realtraffic.COAST_S < every + 4
    feed, now, service = a_feed()
    service.answer = Answer([plane(lat=51.2, seen_at=-4.0)])  # a position four seconds old when the service sent it
    assert looked(feed, now, before, every - sooner) == [0.0]
    for second in range(int(every - sooner) + 1, int(every)):  # the rate quickens; the next answer is still to come
        now[0] = float(second)
        assert [one["id"] for one in feed.observe(after)["real_traffic"]] == ["abc001"], second
        assert feed.poll() is False and feed.status()["count"] == 1
    assert feed.interval_s() == sooner
    service.answer = Answer([plane(lat=51.2, seen_at=every)])
    assert looked(feed, now, after, every) == [every]  # no later than it was due at the slow rate
    assert feed.coast_s() == realtraffic.COAST_S  # and from then on an aircraft coasts as long as this rate allows
    now[0] = every + realtraffic.COAST_S + 0.5
    assert shown(feed) == {}


def test_a_slow_ground_target_is_left_where_it_was_seen():
    feed, now, _ = a_feed()
    feed.update(
        [
            plane("abc001", on_ground=True, speed=realtraffic.EXTRAPOLATE_GROUND_KT - 1, track=90.0),  # creeping onto a stand
            plane("abc002", 51.1, 0.0, on_ground=True, speed=15.0, track=90.0),  # taxiing
            plane("abc003", 51.2, 0.0, on_ground=True, speed=15.0, track=None),  # moving, nobody knows which way
        ],
        0.0,
    )
    now[0] = 30.0
    still, taxiing, lost = (shown(feed)[ident] for ident in ("abc001", "abc002", "abc003"))
    assert (still["lat"], still["lon"]) == (51.0, 0.0)
    assert distance_nm(51.1, 0.0, taxiing["lat"], taxiing["lon"]) == pytest.approx(15 * 30 / 3600, abs=0.005)
    assert (lost["lat"], lost["lon"], lost["heading_true"]) == (51.2, 0.0, None)
    assert still["altitude_ft"] is None and still["on_ground"] and still["vertical_fpm"] == 0


def test_the_altitude_is_carried_on_by_the_vertical_speed_within_bounds():
    feed, now, _ = a_feed()
    feed.update(
        [
            plane("abc001", feet=3000.0, rate=-600.0),
            plane("abc002", 51.1, feet=9000.0, rate=-6000.0),
            plane("abc003", 51.2, feet=9000.0, rate=6000.0),
            plane("abc004", 51.3, feet=3000.0, rate=0.0),
        ],
        0.0,
    )
    now[0] = 30.0
    assert [shown(feed)[ident]["altitude_ft"] for ident in ("abc001", "abc004")] == [2700, 3000]
    now[0] = 40.0  # 4,000 feet at that rate: more than is believed of a guess
    assert shown(feed)["abc002"]["altitude_ft"] == 9000 - realtraffic.MAX_CLIMB_FT
    assert shown(feed)["abc003"]["altitude_ft"] == 9000 + realtraffic.MAX_CLIMB_FT


def test_a_pressure_altitude_is_corrected_with_the_sims_pressure_below_the_transition():
    feed, _, _ = a_feed()
    feed.update(
        [
            plane("abc001", feet=3000.0),
            plane("abc002", 51.1, feet=20000.0),
            plane("abc003", 51.2, feet=3000.0, geom=3400.0),
            Aircraft("abc004", 51.3, 0.0, False, None, 4100.0, 90.0, 120.0, 0.0),  # a GPS height and nothing else
        ],
        0.0,
    )
    high = {"wx_qnh_pas": 102325.0}  # ten hectopascals above standard
    corrected = shown(feed, high)
    assert corrected["abc001"]["altitude_ft"] == round(3000 + 10 * realtraffic.FT_PER_HPA) == 3273
    assert corrected["abc002"]["altitude_ft"] == 20000  # a flight level is a flight level
    assert corrected["abc003"]["altitude_ft"] == 3273  # the pressure altitude, corrected, before the GPS height
    assert corrected["abc004"]["altitude_ft"] == 4100
    assert shown(feed, {"wx_qnh_pas": 98325.0})["abc001"]["altitude_ft"] == round(3000 - 30 * realtraffic.FT_PER_HPA)
    # With no pressure from the sim: the GPS height where there is one, the pressure altitude as it came otherwise.
    for raw in (None, {}, {"wx_qnh_pas": 0.0}, {"wx_qnh_pas": 50000.0}, {"wx_qnh_pas": "high"}, {"wx_qnh_pas": None}):
        plain = shown(feed, raw)
        assert [plain[ident]["altitude_ft"] for ident in ("abc001", "abc002", "abc003", "abc004")] == [3000, 20000, 3400, 4100]


def test_an_older_position_does_not_replace_a_newer_one():
    feed, now, _ = a_feed()
    feed.update([plane(lon=0.0, speed=0.0, seen_at=10.0)], 10.0)
    feed.update([plane(lon=0.5, speed=0.0, seen_at=8.0)], 12.0)  # an answer that was slow to arrive
    feed.update([plane(lon=0.7, speed=0.0, seen_at=10.0)], 12.0)  # and the same moment again
    now[0] = 12.0
    assert shown(feed)["abc001"]["lon"] == 0.0
    feed.update([plane(lon=0.1, speed=0.0, seen_at=11.0)], 12.0)
    assert shown(feed)["abc001"]["lon"] == 0.1


# ---- a ground target that jumps ---------------------------------------------------


def test_a_ground_target_that_jumps_is_not_believed_for_two_minutes():
    feed, now, _ = a_feed()
    stand, elsewhere = (51.0031, -1.0005), (51.0081, -1.0005)  # 556 metres apart
    parked = {"on_ground": True, "speed": 0.0, "track": 180.0}
    feed.update([plane("abc00c", *stand, **parked, seen_at=0.0)], 0.0)
    assert shown(feed)["abc00c"]["ignored"] == ""
    for now[0] in (15.0, 30.0, 45.0, 60.0, 75.0, 90.0, 105.0, 120.0):
        feed.update([plane("abc00c", *elsewhere, **parked, seen_at=now[0])], now[0])
        assert shown(feed)["abc00c"]["ignored"] == "position jumps", now[0]
        assert traffic.real_targets({"real_traffic": feed.current()}) == []  # and no controller acts on it
    now[0] = 15.0 + realtraffic.JUMP_QUARANTINE_S - 0.1
    feed.update([plane("abc00c", *elsewhere, **parked, seen_at=now[0])], now[0])
    assert shown(feed)["abc00c"]["ignored"] == "position jumps"
    now[0] = 15.0 + realtraffic.JUMP_QUARANTINE_S  # it has stayed where it jumped to: believed again
    assert shown(feed)["abc00c"]["ignored"] == ""
    assert [target.ident for target in traffic.real_targets({"real_traffic": feed.current()})] == ["abc00c"]


def test_a_ground_target_that_moved_as_far_as_its_speed_explains_has_not_jumped():
    feed, now, _ = a_feed()
    feed.update(
        [
            plane("abc001", 51.0, -1.0, on_ground=True, speed=20.0, track=90.0),  # taxiing: 150 metres in 15 seconds
            plane("abc002", 51.0, -0.98, on_ground=True, speed=125.0, track=270.0),  # the landing roll: 900 metres
            plane("abc003", 51.01, -1.0, on_ground=True, speed=0.0, track=0.0),  # nudged 100 metres: GPS on a stand
            plane("abc004", 51.02, -1.0, feet=400.0, speed=140.0, track=270.0),  # in the air, then down two miles on
        ],
        0.0,
    )
    now[0] = 15.0
    feed.update(
        [
            plane("abc001", *move(51.0, -1.0, 90.0, 150 / 1852), on_ground=True, speed=20.0, track=90.0, seen_at=15.0),
            plane("abc002", *move(51.0, -0.98, 270.0, 900 / 1852), on_ground=True, speed=40.0, track=270.0, seen_at=15.0),
            plane("abc003", *move(51.01, -1.0, 0.0, 100 / 1852), on_ground=True, speed=0.0, track=0.0, seen_at=15.0),
            plane("abc004", *move(51.02, -1.0, 270.0, 2.0), on_ground=True, speed=120.0, track=270.0, seen_at=15.0),
        ],
        15.0,
    )
    assert {ident: one["ignored"] for ident, one in shown(feed).items()} == dict.fromkeys(
        ("abc001", "abc002", "abc003", "abc004"), ""
    )


def test_the_saved_answers_fifteen_seconds_apart_show_one_jump():
    feed, now, _ = a_feed()
    now[0] = 100.0
    feed.update(realtraffic.parse(answer("overhead.json"), 100.0), 100.0)
    assert sorted(shown(feed)) == ["abc001", "abc002", "abc00a", "abc00b", "abc00c"]
    now[0] = 115.0
    feed.update(realtraffic.parse(answer("fifteen_seconds_later.json"), 115.0), 115.0)
    after = shown(feed)
    assert after["abc00c"]["ignored"] == "position jumps"  # standing still, and half a kilometre from where it stood
    assert after["abc002"]["ignored"] == "" and after["abc002"]["lon"] > -0.996  # taxiing east, as far as it would
    assert after["abc001"]["lon"] == pytest.approx(-0.86692, abs=0.0005) and after["abc001"]["altitude_ft"] < 1600
    assert "abc00d" in after  # new in this answer
    assert (after["abc00a"]["callsign"], after["abc00a"]["registration"]) == ("X-TSTB", "X-TSTB")  # no flight number
    # Not in this answer, and still believed for a while: moved on along its track.
    assert after["abc00a"]["age_s"] == pytest.approx(18.2) and after["abc00a"]["lat"] > 51.08 and after["abc00a"]["lon"] < -1.1


def test_an_aircraft_long_gone_is_forgotten_and_does_not_jump_when_it_comes_back():
    feed, now, _ = a_feed()
    parked = {"on_ground": True, "speed": 0.0, "track": 0.0}
    feed.update([plane("abc001", 51.0, -1.0, **parked)], 0.0)
    now[0] = realtraffic.FORGET_S + 1.0
    feed.update([], now[0])  # an answer without it, five minutes on: what was known of it goes
    now[0] += 15.0
    feed.update([plane("abc001", 51.02, -1.0, **parked, seen_at=now[0])], now[0])  # towed to the other apron meanwhile
    assert shown(feed)["abc001"]["ignored"] == ""


# ---- how often the service is asked -----------------------------------------------


REGIMES = [
    ("parked", {}),
    ("parked", PARKED),
    ("parked", {**PARKED, "groundspeed_ms": realtraffic.PARKED_BELOW_MS - 0.1}),
    ("ground", {**PARKED, "groundspeed_ms": realtraffic.PARKED_BELOW_MS}),
    ("ground", TAXIING),
    ("ground", {**CLIMBING, "on_ground": 1}),  # the landing roll
    ("low", CLIMBING),
    ("low", at(51.0, 0.0, feet=realtraffic.LOW_BELOW_FT - 100)),
    ("low", without(CLIMBING, "agl_m")),  # the sim has not sent the height yet
    ("high", at(51.0, 0.0, feet=realtraffic.LOW_BELOW_FT + 100)),
    ("high", CRUISING),
    ("parked", {**TAXIING, "paused": 1}),
    ("parked", {**CLIMBING, "paused": True}),
    ("parked", {**CRUISING, "paused": 1}),
    ("high", {**CRUISING, "paused": 0}),
]


@pytest.mark.parametrize(("regime", "raw"), REGIMES)
def test_how_often_the_picture_is_wanted_for_an_aircraft_in_this_state(regime, raw):
    assert regime_of(raw) == regime


PAUSED = {**PARKED, "paused": 1}


@pytest.mark.parametrize(("regime", "raw"), [("parked", PAUSED), ("ground", TAXIING), ("low", CLIMBING), ("high", CRUISING)])
def test_the_service_is_asked_at_the_rate_of_the_regime(regime, raw):
    feed, now, service = a_feed()
    every = realtraffic.POLL[regime]
    assert looked(feed, now, raw, 2 * every + 5) == [0.0, every, 2 * every]
    assert len(service.asked) == 3 and feed.requests == 3
    assert service.asked[0] == (51.0, 0.0, realtraffic.RADIUS_NM, None)  # handed where the aircraft is; `ask` rounds it
    assert feed.interval_s() == every


def test_standing_still_is_parked_only_after_a_while_as_it_may_be_a_holding_point():
    feed, now, _ = a_feed()
    ground, parked, after = realtraffic.POLL["ground"], realtraffic.POLL["parked"], realtraffic.PARKED_AFTER_S
    times = looked(feed, now, PARKED, after + 3 * parked)
    early = [at for at in times if at <= after]
    assert early == [index * ground for index in range(len(early))] and len(early) >= after // ground  # as when taxiing
    late = [at for at in times if at > after + ground]
    assert late and all(later - earlier == parked for earlier, later in zip(late, late[1:], strict=False))  # then slowly
    # Moving off and stopping again starts the count again.
    looked(feed, now, TAXIING, now[0] + 2)
    again = looked(feed, now, PARKED, now[0] + 4 * ground)
    assert len(again) >= 3 and {later - earlier for earlier, later in zip(again, again[1:], strict=False)} == {ground}


def test_the_rates_are_what_the_notes_say_and_fit_a_days_allowance():
    assert realtraffic.POLL == {"parked": 45.0, "ground": 20.0, "low": 15.0, "high": 60.0}
    assert realtraffic.DAILY_REQUESTS < 500  # the service's own limit, with some to spare
    # Three hours gate to gate: half an hour at the gates, twenty minutes of taxi, twenty of climb and twenty of
    # descent below the height where the picture matters, the rest in the cruise.
    minutes = {"parked": 30, "ground": 20, "low": 40, "high": 90}
    assert sum(minutes.values()) == 180
    assert sum(minutes[regime] * 60 / realtraffic.POLL[regime] for regime in minutes) <= realtraffic.DAILY_REQUESTS


def test_nothing_is_asked_before_the_aircrafts_position_is_known():
    feed, now, service = a_feed()
    assert feed.poll() is False
    feed.observe({"on_ground": 1, "tail_number": "G-ABCD"})  # the sim has connected and not yet said where it is
    now[0] = 100.0
    assert feed.poll() is False and service.asked == []
    assert feed.status()["age_s"] is None and feed.status()["count"] == 0
    feed.observe(PARKED)
    assert service.asked == []  # reading the sim never asks: only the feed's own look does
    assert feed.poll() is True and len(service.asked) == 1
    assert feed.poll() is False  # and not again straight away


def test_a_snapshot_without_a_position_is_handed_back_as_it_came():
    feed, _, _ = a_feed()
    nowhere = {"on_ground": 1}
    assert feed.observe(nowhere) is nowhere and "real_traffic" not in nowhere
    somewhere = dict(PARKED)
    seen = feed.observe(somewhere)
    assert seen is not somewhere and seen["real_traffic"] == [] and "real_traffic" not in somewhere
    assert without(seen, "real_traffic") == somewhere


def test_the_same_snapshot_read_again_at_once_gets_the_same_answer():
    feed, now, _ = a_feed()
    feed.update([plane(lat=51.2, speed=360.0, track=90.0)], 0.0)
    first = feed.observe(PARKED)["real_traffic"]
    now[0] = realtraffic.SAME_LOOK_S - 0.05  # the sim is read many times a second
    assert feed.observe(dict(PARKED))["real_traffic"] is first
    # A snapshot that differs in what the answer depends on is worked out anew: where the user is, the sim's own
    # aircraft, the name the user goes by.
    assert feed.observe({**PARKED, "lat": 51.001})["real_traffic"] is not first
    with_sim = feed.observe(with_traffic(PARKED, (first[0]["lat"], first[0]["lon"], 3000, 90, False)))["real_traffic"]
    assert with_sim[0]["ignored"] == "already in the sim"
    assert feed.observe({**PARKED, "tail_number": "N123AB"})["real_traffic"][0]["ignored"] == "your callsign"
    again = feed.observe(PARKED)["real_traffic"]
    assert again[0]["ignored"] == "" and again[0]["distance_nm"] == first[0]["distance_nm"]
    now[0] += realtraffic.SAME_LOOK_S  # a moment later the aircraft has moved on
    later = feed.observe(PARKED)["real_traffic"]
    assert later is not again and later[0]["lon"] > again[0]["lon"]
    feed.update([plane(lat=51.3, seen_at=now[0])], now[0])  # a new answer of the service is shown at once
    assert feed.observe(PARKED)["real_traffic"][0]["lat"] == 51.3


def test_nothing_is_asked_while_nobody_reads_the_sim():
    feed, now, service = a_feed()
    feed.observe(TAXIING)
    assert feed.poll() is True
    now[0] = realtraffic.POLL["ground"]
    feed.observe(TAXIING)
    now[0] += realtraffic.UNSEEN_S  # read half a minute ago: still there
    assert feed.poll() is True
    now[0] += realtraffic.UNSEEN_S + realtraffic.POLL["ground"]  # the sim was closed, or the connection lost
    assert feed.poll() is False
    now[0] += 3600.0
    assert feed.poll() is False and len(service.asked) == 2  # however long it goes on
    feed.observe(TAXIING)  # it is back
    assert feed.poll() is True and len(service.asked) == 3


def test_leaving_the_cruise_or_starting_to_taxi_brings_the_next_look_forward():
    parked, ground, low, high = (realtraffic.POLL[regime] for regime in ("parked", "ground", "low", "high"))
    assert low < ground < parked and low < high
    feed, now, _ = a_feed()
    assert looked(feed, now, CRUISING, 9) == [0.0]  # the next is due a minute on
    assert looked(feed, now, CLIMBING, 10.0 + 2 * low + 5) == [10.0 + low, 10.0 + 2 * low]  # descending: sooner

    feed, now, _ = a_feed()
    assert looked(feed, now, PAUSED, 4) == [0.0]  # the next is due in three quarters of a minute
    assert looked(feed, now, TAXIING, 5.0 + 2 * ground + 5) == [5.0 + ground, 5.0 + 2 * ground]  # under way: sooner

    # The other way, the look that was due is still made, and the slower rate starts after it.
    feed, now, _ = a_feed()
    assert looked(feed, now, CLIMBING, 4) == [0.0]
    assert looked(feed, now, CRUISING, low + high + 5) == [low, low + high]


def test_after_a_failure_the_service_is_asked_again_later_and_what_was_known_coasts_on():
    feed, now, service = a_feed()
    service.answer = Answer([plane(lat=51.2, speed=0.0, seen_at=0.0)])
    assert looked(feed, now, TAXIING, 0) == [0.0]
    assert feed.status()["error"] == "" and feed.status()["age_s"] == 1 and feed.status()["count"] == 1

    every, retry = realtraffic.POLL["ground"], realtraffic.RETRY_S
    service.answer = Answer(None, error="ConnectTimeout")
    assert looked(feed, now, TAXIING, every + retry + 15) == [every, every + retry]
    status = feed.status()
    assert status["error"] == "ConnectTimeout" and status["age_s"] == every + retry + 16  # since the last that was one
    assert every + retry + 16 > feed.coast_s() and "abc001" not in shown(feed)  # it has coasted as long as it may

    service.answer = Answer([plane(lat=51.2, speed=0.0, seen_at=now[0])])
    assert looked(feed, now, TAXIING, every + 2 * retry) == [every + 2 * retry]
    assert feed.status()["error"] == "" and feed.status()["age_s"] == 1 and "abc001" in shown(feed)

    service.answer = Answer(None)  # a failure that does not say what it was
    start = now[0] - 1
    assert looked(feed, now, TAXIING, start + every) == [start + every] and feed.status()["error"] == "no answer"


def test_the_service_is_left_alone_for_as_long_as_it_asks_to_be():
    feed, now, service = a_feed()
    service.answer = Answer(None, 0, 120.0, "the service's daily limit is reached")
    assert looked(feed, now, TAXIING, 250) == [0.0, 120.0, 240.0]
    assert feed.status()["error"] == "the service's daily limit is reached"


def test_with_an_allowance_too_the_service_is_asked_again_when_it_said_it_could_be():
    feed, now, service = a_feed(budget=Budget(None, clock=lambda: 5.0))
    service.answer = Answer(None, 0, 120.0, "the service's daily limit is reached")  # a 429 with 'retry-after: 120'
    assert looked(feed, now, TAXIING, 250) == [0.0, 120.0, 240.0]


class Flaky:
    """A service that breaks in a way nobody foresaw, then answers."""

    def __init__(self):
        self.asked = 0

    def __call__(self, *args):
        self.asked += 1
        if self.asked == 1:
            raise RuntimeError("nobody foresaw this")
        return Answer([plane(lat=51.2)])


class Twice:
    """Stands in for the feed's stop signal: lets its loop go round this many times."""

    def __init__(self, rounds: int):
        self.rounds = rounds

    def wait(self, seconds: float) -> bool:
        self.rounds -= 1
        return self.rounds < 0


def test_a_feed_that_breaks_does_not_take_the_app_down_and_tries_again_later():
    now = [0.0]
    feed = RealTraffic(fetch=Flaky(), clock=lambda: now[0])
    feed.observe(TAXIING)
    feed._stop = Twice(2)
    feed._run()  # the feed's own thread, run here: two looks, a second apart
    assert feed.status()["error"] == "RuntimeError" and feed.status()["count"] == 0
    now[0] = realtraffic.RETRY_S - 1
    feed.observe(TAXIING)
    assert feed.poll() is False
    now[0] = realtraffic.RETRY_S
    feed.observe(TAXIING)
    assert feed.poll() is True and feed.status()["error"] == "" and feed.status()["count"] == 1


def test_the_feeds_thread_stops_when_told_to():
    feed, _, service = a_feed()
    feed.start()
    thread = feed._thread
    assert thread.is_alive() and thread.daemon and thread.name == "real-traffic"
    feed.stop()
    thread.join(timeout=5.0)
    assert not thread.is_alive() and service.asked == []


def test_what_the_map_is_told_about_the_feed():
    feed, now, service = a_feed(radius_nm=25)
    service.answer = Answer([plane(lat=51.2), plane("abc002", lat=51.3)])
    looked(feed, now, TAXIING, 3)
    assert feed.status() == {
        "source": "adsb.lol", "attribution": "adsb.lol contributors, ODbL 1.0", "recorded": False, "count": 2, "age_s": 4,
        "error": "", "radius_nm": 25, "requests_left": None,
    }  # fmt: skip
    assert service.asked[0][2] == 25.0
    assert a_feed(radius_nm=1)[0].radius_nm == 5.0 and a_feed(radius_nm=9999)[0].radius_nm == realtraffic.MAX_RADIUS_NM


# ---- the daily allowance ----------------------------------------------------------


def test_the_daily_allowance_stops_the_asking_until_the_next_day(tmp_path):
    wall = [1_000_000.0]
    budget = Budget(tmp_path / "logs" / "budget.json", limit=3, clock=lambda: wall[0])
    feed, now, service = a_feed(budget=budget)
    assert feed.status()["requests_left"] == 3
    every = realtraffic.POLL["ground"]
    assert looked(feed, now, TAXIING, 300) == [0.0, every, 2 * every]
    assert len(service.asked) == 3 and feed.requests == 3
    status = feed.status()
    assert status["error"] == "today's requests are used up" and status["requests_left"] == 0
    wall[0] += 86400.0  # the next day
    start = now[0]
    asked = looked(feed, now, TAXIING, start + 700)
    assert len(asked) == 3 and asked[0] <= start + 600  # looked at again within ten minutes, and three more made
    assert feed.status()["requests_left"] == 0


def test_the_count_of_requests_survives_a_restart_and_starts_again_after_a_day(tmp_path):
    wall = [1_000_000.0]
    path = tmp_path / "not" / "there" / "yet" / "budget.json"
    first = Budget(path, limit=5, clock=lambda: wall[0])
    assert (first.used, first.left, first.spent()) == (0, 5, False) and not path.exists()
    for _ in range(3):
        first.count()
    assert (first.used, first.left, first.spent()) == (3, 2, False)
    assert json.loads(path.read_text(encoding="utf-8")) == {"day_start": 1_000_000.0, "used": 3}

    wall[0] += 3600.0  # the app closed, and opened an hour later
    again = Budget(path, limit=5, clock=lambda: wall[0])
    assert (again.used, again.day_start) == (3, 1_000_000.0)
    again.count()
    again.count()
    assert again.spent() and again.left == 0
    again.count()
    assert again.left == 0  # never below nought

    wall[0] = 1_000_000.0 + 86399.0
    assert Budget(path, limit=5, clock=lambda: wall[0]).spent()  # the same day still
    wall[0] = 1_000_000.0 + 86400.0
    assert not again.spent() and (again.used, again.day_start) == (0, wall[0])  # a day on, while the app runs
    fresh = Budget(path, limit=5, clock=lambda: wall[0])  # and when it is opened a day on
    assert (fresh.used, fresh.left, fresh.day_start) == (0, 5, wall[0])


def test_what_the_service_says_is_left_takes_the_place_of_the_count(tmp_path):
    budget = Budget(tmp_path / "budget.json", limit=480, clock=lambda: 5.0)
    budget.count()
    budget.count(remaining=450)  # the service has seen fifty requests from this address today, whoever made them
    assert (budget.used, budget.left) == (50, 430)
    budget.count(remaining=0)
    assert budget.spent() and budget.left == 0
    assert Budget(tmp_path / "budget.json", limit=480, clock=lambda: 6.0).used == 500

    feed, now, service = a_feed(budget=Budget(None, limit=480, clock=lambda: 5.0))  # no file: counted in memory
    service.answer = Answer([], remaining=30)
    looked(feed, now, TAXIING, 0)
    assert feed.status()["requests_left"] == 10
    service.answer = Answer([], remaining=19)
    # Nineteen left of the service's five hundred: the next look is the last.
    assert looked(feed, now, TAXIING, 100) == [realtraffic.POLL["ground"]]


@pytest.mark.parametrize("saved", ["", "not json", "[1, 2]", "null", '{"day_start": "today", "used": 2}',
                                   '{"day_start": 5.0, "used": 2.5}', '{"used": 2}', '{"day_start": 9000000.0, "used": 2}',
                                   '{"day_start": -90000.0, "used": 2}'])  # fmt: skip
def test_a_count_that_cannot_be_read_or_is_not_todays_starts_again(tmp_path, saved):
    path = tmp_path / "budget.json"
    path.write_text(saved, encoding="utf-8")
    budget = Budget(path, limit=5, clock=lambda: 1000.0)
    assert (budget.used, budget.day_start) == (0, 1000.0)
    budget.count()
    assert Budget(path, limit=5, clock=lambda: 1001.0).used == 1  # and is kept from here on


def test_a_folder_that_cannot_be_written_stops_nothing(tmp_path):
    blocked = tmp_path / "a file"
    blocked.write_text("in the way", encoding="utf-8")
    budget = Budget(blocked / "budget.json", limit=2, clock=lambda: 0.0)
    budget.count()
    budget.count()
    assert budget.spent()


# ---- a feed played back from a file -----------------------------------------------


def test_a_recording_gives_its_answers_by_the_time_since_it_began():
    now = [1000.0]
    recording = Recording(FIXTURES / "final_27.jsonl", clock=lambda: now[0])
    assert len(recording.frames) == 9 and recording.interval_s == 15.0 and recording.length_s == 135.0
    assert recording.centre == (51.0, -1.0) and recording.header["radius_nm"] == 45
    first, second, last = recording.frames[0][1], recording.frames[1][1], recording.frames[-1][1]
    assert recording.frame_at(0.0) == (0, first) and recording.frame_at(-5.0) == (0, first)
    assert recording.frame_at(14.9) == (0, first) and recording.frame_at(15.0) == (0, second)
    assert recording.frame_at(134.9) == (0, last)
    assert recording.frame_at(135.0) == (1, first) and recording.frame_at(2 * 135.0 + 16.0) == (2, second)  # in a loop

    # Playback begins the first time the feed asks, whatever the clock says then.
    airliner = recording.fetch(51.0, -1.0, 40).aircraft[0]
    assert (airliner.hex, airliner.lon, airliner.on_ground, airliner.seen_at) == ("abc001", -0.91829, False, 999.5)
    now[0] += 60.0
    landed = recording.fetch(51.0, -1.0, 40).aircraft[0]
    assert (landed.hex, landed.lon, landed.on_ground, landed.track, landed.seen_at) == ("abc001", -0.984, True, 270.0, 1059.5)
    assert recording.lap == 0
    now[0] = 1000.0 + 135.0 + 15.0
    assert recording.fetch(51.0, -1.0, 40).aircraft[0].lon == -0.93365 and recording.lap == 1


def recorded(tmp_path, frames, name="saved.jsonl") -> Path:
    realtraffic.write_recording(tmp_path / name, 51.0, -1.0, 40, frames)
    return tmp_path / name


def test_the_feed_forgets_everything_when_the_recording_starts_again(tmp_path):
    # An aircraft taxiing 230 metres every fifteen seconds, and another that is only in the last answer. When the
    # file starts again the first is back where it began, 920 metres away: a jump, were it remembered.
    def taxiing(step: int) -> dict:
        lat, lon = move(51.003, -1.0, 90.0, step * 230 / 1852)
        return on_the_ground("abc001", lat=lat, lon=lon, gs=30.0, true_heading=90.0, seen_pos=0.5)

    frames = [(15.0 * step, [taxiing(step)]) for step in range(5)]
    frames[-1][1].append(record("abc002", lat=51.1, lon=-1.0, gs=0.0, seen_pos=0.5))
    now = [0.0]
    feed = RealTraffic(recording=Recording(recorded(tmp_path, frames), clock=lambda: now[0]), clock=lambda: now[0])
    own = at(51.0, -1.0, on_ground=True)
    assert feed.interval_s() == 15.0 and feed.recording.length_s == 75.0
    for now[0] in (0.0, 15.0, 30.0, 45.0, 60.0):
        feed.observe(own)
        assert feed.poll() is True
        assert shown(feed)["abc001"]["ignored"] == ""
    assert sorted(shown(feed)) == ["abc001", "abc002"]
    now[0] = 75.0
    feed.observe(own)
    assert feed.poll() is True and feed.recording.lap == 1
    again = shown(feed)
    assert sorted(again) == ["abc001"]  # the other has not been seen yet, this time round
    assert again["abc001"]["ignored"] == "" and again["abc001"]["lon"] == pytest.approx(-1.0, abs=0.0002)


def test_a_recording_is_asked_at_its_own_rate_and_needs_no_allowance(tmp_path):
    now = [0.0]
    budget = Budget(tmp_path / "budget.json", limit=1, clock=lambda: 0.0)
    feed = RealTraffic(fetch=None, recording=Recording(FIXTURES / "final_27.jsonl", clock=lambda: now[0]),
                       clock=lambda: now[0], budget=budget)  # fmt: skip
    assert feed.budget is None
    assert looked(feed, now, CRUISING, 50) == [0.0, 15.0, 30.0, 45.0]  # the file's rate, whatever the aircraft is doing
    status = feed.status()
    assert (status["source"], status["recorded"], status["requests_left"], status["error"]) == ("recording", True, None, "")
    assert not (tmp_path / "budget.json").exists()


@pytest.mark.parametrize("text", [
    "",
    "\n\n",
    '{"proatc_traffic": 1, "lat": 51.0, "lon": -1.0}\n',
    '{"proatc_traffic": 1}\n{"t": "soon", "ac": []}\n{"t": 5.0, "ac": "none"}\n{"t": 5.0}\n{"note": "nothing"}\n',
])  # fmt: skip
def test_a_file_with_no_recorded_traffic_is_refused(tmp_path, text):
    path = tmp_path / "empty.jsonl"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="empty.jsonl holds no recorded traffic"):
        Recording(path)


def test_a_recording_is_read_whatever_order_and_spacing_its_lines_have(tmp_path):
    path = tmp_path / "untidy.jsonl"
    late, early = [record("abc002")], [record("abc001")]
    path.write_text(
        "\n".join(["", json.dumps({"t": 40, "ac": late}), "   ", json.dumps({"t": 10.0, "ac": early}),
                   json.dumps({"proatc_traffic": 1, "lat": "north"}), ""]),
        encoding="utf-8",
    )  # fmt: skip
    recording = Recording(path)
    assert recording.frames == [(10.0, early), (40.0, late)] and recording.interval_s == 30.0 and recording.length_s == 60.0
    assert recording.centre is None  # the header does not say where: the caller must
    assert recording.frame_at(29.0) == (0, early) and recording.frame_at(30.0) == (0, late)

    alone = tmp_path / "one.jsonl"
    alone.write_text(json.dumps({"t": 0, "ac": early}) + "\n", encoding="utf-8")  # one answer and no header
    single = Recording(alone)
    assert single.header == {} and single.interval_s == realtraffic.POLL_LOW_S == single.length_s
    assert single.frame_at(1000.0)[1] == early


def test_a_saved_feed_reads_back_as_the_answers_it_was_made_from(tmp_path):
    first, second = answer("overhead.json")["ac"], answer("fifteen_seconds_later.json")["ac"]
    path = tmp_path / "saved.jsonl"
    realtraffic.write_recording(path, 51.4775, -0.4614, 40, [(0.0, first), (14.96, [*second, "not an aircraft"])],
                                "2000-01-01T12:00Z")  # fmt: skip
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n") and len(text.splitlines()) == 3
    for precise in ("51.4775", "0.4614"):
        assert precise not in text  # the file says where to a tenth of a degree, as the service was told

    recording = Recording(path)
    assert recording.header == {
        "proatc_traffic": Recording.VERSION, "service": "adsb.lol", "license": "adsb.lol contributors, ODbL 1.0",
        "lat": 51.5, "lon": -0.5, "radius_nm": 45, "recorded": "2000-01-01T12:00Z",
    }  # fmt: skip
    assert recording.centre == (51.5, -0.5) and [when for when, _ in recording.frames] == [0.0, 15.0]
    assert [len(aircraft) for _, aircraft in recording.frames] == [len(first), len(second)]
    # Only what is read of an aircraft is kept: no squawk, no signal strength, no message counts.
    kept = {key for _, aircraft in recording.frames for one in aircraft for key in one}
    assert kept == {"hex", "type", "flight", "r", "t", "category", "alt_baro", "alt_geom", "gs", "track", "true_heading",
                    "baro_rate", "geom_rate", "lat", "lon", "seen_pos"}  # fmt: skip
    # And what is read of it is all there.
    assert realtraffic.parse({"ac": recording.frames[0][1]}, 50.0) == realtraffic.parse({"ac": first}, 50.0)
    assert realtraffic.parse({"ac": recording.frames[1][1]}, 50.0) == realtraffic.parse({"ac": second}, 50.0)

    # A file written from the fixture is the fixture.
    source = Recording(FIXTURES / "final_27.jsonl")
    realtraffic.write_recording(tmp_path / "again.jsonl", 51.0, -1.0, 40, source.frames, source.header["recorded"])
    again = Recording(tmp_path / "again.jsonl")
    assert again.frames == source.frames and again.header == source.header


# ---- what a controller must not act on --------------------------------------------


def reasons(entries: list[dict], raw: dict, own_callsigns=()) -> list[str]:
    return [one["ignored"] for one in realtraffic.screen(entries, raw, own_callsigns)]


def test_the_users_own_flight_as_it_is_flown_for_real_is_left_out():
    theirs = [
        entry("abc001", 51.2, 0.0, callsign="GABCD", registration=""),  # the sim's tail number is G-ABCD
        entry("abc002", 51.2, 0.1, callsign="TST9", registration="G-ABCD"),  # by its registration, under a flight number
        entry("abc003", 51.2, 0.2, callsign="tst 123", registration="N1"),  # the flight number of the plan
        entry("abc004", 51.2, 0.3, callsign="TST124", registration="G-ABCE"),  # someone else
        entry("abc005", 51.2, 0.4, callsign="", registration=""),  # nobody knows who
    ]
    assert reasons(theirs, PARKED, ("TST-123", "")) == ["your callsign", "your callsign", "your callsign", "", ""]
    assert reasons(theirs, PARKED) == ["your callsign", "your callsign", "", "", ""]
    assert reasons(theirs, {**PARKED, "tail_number": ""}) == ["", "", "", "", ""]  # no name to go by: nobody is left out
    assert reasons(theirs, without(PARKED, "tail_number"), ("tst123",)) == ["", "", "your callsign", "", ""]
    assert realtraffic.plain("G-ABCD") == realtraffic.plain("gabcd") == realtraffic.plain(" G ABCD ") == "GABCD"
    assert realtraffic.plain(None) == realtraffic.plain("") == ""


def test_the_feed_asks_for_the_flight_number_each_time_it_is_read():
    callsigns = ["TST123"]
    feed, _, _ = a_feed(own_callsigns=lambda: callsigns)
    feed.update([plane(lat=51.2)], 0.0)
    assert feed.observe(PARKED)["real_traffic"][0]["ignored"] == "your callsign"
    callsigns[:] = ["TST999"]  # another plan
    assert feed.observe(PARKED)["real_traffic"][0]["ignored"] == ""
    assert a_feed()[0].observe(PARKED)["real_traffic"] == []


def test_a_target_where_the_user_is_is_left_out():
    def metres_north(metres: float, **more) -> dict:
        return entry("abc001", *move(51.0, 0.0, 0.0, metres / 1852), on_ground=True, heading=90.0, speed=0, **more)

    near, far = realtraffic.OWN_SPOT_M - 10, realtraffic.OWN_SPOT_M + 10
    assert reasons([metres_north(near), metres_north(far)], PARKED) == ["at your position", ""]  # on the user's stand
    assert reasons([metres_north(near)], CLIMBING) == [""]  # the user is overhead, not on it

    def abeam(miles: float, feet: float) -> dict:
        return entry("abc001", *move(51.0, 0.0, 0.0, miles), feet=feet, heading=90.0, speed=250)

    close, level = realtraffic.OWN_AIR_NM - 0.03, 5000 + realtraffic.OWN_AIR_FT - 50
    assert reasons([abeam(close, level)], CLIMBING) == ["at your position"]  # the same flight, as flown for real
    assert reasons([abeam(close, 5000 + realtraffic.OWN_AIR_FT + 50)], CLIMBING) == [""]
    assert reasons([abeam(realtraffic.OWN_AIR_NM + 0.03, 5000)], CLIMBING) == [""]
    assert reasons([abeam(0.01, 100.0)], PARKED) == [""]  # low overhead a parked aircraft: not on its stand


def test_a_ground_target_moving_nobody_knows_which_way_is_left_out():
    moving = entry("abc001", 51.01, 0.0, on_ground=True, heading=None, speed=realtraffic.EXTRAPOLATE_GROUND_KT)
    standing = entry("abc002", 51.02, 0.0, on_ground=True, heading=None, speed=0)
    assert reasons([moving, standing], PARKED) == ["no heading", ""]


def test_a_reason_the_feed_gave_is_kept_and_the_entries_are_not_changed():
    jumped = entry("abc001", 51.2, 0.0, callsign="GABCD", ignored="position jumps")
    before = dict(jumped)
    (screened,) = realtraffic.screen([jumped], PARKED)
    assert screened["ignored"] == "position jumps" and jumped == before and screened is not jumped


def test_the_distance_is_added_and_what_is_far_away_is_not_handed_on():
    def north(miles: float, ident: str) -> dict:
        return without(entry(ident, *move(51.0, 0.0, 0.0, miles)), "distance_nm")

    kept = realtraffic.screen([north(4.24, "abc001"), north(59.0, "abc002"), north(61.0, "abc003")], PARKED)
    assert [(one["id"], one["distance_nm"]) for one in kept] == [("abc001", 4.2), ("abc002", 59.0)]
    assert realtraffic.REPORT_NM == 60
    # With no position of the user's (a snapshot from a log that lacks it), nothing is measured and nothing dropped.
    nowhere = realtraffic.screen([north(61.0, "abc003")], {"tail_number": "G-ABCD"})
    assert [(one["id"], one["distance_nm"], one["ignored"]) for one in nowhere] == [("abc003", None, "")]


# ---- an aircraft the sim already shows --------------------------------------------

REAL = entry("abc001", 51.2, 0.3, feet=6000.0, heading=90.0, speed=180)  # eight miles of reach: 150 seconds at 180 knots
OWN = at(51.0, 0.0, feet=5000, heading=0)


def sim_at(lat, lon, feet=6000.0, heading=90.0, on_ground=False, raw=OWN) -> dict:
    return with_traffic(raw, (lat, lon, feet, heading, on_ground))


def test_a_real_aircraft_the_sim_shows_at_the_same_place_is_already_in_the_sim():
    assert reasons([REAL], OWN) == [""]  # the sim shows no other aircraft
    assert reasons([REAL], sim_at(51.2, 0.3)) == ["already in the sim"]
    assert reasons([REAL], sim_at(51.2, 0.3, feet=6000 + realtraffic.DUPLICATE_FT - 100)) == ["already in the sim"]
    assert reasons([REAL], sim_at(51.2, 0.3, feet=6000 + realtraffic.DUPLICATE_FT + 100)) == [""]
    assert reasons([REAL], sim_at(51.2, 0.3, heading=90.0 + realtraffic.DUPLICATE_DEG + 5)) == [""]  # going another way
    assert reasons([REAL], sim_at(51.2, 0.3, heading=270.0)) == [""]


def test_a_real_aircraft_the_sim_shows_behind_it_on_its_track_is_already_in_the_sim():
    # A plugin that draws real aircraft in the sim draws them a minute or two late.
    reach = 180 * realtraffic.DUPLICATE_LAG_S / 3600 + realtraffic.DUPLICATE_AHEAD_NM
    for miles_behind in (0.3, 3.0, 6.0, reach - 0.2):
        assert reasons([REAL], sim_at(*move(51.2, 0.3, 270.0, miles_behind))) == ["already in the sim"], miles_behind
    assert reasons([REAL], sim_at(*move(51.2, 0.3, 270.0, reach + 0.5))) == [""]  # further back than any delay explains
    assert reasons([REAL], sim_at(*move(51.2, 0.3, 90.0, realtraffic.DUPLICATE_AHEAD_NM - 0.1))) == ["already in the sim"]
    assert reasons([REAL], sim_at(*move(51.2, 0.3, 90.0, 2.0))) == [""]  # ahead of it: another aircraft
    behind = move(51.2, 0.3, 270.0, 3.0)
    assert reasons([REAL], sim_at(*move(*behind, 0.0, realtraffic.DUPLICATE_CROSS_NM - 0.1))) == ["already in the sim"]
    assert reasons([REAL], sim_at(*move(*behind, 0.0, 1.0))) == [""]  # a mile to the side: another aircraft
    assert reasons([REAL], sim_at(*behind, feet=1500.0)) == [""]
    assert reasons([REAL], sim_at(*behind, heading=180.0)) == [""]
    # Slower, its reach is shorter: three miles behind a taxiing speed is not it.
    slow = {**REAL, "speed_kt": 30}
    assert reasons([slow], sim_at(*move(51.2, 0.3, 270.0, 3.0))) == [""]


def test_a_real_aircraft_on_the_ground_is_already_in_the_sim_only_where_the_sims_one_stands():
    own = at(51.0, 0.0, on_ground=True)
    stand = (51.01, 0.0)
    parked = entry("abc001", *stand, on_ground=True, heading=180.0, speed=0)
    near, far = 2 * realtraffic.OWN_SPOT_M - 20, 2 * realtraffic.OWN_SPOT_M + 20
    assert reasons([parked], sim_at(*move(*stand, 90.0, near / 1852), 100.0, 0.0, True, raw=own)) == ["already in the sim"]
    assert reasons([parked], sim_at(*move(*stand, 90.0, far / 1852), 100.0, 0.0, True, raw=own)) == [""]
    taxiing = entry("abc001", *stand, on_ground=True, heading=90.0, speed=20)
    assert reasons([taxiing], sim_at(*move(*stand, 270.0, 0.5), 100.0, 90.0, True, raw=own)) == [""]  # no lag on the ground


# ---- the real aircraft among the sim's --------------------------------------------


def test_the_sims_aircraft_come_first_then_the_real_ones():
    raw = with_traffic(at(51.0, 0.0, feet=5000, heading=90), (51.0, 0.1, 6000, 270, False))
    raw["real_traffic"] = [
        entry("abc001", 51.1, 0.0, feet=4000.0, heading=180.0, speed=150, vertical_fpm=-500, callsign="TST123"),
        entry("abc002", 51.003, 0.0, on_ground=True, heading=None, speed=0, kind="", callsign="", registration=""),
        entry("abc003", 51.1, 0.1, ignored="your callsign"),
        entry("abc004", 51.1, 0.2, ignored="already in the sim"),
    ]
    found = traffic.targets(raw)
    assert [(one.index, one.real, one.ident) for one in found] == [
        (1, False, "sim1"),
        (traffic.REAL_INDEX + 0xABC001, True, "abc001"),
        (traffic.REAL_INDEX + 0xABC002, True, "abc002"),
    ]
    airborne, standing = found[1], found[2]
    assert (airborne.lat, airborne.lon, airborne.altitude_ft, airborne.heading_true) == (51.1, 0.0, 4000.0, 180.0)
    assert (airborne.vertical_fpm, airborne.on_ground, airborne.kind, airborne.callsign) == (-500.0, False, "B738", "TST123")
    assert (airborne.speed_kt, airborne.heading_known) == (150.0, True)
    assert (standing.altitude_ft, standing.on_ground, standing.heading_known, standing.heading_true) == (0.0, True, False, 0.0)
    assert (standing.kind, standing.callsign, standing.speed_kt) == ("", "", 0.0)

    assert traffic.targets(raw, real=False) == traffic.sim_targets(raw) == found[:1]
    assert traffic.targets(raw, real=True) == traffic.real_targets(raw) == found[1:]
    assert traffic.targets(without(raw, "real_traffic")) == found[:1]  # the feed is off: the sim's, as before
    assert traffic.targets({**at(51.0, 0.0), "real_traffic": raw["real_traffic"]}) == found[1:]


def test_an_aircraft_in_both_the_sim_and_the_feed_is_counted_once():
    feed, now, _ = a_feed()
    feed.update([plane("abc001", 51.2, 0.3, feet=6000.0, track=90.0, speed=180.0)], 0.0)
    now[0] = 10.0  # the feed has it half a mile on by now
    here = shown(feed)["abc001"]

    same_place = feed.observe(sim_at(here["lat"], here["lon"]))
    assert [one["ignored"] for one in same_place["real_traffic"]] == ["already in the sim"]
    assert [one.ident for one in traffic.targets(same_place)] == ["sim1"]  # the sim's one is the one that counts

    lagging = feed.observe(sim_at(*move(here["lat"], here["lon"], 270.0, 4.0)))  # as a plugin 80 seconds late shows it
    assert [one["ignored"] for one in lagging["real_traffic"]] == ["already in the sim"]
    assert [one.ident for one in traffic.targets(lagging)] == ["sim1"]

    elsewhere = feed.observe(sim_at(51.4, -0.2, feet=9000.0, heading=200.0))
    assert [one["ignored"] for one in elsewhere["real_traffic"]] == [""]
    assert [one.ident for one in traffic.targets(elsewhere)] == ["sim1", "abc001"]

    assert [one.ident for one in traffic.targets(feed.observe(OWN))] == ["abc001"]  # the sim shows nobody


def test_an_entry_that_is_not_what_the_feed_writes_is_skipped():
    good = entry("abc00f", 51.1, 0.0)
    odd = [
        "abc001", None, 7, [], {}, {"id": "abc001"},
        {**good, "id": "not hex"}, {**good, "id": None}, {**good, "id": ""},
        {**good, "lat": "north"}, {**good, "lon": None}, without(good, "lat"), without(good, "on_ground"),
        {**good, "altitude_ft": None},  # in the air, and no altitude
        {**good, "altitude_ft": "high"}, {**good, "heading_true": "west"}, {**good, "speed_kt": "fast"},
        {**good, "vertical_fpm": [1]}, without(good, "altitude_ft"),
    ]  # fmt: skip
    raw = {**at(51.0, 0.0, feet=3000), "real_traffic": [*odd, good]}
    assert [one.ident for one in traffic.targets(raw)] == ["abc00f"]
    assert [one.ident for one in traffic.real_targets(raw)] == ["abc00f"]
    # What an entry may leave out: it is still an aircraft.
    bare = {"id": "abc010", "lat": 51.1, "lon": 0.0, "on_ground": True}
    (sparse,) = traffic.real_targets({"real_traffic": [bare]})
    assert (sparse.ident, sparse.altitude_ft, sparse.heading_known, sparse.speed_kt, sparse.kind) == (
        "abc010",
        0.0,
        False,
        0.0,
        "",
    )
    for not_a_list in ("abc001", {"abc001": good}, None, 7, good):
        assert traffic.targets({**at(51.0, 0.0), "real_traffic": not_a_list}) == []


@pytest.mark.parametrize("key", ["lat", "lon"])
def test_an_entry_with_a_position_that_is_no_number_is_skipped_too(key):
    raw = {**at(51.0, 0.0, feet=3000), "real_traffic": [{**entry("abc001", 51.01, 0.0), key: json.loads("Infinity")}]}
    assert traffic.advisory(raw, {}, 0.0) is None
    assert traffic.real_targets(raw) == []


# ---- switched on, and off ---------------------------------------------------------


def test_the_bridge_hands_every_reader_of_the_sim_the_real_aircraft_too():
    feed, _, service = a_feed()
    feed.update([plane(lat=51.2)], 0.0)
    bridge = XPBridge()
    assert bridge.overlay is None and bridge.snapshot() == {}
    bridge.overlay = feed.observe
    assert bridge.snapshot() == {}  # no sim: nothing to add to, and no position for the feed to ask about
    assert feed.poll() is False and service.asked == []
    bridge._state = dict(PARKED)  # what the sim's stream would have filled in
    assert [one["id"] for one in bridge.snapshot()["real_traffic"]] == ["abc001"]
    assert "real_traffic" not in bridge._state  # the sim's own state stays the sim's
    assert feed.poll() is True
    bridge.overlay = None
    assert bridge.snapshot() == PARKED


def test_the_feed_is_off_until_it_is_switched_on_and_gone_when_it_is_switched_off(tmp_path, monkeypatch):
    monkeypatch.setattr(RealTraffic, "start", lambda self: None)  # no thread of its own: nothing here waits for it
    assert Config().atc.real_traffic is False and Config().atc.real_traffic_file == ""
    session, engine, _, _ = session_with_journal(tmp_path, monkeypatch)
    assert session.real_traffic is None and getattr(session.bridge, "overlay", None) is None

    session.config.atc.real_traffic_file = str(FIXTURES / "final_27.jsonl")
    session.use_real_traffic(True)
    feed = session.real_traffic
    assert feed.recording is not None and feed.budget is None  # the saved feed: the service is not asked
    assert session.bridge.overlay == feed.observe
    assert tuple(feed.own_callsigns()) == ()
    engine.set_plan(FlightPlan("EGXX", "LFXX", ["ALFAX"], 36000, callsign="TST123"))
    assert tuple(feed.own_callsigns()) == ("TST123",)  # the real flight of that number is not other traffic
    session.use_real_traffic(True)
    assert session.real_traffic is feed  # on already

    session.use_real_traffic(False)
    assert session.real_traffic is None and session.bridge.overlay is None
    session.use_real_traffic(False)
    assert session.real_traffic is None


# ---- the log and the journal ------------------------------------------------------


def test_the_log_keeps_the_real_aircraft_a_controller_could_act_on():
    around = [
        entry("abc001", distance_nm=4.2),
        entry("abc002", distance_nm=float(REAL_TRAFFIC_NM)),
        entry("abc003", distance_nm=REAL_TRAFFIC_NM + 0.1),  # too far to matter to a controller
        entry("abc004", distance_nm=1.0, ignored="your callsign"),  # not acted on
        entry("abc005", distance_nm=0.0, ignored="already in the sim"),
        "not an entry",
        entry("abc006", distance_nm=None),  # no telling how far: kept
    ]
    raw = {**with_traffic(at(51.0, 0.0, feet=3000), (51.0, 0.1, 4000, 270, False)), "real_traffic": around, "not_kept": 1}
    kept = snapshot(raw)
    assert [one["id"] for one in kept["real_traffic"]] == ["abc001", "abc002", "abc006"]
    assert kept["real_traffic"][0] == around[0] and len(raw["real_traffic"]) == 7  # the snapshot itself is not changed
    assert kept["lat"] == 51.0 and kept["tcas_lat"] == raw["tcas_lat"] and "not_kept" not in kept
    assert [one.ident for one in traffic.targets(kept)] == ["sim1", "abc001", "abc002", "abc006"]  # as the engine sees it
    json.dumps(kept)  # and it can be written
    assert "real_traffic" not in snapshot(at(51.0, 0.0))  # the feed is off: nothing is added
    assert snapshot({**at(51.0, 0.0), "real_traffic": []})["real_traffic"] == []


def test_the_journals_trace_leaves_the_real_aircraft_out(tmp_path, monkeypatch):
    monkeypatch.setattr("proatc.voice_loop.TRACE_EVERY_S", 3600)
    session, _, _, state = session_with_journal(tmp_path, monkeypatch)
    session.bridge = FakeBridge({**state, "real_traffic": [entry("abc001", 51.0, -0.9, callsign="TST123")]})
    session._start_journal()
    session.trace()
    trace = lines(session.log.journal)[-1]
    assert trace["type"] == "trace" and trace["context"]["raw"]["lat"] == APRON[0]
    assert "real_traffic" not in trace["context"]["raw"]
    assert not any(key.startswith("tcas_") for key in trace["context"]["raw"])
    written = session.log.journal.read_text(encoding="utf-8")
    assert "TST123" not in written and "abc001" not in written  # nothing of the other aircraft, every twenty seconds
