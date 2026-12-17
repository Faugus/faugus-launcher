import time
import weakref
import gi
gi.require_version("Manette", "0.2")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, GObject, Gtk, Manette
from faugus.keyboard import VirtualKeyboard
from faugus.path_manager import PathManager
from faugus.utils import widget_children, IdComboBox, present_dialog
from faugus.main_screen_nav import (
    find_widget,
    navigate_focus,
    get_active_window,
    _collect_focusable,
    _focus_nearest_in_direction,
    _find_list_base_view,
    _focus_games_area,
)

MAPPED_BUTTONS = {
    "confirm": 5,
    "back": 7,
    "square": 6,
    "triangle": 4,
    "lb": 11,
    "rb": 12,
    "start": 9,
}
DPAD_DIRECTIONS = {
    0: Gtk.DirectionType.UP,
    1: Gtk.DirectionType.DOWN,
    2: Gtk.DirectionType.LEFT,
    3: Gtk.DirectionType.RIGHT,
}

RAW_BUTTONS = {
    "confirm": 304,
    "back": 305,
    "square": 307,
    "triangle": 308,
    "lb": 310,
    "rb": 311,
    "start": 315,
}
RAW_HAT_AXES = (16, 17)

BUTTON_ROLES = {code: role for buttons in (MAPPED_BUTTONS, RAW_BUTTONS) for role, code in buttons.items()}

_gamecontrollerdb = None


def _load_gamecontrollerdb():
    global _gamecontrollerdb
    if _gamecontrollerdb is not None:
        return _gamecontrollerdb

    mappings = {}
    path = PathManager.get_asset("gamecontrollerdb.txt")
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split(",")
                if len(parts) < 3:
                    continue
                platform_field = next((p for p in parts if p.startswith("platform:")), None)
                if platform_field and platform_field != "platform:Linux":
                    continue
                mappings[parts[0]] = ",".join(parts[2:])
    except OSError:
        mappings = {}

    _gamecontrollerdb = mappings
    return mappings


def _apply_gamecontrollerdb_mapping(device):
    if not hasattr(device, "get_mapping") or not hasattr(device, "save_user_mapping"):
        return
    if device.get_mapping() is not None or not device.supports_mapping():
        return
    mapping = _load_gamecontrollerdb().get(device.get_guid())
    if mapping:
        device.save_user_mapping(mapping)


def init_gamepad(self):
    self.gamepad_monitor = Manette.Monitor.new()
    _init_cursor_mode()
    self.gamepad_devices = {}

    self.axis_threshold = 0.7
    self.reset_threshold = 0.3
    self.can_move_x = True
    self.can_move_y = True

    self.scroll_deadzone = 0.2
    self.scroll_speed = 1600
    self._gamepad_scroll_tick = None
    self.right_stick_x = 0.0
    self.right_stick_y = 0.0

    self.held_direction = None
    self.hold_start_time = 0
    self.last_repeat_time = 0
    self.repeat_delay = 0.5
    self.repeat_interval = 0.1

    self.active_popover = None
    self.gamepad_active_combo = None
    self.gamepad_combo_popover = None
    self.gamepad_combo_list = None
    self.gamepad_combo_position = 0

    self.gamepad_input = False
    self.connect("notify::focus-visible", _keep_focus_visible)
    click = Gtk.GestureClick(button=0)
    click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    click.connect("pressed", lambda *_args: _end_gamepad_input(self))
    self.add_controller(click)

    self.gamepad_monitor.connect("device-connected", lambda mon, device: _attach_device(self, device))
    self.gamepad_monitor.connect("device-disconnected", lambda mon, device: _detach_device(self, device))

    iterator = self.gamepad_monitor.iterate()
    while True:
        ok, device = iterator.next()
        if not ok:
            break
        _attach_device(self, device)

    self._gamepad_tick_source = None
    _watch_app_focus(self)


def shutdown_gamepad(self):
    for device, signal_id in self.gamepad_devices.items():
        if signal_id is not None:
            device.disconnect(signal_id)
    self.gamepad_devices.clear()
    self.gamepad_monitor = None
    self.held_direction = None
    self.right_stick_x = 0.0
    self.right_stick_y = 0.0
    if self._gamepad_tick_source is not None:
        GLib.source_remove(self._gamepad_tick_source)
        self._gamepad_tick_source = None


