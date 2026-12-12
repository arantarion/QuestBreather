"""Background enrichment: Steam store match + details, SteamSpy tags/reviews, HowLongToBeat, OpenCritic.

Everything is cached in SQLite, so the job can be stopped and resumed at any time and only
fetches what is missing.
"""
import threading
import time
import traceback
from datetime import date

from . import net
from .db import DB
from .importers import import_steam
from .config import load_settings
from .text import clean_title, norm_title, search_queries, similarity

PLACEHOLDER = "Steam app "


# ----------------------------------------------------------------- fetchers
def steam_search(title: str, stop=None) -> dict:
    q = clean_title(title)
    r = net.get_json("https://store.steampowered.com/api/storesearch/",
                     {"term": q, "l": "english", "cc": "US"}, stop=stop) or {}
    cands = []
    nq = norm_title(q)
    for it in r.get("items", [])[:10]:
        if it.get("type") != "app":
            continue
        score = similarity(q, it["name"])
        nn = norm_title(it["name"])
        # "Fallout 2" vs "Fallout 2: A Post Nuclear Role Playing Game"
        if nn.startswith(nq + " ") and len(nq.split()) >= 2 and score < 0.9:
            score = 0.9
        cands.append({"appid": it["id"], "name": it["name"], "score": round(score, 3)})
    cands.sort(key=lambda c: -c["score"])
    best = cands[0] if cands and cands[0]["score"] >= 0.86 else None
    return {"appid": best["appid"] if best else None, "name": best["name"] if best else None,
            "score": best["score"] if best else None, "query": q, "candidates": cands[:6]}


def steam_details(appid: int, stop=None) -> dict | None:
    r = net.get_json("https://store.steampowered.com/api/appdetails",
                     {"appids": appid, "l": "english", "cc": "us"}, stop=stop) or {}
    x = r.get(str(appid)) or {}
    if not x.get("success"):
        return {"_missing": True}
    d = x.get("data") or {}
    return {
        "name": d.get("name"), "type": d.get("type"),
        "genres": [g["description"] for g in d.get("genres", [])],
        "categories": [c["description"] for c in d.get("categories", [])],
        "metacritic": (d.get("metacritic") or {}).get("score"),
        "metacritic_url": (d.get("metacritic") or {}).get("url"),
        "release": (d.get("release_date") or {}).get("date"),
        "header": d.get("header_image"), "short": d.get("short_description"),
        "developers": d.get("developers"), "is_free": d.get("is_free"),
        "controller": d.get("controller_support"),
    }


def steamspy(appid: int, stop=None) -> dict | None:
    r = net.get_json("https://steamspy.com/api.php", {"request": "appdetails", "appid": appid}, stop=stop) or {}
    tags = r.get("tags") or {}
    if isinstance(tags, list):
        tags = {}
    return {"positive": r.get("positive") or 0, "negative": r.get("negative") or 0,
            "tags": [k for k, _ in sorted(tags.items(), key=lambda kv: -kv[1])][:20],
            "median_forever": r.get("median_forever") or 0}


def _hltb_entry(e) -> dict:
    return {"id": e.game_id, "name": e.game_name, "main": e.main_story or None, "extra": e.main_extra or None,
            "comp": e.completionist or None, "rating": e.review_score or None, "image": e.game_image_url,
            "similarity": round(e.similarity or 0, 3), "year": e.release_world, "type": e.game_type}


_hltb_lock = threading.Lock()  # the library shares one HTTP session/token across calls


def _hltb_call(fn):
    """The library returns None when a request failed (vs. [] for 'no results'): retry, then raise."""
    with _hltb_lock:
        for attempt in range(3):
            try:
                r = fn()
            except Exception:
                r = None
            if r is not None:
                time.sleep(0.5)
                return r
            time.sleep(5 * (attempt + 1))
    raise RuntimeError("HowLongToBeat request failed")


