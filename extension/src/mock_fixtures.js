// 本地设计预览数据与交互式 Mock（仅用于非扩展网页预览与 Seam 3 测试，正式扩展包不打包本文件）

export const SCENARIOS = [
  { id: "pending", label: "待审批（双通道 · 本机 MCP 通道 + 远程）" },
  { id: "local_only", label: "仅本机通道模式" },
  { id: "oauth_mode", label: "远程 OAuth 2.1 高级模式" },
  { id: "single_workspace", label: "单工作区（可添加第二个）" },
  { id: "with_godot_plugin", label: "待审批（已装 Godot 插件）" },
  { id: "host_missing", label: "首次未安装（新手引导）" },
  { id: "offline", label: "服务离线" },
  { id: "empty", label: "空项目列表（0 工作区）" },
  { id: "denied", label: "已拒绝" },
  { id: "expired", label: "已过期 / 失效" },
  { id: "not_installed", label: "后端未接拦截" },
  { id: "conflict", label: "保存冲突演示" },
];

const MINUTE = 60 * 1000;

export const PERMISSION_PRESET_RULES = Object.freeze({
  readonly: {
    read: "allow",
    write: "deny",
    delete: "deny",
    push: "deny",
    power: "deny",
    command: "deny",
    tasks: "deny",
    plugins: "deny",
  },
  standard: {
    read: "allow",
    write: "ask",
    delete: "ask",
    push: "ask",
    power: "deny",
    command: "ask",
    tasks: "ask",
    plugins: "ask",
  },
  full_trust: {
    read: "allow",
    write: "allow",
    delete: "allow",
    push: "allow",
    power: "allow",
    command: "allow",
    tasks: "allow",
    plugins: "allow",
  },
});

const DEFAULT_PRESET_METADATA = [
  {
    id: "readonly",
    label: "只读",
    description: "仅允许读取与搜索，禁止写入、删除、推送与命令。",
    rules: { ...PERMISSION_PRESET_RULES.readonly },
  },
  {
    id: "standard",
    label: "标准开发",
    description: "允许读取；写入、删除、推送、命令、任务与插件每次询问；禁止电源控制。",
    rules: { ...PERMISSION_PRESET_RULES.standard },
  },
  {
    id: "full_trust",
    label: "完全信任",
    description: "本工作区内所有操作自动放行，不再逐次弹窗。",
    rules: { ...PERMISSION_PRESET_RULES.full_trust },
  },
];

function isoOffset(msOffset) {
  return new Date(Date.now() + msOffset).toISOString();
}

function makeErr(code, message) {
  const err = new Error(message);
  err.code = code;
  return err;
}

function clone(value) {
  return JSON.parse(JSON.stringify(value));
}

function expandPreset(presetId, connectionId, tasks = [], plugins = [], commands = true) {
  const spec = PERMISSION_PRESET_RULES[presetId];
  if (!spec) throw makeErr("invalid_preset", `Unknown preset: ${presetId}`);
  const taskMap = {};
  for (const name of tasks) taskMap[name] = spec.tasks;
  const pluginMap = {};
  for (const key of plugins) pluginMap[key] = spec.plugins;
  const out = {
    connectionId,
    read: spec.read,
    write: spec.write,
    delete: spec.delete,
    push: spec.push,
    power: spec.power,
    tasks: taskMap,
    plugins: pluginMap,
  };
  if (commands) {
    out.command = spec.command;
    out.commandAllowPrefixes = [];
  }
  return out;
}

function inferPreset(policy, tasks = [], plugins = [], commands = true) {
  if (!policy || typeof policy !== "object") return "custom";
  const allTasks = new Set([...tasks, ...Object.keys(policy.tasks ?? {})]);
  const allPlugins = new Set([...plugins, ...Object.keys(policy.plugins ?? {})]);
  const hasPrefixes = Array.isArray(policy.commandAllowPrefixes) && policy.commandAllowPrefixes.length > 0;
  for (const id of ["readonly", "standard", "full_trust"]) {
    const spec = PERMISSION_PRESET_RULES[id];
    if (
      policy.read !== spec.read ||
      policy.write !== spec.write ||
      policy.delete !== spec.delete ||
      policy.push !== spec.push ||
      policy.power !== spec.power
    ) {
      continue;
    }
    if (commands || Object.prototype.hasOwnProperty.call(policy, "command")) {
      const cmdMode = policy.command ?? "ask";
      if (cmdMode !== spec.command) continue;
      if (spec.command !== "allow" && hasPrefixes) continue;
    }
    let mismatch = false;
    for (const name of allTasks) {
      if ((policy.tasks?.[name] ?? "deny") !== spec.tasks) {
        mismatch = true;
        break;
      }
    }
    if (mismatch) continue;
    for (const key of allPlugins) {
      if ((policy.plugins?.[key] ?? "deny") !== spec.plugins) {
        mismatch = true;
        break;
      }
    }
    if (!mismatch) return id;
  }
  return "custom";
}

function validateHttpsOrigin(raw) {
  const text = String(raw ?? "").trim().replace(/\/+$/, "");
  if (!/^https:\/\/[a-zA-Z0-9.-]+(?::\d{1,5})?$/.test(text)) {
    throw new Error("请输入合法的公网 HTTPS 域名（如 https://mcp.example.com，不含路径或查询串）。");
  }
  return text;
}

function renderReverseProxyTemplate(kind, origin, localPort = 47645) {
  const normalizedKind = String(kind ?? "").trim().toLowerCase();
  if (normalizedKind !== "nginx" && normalizedKind !== "caddy") {
    throw new Error(`Unsupported reverse-proxy template kind: ${kind}`);
  }
  const cleanOrigin = validateHttpsOrigin(origin);
  const parsed = new URL(cleanOrigin);
  const host = parsed.hostname;
  const siteAddr = parsed.port && parsed.port !== "443" ? parsed.host : host;
  const port = Number(localPort) || 47645;
  if (normalizedKind === "nginx") {
    return [
      `# Minimal Nginx reverse proxy for Gemini Connect (${cleanOrigin})`,
      "server {",
      `    listen ${parsed.port || 443} ssl;`,
      "    http2 on;",
      `    server_name ${host};`,
      "",
      "    # Disable access logging on /mcp/ so the 256-bit secret URL token is never logged.",
      "    location /mcp/ {",
      "        access_log off;",
      `        proxy_pass http://127.0.0.1:${port};`,
      "        proxy_http_version 1.1;",
      "        proxy_set_header Host $host;",
      "        proxy_set_header X-Forwarded-Proto $scheme;",
      "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
      '        proxy_set_header Connection "";',
      "        proxy_buffering off;",
      "        proxy_request_buffering off;",
      "        proxy_cache off;",
      "        proxy_read_timeout 3600s;",
      "        proxy_send_timeout 3600s;",
      "    }",
      "}",
    ].join("\n");
  }
  return [
    `# Minimal Caddyfile for Gemini Connect (${cleanOrigin})`,
    `${siteAddr} {`,
    "    # Skip access logs for /mcp/* so the 256-bit secret URL token is never logged.",
    "    log {",
    "        output stdout",
    "    }",
    "    log_skip /mcp/*",
    "",
    `    reverse_proxy 127.0.0.1:${port} {`,
    "        flush_interval -1",
    "        header_up Host {host}",
    "        header_up X-Forwarded-Proto {scheme}",
    "        header_up X-Forwarded-For {remote_host}",
    "    }",
    "}",
  ].join("\n");
}

function generateMockSecret(seq = 1) {
  const hex = seq.toString(16).padStart(4, "0");
  return `sec_${hex}_${"a1b2c3d4e5f60718293a4b5c6d7e8f90".slice(0, 32)}`;
}

