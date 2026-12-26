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
    print("vendored themes:", ", ".join(OFFERED))


if __name__ == "__main__":
    main()
