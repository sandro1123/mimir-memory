"""EvolveMem — search retrieval self-evolution for Mímir v12.

Borrowed from aiduMEI's EvolveMem feedback loop:
- users submit useful / useless / correction signals on search results
- a background worker aggregates 7-day quality metrics and nudges confidence
- all adjustments go through opinions (evolve_confidence) + audit events, never
  overwrite history.

Design principle: every confidence adjustment writes a new memory_event so the
evolution is auditable and reversible.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from .store import CanonicalStore, new_id, sha256_text, utc_now


V15_ADDITIVE_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS search_feedback (
        feedback_id TEXT PRIMARY KEY,
        query_text TEXT NOT NULL,
        fact_id TEXT NOT NULL,
        signal TEXT NOT NULL CHECK (signal IN ('useful', 'useless', 'correction')),
        user_principal TEXT NOT NULL,
        created_at TEXT NOT NULL
    ) STRICT""",
    """CREATE INDEX IF NOT EXISTS idx_search_feedback_fact
       ON search_feedback(fact_id)""",
    """CREATE INDEX IF NOT EXISTS idx_search_feedback_created
       ON search_feedback(created_at)""",
    """CREATE TABLE IF NOT EXISTS quality_metrics (
        metric_id TEXT PRIMARY KEY,
        date TEXT NOT NULL,
        query_count INTEGER NOT NULL DEFAULT 0,
        hit_count INTEGER NOT NULL DEFAULT 0,
        avg_score REAL NOT NULL DEFAULT 0,
        zero_hit_count INTEGER NOT NULL DEFAULT 0,
        useful_signals INTEGER NOT NULL DEFAULT 0,
        useless_signals INTEGER NOT NULL DEFAULT 0,
        evolved_at TEXT NOT NULL
    ) STRICT""",
    """CREATE INDEX IF NOT EXISTS idx_quality_metrics_date
       ON quality_metrics(date)""",
)


# How much confidence moves per aggregate signal (matches OPINION_CONFIDENCE_DELTA).
CONFIDENCE_DELTA = 0.05
# Evolve scan window (days).
EVOLVE_WINDOW_DAYS = 7
# Minimum signals before an evolution cycle adjusts anything.
MIN_SIGNALS_PER_FACT = 5
# Useful-ratio thresholds (useful / (useful + useless)) required to move confidence.
USEFUL_RATIO_UP = 0.6
USEFUL_RATIO_DOWN = 0.4


def _window_start() -> str:
    """ISO cutoff in utc_now()'s format, so string comparison is ordering."""
    return (datetime.now(timezone.utc) - timedelta(days=EVOLVE_WINDOW_DAYS)).isoformat()


def _query_stats(connection, since: str) -> dict:
    """Measured retrieval stats from audit_log action='query' inside the window.

    Rows written before 1.9.5 have no "candidates" key and logged hits=0 for
    every query, so they are counted but kept out of the hit statistics.
    """
    query_count = unmeasured = hit_count = zero_hit = total_hits = 0
    for (detail_json,) in connection.execute(
        "SELECT detail_json FROM audit_log WHERE action='query' AND occurred_at >= ?",
        (since,),
    ):
        query_count += 1
        try:
            detail = json.loads(detail_json)
        except (TypeError, ValueError):
            detail = {}
        if not isinstance(detail, dict) or "candidates" not in detail:
            unmeasured += 1
            continue
        hits = int(detail.get("hits") or 0)
        total_hits += hits
        if hits:
            hit_count += 1
        else:
            zero_hit += 1
    measured = query_count - unmeasured
    return {
        "query_count": query_count,
        "unmeasured_query_count": unmeasured,
        "hit_count": hit_count,
        "zero_hit_count": zero_hit,
        "avg_hits": total_hits / measured if measured else None,
    }


