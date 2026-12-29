

import json
import platform
import re
import tarfile
import urllib.error
import urllib.parse
import urllib.request
import shutil
import argparse
from pathlib import Path
import requests

from faugus.path_manager import COMPATIBILITY_DIR, CUSTOM_PROTON_REPOS_FILE
from faugus.core import github_api_headers, load_json_file, save_json_file

CONFIGS = {
    "ge": {
        "label": "GE-Proton",
        "dir": "Proton-GE Latest",
        "api": "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest",
        "archive_ext": ".tar.gz",
    },
    "cachyos": {
        "label": "Proton-CachyOS",
        "dir": "Proton-CachyOS Latest",
        "api": "https://api.github.com/repos/CachyOS/proton-cachyos/releases/latest",
        "archive_ext": "x86_64.tar.xz",
    },
    "dw": {
        "label": "DW-Proton",
        "dir": "DW-Proton Latest",
        "api": "https://dawn.wine/api/v1/repos/dawn-winery/dwproton/releases/latest",
        "archive_ext": "x86_64.tar.xz",
    },
    "wineland": {
        "label": "Proton-Wineland",
        "dir": "Proton-Wineland Latest",
        "api": "https://api.github.com/repos/nanomatters/proton-cachyos/releases/latest",
        "archive_ext": "x86_64.tar.xz",
    },
}

CUSTOM_ARCHIVE_EXTS = (".tar.gz", ".tar.xz")
SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
BUILTIN_GITHUB_REPO_RE = re.compile(
    r"^https://api\.github\.com/repos/([^/]+/[^/]+)/releases/latest$"
)


def parse_repo_url(url):
    value = (url or "").strip()
    try:
        parts = urllib.parse.urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError("invalid") from None

    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or parts.query
        or parts.fragment
        or parts.username
        or parts.password
        or port is not None
    ):
        raise ValueError("invalid")

    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in ("github.com", "gitlab.com"):
        raise ValueError("invalid")

    path = parts.path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    segments = path.split("/")
    if not path or not all(SEGMENT_RE.match(segment) for segment in segments):
        raise ValueError("invalid")
    if host == "github.com" and len(segments) != 2:
        raise ValueError("invalid")
    if host == "gitlab.com" and len(segments) < 2:
        raise ValueError("invalid")

    path = "/".join(segments)
    return {
        "host": host,
        "path": path,
        "url": f"https://{host}/{path}",
        "slug": path.replace("/", "-"),
    }


def url_for_repo(info):
    result = dict(info)
    if info["host"] == "github.com":
        result["releases_url"] = f"https://api.github.com/repos/{info['path']}/releases"
    else:
        quoted = urllib.parse.quote(info["path"], safe="")
        result["releases_url"] = f"https://gitlab.com/api/v4/projects/{quoted}/releases"
    return result


def load_custom_repos():
    data = load_json_file(CUSTOM_PROTON_REPOS_FILE, [])
    if not isinstance(data, list):
        return []

    repos = []
    seen = set()
    for value in data:
        if not isinstance(value, str):
            continue
        try:
            info = parse_repo_url(value)
        except ValueError:
            continue
        key = info["url"].casefold()
        if key in seen:
            continue
        seen.add(key)
        repos.append(info)
    return repos


def _builtin_repo_urls():
    urls = set()
    for cfg in CONFIGS.values():
        match = BUILTIN_GITHUB_REPO_RE.match(cfg.get("api", ""))
        if match:
            urls.add(f"https://github.com/{match.group(1)}".casefold())
    return urls


def add_custom_repo(url):
    info = parse_repo_url(url)
    if info["url"].casefold() in _builtin_repo_urls():
        raise ValueError("builtin")

    existing = load_custom_repos()
    if any(repo["url"].casefold() == info["url"].casefold() for repo in existing):
        raise ValueError("duplicate")
    if any(repo["slug"].casefold() == info["slug"].casefold() for repo in existing):
        raise ValueError("conflict")
    if any(f"{info['slug']} Latest".casefold() == cfg["dir"].casefold() for cfg in CONFIGS.values()):
        raise ValueError("conflict")

    save_json_file([repo["url"] for repo in existing] + [info["url"]], CUSTOM_PROTON_REPOS_FILE)
    return info


def remove_custom_repo(url):
    try:
        info = parse_repo_url(url)
    except ValueError:
        return False

    existing = load_custom_repos()
    remaining = [
        repo["url"] for repo in existing
        if repo["url"].casefold() != info["url"].casefold()
    ]
    if len(remaining) == len(existing):
        return False

    save_json_file(remaining, CUSTOM_PROTON_REPOS_FILE)
    return True


