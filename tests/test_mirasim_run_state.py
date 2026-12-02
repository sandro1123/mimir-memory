"""Collector CLI writes only a sanitized completed-run heartbeat, never on dry-run."""
import json
import subprocess
from unittest.mock import patch

import pytest

from test_mirasim_collector import mc


@pytest.fixture
def run_args(tmp_path):
    chat = tmp_path / "chat"
    (chat / "rooms").mkdir(parents=True)
    token = tmp_path / "token"
    token.write_text("private-test-token")
    return ["--local-chat", str(chat), "--token-file", str(token), "--state", str(tmp_path / "cursor.json")]


def state(tmp_path):
    return json.loads((tmp_path / "cursor.run.json").read_text())


def test_empty_success_records_healthy_run(run_args, tmp_path):
    assert mc.main(run_args) == 0
    assert state(tmp_path)["status"] == "ok"
    assert state(tmp_path)["sent_messages"] == 0
    assert state(tmp_path)["finished_at"]
    assert set(state(tmp_path)) == {"status", "finished_at", "sent_messages"}


def test_dry_run_does_not_refresh_heartbeat(run_args, tmp_path):
    path = tmp_path / "cursor.run.json"
    path.write_text('old-state')
    assert mc.main([*run_args, "--dry-run"]) == 0
    assert path.read_text() == 'old-state'


@pytest.mark.parametrize("where", ["token", "fetch", "collect", "cursor", "partial"])
def test_failure_writes_error_without_sensitive_data(run_args, tmp_path, where):
    args = run_args
    if where == "token":
        (tmp_path / "token").unlink()
    if where == "fetch":
        args = run_args[2:]
    target = {"fetch": "fetch", "collect": "collect", "cursor": "save_cursor", "partial": "collect", "token": "fetch"}[where]
    side_effect = subprocess.CalledProcessError(1, "secret-sentinel") if where == "fetch" else OSError("secret-sentinel")
    kwargs = {"return_value": {"failed": [{"error": "secret-sentinel"}], "sent_messages": 1}} if where == "partial" else {"side_effect": side_effect}
    with patch.object(mc, target, **kwargs):
        assert mc.main(args) != 0
    assert state(tmp_path)["status"] == "error"
    assert "secret-sentinel" not in json.dumps(state(tmp_path))
    assert "private-test-token" not in json.dumps(state(tmp_path))


@pytest.mark.parametrize("contents", ["[]", "null"])
def test_invalid_cursor_records_error_and_does_not_leak_details(run_args, tmp_path, contents, capsys):
    (tmp_path / "cursor.json").write_text(contents)
    assert mc.main(run_args) == 2
    assert state(tmp_path)["status"] == "error"
    assert "Traceback" not in str(capsys.readouterr())


def test_unexpected_collector_failure_replaces_prior_success(run_args, tmp_path, capsys):
    assert mc.main(run_args) == 0
    with patch.object(mc, "collect", side_effect=RuntimeError("secret-sentinel")):
        assert mc.main(run_args) == 2
    assert state(tmp_path)["status"] == "error"
    assert "secret-sentinel" not in str(capsys.readouterr())


def test_run_state_path_is_configurable(run_args, tmp_path):
    path = tmp_path / "custom.json"
    assert mc.main([*run_args, "--run-state", str(path)]) == 0
    assert json.loads(path.read_text())["status"] == "ok"


def test_heartbeat_write_failure_cannot_report_success(run_args, tmp_path):
    with patch.object(mc.os, "replace", side_effect=OSError("secret-sentinel")):
        assert mc.main(run_args) != 0
    assert not (tmp_path / "cursor.run.json").exists()
