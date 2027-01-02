"""Mímir Dashboard — Backend API 聚合层"""

from __future__ import annotations

import json
import logging
import os
import secrets as _secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger("mimir_dashboard")
# audit 2026-09-07 P1-12: session HMAC key must never degrade to a public constant.
_RUNTIME_SECRET = _secrets.token_bytes(32)
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# ── 配置 ──────────────────────────────────────────────
MIMIR_API = os.environ.get("MIMIR_API", "http://127.0.0.1:8456")
MIMIR_HOME = Path(os.environ.get("MIMIR_HOME") or Path.home() / ".hermes/mimir").expanduser()
SECRETS_DIR = Path(os.environ.get("MIMIR_SECRETS_DIR") or MIMIR_HOME / "secrets")
# P0-C（v14.2）脱敏：默认路径不再硬编码本机生产实例名（实例名可被
# 外部推断机器部署形态）。默认改走 MIMIR_DATA_DIR（生产 unit 已显式
# 设置 CANONICAL_DB，此默认值仅影响裸跑场景）。
CANONICAL_DB = Path(os.environ.get(
    "CANONICAL_DB",
    str(Path(os.environ.get("MIMIR_DATA_DIR", str(MIMIR_HOME / "data")))
         / "canonical.db"),
))
# v13 blackboards live in a dedicated transient SQLite file next to the
# canonical store (runtime: root / "blackboard.db") — NOT in canonical.db.
BLACKBOARD_DB = Path(os.environ.get(
    "BLACKBOARD_DB",
    str(CANONICAL_DB.parent / "blackboard.db"),
))
ADMIN_TOKEN_FILE = Path(os.environ.get(
    "ADMIN_TOKEN_FILE",
    str(SECRETS_DIR / "clients/admin.token"),
))
FRONTEND_DIR = Path(os.environ.get("FRONTEND_DIR", str(Path(__file__).parent.parent / "frontend")))
CACHE_TTL = 30  # seconds
STATIC_DIR = FRONTEND_DIR

# ── PULSE 面板：版本代号单一事实源（2026-10-04）──────────
# 版本号是活的（/health 报 MIMIR_VERSION），代号必须跟着版本走，不能另立
# 一个手写常量——否则「版本升了代号没升」会在面板上撒谎。故此处维护
# 版本→代号的登记表，未登记版本落 fallback 并显式标注，绝不猜。
CODENAMES = {
    "1.0.0": "The Trust Baseline · 信任基线",
    "1.1.0": "Trust & Interop · 信任与互通",
    "1.2.0": "Entity & Profile · 实体与画像",
    "1.3.0": "Ecosystem · 生态",
    "1.4.0": "Legibility · 可读性",
    "1.4.1": "Extraction Fix · 抽取修复",
    "1.5.0": "Federation & Shared Memory · 联邦与共享",
    "1.6.0": "Perception & Crystallization · 感知与结晶",
    "1.7.0": "Vault Bridge · 知识库桥",
    "1.8.0": "Auto-Capture & Heat · 会话钩子与热度",
    "1.9.0": "Honest Connect · 身份收口与可信采集",
    "1.9.1": "Bridge & Publish · 审核积压与规则收窄",
    "1.9.2": "Tighten · 安全收口与规则收窄",
    "1.9.3": "Connect More · 多源采集与断流告警",
    "1.9.4": "Unblock · 替换状态迁移上线",
    "1.9.5": "Tenant Wall · 隔离租户",
    "1.9.6": "Read Wall · 读侧收口",
    "1.10.0": "Visible · 可见",
    "1.10.1": "Visible · 可见（阶段收口）",
    "1.11.0": "Shield · 安全护盾",
    "1.11.1": "Shield · 安全护盾",
    "1.12.0": "Lineage & Shadow · 谱系与影子决策",
}
CODENAME_FALLBACK = "未登记（版本代号表缺此号）"


def _codename_for(version: str | None) -> str:
    """按版本号查代号；未登记版本如实标注，不猜。"""
    v = (version or "").strip()
    return CODENAMES.get(v, CODENAME_FALLBACK)


# ── 监控水位阈值 (P0-2) ──────────────────────────────
# 投影器 checkpoint 落后 event head 的事件数水位。
# 注意：conversation/candidate/opinion/observation 类事件本就不投影，
# 少量落后属正常；阈值放宽以避免误报。
PROJECTOR_LAG_WARN = int(os.environ.get("PROJECTOR_LAG_WARN", "100"))
PROJECTOR_LAG_CRIT = int(os.environ.get("PROJECTOR_LAG_CRIT", "500"))
# 治理积压水位：human_review 候选数超过即告警。
HUMAN_REVIEW_WARN = int(os.environ.get("HUMAN_REVIEW_WARN", "50"))
# outbox 待投影积压水位。
PENDING_OUTBOX_WARN = int(os.environ.get("PENDING_OUTBOX_WARN", "100"))
# ──────────────────────────────────────────────────────

app = FastAPI(title="Mímir Dashboard", version="4.1.0")

# ── Auth middleware ────────────────────────────────────
DASHBOARD_TOKEN = os.environ.get("DASHBOARD_TOKEN") or ""
if not DASHBOARD_TOKEN:
    token_path = ADMIN_TOKEN_FILE
    if token_path.exists():
        DASHBOARD_TOKEN = token_path.read_text().strip()

import hashlib
import hmac

DASHBOARD_PASSWORD_FILE = Path(os.environ.get(
    "DASHBOARD_PASSWORD_FILE",
    str(SECRETS_DIR / "dashboard_password.sha256"),
))


def _stored_password_hash() -> str:
    env = os.environ.get("DASHBOARD_PASSWORD_HASH", "").strip()
    if env:
        return env
    try:
        if DASHBOARD_PASSWORD_FILE.exists():
            return DASHBOARD_PASSWORD_FILE.read_text().strip()
    except Exception:
        pass
    return ""


_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 14, 8, 1


def hash_password(password: str) -> str:
    """Return ``scrypt$N$r$p$salt_hex$hash_hex`` (salted, memory-hard)."""
    salt = _secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R,
                        p=_SCRYPT_P, dklen=32)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    """Verify against a scrypt hash; legacy unsalted SHA-256 hex still accepted.

    Legacy hashes log a warning — regenerate with
    ``python -m dashboard.backend.main hash-password``.
    """
    if not password or not stored:
        return False
    if stored.startswith("scrypt$"):
        try:
            _, n, r, p, salt_hex, hash_hex = stored.split("$")
            dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex),
                                n=int(n), r=int(r), p=int(p), dklen=len(hash_hex) // 2)
        except Exception:
            return False
        return hmac.compare_digest(dk.hex(), hash_hex)
    logging.getLogger(__name__).warning(
        "dashboard password uses legacy unsalted SHA-256; regenerate it with scrypt")
    return hmac.compare_digest(hashlib.sha256(password.encode()).hexdigest(), stored)


def _session_secret() -> bytes:
    stored = _stored_password_hash()
    if not stored:
        # No password configured (or file unreadable): the old derivation was
        # sha256(b"" + constant) — a public value, so cookies were forgeable.
        # A per-process random secret keeps every cookie unverifiable instead.
        return _RUNTIME_SECRET
    return hashlib.sha256(stored.encode() + b"mimir-dashboard-session-v1").digest()


SESSION_TTL = 7 * 24 * 3600


_revoked_sessions: dict[str, int] = {}  # nonce -> expiry (logout revocation)


def _make_session_token() -> str:
    """``<expiry>.<nonce>.<sig>`` — the nonce lets /logout revoke one session."""
    expiry = int(time.time()) + SESSION_TTL
    nonce = _secrets.token_urlsafe(12)
    sig = hmac.new(_session_secret(), f"{expiry}.{nonce}".encode(), hashlib.sha256).hexdigest()
    return f"{expiry}.{nonce}.{sig}"


def _parse_session_token(token: str) -> tuple[int, str, str] | None:
    try:
        expiry_s, nonce, sig = token.split(".", 2)
        return int(expiry_s), nonce, sig
    except Exception:
        return None


