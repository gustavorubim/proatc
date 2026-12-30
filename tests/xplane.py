"""X-Plane's Web API as far as the bridge uses it, over real connections: datarefs are found, read, written and
streamed. `values` is the sim: what a write changes, and what a test changes as the sim or another plugin would."""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

from proatc.xpbridge import DATAREFS, XPBridge

NAMES = list(DATAREFS.values())


class XPlane:
    def __init__(self, **values) -> None:
        self.values: dict = {"lat": 51.0, "lon": 0.5, "sim_atis": 1, **values}  # by the keys of DATAREFS
        self.texts: dict[str, str] = {}  # the datarefs read once, by their own names
        self.read: list[str] = []  # and which of them were
        self.written: list[tuple[str, object]] = []
        self.refuses = False
        sim, keys = self, list(DATAREFS)

        class Api(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # one connection for all that is asked, as the sim keeps it open

            def log_message(self, *_):
                pass

            def answer(self, body, status: int = 200) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                asked = urlparse(self.path)
                if asked.path == "/api/capabilities":
                    return self.answer({"api": {"versions": ["v3"]}, "x-plane": {"version": "12.4.4"}})
                if asked.path.endswith("/value"):
                    name = list(sim.texts)[int(asked.path.split("/")[-2]) - 1001]
                    sim.read.append(name)
                    return self.answer({"data": base64.b64encode(sim.texts[name].encode() + b"\0\0").decode()})
                name = parse_qs(asked.query)["filter[name]"][0]
                if name not in NAMES:
                    number = list(sim.texts).index(name) if name in sim.texts else -1
                    return self.answer({"data": [{"id": number + 1001, "value_type": "data"}] if number >= 0 else []})
                number = NAMES.index(name)
                known = keys[number] in sim.values
                return self.answer({"data": [{"id": number + 1, "value_type": "float"}] if known else []})

            def do_PATCH(self):  # noqa: N802
                key = keys[int(self.path.split("/")[-2]) - 1]
                value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["data"]
                if sim.refuses:
                    return self.answer({}, 403)
                sim.written.append((key, value))
                sim.values[key] = value
                return self.answer({})

        def stream(connection) -> None:
            wanted = [item["id"] for item in json.loads(connection.recv())["params"]["datarefs"]]
            try:
                while not self._gone.wait(0.02):
                    data = {str(number): sim.values[keys[number - 1]] for number in wanted if keys[number - 1] in sim.values}
                    connection.send(json.dumps({"type": "dataref_update_values", "data": data}))
            except ConnectionClosed:
                pass

        self._gone = threading.Event()
        self._api, self._stream = ThreadingHTTPServer(("127.0.0.1", 0), Api), serve(stream, "127.0.0.1", 0)
        for server in (self._api, self._stream):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def bridge(self) -> XPBridge:
        """A bridge to this sim, started."""
        bridge = XPBridge()
        self.lead(bridge)
        bridge.start()
        return bridge

    def lead(self, bridge: XPBridge) -> None:
        port = self._api.server_address[1]
        bridge.rest, bridge.capabilities_url = f"http://127.0.0.1:{port}/api/v3", f"http://127.0.0.1:{port}/api/capabilities"
        bridge.ws_url = f"ws://127.0.0.1:{self._stream.socket.getsockname()[1]}"

    def close(self) -> None:
        self._gone.set()
        self._api.shutdown()
        self._api.server_close()
        self._stream.shutdown()
