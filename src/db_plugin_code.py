# db_plugin_code.py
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

"""Plugin code kept out of the JSON database: writing, inlining and pruning plugin code files."""

import os
import threading
import logging
import hashlib


# Nuvio plugin sources are most of the database (4.6 MB of 6.3 MB with 122
# plugins), and every save rewrote and fsynced all of them. On disk each
# scraper names a content-addressed file in plugin_code/ next to data.json
# ("code_file") instead; in memory "code" stays inline, so nothing that runs a
# plugin changes. A file is written once, when its code is new.
_PLUGIN_CODE_DIR = "plugin_code"


_plugin_code_names = {}  # code text -> file name (str hashes are cached, so lookups are cheap)


_plugin_code_files_known = set()  # paths known to exist on disk


_plugin_code_files_used = {}  # code dir -> files the last data.json written there named


def _plugin_code_name(code):
    name = _plugin_code_names.get(code)
    if name is None:
        name = hashlib.sha256(code.encode("utf-8")).hexdigest()[:40] + ".js"
        _plugin_code_names[code] = name
    return name


def _plugin_code_for_disk(payload):
    """``payload`` with plugin code replaced by file names, the
    ``(name, code)`` of every file it names, and the set of those names.
    Run under _db_lock; _write_plugin_code_files skips files already there."""
    scrapers = payload.get("plugin_scrapers") if isinstance(payload, dict) else None
    if not isinstance(scrapers, list):
        return payload, [], set()
    stored, pending, used = [], [], set()
    for scraper in scrapers:
        code = scraper.get("code") if isinstance(scraper, dict) else None
        if isinstance(code, str) and code:
            name = _plugin_code_name(code)
            if name not in used:
                pending.append((name, code))
            used.add(name)
            scraper = {k: v for k, v in scraper.items() if k != "code"}
            scraper["code_file"] = name
        stored.append(scraper)
    if not used:
        return payload, [], used
    disk = dict(payload)
    disk["plugin_scrapers"] = stored
    return disk, pending, used


def _write_plugin_code_files(target, pending):
    """Write new plugin code files (fsynced, before data.json names them)."""
    if not pending:
        return
    code_dir = target.parent / _PLUGIN_CODE_DIR
    code_dir.mkdir(parents=True, exist_ok=True)
    for name, code in pending:
        path = code_dir / name
        if str(path) in _plugin_code_files_known:
            continue
        if not path.exists():
            tmp = path.with_name(f"{name}.{os.getpid()}.{threading.get_ident()}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(code)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(path)
        _plugin_code_files_known.add(str(path))


def _prune_plugin_code_files(target, used):
    """Delete code files the database no longer names (removed or updated plugins)."""
    code_dir = target.parent / _PLUGIN_CODE_DIR
    if _plugin_code_files_used.get(str(code_dir)) == used:
        return
    _plugin_code_files_used[str(code_dir)] = set(used)
    for code, name in list(_plugin_code_names.items()):
        if name not in used:
            _plugin_code_names.pop(code, None)
    try:
        for path in code_dir.iterdir():
            if path.suffix == ".js" and path.name not in used:
                path.unlink()
                _plugin_code_files_known.discard(str(path))
    except FileNotFoundError:
        pass
    except OSError as e:
        logging.warning(f"Could not prune plugin code files: {e}")


def _inline_plugin_code(data, source):
    """Put each scraper's code back from its file after loading data.json."""
    scrapers = data.get("plugin_scrapers") if isinstance(data, dict) else None
    if not isinstance(scrapers, list):
        return
    code_dir = source.parent / _PLUGIN_CODE_DIR
    for scraper in scrapers:
        if not isinstance(scraper, dict) or not scraper.get("code_file"):
            continue
        name = str(scraper.pop("code_file"))
        if scraper.get("code"):
            continue
        try:
            code = (code_dir / name).read_text(encoding="utf-8")
        except OSError as e:
            logging.warning(f"Plugin code missing for {scraper.get('name')!r}: {e}")
            scraper["code"] = ""
            continue
        scraper["code"] = code
        _plugin_code_names[code] = name
        _plugin_code_files_known.add(str(code_dir / name))


# Names that tests patch on database (or that database rebinds) are looked up
# there at call time. Imported last: database imports this module first.
from . import database as _db  # noqa: E402
