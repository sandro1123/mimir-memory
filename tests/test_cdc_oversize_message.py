"""CDC 遇到单条超长消息不得卡死整批（2026-12-15 生产 CDC 连续失败 22 小时）。

现场：Hermes state.db 一条 user 消息以 NUL 开头、约 90 万字符；SQLite length()
遇 NUL 截断显示为 0，但 Python 读出完整字符串，ConversationMessage.validated()
抛 ValidationError，collect_once 整批失败、cursor 不前进，每 5 分钟重复失败。

期望：NUL 被剥离；超过上限的单条消息跳过并记录 rowid；其余消息照常入库；
cursor 前进到本批最后一行。
"""
import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from mimir_v8.connectors import HermesStateCDC
from mimir_v8.learning import CONVERSATION_MESSAGE_MAX_CHARS, LearningService
from mimir_v8.operations import _event_hash_mismatches
from mimir_v8.store import CanonicalStore, sha256_text

SKIP_EVENT = "connector.message_skipped_oversize"


def _skip_events(db: Path):
    with contextlib.closing(sqlite3.connect(db)) as c:
        return c.execute(
            "SELECT payload_json, aggregate_type, idempotency_key FROM memory_events "
            "WHERE event_type=? ORDER BY event_seq", (SKIP_EVENT,)).fetchall()


def _make_state_db(path: Path, rows) -> None:
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY)")
    c.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, "
              "session_id TEXT, role TEXT, content TEXT, timestamp REAL)")
    for sid in {r[0] for r in rows}:
        c.execute("INSERT INTO sessions(id) VALUES(?)", (sid,))
    for sid, role, content in rows:
        c.execute("INSERT INTO messages(session_id,role,content,timestamp) VALUES(?,?,?,?)",
                  (sid, role, content, 1791322200.0))
    c.commit()
    c.close()


def _cdc(store, state_path):
    return HermesStateCDC(
        store, LearningService(store), state_path,
        connector_id="test-oversize", owner_principal="mentor",
        memory_mode="observe", retention_class="standard",
    )


def _stored_contents(db: Path) -> list[str]:
    with contextlib.closing(sqlite3.connect(db)) as c:
        return [r[0] for r in c.execute(
            "SELECT content_redacted FROM conversation_messages ORDER BY ordinal")]


def _cursor(db: Path) -> int:
    with contextlib.closing(sqlite3.connect(db)) as c:
        row = c.execute(
            "SELECT cursor_json FROM connector_checkpoints WHERE connector_id='test-oversize'"
        ).fetchone()
    return json.loads(row[0])["last_message_rowid"]


