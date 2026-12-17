# -*- coding: utf-8 -*-
"""Read-side ACL on /v12/conflicts (#94) and /v13/graph/history (#95), 1.9.6.

Both routes only required the ``read`` scope and then returned rows built from
the whole store, so any read token could see other principals' fact bodies
(conflicts) or fact ids and relations (graph history), including across the
1.9.5 isolated-tenant wall.

Pins: the owner still sees its own rows, an admin sees everything, and every
other caller (isolated tenant or not) gets an empty result that is the same
shape as "nothing there" -- no body text, no fact ids, no relation types.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import TokenStore
from mimir_v8.graph_projector import GraphProjector
from mimir_v8.query import QueryKernel
from mimir_v8.schema import CreateFact
from mimir_v8.store import CanonicalStore

SECRET_A = "SECRET-A-owner-only personal note 7f3a"
SECRET_B = "SECRET-B-owner-only personal note 91c2"
REL_TYPE = "secret_relation_type_5d1e"

TOKENS = {
    "mentor": "p197-mentor-token",
    "jarvis": "p197-jarvis-token",
    "quantmaster": "p197-quantmaster-token",
    "admin": "p197-admin-token",
}


def _fact(store, owner, content):
    return store.create_fact(CreateFact(
        content=content, summary=content[:40], owner_principal=owner,
        domain="personal", fact_type="user_pref",
        visibility="owner_only", sensitivity="internal",
        egress_policy="local_only", human_status="confirmed",
    ), actor_principal=owner)["fact_id"]


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.store = CanonicalStore(root / "canonical.db")
        self.graph = GraphProjector(self.store, root / "graph.db")
        token_path = root / "tokens.json"
        token_path.write_text(json.dumps({"principals": [
            {"id": pid,
             "token_sha256": hashlib.sha256(tok.encode("utf-8")).hexdigest(),
             "scopes": ["read", "manage"],
             "roles": ["admin"] if pid == "admin" else [],
             "admin": pid == "admin"}
            for pid, tok in TOKENS.items()
        ]}), encoding="utf-8")
        context = ServiceContext(
            store=self.store, token_store=TokenStore(token_path),
            query=QueryKernel(self.store), graph=self.graph,
        )
        self.app = create_app(context)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.fact_a = _fact(self.store, "mentor", SECRET_A)
        self.fact_b = _fact(self.store, "mentor", SECRET_B)

    def tearDown(self):
        self._tmp.cleanup()

    def get(self, principal, url):
        return self.client.get(
            url, headers={"Authorization": f"Bearer {TOKENS[principal]}"})


class TestConflictListAcl(_Base):
    def setUp(self):
        super().setUp()
        with self.store.transaction() as c:
            c.execute(
                """INSERT INTO conflict_resolutions
                (conflict_id, fact_id_a, fact_id_b, similarity, conflict_type,
                 status, created_at)
                VALUES ('c-197', ?, ?, 0.9, 'near_duplicate', 'open',
                        '2026-11-30T00:00:00+00:00')""",
                (self.fact_a, self.fact_b),
            )

    def test_owner_sees_own_conflict_with_bodies(self):
        r = self.get("mentor", "/v12/conflicts?status=open")
        self.assertEqual(r.status_code, 200, r.text)
        items = r.json()["conflicts"]
        self.assertEqual(len(items), 1)
        self.assertIn(SECRET_A, r.text)

    def test_admin_sees_everything(self):
        r = self.get("admin", "/v12/conflicts?status=open")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["conflicts"]), 1)

    def test_isolated_tenant_gets_nothing(self):
        r = self.get("jarvis", "/v12/conflicts?status=open")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["conflicts"], [])
        self.assertNotIn(SECRET_A, r.text)
        self.assertNotIn(SECRET_B, r.text)
        self.assertNotIn(self.fact_a, r.text)

    def test_unrelated_principal_gets_nothing(self):
        r = self.get("quantmaster", "/v12/conflicts?status=open")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["conflicts"], [])
        self.assertNotIn(SECRET_A, r.text)


class TestGraphHistoryAcl(_Base):
    def setUp(self):
        super().setUp()
        with contextlib.closing(self.graph.connect()) as c:
            c.execute(
                """INSERT INTO graph_edges
                (relation_id, source_fact_id, target_type, target_id,
                 relation_type, status, valid_from, valid_until)
                VALUES ('r-197', ?, 'fact', ?, ?, 'active', '', '')""",
                (self.fact_a, self.fact_b, REL_TYPE),
            )
            c.commit()

    def _history(self, principal, entity_id=None):
        return self.get(
            principal, f"/v13/graph/history?entity_id={entity_id or self.fact_a}")

    def test_owner_sees_edges(self):
        r = self._history("mentor")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["edges"]), 1)

    def test_admin_sees_edges(self):
        r = self._history("admin")
        self.assertEqual(len(r.json()["edges"]), 1)

    def test_isolated_tenant_gets_no_edges(self):
        r = self._history("jarvis")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["edges"], [])
        self.assertNotIn(REL_TYPE, r.text)
        self.assertNotIn(self.fact_b, r.text)

    def test_unrelated_principal_gets_no_edges(self):
        r = self._history("quantmaster")
        self.assertEqual(r.json()["edges"], [])
        self.assertNotIn(REL_TYPE, r.text)

    def test_query_by_target_id_is_filtered_too(self):
        r = self._history("jarvis", entity_id=self.fact_b)
        self.assertEqual(r.json()["edges"], [])
        self.assertNotIn(self.fact_a, r.text)

    def test_denied_looks_same_as_nonexistent(self):
        denied = self._history("jarvis").json()
        missing = self._history("jarvis", entity_id="no-such-entity").json()
        self.assertEqual(denied["edges"], missing["edges"])
        self.assertEqual(set(denied), set(missing))


class TestConflictMutateAcl(_Base):
    """resolve/dismiss: same family as #94 (error text leaked fact ids, and any
    manage token could flip other principals' facts)."""

    def setUp(self):
        super().setUp()
        with self.store.transaction() as c:
            c.execute(
                """INSERT INTO conflict_resolutions
                (conflict_id, fact_id_a, fact_id_b, similarity, conflict_type,
                 status, created_at)
                VALUES ('c-197m', ?, ?, 0.9, 'near_duplicate', 'open',
                        '2026-11-30T00:00:00+00:00')""",
                (self.fact_a, self.fact_b),
            )

    def post(self, principal, action, body):
        return self.client.post(
            f"/v12/conflicts/c-197m/{action}", json=body,
            headers={"Authorization": f"Bearer {TOKENS[principal]}"})

    def _state(self):
        with self.store.transaction() as c:
            conflict = c.execute(
                "SELECT status FROM conflict_resolutions WHERE conflict_id='c-197m'"
            ).fetchone()["status"]
            facts = {r["fact_id"]: r["status"] for r in c.execute(
                "SELECT fact_id, status FROM facts").fetchall()}
        return conflict, facts

    def _assert_untouched(self):
        conflict, facts = self._state()
        self.assertEqual(conflict, "open")
        self.assertEqual(facts[self.fact_a], "active")
        self.assertEqual(facts[self.fact_b], "active")

    def test_foreign_resolve_wrong_winner_does_not_leak_ids(self):
        for who in ("jarvis", "quantmaster"):
            r = self.post(who, "resolve", {"winner_fact_id": "guess"})
            self.assertNotIn(self.fact_a, r.text, who)
            self.assertNotIn(self.fact_b, r.text, who)
            self.assertGreaterEqual(r.status_code, 400)
        self._assert_untouched()

    def test_foreign_resolve_cannot_flip_facts(self):
        for who in ("jarvis", "quantmaster"):
            r = self.post(who, "resolve", {"winner_fact_id": self.fact_a})
            self.assertGreaterEqual(r.status_code, 400, who)
        self._assert_untouched()

    def test_foreign_dismiss_cannot_close(self):
        for who in ("jarvis", "quantmaster"):
            r = self.post(who, "dismiss", {"reason": "x"})
            self.assertGreaterEqual(r.status_code, 400, who)
        self._assert_untouched()

    def test_denied_looks_same_as_nonexistent(self):
        denied = self.client.post(
            "/v12/conflicts/c-197m/dismiss", json={},
            headers={"Authorization": f"Bearer {TOKENS['jarvis']}"})
        missing = self.client.post(
            "/v12/conflicts/no-such/dismiss", json={},
            headers={"Authorization": f"Bearer {TOKENS['jarvis']}"})
        self.assertEqual(denied.status_code, missing.status_code)
        self.assertEqual(denied.json()["error"]["code"],
                         missing.json()["error"]["code"])

    def test_owner_can_resolve(self):
        r = self.post("mentor", "resolve", {"winner_fact_id": self.fact_a})
        self.assertEqual(r.status_code, 200, r.text)
        conflict, facts = self._state()
        self.assertEqual(conflict, "resolved")
        self.assertEqual(facts[self.fact_b], "disputed")

    def test_admin_can_dismiss(self):
        r = self.post("admin", "dismiss", {"reason": "ok"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._state()[0], "dismissed")


class TestFactReadNondisclosure(_Base):
    def test_get_timeline_and_verify_hide_foreign_fact_existence(self):
        fact_id = _fact(self.store, "mentor", SECRET_A)
        cases = (
            ("GET", f"/v8/facts/{fact_id}", None),
            ("GET", f"/v8/facts/{fact_id}/timeline", None),
            ("POST", "/v8/facts/verify", {"fact_ids": [fact_id]}),
        )
        for method, existing_url, body in cases:
            with self.subTest(method=method, path=existing_url.split("/")[-1]):
                request = self.client.get if method == "GET" else self.client.post
                denied = request(existing_url, json=body, headers={
                    "Authorization": f"Bearer {TOKENS['jarvis']}"}) if body is not None else request(
                        existing_url, headers={"Authorization": f"Bearer {TOKENS['jarvis']}"})
                missing_url = existing_url.replace(fact_id, "missing-fact-id")
                missing = request(missing_url, json={"fact_ids": ["missing-fact-id"]}, headers={
                    "Authorization": f"Bearer {TOKENS['jarvis']}"}) if method == "POST" else request(
                        missing_url, headers={"Authorization": f"Bearer {TOKENS['jarvis']}"})
                self.assertEqual(denied.status_code, 404, denied.text)
                self.assertEqual(denied.status_code, missing.status_code)
                self.assertEqual(denied.json()["error"]["code"], "not_found")
                self.assertEqual(denied.json()["error"]["code"], missing.json()["error"]["code"])
                self.assertEqual(denied.json()["error"]["message"], missing.json()["error"]["message"])
                self.assertNotEqual(denied.json()["error"]["request_id"],
                                    missing.json()["error"]["request_id"])
                if method == "GET":
                    self.assertEqual(denied.json()["error"]["message"], "resource not found")
                self.assertNotIn(fact_id, denied.text)

        # 拒绝审计由后台线程异步写入，先排空队列再数行。
        self.app.state.flush_denial_audits()
        with contextlib.closing(self.store.connect()) as connection:
            audit_count = connection.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action LIKE 'security.%' "
                "AND outcome='denied' AND actor_principal='jarvis'"
            ).fetchone()[0]
        self.assertGreaterEqual(audit_count, 3)


if __name__ == "__main__":
    unittest.main()
