# main.py
#
# Copyright 2026 Diego Povliuk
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

import os
import gi
import sys
import subprocess
import resource
from typing import cast
from gettext import gettext as _

try:
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < hard:
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(hard, 8192), hard))
except Exception:
    pass

gi.require_version("Adw", "1")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gio, GLib, Gtk

from .window import PopcornBoxWindow, CineWindow
from .preferences import Preferences, settings
from .mpris import MPRIS
from .save_session import is_same_playlist
from .utils import logger, debug_log
from . import doh

# Initialize secure DNS-over-HTTPS
doh.init_doh()

# Vulkan renderer: with the GL renderer every new popup surface (menus,
# dropdowns, popovers) cost ~0.75 s on NVIDIA. The mpv video area is a
# Gtk.GLArea, which GTK composites under Vulkan as well. GSK_RENDERER set
# by the user (e.g. GSK_RENDERER=gl as a fallback) still wins.
os.environ.setdefault("GSK_RENDERER", "vulkan")

# Set the icon shown in gnome sound settings
os.environ["PIPEWIRE_PROPS"] = '{application.icon-name="io.github.fastrizwaan.PopcornBox"}'

_SIDECAR_EXTENSIONS = ('.torrent', '.srt', '.sub', '.txt', '.nfo', '.json')


def _is_sidecar_file(name):
    return str(name or "").lower().endswith(_SIDECAR_EXTENSIONS)



def _home_ready(win):
    """Home's feed is built (its first rows are in place), or the user has
    already moved on to another page (playing a file, details...)."""
    stack = getattr(win, "main_stack", None)
    if stack is not None and stack.get_visible_child_name() not in (None, "library"):
        return True
    box = getattr(win, "discover_box", None)
    if box is None or not getattr(box, "_is_home_feed", False):
        return False
    count, child = 0, box.get_first_child()
    while child is not None and count < 3:
        count += 1
        child = child.get_next_sibling()
    return count >= 3


def _add_tmdb_logo(about):
    """Show the TMDB logo under the attribution text of the About dialog.

    TMDB's API terms ask for its logo in the About section. Adw.AboutDialog
    has no slot for an image, so it goes right after the comments label; if
    libadwaita changes its layout the notice stays, only the logo is missing.
    """
    def find(widget):
        if isinstance(widget, Gtk.Label) and widget.get_label() == about.get_comments():
            return widget
        child = widget.get_first_child()
        while child is not None:
            found = find(child)
            if found is not None:
                return found
            child = child.get_next_sibling()
        return None

    label = find(about.get_child())
    box = label.get_parent() if label is not None else None
    if not isinstance(box, Gtk.Box):
        logger.warning("Could not place the TMDB logo in the About dialog")
        return
    logo = Gtk.Picture.new_for_resource("/io/github/fastrizwaan/PopcornBox/tmdb-logo.svg")
    logo.set_alternative_text("TMDB")
    # Kept small: the terms want it less prominent than the app's own logo.
    clamp = Adw.Clamp(child=logo, maximum_size=120, tightening_threshold=120,
                      margin_top=12, margin_bottom=12)
    box.insert_child_after(clamp, label)


