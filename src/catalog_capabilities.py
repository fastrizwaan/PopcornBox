# catalog_capabilities.py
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

"""What an addon catalog declares it supports: resources, pagination, extras, genres, languages and ID-backed lookups."""

import re
from .content_filters import does_genre_match_filter


def get_addon_directory_catalogs():
    """Return list of available addon directory catalog sources."""
    sources = [
        {
            "id": "official",
            "name": "Official Addons",
            "url": "https://v3-cinemeta.strem.io/addon_catalog/all/official.json",
            "manifest_url": "https://v3-cinemeta.strem.io/manifest.json"
        }
    ]

    try:
        from . import database
        installed_addons = database.get_addons()
    except Exception:
        installed_addons = []

    installed_manifest_urls = {a.get("manifest_url") for a in installed_addons if a.get("manifest_url")}
    installed_ids = {a.get("id") for a in installed_addons if a.get("id")}

    seen_ids = {s["id"] for s in sources}
    for addon in installed_addons:
        addon_cats = addon.get("addonCatalogs") or []
        m_url = addon.get("manifest_url", "")
        if not addon_cats and "addon_catalog" in addon.get("resources", []):
            addon_cats = [{"type": "all", "id": addon.get("id"), "name": addon.get("name")}]

        for cat in addon_cats:
            cat_id = cat.get("id") or addon.get("id")
            if cat_id in seen_ids:
                continue
            seen_ids.add(cat_id)
            c_type = cat.get("type", "all")
            c_name = cat.get("name") or addon.get("name") or cat_id

            base = m_url.rsplit("/manifest.json", 1)[0] if "/manifest.json" in m_url else m_url.rstrip("/")
            cat_url = f"{base}/addon_catalog/{c_type}/{cat_id}.json"
            sources.append({
                "id": cat_id,
                "name": c_name,
                "url": cat_url,
                "manifest_url": m_url,
                "installed": True
            })

    for s in sources:
        m_url = s.get("manifest_url")
        s_id = s.get("id")
        if m_url in installed_manifest_urls or s_id in installed_ids:
            s["installed"] = True

    sources.append({
        "id": "installed",
        "name": "Installed",
        "is_installed_view": True
    })
    return sources


def addon_declares_resource(addon, resource_name):
    """Check an addon's declared resources without health or toggle gating.

    The addon manager must keep showing a stream/catalog toggle for addons that
    are disabled or temporarily offline, otherwise their capabilities vanish
    from the row and cannot be re-enabled.
    """
    if not isinstance(addon, dict):
        return False
    resource_name = str(resource_name or "").lower()
    resources = addon.get("resources")
    if resources is None:
        if resource_name == "catalog":
            return bool(addon.get("catalogs"))
        return resource_name in ("stream", "meta")
    declared = set()
    for resource in resources:
        if isinstance(resource, str):
            declared.add(resource.lower())
        elif isinstance(resource, dict):
            declared.add(str(resource.get("name", "")).lower())
    # Addon-directory entries expose only "addon_catalog" and are not media addons.
    if declared and declared <= {"addon_catalog"}:
        return False
    return resource_name in declared


def catalog_supports_pagination(cat):
    """Return whether a catalog declares support for Stremio's skip extra."""
    if not isinstance(cat, dict):
        return False
    if "supports_pagination" in cat:
        return bool(cat.get("supports_pagination"))
    for key in ("extra", "extraSupported", "extraRequired"):
        extras = cat.get(key) or []
        if not isinstance(extras, (list, tuple, set)):
            continue
        for extra in extras:
            name = extra.get("name") if isinstance(extra, dict) else extra
            if str(name or "").strip().lower() == "skip":
                return True
    return False


def catalog_supports_extra(cat, names):
    """Return whether a catalog declares one of the requested extras and its options."""
    if not isinstance(cat, dict):
        return False, None
    targets = {str(name or "").strip().casefold() for name in (names or [])}
    targets.discard("")
    if not targets:
        return False, None

    supported = {
        str(name or "").strip().casefold()
        for name in (cat.get("extraSupported") or [])
        if name
    }
    for extra in cat.get("extra") or []:
        extra_dict = extra if isinstance(extra, dict) else {"name": extra}
        extra_name = str(extra_dict.get("name") or "").strip().casefold()
        if extra_name in targets:
            return True, extra_dict.get("options")
    if supported & targets:
        return True, None
    return False, None


