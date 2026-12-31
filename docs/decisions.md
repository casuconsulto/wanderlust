# decisions

choices made, and why, so nobody re-litigates them. amend by editing
this file in the same change that changes the behavior.

## telemetry base layer, no goals

wanderlust records and joins; it does not set targets, streaks, or
scores. a goal layer can consume the same store later as a separate
project. baking goals into the base would contaminate the record with
judgment.

## file import first, scheduled where the source allows

exports you generate yourself are the ingest contract: takeout zip,
device timeline export, health xml. where health buckets are queryable
on a schedule, an hourly sync imports them idempotently; timeline
arrives as owner-generated exports a watcher picks up. nothing here
holds a google credential.

## hourly is the finest synced health grain

synced apple health exposes metric buckets, not raw samples. hourly
buckets are the reporting grain: day pages drill to hours, patterns
aggregate by hour. a corrected bucket upserts by bucket identity
instead of double-counting. partial current buckets are held back
until closed and settled, so re-imports stay idempotent.

## coordinates are never stored

timeline imports keep segment mode, time, distance, and place label.
coordinates, place ids, raw paths, and raw signals are dropped at
parse time and asserted absent from the store. a takeout that contains
only settings and encrypted backups errors by name and points at the
phone export.

## javascript (bun) standard library only

supersedes "python standard library only" (oz 2026-12-31, estate-wide
python->js port): bun ships sqlite in stdlib, so the zero-dependency
one-command self-host story survives the move. the python original
stays in tree as rollback against the same store and session file.
demo seeding replicates python's `random.Random(343)` exactly, so the
synthetic dataset is byte-identical across implementations.

## leg is the atomic unit

door-to-door "trips" hide the walk inside the bus ride. legs preserve
mode boundaries; journeys recover the door-to-door story by chaining.
gap thresholds (30 min, 45 min place) are constants in `legs.js`, tuned
against real data once private use starts.

## timeline mode primary, conflicts preserved

reclassifying silently would make the record lie smoothly. the primary
mode stands, the evidence stands beside it, and disagreement is a
first-class, visible state (◆ in the ui, `conflict` in the api).

## raw speed always, moving speed labeled

an unlabeled "speed" that quietly strips waiting time is how telemetry
starts flattering you. raw is the number; moving is an estimate with
its basis attached, or absent.

## synthetic data on every public surface

the repo, the demo deployment, and the static fallback contain only
deterministic synthetic data for a fictional person, place labels only,
no coordinates. import is refused in demo mode by the server, not just
hidden in the ui.

## export speaks provider language

fhir `Observation` bundle and healthkit-shaped samples, alongside the
complete re-importable json. the export shape is the contract other
instances and other tools build against.

## free/paid line

repo free forever self-hosted. managed, when it exists, charges for
compute and time — capacity, history, support — never for the idea or
the code. free tier limited by history length and import volume.