def gamepad_style(device):
    name = (device.get_name() or "").lower()
    if any(key in name for key in ("playstation", "dualsense", "dualshock", "sony", "ps3", "ps4", "ps5")):
        return "playstation"
    if any(key in name for key in ("nintendo", "switch", "pro controller", "joy-con", "joycon")):
        return "nintendo"
    return "xbox"


def _attach_device(self, device):
    if device in self.gamepad_devices:
        return

    _apply_gamecontrollerdb_mapping(device)

    self.gamepad_devices[device] = None
    if get_active_window() is not None:
        _connect_device(self, device)


def _connect_device(self, device):
    self.gamepad_devices[device] = device.connect("event", lambda dev, event: _on_device_event(self, event))


def _set_device_events(self, enabled):
    for device, signal_id in list(self.gamepad_devices.items()):
        if enabled and signal_id is None:
            _connect_device(self, device)
        elif not enabled and signal_id is not None:
            device.disconnect(signal_id)
            self.gamepad_devices[device] = None
    if not enabled:
        self.held_direction = None
        self.right_stick_x = 0.0
        self.right_stick_y = 0.0


_focus_windows = weakref.WeakSet()


def _watch_app_focus(self):
    def on_active_changed(_window, _pspec):
        if getattr(self, "gamepad_monitor", None) is not None:
            _set_device_events(self, get_active_window() is not None)

    def watch(window):
        if window not in _focus_windows:
            _focus_windows.add(window)
            window.connect("notify::is-active", on_active_changed)

    toplevels = Gtk.Window.get_toplevels()
    for i in range(toplevels.get_n_items()):
        watch(toplevels.get_item(i))
    if not getattr(self, "_gamepad_focus_watch", False):
        self._gamepad_focus_watch = True
        toplevels.connect("items-changed", lambda model, position, removed, added: [watch(model.get_item(i)) for i in range(position, position + added)])


_cursor_hidden = False
_cursor_grace_until = 0
_cursor_natives = weakref.WeakSet()
_cursor_initialized = False
CURSOR_GRACE = 0.5


def _init_cursor_mode():
    global _cursor_initialized
    if _cursor_initialized:
        return
    _cursor_initialized = True
    toplevels = Gtk.Window.get_toplevels()
    for i in range(toplevels.get_n_items()):
        _register_native(toplevels.get_item(i))
    toplevels.connect("items-changed", _on_toplevels_changed)
    GObject.type_class_ref(Gtk.Popover)
    GObject.add_emission_hook(Gtk.Popover, "realize", _on_popover_realize)


def _on_toplevels_changed(model, position, removed, added):
    for i in range(position, position + added):
        window = model.get_item(i)
        _register_native(window)
        window.connect("map", _on_window_map)


def _on_window_map(window):
    if _cursor_hidden:
        _set_cursor_hidden(True, force=True)
        for delay in (50, 150, 400):
            GLib.timeout_add(delay, _reapply_hidden_cursor)


def _reapply_hidden_cursor():
    if _cursor_hidden:
        _set_cursor_hidden(True, force=True)
    return False


def _on_popover_realize(popover):
    if isinstance(popover, Gtk.Popover):
        _register_native(popover)
    return True


def _register_native(native):
    if native in _cursor_natives:
        return
    _cursor_natives.add(native)
    motion = Gtk.EventControllerMotion()
    motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    motion.connect("motion", lambda c, x, y: _on_pointer_motion(c.get_widget(), x, y))
    key = Gtk.EventControllerKey()
    key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    key.connect("key-pressed", lambda c, *args: _on_key_pressed())
    native.add_controller(motion)
    native.add_controller(key)
    if _cursor_hidden:
        _apply_cursor(native, True)


def _on_key_pressed():
    _set_cursor_hidden(False)
    return False


def _on_pointer_motion(native, x, y):
    last = getattr(native, "_last_pointer", None)
    native._last_pointer = (x, y)
    if time.monotonic() < _cursor_grace_until:
        return
    if _cursor_hidden and last is not None and last != (x, y):
        _set_cursor_hidden(False)


