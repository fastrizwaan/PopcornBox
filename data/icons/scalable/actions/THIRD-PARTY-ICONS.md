# Third-party symbolic icons

These icons are bundled in the GResource as fallbacks, so buttons never render
empty when the user's icon theme lacks them. When the active theme provides an
icon of the same name, GTK uses the theme's copy instead.

- From the GNOME Adwaita icon theme (CC-BY-SA 3.0 or LGPL-3.0):
  application-x-addon, avatar-default, document-open, document-open-recent,
  document-save, drive-harddisk, edit-clear, edit-clear-all, edit-copy,
  edit-delete, edit-find, emblem-system, folder, folder-download, folder-open,
  folder-publicshare, go-down, go-home, go-next, go-previous, go-up, list-add,
  media-playback-pause, media-playback-start, open-menu, pan-end,
  system-lock-screen, system-run, system-search, text-x-generic, user-trash,
  view-list, view-more, view-refresh, window-close (all `-symbolic`).
- From GNOME Online Accounts (LGPL-2.0-or-later): goa-account-google-symbolic.
- info-outline-symbolic: drawn for PopcornBox.

Names with no icon of their own are aliased in `src/popcornbox.gresource.xml`:
text-x-script → text-x-generic, software-properties → application-x-addon,
view-filter → filter.
