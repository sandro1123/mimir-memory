from __future__ import annotations

import json
from pathlib import Path

from scripts.shadow_decision_report import build_report, main
from mimir_v8.store import CanonicalStore


def _db(path: Path) -> CanonicalStore:
    store = CanonicalStore(path)
    return store


def _shadow(store, source_id, action, target=None, *, event_id=None, idempotency_key=None,
            occurred_at="2026-12-01T00:00:00+00:00"):
    with store.transaction() as connection:
        connection.execute(
            """INSERT INTO memory_events(
                event_id, aggregate_type, aggregate_id, aggregate_version,
                event_type, actor_principal, request_id, correlation_id,
                occurred_at, payload_json, payload_hash, idempotency_key
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (event_id or f"event-{source_id}", "shadow_decision", source_id, 1,
             "write.shadow_decision", "mentor", "r1", "c1",
             occurred_at,
             json.dumps({"source_id": source_id, "action": action,
                         "target_fact_id": target, "reason_code": "test",
                         "evaluator_version": "a04-local-heuristic-v1"}),
             "hash", idempotency_key or f"a04-shadow:{source_id}"),
        )


def _candidate_review(store, source_id, action, created_at="2026-12-02T00:00:00+00:00"):
    candidate_id = f"candidate-{source_id}"
    with store.transaction() as connection:
        connection.execute(
            """INSERT INTO sources(
                source_id,source_kind,source_uri,content_hash,retrieved_at,license,trust_tier
            ) VALUES(?,?,?,?,?,?,?)""",
            (source_id, "explicit_memory", f"synthetic://{source_id}", "synthetic-hash",
             created_at, "test", "explicit"),
        )
        connection.execute(
            """INSERT INTO candidate_facts(
                candidate_id,status,content,summary,proposed_owner_principal,
                proposed_domain,proposed_fact_type,proposed_visibility,
                proposed_sensitivity,proposed_egress_policy,source_id,uncertainty_json,
                proposed_by,created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (candidate_id, {
                "approve": "approved",
                "reject": "rejected",
                "needs_more_evidence": "needs_more_evidence",
            }[action],
             "synthetic body", "synthetic summary", "mentor", "knowledge",
             "learning", "owner_only", "internal", "local_only", source_id, "[]",
             "mentor", created_at, created_at),
        )
        connection.execute(
            """INSERT INTO review_actions(
                review_id,candidate_id,action,reason,reviewer_principal,event_seq,created_at
            ) VALUES(?,?,?,?,?,?,?)""",
            (f"review-{source_id}", candidate_id, action, "synthetic", "mentor", 1, created_at),
        )
    return candidate_id


def test_empty_database_report_is_explicit_and_has_no_accuracy_claim(tmp_path):
    store = _db(tmp_path / "empty.db")

    report = build_report(store.path)

    assert report["shadow_events"] == 0
    assert report["matched_reviews"] == 0
    assert report["accuracy"] is None
    assert report["status"] == "no_data"
    assert report["automatic_authorization"] is False


def test_report_maps_approved_rejected_and_needs_more_evidence_separately(tmp_path):
    store = _db(tmp_path / "events.db")
    _shadow(store, "src-add", "ADD")
    _candidate_review(store, "src-add", "approve")
    _shadow(store, "src-delete", "DELETE", "old-fact")
    _candidate_review(store, "src-delete", "reject")
    _shadow(store, "src-update", "UPDATE", "old-fact")
    _candidate_review(store, "src-update", "approve")
    _shadow(store, "src-noop", "NOOP")
    _candidate_review(store, "src-noop", "approve")
    _shadow(store, "src-pending", "ADD")
    pending_candidate = _candidate_review(store, "src-pending", "needs_more_evidence")
    with store.transaction() as connection:
        connection.execute(
            """INSERT INTO review_actions(
                review_id,candidate_id,action,reason,reviewer_principal,event_seq,created_at
            ) VALUES(?,?,?,?,?,?,?)""",
            ("review-src-pending-final", pending_candidate, "approve", "final", "mentor",
             2, "2026-12-03T00:00:00+00:00"),
        )
    _shadow(store, "src-open", "ADD")

    report = build_report(store.path)

    assert report["shadow_events"] == 6
    assert report["matched_reviews"] == 5
    assert report["unresolved"] == 1
    assert report["needs_more_evidence"] == 1
    assert report["agreements"] == 4
    assert report["disagreements"] == 1
    assert report["accuracy"] == 0.8
    assert report["status"] == "ok"
    assert report["automatic_authorization"] is False
    by_source = {item["source_id"]: item for item in report["comparisons"]}
    assert by_source["src-add"]["mapped_outcome"] == "ADD"
    assert by_source["src-delete"]["mapped_outcome"] == "DELETE"
    assert by_source["src-noop"]["mapped_outcome"] == "NOOP"


def test_cli_writes_json_stdout_and_never_mutates_database(tmp_path, capsys):
    store = _db(tmp_path / "readonly.db")
    _shadow(store, "src-one", "ADD")
    before = store.counts()

    exit_code = main([str(store.path), "--json"])

    out = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert out["shadow_events"] == 1
    assert out["unresolved"] == 1
    assert store.counts() == before


def test_duplicate_source_shadow_is_reported_and_excluded_from_counts(tmp_path):
    store = _db(tmp_path / "duplicate.db")
    _shadow(store, "src-dupe", "ADD")
    _shadow(store, "src-dupe", "DELETE", event_id="event-src-dupe-2",
            idempotency_key="a04-shadow:src-dupe:duplicate")

    report = build_report(store.path)

    assert report["shadow_events"] == 2
    assert report["action_counts"] == {"ADD": 1}
    assert report["malformed_events"] == 1
    assert report["status"] == "incomplete"


def test_malformed_timestamp_is_reported_incomplete(tmp_path):
    store = _db(tmp_path / "bad-time.db")
    _shadow(store, "src-bad-time", "ADD", occurred_at="not-a-timestamp")

    report = build_report(store.path)

    assert report["malformed_events"] == 1
    assert report["action_counts"] == {}
    assert report["status"] == "incomplete"


def test_missing_database_fails_without_creating_it(tmp_path, capsys):
    missing = tmp_path / "does-not-exist.db"

    exit_code = main([str(missing), "--json"])

    assert exit_code != 0
    assert not missing.exists()
    stderr = capsys.readouterr().err
    assert "database_unavailable_or_invalid" in stderr
    assert str(missing) not in stderr


def test_invalid_review_timestamp_is_not_echoed_and_makes_empty_report_incomplete(tmp_path):
    store = _db(tmp_path / "review-bad-time.db")
    with store.transaction() as connection:
        connection.execute(
            """INSERT INTO memory_events(
                event_id, aggregate_type, aggregate_id, aggregate_version,
                event_type, actor_principal, request_id, correlation_id,
                occurred_at, payload_json, payload_hash
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            ("non-shadow-event", "test", "fixture", 1, "test.fixture", "mentor",
             "r0", "c0", "2026-12-01T00:00:00+00:00", "{}", "hash"),
        )
    _candidate_review(store, "src-no-shadow", "approve", created_at="private raw value")

    report = build_report(store.path)

    assert report["shadow_events"] == 0
    assert report["status"] == "incomplete"
    assert report["errors"][0]["reason"] == "invalid_review_timestamp"
    assert "private raw value" not in json.dumps(report)


def test_malformed_shadow_event_is_reported_as_error_row(tmp_path):
    store = _db(tmp_path / "malformed.db")
    with store.transaction() as connection:
        connection.execute(
            """INSERT INTO memory_events(
                event_id, aggregate_type, aggregate_id, aggregate_version,
                event_type, actor_principal, request_id, correlation_id,
                occurred_at, payload_json, payload_hash, idempotency_key
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("bad-event", "shadow_decision", "src-bad", 1,
             "write.shadow_decision", "mentor", "r1", "c1",
             "2026-12-01T00:00:00+00:00", "{bad", "hash", "a04-shadow:src-bad"),
        )

    report = build_report(store.path)

    assert report["shadow_events"] == 1
    assert report["malformed_events"] == 1
    assert report["status"] == "incomplete"
    assert report["accuracy"] is None
