import os
import shutil
import threading
import warnings
import gi

warnings.filterwarnings('ignore', category=DeprecationWarning)

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, GLib, Gio, Gdk, GObject
from faugus.language_config import *
from faugus.utils import ListScroll, style_list, mark_invalid_widget, on_entry_changed, on_entry_query_tooltip, load_compact_time_spin_css, new_file_chooser, destroy_and_release, set_file_chooser_start_folder, build_bottom_button_box, expand_path, run_in_background, idle_add_while_open, add_css_once, show_message_dialog, widget_children, set_button_progress, clear_button_progress


from faugus.backup_daemon import (
    load_config,
    save_config,
    load_json_file,
    save_json_file,
    get_dir_inode_map,
    get_dir_size,
    get_settings_size_bytes,
    get_free_space_bytes,
    format_size,
    list_installed_protons,
    list_game_prefixes_with_shortcuts,
    list_faugus_shortcut_files,
    resolve_excluded_ids,
    run_backup_with_notification,
    send_desktop_notification,
    is_backup_running,
    request_backup_cancel,
    setup_autostart,
    unique_backup_path,
    suppress_immediate_auto_backup,
    _copy_dir_including,
    faugus_roots,
    filter_selected_games,
    image_basenames,
)

_ = setup_gettext('faugus-launcher')


class TimeField(Gtk.Box):
    __gtype_name__ = "FaugusTimeField"


TimeField.set_css_name("entry")


def enable_cursor_cell_highlight(treeview):
    def get_highlight_rgba(tv):
        found, rgba = tv.get_style_context().lookup_color("theme_selected_bg_color")
        if not found:
            rgba = Gdk.RGBA()
            rgba.parse("#3584e4")
        return rgba

    toggle_entries = [
        (column, renderer)
        for column in treeview.get_columns()
        for renderer in column.get_cells()
        if isinstance(renderer, Gtk.CellRendererToggle)
    ]

    def data_func(col, cell, model, it, _data=None):
        tv = col.get_tree_view()
        cursor_path, cursor_column = tv.get_cursor()
        row_path = model.get_path(it)
        is_cursor = (
            tv.has_focus()
            and tv.get_root().get_focus_visible()
            and cursor_path is not None
            and cursor_path.to_string() == row_path.to_string()
            and cursor_column is col
        )
        cell.set_property("cell-background-set", is_cursor)
        if is_cursor:
            cell.set_property("cell-background-rgba", get_highlight_rgba(tv))

    for column, renderer in toggle_entries:
        column.set_cell_data_func(renderer, data_func)

    treeview.connect("cursor-changed", lambda tv: tv.queue_draw())

    def on_state_flags_changed(tv, _previous_flags):
        if tv.get_state_flags() & Gtk.StateFlags.ACTIVE:
            tv.unset_state_flags(Gtk.StateFlags.ACTIVE)
        tv.queue_draw()

    treeview.connect("state-flags-changed", on_state_flags_changed)


def load_header_focus_css():
    add_css_once(
        "header_focus_highlight",
        """
        button.header-focus-highlight:focus-visible {
            background-color: @theme_selected_bg_color;
            color: @theme_selected_fg_color;
        }
        treeview.view check {
            transition: none;
        }
        """,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )


def enable_header_focus_highlight(button):
    load_header_focus_css()
    focus_controller = Gtk.EventControllerFocus()
    focus_controller.connect("enter", lambda c: c.get_widget().add_css_class("header-focus-highlight"))
    focus_controller.connect("leave", lambda c: c.get_widget().remove_css_class("header-focus-highlight"))
    button.add_controller(focus_controller)


class _RowCapMixin:
    def release(self):
        for name, value in list(vars(self).items()):
            if isinstance(value, GObject.Object):
                delattr(self, name)

    def _max_height_for_rows(self, max_rows):
        _min, natural, _min_baseline, _natural_baseline = self.treeview.measure(Gtk.Orientation.VERTICAL, -1)
        row_count = max(1, len(self.items))
        visible_rows = min(max_rows, row_count)
        return max(1, int(natural * visible_rows / row_count))

    def _on_treeview_mapped(self, widget):
        GLib.idle_add(self._apply_row_cap)
        return False

    def _apply_row_cap(self):
        self.scrolled_window.set_max_content_height(self._max_height_for_rows(10))
        self._align_toggle_cells()
        return False

    def _align_toggle_cells(self):
        for column in self.treeview.get_columns():
            check = column.get_widget()
            if not isinstance(check, Gtk.CheckButton):
                continue
            found, bounds = check.get_first_child().compute_bounds(self.treeview)
            if found:
                offset = bounds.get_x() - self.treeview.get_cell_area(Gtk.TreePath.new_first(), column).x
                column.get_cells()[0].set_property("xpad", max(0, round(offset)))
        self.treeview.queue_resize()

    def cancel(self):
        self.cancelled = True

    def _compute_sizes(self, size_lookup):
        for item in self.items:
            gameid = item["gameid"]
            inode_map = size_lookup(item["path"], lambda: self.cancelled)
            if self.cancelled:
                return
            self.inode_maps[gameid] = inode_map
            size_bytes = sum(inode_map.values())
            self.sizes[gameid] = size_bytes
            GLib.idle_add(self._apply_size, gameid, size_bytes)


