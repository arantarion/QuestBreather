"""SQLite storage: library entries, API response cache, and your per-game state."""
import json
import sqlite3
import threading
import time

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries(
  store TEXT NOT NULL,          -- steam | gog | epic | amazon
  store_id TEXT NOT NULL,
  title TEXT NOT NULL,
  norm TEXT NOT NULL,           -- normalized title, used for matching/merging
  steam_appid INTEGER,          -- native appid for Steam entries
  installed INTEGER DEFAULT 0,
  playtime_min INTEGER DEFAULT 0,
  last_played INTEGER DEFAULT 0, -- unix seconds
  genres TEXT DEFAULT '[]',
  developer TEXT,
  release TEXT,
  cover TEXT,
  description TEXT,
  launch TEXT,
  store_url TEXT,
  PRIMARY KEY(store, store_id)
);
CREATE TABLE IF NOT EXISTS cache(
  kind TEXT NOT NULL, key TEXT NOT NULL, data TEXT, fetched_at INTEGER,
  PRIMARY KEY(kind, key)
);
CREATE TABLE IF NOT EXISTS user_state(
  norm TEXT PRIMARY KEY,
  status TEXT,                  -- backlog | playing | finished | dropped | hidden | wishlist
  notes TEXT,
  steam_appid_override INTEGER, -- 0 = "no steam match"
  hltb_id_override INTEGER,     -- 0 = "no hltb match"
  updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""


class DB:
    def __init__(self, path=DB_PATH):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def x(self, sql, args=()):
        with self.lock:
            self.conn.execute(sql, args)
            self.conn.commit()

    # ---- entries -------------------------------------------------------
    def replace_store(self, store: str, rows: list[dict]):
        cols = ["store", "store_id", "title", "norm", "steam_appid", "installed", "playtime_min",
                "last_played", "genres", "developer", "release", "cover", "description", "launch", "store_url"]
        with self.lock:
            self.conn.execute("DELETE FROM entries WHERE store=?", (store,))
            for r in rows:
                r = dict(r, store=store)
                r["genres"] = json.dumps(r.get("genres") or [])
                self.conn.execute(
                    f"INSERT OR REPLACE INTO entries({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                    [r.get(c) for c in cols])
            self.conn.commit()

    # ---- cache ---------------------------------------------------------
    def cache_get(self, kind, key):
        rows = self.q("SELECT data, fetched_at FROM cache WHERE kind=? AND key=?", (kind, str(key)))
        if not rows:
            return None
        return json.loads(rows[0]["data"]) if rows[0]["data"] is not None else {"_none": True}

    def cache_has(self, kind, key):
        return bool(self.q("SELECT 1 FROM cache WHERE kind=? AND key=?", (kind, str(key))))

    def cache_set(self, kind, key, data):
        self.x("INSERT OR REPLACE INTO cache(kind,key,data,fetched_at) VALUES(?,?,?,?)",
               (kind, str(key), json.dumps(data) if data is not None else None, int(time.time())))

    def cache_all(self, kind) -> dict:
        out = {}
        for r in self.q("SELECT key, data FROM cache WHERE kind=?", (kind,)):
            out[r["key"]] = json.loads(r["data"]) if r["data"] is not None else None
        return out

    def cache_delete(self, kind, key=None):
        if key is None:
            self.x("DELETE FROM cache WHERE kind=?", (kind,))
        else:
            self.x("DELETE FROM cache WHERE kind=? AND key=?", (kind, str(key)))

    # ---- user state ----------------------------------------------------
    def set_state(self, norms: list[str], fields: dict):
        allowed = {"status", "notes", "steam_appid_override", "hltb_id_override"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return
        now = int(time.time())
        with self.lock:
            for n in norms:
                self.conn.execute("INSERT OR IGNORE INTO user_state(norm) VALUES(?)", (n,))
                sets = ", ".join(f"{k}=?" for k in fields) + ", updated_at=?"
                self.conn.execute(f"UPDATE user_state SET {sets} WHERE norm=?", [*fields.values(), now, n])
            self.conn.commit()

    def meta_get(self, key, default=None):
        r = self.q("SELECT value FROM meta WHERE key=?", (key,))
        return json.loads(r[0]["value"]) if r else default

    def meta_set(self, key, value):
        self.x("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, json.dumps(value)))
