# plugin_lookup.py
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""How a Nuvio plugin finds a title: by its IMDb/TMDB id, or by searching a
site for the title's name.

Every Nuvio plugin is handed a TMDB id, but many only use it to read the
title's name from TMDB and then search their site by name: SiteCb searches
its app's catalog ("searchByKeyword") and, finding no match, takes the first
result, so a Korean show was listed (named as the requested title) for
"OOBAH: Scams for a Better Tomorrow". Such plugins belong after the ID-based
ones (app_prefs.PROVIDER_TITLE), not in the first sets of a stream search.

The plugin's code tells: a site-search endpoint (``/search?q=``, ``?s=``,
``searchByKeyword?``...) means a title search. Obfuscated plugins keep their
URLs in a string table encoded with the obfuscator's base64 alphabet, which
is decoded here. TMDB's own search and lookups by id (``/search?id=``, the
subtitle APIs) do not count.
"""

import base64
import hashlib
import re
import threading

_STD = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_OBF = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789+/"
_TO_STD = str.maketrans(_OBF, _STD)
_LITERAL = re.compile(r"'([A-Za-z0-9+/=]{4,400})'")
_SEARCH = re.compile(
    r"(?i)(search(?:ByKeyword|ByTitle)?\?(?!id=)"
    r"|/search(?:/|\b)(?!multi|/movie|/tv|\?id=|\.php\?id=)"
    r"|[?&](?:q|query|keyword|keywords|s|term|wd)="
    r"|\bkeyword\b|searchTitle)"
)
_TMDB_SEARCH = re.compile(r"api\.themoviedb\.org/3/search[^'\"`\s]*")

_cache = {}
_lock = threading.Lock()


def _decoded_strings(code):
    out = []
    for lit in _LITERAL.findall(code):
        s = lit.translate(_TO_STD)
        s += "=" * (-len(s) % 4)
        try:
            text = base64.b64decode(s, validate=False).decode("utf-8")
        except Exception:
            continue
        if text.isprintable():
            out.append(text)
    return "\n".join(out)


def searches_by_title(code):
    """True when the plugin ``code`` searches a site by the title's name."""
    if not isinstance(code, str) or not code:
        return False
    key = hashlib.sha256(code.encode("utf-8", "ignore")).hexdigest()
    with _lock:
        if key in _cache:
            return _cache[key]
    text = _TMDB_SEARCH.sub("", code + "\n" + _decoded_strings(code))
    found = bool(_SEARCH.search(text))
    with _lock:
        _cache[key] = found
    return found
