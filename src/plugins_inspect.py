# plugins_inspect.py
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

"""Reading a scraper's capabilities from its JavaScript without running it: catalogs, search, settings and torrent support."""

import re


def _normalize_manifest_resources(raw_resources):
    """Normalize Nuvio/Stremio manifest resources entries to lowercase names."""
    out = []
    if isinstance(raw_resources, (list, tuple)):
        for item in raw_resources:
            if isinstance(item, str):
                name = item.strip().lower()
            elif isinstance(item, dict):
                name = str(item.get("name") or item.get("id") or "").strip().lower()
            else:
                name = ""
            if name and name not in out:
                out.append(name)
    return out


_RE_JS_INSPECT_INDICATOR = re.compile(
    r"\b(?:getCatalog|getHome|getCatalogs|onSettings|manifest)\b|"
    r"\.(?:catalog|getCatalog|getHome|onSettings|manifest|search)\b|"
    r"\bsearch\s*:\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z0-9_$]+\s*=>)"
)


_RE_SEARCH_EXPORT = re.compile(
    r"(?:exports\.search\s*=|global(?:This)?\.search\s*=|"
    r"(?:^|[;\n])\s*(?:async\s+)?function\s+search\s*\(|"
    r"\bsearch\s*:\s*(?:async\s*)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z0-9_$]+\s*=>))"
)


_RE_CATALOG_DEF = re.compile(
    r"(?:(?:async\s+)?function\s+(?P<fname>getCatalog|getHome)\s*\([^)]*\)|"
    r"\b(?P<aname>getCatalog|getHome|catalog)\s*[:=]\s*(?:async\s*)?(?:function\b[^{]*|\([^)]*\)\s*=>|[A-Za-z0-9_$]+\s*=>))"
)


_RE_ON_SETTINGS_DEF = re.compile(r"\bonSettings\s*[:=(]|\bexports\.onSettings\s*=")


_RE_STATIC_RESOURCES = re.compile(r"\bresources\s*[:=]\s*\[([^\]]{1,200})\]")


_RE_STUB_ASYNC_BODY = re.compile(
    r'^\{\s*(?:["\']use strict["\'];\s*)?return\s*__async\s*\([^,]+,[^,]+,function\s*\*\s*\([^)]*\)\s*\{\s*return\s*(?:\[\s*\]|\{\s*\}|\{\s*(?:metas|items|results|catalog|data)\s*:\s*\[\s*\]\s*\}|null|undefined|void\s+0)\s*;?\s*\}\s*\)\s*;?\s*\}$'
)


_RE_STUB_SYNC_BODY = re.compile(
    r'^\{\s*(?:["\']use strict["\'];\s*)?return\s*(?:\[\s*\]|\{\s*\}|\{\s*(?:metas|items|results|catalog|data)\s*:\s*\[\s*\]\s*\}|null|undefined|void\s+0)\s*;?\s*\}$'
)


_RE_STUB_ARROW_EXPR = re.compile(r'^(?:\(\s*)?(?:\[\s*\]|\{\s*\}|null|undefined|void\s+0)(?:\s*\))?\s*(?:[;,}\n]|$)')


