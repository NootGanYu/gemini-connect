# Gemini Connect

[English](README.md) | 简体中文

**Gemini Connect** 是一款以「**本地优先、远程极简、安全分层**」为核心设计的本地 MCP（Model Context Protocol）守护服务与审批控制台，可将 **Gemini CLI**、**Gemini 网页端** 与 **Gemini 桌面端** 安全连接到你的本机工作区、源代码、Git 仓库与受控本地命令。

- **单一本地守护服务（`127.0.0.1`）**：统一运行在本机回环地址，承接本机通道与（按需启用的）远程通道，集中执行工作区边界校验、权限策略、交互审批、实时强停与 SQLite 审计日志。
- **本机通道优先（推荐）**：面向 **Gemini CLI** 的一等本地接入（`/mcp/local`）——免公网隧道、独立 256-bit 本机令牌、一键写入配置（`gemini-connect cli install`）。
- **远程通道极简（可选）**：通过 CLI（`gemini-connect setup`）或桌面伴侣图形化 **代理配置向导** 接入 **Gemini 网页端** 与 **Gemini 桌面端**，支持 Cloudflare 临时/固定隧道与自建 Nginx/Caddy 反向代理，默认使用 256-bit `secret-url` 访问密钥，同时保留可选 **OAuth 2.1 高级鉴权**。

---

## 架构概览

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                    本地守护服务 Local Daemon (127.0.0.1:47645)            │
│                                                                         │
│  [本机通道 Local Channel]   /mcp/local                                   │
│    • 仅接受本机回环请求 + 独立 256-bit 本机令牌（local_token.json）         │
│    • 独立连接身份：local-cli                                              │
│    • 默认审批策略：delegate_cli（可随时切回 desktop_approval）              │
│    • 文件卡片（GC_FILES_V1）：硬关闭（零协议文本污染、不浪费上下文）         │
│                                                                         │
│  [远程通道 Remote Channel]  （可选，经由 Cloudflare 隧道或自建 HTTPS 反代） │
│    • 默认认证：secret-url  -> /mcp/<256-bit密钥>（稳定身份 remote-secret） │
│    • 高级认证：oauth       -> /mcp（OAuth 2.1 + 本地配对确认 + 单端吊销）   │
│    • 文件卡片（GC_FILES_V1）：按浏览器扩展活跃心跳门控（auto / on / off）    │
│                                                                         │
│  [本地控制面]   仅通过 Native Messaging / 桌面伴侣进程内桥通信               │
│    • 绝不暴露任何 HTTP 控制面接口                                          │
│    • 桌面伴侣与扩展侧边栏同构复用 4 视图主控制台                             │
└─────────────────────────────────────────────────────────────────────────┘
```

> 规范领域术语详见仓库根目录 [`GLOSSARY.md`](GLOSSARY.md)。

---

## 快速安装

### 环境要求

- **Python 3.11+**
- **Node.js 18+**（仅在从源码构建或测试浏览器扩展时需要）
- **可选：** [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)（使用 Cloudflare 临时/固定隧道时需要）

### macOS 与 Linux

```bash
bash scripts/install.sh
```

常用参数：
- `--desktop` — 安装桌面伴侣依赖（`pywebview`、`pystray`、`Pillow`）并同步界面静态资源与内置 Skill
- `--godot` — 一并安装可选 Godot 插件
- `--web` — 一并安装可选无头网页巡检插件（Playwright）
- `--chrome-id <32位扩展ID>` — 为 Chromium 系浏览器扩展注册 Native Messaging Host

安装脚本会创建独立虚拟环境（macOS 位于 `~/Library/Application Support/Gemini Connect/install/venv`，Linux 位于 `~/.local/share/gemini-connect/venv`），软链 `~/.local/bin/gemini-connect`，并自动完成 `init` 与 `install-host`。

如需在 macOS / Linux 上使用图形化 **桌面伴侣**（`gemini-connect app` / `gemini-connect desktop`），推荐在安装时加上 `--desktop`：

```bash
bash scripts/install.sh --desktop
```

它会安装 `desktop` 依赖，并把完整的界面源码树（`extension/src`，含 `i18n.js` 与 `locales/`）及内置 Skill 复制到持久化安装目录（`<state>/install/ui_assets`，例如 macOS 上是 `~/Library/Application Support/Gemini Connect/install/ui_assets`）。静态资源不在 site-packages 内，因此之后执行普通的 `bash scripts/install.sh` 重装不会将其抹掉，`gemini-connect desktop` 无需设置 `GEMINI_CONNECT_UI_DIR` 即可启动。

在 macOS 上，安装器还会生成 `~/Applications/Gemini Connect.app`。从 Finder、Launchpad 或 Spotlight 启动时，Dock 中显示为 **Gemini Connect**；在终端执行 `gemini-connect app` / `gemini-connect desktop` 也会自动转交给同一个 App。设置 `GEMINI_CONNECT_NO_MACOS_APP=1` 可保留纯 Python 进程模式（此时 Dock 显示解释器名，如 `python3.13`）。也可以手动为该虚拟环境安装依赖（备选方式）：

```bash
# macOS 示例（仅安装依赖；之后需将 GEMINI_CONNECT_UI_DIR 指向 extension/src）：
"~/Library/Application Support/Gemini Connect/install/venv/bin/pip" install "./backend[desktop]"
```

### Windows（PowerShell）

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Desktop -Shortcut
```

