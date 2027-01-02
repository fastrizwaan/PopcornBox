import os
import re
import shutil
import subprocess
import threading
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Pango', '1.0')
from gettext import gettext as _

from gi.repository import Gtk, GLib, Pango, Gdk
from . import player
from . import database
from . import download_hold
from . import http_downloader
from . import live_recorder
from .utils import idle_add_once

# Artwork size on a download card (16:9).
THUMB_SIZE = (128, 72)

# State badge: (css class, label) per state; style.css colours them.
STATES = {
    "downloading": ("dl-state-active", _("Downloading")),
    "recording": ("dl-state-active", _("Recording")),
    "seeding": ("dl-state-done", _("Seeding")),
    "completed": ("dl-state-done", _("Completed")),
    "paused": ("dl-state-paused", _("Paused")),
    "checking": ("dl-state-active", _("Checking")),
    "connecting": ("dl-state-active", _("Connecting")),
    "failed": ("dl-state-failed", _("Failed")),
    "idle": ("dl-state-paused", _("Not Downloaded")),
}


def _artwork_url(download):
    """Backdrop (or poster) of the title a download belongs to, from the
    metadata cache; ``""`` when it is not cached."""
    download = download.get("clip") or download
    item_id = download.get("item_id")
    if not item_id:
        return ""
    # Played as an episode, a title's id ends in ":season:episode"; what is
    # cached under that id has no picture.
    for key_id in dict.fromkeys((item_id, re.sub(r":\d+:\d+$", "", item_id))):
        try:
            meta = database.get_cached_metadata(key_id, download.get("media_type")) or {}
        except Exception:
            return ""
        for key in ("background", "backdrop", "banner", "poster"):
            url = meta.get(key)
            if isinstance(url, str) and url.strip():
                url = url.strip()
                return "https:" + url if url.startswith("//") else url
    return ""


