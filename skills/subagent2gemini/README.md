# subagent2gemini 使用指南

手动调用 `$subagent2gemini`，可以把当前会话中的独立任务交给 Gemini Web。主会话保留决策和验收权。首次使用可先用 [gemini-init](../gemini-init/README.md) 核对当前工作区的接入状态。

## 一次只派一件事

```text
$subagent2gemini 让 Gemini Web 只读核对公开示例 docs/import-example.md
与 examples/import.csv 的列名。允许发送这两个示例的内容和必要任务说明。
请按列列出不一致之处和所在行，不修改文件。
```

把示例路径换成登记项目中可分享的文件。主会话会核实项目、宿主、Ego 驱动和所需权限，再按这两份材料独立验证回报。同一项目一次只处理一项任务。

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
