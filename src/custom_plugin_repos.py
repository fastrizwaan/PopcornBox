"""
Repositories of custom Python plugins, installed from a manifest URL.

A repository is a manifest.json next to its .py plugin files:

    {
      "type": "popcornbox-python",
      "name": "My Plugins",
      "version": "1.2.0",
      "description": "Indian and Pakistani sites",
      "plugins": [
        {"id": "custom.example_site", "name": "Example Site", "filename": "example_site.py",
         "version": "1.3.0", "sha256": "<hex of the file>",
         "capabilities": ["stream", "catalog"], "media_types": ["movie", "series"],
         "minAppVersion": "3.3", "description": "..."}
      ]
    }

"filename" is resolved against the manifest's URL (or may be a full URL).
"sha256" is optional; when given, the downloaded file must match it.

Installed files live in <custom_plugins>/repos/<slug>/, apart from the user's
own drop-in files, and are run like any other custom plugin (sandboxed by
custom_plugins.run_plugin_action). The list of repositories is the
"custom_plugin_repositories" setting.

Updates are never installed by themselves: check_repository / the periodic
check only record what changed, and update_repository applies it when the user
asks.
"""

from gettext import gettext as _, ngettext
import hashlib
import json
import logging
import os
import re
import shutil
import ssl
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import database

logger = logging.getLogger("PopcornBox.CustomPluginRepos")

SETTING_KEY = "custom_plugin_repositories"
MANIFEST_TYPE = "popcornbox-python"
MAX_MANIFEST_BYTES = 1 * 1024 * 1024
CHECK_INTERVAL_SECONDS = 6 * 60 * 60

_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.py$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LOCK = threading.RLock()


class RepositoryError(Exception):
    """A manifest or plugin file that cannot be installed; the message is for the user."""


# --- Stored records -------------------------------------------------------

def get_repositories() -> list:
    value = database.get_setting(SETTING_KEY, [])
    return [r for r in value if isinstance(r, dict) and r.get("url")] if isinstance(value, list) else []


def get_repository(url: str):
    return next((r for r in get_repositories() if r.get("url") == url), None)


def _save_record(record: dict):
    repos = [r for r in get_repositories() if r.get("url") != record["url"]]
    repos.append(record)
    database.set_setting(SETTING_KEY, repos)


def _drop_record(url: str):
    database.set_setting(SETTING_KEY, [r for r in get_repositories() if r.get("url") != url])


def _repos_root() -> Path:
    from . import custom_plugins
    return custom_plugins.get_custom_plugins_dir() / custom_plugins.REPOS_DIRNAME


def repository_dir(record: dict) -> Path:
    return _repos_root() / record["slug"]


def _slug_for(url: str, name: str = "") -> str:
    """Folder name of a repository: its name (or URL host) plus a URL hash."""
    words = re.sub(r"[^a-z0-9]+", "-", str(name or urllib.parse.urlparse(url).netloc).lower())
    words = words.strip("-")[:40].strip("-") or "repo"
    return f"{words}-{hashlib.sha1(url.encode('utf-8')).hexdigest()[:8]}"


# --- Fetching -------------------------------------------------------------

def normalize_url(raw_url: str) -> str:
    """A manifest URL from what the user typed: a manifest link, a folder, a
    GitHub repository or blob page, a file:// URL or a local path."""
    url = str(raw_url or "").strip()
    if not url:
        raise RepositoryError("Enter the URL of a plugin repository's manifest.json.")
    if url.startswith(("/", "~")):
        url = Path(os.path.expanduser(url)).resolve().as_uri()
    gh = re.match(r"^https?://github\.com/([^/]+)/([^/#?]+?)(?:\.git)?/?$", url)
    if gh:
        return f"https://raw.githubusercontent.com/{gh.group(1)}/{gh.group(2)}/refs/heads/main/manifest.json"
    blob = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/(?:blob|raw)/(.+)$", url)
    if blob:
        url = f"https://raw.githubusercontent.com/{blob.group(1)}/{blob.group(2)}/{blob.group(3)}"
    if "://" not in url:
        url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http", "file"):
        raise RepositoryError("Use an https://, http:// or file:// URL.")
    if not parsed.path.endswith(".json"):
        url = urllib.parse.urlunparse(parsed._replace(path=parsed.path.rstrip("/") + "/manifest.json"))
    return url


def _fetch(url: str, limit: int, timeout: float = 20.0) -> bytes:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "file":
        path = Path(urllib.request.url2pathname(parsed.path))
        if not path.is_file():
            raise RepositoryError(f"File not found: {path}")
        if path.stat().st_size > limit:
            raise RepositoryError(f"{path.name} is larger than {limit // 1024} KB")
        return path.read_bytes()
    if parsed.scheme not in ("https", "http"):
        raise RepositoryError(f"Unsupported URL: {url}")
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) PopcornBox",
        "Accept": "*/*",
        "Cache-Control": "no-cache",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
            data = resp.read(limit + 1)
    except Exception as e:
        raise RepositoryError(f"Download failed ({url}): {e}")
    if len(data) > limit:
        raise RepositoryError(f"{url} is larger than {limit // 1024} KB")
    return data


