#!/usr/bin/python3

import os
import sys
import platform
import requests
import tarfile
import shutil
import subprocess

from faugus.proton_downloader import ProgressPrinter
from faugus.path_manager import FAUGUS_LAUNCHER_SHARE_DIR, DOWNLOAD_DIR, UMU_RUN, AURELIA, LEGENDARY, GOGDL, FAKE_EPIC_EXE, VOICES_DIR, LAZYPEON, BNET_HELPER
from faugus.core import github_api_headers
from faugus.steam_setup import aurelia_config_dir

UMU_URL_TEMPLATE = "https://github.com/Faugus/umu-launcher/releases/download/{}/umu-run"
UMU_VERSION_API = "https://api.github.com/repos/Faugus/umu-launcher/releases"
UMU_VERSION_FILE = os.path.join(FAUGUS_LAUNCHER_SHARE_DIR, "version.txt")

AURELIA_URL_TEMPLATE = "https://github.com/Drackrath/Aurelia/releases/download/{}/aurelia_linux_{}"
AURELIA_VERSION_API = "https://api.github.com/repos/Drackrath/Aurelia/releases/latest"
AURELIA_VERSION_FILE = os.path.join(FAUGUS_LAUNCHER_SHARE_DIR, "aurelia-version.txt")

LEGENDARY_URL_TEMPLATE = "https://github.com/Heroic-Games-Launcher/legendary/releases/download/{}/legendary_linux_{}"
LEGENDARY_VERSION_API = "https://api.github.com/repos/Heroic-Games-Launcher/legendary/releases/latest"
LEGENDARY_VERSION_FILE = os.path.join(FAUGUS_LAUNCHER_SHARE_DIR, "legendary-version.txt")

GOGDL_URL_TEMPLATE = "https://github.com/Heroic-Games-Launcher/heroic-gogdl/releases/download/{}/gogdl_linux_{}"
GOGDL_VERSION_API = "https://api.github.com/repos/Heroic-Games-Launcher/heroic-gogdl/releases/latest"
GOGDL_VERSION_FILE = os.path.join(FAUGUS_LAUNCHER_SHARE_DIR, "gogdl-version.txt")

BNET_URL_TEMPLATE = "https://github.com/Faugus/lazypeon/releases/download/{}/{}"
BNET_VERSION_API = "https://api.github.com/repos/Faugus/lazypeon/releases/latest"
BNET_VERSION_FILE = os.path.join(FAUGUS_LAUNCHER_SHARE_DIR, "lazypeon-version.txt")
BNET_HELPER_VERSION_FILE = os.path.join(FAUGUS_LAUNCHER_SHARE_DIR, "openbnet-gamelogin-version.txt")

FAKE_EPIC_URL_TEMPLATE = "https://github.com/BananaWorks07/heroic-epic-integration/releases/download/{}/EpicGamesLauncher.exe"
FAKE_EPIC_VERSION_API = "https://api.github.com/repos/BananaWorks07/heroic-epic-integration/releases/latest"
FAKE_EPIC_VERSION_FILE = os.path.join(FAUGUS_LAUNCHER_SHARE_DIR, "epic-integration-version.txt")

BE_URL = "https://github.com/Faugus/components/releases/download/{}/be.tar.gz"
EAC_URL = "https://github.com/Faugus/components/releases/download/{}/eac.tar.gz"
REPO_URL = "https://api.github.com/repos/Faugus/components/releases/latest"
VERSION_FILE = f"{DOWNLOAD_DIR}/version.txt"


def get_latest_tag(api_url):
    try:
        r = requests.get(api_url, headers=github_api_headers(api_url), timeout=5)
        if r.status_code == 200:
            release = r.json()
            if isinstance(release, list):
                release = release[0] if release else {}
            return release.get("tag_name")
    except Exception:
        return None


def read_version(version_file):
    if os.path.exists(version_file):
        with open(version_file) as f:
            return f.read().strip()
    return None


def write_version(version_file, version):
    with open(version_file, "w") as f:
        f.write(version)


def download_file(url, path, timeout):
    response = requests.get(url, stream=True, timeout=timeout)
    if response.status_code != 200:
        return False

    total = int(response.headers.get("Content-Length", 0))
    progress = ProgressPrinter()
    downloaded = 0

    with open(path, "wb") as f:
        for chunk in response.iter_content(chunk_size=65536):
            f.write(chunk)
            downloaded += len(chunk)
            if total:
                progress(downloaded / total)
    return True


def update_binary(name, version, url, path, version_file):
    if version is None:
        return

    if version == read_version(version_file) and os.path.exists(path):
        print(f"{name} is up to date.", flush=True)
        return

    try:
        os.makedirs(FAUGUS_LAUNCHER_SHARE_DIR, exist_ok=True)
        action = "Updating" if os.path.exists(path) else "Downloading"
        print(f"{action} {name}...", version, flush=True)
        temp = path + ".part"
        if not download_file(url, temp, 10):
            return

        os.chmod(temp, 0o755)
        os.replace(temp, path)
        write_version(version_file, version)
    except Exception:
        return