class TestCdcOversizeMessage(unittest.TestCase):
    def test_oversize_message_is_skipped_not_fatal(self):
        huge = "\x00" + "a" * (CONVERSATION_MESSAGE_MAX_CHARS + 10)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [
                ("s1", "user", "第一条正常消息"),
                ("s1", "user", huge),
                ("s1", "assistant", "第三条正常消息"),
            ])
            canon = Path(tmp) / "canonical.db"
            result = _cdc(CanonicalStore(canon), state).collect_once(actor_principal="mentor")

            self.assertEqual(result["skipped_oversize_rowids"], [2], "超长消息必须按 rowid 记录")
            self.assertEqual(_stored_contents(canon), ["第一条正常消息", "第三条正常消息"],
                             "同会话其余消息必须照常入库")
            self.assertEqual(_cursor(canon), 3, "cursor 必须越过超长消息前进")

    def test_session_with_only_oversize_message_still_advances_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [("s1", "user", "b" * (CONVERSATION_MESSAGE_MAX_CHARS + 1))])
            canon = Path(tmp) / "canonical.db"
            result = _cdc(CanonicalStore(canon), state).collect_once(actor_principal="mentor")

            self.assertEqual(result["skipped_oversize_rowids"], [1])
            self.assertEqual(result["sessions_ingested"], 0)
            self.assertEqual(_cursor(canon), 1)

    def test_nul_characters_are_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [("s1", "user", "\x00记住\x00这条")])
            canon = Path(tmp) / "canonical.db"
            result = _cdc(CanonicalStore(canon), state).collect_once(actor_principal="mentor")

            self.assertEqual(result["skipped_oversize_rowids"], [])
            self.assertEqual(_stored_contents(canon), ["记住这条"])

    def test_limit_boundary_is_kept(self):
        exact = "c" * CONVERSATION_MESSAGE_MAX_CHARS
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [("s1", "user", exact)])
            canon = Path(tmp) / "canonical.db"
            result = _cdc(CanonicalStore(canon), state).collect_once(actor_principal="mentor")

            self.assertEqual(result["skipped_oversize_rowids"], [])
            self.assertEqual(result["sessions_ingested"], 1, "恰好等于上限的消息必须保留")

    def test_skip_is_recorded_in_event_ledger_without_content(self):
        body = "BODYMARKER-" + "x" * (CONVERSATION_MESSAGE_MAX_CHARS + 5)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [("s1", "user", "ok"), ("s1", "user", body)])
            canon = Path(tmp) / "canonical.db"
            store = CanonicalStore(canon)
            _cdc(store, state).collect_once(actor_principal="mentor")

            events = _skip_events(canon)
            self.assertEqual(len(events), 1, "每条跳过消息必须落一条持久记录")
            payload_json, aggregate_type, key = events[0]
            payload = json.loads(payload_json)
            self.assertEqual(aggregate_type, "connector_message")
            self.assertEqual(key, f"hermes-cdc-skip:test-oversize:2:{sha256_text(body)[:16]}")
            self.assertEqual(payload["hermes_rowid"], 2)
            self.assertEqual(payload["session_id"], "s1")
            self.assertEqual(payload["content_chars"], len(body))
            self.assertEqual(payload["content_sha256"], sha256_text(body))
            self.assertEqual(payload["limit_chars"], CONVERSATION_MESSAGE_MAX_CHARS)
            self.assertEqual(payload["role"], "user")
            self.assertEqual(payload["reason"], "oversize")
            self.assertEqual(payload["hash_basis"], "utf8_after_nul_strip_and_trim")
            self.assertEqual(payload["session_id_chars"], 2)
            self.assertNotIn("BODYMARKER", payload_json, "记录不得包含正文")
            with contextlib.closing(store.connect()) as c:
                unexplained, _ = _event_hash_mismatches(c)
            self.assertEqual(unexplained, [], "跳过记录的 payload_hash 必须通过账本校验")

    def test_skip_record_is_idempotent_on_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [("s1", "user", "d" * (CONVERSATION_MESSAGE_MAX_CHARS + 1))])
            canon = Path(tmp) / "canonical.db"
            store = CanonicalStore(canon)
            _cdc(store, state).collect_once(actor_principal="mentor")
            with contextlib.closing(sqlite3.connect(canon)) as c:
                c.execute("UPDATE connector_checkpoints SET cursor_json=? WHERE connector_id='test-oversize'",
                          (json.dumps({"last_message_rowid": 0}),))
                c.commit()
            _cdc(store, state).collect_once(actor_principal="mentor")
            self.assertEqual(len(_skip_events(canon)), 1, "cursor 回退重放不得重复记录")

    def test_multiple_skips_across_sessions(self):
        huge = "e" * (CONVERSATION_MESSAGE_MAX_CHARS + 1)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [("a", "user", huge), ("b", "assistant", huge + "f"), ("a", "user", "ok")])
            canon = Path(tmp) / "canonical.db"
            result = _cdc(CanonicalStore(canon), state).collect_once(actor_principal="mentor")
            rowids = sorted(json.loads(p)["hermes_rowid"] for p, _, _ in _skip_events(canon))
            self.assertEqual(rowids, [1, 2], "同批跨会话的每条跳过都要留痕")
            self.assertEqual(sorted(result["skipped_oversize_rowids"]), [1, 2])
            self.assertEqual(_cursor(canon), 3)

    def test_rowid_reuse_with_different_content_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [("s1", "user", "g" * (CONVERSATION_MESSAGE_MAX_CHARS + 1))])
            canon = Path(tmp) / "canonical.db"
            store = CanonicalStore(canon)
            _cdc(store, state).collect_once(actor_principal="mentor")
            with contextlib.closing(sqlite3.connect(state)) as c:
                c.execute("UPDATE messages SET content=? WHERE id=1",
                          ("h" * (CONVERSATION_MESSAGE_MAX_CHARS + 1),))
                c.commit()
            with contextlib.closing(sqlite3.connect(canon)) as c:
                c.execute("UPDATE connector_checkpoints SET cursor_json=? WHERE connector_id='test-oversize'",
                          (json.dumps({"last_message_rowid": 0}),))
                c.commit()
            _cdc(store, state).collect_once(actor_principal="mentor")
            self.assertEqual(len(_skip_events(canon)), 2, "同 rowid 不同内容必须另记")

    def test_abnormal_role_and_long_session_id_are_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            sid = "s" * 500
            _make_state_db(state, [(sid, "weird-role", "i" * (CONVERSATION_MESSAGE_MAX_CHARS + 1))])
            canon = Path(tmp) / "canonical.db"
            _cdc(CanonicalStore(canon), state).collect_once(actor_principal="mentor")
            payload = json.loads(_skip_events(canon)[0][0])
            self.assertEqual(payload["role"], "unknown")
            self.assertEqual(payload["session_id"], sid[:128])
            self.assertEqual(payload["session_id_chars"], 500)

    def test_no_skip_no_ledger_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.db"
            _make_state_db(state, [("s1", "user", "正常")])
            canon = Path(tmp) / "canonical.db"
            _cdc(CanonicalStore(canon), state).collect_once(actor_principal="mentor")
            self.assertEqual(_skip_events(canon), [])


if __name__ == "__main__":
    unittest.main()
