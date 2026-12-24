import json
import os
import shutil
import subprocess
import zlib

import vdf
from pathlib import Path
from faugus.path_manager import PathManager, IS_FLATPAK, STEAM_LIBRARIES


def _check_command(cmd):
    try:
        if IS_FLATPAK:
            cmd = ["flatpak-spawn", "--host"] + cmd
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return result.returncode == 0
    except FileNotFoundError:
        return False


def has_steam_flatpak():
    return _check_command(["flatpak", "info", "com.valvesoftware.Steam"])


def has_steam_native():
    if IS_FLATPAK:
        return any(Path("/run/host/share/icons/hicolor").glob("*/apps/steam.png"))
    return shutil.which("steam") is not None


def detect_steam_version():
    if has_steam_native():
        return "native"
    elif has_steam_flatpak():
        return "flatpak"
    else:
        return None


def detect_steam_folder():
    steam_version = detect_steam_version()
    if steam_version == "flatpak":
        return (Path(PathManager.user_home(".var/app/com.valvesoftware.Steam/.steam/steam")), True)
    if steam_version == "native":
        return (Path(PathManager.user_home(".steam/steam")), False)
    return (None, False)


steam_folder, IS_STEAM_FLATPAK = detect_steam_folder()
USERDATA = steam_folder / "userdata" if steam_folder else None
LIBRARY = steam_folder / "config/libraryfolders.vdf" if steam_folder else None
LIBRARYCACHE = steam_folder / "appcache/librarycache" if steam_folder else None

_LOSSLESS_DLL_PATH = steam_folder / "steamapps/common/Lossless Scaling/Lossless.dll" if steam_folder else None
LOSSLESS_DLL = _LOSSLESS_DLL_PATH if _LOSSLESS_DLL_PATH and _LOSSLESS_DLL_PATH.is_file() else ""

_STEAMID64_BASE = 76561197960265728


def generate_steam_shortcut_id(exe, appname):
    return zlib.crc32((exe + appname).encode('utf-8')) | 0x80000000


def to_signed_int32(value):
    value &= 0xFFFFFFFF
    if value >= 0x80000000:
        value -= 0x100000000
    return value


SHORTCUT_KEYS = {k.lower(): k for k in (
    "appid", "AppName", "Exe", "StartDir", "icon", "ShortcutPath", "LaunchOptions", "IsHidden",
    "AllowDesktopConfig", "AllowOverlay", "OpenVR", "Devkit", "DevkitGameID", "DevkitOverrideAppID",
    "LastPlayTime", "FlatpakAppID", "sortas", "tags")}


def normalize_shortcuts(shortcuts):
    entries = shortcuts.get("shortcuts") if isinstance(shortcuts, dict) else None
    if not isinstance(entries, dict):
        return shortcuts
    for key, info in entries.items():
        if isinstance(info, dict):
            entries[key] = {SHORTCUT_KEYS.get(k.lower(), k): v for k, v in info.items()}
    return shortcuts


def renumber_shortcuts(shortcuts):
    entries = shortcuts.get("shortcuts")
    if not entries:
        return

    ordered = sorted(entries.items(), key=lambda item: int(item[0]) if item[0].isdigit() else 0)
    shortcuts["shortcuts"] = {str(i): game_info for i, (_, game_info) in enumerate(ordered)}


def list_steam_account_ids():
    if not USERDATA:
        return []
    try:
        return [f for f in os.listdir(USERDATA)
                if os.path.isdir(os.path.join(USERDATA, f)) and f.isdigit() and f != "0"]
    except (FileNotFoundError, PermissionError):
        return []


def get_all_shortcut_paths(account_id=None):
    if not USERDATA:
        return []
    if account_id and account_id != "all":
        return [USERDATA / account_id / "config/shortcuts.vdf"]
    return [USERDATA / sid / "config/shortcuts.vdf" for sid in list_steam_account_ids()]


