"""How the aircraft reach Pro ATC's datalink: the X-Plane script the Zibo 737 talks to, and the ToLiss redirect."""

import base64
import datetime as dt
import importlib.util
import os
import socket
import sys
import types
from pathlib import Path

import pytest

from proatc import aircraftlink

SCRIPT = Path(aircraftlink.__file__).parent / "xplane" / "PI_ProATC_Datalink.py"


class Ref:
    def __init__(self, value):
        self.value = value


@pytest.fixture
def script(monkeypatch):
    """The X-Plane script, with stand-ins for X-Plane and Pro ATC."""
    refs = {}

    def make(name, kind):
        return refs.setdefault(name.removeprefix("hoppiebridge/"), Ref("" if kind == "string" else 0))

    xp = types.SimpleNamespace(
        createFlightLoop=lambda *a, **k: 1, scheduleFlightLoop=lambda *a, **k: None, destroyFlightLoop=lambda *a: None, log=print
    )
    package, utils, datarefs = (types.ModuleType(name) for name in ("XPPython3", "XPPython3.utils", "XPPython3.utils.datarefs"))
    package.xp = xp
    datarefs.create_dataref, datarefs.find_dataref = make, lambda name: refs.setdefault("avionics", Ref(1))
    for module in (package, utils, datarefs):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    spec = importlib.util.spec_from_file_location("proatc_xplane_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    plugin = module.PythonInterface()
    plugin.work = lambda: None  # the test answers the questions itself
    assert len(plugin.XPluginStart()) == 3 and plugin.XPluginEnable() == 1
    plugin.test_refs, plugin.time = refs, 0.0

    def turn(answer="ok"):
        """A second of X-Plane; whatever was asked is answered with `answer` before the next."""
        plugin.time += 1.0
        plugin.step(plugin.time)
        asked = None
        while not plugin.asked.empty():
            asked = plugin.asked.get()
            plugin.answers.put((asked["type"], answer))
        return asked

    plugin.turn = turn
    return plugin


def test_the_link_is_ready_once_pro_atc_answers(script):
    refs = script.test_refs
    assert script.turn() is None  # no callsign yet
    refs["send_callsign"].value = "WLD451"
    asked = script.turn()
    assert (asked["from"], asked["type"]) == ("WLD451", "poll")
    script.turn()
    assert refs["callsign"].value == "WLD451" and refs["send_callsign"].value == "" and refs["comm_ready"].value == 1
    script.time += 60
    script.turn(answer=None)  # Pro ATC was closed
    script.turn()
    assert refs["comm_ready"].value == 0


def ready(script):
    script.test_refs["send_callsign"].value = "WLD451"
    script.turn()
    script.turn()


def test_a_message_is_sent_once_and_messages_are_read_one_at_a_time(script):
    refs = script.test_refs
    ready(script)
    refs["send_message_to"].value, refs["send_message_type"].value = "EGTT", "cpdlc"
    script.turn()
    assert refs["send_message_to"].value == "EGTT"  # not complete yet: left alone
    refs["send_message_packet"].value = "/data2/1//Y/REQUEST LOGON"
    while script.test_refs["send_message_to"].value:
        asked = script.turn(answer="ok")
    assert (asked["to"], asked["type"], asked["packet"]) == ("EGTT", "cpdlc", "/data2/1//Y/REQUEST LOGON")
    for _ in range(3):
        script.turn()
    assert refs["poll_message_origin"].value == "response" and refs["poll_message_packet"].value == "ok"
    two = "ok {EGTT cpdlc {/data2/1/1/NE/LOGON ACCEPTED}} {EGTT cpdlc {/data2/2//WU/CLIMB TO FL350}}"
    script.inbox.clear()
    script.answered("poll", two)
    refs["poll_queue_clear"].value = 1
    script.turn()
    assert refs["poll_message_from"].value == "EGTT" and refs["poll_message_type"].value == "cpdlc"
    assert refs["poll_message_packet"].value.endswith("LOGON ACCEPTED") and refs["poll_queue_clear"].value == 0
    script.turn()
    assert refs["poll_message_packet"].value.endswith("LOGON ACCEPTED")  # until the aircraft has read it
    refs["poll_queue_clear"].value = 1
    script.turn()
    assert refs["poll_message_packet"].value.endswith("CLIMB TO FL350")


def test_with_the_avionics_off_nothing_is_asked(script):
    ready(script)
    script.test_refs["avionics"].value = 0
    script.time += 60
    assert script.turn() is None
    assert script.test_refs["comm_ready"].value == 0


# ---- putting the script into X-Plane ----


@pytest.fixture
def xplane(tmp_path):
    (tmp_path / "Resources" / "plugins" / "XPPython3").mkdir(parents=True)
    scripts = tmp_path / "Resources" / "plugins" / "PythonPlugins"
    scripts.mkdir()
    return tmp_path, scripts


def test_the_script_takes_hoppiebridges_place_and_gives_it_back(xplane):
    root, scripts = xplane
    (scripts / "PI_HoppieBridge.py").write_text("bridge", encoding="utf-8")
    assert aircraftlink.script_status(root) == "off"
    aircraftlink.install_script(root)
    assert aircraftlink.script_status(root) == "on"
    assert (scripts / SCRIPT.name).read_bytes() == SCRIPT.read_bytes()
    assert not (scripts / "PI_HoppieBridge.py").exists()
    aircraftlink.install_script(root)  # again: nothing is lost
    aircraftlink.remove_script(root)
    assert aircraftlink.script_status(root) == "off"
    assert [path.name for path in scripts.iterdir()] == ["PI_HoppieBridge.py"]
    assert (scripts / "PI_HoppieBridge.py").read_text(encoding="utf-8") == "bridge"


def test_a_newer_hoppiebridge_is_not_replaced_by_the_one_set_aside(xplane):
    root, scripts = xplane
    (scripts / "PI_HoppieBridge.py").write_text("old", encoding="utf-8")
    aircraftlink.install_script(root)
    (scripts / "PI_HoppieBridge.py").write_text("new", encoding="utf-8")
    assert aircraftlink.script_status(root) == "clash"
    aircraftlink.remove_script(root)
    assert (scripts / "PI_HoppieBridge.py").read_text(encoding="utf-8") == "new"


def test_an_older_script_is_replaced(xplane):
    root, scripts = xplane
    (scripts / SCRIPT.name).write_text("older", encoding="utf-8")
    assert aircraftlink.script_status(root) == "old"


def test_without_xppython3_it_is_said(tmp_path):
    assert aircraftlink.script_status(tmp_path) == "no_xppython3"
    assert aircraftlink.script_status(None) == "no_xplane"
    with pytest.raises(ValueError, match="XPPython3"):
        aircraftlink.install_script(tmp_path)


# ---- the redirect ----

HOSTS = b"# mine\r\n127.0.0.1 localhost\r\n10.0.0.5 nas # the disk"


def test_the_redirect_is_added_to_the_hosts_file_and_taken_out_again():
    changed = aircraftlink.with_redirect(HOSTS)
    assert aircraftlink.redirected(changed) and not aircraftlink.redirected(HOSTS)
    assert changed.startswith(HOSTS + b"\r\n") and b"127.0.0.80 www.hoppie.nl" in changed
    assert aircraftlink.with_redirect(changed) == changed
    assert aircraftlink.without_redirect(changed) == HOSTS + b"\r\n"
    assert aircraftlink.without_redirect(HOSTS) == HOSTS


def test_somebody_elses_entry_for_the_same_name_is_left_alone():
    theirs = b"1.2.3.4 www.hoppie.nl\r\n"
    with pytest.raises(ValueError, match="already"):
        aircraftlink.with_redirect(theirs)
    assert aircraftlink.without_redirect(theirs) == theirs


@pytest.fixture
def administrator(tmp_path, monkeypatch):
    """The administrator's part, with a hosts file and a list of trusted certificates of the test's own."""
    hosts, store = tmp_path / "hosts", []
    hosts.write_bytes(HOSTS)
    monkeypatch.setattr(aircraftlink, "hosts_path", lambda: hosts)
    monkeypatch.setattr(aircraftlink, "trust", lambda der: store.clear() or store.append(der))
    monkeypatch.setattr(aircraftlink, "distrust", lambda: store.clear())
    return hosts, store


AUTHORITY = b"\x30\x82" + bytes(500)  # shaped like a certificate


def test_the_administrators_part_writes_the_hosts_file_and_trusts_the_certificate(administrator):
    hosts, store = administrator
    word = base64.b64encode(AUTHORITY).decode()
    assert aircraftlink.main(["redirect", "on", word]) == 0
    assert aircraftlink.redirected(hosts.read_bytes()) and store == [AUTHORITY]
    assert aircraftlink.main(["redirect", "off"]) == 0
    assert not aircraftlink.redirected(hosts.read_bytes()) and store == []


@pytest.mark.parametrize(
    "words",
    [["redirect", "sideways"], ["redirect", "on"], ["redirect", "on", "not base64!"],
     ["redirect", "on", base64.b64encode(b"short").decode()], ["redirect", "off", "extra"]],
)  # fmt: skip
def test_the_administrators_part_does_nothing_it_was_not_made_for(administrator, words):
    hosts, store = administrator
    assert aircraftlink.main(words) == 2 and hosts.read_bytes() == HOSTS and store == []


def test_the_administrators_part_changes_nothing_when_one_part_fails(administrator, monkeypatch):
    hosts, store = administrator
    word = base64.b64encode(AUTHORITY).decode()
    hosts.write_bytes(b"1.2.3.4 www.hoppie.nl\r\n")
    assert aircraftlink.main(["redirect", "on", word]) == 3 and store == []  # somebody else's entry
    hosts.write_bytes(HOSTS)

    def refused(der):
        raise OSError(5, "denied")

    monkeypatch.setattr(aircraftlink, "trust", refused)
    assert aircraftlink.main(["redirect", "on", word]) == 4 and hosts.read_bytes() == HOSTS


def somebody_elses() -> bytes:
    """An authority of another program's."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key, now = ec.generate_private_key(ec.SECP256R1()), dt.datetime.now(dt.UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Somebody else's authority")])
    made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))  # fmt: skip
    return made.public_bytes(serialization.Encoding.DER)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' certificate stores")
def test_an_authority_is_trusted_and_every_one_of_pro_atcs_is_let_go():
    """In a store of the test's own, for this user: no administrator, and nothing anyone else uses."""
    import ctypes

    from proatc import certificate

    store = f"ProATC-test-{os.getpid()}"
    first, second, theirs = certificate.make().authority, certificate.make().authority, somebody_elses()
    try:
        aircraftlink.trust(theirs, store, aircraftlink.CURRENT_USER)
        assert not aircraftlink.trusted(first, store, aircraftlink.CURRENT_USER)
        aircraftlink.trust(first, store, aircraftlink.CURRENT_USER)
        assert aircraftlink.trusted(first, store, aircraftlink.CURRENT_USER)
        aircraftlink.trust(second, store, aircraftlink.CURRENT_USER)  # takes the first one's place
        assert aircraftlink.trusted(second, store, aircraftlink.CURRENT_USER)
        assert not aircraftlink.trusted(first, store, aircraftlink.CURRENT_USER)
        assert aircraftlink.distrust(store, aircraftlink.CURRENT_USER) == 1
        assert not aircraftlink.trusted(second, store, aircraftlink.CURRENT_USER)
        assert aircraftlink.trusted(theirs, store, aircraftlink.CURRENT_USER)  # not Pro ATC's: left alone
    finally:
        crypt32 = ctypes.WinDLL("crypt32")
        crypt32.CertOpenStore.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                          ctypes.c_wchar_p]  # fmt: skip
        crypt32.CertOpenStore(10, 0, None, aircraftlink.CURRENT_USER | 0x10, store)  # deletes the store


def test_a_secure_connection_is_noticed():
    seen = []
    watch = aircraftlink.SecureWatch(lambda: seen.append(True), address="127.0.0.1", port=0)
    for first in (b"GET / HTTP/1.1\r\n\r\n", b"\x16\x03\x01\x00\x05hello"):
        with socket.create_connection(watch.address, timeout=5) as client:
            client.sendall(first)
            try:
                client.recv(10)
            except ConnectionError:
                pass
    watch.stop()
    assert seen == [True]
