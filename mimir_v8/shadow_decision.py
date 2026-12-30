"""Content-minimal, local-only A04 shadow decisions.

This module never calls an LLM or network service and never mutates facts,
candidates, reviews, or lineage. Its output is advisory telemetry only.
"""
from __future__ import annotations

import contextlib
import logging
import os
import re

from .store import insert_event, utc_now

LOGGER = logging.getLogger(__name__)
SCAN_LIMIT = 200
_TOKEN = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]", re.IGNORECASE)


def enabled() -> bool:
    """A04 shadow is deliberately opt-in; only the exact value 'on' enables it."""
    return os.environ.get("MIMIR_A04_SHADOW", "off").strip().lower() == "on"


def _tokens(text: str) -> set[str]:
    return {token.casefold() for token in _TOKEN.findall(text) if token.strip()}


def _similarity(left: set[str], right: set[str]) -> float:
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def evaluate(store, owner_principal: str, domain: str, content: str) -> dict:
    """Choose a deterministic advisory action from bounded same-owner/domain facts."""
    normalized = " ".join(content.casefold().split())
    action = "ADD"
    reason = "no_similar_active_fact"
    target_id = None

    with contextlib.closing(store.connect()) as connection:
        rows = connection.execute(
            """SELECT fact_id, content FROM facts
            WHERE status='active' AND owner_principal=? AND domain=?
            ORDER BY updated_at DESC, fact_id LIMIT ?""",
            (owner_principal, domain, SCAN_LIMIT),
        ).fetchall()

    scored = []
    input_tokens = _tokens(content)
    for row in rows:
        existing_normalized = " ".join(row["content"].casefold().split())
        score = _similarity(input_tokens, _tokens(row["content"]))
        scored.append((score, row["fact_id"], existing_normalized))

    exact = next((item for item in scored if item[2] == normalized), None)
    if exact:
        action, reason, target_id = "NOOP", "exact_active_fact", exact[1]
    elif content.casefold().startswith("withdraw:"):
        proposed = content.split(":", 1)[1].strip()
        proposed_tokens = _tokens(proposed)
        matches = [(_similarity(proposed_tokens, _tokens(item[2])), item[1])
                   for item in scored]
        matches = [item for item in matches if item[0] >= 0.6]
        if matches:
            target_id = max(matches, key=lambda item: item[0])[1]
            action, reason = "DELETE", "explicit_withdrawal_match"
        else:
            reason = "withdrawal_target_not_found"
    elif content.casefold().startswith("correct:"):
        proposed = content.split(":", 1)[1].strip()
        proposed_tokens = _tokens(proposed)
        matches = [(_similarity(proposed_tokens, _tokens(item[2])), item[1])
                   for item in scored]
        matches = [item for item in matches if item[0] >= 0.35]
        if matches:
            target_id = max(matches, key=lambda item: item[0])[1]
            action, reason = "UPDATE", "correction_similar_fact"
        else:
            reason = "correction_target_not_found"

    return {
        "action": action,
        "target_fact_id": target_id,
        "reason_code": reason,
        "evaluator_version": "a04-local-heuristic-v1",
    }


def record(store, *, source_id: str, actor_principal: str, decision: dict) -> None:
    """Append a content-free, idempotent shadow event in its own transaction."""
    key = f"a04-shadow:{source_id}"
    with store.transaction() as connection:
        existing = connection.execute(
            "SELECT 1 FROM memory_events WHERE idempotency_key=?", (key,)
        ).fetchone()
        if existing:
            return
        insert_event(
            connection,
            aggregate_type="shadow_decision",
            aggregate_id=source_id,
            aggregate_version=1,
            event_type="write.shadow_decision",
            actor=actor_principal,
            payload={
                "source_id": source_id,
                "action": decision["action"],
                "target_fact_id": decision["target_fact_id"],
                "reason_code": decision["reason_code"],
                "evaluator_version": decision["evaluator_version"],
            },
            occurred_at=utc_now(),
            idempotency_key=key,
        )


def record_best_effort(store, *, source_id: str, actor_principal: str,
                       owner_principal: str, domain: str, content: str) -> None:
    """Run optional local assessment and record failures without blocking remember."""
    if not enabled():
        return
    try:
        decision = evaluate(store, owner_principal, domain, content)
        record(store, source_id=source_id, actor_principal=actor_principal,
               decision=decision)
    except Exception as exc:  # noqa: BLE001 - shadow telemetry never blocks writes
        LOGGER.warning(
            "A04 shadow decision failed source_id=%s error_type=%s",
            source_id, type(exc).__name__,
        )
