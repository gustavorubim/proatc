"""The datalink's server under load and under connections that go wrong, plain (the Zibo's script) and secure (the
ToLiss). Nothing that one connection does may stop the others being answered, lose a message, or raise the alarm
that the ToLiss refused the certificate when it did not."""

import socket
import ssl
import threading
import time
import urllib.parse
import warnings
from concurrent.futures import ThreadPoolExecutor

import pytest

from proatc import certificate
from proatc.datalink import PATH, Server
from tests.test_datalink import ask, ask_securely, cruising, made_link
from tests.test_datalink_protocol import CPDLC, frames


@pytest.fixture
def link(tmp_path):
    return made_link(tmp_path)


@pytest.fixture
def plain(link):
    server = Server(link, port=0)
    yield server
    server.stop()


@pytest.fixture
def secure(link, tmp_path):
    certificate.keep(certificate.make(), tmp_path)
    refused = []
    server = Server(link, port=0, context=certificate.context(tmp_path), refused=lambda: refused.append(time.monotonic()))
    server.authority, server.refused_at = certificate.authority(tmp_path), refused
    yield server
    server.stop()


def asked(**fields) -> str:
    return f"{PATH}?{urllib.parse.urlencode({'logon': 'x', **fields})}"


def address(server) -> str:
    return f"127.0.0.1:{server.server_address[1]}"


def test_many_aircraft_at_once_each_get_their_own_answers_and_none_is_lost(link, plain):
    cruising(link)
    code = link.codes()[0]
    callsigns = [f"TST{number:03d}" for number in range(12)]

    def fly(callsign: str) -> list[str]:
        got = []
        ask(address(plain), asked(**{"from": callsign, "to": code, "type": "cpdlc", "packet": "/data2/1//Y/REQUEST LOGON"}))
        for number in range(2, 12):
            packet = f"/data2/{number}//Y/REQUEST VOICE CONTACT"
            ask(address(plain), asked(**{"from": callsign, "to": code, "type": "cpdlc", "packet": packet}))
            got += [text for _, _, text in frames(ask(address(plain), asked(**{"from": callsign, "type": "poll"})))]
        got += [text for _, _, text in frames(ask(address(plain), asked(**{"from": callsign, "type": "poll"})))]
        return got

    with ThreadPoolExecutor(len(callsigns)) as pool:
        results = dict(zip(callsigns, pool.map(fly, callsigns)))
    every = []
    for callsign, texts in results.items():
        assert len(texts) == 11, (callsign, texts)  # the logon accepted, and one answer to each of ten messages
        answered = sorted(int(CPDLC.fullmatch(text)["answers_to"]) for text in texts)
        assert answered == list(range(1, 12)), (callsign, texts)
        every += [int(CPDLC.fullmatch(text)["number"]) for text in texts]
    assert len(every) == len(set(every))  # no number given twice, whoever it went to


def test_aircraft_that_call_while_the_server_is_busy_wait_their_turn(link, monkeypatch):
    monkeypatch.setattr(Server, "serve_forever", lambda self: None)  # too busy to take a call
    server = Server(link, port=0)
    waiting = []
    try:
        for _ in range(30):
            waiting.append(socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5))
    finally:
        for one in waiting:
            one.close()
        server.server_close()


def test_a_connection_that_says_nothing_holds_up_nobody(plain, secure):
    for server, request in ((plain, lambda: ask(address(plain), asked(**{"from": "TST001", "type": "poll"}))),
                            (secure, lambda: ask_securely(secure.server_address[1], asked(**{"from": "TST001", "type": "poll"}),
                                                          secure.authority))):  # fmt: skip
        idle = [socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=5) for _ in range(20)]
        try:
            started = time.monotonic()
            assert request() == "ok"
            assert time.monotonic() - started < 3
        finally:
            for one in idle:
                one.close()


