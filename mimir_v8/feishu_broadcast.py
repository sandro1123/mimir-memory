"""Runtime-only sops credentials for the registry's feishu-broadcast notifier.

Never reads Hermes .env, persists plaintext, or includes upstream errors in output.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

ERROR_CODES = frozenset({"secrets_missing", "secrets_invalid", "sops_unavailable", "sops_failed",
                         "auth_failed", "send_failed", "delivery_failed"})


class DeliveryError(RuntimeError):
    def __init__(self, code):
        self.code = code if code in ERROR_CODES else "delivery_failed"
        super().__init__(self.code)


def _lookup(data, key):
    for part in key.split("."):
        if not isinstance(data, dict):
            raise ValueError("invalid key")
        data = data.get(part)
    if not isinstance(data, str) or not data.strip() or data.startswith("ENC["):
        raise ValueError("invalid value")
    return data.strip()


def load_credentials(env=None):
    env = os.environ if env is None else env
    fleet = Path(env.get("FLEET_DOCS_DIR", str(Path.home() / "fleet/fleet-docs"))).expanduser()
    path = Path(env.get("MIMIR_BROADCAST_SECRETS_FILE", str(fleet / "secrets/deploy/feishu-broadcast.yaml"))).expanduser()
    if not path.is_file():
        raise DeliveryError("secrets_missing")
    try:
        decrypted = subprocess.run(["sops", "--decrypt", "--output-type", "json", str(path)],
                                   capture_output=True, text=True, check=True, timeout=30)
    except FileNotFoundError:
        raise DeliveryError("sops_unavailable") from None
    except (OSError, subprocess.SubprocessError):
        raise DeliveryError("sops_failed") from None
    try:
        data = json.loads(decrypted.stdout)
        return {name: _lookup(data, env.get(f"MIMIR_BROADCAST_{name.upper()}_KEY", f"feishu_broadcast.{name}"))
                for name in ("app_id", "app_secret", "receive_id")}
    except (ValueError, TypeError, AttributeError):
        raise DeliveryError("secrets_invalid") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_BROADCAST_OPENER = urllib.request.build_opener(_NoRedirect())


def _post(url, payload, *, code, token=None):
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with _BROADCAST_OPENER.open(request, timeout=15) as response:
            result = json.load(response)
        if not isinstance(result, dict) or type(result.get("code")) is not int or result["code"] != 0:
            raise DeliveryError(code)
        return result
    except (OSError, ValueError, TypeError, urllib.error.URLError):
        raise DeliveryError(code) from None


def send_card(card, env=None):
    env = os.environ if env is None else env
    credentials = load_credentials(env)
    bases = {"feishu": "https://open.feishu.cn", "lark": "https://open.larksuite.com"}
    base = bases.get(env.get("MIMIR_BROADCAST_DOMAIN", "feishu"))
    receive_type = env.get("MIMIR_BROADCAST_RECEIVE_ID_TYPE", "chat_id")
    if not base or receive_type not in {"chat_id", "open_id", "union_id", "user_id", "email"}:
        raise DeliveryError("secrets_invalid")
    auth = _post(f"{base}/open-apis/auth/v3/tenant_access_token/internal",
                 {key: credentials[key] for key in ("app_id", "app_secret")}, code="auth_failed")
    token = auth.get("tenant_access_token")
    if not isinstance(token, str) or not token.strip():
        raise DeliveryError("auth_failed")
    result = _post(f"{base}/open-apis/im/v1/messages?receive_id_type={receive_type}",
                   {"receive_id": credentials["receive_id"], "msg_type": "interactive",
                    "content": json.dumps(card, ensure_ascii=False)}, code="send_failed", token=token)
    data = result.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("message_id"), str) or not data["message_id"].strip():
        raise DeliveryError("send_failed")
