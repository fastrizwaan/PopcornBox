"""
Nuvio Plugins Support for PopcornBox.
Handles Nuvio plugin repositories, scraper manifest parsing, code fetching,
and permission-limited JavaScript execution using Deno.
"""

import os
import re
import json
import hashlib
import time
import shutil
import urllib.request
import urllib.error
import urllib.parse
import ssl
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import logging

from . import database
from . import main_thread
from . import tmdb_helper
from . import provider_failures
# Used here, or reached as plugins.<name> by other modules and tests.
from .plugins_runner import (  # noqa: F401
    get_runner_bundle_path,
    _get_scraper_subprocess_env,
    _scraper_loopback_deny_list,
    normalize_manifest_url,
    _extract_scraper_selected_title,
)
from .plugins_state import (  # noqa: F401
    is_scraper_in_cooldown,
    clear_scraper_cooldown,
    _record_scraper_success,
    _record_scraper_failure,
    sort_scrapers_by_health,
    is_plugins_enabled,
    set_plugins_enabled,
    is_group_by_repository,
    set_group_by_repository,
    get_scraper_settings,
    save_scraper_settings,
    get_installed_repositories,
    get_all_scrapers,
    toggle_scraper,
    SCRAPER_ERROR_NO_RUNTIME,
    SCRAPER_ERROR_NO_CODE,
    SCRAPER_ERROR_TIMEOUT,
    SCRAPER_ERROR_CRASH,
    SCRAPER_ERROR_INVALID_JSON,
    SCRAPER_ERROR_EMPTY,
)
from .plugins_types import (  # noqa: F401
    scraper_supported_on_this_platform,
    normalize_media_type,
    plugin_content_id,
    js_plugin_media_type,
    scraper_supports_type,
    scraper_is_anime_only,
    _pick_test_target,
    catalog_url,
    scraper_id_from_catalog_url,
    _catalog_type_matches,
    _scraper_app_media_type,
    _resolve_scraper_catalog_entries,
    _normalize_plugin_catalog_item,
)
from .plugins_inspect import (  # noqa: F401
    _normalize_manifest_resources,
    _RE_JS_INSPECT_INDICATOR,
    _static_inspect_js,
    scraper_has_catalog,
    scraper_has_search,
    scraper_has_settings,
    is_torrent_capable_scraper,
)
from .app_paths import prefix_path

logger = logging.getLogger("PopcornBox.Plugins")

DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

try:
    _SSL_CONTEXT = ssl.create_default_context()
except Exception:
    _SSL_CONTEXT = None

_js_runtime_cmd = None
_runtime_checked = False
_runtime_lock = threading.Lock()


# Runs scrapers where Deno cannot (Android): see set_js_host.
_js_host = None


def set_js_host(host):
    """Run scrapers with host instead of Deno (None: Deno again).

    host(payload, allowed_hosts, timeout) runs nuvio_runner.bundle.js with
    payload (JSON text) as its standard input and returns (exit code, stdout,
    stderr), or raises TimeoutError. Scrapers are third-party code: the host
    must give them no files, no access to this device's own addresses
    (loopback), and, when allowed_hosts is not empty, only those hosts."""
    global _js_host
    _js_host = host


def find_js_runtime():
    """
    Find Deno, the JavaScript runtime that provides the required permission boundary.
    Returns a list of command arguments (e.g. ['deno', 'run', '--no-config', '--allow-net']).
    """
    global _js_runtime_cmd, _runtime_checked
    with _runtime_lock:
        if _runtime_checked:
            return _js_runtime_cmd

        bundle_path = get_runner_bundle_path()

        # Candidates for Deno
        deno_candidates = [
            prefix_path("bin", "deno"),
            shutil.which("deno"),
            os.path.expanduser("~/.deno/bin/deno"),
            "/usr/bin/deno",
            "/usr/local/bin/deno",
        ]
        for c in deno_candidates:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                try:
                    res = subprocess.run([c, "--version"], capture_output=True, text=True, timeout=3)
                    if res.returncode == 0:
                        _js_runtime_cmd = [c, "run", "--no-config", "--no-prompt", "--allow-net", bundle_path]
                        _runtime_checked = True
                        logger.info(f"Using Deno runtime for Nuvio plugins: {c}")
                        return _js_runtime_cmd
                except Exception as e:
                    logger.debug(f"Failed testing Deno candidate {c}: {e}")

        _runtime_checked = True
        logger.warning("No sandbox-capable Deno runtime found for Nuvio plugins.")
        return None


def is_runtime_available():
    return _js_host is not None or find_js_runtime() is not None


def resolve_scraper_allowed_hosts(scraper):
    """
    Resolves the network host allowlist for a scraper.
    Returns a list of host strings if host-scoped permissions are defined,
    or None if the scraper requires unconstrained network access (dynamic hosts).
    """
    if not isinstance(scraper, dict):
        return None

    s_id = scraper.get("id")
    hosts = set()

    # 1. Manifest / scraper metadata
    declared = (
        scraper.get("allowed_hosts")
        or scraper.get("allowedDomains")
        or scraper.get("domains")
        or scraper.get("hosts")
    )
    if declared:
        if isinstance(declared, str):
            declared = [h.strip() for h in declared.split(",") if h.strip()]
        if isinstance(declared, (list, tuple, set)):
            hosts.update(str(h).strip().lower() for h in declared if h)

    # 2. Scraper settings override
    if s_id:
        settings = get_scraper_settings(s_id) or {}
        custom_hosts = settings.get("allowed_hosts")
        if custom_hosts:
            if isinstance(custom_hosts, str):
                custom_hosts = [h.strip() for h in custom_hosts.split(",") if h.strip()]
            if isinstance(custom_hosts, (list, tuple, set)):
                hosts.update(str(h).strip().lower() for h in custom_hosts if h)

    if not hosts:
        return None

    # Include default essential metadata hosts
    hosts.add("api.themoviedb.org")

    repo_url = scraper.get("repository_url")
    if repo_url:
        try:
            repo_host = urllib.parse.urlparse(repo_url).hostname
            if repo_host:
                hosts.add(repo_host.lower())
        except Exception:
            pass

    return sorted(hosts)


