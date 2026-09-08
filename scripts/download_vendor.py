"""Vendor downloader (python urllib — works where Windows schannel fails)."""
from __future__ import annotations

import pathlib
import ssl
import urllib.request

DEST = pathlib.Path(__file__).resolve().parent.parent / "static" / "vendor"

FILES = {
    "bootstrap/css/bootstrap.min.css": [
        "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css",
        "https://unpkg.com/bootstrap@5.3.3/dist/css/bootstrap.min.css",
    ],
    "bootstrap/js/bootstrap.bundle.min.js": [
        "https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
        "https://unpkg.com/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
    ],
    "echarts/echarts.min.js": [
        "https://cdn.jsdelivr.net/npm/echarts@5.5.1/dist/echarts.min.js",
        "https://unpkg.com/echarts@5.5.1/dist/echarts.min.js",
    ],
    "icons/bootstrap-icons.min.css": [
        "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
        "https://unpkg.com/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
    ],
    "icons/fonts/bootstrap-icons.woff2": [
        "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/fonts/bootstrap-icons.woff2",
        "https://unpkg.com/bootstrap-icons@1.11.3/font/fonts/bootstrap-icons.woff2",
    ],
    "xterm/xterm.css": [
        "https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.css",
        "https://unpkg.com/@xterm/xterm@5.5.0/css/xterm.css",
    ],
    "xterm/xterm.js": [
        "https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.min.js",
        "https://unpkg.com/@xterm/xterm@5.5.0/lib/xterm.min.js",
    ],
    "xterm/addon-fit.js": [
        "https://cdn.jsdelivr.net/npm/@xterm/addon-fit@0.10.0/lib/addon-fit.min.js",
        "https://unpkg.com/@xterm/addon-fit@0.10.0/lib/addon-fit.min.js",
    ],
}


def main() -> None:
    ctx = ssl.create_default_context()
    for rel, urls in FILES.items():
        target = DEST / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        ok = False
        for url in urls:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "lunadash/0.1"})
                data = urllib.request.urlopen(req, timeout=30, context=ctx).read()
                target.write_bytes(data)
                print(f"OK  {rel} ({len(data)} bytes)")
                ok = True
                break
            except Exception as exc:  # noqa: BLE001
                print(f"FAIL {url}: {exc}")
        if not ok:
            print(f"ALL-FAILED {rel}")


if __name__ == "__main__":
    main()