class PrefixSelectionList(_RowCapMixin):
    def __init__(self, items, size_lookup=None, title_column_label=None, path_column_label=None):
        self.items = items
        self.cancelled = False
        self.sizes = {}
        self.inode_maps = {}
        self.total_size_bytes = 0
        self.on_total_changed = None

        self.liststore = Gtk.ListStore(bool, str, str, str, str)
        for item in items:
            self.liststore.append([False, item["title"], item["path"], _("Calculating..."), item["gameid"]])

        self.treeview = Gtk.TreeView(model=self.liststore)
        self.treeview.set_headers_visible(True)
        self.treeview.get_selection().set_mode(Gtk.SelectionMode.NONE)

        self.checkbox_select_all = Gtk.CheckButton()
        self.checkbox_select_all.set_can_target(False)
        self._select_all_handler = self.checkbox_select_all.connect("toggled", self.on_select_all_toggled)

        toggle_renderer = Gtk.CellRendererToggle()
        toggle_renderer.set_property("xalign", 0.0)
        toggle_renderer.set_property("xpad", 4)
        toggle_renderer.connect("toggled", self.on_toggled)
        column_toggle = Gtk.TreeViewColumn("", toggle_renderer, active=0)
        column_toggle.set_widget(self.checkbox_select_all)
        column_toggle.set_clickable(True)
        column_toggle.connect("clicked", self._on_select_all_header_clicked)
        self.treeview.append_column(column_toggle)
        enable_header_focus_highlight(column_toggle.get_button())

        title_renderer = Gtk.CellRendererText()
        column_title = Gtk.TreeViewColumn(title_column_label or _("Game"), title_renderer, text=1)
        column_title.set_expand(True)
        self.treeview.append_column(column_title)

        path_renderer = Gtk.CellRendererText()
        column_path = Gtk.TreeViewColumn(path_column_label or _("Prefix"), path_renderer, text=2)
        column_path.set_expand(True)
        self.treeview.append_column(column_path)

        size_renderer = Gtk.CellRendererText()
        column_size = Gtk.TreeViewColumn(_("Size"), size_renderer, text=3)
        self.treeview.append_column(column_size)

        enable_cursor_cell_highlight(self.treeview)

        self.scrolled_window = ListScroll()
        self.scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled_window.set_propagate_natural_height(True)
        self.scrolled_window.set_child(self.treeview)
        style_list(self.scrolled_window)
        self.treeview.connect("map", self._on_treeview_mapped)

        self.label_total_size = Gtk.Label(label="{} {}".format(_("Total:"), format_size(0)))
        self.label_total_size.set_halign(Gtk.Align.END)
        self.label_total_size.set_hexpand(True)

        self.box_footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.box_footer.append(self.label_total_size)

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.box.append(self.scrolled_window)
        self.box.append(self.box_footer)

        if size_lookup is None:
            for item in items:
                gameid = item["gameid"]
                self.sizes[gameid] = item.get("size_bytes", 0)
                self.inode_maps[gameid] = {("no-inode-info", gameid): self.sizes[gameid]}
            self.refresh_size_column()
        else:
            run_in_background(self._compute_sizes, size_lookup)

    def _apply_size(self, gameid, size_bytes):
        if self.cancelled:
            return False
        for row in self.liststore:
            if row[4] == gameid:
                row[3] = format_size(size_bytes)
                break
        self.update_total_size()
        return False

    def refresh_size_column(self):
        for row in self.liststore:
            row[3] = format_size(self.sizes.get(row[4], 0))
        self.update_total_size()

    def on_toggled(self, renderer, path):
        it = self.liststore.get_iter(path)
        current = self.liststore.get_value(it, 0)
        self.liststore.set_value(it, 0, not current)
        self.sync_select_all_checkbox()
        self.update_total_size()

    def _on_select_all_header_clicked(self, column):
        self.checkbox_select_all.set_active(not self.checkbox_select_all.get_active())

    def on_select_all_toggled(self, widget):
        value = widget.get_active()
        for row in self.liststore:
            row[0] = value
        self.update_total_size()

    def sync_select_all_checkbox(self):
        all_selected = len(self.liststore) > 0 and all(row[0] for row in self.liststore)
        with self.checkbox_select_all.handler_block(self._select_all_handler):
            self.checkbox_select_all.set_active(all_selected)

    def update_total_size(self):
        combined = {}
        for row in self.liststore:
            if row[0]:
                combined.update(self.inode_maps.get(row[4], {}))
        total = sum(combined.values())
        self.total_size_bytes = total
        self.label_total_size.set_text("{} {}".format(_("Total:"), format_size(total)))
        if self.on_total_changed:
            self.on_total_changed()

    def get_selected(self):
        selected_ids = {row[4] for row in self.liststore if row[0]}
        return [item for item in self.items if item["gameid"] in selected_ids]

    def set_sensitive(self, sensitive):
        self.scrolled_window.set_sensitive(sensitive)
        self.checkbox_select_all.set_sensitive(sensitive)
        self.label_total_size.set_sensitive(sensitive)


