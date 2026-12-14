"""Capture health: message freshness and independently verified collector liveness."""
from __future__ import annotations

import contextlib
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

from .config import MimirPaths

CAPTURE_WATCH_DEFAULT = {"thor-bridge": 24.0, "odin-bridge": 72.0,
                         "hermes-jarvis-profile": 24.0, "brokkr-bridge": 72.0,
                         "mirasim-x1e": {"max_gap_hours": 24.0, "allow_idle": True,
                                         "max_run_gap_hours": 0.5}}


def _positive_hours(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("threshold must be a number")
    if not math.isfinite(value) or value <= 0:
        raise ValueError("threshold must be finite and positive")
    return float(value)


def validate_watch(watch):
    if not isinstance(watch, dict):
        raise ValueError("watch must be an object")
    for name, value in watch.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("connector must be nonempty")
        if not isinstance(value, dict):
            _positive_hours(value)
            continue
        if set(value) - {"max_gap_hours", "allow_idle", "run_state_file", "max_run_gap_hours"}:
            raise ValueError("unknown watch option")
        _positive_hours(value.get("max_gap_hours", 24))
        if not isinstance(value.get("allow_idle", False), bool):
            raise ValueError("allow_idle must be boolean")
        path = value.get("run_state_file")
        if path is not None and (not isinstance(path, str) or not path.strip()):
            raise ValueError("run_state_file must be a path")
        if (value.get("allow_idle") or "max_run_gap_hours" in value) and not path:
            raise ValueError("run health options require run_state_file")
        if path or "max_run_gap_hours" in value:
            _positive_hours(value.get("max_run_gap_hours", value.get("max_gap_hours", 24)))
    return watch


def default_watch():
    cursor = Path(os.environ.get("MIRASIM_STATE") or MimirPaths.from_env().home / "state/mirasim_cursor.json")
    run_state = os.environ.get("MIRASIM_RUN_STATE", str(cursor.with_suffix(".run.json")))
    return {**CAPTURE_WATCH_DEFAULT, "mirasim-x1e": {**CAPTURE_WATCH_DEFAULT["mirasim-x1e"],
                                                  "run_state_file": run_state}}


def parse_capture_watch(spec):
    try:
        if (spec or "").lstrip().startswith("{"):
            return validate_watch(json.loads(spec))
        watch = {}
        for item in (spec or "").split(","):
            name, sep, hours = item.strip().partition("=")
            if name.strip():
                watch[name.strip()] = float(hours) if sep else 24.0
        return validate_watch(watch)
    except (ValueError, TypeError):
        raise SystemExit("capture-check: invalid watch configuration") from None


def _age(raw, now):
    try:
        ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        hours = (now - ts).total_seconds() / 3600
        return hours if hours >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _run_health(config, now):
    try:
        data = json.loads(Path(config["run_state_file"]).expanduser().read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("status") not in {"ok", "error"}:
            return "run_unavailable"
        if data["status"] == "error":
            return "run_failed"
        count = data.get("sent_messages")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            return "run_unavailable"
        age = _age(data.get("finished_at"), now)
        if age is None:
            return "run_unavailable"
        threshold = config.get("max_run_gap_hours", config.get("max_gap_hours", 24))
        return "run_overdue" if age > threshold else None
    except (OSError, ValueError, TypeError):
        return "run_unavailable"


def _entry(name, value, raw, now):
    config = value if isinstance(value, dict) else {"max_gap_hours": value}
    threshold = config.get("max_gap_hours", 24)
    gap = _age(raw, now) if raw else None
    reason = _run_health(config, now) if config.get("run_state_file") else None
    messages_stale = gap is None or gap > threshold
    if not reason and messages_stale and not config.get("allow_idle", False):
        reason = "messages_stale"
    state = "broken" if reason else "idle" if messages_stale else "fresh"
    return {"connector_id": name, "last_ingested_at": raw,
            "gap_hours": round(gap, 1) if gap is not None else None,
            "max_gap_hours": threshold, "allow_idle": config.get("allow_idle", False),
            "state": state, "reason": reason, "stale": reason is not None}


def capture_gap_check(store, watch=None, now=None, output="json"):
    watch = validate_watch(watch or default_watch())
    now = now or datetime.now(timezone.utc)
    placeholders = ",".join("?" for _ in watch)
    with contextlib.closing(store.connect()) as connection:
        last = dict(connection.execute(
            f"SELECT connector_id, max(ingested_at) FROM conversation_sources"
            f" WHERE connector_id IN ({placeholders}) GROUP BY connector_id", tuple(watch)).fetchall())
    connectors = [_entry(name, value, last.get(name), now) for name, value in sorted(watch.items())]
    stale = [entry for entry in connectors if entry["stale"]]
    result = {"command": "capture-check", "checked_at": now.isoformat(),
              "status": "error" if stale else "ok", "stale": stale, "connectors": connectors}
    if output == "feishu" and stale:
        result["feishu_card"] = {"card": _card(stale)}
    return result


def _card(stale):
    labels = {"run_failed": "采集任务失败", "run_overdue": "采集任务连续未运行",
              "run_unavailable": "采集运行状态不可用"}
    lines = []
    for entry in stale:
        description = labels.get(entry["reason"])
        if description is None:
            description = (f"已 {entry['gap_hours']} 小时没有新对话（阈值 {entry['max_gap_hours']:g} 小时）"
                           if entry["gap_hours"] is not None else "从未收到对话")
        lines.append(f"- {entry['connector_id']}：{description}")
    return {"header": {"template": "red", "title": {"tag": "plain_text", "content": "Mímir 捕获断流"}},
            "elements": [{"tag": "markdown", "content": "\n".join(lines)}]}
