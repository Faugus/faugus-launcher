import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import faugus.proton_downloader as pd
from faugus.language_config import setup_gettext

setup_gettext("faugus-launcher")


class ParseRepoUrlTests(unittest.TestCase):
    def test_github_url_normalized(self):
        info = pd.parse_repo_url(" https://github.com/Owner/Repo.git/ ")
        self.assertEqual(info["host"], "github.com")
        self.assertEqual(info["path"], "Owner/Repo")
        self.assertEqual(info["url"], "https://github.com/Owner/Repo")
        self.assertEqual(info["slug"], "Repo")

    def test_slug_uses_capitalized_repo_name_only(self):
        info = pd.parse_repo_url("https://github.com/MrLGamer/proton-anime")
        self.assertEqual(info["slug"], "Proton-anime")

    def test_gitlab_nested_group(self):
        info = pd.parse_repo_url("https://gitlab.com/group/sub/proj/")
        self.assertEqual(info["host"], "gitlab.com")
        self.assertEqual(info["path"], "group/sub/proj")
        self.assertEqual(info["slug"], "Proj")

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

    def test_rejects_slug_colliding_with_builtin_latest_dir(self):
        with self.assertRaisesRegex(ValueError, "conflict"):
            pd.add_custom_repo("https://github.com/Proton/proton-ge")
        self.assertFalse(Path(pd.CUSTOM_PROTON_REPOS_FILE).exists())

    def test_rejects_duplicate_repo_name_from_other_owner(self):
        pd.add_custom_repo("https://github.com/owner1/Same")
        with self.assertRaisesRegex(ValueError, "conflict"):
            pd.add_custom_repo("https://github.com/owner2/Same")

    def test_configs_labels_and_fields_use_repo_name(self):
        pd.add_custom_repo("https://github.com/owner/GE-Proton")
        pd.add_custom_repo("https://gitlab.com/group/sub/proj")
        configs = pd.get_proton_configs()
        ge = configs["https://github.com/owner/GE-Proton"]
        self.assertEqual(ge["label"], "GE-Proton")
        self.assertEqual(ge["dir"], "GE-Proton Latest")
        self.assertEqual(ge["archive_ext"], (".tar.gz", ".tar.xz"))
        self.assertEqual(ge["releases_url"], "https://api.github.com/repos/owner/GE-Proton/releases")
        self.assertTrue(ge["custom"])
        gitlab = pd.parse_repo_url("https://gitlab.com/group/sub/proj")
        self.assertEqual(
            pd.get_proton_configs()["ge"]["label"], "GE-Proton"
        )
        self.assertFalse(configs["ge"]["custom"])
        self.assertEqual(configs[gitlab["url"]]["label"], "Proj")
        self.assertEqual(configs[gitlab["url"]]["dir"], "Proj Latest")
        self.assertIn("group%2Fsub%2Fproj", pd.url_for_repo(gitlab)["releases_url"])

    def test_install_name_and_tag_marker(self):
        cfg = {"slug": "Proton-anime"}
        self.assertEqual(pd.custom_install_name(cfg, "v1.0/beta 2"), "V1.0-beta-2")
        self.assertEqual(pd.custom_install_name(cfg, "///"), "Release")
        self.assertEqual(pd.custom_release_name("Anime-Proton11-9"), "Anime-Proton11-9")
        self.assertEqual(pd.custom_latest_name("Anime-Proton11-9"), "Anime-Proton Latest")
        self.assertEqual(pd.custom_latest_name("Anime-Proton11-8"), "Anime-Proton Latest")
        self.assertEqual(pd.custom_latest_name("proton-cachyos-11.0-20261204"), "Proton-cachyos Latest")
        proton_dir = Path(self.tmp.name) / "Proton"
        proton_dir.mkdir()
        self.assertIsNone(pd.get_installed_tag(proton_dir))
        pd.write_installed_tag(proton_dir, "v1.0")
        self.assertEqual(pd.get_installed_tag(proton_dir), "v1.0")

    def test_release_name_updates_custom_labels_and_folder(self):
        url = pd.add_custom_repo("https://github.com/MrLGamer/proton-anime")["url"]
        self.assertEqual(pd.get_proton_configs()[url]["dir"], "Proton-anime Latest")
        self.assertTrue(pd.remember_custom_release(url, "Anime-Proton11-9"))
        configs = pd.get_proton_configs()
        self.assertEqual(configs[url]["label"], "Anime-Proton")
        self.assertEqual(configs[url]["dir"], "Anime-Proton Latest")
        stored = json.loads(Path(pd.CUSTOM_PROTON_REPOS_FILE).read_text())
        self.assertEqual(stored, [{"url": url, "latest_release": "Anime-Proton11-9"}])
        self.assertFalse(pd.remember_custom_release(url, "Anime-Proton11-9"))
        pd.remove_custom_repo(url)
        self.assertEqual(json.loads(Path(pd.CUSTOM_PROTON_REPOS_FILE).read_text()), [])


