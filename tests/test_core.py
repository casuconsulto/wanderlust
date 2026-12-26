import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from wanderlust.db import counts, import_batch, open_db
from wanderlust.demo import seed_demo
from wanderlust.export import export_fhir, export_healthkit, export_json
from wanderlust.importers import parse_import
from wanderlust.legs import detect_conflict, rebuild_legs
from wanderlust.queries import days, journeys, patterns

TAKEOUT = json.dumps({
    "timelineObjects": [
        {"activitySegment": {
            "duration": {"startTimestamp": "2026-12-01T07:10:00Z",
                         "endTimestamp": "2026-12-01T07:22:00Z"},
            "distance": 900, "activityType": "WALKING"}},
        {"activitySegment": {
            "duration": {"startTimestamp": "2026-12-01T07:25:00Z",
                         "endTimestamp": "2026-12-01T07:45:00Z"},
            "distance": 8200, "activityType": "IN_BUS"}},
        {"activitySegment": {
            "duration": {"startTimestamp": "2026-12-01T07:47:00Z",
                         "endTimestamp": "2026-12-01T07:55:00Z"},
            "distance": 560, "activityType": "WALKING"}},
        {"placeVisit": {
            "duration": {"startTimestamp": "2026-12-01T07:55:00Z",
                         "endTimestamp": "2026-12-01T12:00:00Z"},
            "location": {"name": "library"}}},
        {"activitySegment": {
            "duration": {"startTimestamp": "2026-12-01T18:00:00Z",
                         "endTimestamp": "2026-12-01T18:30:00Z"},
            "distance": 2100, "activityType": "WALKING"}},
    ]
})

APPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<HealthData>
 <Record type="HKQuantityTypeIdentifierStepCount" unit="count" startDate="2026-12-01 07:10:00 +0000" endDate="2026-12-01 07:15:00 +0000" value="540"/>
 <Record type="HKQuantityTypeIdentifierStepCount" unit="count" startDate="2026-12-01 07:15:00 +0000" endDate="2026-12-01 07:20:00 +0000" value="560"/>
 <Record type="HKQuantityTypeIdentifierStepCount" unit="count" startDate="2026-12-01 07:20:00 +0000" endDate="2026-12-01 07:22:00 +0000" value="210"/>
 <Record type="HKQuantityTypeIdentifierWalkingSpeed" unit="m/s" startDate="2026-12-01 07:10:00 +0000" endDate="2026-12-01 07:14:00 +0000" value="1.2"/>
 <Record type="HKQuantityTypeIdentifierWalkingSpeed" unit="m/s" startDate="2026-12-01 07:14:00 +0000" endDate="2026-12-01 07:18:00 +0000" value="1.35"/>
 <Record type="HKQuantityTypeIdentifierWalkingSpeed" unit="m/s" startDate="2026-12-01 07:18:00 +0000" endDate="2026-12-01 07:22:00 +0000" value="1.1"/>
 <Record type="HKQuantityTypeIdentifierHeartRate" unit="count/min" startDate="2026-12-01 07:10:00 +0000" endDate="2026-12-01 07:11:00 +0000" value="88"/>
</HealthData>
"""


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.db = open_db(":memory:")

    def test_takeout_and_apple_join_into_legs(self):
        for name, text in [("timeline.json", TAKEOUT), ("export.xml", APPLE_XML)]:
            parsed = parse_import(name, text)
            import_batch(self.db, parsed["source"], name, text,
                         samples=parsed["samples"], segments=parsed["segments"])
        rebuilt = rebuild_legs(self.db)
        self.assertEqual(rebuilt, {"journeys": 2, "legs": 4})
        js = journeys(self.db)
        morning = [j for j in js if j["leg_count"] == 3][0]
        self.assertEqual([l["mode"] for l in morning["legs"]], ["walk", "bus", "walk"])
        first = morning["legs"][0]
        self.assertEqual(first["duration_s"], 720)
        self.assertAlmostEqual(first["raw_speed_mps"], 1.25, places=2)
        self.assertIsNotNone(first["moving_speed_mps"])
        self.assertIn("estimate", first["moving_basis"])
        self.assertGreater(first["evidence"]["cadence_spm"], 90)
        self.assertIsNone(first["conflict"])

    def test_import_is_idempotent(self):
        parsed = parse_import("timeline.json", TAKEOUT)
        first = import_batch(self.db, parsed["source"], "timeline.json", TAKEOUT,
                             samples=parsed["samples"], segments=parsed["segments"])
        second = import_batch(self.db, parsed["source"], "timeline.json", TAKEOUT,
                              samples=parsed["samples"], segments=parsed["segments"])
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(counts(self.db)["segments"], 5)

    def test_unknown_shape_raises(self):
        with self.assertRaises(Exception):
            parse_import("nope.json", json.dumps({"hello": 1}))


class ConflictTest(unittest.TestCase):
    def test_walk_mode_vehicle_speed(self):
        self.assertIn("vehicle", detect_conflict("walk", 6.4, None))

    def test_bus_mode_walking_cadence(self):
        self.assertIn("walking", detect_conflict("bus", 7.0, 105))

    def test_agreement_is_quiet(self):
        self.assertIsNone(detect_conflict("walk", 1.25, 108))
        self.assertIsNone(detect_conflict("bus", 7.0, 4))


class DemoAndExportTest(unittest.TestCase):
    def setUp(self):
        self.db = open_db(":memory:")
        seed_demo(self.db)

    def test_demo_has_days_trips_patterns_and_one_conflict(self):
        self.assertEqual(len(days(self.db)), 21)
        self.assertGreater(len(journeys(self.db)), 20)
        p = patterns(self.db)
        self.assertGreater(p["legs_total"], 60)
        self.assertEqual(p["conflicts"], 1)
        self.assertIsNotNone(p["walk_speed_mps"]["median"])

    def test_demo_seed_is_idempotent(self):
        before = counts(self.db)
        seed_demo(self.db)
        self.assertEqual(counts(self.db), before)

    def test_exports(self):
        bundle = export_fhir(self.db)
        self.assertEqual(bundle["resourceType"], "Bundle")
        kinds = {e["resource"]["code"]["text"] for e in bundle["entry"]}
        self.assertIn("Walking leg", kinds)
        self.assertIn("Number of steps", kinds)
        hk = export_healthkit(self.db)
        self.assertTrue(all(s["type"].startswith("HKQuantityTypeIdentifier")
                            for s in hk["samples"]))
        full = export_json(self.db)
        self.assertEqual(full["format"], "wanderlust-export")
        # re-import into a fresh store reproduces the records
        fresh = open_db(":memory:")
        text = json.dumps(full)
        parsed = parse_import("wanderlust-export.json", text)
        import_batch(fresh, parsed["source"], "wanderlust-export.json", text,
                     samples=parsed["samples"], segments=parsed["segments"])
        self.assertEqual(counts(fresh)["samples"], counts(self.db)["samples"])
        self.assertEqual(counts(fresh)["segments"], counts(self.db)["segments"])


if __name__ == "__main__":
    unittest.main()
