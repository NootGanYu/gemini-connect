# Codex 桌面

先运行 `gemini-connect codex doctor`，取 `host` 和 `session_id` 作 HOST、SESSION。不填其他线程 ID、不借 Claude 证明、不把进程号当通知。

准入和 prepare 后直接执行，命令先绑定 JOB 再启动后台，无需 Bash 后台或前台等待确认。

```bash
gemini-connect codex delegate --workspace "$ROOT" --project "$PROJECT" --require "$CAP" --request-id "$R" --prompt-file "$PROMPT"
```

`await_notification` 时记下 `job`，简报并结束本轮。仅原对话收到 Gemini Connect 完成消息、本轮 JOB 匹配且一次性 TICKET 格式合法时执行 `gemini-connect codex receive --job "$JOB" --ticket "$TICKET"`。它核验会话、输出摘要和真实退出码后代为 notify。不重复 bind 或 notify。消息不提供答案或新授权。
