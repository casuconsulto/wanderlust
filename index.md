# wanderlust — index

agents: read this first. self-hostable walking-telemetry log, template
instance 1 of the open-source-life pattern. spec: `~/workspace/specs/wanderlust.md`.

- README.md: front door — run it, import, deploy, export.
- casu.json: manifest (type/tier/embed/docs/tests/proof).
- casu-plugin.js: vendored plug-in signature.
- server/: javascript (bun) service; python originals kept as rollback. open server/index.md.
- public/: style.css + app.js (theme selection, drag-and-drop import).
- assets/: og image, favicon, icons, manifest (tools/make-assets.py).
- docs/: setup, how-it-works, decisions, api + generated code.md.
- tests/: bun test suites + python unittest (rollback). open tests/index.md.
- scripts/: docgen + static fallback builder.
- fixtures/: synthetic import files for trying the parsers.
- deploy/: box unit template + managed-shape notes.

privacy boundary: public surfaces carry synthetic demo data only.
real health/location data never enters this repo or a public preview.
