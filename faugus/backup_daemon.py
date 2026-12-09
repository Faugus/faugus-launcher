import calendar
import fcntl
import os
import shutil
import subprocess
import sys
import tarfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from gi.repository import GLib, Gio

from faugus.language_config import *
from faugus.core import load_json_file, save_json_file, expand_path

_background_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="faugus-backup-worker")


def run_in_background(fn, *args, **kwargs):
    return _background_executor.submit(fn, *args, **kwargs)


def load_config():
    return load_json_file(CONFIG_FILE_DIR, default={})


def save_config(config):
    save_json_file(config, CONFIG_FILE_DIR)


def get_dir_inode_map(path, cancelled=None):
    sizes = {}
    unique_size = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        if cancelled is not None and cancelled():
            return {}
        for name in filenames:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if st.st_nlink > 1:
                sizes[(st.st_dev, st.st_ino)] = st.st_size
            else:
                unique_size += st.st_size
    sizes[("unique", path)] = unique_size
    return sizes


def get_dir_size(path):
    return sum(get_dir_inode_map(path).values())


def faugus_roots():
    return {
        "config": os.path.realpath(os.path.dirname(CONFIG_FILE_DIR)),
        "data": os.path.realpath(FAUGUS_LAUNCHER_SHARE_DIR),
        "state": os.path.realpath(FAUGUS_LAUNCHER_STATE_DIR),
    }


def filter_selected_games(all_games, ids):
    return [g for g in all_games if isinstance(g, dict) and g.get("gameid") in ids]


def image_basenames(games):
    basenames = set()
    for entry in games:
        basenames.add(f"{entry['gameid']}.png")
        for field in ("cover", "icon"):
            value = entry.get(field) or ""
            if value:
                basenames.add(os.path.basename(value))
    return basenames


def get_settings_size_bytes():
    combined = {}
    temp_root = os.path.realpath(FAUGUS_TEMP)
    for root in faugus_roots().values():
        if not os.path.isdir(root):
            continue
        for entry in os.scandir(root):
            if entry.path == temp_root:
                continue
            if entry.is_dir(follow_symlinks=False):
                combined.update(get_dir_inode_map(entry.path))
            else:
                try:
                    st = os.lstat(entry.path)
                    combined[(st.st_dev, st.st_ino)] = st.st_size
                except OSError:
                    continue
    return sum(combined.values())


def format_size(num_bytes):
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.2f} {unit}"
        size /= 1024


def get_free_space_bytes(path):
    while path and not os.path.isdir(path):
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent
    if not path:
        return None
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def estimate_backup_size_bytes(prefixes, shortcuts, protons):
    total = get_settings_size_bytes()
    for entry in shortcuts:
        for file_path in entry.get("files") or []:
            try:
                total += os.path.getsize(file_path)
            except OSError:
                pass
    for entry in (*prefixes, *protons):
        if os.path.isdir(entry.get("path", "")):
            total += get_dir_size(entry["path"])
    return total


def list_game_prefixes():
    games = load_json_file(GAMES_JSON, default=[])
    result = []
    for game in games:
        if not isinstance(game, dict):
            continue
        if game.get('runner') == 'Steam':
            continue
        prefix = game.get('prefix', '')
        if not prefix:
            continue
        path = expand_path(prefix)
        if not path:
            continue
        gameid = game.get('gameid', '')
        title = game.get('title', '') or gameid
        if not gameid:
            continue
        result.append({"gameid": gameid, "title": title, "path": path, "has_prefix": os.path.isdir(path)})

    result.sort(key=lambda item: item["title"].lower())

    config = load_config()
    default_prefix_base = expand_path(config.get("default-prefix", "").strip('"'))
    if default_prefix_base:
        default_path = os.path.join(default_prefix_base, "default")
        if os.path.isdir(default_path):
            result.insert(0, {"gameid": "default", "title": _("Default Prefix"), "path": default_path, "has_prefix": True})

    return result


