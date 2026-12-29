# G2 PR-1: Authoritative Runtime Lineage

## Intent

Make `fact_supersessions` the authoritative runtime record for explicit candidate
supersession and resolved conflicts, while preserving the existing state and
projector behavior.

## Decisions

- An approved candidate with `supersedes_fact_id` creates the new fact, commits
the candidate, records the `fact_supersessions` row, marks the old fact
`superseded`, and writes all related events in one SQLite transaction.
- A conflict winner records `(winner, loser, 'supersede')`; the loser remains
`disputed` and keeps the existing `fact.conflict_lost` event/outbox semantics.
- Runtime candidate/conflict paths do not write legacy
`relations.supersedes` / `relations.superseded_by` rows.
- The graph projector synthesizes equivalent temporal graph edges from
`fact_supersessions`, so existing graph history remains available without
runtime legacy writes. Historical legacy relations remain readable.
- No schema migration, historical backfill, production operation, or A04 shadow
behavior is included.

## Acceptance

- Candidate supersession writes exactly one authoritative lineage row and no
legacy supersession rows; old fact status becomes `superseded`.
- Injected supersession failure rolls back new fact creation and candidate
commit, leaving the candidate approved and old fact active.
- Conflict resolution writes authoritative lineage, leaves the loser
`disputed`, preserves `fact.conflict_lost` and projector outbox rows, and writes
no legacy supersession rows.
- Temporal graph history returns the two expected edges from the authoritative
lineage projection.
