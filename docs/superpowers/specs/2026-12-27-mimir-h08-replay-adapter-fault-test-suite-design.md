# H08 回放、适配器与故障注入测试集设计

- 日期：2026-12-27
- 目标版本：1.11.0（路线图 1.11.0 重点项 H08）
- 状态：Draft for review（待先生确认后进入实现）
- 依据：
  - `docs/ROADMAP.md` 1.11.0「H08 落地已设计的回放/适配器/故障注入测试集」
  - `docs/INVARIANTS.md`（INV-01~08、CI 门禁矩阵、故障注入矩阵）
  - `docs/plans/2026-11-19-mimir-eval-observability-baseline.md` §2.2（回放集 / 适配器集 / 故障注入集定义）
  - `docs/superpowers/specs/2026-04-11-mimir-1.8-agent-adapter-and-memory-source-extensibility-design.md` §4（Adapter Contract）

## 1. 问题与现状（已现场核实）

路线图写的是“落地**已设计**的测试集”，对应上面三份文档中已写明、但一直没有作为一个成体系套件落地的测试要求。2026-12-27 对最新 `master`（`3a13391`）核查发现：

1. **散点测试多、成体系套件缺**：
   - 幂等回放已有 `test_p34_hooks_session_end.py`、`test_hooks_integration.py` 等单点验证；
   - 故障注入已有 `test_retention_fail_closed.py`、`test_p37_projector_recovery.py`、`test_p46_resilience_tier.py` 等分散用例；
   - 权限已有 `test_197`~`test_200` 系列。
2. **真正的三个缺口**：
   - **回放集（Replay）**：没有一份固定的、**脱敏合成**的摄入轨迹数据集（含 session_id、幂等键、多轮事件顺序），能一键回放并同时断言「幂等 + verdict + 账本不重复」。现有测试是各写各的内联 payload，不能复用为回归基准。
   - **适配器集（Adapter）**：`mimir_v8/adapters/registry.py` 的内置契约只覆盖 `claude-code` 和 `codex`（均走 hook 绑定），现有 `test_adapter_registry.py` 只测注册表和 payload 构造函数，**没有真正打到 HTTP 端点的端到端契约验证**；而仓库实际在跑的 `adapters/claude-code`、`adapters/mirasim`、`adapters/pi`、`adapters/hermes-skill`（Hermes 插件）并没有统一的端到端契约对照。
   - **故障注入集**：`INVARIANTS.md` §2.2 的 4 个规定场景（账本写失败后删除、向量/FTS/图通道部分失效、投影器落后/死信、重复/乱序投递）和 §1 的 INV-05（自动记忆绕过治理直转 facts）没有按不变量编号成组钉死，CI 缺一个能一眼核对「INV-01~07 每条不变量由哪几个测试保护」的入口。

## 2. 目标（Goals）

1. 建立**合成、脱敏、入库安全**的回放轨迹集（固定 JSON fixture，无真实生产对话/凭据），验证重复回放、乱序回放与重启后回放均满足幂等（INV-03）且不产生重复 canonical fact（INV-05）。
2. 建立**适配器契约端到端测试**：覆盖内置 `claude-code`/`codex` hook 路径、`session_end` payload 契约（INV-07 向后兼容快照），并为 `adapters/` 下现役采集器（claude-code hook、mirasim collector、pi/hermes 契约形状）各提供至少 1 条打到本地临时服务/临时库的端到端 ingest→candidate→幂等重放用例，绝不直连生产 8456。
3. 建立**按不变量编号的故障注入测试模块**，显式覆盖 `INVARIANTS.md` §2.2 四项 + INV-05：
   - INV-01：删除/归档路径在账本写入失败时目标仍存活、不静默成功；
   - INV-02：向量或 FTS 单通道失效时召回返回 `degraded` 和 reason，绝不伪装 `found`/`not_found`；
   - INV-03：同一幂等键/同一轨迹重复与乱序投递不产生重复副作用；
   - INV-04：跨 principal / 跨租户（含隔离 principal）读写与回放重放均被拒或过滤；
   - 投影器落后/死信时 `/v8/ready` 或状态面显式暴露非 ready，不假装健康；
   - INV-05：自动采集/session_end 产物只进 candidate，绝不直写 canonical `facts`。
4. 在 `docs/INVARIANTS.md` 增加一张「不变量 → 测试文件::用例」对照表，作为后续改动的防稀释索引，并接入常规 pytest / CI。

## 3. 不做（Non-goals）

- **不修改生产行为或修复测试中顺带发现的新产品缺陷**：若故障注入暴露出真实 bug，单独开 issue/PR 走方案确认，本 PR 不顺手改业务逻辑（测试先用 `xfail(strict=True)` 或经确认的最小钉住方式标注，绝不写成假绿断言）。
- **不引入真实生产数据或对话样本**：所有回放轨迹均为手写合成文本，提交前过 `release_scan.py` 与秘密扫描。
- **不接外部大模型、不连生产 8456/向量库**：全部用本地临时 SQLite、FTS 与可替换的假 embedder / fake LLM。
- **不改 schema、不加迁移、不改 Adapter Contract 字段定义**：INV-07 只做当前契约的向后兼容快照/必填字段校验。
- **不做 K01–K04 运维面板 UI，也不做 H10 之后的告警通知渠道改动**。
- 不把 `adapters/` 外部客户端进程全部重写成新框架，只测它们实际产出的 payload/协议契约。

## 4. 备选方案与取舍（Approaches）

