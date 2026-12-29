"""Versioned REST boundary and guarded v7 compatibility routes for Mímir v8."""

from __future__ import annotations

import contextlib
import logging
import json
import queue
import re
from contextlib import closing
import threading
import time
import uuid
from datetime import datetime
from dataclasses import dataclass, asdict
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, ConfigDict, Field

from .auth import AuthError, Principal, TokenStore
from .blackboard import BlackboardError, BlackboardService, CreateBoard, PostEntry
from .candidates import CandidatePolicyError, CandidateService, CreateCandidate, ReviewCandidate
from .learning import ConversationEnvelope, ConversationMessage, LearningService
from .knowledge import (
    CreateKnowledgeItem,
    FeedbackLoop,
    KnowledgeService,
    SourceRoutingError,
    UnifiedSearch,
    UnifiedSearchRequest,
)
from .extraction import EvidenceInput, ExtractionService
from .retention import RetentionSchedule, RetentionService
from .core_memory import (
    CoreMemoryPolicyError,
    CoreMemoryProjector,
    CoreMemoryService,
    PromoteCoreMemory,
    RetireCoreMemory,
)
from .query import QueryKernel, QueryRequest
from .egress_guard import (
    DEFAULT_POLICY,
    filter_facts_for_egress,
    is_fact_allowed_for_egress,
)
from .review import ReviewQueue
from .schema import (
    CreateFact,
    GrantFactAccess,
    MIMIR_VERSION,
    SCHEMA_VERSION,
    TombstoneFact,
    UpdateFact,
    ValidationError,
    register_agent,
    get_registered_agents,
)
from .lineage import (STATUS_BROKEN, STATUS_UNSEALED,
                      verify_all_facts, verify_lineage_chain)
from .store import (
    CanonicalStore,
    ConflictError,
    NotFoundError,
    SchemaVersionError,
    load_sources_yaml,
    sha256_text,
    utc_now,
)


@dataclass(frozen=True)
class ServiceContext:
    store: CanonicalStore
    token_store: TokenStore
    query: QueryKernel
    core_memory: CoreMemoryProjector | None = None
    candidates: CandidateService | None = None
    learning: LearningService | None = None
    extraction: ExtractionService | None = None
    retention: RetentionService | None = None
    core_memory_service: CoreMemoryService | None = None
    knowledge: KnowledgeService | None = None
    unified_search: UnifiedSearch | None = None
    feedback_loop: FeedbackLoop | None = None
    blackboard: BlackboardService | None = None
    graph: object | None = None  # GraphProjector for /v13/graph/*
    wake: object | None = None  # ProactiveWake for /v13/wake


class BaseQueryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=10_000)
    limit: int = Field(default=10, ge=1, le=100)
    candidate_limit: int = Field(default=50, ge=1, le=500)
    owner_principal: str | None = None
    domain: str | None = None
    fact_type: str | None = None
    use_vector: bool = True
    use_fts: bool = True
    use_graph: bool = True
    include_provisional: bool = False
    #: v12.2.0 anchor channel switch (iron rules / core prefs ride the
    #: anchor channel regardless of similarity hits).
    use_anchor: bool = True
    #: v12.2.0 layered assembly depth: "standard" keeps L3+L2, "deep"
    #: drills into L1 atom facts.
    depth: str = "standard"
    #: 1.4.0 #13 三段式渐进披露档位。**默认 "full" = 与从前一致**；
    #: 显式 "index" 才只回索引段并下发 recall_cursor。
    detail: str = "full"
    #: issue #44: 默认不召回被取代/撤回的旧结论——一个无状态 agent 读到矛盾
    #: 的两条时无从判断新旧,那正是本 issue 要修的事。置 true 走审计视图,
    #: 每条附 superseded_by。
    include_superseded: bool = False
    #: 1.10 B: also return review-pending candidates and the last 24h of
    #: conversation under a separate "pending" key, each marked
    #: status=pending / source=conversation. Off = response unchanged.
    include_pending: bool = False


class QueryBody(BaseQueryBody):
    # Both channel names are untrusted hints, never authorization.
    channel: str | None = None
    use_egress_guard: bool = False
    egress_channel: str | None = None


class ExpandBody(BaseModel):
    """1.4.0 #13：按游标 + 选中 ID 展开全文（三段式第三段）。"""
    model_config = ConfigDict(extra="forbid")
    cursor: str = Field(min_length=1, max_length=8192)
    fact_ids: list[str] = Field(min_length=1, max_length=100)


class CreateFactBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    owner_principal: str
    domain: str
    fact_type: str
    summary: str | None = None
    visibility: str = "all"
    sensitivity: str = "internal"
    egress_policy: str = "local_only"
    project_id: str | None = None
    human_status: str = "unreviewed"
    confidence_score: float | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    source_kind: str | None = None
    source_uri: str | None = None
    source_hash: str | None = None
    idempotency_key: str | None = None
    #: issue #44: 写入方**显式**声明这条新事实取代/修正/撤回哪些旧事实。
    #: 刻意不做任何自动推断——"以为在更正、其实写了个无关新事实"是写入方
    #: 最常犯的错,自动取代会把它固化成"旧记忆被静默下线"。
    supersedes: list[str] | None = None
    relation: str = "supersede"
    supersede_reason: str | None = None


class UpdateFactBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    content: str | None = None
    summary: str | None = None
    human_status: str | None = None
    confidence_score: float | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    decay_tier: str | None = None
    egress_policy: str | None = None
    change_reason: str = "canonical fact updated through REST API"
    idempotency_key: str | None = None


class TombstoneBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    reason: str
    idempotency_key: str | None = None

class RestoreBody(BaseModel):
    """1.0-C1: restore request — reason is optional (defaulted)."""
    model_config = ConfigDict(extra="forbid")
    reason: str | None = None


class GrantBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_type: str
    subject_id: str
    permission: str = "read"
    effect: str = "allow"
    expires_at: str | None = None
    idempotency_key: str | None = None


class PrincipalMintBody(BaseModel):
    """#30 新 Agent 开通：签发 principal + token（仅 admin）。"""
    model_config = ConfigDict(extra="forbid")
    principal_id: str = Field(min_length=1, max_length=64)
    scopes: list[str] = Field(default_factory=lambda: ["read", "write"])
    roles: list[str] = Field(default_factory=lambda: ["authenticated"])
    admin: bool = False

class PrincipalRevokeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    principal_id: str = Field(min_length=1, max_length=64)

class VerifyBody(BaseModel):
    """1.1.0 谱系链对账请求：fact_ids 缺省=全库扫描（admin-only）。"""
    model_config = ConfigDict(extra="forbid")
    fact_ids: list[str] | None = None


class CandidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    proposed_owner_principal: str
    proposed_domain: str
    proposed_fact_type: str
    summary: str | None = None
    proposed_visibility: str = "owner_only"
    proposed_sensitivity: str = "internal"
    proposed_egress_policy: str = "local_only"
    source_id: str | None = None
    source_hash: str | None = None
    confidence_score: float | None = None
    uncertainty_reasons: tuple[str, ...] = ()
    idempotency_key: str


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    reason: str
    idempotency_key: str


class SetOpinionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str
    topic: str
    stance: str
    confidence: float
    owner_principal: str
    evidence_id: str | None = None


class WakeBody(BaseModel):
    """v13.0-3 — proactive wake request body. Module-level on purpose:
    api.py uses `from __future__ import annotations`, so FastAPI resolves
    string annotations against module globals — a class defined inside
    create_app is invisible there and degrades to a query parameter."""
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=10_000)


class ConsolidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GovernanceRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dry_run: bool = False


class FastTrackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = "auto-approved via fast track"


class CommitCandidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_id: str
    idempotency_key: str


class ConversationMessageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str
    content: str
    principal_id: str | None = None
    created_at: str | None = None
    metadata: dict = Field(default_factory=dict)


class ConversationEnvelopeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connector_type: str
    connector_id: str
    session_id: str | None = None
    owner_principal: str
    memory_mode: str = "observe"
    retention_class: str = "short"
    messages: tuple[ConversationMessageBody, ...]
    source_uri: str | None = None
    title: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    metadata: dict = Field(default_factory=dict)
    idempotency_key: str


class RememberBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    owner_principal: str
    domain: str = "personal"
    fact_type: str = "user_pref"
    summary: str | None = None
    retention_class: str = "standard"
    idempotency_key: str


class ForgetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str
    expected_version: int = Field(ge=1)
    reason: str
    idempotency_key: str


class CorrectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str
    expected_version: int = Field(ge=1)
    corrected_content: str
    summary: str | None = None
    reason: str
    idempotency_key: str


class LearningFeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feedback_type: str
    feedback_text: str
    candidate_id: str | None = None
    fact_id: str | None = None
    idempotency_key: str


class EvidenceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    message_id: str
    quote_text: str
    start_offset: int | None = Field(default=None, ge=0)
    end_offset: int | None = Field(default=None, ge=0)


class ExtractCandidateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str
    source_id: str
    content: str
    owner_principal: str
    domain: str
    fact_type: str
    idempotency_key: str
    summary: str | None = None
    evidence: tuple[EvidenceBody, ...] = ()
    policy_version: str = "v8.1-default"


class RetentionScheduleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resource_type: str
    resource_id: str
    due_at: str
    reason: str
    legal_hold: bool = False
    idempotency_key: str


class RetentionActionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str


class PromoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: str
    block_name: str
    fact_id: str
    reason: str
    idempotency_key: str
    position: int = Field(default=0, ge=0)


class RetireBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str
    idempotency_key: str


class UnifiedSearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=10_000)
    limit: int = Field(default=10, ge=1, le=100)
    layers: tuple[str, ...] = ("memory", "learning", "wiki")
    domain: str | None = None
    use_vector: bool = True
    use_fts: bool = True
    use_graph: bool = True


class KnowledgeItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    connector_type: str
    layer: str | None = None
    title: str
    content: str
    owner_principal: str
    domain: str
    source_hash: str
    idempotency_key: str
    summary: str | None = None
    topics: tuple[str, ...] = ()
    status: str = "review"
    visibility: str = "owner_only"
    sensitivity: str = "internal"
    egress_policy: str = "local_only"
    source_uri: str | None = None
    policy_version: str = "v9-knowledge-r1"
    provenance: dict = Field(default_factory=dict)
    stable_path: str | None = None
    file_sha256: str | None = None


class KnowledgeFeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_layer: str
    target_id: str
    signal_type: str
    signal_text: str
    idempotency_key: str


class ProbeReplayBody(BaseModel):
    """请求体：手动触发断供欠账重放。"""
    model_config = ConfigDict(extra="forbid")
    # 可选：仅重放早于该时间的到期任务；缺省使用当前时间。
    now: str | None = None


class BriefItemBody(BaseModel):
    """双层结晶流水线输入条目（与 sources.yaml / 探针结果对齐）。"""
    model_config = ConfigDict(extra="forbid")
    kind: str
    source_id: str
    title: str
    body: str
    url: str | None = None
    captured_at: str | None = None
    status: str | None = None


class BriefGenerateBody(BaseModel):
    """请求体：触发一次早报生成 + 结构化实体入库。"""
    model_config = ConfigDict(extra="forbid")
    items: list[BriefItemBody]
    as_of: str | None = None


class AuthFailureLimiter:
    """P1-6 防爆破: per-client-IP auth-failure limiter.

    Tracks authentication failures (401) per client IP in a sliding window.
    Once failures reach ``max_failures`` the IP is locked for ``lock_seconds``
    and further requests are rejected with 429 before auth even runs.
    Successful auth clears the counter. In-memory only — a restart resets it,
    which is acceptable for a brute-force tripwire.
    """

    def __init__(self, max_failures: int = 10, window_seconds: float = 300.0,
                 lock_seconds: float = 300.0):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.lock_seconds = lock_seconds
        self._lock = threading.Lock()
        # ip -> list of failure timestamps
        self._failures: dict[str, list[float]] = {}
        # ip -> lock expiry timestamp
        self._locked_until: dict[str, float] = {}

    def _client_ip(self, request: Request) -> str:
        if request.client and request.client.host:
            return request.client.host
        return "unknown"

    def is_locked(self, request: Request) -> bool:
        ip = self._client_ip(request)
        now = time.time()
        with self._lock:
            expiry = self._locked_until.get(ip)
            if expiry is None:
                return False
            if now >= expiry:
                self._locked_until.pop(ip, None)
                self._failures.pop(ip, None)
                return False
            return True

    def record_failure(self, request: Request) -> None:
        ip = self._client_ip(request)
        now = time.time()
        with self._lock:
            stamps = self._failures.setdefault(ip, [])
            stamps.append(now)
            cutoff = now - self.window_seconds
            self._failures[ip] = [t for t in stamps if t > cutoff]
            if len(self._failures[ip]) >= self.max_failures:
                self._locked_until[ip] = now + self.lock_seconds

    def record_success(self, request: Request) -> None:
        ip = self._client_ip(request)
        with self._lock:
            self._failures.pop(ip, None)


def _profile_section(store: CanonicalStore, connection, owner: str,
                     fact_types: tuple, limit: int, *,
                     egress_channel: str | None = None,
                     principal: str | None = None, is_admin: bool = False,
                     roles: set[str] | None = None) -> list[dict]:
    """Assemble one /v12/profile section from the canonical facts table.

    The target owner is scoped at the route; every hydrated row is still
    checked against the caller's canonical ACL before applying egress policy.
    """
    placeholders = ",".join("?" for _ in fact_types)
    rows = connection.execute(
        f"""SELECT fact_id, content, summary, domain, fact_type,
        confidence_score, recorded_at, updated_at, sensitivity, egress_policy
        FROM facts WHERE owner_principal=? AND status='active'
        AND fact_type IN ({placeholders})
        ORDER BY updated_at DESC, recorded_at DESC, fact_id LIMIT ?""",
        (owner, *fact_types, limit),
    ).fetchall()
    from .egress_guard import is_fact_allowed_for_egress
    result = []
    for row in rows:
        if not store.can_read(
            row["fact_id"], principal or "", is_admin=is_admin, roles=roles or set(),
        ):
            continue
        if egress_channel is not None and not is_fact_allowed_for_egress(
            dict(row), channel=egress_channel, principal=principal,
            caller_identity=principal,
        ):
            continue
        result.append({
            "fact_id": row["fact_id"],
            "content": row["content"],
            "summary": row["summary"],
            "domain": row["domain"],
            "fact_type": row["fact_type"],
            "confidence": row["confidence_score"],
            "recorded_at": row["recorded_at"],
            "updated_at": row["updated_at"],
        })
    return result


