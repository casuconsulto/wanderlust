# decisions

choices made, and why, so nobody re-litigates them. amend by editing
this file in the same change that changes the behavior.

## telemetry base layer, no goals

wanderlust records and joins; it does not set targets, streaks, or
scores. a goal layer can consume the same store later as a separate
project. baking goals into the base would contaminate the record with
judgment.

## file import first, manual cadence

exports you generate yourself are the ingest contract. recurring
takeout-by-mailbox ingest is a later, separately decided step. nothing
here reads a mailbox or holds an account credential.

## python standard library only

the preview box runs node 18 (no sqlite in stdlib) and python 3.12
(sqlite built in). zero-dependency python also makes the self-host story
one command on any machine. the cost — no framework conveniences — is
small at this size and keeps the template copyable.

## leg is the atomic unit

door-to-door "trips" hide the walk inside the bus ride. legs preserve
mode boundaries; journeys recover the door-to-door story by chaining.
gap thresholds (30 min, 45 min place) are constants in `legs.py`, tuned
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
