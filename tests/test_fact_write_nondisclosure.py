# -*- coding: utf-8 -*-
"""Fact write/delete routes must not disclose whether a fact exists (1.10.0).

#114 made GET fact, timeline and verify answer 404 for both "missing" and
"exists but you cannot read it". The write-side routes (PATCH, tombstone,
restore, DELETE, v7 /delete, supersedes on create) still answered 404 for a
missing id and 403 for a foreign one, so any write/delete token could probe
for existence.

Pins:
- a caller who cannot read the fact gets the same 404 body as for a missing id,
  and the denial is audited;
- a caller who can read it but may not change it keeps the explicit 403;
- the owner can still restore its own tombstone (unreadable but deletable);
- nothing is written on any denied path.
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
from mimir_v8.learning import LearningService
from mimir_v8.query import QueryKernel
from mimir_v8.schema import CreateFact, TombstoneFact
from mimir_v8.store import CanonicalStore

SENTINEL = "WND-owner-only body 4b8e"
MISSING = "missing-fact-id"

TOKENS = {
    "mentor": "wnd-mentor-token",
    "jarvis": "wnd-jarvis-token",
    "quantmaster": "wnd-quantmaster-token",
    "admin": "wnd-admin-token",
}


def _fact(store, owner, content, *, domain="personal", fact_type="user_pref",
          visibility="owner_only"):
    return store.create_fact(CreateFact(
        content=content, summary=content[:40], owner_principal=owner,
        domain=domain, fact_type=fact_type,
        visibility=visibility, sensitivity="internal",
        egress_policy="local_only", human_status="confirmed",
    ), actor_principal=owner)


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.store = CanonicalStore(root / "canonical.db")
        token_path = root / "tokens.json"
        token_path.write_text(json.dumps({"principals": [
            {"id": pid,
             "token_sha256": hashlib.sha256(tok.encode("utf-8")).hexdigest(),
             "scopes": ["read", "write", "delete"],
             "roles": ["admin"] if pid == "admin" else [],
             "admin": pid == "admin"}
            for pid, tok in TOKENS.items()
        ]}), encoding="utf-8")
        context = ServiceContext(
            store=self.store, token_store=TokenStore(token_path),
            query=QueryKernel(self.store), learning=LearningService(self.store),
        )
        self.app = create_app(context)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        created = _fact(self.store, "mentor", SENTINEL)
        self.fact_id = created["fact_id"]
        self.version = self.store.get_fact(self.fact_id)["current_version"]

    def tearDown(self):
        self._tmp.cleanup()

    def call(self, principal, method, url, *, json_body=None, params=None):
        return self.client.request(
            method, url, json=json_body, params=params,
            headers={"Authorization": f"Bearer {TOKENS[principal]}"})

    def cases(self, fact_id):
        v = self.version
        return (
            ("PATCH", f"/v8/facts/{fact_id}",
             {"expected_version": v, "content": "probe"}, None),
            ("POST", f"/v8/facts/{fact_id}/tombstone",
             {"expected_version": v, "reason": "probe"}, None),
            ("POST", f"/v8/facts/{fact_id}/restore", {"reason": "probe"}, None),
            ("DELETE", f"/v8/facts/{fact_id}", None,
             {"expected_version": v, "reason": "probe"}),
            ("POST", "/delete", {"fact_id": fact_id, "expected_version": v}, None),
        )

    def snapshot(self):
        with contextlib.closing(self.store.connect()) as connection:
            return {
                "facts": [tuple(r) for r in connection.execute(
                    "SELECT fact_id, status, current_version FROM facts ORDER BY fact_id")],
                "versions": connection.execute(
                    "SELECT COUNT(*) FROM fact_versions").fetchone()[0],
            }

    def denied_audits(self, principal):
        # 拒绝审计由后台线程异步写入，先排空队列再数行。
        self.app.state.flush_denial_audits()
        with contextlib.closing(self.store.connect()) as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action LIKE 'security.%' "
                "AND outcome='denied' AND actor_principal=?", (principal,),
            ).fetchone()[0]


class TestWriteRoutesHideForeignFactExistence(_Base):
    def test_unreadable_fact_answers_exactly_like_a_missing_one(self):
        for principal in ("jarvis", "quantmaster"):
            before = self.snapshot()
            audits_before = self.denied_audits(principal)
            denied_cases = self.cases(self.fact_id)
            missing_cases = self.cases(MISSING)
            for (method, url, body, params), (_, murl, mbody, mparams) in zip(
                    denied_cases, missing_cases):
                with self.subTest(principal=principal, method=method, url=murl):
                    denied = self.call(principal, method, url, json_body=body, params=params)
                    missing = self.call(principal, method, murl, json_body=mbody, params=mparams)
                    self.assertEqual(denied.status_code, 404, denied.text)
                    self.assertEqual(missing.status_code, 404, missing.text)
                    d, m = denied.json()["error"], missing.json()["error"]
                    self.assertEqual(d["code"], "not_found")
                    self.assertEqual(d["code"], m["code"])
                    self.assertEqual(d["message"], "resource not found")
                    self.assertEqual(d["message"], m["message"])
                    self.assertEqual(set(d), set(m))
                    self.assertNotIn(self.fact_id, denied.text)
                    self.assertNotIn(SENTINEL, denied.text)
                    self.assertNotIn(MISSING, missing.text)
            self.assertEqual(self.snapshot(), before)
            self.assertGreaterEqual(
                self.denied_audits(principal) - audits_before, len(denied_cases))

    def test_supersedes_on_create_hides_foreign_fact_existence(self):
        def create(target):
            return self.call("jarvis", "POST", "/v8/facts", json_body={
                "content": "replacement", "summary": "replacement",
                "owner_principal": "jarvis", "domain": "personal",
                "fact_type": "user_pref", "visibility": "owner_only",
                "sensitivity": "internal", "egress_policy": "local_only",
                "supersedes": [target],
            })
        before = self.snapshot()
        denied, missing = create(self.fact_id), create(MISSING)
        self.assertEqual(denied.status_code, 404, denied.text)
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertEqual(denied.json()["error"]["message"],
                         missing.json()["error"]["message"])
        self.assertNotIn(self.fact_id, denied.text)
        self.assertEqual(self.snapshot(), before)


class TestLearningRoutesHideForeignFactExistence(_Base):
    def test_forget_correct_feedback_answer_like_missing(self):
        def bodies(fact_id):
            v = self.version
            return (
                ("/v8/learning/forget", {"fact_id": fact_id, "expected_version": v,
                                         "reason": "probe", "idempotency_key": "wnd-f"}),
                ("/v8/learning/correct", {"fact_id": fact_id, "expected_version": v,
                                          "corrected_content": "probe", "reason": "probe",
                                          "idempotency_key": "wnd-c"}),
                ("/v8/learning/feedback", {"fact_id": fact_id, "feedback_type": "useful",
                                           "feedback_text": "probe", "idempotency_key": "wnd-b"}),
            )
        before = self.snapshot()
        for (url, body), (_, mbody) in zip(bodies(self.fact_id), bodies(MISSING)):
            with self.subTest(url=url):
                denied = self.call("jarvis", "POST", url, json_body=body)
                missing = self.call("jarvis", "POST", url, json_body=mbody)
                self.assertEqual(denied.status_code, 404, denied.text)
                self.assertEqual(missing.status_code, 404, missing.text)
                self.assertEqual(denied.json()["error"]["message"], "resource not found")
                self.assertEqual(denied.json()["error"]["message"],
                                 missing.json()["error"]["message"])
                self.assertNotIn(self.fact_id, denied.text)
                self.assertNotIn(SENTINEL, denied.text)
        self.assertEqual(self.snapshot(), before)


class TestReadableButNotWritableKeeps403(_Base):
    def test_shared_reference_fact_is_403_not_404(self):
        shared = _fact(self.store, "mentor", "shared infra reference",
                       domain="infrastructure", fact_type="reference",
                       visibility="shared")["fact_id"]
        self.assertTrue(self.store.can_read(shared, "quantmaster"))
        version = self.store.get_fact(shared)["current_version"]
        response = self.call("quantmaster", "PATCH", f"/v8/facts/{shared}",
                             json_body={"expected_version": version, "content": "x"})
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["error"]["code"], "owner_boundary")
        self.assertEqual(self.store.get_fact(shared)["current_version"], version)


class TestOwnerAndAdminUnchanged(_Base):
    def test_owner_can_tombstone_and_restore_its_own_fact(self):
        r = self.call("mentor", "POST", f"/v8/facts/{self.fact_id}/tombstone",
                      json_body={"expected_version": self.version, "reason": "t"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.store.get_fact(self.fact_id)["status"], "tombstoned")
        r = self.call("mentor", "POST", f"/v8/facts/{self.fact_id}/restore",
                      json_body={"reason": "r"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.store.get_fact(self.fact_id)["status"], "active")

    def test_foreign_tombstone_restore_is_hidden(self):
        self.store.tombstone_fact(
            TombstoneFact(fact_id=self.fact_id, expected_version=self.version,
                          reason="t"), actor_principal="mentor")
        denied = self.call("jarvis", "POST", f"/v8/facts/{self.fact_id}/restore",
                           json_body={"reason": "r"})
        missing = self.call("jarvis", "POST", f"/v8/facts/{MISSING}/restore",
                            json_body={"reason": "r"})
        self.assertEqual(denied.status_code, 404, denied.text)
        self.assertEqual(denied.json()["error"]["message"],
                         missing.json()["error"]["message"])
        self.assertEqual(self.store.get_fact(self.fact_id)["status"], "tombstoned")

    def test_admin_can_update_foreign_fact(self):
        r = self.call("admin", "PATCH", f"/v8/facts/{self.fact_id}",
                      json_body={"expected_version": self.version, "content": "admin edit"})
        self.assertEqual(r.status_code, 200, r.text)


if __name__ == "__main__":
    unittest.main()