class FakeResponse:
    def __init__(self, data, status=200, headers=None, links=None):
        self._data = data
        self.status_code = status
        self.headers = headers or {}
        self.links = links or {}

    def json(self):
        return self._data


class ReleaseFetchTests(unittest.TestCase):
    def github_cfg(self):
        return {
            "host": "github.com",
            "path": "owner/repo",
            "releases_url": "https://api.github.com/repos/owner/repo/releases",
            "archive_ext": (".tar.gz", ".tar.xz"),
        }

    def test_github_filters_assets_and_paginates(self):
        page1 = FakeResponse(
            [
                {
                    "tag_name": "v2",
                    "assets": [
                        {"name": "P-arm64.tar.gz", "browser_download_url": "https://x/arm"},
                        {"name": "P-x86_64.tar.gz", "browser_download_url": "https://x/x86"},
                        {"name": "P.zip", "browser_download_url": "https://x/zip"},
                    ],
                },
                {"tag_name": "v1", "assets": [{"name": "P-arm64.tar.gz", "browser_download_url": "https://x/a"}]},
            ],
            links={"next": {"url": "https://api.github.com/repos/owner/repo/releases?page=2"}},
        )
        page2 = FakeResponse(
            [{"tag_name": "v0", "assets": [{"name": "P.tar.xz", "browser_download_url": "https://x/xz"}]}]
        )
        with patch("faugus.proton_downloader.platform.machine", return_value="x86_64"), \
                patch("faugus.proton_downloader.requests.get", side_effect=[page1, page2]) as get:
            releases = pd.fetch_custom_releases(self.github_cfg())
        self.assertEqual([r["tag_name"] for r in releases], ["v2", "v0"])
        self.assertEqual(get.call_args_list[0].args[0], "https://api.github.com/repos/owner/repo/releases")
        self.assertEqual(get.call_args_list[1].args[0], "https://api.github.com/repos/owner/repo/releases?page=2")

    def test_gitlab_normalizes_links_and_encodes_project_path(self):
        response = FakeResponse(
            [
                {
                    "tag_name": "v1",
                    "assets": {
                        "links": [
                            {
                                "name": "Proton.tar.gz",
                                "url": "https://gitlab.com/group/sub/proj/-/releases/v1/downloads/Proton.tar.gz",
                                "direct_asset_url": "https://gitlab.com/group/sub/proj/-/releases/v1/downloads/direct.tar.gz",
                            }
                        ]
                    },
                }
            ]
        )
        cfg = {
            "host": "gitlab.com",
            "path": "group/sub/proj",
            "releases_url": "https://gitlab.com/api/v4/projects/group%2Fsub%2Fproj/releases",
            "archive_ext": (".tar.gz", ".tar.xz"),
        }
        with patch("faugus.proton_downloader.platform.machine", return_value="x86_64"), \
                patch("faugus.proton_downloader.requests.get", return_value=response) as get:
            releases = pd.fetch_custom_releases(cfg)
        self.assertEqual(get.call_args.args[0], cfg["releases_url"])
        self.assertEqual(get.call_args.kwargs["params"], {"per_page": 100})
        self.assertEqual(releases[0]["assets"][0]["browser_download_url"],
                         "https://gitlab.com/group/sub/proj/-/releases/v1/downloads/direct.tar.gz")

    def test_gitlab_rate_limit_has_service(self):
        with self.assertRaises(pd.ReleaseApiError) as ctx:
            pd.raise_for_api_status(429, {}, service="GitLab")
        self.assertTrue(ctx.exception.rate_limited)
        self.assertEqual(ctx.exception.service, "GitLab")

    def test_latest_lookup_returns_first_valid_release(self):
        cfg = self.github_cfg()
        releases = [{"tag_name": "v2", "assets": [
            {"name": "P-x86_64.tar.gz", "browser_download_url": "https://x/x86"}
        ]}]
        with patch("faugus.proton_downloader.platform.machine", return_value="x86_64"), \
                patch("faugus.proton_downloader.fetch_custom_releases", return_value=releases):
            self.assertEqual(pd.get_custom_latest_tag_and_url(cfg),
                             ("v2", "https://x/x86", "P-x86_64.tar.gz"))

    def test_select_asset_matches_machine_architecture(self):
        assets = [
            {"name": "Anime-Proton11-9-arm64.tar.gz", "browser_download_url": "https://x/arm64"},
            {"name": "Anime-Proton11-9.tar.gz", "browser_download_url": "https://x/x86"},
        ]
        with patch("faugus.proton_downloader.platform.machine", return_value="x86_64"):
            self.assertEqual(pd.select_asset(assets, pd.CUSTOM_ARCHIVE_EXTS)["name"],
                             "Anime-Proton11-9.tar.gz")
        with patch("faugus.proton_downloader.platform.machine", return_value="arm64"):
            self.assertEqual(pd.select_asset(assets, pd.CUSTOM_ARCHIVE_EXTS)["name"],
                             "Anime-Proton11-9-arm64.tar.gz")
        with patch("faugus.proton_downloader.platform.machine", return_value="aarch64"):
            self.assertEqual(pd.select_asset(assets, pd.CUSTOM_ARCHIVE_EXTS)["name"],
                             "Anime-Proton11-9-arm64.tar.gz")

    def test_select_asset_prefers_explicit_match_over_generic(self):
        assets = [
            {"name": "Proton.tar.gz", "browser_download_url": "https://x/generic"},
            {"name": "Proton-arm64.tar.gz", "browser_download_url": "https://x/arm64"},
        ]
        with patch("faugus.proton_downloader.platform.machine", return_value="aarch64"):
            self.assertEqual(pd.select_asset(assets, pd.CUSTOM_ARCHIVE_EXTS)["browser_download_url"],
                             "https://x/arm64")
        with patch("faugus.proton_downloader.platform.machine", return_value="x86_64"):
            self.assertIsNone(pd.select_asset(
                [{"name": "Proton-armv7hf.tar.gz", "browser_download_url": "https://x/armv7"}],
                pd.CUSTOM_ARCHIVE_EXTS,
            ))


class EnsureLatestCustomTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.compat = Path(self.tmp.name) / "compat"
        self.compat.mkdir()
        p1 = patch.object(pd, "CUSTOM_PROTON_REPOS_FILE", str(Path(self.tmp.name) / "repos.json"))
        p2 = patch.object(pd, "COMPATIBILITY_DIR", self.compat)
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)
        self.url = pd.add_custom_repo("https://github.com/owner/proton")["url"]

    def test_custom_latest_writes_tag_marker_and_skips_second_download(self):
        def fake_install(proton_dir, url, asset_name, label, progress=None):
            proton_dir.mkdir(parents=True)
            (proton_dir / "version").write_text("1 v2\n")

        with patch("faugus.proton_downloader.get_custom_latest_tag_and_url",
                   return_value=("v2", "https://x/p.tar.gz", "p.tar.gz")), \
                patch("faugus.proton_downloader.install_proton_latest", side_effect=fake_install) as install, \
                patch("faugus.proton_downloader.rewrite_compatibilitytool_vdf"):
            pd.ensure_latest(self.url)
            self.assertEqual(pd.get_installed_tag(self.compat / "Proton Latest"), "v2")
            pd.ensure_latest(self.url)
        self.assertEqual(install.call_count, 1)

    def test_custom_latest_detects_replaced_older_release(self):
        def fake_install(proton_dir, url, asset_name, label, progress=None):
            proton_dir.mkdir(parents=True, exist_ok=True)
            (proton_dir / "version").write_text("1796589455 Anime-Proton11-9\n")

        with patch("faugus.proton_downloader.fetch_custom_releases", return_value=[{
                    "tag_name": "Anime-Proton11-9",
                    "assets": [{"name": "Anime-Proton11-9.tar.gz",
                                "browser_download_url": "https://x/p.tar.gz"}],
                }]), \
                patch("faugus.proton_downloader.platform.machine", return_value="x86_64"), \
                patch("faugus.proton_downloader.install_proton_latest", side_effect=fake_install) as install, \
                patch("faugus.proton_downloader.rewrite_compatibilitytool_vdf"):
            url = pd.add_custom_repo("https://github.com/MrLGamer/proton-anime")["url"]
            pd.ensure_latest(url)
            proton_dir = self.compat / "Anime-Proton Latest"
            self.assertEqual(pd.get_proton_configs()[url]["label"], "Anime-Proton")
            self.assertEqual(pd.get_proton_configs()[url]["dir"], "Anime-Proton Latest")
            self.assertEqual(pd.get_installed_tag(proton_dir), "Anime-Proton11-9")

            # Stale marker stays, but the actual installed contents are 11-8.
            (proton_dir / "version").write_text("1796589455 Anime-Proton11-8\n")
            pd.ensure_latest(url)
        self.assertEqual(install.call_count, 2)

    def test_custom_latest_migrates_repo_named_folder(self):
        legacy = self.compat / "Proton Latest"
        legacy.mkdir(parents=True)
        (legacy / "version").write_text("1 Anime-Proton11-9\n")

        with patch("faugus.proton_downloader.fetch_custom_releases", return_value=[{
                    "tag_name": "Anime-Proton11-9",
                    "assets": [{"name": "Anime-Proton11-9.tar.gz",
                                "browser_download_url": "https://x/p.tar.gz"}],
                }]), \
                patch("faugus.proton_downloader.platform.machine", return_value="x86_64"), \
                patch("faugus.proton_downloader.rewrite_compatibilitytool_vdf"):
            pd.ensure_latest(self.url)
        self.assertFalse(legacy.exists())
        self.assertTrue((self.compat / "Anime-Proton Latest").exists())

    def test_cli_accepts_custom_url(self):
        argv = ["proton_downloader", "--custom", self.url]
        with patch("sys.argv", argv), patch("faugus.proton_downloader.ensure_latest") as ensure:
            pd.main()
        ensure.assert_called_once()
        self.assertEqual(ensure.call_args.args[0], self.url)


