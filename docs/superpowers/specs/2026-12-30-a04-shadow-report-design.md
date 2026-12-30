# A04 Shadow Evaluation Report — Design

## Intent

Provide a reproducible, read-only report comparing `write.shadow_decision` events
with the first later manual review associated through the candidate's `source_id`.
The report measures telemetry agreement only; it never authorizes automatic fact
changes or enables A04.

## Approaches

1. **Standalone read-only CLI script (recommended).** Takes an explicit local DB
   path, opens SQLite with `mode=ro` and `query_only`, prints human or JSON output.
   Easy to test against synthetic DBs; no API surface or production coupling.
2. **Service-internal CLI.** Reuses runtime config, but makes it easier to point
   accidentally at a live DB and couples report execution to service environment.
3. **HTTP endpoint/dashboard.** Convenient for operators, but adds auth/API and
   UI scope before there is a dashboard requirement. Not chosen for PR-4.

## Scope and semantics

- Aggregate action counts for `ADD`, `UPDATE`, `DELETE`, `NOOP`.
- Match shadow event `source_id` to candidate facts and review actions. For each
  source, select the first later final action (`approve` or `reject`); skip
  earlier `needs_more_evidence` actions but count them separately. No later final
  action means unresolved. `needs_more_evidence` is excluded from accuracy.
- Timestamps are parsed as ISO-8601 and normalized to UTC; a review must be
  strictly later than its shadow event. Equal timestamps are not considered later.
- A source is expected to have one shadow event (enforced by `a04-shadow:<source_id>`
  idempotency). If duplicates exist, retain the earliest valid event for matching,
  report later duplicates as malformed, and exclude them from counts/accuracy.
- If a source has multiple candidate rows, the first eligible final review after
  the shadow timestamp across those candidates is used, ordered by normalized
  timestamp then `review_id` for deterministic ties.
- Unknown shadow actions, unknown review actions, invalid JSON or invalid
  timestamps are reported as malformed. Malformed shadow rows do not enter action
  counts or accuracy; any malformed row makes status `incomplete`.
- Agreement mapping: approve agrees with `ADD` or `UPDATE`; reject agrees with
  `DELETE` or `NOOP`. Report agreements, disagreements, denominator, and rate;
  rate is null when there are no comparable reviews.
- Empty dataset reports `no_data`; malformed or duplicate shadow records are
  listed and make report status `incomplete`, not silently dropped.
- Report only IDs, action labels, timestamps/counts and fixed reason metadata;
  do not emit candidate content, prompts, or fact text.
- No database writes, network calls, production lookup, A04 enablement, or M4
  changes. `automatic_authorization` is always false in output.

## Verification and rollback

Use temporary synthetic SQLite fixtures for empty, agreement, disagreement,
unresolved, `needs_more_evidence`, malformed event, missing DB, and read-only
non-mutation cases. Rollback is a code revert; the script has no persistent side
effects.