def hltb_search(title: str) -> dict:
    from howlongtobeatpy import HowLongToBeat
    first = None
    for n, q in enumerate(search_queries(title)):   # e.g. "Wild Hunt — Remastered" fails: every word must match
        res = _hltb_call(lambda: HowLongToBeat(0.3).search(q))
        cands = [_hltb_entry(e) for e in res]
        for c in cands:
            c["similarity"] = max(c["similarity"], round(similarity(q, c["name"] or ""), 3))
        cands.sort(key=lambda c: (-c["similarity"], c["type"] != "game", c["main"] is None))
        # The fallback query (re-release word dropped) is short, so a loose match there is often another game
        # ("DOOM II" → "Doom II RPG"): only accept a near-exact name for it.
        best = cands[0] if cands and cands[0]["similarity"] >= (0.75 if n == 0 else 0.92) else None
        result = {"best": best, "query": q, "candidates": cands[:6]}
        if best:
            return result
        if first is None or (not first["candidates"] and cands):
            first = result
    return first


def hltb_by_id(hid: int) -> dict | None:
    from howlongtobeatpy import HowLongToBeat
    e = _hltb_call(lambda: HowLongToBeat().search_from_id(int(hid)))
    return _hltb_entry(e) if e else None


OC_HOST = "opencritic-api.p.rapidapi.com"


def opencritic(title: str, key: str, stop=None) -> dict:
    h = {"X-RapidAPI-Key": key, "X-RapidAPI-Host": OC_HOST}
    q = search_queries(title)[0]
    res = net.get_json(f"https://{OC_HOST}/game/search", {"criteria": q}, headers=h, stop=stop) or []
    best = None
    for it in res[:8]:
        s = similarity(q, it.get("name", ""))
        if s >= 0.86 and (best is None or s > best[0]):
            best = (s, it)
    if not best:
        return {"id": None, "query": q}
    g = net.get_json(f"https://{OC_HOST}/game/{best[1]['id']}", headers=h, stop=stop) or {}
    score = g.get("topCriticScore")
    return {"id": best[1]["id"], "name": g.get("name") or best[1].get("name"),
            "score": round(score) if isinstance(score, (int, float)) and score > 0 else None,
            "pct_recommended": g.get("percentRecommended"), "tier": g.get("tier"),
            "reviews": g.get("numTopCriticReviews"), "url": g.get("url")}


