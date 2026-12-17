"""Read-only incremental connectors for Mímir v8.1 conversation ingestion."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .learning import (
    CONVERSATION_MESSAGE_MAX_CHARS,
    ConversationEnvelope,
    ConversationMessage,
    LearningService,
)
from .schema import ValidationError
from .store import CanonicalStore, canonical_json, insert_event, sha256_text, utc_now

SKIP_EVENT_TYPE = "connector.message_skipped_oversize"
SKIP_SESSION_ID_MAX = 128
SKIP_HASH_BASIS = "utf8_after_nul_strip_and_trim"
_SKIP_ROLES = frozenset({"system", "user", "assistant", "tool", "developer", "unknown"})


class ConnectorError(RuntimeError):
    """Raised when an external connector cannot be read safely."""


class HermesStateCDC:
    """Incrementally ingest Hermes sessions/messages without modifying state.db."""

    def __init__(
        self,
        store: CanonicalStore,
        learning: LearningService,
        state_path: str | Path,
        *,
        connector_id: str,
        owner_principal: str,
        memory_mode: str = "observe",
        retention_class: str = "short",
    ):
        self.store = store
        self.learning = learning
        self.state_path = Path(state_path)
        self.connector_id = connector_id.strip()
        self.owner_principal = owner_principal.strip()
        self.memory_mode = memory_mode
        self.retention_class = retention_class
        if not self.connector_id:
            raise ValidationError("connector_id is required")

    def _connect_read_only(self):
        if not self.state_path.is_file():
            raise ConnectorError(f"Hermes state database does not exist: {self.state_path}")
        # Do not use immutable=1 for a live Hermes database: immutable mode may
        # ignore WAL changes that have not yet been checkpointed into state.db.
        # mode=ro plus query_only preserves the read-only boundary while letting
        # SQLite read the active WAL consistently.
        uri = self.state_path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        return connection

    @staticmethod
    def _columns(connection, table: str) -> set[str]:
        return {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}

    @staticmethod
    def _pick(columns: set[str], names: tuple[str, ...], *, required: bool = False) -> str | None:
        for name in names:
            if name in columns:
                return name
        if required:
            raise ConnectorError(f"required Hermes column is missing: one of {names}")
        return None

    def _checkpoint(self) -> dict:
        with contextlib.closing(self.store.connect()) as connection:
            row = connection.execute(
                "SELECT cursor_json,status FROM connector_checkpoints WHERE connector_id=?",
                (self.connector_id,),
            ).fetchone()
        if not row:
            return {"last_message_rowid": 0}
        if row["status"] == "paused":
            raise ConnectorError("connector is paused")
        try:
            cursor = json.loads(row["cursor_json"])
        except (TypeError, ValueError) as exc:
            raise ConnectorError("connector checkpoint is invalid") from exc
        return {"last_message_rowid": int(cursor.get("last_message_rowid", 0))}

    def collect_once(self, *, actor_principal: str, limit: int = 500) -> dict:
        if limit < 1 or limit > 5000:
            raise ValidationError("limit must be between 1 and 5000")
        checkpoint = self._checkpoint()
        last_rowid = checkpoint["last_message_rowid"]
        with contextlib.closing(self._connect_read_only()) as source:
            tables = {row[0] for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            if "messages" not in tables:
                raise ConnectorError("Hermes state database has no messages table")
            columns = self._columns(source, "messages")
            session_col = self._pick(columns, ("session_id", "session_uuid", "conversation_id"), required=True)
            role_col = self._pick(columns, ("role", "message_role", "author_role"), required=True)
            content_col = self._pick(columns, ("content", "text", "message", "body"), required=True)
            created_col = self._pick(columns, ("created_at", "timestamp", "created", "time"))
            principal_col = self._pick(columns, ("principal_id", "agent_id", "author", "sender"))
            select = ["rowid AS _rowid", f"{session_col} AS _session", f"{role_col} AS _role", f"{content_col} AS _content"]
            select.append(f"{created_col} AS _created" if created_col else "NULL AS _created")
            select.append(f"{principal_col} AS _principal" if principal_col else "NULL AS _principal")
            rows = source.execute(
                f"SELECT {','.join(select)} FROM messages WHERE rowid>? ORDER BY rowid LIMIT ?",
                (last_rowid, limit),
            ).fetchall()
        if not rows:
            return {"connector_id": self.connector_id, "messages_seen": 0, "sessions_ingested": 0, "last_message_rowid": last_rowid, "skipped_oversize_rowids": []}

        groups: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            session_id = str(row["_session"] or "unknown")
            groups.setdefault(session_id, []).append(row)
        ingested = []
        # 单条超长消息不得卡死整批：跳过并按 rowid 记录，cursor 照常前进。
        skipped_oversize: list[int] = []
        # 跳过记录落 memory_events（不含正文，只存长度与哈希），与 cursor 同事务提交，
        # 事后可按 rowid 回 Hermes 源库定位；源消息本身仍保留在 state.db。
        skip_records: list[dict] = []
        for session_id, messages in groups.items():
            first_rowid = int(messages[0]["_rowid"])
            final_rowid = int(messages[-1]["_rowid"])
            # ③-3 时序采集：从分组内消息的 timestamp 推 session 事件时间。
            # 源列是 Unix 浮点秒（UTC 语义）；解析不出就留 None——不猜。
            def _ts_to_iso(raw) -> str | None:
                if raw is None:
                    return None
                try:
                    return datetime.fromtimestamp(float(raw), tz=timezone.utc).isoformat()
                except (TypeError, ValueError, OSError):
                    return None

            def _finite(value: float) -> bool:
                """NaN/±inf 会被 min/max 传播成垃圾时间——必须挡在门外。"""
                return value == value and value not in (float("inf"), float("-inf"))

            # 取 min/max 而非首尾：分组顺序按 rowid，时间戳未必单调——
            # 首尾会把乱序会话的 started_at 报成非最早（名不副实）。
            _raw_stamps = [float(item["_created"]) for item in messages
                           if item["_created"] is not None]
            _raw_stamps = [v for v in _raw_stamps if _finite(v)]
            started_at = _ts_to_iso(min(_raw_stamps)) if _raw_stamps else None
            ended_at = _ts_to_iso(max(_raw_stamps)) if _raw_stamps else None
            # NUL 会让 SQLite length() 截断、下游存储行为不一致，入库前剥离。
            prepared = []
            for item in messages:
                content = str(item["_content"] or "").replace("\x00", "").strip()
                if not content:
                    continue
                if len(content) > CONVERSATION_MESSAGE_MAX_CHARS:
                    skipped_oversize.append(int(item["_rowid"]))
                    # 事件表不可改不可删：role 归一到枚举，session_id 截断并附原长度。
                    raw_role = str(item["_role"] or "unknown")
                    skip_records.append({
                        "connector_id": self.connector_id,
                        "hermes_rowid": int(item["_rowid"]),
                        "session_id": session_id[:SKIP_SESSION_ID_MAX],
                        "session_id_chars": len(session_id),
                        "role": raw_role if raw_role in _SKIP_ROLES else "unknown",
                        # 口径：剥离 NUL 并 strip() 后的 UTF-8 文本，不是源库原始列。
                        "content_chars": len(content),
                        "content_sha256": sha256_text(content),
                        "hash_basis": SKIP_HASH_BASIS,
                        "limit_chars": CONVERSATION_MESSAGE_MAX_CHARS,
                        "reason": "oversize",
                    })
                    continue
                prepared.append((item, content))
            envelope = ConversationEnvelope(
                connector_type="hermes_cdc",
                connector_id=self.connector_id,
                session_id=session_id,
                owner_principal=self.owner_principal,
                memory_mode=self.memory_mode,
                retention_class=self.retention_class,
                source_uri=f"hermes-state://{self.connector_id}/sessions/{session_id}",
                messages=tuple(
                    ConversationMessage(
                        role=str(item["_role"] or "unknown") if str(item["_role"] or "unknown") in {"system", "user", "assistant", "tool", "developer", "unknown"} else "unknown",
                        content=content,
                        principal_id=str(item["_principal"]).strip() if item["_principal"] else None,
                        created_at=str(item["_created"]) if item["_created"] else None,
                        metadata={"hermes_rowid": int(item["_rowid"])},
                    )
                    for item, content in prepared
                ),
                metadata={"first_message_rowid": first_rowid, "last_message_rowid": final_rowid},
                idempotency_key=f"hermes-cdc:{self.connector_id}:{session_id}:{first_rowid}:{final_rowid}",
                started_at=started_at,
                ended_at=ended_at,
            )
            if not envelope.messages:
                continue
            ingested.append(self.learning.ingest_conversation(envelope, actor_principal))
        new_last = int(rows[-1]["_rowid"])
        cursor = {"last_message_rowid": new_last}
        now = utc_now()
        source_hash = sha256_text(canonical_json({"path": str(self.state_path.resolve()), **cursor}))
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO connector_checkpoints(connector_id,connector_type,cursor_json,source_hash,status,updated_at,last_error_code) VALUES(?,?,?,?,?,?,NULL) ON CONFLICT(connector_id) DO UPDATE SET connector_type=excluded.connector_type,cursor_json=excluded.cursor_json,source_hash=excluded.source_hash,status='active',updated_at=excluded.updated_at,last_error_code=NULL",
                (self.connector_id, "hermes_cdc", canonical_json(cursor), source_hash, "active", now),
            )
            for record in skip_records:
                # 键含内容哈希前缀：state.db 重建或 rowid 复用时，不同消息不会被误判为已记录。
                # 只写 memory_events，不入 outbox，投影器不处理此类事件。
                key = (f"hermes-cdc-skip:{self.connector_id}:{record['hermes_rowid']}:"
                       f"{record['content_sha256'][:16]}")
                if connection.execute(
                    "SELECT 1 FROM memory_events WHERE idempotency_key=?", (key,)
                ).fetchone():
                    continue
                insert_event(
                    connection, aggregate_type="connector_message",
                    aggregate_id=f"{self.connector_id}:{record['hermes_rowid']}",
                    aggregate_version=1, event_type=SKIP_EVENT_TYPE, actor=actor_principal,
                    payload=record, occurred_at=now, idempotency_key=key,
                )
        return {
            "connector_id": self.connector_id,
            "messages_seen": len(rows),
            "sessions_ingested": len(ingested),
            "last_message_rowid": new_last,
            "ingestion_runs": ingested,
            "skipped_oversize_rowids": skipped_oversize,
        }
