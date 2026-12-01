"""Capture check and broadcast wrapper: exit 0 healthy, 1 delivered, 2/3 failed."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .capture_health import capture_gap_check, parse_capture_watch
from .feishu_broadcast import DeliveryError, send_card
from .schema import CreateFact
from .store import CanonicalStore


def run(store, watch=None, *, send=None, owner="thor"):
    result = capture_gap_check(store, watch, output="feishu")
    # Content-free diagnostics; never echo cards, decrypted config, or HTTP errors.
    print(json.dumps({"command": "capture-check", "status": result["status"],
                      "checked": len(result["connectors"]), "broken": len(result["stale"])}))
    if result["status"] == "ok":
        return 0
    try:
        (send or send_card)(result["feishu_card"]["card"])
    except Exception as exc:  # noqa: BLE001 - sender boundary; never serialize exceptions
        code = exc.code if isinstance(exc, DeliveryError) else "delivery_failed"
        print(f"capture-alert: {code}", file=sys.stderr)
        try:
            store.create_fact(CreateFact(
                content=f"Mímir capture-gap alert delivery failed; notifier=feishu-broadcast; reason={code}.",
                owner_principal=owner, domain="tech_support", fact_type="event",
                visibility="shared", egress_policy="local_only", source_kind="capture-alert"),
                actor_principal=owner)
        except Exception:  # noqa: BLE001 - durable event failure must change exit status
            print("capture-alert: event_write_failed", file=sys.stderr)
            return 3
        return 2
    return 1


def main():
    directory = os.environ.get("MIMIR_DATA_DIR", "").strip() or os.environ.get("MIMIR_V8_DATA_DIR", "").strip()
    if not directory or not (Path(directory) / "canonical.db").is_file():
        print("capture-alert: explicit_existing_data_dir_required", file=sys.stderr)
        return 3
    try:
        watch = parse_capture_watch(os.environ.get("MIMIR_CAPTURE_WATCH", ""))
        return run(CanonicalStore(Path(directory) / "canonical.db"), watch,
                   owner=os.environ.get("MIMIR_CAPTURE_EVENT_OWNER", "thor"))
    except (Exception, SystemExit):  # noqa: BLE001 - parser exits also represent check failures
        print("capture-alert: check_failed", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
