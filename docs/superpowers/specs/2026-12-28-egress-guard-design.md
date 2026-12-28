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

## 风险、回滚与交付

主要风险是沙箱的客户端 opt-in 不构成生产安全边界；生产启用前必须实现服务端身份映射。回滚可撤销本次本地提交或仅移除 opt-in 接入，默认关闭确保旧路径兼容。交付前运行相关测试及 `python3 -m unittest discover -s sandbox_local -p 'test_*.py'`，检查 `git status`、`git diff --stat`；按用户明确授权只做本地 commit，不 push。

## 考虑过的方案

1. 只新增纯过滤模块与单测：改动最小，但 `/v8/query` 不实际过滤，无法覆盖目标出站路径。
2. 纯模块加 `/v8/query` 显式 opt-in：本设计采用，覆盖指定路径并保持默认兼容。
