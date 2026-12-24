#!/usr/bin/env python3
# addon_check.py
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Check live addons against the app's own code.

    tools/addon_check.py DIRECTORY --out new.jsonl
    tools/addon_check.py DIRECTORY --retry new.jsonl --out fixed.jsonl
    tools/addon_check.py --compare old.jsonl new.jsonl

DIRECTORY is an addon directory's catalog ({"addons": [...]}, a URL or a
file) or one addon's manifest URL. Every addon with streams is walked twice,
catalog > details > streams: once with plain requests, once through the
functions the app uses. Addons come and go, so an addon that fails both ways
is not the app's fault; one that answers the plain requests while the app
shows nothing is reported as "lost", with the step that lost it.

Each addon is checked in a process of its own with an empty home folder: the
installed app's data and cache are never touched, and one addon's failures
do not mark another's host as offline. Needs the network, so this is not part
of the unit tests (tests/test_addon_contract.py is the offline part)."""

import argparse
import collections
import concurrent.futures
import json
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/120.0.0.0 Safari/537.36")
LIVE = {"tv", "channel", "channels", "live", "livetv", "iptv", "music", "radio", "radios", "sports", "events",
        "news", "sport", "live sports"}
# Well-known titles, for addons that only answer for other catalogs' ids.
KNOWN = {
    "movie": [("tt", "tt1375666", "Inception", "2010"), ("tmdb:", "tmdb:27205", "Inception", "2010"),
              ("tt", "tt0111161", "The Shawshank Redemption", "1994")],
    "series": [("tt", "tt0944947:1:1", "Game of Thrones", "2011"), ("tmdb:", "tmdb:1399:1:1", "Game of Thrones", "2011"),
               ("kitsu:", "kitsu:1:1", "Cowboy Bebop", "1998")],
    "anime": [("kitsu:", "kitsu:1:1", "Cowboy Bebop", "1998")],
}
MAX_TARGETS = 4
MAX_ITEMS = 3
CHILD_TIMEOUT = 120
BROKEN = ("lost", "headers", "checker error")  # what may be the app's fault
PLAYABLE = ("url", "torrent", "youtube")
NOTICE = re.compile(r"\b(?:invalid|expired|missing)\b.{0,40}\b(?:api ?key|token|account|config)|\bmust sign in\b|\b(?:RD|AD|PM|TB) error\b",
                    re.IGNORECASE | re.DOTALL)


# --- plain requests ---------------------------------------------------------

def fetch_json(url, timeout=12):
    """(data, seconds, error)"""
    started = time.monotonic()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(32 * 1024 * 1024).decode("utf-8", "replace"))
        return data, time.monotonic() - started, None
    except urllib.error.HTTPError as e:
        e.close()
        return None, time.monotonic() - started, f"HTTP {e.code}"
    except Exception as e:
        return None, time.monotonic() - started, f"{type(e).__name__}: {e}"[:120]


def quote(value):
    return urllib.parse.quote(str(value), safe=":")


def resource_names(manifest):
    return {(r if isinstance(r, str) else (r or {}).get("name") or "") for r in manifest.get("resources") or []}


def resource_types(manifest, name):
    for r in manifest.get("resources") or []:
        if isinstance(r, dict) and r.get("name") == name and r.get("types"):
            return r["types"]
    return manifest.get("types") or []


def resource_prefixes(manifest, name):
    for r in manifest.get("resources") or []:
        if isinstance(r, dict) and r.get("name") == name and r.get("idPrefixes"):
            return r["idPrefixes"]
    return manifest.get("idPrefixes") or []


def required_extras(catalog):
    """The extras a catalog can't be asked without, as {name: first option};
    None when it can't be browsed (search only, or no options given)."""
    out = {}
    for extra in catalog.get("extra") or []:
        if isinstance(extra, dict) and extra.get("isRequired"):
            options = [o for o in extra.get("options") or [] if o]
            if not options:
                return None
            out[extra.get("name")] = options[0]
    for name in catalog.get("extraRequired") or []:
        if name not in out:
            options = catalog.get("genres") if name == "genre" else None
            if not options:
                return None
            out[name] = options[0]
    return out


