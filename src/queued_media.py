"""Files added to the playlist behind a catalog title.

The window tracks one catalog title (``_current_playing_item`` and the state of
its stream). When mpv moves on to a file the user added, that title is set
aside, or the file's position would be saved as its progress; it is taken back
when its playlist entry plays again.
"""
from .utils import logger

# What belongs to the title's stream, and its value while an added file plays.
_TITLE_STATE = {
    "_current_playing_item": None,
    "stream_queue": (),
    "_pending_subtitle_request": None,
    "_is_hls_proxy_active": False,
    "_hls_time_offset": 0.0,
    "_hls_total_duration": None,
    "_hls_session_id": None,
}


def _current_entry_id(playlist):
    return next((e.get("id") for e in playlist or [] if e.get("current")), None)


def is_aside(win):
    return isinstance(getattr(win, "_title_aside", None), dict)


def note_added(win):
    """A file is about to be added: remember the title's playlist entry."""
    if getattr(win, "_current_playing_item", None):
        win._title_entry_id = _current_entry_id(win.mpv.playlist)


def forget(win):
    win._title_entry_id = None
    win._title_aside = None


def entry_started(win):
    """For mpv's start-file event (its thread): the entry now playing, for
    ``sync`` to act on, or None when nothing was added behind a title."""
    title_id = getattr(win, "_title_entry_id", None)
    if title_id is None:
        return None
    playlist = win.mpv.playlist or []
    present = any(e.get("id") == title_id for e in playlist)
    return title_id, _current_entry_id(playlist), present


def sync(win, started):
    """Set the title aside or take it back, after a file started."""
    title_id, current_id, present = started
    if title_id != getattr(win, "_title_entry_id", None):
        return
    if current_id == title_id:
        if is_aside(win):
            take_back(win, resume=True)
    elif present:
        if not getattr(win, "is_loading_stream", False):
            set_aside(win)
    elif getattr(win, "_current_playing_item", None):
        # Another stream replaced the whole playlist.
        forget(win)


def set_aside(win):
    """Save the title at its last known position (mpv's clock may already be
    the next file's) and stop tracking it."""
    item = getattr(win, "_current_playing_item", None)
    if not item:
        return
    try:
        save_watched(win, item, float(item.get("position") or 0.0), float(item.get("duration") or 0.0))
    except Exception as e:
        logger.debug(f"Error saving progress of the title before an added file: {e}")
    win._title_aside = {name: getattr(win, name, empty) for name, empty in _TITLE_STATE.items()}
    for name, empty in _TITLE_STATE.items():
        setattr(win, name, list(empty) if isinstance(empty, tuple) else empty)
    win._request_seek_position = None
    win._reset_skip_segments()
    win._cancel_next_episode_prefetch()


def take_back(win, resume=False):
    """Track the title set aside again; True when there was one."""
    aside = getattr(win, "_title_aside", None)
    if not isinstance(aside, dict):
        return False
    win._title_aside = None
    if getattr(win, "_current_playing_item", None):
        return False  # Another title plays by now.
    for name, value in aside.items():
        setattr(win, name, value)
    item = aside["_current_playing_item"]
    position = float(item.get("position") or 0.0)
    if (resume and position > 10 and float(item.get("progress") or 0.0) < 0.92
            and not aside["_is_hls_proxy_active"]):
        # The first ticks, before the seek, are no progress.
        win._request_seek_position = win._seek_after_loaded = position
    return True


def is_series(item):
    return bool(
        item.get("type") in ["series", "anime", "tv"]
        or item.get("season") is not None
        or item.get("episode") is not None
    )


def save_watched(win, item, position, duration):
    """Save where the title was left; a finished one makes way for the next
    episode or leaves Continue Watching."""
    if position <= 0:
        return
    from . import database
    progress = min(1.0, position / duration) if duration > 0 else 0.0
    # Require genuine completion: at least 600s watched, progress >= 0.92, duration >= 600s
    # (or for short clips, progress >= 0.92 and duration > 30s)
    finished = progress >= 0.92 and (
        position >= 600 or (30 < duration < 600 and duration - position <= 30))
    if not finished:
        database.save_continue_watching_async(item)
    elif is_series(item):
        win._advance_continue_watching_for_item(item)
    else:
        database.remove_continue_watching(item.get("id") or item.get("imdb_id"), blacklist=False)