class DownloadItemRow(Gtk.Box):
    def __init__(self, download, on_removed=None):
        """``on_removed`` is called once a deleted download's row is gone."""
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.set_margin_start(8)
        self.set_margin_end(8)
        self.set_margin_top(5)
        self.set_margin_bottom(5)
        self.add_css_class('dl-row')
        self.add_css_class('dl-card')
        
        self.download = download
        self._on_removed = on_removed
        self.info_hash = download.get("info_hash") or ""
        self.magnet = download.get("magnet") or ""
        self.file_index = download.get("file_index")
        self.is_http = bool(download.get("is_http"))
        
        self.display_title = download.get("name") or _("Unknown")
        self.actual_filename = download.get("name") or ""
        self._state = None
        self._track_kind = (download.get("clip") or {}).get("kind")  # "audio", "subtitle"
        self._clip_pictured = bool(self._track_kind)
        self.record_time = None  # how long to record a live stream

        self.append(self._build_thumb(download))

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        vbox.set_hexpand(True)
        vbox.set_valign(Gtk.Align.CENTER)

        badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.state_badge = Gtk.Label()
        self.state_badge.add_css_class('dl-badge')
        badges.append(self.state_badge)
        kind = Gtk.Label(label={"audio": _("Audio"), "subtitle": _("Subtitle")}.get(self._track_kind, _("Clip")) if download.get("clip")
                         else _("Live") if download.get("record_seconds")
                         else _("Direct") if self.is_http else _("Torrent"))
        kind.add_css_class('dl-badge')
        kind.add_css_class('dl-kind')
        badges.append(kind)
        vbox.append(badges)

        self.title_label = Gtk.Label(label=self.display_title)
        self.title_label.set_halign(Gtk.Align.START)
        self.title_label.add_css_class('dl-title')
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_tooltip_text(self.display_title)
        vbox.append(self.title_label)

        # Episode and file name.
        self.subtitle_label = Gtk.Label()
        self.subtitle_label.set_halign(Gtk.Align.START)
        self.subtitle_label.add_css_class('dl-subtitle')
        self.subtitle_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.subtitle_label.set_visible(False)
        vbox.append(self.subtitle_label)
        
        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.add_css_class('dl-progress')
        vbox.append(self.progress_bar)
        
        self.status_label = Gtk.Label(label=_("Checking..."))
        self.status_label.set_halign(Gtk.Align.START)
        self.status_label.add_css_class('dl-status')
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        vbox.append(self.status_label)
        
        self.append(vbox)
        
        action_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        action_box.set_valign(Gtk.Align.CENTER)
        
        self.popover = Gtk.Popover()
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        pop_box.set_margin_top(8)
        pop_box.set_margin_bottom(8)
        pop_box.set_margin_start(8)
        pop_box.set_margin_end(8)
        
        self.play_btn = Gtk.Button(label=_("Resume Download"), icon_name="go-down-symbolic")
        self.play_btn.set_tooltip_text(_("Resume Download"))
        self.play_btn.set_has_frame(False)
        self.play_btn.set_halign(Gtk.Align.START)
        self.play_btn.connect("clicked", self.on_play_clicked)
        pop_box.append(self.play_btn)

        self.stop_btn = Gtk.Button(label=_("Pause Download"), icon_name="media-playback-pause-symbolic")
        self.stop_btn.set_tooltip_text(_("Pause Download"))
        self.stop_btn.set_has_frame(False)
        self.stop_btn.set_halign(Gtk.Align.START)
        self.stop_btn.connect("clicked", self.on_stop_clicked)
        pop_box.append(self.stop_btn)
        
        self.watch_btn = Gtk.Button(label=_("Play Video File"), icon_name="media-playback-start-symbolic")
        self.watch_btn.set_tooltip_text(_("Play Video File"))
        self.watch_btn.set_has_frame(False)
        self.watch_btn.set_halign(Gtk.Align.START)
        self.watch_btn.connect("clicked", self.on_watch_clicked)
        pop_box.append(self.watch_btn)
        
        folder_btn = Gtk.Button(label=_("Open Folder"), icon_name="folder-symbolic")
        folder_btn.set_tooltip_text(_("Open Folder"))
        folder_btn.set_has_frame(False)
        folder_btn.set_halign(Gtk.Align.START)
        folder_btn.connect("clicked", self.on_folder_clicked)
        pop_box.append(folder_btn)
        
        copy_label = _("Copy Stream URL") if self.is_http else _("Copy Magnet Link")
        copy_btn = Gtk.Button(label=copy_label, icon_name="edit-copy-symbolic")
        copy_btn.set_tooltip_text(copy_label)
        copy_btn.set_has_frame(False)
        copy_btn.set_halign(Gtk.Align.START)
        copy_btn.connect("clicked", self.on_copy_clicked)
        pop_box.append(copy_btn)
        
        source_btn = Gtk.Button(label=_("Go to Source"), icon_name="go-home-symbolic")
        source_btn.set_tooltip_text(_("Go to Source"))
        source_btn.set_has_frame(False)
        source_btn.set_halign(Gtk.Align.START)
        origin = download.get("clip") or download
        item_id = origin.get("item_id")
        media_type = origin.get("media_type")
        if not item_id or not media_type:
            source_btn.set_sensitive(False)
            source_btn.set_tooltip_text(_("Source information missing for this download."))
        else:
            source_btn.connect("clicked", lambda btn: self.on_source_clicked(item_id, media_type))
        pop_box.append(source_btn)
        
        del_btn = Gtk.Button(label=_("Delete"), icon_name="user-trash-symbolic")
        del_btn.set_tooltip_text(_("Delete"))
        del_btn.set_has_frame(False)
        del_btn.set_halign(Gtk.Align.START)
        del_btn.add_css_class('destructive-action')
        del_btn.connect("clicked", self.on_delete_clicked)
        pop_box.append(del_btn)
        
        self.popover.set_child(pop_box)
        
        # The common actions, one click away (the menu keeps them too).
        def inline(icon, tooltip, handler, *classes):
            btn = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
            btn.add_css_class('circular')
            btn.add_css_class('dl-action')
            for c in classes:
                btn.add_css_class(c)
            btn.connect("clicked", handler)
            action_box.append(btn)
            return btn

        self.inline_watch_btn = inline("media-playback-start-symbolic", _("Play"),
                                       self.on_watch_clicked, 'dl-action-play')
        self.inline_resume_btn = inline("folder-download-symbolic", _("Resume Download"), self.on_play_clicked)
        self.inline_pause_btn = inline("media-playback-pause-symbolic", _("Pause Download"),
                                       self.on_stop_clicked)

        if self.download.get("clip"):
            for btn in (self.stop_btn, self.inline_pause_btn):
                btn.set_icon_name("media-playback-stop-symbolic")
                btn.set_tooltip_text(_("Stop"))
            for btn in (self.play_btn, self.inline_resume_btn):
                btn.set_icon_name("view-refresh-symbolic" if self._track_kind else "edit-cut-symbolic")
                btn.set_tooltip_text(_("Save Again") if self._track_kind else _("Cut Again"))
        if self.download.get("record_seconds"):
            # The pause button keeps what is recorded as a finished file.
            for btn in (self.stop_btn, self.inline_pause_btn):
                btn.set_icon_name("media-playback-stop-symbolic")
                btn.set_tooltip_text(_("Stop Recording"))
            for btn in (self.play_btn, self.inline_resume_btn):
                btn.set_tooltip_text(_("Go On Recording"))
            self.record_time = self._build_record_time(int(self.download["record_seconds"]))
            action_box.prepend(self.record_time)

        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("view-more-symbolic")
        menu_btn.set_popover(self.popover)
        menu_btn.set_tooltip_text(_("Options"))
        menu_btn.set_valign(Gtk.Align.CENTER)
        menu_btn.add_css_class('flat')
        menu_btn.add_css_class('circular')
        action_box.append(menu_btn)
        
        self.append(action_box)
        
        self.is_active = True
        self._was_parented = False
        self.poll_id = GLib.timeout_add(1000, self.update_status)
        self.update_status()
        
        # In GTK4, widgets emit 'destroy' when disposed
        self.connect("destroy", self.on_destroy)
        
    def on_destroy(self, widget=None):
        self.is_active = False
        poll_id = getattr(self, 'poll_id', None)
        if poll_id is not None:
            self.poll_id = None
            try:
                GLib.source_remove(poll_id)
            except Exception:
                pass
            
    def _build_thumb(self, download):
        frame = Gtk.Overlay()
        frame.add_css_class('dl-thumb')
        frame.set_size_request(*THUMB_SIZE)
        frame.set_valign(Gtk.Align.CENTER)
        frame.set_overflow(Gtk.Overflow.HIDDEN)
        icon = Gtk.Image.new_from_icon_name(
            "video-x-generic-symbolic")
        icon.set_pixel_size(28)
        icon.add_css_class('dl-thumb-icon')
        frame.set_child(icon)
        url = _artwork_url(download)
        if url:
            picture = Gtk.Picture()
            picture.set_content_fit(Gtk.ContentFit.COVER)
            picture.set_can_shrink(True)
            frame.add_overlay(picture)
            try:
                from .movie_widget import load_image_into_picture
                load_image_into_picture(url, picture, width=THUMB_SIZE[0], height=THUMB_SIZE[1])
            except Exception:
                pass
        self._thumb = frame
        return frame

    def _show_clip_picture(self, path):
        """In place of the film's picture: clips of one film look alike then."""
        self._clip_pictured = True

        def show(picture_path):
            try:
                texture = Gdk.Texture.new_from_filename(picture_path)
            except GLib.Error:
                return
            self._thumb.add_overlay(Gtk.Picture(paintable=texture, content_fit=Gtk.ContentFit.COVER,
                                                can_shrink=True))

        def work():
            from . import clips
            made = clips.thumbnail(self.info_hash, path)
            if made:
                idle_add_once(show, made)
        threading.Thread(target=work, daemon=True, name="ClipPicture").start()

    def _build_record_time(self, seconds):
        choices = sorted({*live_recorder.CHOICES, seconds})
        dropdown = Gtk.DropDown.new_from_strings([live_recorder.duration_label(c) for c in choices])
        dropdown.set_selected(choices.index(seconds))
        dropdown.set_valign(Gtk.Align.CENTER)
        dropdown.set_tooltip_text(_("How long to record"))

        def on_selected(dd, _pspec):
            http_downloader.set_record_seconds(self.info_hash, choices[dd.get_selected()])
            self.download["record_seconds"] = choices[dd.get_selected()]
            self.update_status()

        dropdown.connect("notify::selected", on_selected)
        return dropdown

    def _show_recording(self, stats):
        """The status line and state of a recording that is not finished."""
        status = stats.get("status")
        size = _("{done:.1f} MB").format(done=(stats.get("downloaded") or 0) / (1024 * 1024))
        recorded = stats.get("recordedSeconds") or 0
        if status == "paused":
            self._set_state("paused")
            self.status_label.set_text(_("Recording interrupted ({done})").format(done=size))
        else:
            self._set_state("recording" if recorded else "connecting")
            self.status_label.set_text(_("{time} of {total} recorded ({done})").format(
                time=live_recorder.clock(recorded), total=live_recorder.clock(self.download["record_seconds"]),
                done=size))
        self.play_btn.set_visible(status == "paused")
        self.stop_btn.set_visible(status == "downloading" and recorded > 0)
        self.watch_btn.set_visible((stats.get("downloaded") or 0) > 0)

    def _set_state(self, state):
        if state == self._state:
            return
        old = STATES.get(self._state)
        if old:
            self.state_badge.remove_css_class(old[0])
        css, label = STATES.get(state, STATES["idle"])
        self.state_badge.add_css_class(css)
        self.state_badge.set_label(label)
        self._state = state
        for name in ("dl-active", "dl-finished"):
            self.remove_css_class(name)
        if css == "dl-state-active":
            self.add_css_class("dl-active")
        elif css == "dl-state-done":
            self.add_css_class("dl-finished")

    def _set_subtitle(self, suffix):
        parts = [p.strip() for p in suffix.split("|") if p.strip()]
        text = " \u00b7 ".join(parts)
        self.subtitle_label.set_text(text)
        self.subtitle_label.set_visible(bool(text))

    def _sync_inline_buttons(self):
        self.inline_watch_btn.set_visible(self.watch_btn.get_visible())
        self.inline_resume_btn.set_visible(self.play_btn.get_visible())
        self.inline_pause_btn.set_visible(self.stop_btn.get_visible())

    def update_status(self):
        keep = self._update_status()
        if keep is not False:
            self._sync_inline_buttons()
        return keep

    def _update_status(self):
        if not self.is_active:
            return False
        parent = self.get_parent()
        if parent is not None:
            self._was_parented = True
        elif self._was_parented:
            return False
            
        suffix = ""
        season = self.download.get("season")
        episode = self.download.get("episode")
        if season is not None and episode is not None:
            suffix += f" | S{int(season):02d}E{int(episode):02d}"
        done = self.download.get("episodes_done") or []
        if len(done) > 1:
            suffix += " | " + _("{n} episodes downloaded").format(n=len(done))

        if self.is_http:
            stats = http_downloader.get_http_download_stats(self.info_hash)

            file_path = (stats.get("filePath") if stats else None) or self.download.get("file_path")
            if file_path:
                clean_fp = file_path[:-5] if file_path.endswith(".part") else file_path
                display_filename = os.path.basename(clean_fp)
                if display_filename and display_filename != self.display_title:
                    suffix += f" | {display_filename}"

            self._set_subtitle(suffix)
            if not stats:
                self._set_state("idle")
                self.status_label.set_text(_("Not Downloaded"))
                self.progress_bar.set_fraction(0.0)
                self.play_btn.set_visible(True)
                self.stop_btn.set_visible(False)
                self.watch_btn.set_visible(False)
                return True

            status_desc = stats.get("status", "")
            dl = stats.get("downloaded", 0) or 0
            tot = stats.get("totalLength", 0) or 0
            prog = max(0.0, min(1.0, stats.get("progress", 0.0) or 0.0))

            if status_desc == "downloading" and tot <= 0 and prog <= 0.0:
                self.progress_bar.pulse()
            else:
                self.progress_bar.set_fraction(prog)

            recording = bool(self.record_time and self.download.get("record_seconds"))
            if self.record_time:
                self.record_time.set_visible(status_desc in ("downloading", "paused") and stats.get("recordSeconds") != 0)
            if self.download.get("clip") and status_desc in ("downloading", "paused"):
                # Nothing to watch before it is whole.
                busy = status_desc == "downloading"
                self._set_state("downloading" if busy else "paused")
                self.status_label.set_text((_("Saving: {percent}%") if self._track_kind else
                                            _("Saving the clip: {percent}%")).format(percent=int(prog * 100))
                                           if busy else _("Not saved"))
                self.play_btn.set_visible(not busy)
                self.stop_btn.set_visible(busy)
                self.watch_btn.set_visible(False)
            elif recording and status_desc in ("downloading", "paused") and stats.get("recordSeconds") != 0:
                self._show_recording(stats)
            elif status_desc == "finished":
                self._set_state("completed")
                if self.download.get("clip") and not self._clip_pictured:
                    self._show_clip_picture(stats.get("filePath"))
                mb = dl / (1024 * 1024)
                self.status_label.set_text(_("Completed ({done:.1f} MB)").format(done=mb))
                self.play_btn.set_visible(False)
                self.stop_btn.set_visible(False)
                self.watch_btn.set_visible(self._track_kind != "subtitle")
            elif status_desc == "downloading":
                self._set_state("downloading")
                speed_bytes = stats.get("downloadSpeed", 0) or 0
                speed_kib = speed_bytes / 1024
                if speed_kib >= 1024:
                    speed_str = f"{speed_kib / 1024:.1f} MB/s"
                else:
                    speed_str = f"{speed_kib:.1f} KiB/s"
                
                if tot > 0:
                    status_text = f"{prog * 100:.1f}% - D: {speed_str} ({dl / (1024*1024):.1f} MB / {tot / (1024*1024):.1f} MB)"
                elif prog > 0.0:
                    status_text = f"{prog * 100:.1f}% - D: {speed_str} ({dl / (1024*1024):.1f} MB)"
                else:
                    status_text = _("Downloading... - D: {speed} ({done:.1f} MB)").format(speed=speed_str, done=dl / (1024 * 1024))
                self.status_label.set_text(status_text )
                self.play_btn.set_visible(False)
                self.stop_btn.set_visible(True)
                self.watch_btn.set_visible(True)
            elif status_desc == "paused":
                self._set_state("paused")
                mb = dl / (1024 * 1024)
                if download_hold.is_held(self.info_hash):
                    self.status_label.set_text(f"{prog * 100:.1f}% - " + _("Waiting for the stream to end"))
                elif tot > 0:
                    self.status_label.set_text(_("Paused ({done:.1f} MB / {total:.1f} MB)").format(done=mb, total=tot / (1024 * 1024)))
                else:
                    self.status_label.set_text(_("Paused ({done:.1f} MB)").format(done=mb))
                self.play_btn.set_visible(True)
                self.stop_btn.set_visible(False)
                self.watch_btn.set_visible(dl > 0)
            elif status_desc == "failed":
                self._set_state("failed")
                err = stats.get("error") or _("Download failed")
                self.status_label.set_text(_("Failed: {error}").format(error=err))
                self.play_btn.set_visible(True)
                self.stop_btn.set_visible(False)
                self.watch_btn.set_visible(False)
            else:
                self._set_state("idle")
                self.status_label.set_text(_("Not Downloaded"))
                self.play_btn.set_visible(True)
                self.stop_btn.set_visible(False)
                self.watch_btn.set_visible(False)
            return True
            
        stats = player.get_engine_stats(self.info_hash)
        if stats and stats.get("name") and stats.get("name") != "Unknown":
            engine_name = stats.get("name")
            if engine_name != self.display_title and not engine_name.startswith("http"):
                self.display_title = engine_name
                self.title_label.set_text(self.display_title)
                
        display_filename = self.actual_filename
        if stats and stats.get("filePath"):
            display_filename = os.path.basename(stats.get("filePath"))
            
        if display_filename and display_filename != "Unknown" and display_filename != self.display_title:
            suffix += f" | {display_filename}"
        self._set_subtitle(suffix)
            
        if stats:
            dl = stats.get("downloaded", 0)
            tot = stats.get("totalLength", 0)
            prog = stats.get("progress", 0)
            self.progress_bar.set_fraction(prog)
            speed_dl = stats.get("downloadSpeed", 0) / 1024
            speed_ul = stats.get("uploadSpeed", 0) / 1024
            
            status_text = f"{prog*100:.1f}%"
            state = "seeding" if prog >= 1.0 else "downloading"
            if speed_dl > 0 or speed_ul > 0:
                status_text += _(" - D: {down:.1f} KiB/s | U: {up:.1f} KiB/s").format(down=speed_dl, up=speed_ul)
            elif prog < 1.0 and "checking" in str(stats.get("status", "")).lower():
                status_text += _(" - Checking downloaded data...")
                state = "checking"
            elif prog < 1.0:
                status_text += _(" - Connecting...")
                state = "connecting"
            self._set_state(state)
                
            if tot > 0:
                status_text += f" ({dl/(1024*1024):.1f} MB / {tot/(1024*1024):.1f} MB)"
                
            status_desc = stats.get("status", "")
            if ("seeding" in status_desc.lower() or "finished" in status_desc.lower()) and prog >= 1.0:
                status_text = _("Seeding - {status}").format(status=status_text)
                
            ratio = stats.get("ratio", 0)
            peers = stats.get("activePeers", 0)
            seeds = stats.get("seeds", 0)
            
            if ratio > 0:
                status_text += _(" | Ratio: {ratio:.2f}").format(ratio=ratio)
            if peers > 0 or seeds > 0:
                status_text += _(" | Peers: {peers} / Seeds: {seeds}").format(peers=peers, seeds=seeds)
                
            self.status_label.set_text(status_text )
            
            self.play_btn.set_visible(False)
            self.stop_btn.set_visible(True)
        else:
            self.play_btn.set_visible(True)
            self.stop_btn.set_visible(False)
            
            path = player.torrent_download_dir(self.info_hash)
            if path and os.path.exists(path):
                self._set_state("paused")
                self.status_label.set_text(_("Paused"))
            else:
                self._set_state("idle")
                self.status_label.set_text(_("Not Downloaded"))
                self.progress_bar.set_fraction(0.0)
                
        return True
        
    def on_play_clicked(self, btn):
        if hasattr(self, 'popover'): self.popover.popdown()
        if self.is_http:
            http_downloader.resume_http_download(self.download, window=self.get_root())
        else:
            player.download_magnet_background(
                self.magnet,
                file_index=self.file_index,
                item_id=self.download.get("item_id"),
                media_type=self.download.get("media_type"),
                season=self.download.get("season"),
                episode=self.download.get("episode"),
            )
        self.update_status()
        
    def on_watch_clicked(self, btn):
        if hasattr(self, 'popover'): self.popover.popdown()
        
        window = self.get_root()
        if not hasattr(window, '_play_stream'):
            return

        if self.is_http:
            file_path = self.download.get("file_path")
            target_file = http_downloader.playable_url(self.info_hash, file_path)
            if target_file and (self.download.get("record_seconds") or self.download.get("clip")):
                # A file of its own, not the channel or film it came from.
                idle_add_once(window._play_stream, target_file, self.display_title, media_type="movie", is_download=True)
            elif target_file:
                idle_add_once(
                    window._play_stream,
                    target_file,
                    self.display_title,
                    item_id=self.download.get("item_id"),
                    media_type=self.download.get("media_type", "movie"),
                    season=self.download.get("season"),
                    episode=self.download.get("episode"),
                    is_download=True
                )
            return
            
        title = self.download.get("name", _("Downloaded Media"))
        if hasattr(window, 'show_player_loading'):
            window.show_player_loading(_("Starting stream..."), title)
            
        def progress_callback(stats):
            url = stats.get("url") if isinstance(stats, dict) else None
            if url and hasattr(window, '_play_stream'):
                # GLib.idle_add() does not accept arbitrary keyword arguments
                # (TypeError), and would re-run the callback if it returned a
                # truthy value; idle_add_once handles both.
                idle_add_once(
                    window._play_stream,
                    url,
                    title,
                    sub_file=stats.get("sub_file"),
                    item_id=self.download.get("item_id"),
                    media_type=self.download.get("media_type", "movie"),
                    season=self.download.get("season"),
                    episode=self.download.get("episode"),
                    is_download=True
                )
            elif isinstance(stats, dict) and hasattr(window, 'format_stream_stats'):
                text = window.format_stream_stats(stats)
                if hasattr(window, 'update_player_loading'):
                    GLib.idle_add(window.update_player_loading, text)
                
        player.play_magnet(
            self.magnet, 
            progress_callback=progress_callback,
            file_index=self.file_index, 
            item_id=self.download.get("item_id"), 
            media_type=self.download.get("media_type", "movie"),
            season=self.download.get("season"),
            episode=self.download.get("episode"),
            is_download=True
        )
        
    def on_stop_clicked(self, btn):
        if hasattr(self, 'popover'): self.popover.popdown()
        if self.is_http:
            if not http_downloader.finish_recording(self.info_hash):
                http_downloader.stop_http_download(self.info_hash)
        else:
            player.stop_engine_explicit(self.info_hash)
        self.update_status()
        
    def on_folder_clicked(self, btn):
        if hasattr(self, 'popover'): self.popover.popdown()
        if self.is_http:
            file_path = self.download.get("file_path")
            if file_path and os.path.exists(os.path.dirname(file_path)):
                path = os.path.dirname(file_path)
            else:
                path = http_downloader.get_downloads_dir()
        else:
            path = player.torrent_download_dir(self.info_hash)
            # Never create the torrent directory here: an empty folder would make
            # update_status() report "Paused" for a download that never started.
            if not path or not os.path.isdir(path):
                path = player.DOWNLOAD_BASE
        try:
            os.makedirs(path, exist_ok=True)
            subprocess.Popen(
                ["xdg-open", path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as e:
            print(f"Could not open download folder {path}: {e}")
            
    def on_copy_clicked(self, btn):
        if hasattr(self, 'popover'): self.popover.popdown()
        target_text = self.download.get("url") if self.is_http else self.magnet
        if target_text:
            clipboard = Gdk.Display.get_default().get_clipboard()
            clipboard.set(target_text)
        
    def on_delete_clicked(self, btn):
        if hasattr(self, 'popover'): self.popover.popdown()
        if self.is_http:
            http_downloader.delete_http_download(self.info_hash, self.download.get("file_path"))
            self._remove_row()
            return

        stop_thread = player.stop_engine_explicit(self.info_hash)
        database.remove_download(self.info_hash)

        # libtorrent releases its file handles asynchronously when stop() runs.
        # Deleting the directory immediately can fail on the still-open files
        # and leave orphaned data behind, so wait for the stop to finish first.
        def _delete_files():
            if stop_thread is not None:
                stop_thread.join(timeout=15)
            # A launch that was still constructing its engine is not in
            # _engines yet; wait for it to observe the cancel and stop before
            # removing the directory it would otherwise recreate.
            player.wait_for_pending_launch(self.info_hash, timeout=15)
            # None for a record without a usable hash: never DOWNLOAD_BASE itself.
            path = player.torrent_download_dir(self.info_hash)
            if not path:
                return
            try:
                shutil.rmtree(path, ignore_errors=True)
            except Exception as e:
                print(f"Error deleting download {self.info_hash}: {e}")
        threading.Thread(target=_delete_files, daemon=True).start()

        self._remove_row()

    def _remove_row(self):
        # Stop polling before removal
        self.on_destroy()

        # Remove from ListBox
        parent = self.get_parent()
        if parent:
            if isinstance(parent, Gtk.ListBoxRow):
                # When appended to ListBox, it wraps in a ListBoxRow
                grandparent = parent.get_parent()
                if grandparent:
                    grandparent.remove(parent)
            else:
                parent.remove(self)
        if self._on_removed:
            self._on_removed()

    def on_source_clicked(self, item_id, media_type):
        if hasattr(self, 'popover'): self.popover.popdown()
        # Find the main app window
        widget = self.get_root()
        if hasattr(widget, '_on_movie_clicked'):
            stub = {"id": item_id, "type": media_type, "title": _("Loading..."), "medium_cover_image": ""}
            widget._on_movie_clicked(stub)