def stream_kind(stream):
    if not isinstance(stream, dict):
        return "other"
    url = str(stream.get("url") or "")
    if NOTICE.search(" ".join(str(stream.get(k) or "") for k in ("name", "title", "description"))) \
            or re.search(r"/configure/?(?:[?#]|$)", url):
        return "notice"  # "set up your account", as a video
    if stream.get("infoHash") or url.startswith("magnet:"):
        return "torrent"
    if url.startswith(("http://", "https://")):
        return "url"
    if stream.get("ytId"):
        return "youtube"
    if stream.get("externalUrl"):
        return "external"
    return "other"


def request_headers(stream):
    hints = stream.get("behaviorHints") if isinstance(stream.get("behaviorHints"), dict) else {}
    proxy = hints.get("proxyHeaders") if isinstance(hints.get("proxyHeaders"), dict) else {}
    request = proxy.get("request") if isinstance(proxy.get("request"), dict) else {}
    return {str(k): str(v) for k, v in request.items() if v}


def probe_url(url, headers):
    """What the start of a link is: its status and kind, without playing it."""
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # the player accepts such hosts too
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Range": "bytes=0-2047", **headers})
        with urllib.request.urlopen(req, timeout=12, context=ctx) as resp:
            head, ctype = resp.read(2048), str(resp.headers.get("Content-Type") or "").lower()
    except urllib.error.HTTPError as e:
        e.close()
        return f"HTTP {e.code}"
    except Exception as e:
        return type(e).__name__
    text = head.lstrip()[:200].lower()
    if text.startswith(b"#extm3u") or b"<mpd" in text:
        return "media"
    if text.startswith((b"<!doctype html", b"<html")) or "text/html" in ctype:
        return "html"
    return "media" if head else "empty"


def pick_video(meta):
    """The episode a page opens with: the first of the first numbered season."""
    videos = [v for v in meta.get("videos") or [] if isinstance(v, dict) and v.get("id")]

    def number(video, *keys):
        for key in keys:
            try:
                return int(video[key])
            except (KeyError, TypeError, ValueError):
                continue
        return None
    numbered = [(number(v, "season"), number(v, "episode", "number"), v) for v in videos]
    numbered = [n for n in numbered if n[0] is not None and n[1] is not None]
    if numbered:
        return min(numbered, key=lambda n: (n[0] < 1, n[0], n[1]))
    return (None, None, videos[0]) if videos else (None, None, None)


def summarise(streams):
    return dict(collections.Counter(stream_kind(s) for s in streams))


def raw_targets(base, manifest, notes):
    """One target per media type: what to open, and its streams as sent."""
    names, targets, types_done = resource_names(manifest), [], set()
    catalogs = [c for c in manifest.get("catalogs") or [] if isinstance(c, dict) and c.get("id") and c.get("type")]
    catalogs.sort(key=lambda c: str(c["type"]).lower() not in LIVE)
    for catalog in catalogs:
        ctype = str(catalog["type"])
        extras = required_extras(catalog)
        if ctype in types_done or extras is None or len(targets) >= MAX_TARGETS:
            continue
        path = f"catalog/{quote(ctype)}/{quote(catalog['id'])}"
        if extras:
            path += "/" + "&".join(f"{k}={urllib.parse.quote(str(v), safe='')}" for k, v in extras.items())
        data, seconds, error = fetch_json(f"{base}{path}.json")
        metas = [m for m in (data or {}).get("metas") or [] if isinstance(m, dict) and m.get("id")] \
            if isinstance(data, dict) else []
        if not metas:
            notes.append(f"catalog {ctype}/{catalog['id']}: {error or 'empty'}")
            continue
        best = None
        for item in metas[:MAX_ITEMS]:
            target = {"source": "catalog", "type": ctype, "catalog": catalog["id"], "extras": extras, "items": len(metas),
                      "item": item, "catalog_seconds": round(seconds, 1)}
            _raw_streams(base, manifest, names, target)
            if best is None or target["raw"]:
                best = target
            if target["raw"]:
                break
        types_done.add(ctype)
        targets.append(best)
    if not any(t["raw"] for t in targets):
        prefixes = resource_prefixes(manifest, "stream")
        for mtype in resource_types(manifest, "stream"):
            for prefix, vid, title, year in KNOWN.get(mtype, []):
                if len(targets) >= MAX_TARGETS + 2:
                    break
                if prefixes and not any(vid.startswith(p) for p in prefixes if isinstance(p, str)):
                    continue
                target = {"source": "id", "type": mtype, "item": {"id": vid, "name": title, "type": mtype, "year": year},
                          "video": vid, "season": 1 if vid.endswith(":1") else None,
                          "episode": 1 if vid.endswith(":1") else None}
                _ask_streams(base, mtype, vid, target)
                targets.append(target)
                if target["raw"]:
                    break
    return targets


