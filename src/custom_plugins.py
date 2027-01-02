"""
Custom Drop-in Python Plugins Support for PopcornBox.
Provides a safe, decoupled architecture for loading user-supplied Python scrapers
from the local user directory without bundling proprietary or legal-risk scrapers
in the core application.
"""

from gettext import ngettext
import os
import re
import sys
import json
import logging
import inspect
import shutil
import subprocess
import threading
import urllib.parse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, TimeoutError

from . import database
# Used here, or reached as custom_plugins.<name> by other modules and tests.
from .custom_plugins_files import (  # noqa: F401
    README_CONTENT,
    REPOS_DIRNAME,
    _is_plugin_filename,
    MAX_PLUGIN_FILE_BYTES,
    _declared_plugin_id,
    _read_plugins_from_zip,
    _github_raw_url,
    _download_plugin_file,
)
from .custom_plugins_settings import (  # noqa: F401
    BaseCustomScraper,
    is_custom_plugins_enabled,
    set_custom_plugins_enabled,
    is_scraper_enabled,
    CAPABILITY_STREAM,
    CAPABILITY_CATALOG,
    ALL_CAPABILITIES,
    get_scraper_capabilities,
    _disabled_capabilities,
    is_capability_enabled,
    _set_disabled_capabilities,
    _scraper_serves,
)
from .app_paths import PKGDATADIR, appimage_dir

logger = logging.getLogger("PopcornBox.CustomPlugins")

_LOAD_LOCK = threading.Lock()
_LOADED_SCRAPERS = {}  # {scraper_id: scraper_instance}
_LOADED_MODULES = {}   # {filename: module}
_SCRAPERS_LOADED = False
_LOADED_BASE_DIR = None
_LOADED_COUNT = 0
_PRELOAD_INFLIGHT = False

RUNNER_FILENAME = "custom_plugins_runner.py"


_python_host = None
_python_host_version = ""


def set_python_host(run, version=""):
    """Where no second Python can be started (the Android app), plugin calls go
    to run(payload, timeout), which returns the runner's reply or raises
    TimeoutError. version: changes when the host does, for the probe cache."""
    global _python_host, _python_host_version
    _python_host, _python_host_version = run, str(version)


def get_runner_path() -> str:
    """Return the absolute path to the isolated custom_plugins_runner.py script."""
    module_dir = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(module_dir, RUNNER_FILENAME)
    if os.path.exists(candidate):
        return candidate

    alt_paths = [
        os.path.join(PKGDATADIR, "popcornbox", RUNNER_FILENAME),
        os.path.join("/usr/share/popcorn-box/popcornbox", RUNNER_FILENAME),
        os.path.join("/usr/local/share/popcorn-box/popcornbox", RUNNER_FILENAME),
        os.path.join(PKGDATADIR, "cine", RUNNER_FILENAME),
        os.path.join("/usr/share/popcorn-box/cine", RUNNER_FILENAME),
        os.path.join("/usr/local/share/popcorn-box/cine", RUNNER_FILENAME),
    ]
    for p in alt_paths:
        if os.path.exists(p):
            return p

    return candidate


# --- Sandboxed execution -------------------------------------------------
#
# Inside the Flatpak every plugin call runs under `flatpak-spawn --sandbox`:
# a fresh sandbox from the app's own runtime with network access but no view
# of the user's files, not even the app's data. It needs no extra Flatpak
# permission (it goes through the org.freedesktop.portal.Flatpak portal every
# app may use) and never touches the host. The plugin's source is sent on
# stdin, so no folder has to be shared with the sandbox.
#
# Outside the Flatpak (running from a source checkout) there is no such
# sandbox and the runner is a plain child process, as before.

_SANDBOX_LOCK = threading.Lock()
_SANDBOX_AVAILABLE = None  # None: not probed yet


def _in_flatpak() -> bool:
    return os.path.exists("/.flatpak-info")


def _sandbox_opted_out() -> bool:
    return os.environ.get("POPCORNBOX_PLUGIN_SANDBOX", "").strip() == "0"


# --- bwrap sandbox for the AppImage ----------------------------------------
#
# The AppImage has no Flatpak portal, so it builds the same kind of sandbox
# with bubblewrap: network access, the system's /usr and the AppImage itself
# read-only, and none of the user's files. The system's bwrap comes first:
# Ubuntu lets only its own copy create the namespaces. Where no bwrap works,
# custom and CloudStream plugins are off rather than run unsandboxed.

_BWRAP = None


def _bwrap_candidates() -> list:
    # The AppImage's PATH starts with a bwrap that always fails (for glycin);
    # it names the system's bwrap and its bundled one instead.
    shim_dir = os.path.join(appimage_dir() or "", "path") + os.sep
    out = []
    for c in (os.environ.get("POPCORNBOX_SYSTEM_BWRAP"), shutil.which("bwrap"), os.environ.get("POPCORNBOX_BWRAP")):
        if c and os.access(c, os.X_OK) and c not in out and not c.startswith(shim_dir):
            out.append(c)
    return out


def _bwrap_args(bwrap, expose=()) -> list:
    appdir = appimage_dir()
    args = [bwrap, "--unshare-all", "--share-net", "--die-with-parent", "--new-session",
            "--ro-bind", "/usr", "/usr"]
    for d in ("/bin", "/lib", "/lib64", "/sbin"):
        if os.path.islink(d):
            args += ["--symlink", os.readlink(d), d]
        elif os.path.isdir(d):
            args += ["--ro-bind", d, d]
    # /tmp first: the AppImage is usually mounted below it.
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--ro-bind", appdir, appdir]
    for p in ("/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf", "/etc/host.conf",
              "/etc/gai.conf", "/etc/localtime", "/run/systemd/resolve"):
        args += ["--ro-bind-try", p, p]
    for p in expose:
        args += ["--bind", str(p), str(p)]
    # Only /usr and the AppImage exist in here, so PATH names just those.
    return args + ["--setenv", "HOME", "/tmp", "--setenv", "PATH", f"{appdir}/path:/usr/bin:/bin", "--chdir", "/"]


def sandbox_prefix(expose=()) -> list:
    """The command prefix that starts a program in the plugin sandbox, or []
    when plugins don't run sandboxed. `expose` lists folders it may write."""
    if not is_sandbox_available():
        return []
    if _in_flatpak():
        spawn = shutil.which("flatpak-spawn") or "flatpak-spawn"
        return [spawn, "--sandbox", "--watch-bus", "--directory=/",
                *[f"--sandbox-expose-path={p}" for p in expose]]
    return _bwrap_args(_BWRAP, expose)


def sandbox_blocked() -> bool:
    """True in the AppImage when no sandbox can be made: plugins are then off."""
    return bool(appimage_dir()) and not _sandbox_opted_out() and not is_sandbox_available()


def is_sandbox_available() -> bool:
    """Whether plugin calls run in a sandbox (probed once): flatpak-spawn in
    the Flatpak, bwrap in the AppImage."""
    global _SANDBOX_AVAILABLE, _BWRAP
    if _sandbox_opted_out():
        return False
    with _SANDBOX_LOCK:
        if _SANDBOX_AVAILABLE is None:
            ok = False
            spawn = shutil.which("flatpak-spawn")
            if _in_flatpak() and spawn:
                try:
                    probe = subprocess.run(
                        [spawn, "--sandbox", "--directory=/", sys.executable or "python3", "-c", "pass"],
                        capture_output=True, timeout=15.0,
                    )
                    ok = probe.returncode == 0
                    if not ok:
                        logger.warning(f"Plugin sandbox unavailable: {probe.stderr.decode(errors='replace')[:200]}")
                except Exception as e:
                    logger.warning(f"Plugin sandbox unavailable: {e}")
            elif _in_flatpak():
                logger.warning("Plugin sandbox unavailable: flatpak-spawn not found")
            elif appimage_dir():
                for bwrap in _bwrap_candidates():
                    try:
                        probe = subprocess.run(
                            [*_bwrap_args(bwrap), sys.executable or "python3", "-c", "pass"],
                            capture_output=True, timeout=15.0,
                        )
                    except Exception as e:
                        logger.warning(f"Plugin sandbox: {bwrap} failed: {e}")
                        continue
                    if probe.returncode == 0:
                        ok, _BWRAP = True, bwrap
                        break
                    logger.warning(f"Plugin sandbox: {bwrap} failed: {probe.stderr.decode(errors='replace')[:200]}")
                if not ok:
                    logger.warning("Plugin sandbox unavailable: no working bwrap; custom and CloudStream plugins are off")
            _SANDBOX_AVAILABLE = ok
            if ok:
                logger.info("Custom plugins run in a sandbox (network only, no file access)")
        return _SANDBOX_AVAILABLE