def _apply_cursor(native, hidden):
    native.set_cursor(Gdk.Cursor.new_from_name("none") if hidden else None)
    surface = native.get_surface()
    if surface is not None:
        surface.set_cursor(Gdk.Cursor.new_from_name("none") if hidden else None)
    child = native.get_child()
    if child is not None:
        child.set_can_target(not hidden)


def _set_cursor_hidden(hidden, force=False):
    global _cursor_hidden, _cursor_grace_until
    if hidden == _cursor_hidden and not force:
        return
    if hidden and not _cursor_hidden:
        _cursor_grace_until = time.monotonic() + CURSOR_GRACE
    _cursor_hidden = hidden
    for native in list(_cursor_natives):
        _apply_cursor(native, hidden)


def _on_device_event(self, event):
    event_type = event.get_event_type()

    if event_type == Manette.EventType.EVENT_BUTTON_PRESS:
        _on_button_press(self, event)
    elif event_type == Manette.EventType.EVENT_BUTTON_RELEASE:
        _on_button_release(self, event)
    elif event_type == Manette.EventType.EVENT_ABSOLUTE:
        _on_absolute_axis(self, event)
    elif event_type == Manette.EventType.EVENT_HAT:
        _on_hat_axis(self, event)


def _detach_device(self, device):
    signal_id = self.gamepad_devices.pop(device, None)
    if signal_id is None:
        return

    device.disconnect(signal_id)
    self.held_direction = None
    self.right_stick_x = 0.0
    self.right_stick_y = 0.0
    self.can_move_x = True
    self.can_move_y = True


def _usable_window(self):
    win = get_active_window()
    if win is None:
        self.held_direction = None
    return win


def _ensure_tick(self):
    if self._gamepad_tick_source is None:
        self._gamepad_tick_source = GLib.timeout_add(50, lambda: _tick_repeat(self))


def _tick_repeat(self):
    if _usable_window(self) and self.held_direction is not None:
        now = time.time()
        if now - self.hold_start_time >= self.repeat_delay:
            if now - self.last_repeat_time >= self.repeat_interval:
                _dispatch_navigation(self, self.held_direction)
                self.last_repeat_time = now

    if self.held_direction is None:
        self._gamepad_tick_source = None
        return False

    return True


def _set_held_direction(self, direction):
    if direction is not None:
        _set_cursor_hidden(True)
        if self.held_direction != direction:
            self.held_direction = direction
            self.hold_start_time = time.time()
            self.last_repeat_time = time.time()
            _ensure_tick(self)
            _dispatch_navigation(self, direction)
    else:
        self.held_direction = None


def _sync_active_popover(self):
    if self.active_popover and not self.active_popover.get_visible():
        self.active_popover = None
    if self.active_popover:
        return
    active_win = get_active_window()
    for native in list(_cursor_natives):
        if isinstance(native, Gtk.Popover) and native.get_visible() and native.get_autohide() and native is not self.gamepad_combo_popover and native.get_root() is active_win:
            self.active_popover = native
            return


def _keep_focus_visible(self, _pspec):
    if self.gamepad_input and not self.get_focus_visible():
        self.set_focus_visible(True)


def _end_gamepad_input(self):
    self.gamepad_input = False
    self.set_focus_visible(False)


def _dispatch_navigation(self, direction):
    self.gamepad_input = True
    combo_popover = self.gamepad_combo_popover
    if self.gamepad_active_combo and combo_popover and combo_popover.get_visible():
        _navigate_combo(self, direction)
        return
    self.gamepad_active_combo = None

    _sync_active_popover(self)
    active_popover = self.active_popover
    if active_popover and active_popover.get_visible():
        _navigate_popover(self, direction)
        return
    self.active_popover = None

    if self.edit_mode_visible() and get_active_window() is self:
        before = self.get_focus()
        in_panel = _in_edit_panel(self, before)
        navigate_focus(direction)
        after = self.get_focus()
        if before is not None and after is not before and _in_edit_panel(self, after) != in_panel:
            before.grab_focus()
        return

    sidebar = _page_sidebar(self)
    if sidebar is not None:
        self.set_focus_visible(True)
        focus = self.get_focus()
        if focus is None:
            _focus_page_region(self, sidebar, True)
            return
        if focus.is_ancestor(sidebar):
            _focus_nearest_in_direction(focus, direction, sidebar)
            return
        sidebar.set_can_focus(False)
        try:
            navigate_focus(direction)
        finally:
            sidebar.set_can_focus(True)
        if isinstance(self.get_focus(), Gtk.ScrolledWindow):
            focus.grab_focus()
        return

    navigate_focus(direction)


