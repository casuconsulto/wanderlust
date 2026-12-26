#!/usr/bin/env python3
"""Vendor the shared casu theme set into this repo.

Regenerates public/themes.css (hub-language adapter), public/material.css,
and server/wanderlust/boot.py (pre-paint boot snippet) from the themes
repo / endpoint. Run from a checkout that has ~/workspace/themes, or set
THEMES_DIR. Generated files carry their own headers; do not hand-edit.
"""
import os
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
THEMES_DIR = os.environ.get("THEMES_DIR", os.path.expanduser("~/workspace/themes"))
OFFERED = ["hub", "phosphor", "terminal", "bbs", "classic", "midnight", "paper", "studio"]
# preferred font slugs of the offered themes (classic = system, no file)
FONT_FILES = [
    "gohufont-regular-14px-square.woff2", "gohufont-bold-14px-square.woff2",
    "mononoki-regular-subset.woff2", "mononoki-bold-subset.woff2",
    "bigblueterm-regular-subset.woff2",
    "lekton-regular-subset.woff2", "lekton-bold-subset.woff2",
    "daddytimemono-regular-subset.woff2",
    "hack-regular-subset.woff2", "hack-bold-subset.woff2",
    "symbols-regular.woff2",
]
BOOT_URL = "https://themes.casuconsulto.click/v1/boot-snippet.txt"


def main():
    chunks = []
    for theme in OFFERED:
        out = subprocess.run(
            [sys.executable, os.path.join(THEMES_DIR, "generate.py"),
             os.path.join(THEMES_DIR, "themes", theme + ".json"),
             "--adapter", "hub-language"],
            capture_output=True, text=True, check=True)
        chunks.append(out.stdout)
    with open(os.path.join(ROOT, "public", "themes.css"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(chunks))
    with open(os.path.join(THEMES_DIR, "material.css"), encoding="utf-8") as src, \
            open(os.path.join(ROOT, "public", "material.css"), "w", encoding="utf-8") as dst:
        dst.write(src.read())
    snippet = urllib.request.urlopen(BOOT_URL, timeout=30).read().decode("utf-8")
    # strip the leading instruction comment lines; keep the snippet itself
    lines = [ln for ln in snippet.splitlines() if not ln.startswith("//")]
    body = "\n".join(lines).strip()
    with open(os.path.join(ROOT, "server", "wanderlust", "boot.py"), "w", encoding="utf-8") as fh:
        fh.write('"""Pre-paint theme boot snippet, vendored from themes.casuconsulto.click/v1.\n\n'
                 "Regenerate with tools/vendor-themes.py; do not hand-edit.\n"
                 '"""\n\n')
        fh.write("BOOT_SNIPPET = " + repr(body) + "\n")
    # subset fonts + fonts.css with root-absolute paths
    fonts_out = os.path.join(ROOT, "public", "fonts")
    os.makedirs(fonts_out, exist_ok=True)
    font_source = os.environ.get("FONT_SOURCE", os.path.expanduser("~/workspace/hardchats"))
    for name in FONT_FILES:
        with open(os.path.join(font_source, "fonts", name), "rb") as src, \
                open(os.path.join(fonts_out, name), "wb") as dst:
            dst.write(src.read())
    with open(os.path.join(font_source, "fonts.css"), encoding="utf-8") as fh:
        css = fh.read().replace("./fonts/", "/fonts/")
    with open(os.path.join(ROOT, "public", "fonts.css"), "w", encoding="utf-8") as fh:
        fh.write("/* vendored from the hardchats consumer copy of the casu fonts.css; "
                 "regenerate with tools/vendor-themes.py */\n" + css)
    print("vendored themes:", ", ".join(OFFERED), "+ fonts:", len(FONT_FILES))


if __name__ == "__main__":
    main()