class PrefixShortcutList(_RowCapMixin):
    COL_GAME_ACTIVE = 0
    COL_PREFIX_ACTIVE = 1
    COL_SHORTCUT_ACTIVE = 2
    COL_HAS_SHORTCUT = 3
    COL_HAS_PREFIX = 4
    COL_TITLE = 5
    COL_PATH = 6
    COL_SIZE_TEXT = 7
    COL_GAMEID = 8

    def __init__(self, items, size_lookup=None):
        self.items = items
        self.cancelled = False
        self.sizes = {}
        self.inode_maps = {}
        self.shortcut_files = {item["gameid"]: item.get("shortcut_files", []) for item in items}
        self.total_size_bytes = 0
        self.on_total_changed = None

        self.liststore = Gtk.ListStore(bool, bool, bool, bool, bool, str, str, str, str)
        any_has_prefix = False
        any_has_shortcut = False
        for item in items:
            has_shortcut = bool(item.get("shortcut_files"))
            has_prefix = item["has_prefix"]
            any_has_prefix = any_has_prefix or has_prefix
            any_has_shortcut = any_has_shortcut or has_shortcut
            self.liststore.append([False, False, False, has_shortcut, has_prefix, item["title"], item["path"], _("Calculating..."), item["gameid"]])

        self.treeview = Gtk.TreeView(model=self.liststore)
        self.treeview.set_headers_visible(True)
        self.treeview.get_selection().set_mode(Gtk.SelectionMode.NONE)

        self.checkbox_game_all = Gtk.CheckButton()
        self.checkbox_game_all.set_can_target(False)
        self._game_all_handler = self.checkbox_game_all.connect("toggled", self.on_game_all_toggled)
        game_renderer = Gtk.CellRendererToggle()
        game_renderer.set_property("xalign", 0.0)
        game_renderer.set_property("xpad", 4)
        game_renderer.connect("toggled", self.on_game_toggled)
        column_game_toggle = Gtk.TreeViewColumn("", game_renderer, active=self.COL_GAME_ACTIVE)
        column_game_toggle.set_widget(self.checkbox_game_all)
        column_game_toggle.set_clickable(True)
        column_game_toggle.connect("clicked", self._on_game_header_clicked)
        self.treeview.append_column(column_game_toggle)
        enable_header_focus_highlight(column_game_toggle.get_button())

        title_renderer = Gtk.CellRendererText()
        column_title = Gtk.TreeViewColumn(_("Game/App"), title_renderer, text=self.COL_TITLE)
        column_title.set_expand(True)
        self.treeview.append_column(column_title)

        self.checkbox_prefix_all = Gtk.CheckButton()
        self.checkbox_prefix_all.set_can_target(False)
        self._prefix_all_handler = self.checkbox_prefix_all.connect("toggled", self.on_prefix_all_toggled)
        self.checkbox_prefix_all.set_sensitive(any_has_prefix)
        prefix_renderer = Gtk.CellRendererToggle()
        prefix_renderer.set_property("xalign", 0.0)
        prefix_renderer.set_property("xpad", 4)
        prefix_renderer.connect("toggled", self.on_prefix_toggled)
        column_prefix_toggle = Gtk.TreeViewColumn(
            "", prefix_renderer, active=self.COL_PREFIX_ACTIVE, visible=self.COL_HAS_PREFIX, activatable=self.COL_HAS_PREFIX)
        column_prefix_toggle.set_widget(self.checkbox_prefix_all)
        column_prefix_toggle.set_clickable(True)
        column_prefix_toggle.connect("clicked", self._on_prefix_header_clicked)
        self.treeview.append_column(column_prefix_toggle)
        enable_header_focus_highlight(column_prefix_toggle.get_button())

        path_renderer = Gtk.CellRendererText()
        column_path = Gtk.TreeViewColumn(_("Prefix"), path_renderer, text=self.COL_PATH)
        column_path.set_expand(True)
        self.treeview.append_column(column_path)

        self.checkbox_shortcut_all = Gtk.CheckButton()
        self.checkbox_shortcut_all.set_can_target(False)
        self._shortcut_all_handler = self.checkbox_shortcut_all.connect("toggled", self.on_shortcut_all_toggled)
        self.checkbox_shortcut_all.set_sensitive(any_has_shortcut)

        shortcut_renderer = Gtk.CellRendererToggle()
        shortcut_renderer.set_property("xalign", 0.0)
        shortcut_renderer.set_property("xpad", 4)
        shortcut_renderer.connect("toggled", self.on_shortcut_toggled)
        column_shortcut_toggle = Gtk.TreeViewColumn(
            "", shortcut_renderer, active=self.COL_SHORTCUT_ACTIVE, visible=self.COL_HAS_SHORTCUT, activatable=self.COL_HAS_SHORTCUT)
        column_shortcut_toggle.set_widget(self.checkbox_shortcut_all)
        column_shortcut_toggle.set_clickable(True)
        column_shortcut_toggle.connect("clicked", self._on_shortcut_header_clicked)
        self.treeview.append_column(column_shortcut_toggle)
        enable_header_focus_highlight(column_shortcut_toggle.get_button())

        column_shortcut = Gtk.TreeViewColumn(_("Shortcuts"), Gtk.CellRendererText())
        self.treeview.append_column(column_shortcut)

        size_renderer = Gtk.CellRendererText()
        column_size = Gtk.TreeViewColumn(_("Size"), size_renderer, text=self.COL_SIZE_TEXT)
        self.treeview.append_column(column_size)

        enable_cursor_cell_highlight(self.treeview)

        self.scrolled_window = ListScroll()
        self.scrolled_window.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scrolled_window.set_propagate_natural_height(True)
        self.scrolled_window.set_child(self.treeview)
        style_list(self.scrolled_window)
        self.treeview.connect("map", self._on_treeview_mapped)

        self.label_total_size = Gtk.Label(label="{} {}".format(_("Total:"), format_size(0)))
        self.label_total_size.set_halign(Gtk.Align.END)
        self.label_total_size.set_hexpand(True)

        self.box_footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.box_footer.append(self.label_total_size)

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.box.append(self.scrolled_window)
        self.box.append(self.box_footer)

        if size_lookup is None:
            for item in items:
                gameid = item["gameid"]
                self.sizes[gameid] = item.get("size_bytes", 0)
                self.inode_maps[gameid] = {("no-inode-info", gameid): self.sizes[gameid]}
            self.refresh_size_column()
        else:
            run_in_background(self._compute_sizes, size_lookup)

    def _apply_size(self, gameid, size_bytes):
        if self.cancelled:
            return False
        for row in self.liststore:
            if row[self.COL_GAMEID] == gameid:
                row[self.COL_SIZE_TEXT] = format_size(size_bytes)
                break
        self.update_total_size()
        return False

    def refresh_size_column(self):
        for row in self.liststore:
            row[self.COL_SIZE_TEXT] = format_size(self.sizes.get(row[self.COL_GAMEID], 0))
        self.update_total_size()

    def _on_game_header_clicked(self, column):
        self.checkbox_game_all.set_active(not self.checkbox_game_all.get_active())

    def _on_prefix_header_clicked(self, column):
        if not self.checkbox_prefix_all.get_sensitive():
            return
        self.checkbox_prefix_all.set_active(not self.checkbox_prefix_all.get_active())

    def _on_shortcut_header_clicked(self, column):
        if not self.checkbox_shortcut_all.get_sensitive():
            return
        self.checkbox_shortcut_all.set_active(not self.checkbox_shortcut_all.get_active())

    def on_game_toggled(self, renderer, path):
        it = self.liststore.get_iter(path)
        value = not self.liststore.get_value(it, self.COL_GAME_ACTIVE)
        has_shortcut = self.liststore.get_value(it, self.COL_HAS_SHORTCUT)
        has_prefix = self.liststore.get_value(it, self.COL_HAS_PREFIX)
        self.liststore.set_value(it, self.COL_GAME_ACTIVE, value)
        self.liststore.set_value(it, self.COL_PREFIX_ACTIVE, value and has_prefix)
        self.liststore.set_value(it, self.COL_SHORTCUT_ACTIVE, value and has_shortcut)
        self.sync_game_all_checkbox()
        self.sync_prefix_all_checkbox()
        self.sync_shortcut_all_checkbox()
        self.update_total_size()

    def on_prefix_toggled(self, renderer, path):
        it = self.liststore.get_iter(path)
        if not self.liststore.get_value(it, self.COL_HAS_PREFIX):
            return
        current = self.liststore.get_value(it, self.COL_PREFIX_ACTIVE)
        self.liststore.set_value(it, self.COL_PREFIX_ACTIVE, not current)
        self.sync_prefix_all_checkbox()
        self.update_total_size()

    def on_shortcut_toggled(self, renderer, path):
        it = self.liststore.get_iter(path)
        if not self.liststore.get_value(it, self.COL_HAS_SHORTCUT):
            return
        current = self.liststore.get_value(it, self.COL_SHORTCUT_ACTIVE)
        self.liststore.set_value(it, self.COL_SHORTCUT_ACTIVE, not current)
        self.sync_shortcut_all_checkbox()

    def on_game_all_toggled(self, widget):
        value = widget.get_active()
        it = self.liststore.get_iter_first()
        while it is not None:
            has_shortcut = self.liststore.get_value(it, self.COL_HAS_SHORTCUT)
            has_prefix = self.liststore.get_value(it, self.COL_HAS_PREFIX)
            self.liststore.set_value(it, self.COL_GAME_ACTIVE, value)
            self.liststore.set_value(it, self.COL_PREFIX_ACTIVE, value and has_prefix)
            self.liststore.set_value(it, self.COL_SHORTCUT_ACTIVE, value and has_shortcut)
            it = self.liststore.iter_next(it)
        self.sync_prefix_all_checkbox()
        self.sync_shortcut_all_checkbox()
        self.update_total_size()

    def on_prefix_all_toggled(self, widget):
        value = widget.get_active()
        for row in self.liststore:
            if row[self.COL_HAS_PREFIX]:
                row[self.COL_PREFIX_ACTIVE] = value
        self.update_total_size()

    def on_shortcut_all_toggled(self, widget):
        value = widget.get_active()
        for row in self.liststore:
            if row[self.COL_HAS_SHORTCUT]:
                row[self.COL_SHORTCUT_ACTIVE] = value

    def sync_game_all_checkbox(self):
        all_selected = len(self.liststore) > 0 and all(row[self.COL_GAME_ACTIVE] for row in self.liststore)
        with self.checkbox_game_all.handler_block(self._game_all_handler):
            self.checkbox_game_all.set_active(all_selected)

    def sync_prefix_all_checkbox(self):
        eligible = [row for row in self.liststore if row[self.COL_HAS_PREFIX]]
        all_selected = len(eligible) > 0 and all(row[self.COL_PREFIX_ACTIVE] for row in eligible)
        with self.checkbox_prefix_all.handler_block(self._prefix_all_handler):
            self.checkbox_prefix_all.set_active(all_selected)

    def sync_shortcut_all_checkbox(self):
        eligible = [row for row in self.liststore if row[self.COL_HAS_SHORTCUT]]
        all_selected = len(eligible) > 0 and all(row[self.COL_SHORTCUT_ACTIVE] for row in eligible)
        with self.checkbox_shortcut_all.handler_block(self._shortcut_all_handler):
            self.checkbox_shortcut_all.set_active(all_selected)

    def update_total_size(self):
        combined = {}
        for row in self.liststore:
            if row[self.COL_PREFIX_ACTIVE]:
                combined.update(self.inode_maps.get(row[self.COL_GAMEID], {}))
        total = sum(combined.values())
        self.total_size_bytes = total
        self.label_total_size.set_text("{} {}".format(_("Total:"), format_size(total)))
        if self.on_total_changed:
            self.on_total_changed()

    def get_selected_games(self):
        return [row[self.COL_GAMEID] for row in self.liststore if row[self.COL_GAME_ACTIVE]]

    def get_selected_prefixes(self):
        selected_ids = {row[self.COL_GAMEID] for row in self.liststore if row[self.COL_PREFIX_ACTIVE] and row[self.COL_HAS_PREFIX]}
        return [item for item in self.items if item["gameid"] in selected_ids]

    def get_selected_shortcuts(self):
        selected_ids = {row[self.COL_GAMEID] for row in self.liststore if row[self.COL_SHORTCUT_ACTIVE] and row[self.COL_HAS_SHORTCUT]}
        result = []
        for item in self.items:
            if item["gameid"] in selected_ids:
                result.append({
                    "gameid": item["gameid"],
                    "title": item["title"],
                    "files": self.shortcut_files.get(item["gameid"], []),
                })
        return result