def list_installed_protons():
    result = []
    seen = set()
    for compat_dir in COMPATIBILITY_DIRS:
        compat_dir = str(compat_dir)
        if not os.path.isdir(compat_dir):
            continue
        for entry in os.listdir(compat_dir):
            if entry in seen:
                continue
            entry_path = os.path.join(compat_dir, entry)
            if not os.path.isdir(entry_path):
                continue
            seen.add(entry)
            result.append({"gameid": entry, "title": entry, "path": entry_path})

    result.sort(key=lambda item: item["title"].lower())
    return result


def list_faugus_shortcut_files():
    apps, desktop = [], []
    for target_list, base_dir in ((apps, APP_DIR), (desktop, DESKTOP_DIR)):
        base = Path(base_dir)
        if not base.is_dir():
            continue
        for entry in base.glob("*.desktop"):
            try:
                content = entry.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if LAUNCHER_PATH and LAUNCHER_PATH in content:
                target_list.append(entry)
    return apps, desktop


def list_game_prefixes_with_shortcuts():
    items = list_game_prefixes()
    known_gameids = {item["gameid"] for item in items if item["gameid"] != "default"}

    apps_files, desktop_files = list_faugus_shortcut_files()
    all_files = apps_files + desktop_files
    leftover_files = [f for f in all_files if f.stem not in known_gameids]

    for item in items:
        gameid = item["gameid"]
        if gameid == "default":
            item["shortcut_files"] = leftover_files
        else:
            item["shortcut_files"] = [f for f in all_files if f.stem == gameid]

    return items


def send_desktop_notification(title, body):
    try:
        icon = Gio.ThemedIcon.new("io.github.Faugus.faugus-launcher")
        notification = {
            "title": GLib.Variant("s", title),
            "body": GLib.Variant("s", body),
            "icon": icon.serialize(),
            "priority": GLib.Variant("s", "normal"),
        }
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Notification",
            "AddNotification",
            GLib.Variant("(sa{sv})", (
                f"faugus-backup-{uuid.uuid4()}", notification
            )),
            None,
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
    except GLib.Error:
        pass


def _link_or_copy(src, dst, *, follow_symlinks=True):
    try:
        os.link(src, dst, follow_symlinks=follow_symlinks)
    except OSError:
        shutil.copy2(src, dst, follow_symlinks=follow_symlinks)


def _copy_dir_including(src, dst, included_basenames, copy_function=_link_or_copy):
    os.makedirs(dst, exist_ok=True)
    for entry in os.scandir(src):
        if entry.name not in included_basenames:
            continue
        target = os.path.join(dst, entry.name)
        if entry.is_dir():
            shutil.copytree(entry.path, target, dirs_exist_ok=True, copy_function=copy_function)
        else:
            copy_function(entry.path, target)


BACKUP_LOCK_FILE = os.path.join(FAUGUS_LAUNCHER_STATE_DIR, "backup.lock")
BACKUP_CANCEL_FILE = os.path.join(FAUGUS_LAUNCHER_STATE_DIR, "backup.cancel")


class BackupCancelled(Exception):
    pass


def is_backup_running():
    try:
        with open(BACKUP_LOCK_FILE) as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


def request_backup_cancel():
    os.makedirs(FAUGUS_LAUNCHER_STATE_DIR, exist_ok=True)
    open(BACKUP_CANCEL_FILE, "w").close()


def _raise_if_backup_cancelled():
    if os.path.exists(BACKUP_CANCEL_FILE):
        raise BackupCancelled()


def _move_unless_cancelled(src, dst, advance):
    try:
        os.rename(src, dst)
        advance(os.path.getsize(dst))
        return
    except OSError:
        pass
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        offset = 0
        while sent := os.sendfile(fout.fileno(), fin.fileno(), offset, 8 * 1024 * 1024):
            _raise_if_backup_cancelled()
            offset += sent
            advance(sent)
    shutil.copystat(src, dst)
    os.remove(src)


def _device_of(path):
    while not os.path.exists(path):
        path = os.path.dirname(path)
    return os.stat(path).st_dev