def _valid_session_token(token: str) -> bool:
    parsed = _parse_session_token(token)
    if parsed is None:
        return False
    expiry, nonce, sig = parsed
    if expiry < time.time() or nonce in _revoked_sessions:
        return False
    expect = hmac.new(_session_secret(), f"{expiry}.{nonce}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expect, sig)


def _revoke_session(token: str) -> None:
    parsed = _parse_session_token(token)
    if parsed is None:
        return
    expiry, nonce, _ = parsed
    now = time.time()
    for k in [k for k, exp in _revoked_sessions.items() if exp < now]:
        _revoked_sessions.pop(k, None)
    _revoked_sessions[nonce] = expiry


def _cookie_secure(request) -> bool:
    if os.environ.get("DASHBOARD_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes"):
        return True
    proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def _request_authorized(request) -> bool:
    cookie = request.cookies.get("mimir_session", "")
    if cookie and _valid_session_token(cookie):
        return True
    bearer = request.headers.get("Authorization", "").replace("Bearer ", "").strip()
    return bool(bearer) and bool(DASHBOARD_TOKEN) and hmac.compare_digest(bearer, DASHBOARD_TOKEN)


_login_attempts: dict[str, tuple[int, float]] = {}


@app.post("/api/auth/login")
async def api_auth_login(request: Request, body: dict):
    """Password login -> signed HttpOnly session cookie."""
    ip = request.client.host if request.client else "?"
    cnt, window_start = _login_attempts.get(ip, (0, time.time()))
    if time.time() - window_start > 300:
        cnt, window_start = 0, time.time()
    if cnt >= 10:
        raise HTTPException(429, "too many attempts, try later")
    _login_attempts[ip] = (cnt + 1, window_start)

    password = str((body or {}).get("password", ""))
    ok = _verify_password(password, _stored_password_hash())
    if not ok:
        raise HTTPException(401, "\u5bc6\u7801\u9519\u8bef")
    _login_attempts.pop(ip, None)
    resp = JSONResponse({"ok": True})
    resp.set_cookie("mimir_session", _make_session_token(),
                    max_age=SESSION_TTL, httponly=True, samesite="lax", path="/",
                    secure=_cookie_secure(request))
    return resp


@app.post("/api/auth/logout")
async def api_auth_logout(request: Request):
    _revoke_session(request.cookies.get("mimir_session", ""))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("mimir_session", path="/")
    return resp


@app.get("/api/auth/check")
async def api_auth_check(request: Request):
    return {"ok": _request_authorized(request)}


@app.middleware("http")
async def auth_middleware(request, call_next):
    path = request.url.path
    if path in ("/", "/health", "/api/auth/login", "/api/auth/check"):
        return await call_next(request)
    if path.startswith("/api/") or path.startswith("/v1"):
        if not _request_authorized(request):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return await call_next(request)

# 缓存
_cache: dict[str, tuple[float, Any]] = {}


import functools


def _cache_key(key: str, kwargs: dict) -> str:
    """按查询参数生成缓存键，避免不同过滤器/分页互相污染"""
    if not kwargs:
        return key
    qs = ",".join(f"{k}={v}" for k, v in sorted(kwargs.items()))
    return f"{key}:{qs}"


def _invalidate(*prefixes: str):
    """清除含前缀的全部缓存条目（含带参子键）"""
    for p in prefixes:
        for k in list(_cache.keys()):
            if k == p or k.startswith(p + ":"):
                _cache.pop(k, None)


def _invalidate_all():
    """写操作后清空整个缓存。

    审计 2026-09-07 P1-9：按端点维护失效名单屡漏——conflicts 端点失效的是一个
    不存在的键，crystals/governance-run 零失效，review/commit 漏 facts/governance/
    agents/alerts。写操作是人点按钮，频率极低，整清比维护名单可靠。
    """
    _cache.clear()


def _cached(key: str, ttl: int = CACHE_TTL):
    """缓存装饰器"""
    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            ck = _cache_key(key, kwargs)
            now = time.time()
            if ck in _cache and now - _cache[ck][0] < ttl:
                return _cache[ck][1]
            result = await func(*args, **kwargs)
            _cache[ck] = (now, result)
            return result
        return wrapper
    return decorator


def _get_admin_token() -> str | None:
    if ADMIN_TOKEN_FILE.exists():
        return ADMIN_TOKEN_FILE.read_text().strip()
    return None


async def _mimir_get(path: str) -> dict | None:
    """请求 Mímir API"""
    token = _get_admin_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{MIMIR_API}{path}", headers=headers)
            if resp.status_code == 200:
                return resp.json()
            logger.warning("mimir api GET %s -> %s %s", path, resp.status_code, resp.text[:200])
    except Exception as exc:  # noqa: BLE001 - logged, panel degrades to empty
        logger.warning("mimir api GET %s failed: %s", path, exc)
    return None


async def _mimir_post(path: str, data: dict) -> dict | None:
    """POST 请求 Mímir API"""
    token = _get_admin_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(f"{MIMIR_API}{path}", headers=headers, json=data)
            if resp.status_code in (200, 201):
                return resp.json()
            logger.warning("mimir api POST %s -> %s %s", path, resp.status_code, resp.text[:200])
    except Exception as exc:  # noqa: BLE001 - logged, caller degrades to None
        logger.warning("mimir api POST %s failed: %s", path, exc)
    return None


# ── 工具函数 ──────────────────────────────────────────

def _db_query(query: str, params: tuple = (), database: Path | None = None) -> list[dict]:
    """只读 SQLite 查询（database=None 时落默认 canonical 库）"""
    target = database or CANONICAL_DB
    if not target.exists():
        return []
    try:
        conn = sqlite3.connect(str(target))
        conn.row_factory = sqlite3.Row
        rows = conn.execute(query, params).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception as exc:  # noqa: BLE001 - logged; panel shows empty instead of crashing
        logger.warning("dashboard db query failed (%s): %s", target, exc)
        return []


def _db_query_one(query: str, params: tuple = ()) -> dict | None:
    rows = _db_query(query, params)
    return rows[0] if rows else None


def _sql_tuple(values: tuple[str, ...]) -> str:
    """字面量元组 → SQL IN 列表。

    注意：单元素元组的 repr 是 `('pattern',)` —— 那个尾逗号在 SQL 里是
    语法错误（`IN ('pattern',)` 直接 near ")" syntax error）。此处的职责
    就是把值列表渲染成合法的 `('a','b')`，别让 Python 的 repr 决定 SQL。
    """
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


# ── API 端点 ──────────────────────────────────────────

def _compute_alerts(overview: dict) -> list[dict]:
    """从 overview 数据推导监控水位告警 (P0-2)。

    返回 [{level, code, message, value, threshold}]，level ∈ warn/crit。
    """
    alerts: list[dict] = []

    # 服务本身不可达 → 最高级别告警
    if overview.get("status") != "ok":
        alerts.append({
            "level": "crit", "code": "service_down",
            "message": f"Mímir API 状态异常: {overview.get('status')}",
            "value": overview.get("status"), "threshold": "ok",
        })

    # 投影器 checkpoint 落后水位
    for p in overview.get("projectors", []):
        lag = p.get("lag", 0)
        if lag >= PROJECTOR_LAG_CRIT:
            alerts.append({
                "level": "crit", "code": "projector_lag",
                "message": f"投影器 {p.get('name')} 落后 {lag} 个事件 (≥{PROJECTOR_LAG_CRIT})",
                "value": lag, "threshold": PROJECTOR_LAG_CRIT,
            })
        elif lag >= PROJECTOR_LAG_WARN:
            alerts.append({
                "level": "warn", "code": "projector_lag",
                "message": f"投影器 {p.get('name')} 落后 {lag} 个事件 (≥{PROJECTOR_LAG_WARN})",
                "value": lag, "threshold": PROJECTOR_LAG_WARN,
            })
        if p.get("dead_letter"):
            alerts.append({
                "level": "crit", "code": "projector_dead_letter",
                "message": f"投影器 {p.get('name')} 存在死信",
                "value": p.get("dead_letter"), "threshold": 0,
            })

    # outbox 待投影积压
    pending = overview.get("pending", 0)
    if pending >= PENDING_OUTBOX_WARN:
        alerts.append({
            "level": "warn", "code": "outbox_pending",
            "message": f"outbox 待投影 {pending} 条 (≥{PENDING_OUTBOX_WARN})",
            "value": pending, "threshold": PENDING_OUTBOX_WARN,
        })

    # 死信队列非空
    dead_letters = overview.get("dead_letters", 0)
    if dead_letters:
        alerts.append({
            "level": "warn", "code": "dead_letters",
            "message": f"死信队列 {dead_letters} 条",
            "value": dead_letters, "threshold": 0,
        })

    # 治理积压：human_review 候选数
    governance = overview.get("governance", {}) or {}
    human_review = governance.get("human_review", 0)
    if human_review >= HUMAN_REVIEW_WARN:
        alerts.append({
            "level": "warn", "code": "human_review_backlog",
            "message": f"human_review 积压 {human_review} 条 (≥{HUMAN_REVIEW_WARN})",
            "value": human_review, "threshold": HUMAN_REVIEW_WARN,
        })

    return alerts


@app.get("/api/overview")
@_cached("overview")
async def api_overview():
    """总览页数据"""
    health = await _mimir_get("/health")
    ready = await _mimir_get("/ready")
    learning = await _mimir_get("/v8/learning/status")
    knowledge = await _mimir_get("/v9/knowledge/status")

    # 数据库统计
    facts = _db_query("SELECT domain, fact_type, owner_principal, COUNT(*) as cnt FROM facts WHERE status='active' GROUP BY domain")
    total_facts = sum(r["cnt"] for r in facts)
    
    event_head = 0
    pending = 0
    dead_letters = 0
    principals = 0
    projectors = []
    if ready:
        event_head = ready.get("event_head", 0)
        pending = ready.get("pending", 0)
        dead_letters = ready.get("dead_letters", 0)
        principals = ready.get("principals", 0)
        projectors = ready.get("projectors", [])
    
    # 学习引擎
    candidates = {}
    ingestion = {}
    extraction = {}
    if learning:
        candidates = learning.get("candidates", {})
        ingestion = learning.get("ingestion_runs", {})
        extraction = learning.get("extraction_runs", {})

    # 知识层
    knowledge_items = {}
    enabled_layers = []
    if knowledge:
        knowledge_items = knowledge.get("knowledge_items", {})
        enabled_layers = knowledge.get("enabled_layers", [])

    # 系统资源
    mem_info = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if "MemTotal" in line:
                    mem_info["total"] = round(int(line.split()[1]) / 1024 / 1024, 1)
                elif "MemAvailable" in line:
                    mem_info["available"] = round(int(line.split()[1]) / 1024 / 1024, 1)
                elif "MemFree" in line:
                    mem_info["free"] = round(int(line.split()[1]) / 1024 / 1024, 1)
                if len(mem_info) >= 3:
                    break
    except Exception:
        pass

    # 磁盘
    db_size = "0"
    try:
        db_size = str(round(CANONICAL_DB.stat().st_size / 1024 / 1024, 1))
    except Exception:
        pass

    version = health.get("version", "?") if health else "?"
    schema_version = health.get("schema_version", "?") if health else "?"
    service_status = health.get("status", "down") if health else "down"

    overview = {
        "status": service_status,
        "version": version,
        "schema_version": schema_version,
        "total_facts": total_facts,
        "event_head": event_head,
        "pending": pending,
        "dead_letters": dead_letters,
        "principals": principals,
        "projectors": [
            {
                "name": p["projector_name"],
                "checkpoint": p["checkpoint_event_seq"],
                "status": p["status"],
                "lag": event_head - p["checkpoint_event_seq"],
                "dead_letter": p["dead_letter"],
            }
            for p in projectors
        ],
        "candidates": {
            "review_required": candidates.get("review_required", 0),
            "committed": candidates.get("committed", 0),
            "rejected": candidates.get("rejected", 0),
        },
        "ingestion": {
            "extracted": ingestion.get("extracted", 0),
            "stored": ingestion.get("stored", 0),
        },
        "extraction": {
            "completed": extraction.get("completed", 0),
            "cancelled": extraction.get("cancelled", 0),
        },
        "knowledge": {
            "items": knowledge_items,
            "layers": enabled_layers,
        },
        "memory": {
            "total_gb": mem_info.get("total", 0),
            "available_gb": mem_info.get("available", 0),
            "used_gb": round(mem_info.get("total", 0) - mem_info.get("available", 0), 1),
        },
        "db_size_mb": db_size,
        "facts_by_domain": {r["domain"]: r["cnt"] for r in facts},
        "governance": {
            "provisional": _db_query_one("SELECT COUNT(*) as cnt FROM candidate_facts WHERE status='provisional'")["cnt"],
            "human_review": _db_query_one("SELECT COUNT(*) as cnt FROM candidate_facts WHERE status='human_review'")["cnt"],
            "auto_rejected": _db_query_one("SELECT COUNT(*) as cnt FROM candidate_facts WHERE status='auto_rejected'")["cnt"],
        } if CANONICAL_DB.exists() else {},
    }
    # 监控水位告警 (P0-2)
    overview["alerts"] = _compute_alerts(overview)
    return overview


@app.get("/api/alerts")
@_cached("alerts")
async def api_alerts():
    """监控水位告警 (P0-2)：独立端点，便于轮询与外部监控接入。"""
    overview = await api_overview()
    alerts = overview.get("alerts", [])
    return {
        "alerts": alerts,
        "count": len(alerts),
        "critical": sum(1 for a in alerts if a["level"] == "crit"),
        "warning": sum(1 for a in alerts if a["level"] == "warn"),
        "thresholds": {
            "projector_lag_warn": PROJECTOR_LAG_WARN,
            "projector_lag_crit": PROJECTOR_LAG_CRIT,
            "human_review_warn": HUMAN_REVIEW_WARN,
            "pending_outbox_warn": PENDING_OUTBOX_WARN,
        },
    }


@app.get("/api/facts")
@_cached("facts")
async def api_facts(
    domain: str = None,
    fact_type: str = None,
    owner: str = None,
    q: str = None,
    limit: int = 50,
    offset: int = 0,
):
    """记忆页 — 事实列表"""
    where = ["status='active'"]
    params = []
    if domain:
        where.append("domain=?")
        params.append(domain)
    if fact_type:
        where.append("fact_type=?")
        params.append(fact_type)
    if owner:
        where.append("owner_principal=?")
        params.append(owner)
    if q:
        where.append("(content LIKE ? OR summary LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])

    where_clause = " AND ".join(where) if where else "1=1"
    
    # 总数
    count_row = _db_query_one(f"SELECT COUNT(*) as total FROM facts WHERE {where_clause}", tuple(params))
    total = count_row["total"] if count_row else 0

    # 列表
    facts = _db_query(
        f"SELECT fact_id, content, summary, domain, fact_type, owner_principal, decay_tier, confidence_score, "
        f"current_version, recorded_at, updated_at "
        f"FROM facts WHERE {where_clause} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
        tuple(params) + (limit, offset),
    )

    # 统计
    stats = _db_query(
        "SELECT domain, COUNT(*) as cnt FROM facts WHERE status='active' GROUP BY domain ORDER BY cnt DESC"
    )
    type_stats = _db_query(
        "SELECT fact_type, COUNT(*) as cnt FROM facts WHERE status='active' GROUP BY fact_type ORDER BY cnt DESC"
    )
    owner_stats = _db_query(
        "SELECT owner_principal, COUNT(*) as cnt FROM facts WHERE status='active' GROUP BY owner_principal ORDER BY cnt DESC"
    )

    # Provisional 候选（降权检索）
    provisional_facts = _db_query(
        "SELECT cf.candidate_id as fact_id, cf.content, cf.summary, cf.proposed_domain as domain, "
        "cf.proposed_fact_type as fact_type, cf.proposed_owner_principal as owner_principal, "
        "'1' as current_version, cf.created_at as recorded_at, "
        "cra.risk, cra.confidence, cra.recommendation, cf.status as governance_status "
        "FROM candidate_facts cf "
        "LEFT JOIN candidate_review_assessments cra ON cf.candidate_id = cra.candidate_id "
        "WHERE cf.status='provisional' ORDER BY cra.created_at DESC LIMIT ?",
        (limit,),
    )

    return {
        "total": total,
        "facts": facts,
        "stats": {
            "by_domain": {r["domain"]: r["cnt"] for r in stats},
            "by_type": {r["fact_type"]: r["cnt"] for r in type_stats},
            "by_owner": {r["owner_principal"]: r["cnt"] for r in owner_stats},
        },
        "provisional": provisional_facts,
    }


@app.get("/api/governance")
@_cached("governance")
async def api_governance():
    """治理页 — 评估记录、裁决记录、provisional 列表"""
    # provisional 候选
    provisional = _db_query(
        "SELECT cf.candidate_id, cf.content, cf.summary, cf.proposed_domain, cf.proposed_fact_type, "
        "cf.proposed_owner_principal, cf.created_at, "
        "cra.risk, cra.confidence, cra.recommendation, cra.summary as assessment_summary, "
        "cra.model, cra.created_at as assessed_at "
        "FROM candidate_facts cf "
        "LEFT JOIN candidate_review_assessments cra ON cf.candidate_id = cra.candidate_id "
        "WHERE cf.status='provisional' ORDER BY cra.created_at DESC"
    )

    # 最近评估统计
    stats = _db_query(
        "SELECT decision, COUNT(*) as cnt FROM governance_decisions "
        "GROUP BY decision ORDER BY cnt DESC"
    )
    
    # 待人工审核
    human_review = _db_query(
        "SELECT cf.candidate_id, cf.content, cf.summary, cf.proposed_domain, cf.proposed_fact_type, "
        "cra.risk, cra.confidence, cra.reasoning "
        "FROM candidate_facts cf "
        "LEFT JOIN candidate_review_assessments cra ON cf.candidate_id = cra.candidate_id "
        "WHERE cf.status='human_review' ORDER BY cf.created_at DESC"
    )

    return {
        "provisional": provisional,
        "human_review": human_review,
        "stats": {r["decision"]: r["cnt"] for r in stats},
    }


@app.get("/api/candidates")
@_cached("candidates")
async def api_candidates(status: str = "review_required", limit: int = 50):
    """审批页 — 候选列表"""
    # 新状态直接查数据库，旧状态走 Mímir API
    new_statuses = ("human_review", "provisional", "auto_rejected", "approved", "needs_more_evidence")
    if status in new_statuses:
        rows = _db_query(
            "SELECT candidate_id, content, summary, proposed_domain, proposed_fact_type, "
            "proposed_owner_principal, confidence_score, created_at, updated_at, status "
            "FROM candidate_facts WHERE status=? ORDER BY created_at DESC LIMIT ?",
            (status, limit),
        )
        result = None
        candidates_data = rows
    else:
        result = await _mimir_get(f"/v8/learning/candidates?status={status}&limit={limit}")
        candidates_data = result.get("candidates", result if isinstance(result, list) else []) if result else []
    
    # 统计
    stats = _db_query(
        "SELECT status, COUNT(*) as cnt FROM candidate_facts GROUP BY status"
    )
    
    # 获取治理评估信息
    assessments = {}
    try:
        rows = _db_query(
            "SELECT candidate_id, risk, confidence, is_valuable, is_noise, recommendation, "
            "model, summary, reasoning, created_at "
            "FROM candidate_review_assessments ORDER BY created_at DESC"
        )
        for r in rows:
            cid = r["candidate_id"]
            if cid not in assessments:
                assessments[cid] = r
    except Exception:
        pass
    
    return {
        "candidates": candidates_data,
        "count": len(candidates_data),
        "stats": {r["status"]: r["cnt"] for r in stats},
        "assessments": assessments,
        "source": "api",
    }


@app.post("/api/candidates/{candidate_id}/review")
async def api_review_candidate(candidate_id: str, action: str = Query(...), reason: str = "dashboard review"):
    """审批操作"""
    token = _get_admin_token()
    if not token:
        raise HTTPException(403, "no admin token")
    
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    ik = f"dashboard-{action}-{candidate_id[:8]}-{int(time.time())}"
    
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                f"{MIMIR_API}/v8/candidates/{candidate_id}/review",
                headers=headers,
                json={"action": action, "reason": reason, "idempotency_key": ik},
            )
            if resp.status_code == 200:
                result = resp.json()
                # 如果 approve，自动 commit
                if action == "approve" and result.get("status") == "approved":
                    commit_ik = f"dashboard-commit-{candidate_id[:8]}-{int(time.time())}"
                    commit_resp = await client.post(
                        f"{MIMIR_API}/v8/candidates/{candidate_id}/commit",
                        headers=headers,
                        json={"candidate_id": candidate_id, "idempotency_key": commit_ik},
                    )
                    if commit_resp.status_code != 200:
                        result["commit_error"] = commit_resp.text[:300]
                # 清除缓存（v4 客户视图端点也吃同一审批结果——dash_today
                # 待审列表/dash_library 待审角标/dash_light 待审计数；
                # 漏失效曾致「点完确认无反应」：60s TTL 窗口内重拉命中旧缓存）
                _invalidate_all()
                return result
            return {"error": resp.text}
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/candidates/{candidate_id}/commit")
async def api_commit_candidate(candidate_id: str):
    """提交已批准候选（approved -> committed fact）。用于 auto-commit 失败后的补救。"""
    token = _get_admin_token()
    if not token:
        raise HTTPException(403, "no admin token")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    ik = f"dashboard-commit-{candidate_id[:8]}-{int(time.time())}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                f"{MIMIR_API}/v8/candidates/{candidate_id}/commit",
                headers=headers,
                json={"candidate_id": candidate_id, "idempotency_key": ik},
            )
            # 同 review 路径：v4 dash_* 缓存键也须一并失效
            _invalidate_all()
            if resp.status_code == 200:
                return resp.json()
            return JSONResponse({"error": resp.text[:300]}, status_code=resp.status_code)
    except Exception as e:
        raise HTTPException(500, str(e))


