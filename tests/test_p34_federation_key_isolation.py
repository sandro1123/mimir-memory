"""Tests for G03 v2 recipient-specific envelope encryption (key isolation).

Covers reverse-injection test case 1 from
docs/superpowers/specs/2026-12-23-mimir-g03-federation-key-isolation-fix-design.md
§8.1: a third party who is not the addressed recipient cannot decrypt a v2
envelope, even though they hold a valid identity key pair of their own.

This level only exercises the pure crypto functions (derive_shared_key /
encrypt_envelope_v2 / decrypt_envelope_v2); FederationService wiring
(register_peer_v2 persistence, export/ingest dispatch by envelope_version)
is covered separately once that wiring lands.
"""
import base64

import pytest

from mimir_v8.federation.service import (
    FederationError,
    generate_identity_keypair,
    derive_shared_key,
    encrypt_envelope_v2,
    decrypt_envelope_v2,
)


def test_intended_recipient_can_decrypt():
    a = generate_identity_keypair()
    b = generate_identity_keypair()
    payload = {"hello": "world", "events": [1, 2, 3]}

    envelope = encrypt_envelope_v2(
        payload, a.x25519_private_key, b.x25519_public_key,
        from_node="A", to_peer="B",
    )
    assert envelope["envelope_version"] == 2

    decrypted = decrypt_envelope_v2(
        envelope, b.x25519_private_key, from_node="A", to_peer="B",
    )
    assert decrypted == payload


def test_third_party_cannot_decrypt_envelope_addressed_to_someone_else():
    """用例①：C（已和A握手过、有自己合法身份）不能解密A发给B的信封。"""
    a = generate_identity_keypair()
    b = generate_identity_keypair()
    c = generate_identity_keypair()
    payload = {"secret": "only-for-b"}

    envelope = encrypt_envelope_v2(
        payload, a.x25519_private_key, b.x25519_public_key,
        from_node="A", to_peer="B",
    )

    with pytest.raises(FederationError):
        decrypt_envelope_v2(
            envelope, c.x25519_private_key, from_node="A", to_peer="B",
        )


def test_tampered_ciphertext_rejected():
    a = generate_identity_keypair()
    b = generate_identity_keypair()
    envelope = encrypt_envelope_v2(
        {"k": "v"}, a.x25519_private_key, b.x25519_public_key,
        from_node="A", to_peer="B",
    )
    tampered = dict(envelope)
    raw = bytearray(base64.urlsafe_b64decode(tampered["ciphertext"]))
    raw[0] ^= 0xFF
    tampered["ciphertext"] = base64.urlsafe_b64encode(bytes(raw)).decode("ascii")

    with pytest.raises(FederationError):
        decrypt_envelope_v2(
            tampered, b.x25519_private_key, from_node="A", to_peer="B",
        )


def test_wrong_context_rejected_even_with_right_keys():
    """from_node|to_peer 绑定错了也要拒收——防止信封被改地址重放。"""
    a = generate_identity_keypair()
    b = generate_identity_keypair()
    envelope = encrypt_envelope_v2(
        {"k": "v"}, a.x25519_private_key, b.x25519_public_key,
        from_node="A", to_peer="B",
    )
    with pytest.raises(FederationError):
        decrypt_envelope_v2(
            envelope, b.x25519_private_key, from_node="A", to_peer="C",
        )


def test_derive_shared_key_is_symmetric_between_the_two_parties():
    a = generate_identity_keypair()
    b = generate_identity_keypair()
    context = b"A|B"
    key_from_a_side = derive_shared_key(
        a.x25519_private_key, b.x25519_public_key, context)
    key_from_b_side = derive_shared_key(
        b.x25519_private_key, a.x25519_public_key, context)
    assert key_from_a_side == key_from_b_side


def test_derive_shared_key_differs_by_context_binding():
    a = generate_identity_keypair()
    b = generate_identity_keypair()
    key_ab = derive_shared_key(a.x25519_private_key, b.x25519_public_key, b"A|B")
    key_ba = derive_shared_key(a.x25519_private_key, b.x25519_public_key, b"B|A")
    assert key_ab != key_ba