def _page_sidebar(self):
    pages = self.pages if self.power_menu_visible() else []
    if not pages or get_active_window() is not self or isinstance(getattr(pages[-1], "dialog", None), VirtualKeyboard):
        return None
    focus = self.get_focus()
    if focus is not None and not focus.is_ancestor(pages[-1]):
        return None
    return find_widget(pages[-1], lambda w: w.has_css_class("settings-sidebar"), lambda w: not w.get_mapped())


def _focus_page_region(self, sidebar, to_sidebar):
    page = self.pages[-1]
    focus = self.get_focus()
    in_sidebar = focus is not None and focus.is_ancestor(sidebar)
    if to_sidebar:
        if focus is not None and not in_sidebar:
            page.gamepad_content_focus = focus
        active = next((b for b in widget_children(sidebar) if isinstance(b, Gtk.ToggleButton) and b.get_active()), None)
        if active is not None:
            active.grab_focus()
        return
    if focus is not None and not in_sidebar:
        return
    target = getattr(page, "gamepad_content_focus", None)
    if target is None or not target.get_mapped() or not target.is_sensitive() or not target.is_ancestor(page):
        sidebar.set_can_focus(False)
        candidates = []
        _collect_focusable(page, candidates)
        sidebar.set_can_focus(True)
        target = candidates[0] if candidates else None
    if target is not None:
        target.grab_focus()


def _in_edit_panel(self, widget):
    return widget is not None and widget.is_ancestor(self.edit_mode)


def _focus_edit_region(self, panel):
    focus = self.get_focus()
    memory = self.edit_region_focus
    if focus is not None:
        memory[_in_edit_panel(self, focus)] = focus
    target = memory.get(panel)
    if target is not None and target.get_root() is self and target.is_visible() and target.get_focusable() and _in_edit_panel(self, target) == panel:
        target.grab_focus()
    elif panel:
        self.edit_items["widget"]["button"].grab_focus()
    else:
        _focus_games_area(self)


def _on_hat_axis(self, event):
    ok, axis, value = event.get_hat()
    if not ok or not _usable_window(self):
        return

    hat_x, hat_y = RAW_HAT_AXES

    direction = None
    if axis == hat_y:
        if value == -1: direction = Gtk.DirectionType.UP
        elif value == 1: direction = Gtk.DirectionType.DOWN
    elif axis == hat_x:
        if value == -1: direction = Gtk.DirectionType.LEFT
        elif value == 1: direction = Gtk.DirectionType.RIGHT

    if direction is None:
        held_is_vertical = axis == hat_y and self.held_direction in (Gtk.DirectionType.UP, Gtk.DirectionType.DOWN)
        held_is_horizontal = axis == hat_x and self.held_direction in (Gtk.DirectionType.LEFT, Gtk.DirectionType.RIGHT)
        if held_is_vertical or held_is_horizontal:
            _set_held_direction(self, None)
        return

    _set_held_direction(self, direction)


