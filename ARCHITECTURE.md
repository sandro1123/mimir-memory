# Mímir Architecture · 架构设计

> 同步版本 · Synced version：**1.12.0** · Schema 21 · 代号 Codename Lineage & Shadow · 2027-01-02（发布准备中 / Unreleased）
> 演进蓝图 · Evolution Spec：**Mímir 2.0 (The Unified Brain)** 详见 [`docs/superpowers/specs/2026-10-26-mimir-2.0-unified-brain-design.md`](docs/superpowers/specs/2026-10-26-mimir-2.0-unified-brain-design.md)  
> 版本纪元表见 [docs/VERSIONING.md](docs/VERSIONING.md)（0.x 史前纪元 → 1.x 承诺纪元）。  
> English · 中文双语

---

## 0. Mímir 2.0 Dual-Pool & Bridge Architecture · 双池一桥总体架构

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

### 核心设计原则
1. **记忆与知识物理解耦**：Memory 池以事件和主体为核心，Knowledge 池以实体和拓扑为核心。两者通过 `fact_entities` 桥接，解决“外部技术资讯污染个人偏好上下文”的痛点。
2. **Obsidian 第五投影器**：Mímir 将结构化知识单向渲染为标准 Markdown + YAML Frontmatter + `[[Wikilinks]]`，挂载本地 Git 隐形快照气囊；人类手写思考区（`Personal/`）具备物理防改写锁。
3. **主 Agent 统一交互**：Principal 别名继承机制使 `heimdallr`（Heimdallr-EX）无缝继承 `mentor` 名下的 469 条历史事实，消除冗余 Persona。
4. **自主感知飞轮**：系统后台守护进程清晨自动拉取 GitHub Releases 与模型探针，生成早报并自主结晶出可复用工具实体与部署手册（Runbooks）。

---

## 1. Storage (SQLite canonical) · 存储（SQLite 规范化库）

**Core anchor · 核心锚点**：`facts`（25 列）带 `'active'|'tombstoned'|'disputed'|'archived'`
状态；事件溯源用 `memory_events` 追加式、触发器保护。

**Projection fanout · 投影扇出**：`outbox` → vector / FTS / graph / core_memory。

### Immutability and Audit · 不可变性与审计

```
memory_events:
  CREATE TRIGGER memory_events_no_update BEFORE UPDATE ON memory_events BEGIN RAISE(ABORT, 'memory_events are immutable'); END;
  CREATE TRIGGER memory_events_no_delete BEFORE DELETE ON memory_events BEGIN RAISE(ABORT, 'memory_events are immutable'); END;
fact_versions: 同样处理 same approach.
审计轨迹来自 audit_log，带 request_id/category 引用。
```

### New v10 tables (schema 13) · 新增 v10 表

```
opinions(opinion_id, fact_id, topic, stance('support'|'oppose'|'neutral'),
  confidence REAL, evidence_ids TEXT, owner_principal, created_at, updated_at)

observations(observation_id, summary(topic), supporting_opinion_ids TEXT,
  confidence REAL, stale 0/1, owner_principal, created_at, updated_at)
```

CLI/命令通过 `mimir_v8.worker consolidate` 读取这些表（单次运行：同主题 ≥3 条
opinions → 生成 observation）。`run_governance_once` 在权限范围内处理审核队列。

---

## 2. API Layer (FastAPI) · API 层

| Area 区域 | Endpoints 端点 | Scope 权限 |
|----|---|---|
| 查询 Query `/v8/query` | POST | `read` |
| 事实 CRUD `/v8/facts*` | POST/PATCH/DELETE | `write`/`delete`/`manage` |
| 学习管线 Learning `/v8/learning/*` | GET/POST | `read`/`write` |
| 候选工作流 Candidate `/v8/candidates*` | POST | `ingest`/`review` |
| 知识 Knowledge `/v9/knowledge/*` | GET/POST | `read`/`write` |
| 治理 Governance `/v10/opinions` | GET/POST | GET: read, POST: write |
| `/v10/observations` | GET | `read` |
| `/v10/observations/consolidate` | POST | `manage` |
| `/v10/governance/run` | POST | `manage` |
| `/v10/candidates/{id}/fast_track` | POST | `write` |
| 黑板 Blackboard `/v13/blackboard/*` | POST/GET | `read`/`write` |
| 时态图 TKG `/v13/graph/history` | GET | `read` |
| 前置唤醒 `/v13/wake` | POST | `read` |
| 技能 AutoSkill `/v14/skills/*` | POST/GET | read/write/manage |
| 投影 Projection `/v14/projection` | POST | `read` |

