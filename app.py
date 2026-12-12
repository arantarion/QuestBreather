"""Start the game picker.

    python app.py              open in the default browser (Ctrl+C to quit)
    python app.py --window     open in its own app window; quits when the window is closed
    python app.py --no-browser just run the server
    python app.py --no-sync    don't sync libraries / fetch metadata on start (for testing)

Packaged builds (the .exe and the .deb) default to --window.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if (HERE / "vendor").is_dir():                    # the .deb ships its pure-Python dependencies here
    sys.path.insert(0, str(HERE / "vendor"))


def _fail(msg: str):
    """Show a startup error even when there's no console (windowed .exe)."""
    print(msg, file=sys.stderr)
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, msg, "Weekend Game Picker", 0x10)


def run():
    from picker.config import DATA_DIR, PACKAGED

    if sys.stdout is None or sys.stderr is None:   # windowed .exe: no console, so log to a file instead
        log = open(DATA_DIR / "app.log", "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log
    args = sys.argv[1:]
    if "--no-browser" in args:
        ui = "none"
    elif "--window" in args or (PACKAGED and "--browser" not in args):
        ui = "window"
    else:
        ui = "browser"
    from picker.server import main
    main(ui=ui, auto="--no-sync" not in args)


if __name__ == "__main__":
    try:
        run()
    except Exception as e:
        import traceback
        traceback.print_exc()
        _fail(f"Weekend Game Picker couldn't start:\n\n{type(e).__name__}: {e}")
        sys.exit(1)
