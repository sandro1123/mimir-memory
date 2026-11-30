# -*- coding: utf-8 -*-
"""Owner boundary on fast_track and crystals/approve (#99), 1.9.6.

``/v10/candidates/{id}/fast_track`` skipped require_candidate_owner, and
``/v12/crystals/{id}/approve`` accepted any ``owner_principal`` (no can_act_as)
and silently rewrote unregistered owners to ``mentor``. Pins: owner and admin
keep working; a foreign manage token cannot act on another principal's
candidate or create facts in another principal's name; an unregistered owner
is refused instead of being re-attributed.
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
    "mentor": "p199-mentor-token",
    "quantmaster": "p199-quantmaster-token",
    "admin": "p199-admin-token",
}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.store = CanonicalStore(root / "canonical.db")
        token_path = root / "tokens.json"
        token_path.write_text(json.dumps({"principals": [
            {"id": pid,
             "token_sha256": hashlib.sha256(tok.encode("utf-8")).hexdigest(),
             "scopes": ["read", "write", "manage", "review", "ingest"],
             "roles": ["admin"] if pid == "admin" else [],
             "admin": pid == "admin"}
            for pid, tok in TOKENS.items()]}), encoding="utf-8")
        ctx = ServiceContext(store=self.store, token_store=TokenStore(token_path),
                             query=QueryKernel(self.store),
                             candidates=CandidateService(self.store))
        self.client = TestClient(create_app(ctx), raise_server_exceptions=False)

    def tearDown(self):
        self._tmp.cleanup()

    def post(self, who, url, body=None):
        return self.client.post(
            url, json=body or {},
            headers={"Authorization": f"Bearer {TOKENS[who]}"})


class TestFastTrackOwner(_Base):
    def setUp(self):
        super().setUp()
        res = CandidateService(self.store).create_candidate(CreateCandidate(
            content="mentor's candidate fact about deploy windows",
            summary="deploy windows", proposed_owner_principal="mentor",
            proposed_domain="knowledge", proposed_fact_type="reference",
            source_id=None, source_hash=None, idempotency_key="cand-199",
        ), actor_principal="mentor")
        self.cid = res["candidate_id"]

    def _status(self):
        with self.store.transaction() as c:
            return c.execute(
                "SELECT status FROM candidate_facts WHERE candidate_id=?",
                (self.cid,)).fetchone()["status"]

    def test_foreign_manage_token_is_refused(self):
        before = self._status()
        r = self.post("quantmaster", f"/v10/candidates/{self.cid}/fast_track", {})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self._status(), before)

    def test_owner_is_not_refused(self):
        r = self.post("mentor", f"/v10/candidates/{self.cid}/fast_track", {})
        self.assertNotEqual(r.status_code, 403, r.text)

    def test_admin_is_not_refused(self):
        r = self.post("admin", f"/v10/candidates/{self.cid}/fast_track", {})
        self.assertNotEqual(r.status_code, 403, r.text)


class TestCrystalApproveOwner(_Base):
    def setUp(self):
        super().setUp()
        with self.store.transaction() as c:
            c.execute(
                """INSERT INTO crystal_candidates
                (candidate_id, topic, domain, freq, sample_ids, suggestion,
                 reason, status, created_at)
                VALUES ('cr-199', 'deploy windows', 'knowledge', 3, '[]',
                        'Prefer off-peak deploy windows', 'seen 3x',
                        'candidate', '2026-11-30T00:00:00+00:00')""")

    def _cand_status(self):
        with self.store.transaction() as c:
            return c.execute(
                "SELECT status, crystal_fact_id FROM crystal_candidates "
                "WHERE candidate_id='cr-199'").fetchone()

    def _fact_owner(self, fact_id):
        with self.store.transaction() as c:
            return c.execute("SELECT owner_principal FROM facts WHERE fact_id=?",
                             (fact_id,)).fetchone()["owner_principal"]

    def test_cannot_approve_in_another_principals_name(self):
        r = self.post("quantmaster", "/v12/crystals/cr-199/approve",
                      {"owner_principal": "mentor"})
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(self._cand_status()["status"], "candidate")

    def test_unregistered_owner_is_refused_not_rewritten(self):
        r = self.post("admin", "/v12/crystals/cr-199/approve",
                      {"owner_principal": "ghost-not-registered"})
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self._cand_status()["status"], "candidate")

    def test_self_approve_keeps_caller_as_owner(self):
        r = self.post("quantmaster", "/v12/crystals/cr-199/approve")
        self.assertEqual(r.status_code, 200, r.text)
        fid = self._cand_status()["crystal_fact_id"]
        self.assertEqual(self._fact_owner(fid), "quantmaster")

    def test_omitted_owner_from_admin_defaults_to_mentor(self):
        r = self.post("admin", "/v12/crystals/cr-199/approve")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self._fact_owner(self._cand_status()["crystal_fact_id"]), "mentor")

    def test_admin_may_approve_for_a_registered_owner(self):
        r = self.post("admin", "/v12/crystals/cr-199/approve",
                      {"owner_principal": "mentor"})
        self.assertEqual(r.status_code, 200, r.text)
        fid = self._cand_status()["crystal_fact_id"]
        self.assertEqual(self._fact_owner(fid), "mentor")


if __name__ == "__main__":
    unittest.main()
