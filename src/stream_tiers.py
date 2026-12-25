"""Tiered stream search: ask a few providers first, the rest only when needed.

With dozens of addons, Nuvio plugins and custom plugins, asking every one
for every title returns 100-200 cards, keeps the network and the plugin
runner busy while playback starts, and hammers providers that are not
needed. Instead the providers are split into small sets ("tiers"):

* ID-based providers first (IMDb/TMDB lookups), then those that find the
  title in their own catalog, then the title-searching ones
  (``app_prefs.provider_kind``), then torrent addons (ID-based too, but the
  ID sets are for direct streams), each kind split into groups of
  Preferences > Streams > Providers per Search Round.
* The groups are dealt like cards from the providers ranked by Provider
  Priority and their record (how often they had streams, how fast they
  answered, how often their stream played; ``provider_stats.json``): the
  best to group a, the next to b..., so every group is about as good.
* Titles take the groups in turn: one title asks group a first, the next
  b, then c..., so no provider is asked for every title. A title keeps its
  group when opened again (its cached streams, Continue, and every episode
  of a series stay with the same providers).

The first round asks one ID set and one catalog set (Preferences > Streams: ID Sets and Catalog
Sets in First Round; catalog providers can also be
mixed into the ID sets). Rounds overlap (TierGate): the first is asked at once, the next one
ROUND_SECONDS later while fewer than three providers (Preferences >
Streams: Preferred Providers to Find) had a stream in the first-choice resolution
(Preferences > Quality Priority) and any chosen audio language have come, without
waiting for the slow providers of the earlier groups, whose answers still
count. Once they are found the groups not started yet are never asked. The details page offers the rest by hand.
"""

import json
import os
import threading
import time

_STATS_FILE_NAME = "provider_stats.json"
_lock = threading.Lock()
_stats = None  # name.casefold() -> {"tries", "hits", "avg_elapsed", "played", "last"}
_ROTATION_KEY = "__rotation__"  # in _stats: {"next": {kind: n}, "titles": {title: {kind: n}}}
_MAX_REMEMBERED_TITLES = 500

# How long a group may answer before the next one starts as well.
ROUND_SECONDS = 3.0
# Providers asked at the same time (Nuvio plugins are a Deno process each).
MAX_PARALLEL_PROVIDERS = 24
# What a provider of a group that was never started answers.
NOT_ASKED = object()

# "torrent": torrent addons. They look titles up by IMDb ID
# too, but the ID sets are for direct streams: torrents are asked after
# every direct provider and never end the search (is_satisfying).
_KIND_ORDER = {"id": 0, "catalog": 1, "title": 2, "torrent": 3}
TORRENT_KIND = "torrent"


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
    from . import database
    if database._is_testing() and database._under_user_data(path):
        return  # tests never write the real profile (as data.json)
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
    key = _norm(name)
    if key == _ROTATION_KEY:
        return 0.0
    with _lock:
        entry = dict(_load_locked().get(key) or {})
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
        return 4


def _rotation_start(kind, group_count, title_key):
    """Which of ``group_count`` groups of ``kind`` this title asks first:
    the title's own when it had one, else the next in turn."""
    if group_count <= 1:
        return 0
    with _lock:
        stats = _load_locked()
        rot = stats.get(_ROTATION_KEY)
        if not isinstance(rot, dict):
            rot = stats[_ROTATION_KEY] = {"next": {}, "titles": {}}
        titles = rot.setdefault("titles", {})
        title_key = str(title_key or "")
        remembered = (titles.get(title_key) or {}).get(kind) if title_key else None
        if isinstance(remembered, int):
            return remembered % group_count
        start = int(rot.setdefault("next", {}).get(kind) or 0) % group_count
        rot["next"][kind] = (start + 1) % group_count
        if title_key:
            titles.setdefault(title_key, {})[kind] = start
            titles[title_key]["at"] = time.time()
            if len(titles) > _MAX_REMEMBERED_TITLES:
                oldest = sorted(titles, key=lambda k: (titles[k] or {}).get("at") or 0)
                for k in oldest[:len(titles) - _MAX_REMEMBERED_TITLES]:
                    titles.pop(k, None)
        _save_locked()
    return start


def first_round_settings():
    """(ID sets, catalog sets, mix catalog into ID sets) from Preferences."""
    try:
        from . import app_prefs
        return (max(0, int(app_prefs.get("stream_first_round_id_sets"))),
                max(0, int(app_prefs.get("stream_first_round_catalog_sets"))),
                bool(app_prefs.get("stream_tier_mix_catalog")))
    except Exception:
        return 1, 1, False


