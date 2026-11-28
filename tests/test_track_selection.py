import sys
import unittest
from unittest.mock import MagicMock

sys.modules.setdefault("mpv", MagicMock())

from src import track_selection as ts


def hls_tracks(selected=False):
    """mpv's track-list for a master playlist whose two variants each mux
    their own copy of one untagged soundtrack, the top-bitrate variant listed
    second (captured from libmpv 0.42 at on_preloaded / after selection)."""
    return [
        {"type": "video", "id": 1, "program-id": 0, "hls-bitrate": 924584, "selected": False},
        {"type": "audio", "id": 1, "program-id": 0, "hls-bitrate": 924584, "selected": False,
         "codec": "aac", "demux-channel-count": 2, "demux-samplerate": 48000},
        {"type": "video", "id": 2, "program-id": 1, "hls-bitrate": 4158184, "selected": selected},
        {"type": "audio", "id": 2, "program-id": 1, "hls-bitrate": 4158184, "selected": selected,
         "codec": "aac", "demux-channel-count": 2, "demux-samplerate": 48000},
    ]


class TestPlayingProgram(unittest.TestCase):
    def test_before_selection_uses_highest_bitrate_variant(self):
        self.assertEqual(ts.hls_playing_program(hls_tracks()), 1)

    def test_selected_video_wins(self):
        tracks = hls_tracks()
        tracks[0]["selected"] = True
        self.assertEqual(ts.hls_playing_program(tracks), 0)

    def test_plain_file_has_no_program(self):
        self.assertIsNone(ts.hls_playing_program([{"type": "video", "id": 1}, {"type": "audio", "id": 1}]))


class TestChooseAudio(unittest.TestCase):
    def test_picks_copy_in_playing_variant_not_lowest_id(self):
        # Picking id 1 would switch to the other variant's audio: mpv
        # downloads a second variant and the start is silent.
        self.assertEqual(ts.choose_audio_track(hls_tracks(), preferred_langs=["en"]), 2)

    def test_disabled_preference(self):
        self.assertEqual(ts.choose_audio_track(hls_tracks(), pref={"disabled": True}), 0)

    def test_no_audio_leaves_mpv_choice(self):
        self.assertIsNone(ts.choose_audio_track([{"type": "video", "id": 1}]))

    def test_saved_language_beats_preferred_language(self):
        tracks = [
            {"type": "audio", "id": 1, "lang": "eng", "title": "English"},
            {"type": "audio", "id": 2, "lang": "hin", "title": "Hindi"},
        ]
        pref = {"lang": "hin", "title": "Hindi", "track_id": 7}
        self.assertEqual(ts.choose_audio_track(tracks, pref=pref, preferred_langs=["en"]), 2)

    def test_saved_id_alone_never_selects_other_language(self):
        tracks = [
            {"type": "audio", "id": 1, "lang": "hin"},
            {"type": "audio", "id": 2, "lang": "tam"},
            {"type": "audio", "id": 4, "lang": "eng"},
        ]
        pref = {"lang": "en", "track_id": 2}
        self.assertEqual(ts.choose_audio_track(tracks, pref=pref, preferred_langs=["en", "hi"]), 4)

    def test_fallback_language_used_without_preference(self):
        tracks = [
            {"type": "audio", "id": 1},
            {"type": "audio", "id": 2, "lang": "ita"},
        ]
        self.assertEqual(ts.choose_audio_track(tracks, preferred_langs=["en"], fallback_lang="it"), 2)

    def test_language_renditions_are_not_collapsed(self):
        tracks = hls_tracks()
        tracks.append({"type": "audio", "id": 3, "program-id": 1, "hls-bitrate": 4158184, "lang": "eng",
                       "codec": "aac", "demux-channel-count": 2, "demux-samplerate": 48000})
        self.assertEqual([t["id"] for t in ts.collapse_variant_audio(tracks, 1)], [2, 3])
        self.assertEqual(ts.choose_audio_track(tracks, preferred_langs=["en"]), 3)


class TestCollapseForMenu(unittest.TestCase):
    def test_menu_shows_the_playing_copy(self):
        # Video from program 1 but audio id 1 playing: the listed entry must
        # be id 1 so the radio item is checked.
        tracks = hls_tracks()
        tracks[2]["selected"] = True
        tracks[1]["selected"] = True
        shown = ts.collapse_variant_audio(tracks, ts.hls_playing_program(tracks), current_aid=1)
        self.assertEqual([t["id"] for t in shown], [1])

    def test_menu_shows_playing_variant_copy_by_default(self):
        tracks = hls_tracks(selected=True)
        shown = ts.collapse_variant_audio(tracks, ts.hls_playing_program(tracks), current_aid=2)
        self.assertEqual([t["id"] for t in shown], [2])


class TestChooseSubtitle(unittest.TestCase):
    SUBS = [
        {"type": "sub", "id": 1, "lang": "spa", "title": "Spanish"},
        {"type": "sub", "id": 2, "lang": "eng", "title": "English SDH"},
        {"type": "sub", "id": 3, "lang": "eng", "title": "English"},
    ]

    def test_disabled(self):
        self.assertEqual(ts.choose_subtitle_track(self.SUBS, pref={"disabled": True}), "no")

    def test_best_embedded_prefers_dialogue_over_sdh(self):
        self.assertEqual(ts.choose_subtitle_track(self.SUBS, preferred_langs=["en"]), 3)

    def test_saved_embedded_choice(self):
        pref = {"lang": "spa", "title": "Spanish"}
        self.assertEqual(ts.choose_subtitle_track(self.SUBS, pref=pref, preferred_langs=["en"]), 1)

    def test_left_to_external_path(self):
        self.assertIsNone(ts.choose_subtitle_track(self.SUBS, has_saved_external=True, preferred_langs=["en"]))
        self.assertIsNone(ts.choose_subtitle_track(self.SUBS, embedded_wins=False, preferred_langs=["en"]))

    def test_no_embedded_tracks(self):
        external = [{"type": "sub", "id": 1, "lang": "eng", "external": True}]
        self.assertIsNone(ts.choose_subtitle_track(external, preferred_langs=["en"]))


if __name__ == "__main__":
    unittest.main()
