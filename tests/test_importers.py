"""timeline ingest: device Timeline.json (android + ios shapes), legacy
takeout semantic monthly files, takeout zips, dedupe, coordinate stripping.
all fixtures synthetic; coordinates are 0,0 where the format demands them.
"""

import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from wanderlust import importers
from wanderlust.cli import main as cli_main
from wanderlust.db import counts, import_batch, open_db
from wanderlust.importers import parse_import, parse_import_bytes

ROOT = os.path.join(os.path.dirname(__file__), "..")
COORDINATE_MARKERS = ("latLng", "LatLng", "placeLocation", "placeId", "placeID",
                      "geo:", "latitudeE7", "longitudeE7", "timelinePath",
                      "rawSignals", "synthetic-place-id", "°")


def fixture(name):
    with open(os.path.join(ROOT, "fixtures", name), encoding="utf-8") as fh:
        return fh.read()


def make_zip(members):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return buf.getvalue()


LEGACY_MONTH = json.dumps({"timelineObjects": [
    {"activitySegment": {
        "duration": {"startTimestamp": "2026-12-02T13:10:00Z",
                     "endTimestamp": "2026-12-02T13:22:00Z"},
        "startLocation": {"latitudeE7": 0, "longitudeE7": 0},
        "endLocation": {"latitudeE7": 0, "longitudeE7": 0},
        "distance": 900, "activityType": "WALKING"}},
    {"placeVisit": {
        "duration": {"startTimestamp": "2026-12-02T13:55:00Z",
                     "endTimestamp": "2026-12-02T18:00:00Z"},
        "location": {"latitudeE7": 0, "longitudeE7": 0,
                     "placeId": "synthetic-place-id", "name": "library"},
        "placeConfidence": "HIGH_CONFIDENCE"}},
]})

# same walk (13:10Z == 07:10-06:00) and same visit as LEGACY_MONTH, device
# shape: float distance, no place name.
DEVICE_OVERLAP = json.dumps({"semanticSegments": [
    {"startTime": "2026-12-02T07:10:00.000-06:00",
     "endTime": "2026-12-02T07:22:00.000-06:00",
     "activity": {"start": {"latLng": "0.0000000°, 0.0000000°"},
                  "end": {"latLng": "0.0000000°, 0.0000000°"},
                  "distanceMeters": 900.4,
                  "topCandidate": {"type": "WALKING", "probability": 0.92}}},
    {"startTime": "2026-12-02T07:55:00.000-06:00",
     "endTime": "2026-12-02T12:00:00.000-06:00",
     "visit": {"hierarchyLevel": 0, "probability": 0.95,
               "topCandidate": {"placeId": "synthetic-place-id",
                                "semanticType": "UNKNOWN", "probability": 0.9,
                                "placeLocation": {"latLng": "0.0000000°, 0.0000000°"}}}},
    {"startTime": "2026-12-02T18:00:00.000-06:00",
     "endTime": "2026-12-02T18:30:00.000-06:00",
     "activity": {"distanceMeters": 2100,
                  "topCandidate": {"type": "WALKING", "probability": 0.9}}},
], "rawSignals": [], "userLocationProfile": {"frequentPlaces": []}})