def build_plan(providers, size, pinned=(), title_key=None, id_sets=None, catalog_sets=None, mix=None):
    """Split ``providers`` (``[(name, kind)]``) into sets of ``size`` names,
    in the order they are asked (see the module docstring).

    ``pinned`` names (the remembered stream's provider, the opened catalog's)
    join the first set whatever their turn. The first round (``plan[0]``)
    is ``id_sets`` ID sets and ``catalog_sets`` catalog sets together; with
    ``mix`` catalog providers have no sets of their own, they join the ID
    sets one each. Left as None, these come from Preferences."""
    pref_id, pref_cat, pref_mix = first_round_settings()
    id_sets = pref_id if id_sets is None else max(0, int(id_sets))
    catalog_sets = pref_cat if catalog_sets is None else max(0, int(catalog_sets))
    mix = pref_mix if mix is None else bool(mix)
    try:
        from . import app_prefs
        user_order = [_norm(n) for n in app_prefs.provider_priority()]
    except Exception:
        user_order = []
    user_rank = {n: i for i, n in enumerate(user_order)}
    pinned_keys = {_norm(n) for n in pinned or () if _norm(n)}

    seen = set()
    by_kind = {}
    kind_of = {}
    for idx, (name, kind) in enumerate(providers):
        key = _norm(name)
        if not key or key in seen:
            continue
        seen.add(key)
        kind = kind if kind in _KIND_ORDER else "id"
        kind_of[key] = kind
        by_kind.setdefault(kind, []).append((idx, name))

    def _ranked(kind):
        return [name for _idx, name in sorted(
            by_kind.get(kind, []),
            key=lambda item: (
                user_rank.get(_norm(item[1]), len(user_rank)),
                -score(item[1]),
                item[0],
            ),
        )]

    ranked_by_kind = {kind: _ranked(kind) for kind in by_kind}
    if mix and "catalog" in ranked_by_kind:
        # Catalog providers first in the pool, so dealing puts one in each
        # of the first sets (which take turns per title).
        ranked_by_kind["id"] = ranked_by_kind.pop("catalog") + ranked_by_kind.get("id", [])

    size = max(1, int(size or 1))
    plan = []
    carry = []  # a kind's lowest-ranked leftovers, fewer than a set
    for kind in sorted(ranked_by_kind, key=lambda k: _KIND_ORDER[k]):
        ranked = ranked_by_kind[kind]
        # Every set holds exactly ``size``: the kind's best are dealt into
        # its full sets, and what is left (fewer than ``size``) fills the
        # first set of the next kind, which is asked after this kind's.
        if carry:
            need = size - len(carry)
            plan.append(carry + ranked[:need])
            ranked = ranked[need:]
            carry = []
            if len(plan[-1]) < size:
                carry = plan.pop()
                continue
        count = len(ranked) // size
        carry = ranked[count * size:]
        if not count:
            continue
        dealt = ranked[:count * size]
        groups = [dealt[g::count] for g in range(count)]
        first = _rotation_start(kind, count, title_key)
        plan.extend(groups[first:] + groups[:first])
    if carry:
        plan.append(carry)  # the very last providers: fewer than a set

    if pinned_keys and plan:
        # Pinned names lead the first set; the rest move up a place, so
        # every set still holds ``size``.
        moved = [n for tier in plan for n in tier if _norm(n) in pinned_keys]
        order = moved + [n for tier in plan for n in tier if _norm(n) not in pinned_keys]
        plan = [order[i:i + size] for i in range(0, len(order), size)]

    # The first round: the first ``id_sets`` ID sets and ``catalog_sets``
    # sets with a catalog provider (their turn moves on per title), asked
    # together.
    def _has(tier, kind):
        return any(kind_of.get(_norm(n)) == kind for n in tier)

    picked = []
    for i, tier in enumerate(plan):
        if len([j for j in picked if _has(plan[j], "id")]) >= id_sets:
            break
        if _has(tier, "id"):
            picked.append(i)
    if not mix and catalog_sets:
        # Sets of catalog providers only before the one a kind's leftovers
        # share with them (with sets of two, the last ID provider pairs with
        # a catalog one).
        share = lambda tier: sum(1 for n in tier if kind_of.get(_norm(n)) == "catalog") / max(1, len(tier))
        cats = sorted((i for i, tier in enumerate(plan) if i not in picked and _has(tier, "catalog")),
                      key=lambda i: (-share(plan[i]), i))
        picked.extend(cats[:catalog_sets])
    if pinned_keys and plan and 0 not in picked:
        picked.insert(0, 0)  # the remembered provider is always asked first
    if len(picked) > 1 or (picked and picked[0] != 0):
        first_round = [n for i in sorted(picked) for n in plan[i]]
        plan = [first_round] + [tier for i, tier in enumerate(plan) if i not in picked]
    return plan