def build_scraper_command(scraper):
    """
    Builds the JS runtime command for executing a scraper, applying host-scoped
    Deno network permissions when allowed hosts are declared or configured.
    """
    base_cmd = find_js_runtime()
    if not base_cmd:
        return None

    cmd = list(base_cmd)
    allowed_hosts = resolve_scraper_allowed_hosts(scraper)

    proxy_netloc = ""
    try:
        from . import doh
        doh_env = doh.get_doh_env()
        proxy_url = (doh_env or {}).get("HTTP_PROXY") or ""
        if proxy_url:
            proxy_netloc = urllib.parse.urlparse(proxy_url).netloc
    except Exception:
        proxy_netloc = ""

    if allowed_hosts:
        hosts_for_flag = list(allowed_hosts)
        if proxy_netloc and proxy_netloc not in hosts_for_flag:
            hosts_for_flag.append(proxy_netloc)
        scoped_net_flag = f"--allow-net={','.join(hosts_for_flag)}"
        if "--allow-net" in cmd:
            idx = cmd.index("--allow-net")
            cmd[idx] = scoped_net_flag
        elif not any(isinstance(arg, str) and arg.startswith("--allow-net") for arg in cmd):
            cmd.insert(-1, scoped_net_flag)
        logger.debug(
            f"Executing scraper {scraper.get('name')!r} with host-scoped network permissions: {scoped_net_flag}"
        )
    else:
        logger.debug(
            f"Executing scraper {scraper.get('name')!r} with unconstrained network permissions (--allow-net)"
        )

    deny = _scraper_loopback_deny_list(proxy_netloc)
    if deny and not any(isinstance(arg, str) and arg.startswith("--deny-net") for arg in cmd):
        cmd.insert(-1, f"--deny-net={','.join(deny)}")
    return cmd


# --- URL Normalization ---


# --- Settings / Preferences & Health State ---


# --- Repository and Scraper Queries ---


def get_scrapers_for_repository(manifest_url):
    return [s for s in get_all_scrapers() if s.get("repository_url") == manifest_url]


def get_repository_name(manifest_url, default=None):
    """Return a repository's display name for one of its scrapers."""
    if not manifest_url:
        return default
    for repo in get_installed_repositories():
        if repo.get("manifest_url") == manifest_url:
            return repo.get("name") or default
    return default


def get_scraper_provider_name(scraper):
    """Return the provider label shown in Streams (repo name when grouping)."""
    name = (scraper.get("name") if isinstance(scraper, dict) else None) or "Plugin"
    if is_group_by_repository():
        return get_repository_name(scraper.get("repository_url"), name)
    return name


def get_scraper(scraper_id):
    for s in get_all_scrapers():
        if s.get("id") == scraper_id:
            return s
    return None


def get_enabled_scrapers_for_type(media_type):
    """Return all enabled scrapers that support the given media type."""
    if not is_plugins_enabled():
        return []
    target_type = normalize_media_type(media_type)
    return [
        s for s in get_all_scrapers()
        if s.get("enabled", True) and scraper_supports_type(s, target_type)
    ]


def deduplicate_scrapers(scrapers):
    """Collapse byte-identical scraper copies while retaining their labels.

    Plugin repositories often republish the same scraper. Running each copy
    launches another Deno process and sends the same provider request. Only
    collapse copies when their code and saved settings match, and the code
    does not depend on its repository-specific SCRAPER_ID.

    Scrapers that differ only in name (but share identical code and settings)
    are collapsed into a single execution. The duplicate names are stored in
    ``_duplicate_provider_names`` on the surviving entry so the UI can still
    show all labels.

    Scrapers whose code contains the literal token ``SCRAPER_ID`` are always
    kept independent because their behaviour depends on the per-repo ID baked
    into the code.
    """
    unique = []
    signatures = {}
    group_by_repository = is_group_by_repository()
    repository_names = {
        str(repo.get("manifest_url") or ""): str(repo.get("name") or "")
        for repo in get_installed_repositories()
    } if group_by_repository else {}
    try:
        settings_by_id = database.get_setting("plugins_scraper_settings", {}) or {}
    except Exception:
        settings_by_id = {}

    def _provider_label(scraper):
        name = str(scraper.get("name") or "Plugin")
        if group_by_repository:
            return repository_names.get(str(scraper.get("repository_url") or "")) or name
        return name

    for scraper in scrapers or []:
        code = str(scraper.get("code") or "")
        scraper_id = scraper.get("id")
        # Keep scrapers that use their own ID in code independent: the token
        # SCRAPER_ID is a placeholder the runner replaces with the actual
        # repository-scoped ID, so two copies are behaviorally different.
        if not code or re.search(r"\bSCRAPER_ID\b", code):
            unique.append(scraper)
            continue
        try:
            settings = settings_by_id.get(scraper_id, {})
            settings_json = json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        except (TypeError, ValueError):
            unique.append(scraper)
            continue

        signature = hashlib.sha256((code + "\0" + settings_json).encode("utf-8")).hexdigest()
        canonical = signatures.get(signature)
        if canonical is None:
            canonical = dict(scraper)
            canonical["_duplicate_provider_names"] = []
            signatures[signature] = canonical
            unique.append(canonical)
            continue

        # This scraper is byte-for-byte identical to one already queued.
        # Record its label so the UI can attribute results to both repos.
        duplicate_label = _provider_label(scraper)
        labels = canonical["_duplicate_provider_names"]
        primary_label = _provider_label(canonical)
        if duplicate_label and duplicate_label != primary_label and duplicate_label not in labels:
            labels.append(duplicate_label)
        logger.debug(
            "Duplicate scraper collapsed: %r (from %r) is identical to %r (from %r); "
            "one Deno process will run for both.",
            scraper.get("name"),
            scraper.get("repository_url"),
            canonical.get("name"),
            canonical.get("repository_url"),
        )

    return unique


# --- HTTP Helpers ---


def _run_scraper_process(scraper, payload, timeout=15.0, is_cancelled=None, cmd=None):
    """Execute the runner bundle with *payload* and return (returncode, stdout, stderr)."""
    if _js_host is not None:
        try:
            return _js_host(json.dumps(payload), resolve_scraper_allowed_hosts(scraper), float(timeout))
        except TimeoutError:
            raise subprocess.TimeoutExpired("scraper", timeout) from None
    cmd = cmd or build_scraper_command(scraper)
    if not cmd:
        return None, "", "No runtime available"

    proc = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_get_scraper_subprocess_env(),
        )
        input_data = json.dumps(payload)
        if is_cancelled is None:
            stdout, stderr = proc.communicate(input_data, timeout=timeout)
        else:
            deadline = time.monotonic() + max(0.0, float(timeout))
            first_call = True
            while True:
                if is_cancelled():
                    proc.kill()
                    stdout, stderr = proc.communicate()
                    return -1, stdout or "", stderr or "Cancelled"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                try:
                    stdout, stderr = proc.communicate(
                        input_data if first_call else None,
                        timeout=min(0.1, remaining),
                    )
                    break
                except subprocess.TimeoutExpired:
                    first_call = False
        return proc.returncode, stdout or "", stderr or ""
    finally:
        if proc and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except Exception:
                pass


