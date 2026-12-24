import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import Mock

import pytest

from mimir_v8.eval_suite import GOLDEN_FLOORS, GOLDEN_SET, STANDARD_TOP_K
from mimir_v8.schema import MIMIR_VERSION, SCHEMA_VERSION
from scripts import post_release_golden_check as check


class _HealthResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


def _configure(monkeypatch, side_effect, health=None):
    monkeypatch.setenv("MIMIR_EVAL_TOKEN", "secret-token")
    monkeypatch.setenv("MIMIR_EVAL_API", "https://mimir.example:8456")
    runner = Mock(side_effect=side_effect)
    monkeypatch.setattr(check.subprocess, "run", runner)
    health_payload = health or {
        "status": "ok", "version": "1.11.0", "schema_version": 21
    }
    monkeypatch.setattr(
        check,
        "open_without_redirects",
        lambda *_args, **_kwargs: _HealthResponse(health_payload),
    )
    return runner


def _write_benchmark(argv, version="1.11.0", floor_breached=False, returncode=0):
    report_path = Path(argv[argv.index("--out") + 1])
    floors = GOLDEN_FLOORS
    value = 0.0 if floor_breached else 1.0
    metrics = [{"metric": f"hit_rate@{k}", "value": value}
               for k in STANDARD_TOP_K]
    metrics.append({"metric": "mrr", "value": value})
    failed = [{"metric": name, "value": value, "floor": floor}
              for name, floor in floors.items() if value < floor]
    report_path.write_text(json.dumps({
        "mimir_version": version,
        "schema_version": 21,
        "results": {"golden": {
            "floor_breached": floor_breached,
            "floors": floors,
            "summary": {
                "n_cases": len(GOLDEN_SET), "metrics": metrics,
                "floors": floors, "failed_floors": failed,
            },
            "cases": [{"question": question, "rank": 1 if value else None}
                      for question, _fact_id, _marker in GOLDEN_SET],
        }},
    }), encoding="utf-8")
    return Mock(returncode=returncode)


def test_success_records_live_health_and_keeps_token_out_of_argv_and_report(
    tmp_path, monkeypatch
):
    runner = _configure(
        monkeypatch, lambda argv, **kwargs: _write_benchmark(argv)
    )
    report_dir = tmp_path / "reports"
    code = check.main([
        "--release", "v1.11.0", "--report-dir", str(report_dir),
        "--api", "https://mimir.example:8456",
    ])

    assert code == 0
    reports = list(report_dir.glob("v1.11.0-*.json"))
    assert len(reports) == 1
    report_text = reports[0].read_text(encoding="utf-8")
    report = json.loads(report_text)
    assert report["release"] == "v1.11.0"
    assert report["service_health"]["version"] == "1.11.0"
    assert report["service_health"]["schema_version"] == 21
    assert reports[0].stat().st_mode & 0o777 == 0o600
    assert "secret-token" not in report_text
    assert all("secret-token" not in arg for arg in runner.call_args.args[0])
    assert runner.call_args.kwargs["env"]["MIMIR_EVAL_TOKEN"] == "secret-token"
    assert runner.call_args.kwargs["env"]["MIMIR_EVAL_API"] == "https://mimir.example:8456"
    assert runner.call_args.kwargs["stdout"] == check.subprocess.DEVNULL
    assert runner.call_args.kwargs["stderr"] == check.subprocess.DEVNULL


def test_floor_breach_persists_report_and_returns_nonzero(tmp_path, monkeypatch):
    _configure(
        monkeypatch,
        lambda argv, **kwargs: _write_benchmark(
            argv, floor_breached=True, returncode=1
        ),
    )
    code = check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path)
    ])

    assert code != 0
    reports = list(tmp_path.glob("v1.11.0-*.json"))
    assert len(reports) == 1
    assert json.loads(reports[0].read_text())["benchmark"]["results"][
        "golden"
    ]["floor_breached"] is True


@pytest.mark.parametrize("returncode,write_report", [(2, False), (0, False)])
def test_runner_failure_or_missing_output_returns_nonzero(
    tmp_path, monkeypatch, returncode, write_report
):
    def run(argv, **kwargs):
        if write_report:
            _write_benchmark(argv, returncode=returncode)
        return Mock(returncode=returncode)

    _configure(monkeypatch, run)
    code = check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path)
    ])

    assert code != 0
    assert list(tmp_path.iterdir()) == []