def _on_absolute_axis(self, event):
    ok, axis, value = event.get_absolute()
    if not ok or axis not in (0, 1, 3, 4) or not _usable_window(self):
        return

    if axis == 1:
        if self.can_move_y:
            if value < -self.axis_threshold:
                _set_held_direction(self, Gtk.DirectionType.UP)
                self.can_move_y = False
            elif value > self.axis_threshold:
                _set_held_direction(self, Gtk.DirectionType.DOWN)
                self.can_move_y = False
        elif abs(value) < self.reset_threshold:
            self.can_move_y = True
            if self.held_direction in (Gtk.DirectionType.UP, Gtk.DirectionType.DOWN):
                _set_held_direction(self, None)

    elif axis == 0:
        if self.can_move_x:
            if value < -self.axis_threshold:
                _set_held_direction(self, Gtk.DirectionType.LEFT)
                self.can_move_x = False
            elif value > self.axis_threshold:
                _set_held_direction(self, Gtk.DirectionType.RIGHT)
                self.can_move_x = False
        elif abs(value) < self.reset_threshold:
            self.can_move_x = True
            if self.held_direction in (Gtk.DirectionType.LEFT, Gtk.DirectionType.RIGHT):
                _set_held_direction(self, None)

    elif axis == 3:
        self.right_stick_x = value if abs(value) > self.scroll_deadzone else 0.0
        _ensure_scroll_tick(self)

    elif axis == 4:
        self.right_stick_y = value if abs(value) > self.scroll_deadzone else 0.0
        _ensure_scroll_tick(self)


def _ensure_scroll_tick(self):
    if self._gamepad_scroll_tick is not None or not (self.right_stick_x or self.right_stick_y):
        return

    win = _usable_window(self)
    if not win:
        return

    state = {"time": win.get_frame_clock().get_frame_time()}

    def tick(widget, clock):
        now = clock.get_frame_time()
        elapsed = (now - state["time"]) / 1000000
        state["time"] = now
        if not (self.right_stick_x or self.right_stick_y) or not _usable_window(self):
            self._gamepad_scroll_tick = None
            return GLib.SOURCE_REMOVE
        _scroll_active_window(self, elapsed)
        return GLib.SOURCE_CONTINUE

    self._gamepad_scroll_tick = win.add_tick_callback(tick)


def _scroll_active_window(self, elapsed):
    win = _usable_window(self)
    if not win:
        return

    focused = win.get_focus()
    parent = focused.get_parent() if focused else None
    scrolled = parent.get_ancestor(Gtk.ScrolledWindow) if parent else None
    if scrolled is None:
        root = self.power_menu if win is self and self.power_menu_visible() else win
        scrolled = find_widget(root, lambda w: isinstance(w, Gtk.ScrolledWindow), lambda w: not w.get_mapped())
    if scrolled is None:
        return

    for delta, adj in ((self.right_stick_y, scrolled.get_vadjustment()), (self.right_stick_x, scrolled.get_hadjustment())):
        if delta and adj:
            adj.set_value(adj.get_value() + delta * abs(delta) * self.scroll_speed * elapsed)


def _positional_button(device, button):
    if button in (RAW_BUTTONS["square"], RAW_BUTTONS["triangle"]) and gamepad_style(device) != "xbox":
        return RAW_BUTTONS["square"] + RAW_BUTTONS["triangle"] - button
    return button


def _on_button_press(self, event):
    ok, button = event.get_button()
    if not ok:
        return
    button = _positional_button(event.get_device(), button)

    active_win = _usable_window(self)
    if not active_win:
        return

    _set_cursor_hidden(True)
    direction = DPAD_DIRECTIONS.get(button)
    if direction is not None:
        _set_held_direction(self, direction)
        return

    _sync_active_popover(self)

    if self.active_popover:
        _handle_menu_button(self, button)
    else:
        _handle_button_down(self, button, active_win)


def _on_button_release(self, event):
    ok, button = event.get_button()
    if not ok:
        return

    direction = DPAD_DIRECTIONS.get(button)
    if direction is not None and self.held_direction == direction:
        _set_held_direction(self, None)


