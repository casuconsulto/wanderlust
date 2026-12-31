# how it works

## the gap it closes

health apps know your walking speed per day. timeline apps know your
trips per segment. neither knows "that walk to the bus stop took twelve
minutes at 1.25 m/s, and the cadence agrees." wanderlust joins the two
by time window and keeps both sides of the evidence.

## layers

1. **sources** — files you export yourself: apple health `export.xml`
   or scheduled hourly health buckets, google timeline (takeout zip,
   semantic json, device `Timeline.json`), or wanderlust's own json.
   no account linking, no scraping, no stored coordinates.
2. **store** — one sqlite file, typed tables, wal mode. `samples` and
   `segments` hold raw records exactly as imported, each tagged with its
   source and import batch. `legs` and `journeys` are derived.
3. **leg builder** — rebuilds legs and journeys from raw records after
   every import. delete the derived tables and nothing is lost.
4. **views** — server-rendered days / day-by-hour / trips / patterns /
   import panes, a json api, and three export shapes. one renderer
   serves both the live service and the static fallback snapshot. a
   private deployment gates every view behind unified auth (oidc).

## legs and journeys

a leg is one continuous segment in one mode. legs chain into a journey
when the gap between them is at most 30 minutes, or a place visit of at
most 45 minutes sits between them. a morning walk–bus–walk is one
journey of three legs; the evening walk home is its own.

## mode, evidence, conflict

the timeline's mode classification is primary. health evidence is
computed for every leg anyway: steps inside the leg window (pro-rated by
overlap), cadence in steps per minute, and walking-speed samples. when
evidence disagrees with the primary mode — walk mode at vehicle speed,
bus mode at walking cadence — the leg carries a conflict note and both
readings stay visible. wanderlust never silently reclassifies your trip.

## speeds

- **raw speed**: distance over elapsed time. always shown when distance
  is known. includes red lights, conversations, and tying your shoe.
  that honesty is the point.
- **moving speed**: a labeled estimate, the time-weighted mean of
  walking-speed samples above 0.2 m/s inside the leg window, shown only
  when at least three such samples exist. the basis travels with the
  number.

## daily aggregates

a day can carry both a daily aggregate record and intraday samples for
the same quantity. daily sums prefer the widest-span records so the two
shapes never double count. averages (speed, step length, asymmetry,
double support) are plain means of the day's samples.

## the template this instance proves

wanderlust is instance 1 of the open-source-life pattern: repo that does
the thing, docs that explain it, managed version later. the repo layout,
docs skeleton, deploy shape, free/paid line, and export contract here
are what instance 2 copies without re-deciding. shared pieces (identity,
billing, inference) are declared in the spec and arrive with the slices
that need them, not before.