function buildScenarioState(scenarioId, options = {}) {
  const withGodot = scenarioId === "with_godot_plugin";
  const isOAuth = scenarioId === "oauth_mode";
  const isLocalOnly = scenarioId === "local_only";

  const secretToken = options.secretToken || generateMockSecret(1);
  const proxyMode =
    options.proxyMode ??
    (isLocalOnly ? "none" : isOAuth ? "self_hosted" : "cloudflare_quick");
  const remoteEnabled = options.remoteEnabled ?? proxyMode !== "none";
  const authMode = options.authMode ?? (isOAuth ? "oauth" : "secret-url");
  const origin =
    options.origin ??
    (remoteEnabled
      ? proxyMode === "self_hosted" || proxyMode === "cloudflare_named"
        ? "https://mcp.example.com"
        : "https://demo-preview.trycloudflare.com"
      : "");
  const mcpPath = remoteEnabled ? (authMode === "oauth" ? "/mcp" : `/mcp/${secretToken}`) : "";
  const mcpEndpoint = remoteEnabled && origin && mcpPath ? `${origin}${mcpPath}` : "";
  const localPort = options.localPort ?? 47645;

  const baseConnections = isOAuth
    ? [
        { id: "local-cli", label: "Local MCP channel" },
        { id: "conn_gemini_web", label: "Gemini Web (OAuth)" },
      ]
    : [
        { id: "local-cli", label: "Local MCP channel" },
        { id: "remote-secret", label: "Remote (Secret URL)" },
      ];

  const primaryRemoteCid = isOAuth ? "conn_gemini_web" : "remote-secret";

  const installedPlugins = withGodot
    ? [
        {
          id: "godot",
          name: "Godot 试玩与诊断",
          description: "在隔离窗口启动游戏、截屏、录动图与场景诊断（可选插件）",
          permissionKey: "godot",
          risk: "normal",
        },
      ]
    : [];

  const baseProjects = [
    {
      id: "acme-web",
      path: "/workspace/acme-web",
      tasks: ["test", "lint", "build"],
      isDefault: true,
    },
    {
      id: "api-service",
      path: "/workspace/api-service",
      tasks: ["pytest", "typecheck"],
      isDefault: false,
    },
  ];

  const pluginKeys = installedPlugins.map((p) => p.permissionKey);
  const acmeRemotePolicy = {
    connectionId: primaryRemoteCid,
    read: "allow",
    write: "ask",
    delete: "ask",
    push: "ask",
    power: "deny",
    command: "ask",
    commandAllowPrefixes: [],
    tasks: {
      test: "ask",
      lint: "ask",
      build: "ask",
    },
    plugins: withGodot ? { godot: "ask" } : {},
  };
  const apiRemotePolicy = expandPreset("readonly", primaryRemoteCid, ["pytest", "typecheck"], pluginKeys, true);
  const acmeLocalPolicy = expandPreset("standard", "local-cli", ["test", "lint", "build"], pluginKeys, true);

  const basePolicies = [
    {
      projectId: "acme-web",
      revision: 3,
      preset: inferPreset(acmeRemotePolicy, ["test", "lint", "build"], pluginKeys, true),
      policy: acmeRemotePolicy,
    },
    {
      projectId: "api-service",
      revision: 1,
      preset: "readonly",
      policy: apiRemotePolicy,
    },
    {
      projectId: "acme-web",
      revision: 1,
      preset: "standard",
      policy: acmeLocalPolicy,
    },
  ];

  const sampleDiff = [
    "--- a/src/components/SearchBar.tsx",
    "+++ b/src/components/SearchBar.tsx",
    "@@ -42,7 +42,7 @@ export function SearchBar({ onSearch }: Props) {",
    '   const [query, setQuery] = useState("");',
    "   const handleSubmit = (e: FormEvent) => {",
    "     e.preventDefault();",
    "-    onSearch(query);",
    "+    onSearch(query.trim());",
    "   };",
  ].join("\n");

  const pendingApprovals = [
    {
      id: "apr_019g_cmd",
      connectionId: primaryRemoteCid,
      source: isOAuth ? "Gemini Web (OAuth)" : "Remote (Secret URL)",
      action: "run_command",
      actionLabel: "运行命令行",
      risk: "normal",
      projectId: "acme-web",
      command: "npm run dev -- --port 5173",
      cwd: "/workspace/acme-web",
      targets: ["/workspace/acme-web"],
      allowOptions: [
        { decision: "allow_similar", label: "允许同类 (npm)", hint: "仅本项目内自动放行 npm 命令", prefix: "npm" },
        { decision: "allow_all", label: "允许所有命令", hint: "本项目内所有命令行自动放行" },
      ],
      diff: null,
      impact: "在项目根目录启动本地开发服务器（端口 5173）",
      createdAt: isoOffset(-12 * 1000),
      expiresAt: isoOffset(4 * MINUTE + 48 * 1000),
      status: "pending",
    },
    {
      id: "apr_019f_patch",
      connectionId: primaryRemoteCid,
      source: isOAuth ? "Gemini Web (OAuth)" : "Remote (Secret URL)",
      action: "apply_patch",
      actionLabel: "局部修改文件（补丁）",
      risk: "normal",
      projectId: "acme-web",
      targets: ["/workspace/acme-web/src/components/SearchBar.tsx"],
      allowOptions: [{ decision: "allow_all", label: "允许全部", hint: "本项目内自动允许写入" }],
      diff: sampleDiff,
      impact: "修改 1 个源码文件（+1 / -1 行），提交搜索前自动去除首尾空白",
      createdAt: isoOffset(-35 * 1000),
      expiresAt: isoOffset(4 * MINUTE + 25 * 1000),
      status: "pending",
    },
    {
      id: "apr_019e_del",
      connectionId: "local-cli",
      source: "Local MCP channel",
      action: "delete_file",
      actionLabel: "删除文件（移入回收站）",
      risk: "high",
      projectId: "acme-web",
      targets: ["/workspace/acme-web/scripts/tmp_debug.ts"],
      allowOptions: [{ decision: "allow_all", label: "允许全部", hint: "本项目内自动允许删除" }],
      diff: null,
      impact: "将 1 个临时调试脚本移入系统回收站（可还原）",
      createdAt: isoOffset(-95 * 1000),
      expiresAt: isoOffset(3 * MINUTE + 25 * 1000),
      status: "pending",
    },
  ];

  const baseActivities = [
    {
      id: "act_106",
      approvalId: null,
      connectionId: "local-cli",
      source: "Local MCP channel",
      projectId: "acme-web",
      action: "read_file",
      actionLabel: "读取文件",
      status: "succeeded",
      createdAt: isoOffset(-1 * MINUTE),
      summary: "通过本机 MCP 通道读取 /workspace/acme-web/package.json",
      log: null,
    },
    {
      id: "act_105",
      approvalId: null,
      connectionId: primaryRemoteCid,
      source: isOAuth ? "Gemini Web (OAuth)" : "Remote (Secret URL)",
      projectId: "acme-web",
      action: "run_task",
      actionLabel: "运行项目预设任务",
      status: "succeeded",
      createdAt: isoOffset(-3 * MINUTE),
      summary: "单元测试（test）运行完成，48/48 项全部通过",
      log: "[10:12:04] npm test -> 48 passed, 0 failed (3.6s)",
    },
    {
      id: "act_104",
      approvalId: null,
      connectionId: primaryRemoteCid,
      source: isOAuth ? "Gemini Web (OAuth)" : "Remote (Secret URL)",
      projectId: "api-service",
      action: "write_file",
      actionLabel: "写入文件",
      status: "denied",
      createdAt: isoOffset(-15 * MINUTE),
      summary: "写入被本机策略直接拦截（当前项目写入策略为禁止）",
      log: null,
    },
    {
      id: "act_103",
      approvalId: null,
      connectionId: "local-cli",
      source: "Local MCP channel",
      projectId: "acme-web",
      action: "search_files",
      actionLabel: "搜索文件与代码",
      status: "succeeded",
      createdAt: isoOffset(-26 * MINUTE),
      summary: "搜索 SearchBar 命中 4 处",
      log: null,
    },
  ];

  const localChannel = {
    enabled: scenarioId !== "offline" && scenarioId !== "host_missing",
    running: scenarioId !== "offline" && scenarioId !== "host_missing",
    port: localPort,
    path: "/mcp/local",
    url: `http://127.0.0.1:${localPort}/mcp/local`,
    connectionId: "local-cli",
    approvalMode: options.localCliApproval || "delegate_cli",
  };

  const desktopMeta = {
    lifecycle: scenarioId === "offline" || scenarioId === "host_missing" ? "stopped" : "running",
    canControlService: options.canControlService ?? true,
    alwaysOnTop: false,
    skillDir: "/tmp/gemini-connect-skill",
    startupError: "",
    configuredLocalPort: options.configuredLocalPort ?? null,
    secretToken,
    hasTunnelToken: proxyMode === "cloudflare_named",
    tunnelToken: proxyMode === "cloudflare_named" ? "cf-token-saved" : "",
    tunnelRunning:
      scenarioId !== "offline" &&
      scenarioId !== "host_missing" &&
      remoteEnabled &&
      (proxyMode === "cloudflare_quick" || proxyMode === "cloudflare_named"),
    pendingLinks: isOAuth ? 1 : 0,
    cliIntegration: {
      server_name: "gemini-connect",
      settings_path: "~/.gemini/settings.json",
      settings_exists: Boolean(options.cliConfigured),
      configured: Boolean(options.cliConfigured),
      in_sync: Boolean(options.cliInSync ?? options.cliConfigured),
      endpoint: localChannel.url,
      configured_endpoint: options.cliConfigured ? localChannel.url : null,
      status: options.cliConfigured ? (options.cliInSync === false ? "out_of_sync" : "synced") : "not_configured",
      reasons: options.cliConfigured ? [] : ["not_configured"],
    },
    autostart: {
      platform: options.platform || (options.autostartSupported === false ? "linux" : "darwin"),
      supported: options.autostartSupported !== false,
      backend:
        options.autostartSupported === false
          ? "unsupported"
          : options.platform === "win32"
            ? "windows_run_key"
            : "launchd",
      installed: Boolean(options.autostartInstalled),
      loaded: Boolean(options.autostartInstalled),
      in_sync: Boolean(options.autostartInstalled),
      status:
        options.autostartSupported === false
          ? "unsupported"
          : options.autostartInstalled
            ? "active"
            : "not_installed",
      message:
        options.autostartSupported === false
          ? "Background autostart is not supported on this platform."
          : "",
    },
    cloudflared: {
      installed: options.cloudflaredInstalled !== false,
      executable: options.cloudflaredInstalled === false ? null : "/opt/homebrew/bin/cloudflared",
      version: options.cloudflaredInstalled === false ? null : "2025.4.0",
      platform: options.platform || "darwin",
      installHint: "brew install cloudflared",
    },
  };

  if (scenarioId === "host_missing") {
    return {
      failTransport: true,
      failCode: "host_not_installed",
      conflictNextSave: false,
      dashboard: null,
      approvals: [],
      activities: [],
      desktopMeta,
    };
  }

  const baseDashMeta = {
    remoteEnabled,
    proxyMode,
    authMode,
    mcpPath,
    mcpEndpoint,
    localChannel,
    webFileCards: options.webFileCards || "auto",
    autoContinue: typeof options.autoContinue === "boolean" ? options.autoContinue : true,
    autoContinueMax:
      Number.isFinite(Number(options.autoContinueMax)) && Number(options.autoContinueMax) >= 1
        ? Math.min(20, Math.trunc(Number(options.autoContinueMax)))
        : 3,
    permissionPresets: clone(DEFAULT_PRESET_METADATA),
    ownerNotes: [],
    activeCalls: clone(options.activeCalls || []),
    lastToolCall: null,
  };

  if (scenarioId === "empty") {
    return {
      failTransport: false,
      conflictNextSave: false,
      dashboard: {
        service: { state: "ready", version: "0.2.0", port: localPort, origin, remoteEnabled, authMode, mcpPath, mcpEndpoint },
        ...baseDashMeta,
        registry: "ready",
        capabilities: { command: true, workspaceAdd: true, workspaceRemove: true, pathReveal: true, fileCards: true },
        projects: [],
        plugins: [],
        enforcement: "active",
        connections: baseConnections,
        policies: [],
        pendingCount: 0,
        mode: "preview",
      },
      approvals: [],
      activities: [],
      desktopMeta,
    };
  }

  if (scenarioId === "single_workspace") {
    return {
      failTransport: false,
      conflictNextSave: false,
      dashboard: {
        service: { state: "ready", version: "0.2.0", port: localPort, origin, remoteEnabled, authMode, mcpPath, mcpEndpoint },
        ...baseDashMeta,
        registry: "ready",
        capabilities: { command: true, workspaceAdd: true, workspaceRemove: true, pathReveal: true, fileCards: true },
        projects: [baseProjects[0]],
        plugins: [],
        enforcement: "active",
        connections: baseConnections,
        policies: [basePolicies[0], basePolicies[2]],
        pendingCount: 0,
        mode: "preview",
      },
      approvals: [],
      activities: baseActivities.slice(0, 2),
      desktopMeta,
    };
  }

  if (scenarioId === "offline") {
    return {
      failTransport: false,
      conflictNextSave: false,
      dashboard: {
        service: { state: "offline", version: "0.2.0", port: localPort },
        ...baseDashMeta,
        mcpEndpoint: "",
        mcpPath: "",
        registry: "unavailable",
        capabilities: {},
        projects: [],
        plugins: [],
        enforcement: "not_installed",
        connections: [],
        policies: [],
        pendingCount: 0,
        mode: "preview",
      },
      approvals: [],
      activities: [],
      desktopMeta,
    };
  }

  if (scenarioId === "denied") {
    return {
      failTransport: false,
      conflictNextSave: false,
      dashboard: {
        service: { state: "ready", version: "0.2.0", port: localPort, origin, remoteEnabled, authMode, mcpPath, mcpEndpoint },
        ...baseDashMeta,
        registry: "ready",
        capabilities: { command: true, workspaceAdd: true, workspaceRemove: true, pathReveal: true, fileCards: true },
        projects: baseProjects,
        plugins: [],
        enforcement: "active",
        connections: baseConnections,
        policies: basePolicies,
        pendingCount: 0,
        mode: "preview",
      },
      approvals: [
        {
          id: "apr_denied_1",
          connectionId: primaryRemoteCid,
          source: isOAuth ? "Gemini Web (OAuth)" : "Remote (Secret URL)",
          action: "git_exec",
          actionLabel: "执行 Git 变更 / 推送",
          risk: "high",
          projectId: "acme-web",
          targets: ["/workspace/acme-web"],
          diff: null,
          impact: "git push origin main — 尝试推送 2 个本地提交（已由用户拒绝，未执行）",
          createdAt: isoOffset(-4 * MINUTE),
          expiresAt: isoOffset(1 * MINUTE),
          status: "denied",
        },
      ],
      activities: [
        {
          id: "act_denied_1",
          approvalId: "apr_denied_1",
          connectionId: primaryRemoteCid,
          source: isOAuth ? "Gemini Web (OAuth)" : "Remote (Secret URL)",
          projectId: "acme-web",
          action: "git_exec",
          actionLabel: "执行 Git 变更 / 推送",
          status: "denied",
          createdAt: isoOffset(-3 * MINUTE),
          summary: "推送请求被用户拒绝，远端与本地均无变动",
          log: "approval apr_denied_1 rejected by local user",
        },
        ...baseActivities,
      ],
      desktopMeta,
    };
  }

  if (scenarioId === "expired") {
    return {
      failTransport: false,
      conflictNextSave: false,
      dashboard: {
        service: { state: "ready", version: "0.2.0", port: localPort, origin, remoteEnabled, authMode, mcpPath, mcpEndpoint },
        ...baseDashMeta,
        registry: "ready",
        capabilities: { command: true, workspaceAdd: true, workspaceRemove: true, pathReveal: true, fileCards: true },
        projects: baseProjects,
        plugins: [],
        enforcement: "active",
        connections: baseConnections,
        policies: basePolicies,
        pendingCount: 0,
        mode: "preview",
      },
      approvals: [
        {
          id: "apr_expired_1",
          connectionId: primaryRemoteCid,
          source: isOAuth ? "Gemini Web (OAuth)" : "Remote (Secret URL)",
          action: "apply_patch",
          actionLabel: "局部修改文件（补丁）",
          risk: "normal",
          projectId: "acme-web",
          targets: ["/workspace/acme-web/src/components/SearchBar.tsx"],
          diff: sampleDiff,
          impact: "等待确认超时，审批已过期，文件未被修改",
          createdAt: isoOffset(-12 * MINUTE),
          expiresAt: isoOffset(-2 * MINUTE),
          status: "expired",
        },
      ],
      activities: baseActivities,
      desktopMeta,
    };
  }

  if (scenarioId === "not_installed") {
    return {
      failTransport: false,
      conflictNextSave: false,
      dashboard: {
        service: { state: "ready", version: "0.2.0", port: localPort, origin, remoteEnabled, authMode, mcpPath, mcpEndpoint },
        ...baseDashMeta,
        registry: "ready",
        capabilities: {},
        projects: baseProjects,
        plugins: [],
        enforcement: "not_installed",
        connections: [baseConnections[0]],
        policies: [],
        pendingCount: 0,
        mode: "preview",
      },
      approvals: [],
      activities: [],
      desktopMeta,
    };
  }

  const showPending = scenarioId !== "local_only" && scenarioId !== "oauth_mode";
  const approvals = showPending ? pendingApprovals : [];
  return {
    failTransport: false,
    conflictNextSave: scenarioId === "conflict",
    dashboard: {
      service: { state: "ready", version: "0.2.0", port: localPort, origin, remoteEnabled, authMode, mcpPath, mcpEndpoint },
      ...baseDashMeta,
      registry: "ready",
      capabilities: { command: true, workspaceAdd: true, workspaceRemove: true, pathReveal: true, fileCards: true },
      projects: baseProjects,
      plugins: installedPlugins,
      enforcement: "active",
      connectors: Array.isArray(options.connectors) ? options.connectors : [],
      connections: baseConnections,
      policies: basePolicies,
      pendingCount: approvals.length,
      mode: "preview",
    },
    approvals,
    activities: baseActivities,
    desktopMeta,
  };
}

