"""M2: synthetic SQLite, generated credentials and in-process ASGI only."""
import hashlib
import json
from contextlib import closing
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from mimir_v8 import governance, schema
from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import TokenStore
from mimir_v8.candidates import CandidateService
from mimir_v8.egress_guard import EgressPolicy
from mimir_v8.learning import LearningService
from mimir_v8.query import QueryKernel, QueryRequest
from mimir_v8.reflect import ReflectionService
from mimir_v8.schema import CreateFact, GrantFactAccess
from mimir_v8.store import CanonicalStore


THIRD = "external_thirdparty"
LOCAL = "local_offline"
OFFICIAL = "trusted_official"
START = "/v8/hooks/session-start"
QUERY = {"text": "synthetic egress check", "use_anchor": False, "depth": "deep"}


def token(name):
    return f"synthetic-m2-{name}"


def headers(name):
    return {"Authorization": f"Bearer {token(name)}"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "_DYNAMIC_AGENTS", schema._DYNAMIC_AGENTS | {"thor"})
    return CanonicalStore(tmp_path / "synthetic.db")


def seed(store, content, **kwargs):
    fact_id = store.create_fact(CreateFact(
        owner_principal="thor", domain="knowledge", fact_type="iron_rule",
        content=content, summary=content, visibility="all", human_status="confirmed", **kwargs,
    ), actor_principal="thor")["fact_id"]
    for principal in ("mentor", "jarvis", "unmapped"):
        store.grant_fact_access(
            GrantFactAccess(fact_id=fact_id, subject_type="principal",
                            subject_id=principal, permission="read", effect="allow"),
            actor_principal="thor",
        )
    return fact_id


@pytest.fixture
def rows(store):
    return [seed(store, "hidden-default"),
            seed(store, "hidden-restricted", sensitivity="restricted"),
            seed(store, "official-row", egress_policy="redacted_external"),
            seed(store, "public-row", egress_policy="external_allowed")]


def all_ids(store):
    with closing(store.connect()) as db:
        return [r[0] for r in db.execute("SELECT fact_id FROM facts")]


@pytest.fixture
def kernel(store):
    fts = Mock()
    fts.search_ids.side_effect = lambda *a, **kw: all_ids(store)
    return QueryKernel(
        store, fts=fts,
        egress_policy=EgressPolicy(channels={"thor": THIRD}),
    )


@pytest.fixture
def client(tmp_path, store, kernel):
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps({"principals": [
        {"id": name, "token_sha256": hashlib.sha256(token(name).encode()).hexdigest(),
         "scopes": ["read", "ingest", "write"]}
        for name in ("thor", "mentor", "jarvis", "unmapped")
    ]}))
    ctx = ServiceContext(store=store, token_store=TokenStore(path), query=kernel,
                         learning=LearningService(store))
    with TestClient(create_app(ctx)) as http:
        yield http


def query(client, name="thor", **kwargs):
    response = client.post("/v8/query", headers=headers(name), json={**QUERY, **kwargs})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("options", [
    {}, {"use_egress_guard": False}, {"use_egress_guard": True}, {"channel": LOCAL},
    {"use_egress_guard": True, "egress_channel": OFFICIAL},
    {"channel": LOCAL, "egress_channel": OFFICIAL, "owner_principal": "thor"},
])
def test_thor_cannot_upgrade_or_disable(client, rows, options):
    assert [r["fact_id"] for r in query(client, **options)["results"]] == rows[-1:]


def test_direct_kernel_cannot_upgrade_thor(kernel, rows):
    request = QueryRequest(principal_id="thor", egress_channel=LOCAL, **QUERY)
    assert [r["fact_id"] for r in kernel.search(request)["results"]] == rows[-1:]


@pytest.mark.parametrize("path", [START, "/bootstrap", "/v15/bootstrap"])
def test_filtered_before_bootstrap_counts_and_rendering(client, rows, path):
    response = client.get(path, headers=headers("thor"), params={"channel": LOCAL})
    assert response.status_code == 200
    data = response.json()
    assert [r["fact_id"] for r in data["iron_rules"]] == rows[-1:]
    assert data["domain_counts"] == {"knowledge": 1}
    assert "hidden-" not in response.text and "official-row" not in response.text


def test_mapped_and_unmapped_principals(client, rows, kernel, monkeypatch):
    from mimir_v8.egress_guard import EgressPolicy
    policy = EgressPolicy(enforce_unknown=True, channels={"mentor": LOCAL, "jarvis": OFFICIAL,
                                                          "thor": LOCAL})
    monkeypatch.setattr(kernel, "egress_policy", policy)
    for name, count in (("thor", 4), ("unmapped", 1), ("jarvis", 2), ("mentor", 4)):
        assert len(query(client, name, channel=LOCAL)["results"]) == count
        start = client.get(START, headers=headers(name)).json()
        assert len(start["iron_rules"]) == count
        assert len(query(client, name, channel=THIRD, egress_channel=LOCAL)["results"]) == 1
        assert len(client.get(START, headers=headers(name), params={"channel": THIRD}).json()["iron_rules"]) == 1
    assert not query(client, "thor", channel="invalid")["results"]


def test_default_private_preference_not_injected(client, store):
    response = client.post("/v8/facts", headers=headers("thor"), json={
        "owner_principal": "thor", "domain": "personal", "fact_type": "user_pref",
        "content": "new-private-preference", "idempotency_key": "m2-create-private",
    })
    assert response.status_code in (200, 201), response.text
    assert store.get_fact(response.json()["fact_id"])["egress_policy"] == "local_only"
    assert not query(client)["results"]
    assert not client.get(START, headers=headers("thor")).json()["user_prefs"]


