# subagent2gemini 使用指南

手动调用 `$subagent2gemini`，可以把当前会话中的独立任务交给 Gemini Web。主会话保留决策和验收权。首次使用可先用 [gemini-init](../gemini-init/README.md) 核对当前工作区的接入状态。

## 一次只派一件事

```text
$subagent2gemini 让 Gemini Web 只读核对公开示例 docs/import-example.md
与 examples/import.csv 的列名。允许发送这两个示例的内容和必要任务说明。
请按列列出不一致之处和所在行，不修改文件。
```

把示例路径换成登记项目中可分享的文件。主会话会核实项目、宿主、Ego 驱动和所需权限，再按这两份材料独立验证回报。默认逐项处理。

## 同项目只读并行

在已通过只读验证的 Codex 桌面会话里，明确指定要同时进行的检查。可以这样说。

```text
$subagent2gemini 同项目只读并行。第一路核对公开示例 docs/import-example.md 的列名，
第二路核对 examples/import.csv 的表头。可以把这两个样例发给 Gemini。
谁先完成就先核对那份结果，最后对比两份报告。不要修改文件。
```

升级服务后，先在 Gemini 自定义应用中刷新并保存工具列表，确认 get_pending_task 含 claim_key，read_file 含 task_id 和 lease_token。每组共用一个项目连接，2 至 8 路是本地上限。实际同时执行的数量取决于 Gemini、账号和网络。并行期间，使用同一项目连接的其他无任务标识调用会被拒绝。

同组共享项目的可读内容。任务标识和租约防止误领、错报，不会把项目文件分隔成独立的保密区。请只选择同一信任范围内的任务。服务会拒绝并行任务执行命令、写入、删除、调用插件或创建下载链接。

普通审批只影响对应任务。出现验证码、登录失效或限流时，暂停同组后续发送，保留已发出的任务和已完成的结果。

中断后，在同一主会话使用原计划、原项目和原顺序的任务书，加 `--resume` 恢复。系统会校验任务数量和内容摘要，复用已有作业，只重排确定未发送的任务。发送状态为 `unknown` 的任务留待核对。恢复不会解除暂停或取消。详见[只读并行](references/gemini-connect-delegate.md#只读并行)。

## 发出后如何回到原会话

```mermaid
flowchart TD
    A["手动启用并核对接入"] --> B{"当前项目和宿主已就绪吗"}
    B -->|否| C["提示检查接入<br/>gemini-init"]
    B -->|是| D["准备任务书和本轮请求"]
    D --> E["交给 Gemini Web<br/>等待宿主通知"]
    E --> F["匹配请求与任务，核验回执"]
    F --> G{"主会话独立验收"}
    G -->|通过| H["整合一次并确认回执<br/>继续原计划"]
    G -->|可修正| I["复查权限，原对话返工"]
    I -->|最多两轮| D
    G -->|已停用或不能再返工| J["主会话接管剩余工作"]
    classDef entry fill:#e8f1ff,stroke:#5277b5,color:#132f57
    class A entry
    classDef hold fill:#fff4dc,stroke:#ac751b,color:#65410e
    class C,J hold
    classDef result fill:#def6eb,stroke:#308563,color:#164c39
    class H result
```

Codex 桌面会在原会话接收完成通知。Claude Code 通过后台任务通知接回结果。通知未到时保留原任务，不反复查询或另开对话。收到通知后还要对照材料验收。

## 启用、恢复与停用

```text
$subagent2gemini
```

当前没有待办时只启用，不派测试任务。后续有合适的工作才派发。指定给 DSH 的同一件工作不会再交给 Gemini。

```text
$subagent2gemini 上次委派的完成通知丢了。请按原请求恢复，
先核实任务和当前会话的关联，不重新发送任务。
```

原请求无法匹配时会报告阻塞。恢复回执不增加写入权限，默认仍为只读。

```text
$subagent2gemini off
```

停止当前会话的新单和返工。已经发出的任务仍按原回执收尾，未完成部分交回主会话。

[执行规则](SKILL.md) · [宿主命令和回执处理](references/gemini-connect-delegate.md)