@app.get("/api/conflicts")
async def api_conflicts(status: str = "open", limit: int = 50):
    """List fact conflicts (with both facts' content) for human adjudication."""
    data = await _mimir_get(f"/v12/conflicts?status={status}&limit={limit}")
    if data is None:
        return {"status": "error", "error": "mimir api unreachable"}
    return data


@app.post("/api/conflicts/{conflict_id}/resolve")
async def api_conflict_resolve(conflict_id: str, body: dict):
    """Resolve a conflict: winner stays active, loser becomes disputed."""
    token = _get_admin_token()
    if not token:
        return {"status": "error", "error": "no admin token"}
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{MIMIR_API}/v12/conflicts/{conflict_id}/resolve",
                headers=headers,
                json={"winner_fact_id": body.get("winner_fact_id", ""),
                      "reason": body.get("reason", "")},
            )
            _invalidate_all()
            if resp.status_code in (200, 201):
                return resp.json()
            return {"status": "error", "error": f"API: {resp.text[:300]}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.post("/api/conflicts/{conflict_id}/dismiss")
async def api_conflict_dismiss(conflict_id: str, body: dict | None = None):
    """Dismiss a conflict: both facts stay active."""
    token = _get_admin_token()
    if not token:
        return {"status": "error", "error": "no admin token"}
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{MIMIR_API}/v12/conflicts/{conflict_id}/dismiss",
                headers=headers, json={"reason": (body or {}).get("reason", "")},
            )
            _invalidate_all()
            if resp.status_code in (200, 201):
                return resp.json()
            return {"status": "error", "error": f"API: {resp.text[:300]}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.get("/api/agents")
@_cached("agents")
async def api_agents():
    """Agent 活动页"""
    # 各 Agent 事实统计
    stats = _db_query(
        "SELECT owner_principal, domain, fact_type, COUNT(*) as cnt "
        "FROM facts WHERE status='active' GROUP BY owner_principal, domain, fact_type"
    )
    
    # 聚合
    agents = {}
    for r in stats:
        agent = r["owner_principal"]
        if agent not in agents:
            agents[agent] = {"total": 0, "by_domain": {}, "by_type": {}}
        agents[agent]["total"] += r["cnt"]
        agents[agent]["by_domain"][r["domain"]] = agents[agent]["by_domain"].get(r["domain"], 0) + r["cnt"]
        agents[agent]["by_type"][r["fact_type"]] = agents[agent]["by_type"].get(r["fact_type"], 0) + r["cnt"]

    # 最近活动（过滤掉对话提取噪声，只保留重要事件）
    important_types = ("fact.created", "fact.migrated", "fact.tombstoned",
                       "candidate.created", "candidate.approved", "candidate.rejected",
                       "candidate.committed", "core_memory.promoted",
                       "knowledge.item_created", "candidate.assessed")
    placeholders = ",".join("?" for _ in important_types)
    recent = _db_query(
        f"SELECT event_type, occurred_at, event_seq FROM memory_events "
        f"WHERE event_type IN ({placeholders}) "
        f"ORDER BY event_seq DESC LIMIT 20",
        important_types,
    )

    # 今日新增事实
    from datetime import datetime, timezone, timedelta
    tz = timezone(timedelta(hours=8))
    today = datetime.now(tz).strftime("%Y-%m-%d")
    today_facts = _db_query(
        "SELECT owner_principal, COUNT(*) as cnt FROM facts "
        "WHERE status='active' AND recorded_at >= ? GROUP BY owner_principal",
        (today,),
    )

    # Gateway 实时状态 (user systemd units) + 各 profile 最近消息时间
    import subprocess
    gw_env = {**os.environ,
              "XDG_RUNTIME_DIR": "/run/user/1000",
              "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus"}
    gw_map = [
        ("heimdallr", "hermes-gateway.service", Path.home() / ".hermes/state.db"),
        ("mentor", "hermes-gateway-mentor.service", Path.home() / ".hermes/profiles/mentor/state.db"),
        ("jarvis", "hermes-gateway-jarvis.service", Path.home() / ".hermes/profiles/jarvis/state.db"),
        ("quantmaster", "hermes-gateway-quantmaster.service", Path.home() / ".hermes/profiles/quantmaster/state.db"),
    ]
    gateways = []
    for principal, unit, dbp in gw_map:
        active = False
        try:
            r = subprocess.run(["systemctl", "--user", "is-active", unit],
                               capture_output=True, text=True, timeout=5, env=gw_env)
            active = r.stdout.strip() == "active"
        except Exception:
            pass
        last_msg = None
        if dbp.exists():
            try:
                con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=5)
                row = con.execute("SELECT MAX(timestamp) FROM messages").fetchone()
                con.close()
                if row and row[0] is not None:
                    v = row[0]
                    try:
                        fv = float(v)
                        if fv > 1e12:
                            fv /= 1000.0
                        last_msg = datetime.fromtimestamp(fv, tz=timezone(timedelta(hours=8))).isoformat()
                    except (ValueError, TypeError):
                        last_msg = str(v)
            except Exception:
                pass
        gateways.append({"principal": principal, "unit": unit,
                         "active": active, "last_message": last_msg})

    return {
        "agents": agents,
        "recent_events": recent,
        "today_facts": {r["owner_principal"]: r["cnt"] for r in today_facts},
        "gateways": gateways,
    }


