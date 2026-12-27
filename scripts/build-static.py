#!/usr/bin/env python3
"""static fallback: same renderer, same data shape, standalone snapshot.

renders the four panes from the synthetic demo store into static/ with a
build stamp, plus style/app/assets copies. verified locally, not
deployed: if the service is down, this snapshot is what the surface
looked like, honestly stamped.
"""

import os
import re
import shutil
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

from wanderlust.db import open_db
from wanderlust.demo import seed_demo
from wanderlust.queries import day_detail, days, journeys, patterns
from wanderlust.render import (render_day, render_days, render_import,
                               render_patterns, render_trips)


def standalone(body):
    """Make a rendered pane standalone: relative links, no external refs,
    no api calls. The selector script and export links are live-service
    features; the fallback keeps the read panes and the stamp."""
    body = re.sub(r'<script src="https://themes\.casuconsulto\.click[^>]*></script>\n?', "", body)
    body = re.sub(r'href="/day/(\d{4}-\d{2}-\d{2})"', r'href="day/\1.html"', body)
    body = body.replace('href="/trips"', 'href="trips.html"')
    body = body.replace('href="/patterns"', 'href="patterns.html"')
    body = body.replace('href="/import"', 'href="import.html"')
    body = body.replace('href="/"', 'href="index.html"')
    body = re.sub(r'<a href="/api/export/[^"]*">[^<]*</a> ·\n?', "", body)
    body = body.replace('href="/', 'href="').replace('src="/', 'src="')
    return body


def main():
    out = os.path.join(ROOT, "static")
    os.makedirs(os.path.join(out, "assets"), exist_ok=True)
    db = open_db(":memory:")
    seed_demo(db)
    stamp = (
        "static snapshot of the synthetic demo, built "
        + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M utc")
        + " · live service renders the same panes from the same store shape"
    )
    pages = {
        "index.html": render_days(days(db), True, stamp),
        "trips.html": render_trips(journeys(db), True, stamp),
        "patterns.html": render_patterns(patterns(db), True, stamp),
        "import.html": render_import(True, stamp),
    }
    day_out = os.path.join(out, "day")
    os.makedirs(day_out, exist_ok=True)
    for row in days(db):
        body = standalone(render_day(day_detail(db, row["date"]), True, stamp))
        # day pages sit one level down: re-root relative refs
        body = body.replace('href="day/', 'href="').replace(
            'href="', 'href="../').replace('src="', 'src="../').replace(
            'href="../day/', 'href="').replace(
            'href="../http', 'href="http').replace('src="../http', 'src="http')
        with open(os.path.join(day_out, row["date"] + ".html"), "w",
                  encoding="utf-8") as fh:
            fh.write(body)
    for name, body in pages.items():
        with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
            fh.write(standalone(body))
    # committed rendered-home snapshot for the embed gate; a repo test pins
    # its head metadata against a fresh render so it cannot go stale silently
    preview_dist = os.path.join(ROOT, "preview-dist")
    os.makedirs(preview_dist, exist_ok=True)
    with open(os.path.join(preview_dist, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(pages["index.html"])
    for rel in ("public/style.css", "public/themes.css", "public/material.css", "public/app.js"):
        shutil.copy(os.path.join(ROOT, rel), os.path.join(out, os.path.basename(rel)))
    with open(os.path.join(ROOT, "public", "fonts.css"), encoding="utf-8") as fh:
        fonts_css = fh.read().replace('url("/fonts/', 'url("fonts/')
    with open(os.path.join(out, "fonts.css"), "w", encoding="utf-8") as fh:
        fh.write(fonts_css)
    fonts_out = os.path.join(out, "fonts")
    os.makedirs(fonts_out, exist_ok=True)
    for name in os.listdir(os.path.join(ROOT, "public", "fonts")):
        shutil.copy(os.path.join(ROOT, "public", "fonts", name),
                    os.path.join(fonts_out, name))
    for name in os.listdir(os.path.join(ROOT, "assets")):
        if name.endswith((".png", ".svg", ".webmanifest")):
            shutil.copy(os.path.join(ROOT, "assets", name), os.path.join(out, "assets", name))
    print("static fallback written to", out)


if __name__ == "__main__":
    main()
