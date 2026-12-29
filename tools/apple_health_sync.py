#!/usr/bin/env python3
"""apple health (healthkit via muse health-cli) -> wanderlust json sync.

reads hourly metric buckets from `/opt/hatch/bin/health-cli query metrics
--provider healthkit` (daily buckets as fallback), transforms them into
wanderlust-json samples, and writes / imports / pushes them. stdlib only.

why buckets, not raw samples: `query samples --list-fields` returns no
sample types for this account, so the metrics rollup is the only route.
that caps fidelity at one aggregate per hour per kind (see below).

field mapping (health-cli name -> wanderlust kind). only the `_average`
variant of each averaged quantity is taken: emitting average+max+min as
three samples of the same kind over the same bucket would triple-count
in every downstream sum/average, since the sample shape has no statistic
field. max/min are dropped on purpose.

  step_count                              -> steps               count  (sum)
  distance_walking_running_meters         -> distance_m          m      (sum)
  flights_climbed                         -> flights             count  (sum)
  walking_speed_average                   -> walking_speed_mps   m/s    (avg)
  walking_step_length_average             -> step_length_m       m      (avg)
  walking_asymmetry_percentage_average    -> asymmetry_pct       %      (avg)
  walking_double_support_percentage_average -> double_support_pct %     (avg)
  active_energy_burned_kcal               -> active_energy_kcal  kcal   (sum)
  basal_energy_burned_kcal                -> basal_energy_kcal   kcal   (sum)
  headphone_audio_exposure_average        -> headphone_db        dBASPL (avg)

units/scales, verified 2026-12-26 against live bucket magnitudes
(classes only, no values recorded): walking speed and step length are
already SI (m/s, m -- magnitudes in (0, 3], not km/h or cm). the two
percentage fields are fractions in [0, 1], like the raw healthkit
quantity the xml importer scales by 100, so they are scaled by 100
here too. a value > 1 cannot be a fraction of a percentage bounded by
100%, so it is taken as already-percent and left alone; that keeps the
transform correct if the provider ever normalizes the other way.

idempotence / double-counting: output bytes are a pure function of the
bucket set (sorted samples, fixed json shape, no generated-at stamp),
so re-importing the same window is a duplicate batch and overlapping
windows dedupe per sample. the one hole is a bucket whose value
*changes* after import (late phone sync into a past hour): the store's
dedupe key includes the value, so the corrected row lands beside the
stale one and sums double-count that hour. mitigations here: the
current partial bucket is never emitted (--include-partial overrides),
and --settle-hours holds back recently-closed buckets so late syncs
land before first import. the real fix belongs in the store: dedupe
identity (kind, start, end, source) without value, upserting value on
conflict. until then, prefer a settle window over a wide overlap.

privacy: summaries print counts and date ranges only, never values.
the payload itself goes only where --out/--stdout/--import-local/
--push-ssh sends it. ssh/scp argv carries paths, never payload/secrets.

examples:
  apple_health_sync.py                      # dry run, last 14 days, counts
  apple_health_sync.py --out sync.json
  apple_health_sync.py --import-local ~/wanderlust.db
  apple_health_sync.py --push-ssh box:/home/oz/wanderlust.db
  apple_health_sync.py --backfill 2026-10-30 --import-local ~/wanderlust.db
"""

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

DEFAULT_HEALTH_CLI = "/opt/hatch/bin/health-cli"
DEFAULT_TZ = "America/Chicago"
SOURCE = "apple-health"

# health-cli field -> (wanderlust kind, unit, scale)
# scale "pct" = fraction->percent with the >1 guard described above.
FIELD_MAP = {
    "step_count": ("steps", "count", 1),
    "distance_walking_running_meters": ("distance_m", "m", 1),
    "flights_climbed": ("flights", "count", 1),
    "walking_speed_average": ("walking_speed_mps", "m/s", 1),
    "walking_step_length_average": ("step_length_m", "m", 1),
    "walking_asymmetry_percentage_average": ("asymmetry_pct", "%", "pct"),
    "walking_double_support_percentage_average": ("double_support_pct", "%", "pct"),
    "active_energy_burned_kcal": ("active_energy_kcal", "kcal", 1),
    "basal_energy_burned_kcal": ("basal_energy_kcal", "kcal", 1),
    "headphone_audio_exposure_average": ("headphone_db", "dBASPL", 1),
}
FIELDS = sorted(FIELD_MAP)
COUNT_KINDS = {"steps", "flights"}


def scale_value(raw, scale):
    value = float(raw)
    if scale == "pct":
        return value * 100 if value <= 1 else value
    return value * scale


