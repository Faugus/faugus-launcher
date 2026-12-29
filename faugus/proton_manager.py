

import os
import re
import requests
import gi
import tarfile
import shutil
import tempfile
import threading
import time
import warnings
from pathlib import Path

from faugus.proton_downloader import (
    StreamProgress, select_asset, get_tar_mode, ensure_latest,
    get_installed_version, get_latest_tag_and_url, normalize_version,
    ReleaseApiError, raise_for_api_status, get_proton_configs, add_custom_repo,
    fetch_custom_releases, get_custom_latest_tag_and_url,
    get_custom_installed_version, custom_version_matches, remember_custom_release,
    custom_install_name, custom_release_name, rewrite_compatibilitytool_vdf,
    remove_custom_repo, migrate_custom_latest_dir,
)

warnings.filterwarnings('ignore', category=DeprecationWarning)

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk, GLib, Pango
from faugus.language_config import *
from faugus.core import github_api_headers
from faugus.utils import widget_children, run_in_background, idle_add_while_open, IdComboBox, set_button_progress, clear_button_progress, show_message_dialog, add_css_once

GLib.set_prgname("io.github.Faugus.faugus-launcher")

_ = setup_gettext('faugus-launcher')

RELEASES_PER_PAGE = 100

VARIANTS = {
    "cachyos": {
        "tab_label": "Proton-CachyOS",
        "api_url": "https://api.github.com/repos/CachyOS/proton-cachyos/releases",
        "tag_prefix": "cachyos-",
        "archive_ext": ("x86_64.tar.xz",),
        "installed_prefixes": ("proton-cachyos",),
        "tag_to_display": lambda tag: f"Proton-CachyOS-{tag.removeprefix('cachyos-')}",
    },
    "ge": {
        "tab_label": "GE-Proton",
        "api_url": "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases",
        "tag_prefix": "GE-Proton",
        "archive_ext": (".tar.gz", ".tar.xz"),
        "installed_prefixes": ("ge-proton",),
        "min_version": (9, 1),
        "tag_to_display": lambda tag: tag,
    },
    "dw": {
        "tab_label": "DW-Proton",
        "api_url": "https://dawn.wine/api/v1/repos/dawn-winery/dwproton/releases",
        "tag_prefix": "dwproton-",
        "archive_ext": ("x86_64.tar.xz",),
        "installed_prefixes": ("dwproton", "dw-proton-"),
        "tag_to_display": lambda tag: f"DW-Proton-{tag.removeprefix('dwproton-')}",
    },
    "wineland": {
        "tab_label": "Proton-Wineland",
        "api_url": "https://api.github.com/repos/nanomatters/proton-cachyos/releases",
        "tag_prefix": "",
        "archive_ext": ("x86_64.tar.xz",),
        "installed_prefixes": ("proton-wineland",),
        "tag_to_display": lambda tag: f"Proton-Wineland-{tag.removeprefix('cachyos-wineland-').removeprefix('wineland-')}",
    },
}


class _DownloadCancelled(Exception):
    pass


