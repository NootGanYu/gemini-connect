---
name: gemini-connect-local-code
description: >-
  当用户提到本地代码、本机项目目录、本地文件、本地 Git 仓库，或要求查看、搜索、修改自己电脑上的项目文件及运行本地构建/测试命令时触发（Use whenever the user asks to inspect, read, search, edit, diff, build, test, or run commands on local code, local files, a local project directory, or a local Git repository）. 优先使用已连接的 Gemini Connect（或用户配对时自定义的本地代码 MCP），而不是云端沙箱或临时工作区。
---

# Gemini Connect 本地代码协作指引

凡涉及用户电脑上的**本地代码、本机项目目录、本地文件、本地 Git 仓库或本地项目命令**，优先通过已连接的 **Gemini Connect**（若用户在客户端中配对时起了其他连接名，请使用对应连接）提供的 MCP 工具直接访问，不要默认改用云端沙箱或凭空猜测本机内容。连接就绪后即可直接调用工具，无需填写任何会话编号。

## 触发信号

出现以下任一意图时，直接走本机 MCP：

- 查看或梳理本地代码、目录结构、文档、配置或图片；
- 搜索本地项目中的文件名或代码关键词；
- 查看本机 Git 状态、分支、提交日志、Diff 或执行 Git 操作；
- 修改本机项目文件、新建脚本或应用代码补丁；
- 在本机项目目录中运行测试、构建、开发服务或预设任务。

## 推荐调用顺序

1. **先确认范围**：每次新对话首次访问或切换项目时，先调用 `file_access_scope` 获取默认本机项目目录、Git 分支、未提交改动、项目说明文件和可用预设任务。
2. **只读探查优先**：使用 `search_files`、`list_directory`、`read_lines`、`read_project_files`、`read_file` 或 `git_read` 读取真实内容后再给方案或动手改代码。
3. **精准修改代码**：修改已有文本/代码文件时优先使用 `apply_patch`（传入读取得到的 `expected_sha256`），新建或整文件写入再使用 `write_file`；涉及多文件改动时优先使用 `patch_project_files` 或 `write_project_files` 减少工具调用次数。
4. **可控命令执行**：常规读写和 Git 查询优先使用专用文件与 Git 工具；确需运行测试、构建或脚本时调用 `run_command` 或 `run_task`，超时或后台任务使用 `command_status` 查看输出，必要时调用 `stop_command` 停止。
5. **清晰配合本机审批与全局提示**：
   - 若写文件、删除、Git 变更或运行命令返回 `status="pending"`，先简明说明将修改哪个本机项目路径或执行哪条命令，请用户在本机 Gemini Connect 审批卡片中确认，再凭返回的请求 ID 调用 `approval_status` 获取结果。
   - 若工具返回包含顶级 `_owner_messages`（来自控制台的全局提示），请按最新补充或转向指令调整后续动作；若同时包含 `interrupted_by_owner: true`，说明本次调用已被用户叫停，请立即先响应用户新指令。
   - 仅在执行当前任务需要时调用工具，不要为了等待用户插话或维持连接而循环轮询。

## 多项目与路径边界

- 如果用户提到其他已登记项目，在支持 `project` 参数的工具中传入对应项目名，或使用已放行目录的绝对路径。
- 如果目标目录尚未登记被边界拦截，告知用户可在桌面伴侣或扩展侧边栏的「工作区与权限」视图中添加工作区，或运行 `gemini-connect add <目录路径>` 登记后再继续。

## 表达与文件引用约定

- 向用户说明操作时，使用“访问本地代码”“修改本机项目文件”“在项目目录运行命令”等准确、克制的表述，动手修改前先说明改动范围。
- **条件化文件卡片（`GC_FILES_V1`）**：
  - 当工具返回包含顶级 `file_cards` 列表时（通常是已启用浏览器扩展的 Gemini 网页端），按返回中的 `file_card_reply` 约定，在正文中只写简洁文件名，并在回复末尾附带 `GC_FILES_V1` 代码块（原样复制 `fileRef`，不要编造或修改）。
  - 当工具返回**不包含** `file_cards` 时（例如本机 Gemini CLI 通道、未打开扩展的 Gemini 桌面端，或用户关闭了文件卡片），不要输出 `GC_FILES_V1` 代码块，改为把**完整本机路径用行内代码（反引号）单独写出来**（例如 `` `/path/to/file` `` 或 `` `D:\path\to\file` ``），不要拼 `file://` 链接。
