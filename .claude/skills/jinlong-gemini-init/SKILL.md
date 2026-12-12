---
name: jinlong-gemini-init
description: 检查并按需初始化当前工作区的 Gemini Web 专属接入，运行一次无业务探针，按后台通知验收。默认 Ego、只读，不启用日常委派。
disable-model-invocation: true
---

仅验证接入，不启用或调用委派技能。用已安装的新版 `gemini-connect`，保留指定的隔离状态目录和测试环境。不加载项目 Python，不依赖 Gemini CLI。不输出密钥、URL、原始配置、探针答案或截图。

## 只读检查

仅解析以下参数，逐条代入，不把原文拼进 shell。

- ROOT 取指定目录或当前目录的真实绝对路径，不上溯。项目 ID 可选，不猜默认。
- CAP 默认 `read`，明确要求才用 `write`。BROWSER 默认 `ego`，明确指定 Chrome/CDP 才用 `cdp`。
- HOST 区分产品与通知机制，证明不通用。Claude Code 用稳定非敏感标签如 `claude-code-cli`、`claude-code-desktop`。Codex 桌面先跑 `gemini-connect codex doctor` 取 `host`，无需 Claude 工具。

先确认 `gemini-connect readiness --help` 可用。

```bash
gemini-connect readiness --workspace "$ROOT" --host "$HOST" --require "$CAP" --browser "$BROWSER" --json
```

指定项目加 `--project "$PROJECT"`。所有 `workspace-init` 命令均附这组参数。核对 `root/project/cid`、`effective`、`verified`、`blockers`、`nextAction`。

- 只检查或已就绪时直接报告，不创建、不派发。仅 `status=ready` 且 `workspaceReady`、`hostResumeVerified` 同为真才算通过。
- 缺安装、离线、旧服务、范围冲突、身份不同步、无后台通知或无法确认即停。首次安装可用 `gemini-connect onboard plan --json` 诊断。不自动开公网、迁移、停服、设默认、复制通用策略、改库或换令牌。

## 按 nextAction 继续

- `prepare`、直接续接 `verify` 或清理前先读[探针授权与清理](references/probe.md)。外发前核实授权。拒绝、取消或 `needs_human` 即停，不自动重试。
- TASK 取原 `task_id`。`verify`、恢复及收通知先读对应宿主流程 [Codex 桌面](references/codex.md) 或 [Claude Code](references/claude-code.md)。后台启动后结束本轮，禁轮询、查库、提前读输出、定时等待、另派任务或伪造通知。
- `consume` 缺匹配通知只分报工作区和宿主状态，不消费。`recover`、中断或发送不明不重发、不换会话。仅原后台已结束且用户明确要求恢复才将验证命令中的 `verify` 换为 `recover`，沿用 TASK 等新通知。
- `cleanup` 只重试原任务清理，`abandon` 须用户明确放弃。未验收不关对话。

收尾复查 readiness，报告真实根目录、项目、专属身份、变更、是否发送、任务 ID、读写验证、通知消费、清理、阻塞处理及是否模拟。握手、菜单、发送或任务完成均不足以通过。就绪后才可另行同参数复核并用带 `--workspace --host --project --require` 的 `delegate`。

当前请求：$ARGUMENTS
