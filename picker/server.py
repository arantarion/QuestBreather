"""Tiny local web server (stdlib only): JSON API + the static web UI."""
import json
import mimetypes
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import accounts, enrich
from . import launcher
from .config import WEB_DIR, heroic_path, load_settings, save_settings, steam_path
from .db import DB
from .importers import detect_steam_user, sync_all
from .library import build_games

db = DB()
enricher = enrich.Enricher(db)
_sync_lock = threading.Lock()


def public_settings():
    s = load_settings()
    sid, _ = detect_steam_user(s)
    return {
        "has_steam_api_key": bool(s["steam_api_key"].strip()),
        "steam_id64": s["steam_id64"], "detected_steam_id64": sid,
        "has_opencritic_key": bool(s["opencritic_rapidapi_key"].strip()),
        "opencritic_daily_limit": s["opencritic_daily_limit"],
        "steam_path": s["steam_path"], "heroic_path": s["heroic_path"],
        "detected_steam_path": str(steam_path({**s, "steam_path": ""}) or ""),
        "detected_heroic_path": str(heroic_path({**s, "heroic_path": ""}) or ""),
        "accounts": accounts.status(),
    }


def do_sync():
    with _sync_lock:
        return sync_all(db, load_settings())


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    # -- helpers
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _local_only(self):
        # Refuse requests from other websites (DNS rebinding / CSRF against localhost).
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            self._json({"error": "forbidden"}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
            self._json({"error": "forbidden"}, 403)
            return False
        return True

    # -- routes
    def do_GET(self):
        if not self._local_only():
            return
        u = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/api/games":
                return self._json({"games": build_games(db), "last_sync": db.meta_get("last_sync"),
                                   "settings": public_settings()})
            if u.path == "/api/status":
                return self._json(enricher.snapshot())
            if u.path == "/api/hello":
                return self._json({"app": launcher.APP_ID})
            if u.path == "/api/prefs":
                return self._json({"prefs": load_settings().get("ui_prefs")})
            if u.path == "/api/settings":
                return self._json(public_settings())
            if u.path == "/api/hltb_search":
                return self._json(enrich.hltb_search(qs.get("q", "")))
            if u.path == "/api/steam_search":
                return self._json(enrich.steam_search(qs.get("q", "")))
            return self._static(u.path)
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)

    def do_POST(self):
        if not self._local_only():
            return
        u = urlparse(self.path)
        try:
            if u.path == "/api/ping":
                launcher.presence.ping()
                return self._json({"ok": True})
            if u.path == "/api/bye":
                launcher.presence.bye()
                return self._json({"ok": True})
            b = self._body()
            if u.path == "/api/prefs":
                if isinstance(b.get("prefs"), dict):
                    save_settings({"ui_prefs": b["prefs"]})
                return self._json({"ok": True})
            if u.path == "/api/sync":
                return self._json({"results": do_sync()})
            if u.path == "/api/enrich":
                started = enricher.start(retry_missing=bool(b.get("retry_missing")))
                return self._json({"started": started, **enricher.snapshot()})
            if u.path == "/api/enrich/stop":
                enricher.stop()
                return self._json(enricher.snapshot())
            if u.path == "/api/state":
                db.set_state(b["norms"], {k: b[k] for k in ("status", "notes") if k in b})
                return self._json({"ok": True})
            if u.path.startswith("/api/accounts/"):
                return self._json(self._accounts(u.path.rsplit("/", 1)[-1], b))
            if u.path == "/api/match":
                return self._json(self._match(b))
            if u.path == "/api/settings":
                allowed = {k: b[k] for k in ("steam_api_key", "steam_id64", "opencritic_rapidapi_key",
                                             "opencritic_daily_limit", "steam_path", "heroic_path") if k in b}
                save_settings(allowed)
                return self._json(public_settings())
            return self._json({"error": "not found"}, 404)
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)

    def _accounts(self, action, b):
        """Store sign-in: start -> login URL, finish -> exchange pasted code, disconnect."""
        store = b.get("store")
        if store not in accounts.STORES:
            raise ValueError("unknown store")
        if action == "start":
            return {"url": accounts.LOGIN_URL[store]()}
        if action == "finish":
            try:
                res = accounts.finish(store, b.get("text", ""))
            except accounts.ApiError as e:
                raise ValueError(f"The store rejected the code ({e.status}). Codes expire after a few minutes and "
                                 "work only once – use 'Open the sign-in page again' and paste the new one.") from None
            results = do_sync()
            return {**res, "sync": results, "accounts": accounts.status()}
        if action == "disconnect":
            accounts.remove(store)
            return {"accounts": accounts.status(), "sync": do_sync()}
        raise ValueError("unknown action")

    def _match(self, b):
        """Manual correction of the Steam or HowLongToBeat match for a game."""
        norms = b["norms"]
        if "steam_appid" in b:
            v = b["steam_appid"]
            v = None if v in (None, "") else int(v)  # None = automatic, 0 = no match
            db.set_state(norms, {"steam_appid_override": v})
            if v and not db.cache_has("steam_details", v):
                db.cache_set("steam_details", v, enrich.steam_details(v))
            if v and not db.cache_has("steamspy", v):
                try:
                    db.cache_set("steamspy", v, enrich.steamspy(v))
                except Exception:
                    pass
        if "hltb_id" in b:
            v = b["hltb_id"]
            v = None if v in (None, "") else int(v)
            db.set_state(norms, {"hltb_id_override": v})
            if v and not db.cache_has("hltb_id", v):
                db.cache_set("hltb_id", v, enrich.hltb_by_id(v))
        return {"ok": True}

    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        f = (WEB_DIR / path.lstrip("/")).resolve()
        if WEB_DIR.resolve() not in f.parents or not f.is_file():
            return self._json({"error": "not found"}, 404)
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", (mimetypes.guess_type(str(f))[0] or "application/octet-stream")
                         + ("; charset=utf-8" if f.suffix in (".html", ".js", ".css") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)


def main(ui="browser", auto=True):
    """ui: "window" (own app window, quits when it's closed), "browser" (default browser, Ctrl+C to quit)
    or "none"."""
    port = int(load_settings().get("port") or 8765)
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        if launcher.is_our_server(port):              # already running: just show it again
            url = f"http://127.0.0.1:{port}/"
            print(f"Game picker is already running at {url}")
            if ui == "window":
                launcher.run_window(url) or launcher.run_browser(url, until_closed=False)
            elif ui == "browser":
                launcher.run_browser(url, until_closed=False)
            return
        print(f"Port {port} is taken by another program; using a free one.")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    url = f"http://{'127.0.0.1' if ui == 'window' else 'localhost'}:{port}/"
    print(f"Game picker running at {url}" + ("" if ui == "window" else "  (Ctrl+C to quit)"))
    if auto:
        def boot():
            print("Syncing libraries…")
            for r in do_sync():
                print(f"  {r['store']}: {r['count']} games" + (f"  WARNING: {r['warning']}" if r.get("warning") else ""))
            enricher.start()
            print("Fetching metadata in the background (resumes where it left off).")
        threading.Thread(target=boot, daemon=True).start()
    if ui == "window":
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            if not launcher.run_window(url):
                launcher.run_browser(url, until_closed=True)
        finally:
            enricher.stop()
            httpd.shutdown()
        print("Window closed – bye.")
        return
    if ui == "browser":
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        enricher.stop()
