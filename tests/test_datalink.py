"""The datalink: the protocol the aircraft speaks, what it may ask, and the written answers of the controllers."""

import contextlib
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from proatc import certificate, datalink
from proatc.atis import AtisBook
from proatc.centers import CenterIndex, parse_atc
from proatc.datalink import PATH, Datalink, Server, Service, read, written
from proatc.engine import READBACK_WAIT_S, Engine, Reply
from proatc.intents import Intent
from proatc.navdata import AirportDB, build_index
from proatc.procedures import parse_cifp
from proatc.radio import current_station
from proatc.replay import replay
from tests.sim import APPROACH, Rig, handoff_to_approach
from tests.test_ifr import APT, ATC, CIFP_EAST, CIFP_WEST, PLAN, at

SHIP = "WLD451"
WEST_KHZ = 127500


class Bridge:
    connected = True

    def __init__(self, raw):
        self.raw = raw

    def snapshot(self):
        return dict(self.raw)


@pytest.fixture
def link(tmp_path):
    return made_link(tmp_path)


def made_link(tmp_path):
    """A datalink over the two-airport world of test_ifr.py, with a clock the test moves and what it emits kept."""
    apt = tmp_path / "apt.dat"
    apt.write_text("\n".join(APT), encoding="utf-8")
    build_index(apt, tmp_path / "a.sqlite")
    db = AirportDB(tmp_path / "a.sqlite")
    db.centers, db.metars = CenterIndex(parse_atc(ATC)), None
    procedures = {"EGXX": parse_cifp(CIFP_WEST), "LFXX": parse_cifp(CIFP_EAST)}
    engine = Engine(db, seed=1, procedures=lambda ident: procedures.get(ident, parse_cifp([])), centers=db.centers)
    engine.set_plan(PLAN)
    said, clock = [], [0.0]
    engine.now = lambda: clock[0]
    made = Datalink(db, engine, AtisBook(), Bridge({}), said.append, lambda: clock[0])
    made.said, made.clock = said, clock
    return made


def cruising(link, feet=30000):
    link.bridge.raw = at(51.0, 0.9, feet=feet, heading=90, speed=430.0)
    link.engine.flight.has_been_airborne, link.engine.flight.origin_ident = True, "EGXX"
    station = current_station(link.db, {**link.bridge.raw, "com1_khz": WEST_KHZ})[1]
    link.engine.handle(Intent("check_in"), station, None, link.bridge.raw)
    link.engine.flight.cleared_ft, link.engine.flight.pending = feet, None
    return station


def send(link, kind, to="", packet=""):
    return link.connect({"logon": "any", "from": SHIP, "to": to, "type": kind, "packet": packet})


def logon(link):
    code = link.codes()[0]
    send(link, "cpdlc", code, "/data2/1//Y/REQUEST LOGON")
    assert f"{{{code} cpdlc {{/data2/{link.aircraft[SHIP].number}/1/NE/LOGON ACCEPTED}}}}" in send(link, "poll")
    return code


@pytest.mark.parametrize(
    "said, shown",
    [
        ("climb flight level three five zero", "CLIMB TO FL350"),
        ("climb and maintain one two thousand", "CLIMB TO 12000"),
        ("descend and maintain flight level two four zero", "DESCEND TO FL240"),
        ("descend altitude four thousand five hundred feet", "DESCEND TO 4500 FT"),
        ("contact Eastland Control, one three two decimal one", "CONTACT EASTLAND CONTROL 132.100"),
        ("runway two seven left, squawk four five six one", "RUNWAY 27L SQUAWK 4561"),
        ("information Kilo is current", "INFORMATION K IS CURRENT"),
        ("cleared to Eastfield via the West two Alfa departure", "CLEARED TO EASTFIELD VIA THE WEST 2A DEPARTURE"),
        ("cleared to Lima Foxtrot X-ray X-ray as filed", "CLEARED TO LFXX AS FILED"),
        ("contact Eastfield Approach one two four decimal three", "CONTACT EASTFIELD APPROACH 124.300"),
        ("Q N H one zero one three", "QNH 1013"),
        ("", ""),
    ],
)
def test_the_controllers_words_are_written_as_a_message(said, shown):
    assert written(said) == shown


