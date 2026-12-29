import sys
import subprocess
import argparse
import fcntl
import re
import time
import shlex
import signal
import warnings
import socket
import struct
import json
import uuid
import zlib
from datetime import datetime

warnings.filterwarnings('ignore', category=DeprecationWarning)

from gi.repository import GLib, Gio
from threading import Thread, Event
from faugus.config_manager import *
from faugus.core import *
from faugus.ea_fix import *
from faugus.steam_setup import IS_STEAM_FLATPAK, aurelia_config_dir, steam_installed_game

GLib.set_prgname("io.github.Faugus.faugus-launcher")

os.makedirs(COMPATIBILITY_DIR, exist_ok=True)

_ = setup_gettext('faugus-launcher')

_env_set = set()
_child_only_env = {}


def set_env(key, value):
    os.environ[key] = value
    _env_set.add(key)


def set_child_env(key, value):
    _child_only_env[key] = value


def child_env():
    env = {**os.environ, **_child_only_env}
    env.pop("VK_LOADER_LAYERS_DISABLE", None)
    return env
 
def warm_up_gpu():
    import ctypes

    try:
        vulkan = ctypes.CDLL("libvulkan.so.1")

        class VkInstanceCreateInfo(ctypes.Structure):
            _fields_ = [
                ("sType", ctypes.c_int),
                ("pNext", ctypes.c_void_p),
                ("flags", ctypes.c_uint32),
                ("pApplicationInfo", ctypes.c_void_p),
                ("enabledLayerCount", ctypes.c_uint32),
                ("ppEnabledLayerNames", ctypes.c_void_p),
                ("enabledExtensionCount", ctypes.c_uint32),
                ("ppEnabledExtensionNames", ctypes.c_void_p),
            ]

        create_info = VkInstanceCreateInfo(
            sType=1, pNext=None, flags=0, pApplicationInfo=None,
            enabledLayerCount=0, ppEnabledLayerNames=None,
            enabledExtensionCount=0, ppEnabledExtensionNames=None
        )

        instance = ctypes.c_void_p()
        if vulkan.vkCreateInstance(ctypes.byref(create_info), None, ctypes.byref(instance)) != 0:
            return

        count = ctypes.c_uint32(0)
        vulkan.vkEnumeratePhysicalDevices(instance, ctypes.byref(count), None)
        vulkan.vkDestroyInstance(instance, None)
    except OSError:
        pass


NO_SPACE = re.compile(r"not enough (?:available )?(?:disk )?space|no space left on device|errno 28|os error 28", re.I)
NO_SPACE_SIZES = (
    re.compile(r"(?P<free>[\d.]+) GiB < (?P<needed>[\d.]+) GiB"),
    re.compile(r"needs (?P<needed>[\d.]+) GiB but only (?P<free>[\d.]+) GiB free"),
)

STATUS_LINE = re.compile(
    "Downloading|Updating|UMU-Launcher|Aurelia|Legendary|GOGDL|Battle.net|Epic Integration|BattlEye|Easy Anti-Cheat|Proton Voice Files|"
    "GE-Proton|Proton-CachyOS|DW-Proton|Proton-Wineland|steamrt3|steamrt4|SteamLinuxRuntime"
)


DISCORD_FALLBACK_CLIENT_ID = "1566097048770707516"
DISCORD_DETECTABLE_URL = "https://discord.com/api/v10/applications/detectable"
DISCORD_DETECTABLE_CACHE = os.path.join(FAUGUS_LAUNCHER_SHARE_DIR, "discord-detectable.json")
DISCORD_IPC_DIRS = (
    "",
    "app/com.discordapp.Discord",
    "app/com.discordapp.DiscordCanary",
    "app/dev.vencord.Vesktop",
    ".flatpak/com.discordapp.Discord/xdg-run",
    ".flatpak/dev.vencord.Vesktop/xdg-run",
    "snap.discord",
    "snap.discord-canary",
)


def discord_frame(opcode, payload):
    data = json.dumps(payload).encode()
    return struct.pack("<II", opcode, len(data)) + data


def discord_connect(client_id):
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime_dir:
        return None
    for directory in DISCORD_IPC_DIRS:
        for index in range(10):
            path = os.path.join(runtime_dir, directory, f"discord-ipc-{index}")
            if not os.path.exists(path):
                continue
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(3)
            try:
                sock.connect(path)
                sock.sendall(discord_frame(0, {"v": 1, "client_id": client_id}))
                if not sock.recv(8):
                    raise OSError
                sock.recv(65536)
                return sock
            except OSError:
                sock.close()
    return None


def discord_load_detectable():
    try:
        if time.time() - os.path.getmtime(DISCORD_DETECTABLE_CACHE) < 7 * 86400:
            with open(DISCORD_DETECTABLE_CACHE, encoding="utf-8") as f:
                return json.load(f)
    except (OSError, ValueError):
        pass
    try:
        import urllib.request
        request = urllib.request.Request(DISCORD_DETECTABLE_URL, headers={"User-Agent": "Faugus-Launcher"})
        with urllib.request.urlopen(request, timeout=15) as response:
            apps = json.load(response)
    except (OSError, ValueError):
        try:
            with open(DISCORD_DETECTABLE_CACHE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}
    index = {}
    for app in apps:
        for exe in app.get("executables", []):
            if exe.get("os") not in ("win32", "linux"):
                continue
            name = exe["name"].lower().lstrip(">")
            index.setdefault(name.rsplit("/", 1)[-1], []).append(
                [name, app["id"], app["name"], bool(exe.get("is_launcher"))]
            )
    try:
        with open(DISCORD_DETECTABLE_CACHE, "w", encoding="utf-8") as f:
            json.dump(index, f)
    except OSError:
        pass
    return index


def discord_find_game(index):
    import psutil
    found = None
    for proc in psutil.process_iter(["name", "cmdline"]):
        cmdline = proc.info["cmdline"] or []
        candidates = [proc.info["name"] or ""]
        if cmdline:
            candidates.append(cmdline[0])
        for candidate in candidates:
            normalized = candidate.replace("\\", "/").lower()
            entries = index.get(normalized.rsplit("/", 1)[-1], [])
            if not entries:
                continue
            paths = [normalized]
            if "/" not in normalized:
                try:
                    paths.append(proc.cwd().lower() + "/" + normalized)
                except (psutil.Error, OSError):
                    pass
            for suffix, app_id, name, launcher in entries:
                if any(path == suffix or path.endswith("/" + suffix) for path in paths):
                    if found is None or (found[2] and not launcher):
                        found = [app_id, name, launcher]
    return found


