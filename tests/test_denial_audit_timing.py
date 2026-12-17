# -*- coding: utf-8 -*-
"""Denied fact access must not be slower than a missing fact (1.10.1 #3).

#114/#119 made "exists but unreadable" answer the same 404 as "missing". The
denied path still wrote its audit row *before* answering (a BEGIN IMMEDIATE
transaction and commit), the missing path wrote nothing, so response time told
a caller which case it was. The denial audit must now be written after the
response has been sent. The audit row must still exist.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import TokenStore
from mimir_v8.learning import LearningService
from mimir_v8.query import QueryKernel
from mimir_v8.schema import CreateFact
from mimir_v8.store import CanonicalStore

TOKENS = {"mentor": "adt-mentor-token", "jarvis": "adt-jarvis-token"}
MISSING = "missing-fact-id"


class _Probe:
    """ASGI wrapper that records when the final response body leaves the app."""

    def __init__(self, app, events):
        self.app = app
        self.events = events

    async def __call__(self, scope, receive, send):
        async def spy(message):
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.events.append("response_done")
            await send(message)

        await self.app(scope, receive, spy)


class TestDenialAuditAfterResponse(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.store = CanonicalStore(root / "canonical.db")
        token_path = root / "tokens.json"
        token_path.write_text(json.dumps({"principals": [
            {"id": pid, "token_sha256": hashlib.sha256(tok.encode()).hexdigest(),
             "scopes": ["read", "write", "delete"], "roles": [], "admin": False}
            for pid, tok in TOKENS.items()
        ]}), encoding="utf-8")
        context = ServiceContext(
            store=self.store, token_store=TokenStore(token_path),
            query=QueryKernel(self.store), learning=LearningService(self.store),
        )
        self.events: list[str] = []
        app = self.app = create_app(context)
        self.client = TestClient(_Probe(app, self.events), raise_server_exceptions=False)
        created = self.store.create_fact(CreateFact(
            content="adt owner-only body", summary="adt", owner_principal="mentor",
            domain="personal", fact_type="user_pref", visibility="owner_only",
            sensitivity="internal", egress_policy="local_only", human_status="confirmed",
        ), actor_principal="mentor")
        self.fact_id = created["fact_id"]
        self.version = self.store.get_fact(self.fact_id)["current_version"]
        real = self.store.write_audit

        def spy_audit(*args, **kwargs):
            self.events.append("audit")
            return real(*args, **kwargs)

        patcher = mock.patch.object(self.store, "write_audit", side_effect=spy_audit)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def call(self, method, url, *, body=None, params=None):
        self.events.clear()
        return self.client.request(
            method, url, json=body, params=params,
            headers={"Authorization": f"Bearer {TOKENS['jarvis']}"})

    def cases(self, fact_id):
        v = self.version
        return (
            ("GET", f"/v8/facts/{fact_id}", None, None),
            ("PATCH", f"/v8/facts/{fact_id}", {"expected_version": v, "content": "probe"}, None),
            ("POST", f"/v8/facts/{fact_id}/tombstone", {"expected_version": v, "reason": "probe"}, None),
            ("DELETE", f"/v8/facts/{fact_id}", None, {"expected_version": v, "reason": "probe"}),
        )

    def denied_audit_rows(self):
        with contextlib.closing(self.store.connect()) as c:
            return c.execute(
                "SELECT COUNT(*) FROM audit_log WHERE action LIKE 'security.%' "
                "AND outcome='denied' AND actor_principal='jarvis'").fetchone()[0]

    def test_denied_audit_is_written_after_the_response(self):
        for method, url, body, params in self.cases(self.fact_id):
            with self.subTest(method=method, url=url):
                before = self.denied_audit_rows()
                resp = self.call(method, url, body=body, params=params)
                self.assertEqual(resp.status_code, 404, resp.text)
                self.app.state.flush_denial_audits()
                self.assertIn("audit", self.events, "denial must still be audited")
                self.assertLess(
                    self.events.index("response_done"), self.events.index("audit"),
                    f"audit written before the response was sent: {self.events}")
                self.assertEqual(self.denied_audit_rows() - before, 1)

    def test_writer_survives_a_failed_audit_write(self):
        inner = self.store.write_audit
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return inner(*args, **kwargs)

        with mock.patch.object(self.store, "write_audit", side_effect=flaky):
            for _ in range(2):
                self.call("GET", f"/v8/facts/{self.fact_id}")
            self.app.state.flush_denial_audits()
        self.assertEqual(self.denied_audit_rows(), 1, "second audit must still be written")

    def test_missing_fact_writes_no_audit(self):
        for method, url, body, params in self.cases(MISSING):
            with self.subTest(method=method, url=url):
                resp = self.call(method, url, body=body, params=params)
                self.assertEqual(resp.status_code, 404, resp.text)
                self.assertNotIn("audit", self.events)

    def test_denied_and_missing_bodies_still_identical(self):
        for (m, u, b, p), (_, mu, mb, mp) in zip(self.cases(self.fact_id), self.cases(MISSING)):
            with self.subTest(method=m):
                denied = self.call(m, u, body=b, params=p)
                missing = self.call(m, mu, body=mb, params=mp)
                self.assertEqual(denied.status_code, missing.status_code)
                d, x = denied.json(), missing.json()
                d["error"].pop("request_id", None)
                x["error"].pop("request_id", None)
                self.assertEqual(d, x)


if __name__ == "__main__":
    unittest.main()
