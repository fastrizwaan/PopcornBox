"""
Custom Drop-in Python Plugins Support for PopcornBox.
Provides a safe, decoupled architecture for loading user-supplied Python scrapers
from the local user directory without bundling proprietary or legal-risk scrapers
in the core application.
"""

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

logger = logging.getLogger("PopcornBox.CustomPlugins")

_LOAD_LOCK = threading.Lock()
_LOADED_SCRAPERS = {}  # {scraper_id: scraper_instance}
_LOADED_MODULES = {}   # {filename: module}
_SCRAPERS_LOADED = False
_LOADED_BASE_DIR = None
_LOADED_COUNT = 0
_PRELOAD_INFLIGHT = False

RUNNER_FILENAME = "custom_plugins_runner.py"


def get_runner_path() -> str:
    """Return the absolute path to the isolated custom_plugins_runner.py script."""
    module_dir = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(module_dir, RUNNER_FILENAME)
    if os.path.exists(candidate):
        return candidate

    alt_paths = [
        os.path.join("/app/share/popcorn-box/popcornbox", RUNNER_FILENAME),
        os.path.join("/usr/share/popcorn-box/popcornbox", RUNNER_FILENAME),
        os.path.join("/usr/local/share/popcorn-box/popcornbox", RUNNER_FILENAME),
        os.path.join("/app/share/popcorn-box/cine", RUNNER_FILENAME),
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


def is_sandbox_available() -> bool:
    """Whether plugin calls run in a flatpak-spawn --sandbox (probed once)."""
    global _SANDBOX_AVAILABLE
    if os.environ.get("POPCORNBOX_PLUGIN_SANDBOX", "").strip() == "0":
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
            _SANDBOX_AVAILABLE = ok
            if ok:
                logger.info("Custom plugins run in a flatpak-spawn sandbox (network only, no file access)")
        return _SANDBOX_AVAILABLE


def runner_command() -> list:
    """The command that starts one plugin runner."""
    python = sys.executable or "python3"
    runner = get_runner_path()
    if is_sandbox_available():
        return [
            shutil.which("flatpak-spawn") or "flatpak-spawn", "--sandbox", "--directory=/",
            "--env=PYTHONDONTWRITEBYTECODE=1",
            python, "-s", runner,
        ]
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

    def __repr__(self):
        return f"<PluginHandle {self.id} ({self._filename})>"


README_CONTENT = """# PopcornBox Custom Plugins Directory

Put standalone Python (.py) plugin files in this folder. PopcornBox discovers
them automatically and uses them for streams and/or browsable catalogs.
Files whose names start with "_" or "." are ignored.

Name each file after its source, in lowercase: bollyflix.py, yts.py,
internet_archive.py (not bollyflix_scraper.py). The plugin's `name` attribute
is the [tag] after each of its streams in the stream list, e.g. "[BollyFlix]",
so give it the source's proper spelling; start each stream's own "name" with
the same spelling ("BollyFlix 1080p (HubCloud)").

To install several plugins at once, use Preferences > Custom Plugins >
Import Plugins and pick a .zip: every .py plugin inside it is copied here,
replacing older copies of the same plugin even if the file was renamed.
"Install from URL" does the same for a link to a .zip or .py: https://...,
file:///path/to/plugins.zip, or a GitHub file page (github.com/.../blob/...).
It downloads once; it does not check the link for updates later.

Each plugin can be switched on/off in Preferences > Custom Plugins, and its
Stream and Catalog roles can be toggled separately.

Plugins can also come from a repository: Preferences > Custom Plugins >
Repositories > "Add repository" takes the URL of a manifest.json (see
section 6). Repository plugins are kept in repos/<name>/ inside this folder;
don't edit them there, a repository update replaces them. To change one,
copy it up into this folder: a plugin here wins over a repository plugin with
the same id.

In the Flatpak every plugin runs in a sandbox: it can use the network, but it
sees none of your files, not even this folder. A writable /tmp is the only
place it can store anything, and that is wiped after each call.


## 1. Rules every plugin must follow

- ONE FILE, FULLY STANDALONE. Import only the Python standard library.
  Never import sibling files in this folder, PopcornBox modules (src, api,
  tmdb_helper, ...) or third-party packages. Copy any helper you need into
  the file itself.
- Define a class named `Scraper` (shown below).
- Never call sys.exit(), never block forever: every network call needs a
  timeout (5-15 s). Plugins run in a separate process with a time limit.
- No side effects at import time other than defining constants/classes
  (no network requests while the file is being imported).
- Don't read or write files (no caches next to the plugin, no __file__
  lookups): the sandbox has no access to them. Keep state in memory.
- Never ask for, store or send user credentials.


## 2. The plugin contract

class Scraper:
    id = "custom.example"          # unique, starts with "custom."
    name = "Example"               # shown in the UI
    version = "1.0.0"
    description = "Movies and series from example.com"
    author = "Your name"
    media_types = ["movie", "series"]
    capabilities = ["stream", "catalog"]   # or just ["stream"] / ["catalog"]
    lookup = "id"        # ONLY if get_streams looks titles up strictly by
                         # IMDb/TMDB ID. Such streams are listed right after
                         # the opened catalog's own streams, above Stremio
                         # addons / Nuvio plugins. Leave it out otherwise.

    # Browsable sections (only if "catalog" is a capability). Mirror the
    # website's real navigation menu. Offer "genres"/"years" ONLY for
    # sections where the site really has genre/year pages; list the site's
    # own values. Leave them out otherwise.
    catalog_sections = [
        {"id": "latest-movies", "name": "All Movies", "type": "movie",
         "genres": ["Action", "Comedy"], "years": ["2026", "2025", "2011-2015"],
         "supports_pagination": True},
        {"id": "netflix", "name": "Netflix", "type": "series"},
        {"id": "adult", "name": "18+", "type": "movie", "is_adult": True},
    ]

    def get_catalog_items(self, catalog_id, media_type="movie", genre=None,
                          page=1, query=None, limit=50, year=None,
                          extra_filters=None, **kwargs):
        # Return a list of catalog items (format in section 3).
        # query = search text (search the site); page starts at 1.
        # genre / year come from the section's own lists; ignore values the
        # section does not offer instead of guessing.
        return []

    def get_streams(self, imdb_id, media_type="movie", season=None,
                    episode=None, title=None, year=None, tmdb_id=None,
                    **kwargs):
        # imdb_id is EITHER a real IMDb ID ("tt1234567") OR one of this
        # plugin's own catalog IDs ("example:https://example.com/post/").
        # For series, season and episode are integers.
        # Return a list of streams (format in section 3).
        return []

    # Optional, for plugins that search a site by name. Set
    #     wants_title_info = True
    # on the class and get_streams also receives title_info, a dict telling
    # same-named titles apart (an Indian and a Pakistani drama both named
    # "Sirf Tum"); any key may be missing or empty:
    #     {"original_language": "ur", "origin_country": ["PK"],
    #      "networks": ["Geo Entertainment"], "cast": ["Anmol Baloch", ...],
    #      "year": "2023"}

    def get_item_ids(self, item_id):
        # Optional. item_id is one of this plugin's own catalog IDs. Return
        # the IDs its page names, {"imdb_id": "tt...", "tmdb_id": "123",
        # "type": "movie" or "series"} (either ID may be missing), or {}.
        # PopcornBox uses them for the card's details. Without this method
        # it reads the page itself for a single imdb.com/title/tt... link.
        return {}


## 3. Data formats

Catalog item (from get_catalog_items):
    {
        "id": "example:https://example.com/some-movie-2025/",
        "title": "Some Movie",            # clean title, no release tags
        "year": "2025",
        "type": "movie",                  # or "series"
        "medium_cover_image": "https://.../poster.jpg",
        "background": "https://.../backdrop.jpg",   # optional
        "genres": ["Action"],                       # optional
        "rating": "7.1",                            # optional
    }
  The "id" MUST be "<prefix>:<page url>" where <prefix> is the plugin id
  without "custom." (or the plugin name, lowercase, no spaces). That is how
  PopcornBox sends the card back to this plugin's get_streams().

Stream (from get_streams):
    {
        "name": "Example 1080p HubCloud",       # provider + quality + server
        "title": "Some Movie (2025) 1080p | 2.1 GB",
        "url": "https://cdn.example.com/file.mkv",   # direct HTTP/HLS link
        # or "infoHash": "<40 hex chars>"  /  "magnet": "magnet:?xt=..."
        "quality": "1080p",                # 2160p / 1080p / 720p / 480p
        "size": "2.1 GB",                  # optional
        "headers": {"Referer": "https://example.com/"},  # if the CDN needs them
        "is_hls": False,                   # True for .m3u8
        "subtitles": [],                   # optional
    }
  Always set "quality" from the site's own label for THAT file (the button
  text or the heading above it, e.g. "720p Download Links [1.4GB]"). Never
  default every link to one quality.


## 4. Accuracy and safety (most important)

A wrong match can play an unrelated or even adult film in front of a family.
When in doubt, return NOTHING rather than a guess.

- IDs ONLY. A plugin may serve streams for a title that is not its own
  catalog card only when it can PROVE the match by IMDb/TMDB ID: e.g. the
  post page links imdb.com/title/<the requested imdb_id>. Reject pages that
  list several different IMDb IDs (collections).
- Never pick a stream source by title text, title + year, or title + season.
  Real example: "Love" (2016 series) matched "Love" (2015), an explicit film,
  because title and year looked close. Many films share a name.
- If the website has no IMDb/TMDB IDs, the plugin serves ONLY its own catalog
  cards (ids "<prefix>:<url>") and returns [] for everything else.
- Stream list order in PopcornBox: (1) the opened catalog card's own plugin,
  (2) custom plugins with lookup = "id", (3) providers whose catalog is keyed
  by IMDb/TMDB IDs and were queried by that ID, (4) other results looked up by
  IMDb/TMDB ID, (5) results whose release name contains the full title,
  (6) the rest. Title-searching custom plugins never rank above ID-based
  results; they only lead within tiers 5 and 6. A wrong match from a
  title-searching source therefore sinks down.
- Exact title matching is still useful for the catalog SEARCH box, never for
  choosing which film's streams to play.
- Adult content: never return adult pages (18+, Ullu, HotShots, erotic,
  XXX, ...) for a normal title. Check the post name, URL and the post's own
  category tags, not the site menu. Mark adult catalog sections with
  "is_adult": True.
- Sites change domains often. Keep the base URL in one constant and follow
  redirects; if the site publishes its current domain somewhere, read it.


## 5. Testing

- In PopcornBox: Preferences > Custom Plugins > Refresh, then press "Test"
  on your plugin. Open one of its catalog cards and check the streams.
- From a terminal (inside this folder):
      python3 -c "import importlib.util as u; s=u.spec_from_file_location('p','example.py'); m=u.module_from_spec(s); s.loader.exec_module(m); sc=m.Scraper(); print(sc.get_catalog_items(sc.catalog_sections[0]['id'])[:2]); print(sc.get_streams('tt1375666', 'movie', title='Inception', year='2010'))"
- Check: correct qualities, no wrong films (try a short common title such as
  "Love" with a year), no adult results for normal titles, page 2 works.


## 6. Publishing a repository

Put the .py files and a manifest.json in one folder on a web server (a
GitHub repository works: add https://github.com/<user>/<repo>, and its
main branch's manifest.json is used):

{
  "type": "popcornbox-python",
  "name": "My Plugins",
  "version": "1.2.0",
  "author": "Your name",
  "description": "Indian and Pakistani sites",
  "plugins": [
    {
      "id": "custom.bollyflix",        # the plugin's own Scraper.id
      "name": "BollyFlix",
      "filename": "bollyflix.py",      # relative to manifest.json, or a full URL
      "version": "1.3.0",              # raise it with every change
      "sha256": "<sha256sum of the file>",   # optional, checked when given
      "capabilities": ["stream", "catalog"],
      "media_types": ["movie", "series"],
      "minAppVersion": "3.3"           # optional
    }
  ]
}

(JSON has no comments: leave the "# ..." notes out.)

PopcornBox checks installed repositories every few hours and lists what
changed; the user decides when to update. A plugin is offered as an update
when its "version" or "sha256" changes. A plugin removed from the manifest
is removed on the next update. If any file fails its sha256 check, or is not
valid Python, the whole update is refused and the installed plugins are kept.

Update the sha256 values with:
    sha256sum *.py


## 7. AI prompt: create a plugin for a website

Copy everything between the lines into an AI assistant, replacing the
<...> placeholders. Paste this whole README above it so the AI has the
contract, or attach the file.

------------------------------------------------------------------------
You are writing a PopcornBox custom scraper plugin: one standalone Python 3
file that follows the "PopcornBox Custom Plugins" README I pasted above,
exactly (class Scraper, attributes, method signatures, data formats).

Website: <https://example.com>
Plugin id / name: <custom.example> / <Example>
Capabilities wanted: <stream and catalog | stream only | catalog only>
Content: <movies / series / both>, language(s): <e.g. Hindi, English>

Do this:
1. Study the website first: its navigation menu (categories, OTT platforms,
   languages, quality/size lists), genre and year pages, the search URL, the
   listing-page markup, the post-page markup and where the download/watch
   links are. Fetch real pages; do not guess URLs.
2. catalog_sections: mirror the real menu. Add "genres"/"years" only to
   sections that have real genre/year pages, using the site's own values.
   Support pagination (/page/N/ or the site's scheme) and search.
3. get_catalog_items: return items in the documented format with clean
   titles, years, posters, type, and id = "<prefix>:<post url>".
4. get_streams:
   - If imdb_id is this plugin's own "<prefix>:<url>", open that post.
   - Otherwise (imdb_id is "tt..."), search the site by title and accept a
     result ONLY if the post's own IMDb link equals imdb_id. Never accept a
     result by title, year or season text alone. If the site shows no
     IMDb/TMDB IDs at all, return [] for anything that is not this plugin's
     own catalog id.
   - Follow the post's download/watch buttons through any link lockers or
     redirectors to the final file hosts, and extract direct playable
     URLs (HTTP, HLS) or torrents. Implement only hosts that work without
     a captcha or login; skip the rest quietly.
   - Label every stream with the quality and size shown for THAT file.
5. Robustness: stdlib only (urllib, re, json, html, ...), a browser-like
   User-Agent, timeouts on every request, try/except around each source so
   one broken mirror does not break the rest, and the base URL in a single
   constant.
6. Give me the complete file, then a short list of the site URLs you
   verified and anything that could not be supported.
------------------------------------------------------------------------
"""


class BaseCustomScraper:
    """Base class that custom plugins can inherit from."""
    id: str = "custom.base"
    name: str = "Base Custom Scraper"
    version: str = "1.0.0"
    description: str = ""
    author: str = ""
    media_types: list = ["movie", "series"]
    # Optional browsable sections. Each dict: {"id", "name", "type": "movie"|"series",
    # "genres": [...], "years": [...], "supports_pagination": bool}. Genre/year
    # filters are only offered for sections that list their options.
    catalog_sections: list = []
    # Optional: "id" if get_streams looks titles up strictly by IMDb/TMDB ID (never by
    # title text). Such streams are listed above title-searched sources.
    lookup: str = None
    # Optional: restrict what the plugin is used for, e.g. ["stream"] or ["catalog"].
    # When omitted, capabilities are detected from get_streams / catalog_sections.
    capabilities: list = None

    def get_streams(self, imdb_id, media_type="movie", season=None, episode=None, title=None, year=None, tmdb_id=None):
        """
        Fetch streams for the given item.
        Returns a list of dicts with keys:
          - 'name': str (e.g. 'YTS 1080p')
          - 'title': str (e.g. '1080p.BluRay | 👤 1420 | 1.85 GB')
          - 'infoHash': str (hex hash) OR 'magnet': str OR 'url': str
          - 'fileIdx': optional int
        """
        raise NotImplementedError

    def get_catalog_items(self, catalog_id, media_type="movie", genre=None, page=1, query=None):
        """
        Optional catalog fetch method. Returns a list of dicts:
        [
            {
                "id": "tt1234567",
                "title": "Movie Title",
                "year": "2024",
                "medium_cover_image": "https://...",
                "type": "movie"  # or "series"
            }
        ]
        """
        return []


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


def is_custom_plugins_enabled() -> bool:
    """Return whether custom plugins are globally enabled."""
    return bool(database.get_setting("custom_plugins_enabled", True))


def set_custom_plugins_enabled(enabled: bool):
    """Enable or disable custom plugins globally."""
    database.set_setting("custom_plugins_enabled", bool(enabled))
    database.clear_all_cached_streams_async()


def is_scraper_enabled(scraper_id: str) -> bool:
    """Check if a specific custom scraper is enabled."""
    disabled = database.get_setting("disabled_custom_scrapers", [])
    if not isinstance(disabled, list):
        disabled = []
    return str(scraper_id) not in disabled


CAPABILITY_STREAM = "stream"
CAPABILITY_CATALOG = "catalog"
ALL_CAPABILITIES = (CAPABILITY_STREAM, CAPABILITY_CATALOG)


def get_scraper_capabilities(scraper) -> list[str]:
    """Return the capabilities ("stream", "catalog") a loaded scraper provides.

    An explicit `capabilities` attribute wins; otherwise a plugin is a stream
    source when it implements get_streams, and a catalog source when it declares
    non-empty catalog_sections and implements get_catalog_items.
    """
    declared = getattr(scraper, "capabilities", None)
    if isinstance(declared, str):
        declared = [declared]
    if isinstance(declared, (list, tuple, set)):
        wanted = {str(c).strip().lower() for c in declared}
        return [c for c in ALL_CAPABILITIES if c in wanted]

    caps = []
    get_streams = getattr(type(scraper), "get_streams", None)
    if callable(get_streams) and get_streams is not BaseCustomScraper.get_streams:
        caps.append(CAPABILITY_STREAM)
    sections = getattr(scraper, "catalog_sections", None)
    if sections and isinstance(sections, (list, tuple)) and callable(getattr(scraper, "get_catalog_items", None)):
        caps.append(CAPABILITY_CATALOG)
    return caps


def _disabled_capabilities() -> dict:
    value = database.get_setting("disabled_custom_scraper_capabilities", {})
    return value if isinstance(value, dict) else {}


def is_capability_enabled(scraper_id: str, capability: str) -> bool:
    """Check whether a scraper's stream or catalog role is switched on."""
    return capability not in (_disabled_capabilities().get(str(scraper_id)) or [])


def _supported_capabilities(scraper_id: str) -> list[str]:
    scraper = _LOADED_SCRAPERS.get(str(scraper_id))
    if scraper is None and is_cloudstream_id(scraper_id):
        scraper = next((s for s in _cloudstream_scrapers() if str(s.id) == str(scraper_id)), None)
    return get_scraper_capabilities(scraper) if scraper is not None else list(ALL_CAPABILITIES)


def _set_disabled_capabilities(scraper_id: str, disabled: set):
    all_disabled = dict(_disabled_capabilities())
    if disabled:
        all_disabled[str(scraper_id)] = sorted(disabled)
    else:
        all_disabled.pop(str(scraper_id), None)
    database.set_setting("disabled_custom_scraper_capabilities", all_disabled)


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


def _scraper_serves(scraper, capability: str) -> bool:
    s_id = str(getattr(scraper, "id", ""))
    return (
        is_scraper_enabled(s_id)
        and capability in get_scraper_capabilities(scraper)
        and is_capability_enabled(s_id, capability)
    )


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


REPOS_DIRNAME = "repos"


def _is_plugin_filename(name: str) -> bool:
    return name.endswith(".py") and not name.startswith(("_", "."))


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


def get_enabled_scrapers_for_type(media_type: str = "movie") -> list:
    """Return all active scraper instances supporting the specified media type."""
    norm_type = "series" if media_type in ["series", "tv", "anime"] else "movie"
    all_scrapers = _registry_scrapers()
    enabled = []
    for s in all_scrapers:
        if not _scraper_serves(s, CAPABILITY_STREAM):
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
            "id_lookup": str(getattr(scraper, "lookup", "") or "").lower() == "id",
            "quality": s.get("quality"),
            "size": s.get("size"),
            "seeders": s.get("seeders", s.get("seeds", 0)),
            "behaviorHints": s.get("behaviorHints", {}),
            "is_hls": bool(s.get("is_hls", False)),
            "is_dash": bool(s.get("is_dash", False)),
        }
        if isinstance(s.get("headers"), dict) and s["headers"]:
            card["headers"] = dict(s["headers"])
        for opt_key in ("subtitles", "has_expiring_credentials", "created_at", "expires_at", "binge_group", "stream_type"):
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


