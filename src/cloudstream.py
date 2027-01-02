# cloudstream.py
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""CloudStream plugin support.

CloudStream plugins (.cs3 files: Android dex code) run unchanged in a JVM
sidecar, the CloudStream bridge (cloudstream-bridge/, with its own
plugin runtime). This module

* manages repositories (repo.json / plugins.json) and installed plugins,
* starts and talks to the bridge (one JSON object per line),
* exposes every loaded CloudStream provider as a scraper object that the
  custom-plugin registry (custom_plugins.py) lists next to the Python
  plugins, so CloudStream providers get Discover rows, search, details,
  episode lists and streams through the same code paths.

A provider's cards have route ids "cloudstream.<provider>:<page url>". For a
card from another source (IMDb/TMDb id) a provider is searched by title and a
result is used only when its page names the same IMDb/TMDb id; matching by
title and year alone is an opt-in setting.
"""

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor, wait

from . import cloudstream_health, cloudstream_repos, database
# Used here, or reached as cloudstream.<name> by other modules and tests.
from .cloudstream_repos import (  # noqa: F401
    SETTING_ENABLED,
    USER_AGENT,
    is_enabled,
    is_title_match_enabled,
    set_title_match_enabled,
    is_auto_update_enabled,
    set_auto_update_enabled,
    get_repositories,
    _save_repositories,
    get_installed,
    _save_installed,
    data_dir,
    packages_dir,
    plugins_dir,
    _providers_cache_file,
    safe_file_name,
    _bridge_lib_dir,
    _java_binary,
    runtime_status,
    _jsdelivr_mirror,
    repository_candidates,
    quote_url,
    _resolve,
    parse_file_hash,
    parse_plugin_list,
    plugin_key,
    is_nsfw_plugin,
    _inspect_package,
    _is_dex,
    repository_list_urls,
    parse_repository_list,
    _repo_name,
)
from .title_identity import is_later_season
from .cloudstream_titles import (  # noqa: F401
    _sync_id,
    ANIME_TYPES,
    is_anime_page,
    popcorn_type,
    _master_qualities,
    _section_type,
    _is_anime_row,
    _add_anilist,
    _quality_label,
    _clean_title,
    _episodes,
    _playable_data,
)

logger = logging.getLogger("PopcornBox.CloudStream")

ID_PREFIX = "cloudstream."
CATALOG_SEARCH_ID = "__search__"

SETTING_DOH = "cloudstream_doh"

REPO_REFRESH_INTERVAL = 6 * 3600
MAX_PACKAGE_BYTES = 50 * 1024 * 1024
MAX_LIST_BYTES = 8 * 1024 * 1024
BRIDGE_START_TIMEOUT = 60.0
BRIDGE_IDLE_SECONDS = 20 * 60
LOAD_CACHE_SECONDS = 30 * 60
LOOKUP_CACHE_SECONDS = 60 * 60
# The bridge gives a provider call 45 s unless the provider sets its own limit (as CloudStream does).
PROVIDER_TIMEOUT = 47.0
MAIN_PAGE_CACHE_SECONDS = 10 * 60


NSFW_WORDS = ("nsfw", "18+", "adult", "hentai", "xxx", "porn", "erotic", "jav", "ecchi")


# --- settings -------------------------------------------------------------


def set_enabled(enabled: bool):
    database.set_setting(SETTING_ENABLED, bool(enabled))
    database.clear_all_cached_streams_async()
    if not enabled:
        shutdown_bridge()


# --- paths ----------------------------------------------------------------


# --- repository URLs ------------------------------------------------------

def _http_get(url, limit=MAX_LIST_BYTES, timeout=20.0) -> bytes:
    from .net_utils import _create_ssl_context
    url = quote_url(url)  # repository lists saved by older versions hold unescaped URLs
    errors = []
    for candidate in (url, _jsdelivr_mirror(url)):
        if not candidate:
            continue
        try:
            req = urllib.request.Request(candidate, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout, context=_create_ssl_context()) as resp:
                data = resp.read(limit + 1)
            if len(data) > limit:
                raise ValueError("file is too large")
            return data
        except urllib.error.HTTPError as e:
            errors.append(f"HTTP {e.code}")
            if e.code == 404:
                break  # the mirror has the same files
        except Exception as e:
            errors.append(str(e))
    raise OSError(f"{url}: {errors[0] if errors else 'download failed'}")


def fetch_repository(raw: str) -> dict:
    """Read a repository (no state is changed). Returns
    {"url", "name", "description", "icon_url", "plugin_lists", "plugins"}."""
    errors = []
    for url in repository_candidates(raw):
        try:
            payload = _http_get(url)
            data = json.loads(payload.decode("utf-8-sig", errors="replace"))
        except Exception as e:
            errors.append(str(e))
            continue
        if isinstance(data, list):
            lists, name, desc, icon = [url], "", "", ""
        elif isinstance(data, dict) and isinstance(data.get("pluginLists"), list):
            lists = [_resolve(url, u) for u in data["pluginLists"] if isinstance(u, str) and u.strip()]
            name = str(data.get("name") or "").strip()
            desc = str(data.get("description") or "").strip()
            icon = _resolve(url, data["iconUrl"]) if data.get("iconUrl") else ""
        else:
            errors.append(f"{url}: not a CloudStream repository")
            continue
        if not name:
            path = urllib.parse.urlsplit(url).path.strip("/").split("/")
            name = path[1] if len(path) > 1 else (path[0] if path else url)
        merged = {}
        list_errors = []
        for list_url in dict.fromkeys(lists):
            try:
                text = (data if list_url == url and isinstance(data, list) else None)
                items = parse_plugin_list(list_url, json.dumps(text) if text is not None
                                          else _http_get(list_url).decode("utf-8-sig", errors="replace"), url)
            except Exception as e:
                list_errors.append(f"{list_url}: {e}")
                continue
            for p in items:
                old = merged.get(p["internal_name"])
                if old is None or p["version"] > old["version"]:
                    merged[p["internal_name"]] = p
        if not merged and list_errors:
            errors.extend(list_errors)
            continue
        plugins = sorted(merged.values(), key=lambda p: p["name"].casefold())
        repository_list = _find_repository_list(plugins)
        return {
            "url": url,
            "name": name,
            "description": desc,
            "icon_url": icon,
            "plugin_lists": lists,
            # A plugin that only adds repositories has no use here: the app
            # reads its list and offers the repositories (listed_repositories).
            "plugins": [] if repository_list else plugins,
            "repository_list": repository_list,
            "fetched_at": time.time(),
            "error": "; ".join(list_errors) or None,
        }
    raise ValueError(errors[-1] if errors else "Not a CloudStream repository")


def _find_repository_list(plugins):
    """The list of repositories behind a repository whose only plugin adds
    them to the app, or None."""
    if len(plugins) != 1 or plugins[0]["tv_types"]:
        return None
    try:
        for url in repository_list_urls(_http_get(plugins[0]["url"], limit=MAX_PACKAGE_BYTES)):
            if parse_repository_list(_http_get(url).decode("utf-8-sig", errors="replace")):
                return url
    except Exception as e:
        logger.info(f"CloudStream: no repository list in {plugins[0]['name']}: {e}")
    return None


def listed_repositories(url: str) -> list:
    """The repositories in the list of an added one, read now, in its order:
    dicts of fetch_repository, or {"url", "name", "error"} for one that could
    not be read. No state is changed."""
    repo = next((r for r in get_repositories() if r["url"] == url), {})
    payload = _http_get(repo["repository_list"]).decode("utf-8-sig", errors="replace")

    def read(raw):
        try:
            return fetch_repository(raw)
        except Exception as e:
            return {"url": raw, "name": raw, "error": str(e), "plugins": []}

    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="cs-repos") as pool:
        found = {r["url"]: r for r in pool.map(read, parse_repository_list(payload))}
    found.pop(url, None)
    return list(found.values())


def add_repository(raw: str) -> dict:
    repo = fetch_repository(raw)
    add_fetched_repositories([repo])
    return repo


def add_fetched_repositories(fetched):
    """Add repositories read by fetch_repository."""
    urls = {r["url"] for r in fetched}
    _save_repositories([r for r in get_repositories() if r.get("url") not in urls] + list(fetched))
    for repo in fetched:
        _adopt_plugin_files(repo)


def _adopt_plugin_files(repo):
    """Record plugins of `repo` whose files are installed but belong to no repository
    (older versions lost the list at every start), so they can be updated and removed."""
    with _INSTALL_LOCK:
        installed = get_installed()
        owned = {str(v.get("file")) for v in installed.values()}
        adopted = 0
        for p in repo.get("plugins") or []:
            key = plugin_key(repo["url"], p["internal_name"])
            if key in installed:
                continue
            base = safe_file_name(p["internal_name"])
            for name in (f"{base}-{hashlib.sha1(key.encode()).hexdigest()[:8]}", base):
                jar = plugins_dir() / f"{name}.jar"
                if jar.name in owned or not jar.is_file():
                    continue
                package = next((f for f in (packages_dir() / f"{name}.cs3", packages_dir() / f"{name}.jar")
                                if f.is_file()), None)
                try:
                    version = int(_inspect_package((package or jar).read_bytes()).get("version") or 0)
                except (OSError, ValueError, TypeError):
                    version = 0  # unknown: offered as an update
                installed[key] = _installed_entry(p, key, version, jar.name, package.name if package else "")
                owned.add(jar.name)
                adopted += 1
                break
        if adopted:
            _save_installed(installed)
            logger.info(f"CloudStream: {adopted} installed plugin(s) belong to {repo.get('name') or repo['url']}")


def _installed_entry(p, key, version, file, package, url=None, **extra) -> dict:
    return {
        "key": key,
        "internal_name": p["internal_name"],
        "name": p.get("name") or p["internal_name"],
        "version": version,
        "repo_url": p["repo_url"],
        "package_url": url or p["url"],
        "screen_warnings": 0,
        "missing": "",
        "file": file,
        "package": package,
        "description": p.get("description") or "",
        "language": p.get("language") or "",
        "tv_types": list(p.get("tv_types") or []),
        "installed_at": time.time(),
        **extra,
    }


def refresh_repository(url: str):
    """Re-read one repository. Returns (ok, message)."""
    try:
        fresh = fetch_repository(url)
    except Exception as e:
        repos = get_repositories()
        for r in repos:
            if r["url"] == url:
                r["error"] = str(e)
                r["fetched_at"] = time.time()
        _save_repositories(repos)
        return False, str(e)
    repos = get_repositories()
    replaced = False
    for i, r in enumerate(repos):
        if r["url"] == url:
            repos[i] = fresh
            replaced = True
    if not replaced:
        repos.append(fresh)
    _save_repositories(repos)
    if fresh.get("repository_list"):
        # Installed before the app read such lists itself.
        keys = [k for k, v in get_installed().items() if v.get("repo_url") == url]
        if keys:
            uninstall_plugins(keys)
    return True, f"{fresh['name']}: {len(fresh['plugins'])} plugins"


def remove_repository(url: str, uninstall=True):
    repos = [r for r in get_repositories() if r.get("url") != url]
    _save_repositories(repos)
    if uninstall:
        keys = [k for k, v in get_installed().items() if v.get("repo_url") == url]
        if keys:
            uninstall_plugins(keys)
    return True


def repository_plugins(url=None) -> list:
    """Every plugin offered by the added repositories (or one), with install state."""
    installed = get_installed()
    out = []
    for repo in get_repositories():
        if url and repo["url"] != url:
            continue
        for p in repo.get("plugins") or []:
            key = plugin_key(repo["url"], p["internal_name"])
            info = installed.get(key)
            entry = dict(p)
            entry["key"] = key
            entry["repo_name"] = repo.get("name")
            entry["installed"] = bool(info)
            entry["installed_version"] = (info or {}).get("version")
            entry["update_available"] = bool(info) and p["version"] > int((info or {}).get("version") or 0)
            entry["nsfw"] = is_nsfw_plugin(p)
            out.append(entry)
    return out


# --- install / update / uninstall -----------------------------------------

_INSTALL_LOCK = threading.RLock()


# Plugins downloaded and converted at once. They share the bridge's memory (-Xmx1536m), and a big
# one takes up to 500 MB of it, so a few at a time, not a whole repository.
INSTALL_WORKERS = 4
_CLAIMED = {}  # file base name -> plugin key, while an install runs
_CLAIM_LOCK = threading.Lock()


def install_plugins(plugins, progress=None):
    """Download, convert and load repository plugins (dicts from
    repository_plugins()), several at a time; the plugins are loaded once at
    the end. Returns (installed names in the given order, {name: error})."""
    plugins = list(plugins)
    total = len(plugins)
    results = [None] * total
    started = [0]
    count_lock = threading.Lock()

    def work(i, p):
        name = p.get("name") or p.get("internal_name")
        if progress:
            with count_lock:
                n = started[0]
                started[0] += 1
            progress(n, total, name)
        try:
            results[i] = (name, _install_one(p), None)
        except Exception as e:
            logger.warning(f"CloudStream install failed for {name}: {e}")
            results[i] = (name, None, str(e))

    done, failed = [], {}
    with _INSTALL_LOCK:
        try:
            if total > 1:
                with ThreadPoolExecutor(max_workers=min(INSTALL_WORKERS, total),
                                        thread_name_prefix="cs-install") as pool:
                    list(pool.map(lambda args: work(*args), enumerate(plugins)))
                # One that ran out of memory beside others may fit alone.
                for i, p in enumerate(plugins):
                    if "OutOfMemoryError" in ((results[i] or ("", None, None))[2] or ""):
                        started[0] = total - 1
                        work(i, p)
            elif plugins:
                work(0, plugins[0])
        finally:
            with _CLAIM_LOCK:
                _CLAIMED.clear()
        installed = get_installed()
        for name, info, error in filter(None, results):
            if info:
                installed[info["key"]] = info
                done.append(name)
            else:
                failed[name] = error
        _save_installed(installed)
    if done:
        reload_plugins()
    return done, failed


def _install_one(p) -> dict:
    if p.get("jar_url"):
        try:
            return _install_package(p, p["jar_url"], p.get("jar_sha256"))
        except Exception as e:
            logger.info(f"CloudStream {p['internal_name']}: desktop jar failed ({e}), using the .cs3")
    return _install_package(p, p["url"], p.get("sha256"))


def _missing_summary(entries) -> str:
    """Class names from the bridge's "missing class a.b.C (in ...)" lines."""
    names = []
    for entry in entries or []:
        parts = str(entry).split()
        name = parts[2] if len(parts) > 2 and parts[0] == "missing" else str(entry)
        if parts and parts[0] == "missing" and parts[1] in ("method", "field"):
            name = name.rsplit(".", 1)[0]
        if name not in names:
            names.append(name)
    return ", ".join(names[:5])


