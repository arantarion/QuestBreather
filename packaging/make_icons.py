"""Render the SVG logo to PNGs + a Windows .ico (run once; the results are checked in to packaging/).

Uses pywebview's web engine (WebView2 / WebKitGTK) to rasterize, so no extra tools are needed.
    python packaging/make_icons.py
"""
import base64
import io
from pathlib import Path

import webview
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent
JOBS = [("favicon.svg", [16, 24, 32, 48]), ("logo.svg", [64, 128, 256])]   # heavier strokes for tiny sizes

JS = """
(async () => {
  const out = {};
  for (const [svg, sizes] of %s) {
    const img = new Image();
    img.src = "data:image/svg+xml;base64," + svg;
    await img.decode();
    for (const s of sizes) {
      const c = document.createElement("canvas"); c.width = c.height = s;
      c.getContext("2d").drawImage(img, 0, 0, s, s);
      out[s] = c.toDataURL("image/png");
    }
  }
  window.__icons = out;
})();
true
"""


def render(window):
    jobs = [[base64.b64encode((ROOT / "web" / f).read_bytes()).decode(), sizes] for f, sizes in JOBS]
    import json
    import time
    try:
        window.evaluate_js(JS % json.dumps(jobs))
        result = None
        for _ in range(100):
            time.sleep(0.1)
            result = window.evaluate_js("window.__icons || null")
            if result:
                break
        _save(result)
    finally:
        window.destroy()


def _save(result):
    images = {}
    for size, url in result.items():
        img = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))).convert("RGBA")
        images[int(size)] = img
        if int(size) in (256, 128):
            img.save(OUT / f"icon-{size}.png")
    big = images[256]
    big.save(OUT / "icon.ico", sizes=[(s, s) for s in sorted(images)],
             append_images=[images[s] for s in sorted(images) if s != 256])
    print("wrote", OUT / "icon.ico", sorted(images))


if __name__ == "__main__":
    w = webview.create_window("icons", html="<html><body></body></html>", hidden=True)
    webview.start(render, w)
