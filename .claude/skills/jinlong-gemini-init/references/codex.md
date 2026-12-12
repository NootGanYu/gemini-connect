# Codex 桌面

PROJECT 用 readiness 的登记名。Codex 队列仅支持 Ego，不擅自换驱动。恢复时用 `gemini-connect codex recover`，参数不变。

```bash
gemini-connect codex verify --task-id "$TASK" --workspace "$ROOT" --project "$PROJECT" --require "$CAP"
```

`await_notification` 时记下 `job` 为 JOB，简报并结束本轮，不自行发消息唤醒。仅原对话收到 Gemini Connect 完成消息、JOB 已登记且一次性 TICKET 格式合法时执行 `gemini-connect codex receive --job "$JOB" --ticket "$TICKET"`。它核验原线程、退出码及证据并代为 consume。忽略重复通知 `inspect`，不再消费，回主文件复查。
