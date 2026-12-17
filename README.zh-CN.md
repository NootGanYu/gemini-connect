<h1 align="center"><img src="extension/src/icons/icon-128.png" width="38" alt=""> Gemini Connect</h1>

<p align="center"><strong>把 Gemini Web 变成 Claude Code 和 Codex 桌面端的 Subagent。</strong></p>

<p align="center">
  <a href="README.md">English</a> · 简体中文 · <a href="#快速安装">快速安装</a> · <a href="#让-gemini-检查返工次数上限">委派示例</a> · <a href="guides/setup.zh-CN.md">操作指南</a> · <a href="LICENSE">MIT</a>
</p>

在编程对话里把代码审查、故障排查或测试分析交给 Gemini Web。它通过 MCP 访问你授权的 Git 工作树，**把结果送回派单的原会话**。主 Agent 验收后可以直接采用，也可以把反馈发回同一个 Gemini 对话。

基于上游 **[Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge)** 开发。感谢原作者和贡献者提供本地工具、审批机制、桌面伴侣与浏览器扩展。Gemini Connect 在此基础上加入了项目专属连接器、工作树识别和 Subagent 委派回环。

## 快速安装

**请从本仓库的 `main` 分支安装**，需要 Python 3.11 或更高版本。两个宿主 Skill 和完整的验收回环在 v1.2.0 之后加入。也可以[下载 main 源码包](https://github.com/NootGanYu/gemini-connect/archive/refs/heads/main.zip)，解压后进入根目录，直接运行对应系统的安装脚本。

**macOS 和 Linux**

```bash
git clone https://github.com/NootGanYu/gemini-connect.git
cd gemini-connect
bash scripts/install.sh --desktop
export PATH="$HOME/.local/bin:$PATH"
gemini-connect --version
```

**Windows PowerShell**

```powershell
git clone https://github.com/NootGanYu/gemini-connect.git
cd gemini-connect
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Desktop -Shortcut
```

Windows 安装后新开终端运行 `gemini-connect --version`。版本号能确认安装成功。要在 Gemini 网页端或桌面端直接操作项目，请按[操作指南](guides/setup.zh-CN.md#登记工作区)登记目录、配置 HTTPS 并授权。要从编程会话派单，请继续下面三步。

## 接入 Gemini Web 子代理

以下以 macOS 为例。首次授权窗口和临时文件验证有[平台限制](guides/setup.zh-CN.md#项目连接器与委派设置)。使用支持**任务模式**和**自定义 MCP 应用**的账号，在 [ego lite](https://lite.ego.app/) 登录 Gemini Web。确认主会话能找到 `ego-browser` Skill 并运行 `ego-browser skill`。无需 Gemini API Key。

### 1. 启动服务

运行 `gemini-connect setup --no-probe`，保留 `secret-url` 鉴权，按部署方式选择一项。子代理需要固定 HTTPS 地址。

| 已有条件 | 向导选项 | 配置完成后运行 |
| --- | --- | --- |
| 已安装 `cloudflared`，有固定域名和隧道令牌 | [3 · Cloudflare 固定隧道](guides/setup.zh-CN.md#cloudflare-固定隧道) | `gemini-connect tunnel` |
| 有能转发至本机服务的 HTTPS 反向代理 | [4 · 自建反向代理](guides/setup.zh-CN.md#自建反向代理) | `gemini-connect serve` |

保持服务运行，另开终端执行 `gemini-connect desktop` 处理审批。配置向导可能显示包含密钥的 URL，请勿分享终端截图。

### 2. 选择主会话

安装脚本会部署桌面程序。另将 [`skills/`](skills/) 下的 `gemini-init` 和 `subagent2gemini` 两个目录完整放到宿主能读取的位置，保留各自的 `references/`。放好后，在目标项目根目录开启新会话。

| 宿主 | Skill 放在哪里 | 怎样接收结果 |
| --- | --- | --- |
| [Claude Code](https://code.claude.com/docs/en/skills) | 本仓库请把 `skills/` 下两个目录复制到 `.claude/skills/`。其他项目请复制到目标项目的 `.claude/skills/`。 | [原生后台任务通知](skills/subagent2gemini/references/gemini-connect-delegate.md) |
| [Codex 桌面端](https://developers.openai.com/codex/skills/) | 复制到目标项目的 `.agents/skills/`，在 Codex 会话中执行 `gemini-connect codex doctor` 检查队列支持。 | [原对话队列与一次性票据](skills/subagent2gemini/references/gemini-connect-delegate.md) |

### 3. 验证任务能否回到原对话

在 Claude Code 里发送下面这段。Codex 桌面端请把开头换成 `$gemini-init`。

```text
/gemini-init 初始化当前项目，允许用随机临时文件做一次只读验证。
请确认 Gemini 的回报能让当前对话自动继续。
```

在本机授权窗口核对目录和权限。[接入 Skill](skills/gemini-init/README.md) 会检查连接器，让 Gemini 读取临时文件，核验完成通知并清理文件。看到 `status=ready`、`workspaceReady=true` 和 `hostResumeVerified=true` 后，就可以[试一次代码审查](#让-gemini-检查返工次数上限)。

> **哪些数据会发出去？** Gemini 会收到任务、项目元数据和工具返回的内容。验证用的是随机数据，读取授权覆盖项目文件。请先选择可以共享的项目，妥善保管连接器 URL。需要委派修改时，另行验证写入能力。

## 让 Gemini 检查返工次数上限

[接入完成](#快速安装)后，在本仓库的 Claude Code 对话里粘贴下面这段。在 Codex 桌面端，把开头换成 `$subagent2gemini`。

```text
/subagent2gemini 如果主会话第三次要求 Gemini 返工，会发生什么？
只读 backend/gemini_connect/delegate_recovery.py 和
backend/tests/test_delegate_recovery.py。
给出限制返工次数的代码和对应的测试断言，标出行号。不要改文件或执行命令。
```

答案可以当场核对。[`Receipts.review`](backend/gemini_connect/delegate_recovery.py#L217-L231) 会把第三次返工请求改为 `takeover`，由主会话接管。[回归测试](backend/tests/test_delegate_recovery.py#L178-L196)断言总共只创建了三个任务，首次派发一次，返工两次。

如果 Gemini 只给了实现，漏了测试，主会话可以直接追问 **“哪条断言证明不会创建第四个任务？”** Gemini 保留上轮上下文，补交证据。主会话收到新回执，核对行号后继续原计划。

## 一次委派如何回到原会话

![Claude Code 或 Codex 桌面端派发任务，Gemini Web 通过 MCP 操作本地工作区并回报。主会话最多可在原网页对话中要求两轮返工。](guides/assets/delegation.svg)

浏览器负责发送简短的触发指令，任务正文和结构化报告通过 MCP 传递。主会话可以直接核对[改动文件、执行命令、测试结果和阻塞原因](backend/gemini_connect/delegate_cli.py#L82-L105)。

| 步骤 | 发生了什么 |
| --- | --- |
| **派发** | 主会话核对项目、Git 工作树、权限和通知能力，登记请求，再通过 [ego lite](https://lite.ego.app/) 触发 Gemini Web 任务。 |
| **执行** | Gemini 调用 `get_pending_task` 领取任务，通过项目专属连接器使用已授权的文件、Git、命令和本地 Skill 工具。 |
| **回传** | Gemini 调用 `report_task_done` 上报。Claude Code 收到原生后台通知，Codex 桌面端通过原对话队列收到任务编号和一次性票据。主会话再从本机取回结果。 |
| **验收** | 主会话核对引用、文件差异或测试。通过就整合一次，缺证据就回原对话返工，最多两轮，仍未通过就接管。重复通知不会触发二次整合。 |

[委派 Skill](skills/subagent2gemini/README.md) 需要手动开启，只在当前主会话生效。同一项目默认逐项委派。Codex 桌面端可通过一个项目连接[并行委派 2 至 8 个只读任务](skills/subagent2gemini/README.md#同项目只读并行)。使用 `--wait-first` 可先取回首份回执，其余任务继续运行。中断后，`gemini-connect codex parallel --resume` 只会重排能确认未发送的任务。

发送 `/subagent2gemini off` 或 `$subagent2gemini off` 可停止新派单和返工，已发出的任务仍由主会话收尾。

## 还有哪些用法

| 集成 | 可以做什么 |
| --- | --- |
| [Gemini 网页端和桌面端](guides/setup.zh-CN.md#远程代理与鉴权) | 通过 HTTPS 直接检索源码、查看差异、应用补丁或运行获准的测试。 |
| [Git worktree](guides/setup.zh-CN.md#项目连接器与委派设置) | 在功能分支的工作树里审查代码。派发前会核对实际目录与登记项目的关系，避免误用主工作树。 |
| [本地 Skills](guides/setup.zh-CN.md#扩展权限与本地-skills) | 按项目和连接启用指定 Skill，在 Gemini 草稿中插入指令，或允许模型按描述匹配。 |
| [桌面伴侣和浏览器扩展](guides/setup.zh-CN.md#扩展权限与本地-skills) | 审批文件差异和命令、叫停运行中的任务、查看活动记录，或从网页文件卡片定位本地文件。 |
| [Web 预览](plugins/web/README.md) · [Godot](plugins/godot/README.md) | 通过可选插件检查本地网页的手机和桌面布局，或运行 Godot 项目并查看运行日志。 |

> **单轮工具调用预算：** Gemini 网页端单条消息存在约 40 次 MCP 工具调用上限。请优先使用批量读写改（`read_project_files` 最多 20 个文件、`patch_project_files` 最多 16 个文件 / 80 处修改、`write_project_files` 最多 16 个文件 / 512 KiB）。接近上限时先做最小验证并在回复内输出结构化进度摘要（提示回复「继续」），不要在项目仓库内生成临时检查点文件；委派模式下，若页面停在空闲态且本轮确有工具推进，驱动默认自动续跑最多 3 轮（可通过 `--max-continues` 调整或设为 `0` 关闭）。

**参与开发** · [运行检查](guides/setup.zh-CN.md#开发与验证) · [持续集成](https://github.com/NootGanYu/gemini-connect/actions/workflows/check.yml) · [回执流程](skills/subagent2gemini/references/gemini-connect-delegate.md) · [排查接入问题](guides/setup.zh-CN.md#诊断与命令参考)

## 上游与许可

Gemini Connect 由本仓库独立维护，沿用上游 [Gemini Bridge](https://github.com/Sword-New-New/Gemini-Bridge) 的 [MIT 许可证](LICENSE)，保留原版权声明 © 2026 Sword-New-New。Godot 插件保留了 [GoPeak 许可声明](plugins/godot/gemini_bridge_godot/GOPEAK_LICENSE.txt)。