def _raw_streams(base, manifest, names, target):
    item = target["item"]
    itype = str(item.get("type") or target["type"])
    video, season, episode, meta = item["id"], None, None, item
    if "meta" in names:
        data, seconds, error = fetch_json(f"{base}meta/{quote(itype)}/{quote(item['id'])}.json")
        target["meta_error"] = error
        target["meta_seconds"] = round(seconds, 1)
        if isinstance(data, dict) and isinstance(data.get("meta"), dict):
            meta = data["meta"]
            target["raw_videos"] = len(meta.get("videos") or [])
    s, e, picked = pick_video(meta)
    default = (meta.get("behaviorHints") or {}).get("defaultVideoId") if isinstance(meta.get("behaviorHints"), dict) else None
    if picked:
        video, season, episode = picked["id"], s, e
        embedded = [x for x in picked.get("streams") or [] if isinstance(x, dict)]
        if embedded:
            target.update(video=video, season=season, episode=episode, raw=embedded, embedded=True)
            return
    elif default:
        video = default
    target.update(video=video, season=season, episode=episode)
    _ask_streams(base, itype, video, target)


def _ask_streams(base, mtype, video, target):
    data, seconds, error = fetch_json(f"{base}stream/{quote(mtype)}/{quote(video)}.json", timeout=20)
    streams = data.get("streams") if isinstance(data, dict) else None
    target["raw"] = [s for s in streams or [] if isinstance(s, dict)]
    target["stream_seconds"] = round(seconds, 1)
    target["stream_error"] = error


# --- the app's own path -------------------------------------------------------

def app_walk(manifest, url, target):
    """Open the target the way the app's pages do. Returns the first step
    that lost it (None when streams came back) and what was seen."""
    import threading
    from types import SimpleNamespace
    from src import api, database, details_page

    seen = {}
    item = target["item"]
    if target["source"] == "catalog":
        started = time.monotonic()
        extras = dict(target["extras"])
        genre = extras.pop("genre", "")
        cards = api.fetch_items(target["type"], catalog_id=target["catalog"], catalog_url=url,
                                genre=genre, extra_filters=extras or None)
        seen["catalog_seconds"] = round(time.monotonic() - started, 1)
        seen["cards"] = None if cards is None else len(cards)
        wanted = {str(item["id"]), str(item.get("imdb_id") or item["id"])}
        card = next((c for c in cards or [] if str(c.get("id")) in wanted or wanted & set(map(str, c.get("alias_ids") or []))),
                    None)
        if card is None:
            return ("catalog" if not cards else "card"), seen, []
        if not target["has_streams"]:
            return None, seen, []  # nothing to compare: the catalog was the test
    else:
        card = {"id": item["id"].removesuffix(":1:1"), "title": item["name"], "type": target["type"], "year": item["year"]}

    media_type = str(card.get("type") or target["type"])
    details = api.fetch_movie_details(card["id"], media_type, title=card.get("title"), poster=card.get("poster"),
                                      prefer_tmdb=media_type in ("movie", "series", "anime"),
                                      expected_year=card.get("year")) or {}
    seen["title"] = details.get("title")
    seen["videos"] = len(details.get("videos") or [])
    page = SimpleNamespace(media_type=media_type, movie_stub=card, movie_details=details)
    live = bool(details_page.MovieDetailsPage.is_channel.fget(page))
    seen["live"] = live

    season = episode = None
    canonical = next((str(i) for i in (details.get("id"), details.get("imdb_id"))
                      if str(i or "").startswith(("tt", "tmdb:"))), None)
    if media_type == "movie" and canonical:
        item_id = canonical
    else:
        item_id = canonical or card["id"]
        if target.get("season") is not None and not live:
            season, episode = target["season"], target["episode"]
            s, e, picked = pick_video({"videos": [v for v in details.get("videos") or []
                                                  if v.get("season") == season
                                                  and (v.get("episode") or v.get("number")) == episode]})
            if picked:
                item_id = picked["id"]
                seen["ep_title"] = picked.get("title")
            elif target["source"] == "catalog":
                seen["episode_missing"] = True
        elif not live and media_type in ("series", "anime", "tv"):
            season = episode = 1  # a page without numbered episodes shows one
        elif target["video"] != item["id"]:
            _s, _e, picked = pick_video(details)
            item_id = picked["id"] if picked else item_id

    own = any(api.addon_owns_item_id(a, str(card["id"])) for a in database.get_addons())
    route = api.card_route_id(card["id"])
    got, done = [], threading.Event()

    def on_streams(streams, is_cached=False, is_complete=False):
        got[:] = streams or got
        if is_complete:
            done.set()
    started = time.monotonic()
    result = api.get_torrents_streamed(
        item_id, media_type, season, episode, callback=on_streams, title=details.get("title") or card.get("title"),
        known_tmdb_id=details.get("tmdb_id"), expected_year=details.get("year") or card.get("year"),
        ep_title=seen.pop("ep_title", None), catalog_title=card.get("title"), custom_plugin_route_id=route, catalog_only=own, live_channel=live,
        catalog_addon=manifest.get("name") if own else None)
    done.wait(5)
    streams = result or got
    seen["stream_seconds"] = round(time.monotonic() - started, 1)
    seen["asked"] = [str(item_id)[:120], media_type, season, episode]
    return (None if streams else "streams"), seen, streams


