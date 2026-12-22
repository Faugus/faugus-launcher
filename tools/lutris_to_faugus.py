#!/usr/bin/env python3
"""
Convert installed Lutris Wine games into Faugus Launcher entries.

Safety model:
  * Dry-run by default. Nothing is written unless --apply is passed.
  * On --apply, the existing Faugus games.json is backed up first and the
    new file is written atomically (temp file + rename).
  * Existing Faugus entries are never overwritten unless
    --update-existing is passed.
  * Prefixes are reused in place by default. Faugus runs games through
    UMU/Proton, so the first launch may update a reused Lutris prefix.
    Use --prefix-mode copy to copy each prefix into ~/Faugus/<gameid>
    first, or --prefix-mode new to start from a fresh prefix.

Only the Python standard library is required. If PyYAML happens to be
installed it is used; otherwise a small built-in parser handles the
subset of YAML Lutris writes for game configs.

Examples:
  ./lutris_to_faugus.py                 # dry-run, auto-detect paths
  ./lutris_to_faugus.py --apply         # write, reusing Lutris prefixes
  ./lutris_to_faugus.py --apply --prefix-mode copy
  ./lutris_to_faugus.py --only red-dead-redemption-2 --apply
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# Field list and defaults mirror Faugus Launcher's GAME_FIELDS /
# prepare_game_kwargs (faugus/utils.py, checked against main a45fb84,
# 2026-12-22). Unknown keys in games.json are ignored by Faugus, and
# missing keys fall back to these defaults, but writing the full set
# keeps entries identical in shape to ones Faugus creates itself.
GAME_FIELDS = [
    "gameid", "title", "path", "prefix",
    "launch_arguments", "game_arguments",
    "mangohud", "gamemode", "sdl_enabled",
    "runner",
    "addapp_enabled", "addapp", "addapp_bat", "addapp_delay", "addapp_first",
    "cover",
    "lossless_enabled", "lossless_multiplier", "lossless_flow",
    "lossless_performance", "lossless_hdr", "lossless_present",
    "playtime", "hidden", "no_sleep", "category", "icon",
    "steamgriddb_id", "pre_launch", "post_launch",
    "steam_user", "disable_umu", "runtime", "last_played", "discord_rpc",
    "epic_app", "epic_library", "gog_app", "gog_library", "bnet_app",
    "bnet_library", "bnet_license",
    "steam_app", "steam_library",
    "wayland", "wow64", "gpu", "cloud_saves",
]

SUPPORTED_RUNNERS = {"wine", "winesteam"}


def blank_entry() -> dict:
    entry = {name: "" for name in GAME_FIELDS}
    entry.update({
        "playtime": 0,
        "hidden": False,
        "no_sleep": False,
        "category": False,
        "cloud_saves": True,
    })
    return entry


# --------------------------------------------------------------------------
# Minimal YAML subset parser (fallback when PyYAML is unavailable)
# --------------------------------------------------------------------------

def _yaml_scalar(raw: str):
    raw = raw.strip()
    if raw == "" or raw in ("~", "null", "Null", "NULL"):
        return None
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        body = raw[1:-1]
        if raw[0] == "'":
            return body.replace("''", "'")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return body
    low = raw.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if re.fullmatch(r"-?\d+\.\d+", raw):
        return float(raw)
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        return [_yaml_scalar(part) for part in inner.split(",")]
    return raw


def parse_yaml_subset(text: str):
    """Parse the nested-mapping YAML Lutris writes for game configs.

    Handles indentation-based mappings, scalar values, inline lists and
    simple '- item' lists. It is not a general YAML parser; if PyYAML
    is available it is preferred.
    """
    lines = []
    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if raw_line.strip() in ("---", "..."):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        lines.append((indent, raw_line.strip()))

    pos = 0

    def parse_block(indent):
        nonlocal pos
        if pos >= len(lines):
            return None
        if lines[pos][1].startswith("- "):
            items = []
            while pos < len(lines) and lines[pos][0] == indent \
                    and lines[pos][1].startswith("- "):
                items.append(_yaml_scalar(lines[pos][1][2:]))
                pos += 1
            return items
        mapping = {}
        while pos < len(lines) and lines[pos][0] == indent \
                and not lines[pos][1].startswith("- "):
            content = lines[pos][1]
            match = re.match(r"^([^:]+):(?:\s+(.*))?$", content)
            if not match:
                pos += 1
                continue
            key = str(_yaml_scalar(match.group(1)))
            value = match.group(2)
            pos += 1
            if value is None or value.strip() == "":
                if pos < len(lines) and lines[pos][0] > indent:
                    mapping[key] = parse_block(lines[pos][0])
                else:
                    mapping[key] = None
            else:
                mapping[key] = _yaml_scalar(value)
        return mapping

    if not lines:
        return {}
    result = parse_block(lines[0][0])
    return result if isinstance(result, dict) else {}


def load_yaml(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        import yaml  # type: ignore
    except ImportError:
        return parse_yaml_subset(text)
    data = yaml.safe_load(text)
    return data if isinstance(data, dict) else {}


# --------------------------------------------------------------------------
# Path detection
# --------------------------------------------------------------------------

@dataclass
class LutrisInstall:
    config_games_dir: Path
    data_dir: Path
    db_path: Path | None
    kind: str
    # Lutris falls back to putting its config dir inside the data dir
    # (~/.local/share/lutris/games) when ~/.config/lutris does not
    # exist at first run, so game configs can live in either place.
    extra_config_games_dirs: tuple = ()

    @property
    def all_config_games_dirs(self):
        dirs = [self.config_games_dir, *self.extra_config_games_dirs]
        seen, out = set(), []
        for d in dirs:
            if str(d) not in seen:
                seen.add(str(d)); out.append(d)
        return out


@dataclass
class FaugusInstall:
    games_json: Path
    prefixes_dir: Path
    kind: str


def detect_lutris(home: Path) -> LutrisInstall | None:
    candidates = [
        LutrisInstall(
            home / ".config/lutris/games",
            home / ".local/share/lutris",
            home / ".local/share/lutris/pga.db",
            "native",
            (home / ".local/share/lutris/games",),
        ),
        LutrisInstall(
            home / ".var/app/net.lutris.Lutris/config/lutris/games",
            home / ".var/app/net.lutris.Lutris/data/lutris",
            home / ".var/app/net.lutris.Lutris/data/lutris/pga.db",
            "flatpak",
            (home / ".var/app/net.lutris.Lutris/data/lutris/games",),
        ),
    ]
    for cand in candidates:
        if any(d.is_dir() for d in cand.all_config_games_dirs) \
                or (cand.db_path and cand.db_path.is_file()):
            return cand
    return None


def detect_faugus(home: Path) -> FaugusInstall:
    native = FaugusInstall(
        home / ".local/share/faugus-launcher/games.json",
        home / "Faugus",
        "native",
    )
    flatpak = FaugusInstall(
        home / ".var/app/io.github.Faugus.faugus-launcher/data/faugus-launcher/games.json",
        home / "Faugus",
        "flatpak",
    )
    # Prefer whichever already has a games.json; default to native so a
    # first run creates the file where a native install will read it.
    if flatpak.games_json.is_file() and not native.games_json.is_file():
        return flatpak
    return native


# --------------------------------------------------------------------------
# Lutris reading
# --------------------------------------------------------------------------

@dataclass
class LutrisGame:
    name: str
    slug: str
    runner: str
    config: dict
    directory: str = ""
    playtime_hours: float = 0.0
    installed: bool = True
    warnings: list = field(default_factory=list)



def find_game_config(install: LutrisInstall, configpath: str):
    """Locate a game's YAML by its DB configpath, in either config dir."""
    raw = Path(configpath).expanduser()
    candidates = []
    if raw.is_absolute():
        candidates += [raw, raw.with_suffix(".yml")]
    else:
        for config_dir in install.all_config_games_dirs:
            candidates += [config_dir / f"{configpath}.yml",
                           config_dir / f"{configpath}.yaml",
                           config_dir / configpath]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None

