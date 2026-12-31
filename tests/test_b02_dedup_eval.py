from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import scripts.b02_dedup_eval as evaluator
from scripts.b02_dedup_eval import evaluate_cases, main


CASES = [
    {"id": "exact", "case_type": "exact", "existing": "use SQLite transactions",
     "incoming": "Use SQLite transactions", "expected": "duplicate"},
    {"id": "near", "case_type": "near", "existing": "Mímir stores facts in SQLite with an event ledger",
     "incoming": "Mímir stores facts in SQLite using an event ledger", "expected": "duplicate"},
    {"id": "unrelated", "case_type": "unrelated",
     "existing": "orchid greenhouse watering schedule for spring",
     "incoming": "Rust compiler borrow checker lifetime diagnostics", "expected": "distinct"},
    {"id": "short", "case_type": "ambiguous-short", "existing": "deploy config",
     "incoming": "deploy settings", "expected": "ambiguous"},
    {"id": "multilingual", "case_type": "multilingual",
     "existing": "数据库备份策略与恢复演练",
     "incoming": "数据库备份策略和恢复演练", "expected": "ambiguous"},
    {"id": "version-model", "case_type": "version-model",
     "existing": "Gemini-3.8-Flash 1024 context tool routing",
     "incoming": "Gemini-4.0-Pro 2048 context tool routing", "expected": "ambiguous"},
]


def test_evaluation_is_deterministic_and_reports_safe_metrics():
    first = evaluate_cases(CASES)
    second = evaluate_cases(CASES)

    assert first["cases_total"] == len(CASES)
    assert first["precheck"] == second["precheck"]
    assert first["existing_checker"] == second["existing_checker"]
    assert first["work_bounds"]["max_pairs_per_case"] == 1
    assert first["precheck"]["abstentions"] > 0
    assert first["precheck"]["false_positives"] == 0
    assert first["precheck"]["false_negatives"] == 0
    assert first["precheck"]["coverage"] == 2 / 3
    assert first["precheck"]["eligible_cases"] == 3
    assert first["precheck"]["conditional_accuracy"] == 1.0
    assert first["precheck"]["abstained_by_expected_label"]["duplicate"] == 1
    assert first["precheck"]["decisive_on_ambiguous"] == 0
    assert first["existing_checker"]["decisions"] == {"duplicate": 2, "distinct": 1}
    assert first["existing_checker"]["eligible_cases"] == 3
    assert first["existing_checker"]["coverage"] == 1.0
    assert all(row["case_id"] == f"case-{i:04d}"
               for i, row in enumerate(first["case_results"], start=1))
    assert all("existing" not in row and "incoming" not in row
               for row in first["case_results"])


def test_decisive_precheck_on_ambiguous_case_is_reported_as_policy_violation():
    report = evaluate_cases([{
        "case_type": "ambiguous-short", "existing": "same synthetic fact",
        "incoming": "same synthetic fact", "expected": "ambiguous",
    }])

    assert report["precheck"]["decisive_on_ambiguous"] == 1
    assert report["precheck"]["scored_cases"] == 0
    assert report["precheck"]["coverage"] == 0.0


def test_empty_cases_is_explicit_and_does_not_claim_accuracy():
    report = evaluate_cases([])

    assert report["status"] == "no_data"
    assert report["cases_total"] == 0
    assert report["precheck"]["conditional_accuracy"] is None
    assert report["precheck"]["coverage"] == 0.0
    assert report["existing_checker"]["conditional_accuracy"] is None


def test_malformed_case_abstains_and_does_not_raise():
    report = evaluate_cases([
        {"id": "bad", "case_type": "malformed", "existing": "", "incoming": None,
         "expected": "duplicate"},
    ])

    assert report["status"] == "incomplete"
    assert report["precheck"]["abstentions"] == 1
    assert report["errors"]