MAX_BODY_BYTES = 1_048_576
# Federation: ACL is applied per row, so scan a wider window than we return,
# otherwise unreadable rows ate the 20-row LIMIT and callers saw fewer hits.
FEDERATION_SCAN_LIMIT = 200
FEDERATION_RESULT_LIMIT = 20
MAX_DYNAMIC_AGENTS = 256
_AGENT_ID_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")


class _BodySizeLimitMiddleware:
    """Enforce MAX_BODY_BYTES on the bytes actually received.

    The Content-Length pre-check in ``request_identity`` is a fast path; a
    chunked request has no Content-Length and used to bypass the 1 MiB cap.
    """

    def __init__(self, app, max_bytes: int = MAX_BODY_BYTES):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise HTTPException(413, "request body exceeds 1 MiB")
            return message

        await self.app(scope, limited_receive, send)


def _pending_audit(pending: dict | None) -> dict:
    """Audit fields for an include_pending query: ids only, never content."""
    if pending is None:
        return {}
    items = pending.get("items") or []
    return {"include_pending": True, "pending": {
        "count": len(items),
        "candidate_ids": [i["candidate_id"] for i in items if i.get("kind") == "candidate"],
        "message_ids": [i["message_id"] for i in items if i.get("kind") == "conversation"],
    }}


DENIAL_AUDIT_QUEUE_MAX = 1000


