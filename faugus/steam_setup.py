import json
import os
import shutil
import subprocess
import zlib

import vdf
from pathlib import Path
from faugus.path_manager import PathManager, IS_FLATPAK, AURELIA, STEAM_ACCOUNTS, STEAM_SESSIONS_DIR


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
    return _check_command(["which", "steam"])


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


def load_steam_accounts():
    try:
        with open(STEAM_ACCOUNTS, "r") as f:
            accounts = json.load(f)
        return [a for a in accounts if isinstance(a, dict) and a.get("account_name")]
    except (OSError, ValueError):
        return []


def remember_steam_account(account):
    accounts = load_steam_accounts()
    if accounts and accounts[-1] == account:
        return
    accounts = [a for a in accounts if a["account_name"] != account["account_name"]]
    accounts.append(account)
    os.makedirs(os.path.dirname(STEAM_ACCOUNTS), exist_ok=True)
    with open(STEAM_ACCOUNTS, "w") as f:
        json.dump(accounts, f, indent=4)


def forget_steam_account(account_name):
    accounts = load_steam_accounts()
    removed = [a for a in accounts if a["account_name"] == account_name]
    os.makedirs(os.path.dirname(STEAM_ACCOUNTS), exist_ok=True)
    with open(STEAM_ACCOUNTS, "w") as f:
        json.dump([a for a in accounts if a["account_name"] != account_name], f, indent=4)
    for account in removed:
        try:
            os.remove(stored_session_path(account.get("account_id")))
        except OSError:
            pass
    forget_machine_token(account_name)


def forget_machine_token(account_name):
    path = os.path.join(os.path.dirname(aurelia_session_path()), "machine_tokens.json")
    try:
        with open(path, "r") as f:
            tokens = json.load(f)
    except (OSError, ValueError):
        return
    remaining = {name: token for name, token in tokens.items() if name.lower() != account_name.lower()}
    if remaining == tokens:
        return
    temp = path + ".tmp"
    with open(temp, "w") as f:
        json.dump(remaining, f, separators=(",", ":"))
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def steam_account_name(account_id):
    account = next((a for a in load_steam_accounts() if a.get("account_id") == account_id), None)
    return account["account_name"] if account else account_id