def show_backup_progress(window, fraction):
    window.manual_backup_progress = fraction
    for page in window.pages:
        if isinstance(page, BackupWindow) and page.backup_active:
            set_button_progress(page.button_backup_now, fraction)
    return False


class BackupWindow(Gtk.Box):
    def __init__(self, parent):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.parent = parent
        self.closed_event = threading.Event()

        self.backup_active = False
        self.backup_running_poll_id = GLib.timeout_add(1000, self._poll_backup_running)

        self.config = load_config()

        self.root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self.root_box)

        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.main_box.set_margin_top(10)
        self.main_box.set_margin_bottom(20)
        self.main_box.set_margin_start(20)
        self.main_box.set_margin_end(20)
        self.root_box.append(self.main_box)

        self.box_columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20, homogeneous=True)
        self.main_box.append(self.box_columns)

        self.box_column_dest = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.box_columns.append(self.box_column_dest)

        self.box_column_auto = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.box_columns.append(self.box_column_auto)

        self.box_column_action = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.box_columns.append(self.box_column_action)

        self.prefix_items = list_game_prefixes_with_shortcuts()
        self.prefix_list = PrefixShortcutList(self.prefix_items, size_lookup=get_dir_inode_map)
        self.main_box.append(self.prefix_list.box)

        self.proton_items = list_installed_protons()
        self.proton_list = PrefixSelectionList(
            self.proton_items, size_lookup=get_dir_inode_map,
            title_column_label=_("Proton"), path_column_label=_("Path"))
        self.main_box.append(self.proton_list.box)

        prefix_gameids = {item["gameid"] for item in self.prefix_items}
        shortcut_gameids = {item["gameid"] for item in self.prefix_items if item.get("shortcut_files")}
        excluded_game_ids = set(self.config.get('backup-excluded-game-ids', []) or [])
        excluded_prefix_ids = resolve_excluded_ids(
            self.config, 'backup-excluded-prefix-ids', 'backup-prefix-ids', prefix_gameids)
        excluded_shortcut_ids = resolve_excluded_ids(
            self.config, 'backup-excluded-shortcut-ids', 'backup-shortcut-ids', shortcut_gameids)

        pl = self.prefix_list
        it = pl.liststore.get_iter_first()
        while it is not None:
            gameid = pl.liststore.get_value(it, pl.COL_GAMEID)
            has_shortcut = pl.liststore.get_value(it, pl.COL_HAS_SHORTCUT)
            has_prefix = pl.liststore.get_value(it, pl.COL_HAS_PREFIX)
            pl.liststore.set_value(it, pl.COL_GAME_ACTIVE, gameid not in excluded_game_ids)
            pl.liststore.set_value(it, pl.COL_PREFIX_ACTIVE, has_prefix and gameid not in excluded_prefix_ids)
            pl.liststore.set_value(it, pl.COL_SHORTCUT_ACTIVE, has_shortcut and gameid not in excluded_shortcut_ids)
            it = pl.liststore.iter_next(it)
        self.prefix_list.sync_game_all_checkbox()
        self.prefix_list.sync_prefix_all_checkbox()
        self.prefix_list.sync_shortcut_all_checkbox()
        self.prefix_list.update_total_size()

        saved_proton_ids = set(self.config.get('backup-proton-ids', []) or [])
        if saved_proton_ids:
            for row in self.proton_list.liststore:
                if row[4] in saved_proton_ids:
                    row[0] = True
            self.proton_list.sync_select_all_checkbox()
            self.proton_list.update_total_size()

        self.label_backup_destination = Gtk.Label(label=_("Backup Destination"))
        self.label_backup_destination.set_halign(Gtk.Align.START)
        self.box_column_dest.append(self.label_backup_destination)

        dest_dir = self.config.get('backup-dest-dir', '')
        if not dest_dir:
            dest_dir = PathManager.user_home('Faugus Backup')

        self.box_dest = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.entry_dest = Gtk.Entry()
        self.entry_dest.connect("changed", on_entry_changed)
        self.entry_dest.set_text(dest_dir)
        self.entry_dest.set_hexpand(True)
        self.entry_dest.set_tooltip_text(_("Backup destination path"))
        self.entry_dest.set_has_tooltip(True)
        self.entry_dest.connect("query-tooltip", on_entry_query_tooltip)
        self.button_browse = Gtk.Button()
        self.button_browse.set_child(Gtk.Image.new_from_icon_name("faugus-find-symbolic"))
        self.button_browse.connect("clicked", self.on_browse_clicked)
        self.button_browse.set_size_request(50, -1)
        self.box_dest.append(self.entry_dest)
        self.box_dest.append(self.button_browse)
        self.box_column_dest.append(self.box_dest)

        last_date = self.config.get('backup-last-date')
        if not last_date or not last_date.strip():
            last_date = _("No backup yet")
        self.label_last_backup = Gtk.Label(label="{} {}".format(_("Last backup:"), last_date))
        self.label_last_backup.set_halign(Gtk.Align.START)
        self.box_column_action.append(self.label_last_backup)

        self.button_backup_now = Gtk.Button(label=_("Backup now"))
        self.button_backup_now.connect("clicked", self.on_backup_now_clicked)
        self.box_column_action.append(self.button_backup_now)

        self.settings_size_bytes = 0
        self.prefix_list.on_total_changed = self.update_backup_button_label
        self.proton_list.on_total_changed = self.update_backup_button_label
        self.update_backup_button_label()
        run_in_background(self._compute_settings_size)

        self.box_switch = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.label_automatic_backup = Gtk.Label(label=_("Automatic Backup"))
        self.label_automatic_backup.set_halign(Gtk.Align.START)
        self.box_switch.append(self.label_automatic_backup)
        self.box_column_auto.append(self.box_switch)

        self.backup_weekday_choices = [
            ("Monday", _("Monday")),
            ("Tuesday", _("Tuesday")),
            ("Wednesday", _("Wednesday")),
            ("Thursday", _("Thursday")),
            ("Friday", _("Friday")),
            ("Saturday", _("Saturday")),
            ("Sunday", _("Sunday")),
        ]
        self.backup_frequency = 'daily'
        self.backup_target_day = 0

        self.backupfreq_actions = Gio.SimpleActionGroup()

        self.action_backup_frequency = Gio.SimpleAction.new_stateful(
            "frequency", GLib.VariantType.new("s"), GLib.Variant.new_string(self.backup_frequency))
        self.action_backup_frequency.connect("activate", self.on_backup_frequency_action)
        self.backupfreq_actions.add_action(self.action_backup_frequency)

        self.action_backup_weekday = Gio.SimpleAction.new_stateful(
            "weekday", GLib.VariantType.new("s"), GLib.Variant.new_string(self.backup_weekday_choices[0][0]))
        self.action_backup_weekday.connect("activate", self.on_backup_weekday_action)
        self.backupfreq_actions.add_action(self.action_backup_weekday)

        self.insert_action_group("backupfreq", self.backupfreq_actions)

        self.box_time = TimeField(orientation=Gtk.Orientation.HORIZONTAL)
        self.box_time.add_css_class("time-field")

        def format_two_digits(spin):
            spin.set_text(f"{int(spin.get_value()):02d}")
            return True

        def make_time_spin(upper, page_increment):
            adjustment = Gtk.Adjustment(value=0, lower=0, upper=upper, step_increment=1, page_increment=page_increment, page_size=0)
            spin = Gtk.SpinButton(adjustment=adjustment, numeric=True)
            spin.set_wrap(True)
            spin.set_width_chars(2)
            spin.set_max_width_chars(2)
            spin.get_delegate().set_max_length(2)
            spin.add_css_class("compact-time-spin")
            spin.set_alignment(0.5)
            for child in widget_children(spin):
                if isinstance(child, Gtk.Button):
                    child.set_visible(False)
            spin.connect("output", format_two_digits)
            return spin

        load_compact_time_spin_css()

        self.spin_hour = make_time_spin(23, 1)
        self.spin_minute = make_time_spin(59, 5)

        self.box_time.append(self.spin_hour)
        self.box_time.append(Gtk.Label(label=":"))
        self.box_time.append(self.spin_minute)

        self.button_backup_frequency = Gtk.MenuButton()
        self.button_backup_frequency.set_hexpand(True)
        self.label_backup_frequency = Gtk.Label()
        self.button_backup_frequency.set_child(self.label_backup_frequency)

        self.box_freq_time = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.box_freq_time.append(self.button_backup_frequency)
        self.box_freq_time.append(self.box_time)
        self.box_column_auto.append(self.box_freq_time)

        self.monthday_grid = Gtk.Grid()
        self.monthday_grid.set_row_spacing(2)
        self.monthday_grid.set_column_spacing(2)
        self.monthday_grid.set_column_homogeneous(True)
        self.monthday_grid.set_margin_start(6)
        self.monthday_grid.set_margin_end(6)
        self.monthday_grid.set_margin_top(6)
        self.monthday_grid.set_margin_bottom(6)
        self.monthday_buttons = {}
        for day in range(1, 32):
            button = Gtk.Button(label=str(day))
            button.set_hexpand(True)
            button.connect("clicked", self.on_monthday_button_clicked, day)
            self.monthday_buttons[day] = button
            row, col = divmod(day - 1, 7)
            self.monthday_grid.attach(button, col, row, 1, 1)

        target_time = self.config.get('backup-target-time', '00:00')
        try:
            hour_val, minute_val = target_time.split(":")
            self.spin_hour.set_value(int(hour_val))
            self.spin_minute.set_value(int(minute_val))
        except ValueError:
            pass

        self.button_cancel = Gtk.Button(label=_("Cancel"))
        self.button_cancel.set_hexpand(True)
        self.button_cancel.connect("clicked", self.on_cancel_clicked)

        self.button_ok = Gtk.Button(label=_("Ok"))
        self.button_ok.set_hexpand(True)
        self.button_ok.connect("clicked", self.on_ok_clicked)

        self.bottom_box = build_bottom_button_box(self.button_cancel, self.button_ok)

        self.root_box.append(self.bottom_box)

        auto_enabled = self.config.get('backup-auto-enabled', 'False') == 'True'
        freq_val = self.config.get('backup-frequency', 'daily')
        target_day = int(self.config.get('backup-target-day', '0'))
        if not auto_enabled:
            self.backup_frequency = 'disabled'
            self.backup_target_day = 0
        elif freq_val == 'weekly' and 0 <= target_day < 7:
            self.backup_frequency = 'weekly'
            self.backup_target_day = target_day
        elif freq_val == 'monthly' and 1 <= target_day <= 31:
            self.backup_frequency = 'monthly'
            self.backup_target_day = target_day
        else:
            self.backup_frequency = 'daily'
            self.backup_target_day = 0

        self.action_backup_frequency.set_state(GLib.Variant.new_string(self.backup_frequency))
        if self.backup_frequency == 'weekly':
            self.action_backup_weekday.set_state(
                GLib.Variant.new_string(self.backup_weekday_choices[self.backup_target_day][0]))

        self.button_backup_frequency.set_menu_model(self.build_backup_frequency_menu())
        self.button_backup_frequency.get_popover().add_child(self.monthday_grid, "monthdays")

        self.update_monthday_grid_selection()
        self.update_backup_frequency_label()

        self.update_ui_state()

        self.saved_settings = self.collect_settings()

    def build_backup_frequency_menu(self):
        menu = Gio.Menu()

        menu.append(_("Disabled"), "backupfreq.frequency::disabled")
        menu.append(_("Daily"), "backupfreq.frequency::daily")

        weekly_menu = Gio.Menu()
        for day_id, day_name in self.backup_weekday_choices:
            weekly_menu.append(day_name, f"backupfreq.weekday::{day_id}")
        menu.append_submenu(_("Weekly"), weekly_menu)

        monthly_menu = Gio.Menu()
        monthday_item = Gio.MenuItem.new()
        monthday_item.set_attribute_value("custom", GLib.Variant.new_string("monthdays"))
        monthly_menu.append_item(monthday_item)
        menu.append_submenu(_("Monthly"), monthly_menu)

        return menu

    def update_monthday_grid_selection(self):
        for day, button in self.monthday_buttons.items():
            is_current = self.backup_frequency == 'monthly' and self.backup_target_day == day
            if is_current:
                button.add_css_class("suggested-action")
            else:
                button.remove_css_class("suggested-action")

    def update_backup_frequency_label(self):
        if self.backup_frequency == 'weekly':
            day_name = self.backup_weekday_choices[self.backup_target_day][1]
            label = "{} ({})".format(_("Weekly"), day_name)
        elif self.backup_frequency == 'monthly':
            label = "{} ({} {})".format(_("Monthly"), _("Day"), self.backup_target_day)
        elif self.backup_frequency == 'disabled':
            label = _("Disabled")
        else:
            label = _("Daily")
        self.label_backup_frequency.set_text(label)

    def on_backup_frequency_action(self, action, param):
        action.set_state(param)
        self.backup_frequency = param.get_string()
        if self.backup_frequency != 'weekly':
            self.backup_target_day = 0
        self.update_backup_frequency_label()
        self.update_monthday_grid_selection()
        self.update_ui_state()

    def on_backup_weekday_action(self, action, param):
        action.set_state(param)
        day_id = param.get_string()
        day_ids = [entry[0] for entry in self.backup_weekday_choices]
        self.backup_frequency = 'weekly'
        self.backup_target_day = day_ids.index(day_id)
        self.action_backup_frequency.set_state(GLib.Variant.new_string('weekly'))
        self.update_backup_frequency_label()
        self.update_monthday_grid_selection()
        self.update_ui_state()

    def on_monthday_button_clicked(self, button, day):
        self.backup_frequency = 'monthly'
        self.backup_target_day = day
        self.action_backup_frequency.set_state(GLib.Variant.new_string('monthly'))
        self.update_backup_frequency_label()
        self.update_monthday_grid_selection()
        self.update_ui_state()
        popover = self.button_backup_frequency.get_popover()
        if popover:
            popover.popdown()

    def update_ui_state(self):
        is_active = self.backup_frequency != 'disabled'

        self.box_time.set_sensitive(is_active)

    def on_browse_clicked(self, widget):
        filechooser = new_file_chooser(
            self.parent,
            _("Select the backup destination"),
            Gtk.FileChooserAction.SELECT_FOLDER,
        )
        entry_value = self.entry_dest.get_text()
        set_file_chooser_start_folder(filechooser, "backup_destination", expand_path(entry_value) or None)

        def on_response(dialog, response):
            if response == Gtk.ResponseType.ACCEPT:
                self.entry_dest.set_text(dialog.get_file().get_path())
            destroy_and_release(dialog)

        filechooser.connect("response", on_response)
        filechooser.present()

    def current_selection(self):
        prefixes = self.prefix_list.get_selected_prefixes()
        shortcuts = self.prefix_list.get_selected_shortcuts()
        protons = self.proton_list.get_selected()
        games = self.prefix_list.get_selected_games()
        return prefixes, shortcuts, protons, games

    def _compute_settings_size(self):
        size = get_settings_size_bytes()
        GLib.idle_add(self._apply_settings_size, size)

    def _apply_settings_size(self, size):
        if getattr(self, "prefix_list", None) is None:
            return False
        self.settings_size_bytes = size
        self.update_backup_button_label()
        return False

    def total_backup_size_bytes(self):
        return self.settings_size_bytes + self.prefix_list.total_size_bytes + self.proton_list.total_size_bytes

    def update_backup_button_label(self):
        total = self.total_backup_size_bytes()
        self.button_backup_now.set_label("{} ({})".format(_("Backup now"), format_size(total)))

    def on_backup_now_clicked(self, widget):
        if self.backup_active:
            request_backup_cancel()
            self.button_backup_now.set_sensitive(False)
            self.button_backup_now.set_label(_("Cancelling..."))
            return

        if not self.entry_dest.get_text():
            mark_invalid_widget(self.entry_dest)
            return

        if self.collect_settings() == self.saved_settings:
            self.start_backup()
            return

        def on_save_confirmed(confirmed):
            if confirmed:
                self.save_settings()
            self.start_backup()

        show_message_dialog(
            _("Do you want to save the backup settings?"),
            parent=self.parent,
            confirm_label=_("Yes"),
            cancel_label=_("No"),
            callback=on_save_confirmed,
        )

    def start_backup(self):
        dest_dir = self.entry_dest.get_text()

        needed_bytes = self.total_backup_size_bytes()
        free_bytes = get_free_space_bytes(expand_path(dest_dir))
        if free_bytes is not None and needed_bytes > free_bytes:
            send_desktop_notification(
                "Faugus",
                _("Backup failed: not enough disk space ({} needed, {} available).").format(
                    format_size(needed_bytes), format_size(free_bytes)),
            )
            return

        dest_path = unique_backup_path(dest_dir)

        prefixes, shortcuts, protons, games = self.current_selection()

        self.backup_active = True
        self.button_backup_now.set_label(_("Cancel backup"))
        set_button_progress(self.button_backup_now, 0)

        config = self.config
        closed_event = self.closed_event
        window = self.parent
        window.manual_backup_progress = 0.0
        last_pct = -1

        def on_progress(fraction):
            nonlocal last_pct
            pct = int(fraction * 100)
            if pct != last_pct:
                last_pct = pct
                GLib.idle_add(show_backup_progress, window, pct / 100)

        def do_backup():
            try:
                new_date = run_backup_with_notification(dest_path, prefixes, shortcuts, protons, games, progress=on_progress, expected_bytes=needed_bytes)
                if new_date:
                    config['backup-last-date'] = new_date
                    save_config(config)
                idle_add_while_open(closed_event, self.on_backup_finished, new_date)
            except Exception:
                idle_add_while_open(closed_event, self.on_backup_finished, None)

        self.parent.manual_backup = run_in_background(do_backup)

    def on_backup_finished(self, new_date):
        self.backup_active = False
        clear_button_progress(self.button_backup_now)
        self.button_backup_now.set_sensitive(True)
        self.update_backup_button_label()
        if new_date:
            self.label_last_backup.set_text("{} {}".format(_("Last backup:"), new_date))
        return False

    def _poll_backup_running(self):
        running = is_backup_running()
        if running and not self.backup_active:
            self.backup_active = True
            self.button_backup_now.set_sensitive(True)
            self.button_backup_now.set_label(_("Cancel backup"))
            if self.parent.manual_backup_running():
                set_button_progress(self.button_backup_now, self.parent.manual_backup_progress)
        elif not running and self.backup_active:
            self.config = load_config()
            self.on_backup_finished(self.config.get('backup-last-date'))
        return True

    def close_dialog(self):
        self.closed_event.set()
        self.prefix_list.cancel()
        self.proton_list.cancel()
        if self.backup_running_poll_id is not None:
            GLib.source_remove(self.backup_running_poll_id)
            self.backup_running_poll_id = None
        self.insert_action_group("backupfreq", None)
        self.prefix_list.release()
        self.proton_list.release()
        self.parent.close_page(self)

    def cancel(self):
        self.close_dialog()

    def on_cancel_clicked(self, widget):
        self.close_dialog()

    def collect_settings(self):
        pl = self.prefix_list
        return {
            'backup-auto-enabled': str(self.backup_frequency != 'disabled'),
            'backup-frequency': self.backup_frequency,
            'backup-target-day': str(self.backup_target_day),
            'backup-target-time': f"{int(self.spin_hour.get_value()):02d}:{int(self.spin_minute.get_value()):02d}",
            'backup-dest-dir': self.entry_dest.get_text(),
            'backup-excluded-game-ids': [row[pl.COL_GAMEID] for row in pl.liststore if not row[pl.COL_GAME_ACTIVE]],
            'backup-excluded-prefix-ids': [row[pl.COL_GAMEID] for row in pl.liststore if not row[pl.COL_PREFIX_ACTIVE]],
            'backup-excluded-shortcut-ids': [row[pl.COL_GAMEID] for row in pl.liststore if row[pl.COL_HAS_SHORTCUT] and not row[pl.COL_SHORTCUT_ACTIVE]],
            'backup-proton-ids': [item["gameid"] for item in self.proton_list.get_selected()],
        }

    def save_settings(self):
        settings = self.collect_settings()
        self.config.update(settings)
        self.config.pop('backup-prefix-ids', None)
        self.config.pop('backup-shortcut-ids', None)
        save_config(self.config)
        setup_autostart(settings['backup-auto-enabled'] == 'True')
        self.saved_settings = settings

    def on_ok_clicked(self, widget):
        self.save_settings()
        self.close_dialog()


