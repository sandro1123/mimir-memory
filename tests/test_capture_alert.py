"""Capture health, broadcast delivery, and failure-event regressions; no live I/O."""
import contextlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from mimir_v8.schema import reset_dynamic_registry
from mimir_v8.store import CanonicalStore
from mimir_v8.worker import _parse_capture_watch, capture_gap_check

NOW = datetime(2026, 12, 2, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("MIMIR_AGENTS", "thor")
    reset_dynamic_registry()
    result = CanonicalStore(tmp_path / "canonical.db")
    yield result
    reset_dynamic_registry()


def heartbeat(tmp_path, *, status="ok", hours=0, **extra):
    path = tmp_path / "run.json"
    path.write_text(json.dumps({"status": status, "finished_at": (NOW - timedelta(hours=hours)).isoformat(),
                                "sent_messages": 0, **extra}))
    return path


def policy(path, *, allow_idle=True):
    return {"quiet": {"max_gap_hours": 24, "allow_idle": allow_idle,
                      "run_state_file": str(path), "max_run_gap_hours": 0.5}}


def test_successful_empty_run_is_idle_even_without_messages(store, tmp_path):
    result = capture_gap_check(store, policy(heartbeat(tmp_path)), now=NOW, output="feishu")
    assert result["status"] == "ok"
    assert result["connectors"][0]["state"] == "idle"
    assert "feishu_card" not in result


def test_successful_run_does_not_allow_idle_unless_configured(store, tmp_path):
    result = capture_gap_check(store, policy(heartbeat(tmp_path), allow_idle=False), now=NOW)
    assert result["stale"][0]["reason"] == "messages_stale"


@pytest.mark.parametrize("status,hours,reason", [("error", 0, "run_failed"), ("ok", 1, "run_overdue")])
def test_run_health_overrides_fresh_messages(store, tmp_path, status, hours, reason):
    from test_190_capture_check import _ingest
    _ingest(store, "quiet", "fresh")
    result = capture_gap_check(store, policy(heartbeat(tmp_path, status=status, hours=hours)), now=NOW)
    assert result["stale"][0]["state"] == "broken"
    assert result["stale"][0]["reason"] == reason


@pytest.mark.parametrize("contents", [None, "bad-json", "[]", '{}', '{"status":"ok","finished_at":"bad"}'])
def test_unverifiable_runs_are_not_idle(store, tmp_path, contents):
    path = tmp_path / "missing.json"
    if contents is not None:
        path.write_text(contents)
    result = capture_gap_check(store, policy(path), now=NOW)
    assert result["status"] == "error"
    assert result["stale"][0]["reason"] == "run_unavailable"


def test_runtime_threshold_is_not_rounded_before_comparison(store, tmp_path):
    result = capture_gap_check(store, policy(heartbeat(tmp_path, hours=0.501)), now=NOW)
    assert result["status"] == "error"
    assert capture_gap_check(store, policy(heartbeat(tmp_path, hours=0.5)), now=NOW)["status"] == "ok"


def test_idle_seven_days_with_a_recent_success_is_normal(store, tmp_path):
    from test_190_capture_check import _ingest
    _ingest(store, "quiet", "week-old")
    with contextlib.closing(store.connect()) as connection:
        connection.execute("UPDATE conversation_sources SET ingested_at=?", ((NOW - timedelta(days=7)).isoformat(),))
        connection.commit()
    result = capture_gap_check(store, policy(heartbeat(tmp_path)), now=NOW)
    assert result["status"] == "ok"
    assert result["connectors"][0]["state"] == "idle"


@pytest.mark.parametrize("extra", [{"sent_messages": -1}, {"sent_messages": True}, {"status": "skipped"},
                                   {"status": []}, {"finished_at": None}])
def test_malformed_success_state_is_not_idle(store, tmp_path, extra):
    assert capture_gap_check(store, policy(heartbeat(tmp_path, **extra)), now=NOW)["status"] == "error"


def test_future_heartbeat_fails_closed(store, tmp_path):
    assert capture_gap_check(store, policy(heartbeat(tmp_path, hours=-1)), now=NOW)["status"] == "error"


def test_watch_json_and_legacy_config():
    assert _parse_capture_watch("thor-bridge=24,odin-bridge=72") == {"thor-bridge": 24.0, "odin-bridge": 72.0}
    config = policy(Path("/tmp/run.json"))
    assert _parse_capture_watch(json.dumps(config)) == config


@pytest.mark.parametrize("spec", ["a=nan", "a=0", "a=-1", "a=inf", '{"a":{"max_gap_hours":24,"allow_idle":true}}',
                                   '{"a":{"max_gap_hours":true}}', '{"a":{"max_gap_hours":24,"allow_idle":"false"}}'])
def test_invalid_watch_fails_explicitly(spec):
    with pytest.raises(SystemExit):
        _parse_capture_watch(spec)


def credentials_env(tmp_path):
    path = tmp_path / "broadcast config.yaml"
    path.write_text("encrypted test fixture")
    return {"MIMIR_BROADCAST_SECRETS_FILE": str(path), "MIMIR_BROADCAST_APP_ID_KEY": "broadcast.id",
            "MIMIR_BROADCAST_APP_SECRET_KEY": "broadcast.secret", "MIMIR_BROADCAST_RECEIVE_ID_KEY": "broadcast.chat"}


def test_credentials_are_decrypted_in_memory_with_configurable_keys(tmp_path):
    from mimir_v8.feishu_broadcast import load_credentials
    env = credentials_env(tmp_path)
    with patch("mimir_v8.feishu_broadcast.subprocess.run") as decrypt:
        decrypt.return_value = subprocess.CompletedProcess([], 0, json.dumps({"broadcast": {
            "id": "test-app", "secret": "private-test-value", "chat": "test-chat"}}), "")
        config = load_credentials(env)
    assert config["app_id"] == "test-app"
    assert config["app_secret"] == "private-test-value"
    assert decrypt.call_args.args[0] == ["sops", "--decrypt", "--output-type", "json", env["MIMIR_BROADCAST_SECRETS_FILE"]]
    assert decrypt.call_args.kwargs["timeout"] > 0


@pytest.mark.parametrize("failure,code", [(FileNotFoundError("secret-sentinel"), "sops_unavailable"),
    (subprocess.TimeoutExpired("secret-sentinel", 1), "sops_failed"),
    (subprocess.CalledProcessError(1, "sops", stderr="secret-sentinel"), "sops_failed")])
def test_decrypt_errors_are_sanitized(tmp_path, failure, code):
    from mimir_v8.feishu_broadcast import DeliveryError, load_credentials
    with patch("mimir_v8.feishu_broadcast.subprocess.run", side_effect=failure):
        with pytest.raises(DeliveryError) as caught:
            load_credentials(credentials_env(tmp_path))
    assert str(caught.value) == code


def test_missing_secrets_never_falls_back_to_hermes_env(tmp_path):
    from mimir_v8.feishu_broadcast import DeliveryError, load_credentials
    with patch("mimir_v8.feishu_broadcast.subprocess.run") as decrypt:
        with pytest.raises(DeliveryError, match="secrets_missing"):
            load_credentials({"MIMIR_BROADCAST_SECRETS_FILE": str(tmp_path / "missing.yaml")})
    decrypt.assert_not_called()


@pytest.mark.parametrize("payload", ["not-json", "[]", "{}", '{"broadcast":{"id":"x","secret":"","chat":"x"}}'])
def test_invalid_decrypted_config_is_rejected(tmp_path, payload):
    from mimir_v8.feishu_broadcast import DeliveryError, load_credentials
    with patch("mimir_v8.feishu_broadcast.subprocess.run", return_value=subprocess.CompletedProcess([], 0, payload, "")):
        with pytest.raises(DeliveryError, match="secrets_invalid"):
            load_credentials(credentials_env(tmp_path))


def response(payload):
    from io import BytesIO
    return contextlib.closing(BytesIO(json.dumps(payload).encode()))


def test_broadcast_success_requires_feishu_business_success():
    from mimir_v8.feishu_broadcast import send_card
    creds = {"app_id": "test-app", "app_secret": "private-test-value", "receive_id": "test-chat"}
    with patch("mimir_v8.feishu_broadcast.load_credentials", return_value=creds), patch(
        "mimir_v8.feishu_broadcast._BROADCAST_OPENER.open", side_effect=[
            response({"code": 0, "tenant_access_token": "test-tenant-token"}),
            response({"code": 0, "data": {"message_id": "test-message"}})]) as http:
        send_card({"elements": []}, {})
    request = http.call_args.args[0]
    assert "receive_id_type=chat_id" in request.full_url
    assert json.loads(request.data)["receive_id"] == "test-chat"
    assert json.loads(request.data)["msg_type"] == "interactive"


@pytest.mark.parametrize("payload", [{"code": 99, "msg": "secret-sentinel"}, {}, {"code": 0}])
def test_http_200_is_not_delivery_success(payload):
    from mimir_v8.feishu_broadcast import DeliveryError, send_card
    with patch("mimir_v8.feishu_broadcast.load_credentials", return_value={"app_id": "a", "app_secret": "s", "receive_id": "r"}), patch(
        "mimir_v8.feishu_broadcast._BROADCAST_OPENER.open", return_value=response(payload)):
        with pytest.raises(DeliveryError, match="auth_failed"):
            send_card({}, {})


@pytest.mark.parametrize("payload", [{"code": 42, "msg": "secret-sentinel"}, {"code": 0},
                                  {"code": 0, "data": []}, {"code": 0, "data": {"message_id": ""}}])
def test_message_response_requires_message_id(payload):
    from mimir_v8.feishu_broadcast import DeliveryError, send_card
    with patch("mimir_v8.feishu_broadcast.load_credentials", return_value={"app_id": "a", "app_secret": "s", "receive_id": "r"}), patch(
        "mimir_v8.feishu_broadcast._BROADCAST_OPENER.open", side_effect=[
            response({"code": 0, "tenant_access_token": "test-token"}), response(payload)]):
        with pytest.raises(DeliveryError, match="send_failed"):
            send_card({}, {})


@pytest.mark.parametrize("failure", [OSError("secret-sentinel"), TimeoutError("secret-sentinel"), ValueError("secret-sentinel")])
def test_http_failures_are_sanitized(failure):
    from mimir_v8.feishu_broadcast import DeliveryError, send_card
    with patch("mimir_v8.feishu_broadcast.load_credentials", return_value={"app_id": "a", "app_secret": "s", "receive_id": "r"}), patch(
        "mimir_v8.feishu_broadcast._BROADCAST_OPENER.open", side_effect=failure):
        with pytest.raises(DeliveryError, match="auth_failed") as error:
            send_card({}, {})
    assert "secret-sentinel" not in str(error.value)


def test_failed_delivery_writes_redacted_tech_support_event(store, capsys):
    from mimir_v8.capture_alert import run
    def fail(card):
        raise RuntimeError("secret-sentinel with message body")
    assert run(store, {"quiet": 24}, send=fail) == 2
    with contextlib.closing(store.connect()) as connection:
        fact = dict(connection.execute("SELECT * FROM facts WHERE domain='tech_support'").fetchone())
        assert connection.execute("SELECT count(*) FROM memory_events WHERE event_type='fact.created'").fetchone()[0] == 1
    assert fact["fact_type"] == "event"
    assert "delivery_failed" in fact["content"]
    assert "secret-sentinel" not in json.dumps(fact) + str(capsys.readouterr())


def test_delivery_and_no_alert_exit_codes(store):
    from mimir_v8.capture_alert import run
    from test_190_capture_check import _ingest
    sent = []
    assert run(store, {"quiet": 24}, send=sent.append) == 1
    assert len(sent) == 1
    _ingest(store, "quiet", "fresh")
    assert run(store, {"quiet": 24}, send=sent.append) == 0
    assert len(sent) == 1
    with contextlib.closing(store.connect()) as connection:
        assert connection.execute("SELECT count(*) FROM facts").fetchone()[0] == 0


def test_failure_to_record_event_is_explicit(store, capsys):
    from mimir_v8.capture_alert import run
    with patch.object(store, "create_fact", side_effect=RuntimeError("secret-sentinel")):
        assert run(store, {"quiet": 24}, send=lambda _: (_ for _ in ()).throw(RuntimeError("secret-sentinel"))) == 3
    assert "event_write_failed" in capsys.readouterr().err


def test_main_requires_explicit_existing_data_directory(tmp_path, monkeypatch, capsys):
    from mimir_v8.capture_alert import main
    monkeypatch.delenv("MIMIR_DATA_DIR", raising=False)
    monkeypatch.delenv("MIMIR_V8_DATA_DIR", raising=False)
    assert main() == 3
    monkeypatch.setenv("MIMIR_DATA_DIR", str(tmp_path))
    assert main() == 3
    assert not (tmp_path / "canonical.db").exists()
    assert "explicit_existing_data_dir_required" in capsys.readouterr().err


def test_main_uses_existing_store_and_sanitizes_check_failures(store, tmp_path, monkeypatch, capsys):
    from mimir_v8.capture_alert import main
    from test_190_capture_check import _ingest
    _ingest(store, "quiet", "fresh")
    monkeypatch.setenv("MIMIR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MIMIR_CAPTURE_WATCH", "quiet=24")
    assert main() == 0
    with patch("mimir_v8.capture_alert.run", side_effect=RuntimeError("secret-sentinel")):
        assert main() == 3
    assert "check_failed" in capsys.readouterr().err


def test_runtime_limit_requires_a_heartbeat_path():
    with pytest.raises(SystemExit, match="invalid watch configuration"):
        _parse_capture_watch('{"quiet":{"max_gap_hours":24,"max_run_gap_hours":0.5}}')


def test_main_reports_invalid_watch_as_check_failure(store, tmp_path, monkeypatch, capsys):
    from mimir_v8.capture_alert import main
    monkeypatch.setenv("MIMIR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MIMIR_CAPTURE_WATCH", "quiet=secret-sentinel")
    with patch("mimir_v8.capture_alert.CanonicalStore") as open_store:
        assert main() == 3
    open_store.assert_not_called()
    output = capsys.readouterr()
    assert "check_failed" in output.err
    assert "secret-sentinel" not in str(output)


def test_shell_uses_repo_sender_and_records_missing_secrets(store, tmp_path):
    env = {**os.environ, "HOME": str(tmp_path), "MIMIR_PYTHON": sys.executable, "PYTHONPATH": str(ROOT),
           "MIMIR_DATA_DIR": str(tmp_path), "MIMIR_CAPTURE_WATCH": "quiet=24",
           "MIMIR_BROADCAST_SECRETS_FILE": str(tmp_path / "missing.yaml")}
    proc = subprocess.run(["bash", str(ROOT / "scripts/capture_check_feishu.sh")], env=env, capture_output=True, text=True)
    assert proc.returncode == 2
    assert "secrets_missing" in proc.stderr
    with contextlib.closing(store.connect()) as connection:
        assert connection.execute("SELECT count(*) FROM facts WHERE domain='tech_support' AND fact_type='event'").fetchone()[0] == 1
