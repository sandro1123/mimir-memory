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
from mimir_v8.store import CanonicalStore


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


if __name__ == "__main__":
    unittest.main()