def _install_package(p, url, want) -> dict:
    data = _http_get(url, limit=MAX_PACKAGE_BYTES, timeout=60.0)
    if want and hashlib.sha256(data).hexdigest() != want:
        raise ValueError("checksum does not match the repository")
    _inspect_package(data)
    base = safe_file_name(p["internal_name"])
    key = plugin_key(p["repo_url"], p["internal_name"])
    with _CLAIM_LOCK:  # installs run side by side: one file name per plugin
        owner = _CLAIMED.get(base) or _file_owner(base)
        if owner and owner != key:
            # Another repository's plugin of the same name: keep both files apart.
            base = f"{base}-{hashlib.sha1(key.encode()).hexdigest()[:8]}"
        _CLAIMED[base] = key
    ext = ".cs3" if url.split("?", 1)[0].lower().endswith(".cs3") or _is_dex(data) else ".jar"
    package = packages_dir() / f"{base}{ext}"
    tmp = package.with_suffix(package.suffix + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, package)
    jar = plugins_dir() / f"{base}.jar"
    result = bridge_call("convert", {"src": str(package), "dst": str(jar), "timeout_ms": 120_000}, timeout=130.0)
    # Like CloudStream (and Stream Goat), a static gap does not refuse a plugin: most are fallbacks
    # (a WebView for Cloudflare, an Android Handler) its main paths never reach, and the missing
    # classes load as placeholders. It is noted on the provider row; a plugin that cannot load at
    # all shows up as a load error.
    gaps = "" if result.get("compatible", True) else _missing_summary(result.get("missing"))
    if gaps:
        logger.info(f"CloudStream {p['internal_name']}: some features may not work, missing {gaps}")
    if result.get("warning_count"):
        logger.info(f"CloudStream {p['internal_name']}: its own screens use missing classes, "
                    f"which do not stop browsing or playback: {_missing_summary(result.get('warnings'))}")
    return _installed_entry(p, key, int(p.get("version") or 0), jar.name, package.name, url=url,
                            screen_warnings=int(result.get("warning_count") or 0), missing=gaps)