def _cycle(row) -> dict:
    """A quality_metrics row; avg_hits is None when the cycle measured nothing."""
    cycle = dict(row)
    if not (cycle["hit_count"] or 0) + (cycle["zero_hit_count"] or 0):
        cycle["avg_hits"] = None
    return cycle


class EvolveMemService:
    def __init__(self, store: CanonicalStore):
        self.store = store

    def submit_feedback(self, query_text: str, fact_id: str, signal: str,
                        user_principal: str = "mentor",
                        actor_principal: str = "service:evolve") -> dict:
        if signal not in ("useful", "useless", "correction"):
            raise ValueError("signal must be useful|useless|correction")
        now = utc_now()
        feedback_id = new_id()
        with self.store.transaction() as connection:
            connection.execute(
                """INSERT INTO search_feedback(
                    feedback_id, query_text, fact_id, signal, user_principal, created_at
                ) VALUES(?,?,?,?,?,?)""",
                (feedback_id, query_text, fact_id, signal, user_principal, now),
            )
            # 1.8.0 heat: wire feedback into usage/spacing state (previously write-only).
            useful_inc = 1 if signal == "useful" else 0
            row = connection.execute(
                "SELECT last_recalled_at FROM facts WHERE fact_id=?",
                (fact_id,),
            ).fetchone()
            last_recalled = row[0] if row else None
            spaced = 0
            if last_recalled:
                try:
                    lr = datetime.fromisoformat(last_recalled)
                    if lr.tzinfo is None:
                        lr = lr.replace(tzinfo=timezone.utc)
                    gap_days = (datetime.fromisoformat(now) - lr).total_seconds() / 86400.0
                    if gap_days >= 1.0:
                        spaced = 1
                except Exception:
                    spaced = 0
            if signal == "useless":
                # Issue #66: "not useful" is not a recall. Counting it raised
                # heat, so bad results ranked higher. Logged only.
                pass
            elif spaced:
                connection.execute(
                    """UPDATE facts
                       SET recall_count = COALESCE(recall_count, 0) + 1,
                           useful_count = COALESCE(useful_count, 0) + ?,
                           last_recalled_at = ?,
                           last_spaced_at = ?
                       WHERE fact_id = ?""",
                    (useful_inc, now, now, fact_id),
                )
            else:
                connection.execute(
                    """UPDATE facts
                       SET recall_count = COALESCE(recall_count, 0) + 1,
                           useful_count = COALESCE(useful_count, 0) + ?,
                           last_recalled_at = ?
                       WHERE fact_id = ?""",
                    (useful_inc, now, fact_id),
                )
            connection.execute(
                """INSERT INTO memory_events(
                    event_id,aggregate_type,aggregate_id,aggregate_version,event_type,
                    actor_principal,request_id,correlation_id,occurred_at,payload_json,payload_hash
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (new_id(), "feedback", feedback_id, 1, "search.feedback", actor_principal,
                 new_id(), new_id(), now,
                 json.dumps({"query": query_text, "fact_id": fact_id, "signal": signal}),
                 sha256_text(f"{fact_id}:{signal}")),
            )
        return {"feedback_id": feedback_id, "status": "ok"}

    def report(self) -> dict:
        """Return 7-day quality dashboard data, measured from audit_log and feedback."""
        since = _window_start()
        with self.store.transaction() as connection:
            stats = _query_stats(connection, since)
            signals = dict(connection.execute(
                "SELECT signal, COUNT(*) FROM search_feedback WHERE created_at >= ? "
                "GROUP BY signal",
                (since,),
            ).fetchall())
            evolved_rows = connection.execute(
                "SELECT date, query_count, hit_count, avg_score AS avg_hits, zero_hit_count, "
                "useful_signals, useless_signals, evolved_at "
                "FROM quality_metrics ORDER BY evolved_at DESC LIMIT 14"
            ).fetchall()
        return {
            "window_days": EVOLVE_WINDOW_DAYS,
            **stats,
            "signals": {"useful": signals.get("useful", 0),
                        "useless": signals.get("useless", 0),
                        "correction": signals.get("correction", 0)},
            "total_feedback": sum(signals.values()),
            "recent_cycles": [_cycle(r) for r in evolved_rows],
        }

    def evolve(self, actor_principal: str = "service:evolve") -> dict:
        """Aggregate 7-day feedback and nudge fact confidence via opinions.

        For each fact with >= MIN_SIGNALS_PER_FACT feedback:
          - more useful than useless  -> +CONFIDENCE_DELTA
          - more useless than useful  -> -CONFIDENCE_DELTA
        Writes a quality_metrics row and (for adjusted facts) opinion.evolve.
        """
        now = utc_now()
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        since = _window_start()
        adjusted = 0
        notes = []
        with self.store.transaction() as connection:
            fact_signals = {
                row["fact_id"]: row for row in connection.execute(
                    """SELECT fact_id,
                       SUM(CASE WHEN signal='useful' THEN 1 ELSE 0 END) as useful,
                       SUM(CASE WHEN signal='useless' THEN 1 ELSE 0 END) as useless,
                       COUNT(*) as total
                       FROM search_feedback
                       WHERE created_at >= ? AND fact_id IN (SELECT fact_id FROM facts)
                       GROUP BY fact_id""",
                    (since,),
                ).fetchall()
            }
            for fact_id, agg in fact_signals.items():
                if agg["total"] < MIN_SIGNALS_PER_FACT:
                    continue
                decisive = agg["useful"] + agg["useless"]
                if decisive == 0:
                    continue
                ratio = agg["useful"] / decisive
                if ratio >= USEFUL_RATIO_UP:
                    delta = CONFIDENCE_DELTA
                elif ratio <= USEFUL_RATIO_DOWN:
                    delta = -CONFIDENCE_DELTA
                else:
                    continue
                self._nudge_confidence(connection, fact_id, delta, actor_principal, now)
                adjusted += 1
                notes.append({"fact_id": fact_id, "delta": delta})
            # record this cycle's measured window; avg_score holds avg hits per query
            useful = sum(a["useful"] for a in fact_signals.values())
            useless = sum(a["useless"] for a in fact_signals.values())
            stats = _query_stats(connection, since)
            connection.execute(
                """INSERT INTO quality_metrics(
                    metric_id, date, query_count, hit_count, avg_score,
                    zero_hit_count, useful_signals, useless_signals, evolved_at
                ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (new_id(), today, stats["query_count"], stats["hit_count"],
                 stats["avg_hits"] or 0.0, stats["zero_hit_count"], useful, useless, now),
            )
        return {"status": "ok", "adjusted": adjusted, "notes": notes,
                "date": today, "window_days": EVOLVE_WINDOW_DAYS}

    def _nudge_confidence(self, connection, fact_id: str, delta: float,
                          actor_principal: str, now: str) -> None:
        """Nudge a fact's confidence_score, appending an audit event."""
        row = connection.execute(
            "SELECT confidence_score FROM facts WHERE fact_id=?", (fact_id,)
        ).fetchone()
        if not row:
            return
        old = row["confidence_score"] or 0.5
        new = max(0.0, min(1.0, old + delta))
        connection.execute(
            "UPDATE facts SET confidence_score=?, updated_at=? WHERE fact_id=?",
            (round(new, 2), now, fact_id),
        )
        connection.execute(
            """INSERT INTO memory_events(
                event_id,aggregate_type,aggregate_id,aggregate_version,event_type,
                actor_principal,request_id,correlation_id,occurred_at,payload_json,payload_hash
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (new_id(), "fact", fact_id, 1, "fact.evolved", actor_principal,
             new_id(), new_id(), now,
             json.dumps({"confidence_old": old, "confidence_new": new, "delta": delta}),
             sha256_text(f"{fact_id}:{delta}")),
        )