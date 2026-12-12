"""Build the standalone packages.

    python packaging/build.py exe   ->  dist/WeekendGamePicker.exe   (run on Windows; needs requirements-build.txt)
    python packaging/build.py deb   ->  dist/weekend-game-picker_<version>_all.deb   (runs on any OS)

The .exe is a PyInstaller one-file build: Python, the app and pywebview inside, nothing to install. It opens
in a window using WebView2, which is part of Windows 10/11.

The .deb is architecture-independent: it uses the system's python3 and ships the app plus its pure-Python
dependencies (downloaded as py3-none-any wheels). The app window uses WebKitGTK through python3-gi, which
the package recommends; without it the app opens in the default browser.
"""
import gzip
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = Path(__file__).resolve().parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"
sys.path.insert(0, str(ROOT))
from picker import __version__ as VERSION  # noqa: E402

NAME = "weekend-game-picker"

# Runtime dependencies of howlongtobeatpy + pywebview, resolved for Linux/Python >= 3.10 (pywebview's GTK
# backend uses the system's PyGObject, so it isn't vendored). All of these publish pure-Python wheels.
DEB_DEPS = [
    "howlongtobeatpy", "aiohttp", "aiohappyeyeballs", "aiosignal", "async-timeout", "attrs", "frozenlist",
    "multidict", "propcache", "yarl", "idna", "beautifulsoup4", "soupsieve", "typing-extensions",
    "requests", "charset-normalizer", "urllib3", "certifi",
    "pywebview", "bottle",
]
# Pure-Python packages only published as source archives: their package folder is copied in as-is.
DEB_SDIST_DEPS = {"proxy-tools": "proxy_tools"}


def run(*cmd):
    print("+", " ".join(str(c) for c in cmd))
    subprocess.run([str(c) for c in cmd], check=True)


# ---------------------------------------------------------------------------------------------- exe
def build_exe():
    sep = ";" if os.name == "nt" else ":"
    run(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", "WeekendGamePicker", "--icon", PKG / "icon.ico",
        "--add-data", f"{ROOT / 'web'}{sep}web",
        "--exclude-module", "tkinter", "--exclude-module", "unittest", "--exclude-module", "pydoc",
        "--distpath", DIST, "--workpath", BUILD / "pyinstaller", "--specpath", BUILD,
        ROOT / "app.py")
    exe = DIST / ("WeekendGamePicker.exe" if os.name == "nt" else "WeekendGamePicker")
    print(f"\nBuilt {exe}  ({exe.stat().st_size / 1e6:.1f} MB)")


# ---------------------------------------------------------------------------------------------- deb
DESKTOP = f"""[Desktop Entry]
Type=Application
Name=Weekend Game Picker
GenericName=Game backlog picker
Comment=Pick a game from your Steam, GOG, Epic and Amazon libraries that fits the time you have
Exec={NAME}
Icon={NAME}
Terminal=false
Categories=Game;Utility;
Keywords=steam;gog;epic;heroic;backlog;howlongtobeat;
"""

LAUNCHER = f"""#!/bin/sh
exec /usr/bin/python3 /usr/lib/{NAME}/app.py "$@"
"""

POSTINST = f"""#!/bin/sh
set -e
python3 -m compileall -q /usr/lib/{NAME} >/dev/null 2>&1 || true
"""

PRERM = f"""#!/bin/sh
set -e
find /usr/lib/{NAME} -name __pycache__ -type d -prune -exec rm -rf {{}} + 2>/dev/null || true
"""


def _vendor(dest: Path):
    wheels = BUILD / "wheels"
    shutil.rmtree(wheels, ignore_errors=True)
    run(sys.executable, "-m", "pip", "download", "--quiet", "--no-deps", "--only-binary=:all:",
        "--platform", "any", "--implementation", "py", "--abi", "none", "--python-version", "3.10",
        "-d", wheels, *DEB_DEPS)
    for whl in sorted(wheels.glob("*.whl")):
        with zipfile.ZipFile(whl) as z:
            z.extractall(dest)
    sdists = BUILD / "sdists"
    shutil.rmtree(sdists, ignore_errors=True)
    run(sys.executable, "-m", "pip", "download", "--quiet", "--no-deps", "--no-binary=:all:", "-d", sdists,
        *DEB_SDIST_DEPS)
    for archive in sorted(sdists.glob("*.tar.gz")):
        with tarfile.open(archive) as t:
            for m in t.getmembers():
                parts = m.name.split("/")
                if len(parts) > 2 and parts[1] in DEB_SDIST_DEPS.values() and m.isfile() and m.name.endswith(".py"):
                    target = dest.joinpath(*parts[1:])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(t.extractfile(m).read())
    print(f"vendored {len(list(wheels.glob('*.whl')))} wheels + {len(DEB_SDIST_DEPS)} source package(s)")