def in_worker(fn, *args):
    """The app looks things up on worker threads only: on the main thread
    its request layer refuses to wait for a busy host."""
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        return pool.submit(fn, *args).result()


def app_kind(stream):
    from src.stream_types import is_torrent_stream
    if is_torrent_stream(stream):
        return "torrent"
    return "url" if str(stream.get("url") or "").startswith("http") else "other"


def check_one(entry):
    """Runs in the child process. Prints one result as its last line."""
    url = entry["url"]
    result = {"name": entry.get("name"), "url": url, "status": "", "notes": []}
    manifest, seconds, error = fetch_json(url)
    if not isinstance(manifest, dict) or not manifest.get("id"):
        return dict(result, status="down", reason=error or "not a manifest")
    result.update(name=manifest.get("name"), manifest_seconds=round(seconds, 1),
                  types=sorted({str(t) for t in manifest.get("types") or []}
                               | {str(c.get("type")) for c in manifest.get("catalogs") or [] if isinstance(c, dict)}))
    if "stream" not in resource_names(manifest):
        return dict(result, status="no streams resource")
    if (manifest.get("behaviorHints") or {}).get("configurationRequired"):
        return dict(result, status="needs setup")
    base = url.rsplit("manifest.json", 1)[0]
    targets = raw_targets(base, manifest, result["notes"])

    from unittest.mock import MagicMock
    sys.modules.setdefault("mpv", MagicMock())
    sys.path.insert(0, str(ROOT))
    from src import api, database
    home = os.environ["HOME"]
    for folder in (api.CACHE_DIR, str(database.BASE_DIR)):
        if not folder.startswith(home + os.sep):
            raise SystemExit(f"refusing to run: {folder} is outside the temporary home")
    database._read_db()
    for addon in list(database.get_addons()):
        database.remove_addon(addon_id=addon.get("id"), manifest_url=addon.get("manifest_url"))
    database.add_addon(dict(manifest, manifest_url=url))
    if [a.get("manifest_url") for a in database.get_addons() if a.get("enabled", True)] != [url]:
        result["notes"].append("other addons were not removed")

    checks = []
    for target in targets:
        raw = target.pop("raw")
        kinds = summarise(raw)
        target["has_streams"] = any(stream_kind(s) in PLAYABLE for s in raw)
        check = {k: target.get(k) for k in ("source", "type", "catalog", "video", "season", "episode", "items",
                                            "catalog_seconds", "stream_seconds", "stream_error", "embedded")
                 if target.get(k) is not None}
        check.update(item=str(target["item"]["id"])[:120], title=target["item"].get("name"), raw=kinds)
        if target["source"] == "id" and not raw:
            check["status"] = "empty"
            checks.append(check)
            continue
        try:
            lost, seen, streams = in_worker(app_walk, manifest, url, target)
        except Exception as e:
            import traceback
            traceback.print_exc()
            lost, seen, streams = f"crash {type(e).__name__}: {e}"[:200], {}, []
        check.update(app=dict(collections.Counter(app_kind(s) for s in streams)), seen=seen)
        playable = [s for s in raw if stream_kind(s) in PLAYABLE]
        if lost and (playable or lost in ("catalog", "card") or lost.startswith("crash")):
            check["status"], check["lost"] = "lost", lost
            check["sample"] = playable[:2]
        elif not raw:
            check["status"] = "empty"
        elif not playable:
            check["status"] = "notice only" if set(kinds) == {"notice"} else "links only"
        else:
            check["status"] = "ok"
            _compare_link(playable, streams, check)
        checks.append(check)
    statuses = [c["status"] for c in checks]
    result["checks"] = checks
    result["status"] = next((s for s in ("lost", "headers", "ok", "links only", "notice only") if s in statuses), "empty")
    return result