# ── CDC connector → state.db mapping for pipeline pulse ──
STATE_DBS = {
    "hermes-heimdallr-production": Path.home() / ".hermes/state.db",
    "hermes-mentor-profile": Path.home() / ".hermes/profiles/mentor/state.db",
    "hermes-jarvis-profile": Path.home() / ".hermes/profiles/jarvis/state.db",
    "hermes-quantmaster-profile": Path.home() / ".hermes/profiles/quantmaster/state.db",
}


@app.get("/api/pipeline")
@_cached("pipeline", ttl=15)
async def api_pipeline():
    """管线脉搏: CDC 连接器水位 vs 源库最大消息 id + mimir timers."""
    # owner derived from connector_id (checkpoints table has no owner column)
    owner_by_cid = {
        "hermes-heimdallr-production": "heimdallr",
        "hermes-mentor-profile": "mentor",
        "hermes-jarvis-profile": "jarvis",
        "hermes-quantmaster-profile": "quantmaster",
    }
    connectors = []
    for r in _db_query("SELECT connector_id, cursor_json FROM connector_checkpoints"):
        cid = r["connector_id"]
        try:
            wm = int(json.loads(r["cursor_json"] or "{}").get("last_message_rowid", 0))
        except Exception:
            wm = 0
        dbp = STATE_DBS.get(cid)
        src_max = 0
        if dbp and dbp.exists():
            try:
                con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=5)
                src_max = con.execute("SELECT MAX(id) FROM messages").fetchone()[0] or 0
                con.close()
            except Exception:
                pass
        lag = max(0, src_max - wm) if src_max else 0
        connectors.append({
            "connector_id": cid, "owner": owner_by_cid.get(cid, "?"), "watermark": wm,
            "source_max": src_max, "lag": lag,
            "status": "ok" if lag < 500 else "lag",
        })
    import subprocess
    timers = []
    try:
        result = subprocess.run(["systemctl", "list-timers", "--no-pager"],
                                capture_output=True, text=True, timeout=10)
        for line in result.stdout.split("\n"):
            if "mimir" in line.lower() and "timer" in line:
                parts = line.split()
                if len(parts) >= 6:
                    timers.append({"next": parts[0] + " " + parts[1], "left": parts[2],
                                   "last": parts[3] + " " + parts[4], "ago": parts[5],
                                   "unit": parts[-1]})
    except Exception:
        pass
    return {"connectors": connectors, "timers": timers}


