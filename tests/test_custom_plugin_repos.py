import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src import custom_plugins, custom_plugin_repos, database


def plugin_code(pid, name, version="1.0.0", extra=""):
    return f'''
class Scraper:
    id = "{pid}"
    name = "{name}"
    version = "{version}"
    media_types = ["movie"]
{extra}
    def get_streams(self, imdb_id, media_type="movie", **kwargs):
        return [{{"name": "{name} 1080p", "title": "{version}",
                 "url": "https://example.com/{pid}.mkv", "quality": "1080p"}}]
'''


class RepoTestCase(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="popcorn_test_repos_")
        self.orig_base_dir = getattr(database, "BASE_DIR", None)
        database.BASE_DIR = Path(self.test_dir) / "data"
        database.BASE_DIR.mkdir()
        custom_plugins._LOADED_SCRAPERS.clear()
        custom_plugins.set_custom_plugins_enabled(True)
        database.set_setting("disabled_custom_scrapers", [])
        database.set_setting("disabled_custom_scraper_capabilities", {})
        database.set_setting(custom_plugin_repos.SETTING_KEY, [])
        # A repository served from a local folder through file:// URLs.
        self.repo = Path(self.test_dir) / "remote"
        self.repo.mkdir()
        self.url = (self.repo / "manifest.json").as_uri()

    def tearDown(self):
        database.set_setting(custom_plugin_repos.SETTING_KEY, [])
        database.BASE_DIR = self.orig_base_dir
        custom_plugins._LOADED_SCRAPERS.clear()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def publish(self, plugins, with_sha=True, **manifest_extra):
        """plugins: [(id, name, version, filename, code or None)]"""
        entries = []
        for pid, name, version, filename, code in plugins:
            code = code if code is not None else plugin_code(pid, name, version)
            (self.repo / filename).write_text(code, encoding="utf-8")
            entry = {"id": pid, "name": name, "filename": filename, "version": version}
            if with_sha:
                entry["sha256"] = hashlib.sha256(code.encode("utf-8")).hexdigest()
            entries.append(entry)
        manifest = {"type": "popcornbox-python", "name": "Test Repo", "version": "1",
                    "plugins": entries, **manifest_extra}
        (self.repo / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def loaded(self):
        return {s.id: s for s in custom_plugins.load_all_custom_scrapers(force_reload=True)}


class TestNormalizeUrl(unittest.TestCase):
    def test_github_repo_and_blob_links(self):
        self.assertEqual(
            custom_plugin_repos.normalize_url("https://github.com/u/r"),
            "https://raw.githubusercontent.com/u/r/refs/heads/main/manifest.json")
        self.assertEqual(
            custom_plugin_repos.normalize_url("https://github.com/u/r/blob/dev/x/manifest.json"),
            "https://raw.githubusercontent.com/u/r/dev/x/manifest.json")

    def test_folder_gets_manifest_json(self):
        self.assertEqual(custom_plugin_repos.normalize_url("example.com/plugins/"),
                         "https://example.com/plugins/manifest.json")

    def test_rejects_other_schemes(self):
        with self.assertRaises(custom_plugin_repos.RepositoryError):
            custom_plugin_repos.normalize_url("ftp://example.com/manifest.json")


class TestRepositories(RepoTestCase):
    def test_install_loads_plugins_from_repo_folder(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None)])
        ok, msg = custom_plugin_repos.install_repository(self.url)
        self.assertTrue(ok, msg)

        record = custom_plugin_repos.get_repository(self.url)
        folder = custom_plugin_repos.repository_dir(record)
        self.assertTrue((folder / "alpha.py").is_file())
        self.assertEqual(folder.parent.parent, custom_plugins.get_custom_plugins_dir())

        alpha = self.loaded()["custom.alpha"]
        self.assertEqual(alpha._repo_url, self.url)
        streams = custom_plugins.execute_custom_scraper(alpha, "tt1234567", "movie")
        self.assertEqual(len(streams), 1)
        info = next(s for s in custom_plugins.get_all_custom_scrapers() if s["id"] == "custom.alpha")
        self.assertEqual(info["repo_name"], "Test Repo")

    def test_sha256_mismatch_installs_nothing(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None)])
        manifest = json.loads((self.repo / "manifest.json").read_text())
        manifest["plugins"][0]["sha256"] = "0" * 64
        (self.repo / "manifest.json").write_text(json.dumps(manifest))
        ok, msg = custom_plugin_repos.install_repository(self.url)
        self.assertFalse(ok)
        self.assertIn("sha256", msg)
        self.assertEqual(custom_plugin_repos.get_repositories(), [])
        self.assertNotIn("custom.alpha", self.loaded())

    def test_nuvio_manifest_is_refused(self):
        (self.repo / "manifest.json").write_text(json.dumps(
            {"name": "Nuvio", "scrapers": [{"id": "x", "filename": "x.js"}]}))
        ok, msg = custom_plugin_repos.install_repository(self.url)
        self.assertFalse(ok)
        self.assertIn("Nuvio", msg)

    def test_unsafe_filename_is_refused(self):
        (self.repo / "manifest.json").write_text(json.dumps(
            {"type": "popcornbox-python", "plugins": [{"id": "x", "filename": "../evil.sh"}]}))
        ok, msg = custom_plugin_repos.install_repository(self.url)
        self.assertFalse(ok)

    def test_check_records_changes_without_installing(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None),
                      ("custom.beta", "Beta", "1.0.0", "beta.py", None)])
        self.assertTrue(custom_plugin_repos.install_repository(self.url)[0])

        self.publish([("custom.alpha", "Alpha", "1.1.0", "alpha.py", None),
                      ("custom.gamma", "Gamma", "1.0.0", "gamma.py", None)])
        ok, changes = custom_plugin_repos.check_repository(self.url)
        self.assertTrue(ok)
        kinds = {c["id"]: c["kind"] for c in changes}
        self.assertEqual(kinds, {"custom.alpha": "update", "custom.gamma": "new", "custom.beta": "removed"})

        # Nothing changed on disk yet.
        loaded = self.loaded()
        self.assertEqual(loaded["custom.alpha"].version, "1.0.0")
        self.assertIn("custom.beta", loaded)
        self.assertNotIn("custom.gamma", loaded)

        ok, msg = custom_plugin_repos.update_repository(self.url)
        self.assertTrue(ok, msg)
        loaded = self.loaded()
        self.assertEqual(loaded["custom.alpha"].version, "1.1.0")
        self.assertNotIn("custom.beta", loaded)
        self.assertIn("custom.gamma", loaded)
        self.assertEqual(custom_plugin_repos.get_repository(self.url)["updates"], [])

    def test_only_the_chosen_plugins_are_installed_and_updated(self):
        repos = custom_plugin_repos

        def publish(version, *more):
            self.publish([(f"custom.{n}", n.title(), version, f"{n}.py", None) for n in ("alpha", "beta", *more)])

        publish("1.0.0")
        self.assertFalse(repos.install_repository(self.url, [])[0])
        self.assertTrue(repos.install_repository(self.url, ["custom.alpha"])[0])
        self.assertEqual(set(self.loaded()), {"custom.alpha"})
        # The one left out is neither offered nor installed by an update...
        self.assertEqual(repos.check_repository(self.url), (True, []))
        publish("1.1.0", "gamma")
        self.assertEqual({c["id"] for c in repos.check_repository(self.url)[1]}, {"custom.alpha", "custom.gamma"})
        self.assertTrue(repos.update_repository(self.url)[0])
        self.assertEqual(set(self.loaded()), {"custom.alpha", "custom.gamma"})
        # ...until it is chosen; what is no longer chosen goes.
        self.assertTrue(repos.update_repository(self.url, ["custom.beta", "custom.gamma"])[0])
        self.assertEqual(set(self.loaded()), {"custom.beta", "custom.gamma"})
        self.assertEqual(repos.get_repository(self.url)["excluded"], ["custom.alpha"])
        # A record written before there was a choice has all plugins.
        repos._save_record({k: v for k, v in repos.get_repository(self.url).items() if k != "excluded"})
        self.assertTrue(repos.update_repository(self.url)[0])
        self.assertEqual(set(self.loaded()), {"custom.alpha", "custom.beta", "custom.gamma"})

    def test_same_version_new_sha_is_an_update(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None)])
        custom_plugin_repos.install_repository(self.url)
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", plugin_code("custom.alpha", "Alpha", "1.0.0") + "\n# fix\n")])
        ok, changes = custom_plugin_repos.check_repository(self.url)
        self.assertEqual([c["kind"] for c in changes], ["update"])

    def test_failed_update_keeps_installed_plugins(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None)])
        custom_plugin_repos.install_repository(self.url)
        self.publish([("custom.alpha", "Alpha", "2.0.0", "alpha.py", "def broken(:\n")], with_sha=False)
        ok, _msg = custom_plugin_repos.update_repository(self.url)
        self.assertFalse(ok)
        self.assertEqual(self.loaded()["custom.alpha"].version, "1.0.0")

    def test_local_file_overrides_repository_plugin(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None)])
        custom_plugin_repos.install_repository(self.url)
        local = custom_plugins.get_custom_plugins_dir() / "alpha_local.py"
        local.write_text(plugin_code("custom.alpha", "Alpha Local", "9.0.0"), encoding="utf-8")
        alpha = self.loaded()["custom.alpha"]
        self.assertEqual(alpha.name, "Alpha Local")
        self.assertIsNone(alpha._repo_url)

    def test_repository_plugin_is_not_deleted_one_by_one(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None)])
        custom_plugin_repos.install_repository(self.url)
        self.loaded()
        ok, msg = custom_plugins.delete_plugin_file("custom.alpha")
        self.assertFalse(ok)
        self.assertIn("repository", msg)

    def test_remove_deletes_folder_and_plugins(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None)])
        custom_plugin_repos.install_repository(self.url)
        folder = custom_plugin_repos.repository_dir(custom_plugin_repos.get_repository(self.url))
        ok, _msg = custom_plugin_repos.remove_repository(self.url)
        self.assertTrue(ok)
        self.assertFalse(folder.exists())
        self.assertNotIn("custom.alpha", self.loaded())

    def test_min_app_version_skips_plugin(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None),
                      ("custom.beta", "Beta", "1.0.0", "beta.py", None)])
        manifest = json.loads((self.repo / "manifest.json").read_text())
        manifest["plugins"][1]["minAppVersion"] = "99.0"
        (self.repo / "manifest.json").write_text(json.dumps(manifest))
        with unittest.mock.patch.object(custom_plugin_repos, "_app_version", return_value="3.3"):
            ok, msg = custom_plugin_repos.install_repository(self.url)
        self.assertTrue(ok, msg)
        loaded = self.loaded()
        self.assertIn("custom.alpha", loaded)
        self.assertNotIn("custom.beta", loaded)

    def test_restore_downloads_missing_repository_files(self):
        self.publish([("custom.alpha", "Alpha", "1.0.0", "alpha.py", None)])
        custom_plugin_repos.install_repository(self.url)
        shutil.rmtree(custom_plugin_repos.repository_dir(custom_plugin_repos.get_repository(self.url)))
        self.assertEqual(custom_plugin_repos.restore_missing_files(), 1)
        self.assertIn("custom.alpha", self.loaded())


