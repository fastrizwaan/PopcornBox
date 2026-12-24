"""Play what was downloaded: Continue on a movie or episode that is in
Downloads plays that copy, the version the user chose, instead of searching
the web streams again."""

import os

from . import database, http_downloader
from gettext import gettext as _


def _same(a, b):
    return (a is None and b is None) or (a is not None and b is not None and str(a) == str(b))


def download_stream(ids, season=None, episode=None):
    """A play-queue stream for the download of ``ids`` (any id the title is
    stored under) at season/episode, or None.

    A finished HTTP download plays its file. A torrent plays through its
    download, finished or not: what is on disk plays at once, the rest comes
    from the swarm. A partial HTTP download is not playable yet."""
    wanted = {str(i) for i in ids or () if i}
    if not wanted:
        return None
    torrents = []
    for d in database.get_downloads():
        if str(d.get("item_id") or "") not in wanted:
            continue
        if d.get("clip"):
            continue
        if d.get("record_seconds"):
            continue  # Play on a channel is for what is on now
        if not (_same(d.get("season"), season) and _same(d.get("episode"), episode)):
            continue
        name = d.get("name") or _("Downloads")
        if d.get("is_http"):
            final, _part = http_downloader.find_existing(d.get("file_path"))
            if final:
                return {"url": final, "is_local": True, "filename": os.path.basename(final),
                        "stream_title": name, "from_download": d.get("info_hash")}
        elif d.get("magnet"):
            torrents.append(d)
    if not torrents:
        return None
    # A finished one first: it plays without the swarm.
    d = max(torrents, key=lambda d: bool(d.get("finished") or d.get("status") in ("finished", "completed")))
    return {"magnet": d["magnet"], "url": d["magnet"], "hash": d.get("info_hash"),
            "file_index": d.get("file_index"), "stream_title": d.get("name") or "",
            "from_download": d.get("info_hash")}


def with_download_first(stream, queue):
    """``queue`` with the download ``stream`` at its head (the web streams
    stay behind it, for when the file is gone)."""
    rest = [s for s in queue or () if not (isinstance(s, dict) and s.get("from_download"))]
    return [stream] + rest