def inspect_scraper_capabilities(scraper, timeout=6.0):
    """
    Determine real exported handlers, manifest resources, and stub status for a scraper.
    Uses sandboxed Deno evaluation when indicators are present, falling back to static JS analysis.
    """
    code = str((scraper or {}).get("code") or "")
    static_caps = _static_inspect_js(code)
    if not code:
        return static_caps

    has_indicator = bool(
        _RE_JS_INSPECT_INDICATOR.search(code)
        or (scraper.get("catalogs") or [])
        or (scraper.get("resources") or [])
        or scraper.get("has_settings")
    )
    if not has_indicator or not is_runtime_available():
        return static_caps

    payload = {
        "action": "inspect",
        "code": code,
        "scraperId": scraper.get("id") or scraper.get("raw_id") or "inspect",
        "settings": get_scraper_settings(scraper.get("id")) if scraper.get("id") else {},
        "tmdbApiKey": tmdb_helper.DEFAULT_TMDB_API_KEY,
    }
    try:
        rc, stdout, _ = _run_scraper_process(scraper, payload, timeout=timeout)
        if rc == 0 and stdout.strip():
            for line in reversed([ln.strip() for ln in stdout.strip().split("\n") if ln.strip()]):
                if line.startswith("{") and line.endswith("}"):
                    parsed = json.loads(line)
                    if isinstance(parsed, dict) and not parsed.get("error"):
                        return {
                            "exports": parsed.get("exports") or [],
                            "hasGetStreams": bool(parsed.get("hasGetStreams")),
                            "hasGetCatalog": bool(parsed.get("hasGetCatalog")),
                            "hasSearch": bool(parsed.get("hasSearch")),
                            "hasOnSettings": bool(parsed.get("hasOnSettings")),
                            "isCatalogStub": bool(parsed.get("isCatalogStub")),
                            "isSearchStub": bool(parsed.get("isSearchStub")),
                            "resources": _normalize_manifest_resources(parsed.get("resources")),
                            "catalogs": parsed.get("catalogs") if isinstance(parsed.get("catalogs"), list) else [],
                        }
    except Exception as e:
        logger.debug(f"Capability inspection fallback for {scraper.get('name')!r}: {e}")
    return static_caps


def _http_get_text(url, timeout=15.0):
    """Fetch text resource with host-paced windowing, User-Agent, and SSL context."""
    if not url:
        return ""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"}
    )
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host:
        on_gtk_main = False
        if threading.current_thread() is threading.main_thread():
            on_gtk_main = main_thread.on_main_loop()
        from . import api
        with api._acquire_catalog_window(host, may_wait=not on_gtk_main) as allowed:
            if not allowed:
                raise urllib.error.URLError(f"Host window denied for {host}")
            with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
                return resp.read().decode("utf-8", errors="replace")
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
        return resp.read().decode("utf-8", errors="replace")


# --- Repository Installation & Refresh ---

def fetch_repository_data(manifest_url):
    """
    Fetches the repository manifest and all its scraper code files.
    Returns (repo_info, list_of_scrapers).
    """
    raw_json = _http_get_text(manifest_url, timeout=12.0).lstrip("\ufeff").strip()
    manifest = json.loads(raw_json)
    if not isinstance(manifest, dict):
        raise ValueError("Invalid plugin repository manifest format (expected JSON object)")

    repo_name = str(manifest.get("name") or "Unnamed Plugin Repository").strip()
    repo_version = str(manifest.get("version") or "1.0.0").strip()
    repo_desc = manifest.get("description")
    raw_scrapers = (
        manifest.get("scrapers")
        or manifest.get("providers")
        or manifest.get("plugins")
        or []
    )

    if not raw_scrapers or not isinstance(raw_scrapers, list):
        raise ValueError(f"Plugin repository '{repo_name}' contains no scrapers")

    base_url = manifest_url.split("?")[0]
    if base_url.endswith("/manifest.json"):
        base_url = base_url[:-len("/manifest.json")]
    base_url = base_url.rstrip("/")

    # Fetch scraper code bounded to catalog host window concurrency
    scrapers = []
    def _fetch_one_scraper(info):
        if not isinstance(info, dict) or not scraper_supported_on_this_platform(info):
            return None
        s_id = str(info.get("id") or info.get("raw_id") or "").strip()
        if not s_id:
            return None
        filename = str(info.get("filename") or info.get("url") or info.get("script") or "").strip()
        if not filename:
            return None

        if filename.startswith("http://") or filename.startswith("https://"):
            code_url = filename
        else:
            rel_path = filename.lstrip("./").lstrip("/")
            code_url = f"{base_url}/{rel_path}"

        try:
            code = _http_get_text(code_url, timeout=15.0)
        except Exception as e:
            logger.warning(f"Failed to fetch scraper code for {s_id} from {code_url}: {e}")
            return None

        if not code or not code.strip():
            logger.warning(f"Empty scraper code for {s_id} from {code_url}")
            return None

        declared_catalogs = info.get("catalogs")
        if not isinstance(declared_catalogs, list):
            declared_catalogs = []

        resources = _normalize_manifest_resources(info.get("resources"))
        scraper_id = f"{manifest_url.lower()}:{s_id}"
        entry = {
            "id": scraper_id,
            "raw_id": s_id,
            "repository_url": manifest_url,
            "name": str(info.get("name") or s_id).strip(),
            "description": str(info.get("description") or "").strip(),
            "version": str(info.get("version") or "1.0.0").strip(),
            "filename": filename,
            "supported_types": info.get("supportedTypes") or ["movie", "tv"],
            "enabled": bool(info.get("enabled", True)),
            "manifest_enabled": bool(info.get("enabled", True)),
            "has_settings": bool(info.get("hasSettings", False)),
            "logo": info.get("logo"),
            "content_language": info.get("contentLanguage") or [],
            "formats": info.get("formats") or info.get("supportedFormats") or [],
            "supported_platforms": info.get("supportedPlatforms") or [],
            "disabled_platforms": info.get("disabledPlatforms") or [],
            "allowed_hosts": info.get("allowed_hosts") or info.get("allowedDomains") or info.get("domains") or info.get("hosts") or [],
            "resources": resources,
            "catalogs": declared_catalogs,
            "code": code,
        }
        caps = inspect_scraper_capabilities(entry)
        entry["capabilities"] = caps
        entry["has_settings"] = scraper_has_settings(entry)
        if not entry["resources"] and caps.get("resources"):
            entry["resources"] = caps["resources"]
        if not entry["catalogs"] and caps.get("catalogs") and scraper_has_catalog(entry):
            entry["catalogs"] = caps["catalogs"]
        elif entry["catalogs"] and not scraper_has_catalog(entry):
            entry["catalogs"] = []
        return entry

    with ThreadPoolExecutor(max_workers=min(len(raw_scrapers), 3)) as ex:
        futures = [ex.submit(_fetch_one_scraper, s) for s in raw_scrapers]
        for f in as_completed(futures):
            try:
                res = f.result()
                if res:
                    scrapers.append(res)
            except Exception as e:
                logger.warning(f"Unexpected error fetching scraper entry: {e}")

    repo_info = {
        "manifest_url": manifest_url,
        "name": repo_name,
        "version": repo_version,
        "description": repo_desc,
        "scraper_count": len(scrapers),
        "last_updated": time.time(),
        "error_message": None,
    }

    return repo_info, scrapers