export class MockWorkbenchBackend {
  constructor(initialScenario = "pending", options = {}) {
    this.scenarioId = initialScenario;
    this.options = options;
    this.latencyMs = Number.isFinite(options.latencyMs) ? options.latencyMs : 90;
    this.state = buildScenarioState(initialScenario, options);
    this.pendingTimers = [];
    this.secretSeq = 1;
    this.copiedTexts = [];
    this.stoppedCallIds = [];
    this.approvedCodes = [];
    this.savedWizardPayloads = [];
    this.probeHandler = options.probeHandler || null;
  }

  async _delay(ms = this.latencyMs) {
    if (ms > 0) await new Promise((r) => setTimeout(r, ms));
  }

  setScenario(scenarioId) {
    this.clearTimers();
    this.scenarioId = scenarioId;
    this.state = buildScenarioState(scenarioId, this.options);
  }

  clearTimers() {
    for (const t of this.pendingTimers) clearTimeout(t);
    this.pendingTimers = [];
  }

  _checkTransport() {
    if (this.state.failTransport) {
      throw makeErr(
        this.state.failCode || "native_disconnected",
        "未检测到本机 Gemini Connect 通信助手（预览模拟首次未安装状态）"
      );
    }
  }

  _recountPending() {
    if (!this.state.dashboard) return;
    const now = Date.now();
    for (const item of this.state.approvals) {
      if (item.status === "pending" && Date.parse(item.expiresAt) <= now) {
        item.status = "expired";
      }
    }
    this.state.dashboard.pendingCount = this.state.approvals.filter(
      (item) => item.status === "pending"
    ).length;
  }

