#!/usr/bin/env python3
"""Read-only agreement report for A04 shadow decisions and later reviews.

The report is evaluation telemetry only; it does not enable A04 or authorize
any automated fact mutation.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SHADOW_ACTIONS = {"ADD", "UPDATE", "DELETE", "NOOP"}
REVIEW_ACTIONS = {"approve", "reject", "needs_more_evidence"}


def _timestamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid_timestamp") from None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        # Never echo a stored timestamp: it is external data, not safe report text.
        raise ValueError("invalid_timestamp") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _connect_readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"database does not exist: {path}")
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection


def _error(errors: list[dict[str, Any]], *, kind: str, row_id: str, reason: str) -> None:
    errors.append({"kind": kind, "row_id": row_id, "reason": reason})


def build_report(database: str | Path) -> dict[str, Any]:
    """Aggregate shadow events against later final manual reviews."""
    path = Path(database)
    with contextlib.closing(_connect_readonly(path)) as connection:
        shadow_rows = connection.execute(
            """SELECT event_seq, aggregate_id, occurred_at, payload_json
            FROM memory_events WHERE event_type='write.shadow_decision'
            ORDER BY event_seq"""
        ).fetchall()
        review_rows = connection.execute(
            """SELECT r.review_id, r.candidate_id, r.action, r.created_at, c.source_id
            FROM review_actions r JOIN candidate_facts c USING(candidate_id)
            ORDER BY r.created_at, r.review_id"""
        ).fetchall()

    errors: list[dict[str, Any]] = []
    valid_shadows: list[dict[str, Any]] = []
    for row in shadow_rows:
        try:
            payload = json.loads(row["payload_json"])
            action = payload["action"]
            source_id = payload["source_id"]
            if action not in SHADOW_ACTIONS:
                raise ValueError("unknown_shadow_action")
            if not isinstance(source_id, str) or not source_id:
                raise ValueError("missing_source_id")
            occurred = _timestamp(row["occurred_at"])
            valid_shadows.append({
                "event_seq": int(row["event_seq"]),
                "source_id": source_id,
                "action": action,
                "occurred": occurred,
            })
        except json.JSONDecodeError:
            _error(errors, kind="shadow_event", row_id=str(row["event_seq"]),
                   reason="invalid_json")
        except KeyError:
            _error(errors, kind="shadow_event", row_id=str(row["event_seq"]),
                   reason="missing_required_field")
        except (TypeError, ValueError):
            _error(errors, kind="shadow_event", row_id=str(row["event_seq"]),
                   reason="invalid_shadow_event")

    valid_shadows.sort(key=lambda row: (row["occurred"], row["event_seq"]))
    unique_shadows: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    for shadow in valid_shadows:
        if shadow["source_id"] in seen_sources:
            _error(errors, kind="shadow_event", row_id=str(shadow["event_seq"]),
                   reason="duplicate_source_shadow_event")
            continue
        seen_sources.add(shadow["source_id"])
        unique_shadows.append(shadow)

    reviews_by_source: dict[str, list[dict[str, Any]]] = {}
    for row in review_rows:
        action = row["action"]
        source_id = row["source_id"]
        if action not in REVIEW_ACTIONS:
            _error(errors, kind="review_action", row_id=row["review_id"],
                   reason="unknown_review_action")
            continue
        if not source_id:
            continue
        try:
            created = _timestamp(row["created_at"])
        except (TypeError, ValueError):
            _error(errors, kind="review_action", row_id=row["review_id"],
                   reason="invalid_review_timestamp")
            continue
        reviews_by_source.setdefault(source_id, []).append({
            "review_id": row["review_id"],
            "action": action,
            "created": created,
        })

    action_counts: Counter[str] = Counter()
    final_review_counts: Counter[str] = Counter()
    agreements = disagreements = unresolved = needs_more_evidence = 0
    comparisons: list[dict[str, Any]] = []
    for shadow in unique_shadows:
        action_counts[shadow["action"]] += 1
        later = [review for review in reviews_by_source.get(shadow["source_id"], [])
                 if review["created"] > shadow["occurred"]]
        later.sort(key=lambda review: (review["created"], review["review_id"]))
        final_review = None
        for review in later:
            if review["action"] == "needs_more_evidence":
                needs_more_evidence += 1
                continue
            final_review = review
            break
        if final_review is None:
            unresolved += 1
            continue

        review_action = final_review["action"]
        final_review_counts[review_action] += 1
        agrees = (
            (review_action == "approve" and shadow["action"] in {"ADD", "UPDATE"})
            or (review_action == "reject" and shadow["action"] in {"DELETE", "NOOP"})
        )
        agreements += int(agrees)
        disagreements += int(not agrees)
        comparisons.append({
            "source_id": shadow["source_id"],
            "shadow_action": shadow["action"],
            "mapped_outcome": shadow["action"],
            "review_action": review_action,
            "review_id": final_review["review_id"],
            "agreement": agrees,
        })

    denominator = agreements + disagreements
    if errors:
        status = "incomplete"
    elif not shadow_rows:
        status = "no_data"
    else:
        status = "ok"
    return {
        "status": status,
        "shadow_events": len(shadow_rows),
        "valid_unique_shadow_events": len(unique_shadows),
        "action_counts": dict(sorted(action_counts.items())),
        "matched_reviews": denominator,
        "final_review_counts": dict(sorted(final_review_counts.items())),
        "agreements": agreements,
        "disagreements": disagreements,
        "accuracy": agreements / denominator if denominator else None,
        "accuracy_denominator": denominator,
        "unresolved": unresolved,
        "needs_more_evidence": needs_more_evidence,
        "malformed_events": len(errors),
        "errors": errors,
        "comparisons": comparisons,
        "automatic_authorization": False,
        "notice": "Shadow agreement is evaluation telemetry only; it does not authorize automated fact changes.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", help="explicit local SQLite database path (opened read-only)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args(argv)
    try:
        report = build_report(args.database)
    except (OSError, sqlite3.Error):
        print(json.dumps({"error": "database_unavailable_or_invalid"}), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print(f"A04 shadow report: {report['status']}")
        print(f"shadow events={report['shadow_events']} comparable reviews={report['matched_reviews']} "
              f"unresolved={report['unresolved']} needs_more_evidence={report['needs_more_evidence']}")
        if report["accuracy"] is None:
            print("agreement=not available (zero comparable manual reviews)")
        else:
            print(f"agreement={report['accuracy']:.3f} ({report['agreements']}/"
                  f"{report['accuracy_denominator']} comparable reviews)")
        print(report["notice"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