def get_proton_configs():
    configs = {}
    used_labels = set()
    for key, cfg in CONFIGS.items():
        entry = dict(cfg)
        entry["custom"] = False
        configs[key] = entry
        used_labels.add(entry["label"].casefold())

    for info in load_custom_repos():
        info = url_for_repo(info)
        label = info["path"].rsplit("/", 1)[-1]
        if label.casefold() in used_labels:
            label = info["path"]
            if label.casefold() in used_labels:
                label = f"{info['path']} ({info['host']})"
        used_labels.add(label.casefold())
        configs[info["url"]] = {
            "label": label,
            "dir": f"{info['slug']} Latest",
            "custom": True,
            "url": info["url"],
            "host": info["host"],
            "path": info["path"],
            "slug": info["slug"],
            "releases_url": info["releases_url"],
            "archive_ext": CUSTOM_ARCHIVE_EXTS,
        }
    return configs


def custom_install_name(cfg, tag):
    safe_tag = re.sub(r"[^A-Za-z0-9._-]+", "-", tag or "").strip("-.")
    if not safe_tag:
        safe_tag = "release"
    return f"{cfg['slug']}-{safe_tag}"


def write_installed_tag(proton_dir, tag):
    proton_dir = Path(proton_dir)
    proton_dir.mkdir(parents=True, exist_ok=True)
    (proton_dir / ".faugus-release-tag").write_text(tag + "\n", encoding="utf-8")


def get_installed_tag(proton_dir):
    try:
        value = (Path(proton_dir) / ".faugus-release-tag").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


FOREIGN_ARCH_TOKENS = {
    "x86_64": ("aarch64", "arm64"),
    "aarch64": ("x86_64", "amd64"),
    "arm64": ("x86_64", "amd64"),
}


def select_asset(assets, archive_exts):
    foreign_tokens = FOREIGN_ARCH_TOKENS.get(platform.machine(), ())

    return next(
        (
            a for a in assets
            if a["name"].endswith(archive_exts)
            and not any(token in a["name"] for token in foreign_tokens)
        ),
        None,
    )


def get_tar_mode(name):
    if name.endswith(('.tar.gz', '.tgz')):
        return 'r|gz'
    if name.endswith(('.tar.xz', '.txz')):
        return 'r|xz'
    if name.endswith(('.tar.bz2', '.tbz2')):
        return 'r|bz2'
    return 'r|'


USER_AGENT = "faugus-launcher"


class ProgressPrinter:
    def __init__(self):
        self.last_percent = -1

    def __call__(self, fraction):
        percent = int(fraction * 100)
        if percent != self.last_percent:
            self.last_percent = percent
            print(f"PROGRESS {fraction:.2f}", flush=True)


class StreamProgress:
    def __init__(self, raw, total_size, progress_callback):
        self.raw = raw
        self.total_size = total_size
        self.progress_callback = progress_callback
        self.bytes_read = 0

    def read(self, size=-1):
        chunk = self.raw.read(size)
        self.bytes_read += len(chunk)
        if self.total_size > 0:
            self.progress_callback(self.bytes_read / self.total_size)
        return chunk

    def close(self):
        self.raw.close()


class ReleaseApiError(Exception):
    def __init__(self, message, rate_limited=False, reset_time=None, service="GitHub"):
        super().__init__(message)
        self.rate_limited = rate_limited
        # Unix time at which an exhausted GitHub rate limit resets, if known.
        self.reset_time = reset_time
        self.service = service


def raise_for_api_status(status, headers, service="GitHub"):
    if status == 200:
        return
    if status == 429 or (status == 403 and headers.get("X-RateLimit-Remaining") == "0"):
        reset = headers.get("X-RateLimit-Reset", "")
        raise ReleaseApiError(
            "API rate limit exceeded",
            rate_limited=True,
            reset_time=int(reset) if reset.isdigit() else None,
            service=service,
        )
    raise ReleaseApiError(f"HTTP {status}")


def get_latest_tag_and_url(api, archive_ext):
    req = urllib.request.Request(api, headers={"User-Agent": USER_AGENT, **github_api_headers(api)})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise_for_api_status(e.code, e.headers)
        raise
    except (OSError, ValueError) as e:
        raise ReleaseApiError(str(e)) from e

    asset = select_asset(data.get("assets", []), archive_ext)
    if not asset:
        raise ReleaseApiError("the latest release has no matching archive")

    return data["tag_name"], asset["browser_download_url"], asset["name"]


def fetch_custom_releases(cfg):
    service = "GitLab" if cfg["host"] == "gitlab.com" else "GitHub"
    url = cfg["releases_url"]
    params = {"per_page": 100}
    releases = []

    while url:
        response = requests.get(url, params=params, headers=github_api_headers(url), timeout=30)
        raise_for_api_status(response.status_code, response.headers, service)
        try:
            data = response.json()
        except ValueError as e:
            raise ReleaseApiError(str(e)) from e

        for release in data:
            tag_name = release.get("tag_name")
            if not tag_name:
                continue
            if cfg["host"] == "gitlab.com":
                links = release.get("assets", {}).get("links", [])
                assets = [
                    {
                        "name": link.get("name") or link.get("url", "").rsplit("/", 1)[-1],
                        "browser_download_url": link.get("direct_asset_url") or link.get("url"),
                    }
                    for link in links
                ]
            else:
                assets = release.get("assets", [])

            if select_asset(assets, cfg["archive_ext"]):
                releases.append({"tag_name": tag_name, "assets": assets})

        url = response.links.get("next", {}).get("url")
        params = None

    return releases


