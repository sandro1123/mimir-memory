"""H08 fault-injection set — organized by INVARIANTS.md INV-01..07 and §2.2."""
from __future__ import annotations

import ast
import json
import re
import sqlite3
from dataclasses import asdict
from pathlib import Path
from unittest import mock

import pytest

from mimir_v8.projector import ProjectorRunner
from mimir_v8.query import QueryKernel, QueryRequest
from mimir_v8.schema import CreateFact, TombstoneFact
from mimir_v8.store import CanonicalStore
from tests.h08_test_support import build_local_client


def _create_fact(store, content="存活目标", owner="mentor"):
    return store.create_fact(
        CreateFact(
            content=content, summary=content[:20], owner_principal=owner,
            domain="knowledge", fact_type="pattern", visibility="all",
            sensitivity="internal", egress_policy="local_only", human_status="confirmed",
        ),
        actor_principal=owner,
    )


# ── INV-01: ledger write failure must abort mutation ───────────────────

def test_inv01_ledger_failure_mid_tombstone_rolls_back_everything(tmp_path):
    """Inject failure right AFTER the event insert: transaction must roll back
    both the tombstone status flip and the partial ledger write."""
    store = CanonicalStore(tmp_path / "canonical.db")
    created = _create_fact(store)
    fact_id = created["fact_id"]

    original = store._insert_event
    calls = {"n": 0}

    def call_original_then_fail(self, *args, **kwargs):
        original(*args, **kwargs)
        calls["n"] += 1
        raise sqlite3.OperationalError("simulated disk I/O error after insert")

    with mock.patch.object(CanonicalStore, "_insert_event", call_original_then_fail):
        with pytest.raises(sqlite3.OperationalError):
            store.tombstone_fact(
                TombstoneFact(fact_id=fact_id, expected_version=1,
                              reason="inv01 fault test", idempotency_key="h08-inv01"),
                actor_principal="mentor",
            )
    assert calls["n"] == 1

    after = store.get_fact(fact_id)
    assert after["status"] != "tombstoned"
    assert after["current_version"] == 1
    with store.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM memory_events WHERE event_type='fact.tombstoned'"
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM tombstone_snapshots").fetchone()[0] == 0


# ── INV-02: partial lane failure must yield degraded, never fake found ──

class _FailingVector:
    def query(self, *args, **kwargs):
        raise RuntimeError("vector lane offline")


def test_inv02_vector_failure_returns_degraded_not_not_found(tmp_path):
    store = CanonicalStore(tmp_path / "canonical.db")
    kernel = QueryKernel(
        store, vector=_FailingVector(), fts=None, graph=None, embedder=lambda q: [0.0]
    )
    result = kernel.search(QueryRequest(
        text="完全不存在的词 xyzzy", principal_id="mentor", limit=5, use_anchor=False,
    ))
    assert result["recall_verdict"] == "degraded"


# ── Projector dead letter must make readiness fail (INVARIANTS §2.2) ───

class _BoomProjector:
    name = "fts"

    def apply(self, event, fact):
        raise RuntimeError("projector write lock timeout")


def test_inv03_outbox_dead_letter_exposes_not_ready_on_readiness_endpoint(tmp_path):
    store, client, tokens = build_local_client(tmp_path, {"mentor": "tok-mentor"})
    _create_fact(store, "触发 outbox 投影任务")
    runner = ProjectorRunner(store, _BoomProjector())
    with mock.patch("mimir_v8.projector.logger"):
        for _ in range(5):
            runner.run_once(limit=10)
    assert runner.status()["dead_letter"] >= 1

    resp = client.get("/v8/ready")
    assert resp.status_code == 503, resp.text
    body = resp.json()
    assert body.get("status") == "not_ready" or body.get("error") is not None


# ── INV-04: cross-principal read/write ACL ─────────────────────────────

def test_inv04_cross_principal_cannot_read_other_private_fact_via_query(tmp_path):
    store, client, tokens = build_local_client(
        tmp_path, {"mentor": "tok-mentor", "jarvis": "tok-jarvis"}
    )
    created = store.create_fact(
        CreateFact(
            content="mentor 的私有暗号 pineapple-42", summary="私有暗号",
            owner_principal="mentor", domain="personal", fact_type="user_pref",
            visibility="owner_only", sensitivity="internal",
        ),
        actor_principal="mentor",
    )
    # Positive control: owner CAN retrieve the fact, ruling out "search is just broken".
    owner_resp = client.post(
        "/v8/query",
        json={"text": "pineapple-42", "limit": 5, "depth": "deep"},
        headers={"Authorization": f"Bearer {tokens['mentor']}"},
    )
    assert owner_resp.status_code == 200
    assert created["fact_id"] in [row["fact_id"] for row in owner_resp.json()["results"]]

    resp = client.post(
        "/v8/query",
        json={"text": "pineapple-42", "limit": 5, "depth": "deep"},
        headers={"Authorization": f"Bearer {tokens['jarvis']}"},
    )
    assert resp.status_code == 200
    ids = [row["fact_id"] for row in resp.json()["results"]]
    assert created["fact_id"] not in ids