@pytest.mark.parametrize(
    "text, feet, intent, altitude, fix",
    [
        ("REQUEST CLIMB TO FL360", 30000, "request_climb", 36000, None),
        ("REQUEST FL360", 30000, "request_climb", 36000, None),
        ("REQUEST FL240", 30000, "request_descent", 24000, None),
        ("REQUEST DESCENT TO @FL240@", 30000, "request_descent", 24000, None),
        ("REQUEST HIGHER DUE TO PERFORMANCE", 30000, "request_climb", None, None),
        ("REQUEST DIRECT TO WESTA", 30000, "request_direct", None, "WESTA"),
        ("REQUEST WEATHER DEVIATION UP TO 20NM LEFT OF ROUTE", 30000, "request_deviation", None, None),
        ("REQUEST PREDEP CLEARANCE WLD451 B738 TO LFXX AT EGXX STAND 12 ATIS K", 0, "request_clearance", None, None),
        ("REQUEST KMIA-KTPA", 0, "request_clearance", None, None),  # the ToLiss's, from ATC OTHER REQ, CLEARANCE
    ],
)
def test_what_an_aircraft_may_ask(text, feet, intent, altitude, fix):
    found = read(text, feet)
    assert (found.intent, found.altitude, found.fix) == (intent, altitude, fix)


def test_anything_else_is_not_a_request():
    assert read("REQUEST VOICE CONTACT TOMORROW") is None
    assert read("") is None


def test_the_logon_is_accepted_only_by_the_centre_the_aircraft_is_under(link):
    cruising(link)
    send(link, "cpdlc", "ZZZZ", "/data2/1//Y/REQUEST LOGON")
    assert "LOGON REJECTED" in send(link, "poll")
    assert link.status()["unit"] == ""
    code = logon(link)
    assert link.status()["unit"] == code
    assert send(link, "poll") == "ok"  # a message is given once


def test_a_message_pro_atc_does_not_answer_is_kept_in_the_journal(link):
    cruising(link)
    code = logon(link)
    send(link, "cpdlc", code, "/data2/2//Y/REQUEST VOICE CONTACT TOMORROW")
    assert "MESSAGE NOT SUPPORTED" in send(link, "poll")
    assert link.said[-1]["text"].endswith("does not answer: REQUEST VOICE CONTACT TOMORROW")


def test_a_request_without_a_logon_is_refused(link):
    cruising(link)
    send(link, "cpdlc", link.codes()[0], "/data2/2//Y/REQUEST CLIMB TO FL340")
    assert "SERVICE UNAVAILABLE" in send(link, "poll")
    assert not [event for event in link.said if event["type"] == "atc"]


def test_a_climb_is_asked_given_and_accepted_by_datalink(link):
    station = cruising(link)
    code = logon(link)
    send(link, "cpdlc", code, "/data2/2//Y/REQUEST CLIMB TO FL340")
    answer = send(link, "poll")
    assert f"{{{code} cpdlc {{/data2/2/2/WU/CLIMB TO FL340}}}}" in answer
    event = next(event for event in link.said if event["type"] == "atc")
    assert event["link"] and event["shown"] == "CLIMB TO FL340" and "three four zero" in event["text"]
    # It was written: the controller on the radio does not ask for it to be read back.
    flight = link.engine.flight
    assert flight.pending is not None and not link.engine.waiting_on(station, link.bridge.raw)
    link.clock[0] += READBACK_WAIT_S + 5
    reminder = link.engine.tick(station, None, link.bridge.raw)
    assert reminder is None or "say again" not in reminder.text
    send(link, "cpdlc", code, "/data2/3/2/N/WILCO")
    assert flight.pending is None and flight.linked is None and flight.cleared_ft == 34000


