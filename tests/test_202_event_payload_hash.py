# -*- coding: utf-8 -*-
"""#97：memory_events.payload_hash 必须是 sha256(payload_json)。

生产实测（2026-12-01）：45046 条事件里 60 条哈希不符，分布在 12 种事件类型；
其中 crystal.appeared 到 11-26 仍在写错。现存 9 个写入点自造哈希
（evolve 2、crystallize 3、opinion 2、autoskill 1、multimodal 1），
online_backup 还特判吞掉了校验失败。

修法：store.insert_event() 统一算 payload_json 与 payload_hash；
存量按 event_id 登记在 schema_meta（只登记一次，记下登记时的 payload 摘要），
verify_canonical 只放过「已登记且 payload 未再变」的旧行。
"""
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mimir_v8.autoskill import AutoSkillService
from mimir_v8.crystallize import CrystalService
from mimir_v8.evolve import MIN_SIGNALS_PER_FACT, EvolveMemService
from mimir_v8.multimodal import MultiModalService
from mimir_v8 import operations
from mimir_v8.operations import OperationsError, online_backup, verify_canonical
from mimir_v8.opinion import OpinionService
from mimir_v8.schema import CreateFact
from mimir_v8 import store as store_mod
from mimir_v8.store import CanonicalStore, new_id, utc_now


def _fact(store, content, **kw):
    spec = dict(content=content, summary=content[:40], owner_principal="mentor",
                domain="knowledge", fact_type="pattern", visibility="all",
                sensitivity="internal", egress_policy="local_only",
                human_status="confirmed")
    spec.update(kw)
    return store.create_fact(CreateFact(**spec), actor_principal="mentor")["fact_id"]


def _mismatched(path) -> dict[str, str]:
    """event_type of every row whose hash is not sha256(payload_json)."""
    with sqlite3.connect(path) as c:
        rows = c.execute("SELECT event_type, payload_json, payload_hash FROM memory_events")
        return {et: ph for et, pj, ph in rows
                if hashlib.sha256(pj.encode("utf-8")).hexdigest() != ph}


def _tamper(path, event_type) -> None:
    """Rewrite one payload behind the immutability trigger, as an attacker would."""
    with sqlite3.connect(path) as c:
        c.execute("DROP TRIGGER memory_events_no_update")
        c.execute("UPDATE memory_events SET payload_json=payload_json || ' ' "
                  "WHERE event_seq=(SELECT MAX(event_seq) FROM memory_events WHERE event_type=?)",
                  (event_type,))


