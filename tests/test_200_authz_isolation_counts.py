# -*- coding: utf-8 -*-
"""Isolated-tenant wall must cover existence and scale, not just bodies (#100), 1.9.6.

/v8/learning/status counted the whole store; /v12/crystals, /v14/skills/candidates
and /v11/code/* returned fleet-wide rows. Pins: counts equal each caller's own
visible set (admin sees all); tables without an owner column return nothing to
an isolated tenant while fleet principals keep their current view.
"""
from __future__ import annotations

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
from mimir_v8.candidates import CandidateService, CreateCandidate
from mimir_v8.query import QueryKernel
from mimir_v8.store import CanonicalStore

TOKENS = {
    "mentor": "p200-mentor-token",
    "jarvis": "p200-jarvis-token",
    "admin": "p200-admin-token",
}


class TestIsolationCounts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.store = CanonicalStore(root / "canonical.db")
        token_path = root / "tokens.json"
        token_path.write_text(json.dumps({"principals": [
            {"id": pid,
             "token_sha256": hashlib.sha256(tok.encode("utf-8")).hexdigest(),
             "scopes": ["read", "review"],
             "roles": ["admin"] if pid == "admin" else [],
             "admin": pid == "admin"}
            for pid, tok in TOKENS.items()]}), encoding="utf-8")
        ctx = ServiceContext(store=self.store, token_store=TokenStore(token_path),
                             query=QueryKernel(self.store),
                             candidates=CandidateService(self.store))
        self.client = TestClient(create_app(ctx), raise_server_exceptions=False)
        svc = CandidateService(self.store)
        for owner, n in (("mentor", 2), ("jarvis", 1)):
            for i in range(n):
                svc.create_candidate(CreateCandidate(
                    content=f"{owner} candidate {i} about deploy windows",
                    summary=f"{owner} {i}", proposed_owner_principal=owner,
                    proposed_domain="knowledge", proposed_fact_type="reference",
                    source_id=None, source_hash=None,
                    idempotency_key=f"c200-{owner}-{i}",
                ), actor_principal=owner)
        from mimir_v8.symbolic_memory import SymbolicMemoryService
        SymbolicMemoryService(self.store)  # creates code_symbols on first use
        with self.store.transaction() as c:
            c.execute(
                """INSERT INTO crystal_candidates
                (candidate_id, topic, domain, freq, sample_ids, suggestion,
                 reason, status, created_at)
                VALUES ('cr-200', 'deploy windows', 'knowledge', 3, '[]',
                        'Prefer off-peak', 'seen 3x', 'candidate',
                        '2026-11-30T00:00:00+00:00')""")
            c.execute(
                """INSERT INTO code_symbols
                (symbol_id, symbol_name, symbol_kind, file_path, indexed_at)
                VALUES ('sym-200', 'fleet_secret_fn200', 'function', 'a.py',
                        '2026-11-30T00:00:00+00:00')""")

    def tearDown(self):
        self._tmp.cleanup()

    def get(self, who, url):
        return self.client.get(
            url, headers={"Authorization": f"Bearer {TOKENS[who]}"})

    def _total(self, who):
        r = self.get(who, "/v8/learning/status")
        self.assertEqual(r.status_code, 200, r.text)
        return sum(r.json()["candidates"].values())

    def test_candidate_counts_match_each_callers_visible_set(self):
        self.assertEqual(self._total("admin"), 3)
        self.assertEqual(self._total("mentor"), 2)
        self.assertEqual(self._total("jarvis"), 1)

    def test_isolated_tenant_gets_no_crystals(self):
        r = self.get("jarvis", "/v12/crystals?status=candidate")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["candidates"], [])

    def test_fleet_principal_still_sees_crystals(self):
        r = self.get("mentor", "/v12/crystals?status=candidate")
        self.assertEqual(len(r.json()["candidates"]), 1)

    def test_isolated_tenant_gets_no_skill_candidates(self):
        r = self.get("jarvis", "/v14/skills/candidates")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["candidates"], [])

    def test_isolated_tenant_gets_no_code_graph(self):
        r = self.get("jarvis", "/v11/code/search?q=fleet_secret")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["count"], 0)
        self.assertNotIn("fleet_secret_fn200", r.text)
        imp = self.get("jarvis", "/v11/code/impact/sym-200")
        self.assertNotIn("fleet_secret_fn200", imp.text)

    def test_fleet_principal_still_sees_code_graph(self):
        r = self.get("mentor", "/v11/code/search?q=fleet_secret")
        self.assertEqual(r.json()["count"], 1)


if __name__ == "__main__":
    unittest.main()