class DeviceTimelineTest(unittest.TestCase):
    def test_android_activity_visit_and_path_skip(self):
        parsed = parse_import("Timeline.json", fixture("timeline-device-android.json"))
        self.assertEqual(parsed["source"], "google-timeline")
        self.assertEqual([s["mode"] for s in parsed["segments"]],
                         ["walk", "bus", None])
        self.assertEqual(parsed["segments"][0]["distance_m"], 900.0)
        self.assertEqual(parsed["segments"][2]["kind"], "place")
        self.assertIsNone(parsed["segments"][2]["place_label"])
        self.assertEqual(parsed["skipped"], {"timelinePath": 1})

    def test_ios_bare_array_string_numbers(self):
        parsed = parse_import("location-history.json",
                              fixture("timeline-device-ios.json"))
        place, activity = parsed["segments"]
        self.assertEqual(place["place_label"], "home")
        self.assertEqual(place["raw"]["semanticType"], "HOME")
        self.assertEqual(place["raw"]["hierarchyLevel"], 0)
        self.assertEqual(activity["mode"], "vehicle")
        self.assertEqual(activity["distance_m"], 2140.0)
        self.assertEqual(parsed["skipped"], {"timelinePath": 1})

    def test_coordinates_never_reach_segments_or_db(self):
        db = open_db(":memory:")
        for name in ("timeline-device-android.json", "timeline-device-ios.json",
                     "takeout-semantic.json"):
            text = fixture(name)
            parsed = parse_import(name, text)
            blob = json.dumps(parsed["segments"])
            for marker in COORDINATE_MARKERS:
                self.assertNotIn(marker, blob, f"{marker} leaked from {name}")
            import_batch(db, parsed["source"], name, text,
                         samples=parsed["samples"], segments=parsed["segments"])
        raw_json = " ".join(row[0] or "" for row in
                            db.execute("SELECT raw_json FROM segments"))
        for marker in COORDINATE_MARKERS:
            self.assertNotIn(marker, raw_json)

    def test_unknown_shapes_raise_named_value_error(self):
        cases = [
            ("nope.json", json.dumps({"hello": 1}), "unknown import shape"),
            ("Records.json", json.dumps({"locations": []}), "Records.json shape"),
            ("Timeline.json", json.dumps({"semanticSegments": {}}),
             "no semanticSegments list"),
            ("location-history.json", json.dumps([{"a": 1}]),
             "not an ios location-history"),
            ("Timeline.json", json.dumps({"semanticSegments": [
                {"startTime": "2026-12-02T07:00:00Z",
                 "endTime": "2026-12-02T09:00:00Z",
                 "timelinePath": [{"point": "0.0000000°, 0.0000000°",
                                   "time": "2026-12-02T07:15:00Z"}]}]}),
             "no activity or visit segments"),
            ("broken.json", "{not json", "not valid json"),
        ]
        for name, text, message in cases:
            with self.subTest(name=name, message=message):
                with self.assertRaisesRegex(ValueError, message):
                    parse_import(name, text)

    def test_zip_text_api_directs_to_bytes(self):
        with self.assertRaisesRegex(ValueError, "parse_import_bytes"):
            parse_import("takeout.zip", "PK....")


class LegacySemanticTest(unittest.TestCase):
    def test_fixture_regression(self):
        parsed = parse_import("2026_DECEMBER.json", fixture("takeout-semantic.json"))
        self.assertEqual([s["mode"] for s in parsed["segments"]],
                         ["walk", "bus", "walk", None])
        self.assertEqual(parsed["segments"][-1]["place_label"], "library")

    def test_distance_fallback_fields(self):
        text = json.dumps({"timelineObjects": [
            {"activitySegment": {
                "duration": {"startTimestamp": "2026-12-02T13:10:00Z",
                             "endTimestamp": "2026-12-02T13:22:00Z"},
                "activityType": "IN_PASSENGER_VEHICLE",
                "waypointPath": {"distanceMeters": 1234.6,
                                 "waypoints": [{"latE7": 0, "lngE7": 0}]}}},
        ]})
        parsed = parse_import("2026_DECEMBER.json", text)
        self.assertEqual(parsed["segments"][0]["mode"], "vehicle")
        self.assertEqual(parsed["segments"][0]["distance_m"], 1235.0)
        self.assertNotIn("latE7", json.dumps(parsed["segments"]))


