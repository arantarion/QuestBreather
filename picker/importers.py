"""Read owned games from Steam (Web API or local files) and Heroic (GOG / Epic / Amazon)."""
import json
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import net
from .config import heroic_path, steam_path
from .db import DB
from .text import norm_title, parse_vdf

STEAM_ID_BASE = 76561197960265728
# Things that live in a Steam account but aren't games you'd pick.
STEAM_SKIP = {0, 7, 228980, 250820, 1070560, 1391110, 1493710, 1628350, 1826330, 2180100, 2805730}
# Name-based safety net for tools whose appids we don't know (new Proton versions, runtimes, redistributables).
STEAM_TOOL_RE = re.compile(r"^(Proton\b|Steam Linux Runtime|Steamworks Common Redistributables|Steamworks SDK Redist|"
                           r"SteamVR\b|Steam Audio|Source SDK|Dedicated Server)|\bDedicated Server$", re.I)


def _read_vdf(p: Path) -> dict:
    try:
        return parse_vdf(p.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return {}


def _iso_to_unix(s) -> int:
    if not s:
        return 0
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


# ====================================================================== Steam
def detect_steam_user(settings: dict) -> tuple[str, Path | None]:
    """Returns (steam_id64, userdata dir) for the most recently used local account."""
    sp = steam_path(settings)
    if settings.get("steam_id64"):
        sid = str(settings["steam_id64"]).strip()
        ud = None
        if sp and sid.isdigit():
            cand = sp / "userdata" / str(int(sid) - STEAM_ID_BASE)
            ud = cand if cand.exists() else None
        return sid, ud
    if not sp:
        return "", None
    users = _read_vdf(sp / "config" / "loginusers.vdf").get("users", {})
    best = None
    for sid, u in users.items():
        ts = int(u.get("timestamp", 0) or 0) + (10 ** 12 if u.get("mostrecent") == "1" else 0)
        if best is None or ts > best[0]:
            best = (ts, sid)
    if best:
        sid = best[1]
        ud = sp / "userdata" / str(int(sid) - STEAM_ID_BASE)
        return sid, ud if ud.exists() else None
    uds = [d for d in (sp / "userdata").glob("*") if d.is_dir() and d.name.isdigit() and d.name != "0"]
    if uds:
        ud = max(uds, key=lambda d: (d / "config" / "localconfig.vdf").stat().st_mtime
                 if (d / "config" / "localconfig.vdf").exists() else 0)
        return str(int(ud.name) + STEAM_ID_BASE), ud
    return "", None


def _steam_installed(sp: Path) -> dict[int, str]:
    out = {}
    lf = _read_vdf(sp / "steamapps" / "libraryfolders.vdf").get("libraryfolders", {})
    paths = {sp}
    for v in lf.values():
        if isinstance(v, dict) and v.get("path"):
            paths.add(Path(v["path"]))
    for p in paths:
        for acf in (p / "steamapps").glob("appmanifest_*.acf"):
            st = _read_vdf(acf).get("appstate", {})
            if st.get("appid", "").isdigit():
                out[int(st["appid"])] = st.get("name", "")
    return out


def _steam_localconfig(ud: Path | None) -> dict[int, dict]:
    if not ud:
        return {}
    lc = _read_vdf(ud / "config" / "localconfig.vdf")
    apps = (lc.get("userlocalconfigstore", {}).get("software", {}).get("valve", {})
            .get("steam", {}).get("apps", {}))
    out = {}
    for k, v in apps.items():
        if k.isdigit() and isinstance(v, dict):
            out[int(k)] = {"playtime": int(v.get("playtime", 0) or 0),
                           "last": int(v.get("lastplayed", 0) or 0)}
    return out


def import_steam(db: DB, settings: dict) -> dict:
    sp = steam_path(settings)
    sid, ud = detect_steam_user(settings)
    installed = _steam_installed(sp) if sp else {}
    local = _steam_localconfig(ud)
    details = db.cache_all("steam_details")
    games: dict[int, dict] = {}
    mode = "local"
    error = None

    key = (settings.get("steam_api_key") or "").strip()
    if key and sid:
        try:
            r = net.get_json("https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/",
                             {"key": key, "steamid": sid, "include_appinfo": 1,
                              "include_played_free_games": 1, "format": "json"})
            for g in (r or {}).get("response", {}).get("games", []):
                games[g["appid"]] = {"name": g.get("name") or "", "playtime": g.get("playtime_forever", 0),
                                     "last": g.get("rtime_last_played", 0)}
            mode = "api"
            if not games:
                error = "Steam API returned no games. Is your profile's 'Game details' privacy set to Public?"
        except Exception as e:  # fall back to local data
            error = f"Steam Web API failed ({e}); using local Steam files instead."

    if mode == "local":
        ids = set(local) | set(installed)
        if ud and (ud / "config" / "librarycache").exists():
            ids |= {int(p.stem) for p in (ud / "config" / "librarycache").glob("*.json") if p.stem.isdigit()}
        for i in ids:
            games[i] = {"name": installed.get(i, ""), "playtime": local.get(i, {}).get("playtime", 0),
                        "last": local.get(i, {}).get("last", 0)}

    rows = []
    for appid, g in games.items():
        if appid in STEAM_SKIP:
            continue
        d = details.get(str(appid)) or {}
        name = g["name"] or d.get("name") or installed.get(appid) or f"Steam app {appid}"
        if STEAM_TOOL_RE.search(name):
            continue
        lc = local.get(appid, {})
        rows.append({
            "store_id": str(appid), "title": name, "norm": norm_title(name), "steam_appid": appid,
            "installed": int(appid in installed),
            "playtime_min": max(g.get("playtime", 0) or 0, lc.get("playtime", 0)),
            "last_played": max(g.get("last", 0) or 0, lc.get("last", 0)),
            "genres": [], "developer": None, "release": None,
            "cover": f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg",
            "description": None, "launch": f"steam://rungameid/{appid}",
            "store_url": f"https://store.steampowered.com/app/{appid}",
        })
    db.replace_store("steam", rows)
    return {"store": "steam", "count": len(rows), "mode": mode, "steam_id64": sid, "warning": error}


# ===================================================================== Heroic
def _load(p: Path, *keys):
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def _heroic_launch(app_name, runner):
    return f"heroic://launch?appName={quote(app_name)}&runner={runner}"


def heroic_rows(settings: dict) -> dict[str, list[dict]]:
    """Rows per store from Heroic's cache files; {} if Heroic isn't installed."""
    hp = heroic_path(settings)
    if not hp:
        return {}
    sc = hp / "store_cache"
    playtime = _load(hp / "store" / "timestamp.json") or {}
    results: dict[str, list[dict]] = {}

    def pt(app):
        t = playtime.get(app) or {}
        return int(t.get("totalPlayed") or 0), _iso_to_unix(t.get("lastPlayed"))

    # ---- GOG
    gog = _load(sc / "gog_library.json", "games") or []
    api = _load(sc / "gog_api_info.json") or {}
    rows = []
    for g in gog:
        if (g.get("install") or {}).get("is_dlc") or g.get("app_name") in ("gog-redist",) or not g.get("title"):
            continue
        a = g["app_name"]
        info = (api.get(f"gog_{a}") or {}).get("game") or {}
        genres = list((g.get("extra") or {}).get("genres") or [])
        genres += [(x.get("name") or {}).get("*") for x in info.get("genres") or []]
        genres += [(x.get("name") or {}).get("*") for x in info.get("themes") or []]
        desc = ((g.get("extra") or {}).get("about") or {}).get("description") or (info.get("summary") or {}).get("*")
        p, last = pt(a)
        rows.append({"store_id": a, "title": g["title"], "norm": norm_title(g["title"]),
                     "installed": int(bool(g.get("is_installed"))), "playtime_min": p, "last_played": last,
                     "genres": [x for x in genres if x], "developer": g.get("developer"),
                     "release": (info.get("first_release_date") or "")[:10] or None,
                     "cover": g.get("art_cover") or g.get("art_square"), "description": desc,
                     "launch": _heroic_launch(a, "gog"),
                     "store_url": f"https://www.gog.com/en/games?query={quote(g['title'])}"})
    results["gog"] = rows

    # ---- Epic (legendary)
    epic = _load(sc / "legendary_library.json", "library") or []
    rows = []
    for g in epic:
        if (g.get("install") or {}).get("is_dlc") or not g.get("title"):
            continue
        a = g["app_name"]
        p, last = pt(a)
        rows.append({"store_id": a, "title": g["title"], "norm": norm_title(g["title"]),
                     "installed": int(bool(g.get("is_installed"))), "playtime_min": p, "last_played": last,
                     "genres": [], "developer": g.get("developer"), "release": None,
                     "cover": g.get("art_cover") or g.get("art_square"),
                     "description": ((g.get("extra") or {}).get("about") or {}).get("description"),
                     "launch": _heroic_launch(a, "legendary"), "store_url": g.get("store_url")})
    results["epic"] = rows

    # ---- Amazon (nile)
    nile = _load(sc / "nile_library.json", "library") or []
    rows = []
    for g in nile:
        if (g.get("install") or {}).get("is_dlc") or not g.get("title"):
            continue
        a = g["app_name"]
        extra = g.get("extra") or {}
        p, last = pt(a)
        rows.append({"store_id": a, "title": g["title"], "norm": norm_title(g["title"]),
                     "installed": int(bool(g.get("is_installed"))), "playtime_min": p, "last_played": last,
                     "genres": extra.get("genres") or [], "developer": g.get("developer"),
                     "release": (extra.get("releaseDate") or "")[:10] or None,
                     "cover": g.get("art_cover") or g.get("art_background") or g.get("art_square"),
                     "description": g.get("description"),
                     "launch": _heroic_launch(a, "nile"), "store_url": None})
    results["amazon"] = rows
    return results


def sync_all(db: DB, settings: dict) -> list[dict]:
    out = []
    try:
        out.append(import_steam(db, settings))
    except Exception as e:
        out.append({"store": "steam", "count": 0, "warning": f"Steam import failed: {e}"})
    from . import accounts
    try:
        heroic = heroic_rows(settings)
    except Exception as e:
        heroic = {}
        out.append({"store": "heroic", "count": 0, "warning": f"Heroic import failed: {e}"})
    for store in ("gog", "epic", "amazon"):
        rows, source, warning = heroic.get(store), ("heroic" if store in heroic else None), None
        if accounts.is_connected(store):
            try:
                rows = accounts.merge_with_heroic(accounts.library(store, db), heroic.get(store) or [])
                source = "account"
            except Exception as e:
                warning = f"{store.upper() if store == 'gog' else store.title()} account import failed ({e})" + (
                    "; used Heroic's data instead." if rows is not None else "; kept the previous list.")
        if rows is None and not accounts.is_connected(store):
            rows = []  # neither Heroic nor an account (e.g. just disconnected): drop the stale list
        if rows is not None:
            db.replace_store(store, rows)
        out.append({"store": store, "count": len(rows) if rows is not None else
                    db.q("SELECT COUNT(*) n FROM entries WHERE store=?", (store,))[0]["n"],
                    "source": source, **({"warning": warning} if warning else {})})
    db.meta_set("last_sync", {"at": int(time.time()), "results": out})
    return out