def runner_command() -> list:
    """The command that starts one plugin runner."""
    python = sys.executable or "python3"
    runner = get_runner_path()
    if sandbox_blocked():
        raise PluginCallError("custom plugins are off: this system doesn't allow their sandbox (bubblewrap)")
    prefix = sandbox_prefix()
    if prefix and _in_flatpak():
        return [prefix[0], *[a for a in prefix[1:] if a != "--watch-bus"],
                "--env=PYTHONDONTWRITEBYTECODE=1", python, "-s", runner]
    if prefix:
        return [*prefix, "--setenv", "PYTHONDONTWRITEBYTECODE", "1", python, "-s", runner]
    return [python, "-s", runner]


class PluginCallError(Exception):
    """A plugin call that failed: crash, timeout, error reply or bad output."""


def _plugin_source(file_path: str) -> str:
    return Path(file_path).read_text(encoding="utf-8")


def run_plugin_action(file_path: str, action: str, class_name: str = None,
                      kwargs: dict = None, timeout: float = 25.0, label: str = ""):
    """Run one plugin action in a (sandboxed) runner and return its JSON reply.

    Raises PluginCallError on any failure. The runner also stops itself at the
    deadline, since a sandboxed process cannot always be killed from here."""
    label = label or os.path.basename(str(file_path))
    try:
        code = _plugin_source(file_path)
    except (OSError, UnicodeDecodeError) as e:
        raise PluginCallError(f"cannot read {label}: {e}")
    payload = {
        "action": action,
        "code": code,
        "filename": os.path.basename(str(file_path)),
        "class_name": class_name,
        "kwargs": kwargs or {},
        "deadline": max(1.0, float(timeout)),
    }
    if _python_host is not None:
        try:
            data = _python_host(payload, float(timeout))
        except TimeoutError:
            raise PluginCallError(f"{label} timed out after {timeout}s") from None
        except Exception as e:
            raise PluginCallError(f"{label}: {e}") from e
        return data
    proc = None
    try:
        proc = subprocess.Popen(
            runner_command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        # The runner's own watchdog fires at `timeout`; allow for sandbox startup.
        stdout, stderr = proc.communicate(json.dumps(payload), timeout=timeout + 2.0)
    except subprocess.TimeoutExpired:
        if proc:
            try:
                proc.kill()
                proc.communicate(timeout=1.0)
            except Exception:
                pass
        raise PluginCallError(f"{label} timed out after {timeout}s")
    except Exception as e:
        raise PluginCallError(f"{label} could not be started: {e}")

    try:
        data = json.loads(stdout) if stdout.strip() else None
    except json.JSONDecodeError:
        data = None
    if proc.returncode == 124:
        raise PluginCallError(f"{label} timed out after {timeout}s")
    if isinstance(data, dict) and data.get("success") is False and "error" in data:
        raise PluginCallError(f"{label}: {data['error']}")
    if proc.returncode != 0:
        raise PluginCallError(f"{label} exited with code {proc.returncode}: {(stderr or '')[-300:]}")
    if data is None and stdout.strip():
        raise PluginCallError(f"{label} returned invalid JSON")
    return data


class PluginHandle:
    """A custom plugin as seen by the app: its metadata, with methods that run
    the plugin in a separate (sandboxed) process. Plugin code never runs in
    the app's own process."""

    def __init__(self, meta: dict, file_path: Path, repo: dict = None):
        for key, value in meta.items():
            if key in ("methods", "class_name") or key.startswith("_"):
                continue
            try:
                setattr(self, key, value)
            except Exception:
                pass
        self.id = str(meta.get("id"))
        self._file_path = str(file_path)
        self._filename = Path(file_path).name
        self._class_name = meta.get("class_name")
        self._methods = set(meta.get("methods") or [])
        self._repo_url = (repo or {}).get("url")
        self._repo_name = (repo or {}).get("name")
        if "get_item_ids" in self._methods:
            self.get_item_ids = self._get_item_ids
        if "get_item_meta" in self._methods:
            self.get_item_meta = self._get_item_meta

    def _run(self, action, kwargs, timeout):
        return run_plugin_action(self._file_path, action, self._class_name, kwargs,
                                 timeout=timeout, label=f"plugin '{getattr(self, 'name', self.id)}'")

    def get_streams(self, imdb_id=None, media_type="movie", timeout=45.0, **kwargs):
        data = self._run("get_streams", {"imdb_id": imdb_id, "media_type": media_type, **kwargs}, timeout)
        return data if isinstance(data, list) else []

    def get_catalog_items(self, catalog_id=None, timeout=12.0, **kwargs):
        data = self._run("get_catalog_items", {"catalog_id": catalog_id, **kwargs}, timeout)
        return data if isinstance(data, list) else []

    def _get_item_ids(self, item_id, timeout=15.0):
        return self._run("get_item_ids", {"item_id": item_id}, timeout)

    def _get_item_meta(self, item_id, timeout=15.0):
        return self._run("get_item_meta", {"item_id": item_id}, timeout)

    def __repr__(self):
        return f"<PluginHandle {self.id} ({self._filename})>"


_test_plugins_dir = None


def get_custom_plugins_dir() -> Path:
    """Return the Path to the directory where user-supplied .py plugins live."""
    global _test_plugins_dir
    base = getattr(database, "BASE_DIR", None) or database.FLATPAK_DATA_DIR
    plugins_dir = Path(base) / "custom_plugins"
    if database._is_testing() and database._under_user_data(plugins_dir):
        # A suite that never re-pointed BASE_DIR must not import and run the
        # user's real scrapers (network calls, sibling helper modules): give
        # the process an empty plugins directory instead.
        if _test_plugins_dir is None:
            import tempfile
            _test_plugins_dir = Path(tempfile.mkdtemp(prefix="popcornbox-test-plugins-"))
        plugins_dir = _test_plugins_dir
    try:
        plugins_dir.mkdir(parents=True, exist_ok=True)
        readme = plugins_dir / "README.txt"
        # The app owns this file: keep it in step with the current contract.
        if not readme.exists() or readme.read_text(encoding="utf-8", errors="replace") != README_CONTENT:
            readme.write_text(README_CONTENT, encoding="utf-8")
    except Exception as e:
        logger.error(f"Failed to create custom plugins directory {plugins_dir}: {e}")
    return plugins_dir


def _supported_capabilities(scraper_id: str) -> list[str]:
    scraper = _LOADED_SCRAPERS.get(str(scraper_id))
    if scraper is None and is_cloudstream_id(scraper_id):
        scraper = next((s for s in _cloudstream_scrapers() if str(s.id) == str(scraper_id)), None)
    return get_scraper_capabilities(scraper) if scraper is not None else list(ALL_CAPABILITIES)


def toggle_capability(scraper_id: str, capability: str, enabled: bool) -> bool:
    """Enable or disable a scraper's stream or catalog role independently.

    Switching off the last capability a plugin supports disables the whole
    plugin instead (its capabilities are reset, so re-enabling the plugin
    brings every role back). Returns whether the plugin is still enabled.
    """
    if capability not in ALL_CAPABILITIES:
        raise ValueError(f"Unknown plugin capability: {capability}")
    disabled = set(_disabled_capabilities().get(str(scraper_id)) or [])
    if enabled:
        disabled.discard(capability)
    else:
        disabled.add(capability)

    supported = set(_supported_capabilities(scraper_id))
    if supported and supported <= disabled:
        _set_disabled_capabilities(scraper_id, set())
        toggle_scraper(scraper_id, False)
        return False

    _set_disabled_capabilities(scraper_id, disabled)
    if capability == CAPABILITY_STREAM:
        database.clear_all_cached_streams_async()
    return is_scraper_enabled(scraper_id)


def toggle_scraper(scraper_id: str, enabled: bool):
    """Enable or disable a specific custom scraper."""
    disabled = set(database.get_setting("disabled_custom_scrapers", []))
    if enabled:
        disabled.discard(str(scraper_id))
        # A plugin switched on with every role off would do nothing; restore them.
        supported = set(_supported_capabilities(scraper_id))
        if supported and supported <= set(_disabled_capabilities().get(str(scraper_id)) or []):
            _set_disabled_capabilities(scraper_id, set())
    else:
        disabled.add(str(scraper_id))
    database.set_setting("disabled_custom_scrapers", list(disabled))
    database.clear_all_cached_streams_async()


def _is_scrapers_cache_ready(cur_base_dir: str) -> bool:
    """Return True if scrapers for cur_base_dir are loaded and not externally cleared."""
    if not _SCRAPERS_LOADED or _LOADED_BASE_DIR != cur_base_dir:
        return False
    if _LOADED_COUNT > 0 and not _LOADED_SCRAPERS:
        return False
    return True


_LOADER_STATE_LOCK = threading.Lock()
_LOADER_THREAD = None
_LOADER_PENDING_FORCE = None  # None: no request queued; False: load; True: forced reload
_LOADER_CALLBACKS = []


_LOAD_LISTENERS = []


def add_load_listener(listener):
    """Call `listener(scrapers)` after every background (re)load, e.g. so the UI can
    rebuild catalog lists that were built before plugins finished loading."""
    if listener not in _LOAD_LISTENERS:
        _LOAD_LISTENERS.append(listener)


def _loader_worker():
    """Serve queued (re)load requests one at a time on the single loader thread."""
    global _LOADER_THREAD, _LOADER_PENDING_FORCE, _PRELOAD_INFLIGHT
    while True:
        with _LOADER_STATE_LOCK:
            force = _LOADER_PENDING_FORCE
            callbacks = list(_LOADER_CALLBACKS)
            _LOADER_PENDING_FORCE = None
            _LOADER_CALLBACKS.clear()
            if force is None:
                _LOADER_THREAD = None
                _PRELOAD_INFLIGHT = False
                return
        scrapers = []
        try:
            scrapers = load_all_custom_scrapers(force_reload=force)
            logger.info(f"Custom plugins {'reloaded' if force else 'loaded'}: {len(scrapers)} scraper(s)")
        except Exception as e:
            logger.warning(f"Background custom plugin {'reload' if force else 'load'} failed: {e}")
        for callback in callbacks + list(_LOAD_LISTENERS):
            try:
                callback(scrapers)
            except Exception as e:
                logger.debug(f"Custom plugin reload callback failed: {e}")


def reload_custom_scrapers_async(force: bool = True, callback=None):
    """
    (Re)load custom plugins on one dedicated background thread, never the
    caller's. Only one loader thread exists at a time: requests made while it
    runs are merged into a single follow-up pass (forced if any request was),
    and every callback runs on the loader thread after that pass with the
    loaded scrapers, so GTK callers must hop back with GLib.idle_add.
    """
    global _LOADER_THREAD, _LOADER_PENDING_FORCE, _PRELOAD_INFLIGHT
    with _LOADER_STATE_LOCK:
        _LOADER_PENDING_FORCE = bool(force) or bool(_LOADER_PENDING_FORCE)
        if callback is not None:
            _LOADER_CALLBACKS.append(callback)
        _PRELOAD_INFLIGHT = True
        if _LOADER_THREAD is not None:
            return
        _LOADER_THREAD = threading.Thread(target=_loader_worker, daemon=True, name="CustomPluginsLoader")
        _LOADER_THREAD.start()


def preload_custom_scrapers_async():
    """Preload custom scrapers on the background loader thread without blocking the UI."""
    cur_base_dir = str(getattr(database, "BASE_DIR", "") or "")
    if _is_scrapers_cache_ready(cur_base_dir) or _PRELOAD_INFLIGHT:
        return
    reload_custom_scrapers_async(force=False)


def wait_for_custom_scrapers(timeout: float = 30.0) -> list:
    """
    Return the loaded scrapers, letting the loader thread do any loading and
    waiting up to `timeout` for it. Background threads use this so plugin files
    are only ever probed and imported on the single loader thread.
    """
    cur_base_dir = str(getattr(database, "BASE_DIR", "") or "")
    if _is_scrapers_cache_ready(cur_base_dir):
        return list(_LOADED_SCRAPERS.values())
    done = threading.Event()
    reload_custom_scrapers_async(force=False, callback=lambda _scrapers: done.set())
    if not done.wait(timeout):
        logger.warning(f"Timed out after {timeout}s waiting for custom plugins to load")
    return list(_LOADED_SCRAPERS.values()) if _LOADED_BASE_DIR == cur_base_dir else []


def _get_scrapers_for_caller() -> list:
    """Return loaded scrapers; never block the GTK main thread on subprocess probes."""
    cur_base_dir = str(getattr(database, "BASE_DIR", "") or "")
    if _is_scrapers_cache_ready(cur_base_dir):
        return list(_LOADED_SCRAPERS.values())
    if database._is_testing():
        return load_all_custom_scrapers()
    if threading.current_thread() is threading.main_thread():
        preload_custom_scrapers_async()
        return list(_LOADED_SCRAPERS.values()) if _LOADED_BASE_DIR == cur_base_dir else []
    return wait_for_custom_scrapers()


# --- CloudStream providers ------------------------------------------------
#
# Every loaded CloudStream provider (cloudstream.py) is a scraper of this
# registry too: same catalog rows, search, route ids, stream ranking and
# switches. They are governed by the CloudStream switch, not by the custom
# plugins one, and never listed on the Custom page (get_all_custom_scrapers
# lists Python plugin files only).

def _cloudstream_scrapers() -> list:
    try:
        from . import cloudstream
        return cloudstream.get_scrapers()
    except Exception as e:
        logger.debug(f"CloudStream providers unavailable: {e}")
        return []


def is_cloudstream_id(scraper_id) -> bool:
    return str(scraper_id or "").startswith("cloudstream.")


def scrapers_enabled() -> bool:
    """Whether any registry source (Python plugins or CloudStream) may run."""
    return is_custom_plugins_enabled() or bool(_cloudstream_scrapers())


def _registry_scrapers() -> list:
    """Enabled sources' scrapers without blocking the GTK main thread."""
    files = _get_scrapers_for_caller() if is_custom_plugins_enabled() else []
    return list(files) + _cloudstream_scrapers()


def _lookup_scrapers() -> list:
    """Every scraper an id or route can name (Python plugins and CloudStream)."""
    return list(load_all_custom_scrapers()) + _cloudstream_scrapers()


def plugin_files(plugins_dir: Path = None) -> list:
    """[(path, repo)] of every plugin file: the user's own files in the plugins
    folder first (repo None), then each installed repository's files from
    repos/<slug>/ (repo = {"url", "name"}). A plugin id found twice keeps its
    first file, so a hand-placed copy overrides a repository's."""
    plugins_dir = plugins_dir or get_custom_plugins_dir()
    found = [(p, None) for p in sorted(plugins_dir.glob("*.py")) if _is_plugin_filename(p.name)]
    try:
        from . import custom_plugin_repos
        for repo in custom_plugin_repos.get_repositories():
            repo_dir = plugins_dir / REPOS_DIRNAME / str(repo.get("slug") or "")
            if not repo.get("slug") or not repo_dir.is_dir():
                continue
            info = {"url": repo.get("url"), "name": repo.get("name")}
            found.extend((p, info) for p in sorted(repo_dir.glob("*.py")) if _is_plugin_filename(p.name))
    except Exception as e:
        logger.warning(f"Could not list repository plugins: {e}")
    return found


# What the runner reported for each plugin file, kept between launches. Each
# probe starts a sandboxed Python; probing every plugin at every start made a
# burst of CPU that starved the window while Home was drawn. An entry is used
# only while the file's sha256 and the runner's own sha256 still match, so an
# edited or updated plugin, or a new app version, is probed again.
_PROBE_CACHE_NAME = "plugin_probe_cache.json"
_PROBE_CACHE_LOCK = threading.Lock()
_probe_cache = None
_probe_cache_dirty = False


def _probe_cache_path() -> Path:
    return get_custom_plugins_dir().parent / _PROBE_CACHE_NAME


def _runner_digest() -> str:
    import hashlib
    if _python_host is not None:
        return f"host {_python_host_version}"
    try:
        return hashlib.sha256((Path(__file__).parent / "custom_plugins_runner.py").read_bytes()).hexdigest()
    except OSError:
        return ""


def _load_probe_cache() -> dict:
    global _probe_cache
    with _PROBE_CACHE_LOCK:
        if _probe_cache is None:
            try:
                data = json.loads(_probe_cache_path().read_text(encoding="utf-8"))
                runner = _runner_digest()
                _probe_cache = {
                    k: v for k, v in (data.get("files") or {}).items()
                    if isinstance(v, dict) and runner and data.get("runner") == runner
                }
            except (OSError, ValueError, AttributeError):
                _probe_cache = {}
        return _probe_cache


def _save_probe_cache(keep_paths) -> None:
    """Write the cache, keeping only the plugin files that still exist."""
    global _probe_cache_dirty
    with _PROBE_CACHE_LOCK:
        cache = _probe_cache or {}
        keep = {str(p) for p in keep_paths}
        pruned = {k: v for k, v in cache.items() if k in keep}
        if not _probe_cache_dirty and len(pruned) == len(cache):
            return
        cache.clear()
        cache.update(pruned)
        _probe_cache_dirty = False
        payload = {"runner": _runner_digest(), "files": dict(cache)}
    path = _probe_cache_path()
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        logger.debug(f"Could not save the plugin probe cache: {e}")


def _probe_plugin_file(filepath: Path):
    """The runner's "inspect" answer for a plugin file, from the cache while
    the file is unchanged. Raises PluginCallError when a fresh probe fails."""
    global _probe_cache_dirty
    import hashlib
    try:
        digest = hashlib.sha256(filepath.read_bytes()).hexdigest()
    except OSError:
        digest = ""
    cache = _load_probe_cache()
    key = str(filepath)
    with _PROBE_CACHE_LOCK:
        hit = cache.get(key)
        if digest and hit and hit.get("sha256") == digest and isinstance(hit.get("meta"), list):
            return hit["meta"]
    meta = run_plugin_action(str(filepath), "inspect", timeout=10.0, label=filepath.name)
    if digest and isinstance(meta, list):
        with _PROBE_CACHE_LOCK:
            cache[key] = {"sha256": digest, "meta": meta}
            _probe_cache_dirty = True
    return meta


def _inspect_plugin_file(filepath: Path, repo: dict = None) -> list:
    """PluginHandles for the scraper classes in one file, read by the runner."""
    try:
        meta = _probe_plugin_file(filepath)
    except PluginCallError as e:
        logger.error(f"Plugin probe failed for {filepath.name}: {e}")
        return []
    handles = []
    for entry in meta if isinstance(meta, list) else []:
        if isinstance(entry, dict) and entry.get("id"):
            handles.append(PluginHandle(entry, filepath, repo))
    if not handles:
        logger.debug(f"No scraper class found in {filepath.name}")
    return handles


def load_all_custom_scrapers(force_reload: bool = False):
    """
    Scans the custom plugins directory (and installed repositories), reads each
    plugin's metadata through the runner, and updates the internal registry.
    Plugin code never runs in this process.
    """
    global _LOADED_SCRAPERS, _LOADED_MODULES, _SCRAPERS_LOADED, _LOADED_BASE_DIR, _LOADED_COUNT
    # Serve a loaded registry without waiting on _LOAD_LOCK, so stream lookups
    # keep using the current plugins while a background reload is probing files.
    if not force_reload and _is_scrapers_cache_ready(str(getattr(database, "BASE_DIR", "") or "")):
        return list(_LOADED_SCRAPERS.values())
    with _LOAD_LOCK:
        cur_base_dir = str(getattr(database, "BASE_DIR", "") or "")
        if not force_reload and _is_scrapers_cache_ready(cur_base_dir):
            return list(_LOADED_SCRAPERS.values())

        plugins_dir = get_custom_plugins_dir()
        if not plugins_dir.exists():
            _LOADED_SCRAPERS = {}
            _LOADED_MODULES = {}
            _SCRAPERS_LOADED = True
            _LOADED_BASE_DIR = cur_base_dir
            _LOADED_COUNT = 0
            return []

        new_scrapers = {}
        files = plugin_files(plugins_dir)
        # Probes start a sandbox each: run a few at once, keep the file order.
        with ThreadPoolExecutor(max_workers=max(1, min(6, len(files)))) as pool:
            probed = list(pool.map(lambda f: (f[0], _inspect_plugin_file(*f)), files))
        _save_probe_cache(f[0] for f in files)
        for filepath, handles in probed:
            for scraper in handles:
                s_id = scraper.id
                if s_id in new_scrapers:
                    kept = new_scrapers[s_id]
                    logger.warning(
                        f"Plugin id '{s_id}' in {filepath} is already provided by "
                        f"{kept._file_path}; keeping that one"
                    )
                    continue
                new_scrapers[s_id] = scraper
                logger.info(f"Loaded custom scraper '{scraper.name}' ({s_id}) from {filepath.name}")
        new_modules = {}

        _LOADED_SCRAPERS = new_scrapers
        _LOADED_MODULES = new_modules
        _SCRAPERS_LOADED = True
        _LOADED_BASE_DIR = cur_base_dir
        _LOADED_COUNT = len(new_scrapers)
        return list(_LOADED_SCRAPERS.values())


def get_all_custom_scrapers() -> list[dict]:
    """
    Return a list of metadata dicts describing all loaded custom scrapers
    for UI presentation and management.
    """
    scrapers = load_all_custom_scrapers()
    results = []
    for s in scrapers:
        s_id = str(s.id)
        results.append({
            "id": s_id,
            "name": getattr(s, "name", s_id),
            "version": getattr(s, "version", "1.0.0"),
            "description": getattr(s, "description", ""),
            "author": getattr(s, "author", ""),
            "media_types": list(getattr(s, "media_types", ["movie", "series"])),
            # "id" when the plugin looks titles up strictly by IMDb/TMDB ID.
            "lookup": str(getattr(s, "lookup", "") or "").lower(),
            "enabled": is_scraper_enabled(s_id),
            "capabilities": get_scraper_capabilities(s),
            "stream_enabled": is_capability_enabled(s_id, CAPABILITY_STREAM),
            "catalog_enabled": is_capability_enabled(s_id, CAPABILITY_CATALOG),
            "filename": getattr(s, "_filename", ""),
            "file_path": getattr(s, "_file_path", ""),
            # Set for plugins installed from a repository manifest.
            "repo_url": getattr(s, "_repo_url", None),
            "repo_name": getattr(s, "_repo_name", None),
        })
    return results


def get_enabled_scrapers_for_type(media_type: str = "movie", include_offline: bool = False) -> list:
    """Return all active scraper instances supporting the specified media type,
    without those whose site is known not to answer (see cloudstream_health)."""
    norm_type = "series" if media_type in ["series", "tv", "anime"] else "movie"
    all_scrapers = _registry_scrapers()
    enabled = []
    for s in all_scrapers:
        if not _scraper_serves(s, CAPABILITY_STREAM):
            continue
        if not include_offline and getattr(s, "is_offline", False):
            continue
        m_types = [t.lower() for t in getattr(s, "media_types", ["movie", "series"])]
        if norm_type in m_types or "all" in m_types or media_type in m_types:
            enabled.append(s)
    return enabled


def execute_custom_scraper(
    scraper,
    imdb_id: str,
    media_type: str = "movie",
    season: int = None,
    episode: int = None,
    title: str = None,
    year: str = None,
    tmdb_id: str = None,
    timeout: float = 45.0,
    fresh: bool = False,
) -> list[dict]:
    """
    Safely executes a custom scraper's get_streams method with a timeout guard
    and formats returned items into PopcornBox stream dictionary objects.
    """
    scraper_name = getattr(scraper, "name", "Custom Plugin")
    scraper_id = getattr(scraper, "id", "custom.unknown")

    if not tmdb_id and imdb_id:
        try:
            from . import tmdb_helper
            resolved = tmdb_helper.resolve_tmdb_id_for_kind(imdb_id, media_type, title, year=year)
            if resolved:
                tmdb_id = str(resolved).strip()
        except Exception:
            pass

    # Plugins that search by name can ask for what tells same-named titles
    # apart (language, country, network, cast); only they pay for the lookup.
    title_info = None
    if getattr(scraper, "wants_title_info", False):
        try:
            from . import tmdb_helper
            title_info = tmdb_helper.title_info_for(imdb_id, media_type, tmdb_id=tmdb_id, title=title, year=year) or {}
        except Exception as e:
            logger.debug(f"Title info lookup for '{scraper_name}' failed: {e}")
            title_info = {}

    raw_streams = None

    # File-backed plugins run in a separate, sandboxed runner process.
    if isinstance(scraper, PluginHandle):
        kwargs = {
            "imdb_id": imdb_id,
            "media_type": media_type,
            "season": season,
            "episode": episode,
            "title": title,
            "year": year,
            "tmdb_id": tmdb_id,
            **({"title_info": title_info} if title_info is not None else {}),
        }
        try:
            data = scraper._run("get_streams", kwargs, timeout)
        except PluginCallError as e:
            logger.warning(f"Custom scraper '{scraper_name}' failed: {e}")
            return []
        raw_streams = data if isinstance(data, list) else []

    # Fallback to in-process execution (e.g. for dynamic or mock in-memory scraper instances in tests)
    if raw_streams is None:
        def _call():
            sig = inspect.signature(scraper.get_streams)
            kwargs = {}
            params = sig.parameters
            if "imdb_id" in params:
                kwargs["imdb_id"] = imdb_id
            if "media_type" in params:
                kwargs["media_type"] = media_type
            if "season" in params:
                kwargs["season"] = season
            if "episode" in params:
                kwargs["episode"] = episode
            if "title" in params:
                kwargs["title"] = title
            if "year" in params:
                kwargs["year"] = year
            if "tmdb_id" in params:
                kwargs["tmdb_id"] = tmdb_id
            if fresh and "fresh" in params:
                kwargs["fresh"] = True  # a refresh: no remembered links (CloudStream)
            if title_info is not None and (
                "title_info" in params
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            ):
                kwargs["title_info"] = title_info

            if not kwargs and len(params) >= 1:
                return scraper.get_streams(imdb_id)
            return scraper.get_streams(**kwargs)

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(_call)
            try:
                raw_streams = future.result(timeout=timeout) or []
            except TimeoutError:
                logger.warning(f"Custom scraper '{scraper_name}' timed out after {timeout}s")
                return []
            except Exception as e:
                logger.error(f"Custom scraper '{scraper_name}' raised an exception: {e}")
                return []

    if not isinstance(raw_streams, list):
        return []

    formatted_streams = []
    for s in raw_streams:
        if not isinstance(s, dict):
            continue

        info_hash = str(s.get("infoHash") or s.get("info_hash") or s.get("hash") or "").strip().lower()
        magnet = str(s.get("magnet") or s.get("url") if str(s.get("url", "")).startswith("magnet:") else "")
        url = str(s.get("url") or "")

        # A stream must have either a torrent hash/magnet or an HTTP video URL
        if not info_hash and not magnet and not url:
            continue

        strm_name = s.get("name") or scraper_name
        title_str = s.get("title") or strm_name

        card = {
            "name": strm_name,
            "title": title_str,
            "infoHash": info_hash,
            "magnet": magnet,
            "url": url,
            "fileIdx": s.get("fileIdx", s.get("file_index")),
            "addon_name": scraper_name,
            "addon_names": [scraper_name],
            "is_custom_plugin": True,
            "custom_plugin_id": scraper_id,
            # Plugins that look titles up strictly by IMDb/TMDB ID declare lookup = "id";
            # their streams are ranked above title-searched sources.
            # A stream may tell for itself (CloudStream matches some by title).
            "id_lookup": bool(s.get("id_lookup", str(getattr(scraper, "lookup", "") or "").lower() == "id")),
            "quality": s.get("quality"),
            "size": s.get("size"),
            "seeders": s.get("seeders", s.get("seeds", 0)),
            "behaviorHints": s.get("behaviorHints") or {},
            "is_hls": bool(s.get("is_hls", False)),
            "is_dash": bool(s.get("is_dash", False)),
        }
        if isinstance(s.get("headers"), dict) and s["headers"]:
            card["headers"] = dict(s["headers"])
        for opt_key in ("subtitles", "has_expiring_credentials", "created_at", "expires_at", "binge_group", "stream_type",
                        "site_audio_language"):
            if s.get(opt_key) is not None:
                card[opt_key] = s[opt_key]
        formatted_streams.append(card)

    return formatted_streams


def test_custom_scraper(scraper_id: str) -> tuple[bool, int, str]:
    """
    Tests a custom scraper with a known media item (scraper.test_item, or
    Inception / Game of Thrones by default).
    Returns (success: bool, count: int, message: str).
    """
    scrapers = {s.id: s for s in _lookup_scrapers()}
    scraper = scrapers.get(scraper_id)
    if not scraper:
        return False, 0, f"Scraper '{scraper_id}' not found"

    m_types = [t.lower() for t in getattr(scraper, "media_types", ["movie"])]
    is_series = "series" in m_types and "movie" not in m_types

    test_item = getattr(scraper, "test_item", None)
    if isinstance(test_item, dict) and (test_item.get("imdb_id") or test_item.get("tmdb_id")):
        params = {
            "imdb_id": str(test_item.get("imdb_id") or ""),
            "media_type": str(test_item.get("media_type") or ("series" if is_series else "movie")),
            "season": test_item.get("season"),
            "episode": test_item.get("episode"),
            "title": test_item.get("title"),
            "year": test_item.get("year"),
            "tmdb_id": test_item.get("tmdb_id"),
        }
    elif is_series:
        # Test Game of Thrones S01E01
        params = {
            "imdb_id": "tt0944947",
            "media_type": "series",
            "season": 1,
            "episode": 1,
            "title": "Game of Thrones",
            "year": "2011",
            "tmdb_id": "1399",
        }
    else:
        # Test Inception (2010)
        params = {
            "imdb_id": "tt1375666",
            "media_type": "movie",
            "title": "Inception",
            "year": "2010",
            "tmdb_id": "27205",
        }

    try:
        from .stream_processing import get_custom_plugin_timeout
        streams = execute_custom_scraper(scraper, timeout=get_custom_plugin_timeout(), **params)
        count = len(streams)
        return True, count, f"Found {count} stream(s)"
    except Exception as e:
        return False, 0, str(e)


def _remove_renamed_duplicates(target_dir: Path, new_files: dict):
    """Delete installed files whose plugin id now ships under a different file name.

    Without this, importing example_site.py next to an old example_site_scraper.py would
    load the same plugin twice and whichever file sorts last would win.
    """
    by_id = {}
    for s in load_all_custom_scrapers():
        path = getattr(s, "_file_path", None)
        if path:
            by_id[str(s.id)] = Path(path)
    for filename, code in new_files.items():
        old = by_id.get(_declared_plugin_id(code, filename))
        if old is not None and old.name != filename and old.parent == target_dir and old.is_file():
            try:
                old.unlink()
                logger.info(f"Removed {old.name}: replaced by {filename}")
            except OSError as e:
                logger.warning(f"Could not remove old plugin file {old}: {e}")


def import_plugin_file(src_path: str) -> tuple[bool, str]:
    """
    Copies a .py plugin, or every .py plugin inside a .zip, into the custom
    plugins folder and reloads plugins. Returns (success: bool, message: str).
    """
    src = Path(src_path)
    suffix = src.suffix.lower()
    if not src.is_file() or suffix not in (".py", ".zip"):
        return False, "Choose a .py plugin or a .zip of plugins."

    target_dir = get_custom_plugins_dir()
    skipped = []
    try:
        if suffix == ".zip":
            files, skipped = _read_plugins_from_zip(src)
            if not files:
                detail = f": {', '.join(skipped)}" if skipped else ""
                return False, f"No plugins found in '{src.name}'{detail}"
        else:
            code = src.read_text(encoding="utf-8")
            try:
                compile(code, src.name, "exec")
            except SyntaxError as e:
                return False, f"'{src.name}' is not valid Python: {e.msg} (line {e.lineno})"
            files = {src.name: code}

        _remove_renamed_duplicates(target_dir, files)
        for filename, code in files.items():
            tmp = target_dir / f".{filename}.tmp"
            tmp.write_text(code, encoding="utf-8")
            os.replace(tmp, target_dir / filename)
        loaded = load_all_custom_scrapers(force_reload=True)
    except Exception as e:
        logger.error(f"Failed to import plugins from {src_path}: {e}")
        return False, str(e)

    loaded_files = {getattr(s, "_filename", "") for s in loaded}
    not_plugins = sorted(f for f in files if f not in loaded_files)
    if suffix == ".py":
        if not_plugins:
            return True, f"Copied '{src.name}', but it has no Scraper class or failed to load"
        return True, f"Imported '{src.name}'"
    msg = ngettext("Imported {n} plugin from '{name}'", "Imported {n} plugins from '{name}'", len(files)).format(
            n=len(files), name=src.name)
    if not_plugins:
        logger.warning(f"Not loaded as plugins from {src.name}: {', '.join(not_plugins)}")
        msg += f" ({len(not_plugins)} did not load)"
    if skipped:
        logger.warning(f"Skipped in {src.name}: {', '.join(skipped)}")
        msg += f" ({len(skipped)} skipped)"
    return True, msg


def import_plugin_url(raw_url: str) -> tuple[bool, str]:
    """
    Install plugins from a link to a .py file or a .zip of plugins: https://,
    http:// or file://. GitHub "blob" page links are fetched as raw files.
    This is a one-time import; nothing is tracked or updated afterwards.
    Returns (success: bool, message: str).
    """
    import tempfile
    import urllib.request

    url = str(raw_url or "").strip()
    if not url:
        return False, "Enter a URL to a .py plugin or a .zip of plugins."
    if url.startswith("/") or url.startswith("~"):
        url = "file://" + os.path.expanduser(url)
    scheme = urllib.parse.urlparse(url).scheme.lower()

    if scheme == "file":
        path = Path(urllib.request.url2pathname(urllib.parse.urlparse(url).path))
        if not path.is_file():
            return False, f"File not found: {path}"
        return import_plugin_file(str(path))
    if scheme not in ("http", "https"):
        return False, "Use an https://, http:// or file:// URL."

    url = _github_raw_url(url)
    tmp_dir = Path(tempfile.mkdtemp(prefix="popcornbox-plugin-download-"))
    try:
        try:
            downloaded = _download_plugin_file(url, tmp_dir)
        except Exception as e:
            logger.error(f"Failed to download plugins from {url}: {e}")
            return False, f"Download failed: {e}"
        return import_plugin_file(str(downloaded))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def delete_plugin_file(filename_or_id: str) -> tuple[bool, str]:
    """
    Removes a plugin file from the custom plugins directory.
    Returns (success: bool, message: str).
    """
    target_dir = get_custom_plugins_dir()

    # Try by exact filename (only the user's own files at the top level)
    target_file = target_dir / os.path.basename(str(filename_or_id))
    if not target_file.is_file():
        # Try matching by scraper id
        for s in load_all_custom_scrapers():
            if s.id == filename_or_id and getattr(s, "_filename", None):
                if getattr(s, "_repo_url", None):
                    return False, (f"'{s.name}' comes from the repository "
                                   f"'{s._repo_name or s._repo_url}'; remove the repository instead.")
                target_file = target_dir / s._filename
                break

    if not target_file.is_file():
        return False, f"Plugin file '{filename_or_id}' not found."

    try:
        target_file.unlink()
        load_all_custom_scrapers(force_reload=True)
        return True, f"Deleted '{target_file.name}'"
    except Exception as e:
        logger.error(f"Failed to delete plugin file {target_file}: {e}")
        return False, str(e)


def open_plugins_directory(parent_window=None):
    """Opens the custom plugins directory in the user's default desktop file manager."""
    plugins_dir = get_custom_plugins_dir()
    try:
        from gi.repository import Gio, Gtk
        gfile = Gio.File.new_for_path(str(plugins_dir))
        launcher = Gtk.FileLauncher.new(gfile)
        launcher.launch(parent_window, None, None)
        return
    except Exception:
        pass

    try:
        if sys.platform.startswith("linux"):
            subprocess.Popen(["xdg-open", str(plugins_dir)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(plugins_dir)])
        elif sys.platform == "win32":
            os.startfile(str(plugins_dir))
    except Exception as e:
        logger.error(f"Could not open plugins directory: {e}")


def catalog_url(plugin_id: str) -> str:
    """Return the virtual catalog URI for a custom plugin."""
    return f"custom://catalog/{plugin_id}"


def stream_provider_catalog_urls() -> set:
    """Catalog URLs of custom plugins that also provide streams (both roles on)."""
    return {
        catalog_url(str(scraper.id))
        for scraper in _registry_scrapers()
        if _scraper_serves(scraper, CAPABILITY_CATALOG) and _scraper_serves(scraper, CAPABILITY_STREAM)
    }


def plugin_id_from_catalog_url(raw_url: str) -> str:
    """Extract plugin ID from a custom://catalog/<id> URL."""
    if not isinstance(raw_url, str):
        return ""
    prefix = "custom://catalog/"
    if raw_url.startswith(prefix):
        return raw_url[len(prefix):].split("/")[0]
    return ""


LIVE_TV_TYPES = ("tv", "channel", "channels", "tvchannel")


def get_catalogs(media_type: str = "all", include_search_only: bool = False) -> list[dict]:
    """
    Return browsable catalog sections declared by active custom plugins.
    Supports filtering by media_type ("all", "movie", "series", "tv" for live channels...).
    """
    norm_type = str(media_type or "all").lower()
    catalogs = []
    seen = set()

    for scraper in _registry_scrapers():
        if not _scraper_serves(scraper, CAPABILITY_CATALOG) or getattr(scraper, "is_offline", False):
            continue

        sections = getattr(scraper, "catalog_sections", None)
        if not sections or not isinstance(sections, (list, tuple)):
            continue

        s_id = str(scraper.id)
        s_name = getattr(scraper, "name", s_id)

        for sec in sections:
            if not isinstance(sec, dict):
                continue

            # Search-only sections (CloudStream providers) are search targets,
            # never browse rows.
            if sec.get("search_only") and not include_search_only:
                continue
            sec_id = str(sec.get("id") or "").strip()
            sec_name = str(sec.get("name") or sec_id).strip()
            sec_type = str(sec.get("type") or "movie").strip().lower()

            if not sec_id or not sec_name:
                continue

            # An anime row is listed under its own type and, asked for, as "anime".
            if norm_type == "anime" and sec.get("is_anime"):
                sec_type = "anime"

            # Check media_type match
            # A mixed section ("movie_series", e.g. a CloudStream "Top Rated" row)
            # serves movie and series requests; its cards are filtered by type.
            if norm_type == "movie_series" and sec_type in (*LIVE_TV_TYPES, "live", "music", "radio", "podcast"):
                continue
            if norm_type not in ("all", "movie_series"):
                if norm_type in ("movie", "movies") and sec_type not in ("movie", "movies", "movie_series"):
                    continue
                if norm_type in ("series", "show", "shows") and sec_type not in ("series", "show", "shows", "movie_series"):
                    continue
                # "tv" is live channels, never TV series.
                if norm_type in LIVE_TV_TYPES and sec_type not in LIVE_TV_TYPES:
                    continue
                # Any other type (anime, channel, ...) takes only sections of
                # that type: an "anime" request must not list movie sections.
                if (norm_type not in ("movie", "movies", "series", "show", "shows", *LIVE_TV_TYPES)
                        and sec_type != norm_type):
                    continue

            key = (s_id, sec_id, sec_type)
            if key in seen:
                continue
            seen.add(key)

            # Only advertise the filters a section actually declares, with the
            # plugin's own option values (e.g. the site's genre/year menus).
            genres = [str(g) for g in (sec.get("genres") or []) if str(g).strip()]
            years = [str(y) for y in (sec.get("years") or []) if str(y).strip()]
            extra = []
            extra_supported = []
            if genres:
                extra.append({"name": "genre", "isRequired": False, "options": genres})
                extra_supported.append("genre")
            if years:
                extra.append({"name": "year", "isRequired": False, "options": years})
                extra_supported.append("year")
            if sec.get("supports_pagination", True):
                extra_supported.append("skip")
            if sec.get("supports_search", True):
                extra_supported.append("search")
                if sec.get("search_only"):
                    extra.append({"name": "search", "isRequired": True})
            catalogs.append({
                "addon_name": s_name,
                "manifest_url": catalog_url(s_id),
                "base_url": catalog_url(s_id),
                "catalog_id": sec_id,
                "catalog_name": sec_name,
                "display_name": f"{s_name} - {sec_name}",
                "genres": genres,
                "years": years,
                "extra": extra,
                "extraSupported": extra_supported,
                "type": sec_type,
                "is_anime": bool(sec.get("is_anime")) or sec_type == "anime",
                "supports_pagination": bool(sec.get("supports_pagination", True)),
                "_source": "custom_plugin",
                "custom_plugin_id": s_id,
            })

    return catalogs


_ROUTE_PAGE_IMDB = {}
_ROUTE_PAGE_TMDB = {}
_ROUTE_PAGE_IMDB_LOCK = threading.Lock()


def _route_owner(route_id):
    """The loaded plugin whose card ids start with route_id's prefix
    ("<plugin id without custom.>:" or "<name, lowercase, no spaces>:")."""
    prefix = str(route_id or "").split(":", 1)[0].strip().lower()
    if not prefix or prefix in ("http", "https"):
        return None
    for scraper in _lookup_scrapers():
        sid = str(getattr(scraper, "id", "") or "").lower().replace("custom.", "", 1)
        name = str(getattr(scraper, "name", "") or "").lower().replace(" ", "")
        if prefix in (sid, name):
            return scraper
    return None


def _plugin_item_ids(scraper, route_id, timeout: float = 15.0):
    """Ask a plugin for the ids of one of its own cards (optional hook
    get_item_ids(item_id) -> {"imdb_id", "tmdb_id", "type"}). The plugin
    fetches with its own network code (DNS-over-HTTPS for blocked sites).
    {} when the plugin names none, None on a failure."""
    try:
        if isinstance(scraper, PluginHandle):
            data = scraper._run("get_item_ids", {"item_id": route_id}, timeout)
        else:
            data = scraper.get_item_ids(route_id)
    except Exception as e:
        logger.debug(f"get_item_ids failed for {str(route_id)[:100]}: {e}")
        return None
    return data if isinstance(data, dict) else ({} if data is None else None)


_ROUTE_ITEM_META = {}  # route id -> (time, meta or None)
ROUTE_ITEM_META_SECONDS = 1800


def route_item_meta(route_id):
    """What a plugin knows of one of its own cards (optional hook
    get_item_meta(item_id) -> {"type", "year", "videos": [{"season",
    "episode", "title"}]}), in the form of an addon's meta, or None. For
    posts of a series: their episodes are only on the post's page."""
    import time
    from . import database
    route = str(route_id or "").strip()
    owner = _route_owner(route)
    if owner is None or not callable(getattr(owner, "get_item_meta", None)):
        return None
    with _ROUTE_PAGE_IMDB_LOCK:
        kept = _ROUTE_ITEM_META.get(route)
    if kept and time.time() - kept[0] < ROUTE_ITEM_META_SECONDS:
        return kept[1]
    try:
        data = owner.get_item_meta(route)
    except Exception as e:
        logger.debug(f"get_item_meta failed for {route[:100]}: {e}")
        return kept[1] if kept else None  # asked again next time
    meta = None
    if isinstance(data, dict):
        saved = database.get_cached_metadata(route) or {}
        videos = []
        for video in data.get("videos") or []:
            try:
                season, episode = int(video["season"]), int(video["episode"])
            except (KeyError, TypeError, ValueError):
                continue
            name = str(video.get("title") or "").strip() or f"Episode {episode}"
            videos.append({
                "id": f"{route}:{season}:{episode}", "season": season, "episode": episode, "number": episode,
                "title": name, "name": name, "overview": str(video.get("overview") or ""),
                "thumbnail": video.get("thumbnail") or saved.get("medium_cover_image") or "",
            })
        meta = {**{k: v for k, v in data.items() if v}, "videos": videos}
    with _ROUTE_PAGE_IMDB_LOCK:
        if len(_ROUTE_ITEM_META) > 500:
            _ROUTE_ITEM_META.clear()
        _ROUTE_ITEM_META[route] = (time.time(), meta)
    return meta


def _owner_route_imdb(scraper, route_id):
    """IMDb id of a plugin card from the plugin's get_item_ids hook; a
    TMDB-only answer is turned into IMDb through TMDB. "" for none, None
    on a failure."""
    ids = _plugin_item_ids(scraper, route_id)
    if ids is None:
        return None
    tt = str(ids.get("imdb_id") or "").strip()
    if re.fullmatch(r"tt\d{7,9}", tt):
        return tt
    tmdb_id = str(ids.get("tmdb_id") or "").strip()
    if tmdb_id.isdigit():
        from . import tmdb_helper
        kind = "tv" if str(ids.get("type") or "").lower() in ("series", "tv") else "movie"
        tt = str(tmdb_helper._tmdb_id_to_imdb(tmdb_id, kind) or "")
        if re.fullmatch(r"tt\d{7,9}", tt):
            return tt
        with _ROUTE_PAGE_IMDB_LOCK:
            _ROUTE_PAGE_TMDB[str(route_id)] = (tmdb_id, kind)  # TMDb knows no IMDb id for it
    return ""


def route_page_answered(route_id):
    """Whether the card's page was read in this run (and named an id or not)."""
    route = str(route_id or "").strip()
    with _ROUTE_PAGE_IMDB_LOCK:
        return (route.split(":", 1)[1].strip() if ":" in route else route) in _ROUTE_PAGE_IMDB


def route_page_tmdb_id(route_id):
    """(tmdb id, 'movie' | 'tv') a card's page names when it has no IMDb id
    (known once route_page_imdb_id asked), or None."""
    with _ROUTE_PAGE_IMDB_LOCK:
        return _ROUTE_PAGE_TMDB.get(str(route_id or "").strip())


def route_page_imdb_id(route_id, timeout: float = 8.0):
    """The IMDb id a plugin card's post page links to, or None.

    A plugin with a get_item_ids hook is asked first (it can reach sites
    blocked by the system DNS). Otherwise the page is read: sites such as
    some sites link the film's IMDb page from each post
    ("imdb.com/title/tt42481138"). Only a page that links exactly one IMDb
    title counts; pages linking several (lists, "you may also like") say
    nothing. One fetch per route per run.
    """
    route = str(route_id or "").strip()
    url = route.split(":", 1)[1].strip() if ":" in route and not route.startswith("http") else route
    from . import database
    if not url or database._is_testing():
        return None  # no page fetches from unit tests
    with _ROUTE_PAGE_IMDB_LOCK:
        if url in _ROUTE_PAGE_IMDB:
            return _ROUTE_PAGE_IMDB[url]
    owner = _route_owner(route)
    if owner is not None and callable(getattr(owner, "get_item_ids", None)):
        found = _owner_route_imdb(owner, route)
        if found is None:
            return None  # not remembered: a network error may pass
        with _ROUTE_PAGE_IMDB_LOCK:
            _ROUTE_PAGE_IMDB[url] = found or None
        return found or None
    if not url.startswith(("http://", "https://")):
        return None  # an id only its plugin understands
    found = None
    try:
        import urllib.request
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/124.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
        })
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            page = resp.read(3_000_000).decode("utf-8", errors="ignore")
        ids = set(re.findall(r"imdb\.com/title/(tt\d{7,9})", page))
        found = ids.pop() if len(ids) == 1 else None
    except Exception as e:
        logger.debug(f"Route page IMDb lookup failed for {url[:100]}: {e}")
        return None  # not remembered: a network error may pass
    with _ROUTE_PAGE_IMDB_LOCK:
        _ROUTE_PAGE_IMDB[url] = found
    return found


