import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from wanderlust.db import open_db
from wanderlust.demo import seed_demo
from wanderlust.queries import days, journeys, patterns
from wanderlust.render import IDENTITY, render_days, render_import, render_patterns, render_trips

ROOT = os.path.join(os.path.dirname(__file__), "..")
BANNED = ["placeholder", "not wired", "not-wired", "proof of concept",
          "coming soon", "lorem", "mockup", "todo"]


class SurfaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = open_db(":memory:")
        seed_demo(cls.db)
        cls.pages = {
            "days": render_days(days(cls.db), True),
            "trips": render_trips(journeys(cls.db), True),
            "patterns": render_patterns(patterns(cls.db), True),
            "import": render_import(True),
        }

    def test_embed_identity_on_every_pane(self):
        for name, page in self.pages.items():
            with self.subTest(pane=name):
                self.assertIn('property="og:image"', page)
                self.assertIn(IDENTITY["image"], page)
                self.assertIn('name="twitter:card"', page)
                self.assertIn('rel="manifest"', page)
                self.assertIn('rel="apple-touch-icon"', page)
                self.assertIn("<title>wanderlust", page)

    def test_no_process_narration(self):
        for name, page in self.pages.items():
            lowered = page.lower()
            for word in BANNED:
                self.assertNotIn(word, lowered, f"{word} in {name}")

    def test_synthetic_badge_and_conflict_visible(self):
        self.assertIn("synthetic data", self.pages["days"])
        self.assertIn("◆ conflict", self.pages["trips"])
        self.assertIn("moving est.", self.pages["trips"])

    def test_manifest_matches_rendered_identity(self):
        with open(os.path.join(ROOT, "casu.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        identity = manifest["embed"]["identity"]
        self.assertTrue(manifest["embed"]["web"])
        self.assertEqual(identity["title"], IDENTITY["title"])
        self.assertEqual(identity["canonical_url"], IDENTITY["canonical_url"])
        self.assertEqual(identity["image"], IDENTITY["image"])
        self.assertEqual(manifest["type"], "service")
        for sig in manifest["signature"]:
            self.assertTrue(os.path.exists(os.path.join(ROOT, sig)), sig)

    def test_og_asset_is_1200x630(self):
        path = os.path.join(ROOT, "assets", "og.png")
        with open(path, "rb") as fh:
            header = fh.read(24)
        self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
        width = int.from_bytes(header[16:20], "big")
        height = int.from_bytes(header[20:24], "big")
        self.assertEqual((width, height), (1200, 630))

    def test_rendered_entry_snapshot_matches_fresh_render(self):
        path = os.path.join(ROOT, "preview-dist", "index.html")
        with open(path, encoding="utf-8") as fh:
            snapshot = fh.read()
        fresh_head = self.pages["days"].split("</head>")[0]
        snapshot_head = snapshot.split("</head>")[0]
        self.assertEqual(snapshot_head, fresh_head)

    def test_shared_theme_selector_wired(self):
        for pane, page in self.pages.items():
            self.assertIn("/themes.css", page, pane)
            self.assertIn("/material.css", page, pane)
            self.assertIn("themes.casuconsulto.click/v1/selector.js", page, pane)
            self.assertIn('data-host="wanderlust"', page, pane)
            self.assertNotIn("wanderlust.theme", page, pane)

    def test_fonts_vendored_and_offered(self):
        for pane, page in self.pages.items():
            self.assertIn("/fonts.css", page, pane)
            self.assertIn('data-fonts="gohu,mononoki', page, pane)
            self.assertIn('property="og:site_name"', page, pane)
        fonts_dir = os.path.join(ROOT, "public", "fonts")
        self.assertTrue(os.path.exists(os.path.join(fonts_dir, "gohufont-regular-14px-square.woff2")))

    def test_static_standalone_shape(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "build_static", os.path.join(ROOT, "scripts", "build-static.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        body = mod.standalone(self.pages["days"])
        self.assertNotIn("themes.casuconsulto.click/v1/selector.js", body)
        self.assertNotIn('href="/', body)
        self.assertNotIn('src="/', body)
        self.assertNotIn("/api/export/", body)
        self.assertIn('href="trips.html"', body)

    def test_patterns_chart_and_headlines_are_styled_and_spaced(self):
        page = self.pages["patterns"]
        self.assertIn('class="bar-label">07:00</span> ', page)
        self.assertIn('class="bar-track"><span class="bar"', page)
        self.assertRegex(page, r"<strong>21</strong> <span>days recorded</span>")
        with open(os.path.join(ROOT, "public", "style.css"), encoding="utf-8") as fh:
            css = fh.read()
        for selector in (".headlines", ".bar-row", ".bar-track", ".bar-value"):
            self.assertIn(selector, css)

    def test_no_autocomplete_off(self):
        for page in self.pages.values():
            self.assertNotIn('autocomplete="off"', page)


if __name__ == "__main__":
    unittest.main()