def _compare_link(playable, streams, check):
    """Whether the first direct link opens, and opens the same through the
    app's address and headers."""
    first = next((s for s in playable if stream_kind(s) == "url"), None)
    ours = [s for s in streams if app_kind(s) == "url"]
    if not first or not ours:
        return
    # Only the same link can be compared: some addons make a new one per request.
    by_url = {s.get("url"): s for s in playable}
    same = next((s for s in ours if s.get("url") in by_url), None)
    if not same:
        check["link"] = check["app_link"] = probe_url(ours[0]["url"], ours[0].get("headers") or {})
        return
    original = by_url[same["url"]]
    check["link"] = probe_url(original["url"], request_headers(original))
    hints = same.get("behaviorHints") if isinstance(same.get("behaviorHints"), dict) else {}
    headers = same.get("headers") if isinstance(same.get("headers"), dict) else {}
    headers = headers or request_headers({"behaviorHints": hints})
    check["app_link"] = probe_url(same["url"], {str(k): str(v) for k, v in headers.items()})
    if headers == request_headers(original):
        return  # asked the same way twice: a link that opens only once, not the app
    if check["link"] == "media" and check["app_link"] not in ("media", "TimeoutError"):
        check["status"] = "headers"
        check["sample"] = [original]


# --- running them all -----------------------------------------------------------

def load_entries(source):
    if source.startswith(("http://", "https://")):
        data, _seconds, error = fetch_json(source, timeout=60)
        if data is None:
            raise SystemExit(f"could not read the directory: {error}")
    else:
        data = json.loads(Path(source).read_text())
    if isinstance(data, dict) and data.get("resources"):
        return [{"name": data.get("name"), "url": source, "manifest": data}]
    items = data.get("addons") if isinstance(data, dict) else data
    out, urls = [], set()
    for item in items or []:
        manifest = item.get("manifest") or {}
        url = str(item.get("transportUrl") or "")
        if url.startswith("http") and "manifest.json" in url and url not in urls and "stream" in resource_names(manifest):
            urls.add(url)
            out.append({"name": manifest.get("name"), "url": url, "manifest": manifest})
    return out


