pkgdatadir = get_option('prefix') / get_option('datadir') / meson.project_name()
moduledir = pkgdatadir / 'popcornbox'
gnome = import('gnome')

blueprints = custom_target('blueprints',
  input: files(
    'history.blp',
    'playlist.blp',
    'preferences.blp',
    'options.blp',
    'shortcuts-dialog.blp',
    'window.blp',
  ),
  output: '.',
  command: [find_program('blueprint-compiler'), 'batch-compile', '@OUTPUT@', '@CURRENT_SOURCE_DIR@', '@INPUT@'],
)

gnome.compile_resources('popcornbox',
  'popcornbox.gresource.xml',
  gresource_bundle: true,
  install: true,
  install_dir: pkgdatadir,
  dependencies: blueprints,
)

python = import('python')

conf = configuration_data()
conf.set('PYTHON', python.find_installation('python3').full_path())
conf.set('VERSION', meson.project_version())
conf.set('localedir', get_option('prefix') / get_option('localedir'))
conf.set('pkgdatadir', pkgdatadir)

configure_file(
  input: 'popcornbox.in',
  output: 'popcornbox',
  configuration: conf,
  install: true,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x'
)

popcornbox_sources = [
  '__init__.py',
  'api.py',
  'catalog_capabilities.py',
  'content_advisory.py',
  'content_filters.py',
  'media_languages.py',
  'metadata_utils.py',
  'net_utils.py',
  'stream_matching.py',
  'stream_processing.py',
  'stream_types.py',
  'backup.py',
  'company_dialog.py',
  'database.py',
  'doh.py',
  'download_row.py',
  'history.py',
  'hls_proxy.py',
  'seek_proxy.py',
  'skip_segments.py',
  'http_downloader.py',
  'libtorrent_stream.py',
  'local_server.py',
  'main.py',
  'movie_widget.py',
  'mpris.py',
  'options.py',
  'person_dialog.py',
  'person_page.py',
  'player.py',
  'playlist.py',
  'plugins.py',
  'custom_plugins.py',
  'custom_plugins_runner.py',
  'preferences.py',
  'preferences_defaults.py',
  'preferences_page.py',
  'settings_sync.py',
  'app_prefs.py',
  'app_settings.py',
  'appearance.py',
  'hero_header.py',
  'floating_header.py',
  'home_hero.py',
  'hero_details.py',
  'wrong_file_check.py',
  'title_match.py',
  'romanization.py',
  'title_logos.py',
  'window_backdrop.py',
  'stall_watch.py',
  'preferences_appearance.py',
  'save_session.py',
  'shortcuts.py',
  'stremio_sync.py',
  'subtitle_fit.py',
  'subtitle_search_dialog.py',
  'sync_debug.py',
  'tmdb_helper.py',
  'track_selection.py',
  'utils.py',
  'window.py',
  'details_page.py',
  'details_streams.py',
  'share_links.py',
  'window_addons.py',
  'window_catalogs.py',
  'window_common.py',
  'window_content.py',
  'window_discover.py',
  'window_discover_filters.py',
  'window_menus.py',
  'window_navigation.py',
  'window_next_episode.py',
  'window_playback.py',
  'window_player_input.py',
  'window_player_ui.py',
  'window_plugins.py',
  'window_search.py',
  'window_subtitles.py',
  'window_tracks.py',
  'window_unique.py',
  'nuvio_runner.bundle.js',
]

install_data(popcornbox_sources, install_dir: moduledir)