def read_lutris_games(install: LutrisInstall) -> list[LutrisGame]:
    games: list[LutrisGame] = []
    seen_configs: set[Path] = set()

    if install.db_path and install.db_path.is_file():
        # Read-only connection: never modify Lutris' database.
        uri = f"file:{install.db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(games)")}
            wanted = [c for c in
                      ("name", "slug", "runner", "directory", "installed",
                       "configpath", "playtime")
                      if c in columns]
            rows = conn.execute(
                f"SELECT {', '.join(wanted)} FROM games").fetchall()
        finally:
            conn.close()
        for row in rows:
            data = dict(row)
            config = {}
            configpath = str(data.get("configpath") or "")
            if configpath:
                yml = find_game_config(install, configpath)
                if yml is not None:
                    seen_configs.add(yml.resolve())
                    config = load_yaml(yml)
            games.append(LutrisGame(
                name=str(data.get("name") or config.get("name") or data.get("slug") or "?"),
                slug=str(data.get("slug") or config.get("game_slug") or ""),
                runner=str(data.get("runner") or config.get("runner") or ""),
                config=config,
                directory=str(data.get("directory") or ""),
                playtime_hours=float(data.get("playtime") or 0),
                installed=bool(data.get("installed", 1)),
            ))

    # Pick up config files the DB does not know about (or when no DB).
    for config_dir in install.all_config_games_dirs:
        if not config_dir.is_dir():
            continue
        for yml in sorted(config_dir.glob("*.yml")):
            if yml.resolve() in seen_configs:
                continue
            seen_configs.add(yml.resolve())
            config = load_yaml(yml)
            if not config:
                continue
            games.append(LutrisGame(
                name=str(config.get("name") or yml.stem),
                slug=str(config.get("game_slug") or config.get("slug") or yml.stem),
                runner=str(config.get("runner") or ""),
                config=config,
            ))
    return games


