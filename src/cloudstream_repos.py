# cloudstream_repos.py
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

"""CloudStream plugin settings and files: the enabled/title-match/auto-update settings, repositories and installed plugins, data folders, the bridge runtime, and parsing repositories and plugin lists."""

import io
import json
import os
import re
import shutil
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from . import database
from .app_paths import PKGDATADIR, prefix_path


SETTING_ENABLED = "cloudstream_enabled"


SETTING_REPOS = "cloudstream_repositories"


SETTING_INSTALLED = "cloudstream_installed"


SETTING_TITLE_MATCH = "cloudstream_title_match"


SETTING_AUTO_UPDATE = "cloudstream_auto_update"


USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


def is_enabled() -> bool:
    return bool(database.get_setting(SETTING_ENABLED, True))


def is_title_match_enabled() -> bool:
    return bool(database.get_setting(SETTING_TITLE_MATCH, True))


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
        os.path.join(PKGDATADIR, "cloudstream-bridge", "lib"),
        str(Path(__file__).resolve().parent.parent / "cloudstream-bridge" / "build" / "install"
            / "popcornbox-cloudstream-bridge" / "lib"),
    ]
    for c in candidates:
        if c and os.path.isdir(c) and any(n.endswith(".jar") for n in os.listdir(c)):
            return c
    return None


def _java_binary():
    # The Flatpak ships a trimmed Java 21 beside the bridge (cloudstream-bridge/install.sh).
    candidates = [os.environ.get("POPCORNBOX_JAVA", ""), os.path.join(PKGDATADIR, "cloudstream-bridge", "jre", "bin", "java"),
                  prefix_path("jre", "bin", "java")]
    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidates.append(os.path.join(java_home, "bin", "java"))
    candidates.append(shutil.which("java") or "")
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


# Set while cloudstream.set_bridge_host supplies the bridge.
bridge_is_hosted = False


def runtime_status() -> tuple:
    """(available, message): whether the Java runtime and the bridge are installed."""
    if bridge_is_hosted:
        return True, "ready"
    from . import custom_plugins
    if custom_plugins.sandbox_blocked():
        return False, "sandbox unavailable"
    if not _java_binary():
        return False, "Java runtime not found"
    if not _bridge_lib_dir():
        return False, "CloudStream bridge not installed"
    return True, "ready"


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


def open_short_code(raw: str) -> str:
    """What a short code leads to: "864" is the link cutt.ly/864, "!name" is
    py.md/name. Anything that is not a code is returned as it is."""
    value = str(raw or "").strip()
    if not re.fullmatch(r"!?[A-Za-z0-9_-]+", value):
        return value
    code = value.lstrip("!")
    short = f"https://py.md/{code}" if value.startswith("!") else f"https://cutt.ly/{code}"
    try:
        found = _resolve_redirect(short)
    except Exception as e:
        raise ValueError(f"Could not open the short code {code}: {e}")
    if re.match(r"^https?://(?:www\.)?(?:cutt\.ly|py\.md)(?:/|$)", found, re.I):
        raise ValueError(f"There is no short code {code}")
    return found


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
    value = open_short_code(value)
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


def quote_url(url) -> str:
    """Escape spaces and other characters urllib refuses in a URL ("My Plugin.cs3").
    Escapes already in it are kept."""
    parts = urllib.parse.urlsplit(str(url or ""))
    safe = "%/:=&?~+!$,;'@()*[]"
    return urllib.parse.urlunsplit(parts._replace(path=urllib.parse.quote(parts.path, safe=safe),
                                                  query=urllib.parse.quote(parts.query, safe=safe)))


def _resolve(base, candidate):
    return quote_url(urllib.parse.urljoin(base, str(candidate or "").strip()))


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


def plugin_key(repo_url, internal_name) -> str:
    return f"{repo_url}#{internal_name}"


def is_nsfw_plugin(plugin) -> bool:
    types = " ".join(str(t).lower() for t in (plugin.get("tv_types") or plugin.get("types") or []))
    if "nsfw" in types:
        return True
    name = str(plugin.get("name") or "").lower()
    return any(w in name for w in ("18+", "hentai", "porn", "xxx"))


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


def _is_dex(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return "classes.dex" in zf.namelist()
    except zipfile.BadZipFile:
        return False


def repository_list_urls(data: bytes) -> list:
    """JSON addresses named by a plugin that adds repositories to the app
    instead of providing anything itself; [] for any other plugin."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            code = b"\0".join(zf.read(n) for n in zf.namelist() if n.endswith((".dex", ".class")))
    except zipfile.BadZipFile:
        return []
    if b"cloudstream3/plugins/RepositoryManager" not in code or b"addRepository" not in code:
        return []
    if b"cloudstream3/MainAPI;" in code or b"cloudstream3/MainAPI\0" in code:
        return []  # It has providers too.
    urls = re.findall(rb"https://[A-Za-z0-9._~/%-]+\.json(?![A-Za-z0-9])", code)
    return list(dict.fromkeys(u.decode() for u in urls))


def parse_repository_list(payload) -> list:
    """Repository addresses in a JSON list of addresses or {"url": ...} entries."""
    data = json.loads(payload)
    if not isinstance(data, list):
        raise ValueError("not a list of repositories")
    urls = [str((e.get("url") if isinstance(e, dict) and "internalName" not in e else e) or "").strip()
            for e in data if isinstance(e, (str, dict))]
    return list(dict.fromkeys(u for u in urls if re.match(r"^https?://", u, re.I)))


def _repo_name(url):
    for r in get_repositories():
        if r.get("url") == url:
            return r.get("name")
    return None