def normalize_value(kind, value):
    """stable numeric form: 6dp rounding kills float noise from scaling,
    integral counts stay ints so bytes don't churn between runs."""
    value = round(value, 6)
    if kind in COUNT_KINDS and value == int(value):
        return int(value)
    return value


def bucket_bounds(record, interval, tz):
    """(start, end) aware datetimes for one metrics bucket, or None.

    hourly buckets carry hour="YYYY-MM-DD HH" (local wall time in the
    user's timezone); daily buckets carry date="YYYY-MM-DD". end is
    start + elapsed bucket length, computed on the epoch so a fall-back
    DST hour still spans exactly 3600s. the repeated wall hour on
    fall-back day is ambiguous in the source shape itself (no offset),
    so it resolves to the first occurrence -- a known fidelity limit.
    """
    if interval == "hourly":
        raw = record.get("hour")
        if raw is None and record.get("date") is not None:
            raw = f"{record['date']} {int(record.get('hour_of_day', 0)):02d}"
        if raw is None:
            return None
        text = str(raw).replace("T", " ").strip()
        for fmt in ("%Y-%m-%d %H", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
            try:
                naive = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            return None
        start = naive.replace(tzinfo=tz)
        end = datetime.fromtimestamp(start.timestamp() + 3600, tz)
        return start, end
    raw = record.get("date") or record.get("week_start")
    if raw is None:
        return None
    try:
        day = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None
    start = datetime.combine(day, time.min, tz)
    span_days = 7 if interval == "weekly" else 1
    end = datetime.combine(day + timedelta(days=span_days), time.min, tz)
    return start, end


def extract_records(payload, node=None):
    """bucket list from a health-cli metrics payload.

    multi-device windows move buckets into per-device node_groups and
    must never be summed across devices, so refuse unless one node is
    selected (or there is exactly one).
    """
    if not isinstance(payload, dict):
        raise ValueError("health-cli payload is not a json object")
    groups = payload.get("node_groups")
    if groups:
        if node is not None:
            for group in groups:
                if str(group.get("node_id")) == str(node):
                    return group.get("records") or []
            raise ValueError(f"node {node} not in payload")
        if len(groups) > 1:
            ids = [str(g.get("node_id")) for g in groups]
            raise ValueError(
                "multi-device payload; refusing to merge, pass --node "
                f"with one of: {', '.join(ids)}"
            )
        return groups[0].get("records") or []
    return payload.get("records") or []


def transform(payload, interval, tz_name=DEFAULT_TZ, now=None,
              include_partial=False, settle_hours=0.0, node=None):
    """metrics payload -> (wanderlust payload dict, stats dict).

    stats carries counts/date range only, safe to print. buckets whose
    end is after `now - settle_hours` are held back (partial bucket by
    default) so an imported bucket is not still accumulating.
    """
    tz = ZoneInfo(tz_name)
    now = now or datetime.now(tz)
    cutoff = now - timedelta(hours=settle_hours)
    records = extract_records(payload, node=node)
    samples = []
    seen = set()
    stats = Counter()
    stats["buckets"] = len(records)
    for record in records:
        bounds = bucket_bounds(record, interval, tz)
        if bounds is None:
            stats["buckets_unparsed"] += 1
            continue
        start, end = bounds
        if not include_partial and end > cutoff:
            stats["buckets_held_partial"] += 1
            continue
        for field, (kind, unit, scale) in FIELD_MAP.items():
            raw = record.get(field)
            if raw is None or isinstance(raw, bool):
                continue
            try:
                value = normalize_value(kind, scale_value(raw, scale))
            except (TypeError, ValueError):
                stats["values_skipped"] += 1
                continue
            if value < 0:
                stats["values_skipped"] += 1
                continue
            sample = {
                "kind": kind,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "value": value,
                "unit": unit,
                "source": SOURCE,
            }
            key = (kind, sample["start"], sample["end"], repr(value))
            if key in seen:
                stats["samples_deduped"] += 1
                continue
            seen.add(key)
            samples.append(sample)
    samples.sort(key=lambda s: (s["start"], s["kind"], s["end"]))
    by_kind = Counter(s["kind"] for s in samples)
    stats["samples"] = len(samples)
    coverage = payload.get("coverage") or {}
    summary = {
        "interval": interval,
        "buckets": stats["buckets"],
        "buckets_held_partial": stats["buckets_held_partial"],
        "buckets_unparsed": stats["buckets_unparsed"],
        "samples": stats["samples"],
        "samples_deduped": stats["samples_deduped"],
        "values_skipped": stats["values_skipped"],
        "by_kind": dict(sorted(by_kind.items())),
        "range": [samples[0]["start"], samples[-1]["end"]] if samples else None,
        "coverage_complete": coverage.get("complete"),
    }
    document = {
        "format": "wanderlust-json",
        "version": 1,
        "samples": samples,
        "segments": [],
    }
    return document, summary


def render(document):
    """deterministic bytes: same bucket set -> identical file, so the
    store's batch hash dedupes whole re-imports."""
    return json.dumps(document, indent=1, sort_keys=True) + "\n"


def run_health_cli(health_cli, start, end, interval):
    cmd = [
        health_cli, "query", "metrics", "--provider", "healthkit",
        "--start-date", start.isoformat(), "--end-date", end.isoformat(),
        "--interval", interval, "--fields", ",".join(FIELDS),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"health-cli {interval} query failed (exit {proc.returncode}): "
            f"{proc.stderr.strip()[:300]}"
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"health-cli {interval} output is not json: {exc}")


def fetch(args, start, end):
    """(payload, interval used). auto = hourly, daily on failure."""
    if args.from_file:
        with open(args.from_file, encoding="utf-8") as fh:
            return json.load(fh), args.interval if args.interval != "auto" else "hourly"
    if args.interval in ("hourly", "daily", "weekly"):
        return run_health_cli(args.health_cli, start, end, args.interval), args.interval
    try:
        return run_health_cli(args.health_cli, start, end, "hourly"), "hourly"
    except RuntimeError as hourly_err:
        try:
            return run_health_cli(args.health_cli, start, end, "daily"), "daily"
        except RuntimeError:
            raise hourly_err


def resolve_window(args, tz):
    today = datetime.now(tz).date()
    end = date.fromisoformat(args.end) if args.end else today
    if args.start:
        start = date.fromisoformat(args.start)
    elif args.backfill is not None:
        start = (date.fromisoformat(args.backfill) if args.backfill
                 else today - timedelta(days=730))
    else:
        start = end - timedelta(days=args.days - 1)
    if start > end:
        raise ValueError(f"start {start} is after end {end}")
    return start, end


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def import_local(db_path, text):
    """import via the wanderlust cli in a temp file; returns its stdout
    (paths + counts only). temp file is removed either way."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    fd, tmp = tempfile.mkstemp(prefix=f"wanderlust-health-{digest}-",
                               suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        env = dict(os.environ)
        env["PYTHONPATH"] = os.path.join(repo_root(), "server")
        proc = subprocess.run(
            [sys.executable, "-m", "wanderlust.cli", "--db",
             os.path.abspath(os.path.expanduser(db_path)), "import", tmp],
            capture_output=True, text=True, env=env, cwd=repo_root(),
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"local import failed (exit {proc.returncode}): "
                f"{proc.stderr.strip()[:300]}")
        return proc.stdout.strip()
    finally:
        os.unlink(tmp)


def ssh_commands(target, text, remote_dir, identity=None):
    """(scp argv, ssh argv, remote tmp path) for --push-ssh host:dbpath.

    argv carries only paths; the payload travels as the scp'd file and
    the remote temp file is deleted in the same ssh command whether or
    not the import succeeds.
    """
    host, sep, db_path = target.partition(":")
    if not sep or not host or not db_path or host.startswith("-"):
        raise ValueError("--push-ssh expects host:/path/to/wanderlust.db")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    remote_tmp = f"/tmp/wanderlust-health-{digest}.json"
    base = ["-o", "BatchMode=yes"]
    if identity:
        identity = os.path.expanduser(identity)
        base += ["-i", identity]
        # agent runs as root, so ssh defaults to /root/.ssh/known_hosts;
        # trust the known_hosts beside the identity key instead
        known_hosts = os.path.join(os.path.dirname(identity), "known_hosts")
        if os.path.exists(known_hosts):
            base += ["-o", f"UserKnownHostsFile={known_hosts}"]
    scp = ["scp", *base, "{local}", f"{host}:{remote_tmp}"]
    if remote_dir == "~" or remote_dir.startswith("~/"):
        # quoted ~ would not expand on the remote shell
        cd_target = '"$HOME"' + (
            "/" + shlex.quote(remote_dir[2:]) if len(remote_dir) > 2 else "")
    else:
        cd_target = shlex.quote(remote_dir)
    remote = (
        f"cd {cd_target} && "
        f"PYTHONPATH=server python3 -m wanderlust.cli "
        f"--db {shlex.quote(db_path)} import {shlex.quote(remote_tmp)}; "
        f"rc=$?; rm -f {shlex.quote(remote_tmp)}; exit $rc"
    )
    ssh = ["ssh", *base, host, remote]
    return scp, ssh, remote_tmp


def push_ssh(target, text, remote_dir, identity=None):
    scp, ssh, _ = ssh_commands(target, text, remote_dir, identity)
    fd, tmp = tempfile.mkstemp(prefix="wanderlust-health-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        scp = [tmp if part == "{local}" else part for part in scp]
        proc = subprocess.run(scp, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(
                f"scp failed (exit {proc.returncode}): "
                f"{proc.stderr.strip()[:300]}")
        proc = subprocess.run(ssh, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(
                f"remote import failed (exit {proc.returncode}): "
                f"{proc.stderr.strip()[:300]}")
        return proc.stdout.strip()
    finally:
        os.unlink(tmp)


def build_parser():
    p = argparse.ArgumentParser(
        prog="apple_health_sync",
        description="apple health hourly buckets -> wanderlust json. "
                    "default is a counts-only dry run.")
    p.add_argument("--start", help="window start YYYY-MM-DD")
    p.add_argument("--end", help="window end YYYY-MM-DD (default today)")
    p.add_argument("--days", type=int, default=14,
                   help="window length when --start/--backfill absent (14)")
    p.add_argument("--backfill", nargs="?", const="", default=None,
                   metavar="YYYY-MM-DD",
                   help="backfill from DATE (bare: 730 days back)")
    p.add_argument("--interval", choices=["auto", "hourly", "daily", "weekly"],
                   default="auto", help="bucket size; auto=hourly, daily fallback")
    p.add_argument("--tz", default=DEFAULT_TZ,
                   help=f"bucket timezone (default {DEFAULT_TZ})")
    p.add_argument("--include-partial", action="store_true",
                   help="emit the still-accumulating current bucket too")
    p.add_argument("--settle-hours", type=float, default=0.0,
                   help="hold back buckets that closed < N hours ago")
    p.add_argument("--node", help="device node_id for multi-device payloads")
    p.add_argument("--health-cli", default=DEFAULT_HEALTH_CLI)
    p.add_argument("--from-file",
                   help="transform a saved health-cli json payload instead "
                        "of querying (testing/replay)")
    p.add_argument("--require-complete", action="store_true",
                   help="fail if health-cli coverage is incomplete")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--out", metavar="FILE", help="write payload json here")
    mode.add_argument("--stdout", action="store_true",
                      help="write payload json to stdout (summary to stderr)")
    mode.add_argument("--import-local", metavar="DB",
                      help="import into a local wanderlust sqlite via its cli")
    mode.add_argument("--push-ssh", metavar="HOST:DBPATH",
                      help="scp payload to HOST, import into DBPATH there, "
                           "delete the remote temp file")
    p.add_argument("--remote-dir", default="~/wanderlust",
                   help="wanderlust checkout on the ssh host")
    p.add_argument("--identity", help="ssh identity file path")
    p.add_argument("--dry-run", action="store_true",
                   help="counts only; overrides any output mode")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    tz = ZoneInfo(args.tz)
    try:
        start, end = resolve_window(args, tz)
        payload, interval = fetch(args, start, end)
        document, summary = transform(
            payload, interval, tz_name=args.tz,
            include_partial=args.include_partial,
            settle_hours=args.settle_hours, node=args.node)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    summary["window"] = [start.isoformat(), end.isoformat()]
    if args.require_complete and summary["coverage_complete"] is False:
        print(json.dumps(summary, sort_keys=True), file=sys.stderr)
        print("error: coverage incomplete; sync the phone and retry",
              file=sys.stderr)
        return 1
    text = render(document)
    dry = args.dry_run or not (
        args.out or args.stdout or args.import_local or args.push_ssh)
    try:
        if dry:
            print(json.dumps(summary, sort_keys=True))
        elif args.stdout:
            print(json.dumps(summary, sort_keys=True), file=sys.stderr)
            sys.stdout.write(text)
        elif args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text)
            summary["out"] = args.out
            print(json.dumps(summary, sort_keys=True))
        elif not document["samples"]:
            print(json.dumps(summary, sort_keys=True))
            print("no samples in window; nothing imported", file=sys.stderr)
        elif args.import_local:
            result = import_local(args.import_local, text)
            print(json.dumps(summary, sort_keys=True))
            print(result)
        elif args.push_ssh:
            result = push_ssh(args.push_ssh, text, args.remote_dir,
                              identity=args.identity)
            print(json.dumps(summary, sort_keys=True))
            print(result)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
