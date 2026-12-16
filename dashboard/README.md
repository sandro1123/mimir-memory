# Mímir Dashboard · 看板

> A dual-view web UI for Mímir — a 3-tab customer view (今天/记忆库/设置) by default, with all 13 admin tabs behind a dev-mode toggle.
> Mímir 的双视图 Web 界面 —— 默认 3 标签客户视图（今天/记忆库/设置），开发者模式一键还原全部 13 个管理面板。
> English · 中文双语

## What it is · 这是什么

A FastAPI + Alpine.js single-page dashboard that proxies Mímir's HTTP API and
renders a visual overview of the memory system.

一个 FastAPI + Alpine.js 单页看板，代理 Mímir 的 HTTP API，以可视化方式呈现
记忆系统的概览。

**3 tabs · 客户视图**（今天 / 记忆库 / 设置）+ 开发者模式 14 面板：overview / pipeline / memory / review / sources /
agents / opinions / skills / insight / system / symbolic / codegraph / federation / settings

**v3 (Mímir v14 适配) 新增 · New in v3**:
- **技能 skills** — AutoSkill 候选主题（成功 ≥3 次且零负反馈）、主题台账、
  已晋升 L3 技能列表，一键晋升审批 (`/api/skills`)
- **联邦 federation** — 跨节点 CRDT 联邦只读普查：节点注册表、事件账本、
  Lamport 水位 (`/api/federation`)
- **检索页投影预览** — 同一检索词在 claude/deepseek/local-small 三档模型下的
  注入块与预算占用对比 (`/api/projection`)

**v4 客户视角重构 · Customer-view redesign in v4 (2026-09-07)**:
- **13 tab → 3 tab 客户视图**（今天 / 记忆库 / 设置）+ 开发者模式开关
  （设置页或 localStorage `devMode`），旧 13 个管理面板零丢失、一键还原
- **今天页**：「问我的助手」搜索框（复用 `/api/search/trace` 通道）、
  今天学到的 / 等我确认的（内联 ✓是这样 ✗纠正它）/ 快要淡忘的时间线、
  诚实空态与降级提示条
- **记忆库页**：卡片流 + 全部/等我确认/有分歧三筛选 + 分页 + 待审角标
- **三端聚合后端**：`/api/dashboard/today`、`/api/dashboard/library`、
  `/api/dashboard/health-light`（partial 降级不塌骨架、空态≠降级）
- **健康灯**：绿/黄/红/灰四态常驻侧栏（红=API 不可达、黄=死信/投影器异常/
  待审堆积>30），点开看原因清单
- **客户模式轻载**：60s 周期刷新只拉健康灯+今天页，不打 4 个重型端点

**v3.0.1 稳定性修刀 · Stability fixes in v3.0.1 (2026-09-04)**:
- 「活动」tab 之后 7 面板被吞 — 相邻两行完全相同的 grid 开标签，
  活动面板永不闭合
- 60s 周期性 Chart.js 崩溃（fullSize/RangeError）根治 — Chart 实例存
  Alpine reactive 状态会被深层 Proxy 化，打断 Chart.js 内部以 raw 实例
  为键的插件查找；实例搬至组件状态外 + upsert 复用。**框架级教训：
  重型第三方实例勿入 Alpine/Vue reactive 状态。**
- 黑板页改直查 v13 `blackboard.db`（此前 `/api/blackboard` 404）

## Production form · 生产部署形态

生产以 systemd 常驻（推荐）· production runs under systemd.
模板见 `scripts/systemd/mimir-dashboard.service`，替换 `@MIMIR_HOME@`、`@MIMIR_DATA_DIR@`、`@USER@`、`@DASHBOARD_HOST@` 后安装。模板已设置 `MIMIR_DATA_DIR`；原有 drop-in 若也设置它，需同步或删除，避免两处取值不一致：

```ini
# /etc/systemd/system/mimir-dashboard.service（节选 · excerpt）
[Service]
WorkingDirectory=<MIMIR_HOME>/releases/current/dashboard
Environment=PYTHONPATH=<MIMIR_HOME>/releases/current
Environment=MIMIR_HOME=<MIMIR_HOME>
Environment=MIMIR_DATA_DIR=<MIMIR_DATA_DIR>
Environment=MIMIR_SECRETS_DIR=<MIMIR_HOME>/secrets
ExecStart=<MIMIR_HOME>/venvs/current/bin/python3 -m uvicorn backend.main:app --host 0.0.0.0 --port 8800
Restart=always
RestartSec=10
```

> 代码、前端和解释器都取自当前 release（`releases/current` + `venvs/current`），
> 切换 release 即切换看板。不要把 `WorkingDirectory` 指向 release 之外手工
> 复制的后端目录——升级后它会悄悄停在旧代码上。
> Code, frontend and interpreter all come from the active release, so a
> release switch also switches the dashboard. Do not run a hand-copied
> backend outside the release tree; it silently stays on old code.
>
> 看板默认走 http 明文，局域网内登录口令和会话 cookie 可被嗅探；需要时放在
> https 反代之后（cookie 会自动加 Secure）或只绑 `127.0.0.1`。退出登录的吊销
> 名单只存在内存，重启看板后失效（会话本身 7 天过期）。旧格式 SHA-256 口令
> 仍可登录但会打警告，用 `python -m dashboard.backend.main hash-password`
> 生成 scrypt 哈希替换。
> The dashboard serves plain http: on a LAN the password and session cookie
> can be sniffed. Put it behind an https proxy or bind 127.0.0.1. Logout
> revocation is in memory only and is lost on restart.

> 若需局域网访问，`--host` 用 `0.0.0.0`（`127.0.0.1` 只听本机回环），
> 并在防火墙放行 8800（建议仅对内网段）。手工 `manage.sh`/nohup 启动的
> 进程不进 systemd——两套并存会在端口上 crash-loop，二选一。
> For LAN access bind `0.0.0.0` and open the firewall for 8800 (LAN
> segment only recommended). Do not run a manual nohup process alongside
> systemd — they crash-loop on the port. Pick one supervisor.

## Run · 运行

```bash
# 依赖 · deps
pip install -r requirements.txt

# 启动 · start (默认 8800)
./manage.sh start

# 访问 · open http://localhost:8800
```

Environment variables · 环境变量：

| Var | Default | Purpose 用途 |
|---|---|---|
| `MIMIR_API` | `http://127.0.0.1:8456` | Mímir API 地址 · Mímir API URL |
| `MIMIR_HOME` | `~/.hermes/mimir` | 实例根目录 · instance root |
| `MIMIR_DATA_DIR` | `$MIMIR_HOME/data` | 数据目录 · data dir |
| `MIMIR_SECRETS_DIR` | `$MIMIR_HOME/secrets` | 密钥目录 · secrets dir |

## Docker

```bash
docker compose up -d
```

## Note · 说明

The dashboard reads the admin token from
`$MIMIR_SECRETS_DIR/clients/admin.token`. Run `../scripts/init.sh` first to
bootstrap tokens and config.

看板从 `$MIMIR_SECRETS_DIR/clients/admin.token` 读取 admin token。请先运行
`../scripts/init.sh` 初始化 token 与配置。