def _legacy_event(store, event_type="crystal.appeared") -> str:
    """A pre-1.10 row: payload hashed with a self-invented string."""
    event_id = new_id()
    with store.transaction() as c:
        c.execute(
            """INSERT INTO memory_events(event_id,aggregate_type,aggregate_id,aggregate_version,
            event_type,actor_principal,request_id,correlation_id,occurred_at,payload_json,payload_hash)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (event_id, "crystal", new_id(), 1, event_type, "service:test", new_id(), new_id(),
             utc_now(), json.dumps({"topic": "t"}), hashlib.sha256(b"x:appeared").hexdigest()),
        )
    return event_id


class TestWritersHashThePayload(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "canonical.db"
        self.store = CanonicalStore(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def _assert_valid(self, *event_types):
        bad = _mismatched(self.path)
        for event_type in event_types:
            self.assertNotIn(event_type, bad)
        report = verify_canonical(self.path)
        self.assertEqual(report["event_hash_mismatch"], [])
        self.assertTrue(report["valid"])

    def test_evolve_feedback_and_evolved(self):
        fact_id = _fact(self.store, "evolve hash fact")
        svc = EvolveMemService(self.store)
        for _ in range(MIN_SIGNALS_PER_FACT):
            svc.submit_feedback("q", fact_id, "useful")
        svc.evolve()
        self._assert_valid("search.feedback", "fact.evolved")

    def test_crystal_appeared_approved_dismissed(self):
        for i in range(3):
            _fact(self.store, f"redis uptime check flow now variant {i}", domain="infrastructure")
        for i in range(3):
            _fact(self.store, f"nginx reload config flow now variant {i}", domain="infrastructure")
        svc = CrystalService(self.store)
        svc.scan()
        candidates = svc.list("candidate")
        self.assertGreaterEqual(len(candidates), 2)
        svc.approve(candidates[0]["candidate_id"])
        svc.dismiss(candidates[1]["candidate_id"], reason="test")
        self._assert_valid("crystal.appeared", "crystal.approved", "crystal.dismissed")

    def test_opinion_set_and_observation_consolidated(self):
        svc = OpinionService(self.store)
        for i, owner in enumerate(("mentor", "thor", "odin")):
            fact_id = _fact(self.store, f"opinion hash fact {i}")
            svc.set_opinion(fact_id, "topic-a", "support", 0.8, owner)
        svc.consolidate_observations()
        self._assert_valid("opinion.set", "observation.consolidated")

    def test_autoskill_recorded(self):
        trace = _fact(self.store, "排查 k8s CrashLoopBackOff")
        AutoSkillService(self.store).record_success(trace_id=trace, topic="k8s",
                                                    actor_principal="mentor")
        self._assert_valid("autoskill.recorded")

    def test_asset_attached(self):
        fact_id = _fact(self.store, "asset hash fact", egress_policy="redacted_external")
        MultiModalService(self.store).attach(fact_id, "image", "pics/a.png")
        self._assert_valid("fact.asset_attached")

    def test_tampered_payload_is_detected(self):
        fact_id = _fact(self.store, "tamper fact", egress_policy="redacted_external")
        MultiModalService(self.store).attach(fact_id, "image", "pics/a.png")
        _tamper(self.path, "fact.asset_attached")
        self.assertFalse(verify_canonical(self.path)["valid"])


class TestInsertEvent(unittest.TestCase):
    def test_hash_covers_exact_stored_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CanonicalStore(Path(tmp) / "canonical.db")
            with store.transaction() as c:
                event_id = store_mod.insert_event(c, aggregate_type="fact", aggregate_id="a1",
                                        aggregate_version=1, event_type="fact.test",
                                        actor="service:test", payload={"k": "值"})
                row = c.execute("SELECT payload_json, payload_hash FROM memory_events "
                                "WHERE event_id=?", (event_id,)).fetchone()
            self.assertEqual(json.loads(row["payload_json"]), {"k": "值"})
            self.assertEqual(row["payload_hash"],
                             hashlib.sha256(row["payload_json"].encode("utf-8")).hexdigest())


class TestLegacyRegistry(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.path = self.root / "canonical.db"
        self.store = CanonicalStore(self.path)
        self.legacy_id = _legacy_event(self.store)

    def tearDown(self):
        self._tmp.cleanup()

    def test_unregistered_legacy_row_fails_verification_and_backup(self):
        self.assertEqual(verify_canonical(self.path)["event_hash_mismatch"], [self.legacy_id])
        self.assertFalse(verify_canonical(self.path)["valid"])
        with self.assertRaises(OperationsError):
            online_backup(self.path, self.root / "backup.db")

    def test_dry_run_writes_nothing(self):
        report = operations.register_legacy_event_hashes(self.path, execute=False)
        self.assertEqual(report["event_ids"], [self.legacy_id])
        self.assertFalse(report["executed"])
        self.assertFalse(verify_canonical(self.path)["valid"])

    def test_registered_legacy_row_passes_and_travels_with_backup(self):
        operations.register_legacy_event_hashes(self.path, execute=True)
        report = verify_canonical(self.path)
        self.assertTrue(report["valid"])
        self.assertEqual(report["event_hash_mismatch"], [])
        self.assertEqual(report["legacy_event_hash_mismatch"], [self.legacy_id])
        self.assertTrue(online_backup(self.path, self.root / "backup.db")["verification"]["valid"])

    def test_registration_is_one_shot(self):
        operations.register_legacy_event_hashes(self.path, execute=True)
        _legacy_event(self.store)  # a new bad row after registration
        with self.assertRaises(OperationsError):
            operations.register_legacy_event_hashes(self.path, execute=True)
        self.assertFalse(verify_canonical(self.path)["valid"])

    def test_tampering_a_registered_row_is_still_detected(self):
        operations.register_legacy_event_hashes(self.path, execute=True)
        _tamper(self.path, "crystal.appeared")
        report = verify_canonical(self.path)
        self.assertFalse(report["valid"])
        self.assertEqual(report["event_hash_mismatch"], [self.legacy_id])

    def test_rewriting_only_the_stored_hash_is_detected(self):
        operations.register_legacy_event_hashes(self.path, execute=True)
        with sqlite3.connect(self.path) as c:
            c.execute("DROP TRIGGER memory_events_no_update")
            c.execute("UPDATE memory_events SET payload_hash=? WHERE event_id=?",
                      (hashlib.sha256(b"other").hexdigest(), self.legacy_id))
        report = verify_canonical(self.path)
        self.assertFalse(report["valid"])
        self.assertEqual(report["event_hash_mismatch"], [self.legacy_id])
        with self.assertRaises(OperationsError):
            online_backup(self.path, self.root / "backup.db")

    def test_missing_database_is_refused_without_creating_it(self):
        missing = self.root / "nope" / "canonical.db"
        for execute in (False, True):
            with self.assertRaises(OperationsError):
                operations.register_legacy_event_hashes(missing, execute=execute)
        self.assertFalse(missing.exists())


def _isolated_env(root: Path, **extra) -> dict:
    """Point every default the worker reads at a temp dir, never production."""
    env = {"MIMIR_ENV": "test", "MIMIR_HOME": str(root / "home"),
           "MIMIR_CONFIG_FILE": str(root / "home" / "mimir_config.yaml"),
           "MIMIR_DATA_DIR": str(root / "unused")}
    env.update(extra)
    return env


class TestRegisterLegacyCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.path = self.root / "canonical.db"
        self.legacy_id = _legacy_event(CanonicalStore(self.path))

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *extra):
        from mimir_v8 import worker
        out = io.StringIO()
        with mock.patch.dict(os.environ, _isolated_env(self.root)), \
                contextlib.redirect_stdout(out):
            worker.main(["event-hash-register-legacy", "--data-dir", str(self.root), *extra])
        return json.loads(out.getvalue())

    def test_dry_run_then_execute_then_refuse(self):
        dry = self._run()
        self.assertEqual((dry["count"], dry["executed"]), (1, False))
        self.assertFalse(verify_canonical(self.path)["valid"])
        done = self._run("--execute")
        self.assertEqual((done["event_ids"], done["executed"]), ([self.legacy_id], True))
        self.assertTrue(verify_canonical(self.path)["valid"])
        with self.assertRaises(SystemExit) as ctx:
            self._run("--execute")
        self.assertIn("already exists", str(ctx.exception))

    def test_missing_database_is_refused(self):
        from mimir_v8 import worker
        with mock.patch.dict(os.environ, _isolated_env(self.root)), \
                self.assertRaises(SystemExit):
            worker.main(["event-hash-register-legacy", "--data-dir", str(self.root / "nope")])
        self.assertFalse((self.root / "nope" / "canonical.db").exists())

    def test_does_not_open_the_default_store(self):
        """Defaults point at a missing dir; the command must not create it."""
        from mimir_v8 import worker
        default_dir = self.root / "default-data"
        with mock.patch.dict(os.environ, _isolated_env(self.root, MIMIR_DATA_DIR=str(default_dir))), \
                contextlib.redirect_stdout(io.StringIO()):
            worker.main(["event-hash-register-legacy", "--data-dir", str(self.root)])
        self.assertFalse((default_dir / "canonical.db").exists())

    def test_missing_data_dir_from_env_is_refused(self):
        from mimir_v8 import worker
        missing = self.root / "typo"
        with mock.patch.dict(os.environ, _isolated_env(self.root, MIMIR_DATA_DIR=str(missing))), \
                self.assertRaises(SystemExit):
            worker.main(["event-hash-register-legacy"])
        self.assertFalse((missing / "canonical.db").exists())


if __name__ == "__main__":
    unittest.main()
