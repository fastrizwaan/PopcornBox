# src/backup.py
#
# Backup and Restore configuration manager for PopcornBox.
# Backs up and restores:
#   - Stremio Addons (installed addons, custom URLs, manifests, default addon state)
#   - Nuvio Plugins (repositories, scrapers, settings, enabled state)
#   - Custom Python Plugins (.py plugin files, enabled/disabled state, capabilities)
#   - Library data: Favorites, Watched items, Watch history, Continue Watching
#   - Downloads queue and history
#   - User playback preferences, stream info, and application settings

from gettext import gettext as _, ngettext
import datetime
import json
import logging
import os
import zipfile
from pathlib import Path

logger = logging.getLogger("PopcornBox.Backup")

BACKUP_FORMAT_NAME = "popcornbox_backup"
BACKUP_FORMAT_VERSION = 3


def _custom_plugins_candidate_dir():
    from . import database
    base = getattr(database, "BASE_DIR", None) or database.FLATPAK_DATA_DIR
    candidate = Path(base) / "custom_plugins"
    if database._is_testing() and database._under_user_data(candidate):
        # Restores write plugin files here: never the user's real ones.
        from . import custom_plugins
        return custom_plugins.get_custom_plugins_dir()
    return candidate


def _can_access_custom_plugins_dir():
    from . import database
    candidate = _custom_plugins_candidate_dir()
    return not (database._is_testing() and database._under_user_data(candidate))


def _get_safe_custom_plugins_dir(create=False):
    """Return custom_plugins directory unless running unpatched under tests."""
    from . import custom_plugins
    if not _can_access_custom_plugins_dir():
        return None
    if create:
        return custom_plugins.get_custom_plugins_dir()
    candidate = _custom_plugins_candidate_dir()
    return candidate if candidate.is_dir() else None


def _safe_plugin_filename(raw_name):
    """Validate a custom plugin filename as a plain .py basename (no paths/hidden/private)."""
    if not isinstance(raw_name, str):
        return None
    name = raw_name.strip()
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    if not name.lower().endswith(".py") or name.startswith("_") or name.startswith("."):
        return None
    return name


def _collect_custom_plugin_files():
    """Read all valid .py plugin files from the custom_plugins directory."""
    from . import custom_plugins
    plugins_dir = _get_safe_custom_plugins_dir(create=False)
    if not plugins_dir:
        return []
    files = []
    for filepath in sorted(plugins_dir.glob("*.py")):
        filename = _safe_plugin_filename(filepath.name)
        if not filename:
            continue
        try:
            if filepath.stat().st_size > custom_plugins.MAX_PLUGIN_FILE_BYTES:
                logger.warning(f"Skipping oversized custom plugin in backup: {filename}")
                continue
            code = filepath.read_text(encoding="utf-8")
            files.append({"filename": filename, "code": code})
        except Exception as e:
            logger.warning(f"Failed to read custom plugin {filename} for backup: {e}")
    return files


def get_default_backup_filename():
    """Generate a default backup file name with current timestamp."""
    now_str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"PopcornBox_Backup_{now_str}.zip"


def create_backup_data():
    """
    Gather all addons, Nuvio plugins, library data (favorites,
    watched, history, continue watching), downloads, and settings into a clean dictionary.
    """
    from . import database

    addons = database.get_addons()
    nuvio_repos = database.get_plugin_repositories()
    nuvio_scrapers = database.get_plugin_scrapers()
    nuvio_settings = database.get_setting("plugins_scraper_settings", {}) or {}
    nuvio_enabled = database.get_setting("plugins_enabled", True)
    nuvio_group_by = database.get_setting("plugins_group_by_repository", False)

    custom_plugins_enabled = database.get_setting("custom_plugins_enabled", True)
    disabled_custom_scrapers = database.get_setting("disabled_custom_scrapers", [])
    if not isinstance(disabled_custom_scrapers, list):
        disabled_custom_scrapers = []
    disabled_custom_capabilities = database.get_setting("disabled_custom_scraper_capabilities", {})
    if not isinstance(disabled_custom_capabilities, dict):
        disabled_custom_capabilities = {}
    custom_plugin_files = _collect_custom_plugin_files()

    favorites = database.get_favorites()
    watched = database.get_watched()
    history = database.get_history()
    continue_watching = database.get_continue_watching()
    dismissed_cw = list(database.get_continue_watching_dismissals())
    downloads = database.get_downloads()

    # Get all settings excluding sensitive keys (like Stremio session auth tokens)
    all_settings = database.get_all_settings()
    sensitive_keys = {"stremio_auth_key"}
    settings_to_backup = {k: v for k, v in all_settings.items() if k not in sensitive_keys}

    # Every player/UI setting is written out, defaults included, so a restore
    # reproduces them exactly.
    from . import settings_store
    for key in settings_store.SCHEMA:
        settings_to_backup[settings_store.db_key(key)] = settings_store.settings.get_value(key)
    settings_to_backup.setdefault("removed_default_addons", database.get_setting("removed_default_addons", []))
    settings_to_backup.pop(settings_store.MIGRATED_FLAG, None)

    payload = {
        "format": BACKUP_FORMAT_NAME,
        "version": BACKUP_FORMAT_VERSION,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "app_version": "5.9",
        "addons": addons,
        "nuvio": {
            "enabled": bool(nuvio_enabled),
            "group_by_repository": bool(nuvio_group_by),
            "repositories": nuvio_repos,
            "scrapers": nuvio_scrapers,
            "scraper_settings": nuvio_settings,
        },
        "custom_plugins": {
            "enabled": bool(custom_plugins_enabled),
            "disabled_scrapers": list(disabled_custom_scrapers),
            "disabled_capabilities": dict(disabled_custom_capabilities),
            "files": custom_plugin_files,
        },
        "favorites": favorites,
        "watched": watched,
        "history": history,
        "continue_watching": continue_watching,
        "user_dismissed_continue_watching": dismissed_cw,
        "downloads": downloads,
        "settings": settings_to_backup,
    }
    return payload


