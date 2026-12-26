

import sys
import warnings
import gi
import shutil

warnings.filterwarnings('ignore', category=DeprecationWarning)

gi.require_version("Gtk", "4.0")

from gi.repository import Gtk, GLib
from faugus.utils import *
from faugus.config_manager import *

GLib.set_prgname("io.github.Faugus.faugus-launcher")

_ = setup_gettext('faugus-launcher')


class CreateShortcut(Gtk.ApplicationWindow, HiDpiMixin, HookEntriesMixin, LaunchArgumentsMixin, AddAppMixin, LosslessMixin):
    def __init__(self, file_path):
        super().__init__(title="Faugus")
        self.file_path = expand_path(file_path)
        self.set_resizable(False)

        game_title = os.path.basename(file_path)
        self.set_title(game_title)
        apply_titlebar_preference(self)

        self.icon_directory = f"{SHORTCUT_ICONS_DIR}/icon_temp/"

        self.icons_path = SHORTCUT_ICONS_DIR
        self.icon_converted = os.path.expanduser(f'{self.icons_path}/icon_temp/icon.png')
        self.icon_temp = f'{self.icons_path}/icon_temp.png'

        self.launch_arguments_editor = LaunchArgumentsEditor()
        self.addapp_panel = AddAppPanel(self)
        self.lossless_panel = LosslessPanel(self)

        self.label_title = Gtk.Label(label=_("Title"))
        self.label_title.set_halign(Gtk.Align.START)
        self.entry_title = Gtk.Entry()
        self.entry_title.connect("changed", on_entry_changed)
        self.entry_title.set_has_tooltip(True)
        self.entry_title.connect("query-tooltip", on_entry_query_tooltip)

        self.label_gpu = Gtk.Label(label=_("GPU"))
        self.label_gpu.set_halign(Gtk.Align.START)
        self.combobox_gpu = IdComboBox()
        self.combobox_gpu.append("", _("Default"))
        for gpu in get_gpus():
            self.combobox_gpu.append(gpu["slot"], gpu["name"])

        self.label_game_arguments = Gtk.Label(label=_("Game Arguments"))
        self.label_game_arguments.set_halign(Gtk.Align.START)
        self.entry_game_arguments = Gtk.Entry()
        self.entry_game_arguments.set_tooltip_text("-d3d11 -fullscreen")

        self.button_shortcut_icon = Gtk.Button()
        self.button_shortcut_icon.set_size_request(120, -1)
        self.button_shortcut_icon.connect("clicked", self.on_button_shortcut_icon_clicked)

        create_mangohud_gamemode_checkboxes(self)
        self.checkbox_sdl = Gtk.CheckButton(label="SDL")
        self.checkbox_sdl.set_tooltip_text(_("May fix gamepad issues with some games"))
        self.checkbox_no_sleep = Gtk.CheckButton(label=_("No Sleep"))
        self.checkbox_no_sleep.set_tooltip_text(_("Prevents the system from suspending while gaming"))
        self.checkbox_discord_rpc = Gtk.CheckButton(label="Discord RPC")
        self.checkbox_discord_rpc.set_tooltip_text(_("Shows the running game as your Discord activity"))
        self.checkbox_wayland = Gtk.CheckButton(label=_("Wayland driver"))
        self.checkbox_wayland.set_tooltip_text(_("Runs games using the Wine Wayland driver"))
        self.checkbox_wow64 = Gtk.CheckButton(label="WOW64")
        self.checkbox_wow64.set_tooltip_text(_("Runs 32-bit games using the 64-bit driver"))
        self.checkbox_optiscaler = Gtk.CheckButton(label="OptiScaler")
        self.checkbox_optiscaler.set_tooltip_text(_("Replaces the upscaler of supported games with FSR, XeSS or DLSS"))

        self.button_cancel = Gtk.Button(label=_("Cancel"))
        self.button_cancel.connect("clicked", self.on_cancel_clicked)
        self.button_cancel.set_hexpand(True)

        self.button_ok = Gtk.Button(label=_("Ok"))
        self.button_ok.connect("clicked", self.on_ok_clicked)
        self.button_ok.set_hexpand(True)

        load_section_css()
        load_page_css()

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        self.grid_title = build_grid(margin_bottom=False)

        self.grid_pre_launch, self.entry_pre_launch = build_hook_command_grid(
            self, _("Pre-launch"), "pre_launch", _("Command or script to run before the game"))
        self.grid_post_launch, self.entry_post_launch = build_hook_command_grid(
            self, _("Post-launch"), "post_launch", _("Command or script to run after the game"))

        self.grid_gpu = build_grid(margin_bottom=False)

        self.grid_game_arguments = build_grid(margin_bottom=False)

        self.grid_title.attach(self.label_title, 0, 0, 4, 1)
        self.grid_title.attach(self.entry_title, 0, 1, 4, 1)
        self.entry_title.set_hexpand(True)

        self.grid_gpu.attach(self.label_gpu, 0, 0, 4, 1)
        self.grid_gpu.attach(self.combobox_gpu, 0, 1, 4, 1)
        self.combobox_gpu.set_hexpand(True)

        self.grid_game_arguments.attach(self.label_game_arguments, 0, 0, 4, 1)
        self.grid_game_arguments.attach(self.entry_game_arguments, 0, 1, 4, 1)
        self.entry_game_arguments.set_hexpand(True)

        self.grid_tools = build_grid(column_homogeneous=True)
        self.grid_tools.attach(self.checkbox_mangohud, 0, 0, 1, 1)
        self.checkbox_mangohud.set_hexpand(True)
        self.grid_tools.attach(self.checkbox_gamemode, 0, 1, 1, 1)
        self.grid_tools.attach(self.checkbox_discord_rpc, 0, 2, 1, 1)
        self.grid_tools.attach(self.checkbox_no_sleep, 0, 3, 1, 1)
        self.grid_tools.attach(self.checkbox_sdl, 0, 4, 1, 1)
        self.grid_tools.attach(self.checkbox_optiscaler, 0, 5, 1, 1)
        self.grid_tools.attach(self.checkbox_wayland, 1, 0, 1, 1)
        self.grid_tools.attach(self.checkbox_wow64, 1, 1, 1, 1)
        self.grid_tools.attach(self.button_shortcut_icon, 1, 2, 1, 4)
        self.button_shortcut_icon.set_hexpand(True)
        self.button_shortcut_icon.set_valign(Gtk.Align.CENTER)

        bottom_box = build_bottom_button_box(self.button_cancel, self.button_ok, margin=20)
        bottom_box.set_margin_top(10)

        for label in (
            self.label_title, self.label_gpu, self.label_game_arguments,
            self.grid_pre_launch.get_child_at(0, 0), self.grid_post_launch.get_child_at(0, 0),
        ):
            label.add_css_class("section-title")

        box_general = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box_general.append(self.grid_title)
        box_general.append(self.grid_gpu)
        box_general.append(self.grid_game_arguments)
        box_general.append(self.grid_pre_launch)
        box_general.append(self.grid_post_launch)
        box_general.append(self.grid_tools)

        settings_stack = Gtk.Stack()
        settings_stack.set_margin_top(10)
        settings_stack.set_margin_bottom(10)
        settings_stack.set_margin_start(10)
        settings_stack.set_margin_end(10)
        settings_stack.set_size_request(320, -1)
        settings_stack.set_hexpand(True)

        tabs = [
            ("general", _("General"), box_general),
            ("launch_arguments", _("Launch Arguments"), self.launch_arguments_editor.widget),
            ("addapp", _("Additional Application"), self.addapp_panel.widget),
            ("lossless", "Lossless Scaling", self.lossless_panel.widget),
        ]
        for name, _label, page in tabs:
            settings_stack.add_named(page, name)
        sidebar, buttons = build_sidebar(settings_stack, [(name, label) for name, label, _page in tabs], 160)
        self.tab_buttons = dict(zip((name for name, _label, _page in tabs), buttons))

        self.box_main = sidebar_layout(sidebar, settings_stack, bottom_box)

        self.load_config()

        disable_mangohud_gamemode_if_missing(self)

        if not os.path.exists(LSFGVK_PATH):
            self.lossless_panel.widget.set_sensitive(False)
            self.lossless_panel.widget.set_tooltip_text(_("Vulkan Layer not found"))

        self.box.append(self.box_main)
        self.set_child(self.box)

        os.makedirs(self.icon_directory, exist_ok=True)

        def apply_icon(status):
            if getattr(self, "button_shortcut_icon", None) is not None:
                if status == "ok":
                    texture = self.new_texture_from_image(self.icon_temp, 50, 50)
                    self.button_shortcut_icon.set_child(new_icon(texture))
                elif status == "no_icons":
                    self.button_shortcut_icon.set_child(self.set_image_shortcut_icon())

            shutil.rmtree(icon_directory, ignore_errors=True)
            return False

        icon_directory = self.icon_directory
        file_path = self.file_path
        icon_temp = self.icon_temp

        def apply_title(title):
            if not self.entry_title.get_text().strip():
                self.entry_title.set_text(title)
            return False

        def extract():
            title = extract_exe_title(file_path) or os.path.splitext(os.path.basename(file_path))[0]
            if title:
                GLib.idle_add(apply_title, title)
            GLib.idle_add(apply_icon, extract_ico(file_path, icon_temp))

        run_in_background(extract)

    def load_config(self):
        cfg = ConfigManager()

        mangohud = cfg.config.get('mangohud', 'False') == 'True'
        gamemode = cfg.config.get('gamemode', 'False') == 'True'
        sdl_enabled = cfg.config.get('sdl-enabled', 'False') == 'True'
        no_sleep = cfg.config.get('no-sleep-enabled', 'False') == 'True'
        discord_rpc = cfg.config.get('discord-rpc-enabled', 'False') == 'True'
        wayland = cfg.config.get('wayland', 'False') == 'True'
        wow64 = cfg.config.get('wow64', 'False') == 'True'
        optiscaler = cfg.config.get('optiscaler', 'False') == 'True'

        if not self.combobox_gpu.set_active_id(cfg.config.get('gpu', '').strip('"')):
            self.combobox_gpu.set_active(0)
        self.checkbox_mangohud.set_active(mangohud)
        self.checkbox_gamemode.set_active(gamemode)
        self.checkbox_sdl.set_active(sdl_enabled)
        self.checkbox_no_sleep.set_active(no_sleep)
        self.checkbox_discord_rpc.set_active(discord_rpc)
        self.checkbox_wayland.set_active(wayland)
        self.checkbox_wow64.set_active(wow64)
        self.checkbox_optiscaler.set_active(optiscaler)

    def _cleanup_icon_temp(self):
        if os.path.isfile(self.icon_temp):
            os.remove(self.icon_temp)
        if os.path.isdir(self.icon_directory):
            shutil.rmtree(self.icon_directory)

    def on_cancel_clicked(self, widget):
        self._cleanup_icon_temp()
        destroy_and_release(self)

    def on_ok_clicked(self, widget):

        if not self.validate_fields():
            self.set_sensitive(True)
            return

        self.launch_arguments_editor.save_presets()
        self.lossless_panel.save_location()

        title = self.entry_title.get_text()
        title_formatted = format_title(title)

        addapp_bat = f"{os.path.dirname(self.file_path)}/faugus-{title_formatted}.bat"
        game_arguments = expand_path(self.entry_game_arguments.get_text())

        if self.addapp_enabled:
            write_addapp_bat(addapp_bat, self.file_path, self.addapp, self.addapp_delay, self.addapp_first, game_arguments)

        new_icon_path = f"{SHORTCUT_ICONS_DIR}/{title_formatted}.png"
        if os.path.isfile(self.icon_temp):
            os.rename(self.icon_temp, new_icon_path)
        if not os.path.exists(new_icon_path):
            new_icon_path = FAUGUS_PNG

        env_vars = []
        other_args = []
        for arg in self.launch_arguments.splitlines():
            arg = arg.strip()
            if not arg:
                continue
            if is_env_assignment(arg):
                env_vars.append(arg)
            else:
                other_args.append(arg)

        launch_arguments = expand_path(" ".join(env_vars + other_args))

        game_directory = os.path.dirname(self.file_path)

        command_parts = []

        if self.checkbox_sdl.get_active():
            command_parts.append("PROTON_PREFER_SDL=1")
        if self.checkbox_no_sleep.get_active():
            command_parts.append("NO_SLEEP=1")
        if self.checkbox_discord_rpc.get_active():
            command_parts.append("DISCORD_RPC=1")
        if self.checkbox_wayland.get_active():
            command_parts.append("PROTON_ENABLE_WAYLAND=1")
        if self.checkbox_wow64.get_active():
            command_parts.append("PROTON_USE_WOW64=1")
        if self.checkbox_optiscaler.get_active():
            command_parts.append("PROTON_USE_OPTISCALER=nightly")
        if self.combobox_gpu.get_active_id():
            command_parts.append(f"FAUGUS_GPU={self.combobox_gpu.get_active_id()}")
        if launch_arguments:
            command_parts.append(launch_arguments)
        command_parts.extend(build_lossless_env(self.lossless_enabled, self.lossless_multiplier, self.lossless_flow, self.lossless_performance, self.lossless_hdr, self.lossless_present))
        if self.checkbox_gamemode.get_active():
            command_parts.append("gamemoderun")
        if self.checkbox_mangohud.get_active():
            command_parts.append("mangohud")

        command_parts.append(f"'{UMU_RUN}'")

        if self.addapp_enabled:
            escaped_addapp_bat = addapp_bat.replace("'", "'\\''")
            command_parts.append(f"'{escaped_addapp_bat}'")
        elif self.file_path:
            escaped_file_path = self.file_path.replace("'", "'\\''")
            command_parts.append(f"'{escaped_file_path}'")

        if game_arguments:
            command_parts.append(f"{game_arguments}")

        command = ' '.join(command_parts)

        hook_args = ""
        if self.pre_launch:
            hook_args += f' --pre-launch {quote_desktop_exec_arg(self.pre_launch)}'
        if self.post_launch:
            hook_args += f' --post-launch {quote_desktop_exec_arg(self.post_launch)}'
        if self.checkbox_discord_rpc.get_active():
            hook_args += f' --title {quote_desktop_exec_arg(title)} --exe {quote_desktop_exec_arg(self.file_path)}'

        desktop_file_content = build_desktop_file_content(title, f"--run {quote_desktop_exec_arg(command)}{hook_args}", new_icon_path, game_directory)

        os.makedirs(APP_DIR, exist_ok=True)
        os.makedirs(DESKTOP_DIR, exist_ok=True)

        applications_shortcut_path = appmenu_shortcut_path(title_formatted)

        with open(applications_shortcut_path, 'w') as desktop_file:
            desktop_file.write(desktop_file_content)

        os.chmod(applications_shortcut_path, 0o755)

        desktop_shortcut_path = f"{DESKTOP_DIR}/{title_formatted}.desktop"
        shutil.copyfile(applications_shortcut_path, desktop_shortcut_path)
        os.chmod(desktop_shortcut_path, 0o755)

        self._cleanup_icon_temp()
        destroy_and_release(self)

    def set_image_shortcut_icon(self):
        texture = self.new_texture_from_image(FAUGUS_PNG_RASTER, 50, 50)
        return new_icon(texture)

    def on_button_shortcut_icon_clicked(self, widget):
        self.set_sensitive(False)

        path = self.file_path

        if os.path.isfile(path):
            os.makedirs(self.icon_directory, exist_ok=True)
            status = extract_ico(path, self.icon_converted)
            if status == "no_icons":
                self.button_shortcut_icon.set_child(self.set_image_shortcut_icon())

        choose_shortcut_icon(self)
        self.set_sensitive(True)

    def validate_fields(self):
        title = self.entry_title.get_text()
        self.entry_title.remove_css_class("entry")

        if not title:
            self.tab_buttons["general"].set_active(True)
            mark_invalid_widget(self.entry_title)
            return False

        if not self.lossless_panel.validate():
            self.tab_buttons["lossless"].set_active(True)
            return False

        return True


def main():
    suppress_adwaita_theme_warning()

    exec_path = sys.argv[1]

    cfg = ConfigManager()
    theme_engine = cfg.config.get('theme-engine', 'adwaita').strip('"')
    apply_theme_engine(theme_engine)
    apply_interface_customization(
        cfg.config.get('interface-theme', 'system'),
        cfg.get_accent_color(),
        theme_engine,
    )

    app = Gtk.Application(application_id="io.github.Faugus.faugus-launcher")

    def on_activate(app):
        win = CreateShortcut(exec_path)
        win.set_application(app)
        win.connect("destroy", lambda *a: app.quit())
        win.present()

    app.connect("activate", on_activate)
    app.run(None)


if __name__ == "__main__":
    main()
