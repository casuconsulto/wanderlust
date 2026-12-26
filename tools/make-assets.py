#!/usr/bin/env python3
"""generate og.png (1200x630), icons, favicon.svg, manifest.

the mark: a dotted walking route with leg nodes and one conflict diamond,
phosphor green on near-black. lowercase wordmark.
"""

import json
import math
import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")
BG = (7, 10, 8)
GREEN = (0, 255, 102)
CYAN = (0, 229, 208)
PINK = (255, 0, 200)
AMBER = (255, 176, 0)
TEXT = (215, 232, 208)
MUTED = (143, 174, 138)


def font(size, bold=False):
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def route_points(width, height):
    pts = []
    for i in range(41):
        x = width * (0.06 + 0.88 * i / 40)
        y = height * (0.62 - 0.30 * (i / 40) + 0.10 * math.sin(i / 40 * math.pi * 2.2))
        pts.append((x, y))
    return pts


def draw_route(draw, width, height, dot_r, node_r):
    pts = route_points(width, height)
    for i, (x, y) in enumerate(pts):
        if i % 8 == 0:
            color = [GREEN, CYAN, GREEN, PINK, GREEN, AMBER][(i // 8) % 6]
            if i == 32:  # conflict diamond
                draw.polygon([(x, y - node_r * 1.6), (x + node_r * 1.6, y),
                              (x, y + node_r * 1.6), (x - node_r * 1.6, y)], fill=AMBER)
            else:
                draw.ellipse([x - node_r, y - node_r, x + node_r, y + node_r], fill=color)
        else:
            draw.ellipse([x - dot_r, y - dot_r, x + dot_r, y + dot_r], fill=MUTED)


def make_og():
    img = Image.new("RGB", (1200, 630), BG)
    draw = ImageDraw.Draw(img)
    # faint dot grid
    for gx in range(40, 1200, 56):
        for gy in range(40, 630, 56):
            draw.ellipse([gx - 2, gy - 2, gx + 2, gy + 2], fill=(18, 28, 20))
    draw_route(draw, 1200, 630, 5, 13)
    draw.text((72, 84), "wanderlust", font=font(104, bold=True), fill=TEXT)
    draw.text((76, 216), "walking telemetry, joined into legs and journeys",
              font=font(34), fill=MUTED)
    draw.text((76, 540), "self-hostable · your data stays on your box",
              font=font(30), fill=GREEN)
    img.save(os.path.join(ASSETS, "og.png"))


def make_icon(size, name):
    img = Image.new("RGB", (size, size), BG)
    draw = ImageDraw.Draw(img)
    draw_route(draw, size, size, max(2, size // 64), max(5, size // 22))
    img.save(os.path.join(ASSETS, name))


def main():
    os.makedirs(ASSETS, exist_ok=True)
    make_og()
    make_icon(192, "icon-192.png")
    make_icon(512, "icon-512.png")
    favicon = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="12" fill="#070a08"/>
<polyline points="8,46 20,34 32,40 44,24 56,18" fill="none" stroke="#8fae8a" stroke-width="3" stroke-dasharray="1 7" stroke-linecap="round"/>
<circle cx="8" cy="46" r="5" fill="#00ff66"/>
<circle cx="32" cy="40" r="5" fill="#00e5d0"/>
<polygon points="56,10 62,18 56,26 50,18" fill="#ffb000"/>
</svg>
"""
    with open(os.path.join(ASSETS, "favicon.svg"), "w", encoding="utf-8") as fh:
        fh.write(favicon)
    manifest = {
        "name": "wanderlust — walking telemetry",
        "short_name": "wanderlust",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#070a08",
        "theme_color": "#0b0f0c",
        "icons": [
            {"src": "/assets/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/assets/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    }
    with open(os.path.join(ASSETS, "manifest.webmanifest"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=1)
        fh.write("\n")
    print("assets written to", ASSETS)


if __name__ == "__main__":
    main()