def has_media(streams):
    """True when a stream is media, not a web page (see is_web_page_url)."""
    from .stream_types import is_web_page_url
    return any(isinstance(s, dict) and not is_web_page_url(s.get("url")) for s in streams or [])


def preferred_target():
    """How many preferred streams end the search (Preferences > Streams >
    Preferred Streams to Find)."""
    try:
        from . import app_prefs
        return max(1, int(app_prefs.get("stream_preferred_target")))
    except Exception:
        return 3


def first_choice_streams(streams):
    """The streams in the first-choice resolution. A torrent or a web page
    never counts: the search is for a direct stream."""
    from .window_common import is_first_choice_quality
    from .stream_types import is_web_page_url, is_torrent_stream
    return [
        s for s in streams or []
        # A page is not media (it is dropped from the list too).
        if isinstance(s, dict) and not is_web_page_url(s.get("url"))
        and not is_torrent_stream(s) and is_first_choice_quality(s)
    ]


def _in_chosen_language(stream, rank_sets, title_language=""):
    from .media_languages import stream_language_score
    if not rank_sets:
        return True
    # Any of the chosen audio languages ("en, hi": English or Hindi);
    # 100 is the first choice, 49 - n a later one, 50 an unlabeled
    # stream of unknown language and 0 another language.
    score = stream_language_score(stream, rank_sets, title_language)
    return score >= 100 or 0 < score < 50


def preferred_streams(streams, title_language=""):
    """The first_choice_streams in (if audio languages are set) one of the
    chosen audio languages."""
    from .media_languages import preferred_audio_rank_sets
    rank_sets = preferred_audio_rank_sets()
    return [s for s in first_choice_streams(streams) if _in_chosen_language(s, rank_sets, title_language)]


def _provider_key(stream):
    """The provider a stream came from: several of one provider's streams
    count once (one provider's five 1080p links are one provider)."""
    names = stream.get("addon_names") or []
    if isinstance(names, str):
        names = [names]
    name = stream.get("addon_name") or (names[0] if names else "")
    name = _norm(name)
    return name or str(stream.get("url") or id(stream))


def is_satisfying(streams, title_language="", need=1):
    """True when preferred streams (see preferred_streams) from ``need``
    different providers are among these: no further tier is needed."""
    return len({_provider_key(s) for s in preferred_streams(streams, title_language)}) >= max(1, int(need))


# How long one search waits, in all, for the player to open a stream.
HOLD_SECONDS = 45.0

_player_opening = [None]


def set_player_opening(check):
    """``check()``: whether the player is opening a stream (the window sets it)."""
    _player_opening[0] = check


def player_is_opening():
    try:
        return _player_opening[0] is not None and _player_opening[0]() is True
    except Exception:
        return False


