# Mimir Ops（仓内协同入口）

- 跨项目运维骨架与模板：`~/work/ops/`（权威模板入口）
- SSOT/发布-部署映射：`~/work/docs/SSOT_AND_RELEASE_MAP.md`（§3 Mimir）
- 盘点基线：`~/work/docs/MIMIR_SSOT_INVENTORY_2026-11-19.md`

## 本目录用途
- 存放 Mimir 项目特定的运维说明：服务/timer 拓扑、`releases/current` 与 venv/data-dir/token 路径约定（不含密钥值）、release 切换与回滚补充、排障记录。
- 通用流程优先复用 `~/work/ops/` 模板；项目差异在此补充并回链。

## 当前关键点（2026-11-19）
- SSOT（开发）：`~/work/mimir`（GitHub `sandro1123/mimir-memory` `master`，`v1.7.0` 基线；注意本地 EOL 伪修改待清理）
- 1.8.0 候选：`feat/1.8.0@6cacd56`（`~/mimir-1.8.0-dev` / GitHub）
- 生产运行/部署：`~/.hermes/mimir`，`releases/current` 与 `venvs/current` 均指向 `1.9.2-20261125_1215`（两者同名、一起切换，见 RELEASE.md）；`mimir.service`/`mimir-dashboard.service` 及多 timer/worker 运行中
- 待处置（需方案+确认）：systemd unit/drop-in 变更未 reload；生产根仓脏改/无 remote 的治理与分流

## Capture-gap alerting (`mimir-capture-check`)

The repository wrapper runs `python -m mimir_v8.capture_alert`. The read/check-only CLI
`worker capture-check --output feishu` remains compatible. Exit codes: 0 = healthy/idle,
1 = broken and card delivered, 2 = delivery failed with a durable `tech_support/event`,
3 = check or event persistence failed. No plaintext credentials or upstream errors are logged.

### Per-source policy

`MIMIR_CAPTURE_WATCH` accepts legacy `connector=hours,...` or a JSON object. Numeric
entries still check message freshness. Object entries support `max_gap_hours`,
`allow_idle` (boolean), `run_state_file`, and `max_run_gap_hours`. An idle allowance
requires independently verifiable run evidence; it never disables liveness checking.

Defaults: Thor 24 h, Odin/Brokkr 72 h, Jarvis 24 h. Mirasim allows idle with a
30-minute run gap (three nominal 10-minute intervals): a recent successful run with
zero messages is healthy even after seven days without conversation. An error run,
an absent/corrupt run record, or an overdue run is broken even with fresh messages.
For hook-only sources, retain message thresholds until independent run evidence exists.

The Mirasim collector atomically writes only `status`, `finished_at`, `sent_messages`
to the cursor path with suffix `.run.json`, **after** cursor persistence. Both the
collector and default checker honor `MIRASIM_STATE` / `MIRASIM_RUN_STATE`; the collector
also accepts `--run-state`. With a custom watch JSON, point `run_state_file` at that same
file. Dry-runs never refresh it. Fetch failure (including a sleeping/unreachable X1E)
now records `error` and exits nonzero, rather than claiming a successful skip.

### HUGINN & MUNINN credentials (Odin provisioning required)

The registry identifies this app as `feishu-broadcast`. The encrypted credential file
is not supplied by this repository and must not be fabricated. Default runtime path:
`$HOME/fleet/fleet-docs/secrets/deploy/feishu-broadcast.yaml`. `FLEET_DOCS_DIR` changes
the fleet-docs root; `MIMIR_BROADCAST_SECRETS_FILE` overrides the complete path.

| Decrypted dotted key | Key-name override environment variable |
|---|---|
| `feishu_broadcast.app_id` | `MIMIR_BROADCAST_APP_ID_KEY` |
| `feishu_broadcast.app_secret` | `MIMIR_BROADCAST_APP_SECRET_KEY` |
| `feishu_broadcast.receive_id` | `MIMIR_BROADCAST_RECEIVE_ID_KEY` |

Runtime uses `sops --decrypt --output-type json` and keeps plaintext only in process
memory. Odin must encrypt for the deployment recipient allowed by fleet-docs sops
policy; supply `SOPS_AGE_KEY_FILE` via the approved deployment environment as needed.
No secret values belong in this public repository. There is **no** Hermes `.env` fallback.
`MIMIR_BROADCAST_DOMAIN=feishu` (or `lark`) and
`MIMIR_BROADCAST_RECEIVE_ID_TYPE=chat_id` choose the API/recipient type. Defaults target
a chat in the broadcast app's authorized scope. Success requires API code 0 and a
nonempty message ID; missing file, unavailable sops, decryption/auth/send failure all
produce fixed error codes, never response bodies or card content.

### Future deployment prerequisites (not executed by this change)

- Install the matching repository code, wrapper, and collector together; do not keep
  calling a historical production-only `ops/feishu_send.py`.
- Set `MIMIR_DATA_DIR` to the existing service database directory; the wrapper refuses
  to create/fall back to a different empty database. It uses existing
  `CanonicalStore.create_fact` (no schema change) for delivery-failure events.
- Run under the intended identity: `MIMIR_CAPTURE_EVENT_OWNER=thor` by default.
  Ensure that owner is registered with `MIMIR_AGENTS=thor` or the service's existing
  `MIMIR_AGENT_REGISTRY`. No fallback to another agent's identity is performed.
- Provide sops, the approved deployment age key, and the encrypted file/keys above.
  The collector and checker must share a readable heartbeat path. Before the first
  real run the absent heartbeat intentionally reports broken, not idle.
- `MIMIR_PYTHON` optionally selects the interpreter (offline tests); the default remains
  `$MIMIR_HOME/venvs/current/bin/python3`.
- After separate deployment authorization, verify successful empty collection,
  overdue/failed run injection, successful broadcast, and failure-event persistence.
  Roll back code and collector together. No timer/unit or production files were changed.