def test_unable_is_taken_for_the_instruction_sent_by_datalink(link):
    cruising(link)
    code = logon(link)
    send(link, "cpdlc", code, "/data2/2//Y/REQUEST CLIMB TO FL340")
    send(link, "poll")
    send(link, "cpdlc", code, "/data2/3/2/N/UNABLE")
    assert "/WU/ROGER MAINTAIN FL300 ADVISE WHEN ABLE" in send(link, "poll")
    assert link.engine.flight.cleared_ft == 30000


@pytest.mark.parametrize("word", ["WILCO", "UNABLE"])
def test_wilco_and_unable_do_not_answer_an_instruction_given_by_voice(link, word):
    cruising(link)
    code = logon(link)
    spoken = Reply("Westland four five one, climb flight level three four zero", {"altitude": 34000})
    link.engine.flight.pending = spoken
    send(link, "cpdlc", code, f"/data2/3/2/N/{word}")
    assert link.engine.flight.pending is spoken


def test_a_level_or_a_frequency_is_written_and_anything_urgent_is_said(link):
    station = cruising(link)
    climb = Reply("Westland four five one, climb flight level three four zero", {"altitude": 34000})
    assert not link.takes(station, climb)  # not logged on
    logon(link)
    assert link.takes(station, climb)
    assert not link.takes(station, Reply("traffic, two o'clock", {}))
    assert not link.takes(station, Reply("climb immediately", {"altitude": 34000}, event="low_altitude"))
    assert not link.takes(station, Reply("turn left heading two seven zero", {"heading": 270}))
    link.engine.flight.pending = climb
    link.tell(station, climb)
    assert "/WU/CLIMB TO FL340" in send(link, "poll")
    assert link.engine.flight.linked is climb
    link.clock[0] += datalink.GONE_S + 1  # its datalink is off: the controller is back on the radio
    assert not link.takes(station, climb)


def test_the_departure_clearance_comes_as_a_telex(link):
    airport = link.db.airport("EGXX")
    link.bridge.raw = at(airport.lat, airport.lon, feet=0, on_ground=True, speed=0.0)
    send(link, "telex", "EGXX", "REQUEST PREDEP CLEARANCE WLD451 B738 TO LFXX AT EGXX STAND 12 ATIS K")
    answer = send(link, "poll")
    assert "{EGXX telex {CLEARED TO LFXX " in answer and "SQUAWK" in answer
    assert link.engine.flight.pending is None and link.engine.flight.squawk  # nothing is left to read back


def test_the_toliss_clearance_request_gives_its_destination_when_no_plan_is_loaded(link):
    """Its ATC OTHER REQ, CLEARANCE: the route only. Found in the sim: without a plan, it was answered SAY DESTINATION."""
    assert read("REQUEST KMIA-KTPA KMIA.WESTA.KTPA").destination == "KTPA"
    airport = link.db.airport("EGXX")
    link.bridge.raw = at(airport.lat, airport.lon, feet=0, on_ground=True, speed=0.0)
    link.engine.flight.plan = None
    send(link, "cpdlc", "EGXX", "/data2/1//Y/REQUEST EGXX-LFXX EGXX.WESTA.LFXX")
    answer = send(link, "poll")
    # The destination is an airport: it becomes the flight's plan, and the clearance has an initial altitude.
    assert "CLEARED TO LFXX" in answer and "CLIMB" in answer and "SQUAWK" in answer, answer
    assert link.engine.flight.plan.origin == "EGXX" and link.engine.flight.plan.destination == "LFXX"


def test_a_message_cannot_end_another(link):
    plane = datalink.Aircraft(SHIP)
    link._send(plane, "EGXX", "a} {b")
    assert plane.waiting[0].count("{") == plane.waiting[0].count("}") == 2


# ---- with the radio ----


def logged_on_rig(tmp_path):
    rig = Rig(tmp_path)
    rig.check_in_first()
    session = rig.session
    link = Datalink(rig._thread_db(), rig.engine, session.book, rig.bridge, session.emit, rig.clock.monotonic,
                    after=lambda: session.jobs.put(("after", None, None)))  # fmt: skip
    session.broadcaster.datalink = link
    code = link.codes()[0]
    send(link, "cpdlc", code, "/data2/1//Y/REQUEST LOGON")
    send(link, "poll")
    return rig, link, code