def _app_version() -> str:
    return str(getattr(sys.modules.get("__main__"), "VERSION", "") or "")


def _version_key(value) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", str(value or "")))


def is_newer(candidate, current) -> bool:
    return _version_key(candidate) > _version_key(current)


def _parse_manifest(raw: bytes, url: str) -> dict:
    try:
        manifest = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise RepositoryError(f"The manifest is not valid JSON: {e}")
    if not isinstance(manifest, dict):
        raise RepositoryError("The manifest must be a JSON object.")

    entries = manifest.get("plugins")
    if entries is None:
        entries = manifest.get("scrapers")
    if not isinstance(entries, list) or not entries:
        raise RepositoryError("The manifest lists no plugins.")
    filenames = [str((e or {}).get("filename") or (e or {}).get("url") or "") for e in entries if isinstance(e, dict)]
    declared_type = str(manifest.get("type") or "").strip()
    if any(f.lower().endswith((".js", ".mjs")) for f in filenames) or (declared_type and declared_type != MANIFEST_TYPE):
        if any(f.lower().endswith((".js", ".mjs")) for f in filenames):
            raise RepositoryError(
                "This is a Nuvio (JavaScript) plugin repository. Add it on the Plugins page instead."
            )
        raise RepositoryError(f"Unsupported repository type '{declared_type}' (expected '{MANIFEST_TYPE}').")

    app_version = _app_version()
    plugins, seen_ids, seen_files, skipped = [], set(), set(), []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        pid = str(entry.get("id") or "").strip()
        ref = str(entry.get("filename") or entry.get("url") or "").strip()
        if not pid or not ref:
            raise RepositoryError("Every plugin in the manifest needs an \"id\" and a \"filename\".")
        filename = os.path.basename(urllib.parse.urlparse(ref).path)
        if not _SAFE_FILENAME_RE.match(filename) or filename.startswith("_"):
            raise RepositoryError(f"Plugin '{pid}' has an unusable file name: {ref}")
        if pid in seen_ids or filename in seen_files:
            raise RepositoryError(f"The manifest lists '{pid}' ({filename}) twice.")
        sha = str(entry.get("sha256") or "").strip().lower()
        if sha and not _SHA256_RE.match(sha):
            raise RepositoryError(f"Plugin '{pid}' has an invalid sha256.")
        min_app = str(entry.get("minAppVersion") or entry.get("min_app_version") or "").strip()
        if min_app and app_version and _version_key(app_version) < _version_key(min_app):
            skipped.append(_("{name} (needs PopcornBox {version})").format(name=entry.get("name") or pid, version=min_app))
            continue
        if entry.get("enabled") is False:
            continue
        seen_ids.add(pid)
        seen_files.add(filename)
        plugins.append({
            "id": pid,
            "name": str(entry.get("name") or pid),
            "filename": filename,
            "source": urllib.parse.urljoin(url, ref),
            "version": str(entry.get("version") or "1.0.0"),
            "sha256": sha,
            "description": str(entry.get("description") or ""),
            "capabilities": [str(c) for c in (entry.get("capabilities") or []) if c],
            "media_types": [str(t) for t in (entry.get("media_types") or entry.get("supportedTypes") or []) if t],
        })
    if not plugins:
        raise RepositoryError("None of this repository's plugins work with this version of PopcornBox."
                              + (f" Skipped: {', '.join(skipped)}" if skipped else ""))
    return {
        "url": url,
        "name": str(manifest.get("name") or urllib.parse.urlparse(url).netloc or "Plugin repository"),
        "version": str(manifest.get("version") or ""),
        "description": str(manifest.get("description") or ""),
        "author": str(manifest.get("author") or ""),
        "plugins": plugins,
        "skipped": skipped,
    }


def fetch_manifest(raw_url: str) -> dict:
    """Download and validate a repository manifest (no plugin files)."""
    url = normalize_url(raw_url)
    return _parse_manifest(_fetch(url, MAX_MANIFEST_BYTES), url)


