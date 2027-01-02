"""Starts the engine inside the app. Everything between Kotlin and Python is
text (JSON), so neither side depends on the other's types."""

import functools
import html
import http.server
import json
import os
import secrets
import socket
import threading
import urllib.parse

_engine = None


def start(data_dir, cache_dir, js_host, bridge_host):
    global _engine
    os.environ["POPCORNBOX_DATA_DIR"] = data_dir
    os.environ["POPCORNBOX_CACHE_DIR"] = cache_dir
    from popcornbox import app_prefs, cloudstream, custom_plugins, custom_plugins_runner, engine, plugins

    def run_scraper(payload, allowed_hosts, timeout):
        answer = json.loads(str(js_host.run(payload, json.dumps(allowed_hosts or []), int(timeout * 1000))))
        if answer.get("timeout"):
            raise TimeoutError
        return answer["code"], answer["stdout"], answer["stderr"]

    def ask_bridge(method, params, timeout):
        answer = json.loads(str(bridge_host.call(method, json.dumps(params or {}), int(timeout * 1000))))
        if not answer["ok"]:
            raise cloudstream.BridgeError(answer["error"])
        return answer.get("result")

    plugins.set_js_host(run_scraper)
    cloudstream.set_bridge_host(ask_bridge)
    custom_plugins.set_python_host(functools.partial(_run_plugin, custom_plugins_runner.run_action), "1")
    _engine = engine.Engine()
    # The app has nothing yet that could play them.
    app_prefs.set("streams_disable_torrents", True)


def _run_plugin(action, payload, timeout):
    """A custom plugin's call, in this process as a CloudStream plugin's: Android keeps the app from everything of others.
    One that runs on past its time is left behind."""
    done, answer = threading.Event(), {}

    def run():
        try:
            answer["data"] = action(payload)
        except BaseException as e:  # SystemExit from a plugin included
            answer["error"] = str(e) or repr(e)
        done.set()

    threading.Thread(target=run, daemon=True, name=f"Plugin {payload.get('filename')}").start()
    if not done.wait(timeout):
        raise TimeoutError
    if "error" in answer:
        raise RuntimeError(answer["error"])
    # As from another process: only data.
    return json.loads(json.dumps(answer["data"], default=str))


def call(request):
    return _engine.call_json(request)


def serve(folder):
    """The app's own test repositories, on an address only this device reaches."""
    class Files(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Files, directory=folder))
    threading.Thread(target=site.serve_forever, daemon=True, name="TestSite").start()
    return f"http://127.0.0.1:{site.server_address[1]}"


# --- adding from a phone or a computer: long addresses are no fun on a TV ------

_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>PopcornBox</title><style>body{font:18px system-ui;background:#101114;color:#f1f2f5;margin:auto;max-width:640px;padding:20px}
textarea{width:100%%;height:9em;box-sizing:border-box;font:16px monospace;background:#23252b;color:inherit;border:1px solid #555;border-radius:10px;padding:10px}
button{font:600 18px system-ui;margin-top:12px;padding:14px 28px;border:0;border-radius:26px;background:#e23b4b;color:#fff}
p{overflow-wrap:anywhere}.bad{color:#ff8d98}</style>
<h1>Add to PopcornBox</h1>%s<form method="post"><p>Paste addresses or short codes, one on each line: addons, Nuvio, CloudStream or custom plugins.</p>
<textarea name="addresses" autofocus autocapitalize="off" spellcheck="false"></textarea><br><button>Add</button></form></html>"""
_adding = None


def _own_address():
    """This device's address in the home network (nothing is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]


def open_adding(listener):
    """Serve a page that adds addons and plugins, until close_adding(). Returns its address, which only the TV's screen tells."""
    global _adding
    close_adding()
    path = f"/{secrets.randbelow(900000) + 100000}"
    wrong = [0]

    class Page(http.server.BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *_args):
            pass

        def _answer(self, text, code=200):
            body = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _allowed(self):
            if wrong[0] < 30 and secrets.compare_digest(self.path.encode(), path.encode()):
                return True
            if self.path != "/favicon.ico":
                wrong[0] += 1
            self._answer("Open the address on the TV's screen.", 404)
            return False

        def do_GET(self):
            if self._allowed():
                self._answer(_PAGE % "")

        def do_POST(self):
            if not self._allowed():
                return
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= 100_000:
                return self._answer(_PAGE % "", 400)
            lines = urllib.parse.parse_qs(self.rfile.read(size).decode("utf-8", "replace")).get("addresses", [""])[0].split()
            said = []
            for line in lines[:20]:
                answer = json.loads(_engine.call_json(json.dumps({"method": "sources.add", "params": {"url": line}})))
                text = answer["result"]["message"] if answer["ok"] else f"{line}: {answer['error']}"
                said.append(f"<p class='{'' if answer['ok'] else 'bad'}'>{html.escape(text)}</p>")
                listener.added(text)
            self._answer(_PAGE % "".join(said))

    try:
        site = http.server.ThreadingHTTPServer(("0.0.0.0", 8864), Page)
    except OSError:
        site = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Page)
    site.daemon_threads = True
    threading.Thread(target=site.serve_forever, daemon=True, name="Adding").start()
    _adding = site
    return f"http://{_own_address()}:{site.server_address[1]}{path}"


def close_adding():
    global _adding
    site, _adding = _adding, None
    if site is not None:
        site.shutdown()
        site.server_close()