Headers 请求头：`Authorization: Bearer ***`，scope 来自 `TokenStore`。
HTTP 401（缺失/无效 token）/ 403（权限不足）。

---

## 3. Query (Document Relevance Metering) · 查询（文档相关性计量）

```
QueryRequest → RelevanceGate#should_search
  (启发式跳过：空 / 寒暄 / 短对话 / 记忆关键词 / 实体 / 疑问句)
  → Vector SEARCH (Chroma, cosine nRank 50)
  → FTS SEARCH (SQLite FTS5)
  → Graph LOOKOUT (图边邻域扩展)
  → RRF merge (k=60) → ACL filter → 最终衰减与信任重加权
  → Top-K + score_explanation（可审计）
```

**v10 改进**：`include_provisional` 标志可包含 `status='provisional'` 的结果，
否则 fast_tracked 的结果会被丢弃。

---

## 4. Governance pipeline (v10, within package) · 治理管线

`worker governance`（systemd 定时器每 15 分钟）
```
:: review_required ordered created_at
→ LLM assessment (可配置模型, temperature 0.1, max_tokens 512)
→ make_decision:
    is_noise → auto_reject
    risk high/critical → human_review
    risk low & confidence≥0.7 → provisional
    else → human_review
→ review_candidate(action=approve|reject) → 更新统计 → commit_approved (原子, outbox 扇出)
```

**fast_track** 端点在人工确认（confidence 0.5）后手动提升待处理候选，否则系统将
其送回 human_review。

---

## 5. Opinion/Observation Layer (v10) · 意见/观察层

**Opinions 意见**：
- 写入/更新 Write/update：agent `set_opinion({"fact_id","topic","stance","confidence","owner"})`，`UNIQUE(fact_id, owner_principal)`
- 演化 Evolve：signal `confirm/useful` → confidence ±0.1
- 合并 Consolidate：`mimir_v8.worker consolidate` — 同主题 ≥3 条 opinions → `observations` (stale=0)

**Observations 观察**：基于较强 opinions（confidence ≥ 0.6）构建的摘要。

---

## 6. Dashboard · 看板

`~/mimir-dashboard`
- ASP.NET 风格后端 FastAPI（8800）反向代理 Mímir HTTP 端点 + 只读直查 canonical.db
- 前端单页 index.html（Alpine.js + Chart.js），默认 **3 个客户标签页**（今天/记忆库/设置）+ 开发者模式 **14 个面板**：overview / pipeline /
  memory / review / sources / agents / opinions / skills / insight / system /
  symbolic / codegraph / federation
- **v11 改进**：Claude 风格重设计（暖奶油/炭灰主题、衬线标题、珊瑚强调色、明暗切换、
  移动端安全区底导航）；修复 opinions 标签转义引号渲染 bug；修复 `/api/source/add`
  重复函数；新增 v11 代理路由（`/v11/symbolic/*`, `/v11/code/*`）。
- **v3 改进（适配 v13/v14）**：技能页（`/api/skills` — AutoSkill 候选/台账/已晋升 L3
  技能 + 一键晋升）、联邦页（`/api/federation` — CRDT 事件账本与节点注册表只读普查）、
  检索页新增跨模型投影预览（`/api/projection` — 三档注入块 + 预算条）。
- **v3.0.1 稳定性修刀（2026-09-04，ce4a0a5）**：①「活动」tab 后 7 面板被吞
  （grid 重复开标签）；②60s 周期性 Chart.js 崩溃根治——Chart 实例存 Alpine reactive
  状态会被深层 Proxy 化、打断 Chart.js 内部以 raw 实例为键的插件查找，实例搬至
  组件状态外顶层 `const` + upsert 复用（不再每周期重建）。**框架级教训：重型第三方
  实例勿入 reactive 状态。**
- **生产部署形态（2026-09-04 定型）**：systemd `mimir-dashboard.service`
  （`--host 0.0.0.0 --port 8800`，`Restart=always`）正式接管——此前手工 nohup
  进程不进 pidfile、systemd 副本绑 127.0.0.1 在后台每 10s crash-loop 的双进程
  隐患清除。对外访问=局域网直连（防火墙仅对内网段放行 8800）。

---

## 7. v11 Symbolic Memory + CodeGraph · 符号记忆 + 代码图谱

