"""How the UI is shown: a native app window (pywebview), the default browser, or nothing.

The app window uses the system's web engine — WebView2 on Windows (part of Windows 10/11), WebKitGTK on
Linux, WKWebView on macOS — so no browser has to be bundled. If that isn't available the default browser
is used instead, and the server quits a minute after the last tab is closed (the page pings it).
"""
import json
import sys
import threading
import time
import urllib.request
import webbrowser

from .config import DATA_DIR

TITLE = "Weekend Game Picker"
APP_ID = "weekend-game-picker"


class Presence:
    """Tracks whether any browser tab still has the app open (only used when there is no app window)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.last_ping = 0.0
        self.bye_at = 0.0

    def ping(self):
        with self.lock:
            self.last_ping, self.bye_at = time.time(), 0.0

    def bye(self):
        with self.lock:
            self.bye_at = time.time()


presence = Presence()


def is_our_server(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/hello", timeout=2) as r:
            return json.loads(r.read()).get("app") == APP_ID
    except Exception:
        return False


def run_window(url: str) -> bool:
    """Show the app in its own window and block until it's closed. False if no window could be shown."""
    try:
        import webview  # pywebview
    except Exception as e:
        print(f"App window not available ({e}); using the browser.")
        return False
    try:
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True   # store pages, sign-in pages → real browser
        win = webview.create_window(TITLE, url, width=1440, height=920, min_size=(900, 600),
                                    background_color="#0f1115", text_select=True)
        if sys.platform == "win32":
            win.events.before_show += lambda: _dark_title_bar(win)
        webview.start(gui="edgechromium" if sys.platform == "win32" else None, private_mode=False,
                      storage_path=str(DATA_DIR / "webview"))
        return True
    except Exception as e:
        print(f"Couldn't open the app window ({type(e).__name__}: {e}); using the browser.")
        return False


def _dark_title_bar(win):
    """Match the app's dark theme in the Windows title bar (Windows 10 20H1+ / 11). Cosmetic, never fatal."""
    try:
        import ctypes
        hwnd = int(win.native.Handle.ToInt64())
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), ctypes.sizeof(on))       # immersive dark mode
        caption = ctypes.c_int(0x0015110F)                                              # #0f1115 as COLORREF
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))  # Win11 only
    except Exception as e:
        print(f"(dark title bar not applied: {e})")


def run_browser(url: str, until_closed: bool):
    """Open the default browser. With until_closed, block until no tab has had the app open for a while."""
    webbrowser.open(url)
    if not until_closed:
        return
    started = time.time()
    while True:
        time.sleep(2)
        now = time.time()
        with presence.lock:
            last, bye = presence.last_ping, presence.bye_at
        if not last:
            if now - started > 300:           # the page never loaded
                return
        elif bye and now - bye > 60:          # tab closed and no other tab pinged since
            return
        elif now - last > 15 * 60:            # tab frozen/discarded or the browser was closed
            return