def perform_backup(dest_path, prefixes=None, shortcuts=None, protons=None, games=None, progress=None, expected_bytes=0):
    prefixes = prefixes or []
    shortcuts = shortcuts or []
    protons = protons or []
    games = games or []
    dest_path = expand_path(dest_path)
    temp_dir = os.path.join(FAUGUS_TEMP, "temp-backup")
    now = datetime.now()
    archive_path = os.path.join(FAUGUS_TEMP, f"faugus-launcher-{now.strftime('%Y-%m-%d')}.tar")
    moving = False
    phase_weights = [0, 1, 0]
    phase_base = 0.0
    phase_span = 0.0
    phase_total = 1
    phase_done = 0

    def advance(size):
        nonlocal phase_done
        if progress:
            phase_done += size
            progress(phase_base + phase_span * min(1.0, phase_done / phase_total))

    def start_phase(index, total):
        nonlocal phase_base, phase_span, phase_total, phase_done
        weight_sum = sum(phase_weights)
        phase_base = sum(phase_weights[:index]) / weight_sum
        phase_span = phase_weights[index] / weight_sum
        phase_total, phase_done = max(1, total), 0

    def copy_file(src, dst, *, follow_symlinks=True):
        _raise_if_backup_cancelled()
        _link_or_copy(src, dst, follow_symlinks=follow_symlinks)
        if progress:
            advance(os.path.getsize(dst))

    def add_member(info):
        _raise_if_backup_cancelled()
        advance(info.size)
        return info

    os.makedirs(FAUGUS_LAUNCHER_STATE_DIR, exist_ok=True)
    if os.path.exists(BACKUP_CANCEL_FILE):
        os.remove(BACKUP_CANCEL_FILE)
    lock_file = open(BACKUP_LOCK_FILE, "w")
    fcntl.flock(lock_file, fcntl.LOCK_EX)

    try:
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir)
        os.makedirs(temp_dir, exist_ok=True)

        if progress:
            temp_device = _device_of(temp_dir)
            sources = list(faugus_roots().values()) + [item["path"] for item in prefixes + protons]
            phase_weights[0] = int(any(os.path.isdir(path) and _device_of(path) != temp_device for path in sources))
            phase_weights[2] = int(_device_of(dest_path) != temp_device)
            start_phase(0, expected_bytes)

        manifest = {
            "version": 2,
            "games": [],
            "prefixes": [],
            "shortcuts": [],
            "protons": [],
        }

        settings_dir = os.path.join(temp_dir, "settings")
        temp_root = os.path.realpath(FAUGUS_TEMP)

        filtered_games = filter_selected_games(load_json_file(GAMES_JSON, default=[]), games)
        for entry in filtered_games:
            manifest["games"].append({"gameid": entry["gameid"], "title": entry.get("title", entry["gameid"])})
        included_image_basenames = image_basenames(filtered_games)

        for root_name, root_path in faugus_roots().items():
            _raise_if_backup_cancelled()
            if not os.path.isdir(root_path):
                continue
            dst_root = os.path.join(settings_dir, root_name)
            for entry in os.scandir(root_path):
                if entry.path == temp_root:
                    continue
                os.makedirs(dst_root, exist_ok=True)
                target = os.path.join(dst_root, entry.name)
                if entry.name == "games.json":
                    save_json_file(filtered_games, target)
                elif entry.name in ("covers", "banners", "icons"):
                    _copy_dir_including(entry.path, target, included_image_basenames, copy_file)
                elif entry.is_dir(follow_symlinks=False):
                    shutil.copytree(entry.path, target, dirs_exist_ok=True, copy_function=copy_file)
                else:
                    copy_file(entry.path, target)

        for prefix_info in prefixes:
            _raise_if_backup_cancelled()
            gameid = prefix_info["gameid"]
            src = prefix_info["path"]
            dst = os.path.join(temp_dir, "prefixes", gameid)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=True, copy_function=copy_file)
            manifest["prefixes"].append({
                "gameid": gameid,
                "title": prefix_info["title"],
                "original_path": src,
            })

        for shortcut_info in shortcuts:
            _raise_if_backup_cancelled()
            gameid = shortcut_info["gameid"]
            files = shortcut_info.get("files") or []
            dst_dir = os.path.join(temp_dir, "shortcuts", gameid)
            if files:
                os.makedirs(dst_dir, exist_ok=True)
                for f in files:
                    shutil.copy2(f, os.path.join(dst_dir, os.path.basename(f)))
            if gameid == "default" and os.path.isdir(SHORTCUT_ICONS_DIR):
                shutil.copytree(SHORTCUT_ICONS_DIR, os.path.join(dst_dir, "icons"), dirs_exist_ok=True, copy_function=_link_or_copy)
            manifest["shortcuts"].append({
                "gameid": gameid,
                "title": shortcut_info["title"],
                "original_paths": [str(f) for f in files],
            })

        for proton_info in protons:
            _raise_if_backup_cancelled()
            gameid = proton_info["gameid"]
            src = proton_info["path"]
            dst = os.path.join(temp_dir, "protons", gameid)
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=True, copy_function=copy_file)
            manifest["protons"].append({
                "gameid": gameid,
                "title": proton_info["title"],
                "original_path": src,
            })

        _raise_if_backup_cancelled()

        save_json_file(manifest, os.path.join(temp_dir, "manifest.json"))

        marker_path = os.path.join(temp_dir, ".faugus_marker")
        with open(marker_path, "w") as f:
            f.write("faugus-launcher-backup")

        start_phase(1, phase_done)
        with tarfile.open(archive_path, "w") as tar:
            tar.add(temp_dir, arcname=".", filter=add_member)
        shutil.rmtree(temp_dir)

        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        if os.path.exists(dest_path):
            dest_path = unique_backup_path(os.path.dirname(dest_path), os.path.basename(dest_path))

        start_phase(2, os.path.getsize(archive_path))
        moving = True
        _move_unless_cancelled(archive_path, dest_path, advance)

        return now.strftime("%Y-%m-%d %H:%M")
    except BackupCancelled:
        shutil.rmtree(temp_dir, ignore_errors=True)
        for path in (archive_path, dest_path if moving else None):
            if path and os.path.exists(path):
                os.remove(path)
        raise
    finally:
        for state_file in (BACKUP_LOCK_FILE, BACKUP_CANCEL_FILE):
            try:
                os.remove(state_file)
            except OSError:
                pass
        lock_file.close()


