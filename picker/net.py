"""Small HTTP helper with per-host pacing and polite back-off on 429s."""
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) game-picker/1.0"

# Minimum seconds between requests per host (public, unauthenticated endpoints).
_PACE = {
    "store.steampowered.com": 1.6,   # ~200 requests / 5 min
    "steamspy.com": 1.1,
    "opencritic-api.p.rapidapi.com": 1.2,
}
_last: dict[str, float] = {}
_locks: dict[str, threading.Lock] = {}
_glock = threading.Lock()


class RateLimited(Exception):
    pass


def _pace(host: str):
    with _glock:
        lock = _locks.setdefault(host, threading.Lock())
    with lock:
        wait = _PACE.get(host, 0.3) - (time.time() - _last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        _last[host] = time.time()


class ApiError(Exception):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} from {urllib.parse.urlparse(url).hostname}: {body[:300]}")
        self.status, self.body = status, body


def request_json(method: str, url: str, params: dict | None = None, form: dict | None = None,
                 json_body=None, headers: dict | None = None, basic: tuple[str, str] | None = None, timeout=25):
    """One-shot request for authenticated store APIs (no pacing/retries). Raises ApiError with the body on HTTP errors."""
    import base64
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    h = {"User-Agent": UA, "Accept": "application/json"}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif json_body is not None:
        data = json.dumps(json_body).encode()
        h["Content-Type"] = "application/json"
    if basic:
        h["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode("utf-8", "replace"), url) from None
    return json.loads(body) if body.strip() else None


def get_json(url: str, params: dict | None = None, headers: dict | None = None,
             timeout=25, retries=3, stop: threading.Event | None = None):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    host = urllib.parse.urlparse(url).hostname or ""
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    for attempt in range(retries + 1):
        _pace(host)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                body = r.read()
            if not body.strip():
                return None
            return json.loads(body)
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < retries:
                backoff = 60 * (attempt + 1)
                for _ in range(backoff):
                    if stop is not None and stop.is_set():
                        raise
                    time.sleep(1)
                continue
            if e.code in (429,):
                raise RateLimited(url) from e
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
                continue
            raise
        except json.JSONDecodeError:
            return None
