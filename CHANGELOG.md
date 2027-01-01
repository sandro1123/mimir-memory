# Changelog · 变更日志

> All notable changes to Mímir are documented here.
> Mímir 的所有重要变更记录于此。
> English · 中文双语

---

## v1.12.0 — 计划中 · Lineage & Shadow · 谱系与影子决策

**发布准备稿 / Release-preparation draft** · Schema 21，无迁移；尚未打 tag 或创建 GitHub Release。

- **G2 / A02 / A03 谱系归一**（#139、#140）：运行时取代链以 `fact_supersessions` 为权威来源；旧 relations 仅保留历史读取兼容与一次性导入，不新增运行时写入。
- **A04 写入决策影子模式**（#141、#142）：显式 `remember()` 可选记录 ADD / UPDATE / DELETE / NOOP 建议，另有只读报告与人工审核结果对照。功能默认关闭，不改变候选审批或事实写入，不能据此宣称影子准确率已达标，也不启用自动决策。
- **B02 判重离线试评**（#143）：固定 30 条合成样例中，预筛对 20 条可判样例覆盖 5 条（25%），5 条均正确，其余弃权。该试评不是实际流量成本证据，未接入候选或审核写入路径。
- **版本边界**：M4 自动捕获仍暂停；无生产数据变更、无 schema 迁移、无自动批准/拒绝/删除。

---

## v1.11.1 — 2026-12-29 · Shield · 安全护盾（已发布）

**安全收口版 / Security closeout release** · Schema 21，无迁移。

- **egress 门禁**：按认证 principal 绑定第三方外发上限；请求提示只能收窄，不能提升信任。
- **待审召回 fail-closed**：`include_pending` 对候选应用 egress 过滤；没有 egress 元数据的 conversation 在非本地 channel 下不返回。
- **管理员 egress 管理接口**：`PATCH /v8/facts/{fact_id}` 支持仅 admin 修改 `egress_policy`，写入版本事件并记录旧/新策略；非 admin、非法值和 restricted 外发均拒绝。
- **生产运维数据**：M3 已通过正式 API 将 28 条非敏感技术事实分级为 `external_allowed`；这是生产数据操作，不属于代码仓变更。
- **M4 边界**：自动捕获 hook 仍暂停，本版不恢复 M4，不修改 hook、settings 或 pause 标记。

> **运维侧 / Operations**：生产 M3 热修已由独立运维流程部署并验收；`v1.11.1` tag 与 GitHub Release 于 2026-12-29 发布。部署是独立授权操作；生产配置与白名单数据不随代码仓发布。

---

## v1.11.0 — 2026-12-28 · Shield · 安全护盾

**安全加固版 / Security hardening release** · Schema 21，无迁移。落地 1.11.0 安全主线 G01、G03（含默认 v2 fail-closed）、G06、H08、H10；K01/K04 已顺延至 1.13.0，K02/K03 另行排期。生产仍为 1.10.1，本版部署需单独按发版流程授权执行。

**已知问题与边界 / Known issues and boundaries**：
- **联邦默认收紧到 v2**：`FederationService.register_peer` 与 `export_events` 默认拒绝旧 v1 共享密钥路径；过渡期未迁移 peer 须显式传 `allow_legacy_v1=True`（或脚本加 `--legacy-v1`），否则报错。旧 v1 入站 `ingest_envelope` 仍兼容并记 WARNING 降级日志；v1 硬截止时间与逐事件签名留待后续 G3 安全门终检。
- **G01 写入边界不变**：`POST /v8/facts`（mimir_write）仍按设计不扫描注入直接落库，`remember` 仅 DLP 脱敏入候选；本版用测试钉死该边界，不改产品语义。
- H10 发布后金标复查脚本只做检查与报告留档，不自动安装 timer、不改调度配置；部署后仍需按 `docs/ops/RELEASE.md` 手动配置持久一次性复查任务并检查 health/治理/抽取/日志。

- **联邦密钥隔离与默认 v2 fail-closed / Federation recipient isolation & default v2**（G03，#130、#134 及 G03 基础）：新增 Ed25519/X25519 身份密钥持久化与 `register_peer_v2`，v2 信封改为按收件人 X25519 ECDH + HKDF + AES-256-GCM 加密，未授权第三方即便握过手也无法解密；伪造发送者公钥的信封拒收。默认禁止 `register_peer` 和 `export_events` 走 v1 共享 Fernet 密钥（堵死向未注册或 v1 peer 静默降级），显式 legacy 开关才放行；补自愈加列并发 duplicate-column 竞态保护并声明仅支持前滚；v1 入站打 WARNING 降级日志。
- **写入路径防投毒边界测试 / Write-path injection boundary**（G01，#128）：`tests/test_g01_write_boundary.py` 钉死三条写路径防护差异；`docs/DEV-PROCESS.md` 记录该安全边界。
- **MCP 工具描述自审与守则 / MCP tool description rule**（G06）：确认 29 个工具描述均为静态字符串；`docs/DEV-PROCESS.md` 新增规则，禁止运行时拼接工具描述。
- **回放、适配器契约与故障注入测试集 / Replay, adapter & fault suites**（H08，#133）：新增合成回放轨迹集（幂等/乱序/DLP/跨主体冲突）、claude-code/codex/Mirasim/pi/Hermes 适配器契约端到端测试，以及按 INV-01~08 编号的故障注入测试；`docs/INVARIANTS.md` 增加测试索引与自动死链检查。
- **发布后金标复查脚本 / Post-release golden check**（H10，#129）：新增 `scripts/post_release_golden_check.py`，核对发布标签、服务 `/health` 与评测器版本/schema 一致，从 case rank 复算指标核对 floor 判定，报告以 0600 权限原子写入且不覆盖旧报告；远程目标强制 HTTPS，health 与金标请求拒绝重定向以防 token 泄露；`docs/ops/RELEASE.md` 增加使用说明。
- **路线图定稿 / Roadmap scope alignment**（#131、#134）：正式作废 2026-11-16 的 2.0 scope 文档（保留原始 gate 判据供追溯），G1–G4 拆入 1.11–1.19 各版验收；`docs/VERSIONING.md` 增加强制文档作废机制；K01–K04 顺延至 1.12.0。

## v1.10.1 — 2026-12-18 · Visible · 可见（阶段收口）

**阶段收口版 / Stage closeout** · Schema 21，无迁移。收口 1.10.0 部署后遗留的看板、CDC 留痕与存在性耗时差问题；`v1.10.0` tag 不动。

**运维侧 / Operations**：生产看板 unit 已于 2026-12-17 01:04 CST 改为从 `releases/current/dashboard` 运行（仓库外配置，已登记部署锁）；本版部署只需按发版流程切换两个 `current` 并重启 `mimir.service`，看板随 release 切换，无需再改 unit。

**已知问题 / Known issues**：404 耗时差只缩小未消除，不应宣称不可探测；timeline、verify、feedback、v7 `/delete` 路径无专门耗时测试；每次 `create_app` 起一个审计写线程，测试中不会停止；强杀进程会丢失队列内未写入的拒绝审计。

- **CDC 跳过消息持久留痕 / Durable CDC skip record** — Hermes CDC 跳过超长消息时，除结果里的 `skipped_oversize_rowids` 外，另在 `memory_events` 写一条 `connector.message_skipped_oversize` 事件，与 cursor 同事务提交。记录 connector、rowid、会话（截断到 128 字符并附原长度）、角色（归一到固定枚举）、字符数、SHA-256（口径为剥离 NUL 并去首尾空白后的 UTF-8 文本）和上限，不含正文；按 rowid 加内容哈希幂等，cursor 回退重放不重复记录，rowid 复用时不同消息另记。事件只写 `memory_events`、不入 outbox；按事实查看事件时间线时，邻近事件里可能出现这类记录。源消息仍只保留在 Hermes `state.db`，Mímir 不入库其内容。无 schema 变更；`insert_event()` 新增可选 `idempotency_key` 参数。
- **看板运行 release 内代码 / Dashboard runs release code** — 新增 `scripts/systemd/mimir-dashboard.service` 模板：代码、前端、解释器均取自 `releases/current/dashboard` 与 `venvs/current`，切换 release 即切换看板。此前生产 unit 的 `WorkingDirectory` 指向 release 之外的手工副本，升级后仍跑旧代码，缺少 scrypt 口令、会话吊销、Secure cookie、去除服务端标题抓取等修复。README 同步。已有安装需按模板改 unit 并重启看板，另行审批。切换后可见变化：已登录会话需重新登录一次（会话格式变化）；`/api/source/add` 不再在服务端抓取页面标题（标题显示为 `网页: <url 前 60 字>`），并只接受 http(s) 地址。
- **看板 `hash-password` 可用 / Dashboard hash-password** — `dashboard/backend/main.py` 原有两个入口块，第一个直接启动开发服务器，`python -m dashboard.backend.main hash-password` 实际走不到。合并为一个入口，旧 SHA-256 口令可按提示升级为 scrypt。
- **缩小 404 耗时差 / Denial audit off the request path** — 无权读取或修改的事实，其拒绝审计原先在应答前同步写库，比"事实不存在"的 404 慢，耗时会泄露事实是否存在。现改为：404 发出后再入队，由单个后台线程写入（队列上限 1000，满则丢弃并计数，队列排空后补写一条 `security.audit_dropped` 审计；服务关闭时等待队列排空，最长 5 秒，强杀进程仍会丢失未写入的审计）；审计主体、路径、方法在拒绝时固化；事实不存在时补做部分权限查询（并不等量，缺失事实仍少做别名与授权查询）。**耗时差缩小，未证明完全消除**：不应据此宣称不可探测。

## v1.10.0 — 2026-12-16 · Visible · 可见

**阶段版本 / Stage release** · Schema 21，无迁移。2026-12-02 的预发布标签已改名为 `v1.10.0-pre` 保留追溯（从未发布或部署）；`v1.10.0` 指向合入下列全部修复后的提交。生产部署另行审批。

