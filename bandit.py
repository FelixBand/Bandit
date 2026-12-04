#!/usr/bin/env python3
from __future__ import annotations

import base64
import filecmp
import glob
import json
import os
import platform
import plistlib
import random
import re
import hashlib
import io
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import webbrowser
import zlib
from dataclasses import dataclass, field
from datetime import timezone
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime

import requests
from urllib.parse import quote
from PyQt6.QtCore import (
    QDateTime, QEvent, QLocale, QModelIndex, QObject, QPointF, QRect, QRectF, QRunnable,
    QSettings, QSize, QSortFilterProxyModel, Qt, QThread, QThreadPool, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QAction, QBrush, QColor, QFont, QIcon, QKeySequence, QLinearGradient, QPainter,
    QPainterPath, QPalette, QPen, QPixmap, QStandardItem, QStandardItemModel,
)
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
    QProgressBar, QPushButton, QSizePolicy, QSlider, QSplitter, QStackedWidget, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QTreeView,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

# --------------------------------------------------------------------------- #
# 1. Constants & platform paths
# --------------------------------------------------------------------------- #

VERSION = "3.2.0"
BASE_URL = "https://thuis.felixband.nl/bandit"
TELEMETRY_ENDPOINTS = (
    "https://thuis.felixband.nl/api/telemetry",
    "http://thuis.felixband.nl:5001/api/telemetry",
)
GITHUB_LATEST = "https://api.github.com/repos/FelixBand/Bandit/releases/latest"
RELEASES_PAGE = "https://github.com/FelixBand/Bandit/releases/latest"
PROTON_API = "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest"
CROSSOVER_URL = f"{BASE_URL}/Darwin/CrossOver.tar.gz"            # contains CrossOver.app
CROSSOVER_FIX_URL = f"{BASE_URL}/Darwin/CrossOverFix.tar.gz"     # contains fix-crossover/fix.tool
NOTPROTON_API = "https://api.github.com/repos/NotProtonNot/NotProton/releases/latest"
CROSSOVER_APP = "/Applications/CrossOver.app"
NOTPROTON_APP = "/Applications/NotProton.app"
# Run as root (sudo) from inside fix-crossover/. Adjust here if fix.tool wants different arguments.
CROSSOVER_FIX_ARGS: list[str] = []   # fix.tool is written to be double-clicked, so it gets no arguments

# Set BANDIT_DEBUG_OS=Windows (etc.) to test another platform's catalog.
OS = os.environ.get("BANDIT_DEBUG_OS") or platform.system()  # Windows / Linux / Darwin
HOME = os.path.expanduser("~")

if OS == "Windows":
    USER_DATA = os.path.join(os.getenv("APPDATA", HOME), "BanditGameLauncher")
    PROGRAM_DATA = os.path.join(os.getenv("PROGRAMDATA", HOME), "BanditGameLauncher")
elif OS == "Darwin":
    USER_DATA = os.path.join(HOME, "Library", "Application Support", "BanditGameLauncher")
    PROGRAM_DATA = "/Library/Application Support/BanditGameLauncher"
else:
    USER_DATA = os.path.join(HOME, ".config", "BanditGameLauncher")
    PROGRAM_DATA = "/etc/BanditGameLauncher"

GAMES_FOLDER = "/Applications" if OS == "Darwin" else os.path.join(PROGRAM_DATA, "Games")
WIN_GAMES_FOLDER = GAMES_FOLDER if OS == "Darwin" else os.path.join(PROGRAM_DATA, "Games")
WINDOWS_SUBDIR = os.path.join(PROGRAM_DATA, "Windows")  # Linux + macOS: Windows-build manifests
PFX_ROOT = os.path.join(HOME, ".banditpfx")  # Windows compatibility prefix: Proton (Linux) / CrossOver (macOS)
WINE_PREFIX = os.path.join(PFX_ROOT, "pfx")
HAS_WINDOWS_LAYER = OS in ("Linux", "Darwin")  # can run Windows builds (Proton / CrossOver)
NATIVE_NAME = {"Linux": "Linux", "Darwin": "macOS"}.get(OS, OS)
COMPAT_LAYER = "CrossOver" if OS == "Darwin" else "Proton"
WINE_DLL_OVERRIDES = "dinput8,winhttp,winmm=n,b"

SETTINGS_PATH = os.path.join(USER_DATA, "settings.json")
PREREQS_PATH = os.path.join(USER_DATA, "installed_prereqs.json")
INSTALLED_PATH = os.path.join(PROGRAM_DATA, "installed_games.json")

MP_LABELS = {
    "0": ("Offline", "Singleplayer or local multiplayer only."),
    "1": ("LAN", "LAN multiplayer supported."),
    "2": ("Online · Unofficial", "Unofficial online multiplayer."),
    "3": ("Online · Anyone", "Online multiplayer with anyone supported."),
}


def resource_path(relative: str) -> str:
    """Resolve a bundled resource (works in dev and under PyInstaller)."""
    base = getattr(sys, "_MEIPASS", os.path.abspath("."))
    return os.path.join(base, relative)


def ensure_program_data() -> str | None:
    """Create the system-wide data folders. Returns an error message on failure."""
    try:
        os.makedirs(USER_DATA, exist_ok=True)
    except OSError as e:
        return f"Could not create {USER_DATA}: {e}"

    if os.path.isdir(os.path.join(PROGRAM_DATA, "Games")) or (
        OS == "Darwin" and os.path.isdir(PROGRAM_DATA)
    ):
        pass  # already set up
    elif OS == "Windows":
        try:
            os.makedirs(os.path.join(PROGRAM_DATA, "Games"), exist_ok=True)
        except OSError as e:
            return f"Failed to create {PROGRAM_DATA}: {e}\nTry running Bandit as administrator once."
    elif OS == "Linux":
        dirs = [PROGRAM_DATA, os.path.join(PROGRAM_DATA, "Games"), WINDOWS_SUBDIR]
        script = " && ".join(f"mkdir -p {shlex.quote(d)} && chmod 777 {shlex.quote(d)}" for d in dirs)
        # One graphical password prompt for everything.
        subprocess.run(["pkexec", "sh", "-c", script], check=False)
        if not os.path.isdir(PROGRAM_DATA):
            return f"Failed to create {PROGRAM_DATA}.\nPlease run Bandit as root or with sudo once."
    elif OS == "Darwin":
        q = PROGRAM_DATA.replace('"', '\\"')
        subprocess.run(
            ["osascript", "-e",
             f'do shell script "mkdir -p \\"{q}\\" && chmod -R 777 \\"{q}\\"" with administrator privileges'],
            check=False,
        )
        if not os.path.isdir(PROGRAM_DATA):
            return f"Failed to create {PROGRAM_DATA}."

    if OS == "Linux":
        os.makedirs(WINDOWS_SUBDIR, exist_ok=True)
        _setup_linux_prefix()
    elif OS == "Darwin":
        if not os.access(PROGRAM_DATA, os.W_OK):
            q = PROGRAM_DATA.replace('"', '\\"')
            subprocess.run(
                ["osascript", "-e", f'do shell script "chmod -R 777 \\"{q}\\"" with administrator privileges'],
                check=False, timeout=30,
            )
        for d in (WINDOWS_SUBDIR, WIN_GAMES_FOLDER):  # Windows builds + their manifests (CrossOver)
            try:
                os.makedirs(d, exist_ok=True)
            except OSError:
                pass
    return None


def _setup_linux_prefix() -> None:
    """Create the Proton prefix skeleton and link the usual user folders into it."""
    if os.path.exists(PFX_ROOT):
        return
    pfxhome = os.path.join(PFX_ROOT, "pfx", "drive_c", "users", "steamuser")
    appdata = os.path.join(pfxhome, "AppData")
    os.makedirs(appdata, exist_ok=True)
    links = [(appdata, os.path.join(HOME, "AppData"))]
    for name in ("Downloads", "Documents", "Desktop", "Music", "Pictures", "Videos"):
        links.append((os.path.join(HOME, name), os.path.join(pfxhome, name)))
    for target, link in links:
        try:
            if not os.path.lexists(link):
                os.symlink(target, link)
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# 2. Data layer
# --------------------------------------------------------------------------- #

def read_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4)
    os.replace(tmp, path)


def default_account_name() -> str:
    return os.getenv("USER", os.getenv("USERNAME", "unknown"))


class Settings:
    DEFAULTS = {
        "Ask where to install games to": False,
        "Enable Telemetry": True,
        "Check for updates on startup": True,
        "Check for game updates": True,
        "UI scale": 125,
        "CrossOver path": "",
        "Connect to Steam": True,
        "Option is Alt": True,
        "CrossOver stamp": "",
        "Account name": "",
        "_first_launch": True,
    }

    def __init__(self) -> None:
        self.data = dict(self.DEFAULTS)
        self.data.update(read_json(SETTINGS_PATH, {}))
        if not os.path.exists(SETTINGS_PATH):
            self.save()

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value) -> None:
        self.data[key] = value
        self.save()

    def save(self) -> None:
        write_json(SETTINGS_PATH, self.data)

    @property
    def account_name(self) -> str:
        return (self.data.get("Account name") or "").strip() or default_account_name()


def prefix_roaming_dirs() -> list[str]:
    """AppData\\Roaming folders of the Windows users inside the compatibility prefix."""
    users = os.path.join(WINE_PREFIX, "drive_c", "users")
    names = ["steamuser"] if OS == "Linux" else []  # Proton always uses steamuser
    try:
        names += [n for n in sorted(os.listdir(users)) if n.lower() != "public" and n not in names]
    except OSError:
        pass
    return [os.path.join(users, n, "AppData", "Roaming") for n in names]


def write_account_name_files(name: str) -> None:
    """Games read the player's name from these files."""
    if not name:
        return
    if OS == "Windows":
        appdata = os.getenv("APPDATA")
        if not appdata:
            return
        folders = [os.path.join(appdata, g, "settings") for g in ("Goldberg SteamEmu Saves", "Goldberg SocialClub Emu Saves")]
    else:
        folders = [os.path.join(HOME, ".local", "share", g, "settings") for g in ("Goldberg SteamEmu Saves", "Goldberg SocialClub Emu Saves")]
        if HAS_WINDOWS_LAYER:  # same folders inside the prefix, for Windows builds
            folders += [os.path.join(r, g, "settings") for r in prefix_roaming_dirs() for g in ("Goldberg SteamEmu Saves", "Goldberg SocialClub Emu Saves")]
    for folder in folders:
        try:
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "account_name.txt"), "w", encoding="utf-8") as f:
                f.write(name)
        except OSError as e:
            print(f"[WARNING] Could not write account_name.txt to {folder}: {e}")


@dataclass
class Game:
    id: str
    name: str
    size: int | None
    mp: str = "0"
    sources: set = field(default_factory=set)  # which platform builds exist: "Linux"/"Windows"/...
    steam_appid: str | None = None             # optional 5th list.txt field: Steam appid (for artwork)


def _section_dir(section: str) -> str:
    return WINDOWS_SUBDIR if (section == "Windows" and HAS_WINDOWS_LAYER) else PROGRAM_DATA


def load_catalog() -> dict[str, Game]:
    games: dict[str, Game] = {}

    def read(path: str, source: str) -> None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            return
        for line in lines:
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 2 or not parts[0] or not parts[1]:
                continue
            name, gid = parts[0], parts[1]
            size = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
            mp = parts[3] if len(parts) > 3 and parts[3] in MP_LABELS else "0"
            steam = parts[4] if len(parts) > 4 and parts[4].isdigit() else None
            if gid in games:
                games[gid].sources.add(source)
                if steam and not games[gid].steam_appid:
                    games[gid].steam_appid = steam
            else:
                games[gid] = Game(gid, name, size, mp, {source}, steam)

    read(os.path.join(PROGRAM_DATA, "list.txt"), OS)
    if HAS_WINDOWS_LAYER:
        read(os.path.join(WINDOWS_SUBDIR, "list.txt"), "Windows")
    return games


class Manifest:
    """Per-platform executable / prerequisite / icon tables."""

    def __init__(self, section: str) -> None:
        folder = _section_dir(section)
        self.executables: dict = read_json(os.path.join(folder, "executable_paths.json"), {})
        self.prereqs: dict = read_json(os.path.join(folder, "prereq_paths.json"), {})
        self.icons: dict = read_json(os.path.join(folder, "icon_paths.json"), {})

    def first_folder(self, game_id: str) -> str | None:
        exe = self.executables.get(game_id)
        return exe.split("/")[0] if exe else None


class InstalledStore:
    """installed_games.json: {"Windows": {id: install_dir}, "Linux": {...}, "Darwin": {...}}"""

    def __init__(self) -> None:
        if not os.path.exists(INSTALLED_PATH):
            self._migrate_legacy()
        if not os.path.exists(INSTALLED_PATH):
            self._write({"Windows": {}, "Linux": {}, "Darwin": {}})

    @staticmethod
    def _migrate_legacy() -> None:
        legacy = [
            os.path.join(USER_DATA, "saved_paths.json"),
            os.path.join(HOME, ".config", "banditgamelauncher", "saved_paths.json"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "saved_paths.json"),
        ]
        for old in legacy:
            if os.path.exists(old):
                try:
                    write_json(INSTALLED_PATH, read_json(old, {}))
                    return
                except OSError:
                    pass

    @staticmethod
    def _read() -> dict:
        return read_json(INSTALLED_PATH, {})

    @staticmethod
    def _write(data: dict) -> None:
        write_json(INSTALLED_PATH, data)

    @staticmethod
    def _sections() -> list[str]:
        return [OS] + (["Windows"] if HAS_WINDOWS_LAYER else [])

    def installed_ids(self) -> set[str]:
        data = self._read()
        ids: set[str] = set()
        for s in self._sections():
            ids.update(data.get(s, {}).keys())
        return ids

    def find(self, game_id: str) -> tuple[str | None, str | None]:
        data = self._read()
        for s in self._sections():
            path = data.get(s, {}).get(game_id)
            if path:
                return s, path
        return None, None

    def add(self, section: str, game_id: str, path: str) -> None:
        data = self._read()
        data.setdefault(section, {})[game_id] = path
        self._write(data)

    def remove(self, section: str, game_id: str) -> None:
        data = self._read()
        data.get(section, {}).pop(game_id, None)
        self._write(data)


OSASCRIPT = "/usr/bin/osascript"


def resolve_prereqs(raw, os_name: str) -> list:
    """The prerequisite steps for this OS. A plain list is the Windows list (used everywhere, as before).
    A dict holds per-platform lists: "Windows", and optionally "Darwin" / "Linux" (or a shared "Compat"),
    which REPLACE the Windows list on those platforms."""
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, dict):
        return []
    keys = [os_name, "Compat", "Windows"] if os_name in ("Darwin", "Linux") else ["Windows"]
    for key in keys:
        if key in raw:
            return raw[key] or []
    return []


def req_rel(path: str) -> str:
    """Manifest paths may start with '/'; make them relative so os.path.join keeps the game folder."""
    return (path or "").lstrip("/\\")


class PrereqStore:
    def __init__(self) -> None:
        self.data: dict = read_json(PREREQS_PATH, {})

    def done(self, game_id: str) -> bool:
        return bool(self.data.get(game_id))

    def mark(self, game_id: str) -> None:
        self.data[game_id] = True
        write_json(PREREQS_PATH, self.data)

    def clear(self, game_id: str) -> None:
        keys = [k for k in self.data if k == game_id or k.startswith(game_id + "@")]
        for k in keys:
            del self.data[k]
        if keys:
            write_json(PREREQS_PATH, self.data)


def prereq_key(game_id: str, create: bool = False) -> str:
    """Where a game's prerequisites are recorded. On macOS/Linux they live in the Wine prefix, so the record
    is tied to that prefix: delete ~/.banditpfx and they're installed again. Ends in '@none' while there's
    no prefix to tie it to yet."""
    if OS == "Windows":
        return game_id
    marker = os.path.join(WINE_PREFIX, ".bandit_prefix_id")
    try:
        with open(marker, encoding="utf-8") as f:
            pid = f.read().strip()
    except OSError:
        pid = ""
    if not pid and create and os.path.isdir(WINE_PREFIX):
        pid = os.urandom(6).hex()
        with open(marker, "w", encoding="utf-8") as f:
            f.write(pid + "\n")
    return f"{game_id}@{pid or 'none'}"


META_PATH = os.path.join(USER_DATA, "library.json")


class UserMeta:
    """Per-user extras: favorites, playtime, last played, and per-game launch settings."""

    def __init__(self) -> None:
        d = read_json(META_PATH, {})
        self.favorites: set[str] = set(d.get("favorites", []))
        self.playtime: dict[str, int] = {k: int(v) for k, v in d.get("playtime", {}).items()}
        self.last_played: dict[str, int] = {k: int(v) for k, v in d.get("last_played", {}).items()}
        self.launch_args: dict[str, str] = dict(d.get("launch_args", {}))
        self.graphics_backend: dict[str, str] = dict(d.get("graphics_backend", {}))
        self.winemsync: dict[str, bool] = dict(d.get("winemsync", {}))
        self.mtl_hud_enabled: dict[str, bool] = dict(d.get("mtl_hud_enabled", {}))
        self.proton_use_wined3d: dict[str, bool] = dict(d.get("proton_use_wined3d", {}))
        self.steam_handoff: dict[str, bool] = dict(d.get("steam_handoff", {}))

    def save(self) -> None:
        try:
            write_json(META_PATH, {
                "favorites": sorted(self.favorites),
                "playtime": self.playtime,
                "last_played": self.last_played,
                "launch_args": self.launch_args,
                "graphics_backend": self.graphics_backend,
                "winemsync": self.winemsync,
                "mtl_hud_enabled": self.mtl_hud_enabled,
                "proton_use_wined3d": self.proton_use_wined3d,
                "steam_handoff": self.steam_handoff,
            })
        except OSError as e:
            print(f"[WARNING] Could not save {META_PATH}: {e}")


def dir_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def sync_library() -> None:
    """Fetch the latest catalog + manifests. Raises on failure (caller keeps the cached copy)."""
    jobs = [(OS, PROGRAM_DATA)]
    if HAS_WINDOWS_LAYER:
        jobs.append(("Windows", WINDOWS_SUBDIR))
    for remote_os, folder in jobs:
        os.makedirs(folder, exist_ok=True)
        for name in ("list.txt", "executable_paths.json", "prereq_paths.json", "icon_paths.json"):
            r = requests.get(f"{BASE_URL}/{remote_os}/{name}", timeout=15)
            r.raise_for_status()
            dest = os.path.join(folder, name)
            tmp = dest + ".tmp"
            with open(tmp, "wb") as f:
                f.write(r.content)
            os.replace(tmp, dest)


# --------------------------------------------------------------------------- #
# 3. Background workers
# --------------------------------------------------------------------------- #

class _Cancelled(Exception):
    pass


def format_size(n: int | None) -> str:
    if n is None:
        return "Unknown size"
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.2f} GB"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f} MB"
    if n >= 1_000:
        return f"{n / 1_000:.2f} KB"
    return f"{n} bytes"


def format_speed(bps: float) -> str:
    kb = bps / 1024
    return f"{kb / 1024:.2f} MB/s" if kb >= 1024 else f"{kb:.1f} KB/s"


def format_eta(sec: float) -> str:
    if sec >= 3600:
        return f"{int(sec // 3600)} h {int(sec % 3600 // 60)} min remaining"
    if sec >= 60:
        return f"{int(sec // 60)} min remaining"
    return "Less than a minute remaining"


class _ProgressStream:
    """File-like wrapper that reports bytes read and honours cancellation."""

    def __init__(self, raw, on_bytes, cancel_event: threading.Event) -> None:
        self.raw, self.on_bytes, self.cancel = raw, on_bytes, cancel_event

    def read(self, size=-1):
        if self.cancel.is_set():
            raise _Cancelled()
        data = self.raw.read(size)
        if self.cancel.is_set():
            raise _Cancelled()
        if data:
            self.on_bytes(len(data))
        return data

    def readable(self) -> bool:
        return True


def _extract_member(tar: tarfile.TarFile, member: tarfile.TarInfo, dest: str) -> None:
    real_dest = os.path.realpath(dest)
    target = os.path.realpath(os.path.join(dest, member.name))
    if target != real_dest and not target.startswith(real_dest + os.sep):
        raise RuntimeError(f"Unsafe path in archive: {member.name}")
    if hasattr(tarfile, "tar_filter"):
        tar.extract(member, dest, filter="tar")
    else:
        tar.extract(member, dest)


class _Paused(Exception):
    pass


class _ResumeError(Exception):
    """A half-written file the saved progress points at is gone; the download restarts from the beginning."""


DOWNLOADS_DIR = os.path.join(USER_DATA, "downloads")


def download_state_path(game_id: str) -> str:
    return os.path.join(DOWNLOADS_DIR, re.sub(r"[^A-Za-z0-9._-]", "_", game_id) + ".json")


def load_paused_downloads() -> dict[str, dict]:
    """Chunked downloads that were paused (or interrupted) and can be resumed."""
    out: dict[str, dict] = {}
    try:
        names = os.listdir(DOWNLOADS_DIR)
    except OSError:
        return out
    for name in names:
        if name.endswith(".json"):
            st = read_json(os.path.join(DOWNLOADS_DIR, name), None)
            if isinstance(st, dict) and st.get("game_id") and st.get("dest") and st.get("source"):
                out[st["game_id"]] = st
    return out


def fetch_manifest(base: str):
    """(manifest, sha256-of-its-text) when the server offers this game as resumable chunks, else None."""
    for attempt in range(3):
        try:
            r = requests.get(base + "/manifest.json", timeout=(10, 30))
        except requests.RequestException:
            time.sleep(1 + attempt)
            continue
        if r.status_code != 200:
            return None  # no chunk folder: use the single .tar.gz
        try:
            man = r.json()
        except ValueError:
            return None
        items = man.get("items") if isinstance(man, dict) else None
        if man.get("format") != 1 or not isinstance(items, list) or not items:
            return None
        for it in items:
            if not (isinstance(it, dict) and isinstance(it.get("name"), str) and os.path.basename(it["name"]) == it["name"]
                    and isinstance(it.get("size"), int) and isinstance(it.get("sha256"), str)
                    and isinstance(it.get("start"), dict)):
                return None
        return man, hashlib.sha256(r.content).hexdigest(), parse_http_date(r.headers.get("Last-Modified"))
    return None  # server unreachable: the normal download will report that