def read_steam_users():
    account_ids = list_steam_account_ids()
    if not account_ids:
        return []

    names = {}
    login_users_path = steam_folder / "config/loginusers.vdf" if steam_folder else None
    if login_users_path and login_users_path.exists():
        try:
            with open(login_users_path, "r", errors="ignore") as f:
                data = vdf.load(f)
            for steamid64_str, info in data.get("users", {}).items():
                try:
                    account_id = str(int(steamid64_str) - _STEAMID64_BASE)
                except ValueError:
                    continue
                names[account_id] = info.get("PersonaName") or account_id
        except Exception:
            pass

    users = [(aid, names.get(aid, aid)) for aid in account_ids]
    return sorted(users, key=lambda u: u[1].lower())


def read_library_folders():
    libraries = []

    if not LIBRARY or not LIBRARY.exists():
        return libraries

    with open(LIBRARY, "r", errors="ignore") as f:
        for line in f:
            if '"path"' in line:
                path = line.split('"')[-2]
                libraries.append(Path(path))

    return libraries


def _read_family_group_members(account_id):
    if not steam_folder:
        return set()
    path = USERDATA / account_id / "config/localconfig.vdf"
    if not path.exists():
        return set()
    try:
        with open(path, "r", errors="ignore") as f:
            data = vdf.load(f)
        family_group = data.get("UserLocalConfigStore", {}).get("FamilyGroup", {})
        members = family_group.get("members", {})
        return {m.get("accountid") for m in members.values() if m.get("accountid")}
    except Exception:
        return set()


_installed_games_cache = {}


def aurelia_config_dir():
    if os.environ.get("AURELIA_CONFIG_DIR"):
        return os.environ["AURELIA_CONFIG_DIR"]
    legacy = os.path.join(os.path.expanduser("~"), ".config", "Aurelia")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if not xdg:
        return legacy
    current = os.path.join(xdg, "Aurelia")
    return legacy if not os.path.isdir(current) and os.path.isdir(legacy) else current


_steam_libraries_cache = [None, []]


def steam_libraries():
    signature = (_path_mtime(LIBRARY) if LIBRARY else None, _path_mtime(STEAM_LIBRARIES))
    if signature == _steam_libraries_cache[0]:
        return _steam_libraries_cache[1]
    libraries = read_library_folders()
    try:
        with open(STEAM_LIBRARIES) as f:
            libraries += [Path(lib) for lib in json.load(f) if isinstance(lib, str)]
    except (OSError, ValueError, TypeError):
        pass
    if not libraries:
        try:
            with open(os.path.join(aurelia_config_dir(), "config.json")) as f:
                default = json.load(f).get("steam_library_path")
        except (OSError, ValueError, AttributeError):
            default = None
        libraries = [Path(default)] if default else []
    unique = {}
    for lib in libraries:
        unique.setdefault(os.path.realpath(lib), Path(os.path.realpath(lib)))
    _steam_libraries_cache[:] = [signature, list(unique.values())]
    return _steam_libraries_cache[1]


def _path_mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def steam_installed_mtime():
    return tuple(_path_mtime(lib / "steamapps") for lib in steam_libraries())


_steam_installed_cache = [None, {}]


def steam_installed_game(appid):
    if not appid:
        return None
    mtime = steam_installed_mtime()
    if mtime != _steam_installed_cache[0]:
        _steam_installed_cache[:] = [mtime, {}]
    games = _steam_installed_cache[1]
    if appid not in games:
        games[appid] = _find_steam_install(appid)
    return games[appid]


def _find_steam_install(appid):
    for lib in steam_libraries():
        try:
            with open(lib / "steamapps" / f"appmanifest_{appid}.acf", "r", errors="ignore") as f:
                state = vdf.load(f).get("AppState", {})
            installed = int(state.get("StateFlags", 0)) & 4
        except (OSError, ValueError, SyntaxError, AttributeError):
            continue
        if installed and state.get("installdir"):
            return {"install_path": str(lib / "steamapps" / "common" / state["installdir"]), "library": str(lib)}
    return None