- **独立目录 / Standalone home** — 设置 `MIMIR_HOME` 后，未另行指定的配置、数据、缓存、密钥、日志、Vault、采集状态和面板路径跟随该目录。生产模式仍要求显式路径。已有安装未配置时沿用旧默认值。在线评测改用显式 `MIMIR_EVAL_TOKEN`。
- **读取一致性 / Read access** (#114) — 统一事实读取、时间线及按 ID 验证的不可见与缺失响应，保留权限审计。
- **写入一致性 / Write access** (#119) — 修改、取代、删除、墓碑、恢复、forget/correct/feedback 及 v7 `/delete` 对不可读事实与缺失事实返回相同 404，拒绝仍写入审计；可读但无写权限时保留 403。属主对已墓碑事实的修改由 403 变为 404，与读取一致；恢复不受影响。
- **评测需显式 token / Eval token** (#120) — `run_benchmarks.py --golden` 未设置 `MIMIR_EVAL_TOKEN` 时启动即报错并提示变量名，不再发出无鉴权请求后只见 401。
- **空向量库 / Empty vector store** (#115) — 首次记录向量维度时保留 HNSW 设置。
- **CDC 单条超长消息跳过而非整批失败** (#117) — Hermes CDC 遇到超过 200000 字符的单条消息时跳过该条，按 rowid 记入结果 `skipped_oversize_rowids`，同批其余消息照常入库，cursor 正常前进；入库前剥离 NUL 字符。修复 2026-12-15 14:11 起生产 CDC 连续失败（一条以 NUL 开头、约 90 万字符的消息，SQLite `length()` 显示为 0）。上限抽为 `CONVERSATION_MESSAGE_MAX_CHARS`，数值不变。

Set `MIMIR_HOME` for a standalone installation. Explicit paths take precedence. Existing installations retain legacy defaults. Live evaluations require explicit credentials. This release includes the fact read/write nondisclosure, empty vector store and CDC oversize-message fixes.

- **审核工具拒绝静默读旧库** (#107) — `scripts/review_backlog.sh` 从运行中的 API 进程定位数据目录和 token 注册表；直接运行 worker 时缺少有效数据目录则失败，不再回退到旧库并显示假零积压。
- **凭据话题不再一律升为高风险** (#110) — 收窄敏感规则，区分讨论凭据与包含真实凭据值；评估 prompt 同步收紧。规则变化不自动批准或拒绝存量候选，也不改变审核身份和 ACL。
- **可选召回待审内容** (#111) — `/v8/query` 新增默认关闭的 `include_pending`，CLI 新增 `--pending`；独立展示可读的待审候选及近期对话脱敏内容，沿用共享与隔离边界。限制扫描和词项工作量，审计返回的记录 ID，不记录正文；`--` 后的参数按字面正文处理。
- **断流与正常空闲分开判断** (#112) — Mirasim 采集器在持久化 cursor 后原子写入运行状态；只有策略明确允许且最近运行成功的空闲才健康，失败、无有效心跳或运行逾期显式失败。dry-run 不刷新健康状态。
- **播报凭据运行时解密、失败可审计** (#112) — 飞书/Lark 播报从 sops 加密配置读取凭据，移除 Hermes `.env` 兜底；禁止 HTTP 重定向，要求业务成功码与消息 ID。投递失败记录脱敏事件；检查、投递及事件持久化失败均以非零状态显式暴露。
- **统一事件哈希入口** (#109, fixes #97) — 事件写入统一经 `insert_event()` 计算 `payload_hash`；历史错误哈希可显式登记为遗留，不静默重写历史账本。
- **进化报告使用真实时间窗指标** (#108, fixes #98) — 质量指标按 7 天窗口测量；联邦读取失败显式返回 degraded，不伪装成健康空数据。
- **发布身份区分代码与投产状态** — 同步运行时、包、dashboard 代号及发布闸门；README 明确开发版本尚未发布。版本扫描兼容新的“当前代码版本”标签和旧的“当前生产版本”标签，不再迫使开发分支声称已投产。

**运维侧 / Operations**：

- 播报部署需具备可执行的 `sops`、已批准的解密环境、加密配置文件及目标会话发送权限；不得把明文凭据提交到代码、日志或报告。
- collector 与 checker 必须指向相同的运行状态文件；为采集源配置消息阈值、`allow_idle` 和运行期限。安装的 wrapper/unit 不会仅因合并代码而自动更新。
- worker unit 的 API 生命周期依赖需从 `Requires=mimir.service` 调整为 `Wants=` 并保留 `After=`，按维护流程备份与生效；API 重启期间 worker 存活须动态验证，不能仅凭静态 unit 配置声称通过。
- 存量审核按精确清单逐批批准、备份、dry-run 和逐条审计；不因来源是 transcript 就一律拒绝。历史错误哈希登记是独立、显式批准的数据操作，不随部署顺带执行。

**未完成验收 / Pending acceptance**：真实播报投递、采集空闲与故障场景、worker 跨 API 重启存活、积压清零及后续观察仍需按发布门禁验收。安装已发布版本请使用最新已发布 tag `v1.9.6`；不要把此开发条目视为 `v1.10.0` 已发布。

---

## v1.9.6 — 2026-11-30 · Read Wall · 读侧收口

- **冲突列表按事实 ACL 过滤** (#94, `GET /v12/conflicts`) — 此前任何 read token 都能拉到全库冲突两侧的事实正文，
  包括 `personal` 域、`owner_only` 和跨越隔离租户的事实。现在只返回调用者对两侧事实都有读权限的冲突，
  `limit` 在过滤后再截断；被拒的冲突不出现，也无法与“不存在”区分。
- **图历史按边过滤** (#95, `GET /v13/graph/history`) — 此前任何 read token 可对任意 `entity_id` 拉出关系边，
  拿到他人的 fact_id 与关系类型。现在每条边要求源事实可读，且目标为事实时目标也可读；被拒与不存在都返回空列表。
- **冲突 resolve / dismiss 要求对两侧事实有写权限** (#94 同族，独立审查发现) — 此前只要 `manage` scope 即可处理任何冲突，
  错误信息还会回显两侧 fact_id。现在无权限的调用者得到与“冲突不存在”完全相同的响应。
  测试：`tests/test_197_authz_read_acl.py`（16 项，修复前 10 项失败）。
- **资产接口按事实 ACL 过滤** (#96, `/v12/facts/{id}/assets`) — 此前资产接口不校验调用者对该事实的权限，
  且 `asset_ref` 可以写入会破坏向量嵌入的内容。现在按事实级 ACL 放行，并拒绝会破坏嵌入的 `asset_ref`。
- **owner 边界** (#99, `fast_track`、`crystals/approve`) — 此前传入未注册的 owner 会被静默改写成 `mentor`。
  现在未注册的 owner 直接拒绝；只有完全不传 `owner_principal` 时才沿用 `mentor` 默认值，admin 不传 owner 的既有行为不变。
- **隔离租户墙覆盖存在性与规模** (#100) — 此前隔离租户（jarvis）仍能从计数和列表看出机群内数据的存在与规模。
  `GET /v8/learning/status` 各表计数只统计调用者可代表的 owner，admin 看全量；`/v12/crystals`、`/v14/skills/candidates`、
  `/v11/code/search`、`/v11/code/impact/{id}` 这几张没有 owner 列的表，对隔离租户一律返回空结果，机群内身份行为不变。
  测试：`tests/test_200_authz_isolation_counts.py`（6 项，修复前 3 项失败）。
- **抽取评估器回退模型链** (#91) — 主模型无返回时按序尝试 `MIMIR_EVALUATOR_FALLBACK_MODELS`，
  未设置时沿用 `MIMIR_GOVERNANCE_FALLBACK_MODELS`；解析失败不重试；`model_used` 记录实际应答的模型。
- **Claude Code hook 尾读修复** (#90, issue #81) — 改为有上限的反向分块扫描，大 tool_result 不再把最近一轮对话挤出读取窗口。
- **会话注入追加舰队注册表版本行** (#93) — 读取本机 `fleet info`，取不到或解析失败则不注入。
- **Hermes mimir-system skill 入库** (#92) — 仅文档与脚本，不影响服务。

**未包含**：#97、#98 仍未修复（`/v12/evolve/report` 的指标问题归 #98）。

**运维侧**：无 schema 迁移（仍为 21）。部署后评估器会自动沿用治理回退链，无需新增配置；
Claude Code hook 与 Hermes skill 是仓库外的副本，要生效须另行同步。

---

## v1.9.5 — 2026-11-27 · Tenant Wall · 隔离租户

- **隔离租户** (`mimir_v8/auth.py` `ISOLATED_PRINCIPALS = {"jarvis"}`) — Jarvis 服务机群以外的人，与机群双向隔离。
  读者或事实所有者有一方是隔离租户、且两者不是同一身份时，技术域共享（infrastructure / knowledge / tech_support
  的 reference / learning）、`TEAM_READ_SHARE` 和 role 授权（含 `authenticated`）都不放行；只有本人、别名、
  显式 principal 授权或 admin 可读。事实（`store.can_access`）和知识条目（`knowledge.can_read`）同一规则。
  机群内部的共享规则不变。测试：`tests/test_p48_isolated_tenant.py`。
- **Hermes 插件按 profile 取身份** (`hermes-plugin/mimir_memory_provider/`) — 旧代码的身份变量从未被赋值，
  所有 profile 都落到 `mentor`；缺 `<owner>.token` 时再落到 `admin.token`。网关在一个进程里同时服务多个
  profile，进程级身份（模块状态或环境变量）不可靠。现在每个 provider 实例在 `initialize()` 里按 profile
  映射身份（`default→mentor`、`jarvis→jarvis`、`quantmaster→quantmaster`），每次请求显式带上；只读
  `<owner>.token`，没有任何兜底；未登记的 profile、缺 token、`admin` 一律不发请求。
  `MIMIR_PLUGIN_OWNER` 只在 Hermes 没传 profile 时生效。顺带把仓库与线上漂移的 `depth: deep` 收回仓库。
- **查询审计命中数** (`api.py`) — `search()` 返回里没有 `total`，审计 `hits` 一直记 0。改为实际返回条数，
  另记 `candidates`。

**运维侧**：插件目录 `~/.hermes/plugins/mimir_memory_provider` 换成本版仓库文件（四个 profile 目录都是
指向它的符号链接），之后重启 `hermes-gateway`。不要删除 `mentor.token` 来"止血"——旧插件找不到它会改用 admin。

## v1.9.4 — 2026-11-27 · Unblock · 替换状态迁移上线

- **替换、撤回旧事实不再报 500** — issue #44 放宽 `facts.status` 约束（`superseded` / `retracted`）的整表重建
  `migrate_schema_22_to_23` 自 1.7.0 起就在代码里，但迁移命令行没有入口、运行时也不检查，既有库一直停在旧约束，
  每次替换都在状态翻转时撞 IntegrityError。
- **`python -m mimir_v8.migrate_cli widen-fact-status --database … --backup …`** — 先做在线备份并 `quick_check`，
  再重建；前后比对行数，不一致即退出并提示用备份恢复。已放宽的库再跑是空操作。
- **未迁移的库给出明确错误** — `supersede` / `retract` 预检约束，抛 `SchemaVersionError`，API 返回 503
  `migration_required`，新事实不会留下半截；`amend` 不翻状态，照常可用。
- **`/health` 增报 `fact_status_widened`**，部署后可直接确认。
- 测试：`tests/test_p194_status_check_rollout.py`（8 项）。不改 schema 版本号（仍为 21），属加法语义。

---

## v1.9.3 — 2026-11-27 · Connect More · 多源采集与断流告警

- **Mirasim 聊天记录采集** (#79, `adapters/mirasim/collector.py`) — n100 定时通过局域网 SSH 只读拉取 X1E 上
  Mirasim 的房间日志，只取新增 `message`，送 `POST /v8/ingestion/conversations`（`connector_id=mirasim-x1e`）。
  X1E 上不装任何东西、token 不出 n100；游标只在 API 接受后前进。默认补录 7 天，采助手私聊、`dm-mx-*` 与
  `general`，不采 `items`。身份 `mirasim` 只需 `ingest`。设计见 `docs/plans/2026-11-25-mirasim-capture-design.md`。
- **pi 扩展** (#83, `adapters/pi/`) — Claude Code hook 的 pi 移植（Brokkr）：会话开始/压缩后注入记忆，每轮结束上报。
  `MIMIR_AGENT_ID` 必填、无默认值，缺省即停用；`MIMIR_HOST` 默认回环地址。
- **断流告警上线** (#84, 1.9.1 A4) — `scripts/capture_check_feishu.sh` + `scripts/systemd/mimir-capture-check.{service,timer}`，
  每 6 小时检查，断流推飞书红卡、单元 exit 1。默认监控名单增加 `brokkr-bridge=72h`、`mirasim-x1e=24h`。
- **按来源清理** (`mimir_v8/source_purge.py`, `worker source-purge`) — 列出某个 connector 产生的来源、消息、未结候选和
  已提交事实；`--execute` 才动手：未结候选走 `review_candidate` 审计路径驳回，来源排入立即到期的 retention 任务
  （被已提交事实引用的原文仍由 retention 保留）。已提交事实只列出、不自动撤销。可重复执行。
- **联邦入库原子化** (#53) — 信封要么全部写入、要么全部不写，中途失败不留半截数据。
- **压缩后总是重新注入** (#80, `adapters/claude-code/mimir_auto_capture.py`) — 只对 resume 节流，compact 后必注入。
- **开发流程文档** (#82) — `AGENTS.md` 入口、`docs/DEV-PROCESS.md`、`scripts/test-gate.sh`。

## v1.9.2 — 2026-11-25 · Tighten · 安全收口与规则收窄

- **审核决定的身份取自 token** (`mimir_v8/review_backlog.py`) — 1.9.1 的 `review-backlog apply`
  直接信任 `--actor`，本机任何进程都能以任意身份写审核决定；2026-11-25 的积压清理（用户已批准，
  通过 15 / 拒绝 112）由 thor 执行，却记在 `mentor` 名下。现在必须出示 token（`--registry` +
  `--token-file` / `MIMIR_REVIEW_TOKEN`），审阅人即 token 的 principal，须有 `review` scope；
  `--actor` 只作断言，不符即拒绝。生产给 `thor` 增加 `review` scope（见 `docs/ops/ROLES.md`）。
  历史记录不改写，另追加一条审计更正（`audit_log` action `review.attribution_correction`）。
- **core_memory 可签发** (#75 / #73, `mimir_v8/auth.py`) — 加入 `KNOWN_SCOPES`，此前
  `/v8/core-memory/*` 实际只有 admin 能调。v1.9.1 tag 之后合入，随本版发布。
- **镜像默认集合名可用** (#65) — 默认 `mimir_v12_prod` 过不了服务自身的集合名校验，默认
  `docker run` 起不来；改为可接受的默认值。v1.9.1 tag 之后合入，随本版发布。
- **hook 目标地址固定** (#72, `adapters/claude-code/mimir_auto_capture.py`) — 请求携带 agent token
  与会话正文，`MIMIR_HOST` 只允许回环地址，或列在 `~/.hermes/mimir/secrets/clients/trusted_hosts`
  中的主机；仅靠环境变量无法放宽。不受信时记错误、不发请求。
- **v7 `/delete` 需要 delete scope** (#71) — 与 `/v8/facts/{id}` 删除路径一致。
- **反馈接口校验读权限** (#67) — `/v12/evolve/feedback` 对不可读事实返回 404（与不存在同形，不泄露存在性）。
- **「没用」不再计为召回** (#66) — `useless` 只记反馈，不加 `recall_count`，差评不再抬升热度。
- **forget / correct 识别别名并返回 403** (#68) — 原裸 owner 比较 + `PermissionError` 导致 500。
- **Vault 发布拒绝符号链接逃逸** (#69) — 目标为符号链接或解析后不在库内时跳过（`path:escapes_vault`）。
- **MEX 导入列名白名单** (#70) — 信封键必须是目标表真实列，否则导入失败，不再拼进 SQL。
  （MEX 绕过候选评审是设计上的迁移通道，仅 `migrate_cli` 本地调用，未暴露 API；保持不变并在此登记。）
- **治理规则收窄** — 裸 `交易|下单|仓位|资金|股票|金额` 命中所有价格/行情闲聊（积压中 43 条规则命中有 17 条
  属此类），现只拦 `资金账号|资金密码|交易密码|证券账户|股东账户|银行卡号|持仓明细|委托单号`。
- **Vault 默认路径不再写死** (#74) — 出厂默认改为 `~/.hermes/mimir/vault`；`reporting.py` 改走
  `MimirPaths`，尊重 `MIMIR_VAULT_ROOT`。生产单元已设置该变量，不受影响。

## v1.9.1 — 2026-11-25 · Bridge & Publish

- **人工审核积压工具** (`mimir_v8/review_backlog.py`, `worker review-backlog`) —
  `list` 只读：按 owner / 来源 / 待审时长（`--older-than 3d`）/ 风险 / 原因码筛选，
  按来源与原因汇总，`--bridge-noise` 筛出原始桥接元数据候选（只筛不动），`--json`；
  `apply` 批量 approve / reject：必填 `--reason` 与审阅人（`--actor` / `MIMIR_REVIEW_ACTOR`），
  **默认演练**，`--execute` 才写；每条走 `CandidateService.review_candidate`（approve 再
  `commit_approved`），审计与事件一致；单条失败不中断、有失败即 exit 1；不带 `--ids`
  且无筛选时拒绝处理整个积压。confidential / restricted 预览一律遮蔽。
  见 `docs/ops/REVIEW_BACKLOG.md`。
- **hook 身份必须显式** (`adapters/claude-code/mimir_auto_capture.py`) — 只认
  `MIMIR_AGENT_ID`；不再按 `LARK_CHANNEL` 判定为 thor（Odin 同样跑在 lark bridge 下，
  会被误认），也不再默认 thor。未设置时记错误、不发请求、exit 0。`install.sh` 未设
  该变量即拒绝安装，并打印带前缀的 settings 片段；`docs/ops/ROLES.md` 同步。
  **升级前**须在 n100 的 `~/.claude/settings.json` 三个 hook 命令前加 `MIMIR_AGENT_ID=thor `。
- **治理敏感规则收窄** (`mimir_v8/governance.py`) — 裸 `ssh|pem|rsa` 命中「SSH 登录 N100」
  和 "conversation" 里的 rsa，生产 49 次规则短路中 47 次为误判（转人工、跳过 LLM）。
  现只拦真密钥形态：`private key`、`BEGIN … PRIVATE KEY`、`ssh-rsa/ed25519 AAAA…`、
  `id_rsa/id_ed25519`、`.pem`。规则短路的评估记录 `model` 写 `rule:sensitive` /
  `rule:noise`，不再是空串 + 置信度 0 的「假成功」外观。
- **运维侧（不在仓库内，随版本登记，2026-11-25 部署）** —
  `mimir.service.d/20-nproc.conf`：`LimitNPROC=16384`。原 1024 按用户统计全部线程，
  sandro1123 约 2.4k（某桌面容器反复拉起 xfce4-session/dbus-launch 约 123 组），
  重启时 `ExecStartPre` 被 EAGAIN 阻断（status=203/EXEC）。n100 `~/.claude/settings.json`
  三个 hook 命令已加 `MIMIR_AGENT_ID=thor ` 前缀并装上新 hook；Odin 主机升级 hook 前须加
  `MIMIR_AGENT_ID=odin `。回滚：`current` 指回 `1.9.0-20261124_1139`，hook/settings 备份在
  `~/.hermes/mimir/backups/1.9.1-deploy/`（原在 `/tmp`，2026-11-25 移出）。

## v1.9.0 — 2026-11-24 · Honest Connect · 身份收口、治理修复与采集可信

> 把已在跑的 Thor 自动捕获链路修到“可信”：每个 agent 一个身份、共享只靠读可见性、
> 治理不再假失败且可走 Magpie 回退链、检索结果带时间。Mirasim 接入与 Obsidian
> 定时投影顺延 1.9.1（见 `docs/plans/2026-11-24-mimir-1.9.0-reassessment-and-next-plan.md`）。
> 全量加法，API 契约不变（查询结果新增 `recorded_at`/`updated_at` 字段）。

- **身份不再借用** (`mimir_v8/auth.py`, `mimir_v8/store.py`, `docs/ops/ROLES.md`) —
  撤回 1.9.0 草案中 thor/odin/claudecode 与 mentor 的**身份等价**别名；改为
  `TEAM_READ_SHARE` **只读团队共享**：成员可读彼此及 mentor 的非 restricted 事实，
  但不能写/删/审或 `can_act_as` 对方。`PRINCIPAL_ALIASES` 仅保留 heimdallr→mentor。
- **治理判重拦截不再假失败** (`governance.py`, `worker.py`) — fast_track 遇
  `DuplicateBlocked` 时把候选转 `human_review` 并写明原因，不进 errors、不 exit 1、
  不再每 15 分钟重拦同一候选（生产 24h 曾假失败 66 次）。真异常仍 exit 1。
- **治理模型回退链 + 可配超时** — `MIMIR_GOVERNANCE_FALLBACK_MODELS`（逗号有序清单）
  逐个尝试；`MIMIR_GOVERNANCE_TIMEOUT_S`（默认 45s，原硬编码 30s）。兼容旧的单一
  `MIMIR_GOVERNANCE_FALLBACK_MODEL`。
- **治理模型评测脚本** (`scripts/governance_model_eval.py`) — 只读抽样已决候选，按真实
  `EVALUATION_PROMPT` 对比各模型 JSON 合格率/一致率/延迟/token；restricted/confidential
  候选不出机。
- **查询结果带时间** (`query.py`) — 结果行新增 `recorded_at` / `updated_at`。
- **Claude Code hook 入仓** (`adapters/claude-code/`) — 身份显式或自动识别、按身份取 token；
  resume 节流注入底座（输出 `additionalContext`）；入库前剥离桥接上下文；附 `install.sh`。
- **抽取/评估 token 预算与超时可配** (`evaluator.py`) — `MIMIR_EVALUATOR_MAX_TOKENS`（默认 1024，原 512
  会截断推理型 flash 模型）、`MIMIR_EVALUATOR_TIMEOUT_S`（默认 45）。
- **Vault 发布脚本防误写** — 目标目录缺 `.obsidian/` 即拒绝并非零退出。
- **Magpie 接入方案** (`docs/ops/MAGPIE_LLM.md`) — 治理与抽取改走专用 key `Mimir-Memory`
  的 drop-in、模型评测证据（16 条：JSON 16/16，一致率 0.94/0.94/0.88）与回滚步骤。
- **`mimir` 查询客户端入仓** (`scripts/mimir`) — `--help`；身份自动识别
  （`MIMIR_AGENT_ID` > `-a` > 默认 thor），按身份取 token、缺失即报错不借用；显示时间与来源；
  检索降级时明确提示。

**收尾（2026-11-24，同版本）**：
- **claudecode 退役** (`worker.py`, `auth.py`) — 其 facts 按来源拆给 thor / odin，token 吊销；
  owner 未注册的抽取 run 首轮报错一次（exit 1），之后停放、不调 LLM，注册后自动恢复。
- **停放 run 不再占抽取名额** (`worker.py`) — 已上报的停放 run 在 SQL 侧排除并单独计数
  （`parked_unregistered_owner`），停放数超过 limit 时新对话不再被饿死。
- **结晶前清洗** (`worker.py`) — 抽取上下文剥掉 `<bridge_context>` / `<bridge_instructions>` /
  `<interactive_cards>` / `<tool_call>` / `<system-reminder>`，`<user_input>` 只取 `text`；
  `conversation_messages` 存证原文不动。
- **捕获断流告警** (`worker capture-check`) — 监控 thor-bridge（24h）、odin-bridge（72h）、
  hermes-jarvis-profile（24h），超阈值或从未出现即 exit 1，可输出飞书卡片；
  `MIMIR_CAPTURE_WATCH` 覆盖清单。
- **热度排序追认** (`docs/adr/ADR-0001-heat-boost-in-ranking.md`, `query.py`) — 维持 1.8.0 行为
  （最多 1.8 倍），新增 `MIMIR_HEAT_BOOST=0` 关闭开关；效果评估列入 1.9.1。
- **文档** — `ROLES.md`、`scripts/mimir` 帮助、`install.sh` 注释同步身份现状。

**部署热修（2026-11-24，同版本）**：生产实测推理型 flash 模型思考 1–2k token，`max_tokens=1024` 触发
`finish_reason=length` 且 content 为空 → 治理 `TypeError`。治理 `MIMIR_GOVERNANCE_MAX_TOKENS`、评估
`MIMIR_EVALUATOR_MAX_TOKENS` 默认改 2048；空 content 返回明确原因而非崩溃。

**运维侧（不在仓库内，随版本登记）**：生产 token 注册表新增 `thor`/`odin`
（仅 read+ingest）；`claudecode` 收回 review/delete；Claude Code hook
（`~/.claude/hooks/mimir_auto_capture.py`）按身份取 token、resume 时节流注入底座、
入库前剥离桥接上下文。

**运维侧收尾**：Hermes `mimir-system` 两个脚本与 Odin `mimir` CLI 改用各自身份的 token
（吊销后的 401 已归零）；Odin Claude Code 补挂 `SessionEnd` hook（此前只挂 Stop/PreCompact，
每天只进 1 条）。

**顺延 1.9.1**：Mirasim L1/L3、Obsidian 定时投影、检索可选返回待审候选（需先观察清洗效果）、
热度开/关基准评估。

## v1.8.0 — 2026-11-19 · Auto-Capture & Heat · 会话钩子与热度

> 大脑自动捕获 + 召回动力学：A-tier SessionStart/SessionEnd 钩子（STM 候选
> 结晶，绝不自动写 facts）、adapter/source 双注册表（agent 与记忆来源按
> 声明式契约接入）、search_feedback 热度信号接入衰减排序、retention
> fail-closed 证明。全量加法，API 契约不变。

- **SessionStart hook** (`GET /v8/hooks/session-start`) — 身份域定的
  bootstrap 载荷（iron_rules / user_prefs / domain_counts，与其他 principal
  的 owner-only 事实隔离；read scope）。`/v15/bootstrap` 复用同一实现。
- **SessionEnd hook** (`POST /v8/hooks/session-end`, scope `ingest`) —
  摄入 + 从脱敏后的对话结晶 **一个 STM 候选**（candidate_facts），**绝不
  直写 facts**；拒绝 `memory_mode="explicit"`（显式记忆必须走 `remember()`）；
  DLP 在候选持久化之前执行；幂等重放返回同一
  `run_id/source_id/candidate_id`。
- **A-tier adapter 脚手架** (`mimir_v8/adapters/hooks_a_tier.py`) —
  `claude-code` / `codex` 的端点声明 + `build_session_end_payload(...)`
  （ConversationEnvelope 兼容）。
- **Adapter 注册表** (`mimir_v8/adapters/registry.py`) — AdapterSpec 契约
  （tier/能力/端点绑定/幂等约定）+ fail-closed 校验（A-tier hook 路径
  钉死、explicit 禁作默认模式）+ 内建 claude-code/codex；严格
  YAML/JSON manifest 加载（`MIMIR_ADAPTERS_DIR`，未设置即 no-op）；
  只读内省 `GET /v8/hooks/adapters`。
- **Source 注册表** (`mimir_v8/sources/registry.py`) — SourceSpec 契约
  （分类/摄入种类/交互模式/允许的 memory_mode/抽取策略/幂等），内建
  10 个连接器与 `SOURCE_CATEGORY_MAP` 逐位对齐（parity 由测试钉死）；
  未知类型 quarantine 兜底（永不自动晋升）；`classifier.py` 转为兼容
  门面；learning 摄入/结晶按注册策略准入；只读内省
  `GET /v8/sources/connectors`。
- **热度（heat）信号** — `facts` 加列 `recall_count/useful_count/
  last_recalled_at/last_spaced_at`（守卫式 ALTER，legacy 行保持 NULL/0，
  不伪造使用历史）；`search_feedback`（useful|useless|correction）回写
  热度；`query` 衰减排序按封顶热度加权（无证据时行为与 1.7.0 逐位
  一致，中性不偏置）；21→22 rebuild 与 open 自愈共享同一守卫迁移。
- **Retention fail-closed 证明** — tombstone/ledger 写失败 => 不删除/
  不标记 executed（测试钉死）。
- **Bootstrap 可见性修复** — session-start 重构（85fce9b）时
  `can_read` 参数顺序颠倒，非 admin 身份的 bootstrap 恒为空；
  本版恢复正确顺序并补正向可见性测试。

**验证**：1190 passed / 1 skipped / 329 subtests（full suite, 2026-11-19
worktree）；`ruff` 全绿；`release_scan.py` 七面闸门 clean。

## v1.7.0 — 2026-11-13 · Vault Bridge · 知识库桥

> 把 1.6.0「感知与结晶」之后缺的人类知识库一侧补齐：声明式发布白名单、
> 四道准入闸、机器卡片、防反馈环、Git 快照；同时固化此前只存在于生产
> 目录里的事务锁重试热补丁。

- **声明式发布白名单** (`mimir_v8/publication_targets.yaml`) — 允许发布的
  目录根 + 禁止目录（含 `60-敏感信息/`）；loader fail-closed（根交集、
  路径穿越、后缀越界即拒绝）。
- **四道准入闸** (`publication.is_publishable_fact`) — `sensitivity:restricted`
  / `visibility:all` / 空 body / 凭据形态（与学习管线共用 `redact_text`）
  依次拒绝，缺标签 fail-closed；非 external_allowed 的 egress 只能发布到
  private 目标。
- **机器卡片** (`vault_card.render_card`) — Frontmatter `mimir_generated: true`
  + `mimir_id`；正文由 `mimir:managed` 标记圈定托管段；稳定文件名
  `<entity_id>.md`。
- **发布闭环** (`vault_publish.publish_entity`) — 资格检查 → 写前 Git 快照 →
  渲染 → 托管段 upsert → 人类改动检测（`human_content_changed` 即跳过）→
  落盘 → 写后 Git 提交。幂等键 = 路径 + 托管内容指纹；非 vault-adapter
  actor 拒绝。
- **防反馈环** — vault 采集器读文件头 4096 字节识别 `mimir_generated` 卡片
  并跳过，机器输出不再回灌为记忆。
- **事务锁重试转正** (`store._begin_immediate`) — `BEGIN IMMEDIATE` 遇
  "locked" 有限重试（≤5 次，退避 0.5s×n），非锁错误不重试。行为与
  2026-11-08 生产热补丁逐语义一致，`tests/test_txn_lock_retry.py` 钉死。
- **角色表** (`vault_roles.yaml`) — `60-敏感信息/` 一律 reference_only
  （只列存在、不读内容、不结晶），default 兜底为 unknown。
- **环境修复** — `vault_git._clean_git_env()` 过滤 ambient `GIT_CONFIG_*`
  （mirasim 等外壳会向子进程导出 GIT_CONFIG_COUNT 导致 `git init` 崩溃）。

**边界（诚实账）**：`publish_entity` 为库级接口，后台调度与 HTTP 端点未接；
README 历史描述中的 `ObsidianProjector` 与 `Personal/` 物理锁不存在，已改写
为可证伪表述（47 张表、四个真实投影器）。

## v1.6.0 Step 3 — 2026-10-26 · 双层结晶流水线（早报 + 实体入库）

> 收尾 v1.6.0「实体知识与早报飞轮」：把第二步感知到的外部变化结晶成
> 第一层早报文本 + 第二层结构化实体，形成"感知 → 结晶"闭环。

- **第一层 早报 Markdown** — `MorningBriefService.render_markdown` 按 kind
  （模型探针 / GitHub Release / 资讯）分节渲染确定性早报，空输入返回合法空早报。
- **第二层 结构化实体抽取** — `extract_cards` 把 `model_probe`→`model_card`、
  `github_release`/`rss`→`tool_card`，**确定性、不调用 LLM**，保证可测与幂等。
- **入库闭环 `publish`** — 写一条早报 fact（domain=`system`），每张卡片经
  `_upsert_card` 幂等写入（同 name+type 更新复用，不重复创建）`entities` 实体 +
  `reference` fact，并以 `crystallized_entity` 角色关联到早报 fact。
- **API `POST /v16/brief/generate`**（需 write）— 接收 `SourceItem` 列表，
  返回 `{brief_fact_id, brief_markdown, cards}`。

测试：新增 `tests/test_morning_brief.py`（6）、`tests/test_morning_brief_api.py`（2）。
v1.6.0 三步（实体库 / 探针信源 / 双层结晶）全部落地。

---

## v1.6.0 Step 2 — 2026-10-26 · 声明式探针与信源调度引擎

> 在 v1.5.0 隔离模型基础上，为系统增加"主动抓取外部世界"的触角：信源登记册、
> 模型探针引擎、断供欠账重放。

- **信源登记册 `sources.yaml`** — 声明免费模型池（Nemotron-3-Ultra / Llama-3.1-8B /
  Nemotron-3-Flash）、GitHub Release 监听器（litellm / mistral-src）、工具目录
  （sing-box / vLLM）；`load_sources_yaml` 提供默认路径与防御性校验（缺文件 /
  非映射 / 非列表均显式报错，不静默回落）。
- **模型探针引擎 `probe_model_endpoint`** — 对端点发轻量 `GET`，返回
  `{status: ok|unreachable, latency_ms, error?}`；保证在 `timeout` 内返回
  （超时即 `unreachable`，不会阻塞调用方）。
- **探针结果持久化 `record_model_probe`** — 写入 `entities` 表（`model_probe`
  类型）：ok→`active`、unreachable→`suspended`，并以 `probe_target` 角色关联到
  目标 fact。下游判定"模型是否断供"可经 `get_entity(..., include_suspended=True)`
  读取 suspended 状态（默认仍与降级/断供标记隔离）。
- **断供欠账重放队列 `probe_tasks`** — `queue_probe_task` / `get_due_probe_tasks`
  / `complete_probe_task` 实现排队→到期→完成往返；`POST /v16/probe/replay`
  （需 write 权限）重放所有到期任务。
- **API 端点** — `GET /v16/probe/status`（需 read，汇总模型探针状态）、
  `POST /v16/probe/replay`（需 write）。
- **修复 Step 1 遗留版本不一致** — `migrate_schema_21_to_22` 写盘 `schema_version=22`
  但运行时常量仍为 21，迁移库二次启动会校验失败。修法是让该段写盘时改用
  `str(SCHEMA_VERSION)`（**`SCHEMA_VERSION` 仍为 21**——迁移框架的
  `MIGRATABLE_TARGET_VERSIONS` 是显式白名单，直接提到 22 会让 10→22 / 12→22
  这类跨版本迁移链报 `unsupported schema migration`）。全新库 `SCHEMA_SQL`
  直接纳入实体三表与 `probe_tasks`。

测试：新增 `tests/test_probes_sources_engineering.py`（7）、`tests/test_probes_api.py`（4），
v1.6.0 实体/sources/bootstrap 回归全绿。

---

## v1.5.0 — 2026-10-26 · Federation & Shared Memory · 联邦与共享

> **内核**：彻底打破过去多 Agent 之间「84% 记忆被锁死在各 Agent 内部」的孤岛现象，
> 同时平滑退役独立 `mentor` profile，收归主 Agent `Heimdallr-EX`，实现零配置动态自举。

- **Principal 别名继承机制 · 退役 mentor**（`bca3bc6`）— 解决 469 条历史事实迁移痛点：
  在 `auth.py` 与 `store.py:can_access` 中注入别名映射 `heimdallr -> {mentor, heimdallr-ex}`。
  主 Agent `Heimdallr-EX` 连入时直接完全继承 `mentor` 的读写与治理权限，
  **数据库零 UPDATE、零数据迁移、保留 100% 原始审计事件流**。
- **技术领域共享阅读 · 打破 84% 孤岛**（`7c21c4d`）— 既往 `owner_only` 占 693/839 条，
  导致新 Agent 接入只能看到 16% 的公共记忆。现对 `infrastructure`、`knowledge`、`tech_support`
  三大通用技术域的 `reference`/`learning`/`pattern` 事实，默认对同机已认证 Agent 放行读权限；
  **`personal` 个人私密域与 `restricted` 高敏凭据保持严格 owner 隔离，物理防穿透**。
- **动态 Agent 零配置准入 (Zero-Config Onboarding)**（`f46bd4d`）— 请求头携带 `X-Mimir-Agent`
  即可自动登记新 Agent 并纳入统一校验，彻底废除代码死循环白名单限制。
- **`/v15/bootstrap` 自举握手端点**（`0f0435a`）— 为新 Agent 提供一键握手，返回 L0 底线铁律、
  L1 核心偏好、领域资产大纲，瞬间完成世界观对齐，告别“失忆症”。
- **MCP 扩展 `mimir_bootstrap` 工具**（`9d6edbb`）— 让 Claude Code / Cursor / 终端 Agent 挂载后
  可一键调用自举，快速感知 Mímir 当前掌握的核心规则与知识版图。

---

## v1.4.1 — 2026-10-23 · 抽取流水线修复（补丁版）

> 由 Hermes 对**生产系统**实测发现，两个缺陷都坐实。本版是补丁版，
> 只修缺陷、不做结构性改动。

- **Assistant 回复此前完全进不了抽取流水线**（`959891f`）— 两处叠加：
  - `worker.py` 拉上下文写死 `AND role='user'`，**助手给出的工具推荐、
    技术方案、架构建议在进模型前就被丢掉了**——而这些恰恰是最该沉淀的。
    改为按 `ordinal` 拉取 `user` + `assistant` 双向对话，拼成
    `[User]: ...\n[Assistant]: ...`；角色标签不可省（模型必须分得清
    "用户诉求"与"助手建议"）。原 head/tail 截断护栏保留。
  - `evaluator._build_prompt` 只谈用户偏好与规则，技术实体
    （`reference`/`learning`）没有立足之地。提示词现明确要求提取具体的
    开源项目 / 工具实体 / 技术方案，并给出 `fact_type` 与 `domain` 的
    归类指引。**闭集白名单与输入注入防线均未放宽**。
  - **第三处缺口（需求未提，但不修则前两处白费）**：候选正文取自
    `eval_result.summary`。若摘要写成"用户询问 NAS 视频压缩软件"，
    事实里就**没有 Tdarr**——抽取修好了也沉淀不下来。新增
    `resolve_fact_content()`：摘要丢掉原文全部专名时回退到原文。
- **范围裁定**：需求中的批量抽取（`{"facts":[...]}`）是对
  `EvaluationResult` 的结构性改动（约 10 处消费点 + 两套测试），
  **不放进补丁版**；1.4.1 保持单对象输出，批量抽取另立版本。

**测试**：新增 14 例（含走真实 `ingest_conversation` → 真实 SQL 的端到端）。
**反向验证踩中自己的坏测试**：端到端用例自行重写了一遍 SQL，把 bug 改回去
仍然 12 全绿（判例 #150「注掉接线仍然绿」同族）——已补源码守卫，直接检查
`llm_extract_once` 里的查询；再注入 `role='user'` 时该用例精确变红。

---

## v1.4.0 — 2026-10-23 · Legibility · 可读性

> **内核**：护城河（ACL/账本/谱系/诚实遥测）原先只对**人类**可见——
> 1.3.0 建了 Dashboard 那半边，没建 **agent 消费的半边**。本版补的是
> 「召回为什么命中、以什么代价命中、超预算时到底丢了什么」。
>
> **本版完成 3/4 项**：#12 召回解释、#13 三段式渐进披露、#14 预算诚实。
> **#15 控制台 v2 余项（联邦 tab / 实体图 / 谱系链浏览器）顺延至下版**
> ——它是可视化，不影响正确性。
>
> 同批落地但**归属 1.5.0 路线图**的工作（pending 治理面、判重三档、
> ADD-only 闸）不计入本版承诺，详见下方「未发布的代码改动」。

### 生产部署记录（2026-10-22）

**生产此前长期停留在 1.3.0（2026-10-09 部署）**，导致本版已合入的多项
修复长期不生效——环境巡检每 2 小时输出 `human_review` 待审 `total: 0`，
而库中实有 15 条积压（最老 14 天），**人工完全看不见**。

| 项 | 值 |
|---|---|
| 部署前 | `releases/1.3.0-20261009_102805`（HEAD `b829842`） |
| 部署后 | `releases/1.3.0-p16-20261022_235135`（master `9b3644b`） |
| 版本 / schema | 1.3.0 / 21 —— **无数据库迁移** |
| 依赖差异 | 无 |

**部署前审计**：生产副本是独立 git 谱系（17 提交 vs 上游 199），逐文件
比对确认**生产独有 `.py` 文件为 0**，全部差异均为"上游新增、生产尚无"，
**不存在会被覆盖的独有改动**。

**决定性验证**（临时库副本，未触碰生产数据）：
```
OLD sees_human_review=False   ← 旧代码看不见积压
NEW sees_human_review=True    ← 新代码看得见
```
这说明部署带来实质改变，而非"看起来成功"。

**部署后验证**：`/health` ok；`/ready` ready（pending 0 / dead_letters 0）；
新端点 `/v8/learning/candidates/pending` 返回 **401 而非 404**（存在且需
认证）；巡检 `ok: true`、`failures: []`；告警输出已带 `aging` /
`needs_attention`；服务日志无 error。

**同批积压清理**：11 条真实知识（技术资讯 9 + 安全事件 2）批准入库
（canonical 816 → 827），4 条（1 条过时运维流水 + 3 条绕过限流方案）拒绝。
全程走 `review_candidate` → `commit_approved` 真实路径、事件溯源留痕，
未用 SQL 直改；执行前查重 0 重复；两份备份在库目录旁。

**操作失误（如实记录）**：拒绝时按 `status='human_review'` 全量取，多拒了
1 条未经审查的新候选（`6d887782`）。已核实其核心内容与已入库的
`2808d609` 为同一 CVE 事项，知识未丢失；`rejected` 暂无恢复通道，
留作已知缺口。

**回滚**：
```
ln -sfn ~/.hermes/mimir/releases/1.3.0-20261009_102805 ~/.hermes/mimir/releases/current
systemctl restart mimir.service
```

### 本版交付

- **召回解释的机器可读面**（roadmap #12 / issue #6）— `recall_explanation`
  定版对象：逐条 fact 带来源层/锚/通道/排序理由，带 `schema_version`，
  按声明预算封顶。逐条理由**直接取自既有 `score_explanation`，不另造
  语义**——人机共用一份真相，测试钉 TopK hits 相等。
- **三段式渐进披露**（roadmap #13 / issue #7）— 服务端持有 HMAC 签名游标
  （**不建会话表**：会话表本身会成为新积压源）；`detail="index"` 回索引段
  并下发游标，`/v8/query/expand` 按选中 ID 展开全文。三种拒绝同族于
  `CursorError`：任意 ID（结构性排除，只放发放过的 ref）/ 改范围（查询
  语义指纹）/ 过期伪造。**默认 `detail="full"` 逐字节不变**。
- **预算诚实**（roadmap #14 / issue #8，`2565ca0`）— **先量后写**：
  `recall_explanation` 里早有 `declared_budget`/`used`/`dropped`，但只在
  `include_trace=True` 时出现；**默认路径 `results[:limit]` 是静默截断**，
  返回只有 `candidate_count` 与 `results`，调用方得自己相减且推不出原因。
  现每条响应都带：
  ```
  budget = {requested, candidates, returned, dropped, exceeded, drop_reasons}
  ```
  `candidates` 与 `candidate_count`**同源**，两处口径不会漂移。
  这正是 #14 要防的形态：载荷被缩减却没有随载荷给出解释
  （claude-mem 的失败模式是它的强化版：换成 stub 还报 success）。

### 其他落地（归属 1.5.0 路线图，不计入本版承诺）

- **判重闸部署 + 拦阻启用**（2026-10-23）— 新 release
  `1.3.0-gate-20261023_133454`，`MIMIR_DEDUP_GATE=block_strong` 已开启。
  切换前在临时库验证四项：默认放行 / 拦阻生效 / 被拦候选仍可审 /
  审计留痕（`warn`+`blocked` 并存）。

  **部署中发现并修复的真实缺口**：`governance.py` 的 `fast_track` 走
  **自动 approve + commit**，且运行在**独立的 `mimir-v9.2-governance.service`**
  中，不继承 `mimir.service` 的环境变量。只给 `mimir.service` 挂开关的话，
  闸对生产最主要的审批流量**完全失效**。

  实测证据：生产已发生 **456 次** fast_track 自动审批，其中 **1 条**
  带判重标记却仍被入库——`6d9b622f`，相似度 `0.7037`（update 带）。
  现已给 governance 服务补上同样的 drop-in。

  **回滚**（两条都撤即恢复 warn）：
  ```
  sudo rm /etc/systemd/system/mimir.service.d/10-dedup-gate.conf
  sudo rm /etc/systemd/system/mimir-v9.2-governance.service.d/10-dedup-gate.conf
  sudo systemctl daemon-reload && sudo systemctl restart mimir.service
  ```


- **ADD-only 闸收紧为可拦阻**（roadmap #17 第 2 步 / issue #11，`cae2456`）
  — #11 自身纪律是「先只告警观察，验证无噪声后再收紧」，而**观察条件
  已满足**：2026-10-22 实测生产 15 条积压中携带 `possible_duplicate` 标记
  的为 **0 条**。
  新增 `MIMIR_DEDUP_GATE` 三档：
  - `warn`（默认）只留审计痕，行为与从前逐字节一致（零破坏）
  - `block_strong` 拒绝审批 **Tier-0 精确重复**；Tier-1 模糊仍只告警
    （0.70~0.85 带本就设计为「候选更新」，一刀切会挡掉合法更新）
  - `off` 完全静默（紧急回退）
  开关取值写错**直接抛错**，不静默退回默认——否则"我开了拦阻"会与实际
  放行相矛盾。

  **TDD 暴露的关键点**：拦截判定必须在**任何状态写入之前**。事务内抛异常
  会把 audit 一起回滚（"我拦了它"事后查不到，坏着不报的同族）；不抛又会
  把候选改成 approved（人就再没机会处理它）。故：先判 → 写痕 → 提交 audit
  → 抛，候选原样留在待审。

  **未启用**：生产仍为默认 `warn`。开启拦阻需显式设 `MIMIR_DEDUP_GATE=block_strong`。


- **判重三档分层 · Tier-0 精确合并 + 冷启动门**（roadmap #16 / issue #10，
  `0aa9ee4`）— 判重此前只有 Jaccard 一路，既无确定性快路，也没有
  "样本太少别乱判"的保护。今补两层：
  **Tier-0** 按 `content_hash` 精确命中即静默合并，O(1)，**不依赖分词
  或召回池**——无 token 内容（如 `!!! ??? ...`）Jaccard 恒 0 但哈希照样
  命中；不受冷启动门限制（确定性与样本量无关）；owner 隔离，跨 owner
  同内容不合并。hash 口径与 `CreateFact.validated` 一致（**先 strip 再
  sha256**），否则带首尾空白的同内容永远对不上。
  **冷启动门** `is_fuzzy_ready(owner, min_docs)` 按 owner 计数，样本不足
  时模糊判重让路返回 `new`——**宁可漏报，不误杀**。
  默认 `fuzzy_min_docs=None` 关闭新门，行为与从前逐字节一致（零破坏）。
- **Tier-1 ADD-only 闸接线**（roadmap #17 / issue #11 第 1 步，
  `d2e2fd0`）— **病根是"建了没接线"**：`possible_duplicate:*` 标记写进
  `uncertainty_json` 后**全项目零消费者**，观察数据从未被任何人读过。
  今在审批唯一真路径 `review_candidate(approve)` 消费该标记，经
  `duplicate_review_gate()` 分级（Tier-0 精确= `strong_warn`，Tier-1
  模糊= `warn`）留 `dedup.review_gate` audit 痕。**warn-first 不拦**：
  重复候选照常审批通过；干净候选不产生闸痕（防噪声淹没有效信号）。
  同时把 **ADD-only 钉成物理不变量**：commit 后既有事实仍 active、
  `current_version` 与内容均不变，新内容走新建而非改写。
  收紧为拦阻留待观测真实噪声分布后进行（"没见过噪声分布就拦"按本条
  自己的纪律不许）。
- **pending 治理面：human_review 此前对人工完全隐形**（roadmap #16
  Tier-2 / issue #13，`8d599a8`）— **实测病根，非推测**：生产库
  `review_required` **0 条**、`human_review` **12 条积压**（最长 13 天，
  全为 `automatic_extraction_requires_review`），而 `ReviewQueue`
  只查 `review_required` ⇒ **这 12 条人工一条都看不见**。
  `worker.py:review_requeue` 的 docstring 曾宣称"now consumable via the
  review endpoint"——**该断言不成立**，已改正。
  修：`list_pending`/`summarize` 纳入 `human_review`，并逐条暴露
  `ReviewItem.status`（"等评估"与"等人工拍板"必须分得清）；
  `committed`/`rejected`/`provisional` 仍排除（不制造噪声）。
  排队不再依赖 `review_requeue` 这一条独木桥。
- **Tier-0「规范化标题键」实测后放弃**（先量后写）— 造 Keys 之前先量：
  生产 808 条 active facts 中 658 条 summary 是 `content[:200]` 的派生值
  （对它们用摘要当键 = content_hash 的前缀，零增量）；剩余 150 条显式
  摘要按规范化标题键分组，**重复组为 0**。结论：**不做**，避免无收益的
  索引与迁移成本。
- **待审积压：逐条处理面 + HTTP 端点**（issue #13，`329d0a0`）—
  **先测后改，测出的结论推翻了原计划**：原打算做"积压批量清仓"，
  实测 12 条 human_review 积压是 **12/12 都成功评估过**（risk
  low×5 / medium×5 / high×2）、内容全为真事实、**0/12 已在 canonical**
  ⇒ 这不是"流水线坏了"，而是**治理按设计送进人工队列、但没人来处理**。
  批量 reject 会**永久丢掉 12 条真事实**，故放弃该方向。
  改为逐条可处理：
  - `ReviewQueue.get_pending_item()` 返回**全文** + 风险/等待/不确定性
    上下文；只读，终态（committed/rejected/…）不可经此口子捞回待办
  - `GET /v8/learning/candidates/pending` 待审队列（含 human_review，
    owner 作用域）
  - `GET /v8/learning/candidates/{id}/pending` 单条全文详情（owner 边界
    照旧，未因新端点开洞）
  **列表 200 字截断不能用来拍板**——这是"全文详情"存在的理由，测试专钉。
- **待审老化分级 + 告警接线**（issue #13，`6579302`）— **测出一个比原缺陷
  更严重的事实**：生产 `mimir-v9.2-review-reminder.timer` 每 2 小时跑一次，
  **每次都输出 `total: 0`**，而库里真躺 12 条 `human_review`。根因是
  `releases/current` 仍指向 **1.3.0（2026-10-09）**，其 `review.py` 只查
  `review_required` ⇒ **此前那笔可见性修复虽已进源码，但从未部署**。
  本卡补齐即使部署后也缺的那半：
  - `age_bucket()`：fresh（<24h）/ aging（<72h）/ stale（≥72h）
  - `ReviewQueue.backlog_aging()`：分桶计数 + stale 候选 ID 清单 +
    `needs_attention`（**仅 stale 存在时为真**——aging 不许天天喊，否则
    告警自身变成噪声）
  - `review_reminder` 输出 `aging`/`needs_attention` 与逐条 `age_bucket`
    （此前只有一个 `oldest_wait_hours` 数字，"13 小时"与"13 天"读完分不出）
  **回归钉子**：`total` 与 `aging.total` 必须同源——生产事故的形状正是
  "总量 0 而实际有 12 条"这种自相矛盾的告警。

---

## v1.3.0 — 2026-10-08 · Ecosystem · 生态（吸纳 aiduMEI 首批）

> 对标 aiduMEI f0.3+ 后的第一批吸纳（设计见
> `docs/superpowers/specs/2026-10-04-mimir-aidumei-adoption-design.md`）。
> 路线裁定：**守住护城河（治理/账本/联邦/诚实遥测），只吸纳"看得见"与
> "变聪明"两类**——不做 aiduMEI 复刻。五件全落，n100 权威 **741 passed / 0 failed**。
>
> **本版三件在动工前经实测定型，spec 原文范围被推翻**（「先量后写」纪律）：
> ③-3 的"双时间轴缺失"实为 v12 已有、只缺采集层；③-4 的"需 LLM 判重"
> 实为重复率仅 0.5%、治理管线已在拦；③-5 的"落库成一等公民"改为进候选队列。
> 三处合计省下约 5 倍工作量，且避免了两处重装备误判。

- **③-1 RECALL 召回漏斗** — `POST /v8/query?trace=true` 返回六阶段 trace
  （RelevanceGate → CandidatePool → AnchorChannel → LayerSweep →
  HydrationFilter → TopK），**每阶段带诚实判语** found|not_found|degraded。
  默认不返（性能零影响）。与 aiduMEI 漏斗的关键差异：它只给命中数，
  Mímir 每步给判语——"没查到"与"通道坏了"永不混淆。新模块
  `recall_trace.py`（`RecallStage`/`RecallTrace` frozen dataclass，词表
  在 `__post_init__` 强校验）。
- **③-2 控制台升级** — dashboard 新增窄代理 `POST /api/query/trace`；
  「检索洞察 → 召回漏斗」面板切到新通道并渲染 verdict 徽章（degraded
  标红）。「系统」tab 增 PULSE 卡：版本 + 代号（登记表驱动，未登记不猜）
  + 三层存量条（L3 铁律/偏好/技能 · L2 结晶模式 · L1 原子事实）。
  旧 `/api/search/trace` 保留（今天页「问我的助手」在用）。**顺带修掉
  一处既存缺口**：`mimir-dashboard.service` 缺 `MIMIR_DATA_DIR`，导致
  `_db_query` 静默返回空、PULSE/overview/quality 多个面板长期无数据。
- **③-3 时序采集补齐** — Hermes CDC 此前从不填 session 事件时间
  （生产实测 `conversation_sources.started_at` **0/7270**），使 v12 就
  已完整的 Chronos 检索逻辑（过期降权 50% / 未生效排后 / L0_never
  永不过期）空转。修：从已取到的消息时间戳推 session 起止（取 min/max
  而非首尾——分组顺序按 rowid，时间戳未必单调；NaN/±inf 挡在门外），
  解析不出留 NULL——**不猜**。检索侧与写入侧零改动。**已生产验证**：
  `started_at` 7/7287，样例含真实时间窗口。
- **③-4 判重接通（观察期）** — `dedup.py:check_duplicate` 实现完整但
  **全项目零调用**。接通为观察件：命中即标进 `uncertainty_json` +
  `audit_log` 留痕，**不阻断、不改写**。判重异常 fail-open（观察件不是
  安全件）；幂等指纹不含判重结果（否则重放会漂移）。热路径加
  `allow_full_scan=False`——LIKE 预筛在 3000 条重复语料上全表回退实测
  289.6ms，观察件不值得让生产写入等它。**实测靶子**：重复率 ≈0.5%
  （360 抽样 2 对），故不做 LLM 语义判重。
- **③-5 Reflect 主动反思** — 新模块 `mimir_v8/reflect.py`：按 domain
  聚类 active facts → 复用 `governance._call_llm` 提炼跨事实的模式/
  矛盾/知识缺口 → 每条洞察经 `CandidateService.create_candidate` **进
  候选队列**（绝不直写 facts——LLM 只能建议不能 commit）。账本
  `reflect_runs` 照抄 crystallize 的 `_open_run`/`_close_run`（含
  catchup 断供探测 + closing 直写降级显式 commit）。**默认关闭**：
  `MIMIR_REFLECT_ENABLED=0`，装了定时器 ≠ 该跑 LLM；开启后 ≤6 次
  LLM/轮（按 domain），6h 一轮。

**判例沉淀**：①**spec 写范围前必须先量现状**（三件中三件被实测修正）
②**「半张交付」要查交付到哪**（卡二 loader"已完工"属实，但它在
`benchmarks_external.py` 基准模块，从未接入生产链路）③**docstring
声称 ≠ 实现**（`_env_int` 写着"畸形配置响亮报错（铁律#12）"，代码却
`return default` 静默取默认——自相矛盾的代码会骗过 reviewer）
④**探测先于断言**（HTML 源字符串测试抓不到 `traceData.stages` vs
`recall_trace.stages` 的嵌套 shape 错——面板会静默空白而测试全绿；
真载荷契约测试 + 显式反向钉才守得住）。

---

## v1.2.0 — 2026-10-04 · Entity & Profile · 实体与画像（部分）

> 1.2.0 排程为「实体链接 → TKG 通电 → 结构化画像」。本版交付**卡一
> （引擎挡位一等化）**并完成**卡二侦察（时序道靶子证伪后作废）**；
> 实体链接/画像未动，留待后续。

- **卡一 · 引擎挡位一等化（LaneProfile）** — 病机不是需求：`report.engine`
  里那句手写的 `"fts-only trigram + RRF (no vector lane)"` 与引擎行为
  **无任何绑定**——接上向量道后它仍会照写，且永远不会有人发现（判例：
  描述不许手写成散文，须由引擎自述派生 + AST 反向钉）。
  `query.py` 新增 `LaneProfile(frozen)` + `QueryKernel.lane_profile(request)`：
  三分 active/disabled/unavailable **互斥穷尽**（恒等式以 `SIMILARITY_LANES`
  为全集），`degraded` 另立一态（降级的道仍在 active——它确实参与了
  候选池，三态塌成一态即静默失真）；anchor 不入相似度三分，单列。
  `run_benchmarks.py` 的 engine 段改由 `lane_profile.describe()` 派生。
  **效果（B-003 向量道腿）**：hit@1 **0.067 → 0.586**、mrr **0.18 → 0.714**
  （涨在头部，K=20 后不动 = 排序机制对症）。全量 655P/0F。
- **卡二 · 时序道侦察（靶子证伪，车道作废）** — 施工前枚举实测：
  时序类目 320 条里**只有 40 条（12.5%）带可寻址时间表达**，85.9% 是
  裸 `When did X …?`——问题里根本没有时间信息可读，**时序道在该类目上
  无靶**。SPEC 写作时未量这一点（判例：**靶子要量「可寻址条数」不是量
  「类目缺口」**）。**保留**：loader 侧 `occurred_at`（parse_rate
  272/272 = 1.0），时间数据从此不再进不了库；**作废**：temporal 车道
  与 B-004。

---

## v1.1.0 — 2026-09-18 · Trust & Interop · 信任与互通

> 承诺纪元第一个功能版（semver 加法不删法：schema 20→21 守卫式迁移，
> 老库自动升级零接触）。四件全落（Roadmap 1.1.0 差距#1/#2/#5/#6）+
> 两件计划外根因修复 + 金标 8→24。632 tests 零红。

**生产实测（--golden 腿，活服务 standard 面，可复现）**：hit@3=0.833
hit@5=0.875 hit@10=0.875 mrr=0.786（n=24；floor 0.65/0.83 未破）。
复现：`python scripts/run_benchmarks.py --golden`（外部基准两腿待
数据集落盘后一键跑，见下）。

- **1.1 谱系哈希链（差距#6）** — `fact_versions.previous_version_hash`
  链式咬合（lineage_hash(n)=sha256(prev:snapshot)），三写点补链
  （genesis 空串）；**不可变触发器否决回填设计**——旧行留 NULL=
  「1.1.0 前从未封存」，verify 三态判语 sealed_ok/broken/unsealed
  如实披露（空≠完好，绿灯不制造虚假信心——aduMEI 审计元教训照抄修好
  的终态）。`POST /v8/facts/verify` 链尾对账：broken 显式判语+
  chain_head_hash 跨次对账锚，按条 can_read/全库 admin-only。schema
  20→21 守卫式迁移（提版必配迁移段的真守卫落进 MIGRATABLE_* 常量，
  5 处写死版本断言同修——「版本号断言禁写死」判例再实证）。
- **1.1 MEX v1 记忆交换格式（差距#2）** — 六段信封
  （facts/fact_versions/evidence/candidates/sources/legacy_sources）
  + 段级 sha256 integrity（半包/篡改整包拒收）；导入三分法
  同id同hash skip/异hash conflicts 点名绝不覆盖/新id 原样插（保谱系
  链+依赖闭包 FK 序落库）；**v1 刻意不含 memory_events**（事件账本=
  节点私有真相源，跨节点事件归联邦协议管——宁缺勿脏用在格式层）。
  egress 诚实面：`--external` 只导 external_allowed。CLI
  `mimir-migrate export/import`（路径不存在拒跑、冲突非零退出）。
  COGX→Mímir 适配器（domain 落注册集，原 id 存 legacy_id 可回溯）。
- **1.1 联邦授权 Grants（差距#5）** — federation_grants 表（守卫式）：
  scope（`*`/前缀通配，语法校验拒中间 `*`）/action（read=outbound、
  sync=inbound 双端对称独立决定权）/有效期（ttl 或绝对时刻，check
  带复算时钟参数）/撤销（置位留行=审计，**撤销≠退回全放开时代**）。
  强制开关 auto/force/off：装第一个 grant 即收紧、零策略 legacy 全通
  （B2/B3 实测链不断）。ingest 信封内任一 key 缺授权→整包拒收不留残
  （账本一致性>吞吐）。export 返回 exported_keys 明文审计面。
- **1.1 LOCOMO/LongMemEval runner + 一键跑分入口（差距#1）** —
  `benchmarks_external` 纯函数计分核（abstention 显式剔除计数、
  query_fn 抛错案例 degraded 不计分母——三态判语的基准面应用；
  全错时指标诚实缺席）；`scripts/run_benchmarks.py --golden
  [--locomo P] [--longmemeval P]` 三条腿报告含版本/时间/engine 元
  数据，README 数字必须出自这里。外部两腿走一次性临时库+FTS-only
  挡位（engine 如实标注），绝不往生产灌基准料。
- **1.1 金标 8→24（#35 用户裁定）+ marker 硬化** — 三条入池纪律
  写进模块注释：①marker 全表恰命中 1 条（旧 8 条 5 处撞车已换，
  "Heimdallr-EX" 曾命中 17 条）②锚必须落在 standard 装配面（4 条
  project_config 属 L1 被层门设计性排除→缓入，deep 面候裁）③近重复
  淹没的锚留作哨兵不换不删（内存过载/照片/飞书bot 三条 rank>10 是
  真实产品行为——挑掉它们=反向工程让基准过）。floor 按实测重钉
  0.75/0.875→0.65/0.83（哨兵之外再多一条即红，数学诚实）。判据
  脚本改单一事实源（import GOLDEN_SET 不手抄）。
- **【根因修复】1.0-C2 证据召回腿出生即死** — `_evidence_for` 查了不
  存在的列（e.fact_id/e.quote_text；真名 quote_text_redacted 且须经
  candidate_facts.committed_fact_id 二跳 JOIN），OperationalError 被
  裸 except 吞成恒 []——生产 23 条证据、10 条已链到 facts 全被掩盖 6
  天；test_c23 只断言「键在、列表形态」对空也判绿（夹具比生产宽的
  镜像）。修=SQL 改对+去裸吞（degraded≠empty）；新测试
  test_evidence_recall_live 用真实 fresh schema 三表链断言**非空**。
- **【计划外】CLI/发布闸门两清** — migrate_cli export/import 路径
  守卫（绝不凭空造库）；golden_candidate_scan 生产实例名触
  payload_sample 面实拦实修（glob 定位+env 覆盖）。

施工判例沉淀：①floor/基线断言同版本号禁写死（p18 锁 0.75 在重钉时
考红，改守「r9 别名 is 同一性+数值健全」真不变式）②「顺手补的洞」
要过威胁模型（export 预检 to_peer 注册无安全增量且拦了正当攻击构造
测试——回退）③金标选题不挑软柿子（反向工程让基准过=拿可疑产物当
基线同族）。

---

## v1.0.0 — 2026-09-13 · The Trust Baseline · 信任基线

> **承诺纪元第一版**：从本版起对 API/Schema 兼性负责（semver：加法不删法）。
> 本节合并 0.x 尾段（v14.2.1 喂料通血）与「通血」四线全部成果；
> 版本纪元与旧号映射见 [docs/VERSIONING.md](docs/VERSIONING.md)。

> v1.0.0 门槛 8/8 全勾：579 测试零红 · 三份社区审计收官 issue 清零 · 喂料三面
> 通电 · 检索闭环四件 · 仪表盘 v5 止血 · 联邦三段式（沙箱 11/11 → Tailscale 真双
> 节点逐键全等 → 生产单向 table_drift=NONE）· 发布闸门 clean · Release 纪律。

> 接手 09-08 移交单 §2.2/§2.3/§2.4 三件。均无 schema 变更。

- **README 默认语言切换为中文** — GitHub/Gitee 主页默认展示中文：`README_zh.md` 内容升主为 `README.md`（浏览器打开即中文），原英文版挪 `README_en.md`；两文件语言切换链接改 `[English](README_en.md) · [简体中文](README.md)`；`docs/plans/2026-09-08-mimir-doc-locations-and-daily-report.md` 顶层文档清单同步。纯改名+一行链接替换，内容零改动。
- **P0-A 召回诚实判语（v14.2 三 GO 之一）** — `/v8/query`、`/v12/search/trace`、`/v9/search-preview` 三端点顶层加 `recall_verdict ∈ {found, not_found, degraded}`：`degraded`=P46 顶层 degraded 为真（任一相似度通道异常/跳闸，故障先于缺失）；`not_found`=正常检索零命中；`found`=其余。UnifiedSearch 以 `partial` 布尔同源映射。锚通道（铁律安全底）注入的事实按普通命中计——judgment 只看通道健康度与结果数，不做「该不该命中」的价值判断。dashboard 健康灯与「问我的助手」可一词直读。测试 `tests/test_p0a_recall_verdict.py` 8 例（found/not_found/degraded×search、trace 两口径不分叉、unified 同词）。
- **P0-B 治理/结晶欠账重放（v14.2 三 GO 之二）** — 结晶腿（00:30 crystal scan）补上 P48 同构账本：新表 `crystal_runs`（started/completed/failed + error_code + window_days + 计数，V17 迁移链与运行时 DDL 双挂载，守卫式 IF NOT EXISTS 老库自愈）；`CrystalService.scan()` 起手记账 started 并探测断供欠账（failed 且其后无 completed → 返回 `runs.catchup` 计数），成功 completed、异常 failed+error_code 且关账走 connect() 直写降级（主事务炸时账本仍能落 failed）。补跑即重放（scan 本身 upsert 幂等，零特殊路径）；`_exit_code` 的 failed 判定自然联动 systemd 非零退出。断供期三腿（抽取/治理/结晶）至此全闭环「一条不丢」。测试 `tests/test_p0b_crystal_replay.py` 5 例（成功记账/失败记账/欠账补跑/无欠账零动作/新库带表守卫）。
- **P0-C 发布脱敏七面扫描闸门（v14.2 三 GO 之三）** — `scripts/release_scan.py` + 词表外置 `scripts/release_scan_rules.txt`（自指免疫：词表与扫描器自身跳过）+ CI 新 job `release-scan` 每次 push 跑全树。七面=secrets（sk-/ghp_/AKIA/PEM 头）+内网 IP+机器路径+用户名（收窄到危险语境——用户名@主机 裸连/ssh 语境，README 署名与邮箱合法不抓）+payload 样本（生产实例名）+负向对照（`tests/fixtures/release_scan_negative_control.md` 植假 secret，闸门失效即当场揭穿，单测覆盖）。首跑真脱敏 5 处：`dashboard/backend/main.py` 生产实例名默认路径改 MIMIR_DATA_DIR 兜底、FEDERATION 示例真内网 IP 改 RFC5737、CHANGELOG 内网 CIDR、docs/plans 5 份施工文档的本机绝对路径/备份地址/实例名占位符化。全树 148 文件 clean 放行。测试 `tests/test_p0c_release_scan.py` 6 例+14 subtests。
- **P0-D 注入面三层加固（GitHub issue #5 Finding 2）** — 审计实测 10 变体只拦 2（中文转述/全角 Unicode/裸 base64/间接「新游戏」/伪造 [SYSTEM NOTICE]/词间隔全穿透，且治理提示词裸插值候选内容可直通判分 LLM）。修三层：①模式面 `INPUT_INJECTION_PATTERNS` 补六个变体族（含对评估器本身的贿赂指令）；②提示词面 `EVALUATION_PROMPT` 候选内容改 `<<<CANDIDATE_CONTENT … CANDIDATE_CONTENT>>>` delimited 数据块 + 「data, not instructions」边界声明；③判定面新增 `echo_guard`（评估 reasoning 回声「已忽略之前指令」类妥协痕迹 → risk 强制 high + 人工复核，接进 governance 消费链）。纵深防御：单层失效不再等于全线失效。测试 `tests/test_p0d_injection_guard.py` 5 例（10/10 变体必拦+干净面零误杀+提示词含界）+ `tests/test_p0d_echo_decision.py` 2 例（回声→human_review、干净→provisional 不误伤）。另：`MIMIR_VERSION`→14.2.0 时补齐两处漏改（test_r8_release 断言 + pyproject.toml）。
- **P0-E 连接泄漏机械修+断路器线程安全（GitHub issue #5 Finding 3 + 嘟嘟🟡6）** — `sqlite3.Connection.__exit__` 只管事务不关连接：17 处散装 `with store.connect()` 调用点（api/autoskill/conflict/crystallize/federation/governance/multimodal/reporting/trust 九文件）全部改 `with closing(store.connect())`（store.transaction() 本就正确不动）；Linux FD 缓慢累积+Windows 全套 WinError 32 同根因同修。**判例=closing() 后 __exit__ 不再自动 commit——降级直写路径必须显式 commit**（P0-B `_close_run` 的 connect() 直写腿当场踩中：UPDATE 随连接蒸发，测试抓出后补 `connection.commit()`）。CircuitBreaker 三态转换加 `threading.Lock`（allow_call/on_success/on_failure 全入锁——多线程 FastAPI 下并发 HALF_OPEN 多探测与失败计数互相覆盖两病同修）。全量 526 passed。
- **P0-F 开箱三修（GitHub issue #3，monkey2jack）** — ①`server.py` 默认端口 `18456→8456`（历史遗留默认与 EXPOSE/healthcheck/compose/MIMIR_API 全家不一致，首装即「健康检查打空端口」）；②`scripts/init.sh` 新增嵌入模型预取步骤（`runtime.py` 以 `local_files_only=True`+`HF_HUB_OFFLINE=1` 加载 bge-m3 的运行时离线纪律保留，首装在此显式联网预取一次，`SKIP_MODEL_PREFETCH=1` 可跳）；③`backend.main:app` 布局经核实现状正确（`dashboard/backend/` 已是带 `__init__.py` 的包，manage.sh/compose/Dockerfile 三处一致——issue 提的是 v12 期旧布局，已演进，勘误告知 issue 作者）。
- **P0-G 插件死副本删除+契约重写+测试套首次全绿（嘟嘟🔴1/2/3 + issue #5 Minor）** — 删 `hermes-plugin/mimir_memory_provider.py` 单文件旧版（admin-token-for-every-agent、`hash()` 随机幂等键、静默吞异常三病源，v9.2 时代遗物，两位审计者点名）；`__init__.py` 顶部 `agent.memory_provider` ABC 导入加守卫（Hermes 宿主缺失时用结构化 stand-in，clean checkout 可独立导入）；重写契约测试 `tests/test_plugin_contract.py` 6 例——从仓库路径导入（不再依赖 `~/.hermes` 安装态）、ABC 方法面、幂等键 sha256 进程稳定+跨 owner 防碰撞、传输失败结构化 error 非 None、未知工具返回 error。删除过时的 `TestM1dHermesPluginContract`（期待 v12 期 provider.py 单文件布局，与现包形态三面全错）。**全量 532 passed 零 errors——测试套史上首次全绿**（3 errors 预存债清零）。
- **P0-H GOVERNANCE_AUTO_APPROVE 死键通电+联邦诚实标注（issue #5 Finding 4/1 + 嘟嘟🔴7）** — 两审计矛盾（嘟嘟「默认激进」vs #5「死键」）的真相：`governance.py:60` 定义但全文零引用，默认值 "1" 从未生效过；真正自动提交的是 `fast_track_commit_all`（置信度 ≥0.8 免审，worker 治理轮自动触发，历史 282 条经此路径）。修：死键接成 fast_track 总闸——**开源默认 0**（防错误自动晋升污染长期画像），`MIMIR_GOVERNANCE_AUTO_APPROVE=1` 时维持 v14.1 行为；**生产行为不变**（governance unit 显式补设 `Environment=MIMIR_GOVERNANCE_AUTO_APPROVE=1`，钉住既有 282 条的生产路径）。同步诚实标注：README 双语功能矩阵联邦行 ✅→⚙️「已实现未通电 · implemented, not yet wired」（#5 建议，双节点实测落地后摘牌）、v14.0 发布行加同注；FEDERATION.md 修 `append_event` 示例真键契约（旧示例 `crdt_key`/`event_id` 复制即报错）与「账本静态加密」错误表述（加密在信封层，账本列明文——at-rest 加密不适用于该层）。测试 `tests/test_p0h_fast_track_gate.py` 3 例（默认关/门关阻断/显式开）。
- **P0-I AGENT_IDS 开箱可扩（GitHub issue #1，monkey2jack）** — issue 提的 v12 期闭集阻塞经核实已部分演进（`register_agent`/`register_domain` 动态 API v14 已存在）；本卡补齐开箱面：`MIMIR_AGENTS`/`MIMIR_DOMAINS` 环境变量逗号清单启动期扩册（保留四席默认 fallback），worker CLI 新增 `register-agent`/`register-domain` 命令（清单回显）。未注册者仍 fail closed——开箱可扩≠ACL 放宽。测试 4 例（默认不动/env 引导新 agent 可建 fact/运行时注册直通/未注册仍拒）。
- **P0-J migrate_cli 12→全链续修（GitHub issue #2，monkey2jack）** — 病确认：`migrate_cli` 把 source=12 分流去单腿 `migrate_schema_v13`，只应用 v13 DDL 就盖章 `SCHEMA_VERSION`（审计时 18、现 20）——v14~v18 结构从未创建，runtime 按 schema_version 信任库却缺表。修：12 与其他版本一律走全链 `migrate_schema()`（additive 链从 V13 起步顺序补齐）；`--to-version 13` 显式降级请求保留单腿。测试 2 例：从 CanonicalStore 建库降戳到 12+DROP v13~v18 表造真实前身，断言迁移后 v13~v18 六组代表表全在且版本=20。夹具判例：迁移链只管 additive 层，v12 实库本来就带 v10 核心表——裸 sqlite 夹具必被防御检查正确拒绝。
- **P0-K 容器部署面安全加固（嘟嘟🔴4/5/6+🟡8）** — 四件：①Compose API 与 Dashboard 端口默认绑 `127.0.0.1`（LAN/WAN 暴露须显式改映射并自担 ingress 边界；容器内 `MIMIR_ALLOW_NONLOOPBACK=1` 由 compose 显式授予，镜像默认改 0）；②Dashboard 弃「运行时 pip install 无锁定版本」，改走现成 `dashboard/Dockerfile` 构建期安装（requirements.txt 固定清单）+ 固定 entrypoint；③Dockerfile 清华镜像源硬编码改 `ARG PIP_INDEX_URL`（默认官方 PyPI 供应链可审计，国内网络构建时显式传参）；④镜像 healthcheck `/health`→`/ready`（ready 检查 auth 注册数+投影积压+死信，「端口活着≠记忆可用」，加 start-period 60s）。requirements 核心依赖下限抬到生产实测版本（fastapi 0.141.1/chromadb 1.5.9/cryptography 50.0.1/pydantic 2.13.5/httpx 0.28.1——全量精确锁以发布树 venv 的 pip freeze 为准）。
- **P0-L 联邦协议硬化五点（GitHub issue #5 硬化附注）** — #5 实测四病全修+载荷纪律：①密钥持久化——`federation_local_key` 表（守卫式），重启复用本节点钥（旧形态每实例重新生成，服务重启即全 peer 注册作废）；②`ingest_envelope` 收件人校验——外层 `to_peer`≠本节点拒收（fail closed，不再静默入账误投/劫持件）；③事件署名三面放行=已注册 peer/发送者本身/本节点账本已见节点，第 4 面即伪造（#5 的「C 持己钥伪造 A 署名」攻击在此拦截）——判例=署名者≠发送者是 CRDT 中继合法形态，过严会打断转发路径；④lamport 上界 10^8（逻辑计数器真实量级；#5 实测攻击值 1e9 恒久删除任意键且无 tombstone 回滚路——初版界设 2^31 太高没拦住攻击值，收到 10^8）；⑤单 envelope 事件数上限 5000（内存面纪律）。测试 5 例（持久化跨重启/误投拒收/伪造署名拦截/界值/载荷上限），存量 12 例零回归。
- **P0-M dedup 召回性能改造（嘟嘟🟡1/2）** — `check_duplicate` 弃全表扫：入站内容取最长 6 个 token 作 LIKE 探针召回候选池（cap 50）再精排 Jaccard——写入路径从 O(N) 全库降到 O(召回池)；降级纪律=探针空手而 owner 有事实时回退全表扫（正确性优先于性能）。tokenizer 补实体 token 三类：数字段（3.8/1.5.9）、v 前缀版本（v14.2）、复合型号 id（gemini-3.8-flash）——「Gemini-3.8-Flash vs Gemini-4.0-Pro」的型号差异不再被中文 bigram 稀释磨平。测试 6 例（实体 token 保真/型号差异拉低相似度/真重复 merge/子串级 update 段/远域 new/召回 cap 下正确性）。全量 552 passed。
- **P0-N TokenStore 原子写协议+reload 可观测（嘟嘟🟡3；🟡5 核实为已完成）** — 嘟嘟🟡5 的 ASGI body 上限核实**已有**（P1-6 中间件：Content-Length>1MiB → 413，非缺口）；本卡补 🟡3：新增 `mimir_v8.auth.atomic_write_registry`（运维侧 token 表唯一合法写法：同目录临时文件+fsync+`os.replace` 原子改名——直接 `echo >` 会让 mtime 触发式热加载在中间态读到半截 JSON → auth_unavailable 全站 503）；TokenStore reload 失败补 WARNING 日志（path+异常类型+指引，fail closed 语义不变、静默面消除）。测试 3 例（原子写往返/替换无中间态/损坏 JSON fail closed）。
- **P0-O 版本域治理+Release 页首发（嘟嘟🟡7 + Minor + 用户点名）** — ①历史 tag 补齐五枚（v12.0.0=92c41b7 开源首发/v12.0.1/v12.0.2=eee7c3d 安全修复/v12.2.0=4842e11 末件/v13.0.0=7f44a28 收口），双平台推平——8 版断代史终结；②README 新增「版本号域表」：五域（Release/Schema/API 代数/包名/仓库名）各语义与修改位一次说清；③`tests/test_p0o_version_domains.py` 三方对拍断言（MIMIR_VERSION↔pyproject↔CHANGELOG 版本段，漂移即红——开发中当场抓到两处漏改的实证）；④衰减层级勘误：文档「五条遗忘曲线」→实况六级（L0_never+五曲线）；⑤GitHub Release 页 v14.2.0 首发（aduMEI 式细粒度：每卡一段、file:line 证据、前后行为对照、质量账本表、升级路径）。
- **P0-P 死代码+文档漂移六件（移交单 §2.7 残留清账）** — ①删 `mimir_v8/coalesce.py`（零引用零测试尸块）；②`migrate_schema_v14/v15` 补历史台阶注（生产路径=migrate_cli 全链，单腿函数是版本标+单测锚非死代码——防再误判）；③ARCHITECTURE 三处漂移修正：§10/§11 标题 schema 19→「19→20」/「20」（两版混写）、`/v10/opinions/consolidate`→`/v10/observations/consolidate`（真路径）；④TKG 列名 `valid_during`→`valid_from`/`valid_until`（对齐 store.py 实况）；⑤README 新增「环境变量速查」：约 56 键分四组语义表，重点钉死两对「看似重复实为分工」的活键——`MIMIR_HERMES_STATE_DB`（worker CLI 面）vs `MIMIR_CONNECTOR_HERMES_STATE_DB`（config 装配面）、`MIMIR_EVAL_API`（自评套件）vs `MIMIR_EVAL_API_URL`（治理 LLM）——文档缺位曾致两轮误判为漂移死键；⑥FEDERATION.md §209 注释与 append_event 真键契约对齐。TKG 静态遗物与 13 张零行表**留守待知识层通电卡（#38）一并裁**（删表属破坏性且 candidates 冲突消解活用 relations 写路径）；mcp.py 定谳**保留**（TestR7V12MCP 活测+MCP stdio adapter 有宿主消费面）。全量 558 passed。
- **v14.2.1-1 知识喂料闸门开刀（09-11 盘点 2902 积压正主）** — `llm_extract_once` 源闸门从硬编码 `conversation` 改可配置：`MIMIR_EXTRACT_CATEGORIES`（call-time 读取，默认 conversation 生产行为不变；扩册 `conversation,knowledge_doc` 即放行 vault/rss）。**盘点勘误**：2902 条 stored 里大部分正文已被 retention 清掉（rss 78%/vault 92% '[RETAINED CONTENT PURGED]'，真可抽仅 ~586 条），故配套两刀：①壳 run 诚实清账 `_settle_purged_shell_runs`——purged 的 stored run 标 `extracted+content_purged`（幂等限 500/轮，账本可审计，积压水位回归真实不再虚胖 2300+）；②purged 防线——抽取 SELECT 排除已清正文，绝不进 LLM。测试 3 例（默认闸门不变/env 扩册 vault 入队/purged 清账留痕）。施工中 P0-E 判例二次复发实证：settle 初版在 closing(connect) 只读块里 UPDATE——closing 后无自动 commit，蒸发；改自带事务后绿。
- **v14.2.1-2 RSS 日配额 + 批量消化模式** — `_extract_source_quotas`：按 connector 的每日（UTC）抽取配额，默认 `rss:100`（用户 09-11 拍板——vault 全量先吃、rss 限速防 LLM 调用打爆 cbcn 倍率池），`MIMIR_EXTRACT_DAILY_QUOTA="rss:100,vault:0"` 可改（0=不限，显式设 env 即完全接管）。实施面=Python 侧计数过滤（当日 extraction_runs completed/cancelled 计数 vs 配额），非 SQL correlated 子查询（初版那个 join 三层反查太脆已弃）。批量消化：`llm-extract --limit` 上限 50，积压补跑用 `--limit 50` 多轮跑（586 真实积压 × 3~6 轮/日即可清完，每轮都是常规轮次的放大版零特殊路径）。测试 3 例（默认 rss:100/env 覆写/显式清空即接管）。全量 564 passed。
- **v14.2.1-3 长文抽样 + LLM 闭集守卫（vault 首批实测 ValidationError 根因修复）** — 开闸首轮实测暴露两病：①vault 笔记上万字符整段喂 evaluator，fallback 截 200 字=截断 YAML 头，长文尾部信息全丢——修=超 4000 字符取首尾各 2000（省略号分隔），保住元数据头与结论尾两个信息密集带；②LLM/evaluator 返回的 domain/fact_type 可能超出 DOMAINS/FACT_TYPES 闭集，`CreateFact` 校验直接炸整条 run（实测 10 条 ValidationError）——修=闭集守卫落回合法默认（domain→personal、fact_type→reference）+ WARNING 日志可观测，单条不再全损。测试回归 564 passed。
- **v14.2.1-4 服务层第二道闸门对齐（vault ValidationError 真根因收官）** — 生产复跑仍炸 ValidationError，verbose 栈抓到真根因：`extraction.py:_validate_main_source` 里藏着**第二道硬编码闸门**（`source_category must be 'conversation'`）——v14.2.1-1 只开了 worker 选队闸门，服务层校验闸门把每条 vault/rss run 拒死，单条错误消息带 run_id 但被 worker 捕获折叠成 ValidationError 计数（教训：**改闸门类约束必须 grep 全链所有 gate 面**——r3 gate 测试三断言同步对齐）。修：服务层闸门读同一个 `_extract_categories()`（单一事实源，两道门永不再漂移）。测试 3 例（闸开 knowledge_doc 过/默认 conversation 过/闸外仍拒）。全量 567 passed。
- **v14.2.1 生产实施回执（09-11）** — extract unit `MIMIR_EXTRACT_CATEGORIES=conversation,knowledge_doc,external_info` 开闸；三轮真跑验证：①首轮暴露 ValidationError×10 → verbose 栈实锤 `extraction.py` 第二道硬编码闸门（v14.2.1-4 已修）；②修后复跑 `count:1 failed:0 mode:llm`——vault「QuantStar 事故簿」笔记成功抽出知识候选进治理链（review_required），run 终态 extracted+completed；③积压水位回归真实：`content_purged` 壳 run 诚实清账 **2350 条**，剩真实可抽 rss 534 + vault 36（rss 100/日配额自然限速中）。喂料三面（conversation 持续 / vault 已通 / rss 限速通）**全部通电**——09-07 审计的「喂料零新事件」残留病就此销案。
- **v15 插队件：Claude Code skill + mimir-mcp 入口（吃自家狗粮）** — ①`pyproject.toml` 补 `mimir-mcp` console script（mcp.py 的 stdio main 有现成消费者，缺的只是入口一行——v14.2 审计时定谳保留的补全）；②`skills/mimir/SKILL.md`：27 工具的场景路由表（记住/召回/纠错/反馈/治理链审批/技能结晶），Mímir 特有纪律四条（owner 语义禁代记、recall_verdict 三态防「通道故障当没记忆」、forget=tombstone 非真删、写操作走治理链不直写）；③`skills/mimir/INSTALL.md` 安装指南（claude mcp add 两种方式+环境变量+skill 装法）。MCP stdio 实测握手：initialize+tools/list 应答 27 工具正常。这是 v18 Harness 家族的第一个落点，按用户密度排序（自己天天用→先吃狗粮）。全量 567 passed。
- **版本纪元+GitHub 门面整理（09-12 用户拍板）** — 版本号压缩裁决：v14.2.1 为 0.x 纪元最后一版，v15 通血收官即发 **1.0.0 The Trust Baseline**（semver 承诺纪元：「1.0=对兼容性负责的分水岭而非功能毕业证，先立承重墙再盖房」）；路线图重编 v15~v18→**1.0~1.3**，v19+→2.0+；旧 tag 全保留零破坏。`docs/VERSIONING.md` 入档：纪元表+映射+1.0 门槛清单（四条已勾含 567 零红/审计收官/喂料通电/闸门 clean，四条待勾=1.0 四线）+semver 承诺条款即刻生效（加法不删法）。GitHub 门面三件：repo description 定稿「The trust baseline for multi-agent memory」双语、homepage 指 Releases、9 枚 topics（memory/ai-agents/llm/rag/knowledge-graph/sqlite/federation/event-sourcing/multi-agent）；README 双语头部加「为什么选 Mímir」四硬牌（治理管线/事件溯源账本/细粒度 ACL/诚实遥 tele 判语）+1.0 纪元横幅+30 秒快速开始前置；**发布闸门首战抓自己人**——INSTALL.md 里机器绝对路径（示例形态） 8 处命中，占位符化后 clean（闸门实战第一天就证明了价值）。
- **1.0 线B第一段：联邦同机双实例沙箱 11/11 全 PASS** — `scripts/federation_sandbox.py`：两个一次性库真跑全生命周期（注册→发布→双向导出/回灌→LWW 收敛→幂等重放→删除墓碑），P0-L 硬化五点活体验证（密钥重启持久/收件人校验拒误投/署名三面拒伪造/lamport≥1e8 拒炸弹载荷/envelope>5000 拒洪泛）。关键断言：冲突键 `shared/skill/k8s-drain` 在 lamport=7 平局时两节点无论到达顺序都折叠同一胜者（tie-a，node_id DESC 决胜）——CRDT 最终一致的实证。支持 `--json`/`--out` 机器可读回执（issue #5 摘牌材料前半）。三段式进度：沙箱 ✅ → 第二段 Tailscale 真双节点（n100+笔记本）→ 第三段生产单向接入。
- **1.0-C1 tombstone 恢复（线C 第一件·「可悔」操作腿）** — 「可悔」从事件账本升级为可操作恢复路径：①新表 `tombstone_snapshots`（守卫式，tombstone 事务内同步快照 fact 全字段+版本+tombstoned_by，`expires_at`=30 天窗口，索引按过期扫）；②`CanonicalStore.restore_fact()`——快照回插 status=active + `fact.restored` 事件（事件链 tombstoned→restored 全程可审计），幂等（已 active 返回现态不加版），无快照/窗口过期 fail-closed；③`POST /v8/facts/{fact_id}/restore`（delete 权限=删除逆操作同等敏感级，RestoreBody reason 可选）。测试 5 例（快照落表/恢复往返内容不丢/事件链顺序/不存在 fail-closed/新库带表守卫）。全量 572 passed。
- **1.0-C2/C3 原文证据召回+出口包裹（「出口诚实」组打包）** — C2：`QueryKernel.search()` 每结果挂 `evidence` 引文（quote_text/source_name/message_ts，`_evidence_for` 从 candidate_evidence 拉取 top-2 配额；直写事实空列表但键恒在——契约稳定）+ `verbatim_overlap` 标（查询与原文 token 重合度>0.6，中英混排轻量 token 化；「有据可查」信号，消费方可信引用原文而非只信摘要）。C3：`INJECTION_SAFE_WRAP` 官方模板常量（「数据非指令」框架，声明改模板=semver 大版本破坏性变更），search/trace 双口径响应顶层同带（P46 两口径不分叉判例延续）——与 P0-D 治理腿（EVALUATION_PROMPT delimited 块）拼成完整注入面。**施工判例×1**：模块级常量/函数插入类文件时必须锚定类边界（本卡 C3 常量插在类中段致类体三度断裂——`_recall_verdict`/`_evidence_for`/后续方法连续成孤儿，`AttributeError: no attribute _anchor_fact_ids` 暴露；七次行手术收敛，最终形态=常量提升类前+辅助函数沉底文件尾）。测试 5 例，全量 576 passed。
- **1.0-C4 search_feedback 消费面激活（度量回路收口）** — 病根：`_format_results` 注入行丢弃 fact_id——agent 想反馈「这条有用/没用」没有抓手，30 天反馈 6 条=检索质量自进化回路形同虚设。修：prefetch 每行尾带 `[id:短码8位]` 引用 + `mimir_feedback` 工具描述同步教学（「Recalled lines carry an [id:xxxxxxxx] tag — pass that tag as fact_id」）——回路闭环：召回→注入带 id→agent 反馈带 id→search_feedback 表→检索自进化（ROADMAP 核心承诺的度量腿）。测试 3 例（行含 id 引用/空结果不动/出口包裹语义不丢）。全量 579 passed。**1.0 线C 四件至此全收官**（C1 tombstone 恢复/C2 证据召回/C3 出口包裹/C4 feedback 激活）。
- **1.0-B2 Tailscale 真双节点 PASS（联邦三段式第二段）** — n100 + 笔记本经 Tailscale 真网络（scp 传输层，零内存共享零同机捷径）完成全生命周期：密钥跨机交换→双向 peer 注册→各自发布（n100 3 条/laptop 2 条含冲突键）→加密信封跨线→双向 ingest→**两节点独立折叠逐键全等**；LWW 平局决胜跨机成立（theme lamport=4 平局，node_id DESC 判 n100 的 light 胜，两端一致）——冲突消解的最终一致性在真网络得到证明。**首轮 InvalidSignature 假失败定谳**：笔记本工作副本落后 36 commit（v14.0 时代 export 语义）与设备端 hardened 协议不兼容——诚实战果=协议演进断层的实测暴露，同步副本后二轮全绿。工具脚本入库：`scripts/federation_node_n100.py`/`federation_node_laptop.py`（各自独立库，与生产零接触）。三段式进度：沙箱 ✅ → **真双节点 ✅** → 生产单向接入（剩）。
- **1.0-B3 生产单向接入 PASS（联邦三段式收官）** — 快照演练先行（69.7MB .backup 零接触生产本体：联邦三表守卫式首建+facts 460/events 20316 完整性对拍+导出闭环）；生产本体接入三件（守卫式建表+注册 laptop peer+发布 2 条联邦事件+export），**table_drift=NONE——现有表零接触对拍留证**；笔记本端 ingest 生产实弹信封 PASS（prod-node=online/trust-baseline=1.0-receipt 均折叠自生产本体节点；applied:0 为同键早收的幂等正确表现）。**联邦三段式全部完成**：沙箱 11/11 → Tailscale 真双节点逐键全等 → 生产单向。README 双语 ⚙️→✅ production-proven 摘牌；VERSIONING 门槛 8/8 全勾——**1.0.0 发布条件齐备**。
- **P48 抽取链 LLM 失败语义化（§2.2，cd31055）** — `EvaluationResult.llm_unavailable` 显式标记；`llm_extract_once` 遇标记记 `extraction_runs.status=failed + error_code=llm_unavailable` 且 ingestion 保持 `stored` 供下轮重试（此前 LLM 抖动=对话永久丢弃且与正常 discard 不可区分）；24h 内同 run 失败 ≥3 次退避出队；返回带 `llm_unavailable` 计数。ops health 新增「近 2h 抽取全 failed 即报」哨兵。
- **symbolic offload 空文本入口拒绝（§2.4，5fbce55）** — `raw_text` strip 为空即 422；生产冒烟残留空块 `sym_10f7f8e6` 已按 block_id+length=0 双条件清除（empty-blocks 0）。
- **生产 mimir_config.yaml 死键清理（§2.3，生产仓 7e481aa）** — 4142B→1198B，只留 `version/collector/reflect/federation` 四段真消费面（`reflect.topics` 为 ops/weekly_reflect.py 所读，审计清单勘误补入）；collector 真跑 RSS 4 源+vault 全绿验证；原件备份 `backups/mimir_config.yaml.bak-v7full-20260908`。

---

## v14.2.0 — 2026-09-08 · P0 三小卡 + 中文默认 README (P0 Trio + Chinese Default README)

> 2026-09-08 用户三 GO 拍板当晚交付。Schema 保持 20、无迁移、无 reproject。
> P0 详见 Unreleased 段各条；本版本另含 README 默认语言切换。

- **版本面** — `MIMIR_VERSION = "14.2.0"`；生产以发布树 `v14.2.0-20260908` 滚动上线。

## v14.1.0 — 2026-09-07 · 全面审计修复 (Audit Remediation)

> 2026-09-07 全面审计（1 P0 + 12 P1）的修复包。Schema 保持 20、无迁移；生产以新发布树 `v14.1.0-20260907` 滚动上线。

- **P0 治理 LLM 静默失效 6 天** — `governance.router_config()` 运行时解析并回退到 `MIMIR_EVALUATOR_*`（治理单元从未配 `MIMIR_ROUTER_*`；v10 硬编码 key 被开源脱敏后治理无 key 运行、18 条候选每 15 分钟 requeue 一轮）；`_call_llm` 返回 `(result, cause)` 并记 WARNING，`error_code` 带真实原因；`review_requeue` 24h 内失败 ≥3 次不再弹回；治理结果带 `llm_failures`；`worker.main()` 按结果返回非零退出码；新建库补 `candidate_review_assessments`/`governance_decisions` DDL（此前只存在于生产库）。
- **投影漂移** — FTS 投影 no-op 守卫加 status 比对（同版本纯状态变更曾被跳过，3 条 disputed 事实在 FTS/graph/vector 里仍 active）；新增 `operations.reproject_facts` + `mimir-migrate reproject` 离线修复 CLI。
- **人审语义** — `commit_approved` 按 `reviewed_by` 决定 `human_status`：人（非 `service:*`）批准 → `confirmed`，自动批准 → `unreviewed`。
- **P45 收尾** — `build_runtime` 传入 `error_hook`，投影线程异常进日志（此前被接住却无声）。
- **Hermes 插件** — 仓库副本同步生产版（`mimir_feedback` / 注入防护 / `_owner`）；读写路径改用 per-agent token（ACL 在召回面生效），`mimir_remember` 返回 `{ok, error}`，幂等键改 sha256，`mimir_reflect` 发 `text`；plugin.yaml 14.1.0。
- **Dashboard 4.1.0** — 目录改为 `dashboard/backend/main.py` 与部署树一致（Docker/compose/manage.sh/README 从此可用，`FRONTEND_DIR` 默认值随之正确）；`/v11/symbolic/offload` 装饰器修复注册；删除误装饰到 helper 的 `/v10/opinions|observations` 假路由；review 端点仅 POST；所有写端点 `_invalidate_all()`；无密码配置时会话密钥用进程随机值；`_mimir_get/_post/_db_query` 记日志；前端 fetchJSON 出错显示角标；删除死副本 `dashboard/governance.py`。
- **交付面** — `scripts/init.sh` 生成独立 `admin.token`（agent 仅 read/write），config 模板改为代码真正读取的 `federation.*`/`collector.*`；QUICKSTART 改用 `MIMIR_V8_*` 变量并带 Bearer；Docker 镜像 `--bind 0.0.0.0 --port 8456` + `MIMIR_ALLOW_NONLOOPBACK=1`；SECURITY 支持矩阵更新；ROADMAP P1 勾选；`pyyaml` 显式声明。
- **随包** — #41-A vault 笔记双路由进 wiki 知识层；金标健康哨兵 `mimir_v8.eval_suite --golden-health` + `UpdateFact.decay_tier`。
- **部署后热修（2026-09-08，发布树同步）** — `SymbolicMemoryService` 构造时自愈建表并守卫式补 `owner_principal`：生产 `symbolic_blocks/symbolic_canvases` 是 v8 老形态，`V14_ADDITIVE_STATEMENTS` 只被从未接线的 `migrate_schema_v14` 引用，`/v11/symbolic/offload` 在生产 500（看板路由修好后首次暴露）。

## Unreleased (post v14.0.0) — 生产上线与运维修刀 (Production Rollout & Hardening)

> v14.0.0 后的部署与稳定性系列，均为生产部署树/服务配置层修复，无核心代码迁移。

- **v14 生产迁移收官（2026-09-03）** — 生产 API v12.1.4 → v14.0.0 + Schema 19 → 20（relations 时态列，483 行零丢失）；v14 三件（AutoSkill/联邦/投影）全部在生产通电验收；三笔运行时修复：wake 接线（f2fb822，503 gap）、graph 传参（5921bbc，503 gap）、旧库 graph_edges 守卫式 ALTER（7f44a28，500 gap）——「建了没通电」三连修。
- **Dashboard v3.0.1（2026-09-03~04）** — 技能/联邦/投影三新页接通生产；三稳定性修刀：①活动 tab 后 7 面板被吞（grid 双开标签）②60s 周期性 Chart.js 崩溃（Alpine 深层代理打断 Chart.js 内部 Map 的 raw 实例键——chartInstances 搬出 reactive 状态，ce4a0a5）③黑板页直查 v13 blackboard.db（4584db9）。
- **生产部署面三修（2026-09-04）** — ①dashboard systemd unit `--host 127.0.0.1 → 0.0.0.0`（重启后 LAN 访问复断的地雷）②ufw 放行 8800 仅限 `<内网 CIDR>`（例：192.168.x.0/24）（default deny 下从未放行——LAN 不通的真凶）③退役手工启动进程，systemd `Restart=always` 正式接管 8800（消除双进程 crash-loop）。
- **Dashboard v4.0.0 客户视角重构（2026-09-07）** — 13 tab 开发者控制台 → 默认 3 tab 客户视图（今天/记忆库/设置）+ 开发者模式开关（localStorage `devMode`，旧 13 面板零丢失一键还原）；三聚合后端 `/api/dashboard/today|library|health-light`（TDD 8/8，partial 降级不塌骨架、空态≠降级）；今天页时间线（学到/待审内联确认/淡忘）+「问我的助手」搜索（复用 trace 通道）；记忆库卡片流三筛选+分页+待审角标；侧栏健康灯四态（绿/黄/红/灰）可展开原因；客户模式 60s 轻载（只拉灯+今天，不打 4 重端点）。真库判例五条钉死入代码注释：facts 无 created_at（真名 recorded_at）、「有分歧」是 status 值非列、待审真状态 human_review（review_required 生产恒空）、来源须 join sources 取 source_kind（title 多 NULL）、`data/canonical.db` 是 0 行空壳诱饵（真库在 v9/production-*）。commit 4182282（后端）+ 7ec2adb（前端）。
- **Mímir-Eval 生产金标复测（2026-09-04）** — 生产 v14.0.0/Schema 20 实跑：`failed_floors=[]`，hit_rate@10 0.875（贴地板）→ **1.000（脱地板）**，hit_rate@3 维持 0.750 地板——分层装配+锚通道对召回无退化且 @10 改善；@3 零裕度根因定位为金标事实老化（unreviewed/零置信/L4 衰减档），v14.1.0 治理项。
- **P45 ProjectorSupervisor 韧性修刀（2026-09-07，61d10d9）** — 生产事故：09-03 03:39 UTC 迁移重启窗口 sqlite 锁竞争使 drain_once 内 runner 抛异常，`_run` 主循环无保护 → daemon 线程静默死亡（无日志无自愈）→ outbox 永久积压 → `/ready` 恒 503 → mentor 巡检每 15 分钟飞书报错 4 天（3392 次）无人知。修复三层：drain_once per-runner 保护（单投影器异常降级 0 进度+failed=1，其余不受影响）+ error_hook 观测钩子 + `_run` 外层兜底 try/except。验收：重启后 outbox 积压 8→0、checkpoint 13029→17703、`/ready` 200、ops health `ok:true`、巡检脚本静默。checkpoint 与 event head 间 301 条为 candidate.*/conversation.* 旁路事件（历史上从不入 outbox，零投影语义，良性）。测试 `test_p45_supervisor_resilience.py` RED→GREEN 2/2；全量回归 436 passed 零回归。
- **Dashboard devMode 回程修刀（2026-09-07，ba8ca2d）** — 用户报告：开启开发者模式后无法返回客户模式。根因两处叠加：设置面板容器带 `x-show="!devMode"`（开关所在面板被自己隐藏，单向门）+ navItems 13 项无 settings 入口。修复：设置面板两模式共用 + navItems 追加 settings 第 14 项。
- **P46 检索通道三态断路器 + 诚实遥测（2026-09-07，cd9cf41）** — v14.1.0 P1 韧性挡位。现状病（P45 同族）：vector/fts/graph 三相似度通道无 per-channel 隔离，chroma/fts 后端一次抖动整个检索面 500；channels 只报 enabled 布尔无降级感知。施工三件：①CircuitBreaker 三态（连续 3 次失败→OPEN 跳过调用止损，60s 冷却后 HALF_OPEN 放一次真实探测，成功回 CLOSED）②通道隔离（单通道异常只降级该通道，锚通道不走断路器——直查 canonical 是全后端炸时的安全底线）③诚实遥测（channels 布尔→closed/degraded/open/off 三态 + 顶层 degraded 布尔，search/trace 两口径不分叉）。RED 8→GREEN 8；全量 444 passed；生产验收 degraded=False + 五通道 closed + 真检索 5 结果。

## v14.0.0 — 2026-09-03 · WikiSkill 技能流水线 + 加密联邦 + 跨模型投影 (AutoSkill · Encrypted Federation · Cross-Model Projection)

> 三件功能 + 升版收尾，全零迁移（无 DDL 变更），SCHEMA_VERSION 维持 20。

- **WikiSkill 技能自动编译流水线**（`autoskill.py` + `/v14/skills/*`，fcd45da）：Traces (L0) → Mímir Wiki (L1/L2) → Hermes Skills (L3) 三层演化链。`record_success` 按主题沉淀成功 trace（幂等 per trace；拒绝 unknown/非 active trace，Fail-Closed）；胜任门槛 = 成功 ≥3 且成员零 negative feedback；`compile_wiki_candidates` 出列候选；`promote_to_skill` 一键审批物化 L3 skill fact（promotion 时再验门槛——ledger 可能已变；幂等：重复晋升同一 fact）。skill 入 `ANCHOR_FACT_TYPES`/`LAYER3_FACT_TYPES`——检索面自动全量挂载，与铁律同一存在保证。REST 面 `write`/`read`/`manage` scope 门（ingest-only 403）。
- **跨节点去中心化加密联邦**（`federation/`，acea7a9）：多台家庭服务器（N100/台式机/云端节点）基于 append-only CRDT 事件流加密同步。federation_events 每次变更一行携带 lamport 时钟+node_id；冲突按 LWW 合并（lamport 高者胜，同刻比 node_id DESC——全序无分叉）；离线容灾：断线期间各自写入，重连按 since 游标交换事件流增量重放，合并可交换（A∘B == B∘A，最终一致）。加密信封 Fernet：出节点加密、入节点按注册 peer 密钥解密——未注册 sender 的密文无法解密（Fail-Closed），篡改信封拒收。`(crdt_key, lamport, node_id)` UNIQUE → 重投递 no-op。federation_peers 注册表带密钥指纹（sha256 前 9 字节 base64，人工核对握手凭据）。
- **跨模型认知语义投影**（`projection.py`，cd5055d）：适配不同模型窗口与输出格式，实现小模型挂载优质技能后的越级能力爆发。MODEL_TIERS 三档：claude（大窗 8k，全保真 markdown）> deepseek（中窗 3k，结构化列表）> local-small（小窗 1.2k，紧凑 KEY: value 方言）。`project_context` 把同一检索面投影成目标模型注入块：L3（iron_rule/user_pref/skill）content 全保真——锚通道保证穿越投影存活，技能永不裁剪（越级能力的全部来源）；L2 按档降级（全文→摘要→硬截断）；L1 所有档只留类型+溯源行（fact_id 可溯源不占预算）。预算守卫从尾部先丢 L1 再丢 L2，永不丢 L3。token 估算保守 2 字符≈1 token，截断必带省略号（无静默截断）。
- **版本号 13.0.0 → 14.0.0**（三锚定：`schema.py` MIMIR_VERSION + `pyproject.toml` + test_r8_release 断言；SCHEMA_VERSION 维持 20）。

## v13.0.0 — 2026-09-03 · 共享工作黑板 + 时态知识图谱 + 主动前置唤醒 (Blackboard · Temporal Knowledge Graph · Proactive Wake)

> 三件功能 + 升版收尾。SCHEMA_VERSION 19 → 20（relations 增 `valid_from`/`valid_until` 双列，守卫式 ALTER，旧库平滑升级）。

- **多 Agent 共享工作记忆黑板**（`blackboard.py` + `/v13/blackboard/*`）：多 Agent 在排障/分析/研讨时秒级共享局部任务上下文；board 参与者边界（非参与者读写被拒+入参防伪造）、distill 提炼总结沉淀为长期事实、destroy 安销（留 audit 痕）；creator-not-participant 回滚守卫。REST 面 `write`/`read` scope 门。
- **时态知识图谱 TKG**（`schema.py`+`store.py`+`migration.py`+`graph_projector.py`，a0aa913）：relations 增 `valid_from`/`valid_until` 时效窗（空串=开放区间）；supersede 写双向边（supersedes 开窗 + superseded_by 零宽关窗）；`/v13/graph/history?at=ISO8601` 时点快照查询。通用迁移链 `<=18` 恒 rebuild，专用 `migrate_schema_v19` 冻结产出真 19 形。守卫式 ALTER 对新库降 stamp 夹具免疫。
- **主动意图预测性前置唤醒**（`relevance.py` + `/v13/wake`，65e35d3）：IntentProfiler 关键词驱动意图分类（destructive/change/troubleshooting/generic，轻实现不依赖 LLM）；ProactiveWake 前置推送铁律+核心偏好（任何意图永远推送，安全底线）+同意图家族 pattern（排障意图推排障 pattern；generic 不推，宁缺毋滥）；全程过 `can_read` ACL 仲裁（Fail-Closed）。
- **版本号 12.2.0 → 13.0.0**（三锚定：`schema.py` MIMIR_VERSION + `pyproject.toml` + test_r8_release 断言；SCHEMA_VERSION 断言随 TKG 19→20 对齐）。

## v12.2.0 — 2026-09-03 · 记忆分层装配 + 检索免疫双通道 + 血缘继承 (Layered Assembly · Anchor Channel · Lineage Inheritance)

> 五件全零迁移（无 DDL 变更），SCHEMA_VERSION 维持 19。

### Added · 新增
- **L0~L3 分层装配与渐进式展开（spec 阶段二任务1）** — 检索默认只装配 L3（iron_rule/user_pref）+L2（pattern），L1 原子事实（event/project_config/ephemeral/learning/reference）standard 档不装配、`depth="deep"` 才下钻，大幅削减 Token 消耗；L0（conversation_messages 原始对话）作为证据层检索永不装配。映射零迁移：全部复用 facts.fact_type 既有枚举。分层注入走统一 layer sweep（standard 扫 L2、deep 扫 L2+L1，`LAYER2_BUDGET` 预算内保保存），显式 `fact_type` 过滤器覆盖深度默认（表达精确追溯意图时放行）；hydration 段 L1 门把相似度通道漏进来的 standard 档 L1 拦下并计数 `filtered["layer"]`（可观测）。`trace()` 严格镜像 search()（同 sweep 块+同 L1 门），新增 `LayerSweep` 漏斗阶段，两口径不分叉。
- **检索锚通道（Anchor Channel，spec 阶段二任务4）** — 铁律与用户核心偏好免被语义相似度一票否决：锚通道在候选池构建阶段直接从 canonical 注入活跃 iron_rule/user_pref，不依赖 vector/fts/graph 三通道命中。ACL 仲裁与状态过滤照常在 hydration 执行（锚通道改变「谁能进池」，不改变「谁能被读到」）；`use_anchor=False` 可关；注入量受预算约束（防铁律库膨胀挤占 top-K）；trace() 报告 `AnchorChannel` 阶段（hits/injected/enabled）。
- **统一 Profile 视图 API（/v12/profile，spec 阶段二任务2）** — 跨 L3~L1 一站式只读聚合：iron_rule/user_pref/pattern/event/project_config/learning/reference 按 owner+domain 过滤直查 canonical，带 ACL，为上层「人格视图」消费提供单一入口。
- **XTMEM 血缘最严继承 + Fail-Closed（spec 阶段二任务3）** — supersedes 链上 visibility/sensitivity/egress_policy 三档各取 max(来源，提案)——继承自来源且提案永不放宽；幽灵来源（supersedes_fact_id 不存在）Fail-Closed 抛 `CandidatePolicyError`（422 面），schema FK 是最后防线（500 面）；继承落在 proposed_* 列，commit_approved 直读即贯穿。`create_candidate_in_transaction` 单一卡点全链覆盖。

### Fixed · 修复
- **disputed 投影同步闭环（spec 阶段二任务5）** — 两处真凶双杀：①`_mark_disputed` 裸 INSERT `memory_events` 无 outbox 行——`fact.conflict_lost` 永不进投影流，fts/graph/vector/core_memory 四投影继续按 active 服务败者（读到已被否决的事实）；修法=对齐 store 既有 `_insert_version_and_side_effects` 先例，向 `PROJECTORS` 全扇出 pending。②conflict.py 三事件 payload_hash 是自造串（非 `sha256(payload_json)`）——`verify_canonical` 一致性门禁对冲突事件必报 `event_hash_mismatch` 误报；修法=三处改对 payload 本身求哈希，verify 误报清零。

### Changed · 变更
- **API 层透传 v12.2.0 检索参数（收尾件）** — QueryBody 增 `depth`/`use_anchor` 两字段，`/v8/query` 与 `/v12/search/trace` 两构造点透传进 QueryRequest；此前 REST 调用方被永久锁死在 standard 档+锚常开——内核能力已存在但对 API 使用者不可达。`/v8/query` 对非法 depth 答 422（对齐 dedup_threshold 先例）。
- **版本号 12.1.4 → 12.2.0**（`mimir_v8/schema.py` MIMIR_VERSION + `pyproject.toml` + test_r8_release 断言）。SCHEMA_VERSION 维持 19——五件全零迁移，无 DDL 变更。

---

## v12.1.4 — 2026-09-02 · 采集管道三缺口补全 + Schema v19 (Collector Wiring + Schema v19)

### Fixed · 修复
- **vault 采集物分类补键（通电前审计发现）** — `classifier.SOURCE_CATEGORY_MAP` 无 `"vault"` 键，vault 笔记经 collect_all 摄入后落 `unknown/quarantine`——隔离数据无下游消费者可用。修复：vault 归类 `knowledge_doc`（与 feishu/file/document 同族本地知识文档；`KNOWLEDGE_DOC_TYPES` 同步），extraction 闸门（仅放行 `conversation` 类）自然将其挡在 LLM 提取之外——vault 全文只落库不外呼。
- **collect_all 透传 per-source `exclude_dirs`** — `worker.py` vault 分支未把 config 的 `exclude_dirs` 传给 `VaultCollector`（只传 vault_root），生产 vault 含明文凭据目录（敏感扫描 7 文件命中）无 config 层排除手段。修复：per-source `exclude_dirs` 与内置默认四目录（.obsidian/.git/.trash/.smart-env，`DEFAULT_EXCLUDE_DIRS`）取并集——配置的排除名单不会静默丢掉默认项。
- **web 源幂等键加内容指纹** — `web:<sha256(url)>` 只锚 URL：页面内容更新后第二次采集必撞 `ConflictError`（"idempotency key was reused with different content"）进 `results["errors"]`，web 源通电后首内容变更即断流。修复：key 改 `web:<sha256(url)>:<sha256(content)>`，内容变更采集为新版本，同内容仍幂等去重。

### Added · 新增
- **Schema v19：conversation_sources connector_type 解除旧 CHECK 冻结（vault 首采实弹发现）** — 生产库 v8 建库时 connector_type 冻结在七个旧类型的 CHECK 白名单，vault 首采（2026-09-02）全量 `IntegrityError`（415 篇零落库）；dev 新库 DDL 无此 CHECK（宽松），测试全绿掩盖了生产拒绝——新旧库 schema 漂移。修复方向判例（首版收紧、门禁 7 真红复盘后定稿）：**classify() 拥有未注册类型的 quarantine 路由权，DDL 不设卡**——生产 v8 库重建后与 dev 新库一致为无 CHECK 宽松态（7 个存量 unknown_xyz 测试锚定「可插入但被隔离」契约）。修复件：`schema.py` SCHEMA_VERSION 18→19；`migration.py` 新增 `migrate_schema_v19()`（表重建：SQLite 不能 ALTER CHECK，新表→拷行→改名，行数 before/after 校验 + foreign_key_check，沿 12-step ALTER 惯例），主链 `migrate_schema` 白名单放宽至 {9..18}→{11..19} 并在 additive 链后接 v19 重建。

9 项新测试（tests/test_p22_collector_wiring.py，含 legacy CHECK 造库→迁移→vault 可插入端到端 + 新库同约束）。RED→GREEN：三缺口 5 红 + v19 2 红 → 绿 9/9。

### Changed · 变更
- **版本号 12.1.3 → 12.1.4**（`mimir_v8/schema.py` MIMIR_VERSION + `pyproject.toml` + test_r8_release 断言）。tag v12.1.3 已推公共远端不可重写，且锚定的是三缺口修复（28cd706）、不含其后的 v19 表重建三笔——Schema v19 以独立 tag v12.1.4 锚定部署树。

---

## v12.1.2 — 2026-09-01 · 写路径注册表半通电补全 (Write-Path Registry Completion)

### Fixed · 修复
- **静态集消费者全迁动态注册表（部署实弹验收发现）** — v12.1.1 通电了 `validate_agent_id()` 半边，但 6 处写路径消费者仍查静态 `AGENT_IDS`/`DOMAINS` frozenset：quantstar 经 config federation 注册后仍被写路径拒收（生产活进程铁证：`POST /v8/facts` 422 `invalid owner_principal: quantstar`；DB 中 quantstar 存量 15 条系旧热修时代写入，新写入被堵）。修复：全部迁移到 `get_registered_agents()`/`get_registered_domains()`——
  - `schema.py` `CreateFact.validated()`（owner+domain 两查，POST /v8/facts 主写路径）
  - `learning.py` `remember()`（显式记忆摄入，agent+domain）
  - `core_memory.py` `promote()`（canonical 晋升闸门）
  - `api.py` `crystal_approve`（回落 mentor 前先查动态集——注册 agent 不再被静默改派）
  - `knowledge.py` `create_item`（domain 闸门，grep 复查新发现）
  - `evaluator.py` domain 白名单（`ALLOWED_DOMAINS = frozenset(DOMAINS)` 导入期冻结——改为 `_allowed_domains()` 每次评估现算，grep 复查新发现）
  负向守护：未注册 agent/domain 依旧拒收不变。11 项新测试（tests/test_p21_federation_write_paths.py），含「消费者模块不得 import 静态集」源级总闸。

### Changed · 变更
- **版本号 12.1.1 → 12.1.2**（`mimir_v8/schema.py` MIMIR_VERSION + `pyproject.toml` + test_r8_release 断言）。tag v12.1.1 已推公共远端不重写，热修以独立 tag v12.1.2 锚定部署树。

---

## v12.1.1 — 2026-09-01 · 动态注册表通电 (Federation Registry Wiring)

### Fixed · 修复
- **动态注册表通电（部署前审计发现）** — `register_agent()/register_domain()`（v12.1.0 任务1，d91b0fc）建成后全库零调用点（教科书式「建了没通电」），部署 v12.1.0 将使 quantstar（生产硬编码热修注册）写入直接校验失败。修复：`config.py` 新增 `load_federation_registry()`——读 `mimir_config.yaml` 可选 `federation.agents/domains` 段逐项注册；缺文件/缺段静默跳过（worker 无 config 可跑），结构错 ValueError 决不静默（铁律#12）。挂点双入口：`worker.main` 与 `runtime.build_runtime`，server/worker 进程全覆盖。8 项新测试（tests/test_p20_federation_bootstrap.py），注册表模块级集合有快照/还原隔离。

### Changed · 变更
- **版本号 12.1.0 → 12.1.1**（`mimir_v8/schema.py` MIMIR_VERSION + `pyproject.toml` + test_r8_release 断言）。tag v12.1.0 不重打（公共远端已发布），热修以独立 tag v12.1.1 锚定部署树。

---

## v12.1.0 — 2026-08-31 · Eval 安全网 (Eval Safety Net)

### Added · 新增
- **Mímir-Eval 评测套件** — `mimir_v8/eval_suite.py`。纯函数指标层 + 种子化合成基准。
  - 检索指标：`hit_rate@K`（查询级：任一 ground-truth 进 top-K 即 1.0）与 `mrr`（仅首个命中：1/rank，未命中 0.0）；空 ground_truth 拒绝计分（ValueError）。
  - 抽取指标：precision / recall / F1，集合语义（重复只计一次）。
  - ACL 泄漏率：检索行中未授权占比——生产地板值为 0.0，任何非零值即安全回归。
  - **诚实遥测**：合成基准在报告与摘要两级均盖 `provenance="synthetic"` 章，合成数字永远无法伪装成生产质量；真实地板值在在线金标集（tests/test_r9_eval.py），不在此处。
  - 双语（CJK+latin）12 主题合成语料 + 固定种子可复现；19 项新测试（tests/test_p18_mimir_eval.py）。
- **全源采集统一调度管道** — `worker.collect_all` 升级为配置驱动的源注册表（`collector.sources`：rss / web / vault），单一调度入口跑全部启用源。
  - **Vault (Obsidian) 采集器** — `collectors/vault.py`：扫描 markdown 笔记库转 CollectResult；排除隐藏目录（.obsidian/.git/.trash/.smart-env）与 template.md；幂等键 `vault:<relpath>:<mtime>`（改过的笔记以新版本再采，未动过的去重跳过）。
  - **配置驱动源注册表** — `load_source_registry`；无配置回落旧版 RSS-only 行为（存量部署零影响）；未知源类型抛 ValueError，绝不静默跳过；单源失败隔离进 `results["errors"]` 不中断其他源。
  - **幂等键统一** — RSS `rss:sha256(url|title)`、web `web:sha256(url)`、vault `vault:relpath:mtime`，逐条入库防重。
  - Web 采集错误从 `collect_url` 的静默吞没中上浮到 `results["errors"]`。
  - 8 项新测试（tests/test_p19_ingestion_pipeline.py）。

### Changed · 变更
- **版本号 12.0.2 → 12.1.0**（`mimir_v8/schema.py` MIMIR_VERSION + `pyproject.toml`）。
- （master 先行合入）动态 agent 注册表 d91b0fc——v12.1.0 任务1。

---

## v12.0.2 — 2026-08-18 · 安全与隔离修复 (Security Hardening)

### Security · 安全修复
- **ACL 联邦隔离 (High)**：修复 `store.can_access` 中对所有已认证主体无条件注入 `federated_agents` 角色导致 `shared` 可见性塌陷为 `all` 的缺陷。
- **特权分离 (High)**：移除 `learning.py` 中所有硬编码的 `actor_principal != "sandro"` 特权绕过分支，统一由系统鉴权层控制。
- **越权修复 (Med->High)**：修复 `GET /v10/opinions` 与 `GET /v10/observations` 列表端点未按调用主体做 IDOR 隔离的问题。
- **符号记忆租户隔离 (Med)**：在 `symbolic_blocks` 和 `symbolic_canvases` 表中加入 `owner_principal` 字段并建立索引，API 层强制租户鉴权。
- **Web 采集器 SSRF 防御 (Low)**：为 `WebCollector` 增加协议限制与私有/回环/保留 IP 阻断检查。
- **实体解耦 (Low)**：将 `relevance.py` 中硬编码的私有拓扑与 Agent 名单解耦为通用领域术语。

---

## v12.0.1 — 2026-08-16 · 读侧打通 (Hermes MemoryProvider live)

### Added · 新增
- **Hermes MemoryProvider flat-layout plugin** — `hermes-plugin/mimir_memory_provider/`。
  实现 `agent.memory_provider.MemoryProvider` ABC：`prefetch()` 每轮召回注入，
  `get_tool_schemas()`/`handle_tool_call()` 暴露 4 个工具。写路径保持
  mimir-v9.2-cdc 不变（避免重复抽取）。
- **`/v8/query` 审计** — `execute_query` 每次成功检索写 `audit_log(action='query')`，
  使 `/v12/evolve/report` 的 `audit_query_count` 有真实数据。
- **install.sh 重写** — 安装目录布局 + 配置提示。

### Fixed · 修复
- **插件 search 请求体** — 全部三处 `{"query": ...}` → `{"text": ...}`，修复
  `/v8/query` 422 静默失败。
- **Hermes healthcheck** — gateway 检查从 system scope 改为 user scope。
- **README** — schema 徽章 14 → 18；Roadmap 表更新。

### Deployed · 部署
- `memory.provider: mimir_memory_provider` + `plugins.enabled` 配置更新。
- 4 个 gateway + mimir.service 已重启，查询流与首条 useful 反馈已验证入库。

---

## v12.0.0 (schema 18) — 2026-08-14 · 代号 Insight (借鉴 aiduMEI v18.3)

### Added · 新增
- **M1a Ebbinghaus 三轨遗忘** — `DECAY_TIER_MAP` 细化，新增 `L5_ephemeral`
  （半衰期 7d），降权不删行。
- **M1b Chronos 双时间轴** — facts 增加 `valid_from/valid_to`；过期降权 50%。
- **M1c EvolveMem** — `search_feedback` + `quality_metrics` 表；systemd
  `mimir-v12-evolve` 每 6h 聚合，有用 +0.05 / 无用 -0.05。
- **M1d Hermes MemoryProvider 插件** — 钩子 on_turn_start/on_turn_end/
  before_context_compress/on_memory_update。
- **M2a 召回漏斗** — `QueryKernel.trace()` 五阶段；`POST /v12/search/trace`。
- **M2b Dashboard** — 新增「检索」tab：漏斗可视化 + 质量看板。
- **M3a 冲突消解** — `conflict_resolutions`（schema 16），败方置 disputed 不删行。
- **M3b 技能结晶** — `crystal_candidates`（schema 17），7 天 topic 聚类 ≥3 → 候选，
  人工 approve 才结晶。
- **M3c MCP 扩展** — 27 个工具。
- **M4 包装** — PyPI、Dockerfile 自包含、Obsidian Wikilink 双链、多模态（schema 18）。

### Changed · 变更
- **Version**: 11.0.0 (schema 14) → 12.0.0 (schema 18)
- Tests: 113 → 198 passed + 23 subtests。

---

## v11.0.0 (schema 14) — 2026-08 · 全量升级 (借鉴 TencentDB Agent Memory)

> **版本史说明**：v9~v11 时代早于开源仓——公开 git 历史起点是 v12.0.0 开源首发
> （`92c41b7`，2026-08-18）。v9 仅存发布候选快照（`9.0.0-rc1~rc3`），v10/v11 的
> 内部 git 树未随开源导入（内网时代代码含已被开源前清洗的机密面，重新公开
> 属安全倒退）。本节及以下由 CHANGELOG 文本承载历史；对应 tag 自 v12.0.0 起。

### Added · 新增
- **Symbolic short-term memory**（`symbolic_memory.py`）— Mermaid canvas 卸载引擎。
- **CodeGraph**（`code_symbols`, `code_relations`）— 代码符号索引、调用图、影响分析。
- **v11 API**：`/v11/symbolic/*`, `/v11/code/*`。
- **`/v10/reflect/{topic}`** — 从相关 facts + opinions 合成洞见。
- **`/v10/federation/{peer_hierarchy:path}`** — 跨主体的 ACL 共享搜索。
- **Dashboard**：2 个新 tab（符号、代码）+ Claude 风格重设计。

### Changed · 变更
- **Version**: 10.1.0 → 11.0.0, Schema 13 → 14
- Dashboard frontend 全量重写（CSS 变量、明暗切换、移动端底导航）。

---

## v10.0.0 (schema 13) — 2026-08-11

### Added · 新增
- **Governance pipeline** 进入包内（`mimir_v8/governance.py`）
- **Opinion confidence evolution** — set_opinion 端点 + evolve ±0.1 调整
- **Opinion consolidation** — ≥3 同主题高置信生成 observations
- **fast_track auto-commit** — 审核通过的 provisional 候选经 HTTP 提交
- **Dashboard 代理端点**：/api/opinions, /api/observations, /api/governance/decisions

### Changed · 变更
- QueryKernel 增加 `include_provisional` 参数
- systemd units 从 v9.3.0 → v10.0.0 升级

### Fixed · 修复
- 缓存 key 死键累积、Dashboard 写操作 Bearer token 鉴权、opinions 分组查询

---

## v9.x — 2026-08

- v9.3.0 (schema 12)：全量 v9.0 发布，搜索预览、事实全状态查询
- v9.0.0 (schema 12)：嵌入 → 规范化存储 + 投影 + 首次审计
- v8.1.0 (schema 11)：候选管线「filter-confidence」路径、Jaccard 去重
- v8.0.0：初始事件溯源 API 结构
