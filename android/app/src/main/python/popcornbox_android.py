"""Starts the engine inside the app. Everything between Kotlin and Python is
text (JSON), so neither side depends on the other's types."""

import functools
import http.server
import json
import os
import threading

_engine = None


def start(data_dir, cache_dir, js_host, bridge_host):
    global _engine
    os.environ["POPCORNBOX_DATA_DIR"] = data_dir
    os.environ["POPCORNBOX_CACHE_DIR"] = cache_dir
    from popcornbox import app_prefs, cloudstream, engine, plugins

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
    _engine = engine.Engine()
    # The app has nothing yet that could play them.
    app_prefs.set("streams_disable_torrents", True)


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
