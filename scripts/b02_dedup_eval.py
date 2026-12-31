#!/usr/bin/env python3
"""Offline B02 duplicate pre-screen evaluation using explicit synthetic cases.

No production database discovery, network access, or business-path integration.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

# Allow direct invocation from outside the repository root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mimir_v8.dedup import _tokenize, check_duplicate, jaccard_similarity  # noqa: E402
from mimir_v8.schema import CreateFact  # noqa: E402
from mimir_v8.store import CanonicalStore  # noqa: E402

EXPECTED_LABELS = {"duplicate", "distinct", "ambiguous"}
MAX_CASES = 100
MAX_TEXT_CHARS = 4096


def _classify_precheck(existing: str, incoming: str) -> str:
    existing_normalized = " ".join(existing.casefold().split())
    incoming_normalized = " ".join(incoming.casefold().split())
    if existing_normalized and existing_normalized == incoming_normalized:
        return "obvious_duplicate"
    left, right = _tokenize(existing), _tokenize(incoming)
    # Conservative clear-unrelated rule: require sufficiently substantial text
    # on both sides and zero shared tokens; all other cases abstain.
    if len(left) >= 4 and len(right) >= 4 and jaccard_similarity(existing, incoming) == 0:
        return "clearly_unrelated"
    return "abstain"


def _empty_metrics() -> dict[str, Any]:
    return {
        "decisions": {"obvious_duplicate": 0, "clearly_unrelated": 0, "abstain": 0},
        "abstentions": 0,
        "abstained_by_expected_label": {"duplicate": 0, "distinct": 0, "ambiguous": 0, "unknown": 0},
        "decisive_on_ambiguous": 0,
        "eligible_cases": 0,
        "scored_cases": 0,
        "correct": 0,
        "false_positives": 0,
        "false_negatives": 0,
        "coverage": 0.0,
        "conditional_accuracy": None,
    }


def _finish_metrics(metrics: dict[str, Any], eligible: int) -> dict[str, Any]:
    scored = metrics["correct"] + metrics["false_positives"] + metrics["false_negatives"]
    metrics["eligible_cases"] = eligible
    metrics["scored_cases"] = scored
    metrics["coverage"] = scored / eligible if eligible else 0.0
    metrics["conditional_accuracy"] = metrics["correct"] / scored if scored else None
    return metrics


def evaluate_cases(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare proposed conservative rules with current check_duplicate()."""
    if len(cases) > MAX_CASES:
        raise ValueError("case_limit_exceeded")
    started = time.perf_counter()
    precheck = _empty_metrics()
    current = {
        "decisions": {"duplicate": 0, "distinct": 0},
        "scored_cases": 0,
        "correct": 0,
        "false_positives": 0,
        "false_negatives": 0,
        "eligible_cases": 0,
        "coverage": 0.0,
        "conditional_accuracy": None,
    }
    by_type: dict[str, dict[str, Any]] = defaultdict(_empty_metrics)
    results: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    expected_label_counts = {label: 0 for label in sorted(EXPECTED_LABELS)}
    pairs_examined = 0

    with tempfile.TemporaryDirectory(prefix="mimir-b02-synthetic-") as temp_dir:
        for index, case in enumerate(cases):
            case_id = f"case-{index + 1:04d}"
            case_type = "other"
            if not isinstance(case, dict):
                errors.append({"case_id": case_id, "error": "case_not_object"})
                precheck["decisions"]["abstain"] += 1
                precheck["abstentions"] += 1
                precheck["abstained_by_expected_label"]["unknown"] += 1
                results.append({"case_id": case_id, "case_type": case_type,
                                "precheck": "abstain", "existing_checker": "not_run",
                                "expected": None})
                continue
            existing = case.get("existing")
            incoming = case.get("incoming")
            raw_expected = case.get("expected")
            expected = raw_expected if isinstance(raw_expected, str) and raw_expected in EXPECTED_LABELS else None
            raw_type = case.get("case_type")
            case_type = raw_type if isinstance(raw_type, str) and raw_type in {
                "exact", "near", "unrelated", "ambiguous-short", "multilingual", "version-model",
                "similar-nonduplicate", "format-variant",
            } else "other"
            if (not isinstance(existing, str) or not existing.strip()
                    or len(existing) > MAX_TEXT_CHARS
                    or not isinstance(incoming, str) or not incoming.strip()
                    or len(incoming) > MAX_TEXT_CHARS or expected is None):
                errors.append({"case_id": case_id, "error": "invalid_case_fields"})
                precheck["decisions"]["abstain"] += 1
                precheck["abstentions"] += 1
                precheck["abstained_by_expected_label"][expected or "unknown"] += 1
                group = by_type[case_type]
                group["decisions"]["abstain"] += 1
                group["abstentions"] += 1
                group["abstained_by_expected_label"][expected or "unknown"] += 1
                results.append({"case_id": case_id, "case_type": case_type,
                                "precheck": "abstain", "existing_checker": "not_run",
                                "expected": expected})
                continue

            expected_label_counts[expected] += 1
            if expected in {"duplicate", "distinct"}:
                precheck["eligible_cases"] += 1
                current["eligible_cases"] += 1
                by_type[case_type]["eligible_cases"] += 1
            proposed = "abstain"
            try:
                proposed = _classify_precheck(existing, incoming)
            except Exception:  # noqa: BLE001 - precheck failures abstain per case
                errors.append({"case_id": case_id, "error": "precheck_failed"})
            existing_decision = "not_run"
            current_result: dict[str, Any] = {}
            try:
                case_store = CanonicalStore(Path(temp_dir) / f"case-{index}.db")
                case_store.create_fact(
                    CreateFact(
                        content=existing,
                        summary=existing[:200],
                        owner_principal="mentor",
                        domain="knowledge",
                        fact_type="reference",
                        visibility="owner_only",
                        sensitivity="internal",
                        egress_policy="local_only",
                        human_status="confirmed",
                        idempotency_key=f"b02-seed-{index}",
                    ), actor_principal="mentor",
                )
                current_result = check_duplicate(case_store, incoming, "mentor", allow_full_scan=True)
                existing_decision = "duplicate" if current_result["is_duplicate"] else "distinct"
                pairs_examined += 1
            except Exception:  # noqa: BLE001 - checker failures do not alter precheck
                errors.append({"case_id": case_id, "error": "checker_evaluation_failed"})
            precheck["decisions"][proposed] += 1
            group = by_type[case_type]
            group["decisions"][proposed] += 1
            if proposed == "abstain":
                precheck["abstentions"] += 1
                group["abstentions"] += 1
                precheck["abstained_by_expected_label"][expected] += 1
                group["abstained_by_expected_label"][expected] += 1
            elif expected == "ambiguous":
                precheck["decisive_on_ambiguous"] += 1
                group["decisive_on_ambiguous"] += 1

            if expected in {"duplicate", "distinct"} and proposed != "abstain":
                if proposed == "obvious_duplicate":
                    correct = expected == "duplicate"
                    precheck["correct"] += int(correct)
                    precheck["false_positives"] += int(not correct and expected == "distinct")
                    precheck["false_negatives"] += int(not correct and expected == "duplicate")
                    group["correct"] += int(correct)
                    group["false_positives"] += int(not correct and expected == "distinct")
                    group["false_negatives"] += int(not correct and expected == "duplicate")
                elif proposed == "clearly_unrelated":
                    correct = expected == "distinct"
                    precheck["correct"] += int(correct)
                    precheck["false_positives"] += int(not correct and expected == "distinct")
                    precheck["false_negatives"] += int(not correct and expected == "duplicate")
                    group["correct"] += int(correct)
                    group["false_positives"] += int(not correct and expected == "distinct")
                    group["false_negatives"] += int(not correct and expected == "duplicate")
            if expected in {"duplicate", "distinct"} and existing_decision != "not_run":
                current["decisions"][existing_decision] += 1
                current_correct = existing_decision == expected
                current["correct"] += int(current_correct)
                current["false_positives"] += int(not current_correct and expected == "distinct")
                current["false_negatives"] += int(not current_correct and expected == "duplicate")

            results.append({
                "case_id": case_id,
                "case_type": case_type,
                "precheck": proposed,
                "existing_checker": existing_decision,
                "expected": expected,
                "similarity": current_result.get("similarity") if current_result else None,
                "match_type": current_result.get("match_type") if current_result else None,
            })

    precheck = _finish_metrics(precheck, precheck["eligible_cases"])
    for group in by_type.values():
        _finish_metrics(group, group["eligible_cases"])
    current = _finish_metrics(current, current["eligible_cases"])
    return {
        "status": "incomplete" if errors else "no_data" if not cases else "ok",
        "source": "evaluation corpus",
        "cases_total": len(cases),
        "expected_label_counts": expected_label_counts,
        "precheck": precheck,
        "existing_checker": current,
        "by_case_type": {key: by_type[key] for key in sorted(by_type)},
        "case_results": results,
        "errors": errors,
        "work_bounds": {"pairs_examined": pairs_examined, "max_pairs_per_case": 1},
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        "business_policy_changed": False,
        "automatic_authorization": False,
    }


