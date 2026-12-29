import fcntl
import functools
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import urllib.parse
import zlib
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor

from faugus.path_manager import APPIMAGE_PATH, AURELIA, AVAILABLE_UPDATES, BNET_CONFIG, CANCELLED_UPDATES, COMPATIBILITY_DIRS, LAZYPEON, COVERS_DIR, FAUGUS_LAUNCHER_STATE_DIR, GAMES_JSON, GOG_CONFIG, GOGDL, ICONS_DIR, LEGENDARY, LEGENDARY_CONFIG, PROTON_CACHYOS, RUNNING_GAMES, UPDATES_DIR, subprocess_env


def github_api_headers(url):
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token and urllib.parse.urlsplit(url).hostname == "api.github.com":
        return {"Authorization": f"Bearer {token}"}
    return {}


def umu_game_id(gameid):
    return f"umu-faugus{zlib.crc32(gameid.encode()):08x}"


EPIC_INSTALLED = os.path.join(LEGENDARY_CONFIG, "installed.json")
GOG_INSTALLED = os.path.join(GOG_CONFIG, "installed.json")
GOG_AUTH = os.path.join(GOG_CONFIG, "auth.json")
BNET_INSTALLED = os.path.join(BNET_CONFIG, "installed.json")
_installed_cache = {}


def installed_mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def installed_game(path, app_name):
    mtime = installed_mtime(path)
    cached = _installed_cache.get(path)
    if not cached or mtime != cached[0]:
        installed = load_json_file(path, {}) if mtime else {}
        cached = _installed_cache[path] = (mtime, installed if isinstance(installed, dict) else {})
    return cached[1].get(app_name) if app_name else None


def epic_installed_game(app_name):
    return installed_game(EPIC_INSTALLED, app_name)


def epic_owned_dlcs(app_name):
    assets = load_json_file(os.path.join(LEGENDARY_CONFIG, "assets.json"), {}).get("Windows") or []

    def metadata(name):
        return load_json_file(os.path.join(LEGENDARY_CONFIG, "metadata", f"{name}.json"), {}).get("metadata") or {}

    game_id = metadata(app_name).get("id")
    if not game_id:
        return {}
    return {asset["app_name"]: asset["build_version"] for asset in assets
            if (metadata(asset["app_name"]).get("mainGameItem") or {}).get("id") == game_id}


def gog_installed_game(app_name):
    return installed_game(GOG_INSTALLED, app_name)


def bnet_installed_game(app_name):
    return installed_game(BNET_INSTALLED, app_name)


def gog_play_task(install_path, app_name):
    info = load_json_file(os.path.join(install_path, f"goggame-{app_name}.info"), {})
    tasks = info.get("playTasks") or [] if isinstance(info, dict) else []
    return next((task for task in tasks if task.get("isPrimary")), None)


def set_gog_installed(app_name, install_path=None):
    installed = load_json_file(GOG_INSTALLED, {})
    if not isinstance(installed, dict):
        installed = {}
    if install_path:
        task = gog_play_task(install_path, app_name) or {}
        installed[app_name] = {
            "install_path": install_path,
            "executable": task.get("path", "").replace("\\", "/"),
        }
    else:
        installed.pop(app_name, None)
    save_json_file(installed, GOG_INSTALLED)
    return installed.get(app_name)


def epic_error(output):
    lines = (output or "").splitlines()
    failures = [line.split("Failure:", 1)[1].strip() for line in lines if "Failure:" in line]
    if failures:
        return "\n".join(failures)
    errors = [line.split("ERROR:", 1)[-1].split("CRITICAL:", 1)[-1].strip()
              for line in lines if "ERROR:" in line or "CRITICAL:" in line]
    return errors[-1] if errors else ""


EPIC_PLAYTIME_URL = "https://library-service.live.use1a.on.epicgames.com/library/api/public/playtime/account/{}"
EPIC_PLAYTIME_QUEUE = os.path.join(FAUGUS_LAUNCHER_STATE_DIR, "epic-playtime.json")