常用参数：
- `-Desktop` — 安装桌面伴侣依赖（`pywebview`、`pystray`、`Pillow`）并同步界面静态资源与内置 Skill
- `-Shortcut` — 在桌面创建 **Gemini Connect** 快捷方式（启动 `gemini-connect app`）
- `-Web` — 安装可选 Web 插件
- `-ChromeId <ID>` — 为 Chromium 扩展注册本地宿主（可传多个或逗号分隔）
- `-PythonExe <PATH>` — 指定 Python 3.11+ 解释器路径

Windows 安装脚本同样把完整的界面源码树复制到 `%LOCALAPPDATA%\GeminiConnect\install\ui_assets`，因此普通重装不会将其抹掉。

### 添加第一个工作区

先登记 Gemini Connect 可用于项目操作的 **工作区（Workspace）**：

```bash
gemini-connect add /path/to/your/project --default
gemini-connect projects
```

你也可以随时在桌面伴侣或扩展侧边栏的 **「工作区与权限」** 视图中可视化增删项目目录。

---

## 路径 1（推荐）：本机 Gemini CLI 一键接入

本地开发首选方案：免公网隧道、免域名、免 OAuth 配置，几秒内直接读写本地代码库。

### 1. 启动本地守护服务

仅启动本机通道：

```bash
gemini-connect serve --local-only
```

或者启动一体化 **桌面伴侣**（在一个窗口中统一管理服务启停、工作区权限、审批与活动日志）：

```bash
gemini-connect app
```

### 2. 一键接入本机 Gemini CLI

```bash
gemini-connect cli install
```

或在桌面伴侣 **「接入」** 视图的 **「本机 Gemini CLI（推荐）」** 卡片中点击一键配置。

该操作会自动完成：
- 生成或复用独立的 256-bit 本机 Bearer Token（存于状态目录 `local_token.json`，POSIX 权限 `0600`）。
- 以非破坏性的「读-合并-写」方式将 `mcpServers.gemini-connect`（`httpUrl: http://127.0.0.1:<port>/mcp/local` + `Authorization: Bearer <local_token>`）写入 `~/.gemini/settings.json`，完整保留你已有的其他设置与 MCP 服务器。
- 支持幂等重复执行，改端口或轮换令牌后重新运行即可同步。

常用管理命令：

```bash
gemini-connect cli status                   # 查看配置同步状态（绝不回显明文令牌）
gemini-connect cli install --rotate-token   # 轮换本机令牌并同步写入 settings.json
gemini-connect cli uninstall                # 仅移除 gemini-connect 条目
```

以上子命令均支持 `--settings-path`、`--server-name` 与 `--json`；`--port` 仅适用于 `install` 与 `status`（`uninstall` 不支持 `--port`）。

### 3. 本机通道审批策略（`delegate_cli` vs `desktop_approval`）

| 策略 | 行为说明 |
|---|---|
| **`delegate_cli`** *（默认）* | 对已登记工作区自动放行工具调用，将交互确认权委托给 Gemini CLI 自身，避免二次弹窗打断；同时仍严格执行工作区目录边界校验、敏感路径黑名单、SQLite 审计日志与桌面伴侣一键强停。 |
| **`desktop_approval`** | 切回按项目权限策略矩阵与桌面伴侣弹窗审批流，为高风险操作保留额外拦截。 |

随时可在控制台 **「接入」** 视图中一键切换。

---

## 路径 2（可选）：通过代理配置向导接入 Gemini 网页端与桌面端

如需让 **Gemini 网页端** 或 **Gemini 桌面端** 访问本机项目，可使用统一的 **代理配置向导**。CLI 向导与桌面伴侣图形向导读写同一份 `config.json`，任一入口保存后另一侧立即生效。

### 启动向导

- **CLI 交互向导：**
  ```bash
  gemini-connect setup
  ```