def install_repository(raw_url):
    """
    Synchronously install a repository by URL.
    Returns (success: bool, message: str, repo_info: dict | None).
    """
    try:
        manifest_url = normalize_manifest_url(raw_url)
    except Exception as e:
        return False, f"Invalid repository URL: {e}", None

    existing = [r for r in get_installed_repositories() if r.get("manifest_url") == manifest_url]
    if existing:
        return False, "Plugin repository is already installed", existing[0]

    try:
        repo_info, scrapers = fetch_repository_data(manifest_url)
    except Exception as e:
        logger.error(f"Failed to install plugin repository {manifest_url}: {e}")
        return False, f"Failed to install repository: {e}", None

    # Save to database
    clear_scraper_cooldown()
    database.save_plugin_repository(repo_info)
    database.save_plugin_scrapers(scrapers, replace_for_repo=manifest_url)

    logger.info(f"Installed plugin repository '{repo_info['name']}' with {len(scrapers)} scrapers")
    return True, f"Installed {repo_info['name']} ({len(scrapers)} providers)", repo_info


def remove_repository(manifest_url):
    """Remove an installed repository and its scrapers."""
    clear_scraper_cooldown()
    database.remove_plugin_repository(manifest_url)
    logger.info(f"Removed plugin repository {manifest_url}")


def refresh_repository(manifest_url):
    """
    Refresh a repository and its scrapers while preserving user toggle states.
    Returns (success: bool, message: str, repo_info: dict | None).
    """
    clear_scraper_cooldown()
    try:
        repo_info, new_scrapers = fetch_repository_data(manifest_url)
    except Exception as e:
        logger.error(f"Failed to refresh plugin repository {manifest_url}: {e}")
        # Mark error on existing repo
        for r in get_installed_repositories():
            if r.get("manifest_url") == manifest_url:
                r["error_message"] = str(e)
                database.save_plugin_repository(r)
                break
        return False, f"Failed to refresh: {e}", None

    # Preserve previous user enabled states; default to manifest enabled for new scrapers
    prev_scrapers = {s["id"]: s for s in get_all_scrapers()}
    for s in new_scrapers:
        old = prev_scrapers.get(s["id"])
        if old is not None:
            s["enabled"] = bool(old.get("enabled", s.get("manifest_enabled", True)))
        else:
            s["enabled"] = bool(s.get("manifest_enabled", True))

    database.save_plugin_repository(repo_info)
    database.save_plugin_scrapers(new_scrapers, replace_for_repo=manifest_url)

    logger.info(f"Refreshed plugin repository '{repo_info['name']}' ({len(new_scrapers)} scrapers)")
    return True, f"Refreshed {repo_info['name']}", repo_info


# Nuvio refreshes installed repositories every 6 h so scraper code fixes reach
# users without a manual refresh (PLUGIN_REPOSITORY_REFRESH_INTERVAL_MS).
REPOSITORY_REFRESH_INTERVAL_SECONDS = 6 * 60 * 60
_AUTO_REFRESH_LOCK = threading.Lock()


def is_repository_refresh_due(repo, now=None):
    try:
        last = float((repo or {}).get("last_updated") or 0)
    except (TypeError, ValueError):
        last = 0.0
    now = time.time() if now is None else now
    return last <= 0 or now - last >= REPOSITORY_REFRESH_INTERVAL_SECONDS


def refresh_due_repositories(is_cancelled=None):
    """
    Refresh installed repositories whose last update is older than 6 h.
    Runs one repository at a time on the calling (background) thread so the
    request pacing in `_http_get_text` is respected. Returns refreshed count.
    """
    if not is_plugins_enabled():
        return 0
    if not _AUTO_REFRESH_LOCK.acquire(blocking=False):
        return 0  # a refresh pass is already running
    refreshed = 0
    try:
        for repo in get_installed_repositories():
            if is_cancelled and is_cancelled():
                break
            manifest_url = (repo or {}).get("manifest_url")
            if not manifest_url or not is_repository_refresh_due(repo):
                continue
            ok, _msg, _info = refresh_repository(manifest_url)
            if ok:
                refreshed += 1
    finally:
        _AUTO_REFRESH_LOCK.release()
    return refreshed


# --- Scraper Execution ---


def _failure_reason(scraper_error, stderr):
    """What to tell the user about a scraper without streams (provider_failures)."""
    if scraper_error == SCRAPER_ERROR_TIMEOUT:
        return provider_failures.TIMEOUT
    if scraper_error == SCRAPER_ERROR_EMPTY:
        return provider_failures.from_output(stderr)
    return provider_failures.from_output(stderr) or provider_failures.ERROR


