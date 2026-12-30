"""Mímir v13.0 — 时态知识图谱 TKG (spec 阶段三任务2).

relations 表获得 valid_from / valid_until 时间区间：
- 「某时刻图谱状态」：GET /v13/graph/history?entity_id=xxx&at_timestamp=yyy
  只返回该时刻有效的关系（valid_from<=t 且 (valid_until 为空或 >t)）。
- 跨时间推理：「过去 30 天谁改了什么配置」→ 无 at_timestamp 的全史查询。
- supersede 不删旧边而是关窗：被替代的关系 valid_until=生效时刻，
  替代关系 valid_from=同一时刻——历史不消失，只是不再「现在」。
- 空串 = open interval（永远有效）——与既有老行零迁移兼容
  （additive 列 NOT NULL DEFAULT ''，老库 ALTER 后全部视为永远有效）。

TDD RED → GREEN.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mimir_v8.candidates import (
    CandidatePolicyError,
    CandidateService,
    CreateCandidate,
    ReviewCandidate,
)
from mimir_v8.schema import CreateFact, SCHEMA_VERSION
from mimir_v8.store import CanonicalStore


def _fact(store, content, *, owner="mentor", fact_type="event"):
    return store.create_fact(
        CreateFact(
            content=content,
            summary=content[:40],
            owner_principal=owner,
            domain="knowledge",
            fact_type=fact_type,
            visibility="all",
            sensitivity="internal",
            egress_policy="local_only",
            human_status="confirmed",
        ),
        actor_principal=owner,
    )["fact_id"]


class TKGFixture:
    def __init__(self, root: Path):
        self.store = CanonicalStore(root / "canonical.db")
        self.candidates = CandidateService(self.store)

    def seed_supersedes(self, *, owner="mentor"):
        """old fact -> new fact (supersedes), returns (old_id, new_id, ts)."""
        old_id = _fact(self.store, "旧版备份策略：rsync 全量", owner=owner)
        new_id = _fact(self.store, "新版备份策略：增量 + 校验", owner=owner)  # noqa: F841 — 下方 supersede 引用其存在性
        result = self.candidates.create_candidate(
            CreateCandidate(
                content="新版备份策略：增量 + 校验",
                summary="增量备份",
                proposed_owner_principal=owner,
                proposed_domain="knowledge",
                proposed_fact_type="event",
                proposed_visibility="all",
                proposed_sensitivity="internal",
                proposed_egress_policy="local_only",
                supersedes_fact_id=old_id,
                idempotency_key="tkg-sup-1",
            ),
            actor_principal=owner,
        )
        self.candidates.review_candidate(
            ReviewCandidate(
                candidate_id=result["candidate_id"],
                action="approve",
                reason="approved for TKG test",
                idempotency_key="tkg-review-1",
            ),
            reviewer_principal=owner,
        )
        committed = self.candidates.commit_approved(
            result["candidate_id"], owner, "tkg-commit-1"
        )
        return old_id, committed["fact_id"], committed["committed_at"]


class TestCandidateAuthoritativeSupersession(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fx = TKGFixture(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def _approved_candidate(self):
        old_id = _fact(self.fx.store, "old approved candidate target")
        candidate = self.fx.candidates.create_candidate(
            CreateCandidate(
                content="replacement candidate conclusion",
                summary="replacement conclusion",
                proposed_owner_principal="mentor",
                proposed_domain="knowledge",
                proposed_fact_type="event",
                proposed_visibility="all",
                proposed_sensitivity="internal",
                proposed_egress_policy="local_only",
                supersedes_fact_id=old_id,
                idempotency_key="g2-candidate-create",
            ), actor_principal="mentor",
        )
        self.fx.candidates.review_candidate(
            ReviewCandidate(candidate_id=candidate["candidate_id"], action="approve",
                            reason="G2 test approval", idempotency_key="g2-review"),
            reviewer_principal="mentor",
        )
        return old_id, candidate["candidate_id"]

    def test_candidate_cannot_supersede_another_owners_fact(self):
        old_id = _fact(self.fx.store, "jarvis-owned old fact", owner="jarvis")
        with self.assertRaisesRegex(CandidatePolicyError, "preserve the source fact owner"):
            self.fx.candidates.create_candidate(
                CreateCandidate(
                    content="mentor replacement for jarvis fact",
                    summary="cross-owner replacement",
                    proposed_owner_principal="mentor",
                    proposed_domain="knowledge",
                    proposed_fact_type="event",
                    proposed_visibility="all",
                    proposed_sensitivity="internal",
                    proposed_egress_policy="local_only",
                    supersedes_fact_id=old_id,
                    idempotency_key="g2-cross-owner",
                ),
                actor_principal="mentor",
            )
        self.assertEqual(self.fx.store.get_fact(old_id)["status"], "active")
        self.assertEqual(self.fx.store.counts()["facts"], 1)

    def test_commit_approved_writes_authoritative_lineage_without_legacy_relations(self):
        import contextlib
        old_id, candidate_id = self._approved_candidate()

        result = self.fx.candidates.commit_approved(candidate_id, "mentor", "g2-commit")

        self.assertEqual(self.fx.store.get_fact(old_id)["status"], "superseded")
        with contextlib.closing(self.fx.store.connect()) as connection:
            rows = connection.execute(
                "SELECT newer_fact_id, older_fact_id, relation FROM fact_supersessions "
                "WHERE newer_fact_id=? AND older_fact_id=?",
                (result["fact_id"], old_id),
            ).fetchall()
            legacy = connection.execute(
                "SELECT COUNT(*) FROM relations WHERE relation_type IN ('supersedes','superseded_by') "
                "AND ((source_fact_id=? AND target_id=?) OR (source_fact_id=? AND target_id=?))",
                (result["fact_id"], old_id, old_id, result["fact_id"]),
            ).fetchone()[0]
        self.assertEqual([(row["relation"], row["newer_fact_id"], row["older_fact_id"])
                          for row in rows], [("supersede", result["fact_id"], old_id)])
        self.assertEqual(legacy, 0)

    def test_supersede_failure_rolls_back_new_fact_and_candidate_commit(self):
        old_id, candidate_id = self._approved_candidate()
        before = self.fx.store.counts()
        with patch.object(self.fx.store, "supersede_fact",
                          side_effect=RuntimeError("injected lineage failure")):
            with self.assertRaisesRegex(RuntimeError, "injected lineage failure"):
                self.fx.candidates.commit_approved(candidate_id, "mentor", "g2-fail")

        self.assertEqual(self.fx.store.get_fact(old_id)["status"], "active")
        self.assertEqual(self.fx.store.counts()["facts"], before["facts"])
        with self.fx.store.connect() as connection:
            status = connection.execute(
                "SELECT status FROM candidate_facts WHERE candidate_id=?", (candidate_id,)
            ).fetchone()[0]
        self.assertEqual(status, "approved")


class TestTemporalRelations(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fx = TKGFixture(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def test_tkg_window_columns_are_at_runtime_schema(self):
        """TKG 时间窗随运行时 schema 在位（原硬编码 20，提版即假红）。"""
        self.assertGreaterEqual(SCHEMA_VERSION, 20,
                                "运行时 schema 不得低于 TKG 时间窗引入版")

    def test_fresh_db_has_valid_columns(self):
        import contextlib

        with contextlib.closing(self.fx.store.connect()) as connection:
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(relations)")
            }
        self.assertIn("valid_from", columns)
        self.assertIn("valid_until", columns)

    def test_candidate_supersession_is_not_written_to_legacy_relations(self):
        import contextlib

        old_id, new_id, ts = self.fx.seed_supersedes()
        with contextlib.closing(self.fx.store.connect()) as connection:
            lineage = connection.execute(
                "SELECT relation, created_at FROM fact_supersessions "
                "WHERE newer_fact_id=? AND older_fact_id=?",
                (new_id, old_id),
            ).fetchall()
            legacy = connection.execute(
                "SELECT COUNT(*) FROM relations WHERE relation_type IN ('supersedes','superseded_by') "
                "AND ((source_fact_id=? AND target_id=?) OR (source_fact_id=? AND target_id=?))",
                (new_id, old_id, old_id, new_id),
            ).fetchone()[0]
        self.assertEqual(len(lineage), 1)
        self.assertEqual(lineage[0]["relation"], "supersede")
        self.assertTrue(lineage[0]["created_at"])
        self.assertEqual(legacy, 0)

    def test_authoritative_lineage_replaces_stale_projected_legacy_edges(self):
        import contextlib
        from mimir_v8.graph_projector import GraphProjector
        from mimir_v8.projector import ProjectorRunner

        old_id = _fact(self.fx.store, "legacy old fact")
        new_id = _fact(self.fx.store, "legacy replacement fact")
        graph = GraphProjector(self.fx.store, Path(self._tmp.name) / "stale-graph.db")
        runner = ProjectorRunner(self.fx.store, graph)
        while runner.run_once(limit=100)["processed"]:
            pass
        with contextlib.closing(graph.connect()) as connection:
            connection.executemany(
                """INSERT INTO graph_edges(
                    relation_id, source_fact_id, target_type, target_id,
                    relation_type, status, valid_from, valid_until
                ) VALUES(?,?,?,?,?,?,?,?)""",
                [
                    ("legacy-forward", new_id, "fact", old_id, "supersedes",
                     "active", "old-time", ""),
                    ("legacy-reverse", old_id, "fact", new_id, "superseded_by",
                     "active", "old-time", "old-time"),
                ],
            )
            connection.commit()

        self.fx.store.supersede_fact(
            new_id, older_fact_ids=[old_id], actor_principal="mentor"
        )
        while runner.run_once(limit=100)["processed"]:
            pass

        history = graph.history(old_id)
        self.assertEqual(len(history), 2)
        self.assertEqual(
            {edge["relation_type"] for edge in history},
            {"supersedes", "superseded_by"},
        )
        self.assertEqual(graph.counts()["edges"], 2)

    def test_at_timestamp_sees_pre_supersede_state(self):
        old_id, new_id, ts = self.fx.seed_supersedes()
        from mimir_v8.graph_projector import GraphProjector

        graph = GraphProjector(self.fx.store, Path(self._tmp.name) / "graph.db")
        from mimir_v8.projector import ProjectorRunner

        runner = ProjectorRunner(self.fx.store, graph)
        while runner.run_once(limit=100)["processed"]:
            pass

        # before the supersede moment: neither edge exists yet
        before = graph.history(old_id, at_timestamp="2001-01-01T00:00:00+00:00")
        self.assertEqual(before, [])
        # full history from the old fact's viewpoint: two edges
        # (it is superseded_by the new fact, and the new fact supersedes it)
        after = graph.history(old_id)
        self.assertEqual(len(after), 2)
        types = {edge["relation_type"] for edge in after}
        self.assertEqual(types, {"superseded_by", "supersedes"})
        # far future: only the open-window supersedes edge remains visible
        far = graph.history(old_id, at_timestamp="2099-01-01T00:00:00+00:00")
        self.assertEqual([edge["relation_type"] for edge in far], ["supersedes"])


class TestGraphHistoryAPI(unittest.TestCase):
    """GET /v13/graph/history?entity_id=&at_timestamp= — REST 面。"""

    def setUp(self):
        import hashlib
        import json

        from fastapi.testclient import TestClient

        from mimir_v8.api import ServiceContext, create_app
        from mimir_v8.auth import TokenStore
        from mimir_v8.graph_projector import GraphProjector
        from mimir_v8.projector import ProjectorRunner
        from mimir_v8.query import QueryKernel

        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.fx = TKGFixture(root)
        self.old_id, self.new_id, self.ts = self.fx.seed_supersedes()
        self.graph = GraphProjector(self.fx.store, root / "graph.db")
        runner = ProjectorRunner(self.fx.store, self.graph)
        while runner.run_once(limit=100)["processed"]:
            pass
        token_path = root / "tokens.json"
        token_path.write_text(
            json.dumps({
                "principals": [{
                    "id": "mentor",
                    "token_sha256": hashlib.sha256(b"tok-mentor").hexdigest(),
                    "scopes": ["read", "write", "ingest"],
                    "roles": [],
                    "admin": False,
                }]
            }),
            encoding="utf-8",
        )
        self.client = TestClient(
            create_app(
                ServiceContext(
                    store=self.fx.store,
                    token_store=TokenStore(token_path),
                    query=QueryKernel(self.fx.store),
                    graph=self.graph,
                )
            ),
            raise_server_exceptions=False,
        )
        self.headers = {"Authorization": "Bearer tok-mentor"}

    def tearDown(self):
        self._tmp.cleanup()

    def test_history_endpoint_returns_edges(self):
        r = self.client.get(
            f"/v13/graph/history?entity_id={self.old_id}",
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["entity_id"], self.old_id)
        # both directions touching the old fact are part of its history
        self.assertEqual(len(data["edges"]), 2)
        self.assertEqual(
            {edge["relation_type"] for edge in data["edges"]},
            {"superseded_by", "supersedes"},
        )
        self.assertIsNone(data["at_timestamp"])

    def test_history_at_timestamp_filters(self):
        # before the supersede: nothing visible ('+' must be %2B-encoded,
        # otherwise the query string decodes it to a space)
        r = self.client.get(
            f"/v13/graph/history?entity_id={self.old_id}"
            "&at_timestamp=2001-01-01T00:00:00%2B00:00",
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["edges"], [])

    def test_history_requires_authentication(self):
        r = self.client.get(f"/v13/graph/history?entity_id={self.old_id}")
        self.assertEqual(r.status_code, 401, r.text)


class TestMigrationV19ToV20(unittest.TestCase):
    """v19 库 ALTER 到 v20：老行视为永远有效（空串窗口）。"""

    def test_migrate_v19_to_v20_adds_columns_and_defaults(self):
        import contextlib

        from mimir_v8.migration import migrate_schema

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # build a v19-era database: create fresh (has the v20 columns),
            # then strip them back off and downgrade the version stamp —
            # that reproduces what a real schema-19 relations table looks like
            store = CanonicalStore(root / "canonical.db")
            old_id, new_id, _ = self.fx_seed(store)
            with contextlib.closing(store.connect()) as connection:
                connection.execute("ALTER TABLE relations DROP COLUMN valid_from")
                connection.execute("ALTER TABLE relations DROP COLUMN valid_until")
                connection.execute(
                    "UPDATE schema_meta SET value='19' WHERE key='schema_version'"
                )
                connection.commit()
            report = migrate_schema(root / "canonical.db", root / "backup.db")
            # 目标必须是运行时 schema（提版后仍须能升到最新，故不硬编码 20）
            self.assertEqual(report.target_version, SCHEMA_VERSION)
            with contextlib.closing(store.connect()) as connection:
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(relations)")
                }
                self.assertIn("valid_from", columns)
                self.assertIn("valid_until", columns)
                windows = connection.execute(
                    "SELECT valid_from, valid_until FROM relations"
                ).fetchall()
            for row in windows:
                self.assertEqual(row["valid_from"], "")
                self.assertEqual(row["valid_until"], "")
            # migrating an already-20 db is rejected
            with self.assertRaises(Exception):
                migrate_schema(root / "canonical.db", root / "backup2.db")

    @staticmethod
    def fx_seed(store):
        fx = TKGFixture(Path(store.path).parent)
        fx.store = store
        fx.candidates = CandidateService(store)
        return fx.seed_supersedes()


class LegacyGraphDbUpgradeTest(unittest.TestCase):
    """v14 生产验收判例：存量旧形 graph.db 的 schema 漂移。

    生产 graph.db 的 graph_edges 是 v8 时代 6 列形态（无 valid_from /
    valid_until），而 GraphProjector 构造器只跑 CREATE TABLE IF NOT
    EXISTS —— 对存量表零效果，history() 撞 no such column: valid_from
    → /v13/graph/history 生产 500。姊妹判例：v19 conversation_sources
    CHECK 漂移（09-02）。修法=构造器 guarded ALTER 幂等补列，老行
    空串 = 永远有效（与 canonical relations 迁移同语义）。
    """

    def _make_legacy_graph_db(self, root: Path) -> Path:
        import sqlite3
        path = root / "graph.db"
        conn = sqlite3.connect(path)
        conn.executescript("""
            CREATE TABLE graph_edges (
                relation_id TEXT PRIMARY KEY,
                source_fact_id TEXT NOT NULL,
                target_type TEXT NOT NULL,
                target_id TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                status TEXT NOT NULL
            ) STRICT;
            CREATE TABLE fact_nodes (
                fact_id TEXT PRIMARY KEY,
                version INTEGER NOT NULL,
                status TEXT NOT NULL,
                owner_principal TEXT NOT NULL,
                domain TEXT NOT NULL,
                fact_type TEXT NOT NULL,
                project_id TEXT,
                content_hash TEXT NOT NULL,
                source_event_seq INTEGER NOT NULL
            ) STRICT;
            INSERT INTO graph_edges VALUES (
                'rel-legacy-1', 'fact-a', 'entity', 'auto_synced',
                'about_entity', 'active');
        """)
        conn.commit()
        conn.close()
        return path

    def test_constructor_upgrades_legacy_edges_table(self):
        """构造器必须把旧 6 列 graph_edges 幂等升到 v13 形态。"""
        from mimir_v8.graph_projector import GraphProjector
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = self._make_legacy_graph_db(root)
            store = CanonicalStore(root / "canonical.db")
            projector = GraphProjector(store, legacy)

            cols = {r[1] for r in projector.connect().execute(
                "PRAGMA table_info(graph_edges)")}
            self.assertIn("valid_from", cols)
            self.assertIn("valid_until", cols)

            # 老行存活且被视为永远有效（空串 = open interval）
            edges = projector.history("auto_synced")
            self.assertEqual(len(edges), 1)
            self.assertEqual(edges[0]["valid_from"], "")
            self.assertEqual(edges[0]["valid_until"], "")

    def test_history_with_timestamp_on_upgraded_legacy_rows(self):
        """升级后的老边对 at_timestamp 点查语义正确（空窗=恒真）。"""
        from mimir_v8.graph_projector import GraphProjector
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = self._make_legacy_graph_db(root)
            store = CanonicalStore(root / "canonical.db")
            projector = GraphProjector(store, legacy)
            edges = projector.history(
                "auto_synced", at_timestamp="2026-09-03T00:00:00Z")
            self.assertEqual(len(edges), 1)


if __name__ == "__main__":
    unittest.main()