- **桌面伴侣图形向导：** 打开 **「接入」→「远程网页 / 桌面端」→ 启动/编辑代理配置向导**。
- **脚本 / 自动化模式：** `gemini-connect setup --json` 在 stdout 只输出一份 JSON 文档（交互提示全部走 stderr）。原始隧道 Token 不会被回显，可用 `hasTunnelToken` / `config.has_tunnel_token` 判断是否已保存；省略 `--port` 时保留此前保存的端口。

### 三种代理方案

#### 方案 A：Cloudflare 临时隧道（`cloudflare_quick`，零域名）

无需购买或绑定域名，适合快速体验：

```bash
gemini-connect setup --mode cloudflare_quick
gemini-connect tunnel
```

- 自动检测本机是否已安装 `cloudflared`（缺失时给出对应系统的安装指引）。
- 拉起临时 `https://*.trycloudflare.com` 公网 HTTPS 隧道，自动探活并输出可复制的 MCP URL。
- 默认使用 TCP/HTTP2（`--protocol http2`）以兼容屏蔽 UDP 的代理/防火墙环境（可通过 `GEMINI_CONNECT_TUNNEL_PROTOCOL=quic` 或 `auto` 覆盖）。

#### 方案 B：Cloudflare 固定隧道（`cloudflare_named`，固定域名）

配合 Cloudflare Tunnel Token 与自有域名，重启服务不换地址：

```bash
gemini-connect setup --mode cloudflare_named \
  --origin https://mcp.example.com \
  --tunnel-token "<CLOUDFLARE_TUNNEL_TOKEN>"
gemini-connect tunnel
```

也支持直接通过 `--origin` / `--tunnel-token` 参数或 `GEMINI_CONNECT_ORIGIN` / `GEMINI_CONNECT_TUNNEL_TOKEN` 环境变量传入 `gemini-connect tunnel` 或 `gemini-connect app`。

#### 方案 C：自建反向代理（`self_hosted`，Nginx / Caddy 模板）

如果你已有公网服务器与 HTTPS 域名，可将请求反向代理至本地守护服务：

```bash
# 保存配置、输出最小可用反代配置模板，并自动对 https://mcp.example.com/healthz 发起公网探活
gemini-connect setup --mode self_hosted \
  --origin https://mcp.example.com \
  --template nginx   # 或 --template caddy

gemini-connect serve
```

内置模板的关键安全与兼容特性：
- **开箱支持 Streamable HTTP：** 显式关闭代理缓冲（Nginx `proxy_buffering off` / `proxy_request_buffering off`；Caddy `flush_interval -1`）并放宽流式超时。
- **防止访问密钥写入代理日志：** 针对 `/mcp/` 路径显式禁用访问日志（Nginx `access_log off;`；Caddy `log_skip /mcp/*`），防止 256-bit 访问密钥泄露到服务器日志。
- **公网 `/healthz` 自动探活：** 向导自动发起公网连通性检测，针对 DNS 解析失败、TLS 证书异常、反代未正确转发到本机端口等故障给出清晰排障提示。

> 说明：本工具不内置 SSH 反向隧道、`autossh` 或 `frp` 等穿透客户端；自建反代模式专注于生成标准反代配置模板与公网连通性诊断。

---

## 子代理委派：让本机 Agent 驱动 Gemini 网页端

`gemini-connect delegate` 把已登录的 **Gemini 网页任务会话**变成 Claude Code、Cursor 或任意本机 Host Agent 的子代理。Host 把任务入队，Gemini 通过现有 MCP App 领取任务，使用常规 Gemini Connect 工具执行，并通过任务总线回报；Host 等待紧凑 JSON 报告并独立验收。

**Codex Desktop 原会话续接**：先运行 `gemini-connect codex doctor`，按需用 `gemini-connect codex verify` 验证接入，或在准入通过并准备回执后用 `gemini-connect codex delegate` 派发。完成后通过 `codex queue` 通知原会话，仅对已登记的 job 和一次性 ticket 执行 `gemini-connect codex receive`，再独立审核并消费回执。新回执流程不要混用下方旧版 `--continue` / `--finish`；返工和收尾使用 `--receipt` 协议。

### 从 Git worktree 委派

在 worktree 根目录检查当前检出目录的准入状态。

```bash
gemini-connect readiness --workspace "$(pwd -P)" --host codex-app-queue --require read --browser ego --json
```

已登记项目会自动识别，也可显式指定原项目 ID。结果中的 `root` 和 `worktree` 是实际检出目录，`registeredRoot` 是项目登记根目录。同一项目身份、宿主、浏览器和能力的有效验证可复用。缺失项按 `nextAction` 处理。