def execute_scraper(scraper, tmdb_id, media_type, season=None, episode=None, timeout=25, expected_title=None):
    """
    Executes a single scraper JS code in the sandboxed runner.
    Returns a list of raw stream dictionaries.

    On failure, returns an empty list.  Callers that need to distinguish
    failure reasons can inspect the ``_scraper_error`` attribute attached to
    the returned list object.  Possible values:

      - ``SCRAPER_ERROR_NO_RUNTIME`` – sandbox-capable Deno not found on the system
      - ``SCRAPER_ERROR_NO_CODE``    – scraper has no downloaded code
      - ``SCRAPER_ERROR_TIMEOUT``    – JS process exceeded *timeout* seconds
      - ``SCRAPER_ERROR_CRASH``      – runner exited with non-zero status
      - ``SCRAPER_ERROR_INVALID_JSON`` – runner produced unparseable output
      - ``SCRAPER_ERROR_EMPTY``      – runner returned a valid empty array

    A normal non-empty result list has ``_scraper_error = None``.
    """
    stderr = ""

    def _err(reason, streams=None):
        # Use a tagged list subclass so the caller can distinguish failure
        # reasons without breaking `isinstance(result, list)` checks.
        class _ErrorList(list):
            pass

        result = _ErrorList(streams or [])
        result._scraper_error = reason
        result._failure = _failure_reason(reason, stderr)
        return result

    cmd = None if _js_host is not None else build_scraper_command(scraper)
    if not cmd and _js_host is None:
        logger.warning(
            "Cannot execute scraper %r: No sandbox-capable Deno runtime found on this system.",
            scraper.get("name"),
        )
        return _err(SCRAPER_ERROR_NO_RUNTIME)

    code = scraper.get("code")
    if not code:
        logger.warning(
            "Scraper %r has no downloaded code; refresh its repository.",
            scraper.get("name"),
        )
        return _err(SCRAPER_ERROR_NO_CODE)

    tmdb_id_str = plugin_content_id(tmdb_id, season=season, episode=episode)
    if not tmdb_id_str or tmdb_id_str.lower() in ("none", "null"):
        return _err(SCRAPER_ERROR_EMPTY)

    norm_type = normalize_media_type(media_type)
    js_media_type = js_plugin_media_type(
        norm_type,
        scraper.get("supported_types"),
        season=season,
        episode=episode,
    )
    # Scraper repositories are third-party code. Keep user-configured keys in
    # the application and pass only the public built-in key for compatibility.
    tmdb_key = tmdb_helper.DEFAULT_TMDB_API_KEY

    payload = {
        "action": "getStreams",
        "code": code,
        "scraperId": scraper.get("id"),
        "tmdbId": tmdb_id_str,
        "mediaType": js_media_type,
        "season": season,
        "episode": episode,
        "settings": get_scraper_settings(scraper.get("id")),
        "tmdbApiKey": tmdb_key,
        # One slow request may use most of the provider timeout, not all of
        # it: the scraper still needs time to try its fallback.
        "requestTimeoutMs": int(float(timeout) * 750),
    }

    def _unwrap_items(parsed):
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            for key in ("streams", "results", "data"):
                val = parsed.get(key)
                if isinstance(val, list):
                    return val
        return None

    scraper_id = scraper.get("id")
    started_at = time.monotonic()
    try:
        returncode, stdout, stderr = _run_scraper_process(scraper, payload, timeout=timeout, cmd=cmd)

        if returncode != 0:
            if stderr:
                logger.warning(
                    "Scraper %r exited with code %d. stderr: %s",
                    scraper.get("name"),
                    returncode,
                    stderr[:300],
                )
            else:
                logger.warning(
                    "Scraper %r exited with code %d (no stderr).",
                    scraper.get("name"),
                    returncode,
                )
            if not stdout.strip():
                _record_scraper_failure(scraper_id, SCRAPER_ERROR_CRASH)
                return _err(SCRAPER_ERROR_CRASH)

        # The runner outputs the JSON array on the last line of stdout.
        lines = [line.strip() for line in stdout.strip().split("\n") if line.strip()]
        if not lines:
            logger.debug(
                "Scraper %r produced no output for TMDB %s (%s).",
                scraper.get("name"),
                tmdb_id,
                norm_type,
            )
            _record_scraper_success(scraper_id, elapsed=time.monotonic() - started_at, stream_count=0)
            return _err(SCRAPER_ERROR_EMPTY)

        # Find the last valid JSON line.
        selected_title = _extract_scraper_selected_title(lines)

        def _raw_items_include_torrent(items):
            for item in items:
                if not isinstance(item, dict):
                    continue
                raw_url = item.get("url")
                if isinstance(raw_url, dict):
                    raw_url = raw_url.get("url")
                url_text = str(raw_url or "").strip().lower()
                if (
                    item.get("infoHash")
                    or item.get("info_hash")
                    or item.get("magnet")
                    or str(item.get("stream_type") or "").lower() == "torrent"
                    or url_text.startswith("magnet:")
                    or url_text.split("?", 1)[0].endswith(".torrent")
                    or (item.get("is_http") is False and (item.get("seeders") or item.get("seeds")))
                ):
                    return True
            return False

        for line in reversed(lines):
            if (line.startswith("[") and line.endswith("]")) or (line.startswith("{") and line.endswith("}")):
                try:
                    items = _unwrap_items(json.loads(line))
                    if items is not None:
                        if (
                            expected_title
                            and selected_title
                            and items
                            and not is_torrent_capable_scraper(scraper)
                        ):
                            from . import api
                            selected_title_matches = api.strict_stream_title_matches(
                                expected_title,
                                selected_title,
                                extra_ignored_words={
                                    get_scraper_provider_name(scraper),
                                    scraper.get("name") or "",
                                },
                            )
                            if not selected_title_matches:
                                logger.warning(
                                    "Discarding mismatched direct results from scraper %r: selected %r for expected %r",
                                    scraper.get("name"),
                                    selected_title,
                                    expected_title,
                                )
                                items = [item for item in items if _raw_items_include_torrent([item])]
                                if not items:
                                    return _err(SCRAPER_ERROR_EMPTY)
                        formatted = _format_scraper_results(items, scraper, queried_tmdb_id=tmdb_id)
                        _record_scraper_success(
                            scraper_id,
                            elapsed=time.monotonic() - started_at,
                            stream_count=len(formatted),
                        )
                        if not formatted:
                            return _err(SCRAPER_ERROR_EMPTY, formatted)
                        return formatted
                except json.JSONDecodeError:
                    pass

        # Fallback: try to parse entire stdout as JSON.
        try:
            items = _unwrap_items(json.loads(stdout.strip()))
            if items is not None:
                formatted = _format_scraper_results(items, scraper, queried_tmdb_id=tmdb_id)
                _record_scraper_success(
                    scraper_id,
                    elapsed=time.monotonic() - started_at,
                    stream_count=len(formatted),
                )
                if not formatted:
                    return _err(SCRAPER_ERROR_EMPTY, formatted)
                return formatted
        except json.JSONDecodeError:
            pass

        logger.warning(
            "Scraper %r returned output that could not be parsed as a JSON array. "
            "First 200 chars: %r",
            scraper.get("name"),
            stdout[:200],
        )
        _record_scraper_failure(scraper_id, SCRAPER_ERROR_INVALID_JSON)
        return _err(SCRAPER_ERROR_INVALID_JSON)

    except subprocess.TimeoutExpired:
        logger.info(
            "Scraper %r timed out after %ds for TMDB %s (%s).",
            scraper.get("name"),
            timeout,
            tmdb_id,
            norm_type,
        )
        _record_scraper_failure(scraper_id, SCRAPER_ERROR_TIMEOUT)
        return _err(SCRAPER_ERROR_TIMEOUT)
    except Exception as e:
        logger.warning(
            "Unexpected error executing scraper %r: %s: %s",
            scraper.get("name"),
            type(e).__name__,
            e,
        )
        _record_scraper_failure(scraper_id, SCRAPER_ERROR_CRASH)
        return _err(SCRAPER_ERROR_CRASH)


