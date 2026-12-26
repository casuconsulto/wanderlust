# setup

zero to running, no prior knowledge assumed.

## requirements

- python 3.10 or newer. check with `python3 --version`.
- nothing else. wanderlust uses only the python standard library:
  `sqlite3` for the store, `http.server` for the service. there is no
  install step and no dependency tree to audit.

## run locally

```sh
git clone https://github.com/casuconsulto/wanderlust
cd wanderlust
python3 server/app.py
```

open `http://127.0.0.1:8148`. you get four panes: days, trips, patterns,
import. the store is created as `wanderlust.db` in the repo root on first
run.

## configuration

all configuration is environment variables; there is no config file.

| variable | default | meaning |
| --- | --- | --- |
| `PORT` | `8148` | listen port |
| `HOST` | `127.0.0.1` | listen host |
| `WANDERLUST_DB` | `./wanderlust.db` | sqlite store path |
| `WANDERLUST_TZ` | `UTC` | timezone for day boundaries, e.g. `America/Chicago` |
| `WANDERLUST_DEMO` | unset | `1` seeds synthetic data and disables import |

## get your data in

### apple health

iphone health app → your profile picture → "export all health data".
unzip the result and drop `export.xml` on the import pane. wanderlust
reads the walking quantity types and ignores the rest.

### google timeline

google takeout → location history → semantic location history. drop the
monthly json files (the ones with `timelineObjects`) on the import pane.
activity segments become legs; place visits become stops.

### cli instead of the browser

```sh
PYTHONPATH=server python3 -m wanderlust.cli --db wanderlust.db import export.xml 2026_DECEMBER.json
PYTHONPATH=server python3 -m wanderlust.cli --db wanderlust.db counts
```

## run it as a service

`deploy/box/wanderlust.service` is a systemd unit template. copy the repo
to your box, adjust the paths and user, keep `WANDERLUST_DB` outside the
app directory, and put a tls reverse proxy (caddy is two lines) in front
of `127.0.0.1:8148`.

## privacy posture

- the public demo deployment runs `WANDERLUST_DEMO=1`: synthetic data,
  import refused. real data never goes on a public surface.
- a private copy binds localhost by default. if you expose it, put
  authentication in the reverse proxy until wanderlust grows its own.
- exports are complete and re-importable; leaving is a file copy.
