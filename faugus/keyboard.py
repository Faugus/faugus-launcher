import threading
import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, GLib
from faugus.utils import add_css_once, destroy_and_release, run_in_background, idle_add_while_open, widget_children, ListScroll, style_list

LAYOUT_LOWER = [
    [("1", 1), ("2", 1), ("3", 1), ("4", 1), ("5", 1), ("6", 1), ("7", 1), ("8", 1), ("9", 1), ("0", 1), ("-", 1), ("=", 1), ("Back", 2)],
    [("q", 1), ("w", 1), ("e", 1), ("r", 1), ("t", 1), ("y", 1), ("u", 1), ("i", 1), ("o", 1), ("p", 1), ("[", 1), ("]", 1), ("Enter", 2)],
    [("Caps", 2), ("a", 1), ("s", 1), ("d", 1), ("f", 1), ("g", 1), ("h", 1), ("j", 1), ("k", 1), ("l", 1), (";", 1), ("'", 1), ("\\", 1)],
    [("Shift", 2), ("z", 1), ("x", 1), ("c", 1), ("v", 1), ("b", 1), ("n", 1), ("m", 1), (",", 1), (".", 1), ("/", 1), ("?123", 2)],
    [("Cancel", 3), ("Space", 8), ("Clear", 3)]
]

LAYOUT_SHIFT = [
    [("!", 1), ("@", 1), ("#", 1), ("$", 1), ("%", 1), ("^", 1), ("&", 1), ("*", 1), ("(", 1), (")", 1), ("_", 1), ("+", 1), ("Back", 2)],
    [("Q", 1), ("W", 1), ("E", 1), ("R", 1), ("T", 1), ("Y", 1), ("U", 1), ("I", 1), ("O", 1), ("P", 1), ("{", 1), ("}", 1), ("Enter", 2)],
    [("Caps", 2), ("A", 1), ("S", 1), ("D", 1), ("F", 1), ("G", 1), ("H", 1), ("J", 1), ("K", 1), ("L", 1), (":", 1), ("\"", 1), ("|", 1)],
    [("Shift", 2), ("Z", 1), ("X", 1), ("C", 1), ("V", 1), ("B", 1), ("N", 1), ("M", 1), ("<", 1), (">", 1), ("?", 1), ("?123", 2)],
    [("Cancel", 3), ("Space", 8), ("Clear", 3)]
]

LAYOUT_SYMBOLS = [
    [("1", 1), ("2", 1), ("3", 1), ("4", 1), ("5", 1), ("6", 1), ("7", 1), ("8", 1), ("9", 1), ("0", 1), ("-", 1), ("=", 1), ("Back", 2)],
    [("!", 1), ("@", 1), ("#", 1), ("$", 1), ("%", 1), ("^", 1), ("&", 1), ("*", 1), ("(", 1), (")", 1), ("_", 1), ("+", 1), ("Enter", 2)],
    [("Caps", 2), ("~", 1), ("`", 1), ("|", 1), ("•", 1), ("√", 1), ("π", 1), ("÷", 1), ("×", 1), ("{", 1), ("}", 1), ("°", 1), ("£", 1)],
    [("ABC", 2), ("¢", 1), ("€", 1), ("¥", 1), ("^", 1), ("°", 1), ("=", 1), ("[", 1), ("]", 1), ("\\", 1), ("/", 1), ("ABC", 2)],
    [("Cancel", 3), ("Space", 8), ("Clear", 3)]
]


