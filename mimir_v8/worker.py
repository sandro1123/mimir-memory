"""Operational workers for Mímir v8.2 production."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path

from .governance import run_governance_once, fast_track_commit_all
from .config import MimirPaths
from .connectors import HermesStateCDC
from .evaluator import Evaluator
from .extraction import EvidenceInput, ExtractionService
from .learning import ConversationEnvelope, ConversationMessage, LearningService
from .collectors import RSSCollector
from .review import ReviewQueue, age_bucket
from .reporting import ReportGenerator, DeepReader
from .retention import RetentionService
from .trust import TrustManager
from .store import CanonicalStore, new_id, sha256_text, utc_now
from .evolve import EvolveMemService
from .review_backlog import add_review_backlog_parser
from .source_purge import add_source_purge_parser

logger = logging.getLogger("mimir_v8.worker")



# P48 抽取链 LLM 失败语义化（审计 09-07 P1-5 / 移交单 §2.2）：
# 9router 抖动窗内 LLM 不可用 ≠ 对话无价值——failed(llm_unavailable)
# 保留 ingestion=stored 供下轮重试；同 run 24h 内撞 LLM_BACKOFF_HITS 次后
# 退避出队，不再每 30 分钟撞死马。
LLM_BACKOFF_WINDOW_HOURS = 24
LLM_BACKOFF_HITS = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mímir v8.2 governed worker")
    sub = parser.add_subparsers(dest="command", required=True)
    cdc = sub.add_parser("hermes-cdc")
    cdc.add_argument("--state-db", default=os.environ.get("MIMIR_HERMES_STATE_DB", ""))
    cdc.add_argument("--connector-id", default=os.environ.get("MIMIR_CONNECTOR_ID", "hermes-mentor"))
    cdc.add_argument("--owner", default=os.environ.get("MIMIR_CONNECTOR_OWNER", "mentor"))
    cdc.add_argument("--actor", default=os.environ.get("MIMIR_CONNECTOR_ACTOR", "service:hermes_collector"))
    cdc.add_argument("--limit", type=int, default=int(os.environ.get("MIMIR_CDC_LIMIT", "500")))
    retention = sub.add_parser("retention")
    retention.add_argument("--actor", default=os.environ.get("MIMIR_RETENTION_ACTOR", "service:retention_worker"))
    retention.add_argument("--limit", type=int, default=int(os.environ.get("MIMIR_RETENTION_LIMIT", "50")))
    extraction = sub.add_parser("extraction")
    extraction.add_argument("--actor", default=os.environ.get("MIMIR_EXTRACTION_ACTOR", "service:extraction_worker"))
    extraction.add_argument("--limit", type=int, default=int(os.environ.get("MIMIR_EXTRACTION_LIMIT", "20")))
    llm_ext = sub.add_parser("llm-extraction")
    llm_ext.add_argument("--actor", default=os.environ.get("MIMIR_LLM_EXTRACTION_ACTOR", "service:llm_extraction_worker"))
    llm_ext.add_argument("--limit", type=int, default=int(os.environ.get("MIMIR_LLM_EXTRACTION_LIMIT", "10")))
    llm_ext.add_argument("--salience-threshold", type=float, default=float(os.environ.get("MIMIR_LLM_SALIENCE_THRESHOLD", "0.3")))
    review = sub.add_parser("review-reminder")
    review.add_argument("--owner", default=os.environ.get("MIMIR_REVIEW_OWNER", ""))
    review.add_argument("--output", choices=["json", "feishu", "obsidian"], default="json")
    capture = sub.add_parser("capture-check")
    capture.add_argument("--watch", default=os.environ.get("MIMIR_CAPTURE_WATCH", ""),
                         help="connector=max_gap_hours,... (default: built-in watch list)")
    capture.add_argument("--output", choices=["json", "feishu"], default="json")
    report = sub.add_parser("daily-report")
    report.add_argument("--output", choices=["json", "feishu", "obsidian", "all"], default="json")
    report.add_argument("--obsidian-dir", default=os.environ.get("MIMIR_REPORT_OBSIDIAN_DIR", ""))
    deep = sub.add_parser("deep-reading")
    decay = sub.add_parser("decay-scan")
    decay.add_argument("--actor", default="service:decay_worker")
    trust = sub.add_parser("trust-update")
    trust.add_argument("--dry-run", action="store_true", default=False)
    deep.add_argument("--content", default="")
    deep.add_argument("--source", default="manual")
    deep.add_argument("--title", default="")
    collect = sub.add_parser("collect-all")
    collect.add_argument("--actor", default=os.environ.get("MIMIR_COLLECTOR_ACTOR", "service:collector_worker"))

    # ── v10 new commands ──────────────────────────────────────────────────
    gov = sub.add_parser("governance")
    gov.add_argument("--actor", default=os.environ.get("MIMIR_GOVERNANCE_ACTOR", "service:governance"))
    gov.add_argument("--dry-run", action="store_true", default=False)

    ft = sub.add_parser("fast-track")
    ft.add_argument("--actor", default=os.environ.get("MIMIR_GOVERNANCE_ACTOR", "service:governance"))

    consolidate = sub.add_parser("consolidate")
    consolidate.add_argument("--owner", default="mentor")

    opinion_writes = sub.add_parser("opinion-set")
    opinion_writes.add_argument("--fact-id", required=True)
    opinion_writes.add_argument("--topic", required=True)
    opinion_writes.add_argument("--stance", default="neutral", choices=["support", "oppose", "neutral"])
    opinion_writes.add_argument("--confidence", type=float, default=0.5)
    opinion_writes.add_argument("--owner", default="mentor")
    opinion_writes.add_argument("--evidence-id", default=None)

    # ── v12 new command: EvolveMem ───────────────────────────────────────
    evolve = sub.add_parser("evolve")
    evolve.add_argument("--actor", default=os.environ.get("MIMIR_EVOLVE_ACTOR", "service:evolve"))

    # ── v12 new command: Skill crystallization ──────────────────────────
    reg_agent = sub.add_parser("register-agent")
    reg_agent.add_argument("--agent-id", required=True)
    reg_agent.add_argument("--note", default="")
    reg_domain = sub.add_parser("register-domain")
    reg_domain.add_argument("--domain", required=True)
    reg_domain.add_argument("--note", default="")
    crystallize = sub.add_parser("crystallize")
    crystallize.add_argument("--window-days", type=int, default=7)
    crystallize.add_argument("--min-freq", type=int, default=3)
    crystallize.add_argument("--actor", default=os.environ.get("MIMIR_CRYSTALLIZE_ACTOR", "service:crystallize"))

    # ── ③-5 Reflect: LLM 跨事实提炼 → 走治理管线（默认关闭）────────────
    reflect = sub.add_parser("reflect")
    reflect.add_argument("--window-days", type=int, default=None)
    reflect.add_argument("--max-domains", type=int, default=None)
    reflect.add_argument("--actor", default=os.environ.get("MIMIR_REFLECT_ACTOR", "service:reflect"))

    # ── #30 principal lifecycle: mint / revoke an agent credential ─────
    mint = sub.add_parser("principal-mint")
    mint.add_argument("--principal-id", required=True)
    mint.add_argument("--scopes", default="read,write")
    mint.add_argument("--admin", action="store_true")
    mint.add_argument("--token-file", default="")
    revoke = sub.add_parser("principal-revoke")
    revoke.add_argument("--principal-id", required=True)
    revoke.add_argument("--token-file", default="")
    retire = sub.add_parser("retire-agent")
    retire.add_argument("--agent-id", required=True)

    # ── P0-1 fix: requeue stuck human_review candidates ────────────────
    requeue = sub.add_parser("review-requeue")
    requeue.add_argument("--actor", default=os.environ.get("MIMIR_REQUEUE_ACTOR", "service:maintenance"))
    requeue.add_argument("--dry-run", action="store_true")

    # 1.9.1 review backlog triage: list is read-only; apply is a dry run unless --execute
    add_review_backlog_parser(sub)
    add_source_purge_parser(sub)

    # ── loop closure: scheduled conflict detection ─────────────────────
    conflict = sub.add_parser("conflict-detect")
    conflict.add_argument("--threshold", type=float, default=0.6)
    conflict.add_argument("--actor", default=os.environ.get("MIMIR_CONFLICT_ACTOR", "service:conflict"))

    # ── issue #37: dead_letter has no supported recovery entry ─────────
    proj_reset = sub.add_parser(
        "projector-reset",
        help="revive a dead-lettered projector stream (--requeue-only keeps the checkpoint)",
    )
    proj_reset.add_argument("--name", required=True,
                            help="projector name: vector / fts / graph / core_memory")
    proj_reset.add_argument("--data-dir", default=os.environ.get("MIMIR_DATA_DIR", ""),
                            help="directory holding canonical.db (default: MIMIR_DATA_DIR)")
    proj_reset.add_argument("--requeue-only", action="store_true",
                            help="only revive dead-letter rows, do not rewind the checkpoint")

    # ── issue #97: one-shot registration of pre-1.10 bad payload_hash rows ──
    legacy_hash = sub.add_parser(
        "event-hash-register-legacy",
        help="register today's payload_hash mismatches as known legacy (dry run unless --execute)",
    )
    legacy_hash.add_argument("--data-dir", default=os.environ.get("MIMIR_DATA_DIR", ""),
                             help="directory holding canonical.db (default: MIMIR_DATA_DIR)")
    legacy_hash.add_argument("--execute", action="store_true",
                             help="write the registry; refused if one already exists")

    return parser


def _settle_purged_shell_runs(store) -> int:
    """把正文已被 retention 清空的 stored run 诚实清账（幂等，限 500/轮）。

    标 extracted + extraction_runs(error_code='content_purged')——账本
    可审计（谁清的、何时、多少条），积压水位回归真实。
    自带事务：调用方常见于 closing(connect) 只读块（closing 后无自动
    commit——P0-E 判例），写面必须自持。
    """
    with store.transaction() as connection:
        return _settle_purged_shell_runs_tx(connection)


def _settle_purged_shell_runs_tx(connection) -> int:
    rows = connection.execute(
        """SELECT r.run_id FROM ingestion_runs r
        JOIN conversation_sources s ON s.source_id = r.source_id
        WHERE r.status = 'stored'
          AND EXISTS (SELECT 1 FROM conversation_messages m2
                      WHERE m2.source_id = r.source_id
                        AND m2.content_redacted LIKE '%RETAINED CONTENT PURGED%')
        ORDER BY r.started_at LIMIT 500""").fetchall()
    settled = 0
    now = utc_now()
    for row in rows:
        run_id = row["run_id"]
        exists = connection.execute(
            "SELECT 1 FROM extraction_runs WHERE run_id=? AND error_code='content_purged'",
            (run_id,)).fetchone()
        if exists:
            connection.execute(
                "UPDATE ingestion_runs SET status='extracted' WHERE run_id=? AND status='stored'",
                (run_id,))
            settled += 1
            continue
        connection.execute(
            "INSERT INTO extraction_runs(extraction_id,run_id,extractor_principal,policy_version,"
            "status,candidate_count,started_at,completed_at,error_code) VALUES(?,?,?,?,?,?,?,?,?)",
            (new_id(), run_id, "service:retention", "v14.2.1-shell-settlement",
             "cancelled", 0, now, now, "content_purged"))
        connection.execute(
            "UPDATE ingestion_runs SET status='extracted' WHERE run_id=? AND status='stored'",
            (run_id,))
        settled += 1
    if settled:
        logger.info("settled %d purged shell runs (content_purged)", settled)
    return settled


def extract_once(store: CanonicalStore, actor_principal: str, *, limit: int = 20) -> dict:
    """Conservatively turn explicit preference/rule utterances into review-only Candidates."""
    if limit < 1 or limit > 200:
        raise ValueError("extraction limit must be between 1 and 200")
    with contextlib.closing(store.connect()) as connection:
        rows = [dict(row) for row in connection.execute(
            """SELECT r.run_id,r.source_id,s.owner_principal,m.message_id,m.content_redacted
            FROM ingestion_runs r
            JOIN conversation_sources s ON s.source_id=r.source_id
            JOIN conversation_messages m ON m.message_id=(
                SELECT m2.message_id FROM conversation_messages m2
                WHERE m2.source_id=s.source_id AND m2.role='user'
                  AND (m2.content_redacted LIKE '%我偏好%'
                    OR m2.content_redacted LIKE '%我希望%'
                    OR m2.content_redacted LIKE '%请记住%'
                    OR m2.content_redacted LIKE '%以后请%'
                    OR m2.content_redacted LIKE '%必须%'
                    OR m2.content_redacted LIKE '%不要%')
                ORDER BY m2.ordinal LIMIT 1
            )
            WHERE r.status='stored' AND s.source_category='conversation'
            ORDER BY r.started_at LIMIT ?""",
            (limit,),
        ).fetchall()]
    service = ExtractionService(store)
    created, skipped, failed = [], [], []
    markers = ("我偏好", "我希望", "请记住", "以后请", "必须", "不要")
    seen_runs: set[str] = set()
    for row in rows:
        run_id = row["run_id"]
        if run_id in seen_runs:
            continue
        seen_runs.add(run_id)
        content = str(row["content_redacted"] or "").strip()
        if not content or not any(marker in content for marker in markers):
            skipped.append(run_id)
            continue
        try:
            with contextlib.closing(store.connect()) as connection:
                duplicate = connection.execute(
                    """SELECT candidate_id FROM candidate_facts
                    WHERE proposed_owner_principal=? AND content=?
                      AND status NOT IN ('rejected') LIMIT 1""",
                    (row["owner_principal"], content),
                ).fetchone()
                fact_duplicate = connection.execute(
                    """SELECT fact_id FROM facts
                    WHERE owner_principal=? AND content=? AND status='active' LIMIT 1""",
                    (row["owner_principal"], content),
                ).fetchone()
            if duplicate or fact_duplicate:
                now = utc_now()
                with store.transaction() as connection:
                    connection.execute(
                        """INSERT INTO extraction_runs(
                            extraction_id,run_id,extractor_principal,policy_version,status,
                            candidate_count,started_at,completed_at,error_code
                        ) VALUES(?,?,?,?,?,?,?,?,?)""",
                        (new_id(), run_id, actor_principal,
                         "v8.1-explicit-preference-rules-1", "cancelled", 0,
                         now, now, "exact_duplicate"),
                    )
                    connection.execute(
                        "UPDATE ingestion_runs SET status='extracted' WHERE run_id=? AND status='stored'",
                        (run_id,),
                    )
                skipped.append({"run_id": run_id, "reason": "exact_duplicate"})
                continue
            result = service.extract_candidate(
                run_id=run_id,
                source_id=row["source_id"],
                actor_principal=actor_principal,
                content=content,
                summary=content[:200],
                owner_principal=row["owner_principal"],
                domain="personal",
                fact_type="user_pref",
                idempotency_key=f"auto-extract:{run_id}:{sha256_text(content)}",
                evidence=(EvidenceInput(
                    source_id=row["source_id"], message_id=row["message_id"],
                    quote_text=content, start_offset=0, end_offset=len(content),
                ),),
                policy_version="v8.1-explicit-preference-rules-1",
            )
            created.append(result["candidate"]["candidate_id"])
        except Exception as exc:
            failed.append({"run_id": run_id, "error": type(exc).__name__})
    return {"created": created, "skipped": skipped, "failed": failed, "count": len(created)}


# v14.2.1-1（2026-09-11 盘点）: 抽取源闸门可配置。
# 生产史：硬编码 conversation 使 rss(2461)+vault(478) 全量积压零消费——
# 但实测大部分正文已被 retention 清掉（壳 run），真可抽仅 ~586 条。
# 默认仍 conversation（生产行为不变）；扩册走
# MIMIR_EXTRACT_CATEGORIES="conversation,knowledge_doc"（逗号分隔）。
# 读取放 call time（非 import time）——unit 覆盖与热改配置都不用重启进程。
_DEFAULT_EXTRACT_CATEGORIES = ("conversation",)


def _extract_categories() -> tuple[str, ...]:
    raw = os.environ.get("MIMIR_EXTRACT_CATEGORIES", "").strip()
    if not raw:
        return _DEFAULT_EXTRACT_CATEGORIES
    return tuple(c.strip() for c in raw.split(",") if c.strip()) or _DEFAULT_EXTRACT_CATEGORIES


def _extract_source_quotas() -> dict[str, int]:
    """v14.2.1-2: per-connector daily extraction quotas (UTC day).

    User verdict 2026-09-11: vault 全量、rss 限 100/日（LLM 调用烧 cbcn
    倍率池，先吃高价值源）。0 = 不限。读 call time。
    MIMIR_EXTRACT_DAILY_QUOTA="rss:100" (逗号分隔 connector:quota 对)。
    """
    raw = os.environ.get("MIMIR_EXTRACT_DAILY_QUOTA", "").strip()
    quotas: dict[str, int] = {"rss": 100}  # 默认即用户拍板值
    if raw:
        quotas = {}
        for pair in raw.split(","):
            pair = pair.strip()
            if not pair:
                continue
            connector, _, q = pair.partition(":")
            try:
                quotas[connector.strip()] = max(0, int(q))
            except ValueError:
                continue
    return quotas


# 1.9.0 结晶前清洗（2026-11-24）：bridge 进程把路由元数据和系统指令原样包进
# user 消息（<bridge_context>/<bridge_instructions>/<interactive_cards>），当天
# 44 条候选里 7 条带着这些原文。抽取前整块剥掉；<user_input> 只保留其 text。
# 只清抽取上下文，conversation_messages 里的存证原文不动。
_BRIDGE_DROP_TAGS = ("bridge_context", "bridge_instructions", "interactive_cards",
                     "tool_call", "system-reminder")
_BRIDGE_TAG_ALT = "|".join(re.escape(t) for t in _BRIDGE_DROP_TAGS)
_BRIDGE_DROP_RE = re.compile(r"<(%s)>.*?</\1>" % _BRIDGE_TAG_ALT, re.DOTALL)
# 截断留下的未闭合块：从开标签剥到结尾
_BRIDGE_OPEN_RE = re.compile(r"<(?:%s)>.*\Z" % _BRIDGE_TAG_ALT, re.DOTALL)
_USER_INPUT_RE = re.compile(r"<user_input>(.*?)(?:</user_input>|\Z)", re.DOTALL)


def _unwrap_user_input(match: "re.Match[str]") -> str:
    inner = match.group(1).strip()
    try:
        obj = json.loads(inner)
    except ValueError:
        return inner
    if isinstance(obj, dict) and isinstance(obj.get("text"), str):
        return obj["text"]
    return inner


def strip_bridge_wrappers(text: str) -> str:
    """剥掉 bridge 注入的包装块，只留人说的话。无包装时原样返回。"""
    if not text or "<" not in text:
        return text or ""
    out = _BRIDGE_DROP_RE.sub("", text)
    out = _BRIDGE_OPEN_RE.sub("", out)
    out = _USER_INPUT_RE.sub(_unwrap_user_input, out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


#: 抽取上下文的字符上限（保留原 4000 护栏的同等量级）。
_EXTRACT_CONTEXT_MAX = 4000
_ROLE_LABEL = {"user": "[User]", "assistant": "[Assistant]"}


def build_extraction_context(messages: list[dict]) -> str:
    """把一段会话拼成**双向**抽取上下文（roadmap 修复，2026-10-23）。

    病根：此前查询写死 ``role='user'``，Assistant 给出的方案、工具推荐、
    架构建议**完全进不了抽取模型**——而这些恰恰是最该沉淀的知识。

    输出形如 ``[User]: ...\\n[Assistant]: ...``；角色标签不可省：模型必须
    分得清"用户诉求"与"助手建议"，否则会把推荐当成用户偏好。

    超长时保留 head 2000 + tail 2000（沿用 v14.2.1-3 的采样策略：
    vault 笔记类正文 10k+ 字符，只留头部会丢掉结论）。
    """
    parts: list[str] = []
    for m in messages or []:
        role = str(m.get("role") or "").strip().lower()
        text = strip_bridge_wrappers(str(m.get("content_redacted") or "").strip())
        if not text:
            continue
        label = _ROLE_LABEL.get(role, f"[{role or 'unknown'}]")
        parts.append(f"{label}: {text}")
    combined = "\n".join(parts)
    if len(combined) > _EXTRACT_CONTEXT_MAX:
        half = _EXTRACT_CONTEXT_MAX // 2
        combined = combined[:half] + "\n...\n" + combined[-half:]
    return combined


def resolve_fact_content(summary: str, context: str) -> str:
    """决定落成事实的正文——摘要丢了实体时回退到原文。

    为什么需要这一步：`extract_candidate` 此前只拿 ``summary`` 当正文。
    模型若把摘要写成"用户询问 NAS 视频压缩软件"，**Tdarr 这个实体就
    永远不会进事实**——即使上下文与提示词都已修好，入库的仍是不含
    实体的那句话。

    判据只做一件事：摘要明显比原文短、且原文里有一串**在摘要中不存在**
    的专名（ASCII 标识符，如 Tdarr / FFmpeg），则以原文为准。
    纯中文摘要不触发（无法可靠判定"专名"），避免无谓替换。
    """
    summary = (summary or "").strip()
    context = (context or "").strip()
    if not summary:
        return context
    if not context:
        return summary
    try:
        import re as _re
        # 只认"像专名"的标识符：首字母大写或带数字/连字符的 ASCII 词。
        # 全大写短词（NAS/CPU）常是领域缩写，模型摘要未必写，不算丢失。
        raw_idents = set(_re.findall(r"[A-Za-z][A-Za-z0-9_.+-]{2,}", context))
        idents = {
            t for t in raw_idents
            if not (t.isupper() and len(t) <= 5)
        }
        if idents:
            summary_low = summary.lower()
            lost = [t for t in idents if t.lower() not in summary_low]
            # 原文里有具体专名、摘要一个都没提 → 实体被摘要丢了，回退原文。
            # 摘要若已含任一专名（如提到 Tdarr 但没提 FFmpeg），尊重摘要。
            if lost and len(lost) == len(idents):
                return context
    except Exception:  # noqa: BLE001 - 判定失败退回原行为，不阻断抽取
        pass
    return summary


def llm_extract_once(store: CanonicalStore, actor_principal: str, *, limit: int = 10, salience_threshold: float = 0.3) -> dict:
    """LLM-powered extraction with higher recall than keyword rules."""
    if limit < 1 or limit > 50:
        raise ValueError("llm extraction limit must be between 1 and 50")
    from .schema import get_registered_agents as _registered_agents
    registered = _registered_agents()
    # 2026-11-24: 已上报过的停放 run（owner 未注册）不能占 LIMIT 名额——
    # 停放数 >= limit 时新对话会永远轮不到。SQL 侧排除，另行计数。
    reg_list = sorted(str(a).strip().lower() for a in registered) or ["\x00"]
    reg_ph = ",".join("?" for _ in reg_list)
    with contextlib.closing(store.connect()) as connection:
        categories = _extract_categories()
        cat_placeholders = ",".join("?" for _ in categories)
        quotas = _extract_source_quotas()
        rows = [dict(row) for row in connection.execute(
            f"""SELECT r.run_id, r.source_id, s.owner_principal, s.memory_mode,
                       s.connector_type
            FROM ingestion_runs r
            JOIN conversation_sources s ON s.source_id = r.source_id
            WHERE r.status = 'stored'
              AND s.source_category IN ({cat_placeholders})
              AND NOT EXISTS (SELECT 1 FROM conversation_messages m2
                              WHERE m2.source_id = r.source_id
                                AND m2.content_redacted LIKE '%RETAINED CONTENT PURGED%')
              AND (SELECT COUNT(*) FROM extraction_runs e
                   WHERE e.run_id = r.run_id
                     AND e.error_code = 'llm_unavailable'
                     AND e.started_at >= datetime('now', ?)) < ?
              AND (lower(trim(coalesce(s.owner_principal,''))) IN ({reg_ph})
                   OR NOT EXISTS (SELECT 1 FROM extraction_runs ep
                                  WHERE ep.run_id = r.run_id
                                    AND ep.error_code = 'unregistered_owner'))
            ORDER BY r.started_at LIMIT ?""",
            (*categories, f'-{LLM_BACKOFF_WINDOW_HOURS} hours',
             LLM_BACKOFF_HITS, *reg_list, limit),
        ).fetchall()]
        parked_counts = {str(p[0]): int(p[1]) for p in connection.execute(
            f"""SELECT lower(trim(coalesce(s.owner_principal,''))), COUNT(*)
            FROM ingestion_runs r
            JOIN conversation_sources s ON s.source_id = r.source_id
            WHERE r.status = 'stored'
              AND s.source_category IN ({cat_placeholders})
              AND lower(trim(coalesce(s.owner_principal,''))) NOT IN ({reg_ph})
              AND EXISTS (SELECT 1 FROM extraction_runs ep
                          WHERE ep.run_id = r.run_id
                            AND ep.error_code = 'unregistered_owner')
            GROUP BY 1""",
            (*categories, *reg_list),
        ).fetchall()}
        # v14.2.1-2 RSS 日配额（Python 面，简单可测）：按 connector 计数
        # 当日（UTC）已完成抽取次数，超配额的 connector 本轮跳过——
        # vault 全量、rss 默认 100/日（用户 09-11 拍板）。
        if quotas:
            used: dict[str, int] = {}
            for qrow in connection.execute(
                """SELECT s.connector_type AS ct, COUNT(*) AS n
                FROM extraction_runs e
                JOIN ingestion_runs i2 ON i2.run_id = e.run_id
                JOIN conversation_sources s ON s.source_id = i2.source_id
                WHERE e.started_at >= datetime('now', 'start of day')
                  AND e.status IN ('completed','cancelled')
                GROUP BY 1"""):
                used[str(qrow["ct"])] = int(qrow["n"])
            filtered = []
            for row in rows:
                ct = str(row.get("connector_type") or "")
                cap = quotas.get(ct, 0)
                if cap > 0 and used.get(ct, 0) >= cap:
                    continue
                if cap > 0:
                    used[ct] = used.get(ct, 0) + 1
                filtered.append(row)
            rows = filtered
        # v14.2.1-2 壳 run 诚实清账：正文被 retention 清掉的 stored run
        # 逐条标 extracted+content_purged——它们永远抽不出东西，挂着只
        # 会把积压水位虚胖 2300+，看板与 ops 全被误导。
        # 注意：本块是 closing(connect) 只读语义，settle 自带事务提交。
        _settle_purged_shell_runs(store)
    if not rows:
        return {"created": [], "skipped": [], "failed": [], "count": 0, "evaluator_mode": "no_data",
                "parked_unregistered_owner": parked_counts}

    evaluator = Evaluator()
    service = ExtractionService(store)
    created, skipped, failed = [], [], []
    llm_unavailable_count = 0
    seen_runs: set[str] = set()
    # 2026-11-24 owner guard: an owner missing from the roster makes
    # CreateFact.validated() raise for every keep-worthy conversation, so
    # retrying is pointless until someone registers it. Check before the LLM
    # call (saves tokens) and record ONE failed(unregistered_owner) per run so
    # the failure stays visible (exit 1, P1-11). Later rounds exclude the run
    # in the queue query above (so it cannot starve LIMIT) and only count it
    # in parked_unregistered_owner. The run stays 'stored': once the owner is
    # registered it is picked up again with no manual requeue.
    parked_unregistered: dict[str, int] = dict(parked_counts)

    for row in rows:
        run_id = row["run_id"]
        if run_id in seen_runs:
            continue
        seen_runs.add(run_id)

        owner = str(row.get("owner_principal") or "").strip().lower()
        if owner not in registered:
            with store.transaction() as connection:
                already = connection.execute(
                    "SELECT 1 FROM extraction_runs WHERE run_id=? AND error_code='unregistered_owner' LIMIT 1",
                    (run_id,),
                ).fetchone()
                if not already:
                    now = utc_now()
                    connection.execute(
                        "INSERT INTO extraction_runs(extraction_id,run_id,extractor_principal,policy_version,status,candidate_count,started_at,completed_at,error_code) VALUES(?,?,?,?,?,?,?,?,?)",
                        (new_id(), run_id, actor_principal, "owner-guard-v1", "failed", 0, now, now, "unregistered_owner"),
                    )
            if not already:
                logger.error(
                    "extract %s: owner_principal %r is not a registered agent — "
                    "register it (MIMIR_AGENTS or worker register-agent); run parked until then",
                    run_id, owner)
                failed.append({"run_id": run_id, "error": "unregistered_owner", "owner": owner})
            continue

        with contextlib.closing(store.connect()) as connection:
            messages = [dict(m) for m in connection.execute(
                "SELECT role, content_redacted FROM conversation_messages"
                " WHERE source_id=? AND role IN ('user','assistant')"
                " ORDER BY ordinal LIMIT 20",
                (row["source_id"],),
            ).fetchall()]

        # 双向对话：只拉 user 会把 Assistant 的方案/工具推荐全部丢掉
        # （2026-10-23 修复）。截断护栏在 build_extraction_context 内。
        combined = build_extraction_context(messages)
        if not combined:
            # mark extracted so empty sessions do not clog the queue forever
            with store.transaction() as connection:
                connection.execute(
                    "UPDATE ingestion_runs SET status='extracted' WHERE run_id=? AND status='stored'",
                    (run_id,),
                )
            skipped.append({"run_id": run_id, "reason": "no_user_content"})
            continue

        try:
            eval_result = evaluator.evaluate(combined)

            if getattr(eval_result, "llm_unavailable", False):
                # P48: LLM 不可用是基础设施故障，不是内容裁决。
                # failed(llm_unavailable) + ingestion 保持 stored，
                # 下轮（或退避后）重试；绝不冒充 discard 永久丢弃。
                now = utc_now()
                with store.transaction() as connection:
                    connection.execute(
                        "INSERT INTO extraction_runs(extraction_id,run_id,extractor_principal,policy_version,status,candidate_count,started_at,completed_at,error_code) VALUES(?,?,?,?,?,?,?,?,?)",
                        (new_id(), run_id, actor_principal, eval_result.policy_version, "failed", 0, now, now, "llm_unavailable"),
                    )
                llm_unavailable_count += 1
                continue

            decision = evaluator.decide(eval_result)

            if decision.action in ("discard", "reject"):
                now = utc_now()
                with store.transaction() as connection:
                    connection.execute(
                        "INSERT INTO extraction_runs(extraction_id,run_id,extractor_principal,policy_version,status,candidate_count,started_at,completed_at) VALUES(?,?,?,?,?,?,?,?)",
                        (new_id(), run_id, actor_principal, eval_result.policy_version, "cancelled", 0, now, now),
                    )
                    connection.execute(
                        "UPDATE ingestion_runs SET status='extracted' WHERE run_id=? AND status='stored'",
                        (run_id,),
                    )
                skipped.append({"run_id": run_id, "reason": decision.action, "salience": eval_result.salience})
                continue

            with contextlib.closing(store.connect()) as connection:
                dup = connection.execute(
                    "SELECT candidate_id FROM candidate_facts WHERE proposed_owner_principal=? AND content=? AND status NOT IN ('rejected') LIMIT 1",
                    (row["owner_principal"], eval_result.summary or combined[:200]),
                ).fetchone()
                fact_dup = connection.execute(
                    "SELECT fact_id FROM facts WHERE owner_principal=? AND content=? AND status='active' LIMIT 1",
                    (row["owner_principal"], eval_result.summary or combined[:200]),
                ).fetchone()
            if dup or fact_dup:
                now = utc_now()
                with store.transaction() as connection:
                    connection.execute(
                        "INSERT INTO extraction_runs(extraction_id,run_id,extractor_principal,policy_version,status,candidate_count,started_at,completed_at,error_code) VALUES(?,?,?,?,?,?,?,?,?)",
                        (new_id(), run_id, actor_principal, eval_result.policy_version, "cancelled", 0, now, now, "exact_duplicate"),
                    )
                    connection.execute(
                        "UPDATE ingestion_runs SET status='extracted' WHERE run_id=? AND status='stored'",
                        (run_id,),
                    )
                skipped.append({"run_id": run_id, "reason": "exact_duplicate"})
                continue

            # v14.2.1-3 闭集守卫：LLM 自由发挥的 domain/fact_type 落回
            # 合法默认而非让 CreateFact 校验炸整条 run（vault/rss 首批
            # 实测 10 条 ValidationError 的根因之一）。
            from .schema import DOMAINS as _DOMAINS, FACT_TYPES as _FACT_TYPES
            safe_domain = eval_result.domain if eval_result.domain in _DOMAINS else "personal"
            safe_fact_type = eval_result.fact_type if eval_result.fact_type in _FACT_TYPES else "reference"
            if safe_domain != eval_result.domain or safe_fact_type != eval_result.fact_type:
                logger.warning(
                    "extract %s: evaluator domain/fact_type out of closure"
                    " (%s/%s) — fell back to %s/%s",
                    run_id, eval_result.domain, eval_result.fact_type,
                    safe_domain, safe_fact_type)
            result = service.extract_candidate(
                run_id=run_id,
                source_id=row["source_id"],
                actor_principal=actor_principal,
                # 摘要丢掉实体（如 Tdarr）时回退到原文——否则抽取修好了，
                # 入库的仍是不含实体的那句摘要。
                content=resolve_fact_content(eval_result.summary, combined),
                summary=(eval_result.summary or combined[:200])[:200],
                owner_principal=row["owner_principal"],
                domain=safe_domain,
                fact_type=safe_fact_type,
                idempotency_key=f"llm-extract:{run_id}:{sha256_text(combined[:500])}",
                policy_version=eval_result.policy_version,
            )
            created.append({"candidate_id": result["candidate"]["candidate_id"], "salience": eval_result.salience, "risk": eval_result.risk})
        except Exception as exc:
            failed.append({"run_id": run_id, "error": type(exc).__name__, "detail": str(exc)[:200]})
    return {"created": created, "skipped": skipped, "failed": failed, "count": len(created),
            "evaluator_mode": "llm", "llm_unavailable": llm_unavailable_count,
            "parked_unregistered_owner": parked_unregistered}


def review_reminder(store: CanonicalStore, owner: str | None = None) -> dict:
    """Check for pending candidates and return summary for notification."""
    queue = ReviewQueue(store)
    summary = queue.summarize(owner=owner)
    # issue #13：老化分级。原输出只有一个 oldest_wait_hours 数字——生产上
    # 12 条积压 13 天没人动，正是因为"13 天"读起来和"13 小时"没差别。
    # 这里把分桶与"该管的那几条"一并吐出来，让告警自己说得清严重程度。
    aging = queue.backlog_aging(owner=owner)
    return {
        "total": summary.total,
        "by_risk": summary.by_risk,
        "by_domain": summary.by_domain,
        "oldest_wait_hours": summary.oldest_wait_hours,
        "has_pending": summary.total > 0,
        "aging": aging,
        "needs_attention": aging["needs_attention"],
        "parse_error_count": len(summary.parse_errors),
        "parse_errors": summary.parse_errors[:20],
        "items": [
            {
                "candidate_id": i.candidate_id,
                "summary": i.summary,
                "risk": i.risk,
                "domain": i.proposed_domain,
                "wait_hours": i.wait_hours,
                "status": i.status,
                "age_bucket": age_bucket(i.wait_hours),
            }
            for i in summary.items[:10]
        ],
    }


#: 1.9.0 捕获断流告警（2026-11-24）：这些 connector 超过阈值小时数没有新
#: source 即视为断流。Odin 用量低，阈值放宽。MIMIR_CAPTURE_WATCH 可整体覆盖。
CAPTURE_WATCH_DEFAULT = {"thor-bridge": 24.0, "odin-bridge": 72.0, "hermes-jarvis-profile": 24.0,
                         "brokkr-bridge": 72.0, "mirasim-x1e": 24.0}


def _parse_capture_watch(spec: str) -> dict[str, float]:
    watch: dict[str, float] = {}
    for item in (spec or "").split(","):
        name, sep, hours = item.strip().partition("=")
        if not name.strip():
            continue
        try:
            watch[name.strip()] = float(hours) if sep else 24.0
        except ValueError:
            raise SystemExit(f"capture-check: bad watch entry {item!r} (want connector=hours)") from None
    return watch


def capture_gap_check(store: CanonicalStore, watch: dict[str, float] | None = None,
                      now: "datetime | None" = None, output: str = "json") -> dict:
    """Flag watched connectors whose newest conversation_source is too old.

    Any stale connector -> status=error -> exit 1, so the systemd unit fails
    and the push wrapper sends the card. A connector never seen counts as stale.
    """
    from datetime import datetime as _dt, timezone as _tz
    watch = dict(watch or CAPTURE_WATCH_DEFAULT)
    now = now or _dt.now(_tz.utc)
    ph = ",".join("?" for _ in watch)
    with contextlib.closing(store.connect()) as connection:
        last = {str(r[0]): r[1] for r in connection.execute(
            f"SELECT connector_id, max(ingested_at) FROM conversation_sources"
            f" WHERE connector_id IN ({ph}) GROUP BY 1", tuple(watch)).fetchall()}
    connectors, stale = [], []
    for name, max_gap in sorted(watch.items()):
        raw = last.get(name)
        gap = None
        if raw:
            try:
                ts = _dt.fromisoformat(str(raw).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=_tz.utc)
                gap = round((now - ts).total_seconds() / 3600, 1)
            except ValueError:
                gap = None
        is_stale = gap is None or gap > max_gap
        entry = {"connector_id": name, "last_ingested_at": raw, "gap_hours": gap,
                 "max_gap_hours": max_gap, "stale": is_stale}
        connectors.append(entry)
        if is_stale:
            stale.append(entry)
    result = {"command": "capture-check", "checked_at": now.isoformat(),
              "status": "error" if stale else "ok", "stale": stale, "connectors": connectors}
    if output == "feishu" and stale:
        lines = [f"- **{e['connector_id']}**：" + (
            f"已 {e['gap_hours']} 小时没有新对话（阈值 {e['max_gap_hours']:g} 小时）"
            if e["gap_hours"] is not None else "从未收到对话") for e in stale]
        result["feishu_card"] = {"card": {
            "header": {"template": "red", "title": {"tag": "plain_text", "content": "Mímir 捕获断流"}},
            "elements": [{"tag": "markdown", "content": "\n".join(lines)
                          + "\n\n检查对应机器的 Claude Code hook / bridge 是否在跑。"}],
        }}
    return result


def daily_report(store: CanonicalStore, output: str = "json", obsidian_dir: str = "") -> dict:
    """Generate daily memory report."""
    gen = ReportGenerator(store)
    report = gen.generate()
    result = {
        "date": report.date,
        "ingestion": report.ingestion,
        "candidates": report.candidates,
        "reviews": report.reviews,
        "governance": report.governance,
        "system": report.system,
    }
    if output in ("feishu", "all"):
        result["feishu_card"] = gen.to_feishu_card(report)
    if output in ("obsidian", "all"):
        md = gen.to_obsidian(report)
        if obsidian_dir:
            path = Path(obsidian_dir) / f"mimir-daily-report-{report.date}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(md, encoding="utf-8")
            result["obsidian_path"] = str(path)
        result["obsidian_markdown"] = md
    return result


def _load_config_feeds(config_path: str | Path | None = None) -> list[dict]:
    """Load RSS feeds from the explicitly configured Mímir config file."""
    config_path = Path(config_path) if config_path else MimirPaths.from_env().config_file
    if not config_path.exists():
        return []
    try:
        import yaml
        with open(config_path) as f:
            config = yaml.safe_load(f)
        return config.get("collector", {}).get("rss_feeds", [])
    except Exception as exc:
        logger.warning("mimir_config.yaml unreadable at %s: %s", config_path, exc)
        return []


#: Source types the unified ingestion pipeline can dispatch to.
SOURCE_TYPES = ("rss", "web", "vault")


def load_source_registry(config_path: str | Path | None = None) -> list[dict]:
    """Load the unified source registry from mimir_config.yaml.

    Reads ``collector.sources`` (list of {name, type, ...params}). When
    the config file or the section is missing, returns an empty list —
    the caller (collect_all) then falls back to legacy RSS-only
    behavior, so existing deployments keep working unchanged.

    Raises ValueError when a source declares an unknown ``type``: a
    silently-skipped source would look like a working pipeline.
    """
    config_path = Path(config_path) if config_path else MimirPaths.from_env().config_file
    if not config_path.exists():
        return []
    try:
        import yaml

        with open(config_path) as f:
            config = yaml.safe_load(f) or {}
    except Exception as exc:
        logger.warning("mimir_config.yaml unreadable at %s: %s", config_path, exc)
        return []
    sources = (config.get("collector", {}) or {}).get("sources", [])
    if not isinstance(sources, list):
        return []
    for source in sources:
        source_type = source.get("type")
        if source_type not in SOURCE_TYPES:
            raise ValueError(
                f"collector source '{source.get('name', '?')}' has unknown type "
                f"'{source_type}' (known: {', '.join(SOURCE_TYPES)})"
            )
    return sources


def _ingest_collect_result(
    learning: LearningService,
    items: list[dict],
    connector_type: str,
    actor_principal: str,
    key_fn,
) -> tuple[int, list[str]]:
    """Feed collected items through the learning pipeline.

    ``key_fn(item)`` builds the per-item idempotency key: RSS results
    carry many items and must dedupe per item (not per feed), web/vault
    carry one payload per result.
    """
    ingested = 0
    errors: list[str] = []
    for item in items:
        content = item.get("content", "")
        if not content:
            continue
        env = ConversationEnvelope(
            connector_type=connector_type,
            connector_id=f"{connector_type}-collector",
            session_id=None,
            owner_principal="mentor",
            memory_mode="observe",
            retention_class="standard",
            messages=(ConversationMessage(role="user", content=content),),
            source_uri=item.get("url", ""),
            title=item.get("title", ""),
            idempotency_key=key_fn(item),
        )
        try:
            learning.ingest_conversation(env, actor_principal)
            ingested += 1
        except Exception as e:
            errors.append(f"ingest:{(item.get('title') or '?')[:30]}:{type(e).__name__}")
    return ingested, errors


def collect_all(
    store: CanonicalStore,
    actor_principal: str,
    *,
    config_path: str | Path | None = None,
    vault_root: Path | None = None,
) -> dict:
    """Run all enabled collectors across every registered source type.

    v12.1.0: dispatches over the config-driven source registry (rss /
    web / vault). With no registry the legacy RSS-only path runs, so
    existing deployments are unaffected until they opt in.
    """
    from .schema import RETENTION_CLASSES, MEMORY_MODES  # noqa: F401  (kept for callers)

    learning = LearningService(store)
    results: dict[str, list] = {"rss": [], "web": [], "vault": [], "errors": []}

    registry = load_source_registry(config_path)

    if not registry:
        # Legacy fallback: one implicit RSS source over all config feeds.
        registry = [{"name": "rss-default", "type": "rss", "feeds": None}]

    for source in registry:
        source_name = source.get("name", "unnamed")
        source_type = source.get("type")
        try:
            if source_type == "rss":
                feeds = source.get("feeds")
                if feeds is None:
                    feeds = _load_config_feeds(config_path)
                collector = RSSCollector(feeds=feeds)
                for r in collector.collect():
                    items = collector.get_items(r)
                    ingested, errors = _ingest_collect_result(
                        learning, items, "rss", actor_principal,
                        key_fn=lambda item: f"rss:{sha256_text(item.get('url') or item.get('title', ''))}",
                    )
                    results["rss"].append({
                        "source": source_name,
                        "title": r.title,
                        "url": r.url,
                        "items": r.items_collected,
                        "ingested": ingested,
                        "errors": errors,
                    })
            elif source_type == "web":
                from .collectors import WebCollector

                url = source.get("url", "")
                if not url:
                    raise ValueError(f"web source '{source_name}' has no url")
                collector = WebCollector()
                r = collector.collect_url(url, category=source.get("category", "knowledge"))
                if r.errors:
                    # collect_url swallows fetch errors into r.errors —
                    # surface them so the source lands in results["errors"]
                    # and the pipeline keeps running the other sources.
                    raise ValueError(f"{url} -> {r.errors[0]}")
                items = [{"title": r.title, "url": r.url, "content": r.content}]
                # Key over url+content: a page whose content changed
                # ingests as a new version instead of tripping the
                # "idempotency key reused with different content" guard.
                ingested, errors = _ingest_collect_result(
                    learning, items, "web", actor_principal,
                    key_fn=lambda item, url=url: f"web:{sha256_text(url)}:{sha256_text(item.get('content', ''))}",
                )
                results["web"].append({
                    "source": source_name,
                    "title": r.title,
                    "url": r.url,
                    "items": r.items_collected,
                    "ingested": ingested,
                    "errors": errors,
                })
            elif source_type == "vault":
                from .collectors import VaultCollector

                root = source.get("vault_root") or vault_root
                # Per-source exclude_dirs merge over the built-in
                # defaults (.obsidian/.git/.trash/.smart-env) — a vault
                # with a plaintext-credentials directory must be able to
                # keep it out of the harvest from config alone.
                from .collectors.vault import DEFAULT_EXCLUDE_DIRS
                exclude = frozenset(source.get("exclude_dirs") or ())
                collector = VaultCollector(
                    vault_root=root,
                    exclude_dirs=DEFAULT_EXCLUDE_DIRS | exclude,
                )
                # Dual routing (v12.2, #41-A): knowledge_doc notes feed
                # the wiki knowledge layer (KnowledgeService.create_item
                # via the SourceRouter knowledge_doc->wiki route) AND keep
                # their conversation-side archival row. Before this the
                # 413 harvested notes were stored but invisible to every
                # retrieval surface — /v8/query serves facts, the wiki
                # search serves knowledge_items, and nothing fed the
                # latter.
                from .knowledge import CreateKnowledgeItem, KnowledgeService
                from .schema import get_registered_domains

                knowledge = KnowledgeService(store)
                wiki_ingested = 0
                for r in collector.collect():
                    key = collector.idempotency_key(r.source_id)
                    items = [{"title": r.title, "url": "", "content": r.content}]
                    ingested, errors = _ingest_collect_result(
                        learning, items, "vault", actor_principal,
                        key_fn=lambda item, k=key: k,
                    )
                    wiki_errors = []
                    if r.content.strip():
                        try:
                            result = knowledge.create_item(
                                CreateKnowledgeItem(
                                    connector_type="vault",
                                    layer="wiki",
                                    title=r.title,
                                    content=r.content,
                                    owner_principal="mentor",
                                    domain=(
                                        source.get("domain")
                                        if source.get("domain") in get_registered_domains()
                                        else "knowledge"
                                    ),
                                    source_hash=sha256_text(key),
                                    idempotency_key=f"{key}:wiki",
                                    source_uri=r.source_id,
                                    stable_path=r.source_id,
                                ),
                                # The collector is a trusted service process acting
                                # for the knowledge owner, exactly like the CDC
                                # worker writing conversations on behalf of agents —
                                # not a user-level principal. status stays "review",
                                # so activation still requires governance.
                                actor_principal,
                                is_admin=True,
                            )
                            if not result.get("idempotent_replay") and not result.get("content_deduplicated"):
                                wiki_ingested += 1
                        except Exception as e:
                            wiki_errors = [f"wiki:{type(e).__name__}"]
                    results["vault"].append({
                        "source": source_name,
                        "title": r.title,
                        "path": r.source_id,
                        "items": r.items_collected,
                        "ingested": ingested,
                        "wiki_ingested": wiki_ingested,
                        "errors": errors + wiki_errors,
                    })
        except Exception as e:
            results["errors"].append(f"{source_name}: {type(e).__name__}: {e}")

    return results


def decay_scan(store: CanonicalStore, actor_principal: str = "service:decay_worker") -> dict:
    """Scan active facts and mark decayed ones based on half-life and valid_to."""
    from .schema import DECAY_TIER_MAP, DECAY_HALF_LIFE
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    marked = 0
    skipped = 0
    errors = []
    with contextlib.closing(store.connect()) as connection:
        rows = connection.execute(
            "SELECT fact_id, fact_type, decay_tier, valid_to, updated_at, content_hash,"
            " current_version FROM facts WHERE status='active'"
        ).fetchall()
    for row in rows:
        try:
            fact_id = row["fact_id"]
            fact_type = row["fact_type"]
            decay_tier = row["decay_tier"] or DECAY_TIER_MAP.get(fact_type, "L4_temporary")
            decay_half_life = DECAY_HALF_LIFE.get(decay_tier, 30)
            if decay_half_life is None:
                skipped += 1
                continue
            updated_str = row["updated_at"]
            if not updated_str:
                skipped += 1
                continue
            try:
                updated = datetime.fromisoformat(updated_str)
                if updated.tzinfo is None:
                    updated = updated.replace(tzinfo=timezone.utc)
            except Exception:
                skipped += 1
                continue
            elapsed_days = (now - updated).days
            if elapsed_days < decay_half_life * 3:
                skipped += 1
                continue
            with store.transaction() as connection:
                connection.execute(
                    "UPDATE facts SET decayed_at=?, status='archived' WHERE fact_id=? AND status='active'",
                    (now.isoformat(), fact_id),
                )
                from .store import new_id, sha256_text, canonical_json
                # payload_hash must be computed over the exact bytes stored in
                # payload_json. Build the payload once via canonical_json (as the
                # rest of the event pipeline does) and hash that same string, so
                # integrity re-verification of fact.decayed events succeeds.
                payload_json = canonical_json({"decay_tier": decay_tier, "elapsed_days": elapsed_days})
                # request_id / correlation_id are NOT NULL with no default: omitting
                # them raised IntegrityError on every decayed fact. Share one id,
                # matching how create_fact() defaults correlation_id to request_id.
                event_request_id = new_id()
                connection.execute(
                    "INSERT INTO memory_events(event_id,aggregate_type,aggregate_id,"
                    "aggregate_version,event_type,actor_principal,request_id,correlation_id,"
                    "occurred_at,payload_json,payload_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (new_id(), "fact", fact_id, row["current_version"], "fact.decayed",
                     actor_principal, event_request_id, event_request_id, now.isoformat(),
                     payload_json, sha256_text(payload_json)),
                )
            marked += 1
        except Exception as e:
            # sqlite3.Row has no .get(); the old handler crashed with
            # AttributeError and masked the original failure.
            errors.append({"fact_id": row["fact_id"], "error": type(e).__name__})
    return {"marked": marked, "skipped": skipped, "errors": errors, "total_processed": marked + skipped + len(errors)}


def review_requeue(store: CanonicalStore, actor_principal: str, *, dry_run: bool = False,
                   only_unassessed: bool = False, max_failed_24h: int = 3) -> dict:
    """P0-1 fix: requeue stuck human_review candidates back to review_required.

    governance routes candidates into human_review, but no consumer accepts that
    status (review_candidate / run_governance_once only read review_required),
    so they deadlock. This puts them back into the pipeline so governance
    re-evaluates: noise/duplicates get auto-rejected, low-risk value goes
    provisional -> fast_track, only genuinely ambiguous ones return to
    human_review.

    NOTE (2026-10-21, issue #13): this docstring used to claim human_review was
    "now consumable via the review endpoint". That was **not true** — ReviewQueue
    only read review_required, so human_review items were invisible to humans
    (production: 12 stuck, oldest 13 days). ReviewQueue now includes
    human_review, so a human *can* see and act on them. Requeueing is therefore
    optional recovery, not the only path out.

    Every change writes a candidate.requeued memory event (event-sourcing rule:
    never silently UPDATE history).
    """
    sql = "SELECT candidate_id FROM candidate_facts WHERE status='human_review'"
    params: tuple = ()
    if only_unassessed:
        # P0-2 loop closure: only retry candidates that never got a successful
        # governance assessment (e.g. LLM unreachable under the old AF_UNIX-only
        # sandbox). Candidates with a successful assessment are genuinely waiting
        # for a human and must not bounce.
        #
        # P47 cap (audit 2026-09-07 P0-1): while the router was down this loop
        # bounced 18 candidates every 15 minutes for six days (7836 requeue
        # events, 8045 failed assessments). A candidate that already failed
        # ``max_failed_24h`` LLM assessments in the last 24h stays in
        # human_review — a human can still act — instead of burning three
        # tables per cycle. It becomes eligible again once the window rolls.
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        sql += (" AND NOT EXISTS (SELECT 1 FROM candidate_review_assessments a"
                " WHERE a.candidate_id=candidate_facts.candidate_id AND a.success=1)"
                " AND (SELECT COUNT(*) FROM candidate_review_assessments f"
                " WHERE f.candidate_id=candidate_facts.candidate_id AND f.success=0"
                " AND f.created_at >= ?) < ?")
        params = (cutoff, max_failed_24h)
    sql += " ORDER BY created_at"
    with contextlib.closing(store.connect()) as connection:
        rows = [dict(r) for r in connection.execute(sql, params).fetchall()]
    if dry_run:
        return {"command": "review-requeue", "dry_run": True, "requeued": 0, "pending": len(rows)}
    requeued = 0
    for row in rows:
        candidate_id = row["candidate_id"]
        now = utc_now()
        event_id = new_id()
        payload = {
            "candidate_id": candidate_id,
            "from_status": "human_review",
            "to_status": "review_required",
            "reason": "P0-1 state-machine gap: human_review had no consumer; requeue for governance re-evaluation",
        }
        payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        with store.transaction() as connection:
            current = connection.execute(
                "SELECT status FROM candidate_facts WHERE candidate_id=?", (candidate_id,)
            ).fetchone()
            if not current or current["status"] != "human_review":
                continue  # status changed between scan and update; skip
            connection.execute(
                """INSERT INTO memory_events(
                    event_id, aggregate_type, aggregate_id, aggregate_version,
                    event_type, actor_principal, request_id, correlation_id,
                    occurred_at, payload_json, payload_hash, idempotency_key
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (event_id, "candidate", candidate_id, 2, "candidate.requeued", actor_principal,
                 event_id, event_id, now, payload_json, sha256_text(payload_json),
                 f"requeue-{event_id}"),
            )
            connection.execute(
                "UPDATE candidate_facts SET status='review_required', updated_at=? WHERE candidate_id=?",
                (now, candidate_id),
            )
        requeued += 1
    return {"command": "review-requeue", "dry_run": False, "requeued": requeued, "pending": len(rows)}


def _exit_code(result) -> int:
    """Map a worker result to a process exit code.

    audit 2026-09-07 P1-11: ``main()`` returned 0 unconditionally, so systemd
    timers stayed green through source errors, failed extractions and six days
    of governance LLM failures. Any recorded error now exits 1.
    """
    if not isinstance(result, dict):
        return 0
    if result.get("errors") or result.get("failed"):
        return 1
    for entry in result.get("fast_track_errors") or []:
        if entry.get("error") != "confidence below threshold":
            return 1
    if result.get("llm_failures"):
        return 1
    if result.get("status") == "error":
        return 1
    return 0


# Commands that must never fall back to the default ~/.hermes/mimir/data: the
# fallback is a stale pre-v9 database, so a review run there reports "0 items"
# instead of failing (measured 2026-12-01: 0 shown, 244 in production).
EXPLICIT_DATA_DIR_COMMANDS = frozenset({"review-backlog"})


def _require_explicit_data_dir(command: str) -> None:
    data_dir = (os.environ.get("MIMIR_DATA_DIR", "").strip()
                or os.environ.get("MIMIR_V8_DATA_DIR", "").strip())
    if not data_dir:
        raise SystemExit(
            f"{command} requires MIMIR_DATA_DIR (the data dir of mimir.service); "
            "refusing to fall back to ~/.hermes/mimir/data. "
            "Use scripts/review_backlog.sh to run it against production"
        )
    if not (Path(data_dir) / "canonical.db").is_file():
        raise SystemExit(f"{command}: no canonical.db under MIMIR_DATA_DIR={data_dir}; "
                         "refusing to create an empty database")


def _register_legacy_event_hashes(args) -> int:
    """#97 maintenance command. Runs before main() opens the default store, so
    it only ever touches the database named by --data-dir."""
    from .operations import OperationsError, register_legacy_event_hashes
    if not args.data_dir:
        raise SystemExit("--data-dir or MIMIR_DATA_DIR is required")
    try:
        report = register_legacy_event_hashes(Path(args.data_dir) / "canonical.db",
                                              execute=args.execute)
    except OperationsError as exc:
        raise SystemExit(str(exc)) from exc
    result = {"status": "ok", "count": len(report["event_ids"]), **report}
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "event-hash-register-legacy":
        return _register_legacy_event_hashes(args)
    if args.command in EXPLICIT_DATA_DIR_COMMANDS:
        _require_explicit_data_dir(args.command)
    production = os.environ.get("MIMIR_ENV", "").strip().lower() == "production"
    paths = MimirPaths.from_env(production=production)
    from .config import load_federation_registry
    load_federation_registry(paths.config_file)
    store = CanonicalStore(paths.data_dir / "canonical.db")
    if args.command == "hermes-cdc":
        state_db = args.state_db or (
            str(paths.connector_hermes_state_db) if paths.connector_hermes_state_db else ""
        )
        if not state_db:
            raise SystemExit(
                "MIMIR_HERMES_STATE_DB, MIMIR_CONNECTOR_HERMES_STATE_DB, or --state-db is required"
            )
        result = HermesStateCDC(
            store, LearningService(store), state_db,
            connector_id=args.connector_id, owner_principal=args.owner,
        ).collect_once(actor_principal=args.actor, limit=args.limit)
    elif args.command == "retention":
        result = RetentionService(store).execute_due(args.actor, limit=args.limit)
    elif args.command == "extraction":
        result = extract_once(store, args.actor, limit=args.limit)
    elif args.command == "llm-extraction":
        result = llm_extract_once(store, args.actor, limit=args.limit, salience_threshold=args.salience_threshold)
    elif args.command == "review-reminder":
        result = review_reminder(store, owner=args.owner)
    elif args.command == "capture-check":
        result = capture_gap_check(store, _parse_capture_watch(args.watch) or None, output=args.output)
    elif args.command == "daily-report":
        result = daily_report(store, output=args.output, obsidian_dir=args.obsidian_dir)
    elif args.command == "decay-scan":
        result = decay_scan(store, actor_principal=args.actor)
    elif args.command == "trust-update":
        manager = TrustManager(store)
        result = manager.update_from_signals(dry_run=args.dry_run)
    elif args.command == "deep-reading":
        reader = DeepReader(store)
        result = reader.read(args.content, source=args.source, title=args.title)
    elif args.command == "collect-all":
        result = collect_all(store, args.actor)
    elif args.command == "governance":
        from .candidates import CandidateService
        svc = CandidateService(store)
        # P0-2 loop closure: retry unassessed human_review candidates, evaluate
        # the review_required queue, then auto-commit low-risk provisional ones.
        requeue_result = review_requeue(
            store, actor_principal=args.actor, dry_run=args.dry_run, only_unassessed=True
        )
        result = run_governance_once(store, svc, dry_run=args.dry_run, actor=args.actor)
        result["requeued_unassessed"] = requeue_result.get("requeued", 0)
        # audit 2026-09-07 P0-1: surface LLM outages as a counted failure so the
        # unit exits non-zero and health checks can see it (journal used to be silent).
        result["llm_failures"] = sum(
            1 for entry in result.get("results", [])
            if not entry["assessment"]["success"] and str(entry["decision"]["reason"]).startswith("LLM")
        )
        if not args.dry_run:
            ft = fast_track_commit_all(store, svc, actor=args.actor)
            result["fast_track_committed"] = ft.get("committed", 0)
            if ft.get("errors"):
                result["fast_track_errors"] = ft["errors"]
            if ft.get("skipped_below_threshold"):
                result["fast_track_skipped"] = ft["skipped_below_threshold"]
            if ft.get("duplicate_blocked"):
                # 设计内去向（已转 human_review），只留痕，不触发 exit 1。
                result["fast_track_duplicate_blocked"] = ft["duplicate_blocked"]
    elif args.command == "conflict-detect":
        from .conflict import ConflictService
        result = ConflictService(store).detect(threshold=args.threshold, actor_principal=args.actor)
    elif args.command == "fast-track":
        from .candidates import CandidateService
        svc = CandidateService(store)
        result = fast_track_commit_all(store, svc, actor=args.actor)
    elif args.command == "consolidate":
        from .opinion import OpinionService
        result = OpinionService(store).consolidate_observations()
    elif args.command == "opinion-set":
        from .opinion import OpinionService
        result = OpinionService(store).set_opinion(
            fact_id=args.fact_id, topic=args.topic, stance=args.stance,
            confidence=args.confidence, owner_principal=args.owner,
        )
    elif args.command == "evolve":
        result = EvolveMemService(store).evolve(actor_principal=args.actor)
    elif args.command == "principal-mint":
        from .auth import mint_principal
        token_file = args.token_file or str(paths.secrets_dir / "api_tokens.json")
        token, record = mint_principal(
            token_file,
            principal_id=args.principal_id,
            scopes=[s.strip() for s in args.scopes.split(",") if s.strip()],
            admin=args.admin,
        )
        result = {"status": "ok", "principal": record, "token": token,
                  "token_file": token_file}
    elif args.command == "principal-revoke":
        from .auth import revoke_principal
        token_file = args.token_file or str(paths.secrets_dir / "api_tokens.json")
        result = {
            "status": "ok",
            **revoke_principal(token_file, principal_id=args.principal_id),
        }
    elif args.command == "retire-agent":
        from .schema import retire_agent
        retire_agent(args.agent_id)
        result = {"status": "ok", "retired": args.agent_id}
    elif args.command == "register-agent":
        from .schema import register_agent, get_registered_agents
        register_agent(args.agent_id)
        result = {"status": "ok", "registered": args.agent_id,
                  "known_agents": sorted(get_registered_agents())}
    elif args.command == "projector-reset":
        from .operations import requeue_dead_letters, reset_projector_stream
        if not args.data_dir:
            raise SystemExit("--data-dir or MIMIR_DATA_DIR is required")
        target = CanonicalStore(Path(args.data_dir) / "canonical.db")
        if args.requeue_only:
            result = requeue_dead_letters(target, args.name)
        else:
            result = reset_projector_stream(target, args.name)
        result["status"] = "ok"
    elif args.command == "register-domain":
        from .schema import register_domain, get_registered_domains
        register_domain(args.domain)
        result = {"status": "ok", "registered": args.domain,
                  "known_domains": sorted(get_registered_domains())}
    elif args.command == "crystallize":
        from .crystallize import CrystalService
        result = CrystalService(store).scan(
            window_days=args.window_days, min_freq=args.min_freq,
            actor_principal=args.actor,
        )
    elif args.command == "review-requeue":
        result = review_requeue(store, args.actor, dry_run=args.dry_run)
    elif args.command == "review-backlog":
        from .review_backlog import run_review_backlog
        return run_review_backlog(store, args)
    elif args.command == "source-purge":
        from .source_purge import run_source_purge
        return run_source_purge(store, args)
    elif args.command == "reflect":
        # ③-5 默认关闭：未显式设 MIMIR_REFLECT_ENABLED=1 时直接空转，
        # 绝不因为「装了定时器」就开始烧 LLM 调用。
        if os.environ.get("MIMIR_REFLECT_ENABLED", "0") != "1":
            result = {"skipped": True, "reason": "reflect disabled (set MIMIR_REFLECT_ENABLED=1)"}
        else:
            from .reflect import ReflectionService
            result = ReflectionService(store).scan(
                window_days=args.window_days, max_domains=args.max_domains,
                actor_principal=args.actor,
            )
    else:
        result = extract_once(store, args.actor, limit=20)
    print(json.dumps(result, ensure_ascii=False, default=str))
    return _exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())


