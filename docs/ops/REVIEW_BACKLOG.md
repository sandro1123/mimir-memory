# 人工审核积压（review-backlog）

1.9.1 起。处理治理转入 `human_review` 的候选。`list` 只读，`apply` 默认演练。

## 运行方式

用 `scripts/review_backlog.sh`。它从 `mimir.service` 的 ExecStart 读出 `--data-dir` 和
`--token-file`，再用生产 release 与 venv 运行 worker，所以读的一定是 API 正在用的库：

```bash
~/work/mimir/scripts/review_backlog.sh list
```

直接运行 worker 时必须设 `MIMIR_DATA_DIR`，且该目录下要已有 `canonical.db`，否则非零退出
（1.10 起）。不再回退到 `~/.hermes/mimir/data`：那是 11-16 后不再更新的旧库，1.9.x 曾因此
显示「积压 0 条」，而生产库实际有 244 条。下文的 `review-backlog` 均指这个脚本。

## 查看

```bash
review-backlog list                          # 汇总 + 最老的 50 条
review-backlog list --bridge-noise           # 只看原始桥接元数据
review-backlog list --owner odin --older-than 7d
review-backlog list --reason-code duplicate_gate --json
```

原因码：`duplicate_gate`（判重拦截）、`high_risk`、`llm_unavailable`、
`low_confidence_noise`（LLM 判无价值但置信度低）、`needs_human_confirmation`、`other`、`unspecified`。原因取候选自身的 `review_reason`，为空时取最近一条治理决定的 reason。

## 批量处理

```bash
# 审阅人取自 token，不取自命令行（1.9.2）；脚本已从 mimir.service 带上注册表，只需给 token
AUTH="--token-file ~/.hermes/mimir/secrets/clients/thor.token"
# 先演练（不写库），确认清单
review-backlog apply $AUTH --bridge-noise --action reject --reason "原始桥接元数据，非用户内容"
# 确认无误后加 --execute
review-backlog apply $AUTH --bridge-noise --action reject --reason "原始桥接元数据，非用户内容" --execute
# 按 id
review-backlog apply $AUTH --ids <id1>,<id2> --action approve --reason "用户 2026-11-25 批准：…" --execute
```

- 必须给 `--reason`，并出示审阅人 token：`--registry`（或 `MIMIR_V8_TOKEN_FILE`）指向 API 用的
  哈希注册表，`--token-file`（或 `MIMIR_REVIEW_TOKEN`）给 token。**审阅人就是 token 的 principal**，
  且必须有 `review` scope；`--actor` 只是可选断言，与 token 不符即拒绝。这样本机进程无法再冒用
  别的身份写审核决定（1.9.1 曾把 thor 执行的清理记在 mentor 名下）。
- 当前有 `review` 的身份：`thor`（执行用户批准的审核）、`mentor`、`admin`。`--reason` 应写明
  用户批准的时间和原话，审计据此区分「谁批准」与「谁执行」。`service:*` 批准不会把事实标为 confirmed。
- 不带 `--ids` 又没有任何筛选时拒绝执行，防止误清整个积压。
- approve 会立即 commit 成事实；reject 只改候选状态。都写 `memory_events` 与审计。
- 单条失败不影响其余；有任何失败 exit 1。重复执行同一批：已处理的不在积压里，会报失败而不是重复写入。
- confidential / restricted 候选的预览一律遮蔽，其余经 `redact_text`。

## 生产注意

执行 `--execute` 前先备份 `canonical.db`，并在演练输出里逐条确认。
