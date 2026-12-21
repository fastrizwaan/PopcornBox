import ast
import glob
import os
import re
import unittest
from unittest.mock import patch

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from src import database, i18n, tmdb_catalogs, tmdb_languages

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FakeTranslation:
    """Marks what was looked up: "Popular" -> "«Popular»"."""

    def __enter__(self):
        i18n.display.cache_clear()
        self.patches = [patch.object(i18n, "_", lambda s: s if "{" in s else f"«{s}»"),
                        patch.object(i18n, "dgettext", lambda _domain, s: f"«{s}»")]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *_exc):
        for p in self.patches:
            p.stop()
        i18n.display.cache_clear()


def names(*values):
    return patch.object(GLib, "get_language_names", return_value=[*values, "C"])


class TestLocale(unittest.TestCase):
    def test_language_and_region(self):
        for name, language, region in (
                ("de_DE.UTF-8", "de", "DE"), ("pt_BR", "pt", "BR"), ("nb_NO.UTF-8", "no", "NO"),
                ("zh_HK", "cn", "HK"), ("zh_CN.UTF-8", "zh", "CN"), ("ca_ES@valencia", "ca", "ES"),
                ("fil_PH", "tl", "PH"), ("en_IN.UTF-8", "en", "IN"), ("C", "", ""), ("fr", "fr", ""),
                ("xx_XX", "", "XX")):
            with names(name):
                self.assertEqual((i18n.locale_language(), i18n.locale_region()), (language, region), name)