class ProtonDownloader(Gtk.Box):
    def __init__(self, on_close):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.on_close = on_close

        self.closed_event = threading.Event()
        self.fetched_variants = set()
        self.fetching_variants = set()


        self.view_stack = Gtk.Stack()
        self.view_stack.set_halign(Gtk.Align.FILL)
        self.view_stack.set_valign(Gtk.Align.FILL)
        self.view_stack.set_vhomogeneous(False)
        self.view_stack.set_vexpand(True)
        self.view_stack.set_hexpand(True)

        self.tab_switcher = IdComboBox(row_actions=True)
        self.tab_switcher.set_hexpand(True)
        self.tab_switcher.set_margin_start(10)
        self.tab_switcher.set_margin_end(10)
        self.tab_switcher.connect("changed", self.on_tab_switcher_changed)

        self.url_entry = Gtk.Entry()
        self.url_entry.set_placeholder_text("Add custom proton's repo URL...")
        self.url_entry.set_hexpand(True)
        self.url_entry.connect("activate", self.on_add_repo_clicked)

        self.add_repo_button = Gtk.Button()
        self.add_repo_button.set_child(Gtk.Image.new_from_icon_name("object-select-symbolic"))
        self.add_repo_button.set_tooltip_text(_("Add repository"))
        self.add_repo_button.connect("clicked", self.on_add_repo_clicked)

        url_row = Gtk.Box(spacing=10)
        url_row.set_size_request(400, -1)
        url_row.set_halign(Gtk.Align.CENTER)
        url_row.append(self.url_entry)
        url_row.append(self.add_repo_button)

        add_css_once("proton_url_error", """
            label.url-error {
                color: @error_color;
                font-size: 0.85em;
                font-style: italic;
            }
        """)
        self.url_error_label = Gtk.Label()
        self.url_error_label.add_css_class("url-error")
        self.url_error_label.set_halign(Gtk.Align.CENTER)
        self.url_error_label.set_justify(Gtk.Justification.CENTER)
        self.url_error_label.set_wrap(True)
        self.url_error_label.set_visible(False)
        self._url_error_timeout = 0

        content_scroll = Gtk.ScrolledWindow()
        content_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content_scroll.set_size_request(420, 500)
        content_scroll.set_vexpand(True)
        content_scroll.set_child(self.view_stack)

        box_tabs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box_tabs.set_margin_top(10)
        box_tabs.set_margin_start(10)
        box_tabs.set_margin_end(10)
        box_tabs.set_margin_bottom(10)
        box_tabs.append(self.tab_switcher)
        box_tabs.append(url_row)
        box_tabs.append(self.url_error_label)
        box_tabs.append(content_scroll)

        self.append(box_tabs)

        self.grids = {}
        self.latest_buttons = {}
        self.latest_labels = {}
        self.status_rows = {}
        self.configs = get_proton_configs()
        self.variants = {}
        for key, variant in VARIANTS.items():
            if key in self.configs:
                self.variants[key] = variant
        for key, cfg in self.configs.items():
            if cfg.get("custom"):
                self.variants[key] = self.build_custom_variant(cfg)

        for key, variant in self.variants.items():
            self.add_source_page(key, self.configs[key], variant)

        self.tab_switcher.set_active(0)

        self.ensure_releases_fetched(self.tab_switcher.get_active_id())

    def build_custom_variant(self, cfg):
        return {
            "tab_label": cfg["label"],
            "api_url": cfg["releases_url"],
            "tag_prefix": "",
            "archive_ext": cfg["archive_ext"],
            "installed_prefixes": (cfg["label"].lower(),),
            "tag_to_display": lambda tag: custom_release_name(tag),
            "custom": True,
            "slug": cfg["slug"],
            "url": cfg["url"],
        }

    def add_source_page(self, key, cfg, variant):
        grid = Gtk.Grid()
        grid.set_hexpand(True)
        grid.set_row_spacing(5)
        grid.set_column_spacing(5)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.set_valign(Gtk.Align.START)
        page.set_margin_start(10)
        page.set_margin_end(10)
        page.set_margin_bottom(10)
        page.append(grid)
        page.append(self.build_status_row(key))

        self.view_stack.add_titled(page, key, variant["tab_label"])
        self.append_source_tab(key, variant)
        self.grids[key] = grid

        self.add_latest_row(key)
        for path in self.find_installed(key):
            self.add_installed_row(grid, path)

    def append_source_tab(self, key, variant):
        if variant.get("custom"):
            self.tab_switcher.append(
                key,
                variant["tab_label"],
                action_icon="user-trash-symbolic",
                action_tooltip=_("Remove custom repository"),
                on_action=lambda: self.on_delete_repo_clicked(key),
            )
        else:
            self.tab_switcher.append(key, variant["tab_label"])

    def cancel(self):
        self.closed_event.set()
        self.on_close(self)

    def on_tab_switcher_changed(self, combo):
        key = combo.get_active_id()
        if key is None:
            return
        self.view_stack.set_visible_child_name(key)
        self.ensure_releases_fetched(key)

    def on_delete_repo_clicked(self, key):
        cfg = self.configs.get(key)
        if not cfg or not cfg.get("custom"):
            return
        show_message_dialog(
            _("Remove custom repository?"),
            _("You can also delete the downloaded Proton folders."),
            title=cfg["label"],
            parent=self,
            confirm_label=_("Remove"),
            cancel_label=_("Cancel"),
            checkbox_label=_("Also deletes downloaded Proton"),
            callback=lambda confirmed, delete_proton=False: (
                self.remove_custom_source(key, delete_proton) if confirmed else None
            ),
        )

    def remove_custom_source(self, key, delete_proton=False):
        cfg = self.configs.get(key)
        if not cfg or not cfg.get("custom"):
            return

        grid = self.grids.get(key)
        if grid is not None:
            for child in widget_children(grid):
                event = getattr(child, "download_cancel_event", None)
                if event is not None:
                    event.set()
        for button in self.latest_buttons.get(key, ()):
            event = getattr(button, "download_cancel_event", None)
            if event is not None:
                event.set()

        if delete_proton:
            folders = set(self.find_installed(key))
            folders.add(COMPATIBILITY_DIR / cfg["dir"])
            for folder in folders:
                shutil.rmtree(folder, ignore_errors=True)

        remove_custom_repo(key)
        self.configs.pop(key, None)
        self.variants.pop(key, None)
        self.grids.pop(key, None)
        self.status_rows.pop(key, None)
        self.latest_buttons.pop(key, None)
        self.latest_labels.pop(key, None)
        self.fetched_variants.discard(key)
        self.fetching_variants.discard(key)

        page = self.view_stack.get_child_by_name(key)
        if page is not None:
            self.view_stack.remove(page)

        current_key = self.tab_switcher.get_active_id()
        self.refresh_source_tabs(current_key, emit_changed=True)
        self.clear_url_error()

    def refresh_source_tabs(self, current_key=None, emit_changed=False):
        self.tab_switcher.remove_all()
        for variant_key, variant in self.variants.items():
            self.append_source_tab(variant_key, variant)
        if current_key in self.variants:
            if emit_changed:
                self.tab_switcher.set_active_id(current_key)
            else:
                self.tab_switcher.set_active_id_silent(current_key)
        elif self.variants:
            target = next(iter(self.variants))
            if emit_changed:
                self.tab_switcher.set_active_id(target)
            else:
                self.tab_switcher.set_active_id_silent(target)

    def show_url_error(self, text):
        self.url_error_label.set_label(text)
        self.url_error_label.set_visible(True)
        if self._url_error_timeout:
            GLib.source_remove(self._url_error_timeout)
        self._url_error_timeout = GLib.timeout_add_seconds(5, self._clear_url_error_on_timeout)

    def _clear_url_error_on_timeout(self):
        self._url_error_timeout = 0
        self.clear_url_error()
        return GLib.SOURCE_REMOVE

    def clear_url_error(self):
        if self._url_error_timeout:
            GLib.source_remove(self._url_error_timeout)
            self._url_error_timeout = 0
        self.url_error_label.set_label("")
        self.url_error_label.set_visible(False)

    def on_add_repo_clicked(self, _widget):
        text = self.url_entry.get_text().strip()
        try:
            info = add_custom_repo(text)
        except ValueError as e:
            messages = {
                "invalid": _("Invalid GitHub or GitLab repository URL"),
                "duplicate": _("This repository is already tracked"),
                "builtin": _("This repository is already included"),
                "conflict": _("Another custom repository already uses this name"),
            }
            self.show_url_error(messages.get(str(e), _("Could not add repository")))
            return

        self.configs = get_proton_configs()
        key = info["url"]
        cfg = self.configs[key]
        variant = self.build_custom_variant(cfg)
        self.variants[key] = variant
        self.add_source_page(key, cfg, variant)
        self.clear_url_error()
        self.url_entry.set_text("")
        self.tab_switcher.set_active_id(key)
        self.ensure_releases_fetched(key)

    def build_status_row(self, key):
        spinner = Gtk.Spinner()
        spinner.set_size_request(32, 32)

        label = Gtk.Label()
        label.set_wrap(True)
        label.set_justify(Gtk.Justification.CENTER)

        retry_button = Gtk.Button(label=_("Retry"))
        retry_button.set_halign(Gtk.Align.CENTER)
        retry_button.connect("clicked", lambda _button: self.fetch_releases(key))

        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        row.set_halign(Gtk.Align.CENTER)
        row.set_margin_top(20)
        row.append(spinner)
        row.append(label)
        row.append(retry_button)
        row.set_visible(False)

        row.spinner = spinner
        row.label = label
        row.retry_button = retry_button
        row.source = None
        self.status_rows[key] = row
        return row

    def show_status(self, key, text, source, loading=False, retry=False, tooltip=None):
        if key not in self.status_rows:
            return
        row = self.status_rows[key]
        row.source = source
        row.label.set_label(text)
        row.label.set_tooltip_text(tooltip)
        row.label.set_visible(bool(text))
        row.spinner.set_visible(loading)
        row.spinner.set_spinning(loading)
        row.retry_button.set_visible(retry)
        row.set_visible(True)

    def hide_status(self, key, source):
        if key not in self.status_rows:
            return
        row = self.status_rows[key]
        if row.source == source:
            row.spinner.set_spinning(False)
            row.set_visible(False)
            row.source = None

    def show_error(self, key, error, failure, source, retry=False):
        tooltip = None
        if isinstance(error, ReleaseApiError) and error.rate_limited:
            service = getattr(error, "service", "GitHub")
            if error.reset_time:
                reset = time.strftime("%H:%M", time.localtime(error.reset_time))
                if service == "GitLab":
                    text = _("GitLab rate limit reached until %s") % reset
                else:
                    text = _("GitHub rate limit reached until %s") % reset
            elif service == "GitLab":
                text = _("GitLab rate limit reached")
            else:
                text = _("GitHub rate limit reached")
            if service == "GitHub" and not os.environ.get("GITHUB_TOKEN", "").strip():
                tooltip = _("Set the GITHUB_TOKEN environment variable to raise the limit")
        elif isinstance(error, (requests.ConnectionError, requests.Timeout)):
            text = _("Could not reach the server")
        else:
            text = failure
            tooltip = str(error)
        self.show_status(key, text, source, retry=retry, tooltip=tooltip)

    def ensure_releases_fetched(self, key):
        if key is None or key in self.fetched_variants or key in self.fetching_variants:
            return
        self.fetch_releases(key)

    def fetch_releases(self, key):
        if key not in self.configs:
            return
        self.fetching_variants.add(key)
        self.show_status(key, "", "list", loading=True)
        run_in_background(self.fetch_releases_worker, key, self.closed_event)
        if (COMPATIBILITY_DIR / self.configs[key]["dir"]).exists():
            run_in_background(self.check_latest_worker, key, self.closed_event)

    def check_latest_worker(self, kind, closed_event):
        cfg = self.configs.get(kind)
        if not cfg:
            return
        try:
            if cfg.get("custom"):
                old_dir = cfg["dir"]
                latest_tag = get_custom_latest_tag_and_url(cfg)[0]
                new_cfg = get_proton_configs().get(kind)
                proton_dir = COMPATIBILITY_DIR / cfg["dir"]
                if new_cfg:
                    proton_dir = migrate_custom_latest_dir(old_dir, new_cfg["dir"])
                installed = get_custom_installed_version(proton_dir)
                has_update = not custom_version_matches(proton_dir, latest_tag)
            else:
                latest_tag = get_latest_tag_and_url(cfg["api"], cfg["archive_ext"])[0]
                installed = get_installed_version(COMPATIBILITY_DIR / cfg["dir"])
                has_update = normalize_version(installed) != normalize_version(latest_tag)
        except (ReleaseApiError, requests.RequestException, OSError) as e:
            print(f"Could not check {cfg['label']} for updates: {e}")
            return
        if has_update:
            idle_add_while_open(closed_event, self.show_latest_update, kind, installed, latest_tag)

    def show_latest_update(self, kind, installed, latest_tag):
        if kind not in self.latest_buttons or kind not in self.configs:
            return
        button, update_button = self.latest_buttons[kind]
        if button.download_cancel_event is None and (COMPATIBILITY_DIR / self.configs[kind]["dir"]).exists():
            update_button.set_tooltip_text(" → ".join(filter(None, (installed, latest_tag))))
            update_button.set_visible(True)

    def fetch_releases_worker(self, key, closed_event):
        if key not in self.configs:
            return
        try:
            if self.configs[key].get("custom"):
                releases = fetch_custom_releases(self.configs[key])
            else:
                releases = self.fetch_releases_from_url(VARIANTS[key], closed_event)
        except (ReleaseApiError, requests.RequestException) as e:
            idle_add_while_open(closed_event, self.on_releases_failed, key, e)
        else:
            idle_add_while_open(closed_event, self.on_releases_fetched, key, releases)

    def on_releases_failed(self, key, error):
        self.fetching_variants.discard(key)
        if key not in self.grids:
            return
        self.show_error(key, error, _("Could not load releases"), "list", retry=True)

    def on_releases_fetched(self, key, releases):
        self.fetching_variants.discard(key)
        if key not in self.grids:
            return
        self.fetched_variants.add(key)

        if self.configs[key].get("custom") and releases:
            old_dir = self.configs[key]["dir"]
            if remember_custom_release(key, releases[0]["tag_name"]):
                self.configs = get_proton_configs()
                cfg = self.configs.get(key)
                if cfg:
                    migrate_custom_latest_dir(old_dir, cfg["dir"])
                    self.variants[key] = self.build_custom_variant(cfg)
                    label = self.latest_labels.get(key)
                    if label is not None:
                        label.set_label(f"{cfg['label']} Latest")
                    self.refresh_source_tabs(self.tab_switcher.get_active_id())
                    buttons = self.latest_buttons.get(key)
                    if buttons:
                        button, _update_button = buttons
                        if getattr(button, "download_cancel_event", None) is None:
                            proton_dir = COMPATIBILITY_DIR / cfg["dir"]
                            self.set_button_label(button, _("Remove") if proton_dir.exists() else _("Download"))
                            if proton_dir.exists():
                                run_in_background(self.check_latest_worker, key, self.closed_event)

        grid = self.grids[key]
        variant = self.variants[key]

        # Drop the rows shown while loading, keeping the Latest row.
        while len(widget_children(grid)) > 2:
            grid.remove_row(1)

        paths = [self.get_installed_path(release["tag_name"], variant) for release in releases]
        installed_paths = {path for path in paths if path.exists()}
        installed = [release for release, path in zip(releases, paths) if path in installed_paths]
        available = [release for release, path in zip(releases, paths) if path not in installed_paths]

        for release in installed:
            self.add_release_to_grid(release, grid, variant, True)
        for path in self.find_installed(key):
            if path not in installed_paths:
                self.add_installed_row(grid, path)
        for release in available:
            self.add_release_to_grid(release, grid, variant, False)

        self.hide_status(key, "list")

    def fetch_releases_from_url(self, variant, closed_event):
        releases = []
        seen_tags = set()
        url = variant["api_url"]
        params = {"per_page": RELEASES_PER_PAGE}
        prefix = variant["tag_prefix"]

        while url and not closed_event.is_set():
            response = requests.get(url, params=params, headers=github_api_headers(url), timeout=30)
            raise_for_api_status(response.status_code, response.headers)

            for release in response.json():
                tag_name = release["tag_name"]
                if tag_name in seen_tags:
                    continue
                seen_tags.add(tag_name)

                if not tag_name.startswith(prefix):
                    continue

                if "min_version" in variant:
                    try:
                        version_str = tag_name.replace(prefix, "")
                        major, minor = map(int, version_str.split("-"))
                        if (major, minor) < variant["min_version"]:
                            continue
                    except Exception:
                        continue

                assets = release.get("assets", [])
                has_valid_asset = any(asset["name"].endswith(variant["archive_ext"]) for asset in assets)
                if not has_valid_asset:
                    continue

                releases.append(release)

            # Servers may return fewer releases per page than requested
            # (dawn.wine caps pages at 30), so follow the Link header.
            url = response.links.get("next", {}).get("url")
            params = None

        return releases

    def find_installed(self, key):
        prefixes = self.variants[key]["installed_prefixes"]
        latest_dirs = {cfg["dir"] for cfg in self.configs.values()}

        found = []
        for compat_dir in COMPATIBILITY_DIRS:
            if not compat_dir.is_dir():
                continue
            for folder in compat_dir.iterdir():
                if (folder.is_dir() and folder.name not in latest_dirs
                        and folder.name.lower().startswith(prefixes)):
                    found.append(folder)

        def natural_key(path):
            return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path.name)]

        return sorted(found, key=natural_key, reverse=True)

    def add_installed_row(self, grid, path):
        row_index = len(widget_children(grid)) // 2

        label = Gtk.Label(label=path.name, xalign=0)
        label.set_halign(Gtk.Align.START)
        label.set_hexpand(True)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        grid.attach(label, 0, row_index, 1, 1)

        button = Gtk.Button()
        self.set_button_label(button, _("Remove"))
        button.connect("clicked", self.on_installed_remove_clicked, grid, path)
        button.set_size_request(120, -1)
        grid.attach(button, 1, row_index, 1, 1)

    def on_installed_remove_clicked(self, button, grid, path):
        try:
            shutil.rmtree(path)
        except OSError as e:
            print(f"Error removing {path}: {e}")
            return
        _column, row, _width, _height = grid.query_child(button)
        grid.remove_row(row)

    def add_release_to_grid(self, release, grid, variant, is_installed):
        tag_name = release["tag_name"]
        display_tag_name = variant["tag_to_display"](tag_name)

        row_index = len(widget_children(grid)) // 2

        label = Gtk.Label(label=display_tag_name, xalign=0)
        label.set_halign(Gtk.Align.START)
        label.set_hexpand(True)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        grid.attach(label, 0, row_index, 1, 1)

        button = Gtk.Button()
        self.set_button_label(button, _("Remove") if is_installed else _("Download"))
        button.connect("clicked", self.on_button_clicked, release, variant)
        button.set_size_request(120, -1)
        button.download_cancel_event = None
        grid.attach(button, 1, row_index, 1, 1)

    def add_latest_row(self, kind):
        cfg = self.configs[kind]
        grid = self.grids[kind]
        proton_dir = COMPATIBILITY_DIR / cfg["dir"]

        label = Gtk.Label(label=f"{cfg['label']} Latest", xalign=0)
        label.set_halign(Gtk.Align.START)
        label.set_hexpand(True)
        label.set_ellipsize(Pango.EllipsizeMode.END)

        update_button = Gtk.Button(label=_("Update"))
        update_button.connect("clicked", lambda _button: self.download_latest(kind))
        update_button.set_visible(False)

        box = Gtk.Box(spacing=10)
        box.append(label)
        box.append(update_button)
        grid.attach(box, 0, 0, 1, 1)
        self.latest_labels[kind] = label

        button = Gtk.Button()
        self.set_button_label(button, _("Remove") if proton_dir.exists() else _("Download"))
        button.connect("clicked", self.on_latest_clicked, kind)
        button.set_size_request(120, -1)
        button.download_cancel_event = None
        grid.attach(button, 1, 0, 1, 1)

        self.latest_buttons[kind] = (button, update_button)

    def on_latest_clicked(self, button, kind):
        if button.download_cancel_event is not None:
            button.download_cancel_event.set()
            return

        proton_dir = COMPATIBILITY_DIR / self.configs[kind]["dir"]
        if proton_dir.exists():
            shutil.rmtree(proton_dir, ignore_errors=True)
            self.set_button_label(button, _("Download"))
            self.latest_buttons[kind][1].set_visible(False)
            return

        self.download_latest(kind)

    def download_latest(self, kind):
        button, update_button = self.latest_buttons[kind]
        update_button.set_visible(False)

        proton_dir = COMPATIBILITY_DIR / self.configs[kind]["dir"]
        closed_event = self.closed_event
        cancel_event = threading.Event()
        button.download_cancel_event = cancel_event

        self.hide_status(kind, "latest")
        self.set_button_label(button, _("Cancel"))
        set_button_progress(button, 0)

        def finish(updated):
            if kind not in self.latest_buttons:
                return
            clear_button_progress(button)
            button.download_cancel_event = None
            self.set_button_label(button, _("Remove") if proton_dir.exists() else _("Download"))
            update_button.set_visible(not updated and proton_dir.exists())

        def worker():
            updated = False
            last_pct = [-1]

            def _progress(frac):
                if cancel_event.is_set() or closed_event.is_set():
                    raise _DownloadCancelled()
                pct = int(frac * 100)
                if pct != last_pct[0]:
                    last_pct[0] = pct
                    idle_add_while_open(closed_event, set_button_progress, button, frac)

            try:
                ensure_latest(kind, _progress)
                updated = True
            except _DownloadCancelled:
                pass
            except Exception as e:
                idle_add_while_open(closed_event, self.show_error, kind, e, _("Download failed"), "latest")
            idle_add_while_open(closed_event, finish, updated)

        run_in_background(worker)

    def get_installed_path(self, tag_name, variant):
        if variant.get("custom"):
            name = custom_install_name({"slug": variant["slug"]}, tag_name)
            for compat_dir in COMPATIBILITY_DIRS:
                p = compat_dir / name
                if p.exists():
                    return p
            return COMPATIBILITY_DIR / name

        display_name = variant["tag_to_display"](tag_name)

        for compat_dir in COMPATIBILITY_DIRS:
            for name in (tag_name, display_name):
                p = compat_dir / name
                if p.exists():
                    return p

        pattern = re.compile(f"(?:{re.escape(tag_name)}|{re.escape(display_name)})(?!\\d)", re.IGNORECASE)
        for compat_dir in COMPATIBILITY_DIRS:
            if not compat_dir.exists():
                continue
            for folder in compat_dir.iterdir():
                if not folder.is_dir():
                    continue
                if pattern.search(folder.name):
                    return folder

        return COMPATIBILITY_DIR / display_name

    def set_button_label(self, button, label):
        button.set_label(label)
        if label == _("Remove"):
            button.add_css_class("destructive-action")
        else:
            button.remove_css_class("destructive-action")

    def on_button_clicked(self, widget, release, variant):
        if widget.download_cancel_event is not None:
            widget.download_cancel_event.set()
            return

        tag_name = release["tag_name"]
        version_path = self.get_installed_path(tag_name, variant)

        if version_path.exists():
            self.on_remove_clicked(widget, release, variant)
        else:
            self.on_download_clicked(widget, release, variant)

    def on_download_clicked(self, widget, release, variant):
        selected_asset = select_asset(release["assets"], variant["archive_ext"])

        if selected_asset:
            self.download_and_extract(
                selected_asset["browser_download_url"],
                selected_asset["name"],
                release["tag_name"],
                widget,
                variant,
            )
        else:
            print(release['tag_name'])

    def download_and_extract(self, url, filename, tag_name, button, variant):
        closed_event = self.closed_event
        cancel_event = threading.Event()
        button.download_cancel_event = cancel_event

        self.set_button_label(button, _("Cancel"))
        set_button_progress(button, 0)

        def finish(new_label):
            clear_button_progress(button)
            button.download_cancel_event = None
            self.set_button_label(button, new_label)

        def worker():
            tmp_dir = None
            target = None
            try:
                COMPATIBILITY_DIR.mkdir(parents=True, exist_ok=True)

                response = requests.get(url, stream=True, timeout=30)
                response.raise_for_status()
                total_size = int(response.headers.get("content-length", 0))

                last_pct = [-1]

                def _progress(frac):
                    if cancel_event.is_set() or closed_event.is_set():
                        raise _DownloadCancelled()
                    pct = int(frac * 100)
                    if pct != last_pct[0]:
                        last_pct[0] = pct
                        idle_add_while_open(closed_event, set_button_progress, button, frac)

                stream = StreamProgress(response.raw, total_size, _progress)

                with tarfile.open(fileobj=stream, mode=get_tar_mode(filename)) as tar:
                    if variant.get("custom"):
                        tmp_dir = Path(tempfile.mkdtemp(prefix="__proton_tmp__", dir=COMPATIBILITY_DIR))
                        tar.extractall(path=tmp_dir, filter="tar")
                        extracted = next(tmp_dir.iterdir())
                        target = COMPATIBILITY_DIR / custom_install_name({"slug": variant["slug"]}, tag_name)
                        if target.exists():
                            shutil.rmtree(target)
                        extracted.rename(target)
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                        tmp_dir = None
                        rewrite_compatibilitytool_vdf(target, target.name)
                    else:
                        tar.extractall(path=COMPATIBILITY_DIR, filter="fully_trusted")

                idle_add_while_open(closed_event, finish, _("Remove"))

            except _DownloadCancelled:
                if tmp_dir and tmp_dir.exists():
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                if variant.get("custom"):
                    if target and target.exists():
                        shutil.rmtree(target, ignore_errors=True)
                else:
                    version_path = self.get_installed_path(tag_name, variant)
                    if version_path.exists():
                        shutil.rmtree(version_path, ignore_errors=True)
                idle_add_while_open(closed_event, finish, _("Download"))

            except Exception as e:
                if tmp_dir and tmp_dir.exists():
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                if variant.get("custom") and target and target.exists():
                    shutil.rmtree(target, ignore_errors=True)
                print(f"Error during download/extraction: {e}")
                idle_add_while_open(closed_event, finish, _("Download"))

        run_in_background(worker)

    def on_remove_clicked(self, widget, release, variant):
        tag_name = release["tag_name"]
        version_path = self.get_installed_path(tag_name, variant)
        if version_path.exists():
            try:
                shutil.rmtree(version_path)
                self.set_button_label(widget, _("Download"))
            except Exception:
                pass