def find_route_by_title(plugin_id: str, title: str, media_type: str = "movie", year=None,
                        exclude_id: str = None, timeout: float = 12.0):
    """Another catalog item of ``plugin_id`` whose title is exactly ``title``
    (and ``year`` when both are known), or None.

    Sites reuse posts: a saved card's link can come to hold another title
    ("Bombay Stories" saved on a post that now is "Friends Sex and Games").
    The plugin's own search finds where the title lives now.
    """
    from .stream_matching import clean_media_title
    want, want_year = clean_media_title(title, media_type)

    def key(value):
        return " ".join(re.findall(r"[^\W_]+", str(value or "").casefold()))

    want_key = key(want)
    want_year = str(year or want_year or "")[:4]
    if not want_key:
        return None
    scraper = next((s for s in _lookup_scrapers() if str(s.id) == str(plugin_id)), None)
    sections = [sec for sec in (getattr(scraper, "catalog_sections", None) or []) if isinstance(sec, dict)]
    catalog_id = next((str(sec.get("id")) for sec in sections if sec.get("supports_search", True) and sec.get("id")), "")
    if not scraper or not catalog_id:
        return None
    for item in fetch_catalog_items(plugin_id, catalog_id, query=want, timeout=timeout) or []:
        item_id = str(item.get("id") or "")
        if not item_id or item_id == str(exclude_id or ""):
            continue
        name, name_year = clean_media_title(item.get("catalog_title") or item.get("title"), item.get("type"))
        if key(name) != want_key:
            continue
        item_year = str(item.get("year") or name_year or "")[:4]
        if want_year and item_year and item_year != want_year:
            continue
        return item_id
    return None


