"""Tiered stream search: ask a few providers first, the rest only when needed.

With dozens of addons, Nuvio plugins and custom plugins, asking every one
for every title returns 100-200 cards, keeps the network and the plugin
runner busy while playback starts, and hammers providers that are not
needed. Instead the providers are split into small sets ("tiers"):

* ID-based providers first (IMDb/TMDB lookups), then those that find the
  title in their own catalog, then the title-searching ones
  (``app_prefs.provider_kind``), each kind cut into sets of
  Preferences > Streams > Providers per Search Round.
* Within a kind, the user's Provider Priority comes first, then each
  provider's record (how often it had streams, how fast it answered and how
  often its stream was played), saved across sessions in
  ``provider_stats.json``.

A round stops at the first tier that has a stream in the first-choice
resolution (Preferences > Quality Priority) and audio language; otherwise
the next tier is asked. The details page offers the rest by hand.
"""

import json
import os
import threading
import time

_STATS_FILE_NAME = "provider_stats.json"
_lock = threading.Lock()
_stats = None  # name.casefold() -> {"tries", "hits", "avg_elapsed", "played", "last"}

# Rounds asked on their own when the tiers searched so far found streams,
# none of them in the preferred resolution and audio. With no streams at all
# every tier is asked.
MAX_AUTO_TIERS = 3

_KIND_ORDER = {"id": 0, "catalog": 1, "title": 2}


def _stats_path():
    from . import database
    return os.path.join(str(database.CONFIG_DIR), _STATS_FILE_NAME)


def _load_locked():
    global _stats
    if _stats is not None:
        return _stats
    try:
        with open(_stats_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        _stats = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        _stats = {}
    return _stats


def _save_locked():
    path = _stats_path()
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_stats or {}, fh)
        os.replace(tmp, path)
    except OSError as e:
        print(f"[STREAM TIERS] could not save provider stats: {e}")


def _norm(name):
    return str(name or "").strip().casefold()


def record_search(results):
    """Record one search's answers: ``{name: (stream_count, elapsed_s, timed_out)}``."""
    if not results:
        return
    now = time.time()
    with _lock:
        stats = _load_locked()
        for name, (count, elapsed, timed_out) in results.items():
            key = _norm(name)
            if not key:
                continue
            entry = stats.setdefault(key, {"tries": 0, "hits": 0, "avg_elapsed": None, "played": 0})
            entry["tries"] = int(entry.get("tries") or 0) + 1
            if count > 0:
                entry["hits"] = int(entry.get("hits") or 0) + 1
            prev = entry.get("avg_elapsed")
            elapsed = float(elapsed or 0.0)
            entry["avg_elapsed"] = elapsed if prev is None else round(prev * 0.6 + elapsed * 0.4, 2)
            if timed_out:
                entry["timeouts"] = int(entry.get("timeouts") or 0) + 1
            entry["last"] = now
        _save_locked()


def record_played(names):
    """A stream from these providers played: rank them earlier next time."""
    names = [n for n in (names or []) if _norm(n)]
    if not names:
        return
    with _lock:
        stats = _load_locked()
        for name in names:
            entry = stats.setdefault(_norm(name), {"tries": 0, "hits": 0, "avg_elapsed": None, "played": 0})
            entry["played"] = int(entry.get("played") or 0) + 1
        _save_locked()


def score(name):
    """Higher is better. A provider never asked scores like an average one,
    so a new addon still gets its turn."""
    with _lock:
        entry = dict(_load_locked().get(_norm(name)) or {})
    tries = int(entry.get("tries") or 0)
    hits = int(entry.get("hits") or 0)
    hit_rate = (hits + 1) / (tries + 2)
    avg = entry.get("avg_elapsed")
    speed = 1.0 / (1.0 + (float(avg) if avg is not None else 8.0) / 8.0)
    played = min(int(entry.get("played") or 0), 10) * 0.05
    return hit_rate * speed + played


def tier_size():
    """Providers per round, 0 when tiered search is off."""
    try:
        from . import app_prefs
        return max(0, int(app_prefs.get("stream_tier_size")))
    except Exception:
        return 3


def build_plan(providers, size, pinned=()):
    """Split ``providers`` (``[(name, kind)]``) into tiers of ``size`` names.

    ``pinned`` names (the remembered stream's provider, the opened catalog's)
    go into the first tier whatever their rank."""
    try:
        from . import app_prefs
        user_order = [_norm(n) for n in app_prefs.provider_priority()]
    except Exception:
        user_order = []
    user_rank = {n: i for i, n in enumerate(user_order)}
    pinned_keys = {_norm(n) for n in pinned or () if _norm(n)}

    seen = set()
    by_kind = {}
    for idx, (name, kind) in enumerate(providers):
        key = _norm(name)
        if not key or key in seen:
            continue
        seen.add(key)
        by_kind.setdefault(kind if kind in _KIND_ORDER else "id", []).append((idx, name))

    size = max(1, int(size or 1))
    plan = []
    for kind in sorted(by_kind, key=lambda k: _KIND_ORDER[k]):
        members = sorted(
            by_kind[kind],
            key=lambda item: (
                user_rank.get(_norm(item[1]), len(user_rank)),
                -score(item[1]),
                item[0],
            ),
        )
        names = [name for _idx, name in members]
        plan.extend(names[i:i + size] for i in range(0, len(names), size))

    if pinned_keys and plan:
        moved = [n for tier in plan for n in tier if _norm(n) in pinned_keys]
        plan = [[n for n in tier if _norm(n) not in pinned_keys] for tier in plan]
        plan[0] = moved + plan[0]
        plan = [tier for tier in plan if tier]
    return plan


def is_satisfying(streams, title_language=""):
    """True when a stream is in the first-choice resolution and (if audio
    languages are set) the first-choice audio: no further tier is needed."""
    from .window_common import is_first_choice_quality
    from .media_languages import preferred_audio_rank_sets, stream_language_score
    rank_sets = preferred_audio_rank_sets()
    for stream in streams or []:
        if not is_first_choice_quality(stream):
            continue
        if not rank_sets or stream_language_score(stream, rank_sets, title_language) >= 100:
            return True
    return False