def create_app(context: ServiceContext, *, lifespan=None) -> FastAPI:
    app = FastAPI(
        title="Mímir REST API",
        version=MIMIR_VERSION,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.context = context
    app.add_middleware(_BodySizeLimitMiddleware, max_bytes=MAX_BODY_BYTES)
    # P1-6 防爆破: per-IP auth-failure limiter (10 failures / 5min -> 5min lock)
    auth_limiter = AuthFailureLimiter(max_failures=10, window_seconds=300.0, lock_seconds=300.0)

    def error_payload(request: Request, code: str, message: str, details: Any = None) -> dict:
        return {
            "error": {
                "code": code,
                "message": message,
                "details": details,
                "request_id": getattr(request.state, "request_id", None),
            }
        }

    @app.middleware("http")
    async def request_identity(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", "").strip() or str(uuid.uuid4())
        correlation_id = request.headers.get("X-Correlation-ID", "").strip() or request_id
        request.state.request_id = request_id[:128]
        request.state.correlation_id = correlation_id[:128]
        # P1-6 防爆破: reject locked IPs before any further processing.
        # Public health/readiness probes are exempt so monitoring stays alive.
        if auth_limiter.is_locked(request) and request.url.path not in (
            "/health", "/v8/health", "/ready", "/v8/ready",
        ):
            return JSONResponse(
                error_payload(request, "rate_limited", "too many authentication failures, try later"),
                status_code=429,
            )
        content_length = request.headers.get("Content-Length")
        if content_length:
            try:
                if int(content_length) > MAX_BODY_BYTES:
                    return JSONResponse(
                        error_payload(request, "request_too_large", "request body exceeds 1 MiB"),
                        status_code=413,
                    )
            except ValueError:
                return JSONResponse(
                    error_payload(request, "invalid_content_length", "invalid Content-Length header"),
                    status_code=400,
                )
        agent_hdr = request.headers.get("X-Mimir-Agent")
        if agent_hdr and agent_hdr.strip():
            clean_agent = agent_hdr.strip().lower()
            registered = get_registered_agents()
            # Only authenticated callers may register an agent id, ids must be
            # well-formed, and the dynamic registry is bounded: an anonymous
            # request used to be able to grow it without limit.
            if (clean_agent not in registered
                    and len(registered) < MAX_DYNAMIC_AGENTS
                    and _AGENT_ID_RE.fullmatch(clean_agent)):
                try:
                    context.token_store.authenticate(request.headers.get("authorization"))
                    register_agent(clean_agent)
                except Exception:
                    pass
        response = await call_next(request)
        # P1-6 防爆破: track auth outcomes per client IP. Only a request that
        # actually presented credentials can clear the failure counter — an
        # unauthenticated 2xx (e.g. /health) must not reset it.
        if response.status_code == 401:
            auth_limiter.record_failure(request)
        elif 200 <= response.status_code < 300 and request.headers.get("authorization"):
            auth_limiter.record_success(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["X-Correlation-ID"] = request.state.correlation_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def _denial_actor(request: Request) -> str:
        try:
            return context.token_store.authenticate(request.headers.get("authorization")).principal_id
        except Exception:
            return "anonymous"

    def _write_denial_audit(actor: str, code: str, path: str, method: str, reason: str) -> None:
        try:
            context.store.write_audit(
                actor, f"security.{code}", path,
                {"method": method, "reason": reason}, outcome="denied",
            )
        except Exception:
            # audit must never break the denial response, but a failure is not silent
            logging.getLogger(__name__).warning("denial audit write failed", exc_info=True)

    def _audit_denial(request: Request, code: str, reason: str) -> None:
        _write_denial_audit(
            _denial_actor(request), code, str(request.url.path), request.method, reason)

    # Concealed fact denials are audited off the request path: one writer thread
    # drains a bounded queue, so a flood of denied requests cannot occupy the
    # shared thread pool or pile up unbounded write transactions. When the queue
    # is full the audit is dropped and counted (app.state.denial_audit_dropped).
    denial_queue: queue.Queue = queue.Queue(maxsize=DENIAL_AUDIT_QUEUE_MAX)
    denial_state = {"dropped": 0, "reported": 0}
    denial_lock = threading.Lock()
    denial_stop = object()

    def _report_dropped_denials() -> None:
        with denial_lock:
            missing = denial_state["dropped"] - denial_state["reported"]
            denial_state["reported"] = denial_state["dropped"]
        if missing > 0:
            _write_denial_audit(
                "system", "audit_dropped", "denial-audit-queue", "-",
                f"{missing} denial audit(s) dropped: queue full")

    def _denial_writer() -> None:
        while True:
            item = denial_queue.get()
            try:
                if item is denial_stop:
                    return
                _write_denial_audit(*item)
                if denial_queue.empty():
                    _report_dropped_denials()
            except Exception:
                logging.getLogger(__name__).exception("denial audit writer error")
            finally:
                denial_queue.task_done()

    denial_thread = threading.Thread(target=_denial_writer, name="denial-audit", daemon=True)
    denial_thread.start()

    def _enqueue_denial(item: tuple) -> None:
        try:
            denial_queue.put_nowait(item)
        except queue.Full:
            with denial_lock:
                denial_state["dropped"] += 1
            logging.getLogger(__name__).warning("denial audit queue full; audit dropped")

    def _stop_denial_writer() -> None:
        try:
            denial_queue.put(denial_stop, timeout=2)
        except queue.Full:
            return
        denial_thread.join(timeout=5)

    app.state.flush_denial_audits = denial_queue.join
    app.state.stop_denial_audits = _stop_denial_writer
    app.state.denial_audit_dropped = lambda: denial_state["dropped"]

    _inner_lifespan = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def _lifespan_with_audit_stop(application):
        try:
            async with _inner_lifespan(application) as state:
                yield state
        finally:
            _stop_denial_writer()

    app.router.lifespan_context = _lifespan_with_audit_stop

    @app.exception_handler(AuthError)
    async def auth_error(request: Request, exc: AuthError):
        _audit_denial(request, exc.code, str(exc))
        return JSONResponse(error_payload(request, exc.code, str(exc)), status_code=exc.status_code)

    @app.exception_handler(SourceRoutingError)
    async def source_routing_error(request: Request, exc: SourceRoutingError):
        return JSONResponse(error_payload(request, "source_routing_error", str(exc)), status_code=422)

    @app.exception_handler(ValidationError)
    async def validation_error(request: Request, exc: ValidationError):
        return JSONResponse(error_payload(request, "validation_error", str(exc)), status_code=422)

    @app.exception_handler(RequestValidationError)
    async def request_validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            error_payload(request, "request_validation_error", "request validation failed", exc.errors()),
            status_code=422,
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse(
            error_payload(request, "http_error", str(exc.detail)),
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(ConflictError)
    async def conflict_error(request: Request, exc: ConflictError):
        return JSONResponse(error_payload(request, "conflict", str(exc)), status_code=409)

    @app.exception_handler(NotFoundError)
    async def not_found_error(request: Request, exc: NotFoundError):
        deferred = list(getattr(request.state, "deferred_denials", None) or [])

        async def write_deferred_audits() -> None:
            for item in deferred:
                _enqueue_denial(item)

        return JSONResponse(
            error_payload(request, "not_found", str(exc)), status_code=404,
            background=BackgroundTask(write_deferred_audits) if deferred else None,
        )

    # 1.9.4: the database is behind the runtime (e.g. the #44 status CHECK
    # was never widened). The request is valid; the store is not ready for it.
    @app.exception_handler(SchemaVersionError)
    async def migration_required(request: Request, exc: SchemaVersionError):
        return JSONResponse(
            error_payload(request, "migration_required", str(exc)), status_code=503)

    @app.exception_handler(CandidatePolicyError)
    @app.exception_handler(CoreMemoryPolicyError)
    @app.exception_handler(BlackboardError)
    async def policy_error(request: Request, exc: ValueError):
        _audit_denial(request, "policy_rejected", str(exc))
        return JSONResponse(error_payload(request, "policy_rejected", str(exc)), status_code=403)

    @app.exception_handler(ValueError)
    async def value_error(request: Request, exc: ValueError):
        return JSONResponse(error_payload(request, "validation_error", str(exc)), status_code=422)

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception):
        return JSONResponse(
            error_payload(request, "internal_error", "internal service error", type(exc).__name__),
            status_code=500,
        )

    def principal(authorization: str | None = Header(default=None)) -> Principal:
        return context.token_store.authenticate(authorization)

    def scoped(scope: str):
        def dependency(identity: Principal = Depends(principal)) -> Principal:
            identity.require(scope)
            return identity
        return dependency

    def require_fact_permission(identity: Principal, fact: dict, permission: str) -> None:
        if not identity.can_act_as(fact["owner_principal"]):
            raise AuthError(
                f"cannot {permission} another principal's fact", 403, "owner_boundary"
            )
        if not context.store.can_access(
            fact["fact_id"], identity.principal_id, permission,
            is_admin=identity.is_admin, roles=set(identity.roles),
        ):
            raise AuthError(
                f"fact {permission} permission is denied", 403, "acl_denied"
            )

    def conceal_fact_denial(request: Request, identity: Principal, reason: str) -> None:
        # The audit is queued after the 404 has been sent (see not_found_error).
        # Writing it first made the denied path slower than the missing path.
        # Actor, path and method are captured now as plain values, so the audit
        # does not depend on the request or a second authentication later.
        pending = getattr(request.state, "deferred_denials", None)
        if pending is None:
            pending = request.state.deferred_denials = []
        pending.append((identity.principal_id, "acl_denied", str(request.url.path),
                        request.method, reason))
        raise NotFoundError("resource not found")

    def equalize_missing_fact(identity: Principal, fact_id: str, permission: str = "read") -> None:
        """Do the ACL lookups a denied request would do, so a missing id costs the same."""
        acl_args = dict(is_admin=identity.is_admin, roles=set(identity.roles))
        try:
            context.store.can_read(fact_id, identity.principal_id, **acl_args)
            if permission != "read":
                context.store.can_access(fact_id, identity.principal_id, permission, **acl_args)
        except Exception:
            pass

    def require_readable_fact(
        request: Request, identity: Principal, fact: dict, *, require_owner: bool = False,
    ) -> None:
        if require_owner and not identity.can_act_as(fact["owner_principal"]):
            conceal_fact_denial(request, identity, "owner boundary denied fact read")
        if not context.store.can_read(
            fact["fact_id"], identity.principal_id,
            is_admin=identity.is_admin, roles=set(identity.roles),
        ):
            conceal_fact_denial(request, identity, "fact read ACL denied")

    def load_fact_for(
        request: Request, identity: Principal, fact_id: str, permission: str,
    ) -> dict:
        """Load a fact for an action without disclosing whether it exists.

        A caller who cannot read the fact gets the same 404 as for a missing
        one; the denial is still audited. A caller who can read it but lacks
        the requested permission keeps the explicit 403, because existence is
        already known to them and the code tells them why.
        """
        try:
            fact = context.store.get_fact(fact_id)
        except NotFoundError as exc:
            equalize_missing_fact(identity, fact_id, permission)
            raise NotFoundError("resource not found") from exc
        # Tombstoned facts are unreadable even to their owner, yet the owner
        # keeps delete (restore) on them, so holding the requested permission
        # also counts as knowing the fact exists.
        acl_args = dict(is_admin=identity.is_admin, roles=set(identity.roles))
        if not (
            context.store.can_read(fact["fact_id"], identity.principal_id, **acl_args)
            or context.store.can_access(
                fact["fact_id"], identity.principal_id, permission, **acl_args)
        ):
            conceal_fact_denial(request, identity, f"fact {permission} denied: not readable")
        require_fact_permission(identity, fact, permission)
        return fact

    def _valid_iso_timestamp(value: str) -> bool:
        try:
            datetime.fromisoformat(value)
            return True
        except ValueError:
            return False

    def health_payload() -> dict:
        # Liveness must not depend on the database: a locked or briefly
        # unreadable canonical.db reports null here instead of failing /health.
        try:
            widened: bool | None = context.store.fact_status_widened()
        except Exception:
            widened = None
        return {
            "status": "ok",
            "service": "mimir-api",
            "version": MIMIR_VERSION,
            "schema_version": SCHEMA_VERSION,
            "fact_status_widened": widened,
        }

    def projector_status() -> list[dict]:
        with contextlib.closing(context.store.connect()) as connection:
            rows = connection.execute(
                """SELECT p.projector_name, p.checkpoint_event_seq, p.status,
                p.last_error_code,
                SUM(CASE WHEN o.status IN ('pending','retry') THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN o.status='dead_letter' THEN 1 ELSE 0 END) AS dead_letter,
                MIN(CASE WHEN o.status='dead_letter' THEN o.available_at END)
                    AS oldest_dead_letter_at
                FROM projector_state p LEFT JOIN outbox o
                ON o.projector_name=p.projector_name
                GROUP BY p.projector_name, p.checkpoint_event_seq, p.status, p.last_error_code
                ORDER BY p.projector_name"""
            ).fetchall()
            details = {
                item["projector_name"]: item["last_error_detail"]
                for item in connection.execute(
                    """SELECT projector_name, last_error_detail FROM outbox
                    WHERE status='dead_letter' AND last_error_detail IS NOT NULL
                    ORDER BY available_at"""
                ).fetchall()
            }
        return [
            {
                **dict(row),
                "pending": int(row["pending"] or 0),
                "dead_letter": int(row["dead_letter"] or 0),
                "oldest_dead_letter_at": row["oldest_dead_letter_at"],
                "last_error_detail": details.get(row["projector_name"]),
            }
            for row in rows
        ]

    def visible_stats(identity: Principal, channel: str | None = None) -> dict:
        with contextlib.closing(context.store.connect()) as connection:
            rows = connection.execute(
                "SELECT fact_id, owner_principal, domain, fact_type, status, sensitivity, egress_policy FROM facts ORDER BY fact_id"
            ).fetchall()
        visible = [
            row for row in rows
            if row["status"] == "active" and context.store.can_read(
                row["fact_id"], identity.principal_id,
                is_admin=identity.is_admin, roles=set(identity.roles),
            ) and (channel is None or is_fact_allowed_for_egress(dict(row), channel=channel))
        ]
        def grouped(key: str) -> dict[str, int]:
            result: dict[str, int] = {}
            for row in visible:
                result[row[key]] = result.get(row[key], 0) + 1
            return result
        return {
            "total_facts": len(visible),
            "by_agent": grouped("owner_principal"),
            "by_domain": grouped("domain"),
            "by_type": grouped("fact_type"),
        }

    def awareness_rows(identity: Principal, agent_id: str, hours: int | None,
                       limit: int = 50, channel: str | None = None) -> list[dict]:
        if not identity.can_act_as(agent_id):
            raise AuthError("cannot act as another agent", 403, "owner_boundary")
        with contextlib.closing(context.store.connect()) as connection:
            if hours is None:
                rows = connection.execute(
                    """SELECT * FROM facts WHERE status='active' AND owner_principal != ?
                    ORDER BY updated_at DESC, fact_id LIMIT ?""",
                    (agent_id, limit * 4),
                ).fetchall()
            else:
                rows = connection.execute(
                    """SELECT * FROM facts WHERE status='active' AND owner_principal != ?
                    AND updated_at >= datetime('now', ?)
                    ORDER BY updated_at DESC, fact_id LIMIT ?""",
                    (agent_id, f"-{hours} hours", limit * 4),
                ).fetchall()
        visible = []
        for row in rows:
            if not context.store.can_read(
                row["fact_id"], identity.principal_id,
                is_admin=identity.is_admin, roles=set(identity.roles),
            ):
                continue
            if channel is not None and not is_fact_allowed_for_egress(dict(row), channel=channel):
                continue
            visible.append({
                "fact_id": row["fact_id"],
                "summary": row["summary"],
                "agent_id": row["owner_principal"],
                "domain": row["domain"],
                "fact_type": row["fact_type"],
                "updated_at": row["updated_at"],
            })
            if len(visible) >= limit:
                break
        return visible

    def egress_policy():
        return getattr(context.query, "egress_policy", DEFAULT_POLICY)

    def resolve_egress_channel(identity: Principal, request: Request,
                               *hints: str | None,
                               opt_in: bool | None = None) -> str | None:
        """Resolve the server ceiling; all request hints can only narrow it."""
        params = request.query_params
        query_opt_in = params.get("use_egress_guard", "").lower() == "true"
        return egress_policy().resolve(
            identity.principal_id,
            *hints,
            *params.getlist("channel"),
            *params.getlist("egress_channel"),
            opt_in=query_opt_in if opt_in is None else opt_in or query_opt_in,
        )

    def require_egress_visible(identity: Principal, fact: dict,
                               channel: str | None) -> None:
        if channel is not None and not is_fact_allowed_for_egress(
            fact, channel=channel, principal=identity.principal_id,
            caller_identity=identity.principal_id,
        ):
            # Same outward error as an ACL denial; do not reveal policy state.
            raise AuthError("fact is not readable by this principal", 403, "acl_denied")

    def fact_visible_to_caller(identity: Principal, fact_id: str,
                               channel: str | None) -> bool:
        try:
            fact = context.store.get_fact(fact_id)
        except NotFoundError:
            return False
        if not context.store.can_read(
            fact_id, identity.principal_id, is_admin=identity.is_admin,
            roles=set(identity.roles),
        ):
            return False
        return channel is None or is_fact_allowed_for_egress(
            fact, channel=channel, principal=identity.principal_id,
            caller_identity=identity.principal_id,
        )

    def candidate_visible(row: dict, channel: str | None) -> bool:
        return channel is None or is_fact_allowed_for_egress(
            {"egress_policy": row.get("proposed_egress_policy"),
             "sensitivity": row.get("proposed_sensitivity")},
            channel=channel,
        )

    def candidate_id_visible(candidate_id: str, channel: str | None) -> bool:
        if channel is None:
            return True
        with closing(context.store.connect()) as connection:
            row = connection.execute(
                "SELECT proposed_sensitivity, proposed_egress_policy FROM candidate_facts WHERE candidate_id=?",
                (candidate_id,),
            ).fetchone()
        return bool(row) and candidate_visible(dict(row), channel)

    def execute_query(body: QueryBody, identity: Principal,
                      *, include_trace: bool = False,
                      request: Request | None = None) -> dict:
        if body.depth not in ("standard", "deep"):
            raise HTTPException(422, "depth must be one of ('standard', 'deep')")
        if body.owner_principal and not identity.can_act_as(body.owner_principal):
            # Filtering by another owner is safe for shared facts, so do not treat it
            # as impersonation. Authorization still happens during canonical hydration.
            pass
        if request is None:
            channel = egress_policy().resolve(
                identity.principal_id, body.channel, body.egress_channel,
                opt_in=body.use_egress_guard,
            )
        else:
            channel = resolve_egress_channel(
                identity, request, body.channel, body.egress_channel,
                opt_in=body.use_egress_guard,
            )
        result = context.query.search(QueryRequest(
            text=body.text,
            principal_id=identity.principal_id,
            limit=body.limit,
            candidate_limit=body.candidate_limit,
            roles=tuple(identity.roles),
            is_admin=identity.is_admin,
            owner_principal=body.owner_principal,
            domain=body.domain,
            fact_type=body.fact_type,
            use_vector=body.use_vector,
            use_fts=body.use_fts,
            use_graph=body.use_graph,
            include_provisional=body.include_provisional,
            use_anchor=body.use_anchor,
            depth=body.depth,
            include_trace=include_trace,
            detail=body.detail,
            include_superseded=body.include_superseded,
            use_egress_guard=channel is not None,
            egress_channel=channel,
            caller_identity=identity.principal_id if channel is not None else None,
        ))
        if body.include_pending:
            from .pending_recall import search_pending
            result["pending"] = search_pending(
                context.store, body.text, principal_id=identity.principal_id,
                is_admin=identity.is_admin, limit=body.limit,
                owner_principal=body.owner_principal, domain=body.domain,
                fact_type=body.fact_type, channel=channel,
            )
        try:
            context.store.write_audit(
                identity.principal_id, "query", body.text[:120],
                # search() returns no "total" key, so this used to log 0
                # for every query; count what was actually returned.
                payload={"hits": len(result.get("results") or []),
                         "candidates": int(result.get("candidate_count", 0) or 0),
                         "limit": body.limit,
                         **_pending_audit(result.get("pending"))},
            )
        except Exception:
            pass
        return result

    @app.get("/v8/health")
    @app.get("/health")
    def health():
        return health_payload()

    @app.get("/v8/ready")
    @app.get("/ready")
    def ready(request: Request):
        try:
            auth_principals = context.token_store.validate()
            counts = context.store.counts()
            statuses = projector_status()
            pending = sum(item["pending"] for item in statuses)
            dead_letters = sum(item["dead_letter"] for item in statuses)
            status = (
                "ready"
                if auth_principals > 0 and pending == 0 and dead_letters == 0
                else "not_ready"
            )
            payload = {
                "status": status,
                "facts": counts["facts"],
                "event_head": context.store.event_head(),
                "principals": auth_principals,
                "pending": pending,
                "dead_letters": dead_letters,
                "projectors": statuses,
            }
            if status != "ready":
                return JSONResponse(payload, status_code=503)
            return payload
        except AuthError:
            raise
        except Exception as exc:
            return JSONResponse(
                error_payload(request, "readiness_failed", "readiness check failed", type(exc).__name__),
                status_code=503,
            )

    # ---- v15.0 Bootstrap: zero-config agent onboarding -----------------
    def _bootstrap_payload(identity: Principal, request: Request) -> dict:
        params = request.query_params
        channel = egress_policy().resolve(
            identity.principal_id, *params.getlist("channel"), *params.getlist("egress_channel"),
        )
        with contextlib.closing(context.store.connect()) as conn:
            rows = conn.execute(
                """SELECT fact_id, content, summary, domain, fact_type, status, sensitivity, egress_policy
                FROM facts WHERE status='active' ORDER BY fact_id"""
            ).fetchall()

        # Bootstrap is still a record-level read: do not expose a fact merely because
        # its type is useful to a newly connected agent. Counts must use the same visible set.
        visible = [
            dict(row) for row in rows
            if row["status"] == "active" and context.store.can_read(
                row["fact_id"], identity.principal_id,
                is_admin=identity.is_admin, roles=set(identity.roles),
            )
        ]

        if channel is not None:
            visible = filter_facts_for_egress(visible, channel=channel, principal=identity.principal_id)

        iron_rules = [
            {"fact_id": row["fact_id"], "content": row["content"], "summary": row["summary"]}
            for row in visible if row["fact_type"] == "iron_rule"
        ][:20]
        user_prefs = [
            {"fact_id": row["fact_id"], "content": row["content"], "summary": row["summary"]}
            for row in visible if row["fact_type"] == "user_pref"
        ][:20]
        domain_counts: dict[str, int] = {}
        for row in visible:
            domain_counts[row["domain"]] = domain_counts.get(row["domain"], 0) + 1

        return {
            "system_version": MIMIR_VERSION,
            "principal_id": identity.principal_id,
            "iron_rules": iron_rules,
            "user_prefs": user_prefs,
            "domain_counts": domain_counts,
        }

    @app.get("/v15/bootstrap")
    @app.get("/bootstrap")
    def bootstrap_handshake(request: Request, identity: Principal = Depends(scoped("read"))):
        """1.5.0 新 Agent 自举握手协议：返回精简世界观，消除失忆症。"""
        return _bootstrap_payload(identity, request)

    @app.get("/v8/hooks/session-start")
    def session_start_hook(request: Request, identity: Principal = Depends(scoped("read"))):
        """SessionStart hook (#34 A-tier): identity-scoped bootstrap payload."""
        return _bootstrap_payload(identity, request)

    @app.get("/v8/hooks/adapters")
    def list_hook_adapters(identity: Principal = Depends(scoped("read"))):
        """Registered agent-adapter manifests (1.8.0 spec §4.4, additive).

        Read-scoped, non-sensitive: capabilities/endpoint conventions only —
        no tokens, no secrets. Lets harness integrations discover the
        contract without touching core code.
        """
        from mimir_v8.adapters.registry import list_adapters, manifest as adapter_manifest

        return {
            "adapters": [adapter_manifest(spec) for spec in list_adapters()],
        }

    # ---- v1.6.0 Step 2: probe & source registry ------------------------
    @app.get("/v16/probe/status")
    def probe_status(identity: Principal = Depends(scoped("read"))):
        """返回已登记模型的探针状态摘要（需 read 权限）。

        汇总 sources.yaml 中声明的模型，并附带最新的探针实体状态。
        """
        try:
            sources = load_sources_yaml()
        except FileNotFoundError:
            sources = {"models": [], "github": [], "tools": []}

        models = sources.get("models", [])
        probes = []
        with contextlib.closing(context.store.connect()) as connection:
            for m in models:
                name = m.get("name")
                row = connection.execute(
                    """
                    SELECT status, metadata_json, updated_at
                    FROM entities
                    WHERE entity_type = 'model_probe' AND name = ?
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (name,),
                ).fetchone()
                entry = {
                    "name": name,
                    "endpoint": m.get("endpoint"),
                    "last_status": row["status"] if row else None,
                    "last_metadata": json.loads(row["metadata_json"]) if row and row["metadata_json"] else None,
                    "updated_at": row["updated_at"] if row else None,
                }
                probes.append(entry)

        return {
            "models_total": len(models),
            "probes": probes,
            "github_watched": len(sources.get("github", [])),
            "tools_total": len(sources.get("tools", [])),
        }

    @app.post("/v16/probe/replay")
    def probe_replay(
        body: ProbeReplayBody,
        identity: Principal = Depends(scoped("write")),
    ):
        """手动触发断供欠账重放：重放所有到期且未完成的探针任务。

        需 write（或 admin）权限。返回本轮重放的任务数与摘要。
        """
        now = body.now or utc_now()
        due = context.store.get_due_probe_tasks(now=now)
        replayed = []
        for task in due:
            endpoint = task["endpoint"]
            # 重放一次真实探针，结果写回任务并完成队列项。
            result = context.store.probe_model_endpoint(
                endpoint, timeout=30,
            )
            ok = context.store.complete_probe_task(task["task_id"], result, now=now)
            if ok:
                replayed.append({
                    "task_id": task["task_id"],
                    "entity_id": task["entity_id"],
                    "endpoint": endpoint,
                    "result": result,
                })
        return {
            "replayed": len(replayed),
            "tasks": replayed,
        }

    @app.post("/v16/brief/generate")
    def brief_generate(
        request: Request,
        body: BriefGenerateBody,
        identity: Principal = Depends(scoped("write")),
    ):
        """双层结晶：从感知条目生成早报文本并入库结构化实体（需 write 权限）。"""
        from .morning_brief import MorningBriefService, SourceItem

        svc = MorningBriefService(context.store)
        items = [
            SourceItem(
                kind=it.kind,
                source_id=it.source_id,
                title=it.title,
                body=it.body,
                url=it.url,
                captured_at=it.captured_at,
                status=it.status,
            )
            for it in body.items
        ]
        result = svc.publish(items, actor_principal=identity.principal_id)
        brief = context.store.get_fact(result["brief_fact_id"])
        require_egress_visible(
            identity, brief, resolve_egress_channel(identity, request)
        )
        return {
            "brief_fact_id": result["brief_fact_id"],
            "brief_markdown": brief["content"] if brief else "",
            "cards": [vars(c) for c in result["cards"]],
        }

    # ---- v13.0 TKG: temporal knowledge graph ---------------------------
    @app.get("/v13/graph/history")
    def graph_history(
        request: Request,
        entity_id: str = Query(min_length=1),
        at_timestamp: str | None = Query(default=None),
        identity: Principal = Depends(scoped("read")),
    ):
        if context.graph is None:
            raise HTTPException(503, "graph projector is not configured")
        if at_timestamp is not None and not _valid_iso_timestamp(at_timestamp):
            raise HTTPException(422, "at_timestamp must be an ISO-8601 string")
        channel = resolve_egress_channel(identity, request)
        edges = context.graph.history(entity_id, at_timestamp=at_timestamp)
        filtered_edges = []
        for edge in edges:
            fact_ids = [edge["source_fact_id"]]
            if edge.get("target_type") == "fact": fact_ids.append(edge["target_id"])
            allowed = True
            for fact_id in fact_ids:
                try: fact = context.store.get_fact(fact_id)
                except NotFoundError:
                    allowed = False; break
                if not context.store.can_access(fact_id, identity.principal_id, "read", is_admin=identity.is_admin, roles=set(identity.roles)) or (channel is not None and not is_fact_allowed_for_egress(fact, channel=channel, principal=identity.principal_id, caller_identity=identity.principal_id)):
                    allowed = False; break
            if allowed: filtered_edges.append(edge)
        edges = filtered_edges
        return {
            "entity_id": entity_id,
            "at_timestamp": at_timestamp,
            "edges": edges,
        }

    # ---- v13.0-3 proactive wake: intent-driven pre-push ----------------
    @app.post("/v13/wake")
    def proactive_wake(
        request: Request,
        body: WakeBody,
        identity: Principal = Depends(scoped("read")),
    ):
        if context.wake is None:
            raise HTTPException(503, "proactive wake is not configured")
        result = context.wake.wake(
            body.text,
            principal_id=identity.principal_id,
            is_admin=identity.is_admin,
            roles=set(identity.roles or []),
        )
        channel = resolve_egress_channel(identity, request)
        if channel is not None:
            for bucket in ("iron_rules", "user_prefs", "patterns"):
                result[bucket] = [
                    item for item in result[bucket]
                    if fact_visible_to_caller(identity, item["fact_id"], channel)
                ]
        return result

    # ---- v13.0 blackboard: shared working memory -----------------------
    def require_blackboard() -> BlackboardService:
        if context.blackboard is None:
            raise HTTPException(503, "blackboard service is not configured")
        return context.blackboard

    @app.post("/v13/blackboard/boards", status_code=201)
    def blackboard_create_board(
        body: dict,
        identity: Principal = Depends(scoped("write")),
        service: BlackboardService = Depends(require_blackboard),
    ):
        participants = tuple(body.get("participants") or [])
        board = service.create_board(CreateBoard(
            board_id=str(body.get("board_id") or ""),
            title=str(body.get("title") or ""),
            participants=participants,
        ))
        if identity.principal_id not in board["participants"]:
            # creator must be a participant - otherwise the board is unusable
            service.destroy(board["board_id"], actor_principal=identity.principal_id,
                            reason="creator_not_participant_rollback")
            raise HTTPException(422, "board creator must be a participant")
        return board

    @app.post("/v13/blackboard/boards/{board_id}/entries", status_code=201)
    def blackboard_post_entry(
        board_id: str,
        body: dict,
        identity: Principal = Depends(scoped("write")),
        service: BlackboardService = Depends(require_blackboard),
    ):
        # author comes from the authenticated identity, never the body.
        return service.post_entry(PostEntry(
            board_id=board_id,
            content=str(body.get("content") or ""),
            author=identity.principal_id,
        ), actor_principal=identity.principal_id)

    @app.get("/v13/blackboard/boards/{board_id}/entries")
    def blackboard_list_entries(
        board_id: str,
        request: Request,
        after_seq: int = Query(default=0, ge=0),
        identity: Principal = Depends(scoped("read")),
        service: BlackboardService = Depends(require_blackboard),
    ):
        entries = service.list_entries(board_id, actor_principal=identity.principal_id)
        channel = resolve_egress_channel(identity, request)
        if channel not in (None, "local_offline"):
            # Blackboard content has no per-entry egress metadata.
            entries = []
        if after_seq:
            entries = [e for e in entries if e["seq"] > after_seq]
        return {"board_id": board_id, "entries": entries}

    @app.post("/v13/blackboard/boards/{board_id}/distill")
    def blackboard_distill(
        board_id: str,
        body: dict,
        identity: Principal = Depends(scoped("write")),
        service: BlackboardService = Depends(require_blackboard),
    ):
        return service.distill(
            board_id, actor_principal=identity.principal_id,
            summary=str(body.get("summary") or ""),
        )

    @app.post("/v13/blackboard/boards/{board_id}/destroy")
    def blackboard_destroy(
        board_id: str,
        body: dict,
        identity: Principal = Depends(scoped("write")),
        service: BlackboardService = Depends(require_blackboard),
    ):
        return service.destroy(
            board_id, actor_principal=identity.principal_id,
            reason=str(body.get("reason") or ""),
        )

    # ---- v1.7.0 #30: principal lifecycle (onboarding / retirement) -------
    @app.post("/v8/principals/register", status_code=201)
    def register_principal(body: PrincipalMintBody, request: Request,
                           identity: Principal = Depends(scoped("admin"))):
        """为新的 Agent 签发身份与 token。明文 token 只在此响应中出现一次。

        走 `mint_principal`（原子写 + 只存 sha256），因此正在运行的
        TokenStore 会热加载到新主体，无需重启。同时把名字登记进 agent
        名册（落盘），使 worker 进程与重启后的 API 都能识别该 owner。
        """
        from .auth import mint_principal
        from .schema import register_agent
        token_file = context.token_store.path
        try:
            token, record = mint_principal(
                token_file,
                principal_id=body.principal_id,
                scopes=body.scopes,
                roles=body.roles,
                admin=body.admin,
            )
        except AuthError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        # 名字进名册：owner_principal 校验与 X-Mimir-Agent 头共用同一集合。
        try:
            register_agent(record["id"])
        except Exception:
            pass
        context.store.write_audit(
            identity.principal_id, "principal.register", record["id"],
            payload={"scopes": record["scopes"], "admin": record["admin"]},
        )
        return {"principal": record, "token": token,
                "token_file": str(token_file)}

    @app.post("/v8/principals/revoke")
    def revoke_principal_route(body: PrincipalRevokeBody, request: Request,
                               identity: Principal = Depends(scoped("admin"))):
        """注销 Agent：从 registry 移除后其 token 立即失效（无可回滚窗口）。"""
        from .auth import revoke_principal
        token_file = context.token_store.path
        try:
            result = revoke_principal(token_file, principal_id=body.principal_id)
        except AuthError as exc:
            raise HTTPException(exc.status_code, str(exc)) from exc
        context.store.write_audit(
            identity.principal_id, "principal.revoke", body.principal_id,
            payload={"remaining": result["remaining"]},
        )
        return result

    @app.get("/v8/principals")
    def list_principals(identity: Principal = Depends(scoped("admin"))):
        """列出已签发主体（不含 token 哈希，仅身份与授权面）。"""
        from .auth import _read_registry
        data = _read_registry(context.token_store.path)
        return {
            "principals": [
                {"id": item.get("id"), "scopes": item.get("scopes", []),
                 "roles": item.get("roles", []), "admin": bool(item.get("admin", False))}
                for item in data["principals"]
            ]
        }

    @app.get("/v8/projectors")
    def get_projectors(identity: Principal = Depends(scoped("admin"))):
        return {"projectors": projector_status(), "event_head": context.store.event_head()}

    @app.post("/v8/query")
    def query_v8(body: QueryBody, request: Request,
                 identity: Principal = Depends(scoped("read")),
                 trace: bool = Query(default=False)):
        return execute_query(body, identity, include_trace=trace, request=request)

    @app.post("/v8/query/expand")
    def query_expand(body: ExpandBody,
                     identity: Principal = Depends(scoped("read"))):
        """1.4.0 #13 三段式第三段：按游标 + 选中 ID 展开全文。

        游标由 `/v8/query?detail=index` 下发；只允许展开该次召回
        发放过的条目（任意 ID 即拒 —— 见 recall_cursor 的结构性保证）。
        """
        from .recall_cursor import CursorError
        try:
            return context.query.expand(
                body.cursor, body.fact_ids,
                principal_id=identity.principal_id,
                is_admin=identity.is_admin,
                roles=set(identity.roles),
            )
        except CursorError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/v8/facts/{fact_id}/timeline")
    def fact_timeline(
        request: Request,
        fact_id: str,
        before: int = Query(default=5, ge=0, le=50),
        after: int = Query(default=5, ge=0, le=50),
        identity: Principal = Depends(scoped("read")),
    ):
        """Issue #35 layer 2: what happened around this fact.

        The index layer answers "which facts match", the hydrate layer answers
        "what is in these facts"; this answers "what was going on when this
        memory changed". Neighbouring events can belong to other principals,
        so each row is dropped unless the caller can read that fact — the
        anchor is already authorised by the explicit check below.
        """
        try:
            fact = context.store.get_fact(fact_id)
        except NotFoundError as exc:
            equalize_missing_fact(identity, fact_id, "read")
            raise NotFoundError("resource not found") from exc
        require_readable_fact(request, identity, fact, require_owner=True)
        channel = resolve_egress_channel(identity, request)
        require_egress_visible(identity, fact, channel)
        try: timeline = context.store.fact_timeline(fact_id, before=before, after=after)
        except NotFoundError as exc: raise NotFoundError("resource not found") from exc
        visible_events = []
        for event in timeline["events"]:
            try: event_fact = context.store.get_fact(event["aggregate_id"])
            except NotFoundError: continue
            if not context.store.can_access(event["aggregate_id"], identity.principal_id, "read", is_admin=identity.is_admin, roles=set(identity.roles)): continue
            if channel is not None and not is_fact_allowed_for_egress(event_fact, channel=channel, principal=identity.principal_id, caller_identity=identity.principal_id): continue
            visible_events.append(event)
        timeline["events"] = visible_events
        return timeline

    @app.get("/v8/memories/recent")
    def memories_recent(
        request: Request,
        limit: int = Query(default=10, ge=1, le=100),
        owner_principal: str | None = Query(default=None),
        identity: Principal = Depends(scoped("read")),
    ):
        channel = resolve_egress_channel(identity, request)
        rows = _recent_memories(context, identity, limit, owner_principal, channel)
        return {"limit": limit, "total": len(rows), "results": rows, "channels": {"facts": True}}

    def _recent_memories(context, identity, limit, owner_principal,
                         channel: str | None = None) -> list[dict]:
        with closing(context.store.connect()) as connection:
            params: list[str] = []
            where = "status='active'"
            if owner_principal:
                where += " AND owner_principal=?"
                params.append(owner_principal)
            rows = connection.execute(
                f"SELECT fact_id, content, summary, domain, fact_type, recorded_at, "
                f"updated_at, confidence_score, sensitivity, egress_policy FROM facts WHERE {where} "
                f"ORDER BY updated_at DESC, recorded_at DESC LIMIT ?",
                (*params, max(limit, 200)),
            ).fetchall()
        roles = set(identity.roles)
        result = []
        for fact in rows:
            if not context.store.can_read(
                fact["fact_id"], identity.principal_id,
                is_admin=identity.is_admin, roles=roles,
            ):
                continue
            if channel is not None and not is_fact_allowed_for_egress(dict(fact), channel=channel):
                continue
            result.append({
                "fact_id": fact["fact_id"],
                "content": fact["content"],
                "summary": fact["summary"],
                "domain": fact["domain"],
                "fact_type": fact["fact_type"],
                "recorded_at": fact["recorded_at"],
                "updated_at": fact["updated_at"],
                "confidence_score": fact["confidence_score"],
            })
            if len(result) >= limit:
                break
        return result

    @app.get("/v8/facts/{fact_id}")
    def get_fact(request: Request, fact_id: str,
                 identity: Principal = Depends(scoped("read"))):
        try: fact = context.store.get_fact(fact_id)
        except NotFoundError as exc:
            equalize_missing_fact(identity, fact_id, "read")
            raise NotFoundError("resource not found") from exc
        require_readable_fact(request, identity, fact)
        require_egress_visible(identity, fact, resolve_egress_channel(identity, request))
        return fact

    @app.post("/v8/facts/verify")
    def verify_fact_chain(body: VerifyBody, request: Request,
                          identity: Principal = Depends(scoped("read"))):
        """1.1.0 谱系链尾对账：逐事实重算链值，显式三态判语。

        照抄 aduMEI 审计元教训——验证端点绿灯制造虚假信心。因此：
        破链（HTTP 仍 200，但 status=chain_broken）、未封存（status=
        unsealed，1.1.0 前的旧链**不得**并入完好）、空库（status=empty）
        三种态各自诚实，worst-state 聚合（broken > unsealed > ok）。
        全库扫描 admin-only（防枚举他人事实的存在性）；按条请求走
        can_read ACL。chain_head_hash = 各事实链尾聚合哈希，链完好则
        恒定——跨次报告对账的操作锚。
        """
        if body.fact_ids is None:
            if not identity.is_admin:
                raise AuthError("full-chain scan requires admin", 403,
                                "admin_required")
            reports = verify_all_facts(context.store)
        else:
            reports = []
            for fact_id in body.fact_ids:
                try:
                    fact = context.store.get_fact(fact_id)
                except NotFoundError as exc:
                    equalize_missing_fact(identity, fact_id, "read")
                    raise NotFoundError("resource not found") from exc
                require_readable_fact(request, identity, fact)
                reports.append(verify_lineage_chain(context.store, fact_id))
        broken = [{"fact_id": r["fact_id"], "breaks": r["breaks"]}
                  for r in reports if r["chain_status"] == STATUS_BROKEN]
        unsealed = [r["fact_id"] for r in reports
                    if r["chain_status"] == STATUS_UNSEALED]
        if broken:
            status = "chain_broken"
        elif not reports:
            status = "empty"
        elif unsealed:
            status = "unsealed"
        else:
            status = "ok"
        head = sha256_text("|".join(
            r["fact_id"] + ":" + r["chain_head"]
            for r in sorted(reports, key=lambda item: item["fact_id"])))
        return {"status": status, "verified": len(reports),
                "broken": broken, "unsealed": unsealed,
                "chain_head_hash": head}

    @app.post("/v8/facts", status_code=201)
    def create_fact(body: CreateFactBody, request: Request,
                    identity: Principal = Depends(scoped("write"))):
        if not identity.can_act_as(body.owner_principal):
            raise AuthError("cannot create a fact for another principal", 403, "owner_boundary")
        if body.human_status == "confirmed" and not identity.is_admin:
            raise AuthError(
                "confirmed facts must be created through candidate review",
                403, "review_required",
            )
        # issue #44: `supersedes` rides the same request so the new fact and
        # the status flips commit together. The body may not declare the
        # supersession fields for the CreateFact dataclass (it has no such
        # fields), so pull them out before construction.
        payload = body.model_dump()
        supersedes = payload.pop("supersedes", None)
        relation = payload.pop("relation", "supersede")
        supersede_reason = payload.pop("supersede_reason", None)

        if not supersedes:
            return context.store.create_fact(
                CreateFact(**payload),
                actor_principal=identity.principal_id,
                request_id=request.state.request_id,
                correlation_id=request.state.correlation_id,
            )

        # Declaring a supersession means acting on other principals' facts is
        # not allowed unless we own them, so each older fact is checked with
        # the same write permission the normal update path uses. Doing this
        # before the transaction means a 403 never leaves a half-written
        # supersession behind.
        for older_fact_id in supersedes:
            load_fact_for(request, identity, older_fact_id, "write")

        # One transaction: the new fact, the link rows, and the status flips
        # either all land or none do (issue #44 acceptance #6). Both store
        # methods accept a caller-owned connection for exactly this
        # composition; nesting two BEGIN IMMEDIATE blocks would deadlock
        # under SQLite's single-writer lock.
        with context.store.transaction() as connection:
            result = context.store.create_fact(
                CreateFact(**payload),
                actor_principal=identity.principal_id,
                request_id=request.state.request_id,
                correlation_id=request.state.correlation_id,
                connection=connection,
            )
            supersession = context.store.supersede_fact(
                result["fact_id"],
                older_fact_ids=list(supersedes),
                relation=relation,
                reason=supersede_reason,
                actor_principal=identity.principal_id,
                request_id=request.state.request_id,
                correlation_id=request.state.correlation_id,
                connection=connection,
            )
        return {**result, "supersession": supersession}

    @app.patch("/v8/facts/{fact_id}")
    def update_fact(fact_id: str, body: UpdateFactBody, request: Request,
                    identity: Principal = Depends(scoped("write"))):
        if body.egress_policy is not None and not identity.is_admin:
            raise AuthError("egress policy updates require admin", 403, "forbidden")
        load_fact_for(request, identity, fact_id, "write")
        return context.store.update_fact(
            UpdateFact(fact_id=fact_id, **body.model_dump()),
            actor_principal=identity.principal_id,
            request_id=request.state.request_id,
            correlation_id=request.state.correlation_id,
        )

    @app.post("/v8/facts/{fact_id}/restore")
    def restore_fact(fact_id: str, body: RestoreBody, request: Request,
                     identity: Principal = Depends(scoped("delete"))):
        """1.0-C1: tombstone 恢复端点。

        30 天快照窗口内回插为 active；幂等（已 active 返回现态）。
        需要 delete 权限（恢复是删除的逆操作，同等敏感级）。
        """
        load_fact_for(request, identity, fact_id, "delete")
        return context.store.restore_fact(
            fact_id, actor_principal=identity.principal_id,
            reason=str(body.reason or "restored via API"),
            request_id=request.state.request_id,
            correlation_id=request.state.correlation_id,
        )

    @app.post("/v8/facts/{fact_id}/tombstone")
    def tombstone_fact(fact_id: str, body: TombstoneBody, request: Request,
                       identity: Principal = Depends(scoped("delete"))):
        load_fact_for(request, identity, fact_id, "delete")
        return context.store.tombstone_fact(
            TombstoneFact(fact_id=fact_id, **body.model_dump()),
            actor_principal=identity.principal_id,
            request_id=request.state.request_id,
            correlation_id=request.state.correlation_id,
        )

    @app.delete("/v8/facts/{fact_id}")
    def delete_fact_v8(
        fact_id: str,
        request: Request,
        expected_version: int = Query(ge=1),
        reason: str = Query(min_length=1),
        idempotency_key: str | None = Query(default=None),
        identity: Principal = Depends(scoped("delete")),
    ):
        """Issue #32: standard RESTful delete, bridged to the tombstone path.

        Clients reach for ``DELETE`` and previously got 405, then fell back to
        guessing. The semantics are unchanged — this is a soft delete that
        records a tombstone version, not a row removal — so the audit chain
        stays intact and ``POST /v8/facts/{id}/restore`` still works.

        ``expected_version`` is required for the same reason it is on the
        ``POST`` route: a delete issued against stale knowledge must not
        silently discard a newer version.
        """
        load_fact_for(request, identity, fact_id, "delete")
        result = context.store.tombstone_fact(
            TombstoneFact(
                fact_id=fact_id,
                expected_version=expected_version,
                reason=reason,
                idempotency_key=idempotency_key,
            ),
            actor_principal=identity.principal_id,
            request_id=request.state.request_id,
            correlation_id=request.state.correlation_id,
        )
        return JSONResponse(
            {**result, "deleted": True, "status": "tombstoned"}, status_code=200
        )

    @app.post("/v8/facts/{fact_id}/grants")
    def grant_access(fact_id: str, body: GrantBody, request: Request,
                     identity: Principal = Depends(scoped("manage"))):
        if not identity.is_admin:
            raise AuthError("ACL management requires admin", 403, "admin_required")
        return context.store.grant_fact_access(
            GrantFactAccess(fact_id=fact_id, **body.model_dump()),
            actor_principal=identity.principal_id,
            request_id=request.state.request_id,
            correlation_id=request.state.correlation_id,
        )

    @app.post("/v8/hooks/session-end", status_code=201)
    def session_end_hook(body: ConversationEnvelopeBody, identity: Principal = Depends(scoped("ingest"))):
        """SessionEnd hook (#34 A-tier): ingest + auto-crystallize one candidate."""
        if context.learning is None:
            raise HTTPException(503, "learning service is not configured")
        if not identity.can_act_as(body.owner_principal):
            raise AuthError("cannot ingest for another principal", 403, "owner_boundary")
        envelope = ConversationEnvelope(
            connector_type=body.connector_type,
            connector_id=body.connector_id,
            session_id=body.session_id,
            owner_principal=body.owner_principal,
            memory_mode=body.memory_mode,
            retention_class=body.retention_class,
            messages=tuple(ConversationMessage(**item.model_dump()) for item in body.messages),
            source_uri=body.source_uri,
            title=body.title,
            started_at=body.started_at,
            ended_at=body.ended_at,
            metadata=body.metadata,
            idempotency_key=body.idempotency_key,
        )
        return context.learning.session_end(envelope, identity.principal_id)

    @app.post("/v8/ingestion/conversations", status_code=201)
    def ingest_conversation(body: ConversationEnvelopeBody, identity: Principal = Depends(scoped("ingest"))):
        if context.learning is None:
            raise HTTPException(503, "learning service is not configured")
        if not identity.can_act_as(body.owner_principal):
            raise AuthError("cannot ingest for another principal", 403, "owner_boundary")
        envelope = ConversationEnvelope(
            connector_type=body.connector_type,
            connector_id=body.connector_id,
            session_id=body.session_id,
            owner_principal=body.owner_principal,
            memory_mode=body.memory_mode,
            retention_class=body.retention_class,
            messages=tuple(ConversationMessage(**item.model_dump()) for item in body.messages),
            source_uri=body.source_uri,
            title=body.title,
            started_at=body.started_at,
            ended_at=body.ended_at,
            metadata=body.metadata,
            idempotency_key=body.idempotency_key,
        )
        return context.learning.ingest_conversation(envelope, identity.principal_id)

    @app.get("/v8/sources/connectors")
    def list_source_connectors(identity: Principal = Depends(scoped("read"))):
        """Registered memory-source connector policies (1.8.0 spec §5.3, additive).

        Read-scoped, non-sensitive registry view: category/policy summaries
        for attribution and debugging. Unknown/unregistered types are not
        listed here — they resolve to the quarantine fallback.
        """
        from mimir_v8.sources.registry import list_sources, manifest as source_manifest

        return {
            "connectors": [source_manifest(spec) for spec in list_sources()],
        }

    @app.post("/v8/learning/remember", status_code=201)
    def remember(body: RememberBody, identity: Principal = Depends(scoped("write"))):
        if context.learning is None:
            raise HTTPException(503, "learning service is not configured")
        if not identity.can_act_as(body.owner_principal):
            raise AuthError("cannot remember for another principal", 403, "owner_boundary")
        return context.learning.remember(**body.model_dump(), actor_principal=identity.principal_id)

    @app.post("/v8/learning/forget")
    def forget(body: ForgetBody, request: Request,
               identity: Principal = Depends(scoped("delete"))):
        if context.learning is None:
            raise HTTPException(503, "learning service is not configured")
        load_fact_for(request, identity, body.fact_id, "delete")
        return context.learning.forget(**body.model_dump(), actor_principal=identity.principal_id)

    @app.post("/v8/learning/correct", status_code=201)
    def correct(body: CorrectBody, request: Request,
                identity: Principal = Depends(scoped("write"))):
        if context.learning is None:
            raise HTTPException(503, "learning service is not configured")
        load_fact_for(request, identity, body.fact_id, "write")
        return context.learning.correct(**body.model_dump(), actor_principal=identity.principal_id)

    @app.get("/v8/learning/candidates")
    def learning_candidates(request: Request, status: str | None = None, limit: int = Query(default=50, ge=1, le=200), identity: Principal = Depends(scoped("review"))):
        channel = resolve_egress_channel(identity, request)
        with contextlib.closing(context.store.connect()) as connection:
            query = "SELECT candidate_id,status,summary,proposed_owner_principal,proposed_domain,proposed_fact_type,proposed_sensitivity,proposed_egress_policy,confidence_score,created_at,updated_at FROM candidate_facts"
            params = []
            if status:
                query += " WHERE status=?"
                params.append(status)
            query += " ORDER BY updated_at DESC, candidate_id LIMIT ?"
            params.append(limit)
            rows = [dict(row) for row in connection.execute(query, params).fetchall()]
        visible = [
            row for row in rows
            if (identity.is_admin or identity.can_act_as(row["proposed_owner_principal"]))
            and candidate_visible(row, channel)
        ]
        return {"candidates": visible, "count": len(visible)}

    @app.post("/v8/learning/feedback", status_code=201)
    def learning_feedback(body: LearningFeedbackBody, request: Request,
                          identity: Principal = Depends(scoped("write"))):
        if context.learning is None:
            raise HTTPException(503, "learning service is not configured")
        if body.fact_id:
            load_fact_for(request, identity, body.fact_id, "read")
        if body.candidate_id and not identity.is_admin:
            with contextlib.closing(context.store.connect()) as connection:
                candidate = connection.execute(
                    "SELECT proposed_owner_principal FROM candidate_facts WHERE candidate_id=?",
                    (body.candidate_id,),
                ).fetchone()
            if not candidate:
                raise NotFoundError(body.candidate_id)
            if not identity.can_act_as(candidate["proposed_owner_principal"]):
                raise AuthError("cannot submit feedback for another principal's candidate", 403, "owner_boundary")
        return context.learning.submit_feedback(**body.model_dump(), submitted_by=identity.principal_id)

    @app.post("/v8/learning/extractions", status_code=201)
    def extract_candidate(body: ExtractCandidateBody, identity: Principal = Depends(scoped("ingest"))):
        if context.extraction is None:
            raise HTTPException(503, "extraction service is not configured")
        if not identity.can_act_as(body.owner_principal):
            raise AuthError("cannot extract for another principal", 403, "owner_boundary")
        return context.extraction.extract_candidate(
            run_id=body.run_id, source_id=body.source_id, actor_principal=identity.principal_id,
            content=body.content, owner_principal=body.owner_principal, domain=body.domain,
            fact_type=body.fact_type, idempotency_key=body.idempotency_key, summary=body.summary,
            evidence=tuple(EvidenceInput(**item.model_dump()) for item in body.evidence),
            policy_version=body.policy_version,
        )

    @app.post("/v8/learning/retention", status_code=201)
    def schedule_retention(body: RetentionScheduleBody, identity: Principal = Depends(scoped("manage"))):
        if context.retention is None:
            raise HTTPException(503, "retention service is not configured")
        if not identity.is_admin:
            raise AuthError("retention scheduling requires admin", 403, "admin_required")
        return context.retention.schedule(RetentionSchedule(**body.model_dump()), identity.principal_id)

    @app.post("/v8/learning/retention/execute")
    def execute_retention(limit: int = Query(default=50, ge=1, le=500), identity: Principal = Depends(scoped("manage"))):
        if context.retention is None:
            raise HTTPException(503, "retention service is not configured")
        if not identity.is_admin:
            raise AuthError("retention execution requires admin", 403, "admin_required")
        return context.retention.execute_due(identity.principal_id, limit=limit)

    @app.post("/v8/learning/retention/{retention_job_id}/release")
    def release_retention_hold(retention_job_id: str, body: RetentionActionBody,
                               identity: Principal = Depends(scoped("manage"))):
        if context.retention is None:
            raise HTTPException(503, "retention service is not configured")
        if not identity.is_admin:
            raise AuthError("retention hold release requires admin", 403, "admin_required")
        return context.retention.release_hold(retention_job_id, identity.principal_id, body.reason)

    @app.post("/v8/learning/retention/{retention_job_id}/cancel")
    def cancel_retention(retention_job_id: str, body: RetentionActionBody,
                         identity: Principal = Depends(scoped("manage"))):
        if context.retention is None:
            raise HTTPException(503, "retention service is not configured")
        if not identity.is_admin:
            raise AuthError("retention cancellation requires admin", 403, "admin_required")
        return context.retention.cancel(retention_job_id, identity.principal_id, body.reason)

    def _is_isolated_caller(identity: Principal) -> bool:
        """Isolated tenants (auth.ISOLATED_PRINCIPALS) get nothing from fleet-wide
        surfaces that carry no per-row owner (issue #100). Admin is exempt."""
        from .auth import ISOLATED_PRINCIPALS
        return (not identity.is_admin) and identity.principal_id in ISOLATED_PRINCIPALS

    @app.get("/v8/learning/status")
    def learning_status(identity: Principal = Depends(scoped("read"))):
        # Issue #100: counts reveal existence and scale, so each caller only
        # counts rows owned by a principal it can act as; admin sees all.
        def visible(owner: str) -> bool:
            return identity.is_admin or identity.can_act_as(owner)

        def by_status(connection, table: str, owner_col: str) -> dict:
            out: dict = {}
            for status, owner in connection.execute(
                    f"SELECT status, {owner_col} FROM {table}").fetchall():
                if visible(owner):
                    out[status] = out.get(status, 0) + 1
            return out

        with contextlib.closing(context.store.connect()) as connection:
            feedback_owners = [
                r[0] for r in connection.execute(
                    "SELECT submitted_by FROM learning_feedback").fetchall()]
            return {
                "schema_version": SCHEMA_VERSION,
                "candidates": by_status(connection, "candidate_facts", "proposed_owner_principal"),
                "ingestion_runs": by_status(connection, "ingestion_runs", "requested_by"),
                "extraction_runs": by_status(connection, "extraction_runs", "extractor_principal"),
                "feedback": sum(1 for who in feedback_owners if visible(who)),
                "retention_jobs": by_status(connection, "retention_jobs", "requested_by"),
            }

    @app.post("/v8/candidates", status_code=201)
    def create_candidate(body: CandidateBody, identity: Principal = Depends(scoped("write"))):
        if context.candidates is None:
            raise HTTPException(503, "candidate service is not configured")
        if not identity.can_act_as(body.proposed_owner_principal):
            raise AuthError("cannot propose a candidate for another principal", 403, "owner_boundary")
        return context.candidates.create_candidate(
            CreateCandidate(**body.model_dump()), identity.principal_id
        )

    def require_candidate_owner(candidate_id: str, identity: Principal) -> None:
        with contextlib.closing(context.store.connect()) as connection:
            candidate = connection.execute(
                "SELECT proposed_owner_principal FROM candidate_facts WHERE candidate_id=?",
                (candidate_id,),
            ).fetchone()
        if not candidate:
            raise NotFoundError(candidate_id)
        if not identity.can_act_as(candidate["proposed_owner_principal"]):
            raise AuthError("cannot govern another principal's candidate", 403, "owner_boundary")

    @app.get("/v8/learning/candidates/pending")
    @app.get("/v8/candidates/pending")
    def pending_review_queue(
        request: Request,
        owner: str | None = None,
        domain: str | None = None,
        risk: str | None = None,
        limit: int = Query(default=50, ge=1, le=500),
        identity: Principal = Depends(scoped("review")),
    ):
        """待审队列（issue #13）：含 human_review，否则人工看不见积压。

        生产实测曾有 12 条 human_review 积压因只查 review_required 而完全
        隐形。owner 作用域沿用与其他候选端点一致的边界。
        """
        channel = resolve_egress_channel(identity, request)
        queue = ReviewQueue(context.store)
        items = queue.list_pending(
            owner=owner or identity.principal_id,
            domain=domain, risk=risk, limit=limit)
        visible = [i for i in items
                   if (identity.is_admin or identity.can_act_as(i.proposed_owner))
                   and candidate_id_visible(i.candidate_id, channel)]
        return {
            "items": [asdict(i) for i in visible],
            "count": len(visible),
        }

    @app.get("/v8/learning/candidates/{candidate_id}/pending")
    def pending_review_detail(request: Request, candidate_id: str,
                              identity: Principal = Depends(scoped("review"))):
        """单条待审详情（含**全文**）。列表是 200 字截断，拍板必须看全文。"""
        queue = ReviewQueue(context.store)
        detail = queue.get_pending_item(candidate_id)
        if detail is None:
            raise NotFoundError(candidate_id)
        if not identity.can_act_as(detail["proposed_owner"]):
            raise AuthError("cannot review another principal's candidate", 403, "owner_boundary")
        if not candidate_id_visible(candidate_id, resolve_egress_channel(identity, request)):
            raise NotFoundError(candidate_id)
        return detail

    @app.post("/v8/learning/candidates/{candidate_id}/review")
    @app.post("/v8/candidates/{candidate_id}/review")
    def review_candidate(candidate_id: str, body: ReviewBody,
                         identity: Principal = Depends(scoped("review"))):
        if context.candidates is None:
            raise HTTPException(503, "candidate service is not configured")
        require_candidate_owner(candidate_id, identity)
        return context.candidates.review_candidate(
            ReviewCandidate(candidate_id=candidate_id, **body.model_dump()), identity.principal_id
        )

    @app.post("/v8/learning/candidates/{candidate_id}/commit")
    @app.post("/v8/candidates/{candidate_id}/commit")
    def commit_candidate(candidate_id: str, body: CommitCandidateBody,
                         identity: Principal = Depends(scoped("review"))):
        if context.candidates is None:
            raise HTTPException(503, "candidate service is not configured")
        require_candidate_owner(candidate_id, identity)
        return context.candidates.commit_approved(
            candidate_id, identity.principal_id, body.idempotency_key
        )

    @app.get("/v8/core-memory/{agent_id}/inject")
    def core_memory_inject(request: Request, agent_id: str,
                           max_chars: int = Query(default=2000, ge=64, le=20_000),
                           identity: Principal = Depends(scoped("read"))):
        if not identity.can_act_as(agent_id):
            raise AuthError("CoreMemory is owner-only", 403, "owner_boundary")
        if context.core_memory is None:
            raise HTTPException(503, "CoreMemory projection is not configured")
        return {
            "agent_id": agent_id,
            "injection_text": context.core_memory.injection_text(
                agent_id, max_chars, resolve_egress_channel(identity, request),
                principal_id=identity.principal_id, is_admin=identity.is_admin,
                roles=identity.roles,
            ),
        }

    @app.post("/v8/core-memory/promotions", status_code=201)
    def promote_core_memory(body: PromoteBody,
                            identity: Principal = Depends(scoped("core_memory"))):
        if context.core_memory_service is None:
            raise HTTPException(503, "CoreMemory service is not configured")
        return context.core_memory_service.promote(
            PromoteCoreMemory(**body.model_dump()), identity.principal_id,
            is_admin=identity.is_admin,
        )

    @app.post("/v8/core-memory/items/{item_id}/retire")
    def retire_core_memory(item_id: str, body: RetireBody,
                           identity: Principal = Depends(scoped("core_memory"))):
        if context.core_memory_service is None:
            raise HTTPException(503, "CoreMemory service is not configured")
        return context.core_memory_service.retire(
            RetireCoreMemory(item_id=item_id, **body.model_dump()), identity.principal_id,
            is_admin=identity.is_admin,
        )

    @app.post("/v9/search-preview")
    def search_v9_preview(
        request: Request,
        body: UnifiedSearchBody,
        identity: Principal = Depends(scoped("read")),
    ):
        if context.unified_search is None:
            raise HTTPException(503, "unified search is not configured")
        result = context.unified_search.search(UnifiedSearchRequest(
            text=body.text,
            principal_id=identity.principal_id,
            limit=body.limit,
            layers=body.layers,
            roles=tuple(identity.roles),
            is_admin=identity.is_admin,
            domain=body.domain,
            use_vector=body.use_vector,
            use_fts=body.use_fts,
            use_graph=body.use_graph,
            egress_channel=resolve_egress_channel(identity, request),
        ))
        return result

    @app.post("/v9/knowledge/items", status_code=201)
    def create_knowledge_item(
        body: KnowledgeItemBody,
        identity: Principal = Depends(scoped("ingest")),
    ):
        if context.knowledge is None:
            raise HTTPException(503, "knowledge service is not configured")
        if not identity.can_act_as(body.owner_principal):
            raise AuthError("cannot ingest knowledge for another principal", 403, "owner_boundary")
        if body.status not in {"review", "quarantined"}:
            raise AuthError(
                "API knowledge ingestion cannot bypass review",
                403,
                "review_required",
            )
        return context.knowledge.create_item(
            CreateKnowledgeItem(**body.model_dump()),
            actor_principal=identity.principal_id,
            is_admin=identity.is_admin,
        )

    @app.get("/v9/knowledge/items/{item_id}")
    def get_knowledge_item(
        request: Request,
        item_id: str,
        identity: Principal = Depends(scoped("read")),
    ):
        if context.knowledge is None:
            raise HTTPException(503, "knowledge service is not configured")
        try:
            item = context.knowledge.get_item(
                item_id,
                identity.principal_id,
                is_admin=identity.is_admin,
                roles=identity.roles,
            )
        except PermissionError as exc:
            raise AuthError("knowledge item is not readable", 403, "acl_denied") from exc
        channel = resolve_egress_channel(identity, request)
        if channel is not None and not is_fact_allowed_for_egress(
            item, channel=channel, principal=identity.principal_id,
            caller_identity=identity.principal_id,
        ):
            raise AuthError("knowledge item is not readable", 403, "acl_denied")
        return item

    @app.post("/v9/knowledge/feedback", status_code=201)
    def submit_knowledge_feedback(
        body: KnowledgeFeedbackBody,
        identity: Principal = Depends(scoped("write")),
    ):
        if context.feedback_loop is None:
            raise HTTPException(503, "knowledge feedback is not configured")
        try:
            return context.feedback_loop.submit(
                **body.model_dump(),
                submitted_by=identity.principal_id,
                is_admin=identity.is_admin,
                roles=identity.roles,
            )
        except PermissionError as exc:
            raise AuthError("knowledge feedback target is not readable", 403, "acl_denied") from exc

    @app.get("/v9/knowledge/status")
    def knowledge_status(identity: Principal = Depends(scoped("admin"))):
        enabled = list(context.unified_search.enabled_layers) if context.unified_search else []
        with contextlib.closing(context.store.connect()) as connection:
            counts = dict(connection.execute(
                "SELECT layer,COUNT(*) FROM knowledge_items GROUP BY layer ORDER BY layer"
            ).fetchall())
            suggestions = dict(connection.execute(
                "SELECT status,COUNT(*) FROM governance_suggestions GROUP BY status ORDER BY status"
            ).fetchall())
        return {
            "schema_version": SCHEMA_VERSION,
            "preview": True,
            "enabled_layers": enabled,
            "knowledge_items": counts,
            "governance_suggestions": suggestions,
            "canonical_pipeline_unchanged": True,
        }

    @app.get("/v10/opinions")
    def list_opinions(request: Request, owner: str | None = None,
                      limit: int = Query(default=50, ge=1, le=200),
                      identity: Principal = Depends(scoped("read"))):
        with contextlib.closing(context.store.connect()) as conn:
            query = "SELECT * FROM opinions"
            params = []
            if owner:
                query += " WHERE owner_principal=?"
                params.append(owner)
            query += " ORDER BY confidence DESC, updated_at DESC LIMIT ?"
            params.append(limit)
            rows = [dict(r) for r in conn.execute(query, params).fetchall()]
        channel = resolve_egress_channel(identity, request)
        visible = [
            row for row in rows
            if (identity.is_admin or identity.can_act_as(row["owner_principal"]))
            and fact_visible_to_caller(identity, row["fact_id"], channel)
        ]
        return {"opinions": visible, "count": len(visible)}

    @app.get("/v10/opinions/{fact_id}")
    def get_opinion(request: Request, fact_id: str,
                    identity: Principal = Depends(scoped("read"))):
        with contextlib.closing(context.store.connect()) as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM opinions WHERE fact_id=? ORDER BY confidence DESC", (fact_id,)
            ).fetchall()]
        channel = resolve_egress_channel(identity, request)
        visible = [
            row for row in rows
            if (identity.is_admin or identity.can_act_as(row["owner_principal"]))
            and fact_visible_to_caller(identity, fact_id, channel)
        ]
        return {"opinions": visible, "count": len(visible)}

    @app.post("/v10/opinions", status_code=201)
    def set_opinion(body: SetOpinionBody, identity: Principal = Depends(scoped("write"))):
        if not identity.can_act_as(body.owner_principal):
            raise AuthError("cannot set opinion for another principal", 403, "owner_boundary")
        from .opinion import OpinionService
        result = OpinionService(context.store).set_opinion(
            fact_id=body.fact_id, topic=body.topic, stance=body.stance,
            confidence=body.confidence, owner_principal=body.owner_principal,
            evidence_id=body.evidence_id, actor_principal=identity.principal_id,
        )
        return result

    @app.get("/v10/observations")
    def list_observations(request: Request, owner: str | None = None,
                          limit: int = Query(default=20, ge=1, le=100),
                          identity: Principal = Depends(scoped("read"))):
        with contextlib.closing(context.store.connect()) as conn:
            query = "SELECT * FROM observations WHERE stale=0"
            params = []
            if owner:
                query += " AND owner_principal=?"
                params.append(owner)
            query += " ORDER BY confidence DESC, updated_at DESC LIMIT ?"
            params.append(limit)
            rows = [dict(r) for r in conn.execute(query, params).fetchall()]
        channel = resolve_egress_channel(identity, request)
        visible = []
        for row in rows:
            if not (identity.is_admin or identity.can_act_as(row["owner_principal"])):
                continue
            try:
                opinion_ids = json.loads(row["supporting_opinion_ids"])
            except (TypeError, ValueError):
                continue
            if not opinion_ids:
                continue
            placeholders = ",".join("?" for _ in opinion_ids)
            with contextlib.closing(context.store.connect()) as conn:
                supporting = conn.execute(
                    f"SELECT fact_id FROM opinions WHERE opinion_id IN ({placeholders})",
                    opinion_ids,
                ).fetchall()
            if len(supporting) != len(set(opinion_ids)):
                continue
            if all(fact_visible_to_caller(identity, item["fact_id"], channel)
                   for item in supporting):
                visible.append(row)
        return {"observations": visible, "count": len(visible)}

    @app.post("/v10/observations/consolidate", status_code=201)
    def consolidate_observations(body: ConsolidateBody,
                                  identity: Principal = Depends(scoped("manage"))):
        from .opinion import OpinionService
        result = OpinionService(context.store).consolidate_observations()
        return result

    @app.post("/v10/governance/run")
    def run_governance(body: GovernanceRunBody,
                       identity: Principal = Depends(scoped("manage"))):
        from .governance import run_governance_once
        from .candidates import CandidateService
        svc = CandidateService(context.store)
        result = run_governance_once(context.store, svc, dry_run=body.dry_run, actor=identity.principal_id)
        return result

    @app.post("/v10/candidates/{candidate_id}/fast_track")
    def fast_track_candidate(candidate_id: str, body: FastTrackBody,
                             identity: Principal = Depends(scoped("manage"))):
        from .candidates import CandidateService, ReviewCandidate
        # Issue #99: same owner boundary as /v8/candidates/{id}/review.
        require_candidate_owner(candidate_id, identity)
        svc = CandidateService(context.store)
        result = svc.review_candidate(
            ReviewCandidate(candidate_id=candidate_id, action="approve",
                            reason=f"[fast_track] {body.reason}",
                            idempotency_key=f"fasttrack-{candidate_id}-{utc_now()}"),
            identity.principal_id,
        )
        from .opinion import OpinionService
        OpinionService(context.store).set_opinion(
            fact_id=candidate_id, topic=f"fast_track:{body.reason}",
            stance="support", confidence=0.8, owner_principal=identity.principal_id,
        )
        return result

    @app.post("/v10/reflect/{topic}")
    def reflect(topic: str, body: dict | None = None, identity: Principal = Depends(scoped("write"))):
        """龙卷— synthesize an insight by fusing related facts + opinions on a topic."""
        from .opinion import OpinionService
        svc = OpinionService(context.store)
        limit = (body or {}).get("limit", 5) if body else 5
        qres = execute_query(QueryBody(
            text=topic, limit=limit, candidate_limit=50,
            owner_principal=identity.principal_id,
        ), identity)
        facts = [r for r in qres["results"] if r.get("status", "active") in ("active", "provisional")]
        fact_ids = [f["fact_id"] for f in facts]
        opinions = svc.get_opinions_for_facts(fact_ids) if fact_ids else []
        op_by_fact: dict[str, list[dict]] = {}
        for o in opinions:
            op_by_fact.setdefault(o["fact_id"], []).append(dict(o))
        insights = []
        for f in facts[:limit]:
            entry = {
                "fact_id": f["fact_id"], "content": (f.get("summary") or f.get("content") or "")[:160],
                "score": round(float(f.get("score", 0) or 0), 4),
                "opinions": op_by_fact.get(f["fact_id"], []),
            }
            insights.append(entry)
        summary = (
            f"Synthesized {len(insights)} supporting fact(s) for topic '{topic}' "
            f"with {len(opinions)} related opinion(s)."
        )
        with contextlib.suppress(Exception):
            context.store.write_audit(
                actor=identity.principal_id, action="reflect", target=topic,
                payload={"hits": len(insights), "opinions": len(opinions)},
            )
        return {"status": "ok", "topic": topic, "insight": summary,
                "supporting_facts": insights, "related_opinions": len(opinions)}

    @app.post("/v10/federation/{peer_hierarchy:path}")
    def federation(request: Request, peer_hierarchy: str, body: dict | None = None,
                   identity: Principal = Depends(scoped("read"))):
        """联邦查询 — cross-principal shared search scoped by hierarchy, ACL enforced."""
        summary = None
        rows = []
        peers = [p for p in peer_hierarchy.split("/") if p]
        owners = (body or {}).get("owners") if body else None
        total = 0
        try:
            with context.store.transaction() as conn:
                if owners:
                    placeholders = ",".join("?" for _ in owners)
                    rows = conn.execute(
                        f"SELECT fact_id, content, summary, domain, owner_principal, confidence_score, sensitivity, egress_policy "
                        f"FROM facts WHERE status='active' AND owner_principal IN ({placeholders}) "
                        f"ORDER BY updated_at DESC LIMIT ?", (*owners, FEDERATION_SCAN_LIMIT),
                    ).fetchall()
                elif peers:
                    real_peers = [p for p in peers if p != "all"]
                    if real_peers:
                        placeholders = ",".join("?" for _ in real_peers)
                        rows = conn.execute(
                            f"SELECT fact_id, content, summary, domain, owner_principal, confidence_score, sensitivity, egress_policy "
                            f"FROM facts WHERE status='active' AND owner_principal IN ({placeholders}) "
                            f"ORDER BY updated_at DESC LIMIT ?", (*real_peers, FEDERATION_SCAN_LIMIT),
                        ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT fact_id, content, summary, domain, owner_principal, confidence_score, sensitivity, egress_policy "
                        "FROM facts WHERE status='active' ORDER BY updated_at DESC LIMIT ?",
                        (FEDERATION_SCAN_LIMIT,),
                    ).fetchall()
            rows = [dict(r) for r in rows]
            channel = resolve_egress_channel(identity, request)
            rows = [
                dict(r) for r in rows
                if context.store.can_read(r["fact_id"], identity.principal_id,
                                          is_admin=identity.is_admin, roles=set(identity.roles))
                and (channel is None or is_fact_allowed_for_egress(dict(r), channel=channel))
            ][:FEDERATION_RESULT_LIMIT]
            total = len(rows)
            summary = f"Federated {len(rows)} active fact(s) across {len(peers) or 'all'} peer scope(s)."
            with contextlib.suppress(Exception):
                context.store.write_audit(
                    actor=identity.principal_id, action="federation.query", target=peer_hierarchy,
                    payload={"peers": peers, "hits": total},
                )
        except Exception:  # noqa: BLE001
            # #98: report the failure, and never return rows the ACL pass
            # did not finish filtering.
            logging.getLogger(__name__).exception("federation query failed")
            # #98: report the failure, and never return rows the ACL pass
            # did not finish filtering.
            logging.getLogger(__name__).exception("federation query failed")
            return {"status": "degraded", "peers": peers, "hierarchy": peer_hierarchy,
                    "federation_config": "multi-agent-share",
                    "summary": "federation unavailable", "facts": [], "count": 0}
        return {"status": "ok", "peers": peers, "hierarchy": peer_hierarchy,
                "federation_config": "multi-agent-share", "summary": summary, "facts": rows,
                "count": total}

    # ── v11 symbolic short-term memory + code graph ──────────────────────
    @app.post("/v11/symbolic/offload")
    def symbolic_offload(body: dict,
                         identity: Principal = Depends(scoped("write"))):
        """Offload a heavy log/block into symbolic short-term memory."""
        from .symbolic_memory import SymbolicMemoryService
        svc = SymbolicMemoryService(context.store)
        session_key = body.get("session_key") or identity.principal_id
        owner = body.get("owner_principal") or identity.principal_id
        # 移交单 §2.4：空 raw_text 曾 200 落空块（sym_10f7f8e6 生产实证）——
        # 符号记忆的意义就是承载真实文本，空内容在入口拒绝。
        raw_text = (body.get("raw_text") or "").strip()
        if not raw_text:
            raise HTTPException(422, "raw_text must be non-empty")
        if not identity.can_act_as(owner):
            raise AuthError("cannot offload symbolic block for another principal", 403, "owner_boundary")
        block = svc.offload_block(
            session_key=session_key,
            raw_text=body.get("raw_text", ""),
            owner_principal=owner,
            block_type=body.get("block_type", "log"),
            parent_node_id=body.get("parent_node_id"),
            summary=body.get("summary"),
        )
        return {"status": "ok", "node_id": block.node_id,
                "block_id": block.block_id, "token_estimate": block.token_estimate,
                "mermaid": block.mermaid_line}

    @app.get("/v11/symbolic/canvas")
    def symbolic_canvas(request: Request, session_key: str,
                        identity: Principal = Depends(scoped("read"))):
        """Return the Mermaid canvas for a session (drill-down map)."""
        from .symbolic_memory import SymbolicMemoryService
        svc = SymbolicMemoryService(context.store)
        blocks = svc.get_session_blocks(session_key)
        visible_blocks = [b for b in blocks if not b.get("owner_principal") or identity.is_admin or identity.can_act_as(b.get("owner_principal"))]
        if blocks and not visible_blocks and not identity.is_admin:
            raise AuthError("access denied to session blocks", 403, "owner_boundary")
        channel = resolve_egress_channel(identity, request)
        if channel is not None and channel != "local_offline":
            # Symbolic blocks lack per-fact egress metadata; fail closed externally.
            visible_blocks = []
            mermaid = ""
        else:
            mermaid = svc.get_canvas(session_key)
        return {"status": "ok", "session_key": session_key,
                "mermaid": mermaid, "blocks": visible_blocks}

    @app.get("/v11/symbolic/{node_id}")
    def symbolic_recall(request: Request, node_id: str,
                        identity: Principal = Depends(scoped("read"))):
        """Recall the full raw text for a symbol node_id."""
        from .symbolic_memory import SymbolicMemoryService
        svc = SymbolicMemoryService(context.store)
        block = svc.recall_block(node_id)
        if not block:
            raise HTTPException(404, "symbol node not found")
        owner = block.get("owner_principal")
        if owner and not identity.is_admin and not identity.can_act_as(owner):
            raise AuthError("access denied to symbol node", 403, "owner_boundary")
        channel = resolve_egress_channel(identity, request)
        if channel is not None and channel != "local_offline":
            raise HTTPException(404, "symbol node not found")
        return {"status": "ok", "node_id": node_id,
                "raw_text": block.get("raw_text"), "summary": block.get("summary"),
                "block_type": block.get("block_type")}

    @app.get("/v11/code/search")
    def code_search(q: str, limit: int = Query(default=20, ge=1, le=50),
                    identity: Principal = Depends(scoped("read"))):
        """Search indexed code symbols (CodeGraph)."""
        from .symbolic_memory import SymbolicMemoryService
        svc = SymbolicMemoryService(context.store)
        symbols = ([] if _is_isolated_caller(identity)
                   else svc.search_code_symbols(q, limit=limit))
        return {"status": "ok", "query": q, "symbols": symbols, "count": len(symbols)}

    @app.get("/v11/code/impact/{symbol_id}")
    def code_impact(symbol_id: str,
                    identity: Principal = Depends(scoped("read"))):
        """Impact analysis: callers + callees of a code symbol."""
        from .symbolic_memory import SymbolicMemoryService
        svc = SymbolicMemoryService(context.store)
        # Issue #100: an isolated tenant gets the answer for an unknown symbol.
        impact = svc.get_code_impact("" if _is_isolated_caller(identity) else symbol_id)
        return {"status": "ok", **impact}

    # ── v12 EvolveMem: retrieval self-evolution ─────────────────────────
    @app.post("/v12/evolve/feedback", status_code=201)
    def evolve_feedback(body: dict,
                        identity: Principal = Depends(scoped("write"))):
        """Submit a retrieval quality signal (useful/useless/correction)."""
        from .evolve import EvolveMemService
        svc = EvolveMemService(context.store)
        query_text = (body or {}).get("query_text", "")
        fact_id = (body or {}).get("fact_id", "")
        signal = (body or {}).get("signal", "")
        if not query_text or not fact_id or not signal:
            raise HTTPException(422, "query_text, fact_id and signal are required")
        # Issue #67: feedback moves ranking, so it needs read access to the
        # fact. Unreadable and missing answer the same (no existence oracle).
        if not context.store.can_read(fact_id, identity.principal_id,
                                      is_admin=identity.is_admin,
                                      roles=set(identity.roles)):
            raise HTTPException(404, "fact not found")
        return svc.submit_feedback(query_text, fact_id, signal,
                                   user_principal=identity.principal_id,
                                   actor_principal=identity.principal_id)

    @app.get("/v12/evolve/report")
    def evolve_report(identity: Principal = Depends(scoped("read"))):
        """Retrieval quality dashboard (7-day window)."""
        from .evolve import EvolveMemService
        svc = EvolveMemService(context.store)
        return {"status": "ok", **svc.report()}

    @app.post("/v12/evolve/run")
    def evolve_run(identity: Principal = Depends(scoped("manage"))):
        """Trigger an evolution cycle now (aggregate feedback, nudge confidence)."""
        from .evolve import EvolveMemService
        svc = EvolveMemService(context.store)
        return svc.evolve(actor_principal=identity.principal_id)

    # ── v12 Conflict Resolution (M3a) ────────────────────────────────
    @app.post("/v12/conflicts/detect")
    def conflict_detect(threshold: float = 0.6,
                        identity: Principal = Depends(scoped("manage"))):
        """Scan active facts for near-duplicate contradiction pairs."""
        from .conflict import ConflictService
        if not (0.0 < threshold <= 1.0):
            raise HTTPException(422, "threshold must be in (0.0, 1.0]")
        svc = ConflictService(context.store)
        return svc.detect(threshold=threshold, actor_principal=identity.principal_id)

    @app.get("/v12/conflicts")
    def conflict_list(request: Request, status: str = "open", limit: int = 50,
                      identity: Principal = Depends(scoped("read"))):
        """List conflict resolutions by status."""
        from .conflict import ConflictService
        svc = ConflictService(context.store)
        channel = resolve_egress_channel(identity, request)
        def _can_read(fact_id: str) -> bool:
            return fact_visible_to_caller(identity, fact_id, channel)
        return {"status": "ok", "conflicts": svc.list(
            status=status, limit=limit, can_read=_can_read)}

    def _require_conflict_write(conflict_id: str, identity: Principal) -> None:
        """Require write access to both facts without revealing their ids."""
        with closing(context.store.connect()) as connection:
            row = connection.execute(
                "SELECT fact_id_a, fact_id_b FROM conflict_resolutions WHERE conflict_id=?",
                (conflict_id,),
            ).fetchone()
        allowed = row is not None and all(
            context.store.can_access(
                fact_id, identity.principal_id, "write",
                is_admin=identity.is_admin, roles=set(identity.roles),
            )
            for fact_id in (row["fact_id_a"], row["fact_id_b"])
        )
        if not allowed:
            raise HTTPException(409, f"unknown conflict: {conflict_id}")

    @app.post("/v12/conflicts/{conflict_id}/resolve")
    def conflict_resolve(conflict_id: str, body: dict,
                         identity: Principal = Depends(scoped("manage"))):
        """Resolve a conflict: winner stays active, loser becomes disputed."""
        from .conflict import ConflictService, ConflictResolutionError
        winner = (body or {}).get("winner_fact_id", "")
        reason = (body or {}).get("reason", "")
        if not winner:
            raise HTTPException(422, "winner_fact_id is required")
        _require_conflict_write(conflict_id, identity)
        svc = ConflictService(context.store)
        try:
            return svc.resolve(conflict_id, winner, reason=reason,
                               actor_principal=identity.principal_id)
        except ConflictResolutionError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/v12/conflicts/{conflict_id}/dismiss")
    def conflict_dismiss(conflict_id: str, body: dict,
                         identity: Principal = Depends(scoped("manage"))):
        """Close a conflict without changing fact status."""
        from .conflict import ConflictService, ConflictResolutionError
        reason = (body or {}).get("reason", "")
        _require_conflict_write(conflict_id, identity)
        svc = ConflictService(context.store)
        try:
            return svc.dismiss(conflict_id, reason=reason,
                               actor_principal=identity.principal_id)
        except ConflictResolutionError as exc:
            raise HTTPException(409, str(exc)) from exc

    # ── v12 Skill Crystallization (M3b) ──────────────────────────────
    @app.post("/v12/crystals/scan")
    def crystal_scan(window_days: int = 7, min_freq: int = 3,
                     identity: Principal = Depends(scoped("manage"))):
        """Cluster recent facts by topic and surface crystallization candidates."""
        from .crystallize import CrystalService
        svc = CrystalService(context.store)
        try:
            return svc.scan(window_days=window_days, min_freq=min_freq,
                            actor_principal=identity.principal_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/v12/crystals")
    def crystal_list(request: Request, status: str = "candidate", limit: int = 50,
                     identity: Principal = Depends(scoped("read"))):
        """List crystallization candidates by status."""
        from .crystallize import CrystalService
        svc = CrystalService(context.store)
        try:
            candidates = svc.list(status=status, limit=limit)
            channel = resolve_egress_channel(identity, request)
            if _is_isolated_caller(identity):
                candidates = []
            elif channel is not None:
                candidates = [
                    candidate for candidate in candidates
                    if candidate.get("sample_ids") and all(
                        fact_visible_to_caller(identity, fid, channel)
                        for fid in candidate["sample_ids"]
                    )
                ]
            return {"status": "ok", "candidates": candidates}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/v12/crystals/{candidate_id}/approve")
    def crystal_approve(candidate_id: str, body: dict | None = None,
                        identity: Principal = Depends(scoped("manage"))):
        """Human approval: materialize the crystallized skill as a pattern fact."""
        from .crystallize import CrystalError, CrystalService
        from .schema import get_registered_agents
        explicit_owner = (body or {}).get("owner_principal")
        owner = explicit_owner or identity.principal_id
        # Issue #99: an EXPLICIT owner_principal must be one the caller can act
        # as and must be a registered agent -- it is refused, never silently
        # re-attributed. With no owner given, a caller that is not itself a
        # registered agent (admin / service token) keeps the documented
        # default of mentor.
        if explicit_owner:
            if not identity.can_act_as(explicit_owner):
                raise AuthError(
                    "cannot approve in another principal's name", 403, "owner_boundary")
            if explicit_owner not in get_registered_agents():
                raise HTTPException(
                    422, f"owner_principal is not a registered agent: {explicit_owner}")
        elif owner not in get_registered_agents():
            owner = "mentor"
        svc = CrystalService(context.store)
        try:
            return svc.approve(candidate_id, actor_principal=owner)
        except CrystalError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/v12/crystals/{candidate_id}/dismiss")
    def crystal_dismiss(candidate_id: str, body: dict,
                        identity: Principal = Depends(scoped("manage"))):
        """Reject a crystallization candidate without materializing anything."""
        from .crystallize import CrystalError, CrystalService
        reason = (body or {}).get("reason", "")
        svc = CrystalService(context.store)
        try:
            return svc.dismiss(candidate_id, reason=reason,
                               actor_principal=identity.principal_id)
        except CrystalError as exc:
            raise HTTPException(409, str(exc)) from exc

    # ── v14.0 AutoSkill pipeline (WikiSkill evolution chain) ──────────
    @app.post("/v14/skills/record-success")
    def autoskill_record_success(body: dict,
                                 identity: Principal = Depends(scoped("write"))):
        """Record a successful execution trace under a topic (L0 ledger)."""
        from .autoskill import AutoSkillError, AutoSkillService
        trace_id = str((body or {}).get("trace_id") or "")
        topic = str((body or {}).get("topic") or "")
        if not trace_id or not topic:
            raise HTTPException(422, "trace_id and topic are required")
        svc = AutoSkillService(context.store)
        try:
            return svc.record_success(
                trace_id=trace_id, topic=topic,
                actor_principal=identity.principal_id,
            )
        except AutoSkillError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/v14/skills/candidates")
    def autoskill_candidates(request: Request,
                             identity: Principal = Depends(scoped("read"))):
        """List local-only topics that cleared the competence threshold."""
        from .autoskill import AutoSkillService
        channel = resolve_egress_channel(identity, request)
        if channel is not None:
            # The trace-derived candidate has no per-item egress metadata.
            return {"status": "ok", "candidates": []}
        svc = AutoSkillService(context.store)
        return {"status": "ok",
                "candidates": ([] if _is_isolated_caller(identity)
                               else svc.compile_wiki_candidates())}

    @app.post("/v14/skills/promote")
    def autoskill_promote(body: dict,
                          identity: Principal = Depends(scoped("manage"))):
        """One-click approval: materialize a competent topic as an L3 skill."""
        from .autoskill import AutoSkillError, AutoSkillService
        topic = str((body or {}).get("topic") or "")
        if not topic:
            raise HTTPException(422, "topic is required")
        svc = AutoSkillService(context.store)
        try:
            return svc.promote_to_skill(
                topic, actor_principal=identity.principal_id
            )
        except AutoSkillError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/v14/projection")
    def cross_model_projection(request: Request, body: dict,
                               identity: Principal = Depends(scoped("read"))):
        """Project one retrieval onto a model tier's injection blocks.

        Search → project in one call: the caller gets exactly the
        blocks (L3 verbatim / L2 graded / L1 provenance-only) that a
        given model tier would receive, without running the projector
        client-side.
        """
        from .projection import MODEL_TIERS, ProjectionError, project_context
        text = str((body or {}).get("text") or "").strip()
        if not text:
            raise HTTPException(422, "text is required")
        tier = str((body or {}).get("tier") or "")
        if tier not in MODEL_TIERS:
            raise HTTPException(
                422,
                "tier must be one of " + str(tuple(MODEL_TIERS)),
            )
        try:
            limit = int((body or {}).get("limit") or 10)
        except (TypeError, ValueError):
            raise HTTPException(422, "limit must be an integer") from None
        if limit < 1:
            raise HTTPException(422, "limit must be >= 1")
        try:
            channel = resolve_egress_channel(identity, request)
            result = context.query.search(QueryRequest(
                text=text,
                principal_id=identity.principal_id,
                limit=limit,
                roles=tuple(identity.roles),
                is_admin=identity.is_admin,
                use_egress_guard=channel is not None,
                egress_channel=channel,
                caller_identity=identity.principal_id,
            ))
            projection = project_context(result.get("results") or [], tier)
        except ProjectionError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            context.store.write_audit(
                identity.principal_id, "projection",
                f"tier={tier} {text[:100]}",
                payload={"tier": tier, "hits": len(projection["blocks"]),
                        "estimated_tokens": projection["estimated_tokens"]},
            )
        except Exception:
            pass
        return {"status": "ok", **projection}

    # ── v12 Multi-modal assets (M4) ────────────────────────────────────
    @app.post("/v12/facts/{fact_id}/assets")
    def fact_asset_attach(fact_id: str, body: dict,
                          identity: Principal = Depends(scoped("manage"))):
        """Attach a multi-modal asset reference (image/audio/document/file)."""
        from .multimodal import AssetError, MultiModalService
        kind = (body or {}).get("asset_kind", "")
        ref = (body or {}).get("asset_ref", "")
        if not kind or not ref:
            raise HTTPException(422, "asset_kind and asset_ref are required")
        svc = MultiModalService(context.store)
        # Issue #96: attaching changes the fact's published surface, so the
        # caller needs write on THIS fact. Denied looks like an unknown fact.
        if not context.store.can_access(
            fact_id, identity.principal_id, "write",
            is_admin=identity.is_admin, roles=set(identity.roles),
        ):
            raise HTTPException(409, f"unknown fact: {fact_id}")
        try:
            return svc.attach(fact_id, kind, ref,
                              actor_principal=identity.principal_id)
        except AssetError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/v12/facts/{fact_id}/assets")
    def fact_asset_list(request: Request, fact_id: str,
                        identity: Principal = Depends(scoped("read"))):
        """List multi-modal assets attached to a fact."""
        from .multimodal import MultiModalService, asset_to_context
        try:
            fact = context.store.get_fact(fact_id)
        except NotFoundError:
            return {"status": "ok", "fact_id": fact_id, "assets": []}
        channel = resolve_egress_channel(identity, request)
        # Preserve 1.11's existence-hiding contract for asset lists.
        if not context.store.can_access(
            fact_id, identity.principal_id, "read",
            is_admin=identity.is_admin, roles=set(identity.roles),
        ) or (channel is not None and not is_fact_allowed_for_egress(
            fact, channel=channel, principal=identity.principal_id,
            caller_identity=identity.principal_id,
        )):
            return {"status": "ok", "fact_id": fact_id, "assets": []}
        svc = MultiModalService(context.store)
        return {"status": "ok", "fact_id": fact_id,
                "assets": asset_to_context(svc.list(fact_id))}

    @app.post("/v12/search/trace")
    def search_trace(request: Request, body: BaseQueryBody,
                     dedup_threshold: float = 0.8,
                     identity: Principal = Depends(scoped("read"))):
        """v12 recall funnel trace: candidate pool → gate → Jaccard dedup →
        Chronos decay → top-K, with per-stage timing/hits/decay factors."""
        if not (0.0 < dedup_threshold <= 1.0):
            raise HTTPException(422, "dedup_threshold must be in (0.0, 1.0]")
        channel = resolve_egress_channel(identity, request)
        result = context.query.trace(QueryRequest(
            text=body.text,
            principal_id=identity.principal_id,
            limit=body.limit,
            candidate_limit=body.candidate_limit,
            roles=tuple(identity.roles),
            is_admin=identity.is_admin,
            owner_principal=body.owner_principal,
            domain=body.domain,
            fact_type=body.fact_type,
            use_vector=body.use_vector,
            use_fts=body.use_fts,
            use_graph=body.use_graph,
            include_provisional=body.include_provisional,
            use_anchor=body.use_anchor,
            depth=body.depth,
            use_egress_guard=channel is not None,
            egress_channel=channel,
            caller_identity=identity.principal_id,
        ), dedup_threshold=dedup_threshold)
        return {"status": "ok", **result}

    @app.get("/v12/profile")
    def unified_profile(
        request: Request,
        agent_id: str = Query(min_length=1, max_length=128),
        dynamic_context_limit: int = Query(default=20, ge=1, le=100),
        identity: Principal = Depends(scoped("read")),
    ):
        """v12.2.0 Unified Profile View: one call returns the agent's
        deconstructed profile — {iron_rules, user_prefs, dynamic_context}.

        Owner-only view: the caller must be able to act as agent_id
        (admins pass through). Sections are assembled from the canonical
        facts table (single source of truth, zero new tables):
        - iron_rules / user_prefs: active facts of those types — the same
          anchor-channel safety-floor semantics, similarity-independent
        - dynamic_context: recent active facts of the remaining types
        """
        if not identity.can_act_as(agent_id):
            raise AuthError("profile view is owner-only", 403, "owner_boundary")
        channel = resolve_egress_channel(identity, request)
        with closing(context.store.connect()) as connection:
            iron_rows = _profile_section(
                context.store, connection, agent_id, ("iron_rule",), limit=100,
                egress_channel=channel, principal=identity.principal_id,
                is_admin=identity.is_admin, roles=set(identity.roles))
            pref_rows = _profile_section(
                context.store, connection, agent_id, ("user_pref",), limit=100,
                egress_channel=channel, principal=identity.principal_id,
                is_admin=identity.is_admin, roles=set(identity.roles))
            other_types = (
                "project_config", "event", "pattern", "ephemeral",
                "learning", "reference",
            )
            ctx_rows = _profile_section(
                context.store, connection, agent_id, other_types, limit=dynamic_context_limit,
                egress_channel=channel, principal=identity.principal_id,
                is_admin=identity.is_admin, roles=set(identity.roles))
        return {
            "agent_id": agent_id,
            "iron_rules": iron_rows,
            "user_prefs": pref_rows,
            "dynamic_context": ctx_rows,
        }

    # Guarded v7 compatibility surface. It preserves client shapes but never
    # bypasses v8 canonical transactions or canonical ACL hydration.
    def query_v7(
        q: str,
        n: int = Query(default=5, ge=1, le=50),
        agent: str | None = None,
        domain: str | None = None,
        type: str | None = None,
        identity: Principal = Depends(scoped("read")),
    ):
        result = execute_query(QueryBody(
            text=q, limit=n, candidate_limit=max(50, n), owner_principal=agent,
            domain=domain, fact_type=type,
        ), identity)
        rows = []
        for item in result["results"]:
            row = dict(item)
            row["agent_id"] = row.pop("owner_principal")
            rows.append(row)
        return {"results": rows, "count": len(rows), "context_used": False,
                "cross_agent_used": False, "compatibility": "v7-on-v8"}

    @app.get("/stats")
    def stats_v7(request: Request, identity: Principal = Depends(scoped("read"))):
        channel = resolve_egress_channel(identity, request)
        return {**visible_stats(identity, channel), "compatibility": "v7-on-v8"}

    @app.get("/awareness")
    def awareness_v7(
        request: Request,
        agent: str | None = None,
        hours: int | None = Query(default=None, ge=1, le=24 * 365),
        identity: Principal = Depends(scoped("read")),
    ):
        agent_id = agent or identity.principal_id
        updates = awareness_rows(identity, agent_id, hours,
                                channel=resolve_egress_channel(identity, request))
        return {"updates": updates, "count": len(updates), "compatibility": "v7-on-v8"}

    @app.post("/write", status_code=201)
    def write_v7(body: dict, request: Request,
                 identity: Principal = Depends(scoped("write"))):
        required = [name for name in ("content", "agent", "domain", "type") if not body.get(name)]
        if required:
            raise ValidationError("missing required fields: " + ", ".join(required))
        owner = str(body["agent"])
        if not identity.can_act_as(owner):
            raise AuthError("cannot act as another agent", 403, "owner_boundary")
        if "skip_gatekeeper" in body:
            raise ValidationError("skip_gatekeeper is not allowed")
        result = context.store.create_fact(
            CreateFact(
                content=body["content"], summary=body.get("summary"),
                owner_principal=owner, domain=body["domain"], fact_type=body["type"],
                visibility=body.get("visibility", "all"),
                sensitivity=body.get("sensitivity", "internal"),
                egress_policy=body.get("egress_policy", "local_only"),
                project_id=body.get("project_id"), source_kind="v7_compat_api",
                idempotency_key=body.get("idempotency_key") or request.headers.get("Idempotency-Key"),
            ),
            actor_principal=identity.principal_id,
            request_id=request.state.request_id,
            correlation_id=request.state.correlation_id,
        )
        return {"status": "written", **result, "compatibility": "v7-on-v8"}

    @app.post("/delete")
    def delete_v7(body: dict, request: Request,
                  identity: Principal = Depends(scoped("delete"))):  # issue #71
        fact_id = str(body.get("fact_id", "")).strip()
        if not fact_id:
            raise ValidationError("fact_id is required")
        fact = load_fact_for(request, identity, fact_id, "delete")
        result = context.store.tombstone_fact(
            TombstoneFact(
                fact_id=fact_id,
                expected_version=int(body.get("expected_version", fact["current_version"])),
                reason=body.get("reason", "deleted through v7 compatibility API"),
                idempotency_key=body.get("idempotency_key") or request.headers.get("Idempotency-Key"),
            ),
            actor_principal=identity.principal_id,
            request_id=request.state.request_id,
            correlation_id=request.state.correlation_id,
        )
        return {"status": "deleted", **result, "compatibility": "v7-on-v8"}

    @app.get("/core_memory/{agent_id}/inject")
    def core_memory_v7_inject(
        request: Request,
        agent_id: str,
        max_chars: int = Query(default=2000, ge=64, le=20_000),
        identity: Principal = Depends(scoped("read")),
    ):
        if not identity.can_act_as(agent_id):
            raise AuthError("core memory is owner-only", 403, "owner_boundary")
        if context.core_memory is None:
            raise HTTPException(503, "CoreMemory projection is not configured")
        text = context.core_memory.injection_text(
            agent_id, max_chars, resolve_egress_channel(identity, request),
            principal_id=identity.principal_id, is_admin=identity.is_admin,
            roles=identity.roles,
        )
        return {"agent_id": agent_id, "injection_text": text,
                "compatibility": "v7-on-v8"}

    return app