class RunnerIntegrationTests(unittest.TestCase):
    def test_builtin_and_custom_latest_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(pd, "CUSTOM_PROTON_REPOS_FILE", str(Path(tmp) / "repos.json")):
                url = pd.add_custom_repo("https://github.com/owner/proton")["url"]
                self.assertEqual(pd.get_latest_downloader_args("Proton-GE Latest"), ["--ge"])
                self.assertEqual(pd.get_latest_downloader_args("Proton Latest"),
                                 ["--custom", url])
                self.assertIsNone(pd.get_latest_downloader_args("Other"))

    def test_runner_dropdown_lists_custom_latest_once(self):
        from faugus import utils

        class FakeCombo:
            def __init__(self):
                self.items = []
                self.active = None
            def append(self, id_, label, short_text=None):
                self.items.append((id_, label))
            def set_active(self, index):
                self.active = index
            def configure_ellipsize(self, _width):
                pass

        cfg = {
            "url": "https://github.com/owner/proton",
            "label": "Proton",
            "dir": "Proton Latest",
            "custom": True,
        }
        with tempfile.TemporaryDirectory() as tmp:
            compat = Path(tmp)
            (compat / cfg["dir"]).mkdir()
            (compat / "some-version").mkdir()
            combo = FakeCombo()
            with patch.object(utils, "get_proton_configs", return_value={cfg["url"]: cfg}), \
                    patch.object(utils, "COMPATIBILITY_DIRS", [compat]), \
                    patch.object(utils, "PROTON_CACHYOS", str(compat / "missing")):
                utils.populate_combobox_with_runners(combo)
        ids = [item_id for item_id, _label in combo.items]
        self.assertEqual(ids.count(cfg["dir"]), 1)
        self.assertIn("some-version", ids)
        self.assertIn((cfg["dir"], "Proton Latest"), combo.items)