委派时始终将当前工作树传给 `--workspace`，将识别出的项目传给 `--project`。`get_pending_task` 返回 worktree。调用 `read_lines`、`file_access_scope` 等工具时逐次传入该 worktree，`git_read` 使用 `repo_path`，`read_file` 使用该目录下的绝对路径。任务被领取期间，同一项目专属连接的相对读取跟随目标检出目录，可能影响共用该连接的其他标签页，任务结束后恢复默认。关联工作树上的写入与命令需显式指定工作树或绝对目标，仍受原有策略限制。如果项目冲突、路径只是普通子目录、目标已移走或登记失效，应核对 `git worktree list --porcelain` 和路径，不要静默切回主目录，验收失败时也不可回落。

要求：
- 本版本在 Gemini Connect MCP App 中暴露 **29 个工具**，包含 `get_pending_task` / `report_task_done`。升级后需在 Gemini Developer Mode 刷新 Custom MCP App。
- **`--browser ego`**：使用本机 `ego-browser` CLI 和已登录的 ego lite，每次首次派发新建独立空间。下方 CDP 配置适用于默认驱动。
- **`--browser cdp`（默认）**：使用已开启回环 CDP 的 Chromium 浏览器：
  - **ego lite**（本机主力）：按平时方式启动，并带 `--remote-debugging-port=9222`；很多启动脚本已经这样做了。
  - **Chrome 136+**：必须使用独立 profile，默认 profile 已不支持远程调试：

    ```bash
    open -na "Google Chrome" --args \
      --remote-debugging-port=9222 \
      --user-data-dir="$HOME/.gemini-connect-chrome-profile"
    ```

  同一时间只有一个浏览器能占用 9222。两个同时运行时，另一个换一个端口，并在 `delegate` / `connector setup|verify` 上加 `--cdp-port`。`/json/version` 的 `Browser` 字段不可靠（ego lite 也显示 Chrome）；需要确认实际应用时，用 `lsof -nP -iTCP:9222 -sTCP:LISTEN` 加 `ps -p <pid> -o command=`。

- Gemini 网页已登录且 **任务 / Task** 模式可用；遇到审批卡时，人工核对并仅授予本次任务需要的权限。

```bash
gemini-connect delegate \
  --project my-project \
  --prompt-file .scratch/feat/gemini/task-01.md \
  --title "fix add" \
  --app-name "Gemini Connect" \
  --acceptance "python3 -m unittest -v" \
  --timeout 900 --json
```

- `--no-wait` 只入队；`--no-browser` 只入队并打印 trigger prompt，手动在 Gemini 打开。
- `--acceptance` 在 Gemini 报告完成时由服务端执行 Shell 命令，只使用可信检查。失败时可在同一任务内重试。
- **Ego 原会话返工**：在上例中加 `--browser ego --wait --json`。需要返工时，将提示词换成具体反馈，加 `--continue PREVIOUS_TASK_ID`。应得到新的 `task_id` 和完全相同的 `chat_url`；无法核对原会话时停止，不另开对话。验收后执行 `gemini-connect delegate --browser ego --project my-project --finish FINAL_TASK_ID --json`，不带提示词。
- **Claude Code 入口**：在当前主会话手动输入 `/subagent2gemini` 启用，`/subagent2gemini off` 停止后续委派。宿主需在后台运行等待回报的 CLI，并发送完成通知。MCP 回报成功不代表主会话已自动续接。
- 退出码：`0` completed、`2` failed、`3` needs_input、`4` needs_human、`5` timed_out、`10` service unavailable、`12` CDP unavailable、`15` rate_limited。
- 任务总线保存在 `control.sqlite3`；CDP 仅回环，不经 daemon 暴露。此通道使用 Gemini 网页额度，不使用 Antigravity。

### 每项目一个连接器与常驻标签（多目录并行）

默认情况下所有网页标签共享同一个 secret URL 与连接身份，工具落在哪个目录取决于模型传入的 `project`。
若要让「一个 Gemini 标签 = 一个本地目录」成为硬约束，可为每个项目配置独立的 Custom MCP App：

```bash
gemini-connect connector setup my-project      # 生成项目专属 URL/名称，并尝试打开 Gemini 设置页预填
# 重启守护服务，使新 URL 生效
gemini-connect connector verify my-project     # 在 Gemini @ 菜单中精确校验连接器名称
gemini-connect connector list                  # 脱敏列出项目、连接器名、验证状态
gemini-connect connector url my-project        # 默认脱敏；加 --copy 复制完整 URL
gemini-connect connector remove my-project     # 删除本地绑定与标签指针
gemini-connect connector retire-legacy --yes   # 显式吊销旧 legacy URL（所有客户端都会失效）
```