# ── INV-05: auto-ingest never writes canonical facts directly ──────────

def test_inv05_auto_ingestion_never_creates_canonical_facts_even_after_many_replays(tmp_path):
    store, client, tokens = build_local_client(tmp_path, {"mentor": "tok-mentor"})
    headers = {"Authorization": f"Bearer {tokens['mentor']}"}
    payload = {
        "connector_type": "external_agent",
        "connector_id": "session-end",
        "session_id": "inv05-auto",
        "owner_principal": "mentor",
        "memory_mode": "observe",
        "retention_class": "short",
        "messages": [{"role": "user", "content": "自动捕获绝不可直写 facts"}],
        "idempotency_key": "inv05-auto-key",
    }
    for _ in range(5):
        assert client.post("/v8/hooks/session-end", json=payload, headers=headers).status_code == 201
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM candidate_facts").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0


# ── INV-07: explicit memory_mode rejected on hook auto path ────────────

def test_inv07_session_hook_rejects_explicit_memory_mode(tmp_path):
    _store, client, tokens = build_local_client(tmp_path, {"mentor": "tok-mentor"})
    payload = {
        "connector_type": "external_agent",
        "connector_id": "session-end",
        "session_id": "inv07-explicit",
        "owner_principal": "mentor",
        "memory_mode": "explicit",
        "retention_class": "short",
        "messages": [{"role": "user", "content": "绕过 candidate 直写的尝试"}],
        "idempotency_key": "inv07-explicit-key",
    }
    resp = client.post(
        "/v8/hooks/session-end", json=payload,
        headers={"Authorization": f"Bearer {tokens['mentor']}"},
    )
    assert resp.status_code in (400, 422), resp.text


def test_inv06_cross_domain_supersession_fails_closed_without_partial_lineage(tmp_path):
    from mimir_v8.schema import ValidationError

    store = CanonicalStore(tmp_path / "canonical.db")
    a = _create_fact(store, "domain A fact", owner="mentor")
    with store.connect() as conn:
        other_domain = conn.execute(
            "SELECT domain FROM facts WHERE fact_id=?", (a["fact_id"],)
        ).fetchone()[0]
    assert other_domain == "knowledge"
    b = store.create_fact(
        CreateFact(
            content="domain B fact", summary="b", owner_principal="mentor",
            domain="system", fact_type="pattern",
        ),
        actor_principal="mentor",
    )["fact_id"]

    with pytest.raises(ValidationError):
        store.supersede_fact(
            b, older_fact_ids=[a["fact_id"]], relation="amend", actor_principal="mentor"
        )
    with store.connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM fact_supersessions").fetchone()[0]
    assert count == 0


def test_inv08_adapter_manifest_does_not_merge_undeclared_credential_fields():
    """INV-08: 合并写入仅限声明字段 — undeclared credential-like keys must not leak into AdapterSpec."""
    from mimir_v8.adapters.manifests import adapter_spec_from_manifest

    canary_values = ("synthetic-canary-key-9f8e", "synthetic-canary-token-7d6c")
    manifest = {
        "adapter_id": "contract-demo",
        "display_name": "Contract Demo",
        "description": "H08 INV-08 manifest contract fixture",
        "version": "1.0.0",
        "hooks": {"end": {"method": "POST", "path": "/v8/hooks/session-end"}},
        "capabilities": {"session_end": True},
        "idempotency": {"key_strategy": "session_end"},
        # Undeclared top-level keys injected by a hostile/misconfigured manifest:
        "api_key": canary_values[0],
        "token": canary_values[1],
    }
    spec = adapter_spec_from_manifest(manifest, origin="test")
    serialized = json.dumps(asdict(spec))
    for canary in canary_values:
        assert canary not in serialized


def test_h08_invariants_index_table_has_no_dead_references():
    """Every `tests/...py::test_name` listed in INVARIANTS.md §6 must exist."""
    root = Path(__file__).resolve().parents[1]
    doc = (root / "docs" / "INVARIANTS.md").read_text(encoding="utf-8")
    section = doc.split("## 6. H08 可执行测试索引", 1)[1]
    refs = re.findall(r"tests/[A-Za-z0-9_]+\.py(?:::test_[A-Za-z0-9_]+)?", section)
    assert len(refs) >= 10
    for ref in refs:
        path_str, _, func_name = ref.partition("::")
        target = root / path_str
        assert target.is_file(), f"missing file in INVARIANTS index: {ref}"
        if func_name:
            tree = ast.parse(target.read_text(encoding="utf-8"))
            names = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
            assert func_name in names, f"missing test in INVARIANTS index: {ref}"
