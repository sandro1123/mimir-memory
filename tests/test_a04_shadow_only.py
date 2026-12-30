from __future__ import annotations

import contextlib
import json

from mimir_v8.learning import LearningService
from mimir_v8.schema import CreateFact
from mimir_v8.store import CanonicalStore
from mimir_v8 import shadow_decision


def _store(tmp_path, name):
    store = CanonicalStore(tmp_path / f"{name}.db")
    return store


def _fact(store, content, *, owner="mentor", domain="knowledge"):
    return store.create_fact(
        CreateFact(
            content=content,
            summary=content[:80],
            owner_principal=owner,
            domain=domain,
            fact_type="reference",
            visibility="owner_only",
            sensitivity="internal",
            egress_policy="local_only",
            human_status="confirmed",
        ), actor_principal=owner,
    )["fact_id"]


def _business_snapshot(store):
    with contextlib.closing(store.connect()) as connection:
        return {
            "candidates": [tuple(row) for row in connection.execute(
                "SELECT content, summary, proposed_owner_principal, proposed_domain, "
                "proposed_fact_type, proposed_visibility, proposed_sensitivity, "
                "proposed_egress_policy, status FROM candidate_facts ORDER BY content"
            )],
            "facts": [tuple(row) for row in connection.execute(
                "SELECT content, status FROM facts ORDER BY content"
            )],
            "review_actions": [tuple(row) for row in connection.execute(
                "SELECT action, reason FROM review_actions ORDER BY action"
            )],
        }


def test_shadow_flag_defaults_off_and_remember_has_no_shadow_event(tmp_path, monkeypatch):
    monkeypatch.delenv("MIMIR_A04_SHADOW", raising=False)
    store = _store(tmp_path, "off")
    service = LearningService(store)

    result = service.remember(
        "Use a safe migration and backup first", "mentor", "knowledge",
        "learning", "mentor", "a04-off",
    )

    with contextlib.closing(store.connect()) as connection:
        events = connection.execute(
            "SELECT COUNT(*) FROM memory_events WHERE event_type='write.shadow_decision'"
        ).fetchone()[0]
    assert result["status"] == "review_required"
    assert events == 0


def test_shadow_actions_are_local_bounded_and_content_free(tmp_path):
    store = _store(tmp_path, "actions")
    target = _fact(store, "use a backup before migration")

    assert shadow_decision.evaluate(store, "mentor", "knowledge", "new distinct note")["action"] == "ADD"
    assert shadow_decision.evaluate(store, "mentor", "knowledge", "use a backup before migration")["action"] == "NOOP"
    update = shadow_decision.evaluate(
        store, "mentor", "knowledge", "correct: use a backup before migration"
    )
    assert update["action"] == "UPDATE" and update["target_fact_id"] == target
    delete = shadow_decision.evaluate(
        store, "mentor", "knowledge", "withdraw: use a backup before migration"
    )
    assert delete["action"] == "DELETE" and delete["target_fact_id"] == target

    _fact(store, "same text for other owner", owner="jarvis")
    _fact(store, "same text in another domain", domain="system")
    private = shadow_decision.evaluate(
        store, "mentor", "knowledge", "correct: same text for other owner"
    )
    assert private["action"] == "ADD"
    other_domain = shadow_decision.evaluate(
        store, "mentor", "knowledge", "correct: same text in another domain"
    )
    assert other_domain["action"] == "ADD"
    assert "content" not in update and "prompt" not in update


def test_prefixed_update_and_delete_rank_targets_using_only_proposed_text(tmp_path):
    store = _store(tmp_path, "prefix-ranking")
    intended = _fact(store, "red apple")
    distractor = _fact(store, "red apple correct")

    update = shadow_decision.evaluate(store, "mentor", "knowledge", "correct: red apple")
    delete = shadow_decision.evaluate(store, "mentor", "knowledge", "withdraw: red apple")

    assert update["target_fact_id"] == intended
    assert delete["target_fact_id"] == intended
    assert update["target_fact_id"] != distractor


def test_shadow_on_does_not_change_candidate_or_fact_state(tmp_path, monkeypatch):
    content = "Use a safe migration and backup first"
    off_store = _store(tmp_path, "business-off")
    on_store = _store(tmp_path, "business-on")
    monkeypatch.setenv("MIMIR_A04_SHADOW", "off")
    off_result = LearningService(off_store).remember(
        content, "mentor", "knowledge", "learning", "mentor", "same-key"
    )
    off_snapshot = _business_snapshot(off_store)

    monkeypatch.setenv("MIMIR_A04_SHADOW", "on")
    on_result = LearningService(on_store).remember(
        content, "mentor", "knowledge", "learning", "mentor", "same-key"
    )
    on_snapshot = _business_snapshot(on_store)

    assert off_result["status"] == on_result["status"] == "review_required"
    assert off_snapshot == on_snapshot
    with contextlib.closing(on_store.connect()) as connection:
        event = connection.execute(
            "SELECT payload_json FROM memory_events WHERE event_type='write.shadow_decision'"
        ).fetchone()
    payload = json.loads(event["payload_json"])
    assert payload["action"] == "ADD"
    assert "content_hash" not in payload
    assert content not in event["payload_json"]


def test_shadow_event_failure_does_not_block_remember(tmp_path, monkeypatch):
    store = _store(tmp_path, "failure")
    service = LearningService(store)
    monkeypatch.setenv("MIMIR_A04_SHADOW", "on")
    monkeypatch.setattr(
        shadow_decision, "record", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full"))
    )

    result = service.remember(
        "Use a safe migration and backup first", "mentor", "knowledge",
        "learning", "mentor", "a04-event-failure",
    )

    assert result["status"] == "review_required"
    with contextlib.closing(store.connect()) as connection:
        count = connection.execute("SELECT COUNT(*) FROM candidate_facts").fetchone()[0]
    assert count == 1


def test_shadow_flag_is_explicit_boolean_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("MIMIR_A04_SHADOW", "true")
    store = _store(tmp_path, "explicit-value")
    LearningService(store).remember(
        "Use a safe migration and backup first", "mentor", "knowledge",
        "learning", "mentor", "a04-true-not-enabled",
    )
    with contextlib.closing(store.connect()) as connection:
        events = connection.execute(
            "SELECT COUNT(*) FROM memory_events WHERE event_type='write.shadow_decision'"
        ).fetchone()[0]
    assert events == 0
