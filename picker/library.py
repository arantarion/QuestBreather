"""Merges per-store entries + cached metadata into one record per game."""
import html
import json
import re

from .db import DB
from .text import canon_genre, clean_title

STORE_ORDER = ["steam", "gog", "epic", "amazon"]
KEEP_CATEGORIES = {
    "Single-player": "Single-player", "Multi-player": "Multiplayer", "Co-op": "Co-op",
    "Online Co-op": "Online co-op", "Shared/Split Screen Co-op": "Couch co-op",
    "Shared/Split Screen": "Split screen", "Full controller support": "Controller",
    "PvP": "PvP", "MMO": "MMO",
}


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def _strip_html(s):
    if not s:
        return None
    s = re.sub(r"<br\s*/?>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()[:1200] or None


def _year(s):
    m = re.search(r"(19|20)\d\d", s or "")
    return int(m.group(0)) if m else None


def build_games(db: DB) -> list[dict]:
    entries = db.q("SELECT * FROM entries")
    states = {r["norm"]: r for r in db.q("SELECT * FROM user_state")}
    search = db.cache_all("steam_search")
    details = db.cache_all("steam_details")
    spy = db.cache_all("steamspy")
    hltb = db.cache_all("hltb")
    hltb_ids = db.cache_all("hltb_id")
    oc = db.cache_all("opencritic")

    # Resolve each entry's Steam appid.
    for e in entries:
        st = states.get(e["norm"]) or {}
        e["genres"] = json.loads(e["genres"] or "[]")
        if e["steam_appid"]:
            e["appid"] = e["steam_appid"]
        elif st.get("steam_appid_override") is not None:
            e["appid"] = st["steam_appid_override"] or None
        else:
            e["appid"] = (search.get(e["norm"]) or {}).get("appid")

    # Merge entries that share a Steam appid or a normalized title.
    uf = _UF(len(entries))
    by_app, by_norm = {}, {}
    for i, e in enumerate(entries):
        if e["appid"]:
            if e["appid"] in by_app:
                uf.union(i, by_app[e["appid"]])
            by_app[e["appid"]] = i
        if e["norm"] in by_norm:
            uf.union(i, by_norm[e["norm"]])
        by_norm[e["norm"]] = i
    groups: dict[int, list[dict]] = {}
    for i, e in enumerate(entries):
        groups.setdefault(uf.find(i), []).append(e)

    out = []
    for members in groups.values():
        members.sort(key=lambda e: STORE_ORDER.index(e["store"]))
        norms = sorted({e["norm"] for e in members})
        appids = [e["appid"] for e in members if e["appid"]]
        appid = next((e["steam_appid"] for e in members if e["steam_appid"]), appids[0] if appids else None)
        d = details.get(str(appid)) or {} if appid else {}
        if d.get("_missing"):
            d = {}
        sp = spy.get(str(appid)) or {} if appid else {}

        # user state: most recently updated among member norms
        st = max((states[n] for n in norms if n in states), key=lambda s: s.get("updated_at") or 0, default={})

        # HowLongToBeat: manual override > best automatic match among member titles
        h = None
        if st.get("hltb_id_override"):
            h = hltb_ids.get(str(st["hltb_id_override"]))
        elif st.get("hltb_id_override") is None:
            cands = [(hltb.get(n) or {}).get("best") for n in norms]
            cands = [c for c in cands if c]
            h = max(cands, key=lambda c: c.get("similarity") or 0) if cands else None
        hltb_checked = any(n in hltb for n in norms) or st.get("hltb_id_override") is not None

        o = next((oc[n] for n in norms if (oc.get(n) or {}).get("id")), None)

        title = clean_title(d.get("name")) if d.get("name") and members[0]["store"] == "steam" \
            else clean_title(members[0]["title"])
        genres = []
        for g in d.get("genres", []) + [g for e in members for g in e["genres"]]:
            cg = canon_genre(g)
            if cg and cg not in genres:
                genres.append(cg)
        cats = []
        for c in d.get("categories", []):
            if c in KEEP_CATEGORIES and KEEP_CATEGORIES[c] not in cats:
                cats.append(KEEP_CATEGORIES[c])

        release = d.get("release") or next((e["release"] for e in members if e["release"]), None)
        desc = d.get("short") or next((e["description"] for e in members if e["description"]), None)
        cover = (d.get("header") or next((e["cover"] for e in members if e["store"] != "steam" and e["cover"]), None)
                 or members[0]["cover"])

        out.append({
            "id": "|".join(f"{e['store']}:{e['store_id']}" for e in members[:1]),
            "norms": norms,
            "title": title,
            "stores": [{"store": e["store"], "id": e["store_id"], "title": e["title"], "installed": bool(e["installed"]),
                        "launch": e["launch"], "url": e["store_url"], "playtime": e["playtime_min"] or 0}
                       for e in members],
            "installed": any(e["installed"] for e in members),
            "playtime": sum(e["playtime_min"] or 0 for e in members),
            "last_played": max(e["last_played"] or 0 for e in members),
            "appid": appid,
            "steam_match": None if any(e["steam_appid"] for e in members) else
                           (search.get(norms[0]) or {}).get("name") if appid else None,
            "type": d.get("type") or ("game" if d or not appid else None),
            "genres": genres,
            "tags": sp.get("tags") or [],
            "features": cats,
            "developer": ", ".join(d.get("developers") or []) or next(
                (e["developer"] for e in members if e["developer"]), None),
            "year": _year(release),
            "release": release,
            "description": _strip_html(desc),
            "cover": cover,
            "mc": d.get("metacritic"),
            "mc_url": d.get("metacritic_url"),
            "oc": o.get("score") if o else None,
            "oc_url": o.get("url") if o else None,
            "oc_tier": o.get("tier") if o else None,
            "steam_pos": sp.get("positive"),
            "steam_neg": sp.get("negative"),
            "hltb": h,
            "hltb_checked": hltb_checked,
            "status": st.get("status") or "backlog",
            "notes": st.get("notes") or "",
            "notes_updated": st.get("updated_at"),
            "overrides": {"steam": st.get("steam_appid_override"), "hltb": st.get("hltb_id_override")},
        })
    out.sort(key=lambda g: g["title"].lower())
    return out