### Symbolic short-term memory · 符号短时记忆（`mimir_v8/symbolic_memory.py`）
灵感来自 TencentDB Agent Memory：
```
冗长工具日志 → 卸载到 symbolic_blocks (node_id, summary, raw_text)
  → 上下文中的 Mermaid 画布 (symbolic_canvases)
  → Agent 在画布上推理 → 通过 node_id 下钻 → 完整原始文本
```
- `symbolic_blocks` / `symbolic_canvases` 表（schema 14）
- API：`/v11/symbolic/offload`, `/v11/symbolic/canvas`, `/v11/symbolic/{node_id}`

### CodeGraph（`code_symbols` + `code_relations`）
- 索引代码符号（name/kind/file/line/signature/doc）
- 记录调用者/被调用者边
- API：`/v11/code/search`, `/v11/code/impact/{symbol_id}`

### v10 reflect/federation（替换占位符）
- `/v10/reflect/{topic}` — 从相关 facts + opinions 合成洞见
- `/v10/federation/{peer_hierarchy:path}` — 跨主体的 ACL 共享搜索

---

## 8. Timer cron jobs (systemd) · 定时任务

生产实测面（2026-09-04）：

```
mimir.service                     常驻 API (8456, v14.0.0 venv)
mimir-dashboard.service           常驻看板 (8800, systemd 正式接管)
mimir-v9.2-cdc.timer              每 5min   CDC 采集（global state.db）
mimir-cdc-{jarvis,mentor,quantmaster}.timer 每 5min  分 agent CDC
mimir-v12-extract.timer           每 5min   候选提取
mimir-v9.2-governance.timer       每 15min  治理评估
mimir-v9.2-collect-all.timer      每 30min  全源采集
mimir-v9.2-trust-update.timer     每 1h     信任度更新
mimir-v9.2-review-reminder.timer  每日      审核提醒
mimir-v12-evolve.timer            每 6h     EvolveMem 反馈聚合
mimir-v12-crystallize.timer       每日 00:30 结晶扫描
mimir-v9.2-decay.timer            每 24h    衰减扫描
mimir-v12-conflict.timer          每 24h    冲突检测
mimir-v12-retention.timer         每 24h    保留/清理
```

---

## 9. v12 Insight (schema 15→18) · 洞察

```
schema 15  EvolveMem: search_feedback, quality_metrics; facts.valid_from/valid_to (Chronos)
schema 16  Conflict: conflict_resolutions (检测/解决 -> 败方 disputed, 永不删除)
schema 17  Crystal: crystal_candidates (7 天主题聚类 ≥3 -> 候选 -> 人工批准)
schema 18  Multi-modal: fact_assets (图片/音频/文档/文件引用, 发布策略守护)
```

- **Retrieval funnel 召回漏斗** — `QueryKernel.trace()`: RelevanceGate → CandidatePool →
  JaccardDedup → ChronosDecay → TopK（`POST /v12/search/trace`）。
- **EvolveMem** — `/v12/evolve/*`; systemd `mimir-v12-evolve` 每 6h 聚合 7 天反馈，
  微调置信度 ±0.05，仅审计事件。
- **Conflict 冲突** — `/v12/conflicts/*`; 败方翻转 `status='disputed'` +
  `fact.conflict_lost` 事件（历史保留）。
- **Crystallization 结晶** — `/v12/crystals/*`; systemd `mimir-v12-crystallize` 每日
  00:30；批准后通过 `create_fact(connection=...)` 物化为 pattern 事实。
- **Multi-modal 多模态** — `/v12/facts/{id}/assets`; 资产在 `wikilink.py` 笔记中渲染为
  Obsidian `![[embed]]`（确定性 slug + Backlinks 双向链接）。
- **MCP** — 27 工具（Core CRUD / Facts / Reflect / Evolve / Conflict / Crystal /
  Trace / Multi-modal），由 `client.MimirAPIClient` 在 v12 REST 接口上支撑。
- **Packaging 打包** — PyPI wheel+sdist 经 `pyproject.toml`（`mimir-server/worker/
  migrate/cli` 入口）；自包含 `Dockerfile`（ghcr 拉取），看板单独从
  `mimir-dashboard/` 发布。

---

## 10. v12.2 分层记忆与锚通道 (schema 19→20) · Tiered Memory & Anchor Channel

```
L0 原始痕迹 (traces/对话) → L1 事件与配置 → L2 pattern 模式 → L3 铁律/偏好/技能
检索装配按 L3 全文 → L2 摘要 → L1 溯源行渐进展开 (progressive disclosure)
```

- **LAYER3_FACT_TYPES** — `(iron_rule, user_pref, skill)` 三类身份贯通分层装配、
  锚通道、投影器（三处同一集合，改一处三处同步）。
