# Claude Code

HOST 用稳定宿主标签如 `claude-code-cli`。SESSION 用本主会话独有的随机非敏感标签。需 Bash 后台、完成通知和 Read。

准入和 prepare 后，以下命令均用回执流程的前缀。

1. Bash `run_in_background: true` 派发 `--request-id "$R" --wait --prompt-file "$PROMPT"`，宿主超时覆盖 CLI 预算。
2. 取得 JOB 立即前台 `--receipt bind --request-id "$R" --background-id "$JOB"`，结束本轮。
3. 匹配 JOB 的 `<task-notification>` 到达后才首次 Read 指定 OUTPUT。核对任务、请求、项目、对话和退出码 CODE，再执行 `--receipt notify --request-id "$R" --background-id "$JOB" --output "$OUTPUT" --exit-code "$CODE"`。