# --------------------------------------------------------------------------
# Conversion
# --------------------------------------------------------------------------

def format_title(title: str) -> str:
    """Same gameid derivation Faugus uses (faugus/utils.py format_title)."""
    title = title.strip().lower()
    title = re.sub(r"[^\w\s-]", "", title)
    return re.sub(r"\s+", "-", title) or "game"


def unique_gameid(base: str, existing: set) -> str:
    if base not in existing:
        return base
    n = 2
    while f"{base}-{n}" in existing:
        n += 1
    return f"{base}-{n}"


def expand(value: str, home: Path, gamedir: str = "") -> str:
    if not value:
        return ""
    value = value.replace("$GAMEDIR", gamedir)
    value = value.replace("$HOME", str(home))
    if value == "~" or value.startswith("~/"):
        value = str(home) + value[1:]
    return os.path.expandvars(value)


def resolve_path(value: str, home: Path, gamedir: str,
                 bases: list[str]) -> str:
    """Resolve a possibly-relative Lutris path against likely bases."""
    value = expand(str(value or ""), home, gamedir)
    if not value:
        return ""
    if os.path.isabs(value):
        return value
    for base in bases:
        if base:
            candidate = os.path.join(base, value)
            if os.path.exists(candidate):
                return candidate
    # Nothing exists; return the first plausible join so the report
    # shows a concrete path instead of a bare relative fragment.
    for base in bases:
        if base:
            return os.path.join(base, value)
    return value


def truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "on", "1")
    return False


