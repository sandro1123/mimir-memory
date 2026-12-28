"""Follow-ups from the 2026-12-23 security-reviewer recheck of G03.

The recheck of the G03 federation design
(docs/superpowers/specs/2026-12-23-mimir-g03-federation-key-isolation-fix-design.md)
found two gaps that the original implementation left uncovered:

1. `_add_missing_columns`'s probe-then-ALTER self-healing DDL has no lock
   around the race window, so a concurrent caller can hit SQLite's
   "duplicate column name" OperationalError — that must be swallowed, not
   propagated, since the end state (column present) is what both callers
   wanted.
2. `ingest_envelope`'s v1 (legacy shared-Fernet-key) fallback path is the
   default for any peer that hasn't completed a v2 handshake, and the
   compat window has no hard cutoff yet — so it must at least log an
   observable WARNING naming the peer, so the exposure can be monitored.
"""
import logging
import os
import sqlite3
import tempfile

import pytest

from mimir_v8.federation.service import FederationService
from mimir_v8.store import CanonicalStore


class _FakeConnection:
    """Always reports the probed columns as missing (simulating a caller
    whose PRAGMA probe ran before a concurrent ALTER landed), so the
    ALTER TABLE call below races against that already-applied change and
    hits "duplicate column name" exactly as a real concurrent SQLite
    instance would for the loser of the race."""

    def __init__(self, alter_error: Exception | None):
        self.alter_calls = 0
        self._alter_error = alter_error

    def execute(self, sql, *args, **kwargs):
        if sql.startswith("PRAGMA table_info"):
            return [(0, "id", "INTEGER", 0, None, 1)]  # only the base column
        if sql.startswith("ALTER TABLE"):
            self.alter_calls += 1
            if self._alter_error is not None:
                raise self._alter_error
            return None
        raise AssertionError(f"unexpected SQL: {sql}")


def test_add_missing_columns_swallows_duplicate_column_race():
    """Losing a concurrent ALTER TABLE ADD COLUMN race must not raise —
    the end state (column present) is exactly what was wanted."""
    conn = _FakeConnection(
        sqlite3.OperationalError("duplicate column name: extra"))

    added = FederationService._add_missing_columns(
        conn, "t", (("extra", "TEXT"),))

    assert added is False  # we did not add it ourselves — raced and lost
    assert conn.alter_calls == 1


def test_add_missing_columns_still_raises_other_operational_errors():
    """Only "duplicate column name" is swallowed — any other
    OperationalError (e.g. a locked database) must still propagate."""
    conn = _FakeConnection(sqlite3.OperationalError("database is locked"))

    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        FederationService._add_missing_columns(
            conn, "t", (("extra", "TEXT"),))


def test_ingest_envelope_v1_path_logs_degradation_warning(caplog):
    """v1 ingest must emit an observable WARNING naming the peer, so the
    compat window's exposure can be monitored even without a hard cutoff
    in place yet."""
    with tempfile.TemporaryDirectory() as d:
        store_a = CanonicalStore(os.path.join(d, "a.db"))
        store_c = CanonicalStore(os.path.join(d, "c.db"))
        node_a = FederationService(store_a, node_id="node-a")
        node_c = FederationService(store_c, node_id="node-c")
        # Old-style handshake: shared Fernet key, no v2 identity involved.
        node_a.register_peer("node-c", node_c.public_key, allow_legacy_v1=True)
        node_c.register_peer("node-a", node_a.public_key, allow_legacy_v1=True)
        node_a.append_event({"key": "k1", "lamport": 1, "node_id": "node-a",
                              "op": "set", "value": "hello-v1"})
        envelope = node_a.export_events(since=0, to_peer="node-c", allow_legacy_v1=True)
        assert envelope["envelope_version"] == 1

        with caplog.at_level(logging.WARNING, logger="mimir_v8.federation"):
            result = node_c.ingest_envelope(envelope)

        assert result["applied"] == 1
        v1_warnings = [r for r in caplog.records
                       if "legacy v1 protocol" in r.getMessage()]
        assert len(v1_warnings) == 1
        assert "node-a" in v1_warnings[0].getMessage()


def test_ingest_envelope_v2_path_does_not_log_v1_warning(caplog):
    """The v2 (recipient-specific ECDH) path must not trigger the v1
    degradation warning."""
    with tempfile.TemporaryDirectory() as d:
        store_a = CanonicalStore(os.path.join(d, "a.db"))
        store_b = CanonicalStore(os.path.join(d, "b.db"))
        node_a = FederationService(store_a, node_id="node-a")
        node_b = FederationService(store_b, node_id="node-b")
        ik_a = node_a.identity_keys
        ik_b = node_b.identity_keys
        node_a.register_peer_v2(
            "node-b", ed25519_public_key=ik_b.ed25519_public_key,
            x25519_public_key=ik_b.x25519_public_key)
        node_b.register_peer_v2(
            "node-a", ed25519_public_key=ik_a.ed25519_public_key,
            x25519_public_key=ik_a.x25519_public_key)
        node_a.append_event({"key": "k1", "lamport": 1, "node_id": "node-a",
                              "op": "set", "value": "hello-v2"})
        envelope = node_a.export_events(since=0, to_peer="node-b")
        assert envelope["envelope_version"] == 2

        with caplog.at_level(logging.WARNING, logger="mimir_v8.federation"):
            result = node_b.ingest_envelope(envelope)

        assert result["applied"] == 1
        v1_warnings = [r for r in caplog.records
                       if "legacy v1 protocol" in r.getMessage()]
        assert len(v1_warnings) == 0