class SourceTabActionTests(unittest.TestCase):
    def test_custom_source_tab_has_remove_action_in_list(self):
        from faugus import proton_manager as pm

        class FakeCombo:
            def __init__(self):
                self.calls = []

            def append(self, *args, **kwargs):
                self.calls.append((args, kwargs))

        downloader = pm.ProtonDownloader.__new__(pm.ProtonDownloader)
        downloader.tab_switcher = FakeCombo()
        removed = []
        downloader.on_delete_repo_clicked = removed.append
        key = "https://github.com/owner/proton"

        downloader.append_source_tab(key, {"tab_label": "proton", "custom": True})
        downloader.append_source_tab("ge", {"tab_label": "GE-Proton"})

        args, kwargs = downloader.tab_switcher.calls[0]
        self.assertEqual(args, (key, "proton"))
        self.assertEqual(kwargs["action_icon"], "user-trash-symbolic")
        self.assertEqual(kwargs["action_tooltip"], "Remove custom repository")
        kwargs["on_action"]()
        self.assertEqual(removed, [key])
        self.assertEqual(downloader.tab_switcher.calls[1], (("ge", "GE-Proton"), {}))


class ManagerCallbackTests(unittest.TestCase):
    def test_late_release_callback_after_removal_is_ignored(self):
        from faugus.proton_manager import ProtonDownloader
        downloader = ProtonDownloader.__new__(ProtonDownloader)
        downloader.fetching_variants = {"https://github.com/owner/proton"}
        downloader.fetched_variants = set()
        downloader.grids = {}
        downloader.on_releases_fetched("https://github.com/owner/proton", [])
        self.assertEqual(downloader.fetching_variants, set())
        self.assertEqual(downloader.fetched_variants, set())