class ZipImportTest(unittest.TestCase):
    def takeout_zip(self):
        return make_zip({
            "Takeout/Location History (Timeline)/Semantic Location History"
            "/2026/2026_DECEMBER.json": LEGACY_MONTH,
            "Takeout/Location History (Timeline)/Timeline.json": DEVICE_OVERLAP,
            "Takeout/Location History (Timeline)/Settings.json": "{}",
            "Takeout/Location History (Timeline)/Timeline Edits.json": "{}",
            "Takeout/Location History (Timeline)/Records.json":
                json.dumps({"locations": []}),
            "Takeout/archive_browser.html": "<html></html>",
            "Takeout/Drive/unrelated.json": json.dumps({"hello": 1}),
        })

    def test_nested_semantic_and_timeline_dedupe_across_members(self):
        batches = parse_import_bytes("takeout.zip", self.takeout_zip())
        self.assertEqual(len(batches), 2)
        total = sum(len(b["segments"]) for b in batches)
        # walk + visit appear in both members; only the device-only evening
        # walk is extra. the named legacy visit copy is the one kept.
        self.assertEqual(total, 3)
        labels = [s["place_label"] for b in batches for s in b["segments"]]
        self.assertIn("library", labels)
        skipped = batches[0]["skipped_members"]
        self.assertEqual(len(skipped), 3)
        self.assertTrue(any(name.endswith("Timeline Edits.json")
                            for name in skipped))

    def test_zip_reimport_and_overlap_do_not_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "wanderlust.db")
            zip_path = os.path.join(tmp, "takeout.zip")
            with open(zip_path, "wb") as fh:
                fh.write(self.takeout_zip())
            month_path = os.path.join(tmp, "2026_DECEMBER.json")
            with open(month_path, "w", encoding="utf-8") as fh:
                fh.write(LEGACY_MONTH)
            device_path = os.path.join(tmp, "Timeline.json")
            with open(device_path, "w", encoding="utf-8") as fh:
                fh.write(DEVICE_OVERLAP)

            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli_main(["--db", db_path, "import", zip_path]), 0)
                # same zip again: member batches are duplicates by content
                self.assertEqual(cli_main(["--db", db_path, "import", zip_path]), 0)
                # overlapping monthly + device files in later invocations
                self.assertEqual(cli_main(["--db", db_path, "import", month_path]), 0)
                self.assertEqual(cli_main(["--db", db_path, "import", device_path]), 0)
            db = open_db(db_path)
            self.assertEqual(counts(db)["segments"], 3)
            self.assertIn('"duplicate": true', out.getvalue())

    def test_traversal_and_absolute_members_refused(self):
        for name in ("../Timeline.json", "Takeout/../../Timeline.json",
                     "/Timeline.json", "..\\Timeline.json"):
            with self.subTest(name=name):
                data = make_zip({name: DEVICE_OVERLAP})
                with self.assertRaisesRegex(ValueError, "unsafe path"):
                    parse_import_bytes("takeout.zip", data)

    def test_oversize_member_and_total_refused(self):
        data = make_zip({"Timeline.json": DEVICE_OVERLAP})
        with mock.patch.object(importers, "MAX_ZIP_MEMBER_BYTES", 64):
            with self.assertRaisesRegex(ValueError, "member too large"):
                parse_import_bytes("takeout.zip", data)
        two = make_zip({"a/Timeline.json": DEVICE_OVERLAP,
                        "b/2026_DECEMBER.json": LEGACY_MONTH})
        with mock.patch.object(importers, "MAX_ZIP_TOTAL_BYTES", len(DEVICE_OVERLAP)):
            with self.assertRaisesRegex(ValueError, "in total"):
                parse_import_bytes("takeout.zip", two)

    def test_zip_without_segments_names_what_it_found(self):
        data = make_zip({
            "Takeout/Location History (Timeline)/Settings.json": "{}",
            "Takeout/Location History (Timeline)/Encrypted Backups.txt": "x",
        })
        with self.assertRaisesRegex(ValueError, "no timeline segments in zip"):
            parse_import_bytes("takeout.zip", data)

    def test_empty_month_member_skipped_not_fatal(self):
        data = make_zip({
            "Takeout/Location History (Timeline)/Semantic Location History"
            "/2026/2026_NOVEMBER.json": json.dumps({"timelineObjects": []}),
            "Takeout/Location History (Timeline)/Semantic Location History"
            "/2026/2026_DECEMBER.json": LEGACY_MONTH,
        })
        batches = parse_import_bytes("takeout.zip", data)
        self.assertEqual(len(batches), 1)
        self.assertTrue(batches[0]["skipped_members"][0].endswith("2026_NOVEMBER.json"))

    def test_bad_zip_and_plain_file_bytes(self):
        with self.assertRaisesRegex(ValueError, "not a readable zip"):
            parse_import_bytes("takeout.zip", b"not a zip")
        batches = parse_import_bytes(
            "Timeline.json", fixture("timeline-device-android.json").encode())
        self.assertEqual(len(batches), 1)
        self.assertIsNone(batches[0]["member"])
        self.assertEqual(len(batches[0]["segments"]), 3)


class CliImportTest(unittest.TestCase):
    def test_bad_file_reports_error_and_others_still_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "wanderlust.db")
            bad = os.path.join(tmp, "nope.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"hello": 1}))
            good = os.path.join(tmp, "Timeline.json")
            with open(good, "w", encoding="utf-8") as fh:
                fh.write(fixture("timeline-device-android.json"))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli_main(["--db", db_path, "import", bad, good])
            self.assertEqual(code, 1)
            self.assertIn("error:", err.getvalue())
            self.assertIn("unknown import shape", err.getvalue())
            self.assertEqual(counts(open_db(db_path))["segments"], 3)


if __name__ == "__main__":
    unittest.main()
