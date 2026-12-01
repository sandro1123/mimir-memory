# -*- coding: utf-8 -*-
"""#98：/v12/evolve/report 的 7 天质量指标必须是真测量。

此前 quality_metrics 写的是 query_count=hit_count=「有反馈的事实数」、
avg_score=0.0、zero_hit_count=0 常量；report() 的 audit_query_count
没有时间窗却挂着 window_days=7。另：/v10/federation 失败时仍回 status=ok，
且 ACL 过滤中途抛错会把未过滤的行原样返回。

修法：按 7 天窗口聚合 audit_log 的 action='query'（payload 的 hits）；
1.9.5 之前的行（无 candidates 键，hits 恒为 0）不计入命中统计，单独计数；
反馈信号同样按窗口统计；federation 失败回 status=degraded 且不返回任何行。
"""
import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from mimir_v8.api import ServiceContext, create_app
from mimir_v8.auth import TokenStore
from mimir_v8.evolve import EVOLVE_WINDOW_DAYS, EvolveMemService
from mimir_v8.query import QueryKernel
from mimir_v8.store import CanonicalStore, canonical_json, new_id


def _ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _audit_query(store, hits, *, days_ago=0.0, legacy=False):
    payload = {"hits": hits, "limit": 10}
    if not legacy:
        payload["candidates"] = hits
    with store.transaction() as c:
        c.execute(
            """INSERT INTO audit_log(audit_id, occurred_at, actor_principal, action,
            resource_type, resource_id, request_id, outcome, detail_json)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (new_id(), _ago(days_ago), "mentor", "query", "v10", "q", new_id(),
             "success", canonical_json(payload)),
        )


def _feedback(store, signal, *, days_ago=0.0):
    with store.transaction() as c:
        c.execute(
            """INSERT INTO search_feedback(feedback_id, query_text, fact_id, signal,
            user_principal, created_at) VALUES(?,?,?,?,?,?)""",
            (new_id(), "q", "f1", signal, "mentor", _ago(days_ago)),
        )


class TestEvolveReportMetrics(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = CanonicalStore(Path(self._tmp.name) / "canonical.db")
        self.svc = EvolveMemService(self.store)
        self.svc.report()  # creates the v15 tables

    def tearDown(self):
        self._tmp.cleanup()

    def test_three_queries_one_zero_hit(self):
        for hits in (4, 2, 0):
            _audit_query(self.store, hits)
        _feedback(self.store, "useful")
        _feedback(self.store, "useless")
        report = self.svc.report()
        self.assertEqual(report["window_days"], EVOLVE_WINDOW_DAYS)
        self.assertEqual(report["query_count"], 3)
        self.assertEqual(report["hit_count"], 2)
        self.assertEqual(report["zero_hit_count"], 1)
        self.assertAlmostEqual(report["avg_hits"], 2.0)
        self.assertEqual(report["total_feedback"], 2)
        self.assertNotIn("audit_query_count", report)

    def test_rows_outside_window_are_excluded(self):
        _audit_query(self.store, 3)
        _audit_query(self.store, 0, days_ago=EVOLVE_WINDOW_DAYS + 1)
        _feedback(self.store, "useful")
        _feedback(self.store, "useless", days_ago=EVOLVE_WINDOW_DAYS + 1)
        report = self.svc.report()
        self.assertEqual((report["query_count"], report["zero_hit_count"]), (1, 0))
        self.assertEqual(report["signals"], {"useful": 1, "useless": 0, "correction": 0})
        self.assertEqual(report["total_feedback"], 1)

    def test_pre_195_rows_are_counted_but_not_measured(self):
        _audit_query(self.store, 5)
        _audit_query(self.store, 0, legacy=True)
        report = self.svc.report()
        self.assertEqual(report["query_count"], 2)
        self.assertEqual(report["unmeasured_query_count"], 1)
        self.assertEqual((report["hit_count"], report["zero_hit_count"]), (1, 0))
        self.assertAlmostEqual(report["avg_hits"], 5.0)

    def test_empty_window_has_no_average(self):
        report = self.svc.report()
        self.assertEqual(report["query_count"], 0)
        self.assertIsNone(report["avg_hits"])

    def test_evolve_cycle_records_measured_values(self):
        for hits in (4, 2, 0):
            _audit_query(self.store, hits)
        self.svc.evolve()
        cycle = self.svc.report()["recent_cycles"][0]
        self.assertEqual(cycle["query_count"], 3)
        self.assertEqual(cycle["hit_count"], 2)
        self.assertEqual(cycle["zero_hit_count"], 1)
        self.assertAlmostEqual(cycle["avg_hits"], 2.0)
        self.assertNotIn("avg_score", cycle)

    def test_evolve_uses_the_same_window_as_report(self):
        from mimir_v8.schema import CreateFact
        fact_id = self.store.create_fact(CreateFact(
            content="window fact", summary="window", owner_principal="mentor",
            domain="knowledge", fact_type="pattern", visibility="all",
            sensitivity="internal", egress_policy="local_only", human_status="confirmed",
        ), actor_principal="mentor")["fact_id"]
        with self.store.transaction() as c:
            for _ in range(5):
                c.execute(
                    """INSERT INTO search_feedback(feedback_id, query_text, fact_id, signal,
                    user_principal, created_at) VALUES(?,?,?,?,?,?)""",
                    (new_id(), "q", fact_id, "useful", "mentor",
                     _ago(EVOLVE_WINDOW_DAYS + 0.9)),
                )
        self.assertEqual(self.svc.report()["total_feedback"], 0)
        self.assertEqual(self.svc.evolve()["adjusted"], 0)

    def test_unmeasured_cycle_has_no_average(self):
        _audit_query(self.store, 0, legacy=True)
        self.svc.evolve()
        cycle = self.svc.report()["recent_cycles"][0]
        self.assertEqual(cycle["query_count"], 1)
        self.assertIsNone(cycle["avg_hits"])


class _ApiFixture:
    def __init__(self, root: Path):
        self.store = CanonicalStore(root / "canonical.db")
        token = "test-evolve-report-token"
        token_path = root / "tokens.json"
        token_path.write_text(json.dumps({"principals": [{
            "id": "mentor",
            "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
            "scopes": ["read"], "roles": [],
        }]}), encoding="utf-8")
        context = ServiceContext(store=self.store, token_store=TokenStore(token_path),
                                 query=QueryKernel(self.store))
        self.client = TestClient(create_app(context), raise_server_exceptions=False)
        self.auth = {"Authorization": f"Bearer {token}"}


class TestThroughApi(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.fx = _ApiFixture(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def test_real_zero_hit_query_is_measured(self):
        resp = self.fx.client.post("/v8/query", json={"text": "nothing matches this"},
                                   headers=self.fx.auth)
        self.assertEqual(resp.status_code, 200, resp.text)
        report = self.fx.client.get("/v12/evolve/report", headers=self.fx.auth).json()
        self.assertEqual(report["query_count"], 1)
        self.assertEqual(report["zero_hit_count"], 1)
        self.assertEqual(report["unmeasured_query_count"], 0)

    def test_federation_failure_is_degraded_and_returns_nothing(self):
        from mimir_v8.schema import CreateFact
        self.fx.store.create_fact(CreateFact(
            content="federated fact", summary="federated", owner_principal="mentor",
            domain="knowledge", fact_type="pattern", visibility="owner_only",
            sensitivity="internal", egress_policy="local_only", human_status="confirmed",
        ), actor_principal="mentor")
        with mock.patch.object(CanonicalStore, "can_read", side_effect=RuntimeError("boom")):
            resp = self.fx.client.post("/v10/federation/mentor", json={"owners": ["mentor"]},
                                       headers=self.fx.auth)
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["status"], "degraded")
        self.assertEqual((body["facts"], body["count"]), ([], 0))


class TestDashboardQuality(unittest.TestCase):
    """dashboard /api/quality 与 report() 同口径：7 天窗口、未测量周期无均值。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Path(self._tmp.name) / "canonical.db"
        self.store = CanonicalStore(self.db)
        self.svc = EvolveMemService(self.store)
        self.svc.report()

    def tearDown(self):
        self._tmp.cleanup()

    def _call(self):
        import asyncio
        import importlib.util
        main = Path(__file__).resolve().parents[1] / "dashboard" / "backend" / "main.py"
        spec = importlib.util.spec_from_file_location("dash_main_203", str(main))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with mock.patch.object(mod, "CANONICAL_DB", self.db), \
                mock.patch.object(mod, "_cache", {}):
            return asyncio.new_event_loop().run_until_complete(mod.api_quality())

    def test_signals_are_windowed(self):
        _feedback(self.store, "useful")
        _feedback(self.store, "useless", days_ago=EVOLVE_WINDOW_DAYS + 1)
        body = self._call()
        self.assertEqual(body["signals"], {"useful": 1})
        self.assertEqual(body["total_feedback"], 1)

    def test_cycles_report_avg_hits_and_none_when_unmeasured(self):
        for hits in (4, 2, 0):
            _audit_query(self.store, hits)
        self.svc.evolve()
        with self.store.transaction() as c:
            c.execute("DELETE FROM audit_log")
        _audit_query(self.store, 0, legacy=True)
        self.svc.evolve()
        newest, older = self._call()["recent_cycles"][:2]
        self.assertNotIn("avg_score", newest)
        self.assertIsNone(newest["avg_hits"])
        self.assertAlmostEqual(older["avg_hits"], 2.0)


if __name__ == "__main__":
    unittest.main()