class FaugusRun:
    def __init__(self, message, command=None, pre_launch="", post_launch="", gameid="", with_logs=False, title="", exe=""):
        self.message = message
        self.command = command
        self.pre_launch = pre_launch
        self.post_launch = post_launch
        self.gameid = gameid
        self.title = title
        self.exe = exe.replace("\\", "/").rsplit("/", 1)[-1].lower()
        self.discord_socket = None
        self.discord_icon = None
        self.discord_stop = Event()
        self.logging_enabled = with_logs
        self.process = None
        self.splash_process = None
        self.splash_allowed = False
        self.steam_runtime_installed = False
        self.proton_latest = None
        self.proton_exists = False
        self.epic_app = ""
        self.gog_app = ""
        self.bnet_app = ""
        self.bnet_license = ""
        self.steam_app = ""
        self.store_progress = None
        self.store_process = None
        self.store_stopped = False
        self.store_repair = False
        self.store_update = False
        self.components = []
        self.update_fd = None
        self.update_state = {"active": True, "status": _("Updating"), "detail": "", "fraction": None}
        self.update_saved = 0
        self.gog_saves = []
        self.epic_save = ""

        self.load_config()
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, lambda: self.on_process_exit(None, None))

    def run(self):
        self.process_thread = Thread(target=self.start_process)

        def start_thread():
            self.process_thread.start()
            return False

        self.loop = GLib.MainLoop()
        GLib.idle_add(start_thread)
        self.loop.run()

        self.process_thread.join()
        if self.store_update:
            self.finish_update_turn()
        sys.exit(0)

    def start_process(self):
        if self.show_donate and not self.store_update:
            if self.playtime >= 14400:
                current_month = GLib.DateTime.new_now_local().format("%Y-%m")

                if self.cfg.config.get("donate-last", "") != current_month:
                    self.show_donate_dialog()
                    self.cfg.set_value("donate-last", current_month)
                    self.cfg.save_config()

        set_env("PROTON_EAC_RUNTIME", EAC_DIR)
        set_env("PROTON_BATTLEYE_RUNTIME", BE_DIR)
        set_env("PROTON_VOICE_FILES", VOICES_DIR)

        set_env("UMU_USE_STEAM", "1")
        set_env("UMU_CONTAINER_NSENTER", "1")

        self.extract_env_from_message()
        self.epic_app = os.environ.pop("EPIC_APP", "")
        _env_set.discard("EPIC_APP")
        self.gog_app = os.environ.pop("GOG_APP", "")
        self.bnet_app = os.environ.pop("BNET_APP", "")
        self.bnet_license = os.environ.pop("BNET_LICENSE", "")
        self.steam_app = os.environ.pop("STEAM_APP", "")
        _env_set.discard("STEAM_APP")
        _env_set.discard("GOG_APP")
        self.cloud_saves = os.environ.pop("CLOUD_SAVES", "")
        _env_set.discard("CLOUD_SAVES")
        self.dlcs = os.environ.pop("DLCS", "")
        _env_set.discard("DLCS")
        update_launch = os.environ.pop("GAME_UPDATE", "")
        _env_set.discard("GAME_UPDATE")
        self.skip_update = not self.store_update and bool(
            os.environ.get("FAUGUS_DISABLE_UPDATES") or update_launch == "0" or (not update_launch and not self.automatic_updates))

        if self.store_update:
            self.load_env_from_file()
            self.execute_final_command()
            return

        gpu = next((g for g in get_gpus() if g["slot"] == os.environ.get("FAUGUS_GPU")), None)
        if gpu:
            set_child_env("DRI_PRIME", "pci-" + gpu["slot"].replace(":", "_").replace(".", "_"))
            set_child_env("MESA_VK_DEVICE_SELECT", "{}:{}".format(gpu["vendor"], gpu["device"]))
            set_child_env("MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE", "1")
            if gpu["vendor"] == "10de":
                set_child_env("__NV_PRIME_RENDER_OFFLOAD", "1")
                set_child_env("__GLX_VENDOR_LIBRARY_NAME", "nvidia")
                set_child_env("__VK_LAYER_NV_optimus", "NVIDIA_only")
            else:
                set_child_env("__GLX_VENDOR_LIBRARY_NAME", "mesa")
            GLib.idle_add(warm_up_gpu)

        if os.environ.get("FAUGUS_LOG") == "1":
            self.logging_enabled = True

        self.splash_allowed = self.splash_window_enabled and self.automatic_updates and not os.environ.get("DISABLE_UMU") and not os.environ.get("FAUGUS_DISABLE_UPDATES")

        if os.environ.get("PROTONPATH") == "Steam":
            subprocess.Popen(self.message, shell=True, env=child_env())

            def update_ui():
                if self.splash_allowed:
                    self.splash_label(_("Starting Steam game..."))
                return False

            GLib.idle_add(update_ui)

            def close_app():
                self.loop.quit()
                sys.exit()

            GLib.timeout_add(5000, close_app)
            return

        if os.environ.get("LSFG_LEGACY") or os.environ.get("LSFGVK_ENV"):
            if self.lossless_location:
                set_env("LSFG_DLL_PATH", self.lossless_location)
                set_env("LSFGVK_DLL_PATH", self.lossless_location)

        if self.logging_enabled:
            self.log_dir = os.environ.get("LOG_DIR") or "default"

        if not os.environ.get("PROTONPATH") == "umu-sniper":
            if self.logging_enabled:
                set_env("UMU_LOG", "1")

                target_dir = f"{LOGS_DIR}/{self.log_dir}"
                set_env("PROTON_LOG_DIR", target_dir)
                set_env("PROTON_LOG", "1")

                if os.path.exists(target_dir):
                    for file in os.listdir(target_dir):
                        if "steam" in file or "proton" in file:
                            os.remove(f"{target_dir}/{file}")

        if not os.environ.get("WINEPREFIX") and not os.environ.get("DISABLE_UMU"):
            if not os.environ.get("PROTONPATH") in ["umu-steamrt4", "umu-sniper", "umu-soldier", "umu-scout", "umu-host"]:
                set_env("WINEPREFIX", f"{self.default_prefix}/default")
                set_env("PROTONPATH", f"{resolve_protonpath(self.default_runner)}")

        protonpath = os.environ.get("PROTONPATH")
        if protonpath and protonpath not in ["Proton-GE Latest", "Proton-CachyOS Latest", "DW-Proton Latest", "Proton-Wineland Latest", "umu-steamrt4", "umu-sniper", "umu-soldier", "umu-scout", "umu-host"]:
            if protonpath == "Proton-CachyOS (System)" and not os.path.exists(PROTON_CACHYOS):
                self.close_splash_window()
                self.show_error_dialog(protonpath)
            elif protonpath == "Linux-Native":
                pass
            elif protonpath == "Steam":
                pass
            else:
                protonpath_path = find_compatibilitytool(protonpath)
                if protonpath_path is None:
                    self.close_splash_window()
                    self.show_error_dialog(protonpath)
        latest_flags = {
            "Proton-GE Latest": "--ge",
            "Proton-CachyOS Latest": "--cachyos",
            "DW-Proton Latest": "--dw",
            "Proton-Wineland Latest": "--wineland",
        }
        if protonpath in latest_flags:
            self.proton_latest = latest_flags[protonpath]
            self.proton_exists = find_compatibilitytool(protonpath) is not None

        if protonpath:
            protonpath_path = find_compatibilitytool(protonpath)
            if protonpath in latest_flags:
                protonpath_path = protonpath_path or COMPATIBILITY_DIR / protonpath
            if protonpath_path:
                set_env("PROTONPATH", str(protonpath_path))

        if protonpath and "wineland" in protonpath.lower():
            os.environ.pop("PROTON_ENABLE_WAYLAND", None)
            _env_set.discard("PROTON_ENABLE_WAYLAND")

        windows = bool(protonpath) and protonpath not in [
            "umu-steamrt4", "umu-sniper", "umu-soldier", "umu-scout", "umu-host", "Linux-Native"]
        component_files = {
            "umu": [UMU_RUN],
            "anticheat": [EAC_DIR, BE_DIR],
            "voices": [os.path.join(VOICES_DIR, "en_US-libritts_r-medium.onnx")],
            "legendary": [LEGENDARY],
            "gogdl": [GOGDL],
            "lazypeon": [LAZYPEON],
            "aurelia": [AURELIA],
            "epic-integration": [FAKE_EPIC_EXE],
        }
        self.components = [name for name, wanted in (
            ("umu", not os.environ.get("DISABLE_UMU")),
            ("anticheat", windows),
            ("voices", windows),
            ("legendary", bool(self.epic_app)),
            ("gogdl", bool(self.gog_app)),
            ("lazypeon", bool(self.bnet_app)),
            ("aurelia", bool(self.steam_app)),
            ("epic-integration", bool(self.epic_app) and windows),
        ) if wanted]
        self.components_exists = all(os.path.exists(f) for name in self.components for f in component_files[name])

        env_from_file = self.load_env_from_file()
        if env_from_file:
            print("\n=== GLOBAL ENVIRONMENT VARIABLES ===")
            for key in sorted(env_from_file):
                print(f"{key}={env_from_file[key]}")

        print("\n=== ENVIRONMENT VARIABLES ===")
        for key in sorted(_env_set):
            print(f"{key}={os.environ.get(key)}")
        for key in sorted(_child_only_env):
            print(f"{key}={_child_only_env[key]}")

        print("\n=== UMU-LAUNCHER COMMAND ===")
        print(f"{self.message}\n")

        self.execute_final_command()

    def execute_final_command(self):

        def start_and_watch(cmd, is_game=False):
            log_file = None
            if self.logging_enabled:
                log_path = Path(LOGS_DIR) / self.log_dir
                log_path.mkdir(parents=True, exist_ok=True)
                log_file = open(log_path / "umu.log", "a", encoding="utf-8")

            process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                bufsize=8192, text=True, start_new_session=is_game or self.store_progress is not None,
                env=child_env()
            )
            if self.store_progress is not None:
                self.store_process = process

            def watch_stream(stream, lf=None):
                for line in iter(stream.readline, ""):
                    clean_line = re.sub(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])', '', line).strip()

                    if lf:
                        lf.write(f"{clean_line}\n")
                        lf.flush()

                    self.check_game_output(clean_line)

                    if clean_line.startswith("PROGRESS "):
                        continue

                    if os.environ.get("GAMEID") == "winetricks-gui":
                        self.write_winetricks_log(clean_line)
                    else:
                        print(line, end="")
                stream.close()

            threads = [
                Thread(target=watch_stream, args=(process.stdout, log_file), daemon=True),
                Thread(target=watch_stream, args=(process.stderr, log_file), daemon=True)
            ]
            for t in threads: t.start()

            if is_game:
                self.process = process
                GLib.child_watch_add(GLib.PRIORITY_DEFAULT, process.pid, self.on_process_exit)
                Thread(target=self._watch_game_process, daemon=True).start()
                if self.start_time == sys.maxsize:
                    Thread(target=self._watch_game_start, daemon=True).start()
                self.progress_save_source = GLib.timeout_add_seconds(30, self._save_progress_tick)
                if self.gameid:
                    self._mark_running(True)
                    if os.environ.get("DISCORD_RPC"):
                        Thread(target=self._discord_start, daemon=True).start()
                    try:
                        os.remove(stop_request_path(self.gameid))
                    except FileNotFoundError:
                        pass
                    GLib.timeout_add_seconds(1, self._check_stop_request)
                if log_file:
                    def close_log_later():
                        for t in threads:
                            t.join()
                        log_file.flush()
                        log_file.close()
                    Thread(target=close_log_later, daemon=True).start()
            else:
                process.wait()
                for t in threads: t.join(timeout=1)
                if log_file:
                    log_file.close()
            return process

        self.inhibit_handle = None
        self.inhibit_bus = None
        self.inhibit_fd = None
        if os.environ.get("NO_SLEEP") and not self.store_update:
            try:
                self.inhibit_bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                result = self.inhibit_bus.call_sync(
                    "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
                    "org.freedesktop.portal.Inhibit", "Inhibit",
                    GLib.Variant("(sua{sv})", ("", 4 | 8, {"reason": GLib.Variant("s", "Game is running")})),
                    GLib.VariantType("(o)"), Gio.DBusCallFlags.NONE, -1, None,
                )
                self.inhibit_handle = result.unpack()[0]
            except GLib.Error as e:
                print(f"Failed to inhibit sleep via portal: {e}")
                try:
                    result, fd_list = Gio.bus_get_sync(Gio.BusType.SYSTEM, None).call_with_unix_fd_list_sync(
                        "org.freedesktop.login1", "/org/freedesktop/login1",
                        "org.freedesktop.login1.Manager", "Inhibit",
                        GLib.Variant("(ssss)", ("sleep:idle", "Faugus Launcher", "Game is running", "block")),
                        GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, -1, None, None,
                    )
                    self.inhibit_fd = fd_list.steal_fds()[result.unpack()[0]]
                except GLib.Error as e:
                    print(f"Failed to inhibit sleep via logind: {e}")

        self.steam_runtime_installed = any(
            os.path.isdir(PathManager.user_data("umu", name)) for name in ("steamrt3", "steamrt4")
        )

        cmds_to_run = []
        is_sniper = os.environ.get("PROTONPATH") == "umu-sniper"
        force_off = not self.store_update and (os.environ.get("FAUGUS_DISABLE_UPDATES") or not self.automatic_updates)
        if self.components and (not force_off or not self.components_exists):
            cmds_to_run.append([sys.executable, "-m", "faugus.components", *self.components])

        if not is_sniper and not self.store_update:
            if force_off: set_env("UMU_RUNTIME_UPDATE", "0")
            if self.proton_latest and (not force_off or not self.proton_exists):
                cmds_to_run.append([sys.executable, "-m", "faugus.proton_downloader", self.proton_latest])

        for cmd in cmds_to_run:
            start_and_watch(cmd)

        if (self.epic_app and not self.prepare_epic_game(start_and_watch)) or \
                (self.gog_app and not self.prepare_gog_game(start_and_watch)) or \
                (self.bnet_app and not self.prepare_bnet_game(start_and_watch, force_off)) or \
                (self.steam_app and not self.prepare_steam_game(start_and_watch)):
            def finish():
                self.close_splash_window()
                self.loop.quit()
                return False

            GLib.idle_add(finish)
            return

        if self.pre_launch:
            try:
                subprocess.Popen(self.pre_launch, shell=True, env=child_env())
            except Exception as e:
                print(f"Error running pre-launch command: {e}")

        game_cmd = shlex.split(self.message)
        self.start_time = sys.maxsize if self.steam_app or UMU_RUN in game_cmd else time.time()

        self.cfg_playtime_baseline = self.playtime
        self.game_playtime_baseline = 0
        if self.gameid:
            for saved_game in load_json_file(GAMES_JSON, []):
                if saved_game.get("gameid") == self.gameid:
                    self.game_playtime_baseline = saved_game.get("playtime", 0)
                    break

        start_and_watch(game_cmd, is_game=True)

    def show_donate_dialog(self):
        result = subprocess.run(
            [sys.executable, "-m", "faugus.runner", "--donate"],
            stdout=subprocess.PIPE, text=True, env=child_env(),
        )
        if result.stdout.strip() == "checked":
            self.cfg.set_value("show-donate", False)
            self.cfg.save_config()

    def clear_stop_request(self):
        try:
            os.remove(stop_request_path(self.gameid))
            return True
        except FileNotFoundError:
            return False

    def store_library(self, field):
        return expand_path((load_game_from_json(self.gameid) or {}).get(field, ""))

    def show_store_status(self, status, progress=True, stoppable=False, title=True):
        def update():
            self.splash_label(status + "\\n" + self.title if title else status)
            if progress:
                self.show_progress()
            else:
                self.hide_progress()
            if stoppable:
                self.splash_send("STOPPABLE")
            return False

        GLib.idle_add(update)

    def run_store_command(self, start_and_watch, command):
        self.store_progress = {}
        self.store_space = None
        process = start_and_watch(command)
        error = epic_error("\n".join(self.store_progress.get("errors", [])))
        self.store_progress = None
        self.store_process = None
        return process, error

    def check_store_space(self, text):
        if not NO_SPACE.search(text):
            return
        sizes = next((match for match in (pattern.search(text) for pattern in NO_SPACE_SIZES) if match), None)
        if sizes:
            self.store_space = tuple(int(float(sizes.group(key)) * 1024 ** 3) for key in ("needed", "free"))
        elif self.store_space is None:
            self.store_space = ()

    def show_install_failure(self, error):
        if self.store_space is None:
            self.show_message(_("Failed to install %s") % self.title, error)
        elif self.store_space:
            needed, free = (GLib.format_size(size) for size in self.store_space)
            self.show_message(_("Not enough space to install %s") % self.title,
                              _("It needs %s, but only %s is free.") % (needed, free))
        else:
            self.show_message(_("Not enough space to install %s") % self.title)

    def installed_in_library(self, installed, library):
        path = os.path.normpath(installed.get("install_path", ""))
        return os.path.isdir(path) and (not library or os.path.normpath(library) in (path, os.path.dirname(path)))

    def store_install_candidates(self, library, folder):
        candidates = [os.path.join(library, folder)]
        if os.path.basename(os.path.normpath(library)) == folder:
            candidates.append(library)
        return candidates

    def show_repair_result(self, failed, error):
        if failed:
            self.show_message(_("Failed to repair %s") % self.title, error)
        else:
            self.show_message(_("%s was repaired") % self.title)

    def finish_store_update(self, failed, error):
        if failed:
            print(f"Failed to update {self.title}: {error}", file=sys.stderr)
            if not self.update_quiet:
                subprocess.Popen([sys.executable, "-m", "faugus.runner", "--dialog", _("Failed to update %s") % self.title,
                                  "--dialog-detail", error], env=child_env(), start_new_session=True)
        else:
            save_available_updates({self.gameid: False})
            if os.fstat(self.update_fd).st_nlink:
                os.remove(os.path.join(UPDATES_DIR, self.gameid))
        return False

    def insert_game_command(self, exe, arguments, wrapper=None):
        self.exe = os.path.basename(exe).lower()
        tokens = shlex.split(self.message)
        position = tokens.index(UMU_RUN) + 1 if UMU_RUN in tokens else len(tokens)
        tokens[position:position] = ([wrapper] if wrapper else []) + [exe] + arguments
        self.message = shlex.join(tokens)
        return True

    def prepare_epic_game(self, start_and_watch):
        self.clear_stop_request()
        library = self.store_library("epic_library")
        installed = epic_installed_game(self.epic_app)
        if installed and not self.installed_in_library(installed, library):
            subprocess.run([LEGENDARY, "-y", "uninstall", self.epic_app, "--keep-files", "--skip-uninstaller"],
                           capture_output=True, env=child_env())
            installed = None
        installed = installed or self.import_epic_game(start_and_watch, library)
        command = None
        if not installed:
            command = [LEGENDARY, "-y", "install", self.epic_app, "--skip-sdl", "--skip-dlcs"]
            if library:
                os.makedirs(library, exist_ok=True)
                command += ["--base-path", library]
            self.show_store_status(_("Installing"))
        elif self.store_repair:
            command = [LEGENDARY, "-y", "repair", self.epic_app, "--skip-sdl", "--skip-dlcs"]
        elif not self.skip_update:
            command = [LEGENDARY, "-y", "update", self.epic_app, "--skip-sdl", "--skip-dlcs"]

        if command:
            error = self.run_store_command(start_and_watch, command)[1]
            if self.store_stopped or self.clear_stop_request():
                return False
            if not epic_installed_game(self.epic_app):
                self.show_install_failure(error)
                return False
            for dlc, version in epic_owned_dlcs(self.epic_app).items():
                installed_dlc = epic_installed_game(dlc)
                if not installed_dlc:
                    if self.store_repair or not self.dlcs:
                        continue
                elif not self.store_repair and installed_dlc["version"] == version and not installed_dlc.get("needs_verification"):
                    continue
                action = "repair" if self.store_repair else "install"
                dlc_error = self.run_store_command(start_and_watch, [LEGENDARY, "-y", action, dlc, "--skip-sdl"])[1]
                if self.store_stopped or self.clear_stop_request():
                    return False
                error = error or dlc_error
            if self.store_repair:
                self.show_repair_result(error, error)
                return False
            if self.store_update:
                return self.finish_store_update(error, error)
            if not installed:
                self.show_store_status(_("Installed"), progress=False)

        installed = epic_installed_game(self.epic_app)
        self.setup_epic_prefix(start_and_watch, installed)
        self.epic_save = self.epic_save_path(installed) if self.cloud_saves else ""
        if self.epic_save:
            if self.splash_process or self.splash_allowed:
                self.show_store_status(_("Syncing saves"))
            self.sync_epic_saves("--skip-upload")

        params = None
        error = ""
        for offline in ([], ["--offline"]):
            result = subprocess.run(
                [LEGENDARY, "launch", self.epic_app, "--json", "--skip-version-check"] + offline,
                capture_output=True, text=True, env=child_env(),
            )
            try:
                params = json.loads(result.stdout)
                break
            except ValueError:
                error = error or epic_error(result.stderr)

        if not params:
            self.show_message(_("Failed to launch %s") % self.title, error)
            return False

        exe = os.path.join(params.get("game_directory", ""), params.get("game_executable", ""))
        arguments = params.get("game_parameters", []) + params.get("user_parameters", []) + params.get("egl_parameters", [])
        for key, value in params.get("environment", {}).items():
            set_env(key, value)
        working_directory = params.get("working_directory") or params.get("game_directory")
        if working_directory and os.path.isdir(working_directory):
            os.chdir(working_directory)
        metadata = load_json_file(os.path.join(LEGENDARY_CONFIG, "metadata", f"{self.epic_app}.json"), {})
        wrapper = None
        if metadata.get("metadata", {}).get("developer") == "Rockstar Games" and os.path.exists(FAKE_EPIC_EXE):
            wrapper = FAKE_EPIC_EXE
        return self.insert_game_command(exe, arguments, wrapper)

    def setup_epic_prefix(self, start_and_watch, installed):
        prefix = os.environ.get("WINEPREFIX")
        tokens = shlex.split(self.message)
        if not prefix or UMU_RUN not in tokens:
            return
        marker = os.path.join(prefix, "faugus_epic_games.json")
        done = load_json_file(marker, [])
        if self.epic_app in done:
            return
        runner = tokens[:tokens.index(UMU_RUN) + 1]
        self.show_store_status(_("Installing prerequisites"))
        self.run_store_command(start_and_watch, runner + ["reg", "add", "HKEY_CLASSES_ROOT\\com.epicgames.launcher", "/f"])
        prereq = installed.get("prereq_info") or {}
        if prereq.get("path"):
            exe = os.path.join(installed["install_path"], prereq["path"].replace("\\", "/"))
            self.run_store_command(start_and_watch, runner + [exe] + shlex.split(prereq.get("args") or ""))
        os.makedirs(prefix, exist_ok=True)
        with open(marker, "w") as f:
            json.dump(done + [self.epic_app], f)

    def epic_save_path(self, installed):
        prefix = os.environ.get("WINEPREFIX")
        metadata = load_json_file(os.path.join(LEGENDARY_CONFIG, "metadata", f"{self.epic_app}.json"), {})
        path = metadata.get("metadata", {}).get("customAttributes", {}).get("CloudSaveFolder", {}).get("value")
        if not prefix or not path:
            return ""
        user = os.path.join(prefix, "drive_c", "users", "steamuser")
        variables = {
            "installdir": installed["install_path"],
            "epicid": load_json_file(os.path.join(LEGENDARY_CONFIG, "user.json"), {}).get("account_id", ""),
            "appdata": os.path.join(user, "AppData", "Local"),
            "userdir": os.path.join(user, "Documents"),
            "userprofile": user,
            "usersavedgames": os.path.join(user, "Saved Games"),
        }
        path = re.sub(r"\{(\w+)\}", lambda match: variables.get(match.group(1).lower(), match.group(0)), path.replace("\\", "/"))
        return "" if "{" in path or "%" in path else os.path.normpath(path)

    def sync_epic_saves(self, action):
        command = [LEGENDARY, "-y", "sync-saves", self.epic_app, "--save-path", self.epic_save]
        check = subprocess.run(command + ["--skip-upload", "--skip-download"], capture_output=True, text=True, env=child_env())
        print(check.stderr, end="")
        cloud_newer = "Cloud save for" in check.stderr
        local_newer = "Local save for" in check.stderr
        if check.returncode != 0 or not (cloud_newer or local_newer):
            return
        if action == "--skip-download" and local_newer:
            choice = action
        elif "save date: N/A" not in check.stderr:
            choice = self.ask_save_conflict()
        elif action == "--skip-upload" and cloud_newer:
            choice = action
        else:
            return
        result = subprocess.run(command + [choice], capture_output=True, text=True, env=child_env())
        print(result.stderr, end="")

    def import_epic_game(self, start_and_watch, library):
        if not library:
            return None
        metadata = load_json_file(os.path.join(LEGENDARY_CONFIG, "metadata", f"{self.epic_app}.json"), {})
        folder = metadata.get("metadata", {}).get("customAttributes", {}).get("FolderName", {}).get("value") or self.epic_app
        for path in self.store_install_candidates(library, folder):
            if os.path.isdir(path):
                self.run_store_command(start_and_watch, [LEGENDARY, "-y", "import", self.epic_app, path, "--with-dlcs"])
                installed = epic_installed_game(self.epic_app)
                if installed:
                    return installed
        return None

    def prepare_bnet_game(self, start_and_watch, force_off):
        self.clear_stop_request()
        library = self.store_library("bnet_library") or os.path.expanduser("~/Games")
        installed = bnet_installed_game(self.bnet_app)
        if installed and not self.installed_in_library(installed, library):
            subprocess.run([LAZYPEON, "uninstall", self.bnet_app, "--keep-files"], capture_output=True, env=child_env())
            installed = None
        installed = installed or self.import_bnet_game(start_and_watch, library)
        command = None
        if not installed:
            os.makedirs(library, exist_ok=True)
            command = [LAZYPEON, "install", self.bnet_app, "--base-path", library]
            self.show_store_status(_("Installing"))
        elif self.store_repair:
            command = [LAZYPEON, "repair", self.bnet_app]
            self.show_store_status(_("Verifying"), stoppable=True)
        elif not self.skip_update:
            command = [LAZYPEON, "update", self.bnet_app]

        if command:
            process, error = self.run_store_command(start_and_watch, command)
            if self.store_stopped or self.clear_stop_request():
                return False
            if self.store_repair:
                self.show_repair_result(process.returncode != 0, error)
                return False
            if self.store_update:
                return self.finish_store_update(process.returncode != 0, error)
            if not bnet_installed_game(self.bnet_app):
                self.show_install_failure(error)
                return False
            if not installed:
                self.show_store_status(_("Installed"), progress=False)

        prefix = os.environ.get("WINEPREFIX", "")
        params = None
        error = ""
        for offline in ([["--offline"]] if force_off else [[], ["--offline"]]):
            command = [LAZYPEON, "launch", self.bnet_app, "--json"] + (["--prefix", prefix] if prefix else []) + offline
            if self.bnet_license:
                command += ["--license", self.bnet_license]
            result = subprocess.run(command, capture_output=True, text=True, env=child_env())
            for _attempt in range(3):
                page = epic_error(result.stderr)
                if not page.startswith(("CHECKPOINT ", "SIGN_IN ")):
                    break
                dialog = [sys.executable, "-m", "faugus.launcher", "--bnet-login"]
                checkpoint = page.startswith("CHECKPOINT ")
                if checkpoint:
                    dialog.append(page.split(" ", 1)[1].strip())
                answer = subprocess.run(dialog, stdout=subprocess.PIPE, text=True, env=subprocess_env())
                if answer.returncode != 0:
                    break
                login = ["--login", answer.stdout.split()[-1]] if checkpoint and answer.stdout.split() else []
                result = subprocess.run(command + login, capture_output=True, text=True, env=child_env())
            print(result.stderr, end="")
            try:
                params = json.loads(result.stdout)
                break
            except ValueError:
                error = error or epic_error(result.stderr)

        if not params:
            self.show_message(_("Failed to launch %s") % self.title, error)
            return False

        registry = params.get("registry_file")
        tokens = shlex.split(self.message)
        if registry and UMU_RUN in tokens:
            runner = tokens[:tokens.index(UMU_RUN) + 1]
            self.run_store_command(start_and_watch, runner + ["regedit", "/S", "Z:" + registry.replace("/", "\\")])
        if registry:
            try:
                os.remove(registry)
            except OSError:
                pass

        working_directory = params.get("working_directory") or params.get("game_directory")
        if working_directory and os.path.isdir(working_directory):
            os.chdir(working_directory)
        return self.insert_game_command(params.get("game_executable", ""), params.get("game_parameters", []))

    def import_bnet_game(self, start_and_watch, library):
        if not library:
            return None
        result = subprocess.run([LAZYPEON, "info", self.bnet_app, "--json"], capture_output=True, text=True, env=child_env())
        try:
            folder = json.loads(result.stdout).get("folder_name") or self.bnet_app
        except (ValueError, AttributeError):
            return None
        for path in self.store_install_candidates(library, folder):
            if os.path.isdir(path):
                self.run_store_command(start_and_watch, [LAZYPEON, "import", self.bnet_app, path])
                installed = bnet_installed_game(self.bnet_app)
                if installed:
                    return installed
        return None

    def missing_steam_dlcs(self):
        dlcs = (aurelia_output([AURELIA, "--json", "dlc", self.steam_app]) or {}).get("dlc") or []
        missing = {dlc["app_id"] for dlc in dlcs if dlc.get("owned") and not dlc.get("installed")}
        if not missing:
            return []
        preview = aurelia_output([AURELIA, "--json", "install", self.steam_app, "--platform", "windows", "--dry-run"]) or {}
        return [str(dlc["app_id"]) for dlc in preview.get("dlcs") or [] if dlc["app_id"] in missing]

    def prepare_steam_game(self, start_and_watch):
        self.clear_stop_request()
        installed = steam_installed_game(self.steam_app)
        command = None
        if not installed:
            command = [AURELIA, "--json", "install", self.steam_app, "--platform", "windows"]
            library = self.store_library("steam_library")
            if library:
                command += ["--library", library]
            if not self.dlcs:
                command.append("--skip-dlcs")
            self.show_store_status(_("Installing"))
        elif self.store_repair:
            command = [AURELIA, "--json", "verify", self.steam_app]
            self.show_store_status(_("Verifying"), stoppable=True)
        elif not self.skip_update:
            command = [AURELIA, "--json", "update", self.steam_app]

        if command:
            process, error = self.run_store_command(start_and_watch, command)
            if self.store_stopped or self.clear_stop_request():
                return False
            if self.store_repair:
                self.show_repair_result(process.returncode != 0, error)
                return False
            if not steam_installed_game(self.steam_app):
                self.show_install_failure(error)
                return False
            for dlc in self.missing_steam_dlcs() if installed and self.dlcs else []:
                self.run_store_command(start_and_watch, [AURELIA, "--json", "install", dlc])
                if self.store_stopped or self.clear_stop_request():
                    return False
            if self.store_update:
                return self.finish_store_update(process.returncode != 0, error)
            if not installed:
                self.show_store_status(_("Installed"), progress=False)

        if self.cloud_saves and (self.splash_process or self.splash_allowed):
            self.show_store_status(_("Syncing saves"), title=False)
        tokens = shlex.split(self.message)
        position = tokens.index(UMU_RUN) if UMU_RUN in tokens else len(tokens)
        arguments = shlex.join(tokens[position + 1:])
        prefix = expand_path((load_game_from_json(self.gameid) or {}).get("prefix", ""))
        options = ["--prefix", prefix] if prefix else ["--no-prefix"]
        options += ["--launch-options", "%command% " + arguments] if arguments else ["--no-launch-options"]
        options += ["--cloud-sync", "on" if self.cloud_saves else "off"]
        subprocess.run([AURELIA, "config", "game", self.steam_app] + options, capture_output=True, env=child_env())

        targets = (aurelia_output([AURELIA, "--json", "launch-targets", self.steam_app]) or {}).get("targets") or []
        native = any(target.get("default") and target.get("platform") == "linux"
                     for target in targets if isinstance(target, dict))
        play = [AURELIA, "play", self.steam_app, "--no-update"]
        protonpath = os.environ.get("PROTONPATH", "")
        if not native and protonpath:
            play += ["--proton", os.path.basename(protonpath.rstrip("/"))]
        if IS_FLATPAK:
            env = {key: os.environ[key] for key in _env_set if key in os.environ}
            env.update(_child_only_env)
            env["AURELIA_CONFIG_DIR"] = aurelia_config_dir()
            env["AURELIA_DAEMON_SOCKET"] = os.environ["AURELIA_DAEMON_SOCKET"]
            play = ["flatpak-spawn", "--host"] + [f"--env={key}={value}" for key, value in env.items()] + play
        else:
            set_env("AURELIA_NO_DAEMON", "1")
        self.message = shlex.join(tokens[:position] + play)
        return True

    def prepare_gog_game(self, start_and_watch):
        self.clear_stop_request()
        library = self.store_library("gog_library") or os.path.expanduser("~/Games")
        gogdl = [GOGDL, "--auth-config-path", GOG_AUTH]
        installed = gog_installed_game(self.gog_app)
        if installed and not self.installed_in_library(installed, library):
            installed = set_gog_installed(self.gog_app)
        folder = ""
        if not installed:
            result = subprocess.run(gogdl + ["info", self.gog_app, "--platform", "windows"],
                                    capture_output=True, text=True, env=child_env())
            try:
                folder = json.loads(result.stdout).get("folder_name", "")
            except (ValueError, AttributeError):
                self.show_message(_("Failed to install %s") % self.title, epic_error(result.stderr))
                return False
            installed = self.import_gog_game(library, folder)

        missing_manifest = bool(installed) and not self.gog_manifest()
        restored = missing_manifest and self.restore_gog_manifest(gogdl, installed["install_path"])
        command = None
        if not installed:
            os.makedirs(library, exist_ok=True)
            command = gogdl + ["download", self.gog_app, "--platform", "windows", "--path", library]
            if self.dlcs:
                command.append("--with-dlcs")
            self.show_store_status(_("Installing"))
        elif self.store_repair or restored:
            command = gogdl + ["repair", self.gog_app, "--platform", "windows", "--path", installed["install_path"],
                               "--support", os.path.join(installed["install_path"], "gog-support")]
            self.show_store_status(_("Verifying"), stoppable=True)
        elif self.store_update or not (self.skip_update or missing_manifest):
            command = gogdl + ["update", self.gog_app, "--platform", "windows", "--path", installed["install_path"]]
            installed_dlcs = [dlc["id"] for dlc in self.gog_manifest().get("HGLdlcs") or []]
            if self.dlcs:
                command.append("--with-dlcs")
            elif installed_dlcs:
                command += ["--with-dlcs", "--dlcs", ",".join(installed_dlcs)]

        if command:
            process, error = self.run_store_command(start_and_watch, command)
            stopped = self.store_stopped or self.clear_stop_request()
            if restored and (stopped or process.returncode != 0):
                os.remove(self.gog_manifest_path())
            if stopped:
                return False
            if not installed:
                path = os.path.join(library, folder)
                if process.returncode != 0 or not gog_play_task(path, self.gog_app):
                    self.show_install_failure(error)
                    return False
                installed = set_gog_installed(self.gog_app, path)
                self.show_store_status(_("Installed"), progress=False)
            elif self.store_repair:
                self.show_repair_result(process.returncode != 0, error)
                return False
            if self.store_update:
                return self.finish_store_update(process.returncode != 0, error)

        path = installed["install_path"]
        task = gog_play_task(path, self.gog_app)
        if not task or not task.get("path"):
            self.show_message(_("Failed to launch %s") % self.title)
            return False

        if not self.setup_gog_prefix(start_and_watch, gogdl, path):
            return False

        exe = os.path.join(path, task["path"].replace("\\", "/"))
        arguments = task.get("arguments") or []
        if isinstance(arguments, str):
            arguments = shlex.split(arguments.replace("\\", "/"))
        working_directory = os.path.join(path, (task.get("workingDir") or "").replace("\\", "/"))
        if os.path.isdir(working_directory):
            os.chdir(working_directory)
        self.gog_saves = self.gog_save_locations(path) if self.cloud_saves else []
        if self.gog_saves:
            if self.splash_process or self.splash_allowed:
                self.show_store_status(_("Syncing saves"))
            self.sync_gog_saves("--skip-upload")
        return self.insert_game_command(exe, arguments)

    def gog_manifest_path(self):
        return os.path.join(GOG_CONFIG, "heroic_gogdl", "manifests", self.gog_app)

    def gog_manifest(self):
        return load_json_file(self.gog_manifest_path(), {})

    def restore_gog_manifest(self, gogdl, path):
        try:
            import requests
            result = subprocess.run(gogdl + ["import", path], capture_output=True, text=True, env=child_env())
            info = json.loads(result.stdout)
            builds = requests.get(GOG_BUILDS_URL.format(self.gog_app), timeout=15).json()["items"]
            build = next((item for item in builds if item["build_id"] == info["buildId"]), None) \
                or next(item for item in builds if not item.get("branch"))
            response = requests.get(build["link"], timeout=30)
            response.raise_for_status()
            data = response.content
            manifest = json.loads(zlib.decompress(data) if build["generation"] == 2 else data)
        except Exception as e:
            print(f"Failed to restore the GOG manifest of {self.title}: {e}", file=sys.stderr)
            return False
        manifest["HGLPlatform"] = "windows"
        manifest["HGLInstallLanguage"] = info["installedLanguage"]
        manifest["HGLdlcs"] = [{"id": dlc} for dlc in info["dlcs"]]
        os.makedirs(os.path.dirname(self.gog_manifest_path()), exist_ok=True)
        save_json_file(manifest, self.gog_manifest_path())
        return True

    def setup_gog_prefix(self, start_and_watch, gogdl, path):
        prefix = os.environ.get("WINEPREFIX")
        tokens = shlex.split(self.message)
        manifest = self.gog_manifest()
        if not prefix or UMU_RUN not in tokens or not manifest:
            return True
        marker = os.path.join(prefix, "faugus_gog_games.json")
        done = load_json_file(marker, {})
        dlcs = [dlc.get("id") for dlc in manifest.get("HGLdlcs") or []]
        setup = [path, *dlcs] if dlcs else path
        if done.get(self.gog_app) == setup:
            return True

        support = os.path.join(path, "gog-support")
        products = [self.gog_app] + dlcs
        interpreter = os.path.join(GOG_REDIST, "__redist", "ISI", "scriptinterpreter.exe")
        product_info = manifest.get("product") or {}
        if manifest.get("version") == 1:
            dependencies = [depot["redist"] for depot in product_info.get("depots") or [] if "redist" in depot]
            setups = [(command["gameID"], os.path.join(support, command["gameID"], command["executable"].replace("\\", "/").lstrip("/")))
                      for command in product_info.get("support_commands") or []
                      if command.get("executable") and command.get("gameID") in products
                      and {"English", "Neutral"} & set(command.get("languages") or [])]
        else:
            dependencies = list(manifest.get("dependencies") or [])
            installed_products = [product for product in manifest.get("products") or [] if product["productId"] in products]
            if manifest.get("scriptInterpreter"):
                dependencies.append("ISI")
                setups = [(product["productId"], interpreter) for product in installed_products]
            else:
                setups = [(product["productId"], os.path.join(support, product["productId"], product["temp_executable"]))
                          for product in installed_products if product.get("temp_executable")]

        if dependencies or setups:
            self.show_store_status(_("Installing prerequisites"))
        commands = []
        if any(exe != interpreter and not os.path.isfile(exe) for _product, exe in setups):
            commands.append(gogdl + ["repair", self.gog_app, "--platform", "windows", "--path", path, "--support", support])
        redist_manifest = os.path.join(GOG_REDIST, ".gogdl-redist-manifest")
        if dependencies:
            os.makedirs(GOG_REDIST, exist_ok=True)
            downloaded = load_json_file(redist_manifest, {}).get("HGLInstalled") or []
            commands.append(gogdl + ["redist", "--ids", ",".join(sorted({*dependencies, *downloaded})), "--path", GOG_REDIST])
        for command in commands:
            process, error = self.run_store_command(start_and_watch, command)
            if self.store_stopped or self.clear_stop_request():
                return False
            if process.returncode != 0:
                print(f"Failed to download the GOG prerequisites: {error}")
                return True

        def windows_path(unix_path):
            return "Z:" + unix_path.replace("/", "\\")

        build = manifest.get("buildId") or product_info.get("timestamp") or ""
        installers = [[exe, "/VERYSILENT", "/SUPPRESSMSGBOXES", f"/DIR={windows_path(path)}", "/Language=English", "/LANG=English",
                       "/lang-code=en-US", f"/ProductId={product}", "/galaxyclient", f"/buildId={build}",
                       f"/supportDir={windows_path(support)}", "/nodesktopshorctut", "/nodesktopshortcut"]
                      for product, exe in setups]
        for depot in load_json_file(redist_manifest, {}).get("depots") or []:
            executable = depot["executable"]["path"]
            if depot["dependencyId"] not in dependencies or depot["dependencyId"] == "ISI" or not executable.startswith("__redist"):
                continue
            exe = os.path.join(GOG_REDIST, executable)
            arguments = ["/q"] if depot["dependencyId"].startswith("MSVC2005") else shlex.split(depot["executable"]["arguments"])
            installers.append(["msiexec", "/i", windows_path(exe)] + arguments if exe.endswith(".msi") else [exe] + arguments)
        runner = tokens[:tokens.index(UMU_RUN) + 1]
        if installers:
            self.show_store_status(_("Installing prerequisites"))
        for installer in installers:
            self.run_store_command(start_and_watch, runner + installer)
            if self.store_stopped or self.clear_stop_request():
                return False
        os.makedirs(prefix, exist_ok=True)
        save_json_file({**done, self.gog_app: setup}, marker)
        return True

    def gog_save_locations(self, install_path):
        prefix = os.environ.get("WINEPREFIX")
        manifest = self.gog_manifest()
        info = load_json_file(os.path.join(install_path, f"goggame-{self.gog_app}.info"), {})
        client_id = (manifest.get("version") == 2 and manifest.get("clientId")) or info.get("clientId")
        if not prefix or not client_id:
            return []
        try:
            import requests
            response = requests.get(f"https://remote-config.gog.com/components/galaxy_client/clients/{client_id}?component_version=2.0.45", timeout=10)
            storage = response.json()["content"]["Windows"]["cloudStorage"]
        except Exception:
            return []
        if not storage.get("enabled"):
            return []
        user = os.path.join(prefix, "drive_c", "users", "steamuser")
        folders = {
            "INSTALL": install_path,
            "SAVED_GAMES": os.path.join(user, "Saved Games"),
            "APPLICATION_DATA_LOCAL": os.path.join(user, "AppData", "Local"),
            "APPLICATION_DATA_LOCAL_LOW": os.path.join(user, "AppData", "LocalLow"),
            "APPLICATION_DATA_ROAMING": os.path.join(user, "AppData", "Roaming"),
            "DOCUMENTS": os.path.join(user, "Documents"),
        }
        locations = storage.get("locations") or [{
            "name": "__default",
            "location": f"<?APPLICATION_DATA_LOCAL?>/GOG.com/Galaxy/Applications/{client_id}/Storage/Shared/Files",
        }]
        resolved = []
        for location in locations:
            path = location.get("location", "")
            variables = re.findall(r"<\?(\w+)\?>", path)
            if not all(name in folders for name in variables):
                continue
            for name in variables:
                path = path.replace(f"<?{name}?>", folders[name])
            resolved.append((location.get("name", "__default"), os.path.normpath(path.replace("\\", "/"))))
        return resolved

    def sync_gog_saves(self, action):
        state = load_json_file(SAVES_STATE, {})
        for name, path in self.gog_saves:
            key = f"{self.gog_app}.{name}"
            command = [GOGDL, "--auth-config-path", GOG_AUTH, "save-sync", path, self.gog_app,
                       "--os", "windows", "--ts", state.get(key, "0"), "--name", name]
            result = subprocess.run(command + [action], capture_output=True, text=True, env=child_env())
            if re.search(r"Files in conflict|Refused to (upload|download) files", result.stderr):
                result = subprocess.run(command + [self.ask_save_conflict()], capture_output=True, text=True, env=child_env())
            print(result.stderr, end="")
            output = result.stdout.split()
            if result.returncode == 0 and output and re.fullmatch(r"\d+(\.\d+)?", output[-1]) \
                    and not re.search(r"ERROR|error uploading|failed|Files in conflict|Refused to", result.stderr):
                state[key] = output[-1]
        save_json_file(state, SAVES_STATE)

    def ask_save_conflict(self):
        result = subprocess.run(
            [sys.executable, "-m", "faugus.runner", "--save-conflict", self.title],
            stdout=subprocess.PIPE, text=True, env=child_env(),
        )
        return "--force-download" if result.stdout.strip() == "cloud" else "--force-upload"

    def import_gog_game(self, library, folder):
        if not folder:
            return None
        for path in self.store_install_candidates(library, folder):
            if gog_play_task(path, self.gog_app):
                return set_gog_installed(self.gog_app, path)
        return None

    def show_message(self, text, detail=""):
        subprocess.run(
            [sys.executable, "-m", "faugus.runner", "--dialog", text, "--dialog-detail", detail],
            env=child_env(),
        )

    def show_error_dialog(self, protonpath):
        subprocess.run(
            [
                sys.executable, "-m", "faugus.runner",
                "--dialog", _("%s was not found") % protonpath,
                "--dialog-detail", _("Please install it or use another Proton version."),
            ],
            env=child_env(),
        )
        self.loop.quit()
        sys.exit()

    def extract_env_from_message(self):
        tokens = shlex.split(self.message, posix=True)
        new_tokens = []

        for token in tokens:
            if "=" in token:
                key, value = token.split("=", 1)

                if key.isidentifier():
                    set_env(key, value)
                    continue

            new_tokens.append(token)

        self.message = " ".join(shlex.quote(t) for t in new_tokens)

    def load_env_from_file(self, filename=ENVAR_DIR):
        env_from_file = {}

        for line in load_json_file(filename, default=[]):
            line = line.strip()
            if not line or "=" not in line:
                continue

            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()

            if key not in _env_set:
                os.environ[key] = value
            env_from_file[key] = value

        return env_from_file

    def load_config(self):
        self.cfg = ConfigManager()

        self.splash_window_enabled = self.cfg.config.get('splash-window-enabled', 'True') == 'True'
        self.default_runner = self.cfg.config.get('default-runner', '')
        self.lossless_location = expand_path(self.cfg.config.get('lossless-location', ''))
        self.default_prefix = expand_path(self.cfg.config.get('default-prefix', ''))
        self.show_donate = self.cfg.config.get('show-donate', 'False') == 'True'
        self.playtime = int(self.cfg.config.get("playtime", 0))
        self.automatic_updates = self.cfg.config.get('automatic-updates', 'True') == 'True'

    def show_splash(self):
        game_icon = os.environ.get("SPLASHICON")
        image_path = game_icon if game_icon and os.path.exists(game_icon) else FAUGUS_PNG_RASTER
        self.splash_process = subprocess.Popen(
            [sys.executable, "-m", "faugus.runner", "--splash", image_path],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=child_env(),
        )
        Thread(target=self.read_splash_output, args=(self.splash_process,), daemon=True).start()

    def read_splash_output(self, process):
        for line in process.stdout:
            if line.strip() == "STOP":
                self.stop_store_process()

    def stop_store_process(self):
        store_process = self.store_process
        if store_process and store_process.poll() is None:
            self.store_stopped = True
            os.killpg(store_process.pid, signal.SIGINT)
            try:
                store_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(store_process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def start_update_turn(self):
        self.update_queue = os.dup(0)
        with open(os.devnull) as devnull:
            os.dup2(devnull.fileno(), 0)
        self.update_env = dict(os.environ)
        path = os.path.join(UPDATES_DIR, self.gameid)
        self.update_quiet = load_json_file(path, {}).get("quiet", False)
        try:
            self.update_fd = os.open(path, os.O_RDWR)
        except FileNotFoundError:
            self.finish_update_turn()
            sys.exit(0)
        self.save_update_state()
        Thread(target=self.watch_update_stop, daemon=True).start()

    def finish_update_turn(self):
        if self.update_fd is not None and os.fstat(self.update_fd).st_nlink:
            self.update_state["failed"] = True
            self.save_update_state()
        run_update_queue(self.update_queue, lambda gameid: (runner_command(gameid)[0], self.update_env))

    def save_update_state(self):
        data = json.dumps(self.update_state).encode()
        os.pwrite(self.update_fd, data, 0)
        os.ftruncate(self.update_fd, len(data))
        self.update_saved = time.monotonic()

    def set_update_state(self, command):
        name, _sep, value = command.partition(" ")
        previous = self.update_state["status"]
        if name == "LABEL":
            self.update_state["status"] = value.split("\\n")[0]
        elif name == "DETAIL":
            self.update_state["detail"] = value.replace("\\n", "\n")
        elif name in ("FRACTION", "PULSE"):
            self.update_state["fraction"] = float(value) if name == "FRACTION" else None
        if self.update_state["status"] != previous or (
                name in ("FRACTION", "PULSE") and time.monotonic() - self.update_saved >= 1):
            self.save_update_state()

    def watch_update_stop(self):
        while os.fstat(self.update_fd).st_nlink:
            time.sleep(0.5)
        self.store_stopped = True
        while True:
            self.stop_store_process()
            time.sleep(0.5)

    def pipe_send(self, process, text):
        try:
            process.stdin.write(text + "\n")
            process.stdin.flush()
        except (OSError, ValueError, AttributeError):
            pass

    def pipe_close(self, process):
        if process:
            try:
                process.stdin.close()
            except OSError:
                pass
            Thread(target=process.wait, daemon=True).start()

    def splash_send(self, command):
        if self.store_update:
            self.set_update_state(command)
            return
        self.pipe_send(self.splash_process, command)

    def splash_label(self, text):
        if self.splash_process is None and not self.store_update:
            self.show_splash()
        self.splash_send("LABEL " + text)

    def show_progress(self, fraction=None):
        if not self.splash_process and not self.store_update:
            return
        self.splash_send("PULSE" if fraction is None else f"FRACTION {fraction}")

    def hide_progress(self):
        if self.splash_process:
            self.splash_send("HIDE")

    def check_store_output(self, clean_line):
        progress = self.store_progress
        self.check_store_space(clean_line)
        if clean_line.startswith("{"):
            self.check_aurelia_output(clean_line)
            return
        if "ERROR:" in clean_line or "CRITICAL:" in clean_line or "Failure:" in clean_line:
            progress.setdefault("errors", []).append(clean_line)
            return
        match = re.search(r"Verification progress: (\d+)/(\d+) \(([\d.]+)%\)", clean_line)
        if match:
            detail = f"{match.group(1)} / {match.group(2)}"
            fraction = float(match.group(3)) / 100

            def update_verification():
                self.splash_label(_("Verifying") + "\\n" + self.title)
                self.splash_send(f"DETAIL {detail}")
                self.show_progress(fraction)
                self.splash_send("STOPPABLE")
                return False

            GLib.idle_add(update_verification)
            return
        match = re.search(r"Download size: ([\d.]+) MiB", clean_line)
        if match:
            progress["total"] = float(match.group(1))
            return
        match = re.search(r"= Progress: ([\d.]+)%?(?: (\d+)/(\d+))?.*ETA: (\S+)", clean_line)
        if match:
            progress["percent"] = float(match.group(1))
            if match.group(3):
                progress["written"] = int(match.group(2))
                progress["size"] = int(match.group(3))
            progress["eta"] = match.group(4)
            return
        match = re.search(r"Downloaded: ([\d.]+) MiB", clean_line)
        if match:
            progress["downloaded"] = float(match.group(1))
            return
        match = re.search(r"\+ Download\s+- ([\d.]+) MiB/s", clean_line)
        if not match or "percent" not in progress:
            return
        mib = 1024 * 1024
        if progress.get("size"):
            detail = GLib.format_size(progress["written"]) + " / " + GLib.format_size(progress["size"])
        else:
            detail = GLib.format_size(int(progress.get("downloaded", 0) * mib))
            if progress.get("total"):
                detail += " / " + GLib.format_size(int(progress["total"] * mib))
        detail += f" ({GLib.format_size(int(float(match.group(1)) * mib))}/s)"
        if progress.get("eta"):
            detail += "\\n" + _("Time remaining: %s") % progress["eta"]
        fraction = progress["percent"] / 100

        def update_progress():
            self.splash_label(_("Downloading") + "\\n" + self.title)
            self.splash_send(f"DETAIL {detail}")
            self.show_progress(fraction)
            self.splash_send("STOPPABLE")
            return False

        GLib.idle_add(update_progress)

    def check_aurelia_output(self, clean_line):
        try:
            event = json.loads(clean_line)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        if event.get("error"):
            self.store_progress.setdefault("errors", []).append("ERROR: " + str(event["error"]))
            return
        total = event.get("total_bytes")
        if event.get("event") != "progress" or not total:
            return
        verifying = event.get("state") == "verifying"
        downloaded = int(event.get("bytes_downloaded") or 0)
        fetch = event.get("fetch_bytes")
        done, size = (downloaded - int(event.get("reused_bytes") or 0), fetch) if fetch else (downloaded, int(total))
        if done <= 0:
            return
        action = _("Verifying") if verifying else _("Downloading") if done < size else _("Installing")
        detail = GLib.format_size(done) + " / " + GLib.format_size(size) if done < size else ""
        if action == _("Downloading") and event.get("speed_bps"):
            detail += f" ({GLib.format_size(int(event['speed_bps']))}/s)"
        if action == _("Downloading") and event.get("eta_seconds"):
            eta = int(event["eta_seconds"])
            detail += "\\n" + _("Time remaining: %s") % f"{eta // 3600:02}:{eta // 60 % 60:02}:{eta % 60:02}"
        fraction = done / size if done < size else None

        def update_progress():
            self.splash_label(action + "\\n" + self.title)
            self.splash_send(f"DETAIL {detail}")
            self.show_progress(fraction)
            self.splash_send("STOPPABLE")
            return False

        GLib.idle_add(update_progress)

    def check_game_output(self, clean_line):
        if self.store_progress is not None:
            self.check_store_output(clean_line)
            return False

        if "ProtonFixes[" in clean_line or "Downloading upscaler file" in clean_line:
            return False

        if not clean_line.startswith("PROGRESS ") and not STATUS_LINE.search(clean_line):
            return False

        if clean_line.startswith("PROGRESS "):
            fraction = float(clean_line.split()[1])

            def update_progress():
                self.show_progress(fraction)
                return False

            GLib.idle_add(update_progress)
            return False

        def update_ui():
            component = next((c for c in (
                "BattlEye and Easy Anti-Cheat", "UMU-Launcher", "Aurelia", "Legendary", "GOGDL", "Battle.net", "Epic Integration", "BattlEye", "Easy Anti-Cheat", "GE-Proton",
                "Proton-CachyOS", "DW-Proton", "Proton-Wineland", "Proton Voice Files",
            ) if c in clean_line), None)
            if component is None and ("steamrt3" in clean_line or "steamrt4" in clean_line or "SteamLinuxRuntime" in clean_line):
                component = "Steam Runtime"

            if component and self.splash_process is None and ("Downloading" in clean_line or "Updating" in clean_line):
                self.show_splash()

            if component == "Steam Runtime" and (self.splash_process or self.splash_allowed):
                if "is up to date" in clean_line or "mtree is OK" in clean_line:
                    self.splash_label(_("{} is up to date").format(component))
                    self.hide_progress()
                elif "Downloading" in clean_line or "Extracting" in clean_line or "SteamLinuxRuntime_sniper.tar.xz" in clean_line:
                    action = _("Updating {}...") if self.steam_runtime_installed else _("Downloading {}...")
                    self.splash_label(action.format(component))
                    self.show_progress()
            elif component and (self.splash_process or self.splash_allowed):
                if "Updating" in clean_line:
                    self.splash_label(_("Updating {}...").format(component))
                elif "Downloading" in clean_line:
                    self.splash_label(_("Downloading {}...").format(component))
                elif "are up to date" in clean_line:
                    self.splash_label(_("{} are up to date").format(component))
                    self.hide_progress()
                elif (
                    "is up to date" in clean_line
                    or "mtree is OK" in clean_line
                    or ("->" in clean_line and component in clean_line)
                ):
                    self.splash_label(_("{} is up to date").format(component))
                    self.hide_progress()
            return False

        GLib.idle_add(update_ui)

    def _watch_game_process(self):
        import psutil

        try:
            parent = psutil.Process(self.process.pid)
        except:
            return

        ignore = ("bash", "sh", "python")
        if self.steam_app:
            ignore += ("bwrap", "aureliaworks", "entry-point", "pressure-vessel", "pv-", "srt-", "steam-runtime", "linux-gnu-", "proton")

        while True:
            try:
                for child in parent.children(recursive=True):
                    try:
                        name = child.name().lower()
                    except psutil.NoSuchProcess:
                        continue

                    if any(x in name for x in ignore):
                        continue

                    self.splash_allowed = False
                    GLib.idle_add(self.close_splash_window)
                    return
            except:
                self.splash_allowed = False
                GLib.idle_add(self.close_splash_window)
                return
            time.sleep(0.5)

    def _watch_game_start(self):
        import psutil

        launch_time = time.time()
        record = Path(aurelia_config_dir()) / "running" / f"{self.steam_app}.json"
        while self.start_time == sys.maxsize:
            time.sleep(0.5)
            try:
                if self.steam_app:
                    started = record.stat().st_mtime >= launch_time
                else:
                    children = psutil.Process(self.process.pid).children(recursive=True)
                    started = any(os.getsid(child.pid) == child.pid for child in children)
            except (OSError, psutil.Error):
                continue
            if started:
                self.start_time = time.time()

    def write_winetricks_log(self, clean_line):
        if clean_line and not any(keyword in clean_line for keyword in ("zenity", "Gtk-WARNING", "Gtk-Message", "pixbuf")):
            print("WINETRICKS " + clean_line, flush=True)

    def close_splash_window(self):
        process, self.splash_process = self.splash_process, None
        self.pipe_close(process)

    def show_regedit_confirmation(self):
        parts = self.message.split()
        if parts:
            last_part = parts[-1].strip('"')

            if last_part.endswith(".reg"):
                self.regedit_process = subprocess.Popen(
                    [
                        sys.executable, "-m", "faugus.runner", "--dialog",
                        _("The keys and values were successfully added to the registry."),
                    ],
                    env=child_env(),
                )
                GLib.child_watch_add(GLib.PRIORITY_DEFAULT, self.regedit_process.pid, lambda pid, condition: self.loop.quit())
                return True

        return False

    def _discord_target(self, index):
        game = discord_find_game(index)
        if game:
            return game[0], {"name": game[1]}
        title = re.sub(r"[^a-z0-9]", "", self.title.lower())
        matches = []
        for _, app_id, app_name, launcher in index.get(self.exe, []):
            name = re.sub(r"[^a-z0-9]", "", app_name.lower())
            if title and not launcher and (name in title or title in name):
                matches.append((name != title, app_id, app_name))
        if matches:
            match = min(matches)
            return match[1], {"name": match[2]}
        if any(gameid != self.gameid for gameid in load_json_file(RUNNING_GAMES, {})):
            return None
        activity = {"details": self.title, "status_display_type": 2}
        if self.discord_icon is None:
            self.discord_icon = self._discord_find_icon()
        if self.discord_icon:
            activity["assets"] = {"large_image": self.discord_icon}
        return DISCORD_FALLBACK_CLIENT_ID, activity

    def _discord_find_icon(self):
        cfg = ConfigManager()
        api_key = cfg.config.get("steamgriddb-api-key", "").strip('"')
        if not api_key or cfg.config.get("steamgriddb-enabled", "False") != "True":
            return ""
        game_id = next((g.get("steamgriddb_id") for g in load_json_file(GAMES_JSON, []) if g.get("gameid") == self.gameid), None)
        icons = fetch_steamgriddb_candidates(api_key, self.title, limit=1, game_id=game_id or None)["icons"]
        if not icons:
            return ""
        return icons[0]["thumb"] if icons[0]["url"].lower().endswith(".ico") else icons[0]["url"]

    def _discord_start(self):
        index = discord_load_detectable()
        current = None
        while not self.discord_stop.is_set():
            try:
                target = self._discord_target(index)
                if target != current:
                    self._discord_close()
                    current = target
                    sock = discord_connect(target[0]) if target else None
                    self.discord_socket = sock
                    if sock:
                        activity = {"timestamps": {"start": int(time.time())}, **target[1]}
                        sock.sendall(discord_frame(1, {
                            "cmd": "SET_ACTIVITY",
                            "args": {"pid": os.getpid(), "activity": activity},
                            "nonce": str(uuid.uuid4()),
                        }))
            except OSError:
                self._discord_close()
                current = None
            self.discord_stop.wait(5)
        self._discord_close()

    def _discord_close(self):
        sock, self.discord_socket = self.discord_socket, None
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    def _discord_stop(self):
        self.discord_stop.set()
        self._discord_close()

    def _mark_running(self, running):
        games = load_json_file(RUNNING_GAMES, {})
        if running:
            games[self.gameid] = os.getpid()
        else:
            games.pop(self.gameid, None)
        save_json_file(games, RUNNING_GAMES)

    def _check_stop_request(self):
        path = stop_request_path(self.gameid)
        if not os.path.exists(path):
            return True
        os.remove(path)
        self.on_process_exit(None, None)
        return False

    def _save_progress_tick(self):
        self._save_progress()
        return True

    def _save_progress(self):
        runtime = int(time.time() - self.start_time)
        if runtime <= 0:
            return

        self.cfg.load_config()
        self.cfg.set_value("playtime", self.cfg_playtime_baseline + runtime)
        self.cfg.save_config()

        if not self.gameid:
            return

        games = load_json_file(GAMES_JSON, [])
        for game in games:
            if game.get("gameid") == self.gameid:
                game["playtime"] = self.game_playtime_baseline + runtime
                game["last_played"] = datetime.now().isoformat()
                break
        save_json_file(games, GAMES_JSON)

    def on_process_exit(self, pid, condition):
        import psutil

        def kill_child_proc():

            if self.gameid:
                kill_by_faugusid(self.gameid)

            if self.process:
                try:
                    pgid = os.getpgid(self.process.pid)
                    os.killpg(pgid, signal.SIGKILL)
                    return
                except (ProcessLookupError, OSError):
                    pass
                try:
                    parent = psutil.Process(self.process.pid)
                    for child in parent.children(recursive=True):
                        child.kill()
                    parent.kill()
                except psutil.NoSuchProcess:
                    pass

        self._discord_stop()

        if getattr(self, "inhibit_handle", None):
            try:
                self.inhibit_bus.call_sync(
                    "org.freedesktop.portal.Desktop", self.inhibit_handle,
                    "org.freedesktop.portal.Request", "Close",
                    None, None, Gio.DBusCallFlags.NONE, -1, None,
                )
            except GLib.Error as e:
                print(f"Failed to release sleep inhibitor: {e}")
            self.inhibit_handle = None
            self.inhibit_bus = None

        if getattr(self, "inhibit_fd", None) is not None:
            os.close(self.inhibit_fd)
            self.inhibit_fd = None

        if self.post_launch:
            try:
                post_env = child_env()
                post_env.pop("FAUGUSID", None)
                subprocess.Popen(self.post_launch, shell=True, env=post_env)
            except Exception as e:
                print(f"Error running post-launch command: {e}")

        if getattr(self, "progress_save_source", None):
            GLib.source_remove(self.progress_save_source)
            self.progress_save_source = None

        self._save_progress()

        if self.epic_app and self.gameid and self.cloud_saves:
            queue_epic_session(self.epic_app, self.start_time, time.time())
        if self.gog_app and self.gameid and self.cloud_saves:
            queue_gog_session(self.gog_app, self.start_time, time.time())

        if self.gameid:
            self._mark_running(False)
            try:
                connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                connection.call_sync(
                    TRAY_BUS_NAME, TRAY_OBJECT_PATH, TRAY_INTERFACE, "RefreshMenu",
                    None, None, Gio.DBusCallFlags.NONE, -1, None,
                )
            except GLib.Error:
                pass

        if self.logging_enabled:
            target_dir = f"{LOGS_DIR}/{self.log_dir}"

            if os.path.exists(target_dir):
                for file in os.listdir(target_dir):
                    if "steam" in file:
                        old_path = f"{target_dir}/{file}"
                        new_path = f"{target_dir}/proton.log"

                        os.rename(old_path, new_path)
                        break

        def finish():
            if self.gog_saves:
                self.sync_gog_saves("--skip-download")
            if self.epic_save:
                self.sync_epic_saves("--skip-download")
            self.close_splash_window()
            if not self.show_regedit_confirmation():
                self.loop.quit()
            return False

        GLib.idle_add(finish)
        kill_child_proc()

        return False


def build_launch_command(game):
    gameid = game.get("gameid", "")
    path = expand_path(game.get("path", ""))
    prefix = expand_path(game.get("prefix", ""))
    launch_arguments = expand_path(game.get("launch_arguments", ""))
    game_arguments = expand_path(game.get("game_arguments", ""))
    runner = resolve_game_runner(game.get("runner", ""))
    addapp_bat = expand_path(game.get("addapp_bat", ""))
    mangohud = game.get("mangohud", "")
    gamemode = game.get("gamemode", "")
    sdl_enabled = game.get("sdl_enabled", "")
    wayland = game.get("wayland", "")
    wow64 = game.get("wow64", "")
    optiscaler = game.get("optiscaler", "")
    gpu = game.get("gpu", "")
    no_sleep = game.get("no_sleep", "")
    discord_rpc = game.get("discord_rpc", "")
    addapp_enabled = game.get("addapp_enabled", "")
    lossless_enabled = game.get("lossless_enabled", "")
    lossless_multiplier = game.get("lossless_multiplier", "")
    lossless_flow = game.get("lossless_flow", "")
    lossless_performance = game.get("lossless_performance", "")
    lossless_hdr = game.get("lossless_hdr", "")
    lossless_present = game.get("lossless_present", "")
    icon = game.get("icon", "")
    linux_runtime = resolve_game_runtime(game.get("runtime", ""))
    disable_umu = runner == "Linux-Native" and (bool(game.get("disable_umu", "")) or linux_runtime == "disable-runtime")
    epic_app = game.get("epic_app", "")
    gog_app = game.get("gog_app", "")
    bnet_app = game.get("bnet_app", "")
    bnet_license = game.get("bnet_license", "")
    steam_app = game.get("steam_app", "")

    if gameid == "ea-app":
        path = update_ea_path(prefix)

    command_parts = []

    if icon:
        command_parts.append(f"SPLASHICON={icon}")
    if epic_app:
        command_parts.append(f"EPIC_APP={shlex.quote(epic_app)}")
    if gog_app:
        command_parts.append(f"GOG_APP={shlex.quote(gog_app)}")
    if bnet_app:
        command_parts.append(f"BNET_APP={shlex.quote(bnet_app)}")
    if bnet_app and bnet_license:
        command_parts.append(f"BNET_LICENSE={shlex.quote(bnet_license)}")
    if steam_app:
        command_parts.append(f"STEAM_APP={shlex.quote(steam_app)}")
    if (epic_app or gog_app or steam_app) and game.get("cloud_saves", True):
        command_parts.append("CLOUD_SAVES=1")
    if (epic_app or gog_app or steam_app) and game.get("dlcs", True):
        command_parts.append("DLCS=1")
    if (epic_app or gog_app or bnet_app or steam_app) and "update_launch" in game:
        command_parts.append(f"GAME_UPDATE={1 if game['update_launch'] else 0}")
    if gameid:
        command_parts.append(f"LOG_DIR='{gameid}'")
        command_parts.append(f"FAUGUSID={gameid}")
        if "GAMEID=" not in launch_arguments and runner != "Steam" and not disable_umu:
            command_parts.append(f"GAMEID={umu_game_id(gameid)}")
    if sdl_enabled:
        command_parts.append("PROTON_PREFER_SDL=1")
    if wayland:
        command_parts.append("PROTON_ENABLE_WAYLAND=1")
    if wow64:
        command_parts.append("PROTON_USE_WOW64=1")
    if optiscaler:
        command_parts.append("PROTON_USE_OPTISCALER=nightly")
    if gpu:
        command_parts.append(f"FAUGUS_GPU={shlex.quote(gpu)}")
    if no_sleep:
        command_parts.append("NO_SLEEP=1")
    if discord_rpc:
        command_parts.append("DISCORD_RPC=1")
    if runner:
        if runner == "Linux-Native":
            if disable_umu:
                command_parts.append("DISABLE_UMU=1")
            elif linux_runtime:
                command_parts.append(f"PROTONPATH={linux_runtime}")
        elif runner == "Proton-CachyOS (System)":
            command_parts.append(f"WINEPREFIX={shlex.quote(prefix)}")
            command_parts.append(f"PROTONPATH={PROTON_CACHYOS}")
        else:
            command_parts.append(f"WINEPREFIX={shlex.quote(prefix)}")
            reserved_names = (
                "Proton-GE Latest",
                "DW-Proton Latest", "Proton-CachyOS Latest",
                "Proton-Wineland Latest",
            )
            if os.path.isdir(runner):
                command_parts.append(f"PROTONPATH={shlex.quote(runner)}")
            elif runner in reserved_names:
                command_parts.append(f"PROTONPATH='{runner}'")
            else:
                command_parts.append(f"PROTONPATH='{runner}'")
    else:
        command_parts.append(f"WINEPREFIX={shlex.quote(prefix)}")
    command_parts.extend(build_lossless_env(lossless_enabled, lossless_multiplier, lossless_flow, lossless_performance, lossless_hdr, lossless_present))
    if launch_arguments:
        command_parts.append(launch_arguments)
    if gamemode and os.path.exists(GAMEMODERUN):
        command_parts.append("gamemoderun")
    if mangohud and os.path.exists(MANGOHUD_DIR):
        command_parts.append("mangohud")

    if runner != "Steam" and not disable_umu:
        command_parts.append(f"'{UMU_RUN}'")

    store = epic_app or gog_app or bnet_app or steam_app
    if addapp_enabled == "addapp_enabled" and not store:
        command_parts.append(shlex.quote(addapp_bat))
    elif runner == "Steam":
        steam_arguments = "-nobigpicture -nochatui -nofriendsui -silent -applaunch"
        steam_cmd = "flatpak run com.valvesoftware.Steam" if IS_STEAM_FLATPAK else "steam"
        if IS_FLATPAK:
            steam_cmd = f"flatpak-spawn --host {steam_cmd}"
        command_parts.append(f"{steam_cmd} {steam_arguments} {path}")
    elif not store:
        command_parts.append(shlex.quote(path))

    if game_arguments:
        command_parts.append(game_arguments)

    return " ".join(command_parts)


def aurelia_output(command):
    try:
        return json.loads(subprocess.run(command, capture_output=True, text=True, env=child_env()).stdout)
    except (OSError, ValueError):
        return None


def load_game_from_json(gameid):
    for game in load_json_file(GAMES_JSON):
        if game.get("gameid") == gameid:
            return game

    return None


def is_apple_silicon():
    try:
        with open("/proc/device-tree/compatible", "rb") as f:
            return "apple,arm-platform" in f.read().decode('utf-8', errors='ignore')
    except:
        return False


def run_window(name, *args):
    from faugus import utils
    utils.suppress_adwaita_theme_warning()
    return getattr(utils, name)(*args).run()


def main():
    if is_apple_silicon() and 'FAUGUS_MUVM' not in os.environ:
        import shutil
        muvm_path = shutil.which('muvm')
        if muvm_path:
            env = os.environ.copy()
            args = [muvm_path, "-i", "-e", "FAUGUS_MUVM=1", sys.executable, os.path.abspath(__file__)]
            os.execvpe(muvm_path, args + sys.argv[1:], env)

    parser = argparse.ArgumentParser(description=None)
    parser.add_argument("message", nargs='?')
    parser.add_argument("command", nargs='?', default=None)
    parser.add_argument("--game")
    parser.add_argument("--pre-launch", default="")
    parser.add_argument("--post-launch", default="")
    parser.add_argument("--title", default="")
    parser.add_argument("--exe", default="")
    parser.add_argument("--logs", action="store_true")
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--splash")
    parser.add_argument("--donate", action="store_true")
    parser.add_argument("--dialog")
    parser.add_argument("--dialog-detail", default="")
    parser.add_argument("--save-conflict")
    parser.add_argument("--confirm-quit", action="store_true")

    args = parser.parse_args()

    if args.splash:
        run_window("FaugusSplash", args.splash)
    elif args.donate:
        run_window("FaugusDonate")
    elif args.dialog:
        run_window("FaugusMessage", args.dialog, args.dialog_detail)
    elif args.save_conflict:
        run_window("FaugusSaveConflict", args.save_conflict)
    elif args.confirm_quit:
        if running_game_updates() and not run_window("FaugusConfirmQuit"):
            from faugus.tray_only import QUIT_DECLINED
            sys.exit(QUIT_DECLINED)
        for gameid in running_game_updates():
            stop_game_update(gameid)
    elif args.game:
        game = load_game_from_json(args.game)
        if not game:
            if args.update:
                stop_game_update(args.game)
                run_update_queue(sys.stdin)
            return

        if not args.update and read_game_update(args.game) is not None:
            run_window("FaugusMessage", _("%s is updating") % game.get("title", ""), "")
            return

        launch_options = build_launch_command(game)
        runner = FaugusRun(launch_options, None, game.get("pre_launch", ""), game.get("post_launch", ""), args.game, with_logs=args.logs, title=game.get("title", ""), exe=game.get("path", ""))
        runner.store_repair = args.repair
        runner.store_update = args.update
        if args.update:
            runner.start_update_turn()
        runner.run()
    else:
        FaugusRun(args.message, args.command, args.pre_launch, args.post_launch, with_logs=args.logs, title=args.title, exe=args.exe).run()


if __name__ == "__main__":
    main()
