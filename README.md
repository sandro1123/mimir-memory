# Mímir — 面向多智能体与人类的统一智能中枢与长久知识库

> **The Local-First Unified Brain for All Your AI Agents & Obsidian.**  
> 一份共享记忆，贯通多个智能体；一个长久知识库，无缝映射至本地 Obsidian。  
> 融合事件溯源、实体图谱、自主外部感知与不可篡改审计，让 AI 协作不再失忆，让个人知识持续自愈。

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Schema Version](https://img.shields.io/badge/schema-21-blue.svg)](#)
[![Python](https://img.shields.io/badge/python-3.11+-3776AB.svg)](#)
[![CI](https://github.com/sandro1123/mimir-memory/actions/workflows/ci.yml/badge.svg)](https://github.com/sandro1123/mimir-memory/actions)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

[English](README_en.md) · [简体中文](README.md)

---

## 为什么选 Mímir · Why Mímir

市面上的记忆系统大多「**来者不拒**」：Agent 说记就记，没有审批、没有账本、没有撤销。
Mímir 从第一天起就是反着设计的——**每一条记忆都要过审、有账、可悔**：

| 硬核特性 | 说明 |
|---|---|
| **双池一桥架构 (1.6.0 起)** | 主观会话偏好（Memory 池）与客观技术实体（Knowledge 池）物理分离，通过事实-实体桥精准多跳召回 |
| **治理管线与物理闸** | 新记忆先进候选队列，带 Tier-0/1/2 三档判重；`block_strong` 物理拦截完全重复；带 72h 待审老化告警 |
| **事件溯源与防篡改** | 事件账本 `memory_events` 与版本表 `fact_versions` 由数据库触发器禁止 UPDATE/DELETE，版本行带 `previous_version_hash` 哈希链，从写入起可审计 |
| **细粒度 ACL 与联邦** | 跨 Agent 共享阅读（技术域打破孤岛、私密域物理防穿透）；支持多节点 Fernet 加密联邦同步 |
| **诚实遥测与预算控制** | 查询带 `recall_verdict ∈ {found, not_found, degraded}`；超 Token 显式暴露丢弃项，严禁虚假成功 stub |
| **会话钩子与热度 (1.8.0)** | SessionStart/SessionEnd 钩子自动捕获会话为 STM 候选（治理评审后才入库）、adapter/source 注册表声明式接入、search_feedback 热度信号参与召回排序 |
| **Obsidian 知识库桥 (1.7.0)** | 经四道准入闸的实体事实可发布为库内「机器卡片」（Markdown + YAML Frontmatter），写前写后各一次 Git 快照；只写专属卡片目录，绝不改人类手写文字 |

> **当前代码版本：`1.12.0 — Lineage & Shadow（谱系与影子决策）`**（Release candidate；tag/Release 尚待创建，不代表生产已升级）
>
> 本版本以 `fact_supersessions` 统一运行时谱系，并加入默认关闭的 A04 shadow-only 写入建议与只读评估报告，以及 B02 合成离线判重试评。Schema 保持 21、无迁移；B02 不接入运行路径，A04 不执行自动审批或事实变更，M4 自动捕获仍暂停。
>
> 1.9.5 要点：Jarvis 设为隔离租户：技术域共享、团队共享和 role 授权都不再跨越它与机群之间的边界（双向）。Hermes 插件按 profile 取身份，去掉 mentor / admin 兜底，缺身份或 token 直接拒绝。查询审计的命中数修正为实际返回条数。  
> **2.0 的范围与验收判据**：[`docs/superpowers/specs/2026-11-16-mimir-2.0-scope-and-acceptance.md`](docs/superpowers/specs/2026-11-16-mimir-2.0-scope-and-acceptance.md)；
> **执行计划**：[`docs/superpowers/plans/2026-11-16-mimir-1.8-to-2.0-execution-plan.md`](docs/superpowers/plans/2026-11-16-mimir-1.8-to-2.0-execution-plan.md)。
> `2026-10-26` 的设计稿仅保留架构叙事，其里程碑与「`ObsidianProjector` / 52 张表」表述已作废。

---

## 快速开始（60 秒版）· Quickstart

### 1. 启动 Mímir 核心服务 (Local-First)

```bash
git clone git@github.com:sandro1123/mimir-memory.git
cd mimir-memory

# 一键启动（自动安装依赖、拉取本地嵌入模型并初始化服务）
./bootstrap.sh
```

服务默认在 `http://127.0.0.1:8456` 启动。访问健康检查确认状态：
```bash
curl http://127.0.0.1:8456/health
# 返回: {"status":"ok","service":"mimir-api","version":"1.8.0","schema_version":21}
```

### 2. 挂载到你的 AI 智能体

#### 选项 A：Claude Code / Cursor / Windsurf (通过标准 MCP)
在 `~/.claude/settings.json` 或 Cursor MCP 配置中添加一行：
```bash
claude mcp add mimir -- mimir-mcp
```
Agent 瞬间获得 `mimir_query`, `mimir_write`, `mimir_bootstrap` 等全套原生工具。

#### 选项 B：Hermes Agent 接入
在 `~/.hermes/config.yaml` 中启用全局 Memory Provider：
```yaml
memory:
  provider: mimir_memory_provider
```
主 Agent（如 `Heimdallr-EX`）在每一轮对话前自动预取上下文，无需额外手动配置。

#### 选项 C：任意自定义 Agent (通过 HTTP Header 零配置自举)
新 Agent 发起请求时只需携带身份头：
```bash
curl -H "Authorization: Bearer <TOKEN>" \
     -H "X-Mimir-Agent: my-custom-agent" \
     http://127.0.0.1:8456/v15/bootstrap
```
Mímir 自动收录该 Agent，并下发当前系统的底线铁律（L0）、用户偏好（L1）与知识领域大纲，消除冷启动失忆症。

---

## 核心架构：双池一桥 (Dual-Pool & Bridge Architecture)

Mímir 2.0 将“面向机器的上下文记忆”与“面向人类的结构化知识”在物理上清晰解耦，通过事实-实体桥实现统一多跳检索：

```
                  ┌─────────────────────────────────────────────────────────┐
                  │                 多 Agent 接入层 (Universal Front)         │
                  │   Claude Code │ Hermes (Heimdallr-EX) │ Codex │ Cursor │ REST │
                  └────────────────────────────┬────────────────────────────┘
                                               │ (统一 MCP / Zero-Config SDK)
                                               ▼
                  ┌─────────────────────────────────────────────────────────┐
                  │              Mímir Core 协调引擎 (The Arbiter)            │
                  │   • 语义路由  • 判重与冷启动门  • 诚实预算管控  • 访问控制   │
                  └──────────────┬───────────────────────────┬──────────────┘
                                 │                           │
          ┌──────────────────────▼──────┐             ┌──────▼──────────────────────┐
          │     A. 动态记忆池 (Memory)   │             │     B. 结构化知识池 (Knowledge) │
          │  (主观、情境化、以“我”为中心)  │             │   (客观、系统化、以“事实”为中心) │
          ├─────────────────────────────┤             ├─────────────────────────────┤
          │ • 会话日志与意图 (Sources)   │             │ • 实体图谱 (Entities & Rel) │
          │ • 个人偏好 / 底线铁律 (L0-L1)│  桥接索引   │ • 技术方案与踩坑手册 (L2-L3) │
          │ • 任务执行轨迹与反思         │◄───────────►│ • 外部监控与模型资产池      │
          │ • 事件时序流水 (Event Sourcing)│(fact_entity)│ • 自动衰减与版本演进 (L4-L5) │
          └──────────────┬──────────────┘             └──────────────┬──────────────┘
                         │                                           │
                         │                                           ▼
                         │                            ┌─────────────────────────────┐
                         │                            │    人类交互界面 (Human Face) │
                         │                            │   【Obsidian 本地双链知识库】 │
                         │                            ├─────────────────────────────┤
                         │                            │ • 每日早报与盯梢动态         │
                         │                            │ • 结构化技术卡片 (Wikilinks)│
                         └───────────────────────────►│ • 个人深度笔记 (人类思考保护)│
                                                      └─────────────────────────────┘
```

---

## 四大核心支柱

### 1. 联邦记忆与跨 Agent 共享 · 告别孤岛
- **打破 84% 孤岛**：技术域（`infrastructure`、`knowledge`、`tech_support`）的参考事实默认对同机已认证 Agent 放开共享读取；`personal` 个人私密域与 `restricted` 高敏事实保持严格 owner 物理隔离。
- **Principal 别名继承梯**：主 Agent `Heimdallr-EX`（`heimdallr`）零数据库刷库无缝继承 469 条 `mentor` 历史记忆与读写权限。
- **跨节点 CRDT 联邦**：多个独立 Mímir 实例通过加密事件账本实现跨机器知识同步（详见 [docs/FEDERATION.md](docs/FEDERATION.md)）。

### 2. 结构化实体与自主感知飞轮 · 从记忆到知识
- **早报感知流水线**：后台守护进程定期拉取 GitHub Releases、技术 Feeds 与免费模型可用性探针，生成今日科技早报。
- **双层结晶流水线**：不仅产出人类快报，更自动提炼出客观可执行的 `ToolCard` 与 `Runbook` 实体卡片入库。
- **断供欠账自愈重放**：上游 API 发生 429 或故障时自动转入规则兜底并标记欠账，待网络恢复后自动重放补算，坚决不丢弃技术资讯。

### 3. Obsidian 知识库桥 · 人机共生（1.7.0）
- **声明式发布白名单**：`mimir_v8/publication_targets.yaml` 列明允许发布的目录根与禁止目录（含 `60-敏感信息`）；加载即校验，目录交集、路径穿越、后缀越界一律拒绝（fail-closed）。
- **四道准入闸** (`is_publishable_fact`)：敏感度 `restricted` 不发布 → 可见性 `all` 不发布 → 正文为空不发布 → 命中凭据形态（与学习管线共用同一套 `redact_text`）不发布；对外目标另需 `egress_policy=external_allowed`。标签缺失同样拒绝。
- **机器卡片** (`vault_card.render_card`)：Frontmatter 带 `mimir_generated: true` 与 `mimir_id`，正文用 `mimir:managed` 标记圈出机器托管段，文件名稳定为 `<entity_id>.md`；只写入专属卡片目录。
- **人类内容保护**：`publish_entity` 发现人类改过卡片的非托管部分时返回 `human_content_changed` 并跳过，不覆盖；非 vault-adapter 身份的调用方被拒绝。
- **防反馈环**：知识库采集器读取文件头 4096 字节，识别 `mimir_generated` 的卡片并跳过，机器写出的内容不会被当作新记忆回灌。
- **Git 快照**：每次发布前后各一次本地 Git 提交（`vault_git.GitProtector`），可一键回滚。
- **当前边界**：`publish_entity` 目前是库级接口，尚未接入后台调度，也没有 HTTP 端点；不存在 `ObsidianProjector` 这样的第五投影器，现有投影器为 FTS / CoreMemory / Graph / Vector。

### 4. 硬核防腐治理与诚实遥测 · 架构深耕
- **三档判重防御**：Tier-0（O(1) 哈希精确合并）+ Tier-1（Jaccard 模糊匹配 `is_fuzzy_ready` 门控）+ Tier-2（人工审阅）；开启 `block_strong` 物理硬拦截完全重复事实。
- **待审老化守护**：`ReviewQueue` 实时纳管 `human_review`，带 72 小时 `stale` 老化告警，彻底杜绝死信箱积压。
- **诚实预算控制**：恪守 1.4.0 预算协议，超出 Token 上限时显式返回 `budget_exceeded` 与丢弃清单，严禁使用虚假 stub 冒充完整内容。
- **三段式渐进披露**：支持服务端 HMAC 游标签名，按“索引 (~50 Token) → 时间线 → 展开全文 (~500 Token)”逐步下发，杜绝上下文浪费。

---

## 能力矩阵

| 维度 | 能力特性 | 状态 |
|---|---|---|
| **核心架构** | 双池一桥架构 (Memory 池 vs Knowledge 池物理解耦) | 🎯 2.0 规格就绪 |
| | 事件溯源 (47 张表；`memory_events`/`fact_versions` 触发器禁改禁删) | ✅ 生产实证 |
| | 密码学防篡改哈希链 (`previous_version_hash`) | ✅ 生产实证 |
| **多 Agent 联邦** | 跨 Agent 共享阅读 (技术域打破 84% 孤岛，私有域物理防穿透) | ✅ 生产实证 (1.5.0) |
| | Principal 别名继承梯 (平滑退役 mentor，Heimdallr-EX 无感接管) | ✅ 生产实证 (1.5.0) |
| | 动态 Agent 零配置自举 (`X-Mimir-Agent` + `/v15/bootstrap`) | ✅ 生产实证 (1.5.0) |
| | 跨节点 CRDT 联邦 (Lamport 时钟 + Fernet 加密信封) | ✅ 生产实证 |
| **治理与防腐** | 三档判重模型 (Tier-0 精确 / Tier-1 模糊 / Tier-2 审阅) | ✅ 生产实证 |
| | 物理拦截闸门 (`MIMIR_DEDUP_GATE=block_strong`) | ✅ 生产实证 |
| | 待审队列治理与 72h 老化告警 (`backlog_aging`) | ✅ 生产实证 |
| | 双向会话上下文抽取 (保留 Assistant 方案与实体专名) | ✅ 生产实证 (1.4.1) |
| **检索与遥测** | 六阶段 RECALL 召回漏斗与诚实判语 (`recall_verdict`) | ✅ 生产实证 |
| | 诚实预算管控 (`budget` 块与丢弃清单，绝不换虚假 stub) | ✅ 生产实证 (1.4.0) |
| | 三段式渐进披露 (HMAC 游标签名，detail=index) | ✅ 生产实证 (1.4.0) |
| | 锚定通道 (Anchor Channel：L0 铁律与核心偏好免受相似度否决) | ✅ 生产实证 |
| **知识与人类端** | 声明式早报与模型探活探针飞轮 | ✅ 生产实证 (1.6.0) |
| | Obsidian 知识库桥：四道准入闸 + 机器卡片 + 防反馈环 + Git 快照 | ✅ 1.7.0（库级接口，调度接入见路线图） |
| | 事务锁冲突有限重试 (`BEGIN IMMEDIATE`，≤5 次，递增退避，仅重试 locked) | ✅ 1.7.0 |
| | Mímir 2.0 Command Center 态势大盘 | 📋 v2.0.0 |

---

## 评估与基准测试 · Benchmarks

Mímir 严格恪守跑分三大纪律：**口径同行、到期兑现、连错题本一起交**。

**金标 24 条（生产活服务实测，全通道标准装配面）**：

| 指标 | 当前值 | 质量底线 | 状态 |
|---|---|---|---|
| **hit@1** | **0.750** | — | 顶层精准命中 |
| **hit@3** | **0.833** | 0.650 | ✅ 远超基准线 |
| **hit@5** | **0.875** | — | 极高召回面 |
| **hit@10** | **0.917 ~ 1.000** | 0.830 | ✅ 生产实证保底 |
| **MRR** | **0.786** | — | 排序质量优异 |

跑分执行入口：
```bash
# 运行金标评测（打活服务，语料在仓内；需显式提供只读评测 token）
MIMIR_EVAL_TOKEN=<token> python scripts/run_benchmarks.py --golden --out report.json
```

---

## 演进路线图 · Roadmap

| 版本 | 阶段代号 | 核心里程碑 | 状态 |
|:---|:---|:---|:---|
| **v1.3.0** | Ecosystem · 生态 | RECALL 漏斗面板、时序采集补齐、判重接通、Reflect 反思 | ✅ 已发布 |
| **v1.4.0** | Legibility · 可读性 | 召回解释机器可读面、三段式渐进披露 (HMAC 游标)、预算诚实协议 | ✅ 已发布 |
| **v1.4.1** | Extraction Fix | 抽取流水线双向打通，修复助手回复与工具实体遗漏 | ✅ 已发布 |
| **v1.5.0** | Federation & Sharing | 突破 84% 孤岛、退役 mentor、零配置动态 Agent 自举 | ✅ 已发布 |
| **v1.6.0** | Perception & Crystallization · 感知与结晶 | 实体知识库、声明式探针与信源调度、双层结晶早报 | ✅ 已发布 |
| **v1.7.0** | Vault Bridge · 知识库桥 | 发布白名单、四道准入闸、机器卡片、防反馈环、Git 快照、事务锁重试固化 | ✅ 已发布 |
| **v1.8.0** | Auto-Capture & Heat · 会话钩子与热度 | SessionStart/SessionEnd 钩子只产候选、adapter/source 双注册表、热度接入衰减排序 | ✅ 已发布 |
| **v1.9.0** | Honest Connect · 身份收口与可信采集 | 一 agent 一身份、只读团队共享、治理回退链、查询带时间 | ✅ 已发布 |
| **v1.9.1** | Bridge & Publish · 审核积压与规则收窄 | review-backlog 工具、hook 身份必须显式、敏感规则收窄 | ✅ 已发布 |
| **v1.9.4** | Unblock · 替换修复 | `widen-fact-status` 迁移入口、未迁移库返回 503、`/health` 报约束状态 | ✅ 已发布 |
| **v1.9.5** | Tenant Wall · 隔离租户 | Jarvis 双向隔离、插件按 profile 取身份且无兜底、查询审计命中数修正 | ✅ 已发布 |
| **v1.9.6** | Read Wall · 读侧收口 | 冲突列表与图历史按事实 ACL 过滤、resolve/dismiss 要求写权限、抽取回退链、hook 尾读修复、注册表版本行 | ✅ 最新已发布 |
| **v1.12.0** | Lineage & Shadow · 谱系与影子决策 | G2 权威谱系、A04 shadow-only 与只读报告、B02 合成离线试评 | 发布准备中 · 未打 tag |
| **v1.11.1** | Shield · 安全护盾 | 1.11.0 安全基线、egress 门禁、待审召回 fail-closed、管理员 egress_policy 管理接口 | ✅ 已发布 · 部署另行授权 |
| **v1.11.0** | Shield · 安全护盾 | G03 联邦 v2 密钥隔离与默认拒 v1、G01 写路径边界、G06 MCP 描述守则、H08 故障注入与回放集、H10 金标复查 | ✅ 已发布 · 由 1.11.1 收口 |
| **v1.10.1** | Visible · 阶段收口 | 看板运行 release 代码、CDC 跳过超长消息持久留痕、缩小存在性 404 耗时差、`hash-password` 可用 | ✅ 已发布 · 已部署 |
| **v1.10.0** | Visible · 可见 | 待审召回、审核库保护、风险规则收窄、采集心跳与播报、事件哈希及报告指标 | ✅ 已发布 · 已部署 |
| **v1.9.3** | Connect More · 多源采集 | Mirasim 采集器、pi 扩展、断流告警定时器 + 飞书推送、`source-purge` 按来源清理、联邦原子入库 | ✅ 已发布 |
| **v1.9.2** | Tighten · 安全收口 | 审核身份取自 token、hook 地址固定、scope/ACL 缺口、Vault 符号链接防逃逸 | ✅ 已发布 |
| **v2.0.0** | The Unified Brain | 双时态语义（`as_of` 查询）、谱系归一、开源安全门、可分发性 | 🎯 终极目标（四项 gate，见范围裁决） |

---

## 名字的由来 · The Name

源自北欧神话中的智慧巨人 **密米尔（Mímir）**。他看守着位于世界之树尤克特拉希尔根部的智慧之泉。众神之父奥丁曾为了喝一口智慧之泉的水，献出了自己的一只眼睛。

在现代 AI 多 Agent 协作系统中，Mímir 扮演着同样的守泉人角色：它不盲信任何模型的瞬时幻觉，守护着唯一的事件真相，让所有 Agent 都能在这里汲取经过严谨治理与审计的长久智慧。

---

## 许可证 · License

本项目采用 [MIT License](LICENSE) 开源许可。