def find_artwork(install: LutrisInstall, home: Path, slug: str):
    cover = ""
    for candidate in (
        install.data_dir / "coverart" / f"{slug}.jpg",
        install.data_dir / "coverart" / f"{slug}.png",
        install.data_dir / "banners" / f"{slug}.jpg",
        install.data_dir / "banners" / f"{slug}.png",
    ):
        if candidate.is_file():
            cover = str(candidate)
            break
    icon = ""
    for candidate in (
        home / ".local/share/icons/hicolor/128x128/apps" / f"lutris_{slug}.png",
        home / ".local/share/icons/hicolor/64x64/apps" / f"lutris_{slug}.png",
        install.data_dir / "icons" / f"{slug}.png",
    ):
        if candidate.is_file():
            icon = str(candidate)
            break
    if not icon:
        # Lutris only writes an icon for some games; the cover art
        # works fine as the Faugus icon instead of a blank tile.
        icon = cover
    return cover, icon


@dataclass
class Conversion:
    entry: dict
    lutris_name: str
    slug: str
    source_prefix: str
    warnings: list = field(default_factory=list)


def convert_game(game: LutrisGame, install: LutrisInstall, home: Path,
                 runner: str, prefix_mode: str,
                 faugus_prefixes_dir: Path) -> Conversion | None:
    cfg = game.config
    if isinstance(cfg.get("script"), dict) and "game" not in cfg:
        cfg = {**cfg, **cfg["script"]}
    game_cfg = cfg.get("game") or {}
    system_cfg = cfg.get("system") or {}
    wine_cfg = cfg.get("wine") or {}
    warnings: list[str] = []

    gamedir = expand(game.directory, home)
    prefix_raw = game_cfg.get("prefix") or wine_cfg.get("prefix") or ""
    prefix = resolve_path(str(prefix_raw), home, gamedir, [gamedir])
    exe_raw = (game_cfg.get("exe") or game_cfg.get("executable")
               or game_cfg.get("main_file") or "")
    exe = resolve_path(str(exe_raw), home, gamedir,
                       [prefix, gamedir])

    if not exe_raw:
        warnings.append("no exe in Lutris config; skipped")
        return Conversion({}, game.name, game.slug, prefix, warnings)
    if not os.path.exists(exe):
        warnings.append(f"exe not found on disk: {exe}")
    if not prefix:
        warnings.append("no prefix in Lutris config; Faugus will need one set manually")
    elif not os.path.isdir(prefix):
        warnings.append(f"prefix not found on disk: {prefix}")

    gameid = format_title(game.name)
    entry = blank_entry()
    entry["gameid"] = gameid
    entry["title"] = game.name
    entry["path"] = exe
    entry["runner"] = runner
    entry["playtime"] = int(game.playtime_hours * 3600)

    if prefix_mode == "reuse":
        entry["prefix"] = prefix
    else:  # copy or new: entry points at the Faugus-side prefix
        entry["prefix"] = str(faugus_prefixes_dir / gameid)
        if prefix_mode == "copy" and prefix and exe.startswith(prefix + os.sep):
            # The game was installed inside the Lutris prefix, so the
            # copy contains its own exe; point Faugus at that one so
            # the entry does not depend on the Lutris prefix surviving.
            entry["path"] = entry["prefix"] + exe[len(prefix):]

    # Game arguments: Lutris game.args -> Faugus game_arguments.
    args = game_cfg.get("args") or ""
    if isinstance(args, list):
        args = " ".join(shlex.quote(str(a)) for a in args)
    entry["game_arguments"] = expand(str(args), home, gamedir)

    # Environment variables become newline-separated KEY=value rows in
    # launch_arguments, which is how Faugus stores them.
    env: dict[str, str] = {}
    for source in (system_cfg.get("env"), wine_cfg.get("env"),
                   game_cfg.get("env")):
        if isinstance(source, dict):
            for key, value in source.items():
                env[str(key)] = expand(str(value), home, gamedir)

    # DLL overrides -> WINEDLLOVERRIDES, merged with any existing value.
    overrides = wine_cfg.get("overrides")
    if isinstance(overrides, dict) and overrides:
        parts = [f"{dll}={mode}" for dll, mode in overrides.items()]
        if "WINEDLLOVERRIDES" in env:
            parts.append(env.pop("WINEDLLOVERRIDES"))
        env["WINEDLLOVERRIDES"] = ";".join(parts)

    # A few Lutris Wine toggles have direct Proton equivalents.
    if "dxvk" in wine_cfg and not truthy(wine_cfg.get("dxvk")):
        env.setdefault("PROTON_USE_WINED3D", "1")
    if "esync" in wine_cfg and not truthy(wine_cfg.get("esync")):
        env.setdefault("PROTON_NO_ESYNC", "1")
    if "fsync" in wine_cfg and not truthy(wine_cfg.get("fsync")):
        env.setdefault("PROTON_NO_FSYNC", "1")

    launch_rows = [f"{key}={shlex.quote(value)}"
                   for key, value in sorted(env.items())]

    # Working directory: Faugus has no such field, but its launch
    # command is an argv chain, so `env -C <dir>` as a launch row
    # sets the cwd for everything after it (mangohud/umu-run/game).
    # Lutris defaults the cwd to the exe directory; mirror that.
    working_dir = game_cfg.get("working_dir") or ""
    resolved_wd = (resolve_path(str(working_dir), home, gamedir,
                                [prefix, gamedir])
                   if working_dir else os.path.dirname(exe))
    if resolved_wd:
        # Emit even if the directory is not currently reachable (e.g.
        # the games drive is unmounted): the path comes from the
        # Lutris config, and env -C only needs it at launch time.
        launch_rows.append(f"env -C {shlex.quote(resolved_wd)}")

    command_prefix = (system_cfg.get("command_prefix")
                      or system_cfg.get("prefix_command") or "")
    if command_prefix:
        launch_rows.append(expand(str(command_prefix), home, gamedir))
        warnings.append(
            "Lutris command prefix carried over as a raw launch row; "
            "check it still makes sense in front of umu-run")
    entry["launch_arguments"] = "\n".join(launch_rows)

    if truthy(system_cfg.get("mangohud")) or truthy(wine_cfg.get("mangohud")):
        entry["mangohud"] = True
    if truthy(system_cfg.get("gamemode")) or truthy(wine_cfg.get("gamemode")):
        entry["gamemode"] = True
    if str(wine_cfg.get("arch") or game_cfg.get("arch") or "") == "win32":
        entry["wow64"] = True
        warnings.append("32-bit (win32) prefix: enabled Faugus wow64 flag")

    cover, icon = find_artwork(install, home, game.slug)
    entry["cover"] = cover
    entry["icon"] = icon

    # Things Faugus has no equivalent for: report, don't silently drop.
    wine_version = wine_cfg.get("version") or wine_cfg.get("runner") or ""
    if wine_version:
        warnings.append(
            f"Lutris Wine runner '{wine_version}' is not carried over; "
            f"Faugus will use runner '{runner}' via UMU/Proton")
    for key in ("pre_launch_command", "post_exit_command",
                "manual_command", "killswitch"):
        if system_cfg.get(key):
            warnings.append(f"system.{key} is not carried over")

    return Conversion(entry, game.name, game.slug, prefix, warnings)


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------

