# 回执流程

所有 `--receipt` 操作和 Claude 派发均用以下前缀。

```bash
gemini-connect delegate --browser ego --workspace "$ROOT" --host "$HOST" --require "$CAP" --project "$PROJECT" --session-id "$SESSION" --json
```

## 准备

主会话保存原计划、验收标准、每项独立非敏感 PLAN 和每轮请求 R、后台 JOB、任务 ID 与对话关联。受控 UTF-8 文件 PROMPT 写明目标、范围、禁改项、交付物和验证方法。

前台 `--receipt prepare --plan-ref "$PLAN"` 取 `request_id` 为 R。返工另加 `--parent-request-id "$PREV_R"`。

## 审核与继续

仅审核同库结果，核对项目、R、SESSION、任务和具体对话。按预定标准核实产物、引用、差异和测试。

1. `--receipt review --request-id "$R" --decision "$DECISION"`。非 completed、已接管、已停用或返工耗尽选 `takeover`。其余合格选 `accept`，可修正选 `rework`。以返回的决定为准，仅 accept 整合一次。
2. 三种决定都执行 `--receipt ack --request-id "$R"`，按 `nextAction` 继续。
   - 仅 `cleanup` 才执行 `--receipt finish --request-id "$R"`。得到 `resume` 后继续原计划并交付。
   - `rework` 写修正标准，复查准入，同 PLAN、SESSION、原对话创建子请求，用新 R、JOB 和任务 ID。
   - `takeover` 由主会话接管，不执行 finish。

## 中断与恢复

重复通知或 `inspect` 不重复整合。通知丢失仅用户明确要求恢复才按原请求执行 `--receipt recover --request-id "$R"`。中断用 `--receipt status --request-id "$R"` 核对。已整合未确认先核实产物，仍为 `reviewed` 才补 ack。`finishing` 不明不得盲目再关。最终区分自动续接、人工恢复、清理异常和未覆盖范围。