def test_token_with_control_character_fails_before_health_or_runner(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("MIMIR_EVAL_TOKEN", "dummy-eval-value" + chr(10))
    runner = Mock()
    health = Mock()
    monkeypatch.setattr(check.subprocess, "run", runner)
    monkeypatch.setattr(check, "open_without_redirects", health)

    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path),
        "--api", "https://mimir.example:8456",
    ]) != 0
    runner.assert_not_called()
    health.assert_not_called()
    assert "dummy-eval-value" not in capsys.readouterr().err


def test_missing_token_fails_before_running_benchmark(tmp_path, monkeypatch):
    monkeypatch.delenv("MIMIR_EVAL_TOKEN", raising=False)
    runner = Mock()
    monkeypatch.setattr(check.subprocess, "run", runner)

    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path)
    ]) != 0
    runner.assert_not_called()


def test_report_directory_error_returns_nonzero(tmp_path, monkeypatch):
    _configure(monkeypatch, Mock())
    parent = tmp_path / "file"
    parent.write_text("not a directory", encoding="utf-8")

    assert check.main([
        "--release", "v1.11.0",
        "--report-dir", str(parent / "reports"),
    ]) != 0


def test_existing_report_is_not_overwritten(tmp_path, monkeypatch):
    _configure(monkeypatch, lambda argv, **kwargs: _write_benchmark(argv))
    monkeypatch.setattr(
        check, "_report_path",
        lambda directory, release: directory / f"{release}-fixed.json",
    )
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    existing = report_dir / "v1.11.0-fixed.json"
    existing.write_text("keep", encoding="utf-8")

    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(report_dir)
    ]) != 0
    assert existing.read_text(encoding="utf-8") == "keep"


def test_service_version_mismatch_fails_before_running_benchmark(
    tmp_path, monkeypatch
):
    runner = _configure(
        monkeypatch,
        Mock(),
        health={"status": "ok", "version": "1.10.1", "schema_version": 21},
    )

    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path)
    ]) != 0
    runner.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_health_unavailable_fails_before_running_benchmark(tmp_path, monkeypatch):
    runner = _configure(monkeypatch, None)
    health = Mock(side_effect=OSError("connection refused"))
    monkeypatch.setattr(check, "open_without_redirects", health)

    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path)
    ]) != 0
    assert health.call_args.args[0].full_url == "https://mimir.example:8456/health"
    runner.assert_not_called()


def test_benchmark_version_mismatch_with_same_schema_fails_closed(
    tmp_path, monkeypatch
):
    _configure(
        monkeypatch,
        lambda argv, **kwargs: _write_benchmark(argv, version="1.10.1"),
    )
    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path),
        "--api", "https://mimir.example:8456",
    ]) != 0
    assert list(tmp_path.iterdir()) == []


def test_benchmark_schema_mismatch_fails_closed(tmp_path, monkeypatch):
    def run(argv, **kwargs):
        result = _write_benchmark(argv)
        report_path = Path(argv[argv.index("--out") + 1])
        report = json.loads(report_path.read_text())
        report["schema_version"] = 20
        report_path.write_text(json.dumps(report), encoding="utf-8")
        return result

    _configure(monkeypatch, run)
    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path)
    ]) != 0
    assert list(tmp_path.iterdir()) == []


def test_remote_http_is_rejected_before_network_or_benchmark(tmp_path, monkeypatch):
    runner = _configure(monkeypatch, lambda argv, **kwargs: _write_benchmark(argv))
    monkeypatch.setattr(check, "_service_health", health := Mock(return_value={
        "version": "1.11.0", "schema_version": 21,
    }))

    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path),
        "--api", "http://mimir.example:8456",
    ]) != 0
    health.assert_not_called()
    runner.assert_not_called()


@pytest.mark.parametrize("api", ["http://127.0.0.1:8456", "http://[::1]:8456"])
def test_numeric_loopback_can_use_http(api):
    assert check._target_api(api) == api