def read_installed_games(account_id=None):
    if not steam_folder:
        return []

    libraries = read_library_folders()
    signature = (
        tuple((str(lib), _path_mtime(lib / "steamapps")) for lib in libraries),
        _path_mtime(USERDATA / account_id / "config/localconfig.vdf") if account_id and account_id != "all" else None,
    )
    cached = _installed_games_cache.get(account_id)
    if cached and cached[0] == signature:
        return cached[1]

    games = _scan_installed_games(libraries, account_id)
    _installed_games_cache[account_id] = (signature, games)
    return games


def _scan_installed_games(libraries, account_id):
    games = []

    family_members = _read_family_group_members(account_id) if account_id and account_id != "all" else None

    for lib in libraries:
        steamapps_dir = lib / "steamapps"

        if not steamapps_dir.exists():
            continue

        for manifest in steamapps_dir.glob("appmanifest_*.acf"):
            appid = manifest.stem.split("_")[-1]

            name = None
            last_owner = None

            with open(manifest, "r", errors="ignore") as f:
                for line in f:
                    if '"name"' in line and name is None:
                        name = line.split('"')[-2]
                    if '"LastOwner"' in line:
                        last_owner = line.split('"')[-2]

            if family_members is not None:
                owner_account_id = None
                if last_owner:
                    try:
                        owner_account_id = str(int(last_owner) - _STEAMID64_BASE)
                    except ValueError:
                        pass
                if owner_account_id != account_id and owner_account_id not in family_members:
                    continue

            if name:
                games.append((appid, name))

    return sorted(games, key=lambda x: x[1].lower())


def get_steam_app_paths(appid):
    for lib in read_library_folders():
        manifest = lib / "steamapps" / f"appmanifest_{appid}.acf"
        if not manifest.exists():
            continue

        installdir = None
        try:
            with open(manifest, "r", errors="ignore") as f:
                data = vdf.load(f)
            installdir = data.get("AppState", {}).get("installdir")
        except Exception:
            pass

        game_dir = lib / "steamapps" / "common" / installdir if installdir else None
        prefix_dir = lib / "steamapps" / "compatdata" / str(appid) / "pfx"
        return game_dir, prefix_dir

    return None, None


_playtime_cache = {}


def _read_steam_playtimes(path):
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        return {}

    cached = _playtime_cache.get(path)
    if cached and cached[0] == mtime:
        return cached[1]

    playtimes = {}
    try:
        with open(path, "r", errors="ignore") as f:
            data = vdf.load(f)
        apps = data.get("UserLocalConfigStore", {}).get("Software", {}).get("Valve", {}).get("Steam", {}).get("apps", {})
        for appid, entry in apps.items():
            if entry:
                playtimes[str(appid)] = int(entry.get("Playtime", 0))
    except Exception:
        pass

    _playtime_cache[path] = (mtime, playtimes)
    return playtimes


def get_steam_app_playtime_minutes(appid, account_id=None):
    if not steam_folder:
        return 0

    account_ids = [account_id] if account_id and account_id != "all" else list_steam_account_ids()

    return sum(
        _read_steam_playtimes(USERDATA / aid / "config" / "localconfig.vdf").get(str(appid), 0)
        for aid in account_ids
    )


def get_steam_icon_path(appid):
    if not LIBRARYCACHE or not LIBRARYCACHE.exists():
        return None

    cache = LIBRARYCACHE / str(appid)
    if not cache.exists():
        return None

    import gi
    gi.require_version('GdkPixbuf', '2.0')
    from gi.repository import GdkPixbuf

    images = []

    for img in cache.rglob("*.jpg"):
        if img.name in (
            "header.jpg",
            "library_600x900.jpg",
            "library_capsule.jpg",
        ):
            continue

        try:
            pix = GdkPixbuf.Pixbuf.new_from_file(str(img))
            area = pix.get_width() * pix.get_height()
            images.append((area, img))
        except Exception:
            pass

    if not images:
        return None

    images.sort(key=lambda x: x[0])
    return str(images[0][1])