class TarPusher:
    """Unpacks a tar stream that is pushed in pieces, so a download can stop after any chunk and later carry on
    in the middle of a file. (tarfile pulls its input, which can't be resumed.)"""

    def __init__(self, dest: str, wanted: set[str] | None = None) -> None:
        os.makedirs(dest, exist_ok=True)
        self.dest = os.path.realpath(dest)
        self.wanted = wanted           # None: unpack everything; else only these entries (an update)
        self.state = "header"          # header | ext | data | pad | end
        self.blk = bytearray()         # the 512-byte header block being collected
        self.hdr = bytearray()         # header blocks of the current entry (pax/long-name records + the real one)
        self.ext_left = 0
        self.fh = None
        self.path = None
        self.mode = 0o644
        self.mtime = None
        self.left = 0
        self.pad = 0

    def _safe(self, name: str) -> str:
        """Where an entry goes. Only the parent folder is resolved: the last component may itself be a link
        left by an earlier attempt, and that link (not what it points to) is what gets replaced."""
        joined = os.path.normpath(os.path.join(self.dest, name))
        if joined == self.dest:
            return joined
        parent = os.path.realpath(os.path.dirname(joined))
        if parent != self.dest and not parent.startswith(self.dest + os.sep):
            raise RuntimeError(f"Unsafe path in archive: {name}")
        return os.path.join(parent, os.path.basename(joined))

    def resume_inside(self, st: dict) -> None:
        """Continue a file whose data was cut by a part boundary."""
        path, done = self._safe(st["path"]), int(st["done"])
        if not os.path.isfile(path) or os.path.getsize(path) < done:
            raise _ResumeError(path)
        self.fh = open(path, "r+b")
        self.fh.truncate(done)          # whatever was written past the boundary is not trusted
        self.fh.seek(done)
        self.path, self.mode, self.mtime = path, int(st.get("mode", 0o644)), st.get("mtime")
        self.left, self.pad, self.state = int(st["left"]), int(st.get("pad", 0)), "data"

    def skip_inside(self, left: int, pad: int) -> None:
        """Start in the middle of a file we don't want: just step over its remaining bytes."""
        self.fh, self.left, self.pad, self.state = None, left, pad, "data"

    def seek_to(self, start: dict) -> None:
        """Jump to the start of a part that doesn't follow the previous one (parts in between were not needed)."""
        if self.fh is not None:
            self.fh.close()
            self.fh = None
        self.blk, self.hdr = bytearray(), bytearray()
        if start.get("at") == "data":
            self.skip_inside(int(start["left"]), int(start.get("pad", 0)))
        else:
            self.state = "header"

    def feed(self, data: bytes) -> None:
        mv, i, n = memoryview(data), 0, len(data)
        while i < n:
            if self.state == "data":
                take = min(self.left, n - i)
                if self.fh is not None:
                    self.fh.write(mv[i:i + take])
                i += take
                self.left -= take
                if self.left == 0:
                    self._finish_file()
                    self.state = "pad" if self.pad else "header"
            elif self.state == "pad":
                take = min(self.pad, n - i)
                i += take
                self.pad -= take
                if self.pad == 0:
                    self.state = "header"
            elif self.state == "ext":
                take = min(self.ext_left, n - i)
                self.hdr += mv[i:i + take]
                i += take
                self.ext_left -= take
                if self.ext_left == 0:
                    self.state = "header"
            elif self.state == "end":
                return
            else:  # header
                take = min(512 - len(self.blk), n - i)
                self.blk += mv[i:i + take]
                i += take
                if len(self.blk) == 512:
                    block, self.blk = bytes(self.blk), bytearray()
                    self._header_block(block)

    def _header_block(self, block: bytes) -> None:
        if block == b"\0" * 512:
            self.state = "end"
            return
        self.hdr += block
        if block[156:157] in (b"x", b"g", b"L", b"K"):    # pax / GNU long-name record: its data follows
            size = tarfile.nti(block[124:136])
            self.ext_left = (size + 511) // 512 * 512
            self.state = "ext" if self.ext_left else "header"
            return
        raw, self.hdr = bytes(self.hdr), bytearray()
        with tarfile.open(fileobj=io.BytesIO(raw + b"\0" * 1024), mode="r:") as tf:
            ti = tf.next()
        if ti is None:
            raise RuntimeError("Unreadable entry in the download")
        self._begin(ti)

    def _begin(self, ti: tarfile.TarInfo) -> None:
        target = self._safe(ti.name)
        self.path, self.mode, self.mtime = target, ti.mode, ti.mtime
        self.fh = None
        if self.wanted is not None and not ti.isdir() and ti.name not in self.wanted:
            if ti.size:
                self.left, self.pad, self.state = ti.size, -ti.size % 512, "data"
            else:
                self.state = "header"
            return
        if ti.isdir():
            os.makedirs(target, exist_ok=True)
        elif ti.issym():
            os.makedirs(os.path.dirname(target), exist_ok=True)
            try:
                if os.path.lexists(target):
                    os.remove(target)
                os.symlink(ti.linkname, target)
            except OSError as e:
                print(f"[WARNING] Couldn't create link {ti.name}: {e}")
        elif ti.isreg():
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if os.path.islink(target):      # never write through a link
                os.remove(target)
            self.fh = open(target, "wb")
            self.left, self.pad = ti.size, -ti.size % 512
            if ti.size == 0:
                self._finish_file()
                return
            self.state = "data"
            return
        elif ti.size:                     # unsupported type that carries data: skip over it
            self.left, self.pad, self.state = ti.size, -ti.size % 512, "data"
            return
        self.state = "header"

    def _finish_file(self) -> None:
        if self.fh is not None:
            self.fh.close()
            self.fh = None
            try:
                os.chmod(self.path, ((self.mode & 0o777) & ~0o022) | 0o600)
                if self.mtime:
                    os.utime(self.path, (self.mtime, self.mtime))
            except OSError:
                pass

    def finish(self) -> None:
        if self.state != "end":
            raise RuntimeError("The download ended before the game was complete.")



class DownloadWorker(QThread):
    """Streams a .tar.gz and extracts it on the fly.

    If `fixed_folder` is set, the archive is unpacked to a temp dir and its content is
    moved into `<dest>/<fixed_folder>` (used for Proton-GE).
    """

    progress = pyqtSignal(float, str)   # fraction 0..1, status text
    result = pyqtSignal(bool, str)      # ok, "" | "cancelled" | "paused" | error message
    mode_known = pyqtSignal(bool)       # True once the server turned out to offer resumable chunks

    def __init__(self, url, dest: str, label: str, fixed_folder: str | None = None, parent=None,
                 mode: str = "tar", chunk_base: str | None = None, resume: dict | None = None,
                 chunk_meta: dict | None = None, update_from: dict | None = None):
        """mode: "tar" (Python extraction), "systar" (piped into the system tar, which keeps app-bundle
        symlinks/permissions intact) or "zip" (a .zip unpacked with ditto, as macOS apps are shipped)."""
        super().__init__(parent)
        self.url, self.dest, self.label, self.fixed_folder = url, dest, label, fixed_folder
        self.mode = mode
        self._cancel = threading.Event()
        self._downloaded = 0
        self._total = 0
        self._t0 = 0.0
        self._last_emit = 0.0
        self._last_pct = -1
        self._base = 0                       # bytes already there before this session (resumed downloads)
        self._pause = threading.Event()
        self.chunk_base, self.resume, self.chunk_meta = chunk_base, resume, chunk_meta
        self.chunked = False
        self.state: dict | None = None       # saved progress of a chunked download (None: not resumable)
        self.update_from = update_from       # {path: sha256} of the installed copy: download only the difference
        self.stamp: int | None = None        # date of the server version that was downloaded
        self.manifest_sha: str | None = None
        self.new_files: dict | None = None   # {path: sha256} of what is now installed (chunked games)

    def cancel(self) -> None:
        self._cancel.set()

    def pause(self) -> None:
        self._pause.set()

    def _check(self) -> None:
        if self._cancel.is_set():
            raise _Cancelled()
        if self._pause.is_set():
            raise _Paused()

    def _on_bytes(self, n: int) -> None:
        self._set_downloaded(self._downloaded + n)

    def _set_downloaded(self, value: int) -> None:
        self._downloaded = value
        now = time.time()
        if not self._total:
            if now - self._last_emit >= 0.25:
                self._last_emit = now
                self.progress.emit(0.0, f"Downloading {self.label}: {format_size(self._downloaded)}")
            return
        frac = self._downloaded / self._total
        pct = int(frac * 100)
        if pct != self._last_pct or now - self._last_emit >= 0.25:
            self._last_pct, self._last_emit = pct, now
            speed = (self._downloaded - self._base) / max(now - self._t0, 0.001)
            eta = (self._total - self._downloaded) / speed if speed > 0 else 0
            self.progress.emit(
                min(frac, 1.0),
                f"Downloading {self.label}: {frac * 100:.1f}%\n{format_speed(speed)} • {format_eta(eta)}",
            )

    def run(self) -> None:
        try:
            url = self.url() if callable(self.url) else self.url
            if self.chunk_base:
                found = fetch_manifest(self.chunk_base)
                if found:
                    self.chunked = True
                    self.mode_known.emit(True)
                    man, sha, modified = found
                    created = man.get("created")
                    self.stamp = created if isinstance(created, int) and created > 0 else modified
                    self.manifest_sha = sha
                    self._run_chunked(man, sha)
                    self.result.emit(True, "")
                    return
            self._t0 = time.time()
            with requests.get(url, stream=True, timeout=(15, 120)) as r:
                r.raise_for_status()
                self._total = int(r.headers.get("Content-Length") or 0)
                self.stamp = parse_http_date(r.headers.get("Last-Modified"))
                stream = _ProgressStream(r.raw, self._on_bytes, self._cancel)
                if self.mode == "systar":
                    self._extract_system_tar(stream)
                elif self.mode == "zip":
                    self._extract_zip(stream)
                else:
                    with tarfile.open(fileobj=stream, mode="r|gz") as tar:
                        if self.fixed_folder:
                            self._extract_fixed(tar)
                        else:
                            self._extract(tar, self.dest)
            self.result.emit(True, "")
        except _Cancelled:
            self.result.emit(False, "cancelled")
        except _Paused:
            self.result.emit(False, "paused")
        except Exception as e:  # noqa: BLE001
            self.result.emit(False, str(e))

    # ---- resumable chunks: <base>/manifest.json + <base>/<id>.00000.gz ... ---------------------- #

    def _save_state(self, sha: str, next_part: int, done: int, total: int, delta: dict | None = None) -> None:
        meta = self.chunk_meta or {}
        self.state = dict(meta, manifest=sha, next_part=next_part, done=done, total=total)
        if delta is not None:
            self.state["delta"] = delta
        try:
            os.makedirs(DOWNLOADS_DIR, exist_ok=True)
            write_json(download_state_path(meta.get("game_id", "")), self.state)
        except OSError:
            pass

    def _clear_state(self) -> None:
        try:
            os.remove(download_state_path((self.chunk_meta or {}).get("game_id", "")))
        except OSError:
            pass

    def _wait(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            self._check()
            time.sleep(0.2)

    def _fetch_part(self, item: dict, done_before: int, index: int, count: int):
        url = f"{self.chunk_base}/{quote(item['name'])}"
        last: Exception | None = None
        for attempt in range(4):
            self._check()
            spool = tempfile.SpooledTemporaryFile(max_size=64 << 20)
            h, got, ok = hashlib.sha256(), 0, False
            try:
                with requests.get(url, stream=True, timeout=(15, 60)) as r:
                    r.raise_for_status()
                    for chunk in r.iter_content(1 << 16):
                        self._check()
                        spool.write(chunk)
                        h.update(chunk)
                        got += len(chunk)
                        self._set_downloaded(done_before + min(got, item["size"]))
                if got != item["size"] or h.hexdigest() != item["sha256"]:
                    raise ValueError(f"part {index + 1} arrived damaged")
                spool.seek(0)
                ok = True
                return spool
            except (requests.RequestException, ValueError) as e:
                last = e
            finally:
                if not ok:
                    spool.close()
            self._set_downloaded(done_before)
            self._wait(2 * (attempt + 1))
        raise RuntimeError(f"Couldn't download part {index + 1} of {count}: {last}")

    @staticmethod
    def _feed_part(pusher: TarPusher, spool) -> None:
        limit = 8 << 20
        d = zlib.decompressobj(31)
        while True:
            blk = spool.read(1 << 20)
            if not blk:
                break
            buf = blk
            while True:
                out = d.decompress(buf, limit)
                if out:
                    pusher.feed(out)
                buf = d.unconsumed_tail
                if not buf and len(out) < limit:
                    break
        if not d.eof:
            raise RuntimeError("A downloaded part was cut short.")

    def _fetch_index(self, man: dict) -> dict | None:
        """{path: (size, sha256, first_part, last_part)} from the manifest's file index; None if there isn't one."""
        idx = man.get("index")
        if not isinstance(idx, dict) or not idx.get("name"):
            return None
        try:
            r = requests.get(f"{self.chunk_base}/{quote(idx['name'])}", timeout=(15, 60))
            r.raise_for_status()
            if hashlib.sha256(r.content).hexdigest() != idx.get("sha256"):
                return None
            return {f[0]: (int(f[1]), f[2], int(f[3]), int(f[4])) for f in r.json()["files"]}
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError):
            return None

    @staticmethod
    def _enter(pusher: TarPusher, items: list, plan: list[int], pos: int, wanted) -> None:
        """Put a fresh extractor in the right state to begin at plan[pos]."""
        idx = plan[pos]
        st = items[idx]["start"]
        if idx == 0 or st.get("at") != "data":
            return
        contiguous = pos > 0 and plan[pos - 1] == idx - 1
        if contiguous and (wanted is None or st["path"] in wanted):
            pusher.resume_inside(st)
        else:
            pusher.skip_inside(int(st["left"]), int(st.get("pad", 0)))

    @staticmethod
    def _remove_file(pusher: TarPusher, name: str) -> None:
        try:
            path = pusher._safe(name)
            os.remove(path)
        except (RuntimeError, OSError):
            return
        d = os.path.dirname(path)
        while d != pusher.dest and d.startswith(pusher.dest + os.sep):
            try:
                os.rmdir(d)          # only goes through while folders are empty
            except OSError:
                break
            d = os.path.dirname(d)

    def _run_chunked(self, man: dict, sha: str) -> None:
        items = man["items"]
        r = self.resume if (self.resume and self.resume.get("manifest") == sha) else None
        plan, wanted, removed, k = list(range(len(items))), None, [], 0
        if r:
            k = int(r.get("next_part", 0))
            if isinstance(r.get("delta"), dict):       # a paused update: the plan was made before
                plan = [int(i) for i in r["delta"]["plan"]]
                wanted, removed = set(r["delta"]["changed"]), list(r["delta"]["removed"])
            if not 0 <= k <= len(plan):
                k = 0
        index = self._fetch_index(man)
        if not r and self.update_from is not None and index is not None:
            changed = [p for p, v in index.items() if self.update_from.get(p) != v[1]]
            removed = [p for p in self.update_from if p not in index]
            wanted = set(changed)
            plan = sorted({i for p in changed for i in range(index[p][2], index[p][3] + 1)})
        self._total = sum(items[i]["size"] for i in plan)
        pusher = TarPusher(self.dest, wanted)
        try:
            if k < len(plan):
                self._enter(pusher, items, plan, k, wanted)
        except _ResumeError:                  # a half-written file is gone: redo this job from its beginning
            k, pusher = 0, TarPusher(self.dest, wanted)
            if plan:
                self._enter(pusher, items, plan, 0, wanted)
        done = sum(items[plan[j]]["size"] for j in range(k))
        self._base = self._downloaded = done
        self._t0 = time.time()
        delta = {"plan": plan, "changed": sorted(wanted), "removed": removed} if wanted is not None else None
        self._save_state(sha, k, done, self._total, delta)
        for pos in range(k, len(plan)):
            self._check()
            idx = plan[pos]
            if pos > k and idx != plan[pos - 1] + 1:
                pusher.seek_to(items[idx]["start"])
            spool = self._fetch_part(items[idx], done, idx, len(items))
            try:
                self._feed_part(pusher, spool)
            finally:
                spool.close()
            done += items[idx]["size"]
            self._save_state(sha, pos + 1, done, self._total, delta)
        if k < len(plan) and plan[-1] == len(items) - 1:
            pusher.finish()
        for name in removed:
            self._remove_file(pusher, name)
        self.new_files = {p: v[1] for p, v in index.items()} if index else None
        self._clear_state()

    def _extract_system_tar(self, stream) -> None:
        os.makedirs(self.dest, exist_ok=True)
        with tempfile.TemporaryFile() as err:
            p = subprocess.Popen(["tar", "-xzf", "-", "-C", self.dest], stdin=subprocess.PIPE, stderr=err)
            try:
                while True:
                    chunk = stream.read(1 << 20)
                    if not chunk:
                        break
                    p.stdin.write(chunk)
                p.stdin.close()
            except BrokenPipeError:
                pass
            except BaseException:
                p.kill()
                p.wait()
                raise
            rc = p.wait()
            if rc:
                err.seek(0)
                raise RuntimeError(err.read().decode(errors="replace").strip() or f"tar exited with {rc}")

    def _extract_zip(self, stream) -> None:
        os.makedirs(self.dest, exist_ok=True)
        with tempfile.NamedTemporaryFile(suffix=".zip", dir=self.dest, delete=False) as f:
            path = f.name
            while True:
                chunk = stream.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
        try:
            if shutil.which("ditto"):  # keeps symlinks, permissions and code signatures
                cmd = ["ditto", "-x", "-k", path, self.dest]
            else:
                cmd = ["unzip", "-q", "-o", path, "-d", self.dest]
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError(r.stderr.strip() or "The download couldn't be unpacked.")
        finally:
            os.remove(path)

    @staticmethod
    def _extract(tar: tarfile.TarFile, dest: str) -> set[str]:
        os.makedirs(dest, exist_ok=True)
        roots: set[str] = set()
        for member in tar:
            _extract_member(tar, member, dest)
            top = member.name.lstrip("./").split("/", 1)[0]
            if top:
                roots.add(top)
        return roots

    def _extract_fixed(self, tar: tarfile.TarFile) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            roots = self._extract(tar, tmp)
            src = os.path.join(tmp, next(iter(roots))) if len(roots) == 1 and \
                os.path.isdir(os.path.join(tmp, next(iter(roots)))) else tmp
            target = os.path.join(self.dest, self.fixed_folder)
            if os.path.exists(target):
                shutil.rmtree(target)
            os.makedirs(target, exist_ok=True)
            for item in os.listdir(src):
                shutil.move(os.path.join(src, item), os.path.join(target, item))


class TaskWorker(QThread):
    """Run any callable off the UI thread."""

    done = pyqtSignal(object, object)  # (result, exception)

    def __init__(self, fn, parent=None) -> None:
        super().__init__(parent)
        self.fn = fn

    def run(self) -> None:
        try:
            self.done.emit(self.fn(), None)
        except Exception as e:  # noqa: BLE001
            self.done.emit(None, e)


# --------------------------------------------------------------------------- #
# 4. Platform helpers
# --------------------------------------------------------------------------- #

def send_telemetry(settings: Settings, event: str, game: Game | None = None) -> None:
    if not settings.get("Enable Telemetry", True):
        return
    payload = {
        "event_type": event,
        "account_name": settings.account_name,
        "username": default_account_name(),
        "app_version": VERSION,
        "os": OS,
    }
    if game:
        payload["game_id"], payload["game_name"] = game.id, game.name

    def post() -> None:
        for url in TELEMETRY_ENDPOINTS:
            try:
                if requests.post(url, json=payload, timeout=5).status_code == 200:
                    return
            except requests.RequestException as e:
                print(f"[TELEMETRY] {url} failed: {type(e).__name__}: {e}")
        print(f"[TELEMETRY] all endpoints failed for {event}")

    threading.Thread(target=post, daemon=True).start()


def latest_proton_ge_url() -> str:
    r = requests.get(PROTON_API, timeout=15)
    r.raise_for_status()
    for asset in r.json().get("assets", []):
        if asset.get("name", "").endswith(".tar.gz"):
            return asset["browser_download_url"]
    raise RuntimeError("No Proton-GE tar.gz asset found on the latest release.")


INSTALLS_DIR = os.path.join(USER_DATA, "installs")


def _install_file(game_id: str, suffix: str) -> str:
    return os.path.join(INSTALLS_DIR, re.sub(r"[^A-Za-z0-9._-]", "_", game_id) + suffix)


def load_install_record(game_id: str) -> dict | None:
    """What version of a game this computer has: {"stamp": date of the version, "manifest": ..., "installed": ...}."""
    rec = read_json(_install_file(game_id, ".json"), None)
    return rec if isinstance(rec, dict) and isinstance(rec.get("stamp"), int) else None


def load_install_files(game_id: str) -> dict | None:
    """{path: sha256} of the files as they were downloaded; None if unknown (then an update re-downloads it all)."""
    files = read_json(_install_file(game_id, ".files.json"), None)
    return files if isinstance(files, dict) else None


def save_install_record(game_id: str, stamp: int, manifest_sha: str | None, files: dict | None) -> None:
    try:
        write_json(_install_file(game_id, ".json"),
                   {"stamp": int(stamp), "manifest": manifest_sha, "installed": int(time.time())})
        if files is not None:
            write_json(_install_file(game_id, ".files.json"), files)
        else:
            try:
                os.remove(_install_file(game_id, ".files.json"))
            except OSError:
                pass
    except OSError as e:
        print(f"[WARNING] Couldn't save the install record of {game_id}: {e}")


def delete_install_record(game_id: str) -> None:
    for suffix in (".json", ".files.json"):
        try:
            os.remove(_install_file(game_id, suffix))
        except OSError:
            pass


def parse_http_date(value: str | None) -> int | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    except (TypeError, ValueError, OverflowError):
        return None


def peek_remote(source: str, game_id: str) -> int | None:
    """When the server's copy of a game last changed: the chunk manifest's date, else the .tar.gz's Last-Modified."""
    base = f"{BASE_URL}/{source}/{game_id}"
    try:
        r = requests.get(base + "/manifest.json", timeout=10)
        if r.status_code == 200:
            try:
                created = r.json().get("created")
            except (ValueError, AttributeError):
                created = None
            if isinstance(created, int) and created > 0:
                return created
            return parse_http_date(r.headers.get("Last-Modified"))
    except requests.RequestException:
        pass  # fall through: the .tar.gz request below reports a real network failure
    r = requests.head(f"{base}.tar.gz", timeout=10)
    r.raise_for_status()
    return parse_http_date(r.headers.get("Last-Modified"))


def game_last_updated(game: Game) -> int | None:
    timestamps = []
    failures = []
    for source in sorted(game.sources):
        try:
            stamp = peek_remote(source, game.id)
        except requests.RequestException as e:
            failures.append(f"{source}: {e}")
            continue
        if stamp:
            timestamps.append(stamp)

    if timestamps:
        return max(timestamps)
    if failures:
        raise RuntimeError("; ".join(failures))
    return None


def find_proton_binary() -> str | None:
    root = os.path.join(PROGRAM_DATA, "Proton-GE")
    for rel in ("proton", os.path.join("dist", "proton"), os.path.join("bin", "proton")):
        path = os.path.join(root, rel)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def proton_env(use_wined3d: bool = False) -> dict:
    env = os.environ.copy()
    env["STEAM_COMPAT_DATA_PATH"] = PFX_ROOT
    env["STEAM_COMPAT_CLIENT_INSTALL_PATH"] = PFX_ROOT
    env["WINEDLLOVERRIDES"] = "dinput8,winhttp,winmm=n,b"
    env.pop("PROTON_USE_WINED3D", None)
    if use_wined3d:
        env["PROTON_USE_WINED3D"] = "1"
    return env