def test_a_hand_off_is_written_and_followed_after_the_wilco(tmp_path):
    rig, link, code = logged_on_rig(tmp_path)
    try:
        rig.controller_says(5, handoff_to_approach)
        rig.run_until(40)
        (said,) = rig.said("atc")
        assert said.event["link"] == "cpdlc" and said.event["shown"].startswith("CONTACT EASTFIELD APPROACH 124.3")
        assert not rig.session.player.cut and not rig.said("pilot")  # nothing was spoken, and nothing read back
        assert rig.station().callsign == "Westland Control"  # the copilot waits for the wilco
        send(link, "cpdlc", code, f"/data2/2/{link.aircraft[SHIP].number}/N/WILCO")
        rig.run_until(90)
        assert not rig.settled_on(APPROACH, "Eastfield Approach"), rig.transcript()
    finally:
        rig.stop()


def test_what_was_asked_by_datalink_replays_to_the_same_answer(link):
    cruising(link)
    raw, events = link.bridge.raw, [{"type": "session", "seed": 1, "t": 0.0}]
    link.emit = lambda event: events.append({**event, "t": len(events) * 1.0, "context": {"raw": {**raw, "com1_khz": 121500}}})
    code = logon(link)
    send(link, "cpdlc", code, "/data2/2//Y/REQUEST CLIMB TO FL340")
    made = Engine(link.db, seed=1, procedures=link.engine.procedures, centers=link.db.centers)
    made.set_plan(PLAN)
    made.flight.has_been_airborne, made.flight.origin_ident, made.flight.cleared_ft = True, "EGXX", 30000
    result = replay({"events": events}, link.db, lambda seed: made)
    (answer,) = [item for item in result.answers if item.kind == "call"]
    assert result.skipped == 0 and "climb flight level three four zero" in answer.now


# ---- switched on and off ----


def on_any_ports(monkeypatch):
    """Every listener on a port the system gives it as it opens. One chosen beforehand can be taken by another program
    before it is opened, which stopped the first build of 0.57.0."""
    monkeypatch.setattr(datalink, "PORT", 0)
    for name, value in (("ADDRESS", "127.0.0.1"), ("PORT", 0), ("SECURE_PORT", 0)):
        monkeypatch.setattr(datalink.aircraftlink, name, value)


def led_ports(service):
    """The plain and the secure port that listen in place of Hoppie's server."""
    return [listener.socket.getsockname()[1] for listener in service.redirected]


def test_the_datalink_answers_while_it_is_on_and_listens_for_the_toliss_when_it_is_led_here(link, monkeypatch, tmp_path):
    on_any_ports(monkeypatch)
    led, trusted = ["off"], set()

    def lead(on, authority=b""):
        led[0] = "on" if on else "off"
        trusted.clear()
        trusted.update([authority] if on else [])

    monkeypatch.setattr(datalink.aircraftlink, "redirect_status", lambda: led[0])
    monkeypatch.setattr(datalink.aircraftlink, "ask_for_redirect", lead)
    monkeypatch.setattr(datalink.aircraftlink, "trusted", lambda authority: authority in trusted)
    service = Service(link, None, link.said.append, tmp_path)
    asked = f"{PATH}?{urllib.parse.urlencode({'from': SHIP, 'type': 'poll'})}"
    try:
        assert service.use(True)
        own = service.server.server_port
        assert ask(f"127.0.0.1:{own}", asked) == "ok" and led_ports(service) == []
        service.lead("toliss", True)
        plain, secure = led_ports(service)
        assert ask(f"127.0.0.1:{plain}", asked) == "ok" and service.status()["toliss"] == "on"
        assert ask_securely(secure, asked, certificate.authority(tmp_path)) == "ok"
        assert not service.status()["secure"]
        with pytest.raises(ssl.SSLError):  # an aircraft that does not trust the certificate is noticed
            ask_securely(secure, asked, certificate.make().authority)
        waited(lambda: service.status()["secure"])
        assert "Connect for the ToLiss again" in link.said[-1]["text"]
        service.lead("toliss", False)
        assert certificate.authority(tmp_path) is None and led_ports(service) == []
        with pytest.raises(OSError):
            ask(f"127.0.0.1:{plain}", asked)
        with socket.create_server(("127.0.0.1", 0)) as taken:  # allowed(port): kept open, as another program would
            monkeypatch.setattr(datalink, "PORT", taken.getsockname()[1])
            other = Service(link, None, link.said.append, tmp_path)
            assert not other.use(True) and "in use" in link.said[-1]["text"]
    finally:
        assert not service.use(False)
    with pytest.raises(OSError):
        ask(f"127.0.0.1:{own}", asked)