- **锚通道 Anchor Channel** — `use_anchor=True` 时 L3 铁律与核心偏好免被相似度
  一票否决：相似度通道之外单独一条锚通道，保底挂载。
- **统一 Profile 视图** — `/v12/profile`（owner-only）一次给出智能体的记忆画像。
- **XTMEM 血缘最严继承** — 可见性继承 Fail-Closed 仲裁；disputed 投影同步闭环
  （verify 误报清零）。

---

## 11. v13.0 协作三件 (schema 20) · Collaboration Triplet

- **共享工作黑板 blackboard** — `blackboards` / `blackboard_entries` 两表 +
  `/v13/blackboard/*` 五端点（create 201 / post 201 / list / distill / destroy）。
  多智能体在同一块黑板上追加条目（不可变 seq 流），主题收束后 `distill` 蒸馏为
  正式 fact 落库，黑板状态翻 `distilled`。creator 必须 participants 成员，
  否则回滚 422。
- **时态知识图谱 TKG** — `relations` 增 `valid_from`/`valid_until`（双时态区间，'' = 开区间），
  `/v13/graph/history?entity_id&at_timestamp` 回放任一时点的邻域。
- **主动意图前置唤醒 wake** — `relevance.py` 从近期检索/反馈预测下一步意图，
  `/v13/wake` 提前把相关记忆装配进上下文（read scope，503 if not configured）。

---

## 12. v14.0 技能与联邦三件 (schema 20) · Skills & Federation Triplet

- **AutoSkill 技能自动编译** — Traces (L0) → Mímir Wiki (L1/L2) → Hermes Skills
  (L3) 三层演化链。`skill_topics` 台账记录每主题成功次数（幂等、不可变事件流）；
  胜任门槛 = 同主题成功 ≥3 且成员零 negative feedback（Fail-Closed）；
  `/v14/skills/record-success|candidates|promote` 三端点，promote 一键审批物化
  `fact_type='skill'` 的 L3 fact，检索面自动全量挂载。
- **跨节点去中心化联邦 federation/** — `federation_events`（追加式 CRDT 账本，
  `(crdt_key, lamport, node_id)` 唯一身份，重投递幂等）+ `federation_peers`
  节点注册表 + Fernet 信封加密。Lamport LWW 合并，无中心节点；节点对节点协议，
  无 REST 面（看板直查两表做只读普查）。
- **跨模型认知语义投影 projection.py** — 同一检索装配面按目标模型档位投影：
  `MODEL_TIERS` 三档（claude 8k markdown / deepseek 3k structured /
  local-small 1.2k compact）；L3 content 全保真永不裁剪（锚通道铁律穿越投影——
  小模型越级能力爆发的全部来源），L2 按档降级，L1 只留类型+溯源行；
  预算守卫从尾部先丢 L1 再丢 L2 永不丢 L3。`POST /v14/projection`
  一次调用给出「这一问、这一档模型」的注入块。

---

## 13. Mímir-Eval 标准评测 (v12.1+) · Benchmark Suite

- **指标层（纯函数，离线零依赖）** — `hit_rate@K`（query 级 any-hit 语义）、
  `mrr`（首个命中排名倒数）、抽取 precision/recall/F1（集合语义）、
  `acl_leak_rate`（越权读到行占比——生产地板 0.0，任何非零值是安全回归
  而非质量取舍）。`STANDARD_TOP_K=(1,3,5,10)` spec 钉死。
- **合成基准（离线可复现）** — 固定 seed 逐位复现；双语语料（CJK+latin）
  走与生产相同的 trigram FTS / 嵌入现实。合成数标记
  `provenance="synthetic"`，永不冒充生产质量。
- **在线金标（生产真值）** — `GoldenSetBenchmark` 打实弹 `/v8/query`：
  金标 fact_id 排名 + marker 子串抗 churn 兜底；回归地板沿 2026-08-16
  r9 基线（hit@3=0.750 / hit@10=0.875）；低于地板 exit≠0（失败必须响，
  不许静默绿）。CLI：`python -m mimir_v8.eval_suite --synthetic|--golden`。
- **2026-09-04 生产复测读数（v14.0.0/Schema 20）** — `failed_floors=[]`；
  hit_rate@10 **1.000**（脱地板），hit@3 维持 0.750。@3 零裕度定位为
  金标事实老化（unreviewed/零置信/L4 衰减档被新事实挤位）——v14.1.0
  金标治理项：金标集扩容 + 老金标人审升档。