_INVISIBLE_CHARS_RE = re.compile(r"[\ufeff\u200b\u200c\u200d\u2060]+")


def _format_scraper_results(raw_items, scraper, queried_tmdb_id=None):
    """Convert raw scraper output into PopcornBox stream dictionary entries."""
    formatted = []
    provider_name = get_scraper_provider_name(scraper)
    provider_names = [provider_name]
    for duplicate_name in scraper.get("_duplicate_provider_names", []):
        if duplicate_name and duplicate_name not in provider_names:
            provider_names.append(duplicate_name)
    default_name = scraper.get("name") or "Plugin"

    def _text(value):
        if value is None:
            return ""
        return _INVISIBLE_CHARS_RE.sub("", str(value)).strip()

    for item in raw_items:
        if not isinstance(item, dict):
            continue

        url = item.get("url")
        if isinstance(url, dict):
            url = url.get("url")
        url = _text(url)
        magnet = _text(item.get("magnet"))
        if not url and magnet:
            url = magnet
        external_url = _text(item.get("externalUrl"))
        info_hash = _text(item.get("infoHash"))
        if not info_hash and magnet.lower().startswith("magnet:"):
            m_hash = re.search(r"xt=urn:btih:([A-Za-z0-9]{32,40})", magnet, re.I)
            if m_hash:
                info_hash = m_hash.group(1)
        yt_id = _text(item.get("ytId"))
        # Nuvio scrapers may return direct URLs, magnet URIs, torrent hashes,
        # external links, or YouTube IDs. Accept every playable source shape here.
        if not any((url, external_url, info_hash, yt_id)):
            continue

        if url and url.startswith(("http://", "https://")):
            url = url.replace(" ", "%20")
        if external_url and external_url.startswith(("http://", "https://")):
            external_url = external_url.replace(" ", "%20")

        name = _text(item.get("name") or item.get("provider")) or default_name
        title = _text(item.get("title"))
        quality = _text(item.get("quality"))
        size = _text(item.get("size"))
        language = _text(item.get("language"))

        behavior_hints = item.get("behaviorHints")
        if not isinstance(behavior_hints, dict):
            behavior_hints = {}
        else:
            behavior_hints = dict(behavior_hints)

        headers = item.get("headers")
        if isinstance(headers, dict):
            headers = dict(headers)
        else:
            headers = {}
        if not headers:
            bh_req = (behavior_hints.get("proxyHeaders") or {}).get("request") if isinstance(behavior_hints.get("proxyHeaders"), dict) else None
            if isinstance(bh_req, dict) and bh_req:
                headers = dict(bh_req)
            elif isinstance(behavior_hints.get("headers"), dict) and behavior_hints.get("headers"):
                headers = dict(behavior_hints["headers"])

        raw_subtitles = item.get("subtitles")
        subtitles = []
        if isinstance(raw_subtitles, list):
            for sub in raw_subtitles:
                if isinstance(sub, str) and sub.strip():
                    subtitles.append({"url": sub.strip(), "lang": "und", "language": "und"})
                elif isinstance(sub, dict):
                    sub_url = _text(sub.get("url") or sub.get("src"))
                    if not sub_url:
                        continue
                    sub_lang = _text(sub.get("lang") or sub.get("language") or sub.get("srclang") or "und")
                    sub_label = _text(sub.get("label") or sub.get("name") or sub.get("title") or sub_lang)
                    s_entry = dict(sub)
                    s_entry["url"] = sub_url
                    s_entry.setdefault("lang", sub_lang)
                    s_entry.setdefault("language", sub_lang)
                    if sub_label:
                        s_entry.setdefault("label", sub_label)
                        s_entry.setdefault("name", sub_label)
                    subtitles.append(s_entry)

        sources = item.get("sources")
        if not isinstance(sources, list):
            sources = []

        desc_parts = [p for p in [quality, size, language] if p]
        desc_line = " • ".join(desc_parts)
        if desc_line and desc_line not in title:
            if title:
                full_title = f"{title}\n{desc_line}"
            else:
                full_title = desc_line
        else:
            full_title = title or name

        raw_filename = _text(item.get("filename"))
        if raw_filename and not behavior_hints.get("filename"):
            behavior_hints["filename"] = raw_filename
        if headers:
            # Proxy / HTTP headers. Merge with any hints the scraper supplied
            # instead of replacing them outright.
            proxy_headers = behavior_hints.get("proxyHeaders")
            if not isinstance(proxy_headers, dict):
                proxy_headers = {}
            else:
                proxy_headers = dict(proxy_headers)
            request_headers = proxy_headers.get("request")
            if not isinstance(request_headers, dict):
                request_headers = {}
            else:
                request_headers = dict(request_headers)
            request_headers.update(headers)
            proxy_headers["request"] = request_headers
            behavior_hints["proxyHeaders"] = proxy_headers
            hinted_headers = behavior_hints.get("headers")
            if not isinstance(hinted_headers, dict):
                hinted_headers = {}
            else:
                hinted_headers = dict(hinted_headers)
            hinted_headers.update(headers)
            behavior_hints["headers"] = hinted_headers

        formatted.append({
            "name": name,
            "title": full_title,
            "url": url,
            "externalUrl": external_url,
            "ytId": yt_id,
            "quality": quality,
            "size": size,
            "headers": headers,
            "subtitles": subtitles,
            "infoHash": info_hash,
            "fileIdx": item.get("fileIdx"),
            "sources": sources,
            "seeders": item.get("seeders"),
            "peers": item.get("peers"),
            "behaviorHints": behavior_hints,
            "addon_name": provider_name,
            "addon_names": provider_names,
            "is_nuvio_plugin": True,
            "plugin_scraper_id": scraper.get("id"),
            # Record the TMDB ID that was used to query this scraper so the
            # stream layer can discard results cached under a different item.
            "plugin_scraper_tmdb_id": str(queried_tmdb_id) if queried_tmdb_id is not None else None,
        })

    return formatted


def get_scraper_on_settings(scraper_id, timeout=10.0):
    """
    Query a scraper's `onSettings` handler in the sandboxed runner to retrieve
    its dynamic configuration UI fields. Returns a list of field dicts or [].
    """
    scraper = get_scraper(scraper_id)
    if not scraper or not scraper.get("code") or not is_runtime_available():
        return []
    payload = {
        "action": "onSettings",
        "code": scraper.get("code"),
        "scraperId": scraper.get("id"),
        "settings": get_scraper_settings(scraper.get("id")),
        "tmdbApiKey": tmdb_helper.DEFAULT_TMDB_API_KEY,
    }
    try:
        rc, stdout, _ = _run_scraper_process(scraper, payload, timeout=timeout)
        if rc == 0 and stdout.strip():
            for line in reversed([ln.strip() for ln in stdout.strip().split("\n") if ln.strip()]):
                if (line.startswith("[") and line.endswith("]")) or (line.startswith("{") and line.endswith("}")):
                    parsed = json.loads(line)
                    if isinstance(parsed, list):
                        return [x for x in parsed if isinstance(x, dict)]
                    if isinstance(parsed, dict):
                        for key in ("fields", "settings", "data", "items"):
                            val = parsed.get(key)
                            if isinstance(val, list):
                                return [x for x in val if isinstance(x, dict)]
    except Exception as e:
        logger.debug(f"Failed retrieving onSettings for {scraper.get('name')!r}: {e}")
    return []


