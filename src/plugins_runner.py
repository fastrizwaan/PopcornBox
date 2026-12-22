# plugins_runner.py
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

"""How scrapers are launched: the runner bundle path, the subprocess environment and the loopback hosts they may not reach, the title a run selected from its log, and normalizing repository manifest URLs."""

import os
import re
import urllib.request
import urllib.error
import urllib.parse
import logging
from .app_paths import PKGDATADIR


logger = logging.getLogger("PopcornBox.Plugins")


RUNNER_BUNDLE_FILENAME = "nuvio_runner.bundle.js"


def get_runner_bundle_path():
    """Return the absolute path to the bundled nuvio runner JS file."""
    # Look in the same directory as this module
    module_dir = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(module_dir, RUNNER_BUNDLE_FILENAME)
    if os.path.exists(candidate):
        return candidate

    # Look in system data dir (for installed Flatpak / system installs)
    alt_paths = [
        os.path.join(PKGDATADIR, "popcornbox", RUNNER_BUNDLE_FILENAME),
        os.path.join("/usr/share/popcorn-box/popcornbox", RUNNER_BUNDLE_FILENAME),
        os.path.join("/usr/local/share/popcorn-box/popcornbox", RUNNER_BUNDLE_FILENAME),
        os.path.join(PKGDATADIR, "cine", RUNNER_BUNDLE_FILENAME),
        os.path.join("/usr/share/popcorn-box/cine", RUNNER_BUNDLE_FILENAME),
        os.path.join("/usr/local/share/popcorn-box/cine", RUNNER_BUNDLE_FILENAME),
    ]
    for p in alt_paths:
        if os.path.exists(p):
            return p

    return candidate


def _get_scraper_subprocess_env():
    """Return environment dictionary with DoH proxy variables applied when enabled."""
    env = dict(os.environ)
    try:
        from . import doh
        doh_env = doh.get_doh_env()
        if doh_env:
            env.update(doh_env)
    except Exception as e:
        logger.debug(f"Could not configure DoH proxy for scraper runtime: {e}")
    return env


_LOOPBACK_DENY_HOSTS = ("127.0.0.1", "localhost", "[::1]", "0.0.0.0")


def _scraper_loopback_deny_list(proxy_netloc=""):
    """Loopback targets a third-party scraper must not reach.

    Scrapers only need the public internet. Without a deny list they could
    reach PopcornBox's own stream servers and other services on loopback.
    Deno applies --deny-net to the HTTP proxy hop as well, so while the local
    DoH proxy is in use its host (127.0.0.1) is denied only on the ports of
    the app's own loopback servers.
    """
    if not proxy_netloc:
        return list(_LOOPBACK_DENY_HOSTS)
    proxy_host = urllib.parse.urlsplit(f"//{proxy_netloc}").hostname or ""
    deny = [h for h in _LOOPBACK_DENY_HOSTS if h.strip("[]") != proxy_host]
    try:
        from .local_server import active_ports
        ports = active_ports()
    except Exception:
        ports = []
    deny.extend(f"{proxy_host}:{int(port)}" for port in ports if proxy_host)
    return deny


def normalize_manifest_url(raw_url):
    """
    Normalizes a user-entered URL into a direct plugin manifest.json URL.
    Handles raw github URLs, github repo URLs, etc.
    """
    if not raw_url:
        raise ValueError("URL cannot be empty")
    url = raw_url.strip()

    # github.com/user/repo -> raw.githubusercontent.com/user/repo/refs/heads/main/manifest.json
    gh_match = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/?$", url)
    if gh_match:
        user, repo = gh_match.group(1), gh_match.group(2)
        return f"https://raw.githubusercontent.com/{user}/{repo}/refs/heads/main/manifest.json"

    # github.com/user/repo/blob/.../manifest.json -> raw.githubusercontent.com/user/repo/.../manifest.json
    if "github.com" in url and "/blob/" in url:
        url = url.replace("github.com", "raw.githubusercontent.com").replace("/blob/", "/")

    if not (url.startswith("http://") or url.startswith("https://")):
        url = "https://" + url

    # If URL does not end in .json and has no filename, append manifest.json
    parsed = urllib.parse.urlparse(url)
    if not parsed.path.endswith(".json"):
        path = parsed.path.rstrip("/") + "/manifest.json"
        url = urllib.parse.urlunparse(parsed._replace(path=path))

    return url


_RE_SCRAPER_SELECTED_LOG = re.compile(
    r'(?:Selected|Found\s+post|Matched(?:\s+(?:title|post|media))?|Using(?:\s+first)?\s+result)\s*:\s*'
    r'(?:["\']([^"\']+)["\']|(.+?)(?:\s*\(\s*id\s*:[^)]*\))?\s*$)',
    re.IGNORECASE,
)


def _extract_scraper_selected_title(lines: list[str]) -> str | None:
    """Extract an explicitly logged selected release/post title from scraper stdout logs."""
    for line in reversed(lines):
        if (line.startswith("[") and line.endswith("]")) or (line.startswith("{") and line.endswith("}")):
            continue
        m = _RE_SCRAPER_SELECTED_LOG.search(line)
        if m:
            candidate = (m.group(1) or m.group(2) or "").strip()
            if candidate:
                return candidate
    return None