def _file_owner(base):
    for key, info in get_installed().items():
        if info.get("file") == f"{base}.jar":
            return key
    return None


def _key_of_file(file):
    """The installed plugin whose jar this is, or None."""
    return next((k for k, v in get_installed().items() if str(v.get("file")) == str(file)), None)


def uninstall_plugins(keys):
    with _INSTALL_LOCK:
        installed = get_installed()
        for key in keys:
            info = installed.pop(key, None)
            if not info:
                continue
            for path in (plugins_dir() / str(info.get("file") or ""), packages_dir() / str(info.get("package") or "")):
                try:
                    if path.is_file():
                        path.unlink()
                except OSError as e:
                    logger.warning(f"Could not delete {path}: {e}")
        _save_installed(installed)
    reload_plugins()


def available_updates() -> list:
    return [p for p in repository_plugins() if p["update_available"]]


def refresh_due_repositories(is_cancelled=None) -> int:
    """Refresh repositories older than 6 h and, when automatic updates are on,
    install newer versions of installed plugins. Background threads only."""
    if not is_enabled() or not get_installed() and not get_repositories():
        return 0
    refreshed = 0
    for repo in get_repositories():
        if is_cancelled and is_cancelled():
            return refreshed
        # One saved by an older version was not checked for a repository list.
        if ("repository_list" in repo
                and time.time() - float(repo.get("fetched_at") or 0) < REPO_REFRESH_INTERVAL):
            continue
        ok, _msg = refresh_repository(repo["url"])
        refreshed += int(ok)
    if is_auto_update_enabled():
        updates = available_updates()
        if updates and not (is_cancelled and is_cancelled()):
            done, failed = install_plugins(updates)
            if done:
                logger.info(f"CloudStream plugins updated: {', '.join(done)}")
            for name, err in failed.items():
                logger.warning(f"CloudStream update of {name} failed: {err}")
    return refreshed


# --- the bridge process ---------------------------------------------------

class BridgeError(Exception):
    pass


class BridgeStopped(BridgeError):
    """The bridge process is not there: no news about the site that was asked."""


def _error_text(message) -> str:
    """A plugin's error on one short line: some quote a site's whole (binary) answer."""
    text = "".join(c if c.isprintable() and c != "\ufffd" else " " for c in str(message or ""))
    text = " ".join(text.split())
    return text if len(text) <= 300 else text[:300].rstrip() + "…"


class _Bridge:
    def __init__(self):
        self._lock = threading.RLock()        # process handle, pending table, writes
        self._start_lock = threading.Lock()   # one start (and plugin load) at a time
        self._proc = None
        self._pending = {}
        self._next_id = 0
        self._ready = threading.Event()
        self._last_used = 0.0
        self._relayed = False
        self._generation = 0

    def alive(self):
        proc = self._proc
        return proc is not None and proc.poll() is None and self._ready.is_set()

    def _command(self, java, lib):
        args = [
            java, "-Xss1m", "-Xmx1536m", "-XX:+UseSerialGC", "-XX:TieredStopAtLevel=1",
            "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8",
            f"-Dseyir.data={data_dir() / 'runtime'}",
            "-cp", os.path.join(lib, "*"), "popcornbox.bridge.MainKt",
        ]
        from . import custom_plugins
        # Plugin code sees no user files: only the CloudStream folder and the app.
        return [*custom_plugins.sandbox_prefix([data_dir()]), *args]

    def ensure_started(self):
        """Start the bridge (and load the installed plugins) unless it runs."""
        if self.alive():
            return
        with self._start_lock:
            if self.alive():
                return
            self._spawn()
            doh = str(database.get_setting(SETTING_DOH, "cloudflare") or "cloudflare")
            self._send("configure", {"doh": doh, "fragment": True}, timeout=20.0)
            self.load_plugins()

    def _spawn(self):
        with self._lock:
            self._stop_locked()
            java, lib = _java_binary(), _bridge_lib_dir()
            if not java or not lib:
                raise BridgeStopped(runtime_status()[1])
            (data_dir() / "runtime").mkdir(parents=True, exist_ok=True)
            self._generation += 1
            generation = self._generation
            log_path = data_dir() / "bridge.log"
            try:
                if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024:
                    log_path.replace(log_path.with_suffix(".log.old"))
                log = open(log_path, "ab", buffering=0)
            except OSError:
                log = subprocess.DEVNULL
            try:
                self._proc = subprocess.Popen(
                    self._command(java, lib), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                    text=True, encoding="utf-8", bufsize=1,
                )
            except Exception as e:
                self._proc = None
                raise BridgeStopped(f"could not start Java: {e}")
            finally:
                if log is not subprocess.DEVNULL:
                    log.close()
            threading.Thread(target=self._read_loop, args=(self._proc, generation),
                             daemon=True, name="CloudStreamBridgeReader").start()
        if not self._ready.wait(BRIDGE_START_TIMEOUT):
            self.stop()
            raise BridgeStopped("the CloudStream bridge did not start (see cloudstream/bridge.log)")
        self._last_used = time.time()
        _ensure_idle_watch()

    def _read_loop(self, proc, generation):
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("event") == "ready":
                    if generation == self._generation:
                        self._ready.set()
                    continue
                with self._lock:
                    fut = self._pending.pop(msg.get("id"), None)
                if fut is None:
                    continue
                try:
                    if msg.get("ok"):
                        fut.set_result(msg.get("result"))
                    else:
                        fut.set_exception(BridgeError(_error_text(msg.get("error")) or "bridge error"))
                except Exception:
                    pass  # already cancelled
        except Exception:
            pass
        # The process ended: fail whatever still waits for it.
        with self._lock:
            if generation != self._generation:
                return
            self._ready.clear()
            pending, self._pending = self._pending, {}
        for fut in pending.values():
            try:
                fut.set_exception(BridgeStopped("the CloudStream bridge stopped"))
            except Exception:
                pass

    def call(self, method, params=None, timeout=60.0):
        self.ensure_started()
        return self._send(method, params, timeout)

    def _send(self, method, params, timeout):
        params = dict(params or {})
        params.setdefault("timeout_ms", int(max(1.0, timeout - 1.0) * 1000))
        fut = Future()
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                raise BridgeStopped("the CloudStream bridge is not running")
            self._next_id += 1
            req_id = self._next_id
            self._pending[req_id] = fut
            try:
                proc.stdin.write(json.dumps({"id": req_id, "method": method, "params": params}) + "\n")
                proc.stdin.flush()
            except Exception as e:
                self._pending.pop(req_id, None)
                raise BridgeStopped(f"the CloudStream bridge stopped: {e}")
        self._last_used = time.time()
        try:
            return fut.result(timeout=timeout + 2.0)
        except TimeoutError:
            with self._lock:
                self._pending.pop(req_id, None)
            raise BridgeError(f"{method} timed out")
        finally:
            self._last_used = time.time()

    def load_plugins(self):
        result = self._send("load_plugins", {"dir": str(plugins_dir()), "timeout_ms": 300_000}, timeout=300.0) or {}
        _store_providers(result.get("providers") or [], result.get("errors") or [])

    def stop(self):
        with self._lock:
            self._stop_locked()

    def _stop_locked(self):
        proc, self._proc = self._proc, None
        self._ready.clear()
        self._generation += 1
        self._relayed = False
        pending, self._pending = self._pending, {}
        for fut in pending.values():
            try:
                fut.set_exception(BridgeStopped("the CloudStream bridge stopped"))
            except Exception:
                pass
        if proc is None:
            return
        try:
            proc.stdin.close()  # the bridge exits at the end of its input
        except Exception:
            pass
        try:
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        try:
            proc.stdout.close()
        except Exception:
            pass

    def idle_check(self):
        if not self.alive() or self._relayed:
            return  # relayed links are served by this process while they play
        if time.time() - self._last_used > BRIDGE_IDLE_SECONDS:
            logger.info("CloudStream bridge idle: stopping it")
            self.stop()


