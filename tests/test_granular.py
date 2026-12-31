"""granular reporting + bucket identity integration tests."""
import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from wanderlust.db import counts, import_batch, open_db
from wanderlust.export import export_json
from wanderlust.importers import parse_import
from wanderlust.legs import rebuild_legs
from wanderlust.queries import day_detail, days

_spec = importlib.util.spec_from_file_location(
    "wanderlust_app_granular",
    os.path.join(os.path.dirname(__file__), "..", "server", "app.py"))
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)


def sample(kind, start, end, value, source="apple-health"):
    return {"kind": kind, "start": start, "end": end, "value": value,
            "unit": "count", "source": source}


def import_samples(db, samples, name="sync.json"):
    text = json.dumps({"samples": samples, "segments": []})
    parsed = parse_import(name, text)
    return import_batch(db, parsed["source"], name, text,
                        samples=parsed["samples"], segments=[])


class TzTestCase(unittest.TestCase):
    def setUp(self):
        self._old_tz = os.environ.get("WANDERLUST_TZ")
        os.environ["WANDERLUST_TZ"] = "America/Chicago"

    def tearDown(self):
        if self._old_tz is None:
            os.environ.pop("WANDERLUST_TZ", None)
        else:
            os.environ["WANDERLUST_TZ"] = self._old_tz


class BucketIdentityTest(TzTestCase):
    def test_corrected_bucket_upserts_not_double_counts(self):
        db = open_db(":memory:")
        hour = [sample("steps", "2026-12-20T07:00:00-06:00",
                       "2026-12-20T08:00:00-06:00", 100)]
        import_samples(db, hour, "a.json")
        fixed = [sample("steps", "2026-12-20T07:00:00-06:00",
                        "2026-12-20T08:00:00-06:00", 140)]
        result = import_samples(db, fixed, "b.json")
        self.assertEqual(result["inserted"], 1)
        self.assertEqual(counts(db)["samples"], 1)
        self.assertEqual(days(db)[0]["steps"], 140)

    def test_source_preserved_through_export_reimport(self):
        db = open_db(":memory:")
        import_samples(db, [sample("steps", "2026-12-20T07:00:00-06:00",
                                   "2026-12-20T08:00:00-06:00", 100)])
        exported = export_json(db)
        self.assertEqual(exported["samples"][0]["source"], "apple-health")
        db2 = open_db(":memory:")
        text = json.dumps(exported)
        parsed = parse_import("export.json", text)
        import_batch(db2, parsed["source"], "export.json", text,
                     samples=parsed["samples"], segments=parsed["segments"])
        self.assertEqual(export_json(db2)["samples"][0]["source"],
                         "apple-health")


class DayDetailTest(TzTestCase):
    def setUp(self):
        super().setUp()
        self.db = open_db(":memory:")
        import_samples(self.db, [
            sample("steps", "2026-12-20T07:00:00-06:00",
                   "2026-12-20T08:00:00-06:00", 300),
            sample("steps", "2026-12-20T08:00:00-06:00",
                   "2026-12-20T09:00:00-06:00", 500),
            # daily aggregate must not pose as hour data
            sample("steps", "2026-12-20T00:00:00-06:00",
                   "2026-12-21T00:00:00-06:00", 9999),
        ])
        seg_text = json.dumps({"samples": [], "segments": [
            {"mode": "walk", "start": "2026-12-20T07:10:00-06:00",
             "end": "2026-12-20T07:22:00-06:00", "distance_m": 900}]})
        parsed = parse_import("segs.json", seg_text)
        import_batch(self.db, parsed["source"], "segs.json", seg_text,
                     segments=parsed["segments"])
        rebuild_legs(self.db)

    def test_hours_are_hour_grain(self):
        detail = day_detail(self.db, "2026-12-20")
        self.assertEqual(len(detail["hours"]), 24)
        self.assertEqual(detail["hours"][7]["steps"], 300)
        self.assertEqual(detail["hours"][8]["steps"], 500)
        self.assertNotIn("steps", detail["hours"][0])
        self.assertEqual(len(detail["legs"]), 1)
        self.assertEqual(detail["legs"][0]["mode"], "walk")