| 方案 | 做法 | 取舍 |
|:--|:--|:--|
| **A. 分层补齐缺口套件（推荐）** | 3 个新测试模块（回放集、适配器端到端契约、按 INV 编号的故障注入）+ 1 份合成 fixture + `INVARIANTS.md` 索引表；已有单测不搬不动 | 改动纯增量、无回归搬迁风险、每个不变量可独立验收；约 30–45 个用例 |
| B. 统一收编重写所有现有测试 | 把现有 `test_hooks_*`、权限、retention 测试全搬进新目录 | diff 大、易引入测试隔离问题，违背「一个 PR 一件事」，不推荐 |
| C. 只补一个大的 `test_h08.py` | 所有场景塞进单文件 800+ 行 | 违背仓库单文件内聚与 800 行上限规范，难维护，不推荐 |

## 5. 设计细节（采用方案 A）

### 5.1 文件布局（预计新增 4 个文件、修改 1 个文档）

- `tests/fixtures/h08_replay_trajectories.json`
  - 3 条合成会话轨迹：`normal_two_turn`、`contains_redacted_secret`（仅放假密钥形状测试 DLP 不落原文）、`duplicate_and_out_of_order_events`。
  - 每条含 `trajectory_id`、`session_id`、`principal_id`、固定 `idempotency_key` 生成规则、消息序列与预期计数。
- `tests/test_h08_replay_suite.py`
  - 同一轨迹连续回放 3 次 → 第 2、3 次 `idempotent_replay=True`，`source`/`candidate` 数不增，`facts` 表零新增。
  - 轨迹内消息乱序/重投后重放 → 不破坏幂等键唯一性，不抛未处理异常。
  - 不同 `principal` 隔离：A 的回放键不能覆盖或读出 B 的数据。
- `tests/test_h08_adapter_contract_e2e.py`
  - `AdapterSpec` 序列化/必填字段向后兼容钉（必填字段集合固定、新增字段可选有默认，INV-07）。
  - `claude-code` / `codex` 声明的 `hooks_start`/`hooks_end` 路径在本地临时 FastAPI app 上真实存在且方法匹配，SessionStart→SessionEnd→重放端到端走通，且 SessionEnd 不写 `facts`。
  - `mirasim` collector 与 `pi`/Hermes 插件 payload 契约：验证其发往服务端的真实请求体可被对应入口接受（mock 本地 HTTP 传输层或 TestClient，不启真实端口对外监听）。
- `tests/test_h08_fault_injection.py`
  - 按 `test_inv01_*`、`test_inv02_*` … `test_inv07_*` 命名，每个测试 docstring 标明对应不变量，覆盖第 2 节列出的故障场景。
  - 所有 fault 通过 `unittest.mock.patch` / 依赖注入在临时实例上注入，测试结束完全清理。
- `docs/INVARIANTS.md`
  - 新增 §6「H08 可执行测试索引」，列出 INV-01~08 各自对应的现有测试与本次新增测试位置。

### 5.2 安全与隔离约束

- 测试只使用 `tmp_path` 临时目录和本地 TestClient；禁止读取 `~/.hermes/mimir` 或 `/srv/mimir` 下的数据与 token。
- fixture 中如出现 token 形状字符串，统一使用明显的测试占位符（如 `sk-test-not-a-real-secret-0000`），并在 PR 描述中说明为合成测试数据。
- 不在 CI 中引入新的外部服务依赖；CI 原有 6 项检查（test 3.11/3.12、lint、security、release-scan、version-sweep）必须全绿。

## 6. 验收标准（可证伪）

1. 三个新测试文件在本地与 CI Python 3.11/3.12 下全部通过；`INV-01`~`INV-07` 每条至少有一个命名对应的测试函数。
2. 回放集中任意轨迹连续重放 ≥3 次后，数据库中 `candidate_facts` 与 `facts` 数量与第 1 次后完全一致（幂等成立）。
3. 适配器契约测试中，`claude-code`、`codex`、Mirasim、Hermes/pi 四类路径各有 ≥1 条通过真实服务端校验逻辑的端到端用例。
4. 注入「删除时账本写失败」时目标记录仍可读；注入「向量通道失效」时返回 `degraded` 而非 `not_found`；注入「投影死信」时 readiness 明确反映异常。
5. `docs/INVARIANTS.md` 新增索引表与测试函数名一一对应（测试或脚本核对无死链）。
6. 不改 `mimir_v8` 业务行为（若测试暴露真实缺陷，另行汇报并获确认后再改）；`scripts/test-gate.sh quick` 与 CI 6 项全部通过。

## 7. 风险与回滚

- **风险：测试过严误报或触碰现有边界行为** —— 先写测试看真实返回契约，与 `INVARIANTS.md` 冲突处如实列出请您定，不改测试去迎合错误行为。
- **风险：临时 FastAPI app 后台线程未清理** —— 复用仓库 `test_hooks_integration.py` 的夹具模式：直接构造临时 `CanonicalStore` + `TokenStore` + `LearningService` + `QueryKernel` 传入 `ServiceContext` 与 `create_app(context)`（不起后台 supervisor 线程），测试结束关闭 store/连接。
- **回滚**：纯新增测试和文档，回滚只需 revert 该 PR，不影响任何运行时数据与配置。

## 8. 实施流程（确认设计后）

1. 从最新 `origin/master` 开 `test/h08-replay-adapter-fault-suite` worktree。
2. 先写回放集与故障注入测试（TDD：先验证确实能捕获违反不变量的变异/故障，再确认对当前正确实现通过）。
3. 写适配器契约端到端测试并核对 `INVARIANTS.md` 索引。
4. 跑定向测试与 quick gate，独立 code-reviewer 审查通过后推送开 PR。
5. CI 全绿后请您授权合并；不涉及部署。
