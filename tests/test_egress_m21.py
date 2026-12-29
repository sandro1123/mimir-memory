from __future__ import annotations

import hashlib
import json
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import TokenStore
from mimir_v8.candidates import CandidateService, CreateCandidate
from mimir_v8.config import MimirConfigError, load_egress_policy
from mimir_v8.core_memory import CoreMemoryProjector
from mimir_v8.egress_guard import EgressPolicy
from mimir_v8.query import QueryKernel
from mimir_v8.schema import CreateFact
from mimir_v8.store import CanonicalStore

THOR = "fake-thor-auth"
MENTOR = "fake-mentor-auth"


def _auth_file(path):
    records = []
    for name, token, scopes, admin in (("thor", THOR, ["read", "review"], True),
                                        ("mentor", MENTOR, ["read", "review"], False)):
        records.append({"id": name, "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                        "scopes": scopes, "admin": admin})
    path.write_text(json.dumps({"principals": records}))
    return path


def _headers(token=THOR):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def fixture_app(tmp_path, monkeypatch):
    store = CanonicalStore(tmp_path / "canonical.db")
    ids = []
    for content, policy, sensitivity in (("private local fact", "local_only", "internal"),
            ("redacted fact", "redacted_external", "confidential"),
            ("restricted fact", "local_only", "restricted"),
            ("exportable fact", "external_allowed", "internal")):
        ids.append(store.create_fact(CreateFact(
            content=content, summary=content, owner_principal="mentor", domain="knowledge",
            fact_type="iron_rule", visibility="all", sensitivity=sensitivity,
            egress_policy=policy, human_status="confirmed"), actor_principal="mentor")["fact_id"])
    fts = Mock()
    fts.search_ids.return_value = ids
    core = CoreMemoryProjector(store, tmp_path / "core.db")
    fact = store.get_fact(ids[0])
    with closing(store.connect()) as db:
        source_event_seq = db.execute(
            "SELECT event_seq FROM memory_events WHERE aggregate_id=? ORDER BY event_seq DESC LIMIT 1",
            (ids[0],),
        ).fetchone()["event_seq"]
    with store.transaction() as db:
        db.execute(
            """INSERT INTO core_memory_items(
                item_id,agent_id,block_name,fact_id,fact_version,position,status,
                promoted_by,promotion_reason,promoted_event_seq,created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("item-test", "mentor", "user_profile", ids[0], fact["current_version"],
             0, "active", "mentor", "synthetic test", source_event_seq,
             fact["recorded_at"], fact["updated_at"]),
        )
    with closing(core.connect()) as db:
        db.execute("INSERT INTO projected_core_memory(item_id,agent_id,block_name,fact_id,fact_version,position,content,content_hash,source_event_seq) VALUES(?,?,?,?,?,?,?,?,?)",
            ("item-test", "mentor", "user_profile", ids[0], fact["current_version"],
             0, fact["content"], fact["content_hash"], source_event_seq))
        db.commit()
    query = QueryKernel(
        store, fts=fts,
        egress_policy=EgressPolicy(channels={"thor": "external_thirdparty"}),
    )
    from mimir_v8 import schema
    monkeypatch.setattr(schema, "_DYNAMIC_AGENTS", {"thor", "mentor"})
    blackboard = Mock()
    blackboard.list_entries.return_value = [{"seq": 1, "content": "board private text"}]
    context = ServiceContext(store=store, token_store=TokenStore(_auth_file(tmp_path / "tokens.json")),
        query=query, core_memory=core, candidates=CandidateService(store),
        blackboard=blackboard)
    with TestClient(create_app(context), raise_server_exceptions=False) as client:
        yield client, store, ids


def test_config_loads_policy_and_rejects_bad_values(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("egress_policy:\n  enforce_unknown: true\n  channels:\n    mentor: external_thirdparty\n")
    policy = load_egress_policy(path)
    assert policy.enforce_unknown and policy.channels["mentor"] == "external_thirdparty"
    assert load_egress_policy(tmp_path / "missing.yaml").channels == {}
    for invalid_channel in ("bad-channel", "trusted_official"):
        path.write_text(
            f"egress_policy:\n  channels:\n    mentor: {invalid_channel}\n"
        )
        with pytest.raises(MimirConfigError):
            load_egress_policy(path)


def test_thor_direct_fact_recent_and_timeline_filter(fixture_app):
    client, _, ids = fixture_app
    for fid in ids[:3]:
        r = client.get(f"/v8/facts/{fid}", headers=_headers(), params={
            "channel": "local_offline", "egress_channel": "local_offline",
            "use_egress_guard": "false", "owner_principal": "mentor"})
        assert r.status_code == 403
        for secret in ("private local fact", "redacted fact", "restricted fact"):
            assert secret not in r.text
    r = client.get("/v8/memories/recent", headers=_headers(), params={
        "channel": "local_offline", "egress_channel": "local_offline",
        "use_egress_guard": "false", "owner_principal": "mentor", "limit": 100})
    assert [x["content"] for x in r.json()["results"]] == ["exportable fact"]
    r = client.get(f"/v8/facts/{ids[3]}/timeline", headers=_headers())
    assert r.status_code == 200 and all(e["aggregate_id"] == ids[3] for e in r.json()["events"])


def test_core_memory_and_profile_use_authenticated_principal(fixture_app):
    client, _, ids = fixture_app
    for path in ("/v8/core-memory/mentor/inject", "/core_memory/mentor/inject"):
        r = client.get(path, headers=_headers(), params={"channel": "local_offline"})
        assert r.status_code == 200 and "private local fact" not in r.text
    r = client.get("/v12/profile", headers=_headers(), params={"agent_id": "mentor", "channel": "local_offline"})
    assert r.status_code == 200 and [x["fact_id"] for x in r.json()["iron_rules"]] == [ids[3]]


def test_candidate_list_detail_hide_local_only(fixture_app):
    client, store, _ = fixture_app
    c = CandidateService(store).create_candidate(CreateCandidate(
        content="private candidate body", summary="private summary",
        proposed_owner_principal="mentor", proposed_domain="knowledge", proposed_fact_type="pattern",
        proposed_egress_policy="local_only", idempotency_key="m21-candidate"), "mentor")
    for path in ("/v8/learning/candidates", "/v8/learning/candidates/pending", "/v8/candidates/pending"):
        r = client.get(path, headers=_headers(), params={"channel": "local_offline"})
        assert r.status_code == 200 and r.json().get("count", 0) == 0
        assert "private candidate" not in r.text
    r = client.get(f"/v8/learning/candidates/{c['candidate_id']}/pending", headers=_headers(),
                   params={"channel": "local_offline"})
    assert r.status_code == 404 and "private candidate" not in r.text


def test_trace_and_blackboard_do_not_bypass_egress(fixture_app):
    client, _, _ = fixture_app
    trace = client.post(
        "/v12/search/trace", headers=_headers(),
        params={"channel": "local_offline"},
        json={"text": "fact", "limit": 20, "use_fts": True},
    )
    assert trace.status_code == 200
    assert "exportable fact" in trace.text
    for private in ("private local fact", "redacted fact", "restricted fact"):
        assert private not in trace.text
    board = client.get(
        "/v13/blackboard/boards/synthetic/entries", headers=_headers()
    )
    assert board.status_code == 200 and board.json()["entries"] == []
    assert "board private text" not in board.text


def test_cross_model_projection_uses_authenticated_egress_policy(fixture_app):
    client, _, _ = fixture_app
    response = client.post(
        "/v14/projection", headers=_headers(),
        params={"channel": "external_thirdparty"},
        json={"text": "fact", "tier": "claude", "limit": 20},
    )
    assert response.status_code == 200
    assert "exportable fact" in response.text
    for private in ("private local fact", "redacted fact", "restricted fact"):
        assert private not in response.text


def test_explicit_local_principal_and_enforced_unknown_policy(fixture_app):
    client, _, ids = fixture_app
    client.app.state.context.query.egress_policy = EgressPolicy(
        channels={"mentor": "local_offline"}, enforce_unknown=True
    )
    allowed = client.get(f"/v8/facts/{ids[0]}", headers=_headers(MENTOR))
    assert allowed.status_code == 200
    assert allowed.json()["content"] == "private local fact"
    # A different, unmapped caller is pinned to third-party despite a
    # local_offline client hint and cannot read local-only content.
    denied = client.get(
        f"/v8/facts/{ids[0]}", headers=_headers(THOR),
        params={"channel": "local_offline", "use_egress_guard": "true"},
    )
    assert denied.status_code == 403
    assert "private local fact" not in denied.text


def test_unmapped_mentor_remains_compatible(fixture_app):
    client, _, ids = fixture_app
    r = client.get(f"/v8/facts/{ids[0]}", headers=_headers(MENTOR))
    assert r.status_code == 200 and r.json()["content"] == "private local fact"


def test_runtime_loads_configured_egress_policy(tmp_path, monkeypatch):
    from mimir_v8.runtime import build_runtime

    home = tmp_path / "home"
    home.mkdir()
    config = tmp_path / "mimir.yaml"
    config.write_text(
        """egress_policy:\n  enforce_unknown: true\n  channels:\n    mentor: local_offline\n""",
        encoding="utf-8",
    )
    token_file = _auth_file(tmp_path / "tokens.json")
    monkeypatch.setenv("MIMIR_HOME", str(home))
    monkeypatch.setenv("MIMIR_DATA_DIR", str(tmp_path / "runtime-data"))
    monkeypatch.setenv("MIMIR_CONFIG_FILE", str(config))
    app, _ = build_runtime(tmp_path / "runtime-data", token_file,
                           vector_enabled=False, start_supervisor=False)
    policy = app.state.context.query.egress_policy
    assert policy.enforce_unknown is True
    assert policy.resolve("mentor") == "local_offline"
    assert policy.resolve("unmapped") == "external_thirdparty"


def test_unmapped_request_hint_cannot_raise_channel_trust():
    policy = EgressPolicy()
    assert policy.resolve("unmapped", "local_offline", opt_in=True) == "external_thirdparty"


def test_config_rejects_non_mapping_root_and_null_policy(tmp_path):
    path = tmp_path / "config.yaml"
    for yaml_text in ("[]", "egress_policy:", "egress_policy: []"):
        path.write_text(yaml_text, encoding="utf-8")
        with pytest.raises(MimirConfigError):
            load_egress_policy(path)


def test_default_policy_is_opt_in_and_thor_requires_explicit_mapping():
    policy = EgressPolicy()
    assert policy.resolve("thor") is None
    assert policy.resolve("thor", "local_offline", opt_in=True) == "external_thirdparty"
    explicit = EgressPolicy(channels={"thor": "external_thirdparty"})
    assert explicit.resolve("thor") == "external_thirdparty"
    assert explicit.resolve("thor", "local_offline") == "external_thirdparty"


def test_query_body_and_url_hints_only_narrow_authenticated_ceiling(fixture_app):
    client, _, _ = fixture_app
    client.app.state.context.query.egress_policy = EgressPolicy(
        channels={"mentor": "local_offline"}
    )
    response = client.post(
        "/v8/query?channel=local_offline&egress_channel=external_thirdparty"
        "&use_egress_guard=true",
        headers=_headers(MENTOR),
        json={"text": "fact", "channel": "local_offline",
              "egress_channel": "external_thirdparty",
              "use_egress_guard": True, "limit": 20},
    )
    assert response.status_code == 200
    assert "exportable fact" in response.text
    assert "private local fact" not in response.text
    assert "restricted fact" not in response.text


def test_configured_thor_local_offline_is_not_overridden(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "egress_policy:\n  channels:\n    thor: local_offline\n",
        encoding="utf-8",
    )
    policy = load_egress_policy(path)
    assert policy.resolve("thor") == "local_offline"