# ---- CrossOver (macOS): runs Windows builds the way Proton does on Linux ---- #

@dataclass
class CrossOver:
    app: str        # .../CrossOver.app
    root: str       # .../Contents/SharedSupport/CrossOver  (what CrossOver calls CX_ROOT)
    loader: str     # the Wine loader that runs a Windows program
    server: str     # the matching wineserver
    unix_dir: str   # .../lib/wine/<arch>-unix
    arm64: bool     # True: native arm64 Wine (FEX build); False: x86_64 Wine under Rosetta 2
    bridge: str = ""  # NotProton's Steam bridge folder when this is its patched runner (games can then reach Steam)


def crossover_from_app(app: str) -> CrossOver | None:
    """Validate a CrossOver.app and locate its Wine loader + wineserver (None if it isn't usable)."""
    return crossover_from_root(app, os.path.join(app, "Contents", "SharedSupport", "CrossOver"))


def crossover_from_root(app: str, root: str) -> CrossOver | None:
    if not os.path.isdir(os.path.join(root, "lib", "wine")):
        return None

    def exe(*parts: str) -> str | None:
        p = os.path.join(root, *parts)
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else None

    loader = exe("lib", "wine", "x86_64-unix", "wine")
    server = exe("bin", "wineserver") or exe("bin", "wineserver-x86")
    if loader and server:
        return CrossOver(app, root, loader, server, os.path.join(root, "lib", "wine", "x86_64-unix"), False)
    loader = exe("lib", "wine", "aarch64-unix", "wine.app", "Contents", "MacOS", "wine")
    server = exe("bin", "wineserver-arm64")
    if loader and server:
        return CrossOver(app, root, loader, server, os.path.join(root, "lib", "wine", "aarch64-unix"), True)
    return None


# ---- Steam bridge (macOS): what Proton's steam.exe + lsteamclient do on Linux ---------------------
# Valve's Proton runs a game through a small steam.exe whose lsteamclient bridge lets the Windows
# process talk to the *native* Steam client, so no Windows Steam is needed. NotProton ports that to
# macOS: a patched copy of CrossOver (its ntdll loads lsteamclient) plus a "bridge" folder holding
# steam.exe, lsteamclient and the steamclient stubs. Those binaries can't be built here, so Bandit
# reuses the ones NotProton has already installed and drives them the way NotProton's own launcher does.

NOTPROTON_SUPPORT = os.path.join(HOME, "Library", "Application Support", "notproton")
STEAM_SHIM = "C:\\Program Files (x86)\\Steam\\steam.exe"
STEAM_APP_ID = "480"   # Spacewar: an app every Steam account owns, which these builds run as
BRIDGE_FILES = ("steamclient64.dll", "steamclient.dll", "tier0_s64.dll", "vstdlib_s64.dll",
                "lsteamclient.dll", "steam.exe")


def prefix_steam_dir() -> str:
    return os.path.join(WINE_PREFIX, "drive_c", "Program Files (x86)", "Steam")


def bridge_dir_ok(bridge: str, unix_arch: str) -> bool:
    return all(os.path.isfile(os.path.join(bridge, f)) for f in BRIDGE_FILES) and \
        os.path.isfile(os.path.join(bridge, unix_arch, "lsteamclient.so"))


def notproton_runner() -> CrossOver | None:
    """NotProton's patched CrossOver (newest first) when its Steam bridge is installed and complete."""
    bridge = os.path.join(NOTPROTON_SUPPORT, "bridge")
    roots = sorted(glob.glob(os.path.join(NOTPROTON_SUPPORT, "runners", "crossover-*", "CrossOver")),
                   key=lambda p: os.path.getmtime(p), reverse=True)
    for root in roots:
        cx = crossover_from_root(os.path.dirname(root), root)
        if cx is None:
            continue
        patched = os.path.isfile(os.path.join(root, "lib", "wine", "x86_64-windows", "lsteamclient.dll"))
        if patched and bridge_dir_ok(bridge, os.path.basename(cx.unix_dir)):
            cx.bridge = bridge
            return cx
    return None


OVERLAY_DLL_URL = f"{BASE_URL}/Darwin/GameOverlayRenderer64.dll"


def ensure_overlay_dll(dst: str) -> None:
    """Some games ship an overlay loader that expects Steam's GameOverlayRenderer64.dll in the prefix's Steam
    folder. Download it once if it's missing. Failures only print a warning; the game just won't find it."""
    path = os.path.join(dst, "GameOverlayRenderer64.dll")
    if os.path.isfile(path):
        return
    tmp = path + ".part"
    try:
        r = requests.get(OVERLAY_DLL_URL, timeout=(10, 60))
        r.raise_for_status()
        if len(r.content) < 1024 or r.content[:2] != b"MZ":
            raise ValueError("the download isn't a Windows DLL")
        with open(tmp, "wb") as f:
            f.write(r.content)
        os.replace(tmp, path)
    except (requests.RequestException, OSError, ValueError) as e:
        print(f"[WARNING] Couldn't install GameOverlayRenderer64.dll: {e}")
        try:
            os.remove(tmp)
        except OSError:
            pass


def stage_steam_bridge(cx: CrossOver) -> None:
    """Copy the bridge into Bandit's prefix the way NotProton does. Raises OSError on failure."""
    if not cx.bridge:
        return
    dst = prefix_steam_dir()
    os.makedirs(dst, exist_ok=True)
    unix_arch = os.path.basename(cx.unix_dir)
    wanted = {f: os.path.join(cx.bridge, f) for f in BRIDGE_FILES}
    wanted["lsteamclient.so"] = os.path.join(cx.bridge, unix_arch, "lsteamclient.so")
    syswow = os.path.join(WINE_PREFIX, "drive_c", "windows", "syswow64")
    extra = {}
    if os.path.isdir(syswow):  # the 32-bit lsteamclient trigger, and the legacy Steam.dll
        extra[os.path.join(syswow, "lsteamclient.dll")] = os.path.join(cx.bridge, "i386-windows", "lsteamclient.dll")
        extra[os.path.join(syswow, "Steam.dll")] = os.path.join(cx.bridge, "legacycompat", "Steam.dll")
    pairs = [(s, os.path.join(dst, f)) for f, s in wanted.items()] + [(s, d) for d, s in extra.items()]
    for s, d in pairs:
        if not os.path.isfile(s):
            continue
        try:
            if os.path.isfile(d) and filecmp.cmp(s, d, shallow=False):
                continue
        except OSError:
            pass
        shutil.copy2(s, d)
    ensure_overlay_dll(dst)
    for name in os.listdir(dst):  # drop stale files, as NotProton does
        if name.lower().endswith((".dll", ".so", ".exe")) and name not in wanted \
                and not name.lower().startswith("gameoverlayrenderer"):
            try:
                os.remove(os.path.join(dst, name))
            except OSError:
                pass


def native_steam_client_path() -> str:
    return os.path.join(STEAM_ROOT, "Steam.AppBundle", "Steam", "Contents", "MacOS")


def find_crossover(custom: str = "", steam_bridge: bool = False) -> CrossOver | None:
    """NotProton's runner when games should reach Steam, else the user's chosen CrossOver.app,
    then the usual places, then Spotlight."""
    if steam_bridge:
        runner = notproton_runner()
        if runner:
            return runner
    candidates: list[str] = [custom] if custom else []
    for base in ("/Applications", os.path.join(HOME, "Applications")):
        candidates.append(os.path.join(base, "CrossOver.app"))
        candidates += sorted(glob.glob(os.path.join(base, "CrossOver*.app")))  # e.g. CrossOver Preview
    seen: set[str] = set()
    for app in candidates:
        if app not in seen:
            seen.add(app)
            cx = crossover_from_app(app)
            if cx:
                return cx
    try:
        out = subprocess.run(
            ["mdfind", "kMDItemCFBundleIdentifier == 'com.codeweavers.CrossOver'"],
            capture_output=True, text=True, timeout=5).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        out = []
    for app in out:
        if app.endswith(".app") and app not in seen:
            seen.add(app)
            cx = crossover_from_app(app)
            if cx:
                return cx
    return None


def is_apple_silicon() -> bool:
    try:
        r = subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True, timeout=5)
        return r.stdout.strip() == "1"
    except (OSError, subprocess.SubprocessError):
        return platform.machine() == "arm64"


def rosetta_installed() -> bool:
    return os.path.exists("/Library/Apple/usr/libexec/oah/libRosettaRuntime")


def crossover_env(cx: CrossOver, graphics_backend: str = "", winemsync: bool = True,
                  mtl_hud_enabled: bool = False, steam: bool = False) -> dict:
    """Environment for running CrossOver's Wine straight against Bandit's own prefix."""
    env = os.environ.copy()
    win_dlls = os.path.join(cx.root, "lib", "wine", "x86_64-windows")
    env.update({
        "CX_ROOT": cx.root,
        "CX_HOME": os.path.join(HOME, "Library", "Application Support", "CrossOver"),
        "WINEPREFIX": WINE_PREFIX,
        "WINELOADER": cx.loader,
        "WINESERVER": cx.server,
        "WINEDLLPATH": ":".join(p for p in (win_dlls, cx.unix_dir, env.get("WINEDLLPATH", "")) if p),
        "PATH": os.path.join(cx.root, "bin") + ":" + env.get("PATH", ""),
        "WINEDLLOVERRIDES": WINE_DLL_OVERRIDES,
        "WINEMSYNC": "1" if winemsync else "0",
        "MTL_HUD_ENABLED": "1" if mtl_hud_enabled else "0",
    })
    if graphics_backend.strip():
        env["CX_GRAPHICS_BACKEND"] = graphics_backend.strip()
    d3d = os.path.join(cx.root, "lib64", "apple_gptk", "external", "libd3dshared.dylib")
    if os.path.exists(d3d):
        env["CX_APPLEGPTK_LIBD3DSHARED_PATH"] = d3d
    env.setdefault("ROSETTA_ADVERTISE_AVX", "1")   # many modern games refuse to start without AVX
    env.setdefault("WINEDEBUG", "fixme-all")       # keep the log readable
    if steam and cx.bridge:
        env["WINEDLLPATH"] = prefix_steam_dir() + ":" + env["WINEDLLPATH"]
        env["WINEDLLOVERRIDES"] += ";steamclient=n;steamclient64=n;lsteamclient=b"
        env["STEAM_COMPAT_CLIENT_INSTALL_PATH"] = native_steam_client_path()
        env["STEAM_COMPAT_DATA_PATH"] = PFX_ROOT
        env["SteamAppId"] = env["SteamGameId"] = STEAM_APP_ID
    return env


# ---- Native Steam handoff (macOS) ---------------------------------------- #
# Same idea as NotProton: Bandit doesn't run a Steam game's exe itself. It asks the macOS Steam
# client to launch it (steam://rungameid/<appid>), and Steam runs it with its own Steam Play
# compatibility tool. That way no Windows copy of Steam is needed inside Bandit's prefix.

STEAM_ROOT = os.path.join(HOME, "Library", "Application Support", "Steam")


def steam_client_installed() -> bool:
    return OS == "Darwin" and os.path.isdir(STEAM_ROOT)