def get_custom_latest_tag_and_url(cfg):
    releases = fetch_custom_releases(cfg)
    if not releases:
        raise ReleaseApiError("no release with a matching archive")

    release = releases[0]
    asset = select_asset(release["assets"], cfg["archive_ext"])
    if not asset:
        raise ReleaseApiError("the latest release has no matching archive")
    return release["tag_name"], asset["browser_download_url"], asset["name"]


def get_installed_version(proton_dir):
    version_file = proton_dir / "version"
    if not version_file.exists():
        return None

    parts = version_file.read_text().strip().split(maxsplit=1)
    if len(parts) != 2:
        return None

    return parts[1]


def normalize_version(v):
    if not v:
        return None

    return (
        v.lstrip("v")
         .replace("GE-Proton", "")
         .replace("cachyos-wineland-", "")
         .replace("wineland-", "")
         .replace("cachyos-", "")
         .replace("dwproton-", "")
         .replace("DW-Proton-", "")
         .rstrip("+")
         .strip("-")
    )


def rewrite_compatibilitytool_vdf(proton_dir, display_name):
    (proton_dir / "compatibilitytool.vdf").write_text(
        f'''"compatibilitytools"
{{
  "compat_tools"
  {{
    "{display_name}"
    {{
      "install_path" "."
      "display_name" "{display_name}"
      "from_oslist"  "windows"
      "to_oslist"    "linux"
    }}
  }}
}}
'''
    )


def install_proton_latest(proton_dir, url, asset_name, label, progress=None):
    tmp = COMPATIBILITY_DIR / "__proton_tmp__"

    try:
        print(f"{'Updating' if proton_dir.exists() else 'Downloading'} {label}...", flush=True)
        tmp.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        response = urllib.request.urlopen(req, timeout=30)
        if progress:
            response = StreamProgress(response, int(response.headers.get("Content-Length", 0)), progress)

        with tarfile.open(fileobj=response, mode=get_tar_mode(asset_name)) as tar:
            tar.extractall(tmp, filter="tar")
    except Exception as e:
        print(f"Error downloading/extracting {label}: {e}", flush=True)
        if tmp.exists():
            shutil.rmtree(tmp)
        raise

    extracted = next(tmp.iterdir())

    if proton_dir.exists():
        shutil.rmtree(proton_dir)

    extracted.rename(proton_dir)
    shutil.rmtree(tmp)


def ensure_latest(kind, progress=None):
    cfg = get_proton_configs()[kind]

    proton_dir = COMPATIBILITY_DIR / cfg["dir"]
    proton_dir.parent.mkdir(parents=True, exist_ok=True)

    try:
        if cfg.get("custom"):
            latest_tag, url, asset_name = get_custom_latest_tag_and_url(cfg)
        else:
            latest_tag, url, asset_name = get_latest_tag_and_url(cfg["api"], cfg["archive_ext"])
    except ReleaseApiError:
        print(f"Could not determine the latest {cfg['label']} release.", flush=True)
        raise

    if cfg.get("custom"):
        installed = get_installed_tag(proton_dir)
        up_to_date = installed == latest_tag
    else:
        installed = get_installed_version(proton_dir)
        up_to_date = bool(installed) and normalize_version(installed) == normalize_version(latest_tag)

    if up_to_date:
        print(f"{cfg['label']} is up to date.", flush=True)
        return

    install_proton_latest(proton_dir, url, asset_name, cfg["label"], progress)
    rewrite_compatibilitytool_vdf(proton_dir, cfg["dir"])
    if cfg.get("custom"):
        write_installed_tag(proton_dir, latest_tag)


def get_latest_downloader_args(runner_name):
    flags = {
        "Proton-GE Latest": "--ge",
        "Proton-CachyOS Latest": "--cachyos",
        "DW-Proton Latest": "--dw",
        "Proton-Wineland Latest": "--wineland",
    }
    if runner_name in flags:
        return [flags[runner_name]]
    for cfg in get_proton_configs().values():
        if cfg.get("custom") and cfg["dir"] == runner_name:
            return ["--custom", cfg["url"]]
    return None


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    for kind in CONFIGS:
        group.add_argument(f"--{kind}", action="store_true")
    group.add_argument("--custom", metavar="URL")
    args = parser.parse_args()

    if args.custom:
        try:
            ensure_latest(parse_repo_url(args.custom)["url"], ProgressPrinter())
        except Exception:
            pass
        return

    for key in vars(args):
        if getattr(args, key):
            try:
                ensure_latest(key, ProgressPrinter())
            except Exception:
                # ensure_latest has already printed the error for the runner's log.
                pass


if __name__ == "__main__":
    main()
