"""H08 replay set — deterministic replay idempotency and isolation.

Trajectories come from tests/fixtures/h08_replay_trajectories.json (all
synthetic). Replaying a trajectory 3x or reordering duplicate deliveries must
not duplicate sources/candidates or promote automatic captures into facts.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.h08_test_support import (
    build_local_client,
    make_owner_token_map,
    session_end_payload,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "h08_replay_trajectories.json"


@pytest.fixture(scope="module")
def trajectories() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["trajectories"]


def _counts(store) -> tuple[int, int, int]:
    with store.connect() as conn:
        sources = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
        candidates = conn.execute("SELECT COUNT(*) FROM candidate_facts").fetchone()[0]
        facts = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
    return sources, candidates, facts


@pytest.mark.parametrize("index", [0, 2], ids=["normal_two_turn", "duplicate_and_out_of_order_events"])
def test_inv03_replaying_trajectory_three_times_is_idempotent(tmp_path, trajectories, index):
    traj = trajectories[index]
    store, client, tokens = build_local_client(tmp_path, make_owner_token_map(["mentor"]))
    headers = {"Authorization": f"Bearer {tokens['mentor']}"}
    payload = session_end_payload(traj)

    first = client.post("/v8/hooks/session-end", json=payload, headers=headers)
    assert first.status_code == 201, first.text
    assert first.json()["idempotent_replay"] is False
    baseline_counts = _counts(store)
    assert baseline_counts == (1, 1, 0)

    for _ in range(traj["expected"]["repeat_count"] - 1):
        again = client.post("/v8/hooks/session-end", json=payload, headers=headers)
        assert again.status_code == 201, again.text
        body = again.json()
        assert body["idempotent_replay"] is True
        assert body["candidate_id"] == first.json()["candidate_id"]
        assert body["source_id"] == first.json()["source_id"]
        assert _counts(store) == baseline_counts


def test_inv03_interleaved_out_of_order_deliveries_do_not_duplicate(tmp_path):
    store, client, tokens = build_local_client(tmp_path, make_owner_token_map(["mentor"]))
    headers = {"Authorization": f"Bearer {tokens['mentor']}"}

    def make_traj(key: str, text: str) -> dict:
        return {
            "connector_type": "external_agent",
            "connector_id": "session-end",
            "session_id": f"sess-{key}",
            "owner_principal": "mentor",
            "memory_mode": "observe",
            "retention_class": "short",
            "messages": [{"role": "user", "content": text}],
            "idempotency_key": key,
        }

    a = session_end_payload(make_traj("h08-interleave-a", "轨迹 A 的合成内容"))
    b = session_end_payload(make_traj("h08-interleave-b", "轨迹 B 的合成内容"))

    # Deliver A, B, then replay A out of order, then A again.
    ra1 = client.post("/v8/hooks/session-end", json=a, headers=headers)
    rb1 = client.post("/v8/hooks/session-end", json=b, headers=headers)
    ra2 = client.post("/v8/hooks/session-end", json=a, headers=headers)
    ra3 = client.post("/v8/hooks/session-end", json=a, headers=headers)
    assert all(r.status_code == 201 for r in (ra1, rb1, ra2, ra3))
    assert ra2.json()["idempotent_replay"] is True
    assert ra3.json()["candidate_id"] == ra1.json()["candidate_id"]
    assert ra1.json()["candidate_id"] != rb1.json()["candidate_id"]
    assert _counts(store) == (2, 2, 0)


def test_inv05_dlp_trajectory_redacts_secret_and_creates_no_facts(tmp_path, trajectories):
    traj = trajectories[1]
    store, client, tokens = build_local_client(tmp_path, make_owner_token_map(["mentor"]))
    headers = {"Authorization": f"Bearer {tokens['mentor']}"}
    payload = session_end_payload(traj)

    for _ in range(traj["expected"]["repeat_count"]):
        resp = client.post("/v8/hooks/session-end", json=payload, headers=headers)
        assert resp.status_code == 201, resp.text

    assert _counts(store) == (1, 1, 0)
    with store.connect() as conn:
        rows = conn.execute("SELECT content_redacted FROM conversation_messages").fetchall()
    assert rows
    assert all("sk-test-not-a-real-secret-0000000001" not in row["content_redacted"] for row in rows)


def test_inv04_replay_key_is_scoped_and_cross_principal_replay_is_rejected(tmp_path):
    store, client, tokens = build_local_client(tmp_path, make_owner_token_map(["mentor", "jarvis"]))
    shared_key = "h08-shared-idempotency-key"

    def payload(owner: str) -> dict:
        return {
            "connector_type": "external_agent",
            "connector_id": "session-end",
            "session_id": f"sess-{owner}",
            "owner_principal": owner,
            "memory_mode": "observe",
            "retention_class": "short",
            "messages": [{"role": "user", "content": f"{owner} 的私有会话内容"}],
            "idempotency_key": shared_key,
        }

    alice_resp = client.post(
        "/v8/hooks/session-end",
        json=payload("mentor"),
        headers={"Authorization": f"Bearer {tokens['mentor']}"},
    )
    assert alice_resp.status_code == 201, alice_resp.text

    # Jarvis attempting to submit an envelope owned by Mentor must be refused.
    jarvis_spoof = client.post(
        "/v8/hooks/session-end",
        json=payload("mentor"),
        headers={"Authorization": f"Bearer {tokens['jarvis']}"},
    )
    assert jarvis_spoof.status_code == 403

    # Same idempotency key reused under another principal is a fail-closed 409
    # conflict (never a cross-principal replay hit); with its own key jarvis succeeds.
    jarvis_collision = client.post(
        "/v8/hooks/session-end",
        json=payload("jarvis"),
        headers={"Authorization": f"Bearer {tokens['jarvis']}"},
    )
    assert jarvis_collision.status_code == 409
    assert _counts(store)[0:2] == (1, 1)

    jarvis_payload = payload("jarvis")
    jarvis_payload["idempotency_key"] = "h08-jarvis-own-idempotency-key"
    jarvis_resp = client.post(
        "/v8/hooks/session-end",
        json=jarvis_payload,
        headers={"Authorization": f"Bearer {tokens['jarvis']}"},
    )
    assert jarvis_resp.status_code == 201, jarvis_resp.text
    assert jarvis_resp.json()["candidate_id"] != alice_resp.json()["candidate_id"]
    assert _counts(store)[0:2] == (2, 2)