- 默认项目会原地复用现有的 legacy token（不换 URL）；其他项目自动生成独立 token。
- 后端把「token → 项目」绑定写入请求上下文：显式 `project` 冲突、绝对路径越界、跨项目 Git/任务领取都会被拒绝；审批、策略、notes 按项目连接隔离。
- `connector setup` 会尝试通过 CDP 打开 Gemini 的关联应用入口、预填名称/URL，并尝试点击创建/保存；遇到登录、验证码、OAuth、条款/授权页或未知表单时停在提交前，改由人工完成。使用 `--no-submit` 可只预填、不自动点击。
- 删除绑定 legacy token 的项目/连接器会立即吊销旧 legacy URL（无需重启），不会把它留成无绑定的全局 URL。
- `delegate --browser cdp` 默认复用该项目上次的 Gemini 标签（保存在 `<state>/delegate_sessions.json`，0600），任务结束后不关闭标签，方便人工复审与延续上下文；`--fresh-tab` 强制新标签，`--new-chat` 保留标签但新开会话。
- 连接器名称与验证状态保存在 `<state>/connectors.json`（0600，不含 token）；token 仍在 `<state>/secret_url.json`（0600）。这些文件不要提交到项目仓库。
- 若 `connector verify` 报 `origin_changed`，说明公网域名变化（常见于 Quick Tunnel）；改用 Named Tunnel 或自建反代后更新连接器 URL。

---

## 远程认证与分层安全说明

### 默认模式：`secret-url`（256-bit 访问密钥）

远程通道默认启用 `secret-url`，开箱即用：

- 接入地址格式：`https://<你的域名>/mcp/<256-bit密钥>`（密钥保存在状态目录 `secret_url.json`，权限 `0600`）。
- **自动生成或自定义：** 向导默认生成 256-bit URL 安全随机密钥，也支持手动粘贴自定义密钥（`--secret`，至少 32 位 URL 安全字符）。
- **兼容末尾斜杠：** `/mcp/<密钥>` 与 `/mcp/<密钥>/` 均可直接正常返回 `200`，不会因 `307` 重定向导致客户端连接失败。
- **轮换密钥保留所有项目权限：** 所有 `secret-url` 请求统一映射到稳定连接身份 `remote-secret`。在向导中执行 `--rotate-secret` 或在控制台点击 **一键轮换密钥** 后，旧链接立即失效，但既有工作区权限策略完整保留，无需重新授权。
- **双端一键复制：** 桌面伴侣与浏览器扩展侧边栏均可查看并一键复制当前有效的远程 MCP 接入地址。
- 在 `secret-url` 模式下，不暴露 `/.well-known/oauth-*` 与 `/owner/{ticket}` 路由。

### 可选高级模式：`oauth`（OAuth 2.1）

如果你将服务长期暴露在公网代理上，并希望获得 **按客户端独立隔离**、**本地配对确认** 与 **单端吊销** 能力，可手动开启 OAuth 2.1 高级鉴权：

```bash
gemini-connect setup --mode self_hosted --origin https://mcp.example.com --auth oauth
# 或在桌面伴侣代理向导的高级安全选项中开启「启用 OAuth 2.1 高级鉴权」
```

- 完整保留 OAuth 2.1 动态客户端注册、Google 回调域名白名单、PKCE、`gemini-connect approve <配对码>`（或控制台配对区）确认以及单端 `/revoke` 吊销。
- 控制台默认隐藏 OAuth 配对表单，仅在 `remote_auth == "oauth"` 时自动显现。
- 开启或关闭 OAuth 2.1 **完全不影响**本机 Gemini CLI 通道（`local-cli`）的正常运行。
- 一次性文件传输票据（`/upload/{ticket}`、`/download/{ticket}`）在两种认证模式下均正常可用。

---

## 4 视图控制台、权限预设与文件卡片

### 桌面伴侣与扩展侧边栏（同构 4 视图）

**桌面伴侣**（`gemini-connect app` / `gemini-connect desktop`）与 **浏览器扩展侧边栏** 共用同一套 4 视图界面：

1. **接入（Connect）**：顶部服务状态灯与启停控制；**「本机 Gemini CLI（推荐）」** 引导卡片（状态检测、一键配置、审批策略切换）；**「远程网页 / 桌面端」** 引导卡片（代理配置向导、一键复制 MCP URL、一键轮换密钥、远程文件卡片开关）；OAuth 配对输入区仅在开启 `oauth` 时显示。
2. **工作区与权限（Workspaces）**：添加或移除本机目录，自动匹配工作区的远程连接（仅有多个独立远程授权时才需选择）。提供 **3 档权限预设**——**只读（Read-only）**、**标准开发（Standard Dev）**、**完全信任（Full Trust）**——并可随时展开细粒度权限矩阵（`read` / `write` / `delete` / `push` / `command` / `tasks` / `plugins` / `power`）微调。
3. **本地 Skills（Local Skills）**：按项目和连接发现、启用本地 Skill。
4. **审批与活动（Activity）**：待处理审批卡片置顶展示（含变更 Diff / 命令预览与快速允许/拒绝）、**全局提示（Global Owner Notes）** 发送区（通过 `_owner_messages` 在后续工具调用中传递实时纠偏指令）、运行中任务一键强停以及完整审计历史。

