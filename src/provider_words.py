"""Words that name a stream's source rather than the film.

Release names often begin with the provider or file host that serves them
("<Provider> | 1080p - The Matrix ...", "The Matrix - <Host> - Instant
[1080p]"). Title matching skips those words. They are learned from what the
user installed (Stremio addons, Nuvio and custom plugins) and from the
stream's own link, never from a built-in list of sites.
"""

import re
import threading
import time
import urllib.parse

_CACHE_SECONDS = 60.0
_lock = threading.Lock()
_cached = (0.0, frozenset())

# Second-level names that say nothing about who serves a file.
_GENERIC_HOST_LABELS = {
    "www", "cdn", "media", "video", "videos", "stream", "streams", "files", "file", "dl",
    "download", "storage", "static", "img", "images", "api", "app", "co", "com", "net",
    "org", "github", "githubusercontent", "googleusercontent", "amazonaws", "cloudfront",
    "akamaized", "googleapis", "archive", "youtube", "googlevideo",
}


def _compact(text):
    return re.sub(r"[^0-9a-z]+", "", str(text or "").lower())


def name_words(name):
    """A provider name as matching words: the name run together ("Movies
    Hub" -> "movieshub") and, for a one-word name, that word."""
    compact = _compact(name)
    if len(compact) < 3:
        return set()
    out = {compact}
    tokens = [t for t in re.split(r"[^0-9a-z]+", str(name).lower()) if t]
    if len(tokens) == 1:
        out.add(tokens[0])
    return out


def host_words(url):
    """The site name of a link's host ("pixel.example-host.dev" ->
    "examplehost"), which file names and labels often repeat."""
    try:
        host = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return set()
    parts = [p for p in host.split(".") if p]
    if len(parts) < 2 or re.fullmatch(r"[\d.]+", host):
        return set()
    label = parts[-2]
    if len(parts) >= 3 and len(parts[-2]) <= 3 and len(parts[-1]) == 2:
        label = parts[-3]  # example.co.uk
    if label in _GENERIC_HOST_LABELS:
        return set()
    return name_words(label)


_QUALITY_TOKEN = re.compile(r"^(?:\d{3,4}p|[48]k|\d+)$", re.IGNORECASE)


def name_label_words(name):
    """Host and provider words from a stream's `name` label, which plugins
    write as "provider + quality + server": "<Provider> 480p (<Host>)",
    "<Host> [Instant]". A one-word part in brackets, and the one word left
    outside them, are labels; a longer name may be the film's title."""
    if not isinstance(name, str) or not name.strip():
        return set()
    out = set()
    for inner in re.findall(r"[(\[]([^)\]]+)[)\]]", name):
        tokens = [t for t in re.split(r"[^0-9A-Za-z]+", inner) if t]
        if len(tokens) == 1 and not _QUALITY_TOKEN.match(tokens[0]):
            out |= name_words(tokens[0])
    rest = re.sub(r"[(\[][^)\]]*[)\]]", " ", name)
    tokens = [t for t in re.split(r"[^0-9A-Za-z]+", rest) if t and not _QUALITY_TOKEN.match(t)]
    if len(tokens) == 1:
        out |= name_words(tokens[0])
    return out


_EPISODE_TOKEN = re.compile(r"^(?:s\d{1,3})?(?:e\d{1,4})?$", re.IGNORECASE)


def own_page_label_words(name, provider_names=()):
    """Every word of a `name` that is only "provider + quality + server", for
    streams found on a card's own page: "<Provider> 720p <Host>",
    "<Provider> S1E2 (<Host> [Fast Server])". Empty when more than one other
    word stands outside the brackets: that may be a film's title."""
    if not isinstance(name, str) or not name.strip():
        return set()
    outside, before = name, None
    while outside != before:  # brackets can be nested
        before = outside
        outside = re.sub(r"[(\[][^()\[\]]*[)\]]", " ", outside)
    tokens = [t for t in re.split(r"[^0-9a-z]+", outside.lower()) if t]
    for provider in provider_names:
        compact = _compact(provider)
        for end in range(len(tokens), 0, -1):
            if compact and "".join(tokens[:end]) == compact:
                tokens = tokens[end:]
                break
    if len([t for t in tokens if not _QUALITY_TOKEN.match(t) and not _EPISODE_TOKEN.match(t)]) > 1:
        return set()
    return {t for t in re.split(r"[^0-9a-z]+", name.lower()) if t}


def _installed_names():
    names = []
    try:
        from . import database
        for addon in database.get_addons() or []:
            names.append(addon.get("name"))
        for repo in database.get_setting("custom_plugin_repositories", []) or []:
            for plugin_id, info in (repo.get("installed") or {}).items():
                names.append(str(plugin_id).replace("custom.", ""))
                if isinstance(info, dict):
                    names.append(info.get("name"))
    except Exception:
        pass
    try:
        from . import custom_plugins
        for scraper in list(getattr(custom_plugins, "_LOADED_SCRAPERS", {}).values()):
            names.append(getattr(scraper, "name", None))
            names.append(str(getattr(scraper, "id", "") or "").replace("custom.", ""))
    except Exception:
        pass
    try:
        from . import plugins
        for scraper in plugins.get_all_scrapers() or []:
            if isinstance(scraper, dict):
                names.append(scraper.get("name"))
    except Exception:
        pass
    return [n for n in names if isinstance(n, str) and n.strip()]


def installed_provider_words():
    """Matching words for every installed addon and plugin's name."""
    global _cached
    now = time.monotonic()
    stamp, words = _cached
    if stamp and now - stamp < _CACHE_SECONDS:
        return words  # also an empty set: nothing installed
    with _lock:
        stamp, words = _cached
        if stamp and now - stamp < _CACHE_SECONDS:
            return words
        found = set()
        for name in _installed_names():
            found |= name_words(name)
        words = frozenset(found)
        _cached = (now, words)
        return words


def stream_provider_words(stream):
    """Provider words for one stream: installed names plus the hosts of its
    links."""
    words = set(installed_provider_words())
    if isinstance(stream, dict):
        for key in ("url", "externalUrl"):
            words |= host_words(stream.get(key))
        words |= name_label_words(stream.get("name"))
    return words
