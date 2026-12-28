"""P35 — G03: export_events/ingest_envelope wired to v2 per-recipient crypto.

Covers the main sync path end-to-end (not just the standalone
encrypt_envelope_v2/decrypt_envelope_v2 helpers tested in P34):

- Two peers registered via register_peer_v2 exchange events through
  export_events -> ingest_envelope using real per-recipient ECDH, and the
  envelope is tagged envelope_version=2 on the wire.
- A peer still registered only via the legacy register_peer (v1, shared
  Fernet key) keeps working through the same export_events/ingest_envelope
  path unchanged (no regression for un-migrated peers).
- Impersonation: a third party who swaps in their own X25519 keypair while
  claiming to be a registered v2 peer's from_node is rejected, because the
  envelope's embedded sender_x25519_public_key no longer matches the
  registered key on file.
"""
import json
import os
import tempfile

import pytest

from mimir_v8.federation.service import (
    FederationError,
    FederationService,
    encrypt_envelope_v2,
    generate_identity_keypair,
)
from mimir_v8.store import CanonicalStore


@pytest.fixture()
def two_v2_nodes():
    with tempfile.TemporaryDirectory() as d:
        store_a = CanonicalStore(os.path.join(d, "a.db"))
        store_b = CanonicalStore(os.path.join(d, "b.db"))
        node_a = FederationService(store_a, node_id="node-a")
        node_b = FederationService(store_b, node_id="node-b")
        ik_a = node_a.identity_keys
        ik_b = node_b.identity_keys
        # Mutual v2 registration — each side learns the other's real
        # Ed25519/X25519 public keys (not a shared symmetric secret).
        node_a.register_peer_v2(
            "node-b", ed25519_public_key=ik_b.ed25519_public_key,
            x25519_public_key=ik_b.x25519_public_key)
        node_b.register_peer_v2(
            "node-a", ed25519_public_key=ik_a.ed25519_public_key,
            x25519_public_key=ik_a.x25519_public_key)
        yield node_a, node_b


def test_export_to_v2_peer_tags_envelope_version_2(two_v2_nodes):
    node_a, node_b = two_v2_nodes
    node_a.append_event({"key": "k1", "lamport": 1, "node_id": "node-a",
                          "op": "set", "value": "v1"})
    envelope = node_a.export_events(since=0, to_peer="node-b")
    assert envelope["envelope_version"] == 2
    # ciphertext is now a JSON-encoded v2 structure, not a raw Fernet token.
    inner = json.loads(envelope["ciphertext"])
    assert inner["envelope_version"] == 2
    assert "sender_x25519_public_key" in inner


def test_v2_round_trip_through_main_sync_path(two_v2_nodes):
    node_a, node_b = two_v2_nodes
    node_a.append_event({"key": "k1", "lamport": 1, "node_id": "node-a",
                          "op": "set", "value": "hello-v2"})
    envelope = node_a.export_events(since=0, to_peer="node-b")
    result = node_b.ingest_envelope(envelope)
    assert result["applied"] == 1
    assert node_b.crdt_state("k1")["value"] == "hello-v2"


def test_legacy_v1_peer_unaffected_by_v2_wiring():
    with tempfile.TemporaryDirectory() as d:
        store_a = CanonicalStore(os.path.join(d, "a.db"))
        store_c = CanonicalStore(os.path.join(d, "c.db"))
        node_a = FederationService(store_a, node_id="node-a")
        node_c = FederationService(store_c, node_id="node-c")
        # Old-style handshake: both sides register the SAME shared Fernet
        # key under each other's node_id — no v2 involved at all.
        node_a.register_peer("node-c", node_c.public_key, allow_legacy_v1=True)
        node_c.register_peer("node-a", node_a.public_key, allow_legacy_v1=True)
        node_a.append_event({"key": "k1", "lamport": 1, "node_id": "node-a",
                              "op": "set", "value": "hello-v1"})
        envelope = node_a.export_events(since=0, to_peer="node-c", allow_legacy_v1=True)
        assert envelope["envelope_version"] == 1
        result = node_c.ingest_envelope(envelope)
        assert result["applied"] == 1
        assert node_c.crdt_state("k1")["value"] == "hello-v1"


def test_impersonation_with_attacker_own_keypair_is_rejected(two_v2_nodes):
    """Attacker cannot claim from_node=node-a by swapping in their own keys.

    Even though the attacker can produce a structurally valid v2 envelope
    (it decrypts fine against the attacker's own private key), ingest on
    node-b must reject it because the embedded sender_x25519_public_key
    does not match what node-b has on file for node-a.
    """
    node_a, node_b = two_v2_nodes
    attacker_keys = generate_identity_keypair()
    forged_payload = {
        "from_node": "node-a",
        "to_peer": "node-b",
        "since": 0,
        "events": [{"seq": 1, "key": "k1", "lamport": 1, "node_id": "node-a",
                     "op": "set", "value": "forged"}],
    }
    forged_v2 = encrypt_envelope_v2(
        forged_payload, attacker_keys.x25519_private_key,
        node_b.identity_keys.x25519_public_key,
        from_node="node-a", to_peer="node-b")
    forged_envelope = {
        "from_node": "node-a",
        "to_peer": "node-b",
        "since": 0,
        "count": 1,
        "exported_keys": ["k1"],
        "ciphertext": json.dumps(forged_v2, sort_keys=True),
        "envelope_version": 2,
    }
    with pytest.raises(FederationError, match="does not match"):
        node_b.ingest_envelope(forged_envelope)


def test_unregistered_v2_sender_still_fails_closed():
    with tempfile.TemporaryDirectory() as d:
        store_b = CanonicalStore(os.path.join(d, "b.db"))
        node_b = FederationService(store_b, node_id="node-b")
        attacker_keys = generate_identity_keypair()
        payload = {"from_node": "ghost", "to_peer": "node-b", "since": 0,
                   "events": []}
        v2 = encrypt_envelope_v2(
            payload, attacker_keys.x25519_private_key,
            node_b.identity_keys.x25519_public_key,
            from_node="ghost", to_peer="node-b")
        envelope = {
            "from_node": "ghost", "to_peer": "node-b", "since": 0,
            "count": 0, "exported_keys": [],
            "ciphertext": json.dumps(v2, sort_keys=True),
            "envelope_version": 2,
        }
        with pytest.raises(FederationError, match="not a registered peer"):
            node_b.ingest_envelope(envelope)