### 在 Gemini 网页端使用本地 Skills

扩展侧栏可以直接管理本地 Skill，无需打开桌面伴侣。请保持 Gemini Connect 本地服务运行，并确保浏览器已注册 Native Messaging Host，Gemini 网页已连接该项目的 MCP。升级已有安装时，需同时更新本地服务和扩展，重启服务并重新加载扩展。已打开的 Gemini 网页也需要刷新。

1. 打开扩展侧栏的 **「本地 Skills」**，选择项目及对应连接。所有 Skill 默认关闭，使用时仍需该项目的读取权限。
2. 默认扫描用户目录 `~/.agents/skills`（Windows 使用 `%USERPROFILE%\.agents\skills`）和项目目录 `.agents/skills`。也可展开「技能目录」添加自定义父目录。每个子目录应包含带有 `name` 和 `description` 的 `SKILL.md`。添加后可重新扫描、搜索和逐个启用。遇到链接目录，请核对实际路径后确认授权。链接改指或目录被替换后需重新授权。
3. 在 Gemini 网页激活对应连接，从灵动岛的 **「本地 Skills」** 选择一个或多个 Skill，插入草稿并检查后发送。也可在草稿开头输入 `/skill-name`，打开选择器时会预选同名 Skill。扩展不会自动发送消息。
4. 按需开启「允许 Gemini 自动匹配」。Gemini 调用 `file_access_scope` 时会收到可匹配的名称和摘要。声明了 `disable-model-invocation: true` 的 Skill 仅供手动选择。Gemini 是否实际调用取决于模型。

`list_skills` 列出当前项目和连接已启用的 Skill。`read_skill` 按名称读取最新正文。`read_skill_resource` 只读取 `references/`、`assets/`、`templates/`、`examples/`、`resources/` 和 `scripts/` 下支持的文本文件。单个文件限 256 KiB，使用 UTF-8 编码。脚本仅作为文本返回，执行仍受原有命令权限控制。

这些操作不会向 Gemini 官方 Skill 库安装内容。Gemini 会收到调用时返回的文字，启用前请检查敏感信息。停用后无法继续通过 Skill 工具读取，已经发送的聊天内容会保留。

### 网页灵动岛瘦身与 `GC_FILES_V1` 文件卡片双层防污染门控

配合浏览器扩展在 **Gemini 网页端** 使用时：

- **免会话编号，连接即用**：无需维护或传递 `GC-` 会话编号，发起对话即可直接调用本地工具。
- **轻量化网页灵动岛**：注入在 `gemini.google.com` 的悬浮界面提供连接状态指示、待办快速审批抽屉、Skill 选择与快捷控制台入口。
- **`GC_FILES_V1` 文件卡片双层防污染门控**：
  1. **第一层（本机通道硬关闭）**：`/mcp/local` 绝不注入 `GC_FILES_V1` 系统提示词，工具返回也绝不附加 `file_cards` 字段，彻底避免污染 Gemini CLI 与浪费 token。
  2. **第二层（远程通道扩展心跳门控，`web_file_cards`）**：
     - `auto` *（默认）*：仅当浏览器扩展在 `gemini.google.com` 活跃上报心跳（约 60 秒 TTL）时发布文件卡片；若你只打开了无扩展的 Gemini 桌面端，则不会吐出原始 `GC_FILES_V1` JSON，改为常规行内反引号本地路径。
     - `on`：远程通道始终发布文件卡片。
     - `off`：远程通道始终不发布文件卡片。
- **首页首轮可用 + macOS Finder 定位**：文件卡片按当前运行实例发布（从 Gemini 首页首轮对话即生效），点击后经工作区边界与软链安全校验，直接在 **macOS Finder（`open -R`）**、**Windows 资源管理器** 或 **Linux 文件管理器** 中高亮定位对应文件。

### 浏览器扩展构建与加载

```bash
node extension/build.mjs
# 构建产物：
#   dist/firefox/  与 dist/gemini-connect-firefox.zip
#   dist/chromium/ 与 dist/gemini-connect-chromium.zip
```