def _download_plugins(manifest: dict) -> dict:
    """{filename: source bytes} for every plugin, all checked, or RepositoryError."""
    from . import custom_plugins
    def download(plugin):
        # One slow answer must not cost the whole repository.
        for wait in (0.5, 2.0, None):
            try:
                return _fetch(plugin["source"], custom_plugins.MAX_PLUGIN_FILE_BYTES)
            except RepositoryError:
                if wait is None or urllib.parse.urlparse(plugin["source"]).scheme == "file":
                    raise
                time.sleep(wait)

    files = {}
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="PluginDownload") as pool:
        downloads = list(pool.map(download, manifest["plugins"]))
    for plugin, data in zip(manifest["plugins"], downloads):
        digest = hashlib.sha256(data).hexdigest()
        if plugin["sha256"] and digest != plugin["sha256"]:
            raise RepositoryError(
                f"{plugin['filename']} does not match the manifest's sha256; nothing was installed."
            )
        try:
            compile(data.decode("utf-8"), plugin["filename"], "exec")
        except (UnicodeDecodeError, SyntaxError, ValueError) as e:
            raise RepositoryError(f"{plugin['filename']} is not a valid Python plugin: {e}")
        plugin["installed_sha256"] = digest
        files[plugin["filename"]] = data
    return files


def _write_repo_dir(slug: str, files: dict):
    """Replace repos/<slug>/ with exactly `files`, all at once."""
    root = _repos_root()
    root.mkdir(parents=True, exist_ok=True)
    target = root / slug
    staging = Path(tempfile.mkdtemp(prefix=f".{slug}-new-", dir=root))
    try:
        for filename, data in files.items():
            (staging / filename).write_bytes(data)
        old = None
        if target.exists():
            old = root / f".{slug}-old-{int(time.time() * 1000)}"
            os.replace(target, old)
        os.replace(staging, target)
        if old is not None:
            shutil.rmtree(old, ignore_errors=True)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _choose(manifest: dict, plugin_ids=None, excluded=()) -> dict:
    """The manifest with only the plugins the user wants: those in
    `plugin_ids`, or without a choice all but the ones left out before. The
    left-out ids are kept in "excluded", so an update does not install them."""
    listed = {p["id"] for p in manifest["plugins"]}
    if plugin_ids is None:
        left_out = set(excluded)
    else:
        left_out = (set(excluded) | listed) - set(plugin_ids)
        if not listed - left_out:
            raise RepositoryError(_("Select at least one plugin."))
    return dict(manifest, excluded=sorted(left_out),
                plugins=[p for p in manifest["plugins"] if p["id"] not in left_out])


def _record_from(manifest: dict, slug: str) -> dict:
    return {
        "url": manifest["url"],
        "slug": slug,
        "name": manifest["name"],
        "version": manifest["version"],
        "description": manifest["description"],
        "author": manifest["author"],
        "installed": {
            p["id"]: {"name": p["name"], "filename": p["filename"], "version": p["version"],
                      "sha256": p.get("installed_sha256", "")}
            for p in manifest["plugins"]
        },
        "excluded": list(manifest.get("excluded") or []),
        "installed_at": time.time(),
        "last_checked": time.time(),
        "updates": [],
        "error": None,
    }


def _reload_plugins():
    from . import custom_plugins
    custom_plugins.load_all_custom_scrapers(force_reload=True)
    database.clear_all_cached_streams_async()


# --- Public operations ----------------------------------------------------

def install_repository(raw_url: str, plugin_ids=None) -> tuple:
    """Install a repository's plugins: those in `plugin_ids`, or all of them.
    Returns (ok, message)."""
    try:
        url = normalize_url(raw_url)
        with _LOCK:
            if get_repository(url):
                return False, _("This repository is already installed.")
            manifest = _choose(_parse_manifest(_fetch(url, MAX_MANIFEST_BYTES), url), plugin_ids)
            files = _download_plugins(manifest)
            slug = _slug_for(url, manifest["name"])
            _write_repo_dir(slug, files)
            _save_record(_record_from(manifest, slug))
        _reload_plugins()
    except RepositoryError as e:
        return False, str(e)
    except Exception as e:
        logger.error(f"Failed to install plugin repository {raw_url}: {e}", exc_info=True)
        return False, _("Could not install the repository: {error}").format(error=e)
    count = len(manifest["plugins"])
    msg = ngettext("Installed {name} ({n} plugin)", "Installed {name} ({n} plugins)", count).format(
            name=manifest["name"], n=count)
    if manifest["skipped"]:
        msg += _("; skipped {n}").format(n=len(manifest["skipped"]))
    return True, msg


def _changes(record: dict, manifest: dict) -> list:
    """What an update would change: [{"id", "name", "kind", "from", "to"}]."""
    installed = record.get("installed") or {}
    changes = []
    for p in manifest["plugins"]:
        old = installed.get(p["id"])
        if old is None:
            changes.append({"id": p["id"], "name": p["name"], "kind": "new", "from": "", "to": p["version"]})
        elif (p["version"] != old.get("version")
              or (p["sha256"] and p["sha256"] != old.get("sha256"))
              or p["filename"] != old.get("filename")):
            changes.append({"id": p["id"], "name": p["name"], "kind": "update",
                            "from": old.get("version", ""), "to": p["version"]})
    listed = {p["id"] for p in manifest["plugins"]}
    for pid, old in installed.items():
        if pid not in listed:
            changes.append({"id": pid, "name": old.get("name") or pid, "kind": "removed",
                            "from": old.get("version", ""), "to": ""})
    return changes