# Catalog items whose ID names no plugin (a JSON blob rather than
# "<prefix>:<url>"), by the plugin that listed them, so their streams are asked
# of that plugin.
_ROUTE_OWNERS: dict = {}


def route_owner_plugin(route_id) -> str:
    """The ID (without "custom.") of the plugin whose catalog listed this
    prefix-less item ID, or ""."""
    return _ROUTE_OWNERS.get(str(route_id or "").strip(), "")


def fetch_catalog_items(
    plugin_id: str,
    catalog_id: str,
    genre: str = None,
    page: int = 1,
    limit: int = 50,
    query: str = None,
    is_cancelled = None,
    timeout: float = 12.0,
    year: str = None,
    extra_filters: dict = None,
) -> list[dict]:
    """
    Fetch catalog or search items from a custom plugin.
    Runs with a timeout guard and returns standardized PopcornBox items.
    """
    if not is_scraper_enabled(plugin_id):
        return []
    if is_cloudstream_id(plugin_id):
        scrapers = {s.id: s for s in _cloudstream_scrapers()}
        # A live site through the bridge (which may still be loading its plugins).
        timeout = max(float(timeout or 0), 45.0)
    elif is_custom_plugins_enabled():
        scrapers = {s.id: s for s in load_all_custom_scrapers()}
    else:
        return []
    scraper = scrapers.get(plugin_id)
    if not scraper or not hasattr(scraper, "get_catalog_items"):
        return []
    if not _scraper_serves(scraper, CAPABILITY_CATALOG):
        return []

    if is_cancelled and is_cancelled():
        return []

    items = None

    if isinstance(scraper, PluginHandle):
        kwargs = {
            "catalog_id": catalog_id,
            "genre": genre,
            "page": page,
            "query": query,
            "limit": limit,
            "year": year,
            "extra_filters": extra_filters,
        }
        try:
            data = scraper._run("get_catalog_items", kwargs, timeout)
        except PluginCallError as e:
            logger.warning(f"Custom plugin '{plugin_id}' catalog '{catalog_id}' failed: {e}")
            return []
        items = data if isinstance(data, list) else []

    if items is None:
        def _call():
            sig = inspect.signature(scraper.get_catalog_items)
            kwargs = {}
            params = sig.parameters
            if "catalog_id" in params:
                kwargs["catalog_id"] = catalog_id
            if "genre" in params:
                kwargs["genre"] = genre
            if "page" in params:
                kwargs["page"] = page
            if "query" in params:
                kwargs["query"] = query
            if "limit" in params:
                kwargs["limit"] = limit
            if "year" in params:
                kwargs["year"] = year
            if "extra_filters" in params:
                kwargs["extra_filters"] = extra_filters

            if not kwargs and len(params) >= 1:
                return scraper.get_catalog_items(catalog_id)
            return scraper.get_catalog_items(**kwargs)

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(_call)
            try:
                items = future.result(timeout=timeout) or []
            except TimeoutError:
                logger.warning(f"Custom plugin '{plugin_id}' catalog '{catalog_id}' timed out after {timeout}s")
                return []
            except Exception as e:
                logger.error(f"Custom plugin '{plugin_id}' catalog error: {e}")
                return []

    if not isinstance(items, list):
        return []

    formatted_items = []
    for it in items:
        if not isinstance(it, dict):
            continue
        item_id = it.get("id") or it.get("imdb_id")
        title = it.get("title") or ""
        # A CloudStream site may list posters without names; the card looks its title up.
        if not item_id or not (title or str(plugin_id).startswith("cloudstream.")):
            continue
        # Plugins hand over the site's post title ("Single Papa (Season 01)
        # Hindi NF WEBSeries"); cards show the title alone, for every plugin.
        item_type = it.get("type", "movie")
        from .stream_matching import clean_media_title
        clean_title, title_year = clean_media_title(title, item_type)

        if str(item_id).lstrip().startswith("{"):
            if len(_ROUTE_OWNERS) > 5000:
                _ROUTE_OWNERS.clear()
            _ROUTE_OWNERS[str(item_id).strip()] = str(plugin_id).lower().replace("custom.", "")
        formatted_items.append({
            "id": str(item_id),
            "title": clean_title or str(title),
            "catalog_title": str(title),
            **({"imdb_id": str(it.get("imdb_id") or it.get("imdb_code"))}
               if re.fullmatch(r"tt\d{7,9}", str(it.get("imdb_id") or it.get("imdb_code") or "")) else {}),
            "year": str(it.get("year") or title_year or ""),
            "medium_cover_image": it.get("medium_cover_image") or it.get("poster", ""),
            "background": it.get("background") or it.get("backdrop", ""),
            "type": item_type,
            "genres": it.get("genres", []),
            "rating": str(it.get("rating", "")),
            # Which plugin's catalog the card came from: its streams are asked
            # for first and listed on top, even when the card carries a plain
            # IMDb/TMDB ID instead of a "<prefix>:<url>" route.
            "catalog_plugin_id": str(plugin_id),
            "addon_name": str(getattr(scraper, "name", "") or plugin_id),
            **({"is_adult": True} if it.get("is_adult") else {}),
        })

    from .same_film_posts import merge_posts
    return merge_posts(formatted_items)