@pytest.mark.parametrize("problem", [
    "missing-summary", "missing-metric", "inconsistent-verdict",
    "non-monotonic-k", "duplicate-metric", "missing-case",
    "case-metric-mismatch", "invalid-rank",
])
def test_invalid_golden_evidence_cannot_pass(tmp_path, monkeypatch, problem):
    def run(argv, **kwargs):
        result = _write_benchmark(argv)
        path = Path(argv[argv.index("--out") + 1])
        report = json.loads(path.read_text())
        golden = report["results"]["golden"]
        if problem == "missing-summary":
            del golden["summary"]
        elif problem == "missing-metric":
            golden["summary"]["metrics"].pop()
        elif problem == "inconsistent-verdict":
            golden["summary"]["metrics"][1]["value"] = 0.0
        elif problem == "non-monotonic-k":
            next(row for row in golden["summary"]["metrics"]
                 if row["metric"] == "hit_rate@5")["value"] = 0.0
        elif problem == "missing-case":
            golden["cases"].pop()
        elif problem == "case-metric-mismatch":
            golden["cases"][0]["rank"] = None
        elif problem == "invalid-rank":
            golden["cases"][0]["rank"] = True
        else:
            golden["summary"]["metrics"].append(
                golden["summary"]["metrics"][0].copy()
            )
        path.write_text(json.dumps(report))
        return result

    _configure(monkeypatch, run)
    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path),
    ]) != 0
    assert not list(tmp_path.iterdir())


def test_api_target_is_required(tmp_path, monkeypatch):
    monkeypatch.setenv("MIMIR_EVAL_TOKEN", "secret-token")
    monkeypatch.delenv("MIMIR_EVAL_API", raising=False)
    runner = Mock()
    health = Mock()
    monkeypatch.setattr(check.subprocess, "run", runner)
    monkeypatch.setattr(check, "open_without_redirects", health)

    assert check.main([
        "--release", "v1.11.0", "--report-dir", str(tmp_path)
    ]) != 0
    runner.assert_not_called()
    health.assert_not_called()


@pytest.mark.parametrize("release", ["1.11.0", "v1/../../x", "v1.11", "v1.11.0-hotfix.1"])
def test_invalid_release_tag_is_rejected(tmp_path, monkeypatch, release):
    runner = _configure(monkeypatch, lambda argv, **kwargs: _write_benchmark(argv))

    with pytest.raises(SystemExit):
        check.main(["--release", release, "--report-dir", str(tmp_path)])
    runner.assert_not_called()


@pytest.mark.parametrize("scenario", ["pass", "floor", "health-redirect", "query-redirect"])
def test_cli_against_loopback_service(tmp_path, scenario):
    answers = {question: fact_id for question, fact_id, _ in GOLDEN_SET}
    credential = "dummy-evaluation-credential"
    requested = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _respond(self, status, body=None):
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/unexpected")
            self.end_headers()
            if body is not None:
                self.wfile.write(json.dumps(body).encode())

        def do_GET(self):
            requested.append(self.path)
            if self.path != "/health":
                self._respond(404)
            elif scenario == "health-redirect":
                self._respond(302)
            else:
                self._respond(200, {"version": MIMIR_VERSION, "schema_version": SCHEMA_VERSION})

        def do_POST(self):
            requested.append(self.path)
            if self.path != "/v8/query" or self.headers.get("Authorization") != f"Bearer {credential}":
                self._respond(403)
            elif scenario == "query-redirect":
                self._respond(302)
            else:
                query = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                rows = [{"fact_id": answers[query["text"]]}] if scenario == "pass" else []
                self._respond(200, {"results": rows})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            api = f"http://127.0.0.1:{server.server_port}"
            result = subprocess.run(
                [sys.executable, str(Path(check.__file__).resolve()),
                 "--release", f"v{MIMIR_VERSION}", "--api", api,
                 "--report-dir", str(tmp_path / "reports")],
                cwd=tmp_path,
                env={**os.environ, "MIMIR_EVAL_TOKEN": credential},
                capture_output=True, text=True, timeout=30, check=False,
            )
        finally:
            server.shutdown()
            worker.join()

    assert credential not in result.stdout + result.stderr
    reports = list((tmp_path / "reports").glob("*.json"))
    if scenario.endswith("-redirect"):
        assert result.returncode != 0
        assert not reports
        expected = ["/health"] if scenario == "health-redirect" else ["/health", "/v8/query"]
        assert requested == expected
        return

    assert result.returncode == (0 if scenario == "pass" else 1), result.stderr
    report_path, = reports
    text = report_path.read_text(encoding="utf-8")
    assert credential not in text
    assert json.loads(text)["benchmark"]["results"]["golden"]["floor_breached"] is (scenario == "floor")