def _handle_button_down(self, button, win):
    role = BUTTON_ROLES.get(button)
    self.gamepad_input = True
    if win is not None:
        win.set_focus_visible(True)
    pages = self.pages if self.power_menu_visible() else []
    active_combo = self.gamepad_active_combo

    if role == "confirm":
        if active_combo:
            active_combo.set_selected(self.gamepad_combo_position)
            _close_combo(self)
            return

        focused = win.get_focus() if win else None
        combo = find_combobox(focused)

        if isinstance(focused, Gtk.TreeView):
            _handle_treeview_confirm(focused)
        elif combo:
            open_combobox(self, combo)
        else:
            GLib.idle_add(lambda: activate_focused_widget(self))

    elif role == "back":
        if active_combo:
            _close_combo(self)
        elif win is not self:
            win.close()
        elif self.edit_mode_visible():
            self.close_edit_mode(False)
        elif pages:
            pages[-1].cancel()
        elif self.power_menu_visible():
            self.hide_power_menu()

    elif active_combo or win is not self:
        return

    elif isinstance(getattr(pages[-1] if pages else None, "dialog", None), VirtualKeyboard):
        keyboard = pages[-1].dialog
        if role == "square":
            keyboard.on_backspace(None)
        elif role == "triangle":
            keyboard.on_toggle_mode(win.get_focus(), "Shift")
        elif role == "start":
            keyboard.on_enter(None)

    elif pages:
        if role in ("square", "triangle"):
            _handle_treeview_action(role, win.get_focus())
        elif role in ("lb", "rb"):
            sidebar = _page_sidebar(self)
            if sidebar is not None:
                _focus_page_region(self, sidebar, role == "lb")

    elif self.edit_mode_visible():
        if role in ("lb", "rb"):
            _focus_edit_region(self, role == "lb")
        return

    elif self.power_menu_visible():
        if role == "start":
            self.hide_power_menu()

    else:
        if role == "square":
            self.button_kill.emit("clicked")
        elif role == "triangle":
            _open_context_menu(self)
        elif role == "lb":
            self.button_add.emit("clicked")
        elif role == "rb":
            self.button_settings.emit("clicked")
        elif role == "start":
            GLib.idle_add(lambda: self.show_power_menu(None))


def _handle_treeview_action(role, treeview):
    if not isinstance(treeview, Gtk.TreeView):
        return False

    if role == "triangle":
        copy = getattr(treeview, "gamepad_copy", None)
        if copy is None:
            return False
        copy()
        return True

    key_controller = next(
        (c for c in treeview.observe_controllers() if isinstance(c, Gtk.EventControllerKey)),
        None
    )
    if key_controller is None:
        return False
    return bool(key_controller.emit("key-pressed", Gdk.KEY_Delete, 0, Gdk.ModifierType(0)))


def _handle_treeview_confirm(treeview):
    path, column = treeview.get_cursor()
    if path is None:
        return

    column = column or treeview.get_column(0)
    if column is None:
        return

    toggle_renderer = next(
        (r for r in column.get_cells() if isinstance(r, Gtk.CellRendererToggle)),
        None
    )
    if toggle_renderer:
        column.cell_set_cell_data(treeview.get_model(), treeview.get_model().get_iter(path), False, False)
        if toggle_renderer.get_visible() and toggle_renderer.get_activatable():
            toggle_renderer.emit("toggled", path.to_string())
        return

    editable_renderer = next(
        (r for r in column.get_cells()
         if isinstance(r, Gtk.CellRendererText)
         and (r.get_property("editable") or getattr(treeview, "keyboard_editable", False))),
        None
    )

    if editable_renderer:
        _open_keyboard_for_treeview(path, column, editable_renderer, treeview)
    else:
        treeview.row_activated(path, column)


def _open_keyboard_for_treeview(path, column, renderer, treeview):
    model = treeview.get_model()
    current_text = model[path][0] if model else ""

    dummy_entry = Gtk.Entry()
    dummy_entry.set_text(current_text)

    def on_keyboard_closed():
        renderer.emit("edited", path.to_string(), dummy_entry.get_text())
        treeview.grab_focus()
        treeview.set_cursor(path, column, False)

    dialog = VirtualKeyboard(treeview.get_root(), dummy_entry, on_close=on_keyboard_closed)
    present_dialog(dialog)


def _open_context_menu(self):
    focused = self.get_focus()
    active_menu = None

    if isinstance(focused, Gtk.FlowBoxChild):
        self.on_item_right_click(focused, None)
        active_menu = getattr(self, "context_menu", None)

    elif focused is getattr(self, "carrousel_fixed", None):
        slot = self.get_carrousel_center_slot()
        if slot:
            self.on_carrousel_slot_right_click(slot)
            active_menu = getattr(self, "context_menu", None)

    if not active_menu:
        return

    self.active_popover = active_menu
    self.set_focus_visible(True)
    candidates = []
    _collect_focusable(active_menu, candidates)
    if candidates:
        candidates[0].grab_focus()
    else:
        active_menu.child_focus(Gtk.DirectionType.TAB_FORWARD)