def catalog_supports_genre(cat, genre):
    """
    Check if a Stremio catalog supports filtering by the specified genre.
    Returns True if:
    - genre is empty/None/All (no genre filtering requested)
    - The catalog defines genre filtering and the genre matches supported options (case-insensitive)
    """
    if not genre or genre in ("All", "All Genres", "Genre", "all"):
        return True
    if not cat:
        return False
    g_norm = str(genre).strip().lower()

    from . import database
    is_lang = database.is_language_genre(g_norm)
    is_yr = g_norm.isdigit() and len(g_norm) == 4

    # 1. Check legacy/direct "genres" field on catalog object
    cat_genres = cat.get("genres")
    if cat_genres and isinstance(cat_genres, list) and len(cat_genres) > 0:
        for cg in cat_genres:
            if does_genre_match_filter(cg, g_norm):
                return True

    # 2. Check "extra" declarations
    extra = cat.get("extra") or []
    had_restricted_opts = False
    for ex in extra:
        ex_name = str(ex.get("name") if isinstance(ex, dict) else ex).strip().casefold()
        if is_yr and ex_name not in ("year", "genre"):
            continue
        if is_lang and ex_name not in ("language", "lang", "languages", "genre"):
            continue
        if not is_yr and not is_lang and ex_name != "genre":
            continue

        opts = ex.get("options") if isinstance(ex, dict) else None
        if opts and isinstance(opts, list) and len(opts) > 0:
            had_restricted_opts = True
            for opt in opts:
                if does_genre_match_filter(opt, g_norm):
                    return True
            continue
        elif is_yr and ex_name == "year":
            return True
        elif not is_lang and not is_yr:
            # Unrestricted genre extra accepts arbitrary narrative genres
            return True

    if had_restricted_opts:
        return False

    # 3. Check "extraSupported"
    extra_sup = {
        str(name or "").strip().casefold()
        for name in (cat.get("extraSupported") or [])
        if name
    }
    if is_yr and "year" in extra_sup:
        return True
    if is_lang and extra_sup.intersection({"language", "lang", "languages"}):
        return True
    if not is_lang and not is_yr and "genre" in extra_sup:
        return True

    # 4. Check if catalog ID or Name is dedicated to this language or year
    if is_lang:
        if catalog_is_dedicated_to_language(cat, g_norm):
            return True
    elif is_yr:
        cat_id = str(cat.get("id") or cat.get("catalog_id") or "").strip().lower()
        if cat_id in ("year", "years", "acc85513", "tmdb.year"):
            return True

    return False


def catalog_is_dedicated_to_language(cat, language):
    """True when a catalog's own id or name says it is this language's section.

    Manifests commonly declare genre options for a section ("Hindi Movies"
    offering Action/Drama), and that declaration makes the options check veto
    the catalog; its id or name is then the only proof it serves the language.
    """
    if not cat or not language:
        return False
    from . import database
    g_norm = str(language).strip().lower()
    if not database.is_language_genre(g_norm):
        return False
    lang_code = database.get_language_code(g_norm)

    def slug_matches(text):
        # Ids and titles are slugs ("tamilmv-now", "bollywood-hits"); only words
        # long enough to be unambiguous may match by prefix, so a TV catalog
        # keyed by country code ("tvgarden:gu") is not read as Gujarati.
        for tok in re.split(r'[^a-z0-9]+', text):
            for needle in (g_norm, lang_code):
                if needle and len(needle) >= 4 and (tok == needle or tok.startswith(needle)):
                    return True
        return False

    cat_id = str(cat.get("id") or cat.get("catalog_id") or "").strip().lower()
    cat_name = str(cat.get("name") or cat.get("catalog_name") or cat.get("display_name") or "").strip().lower()
    # TV-style catalogs are keyed by country code ("tvgarden:gu" named Guam), and
    # those letters collide with language codes (gu = Gujarati). A catalog named
    # for the country the code belongs to is not a language section.
    if lang_code and str(database.get_country_iso_code(cat_name) or "").lower() == str(lang_code).lower():
        return False
    if cat_id and (cat_id == g_norm or (lang_code and cat_id == lang_code)
                   or (lang_code and f"-{lang_code}-" in cat_id)
                   or (lang_code and cat_id.startswith(f"{lang_code}-"))):
        return True
    if cat_id and slug_matches(cat_id):
        return True
    return bool(cat_name) and (bool(re.search(r'\b' + re.escape(g_norm) + r'\b', cat_name)) or slug_matches(cat_name))


def catalog_supports_filter(cat, genre):
    """Whether a catalog can be asked for this filter, by declaration or by its own name.

    Non-language filters behave exactly like catalog_supports_genre; languages gain
    the id/name match, which the options veto can otherwise hide.
    """
    return catalog_supports_genre(cat, genre) or catalog_is_dedicated_to_language(cat, genre)


def country_language_names(country):
    """Canonical language genres (Hindi, Tamil, …) in which this country's titles are made."""
    from . import database
    names = []
    for code in database.get_country_languages(country):
        name = database.LANGUAGE_CODE_MAP.get(code)
        if name and name not in names:
            names.append(name)
    return names


def catalog_language_for_country(cat, country):
    """The language a catalog serves on behalf of a country, or None.

    Stremio manifests almost never declare countries, but they do expose sections
    per cinema (Hindi, Tamil, Telugu…), so a country filter is answered through
    those sections instead of dropping the catalog.
    """
    if not cat or not country:
        return None
    langs = country_language_names(country)
    # A section named for one language serves that one; a catalog that merely
    # lists languages among its options is the weaker claim.
    for lang in langs:
        if catalog_is_dedicated_to_language(cat, lang):
            return lang
    for lang in langs:
        if catalog_supports_genre(cat, lang):
            return lang
    return None


def _catalog_requires_search(catalog):
    required = catalog.get("extraRequired") or []
    if "search" in required:
        return True
    for extra in catalog.get("extra") or []:
        if isinstance(extra, dict) and extra.get("name") == "search" and extra.get("isRequired"):
            return True
    return False


def addon_has_id_backed_catalog(addon):
    """True when a Stremio addon browses a catalog keyed by IMDb/TMDB IDs.

    Such an addon indexes titles by the same ID we request streams with, so its
    streams are tied to that exact title rather than to a name search.
    """
    if not isinstance(addon, dict):
        return False
    catalogs = [
        c for c in (addon.get("catalogs") or [])
        if isinstance(c, dict) and not _catalog_requires_search(c)
    ]
    if not catalogs:
        return False
    prefixes = list(addon.get("idPrefixes") or [])
    for resource in addon.get("resources") or []:
        if isinstance(resource, dict) and resource.get("name") in ("catalog", "meta", "stream"):
            prefixes.extend(resource.get("idPrefixes") or [])
    return any(
        str(p).lower().startswith(("tt", "tmdb")) for p in prefixes if p
    )