def check_repository(url: str) -> tuple:
    """Fetch a repository's manifest and record what an update would change,
    without installing anything. Returns (ok, changes or error message)."""
    with _LOCK:
        record = get_repository(url)
        if not record:
            return False, _("Repository not installed.")
        try:
            manifest = _parse_manifest(_fetch(url, MAX_MANIFEST_BYTES), url)
        except RepositoryError as e:
            record = dict(record, error=str(e), last_checked=time.time())
            _save_record(record)
            return False, str(e)
        manifest = _choose(manifest, excluded=record.get("excluded") or ())
        changes = _changes(record, manifest)
        missing = [p for p, info in (record.get("installed") or {}).items()
                   if not (repository_dir(record) / info.get("filename", "")).is_file()]
        for pid in missing:
            if not any(c["id"] == pid for c in changes):
                info = record["installed"][pid]
                changes.append({"id": pid, "name": info.get("name") or pid, "kind": "missing",
                                "from": "", "to": info.get("version", "")})
        record = dict(record, updates=changes, error=None, last_checked=time.time(),
                      available_version=manifest["version"])
        _save_record(record)
        return True, changes


def update_repository(url: str, plugin_ids=None) -> tuple:
    """Install a repository's current manifest over the installed copy (the
    user asked for it). Plugins dropped from the manifest are removed.
    `plugin_ids` changes which plugins are installed; without it, plugins the
    user left out before stay out."""
    try:
        with _LOCK:
            record = get_repository(url)
            if not record:
                return False, _("Repository not installed.")
            manifest = _choose(_parse_manifest(_fetch(url, MAX_MANIFEST_BYTES), url), plugin_ids,
                               record.get("excluded") or ())
            changes = _changes(record, manifest)
            files = _download_plugins(manifest)
            _write_repo_dir(record["slug"], files)
            new_record = _record_from(manifest, record["slug"])
            new_record["installed_at"] = record.get("installed_at", new_record["installed_at"])
            _save_record(new_record)
        _reload_plugins()
    except RepositoryError as e:
        return False, str(e)
    except Exception as e:
        logger.error(f"Failed to update plugin repository {url}: {e}", exc_info=True)
        return False, _("Could not update the repository: {error}").format(error=e)
    if not changes:
        return True, _("{name} is up to date").format(name=manifest["name"])
    return True, ngettext(
        "Updated {name} ({n} change)", "Updated {name} ({n} changes)", len(changes)).format(
            name=manifest["name"], n=len(changes))


def remove_repository(url: str) -> tuple:
    with _LOCK:
        record = get_repository(url)
        if not record:
            return False, _("Repository not installed.")
        if record.get("slug"):
            shutil.rmtree(repository_dir(record), ignore_errors=True)
        _drop_record(url)
    _reload_plugins()
    return True, _("Removed {name}").format(name=record.get("name") or url)


def is_check_due(record: dict, now: float = None) -> bool:
    try:
        last = float(record.get("last_checked") or 0)
    except (TypeError, ValueError):
        last = 0.0
    return (now or time.time()) - last >= CHECK_INTERVAL_SECONDS


def check_due_repositories(is_cancelled=None) -> int:
    """Check repositories not checked for 6 h. Returns how many have changes."""
    from . import custom_plugins
    if not custom_plugins.is_custom_plugins_enabled():
        return 0
    with_changes = 0
    for record in get_repositories():
        if is_cancelled and is_cancelled():
            break
        if not is_check_due(record):
            continue
        ok, changes = check_repository(record["url"])
        if ok and changes:
            with_changes += 1
    return with_changes


def restore_missing_files() -> int:
    """Download the installed versions' files of repositories whose folder is
    missing (e.g. after restoring a backup on a new machine). Installs the
    manifest's current plugins; returns how many repositories were restored."""
    restored = 0
    for record in get_repositories():
        folder = repository_dir(record) if record.get("slug") else None
        if folder is not None and folder.is_dir() and any(folder.glob("*.py")):
            continue
        if not record.get("slug"):
            record = dict(record, slug=_slug_for(record["url"], record.get("name", "")))
            _save_record(record)
        ok, msg = update_repository(record["url"])
        if ok:
            restored += 1
        else:
            logger.warning(f"Could not restore plugin repository {record['url']}: {msg}")
    return restored