  _syncRemoteEndpoints() {
    const dash = this.state.dashboard;
    const meta = this.state.desktopMeta;
    if (!dash) return;
    const running = meta.lifecycle === "running" && dash.service?.state === "ready";
    const remoteEnabled = Boolean(dash.remoteEnabled) && dash.proxyMode !== "none";
    const authMode = dash.authMode || "secret-url";
    let origin = dash.service?.origin || "";
    if (!remoteEnabled) {
      origin = "";
    } else if (!origin && dash.proxyMode === "cloudflare_quick") {
      origin = "https://demo-preview.trycloudflare.com";
    }
    const mcpPath =
      running && remoteEnabled
        ? authMode === "oauth"
          ? "/mcp"
          : `/mcp/${meta.secretToken}`
        : "";
    const mcpEndpoint = running && remoteEnabled && origin && mcpPath ? `${origin}${mcpPath}` : "";
    dash.remoteEnabled = remoteEnabled;
    dash.mcpPath = mcpPath;
    dash.mcpEndpoint = mcpEndpoint;
    if (dash.service) {
      dash.service.origin = origin;
      dash.service.remoteEnabled = remoteEnabled;
      dash.service.authMode = authMode;
      dash.service.mcpPath = mcpPath;
      dash.service.mcpEndpoint = mcpEndpoint;
    }
    meta.tunnelRunning = running && remoteEnabled && (dash.proxyMode === "cloudflare_quick" || dash.proxyMode === "cloudflare_named");
  }

  async getDashboard() {
    await this._delay();
    this._checkTransport();
    this._recountPending();
    this._syncRemoteEndpoints();
    if (this.state.dashboard && !Array.isArray(this.state.dashboard.ownerNotes)) {
      this.state.dashboard.ownerNotes = [];
    }
    if (this.state.dashboard?.enforcement === "active") this.state.dashboard.capabilities.localSkills = true;
    return clone(this.state.dashboard);
  }

  async getSkills(projectId, connectionId) {
    const scopes = this.state.skillCatalogs ??= new Map();
    const key = JSON.stringify([projectId, connectionId]);
    if (!scopes.has(key)) {
      const user = "~/.agents/skills";
      const project = this.state.dashboard.projects.find(p => p.id === projectId);
      const source = project.path + "/.agents/skills";
      scopes.set(key, {
        revision: 0, autoMatch: false, stale: [], skipped: 0,
        sources: [{ kind: "user", path: user, available: true }, { kind: "project", path: source, available: true }],
        items: [
          { id: "1", name: "review", description: "Review code and tests", enabled: true,
            source: user, target: user + "/review" },
          { id: "2", name: "docs", description: "Update documentation", manualOnly: true,
            source, linked: true, target: "~/shared/docs", enabled: false },
        ],
      });
    }
    return clone(scopes.get(key));
  }

  async updateSkills(projectId, connectionId, revision, change) {
    const data = await this.getSkills(projectId, connectionId);
    if (data.revision !== revision) throw makeErr("changed", "Rescan Skills");
    if (change.action === "autoMatch") data.autoMatch = change.value;
    else if (change.action === "add") data.sources.push({ kind: "custom", path: change.path, available: true });
    else if (change.action === "remove") data.sources = data.sources.filter(s => s.path !== change.path);
    else data.items.find(i => i.id === change.id).enabled = change.action === "enable";
    data.revision++;
    this.state.skillCatalogs.set(JSON.stringify([projectId, connectionId]), data);
    return clone(data);
  }

  async enabledSkills(projectId, connectionId) {
    const data = await this.getSkills(projectId, connectionId);
    return { skills: data.items.filter(s => s.enabled).map(({ name, description }) => ({ name, description })) };
  }

  async getConnectorUrl(projectId) {
    await this._delay(Math.min(this.latencyMs, 30));
    const connectors = Array.isArray(this.options.connectors) ? this.options.connectors : [];
    const found = connectors.find((item) => item.project === projectId);
    return { projectId, url: found?.url || "" };
  }

  async getDesktopInfo() {
    await this._delay(Math.min(this.latencyMs, 30));
    const dash = this.state.dashboard;
    const meta = this.state.desktopMeta;
    this._syncRemoteEndpoints();
    const running = meta.lifecycle === "running" && dash?.service?.state === "ready";
    const remoteEnabled = Boolean(dash?.remoteEnabled) && dash?.proxyMode !== "none";
    const authMode = dash?.authMode || "secret-url";
    const origin = dash?.service?.origin || "";
    const mcpPath = dash?.mcpPath || "";
    const mcpEndpoint = dash?.mcpEndpoint || "";
    const localPort = dash?.localChannel?.port || dash?.service?.port || 47645;
    const localChannel = {
      enabled: running,
      running,
      port: localPort,
      path: "/mcp/local",
      url: `http://127.0.0.1:${localPort}/mcp/local`,
      connectionId: "local-cli",
      approvalMode: dash?.localChannel?.approvalMode || "delegate_cli",
    };
    const oauthAllowed = remoteEnabled && authMode === "oauth";
    return clone({
      origin,
      mcpPath,
      mcpEndpoint,
      remoteEnabled,
      proxyMode: dash?.proxyMode || "none",
      authMode,
      localChannel,
      remoteChannel: {
        enabled: remoteEnabled,
        running: running && remoteEnabled,
        proxyMode: dash?.proxyMode || "none",
        origin,
        authMode,
        connectionId: remoteEnabled && authMode === "secret-url" ? "remote-secret" : "",
        mcpPath,
        mcpEndpoint,
        hasTunnelToken: Boolean(meta.hasTunnelToken),
        hasSecretToken: Boolean(meta.secretToken),
        tunnelRunning: Boolean(meta.tunnelRunning),
        oauthPairingAllowed: oauthAllowed,
      },
      webFileCards: dash?.webFileCards || "auto",
      autoContinue: typeof dash?.autoContinue === "boolean" ? dash.autoContinue : true,
      autoContinueMax: Number.isFinite(Number(dash?.autoContinueMax)) ? Number(dash.autoContinueMax) : 3,
      config: {
        local_port: meta.configuredLocalPort ?? null,
        remote_enabled: remoteEnabled,
        remote_auth: authMode,
        proxy_mode: dash?.proxyMode || "none",
        origin,
        has_tunnel_token: Boolean(meta.hasTunnelToken),
        web_file_cards: dash?.webFileCards || "auto",
        local_cli_approval: localChannel.approvalMode,
        auto_continue: typeof dash?.autoContinue === "boolean" ? dash.autoContinue : true,
        auto_continue_max: Number.isFinite(Number(dash?.autoContinueMax)) ? Number(dash.autoContinueMax) : 3,
      },
      lifecycle: meta.lifecycle,
      canControlService: meta.canControlService,
      pendingLinks: oauthAllowed ? meta.pendingLinks : 0,
      alwaysOnTop: meta.alwaysOnTop,
      skillDir: meta.skillDir,
      startupError: meta.startupError,
      cliIntegration: meta.cliIntegration,
      autostart: meta.autostart,
      cloudflared: meta.cloudflared,
      permissionPresets: DEFAULT_PRESET_METADATA,
    });
  }