@app.get("/api/sources")
@_cached("sources")
async def api_sources():
    """来源与研读页"""
    learning = await _mimir_get("/v8/learning/status")
    knowledge = await _mimir_get("/v9/knowledge/status")

    # 来源统计
    sources = _db_query(
        "SELECT connector_type, COUNT(*) as cnt, MAX(ingested_at) as last_seen "
        "FROM conversation_sources GROUP BY connector_type"
    )

    # 知识项
    knowledge_items = _db_query(
        "SELECT item_id, layer, item_type, status, title, created_at, updated_at "
        "FROM knowledge_items WHERE status != 'archived' ORDER BY created_at DESC"
    )

    return {
        "sources": sources,
        "knowledge_items": knowledge_items,
        "learning": {
            "extracted": learning.get("ingestion_runs", {}).get("extracted", 0) if learning else 0,
            "stored": learning.get("ingestion_runs", {}).get("stored", 0) if learning else 0,
            "candidates_created": learning.get("extraction_runs", {}).get("completed", 0) if learning else 0,
        } if learning else {},
        "knowledge_layers": knowledge.get("knowledge_items", {}) if knowledge else {},
    }


@app.post("/api/knowledge/create")
async def api_knowledge_create(body: dict):
    """创建知识项"""
    token = _get_admin_token()
    if not token:
        return {"status": "error", "error": "no admin token"}

    title = body.get("title", "")
    content = body.get("content", "")
    layer = body.get("layer", "wiki")
    domain = body.get("domain", "system")

    if not title or not content:
        return {"status": "error", "error": "title and content required"}

    import hashlib
    source_hash = hashlib.sha256(title.encode()).hexdigest()
    ik = f"dashboard-knowledge-{source_hash[:16]}-{int(time.time())}"

    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {
        "connector_type": "file",
        "title": title,
        "content": content,
        "owner_principal": "mentor",
        "domain": domain,
        "source_hash": source_hash,
        "idempotency_key": ik,
    }

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                f"{MIMIR_API}/v9/knowledge/items",
                headers=headers,
                json=payload,
            )
            if resp.status_code in (200, 201):
                _invalidate("sources")
                return {"status": "ok", "result": resp.json()}
            return {"status": "error", "error": f"API error: {resp.text}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.post("/api/knowledge/delete")
async def api_knowledge_delete(body: dict):
    """删除知识项（直接标记为 archived）"""
    item_id = body.get("item_id", "")
    if not item_id:
        return {"status": "error", "error": "item_id required"}

    try:
        conn = sqlite3.connect(str(CANONICAL_DB))
        conn.execute("UPDATE knowledge_items SET status='archived' WHERE item_id=?", (item_id,))
        conn.commit()
        conn.close()
        _invalidate("sources")
        return {"status": "ok"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.post("/api/source/add")
async def api_source_add(body: dict):
    """记录信息来源（暂存到知识库，后续开发自动采集）"""
    source_type = body.get("type", "unknown")
    url = body.get("url", "")
    if not url:
        return {"status": "error", "error": "url required"}

    import hashlib
    source_hash = hashlib.sha256(url.encode()).hexdigest()
    ik = f"dashboard-source-{source_hash[:16]}-{int(time.time())}"

    # 作为知识项存入 wiki 层
    token = _get_admin_token()
    if not token:
        return {"status": "error", "error": "no admin token"}

    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # 不再在服务端抓取页面标题：那是一次未经校验的出站请求（SSRF），
    # 只为显示用途。标题由采集器经 mimir_v8.netsafe 安全获取。
    if not str(url).lower().startswith(("http://", "https://")):
        return {"status": "error", "error": "url must be http(s)"}
    title = f"{'RSS' if source_type=='rss' else '网页'}: {url[:60]}"

    payload = {
        "connector_type": "file",
        "title": title,
        "content": f"来源类型: {source_type}\n地址: {url}\n录入时间: {datetime.now(timezone.utc).isoformat()}\n\n待开发自动采集功能。",
        "owner_principal": "mentor",
        "domain": "system",
        "source_hash": source_hash,
        "idempotency_key": ik,
    }

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                f"{MIMIR_API}/v9/knowledge/items",
                headers=headers,
                json=payload,
            )
            if resp.status_code in (200, 201):
                _invalidate("sources")
                return {"status": "ok", "result": resp.json()}
            return {"status": "error", "error": f"API error: {resp.text}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.get("/api/system")
@_cached("system")
async def api_system():
    """系统页"""
    health = await _mimir_get("/health")
    ready = await _mimir_get("/ready")
    projectors_data = await _mimir_get("/v8/projectors")

    # 数据库大小
    db_files = {}
    for f in ["canonical.db", "fts.db", "graph.db", "core_memory.db"]:
        p = CANONICAL_DB.parent / f
        if p.exists():
            db_files[f] = round(p.stat().st_size / 1024 / 1024, 1)

    chroma_path = CANONICAL_DB.parent / "chroma" / "chroma.sqlite3"
    if chroma_path.exists():
        db_files["chroma"] = round(chroma_path.stat().st_size / 1024 / 1024, 1)

    # 事件统计
    event_types = _db_query(
        "SELECT event_type, COUNT(*) as cnt FROM memory_events GROUP BY event_type ORDER BY cnt DESC"
    )

    # 三层存量（PULSE）：分层定义必须与检索内核逐位一致
    # （mimir_v8/query.py LAYER{1,2,3}_FACT_TYPES）。dashboard 刻意不依赖
    # mimir_v8，故此处硬编码同一组字符串；两处漂移由测试兜住。
    layer3 = ("iron_rule", "user_pref", "skill")
    layer2 = ("pattern",)
    layer1 = ("event", "project_config", "ephemeral", "learning", "reference")
    layer_rows = _db_query(
        "SELECT CASE "
        f"WHEN fact_type IN {_sql_tuple(layer3)} THEN 'l3' "
        f"WHEN fact_type IN {_sql_tuple(layer2)} THEN 'l2' "
        f"WHEN fact_type IN {_sql_tuple(layer1)} THEN 'l1' "
        "ELSE 'other' END AS layer, COUNT(*) AS cnt "
        "FROM facts WHERE status='active' GROUP BY layer"
    )
    layer_counts = {r["layer"]: r["cnt"] for r in layer_rows}

    # 投影器
    projectors = []
    if projectors_data:
        projectors = projectors_data.get("projectors", [])
    elif ready:
        projectors = ready.get("projectors", [])

    version = health.get("version") if health else "?"

    return {
        "version": version,
        "codename": _codename_for(version),
        "schema_version": health.get("schema_version") if health else "?",
        "service": health.get("service") if health else "?",
        "status": health.get("status") if health else "?",
        "facts": ready.get("facts", 0) if ready else 0,
        "event_head": ready.get("event_head", 0) if ready else 0,
        "principals": ready.get("principals", 0) if ready else 0,
        "pending": ready.get("pending", 0) if ready else 0,
        "dead_letters": ready.get("dead_letters", 0) if ready else 0,
        "projectors": projectors,
        "db_files": db_files,
        "event_types": {r["event_type"]: r["cnt"] for r in event_types},
        "layer_counts": layer_counts,
    }




@app.get("/api/decay")

async def api_decay():
    """Decay curve statistics — tier distribution and decayed facts."""
    tiers = _db_query(
        "SELECT decay_tier, COUNT(*) as cnt FROM facts WHERE status='active' GROUP BY decay_tier"
    )
    decayed = _db_query(
        "SELECT COUNT(*) as cnt FROM facts WHERE status='archived' AND decayed_at IS NOT NULL"
    )
    events = _db_query(
        "SELECT event_type, COUNT(*) as cnt FROM memory_events WHERE event_type='fact.decayed' GROUP BY event_type"
    )
    return {
        "tier_distribution": {r["decay_tier"]: r["cnt"] for r in tiers},
        "total_decayed": decayed[0]["cnt"] if decayed else 0,
        "decay_events": events[0]["cnt"] if events else 0,
    }


@app.get("/api/trust")

async def api_trust():
    """Trust score distribution."""
    scores = _db_query(
        "SELECT confidence_score, COUNT(*) as cnt FROM facts WHERE status='active' GROUP BY confidence_score ORDER BY confidence_score"
    )
    high = sum(r["cnt"] for r in scores if r["confidence_score"] is not None and r["confidence_score"] >= 0.7)
    mid = sum(r["cnt"] for r in scores if r["confidence_score"] is not None and 0.3 <= r["confidence_score"] < 0.7)
    low = sum(r["cnt"] for r in scores if r["confidence_score"] is not None and r["confidence_score"] < 0.3)
    none_cnt = sum(r["cnt"] for r in scores if r["confidence_score"] is None)
    return {"high": high, "medium": mid, "low": low, "none": none_cnt, "total": high + mid + low + none_cnt}


@app.post("/api/search/trace")
async def api_search_trace(body: dict):
    """v12 recall funnel trace (proxies POST /v12/search/trace)."""
    text = (body or {}).get("text", "")
    if not text:
        return {"status": "error", "error": "text required"}
    limit = int((body or {}).get("limit", 10))
    dedup_threshold = float((body or {}).get("dedup_threshold", 0.8))
    token = _get_admin_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {"text": text, "limit": limit, "candidate_limit": 50}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{MIMIR_API}/v12/search/trace?dedup_threshold={dedup_threshold}",
                headers=headers, json=payload,
            )
            if resp.status_code in (200, 201):
                return resp.json()
            return {"status": "error", "error": f"API: {resp.text[:300]}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.post("/api/query/trace")
async def api_query_trace(body: dict):
    """③-1 RECALL 漏斗（代理 POST /v8/query?trace=true）。

    与 /api/search/trace 并列而非替换：旧通道供今天页「问我的助手」，
    新通道供「检索洞察」漏斗面板，消费六阶段 + 每步 verdict。
    """
    text = (body or {}).get("text", "")
    if not text:
        return {"status": "error", "error": "text required"}
    limit = int((body or {}).get("limit", 10))
    token = _get_admin_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    payload = {"text": text, "limit": limit, "candidate_limit": 50}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"{MIMIR_API}/v8/query?trace=true", headers=headers, json=payload,
            )
            if resp.status_code in (200, 201):
                return resp.json()
            return {"status": "error", "error": f"API: {resp.text[:300]}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.get("/api/quality")
@_cached("quality")
async def api_quality():
    """v12 retrieval quality board: 7-day signals, quality_metrics, queued feedback."""
    # #98: same 7-day cutoff as /v12/evolve/report (ISO strings compare in order).
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    metrics = _db_query(
        "SELECT date, query_count, hit_count, avg_score AS avg_hits, zero_hit_count, "
        "useful_signals, useless_signals, evolved_at "
        "FROM quality_metrics ORDER BY evolved_at DESC LIMIT 14"
    )
    for cycle in metrics:
        if not (cycle["hit_count"] or 0) + (cycle["zero_hit_count"] or 0):
            cycle["avg_hits"] = None
    signals = _db_query(
        "SELECT signal, COUNT(*) as cnt FROM search_feedback WHERE created_at >= ? GROUP BY signal",
        (since,),
    )
    recent_feedback = _db_query(
        "SELECT feedback_id, query_text, fact_id, signal, user_principal, created_at "
        "FROM search_feedback ORDER BY created_at DESC LIMIT 20"
    )
    evolved_events = _db_query(
        "SELECT payload_json, occurred_at FROM memory_events "
        "WHERE event_type='fact.evolved' ORDER BY event_seq DESC LIMIT 10"
    )
    total_feedback = sum(r["cnt"] for r in signals)
    return {
        "window_days": 7,
        "signals": {r["signal"]: r["cnt"] for r in signals},
        "total_feedback": total_feedback,
        "recent_cycles": metrics,
        "recent_feedback": recent_feedback,
        "evolved_events": [
            {"payload": r["payload_json"], "occurred_at": r["occurred_at"]}
            for r in evolved_events
        ],
    }


@app.get("/api/crystals")
async def api_crystals(status: str = "candidate"):
    """v12 skill crystallization candidates (M3b)"""
    token = _get_admin_token()
    if not token:
        return {"status": "error", "error": "no admin token"}
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                f"{MIMIR_API}/v12/crystals?status={status}", headers=headers
            )
            if resp.status_code in (200, 201):
                return resp.json()
            return {"status": "error", "error": f"API: {resp.text[:300]}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.post("/api/crystals/scan")
async def api_crystals_scan(body: dict | None = None):
    """Trigger a v12 crystal scan (clusters recent facts by topic)."""
    token = _get_admin_token()
    if not token:
        return {"status": "error", "error": "no admin token"}
    window_days = int((body or {}).get("window_days", 7))
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                f"{MIMIR_API}/v12/crystals/scan?window_days={window_days}",
                headers=headers, json={},
            )
            _invalidate_all()
            if resp.status_code in (200, 201):
                return resp.json()
            return {"status": "error", "error": f"API: {resp.text[:300]}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.post("/api/crystals/{candidate_id}/approve")
async def api_crystals_approve(candidate_id: str, body: dict | None = None):
    """Human approve a crystallization candidate -> materializes a pattern fact."""
    token = _get_admin_token()
    if not token:
        return {"status": "error", "error": "no admin token"}
    owner = (body or {}).get("owner_principal") or "mentor"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{MIMIR_API}/v12/crystals/{candidate_id}/approve",
                headers=headers, json={"owner_principal": owner},
            )
            _invalidate_all()
            if resp.status_code in (200, 201):
                return resp.json()
            return {"status": "error", "error": f"API: {resp.text[:300]}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.post("/api/crystals/{candidate_id}/dismiss")
async def api_crystals_dismiss(candidate_id: str, body: dict | None = None):
    """Reject a crystallization candidate."""
    token = _get_admin_token()
    if not token:
        return {"status": "error", "error": "no admin token"}
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                f"{MIMIR_API}/v12/crystals/{candidate_id}/dismiss",
                headers=headers, json={"reason": (body or {}).get("reason", "")},
            )
            _invalidate_all()
            if resp.status_code in (200, 201):
                return resp.json()
            return {"status": "error", "error": f"API: {resp.text[:300]}"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.get("/api/opinions")
async def api_opinions(owner: str | None = None, limit: int = Query(default=50)):
    """v10 Opinions 列表"""
    params = {"limit": limit}
    if owner:
        params["owner"] = owner
    return await _mimir_get_params("/v10/opinions", params)


@app.get("/api/observations")
async def api_observations(owner: str | None = None, limit: int = Query(default=20)):
    """v10 Observations 列表"""
    params = {"limit": limit}
    if owner:
        params["owner"] = owner
    return await _mimir_get_params("/v10/observations", params)


async def _mimir_get_params(path: str, params: dict) -> dict:
    """辅助函数：带参数访问 Mímir API"""
    import urllib.parse
    token = _get_admin_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    suffix = ""
    if params:
        suffix = "?" + urllib.parse.urlencode(params)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(f"{MIMIR_API}{path}{suffix}", headers=headers)
            if resp.status_code == 200:
                return resp.json()
    except Exception:
        pass
    return {}


@app.get("/api/timers")
async def api_timers():
    """Systemd timer status for Mimir workers."""
    import subprocess
    result = subprocess.run(
        ["systemctl", "list-timers", "--no-pager"],
        capture_output=True, text=True, timeout=10
    )
    lines = result.stdout.split("\n")
    timers = []
    for line in lines:
        if "mimir" in line.lower() and "timer" in line:
            parts = line.split()
            if len(parts) >= 5:
                timers.append({
                    "next": parts[0] + " " + parts[1] if len(parts) > 1 else "?",
                    "left": parts[2] if len(parts) > 2 else "?",
                    "last": parts[3] + " " + parts[4] if len(parts) > 4 else "?",
                    "ago": parts[5] if len(parts) > 5 else "?",
                    "unit": parts[-1] if parts else "?",
                })
    return {"timers": timers}

@app.get("/", response_class=HTMLResponse)
async def index():
    index_path = STATIC_DIR / "index.html"
    if index_path.exists():
        return HTMLResponse(index_path.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>Mímir Dashboard</h1><p>Frontend not built yet.</p>")


@app.post("/api/observations/consolidate")
async def api_consolidate_observations():
    """通过 v10 API 触发 observation 汇总"""
    token = _get_admin_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(f"{MIMIR_API}/v10/observations/consolidate", headers=headers, json={})
            return resp.json()
    except Exception as e:
        return {"error": str(e)}


@app.post("/api/governance/run")
async def api_governance_run(body: dict):
    """通过 v10 API 触发治理流水线"""
    token = _get_admin_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(f"{MIMIR_API}/v10/governance/run", headers=headers, json=body or {"dry_run": False})
            _invalidate_all()
            return resp.json()
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/governance/decisions")
async def api_governance_decisions(limit: int = Query(default=50, ge=1, le=200)):
    """查询治理裁决记录"""
    rows = _db_query(
        "SELECT decision_id, candidate_id, decision, reason, previous_status, new_status, created_at "
        "FROM governance_decisions ORDER BY created_at DESC LIMIT ?",
        (limit,),
    )
    return {"decisions": rows, "count": len(rows)}


# ── v13/v14: skills / federation / blackboard / projection ───────────────

@app.get("/api/skills")
@_cached("skills")
async def api_skills():
    """v14 AutoSkill: competent wiki candidates + already-promoted skills.

    Dual view from one endpoint: candidates come from the /v14 API;
    promoted skills are read straight off the canonical facts table
    (fact_type='skill').
    """
    api_resp = await _mimir_get("/v14/skills/candidates") or {}
    candidates = api_resp.get("candidates", [])
    promoted = _db_query(
        "SELECT fact_id, content, summary, owner_principal, "
        "domain, status, created_at FROM facts "
        "WHERE fact_type='skill' ORDER BY created_at DESC LIMIT 200"
    )
    ledger = _db_query(
        "SELECT topic, success_count, skill_fact_id, last_success_at "
        "FROM skill_topics ORDER BY success_count DESC, topic LIMIT 500"
    )
    return {
        "status": "ok",
        "candidates": candidates,
        "promoted": promoted,
        "ledger": ledger,
    }


@app.post("/api/skills/promote")
async def api_skills_promote(body: dict):
    """One-click approval: materialize a competent topic as an L3 skill."""
    result = await _mimir_post("/v14/skills/promote", {
        "topic": (body or {}).get("topic", ""),
    })
    if result is None:
        return {"status": "error",
                "error": "promote failed (below threshold or API down)"}
    _invalidate_all()
    return result


@app.get("/api/federation")
@_cached("federation")
async def api_federation():
    """v14 cross-node CRDT federation: peer registry + event ledger stats.

    Federation has no REST surface by design (it is a node-to-node
    protocol); the dashboard reads the two additive tables directly.
    单节点部署从未运行过联邦协议时两表不存在——这是合法形态而非错误：
    2026-09-08 前此处每轮 60s 刷 4-5 行 "no such table" WARNING（2365 行/夜，
    由遗留 headless 探针浏览器的 devMode 轮询触发）。表缺失时诚实返回
    configured=false + 说明，不再走 _db_query 的告警路径。
    """
    # 先探测表是否存在（sqlite_master 只读，无异常路径）
    tables = _db_query(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name IN ('federation_peers','federation_events')"
    )
    present = {row["name"] for row in tables}
    if not {"federation_peers", "federation_events"} <= present:
        return {
            "status": "ok",
            "configured": False,
            "single_node": True,
            "note": "单节点运行：联邦表未创建（节点间协议从未在本机启用）",
            "peers": [],
            "events_total": 0,
            "events_by_op": [],
            "lamport_max": 0,
            "recent_events": [],
        }
    peers = _db_query(
        "SELECT node_id, fingerprint, registered_at "
        "FROM federation_peers ORDER BY registered_at"
    )
    events_total = _db_query_one(
        "SELECT COUNT(*) AS n FROM federation_events"
    )
    events_by_op = _db_query(
        "SELECT op, COUNT(*) AS count FROM federation_events GROUP BY op"
    )
    lamport_max = _db_query_one(
        "SELECT MAX(lamport) AS m FROM federation_events"
    )
    recent = _db_query(
        "SELECT seq, event_id, crdt_key, lamport, node_id, op, recorded_at "
        "FROM federation_events ORDER BY seq DESC LIMIT 50"
    )
    return {
        "status": "ok",
        "configured": bool(peers) or bool(events_total and events_total["n"]),
        "peers": peers,
        "events_total": events_total["n"] if events_total else 0,
        "events_by_op": events_by_op,
        "lamport_max": lamport_max["m"] if lamport_max else 0,
        "recent_events": recent,
    }


@app.get("/api/blackboard")
@_cached("blackboard")
async def api_blackboard():
    """v13 shared blackboards: board list + entry counts (read-only view).

    The active board surface stays on the /v13 API; this endpoint gives
    the dashboard a census across all boards.
    """
    boards = _db_query(
        "SELECT board_id, title, participants, status, created_at, ended_at "
        "FROM blackboards ORDER BY created_at DESC LIMIT 200",
        database=BLACKBOARD_DB,
    )
    counts = _db_query(
        "SELECT board_id, COUNT(*) AS entries FROM blackboard_entries "
        "GROUP BY board_id",
        database=BLACKBOARD_DB,
    )
    count_map = {c["board_id"]: c["entries"] for c in counts}
    for board in boards:
        board["entry_count"] = count_map.get(board["board_id"], 0)
    active_entries = _db_query(
        "SELECT e.seq, e.board_id, e.author, e.content, e.created_at "
        "FROM blackboard_entries e JOIN blackboards b "
        "ON e.board_id=b.board_id "
        "WHERE b.status='active' ORDER BY e.seq DESC LIMIT 50",
        database=BLACKBOARD_DB,
    )
    return {
        "status": "ok",
        "boards": boards,
        "active_entries": active_entries,
    }


@app.post("/api/projection")
async def api_projection(body: dict):
    """v14 cross-model projection preview: search → tier injection blocks.

    Proxies /v14/projection so the dashboard UI can show what each model
    tier would receive for a given query, without exposing the admin
    token to the browser.
    """
    payload = {
        "text": (body or {}).get("text", ""),
        "tier": (body or {}).get("tier", "claude"),
        "limit": int((body or {}).get("limit", 10)),
    }
    result = await _mimir_post("/v14/projection", payload)
    if result is None:
        return {"status": "error",
                "error": "projection failed (bad tier or API down)"}
    return result


# ── v11: symbolic memory + code graph proxy ──────────────────────────────
# (audit 2026-09-07 P1-9: the decorator used to sit on the comment line above
#  and was never registered — the frontend got 404 on every call.)
@app.post("/v11/symbolic/offload")
async def v11_symbolic_offload(body: dict):
    """转发符号记忆卸载到 Mímir v11 API"""
    return await _mimir_post("/v11/symbolic/offload", dict(body))


@app.get("/v11/symbolic/canvas")
async def v11_symbolic_canvas(session_key: str = "dashboard"):
    """转发符号画布查询"""
    return await _mimir_get(f"/v11/symbolic/canvas?session_key={session_key}")


@app.get("/v11/symbolic/{node_id}")
async def v11_symbolic_recall(node_id: str):
    """转发符号原文召回"""
    return await _mimir_get(f"/v11/symbolic/{node_id}")


@app.get("/v11/code/search")
async def v11_code_search(q: str, limit: int = Query(default=30, le=50)):
    """转发代码符号搜索"""
    return await _mimir_get(f"/v11/code/search?q={q}&limit={limit}")


@app.get("/v11/code/impact/{symbol_id}")
async def v11_code_impact(symbol_id: str):
    """转发代码影响分析"""
    return await _mimir_get(f"/v11/code/impact/{symbol_id}")


# Static files are served via nginx/cloudflare; API only here

# ── v4: customer-view aggregates ───────────────────────────────────────
# spec: docs/plans/2026-09-05-dashboard-v4-customer-redesign-design.md §3.2
# 判例修正（2026-09-07 三面勘察，对生产 canonical.db 逐列核实）：
#   facts 时间列 = recorded_at/updated_at（无 created_at）
#   「有分歧」= status='disputed'（是状态值非列；生产实存 3 条）
#   待审候选真状态 = human_review（review_required 在生产恒空）
#   「从哪学的」= fact_sources→sources join，title 多 NULL，source_kind 才可靠

V4_CONFIDENCE_LABELS = ((0.8, "很确定"), (0.5, "还行"), (0.0, "待观察"))


def _v4_conf_label(c: float | None) -> str:
    """客户语言三档置信（spec §2.5）：≥0.8 很确定 / 0.5~0.8 还行 / <0.5 待观察"""
    for floor, label in V4_CONFIDENCE_LABELS:
        if (c or 0) >= floor:
            return label
    return "待观察"


def _v4_card(r: dict, source_name: str | None = None) -> dict:
    """facts 行 → 客户卡片（技术词全藏正面，spec §2.5）"""
    return {
        "summary": r.get("summary") or (r.get("content") or "")[:80],
        "domain": r.get("domain", ""),
        "confidence": r.get("confidence_score"),
        "confidence_label": _v4_conf_label(r.get("confidence_score")),
        "source_name": source_name or r.get("source_name") or "记忆管家",
        "recorded_at": r.get("recorded_at"),
        "fact_id": r.get("fact_id"),
    }


@app.get("/api/dashboard/today")
@_cached("dash_today", ttl=60)
async def api_dashboard_today():
    """客户视图·今天 — 学到/待审/淡忘单请求聚合，任一上游断只降级不塌（spec §3.4）"""
    error_sources: list[str] = []
    learned: list[dict] = []
    pending: list[dict] = []
    decayed: list[dict] = []

    # 待审候选：真状态 human_review（review_required 生产恒空——2026-09-07 对表钉死）
    cand = await _mimir_get("/v8/learning/candidates?status=human_review&limit=20")
    if cand is None:
        error_sources.append("learning_candidates")
    else:
        for c in (cand.get("candidates") or [])[:20]:
            pending.append({
                "candidate_id": c.get("candidate_id"),
                "summary": c.get("summary") or (c.get("content") or "")[:80],
                "domain": c.get("proposed_domain", ""),
                "confidence": c.get("confidence_score"),
                "confidence_label": _v4_conf_label(c.get("confidence_score")),
                "source_name": c.get("source_name", "学习引擎"),
                "created_at": c.get("created_at"),
            })

    # 今天学到的 facts（时间列=recorded_at）
    try:
        rows = _db_query(
            "SELECT f.domain, f.summary, f.confidence_score, f.recorded_at, f.fact_id, "
            "COALESCE(NULLIF(sp.title,''), sp.source_kind) AS source_name "
            "FROM facts f "
            "LEFT JOIN fact_sources fs ON fs.fact_id=f.fact_id AND fs.version=f.current_version "
            "LEFT JOIN sources sp ON sp.source_id=fs.source_id "
            "WHERE f.status='active' AND date(f.recorded_at)=date('now','localtime') "
            "ORDER BY f.recorded_at DESC LIMIT 30")
        learned = [_v4_card(r) for r in rows]
    except Exception:
        error_sources.append("facts_today")

    # 最近淡忘（decay_tier 事实层；decayed_at 多 NULL，按 tier 就近3日窗取事件面）
    try:
        rows = _db_query(
            "SELECT f.summary, f.recorded_at "
            "FROM facts f "
            "WHERE f.status='active' AND f.decay_tier IN ('L4_temporary','L5_archive') "
            "AND date(f.recorded_at)>=date('now','-3 days','localtime') LIMIT 10")
        decayed = [{"summary": r["summary"], "last_touched": r["recorded_at"]}
                   for r in rows]
    except Exception:
        error_sources.append("decayed_recent")

    return {
        "date": datetime.now().astimezone().date().isoformat(),
        "groups": [{"label": "今天", "kind": "today",
                    "learned": learned, "pending": pending, "decayed": decayed}],
        "degraded": bool(error_sources),
        "error_sources": error_sources,
    }


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@app.get("/api/dashboard/library")
@_cached("dash_library", ttl=60)
async def api_dashboard_library(offset: int = Query(default=0, ge=0),
                                limit: int = Query(default=50, ge=1, le=100),
                                filter: str = Query(default="all")):
    """客户视图·记忆库 — 全量卡片流+筛选（all/disputed/pending）spec §2.1"""
    error_sources: list[str] = []
    where = "f.status='active'"
    if filter == "disputed":
        # 「有分歧的记忆」= status='disputed'（状态值非列——2026-09-07 对表钉死）
        where = "f.status='disputed'"
    elif filter == "pending":
        where = "f.status='active' AND f.human_status='unreviewed'"

    cards: list[dict] = []
    total = 0
    try:
        cnt_rows = _db_query(f"SELECT COUNT(*) AS cnt FROM facts f WHERE {where}")
        total = cnt_rows[0]["cnt"] if cnt_rows else 0
        rows = _db_query(
            f"SELECT f.domain, f.summary, f.confidence_score, f.recorded_at, f.fact_id, "
            f"COALESCE(NULLIF(sp.title,''), sp.source_kind) AS source_name "
            f"FROM facts f "
            f"LEFT JOIN fact_sources fs ON fs.fact_id=f.fact_id AND fs.version=f.current_version "
            f"LEFT JOIN sources sp ON sp.source_id=fs.source_id "
            f"WHERE {where} ORDER BY f.recorded_at DESC LIMIT ? OFFSET ?",
            (limit, offset))
        cards = [_v4_card(r) for r in rows]
    except Exception:
        error_sources.append("library_query")

    # 待审角标：真状态 human_review（学习引擎侧）
    pending_count = 0
    cand = await _mimir_get("/v8/learning/candidates?status=human_review&limit=1")
    if cand is None:
        error_sources.append("learning_candidates")
    else:
        pending_count = cand.get("count") or len(cand.get("candidates") or [])

    return {"cards": cards, "total": total, "pending_count": pending_count,
            "degraded": bool(error_sources), "error_sources": error_sources}


@app.get("/api/pipeline_health")
@_cached("dash_pipeline_health", ttl=60)
async def api_pipeline_health():
    """1.0-D 管道健康面板：抽取链水位分桶三线 + LLM 不可用 + 治理成败率。

    盘点教训（09-11）：2902 积压在看板上不可见——壳 run 虚胖水位全靠
    SQL 探针。本端点把「管道在不在转」变成一眼可见。
    """
    try:
        rows = _db_query("""
            SELECT s.connector_type AS ct, i.status AS st, COUNT(*) AS n
            FROM ingestion_runs i
            JOIN conversation_sources s ON s.source_id = i.source_id
            WHERE i.status = 'stored'
            GROUP BY 1, 2""")
    except Exception as exc:
        return {"status": "degraded", "error": f"pipeline query failed: {exc}",
                "checked_at": _now_iso()}
    by_type: dict[str, int] = {}
    for r in rows:
        by_type[r["ct"]] = by_type.get(r["ct"], 0) + int(r["n"])
    total_stored = sum(by_type.values())

    # llm_unavailable 近 24h
    try:
        una = _db_query("""
            SELECT COUNT(*) AS n FROM extraction_runs
            WHERE error_code = 'llm_unavailable'
              AND started_at >= datetime('now', '-24 hours')""")
        llm_unavailable = int(una[0]["n"]) if una else 0
    except Exception:
        llm_unavailable = 0

    # shell-run settlement visibility (content_purged = honest backlog cleanup)
    try:
        purged = _db_query("""
            SELECT COUNT(*) AS n FROM extraction_runs
            WHERE error_code = 'content_purged'
              AND started_at >= datetime('now', '-24 hours')""")
        purged_today = int(purged[0]["n"]) if purged else 0
    except Exception:
        purged_today = 0

    # governance success rate, 24h
    try:
        gov = _db_query("""
            SELECT success AS s, COUNT(*) AS n FROM candidate_review_assessments
            WHERE created_at >= datetime('now', '-24 hours')
            GROUP BY 1""")
        gok = sum(int(r["n"]) for r in gov if r["s"])
        gtotal = sum(int(r["n"]) for r in gov)
        gov_rate = round(gok / gtotal, 3) if gtotal else None
    except Exception:
        gov_rate = None

    # backlog age per connector (oldest stored)
    try:
        ages = _db_query("""
            SELECT s.connector_type AS ct,
                   MIN(i.started_at) AS oldest
            FROM ingestion_runs i
            JOIN conversation_sources s ON s.source_id = i.source_id
            WHERE i.status = 'stored'
            GROUP BY 1""")
        oldest = {r["ct"]: r["oldest"] for r in ages}
    except Exception:
        oldest = {}

    # yellow-light rule: total > 500
    light = "green" if total_stored <= 500 else "yellow"
    return {
        "light": light,
        "stored_total": total_stored,
        "stored_by_connector": by_type,
        "oldest_stored_by_connector": oldest,
        "llm_unavailable_24h": llm_unavailable,
        "purged_settled_24h": purged_today,
        "governance_success_rate_24h": gov_rate,
        "checked_at": _now_iso(),
    }


@app.get("/api/dashboard/health-light")
@_cached("dash_light", ttl=60)
async def api_dashboard_health_light():
    """客户视图·健康灯 绿/黄/红（spec §2.4）——一盏灯，运维细节点开看"""
    ready = await _mimir_get("/ready")
    if not ready:
        return {"light": "red", "reasons": ["Mímir API 不可达"],
                "pending_count": 0, "checked_at": _now_iso()}

    learning = await _mimir_get("/v8/learning/status")
    reasons: list[str] = []
    if ready.get("status") != "ready":
        reasons.append("API 未就绪")
    # 1.0-D: 检索通道 degraded 进健康灯（此前 channels 态藏在查询响应里）
    try:
        probe = await _mimir_post("/v8/query", {"text": "health-light probe", "limit": 1})
        if isinstance(probe, dict) and probe.get("recall_verdict") == "degraded":
            reasons.append("检索通道降级 (recall_verdict=degraded)")
    except Exception:
        pass
    # 1.0-D: 积压黄灯——水位过 500 即亮（管道健康面板同规则）
    try:
        ph = _db_query("""
            SELECT COUNT(*) AS n FROM ingestion_runs i
            JOIN conversation_sources s ON s.source_id = i.source_id
            WHERE i.status = 'stored'""")
        backlog = int(ph[0]["n"]) if ph else 0
        if backlog > 500:
            reasons.append(f"抽取积压 {backlog} 条（>500）")
    except Exception:
        pass
    if ready.get("dead_letters", 0) > 0:
        reasons.append(f"死信 {ready['dead_letters']} 条")
    bad_proj = [p["projector_name"] for p in ready.get("projectors", [])
                if p.get("last_error_code") or p.get("status") not in ("idle", "running")]
    if bad_proj:
        reasons.append(f"投影器异常: {', '.join(bad_proj)}")
    # 真键 human_review（review_required 生产恒空——2026-09-07 对表钉死）
    pending = ((learning or {}).get("candidates", {}).get("human_review", 0)) or 0
    if pending > 30:
        reasons.append(f"待审堆积 {pending} 条")
    light = "red" if ready.get("status") != "ready" else ("yellow" if reasons else "green")
    return {"light": light, "reasons": reasons,
            "pending_count": pending, "checked_at": _now_iso()}


# ── 启动入口 ──────────────────────────────────────────
def _cli(argv: list[str]) -> None:
    """``hash-password`` prints a scrypt hash; no arguments runs a local dev server."""
    if argv and argv[0] == "hash-password":
        import getpass
        pw = getpass.getpass("Dashboard password: ")
        if not pw:
            raise SystemExit("empty password")
        if pw != getpass.getpass("Repeat: "):
            raise SystemExit("passwords do not match")
        print(hash_password(pw))
        return
    if argv:
        raise SystemExit("usage: python -m dashboard.backend.main [hash-password]")
    import uvicorn
    port = int(os.environ.get("PORT", "8800"))
    uvicorn.run("main:app", host="127.0.0.1", port=port, reload=True)


if __name__ == "__main__":  # pragma: no cover
    import sys as _sys
    _cli(_sys.argv[1:])