def steam_library_dirs() -> list[str]:
    """Every Steam library folder that has a steamapps directory."""
    dirs = [STEAM_ROOT]
    try:
        with open(os.path.join(STEAM_ROOT, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="replace") as f:
            for m in re.finditer(r'"path"\s+"([^"]+)"', f.read()):
                dirs.append(m.group(1).replace("\\\\", "\\"))
    except OSError:
        pass
    out: list[str] = []
    for d in dirs:
        if d not in out and os.path.isdir(os.path.join(d, "steamapps")):
            out.append(d)
    return out


def steam_app_install_dir(appid: str) -> str | None:
    """Where Steam has this app fully installed, or None if it isn't installed in Steam."""
    if not appid or not appid.isdigit():
        return None
    for lib in steam_library_dirs():
        manifest = os.path.join(lib, "steamapps", f"appmanifest_{appid}.acf")
        try:
            with open(manifest, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        flags = re.search(r'"StateFlags"\s+"(\d+)"', text)
        folder = re.search(r'"installdir"\s+"([^"]+)"', text)
        if flags and int(flags.group(1)) & 4 and folder:  # 4 = fully installed
            return os.path.join(lib, "steamapps", "common", folder.group(1))
    return None


def steam_running() -> bool:
    try:
        return subprocess.run(["pgrep", "-x", "steam_osx"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _process_table() -> dict[int, tuple[int, str]]:
    """pid -> (ppid, command line) for every process."""
    try:
        out = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,command="],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    table: dict[int, tuple[int, str]] = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = (int(parts[1]), parts[2])
    return table


def steam_game_pids(appid: str, install_dir: str | None) -> set[int]:
    """The game's process tree: whatever Steam started for it (its `AppId=` reaper, a process running
    out of the install folder, or NotProton's per-game launcher) plus all their descendants."""
    table = _process_table()
    me = os.getpid()
    tag = re.compile(r"\bAppId=" + re.escape(appid) + r"\b")
    roots = {pid for pid, (_pp, cmd) in table.items()
             if pid != me and not cmd.startswith(("open ", "/usr/bin/open ")) and
             (tag.search(cmd) or (install_dir and install_dir + "/" in cmd))}
    try:  # NotProton registers a LaunchServices app per game
        info = subprocess.run(["lsappinfo", "find", f"bundleid=com.notproton.launcher.{appid}"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
        if info:
            pid = subprocess.run(["lsappinfo", "info", "-only", "pid", info.split()[0]],
                                 capture_output=True, text=True, timeout=5).stdout
            m = re.search(r"=\s*(\d+)", pid)
            if m:
                roots.add(int(m.group(1)))
    except (OSError, subprocess.SubprocessError):
        pass
    found = set(roots)
    grew = True
    while grew:
        grew = False
        for pid, (ppid, _cmd) in table.items():
            if ppid in found and pid not in found and pid != me:
                found.add(pid)
                grew = True
    return found


class SteamHandoff:
    """Stands in for a Popen: asks macOS Steam to launch an app, then watches the game it starts.

    poll() is None while Steam is starting the game and while the game runs. It only reports an
    exit after the game has been seen and has stayed gone for a few checks, so the moments between
    Steam's own wrapper processes don't look like the game quitting."""

    CHECK_EVERY = 2.0
    GONE_CHECKS = 3

    def __init__(self, appid: str, install_dir: str | None) -> None:
        self.appid, self.install_dir = appid, install_dir
        self.pid = 0
        self.never_started = False
        self.started_at: float | None = None
        self._rc: int | None = None
        self._t0 = time.time()
        self._timeout = 180.0 if steam_running() else 300.0  # Steam may need to start (and log in) first
        self._last = 0.0
        self._gone = 0
        subprocess.Popen(["open", f"steam://rungameid/{appid}"], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)

    def poll(self) -> int | None:
        if self._rc is not None:
            return self._rc
        now = time.time()
        if now - self._last < self.CHECK_EVERY:
            return None
        self._last = now
        if steam_game_pids(self.appid, self.install_dir):
            if self.started_at is None:
                self.started_at = now
            self._gone = 0
        elif self.started_at is not None:
            self._gone += 1
            if self._gone >= self.GONE_CHECKS:
                self._rc = 0
        elif now - self._t0 > self._timeout:
            self.never_started, self._rc = True, 1
        return self._rc

    def wait(self, timeout: float | None = None) -> int:
        end = None if timeout is None else time.time() + timeout
        while self.poll() is None:
            if end is not None and time.time() > end:
                raise subprocess.TimeoutExpired("steam", timeout or 0)
            time.sleep(0.25)
        return self._rc or 0

    def _signal(self, sig: int) -> None:
        for pid in steam_game_pids(self.appid, self.install_dir):
            try:
                os.kill(pid, sig)
            except OSError:
                pass

    def terminate(self) -> None:
        self._signal(signal.SIGTERM)
        self._rc = 0 if self._rc is None else self._rc

    def kill(self) -> None:
        self._signal(signal.SIGKILL)
        self._rc = 0 if self._rc is None else self._rc


def ensure_steam_url_forwarding(cx: "CrossOver") -> None:
    """Inside the prefix, send steam:// links (a game's 'open in Steam', 'restart via Steam', store pages)
    to the macOS Steam client through winebrowser, like NotProton's steam.exe stub does. Skipped when a
    Windows Steam is installed in the prefix, since that registers its own handler."""
    marker = os.path.join(WINE_PREFIX, ".bandit_steam_forward")
    windows_steam = os.path.join(WINE_PREFIX, "drive_c", "Program Files (x86)", "Steam", "steam.exe")
    if os.path.exists(marker) or os.path.exists(windows_steam) or not steam_client_installed():
        return
    env = crossover_env(cx)
    key = r"HKCU\Software\Classes\steam"
    cmd = r'C:\windows\system32\winebrowser.exe "%1"'
    for args in (["/ve", "/d", "URL:steam"], ["/v", "URL Protocol", "/d", ""]):
        subprocess.run([cx.loader, "reg", "add", key, *args, "/f"], env=env, capture_output=True, timeout=60)
    r = subprocess.run([cx.loader, "reg", "add", key + r"\shell\open\command", "/ve", "/d", cmd, "/f"],
                       env=env, capture_output=True, timeout=60)
    if r.returncode == 0:
        with open(marker, "w") as f:
            f.write("steam:// links in this prefix are forwarded to the macOS Steam client\n")


# ---- Installing / updating CrossOver and NotProton (macOS) ------------------------------------

def app_version(app: str) -> str | None:
    try:
        with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
            info = plistlib.load(f)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return str(info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or "?")


def app_running(name: str) -> bool:
    try:
        return subprocess.run(["pgrep", "-f", f"/{name}.app/Contents/MacOS/"],
                              capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def remote_stamp(url: str) -> str:
    """Identifies the file currently on the server (the archives carry no version number)."""
    try:
        r = requests.head(url, timeout=10, allow_redirects=True)
        r.raise_for_status()
    except requests.RequestException:
        return ""
    return f"{r.headers.get('Last-Modified', '')}|{r.headers.get('Content-Length', '')}"


def latest_notproton() -> tuple[str, str, int]:
    """(tag, download url, size) of NotProton's newest release."""
    r = requests.get(NOTPROTON_API, timeout=15, headers={"Accept": "application/vnd.github+json"})
    r.raise_for_status()
    data = r.json()
    assets = data.get("assets", [])
    # the release workflow publishes NotProton.zip; ignore symbol/debug archives if there are any
    ranked = sorted((a for a in assets if a.get("name", "").lower().endswith(".zip")
                     and "dsym" not in a.get("name", "").lower()),
                    key=lambda a: a["name"].lower() != "notproton.zip")
    for asset in ranked[:1]:
        return data.get("tag_name", "?"), asset["browser_download_url"], int(asset.get("size") or 0)
    raise RuntimeError("No NotProton download was found on its latest release.")


def swap_in_app(staging: str, target: str, verify_signature: bool = False) -> None:
    """Replace `target` with the .app unpacked in `staging`, then delete `staging`. Raises on failure."""
    try:
        found = [n for n in os.listdir(staging) if n.endswith(".app")]
        if not found:
            raise RuntimeError("The download didn't contain an application.")
        new = os.path.join(staging, found[0])
        if verify_signature:
            r = subprocess.run(["codesign", "--verify", "--deep", "--strict", new], capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError("The download's code signature didn't verify, so it was not installed.\n"
                                   + r.stderr.strip())
        if os.path.isdir(target):
            shutil.rmtree(target)
        os.rename(new, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def windows_support_status() -> dict:
    """What's installed vs. what's on offer (network calls; run off the UI thread)."""
    try:
        np_latest = latest_notproton()[0]
    except Exception:  # noqa: BLE001
        np_latest = None
    return {
        "cx_version": app_version(CROSSOVER_APP),
        "cx_remote": remote_stamp(CROSSOVER_URL),
        "np_version": app_version(NOTPROTON_APP),
        "np_latest": np_latest,
    }


def prefix_ready() -> bool:
    return all(os.path.exists(os.path.join(WINE_PREFIX, f)) for f in ("system.reg", "user.reg"))


def create_prefix(cx: CrossOver) -> None:
    """First-launch setup: let CrossOver's Wine build the Windows environment. Raises on failure."""
    os.makedirs(WINE_PREFIX, exist_ok=True)
    env = crossover_env(cx)
    env.pop("WINEDLLOVERRIDES", None)
    log_path = os.path.join(USER_DATA, "crossover-setup.log")
    os.makedirs(USER_DATA, exist_ok=True)
    with open(log_path, "w") as log:
        subprocess.run([cx.loader, "wineboot", "--init"], env=env, stdout=log, stderr=subprocess.STDOUT,
                       timeout=600, check=False)
        subprocess.run([cx.server, "-w"], env=env, stdout=log, stderr=subprocess.STDOUT,
                       timeout=300, check=False)
    if not prefix_ready():
        raise RuntimeError(f"CrossOver didn't finish creating the Windows environment.\nSee {log_path}")


MAC_ALT_KEYS = ("LeftOptionIsAlt", "RightOptionIsAlt")
MAC_CAPTURE_KEY = "CaptureDisplaysForFullscreen"


def ensure_option_as_alt(cx: CrossOver, on: bool) -> None:
    """Windows keyboard layout: Option acts as Alt (so Alt+F4, Alt+Tab-style combos sit where Windows
    players expect them) instead of Wine's default of Command being Alt. Also enable fullscreen display
    capture. Settings are remembered in a marker file, so they're written once per change and again for
    a rebuilt prefix."""
    marker = os.path.join(WINE_PREFIX, ".bandit_mac_driver")
    want = "Y" if on else "N"
    try:
        with open(marker, encoding="utf-8") as f:
            if f.read().strip() == want:
                return
    except OSError:
        pass
    env = crossover_env(cx)
    env.pop("WINEDLLOVERRIDES", None)
    key = r"HKCU\Software\Wine\Mac Driver"
    ok = True
    for name in MAC_ALT_KEYS:
        if on:
            cmd = [cx.loader, "reg", "add", key, "/v", name, "/d", "Y", "/f"]
        else:  # back to Wine's default; deleting a value that isn't there fails harmlessly
            cmd = [cx.loader, "reg", "delete", key, "/v", name, "/f"]
        r = subprocess.run(cmd, env=env, capture_output=True, timeout=60)
        ok = ok and (r.returncode == 0 or not on)
    r = subprocess.run([cx.loader, "reg", "add", key, "/v", MAC_CAPTURE_KEY, "/d", "Y", "/f"],
                       env=env, capture_output=True, timeout=60)
    ok = ok and r.returncode == 0
    if ok:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(want + "\n")


def wine_target(game_path: str, steam: bool = False) -> list[str]:
    """What to hand the Wine loader for this file (batch/script files go through their interpreter).
    With the Steam bridge the game is started by steam.exe, like Proton does."""
    ext = os.path.splitext(game_path)[1].lower()
    dos = "Z:" + game_path.replace("/", "\\")  # Wine maps the Mac's whole filesystem to Z:
    if ext in (".bat", ".cmd"):
        target = ["cmd.exe", "/c", "call", dos]
    elif ext == ".vbs":
        target = ["wscript.exe", dos]
    else:
        target = [game_path]
    return ([STEAM_SHIM] + target) if steam else target


def create_crossover_shortcut(display_name: str, exe: str, icon: str | None, cx: CrossOver,
                              steam_appid: str | None = None) -> None:
    """Desktop launcher for a Windows game: a tiny .app that runs it through CrossOver. Raises on failure."""
    desk, safe = desktop_path(), sanitize_filename(display_name) or "Game"
    os.makedirs(desk, exist_ok=True)
    app = os.path.join(desk, f"{safe}.app")
    shutil.rmtree(app, ignore_errors=True)
    macos, resources = os.path.join(app, "Contents", "MacOS"), os.path.join(app, "Contents", "Resources")
    os.makedirs(macos)
    os.makedirs(resources)

    steam = bool(cx.bridge)
    if steam:
        stage_steam_bridge(cx)
    env = crossover_env(cx, steam=steam)
    keys = ("CX_ROOT", "CX_HOME", "WINEPREFIX", "WINELOADER", "WINESERVER", "WINEDLLPATH", "PATH",
            "WINEDLLOVERRIDES", "CX_APPLEGPTK_LIBD3DSHARED_PATH", "ROSETTA_ADVERTISE_AVX", "WINEDEBUG",
            "STEAM_COMPAT_CLIENT_INSTALL_PATH", "STEAM_COMPAT_DATA_PATH", "SteamAppId", "SteamGameId")
    lines = ["#!/bin/bash"] + [f"export {k}={shlex.quote(env[k])}" for k in keys if k in env]
    if steam_appid:  # let macOS Steam launch it, exactly like NotProton's game tiles
        lines = ["#!/bin/bash", f"exec /usr/bin/open steam://rungameid/{steam_appid}"]
    else:
        lines.append(f"cd {shlex.quote(os.path.dirname(exe))}")
        lines.append("exec " + " ".join(shlex.quote(a) for a in [cx.loader] + wine_target(exe, steam)))
    launcher = os.path.join(macos, "launcher")
    with open(launcher, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(launcher, 0o755)

    plist = {
        "CFBundleName": display_name,
        "CFBundleDisplayName": display_name,
        "CFBundleExecutable": "launcher",
        "CFBundleIdentifier": "bandit.shortcut." + (re.sub(r"[^A-Za-z0-9]+", "-", safe).strip("-").lower() or "game"),
        "CFBundlePackageType": "APPL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "LSApplicationCategoryType": "public.app-category.games",
        "NSHighResolutionCapable": True,
    }
    if icon and os.path.exists(icon):
        try:  # sips reads .ico/.png/.jpg and writes .icns
            subprocess.run(["sips", "-s", "format", "icns", icon, "--out", os.path.join(resources, "icon.icns")],
                           capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
        if os.path.exists(os.path.join(resources, "icon.icns")):
            plist["CFBundleIconFile"] = "icon"
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump(plist, f)


def version_tuple(tag: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", tag)) or (0,)


def sanitize_filename(name: str) -> str:
    return "".join(c for c in name if c.isalnum() or c in " -_").rstrip()


def desktop_path() -> str:
    if OS == "Windows":
        try:
            from ctypes import create_unicode_buffer, windll, wintypes
            buf = create_unicode_buffer(wintypes.MAX_PATH)
            windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)
            if os.path.isdir(buf.value):
                return buf.value
        except Exception:  # noqa: BLE001
            pass
    return os.path.join(HOME, "Desktop")


def remove_desktop_shortcut(display_name: str) -> None:
    desk, safe = desktop_path(), sanitize_filename(display_name)
    if OS == "Windows":
        names = [f"{safe}.lnk", f"{safe}.url", f"{display_name}.lnk", f"{display_name}.url"]
    elif OS == "Darwin":
        names = [safe, display_name, f"{safe}.app"]
    else:
        names = [f"{safe}.desktop", f"{display_name}.desktop"]
    for n in names:
        try:
            p = os.path.join(desk, n)
            if n.endswith(".app") and os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            elif os.path.exists(p):
                os.remove(p)
        except OSError:
            pass


def create_desktop_shortcut(display_name: str, exe: str, icon: str | None, via_proton: bool) -> None:
    """Raises on failure."""
    desk, safe = desktop_path(), sanitize_filename(display_name)
    os.makedirs(desk, exist_ok=True)

    if OS == "Windows":
        try:
            from win32com.client import Dispatch  # optional
            sc = Dispatch("WScript.Shell").CreateShortCut(os.path.join(desk, f"{safe}.lnk"))
            sc.Targetpath = exe
            sc.WorkingDirectory = os.path.dirname(exe)
            sc.IconLocation = icon or exe
            sc.save()
        except Exception:  # noqa: BLE001
            with open(os.path.join(desk, f"{safe}.url"), "w", encoding="utf-8") as f:
                f.write("[InternetShortcut]\nURL=file:///" + exe.replace("\\", "/") + "\n")
                f.write(f"IconFile={icon or exe}\nIconIndex=0\n")
    elif OS == "Darwin":
        script = (
            f'tell application "Finder" to make alias file to (POSIX file "{exe}") '
            f'at (POSIX file "{desk}") with properties {{name:"{safe}"}}'
        )
        subprocess.run(["osascript", "-e", script], check=False)
        if icon:
            subprocess.run(["osascript", "-e", (
                f'set src to POSIX file "{icon}"\n'
                f'set dst to POSIX file "{os.path.join(desk, safe)}"\n'
                'tell application "Finder" to set icon of dst to icon of src')], check=False)
    else:
        if via_proton:
            proton = find_proton_binary() or "proton"
            ext = os.path.splitext(exe)[1].lower()
            if ext in (".bat", ".cmd"):
                target = f'cmd.exe /c call "{exe}"'
            elif ext == ".vbs":
                target = f'wscript.exe "{exe}"'
            else:
                target = f'"{exe}"'
            exec_line = (f'env "STEAM_COMPAT_DATA_PATH={PFX_ROOT}" '
                         f'"STEAM_COMPAT_CLIENT_INSTALL_PATH={PFX_ROOT}" '
                         f'"WINEDLLOVERRIDES=dinput8,winhttp,winmm=n,b" "{proton}" run {target}')
        else:
            exec_line = f'"{exe}"'
        path = os.path.join(desk, f"{safe}.desktop")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join([
                "[Desktop Entry]", f"Name={display_name}", f"Exec={exec_line}",
                "Type=Application", f"Path={os.path.dirname(exe)}",
                f"Icon={icon or os.path.splitext(exe)[0]}", "Terminal=false",
            ]))
        try:
            os.chmod(path, 0o755)
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# 5. UI  (stock Qt widgets only: the look comes from the user's OS / Qt style)
# --------------------------------------------------------------------------- #

C_FAV, C_NAME, C_STATUS, C_SIZE, C_MP, C_LAST, C_TIME = range(7)
HEADERS = ["", "Name", "Status", "Size", "Multiplayer", "Last Played", "Play Time"]

ROLE_ID = Qt.ItemDataRole.UserRole + 1
ROLE_SORT = Qt.ItemDataRole.UserRole + 2
ROLE_INSTALLED = Qt.ItemDataRole.UserRole + 3
ROLE_FAV = Qt.ItemDataRole.UserRole + 4
ROLE_RECENT = Qt.ItemDataRole.UserRole + 5
ROLE_MP = Qt.ItemDataRole.UserRole + 6

SHOW_FILTERS = [
    ("all", "All Games"),
    ("installed", "Installed"),
    ("favorites", "Favorites"),
    ("recent", "Recently Played"),
]


def format_playtime(seconds: int) -> str:
    if seconds <= 0:
        return "—"
    if seconds < 60:
        return "< 1 min"
    h, m = divmod(seconds // 60, 60)
    return f"{h} h {m} min" if h else f"{m} min"


def format_when(ts: int) -> str:
    if not ts:
        return "Never"
    return QLocale().toString(QDateTime.fromSecsSinceEpoch(int(ts)), QLocale.FormatType.ShortFormat)


@dataclass
class Job:
    game: Game
    source: str
    dest: str
    folder: str | None
    preexisting: bool
    repair: bool = False
    resume: dict | None = None       # saved progress of a paused chunked download
    update: bool = False             # bring an installed copy up to date (only what changed, if possible)


# ---- artwork ---------------------------------------------------------------

ART_HOSTS = ("https://cdn.cloudflare.steamstatic.com", "https://steamcdn-a.akamaihd.net")
ART_FILES = {                       # kind -> candidate file names on the CDN (first hit wins)
    "header": ["header.jpg"],       # 460x215 capsule, also used (cropped) as the list icon
    "hero": ["library_hero.jpg", "header.jpg"],
    "logo": ["logo.png"],
}
ART_EXT = {"header": "jpg", "hero": "jpg", "logo": "png"}
ART_MISSING_TTL = 7 * 24 * 3600     # don't re-ask the CDN for art it said doesn't exist


class _ArtSignals(QObject):
    done = pyqtSignal(str, str, bool)


class _ArtJob(QRunnable):
    def __init__(self, appid: str, kind: str, dest: str, signals: _ArtSignals) -> None:
        super().__init__()
        self.appid, self.kind, self.dest, self.signals = appid, kind, dest, signals

    def run(self) -> None:
        ok, definitive_missing = False, True
        for fname in ART_FILES[self.kind]:
            for host in ART_HOSTS:
                try:
                    r = requests.get(f"{host}/steam/apps/{self.appid}/{fname}", timeout=10)
                except requests.RequestException:
                    definitive_missing = False
                    continue
                if r.status_code == 200 and r.content:
                    try:
                        os.makedirs(os.path.dirname(self.dest), exist_ok=True)
                        tmp = self.dest + ".tmp"
                        with open(tmp, "wb") as f:
                            f.write(r.content)
                        os.replace(tmp, self.dest)
                        ok = True
                    except OSError:
                        definitive_missing = False
                    break
                if r.status_code == 404:
                    break               # authoritative: the other host won't have it either
                definitive_missing = False
            if ok:
                break
        if not ok and definitive_missing:
            try:
                os.makedirs(os.path.dirname(self.dest), exist_ok=True)
                open(self.dest + ".missing", "w").close()
            except OSError:
                pass
        self.signals.done.emit(self.appid, self.kind, ok)


class ArtworkManager(QObject):
    """Disk-cached Steam artwork. get() never blocks: it returns a pixmap if it has one,
    otherwise None and fetches in the background, then emits ready(appid, kind)."""

    ready = pyqtSignal(str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.dir = os.path.join(USER_DATA, "artwork")
        self.mem: dict[tuple[str, str], QPixmap] = {}
        self.pending: set[tuple[str, str]] = set()
        self.failed: set[tuple[str, str]] = set()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        self.signals = _ArtSignals(self)
        self.signals.done.connect(self._done)

    def path(self, appid: str, kind: str) -> str:
        return os.path.join(self.dir, appid, f"{kind}.{ART_EXT[kind]}")

    def get(self, appid: str, kind: str) -> QPixmap | None:
        key = (appid, kind)
        if key in self.mem:
            return self.mem[key]
        p = self.path(appid, kind)
        if os.path.exists(p):
            pm = QPixmap(p)
            if not pm.isNull():
                self.mem[key] = pm
                return pm
            try:
                os.remove(p)            # corrupt download: fetch again
            except OSError:
                pass
        if key in self.pending or key in self.failed:
            return None
        try:
            if time.time() - os.path.getmtime(p + ".missing") < ART_MISSING_TTL:
                return None
        except OSError:
            pass
        self.pending.add(key)
        self.pool.start(_ArtJob(appid, kind, p, self.signals))
        return None

    def _done(self, appid: str, kind: str, ok: bool) -> None:
        key = (appid, kind)
        self.pending.discard(key)
        if ok:
            self.ready.emit(appid, kind)
        else:
            self.failed.add(key)

    def shutdown(self) -> None:
        self.pool.clear()
        self.pool.waitForDone(3000)


def square_icon_pixmap(src: QPixmap, size: int = 96) -> QPixmap:
    side = min(src.width(), src.height())
    x, y = (src.width() - side) // 2, (src.height() - side) // 2
    return src.copy(x, y, side, side).scaled(
        size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)


def letter_pixmap(name: str, size: int = 96) -> QPixmap:
    """Neutral placeholder icon for games without artwork (mods etc.)."""
    pal = QApplication.palette()
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(pal.color(QPalette.ColorRole.Mid))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.16, size * 0.16)
    f = QFont()
    f.setPixelSize(int(size * 0.55))
    f.setBold(True)
    p.setFont(f)
    p.setPen(pal.color(QPalette.ColorRole.Window))
    p.drawText(QRect(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, (name.strip()[:1] or "?").upper())
    p.end()
    return pm


def dimmed(pm: QPixmap, opacity: float = 0.4) -> QPixmap:
    out = QPixmap(pm.size())
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setOpacity(opacity)
    p.drawPixmap(0, 0, pm)
    p.end()
    return out


class ArtBanner(QWidget):
    """Hero image (cropped to fill) with the game's logo over a soft shade, like a Steam page."""

    ASPECT = 215 / 460

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.hero: QPixmap | None = None
        self.logo: QPixmap | None = None
        self._scaled: tuple[QSize, QPixmap] | None = None
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, w: int) -> int:
        return int(w * self.ASPECT)

    def sizeHint(self) -> QSize:
        return QSize(460, 215)

    def set_art(self, hero: QPixmap | None, logo: QPixmap | None) -> None:
        self.hero, self.logo, self._scaled = hero, logo, None
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing)
        r = self.rect()
        pal = self.palette()
        if self.hero is None:
            p.fillRect(r, pal.color(QPalette.ColorRole.AlternateBase))
        else:
            if self._scaled is None or self._scaled[0] != r.size():
                sc = self.hero.scaled(r.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                      Qt.TransformationMode.SmoothTransformation)
                self._scaled = (r.size(), sc)
            sc = self._scaled[1]
            p.drawPixmap(r, sc, QRect((sc.width() - r.width()) // 2, (sc.height() - r.height()) // 2,
                                      r.width(), r.height()))
            if self.logo is not None:
                g = QLinearGradient(0, r.height() * 0.45, 0, r.height())
                g.setColorAt(0, QColor(0, 0, 0, 0))
                g.setColorAt(1, QColor(0, 0, 0, 170))
                p.fillRect(r, g)
                lw, lh = int(r.width() * 0.5), int(r.height() * 0.42)
                lg = self.logo.scaled(lw, lh, Qt.AspectRatioMode.KeepAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation)
                m = int(r.height() * 0.07)
                p.drawPixmap(m, r.height() - lg.height() - m, lg)
        p.setPen(QPen(pal.color(QPalette.ColorRole.Mid)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(r.adjusted(0, 0, -1, -1))


def heart_path(r: QRectF) -> QPainterPath:
    x, y, w, h = r.x(), r.y(), r.width(), r.height()

    def pt(px: float, py: float) -> QPointF:
        return QPointF(x + px * w, y + py * h)

    p = QPainterPath()
    p.moveTo(pt(0.5, 1.0))
    p.cubicTo(pt(0.5, 1.0), pt(0.0, 0.62), pt(0.0, 0.30))
    p.cubicTo(pt(0.0, 0.10), pt(0.14, 0.0), pt(0.28, 0.0))
    p.cubicTo(pt(0.40, 0.0), pt(0.50, 0.10), pt(0.50, 0.22))
    p.cubicTo(pt(0.50, 0.10), pt(0.60, 0.0), pt(0.72, 0.0))
    p.cubicTo(pt(0.86, 0.0), pt(1.0, 0.10), pt(1.0, 0.30))
    p.cubicTo(pt(1.0, 0.62), pt(0.5, 1.0), pt(0.5, 1.0))
    return p


class HeartDelegate(QStyledItemDelegate):
    """Filled heart = favorite; outline appears while the row is hovered (click to toggle)."""

    FAV = QColor(226, 62, 98)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.hover_row = -1

    def paint(self, painter: QPainter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = option.widget.style() if option.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, option.widget)

        fav = bool(index.data(ROLE_FAV))
        hovered = index.row() == self.hover_row
        if not (fav or hovered):
            return
        side = min(option.rect.height() * 0.46, option.rect.width() * 0.6)
        c = QRectF(option.rect).center()
        rect = QRectF(c.x() - side / 2, c.y() - side * 0.47, side, side * 0.95)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = heart_path(rect)
        if fav:
            painter.fillPath(path, self.FAV)
        else:
            selected = bool(option.state & QStyle.StateFlag.State_Selected)
            col = QColor(option.palette.color(
                QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text))
            col.setAlpha(170)
            painter.setPen(QPen(col, max(1.3, side / 11)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        painter.restore()

class DimDelegate(QStyledItemDelegate):
    """Draws the text of not-installed games dimmed.

    Done by hand instead of with Qt.ForegroundRole, because some Qt styles/versions
    (notably older Windows styles) ignore the foreground brush."""

    def paint(self, painter: QPainter, option, index) -> None:
        installed = index.sibling(index.row(), C_NAME).data(ROLE_INSTALLED)
        if installed or (option.state & QStyle.StateFlag.State_Selected):
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = option.widget
        style = widget.style() if widget else QApplication.style()
        text = opt.text
        # measure the text area while the text is still set, then let the style draw
        # everything else (background, icon, alternating rows) without the text
        rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, widget)
        opt.text = ""
        opt.features &= ~QStyleOptionViewItem.ViewItemFeature.HasDisplay
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        if not text:
            return
        m = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, opt, widget) + 1
        rect = rect.adjusted(m, 0, -m, 0)
        fg, bg = opt.palette.color(QPalette.ColorRole.Text), opt.palette.color(QPalette.ColorRole.Base)
        t = 0.45  # how far toward the background
        color = QColor(round(fg.red() * (1 - t) + bg.red() * t),
                       round(fg.green() * (1 - t) + bg.green() * t),
                       round(fg.blue() * (1 - t) + bg.blue() * t))
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(color)
        painter.drawText(rect, int(opt.displayAlignment.value),
                         opt.fontMetrics.elidedText(text, opt.textElideMode, rect.width()))
        painter.restore()

def scaled_font(factor: float = 1.0, bold: bool = False) -> QFont:
    base = QApplication.font()
    f = QFont(base)
    f.setBold(bold)
    if base.pointSizeF() > 0:
        f.setPointSizeF(base.pointSizeF() * factor)
    else:
        f.setPixelSize(max(1, round(base.pixelSize() * factor)))
    return f


class GameFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.mode = "all"
        self.mp: str | None = None
        self.needle = ""
        self.setSortRole(ROLE_SORT)
        self.setSortCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)

    def filterAcceptsRow(self, row: int, parent: QModelIndex) -> bool:
        idx = self.sourceModel().index(row, C_NAME, parent)
        if self.mode == "installed" and not idx.data(ROLE_INSTALLED):
            return False
        if self.mode == "favorites" and not idx.data(ROLE_FAV):
            return False
        if self.mode == "recent" and not idx.data(ROLE_RECENT):
            return False
        if self.mp is not None and idx.data(ROLE_MP) != self.mp:
            return False
        return not self.needle or self.needle in str(idx.data(Qt.ItemDataRole.DisplayRole)).lower()


UI_SCALE_MIN, UI_SCALE_MAX, UI_SCALE_DEFAULT = 75, 200, 125
_base_font: QFont | None = None


def clamp_scale(percent) -> int:
    try:
        return max(UI_SCALE_MIN, min(UI_SCALE_MAX, int(percent)))
    except (TypeError, ValueError):
        return UI_SCALE_DEFAULT


def apply_ui_scale(percent) -> None:
    """Scale the whole UI by resizing the application font (layouts follow the font)."""
    global _base_font
    app = QApplication.instance()
    if _base_font is None:
        _base_font = QFont(app.font())
    percent = clamp_scale(percent)
    f = QFont(_base_font)
    if _base_font.pointSizeF() > 0:
        f.setPointSizeF(_base_font.pointSizeF() * percent / 100)
    else:
        f.setPixelSize(max(1, round(_base_font.pixelSize() * percent / 100)))
    app.setFont(f)


class SettingsDialog(QDialog):
    def __init__(self, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.checks: dict[str, QCheckBox] = {}

        form = QFormLayout()
        self.name_edit = QLineEdit(settings.get("Account name", ""))
        self.name_edit.setPlaceholderText(default_account_name())
        form.addRow("Username in games:", self.name_edit)

        self.initial_scale = clamp_scale(settings.get("UI scale", UI_SCALE_DEFAULT))
        self.scale_slider = QSlider(Qt.Orientation.Horizontal)
        self.scale_slider.setRange(UI_SCALE_MIN, UI_SCALE_MAX)
        self.scale_slider.setSingleStep(5)
        self.scale_slider.setPageStep(25)
        self.scale_slider.setTickInterval(25)
        self.scale_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.scale_slider.setValue(self.initial_scale)
        self.scale_label = QLabel(f"{self.initial_scale}%")
        self.scale_label.setMinimumWidth(self.fontMetrics().horizontalAdvance("200%") + 8)
        reset = QPushButton("Reset")
        reset.clicked.connect(lambda: self.scale_slider.setValue(UI_SCALE_DEFAULT))
        scale_row = QHBoxLayout()
        scale_row.addWidget(self.scale_slider, 1)
        scale_row.addWidget(self.scale_label)
        scale_row.addWidget(reset)
        form.addRow("Interface scale:", scale_row)
        self.scale_slider.valueChanged.connect(self._preview_scale)
        for key, value in settings.data.items():
            if key.startswith("_") or not isinstance(value, bool):
                continue
            cb = QCheckBox(key)
            cb.setChecked(value)
            self.checks[key] = cb
            form.addRow("", cb)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(buttons)

    def _preview_scale(self, value: int) -> None:
        """Live preview: the whole app resizes as the slider moves."""
        self.scale_label.setText(f"{value}%")
        apply_ui_scale(value)
        if hasattr(self.parent(), "on_scale_changed"):
            self.parent().on_scale_changed()
        self.adjustSize()

    def reject(self) -> None:
        if self.scale_slider.value() != self.initial_scale:
            self.scale_slider.setValue(self.initial_scale)  # revert the preview
        super().reject()

    def values(self) -> tuple[str, dict[str, bool]]:
        return self.name_edit.text(), {k: cb.isChecked() for k, cb in self.checks.items()}


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"Bandit - Game Launcher v{VERSION}")
        self.qs = QSettings("Bandit", "BanditGameLauncher")

        self.settings = Settings()
        self.store = InstalledStore()
        self.prereqs = PrereqStore()
        self.meta = UserMeta()

        self.games: dict[str, Game] = {}
        self.manifests: dict[str, Manifest] = {}
        self.selected_id: str | None = None
        self._installed_cache: set[str] = set()
        self.health: dict[str, bool] = {}
        self.row_of: dict[str, int] = {}
        self._icon_cache: dict[tuple[str, bool], QIcon] = {}
        self._game_update_dates: dict[str, int | None] = {}
        self._game_update_errors: dict[str, str] = {}
        self._game_update_pending: set[str] = set()
        self.art = ArtworkManager(self)
        self.art.ready.connect(self.on_art_ready)

        self.worker: QThread | None = None
        self.active: tuple[str, str | None] | None = None  # (kind, game_id)
        self.queue: list[Job] = []
        self.paused: dict[str, dict] = load_paused_downloads()  # resumable downloads, by game id
        self.updates: set[str] = set()                         # installed games with a newer version on the server
        self._pause_shown = False
        # Per-game background jobs (uninstall, move, prerequisites) run beside downloads. `active` is only the
        # transfer slot: one download/setup at a time, since parallel downloads just fight for bandwidth.
        self.bg: dict[str, str] = {}
        self._tasks: set[TaskWorker] = set()

        self.proc: subprocess.Popen | None = None
        self.proc_game: Game | None = None
        self.proc_mac_app: tuple[str, str] | None = None
        self.proc_cx: tuple[CrossOver, dict] | None = None
        self.proc_cx_waiting = False
        self.proc_started = 0.0

        self._build_actions()
        self._build_menus()
        self._build_ui()
        self._wire()
        self._restore_state()
        QTimer.singleShot(0, self.startup)

    # ---- construction ------------------------------------------------- #

    def _icon(self, theme: str, fallback: QStyle.StandardPixmap) -> QIcon:
        return QIcon.fromTheme(theme, self.style().standardIcon(fallback))

    def _mk(self, text: str, slot, key=None, icon: QIcon | None = None) -> QAction:
        a = QAction(text, self)
        if icon is not None:
            a.setIcon(icon)
        if key is not None:
            a.setShortcut(QKeySequence(key))
        a.triggered.connect(lambda _checked=False, s=slot: s())
        return a

    def _build_actions(self) -> None:
        SP = QStyle.StandardPixmap
        self.act_primary = self._mk("Play", self.on_primary, "Ctrl+Return",
                                    self._icon("media-playback-start", SP.SP_MediaPlay))
        self.act_fav = QAction("Favorite", self, checkable=True)
        self.act_fav.setShortcut(QKeySequence("Ctrl+D"))
        self.act_fav.triggered.connect(self.set_favorite)
        self.act_args = self._mk("Launch Options…", self.edit_launch_options)
        self.act_steam = self._mk("Open Steam Store Page", self.open_steam_page)
        self.act_browse = self._mk("Browse File Location", self.browse_location, None,
                                   self._icon("folder-open", SP.SP_DirOpenIcon))
        self.act_move = self._mk("Move Game…", self.move_game)
        self.act_shortcut = self._mk("Create Desktop Shortcut", self.make_shortcut)
        self.act_repair = self._mk("Verify / Repair Installation", self.repair)
        self.act_game_update = self._mk("Update Game…", self.update_game)
        self.act_uninstall = self._mk("Uninstall…", self.uninstall, "Delete",
                                      self._icon("edit-delete", SP.SP_TrashIcon))
        self.act_locate = self._mk("Locate Existing Installation…", self.locate_existing_installation)
        self.act_discard = self._mk("Discard Partial Download", self.discard_download)

        self.act_refresh = self._mk("Refresh Library", self.refresh_library,
                                    QKeySequence.StandardKey.Refresh,
                                    self._icon("view-refresh", SP.SP_BrowserReload))
        self.act_disk = self._mk("Disk Usage…", self.show_disk_usage)
        self.act_random = self._mk("Pick a Random Game", self.pick_random, "Ctrl+Shift+R")
        self.act_find = self._mk("Find", self._focus_search, QKeySequence.StandardKey.Find)
        self.act_zoom_in = self._mk("Zoom In", lambda: self.zoom(+10))
        self.act_zoom_in.setShortcuts([QKeySequence(QKeySequence.StandardKey.ZoomIn), QKeySequence("Ctrl+=")])
        self.act_zoom_out = self._mk("Zoom Out", lambda: self.zoom(-10), QKeySequence.StandardKey.ZoomOut)
        self.act_zoom_reset = self._mk("Actual Size", lambda: self.zoom(0), "Ctrl+0")

        self.act_settings = self._mk("Settings…", self.open_settings)
        seq = QKeySequence(QKeySequence.StandardKey.Preferences)
        self.act_settings.setShortcut(seq if not seq.isEmpty() else QKeySequence("Ctrl+,"))
        self.act_settings.setMenuRole(QAction.MenuRole.PreferencesRole)
        self.act_quit = self._mk("Quit", self.close, QKeySequence.StandardKey.Quit)
        self.act_quit.setMenuRole(QAction.MenuRole.QuitRole)

        self.act_update = self._mk("Check for Updates…", lambda: self.check_updates(manual=True))
        self.act_locate_cx = self._mk("Locate CrossOver…", self.locate_crossover)
        self.act_windows_support = self._mk("Windows Game Support…", self.show_windows_support)
        self.act_option_alt = QAction("Use Option as Alt in Windows Games", self)
        self.act_option_alt.setCheckable(True)
        self.act_option_alt.setChecked(bool(self.settings.get("Option is Alt", True)))
        self.act_option_alt.toggled.connect(self.toggle_option_alt)
        self.act_steam_bridge = QAction("Connect Windows Games to Steam", self)
        self.act_steam_bridge.setCheckable(True)
        self.act_steam_bridge.setChecked(bool(self.settings.get("Connect to Steam", True)))
        self.act_steam_bridge.toggled.connect(self.toggle_steam_bridge)
        self.act_about = self._mk("About Bandit", self.show_about)
        self.act_about.setMenuRole(QAction.MenuRole.AboutRole)

    def _build_menus(self) -> None:
        mb = self.menuBar()
        m = mb.addMenu("&File")
        m.addAction(self.act_settings)
        if OS == "Darwin":
            m.addAction(self.act_windows_support)
            m.addAction(self.act_locate_cx)
            m.addAction(self.act_steam_bridge)
            m.addAction(self.act_option_alt)
        m.addSeparator()
        m.addAction(self.act_quit)

        m = mb.addMenu("&Library")
        m.addAction(self.act_find)
        m.addAction(self.act_refresh)
        m.addSeparator()
        m.addAction(self.act_random)
        m.addAction(self.act_disk)

        m = mb.addMenu("&View")
        m.addAction(self.act_zoom_in)
        m.addAction(self.act_zoom_out)
        m.addAction(self.act_zoom_reset)

        m = mb.addMenu("&Game")
        m.addAction(self.act_primary)
        m.addAction(self.act_fav)
        m.addAction(self.act_args)
        m.addAction(self.act_steam)
        m.addAction(self.act_locate)
        m.addAction(self.act_discard)
        m.addSeparator()
        m.addAction(self.act_game_update)
        for a in (self.act_browse, self.act_move, self.act_shortcut, self.act_repair):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_uninstall)

        m = mb.addMenu("&Help")
        m.addAction(self.act_update)
        m.addAction(self.act_about)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)

        # search / filter row
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setClearButtonEnabled(True)
        self.show_combo = QComboBox()
        for key, label in SHOW_FILTERS:
            self.show_combo.addItem(label, key)
        self.mp_combo = QComboBox()
        self.mp_combo.addItem("All Player Modes", None)
        for key, (label, _desc) in MP_LABELS.items():
            self.mp_combo.addItem(label, key)
        row.addWidget(self.search, 1)
        row.addWidget(self.show_combo)
        row.addWidget(self.mp_combo)
        outer.addLayout(row)

        # list + details
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(self.splitter, 1)

        self.model = QStandardItemModel(0, len(HEADERS), self)
        self.model.setHorizontalHeaderLabels(HEADERS)
        self.model.setHeaderData(C_FAV, Qt.Orientation.Horizontal, "Favorites", Qt.ItemDataRole.ToolTipRole)
        self.proxy = GameFilterProxy(self)
        self.proxy.setSourceModel(self.model)

        self.list = QTreeView()
        self.list.setModel(self.proxy)
        self.list.setRootIsDecorated(False)
        self.list.setUniformRowHeights(True)
        self.list.setAlternatingRowColors(True)
        self.list.setSortingEnabled(True)
        self.list.setMouseTracking(True)
        self.list.setItemDelegate(DimDelegate(self.list))
        self.heart = HeartDelegate(self.list)
        self.list.setItemDelegateForColumn(C_FAV, self.heart)
        self.list.viewport().installEventFilter(self)
        self.list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header = self.list.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(C_NAME, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(C_FAV, QHeaderView.ResizeMode.Fixed)
        for c in (C_STATUS, C_SIZE, C_MP, C_LAST, C_TIME):
            header.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.list.sortByColumn(C_NAME, Qt.SortOrder.AscendingOrder)
        self.splitter.addWidget(self.list)

        self.stack = QStackedWidget()
        empty = QLabel("Select a game from the list.")
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.setEnabled(False)
        self.stack.addWidget(empty)

        panel = QWidget()
        pl = QVBoxLayout(panel)
        self.banner = ArtBanner()
        self.banner.hide()
        pl.addWidget(self.banner)
        self.d_title = QLabel()
        self.d_title.setWordWrap(True)
        f = self.d_title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.5)
        self.d_title.setFont(f)
        pl.addWidget(self.d_title)

        self.btn_primary = QPushButton("Play")
        self.btn_primary.setDefault(True)
        self.btn_primary.setMinimumHeight(44)
        self.btn_primary.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.btn_primary.clicked.connect(self.on_primary)
        pl.addWidget(self.btn_primary)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.f_status, self.f_size, self.f_mp, self.f_platform = QLabel(), QLabel(), QLabel(), QLabel()
        self.f_location, self.f_played, self.f_last, self.f_updated, self.f_args, self.f_graphics = (
            QLabel(), QLabel(), QLabel(), QLabel(), QLabel(), QLabel())
        for lbl in (self.f_status, self.f_size, self.f_mp, self.f_platform,
                    self.f_location, self.f_played, self.f_last, self.f_updated, self.f_args,
                    self.f_graphics):
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.form = form
        for text, w in (("Status:", self.f_status), ("Size:", self.f_size), ("Multiplayer:", self.f_mp),
                        ("Version:", self.f_platform), ("Location:", self.f_location),
                        ("Play time:", self.f_played), ("Last played:", self.f_last),
                        ("Last updated on Bandit:", self.f_updated),
                        ("Launch options:", self.f_args),
                        ("CrossOver graphics backend:", self.f_graphics)):
            form.addRow(text, w)
        pl.addLayout(form)
        pl.addStretch(1)

        buttons = QHBoxLayout()
        self.btn_uninstall = QPushButton("Uninstall…")
        self.btn_uninstall.clicked.connect(self.uninstall)
        self.btn_update = QPushButton("Update…")
        self.btn_update.setToolTip("A newer version of this game is on Bandit")
        self.btn_update.clicked.connect(self.update_game)
        self.btn_update.hide()
        buttons.addStretch(1)
        buttons.addWidget(self.btn_update)
        buttons.addWidget(self.btn_uninstall)
        pl.addLayout(buttons)
        self.stack.addWidget(panel)
        self.splitter.addWidget(self.stack)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setChildrenCollapsible(False)

        # centered download panel (hidden until something is downloading)
        self.dl_panel = QWidget()
        pv = QVBoxLayout(self.dl_panel)
        pv.setContentsMargins(0, 0, 0, 0)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        pv.addWidget(line)
        ph = QHBoxLayout()
        ph.addStretch(1)
        self.dl_col = QWidget()
        grid = QGridLayout(self.dl_col)
        grid.setContentsMargins(0, 6, 0, 6)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        self.dl_pad = QWidget()               # mirrors the Cancel button so the bar stays centered
        self.dl_title = QLabel()
        self.dl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dl_bar = QProgressBar()
        self.dl_bar.setRange(0, 1000)
        self.dl_bar.setTextVisible(False)
        self.cancel_btn = QPushButton("Cancel")
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.hide()
        self.dl_btns = QWidget()
        bl = QHBoxLayout(self.dl_btns)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(6)
        bl.addWidget(self.pause_btn)
        bl.addWidget(self.cancel_btn)
        self.dl_pct = QLabel()
        self.dl_pct.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.dl_detail = QLabel()
        self.dl_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(self.dl_pad, 1, 0)
        grid.addWidget(self.dl_title, 0, 1)
        grid.addWidget(self.dl_bar, 1, 1)
        grid.addWidget(self.dl_btns, 1, 2)
        grid.addWidget(self.dl_pct, 2, 1)
        grid.addWidget(self.dl_detail, 3, 1)
        grid.setColumnStretch(1, 1)
        ph.addWidget(self.dl_col, 4)
        ph.addStretch(1)
        pv.addLayout(ph)
        self.dl_panel.hide()
        outer.addWidget(self.dl_panel)

        # status bar
        sb = self.statusBar()
        self.count_label = QLabel()
        self.count_label.setMinimumWidth(190)
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(200)
        self.progress.setRange(0, 1000)
        self.progress.hide()
        sb.addPermanentWidget(self.progress)
        sb.addPermanentWidget(self.count_label)

    def _wire(self) -> None:
        self.search.textChanged.connect(self._on_search)
        self.show_combo.currentIndexChanged.connect(self._on_filters)
        self.mp_combo.currentIndexChanged.connect(self._on_filters)
        self.list.selectionModel().currentRowChanged.connect(self._on_current_changed)
        self.list.customContextMenuRequested.connect(self._on_context_menu)
        self.list.activated.connect(self._on_activated)
        self.list.clicked.connect(self._on_clicked)
        self.list.entered.connect(self._on_entered)
        self.cancel_btn.clicked.connect(self.cancel_active)
        self.pause_btn.clicked.connect(self.pause_active)

        self.proc_timer = QTimer(self, interval=1000)
        self.proc_timer.timeout.connect(self._poll_process)
        self.proc_timer.start()

    def _restore_state(self) -> None:
        k = clamp_scale(self.settings.get("UI scale", UI_SCALE_DEFAULT)) / 100
        avail = self.screen().availableGeometry()
        self.resize(min(int(980 * k), avail.width() - 40), min(int(620 * k), avail.height() - 80))
        geo = self.qs.value("geometry")
        if geo:
            self.restoreGeometry(geo)
        split = self.qs.value("splitter")
        if split:
            self.splitter.restoreState(split)
        else:  # first run: favour the list, the details panel needs less room
            self.splitter.setSizes([int(self.width() * 0.68), int(self.width() * 0.32)])
        hdr = self.qs.value("header")
        if hdr:
            self.list.header().restoreState(hdr)
        show = self.qs.value("show_filter", "all")
        i = self.show_combo.findData(show)
        if i >= 0:
            self.show_combo.setCurrentIndex(i)
        self.on_scale_changed()

    # ---- helpers ------------------------------------------------------ #

    def run_task(self, fn, callback) -> TaskWorker:
        w = TaskWorker(fn, self)
        self._tasks.add(w)

        def finished(result, err) -> None:
            self._tasks.discard(w)
            callback(result, err)
            w.deleteLater()

        w.done.connect(finished)
        w.start()
        return w

    def set_status(self, text: str) -> None:
        self.statusBar().showMessage(text.replace("\n", "  —  "))

    def _show_progress(self, visible: bool, busy: bool = False) -> None:
        self.progress.setVisible(visible)
        self.progress.setRange(0, 0 if busy else 1000)
        if not busy:
            self.progress.setValue(0)

    def selected_game(self) -> Game | None:
        return self.games.get(self.selected_id) if self.selected_id else None

    def is_installed(self, game: Game) -> bool:
        return game.id in self._installed_cache

    def _focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def _alert(self) -> None:
        if not self.isActiveWindow():
            QApplication.alert(self)

    # ---- startup ------------------------------------------------------ #

    def startup(self) -> None:
        self.ensure_account_name()
        self.show_telemetry_notice()
        self.reload_library()
        self.refresh_library()
        if self.settings.get("Check for updates on startup", True):
            self.check_updates(manual=False)

    def refresh_library(self) -> None:
        self.set_status("Syncing library…")
        self._show_progress(True, busy=True)
        self.act_refresh.setEnabled(False)
        self.run_task(sync_library, self._on_synced)

    def _on_synced(self, _result, err) -> None:
        self.act_refresh.setEnabled(True)
        if self.active is None:
            self._show_progress(False)
        if err:
            if not self.games:
                QMessageBox.critical(
                    self, "Can't reach the server",
                    f"Bandit couldn't download the game list and has no cached copy.\n\n{err}")
            self.set_status("Offline — showing the cached library.")
            return
        self.set_status("Library is up to date.")
        self.reload_library()
        if self.settings.get("Check for game updates", True):
            self.check_game_updates()

    @staticmethod
    def _fetch_latest_tag() -> str:
        r = requests.get(GITHUB_LATEST, timeout=10)
        r.raise_for_status()
        return r.json()["tag_name"]

    def check_updates(self, manual: bool) -> None:
        def done(tag, err) -> None:
            if err or not tag:
                if manual:
                    QMessageBox.warning(self, "Check for Updates", "Couldn't reach GitHub to check for updates.")
                return
            if version_tuple(tag) > version_tuple(VERSION):
                if QMessageBox.question(
                    self, "Update available",
                    f"Version {tag} is available (you have {VERSION}).\n\nOpen the download page?",
                ) == QMessageBox.StandardButton.Yes:
                    webbrowser.open(RELEASES_PAGE, new=2)
            elif manual:
                QMessageBox.information(self, "Check for Updates", f"Bandit {VERSION} is up to date.")

        self.run_task(self._fetch_latest_tag, done)

    def show_about(self) -> None:
        QMessageBox.about(
            self, "About Bandit",
            f"<b>Bandit Game Launcher</b><br>Version {VERSION}<br><br>"
            "Built with PyQt6 by FelixBand.")

    def ensure_account_name(self) -> None:
        name = (self.settings.get("Account name") or "").strip()
        if not name:
            text, ok = QInputDialog.getText(
                self, "Create Username",
                "Enter a username to use in games.\nYou can change it later in Settings.")
            name = text.strip() if ok else ""
        self.set_account_name(name)

    def set_account_name(self, name: str) -> None:
        name = name.strip() or default_account_name()
        self.settings.set("Account name", name)
        write_account_name_files(name)

    def show_telemetry_notice(self) -> None:
        if not self.settings.get("_first_launch", False):
            return
        QMessageBox.information(
            self, "Telemetry Notice",
            "Bandit collects anonymized telemetry data including:\n"
            "• Your PC username\n• Your IP address\n• Which games you download\n\n"
            "This helps me understand usage patterns.\n\n"
            "You can turn this off anytime in Settings.")
        self.settings.set("_first_launch", False)

    # ---- library / model --------------------------------------------- #

    def reload_library(self) -> None:
        self.manifests = {OS: Manifest(OS)}
        if HAS_WINDOWS_LAYER:
            self.manifests["Windows"] = Manifest("Windows")
        self.games = load_catalog()
        self._installed_cache = self.store.installed_ids()
        self.compute_health()

        self.model.removeRows(0, self.model.rowCount())
        self._icon_cache.clear()
        self.row_of = {}
        for g in sorted(self.games.values(), key=lambda g: g.name.lower()):
            items = []
            for c in range(len(HEADERS)):
                it = QStandardItem()
                it.setEditable(False)
                if c in (C_SIZE, C_TIME):
                    it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if c == C_FAV:
                    it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                items.append(it)
            items[C_NAME].setData(g.id, ROLE_ID)
            self.row_of[g.id] = self.model.rowCount()
            self.model.appendRow(items)
        self.update_rows()
        self._reselect()

    def compute_health(self) -> None:
        self.health = {}
        for gid in self._installed_cache:
            section, path = self.store.find(gid)
            m = self.manifests.get(section or "")
            exe = m.executables.get(gid) if m else None
            self.health[gid] = True if not (path and exe) else \
                os.path.exists(os.path.normpath(os.path.join(path, exe)))

    def state_for(self, game: Game) -> str:
        a = self.active
        if a and a[1] == game.id:
            return "downloading" if a[0] == "install" else "working"
        if game.id in self.bg:
            return "working"
        if self.proc is not None and self.proc_game and self.proc_game.id == game.id:
            return "running"
        if any(j.game.id == game.id for j in self.queue):
            return "queued"
        if game.id in self.paused:
            return "paused"
        return "installed" if self.is_installed(game) else "available"

    BG_LABELS = {"uninstall": "Uninstalling…", "move": "Moving…", "prereq": "Installing prerequisites…"}

    def status_text(self, game: Game) -> str:
        st = self.state_for(game)
        if st == "running":
            return "Running"
        if st == "downloading":
            return "Installing…"
        if st == "working":
            return self.BG_LABELS.get(self.bg.get(game.id, ""), "Working…")
        if st == "queued":
            pos = next(i for i, j in enumerate(self.queue) if j.game.id == game.id) + 1
            return f"Queued ({pos})"
        if st == "paused":
            p = self.paused.get(game.id, {})
            total = p.get("total") or 0
            return f"Paused ({int(100 * p.get('done', 0) / total)}%)" if total else "Paused"
        if st == "installed":
            if not self.health.get(game.id, True):
                return "Needs repair"
            return "Update available" if game.id in self.updates else "Installed"
        return ""

    def icon_for(self, game: Game, installed: bool) -> QIcon:
        key = (game.id, installed)
        icon = self._icon_cache.get(key)
        if icon is None:
            pm = None
            if game.steam_appid:
                src = self.art.get(game.steam_appid, "header")
                if src is not None:
                    pm = square_icon_pixmap(src)
            if pm is None:
                pm = letter_pixmap(game.name)
            if not installed:
                pm = dimmed(pm)
            icon = self._icon_cache[key] = QIcon(pm)
        return icon

    def on_art_ready(self, appid: str, kind: str) -> None:
        if kind == "header":
            for g in self.games.values():
                if g.steam_appid == appid and g.id in self.row_of:
                    self._icon_cache.pop((g.id, True), None)
                    self._icon_cache.pop((g.id, False), None)
                    self.model.item(self.row_of[g.id], C_NAME).setIcon(self.icon_for(g, self.is_installed(g)))
        sel = self.selected_game()
        if sel and sel.steam_appid == appid:
            self.refresh_selection()

    def open_steam_page(self) -> None:
        g = self.selected_game()
        if g and g.steam_appid:
            webbrowser.open(f"https://store.steampowered.com/app/{g.steam_appid}")

    def eventFilter(self, obj, event) -> bool:
        if obj is self.list.viewport() and event.type() == QEvent.Type.Leave:
            self.heart.hover_row = -1
            self.list.viewport().update()
        return super().eventFilter(obj, event)

    def _on_entered(self, idx: QModelIndex) -> None:
        self.heart.hover_row = idx.row()
        self.list.viewport().update()

    def _on_clicked(self, idx: QModelIndex) -> None:
        if idx.column() == C_FAV:
            gid = idx.sibling(idx.row(), C_NAME).data(ROLE_ID)
            self._set_fav(gid, gid not in self.meta.favorites)

    def dim_brush(self) -> QBrush:
        """Text colour blended toward the background, so it adapts to light and dark themes."""
        pal = QApplication.palette()
        fg, bg = pal.color(QPalette.ColorRole.Text), pal.color(QPalette.ColorRole.Base)
        t = 0.45  # how far toward the background
        return QBrush(QColor(
            round(fg.red() * (1 - t) + bg.red() * t),
            round(fg.green() * (1 - t) + bg.green() * t),
            round(fg.blue() * (1 - t) + bg.blue() * t)))

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "row_of"):
            self._icon_cache.clear()
            self.update_rows()  # re-tint after a light/dark switch
        super().changeEvent(event)

    def update_rows(self) -> None:
        dim = self.dim_brush()
        for g in self.games.values():
            row = self.row_of.get(g.id)
            if row is None:
                continue
            it = [self.model.item(row, c) for c in range(len(HEADERS))]
            fav = g.id in self.meta.favorites
            last = self.meta.last_played.get(g.id, 0)
            secs = self.meta.playtime.get(g.id, 0)
            status = self.status_text(g)

            it[C_FAV].setData(fav, ROLE_FAV)
            it[C_FAV].setData(0 if fav else 1, ROLE_SORT)
            it[C_FAV].setToolTip("Remove from favorites" if fav else "Add to favorites")
            it[C_NAME].setIcon(self.icon_for(g, self.is_installed(g)))
            it[C_NAME].setText(g.name)
            it[C_NAME].setData(g.name.lower(), ROLE_SORT)
            it[C_NAME].setData(self.is_installed(g), ROLE_INSTALLED)
            it[C_NAME].setData(fav, ROLE_FAV)
            it[C_NAME].setData(bool(last), ROLE_RECENT)
            it[C_NAME].setData(g.mp, ROLE_MP)
            it[C_STATUS].setText(status)
            it[C_STATUS].setData(status, ROLE_SORT)
            it[C_SIZE].setText(format_size(g.size) if g.size is not None else "—")
            it[C_SIZE].setData(g.size if g.size is not None else -1, ROLE_SORT)
            it[C_MP].setText(MP_LABELS.get(g.mp, MP_LABELS["0"])[0])
            it[C_MP].setData(int(g.mp), ROLE_SORT)
            it[C_LAST].setText(format_when(last) if last else "—")
            it[C_LAST].setData(last, ROLE_SORT)
            it[C_TIME].setText(format_playtime(secs))
            it[C_TIME].setData(secs, ROLE_SORT)
            # Not-installed games are dimmed (selection colours still win when selected).
            for item in it:
                if self.is_installed(g):
                    item.setData(None, Qt.ItemDataRole.ForegroundRole)  # back to the theme's text colour
                else:
                    item.setForeground(dim)
        self.proxy.invalidateFilter()
        self.count_label.setText(f"{len(self.games)} games · {len(self._installed_cache)} installed")
        self.refresh_selection()

    def refresh_installed(self) -> None:
        self._installed_cache = self.store.installed_ids()
        self.compute_health()
        self.update_rows()

    def _reselect(self) -> None:
        if self.selected_id:
            for r in range(self.proxy.rowCount()):
                idx = self.proxy.index(r, C_NAME)
                if idx.data(ROLE_ID) == self.selected_id:
                    self.list.setCurrentIndex(idx)
                    return
        self.selected_id = None
        self.list.clearSelection()
        self.list.setCurrentIndex(QModelIndex())
        self.refresh_selection()

    def _on_search(self, text: str) -> None:
        self.proxy.needle = text.strip().lower()
        self.proxy.invalidateFilter()
        self._reselect()

    def _on_filters(self) -> None:
        self.proxy.mode = self.show_combo.currentData()
        self.proxy.mp = self.mp_combo.currentData()
        self.proxy.invalidateFilter()
        self._reselect()

    def _on_current_changed(self, current: QModelIndex, _prev: QModelIndex) -> None:
        if current.isValid():
            self.selected_id = current.sibling(current.row(), C_NAME).data(ROLE_ID)
            self.refresh_selection()

    def _on_activated(self, idx: QModelIndex) -> None:
        game = self.games.get(idx.sibling(idx.row(), C_NAME).data(ROLE_ID))
        if game and self.state_for(game) == "installed":
            self.play(game)

    def pick_random(self) -> None:
        n = self.proxy.rowCount()
        if not n:
            QMessageBox.information(self, "Random Game", "No games to pick from with the current filters.")
            return
        idx = self.proxy.index(random.randrange(n), C_NAME)
        self.list.setCurrentIndex(idx)
        self.list.scrollTo(idx)

    # ---- selection: details panel + action states --------------------- #

    def refresh_selection(self) -> None:
        game = self.selected_game()
        busy = self.active is not None
        if not game:
            self.stack.setCurrentIndex(0)
            for a in (self.act_primary, self.act_fav, self.act_args, self.act_steam, self.act_browse, self.act_move,
                      self.act_shortcut, self.act_repair, self.act_uninstall, self.act_locate, self.act_discard,
                      self.act_game_update):
                a.setEnabled(False)
            self.act_primary.setText("Play")
            return

        st = self.state_for(game)
        installed = self.is_installed(game)
        label, desc = MP_LABELS.get(game.mp, MP_LABELS["0"])
        section, path = self.store.find(game.id) if installed else (None, None)
        secs = self.meta.playtime.get(game.id, 0)
        last = self.meta.last_played.get(game.id, 0)
        args = self.meta.launch_args.get(game.id, "")
        graphics_backend = self.meta.graphics_backend.get(game.id, "")

        self.stack.setCurrentIndex(1)
        self.d_title.setText(game.name)
        self.f_status.setText(self.status_text(game) or "Not installed")
        self.f_size.setText(format_size(game.size))
        self.f_mp.setText(f"{label} — {desc}")
        if HAS_WINDOWS_LAYER:
            if OS in game.sources:
                self.f_platform.setText(f"Native {NATIVE_NAME}" + (" (Windows build also available)"
                                                                   if "Windows" in game.sources else ""))
            else:
                self.f_platform.setText(f"Windows (runs through {COMPAT_LAYER})")
        self.form.setRowVisible(self.f_platform, HAS_WINDOWS_LAYER)
        self.f_location.setText(path or "—")
        self.f_played.setText(format_playtime(secs))
        self.f_last.setText(format_when(last) if last else "Never")
        self.f_updated.setText(self._game_update_text(game))
        self.f_args.setText(args or "—")
        self.f_graphics.setText(graphics_backend or "Default")
        self.form.setRowVisible(self.f_location, installed)
        self.form.setRowVisible(self.f_graphics, OS == "Darwin")

        text, enabled = {
            "downloading": ("Cancel Download", True),
            "working": ("Working…", False),
            "running": ("Quit Game", True),
            "installed": ("▶ Play", True),
            "queued": ("Remove from Queue", True),
            "paused": ("Resume Download", True),
            "available": ("Add to Queue" if busy else "⇩ Install", True),
        }[st]
        self.act_primary.setText(text)
        self.act_primary.setEnabled(enabled)
        self.btn_primary.setText(text)
        self.btn_primary.setEnabled(enabled)

        idle_installed = st == "installed"  # a download of some OTHER game doesn't get in the way
        self.act_uninstall.setEnabled(idle_installed)
        self.btn_uninstall.setEnabled(idle_installed)
        self.btn_uninstall.setVisible(installed)
        self.act_locate.setEnabled(st == "available")
        self.act_discard.setEnabled(st == "paused")
        self.act_repair.setEnabled(idle_installed)
        self.act_game_update.setEnabled(idle_installed and game.id in self.updates)
        self.btn_update.setVisible(idle_installed and game.id in self.updates)
        self.act_move.setEnabled(idle_installed)
        self.act_browse.setEnabled(installed)
        self.act_shortcut.setEnabled(installed)
        self.act_args.setEnabled(True)
        self.act_fav.setEnabled(True)
        fav = game.id in self.meta.favorites
        self.act_fav.setChecked(fav)

        appid = game.steam_appid
        self.act_steam.setEnabled(bool(appid))
        self.banner.setVisible(bool(appid))
        if appid:
            hero = self.art.get(appid, "hero") or self.art.get(appid, "header")
            self.banner.set_art(hero, self.art.get(appid, "logo"))

    def _game_update_text(self, game: Game) -> str:
        self.f_updated.setToolTip("")
        if game.id in self._game_update_dates:
            timestamp = self._game_update_dates[game.id]
            if not timestamp:
                return "Unavailable"
            return format_when(timestamp) + ("  ·  newer than your copy" if game.id in self.updates else "")
        if game.id in self._game_update_errors:
            self.f_updated.setToolTip(self._game_update_errors[game.id])
            return "Could not check"

        if game.id not in self._game_update_pending:
            self._game_update_pending.add(game.id)
            self.run_task(
                lambda: game_last_updated(game),
                lambda timestamp, error, gid=game.id: self._on_game_update_checked(gid, timestamp, error),
            )
        return "Checking…"

    def _on_game_update_checked(self, game_id: str, timestamp: int | None, error: Exception | None) -> None:
        self._game_update_pending.discard(game_id)
        if error:
            self._game_update_errors[game_id] = str(error)
            game = self.games.get(game_id)
            if game:
                self.set_status(f"Couldn't check the Bandit update date for {game.name}: {error}")
        else:
            self._game_update_dates[game_id] = timestamp
        if self.selected_id == game_id:
            self.refresh_selection()

    def _on_context_menu(self, pos) -> None:
        idx = self.list.indexAt(pos)
        if not idx.isValid():
            return
        self.list.setCurrentIndex(idx)
        menu = QMenu(self)
        menu.addAction(self.act_primary)
        menu.addAction(self.act_fav)
        menu.addAction(self.act_args)
        menu.addSeparator()
        menu.addAction(self.act_locate)
        if self.state_for(self.selected_game()) == "paused":
            menu.addAction(self.act_discard)
        if self.is_installed(self.selected_game()):
            menu.addSeparator()
            if self.selected_game() and self.selected_game().id in self.updates:
                menu.addAction(self.act_game_update)
            for a in (self.act_browse, self.act_move, self.act_shortcut, self.act_repair):
                menu.addAction(a)
            menu.addSeparator()
            menu.addAction(self.act_uninstall)
        menu.exec(self.list.viewport().mapToGlobal(pos))

    # ---- favorites / launch options ---------------------------------- #

    def set_favorite(self, on: bool) -> None:
        if self.selected_id:
            self._set_fav(self.selected_id, on)

    def _set_fav(self, game_id: str, on: bool) -> None:
        (self.meta.favorites.add if on else self.meta.favorites.discard)(game_id)
        self.meta.save()
        self.update_rows()
        if self.proxy.mode == "favorites":
            self._reselect()

    def edit_launch_options(self) -> None:
        game = self.selected_game()
        if not game:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Launch Options — {game.name}")
        args_edit = QLineEdit(self.meta.launch_args.get(game.id, ""))
        form = QFormLayout()
        form.addRow("Command-line arguments:", args_edit)
        if OS == "Darwin":
            backend_combo = QComboBox()
            backend_combo.addItem("Default", "")
            for backend_option in ("d3dmetal", "dxvk", "dxmt", "wined3d"):
                backend_combo.addItem(backend_option, backend_option)
            backend_combo.addItem("Other…", None)
            backend_other = QLineEdit()
            backend_other.setPlaceholderText("Enter a graphics backend")
            saved_backend = self.meta.graphics_backend.get(game.id, "")
            saved_index = backend_combo.findData(saved_backend)
            if saved_index < 0:
                saved_index = backend_combo.findData(None)
                backend_other.setText(saved_backend)
            backend_combo.setCurrentIndex(saved_index)
            winemsync_check = QCheckBox("Enabled")
            winemsync_check.setChecked(self.meta.winemsync.get(game.id, True))
            mtl_hud_check = QCheckBox("Enabled")
            mtl_hud_check.setChecked(self.meta.mtl_hud_enabled.get(game.id, False))
            form.addRow("CrossOver graphics backend:", backend_combo)
            form.addRow("", backend_other)
            form.addRow("MSync:", winemsync_check)
            form.addRow("Metal HUD (Peformance overlay):", mtl_hud_check)
            handoff_check = None
            if game.steam_appid:
                handoff_check = QCheckBox("Enabled")
                handoff_check.setChecked(self.meta.steam_handoff.get(game.id, False))
                # form.addRow("Launch Steam's own copy:", handoff_check)
            form.setRowVisible(backend_other, backend_combo.currentData() is None)
            backend_combo.currentIndexChanged.connect(
                lambda _index: form.setRowVisible(backend_other, backend_combo.currentData() is None))
            note = QLabel("These options apply to Windows games launched through CrossOver on macOS.")
        elif OS == "Linux":
            proton_wined3d_check = QCheckBox("Enabled")
            proton_wined3d_check.setChecked(self.meta.proton_use_wined3d.get(game.id, False))
            form.addRow("Use WineD3D:", proton_wined3d_check)
            note = QLabel("Use WineD3D if you're using an older graphics card that doesn't support DXVK/vkd3d.")
        else:
            note = None
        if note:
            note.setWordWrap(True)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addLayout(form)
        if note:
            layout.addWidget(note)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        args = args_edit.text().strip()
        if args:
            self.meta.launch_args[game.id] = args
        else:
            self.meta.launch_args.pop(game.id, None)
        if OS == "Darwin":
            backend_option = backend_combo.currentData()
            backend = backend_other.text().strip() if backend_option is None else backend_option
            if backend:
                self.meta.graphics_backend[game.id] = backend
            else:
                self.meta.graphics_backend.pop(game.id, None)
            self.meta.winemsync[game.id] = winemsync_check.isChecked()
            self.meta.mtl_hud_enabled[game.id] = mtl_hud_check.isChecked()
            if handoff_check is not None:
                self.meta.steam_handoff[game.id] = handoff_check.isChecked()
        elif OS == "Linux":
            self.meta.proton_use_wined3d[game.id] = proton_wined3d_check.isChecked()
        self.meta.save()
        self.refresh_selection()

    # ---- primary action ---------------------------------------------- #

    def on_primary(self) -> None:
        game = self.selected_game()
        if not game:
            return
        st = self.state_for(game)
        if st == "downloading":
            self.cancel_active()
        elif st == "running":
            self.quit_game()
        elif st == "installed":
            self.play(game)
        elif st == "queued":
            self.queue = [j for j in self.queue if j.game.id != game.id]
            self.set_status(f"Removed {game.name} from the queue.")
            self.update_rows()
        elif st == "paused":
            self.resume_download(game)
        elif st == "available":
            self.request_install(game)

    def _on_chunked(self, ok: bool) -> None:
        if ok and isinstance(self.worker, DownloadWorker):
            self._pause_shown = True
            self.pause_btn.show()
            self._sync_dl_pad()

    def pause_active(self) -> None:
        w = self.worker
        if isinstance(w, DownloadWorker) and w.chunked:
            w.pause()
            self.pause_btn.setEnabled(False)
            self.dl_detail.setText("Pausing…")

    def resume_download(self, game: Game) -> None:
        st = self.paused.pop(game.id, None)
        if not st:
            return
        self.queue.insert(0, Job(game, st["source"], st["dest"], st.get("folder"), bool(st.get("preexisting")),
                                 bool(st.get("repair")), resume=st, update=bool(st.get("is_update"))))
        self.update_rows()
        self._pump()

    def discard_download(self) -> None:
        game = self.selected_game()
        st = self.paused.get(game.id) if game else None
        if not game or not st:
            return
        if QMessageBox.question(
            self, "Discard Partial Download",
            f"Delete what has been downloaded of {game.name} so far?",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.paused.pop(game.id, None)
        try:
            os.remove(download_state_path(game.id))
        except OSError:
            pass
        if st.get("folder") and not st.get("preexisting"):
            shutil.rmtree(os.path.join(st["dest"], st["folder"]), ignore_errors=True)
        self.set_status("Partial download discarded.")
        self.update_rows()

    def cancel_active(self) -> None:
        if isinstance(self.worker, DownloadWorker):
            self.worker.cancel()
            self.cancel_btn.setEnabled(False)
            self.dl_detail.setText("Cancelling…")

    # ---- centered download panel -------------------------------------- #

    def dl_show(self, name: str) -> None:
        self.dl_title.setText(f"Downloading — {name}")
        self.dl_bar.setRange(0, 1000)
        self.dl_bar.setValue(0)
        self.dl_pct.setText("0.0%")
        self.dl_detail.setText("Starting…")
        self._pause_shown = False
        self.pause_btn.hide()
        self.pause_btn.setText("Pause")
        self.pause_btn.setEnabled(True)
        self._sync_dl_pad()
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.show()
        self.dl_panel.show()

    def dl_busy(self, title: str, name: str) -> None:
        self.dl_title.setText(f"{title} — {name}")
        self.dl_bar.setRange(0, 0)
        self.dl_pct.setText("")
        self.dl_detail.setText("")
        self.cancel_btn.hide()
        self._pause_shown = False
        self.pause_btn.hide()
        self._sync_dl_pad()
        self.dl_panel.show()

    def _sync_dl_pad(self) -> None:
        w = self.cancel_btn.sizeHint().width()
        if self._pause_shown:
            w += self.pause_btn.sizeHint().width() + 6
        self.dl_pad.setFixedWidth(w)

    def dl_hide(self) -> None:
        self.dl_panel.hide()
        self.dl_bar.setRange(0, 1000)
        self.dl_bar.setValue(0)

    # ---- install queue ------------------------------------------------ #

    def request_install(self, game: Game, repair: bool = False, update: bool = False) -> None:
        """Ask the questions (version, location, space) now, then queue the download."""
        st = self.state_for(game)
        if st == "paused":
            self.resume_download(game)
            return
        if st in ("downloading", "queued", "working"):
            return

        if repair:
            source, dest = self.store.find(game.id)
            if not source or not dest:
                QMessageBox.critical(self, "Repair", "Could not find installation information.")
                return
        else:
            source = OS
            if HAS_WINDOWS_LAYER:
                if OS in game.sources and "Windows" in game.sources:
                    box = QMessageBox(self)
                    box.setWindowTitle("Which version?")
                    box.setText(f"This game has a {NATIVE_NAME} and a Windows version. "
                                "Which would you like to install?")
                    native = box.addButton(f"Native {NATIVE_NAME} (recommended)", QMessageBox.ButtonRole.AcceptRole)
                    win = box.addButton(f"Windows (needs {COMPAT_LAYER})", QMessageBox.ButtonRole.AcceptRole)
                    box.addButton(QMessageBox.StandardButton.Cancel)
                    box.exec()
                    clicked = box.clickedButton()
                    if clicked is win:
                        source = "Windows"
                    elif clicked is not native:
                        return
                elif "Windows" in game.sources:
                    source = "Windows"

            # macOS keeps native .app games in /Applications; Windows builds go beside Bandit's data
            dest = base_dest = WIN_GAMES_FOLDER if (OS == "Darwin" and source == "Windows") else GAMES_FOLDER
            if self.settings.get("Ask where to install games to", False):
                dest = QFileDialog.getExistingDirectory(self, "Choose install folder", base_dest)
                if not dest:
                    return
            os.makedirs(dest, exist_ok=True)

            if game.size is not None:
                free = shutil.disk_usage(dest).free
                if free < game.size and QMessageBox.question(
                    self, "Not enough space",
                    f"This game needs {format_size(game.size)} but only {format_size(free)} is free.\n"
                    "Continue anyway?",
                ) != QMessageBox.StandardButton.Yes:
                    return

        manifest = self.manifests.get(source)
        folder = manifest.first_folder(game.id) if manifest else None
        preexisting = repair or (bool(folder) and os.path.exists(os.path.join(dest, folder)))
        self.queue.append(Job(game, source, dest, folder, preexisting, repair, update=update))
        self.update_rows()
        self._pump()

    def _pump(self) -> None:
        if self.active is None and self.queue:
            self._start_job(self.queue.pop(0))
        else:
            self.update_rows()

    def _start_job(self, job: Job) -> None:
        game = job.game
        if not job.resume:
            send_telemetry(self.settings, "download_started", game)
        meta = {"game_id": game.id, "source": job.source, "dest": job.dest, "folder": job.folder,
                "preexisting": job.preexisting, "repair": job.repair, "is_update": job.update}
        w = DownloadWorker(f"{BASE_URL}/{job.source}/{game.id}.tar.gz", job.dest, game.name, parent=self,
                           chunk_base=f"{BASE_URL}/{job.source}/{game.id}", resume=job.resume, chunk_meta=meta,
                           update_from=load_install_files(game.id) if job.update and not job.resume else None)
        w.mode_known.connect(self._on_chunked)
        w.result.connect(lambda ok, msg, j=job: self._on_install_done(j, ok, msg))
        self._start_download(w, ("install", game.id))

    def _start_download(self, w: DownloadWorker, active: tuple[str, str | None]) -> None:
        self.worker, self.active = w, active
        w.progress.connect(self._on_progress)
        self.set_status("")
        self.dl_show(w.label)
        w.start()
        self.update_rows()

    def _on_progress(self, frac: float, text: str) -> None:
        lines = text.split("\n")
        if len(lines) > 1:  # known size: percentage + "speed • time left"
            self.dl_bar.setRange(0, 1000)
            self.dl_bar.setValue(int(frac * 1000))
            self.dl_pct.setText(f"{frac * 100:.1f}%")
            self.dl_detail.setText(lines[1])
        else:  # unknown size: busy bar + bytes so far
            self.dl_bar.setRange(0, 0)
            self.dl_pct.setText("")
            self.dl_detail.setText(text.split(": ", 1)[-1])

    def _finish_download(self) -> None:
        w = self.worker
        self.worker, self.active = None, None
        self.dl_hide()
        if w:
            w.wait(2000)
            w.deleteLater()

    def _on_install_done(self, job: Job, ok: bool, msg: str) -> None:
        game = job.game
        w = self.worker
        state = w.state if isinstance(w, DownloadWorker) else None
        self._finish_download()
        if ok:
            self.paused.pop(game.id, None)
            self.store.add(job.source, game.id, job.dest)
            if isinstance(w, DownloadWorker) and w.stamp:
                save_install_record(game.id, w.stamp, w.manifest_sha, w.new_files)
            self.updates.discard(game.id)
            verb = "updated" if job.update else "repaired" if job.repair else "installed"
            self.set_status(f"{game.name} {verb}.")
            send_telemetry(self.settings, "game_installed", game)
            self._alert()
        elif state and msg != "cancelled":   # a chunked download keeps its progress
            self.paused[game.id] = state
            if msg == "paused":
                self.set_status(f"Paused {game.name}.")
            else:
                self.set_status("Download interrupted.")
                QMessageBox.warning(
                    self, "Download interrupted",
                    f"{game.name} didn't finish downloading:\n{msg}\n\n"
                    "Bandit kept what it had. Press Resume Download to carry on.")
        else:
            self.paused.pop(game.id, None)
            try:
                os.remove(download_state_path(game.id))
            except OSError:
                pass
            if job.folder and not job.preexisting:  # drop the half-extracted folder
                shutil.rmtree(os.path.join(job.dest, job.folder), ignore_errors=True)
            self.set_status("Download cancelled." if msg == "cancelled" else "Download failed.")
            if msg != "cancelled":
                QMessageBox.warning(self, "Download failed", f"Failed to install {game.name}:\n{msg}")
        self.refresh_installed()
        self._pump()

    def update_game(self) -> None:
        game = self.selected_game()
        if not game or game.id not in self.updates or self.state_for(game) != "installed":
            return
        files = load_install_files(game.id)
        how = ("Bandit will download only the files that changed." if files
               else "Bandit can't tell which files changed in this copy, so it will download the whole game again.")
        if QMessageBox.question(
            self, "Update Game",
            f"A newer version of {game.name} is available on Bandit.\n\n{how}\n\n"
            "Files you added or changed yourself are left alone unless the update replaces them.\n\nUpdate now?",
        ) == QMessageBox.StandardButton.Yes:
            self.request_install(game, repair=True, update=True)

    def check_game_updates(self) -> None:
        """Compare the server's date for each installed game with the version this computer has."""
        todo = []
        for g in self.games.values():
            if self.is_installed(g):
                section = self.store.find(g.id)[0]
                if section:
                    todo.append((g.id, section))
        if not todo:
            return

        def work() -> dict:
            out = {}
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures = [(gid, pool.submit(peek_remote, section, gid)) for gid, section in todo]
                for gid, fut in futures:
                    try:
                        stamp = fut.result()
                    except Exception:  # noqa: BLE001 - an unreachable game just isn't checked
                        continue
                    if stamp:
                        out[gid] = stamp
            return out

        self.run_task(work, self._on_game_updates_checked)

    def _on_game_updates_checked(self, stamps, err) -> None:
        if err or not stamps:
            return
        for gid, stamp in stamps.items():
            rec = load_install_record(gid)
            if rec is None:                      # a copy from before Bandit kept records: call it current
                save_install_record(gid, stamp, None, None)
                self.updates.discard(gid)
            elif stamp > rec["stamp"]:
                self.updates.add(gid)
            else:
                self.updates.discard(gid)
        if self.updates:
            n = len(self.updates)
            self.set_status(f"Updates are available for {n} game{'s' if n != 1 else ''}.")
        self.update_rows()

    def repair(self) -> None:
        game = self.selected_game()
        if not game or not self.is_installed(game):
            return
        if QMessageBox.question(
            self, "Verify / Repair",
            f"Bandit will re-download {game.name} over the existing files to fix anything missing "
            f"or damaged ({format_size(game.size)}).\n\nContinue?",
        ) == QMessageBox.StandardButton.Yes:
            self.request_install(game, repair=True)

    # ---- play --------------------------------------------------------- #

    def play(self, game: Game) -> None:
        if self.proc is not None:
            QMessageBox.information(self, "Game already running", "Quit the running game before launching another.")
            return
        section, install_path = self.store.find(game.id)
        manifest = self.manifests.get(section or "")
        exe_rel = manifest.executables.get(game.id) if manifest else None
        if not section or not install_path or not exe_rel:
            QMessageBox.critical(self, "Error", "Unable to locate the installed game.")
            return
        game_path = os.path.normpath(os.path.join(install_path, exe_rel))

        reqs = resolve_prereqs(manifest.prereqs.get(game.id), OS)
        if OS == "Windows":
            reqs = [r for r in reqs if r.get("type") != "native"]
            if reqs and not self.prereqs.done(prereq_key(game.id)):
                self._install_prereqs(game, section, install_path, manifest, reqs, game_path)
                return
        elif reqs:
            self._install_prereqs_wine(game, section, install_path, manifest, reqs, game_path)
            return
        self._launch(game, section, game_path)

    PREREQ_OK_CODES = {0, 1638, 1641, 3010, 3011}  # success, newer version present, reboot (pointless in Wine)

    @staticmethod
    def _native_key(game_id: str, req: dict) -> str:
        return f"{game_id}@native:{req_rel(req.get('path', ''))}"

    @staticmethod
    def _check_passes(cmd: str) -> bool:
        try:
            return subprocess.run(cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=20).returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False

    def _native_argv(self, full: str, extra: list[str]) -> list[str]:
        low = full.lower()
        if low.endswith(".pkg"):
            return ["/usr/sbin/installer", "-pkg", full, "-target", "/"]
        if low.endswith((".sh", ".command", ".bash")):
            return ["/bin/bash", full] + extra
        return [full] + extra

    @staticmethod
    def _elevate(argv: list[str]) -> list[str]:
        if OS == "Darwin":
            line = " ".join(shlex.quote(a) for a in argv)
            line = line.replace("\\", "\\\\").replace('"', '\\"')
            return [OSASCRIPT, "-e", f'do shell script "{line}" with administrator privileges']
        return ["pkexec"] + argv

    def _install_prereqs_wine(self, game, section, install_path, manifest, reqs, game_path) -> None:
        """Prerequisites for non-Windows platforms: Windows installers run silently inside the Wine prefix,
        and "native" steps (ZeroTier and the like) run directly on the host, with consent and elevation."""
        if game.id in self.bg:
            return
        folder = manifest.first_folder(game.id) or ""

        def full_of(req) -> str:
            return os.path.normpath(os.path.join(install_path, folder, req_rel(req.get("path", ""))))

        wine_group_done = self.prereqs.done(prereq_key(game.id))
        steps = []  # (kind, req) still to do, in manifest order
        for req in reqs:
            if req.get("type") == "native":
                if req.get("check") and self._check_passes(req["check"]):
                    continue
                if not req.get("check") and self.prereqs.done(self._native_key(game.id, req)):
                    continue
                steps.append(("native", req))
            elif section == "Windows" and not wine_group_done:
                steps.append(("wine", req))
        if not steps:
            self._launch(game, section, game_path)
            return

        natives = [r for k, r in steps if k == "native"]
        if natives:
            lines = "\n".join(f"• {r.get('name') or os.path.basename(r.get('path', ''))}"
                              f"{'  (needs administrator access)' if r.get('admin') else ''}" for r in natives)
            if QMessageBox.question(
                self, "Install system components?",
                f"{game.name} needs these installed on your computer:\n\n{lines}\n\n"
                "Install them now? If you skip them, the game launches without them (online features may not work).",
            ) != QMessageBox.StandardButton.Yes:
                steps = [(k, r) for k, r in steps if k != "native"]
                if not steps:
                    self._launch(game, section, game_path)
                    return

        again = lambda: self.play(game)  # noqa: E731
        env, runner, server = {}, [], None
        if any(k == "wine" for k, _ in steps):
            if OS == "Darwin":
                cx = self._ensure_crossover(then=again)
                if cx is None:
                    return
                env, runner, server = crossover_env(cx), [cx.loader], cx.server
            else:
                proton = self._ensure_proton(then=again)
                if not proton:
                    return
                env, runner, server = proton_env(), [proton, "run"], None
            env.pop("WINEDLLOVERRIDES", None)  # the game's DLL overrides don't belong on installers
        log_path = os.path.join(USER_DATA, "prereqs.log")
        wine_ran = any(k == "wine" for k, _ in steps)

        def work() -> list[str]:
            failures: list[str] = []
            with open(log_path, "w", encoding="utf-8") as log:
                for kind, req in steps:
                    full = full_of(req)
                    name = req.get("name") or os.path.basename(full)
                    command = req.get("command") or ""
                    if not os.path.isfile(full):
                        failures.append(f"{name}: file not found")
                        continue
                    want = (req.get("sha256") or "").lower()
                    if want:
                        h = hashlib.sha256()
                        with open(full, "rb") as fh:
                            for chunk in iter(lambda: fh.read(1 << 20), b""):
                                h.update(chunk)
                        if h.hexdigest() != want:
                            failures.append(f"{name}: checksum mismatch")
                            continue
                    try:
                        extra = shlex.split(command.replace("\\", "\\\\")) if command else []
                    except ValueError:
                        failures.append(f"{name}: couldn't parse its command line")
                        continue
                    if kind == "native":
                        argv = self._native_argv(full, extra)
                        if req.get("admin") or full.lower().endswith(".pkg"):
                            argv = self._elevate(argv)
                        cmdline, run_env = argv, None
                    else:
                        if full.lower().endswith(".msi"):
                            target = ["msiexec", "/i", "Z:" + full.replace("/", "\\")] + extra
                        else:
                            target = wine_target(full) + extra
                        cmdline, run_env = runner + target, env
                    log.write(f"\n$ {' '.join(cmdline)}\n")
                    log.flush()
                    try:
                        r = subprocess.run(cmdline, cwd=os.path.dirname(full), env=run_env, stdout=log,
                                           stderr=subprocess.STDOUT, timeout=1800)
                    except subprocess.TimeoutExpired:
                        failures.append(f"{name}: timed out")
                        continue
                    except OSError as ex:
                        failures.append(f"{name}: {ex}")
                        continue
                    if r.returncode not in self.PREREQ_OK_CODES:
                        failures.append(f"{name}: exit code {r.returncode}")
                    elif kind == "native" and not req.get("check"):
                        self.prereqs.mark(self._native_key(game.id, req))
                if server:  # let Wine finish writing the registry before the game starts
                    subprocess.run([server, "-w"], env=env, stdout=log, stderr=subprocess.STDOUT,
                                   timeout=300, check=False)
            return failures

        def done(failures, err) -> None:
            self.bg.pop(game.id, None)
            self.set_status("")
            if err:
                QMessageBox.critical(self, "Prerequisite installation failed", str(err))
                self.update_rows()
                self._pump()
                return
            if failures:
                if QMessageBox.question(
                    self, "Some prerequisites didn't install",
                    "These didn't finish:\n\n" + "\n".join(failures) + f"\n\nDetails: {log_path}\n\n"
                    "Launch the game anyway? Bandit will try again next time.",
                ) != QMessageBox.StandardButton.Yes:
                    self.update_rows()
                    self._pump()
                    return
            elif wine_ran:
                key = prereq_key(game.id, create=True)
                if not key.endswith("@none"):
                    self.prereqs.mark(key)
            self.update_rows()
            self._launch(game, section, game_path)
            self._pump()

        self.bg[game.id] = "prereq"
        self.set_status(f"Installing prerequisites for {game.name}; this can take a few minutes…")
        self.update_rows()
        self.run_task(work, done)

    def _install_prereqs(self, game, section, install_path, manifest, reqs, game_path) -> None:
        if OS != "Windows":
            self._install_prereqs_wine(game, section, install_path, manifest, reqs, game_path)
            return
        folder = manifest.first_folder(game.id) or ""
        cmds = []
        for req in reqs:
            full = os.path.normpath(os.path.join(install_path, folder, req["path"]))
            cmds.append(f'& "{full}" {req["command"]}' if req.get("command") else f'& "{full}"')
        script = "; ".join(cmds)
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        ps = (f"Start-Process powershell -ArgumentList '-NoProfile -EncodedCommand {encoded}' "
              "-Verb RunAs -Wait")

        def work():
            return subprocess.run(["powershell", "-Command", ps], capture_output=True, text=True, check=True)

        def done(_res, err) -> None:
            self.bg.pop(game.id, None)
            self.set_status("")
            if err:
                detail = getattr(err, "stderr", "") or str(err)
                QMessageBox.critical(self, "Prerequisite installation failed", detail)
                self.update_rows()
                self._pump()
                return
            self.prereqs.mark(game.id)
            QMessageBox.information(self, "Success", "All prerequisites installed.")
            self.update_rows()
            self._launch(game, section, game_path)
            self._pump()

        self.bg[game.id] = "prereq"
        self.set_status("Approve the administrator prompt to continue.")
        self.update_rows()
        self.run_task(work, done)

    def _launch(self, game: Game, section: str, game_path: str) -> None:
        try:
            raw_args = self.meta.launch_args.get(game.id, "")
            try:
                args = shlex.split(raw_args, posix=(OS != "Windows")) if raw_args else []
            except ValueError as e:
                QMessageBox.warning(self, "Launch Options", f"Couldn't parse the launch options:\n{e}")
                return
            proc = None
            self.proc_mac_app = None
            self.proc_cx = None
            self.proc_cx_waiting = False
            workdir = os.path.dirname(game_path)

            steam_dir = self._steam_handoff_target(game) if (OS == "Darwin" and section == "Windows") else None
            if steam_dir:
                proc = SteamHandoff(game.steam_appid, steam_dir)
                self.set_status(f"Launching {game.name} through Steam…")
            elif OS == "Darwin" and section == "Windows":
                cx = self._ensure_crossover(then=lambda: self.play(game))
                if cx is None:
                    return
                write_account_name_files(self.settings.account_name)  # the prefix may be new
                steam = bool(cx.bridge)
                if steam:
                    if not steam_running():
                        subprocess.Popen(["open", "-b", "com.valvesoftware.steam"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        QMessageBox.information(
                            self, "Steam isn't running",
                            f"{game.name} connects to your macOS Steam client, which wasn't running. "
                            "Bandit is starting it now. Once you're signed in, press Play again.")
                        return
                    stage_steam_bridge(cx)
                elif self.settings.get("Connect to Steam", True) and steam_client_installed() \
                        and not getattr(self, "_warned_bridge", False):
                    self._warned_bridge = True
                    QMessageBox.information(
                        self, "No Steam connection",
                        "This game will run without a connection to Steam, because NotProton's patched "
                        "CrossOver isn't set up. Install NotProton and let it set up its runner (it provides "
                        "the Steam bridge that Proton has on Linux), or install it from File ▸ Windows "
                        "Game Support… (or turn this off under File ▸ Connect Windows Games to Steam).")
                env = crossover_env(
                    cx,
                    self.meta.graphics_backend.get(game.id, ""),
                    self.meta.winemsync.get(game.id, True),
                    self.meta.mtl_hud_enabled.get(game.id, False),
                    steam=steam,
                )
                try:
                    ensure_option_as_alt(cx, bool(self.settings.get("Option is Alt", True)))
                except (OSError, subprocess.SubprocessError) as e:
                    print(f"[WARNING] Couldn't set the keyboard layout: {e}")
                try:
                    ensure_steam_url_forwarding(cx)
                except (OSError, subprocess.SubprocessError) as e:
                    print(f"[WARNING] Couldn't set up steam:// forwarding: {e}")
                log_path = os.path.join(USER_DATA, "crossover.log")
                with open(log_path, "w") as log:
                    proc = subprocess.Popen([cx.loader] + wine_target(game_path, steam) + args, cwd=workdir, env=env,
                                            stdout=log, stderr=subprocess.STDOUT)
                self.proc_cx = (cx, env)
            elif OS == "Darwin":
                if game_path.endswith(".app"):
                    cmd = ["open", "-W", game_path] + (["--args"] + args if args else [])
                    proc = subprocess.Popen(cmd, cwd=workdir)
                    self.proc_mac_app = (game_path, os.path.splitext(os.path.basename(game_path))[0])
                elif os.path.exists(game_path):
                    proc = subprocess.Popen([game_path] + args, cwd=workdir)
            elif OS == "Linux" and section == "Windows":
                proton = self._ensure_proton(then=lambda: self.play(game))
                if not proton:
                    return
                ext = os.path.splitext(game_path)[1].lower()
                if ext in (".bat", ".cmd"):
                    cmd = [proton, "run", "cmd.exe", "/c", "call", game_path] + args
                elif ext == ".vbs":
                    cmd = [proton, "run", "wscript.exe", game_path] + args
                else:
                    cmd = [proton, "run", game_path] + args
                proc = subprocess.Popen(
                    cmd, cwd=workdir,
                    env=proton_env(self.meta.proton_use_wined3d.get(game.id, False)))
            else:
                if OS == "Linux" and not os.access(game_path, os.X_OK):
                    try:
                        os.chmod(game_path, os.stat(game_path).st_mode | 0o111)
                    except OSError:
                        pass
                flags = subprocess.CREATE_NEW_PROCESS_GROUP if OS == "Windows" else 0
                ext = os.path.splitext(game_path)[1].lower()
                if OS == "Windows" and ext in (".bat", ".cmd"):
                    cmd = ["cmd.exe", "/d", "/c", "call", game_path] + args
                elif OS == "Windows" and ext == ".vbs":
                    cmd = ["wscript.exe", game_path] + args
                else:
                    cmd = [game_path] + args
                proc = subprocess.Popen(cmd, cwd=workdir, creationflags=flags)

            if proc is None:
                QMessageBox.critical(self, "Error", "The game's executable could not be found.")
                return
            self.proc, self.proc_game = proc, game
            self.proc_started = time.time()
            self.meta.last_played[game.id] = int(self.proc_started)
            self.meta.save()
            if not steam_dir:
                self.set_status(f"{game.name} is running.")
            send_telemetry(self.settings, "game_launched", game)
            self.update_rows()
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Error", f"Failed to launch the game:\n{e}")

    def _find_cx(self) -> CrossOver | None:
        return find_crossover(self.settings.get("CrossOver path", ""),
                              steam_bridge=bool(self.settings.get("Connect to Steam", True)))

    def toggle_option_alt(self, on: bool) -> None:
        self.settings.set("Option is Alt", bool(on))
        self.set_status("Option will act as Alt in Windows games (Alt+F4 is Option+Fn+F4). "
                        "Applies the next time a game starts." if on else
                        "Command will act as Alt in Windows games, as in plain Wine. "
                        "Applies the next time a game starts.")

    def toggle_steam_bridge(self, on: bool) -> None:
        self.settings.set("Connect to Steam", bool(on))
        self.set_status("Windows games will connect to your macOS Steam client." if on else
                        "Windows games will run without a Steam connection.")

    def _steam_handoff_target(self, game: Game) -> str | None:
        """Steam's install folder for this game when it should be launched through macOS Steam, else None."""
        if OS != "Darwin" or not game.steam_appid or not self.meta.steam_handoff.get(game.id, False):
            return None
        if not steam_client_installed():
            return None
        return steam_app_install_dir(game.steam_appid)

    def _ensure_proton(self, then) -> str | None:
        binary = find_proton_binary()
        if binary:
            return binary
        if self.active:
            QMessageBox.information(self, "Download in progress",
                                    "Please wait for the current task to finish before launching a Windows game.")
            return None
        if QMessageBox.question(
            self, "Download Proton-GE?",
            "This game needs Proton-GE to run on Linux. Download the latest release now?",
        ) != QMessageBox.StandardButton.Yes:
            return None
        w = DownloadWorker(latest_proton_ge_url, PROGRAM_DATA, "Proton-GE", fixed_folder="Proton-GE", parent=self)

        def done(ok: bool, msg: str) -> None:
            self._finish_download()
            if ok:
                send_telemetry(self.settings, "proton_ge_installed")
                self.set_status("Proton-GE downloaded.")
                then()
            else:
                self.set_status("Download cancelled." if msg == "cancelled" else "Download failed.")
                if msg != "cancelled":
                    QMessageBox.warning(self, "Proton-GE", f"Download failed:\n{msg}")
            self.update_rows()
            self._pump()

        w.result.connect(done)
        self._start_download(w, ("proton", None))
        return None

    # ---- install / update CrossOver and NotProton ----------------------- #

    def _download_failed(self, staging: str, what: str, msg: str) -> None:
        shutil.rmtree(staging, ignore_errors=True)
        self.set_status("Download cancelled." if msg == "cancelled" else "Download failed.")
        if msg != "cancelled":
            QMessageBox.warning(self, what, f"Download failed:\n{msg}")
        self.update_rows()
        self._pump()

    def install_crossover(self, then=None) -> None:
        if self.active:
            self.set_status("Please wait for the current task to finish.")
            return
        if app_running("CrossOver"):
            self.set_status("Quit CrossOver, then try again.")
            return
        try:
            staging = tempfile.mkdtemp(prefix=".bandit-install-", dir=os.path.dirname(CROSSOVER_APP))
        except OSError as e:
            QMessageBox.warning(self, "CrossOver", f"Couldn't write to /Applications:\n{e}")
            return
        w = DownloadWorker(CROSSOVER_URL, staging, "CrossOver", mode="systar", parent=self)

        def downloaded(ok: bool, msg: str) -> None:
            self._finish_download()
            if not ok:
                self._download_failed(staging, "CrossOver", msg)
                return

            def swap() -> str:
                swap_in_app(staging, CROSSOVER_APP)
                return remote_stamp(CROSSOVER_URL)

            def installed(stamp: str) -> None:
                self.settings.set("CrossOver path", CROSSOVER_APP)
                self.settings.set("CrossOver stamp", stamp)
                send_telemetry(self.settings, "crossover_installed")
                self.set_status("CrossOver installed.")
                self.apply_crossover_fix(then)

            self._run_setup("cx-install", "Installing", "CrossOver", swap, installed, "CrossOver",
                            pass_result=True)

        w.result.connect(downloaded)
        self._start_download(w, ("crossover", None))

    def apply_crossover_fix(self, then=None) -> None:
        """Download Bandit's CrossOver patch and run fix.tool with macOS administrator authorization."""
        if self.active:
            self.set_status("Please wait for the current task to finish.")
            return
        if not os.path.isdir(CROSSOVER_APP):
            self.set_status("Install CrossOver through Bandit first.")
            return
        workdir = tempfile.mkdtemp(prefix="bandit-fix-")
        w = DownloadWorker(CROSSOVER_FIX_URL, workdir, "CrossOver patches", mode="systar", parent=self)

        def downloaded(ok: bool, msg: str) -> None:
            self._finish_download()
            if not ok:
                self._download_failed(workdir, "CrossOver patches", msg)
                return

            def run_fix() -> None:
                succeeded = False
                try:
                    fixdir = os.path.join(workdir, "fix-crossover")
                    tool = os.path.join(fixdir, "fix.tool")
                    if not os.path.isfile(tool):
                        raise RuntimeError("fix-crossover/fix.tool wasn't in the patch download.")
                    os.chmod(tool, 0o755)
                    args = " ".join(shlex.quote(a) for a in CROSSOVER_FIX_ARGS)
                    command = f"cd {shlex.quote(fixdir)} && {shlex.quote(tool)} {args}".rstrip()
                    apple_script_command = command.replace("\\", "\\\\").replace('"', '\\"')
                    result = subprocess.run(
                        ["osascript", "-e",
                         f'do shell script "{apple_script_command}" with administrator privileges'],
                        capture_output=True, text=True, timeout=900)
                    if result.returncode:
                        detail = result.stderr.strip() or result.stdout.strip()
                        raise RuntimeError(detail or "The CrossOver patches didn't complete.")
                    succeeded = True
                finally:
                    if succeeded:
                        shutil.rmtree(workdir, ignore_errors=True)

            def patched() -> None:
                self.set_status("CrossOver patched.")
                send_telemetry(self.settings, "crossover_patched")
                if then:
                    then()

            self._run_setup("cx-fix", "Patching", "CrossOver", run_fix, patched,
                            "CrossOver patches")

        w.result.connect(downloaded)
        self._start_download(w, ("crossover-fix", None))

    def install_notproton(self) -> None:
        if self.active:
            self.set_status("Please wait for the current task to finish.")
            return
        if app_running("NotProton"):
            self.set_status("Quit NotProton, then try again.")
            return

        def got_release(rel: tuple[str, str, int]) -> None:
            tag, url, _ = rel
            try:
                staging = tempfile.mkdtemp(prefix=".bandit-install-", dir=os.path.dirname(NOTPROTON_APP))
            except OSError as e:
                QMessageBox.warning(self, "NotProton", f"Couldn't write to /Applications:\n{e}")
                return
            w = DownloadWorker(url, staging, "NotProton", mode="zip", parent=self)

            def downloaded(ok: bool, msg: str) -> None:
                self._finish_download()
                if not ok:
                    self._download_failed(staging, "NotProton", msg)
                    return
                self._run_setup("np-install", "Installing", "NotProton",
                                lambda: swap_in_app(staging, NOTPROTON_APP, verify_signature=True),
                                lambda: self._notproton_installed(tag), "NotProton")

            w.result.connect(downloaded)
            self._start_download(w, ("notproton", None))

        self._run_setup("np-check", "Checking", "NotProton releases", latest_notproton, got_release,
                        "NotProton", pass_result=True)

    def _notproton_installed(self, tag: str) -> None:
        send_telemetry(self.settings, "notproton_installed")
        self.set_status(f"NotProton {tag} installed.")
        try:
            subprocess.Popen(["open", NOTPROTON_APP], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def show_windows_support(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Windows Game Support")
        cx_label, np_label = QLabel("Checking…"), QLabel("Checking…")
        cx_btn, np_btn = QPushButton("Install"), QPushButton("Install")
        fix_btn = QPushButton("Reapply Patch…")
        for b in (cx_btn, np_btn, fix_btn):
            b.setEnabled(False)
        grid = QGridLayout()
        grid.addWidget(QLabel("<b>CrossOver</b>"), 0, 0)
        grid.addWidget(cx_label, 0, 1)
        grid.addWidget(cx_btn, 0, 2)
        grid.addWidget(fix_btn, 1, 2)
        grid.addWidget(QLabel("<b>NotProton</b>"), 2, 0)
        grid.addWidget(np_label, 2, 1)
        grid.addWidget(np_btn, 2, 2)
        grid.setColumnStretch(1, 1)
        grid.setHorizontalSpacing(16)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dlg.reject)
        layout = QVBoxLayout(dlg)
        layout.addLayout(grid)
        layout.addWidget(close)
        dlg.setMinimumWidth(int(520 * self.devicePixelRatioF()))

        def later(fn):
            return lambda: (dlg.accept(), QTimer.singleShot(0, fn))

        cx_btn.clicked.connect(later(self.install_crossover))
        fix_btn.clicked.connect(later(self.apply_crossover_fix))
        np_btn.clicked.connect(later(self.install_notproton))

        def show(st: dict, err) -> None:
            if err or not dlg.isVisible():
                return
            busy = bool(self.active)
            ver, remote, saved = st["cx_version"], st["cx_remote"], self.settings.get("CrossOver stamp", "")
            if not ver:
                cx_label.setText("Not installed")
                cx_btn.setText("Install")
            elif not saved:
                cx_label.setText(f"Installed ({ver}), not installed through Bandit")
                cx_btn.setText("Reinstall")
            elif remote and remote != saved:
                cx_label.setText(f"Installed ({ver}), update available")
                cx_btn.setText("Update")
            else:
                cx_label.setText(f"Installed ({ver})" + ("" if remote else ", couldn't check for updates"))
                cx_btn.setText("Reinstall")
            nv, latest = st["np_version"], st["np_latest"]
            if not nv:
                np_label.setText("Not installed")
                np_btn.setText("Install")
            elif latest and version_tuple(latest) > version_tuple(nv):
                np_label.setText(f"Installed ({nv}), {latest} is available")
                np_btn.setText("Update")
            else:
                np_label.setText(f"Installed ({nv})" + ("" if latest else ", couldn't check for updates"))
                np_btn.setText("Reinstall")
            cx_btn.setEnabled(not busy)
            fix_btn.setEnabled(not busy and bool(ver))
            np_btn.setEnabled(not busy)

        self.run_task(windows_support_status, show)
        dlg.exec()

    # ---- CrossOver setup (macOS twin of _ensure_proton) ---------------- #

    def _ensure_crossover(self, then) -> CrossOver | None:
        """Return a ready-to-use CrossOver, or None after starting whatever it still needs
        (locating it, installing Rosetta, creating the prefix) and arranging for then() to run."""
        cx = self._find_cx()
        if cx is not None and not (not cx.arm64 and is_apple_silicon() and not rosetta_installed()) \
                and prefix_ready():
            return cx  # ready: no reason to wait for a download in the background
        if self.active:
            QMessageBox.information(self, "Task in progress",
                                    "CrossOver still needs setting up, which has to wait for the current "
                                    "download or setup task to finish.")
            return None
        if cx is None:
            self._offer_crossover(then)
            return None
        if not cx.arm64 and is_apple_silicon() and not rosetta_installed():
            self._install_rosetta(then)
            return None
        self._create_prefix(cx, then)
        return None

    def _offer_crossover(self, then) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("CrossOver required")
        box.setText("CrossOver is required to run Windows games.")
        get = box.addButton("Install CrossOver…", QMessageBox.ButtonRole.AcceptRole)
        loc = box.addButton("Locate CrossOver…", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is get:
            self.install_crossover(then=then)
        elif clicked is loc and self.locate_crossover():
            then()

    def locate_crossover(self) -> bool:
        path, _ = QFileDialog.getOpenFileName(self, "Select CrossOver", "/Applications", "Applications (*.app)")
        if not path:
            return False
        if crossover_from_app(path) is None:
            QMessageBox.warning(self, "Locate CrossOver",
                                "That doesn't look like a CrossOver installation Bandit can use.")
            return False
        self.settings.set("CrossOver path", path)
        self.set_status(f"Using {os.path.basename(path)}.")
        return True

    def _run_setup(self, kind: str, title: str, name: str, fn, on_ok, fail_title: str,
                   pass_result: bool = False) -> None:
        """Run a long setup step off the UI thread with the centered busy panel (like a download)."""
        self.active = (kind, None)
        self.set_status("")
        self.dl_busy(title, name)
        self.update_rows()

        def done(res, err) -> None:
            self.active = None
            self.dl_hide()
            if err:
                self.set_status("")
                QMessageBox.warning(self, fail_title, str(err))
            else:
                on_ok(res) if pass_result else on_ok()
            self.update_rows()
            self._pump()

        self.run_task(fn, done)

    def _install_rosetta(self, then) -> None:
        if QMessageBox.question(
            self, "Install Rosetta?",
            "CrossOver needs Apple's Rosetta 2 on this Mac. Install it now? (You'll be asked for your password.)",
        ) != QMessageBox.StandardButton.Yes:
            return

        def work() -> None:
            r = subprocess.run(
                ["osascript", "-e", 'do shell script "/usr/sbin/softwareupdate --install-rosetta '
                                    '--agree-to-license" with administrator privileges'],
                capture_output=True, text=True, timeout=900)
            if r.returncode != 0:
                raise RuntimeError(r.stderr.strip() or "The Rosetta installation didn't complete.")

        def ok() -> None:
            self.set_status("Rosetta installed.")
            then()

        self._run_setup("rosetta", "Installing", "Rosetta 2", work, ok, "Rosetta")

    def _create_prefix(self, cx: CrossOver, then) -> None:
        def ok() -> None:
            write_account_name_files(self.settings.account_name)
            send_telemetry(self.settings, "crossover_prefix_created")
            self.set_status("Windows environment ready.")
            then()

        self._run_setup("prefix", "Setting up CrossOver", "first launch only",
                        lambda: create_prefix(cx), ok, "CrossOver")

    # ---- running game ------------------------------------------------- #

    def _game_finished(self) -> None:
        game = self.proc_game
        if game and self.proc_started:
            began = getattr(self.proc, "started_at", None) or self.proc_started  # Steam handoff: from when it ran
            elapsed = int(time.time() - began)
            if elapsed >= 1:
                self.meta.playtime[game.id] = self.meta.playtime.get(game.id, 0) + elapsed
                self.meta.save()
        self.proc, self.proc_game, self.proc_mac_app, self.proc_started = None, None, None, 0.0
        self.proc_cx = None
        self.proc_cx_waiting = False
        send_telemetry(self.settings, "game_exited", game)

    def quit_game(self) -> None:
        proc = self.proc
        if proc is None:
            return
        self._terminate(proc)
        self._game_finished()
        self.set_status("Game closed.")
        self.update_rows()

    def _terminate(self, proc: subprocess.Popen) -> None:
        if self.proc_cx:  # take down everything running in the prefix, not just the loader
            cx, env = self.proc_cx
            try:
                subprocess.run([cx.server, "-k"], env=env, capture_output=True, timeout=15)
            except (OSError, subprocess.SubprocessError):
                pass
        if OS == "Darwin" and self.proc_mac_app:
            path, name = self.proc_mac_app
            for cmd in (["osascript", "-e", f'tell application "{name}" to quit'], ["pkill", "-f", path]):
                try:
                    subprocess.run(cmd, capture_output=True, text=True)
                except OSError:
                    pass
        if OS == "Windows" and proc.poll() is None:
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, text=True)
            except OSError:
                pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    def _poll_process(self) -> None:
        if self.proc is not None and self.proc.poll() is not None:
            if self.proc_cx and not self.proc_cx_waiting:
                # Wait until launch has completed before watching wineserver, avoiding a startup race.
                cx, env = self.proc_cx
                try:
                    self.proc = subprocess.Popen([cx.server, "-w"], env=env,
                                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    self.proc_cx_waiting = True
                    return
                except OSError as e:
                    QMessageBox.warning(self, "Game tracking",
                                        f"The game launched, but Bandit couldn't track it reliably:\n{e}")
                    self.proc_cx = None
            name = self.proc_game.name if self.proc_game else "Game"
            never = getattr(self.proc, "never_started", False)
            self._game_finished()
            if never:
                self.set_status(f"{name} didn't start.")
                QMessageBox.warning(
                    self, "Steam didn't launch the game",
                    f"Steam never started {name}. Open Steam and check that you're signed in and that "
                    "the game launches from there, or turn off \"Launch Steam's own copy\" in "
                    "Game ▸ Launch Options…")
            else:
                self.set_status(f"{name} exited.")
            self.update_rows()

    # ---- uninstall / move / browse / shortcut ------------------------- #

    def _install_info(self, game: Game):
        section, path = self.store.find(game.id)
        manifest = self.manifests.get(section or "")
        folder = manifest.first_folder(game.id) if manifest else None
        return section, path, manifest, folder

    @staticmethod
    def _existing_install_root(selected_dir: str, manifest: Manifest, game_id: str) -> str | None:
        executable = manifest.executables.get(game_id)
        if not executable:
            return None
        parts = executable.replace("\\", "/").split("/")
        folder, relative_executable = parts[0], parts[1:]
        selected_dir = os.path.abspath(selected_dir)
        candidates = [selected_dir]

        if relative_executable and os.path.basename(selected_dir).casefold() == folder.casefold():
            candidates.append(os.path.dirname(selected_dir))

        for root in candidates:
            if os.path.exists(os.path.join(root, *parts)):
                return root

        with os.scandir(selected_dir) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False) and os.path.exists(os.path.join(entry.path, *parts)):
                    return entry.path
        return None

    def locate_existing_installation(self) -> None:
        game = self.selected_game()
        if not game or self.is_installed(game) or self.state_for(game) != "available":
            return

        selected_dir = QFileDialog.getExistingDirectory(
            self, f"Locate {game.name}", GAMES_FOLDER)
        if not selected_dir:
            return

        sources = [source for source in (OS, "Windows") if source in game.sources]
        try:
            for source in sources:
                manifest = self.manifests.get(source)
                if manifest is None:
                    continue
                install_root = self._existing_install_root(selected_dir, manifest, game.id)
                if install_root:
                    self.store.add(source, game.id, install_root)
                    self.set_status(f"Found existing {game.name} installation.")
                    self.refresh_installed()
                    return
        except OSError as e:
            QMessageBox.warning(self, "Locate Existing Installation",
                                f"Could not inspect the selected folder:\n{e}")
            return

        QMessageBox.information(
            self, "Game Not Found",
            f"Couldn't find the expected game launcher for {game.name} in that folder or its "
            "immediate subfolders. Select the game folder or the folder containing it.")

    def uninstall(self) -> None:
        game = self.selected_game()
        if not game or self.state_for(game) != "installed":
            return
        section, install_path, _m, folder = self._install_info(game)
        if not section or not install_path or not folder:
            QMessageBox.critical(self, "Error", "Could not find installation information for this game.")
            return
        full = os.path.join(install_path, folder)
        if QMessageBox.question(
            self, "Uninstall",
            f"Are you sure you want to uninstall {game.name}?\n\nThis will delete:\n{full}",
        ) != QMessageBox.StandardButton.Yes:
            return

        self.bg[game.id] = "uninstall"
        self.set_status(f"Uninstalling {game.name}…")
        self.update_rows()

        def work():
            shutil.rmtree(full)

        def done(_res, err) -> None:
            self.bg.pop(game.id, None)
            if err:
                QMessageBox.warning(self, "Error",
                                    f"Failed to delete the game folder:\n{err}\n\nRemoving the entry anyway.")
            self.store.remove(section, game.id)
            delete_install_record(game.id)
            self.updates.discard(game.id)
            self.prereqs.clear(game.id)
            remove_desktop_shortcut(game.name)
            send_telemetry(self.settings, "game_uninstalled", game)
            self.set_status(f"{game.name} uninstalled.")
            self.refresh_installed()
            self._pump()

        self.run_task(work, done)

    def move_game(self) -> None:
        game = self.selected_game()
        if not game:
            return
        if self.proc_game and self.proc_game.id == game.id:
            QMessageBox.information(self, "Move Game", "Quit the game before moving it.")
            return
        if self.state_for(game) != "installed":
            QMessageBox.information(self, "Move Game", "Please wait for this game's current task to finish.")
            return
        section, install_path, _m, folder = self._install_info(game)
        if not section or not install_path or not folder:
            QMessageBox.critical(self, "Move Game", "Could not determine the current install location.")
            return
        source = os.path.normpath(os.path.join(install_path, folder))
        if not os.path.exists(source):
            QMessageBox.critical(self, "Move Game", f"Game folder not found:\n{source}")
            return
        target_parent = QFileDialog.getExistingDirectory(self, "Move game to…", install_path)
        if not target_parent:
            return
        target_parent = os.path.normpath(target_parent)
        if os.path.abspath(target_parent) == os.path.abspath(install_path):
            QMessageBox.information(self, "Move Game", "The game is already in that folder.")
            return
        target = os.path.join(target_parent, os.path.basename(source))
        replace = os.path.exists(target)
        if replace and QMessageBox.question(
            self, "Move Game",
            f"A folder named '{os.path.basename(source)}' already exists there. Replace it?",
        ) != QMessageBox.StandardButton.Yes:
            return

        self.bg[game.id] = "move"
        self.set_status(f"Moving {game.name}…")
        self.update_rows()

        def work():
            if replace:
                shutil.rmtree(target)
            shutil.move(source, target_parent)

        def done(_res, err) -> None:
            self.bg.pop(game.id, None)
            if err:
                self.set_status(f"Failed to move game: {err}")
            else:
                self.store.add(section, game.id, target_parent)
                self.set_status(f"Moved {game.name}.")
            self.refresh_installed()
            self._pump()

        self.run_task(work, done)

    def browse_location(self) -> None:
        game = self.selected_game()
        if not game:
            return
        _s, install_path, _m, folder = self._install_info(game)
        if not install_path or not folder:
            return
        path = os.path.join(install_path, folder)
        if not os.path.exists(path):
            QMessageBox.warning(self, "Browse File Location", f"Folder not found:\n{path}")
            return
        if OS == "Windows":
            os.startfile(path)  # type: ignore[attr-defined]
        elif OS == "Darwin":
            subprocess.run(["open", "-R", path])
        else:
            subprocess.run(["xdg-open", path])

    def make_shortcut(self) -> None:
        game = self.selected_game()
        if not game:
            return
        section, install_path, manifest, _f = self._install_info(game)
        exe_rel = manifest.executables.get(game.id) if manifest else None
        if not section or not install_path or not exe_rel:
            QMessageBox.critical(self, "Error", "Could not find installation information for this game.")
            return
        exe = os.path.normpath(os.path.join(install_path, exe_rel))
        if not os.path.exists(exe):
            QMessageBox.warning(self, "Executable Missing", f"Executable not found:\n{exe}")
            return
        icon = None
        icon_rel = manifest.icons.get(game.id)
        if icon_rel:
            icon = os.path.join(install_path, icon_rel.lstrip("/"))
        try:
            if OS == "Darwin" and section == "Windows":
                cx = self._find_cx()
                if cx is None:
                    QMessageBox.warning(self, "CrossOver not found",
                                        "Bandit couldn't find CrossOver, which this game needs. "
                                        "Use File ▸ Locate CrossOver… and try again.")
                    return
                via_steam = game.steam_appid if self._steam_handoff_target(game) else None
                create_crossover_shortcut(game.name, exe, icon, cx, steam_appid=via_steam)
            else:
                create_desktop_shortcut(game.name, exe, icon, via_proton=(OS == "Linux" and section == "Windows"))
            QMessageBox.information(self, "Shortcut Created", f"Desktop shortcut created for {game.name}.")
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Error", f"Failed to create shortcut:\n{e}")

    # ---- disk usage --------------------------------------------------- #

    def show_disk_usage(self) -> None:
        entries = []
        for gid in self._installed_cache:
            g = self.games.get(gid)
            _s, path, _m, folder = self._install_info(g) if g else (None, None, None, None)
            if g and path and folder:
                entries.append((g.name, os.path.join(path, folder)))
        if not entries:
            QMessageBox.information(self, "Disk Usage", "No games are installed.")
            return
        self.set_status("Measuring installed games…")
        self._show_progress(True, busy=True)

        def work():
            return sorted(((n, dir_size(p)) for n, p in entries), key=lambda e: -e[1])

        def done(result, err) -> None:
            if self.active is None:
                self._show_progress(False)
            self.set_status("")
            if err:
                QMessageBox.warning(self, "Disk Usage", str(err))
                return
            dlg = QDialog(self)
            dlg.setWindowTitle("Disk Usage")
            dlg.resize(420, 360)
            tree = QTreeWidget()
            tree.setHeaderLabels(["Game", "Size on disk"])
            tree.setRootIsDecorated(False)
            tree.setAlternatingRowColors(True)
            total = 0
            for name, size in result:
                total += size
                item = QTreeWidgetItem([name, format_size(size)])
                item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                tree.addTopLevelItem(item)
            tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            try:
                free = format_size(shutil.disk_usage(GAMES_FOLDER).free)
            except OSError:
                free = "unknown"
            summary = QLabel(f"Total: {format_size(total)}  ·  Free on install drive: {free}")
            box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            box.rejected.connect(dlg.reject)
            lay = QVBoxLayout(dlg)
            lay.addWidget(tree)
            lay.addWidget(summary)
            lay.addWidget(box)
            dlg.exec()

        self.run_task(work, done)

    # ---- UI scale ------------------------------------------------------ #

    def on_scale_changed(self) -> None:
        """Re-derive everything that was sized explicitly rather than from the app font."""
        self.d_title.setFont(scaled_font(1.5, bold=True))
        self.dl_title.setFont(scaled_font(1.0, bold=True))
        self.dl_pct.setFont(scaled_font(1.3, bold=True))
        fm = self.fontMetrics()
        em = fm.horizontalAdvance("M")
        self.progress.setFixedWidth(em * 16)
        self.count_label.setMinimumWidth(em * 17)
        self.btn_primary.setMinimumWidth(em * 10)
        self.dl_col.setMaximumWidth(em * 48)
        self.stack.setMinimumWidth(em * 22)
        self.list.setMinimumWidth(em * 34)
        self._sync_dl_pad()
        side = int(fm.height() * 1.9)
        self.list.setIconSize(QSize(side, side))
        header = self.list.header()
        header.setSectionResizeMode(C_FAV, QHeaderView.ResizeMode.Fixed)
        header.resizeSection(C_FAV, int(em * 3))
        for c in (C_STATUS, C_SIZE, C_MP, C_LAST, C_TIME):
            header.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.list.doItemsLayout()

    def zoom(self, delta: int) -> None:
        cur = clamp_scale(self.settings.get("UI scale", UI_SCALE_DEFAULT))
        new = UI_SCALE_DEFAULT if delta == 0 else clamp_scale(cur + delta)
        self.settings.set("UI scale", new)
        apply_ui_scale(new)
        self.on_scale_changed()
        self.set_status(f"Interface scale: {new}%")

    # ---- settings / close -------------------------------------------- #

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            name, flags = dlg.values()
            for key, value in flags.items():
                self.settings.data[key] = value
            self.settings.data["UI scale"] = dlg.scale_slider.value()
            self.settings.save()
            self.set_account_name(name)

    def closeEvent(self, event) -> None:
        if isinstance(self.worker, DownloadWorker) and self.worker.isRunning():
            resumable = self.worker.chunked
            if QMessageBox.question(
                self, "Download in progress",
                "A download is still running. Pause it and quit? You can resume it next time." if resumable
                else "A download is still running. Cancel it and quit?",
            ) != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.queue.clear()
            if resumable:
                self.worker.pause()
                self.worker.wait(60000)
            else:
                self.worker.cancel()
                self.worker.wait(5000)
        if self.bg and QMessageBox.question(
            self, "Tasks in progress",
            "Bandit is still " + ", ".join(sorted({self.BG_LABELS.get(k, "working").rstrip("…").lower()
                                                   for k in self.bg.values()})) +
            ".\n\nQuitting now could leave a game half-installed or half-removed. Quit anyway?",
        ) != QMessageBox.StandardButton.Yes:
            event.ignore()
            return
        if self.proc is not None:
            self._game_finished()  # bank the playtime so far
        for t in list(self._tasks):
            t.wait(2000)
        self.art.shutdown()
        self.qs.setValue("geometry", self.saveGeometry())
        self.qs.setValue("splitter", self.splitter.saveState())
        self.qs.setValue("header", self.list.header().saveState())
        self.qs.setValue("show_filter", self.show_combo.currentData())
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Bandit")
    app.setOrganizationName("Bandit")
    app.setApplicationVersion(VERSION)
    apply_ui_scale(read_json(SETTINGS_PATH, {}).get("UI scale", UI_SCALE_DEFAULT))
    # No custom style or stylesheet: Qt uses the platform's native look (and dark mode).

    if not OS == 'Darwin':
        for icon_file in ("icon.ico", "icon.png"):
            path = resource_path(icon_file)
            if os.path.exists(path):
                app.setWindowIcon(QIcon(path))
                break

    error = ensure_program_data()
    if error:
        QMessageBox.critical(None, "Bandit", error)
        return 1

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())