class RestoreWindow(Gtk.Box):
    def __init__(self, parent, on_restored):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.parent = parent
        self.on_restored = on_restored

        self.temp_dir = None
        self.is_closed = False

        self.root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self.root_box)

        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.main_box.set_margin_top(10)
        self.main_box.set_margin_bottom(20)
        self.main_box.set_margin_start(20)
        self.main_box.set_margin_end(20)
        self.root_box.append(self.main_box)

        self.progress_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.progress_box.set_margin_top(40)
        self.progress_box.set_margin_bottom(40)

        self.progress_label = Gtk.Label(label=_("Extracting backup..."))
        self.progress_box.append(self.progress_label)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_size_request(280, -1)
        self.progress_box.append(self.progress_bar)

        self.main_box.append(self.progress_box)
        self.progress_timer_id = GLib.timeout_add(100, self._pulse_progress)

        self.button_cancel = Gtk.Button(label=_("Cancel"))
        self.button_cancel.set_hexpand(True)
        self.button_cancel.connect("clicked", self.on_cancel_clicked)

        self.button_ok = Gtk.Button(label=_("Ok"))
        self.button_ok.set_hexpand(True)
        self.button_ok.connect("clicked", self.on_ok_clicked)
        self.button_ok.set_sensitive(False)

        self.bottom_box = build_bottom_button_box(self.button_cancel, self.button_ok)
        self.root_box.append(self.bottom_box)

    def _pulse_progress(self):
        self.progress_bar.pulse()
        return True

    def load_content(self, temp_dir, manifest):
        self.temp_dir = temp_dir

        manifest_games = manifest.get("games", [])
        manifest_shortcuts = manifest.get("shortcuts", [])
        manifest_prefixes = manifest.get("prefixes", [])
        manifest_protons = manifest.get("protons", [])

        shortcuts_by_gameid = {group["gameid"]: group for group in manifest_shortcuts}

        items = []
        seen_gameids = set()
        for entry in manifest_prefixes:
            gameid = entry["gameid"]
            seen_gameids.add(gameid)
            src = os.path.join(temp_dir, "prefixes", gameid)
            has_prefix = os.path.isdir(src)
            size_bytes = get_dir_size(src) if has_prefix else 0
            shortcut_group = shortcuts_by_gameid.get(gameid)
            items.append({
                "gameid": gameid,
                "title": entry.get("title", gameid),
                "path": entry.get("original_path", ""),
                "size_bytes": size_bytes,
                "has_prefix": has_prefix,
                "shortcut_files": shortcut_group.get("original_paths", []) if shortcut_group else [],
            })

        for gameid, group in shortcuts_by_gameid.items():
            if gameid in seen_gameids:
                continue
            seen_gameids.add(gameid)
            items.append({
                "gameid": gameid,
                "title": group.get("title", gameid),
                "path": "",
                "size_bytes": 0,
                "has_prefix": False,
                "shortcut_files": group.get("original_paths", []),
            })

        for entry in manifest_games:
            gameid = entry["gameid"]
            if gameid in seen_gameids:
                continue
            seen_gameids.add(gameid)
            items.append({
                "gameid": gameid,
                "title": entry.get("title", gameid),
                "path": "",
                "size_bytes": 0,
                "has_prefix": False,
                "shortcut_files": [],
            })

        self.prefix_list = PrefixShortcutList(items)
        pl = self.prefix_list
        for row in pl.liststore:
            row[pl.COL_GAME_ACTIVE] = True
            row[pl.COL_PREFIX_ACTIVE] = row[pl.COL_HAS_PREFIX]
            row[pl.COL_SHORTCUT_ACTIVE] = row[pl.COL_HAS_SHORTCUT]
        self.prefix_list.sync_game_all_checkbox()
        self.prefix_list.sync_prefix_all_checkbox()
        self.prefix_list.sync_shortcut_all_checkbox()
        self.prefix_list.update_total_size()
        self.main_box.append(self.prefix_list.box)

        proton_items = []
        for entry in manifest_protons:
            src = os.path.join(temp_dir, "protons", entry["gameid"])
            size_bytes = get_dir_size(src) if os.path.isdir(src) else 0
            proton_items.append({
                "gameid": entry["gameid"],
                "title": entry.get("title", entry["gameid"]),
                "path": entry.get("original_path", ""),
                "size_bytes": size_bytes,
            })

        self.proton_list = PrefixSelectionList(
            proton_items, title_column_label=_("Proton"), path_column_label=_("Path"))
        for row in self.proton_list.liststore:
            row[0] = True
        self.proton_list.sync_select_all_checkbox()
        self.proton_list.update_total_size()
        self.main_box.append(self.proton_list.box)

        self.button_ok.set_sensitive(True)
        self._hide_progress()

    def _show_progress(self, text):
        self.progress_label.set_text(text)
        self.progress_box.set_visible(True)
        self.prefix_list.box.set_visible(False)
        self.proton_list.box.set_visible(False)
        if self.progress_timer_id is None:
            self.progress_timer_id = GLib.timeout_add(100, self._pulse_progress)

    def _hide_progress(self):
        if self.progress_timer_id is not None:
            GLib.source_remove(self.progress_timer_id)
            self.progress_timer_id = None
        self.progress_box.set_visible(False)
        self.prefix_list.box.set_visible(True)
        self.proton_list.box.set_visible(True)

    def discard(self):
        self.is_closed = True
        if self.progress_timer_id is not None:
            GLib.source_remove(self.progress_timer_id)
            self.progress_timer_id = None
        for selection_list in (getattr(self, "prefix_list", None), getattr(self, "proton_list", None)):
            if selection_list is not None:
                selection_list.release()
        self.parent.close_page(self)

    def cancel(self):
        if self.button_cancel.get_sensitive():
            self.on_cancel_clicked(None)

    def on_cancel_clicked(self, widget):
        shutil.rmtree(FAUGUS_TEMP, ignore_errors=True)
        self.discard()

    def on_ok_clicked(self, widget):
        def on_confirm(ok):
            if not ok:
                return

            self.is_closed = True
            self.button_ok.set_sensitive(False)
            self.button_cancel.set_sensitive(False)
            self._show_progress(_("Restoring backup..."))

            temp_dir = self.temp_dir
            selected_games = self.prefix_list.get_selected_games()
            selected_shortcuts = self.prefix_list.get_selected_shortcuts()
            selected_prefixes = self.prefix_list.get_selected_prefixes()
            selected_protons = self.proton_list.get_selected()

            def restore_worker():
                error = None
                try:
                    restore_settings(os.path.join(temp_dir, "settings"), selected_games)
                    suppress_immediate_auto_backup(load_config())

                    apps_files, desktop_files = list_faugus_shortcut_files()
                    for existing in apps_files + desktop_files:
                        try:
                            os.remove(existing)
                        except OSError:
                            pass

                    for item in selected_shortcuts:
                        restore_shortcut_group(temp_dir, item["gameid"], item["files"])

                    for item in selected_prefixes:
                        restore_backup_item(temp_dir, "prefixes", item["gameid"], item["path"])

                    for item in selected_protons:
                        restore_backup_item(temp_dir, "protons", item["gameid"], item["path"])

                    shutil.rmtree(FAUGUS_TEMP, ignore_errors=True)
                except Exception as e:
                    error = e
                GLib.idle_add(finish_restore, error)

            def finish_restore(error):
                if error is not None:
                    self.is_closed = False
                    self._hide_progress()
                    self.button_ok.set_sensitive(True)
                    self.button_cancel.set_sensitive(True)
                    show_message_dialog(
                        _("Failed to restore backup:") + f"\n{error}",
                        title=_("Restore Backup"),
                        parent=self.parent,
                        confirm_label=_("Ok"),
                    )
                    return False

                self.on_restored()
                self.discard()
                return False

            run_in_background(restore_worker)

        show_message_dialog(
            _("Are you sure you want to overwrite the settings?"),
            title=_("Restore Backup"),
            parent=self.parent,
            confirm_label=_("Yes"),
            cancel_label=_("No"),
            callback=on_confirm,
        )