class VirtualKeyboard(Gtk.Dialog):
    def __init__(self, parent, entry, on_close=None, fetch_suggestions=None, on_suggestion_selected=None):
        super().__init__(title=_("Virtual Keyboard"), transient_for=parent)

        self.entry = entry
        self.on_close = on_close
        self.mode = "lower"
        self.original_text = self.entry.get_text()

        self.fetch_suggestions = fetch_suggestions
        self.on_suggestion_selected = on_suggestion_selected
        self._suggestion_source = None
        self._suggestion_programmatic = False
        self.closed_event = threading.Event()

        self.apply_css()

        vbox = self.get_content_area()
        vbox.add_css_class("tv-keyboard")
        vbox.set_spacing(10)
        vbox.set_margin_start(10)
        vbox.set_margin_end(10)
        vbox.set_margin_top(10)
        vbox.set_margin_bottom(10)

        if fetch_suggestions:
            self.listbox_suggestions = Gtk.ListBox()
            self.listbox_suggestions.set_selection_mode(Gtk.SelectionMode.NONE)
            self.listbox_suggestions.set_valign(Gtk.Align.END)
            self.listbox_suggestions.add_css_class("tv-keyboard-suggestions")
            self.listbox_suggestions.connect("row-activated", self.on_suggestion_row_activated)

            self.suggestions_scroll = ListScroll()
            self.suggestions_scroll.set_can_focus(False)
            self.suggestions_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            self.suggestions_scroll.set_min_content_height(200)
            self.suggestions_scroll.set_max_content_height(200)
            self.suggestions_scroll.set_child(self.listbox_suggestions)
            style_list(self.suggestions_scroll)
            vbox.append(self.suggestions_scroll)

        self.entry_display = Gtk.Entry()
        self.entry_display.set_text(self.entry.get_text())
        self.entry_display.set_alignment(0.5)
        self.entry_display.set_can_focus(False)
        self.entry_display.connect("changed", self.on_display_changed)
        if fetch_suggestions:
            self.entry_display.connect("changed", self.on_suggestion_text_changed)
        vbox.append(self.entry_display)

        self.grid = Gtk.Grid(row_spacing=8, column_spacing=8)
        self.grid.set_halign(Gtk.Align.CENTER)
        vbox.append(self.grid)

        self.build_keys()
        self.connect("response", self.on_response)

    def apply_css(self):
        add_css_once("virtual_keyboard", """
        .tv-keyboard button {
            font-weight: bold;
            min-height: 40px;
            min-width: 40px;
            padding: 0;
            margin: 0;
        }
        .tv-keyboard button:focus {
            background-color: alpha(@theme_selected_bg_color, 1);
        }
        .tv-keyboard entry {
            min-height: 40px;
        }
        .tv-keyboard-suggestions row:focus {
            background-color: alpha(@theme_selected_bg_color, 1);
        }
        """)

    def build_keys(self):
        for child in widget_children(self.grid):
            self.grid.remove(child)

        if self.mode == "symbols":
            layout = LAYOUT_SYMBOLS
        elif self.mode == "shift":
            layout = LAYOUT_SHIFT
        else:
            layout = LAYOUT_LOWER

        for r, row in enumerate(layout):
            col_offset = 0
            for label, span in row:
                display_label = label

                if self.mode == "caps" and len(label) == 1 and label.isalpha():
                    display_label = label.upper()

                btn = Gtk.Button(label=display_label)
                if span == 1:
                    btn.set_size_request(50, 50)
                else:
                    btn.set_hexpand(True)
                    btn.set_vexpand(True)

                btn.grid_col = col_offset
                btn.grid_row = r

                if (label == "Shift" and self.mode == "shift") or \
                   (label == "Caps" and self.mode == "caps") or \
                   (label in ("?123", "ABC") and self.mode == "symbols"):
                    btn.add_css_class("suggested-action")

                if label == "Back":
                    btn.connect("clicked", self.on_backspace)
                elif label == "Enter":
                    btn.connect("clicked", self.on_enter)
                elif label in ("Shift", "Caps"):
                    btn.connect("clicked", self.on_toggle_mode, label)
                elif label in ("?123", "ABC"):
                    btn.connect("clicked", self.on_toggle_symbols)
                elif label == "Space":
                    btn.connect("clicked", self.on_key_clicked, " ")
                elif label == "Cancel":
                    btn.connect("clicked", self.on_cancel)
                elif label == "Clear":
                    btn.connect("clicked", self.on_clear)
                else:
                    btn.connect("clicked", self.on_key_clicked, display_label)

                self.grid.attach(btn, col_offset, r, span, 1)
                col_offset += span

    def on_display_changed(self, editable):
        self.entry.set_text(self.entry_display.get_text())

    def on_suggestion_text_changed(self, editable):
        if self._suggestion_programmatic:
            return

        if self._suggestion_source:
            GLib.source_remove(self._suggestion_source)
            self._suggestion_source = None

        term = self.entry_display.get_text().strip()
        if not term:
            self.populate_suggestions(term, [])
            return

        def fire():
            self._suggestion_source = None

            closed_event = self.closed_event
            fetch_suggestions = self.fetch_suggestions

            def worker():
                items = fetch_suggestions(term) or []
                idle_add_while_open(closed_event, self.populate_suggestions, term, items)

            run_in_background(worker)
            return False

        self._suggestion_source = GLib.timeout_add(350, fire)

    def populate_suggestions(self, term, items):
        if self.entry_display.get_text().strip() != term:
            return False

        self.listbox_suggestions.remove_all()
        self.suggestions_scroll.set_can_focus(bool(items))

        if not items:
            return False

        for item in reversed(items):
            row = Gtk.ListBoxRow()
            label = Gtk.Label(label=item["label"])
            label.set_halign(Gtk.Align.START)
            label.set_margin_start(8)
            label.set_margin_end(8)
            label.set_margin_top(6)
            label.set_margin_bottom(6)
            row.set_child(label)
            row.suggestion_value = item["value"]
            self.listbox_suggestions.append(row)

        adjustment = self.suggestions_scroll.get_vadjustment()
        adjustment.set_upper(max(self.listbox_suggestions.measure(Gtk.Orientation.VERTICAL, -1)[1], adjustment.get_page_size()))
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
        return False

    def on_suggestion_row_activated(self, listbox, row):
        if self.on_suggestion_selected:
            self.on_suggestion_selected(row.suggestion_value)

        self._suggestion_programmatic = True
        self.entry_display.set_text(self.entry.get_text())
        self.entry_display.set_position(len(self.entry_display.get_text()))
        self._suggestion_programmatic = False

        self._close()

    def on_key_clicked(self, button, char):
        text = self.entry_display.get_text()
        new_text = text + char
        self.entry_display.set_text(new_text)
        self.entry_display.set_position(len(new_text))

        if self.mode == "shift":
            self.mode = "lower"
            self._rebuild_keys_keep_focus(button)

    def _rebuild_keys_keep_focus(self, button):
        col = getattr(button, 'grid_col', 0)
        row = getattr(button, 'grid_row', 0)

        self.build_keys()

        new_btn = self.grid.get_child_at(col, row)
        if new_btn:
            new_btn.grab_focus()

    def on_backspace(self, button):
        text = self.entry_display.get_text()
        if text:
            new_text = text[:-1]
            self.entry_display.set_text(new_text)
            self.entry_display.set_position(len(new_text))

    def on_toggle_mode(self, button, mode_type):
        target_mode = mode_type.lower()
        if self.mode == target_mode:
            self.mode = "lower"
        else:
            self.mode = target_mode

        self._rebuild_keys_keep_focus(button)

    def on_toggle_symbols(self, button):
        if self.mode == "symbols":
            self.mode = "lower"
        else:
            self.mode = "symbols"

        self._rebuild_keys_keep_focus(button)

    def on_clear(self, button):
        self.entry_display.set_text("")
        self.entry_display.set_position(0)

    def on_enter(self, button):
        self.entry.emit("activate")
        self._close()

    def on_cancel(self, button):
        self.entry.set_text(self.original_text)
        self.entry_display.set_text(self.original_text)
        self._close()

    def on_response(self, dialog, response_id):
        self._close()

    def _close(self):
        self.closed_event.set()
        if self._suggestion_source:
            GLib.source_remove(self._suggestion_source)
            self._suggestion_source = None
        callback = self.on_close
        destroy_and_release(self)
        if callback:
            callback()
