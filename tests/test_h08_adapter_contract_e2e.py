"""H08 adapter contract set — live server contract checks (local TestClient only).

Covers Adapter Contract backward compatibility (INV-07) and end-to-end
requests produced by claude-code, codex, Mirasim, pi, and the Hermes plugin
against a real local FastAPI app on a temporary SQLite database.
"""
from __future__ import annotations

import importlib.util
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from mimir_v8.adapters.hooks_a_tier import build_session_end_payload
from mimir_v8.adapters.registry import get_registry
from tests.h08_test_support import build_local_client

ROOT = Path(__file__).resolve().parents[1]


def _load_mirasim_module():
    spec = importlib.util.spec_from_file_location(
        "h08_mirasim_collector", ROOT / "adapters" / "mirasim" / "collector.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── INV-07: Adapter Contract backward compatibility ────────────────────

def test_inv07_builtin_adapter_specs_keep_required_fields_and_defaults():
    registry = get_registry()
    for adapter_id in ("claude-code", "codex"):
        spec = registry.require(adapter_id)
        data = asdict(spec)
        required = {
            "adapter_id", "display_name", "version", "tier", "status",
            "capabilities", "default_memory_mode", "default_retention_class",
        }
        assert required <= set(data)
        assert spec.hooks_start.path == "/v8/hooks/session-start"
        assert spec.hooks_start.method == "GET"
        assert spec.hooks_end.path == "/v8/hooks/session-end"
        assert spec.hooks_end.method == "POST"
        assert spec.default_memory_mode == "observe"

    # Pre-1.8 payload keys must remain present; optional additions (e.g.
    # retention_class) must have valid defaults.
    payload = build_session_end_payload(
        connector_type="external_agent",
        connector_id="contract-test",
        session_id="s-1",
        owner_principal="mentor",
        messages=[{"role": "user", "content": "hi"}],
        idempotency_key="contract-k1",
    )
    pre_1_8_keys = {
        "connector_type", "connector_id", "session_id", "owner_principal",
        "memory_mode", "messages", "idempotency_key",
    }
    assert pre_1_8_keys <= set(payload)
    assert payload["memory_mode"] == "observe"


@pytest.mark.parametrize("adapter_id", ["claude-code", "codex"])
def test_adapter_declared_routes_exist_on_real_server_and_work_e2e(tmp_path, adapter_id):
    """Contract check: spec's declared method+path really exist on the API."""
    store, client, tokens = build_local_client(
        tmp_path / adapter_id, {"mentor": "tok-mentor"}
    )
    spec = get_registry().require(adapter_id)
    headers = {"Authorization": f"Bearer {tokens['mentor']}"}

    # Confirm declared routes respond (not 404/405).
    routes = {(r.path, m) for r in client.app.routes for m in getattr(r, "methods", set())}
    assert (spec.hooks_start.path, spec.hooks_start.method) in routes
    assert (spec.hooks_end.path, spec.hooks_end.method) in routes

    start = client.get(spec.hooks_start.path, headers=headers)
    assert start.status_code == 200, start.text
    assert start.json()["principal_id"] == "mentor"

    payload = build_session_end_payload(
        connector_type="external_agent",
        connector_id=f"{adapter_id}-bridge",
        session_id=f"{adapter_id}-s1",
        owner_principal="mentor",
        messages=[
            {"role": "user", "content": f"{adapter_id} 契约端到端合成消息"},
            {"role": "assistant", "content": "收到"},
        ],
        idempotency_key=f"{adapter_id}-idem-1",
        adapter_id=adapter_id,
    )
    end1 = client.post(spec.hooks_end.path, json=payload, headers=headers)
    end2 = client.post(spec.hooks_end.path, json=payload, headers=headers)
    assert end1.status_code == 201 and end2.status_code == 201
    assert end2.json()["idempotent_replay"] is True
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0


def test_mirasim_collector_envelopes_pass_real_ingestion_contract(tmp_path, monkeypatch):
    """Mirasim build_envelopes output sent to its real endpoint passes schema,
    owner checks and replay dedup."""
    mc = _load_mirasim_module()
    monkeypatch.setattr(mc, "OWNER", "mentor")
    monkeypatch.setattr(mc, "OWNER_NAME", "mentor", raising=False)

    store, client, tokens = build_local_client(tmp_path, {"mentor": "tok-mirasim"})
    picked = [
        {"seq": 1, "ts": "2026-12-27T10:00:00+00:00", "by": "usr_1", "name": "user",
         "text": "Mirasim 房间第一条合成消息"},
        {"seq": 2, "ts": "2026-12-27T10:01:00+00:00", "by": "ai-matrix", "name": "agent",
         "text": "Mirasim 房间回复"},
    ]
    envelopes = mc.build_envelopes("room-h08", picked, {"usr_1": "user", "ai-matrix": "assistant"})
    payloads = [env for env, _ in envelopes if env is not None]
    assert payloads, "mirasim build_envelopes produced no envelope for two messages"

    # Monkeypatch urlopen used by mc.post to hit our local TestClient.
    class _Resp:
        def __init__(self, data):
            self._data = json.dumps(data).encode()

        def read(self):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=30):
        path = request.full_url.split("8456")[-1] if "8456" in request.full_url else request.full_url
        if path.startswith("http"):
            path = "/" + path.split("/", 3)[-1]
        body = json.loads(request.data.decode())
        headers = dict(request.header_items())
        headers.pop("Content-length", None)
        resp = client.request(request.get_method(), path, json=body, headers=headers)
        assert resp.status_code in (200, 201), (resp.status_code, resp.text)
        return _Resp(resp.json())

    monkeypatch.setattr(mc.urllib.request, "urlopen", fake_urlopen)
    r1 = mc.post("http://127.0.0.1:8456", tokens["mentor"], payloads[0])
    r2 = mc.post("http://127.0.0.1:8456", tokens["mentor"], payloads[0])
    assert r1["source_id"] == r2["source_id"]
    assert r2["idempotent_replay"] is True
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0


