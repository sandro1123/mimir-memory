# Mímir G03 联邦收件人密钥隔离修复 · 技术设计

> **文档日期**：2026-12-23
> **状态**：Draft for review（待先生确认后进入实现）
> **适用版本**：1.11.0
> **关联 issue**：`docs/issues/2026-11-17/01-security-federation-key-isolation.md`
> **关联 ROADMAP**：`docs/ROADMAP.md` 1.11.0 G03 条目 / 2.0 scope 文档 G3 gate
> **产出方式**：本机（Thor）直接读代码后撰写，未经会话内后台 Agent——该机制在本任务中两次因会话结束而中断，不再依赖

---

## 0. 范围边界

本设计只覆盖 G03（联邦密钥隔离修复）。1.11.0 其余五项（G01/G06/K01-K04/H08/H10）不在本文档范围内。

## 1. 现状确认（均为现场读代码核实，非转述）

- 密钥：`mimir_v8/federation/service.py` 用 `cryptography.fernet.Fernet` 做对称加密；本节点持久密钥存于 `federation_local_key` 表（singleton 行）。
- 对端：`federation_peers(node_id PK, public_key, fingerprint, registered_at)`——`public_key` 列实际存的是对方的**对称 Fernet 密钥本身**，这是漏洞根源。
- `encrypt_envelope(payload, key)` / `decrypt_envelope(token, key)`（service.py:73/82）是模块级纯函数，只做 Fernet 加解密，无身份绑定。
- `export_events()` 用 `self._key`（发送方自己的密钥）加密；`ingest_envelope()`（service.py 474 附近）用查到的「sender 注册的那把密钥」解密——其实是同一把对称密钥。
- 事件签名当前语义：`known_signers = registered ∪ seen`，只是名字集合判断，无密码学绑定。
- 依赖库：项目已装 `cryptography 49.0.0`，Ed25519 与 X25519 原语均已具备（现场 `from cryptography.hazmat.primitives.asymmetric import ed25519, x25519` import 验证通过）。**未装、也不需要新装 pynacl**。
- `SCHEMA_VERSION` 当前为 21（`mimir_v8/schema.py`），`MIGRATABLE_TARGET_VERSIONS` 止于 21（`migration.py`）。federation 三张表（federation_events/federation_peers/federation_grants）从引入起就用 `CREATE TABLE IF NOT EXISTS` 的 additive 方式管理，不挂在 SCHEMA_VERSION 版本化迁移链上（模块头注释原话：\"additive tables, first-use creation, aligned with the crystallize.py additive-DDL precedent\"）。
- 已有的自愈式加列先例：`store.py` 的 `_add_missing_heat_columns`——用 `PRAGMA table_info` 探测列是否存在，缺则 `ALTER TABLE ADD COLUMN`，不绑定版本化迁移链。本设计沿用同一模式。
- ⚠️ **需要实现前单独核实的疑点**：`store.py` 里出现 `migrate_schema_22_to_23` 字样，但当前 `SCHEMA_VERSION=21`、`MIGRATABLE_TARGET_VERSIONS` 止于 21，两者不一致，可能是预留代码或命名遗留。与 G03 无直接关系，但实现者动 store.py 前应先弄清楚，避免误判当前 schema 版本状态。
- 既有回归测试范围（必须全绿）：`tests/test_federation_grants.py`、`test_p33_federation.py`、`test_p21_federation_write_paths.py`、`test_p20_federation_bootstrap.py`、`test_p0l_federation_hardening.py`。

## 2. 总体方案

放弃「对称密钥当公钥分发」的握手模型，改为：

- **身份层**：每节点一对 Ed25519（签名）+ 一对 X25519（密钥交换），只用 `cryptography` 库原生实现，零新依赖。
- **加密层**：X25519 ECDH 协商 + HKDF 派生 + AES-256-GCM 认证加密，按收件人加密，杜绝第三方解密。
- **完整性层**：对每条 CRDT 事件的 `(crdt_key, lamport, node_id, op, value)` 做 Ed25519 签名，验签失败整批拒收。
- **协议版本号**：新增 `envelope_version` 字段区分新旧格式，给一个版本的兼容窗口，不做悄悄切换。

## 3. 握手/注册流程改动

### 3.1 密钥生成与持久化

- 新函数 `generate_identity_keypair() -> IdentityKeypair`（dataclass：`ed25519_private/ed25519_public/x25519_private/x25519_public`，均 base64 编码字符串）。
- `federation_local_key` 表加列（自愈式 ALTER，PRAGMA 探测后补，不走版本化迁移链）：
  - `ed25519_private_key TEXT`、`ed25519_public_key TEXT`
  - `x25519_private_key TEXT`、`x25519_public_key TEXT`
  - 旧 `key`（Fernet 对称密钥）列不删（兼容窗口内 v1 协议仍要用），新列允许 NULL，首次启动为空则生成回填。