def build_deb():
    stage = BUILD / "deb"
    shutil.rmtree(stage, ignore_errors=True)
    lib = stage / "usr" / "lib" / NAME
    lib.mkdir(parents=True)
    shutil.copy2(ROOT / "app.py", lib / "app.py")
    shutil.copytree(ROOT / "picker", lib / "picker", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "web", lib / "web")
    (lib / ".packaged").write_text("data lives in ~/.local/share/weekend-game-picker\n")
    _vendor(lib / "vendor")
    for p in (lib / "vendor").rglob("__pycache__"):
        shutil.rmtree(p, ignore_errors=True)

    (stage / "usr/bin").mkdir(parents=True)
    (stage / "usr/bin" / NAME).write_text(LAUNCHER, newline="\n")
    apps = stage / "usr/share/applications"
    apps.mkdir(parents=True)
    (apps / f"{NAME}.desktop").write_text(DESKTOP, newline="\n")
    icons = stage / "usr/share/icons/hicolor"
    for sub, src in (("scalable/apps", ROOT / "web/logo.svg"), ("256x256/apps", PKG / "icon-256.png"),
                     ("128x128/apps", PKG / "icon-128.png")):
        (icons / sub).mkdir(parents=True)
        shutil.copy2(src, icons / sub / f"{NAME}{src.suffix}")
    doc = stage / f"usr/share/doc/{NAME}"
    doc.mkdir(parents=True)
    shutil.copy2(ROOT / "README.md", doc / "README.md")

    executables = {f"usr/bin/{NAME}"}
    files = sorted(p for p in stage.rglob("*") if p.is_file())
    size_kb = sum(p.stat().st_size for p in files) // 1024 + 1
    md5sums = "".join(f"{hashlib.md5(p.read_bytes()).hexdigest()}  {p.relative_to(stage).as_posix()}\n"
                      for p in files)
    control = f"""Package: {NAME}
Version: {VERSION}
Architecture: all
Maintainer: Weekend Game Picker <nobody@localhost>
Installed-Size: {size_kb}
Depends: python3 (>= 3.10)
Recommends: python3-gi, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0
Section: games
Priority: optional
Description: pick a game from your library that fits your free time
 Reads your Steam library and GOG, Epic and Amazon games (via Heroic Launcher
 or a store sign-in), adds HowLongToBeat lengths and critic/user scores, and
 ranks what you can finish in the time you have. Runs locally in its own window.
"""
    now = int(time.time())

    def tar_gz(entries):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT) as t:
            for name, data, mode in entries:
                ti = tarfile.TarInfo(name)
                ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = now, 0, 0, "root", "root"
                if data is None:
                    ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                    t.addfile(ti)
                else:
                    ti.size, ti.mode = len(data), mode
                    t.addfile(ti, io.BytesIO(data))
        return buf.getvalue()

    data_entries = [("./", None, 0)]
    for p in sorted(stage.rglob("*")):
        rel = p.relative_to(stage).as_posix()
        if p.is_dir():
            data_entries.append((f"./{rel}/", None, 0))
        else:
            data_entries.append((f"./{rel}", p.read_bytes(), 0o755 if rel in executables else 0o644))
    control_entries = [("./", None, 0), ("./control", control.encode(), 0o644), ("./md5sums", md5sums.encode(), 0o644),
                       ("./postinst", POSTINST.encode(), 0o755), ("./prerm", PRERM.encode(), 0o755)]

    def ar_member(name, data):
        head = f"{name:<16}{now:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n".encode()
        return head + data + (b"\n" if len(data) % 2 else b"")

    DIST.mkdir(exist_ok=True)
    out = DIST / f"{NAME}_{VERSION}_all.deb"
    out.write_bytes(b"!<arch>\n" + ar_member("debian-binary", b"2.0\n")
                    + ar_member("control.tar.gz", tar_gz(control_entries))
                    + ar_member("data.tar.gz", tar_gz(data_entries)))
    print(f"\nBuilt {out}  ({out.stat().st_size / 1e6:.1f} MB, {len(files)} files)")


if __name__ == "__main__":
    what = sys.argv[1:] or ["exe" if os.name == "nt" else "deb"]
    for w in what:
        {"exe": build_exe, "deb": build_deb}[w]()