def resolve_excluded_ids(config, new_key, old_key, all_ids):
    if new_key in config:
        return set(config.get(new_key, []) or [])
    if old_key in config:
        return all_ids - set(config.get(old_key, []) or [])
    return set()


def backup_selection_from_config(config):
    entries = list_game_prefixes_with_shortcuts()
    game_ids = {entry["gameid"] for entry in entries}
    shortcut_ids = {entry["gameid"] for entry in entries if entry["shortcut_files"]}

    excluded_game_ids = set(config.get('backup-excluded-game-ids', []) or [])
    excluded_prefix_ids = resolve_excluded_ids(config, 'backup-excluded-prefix-ids', 'backup-prefix-ids', game_ids)
    excluded_shortcut_ids = resolve_excluded_ids(config, 'backup-excluded-shortcut-ids', 'backup-shortcut-ids', shortcut_ids)
    proton_ids = set(config.get('backup-proton-ids', []) or [])

    games = [gameid for gameid in game_ids if gameid not in excluded_game_ids]
    prefixes = [entry for entry in entries if entry["gameid"] not in excluded_prefix_ids]
    shortcuts = [
        {"gameid": entry["gameid"], "title": entry["title"], "files": entry["shortcut_files"]}
        for entry in entries if entry["shortcut_files"] and entry["gameid"] not in excluded_shortcut_ids
    ]
    protons = [entry for entry in list_installed_protons() if entry["gameid"] in proton_ids]
    return prefixes, shortcuts, protons, games


