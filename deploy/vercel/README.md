# managed shape

the managed version, when it exists, is a thin frontend shell in front of
the same box service: identity and billing are shared pieces, the store
stays per-service sqlite, and the free tier is limited by history length
and import volume. slice 1 ships the self-hosted service and a synthetic
demo preview only; no public signup exists yet.