class PopcornBoxApplication(Adw.Application):
    """The main application singleton class."""

    def __init__(self):
        debug_log("PopcornBoxApplication.__init__ START")
        super().__init__(
            application_id="io.github.fastrizwaan.PopcornBox",
            flags=Gio.ApplicationFlags.HANDLES_OPEN,
            resource_base_path="/io/github/fastrizwaan/PopcornBox",
        )

        self.add_main_option(
            "new-window",
            ord("n"),
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            _("Open a new window"),
            None,
        )

        self.connect("shutdown", self._on_shutdown)
        debug_log("PopcornBoxApplication.__init__ DONE")

    def do_startup(self):
        debug_log("PopcornBoxApplication.do_startup START")
        self.mpris = MPRIS(self)
        debug_log("PopcornBoxApplication.do_startup MPRIS ready")

        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().props.color_scheme = Adw.ColorScheme.FORCE_DARK
        try:
            from . import stall_watch
            stall_watch.start()  # only with POPCORNBOX_STALL_LOG=1
        except Exception as e:
            logger.warning(f"Could not start the stall logger: {e}")
        try:
            # Open the cache database before any worker can: the first opener
            # holds its lock while doing so, and the window's first query
            # would wait behind whichever worker got there first.
            from . import database
            database._get_cache_db()
        except Exception as e:
            logger.warning(f"Could not open the cache database: {e}")
        try:
            from . import appearance
            appearance.install()
        except Exception as e:
            logger.warning(f"Could not apply appearance settings: {e}")
        try:
            from . import api
            api.apply_disk_cache_limit()
        except Exception:
            pass
        try:
            # Settings live in the database now; bring over what was saved
            # in GSettings, then note current values so later changes made
            # underneath (a backup restore) can be announced.
            from . import app_settings, settings_sync
            app_settings.migrate_from_gsettings()
            app_settings.settings.reload()
            settings_sync.ensure_app_sync()
        except Exception as e:
            logger.warning(f"Could not set up settings sync: {e}")
        try:
            from . import tmdb_languages
            tmdb_languages.apply_locale_defaults()
        except Exception as e:
            logger.warning(f"Could not apply the locale's catalog defaults: {e}")
        try:
            from . import media_languages
            media_languages.seed_audio_languages()
        except Exception as e:
            logger.warning(f"Could not set the default audio languages: {e}")

        self._create_action("new-window", lambda *a: self.activate(), ["<primary>n"])
        self._create_action("quit", lambda *a: self._quit_via_windows(), ["<primary>q"])
        self._create_action("about", self._on_about_action)
        self._create_action(
            "preferences", self.on_preferences_action, ["<primary>comma"]
        )
        debug_log("PopcornBoxApplication.do_startup DONE")

    def do_activate(self):
        debug_log("PopcornBoxApplication.do_activate START - Instantiating PopcornBoxWindow")
        win = PopcornBoxWindow(application=self, is_activate=True)
        debug_log("PopcornBoxApplication.do_activate - PopcornBoxWindow created, calling win.present()")
        win.present()
        debug_log("PopcornBoxApplication.do_activate DONE - win.present() finished")
        # Kept torrents resume (and old ones are cleaned up) in the background,
        # one at a time, once Home has loaded.
        from . import player
        player.schedule_background_resume(lambda: _home_ready(win))
        from . import season_downloads
        season_downloads.set_notifier(lambda text: GLib.idle_add(win._show_toast, text))

    def _open_app_links(self, links):
        """Open parsed stremio:// / nuvio:// detail links in the browsing UI."""
        win = cast(PopcornBoxWindow, self._live_window())
        if not win:
            win = PopcornBoxWindow(application=self, is_activate=True)
        win.present()

        def show(meta):
            stub = {"id": meta["id"], "type": meta["type"], "title": _("Loading..."), "medium_cover_image": ""}
            if meta["id"].startswith("tt"):
                stub["imdb_id"] = meta["id"]
            win._on_movie_clicked(stub)
            return GLib.SOURCE_REMOVE

        # Only the last link is shown: each one replaces the details page.
        GLib.idle_add(show, links[-1])

    def do_open(self, files, n_files, hint):
        from .share_links import APP_LINK_SCHEMES, parse_app_link

        app_links, media_files = [], []
        for gfile in files:
            if (gfile.get_uri_scheme() or "").lower() in APP_LINK_SCHEMES:
                meta = parse_app_link(gfile.get_uri())
                if meta:
                    app_links.append(meta)
                else:
                    logger.warning(f"Unsupported app link: {gfile.get_uri()}")
            else:
                media_files.append(gfile)
        if app_links:
            self._open_app_links(app_links)
        if not media_files:
            if not app_links and not self._live_window():
                self.activate()
            return
        files = media_files

        win: PopcornBoxWindow = cast(PopcornBoxWindow, self._live_window())
        open_new = settings.get_boolean("open-new-windows") or not win

        if open_new:
            win = PopcornBoxWindow(application=self)
            win.start_page.set_visible(False)

            first_video_path = None
            for gfile in files:
                first_video_path = self.find_first_file(gfile)

                if first_video_path:
                    break

            if first_video_path and not _is_sidecar_file(first_video_path):
                try:
                    cmd = [
                        "ffprobe",
                        "-v",
                        "error",
                        "-select_streams",
                        "v:0",
                        "-show_entries",
                        "stream=width,height:stream_side_data=rotation",
                        "-of",
                        "csv=s=x:p=0",
                        first_video_path,
                    ]
                    output = subprocess.check_output(
                        cmd, text=True, timeout=2, stderr=subprocess.DEVNULL
                    ).strip()

                    if output:
                        # "1920x1080x-90" or just "1920x1080"
                        parts = output.splitlines()[0].split("x")

                        width = int(parts[0])
                        height = int(parts[1])

                        try:
                            rotation = int(parts[2]) if len(parts) > 2 else 0
                        except Exception:
                            rotation = 0

                        if abs(rotation) in (90, 270):
                            w = height
                            h = width
                        else:
                            w = width
                            h = height

                        win._set_window_size(w, h)
                except Exception as e:
                    logger.error(f"Metadata probe failed: {e}", exc_info=True)
            win.present()
        else:
            win.present()
            if is_same_playlist(win.mpv.playlist):
                win.mpv.write_watch_later_config()
            win.mpv.stop()

        if hasattr(win, "_ensure_video_output_ready"):
            win._ensure_video_output_ready()
        for gfile in files:
            path = gfile.get_path() or gfile.get_uri()
            if path:
                if hasattr(win, "_clear_stream_failover"):
                    win._clear_stream_failover()
                win.mpv.loadfile(path, "append-play")

        for window in self.get_windows():
            w = cast(PopcornBoxWindow, window)
            # Pause previous opened windows
            w.mpv.pause = w != win

        win._hide_ui_timeout()

    def find_first_file(self, gfile, visited=None):
        """Local-only recursive search."""
        if gfile.get_uri_scheme() != "file":
            return None

        if visited is None:
            visited = set()

        path = gfile.get_path()
        if not path or path in visited:
            return None
        visited.add(path)

        try:
            info = gfile.query_info(
                "standard::type", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None
            )
            f_type = info.get_file_type()

            if f_type == Gio.FileType.REGULAR:
                if not _is_sidecar_file(path):
                    return path

            if f_type == Gio.FileType.DIRECTORY:
                enumerator = gfile.enumerate_children(
                    "standard::name,standard::type",
                    Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
                    None,
                )

                subdirectories = []
                first_file = None
                try:
                    for child in enumerator:
                        child_type = child.get_file_type()
                        name = child.get_name()

                        if name.startswith("."):
                            continue

                        if child_type == Gio.FileType.REGULAR:
                            if _is_sidecar_file(name):
                                continue
                            first_file = gfile.get_child(name).get_path()
                            break
                        elif child_type == Gio.FileType.DIRECTORY:
                            subdirectories.append(gfile.get_child(name))
                finally:
                    try:
                        enumerator.close(None)
                    except Exception:
                        pass

                if first_file:
                    return first_file

                for folder in subdirectories:
                    found = self.find_first_file(folder, visited)
                    if found:
                        return found
        except Exception:
            pass
        return None

    # From showtime
    def do_handle_local_options(self, options: GLib.VariantDict):
        """Handle local command line arguments."""
        self.register()  # This is so props.is_remote works

        if self.props.is_remote:
            if options.contains("new-window"):
                return -1

            print("PopcornBox is running, to open a new window, run with --new-window.")
            return 0

        return -1

    def on_preferences_action(self, *args):
        """Callback for the app.preferences action."""
        win = self.props.active_window
        if hasattr(win, "_open_preferences"):
            # A page of the main window, sections listed on the left.
            win._open_preferences()
            return
        preferences = Preferences(win)
        preferences.present(win)

    def _on_about_action(self, *args):
        """Callback for the app.about action."""
        APP_VERSION = getattr(sys.modules["__main__"], "VERSION", "5.1.1")
        about = Adw.AboutDialog(
            application_name="PopcornBox",
            application_icon="io.github.fastrizwaan.PopcornBox",
            developer_name="Mohammed Asif Ali Rizvan",
            version=APP_VERSION,
            issue_url="https://github.com/fastrizwaan/PopcornBox/issues",
            website="https://github.com/fastrizwaan/PopcornBox",
            # The TMDB notice its API terms ask for, then the disclaimer (as in
            # the README); each paragraph is translated on its own.
            comments="\n\n".join((
                _("This product uses the TMDB API but is not endorsed or certified by TMDB. "
                  "Streaming availability data is provided by JustWatch through TMDB."),
                _("PopcornBox is a media player and catalog browser. It does not host, provide, "
                  "index or link to any video content, and it comes with no stream sources."),
                _("Addons and plugins are made by third parties and are not affiliated with or "
                  "endorsed by PopcornBox, including any that use its name. You are responsible "
                  "for what you install and watch: only use sources you have the right to access, "
                  "and follow the copyright laws of your country."),
            )),
            license_type=Gtk.License.GPL_3_0,
        )
        _add_tmdb_logo(about)
        about.present(self.props.active_window)

    def _create_action(self, name, callback, shortcuts=None):
        """Add an application action."""
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", callback)
        self.add_action(action)
        if shortcuts:
            self.set_accels_for_action(f"app.{name}", shortcuts)

    def _live_window(self):
        """The active window, unless it is closing: a closed window hides
        first and cleans up for a few seconds, so it must not be reused."""
        win = self.props.active_window
        if win is not None and getattr(win, "_close_scheduled", False):
            win = next((w for w in self.get_windows()
                        if not getattr(w, "_close_scheduled", False)), None)
        return win

    def _quit_via_windows(self):
        """Close the windows instead of stopping the main loop at once: a
        window hides first and then cleans up, and the app ends with its last
        window."""
        windows = list(self.get_windows())
        if not windows:
            self.quit()
            return
        for win in windows:
            win.close()

    def _on_shutdown(self, *args):
        for win in self.get_windows():
            # Cleanly shut down background thread pools if initialized
            for pool_name in ("_search_pool", "_unique_active_pool", "_discover_active_pool"):
                pool = getattr(win, pool_name, None)
                if pool:
                    try:
                        pool.shutdown(wait=False, cancel_futures=True)
                    except TypeError:
                        pool.shutdown(wait=False)
                    except Exception:
                        pass
                    try:
                        setattr(win, pool_name, None)
                    except Exception:
                        pass
            try:
                win._close_sync = True
                win.close()
            except Exception:
                pass
        try:
            from . import player
            player.cleanup_torrents_and_cache_on_exit()
        except Exception:
            pass


CineApplication = PopcornBoxApplication


def main(version):
    """The application's entry point."""
    app = PopcornBoxApplication()
    return app.run(sys.argv)