def load_faugus_entries(games_json: Path) -> list[dict]:
    if not games_json.is_file():
        return []
    data = json.loads(games_json.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{games_json} does not contain a JSON list")
    return data


def faugus_running() -> bool:
    try:
        result = subprocess.run(
            ["pgrep", "-a", "-f", "faugus"],
            capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    own = {os.getpid(), os.getppid()}
    for line in result.stdout.splitlines():
        pid_text, _, cmdline = line.partition(" ")
        if not pid_text.isdigit() or int(pid_text) in own:
            continue
        try:
            tokens = shlex.split(cmdline)
        except ValueError:
            tokens = cmdline.split()
        if not tokens:
            continue
        # Match the actual launcher (binary name, or -m faugus.launcher),
        # not unrelated commands that merely mention a faugus path --
        # including this converter's own invocation.
        if os.path.basename(tokens[0]) == "faugus-launcher":
            return True
        if any(tokens[i] == "-m" and tokens[i + 1] == "faugus.launcher"
               for i in range(len(tokens) - 1)):
            return True
    return False


def write_entries(games_json: Path, entries: list[dict]) -> Path | None:
    games_json.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if games_json.is_file():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = games_json.with_name(f"{games_json.name}.bak-{stamp}")
        shutil.copy2(games_json, backup)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(games_json.parent), prefix=".games-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(entries, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp_name, games_json)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return backup


def copy_prefix(source: str, dest: str) -> str:
    """Copy a prefix; returns a status line. Never overwrites."""
    if not source or not os.path.isdir(source):
        return f"prefix copy skipped (source missing): {source}"
    if os.path.exists(dest):
        return f"prefix copy skipped (destination exists): {dest}"
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, dest, symlinks=True)
    return f"prefix copied: {source} -> {dest}"


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert installed Lutris Wine games into "
                    "Faugus Launcher entries (dry-run by default).")
    parser.add_argument("--apply", action="store_true",
                        help="actually write Faugus games.json "
                             "(default is a dry-run report)")
    parser.add_argument("--prefix-mode", choices=("reuse", "copy", "new"),
                        default="reuse",
                        help="reuse Lutris prefixes in place (default), "
                             "copy them into ~/Faugus/<gameid>, or point "
                             "entries at fresh prefixes there")
    parser.add_argument("--runner", default="Default",
                        help="Faugus runner for converted entries "
                             "(default: 'Default', i.e. your Faugus "
                             "default runner; e.g. 'Proton-GE Latest')")
    parser.add_argument("--only", action="append", default=[],
                        metavar="SLUG_OR_NAME",
                        help="only convert this game (repeatable)")
    parser.add_argument("--include-uninstalled", action="store_true",
                        help="also convert Lutris entries not marked installed")
    parser.add_argument("--update-existing", action="store_true",
                        help="replace Faugus entries that already exist "
                             "for the same game instead of skipping them")
    parser.add_argument("--home", default=str(Path.home()),
                        help="home directory to look under (testing)")
    parser.add_argument("--lutris-config-dir",
                        help="override Lutris games config directory")
    parser.add_argument("--lutris-db", help="override Lutris pga.db path")
    parser.add_argument("--faugus-games-json",
                        help="override Faugus games.json path")
    parser.add_argument("--force", action="store_true",
                        help="write even if Faugus appears to be running")
    args = parser.parse_args(argv)

    home = Path(args.home).expanduser()
    lutris = detect_lutris(home)
    if args.lutris_config_dir or args.lutris_db:
        base = lutris or LutrisInstall(
            home / ".config/lutris/games",
            home / ".local/share/lutris",
            home / ".local/share/lutris/pga.db", "custom")
        lutris = LutrisInstall(
            Path(args.lutris_config_dir).expanduser()
            if args.lutris_config_dir else base.config_games_dir,
            base.data_dir,
            Path(args.lutris_db).expanduser() if args.lutris_db else base.db_path,
            "custom")
    if lutris is None:
        print("No Lutris installation found under "
              f"{home} (looked for native and Flatpak layouts).",
              file=sys.stderr)
        return 2

    faugus = detect_faugus(home)
    games_json = (Path(args.faugus_games_json).expanduser()
                  if args.faugus_games_json else faugus.games_json)

    print(f"Lutris ({lutris.kind}): {lutris.config_games_dir}")
    print(f"Faugus ({faugus.kind}): {games_json}")
    print(f"Mode: {'APPLY' if args.apply else 'dry-run'}; "
          f"prefix-mode={args.prefix_mode}; runner={args.runner}")
    print()

    try:
        existing = load_faugus_entries(games_json)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"Cannot read existing Faugus entries: {exc}", file=sys.stderr)
        return 2
    existing_ids = {e.get("gameid") for e in existing if isinstance(e, dict)}
    existing_paths = {(e.get("path"), e.get("prefix"))
                      for e in existing if isinstance(e, dict)}

    only = {value.lower() for value in args.only}
    conversions: list[Conversion] = []
    skipped: list[str] = []

    for game in read_lutris_games(lutris):
        if only and game.slug.lower() not in only \
                and game.name.lower() not in only:
            continue
        if not game.installed and not args.include_uninstalled:
            skipped.append(f"{game.name}: not installed in Lutris")
            continue
        if game.runner and game.runner not in SUPPORTED_RUNNERS:
            skipped.append(
                f"{game.name}: runner '{game.runner}' is not a Wine game; "
                "Faugus only runs Windows games")
            continue
        conv = convert_game(game, lutris, home, args.runner,
                            args.prefix_mode, faugus.prefixes_dir)
        if conv is None or not conv.entry:
            skipped.append(f"{game.name}: "
                           + "; ".join(conv.warnings if conv else ["no config"]))
            continue
        conversions.append(conv)

    to_write: list[Conversion] = []
    for conv in conversions:
        entry = conv.entry
        duplicate = entry["gameid"] in existing_ids or \
            (entry["path"], entry["prefix"]) in existing_paths
        if duplicate and not args.update_existing:
            skipped.append(
                f"{conv.lutris_name}: already in Faugus "
                f"(gameid '{entry['gameid']}'); use --update-existing to replace")
            continue
        if entry["gameid"] in existing_ids and not args.update_existing:
            entry["gameid"] = unique_gameid(entry["gameid"], existing_ids)
        existing_ids.add(entry["gameid"])
        to_write.append(conv)

    for conv in to_write:
        entry = conv.entry
        print(f"+ {entry['title']}  [{entry['gameid']}]")
        print(f"    exe:    {entry['path']}")
        print(f"    prefix: {entry['prefix']}"
              + (f"  (copy of {conv.source_prefix})"
                 if args.prefix_mode == "copy" else ""))
        if entry["game_arguments"]:
            print(f"    args:   {entry['game_arguments']}")
        if entry["launch_arguments"]:
            for row in entry["launch_arguments"].splitlines():
                print(f"    env:    {row}")
        for warning in conv.warnings:
            print(f"    ! {warning}")
    for line in skipped:
        print(f"- skipped: {line}")
    print()
    print(f"{len(to_write)} game(s) to convert, {len(skipped)} skipped, "
          f"{len(existing)} existing Faugus entr"
          f"{'y' if len(existing) == 1 else 'ies'}.")

    if args.prefix_mode == "reuse" and to_write:
        print("Note: reused prefixes will be run through UMU/Proton; "
              "the first launch may update them in place. "
              "Use --prefix-mode copy if you want Lutris left untouched.")

    if not args.apply:
        print("Dry-run only; nothing written. Re-run with --apply to write.")
        return 0
    if not to_write:
        print("Nothing to write.")
        return 0
    if faugus_running() and not args.force:
        print("Faugus Launcher appears to be running; close it first "
              "(or pass --force). Nothing written.", file=sys.stderr)
        return 3

    if args.prefix_mode == "copy":
        for conv in to_write:
            print(copy_prefix(conv.source_prefix, conv.entry["prefix"]))

    merged = list(existing)
    index_by_id = {e.get("gameid"): i for i, e in enumerate(merged)
                   if isinstance(e, dict)}
    for conv in to_write:
        entry = conv.entry
        if entry["gameid"] in index_by_id:
            merged[index_by_id[entry["gameid"]]] = entry
        else:
            merged.append(entry)

    backup = write_entries(games_json, merged)
    if backup:
        print(f"Backup of previous games.json: {backup}")
    print(f"Wrote {len(merged)} entries to {games_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
