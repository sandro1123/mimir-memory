# Mímir Egress Guard 沙箱原型设计

## 意图与范围

针对外部模型上下文出站，在 `/v8/query` 增加显式 opt-in 的记忆分级过滤，降低 `local_only` 或 `restricted` 事实被送往第三方渠道的风险。保持未启用过滤时现有请求与响应行为不变。仅修改 `/home/sandro1123/mimir-sandbox` 的 `ai-dev-sandbox` 分支；使用本地合成假库、SQLite 内存库或 mock，不连生产 Mímir、不改 Hermes 插件。

## 目标与非目标

- 目标：提供纯函数过滤模块；支持 `local_offline`、`trusted_official`、`external_thirdparty`；默认关闭并由请求显式 opt-in；对第三方未知/缺失策略 fail closed；测试策略边界和旧沙箱测试。
- 非目标：生产部署、数据库迁移、真实 Token/渠道信任映射、Hermes 插件变更、生产 Mímir 访问。
- 客户端提交的渠道值只是显式上下文提示，不能作为生产授权依据。未来生产接入必须由服务端依据已验证 API Token 与 `owner_principal` 映射可信渠道级别；过滤模块预留 `principal` / `caller_identity` 参数，避免绑定客户端字段。

## 过滤策略

过滤默认关闭；关闭时不改变已有结果。启用时按服务端策略上下文筛选：

| 渠道 | 可返回事实 |
|---|---|
| `local_offline` | 允许本地使用；仍服从现有 ACL |
| `trusted_official` | `redacted_external` 或 `external_allowed`，且非 `restricted` |
| `external_thirdparty` | 仅 `egress_policy == 'external_allowed'` 且非 `restricted` |
| 未知渠道 | 不返回事实（fail closed） |

第三方策略只接受明确的 `external_allowed`；`NULL`、空串、未知值、`local_only`、`redacted_external` 均拦截。过滤函数采用安全缺省，不对输入事实做原地修改；保留 `principal=None` 与 `caller_identity=None` 的显式扩展参数位置。

## 接入方案与测试

新增 `mimir_v8/egress_guard.py` 作为纯函数策略模块。`QueryBody` 增加关闭缺省的 opt-in 与渠道提示字段；`/v8/query` 只在 opt-in 时把策略上下文传入 `QueryRequest`，由查询内核在已完成 ACL/规范事实水合后、返回结果前过滤，避免独立二次查询或改变其它调用方默认行为。实际字段名与内部传递以仓库现有 API 风格为准；渠道值做输入校验，未识别值在开启状态下拒绝外发。

新增独立单测覆盖：第三方拦截 `local_only`、`restricted`、`NULL`、空值和未知值；显式允许 `external_allowed`；官方/本地渠道差异；默认关闭保持原行为；请求 opt-in 接入；既有 `sandbox_local` 测试继续通过。仅使用假库或内存/mock 数据。

## 自动召回链路接入方案（未来生产）

沙箱原型不修改 `hermes-plugin/mimir_memory_provider`。未来 Hermes 自动召回仍可由插件携带已配置的 agent Token 调 `/v8/query`，但服务端必须先校验 Token，并从 Token 对应 principal/owner 的服务端映射得出渠道等级：可信官方模型走 `trusted_official`；第三方中转/免费模型走 `external_thirdparty`。不要让插件自报的 `channel` 升级信任等级；若身份映射缺失或冲突，应按第三方/未知的严格策略处理或拒绝请求。服务端在返回召回结果前过滤，保证 `local_only` 不进入第三方上下文；正式接入需单独补齐 Token 到渠道等级的可信配置和集成测试。

## M2.2：移植到 Mímir 1.11.0 基线

实现基线为 `MIMIR_VERSION=1.11.0`（生产代码快照 `1.11.0-20261228_092103`），不是旧 master。对比 1.8.0 代码时，保留 1.11 的新 ACL 等价化、跨租户隔离、冲突双事实写权限、资产存在性隐藏、候选审核边界、联邦失败降级和 projection 行为；在这些已有检查之后加入 egress。路由签名集合没有新增 GET 路径，但 1.11 的 `/v16/brief/generate` POST 会在写后返回事实正文，现也在返回前过服务端身份与 egress 检查。

M2.2 路由增量审计：

| 路由 | 分类 | 处理 |
|---|---|---|
| `/v16/brief/generate` | 写后返回记忆正文 | 先 ACL，再 egress；拒绝仍为 403 |
| `/v13/blackboard/boards/{board_id}/entries` | 独立共享自由文本 | 非本地渠道返回空列表 |
| `/v12/search/trace` | 召回正文与检索轨迹 | 把 resolved channel 传入 QueryKernel |
| `/v11/symbolic/*` | 短时 symbolic 文本 | 保留原 owner ACL；无事实策略元数据，不是外发安全边界 |