  async startService() {
    await this._delay(Math.min(this.latencyMs, 30));
    this.state.desktopMeta.lifecycle = "running";
    this.state.desktopMeta.startupError = "";
    if (this.state.dashboard?.service) {
      this.state.dashboard.service.state = "ready";
      this.state.dashboard.enforcement = "active";
      if (this.state.dashboard.localChannel) {
        this.state.dashboard.localChannel.enabled = true;
        this.state.dashboard.localChannel.running = true;
      }
    }
    this._syncRemoteEndpoints();
    return { ok: true, lifecycle: "running" };
  }

  async stopService() {
    await this._delay(Math.min(this.latencyMs, 30));
    this.state.desktopMeta.lifecycle = "stopped";
    this.state.desktopMeta.tunnelRunning = false;
    if (this.state.dashboard?.service) {
      this.state.dashboard.service.state = "offline";
      if (this.state.dashboard.localChannel) {
        this.state.dashboard.localChannel.enabled = false;
        this.state.dashboard.localChannel.running = false;
      }
    }
    this._syncRemoteEndpoints();
    return { ok: true, lifecycle: "stopped" };
  }

  async restartService() {
    await this.stopService();
    return this.startService();
  }

  async updateConfig(patch = {}) {
    await this._delay(Math.min(this.latencyMs, 30));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash) throw makeErr("unavailable", "本机权限服务未就绪。");
    if (patch.local_cli_approval) {
      if (!["delegate_cli", "desktop_approval"].includes(patch.local_cli_approval)) {
        throw makeErr("invalid_request", "Invalid local_cli_approval");
      }
      if (!dash.localChannel) {
        dash.localChannel = { enabled: true, running: true, port: 47645, path: "/mcp/local", url: "http://127.0.0.1:47645/mcp/local", connectionId: "local-cli", approvalMode: "delegate_cli" };
      }
      dash.localChannel.approvalMode = patch.local_cli_approval;
    }
    if (patch.web_file_cards) {
      if (!["auto", "on", "off"].includes(patch.web_file_cards)) {
        throw makeErr("invalid_request", "Invalid web_file_cards");
      }
      dash.webFileCards = patch.web_file_cards;
    }
    if (patch.auto_continue !== undefined) {
      if (typeof patch.auto_continue !== "boolean") {
        throw makeErr("invalid_request", "Invalid auto_continue");
      }
      dash.autoContinue = patch.auto_continue;
    }
    if (patch.auto_continue_max !== undefined) {
      const max = patch.auto_continue_max;
      if (typeof max !== "number" || !Number.isInteger(max) || max < 1 || max > 20) {
        throw makeErr("invalid_request", "Invalid auto_continue_max");
      }
      dash.autoContinueMax = max;
    }
    return {
      localCliApproval: dash.localChannel?.approvalMode || "delegate_cli",
      webFileCards: dash.webFileCards || "auto",
      autoContinue: typeof dash.autoContinue === "boolean" ? dash.autoContinue : true,
      autoContinueMax: Number.isFinite(Number(dash.autoContinueMax)) ? Number(dash.autoContinueMax) : 3,
    };
  }

  async setLocalCliApproval(mode) {
    const res = await this.updateConfig({ local_cli_approval: mode });
    return { ok: true, localCliApproval: res.localCliApproval };
  }

  async setWebFileCards(mode) {
    const res = await this.updateConfig({ web_file_cards: mode });
    return { ok: true, webFileCards: res.webFileCards };
  }

  async rotateRemoteSecret(customToken = null) {
    await this._delay(Math.min(this.latencyMs, 30));
    const token = customToken && String(customToken).trim() ? String(customToken).trim() : generateMockSecret(++this.secretSeq);
    this.state.desktopMeta.secretToken = token;
    this._syncRemoteEndpoints();
    return {
      ok: true,
      connectionId: "remote-secret",
      mcpPath: `/mcp/${token}`,
      mcpEndpoint: this.state.dashboard?.mcpEndpoint || "",
      restarted: this.state.desktopMeta.lifecycle === "running",
      message: "已轮换访问密钥，旧链接立即失效，既有工作区权限策略完整保留。",
    };
  }

  async installCliIntegration() {
    await this._delay(Math.min(this.latencyMs, 30));
    const url = this.state.dashboard?.localChannel?.url || "http://127.0.0.1:47645/mcp/local";
    this.state.desktopMeta.cliIntegration = {
      ...this.state.desktopMeta.cliIntegration,
      settings_exists: true,
      configured: true,
      in_sync: true,
      endpoint: url,
      configured_endpoint: url,
      status: "synced",
      reasons: [],
    };
    return { ok: true, action: "installed", ...clone(this.state.desktopMeta.cliIntegration) };
  }

  async uninstallCliIntegration() {
    await this._delay(Math.min(this.latencyMs, 30));
    this.state.desktopMeta.cliIntegration = {
      ...this.state.desktopMeta.cliIntegration,
      configured: false,
      in_sync: false,
      configured_endpoint: null,
      status: "not_configured",
      reasons: ["not_configured"],
    };
    return { ok: true, action: "uninstalled", ...clone(this.state.desktopMeta.cliIntegration) };
  }

  async installAutostart() {
    await this._delay(Math.min(this.latencyMs, 30));
    const auto = this.state.desktopMeta.autostart;
    if (!auto.supported) {
      return { ok: false, error: auto.message || "Unsupported platform", ...clone(auto) };
    }
    auto.installed = true;
    auto.loaded = true;
    auto.in_sync = true;
    auto.status = "active";
    return { ok: true, ...clone(auto) };
  }

  async uninstallAutostart() {
    await this._delay(Math.min(this.latencyMs, 30));
    const auto = this.state.desktopMeta.autostart;
    if (!auto.supported) {
      return { ok: false, error: auto.message || "Unsupported platform", ...clone(auto) };
    }
    auto.installed = false;
    auto.loaded = false;
    auto.in_sync = false;
    auto.status = "not_installed";
    return { ok: true, ...clone(auto) };
  }

  async getProxyWizardState() {
    await this._delay(Math.min(this.latencyMs, 30));
    const dash = this.state.dashboard;
    const meta = this.state.desktopMeta;
    this._syncRemoteEndpoints();
    const port = dash?.localChannel?.port || dash?.service?.port || 47645;
    return clone({
      ok: true,
      effectivePort: port,
      localMcpUrl: `http://127.0.0.1:${port}/mcp/local`,
      remoteEnabled: Boolean(dash?.remoteEnabled),
      remoteAuth: dash?.authMode || "secret-url",
      proxyMode: dash?.proxyMode || "none",
      origin: dash?.service?.origin || "",
      hasTunnelToken: Boolean(meta.hasTunnelToken),
      hasSecretToken: Boolean(meta.secretToken),
      secretToken: meta.secretToken || "",
      mcpPath: dash?.mcpPath || "",
      remoteMcpUrl: dash?.mcpEndpoint || "",
      cloudflared: meta.cloudflared,
      config: {
        local_port: meta.configuredLocalPort ?? null,
        remote_enabled: Boolean(dash?.remoteEnabled),
        remote_auth: dash?.authMode || "secret-url",
        proxy_mode: dash?.proxyMode || "none",
        origin: dash?.service?.origin || "",
        has_tunnel_token: Boolean(meta.hasTunnelToken),
      },
    });
  }

  async renderProxyTemplate(kind, origin, localPort = null) {
    await this._delay(Math.min(this.latencyMs, 20));
    try {
      const port = localPort ?? this.state.dashboard?.localChannel?.port ?? 47645;
      const template = renderReverseProxyTemplate(kind, origin, port);
      return {
        ok: true,
        kind: String(kind).toLowerCase(),
        origin: String(origin).trim().replace(/\/+$/, ""),
        localPort: port,
        template,
      };
    } catch (err) {
      return { ok: false, error: err.message };
    }
  }

  async checkCloudflared() {
    await this._delay(Math.min(this.latencyMs, 20));
    return { ok: true, ...clone(this.state.desktopMeta.cloudflared) };
  }

  async probeProxyOrigin(origin) {
    await this._delay(Math.min(this.latencyMs, 40));
    try {
      const clean = validateHttpsOrigin(origin);
      if (typeof this.probeHandler === "function") {
        return clone(await this.probeHandler(clean));
      }
      if (clean.includes("fail") || clean.includes("bad")) {
        return {
          ok: false,
          status: "bad_gateway",
          url: `${clean}/healthz`,
          httpStatus: 502,
          detail: "HTTP 502 Bad Gateway",
          hint: "反向代理已连通，但未成功转发到本机 127.0.0.1:47645，请检查服务是否已启动。",
          latencyMs: 84,
        };
      }
      return {
        ok: true,
        status: "ok",
        url: `${clean}/healthz`,
        httpStatus: 200,
        detail: "ready",
        hint: "",
        latencyMs: 42,
      };
    } catch (err) {
      return {
        ok: false,
        status: "invalid_origin",
        url: "",
        httpStatus: null,
        detail: err.message,
        hint: err.message,
        error: err.message,
      };
    }
  }

  async saveProxyWizard(payload = {}) {
    await this._delay(Math.min(this.latencyMs, 40));
    const dash = this.state.dashboard;
    const meta = this.state.desktopMeta;
    const proxyMode = payload.proxyMode || payload.proxy_mode || "none";
    const remoteAuth = payload.remoteAuth || payload.remote_auth || "secret-url";
    const rawOrigin = String(payload.origin ?? "").trim();
    const rawTunnelToken = String(payload.tunnelToken ?? payload.tunnel_token ?? "").trim();
    const rawSecret = String(payload.secretToken ?? payload.secret_token ?? "").trim();
    const rotateSecret = Boolean(payload.rotateSecret ?? payload.rotate_secret);
    const hasLocalPort =
      Object.prototype.hasOwnProperty.call(payload, "localPort") ||
      Object.prototype.hasOwnProperty.call(payload, "local_port");
    const rawLocalPort = Object.prototype.hasOwnProperty.call(payload, "localPort")
      ? payload.localPort
      : payload.local_port;
    let localPort = null;
    if (rawLocalPort !== null && rawLocalPort !== undefined && rawLocalPort !== "") {
      const numericPort =
        typeof rawLocalPort === "number" ? rawLocalPort : Number(String(rawLocalPort).trim());
      if (!Number.isInteger(numericPort) || numericPort < 1024 || numericPort > 65535) {
        return { ok: false, error: "本地端口必须是 1024 到 65535 之间的整数。" };
      }
      localPort = numericPort;
    }

    let persistedOrigin = "";
    if (proxyMode === "cloudflare_named") {
      if (!rawTunnelToken && !meta.hasTunnelToken) {
        return { ok: false, error: "固定隧道模式需要填写 Cloudflare Named Tunnel Token。" };
      }
      try {
        persistedOrigin = validateHttpsOrigin(rawOrigin);
      } catch (err) {
        return { ok: false, error: err.message };
      }
      if (rawTunnelToken) {
        meta.tunnelToken = rawTunnelToken;
        meta.hasTunnelToken = true;
      }
    } else if (proxyMode === "self_hosted") {
      try {
        persistedOrigin = validateHttpsOrigin(rawOrigin);
      } catch (err) {
        return { ok: false, error: err.message };
      }
      meta.tunnelToken = "";
      meta.hasTunnelToken = false;
    } else if (proxyMode === "cloudflare_quick") {
      persistedOrigin = "https://demo-preview.trycloudflare.com";
      meta.tunnelToken = "";
      meta.hasTunnelToken = false;
    } else {
      persistedOrigin = "";
      meta.tunnelToken = "";
      meta.hasTunnelToken = false;
    }

    if (rawSecret) {
      if (rawSecret.length < 32) {
        return { ok: false, error: "自定义访问密钥长度至少需要 32 个字符。" };
      }
      meta.secretToken = rawSecret;
    } else if (rotateSecret || !meta.secretToken) {
      meta.secretToken = generateMockSecret(++this.secretSeq);
    }

    const remoteEnabled = proxyMode !== "none";
    if (hasLocalPort) {
      meta.configuredLocalPort = localPort;
    }
    const effectivePort = localPort ?? 47645;
    if (dash) {
      dash.proxyMode = proxyMode;
      dash.remoteEnabled = remoteEnabled;
      dash.authMode = remoteAuth;
      if (dash.service) {
        dash.service.origin = persistedOrigin;
        if (hasLocalPort) dash.service.port = effectivePort;
      }
      if (dash.localChannel && hasLocalPort) {
        dash.localChannel.port = effectivePort;
        dash.localChannel.url = `http://127.0.0.1:${effectivePort}/mcp/local`;
      }
    }
    this._syncRemoteEndpoints();
    this.savedWizardPayloads.push(clone(payload));
    return {
      ok: true,
      saved: true,
      proxyMode,
      remoteEnabled,
      remoteAuth,
      activeOrigin: persistedOrigin,
      mcpPath: dash?.mcpPath || "",
      remoteMcpUrl: dash?.mcpEndpoint || "",
      restarted: meta.lifecycle === "running",
      oauthPairingHint:
        remoteEnabled && remoteAuth === "oauth"
          ? "已启用 OAuth 2.1 高级鉴权。请在客户端发起连接后，回到「接入」页粘贴配对码完成确认。"
          : "",
    };
  }

  async approveLink(rawCode) {
    await this._delay(Math.min(this.latencyMs, 30));
    const dash = this.state.dashboard;
    if (!dash?.remoteEnabled || dash?.authMode !== "oauth") {
      return { ok: false, code: "oauth_disabled", error: "当前未启用 OAuth 2.1 模式。" };
    }
    const clean = String(rawCode ?? "").trim();
    if (!clean || clean.length < 8) {
      return { ok: false, error: "配对码无效或已过期。" };
    }
    this.approvedCodes.push(clean);
    this.state.desktopMeta.pendingLinks = Math.max(0, (this.state.desktopMeta.pendingLinks || 0) - 1);
    return { ok: true, message: "已批准配对！请回到浏览器点击「继续」完成连接。" };
  }

  async copyText(text) {
    this.copiedTexts.push(String(text ?? ""));
    return { ok: true };
  }

  async setAlwaysOnTop(enabled) {
    this.state.desktopMeta.alwaysOnTop = Boolean(enabled);
    return { ok: true, alwaysOnTop: this.state.desktopMeta.alwaysOnTop };
  }

  async openSkillFolder() {
    return { ok: true, path: this.state.desktopMeta.skillDir };
  }

  async pickFolderAndAdd() {
    const nextIdx = (this.state.dashboard?.projects?.length ?? 0) + 1;
    const path = `/workspace/picked-folder-${nextIdx}`;
    const added = await this.addWorkspace(path, `picked-folder-${nextIdx}`, false);
    return { ok: true, projectId: added.id, path: added.path };
  }

  async stopCall(id) {
    await this._delay(Math.min(this.latencyMs, 30));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash) throw makeErr("unavailable", "本机权限服务未就绪。");
    this.stoppedCallIds.push(id);
    const active = dash.activeCalls ?? [];
    const found = active.find((c) => c.id === id);
    dash.activeCalls = active.filter((c) => c.id !== id);
    if (found) {
      this.state.activities.unshift({
        id: `act_stop_${Date.now()}`,
        approvalId: null,
        connectionId: found.connectionId || "local-cli",
        source: found.source || (found.connectionId === "local-cli" ? "Local MCP channel" : "Remote"),
        projectId: found.projectId || "",
        action: found.action || "run_command",
        actionLabel: found.actionLabel || "运行命令行",
        status: "interrupted",
        createdAt: new Date().toISOString(),
        summary: `已强制终止运行中的调用 ${found.id}`,
        log: null,
      });
    }
    return { id, status: "interrupted", stopped: true };
  }

  async applyPermissionPreset(projectId, connectionId, preset, revision) {
    await this._delay(Math.min(this.latencyMs, 40));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.enforcement !== "active") {
      throw makeErr("not_installed", "后端尚未接入权限拦截，当前仅支持界面预览");
    }
    const project = dash.projects.find((p) => p.id === projectId);
    if (!project) throw makeErr("invalid_policy", `未找到工作区：${projectId}`);
    const list = dash.policies;
    const idx = list.findIndex((p) => p.projectId === projectId && p.policy.connectionId === connectionId);
    const currentRev = idx >= 0 ? list[idx].revision : 0;
    if (revision !== currentRev) {
      throw makeErr("revision_conflict", `版本不匹配（当前最新为 v${currentRev}，提交为 v${revision}）`);
    }
    const pluginKeys = (dash.plugins ?? []).map((p) => p.permissionKey).filter(Boolean);
    const expanded = expandPreset(preset, connectionId, project.tasks ?? [], pluginKeys, Boolean(dash.capabilities?.command));
    const nextRevision = currentRev + 1;
    const entry = { projectId, revision: nextRevision, preset, policy: expanded };
    if (idx >= 0) list[idx] = entry;
    else list.push(entry);
    this.state.activities.unshift({
      id: `act_preset_${Date.now()}`,
      approvalId: null,
      connectionId,
      source: connectionId === "local-cli" ? "Local MCP channel" : "Remote (Secret URL)",
      projectId,
      action: "policy.save",
      actionLabel: "保存权限配置",
      status: "succeeded",
      createdAt: new Date().toISOString(),
      summary: `已为「${projectId}」应用预设「${preset}」（版本 v${nextRevision}）`,
      log: JSON.stringify(expanded, null, 2),
    });
    return clone(entry);
  }

  async sendHeartbeat() {
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.service?.state !== "ready") {
      throw makeErr("unavailable", "本机权限服务未就绪。");
    }
    return {
      active: true,
      ttlSeconds: 60.0,
      webFileCards: dash.webFileCards || "auto",
    };
  }

  async resolveFileCard(fileRef) {
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.service?.state !== "ready") {
      throw makeErr("unavailable", "本机权限服务未就绪。");
    }
    if (!/^gbf_[0-9a-f]{32}$/.test(String(fileRef ?? ""))) {
      throw makeErr("not_found", "未找到对应的文件卡片引用。");
    }
    const base = dash.projects?.[0]?.path || "/workspace/acme-web";
    return {
      path: `${base.replace(/[\\/]+$/, "")}/README.md`,
      kind: "file",
    };
  }

  async revealFileCard(fileRef) {
    const resolved = await this.resolveFileCard(fileRef);
    return { ...resolved, revealed: true };
  }

  async enqueueNote(text, mode = "note", cid = "*") {
    await this._delay(Math.min(this.latencyMs, 50));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.service?.state !== "ready") {
      throw makeErr("unavailable", "本机权限服务未就绪。");
    }
    const cleanText = String(text ?? "");
    const cleanCid = String(cid ?? "*").trim();
    if (!cleanText.trim() || !cleanCid) {
      throw makeErr("invalid_request", "Expected non-empty note text and connection ID.");
    }
    if (mode !== "note" && mode !== "steer") {
      throw makeErr("invalid_request", "Unknown owner note mode.");
    }
    if (!Array.isArray(dash.ownerNotes)) dash.ownerNotes = [];
    const note = {
      id: `note_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
      cid: cleanCid,
      text: cleanText,
      mode,
      status: "queued",
      createdAt: new Date().toISOString(),
      deliveredAt: null,
      deliveredTool: null,
    };
    dash.ownerNotes.unshift(note);
    dash.ownerNotes = dash.ownerNotes.slice(0, 10);
    return { note: clone(note) };
  }

  async cancelNote(id) {
    await this._delay(Math.min(this.latencyMs, 50));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.service?.state !== "ready") {
      throw makeErr("unavailable", "本机权限服务未就绪。");
    }
    if (!Array.isArray(dash.ownerNotes)) dash.ownerNotes = [];
    const found = dash.ownerNotes.find((n) => n.id === id && n.status === "queued");
    if (!found) return { note: null };
    found.status = "cancelled";
    return { note: clone(found) };
  }

  async saveProjectPolicy(projectId, policy, revision) {
    await this._delay(Math.min(this.latencyMs, 80));
    this._checkTransport();
    if (this.state.dashboard.enforcement !== "active") {
      throw makeErr("not_installed", "后端尚未接入权限拦截，当前仅支持界面预览");
    }
    const list = this.state.dashboard.policies;
    const idx = list.findIndex(
      (p) => p.projectId === projectId && p.policy.connectionId === policy.connectionId
    );
    const currentRev = idx >= 0 ? list[idx].revision : 0;

    if (this.state.conflictNextSave) {
      this.state.conflictNextSave = false;
      if (idx >= 0) list[idx].revision = currentRev + 1;
      throw makeErr("revision_conflict", "权限配置已被其他窗口更新，请刷新最新配置后再保存");
    }

    if (revision !== currentRev) {
      throw makeErr("revision_conflict", `版本不匹配（当前最新为 v${currentRev}，提交为 v${revision}）`);
    }

    const project = this.state.dashboard.projects.find((p) => p.id === projectId);
    const pluginKeys = (this.state.dashboard.plugins ?? []).map((p) => p.permissionKey).filter(Boolean);
    const preset = inferPreset(policy, project?.tasks ?? [], pluginKeys, Boolean(this.state.dashboard.capabilities?.command));
    const nextRevision = currentRev + 1;
    const entry = { projectId, revision: nextRevision, preset, policy: clone(policy) };
    if (idx >= 0) list[idx] = entry;
    else list.push(entry);

    this.state.activities.unshift({
      id: `act_pol_${Date.now()}`,
      approvalId: null,
      connectionId: policy.connectionId,
      source: policy.connectionId === "local-cli" ? "Local MCP channel" : "Remote (Secret URL)",
      projectId,
      action: "policy.save",
      actionLabel: "保存权限配置",
      status: "succeeded",
      createdAt: new Date().toISOString(),
      summary: `已更新项目「${projectId}」权限规则（版本 v${nextRevision}）`,
      log: JSON.stringify(policy, null, 2),
    });

    return clone(entry);
  }

  async listApprovals() {
    await this._delay(Math.min(this.latencyMs, 50));
    this._checkTransport();
    this._recountPending();
    return { items: clone(this.state.approvals) };
  }

  async decideApproval(id, decision) {
    await this._delay(Math.min(this.latencyMs, 60));
    this._checkTransport();
    this._recountPending();
    const item = this.state.approvals.find((x) => x.id === id);
    if (!item) throw makeErr("not_found", "未找到该审批请求");
    if (item.status !== "pending") {
      throw makeErr("already_decided", `该请求状态已是「${item.status}」，无法重复操作`);
    }

    if (decision === "deny") {
      item.status = "denied";
      this._recountPending();
      this.state.activities.unshift({
        id: `act_dec_${Date.now()}`,
        approvalId: item.id,
        connectionId: item.connectionId,
        source: item.source,
        projectId: item.projectId,
        action: item.action,
        actionLabel: item.actionLabel,
        status: "denied",
        createdAt: new Date().toISOString(),
        summary: `已拒绝 ${item.targets.join(", ")} 的操作请求，未做改动`,
        log: `decision=deny, approvalId=${item.id}`,
      });
      return clone(item);
    }

    if (decision === "cancel") {
      item.status = "cancelled";
      this._recountPending();
      return clone(item);
    }

    if (decision === "allow_once" || decision === "allow_similar" || decision === "allow_all") {
      if (decision === "allow_similar" || decision === "allow_all") {
        const permKeyMap = {
          read_file: ["read"],
          read_image: ["read"],
          read_lines: ["read"],
          read_project_files: ["read"],
          search_files: ["read"],
          write_file: ["write"],
          apply_patch: ["write"],
          create_directory: ["write"],
          move_file: ["write", "delete"],
          delete_file: ["delete"],
          git_exec: ["push"],
          run_command: ["command"],
          shutdown_pc: ["power"],
          suspend_pc: ["power"],
        };
        const keys = permKeyMap[item.action] ?? ["write"];
        const list = this.state.dashboard.policies;
        const entry = list.find(
          (p) => p.projectId === item.projectId && p.policy.connectionId === item.connectionId
        );
        if (entry) {
          if (decision === "allow_similar" && item.action === "run_command") {
            const opt = (item.allowOptions ?? []).find((o) => o.decision === "allow_similar");
            const prefix = opt?.prefix || String(item.command || "").trim().split(/\s+/)[0];
            if (prefix) {
              const cur = Array.isArray(entry.policy.commandAllowPrefixes) ? entry.policy.commandAllowPrefixes : [];
              if (!cur.includes(prefix)) entry.policy.commandAllowPrefixes = [...cur, prefix];
              entry.revision += 1;
              entry.preset = "custom";
            }
          } else {
            for (const k of keys) entry.policy[k] = "allow";
            entry.revision += 1;
            entry.preset = "custom";
          }
        }
      }

      item.status = "running";
      this._recountPending();
      const timer = setTimeout(() => {
        if (item.status === "running") {
          item.status = "succeeded";
          const modeLabel =
            decision === "allow_all"
              ? "已按允许全部放行执行"
              : decision === "allow_similar"
                ? "已按允许同类放行执行"
                : "已按单次放行执行";
          this.state.activities.unshift({
            id: `act_exec_${Date.now()}`,
            approvalId: item.id,
            connectionId: item.connectionId,
            source: item.source,
            projectId: item.projectId,
            action: item.action,
            actionLabel: item.actionLabel,
            status: "succeeded",
            createdAt: new Date().toISOString(),
            summary: `${modeLabel}：${item.command || item.targets.join(", ")}`,
            log: `approvalId=${item.id}\ndecision=${decision}\nresult=applied cleanly`,
          });
        }
      }, this.latencyMs > 0 ? 1400 : 10);
      this.pendingTimers.push(timer);
      return clone(item);
    }

    throw makeErr("invalid_decision", `不支持的审批决定：${decision}`);
  }

  async listActivity(cursor = null) {
    await this._delay(Math.min(this.latencyMs, 50));
    this._checkTransport();
    const pageSize = 5;
    const offset = cursor ? Math.max(0, Number.parseInt(cursor, 10) || 0) : 0;
    const slice = this.state.activities.slice(offset, offset + pageSize);
    const nextOffset = offset + slice.length;
    const nextCursor = nextOffset < this.state.activities.length ? String(nextOffset) : null;
    return { items: clone(slice), nextCursor };
  }

  async addWorkspace(rawPath, rawName = "", makeDefault = false) {
    await this._delay(Math.min(this.latencyMs, 50));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.service?.state !== "ready") {
      throw makeErr("unavailable", "本机权限服务未就绪。");
    }
    const normalizedPath = String(rawPath ?? "").trim().replace(/[\\/]+$/, "") || String(rawPath ?? "").trim();
    const isAbsolute = /^(\/|[a-zA-Z]:[\\/])/.test(normalizedPath);
    if (!normalizedPath || !isAbsolute) {
      throw makeErr("invalid_path", "请提供本机已有目录的绝对路径（如 /workspace/my-app 或 D:\\projects\\my-app）。");
    }
    const existingByPath = dash.projects.find((p) => p.path === normalizedPath);
    if (existingByPath) {
      if (makeDefault) {
        for (const p of dash.projects) p.isDefault = p.id === existingByPath.id;
      }
      return clone(existingByPath);
    }
    let id = String(rawName ?? "").trim();
    if (!id) {
      const parts = normalizedPath.split(/[\\/]/).filter(Boolean);
      id = parts[parts.length - 1] || "workspace";
    }
    if (!/^[a-zA-Z0-9._-]{1,64}$/.test(id)) {
      throw makeErr("invalid_name", "工作区名称仅支持 1-64 位字母、数字、点、横线或下划线。");
    }
    if (dash.projects.some((p) => p.id === id)) {
      throw makeErr("project_conflict", `工作区名称「${id}」已被其他目录占用，请更换名称。`);
    }
    const shouldDefault = Boolean(makeDefault) || dash.projects.length === 0;
    if (shouldDefault) {
      for (const p of dash.projects) p.isDefault = false;
    }
    const created = {
      id,
      path: normalizedPath,
      tasks: [],
      isDefault: shouldDefault,
    };
    dash.projects.push(created);
    this.state.activities.unshift({
      id: `act_ws_${Date.now()}`,
      approvalId: null,
      connectionId: dash.connections?.[0]?.id ?? "",
      source: "Gemini Connect",
      projectId: id,
      action: "projects.add",
      actionLabel: "添加工作区",
      status: "succeeded",
      createdAt: new Date().toISOString(),
      summary: `已登记工作区「${id}」（${normalizedPath}），默认不自动授予新权限`,
      log: `path=${normalizedPath}\nisDefault=${shouldDefault}`,
    });
    return clone(created);
  }

  async removeWorkspace(rawProjectId) {
    await this._delay(Math.min(this.latencyMs, 50));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.service?.state !== "ready") {
      throw makeErr("unavailable", "本机权限服务未就绪。");
    }
    const id = String(rawProjectId ?? "").trim();
    if (!id) {
      throw makeErr("invalid_project", "请指定要移除的工作区名称。");
    }
    const idx = dash.projects.findIndex((p) => p.id === id);
    if (idx < 0) {
      throw makeErr("unknown_project", `未找到工作区：${id}`);
    }
    const [removed] = dash.projects.splice(idx, 1);
    if (removed.isDefault && dash.projects.length > 0) {
      dash.projects[0].isDefault = true;
    }
    dash.policies = (dash.policies ?? []).filter((entry) => entry.projectId !== id);
    for (const item of this.state.approvals ?? []) {
      if (item.projectId === id && (item.status === "pending" || item.status === "approved")) {
        item.status = "stale";
      }
    }
    this._recountPending();
    this.state.activities.unshift({
      id: `act_ws_rm_${Date.now()}`,
      approvalId: null,
      connectionId: dash.connections?.[0]?.id ?? "",
      source: "Gemini Connect",
      projectId: id,
      action: "projects.remove",
      actionLabel: "移除工作区",
      status: "succeeded",
      createdAt: new Date().toISOString(),
      summary: `已从列表移除工作区「${id}」（仅移除登记，本地目录未删除）`,
      log: `path=${removed.path}\nisDefault=${removed.isDefault}`,
    });
    return {
      removedId: id,
      defaultProjectId: dash.projects.find((p) => p.isDefault)?.id ?? dash.projects[0]?.id ?? null,
      projectsCount: dash.projects.length,
    };
  }

  async setDefaultWorkspace(projectId) {
    await this._delay(Math.min(this.latencyMs, 60));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.service?.state !== "ready") {
      throw makeErr("unavailable", "本机权限服务未就绪。");
    }
    const id = String(projectId ?? "").trim();
    if (!id) {
      throw makeErr("invalid_project", "请指定要切换的工作区名称。");
    }
    const target = dash.projects.find((p) => p.id === id);
    if (!target) {
      throw makeErr("not_found", `未找到工作区：${id}`);
    }
    for (const p of dash.projects) {
      p.isDefault = p.id === id;
    }
    this.state.activities.unshift({
      id: `act_ws_def_${Date.now()}`,
      approvalId: null,
      connectionId: dash.connections?.[0]?.id ?? "",
      source: "Gemini Connect",
      projectId: id,
      action: "projects.setDefault",
      actionLabel: "切换当前工作目录",
      status: "succeeded",
      createdAt: new Date().toISOString(),
      summary: `已将当前工作目录切换为「${id}」`,
      log: `path=${target.path}\nisDefault=true`,
    });
    return {
      id: target.id,
      projectId: target.id,
      path: target.path,
      tasks: Array.isArray(target.tasks) ? [...target.tasks] : [],
      isDefault: true,
      defaultProjectId: target.id,
    };
  }

  async revealPath(rawPath, projectId = null) {
    await this._delay(Math.min(this.latencyMs, 40));
    this._checkTransport();
    const dash = this.state.dashboard;
    if (!dash || dash.service?.state !== "ready") {
      throw makeErr("unavailable", "本机权限服务未就绪。");
    }
    const text = String(rawPath ?? "").trim();
    if (!text) {
      throw makeErr("invalid_path", "路径无效。");
    }
    const project =
      dash.projects.find((p) => p.id === projectId) ||
      dash.projects.find((p) => p.isDefault) ||
      dash.projects[0];
    const resolved = /^(\/|[a-zA-Z]:[\\/])/.test(text)
      ? text
      : project
        ? `${project.path.replace(/[\\/]+$/, "")}/${text.replace(/^\.[\\/]/, "")}`
        : "";
    if (!resolved) {
      throw makeErr("outside_workspace", "当前没有已登记工作区可用于解析相对路径。");
    }
    if (resolved.includes("missing")) {
      throw makeErr("not_found", `未找到目标路径：${resolved}`);
    }
    return {
      path: resolved,
      kind: /\.[a-zA-Z0-9]{1,10}$/.test(resolved) ? "file" : "directory",
      revealed: true,
    };
  }
}
