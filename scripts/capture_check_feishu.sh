#!/bin/bash
# Repo-owned health check + feishu-broadcast sender. No Hermes .env or external ops code.
# Runtime credentials: sops-encrypted fleet-docs/secrets/deploy/feishu-broadcast.yaml.
# Exit: 0 healthy/idle; 1 broken and delivered; 2 delivery failed (event recorded);
# 3 check/event-write failed. No deployment or service management here.
set -euo pipefail
MIMIR_HOME=${MIMIR_HOME:-$HOME/.hermes/mimir}
PYTHON=${MIMIR_PYTHON:-$MIMIR_HOME/venvs/current/bin/python3}
exec "$PYTHON" -m mimir_v8.capture_alert