- `_load_or_create_key()` 内部扩展为同时生成/返回新双密钥对（内部实现细节，不是对外 API，可以改；但对外的 `public_key` property 不删，新增 `identity_keys` property）。

### 3.2 federation_peers 表改动

加列（同样自愈式 ALTER）：
- `ed25519_public_key TEXT`
- `x25519_public_key TEXT`
- `protocol_version INTEGER NOT NULL DEFAULT 1`（该 peer 最后一次握手用的协议版本，1=旧对称、2=新 ECDH+签名）
- 旧 `public_key` 列不删（legacy 场景仍需读取）。

### 3.3 register_peer 签名

- 保留旧签名 `register_peer(node_id, public_key)`（标记 deprecated，内部写 `protocol_version=1`）——不删旧接口，满足「加法不删法」，现有调用方/测试不受影响。
- 新增 `register_peer_v2(node_id, ed25519_public_key, x25519_public_key)`，写 `protocol_version=2`。
- **是否需要 SCHEMA_VERSION 从 21 推到 22：本设计判断为不需要**，理由见第 1 节——federation 三表本就在版本化链外，自愈式 ALTER 即可，不用登记 `MIGRATABLE_TARGET_VERSIONS`，也不用动 README schema 徽标。**这一判断请在实现前让 security-reviewer 或 architect 再复核一次**——「不动版本号」这个决定对安全协议升级是否合适，值得多一道眼睛看，不是我单方面能拍板的事。

## 4. 按收件人加密方案（核心修复）

放弃 `export_events()` 里「用自己的 Fernet 密钥加密」的做法，改为：

1. 发送方（A）用自己的 X25519 私钥 + 接收方（B）注册的 X25519 公钥做 ECDH：`shared_secret = X25519PrivateKey.exchange(peer_public_key)`。
2. 用 HKDF（`cryptography.hazmat.primitives.kdf.hkdf.HKDF`，SHA-256，info 绑定 `from_node|to_peer` 防止密钥复用混淆）从 shared_secret 派生 32 字节对称密钥。
3. 用 AES-256-GCM（`cryptography.hazmat.primitives.ciphers.aead.AESGCM`）对 payload 做认证加密，nonce 随机 12 字节，随 ciphertext 一起下发。
4. 信封新增字段：`envelope_version: 2`、`sender_x25519_public_key`（本次用**静态公钥**即可满足「收件人隔离」核心诉求；ephemeral 密钥带来的前向保密列为 v2.1 可选增强，不卡本次验收——**这是范围裁剪，需要先生认可**）。

新函数：
- `derive_shared_key(our_x25519_private, their_x25519_public, context: bytes) -> bytes`
- `encrypt_envelope_v2(payload, our_x25519_private, recipient_x25519_public) -> dict`（返回含 ciphertext/nonce/sender_x25519_public_key 的结构）
- `decrypt_envelope_v2(envelope, our_x25519_private) -> dict`（用 envelope 里的 sender_x25519_public_key 做 ECDH 复原同一共享密钥；AEAD 认证失败则 `FederationError`，fail-closed）

旧 `encrypt_envelope(payload, key)` / `decrypt_envelope(token, key)` 不删，作为 v1 兼容路径继续存在。

## 5. 事件签名方案

- 对象：每条事件的规范化序列化 `canonical_json({\"crdt_key\":..., \"lamport\":..., \"node_id\":..., \"op\":..., \"value\":...})`（复用项目已有的 `canonical_json`，保证跨节点序列化一致）。
- 签名者：事件的产生节点（node_id），用其 Ed25519 私钥在**事件首次写入本地账本时**签，不是每次转发时重签——符合现有注释「中继转发他人署名事件是合法形态」的语义。
- 存储：`federation_events` 表加列 `signature TEXT`（自愈式 ALTER，允许 NULL——兼容窗口内旧事件没有签名）。INSERT 语句（service.py:375 附近）需同步加这一列。
- 验签：`ingest_envelope` 对 `envelope_version=2` 的信封，逐条事件用「签名者=该事件 node_id，签名者必须是本节点已注册 peer 或本节点自己」查其注册的 Ed25519 公钥验签；验签失败 → **整批拒收**（与现有「验证完整批次再写入前缀」的策略一致，不部分接受）。
- `verify_event_signature(event_fields, signature, signer_ed25519_public) -> bool`