MAX_PLUGIN_FILE_BYTES = 5 * 1024 * 1024
_SCRAPER_ID_RE = re.compile(r"^class\s+Scraper\b.*?^\s+id\s*=\s*[\"']([^\"']+)[\"']", re.MULTILINE | re.DOTALL)


def _declared_plugin_id(code: str, filename: str) -> str:
    """Best-effort plugin id of a not-yet-loaded plugin file, without running it."""
    m = _SCRAPER_ID_RE.search(code)
    return m.group(1) if m else f"custom.{Path(filename).stem}"


def _remove_renamed_duplicates(target_dir: Path, new_files: dict):
    """Delete installed files whose plugin id now ships under a different file name.

    Without this, importing bollyflix.py next to an old bollyflix_scraper.py would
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


def _read_plugins_from_zip(src: Path) -> tuple[dict, list]:
    """Return ({filename: code}, skipped) for the plugin .py files in a zip.

    Folders inside the zip are flattened; README files, hidden files, files
    starting with "_" and macOS metadata are ignored.
    """
    import zipfile
    files, skipped = {}, []
    with zipfile.ZipFile(src) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = info.filename.replace("\\", "/").split("/")
            name = parts[-1]
            if any(p.startswith(("__MACOSX", ".")) for p in parts) or not name.lower().endswith(".py"):
                continue
            if name.startswith("_"):
                continue
            if info.file_size > MAX_PLUGIN_FILE_BYTES:
                skipped.append(f"{name} (too large)")
                continue
            try:
                code = zf.read(info).decode("utf-8")
                compile(code, name, "exec")
            except (UnicodeDecodeError, SyntaxError, ValueError) as e:
                skipped.append(f"{name} ({e.__class__.__name__})")
                continue
            if name in files:
                skipped.append(f"{name} (duplicate in zip)")
                continue
            files[name] = code
    return files, skipped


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
    msg = f"Imported {len(files)} plugin{'s' if len(files) != 1 else ''} from '{src.name}'"
    if not_plugins:
        logger.warning(f"Not loaded as plugins from {src.name}: {', '.join(not_plugins)}")
        msg += f" ({len(not_plugins)} did not load)"
    if skipped:
        logger.warning(f"Skipped in {src.name}: {', '.join(skipped)}")
        msg += f" ({len(skipped)} skipped)"
    return True, msg


MAX_PLUGIN_DOWNLOAD_BYTES = 50 * 1024 * 1024
_SAFE_DOWNLOAD_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _github_raw_url(url: str) -> str:
    """github.com/<u>/<r>/blob/<ref>/<path> -> raw.githubusercontent.com/<u>/<r>/<ref>/<path>."""
    m = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/blob/(.+)$", url)
    return f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{m.group(3)}" if m else url


def _download_plugin_file(url: str, dest_dir: Path, timeout: float = 30.0) -> Path:
    """Download a .py or .zip into dest_dir and return its path, named so its type is clear."""
    import ssl
    import urllib.request
    from email.message import Message

    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) PopcornBox",
        "Accept": "*/*",
    })
    try:
        context = ssl.create_default_context()
    except Exception:
        context = None
    with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
        data = resp.read(MAX_PLUGIN_DOWNLOAD_BYTES + 1)
        final_url = resp.geturl() or url
        disposition = resp.headers.get("Content-Disposition") or ""
    if len(data) > MAX_PLUGIN_DOWNLOAD_BYTES:
        raise ValueError(f"Download is larger than {MAX_PLUGIN_DOWNLOAD_BYTES // (1024 * 1024)} MB")
    if not data:
        raise ValueError("Download is empty")

    name = ""
    if disposition:
        msg = Message()
        msg["Content-Disposition"] = disposition
        name = msg.get_filename() or ""
    if not name:
        name = urllib.parse.unquote(urllib.parse.urlparse(final_url).path.rsplit("/", 1)[-1])
    name = _SAFE_DOWNLOAD_NAME_RE.sub("_", os.path.basename(name)).strip("._") or "plugin"

    stem, ext = os.path.splitext(name)
    if data[:4] == b"PK\x03\x04":
        name = (stem if ext.lower() == ".zip" else name) + ".zip"
    elif ext.lower() != ".py":
        # Not a zip: accept it only as a Python plugin, never as an HTML page.
        try:
            compile(data.decode("utf-8"), name, "exec")
        except (UnicodeDecodeError, SyntaxError, ValueError):
            raise ValueError("The URL did not return a .zip or a Python plugin")
        name = name + ".py"

    path = dest_dir / name
    path.write_bytes(data)
    return path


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


def get_catalogs(media_type: str = "all", include_search_only: bool = False) -> list[dict]:
    """
    Return browsable catalog sections declared by active custom plugins.
    Supports filtering by media_type ("all", "movie", "series").
    """
    norm_type = str(media_type or "all").lower()
    catalogs = []
    seen = set()

    for scraper in _registry_scrapers():
        if not _scraper_serves(scraper, CAPABILITY_CATALOG):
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

            # Check media_type match
            # A mixed section ("movie_series", e.g. a CloudStream "Top Rated" row)
            # serves movie and series requests; its cards are filtered by type.
            if norm_type not in ("all", "movie_series"):
                if norm_type in ("movie", "movies") and sec_type not in ("movie", "movies", "movie_series"):
                    continue
                if (norm_type in ("series", "show", "shows", "tv")
                        and sec_type not in ("series", "show", "shows", "tv")
                        and not (sec_type == "movie_series" and norm_type != "tv")):
                    continue
                # Any other type (anime, channel, ...) takes only sections of
                # that type: an "anime" request must not list movie sections.
                if (norm_type not in ("movie", "movies", "series", "show", "shows", "tv")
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
                "supports_pagination": bool(sec.get("supports_pagination", True)),
                "_source": "custom_plugin",
                "custom_plugin_id": s_id,
            })

    return catalogs


_ROUTE_PAGE_IMDB = {}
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
    return ""


def route_page_imdb_id(route_id, timeout: float = 8.0):
    """The IMDb id a plugin card's post page links to, or None.

    A plugin with a get_item_ids hook is asked first (it can reach sites
    blocked by the system DNS). Otherwise the page is read: sites such as
    HDHub4u link the film's IMDb page from each post
    ("imdb.com/title/tt42481138"). Only a page that links exactly one IMDb
    title counts; pages linking several (lists, "you may also like") say
    nothing. One fetch per route per run.
    """
    route = str(route_id or "").strip()
    url = route.split(":", 1)[1].strip() if ":" in route and not route.startswith("http") else route
    if not url.startswith(("http://", "https://")):
        return None
    from . import database
    if database._is_testing():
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
        title = it.get("title")
        if not item_id or not title:
            continue
        # Plugins hand over the site's post title ("Single Papa (Season 01)
        # Hindi NF WEBSeries"); cards show the title alone, for every plugin.
        item_type = it.get("type", "movie")
        from .stream_matching import clean_media_title
        clean_title, title_year = clean_media_title(title, item_type)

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

    return formatted_items