def _synthetic_cases() -> list[dict[str, str]]:
    """Return a fixed, balanced synthetic corpus with 10 cases per label."""
    return [
        # Expected duplicates: exact, whitespace/case, punctuation, and rewrites.
        {"id": "d01", "case_type": "exact", "existing": "use SQLite transactions",
         "incoming": "Use SQLite transactions", "expected": "duplicate"},
        {"id": "d02", "case_type": "format-variant", "existing": "Cache results for five minutes",
         "incoming": "cache   results for five minutes", "expected": "duplicate"},
        {"id": "d03", "case_type": "format-variant", "existing": "Rotate audit logs daily.",
         "incoming": "Rotate audit logs daily", "expected": "duplicate"},
        {"id": "d04", "case_type": "near", "existing": "Mimir facts use SQLite with an event ledger",
         "incoming": "Mimir facts use SQLite and an event ledger", "expected": "duplicate"},
        {"id": "d05", "case_type": "near", "existing": "Keep snapshots for thirty days",
         "incoming": "Retain snapshots for 30 days", "expected": "duplicate"},
        {"id": "d06", "case_type": "near", "existing": "The worker retries failed jobs three times",
         "incoming": "Failed jobs are retried by the worker up to three times", "expected": "duplicate"},
        {"id": "d07", "case_type": "multilingual", "existing": "缓存默认保留五分钟",
         "incoming": "默认缓存保留时间为五分钟", "expected": "duplicate"},
        {"id": "d08", "case_type": "multilingual", "existing": "Sauvegarder la base chaque nuit",
         "incoming": "Effectuer une sauvegarde nocturne de la base", "expected": "duplicate"},
        {"id": "d09", "case_type": "ambiguous-short", "existing": "max retries: 3",
         "incoming": "maximum retries is three", "expected": "duplicate"},
        {"id": "d10", "case_type": "version-model", "existing": "Service uses API version 2",
         "incoming": "API version 2 is used by the service", "expected": "duplicate"},

        # Expected distinct: unrelated concepts or meaningful value changes.
        {"id": "n01", "case_type": "unrelated", "existing": "orchid greenhouse watering schedule for spring",
         "incoming": "Rust compiler borrow checker lifetime diagnostics", "expected": "distinct"},
        {"id": "n02", "case_type": "unrelated", "existing": "Rotate audit logs daily",
         "incoming": "Measure indoor humidity every hour", "expected": "distinct"},
        {"id": "n03", "case_type": "unrelated", "existing": "Queue consumer uses exponential backoff",
         "incoming": "Garden soil needs compost in autumn", "expected": "distinct"},
        {"id": "n04", "case_type": "similar-nonduplicate", "existing": "Cache results for five minutes",
         "incoming": "Cache results for fifty minutes", "expected": "distinct"},
        {"id": "n05", "case_type": "similar-nonduplicate", "existing": "Keep snapshots for thirty days",
         "incoming": "Keep snapshots for ninety days", "expected": "distinct"},
        {"id": "n06", "case_type": "version-model", "existing": "Service uses API version 2",
         "incoming": "Service uses API version 3", "expected": "distinct"},
        {"id": "n07", "case_type": "version-model", "existing": "Model alpha uses 1024 tokens",
         "incoming": "Model alpha uses 2048 tokens", "expected": "distinct"},
        {"id": "n08", "case_type": "multilingual", "existing": "La sauvegarde est quotidienne",
         "incoming": "La sauvegarde est hebdomadaire", "expected": "distinct"},
        {"id": "n09", "case_type": "format-variant", "existing": "Allow write access to admins",
         "incoming": "Do not allow write access to admins", "expected": "distinct"},
        {"id": "n10", "case_type": "near", "existing": "Worker retries failed jobs three times",
         "incoming": "Worker retries failed jobs five times", "expected": "distinct"},

        # Expected ambiguous: insufficient evidence or context-sensitive similarity.
        {"id": "a01", "case_type": "ambiguous-short", "existing": "deploy config",
         "incoming": "deploy settings", "expected": "ambiguous"},
        {"id": "a02", "case_type": "multilingual", "existing": "数据库备份策略与恢复演练",
         "incoming": "数据库备份策略和恢复演练", "expected": "ambiguous"},
        {"id": "a03", "case_type": "version-model", "existing": "Gemini-3.8-Flash 1024 context tool routing",
         "incoming": "Gemini-4.0-Pro 2048 context tool routing", "expected": "ambiguous"},
        {"id": "a04", "case_type": "ambiguous-short", "existing": "timeout 10",
         "incoming": "timeout 30", "expected": "ambiguous"},
        {"id": "a05", "case_type": "near", "existing": "The service stores a daily backup copy",
         "incoming": "The service stores a weekly backup copy", "expected": "ambiguous"},
        {"id": "a06", "case_type": "similar-nonduplicate", "existing": "Use a local cache for search results",
         "incoming": "Use a shared cache for search results", "expected": "ambiguous"},
        {"id": "a07", "case_type": "format-variant", "existing": "Notify owner after failure",
         "incoming": "Notify owner once failure is confirmed", "expected": "ambiguous"},
        {"id": "a08", "case_type": "multilingual", "existing": "El servicio guarda copias diariamente",
         "incoming": "El servicio conserva copias recientes", "expected": "ambiguous"},
        {"id": "a09", "case_type": "near", "existing": "Database snapshots are retained for a month",
         "incoming": "Database backups are retained for one month", "expected": "ambiguous"},
        {"id": "a10", "case_type": "ambiguous-short", "existing": "owner: team",
         "incoming": "team owns this", "expected": "ambiguous"},
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="accepted for explicit machine-readable intent")
    parser.parse_args(argv)
    try:
        report = evaluate_cases(_synthetic_cases())
        report["source"] = "bundled synthetic corpus"
        sys.stdout.write(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - CLI emits only a stable error code
        print(json.dumps({"error": "evaluation_failed"}), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