def aurelia_session_path():
    config_dir = os.environ.get("AURELIA_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".config", "Aurelia")
    return os.path.join(config_dir, "session.json")


def stored_session_path(account_id):
    return os.path.join(STEAM_SESSIONS_DIR, f"{account_id}.json")


def has_stored_session(account_id):
    return bool(account_id) and os.path.isfile(stored_session_path(account_id))


def store_aurelia_session(account_id):
    if not os.path.isfile(aurelia_session_path()):
        return
    os.makedirs(STEAM_SESSIONS_DIR, mode=0o700, exist_ok=True)
    temp = stored_session_path(account_id) + ".tmp"
    shutil.copyfile(aurelia_session_path(), temp)
    os.chmod(temp, 0o600)
    os.replace(temp, stored_session_path(account_id))


def logout_aurelia_session(account_id):
    store_aurelia_session(account_id)
    try:
        os.remove(aurelia_session_path())
    except OSError:
        pass
    reconnect_aurelia_account()


def switch_aurelia_session(account_id):
    if not has_stored_session(account_id):
        return False
    read_aurelia_account()
    temp = aurelia_session_path() + ".tmp"
    os.makedirs(os.path.dirname(temp), exist_ok=True)
    shutil.copyfile(stored_session_path(account_id), temp)
    os.chmod(temp, 0o600)
    os.replace(temp, aurelia_session_path())
    account = reconnect_aurelia_account()
    return bool(account) and account["account_id"] == account_id


def _aurelia_session_status(flag):
    if not os.path.exists(AURELIA):
        return None
    try:
        data = json.loads(subprocess.run([AURELIA, "--json", "login", flag], capture_output=True, text=True,
                                         timeout=60, stdin=subprocess.DEVNULL).stdout)
        if not data.get("logged_in"):
            return None
        account = {"account_id": str(int(data["steam_id"]) - _STEAMID64_BASE), "account_name": data["account"]}
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None
    remember_steam_account(account)
    store_aurelia_session(account["account_id"])
    return account


def read_aurelia_account():
    return _aurelia_session_status("--health")


def reconnect_aurelia_account():
    return _aurelia_session_status("--reconnect")


def read_aurelia_library(account_id):
    account = read_aurelia_account()
    if not account or account["account_id"] != account_id:
        return []
    try:
        games = json.loads(subprocess.run([AURELIA, "--json", "list"], capture_output=True, text=True, timeout=60).stdout)
        return [(str(game["app_id"]), game["name"]) for game in games
                if game.get("is_owned")]
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return []


_installed_games_cache = {}


def _path_mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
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
            state_flags = None

            with open(manifest, "r", errors="ignore") as f:
                for line in f:
                    if '"name"' in line and name is None:
                        name = line.split('"')[-2]
                    if '"LastOwner"' in line:
                        last_owner = line.split('"')[-2]
                    if '"StateFlags"' in line:
                        state_flags = line.split('"')[-2]

            if not state_flags or not state_flags.isdigit() or not int(state_flags) & 4:
                continue

            if family_members is not None and last_owner not in (None, "", "0"):
                try:
                    owner_account_id = str(int(last_owner) - _STEAMID64_BASE)
                except ValueError:
                    owner_account_id = None
                if owner_account_id != account_id and owner_account_id not in family_members:
                    continue

            if name:
                games.append((appid, name))

    return sorted(games, key=lambda x: x[1].lower())


def get_steam_app_library(appid):
    for lib in read_library_folders():
        try:
            with open(lib / "steamapps" / f"appmanifest_{appid}.acf", "r", errors="ignore") as f:
                flags = int(vdf.load(f).get("AppState", {}).get("StateFlags", 0))
        except (OSError, ValueError, SyntaxError):
            continue
        if flags & 4:
            return lib
    return None


def is_steam_app_installed(appid):
    return get_steam_app_library(appid) is not None


def read_steam_platforms(appid):
    try:
        result = subprocess.run([AURELIA, "--json", "info", str(appid)], capture_output=True, text=True, timeout=30)
        platforms = [p.lower() for p in json.loads(result.stdout).get("platforms") or []]
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        return None
    return [p for p in ("windows", "linux") if p in platforms] or None


def read_steam_compat_tools():
    try:
        with open(steam_folder / "config" / "config.vdf", "r", errors="ignore") as f:
            mapping = vdf.load(f)["InstallConfigStore"]["Software"]["Valve"]["Steam"]["CompatToolMapping"]
    except (OSError, KeyError, TypeError, SyntaxError):
        return {}
    return {appid: entry.get("name") for appid, entry in mapping.items() if isinstance(entry, dict) and entry.get("name")}


def read_steam_launch_options(appid, account_id):
    try:
        with open(USERDATA / str(account_id) / "config" / "localconfig.vdf", "r", errors="ignore") as f:
            apps = vdf.load(f)["UserLocalConfigStore"]["Software"]["Valve"]["Steam"]["apps"]
    except (OSError, KeyError, TypeError, SyntaxError):
        return ""
    return (apps.get(str(appid)) or {}).get("LaunchOptions", "")


def has_native_linux_build(appid):
    game_dir, _ = get_steam_app_paths(appid)
    if not game_dir or not game_dir.is_dir():
        return False
    native = False
    for root, _, files in os.walk(game_dir):
        for name in files:
            if name.lower().endswith(".exe"):
                return False
            if not native and ("." not in name or name.endswith((".so", ".x86_64", ".sh"))):
                try:
                    with open(os.path.join(root, name), "rb") as f:
                        native = f.read(4) == b"\x7fELF"
                except OSError:
                    pass
    return native


def is_steam_running():
    try:
        pid = int((Path.home() / ".steam/steam.pid").read_text().strip())
    except (OSError, ValueError):
        return False
    return pid > 0 and os.path.exists(f"/proc/{pid}")


def platform_build_missing(appid, platform):
    try:
        result = subprocess.run([AURELIA, "--json", "launch-targets", str(appid)], capture_output=True, text=True, timeout=30)
        targets = json.loads(result.stdout).get("targets") or []
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        return False
    return any(
        isinstance(target, dict) and target.get("platform") == platform and target.get("missing") == "build"
        for target in targets
    )


def has_aurelia_backlog(appid, platform, library=None):
    try:
        result = subprocess.run([AURELIA, "--json", "install", "list"], capture_output=True, text=True, timeout=30)
        entries = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    return any(
        str(entry.get("app_id")) == str(appid) and entry.get("platform") == platform
        and (not library or os.path.realpath(entry.get("library") or "") == os.path.realpath(library))
        for entry in entries if isinstance(entry, dict)
    )


def get_steam_install_space(appid, library=None, platform=None):
    libraries = read_library_folders()
    lib = Path(library) if library and os.path.isdir(library) else (libraries[0] if libraries else None)
    if lib is None or not os.path.exists(AURELIA):
        return None

    try:
        result = subprocess.run([AURELIA, "--json", "install", str(appid), "--dry-run", "--library", str(lib),
                                 "--platform", platform or "windows"],
                                capture_output=True, text=True, timeout=60)
        needed = int(json.loads(result.stdout)["disk_size"])
        free = shutil.disk_usage(lib).free
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        return None

    game_dir = get_steam_app_paths(appid)[0]
    if game_dir and game_dir.is_dir() and game_dir.is_relative_to(lib):
        needed -= sum(f.stat().st_size for f in game_dir.rglob("*") if f.is_file() and not f.is_symlink())

    return max(needed, 0), free, lib


def read_host_steam_account():
    if not steam_folder:
        return None
    try:
        with open(steam_folder.parent / "registry.vdf", "r", errors="ignore") as f:
            name = vdf.load(f)["Registry"]["HKCU"]["Software"]["Valve"]["Steam"].get("AutoLoginUser")
        with open(steam_folder / "config/loginusers.vdf", "r", errors="ignore") as f:
            users = vdf.load(f).get("users", {})
    except (OSError, KeyError, TypeError, SyntaxError):
        return None
    if not name:
        return None
    for steamid, info in users.items():
        if str(info.get("AccountName", "")).lower() == name.lower():
            try:
                return {"account_id": str(int(steamid) - _STEAMID64_BASE), "account_name": info["AccountName"]}
            except ValueError:
                return None
    return None


def prepare_steam_account(owner_id):
    account = read_aurelia_account()
    if owner_id and (not account or account["account_id"] != owner_id) and has_stored_session(owner_id):
        switch_aurelia_session(owner_id)
        account = read_aurelia_account()
    return account


def has_steam_app_files(appid):
    return any((lib / "steamapps" / f"appmanifest_{appid}.acf").exists() for lib in read_library_folders())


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
