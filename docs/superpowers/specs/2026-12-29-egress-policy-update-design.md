# Egress Policy Update Design

## Intent

Make the existing `PATCH /v8/facts/{fact_id}` path able to change only a fact's
`egress_policy`, so an administrator can tighten or expand the allowlist without
creating a duplicate fact through supersession.

## Scope

- Add optional `egress_policy` to `UpdateFactBody` and `UpdateFact`.
- Permit this field only for an admin principal; non-admin requests return 403.
- Reuse the existing `local_only`, `redacted_external`, and `external_allowed`
  enum and the existing restricted-sensitivity invariant.
- Persist the policy in the normal versioned fact update transaction.
- Include `old_egress_policy` and `new_egress_policy` in the `fact.updated`
  event payload.
- Existing update fields and supersession behavior remain unchanged.

## Non-goals and guardrails

- This does not add owner, ACL, content, or schema-migration capabilities.
- `UpdateFactBody` remains `extra="forbid"`; owner and ACL fields cannot be
  smuggled into the request.
- A restricted fact cannot be changed to an external policy.
- The existing egress filter is the read-time enforcement point, so changing a
  policy to `local_only` must affect the next query and bootstrap response.

## Verification

- Non-admin egress update is rejected with 403 and leaves the fact unchanged.
- Invalid policy is rejected with 422.
- Admin can update the policy and the event contains old/new values.
- After changing `external_allowed` to `local_only`, a third-party query and
  `/v8/hooks/session-start` return no copy of that fact.
- Existing content update and supersession tests remain green.