def create_backup(output_path):
    """
    Create a backup archive (.zip) or JSON file at output_path.
    Returns (success: bool, message: str, summary: dict).
    """
    try:
        data = create_backup_data()
        out_path = Path(output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        is_zip = str(output_path).lower().endswith(".zip")
        if is_zip:
            with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                json_str = json.dumps(data, indent=2, ensure_ascii=False)
                zf.writestr("backup.json", json_str)
                for pf in data.get("custom_plugins", {}).get("files", []):
                    fname = pf.get("filename")
                    code = pf.get("code")
                    if fname and isinstance(code, str):
                        zf.writestr(f"custom_plugins/{fname}", code.encode("utf-8"))
            logger.info(f"Created ZIP backup at {output_path}")
        else:
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            logger.info(f"Created JSON backup at {output_path}")

        summary = {
            "addons_count": len(data.get("addons", [])),
            "nuvio_repos_count": len(data.get("nuvio", {}).get("repositories", [])),
            "nuvio_scrapers_count": len(data.get("nuvio", {}).get("scrapers", [])),
            "custom_plugins_count": len(data.get("custom_plugins", {}).get("files", [])),
            "favorites_count": len(data.get("favorites", [])),
            "watched_count": len(data.get("watched", [])),
            "history_count": len(data.get("history", [])),
            "continue_watching_count": len(data.get("continue_watching", [])),
            "downloads_count": len(data.get("downloads", [])),
            "path": str(output_path),
            "is_zip": is_zip,
        }

        parts = [ngettext("{n} addon", "{n} addons", summary['addons_count']).format(n=summary['addons_count'])]
        if summary['favorites_count']:
            parts.append(ngettext("{n} favorite", "{n} favorites", summary['favorites_count']).format(n=summary['favorites_count']))
        if summary['continue_watching_count']:
            parts.append(_("{n} continue watching").format(n=summary['continue_watching_count']))
        if summary['history_count']:
            parts.append(_("{n} history").format(n=summary['history_count']))
        if summary['watched_count']:
            parts.append(_("{n} watched").format(n=summary['watched_count']))
        if summary['nuvio_repos_count']:
            parts.append(ngettext("{n} Nuvio repo", "{n} Nuvio repos", summary['nuvio_repos_count']).format(n=summary['nuvio_repos_count']))
        elif summary['nuvio_scrapers_count']:
            parts.append(ngettext("{n} Nuvio scraper", "{n} Nuvio scrapers", summary['nuvio_scrapers_count']).format(n=summary['nuvio_scrapers_count']))
        if summary['custom_plugins_count']:
            parts.append(ngettext("{n} custom plugin", "{n} custom plugins", summary['custom_plugins_count']).format(n=summary['custom_plugins_count']))
        msg = _("Backup created: {contents}").format(contents=", ".join(parts))
        return True, msg, summary
    except Exception as e:
        logger.error(f"Failed to create backup: {e}", exc_info=True)
        return False, f"Backup failed: {e}", {}


def restore_backup(input_path):
    """
    Restore addons, plugins, library data (favorites,
    watched, history, continue watching), downloads, and settings from
    a backup (.zip or .json).
    Returns (success: bool, message: str, summary: dict).
    """
    from . import database

    in_path = Path(input_path)
    if not in_path.is_file():
        return False, f"File not found: {input_path}", {}

    try:
        from . import custom_plugins
        payload = None
        zip_custom_plugins = {}

        if zipfile.is_zipfile(input_path):
            with zipfile.ZipFile(input_path, "r") as zf:
                target_json = None
                for name in zf.namelist():
                    if name.endswith("backup.json") or (name.endswith(".json") and not target_json):
                        target_json = name

                if not target_json:
                    return False, "Invalid backup: no backup.json found inside zip archive", {}

                with zf.open(target_json) as jf:
                    payload = json.loads(jf.read().decode("utf-8"))

                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    parts = info.filename.replace("\\", "/").split("/")
                    if len(parts) != 2 or parts[0] != "custom_plugins":
                        continue
                    fname = _safe_plugin_filename(parts[1])
                    if not fname or info.file_size > custom_plugins.MAX_PLUGIN_FILE_BYTES:
                        continue
                    try:
                        zip_custom_plugins[fname] = zf.read(info).decode("utf-8")
                    except Exception as e:
                        logger.warning(f"Skipping unreadable custom plugin {info.filename} in zip: {e}")
        else:
            with open(input_path, "r", encoding="utf-8") as f:
                payload = json.load(f)

        if not payload:
            return False, "Backup file is empty or invalid", {}

        # Handle legacy raw Stremio addons list export
        if isinstance(payload, list):
            payload = {"addons": payload}

        # 1. Restore Addons
        addons = payload.get("addons", [])
        restored_addons = 0
        restored_addon_ids = set()
        if isinstance(addons, list):
            for a in addons:
                if isinstance(a, dict) and (a.get("manifest_url") or a.get("id")):
                    database.add_addon(a, sync_to_remote=False)
                    if a.get("id"):
                        restored_addon_ids.add(str(a["id"]))
                    restored_addons += 1

        # 2. Restore settings before plugin-specific sections so explicit
        # plugin sections remain authoritative if edited or present.
        settings = payload.get("settings", {})
        if isinstance(settings, dict):
            safe_settings = {k: v for k, v in settings.items() if k != "stremio_auth_key"}
            database.set_settings_batch(safe_settings)
            removed_defaults = safe_settings.get("removed_default_addons", [])
            if isinstance(removed_defaults, list):
                for def_id in removed_defaults:
                    if def_id and str(def_id) not in restored_addon_ids:
                        database.remove_addon(addon_id=def_id, sync_to_remote=False)

        # 3. Restore Nuvio Plugins
        nuvio = payload.get("nuvio", {})
        restored_nuvio_repos = 0
        restored_nuvio_scrapers = 0
        if isinstance(nuvio, dict):
            for r in nuvio.get("repositories", []):
                if isinstance(r, dict) and r.get("manifest_url"):
                    database.save_plugin_repository(r)
                    restored_nuvio_repos += 1

            scrapers = nuvio.get("scrapers", [])
            if isinstance(scrapers, list) and scrapers:
                database.save_plugin_scrapers(scrapers)
                restored_nuvio_scrapers = len(scrapers)

            scraper_settings = nuvio.get("scraper_settings")
            if isinstance(scraper_settings, dict):
                database.set_setting("plugins_scraper_settings", scraper_settings)

            if "enabled" in nuvio:
                database.set_setting("plugins_enabled", bool(nuvio["enabled"]))
            if "group_by_repository" in nuvio:
                database.set_setting("plugins_group_by_repository", bool(nuvio["group_by_repository"]))

        # 4. Restore Custom Python Plugins
        cp_data = payload.get("custom_plugins", {})
        files_to_restore = {}
        if isinstance(cp_data, dict):
            for entry in cp_data.get("files", []):
                if not isinstance(entry, dict):
                    continue
                fname = _safe_plugin_filename(entry.get("filename"))
                code = entry.get("code")
                if fname and isinstance(code, str):
                    if len(code.encode("utf-8")) <= custom_plugins.MAX_PLUGIN_FILE_BYTES:
                        files_to_restore[fname] = code

            if "enabled" in cp_data:
                database.set_setting("custom_plugins_enabled", bool(cp_data["enabled"]))
            if isinstance(cp_data.get("disabled_scrapers"), list):
                database.set_setting("disabled_custom_scrapers", list(cp_data["disabled_scrapers"]))
            if isinstance(cp_data.get("disabled_capabilities"), dict):
                database.set_setting("disabled_custom_scraper_capabilities", dict(cp_data["disabled_capabilities"]))

        for fname, code in zip_custom_plugins.items():
            if fname not in files_to_restore:
                files_to_restore[fname] = code

        restored_custom_plugins = 0
        if files_to_restore:
            plugins_dir = _get_safe_custom_plugins_dir(create=True)
            if plugins_dir is not None:
                for fname, code in files_to_restore.items():
                    tmp = plugins_dir / f".{fname}.tmp"
                    tmp.write_text(code, encoding="utf-8")
                    os.replace(tmp, plugins_dir / fname)
                    restored_custom_plugins += 1

        if _can_access_custom_plugins_dir() and (restored_custom_plugins > 0 or isinstance(cp_data, dict)):
            custom_plugins.load_all_custom_scrapers(force_reload=True)

        # Plugin repositories come back with the settings (their URL list);
        # download the files of any whose folder is missing, in the background.
        from . import custom_plugin_repos
        if _can_access_custom_plugins_dir() and custom_plugin_repos.get_repositories():
            import threading

            def _restore_repos():
                if custom_plugin_repos.restore_missing_files():
                    custom_plugins.reload_custom_scrapers_async(force=True)

            threading.Thread(target=_restore_repos, daemon=True, name="CustomPluginRepoRestore").start()

        # CloudStream repositories and the installed plugin list come back
        # with the settings; their plugin files are downloaded again.
        try:
            from . import cloudstream
            if cloudstream.get_installed() and not database._is_testing():
                import threading

                threading.Thread(target=cloudstream.restore_missing_files, daemon=True,
                                 name="CloudStreamRestore").start()
        except Exception as e:
            logger.warning(f"CloudStream plugins not restored: {e}")

        # 5. Restore Favorites
        favorites = payload.get("favorites", [])
        restored_favorites = 0
        if isinstance(favorites, list) and favorites:
            restored_favorites = database.add_favorites_batch(favorites, sync_to_remote=False)

        # 6. Restore Watched
        watched = payload.get("watched", [])
        restored_watched = 0
        if isinstance(watched, list) and watched:
            restored_watched = database.add_watched_batch(watched)

        # 7. Restore History
        history = payload.get("history", [])
        restored_history = 0
        if isinstance(history, list) and history:
            restored_history = database.add_history_batch(history, sync_to_remote=False)

        # 8. Restore Continue Watching
        cw = payload.get("continue_watching", [])
        restored_cw = 0
        if isinstance(cw, list) and cw:
            restored_cw = database.add_continue_watching_batch(cw, sync_to_remote=False)

        # 9. Restore user dismissed continue watching
        dismissed = payload.get("user_dismissed_continue_watching", [])
        if isinstance(dismissed, list) and dismissed:
            restored_cw_ids = set()
            for it in (cw if isinstance(cw, list) else []):
                restored_cw_ids.update(database._continue_watching_item_ids(it))
            valid_dismissals = [d for d in dismissed if str(d) not in restored_cw_ids]
            if valid_dismissals:
                database.add_continue_watching_dismissals_batch(valid_dismissals)

        # 10. Restore Downloads
        downloads = payload.get("downloads", [])
        restored_downloads = 0
        if isinstance(downloads, list) and downloads:
            restored_downloads = database.add_downloads_batch(downloads)

        # 11. Clear stream & catalog caches
        database.clear_all_cached_streams_async()
        database.clear_all_cached_catalogs()
        try:
            from . import api
            api.invalidate_catalogs_cache()
        except Exception:
            pass

        summary = {
            "addons_count": restored_addons,
            "nuvio_repos_count": restored_nuvio_repos,
            "nuvio_scrapers_count": restored_nuvio_scrapers,
            "custom_plugins_count": restored_custom_plugins,
            "favorites_count": restored_favorites,
            "watched_count": restored_watched,
            "history_count": restored_history,
            "continue_watching_count": restored_cw,
            "downloads_count": restored_downloads,
        }

        parts = [ngettext("{n} addon", "{n} addons", restored_addons).format(n=restored_addons)]
        if restored_favorites:
            parts.append(ngettext("{n} favorite", "{n} favorites", restored_favorites).format(n=restored_favorites))
        if restored_cw:
            parts.append(_("{n} continue watching").format(n=restored_cw))
        if restored_history:
            parts.append(_("{n} history").format(n=restored_history))
        if restored_watched:
            parts.append(_("{n} watched").format(n=restored_watched))
        if restored_nuvio_repos:
            parts.append(ngettext("{n} Nuvio repo", "{n} Nuvio repos", restored_nuvio_repos).format(n=restored_nuvio_repos))
        elif restored_nuvio_scrapers:
            parts.append(ngettext("{n} Nuvio scraper", "{n} Nuvio scrapers", restored_nuvio_scrapers).format(n=restored_nuvio_scrapers))
        if restored_custom_plugins:
            parts.append(ngettext("{n} custom plugin", "{n} custom plugins", restored_custom_plugins).format(n=restored_custom_plugins))
        msg = _("Restored {contents}").format(contents=", ".join(parts))
        logger.info(f"Restore complete: {msg}")
        return True, msg, summary
    except Exception as e:
        logger.error(f"Failed to restore backup: {e}", exc_info=True)
        return False, f"Restore failed: {e}", {}
