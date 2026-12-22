import unittest

from src.stream_matching import split_post_title


class PostTitleTests(unittest.TestCase):
    def test_release_words_are_cut(self):
        for post in ("Some Film (2011) Dual Audio {Hindi-English} WEB-DL 480p [400MB] | 720p [1.2GB]",
                     "Some Film 2011 Hindi 720p"):
            self.assertEqual(split_post_title(post, "movie"), ("Some Film", "2011"))
        self.assertEqual(split_post_title("Some Film [Hindi]", "movie"), ("Some Film", None))

    def test_real_titles_stay(self):
        for title in ("Blade Runner 2049", "1917", "Wonder Woman 1984", "Hindi Medium", "Some Film (2011)", ""):
            self.assertEqual(split_post_title(title, "movie"), (title, None))


if __name__ == "__main__":
    unittest.main()