在 Chrome / Edge / Brave / ego lite（开发者模式加载 `dist/chromium/`）或 Firefox（加载 `dist/firefox/`）安装后，为 Chromium 系扩展注册 Native Messaging Host（传入 32 位 `a`–`p` 扩展 ID；扩展页可查）：

```bash
gemini-connect install-host --chrome-id <你的扩展ID>
```

macOS 上 `install-host` 也会把 ego lite 的 manifest 写到 `~/Library/Application Support/com.citrolabs.ego.lite/NativeMessagingHosts`；Windows/Linux 的 ego lite native messaging 路径暂未注册。

---

## 后台开机自启（macOS `launchd` 与 Windows Run 键）

### macOS（轻量 `launchd` LaunchAgent）

一键管理当前用户的后台守护进程自启（写入 `~/Library/LaunchAgents/com.geminiconnect.daemon.plist`，日志输出至 `<状态目录>/logs/`）：

```bash
gemini-connect autostart install     # 安装并加载 LaunchAgent（可选 --port、--label）
gemini-connect autostart status      # 检查 plist 同步与 launchctl 运行状态
gemini-connect autostart uninstall   # 卸载并移除 LaunchAgent
```

### Windows（当前用户 Run 键）

Windows 使用当前用户注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，无需管理员权限：

```powershell
gemini-connect autostart install     # 写入 Run 键：登录时以 pythonw.exe 启动 app --start-hidden
gemini-connect autostart status      # 检查 Run 键是否与当前入口/端口一致
gemini-connect autostart uninstall   # 删除 Run 键
```

登录后自动在系统托盘启动桌面审批伴侣（不弹控制台窗口）。也可以在桌面伴侣「接入」页的开机自启开关中一键切换。

### Linux 兼容说明

代码层已抽象跨平台自启接口 `AutostartBackend`（`backend/gemini_connect/autostart.py`），目前内置 macOS `launchd` 与 Windows Run 键两种实现：

- **Linux**：可手动启动 `gemini-connect serve`，或使用 `systemd --user` 单元托管。

---

## 从旧版 `Gemini Bridge` 平滑自动迁移

从旧版 `Gemini Bridge` 升级到 `Gemini Connect` 无需手动重配：

- 首次运行 `gemini-connect` 时，若新状态目录尚未初始化且检测到旧版 `Gemini Bridge` 目录存在，系统会自动执行一次性复制迁移：将 `projects.json`、`control.sqlite3`、`owner.sqlite3`（使用 SQLite 在线备份确保一致性）、`secret_url.json`、`ui_prefs.json` 与 `desktop_prefs.json` 复制到新目录，并写入 `.migrated_from_gemini_bridge` 标记。
- **非破坏性**：全程绝不修改或删除旧 `Gemini Bridge` 目录，旧数据完整保留作备份。
- **幂等安全**：若新状态目录已存在初始化文件或迁移标记，则自动跳过，绝不覆盖现有配置。

| 平台 | 旧状态目录（`Gemini Bridge`） | 新状态目录（`Gemini Connect`） |
|---|---|---|
| **macOS** | `~/Library/Application Support/Gemini Bridge` | `~/Library/Application Support/Gemini Connect` |
| **Windows** | `%LOCALAPPDATA%\GeminiBridge` | `%LOCALAPPDATA%\GeminiConnect` |
| **Linux** | `${XDG_STATE_HOME:-~/.local/state}/gemini-bridge` | `${XDG_STATE_HOME:-~/.local/state}/gemini-connect` |

---

## CLI 常用命令速查

