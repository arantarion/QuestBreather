"""Paths and user settings (stored in data/settings.json)."""
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent   # inside a PyInstaller build this is the unpacked bundle
WEB_DIR = ROOT / "web"
# Packaged builds (the .exe, the .deb) can't write next to the program, so they keep data per user.
PACKAGED = bool(getattr(sys, "frozen", False)) or (ROOT / ".packaged").exists()


def _user_data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "WeekendGamePicker"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Weekend Game Picker"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "weekend-game-picker"


DATA_DIR = (Path(os.environ["GAME_PICKER_DATA"]).expanduser() if os.environ.get("GAME_PICKER_DATA")
            else _user_data_dir() if PACKAGED else ROOT / "data")
DB_PATH = DATA_DIR / "games.db"
SETTINGS_PATH = DATA_DIR / "settings.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)

DEFAULTS = {
    "steam_api_key": "",
    "steam_id64": "",            # auto-detected from Steam userdata if empty
    "steam_path": "",            # auto-detected from registry if empty
    "heroic_path": "",           # auto: %APPDATA%/heroic, ~/.config/heroic or the Flatpak/Snap location
    "opencritic_rapidapi_key": "",
    "opencritic_daily_limit": 20,
    "port": 8765,
    "ui_prefs": None,            # the sidebar's filters/time budget, so they survive a new browser or the app window
}

_lock = threading.Lock()


def load_settings() -> dict:
    with _lock:
        s = dict(DEFAULTS)
        if SETTINGS_PATH.exists():
            try:
                s.update(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
            except Exception:
                pass
        return s


def save_settings(updates: dict) -> dict:
    s = load_settings()
    for k, v in updates.items():
        if k in DEFAULTS:
            s[k] = v
    with _lock:
        SETTINGS_PATH.write_text(json.dumps(s, indent=2), encoding="utf-8")
    return s


IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


def _user_path(s: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(s.strip())))


def _xdg(var: str, default: str) -> Path:
    v = os.environ.get(var)
    return Path(v) if v else Path.home() / default


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _pick_newest(candidates: list[Path], marker_files: list[str]) -> Path | None:
    """Among existing candidates (deduplicated through symlinks), return the one whose marker files changed
    most recently – e.g. when both a native and a Flatpak install exist, use the one you actually use."""
    best, best_t, seen = None, -1.0, set()
    for c in candidates:
        try:
            real = c.resolve()
        except OSError:
            continue
        if real in seen or not c.is_dir():
            continue
        seen.add(real)
        markers = [c / m for m in marker_files if (c / m).exists()]
        if not markers:
            continue
        t = max(_mtime(m) for m in markers)
        if t > best_t:
            best, best_t = c, t
    return best


def steam_candidates() -> list[Path]:
    home = Path.home()
    c: list[Path] = []
    if IS_WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                c.append(Path(winreg.QueryValueEx(k, "SteamPath")[0]))
        except Exception:
            pass
        c += [Path(r"C:\Program Files (x86)\Steam"), Path(r"C:\Program Files\Steam")]
    elif IS_MAC:
        c.append(home / "Library/Application Support/Steam")
    else:
        c += [
            _xdg("XDG_DATA_HOME", ".local/share") / "Steam",        # native (incl. Steam Deck)
            home / ".steam/steam", home / ".steam/root",               # symlinks the Steam client creates
            home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",  # Flatpak
            home / ".var/app/com.valvesoftware.Steam/data/Steam",      # older Flatpak layout
            home / "snap/steam/common/.local/share/Steam",             # Snap
        ]
    return c


def heroic_candidates() -> list[Path]:
    home = Path.home()
    if IS_WINDOWS:
        return [Path(os.environ["APPDATA"]) / "heroic"] if os.environ.get("APPDATA") else []
    if IS_MAC:
        return [home / "Library/Application Support/heroic"]
    return [
        _xdg("XDG_CONFIG_HOME", ".config") / "heroic",                       # native / AppImage / .deb / AUR
        home / ".var/app/com.heroicgameslauncher.hgl/config/heroic",         # Flatpak (most common on Linux)
        home / "snap/heroic/current/.config/heroic",                         # Snap
    ]


def steam_path(settings: dict) -> Path | None:
    if settings.get("steam_path"):
        p = _user_path(settings["steam_path"])
        return p if p.exists() else None
    return _pick_newest(steam_candidates(), ["config/loginusers.vdf", "steamapps/libraryfolders.vdf"])


def heroic_path(settings: dict) -> Path | None:
    if settings.get("heroic_path"):
        p = _user_path(settings["heroic_path"])
        return p if p.exists() else None
    return _pick_newest(heroic_candidates(), ["store_cache/legendary_library.json", "store_cache/gog_library.json",
                                              "store_cache/nile_library.json", "config.json"])
