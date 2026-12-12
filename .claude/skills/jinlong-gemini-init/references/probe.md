# 探针授权与清理

各命令均附主文件的 readiness 参数。

## 授权

确认请求涵盖无业务测试。本机在项目根创建并安全清理随机文件，向 Gemini Web 发送项目 ID、探针相对路径、随机内容及任务元数据。外发范围不明先用 AskUserQuestion 澄清。

用 Ego 时，执行 prepare 或直接续接 verify 前按 `ego-browser` 技能阅读 `ego-browser skill`。不自行操作网页或换驱动。仅面板明确本项目专属“完全信任”时，由 Ego 处理当前任务对话中匹配的工具卡。用户明确偏好“始终允许”才优先 Always allow，否则仅 Allow once。不得代选整组权限。登录、验证码、OAuth、平台风险确认及其他审批卡交用户，暂停后复查。

## 仅 nextAction=prepare

缺权限先一次展示 `changes`、根、专属身份、权限及服务影响。运行 `gemini-connect workspace-init prepare`，由受信本机界面合并确认，不代点，已有权限不重问。仅 `status=prepared` 时取 `task_id` 继续验证。

## 清理原任务

- `cleanup` 只重试 `gemini-connect workspace-init cleanup --task-id "$TASK"`，不重派，异常文件保留并提示。
- 仅用户明确放弃才前台执行 `gemini-connect workspace-init abandon --task-id "$TASK"`。
