import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import faugus.proton_downloader as pd


class ParseRepoUrlTests(unittest.TestCase):
    def test_github_url_normalized(self):
        info = pd.parse_repo_url(" https://github.com/Owner/Repo.git/ ")
        self.assertEqual(info["host"], "github.com")
        self.assertEqual(info["path"], "Owner/Repo")
        self.assertEqual(info["url"], "https://github.com/Owner/Repo")
        self.assertEqual(info["slug"], "Owner-Repo")

    def test_gitlab_nested_group(self):
        info = pd.parse_repo_url("https://gitlab.com/group/sub/proj/")
        self.assertEqual(info["host"], "gitlab.com")
        self.assertEqual(info["path"], "group/sub/proj")
        self.assertEqual(info["slug"], "group-sub-proj")

    def test_rejects_bad_urls(self):
        for value in (
            "",
            "https://example.com/owner/repo",
            "https://github.com/owner",
            "https://github.com/owner/repo/tree/main",
            "https://gitlab.com/onlygroup",
            "https://github.com/owner/repo?x=1",
            "ftp://github.com/owner/repo",
        ):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "invalid"):
                    pd.parse_repo_url(value)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(
            pd, "CUSTOM_PROTON_REPOS_FILE",
            str(Path(self.tmp.name) / "custom-proton-repos.json"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_add_persists_and_rejects_duplicate_case_variant(self):
        info = pd.add_custom_repo("https://github.com/owner/proton")
        self.assertEqual(info["url"], "https://github.com/owner/proton")
        stored = json.loads(Path(pd.CUSTOM_PROTON_REPOS_FILE).read_text())
        self.assertEqual(stored, ["https://github.com/owner/proton"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            pd.add_custom_repo("https://github.com/Owner/Proton/")

    def test_rejects_builtin_repo_and_invalid_without_writing(self):
        with self.assertRaisesRegex(ValueError, "builtin"):
            pd.add_custom_repo("https://github.com/CachyOS/proton-cachyos")
        with self.assertRaisesRegex(ValueError, "invalid"):
            pd.add_custom_repo("https://example.com/owner/repo")
        self.assertFalse(Path(pd.CUSTOM_PROTON_REPOS_FILE).exists())

    def test_remove_custom_repo(self):
        url = pd.add_custom_repo("https://github.com/owner/proton")["url"]
        self.assertTrue(pd.remove_custom_repo(url))
        self.assertFalse(pd.remove_custom_repo(url))
        self.assertEqual(json.loads(Path(pd.CUSTOM_PROTON_REPOS_FILE).read_text()), [])

    def test_configs_labels_collisions_and_fields(self):
        pd.add_custom_repo("https://github.com/owner/GE-Proton")
        pd.add_custom_repo("https://github.com/owner1/Same")
        pd.add_custom_repo("https://github.com/owner2/Same")
        configs = pd.get_proton_configs()
        ge = configs["https://github.com/owner/GE-Proton"]
        self.assertEqual(ge["label"], "owner/GE-Proton")
        self.assertEqual(ge["dir"], "owner-GE-Proton Latest")
        self.assertEqual(ge["archive_ext"], (".tar.gz", ".tar.xz"))
        self.assertEqual(ge["releases_url"], "https://api.github.com/repos/owner/GE-Proton/releases")
        self.assertTrue(ge["custom"])
        same1 = configs["https://github.com/owner1/Same"]
        same2 = configs["https://github.com/owner2/Same"]
        self.assertEqual(same1["label"], "Same")
        self.assertEqual(same2["label"], "owner2/Same")
        self.assertNotEqual(same1["dir"], same2["dir"])
        gitlab = pd.parse_repo_url("https://gitlab.com/group/sub/proj")
        self.assertEqual(
            pd.get_proton_configs()["ge"]["label"], "GE-Proton"
        )
        self.assertFalse(configs["ge"]["custom"])
        self.assertIn("group%2Fsub%2Fproj", pd.url_for_repo(gitlab)["releases_url"])

    def test_install_name_and_tag_marker(self):
        cfg = {"slug": "owner-proton"}
        self.assertEqual(pd.custom_install_name(cfg, "v1.0/beta 2"), "owner-proton-v1.0-beta-2")
        self.assertEqual(pd.custom_install_name(cfg, "///"), "owner-proton-release")
        proton_dir = Path(self.tmp.name) / "Proton"
        proton_dir.mkdir()
        self.assertIsNone(pd.get_installed_tag(proton_dir))
        pd.write_installed_tag(proton_dir, "v1.0")
        self.assertEqual(pd.get_installed_tag(proton_dir), "v1.0")