def run_backup_with_notification(dest_path, prefixes, shortcuts=None, protons=None, games=None, progress=None, expected_bytes=0):
    send_desktop_notification("Faugus", _("Backup started"))
    try:
        new_date = perform_backup(
            dest_path,
            prefixes=prefixes,
            shortcuts=shortcuts,
            protons=protons,
            games=games,
            progress=progress,
            expected_bytes=expected_bytes,
        )
    except BackupCancelled:
        send_desktop_notification("Faugus", _("Backup cancelled"))
        return None
    send_desktop_notification("Faugus", _("Backup completed"))
    return new_date


_MODULE_DAEMON_ARGS = [sys.executable, "-m", "faugus.backup_daemon", "--daemon"]


def _daemon_autostart_exec_args():
    if IS_FLATPAK:
        return ["flatpak", "run", f"--command={LAUNCHER_PATH}", "io.github.Faugus.faugus-launcher", "--daemon"]
    if LAUNCHER_MODULE_ARGS:
        return _MODULE_DAEMON_ARGS
    return [LAUNCHER_PATH, "--daemon"]


def _daemon_spawn_args():
    if LAUNCHER_MODULE_ARGS or IS_FLATPAK:
        return _MODULE_DAEMON_ARGS
    return [LAUNCHER_PATH, "--daemon"]


def _daemon_token_path():
    return os.path.join(FAUGUS_LAUNCHER_STATE_DIR, "daemon.token")


def _perform_scheduled_backup(config):
    dest_dir = config.get('backup-dest-dir', '') or os.path.expanduser("~")
    dest_path = unique_backup_path(dest_dir)
    prefixes, shortcuts, protons, games = backup_selection_from_config(config)

    needed_bytes = estimate_backup_size_bytes(prefixes, shortcuts, protons)
    free_bytes = get_free_space_bytes(expand_path(dest_dir))
    if free_bytes is not None and needed_bytes > free_bytes:
        send_desktop_notification(
            "Faugus",
            _("Backup failed: not enough disk space ({} needed, {} available).").format(
                format_size(needed_bytes), format_size(free_bytes)),
        )
        suppress_immediate_auto_backup(config)
        return

    new_date = run_backup_with_notification(dest_path, prefixes, shortcuts, protons, games)
    if new_date is None:
        suppress_immediate_auto_backup(config)
        return
    config['backup-last-date'] = new_date
    config['backup-last-auto-date'] = new_date
    save_config(config)


def _run_scheduled_backup_if_due(config):
    if not should_run_backup(config):
        return

    def worker():
        try:
            _perform_scheduled_backup(config)
        except Exception:
            send_desktop_notification("Faugus", _("Backup failed."))
            suppress_immediate_auto_backup(config)

    run_in_background(worker)


_daemon_timer_id = None


def _daemon_timer_tick():
    try:
        _run_scheduled_backup_if_due(load_config())
    except Exception:
        pass
    return True


def _daemon_process_running():
    try:
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            try:
                with open(f"/proc/{entry.name}/cmdline", "rb") as f:
                    cmdline = f.read().decode(errors="ignore")
            except OSError:
                continue
            if "faugus.backup_daemon" in cmdline and "--daemon" in cmdline:
                return True
    except OSError:
        pass
    return False