def candidate_policy(store, cid):
    with closing(store.connect()) as db:
        return db.execute("SELECT proposed_egress_policy FROM candidate_facts WHERE candidate_id=?",
                          (cid,)).fetchone()[0]


def test_session_end_through_governance_stays_private(client, store):
    response = client.post("/v8/hooks/session-end", headers=headers("thor"), json={
        "connector_type": "external_agent", "connector_id": "session-end",
        "session_id": "m2-test", "owner_principal": "thor", "memory_mode": "observe",
        "messages": [{"role": "user", "content": "synthetic-private-transcript"}],
        "idempotency_key": "m2-capture",
    })
    assert response.status_code == 201, response.text
    cid = response.json()["candidate_id"]
    assert candidate_policy(store, cid) == "local_only"
    with store.transaction() as db:
        db.execute("UPDATE candidate_facts SET status='provisional', confidence_score=1 WHERE candidate_id=?", (cid,))
    with patch.object(governance, "GOVERNANCE_AUTO_APPROVE", True), patch.object(
        governance, "assess_candidate", side_effect=AssertionError("no model calls")
    ):
        report = governance.fast_track_commit_all(store, CandidateService(store))
    assert report["committed"] == 1, report
    fid, = all_ids(store)
    assert store.get_fact(fid)["egress_policy"] == "local_only"
    assert not query(client)["results"]
    assert not client.get(START, headers=headers("thor")).json()["domain_counts"]


def test_correction_of_exportable_fact_is_private(store):
    fid = seed(store, "source", egress_policy="external_allowed")
    result = LearningService(store).correct(fid, 1, "synthetic correction", None,
                                           "synthetic reason", "thor", "m2-correct")
    assert candidate_policy(store, result["candidate_id"]) == "local_only"


def test_reflection_of_only_exportable_facts_is_private(store):
    for n in range(6):
        seed(store, f"synthetic source {n}", egress_policy="external_allowed")
    reply = {"insights": [{"kind": "pattern", "text": "synthetic new insight", "confidence": 0.9}]}
    with patch("mimir_v8.reflect._call_llm", return_value=(reply, None)):
        assert ReflectionService(store).scan()["insights_created"] == 1
    with closing(store.connect()) as db:
        cid = db.execute("SELECT candidate_id FROM candidate_facts").fetchone()[0]
    assert candidate_policy(store, cid) == "local_only"


def test_owner_filter_is_not_caller_identity(client, store):
    for policy in ("external_allowed", "local_only"):
        store.create_fact(CreateFact(
            owner_principal="mentor", domain="knowledge", fact_type="user_pref",
            content=f"shared preference {policy}", egress_policy=policy, visibility="all",
        ), actor_principal="mentor")
    result = query(client, channel=LOCAL, owner_principal="mentor")
    assert [row["content"] for row in result["results"]] == ["shared preference external_allowed"]
    start = client.get(START, headers=headers("thor")).json()
    assert [row["content"] for row in start["user_prefs"]] == ["shared preference external_allowed"]


def test_expand_rechecks_canonical_policy_after_index(client, rows, store):
    index = query(client, detail="index")
    body = {"cursor": index["recall_cursor"], "fact_ids": [rows[-1]]}
    path = "/v8/query/expand"
    assert client.post(path, headers=headers("thor"), json=body).status_code == 200
    with store.transaction() as db:
        db.execute("UPDATE facts SET egress_policy='local_only' WHERE fact_id=?", (rows[-1],))
    result = client.post(path, headers=headers("thor"), json=body)
    assert result.status_code == 400 and "public-row" not in result.text


def test_trace_matches_thor_read_policy(client, rows):
    response = client.post("/v12/search/trace", headers=headers("thor"), json=QUERY)
    assert response.status_code == 200
    assert [r["fact_id"] for r in response.json()["results"]] == rows[-1:]


def test_unknown_mapping_and_missing_identity_do_not_grant_trust():
    from mimir_v8.egress_guard import EgressPolicy
    channels = {"mentor": LOCAL, "jarvis": "unsupported"}
    policy = EgressPolicy(channels=channels, enforce_unknown=True)
    assert policy.resolve(None, LOCAL) == THIRD
    assert policy.resolve("unlisted", OFFICIAL) == THIRD
    assert policy.resolve("jarvis", LOCAL) == "unknown"
    assert policy.resolve("mentor", OFFICIAL, THIRD) == THIRD
    assert policy.resolve("THOR", LOCAL) == THIRD


def test_session_start_rejects_malformed_legacy_policy(client, store):
    # Inject legacy row shapes in memory without disabling SQLite constraints.
    data = [dict(fact_id=str(i), content="not-for-export", summary="not-for-export",
                 domain="personal", fact_type="user_pref", status="active",
                 sensitivity="internal", egress_policy=value)
            for i, value in enumerate((None, "", "unexpected"))]
    conn = Mock()
    conn.execute.return_value.fetchall.return_value = data
    with patch.object(store, "connect", return_value=conn), patch.object(store, "can_read", return_value=True):
        response = client.get(START, headers=headers("thor"))
    assert response.status_code == 200
    assert not response.json()["user_prefs"] and not response.json()["domain_counts"]
    assert "not-for-export" not in response.text
