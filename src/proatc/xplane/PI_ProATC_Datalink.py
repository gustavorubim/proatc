"""Pro ATC datalink: an X-Plane script (for XPPython3) that joins an aircraft's CPDLC to Pro ATC on this computer.

Aircraft such as the Zibo 737 send and read their datalink messages through the `hoppiebridge/...` datarefs that the
HoppieBridge script publishes. This script publishes the same ones, and asks Pro ATC instead of a server on the
internet. Nothing leaves this computer, and no logon code is needed. Pro ATC puts this file here and takes it away
again (Settings, Datalink); HoppieBridge is set aside meanwhile, because two scripts cannot answer the same aircraft.
"""

import json
import queue
import re
import threading
import urllib.parse
import urllib.request
from collections import deque

from XPPython3 import xp
from XPPython3.utils.datarefs import create_dataref, find_dataref

ADDRESS = "http://127.0.0.1:8788/acars/system/connect.html"
LOOK_EVERY_S = 1.0
POLL_EVERY_S = 10.0
POLL_FAST_S = 4.0  # while the aircraft waits for an answer
TIMEOUT_S = 10.0
MESSAGE = re.compile(r"\{(\S+) (\S+) \{([^{}]*)\}\}")
STRINGS = (
    "send_queue", "send_message_to", "send_message_type", "send_message_packet", "send_callsign", "poll_queue",
    "poll_message_origin", "poll_message_from", "poll_message_type", "poll_message_packet", "callsign",
)  # fmt: skip
NUMBERS = ("poll_frequency_fast", "poll_queue_clear", "comm_ready")


def ask(message):
    """Pro ATC's answer to one message. None: Pro ATC is not running, or its datalink is switched off."""
    try:
        data = urllib.parse.urlencode(message).encode()
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # this computer: never through a proxy
        with direct.open(ADDRESS, data=data, timeout=TIMEOUT_S) as answer:
            return answer.read().decode("utf-8", "replace").strip()
    except Exception:
        return None


class PythonInterface:
    def __init__(self):
        self.refs = {}
        self.loop = None
        self.asked, self.answers = queue.Queue(), queue.Queue()
        self.busy = False  # one question at a time
        self.inbox = deque(maxlen=50)
        self.next_poll = 0.0

    # ---- X-Plane ----

    def XPluginStart(self):
        return "Pro ATC datalink", "proatc.datalink", "CPDLC with Pro ATC's controllers, on this computer"

    def XPluginEnable(self):
        for name in STRINGS:
            self.refs[name] = create_dataref("hoppiebridge/" + name, "string")
            self.refs[name].value = ""
        for name in NUMBERS:
            self.refs[name] = create_dataref("hoppiebridge/" + name, "number")
            self.refs[name].value = 0
        self.avionics = find_dataref("sim/cockpit/electrical/avionics_on")
        threading.Thread(target=self.work, name="proatc-datalink", daemon=True).start()
        self.loop = xp.createFlightLoop(self.look, phase=1)
        xp.scheduleFlightLoop(self.loop, interval=LOOK_EVERY_S)
        return 1

    def XPluginDisable(self):
        self.asked.put(None)
        if self.loop is not None:
            xp.destroyFlightLoop(self.loop)
            self.loop = None
        if self.refs:
            self.refs["comm_ready"].value = 0

    def XPluginStop(self):
        pass

    def XPluginReceiveMessage(self, *args):
        pass

    # ---- the messages ----

    def work(self):
        """The questions are asked here: X-Plane must not wait for an answer."""
        while True:
            message = self.asked.get()
            if message is None:
                return
            self.answers.put((message["type"], ask(message)))

    def text(self, name):
        return str(self.refs[name].value or "").strip()

    def look(self, since=0.0, elapsed=0.0, counter=0, refcon=None):
        try:
            self.step(xp.getElapsedTime())
        except Exception as error:
            xp.log(f"Pro ATC datalink: {type(error).__name__}: {error}")
        return LOOK_EVERY_S

    def step(self, now):
        refs = self.refs
        while not self.answers.empty():
            self.busy = False
            self.answered(*self.answers.get())
        if not self.avionics.value:
            refs["comm_ready"].value = 0
            return
        if self.text("send_callsign"):
            refs["callsign"].value, refs["send_callsign"].value = self.text("send_callsign"), ""
        callsign = self.text("callsign")
        if not callsign:
            refs["comm_ready"].value = 0
            return
        if refs["poll_queue_clear"].value:
            self.show(None)
            refs["poll_queue_clear"].value = 0
        if self.inbox and not self.text("poll_queue"):
            self.show(self.inbox.popleft())
        if self.busy:
            return
        message = self.outgoing() if refs["comm_ready"].value else None
        if message is None and now >= self.next_poll:
            message = {"to": callsign, "type": "poll", "packet": ""}
        if message is not None:
            self.busy = True
            self.next_poll = now + (POLL_FAST_S if refs["poll_frequency_fast"].value else POLL_EVERY_S)
            if message["type"] != "poll":
                self.next_poll = now + 2 * LOOK_EVERY_S  # the answer is there almost at once
            self.asked.put({"logon": "proatc", "from": callsign, **message})

    def outgoing(self):
        """What the aircraft wants to send: in three parts, or as one message in JSON."""
        refs = self.refs
        to, kind, packet = (self.text("send_message_" + part) for part in ("to", "type", "packet"))
        message = {"to": to, "type": kind, "packet": packet} if to and kind and packet else None
        if message is None and self.text("send_queue"):
            try:
                whole = json.loads(self.text("send_queue"))
                message = {part: str(whole.get(part, "")) for part in ("to", "type", "packet")}
            except (ValueError, AttributeError):
                refs["send_queue"].value = ""
        if message is not None:
            for name in ("send_message_to", "send_message_type", "send_message_packet", "send_queue"):
                refs[name].value = ""
        return message

    def answered(self, kind, answer):
        ready = self.refs["comm_ready"]
        if answer is None:
            ready.value = 0
            return
        origin = "poll" if kind == "poll" else "response"
        found = [whole.group(0) for whole in MESSAGE.finditer(answer)]
        self.inbox.extend((origin, whole) for whole in found)
        if kind == "poll" and not ready.value and answer.startswith("ok"):
            ready.value = 1
        elif not found and (origin == "response" or not self.inbox):
            self.inbox.append((origin, answer))  # "ok": the aircraft sees that its message was taken

    def show(self, message):
        """Put one message where the aircraft reads it. It asks for the next by clearing this one."""
        origin, whole = message or ("", "")
        found = MESSAGE.fullmatch(whole)
        source, kind, packet = found.groups() if found else ("", "", whole)
        self.refs["poll_message_origin"].value = origin
        self.refs["poll_message_from"].value = source
        self.refs["poll_message_type"].value = kind
        self.refs["poll_message_packet"].value = packet.strip()
        self.refs["poll_queue"].value = json.dumps({origin: whole}) if message else ""
