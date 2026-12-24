#!/usr/bin/env python3
"""Run and persist the live golden check for a published Mímir release."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPOSITORY_ROOT))

from mimir_v8.eval_suite import (GOLDEN_FLOORS, GOLDEN_SET, STANDARD_TOP_K,  # noqa: E402
                                 open_without_redirects)


def _report_path(directory: Path, release: str) -> Path:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return directory / f"{release}-{timestamp}-{uuid.uuid4().hex[:8]}.json"


def _target_api(value: str | None) -> str:
    if not value or any(char.isspace() or ord(char) < 32 or ord(char) == 127
                        for char in value):
        raise ValueError("set --api or MIMIR_EVAL_API to an HTTP(S) base URL")
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme in ("http", "https") and parsed.hostname
            and parsed.username is None and parsed.port != 0
            and "?" not in value and "#" not in value
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("target API must be an HTTP(S) base URL without credentials, query or fragment")
    if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "::1"):
        raise ValueError("remote API targets require HTTPS; HTTP is only allowed on literal loopback")
    return value.rstrip("/")


def _service_health(api_url: str) -> dict:
    request = urllib.request.Request(api_url + "/health")
    with open_without_redirects(request, timeout=10) as response:
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise ValueError("health response must be a JSON object")
    return payload


def _floor_breached(benchmark: object) -> bool:
    results = benchmark.get("results") if isinstance(benchmark, dict) else None
    golden = results.get("golden") if isinstance(results, dict) else None
    summary = golden.get("summary") if isinstance(golden, dict) else None
    if (not isinstance(summary, dict) or golden.get("floors") != GOLDEN_FLOORS
            or summary.get("floors") != GOLDEN_FLOORS):
        raise ValueError("golden benchmark report is missing the expected thresholds")
    metrics = summary.get("metrics")
    expected_names = {f"hit_rate@{k}" for k in STANDARD_TOP_K} | {"mrr"}
    cases = golden.get("cases")
    if (not isinstance(metrics, list) or summary.get("n_cases") != len(GOLDEN_SET)
            or not isinstance(cases, list) or len(cases) != len(GOLDEN_SET)):
        raise ValueError("golden benchmark report has an incomplete case summary")

    ranks = []
    for case, (question, _fact_id, _marker) in zip(cases, GOLDEN_SET, strict=True):
        if (not isinstance(case, dict) or set(case) != {"question", "rank"}
                or case["question"] != question):
            raise ValueError("golden benchmark report has a malformed or reordered case")
        rank = case["rank"]
        if rank is not None and (type(rank) is not int or not 1 <= rank <= max(STANDARD_TOP_K)):
            raise ValueError("golden benchmark report has an invalid case rank")
        ranks.append(rank)

    values_by_name = {}
    for row in metrics:
        if not isinstance(row, dict) or set(row) != {"metric", "value"}:
            raise ValueError("golden benchmark report has a malformed metric")
        name, value = row["metric"], row["value"]
        if (name not in expected_names or name in values_by_name
                or type(value) not in (int, float) or not math.isfinite(value)
                or not 0 <= value <= 1):
            raise ValueError("golden benchmark report has duplicate or invalid metrics")
        values_by_name[name] = value
    if set(values_by_name) != expected_names:
        raise ValueError("golden benchmark report is missing expected metrics")

    expected_metrics = {
        **{
            f"hit_rate@{k}": sum(rank is not None and rank <= k for rank in ranks) / len(ranks)
            for k in STANDARD_TOP_K
        },
        "mrr": sum(1 / rank for rank in ranks if rank is not None) / len(ranks),
    }
    if any(not math.isclose(values_by_name[name], value, rel_tol=1e-12, abs_tol=1e-12)
           for name, value in expected_metrics.items()):
        raise ValueError("golden benchmark metrics do not match individual cases")

    hit_rates = [values_by_name[f"hit_rate@{k}"] for k in STANDARD_TOP_K]
    if any(later < earlier for earlier, later in zip(hit_rates, hit_rates[1:])):
        raise ValueError("golden benchmark hit rates are inconsistent across K")

    failed = []
    for name, floor in GOLDEN_FLOORS.items():
        if values_by_name[name] < floor:
            failed.append({"metric": name, "value": values_by_name[name], "floor": floor})
    breached = bool(failed)
    if summary.get("failed_floors") != failed or golden.get("floor_breached") is not breached:
        raise ValueError("golden benchmark verdict does not match its metrics")
    return breached


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, help="published release tag, e.g. v1.11.0")
    parser.add_argument("--report-dir", required=True, type=Path,
                        help="persistent directory for check reports")
    parser.add_argument("--api", help="target Mímir API base URL (or set MIMIR_EVAL_API)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", args.release):
        parser.error("--release must be a plain version tag such as v1.11.0")
    expected_version = args.release.removeprefix("v")

    environment = os.environ.copy()
    token = environment.get("MIMIR_EVAL_TOKEN", "")
    if not re.fullmatch(r"[!-~]+", token):
        print("MIMIR_EVAL_TOKEN is required and must be printable ASCII without whitespace",
              file=sys.stderr)
        return 2
    try:
        api_url = _target_api(args.api if args.api is not None else environment.get("MIMIR_EVAL_API"))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    try:
        health = _service_health(api_url)
    except (OSError, ValueError):
        print("could not read target service health", file=sys.stderr)
        return 2
    if health.get("version") != expected_version:
        print("service version does not match release", file=sys.stderr)
        return 2
    if type(health.get("schema_version")) is not int:
        print("service health is missing a valid schema_version", file=sys.stderr)
        return 2
    environment["MIMIR_EVAL_API"] = api_url

    try:
        args.report_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="mimir-golden-") as temporary:
            benchmark_path = Path(temporary) / "benchmark.json"
            repository_root = Path(__file__).resolve().parent.parent
            command = [
                sys.executable,
                str(repository_root / "scripts" / "run_benchmarks.py"),
                "--golden",
                "--no-redirects",
                "--out",
                str(benchmark_path),
            ]
            # Runner diagnostics can contain request details; log only the exit status.
            completed = subprocess.run(
                command, cwd=repository_root, env=environment, check=False,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                benchmark = json.loads(benchmark_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                print(
                    "golden benchmark report unavailable or invalid "
                    f"(runner exit {completed.returncode})",
                    file=sys.stderr,
                )
                return completed.returncode or 2

            try:
                breached = _floor_breached(benchmark)
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return 2

            if benchmark.get("mimir_version") != expected_version:
                print("benchmark version does not match release", file=sys.stderr)
                return 2
            if (type(benchmark.get("schema_version")) is not int
                    or benchmark["schema_version"] != health["schema_version"]):
                print("benchmark schema does not match target service", file=sys.stderr)
                return 2

            report = {
                "release": args.release,
                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "service_health": {
                    "version": health["version"],
                    "schema_version": health["schema_version"],
                },
                "benchmark": benchmark,
                "runner_exit_code": completed.returncode,
            }
            destination = _report_path(args.report_dir, args.release)
            payload = json.dumps(
                report, ensure_ascii=False, sort_keys=True, indent=2
            ) + "\n"
            temporary_report: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=args.report_dir,
                    prefix=".mimir-golden-",
                    suffix=".tmp",
                    delete=False,
                ) as output:
                    temporary_report = Path(output.name)
                    os.chmod(temporary_report, 0o600)
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                # Hard-link creation is atomic and fails if destination exists.
                os.link(temporary_report, destination)
            except OSError as exc:
                print(f"could not persist golden report: {exc}", file=sys.stderr)
                return 2
            finally:
                if temporary_report is not None:
                    temporary_report.unlink(missing_ok=True)

    except OSError as exc:
        print(f"could not prepare report directory: {exc}", file=sys.stderr)
        return 2

    if completed.returncode != 0:
        print(
            f"golden benchmark failed with exit {completed.returncode}; "
            f"report={destination}",
            file=sys.stderr,
        )
        return completed.returncode
    if breached:
        print(f"golden floor breached; report={destination}", file=sys.stderr)
        return 1
    print(f"golden check passed; report={destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