class TestCatalogDefaults(unittest.TestCase):
    def setUp(self):
        database.DB_FILE.unlink(missing_ok=True)
        database.reset_json_cache()
        self.addCleanup(database.reset_json_cache)

    def secondary(self):
        return next(a for a in database.get_addons() if a["id"] == tmdb_languages.SECONDARY_ADDON_ID)

    def test_non_english_locale(self):
        with names("de_AT.UTF-8"):
            tmdb_languages.apply_locale_defaults()
            self.assertEqual(tmdb_languages.primary_language(), "de")
        self.assertTrue(self.secondary()["enabled"])
        self.assertEqual(tmdb_languages.secondary_language(), "")
        self.assertEqual(database.get_setting("tmdb_watch_region"), "AT")

    def test_english_locale_changes_nothing(self):
        for name in ("en_US.UTF-8", "C"):
            with names(name):
                tmdb_languages.apply_locale_defaults()
                self.assertEqual(tmdb_languages.primary_language(), "")
            self.assertFalse(self.secondary()["enabled"])
            self.assertEqual(tmdb_languages.secondary_language(), "hi")
            self.assertIsNone(database.get_setting("tmdb_watch_region"))

    def test_the_users_choices_win(self):
        database.set_setting(tmdb_languages.SETTING_PRIMARY, "all")
        database.set_setting("tmdb_watch_region", "US")
        with names("fr_FR"):
            tmdb_languages.apply_locale_defaults()
            self.assertEqual(tmdb_languages.primary_language(), "")
        self.assertFalse(self.secondary()["enabled"])
        self.assertEqual(database.get_setting("tmdb_watch_region"), "US")

    def test_turned_on_once_and_keeps_a_chosen_language(self):
        database.set_setting(tmdb_languages.SETTING_SECONDARY, "ko")
        database.set_setting(tmdb_languages.SETTING_PRIMARY, "ta")
        self.assertTrue(tmdb_languages.enable_secondary_for_primary())
        self.assertEqual(tmdb_languages.secondary_language(), "ko")
        database.set_addon_enabled(tmdb_languages.SECONDARY_ADDON_ID, False)
        database.set_setting(tmdb_languages.SETTING_PRIMARY, "fr")
        self.assertFalse(tmdb_languages.enable_secondary_for_primary())
        self.assertFalse(self.secondary()["enabled"])

    def test_a_secondary_already_on_keeps_hindi(self):
        database.set_addon_enabled(tmdb_languages.SECONDARY_ADDON_ID, True)
        database.set_setting(tmdb_languages.SETTING_PRIMARY, "ta")
        self.assertFalse(tmdb_languages.enable_secondary_for_primary())
        self.assertEqual(tmdb_languages.secondary_language(), "hi")

    def start(self, name):
        with names(name):
            tmdb_languages.apply_locale_defaults()
        return self.secondary()["enabled"]

    def test_back_to_english_turns_it_off(self):
        for name in ("en_US.UTF-8", "en_GB.UTF-8"):
            self.assertTrue(self.start("es_ES.UTF-8"))
            self.assertFalse(self.start(name))
            self.assertEqual(tmdb_languages.secondary_language(), "hi")
        self.assertTrue(self.start("es_ES.UTF-8"))
        self.assertEqual(tmdb_languages.secondary_language(), "")

    def test_english_keeps_a_secondary_that_adds_something(self):
        database.set_addon_enabled(tmdb_languages.SECONDARY_ADDON_ID, True)
        self.assertTrue(self.start("en_US"))  # Hindi
        database.set_setting(tmdb_languages.SETTING_SECONDARY, "all")
        for primary in ("en", "de"):  # picked by the user, next to one language
            database.set_setting(tmdb_languages.SETTING_PRIMARY, primary)
            self.assertTrue(self.start("en_US"))
        database.set_setting(tmdb_languages.SETTING_PRIMARY, "all")
        self.assertFalse(self.start("en_US"))

    def test_turned_off_by_hand_stays_off(self):
        self.assertTrue(self.start("es_ES"))
        database.set_addon_enabled(tmdb_languages.SECONDARY_ADDON_ID, False)
        self.assertFalse(self.start("en_US"))
        self.assertFalse(self.start("es_ES"))

    def test_secondary_in_all_languages(self):
        database.set_setting(tmdb_languages.SETTING_SECONDARY, "all")
        code = tmdb_catalogs.catalog_language_code
        self.assertEqual(code("hindi-popular"), "")
        self.assertEqual(code("hindi-popular", home_language="de"), "")
        self.assertEqual(code("hindi-popular", language="Korean"), "ko")
        row = tmdb_catalogs.get_hindi_tmdb_catalogs("movie")[0]
        self.assertEqual(row["title"], "All Languages Popular - Movies")
        self.assertEqual(i18n.display(row["title"]), "Popular (All Languages) - Movies")


class TestAudioLanguageDefaults(unittest.TestCase):
    def setUp(self):
        database.DB_FILE.unlink(missing_ok=True)
        database.reset_json_cache()
        self.addCleanup(database.reset_json_cache)

    def test_locale_then_english(self):
        from src import media_languages
        for name, expected in (("ru_RU.UTF-8", "ru, en"), ("pt_BR.UTF-8", "pt, en"),
                               ("en_GB.UTF-8", "en"), ("C", "en")):
            with names(name):
                self.assertEqual(media_languages.default_audio_languages(), expected)

    def test_filled_once_then_left_alone(self):
        from src import media_languages
        from src.app_settings import settings
        with names("ru_RU.UTF-8"):
            self.assertTrue(media_languages.seed_audio_languages())
            self.assertEqual(settings.get_string("audio-languages"), "ru, en")
            self.assertEqual(media_languages._parse_preferred_audio_languages(), ["ru", "en"])
            settings.set_string("audio-languages", "")  # cleared by the user
            self.assertFalse(media_languages.seed_audio_languages())
            self.assertEqual(settings.get_string("audio-languages"), "")


