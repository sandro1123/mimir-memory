# B02 Duplicate Pre-screen — Offline Evaluation Design

## Intent

Evaluate whether a small deterministic pre-screen can identify obvious duplicate
and clearly unrelated explicit-memory candidates before any future LLM judgment,
without changing the candidate pipeline or approval behavior in this phase.

## Approach

Use an offline evaluation script over synthetic fixtures. Compare the existing
`check_duplicate()` result with a separate proposed rule pre-screen. The checker
requires a `CanonicalStore`, so each case may write only its seed fact into a new,
disposable temporary SQLite database; it must never discover or open an existing
store. Do not wire the proposed rules into `CandidateService`, `remember()`,
extraction, reflection, or the approval gate. Do not call an LLM or network service.

## Approaches

- Chosen: a fixed balanced corpus of 30 hand-labeled synthetic pairs; this keeps
  results reproducible and lets reviewers inspect label intent.
- Not chosen: random generation, which makes outcomes harder to audit, or an
  arbitrary external case file, which weakens the synthetic-only boundary.

## Scope

- Bundle 30 deterministic, manually labeled synthetic pairs (10 duplicate, 10
  distinct, 10 ambiguous), covering exact/near matches, similar non-duplicates,
  unrelated text, short text, punctuation/whitespace/case variants, multilingual
  text, and version/model/value changes.
- Measure proposed pre-screen decisions against labeled synthetic expectations
  and current `check_duplicate()` output.
- Report expected-label totals, false-positive / false-negative counts by case
  type, abstentions, decisive outcomes on ambiguous labels, conditional accuracy,
  coverage over the shared duplicate/distinct eligible set, elapsed time, and
  bounded work.
- Treat uncertain or malformed pre-screen cases as `abstain`. If the pre-screen
  itself fails, record `precheck_failed` and abstain; if only the baseline checker
  fails, record `checker_evaluation_failed` / `not_run` without changing the
  pre-screen result. The existing human-review candidate flow remains the only
  business outcome.
- Bundle a fixed synthetic corpus in code and emit the report only to stdout;
  do not accept arbitrary input or output paths. The callable evaluator also caps
  runs at 100 cases and each text field at 4,096 characters. This avoids accidental
  production reads, file overwrites, and unbounded local work.

## Non-goals / invariants

- No candidate write-path integration or change to `possible_duplicate` markers.
- No change to `MIMIR_DEDUP_GATE`, approval decisions, or review status.
- No LLM request, external API, schema change, production data, or M4 change.
- Rule failure or uncertainty cannot auto-approve, reject, merge, or delete facts.

## Initial results (2026-12-31)

The 30-case corpus produced zero errors. The pre-screen made 5 decisive calls
across the 20 duplicate/distinct cases: all 5 were correct (0 false positives,
0 false negatives), for 25% coverage and 25 abstentions overall. It abstained on
all 10 ambiguous cases. The existing checker agreed with only 10 of the 20
synthetic binary labels (4 false positives, 6 false negatives); these labels are
illustrative fixtures, not a calibrated truth set. The corpus is too small and
synthetic to support a real-traffic cost-savings claim. Keep B02 offline; do not
integrate the pre-screen into candidate or approval paths on this evidence.

## Rollback

The evaluation tool and fixtures are disposable code-only artifacts. Reverting the
PR removes them; there is no database or runtime configuration change.

## Acceptance

- The fixed corpus contains 30 labeled cases with exactly 10 duplicate, 10
  distinct, and 10 ambiguous expectations across the documented edge categories;
  programmatic evaluation bounds are tested.
- Results are deterministic and reproducible; empty case collections are explicit.
- Report exposes false positives, false negatives, abstentions, ambiguous-label
  violations, conditional accuracy, shared-set coverage, runtime, and work bounds
  without printing case text or production data.
- Tests assert that checker databases are created only under disposable temporary
  directories; the full suite is run with network access disabled. No candidate or
  review pipeline integration is introduced.