class DayRouteTest(TzTestCase):
    def serve(self, env):
        server = app.make_server(env=env, host="127.0.0.1", port=0)
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def get(self, url, headers=None):
        req = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), e.headers

    def test_private_day_gated_and_zip_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "WANDERLUST_PRIVATE": "1",
                "WANDERLUST_DB": os.path.join(tmp, "w.db"),
                "AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET":
                    "test-client-secret",
                "WANDERLUST_OIDC_SESSION_FILE":
                    os.path.join(tmp, "oidc-sessions.json"),
                "WANDERLUST_ORIGINS":
                    "https://wanderlust-private.casuconsulto.click",
                "WANDERLUST_TZ": "America/Chicago",
            }
            base = self.serve(env)
            code, body, _ = self.get(base + "/api/day/2026-12-20")
            self.assertEqual(code, 401)
            self.assertNotIn("steps", body)

            # seeded unified-auth session (real oidc flow:
            # test_auth.py)
            import time as _t
            rec = {"principal_id": "principal-test-1",
                   "username": "oz",
                   "scopes": ["openid", "profile",
                              "wanderlust:private:read"],
                   "csrf": "test-csrf",
                   "created_at": int(_t.time()),
                   "expires_at": int(_t.time()) + 86400,
                   "introspected_at": int(_t.time())}
            with open(os.path.join(tmp, "oidc-sessions.json"),
                      "w") as f:
                json.dump({hashlib.sha256(
                    b"test-session-token").hexdigest(): rec}, f)
            cookie = "__Host-wanderlust_session=test-session-token"

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr(
                    "Takeout/Location History (Timeline)/"
                    "Semantic Location History/2026/2026_DECEMBER.json",
                    json.dumps({"timelineObjects": [{
                        "activitySegment": {
                            "startLocation": {"latitudeE7": 0,
                                              "longitudeE7": 0},
                            "endLocation": {"latitudeE7": 0,
                                            "longitudeE7": 0},
                            "duration": {
                                "startTimestamp": "2026-12-20T13:10:00Z",
                                "endTimestamp": "2026-12-20T13:22:00Z"},
                            "distance": 900,
                            "activityType": "WALKING"}}]}))
            req = urllib.request.Request(
                base + "/api/import?filename=takeout.zip",
                data=buf.getvalue(),
                headers={"Cookie": cookie,
                         "x-csrf-token": "test-csrf",
                         "Origin":
                             "https://wanderlust-private.casuconsulto.click"})
            with urllib.request.urlopen(req) as r:
                result = json.loads(r.read())
            self.assertTrue(result["ok"])
            self.assertEqual(result["inserted"], 1)

            code, body, _ = self.get(
                base + "/day/2026-12-20", {"Cookie": cookie})
            self.assertEqual(code, 200)
            self.assertIn("by hour", body)
            self.assertIn("07:00", body)


if __name__ == "__main__":
    unittest.main()


class MobileCssContractTest(unittest.TestCase):
    """390px contracts pinned in css: no page-wide sideways scroll,
    tap targets >=44px, auth actions full-width."""

    @classmethod
    def setUpClass(cls):
        root = os.path.join(os.path.dirname(__file__), "..")
        cls.css = open(os.path.join(root, "public", "style.css")).read()

    def test_contracts(self):
        self.assertIn("@media (max-width: 520px)", self.css)
        self.assertIn(".table-wrap { overflow-x: auto; max-width: 100%; }",
                      self.css)
        self.assertIn("min-height: 44px", self.css)   # tabs + date links
        self.assertIn("min-height: 56px", self.css)   # auth actions
        self.assertIn("box-sizing: border-box", self.css)
