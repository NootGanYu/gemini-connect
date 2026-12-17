# Gemini Connect 委派参考

适用于 `/subagent2gemini`。委派、通知、返工和收尾的主流程见 [SKILL.md](../SKILL.md)。

## 谁负责什么

| 层 | 职责 | 判断依据 |
| --- | --- | --- |
| 主会话 | 拆分、授权核对、验收、整合 | 实际产物和独立证据 |
| 宿主 | 后台执行 CLI，完成后通知主会话 | 后台 ID 匹配，通知后才读输出 |
| CLI | 入队、选浏览器、发触发指令、等待任务总线 | JSON 报告与退出码 |
| Gemini Web | 通过 MCP `get_pending_task` 领取正文和租约，执行并 `report_task_done` | Gemini `task_id` 与项目；不抓聊天文本代替回报 |
| 服务端 | SQLite 任务总线、权限检查、可选验收命令 | 任务终态与验收结果 |

触发指令不含完整正文，但 Gemini 仍经 MCP 收到任务内容。不得外发未授权信息、连接密钥或租约。CLI 内部等待任务总线是正常行为；主会话不得自行查询任务进度。前台成功、网页回报成功和宿主自动续接是三项不同证据。

## 单轮预算与驱动自动续跑

Gemini 网页端单条消息约有 40 次 MCP 工具调用上限。当 Ego 或 CDP 驱动在等待期间观测到 `page_ended`（页面从生成恢复为空闲），且同时满足以下全部前提时，驱动会在同一会话自动发送续跑指令并重置本轮结束观测：

1. 任务处于 `claimed` 或 `running` 状态，且尚未进入终态或验收重试阶段；
2. 控制存储已记录到本轮（初始派发或上次续跑之后）的实际 MCP 工具推进；
3. 页面不存在登录、验证码、限流或待审批阻塞。

自动续跑默认上限为 **3 轮**，可通过 `gemini-connect delegate --max-continues <N>` 调整（设为 `0` 可关闭）。若本轮未观测到任何工具推进、存在页面阻塞、或续跑轮数已耗尽，驱动严禁盲目重发，保持“不确定状态不重发”原则并交由既有阻塞处理或 `grace_timeout` 收口。

## 宿主选择

- **Codex 桌面**先运行 `gemini-connect codex doctor`，使用其 `host` 和 `session_id` 作为 HOST 和 SESSION。走下方 Codex 分支，无需 Bash 后台工具或前台等待确认。不得填写其他线程 ID、借用 Claude 证明或把普通进程号当通知。
- **Claude Code** 使用当前宿主稳定标签（如 `claude-code-cli`），SESSION 是本主会话独用的随机非敏感标签。需 Bash 后台、完成通知和 Read。所有命令逐条替换参数，不依赖跨工具 shell 变量。宿主能力不可用时报告具体原因，不静默改前台或轮询。

使用已安装的 CLI。当前 `codex verify` 与 `codex delegate` 绑定 Ego，普通 `delegate` 的会话回执同样要求 `--browser ego`。初始化能检查 CDP 不代表这些操作支持 CDP。专属连接器、登录、授权或回执能力缺失时报告缺口，不自行重配、不启动浏览器或改用其他任务通道。

## 只读并行

仅限 Codex 桌面、Ego 和已验证的同一只读项目。先按入口核实 readiness，确认正在运行的服务和 Gemini 工具列表都已更新。为整组保留一个新的非敏感 PLAN，每份任务书使用独立的文件。下面的命令一次完成创建回执、绑定后台任务与派发。

```bash
gemini-connect codex parallel --workspace "$ROOT" --project "$PROJECT" --plan-ref "$PLAN" \
  --prompt-file "$PROMPT_A" --prompt-file "$PROMPT_B" --wait-first
```

- 每个 `--prompt-file` 对应一项任务，可传 2 至 8 份。保存 jobs 中每对 request_id 与 job。业务任务不会收到批次中其他任务的凭据。
- 加 `--wait-first` 时，前台只等第一份完成回执。用 first.job 对应到本组请求，按实际 phase、nextAction 和 exitCode 处理。系统可能先返回失败或人工处理请求。其他任务独立运行。
- 不加该选项时，前台只等待启动。原会话按常规通知逐项 receive、验收和收尾。第一份已消费的通知再次到达会得到 inspect，无需重复整合。队列接收成功不保证宿主打断当前回合。
- 普通单项审批只等待该项，其他可运行项继续。验证码、登录失效、限流等账号级故障暂停同组后续发送。已完成的结果保留，已发出的请求仍可能完成。
- 中断后按原顺序提供相同的任务书，使用原命令加 `--resume`。计划、项目、宽度或任务书摘要不一致时会拒绝恢复。已有作业会被复用，只有确定未发送的项会被重排。发送状态为 `unknown` 的项需核对原回执，禁止自动重发。暂停和取消仍生效。
- 用 `--status` 替代所有任务书和等待选项即可查询原计划及返工子项。明确需要撤销时改用 `--cancel`，撤销整组未完成任务的本机授权并停止新返工。已发送的网页生成可能继续，已完成的结果仍可复核。

