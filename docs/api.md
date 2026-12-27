# api

json over http, same process as the ui. field names here are contract;
tests pin them.

## read

### `GET /healthz`

open demo: `{"ok": true, "service": "wanderlust", "version": "...", "demo": true, "counts": {...}}`.
private mode: exactly `{"ok": true, "service": "wanderlust", "version": "...", "demo": false, "auth_configured": true}` — no counts, authenticated or not.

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
each date links to its day page in the ui.

### `GET /api/day/<YYYY-MM-DD>`

one day at hour grain: `{"date", "summary", "hours", "legs", "places"}`.
`hours` is 24 rows (`hour` 0–23 plus whichever kinds have hour-grain
records that hour); daily aggregates never masquerade as hour data.
`legs` is every leg starting that local day, same shape as journey legs.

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
apple health xml, google takeout zip, semantic location history json,
device `Timeline.json` / `location-history.json`, wanderlust json.
coordinates and place ids are never stored; only segment mode, time,
distance, and place label persist. response:

```json
{"ok": true, "inserted": 412, "skipped": 0, "deduped": 0,
 "journeys": 41, "legs": 71,
 "batches": [{"file": "takeout.zip!Takeout/.../2026_DECEMBER.json",
              "duplicate": false, "batch_id": 3,
              "inserted": 412, "skipped": 0}]}
```

a zip imports as one batch per relevant member. re-importing the same
file changes nothing; overlapping monthly files and legacy/device
overlap dedupe by segment identity. in demo mode import is refused
with 403. size cap 256 MB.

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

two shapes. the public demo is open, synthetic, and refuses import.
private mode (`WANDERLUST_PRIVATE=1`) gates every pane, api route,
export, and import behind passcode + passkey; unauthenticated requests
get a login redirect (pages) or 401 (api), and no private data is
present in the response. auth fails closed with 503 when unconfigured.

- `POST /api/auth` — passcode login. rate limited: 10 failures per
  5 minutes per ip, then 429.
- `POST /api/auth/passkey` — `{"action": "login-options" | "login" |
  "register-options" | "register" | "list" | "remove"}`. login actions
  are public; register/list/remove need a session. passkeys are
  per-host relying party, resident key required.
- `POST /api/auth/logout` — clears the session cookie.
- `GET /api/auth/status` — session state; enrolled count only when
  authenticated.
- `GET /api/auth` — configured + enrolled-by-rp summary for health
  probes. counts only, no credential material.

session cookie: hmac-signed, 24h, `HttpOnly`, `SameSite=Strict`,
`Secure` on https. cookie-authenticated posts must carry a same-origin
`Origin` or `Referer`.
