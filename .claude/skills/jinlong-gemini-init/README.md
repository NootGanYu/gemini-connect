# jinlong-gemini-init 使用指南

开始委派前，用这个技能确认 **Gemini Web 能访问指定项目，并能把结果自动送回当前对话**。

第一次用，先在项目根目录打开 Claude Code，把下面这句发到对话框。它只查状态，不创建测试文件，也不向 Gemini Web 派发任务。

```text
/jinlong-gemini-init 只检查当前项目的接入状态，告诉我还缺什么。
```

## 调用速查

| 想做什么 | 可以直接发给 Claude Code | 会得到什么 |
|---|---|---|
| 首次接入 | `/jinlong-gemini-init 初始化当前项目，允许用随机测试文件做一次只读验证。` | 检查 Gemini 能否读取测试文件、把结果送回当前对话 |
| 以后要让 Gemini 改文件 | `/jinlong-gemini-init 验证当前项目的读写能力，只允许用临时测试文件验证。` | 额外核对写入和读回结果 |
| 更换客户端后复查 | `/jinlong-gemini-init 只检查这个项目在当前客户端的通知验证记录。` | 查看已有记录，不发起新测试 |
| 上一次验证中断 | `/jinlong-gemini-init 请恢复上一次验证，沿用原任务，不要重发。` | 在原后台任务结束后核对原任务，或说明无法恢复的原因 |

默认使用当前目录，不向上查找。若你打开的是子目录，可以指定项目根目录和已登记的项目 ID。把下面的示例路径和 ID 换成自己的即可。

```text
/jinlong-gemini-init 只检查 /work/demo，登记的项目 ID 是 demo，不做初始化。
```

## 首次验证前准备什么

1. 按[快速安装](../../../README.zh-CN.md#快速安装)安装 Gemini Connect，配置[固定隧道或自建反向代理](../../../guides/setup.zh-CN.md#远程代理与鉴权)并启动服务。此流程需要**固定 HTTPS 地址和 `secret-url` 认证**，临时的 `trycloudflare.com` 地址和 OAuth 接入无法通过检查。
2. 确保 `ego-browser` 可用，并在 [ego lite](https://lite.ego.app/) 中登录 Gemini 网页版。Claude Code 可明确指定 Chrome/CDP 做验证。后续要用委派技能，请保留默认的 Ego。
3. Claude Code 需要能收到后台任务完成通知。Codex 桌面端需要先在当前会话运行 `gemini-connect codex doctor` 核对队列支持，把示例开头换成 `$jinlong-gemini-init`。Codex 桌面端的后台验证使用 Ego。

在其他项目中使用时，将本仓库 `.claude/skills/` 下的 `jinlong-gemini-init` 和 `subagent2gemini` 两个目录完整复制到目标项目。Claude Code 放在 `.claude/skills/`，Codex 桌面端放在 `.agents/skills/`。保留各自的 `references/`，然后在目标项目打开新对话。

## 验证流程

```mermaid
flowchart TD
    A["检查项目、权限和客户端"] -->|只检查或已就绪| B["报告状态，结束"]
    A -->|需要验证| C["核对授权，必要时请你确认"]
    C -->|拒绝或取消| D["停止，不发送任务"]
    C -->|已授权| E["用临时文件验证所需能力"]
    E --> F["等完成通知回到原对话"]
    F --> G{"核验通过？"}
    G -->|是| H["清理文件，复查接入状态"]
    G -->|否| I["保留现场，说明原因"]
```

**只读验证会用到一个临时文件。** Gemini Connect 在项目根目录创建随机文件。Gemini Web 读取并回报内容，只有你要求验证写入时，它才会修改该文件并读回。这个过程会发出项目 ID、工作树路径、文件相对路径、随机内容、测试指令和任务信息，无需发送业务文件内容。

**授权时请核对项目范围。** 本次测试只用临时文件，但读取授权覆盖该项目内的文件。macOS 上首次授权时，请在“Gemini Connect · 工作区授权”窗口核对目录、项目和权限变化后再决定。已有权限无需重复确认。其他平台若提示需要人工授权，请先处理提示再复查。登录、验证码和账号确认由你完成，不要把密钥或接入链接贴进对话。

## 怎样判断可以开始委派

| 看到的结果 | 下一步 |
|---|---|
| `status=ready`，且 `workspaceReady` 和 `hostResumeVerified` 都为 `true` | 可以开始只读委派。需要写入时，另确认 `verified.write=passed` |
| 工作区已通过，通知还没通过 | 正在验证就等原对话收到通知。换了客户端就用新客户端重新验证 |
| 原后台任务已结束，但通知丢失 | 保留原任务 ID，在原对话用上表的恢复请求，不要重发 |
| 清理失败 | 技能会保留被替换或内容异常的文件。确认原因后，可要求“只重试原任务的清理，不要重新验证” |

接入就绪后，在 Claude Code 输入 `/subagent2gemini`，或在 Codex 桌面端输入 `$subagent2gemini`，即可开启日常委派。下一步见 [subagent2gemini 使用指南](../subagent2gemini/README.md)。
