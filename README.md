# wanderlust

a self-hostable walking-telemetry log. it imports phone health telemetry
and location-timeline segments from files, joins them into walking legs
and journeys, and shows days, trips, and patterns. no goals, no streaks,
no targets — a telemetry base layer you learn your patterns from.

your health and location data is the most sensitive combination a phone
produces, so wanderlust is built to run on your own box: one python
process, one sqlite file, no accounts, no telemetry phoning home. the
public demo runs on synthetic data for a person who does not exist.

## what you need

- python 3.10 or newer (standard library only — nothing to install)
- a health export and/or a timeline export (formats below)

## run it

```sh
git clone https://github.com/casuconsulto/wanderlust
cd wanderlust
python3 server/app.py
# open http://127.0.0.1:8148 and drop your files on the import pane
```

that is the whole setup. the store is `wanderlust.db` beside the code
(override with `WANDERLUST_DB`). set `WANDERLUST_TZ` to your timezone so
day boundaries land where your days do:

```sh
WANDERLUST_TZ=America/Chicago python3 server/app.py
```

try it with synthetic data first, no files needed:

```sh
WANDERLUST_DEMO=1 python3 server/app.py
```

## import formats

- **apple health** `export.xml` — walking quantity types (steps, distance,
  flights, walking speed, step length, asymmetry, double support, energy,
  headphone audio exposure). health app → profile → export all health data.
- **google timeline** — takeout zip, semantic location history json, or
  the phone's `Timeline.json` export. activity segments and place
  visits; coordinates are never stored.
- **wanderlust json** — this project's own export shape; re-importable.

drag and drop onto the import pane, or use the cli:

```sh
PYTHONPATH=server python3 -m wanderlust.cli import export.xml timeline.json
```

imports are idempotent, including overlapping monthly files and
re-fed zips. raw records are kept as imported (timeline coordinates
dropped at parse); legs and journeys are derived and rebuild from raw
at any time. reporting drills down: days → one day by hour with every
leg → patterns by hour.

## how the data flows

```
files ──▶ parsers ──▶ sqlite (samples + segments, raw)
                          │
                          ▼
                    leg builder ──▶ legs + journeys (derived)
                          │
                          ▼
              days / trips / patterns ui + json api + export
```

a **leg** is one continuous segment in one mode — the atomic trip unit.
legs chain into a **journey** across short gaps and brief stops. the
timeline's mode is primary; health evidence (step cadence, walking-speed
samples) is kept beside it, and when the two disagree the conflict is
shown, not silently resolved. raw speed is distance over elapsed time,
red lights included. moving speed is an estimate from walking-speed
samples inside the leg, labeled as an estimate wherever it appears.

## deploy the managed shape

wanderlust is instance 1 of a pattern: repo + docs + (later) a managed
version. the managed shape is one small service behind a reverse proxy:

- `deploy/box/` — systemd unit templates (demo, and private
  socket-activated)
- put caddy (or any tls reverse proxy) in front of `127.0.0.1:8148`
- keep the sqlite file outside the deployed app directory so redeploys
  never touch data
- `WANDERLUST_DEMO=1` for a public synthetic demo; real data only on a
  `WANDERLUST_PRIVATE=1` copy (passcode + passkey, fails closed when
  unconfigured) or a local one

## free / paid

the repo is free forever, self-hosted — that is the point. a managed
version, when it exists, charges for running it for you: capacity,
history, support. never for the idea or the code. the free tier is
limited by history length and import volume; self-hosting has no limits.

## export everything and leave

```sh
curl localhost:8148/api/export/json       # complete, re-importable
curl localhost:8148/api/export/fhir       # fhir Observation bundle
curl localhost:8148/api/export/healthkit  # healthkit-shaped samples
```

the json export re-imports into a fresh store and reproduces your data.
the sqlite file is also just a file — copy it and you have everything.

## docs

- [docs/setup.md](docs/setup.md) — zero to running, in detail
- [docs/how-it-works.md](docs/how-it-works.md) — the moving parts and why
- [docs/decisions.md](docs/decisions.md) — choices made, so nobody re-litigates them
- [docs/api.md](docs/api.md) — api shapes and the export contract

## license

WTFPL. do what the fuck you want to.