def find_combobox(widget):
    return widget.get_ancestor(IdComboBox) if widget else None


def _find_descendant(widget, cls):
    return find_widget(widget, lambda w: isinstance(w, cls))


def _combo_step(combo, position, step):
    count = combo.get_model().get_n_items()
    position += step
    while 0 <= position < count:
        if combo.is_item_selectable(position):
            return position
        position += step
    return None


def _focus_combo_position(self, position):
    self.gamepad_combo_position = position
    root = self.gamepad_combo_popover.get_root()
    if root:
        root.set_focus_visible(True)
    self.gamepad_combo_list.scroll_to(position, Gtk.ListScrollFlags.FOCUS, None)


def open_combobox(self, combo):
    if self.gamepad_active_combo:
        return

    model = combo.get_model()
    count = model.get_n_items() if model else 0
    if count == 0:
        return

    popover = _find_descendant(combo, Gtk.Popover)
    list_view = _find_descendant(popover, Gtk.ListView) if popover else None
    if not list_view:
        return

    current = combo.get_selected()
    if current == Gtk.INVALID_LIST_POSITION or current >= count or not combo.is_item_selectable(current):
        current = _combo_step(combo, -1, 1)
    if current is None:
        return

    self.gamepad_active_combo = combo
    self.gamepad_combo_popover = popover
    self.gamepad_combo_list = list_view
    self.gamepad_combo_position = current

    def focus_current(widget):
        if self.gamepad_combo_popover is widget:
            _focus_combo_position(self, self.gamepad_combo_position)
        return False

    def on_map(widget):
        widget.disconnect(map_handler)
        GLib.idle_add(focus_current, widget)

    def on_closed(widget):
        widget.disconnect(closed_handler)
        _on_combo_popover_closed(self, combo)

    map_handler = popover.connect("map", on_map)
    closed_handler = popover.connect("closed", on_closed)
    _find_descendant(combo, Gtk.ToggleButton).set_active(True)


def _on_combo_popover_closed(self, combo):
    if self.gamepad_active_combo is combo:
        self.gamepad_active_combo = None
        self.gamepad_combo_popover = None
        self.gamepad_combo_list = None
        combo.grab_focus()


def _close_combo(self):
    self.gamepad_combo_popover.popdown()


def _navigate_combo(self, direction):
    if direction not in (Gtk.DirectionType.UP, Gtk.DirectionType.DOWN):
        return

    position = _combo_step(self.gamepad_active_combo, self.gamepad_combo_position, -1 if direction == Gtk.DirectionType.UP else 1)
    if position is not None:
        _focus_combo_position(self, position)


def _navigate_popover(self, direction):
    popover = self.active_popover
    if not popover or not popover.get_visible():
        self.active_popover = None
        return
    root = popover.get_root()
    if root:
        root.set_focus_visible(True)

    candidates = []
    _collect_focusable(popover, candidates)
    if not candidates:
        return

    current = next((w for w in candidates if w.has_focus()), None)
    if current is None:
        candidates[0].grab_focus()
        return

    if direction in (Gtk.DirectionType.UP, Gtk.DirectionType.DOWN):
        index = candidates.index(current) + (-1 if direction == Gtk.DirectionType.UP else 1)
        if 0 <= index < len(candidates):
            candidates[index].grab_focus()
        return

    if not _focus_nearest_in_direction(current, direction, popover):
        current.grab_focus()


def _find_parent_popover(widget):
    parent = widget.get_parent() if widget else None
    return parent.get_ancestor(Gtk.Popover) if parent else None


def _find_row_by_label(widget, target_label):
    def match(w):
        label = type(w).__name__ == "GtkModelButton" and _find_descendant(w, Gtk.Label)
        return bool(label) and label.get_text() == target_label
    return find_widget(widget, match)