class RemoveSourceTests(unittest.TestCase):
    def make_downloader(self, compat, url):
        from types import SimpleNamespace
        from faugus import proton_manager as pm

        downloader = pm.ProtonDownloader.__new__(pm.ProtonDownloader)
        downloader.configs = {url: {"label": "Anime-Proton", "dir": "Anime-Proton Latest", "custom": True}}
        downloader.variants = {url: {"installed_prefixes": ("anime-proton",)}}
        downloader.grids = {}
        downloader.status_rows = {}
        downloader.latest_buttons = {}
        downloader.latest_labels = {}
        downloader.fetched_variants = set()
        downloader.fetching_variants = set()
        downloader.view_stack = SimpleNamespace(get_child_by_name=lambda _key: None)
        downloader.tab_switcher = SimpleNamespace(get_active_id=lambda: None)
        downloader.refresh_source_tabs = lambda *args, **kwargs: None
        downloader.clear_url_error = lambda: None
        return downloader

    def test_remove_source_without_delete_keeps_proton_folders(self):
        from faugus import proton_manager as pm

        url = "https://github.com/MrLGamer/proton-anime"
        with tempfile.TemporaryDirectory() as tmp:
            compat = Path(tmp)
            (compat / "Anime-Proton Latest").mkdir()
            (compat / "Anime-Proton11-9").mkdir()
            downloader = self.make_downloader(compat, url)
            with patch.object(pm, "COMPATIBILITY_DIR", compat), \
                    patch.object(pm, "COMPATIBILITY_DIRS", [compat]), \
                    patch.object(pm, "remove_custom_repo"):
                downloader.remove_custom_source(url)
            self.assertTrue((compat / "Anime-Proton Latest").exists())
            self.assertTrue((compat / "Anime-Proton11-9").exists())

    def test_remove_source_with_delete_deletes_all_tracked_proton_folders(self):
        from faugus import proton_manager as pm

        url = "https://github.com/MrLGamer/proton-anime"
        with tempfile.TemporaryDirectory() as tmp:
            compat = Path(tmp)
            (compat / "Anime-Proton Latest").mkdir()
            (compat / "Anime-Proton11-9").mkdir()
            (compat / "Other-Proton1-0").mkdir()
            downloader = self.make_downloader(compat, url)
            with patch.object(pm, "COMPATIBILITY_DIR", compat), \
                    patch.object(pm, "COMPATIBILITY_DIRS", [compat]), \
                    patch.object(pm, "remove_custom_repo") as remove_repo:
                downloader.remove_custom_source(url, delete_proton=True)
            remove_repo.assert_called_once_with(url)
            self.assertFalse((compat / "Anime-Proton Latest").exists())
            self.assertFalse((compat / "Anime-Proton11-9").exists())
            self.assertTrue((compat / "Other-Proton1-0").exists())


class ExtractionSafetyTests(unittest.TestCase):
    def test_custom_download_rejects_path_traversal_archive(self):
        import io
        import tarfile
        import threading
        from types import SimpleNamespace
        from faugus import proton_manager as pm

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            data = b"bad"
            info = tarfile.TarInfo("../escape.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        archive = buf.getvalue()

        class FakeResponse:
            headers = {"content-length": str(len(archive))}

            def __init__(self):
                self.raw = io.BytesIO(archive)

            def raise_for_status(self):
                pass

        class FakeButton:
            download_cancel_event = None

            def set_label(self, _label):
                pass

            def add_css_class(self, _css):
                pass

            def remove_css_class(self, _css):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            compat = Path(tmp) / "compat"
            compat.mkdir()
            downloader = pm.ProtonDownloader.__new__(pm.ProtonDownloader)
            downloader.closed_event = threading.Event()
            downloader.set_button_label = lambda _button, _label: None
            variant = {"custom": True, "slug": "Proton"}

            with patch.object(pm, "COMPATIBILITY_DIR", compat), \
                    patch.object(pm.requests, "get", return_value=FakeResponse()), \
                    patch.object(pm, "run_in_background", side_effect=lambda fn, *a, **kw: fn(*a, **kw)), \
                    patch.object(pm, "idle_add_while_open", side_effect=lambda _closed, fn, *a: fn(*a)), \
                    patch.object(pm, "set_button_progress"), \
                    patch.object(pm, "clear_button_progress"):
                downloader.download_and_extract(
                    "https://example.com/a.tar.gz", "a.tar.gz", "v1", FakeButton(), variant
                )

            self.assertFalse((compat / "escape.txt").exists())
            self.assertFalse((compat / "V1").exists())
