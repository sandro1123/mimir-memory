from __future__ import annotations

import hashlib
import json
from contextlib import closing
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import TokenStore
from mimir_v8.egress_guard import EgressPolicy
from mimir_v8.query import QueryKernel
from mimir_v8.schema import CreateFact
from mimir_v8.store import CanonicalStore


@pytest.fixture
def fixture_app(tmp_path):
    store = CanonicalStore(tmp_path / "canonical.db")
    fact_id = store.create_fact(
        CreateFact(
            content="public workflow fact",
            summary="public workflow fact",
            owner_principal="mentor",
            domain="knowledge",
            fact_type="iron_rule",
            visibility="all",
            sensitivity="internal",
            egress_policy="external_allowed",
            human_status="confirmed",
        ),
        actor_principal="mentor",
    )["fact_id"]
    fts = Mock()
    fts.search_ids.return_value = [fact_id]
    query = QueryKernel(
        store,
        fts=fts,
        egress_policy=EgressPolicy(channels={"thor": "external_thirdparty"}),
    )
    tokens = {principal: f"egress-update-{principal}"
              for principal in ("thor", "admin", "unmapped")}
    token_file = tmp_path / "tokens.json"
    token_file.write_text(json.dumps({"principals": [
        {"id": principal,
         "token_sha256": hashlib.sha256(tokens[principal].encode()).hexdigest(),
         "scopes": ["read", "write", "admin"] if admin else ["read", "write"],
         "admin": admin}
        for principal, admin in (("thor", False), ("admin", True), ("unmapped", False))
    ]}))
    context = ServiceContext(store=store, token_store=TokenStore(token_file), query=query)
    with TestClient(create_app(context)) as client:
        yield client, store, fact_id, tokens


def _headers(tokens, principal):
    return {"Authorization": f"Bearer {tokens[principal]}"}


def _patch(client, tokens, fact_id, principal, **body):
    return client.patch(
        f"/v8/facts/{fact_id}",
        headers=_headers(tokens, principal),
        json={"expected_version": 1, **body},
    )


def test_non_admin_cannot_update_egress_policy(fixture_app):
    client, store, fact_id, tokens = fixture_app

    response = _patch(client, tokens, fact_id, "thor", egress_policy="local_only")

    assert response.status_code == 403
    assert store.get_fact(fact_id)["egress_policy"] == "external_allowed"


def test_invalid_egress_policy_is_rejected(fixture_app):
    client, _, fact_id, tokens = fixture_app

    response = _patch(client, tokens, fact_id, "admin", egress_policy="public")

    assert response.status_code == 422


def test_admin_update_records_old_and_new_policy_and_immediately_filters_reads(fixture_app):
    client, store, fact_id, tokens = fixture_app

    response = _patch(client, tokens, fact_id, "admin", egress_policy="local_only")

    assert response.status_code == 200, response.text
    assert store.get_fact(fact_id)["egress_policy"] == "local_only"
    with closing(store.connect()) as connection:
        event = connection.execute(
            "SELECT payload_json FROM memory_events "
            "WHERE aggregate_id=? AND event_type='fact.updated' "
            "ORDER BY event_seq DESC LIMIT 1",
            (fact_id,),
        ).fetchone()
    payload = json.loads(event["payload_json"])
    assert payload["old_egress_policy"] == "external_allowed"
    assert payload["new_egress_policy"] == "local_only"

    query = client.post(
        "/v8/query", headers=_headers(tokens, "thor"),
        json={"text": "public workflow fact"},
    )
    bootstrap = client.get(
        "/v8/hooks/session-start", headers=_headers(tokens, "thor")
    )
    assert query.status_code == 200 and query.json()["results"] == []
    assert bootstrap.status_code == 200
    assert fact_id not in json.dumps(bootstrap.json())


def test_expand_keeps_issued_egress_channel_for_unmapped_principal(fixture_app):
    client, store, fact_id, tokens = fixture_app

    indexed = client.post(
        "/v8/query", headers=_headers(tokens, "unmapped"),
        params={"channel": "external_thirdparty", "use_egress_guard": "true"},
        json={"text": "public workflow fact", "detail": "index",
              "channel": "external_thirdparty", "use_egress_guard": True},
    )
    assert indexed.status_code == 200, indexed.text
    cursor = indexed.json()["recall_cursor"]

    updated = _patch(client, tokens, fact_id, "admin", egress_policy="local_only")
    assert updated.status_code == 200, updated.text

    expanded = client.post(
        "/v8/query/expand", headers=_headers(tokens, "unmapped"),
        json={"cursor": cursor, "fact_ids": [fact_id]},
    )
    assert expanded.status_code == 400
    assert store.get_fact(fact_id)["egress_policy"] == "local_only"


def test_egress_update_does_not_accept_owner_or_acl_fields(fixture_app):
    client, _, fact_id, tokens = fixture_app

    response = _patch(
        client, tokens, fact_id, "admin", egress_policy="local_only",
        owner_principal="admin", grants=[]
    )

    assert response.status_code == 422