def test_a_toliss_led_here_by_an_older_pro_atc_is_told_to_connect_again(link, monkeypatch, tmp_path):
    """0.35 put the line in the hosts file without a certificate: the ToLiss's https was never answered."""
    on_any_ports(monkeypatch)
    monkeypatch.setattr(datalink.aircraftlink, "redirect_status", lambda: "on")
    monkeypatch.setattr(datalink.aircraftlink, "trusted", lambda authority: False)
    service = Service(link, None, link.said.append, tmp_path)
    try:
        assert service.use(True) and service.status()["toliss"] == "old"
        _, secure = led_ports(service)
        with socket.create_connection(("127.0.0.1", secure), timeout=5) as client:
            client.sendall(b"\x16\x03\x01\x00\x05hello")
            with contextlib.suppress(ConnectionError):  # closed without reading what was sent
                client.recv(1)
        assert service.status()["secure"]
    finally:
        service.use(False)


# ---- the server ----


@pytest.fixture
def address(link):
    server = Server(link, port=0)
    yield f"127.0.0.1:{server.server_address[1]}"
    server.stop()


def ask(address, path=PATH, data=None, **headers):
    request = urllib.request.Request(f"http://{address}{path}", data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=5) as answer:
        return answer.read().decode()


def waited(done, seconds=5.0):
    """Until `done()`, which another thread makes true."""
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        time.sleep(0.02)
    assert done()


def ask_securely(port, path, authority, name="www.hoppie.nl"):
    """As the ToLiss asks: https to Hoppie's name, trusting `authority` (DER) only."""
    context = ssl.create_default_context(cadata=authority)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as plain:
        with context.wrap_socket(plain, server_hostname=name) as client:
            client.sendall(f"GET {path} HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\n\r\n".encode())
            answer = b""
            while chunk := client.recv(4096):
                answer += chunk
    return answer.split(b"\r\n\r\n", 1)[1].decode()


def test_the_server_answers_get_and_post(address):
    asked = urllib.parse.urlencode({"logon": "secret", "from": SHIP, "to": "SERVER", "type": "poll", "packet": ""})
    assert ask(address, f"{PATH}?{asked}") == "ok"
    assert ask(address, data=asked.encode()) == "ok"
    assert ask(address, f"{PATH}?{asked}", Host="www.hoppie.nl") == "ok"


@pytest.mark.parametrize(
    "path, headers",
    [
        ("/", {}),
        (PATH, {"Origin": "https://example.com"}),
        (PATH, {"Sec-Fetch-Site": "cross-site"}),
        (PATH, {"Host": "example.com"}),
    ],
)
def test_the_server_answers_nobody_but_the_aircraft(address, path, headers):
    with pytest.raises(urllib.error.HTTPError) as refused:
        ask(address, path, **headers)
    assert refused.value.code == 404


def test_the_server_refuses_a_long_message(address):
    with pytest.raises((urllib.error.HTTPError, urllib.error.URLError, ConnectionError)):
        ask(address, data=b"x" * (datalink.MAX_BODY + 1))


def test_the_logon_code_is_never_written_to_the_log(link):
    cruising(link)
    link.connect({"logon": "my-private-code", "from": SHIP, "to": link.codes()[0], "type": "telex", "packet": "hello"})
    logon(link)
    assert "my-private-code" not in repr(link.said) and "my-private-code" not in repr(vars(link))
