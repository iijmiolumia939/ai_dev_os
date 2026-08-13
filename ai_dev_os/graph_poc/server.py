from __future__ import annotations

import json
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ai_dev_os.graph_poc.runner import JsonFileStore


def build_snapshot(store: JsonFileStore) -> dict[str, object]:
    return {"state": store.read_state(), "events": store.read_events()}


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], store: JsonFileStore) -> None:
        self.store = store
        super().__init__(address, DashboardHandler)


class DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self._send_html()
        elif parsed.path == "/api/snapshot":
            self._send_json(build_snapshot(self.server.store))
        elif parsed.path == "/api/events":
            after_text = parse_qs(parsed.query).get("after", ["0"])[0]
            self._stream_events(int(after_text))
        elif parsed.path == "/api/health":
            self._send_json({"status": "ok", "transport": "sse"})
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send_html(self) -> None:
        path = Path(__file__).parent / "static" / "index.html"
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _stream_events(self, after: int) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        sequence = after
        last_heartbeat = time.monotonic()
        try:
            while True:
                events = self.server.store.read_events(after=sequence)
                for event in events:
                    sequence = int(event["sequence"])
                    payload = json.dumps(event, separators=(",", ":"))
                    self.wfile.write(f"event: graph-event\ndata: {payload}\n\n".encode())
                    self.wfile.flush()
                if time.monotonic() - last_heartbeat >= 5:
                    self.wfile.write(b": heartbeat\n\n")
                    self.wfile.flush()
                    last_heartbeat = time.monotonic()
                time.sleep(0.15)
        except (BrokenPipeError, ConnectionResetError):
            return


def serve(store: JsonFileStore, host: str = "127.0.0.1", port: int = 8765) -> None:
    server = DashboardServer((host, port), store)
    print(f"Graph PoC dashboard: http://{host}:{port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