def test_half_a_request_holds_up_nobody(plain):
    with socket.create_connection(("127.0.0.1", plain.server_address[1]), timeout=5) as slow:
        slow.sendall(b"POST " + PATH.encode() + b" HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 100\r\n\r\nfrom=")
        assert ask(address(plain), asked(**{"from": "TST001", "type": "poll"})) == "ok"


@pytest.mark.parametrize(
    "sent",
    [
        b"GET / HTTP/1.1\r\nHost: www.hoppie.nl\r\n\r\n",  # plain http to the secure port
        b"\x16\x03\x01\x00\x05hello",  # a broken handshake
        b"\x00" * 64,
        b"",
    ],
)
def test_nonsense_on_the_secure_port_is_not_taken_for_a_refused_certificate(secure, sent):
    with socket.create_connection(("127.0.0.1", secure.server_address[1]), timeout=5) as client:
        try:
            # The server may hang up as soon as it has seen enough. macOS then refuses the shutdown itself ("socket
            # is not connected", seen once in CI): the nonsense was delivered all the same.
            if sent:
                client.sendall(sent)
            client.shutdown(socket.SHUT_WR)
            while client.recv(4096):
                pass
        except OSError:
            pass
    assert ask_securely(secure.server_address[1], asked(**{"from": "TST001", "type": "poll"}), secure.authority) == "ok"
    if sent and sent.startswith(b"GET"):
        assert not secure.refused_at  # somebody, not the ToLiss refusing the certificate


def test_an_aircraft_that_refuses_the_certificate_is_noticed_once_per_try(secure):
    for _ in range(3):
        with pytest.raises(ssl.SSLError):
            ask_securely(secure.server_address[1], asked(**{"from": "TST001", "type": "poll"}), certificate.make().authority)
    deadline = time.monotonic() + 5
    while len(secure.refused_at) < 3 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(secure.refused_at) == 3


def test_old_and_weak_protocols_are_refused(secure):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)  # old on purpose: what an outdated client offers
        context.maximum_version = ssl.TLSVersion.TLSv1_1
        try:
            context.minimum_version = ssl.TLSVersion.TLSv1
        except (ValueError, ssl.SSLError):
            pytest.skip("this Python cannot even offer TLS 1.1")
    with socket.create_connection(("127.0.0.1", secure.server_address[1]), timeout=5) as plain_socket:
        with pytest.raises((ssl.SSLError, ConnectionError)):
            with context.wrap_socket(plain_socket, server_hostname="www.hoppie.nl"):
                pass


def test_the_secure_server_answers_many_at_once(secure, link):
    cruising(link)

    def poll(number: int) -> str:
        return ask_securely(secure.server_address[1], asked(**{"from": f"TST{number:03d}", "type": "poll"}), secure.authority)

    with ThreadPoolExecutor(16) as pool:
        assert set(pool.map(poll, range(64))) == {"ok"}
    assert not secure.refused_at


def test_the_server_stops_while_a_connection_is_open(link):
    server = Server(link, port=0)
    port = server.server_address[1]
    hanging = socket.create_connection(("127.0.0.1", port), timeout=5)
    try:
        stopping = threading.Thread(target=server.stop)
        stopping.start()
        stopping.join(5)
        assert not stopping.is_alive()
        with pytest.raises(OSError):
            ask(f"127.0.0.1:{port}", asked(**{"from": "TST001", "type": "poll"}))
    finally:
        hanging.close()


def test_a_request_that_fails_inside_is_answered_and_the_next_one_too(link, plain, monkeypatch):
    calls = []

    def broken(asked_for):
        calls.append(asked_for)
        if len(calls) == 1:
            raise RuntimeError("something inside")
        return "ok"

    monkeypatch.setattr(link, "connect", broken)
    assert ask(address(plain), asked(**{"from": "TST001", "type": "poll"})) == "error {internal error}"
    assert ask(address(plain), asked(**{"from": "TST001", "type": "poll"})) == "ok"
    assert link.said[-1]["type"] == "error" and "something inside" in link.said[-1]["text"]