class _HostedBridge:
    """The bridge where Java cannot be started as a process (Android): its
    requests go to a function in the app instead of a pipe."""

    def __init__(self, host):
        self._host = host
        self._start_lock = threading.RLock()
        self._started = False
        self._relayed = False

    def alive(self):
        return self._started

    def ensure_started(self):
        with self._start_lock:
            if self._started:
                return
            doh = str(database.get_setting(SETTING_DOH, "cloudflare") or "cloudflare")
            try:
                self._host("configure", {"doh": doh, "fragment": True}, 20.0)
                self.load_plugins()
            except BridgeError:
                raise
            except Exception as e:
                raise BridgeStopped(f"the CloudStream bridge did not start: {_error_text(e)}") from e
            self._started = True

    def load_plugins(self):
        result = self._host("load_plugins", {"dir": str(plugins_dir())}, 300.0) or {}
        _store_providers(result.get("providers") or [], result.get("errors") or [])

    def call(self, method, params=None, timeout=60.0):
        self.ensure_started()
        params = dict(params or {})
        params.setdefault("timeout_ms", int(max(1.0, timeout - 1.0) * 1000))
        try:
            return self._host(method, params, timeout)
        except BridgeError:
            raise
        except Exception as e:
            raise BridgeError(_error_text(e) or "bridge error") from e

    def stop(self):
        self._started = False

    def idle_check(self):
        pass


_BRIDGE = _Bridge()


def set_bridge_host(host):
    """Send bridge requests to host(method, params, timeout) instead of the
    Java process (None: the process again). It answers the same methods as
    Bridge.kt and raises on failure; "convert" may simply copy the plugin
    where the system loads dex files itself."""
    global _BRIDGE
    _BRIDGE.stop()
    cloudstream_repos.bridge_is_hosted = host is not None
    _BRIDGE = _HostedBridge(host) if host is not None else _Bridge()


_IDLE_THREAD = None


def _ensure_idle_watch():
    global _IDLE_THREAD
    if _IDLE_THREAD is not None:
        return

    def loop():
        while True:
            time.sleep(60)
            try:
                _BRIDGE.idle_check()
            except Exception:
                pass

    _IDLE_THREAD = threading.Thread(target=loop, daemon=True, name="CloudStreamIdle")
    _IDLE_THREAD.start()


def prewarm():
    """Start the bridge and load the installed plugins in the background, so the first
    Discover rows do not wait for Java. Background threads only."""
    if not is_enabled() or not get_installed():
        return
    try:
        _BRIDGE.ensure_started()
    except Exception as e:
        logger.warning(f"CloudStream bridge did not start: {e}")


def bridge_call(method, params=None, timeout=60.0):
    return _BRIDGE.call(method, params, timeout=timeout)


def shutdown_bridge():
    _BRIDGE.stop()


def reload_plugins():
    """Load the installed plugin jars again (after install, update or removal).
    Starts the bridge only when there is something to load."""
    if not any(plugins_dir().glob("*.jar")):
        _store_providers([], [])
        _BRIDGE.stop()
        return []
    if _BRIDGE.alive():
        with _BRIDGE._start_lock:
            _BRIDGE.load_plugins()
    else:
        _BRIDGE.ensure_started()
    return list_providers()


# --- providers (cached so catalogs are listed without starting Java) -------

_PROVIDERS_LOCK = threading.Lock()
_PROVIDERS = None
_LOAD_ERRORS = []
_LISTENERS = []


_ROW_LISTENERS = []


def add_rows_listener(callback):
    """Called (on a worker thread) when a provider's home rows turn out to differ."""
    if callback not in _ROW_LISTENERS:
        _ROW_LISTENERS.append(callback)


def add_providers_listener(callback):
    if callback not in _LISTENERS:
        _LISTENERS.append(callback)


def _store_providers(providers, errors):
    global _PROVIDERS, _LOAD_ERRORS
    clean = [p for p in providers if isinstance(p, dict) and p.get("name")]
    list_providers()  # reads the saved set, to compare with
    with _PROVIDERS_LOCK:
        # The bridge loads its plugins at every start, mostly the same ones.
        # That is no news: listeners drop every stream list and cancel the
        # search running for the page just opened.
        same = _provider_set(_PROVIDERS, _LOAD_ERRORS) == _provider_set(clean, errors)
        _PROVIDERS = clean
        _LOAD_ERRORS = list(errors)
        _HANDLES.clear()
    try:
        path = _providers_cache_file()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"providers": clean, "errors": errors}), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        logger.debug(f"Could not save the CloudStream provider list: {e}")
    if not same:
        _notify()


def _provider_set(providers, errors):
    """Providers and load errors in a form that ignores their order."""
    return tuple(sorted(json.dumps(x, sort_keys=True) for x in items or []) for items in (providers, errors))


def _notify():
    """Tell listeners (the window) that providers or their rows changed."""
    for cb in list(_LISTENERS):
        try:
            cb()
        except Exception:
            pass


def list_providers() -> list:
    global _PROVIDERS, _LOAD_ERRORS
    with _PROVIDERS_LOCK:
        if _PROVIDERS is None:
            try:
                data = json.loads(_providers_cache_file().read_text(encoding="utf-8"))
                _PROVIDERS = [p for p in data.get("providers") or [] if isinstance(p, dict)]
                _LOAD_ERRORS = list(data.get("errors") or [])
            except (OSError, ValueError):
                _PROVIDERS = []
        files = {str(v.get("file")) for v in get_installed().values()}
        return [p for p in _PROVIDERS if not files or p.get("file") in files]


def load_errors() -> list:
    list_providers()
    return list(_LOAD_ERRORS)


def provider_id(name) -> str:
    slug = re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower())
    return ID_PREFIX + (slug or hashlib.sha1(str(name).encode()).hexdigest()[:10])


# --- scraper handles ------------------------------------------------------

_HANDLES = {}

_MOVIE_TYPES = {"Movie", "AnimeMovie", "Torrent"}


