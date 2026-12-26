# api

json over http, same process as the ui. field names here are contract;
tests pin them.

## read

### `GET /healthz`

`{"ok": true, "service": "wanderlust", "version": "...", "demo": false, "counts": {...}}`

### `GET /api/days`

`{"days": [day, ...]}` newest first. a day:

```json
{
  "date": "2026-12-20",
  "steps": 8432, "distance_m": 6120.0, "flights": 4,
  "walking_speed_mps": 1.21, "step_length_m": 0.72,
  "asymmetry_pct": 3.4, "double_support_pct": 28.1,
  "active_energy_kcal": 512,
  "legs": 3, "walk_m": 2460.0, "walk_s": 1980, "conflicts": 0
}
```

kinds absent from the day's records are absent from the object.

### `GET /api/journeys?limit=60`

`{"journeys": [journey, ...]}` newest first. a journey carries its legs:

```json
{
  "id": 12, "date": "2026-12-20", "start": "07:10", "end": "07:55",
  "leg_count": 3, "distance_m": 9660, "modes": ["walk", "bus"],
  "legs": [{
    "id": 31, "mode": "walk", "date": "2026-12-20",
    "start": "07:10", "end": "07:22", "duration_s": 720,
    "distance_m": 900, "raw_speed_mps": 1.25,
    "moving_speed_mps": 1.28,
    "moving_basis": "estimate from 3 walking-speed samples in the leg window",
    "conflict": null,
    "evidence": {"steps": 1310, "cadence_spm": 109}
  }],
  "places": [{"label": "library", "start": "07:55", "end": "12:00"}]
}
```

`moving_speed_mps` and `moving_basis` are null when sample evidence is
absent. `conflict` is a human-readable string when mode and evidence
disagree, else null.

### `GET /api/patterns`

headline counts, walked distance by hour of leg start, legs by mode,
walking raw-speed quartiles.

## import

### `POST /api/import?filename=<name>`

body is the raw file. format is sniffed from filename and content:
apple health xml, takeout semantic json, wanderlust json. response:

```json
{"ok": true, "duplicate": false, "batch_id": 3,
 "inserted": 412, "skipped": 0, "journeys": 41, "legs": 71}
```

re-importing the same file returns `"duplicate": true` and changes
nothing. in demo mode import is refused with 403. size cap 64 MB.

### wanderlust json shape (import and export)

```json
{
  "samples": [{"kind": "steps", "start": "2026-12-01T07:10:00Z",
               "end": "2026-12-01T07:15:00Z", "value": 540, "unit": "count"}],
  "segments": [{"mode": "walk", "start": "2026-12-01T07:10:00Z",
                "end": "2026-12-01T07:22:00Z", "distance_m": 900},
               {"mode": "place", "start": "2026-12-01T07:55:00Z",
                "end": "2026-12-01T12:00:00Z", "place": "library"}]
}
```

sample kinds: `steps`, `distance_m`, `flights`, `walking_speed_mps`,
`step_length_m`, `asymmetry_pct`, `double_support_pct`,
`active_energy_kcal`, `basal_energy_kcal`, `headphone_db`.
timestamps must carry a timezone.

## export

- `GET /api/export/json` — complete store in wanderlust json shape,
  re-importable into a fresh store.
- `GET /api/export/fhir` — fhir `Bundle` of `Observation` resources:
  telemetry samples (loinc where a standard code exists) and walking
  legs with distance / raw speed / moving speed components. conflicts
  ride along as notes.
- `GET /api/export/healthkit` — samples in healthkit identifier form
  (`HKQuantityTypeIdentifier...`).

## auth

none in this slice, by design: private use is a local or
proxy-authenticated copy; the public demo serves synthetic data and
refuses import. authenticated hosting arrives with the managed slice.