def run_child(entry, logs):
    home = tempfile.mkdtemp(prefix="addon-check-")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "FLATPAK_ID"))}
    env.update(HOME=home, TMPDIR=home, POPCORN_TEST="1", GSETTINGS_BACKEND="memory", PYTHONDONTWRITEBYTECODE="1")
    log = logs / (re.sub(r"\W+", "_", entry["url"].split("://", 1)[-1])[:80] + ".log")
    proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--one"], cwd=ROOT, env=env, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    base = {"name": entry["name"], "url": entry["url"]}
    try:
        out, _ = proc.communicate(json.dumps({"name": entry["name"], "url": entry["url"]}), timeout=CHILD_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        log.write_text(out or "")
        return dict(base, status="too slow", reason=f"over {CHILD_TIMEOUT} s")
    finally:
        shutil.rmtree(home, ignore_errors=True)
    log.write_text(out)
    lines = [line for line in out.splitlines() if line.startswith("@@RESULT ")]
    if not lines:
        return dict(base, status="checker error", reason=out[-300:])
    return json.loads(lines[-1][9:])


def read_report(path):
    with open(path, encoding="utf-8") as f:
        return {r["url"]: r for r in map(json.loads, filter(str.strip, f))}


def print_summary(report):
    counts = collections.Counter(r["status"] for r in report.values())
    print("\n" + "  ".join(f"{k}: {n}" for k, n in counts.most_common()))
    for r in report.values():
        if r["status"] in ("lost", "headers", "checker error", "too slow"):
            where = "; ".join(f"{c['type']} at {c.get('lost', c['status'])}" for c in r.get("checks") or []
                              if c["status"] in ("lost", "headers"))
            print(f"  {r['status']:14} {r['name']}  {where or r.get('reason', '')[:100]}")


def compare(old_path, new_path):
    """Addons that worked in the old report and that the app now loses.
    Returns their number: the exit status."""
    old, new = read_report(old_path), read_report(new_path)
    broken = [u for u, r in new.items() if old.get(u, {}).get("status") == "ok"
              and r["status"] in BROKEN]
    fixed = [u for u, r in new.items() if old.get(u, {}).get("status") in ("lost", "headers") and r["status"] == "ok"]
    gone = [u for u, r in new.items() if old.get(u, {}).get("status") == "ok" and r["status"] in ("down", "empty", "too slow")]
    for label, urls in (("BROKEN BY THE APP", broken), ("fixed", fixed), ("gone by themselves", gone)):
        print(f"{label}: {len(urls)}")
        for u in urls:
            print(f"  {new[u]['name']}: {old[u]['status']} -> {new[u]['status']}")
    return min(len(broken), 100)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", nargs="?")
    parser.add_argument("--out", default="addon-check.jsonl", help="report; addons already in it are not asked again")
    parser.add_argument("--types", help="only addons with one of these types (comma separated; 'live' for all live kinds)")
    parser.add_argument("--only", help="only addons whose name or address matches this expression")
    parser.add_argument("--retry", metavar="OLD", help="only addons an earlier report has as lost, to check a fix")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--workers", type=int, default=6, help="addons checked at once, about 100 MB each")
    parser.add_argument("--compare", nargs=2, metavar=("OLD", "NEW"))
    parser.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.one:
        result = check_one(json.load(sys.stdin))
        print("\n@@RESULT " + json.dumps(result, default=str), flush=True)
        os._exit(0)  # the app's background threads may still be waiting on hosts
    if args.compare:
        return compare(*args.compare)
    if not args.directory:
        parser.error("name an addon directory or a manifest")

    entries = load_entries(args.directory)
    if args.types:
        wanted = {t.strip().lower() for t in args.types.split(",")}
        wanted |= LIVE if "live" in wanted else set()
        entries = [e for e in entries if wanted & (
            {str(t).lower() for t in e["manifest"].get("types") or []}
            | {str(c.get("type")).lower() for c in e["manifest"].get("catalogs") or [] if isinstance(c, dict)})]
    if args.only:
        entries = [e for e in entries if re.search(args.only, f"{e['name']} {e['url']}", re.I)]
    if args.retry:
        lost = {u for u, r in read_report(args.retry).items() if r["status"] in BROKEN}
        entries = [e for e in entries if e["url"] in lost]
    out = Path(args.out).resolve()
    done = read_report(out) if out.exists() else {}
    logs = out.with_suffix(".logs")
    logs.mkdir(parents=True, exist_ok=True)
    todo = [e for e in entries if e["url"] not in done][:args.limit]
    print(f"{len(entries)} addons, {len(todo)} to check")
    with open(out, "a", encoding="utf-8") as report, concurrent.futures.ThreadPoolExecutor(args.workers) as pool:
        futures = []
        for entry in todo:
            if (entry["manifest"].get("behaviorHints") or {}).get("configurationRequired"):
                result = {"name": entry["name"], "url": entry["url"], "status": "needs setup"}
                report.write(json.dumps(result) + "\n")
            else:
                futures.append(pool.submit(run_child, entry, logs))
        for n, future in enumerate(concurrent.futures.as_completed(futures), 1):
            result = future.result()
            report.write(json.dumps(result) + "\n")
            report.flush()
            print(f"[{n}/{len(futures)}] {result['status']:12} {result['name']}", flush=True)
    report = read_report(out)
    print_summary({e["url"]: report[e["url"]] for e in entries if e["url"] in report})
    return 0


if __name__ == "__main__":
    sys.exit(main())
