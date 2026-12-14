# gemini-init 使用指南

第一次把当前工作区接入 Gemini Web，或更换项目、客户端后要重新检查连接时，手动调用 `$gemini-init`。默认检查当前目录的只读能力，使用 Ego 驱动。

## 只看现状

```text
$gemini-init 只检查当前工作区在 Codex 桌面端的只读接入状态。
列出阻塞原因和下一步，不创建探针，不向 Gemini Web 发送任务。
```

检查会区分项目绑定、读写能力和后台通知是否已验证。即使网页已登录，当前会话也可能还没有收到过有效的完成通知。

## 接入与验证

```mermaid
flowchart TD
    A["核对工作区和项目<br/>确认宿主与驱动"] --> B{"所需能力已验证吗"}
    B -->|是| C["报告就绪，不重复派发"]
    B -->|否| D{"只检查或缺少必要条件吗"}
    D -->|是| E["说明缺口并停止"]
    D -->|否| F["核对授权，准备无业务探针"]
    F --> G["按当前宿主发起验证"]
    G --> H{"收到匹配的后台通知吗"}
    H -->|尚未收到| I["保留原任务，不重发"]
    H -->|收到| J["核验证据并清理探针<br/>复查就绪状态"]
    J --> K["报告结果<br/>不自动开启日常委派"]
    classDef entry fill:#e8f1ff,stroke:#5277b5,color:#132f57
    class A entry
    classDef hold fill:#fff4dc,stroke:#ac751b,color:#65410e
    class E,I hold
    classDef result fill:#def6eb,stroke:#308563,color:#164c39
    class C,K result
```

```text
$gemini-init 为当前工作区验证 Gemini Web 的只读接入。
如尚未验证，允许创建并清理一次随机探针，只发送接入验证必需的项目标识、
探针相对路径、随机内容和任务元数据。不发送业务文件。
```

只读指 Gemini 获准使用的能力。本机准备和清理随机探针仍会短暂写入文件。需要登录或人工审批时会暂停。写入能力要另行明确指定 `write`。

## 指定浏览器时

```text
$gemini-init cdp 只查当前项目的接入状态。
说明这份结果能否用于 Codex 后台委派，不切换驱动。
```

当前 Codex 后台验证和日常委派的会话回执都要求 Ego。指定 CDP 时可检查状态，不能用 CDP 的就绪结果代替 Ego 验证。Codex 桌面与 Claude Code 的通知证明也不能互用。

验证通过后，要把实际任务交给 Gemini Web，请另行调用 [subagent2gemini](../subagent2gemini/README.md)。

[执行规则](SKILL.md)