def test_scraper(scraper_id):
    """
    Tests a scraper against a matching title for its supported types/languages.
    Returns (success: bool, stream_count: int, error_msg: str | None).
    """
    scraper = get_scraper(scraper_id)
    if not scraper:
        return False, 0, "Provider not found"
    if not is_runtime_available():
        return False, 0, "No sandbox-capable Deno runtime is available to run this provider"
    if not scraper.get("code"):
        return False, 0, "This provider has no downloaded scraper code; refresh its repository"

    clear_scraper_cooldown(scraper_id)
    tmdb_id, media_type, season, episode = _pick_test_target(scraper)

    try:
        streams = execute_scraper(scraper, tmdb_id, media_type, season=season, episode=episode, timeout=20)
        err = getattr(streams, "_scraper_error", None)
        if err in (SCRAPER_ERROR_CRASH, SCRAPER_ERROR_TIMEOUT, SCRAPER_ERROR_INVALID_JSON, SCRAPER_ERROR_NO_RUNTIME, SCRAPER_ERROR_NO_CODE):
            return False, 0, f"Scraper test failed ({err})"
        return True, len(streams), None
    except Exception as e:
        return False, 0, str(e)


# --- Stream Discovery Integration ---

def fetch_plugin_streams(tmdb_id, media_type, season=None, episode=None, on_stream_batch=None, abort_event=None):
    """
    Executes all enabled plugin scrapers in parallel and collects their streams.
    Calls on_stream_batch(streams) as each scraper finishes so the UI updates live.
    Returns the total list of streams.
    """
    if not is_plugins_enabled():
        return []

    scrapers = [
        s for s in deduplicate_scrapers(get_enabled_scrapers_for_type(media_type))
        if not is_scraper_in_cooldown(s.get("id"))
    ]
    if not scrapers:
        return []

    if abort_event and abort_event.is_set():
        return []

    logger.info(f"Querying {len(scrapers)} Nuvio plugin scrapers for TMDB {tmdb_id} ({media_type})")

    all_streams = []
    max_workers = min(len(scrapers), 6)

    def _worker(scraper):
        if abort_event and abort_event.is_set():
            return []
        res = execute_scraper(scraper, tmdb_id, media_type, season=season, episode=episode, timeout=25)
        return res

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        future_map = {ex.submit(_worker, s): s for s in scrapers}
        for f in as_completed(future_map):
            if abort_event and abort_event.is_set():
                break
            try:
                streams = f.result()
                if streams:
                    all_streams.extend(streams)
                    if on_stream_batch and not (abort_event and abort_event.is_set()):
                        on_stream_batch(streams)
            except Exception as e:
                scraper = future_map.get(f)
                logger.debug(f"Scraper {scraper.get('name') if scraper else 'unknown'} failed: {e}")

    return all_streams


# --- Catalog Integration (Plugin-Declared Only; Zero False Positives) ---


def get_catalogs(media_type: str = "all") -> list[dict]:
    """
    Return browsable virtual catalogs for enabled Nuvio plugins with real,
    non-stub catalog handlers. Search-only providers are exposed separately.
    """
    if not is_plugins_enabled():
        return []

    norm_type = str(media_type or "all").strip().lower()
    if norm_type in ("tv", "channel", "channels", "tvchannel"):
        # Live channels to the caller; Nuvio's own "tv" means series.
        return []
    catalogs = []
    seen = set()

    for scraper in get_all_scrapers():
        if not isinstance(scraper, dict) or not scraper.get("enabled", True):
            continue
        has_catalog = scraper_has_catalog(scraper)
        has_search = scraper_has_search(scraper)
        if not has_catalog:
            continue
        if not _catalog_type_matches(scraper, norm_type):
            continue

        s_id = str(scraper.get("id") or "").strip()
        if not s_id:
            continue
        s_name = str(scraper.get("name") or s_id).strip()
        m_url = catalog_url(s_id)
        app_type = _scraper_app_media_type(scraper, norm_type)
        default_genres = database.get_available_genres(app_type if app_type != "all" else "movie")

        declared = _resolve_scraper_catalog_entries(scraper)
        sections = []
        if declared:
            for entry in declared:
                if not isinstance(entry, dict):
                    continue
                c_id = str(entry.get("id") or entry.get("catalog_id") or "").strip()
                c_name = str(entry.get("name") or entry.get("catalog_name") or c_id.title()).strip()
                c_type = str(entry.get("type") or app_type).strip().lower()
                if c_type == "tv":
                    c_type = "series"
                if norm_type in ("movie", "series", "anime") and c_type not in ("", "all", norm_type):
                    if not (norm_type == "movie_series" and c_type in ("movie", "series")):
                        continue
                if not c_id:
                    continue
                sec_genres = entry.get("genres")
                if not isinstance(sec_genres, list):
                    sec_genres = default_genres
                sec_extra = entry.get("extraSupported")
                if not isinstance(sec_extra, list):
                    sec_extra = ["genre", "year", "skip"]
                    if has_search:
                        sec_extra.append("search")
                elif not has_search:
                    sec_extra = [
                        extra for extra in sec_extra
                        if str(
                            (extra.get("name") if isinstance(extra, dict) else extra) or ""
                        ).strip().casefold() != "search"
                    ]
                sections.append((c_id, c_name, c_type or app_type, sec_genres, sec_extra))
        else:
            # Plugins without sections still get a virtual search target. Only
            # advertise search when the runtime can invoke an actual handler.
            sec_extra = ["genre", "year", "skip"]
            if has_search:
                sec_extra.append("search")
            sections.append(("popular", "Catalog", app_type, default_genres, sec_extra))

        for cid, cname, sec_type, sec_genres, sec_extra in sections:
            key = (s_id, cid, sec_type)
            if key in seen:
                continue
            seen.add(key)
            catalogs.append({
                "addon_name": s_name,
                "repository_url": scraper.get("repository_url") or "",
                "manifest_url": m_url,
                "plugin_id": s_id,
                "catalog_id": cid,
                "catalog_name": cname,
                "display_name": f"{s_name} - {cname}",
                "genres": list(sec_genres),
                "extra": [
                    {"name": "genre", "isRequired": False, "options": list(sec_genres)},
                    {"name": "year", "isRequired": False},
                ],
                "extraSupported": list(sec_extra),
                "type": sec_type,
                "supports_pagination": True,
                "_source": "nuvio_plugin",
            })

    return catalogs


