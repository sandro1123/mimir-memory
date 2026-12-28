# G03 新 peer 默认收紧到 v2（拒绝静默 v1 回退）设计

- 日期：2026-12-28
- 目标版本：1.11.0
- 状态：Draft for review（待先生确认后实现）
- 同时包含一项纯文档调整：将 K01–K04 运维面板从 1.11.0 顺延到 1.12.0（已获先生方向同意，在此一并落文档）

## 1. 问题（已核实最新 master）

G03 已落地 `register_peer_v2` 和按收件人 ECDH 加密的 `export_events` v2 分支，并加了 v1 降级 WARNING 告警。但仍有两处默认允许不安全的 v1 对称密钥路径：

1. `register_peer(node_id, public_key)`：旧对称握手，注册的 `"public_key"` 实为**共享对称密钥**，且 `protocol_version` 默认 1。
2. `export_events(to_peer=...)`：对**未注册**或 `protocol_version != 2` 的收件人，**静默回退**用发送者自己的 Fernet key 加密并返回 `envelope_version: 1`（代码注释明写“未注册时退化为 v1”）。任何曾与发送方握过手的人均持有同一把 key，可解密给第三方的密文。

现场暴露面核实：`FederationService` **未挂载到 HTTP API**（`mimir_v8/api.py` 无引用）；`register_peer` 仅在 5 个测试文件与 `scripts/federation_node_n100.py`、`scripts/federation_node_laptop.py`、`scripts/federation_sandbox.py` 中被调用。因此收紧只影响本地 Python/脚本调用，不改变线上 HTTP 接口。

## 2. 目标与不做项

**目标**
- 新登记或发送 federation 信封时，默认只走 v2；拒绝静默降级到共享密钥 v1。
- 保留显式 legacy 逃生门，供未迁移的旧节点在过渡期内人工开启使用（带 WARNING）。
- 将 K01–K04 顺延到 1.12.0 的变更同步写进 `docs/ROADMAP.md`，避免后续误以为 1.11.0 仍含面板。

**不做**
- 不删除 v1 代码（保留显式兼容窗口），不强制已登记在库的旧 `protocol_version=1` 记录立刻重注册（它们默认不能再收到新 v1 导出，除非发件方显式开 legacy 开关）。
- 不做逐事件签名或 v1 硬编码日期截止（这些仍留给 1.19.0 G3 终检，或后续单独排期）。
- 不改 schema 结构、不加迁移。

## 3. 方案与取舍

**推荐方案：显式 legacy 参数 + 默认 fail-closed**
1. `register_peer(..., *, allow_legacy_v1: bool = False)`：
   - 默认（False）直接抛出 `FederationError`，错误信息提示使用 `register_peer_v2`；只有显式传 `allow_legacy_v1=True` 才登记 v1 peer 并打 WARNING 日志。
2. `export_events(..., to_peer: str, allow_legacy_v1: bool = False)`：
   - 收件人已登记为 v2：正常走 v2 收件人 ECDH（不受影响）。
   - 收件人未注册或协议版本非 2：默认抛出 `FederationError`（未注册 v2 / 不支持 v1 降级），**不再返回 `envelope_version: 1` 信封**；只有显式传 `allow_legacy_v1=True` 才走旧 Fernet 导出并打 WARNING。
3. `ingest_envelope`：v1 入站保留现有逻辑与降级 WARNING（保证开了 legacy 的发件方发来的包仍能解；未开 legacy 的发件方根本发不出 v1）。不额外禁止入库已存在的旧 v1 兼容测试路径。
4. 现有测试与脚本适配：
   - 5 个测试文件里专门测 v1 行为的用例改为显式传 `allow_legacy_v1=True`，验证兼容路径仍按原样工作；并新增“默认抛错”的反向测试。
   - `scripts/federation_node_n100.py`、`federation_node_laptop.py`、`federation_sandbox.py` 若是用于 v1 演示/旧节点部署：改为默认使用 `register_peer_v2` + `identity_keys` 公钥导出交换；或若定位就是 v1 演示脚本，显式加 `--legacy-v1` 命令行旗标才走 v1（推荐加旗标，默认 v2）。

备选方案：
- 直接删除 `register_peer`：破坏性太强，旧测试与过渡期无法使用，不推荐。
- 只加环境变量开关（如 `MIMIR_FEDERATION_LEGACY_V1=1`）：参数比环境变量更显式、更容易在单元测试和代码审查中发现，推荐参数（如需也可同时识别环境变量作为部署默认，但显式参数优先；本版只上参数，最简）。

## 4. 验收标准

1. 默认调用 `register_peer("x", key)` 抛 `FederationError`；`allow_legacy_v1=True` 时成功且打 WARNING。
2. 默认 `export_events(to_peer="未注册")` 和对仅 v1 注册的收件人调用 `export_events` 均抛 `FederationError`；显式 `allow_legacy_v1=True` 时返回 v1 信封且 ingest 能解开。
3. v2 已登记 peer 的 export/ingest 完全不受影响；新测试验证默认导出不再产生 `envelope_version == 1`。
4. 三个 federation 脚本默认使用 v2 交换（或需显式 `--legacy-v1` 才允许 v1），脚本内部自洽可运行。
5. `docs/ROADMAP.md` 将 K01–K04 从 1.11.0 移到 1.12.0，并注明原因（优先发布安全加固，避免面板扩大 1.11.0 范围）。
6. 联邦相关测试套件全绿，quick gate 与 CI 6 项全绿；无 schema 迁移。

## 5. 实施与回滚

- 独立 worktree `feat/g03-default-v2-fail-closed`，TDD 先写默认拒绝与显式放行测试，再改实现与脚本，同步 ROADMAP。
- 纯代码层开关调整，回滚即 revert 对应 PR；不触碰生产数据库。
