# -*- coding: utf-8 -*-
"""1.10 B：/v8/query 的 include_pending。

待审候选（human_review 等）和当天对话此前查不到：一条记忆要等审核通过才可见，
当天刚说过的事 agent 也问不出来。打开 include_pending 后，在 results 之外另给
一个 pending 段，每条带 status=pending 或 source=conversation。

约束：
- 默认关闭，关闭时响应与 1.9.6 一致（没有 pending 键）。
- 每条都走与正式事实相同的读规则：本人/别名、TEAM_READ_SHARE（非 restricted）、
  技术域共享；隔离租户墙（jarvis）任何共享都不能跨。候选与对话没有 grants，
  所以只看默认规则。
"""
from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import TokenStore
from mimir_v8.egress_guard import EgressPolicy
from mimir_v8 import pending_recall
from mimir_v8.pending_recall import MAX_TERMS, PENDING_WINDOW_HOURS, _terms, default_read_allowed
from mimir_v8.query import QueryKernel
from mimir_v8.schema import CreateFact, register_agent, reset_dynamic_registry
from mimir_v8.store import CanonicalStore, new_id

PRINCIPALS = ("thor", "odin", "brokkr", "jarvis", "admin")
WORD = "蓝鲸迁移窗口"


def _ago(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _candidate(store, owner, *, status="human_review", domain="system",
               fact_type="project_config", sensitivity="internal", text=None) -> str:
    cid = new_id()
    now = _ago(1)
    with store.transaction() as c:
        c.execute(
            """INSERT INTO candidate_facts(candidate_id,status,content,summary,
            proposed_owner_principal,proposed_domain,proposed_fact_type,proposed_visibility,
            proposed_sensitivity,proposed_egress_policy,uncertainty_json,proposed_by,
            created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cid, status, text or f"{owner} 的{WORD}定在周五", text or f"{owner} {WORD}", owner,
             domain, fact_type, "owner_only", sensitivity, "local_only", "[]",
             "service:test", now, now),
        )
    return cid


def _message(store, owner, *, hours_ago=1.0, category="conversation", text=None) -> str:
    sid, mid = new_id(), new_id()
    with store.transaction() as c:
        c.execute(
            """INSERT INTO conversation_sources(source_id,connector_type,connector_id,source_hash,
            owner_principal,retention_class,memory_mode,source_category,ingested_at,metadata_json)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (sid, "external_agent", "test", new_id(), owner, "standard", "observe",
             category, _ago(hours_ago), "{}"),
        )
        c.execute(
            """INSERT INTO conversation_messages(message_id,source_id,ordinal,role,content_redacted,
            content_hash,redaction_applied,created_at,metadata_json) VALUES(?,?,?,?,?,?,?,?,?)""",
            (mid, sid, 0, "user", text or f"{owner} 对话：{WORD}改到下周", new_id(), 0,
             _ago(hours_ago), "{}"),
        )
    return mid


class _Fixture:
    def __init__(self, root: Path):
        self.store = CanonicalStore(root / "canonical.db")
        token_path = root / "tokens.json"
        token_path.write_text(json.dumps({"principals": [
            {"id": pid, "token_sha256": hashlib.sha256(f"t205-{pid}".encode()).hexdigest(),
             "scopes": ["read"], "roles": ["admin"] if pid == "admin" else [],
             "admin": pid == "admin"} for pid in PRINCIPALS]}), encoding="utf-8")
        ctx = ServiceContext(store=self.store, token_store=TokenStore(token_path),
                             query=QueryKernel(self.store))
        self.client = TestClient(create_app(ctx), raise_server_exceptions=False)

    def query(self, who, **body):
        resp = self.client.post("/v8/query", json={"text": WORD, **body},
                                headers={"Authorization": f"Bearer t205-{who}"})
        assert resp.status_code == 200, resp.text
        return resp.json()


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fx = _Fixture(Path(self._tmp.name))
        self.store = self.fx.store

    def tearDown(self):
        self._tmp.cleanup()

    def pending_ids(self, who, **body):
        items = self.fx.query(who, include_pending=True, **body)["pending"]["items"]
        return {i.get("candidate_id") or i.get("message_id") for i in items}


class TestOffIsUnchanged(_Base):
    def test_default_and_explicit_false_have_no_pending_key(self):
        _candidate(self.store, "thor")
        _message(self.store, "thor")
        default = self.fx.query("thor")
        explicit = self.fx.query("thor", include_pending=False)
        self.assertNotIn("pending", default)
        self.assertEqual(default.keys(), explicit.keys())
        self.assertEqual(default["results"], explicit["results"])


class TestPendingVisibility(_Base):
    def test_own_and_team_items_are_marked(self):
        own = _candidate(self.store, "thor")
        team = _candidate(self.store, "odin")
        msg_own = _message(self.store, "thor")
        msg_team = _message(self.store, "odin")
        body = self.fx.query("thor", include_pending=True)
        items = {i.get("candidate_id") or i.get("message_id"): i for i in body["pending"]["items"]}
        self.assertEqual(set(items), {own, team, msg_own, msg_team})
        self.assertEqual(items[own]["status"], "pending")
        self.assertEqual(items[own]["review_status"], "human_review")
        self.assertEqual(items[msg_team]["source"], "conversation")
        self.assertEqual(body["pending"]["window_hours"], PENDING_WINDOW_HOURS)

    def test_resolved_restricted_old_and_non_conversation_are_excluded(self):
        for status in ("committed", "rejected", "auto_rejected", "approved"):
            _candidate(self.store, "thor", status=status)
        _candidate(self.store, "odin", sensitivity="restricted")
        _message(self.store, "thor", hours_ago=PENDING_WINDOW_HOURS + 1)
        _message(self.store, "thor", category="external_info")
        self.assertEqual(self.pending_ids("thor"), set())

    def test_owner_sees_own_restricted_candidate(self):
        cid = _candidate(self.store, "thor", sensitivity="restricted")
        self.assertEqual(self.pending_ids("thor"), {cid})

    def test_no_team_share_means_no_conversations(self):
        _message(self.store, "thor")
        _candidate(self.store, "thor")
        self.assertEqual(self.pending_ids("brokkr"), set())

    def test_technical_domain_candidate_is_shared_like_a_fact(self):
        cid = _candidate(self.store, "thor", domain="infrastructure", fact_type="reference")
        self.assertEqual(self.pending_ids("brokkr"), {cid})

    def test_unrelated_text_does_not_match(self):
        _candidate(self.store, "thor", text="完全无关的内容")
        _message(self.store, "thor", text="另一段无关的话")
        self.assertEqual(self.pending_ids("thor"), set())

    def test_limit_and_filters(self):
        for _ in range(3):
            _candidate(self.store, "thor")
        _message(self.store, "thor")
        self.assertEqual(len(self.pending_ids("thor", limit=2)), 2)
        only_odin = self.pending_ids("thor", owner_principal="odin")
        self.assertEqual(only_odin, set())
        # a domain filter keeps candidates of that domain and drops conversations
        items = self.fx.query("thor", include_pending=True, domain="system")["pending"]["items"]
        self.assertEqual({i["kind"] for i in items}, {"candidate"})

    def test_admin_sees_everything_pending(self):
        ids = {_candidate(self.store, "jarvis"), _message(self.store, "brokkr"),
               _candidate(self.store, "odin", sensitivity="restricted")}
        self.assertEqual(self.pending_ids("admin"), ids)


class TestIsolationWall(_Base):
    def test_jarvis_sees_no_fleet_items_even_technical(self):
        _candidate(self.store, "thor", domain="infrastructure", fact_type="reference")
        _candidate(self.store, "odin")
        _message(self.store, "thor")
        own = _candidate(self.store, "jarvis")
        self.assertEqual(self.pending_ids("jarvis"), {own})

    def test_fleet_sees_no_jarvis_items(self):
        _candidate(self.store, "jarvis", domain="infrastructure", fact_type="reference")
        _message(self.store, "jarvis")
        for who in ("thor", "odin", "brokkr"):
            self.assertEqual(self.pending_ids(who), set(), who)


class TestRuleParityWithFacts(unittest.TestCase):
    """default_read_allowed must agree with store.can_read for facts without grants."""

    def tearDown(self):
        reset_dynamic_registry()

    def test_matrix(self):
        for agent in ("thor", "odin", "brokkr", "jarvis"):
            register_agent(agent)
        with tempfile.TemporaryDirectory() as tmp:
            store = CanonicalStore(Path(tmp) / "canonical.db")
            cases = itertools.product(
                ("thor", "odin", "mentor", "brokkr", "jarvis"),
                (("infrastructure", "reference"), ("system", "project_config"),
                 ("knowledge", "learning")),
                ("internal", "restricted"),
            )
            for owner, (domain, fact_type), sensitivity in cases:
                fid = store.create_fact(CreateFact(
                    content=f"{owner} {domain} {sensitivity}", summary="m",
                    owner_principal=owner, domain=domain, fact_type=fact_type,
                    visibility="owner_only", sensitivity=sensitivity,
                    egress_policy="local_only", human_status="confirmed",
                ), actor_principal=owner)["fact_id"]
                for reader in ("thor", "odin", "heimdallr", "brokkr", "jarvis"):
                    with self.subTest(owner=owner, reader=reader, domain=domain,
                                      sensitivity=sensitivity):
                        self.assertEqual(
                            default_read_allowed(reader, owner, sensitivity=sensitivity,
                                                 domain=domain, fact_type=fact_type),
                            store.can_read(fid, reader),
                        )


class TestPendingEgress(_Base):
    def test_external_channels_drop_local_candidates_and_conversations(self):
        candidate_id = _candidate(self.store, "thor")
        message_id = _message(self.store, "thor")
        brokkr_candidate = _candidate(self.store, "brokkr")
        brokkr_message = _message(self.store, "brokkr")
        self.fx.client.app.state.context.query.egress_policy = EgressPolicy(
            channels={"thor": "external_thirdparty", "brokkr": "external_thirdparty"}
        )

        for principal in ("thor", "brokkr"):
            response = self.fx.query(
                principal, include_pending=True, use_egress_guard=True,
                channel="external_thirdparty",
            )
            items = response["pending"]["items"]
            ids = {item.get("candidate_id") or item.get("message_id") for item in items}
            self.assertEqual(ids, set())
            self.assertNotIn(candidate_id, ids)
            self.assertNotIn(message_id, ids)
            self.assertNotIn(brokkr_candidate, ids)
            self.assertNotIn(brokkr_message, ids)
            self.assertFalse(any(item["kind"] == "conversation" for item in items))

    def test_none_and_local_offline_keep_legacy_pending_visibility(self):
        candidate_id = _candidate(self.store, "thor")
        message_id = _message(self.store, "thor")
        self.fx.client.app.state.context.query.egress_policy = EgressPolicy(
            channels={"thor": "local_offline"}
        )
        for body in ({"include_pending": True},
                     {"include_pending": True, "channel": "local_offline",
                      "use_egress_guard": True}):
            items = self.fx.query("thor", **body)["pending"]["items"]
            ids = {item.get("candidate_id") or item.get("message_id") for item in items}
            self.assertIn(candidate_id, ids)
            self.assertIn(message_id, ids)


if __name__ == "__main__":
    unittest.main()


class TestBoundedWork(_Base):
    """Review HIGH: the returned count was capped but the scan and scoring were not."""

    def test_long_query_expands_to_bounded_terms(self):
        self.assertLessEqual(len(_terms("迁" * 5000 + "移" * 5000)), MAX_TERMS)
        self.assertLessEqual(len(_terms("".join(chr(0x4E00 + i) for i in range(10000)))), MAX_TERMS)

    def test_each_source_scans_only_the_newest_rows(self):
        old = pending_recall.PENDING_SCAN_LIMIT
        pending_recall.PENDING_SCAN_LIMIT = 2
        try:
            for _ in range(3):
                _candidate(self.store, "thor")
                _message(self.store, "thor")
            items = self.fx.query("thor", include_pending=True, limit=50)["pending"]["items"]
        finally:
            pending_recall.PENDING_SCAN_LIMIT = old
        kinds = [i["kind"] for i in items]
        self.assertEqual((kinds.count("candidate"), kinds.count("conversation")), (2, 2))


class TestPendingAudit(_Base):
    """Review MEDIUM: reads of pending content must show up in the query audit."""

    def _last_query_audit(self):
        with contextlib.closing(self.store.connect()) as c:
            row = c.execute("SELECT detail_json FROM audit_log WHERE action='query' "
                            "ORDER BY occurred_at DESC, rowid DESC LIMIT 1").fetchone()
        return json.loads(row[0])

    def test_audit_records_returned_pending_ids_without_content(self):
        cid = _candidate(self.store, "thor")
        mid = _message(self.store, "thor")
        self.fx.query("thor", include_pending=True)
        detail = self._last_query_audit()
        self.assertTrue(detail["include_pending"])
        self.assertEqual(detail["pending"]["count"], 2)
        self.assertEqual(detail["pending"]["candidate_ids"], [cid])
        self.assertEqual(detail["pending"]["message_ids"], [mid])
        self.assertNotIn(WORD, json.dumps(detail, ensure_ascii=False))

    def test_audit_without_flag_has_no_pending_keys(self):
        _candidate(self.store, "thor")
        self.fx.query("thor")
        detail = self._last_query_audit()
        self.assertNotIn("include_pending", detail)
        self.assertNotIn("pending", detail)


class TestCliPendingFlag(unittest.TestCase):
    """scripts/mimir --pending sends include_pending and prints the pending section."""

    def _run(self, *args):
        import http.server
        import os
        import subprocess
        import threading
        seen = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                pending = {"items": [{"kind": "candidate", "review_status": "human_review",
                                      "domain": "system", "fact_type": "project_config",
                                      "owner_principal": "odin", "summary": "pending summary",
                                      "created_at": "2026-12-01T10:00:00+00:00"},
                                     {"kind": "conversation", "role": "user",
                                      "owner_principal": "thor", "content": "said today",
                                      "created_at": "2026-12-01T11:00:00+00:00"}]}
                payload = {"results": []}
                if seen["body"].get("include_pending"):
                    payload["pending"] = pending
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            script = Path(__file__).resolve().parents[1] / "scripts" / "mimir"
            env = {"PATH": os.environ["PATH"], "HOME": tempfile.gettempdir(),
                   "MIMIR_TOKEN": "t205-" + "cli", "MIMIR_HOST": "127.0.0.1",
                   "MIMIR_PORT": str(server.server_port)}
            out = subprocess.run(["bash", str(script), *args], env=env, capture_output=True,
                                 text=True, timeout=30)
        finally:
            server.shutdown()
        return seen.get("body", {}), out

    def test_flag_sends_include_pending_and_prints_both_kinds(self):
        body, out = self._run("--pending", "-n", "3", "迁移")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue(body["include_pending"])
        self.assertEqual((body["text"], body["limit"]), ("迁移", 3))
        self.assertIn("待审·human_review", out.stdout)
        self.assertIn("对话·user", out.stdout)

    def test_without_flag_payload_is_unchanged(self):
        body, out = self._run("迁移")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("include_pending", body)
        self.assertIn("未找到匹配记忆", out.stdout)

    def test_pending_after_double_dash_is_search_text(self):
        body, out = self._run("--", "--pending")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("include_pending", body)
        self.assertEqual(body["text"], "--pending")
