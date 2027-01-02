# engine_server.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The headless engine over HTTP, for an interface in another process or language.

    python3 -m popcornbox.engine_server --data DIR --cache DIR

It prints one JSON line, {"port", "token", "api_version"}, then answers
POST /v1/call with {"method", "params"} (see engine.Engine) until its standard
input closes, so it never outlives the interface that started it.

It listens on this device only, and every request needs "Authorization:
Bearer <token>": other apps and web pages can reach local ports too."""

import argparse
import hmac
import json
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_REQUEST_BYTES = 4 * 1024 * 1024


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    def log_message(self, *_args):
        pass

    def _answer(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if status != 200:
            # The request's body may be unread: this connection is done.
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, status, error):
        self._answer(status, json.dumps({"ok": False, "error": error}).encode())

    def do_POST(self):
        from .local_server import reject_foreign_host
        if reject_foreign_host(self):
            return
        sent = self.headers.get("Authorization") or ""
        if not hmac.compare_digest(sent.encode("utf-8", "replace"), f"Bearer {self.server.token}".encode()):
            self._refuse(401, "Wrong token")
            return
        if self.path != "/v1/call":
            self._refuse(404, "Not found")
            return
        try:
            length = int(self.headers.get("Content-Length") or "")
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_REQUEST_BYTES:
            self._refuse(413, "Bad request length")
            return
        self._answer(200, self.server.engine.call_json(self.rfile.read(length)).encode("utf-8"))


class EngineServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, engine, port=0, token=None):
        self.engine = engine
        self.token = token or secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", int(port)), _Handler)
        from .local_server import register_port
        register_port(self.server_address[1])  # plugins may not reach it

    def server_close(self):
        from .local_server import unregister_port
        unregister_port(self.server_address[1])
        super().server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="PopcornBox engine without a window")
    parser.add_argument("--data", required=True, help="folder for the library, settings and plugins")
    parser.add_argument("--cache", required=True, help="folder for cached answers")
    parser.add_argument("--port", type=int, default=0, help="default: any free port")
    args = parser.parse_args(argv)
    # The modules below read these when they are imported.
    os.environ["POPCORNBOX_DATA_DIR"] = os.path.abspath(args.data)
    os.environ["POPCORNBOX_CACHE_DIR"] = os.path.abspath(args.cache)

    # Standard output carries the one line the interface waits for; the
    # modules' own prints go to standard error.
    reply, sys.stdout = sys.stdout, sys.stderr
    from .engine import API_VERSION, Engine
    engine = Engine()
    server = EngineServer(engine, args.port)
    threading.Thread(target=server.serve_forever, daemon=True, name="EngineServer").start()
    print(json.dumps({"port": server.server_address[1], "token": server.token, "api_version": API_VERSION}),
          file=reply, flush=True)
    try:
        while sys.stdin.buffer.read(4096):
            pass
    except KeyboardInterrupt:
        pass
    server.shutdown()
    server.server_close()
    engine.close()


if __name__ == "__main__":
    main()