## 6. 旧信封兼容窗口

- 新增 `envelope_version` 字段：1=现有 Fernet 对称格式，2=新 ECDH+签名格式。
- `ingest_envelope` 按版本号分支：
  - v2：走第 4、5 节新校验，fail-closed。
  - v1：继续走旧逻辑，但新增一条**运维可见的降级告警**（记日志/事件，提示该 peer 仍在用已知有收件人隔离缺陷的旧协议），不静默。
- 兼容期建议：**1.11.0 引入 v2 并行支持（默认仍可握手 v1） → 1.12.0 起新握手一律要求 v2，v1 仅保留读已有数据 → 2.0.0 移除 v1 代码路径**。这是建议值不是定论，需要先生在设计定稿时确认时间线，涉及实际在跑的其他联邦节点的升级协调。
- `docs/FEDERATION.md` 需同步改写协议说明和这条兼容期声明。

## 7. 需要新增/修改的函数清单

- `mimir_v8/federation/service.py`
  - 新增 `generate_identity_keypair`
  - 新增 `derive_shared_key`
  - 新增 `encrypt_envelope_v2` / `decrypt_envelope_v2`
  - 新增 `sign_event` / `verify_event_signature`
  - 改 `_ensure_tables`（加自愈式 ALTER：federation_local_key/federation_peers/federation_events 新列）
  - 改 `_load_or_create_key`（同时生成/回填 Ed25519+X25519）
  - 新增 `register_peer_v2`；`register_peer` 保留并标记 deprecated
  - 改 `export_events`（按 to_peer 的 protocol_version 选 v1/v2 加密路径）
  - 改 `ingest_envelope`（按 envelope_version 分支校验）
- `docs/FEDERATION.md`：协议描述、兼容窗口声明同步改写
- `tests/`：新增 `test_p34_federation_key_isolation.py`（命名可调整），覆盖第 8 节三条反向注入用例；同时跑绿现有 5 个 federation 测试文件

## 8. 反向注入验收用例的测试思路

1. **同等 peer 解密他投信封 → 失败**：构造 A 发给 B 的 v2 信封；第三方 C（持有自己的 X25519 私钥，且已与 A 握手过）尝试解密——C 算出的 ECDH 结果与 B 不同，AEAD 认证标签校验失败，`decrypt_envelope_v2` 必须抛 `FederationError`，断言抛出且不产生任何明文。
2. **篡改/伪造签名/无签名 → ingest 拒收**：三个子用例——①改动 ciphertext 任一字节 → AEAD tag 校验失败整批拒收；②payload 内某条事件的 value 被篡改但签名字段不变 → `verify_event_signature` 返回 False → 整批拒收；③事件完全缺失 signature 字段但 envelope_version=2 → 视为格式非法直接拒收。断言这三种情况下 ingest 前后账本行数不变（没有部分写入）。
3. **正常双节点同步/离线增量重放/LWW 平局决胜保持绿**：复用现有 5 个测试文件的既有用例，额外补一组 v2 协议路径下的等价场景（双节点各自生成身份密钥对、互相 register_peer_v2、互相 export/ingest），确认结果与 v1 路径语义一致。

## 9. 风险点

- **最大风险**：`encrypt_envelope`/`decrypt_envelope`/`register_peer` 的现有调用方（含 5 个现有测试文件）大量依赖旧函数签名，新增 v2 路径必须做到旧接口零改动、零删除，否则会连锁炸现有回归测试。
- `federation_events` 新增 `signature` 列必须允许 NULL（兼容旧数据/v1 事件），不能设 NOT NULL，否则现有 INSERT 语句和历史数据会被堵死。
- 「不升级 SCHEMA_VERSION」这个判断需要额外一次独立复核（见 3.3 末尾），避免因为这是安全相关的结构变化而被要求更谨慎的版本化迁移路径。
- 兼容期内 v1 仍可用等于「漏洞仍然存在，只是不再是唯一选项」——不是立即把洞堵死，这个范围裁剪需要先生明确知情同意，不能默认先生接受。

## 10. 实现顺序建议

1. 密钥生成与持久化改动（第 3 节）+ 对应单测——风险最低，先落地。
2. 按收件人加密（第 4 节）+ 用例①——核心修复，优先级最高。
3. 事件签名（第 5 节）+ 用例②。
4. 兼容窗口与降级告警（第 6 节）。
5. 全量跑现有 5 个 federation 测试文件 + 新增用例③，确认零回归。
6. `docs/FEDERATION.md` 同步改写。

---

以上为设计稿，不涉及任何代码改动，不涉及 git commit/push。