| 命令 | 说明 |
|---|---|
| `gemini-connect init` | 初始化状态目录与 `projects.json` |
| `gemini-connect add <目录> [--name 名称] [--default] [--replace] [--tasks-file 文件]` | 登记授权工作区目录 |
| `gemini-connect remove <名称>` | 移除工作区并撤销其权限策略 |
| `gemini-connect projects` | 以 JSON 输出已登记工作区 |
| `gemini-connect serve [--local-only] [--port 端口] [--origin 域名] [--auth secret-url\|oauth]` | 启动本地守护服务（本机模式或配合自建反代） |
| `gemini-connect tunnel [--origin 域名] [--tunnel-token 令牌] [--auth secret-url\|oauth]` | 启动本地守护服务并拉起 Cloudflare 临时/固定隧道 |
| `gemini-connect app [--mode serve\|tunnel] [--auth ...] [--no-autostart] [--no-tray] [--start-hidden]` | 一体化启动桌面伴侣与本地守护服务 |
| `gemini-connect desktop [--no-tray] [--start-hidden]` | 仅启动独立桌面伴侣窗口 |
| `gemini-connect cli install\|status\|uninstall [--rotate-token] [--settings-path 文件] [--json]` | 管理本机 Gemini CLI 一键 MCP 接入 |
| `gemini-connect setup [--mode none\|cloudflare_quick\|cloudflare_named\|self_hosted] [--template nginx\|caddy] [--probe\|--no-probe] [--json]` | 交互式或参数化代理配置向导 |
| `gemini-connect autostart install\|status\|uninstall [--port 端口] [--label 标签] [--json]` | 管理 macOS `launchd` / Windows Run 键开机自启 |
| `gemini-connect connector setup\|list\|url\|verify\|remove\|retire-legacy <项目> [--name 名称] [--new-token] [--rotate] [--no-open] [--no-submit] [--yes] [--json]` | 管理每项目独立的 Gemini Custom MCP App 连接器 |
| `gemini-connect delegate ... [--fresh-tab] [--new-chat]` | 委派任务；默认复用项目常驻标签，可强制新标签/新会话 |
| `gemini-connect doctor [--json] [--strict] [--no-cdp] [--cdp-port 9222]` | 只读全量诊断，输出检查项与下一步动作 |
| `gemini-connect status [--json]` | 轻量查看守护服务、配置与项目状态 |
| `gemini-connect capabilities [--json]` | 输出面向 Agent 的 CLI 能力清单与风险级别 |
| `gemini-connect onboard plan\|apply [--step ID] [--no-input] [--dry-run] [--json]` | 可恢复的 Agent 自动配置状态机 |
| `gemini-connect approve <配对码>` | 批准 OAuth 2.1 本地配对请求（`oauth` 模式） |
| `gemini-connect install-host [--chrome-id 扩展ID]` | 注册用户级浏览器 Native Messaging Host |

`gemini-connect serve` 默认对远程端点里的 secret token 做脱敏；需要完整 URL 时设置 `GEMINI_CONNECT_SHOW_SECRET_ENDPOINT=1`，或用 `gemini-connect connector url <项目> --copy` 复制。

---

## AI / Host 自动配置

新增的诊断与引导命令面向有 shell 能力的 Host Agent（Claude Code、Cursor、Codex CLI 等），只需要调用 CLI：

```bash
gemini-connect capabilities              # 发现命令、风险级别、是否支持 JSON
gemini-connect doctor --json             # 只读全量诊断 + next_actions
gemini-connect onboard plan --json       # 可恢复的步骤清单
gemini-connect onboard apply --no-input --json
```

- 按 `nextActions`（doctor）/ `nextAction`（onboard）执行；每次只执行一个 `onboard apply` 步骤，命令幂等并返回下一步。
- 步骤返回 `needs_human` 或 `needs_input` 时停止并展示 `howTo`；不要绕过登录、验证码、条款、OAuth 或 Gemini 的 Allow 卡。
- 退出码：`0` 完成、`3` 需要输入、`4` 需要人工、`10` 服务不可用、`12` CDP 不可用、`15` 限流。`doctor` 默认退出 `0`，加 `--strict` 时存在失败项退出 `2`。
- 这些命令不会输出 token 或完整 MCP URL；需要完整 URL 时由人执行 `gemini-connect connector url <项目> --copy`。
- `delegate --browser cdp` 与连接器验证需要一个可用的 Chromium CDP 端点，默认探测 `127.0.0.1:9222`（ego lite 或 Google Chrome）；端口不同时用 `--cdp-port` 指定。
- Gemini 网页连接器需要稳定的 HTTPS origin（Cloudflare Named Tunnel 或自建反向代理）；Quick Tunnel 会因域名不稳定被拒绝。
- 本版本通过 CLI 暴露配置能力，不额外提供 admin MCP 服务。

---

## 开发与全量检查

运行仓库统一检查入口（聚合后端全量单元测试 + 前端零依赖回归测试 + Firefox / Chromium 双端扩展构建与 ZIP 校验）：

```bash
python3 scripts/check.py
```

分项执行命令：

```bash
# 后端单元测试
PYTHONPATH=backend python3 -m unittest discover -s backend/tests -v

# 前端零依赖回归测试
node extension/test_frontend.mjs

# 构建 Firefox 与 Chromium 双端扩展包
node extension/build.mjs

# 隔离端到端 MCP + Native Host 冒烟套件（需在已安装包环境中执行）
python3 backend/tests/smoke.py core
python3 backend/tests/smoke.py disabled
```

内置本地代码协作 Skill 文档：[`skills/gemini-connect-local-code/SKILL.md`](skills/gemini-connect-local-code/SKILL.md)。

---

## 许可证

本项目基于 **MIT License** 开源，详见 [`LICENSE`](LICENSE)。
