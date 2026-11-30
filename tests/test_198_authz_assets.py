# -*- coding: utf-8 -*-
"""/v12/facts/{id}/assets read ACL, fact-level write auth, asset_ref hygiene (#96), 1.9.6.

Read had no can_read, write only needed ``manage`` (any principal could attach
to another principal's fact), and asset_ref went unescaped into Obsidian embed
syntax. Pins: owner/admin keep working; every other caller gets an empty list
(same shape as an unknown fact) and cannot attach; refs that could break out of
an embed are rejected.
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
from mimir_v8.query import QueryKernel
from mimir_v8.schema import CreateFact
from mimir_v8.store import CanonicalStore

REF = "images/secret-diagram-3b7c.png"
TOKENS = {
    "mentor": "p198-mentor-token",
    "jarvis": "p198-jarvis-token",
    "quantmaster": "p198-quantmaster-token",
    "admin": "p198-admin-token",
}


class TestFactAssetsAcl(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.store = CanonicalStore(root / "canonical.db")
        token_path = root / "tokens.json"
        token_path.write_text(json.dumps({"principals": [
            {"id": pid,
             "token_sha256": hashlib.sha256(tok.encode("utf-8")).hexdigest(),
             "scopes": ["read", "write", "manage"],
             "roles": ["admin"] if pid == "admin" else [],
             "admin": pid == "admin"}
            for pid, tok in TOKENS.items()]}), encoding="utf-8")
        ctx = ServiceContext(store=self.store, token_store=TokenStore(token_path),
                             query=QueryKernel(self.store))
        self.client = TestClient(create_app(ctx), raise_server_exceptions=False)
        self.fact = self.store.create_fact(CreateFact(
            content="owner fact with a publishable diagram", summary="diagram fact",
            owner_principal="mentor", domain="personal", fact_type="user_pref",
            visibility="shared", sensitivity="internal",
            egress_policy="external_allowed", human_status="confirmed",
        ), actor_principal="mentor")["fact_id"]

    def tearDown(self):
        self._tmp.cleanup()

    def h(self, who):
        return {"Authorization": f"Bearer {TOKENS[who]}"}

    def attach(self, who, ref=REF, fact=None, kind="file"):
        return self.client.post(
            f"/v12/facts/{fact or self.fact}/assets",
            json={"asset_kind": kind, "asset_ref": ref}, headers=self.h(who))

    def listing(self, who, fact=None):
        return self.client.get(
            f"/v12/facts/{fact or self.fact}/assets", headers=self.h(who))

    def _rows(self):
        with self.store.transaction() as c:
            return c.execute("SELECT COUNT(*) FROM fact_assets").fetchone()[0]

    def test_owner_attaches_and_lists(self):
        self.assertEqual(self.attach("mentor").status_code, 200)
        r = self.listing("mentor")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(REF, r.text)

    def test_admin_attaches_and_lists(self):
        self.assertEqual(self.attach("admin").status_code, 200)
        self.assertIn(REF, self.listing("admin").text)

    def test_foreign_list_is_empty(self):
        self.attach("mentor")
        for who in ("jarvis", "quantmaster"):
            r = self.listing(who)
            self.assertEqual(r.status_code, 200, who)
            self.assertEqual(r.json()["assets"], [], who)
            self.assertNotIn(REF, r.text, who)

    def test_foreign_list_same_shape_as_unknown_fact(self):
        self.attach("mentor")
        denied = self.listing("jarvis").json()
        missing = self.listing("jarvis", fact="no-such-fact").json()
        self.assertEqual(denied["assets"], missing["assets"])
        self.assertEqual(set(denied), set(missing))

    def test_foreign_attach_rejected_and_nothing_written(self):
        for who in ("jarvis", "quantmaster"):
            r = self.attach(who)
            self.assertGreaterEqual(r.status_code, 400, who)
        self.assertEqual(self._rows(), 0)

    def test_foreign_attach_looks_like_unknown_fact(self):
        denied = self.attach("jarvis")
        missing = self.attach("jarvis", fact="no-such-fact")
        self.assertEqual(denied.status_code, missing.status_code)
        self.assertEqual(denied.json()["error"]["code"], missing.json()["error"]["code"])
        self.assertNotIn(self.fact, denied.text.replace("unknown fact: " + self.fact, ""))

    def test_all_visibility_fact_stays_readable_to_authenticated(self):
        """visibility='all' facts carry an authenticated-role read grant by
        design; the list stays readable for them, but attaching still needs write."""
        fid = self.store.create_fact(CreateFact(
            content="public-ish fact with diagram", summary="public fact",
            owner_principal="mentor", domain="personal", fact_type="user_pref",
            visibility="all", sensitivity="internal",
            egress_policy="external_allowed", human_status="confirmed",
        ), actor_principal="mentor")["fact_id"]
        self.assertEqual(self.attach("mentor", fact=fid).status_code, 200)
        self.assertIn(REF, self.listing("quantmaster", fact=fid).text)
        self.assertGreaterEqual(self.attach("quantmaster", fact=fid).status_code, 400)

    def test_embed_breakout_refs_rejected(self):
        for bad in ("x]]![[y", "a[[b", "line1\nline2", "a\rb", "nul\x00byte"):
            r = self.attach("mentor", ref=bad)
            self.assertEqual(r.status_code, 409, repr(bad))
        self.assertEqual(self._rows(), 0)

    def test_normal_url_and_relative_path_still_ok(self):
        for good in ("https://example.com/a.png", "images/a b.png"):
            self.assertEqual(self.attach("mentor", ref=good).status_code, 200, good)


if __name__ == "__main__":
    unittest.main()