class TestSandboxedRunner(RepoTestCase):
    def test_plugin_code_never_runs_in_app_process(self):
        code = plugin_code("custom.marker", "Marker") + "\nimport builtins\nbuiltins.POPCORNBOX_PLUGIN_RAN_HERE = True\n"
        (custom_plugins.get_custom_plugins_dir() / "marker.py").write_text(code, encoding="utf-8")
        self.assertIn("custom.marker", self.loaded())
        import builtins
        self.assertFalse(hasattr(builtins, "POPCORNBOX_PLUGIN_RAN_HERE"))

    def test_plugin_print_does_not_corrupt_reply(self):
        code = plugin_code("custom.noisy", "Noisy").replace(
            "        return [", "        print('debug output from the plugin')\n        return [")
        (custom_plugins.get_custom_plugins_dir() / "noisy.py").write_text(code, encoding="utf-8")
        noisy = self.loaded()["custom.noisy"]
        self.assertEqual(len(custom_plugins.execute_custom_scraper(noisy, "tt1234567", "movie")), 1)

    def test_runner_stops_itself_at_deadline(self):
        code = "import time\nclass Scraper:\n    id='custom.slow'\n    def get_streams(self, *a, **k):\n        time.sleep(30)\n"
        path = custom_plugins.get_custom_plugins_dir() / "slow.py"
        path.write_text(code, encoding="utf-8")
        import subprocess
        payload = {"action": "get_streams", "code": code, "filename": "slow.py", "deadline": 1}
        proc = subprocess.run([sys.executable, "-s", custom_plugins.get_runner_path()],
                              input=json.dumps(payload), capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 124)

    def test_sandbox_command_when_available(self):
        with unittest.mock.patch.object(custom_plugins, "is_sandbox_available", return_value=True):
            cmd = custom_plugins.runner_command()
        self.assertIn("--sandbox", cmd)
        self.assertTrue(cmd[0].endswith("flatpak-spawn"))
        self.assertNotIn("--host", cmd)
        self.assertFalse(any(a.startswith(("--sandbox-expose", "--filesystem")) for a in cmd))

    def test_no_sandbox_outside_flatpak(self):
        with unittest.mock.patch.object(custom_plugins, "_in_flatpak", return_value=False), \
                unittest.mock.patch.object(custom_plugins, "_SANDBOX_AVAILABLE", None):
            self.assertFalse(custom_plugins.is_sandbox_available())
            self.assertEqual(custom_plugins.runner_command()[1:], ["-s", custom_plugins.get_runner_path()])


if __name__ == "__main__":
    unittest.main()