class TestDisplay(unittest.TestCase):
    def test_english_is_unchanged(self):
        for text in ("Popular - Movies", "Hindi Trending", "Recent in Japan", "Greek", "Turkey", "Genre",
                     "New On Streaming", "Popular (Movies)", "Netflix · TMDb", "", None):
            self.assertEqual(i18n.display(text), text)

    def test_known_names_are_translated(self):
        with FakeTranslation():
            for text, shown in (
                    ("Genre", "«Genre»"), ("new on STREAMING", "«New on streaming»"),
                    ("Popular - Movies", "«Popular» - «Movies»"), ("Hindi Trending", "«Hindi» «Trending»"),
                    ("Recent in Japan", "«Recent» in «Japan»"), ("Turkey", "«Türkiye»"),
                    ("Popular (Series)", "«Popular» («Series»)"), ("Horror — 2024", "«Horror» — 2024"),
                    ("Movies — All Years", "«Movies» — «All Years»"), ("Recent (2024)", "«Recent» (2024)"),
                    ("Cinemeta - Popular", "Cinemeta - «Popular»"), ("My List", "My List"), ("1080p", "1080p")):
                self.assertEqual(i18n.display(text), shown)

    def test_free_text_is_left_alone(self):
        with FakeTranslation():
            self.assertEqual(i18n.known_name("A drama - War"), "A drama - War")
            self.assertEqual(i18n.known_name("No synopsis available."), "«No synopsis available.»")
            self.assertEqual(i18n.episode_title("War"), "War")

    def test_stream_status(self):
        self.assertEqual(i18n.stream_status("Error: Buffering timeout (60s)"), "Error: Buffering timeout (60s)")
        with FakeTranslation():
            self.assertEqual(i18n.stream_status("Fetching metadata..."), "«Fetching metadata...»")

    def test_dropdown_keeps_english_values(self):
        with FakeTranslation():
            dropdown = Gtk.DropDown(model=Gtk.StringList.new(["Genre", "Horror"]),
                                    expression=i18n.display_expression())
            dropdown.set_selected(1)
            self.assertEqual(dropdown.get_selected_item().get_string(), "Horror")


class TestCatalogsAndSources(unittest.TestCase):
    def test_potfiles_lists_every_file(self):
        with open(os.path.join(ROOT, "po/POTFILES.in")) as f:
            listed = {line.strip() for line in f if not line.startswith("#")}
        for path in listed:
            self.assertTrue(os.path.exists(os.path.join(ROOT, path)), path)
        for path in glob.glob(os.path.join(ROOT, "src/*.py")) + glob.glob(os.path.join(ROOT, "src/*.blp")):
            with open(path) as f:
                if re.search(r"(?<![\w.])(_|N_|ngettext)\(\s*[\"']", f.read()):
                    self.assertIn(os.path.relpath(path, ROOT), listed)

    def test_no_translated_f_strings(self):
        """_(f"...") looks up the filled-in text, which no translation has."""
        for path in glob.glob(os.path.join(ROOT, "src/*.py")):
            with open(path) as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("_", "ngettext")
                        and node.args and isinstance(node.args[0], ast.JoinedStr)):
                    self.fail(f"{path}:{node.lineno}")

    def test_translations_keep_the_placeholders(self):
        field = re.compile(r"\{\w+(?::[^}]*)?\}|%\(\w+\)[sd]|%[sd]")
        for path in glob.glob(os.path.join(ROOT, "po/*.po")):
            with open(path, encoding="utf-8") as f:
                blocks = f.read().split("\n\n")
            for block in blocks:
                if re.search(r"^#,.*fuzzy|^#~|msgid_plural", block, re.M):
                    continue
                match = re.search(r'^msgid ((?:".*"\n?)+)msgstr ((?:".*"\n?)+)', block, re.M)
                if not match or match[1].strip() == '""':
                    continue
                source, target = ("".join(re.findall(r'^"(.*)"$', part, re.M)) for part in match.groups())
                if target:
                    self.assertEqual(sorted(field.findall(source)), sorted(field.findall(target)),
                                     f"{os.path.basename(path)}: {source}")


if __name__ == "__main__":
    unittest.main()
