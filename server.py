"""
Local HTTP + SSE dashboard server for OPPO Enco Buds2 battery monitoring.
"""

from __future__ import annotations

import argparse
import json
import queue
import socket
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from opov1_client import EncoMonitor

BASE_DIR = Path(__file__).resolve().parent
INDEX_PATH = BASE_DIR / "index.html"
CACHE_PATH = BASE_DIR / "state_cache.json"


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], monitor: EncoMonitor) -> None:
        self.monitor = monitor
        super().__init__(server_address, DashboardHandler)


class DashboardHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]

        if path == "/" or path == "/index.html":
            html = INDEX_PATH.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html)
            self.wfile.flush()
            return

        if path == "/api/status":
            self._send_json(self.server.monitor.get_snapshot())
            return

        if path == "/api/events":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            q: queue.Queue[dict] = queue.Queue(maxsize=32)

            def on_update(snap: dict) -> None:
                try:
                    q.put_nowait(snap)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(snap)
                    except queue.Empty:
                        pass

            self.server.monitor.subscribe(on_update)
            try:
                initial = self.server.monitor.get_snapshot()
                self.wfile.write(f"data: {json.dumps(initial)}\n\n".encode("utf-8"))
                self.wfile.flush()

                while True:
                    try:
                        snap = q.get(timeout=10.0)
                        self.wfile.write(f"data: {json.dumps(snap)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                self.server.monitor.unsubscribe(on_update)
                self.close_connection = True
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/refresh":
            snap = self.server.monitor.request_refresh()
            self._send_json(snap)
            return
        if path == "/api/connect":
            snap = self.server.monitor.connect_bluetooth()
            self._send_json(snap)
            return
        if path == "/api/eq":
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
                preset_id = int(data["preset"])
                snap = self.server.monitor.set_eq_preset(preset_id)
                self._send_json(snap)
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        if path == "/api/game-mode":
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
                enabled = data["enabled"]
                if not isinstance(enabled, bool):
                    raise ValueError("'enabled' must be a JSON boolean")
                snap = self.server.monitor.set_game_mode(enabled)
                self._send_json(snap)
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        if path == "/api/shutdown":
            self._send_json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)


def is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def main() -> int:
    parser = argparse.ArgumentParser(description="OPPO Enco Buds2 Battery Dashboard Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--poll-interval", type=float, default=1.5)
    args = parser.parse_args()

    if is_port_in_use(args.host, args.port):
        print(f"Dashboard server is already listening on http://{args.host}:{args.port}")
        return 0

    monitor = EncoMonitor(cache_path=CACHE_PATH, poll_interval=args.poll_interval)
    monitor.start()

    server = DashboardServer((args.host, args.port), monitor)
    print(f"OPPO Enco Buds2 Dashboard running at http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
