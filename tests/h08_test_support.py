"""Shared local-only fixtures for H08 tests (no network, no production paths)."""
from __future__ import annotations

import hashlib
import json

from fastapi.testclient import TestClient

from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import TokenStore
from mimir_v8.learning import LearningService
from mimir_v8.query import QueryKernel
from mimir_v8.store import CanonicalStore


def make_owner_token_map(principals: list[str]) -> dict[str, str]:
    return {p: f"h08-local-test-token-{p}" for p in principals}


def build_local_client(tmp_path, token_map: dict[str, str], *, query=None):
    store = CanonicalStore(tmp_path / "canonical.db")
    registry = {
        "principals": [
            {
                "id": principal,
                "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
                "scopes": ["read", "write", "ingest"],
                "roles": [],
                "admin": False,
            }
            for principal, token in token_map.items()
        ]
    }
    token_path = tmp_path / "tokens.json"
    token_path.write_text(json.dumps(registry), encoding="utf-8")
    ctx = ServiceContext(
        store=store,
        token_store=TokenStore(token_path),
        query=query if query is not None else QueryKernel(store),
        learning=LearningService(store),
    )
    return store, TestClient(create_app(ctx), raise_server_exceptions=False), token_map


def session_end_payload(trajectory: dict) -> dict:
    return {
        "connector_type": trajectory["connector_type"],
        "connector_id": trajectory["connector_id"],
        "session_id": trajectory["session_id"],
        "owner_principal": trajectory["owner_principal"],
        "memory_mode": trajectory["memory_mode"],
        "retention_class": trajectory["retention_class"],
        "messages": trajectory["messages"],
        "idempotency_key": trajectory["idempotency_key"],
    }
