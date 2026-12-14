# 安装与操作指南

[English](setup.md) · [项目概览](../README.zh-CN.md)

除非另有说明，请在仓库根目录执行以下命令。要把 Gemini Web 当作 Subagent 使用，请从[主会话快速安装](../README.zh-CN.md#快速安装)开始。当前项目基于上游 [Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge) 开发。

## 安装

需要 Python 3.11 或更高版本。仓库的持续集成使用 Python 3.13 和 Node.js 24。构建和测试浏览器扩展时需要 Node.js。使用 Cloudflare 隧道还需安装 [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)。

```bash
bash scripts/install.sh --desktop
```

macOS 和 Linux 上，仅安装服务时可省略 `--desktop`。可选参数包括 `--godot`、`--web` 和 `--chrome-id <extension-id>`。安装脚本创建虚拟环境并链接 `~/.local/bin/gemini-connect`。桌面选项安装桌面依赖，并将界面资源和内置 Skill 复制到安装目录。macOS 还会创建 `~/Applications/Gemini Connect.app`。设置 `GEMINI_CONNECT_NO_MACOS_APP=1` 可改用 Python 桌面入口。

Windows 请使用 PowerShell。

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Desktop -Shortcut
```

安装后请重新打开终端，让更新后的 PATH 生效。可用选项包括 `-Desktop`、`-Shortcut`、`-Web`、`-ChromeId <ID>` 和 `-PythonExe <PATH>`。平台细节请查看安装脚本。可选插件另见 [Web 插件](../plugins/web/README.md)和 [Godot 插件](../plugins/godot/README.md)。Godot 插件包含 GoPeak 代码，详见[随附许可声明](../plugins/godot/gemini_bridge_godot/GOPEAK_LICENSE.txt)。

### 确认安装与升级

在终端运行 `gemini-connect --version` 和 `gemini-connect readiness --help`。如果 macOS 或 Linux 找不到命令，执行 `export PATH="$HOME/.local/bin:$PATH"`，再把这行加入 shell 启动文件。Windows 安装器会更新用户 PATH，请重新打开终端。

升级时先让进行中的委派结束，停止服务，再从更新后的源码目录重新运行原安装命令。随后重启服务。使用扩展时还需[重新构建并加载扩展](#扩展权限与本地-skills)，刷新 Gemini 标签页。另行复制过的两个宿主 Skill 也要更新。

使用本地打包的安装 ZIP 时，解压后在根目录运行上方对应平台的安装命令。压缩包内的 `dist/chromium/` 和 `dist/firefox/` 已经构建完成。更新时在浏览器扩展管理页重新加载扩展，再刷新 Gemini 页面。

macOS 菜单栏和 Windows 系统托盘的图标由桌面伴侣提供。已有服务运行时，执行 `gemini-connect desktop --start-hidden` 可只显示状态栏图标，通过菜单打开控制台。`--no-tray` 可关闭此图标。单独运行 `serve` 只启动服务。

### 登记工作区

直接从 Gemini 网页端或桌面端接入时，在服务停止期间登记可信项目。把下面的路径换成项目目录。要保留现有默认项目，请省略 `--default`。macOS 上的接入 Skill 也能在本机确认授权时登记项目。

```bash
gemini-connect add /path/to/project --default
gemini-connect projects
```

## 远程代理与鉴权

按需选一种方案。要使用经过验证的 Web 委派回环，请选固定 HTTPS 地址、`secret-url` 鉴权和项目专属连接器。服务默认监听 `http://127.0.0.1:47645`。桌面控制和原生消息接口留在本机。

### Cloudflare 固定隧道

将隧道域名指向本机服务，安装 `cloudflared`。在私密终端打开向导，选择 **Cloudflare Named Tunnel**，输入隧道令牌和 HTTPS 地址，保留默认鉴权。配置完成后启动服务和隧道。

```bash
gemini-connect setup --no-probe
gemini-connect tunnel
```

非交互配置 `setup --mode cloudflare_named` 需要同时提供 `--origin` 和 `--tunnel-token`。启动命令 `tunnel` 也可读取 `GEMINI_CONNECT_TUNNEL_TOKEN`。避免把凭据写入命令历史。

### 自建反向代理

将示例域名换成自己的域名。把生成的模板应用到代理，配置 TLS，确保反向代理能访问本机服务。Caddy 用户可选 `--template caddy`。本项目不附带 SSH 反向隧道或 frp 客户端。

```bash
gemini-connect setup --mode self_hosted --origin https://mcp.example.com --template nginx --no-probe
gemini-connect serve
```

启动后，用自己的域名访问 `https://mcp.example.com/healthz` 确认路由可达。工作区访问和完成通知由[接入 Skill](../skills/gemini-init/SKILL.md) 另行验证。

### 临时接入

依次执行 `gemini-connect setup --mode cloudflare_quick` 和 `gemini-connect tunnel`。临时地址会随重启变化，项目专属连接器会拒绝 `trycloudflare.com` 地址。临时隧道默认使用 HTTP/2，可设置 `GEMINI_CONNECT_TUNNEL_PROTOCOL=quic` 请求使用 QUIC。

### 凭据管理

配置向导及其 JSON 输出可能包含完整 MCP URL，请勿写入日志或截图。直接使用 Gemini 网页端或桌面端时，将 HTTPS 端点登记为自定义 MCP 应用，再到控制台授予该连接所需的项目权限。

远程默认使用 `secret-url` 鉴权。请将完整 MCP URL 视为密码。共享令牌保存在 `secret_url.json`，在配置命令中加 `--rotate-secret` 可轮换。项目专属令牌用 `connector setup PROJECT --rotate` 轮换，随后在 Gemini 更新端点。自定义 `--secret` 接受 32 到 512 位字母、数字、下划线或连字符。可选的 `--auth oauth` 模式支持客户端配对和撤销。使用 `gemini-connect approve <code>` 或控制台确认显示的配对码。不要公开状态文件或完整 URL。

## 项目连接器与委派设置

[接入 Skill](../skills/gemini-init/README.md) 默认使用 Ego，核对项目专属端点并验证实际读取能力。[委派 Skill](../skills/subagent2gemini/README.md) 使用这份验证记录和原宿主的通知通道。请按[选择主会话](../README.zh-CN.md#2-选择主会话)的说明复制两个完整的技能目录。桌面安装器只附带独立的本地代码 Skill。

**平台限制。** 首次授权的集成弹窗目前在 macOS 上实现。其他平台出现提示时，需手动配置权限。临时文件验证依赖 `O_NOFOLLOW` 和 `O_DIRECTORY` 等安全文件操作。如遇 `safe_probe_unavailable`，当前环境无法完成这项验证。原生 Windows 不提供这些原语，请改在 POSIX 主机（macOS 或 Linux）上运行验证流程，或继续使用无需这项验证的本机通道。

### 检查关联工作树

在实际工作树根目录运行下面的只读检查。Codex 桌面端使用 `gemini-connect codex doctor` 返回的宿主标识，Claude Code CLI 请将 `--host` 的值换为 `claude-code-cli`。

```bash
gemini-connect readiness --workspace "$(pwd -P)" --host codex-app-queue --require read --browser ego --json
```

核对 `root` 和 `worktree` 是否指向当前工作树，`registeredRoot` 是否指向登记项目。同一项目、宿主、浏览器和权限范围内可以复用有效验证。要改文件，另行验证写入能力。任务执行期间，文件工具使用 `get_pending_task` 返回的工作树，`git_read` 用这个目录作为 `repo_path`。写入和执行命令时明确指定工作树。

### 手动配置连接器与独立委派

需要单独管理项目连接器时才使用下面的命令。把 `my-project` 换成 `gemini-connect projects` 输出的项目 ID。配置和验证使用 Chromium 本机调试端口（CDP，默认 9222）。请使用独立浏览器配置目录，只让本机访问 CDP。上面的 Skill 流程走 Ego，无需配置 CDP。

```bash
gemini-connect connector setup my-project --no-submit
# 重启服务以加载新连接器
gemini-connect connector verify my-project
gemini-connect connector list
```

`--no-submit` 只填表，由你保存。需手动填写时，执行 `gemini-connect connector url my-project --copy` 将完整 URL 复制到剪贴板。验证命令会检查 Gemini 的 @ 菜单是否出现对应应用名。登录、验证码、同意操作及未知表单需要人工处理。`connector remove my-project` 移除绑定。`connector retire-legacy --yes` 撤销旧版 URL。连接器元数据和凭证位于状态目录，不应提交到仓库。

项目已配置、CDP 浏览器已登录时，独立调用方可以直接请求 JSON 报告。

```bash
gemini-connect delegate --browser cdp --project my-project --json \
  --prompt "只读 README.md，列出安装前提。不要执行命令或修改文件。"
```

CDP 可以复用项目标签页。`--fresh-tab` 另开标签页，`--new-chat` 在原标签页开启新对话。`--no-wait` 只入队，`--no-browser` 输出可手动发送的触发提示词。`--acceptance` 会执行本地 shell 命令，请只提供可信的检查。

主会话验收请按[回执流程](../skills/subagent2gemini/references/gemini-connect-delegate.md)操作。通知丢失时按原请求恢复。回执任务不能与独立的 `--continue` 或 `--finish` 混用。无法确认原对话时先停下，避免重发。

## 扩展、权限与本地 Skills

```bash
node extension/build.mjs
```

在 Chromium 中加载未打包扩展 `dist/chromium/`，Firefox 选择 `dist/firefox/manifest.json` 作为临时扩展。构建也会在 `dist/` 生成 ZIP 文件。使用浏览器扩展页面显示的 32 位扩展 ID 注册 Chromium Native Host。

```bash
gemini-connect install-host --chrome-id YOUR_EXTENSION_ID
```

macOS 的 Host 安装器还会注册 ego lite，Windows 和 Linux 上的 ego lite Native Host 路径目前不由该安装器注册。升级两个组件后，重启服务、重新加载扩展并刷新 Gemini 标签页。

使用 `--desktop` 安装后，可以运行 `gemini-connect desktop` 为现有服务打开控制台。若希望由界面管理服务启动，请选用 `gemini-connect app`，避免重复启动。桌面伴侣和扩展面板提供接入、工作区、本地 Skills 和活动页面。工作区提供只读、标准开发和完全信任预设，也可调整细粒度权限矩阵。请检查审批预览，并在活动页面停止运行中的任务或查看审计记录。

### 让 Gemini Web 使用本地 Skill

本地 Skills 默认关闭，且需要项目读取权限。面板扫描 `~/.agents/skills` 和工作区的 `.agents/skills`，也支持添加其他父目录。每个 Skill 需要包含 `name` 和 `description` 的 `SKILL.md`。授权链接目录前请检查实际路径。扩展将选中的指令插入草稿供用户检查，自动匹配为可选功能。`disable-model-invocation: true` 的 Skill 只能手动选择。`list_skills` 列出已启用的 Skill，`read_skill` 读取指令，`read_skill_resource` 读取 `references/`、`assets/`、`templates/`、`examples/`、`resources/` 和 `scripts/` 下支持的 UTF-8 文本，每个文件最多 256 KiB。脚本以文本返回，执行仍受命令权限约束。

在 Gemini Web 灵动岛的**本地 Skills** 选择器中可插入一个或多个 Skill。草稿以 `/skill-name` 开头时，打开选择器会自动预选。发送前先核对文本。停用 Skill 会阻止后续通过 Skill 工具读取，历史消息仍保留。

远程文件卡片通过 `web_file_cards` 设置为 `auto`、`on` 或 `off`。`auto` 模式下，活跃的扩展心跳会启用卡片。

## 开机自启与迁移

在 macOS 和 Windows 上，可使用 `gemini-connect autostart install`、`status` 或 `uninstall` 管理当前用户的开机自启。macOS 使用 LaunchAgent。Windows 使用当前用户 Run 键，登录时隐藏启动桌面应用。Linux 用户可手动启动服务或使用用户级服务管理。

新状态目录尚未初始化时，首次运行可将旧版 Gemini Bridge 的项目、数据库、凭证和界面偏好复制到 Gemini Connect 目录。如果新目录已有初始化状态或迁移标记，则跳过复制。旧目录保留不变。

| 平台 | 旧状态目录 | 当前状态目录 |
|---|---|---|
| macOS | `~/Library/Application Support/Gemini Bridge` | `~/Library/Application Support/Gemini Connect` |
| Windows | `%LOCALAPPDATA%\GeminiBridge` | `%LOCALAPPDATA%\GeminiConnect` |
| Linux | `${XDG_STATE_HOME:-~/.local/state}/gemini-bridge` | `${XDG_STATE_HOME:-~/.local/state}/gemini-connect` |

## 诊断与命令参考

```bash
gemini-connect status --json
gemini-connect doctor --json
gemini-connect capabilities --json
gemini-connect onboard plan --json
```

检查失败时，`doctor --strict` 返回退出码 2。核对引导计划后，使用 `gemini-connect onboard apply --no-input --json` 每次执行一步。请遵循下一步提示，遇到 `needs_input` 或 `needs_human` 时停止。`doctor --no-cdp` 跳过浏览器调试检查。浏览器使用其他端口时指定 `--cdp-port`。连接器报告 `origin_changed` 时，请将其更新为当前稳定域名。扩展无法连接时，请检查服务、Native Host 注册、扩展 ID 和项目授权。使用链接 worktree 时，请在重试前核实项目登记和 `git worktree list --porcelain` 的输出，不要悄然切换到其他检出目录。

其他命令包括 `init`、`add`、`remove`、`projects`、`serve`、`tunnel`、`app`、`desktop`、`setup` 和 `install-host`。执行 `gemini-connect <command> --help` 查看当前选项。`serve` 默认隐藏端点中的令牌。`GEMINI_CONNECT_SHOW_SECRET_ENDPOINT=1` 会显示完整地址，请避免在共享日志中使用。

## 开发与验证

要用同一份图标生成桌面安装 ZIP、独立 wheel 和两种浏览器扩展包，请安装 Git、Node.js 和 uv，然后在 Git 工作区根目录执行 `python3 scripts/build_bundle.py`。脚本读取 Git 已跟踪文件的当前内容，核对图标后把产物写入 `dist/`。

在 macOS 或 Linux 上，从全新检出的仓库创建开发环境并安装后端依赖。无需登录 Gemini 即可运行首页示例对应的回归测试。

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install ./backend
python3 -m unittest discover -s backend/tests -p test_delegate_recovery.py -k two_reworks -v
```

执行 `python3 scripts/check.py` 会运行后端测试、前端测试并构建两种扩展。也可分项执行。

```bash
PYTHONPATH=backend python3 -m unittest discover -s backend/tests -v
node extension/test_frontend.mjs
node extension/build.mjs
```

在 Linux 上，可在安装了后端的环境中额外运行以下 MCP 与原生消息检查。当前[冒烟脚本](../backend/tests/smoke.py#L146-L148)预期生成 5 份注册文件，macOS 安装器还会为 ego lite 生成第 6 份，因此该平台会在数量断言处失败。

```bash
python3 backend/tests/smoke.py core
python3 backend/tests/smoke.py disabled
```

工作区协作细节见[本地代码 Skill](../skills/gemini-connect-local-code/SKILL.md)。本项目采用 [MIT 许可证](../LICENSE)，版权声明为 © 2026 Sword-New-New。