`mimir_v8/config.py:load_egress_policy()` 从 `MIMIR_CONFIG_FILE` 指定的 YAML 载入配置。M3 生产配置建议示例：

```yaml
egress_policy:
  enforce_unknown: true
  channels:
    thor: external_thirdparty
    mentor: local_offline
    local-worker: local_offline
```

启用 `enforce_unknown: true` 前，先盘点所有实际 Token principal 并显式映射；未映射的非 Thor 身份会按 `external_thirdparty` 处理（不是本地），避免漏配主体意外获得本地通道。`thor` 的映射即使写成 `local_offline` 也不会提升 Thor。`trusted_official` 当前拒绝配置。

缺少文件或配置段采用 `channels={}`、`enforce_unknown=false` 的兼容缺省；空文档也视为未配置。根节点非 mapping、`egress_policy` 为 null/非 mapping、字段类型错误、YAML 解析失败或未知渠道均启动失败，不静默降级。配置 `trusted_official` 目前也会启动失败，直到独立脱敏器可用；不允许未脱敏 `redacted_external` 原文直接出站。Thor 不受配置提升，恒按第三方白名单处理。

渠道只依据已验证 Token 的 `identity.principal_id` 解析，query hints 只能降低信任；URL 中的目标 agent 不代表调用方。读取路径先过原 ACL，再执行出站过滤，之后才构造正文、摘要、计数或注入字符串。单条事实拒绝复用原 ACL 403/404，不暴露拦截原因。

| 类别 | 已保护路由 |
|---|---|
| 召回与时间线 | `/v8/query`、`/v12/search/trace`、`/v8/query/expand`、`/v9/search-preview`、`/v8/facts/{fact_id}`、`/v8/facts/{fact_id}/timeline`、`/v13/graph/history` |
| 注入与画像 | `/v8/hooks/session-start`、`/bootstrap`、`/v15/bootstrap`、`/v8/core-memory/{agent_id}/inject`、`/core_memory/{agent_id}/inject`、`/v12/profile`、`/awareness`、`/v13/wake`、`/v13/blackboard/boards/{board_id}/entries` |
| 候选与派生 | `/v8/learning/candidates`、`/v8/learning/candidates/pending`、`/v8/candidates/pending`、`/v8/learning/candidates/{candidate_id}/pending`、`/v10/opinions`、`/v10/opinions/{fact_id}`、`/v10/observations`、`/v12/conflicts`、`/v12/crystals`、`/v14/skills/candidates`、`/v12/facts/{fact_id}/assets`、`/v9/knowledge/items/{item_id}` |
| 联邦、投影与状态 | `/v10/federation/{peer_hierarchy:path}`、`/v14/projection`、`/stats`、`/v7/stats` |

候选正文按自身 `proposed_egress_policy` 与 `proposed_sensitivity` 检查；未带独立许可的结晶候选只有在每条来源事实均可见时才返回。CoreMemory 使用当前规范事实的 ACL、版本、内容 hash 和策略校验投影，丢弃失效/陈旧条目。Unified search 在各层 ACL 后过滤，再统计层计数、排序和判定 verdict。

审计分类：`/v10/opinions*` 和 `/v10/observations` 是 owner-scoped 派生观点/观察；`/v12/evolve/report`、`/v8/learning/status`、`/v16/probe/status` 是聚合指标/探针元数据；代码图和知识管理状态属于独立数据域。它们不返回规范事实正文。`/v11/symbolic/*` 是独立短时 symbolic 数据域，本阶段仅保留原 owner 边界；不具备逐事实出站元数据，不能作为外发事实安全边界。

## 风险、回滚与交付

M1/M2 先后由客户端 opt-in 原型演进到服务端 Token 身份映射与渠道上限；M2.1 将该策略装配到 runtime 并覆盖独立直读路径。仍需注意 `trusted_official` 不具备实际脱敏能力，必须保持未配置。回滚可撤销本地 M2.1 commit；配置缺省保留未映射主体旧行为，Thor 仍按第三方处理。

## 考虑过的方案

1. 只新增纯过滤模块与单测：改动最小，但 `/v8/query` 不实际过滤，无法覆盖目标出站路径。
2. 纯模块加 `/v8/query` 显式 opt-in：本设计采用，覆盖指定路径并保持默认兼容。