def test_cli_uses_expanded_bundled_corpus_and_writes_only_stdout(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    exit_code = main(["--json"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["cases_total"] == 30
    assert output["expected_label_counts"] == {
        "duplicate": 10, "distinct": 10, "ambiguous": 10,
    }
    assert output["source"] == "bundled synthetic corpus"
    assert list(tmp_path.iterdir()) == []
    assert all("existing" not in row and "incoming" not in row
               for row in output["case_results"])


def test_cli_rejects_path_arguments(capsys):
    try:
        main(["--cases", "/tmp/anything.json"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("CLI unexpectedly accepted arbitrary input path")


def test_untrusted_metadata_is_not_echoed_and_invalid_label_abstains():
    secret = "SENSITIVE_PAYLOAD"
    report = evaluate_cases([{
        "id": secret, "case_type": secret, "existing": "long synthetic fact words",
        "incoming": "different unrelated synthetic text", "expected": [secret],
    }])

    rendered = json.dumps(report)
    assert secret not in rendered
    assert report["case_results"][0] == {
        "case_id": "case-0001", "case_type": "other", "precheck": "abstain",
        "existing_checker": "not_run", "expected": None,
    }
    assert report["precheck"]["abstained_by_expected_label"]["unknown"] == 1


def test_checker_failure_becomes_per_case_abstention_and_continues(monkeypatch):
    calls = 0

    def fail_first(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("do not echo this")
        return {"is_duplicate": True, "similarity": 1.0, "match_type": "exact"}

    monkeypatch.setattr(evaluator, "check_duplicate", fail_first)
    report = evaluate_cases([CASES[0], CASES[2]])

    assert report["status"] == "incomplete"
    assert report["precheck"]["abstentions"] == 0
    assert report["precheck"]["decisions"]["obvious_duplicate"] == 1
    assert report["precheck"]["coverage"] == 1.0
    assert report["existing_checker"]["coverage"] == 0.5
    assert report["case_results"][0]["existing_checker"] == "not_run"
    assert report["case_results"][1]["existing_checker"] == "duplicate"
    assert report["errors"] == [{"case_id": "case-0001", "error": "checker_evaluation_failed"}]


def test_case_count_above_bound_is_rejected_before_database_work():
    try:
        evaluate_cases([{}] * (evaluator.MAX_CASES + 1))
    except ValueError as exc:
        assert str(exc) == "case_limit_exceeded"
    else:
        raise AssertionError("oversized case collection was accepted")


def test_oversized_text_abstains_without_echoing_content():
    report = evaluate_cases([{
        "case_type": "near", "existing": "x" * (evaluator.MAX_TEXT_CHARS + 1),
        "incoming": "ordinary synthetic text", "expected": "duplicate",
    }])

    assert report["precheck"]["abstentions"] == 1
    assert report["precheck"]["eligible_cases"] == 0
    assert report["case_results"][0]["precheck"] == "abstain"
    assert "x" * 20 not in json.dumps(report)


def test_each_checker_database_is_created_inside_disposable_tempdir(monkeypatch):
    observed_paths = []
    original_store = evaluator.CanonicalStore

    def tracking_store(path):
        observed_paths.append(Path(path))
        return original_store(path)

    monkeypatch.setattr(evaluator, "CanonicalStore", tracking_store)
    report = evaluate_cases(CASES[:2])

    assert report["status"] == "ok"
    assert len(observed_paths) == 2
    assert all(path.parent.name.startswith("mimir-b02-synthetic-") for path in observed_paths)
    assert all(not path.exists() for path in observed_paths)


def test_malformed_binary_case_does_not_reduce_eligible_coverage():
    report = evaluate_cases([{
        "case_type": "unrelated", "existing": "", "incoming": "invalid",
        "expected": "duplicate",
    }])

    assert report["status"] == "incomplete"
    assert report["precheck"]["eligible_cases"] == 0
    assert report["precheck"]["coverage"] == 0.0
    assert report["precheck"]["abstentions"] == 1


def test_script_runs_directly_from_outside_repository(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "b02_dedup_eval.py"

    result = subprocess.run(
        [sys.executable, str(script), "--json"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert json.loads(result.stdout)["source"] == "bundled synthetic corpus"
    assert result.stderr == ""