def restore_settings(settings_dir, selected_games=None):
    if not os.path.isdir(settings_dir):
        return

    keep = os.path.realpath(FAUGUS_TEMP)
    for root in faugus_roots().values():
        for entry in os.scandir(root) if os.path.isdir(root) else []:
            if entry.path == keep:
                continue
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
            else:
                os.remove(entry.path)
        os.makedirs(root, exist_ok=True)

    roots = faugus_roots()
    is_nested = any(os.path.isdir(os.path.join(settings_dir, name)) for name in roots)

    selected_ids = set(selected_games) if selected_games is not None else None
    filtered = []
    included_image_basenames = set()
    if selected_ids is not None:
        games_json_src = os.path.join(settings_dir, "data", "games.json") if is_nested else os.path.join(settings_dir, "games.json")
        filtered = filter_selected_games(load_json_file(games_json_src, default=[]), selected_ids)
        included_image_basenames = image_basenames(filtered)

    if is_nested:
        for root_name, root_path in roots.items():
            src_root = os.path.join(settings_dir, root_name)
            if not os.path.isdir(src_root):
                continue
            os.makedirs(root_path, exist_ok=True)
            for entry in os.scandir(src_root):
                target = os.path.join(root_path, entry.name)
                if selected_ids is not None and entry.name == "games.json":
                    save_json_file(filtered, target)
                elif selected_ids is not None and entry.name in ("covers", "banners", "icons"):
                    _copy_dir_including(entry.path, target, included_image_basenames)
                elif entry.is_dir():
                    shutil.copytree(entry.path, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(entry.path, target)
        return

    for item in os.listdir(settings_dir):
        src = os.path.join(settings_dir, item)
        if selected_ids is not None and item == "games.json":
            save_json_file(filtered, GAMES_JSON)
        elif selected_ids is not None and item in ("covers", "banners", "icons"):
            _copy_dir_including(src, BACKUP_ITEMS[item], included_image_basenames)
        else:
            _restore_flat_item(item, src)


def _restore_flat_item(item, src, wipe_existing=False):
    dst = BACKUP_ITEMS.get(item) or LEGACY_BACKUP_DIR_ITEMS.get(item)
    if dst is None:
        legacy = LEGACY_FORMAT_ITEMS.get(item)
        if legacy is None:
            return
        dst, kind = legacy
        convert_legacy_format_file(src, dst, kind)
        return

    if wipe_existing:
        if os.path.isdir(dst):
            shutil.rmtree(dst)
        elif os.path.isfile(dst):
            os.remove(dst)

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)
    elif os.path.isfile(src):
        shutil.copy2(src, dst)


