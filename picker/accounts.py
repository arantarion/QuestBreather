"""Optional direct store sign-in for GOG, Epic and Amazon – for people without Heroic.

The sign-in flows mirror the open-source launchers Heroic itself uses (gogdl for GOG, legendary for Epic,
nile for Amazon): you sign in on the store's own website and paste back the URL / code it gives you, so your
password never passes through this app. Tokens are kept in data/accounts.json on this computer only and are never
sent to the browser UI.

These are the stores' private launcher APIs, not documented public ones: they can change without notice.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote, urlencode, urlparse

from .config import DATA_DIR
from .db import DB
from .net import ApiError, request_json
from .text import norm_title

ACCOUNTS_PATH = DATA_DIR / "accounts.json"
STORES = ("gog", "epic", "amazon")
_lock = threading.Lock()
_pending: dict[str, dict] = {}  # sign-in state that must survive between "start" and "finish" (Amazon PKCE)


# ------------------------------------------------------------------ storage
def _load() -> dict:
    with _lock:
        try:
            return json.loads(ACCOUNTS_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}


def _save(d: dict):
    with _lock:
        ACCOUNTS_PATH.write_text(json.dumps(d, indent=2), encoding="utf-8")
        if os.name == "posix":
            os.chmod(ACCOUNTS_PATH, 0o600)


def _put(store: str, acc: dict | None):
    d = _load()
    if acc is None:
        d.pop(store, None)
    else:
        d[store] = acc
    _save(d)


def is_connected(store: str) -> bool:
    return bool(_load().get(store, {}).get("refresh_token"))


def status() -> dict:
    d = _load()
    return {s: {"connected": bool(d.get(s, {}).get("refresh_token")), "name": d.get(s, {}).get("name"),
                "since": d.get(s, {}).get("connected_at"), "last_error": d.get(s, {}).get("last_error")}
            for s in STORES}


def disconnect(store: str):
    _put(store, None)


def _expired(acc: dict) -> bool:
    return time.time() > acc.get("expires_at", 0) - 120


def _paste_value(text: str, key: str) -> str:
    """Accepts a full redirect URL, a JSON blob or the bare value and returns the value of `key`."""
    t = (text or "").strip().strip('"').strip()
    if not t:
        raise ValueError("Nothing pasted.")
    if t.startswith("{"):
        try:
            v = json.loads(t).get(key)
            if v:
                return v
        except json.JSONDecodeError:
            pass
    if "://" in t or "?" in t:
        q = parse_qs(urlparse(t).query)
        if q.get(key):
            return q[key][0]
        raise ValueError(f"That URL doesn't contain '{key}'. Paste the address of the page you land on after signing in.")
    m = re.search(rf'"?{re.escape(key)}"?\s*:\s*"([^"]+)"?', t)
    return m.group(1) if m else t


# ====================================================================== GOG
GOG_CLIENT_ID = "46899977096215655"
GOG_CLIENT_SECRET = "9d85c43b1482497dbbce61f6e4aa173a433796eeae2ca8c5f6129f2dc4de46d9"
GOG_REDIRECT = "https://embed.gog.com/on_login_success?origin=client"


def gog_login_url() -> str:
    return "https://auth.gog.com/auth?" + urlencode({
        "client_id": GOG_CLIENT_ID, "redirect_uri": GOG_REDIRECT, "response_type": "code", "layout": "client2"})


def _gog_token(params: dict) -> dict:
    r = request_json("GET", "https://auth.gog.com/token", params={
        "client_id": GOG_CLIENT_ID, "client_secret": GOG_CLIENT_SECRET, **params})
    return {"access_token": r["access_token"], "refresh_token": r["refresh_token"],
            "expires_at": time.time() + int(r.get("expires_in", 3600)), "user_id": r.get("user_id")}


def gog_finish(text: str) -> dict:
    code = _paste_value(text, "code")
    acc = _gog_token({"grant_type": "authorization_code", "code": code, "redirect_uri": GOG_REDIRECT})
    try:
        me = request_json("GET", "https://embed.gog.com/userData.json",
                          headers={"Authorization": f"Bearer {acc['access_token']}"}) or {}
        acc["name"] = me.get("username")
    except Exception:
        acc["name"] = None
    acc["connected_at"] = int(time.time())
    _put("gog", acc)
    return acc


def _gog_access() -> str:
    acc = _load()["gog"]
    if _expired(acc):
        acc.update(_gog_token({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]}))
        _put("gog", acc)
    return acc["access_token"]


def gog_library(db: DB) -> list[dict]:
    token = _gog_access()
    owned = (request_json("GET", "https://embed.gog.com/user/data/games",
                          headers={"Authorization": f"Bearer {token}"}) or {}).get("owned", [])
    owned = [str(i) for i in owned]
    # Titles + art from the public catalogue API (50 ids per call), cached.
    todo = [i for i in owned if not db.cache_has("gog_product", i)]
    for k in range(0, len(todo), 50):
        batch = todo[k:k + 50]
        res = request_json("GET", "https://api.gog.com/products", params={"ids": ",".join(batch)}) or []
        found = {str(p["id"]): p for p in res}
        for i in batch:
            p = found.get(i)
            db.cache_set("gog_product", i, None if p is None else {
                "title": p.get("title"), "type": p.get("game_type"), "slug": p.get("slug"),
                "logo": (p.get("images") or {}).get("logo2x"), "bg": (p.get("images") or {}).get("background"),
                "url": (p.get("links") or {}).get("product_card"), "release": p.get("release_date")})
    rows = []
    for i in owned:
        p = db.cache_get("gog_product", i)
        if not p or p.get("_none") or p.get("type") != "game" or not p.get("title"):
            continue
        img = p.get("logo") or p.get("bg")
        rows.append({"store_id": i, "title": p["title"], "norm": norm_title(p["title"]), "installed": 0,
                     "playtime_min": 0, "last_played": 0, "genres": [], "developer": None,
                     "release": (p.get("release") or "")[:10] or None,
                     "cover": f"https:{img}" if img and img.startswith("//") else img, "description": None,
                     "launch": f"goggalaxy://openGameView/{i}", "store_url": p.get("url")})
    return rows


# ====================================================================== Epic
EPIC_CLIENT_ID = "34a02cf8f4414e29b15921876da36f9a"
EPIC_CLIENT_SECRET = "daafbccc737745039dffe53d94fc76cf"
EPIC_OAUTH = "https://account-public-service-prod03.ol.epicgames.com/account/api/oauth/token"
EPIC_UA = "UELauncher/11.0.1-14907503+++Portal+Release-Live Windows/10.0.19041.1.256.64bit"
EPIC_SKIP_CATEGORIES = {"addons", "digitalextras", "mods", "plugins", "engines", "applications", "software"}


def epic_login_url() -> str:
    redirect = f"https://www.epicgames.com/id/api/redirect?clientId={EPIC_CLIENT_ID}&responseType=code"
    return "https://www.epicgames.com/id/login?redirectUrl=" + quote(redirect, safe="")


def _epic_token(form: dict) -> dict:
    r = request_json("POST", EPIC_OAUTH, form={**form, "token_type": "eg1"},
                     basic=(EPIC_CLIENT_ID, EPIC_CLIENT_SECRET), headers={"User-Agent": EPIC_UA})
    return {"access_token": r["access_token"], "refresh_token": r["refresh_token"],
            "expires_at": time.time() + int(r.get("expires_in", 7200)), "account_id": r.get("account_id"),
            "name": r.get("displayName")}


def epic_finish(text: str) -> dict:
    code = _paste_value(text, "authorizationCode")
    acc = _epic_token({"grant_type": "authorization_code", "code": code})
    acc["connected_at"] = int(time.time())
    _put("epic", acc)
    return acc


def _epic_access() -> str:
    acc = _load()["epic"]
    if _expired(acc):
        acc.update(_epic_token({"grant_type": "refresh_token", "refresh_token": acc["refresh_token"]}))
        _put("epic", acc)
    return acc["access_token"]


def _epic_image(item: dict) -> str | None:
    imgs = {i.get("type"): i.get("url") for i in item.get("keyImages") or []}
    for t in ("DieselGameBox", "OfferImageWide", "DieselStoreFrontWide", "Featured", "Thumbnail", "DieselGameBoxTall"):
        if imgs.get(t):
            return imgs[t]
    return next(iter(imgs.values()), None)


def epic_library(db: DB) -> list[dict]:
    token = _epic_access()
    h = {"Authorization": f"bearer {token}", "User-Agent": EPIC_UA}
    records, cursor = [], None
    while True:
        params = {"includeMetadata": "true", **({"cursor": cursor} if cursor else {})}
        j = request_json("GET", "https://library-service.live.use1a.on.epicgames.com/library/api/public/items",
                         params=params, headers=h) or {}
        records += j.get("records", [])
        cursor = (j.get("responseMetadata") or {}).get("nextCursor")
        if not cursor:
            break
    records = [r for r in records if r.get("namespace") != "ue" and r.get("sandboxType") != "PRIVATE"
               and r.get("appName") and r.get("appName") != "1" and r.get("catalogItemId")]

    def fetch(r):
        cid = r["catalogItemId"]
        if db.cache_has("epic_catalog", cid):
            return
        try:
            j = request_json("GET", f"https://catalog-public-service-prod06.ol.epicgames.com/catalog/api/shared/"
                                    f"namespace/{r['namespace']}/bulk/items",
                             params={"id": cid, "includeDLCDetails": "true", "includeMainGameDetails": "true",
                                     "country": "US", "locale": "en"}, headers=h) or {}
        except ApiError:
            return  # try again next sync
        it = j.get(cid)
        db.cache_set("epic_catalog", cid, None if not it else {
            "title": it.get("title"), "image": _epic_image(it), "developer": it.get("developer"),
            "categories": [c.get("path") for c in it.get("categories") or []],
            "dlc": bool(it.get("mainGameItem")), "description": it.get("description")})

    with ThreadPoolExecutor(6) as ex:
        list(ex.map(fetch, records))

    rows, seen = [], set()
    for r in records:
        it = db.cache_get("epic_catalog", r["catalogItemId"])
        if not it or it.get("_none") or it.get("dlc") or not it.get("title") or r["appName"] in seen:
            continue
        cats = set(it.get("categories") or [])
        if cats and "games" not in cats and cats & EPIC_SKIP_CATEGORIES:
            continue
        seen.add(r["appName"])
        launch = (f"com.epicgames.launcher://apps/{r['namespace']}%3A{r['catalogItemId']}%3A{r['appName']}"
                  "?action=launch&silent=true")
        rows.append({"store_id": r["appName"], "title": it["title"], "norm": norm_title(it["title"]), "installed": 0,
                     "playtime_min": 0, "last_played": 0, "genres": [], "developer": it.get("developer"),
                     "release": None, "cover": it.get("image"), "description": it.get("description"),
                     "launch": launch, "store_url": None})
    return rows


# ====================================================================== Amazon
AMZ_DEVICE_TYPE = "A2UMVHOX7UP4V7"
AMZ_APP = {"app_name": "AGSLauncher for Windows", "app_version": "1.0.0"}
AMZ_UA = "com.amazon.agslauncher.win/3.0.9202.1"
AMZ_KEY_ID = "d5dc8b8b-86c8-4fc4-ae93-18c0def5314d"


def amazon_login_url() -> str:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=").decode()
    serial = uuid.uuid1().hex.upper()
    client_id = f"{serial}#{AMZ_DEVICE_TYPE}".encode("ascii").hex()
    _pending["amazon"] = {"verifier": verifier.decode(), "serial": serial, "client_id": client_id}
    return "https://amazon.com/ap/signin?" + urlencode({
        "openid.ns": "http://specs.openid.net/auth/2.0",
        "openid.claimed_id": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.identity": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.mode": "checkid_setup",
        "openid.oa2.scope": "device_auth_access",
        "openid.ns.oa2": "http://www.amazon.com/ap/ext/oauth/2",
        "openid.oa2.response_type": "code",
        "openid.oa2.code_challenge_method": "S256",
        "openid.oa2.client_id": f"device:{client_id}",
        "language": "en_US",
        "marketPlaceId": "ATVPDKIKX0DER",
        "openid.return_to": "https://www.amazon.com",
        "openid.pape.max_auth_age": 0,
        "openid.assoc_handle": "amzn_sonic_games_launcher",
        "pageId": "amzn_sonic_games_launcher",
        "openid.oa2.code_challenge": challenge,
    })


def amazon_finish(text: str) -> dict:
    p = _pending.get("amazon")
    if not p:
        raise ValueError("Sign-in session expired (the app was restarted). Click 'Connect' again.")
    code = _paste_value(text, "openid.oa2.authorization_code")
    r = request_json("POST", "https://api.amazon.com/auth/register", json_body={
        "auth_data": {"authorization_code": code, "client_domain": "DeviceLegacy", "client_id": p["client_id"],
                      "code_algorithm": "SHA-256", "code_verifier": p["verifier"],
                      "use_global_authentication": False},
        "registration_data": {**AMZ_APP, "device_model": "Windows", "device_name": None,
                              "device_serial": p["serial"], "device_type": AMZ_DEVICE_TYPE, "domain": "Device",
                              "os_version": "10.0.19044.0"},
        "requested_extensions": ["customer_info", "device_info"],
        "requested_token_type": ["bearer", "mac_dms"],
        "user_context_map": {},
    })
    ok = ((r or {}).get("response") or {}).get("success") or {}
    bearer = (ok.get("tokens") or {}).get("bearer") or {}
    if not bearer.get("refresh_token"):
        raise ValueError(f"Amazon didn't accept the sign-in: {json.dumps(r)[:300]}")
    ext = ok.get("extensions") or {}
    acc = {"access_token": bearer["access_token"], "refresh_token": bearer["refresh_token"],
           "expires_at": time.time() + int(bearer.get("expires_in", 3600)),
           "device_serial": (ext.get("device_info") or {}).get("device_serial_number") or p["serial"],
           "name": (ext.get("customer_info") or {}).get("given_name"), "connected_at": int(time.time())}
    _pending.pop("amazon", None)
    _put("amazon", acc)
    return acc


def _amazon_access() -> dict:
    acc = _load()["amazon"]
    if _expired(acc):
        r = request_json("POST", "https://api.amazon.com/auth/token", json_body={
            "source_token": acc["refresh_token"], "source_token_type": "refresh_token",
            "requested_token_type": "access_token", **AMZ_APP})
        acc["access_token"], acc["expires_at"] = r["access_token"], time.time() + int(r.get("expires_in", 3600))
        _put("amazon", acc)
    return acc


def _amazon_disconnect_remote():
    acc = _load().get("amazon")
    if not acc:
        return
    try:
        request_json("POST", "https://api.amazon.com/auth/deregister",
                     headers={"Authorization": f"bearer {_amazon_access()['access_token']}"},
                     json_body={"request_metadata": AMZ_APP})
    except Exception:
        pass


def amazon_library(db: DB) -> list[dict]:
    acc = _amazon_access()
    headers = {"X-Amz-Target": "com.amazon.animusdistributionservice.entitlement.AnimusEntitlementsService.GetEntitlements",
               "x-amzn-token": acc["access_token"], "UserAgent": AMZ_UA, "User-Agent": AMZ_UA,
               "Content-Encoding": "amz-1.0"}
    hw = hashlib.sha256(acc["device_serial"].encode()).hexdigest().upper()
    ents, token = [], None
    while True:
        j = request_json("POST", "https://gaming.amazon.com/api/distribution/entitlements", headers=headers,
                         json_body={"Operation": "GetEntitlements", "clientId": "Sonic", "syncPoint": None,
                                    "nextToken": token, "maxResults": 50, "productIdFilter": None,
                                    "keyId": AMZ_KEY_ID, "hardwareHash": hw}) or {}
        ents += j.get("entitlements", [])
        token = j.get("nextToken")
        if not token:
            break
    rows, seen = [], set()
    for e in ents:
        p = e.get("product") or {}
        pid, title = p.get("id"), p.get("title")
        if not pid or not title or pid in seen:
            continue
        seen.add(pid)
        pd = p.get("productDetail") or {}
        d = pd.get("details") or {}
        rows.append({"store_id": pid, "title": title, "norm": norm_title(title), "installed": 0,
                     "playtime_min": 0, "last_played": 0, "genres": d.get("genres") or [],
                     "developer": d.get("developer"), "release": (d.get("releaseDate") or "")[:10] or None,
                     "cover": d.get("backgroundUrl2") or d.get("backgroundUrl1") or pd.get("iconUrl") or d.get("logoUrl"),
                     "description": d.get("shortDescription"), "launch": f"amazon-games://play/{pid}",
                     "store_url": None})
    return rows


# ====================================================================== dispatch
LOGIN_URL = {"gog": gog_login_url, "epic": epic_login_url, "amazon": amazon_login_url}
FINISH = {"gog": gog_finish, "epic": epic_finish, "amazon": amazon_finish}
LIBRARY = {"gog": gog_library, "epic": epic_library, "amazon": amazon_library}


def library(store: str, db: DB) -> list[dict]:
    try:
        rows = LIBRARY[store](db)
    except Exception as e:
        acc = _load().get(store)
        if acc is not None:
            acc["last_error"] = str(e)[:300]
            _put(store, acc)
        raise
    acc = _load().get(store)
    if acc is not None and acc.get("last_error"):
        acc.pop("last_error")
        _put(store, acc)
    return rows


def finish(store: str, text: str) -> dict:
    acc = FINISH[store](text)
    return {"connected": True, "name": acc.get("name")}


def remove(store: str):
    if store == "amazon":
        _amazon_disconnect_remote()
    disconnect(store)


def merge_with_heroic(account_rows: list[dict], heroic_rows: list[dict]) -> list[dict]:
    """Account data is the source of truth for *what you own*; Heroic (if present) adds installed state,
    playtime and working launch links for the games it knows."""
    by_id = {r["store_id"]: r for r in heroic_rows or []}
    out = []
    for r in account_rows:
        h = by_id.get(r["store_id"])
        if h:
            r = dict(r, installed=h["installed"], playtime_min=h["playtime_min"], last_played=h["last_played"],
                     launch=h["launch"], cover=r["cover"] or h["cover"], genres=r["genres"] or h["genres"],
                     description=r["description"] or h["description"], release=r["release"] or h["release"],
                     developer=r["developer"] or h["developer"], store_url=r["store_url"] or h["store_url"])
        out.append(r)
    return out