def get_search_catalogs(media_type: str = "all") -> list[dict]:
    """Return enabled Nuvio search targets without exposing search-only plugins to Discover."""
    if not is_plugins_enabled():
        return []

    norm_type = str(media_type or "all").strip().lower()
    catalogs = []
    seen = set()
    for cat in get_catalogs(media_type):
        extras = cat.get("extraSupported") or []
        if any(str(extra or "").strip().casefold() == "search" for extra in extras):
            key = (cat.get("manifest_url"), cat.get("catalog_id"), cat.get("type"))
            seen.add(key)
            catalogs.append(cat)

    for scraper in get_all_scrapers():
        if not isinstance(scraper, dict) or not scraper.get("enabled", True):
            continue
        if scraper_has_catalog(scraper) or not scraper_has_search(scraper):
            continue
        if not _catalog_type_matches(scraper, norm_type):
            continue

        scraper_id = str(scraper.get("id") or "").strip()
        if not scraper_id:
            continue
        app_type = _scraper_app_media_type(scraper, norm_type)
        declared = _resolve_scraper_catalog_entries(scraper)
        sections = []
        if isinstance(declared, list) and declared:
            for entry in declared:
                if not isinstance(entry, dict):
                    continue
                catalog_id = str(entry.get("id") or entry.get("catalog_id") or "").strip()
                catalog_type = str(entry.get("type") or app_type).strip().lower()
                if catalog_type == "tv":
                    catalog_type = "series"
                if not catalog_id:
                    continue
                if norm_type in ("movie", "series", "anime") and catalog_type not in ("", "all", norm_type):
                    continue
                sections.append((
                    catalog_id,
                    str(entry.get("name") or entry.get("catalog_name") or catalog_id.title()).strip(),
                    catalog_type or app_type,
                ))
        else:
            sections.append(("popular", "Search", app_type))

        for catalog_id, catalog_name, catalog_type in sections:
            key = (catalog_url(scraper_id), catalog_id, catalog_type)
            if key in seen:
                continue
            seen.add(key)
            name = str(scraper.get("name") or scraper_id).strip()
            catalogs.append({
                "addon_name": name,
                "repository_url": scraper.get("repository_url") or "",
                "manifest_url": catalog_url(scraper_id),
                "plugin_id": scraper_id,
                "catalog_id": catalog_id,
                "catalog_name": catalog_name,
                "display_name": f"{name} - {catalog_name}",
                "extra": [{"name": "search", "isRequired": False}],
                "extraSupported": ["search"],
                "type": catalog_type,
                "supports_pagination": True,
                "_source": "nuvio_plugin",
            })

    return catalogs


def execute_scraper_catalog(
    scraper,
    catalog_id="popular",
    media_type="all",
    page=1,
    genre="",
    query="",
    timeout=10.0,
    year="",
    is_cancelled=None,
):
    """
    Query a Nuvio plugin's sandboxed `getCatalog` / `search` handler.
    Returns raw item list or [].
    """
    if not isinstance(scraper, dict) or not scraper.get("code"):
        return []
    if not is_runtime_available():
        return []

    query_text = str(query or "").strip()
    action = "search" if query_text else "getCatalog"
    req_type = str(media_type or "all").strip().lower()
    norm_type = normalize_media_type(req_type if req_type not in ("", "all", "movie_series") else "movie")
    page_num = max(1, int(page or 1))
    payload = {
        "action": action,
        "code": scraper.get("code"),
        "scraperId": scraper.get("id"),
        "catalogId": str(catalog_id or "popular"),
        "mediaType": norm_type,
        "page": page_num,
        "skip": (page_num - 1) * 24,
        "genre": str(genre or ""),
        "year": str(year or ""),
        "query": query_text,
        "settings": get_scraper_settings(scraper.get("id")),
        "tmdbApiKey": tmdb_helper.DEFAULT_TMDB_API_KEY,
    }
    try:
        rc, stdout, _ = _run_scraper_process(
            scraper, payload, timeout=timeout, is_cancelled=is_cancelled
        )
        if rc != 0 or not stdout.strip():
            return []
        for line in reversed([ln.strip() for ln in stdout.strip().split("\n") if ln.strip()]):
            if (line.startswith("[") and line.endswith("]")) or (line.startswith("{") and line.endswith("}")):
                parsed = json.loads(line)
                if isinstance(parsed, list):
                    return parsed
                if isinstance(parsed, dict):
                    for key in ("metas", "items", "catalog", "results", "data", "streams"):
                        val = parsed.get(key)
                        if isinstance(val, list):
                            return val
    except Exception as e:
        logger.debug(f"Catalog execution failed for {scraper.get('name')!r}: {e}")
    return []


def fetch_catalog_items(
    scraper_id: str,
    catalog_id: str = "popular",
    media_type: str = "all",
    genre: str = "",
    page: int = 1,
    limit: int = 24,
    query: str = None,
    is_cancelled=None,
    year: str = None,
    extra_filters: dict = None,
) -> list[dict]:
    """
    Fetch catalog items exclusively from an enabled Nuvio plugin's sandboxed
    `getCatalog` / `search` handler. Never falls back to synthetic TMDB rows.
    """
    if is_cancelled and is_cancelled():
        return []
    if not is_plugins_enabled():
        return []

    scraper = get_scraper(scraper_id)
    if not scraper or not scraper.get("enabled", True):
        return []
    query_text = str(query or "").strip()
    if query_text:
        if not scraper_has_search(scraper):
            return []
    elif not scraper_has_catalog(scraper):
        return []

    provider_name = scraper.get("name") or "Nuvio"
    year_val = year or (extra_filters.get("year") if isinstance(extra_filters, dict) else None)
    raw_plugin_items = execute_scraper_catalog(
        scraper,
        catalog_id=catalog_id,
        media_type=media_type,
        page=page,
        genre=genre,
        query=query_text,
        year=str(year_val or ""),
        is_cancelled=is_cancelled,
    )
    if not raw_plugin_items or (is_cancelled and is_cancelled()):
        return []

    normalized = []
    seen_ids = set()
    for raw in raw_plugin_items:
        if is_cancelled and is_cancelled():
            break
        item = _normalize_plugin_catalog_item(raw, media_type, provider_name)
        if item and item["id"] not in seen_ids:
            seen_ids.add(item["id"])
            normalized.append(item)
            if len(normalized) >= limit:
                break

    return normalized
