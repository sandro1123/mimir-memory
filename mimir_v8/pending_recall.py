"""1.10 B: recall of not-yet-committed memory for /v8/query?include_pending.

Two sources the fact index never sees:
- candidate_facts still waiting for review (human_review and friends)
- conversation messages from the last PENDING_WINDOW_HOURS

Both are filtered with the same default read rules as facts (owner and
aliases, TEAM_READ_SHARE, the technical-domain share, the isolated-tenant
wall). Neither table has resource grants, so only the defaults apply;
default_read_allowed() mirrors CanonicalStore.can_access for a fact without
grants, and tests/test_205 pins the two together.
"""

from __future__ import annotations

import contextlib
import re
from datetime import datetime, timedelta, timezone

from .auth import ISOLATED_PRINCIPALS, PRINCIPAL_ALIASES, TEAM_READ_SHARE
from .egress_guard import is_fact_allowed_for_egress

#: "当天对话" is a rolling window, not a calendar day, so a 00:30 query
#: still sees what was said at 23:50.
PENDING_WINDOW_HOURS = 24
PENDING_STATUSES = ("review_required", "human_review", "needs_more_evidence")
#: Same sets as the 1.5.0 share in CanonicalStore.can_access.
SHARED_DOMAINS = frozenset({"infrastructure", "knowledge", "tech_support"})
SHARED_TYPES = frozenset({"reference", "learning"})
#: A row matches when at least this share of the query terms occur in it.
MIN_TERM_SHARE = 1 / 3
CONTENT_CHARS = 500
#: Work bounds. The API caps how many items come back, not how much is read:
#: a long CJK query expands to one trigram per character, and a bulk import
#: can put ~90k messages in one day. Only the newest rows of each source are
#: scanned, and the query is cut to MAX_TERMS terms after expansion.
MAX_TERMS = 64
PENDING_SCAN_LIMIT = 2000

_TOKEN = re.compile(r"[\w㐀-鿿]+", re.UNICODE)
_CJK = re.compile(r"[㐀-鿿]")


def default_read_allowed(principal_id: str, owner: str, *, sensitivity: str | None,
                         domain: str | None = None, fact_type: str | None = None,
                         is_admin: bool = False) -> bool:
    """Read decision for a record owned by `owner` that has no grants."""
    if is_admin:
        return True
    aliases = PRINCIPAL_ALIASES.get(principal_id, frozenset({principal_id}))
    if owner == principal_id or owner in aliases:
        return True
    if principal_id in ISOLATED_PRINCIPALS or owner in ISOLATED_PRINCIPALS:
        return False
    if sensitivity == "restricted":
        return False
    if owner in TEAM_READ_SHARE.get(principal_id, frozenset()):
        return True
    return domain in SHARED_DOMAINS and fact_type in SHARED_TYPES


def _terms(text: str) -> list[str]:
    """Query terms: words of 2+ chars; CJK runs of 3+ become overlapping
    trigrams, the same expansion the FTS path uses for Chinese."""
    terms: list[str] = []
    for token in _TOKEN.findall(text.lower())[:64]:
        if len(token) < 2:
            continue
        if len(token) >= 3 and _CJK.search(token):
            terms.extend(token[i:i + 3] for i in range(len(token) - 2))
        else:
            terms.append(token)
    return list(dict.fromkeys(terms))[:MAX_TERMS]


def _score(terms: list[str], text: str) -> float:
    if not terms:
        return 0.0
    haystack = text.lower()
    return sum(term in haystack for term in terms) / len(terms)


def search_pending(store, text: str, *, principal_id: str, is_admin: bool = False,
                   limit: int = 10, owner_principal: str | None = None,
                   domain: str | None = None, fact_type: str | None = None,
                   channel: str | None = None) -> dict:
    terms = _terms(text)
    since = (datetime.now(timezone.utc) - timedelta(hours=PENDING_WINDOW_HOURS)).isoformat()
    items: list[dict] = []
    with contextlib.closing(store.connect()) as connection:
        for row in connection.execute(
            f"""SELECT candidate_id, status, summary, content, proposed_owner_principal,
            proposed_domain, proposed_fact_type, proposed_sensitivity,
            proposed_egress_policy, created_at
            FROM candidate_facts WHERE status IN ({",".join("?" * len(PENDING_STATUSES))})
            ORDER BY created_at DESC LIMIT ?""",
            (*PENDING_STATUSES, PENDING_SCAN_LIMIT),
        ):
            owner = row["proposed_owner_principal"]
            if owner_principal and owner != owner_principal:
                continue
            if (domain and row["proposed_domain"] != domain) or (
                    fact_type and row["proposed_fact_type"] != fact_type):
                continue
            if not default_read_allowed(principal_id, owner,
                                        sensitivity=row["proposed_sensitivity"],
                                        domain=row["proposed_domain"],
                                        fact_type=row["proposed_fact_type"],
                                        is_admin=is_admin):
                continue
            if channel is not None and not is_fact_allowed_for_egress(
                {"egress_policy": row["proposed_egress_policy"],
                 "sensitivity": row["proposed_sensitivity"]},
                channel=channel,
                principal=principal_id,
            ):
                continue
            score = _score(terms, f"{row['summary']}\n{row['content']}")
            if score < MIN_TERM_SHARE:
                continue
            items.append({
                "kind": "candidate", "status": "pending", "review_status": row["status"],
                "candidate_id": row["candidate_id"], "owner_principal": owner,
                "domain": row["proposed_domain"], "fact_type": row["proposed_fact_type"],
                "summary": row["summary"], "content": row["content"][:CONTENT_CHARS],
                "created_at": row["created_at"], "match_score": round(score, 4),
            })
        # Conversations carry no domain or fact type, so a domain/type
        # filter excludes them rather than guessing.
        # Conversation messages have no egress metadata. Any non-local
        # channel must fail closed rather than infer trust from the owner.
        if channel in (None, "local_offline") and not (domain or fact_type):
            for row in connection.execute(
                """SELECT m.message_id, m.source_id, m.role, m.content_redacted, m.created_at,
                s.owner_principal FROM conversation_messages m
                JOIN conversation_sources s ON s.source_id = m.source_id
                WHERE s.source_category = 'conversation' AND m.created_at >= ?
                ORDER BY m.created_at DESC LIMIT ?""",
                (since, PENDING_SCAN_LIMIT),
            ):
                owner = row["owner_principal"]
                if owner_principal and owner != owner_principal:
                    continue
                if not default_read_allowed(principal_id, owner, sensitivity=None,
                                            is_admin=is_admin):
                    continue
                score = _score(terms, row["content_redacted"])
                if score < MIN_TERM_SHARE:
                    continue
                items.append({
                    "kind": "conversation", "source": "conversation",
                    "message_id": row["message_id"], "source_id": row["source_id"],
                    "role": row["role"], "owner_principal": owner,
                    "content": row["content_redacted"][:CONTENT_CHARS],
                    "created_at": row["created_at"], "match_score": round(score, 4),
                })
    items.sort(key=lambda item: (item["match_score"], item["created_at"] or ""), reverse=True)
    items = items[:limit]
    return {"window_hours": PENDING_WINDOW_HOURS, "count": len(items), "items": items}