def restore_shortcut_group(temp_dir, gameid, original_paths):
    src_dir = os.path.join(temp_dir, "shortcuts", gameid)
    if not os.path.isdir(src_dir):
        return

    for original_path in original_paths:
        src = os.path.join(src_dir, os.path.basename(original_path))
        if os.path.isfile(src):
            os.makedirs(os.path.dirname(original_path), exist_ok=True)
            shutil.copy2(src, original_path)

    if gameid == "default":
        icons_src = os.path.join(src_dir, "icons")
        if os.path.isdir(icons_src):
            os.makedirs(SHORTCUT_ICONS_DIR, exist_ok=True)
            shutil.copytree(icons_src, SHORTCUT_ICONS_DIR, dirs_exist_ok=True)


def restore_backup_item(temp_dir, category, item_id, original_path):
    src = os.path.join(temp_dir, category, item_id)
    if not os.path.isdir(src) or not original_path:
        return
    os.makedirs(os.path.dirname(original_path), exist_ok=True)
    if os.path.isdir(original_path):
        shutil.rmtree(original_path)
    shutil.copytree(src, original_path, symlinks=True)


def restore_legacy_flat(temp_dir):
    for item in os.listdir(temp_dir):
        if item == ".faugus_marker":
            continue
        _restore_flat_item(item, os.path.join(temp_dir, item), wipe_existing=True)