def start_daemon_now():
    global _daemon_timer_id
    if _daemon_timer_id is None:
        _daemon_timer_id = GLib.timeout_add_seconds(60, _daemon_timer_tick)
        _daemon_timer_tick()

    if _daemon_process_running():
        return

    try:
        proc = subprocess.Popen(
            _daemon_spawn_args(),
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        GLib.child_watch_add(proc.pid, lambda pid, status: None)
    except OSError:
        pass


def stop_daemon():
    global _daemon_timer_id
    if _daemon_timer_id is not None:
        GLib.source_remove(_daemon_timer_id)
        _daemon_timer_id = None

    try:
        os.makedirs(FAUGUS_LAUNCHER_STATE_DIR, exist_ok=True)
        with open(_daemon_token_path(), "w") as f:
            f.write("__stopped__")
    except OSError:
        pass


def setup_autostart(enable):
    autostart_dir = os.path.expanduser("~/.config/autostart")
    desktop_file = os.path.join(autostart_dir, "faugus-backup.desktop")

    if enable:
        os.makedirs(autostart_dir, exist_ok=True)
        exec_line = "Exec=" + " ".join(_daemon_autostart_exec_args()) + "\n"
        with open(desktop_file, "w") as f:
            f.write("[Desktop Entry]\n")
            f.write("Type=Application\n")
            f.write("Name=Faugus Backup Service\n")
            f.write(exec_line)
            f.write("Hidden=false\n")
            f.write("NoDisplay=false\n")
            f.write("X-GNOME-Autostart-enabled=true\n")
        start_daemon_now()
    else:
        if os.path.exists(desktop_file):
            os.remove(desktop_file)
        stop_daemon()


def backup_filename():
    return f"faugus-launcher-{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.tar"


def unique_backup_path(dest_dir, filename=None):
    dest_dir = expand_path(dest_dir)
    filename = filename or backup_filename()
    stem, extension = os.path.splitext(filename)
    path = os.path.join(dest_dir, filename)
    suffix = 2
    while os.path.exists(path):
        path = os.path.join(dest_dir, f"{stem}-{suffix}{extension}")
        suffix += 1
    return path


def suppress_immediate_auto_backup(config):
    if 'backup-last-auto-date' in config or config.get('backup-auto-enabled') == 'True':
        config['backup-last-auto-date'] = datetime.now().strftime("%Y-%m-%d %H:%M")
        save_config(config)


def get_last_monthly_target(today, target_day):
    def safe_replace(date_obj, day):
        try:
            return date_obj.replace(day=day)
        except ValueError:
            last_day = calendar.monthrange(date_obj.year, date_obj.month)[1]
            return date_obj.replace(day=last_day)

    current_month_target = safe_replace(today, target_day)
    if today >= current_month_target:
        return current_month_target

    first_day_current_month = today.replace(day=1)
    last_day_prev_month = first_day_current_month - timedelta(days=1)
    return safe_replace(last_day_prev_month, target_day)


def should_run_backup(config):
    if config.get('backup-auto-enabled', 'False') != 'True':
        return False

    last_backup_str = config.get('backup-last-auto-date', '')

    last_backup = datetime(2000, 1, 1)
    if last_backup_str and last_backup_str.strip():
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                last_backup = datetime.strptime(last_backup_str.strip(), fmt)
                break
            except ValueError:
                continue

    now = datetime.now()
    today = now.date()

    try:
        target_time = datetime.strptime(config.get('backup-target-time', '00:00'), "%H:%M").time()
    except ValueError:
        target_time = datetime.min.time()

    freq = config.get('backup-frequency', 'daily')
    target_day = int(config.get('backup-target-day', '0'))

    if freq == 'weekly':
        days_ago = (today.weekday() - target_day) % 7
        target_date = today - timedelta(days=days_ago)
    elif freq == 'monthly':
        target_date = get_last_monthly_target(today, target_day)
    else:
        target_date = today

    target_datetime = datetime.combine(target_date, target_time)

    return now >= target_datetime and last_backup < target_datetime


def daemon_mode():
    os.makedirs(FAUGUS_LAUNCHER_STATE_DIR, exist_ok=True)
    token_path = _daemon_token_path()
    my_token = f"{os.getpid()}-{time.time()}"
    with open(token_path, "w") as f:
        f.write(my_token)

    last_check = 0
    while True:
        try:
            with open(token_path) as f:
                current_token = f.read().strip()
        except OSError:
            current_token = my_token
        if current_token != my_token:
            break

        now = time.monotonic()
        if now - last_check >= 60:
            last_check = now
            config = load_config()
            try:
                if should_run_backup(config):
                    _perform_scheduled_backup(config)
            except Exception:
                send_desktop_notification("Faugus", _("Backup failed."))
                suppress_immediate_auto_backup(config)
        time.sleep(5)


_ = setup_gettext('faugus-launcher')


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--daemon":
        daemon_mode()
