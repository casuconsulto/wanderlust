"""apple_health_sync transform/cli tests, synthetic payloads only."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

import apple_health_sync as sync

TZ = ZoneInfo("America/Chicago")
NOW = datetime(2026, 12, 26, 18, 30, tzinfo=TZ)

# one full synthetic bucket with every mapped field, distinctive values
FULL = {
    "hour": "2026-12-24 07",
    "record_count": 42,
    "step_count": 1234,
    "distance_walking_running_meters": 987.5,
    "flights_climbed": 3,
    "walking_speed_average": 1.31,
    "walking_speed_max": 1.9,
    "walking_step_length_average": 0.72,
    "walking_asymmetry_percentage_average": 0.045,
    "walking_double_support_percentage_average": 0.287,
    "active_energy_burned_kcal": 55.25,
    "basal_energy_burned_kcal": 61.5,
    "headphone_audio_exposure_average": 71.2,
}


def payload(records):
    return {"coverage": {"complete": True}, "records": records}


class TransformTest(unittest.TestCase):
    def test_mapping_units_and_scales(self):
        doc, summary = sync.transform(payload([FULL]), "hourly", now=NOW)
        by_kind = {s["kind"]: s for s in doc["samples"]}
        self.assertEqual(set(by_kind), {
            "steps", "distance_m", "flights", "walking_speed_mps",
            "step_length_m", "asymmetry_pct", "double_support_pct",
            "active_energy_kcal", "basal_energy_kcal", "headphone_db"})
        self.assertEqual(by_kind["steps"]["value"], 1234)
        self.assertEqual(by_kind["steps"]["unit"], "count")
        self.assertEqual(by_kind["distance_m"]["value"], 987.5)
        self.assertEqual(by_kind["flights"]["value"], 3)
        self.assertEqual(by_kind["walking_speed_mps"]["value"], 1.31)
        self.assertEqual(by_kind["step_length_m"]["value"], 0.72)
        # fractions scaled to percent; max variant dropped, not triple-counted
        self.assertAlmostEqual(by_kind["asymmetry_pct"]["value"], 4.5)
        self.assertAlmostEqual(by_kind["double_support_pct"]["value"], 28.7)
        self.assertEqual(by_kind["headphone_db"]["unit"], "dBASPL")
        self.assertTrue(all(s["source"] == "apple-health"
                            for s in doc["samples"]))
        self.assertEqual(summary["samples"], 10)
        self.assertEqual(summary["coverage_complete"], True)

    def test_percentage_already_percent_left_alone(self):
        rec = dict(FULL, walking_double_support_percentage_average=28.7)
        doc, _ = sync.transform(payload([rec]), "hourly", now=NOW)
        val = [s["value"] for s in doc["samples"]
               if s["kind"] == "double_support_pct"][0]
        self.assertAlmostEqual(val, 28.7)

    def test_timezone_winter_and_summer_offsets(self):
        winter, _ = sync.transform(payload([FULL]), "hourly", now=NOW)
        s = winter["samples"][0]
        self.assertEqual(s["start"], "2026-12-24T07:00:00-06:00")
        self.assertEqual(s["end"], "2026-12-24T08:00:00-06:00")
        summer_rec = dict(FULL, hour="2026-07-04 07")
        summer, _ = sync.transform(
            payload([summer_rec]), "hourly",
            now=datetime(2026, 7, 5, tzinfo=TZ))
        self.assertEqual(summer["samples"][0]["start"],
                         "2026-07-04T07:00:00-05:00")

    def test_daily_bucket_bounds(self):
        rec = {"date": "2026-12-24", "record_count": 9, "step_count": 5000}
        doc, _ = sync.transform(payload([rec]), "daily", now=NOW)
        self.assertEqual(doc["samples"][0]["start"],
                         "2026-12-24T00:00:00-06:00")
        self.assertEqual(doc["samples"][0]["end"],
                         "2026-12-25T00:00:00-06:00")

    def test_partial_bucket_excluded_and_settle(self):
        current = dict(FULL, hour="2026-12-26 18")   # ends 19:00 > now 18:30
        closed = dict(FULL, hour="2026-12-26 17")    # ends 18:00 < now
        doc, summary = sync.transform(payload([current, closed]),
                                      "hourly", now=NOW)
        self.assertEqual(summary["buckets_held_partial"], 1)
        self.assertTrue(all(s["start"].startswith("2026-12-26T17")
                            for s in doc["samples"]))
        doc2, _ = sync.transform(payload([current]), "hourly", now=NOW,
                                 include_partial=True)
        self.assertEqual(len(doc2["samples"]), 10)
        # settle window also holds the just-closed bucket
        doc3, summary3 = sync.transform(payload([closed]), "hourly", now=NOW,
                                        settle_hours=2)
        self.assertEqual(doc3["samples"], [])
        self.assertEqual(summary3["buckets_held_partial"], 1)

    def test_deterministic_bytes_regardless_of_record_order(self):
        a = dict(FULL)
        b = dict(FULL, hour="2026-12-24 06", step_count=10)
        text1 = sync.render(sync.transform(payload([a, b]), "hourly",
                                           now=NOW)[0])
        text2 = sync.render(sync.transform(payload([b, a]), "hourly",
                                           now=NOW)[0])
        self.assertEqual(text1, text2)
        self.assertNotIn("exported_at", text1)

    def test_sparse_and_bad_values(self):
        rec = {"hour": "2026-12-24 07", "record_count": 1,
               "step_count": "oops", "flights_climbed": -2,
               "distance_walking_running_meters": 100}
        doc, summary = sync.transform(payload([rec]), "hourly", now=NOW)
        self.assertEqual([s["kind"] for s in doc["samples"]], ["distance_m"])
        self.assertEqual(summary["values_skipped"], 2)

    def test_multi_node_refused_unless_selected(self):
        multi = {"coverage": {"complete": True}, "multi_node": True,
                 "node_groups": [
                     {"node_id": "phone", "records": [FULL]},
                     {"node_id": "watch", "records": [FULL]}]}
        with self.assertRaises(ValueError):
            sync.transform(multi, "hourly", now=NOW)
        doc, _ = sync.transform(multi, "hourly", now=NOW, node="watch")
        self.assertEqual(len(doc["samples"]), 10)


class CliTest(unittest.TestCase):
    def _fixture_file(self, records):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w") as fh:
            json.dump(payload(records), fh)
        self.addCleanup(os.unlink, path)
        return path

    def test_dry_run_summary_has_counts_not_values(self):
        path = self._fixture_file([FULL])
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = sync.main(["--from-file", path, "--start", "2026-12-24",
                            "--end", "2026-12-24"])
        self.assertEqual(rc, 0)
        summary = json.loads(out.getvalue())
        self.assertEqual(summary["samples"], 10)
        for leaked in ("1234", "987.5", "1.31", "71.2", "28.7"):
            self.assertNotIn(leaked, out.getvalue() + err.getvalue())

    def test_hourly_failure_falls_back_to_daily(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "health-cli")
            with open(fake, "w") as fh:
                fh.write("#!/bin/sh\n"
                         "case \"$*\" in *hourly*) exit 3;; esac\n"
                         "echo '{\"coverage\":{\"complete\":true},"
                         "\"records\":[{\"date\":\"2026-12-24\","
                         "\"record_count\":1,\"step_count\":10}]}'\n")
            os.chmod(fake, 0o755)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = sync.main(["--health-cli", fake,
                                "--start", "2026-12-24",
                                "--end", "2026-12-24"])
            self.assertEqual(rc, 0)
            summary = json.loads(out.getvalue())
            self.assertEqual(summary["interval"], "daily")
            self.assertEqual(summary["samples"], 1)

    def test_import_local_idempotent(self):
        from wanderlust.db import counts, open_db
        path = self._fixture_file([FULL])
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "w.db")
            for _ in range(2):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = sync.main(["--from-file", path,
                                    "--start", "2026-12-24",
                                    "--end", "2026-12-24",
                                    "--import-local", db])
                self.assertEqual(rc, 0)
            self.assertEqual(counts(open_db(db))["samples"], 10)

    def test_push_ssh_commands_carry_no_payload_and_clean_up(self):
        scp, ssh, remote_tmp = sync.ssh_commands(
            "box:/home/oz/wanderlust.db", "payload-text", "~/wanderlust",
            identity="~/.ssh/id_ed25519")
        joined = " ".join(scp + ssh)
        self.assertNotIn("payload-text", joined)
        self.assertIn(remote_tmp, joined)
        self.assertIn("rm -f", ssh[-1])
        self.assertIn('"$HOME"/wanderlust', ssh[-1])
        with self.assertRaises(ValueError):
            sync.ssh_commands("-oProxyCommand=evil:/db", "x", "~/wanderlust")

    def test_push_ssh_uses_known_hosts_beside_identity(self):
        with tempfile.TemporaryDirectory() as td:
            kh = os.path.join(td, "known_hosts")
            open(kh, "w").close()
            scp, ssh, _ = sync.ssh_commands(
                "box:/db", "x", "~/wanderlust",
                identity=os.path.join(td, "id.pem"))
            self.assertIn(f"UserKnownHostsFile={kh}", scp)
            self.assertIn(f"UserKnownHostsFile={kh}", ssh)


if __name__ == "__main__":
    unittest.main()
