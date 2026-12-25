# db_title_reset.py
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

"""Forgetting what is saved of one title, so that it opens as if for the first time."""

import re

# Saved per episode, "<prefix><id>_<season>_<episode>" (both empty for a film).
_EPISODE_PREFIXES = ("working_stream_", "stream_history_", "preferred_audio_", "preferred_sub_",
                     "saved_external_subtitle_")
# Saved once, "<prefix><id>".
_TITLE_PREFIXES = ("last_s_", "preferred_provider_", "preferred_direct_provider_", "quality_filter_")


def title_setting_key(title):
    """How a title's name is written in a setting's name (track choices are
    also kept under it)."""
    return re.sub(r"[^\w]+", "_", str(title or "").strip().casefold()).strip("_")


def _known_ids(ids):
    """``ids`` and those the title's saved details and Continue Watching row
    give. One step only: ids of ids could be another title's."""
    known = [str(i).strip() for i in ids or [] if i and str(i).strip()]
    asked = set(known)
    found = [_db.get_cached_metadata(i) for i in known]
    found += [e for e in _db._read_db().get("continue_watching", [])
              if _db._continue_watching_item_ids(e) & asked]
    titles = []
    for entry in found:
        if not isinstance(entry, dict):
            continue
        titles.append(entry.get("title") or entry.get("name"))
        aliases = entry.get("alias_ids")
        for value in (entry.get("id"), entry.get("imdb_id"), entry.get("custom_plugin_route_id"),
                      *(aliases if isinstance(aliases, (list, tuple)) else [])):
            if value and str(value) not in known:
                known.append(str(value))
    return known, [t for t in titles if t]


def _is_setting_of(key, ids, names, year):
    for prefix in _EPISODE_PREFIXES:
        if key.startswith(prefix):
            rest = re.fullmatch(r"(.+)_\d*_\d*", key[len(prefix):], re.S)
            if not rest:
                return False
            named = re.fullmatch(r"title_(?:movie|series)_(\d*)_(.+)", rest.group(1), re.S)
            return rest.group(1) in ids or bool(
                named and named.group(2) in names and (not year or named.group(1) in ("", year)))
    for prefix in _TITLE_PREFIXES:
        if key.startswith(prefix):
            return key[len(prefix):] in ids
    if key.startswith("last_ep_"):
        return key[len("last_ep_"):].rpartition("_")[0] in ids
    return False


def reset_title(item_ids, titles=(), year=""):
    """Forget the position, the streams that played, the track, provider and
    quality choices, the matched title and the cached details, streams and
    subtitles of a title, all its episodes. Favorites, Seen and downloads
    stay. Returns the ids it was saved under."""
    ids, more_titles = _known_ids(item_ids)
    if not ids:
        return []
    item = {"id": ids[0], "alias_ids": ids}
    # As the user's own removal: a sync does not bring the position back.
    _db.remove_continue_watching(item, blacklist=True, user_action=True)
    _db.remove_history(item)
    id_set, year = set(ids), str(year or "")
    names = {title_setting_key(t) for t in [*titles, *more_titles] if t} - {""}
    with _db._db_lock:
        db = _db._read_db()
        settings = db.setdefault("settings", {})
        for key in [k for k in settings if isinstance(k, str) and _is_setting_of(k, id_set, names, year)]:
            del settings[key]
        matches = settings.get("title_matches")
        if isinstance(matches, dict):
            settings["title_matches"] = {k: v for k, v in matches.items() if k not in id_set}
        _db._write_db(db)
    with _db._cache_db_lock:
        conn = _db._get_cache_db()
        cur = conn.cursor()
        for i in ids:
            cur.execute("DELETE FROM metadata_cache WHERE id = ?", (i,))
            cur.execute("DELETE FROM item_genres WHERE item_id = ?", (i,))
            cur.execute("DELETE FROM item_countries WHERE item_id = ?", (i,))
            for kind in ("movie", "tv", "movie-by-name", "tv-by-name"):
                cur.execute("DELETE FROM item_ratings WHERE rating_key = ?", (f"{kind}:{i}",))
            for table, prefix in (("stream_cache", f"{i}:"), ("subtitle_cache", f"subs_{i}_")):
                cur.execute(f"DELETE FROM {table} WHERE substr(cache_key, 1, ?) = ?", (len(prefix), prefix))
        conn.commit()
    return ids


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
