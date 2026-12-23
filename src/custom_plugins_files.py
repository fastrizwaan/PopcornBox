# custom_plugins_files.py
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

"""Plugin files: the README written to the plugins folder, which files count as plugins, plugin ids, reading plugins from a zip and downloading one from a URL."""

import os
import re
import urllib.parse
from pathlib import Path


README_CONTENT = """# PopcornBox Custom Plugins Directory

Put standalone Python (.py) plugin files in this folder. PopcornBox discovers
them automatically and uses them for streams and/or browsable catalogs.
Files whose names start with "_" or "." are ignored.

Name each file after its source, in lowercase: example_site.py,
internet_archive.py (not example_site_scraper.py). The plugin's `name`
attribute is the [tag] after each of its streams in the stream list, e.g.
"[ExampleSite]", so give it the source's proper spelling; start each stream's
own "name" with the same spelling and put the file host in brackets
("ExampleSite 1080p (FileHost)").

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

    def get_item_meta(self, item_id):
        # Optional, for sites that list a series as one post. item_id is one
        # of this plugin's own catalog IDs. Return the episodes its page has,
        #     {"type": "series", "year": "2026",
        #      "videos": [{"season": 1, "episode": 1, "title": "Episode 1"}, ...]}
        # or None for a film. get_streams is then asked with that ID, season
        # and episode. Without this method, and with no match on TMDb, the
        # page shows a single episode.
        return None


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
        "name": "Example 1080p (FileHost)",     # provider + quality + (server)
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
      "id": "custom.example_site",     # the plugin's own Scraper.id
      "name": "ExampleSite",
      "filename": "example_site.py",   # relative to manifest.json, or a full URL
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


REPOS_DIRNAME = "repos"


def _is_plugin_filename(name: str) -> bool:
    return name.endswith(".py") and not name.startswith(("_", "."))


MAX_PLUGIN_FILE_BYTES = 5 * 1024 * 1024


_SCRAPER_ID_RE = re.compile(r"^class\s+Scraper\b.*?^\s+id\s*=\s*[\"']([^\"']+)[\"']", re.MULTILINE | re.DOTALL)


def _declared_plugin_id(code: str, filename: str) -> str:
    """Best-effort plugin id of a not-yet-loaded plugin file, without running it."""
    m = _SCRAPER_ID_RE.search(code)
    return m.group(1) if m else f"custom.{Path(filename).stem}"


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