def _extract_js_brace_block(code, open_idx, limit=350):
    """Extract a short balanced { ... } block for static stub detection."""
    if open_idx < 0 or open_idx >= len(code) or code[open_idx] != "{":
        return ""
    depth = 0
    end_limit = min(len(code), open_idx + limit)
    for idx in range(open_idx, end_limit):
        ch = code[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return code[open_idx:idx + 1]
    return ""


# Answers of _static_inspect_js per source text. Each check regex-scans the
# whole plugin, and menus, search and Discover ask for every plugin over and
# over: at start-up that was seconds of CPU that starved the window.
_STATIC_INSPECT_CACHE = {}


_STATIC_INSPECT_CACHE_MAX = 256


def _static_inspect_js(code):
    """Inspect JS source without spawning Deno to classify handlers and empty stubs."""
    text = str(code or "")
    cached = _STATIC_INSPECT_CACHE.get(text)
    if cached is None:
        cached = _static_inspect_js_uncached(text)
        if len(_STATIC_INSPECT_CACHE) >= _STATIC_INSPECT_CACHE_MAX:
            _STATIC_INSPECT_CACHE.clear()
        _STATIC_INSPECT_CACHE[text] = cached
    return {**cached, "resources": list(cached["resources"]), "catalogs": list(cached["catalogs"])}


def _static_inspect_js_uncached(text):
    matches = list(_RE_CATALOG_DEF.finditer(text))
    has_catalog = bool(matches)
    all_stubs = False
    if matches:
        all_stubs = True
        for m in matches:
            tail = text[m.end():].lstrip()
            if tail.startswith("{"):
                block = _extract_js_brace_block(text, text.find("{", m.end()))
                compact = re.sub(r"\s+", " ", block).strip()
                if not (_RE_STUB_ASYNC_BODY.match(compact) or _RE_STUB_SYNC_BODY.match(compact)):
                    all_stubs = False
                    break
            else:
                compact_tail = re.sub(r"\s+", " ", tail[:80]).strip()
                if not _RE_STUB_ARROW_EXPR.match(compact_tail):
                    all_stubs = False
                    break

    resources = []
    for rm in _RE_STATIC_RESOURCES.finditer(text):
        found = [tok.strip().lower() for tok in re.findall(r'["\']([a-zA-Z0-9_-]+)["\']', rm.group(1))]
        if found:
            resources = found
            break

    has_search = bool(_RE_SEARCH_EXPORT.search(text))
    if not has_search:
        exp_m = re.search(r"\bmodule\.exports\s*=\s*\{", text)
        if exp_m:
            exp_block = _extract_js_brace_block(text, exp_m.end() - 1, limit=2000)
            if re.search(r"\bsearch\b", exp_block):
                has_search = True

    return {
        "hasGetStreams": "getStreams" in text,
        "hasGetCatalog": has_catalog,
        "hasSearch": has_search,
        "hasOnSettings": bool(_RE_ON_SETTINGS_DEF.search(text)),
        "isCatalogStub": bool(has_catalog and all_stubs),
        "isSearchStub": False,
        "resources": resources,
        "catalogs": [],
    }


def scraper_has_catalog(scraper):
    """
    Return True only when a Nuvio scraper genuinely implements a non-stub catalog
    and does not restrict its resources to stream-only.
    """
    if not isinstance(scraper, dict):
        return False
    code = str(scraper.get("code") or "")
    if not code.strip():
        return False

    manifest_resources = _normalize_manifest_resources(scraper.get("resources"))
    if manifest_resources and "catalog" not in manifest_resources and "home" not in manifest_resources:
        return False

    caps = scraper.get("capabilities")
    if isinstance(caps, dict) and "hasGetCatalog" in caps:
        cap_resources = _normalize_manifest_resources(caps.get("resources"))
        if cap_resources and "catalog" not in cap_resources and "home" not in cap_resources:
            return False
        if caps.get("isCatalogStub"):
            return False
        return bool(caps.get("hasGetCatalog"))

    static_caps = _static_inspect_js(code)
    cap_resources = static_caps.get("resources") or []
    if cap_resources and "catalog" not in cap_resources and "home" not in cap_resources:
        return False
    if static_caps.get("isCatalogStub"):
        return False
    return bool(static_caps.get("hasGetCatalog"))


def scraper_has_search(scraper):
    """Return True only when a Nuvio scraper exports a search handler."""
    if not isinstance(scraper, dict):
        return False
    code = str(scraper.get("code") or "")
    if not code.strip():
        return False

    caps = scraper.get("capabilities")
    if isinstance(caps, dict) and "hasSearch" in caps and "exports" in caps:
        return bool(caps.get("hasSearch")) and not bool(caps.get("isSearchStub"))
    return bool(_static_inspect_js(code).get("hasSearch"))


def scraper_has_settings(scraper):
    """Return True if a scraper genuinely defines an `onSettings` handler."""
    if not isinstance(scraper, dict):
        return False
    caps = scraper.get("capabilities")
    if isinstance(caps, dict) and "hasOnSettings" in caps:
        return bool(caps["hasOnSettings"])
    code = str(scraper.get("code") or "")
    if code.strip():
        return bool(_RE_ON_SETTINGS_DEF.search(code))
    return bool(scraper.get("has_settings"))


def is_torrent_capable_scraper(scraper):
    """Return True if a Nuvio scraper is declared or known to yield torrent/magnet streams."""
    if not isinstance(scraper, dict):
        return False
    formats = {str(f).strip().lower() for f in (scraper.get("formats") or []) if f}
    if formats & {"torrent", "magnet", "p2p"}:
        return True
    ident = " ".join([
        str(scraper.get("raw_id") or ""),
        str(scraper.get("name") or ""),
        str(scraper.get("description") or ""),
    ]).lower()
    if any(tok in ident for tok in ("torrent", "magnet", "p2p", "nyaa", "sitebq", "sitecc", "sitecd", "jackett", "prowlarr")):
        return True
    code = str(scraper.get("code") or "")
    if code and re.search(r'\binfoHash\s*:|[\'"]magnet:\?', code):
        return True
    return False