def update_umu():
    version = get_latest_tag(UMU_VERSION_API)
    update_binary("UMU-Launcher", version, UMU_URL_TEMPLATE.format(version), UMU_RUN, UMU_VERSION_FILE)


def update_aurelia():
    version = get_latest_tag(AURELIA_VERSION_API)
    arch = "arm64" if platform.machine() in ("aarch64", "arm64") else "x86_64"
    update_binary("Aurelia", version, AURELIA_URL_TEMPLATE.format(version, arch), AURELIA, AURELIA_VERSION_FILE)
    works = os.path.join(aurelia_config_dir(), "aureliaworks", "sdk64", "steamclient.so")
    if os.path.exists(AURELIA) and not os.path.exists(works):
        print("Downloading Aureliaworks...", flush=True)
        try:
            subprocess.run([AURELIA, "config", "aureliaworks", "on", "--install"], capture_output=True, timeout=300,
                           stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass


def update_legendary():
    version = get_latest_tag(LEGENDARY_VERSION_API)
    arch = "arm64" if platform.machine() in ("aarch64", "arm64") else "x86_64"
    update_binary("Legendary", version, LEGENDARY_URL_TEMPLATE.format(version, arch), LEGENDARY, LEGENDARY_VERSION_FILE)


def update_gogdl():
    version = get_latest_tag(GOGDL_VERSION_API)
    arch = "arm64" if platform.machine() in ("aarch64", "arm64") else "x86_64"
    update_binary("GOGDL", version, GOGDL_URL_TEMPLATE.format(version, arch), GOGDL, GOGDL_VERSION_FILE)


def update_bnet():
    version = get_latest_tag(BNET_VERSION_API)
    update_binary("Battle.net", version, BNET_URL_TEMPLATE.format(version, "lazypeon"), LAZYPEON, BNET_VERSION_FILE)
    update_binary("Battle.net", version, BNET_URL_TEMPLATE.format(version, "openbnet-gamelogin.exe"), BNET_HELPER,
                  BNET_HELPER_VERSION_FILE)


def update_fake_epic():
    version = get_latest_tag(FAKE_EPIC_VERSION_API)
    update_binary("Epic Integration", version, FAKE_EPIC_URL_TEMPLATE.format(version), FAKE_EPIC_EXE, FAKE_EPIC_VERSION_FILE)


def download_and_extract(url, download_dir):
    try:
        file_name = url.split('/')[-1]
        download_path = os.path.join(download_dir, file_name)

        if not download_file(url, download_path, 15):
            return

        with tarfile.open(download_path, "r:gz") as tar:
            tar.extractall(path=download_dir, filter=lambda tarinfo, path: tarinfo)

        os.remove(download_path)
    except Exception:
        return


def check_for_updates():
    latest_version = get_latest_tag(REPO_URL)
    installed_version = read_version(VERSION_FILE)

    if latest_version:
        if latest_version != installed_version:
            be_url = BE_URL.format(latest_version)
            eac_url = EAC_URL.format(latest_version)
            action = "Updating" if installed_version else "Downloading"

            if os.path.exists(DOWNLOAD_DIR):
                shutil.rmtree(DOWNLOAD_DIR)
            os.makedirs(DOWNLOAD_DIR, exist_ok=True)

            print(f"{action} BattlEye...", flush=True)
            download_and_extract(be_url, DOWNLOAD_DIR)
            print(f"{action} Easy Anti-Cheat...", flush=True)
            download_and_extract(eac_url, DOWNLOAD_DIR)

            write_version(VERSION_FILE, latest_version)
        else:
            print("BattlEye and Easy Anti-Cheat are up to date.", flush=True)


VOICES_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/7d1912925c997866f80a3948d2122926c87a6058/en/en_US/libritts_r/medium/{}"
VOICE_FILES = ("en_US-libritts_r-medium.onnx", "en_US-libritts_r-medium.onnx.json")


def download_voices():
    missing = [f for f in VOICE_FILES if not os.path.exists(os.path.join(VOICES_DIR, f))]
    if not missing:
        return

    os.makedirs(VOICES_DIR, exist_ok=True)
    print("Downloading Proton Voice Files...", flush=True)
    for name in missing:
        path = os.path.join(VOICES_DIR, name)
        try:
            if download_file(VOICES_URL.format(name), path + ".part", 15):
                os.replace(path + ".part", path)
        except Exception:
            pass
        if os.path.exists(path + ".part"):
            os.remove(path + ".part")


UPDATERS = {
    "umu": update_umu,
    "anticheat": check_for_updates,
    "voices": download_voices,
    "aurelia": update_aurelia,
    "legendary": update_legendary,
    "gogdl": update_gogdl,
    "lazypeon": update_bnet,
    "epic-integration": update_fake_epic,
}


def main():
    for name in sys.argv[1:]:
        UPDATERS[name]()


if __name__ == "__main__":
    main()
