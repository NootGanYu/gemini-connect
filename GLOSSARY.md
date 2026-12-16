# 领域词汇表（GLOSSARY）

> 本文档维护 `gemini-connect` 的规范领域术语，用于统一需求、Spec、代码与文档的命名口径。只定义概念边界，不包含具体实现细节。

- **本地守护服务（Local Daemon）**：运行在本机回环地址上的统一 MCP 与控制面后台服务，同时承接本机通道与（按需启用的）远程通道，并维护工作区、权限、审批与审计状态。
- **本机通道（Local Channel）**：仅限本机 MCP 客户端访问的回环通道，使用独立的令牌与连接身份，无需公网隧道。
- **远程通道（Remote Channel）**：经由公网隧道或自建反向代理暴露给 Gemini 网页端或 Gemini 桌面端的可选接入通道，支持 `secret-url`（默认）与 `oauth`（可选高级安全）两种认证模式。
- **连接身份（Connection / `cid`）**：权限策略与审计归属的客户端隔离单元。本机通道与远程通道彼此隔离；远程 `secret-url` 在轮换密钥时保持逻辑连接身份稳定，不丢失既有工作区权限。项目级连接器使用 `remote-secret:<project>` 形式，并把请求强制绑定到该项目。
- **项目连接器（Project Connector）**：每个本地工作区在 Gemini 中对应的独立 Custom MCP App。其 URL 携带项目专属 token，后端把 URL 解析为项目绑定，使该连接只能操作对应工作区。由 `gemini-connect connector setup` 创建与维护，元数据保存在 `<state>/connectors.json`。
- **项目常驻标签（Project Tab）**：每个项目在浏览器中复用的 Gemini 标签/会话。`delegate --browser cdp`（默认驱动）按项目记录其 CDP target，任务结束后保留标签供人工复审；`--fresh-tab` 强制新标签，`--new-chat` 保留标签但新开会话。指针保存在 `<state>/delegate_sessions.json`。
- **Ego 委派空间（Ego Task Space）**：由 Ego 驱动为一次委派及其返工保留的独立浏览器空间。`--continue` 用上一轮任务 ID 找回原对话，创建新任务而不更换对话；`--finish` 在验收后结束空间。
- **工作区（Workspace）**：用户显式添加并授权的本机项目根目录边界；所有文件读写、搜索、定位与命令执行均不得越过该边界。
- **默认工作区（Default Workspace）**：全局生效的默认本机项目目录。对未绑定单项目的通用连接，未显式指定工作区或使用相对路径的工具请求默认解析至此；默认工作区变更时，桌面伴侣、扩展侧边栏与网页灵动岛自动同步。
- **面板查看选区（Inspected Workspace）**：桌面伴侣、扩展侧边栏或网页灵动岛本地用于查看和调整权限策略的工作区视图选区；切换该选区不影响全局默认工作区，但全局默认工作区发生变更时自动跟随对齐。
- **权限策略（Permission Policy）**：按「连接身份 × 工作区 × 操作类别」定义的访问控制规则（允许 / 需审批 / 拒绝），面向新手提供预设档位，并支持展开细粒度矩阵。
- **访问密钥（Secret URL Token）**：用于远程 `secret-url` 模式的 256-bit 路径密钥；向导默认自动生成，也支持用户自定义输入与一键轮换。
- **OAuth 高级鉴权（Optional OAuth Mode）**：远程通道的可选配置项，提供基于 OAuth 2.1 与本地配对确认的按端独立授权与吊销能力，默认关闭、按需开启。
- **代理配置向导（Proxy Setup Wizard）**：面向小白的远程接入向导（同时提供 CLI 与桌面伴侣入口），支持 Cloudflare（Quick Tunnel / Named Tunnel）与自建反向代理（配置模板 + 域名与密钥配置 + 公网连通性探活）。
- **全局提示（Global Owner Notes）**：用户从控制台发出的全局补充引导消息，保存在本机并在后续工具调用返回中（`_owner_messages`）传递给模型。
- **文件卡片（File Cards / `GC_FILES_V1`）**：供浏览器扩展在 Gemini 网页端将工具涉及的本机文件渲染为可一键定位（在系统文件管理器 / macOS Finder 中显示）的交互卡片；按当前运行实例发布，并通过本机通道硬关闭与远程通道扩展心跳（`auto` / `on` / `off`）双层门控，避免污染无扩展客户端。
- **桌面伴侣（Desktop Companion）**：产品的主控制台界面，聚合快速接入向导、工作区与权限管理、待处理审批与活动审计。
- **扩展侧边栏（Extension Side Panel）**：浏览器扩展提供的可选控制台载体，与桌面伴侣复用同一套精简信息架构。
- **网页灵动岛（Web Overlay）**：注入在 Gemini 网页端的轻量悬浮界面，仅保留连接状态、待办快速审批、快捷入口以及 `GC_FILES_V1` 文件卡片渲染。
- **状态迁移（State Migration）**：从旧版 `Gemini Bridge` 状态目录向新版 `Gemini Connect` 目录执行的一次性、非破坏性配置与策略复制迁移。