def epic_session():
    path = os.path.join(LEGENDARY_CONFIG, "user.json")
    user = load_json_file(path, {})
    if not isinstance(user, dict) or not user.get("access_token"):
        return None
    try:
        expires = datetime.fromisoformat(user.get("expires_at", "").replace("Z", "+00:00"))
    except ValueError:
        expires = None
    if expires is None or expires - datetime.now(timezone.utc) < timedelta(minutes=5):
        try:
            subprocess.run([LEGENDARY, "status", "--json"], capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        user = load_json_file(path, {})
    return user if isinstance(user, dict) and user.get("access_token") else None


def epic_machine_id():
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            raw = open(path).read().strip().lower()
        except OSError:
            continue
        if re.fullmatch(r"[0-9a-f]{32}", raw):
            return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
    return "00000000-0000-4000-8000-0000656d6265"


def queue_epic_session(app_name, start, end):
    if end - start < 60:
        return
    account_id = load_json_file(os.path.join(LEGENDARY_CONFIG, "user.json"), {}).get("account_id")
    if not account_id:
        return
    queue = load_json_file(EPIC_PLAYTIME_QUEUE, [])
    queue.append({"account_id": account_id, "app_name": app_name, "start": int(start), "end": int(end)})
    save_json_file(queue, EPIC_PLAYTIME_QUEUE)


def sync_epic_playtime():
    import requests

    user = epic_session()
    if not user:
        return False
    account_id = user["account_id"]
    url = EPIC_PLAYTIME_URL.format(account_id)
    headers = {"Authorization": f"bearer {user['access_token']}"}

    queue = load_json_file(EPIC_PLAYTIME_QUEUE, [])
    keep = []
    for session in queue:
        if keep or session.get("account_id") != account_id:
            keep.append(session)
            continue
        body = {
            "machineId": epic_machine_id(),
            "artifactId": session["app_name"],
            "startTime": datetime.fromtimestamp(session["start"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "endTime": datetime.fromtimestamp(session["end"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        }
        try:
            status = requests.put(url, json=body, headers=headers, timeout=15).status_code
        except requests.RequestException:
            status = None
        if status is None or status >= 500 or status in (401, 429):
            keep.append(session)
    if keep != queue:
        save_json_file(keep, EPIC_PLAYTIME_QUEUE)

    try:
        response = requests.get(f"{url}/all", headers=headers, timeout=15)
        response.raise_for_status()
        totals = {item["artifactId"]: int(item.get("totalTime", 0)) for item in response.json() if item.get("artifactId")}
    except (requests.RequestException, ValueError, TypeError, KeyError):
        return False

    pending = {}
    for session in keep:
        if session.get("account_id") == account_id:
            pending[session["app_name"]] = pending.get(session["app_name"], 0) + session["end"] - session["start"]

    games = load_json_file(GAMES_JSON, [])
    changed = False
    for game in games:
        app_name = game.get("epic_app")
        if app_name in totals and game.get("cloud_saves", True):
            playtime = max(int(game.get("playtime") or 0), totals[app_name] + pending.get(app_name, 0))
            if playtime != game.get("playtime"):
                game["playtime"] = playtime
                changed = True
    if changed:
        save_json_file(games, GAMES_JSON)
    return changed


GOG_PLAYTIME_URL = "https://gameplay.gog.com/games/{}/users/{}/sessions"
GOG_PLAYTIME_QUEUE = os.path.join(FAUGUS_LAUNCHER_STATE_DIR, "gog-playtime.json")


def queue_gog_session(app_name, start, end):
    if end <= start:
        return
    user_id = load_json_file(os.path.join(GOG_CONFIG, "user.json"), {}).get("user_id")
    if not user_id:
        return
    queue = load_json_file(GOG_PLAYTIME_QUEUE, [])
    queue.append({"user_id": user_id, "app_name": app_name, "start": int(start), "end": int(end)})
    save_json_file(queue, GOG_PLAYTIME_QUEUE)


def sync_gog_playtime():
    import requests

    games = load_json_file(GAMES_JSON, [])
    if not any(game.get("gog_app") and game.get("cloud_saves", True) for game in games):
        return False
    try:
        result = subprocess.run([GOGDL, "--auth-config-path", GOG_AUTH, "auth"],
                                capture_output=True, text=True, timeout=60)
        credentials = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False
    if not isinstance(credentials, dict) or not credentials.get("access_token") or not credentials.get("user_id"):
        return False
    user_id = credentials["user_id"]
    headers = {"Authorization": f"Bearer {credentials['access_token']}"}

    queue = load_json_file(GOG_PLAYTIME_QUEUE, [])
    keep = [session for session in queue if session.get("user_id") != user_id]
    grouped = {}
    for session in queue:
        if session.get("user_id") == user_id:
            grouped.setdefault(session["app_name"], []).append(session)
    for app_name, sessions in grouped.items():
        minutes = round(sum(session["end"] - session["start"] for session in sessions) / 60)
        if minutes < 2:
            keep.extend(sessions)
            continue
        body = {"session_date": min(session["start"] for session in sessions), "time": minutes}
        try:
            status = requests.post(GOG_PLAYTIME_URL.format(app_name, user_id),
                                   json=body, headers=headers, timeout=15).status_code
        except requests.RequestException:
            status = None
        if status is None or status >= 500 or status in (401, 429):
            keep.extend(sessions)
    if keep != queue:
        save_json_file(keep, GOG_PLAYTIME_QUEUE)

    pending = {}
    for session in keep:
        if session.get("user_id") == user_id:
            pending[session["app_name"]] = pending.get(session["app_name"], 0) + session["end"] - session["start"]

    totals = {}
    for app_name in {game["gog_app"] for game in games if game.get("gog_app") and game.get("cloud_saves", True)}:
        try:
            response = requests.get(GOG_PLAYTIME_URL.format(app_name, user_id), headers=headers, timeout=15)
            response.raise_for_status()
            totals[app_name] = int(response.json().get("time_sum", 0)) * 60
        except (requests.RequestException, ValueError, TypeError, AttributeError):
            continue

    changed = False
    for game in games:
        app_name = game.get("gog_app")
        if app_name in totals and game.get("cloud_saves", True):
            playtime = max(int(game.get("playtime") or 0), totals[app_name] + pending.get(app_name, 0))
            if playtime != game.get("playtime"):
                game["playtime"] = playtime
                changed = True
    if changed:
        save_json_file(games, GAMES_JSON)
    return changed


def sync_steam_playtime():
    games = load_json_file(GAMES_JSON, [])
    if not any(game.get("steam_app") and game.get("cloud_saves", True) for game in games):
        return False
    try:
        result = subprocess.run([AURELIA, "--json", "list"], capture_output=True, text=True, timeout=120,
                                stdin=subprocess.DEVNULL, env={**os.environ, "AURELIA_NO_DAEMON": "1"})
        totals = {str(item["app_id"]): int(item.get("playtime_forever_minutes") or 0) * 60
                  for item in json.loads(result.stdout) if isinstance(item, dict) and item.get("app_id")}
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, KeyError):
        return False

    changed = False
    for game in games:
        app_id = game.get("steam_app")
        if app_id in totals and game.get("cloud_saves", True):
            playtime = max(int(game.get("playtime") or 0), totals[app_id])
            if playtime != game.get("playtime"):
                game["playtime"] = playtime
                changed = True
    if changed:
        save_json_file(games, GAMES_JSON)
    return changed


def game_wm_class(game):
    if game.get("runner") == "Steam":
        return None
    if game.get("steam_app"):
        return f"steam_app_{game['steam_app']}"
    match = re.search(r'(?:^|\s)GAMEID=["\']?(\S+?)["\']?(?:\s|$)', game.get("launch_arguments", "") or "")
    umu_id = match.group(1) if match else umu_game_id(game.get("gameid", ""))
    if re.fullmatch(r"umu-\w+", umu_id):
        return f"steam_app_{umu_id[4:]}"
    return "steam_app_0"


def stop_request_path(gameid):
    return os.path.join(FAUGUS_LAUNCHER_STATE_DIR, f"stop-{gameid}")


def update_queue_busy():
    try:
        with open(os.path.join(UPDATES_DIR, ".queue")) as queue:
            fcntl.flock(queue, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        pass
    return False


def read_game_update(gameid):
    try:
        with open(os.path.join(UPDATES_DIR, gameid)) as f:
            state = json.load(f)
    except FileNotFoundError:
        return None
    except ValueError:
        state = {}
    return state if not state.get("failed") and update_queue_busy() else None


def running_game_updates():
    try:
        return [gameid for gameid in os.listdir(UPDATES_DIR) if not gameid.startswith(".") and read_game_update(gameid) is not None]
    except FileNotFoundError:
        return []


def stop_game_update(gameid):
    try:
        os.remove(os.path.join(UPDATES_DIR, gameid))
    except FileNotFoundError:
        pass


def runner_command(gameid):
    if APPIMAGE_PATH:
        return [APPIMAGE_PATH, "--game", gameid], {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return [sys.executable, "-m", "faugus.runner", "--game", gameid], subprocess_env()


def next_game_update():
    queued = []
    for entry in os.scandir(UPDATES_DIR):
        if not entry.name.startswith(".") and load_json_file(entry.path, {}).get("active") is False:
            queued.append((entry.stat().st_mtime_ns, entry.name))
    return min(queued)[1] if queued else None


def run_update_queue(queue=None, command=runner_command):
    os.makedirs(UPDATES_DIR, exist_ok=True)
    gameid = next_game_update()
    if not gameid:
        return None
    if queue is None:
        with open(os.path.join(UPDATES_DIR, ".queue"), "w") as queue:
            try:
                fcntl.flock(queue, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            return run_update_queue(queue, command)
    cmd, env = command(gameid)
    return subprocess.Popen(cmd + ["--update"], env=env, stdin=queue, start_new_session=True)


def queue_game_update(gameid, quiet=False):
    if read_game_update(gameid) is not None:
        return
    os.makedirs(UPDATES_DIR, exist_ok=True)
    temp = os.path.join(UPDATES_DIR, f".{gameid}")
    with open(temp, "w") as f:
        json.dump({"active": False, "quiet": quiet}, f)
    os.replace(temp, os.path.join(UPDATES_DIR, gameid))


def kill_by_faugusid(gameid):
    if not gameid:
        return

    marker = f"FAUGUSID={gameid}".encode()
    own_pid = os.getpid()
    own_sid = os.getsid(0)
    processes = {}
    sessions = set()

    for entry in os.scandir("/proc"):
        if not entry.name.isdigit() or int(entry.name) == own_pid:
            continue
        pid = int(entry.name)
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                processes[pid] = int(f.read().rsplit(b")", 1)[1].split()[3])
            with open(f"/proc/{pid}/environ", "rb") as f:
                environ = f.read()
        except (OSError, ValueError, IndexError):
            continue
        if marker in environ.split(b"\0"):
            sessions.add(processes[pid])
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    sessions.discard(own_sid)
    for pid, sid in processes.items():
        if sid in sessions:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def ensure_parent_dir(path):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def atomic_write(filepath, write_func):
    ensure_parent_dir(filepath)
    dir_name = os.path.dirname(filepath) or "."
    fd, tmp_path = tempfile.mkstemp(dir=dir_name, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            write_func(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, filepath)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def load_json_file(filepath, default=None):
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default if default is not None else []


def save_json_file(data, filepath, indent=4):
    atomic_write(filepath, lambda f: json.dump(data, f, indent=indent, ensure_ascii=False))


def build_lossless_env(lossless_enabled, lossless_multiplier, lossless_flow,
                       lossless_performance, lossless_hdr, lossless_present):
    parts = []
    if not lossless_enabled:
        return parts
    parts.append("LSFG_LEGACY=1")
    parts.append("LSFGVK_ENV=1")
    if lossless_multiplier:
        parts.append(f"LSFG_MULTIPLIER={lossless_multiplier}")
        parts.append(f"LSFGVK_MULTIPLIER={lossless_multiplier}")
    if lossless_flow:
        parts.append(f"LSFG_FLOW_SCALE={lossless_flow/100}")
        parts.append(f"LSFGVK_FLOW_SCALE={lossless_flow/100}")
    parts.append(f"LSFG_PERFORMANCE_MODE={1 if lossless_performance else 0}")
    parts.append(f"LSFGVK_PERFORMANCE_MODE={1 if lossless_performance else 0}")
    parts.append(f"LSFG_HDR_MODE={1 if lossless_hdr else 0}")
    if lossless_present:
        parts.append(f"LSFG_EXPERIMENTAL_PRESENT_MODE={lossless_present}")
    return parts


def expand_path(value):
    if not value:
        return value
    return os.path.expandvars(os.path.expanduser(value))


def resolve_protonpath(runner):
    return PROTON_CACHYOS if runner == "Proton-CachyOS (System)" else runner


def resolve_game_runner(runner):
    if runner != "Default":
        return runner
    from faugus.config_manager import ConfigManager
    return ConfigManager().config.get('default-runner', '').strip('"')


def resolve_game_runtime(runtime):
    if runtime != "Default":
        return runtime
    from faugus.config_manager import ConfigManager
    return ConfigManager().config.get('default-runtime', '').strip('"')


_gpus_cache = None


def get_gpus():
    global _gpus_cache
    if _gpus_cache is None:
        _gpus_cache = scan_gpus()
    return [dict(gpu) for gpu in _gpus_cache]


def scan_gpus():
    gpus = []
    drm = "/sys/class/drm"
    try:
        cards = sorted(c for c in os.listdir(drm) if re.fullmatch(r"card\d+", c))
    except OSError:
        return gpus

    for card in cards:
        device = os.path.join(drm, card, "device")
        try:
            with open(os.path.join(device, "uevent")) as f:
                slot = next(l.split("=", 1)[1].strip() for l in f if l.startswith("PCI_SLOT_NAME="))
            with open(os.path.join(device, "vendor")) as f:
                vendor = f.read().strip()[2:]
            with open(os.path.join(device, "device")) as f:
                device_id = f.read().strip()[2:]
        except (OSError, StopIteration):
            continue

        name = slot
        try:
            out = subprocess.check_output(["lspci", "-s", slot, "-mm"], text=True, timeout=5)
            parts = shlex.split(out.strip())
            vendor_name = {"10de": "NVIDIA", "1002": "AMD", "8086": "Intel"}.get(vendor, parts[2])
            model = re.search(r"\[(.+)\]", parts[3])
            name = "{} {}".format(vendor_name, model.group(1) if model else parts[3])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass

        gpus.append({"slot": slot, "vendor": vendor, "device": device_id, "name": name})
    return gpus


@functools.cache
def get_steamgriddb_session():
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=0.3,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry, pool_maxsize=16)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def fetch_steamgriddb_candidates(api_key, game_name, limit=12, game_id=None, steam_appid=None):
    import requests
    from urllib.parse import quote

    session = get_steamgriddb_session()
    headers = {"Authorization": f"Bearer {api_key}"}
    result = {"game_id": None, "grids": [], "heroes": [], "icons": []}

    try:
        if steam_appid is not None:
            id_type, lookup_id = "steam", steam_appid
        else:
            if game_id is None:
                search = session.get(
                    f"https://www.steamgriddb.com/api/v2/search/autocomplete/{quote(game_name)}",
                    headers=headers, timeout=10,
                )
                search.raise_for_status()
                results = search.json().get("data") or []
                if not results:
                    return result
                game_id = results[0]["id"]
            id_type, lookup_id = "game", game_id
            result["game_id"] = game_id

        endpoints = {
            "grids": (f"https://www.steamgriddb.com/api/v2/grids/{id_type}/{lookup_id}", {"dimensions": "600x900"}),
            "heroes": (f"https://www.steamgriddb.com/api/v2/heroes/{id_type}/{lookup_id}", {}),
            "icons": (f"https://www.steamgriddb.com/api/v2/icons/{id_type}/{lookup_id}", {}),
        }

        def fetch_one(key):
            url, params = endpoints[key]
            try:
                response = session.get(url, headers=headers, params=params, timeout=10)
                if response.ok:
                    data = response.json().get("data") or []
                    return key, [
                        {"url": item["url"], "thumb": item.get("thumb") or item["url"]}
                        for item in data[:limit] if item.get("url")
                    ]
            except requests.RequestException:
                pass
            return key, []

        with ThreadPoolExecutor(max_workers=3) as pool:
            for key, items in pool.map(fetch_one, endpoints.keys()):
                result[key] = items

        return result
    except requests.RequestException:
        return result


def load_json_file_or_none(filepath):
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []
    except (json.JSONDecodeError, OSError) as e:
        print(f"Faugus Launcher: refusing to touch {filepath}, failed to read it ({e})")
        return None


def latest_installed_umu_proton():
    names = set()
    for compat_dir in COMPATIBILITY_DIRS:
        if not os.path.isdir(compat_dir):
            continue
        for entry in os.listdir(compat_dir):
            if entry.startswith("UMU-Proton-") and os.path.isdir(os.path.join(compat_dir, entry)):
                names.add(entry)
    return max(names, key=version_key) if names else None


def update_games_json():
    games = load_json_file_or_none(GAMES_JSON)
    if not games:
        return

    changed = False

    for game in games:
        if game.get("runner") == "Proton-CachyOS":
            game["runner"] = "Proton-CachyOS (System)"
            changed = True

        if game.get("runner") == "":
            game["runner"] = latest_installed_umu_proton() or "Default"
            changed = True

        if game.get("disable_umu") and game.get("runtime") != "disable-runtime":
            game["runtime"] = "disable-runtime"
            changed = True

        if "favorite" in game:
            if game["favorite"] == True:
                game["category"] = False

            game.pop("favorite")
            changed = True

        game_id = game.get("gameid")

        if game_id:
            ico_path = os.path.join(ICONS_DIR, f"{game_id}.ico")
            png_path = os.path.join(ICONS_DIR, f"{game_id}.png")

            if os.path.exists(png_path):
                new_icon_path = png_path
            elif os.path.exists(ico_path):
                new_icon_path = ico_path
            else:
                new_icon_path = png_path

            if game.get("icon") != new_icon_path:
                game["icon"] = new_icon_path
                changed = True

            if game.get("cover"):
                new_cover_path = os.path.join(COVERS_DIR, f"{game_id}.png")
                if game.get("cover") != new_cover_path:
                    game["cover"] = new_cover_path
                    changed = True

    if changed:
        save_json_file(games, GAMES_JSON)


def version_key(v):
    cleaned = re.sub(r'^[^\d]+', '', v)
    parts = re.split(r'(\d+)', cleaned)
    return [int(p) if p.isdigit() else p for p in parts]


GOG_BUILDS_URL = "https://content-system.gog.com/products/{}/os/windows/builds?generation=2"


def epic_updates(app_names):
    subprocess.run([LEGENDARY, "list-installed", "--check-updates", "--json"], capture_output=True, timeout=120, check=True)
    assets = load_json_file(os.path.join(LEGENDARY_CONFIG, "assets.json"), {}).get("Windows") or []
    versions = {asset["app_name"]: asset["build_version"] for asset in assets}

    def outdated(app_name, version):
        installed = epic_installed_game(app_name)
        return bool(installed and version and installed["version"] != version)

    return {app_name for app_name in app_names
            if outdated(app_name, versions.get(app_name))
            or any(outdated(dlc, version) for dlc, version in epic_owned_dlcs(app_name).items())}


def gog_updates(app_names):
    import requests

    updates = set()
    for app_name in app_names:
        build = load_json_file(os.path.join(GOG_CONFIG, "heroic_gogdl", "manifests", app_name), {}).get("buildId")
        if not build:
            continue
        try:
            items = requests.get(GOG_BUILDS_URL.format(app_name), timeout=15).json()["items"]
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"Failed to check {app_name} for updates: {e}", file=sys.stderr)
            continue
        latest = next((item["build_id"] for item in items if not item.get("branch")), None)
        if latest and str(latest) != str(build):
            updates.add(app_name)
    return updates


def bnet_updates(app_names):
    updates = set()
    for app_name in app_names:
        result = subprocess.run([LAZYPEON, "info", app_name, "--json"], capture_output=True, text=True, timeout=60, check=True)
        if json.loads(result.stdout)["version"] != bnet_installed_game(app_name)["version"]:
            updates.add(app_name)
    return updates


def steam_updates(app_names):
    result = subprocess.run([AURELIA, "--json", "update"], capture_output=True, text=True, timeout=120, check=True,
                            stdin=subprocess.DEVNULL, env={**os.environ, "AURELIA_NO_DAEMON": "1"})
    return {str(game["app_id"]) for game in json.loads(result.stdout)["updates"]}.intersection(app_names)


def save_available_updates(results):
    available = set(load_json_file(AVAILABLE_UPDATES, []))
    updated = {gameid for gameid in available if results.get(gameid, True)} | {gameid for gameid in results if results[gameid]}
    if updated != available:
        save_json_file(sorted(updated), AVAILABLE_UPDATES)


def check_game_updates(gameids=None):
    from faugus.steam_setup import steam_installed_game

    games = [game for game in load_json_file(GAMES_JSON, []) if gameids is None or game["gameid"] in gameids]
    checks = (
        ("epic_app", epic_installed_game, epic_updates),
        ("gog_app", gog_installed_game, gog_updates),
        ("bnet_app", bnet_installed_game, bnet_updates),
        ("steam_app", steam_installed_game, steam_updates),
    )

    def check(field, installed, find_updates):
        app_names = {game[field] for game in games
                     if game.get(field) and game.get("update_check", True) and installed(game[field])}
        if not app_names:
            return {}
        try:
            updates = find_updates(app_names)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
            print(f"Failed to check for game updates: {e}", file=sys.stderr)
            return {}
        return {game["gameid"]: game[field] in updates for game in games if game.get(field) in app_names}

    results = {}
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        for result in pool.map(lambda args: check(*args), checks):
            results.update(result)
    save_available_updates(results)
    return results


def auto_update_games():
    if any(os.path.exists(f"/proc/{pid}") for pid in load_json_file(RUNNING_GAMES, {}).values()):
        return
    cancelled = load_json_file(CANCELLED_UPDATES, [])
    gameids = {game["gameid"] for game in load_json_file(GAMES_JSON, [])
               if game.get("auto_update") and game.get("update_check", True) and game["gameid"] not in cancelled}
    if not gameids:
        return
    for gameid, available in check_game_updates(gameids).items():
        if available:
            queue_game_update(gameid, quiet=True)
    run_update_queue()


if __name__ == "__main__":
    if "--auto-update" in sys.argv:
        auto_update_games()
        raise SystemExit(0)
    if "--game-updates" in sys.argv:
        print(json.dumps(check_game_updates()))
        raise SystemExit(0)
    epic_changed = sync_epic_playtime()
    gog_changed = sync_gog_playtime()
    steam_changed = sync_steam_playtime()
    raise SystemExit(0 if epic_changed or gog_changed or steam_changed else 1)