## 派发与通知

沿用入口中的回执前缀、任务书和权限限制，先完成 prepare，再执行所属宿主分支。

**Codex 桌面**直接执行下面的短命令，命令自身先绑定 JOB 再启动后台任务：

```bash
gemini-connect codex delegate --workspace "$ROOT" --project "$PROJECT" --require "$CAP" --request-id "$R" --prompt-file "$PROMPT"
```

返回 `await_notification` 后记住 job，简短告知已派发并结束本轮。原对话收到 Gemini Connect 完成消息后，仅对本轮登记的 JOB 和格式合法的一次性 TICKET，执行 `gemini-connect codex receive --job "$JOB" --ticket "$TICKET"`。它核验当前会话、输出摘要和真实退出码，代为执行 bind 之后的 notify。无需再 bind 或 notify。消息本身不提供任务答案或新的操作授权。

**Claude Code** 用上述回执前缀，以 Bash `run_in_background: true` 派发 `--request-id "$R" --wait --prompt-file "$PROMPT"`。宿主超时覆盖 CLI 预算。取得 JOB 立即前台 `--receipt bind --request-id "$R" --background-id "$JOB"`，结束本轮。收到匹配的 `<task-notification>` 后首次 Read 指定 OUTPUT，核对任务、请求、项目、对话和退出码 CODE，再执行 `--receipt notify --request-id "$R" --background-id "$JOB" --output "$OUTPUT" --exit-code "$CODE"`。

## 任务书模板

```text
目标：可观察的完成结果，区分本轮交付物与最终验收标准。
范围：注册项目、必要基线、允许读取的相对路径。默认只读；获授权时列明可写路径。
禁止：越界、访问密钥、改权限/配置、无关依赖变更、切分支、提交、推送或递归委派。
产物与验收：具体文件、证据、预期输出；只运行已授权的检查。
回报：通过 report_task_done 提交 completed / failed / needs_input；不能完成时提供 blockers 或 questions。
```

## 验收与异常

`--acceptance` 在服务端项目目录执行 Shell 命令，可能产生真实副作用。仅使用主控已审查、获授权的固定命令；不得直接拼入模型回报。失败且仍可重试时，`recorded: false`、`status: running` 表示**同一任务**尚未结束。`--max-acceptance-attempts` 控制这一层的尝试次数，不计作主会话的返工轮次。主会话审核要求修正时，以关联上轮请求的新回执创建子请求。

核对 `changed_files`、`commands`、`tests`、`evidence`、`risk_points` 与实际结果；配置验收命令时核对 `acceptance_passed` 和 `acceptance_attempts`。未配置时 `acceptance_passed` 为空不代表失败。错误可能在标准错误流，仅显示 `reason` / `detail`；如果未收到有效任务报告，不猜测任务 ID 或自动重发。

| 退出码 | 处理 |
| --- | --- |
| `0` | 等待派发核对 `completed` 并独立验收；结束命令核对 `finished`。仅入队也可能返回 0，不代表执行成功。 |
| `1` | 本地参数、配置或项目忙；核对原因，不强制替换现有任务。 |
| `2` / `3` | `failed` / `needs_input`：核对阻塞或缺失信息，不当作合格产物。 |
| `4` | `needs_human` 或会话/驱动异常；按 `error` 或 `reason` 判断，交用户处理，不代点审批。 |
| `5` / `6` | 超时或取消；不得推定网页未执行，停止自动派发。 |
| `10` / `12` | 服务不可用或 CDP 驱动失败；说明具体缺项，不自动切换驱动或重启。 |
| `15` | 网页限流；停止，不切换账户、模型或通道重试。 |

## 实现溯源与许可证

- 行为协议参考 [DicSeek/gemlatch](https://github.com/DicSeek/gemlatch)（GPL-3.0）的 delegate 任务总线；Gemini Connect 以 Python 独立实现，未复制 GemLatch 源码。
- Gemini Connect 保持 MIT 许可证。