class TierGate:
    """Starts the provider groups of one search on a schedule.

    Every provider's request is submitted at once, wrapped by ``wrap``: it
    waits, without a network request or a worker slot, until its group is
    opened, and answers ``(name, NOT_ASKED)`` when the search ends first.
    The collection loop calls ``step`` as answers come and when
    ``next_open_at`` passes.

    No group is opened while the player opens a stream the user chose
    (``player_is_opening``): on a slow line dozens of searches kept it from
    starting within its time limit. ``held`` is the time spent so."""

    def __init__(self, tier_of, tier_count, auto=True, abort_event=None,
                 slots=MAX_PARALLEL_PROVIDERS, round_seconds=ROUND_SECONDS):
        self.tier_of = {_norm(k): v for k, v in (tier_of or {}).items()}
        self.count = max(1, int(tier_count or 1))
        self.round_seconds = round_seconds
        self.abort_event = abort_event
        self._events = [threading.Event() for _ in range(self.count)]
        self._cancelled = threading.Event()
        self._slots = threading.BoundedSemaphore(max(1, slots))
        self.opened = -1
        self.opened_at = 0.0
        self.held = 0.0
        self._held_since = None
        self.satisfied = False
        self.preferred_seen = set()  # providers that had a preferred stream
        self.own_languages = None  # see count_opened
        self.started = {}  # name -> monotonic time its request really started
        self._running = {}  # name as shown -> requests started, not answered
        self._running_lock = threading.Lock()
        self.open(0 if auto else self.count - 1)

    def tier(self, name):
        return self.tier_of.get(_norm(name), 0)

    def is_open(self, name):
        return self.tier(name) <= self.opened

    def open(self, upto):
        upto = min(int(upto), self.count - 1)
        for k in range(self.opened + 1, upto + 1):
            self._events[k].set()
        if upto > self.opened:
            self.opened = upto
            self.opened_at = time.monotonic()

    def cancel(self):
        """Groups not opened yet are never asked."""
        self._cancelled.set()

    def more_to_open(self):
        return self.opened < self.count - 1 and not self._cancelled.is_set()

    def next_open_at(self):
        if not self.more_to_open():
            return None
        due = self.opened_at + self.round_seconds
        return due if self._held_since is None else max(due, self._held_since + 0.5)

    def _hold(self, now):
        """Whether the next group waits for the player."""
        if self._held_since is not None:
            self.held += max(0.0, now - self._held_since)
            self._held_since = None
        if self.opened < 0 or self.held >= HOLD_SECONDS or not player_is_opening():
            return False
        self._held_since = now
        return True

    def count_opened(self, streams, title_language=""):
        """Count the opened catalog's provider as one that was found, in
        whatever resolution and audio its streams are: the user chose it.

        When none of them is in a chosen audio language, the title may have
        none anywhere: others then count in its own language too (the
        original one, or what this provider's streams name). For a user of
        English audio a Hindi film was searched at every provider."""
        from .media_languages import preferred_audio_rank_sets, stream_audio_languages
        rank_sets = preferred_audio_rank_sets()
        for stream in streams or []:
            self.preferred_seen.add(_provider_key(stream))
        if not any(_in_chosen_language(s, rank_sets, title_language) for s in streams or []):
            self.own_languages = {l for s in streams or [] for l in stream_audio_languages(s)}
            if title_language:
                self.own_languages.add(title_language)

    def _in_own_language(self, stream):
        from .media_languages import languages_match, stream_audio_languages
        named = stream_audio_languages(stream)
        return not named or any(languages_match(a, b) for a in named for b in self.own_languages)

    def note_preferred(self, streams, title_language="", need=None):
        """Count the providers of these streams' preferred ones with those
        found before; True once ``need`` (Preferences: 3) providers had one,
        in any mix of the chosen audio languages. With fewer providers the
        search just ends when every set was asked."""
        for stream in preferred_streams(streams, title_language):
            self.preferred_seen.add(_provider_key(stream))
        if self.own_languages is not None:
            for stream in first_choice_streams(streams):
                if self._in_own_language(stream):
                    self.preferred_seen.add(_provider_key(stream))
        return len(self.preferred_seen) >= (preferred_target() if need is None else max(1, int(need)))

    def mark_satisfied(self):
        self.satisfied = True
        self.cancel()

    def step(self, have_streams, opened_all_answered, now=None):
        """Open the next group when the current ones had their time (or all
        answered); True when one was opened."""
        if self.satisfied or not self.more_to_open():
            return False
        now = time.monotonic() if now is None else now
        if not opened_all_answered and now < self.opened_at + self.round_seconds:
            return False
        if self._hold(now):
            return False
        # One group at a time, found streams or not, until a stream in the
        # preferred resolution and audio comes or every group was asked. (No
        # stream after three groups used to start every remaining one at
        # once: with sets of two that was all providers after six.)
        self.open(self.opened + 1)
        return True

    def wrap(self, name, fn, use_slot=True):
        event = self._events[min(self.tier(name), self.count - 1)]

        def run(*args, **kwargs):
            while not event.is_set():
                if self._cancelled.is_set() or (self.abort_event and self.abort_event.is_set()):
                    return name, NOT_ASKED
                event.wait(0.5)
            self.started.setdefault(_norm(name), time.monotonic())
            shown = str(name or "").strip()
            with self._running_lock:
                self._running[shown] = self._running.get(shown, 0) + 1
            try:
                if not use_slot:
                    return fn(*args, **kwargs)
                with self._slots:
                    return fn(*args, **kwargs)
            finally:
                with self._running_lock:
                    left = self._running.get(shown, 1) - 1
                    if left > 0:
                        self._running[shown] = left
                    else:
                        self._running.pop(shown, None)

        return run

    def asking(self):
        """Providers asked and not answered yet, in the order they started
        (the details page shows them while the search runs)."""
        with self._running_lock:
            names = list(self._running)
        order = {n: self.started.get(_norm(n), 0.0) for n in names}
        return sorted(names, key=lambda n: order[n])
