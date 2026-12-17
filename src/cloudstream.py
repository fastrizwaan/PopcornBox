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
sidecar, the CloudStream bridge (cloudstream-bridge/, built on Devuz's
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
import io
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
import zipfile
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from . import database

logger = logging.getLogger("PopcornBox.CloudStream")

ID_PREFIX = "cloudstream."
CATALOG_SEARCH_ID = "__search__"

SETTING_ENABLED = "cloudstream_enabled"
SETTING_REPOS = "cloudstream_repositories"
SETTING_INSTALLED = "cloudstream_installed"
SETTING_TITLE_MATCH = "cloudstream_title_match"
SETTING_AUTO_UPDATE = "cloudstream_auto_update"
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

USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

NSFW_WORDS = ("nsfw", "18+", "adult", "hentai", "xxx", "porn", "erotic", "jav", "ecchi")


# --- settings -------------------------------------------------------------

def is_enabled() -> bool:
    return bool(database.get_setting(SETTING_ENABLED, True))


def set_enabled(enabled: bool):
    database.set_setting(SETTING_ENABLED, bool(enabled))
    database.clear_all_cached_streams_async()
    if not enabled:
        shutdown_bridge()


def is_title_match_enabled() -> bool:
    return bool(database.get_setting(SETTING_TITLE_MATCH, False))


def set_title_match_enabled(enabled: bool):
    database.set_setting(SETTING_TITLE_MATCH, bool(enabled))
    database.clear_all_cached_streams_async()


def is_auto_update_enabled() -> bool:
    return bool(database.get_setting(SETTING_AUTO_UPDATE, True))


def set_auto_update_enabled(enabled: bool):
    database.set_setting(SETTING_AUTO_UPDATE, bool(enabled))


def get_repositories() -> list:
    value = database.get_setting(SETTING_REPOS, [])
    return [dict(r) for r in value if isinstance(r, dict) and r.get("url")] if isinstance(value, list) else []


def _save_repositories(repos):
    database.set_setting(SETTING_REPOS, list(repos))


def get_installed() -> dict:
    value = database.get_setting(SETTING_INSTALLED, {})
    return {k: dict(v) for k, v in value.items() if isinstance(v, dict)} if isinstance(value, dict) else {}


def _save_installed(installed):
    database.set_setting(SETTING_INSTALLED, dict(installed))


# --- paths ----------------------------------------------------------------

def data_dir() -> Path:
    path = Path(database.BASE_DIR) / "cloudstream"
    path.mkdir(parents=True, exist_ok=True)
    return path


def packages_dir() -> Path:
    path = data_dir() / "packages"
    path.mkdir(parents=True, exist_ok=True)
    return path


def plugins_dir() -> Path:
    path = data_dir() / "plugins"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _providers_cache_file() -> Path:
    return data_dir() / "providers.json"


def safe_file_name(name: str) -> str:
    text = unicodedata.normalize("NFKD", str(name or "").replace("ı", "i"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z0-9._-]", "_", text).strip("._") or "plugin"


def _bridge_lib_dir():
    candidates = [
        os.environ.get("POPCORNBOX_CS_BRIDGE_LIB", ""),
        "/app/share/popcorn-box/cloudstream-bridge/lib",
        str(Path(__file__).resolve().parent.parent / "cloudstream-bridge" / "build" / "install"
            / "popcornbox-cloudstream-bridge" / "lib"),
    ]
    for c in candidates:
        if c and os.path.isdir(c) and any(n.endswith(".jar") for n in os.listdir(c)):
            return c
    return None


def _java_binary():
    # The Flatpak ships a trimmed Java 21 beside the bridge (cloudstream-bridge/build-dist.sh).
    candidates = [os.environ.get("POPCORNBOX_JAVA", ""), "/app/share/popcorn-box/cloudstream-bridge/jre/bin/java",
                  "/app/jre/bin/java"]
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidates.append(os.path.join(java_home, "bin", "java"))
    candidates.append(shutil.which("java") or "")
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def runtime_status() -> tuple:
    """(available, message): whether the Java runtime and the bridge are installed."""
    if not _java_binary():
        return False, "Java runtime not found"
    if not _bridge_lib_dir():
        return False, "CloudStream bridge not installed"
    return True, "ready"


# --- repository URLs ------------------------------------------------------

def _http_get(url, limit=MAX_LIST_BYTES, timeout=20.0) -> bytes:
    from .net_utils import _create_ssl_context
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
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


def _jsdelivr_mirror(url):
    """raw.githubusercontent.com is blocked by some ISPs; jsDelivr serves the same files."""
    m = re.match(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/(?:refs/heads/)?([^/]+)/(.+)$", str(url or ""))
    if not m:
        return None
    user, repo, branch, path = m.groups()
    return f"https://cdn.jsdelivr.net/gh/{user}/{repo}@{branch}/{path}"


def _resolve_redirect(url, timeout=10.0):
    from .net_utils import _create_ssl_context
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=_create_ssl_context()) as resp:
        return resp.geturl()


def repository_candidates(raw: str) -> list:
    """URLs to try, in order, for what the user pasted: a GitHub/Codeberg
    repository page, a repo.json / plugins.json URL, a cloudstreamrepo://
    link or a cutt.ly short code (CloudStream's "repository shortcode")."""
    value = str(raw or "").strip()
    if not value:
        raise ValueError("Enter a repository URL")
    if value.lower().startswith("cloudstreamrepo://"):
        value = value[len("cloudstreamrepo://"):].strip()
    for prefix in ("https://cs.repo/?", "http://cs.repo/?"):
        if value.startswith(prefix):
            value = value[len(prefix):].strip()
    if value.startswith("/") or value.lower().startswith("file:"):
        # A repository on disk (a plugin repository you build yourself).
        url = value if value.lower().startswith("file:") else Path(value).resolve().as_uri()
        if os.path.isdir(urllib.request.url2pathname(urllib.parse.urlsplit(url).path)):
            return [url.rstrip("/") + "/repo.json", url.rstrip("/") + "/plugins.json"]
        return [url]
    if re.fullmatch(r"!?[A-Za-z0-9_-]+", value):
        code = value.lstrip("!")
        short = f"https://py.md/{code}" if value.startswith("!") else f"https://cutt.ly/{code}"
        try:
            value = _resolve_redirect(short)
        except Exception as e:
            raise ValueError(f"Could not open the short code {code}: {e}")
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    value = value.split("#", 1)[0].strip()

    gh = re.match(r"^https?://(?:www\.)?github\.com/([^/]+)/([^/?#]+?)(?:\.git)?(?:/(.*))?$", value, re.I)
    if gh:
        owner, repo, rest = gh.group(1), gh.group(2), (gh.group(3) or "").strip("/")
        parts = rest.split("/") if rest else []
        if len(parts) >= 3 and parts[0] in ("blob", "raw"):
            return [f"https://raw.githubusercontent.com/{owner}/{repo}/{parts[1]}/{'/'.join(parts[2:])}"]
        raw_base = f"https://raw.githubusercontent.com/{owner}/{repo}"
        if len(parts) >= 2 and parts[0] == "tree":
            return [f"{raw_base}/{parts[1]}/repo.json", f"{raw_base}/{parts[1]}/plugins.json"]
        return [f"{raw_base}/builds/repo.json", f"{raw_base}/master/repo.json",
                f"{raw_base}/main/repo.json", f"{raw_base}/builds/plugins.json"]
    fj = re.match(r"^https?://(?:www\.)?(codeberg\.org|codefloe\.com)/([^/]+)/([^/?#]+?)(?:\.git)?/?$", value, re.I)
    if fj:
        host, owner, repo = fj.groups()
        raw_base = f"https://{host}/{owner}/{repo}/raw/branch"
        return [f"{raw_base}/builds/repo.json", f"{raw_base}/main/repo.json",
                f"{raw_base}/master/repo.json", f"{raw_base}/builds/plugins.json"]
    raw_gh = re.match(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/refs/heads/(.+)$", value)
    if raw_gh:
        value = f"https://raw.githubusercontent.com/{raw_gh.group(1)}/{raw_gh.group(2)}/{raw_gh.group(3)}"
    last = value.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    if "." not in last:
        return [value.rstrip("/") + "/repo.json", value.rstrip("/") + "/plugins.json"]
    return [value]


def _resolve(base, candidate):
    return urllib.parse.urljoin(base, str(candidate or "").strip())


def parse_file_hash(value):
    """"sha256-<hex>" or a bare 64-digit hex string -> hex, else None."""
    text = str(value or "").strip().lower()
    if text.startswith("sha256-"):
        text = text[len("sha256-"):]
    return text if re.fullmatch(r"[0-9a-f]{64}", text) else None


def parse_plugin_list(list_url, payload, repo_url):
    data = json.loads(payload)
    if not isinstance(data, list):
        raise ValueError("plugins.json is not a list")
    plugins = []
    for item in data:
        if not isinstance(item, dict):
            continue
        internal = str(item.get("internalName") or "").strip()
        package = str(item.get("url") or "").strip()
        if not internal or not package:
            continue
        version = item.get("version")
        status = item.get("status")
        plugins.append({
            "internal_name": internal,
            "name": str(item.get("name") or internal).strip() or internal,
            "url": _resolve(list_url, package),
            "version": version if isinstance(version, int) and version >= 0 else 0,
            "status": status if isinstance(status, int) else 1,
            "description": str(item.get("description") or "").strip(),
            "language": str(item.get("language") or "").strip().lower(),
            "tv_types": [str(t) for t in (item.get("tvTypes") or []) if str(t).strip()],
            "authors": [str(a) for a in (item.get("authors") or []) if str(a).strip()],
            "icon_url": _resolve(list_url, item["iconUrl"]) if item.get("iconUrl") else "",
            "file_size": item.get("fileSize") if isinstance(item.get("fileSize"), int) else None,
            "sha256": parse_file_hash(item.get("fileHash") or item.get("sha256")),
            # Cross-platform builds publish a plain JVM jar beside the .cs3: preferred, nothing to convert.
            "jar_url": _resolve(list_url, str(item["jarUrl"]).strip()) if item.get("jarUrl") else "",
            "jar_sha256": parse_file_hash(item.get("jarHash")),
            "repo_url": repo_url,
        })
    return plugins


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
        return {
            "url": url,
            "name": name,
            "description": desc,
            "icon_url": icon,
            "plugin_lists": lists,
            "plugins": sorted(merged.values(), key=lambda p: p["name"].casefold()),
            "fetched_at": time.time(),
            "error": "; ".join(list_errors) or None,
        }
    raise ValueError(errors[-1] if errors else "Not a CloudStream repository")


def add_repository(raw: str) -> dict:
    repo = fetch_repository(raw)
    repos = [r for r in get_repositories() if r.get("url") != repo["url"]]
    repos.append(repo)
    _save_repositories(repos)
    return repo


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


def plugin_key(repo_url, internal_name) -> str:
    return f"{repo_url}#{internal_name}"


def is_nsfw_plugin(plugin) -> bool:
    types = " ".join(str(t).lower() for t in (plugin.get("tv_types") or plugin.get("types") or []))
    if "nsfw" in types:
        return True
    name = str(plugin.get("name") or "").lower()
    return any(w in name for w in ("18+", "hentai", "porn", "xxx"))


# --- install / update / uninstall -----------------------------------------

_INSTALL_LOCK = threading.RLock()


def _inspect_package(data: bytes):
    """Basic safety checks on a downloaded .cs3/.jar (a zip)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > 20000:
                raise ValueError("too many entries")
            if sum(i.file_size for i in infos) > 400 * 1024 * 1024:
                raise ValueError("unpacks too large")
            names = {i.filename for i in infos}
            for n in names:
                if n.startswith(("/", "\\")) or ".." in n.replace("\\", "/").split("/"):
                    raise ValueError(f"bad entry {n}")
            if "manifest.json" not in names:
                raise ValueError("no manifest.json")
            manifest = json.loads(zf.read("manifest.json").decode("utf-8", errors="replace"))
            if not isinstance(manifest, dict) or not manifest.get("pluginClassName"):
                raise ValueError("manifest.json names no plugin class")
            return manifest
    except zipfile.BadZipFile:
        raise ValueError("not a plugin package (bad zip)")


# Plugins downloaded and converted at once. Converting a .cs3 holds the whole plugin in the
# bridge's memory (-Xmx1536m), so a few at a time, not a whole repository.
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
    return {
        "key": key,
        "internal_name": p["internal_name"],
        "name": p.get("name") or p["internal_name"],
        "version": int(p.get("version") or 0),
        "repo_url": p["repo_url"],
        "package_url": url,
        "screen_warnings": int(result.get("warning_count") or 0),
        "missing": gaps,
        "file": jar.name,
        "package": package.name,
        "description": p.get("description") or "",
        "language": p.get("language") or "",
        "tv_types": list(p.get("tv_types") or []),
        "installed_at": time.time(),
    }


def _is_dex(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return "classes.dex" in zf.namelist()
    except zipfile.BadZipFile:
        return False


def _file_owner(base):
    for key, info in get_installed().items():
        if info.get("file") == f"{base}.jar":
            return key
    return None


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
        if time.time() - float(repo.get("fetched_at") or 0) < REPO_REFRESH_INTERVAL:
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
        if custom_plugins.is_sandbox_available():
            # Plugin code sees no user files: only the CloudStream folder and the app.
            spawn = shutil.which("flatpak-spawn") or "flatpak-spawn"
            return [spawn, "--sandbox", "--watch-bus", "--directory=/",
                    f"--sandbox-expose-path={data_dir()}", *args]
        return args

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
                raise BridgeError(runtime_status()[1])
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
                raise BridgeError(f"could not start Java: {e}")
            finally:
                if log is not subprocess.DEVNULL:
                    log.close()
            threading.Thread(target=self._read_loop, args=(self._proc, generation),
                             daemon=True, name="CloudStreamBridgeReader").start()
        if not self._ready.wait(BRIDGE_START_TIMEOUT):
            self.stop()
            raise BridgeError("the CloudStream bridge did not start (see cloudstream/bridge.log)")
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
                        fut.set_exception(BridgeError(str(msg.get("error") or "bridge error")))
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
                fut.set_exception(BridgeError("the CloudStream bridge stopped"))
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
                raise BridgeError("the CloudStream bridge is not running")
            self._next_id += 1
            req_id = self._next_id
            self._pending[req_id] = fut
            try:
                proc.stdin.write(json.dumps({"id": req_id, "method": method, "params": params}) + "\n")
                proc.stdin.flush()
            except Exception as e:
                self._pending.pop(req_id, None)
                raise BridgeError(f"the CloudStream bridge stopped: {e}")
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
                fut.set_exception(BridgeError("the CloudStream bridge stopped"))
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


_BRIDGE = _Bridge()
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
    with _PROVIDERS_LOCK:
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
    _notify()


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

_SERIES_TYPES = {"TvSeries", "Anime", "OVA", "Cartoon", "AsianDrama", "Documentary"}
_MOVIE_TYPES = {"Movie", "AnimeMovie", "Torrent"}
_LIVE_TYPES = {"Live"}


def popcorn_type(cs_type, fallback="movie") -> str:
    t = str(cs_type or "")
    if t in ("Movie", "AnimeMovie", "Torrent"):
        return "movie"
    if t in _SERIES_TYPES:
        return "series"
    if t in _LIVE_TYPES:
        return "tv"
    return fallback


def _section_type(section_name, types):
    name = str(section_name or "").lower()
    if re.search(r"\b(movies?|films?)\b", name):
        return "movie"
    if re.search(r"\b(series|shows?|tv|seasons?|episodes?|dramas?|anime)\b", name):
        return "series"
    if types and types <= (_SERIES_TYPES | {"NSFW", "Others"}):
        return "series"
    if types and types <= _LIVE_TYPES:
        return "tv"
    if types and types <= {"Movie", "AnimeMovie", "Torrent", "NSFW", "Others"}:
        return "movie"
    # "Latest Updated", "Top Rated", "Ongoing"...: both kinds. Rows keep each card by its own type.
    return "movie_series"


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
        self.media_types = sorted(media) or ["movie", "series"]
        self.capabilities = ["stream", "catalog"]

    @property
    def lookup(self):
        # Streams for other sources' cards are matched by IMDb/TMDb id unless
        # the user allowed title matching.
        return "" if is_title_match_enabled() else "id"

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
                j = int(row.group(2))
                lists = lists[j:j + 1]
            raw = [item for lst in lists for item in lst.get("items") or []]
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

    def _card(self, it):
        url = str(it.get("url") or "").strip()
        title = str(it.get("name") or "").strip()
        if not url or not title:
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
        if ids:
            ids["type"] = "series" if loaded.get("kind") == "series" else "movie"
        return ids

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
            loaded = self.load(self.url_of(item, season, episode), timeout=min(20.0, budget / 2))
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
        return self._streams(loaded, result, season, episode)

    def _find_by_ids(self, item_id, media_type, title, year, tmdb_id, deadline=None):
        """This provider's page for a title known by IMDb/TMDb id, or None.

        The provider is searched by title; a result counts only when its page
        names the same IMDb or TMDb id. With title matching switched on, a
        page that names no id at all may also match by exact title and year.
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
        title_match = is_title_match_enabled()
        complete = True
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
            if title_match and year and loaded_year and loaded_year == str(year)[:4]:
                found = loaded
                break
        if found or complete:
            _lookup_cache_put(cache_key, found)
        return found or None

    def _streams(self, loaded, result, season, episode):
        title = _clean_title(loaded.get("name")) or loaded.get("name") or ""
        tag = f" S{int(season):02d}E{int(episode):02d}" if season is not None and episode is not None else ""
        year = f" ({loaded['year']})" if loaded.get("year") and not tag else ""
        subtitles = []
        for sub in result.get("subtitles") or []:
            if sub.get("url"):
                subtitles.append({"url": sub["url"], "lang": sub.get("lang_tag") or sub.get("lang") or "und",
                                  "label": sub.get("lang") or ""})
        streams = []
        for link in result.get("links") or []:
            url = str(link.get("url") or "")
            kind = str(link.get("type") or "")
            if not url:
                continue
            q = _quality_label(link.get("quality"))
            label = str(link.get("name") or link.get("source") or "").strip()
            stream = {
                "name": f"{self.name} {label}".strip(),
                "title": f"{title}{year}{tag} {q}".strip() + (f" | {label}" if label else ""),
                "quality": q or None,
            }
            if kind == "MAGNET" or url.startswith("magnet:"):
                stream["magnet"] = url
                stream["url"] = url
            elif kind == "TORRENT":
                continue  # .torrent file links: PopcornBox streams magnets and info hashes
            else:
                stream["url"] = url
                stream["is_hls"] = kind == "M3U8" or ".m3u8" in url.split("?", 1)[0].lower()
                stream["is_dash"] = kind == "DASH"
                headers = {str(k): str(v) for k, v in (link.get("headers") or {}).items() if k and v is not None}
                if link.get("referer") and not any(k.lower() == "referer" for k in headers):
                    headers["Referer"] = link["referer"]
                if headers:
                    stream["headers"] = headers
                if link.get("relayed"):
                    _BRIDGE._relayed = True
                # Site links carry short-lived tokens: cache them for an hour at most.
                stream["has_expiring_credentials"] = True
            if subtitles:
                stream["subtitles"] = subtitles
            streams.append(stream)
        return streams

    def __repr__(self):
        return f"<CloudStreamScraper {self.id}>"


# --- AniList (anime pages) ---------------------------------------------------

ANILIST_URL = "https://graphql.anilist.co"
ANILIST_CACHE_SECONDS = 7 * 24 * 3600
_ANILIST = {}
_ANILIST_LOCK = threading.Lock()
_ANILIST_QUERY = """query ($id: Int, $mal: Int) {
  Media(id: $id, idMal: $mal, type: ANIME) {
    title { english romaji native }
    synonyms
    description(asHtml: false)
    bannerImage
    coverImage { extraLarge large }
    averageScore
    genres
    seasonYear
    startDate { year }
    trailer { id site }
  }
}"""


def _sync_id(loaded, *names):
    sync = loaded.get("sync") or {}
    for key, value in (sync.items() if isinstance(sync, dict) else []):
        if str(key).lower() in names and str(value).strip().isdigit():
            return int(str(value).strip())
    return None


def anilist_media(anilist_id=None, mal_id=None):
    """AniList's entry by AniList or MyAnimeList id (cached for a week), or None."""
    if not anilist_id and not mal_id:
        return None
    key = ("al", anilist_id) if anilist_id else ("mal", mal_id)
    with _ANILIST_LOCK:
        hit = _ANILIST.get(key)
        if hit and time.time() - hit[0] < ANILIST_CACHE_SECONDS:
            return hit[1]
    if database._is_testing():
        return None
    variables = {"id": anilist_id} if anilist_id else {"mal": mal_id}
    try:
        req = urllib.request.Request(
            ANILIST_URL, method="POST",
            data=json.dumps({"query": _ANILIST_QUERY, "variables": variables}).encode(),
            headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            media = (json.loads(resp.read(1_000_000)).get("data") or {}).get("Media")
    except Exception as e:
        logger.debug(f"AniList lookup failed for {key}: {e}")
        return None  # not remembered: may work next time
    with _ANILIST_LOCK:
        if len(_ANILIST) > 2000:
            _ANILIST.clear()
        _ANILIST[key] = (time.time(), media)
    return media


def _add_anilist(meta, loaded):
    """Fill what an anime page leaves out from AniList (as Stream Goat does): its English title (also
    used to find the title on TMDb), banner, cover, score, synopsis, genres and year."""
    media = anilist_media(_sync_id(loaded, "anilist"), _sync_id(loaded, "mal", "myanimelist"))
    if not isinstance(media, dict):
        return
    titles = media.get("title") or {}
    aliases = [t for t in (titles.get("english"), titles.get("romaji"), *(media.get("synonyms") or [])[:3])
               if isinstance(t, str) and t.strip() and t.strip() != meta.get("name")]
    if aliases:
        meta["aliases"] = list(dict.fromkeys(a.strip() for a in aliases))
    cover = (media.get("coverImage") or {})
    if not meta.get("poster"):
        meta["poster"] = cover.get("extraLarge") or cover.get("large") or ""
    if media.get("bannerImage") and (not meta.get("background") or meta["background"] == meta.get("poster")):
        meta["background"] = media["bannerImage"]
    if not meta.get("description") and media.get("description"):
        meta["description"] = re.sub(r"<[^>]+>", "", media["description"]).strip()
    if not meta.get("imdbRating") and media.get("averageScore"):
        meta["imdbRating"] = f"{media['averageScore'] / 10:.1f}"
    if not meta.get("genres") and media.get("genres"):
        meta["genres"] = list(media["genres"])
    if not meta.get("year"):
        year = media.get("seasonYear") or (media.get("startDate") or {}).get("year")
        meta["year"] = str(year or "")
    trailer = media.get("trailer") or {}
    if not meta.get("trailer") and trailer.get("site") == "youtube" and trailer.get("id"):
        meta["trailer"] = f"https://www.youtube.com/watch?v={trailer['id']}"


def _repo_name(url):
    for r in get_repositories():
        if r.get("url") == url:
            return r.get("name")
    return None


def _quality_label(q):
    try:
        q = int(q)
    except (TypeError, ValueError):
        return ""
    if q >= 2000:
        return "2160p"
    if q >= 1400:
        return "1440p"
    if q >= 1000:
        return "1080p"
    if q >= 700:
        return "720p"
    if q >= 460:
        return "480p"
    if q >= 300:
        return "360p"
    return "" if q <= 0 else f"{q}p"


def _clean_title(name):
    try:
        from .stream_matching import clean_media_title
        return clean_media_title(str(name or ""), "movie")[0] or str(name or "")
    except Exception:
        return str(name or "")


def _episodes(loaded):
    """Episodes with numbers: a missing season is 1, a missing episode number
    is the position in the list. Dubbed entries win over subbed duplicates
    only when no subbed one exists (CloudStream lists both for anime)."""
    out, seen = [], set()
    counters = {}
    eps = loaded.get("episodes") or []
    ordered = sorted(eps, key=lambda e: 0 if str(e.get("dub") or "") in ("", "None", "Subbed") else 1)
    for ep in ordered:
        if not isinstance(ep, dict) or not ep.get("data"):
            continue
        season = ep.get("season") if isinstance(ep.get("season"), int) else 1
        counters[season] = counters.get(season, 0) + 1
        number = ep.get("episode") if isinstance(ep.get("episode"), int) else counters[season]
        if (season, number) in seen:
            continue
        seen.add((season, number))
        out.append(dict(ep, season=season, episode=number))
    out.sort(key=lambda e: (e["season"], e["episode"]))
    return out


def _playable_data(loaded, season, episode):
    kind = loaded.get("kind")
    if kind in ("movie", "live"):
        return loaded.get("data")
    if kind == "torrent":
        return loaded.get("magnet") or loaded.get("torrent")
    if kind == "series":
        eps = _episodes(loaded)
        if not eps:
            return None
        if season is None or episode is None:
            return eps[0]["data"] if len(eps) == 1 else None
        for ep in eps:
            if ep["season"] == int(season) and ep["episode"] == int(episode):
                return ep["data"]
        # One-season sites number episodes only: S1 is the whole list.
        seasons = {ep["season"] for ep in eps}
        if len(seasons) == 1 and int(season) == 1:
            for ep in eps:
                if ep["episode"] == int(episode):
                    return ep["data"]
    return None


# --- small caches ---------------------------------------------------------

_SEARCH_CACHE = {}
_SEARCH_CACHE_SECONDS = 300


def _cached_search(handle, query, page):
    """Provider search results, kept 5 minutes: the movie and the series
    search sections ask with the same query moments apart."""
    key = (handle.provider_name, query.casefold(), page)
    hit = _SEARCH_CACHE.get(key)
    if hit and time.time() - hit[0] < _SEARCH_CACHE_SECONDS:
        if isinstance(hit[1], Future):
            return hit[1].result(timeout=30.0)
        return hit[1]
    fut = Future()
    _SEARCH_CACHE[key] = (time.time(), fut)
    try:
        result = bridge_call("search", {"provider": handle.provider_name, "query": query, "page": page},
                             timeout=PROVIDER_TIMEOUT) or {}
        items = result.get("items") or []
    except Exception as e:
        _SEARCH_CACHE.pop(key, None)
        fut.set_exception(e)
        raise
    if len(_SEARCH_CACHE) > 300:
        _SEARCH_CACHE.clear()
    _SEARCH_CACHE[key] = (time.time(), items)
    fut.set_result(items)
    return items


_MAIN_CACHE = {}
_MAIN_LOCK = threading.Lock()


def _main_page(handle, section, page):
    """The lists one home section returns, shared: its rows ("0.0", "0.1"...) ask once."""
    key = (handle.provider_name, section, page)
    with _MAIN_LOCK:
        hit = _MAIN_CACHE.get(key)
        if hit and (isinstance(hit[1], Future) or time.time() - hit[0] < MAIN_PAGE_CACHE_SECONDS):
            pending = hit[1]
        else:
            pending = None
            fut = Future()
            _MAIN_CACHE[key] = (time.time(), fut)
    if pending is not None:
        return pending.result(timeout=PROVIDER_TIMEOUT + 5.0) if isinstance(pending, Future) else pending
    try:
        result = bridge_call("main_page", {"provider": handle.provider_name, "section": section, "page": page},
                             timeout=PROVIDER_TIMEOUT) or {}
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


def _remember_rows(provider_name, section, names):
    """Store a section's list names; when they change, the registry's catalogs change too."""
    names = [str(n) for n in names]
    if _row_names(provider_name).get(str(section), [""]) == names or (len(names) <= 1 and str(section) not in _row_names(provider_name)):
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
    with _LOAD_LOCK:
        if len(_LOAD_CACHE) > 500:
            _LOAD_CACHE.clear()
        _LOAD_CACHE[key] = (time.time(), loaded)
    return loaded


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
        sections = [s for s in handle.catalog_sections if not s.get("search_only")]
        items = handle.get_catalog_items(sections[0]["id"]) if sections else []
        if not items:
            return False, "The home page returned no titles"
        first = items[0]
        loaded = handle.load(handle.url_of(first["id"]))
        if not loaded:
            return False, f"{len(items)} titles, but '{first['title']}' did not open"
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
