# A04 Shadow-only Write Decision — Design

## Intent

Collect advisory ADD / UPDATE / DELETE / NOOP suggestions for explicit
`LearningService.remember()` writes without changing candidate creation, review,
canonical facts, or any production write decision.

## Scope

- Initial hook applies only to explicit `remember()` after the existing DLP
  redaction and normal candidate operation. It does not run for SessionEnd,
  automatic extraction, reflection, or direct fact writes.
- `MIMIR_A04_SHADOW` is opt-in and defaults to `off`. Off means no evaluator call,
  no shadow event, and no behavior change.
- When enabled, v1 uses a bounded deterministic local heuristic over active
  facts owned by the same principal and in the same domain. It makes no LLM or
  network call and does not broaden ACL reads.
- The evaluator emits one action (`ADD`, `UPDATE`, `DELETE`, `NOOP`), optional
  target fact ID, a fixed reason code, and evaluator version. It never persists
  proposed content, raw prompt, or a content fingerprint in the shadow event.
- `correct:` and `withdraw:` suggestions rank candidate targets using only the
  text after the prefix, never the full command string.
- A `write.shadow_decision` record is appended to `memory_events` in a separate
  best-effort transaction after the normal candidate operation. Failure is
  logged/observable and must not change the normal result.

## Non-goals and invariants

- No automatic UPDATE, DELETE, supersession, candidate rejection, approval, or
  status change. A suggestion is telemetry only.
- No new table or schema migration; `SCHEMA_VERSION` stays 21.
- No external LLM request in this first shadow-only increment. This avoids
  sending `local_only` remembered content outside Mímir even when enabled.
- No M4 hook/settings/pause change and no production configuration change.
- The candidate request fingerprint, candidate body, review actions, and normal
  response remain byte-for-byte behaviorally equivalent with the flag on/off.

## Rollback

Default/off is the safe state. If enabled behavior is undesirable, set
`MIMIR_A04_SHADOW=off`; reverting the code removes the optional event writer.
No fact or candidate data migration is needed. Existing shadow events remain
append-only audit history.

## Acceptance tests

- Default/off performs no shadow decision and leaves normal writes unchanged.
- Enabled mode emits each action/reason deterministically for synthetic cases,
  using same-owner, same-domain active facts only and bounded work.
- Enabled and disabled runs produce identical candidate/fact/review state and
  response fields.
- Inject evaluator/event-write failures: normal remember succeeds, failure is
  observable, and no partial business mutation is introduced.
- Assert the event contains no remembered content, prompt, or content
  fingerprint; schema remains 21 and no network/LLM call is made.