def _key(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", str(text or "")).casefold()))


class CloudStreamScraper:
    """A CloudStream provider as a custom-plugin scraper (see custom_plugins)."""

    is_cloudstream = True
    author = ""
    wants_title_info = False

    def __init__(self, provider: dict, plugin_info: dict = None):
        info = plugin_info or {}
        self.provider_name = str(provider["name"])
        self.id = provider_id(self.provider_name)
        self.name = self.provider_name
        self.version = str(provider.get("plugin_version") or info.get("version") or "")
        self.description = info.get("description") or f"CloudStream plugin {provider.get('plugin') or ''}".strip()
        self.main_url = provider.get("main_url") or ""
        self.language = provider.get("lang") or info.get("language") or ""
        self.cs_types = {str(t) for t in provider.get("types") or []}
        self.nsfw = "NSFW" in self.cs_types or is_nsfw_plugin({"name": self.provider_name, "types": list(self.cs_types)})
        self._sections = [s for s in provider.get("sections") or [] if isinstance(s, dict)]
        self._repo_url = info.get("repo_url")
        self._repo_name = _repo_name(info.get("repo_url"))
        self._filename = provider.get("file") or ""
        self._plugin = provider.get("plugin") or ""
        media = set()
        for t in self.cs_types:
            media.add(popcorn_type(t, ""))
        media.discard("")
        # What the plugin says it has, for display; the repository's word when it says nothing.
        self.content_types = [str(t) for t in provider.get("types") or info.get("tv_types") or []]
        self.media_types = sorted(media) or ["movie", "series"]
        self.capabilities = ["stream", "catalog"]

    @property
    def lookup(self):
        # Streams for other sources' cards are matched by IMDb/TMDb id, and by
        # title and year unless the user turned that off.
        return "" if is_title_match_enabled() else "id"

    @property
    def is_offline(self) -> bool:
        """Its site does not answer: left out of catalogs, search and stream lists."""
        return cloudstream_health.is_hidden(self)

    @property
    def catalog_sections(self):
        """The provider's home-page rows (browse only), plus one search-only
        section per media type, so a search asks the provider once."""
        if self.nsfw and database.is_adult_content_hidden():
            return []
        sections = []
        known = _row_names(self.provider_name)
        for index, sec in enumerate(self._sections):
            name = str(sec.get("name") or f"Section {index + 1}")
            # A section whose page answered with several lists ("Trending", "Latest"...) is one
            # row per list, as in CloudStream; until it has been read once it is one row.
            lists = known.get(str(index)) or []
            rows = ([(f"{index}.{j}", str(n or "").strip() or name) for j, n in enumerate(lists)]
                    if len(lists) > 1 else [(str(index), name)])
            for row_id, row_name in rows:
                adult = self.nsfw or any(w in row_name.lower() for w in NSFW_WORDS)
                if adult and database.is_adult_content_hidden():
                    continue
                sections.append({
                    "id": row_id,
                    "name": row_name,
                    "type": _section_type(row_name, self.cs_types),
                    "is_anime": _is_anime_row(row_name, self.cs_types),
                    "supports_pagination": True,
                    "supports_search": False,
                    "is_adult": adult,
                })
        kinds = [t for t in ("movie", "series") if t in self.media_types] or ["movie"]
        for kind in kinds:
            sections.append({
                "id": f"{CATALOG_SEARCH_ID}{kind}",
                "name": "Search",
                "type": kind,
                "supports_pagination": True,
                "supports_search": True,
                "search_only": True,
                "is_anime": _is_anime_row("", self.cs_types),
            })
        return sections

    def route(self, url) -> str:
        return f"{self.id}:{url}"

    def owns(self, item_id) -> bool:
        return str(item_id or "").lower().startswith(self.id + ":")

    def url_of(self, item_id, season=None, episode=None) -> str:
        """The page URL of a card id; an episode id ("<route>:<s>:<e>") loses its suffix."""
        url = str(item_id)[len(self.id) + 1:]
        if season is not None and episode is not None:
            suffix = f":{season}:{episode}"
            if url.endswith(suffix):
                url = url[:-len(suffix)]
        return url

    def get_catalog_items(self, catalog_id=None, genre=None, page=1, query=None, limit=50,
                          year=None, extra_filters=None, **_kwargs):
        page = max(1, int(page or 1))
        query = str(query or "").strip()
        section = str(catalog_id or "")
        row = re.fullmatch(r"(\d+)(?:\.(\d+))?", section)
        if query:
            raw = _cached_search(self, query, page)
        elif row:
            lists = _main_page(self, int(row.group(1)), page)
            if page == 1:
                _remember_rows(self.provider_name, row.group(1), [lst.get("name") or "" for lst in lists])
            if row.group(2) is not None:
                lists = _row_lists(lists, _row_names(self.provider_name).get(row.group(1)) or [], int(row.group(2)))
            raw = [self._row_item(item, lst.get("name")) for lst in lists for item in lst.get("items") or []]
        else:
            return []  # search-only section without a query
        want_kind = section[len(CATALOG_SEARCH_ID):] if section.startswith(CATALOG_SEARCH_ID) else ""
        items, seen = [], set()
        for it in raw:
            card = self._card(it)
            if not card or card["id"] in seen:
                continue
            if want_kind and card["type"] != want_kind and not (want_kind == "movie" and card["type"] == "tv"):
                continue
            seen.add(card["id"])
            items.append(card)
        if year:
            items = [c for c in items if not c.get("year") or str(c["year"]) == str(year)]
        return items[: max(1, int(limit or 50))]

    @staticmethod
    def _row_item(it, row_name):
        """Sites that do not tell films from series type every card "Anime" (the
        default): in a row of movies it is a movie, or the row's type filter drops it."""
        if it.get("type") == "Anime" and _section_type(row_name, set()) == "movie":
            return {**it, "type": "AnimeMovie"}
        return it

    def _card(self, it):
        url = str(it.get("url") or "").strip()
        title = str(it.get("name") or "").strip()
        # Some sites list posters without names. Such a
        # card keeps an empty title, which the card fills in from the title's own page.
        if not url or not (title or it.get("poster")):
            return None
        card = {
            "id": self.route(url),
            "title": title,
            "year": str(it.get("year") or ""),
            "type": popcorn_type(it.get("type"), self.media_types[0]),
            "medium_cover_image": it.get("poster") or "",
        }
        if it.get("score"):
            card["rating"] = f"{float(it['score']):.1f}"
        if self.nsfw or str(it.get("type")) == "NSFW":
            card["is_adult"] = True
        return card

    # -- details --

    def load(self, url, timeout=PROVIDER_TIMEOUT):
        return _cached_load(self, url, timeout)

    def get_item_ids(self, item_id):
        if not self.owns(item_id):
            return {}
        loaded = self.load(self.url_of(item_id), timeout=20.0) or {}
        ids = {}
        imdb = str(loaded.get("imdb_id") or "").strip()
        if re.fullmatch(r"tt\d{6,10}", imdb):
            ids["imdb_id"] = imdb
        tmdb = str(loaded.get("tmdb_id") or "").strip()
        if tmdb.isdigit():
            ids["tmdb_id"] = tmdb
        if not ids:
            anime = self._anime_ids(loaded)
            if anime is None:
                raise BridgeError("anime ids could not be asked")  # not remembered as "names none"
            if not is_later_season(loaded.get("name"), anime):
                ids = {k: anime[k] for k in ("imdb_id", "tmdb_id") if anime.get(k)}
        if ids:
            ids["type"] = "series" if loaded.get("kind") == "series" else "movie"
        return ids

    @staticmethod
    def _anime_ids(loaded):
        from .title_identity import anime_ids
        return anime_ids(_sync_id(loaded, "anilist"), _sync_id(loaded, "mal", "myanimelist"))

    def _own_number(self, item, loaded, season, episode):
        """(season, episode) as the opened card's page numbers it. TMDb splits
        "One Piece" into seasons; an anime site counts 1 to 1100 in one list."""
        eps = _episodes(loaded)
        if season is None or episode is None or len({e["season"] for e in eps}) != 1:
            return season, episode
        if any((e["season"], e["episode"]) == (int(season), int(episode)) for e in eps):
            return season, episode  # a page of season 18 alone, with episodes 373 to 393
        videos = (database.get_cached_metadata(self.route(self.url_of(item, season, episode))) or {}).get("videos") or []
        numbers = sorted({(int(v["season"]), int(v.get("episode") or v.get("number") or 0)) for v in videos
                          if isinstance(v, dict) and str(v.get("season") or "").isdigit() and int(v["season"]) > 0})
        first = sum(1 for n in numbers if n[0] == 1)
        wanted = (int(season), int(episode))
        if len(eps) <= first or wanted[0] < 2 or wanted not in numbers:
            return season, episode
        return eps[0]["season"], numbers.index(wanted) + 1

    def route_meta(self, item_id):
        """Stremio-style meta for one of this provider's cards (details page
        fallback and episode list when TMDb does not know the title)."""
        loaded = self.load(self.url_of(item_id))
        if not loaded:
            return None
        meta = {
            "id": item_id,
            "name": loaded.get("name") or "",
            "year": str(loaded.get("year") or ""),
            "description": loaded.get("plot") or "",
            "poster": loaded.get("poster") or "",
            "background": loaded.get("background") or loaded.get("poster") or "",
            "genres": [t for t in loaded.get("tags") or [] if isinstance(t, str)],
            "runtime": f"{loaded['duration']} min" if loaded.get("duration") else "",
            "imdbRating": f"{float(loaded['score']):.1f}" if loaded.get("score") else "",
            "cast": [a.get("name") for a in loaded.get("actors") or [] if isinstance(a, dict) and a.get("name")][:20],
            "type": "series" if loaded.get("kind") == "series" else "movie",
            "logo": loaded.get("logo") or "",
            "trailer": next((t for t in loaded.get("trailers") or []
                             if isinstance(t, str) and re.search(r"youtu\.?be", t)), None),
        }
        if is_anime_page(loaded):
            meta["anime"] = True
            if loaded.get("kind") == "series" and is_later_season(loaded.get("name"), self._anime_ids(loaded)):
                meta["own_episodes"] = True  # TMDb's list is of the whole show
        _add_anilist(meta, loaded)
        if loaded.get("kind") == "series":
            videos = []
            for ep in _episodes(loaded):
                videos.append({
                    "id": f"{item_id}:{ep['season']}:{ep['episode']}",
                    "season": ep["season"],
                    "episode": ep["episode"],
                    "number": ep["episode"],
                    "title": ep.get("name") or f"Episode {ep['episode']}",
                    "name": ep.get("name") or f"Episode {ep['episode']}",
                    "overview": ep.get("description") or "",
                    "thumbnail": ep.get("poster") or "",
                    **({"released": time.strftime("%Y-%m-%dT00:00:00.000Z", time.gmtime(ep["date"] / 1000))}
                       if isinstance(ep.get("date"), (int, float)) and ep["date"] > 0 else {}),
                })
            meta["videos"] = videos
        return meta

    # -- streams --

    def get_streams(self, imdb_id=None, media_type="movie", season=None, episode=None,
                    title=None, year=None, tmdb_id=None, fresh=False, **_kwargs):
        item = str(imdb_id or "")
        own = self.owns(item)
        # The caller stops waiting after its timeout: links found by then must
        # come back, so every step gets what is left of one budget.
        if own:
            budget = 28.0  # the opened card's own plugin (api.CATALOG_PLUGIN_TIMEOUT is 30 s)
        else:
            try:
                from .stream_processing import get_custom_plugin_timeout
                budget = get_custom_plugin_timeout() - 3.0
            except Exception:
                budget = 40.0
        deadline = time.time() + max(10.0, budget)
        if own:
            # The user opened this provider's own card: ask twice before
            # giving up on it.
            page = self.url_of(item, season, episode)
            loaded = self.load(page, timeout=min(20.0, budget / 2))
            if not loaded and deadline - time.time() > 10.0:
                loaded = self.load(page, timeout=deadline - time.time() - 5.0)
            if loaded:
                season, episode = self._own_number(item, loaded, season, episode)
        else:
            if self.nsfw:
                return []
            loaded = self._find_by_ids(item, media_type, title, year, tmdb_id, deadline)
        if not loaded:
            return []
        data = _playable_data(loaded, season, episode)
        left = deadline - time.time()
        if not data or left < 4.0:
            return []
        # The bridge reuses a search's links for 20 minutes; a refresh asks the site again.
        result = bridge_call("links", {"provider": self.provider_name, "data": data, "fresh": bool(fresh),
                                       "links_timeout_ms": int((left - 2.0) * 1000)}, timeout=left) or {}
        left = deadline - time.time()
        if own and not result.get("links") and left > 6.0:
            result = bridge_call("links", {"provider": self.provider_name, "data": data, "fresh": True,
                                           "links_timeout_ms": int((left - 2.0) * 1000)}, timeout=left) or {}
        streams = self._streams(loaded, result, season, episode, deadline)
        # A page found by title and year only names no id (_find_by_ids):
        # its streams do not get the trust of an IMDb/TMDb id match.
        by_id = bool(own or loaded.get("imdb_id") or loaded.get("tmdb_id"))
        for stream in streams:
            stream["id_lookup"] = by_id
        return streams

    def _find_by_ids(self, item_id, media_type, title, year, tmdb_id, deadline=None):
        """This provider's page for a title known by IMDb/TMDb id, or None.

        The provider is searched by title; a result counts only when its page
        names the same IMDb or TMDb id. Unless title matching is switched off,
        a page that names no id at all may also match by exact title and
        year, when no page names the id.
        """
        if not title:
            return None
        deadline = deadline or time.time() + 40.0
        imdb = item_id if re.fullmatch(r"tt\d{6,10}", item_id) else ""
        tmdb = str(tmdb_id or "").replace("tmdb:", "").split(":", 1)[0]
        if not tmdb and item_id.startswith("tmdb:"):
            tmdb = item_id[5:].split(":", 1)[0]
        if not imdb and not tmdb:
            return None
        cache_key = (self.id, imdb or tmdb, str(media_type), is_title_match_enabled())
        hit = _lookup_cache_get(cache_key)
        if hit is not None:
            return hit or None
        query = _clean_title(title)
        want = _key(query)
        want_series = media_type in ("series", "tv", "anime")
        try:
            result = bridge_call("search", {"provider": self.provider_name, "query": query, "page": 1},
                                 timeout=max(5.0, min(15.0, deadline - time.time() - 8.0))) or {}
        except BridgeError as e:
            logger.debug(f"{self.name} search failed: {e}")
            return None  # not remembered: may work next time
        candidates = []
        for it in result.get("items") or []:
            if _key(_clean_title(it.get("name"))) != want:
                continue
            kind = popcorn_type(it.get("type"), "")
            if kind in ("movie", "series") and (kind == "series") != want_series:
                continue
            candidates.append(it)
        found = {}
        by_title = {}
        title_match = is_title_match_enabled()
        # No results at all is also what a site that failed gives: ask again
        # next time.
        complete = bool(result.get("items"))
        for it in candidates[:3]:
            left = deadline - time.time() - 6.0
            if left < 3.0:
                complete = False
                break
            loaded = self.load(it["url"], timeout=min(15.0, left))
            if not loaded:
                complete = False
                continue
            l_imdb = str(loaded.get("imdb_id") or "")
            l_tmdb = str(loaded.get("tmdb_id") or "")
            if (imdb and l_imdb == imdb) or (tmdb and l_tmdb == tmdb):
                found = loaded
                break
            if l_imdb or l_tmdb:
                continue  # the page names another title's id
            loaded_year = str(loaded.get("year") or it.get("year") or "")
            if title_match and not by_title and year and loaded_year and loaded_year == str(year)[:4]:
                by_title = loaded  # a later page may still name the id
        found = found or by_title
        if found or complete:
            _lookup_cache_put(cache_key, found)
        return found or None

    @staticmethod
    def _link_headers(link):
        headers = {str(k): str(v) for k, v in (link.get("headers") or {}).items() if k and v is not None}
        if link.get("referer") and not any(k.lower() == "referer" for k in headers):
            headers["Referer"] = link["referer"]
        return headers

    @staticmethod
    def _is_playlist(link):
        """An HLS playlist; some plugins call "https://site.example/getm3u8/ab12" a video file."""
        return link.get("type") == "M3U8" or (
            link.get("type") != "DASH" and "m3u8" in str(link.get("url") or "").split("?", 1)[0].lower())

    def _unlabelled_qualities(self, links, seconds):
        """{url: "1080p · 720p"} for HLS links whose site did not tell the quality."""
        urls = {}
        for link in links:
            if self._is_playlist(link) and not link.get("relayed") and not _quality_label(link.get("quality")):
                urls.setdefault(str(link.get("url") or ""), self._link_headers(link))
        urls = dict(list(urls.items())[:8])
        if not urls or seconds <= 0:
            return {}
        pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cloudstream-quality")
        try:
            pending = {pool.submit(_master_qualities, u, h): u for u, h in urls.items()}
            done, _late = wait(pending, timeout=seconds)
            return {pending[f]: " · ".join(f.result()) for f in done}
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _streams(self, loaded, result, season, episode, deadline=None):
        from .media_languages import dubbing_site_language
        title = _clean_title(loaded.get("name")) or loaded.get("name") or ""
        tag = f" S{int(season):02d}E{int(episode):02d}" if season is not None and episode is not None else ""
        year = f" ({loaded['year']})" if loaded.get("year") and not tag else ""
        subtitles = []
        for sub in result.get("subtitles") or []:
            if sub.get("url"):
                subtitles.append({"url": sub["url"], "lang": sub.get("lang_tag") or sub.get("lang") or "und",
                                  "label": sub.get("lang") or ""})
        site_language = dubbing_site_language(self.language)
        streams = []
        left = 4.0 if deadline is None else min(4.0, deadline - time.time())
        qualities = self._unlabelled_qualities(result.get("links") or [], left)
        for link in result.get("links") or []:
            url = str(link.get("url") or "")
            kind = str(link.get("type") or "")
            if not url:
                continue
            q = _quality_label(link.get("quality")) or qualities.get(url, "")
            label = str(link.get("name") or link.get("source") or "").strip()
            stream = {
                "name": f"{self.name} {label}".strip(),
                "title": f"{title}{year}{tag} {q}".strip() + (f" | {label}" if label else ""),
                "quality": q.split(" ")[0] or None,  # the best one: what mpv opens
            }
            if kind == "MAGNET" or url.startswith("magnet:"):
                stream["magnet"] = url
                stream["url"] = url
            elif kind == "TORRENT":
                continue  # .torrent file links: PopcornBox streams magnets and info hashes
            else:
                stream["url"] = url
                stream["is_hls"] = self._is_playlist(link)
                stream["is_dash"] = kind == "DASH"
                headers = self._link_headers(link)
                if headers:
                    stream["headers"] = headers
                if link.get("relayed"):
                    _BRIDGE._relayed = True
                # Site links carry short-lived tokens: cache them for an hour at most.
                stream["has_expiring_credentials"] = True
            if subtitles:
                stream["subtitles"] = subtitles
            if site_language:
                stream["site_audio_language"] = site_language
            streams.append(stream)
        return streams

    def __repr__(self):
        return f"<CloudStreamScraper {self.id}>"


# --- AniList (anime pages) ---------------------------------------------------


# --- small caches ---------------------------------------------------------

_SEARCH_CACHE = {}
_SEARCH_LOCK = threading.Lock()
_SEARCH_CACHE_SECONDS = 300
# A site that has not answered a search by then is given up on for this query.
SEARCH_TIMEOUT = 20.0


def _cached_search(handle, query, page):
    """Provider search results, kept 5 minutes: the movie and the series
    search sections ask with the same query moments apart."""
    key = (handle.provider_name, query.casefold(), page)
    with _SEARCH_LOCK:
        now = time.time()
        previous = _SEARCH_CACHE.get((*key[:2], page - 1))
        if previous and now - previous[0] < _SEARCH_CACHE_SECONDS and not previous[2]:
            return []  # the provider said there is no such page
        hit = _SEARCH_CACHE.get(key)
        if hit and now - hit[0] < _SEARCH_CACHE_SECONDS:
            pending = hit[1]
        else:
            pending = None
            fut = Future()
            _SEARCH_CACHE[key] = (now, fut, True)
    if pending is not None:
        return pending.result(timeout=SEARCH_TIMEOUT + 10.0) if isinstance(pending, Future) else pending
    try:
        result = bridge_call("search", {"provider": handle.provider_name, "query": query, "page": page},
                             timeout=SEARCH_TIMEOUT) or {}
        items = result.get("items") or []
    except Exception as e:
        with _SEARCH_LOCK:
            _SEARCH_CACHE.pop(key, None)
        fut.set_exception(e)
        raise
    with _SEARCH_LOCK:
        if len(_SEARCH_CACHE) > 300:
            # Searches still under way stay: others wait on them.
            for old in [k for k, v in _SEARCH_CACHE.items() if not isinstance(v[1], Future)]:
                del _SEARCH_CACHE[old]
        _SEARCH_CACHE[key] = (time.time(), items, bool(result.get("has_next", True)))
    fut.set_result(items)
    if items:
        cloudstream_health.note_answer(handle)
    return items


_MAIN_CACHE = {}
_MAIN_LOCK = threading.Lock()


def _main_page(handle, section, page, timeout=PROVIDER_TIMEOUT, fresh=False):
    """The lists one home section returns, shared: its rows ("0.0", "0.1"...) ask once.
    ``fresh`` asks the site again instead of reusing its last answer."""
    key = (handle.provider_name, section, page)
    with _MAIN_LOCK:
        hit = _MAIN_CACHE.get(key)
        if hit and (isinstance(hit[1], Future) or not fresh and time.time() - hit[0] < MAIN_PAGE_CACHE_SECONDS):
            pending = hit[1]
        else:
            pending = None
            fut = Future()
            _MAIN_CACHE[key] = (time.time(), fut)
    if pending is not None:
        return pending.result(timeout=PROVIDER_TIMEOUT + 5.0) if isinstance(pending, Future) else pending
    try:
        result = bridge_call("main_page", {"provider": handle.provider_name, "section": section, "page": page},
                             timeout=timeout) or {}
        lists = [lst for lst in result.get("lists") or [] if isinstance(lst, dict)]
    except Exception as e:
        with _MAIN_LOCK:
            _MAIN_CACHE.pop(key, None)
        fut.set_exception(e)
        raise
    with _MAIN_LOCK:
        if len(_MAIN_CACHE) > 400:
            _MAIN_CACHE.clear()
        _MAIN_CACHE[key] = (time.time(), lists)
    fut.set_result(lists)
    if any(lst.get("items") for lst in lists):
        cloudstream_health.note_answer(handle)
    return lists


_ROWS = None
_ROWS_LOCK = threading.Lock()


def _rows_file():
    return data_dir() / "rows.json"


def _row_names(provider_name) -> dict:
    """{section index: [list names]} learned from the provider's home page."""
    global _ROWS
    with _ROWS_LOCK:
        if _ROWS is None:
            try:
                _ROWS = json.loads(_rows_file().read_text(encoding="utf-8"))
            except (OSError, ValueError):
                _ROWS = {}
        return dict(_ROWS.get(provider_name) or {})


def _row_lists(lists, names, index) -> list:
    """The list of row ``index`` in a home page answer, found by name: a site may
    send its lists in another order each time, or only some of them on later pages."""
    answered = [str(lst.get("name") or "") for lst in lists]
    if index >= len(names) or not set(names) & set(answered):
        return lists[index:index + 1]
    nth = names[:index].count(names[index])
    return [lst for lst, name in zip(lists, answered) if name == names[index]][nth:nth + 1]


def _remember_rows(provider_name, section, names):
    """Store a section's list names; when they change, the registry's catalogs change too."""
    names = [str(n) for n in names]
    known = _row_names(provider_name).get(str(section))
    # The same lists in another order are the same rows (see _row_lists).
    if sorted(known or [""]) == sorted(names) or (len(names) <= 1 and known is None):
        return
    with _ROWS_LOCK:
        _ROWS.setdefault(provider_name, {})[str(section)] = names
        try:
            _rows_file().parent.mkdir(parents=True, exist_ok=True)
            tmp = _rows_file().with_suffix(".tmp")
            tmp.write_text(json.dumps(_ROWS), encoding="utf-8")
            os.replace(tmp, _rows_file())
        except OSError as e:
            logger.debug(f"Could not save CloudStream rows: {e}")
    logger.info(f"CloudStream {provider_name}: section {section} has rows {names}")
    for cb in list(_ROW_LISTENERS):
        try:
            cb()
        except Exception:
            pass


_LOAD_CACHE = {}
_LOAD_LOCK = threading.Lock()
_LOOKUP_CACHE = {}


def _cached_load(handle, url, timeout):
    key = (handle.provider_name, url)
    with _LOAD_LOCK:
        hit = _LOAD_CACHE.get(key)
        if hit and time.time() - hit[0] < LOAD_CACHE_SECONDS:
            return hit[1]
    try:
        loaded = bridge_call("load", {"provider": handle.provider_name, "url": url}, timeout=timeout)
    except BridgeError as e:
        logger.debug(f"{handle.name} load failed for {url[:100]}: {e}")
        return None
    episodes = (loaded or {}).get("episodes") or []
    if (loaded and loaded.get("kind") == "series" and loaded.get("type") in ("Movie", "AnimeMovie")
            and len(episodes) == 1 and episodes[0].get("season") is None and episodes[0].get("episode") is None):
        # Some providers answer a film as a series of one unnumbered episode.
        loaded = {**loaded, "kind": "movie", "data": episodes[0].get("data"), "episodes": []}
    with _LOAD_LOCK:
        if len(_LOAD_CACHE) > 500:
            _LOAD_CACHE.clear()
        _LOAD_CACHE[key] = (time.time(), loaded)
    return loaded


def forget_answers():
    """Ask the sites again: the searches, pages and lookups kept in memory go.
    Searches still under way stay, others wait on them."""
    with _SEARCH_LOCK:
        for key in [k for k, v in _SEARCH_CACHE.items() if not isinstance(v[1], Future)]:
            del _SEARCH_CACHE[key]
    with _LOAD_LOCK:
        _LOAD_CACHE.clear()
    _LOOKUP_CACHE.clear()


def _lookup_cache_get(key):
    hit = _LOOKUP_CACHE.get(key)
    if hit and time.time() - hit[0] < LOOKUP_CACHE_SECONDS:
        return hit[1]
    return None


def _lookup_cache_put(key, value):
    if len(_LOOKUP_CACHE) > 2000:
        _LOOKUP_CACHE.clear()
    _LOOKUP_CACHE[key] = (time.time(), value or {})


# --- registry entry points (used by custom_plugins) ------------------------

def get_scrapers() -> list:
    """One scraper per loaded CloudStream provider (empty when disabled)."""
    if not is_enabled():
        return []
    installed = get_installed()
    by_file = {str(v.get("file")): v for v in installed.values()}
    out = []
    with _PROVIDERS_LOCK:
        cached = dict(_HANDLES)
    for provider in list_providers():
        pid = provider_id(provider["name"])
        handle = cached.get(pid)
        if handle is None:
            handle = CloudStreamScraper(provider, by_file.get(str(provider.get("file"))))
            with _PROVIDERS_LOCK:
                _HANDLES[pid] = handle
        if handle.nsfw and database.is_adult_content_hidden():
            continue
        out.append(handle)
    return out


def scraper_for_route(item_id):
    """The CloudStream scraper whose card id this is, or None."""
    text = str(item_id or "")
    if not text.lower().startswith(ID_PREFIX):
        return None
    for handle in get_scrapers():
        if handle.owns(text):
            return handle
    return None


def page_kind(item_id):
    """The kind ("movie", "series"...) of a card's page if it was read already.
    "" for a card that is not of a CloudStream provider; None: not read yet."""
    if not str(item_id or "").lower().startswith(ID_PREFIX):
        return ""
    handle = next((h for h in list(_HANDLES.values()) if h.owns(item_id)), None)
    if handle is None:
        return None
    with _LOAD_LOCK:
        hit = _LOAD_CACHE.get((handle.provider_name, handle.url_of(item_id)))
    return None if hit is None else str((hit[1] or {}).get("kind") or "other")


def is_anime_route(item_id) -> bool:
    """Whether the card is of a provider that has nothing but anime."""
    handle = scraper_for_route(item_id)
    return bool(handle is not None and handle.cs_types and handle.cs_types <= ANIME_TYPES)


def route_meta(item_id):
    handle = scraper_for_route(item_id)
    if handle is None:
        return None
    try:
        return handle.route_meta(item_id)
    except Exception as e:
        logger.debug(f"CloudStream meta failed for {str(item_id)[:100]}: {e}")
        return None


def provider_rows() -> list:
    """Loaded providers with their switches, for the CloudStream page."""
    from . import custom_plugins
    by_key = get_installed()
    key_by_file = {str(v.get("file")): k for k, v in by_key.items()}
    rows = []
    for h in sorted(get_scrapers_all(), key=lambda s: s.name.casefold()):
        rows.append({
            "plugin_key": key_by_file.get(h._filename),
            "id": h.id,
            "name": h.name,
            "plugin": h._plugin,
            "version": h.version,
            "description": h.description,
            "language": h.language,
            "main_url": h.main_url,
            "media_types": h.media_types,
            "content_types": h.content_types,
            "health": cloudstream_health.state(h),
            "nsfw": h.nsfw,
            "sections": len(h._sections),
            "repo_name": h._repo_name,
            "missing": str((by_key.get(key_by_file.get(h._filename)) or {}).get("missing") or ""),
            "enabled": custom_plugins.is_scraper_enabled(h.id),
            "stream_enabled": custom_plugins.is_capability_enabled(h.id, "stream"),
            "catalog_enabled": custom_plugins.is_capability_enabled(h.id, "catalog"),
        })
    return rows


def get_scrapers_all() -> list:
    """Every loaded provider, including hidden adult ones (for the settings page)."""
    installed = get_installed()
    by_file = {str(v.get("file")): v for v in installed.values()}
    return [_HANDLES.get(provider_id(p["name"])) or CloudStreamScraper(p, by_file.get(str(p.get("file"))))
            for p in list_providers()]


def test_provider(scraper_id):
    """Home page, then the first card's details and links. (ok, message)."""
    handle = next((h for h in get_scrapers_all() if h.id == scraper_id), None)
    if handle is None:
        return False, "Provider not loaded"
    try:
        answer = cloudstream_health.check([handle], get_scrapers()).get(handle.id)
        if answer and answer[0] != cloudstream_health.ONLINE:
            return False, answer[1] or "The site returned no titles"
        sections = [s for s in handle.catalog_sections if not s.get("search_only")]
        items = handle.get_catalog_items(sections[0]["id"]) if sections else []
        if not items:
            return False, "The home page returned no titles"
        first = items[0]
        loaded = handle.load(handle.url_of(first["id"]))
        if not loaded:
            return False, f"{len(items)} titles, but '{first['title'] or first['id']}' did not open"
        first["title"] = first["title"] or loaded.get("name") or ""
        data = _playable_data(loaded, 1, 1) if loaded.get("kind") == "series" else _playable_data(loaded, None, None)
        if not data:
            return True, f"{len(items)} titles; '{first['title']}' opened (no episode to try)"
        links = bridge_call("links", {"provider": handle.provider_name, "data": data,
                                      "links_timeout_ms": 30_000}, timeout=40.0) or {}
        n = len(links.get("links") or [])
        return n > 0, f"{len(items)} titles; '{first['title']}': {n} link(s)"
    except Exception as e:
        return False, str(e)


def restore_missing_files():
    """Download again the installed plugins whose files are missing (after a
    backup restore, or a cleaned data folder). Background threads only."""
    installed = get_installed()
    missing = [k for k, v in installed.items() if not (plugins_dir() / str(v.get("file") or "")).is_file()]
    if not missing:
        return 0
    for url in {installed[k].get("repo_url") for k in missing if installed[k].get("repo_url")}:
        if not any(r["url"] == url for r in get_repositories()):
            try:
                add_repository(url)
            except Exception as e:
                logger.warning(f"CloudStream repository {url} not reachable: {e}")
    todo = [p for p in repository_plugins() if p["key"] in missing]
    done, failed = install_plugins(todo)
    for name, err in failed.items():
        logger.warning(f"CloudStream plugin {name} not restored: {err}")
    return len(done)
