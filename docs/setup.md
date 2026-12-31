# setup

zero to running, no prior knowledge assumed.

## requirements

- bun 1.0 or newer. check with `bun --version`.
- nothing else. wanderlust uses only the bun/node standard library:
  `bun:sqlite` for the store, `node:http` for the service. there is no
  install step and no dependency tree to audit. (the python original
  stays in tree as rollback: `bun server/app.js`.)

## run locally

```sh
git clone https://github.com/casuconsulto/wanderlust
cd wanderlust
bun server/app.js
```

open `http://127.0.0.1:8148`. you get four panes: days (each date opens
an hour-by-hour day page), trips, patterns, import. the store is created
as `wanderlust.db` in the repo root on first run.

## configuration

all configuration is environment variables; there is no config file.

| variable | default | meaning |
| --- | --- | --- |
| `PORT` | `8148` | listen port |
| `HOST` | `127.0.0.1` | listen host |
| `WANDERLUST_DB` | `./wanderlust.db` | sqlite store path |
| `WANDERLUST_TZ` | `UTC` | timezone for day boundaries, e.g. `America/Chicago` |
| `WANDERLUST_DEMO` | unset | `1` seeds synthetic data and disables import |
| `WANDERLUST_PRIVATE` | unset | `1` gates everything behind unified auth oidc |
| `AUTH_CLIENT_WANDERLUST_PRIVATE_SECRET` | unset | oidc client secret for client `wanderlust-private` |
| `WANDERLUST_OIDC_SESSION_FILE` | beside db | server-side session store, mode 600 |
| `WANDERLUST_ORIGINS` | private host | comma list of allowlisted origins for the csrf brake |
| `WANDERLUST_IDLE_EXIT_SECONDS` | `600` private, `0` else | exit after this long idle (socket activation) |

private mode fails closed: if the oidc client secret or origins are
missing or invalid, panes and api answer 503 and no data is served.

## get your data in

### apple health

iphone health app → your profile picture → "export all health data".
unzip the result and drop `export.xml` on the import pane. wanderlust
reads the walking quantity types and ignores the rest.

### google timeline

google takeout → location history (timeline) only → zip to drive, then
drop the whole zip on the import pane. monthly semantic json files and
the phone's own export (google maps → settings → location & privacy →
timeline → export, `Timeline.json`) work too. activity segments become
legs; place visits become stops. coordinates are never stored.

### cli instead of the browser

```sh
bun server/wanderlust/cli.js --db wanderlust.db import export.xml takeout.zip Timeline.json
bun server/wanderlust/cli.js --db wanderlust.db counts
```

re-feeding the same zip or overlapping monthly files is safe; imports
dedupe. an hourly apple health sync tool lives at
`tools/apple_health_sync.py` for setups where health buckets are
queryable on a schedule.

## run it as a service

`deploy/box/` holds systemd templates: `wanderlust.service` +
`.socket` (synthetic demo preview) and `wanderlust-private.service` +
`.socket` (authenticated) — both socket-activated on-demand tenants
that exit when idle; a resident deployment just enables the service
without its socket and leaves idle-exit at 0. copy the repo to your box, adjust
paths and user, keep `WANDERLUST_DB` and `WANDERLUST_AUTH_STORE` outside
the app directory in a mode-700 data dir, put secrets in a mode-600
environment file, and put a tls reverse proxy (caddy is two lines) in
front of `127.0.0.1:8148`.

## privacy posture

- the public demo deployment runs `WANDERLUST_DEMO=1`: synthetic data,
  import refused. real data never goes on a public surface.
- a private copy binds localhost by default. to expose it, run
  `WANDERLUST_PRIVATE=1` with unified auth configured; everything
  but the login page, minimal health, and login assets requires a
  session.
- exports are complete and re-importable; leaving is a file copy.