def _handle_menu_button(self, button):
    popover = self.active_popover
    if not popover or not popover.get_visible():
        return

    role = BUTTON_ROLES.get(button)

    if role == "confirm":
        GLib.idle_add(lambda: activate_focused_widget(self))

    elif role == "back":
        stack = _find_descendant(popover, Gtk.Stack)
        if stack and stack.get_visible_child_name() not in (None, "main"):
            page_name = stack.get_visible_child_name()
            stack.set_visible_child_name("main")
            root = popover.get_root()
            if root:
                root.set_focus_visible(True)
            origin_row = _find_row_by_label(stack.get_visible_child(), page_name)
            if origin_row:
                origin_row.grab_focus()
            else:
                popover.child_focus(Gtk.DirectionType.TAB_FORWARD)
            return

        anchor = popover.get_parent()
        parent_popover = _find_parent_popover(anchor)

        popover.popdown()

        if parent_popover and parent_popover.get_visible() and anchor:
            self.active_popover = parent_popover
            self.set_focus_visible(True)
            anchor.grab_focus()
        elif parent_popover:
            parent_popover.popdown()
            self.active_popover = None
        else:
            self.active_popover = None


def activate_focused_widget(self):
    active_window = get_active_window()
    focused = active_window.get_focus() if active_window else None

    if not focused:
        return

    if isinstance(focused, (Gtk.Entry, Gtk.Text)):
        window = focused.get_root()
        pages = getattr(window, "pages", None)
        parent = pages[-1] if pages else window
        parent = getattr(parent, "dialog", parent)
        fetch_suggestions = None
        on_suggestion_selected = None
        entry_title = getattr(parent, "entry_title", None)
        entry_store_title = getattr(parent, "entry_store_title", None)
        is_steamgriddb_title = (
            entry_title is not None
            and (focused is entry_title or focused.is_ancestor(entry_title))
            and getattr(parent, "steamgriddb_enabled", False)
        )
        is_store_title = entry_store_title is not None and (focused is entry_store_title or focused.is_ancestor(entry_store_title))
        is_title_suggestion_field = is_steamgriddb_title or is_store_title
        if is_title_suggestion_field:
            if is_store_title:
                fetch_suggestions = parent.fetch_store_suggestions_for_keyboard
                on_suggestion_selected = parent.on_keyboard_store_selected
                popover = parent.popover_store_title
            else:
                fetch_suggestions = parent.fetch_title_suggestions_for_keyboard
                on_suggestion_selected = parent.on_keyboard_suggestion_selected
                popover = getattr(parent, "popover_suggestion", None)
            parent._virtual_keyboard_active_for_title = True
            if popover is not None:
                popover.popdown()

        def on_keyboard_closed():
            if is_title_suggestion_field:
                parent._virtual_keyboard_active_for_title = False

        dialog = VirtualKeyboard(
            window, focused, on_close=on_keyboard_closed,
            fetch_suggestions=fetch_suggestions, on_suggestion_selected=on_suggestion_selected
        )
        present_dialog(dialog)

    elif type(focused).__name__ == "GtkModelButton":
        focused.emit("clicked")

    elif isinstance(focused, Gtk.Button):
        focused.emit("clicked")

    elif isinstance(focused, Gtk.CheckButton):
        focused.set_active(not focused.get_active())

    elif isinstance(focused, Gtk.ListBoxRow):
        focused.emit("activate")

    elif isinstance(focused, Gtk.FlowBoxChild) and hasattr(focused, "gamepad_activate"):
        focused.gamepad_activate()

    elif isinstance(focused, Gtk.FlowBoxChild) or focused is getattr(active_window, "carrousel_fixed", None):
        game = self.selected()
        if game:
            if game.gameid in self.running:
                self.running_dialog(game.title)
            else:
                self.button_play.emit("clicked")

    elif type(focused).__name__ == "GtkColorSwatch":
        chooser = focused.get_ancestor(Gtk.ColorChooser)
        if chooser and focused.get_name() == "add-color-button":
            chooser.set_property("show-editor", True)
        elif chooser:
            chooser.set_rgba(focused.get_property("rgba"))

    elif list_base_view := _find_list_base_view(focused):
        model = list_base_view.get_model()
        current = model.get_selected() if model and hasattr(model, "get_selected") else Gtk.INVALID_LIST_POSITION
        if current != Gtk.INVALID_LIST_POSITION:
            list_base_view.activate_action("list.activate-item", GLib.Variant("u", current))
