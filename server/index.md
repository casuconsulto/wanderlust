# server

- app.js: http service entry (ui panes, json api, import, export, healthz).
- wanderlust/: the modules — db, importers, legs, queries, export, demo, render, auth, cli.
  bun standard library only; no install step.
- app.py + wanderlust/*.py: python originals, kept as rollback (same db,
  same session file; unit exec swap restores them).
