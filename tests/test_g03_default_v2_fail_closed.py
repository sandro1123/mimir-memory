"""G03 default-v2 fail-closed: legacy v1 handshake/export require explicit opt-in."""
from __future__ import annotations

import logging

import pytest

from mimir_v8.federation.service import FederationError, FederationService
from mimir_v8.store import CanonicalStore


def _node(tmp_path, name: str) -> FederationService:
    return FederationService(CanonicalStore(tmp_path / f"{name}.db"), node_id=name)


def test_register_peer_default_rejects_v1_and_requires_explicit_legacy(tmp_path, caplog):
    a = _node(tmp_path, "a")
    b = _node(tmp_path, "b")

    with pytest.raises(FederationError, match="v2|legacy"):
        a.register_peer("b", b.public_key)
    assert a.peer_key_fingerprint("b") is None

    with caplog.at_level(logging.WARNING, logger="mimir_v8.federation"):
        result = a.register_peer("b", b.public_key, allow_legacy_v1=True)
    assert result["node_id"] == "b"
    assert a.peer_key_fingerprint("b") == result["fingerprint"]


def test_register_peer_explicit_legacy_logs_warning(tmp_path, caplog):
    a = _node(tmp_path, "a")
    b = _node(tmp_path, "b")
    with caplog.at_level(logging.WARNING, logger="mimir_v8.federation"):
        a.register_peer("b", b.public_key, allow_legacy_v1=True)
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("legacy" in m.lower() and "v1" in m.lower() for m in warnings)


def test_export_to_v1_registered_peer_default_fails_and_legacy_opt_in_works(tmp_path):
    a = _node(tmp_path, "a")
    b = _node(tmp_path, "b")
    a.register_peer("b", b.public_key, allow_legacy_v1=True)
    b.register_peer("a", a.public_key, allow_legacy_v1=True)
    a.append_event({"key": "shared/k", "lamport": 1, "node_id": "a", "op": "set", "value": "v"})

    with pytest.raises(FederationError, match="v1|v2"):
        a.export_events(since=0, to_peer="b")

    env = a.export_events(since=0, to_peer="b", allow_legacy_v1=True)
    assert env["envelope_version"] == 1
    assert b.ingest_envelope(env)["applied"] == 1


def test_export_to_unregistered_peer_default_fails_and_legacy_opt_in_works(tmp_path):
    a = _node(tmp_path, "a")
    a.append_event({"key": "shared/k", "lamport": 1, "node_id": "a", "op": "set", "value": "v"})

    with pytest.raises(FederationError, match="v2|legacy"):
        a.export_events(since=0, to_peer="ghost")

    env = a.export_events(since=0, to_peer="ghost", allow_legacy_v1=True)
    assert env["envelope_version"] == 1
    assert env["count"] == 1


def test_v2_registered_peer_exports_v2_without_any_legacy_flag(tmp_path):
    a = _node(tmp_path, "a")
    b = _node(tmp_path, "b")
    a.register_peer_v2(
        "b", b.identity_keys.ed25519_public_key, b.identity_keys.x25519_public_key
    )
    b.register_peer_v2(
        "a", a.identity_keys.ed25519_public_key, a.identity_keys.x25519_public_key
    )
    a.append_event({"key": "shared/k", "lamport": 1, "node_id": "a", "op": "set", "value": "v2-only"})

    env = a.export_events(since=0, to_peer="b")
    assert env["envelope_version"] == 2
    assert b.ingest_envelope(env)["applied"] == 1
    assert b.crdt_state("shared/k")["value"] == "v2-only"