# ----------------------------------------------------------------- job
class Enricher:
    def __init__(self, db: DB):
        self.db = db
        self.stop_evt = threading.Event()
        self.threads: list[threading.Thread] = []
        self.status = {}
        self.errors: list[str] = []
        self._steam_done = threading.Event()
        self._lock = threading.Lock()

    # status helpers
    def running(self):
        return any(t.is_alive() for t in self.threads)

    def _set(self, worker, **kw):
        with self._lock:
            self.status.setdefault(worker, {}).update(kw)

    def _err(self, msg):
        with self._lock:
            self.errors = (self.errors + [f"{time.strftime('%H:%M:%S')} {msg}"])[-15:]

    def snapshot(self):
        with self._lock:
            return {"running": self.running(), "workers": {k: dict(v) for k, v in self.status.items()},
                    "errors": list(self.errors)}

    def start(self, retry_missing=False):
        if self.running():
            return False
        self.stop_evt.clear()
        self._steam_done.clear()
        self.status, self.errors = {}, []
        if retry_missing:
            self.db.x("DELETE FROM cache WHERE data IS NULL")
            self.db.x("DELETE FROM cache WHERE kind='steam_search' AND data LIKE '%\"appid\": null%'")
            self.db.x("DELETE FROM cache WHERE kind='hltb' AND data LIKE '%\"best\": null%'")
            self.db.x("DELETE FROM cache WHERE kind='opencritic' AND data LIKE '%\"id\": null%'")
        workers = [("steam", self._run_steam), ("steamspy", self._run_steamspy), ("hltb", self._run_hltb)]
        if (load_settings().get("opencritic_rapidapi_key") or "").strip():
            workers.append(("opencritic", self._run_opencritic))
        self.threads = [threading.Thread(target=self._guard, args=(n, f), daemon=True, name=n) for n, f in workers]
        for t in self.threads:
            t.start()
        return True

    def stop(self):
        self.stop_evt.set()

    def _guard(self, name, fn):
        self._set(name, state="running", done=0, total=0, current="")
        try:
            fn()
            self._set(name, state="stopped" if self.stop_evt.is_set() else "done", current="")
        except Exception as e:
            self._err(f"{name}: {e}")
            traceback.print_exc()
            self._set(name, state="error", current=str(e)[:200])
        finally:
            if name == "steam":
                self._steam_done.set()

    # --- work lists
    def _entries(self):
        return self.db.q("SELECT store, store_id, title, norm, steam_appid FROM entries")

    def _overrides(self):
        return {r["norm"]: r for r in self.db.q("SELECT * FROM user_state")}

    def _appids(self):
        """All Steam appids we know of: native + matched + overrides."""
        ov = self._overrides()
        search = self.db.cache_all("steam_search")
        ids = []
        for e in self._entries():
            o = ov.get(e["norm"], {}).get("steam_appid_override")
            if e["steam_appid"]:
                ids.append(e["steam_appid"])
            elif o is not None:
                if o:
                    ids.append(o)
            elif (search.get(e["norm"]) or {}).get("appid"):
                ids.append(search[e["norm"]]["appid"])
        seen, out = set(), []
        for i in ids:
            if i not in seen:
                seen.add(i)
                out.append(i)
        return out

    # --- workers
    def _run_steam(self):
        ov = self._overrides()
        entries = self._entries()
        # 1) details for native Steam games first (gives names to placeholder entries)
        native = [e["steam_appid"] for e in entries if e["steam_appid"]]
        # 2) store search for games from other stores
        todo_search = {}
        for e in entries:
            if e["store"] != "steam" and e["norm"] not in todo_search \
                    and ov.get(e["norm"], {}).get("steam_appid_override") is None \
                    and not self.db.cache_has("steam_search", e["norm"]):
                todo_search[e["norm"]] = e["title"]
        native_todo = [a for a in native if not self.db.cache_has("steam_details", a)]
        total = len(native_todo) + len(todo_search)
        self._set("steam", total=total, done=0, label="Steam store: match + details")
        done = 0
        for appid in native_todo:
            if self.stop_evt.is_set():
                return
            self._set("steam", current=f"app {appid}")
            self._fetch_details(appid)
            done += 1
            self._set("steam", done=done)
        if native_todo:
            import_steam(self.db, load_settings())  # rename "Steam app 123" placeholders
        for norm, title in todo_search.items():
            if self.stop_evt.is_set():
                return
            self._set("steam", current=title)
            try:
                res = steam_search(title, stop=self.stop_evt)
                self.db.cache_set("steam_search", norm, res)
                if res.get("appid") and not self.db.cache_has("steam_details", res["appid"]):
                    self._fetch_details(res["appid"])
            except Exception as e:
                self._err(f"steam search '{title}': {e}")
            done += 1
            self._set("steam", done=done)

    def _fetch_details(self, appid):
        try:
            self.db.cache_set("steam_details", appid, steam_details(appid, stop=self.stop_evt))
        except Exception as e:
            self._err(f"steam details {appid}: {e}")

    def _run_steamspy(self):
        done = 0
        while not self.stop_evt.is_set():
            details = self.db.cache_all("steam_details")
            todo = [a for a in self._appids() if not self.db.cache_has("steamspy", a)
                    and (details.get(str(a)) or {}).get("type") in ("game", None)
                    and not (details.get(str(a)) or {}).get("_missing")]
            # wait for details where we don't have them yet
            todo = [a for a in todo if str(a) in details]
            self._set("steamspy", total=done + len(todo), label="SteamSpy: user reviews + tags")
            if not todo:
                if self._steam_done.is_set():
                    return
                self._set("steamspy", current="waiting for Steam matches…")
                time.sleep(3)
                continue
            for a in todo:
                if self.stop_evt.is_set():
                    return
                self._set("steamspy", current=(details.get(str(a)) or {}).get("name") or str(a))
                try:
                    self.db.cache_set("steamspy", a, steamspy(a, stop=self.stop_evt))
                except Exception as e:
                    self._err(f"steamspy {a}: {e}")
                    self.db.cache_set("steamspy", a, None)
                done += 1
                self._set("steamspy", done=done)

    def _hltb_todo(self):
        details = self.db.cache_all("steam_details")
        ov = self._overrides()
        todo = {}
        for e in self._entries():
            title = e["title"]
            if title.startswith(PLACEHOLDER):
                continue  # wait until Steam tells us its name
            if e["steam_appid"] and (details.get(str(e["steam_appid"])) or {}).get("type") not in ("game", None):
                continue  # tools, soundtracks, demos...
            n = e["norm"]
            if n in todo or ov.get(n, {}).get("hltb_id_override") is not None or self.db.cache_has("hltb", n):
                continue
            todo[n] = title
        return todo

    def _run_hltb(self):
        done = 0
        failures = 0
        while not self.stop_evt.is_set():
            todo = self._hltb_todo()
            self._set("hltb", total=done + len(todo), label="HowLongToBeat: play times")
            if not todo:
                if self._steam_done.is_set():
                    return
                self._set("hltb", current="waiting for Steam game names…")
                time.sleep(3)
                continue
            for norm, title in todo.items():
                if self.stop_evt.is_set():
                    return
                self._set("hltb", current=title)
                try:
                    self.db.cache_set("hltb", norm, hltb_search(title))
                    failures = 0
                except Exception as e:
                    failures += 1
                    self._err(f"hltb '{title}': {e}")
                    if failures >= 8:
                        raise RuntimeError("HowLongToBeat keeps failing; try again later "
                                           "(or update: pip install -U howlongtobeatpy)")
                    time.sleep(5 * failures)
                done += 1
                self._set("hltb", done=done)
                time.sleep(0.8)

    def _run_opencritic(self):
        s = load_settings()
        key = s["opencritic_rapidapi_key"].strip()
        limit = int(s.get("opencritic_daily_limit") or 20)
        today = date.today().isoformat()
        used = self.db.meta_get("oc_used", {})
        used = used if used.get("day") == today else {"day": today, "n": 0}
        details = self.db.cache_all("steam_details")
        search = self.db.cache_all("steam_search")
        # Prioritise games without a Metacritic score from Steam.
        todo, seen = [], set()
        for e in self._entries():
            n = e["norm"]
            if n in seen or e["title"].startswith(PLACEHOLDER) or self.db.cache_has("opencritic", n):
                continue
            seen.add(n)
            appid = e["steam_appid"] or (search.get(n) or {}).get("appid")
            has_mc = bool((details.get(str(appid)) or {}).get("metacritic")) if appid else False
            todo.append((has_mc, n, e["title"]))
        todo.sort()
        self._set("opencritic", total=min(len(todo), max(0, (limit - used["n"]) // 2)),
                  done=0, label=f"OpenCritic ({limit // 2} games/day)")
        done = 0
        for _, norm, title in todo:
            if self.stop_evt.is_set() or used["n"] + 2 > limit:
                break
            self._set("opencritic", current=title)
            try:
                res = opencritic(title, key, stop=self.stop_evt)
                used["n"] += 2 if res.get("id") else 1
                self.db.cache_set("opencritic", norm, res)
            except Exception as e:
                used["n"] += 1
                self._err(f"opencritic '{title}': {e}")
                if "403" in str(e) or "401" in str(e):
                    break
            self.db.meta_set("oc_used", used)
            done += 1
            self._set("opencritic", done=done)