def test_pi_plugin_session_end_shape_works_and_replays_idempotently(tmp_path):
    """Payload shape emitted by adapters/pi/mimir.ts line 92-97."""
    store, client, tokens = build_local_client(tmp_path, {"mentor": "tok-pi"})
    payload = {
        "connector_type": "external_agent",
        "connector_id": "mentor-bridge",
        "session_id": "pi-sid-001",
        "owner_principal": "mentor",
        "memory_mode": "observe",
        "retention_class": "short",
        "messages": [
            {"role": "user", "content": "pi turn user"},
            {"role": "assistant", "content": "pi turn assistant"},
        ],
        "idempotency_key": "mentor:pi-sid-001:deadbeefcafe1234",
    }
    headers = {"Authorization": f"Bearer {tokens['mentor']}"}
    r1 = client.post("/v8/hooks/session-end", json=payload, headers=headers)
    r2 = client.post("/v8/hooks/session-end", json=payload, headers=headers)
    assert r1.status_code == 201 and r2.status_code == 201
    assert r2.json()["idempotent_replay"] is True
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0


def test_hermes_plugin_remember_and_query_routes_pass_real_contract(tmp_path):
    """Paths/fields called by hermes-plugin mimir_remember / mimir_search."""
    store, client, tokens = build_local_client(tmp_path, {"mentor": "tok-hermes"})
    headers = {"Authorization": f"Bearer {tokens['mentor']}"}
    remember_body = {
        "content": "Hermes 插件契约测试记忆",
        "owner_principal": "mentor",
        "domain": "personal",
        "fact_type": "user_pref",
        "idempotency_key": "plugin-remember:h08-contract",
    }
    r1 = client.post("/v8/learning/remember", json=remember_body, headers=headers)
    r2 = client.post("/v8/learning/remember", json=remember_body, headers=headers)
    assert r1.status_code in (200, 201), r1.text
    assert r2.status_code in (200, 201), r2.text
    assert r1.json().get("candidate_id") == r2.json().get("candidate_id")

    search = client.post(
        "/v8/query", json={"text": "Hermes 插件", "limit": 5, "depth": "deep"}, headers=headers
    )
    assert search.status_code == 200, search.text
    assert "results" in search.json()
    assert search.json().get("recall_verdict") in ("found", "not_found", "degraded")
    with store.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0
