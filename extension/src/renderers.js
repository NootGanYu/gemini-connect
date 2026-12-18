// 纯 DOM 安全渲染函数（全部使用 textContent / createElement，杜绝 diff 与日志注入风险）
// 共享控制台视图、图形化代理配置向导与辅助函数

import { getLang, t } from "./i18n.js";

const PRESET_RULES = Object.freeze({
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

export function inferPermissionPreset(rawPolicy, project = null, installedPlugins = [], commandsEnabled = true) {
  let policy = rawPolicy;
  if (typeof policy === "string" && policy) {
    try {
      policy = JSON.parse(policy);
    } catch {
      policy = null;
    }
  }
  if (!policy || typeof policy !== "object") return "custom";
  const taskNames = new Set([...(project?.tasks ?? []), ...Object.keys(policy.tasks ?? {})]);
  const pluginKeys = new Set([
    ...(Array.isArray(installedPlugins) ? installedPlugins.map((pl) => pl?.permissionKey).filter(Boolean) : []),
    ...Object.keys(policy.plugins ?? {}),
  ]);
  const checkCmd = commandsEnabled || Object.prototype.hasOwnProperty.call(policy, "command");
  const hasPrefixes = Array.isArray(policy.commandAllowPrefixes) && policy.commandAllowPrefixes.length > 0;

  for (const presetId of ["readonly", "standard", "full_trust"]) {
    const spec = PRESET_RULES[presetId];
    if (
      policy.read !== spec.read ||
      policy.write !== spec.write ||
      policy.delete !== spec.delete ||
      policy.push !== spec.push ||
      policy.power !== spec.power
    ) {
      continue;
    }
    if (checkCmd) {
      const cmdMode = policy.command ?? "ask";
      if (cmdMode !== spec.command) continue;
      if (spec.command !== "allow" && hasPrefixes) continue;
    }
    let ok = true;
    for (const name of taskNames) {
      if ((policy.tasks?.[name] ?? "deny") !== spec.tasks) {
        ok = false;
        break;
      }
    }
    if (!ok) continue;
    for (const key of pluginKeys) {
      if ((policy.plugins?.[key] ?? "deny") !== spec.plugins) {
        ok = false;
        break;
      }
    }
    if (ok) return presetId;
  }
  return "custom";
}

export function describePolicySummary(rawPolicy, project, installedPlugins = []) {
  let policy = rawPolicy;
  if (typeof policy === "string" && policy) {
    try {
      policy = JSON.parse(policy);
    } catch {
      policy = null;
    }
  }
  if (!policy || typeof policy !== "object") {
    return { mode: "custom", label: t("policy.custom"), barLabel: t("policy.custom"), detail: "", elevated: false, autoAllows: [] };
  }

  const taskNames = project?.tasks ?? [];
  const pluginsList = Array.isArray(installedPlugins) ? installedPlugins : [];
  const pluginKeys = pluginsList.map((pl) => pl?.permissionKey).filter(Boolean);
  const pluginLabels = new Map(
    pluginsList.filter((pl) => pl?.permissionKey).map((pl) => [pl.permissionKey, pl.name || pl.label || pl.permissionKey])
  );

  const taskVal = (name) => policy.tasks?.[name] ?? "deny";
  const pluginVal = (k) => policy.plugins?.[k] ?? "deny";
  const hasCommand = Object.prototype.hasOwnProperty.call(policy, "command");
  const cmdVal = hasCommand ? policy.command : null;
  const cmdPrefixes =
    hasCommand && Array.isArray(policy.commandAllowPrefixes)
      ? policy.commandAllowPrefixes.filter((p) => typeof p === "string" && p.trim())
      : [];

  const allTasksAllow = taskNames.every((name) => taskVal(name) === "allow");
  const allPluginsAllow = pluginKeys.every((k) => pluginVal(k) === "allow");

  if (
    policy.read === "allow" &&
    policy.write === "allow" &&
    policy.delete === "allow" &&
    policy.push === "allow" &&
    policy.power === "allow" &&
    (!hasCommand || cmdVal === "allow") &&
    allTasksAllow &&
    allPluginsAllow
  ) {
    return {
      mode: "auto",
      label: t("policy.fullAuto"),
      barLabel: t("policy.fullAuto"),
      detail: t("policy.fullAutoDetail"),
      elevated: true,
      autoAllows: [t("policy.fullAutoItem")],
    };
  }

  const noExtraAllows =
    policy.delete !== "allow" &&
    policy.push !== "allow" &&
    policy.power !== "allow" &&
    (!hasCommand || (cmdVal !== "allow" && cmdPrefixes.length === 0)) &&
    taskNames.every((tName) => taskVal(tName) !== "allow") &&
    pluginKeys.every((k) => pluginVal(k) !== "allow");

  if (policy.read === "allow" && policy.write === "ask" && noExtraAllows) {
    return {
      mode: "approve",
      label: t("policy.approve"),
      barLabel: t("policy.approve"),
      detail: t("policy.approveDetail"),
      elevated: false,
      autoAllows: [],
    };
  }

  const autoAllows = [];
  let hasHighRiskAllow = false;
  if (policy.write === "allow") autoAllows.push(t("policy.item.write"));
  if (hasCommand && cmdVal === "allow") {
    autoAllows.push(t("policy.item.command"));
    hasHighRiskAllow = true;
  } else if (hasCommand && cmdVal === "ask" && cmdPrefixes.length > 0) {
    autoAllows.push(
      cmdPrefixes.length === 1
        ? t("policy.item.cmdOne", { prefix: cmdPrefixes[0] })
        : t("policy.item.cmdMany", { prefix: cmdPrefixes[0], count: cmdPrefixes.length })
    );
  }
  if (policy.delete === "allow") {
    autoAllows.push(t("policy.item.delete"));
    hasHighRiskAllow = true;
  }
  if (policy.push === "allow") {
    autoAllows.push(t("policy.item.push"));
    hasHighRiskAllow = true;
  }
  if (policy.power === "allow") {
    autoAllows.push(t("policy.item.power"));
    hasHighRiskAllow = true;
  }
  for (const tName of taskNames) {
    if (taskVal(tName) === "allow") autoAllows.push(t("policy.item.task", { name: tName }));
  }
  for (const k of pluginKeys) {
    if (pluginVal(k) === "allow") autoAllows.push(pluginLabels.get(k) || k);
  }

  const sep = t("policy.sep");
  let shortHint = "";
  let detail = "";
  let fullLabel = "";
  if (autoAllows.length > 0) {
    const head = autoAllows.slice(0, 2).join(sep);
    const suffix = autoAllows.length > 2 ? t("policy.customAutoMore", { count: autoAllows.length }) : "";
    fullLabel = t("policy.customAutoLabel", { items: `${head}${suffix}` });
    detail = t("policy.customAutoDetail", { items: autoAllows.join(sep) });
  } else if (policy.read === "ask") {
    shortHint = t("policy.readAsk");
    detail = t("policy.readAskDetail");
  } else if (policy.read === "deny" && policy.write === "deny") {
    shortHint = t("policy.allDenied");
    detail = t("policy.allDeniedDetail");
  } else if (policy.read === "deny") {
    shortHint = t("policy.readDenied");
    detail = t("policy.readDeniedDetail");
  } else if (policy.write === "deny") {
    shortHint = t("policy.readOnly");
    detail = t("policy.readOnlyDetail");
  }

  if (!fullLabel) {
    fullLabel = shortHint ? t("policy.customWithHint", { hint: shortHint }) : t("policy.custom");
  }
  return {
    mode: "custom",
    label: fullLabel,
    barLabel: fullLabel,
    detail,
    elevated: hasHighRiskAllow,
    autoAllows,
  };
}

export function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "disabled" || k === "hidden" || k === "open" || k === "checked") {
      node[k] = Boolean(v);
      continue;
    }
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = String(v);
    else if (k.startsWith("data-")) node.setAttribute(k, String(v));
    else if (k === "value") {
      node.value = String(v);
      node.setAttribute("value", String(v));
    } else node.setAttribute(k, String(v));
  }
  const list = Array.isArray(children) ? children : [children];
  for (const child of list) {
    if (child === undefined || child === null || child === false) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

const CORE_ACTION_LABELS = {
  read: "读取文件",
  write: "修改文件",
  delete: "删除文件",
  push: "Git 推送",
  power: "电源控制",
  command: "运行命令行",
  "policy.save": "保存权限配置",

  file_access_scope: "查看项目工作区概览",
  list_directory: "浏览目录",
  read_file: "读取文件",
  read_image: "查看项目图片",
  read_lines: "按行读取代码",
  read_project_files: "批量读取项目文件",
  search_files: "搜索文件与代码",
  write_file: "写入文件",
  write_project_files: "批量写入项目文件",
  apply_patch: "局部修改文件（补丁）",
  patch_project_files: "批量修改项目文件（补丁）",
  create_directory: "新建目录",
  move_file: "移动 / 重命名文件",
  delete_file: "删除文件（移入回收站）",
  create_upload_url: "创建上传链接",
  create_download_url: "创建下载链接",
  create_download_urls: "批量创建下载链接",
  git_read: "查询 Git 状态 / 历史",
  git_exec: "执行 Git 变更 / 推送",
  run_task: "运行项目预设任务",
  task_status: "查看任务日志与状态",
  cancel_task: "取消运行中的任务",
  run_command: "运行命令行",
  command_status: "查看命令日志与状态",
  stop_command: "停止运行中的命令",
  shutdown_pc: "关机（影响整台电脑）",
  suspend_pc: "待机 / 睡眠（影响整台电脑）",
  power_status: "查询电源倒计时状态",
  cancel_power_request: "取消电源操作请求",
  list_windows: "列出 Windows 窗口",
  window_screenshot: "截取 Windows 窗口",
  approval_status: "查询审批进度",
  cancel_approval: "取消待审批请求",
};

const KNOWN_PLUGIN_ACTION_LABELS = {
  web_screenshot: "本机网页截图检查",
  web_open: "打开本机网页预览会话",
  web_interact: "本机网页交互与截图",
  web_close: "关闭本机网页预览会话",
  run_godot: "启动 Godot 游戏窗口",
  get_godot_logs: "查看 Godot 运行日志",
  stop_godot: "关闭 Godot 游戏窗口",
  capture_screenshot: "截取游戏画面",
  godot_input: "发送游戏按键操作",
  run_godot_sequence: "执行游戏按键并截图",
  godot_runtime: "读取 Godot 运行时诊断",
  capture_clip: "录制游戏短动图与连拍",
};

const HIGH_RISK_CORE = new Set([
  "delete",
  "delete_file",
  "push",
  "git_exec",
  "power",
  "shutdown_pc",
  "suspend_pc",
]);

export function formatAction(action, actionLabel = "") {
  if (actionLabel) return String(actionLabel);
  if (!action) return t("action.unknown");
  const key = `action.${action}`;
  const localized = t(key);
  if (localized !== key) return localized;
  if (CORE_ACTION_LABELS[action]) return CORE_ACTION_LABELS[action];
  if (KNOWN_PLUGIN_ACTION_LABELS[action]) return KNOWN_PLUGIN_ACTION_LABELS[action];
  if (action.startsWith("task:")) return t("action.taskPrefix", { name: action.slice(5) });
  if (action.startsWith("plugin:")) return t("action.pluginPrefix", { name: action.slice(7) });
  return action;
}

export function isHighRiskItem(item) {
  if (!item) return false;
  if (item.risk === "high") return true;
  return HIGH_RISK_CORE.has(item.action);
}

const APPROVAL_STATUS_TONES = {
  pending: "ask",
  approved: "allow",
  running: "running",
  succeeded: "allow",
  failed: "deny",
  denied: "deny",
  cancelled: "neutral",
  expired: "neutral",
  stale: "neutral",
};

function getApprovalStatusMeta(status) {
  const tone = APPROVAL_STATUS_TONES[status];
  if (!tone) return { label: status, tone: "neutral" };
  return { label: t(`approvalState.${status}`), tone };
}

const ACTIVITY_STATUS_TONES = {
  pending: "ask",
  approved: "allow",
  running: "running",
  succeeded: "allow",
  failed: "deny",
  denied: "deny",
  cancelled: "neutral",
  interrupted: "neutral",
  expired: "neutral",
  stale: "neutral",
};

function getActivityStatusMeta(status) {
  const tone = ACTIVITY_STATUS_TONES[status];
  if (!tone) return { label: status || t("activityState.unknown"), tone: "neutral" };
  return { label: t(`activityState.${status}`), tone };
}

function getNoteStatusMeta(status) {
  const tones = { queued: "ask", delivered: "allow", cancelled: "neutral", expired: "neutral" };
  const tone = tones[status];
  if (!tone) return { label: status, tone: "neutral" };
  return { label: t(`noteState.${status}`), tone };
}

function getTriOptions() {
  return [
    { value: "allow", label: t("mode.allow") },
    { value: "ask", label: t("mode.ask") },
    { value: "deny", label: t("mode.deny") },
  ];
}

export function isWindowsPlatform(nav = globalThis.navigator) {
  const plat = String(nav?.userAgentData?.platform || nav?.platform || nav?.userAgent || "");
  return /\bwin(?:dows|32|64)?\b/i.test(plat);
}

export function isMacPlatform(nav = globalThis.navigator) {
  const plat = String(nav?.userAgentData?.platform || nav?.platform || nav?.userAgent || "");
  return /\bmac(?:intosh|intel|os)?\b/i.test(plat);
}

export function formatInstallCommand({ isWindows = isWindowsPlatform(), extId = "" } = {}) {
  if (isWindows) {
    return extId
      ? `pwsh -ExecutionPolicy Bypass -File scripts\\install.ps1 -ChromeId ${extId}`
      : "pwsh -ExecutionPolicy Bypass -File scripts\\install.ps1";
  }
  return extId ? `bash scripts/install.sh --chrome-id ${extId}` : "bash scripts/install.sh";
}

export function sampleProjectPath(isWindows = isWindowsPlatform()) {
  return isWindows ? "D:\\path\\to\\project" : "/path/to/project";
}

export function formatTime(iso) {
  if (!iso) return t("time.unknown");
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return String(iso);
  return new Intl.DateTimeFormat(getLang(), {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(new Date(ts));
}

export function formatRemaining(expiresAt) {
  const ts = Date.parse(expiresAt);
  if (!Number.isFinite(ts)) return "";
  const diffSec = Math.ceil((ts - Date.now()) / 1000);
  if (diffSec <= 0) return t("time.expiredWaiting");
  if (diffSec < 60) return t("time.remainingSec", { sec: diffSec });
  const m = Math.floor(diffSec / 60);
  const s = diffSec % 60;
  return t("time.remainingMinSec", { min: m, sec: String(s).padStart(2, "0") });
}

function isLocalChannelId(connectionId) {
  return connectionId === "local-cli";
}

// Local approval is configured explicitly in the console. Never offer a local
// identity to the Gemini Web overlay or to the remote identity picker.
export function localPolicyConnection(dash) {
  const channel = dash?.localChannel;
  if (channel?.approvalMode !== "desktop_approval" || channel.enabled === false ||
      (channel.connectionId && !isLocalChannelId(channel.connectionId))) return null;
  return dash.connections?.find(c => isLocalChannelId(c.id)) ?? null;
}

export function workspaceConnections(dash, projectId) {
  const scopedId = `remote-secret:${projectId}`;
  const connections = dash.connections ?? [];
  if (dash.authMode !== "oauth") {
    const available = [scopedId, "remote-secret"]
      .filter((id) => dash.secretConnectionIds?.includes(id) ??
        (id === scopedId || dash.sharedSecretAvailable !== false))
      .map((id) => connections.find((c) => c.id === id))
      .filter(Boolean);
    if (available.length || dash.secretConnectionIds || connections.some((c) => c.id === "remote-secret")) {
      return available;
    }
  }
  return connections.filter((c) => c.id && !isLocalChannelId(c.id) &&
    c.id !== "remote-secret" && !c.id.startsWith("remote-secret:"));
}

export function pendingProjectConnector(dash, projectId, choices) {
  return choices.length === 1 && choices[0].id === "remote-secret" &&
    (dash.secretConnectionIds?.includes(`remote-secret:${projectId}`) ||
      dash.connectors?.some((c) => c.project === projectId));
}

function formatConnectionDisplay(conn) {
  if (!conn) return "";
  if (conn.id === "local-cli") return t("workspaces.connLocalLabel");
  if (conn.id === "remote-secret") return t("workspaces.connRemoteSecretLabel");
  return conn.label || conn.id;
}

function renderSourceBadge(connectionId) {
  const cid = typeof connectionId === "string" ? connectionId.trim() : "";
  if (!cid) {
    return el("span", {
      class: "source-badge",
      "data-channel-source": "unknown",
      text: t("activity.sourceUnknown"),
    });
  }
  const isLocal = isLocalChannelId(cid);
  return el("span", {
    class: "source-badge",
    "data-channel-source": isLocal ? "local" : "remote",
    text: isLocal ? t("activityHub.sourceLocal") : t("activityHub.sourceRemote"),
  });
}

function summarizeDiff(diffText) {
  const lines = diffText.split("\n");
  let add = 0;
  let del = 0;
  for (const l of lines) {
    if (l.startsWith("+") && !l.startsWith("+++")) add += 1;
    else if (l.startsWith("-") && !l.startsWith("---")) del += 1;
  }
  return { total: lines.length, add, del };
}

function renderDiff(diffText) {
  const pre = el("pre", { class: "diff-body", tabindex: "0", "aria-label": t("diff.aria") });
  const lines = diffText.split("\n");
  for (const line of lines) {
    let kind = "ctx";
    if (line.startsWith("@@")) kind = "hunk";
    else if (line.startsWith("+") && !line.startsWith("+++")) kind = "add";
    else if (line.startsWith("-") && !line.startsWith("---")) kind = "del";
    pre.append(el("span", { class: "diff-line", "data-kind": kind, text: line }));
  }
  const stat = summarizeDiff(diffText);
  return el("details", { class: "diff-wrap" }, [
    el("summary", {
      class: "diff-header",
      text: t("diff.summary", { add: stat.add, del: stat.del, total: stat.total }),
    }),
    pre,
  ]);
}

function renderEmpty(title, hint) {
  return el("div", { class: "empty-box" }, [
    el("p", { text: title }),
    hint ? el("p", { text: hint }) : null,
  ]);
}

export function renderSetupGuide(state, handlers) {
  const dash = state.dashboard;
  const svcReady = !state.transportError && dash?.service?.state === "ready";
  const isOfflineOnly = !state.transportError && !svcReady;
  const extId =
    globalThis.chrome?.runtime?.id && !globalThis.browser?.runtime?.id
      ? globalThis.chrome.runtime.id
      : "";
  const win = isWindowsPlatform();
  const hostCmd = formatInstallCommand({ isWindows: win, extId });
  const sampleProj = sampleProjectPath(win);

  const title = isOfflineOnly ? t("setup.offlineTitle") : t("setup.installTitle");
  const desc = isOfflineOnly ? t("setup.offlineDesc") : t("setup.installDesc");
  const steps = isOfflineOnly
    ? [
        { num: "1", title: t("setup.offlineStep1"), cmd: "gemini-connect serve" },
        { num: "2", title: t("setup.offlineStep2"), cmd: "gemini-connect setup" },
      ]
    : [
        { num: "1", title: t("setup.installStep1"), cmd: hostCmd },
        { num: "2", title: t("setup.installStep2"), cmd: `gemini-connect add ${sampleProj}` },
        { num: "3", title: t("setup.installStep3"), cmd: "gemini-connect serve" },
      ];

  const card = el("section", { class: "setup-card", "aria-label": t("setup.aria") }, [
    el("h3", { class: "setup-title", text: title }),
    el("p", { class: "setup-desc", text: desc }),
  ]);

  const list = el("div", { class: "setup-steps" });
  for (const s of steps) {
    const copyBtn = el("button", { type: "button", class: "copy-btn", text: t("setup.copy") });
    copyBtn.addEventListener("click", async () => {
      if (handlers?.onCopyText) {
        await handlers.onCopyText(s.cmd, t("connect.copyCmdDone"));
        return;
      }
      try {
        await navigator.clipboard.writeText(s.cmd);
        copyBtn.textContent = t("setup.copied");
        setTimeout(() => {
          copyBtn.textContent = t("setup.copy");
        }, 1600);
      } catch {
        copyBtn.textContent = t("setup.copyManual");
      }
    });
    list.append(
      el("div", { class: "setup-step" }, [
        el("div", { class: "setup-step-head" }, [
          el("span", { class: "setup-num", text: s.num }),
          el("span", { class: "setup-step-title", text: s.title }),
        ]),
        el("div", { class: "setup-cmd-row" }, [
          el("code", { class: "setup-cmd", text: s.cmd }),
          copyBtn,
        ]),
      ])
    );
  }
  card.append(list);

  const retryBtn = el("button", { type: "button", class: "btn btn-primary", text: t("setup.retry") });
  retryBtn.addEventListener("click", () => handlers?.onRefreshAll?.());
  card.append(el("div", { class: "setup-foot" }, [retryBtn]));
  return card;
}

// ============================================================
// 视图 1：接入（Connect）
// ============================================================
function renderSegmented({ ariaLabel, dataControl, options, value, disabled, onSelect }) {
  const group = el("div", {
    class: "seg-control",
    role: "radiogroup",
    "aria-label": ariaLabel,
    "data-control": dataControl,
  });
  for (const opt of options) {
    const checked = value === opt.value;
    const btn = el("button", {
      type: "button",
      class: "seg-btn",
      role: "radio",
      "aria-checked": String(checked),
      "data-value": opt.value,
      disabled,
      text: opt.label,
    });
    btn.addEventListener("click", () => {
      if (!disabled && value !== opt.value) onSelect(opt.value);
    });
    group.append(btn);
  }
  return group;
}

export function renderConnectPanel(container, state, handlers) {
  container.replaceChildren();

  const isDesktop = Boolean(state.isDesktop);
  const dash = state.dashboard;
  const info = state.desktopInfo;

  if (state.transportError && !isDesktop) {
    container.append(renderSetupGuide(state, handlers));
    return;
  }

  const stack = el("div", { class: "connect-stack" });

  // 1. 顶部服务状态灯与启停控制卡片
  const lifecycle =
    info?.lifecycle || (dash?.service?.state === "ready" ? "running" : "stopped");
  const isRunning = lifecycle === "running";
  const isStarting = lifecycle === "starting";
  const isStopping = lifecycle === "stopping";
  const isBusy = Boolean(state.serviceBusy || isStarting || isStopping);
  const activePort = info?.localChannel?.port || dash?.localChannel?.port || dash?.service?.port || 47645;

  const lifecycleLabelMap = {
    running: t("connect.serviceRunning"),
    starting: t("connect.serviceStarting"),
    stopping: t("connect.serviceStopping"),
    stopped: t("connect.serviceStopped"),
    error: t("connect.serviceError"),
  };
  const lifecycleLabel = lifecycleLabelMap[lifecycle] || lifecycle;

  const serviceCard = el("section", { class: "connect-service-card", "data-section": "service-status" });
  const serviceRow = el("div", { class: "connect-service-row" });

  const statusLeft = el("div", { class: "connect-service-status" }, [
    el("span", { class: "service-light", "data-state": lifecycle, "aria-hidden": "true" }),
    el("div", {}, [
      el("div", { class: "connect-service-title", text: `${t("connect.serviceTitle")} · ${lifecycleLabel}` }),
      el("div", {
        class: "connect-service-sub mono",
        text: isRunning ? t("connect.servicePort", { port: activePort }) : t("connect.serviceStopped"),
      }),
    ]),
  ]);

  const serviceActions = el("div", { class: "connect-service-actions" });
  if (isDesktop && info?.canControlService) {
    if (isRunning) {
      const restartBtn = el("button", {
        type: "button",
        class: "btn btn-tonal",
        "data-action": "service-restart",
        disabled: isBusy,
        text: t("connect.serviceRestart"),
      });
      restartBtn.addEventListener("click", () => handlers.onRestartService?.());
      const stopBtn = el("button", {
        type: "button",
        class: "btn btn-danger",
        "data-action": "service-stop",
        disabled: isBusy,
        text: t("connect.serviceStop"),
      });
      stopBtn.addEventListener("click", () => handlers.onStopService?.());
      serviceActions.append(restartBtn, stopBtn);
    } else if (isStarting) {
      const stopBtn = el("button", {
        type: "button",
        class: "btn btn-danger",
        "data-action": "service-stop",
        disabled: Boolean(state.serviceBusy),
        text: t("connect.serviceStop"),
      });
      stopBtn.addEventListener("click", () => handlers.onStopService?.());
      serviceActions.append(stopBtn);
    } else {
      const startBtn = el("button", {
        type: "button",
        class: "btn btn-primary",
        "data-action": "service-start",
        disabled: isBusy,
        text: t("connect.serviceStart"),
      });
      startBtn.addEventListener("click", () => handlers.onStartService?.());
      serviceActions.append(startBtn);
    }
  }
  if (isDesktop && info?.skillDir) {
    const skillBtn = el("button", {
      type: "button",
      class: "btn btn-ghost",
      "data-action": "open-skill",
      text: t("connect.openSkill"),
    });
    skillBtn.addEventListener("click", () => handlers.onOpenSkillFolder?.());
    serviceActions.append(skillBtn);
  }

  serviceRow.append(statusLeft, serviceActions);
  serviceCard.append(serviceRow);

  if (info?.startupError && lifecycle === "error") {
    serviceCard.append(
      el("div", { class: "policy-notice", "data-tone": "error", text: info.startupError })
    );
  }
  if (!isDesktop && !isRunning) {
    const startCmd = "gemini-connect serve";
    const copyStartBtn = el("button", {
      type: "button",
      class: "copy-btn",
      "data-action": "copy-start-cmd",
      text: t("connect.copy"),
    });
    copyStartBtn.addEventListener("click", () => handlers.onCopyText?.(startCmd, t("connect.copyCmdDone")));
    serviceCard.append(
      el("p", { class: "control-hint", text: t("connect.extensionOfflineHint") }),
      el("div", { class: "endpoint-row" }, [
        el("code", { class: "endpoint-code", text: startCmd }),
        copyStartBtn,
      ])
    );
  }
  stack.append(serviceCard);

  // 本机 MCP 通道审批策略与守护服务自启。界面不再展示或复制回环地址。
  const localApprovalMode = (info?.localChannel || dash?.localChannel)?.approvalMode === "desktop_approval"
    ? "desktop_approval"
    : "delegate_cli";

  // 本机通道审批策略切换（delegate_cli vs desktop_approval）
  serviceCard.append(
    el("div", { class: "control-block", "data-section": "local-approval" }, [
      el("span", { class: "control-label", text: t("connect.localApprovalLabel") }),
      renderSegmented({
        ariaLabel: t("connect.localApprovalAria"),
        dataControl: "local-cli-approval",
        options: [
          { value: "delegate_cli", label: t("connect.localApprovalDelegate") },
          { value: "desktop_approval", label: t("connect.localApprovalDesktop") },
        ],
        value: localApprovalMode,
        disabled: Boolean(state.configBusy || (!isDesktop && !isRunning)),
        onSelect: (val) => handlers.onSetLocalCliApproval?.(val),
      }),
      el("p", {
        class: "control-hint",
        text:
          localApprovalMode === "delegate_cli"
            ? t("connect.localApprovalDelegateHint")
            : t("connect.localApprovalDesktopHint"),
      }),
    ])
  );

  // 开机自启（守护服务，仅桌面伴侣展示；按 macOS / Windows / Linux 给出对应说明）
  if (isDesktop && info?.autostart) {
    const auto = info.autostart;
    // 自启属于守护服务所在主机；优先使用后端回报的平台，避免浏览器/桌面端平台与
    // 服务端不一致时（例如 macOS 控制远程 Windows）显示错文案。无平台字段时回退到 navigator。
    const autoPlatform = String(auto.platform || "").toLowerCase();
    const autoIsWindows = autoPlatform ? autoPlatform.includes("win") : isWindowsPlatform();
    const autoIsMac = autoPlatform
      ? ["darwin", "mac", "macos", "macintosh"].includes(autoPlatform)
      : isMacPlatform();
    const autoLabel = autoIsWindows
      ? t("connect.autostartLabelWindows")
      : autoIsMac
        ? t("connect.autostartLabel")
        : t("connect.autostartLabelGeneric");
    const autoUnsupported = autoIsWindows
      ? t("connect.autostartUnsupportedWindows")
      : autoIsMac
        ? t("connect.autostartUnsupported")
        : t("connect.autostartUnsupportedLinux");
    const autoBlock = el("div", { class: "control-block", "data-section": "autostart" });
    if (auto.supported) {
      const enabled = Boolean(auto.installed);
      const statusText = !enabled
        ? t("connect.autostartOff")
        : auto.in_sync === false
          ? t("connect.autostartOutOfSync")
          : t("connect.autostartOn");
      const toggleBtn = el("button", {
        type: "button",
        class: enabled ? "btn btn-tonal" : "btn btn-primary",
        "data-action": "autostart-toggle",
        "aria-pressed": String(enabled),
        disabled: Boolean(state.autostartBusy),
        text: enabled ? t("connect.autostartDisable") : t("connect.autostartEnable"),
      });
      toggleBtn.addEventListener("click", () => handlers.onToggleAutostart?.(!enabled));
      autoBlock.append(
        el("div", { class: "autostart-row" }, [
          el("div", { class: "channel-title-row" }, [
            el("span", { class: "control-label", text: autoLabel }),
            el("span", { class: "tag", "data-tone": enabled ? "allow" : "neutral", text: statusText }),
          ]),
          toggleBtn,
        ])
      );
      const autoHint = autoIsWindows
        ? t("connect.autostartHintWindows")
        : autoIsMac
          ? t("connect.autostartHintMac")
          : t("connect.autostartHintLinux");
      if (autoHint) autoBlock.append(el("p", { class: "control-hint", text: autoHint }));
    } else {
      autoBlock.append(
        el("span", { class: "control-label", text: autoLabel }),
        el("p", {
          class: "control-hint",
          "data-autostart-unsupported": "1",
          text: autoUnsupported,
        })
      );
    }
    serviceCard.append(autoBlock);
  }

  // 3. 「远程网页 / 桌面端」卡片
  const remoteEnabled = Boolean(info ? info.remoteEnabled : dash?.remoteEnabled);
  const proxyMode = info?.proxyMode || dash?.proxyMode || (remoteEnabled ? "self_hosted" : "none");
  const authMode = info?.authMode || dash?.authMode || "secret-url";
  const mcpEndpoint = info?.mcpEndpoint || dash?.mcpEndpoint || "";
  const webFileCards = info?.webFileCards || dash?.webFileCards || "auto";

  const proxyModeKey = `connect.proxyMode.${proxyMode}`;
  const proxyModeLabel = t(proxyModeKey) !== proxyModeKey ? t(proxyModeKey) : proxyMode;
  const authModeKey = `connect.authMode.${authMode}`;
  const authModeLabel = t(authModeKey) !== authModeKey ? t(authModeKey) : authMode;

  const remoteCard = el("section", { class: "channel-card", "data-card": "remote-channel" });
  remoteCard.append(
    el("div", { class: "channel-head" }, [
      el("div", {}, [
        el("h2", { class: "channel-title", text: t("connect.remoteTitle") }),
        el("p", { class: "channel-desc", text: t("connect.remoteDesc") }),
      ]),
      el("span", {
        class: "tag",
        "data-tone": remoteEnabled ? "allow" : "neutral",
        text: remoteEnabled ? t("connect.remoteEnabledBadge") : t("connect.remoteDisabledBadge"),
      }),
    ]),
    el("div", { class: "channel-badges" }, [
      el("span", { class: "tag", "data-tone": "neutral", "data-proxy-mode-badge": proxyMode, text: proxyModeLabel }),
      remoteEnabled
        ? el("span", {
            class: "tag",
            "data-tone": authMode === "oauth" ? "ask" : "allow",
            "data-auth-mode-badge": authMode,
            text: authModeLabel,
          })
        : null,
    ])
  );

  // 远程 MCP 接入地址（桌面伴侣与扩展侧边栏均可查看并一键复制）
  if (remoteEnabled && mcpEndpoint) {
    const copyRemoteBtn = el("button", {
      type: "button",
      class: "btn btn-primary",
      "data-action": "copy-remote-endpoint",
      text: t("connect.copy"),
    });
    copyRemoteBtn.addEventListener("click", () => handlers.onCopyText?.(mcpEndpoint, t("connect.copyUrlDone")));
    remoteCard.append(
      el("div", { class: "endpoint-block" }, [
        el("span", { class: "endpoint-label", text: t("connect.remoteEndpointLabel") }),
        el("div", { class: "endpoint-row" }, [
          el("code", {
            class: "endpoint-code",
            "data-field": "remote-mcp-endpoint",
            title: mcpEndpoint,
            text: mcpEndpoint,
          }),
          copyRemoteBtn,
        ]),
      ])
    );
  } else if (!remoteEnabled) {
    remoteCard.append(el("p", { class: "control-hint", text: t("connect.remoteLocalOnlyHint") }));
  } else {
    remoteCard.append(el("p", { class: "control-hint", text: t("connect.remoteEndpointUnavailable") }));
  }

  // 代理配置向导按钮 + 一键轮换密钥
  if (isDesktop) {
    const remoteActions = el("div", { class: "channel-actions" });
    const wizardBtn = el("button", {
      type: "button",
      class: remoteEnabled ? "btn btn-tonal" : "btn btn-primary",
      "data-action": "open-proxy-wizard",
      text: remoteEnabled ? t("connect.wizardEditBtn") : t("connect.wizardOpenBtn"),
    });
    wizardBtn.addEventListener("click", () => handlers.onOpenProxyWizard?.());
    remoteActions.append(wizardBtn);

    if (remoteEnabled && authMode === "secret-url") {
      const rotateBtn = el("button", {
        type: "button",
        class: "btn btn-tonal",
        "data-action": "rotate-remote-secret",
        disabled: Boolean(state.rotateBusy || state.serviceBusy),
        text: state.rotateBusy ? t("connect.rotatingSecret") : t("connect.rotateSecretBtn"),
      });
      rotateBtn.addEventListener("click", () => handlers.onRotateRemoteSecret?.());
      remoteActions.append(rotateBtn);
    }
    remoteCard.append(remoteActions);
    if (remoteEnabled && authMode === "secret-url") {
      remoteCard.append(el("p", { class: "control-hint", text: t("connect.rotateHint") }));
    }
  } else {
    const setupCmd = "gemini-connect setup";
    const copySetupBtn = el("button", {
      type: "button",
      class: "btn btn-tonal",
      "data-action": "copy-setup-cmd",
      text: t("connect.copy"),
    });
    copySetupBtn.addEventListener("click", () => handlers.onCopyText?.(setupCmd, t("connect.copyCmdDone")));
    remoteCard.append(
      el("div", { class: "endpoint-block" }, [
        el("span", { class: "endpoint-label", text: t("connect.remoteSetupCmdLabel") }),
        el("div", { class: "endpoint-row" }, [
          el("code", { class: "endpoint-code", text: setupCmd }),
          copySetupBtn,
        ]),
      ])
    );
  }

  // 远程文件卡片门控（auto / on / off）
  const validCardsMode = ["auto", "on", "off"].includes(webFileCards) ? webFileCards : "auto";
  remoteCard.append(
    el("div", { class: "control-block" }, [
      el("span", { class: "control-label", text: t("connect.webFileCardsLabel") }),
      renderSegmented({
        ariaLabel: t("connect.webFileCardsAria"),
        dataControl: "web-file-cards",
        options: [
          { value: "auto", label: t("connect.webFileCards.auto") },
          { value: "on", label: t("connect.webFileCards.on") },
          { value: "off", label: t("connect.webFileCards.off") },
        ],
        value: validCardsMode,
        disabled: Boolean(state.configBusy || (!isDesktop && !isRunning)),
        onSelect: (val) => handlers.onSetWebFileCards?.(val),
      }),
      el("p", {
        class: "control-hint",
        text: t(`connect.webFileCardsHint.${validCardsMode}`),
      }),
    ])
  );

  // 自动续跑：Gemini 单轮工具调用达上限并提示回复「继续」时，自动在同一会话续发
  const autoContinueEnabled =
    typeof info?.autoContinue === "boolean"
      ? info.autoContinue
      : typeof dash?.autoContinue === "boolean"
        ? dash.autoContinue
        : true;
  const rawAutoContinueMax = info?.autoContinueMax ?? dash?.autoContinueMax ?? 3;
  const autoContinueMax = Number.isFinite(Number(rawAutoContinueMax))
    ? Math.min(20, Math.max(1, Math.trunc(Number(rawAutoContinueMax))))
    : 3;
  const autoContinueDisabled = Boolean(state.configBusy || (!isDesktop && !isRunning));
  const autoContinueToggle = el("button", {
    type: "button",
    class: "switch-btn",
    role: "switch",
    "aria-checked": String(autoContinueEnabled),
    "aria-label": t("connect.autoContinueAria"),
    "data-action": "auto-continue-toggle",
    disabled: autoContinueDisabled,
  });
  autoContinueToggle.addEventListener("click", () => {
    if (!autoContinueDisabled) handlers.onSetAutoContinue?.(!autoContinueEnabled);
  });
  const autoContinueMaxInput = el("input", {
    type: "number",
    class: "text-input text-input-ui auto-continue-max",
    min: "1",
    max: "20",
    step: "1",
    value: String(autoContinueMax),
    "data-field": "auto-continue-max",
    "aria-label": t("connect.autoContinueMaxAria"),
    disabled: autoContinueDisabled,
  });
  autoContinueMaxInput.addEventListener("change", () => {
    const next = Number(autoContinueMaxInput.value);
    if (!Number.isInteger(next) || next < 1 || next > 20) {
      autoContinueMaxInput.value = String(autoContinueMax);
      return;
    }
    if (next !== autoContinueMax) handlers.onSetAutoContinueMax?.(next);
  });
  remoteCard.append(
    el("div", { class: "control-block", "data-section": "auto-continue" }, [
      el("div", { class: "auto-continue-row" }, [
        el("div", { class: "auto-continue-info" }, [
          el("span", { class: "control-label", text: t("connect.autoContinueLabel") }),
          el("p", {
            class: "control-hint",
            text: autoContinueEnabled
              ? t("connect.autoContinueHintOn", { max: autoContinueMax })
              : t("connect.autoContinueHintOff"),
          }),
        ]),
        el("div", { class: "auto-continue-controls" }, [
          autoContinueToggle,
          el("span", { class: "auto-continue-max-label", text: t("connect.autoContinueMaxLabel") }),
          autoContinueMaxInput,
        ]),
      ]),
    ])
  );

  stack.append(remoteCard);

  // 项目级 Custom MCP App 连接器（每项目一个，脱敏展示；完整 URL 走显式复制）
  const connectors = Array.isArray(dash?.connectors) ? dash.connectors : [];
  if (connectors.length > 0) {
    const connectorsCard = el("section", { class: "channel-card", "data-card": "project-connectors" }, [
      el("div", { class: "channel-head" }, [
        el("div", {}, [
          el("h3", { class: "channel-title", text: t("connect.projectConnectorsTitle") }),
          el("p", { class: "channel-desc", text: t("connect.projectConnectorsDesc") }),
        ]),
      ]),
    ]);
    for (const connector of connectors) {
      const verified = connector.lastVerify === "ok";
      const copyBtn = el("button", {
        type: "button",
        class: "btn btn-tonal",
        "data-action": "copy-connector-url",
        "data-project": connector.project,
        text: t("connect.copy"),
      });
      copyBtn.addEventListener("click", () => handlers.onCopyConnectorUrl?.(connector.project));
      connectorsCard.append(
        el("div", { class: "control-block", "data-connector": connector.project }, [
          el("div", { class: "channel-title-row" }, [
            el("span", { class: "control-label", text: connector.name || connector.project }),
            el("span", {
              class: "tag",
              "data-tone": verified ? "allow" : "neutral",
              text: verified ? t("connect.connectorVerified") : t("connect.connectorUnverified"),
            }),
          ]),
          el("div", { class: "endpoint-row" }, [
            el("code", { class: "endpoint-code", text: connector.urlRedacted || "" }),
            copyBtn,
          ]),
          el("p", { class: "control-hint", text: connector.project }),
        ])
      );
    }
    stack.append(connectorsCard);
  }

  // 4. OAuth 2.1 配对审批区（默认隐藏，仅 remoteEnabled && authMode === "oauth" 时显现）
  if (remoteEnabled && authMode === "oauth") {
    const pendingLinks = Number(info?.pendingLinks ?? 0);
    const oauthCard = el("section", { class: "oauth-pair-card", "data-section": "oauth-pairing" }, [
      el("div", { class: "channel-head" }, [
        el("div", {}, [
          el("h3", { class: "channel-title", text: t("connect.oauthTitle") }),
          el("p", { class: "channel-desc", text: t("connect.oauthDesc") }),
        ]),
        pendingLinks > 0
          ? el("span", {
              class: "tag",
              "data-tone": "ask",
              text: t("connect.oauthPendingBadge", { count: pendingLinks }),
            })
          : null,
      ]),
    ]);

    if (isDesktop) {
      const form = el("form", { class: "oauth-pair-form", "data-form": "oauth-pair-form", autocomplete: "off" });
      const input = el("input", {
        type: "text",
        class: "text-input",
        "data-field": "oauth-pair-input",
        placeholder: t("connect.oauthPlaceholder"),
        "aria-label": t("connect.oauthAria"),
        value: state.oauthPairDraft || "",
      });
      input.addEventListener("input", () => handlers.onOAuthPairDraftChange?.(input.value));
      const submitBtn = el("button", {
        type: "submit",
        class: "btn btn-primary",
        "data-action": "oauth-approve",
        disabled: Boolean(state.oauthPairBusy),
        text: t("connect.oauthApproveBtn"),
      });
      form.addEventListener("submit", (ev) => {
        ev.preventDefault();
        handlers.onApproveOAuthLink?.(input.value);
      });
      form.append(input, submitBtn);
      oauthCard.append(form);
    } else {
      const approveCmd = "gemini-connect approve <PAIRING_CODE>";
      const copyBtn = el("button", {
        type: "button",
        class: "btn btn-tonal",
        "data-action": "copy-oauth-cmd",
        text: t("connect.copy"),
      });
      copyBtn.addEventListener("click", () => handlers.onCopyText?.(approveCmd, t("connect.copyCmdDone")));
      oauthCard.append(
        el("div", { class: "endpoint-block" }, [
          el("span", { class: "endpoint-label", text: t("connect.oauthExtCmdLabel") }),
          el("div", { class: "endpoint-row" }, [
            el("code", { class: "endpoint-code", text: approveCmd }),
            copyBtn,
          ]),
        ])
      );
    }
    stack.append(oauthCard);
  }

  container.append(stack);
}

// ============================================================
// 视图 2：工作区与权限（Workspaces）
// ============================================================
function renderTriSwitch(label, value, disabled, onChange) {
  const group = el("div", {
    class: "tri-switch",
    role: "radiogroup",
    "aria-label": t("tri.aria", { label }),
  });

  const triOptions = getTriOptions();
  const buttons = triOptions.map((opt) => {
    const checked = value === opt.value;
    const btn = el("button", {
      type: "button",
      class: "tri-opt",
      role: "radio",
      "aria-checked": String(checked),
      "data-val": opt.value,
      tabindex: checked ? "0" : "-1",
      disabled,
      text: opt.label,
    });
    btn.addEventListener("click", () => {
      if (!disabled && value !== opt.value) onChange(opt.value);
    });
    btn.addEventListener("keydown", (event) => {
      if (disabled) return;
      const idx = triOptions.findIndex((o) => o.value === opt.value);
      let nextIdx = -1;
      if (event.key === "ArrowRight" || event.key === "ArrowDown") {
        nextIdx = (idx + 1) % triOptions.length;
      } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
        nextIdx = (idx - 1 + triOptions.length) % triOptions.length;
      }
      if (nextIdx >= 0) {
        event.preventDefault();
        onChange(triOptions[nextIdx].value, true);
      }
    });
    return btn;
  });

  group.append(...buttons);
  return group;
}

function renderPolicyRow({ name, desc, warn, value, disabled, onChange }) {
  return el("div", { class: "policy-row" }, [
    el("div", { class: "policy-row-meta" }, [
      el("span", { class: "policy-row-name", text: name }),
      desc ? el("span", { class: warn ? "policy-row-desc warn" : "policy-row-desc", text: desc }) : null,
    ]),
    renderTriSwitch(name, value, disabled, onChange),
  ]);
}

export function renderWorkspacesPanel(container, state, handlers) {
  container.replaceChildren();

  if (state.transportError) {
    container.append(renderSetupGuide(state, handlers));
    return;
  }

  const dash = state.dashboard;
  if (!dash) {
    container.append(renderEmpty(t("topbar.checking")));
    return;
  }

  const svcReady = dash.service?.state === "ready";
  const isDesktop = Boolean(state.isDesktop);
  if (!svcReady && !isDesktop) {
    container.append(renderSetupGuide(state, handlers));
    return;
  }

  const stack = el("div", { class: "ws-stack" });
  const projects = Array.isArray(dash.projects) ? dash.projects : [];
  const plugins = Array.isArray(dash.plugins) ? dash.plugins : [];
  const notInstalled = dash.enforcement !== "active";

  // 1. 已授权工作区列表 + 添加文件夹
  const canAdd = Boolean(isDesktop || dash.capabilities?.workspaceAdd);
  const canRemove =
    Boolean(isDesktop || dash.capabilities?.workspaceRemove || state.desktopInfo) &&
    typeof handlers?.onConfirmRemoveProject === "function";

  const wsHead = el("div", { class: "ws-head-row" }, [
    el("h2", { class: "hub-section-title", text: t("workspaces.listTitle", { count: projects.length }) }),
  ]);
  if (canAdd) {
    const addBtn = el("button", {
      type: "button",
      class: "btn btn-primary",
      "data-action": "add-workspace",
      disabled: Boolean(state.addingWorkspace),
      text: t("workspaces.addBtn"),
    });
    addBtn.addEventListener("click", () => handlers.onRequestAddWorkspace?.());
    wsHead.append(addBtn);
  }
  stack.append(wsHead);

  // 内嵌手动路径添加表单（扩展侧边栏或需要手动填路径时展开）
  if (state.addWorkspaceOpen) {
    const addForm = el("form", { class: "ws-add-form", "data-form": "add-workspace-form" });
    const pathInput = el("input", {
      type: "text",
      class: "text-input",
      "data-field": "ws-add-path",
      placeholder: t("workspaces.addPathPlaceholder", { sample: sampleProjectPath() }),
      value: state.addWorkspacePath || "",
    });
    pathInput.addEventListener("input", () => handlers.onAddWorkspaceFieldChange?.("path", pathInput.value));
    const nameInput = el("input", {
      type: "text",
      class: "text-input text-input-ui",
      "data-field": "ws-add-name",
      placeholder: t("workspaces.addNamePlaceholder"),
      value: state.addWorkspaceName || "",
    });
    nameInput.addEventListener("input", () => handlers.onAddWorkspaceFieldChange?.("name", nameInput.value));
    const defaultCheck = el("input", {
      type: "checkbox",
      "data-field": "ws-add-default",
      checked: Boolean(state.addWorkspaceDefault),
    });
    defaultCheck.addEventListener("change", () => handlers.onAddWorkspaceFieldChange?.("makeDefault", defaultCheck.checked));

    const cancelAddBtn = el("button", {
      type: "button",
      class: "btn btn-ghost",
      "data-action": "cancel-add-workspace",
      text: t("approval.cancel"),
    });
    cancelAddBtn.addEventListener("click", () => handlers.onCancelAddWorkspace?.());
    const submitAddBtn = el("button", {
      type: "submit",
      class: "btn btn-primary",
      "data-action": "submit-add-workspace",
      disabled: Boolean(state.addingWorkspace),
      text: state.addingWorkspace ? t("workspaces.adding") : t("workspaces.addSubmit"),
    });
    addForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      handlers.onSubmitAddWorkspace?.();
    });

    addForm.append(
      el("h3", { class: "wizard-section-title", text: t("workspaces.addFormTitle") }),
      el("div", { class: "field" }, [
        el("label", { text: t("workspaces.addPathLabel") }),
        pathInput,
      ]),
      el("div", { class: "field" }, [
        el("label", { text: t("workspaces.addNameLabel") }),
        nameInput,
      ]),
      el("label", { class: "wizard-check-row" }, [
        defaultCheck,
        el("span", { text: t("workspaces.addDefaultLabel") }),
      ]),
      state.addWorkspaceError
        ? el("div", { class: "policy-notice", "data-tone": "error", text: state.addWorkspaceError })
        : null,
      el("div", { class: "risk-foot" }, [cancelAddBtn, submitAddBtn])
    );
    stack.append(addForm);
  }

  if (projects.length === 0) {
    stack.append(
      renderEmpty(
        dash.registry === "ready" || isDesktop ? t("workspaces.emptyTitle") : t("perm.registryUnavailable"),
        t("workspaces.emptyHint")
      )
    );
    container.append(stack);
    return;
  }

  const selectedProject = projects.find((p) => p.id === state.selectedProjectId) ?? projects[0];
  const connections = workspaceConnections(dash, selectedProject.id);
  const local = localPolicyConnection(dash);
  const editingLocal = Boolean(local && state.selectedConnectionId === local.id);
  const commandsEnabled = Boolean(dash.capabilities?.command);

  const hasBoundConnector = Array.isArray(dash.connectors) && dash.connectors.length > 0;
  if (hasBoundConnector) {
    stack.append(
      el("div", {
        class: "policy-notice",
        "data-tone": "info",
        "data-role": "connector-binding-hint",
        text: t("workspaces.connectorBindingHint"),
      })
    );
  }

  const wsList = el("div", { class: "ws-list", "data-section": "workspace-list" });
  for (const project of projects) {
    const selected = project.id === selectedProject.id;
    const cid = editingLocal ? local.id :
      selected ? state.selectedConnectionId : workspaceConnections(dash, project.id)[0]?.id;
    const polEntry = cid && (dash.policies ?? []).find(
      (entry) => entry.projectId === project.id && entry.policy?.connectionId === cid
    );
    const inferred = polEntry?.preset || inferPermissionPreset(polEntry?.policy, project, plugins, commandsEnabled);
    const presetLabel =
      inferred === "readonly" || inferred === "standard" || inferred === "full_trust"
        ? t(`workspaces.preset.${inferred}.label`)
        : t("workspaces.presetCustomBadge");
    const presetTone = inferred === "full_trust" ? "deny" : inferred === "readonly" ? "neutral" : "ask";

    const selectBtn = el("button", {
      type: "button",
      class: "ws-select-btn",
      "data-action": "select-workspace",
      "data-project-id": project.id,
      "aria-pressed": String(selected),
    }, [
      el("span", { class: "project-name", text: project.id }),
      project.isDefault ? el("span", { class: "tag", "data-tone": "neutral", text: t("workspaces.defaultTag") }) : null,
      polEntry ? el("span", { class: "tag", "data-tone": presetTone, text: presetLabel }) : null,
    ]);
    selectBtn.addEventListener("click", () => handlers.onSelectProject?.(project.id));

    const confirmingRemove = canRemove && state.removingProjectConfirmId === project.id;
    const removingThis = state.removingProjectId === project.id;
    const settingThis = state.settingDefaultProjectId === project.id;
    const actions = el("div", { class: "project-actions" });

    if (!project.isDefault && !confirmingRemove && typeof handlers?.onSetDefaultProject === "function") {
      const setDefaultBtn = el("button", {
        type: "button",
        class: "btn",
        "data-action": "set-default-workspace",
        "data-project-id": project.id,
        disabled: Boolean(state.settingDefaultProjectId || state.removingProjectId),
        title: t("workspaces.setDefaultTitle", { id: project.id }),
        text: settingThis ? t("workspaces.settingDefault") : t("workspaces.setDefault"),
      });
      setDefaultBtn.addEventListener("click", () => handlers.onSetDefaultProject?.(project.id));
      actions.append(setDefaultBtn);
    }

    if (confirmingRemove) {
      const confirmBtn = el("button", {
        type: "button",
        class: "btn btn-danger-solid",
        "data-action": "confirm-remove-workspace",
        "data-project-id": project.id,
        disabled: removingThis,
        text: removingThis ? t("workspaces.removing") : t("workspaces.confirmRemove"),
      });
      confirmBtn.addEventListener("click", () => handlers.onConfirmRemoveProject?.(project.id));
      const cancelBtn = el("button", {
        type: "button",
        class: "btn",
        "data-action": "cancel-remove-workspace",
        disabled: removingThis,
        text: t("approval.cancel"),
      });
      cancelBtn.addEventListener("click", () => handlers.onCancelRemoveProject?.());
      actions.append(confirmBtn, cancelBtn);
    } else if (canRemove) {
      const removeBtn = el("button", {
        type: "button",
        class: "btn btn-danger",
        "data-action": "remove-workspace",
        "data-project-id": project.id,
        disabled: Boolean(state.removingProjectId || state.settingDefaultProjectId),
        title: t("workspaces.removeTitle", { id: project.id }),
        text: t("workspaces.remove"),
      });
      removeBtn.addEventListener("click", () => handlers.onRequestRemoveProject?.(project.id));
      actions.append(removeBtn);
    }

    const item = el("article", {
      class: "ws-item",
      "data-project-id": project.id,
      "data-selected": String(selected),
    }, [
      el("div", { class: "ws-item-top" }, [selectBtn, actions]),
      el("p", { class: "project-path mono", style: "margin:0;", text: project.path }),
      confirmingRemove ? el("span", { class: "control-hint", text: t("workspaces.removeConfirmHint") }) : null,
    ]);
    wsList.append(item);
  }
  stack.append(wsList);

  if (local) {
    const options = [{ value: "local", label: t("workspaces.connLocalLabel") }];
    if (connections.length || !editingLocal || dash.remoteEnabled) {
      options.unshift({ value: "remote", label: t("workspaces.connSectionTitle") });
    }
    stack.append(renderSegmented({
      ariaLabel: t("workspaces.policyChannel"), dataControl: "policy-channel",
      options, value: editingLocal ? "local" : "remote",
      disabled: state.policySaveState === "saving",
      onSelect: handlers.onSelectPolicyChannel,
    }));
  }

  if (state.draftInvalidated) {
    stack.append(el("div", { class: "policy-notice", "data-tone": "warn", "data-notice": "draft-invalidated", text: t("workspaces.draftInvalidated") }));
  }
  const pending = !editingLocal && pendingProjectConnector(dash, selectedProject.id, connections);
  if (pending) {
    stack.append(el("div", { class: "policy-notice", "data-notice": "pending-connector", text: t("workspaces.pendingConnector") }));
  }
  if (!editingLocal && (connections.length > 1 || pending)) {
    const connBar = el("div", {
      class: "conn-switcher",
      role: "radiogroup",
      "aria-label": t("workspaces.connAria"),
      "data-control": "connection-switcher",
    });
    for (const conn of connections) {
      const pill = el("button", {
        type: "button",
        class: "conn-pill",
        role: "radio",
        "aria-checked": String(conn.id === state.selectedConnectionId),
        "data-connection-id": conn.id,
        text: formatConnectionDisplay(conn),
      });
      pill.addEventListener("click", () => handlers.onSelectConnection?.(conn.id));
      connBar.append(pill);
    }
    stack.append(
      el("div", { class: "hub-section" }, [
        el("h3", { class: "hub-section-title", text: t("workspaces.connSectionTitle") }),
        connBar,
      ])
    );
  }

  if (notInstalled || (!svcReady && !editingLocal && !connections.length)) {
    const errBox = el("div", { class: "policy-notice", "data-tone": "warn", "data-notice": "rules-unavailable" }, [
      el("div", { text: t("perm.rulesUnavailableNotice") }),
    ]);
    if (typeof handlers?.onRefreshAll === "function") {
      const retryBtn = el("button", {
        type: "button",
        class: "btn",
        "data-action": "retry-rules",
        text: t("perm.rulesUnavailableRetry"),
        style: "margin-top:6px;",
      });
      retryBtn.addEventListener("click", () => handlers.onRefreshAll?.());
      errBox.append(retryBtn);
    }
    stack.append(errBox);
    container.append(stack);
    return;
  }

  if (!editingLocal && !connections.length) {
    stack.append(el("div", { class: "policy-notice", "data-notice": "no-remote", text: t("workspaces.noRemote") }));
    container.append(stack);
    return;
  }

  // 3. 高风险完全信任确认弹窗
  if (state.riskConfirm) {
    const req = state.riskConfirm;
    const box = el("section", { class: "risk-confirm", role: "alertdialog", "aria-label": t("perm.riskDialogAria") }, [
      el("h3", { class: "risk-title", text: t("perm.riskDialogTitle") }),
      el("p", { class: "risk-msg", text: t("risk.localPrompt") }),
    ]);

    const checkbox = el("input", { type: "checkbox", checked: Boolean(req.checked) });
    const confirmBtn = el("button", {
      type: "button",
      class: "btn btn-danger-solid",
      "data-action": "confirm-full-trust",
      disabled: !req.checked,
      text: t("perm.confirm"),
    });
    const checkLabel = el(
      "label",
      { class: "risk-check", "data-checked": String(Boolean(req.checked)) },
      [checkbox, el("span", { text: t("risk.checkText") })]
    );
    checkbox.addEventListener("change", () => {
      handlers.onToggleRiskChecked?.(checkbox.checked);
      checkLabel.setAttribute("data-checked", String(checkbox.checked));
      confirmBtn.disabled = !checkbox.checked;
    });
    const cancelBtn = el("button", { type: "button", class: "btn btn-ghost", text: t("approval.cancel") });
    cancelBtn.addEventListener("click", () => handlers.onCancelRiskConfirm?.());
    confirmBtn.addEventListener("click", () => handlers.onConfirmFullTrust?.());

    box.append(checkLabel, el("div", { class: "risk-foot" }, [cancelBtn, confirmBtn]));
    stack.append(box);
    container.append(stack);
    return;
  }

  // 4. 新手 3 档权限预设（只读 / 标准开发 / 完全信任 + 自定义标示）
  const draft = state.policyDraft;
  if (draft) {
    const isSaving = state.policySaveState === "saving";
    const controlsDisabled = isSaving;
    const effectivePolicy = state.policyBaseline || draft;
    const currentPreset = inferPermissionPreset(effectivePolicy, selectedProject, plugins, commandsEnabled);
    const summary = describePolicySummary(effectivePolicy, selectedProject, plugins);

    const presetHead = el("div", { class: "hub-section-head" }, [
      el("h3", {
        class: "hub-section-title",
        text: t("workspaces.presetSectionTitle", { project: selectedProject.id }),
      }),
      currentPreset === "custom"
        ? el("span", {
            class: "tag",
            "data-tone": summary.elevated ? "deny" : "ask",
            "data-preset-badge": "custom",
            text: t("workspaces.presetCustomBadge"),
          })
        : null,
    ]);

    const presetDefs = [
      { id: "readonly", tone: "neutral" },
      { id: "standard", tone: "ask", recommended: true },
      { id: "full_trust", tone: "deny" },
    ];

    const presetGrid = el("div", {
      class: "preset-grid",
      role: "radiogroup",
      "aria-label": t("workspaces.presetAria"),
      "data-control": "permission-presets",
    });

    for (const def of presetDefs) {
      const checked = currentPreset === def.id;
      const card = el(
        "button",
        {
          type: "button",
          class: "preset-card",
          role: "radio",
          "aria-checked": String(checked),
          "data-preset-id": def.id,
          disabled: controlsDisabled,
        },
        [
          el("span", { class: "mode-card-title" }, [
            t(`workspaces.preset.${def.id}.label`),
            checked
              ? el("span", { class: "tag", "data-tone": def.tone, text: t("workspaces.presetActiveBadge") })
              : def.recommended
                ? el("span", { class: "tag", "data-tone": "ask", text: t("connect.recommendedBadge") })
                : null,
          ]),
          el("span", { class: "mode-card-desc", text: t(`workspaces.preset.${def.id}.desc`) }),
        ]
      );
      card.addEventListener("click", () => {
        if (controlsDisabled) return;
        if (def.id === "full_trust" && currentPreset !== "full_trust") {
          handlers.onRequestFullTrust?.();
        } else {
          handlers.onApplyPreset?.(def.id);
        }
      });
      presetGrid.append(card);
    }

    stack.append(presetHead, presetGrid);

    if (currentPreset === "custom") {
      const customNote = summary.detail
        ? t("perm.activeSummaryWithDetail", { label: summary.label, detail: summary.detail })
        : t("perm.activeSummary", { label: summary.label });
      stack.append(
        el("div", {
          class: "policy-notice",
          "data-tone": summary.elevated ? "warn" : "info",
          text: state.policyDirty ? t("perm.unsavedSuffix", { text: customNote }) : customNote,
        })
      );
    }

    if (state.policySaveState === "error") {
      const errBox = el("div", { class: "policy-notice", "data-tone": "error" }, [
        el("div", { text: state.policySaveMessage || t("perm.saveFailedRetry") }),
      ]);
      if (state.policySaveCode === "revision_conflict") {
        const reloadBtn = el("button", { type: "button", class: "btn", text: t("perm.reloadLatest"), style: "margin-top:6px;" });
        reloadBtn.addEventListener("click", () => handlers.onRefreshAll?.());
        errBox.append(reloadBtn);
      }
      stack.append(errBox);
    }

    // 5. 可展开的细粒度权限矩阵
    const matrixOpen = Boolean(state.fineMatrixOpen);
    const toggleMatrixBtn = el("button", {
      type: "button",
      class: "more-toggle",
      "data-action": "toggle-fine-matrix",
      "aria-expanded": String(matrixOpen),
      text: matrixOpen ? t("workspaces.matrixCollapse") : t("workspaces.matrixExpand"),
    });
    toggleMatrixBtn.addEventListener("click", () => handlers.onToggleFineMatrix?.());
    stack.append(toggleMatrixBtn);

    if (matrixOpen) {
      const matrixWrap = el("div", { "data-section": "fine-matrix" });
      const hasCommandCap = Boolean(dash.capabilities?.command || Object.prototype.hasOwnProperty.call(draft, "command"));
      const baseRows = [
        el("div", { class: "policy-group-head", text: t("perm.baseGroupHead", { id: selectedProject.id, rev: state.policyRevision }) }),
        renderPolicyRow({
          name: t("perm.readName"),
          desc: t("perm.readDesc"),
          value: draft.read,
          disabled: controlsDisabled,
          onChange: (v, focus) => handlers.onChangePolicyField?.("read", v, focus),
        }),
        renderPolicyRow({
          name: t("perm.writeName"),
          desc: t("perm.writeDesc"),
          value: draft.write,
          disabled: controlsDisabled,
          onChange: (v, focus) => handlers.onChangePolicyField?.("write", v, focus),
        }),
      ];
      if (hasCommandCap) {
        baseRows.push(
          renderPolicyRow({
            name: t("perm.cmdName"),
            desc: t("perm.cmdDesc"),
            warn: draft.command === "allow",
            value: draft.command ?? "deny",
            disabled: controlsDisabled,
            onChange: (v, focus) => handlers.onChangePolicyField?.("command", v, focus),
          })
        );
        const prefixes = Array.isArray(draft.commandAllowPrefixes)
          ? draft.commandAllowPrefixes.filter((p) => typeof p === "string" && p.trim())
          : [];
        if (prefixes.length > 0 && draft.command === "ask") {
          baseRows.push(
            el("div", { class: "prefix-bar", "aria-label": t("perm.prefixAria") }, [
              el("span", { class: "prefix-label", text: t("perm.prefixLabel") }),
              ...prefixes.map((prefix) => {
                const delBtn = el("button", {
                  type: "button",
                  class: "prefix-del",
                  disabled: controlsDisabled,
                  title: t("perm.prefixRevokeTitle", { prefix }),
                  "aria-label": t("perm.prefixRevokeTitle", { prefix }),
                  text: "×",
                });
                delBtn.addEventListener("click", () => handlers.onRemoveCommandPrefix?.(prefix));
                return el("span", { class: "prefix-chip" }, [el("span", { text: prefix }), delBtn]);
              }),
            ])
          );
        }
      }
      matrixWrap.append(el("section", { class: "policy-group", "aria-label": t("perm.baseGroupAria") }, baseRows));

      const taskGroup = el("section", { class: "policy-group", "aria-label": t("perm.taskGroupAria") }, [
        el("div", { class: "policy-group-head", text: t("perm.taskGroupHead") }),
      ]);
      if ((selectedProject.tasks ?? []).length === 0) {
        taskGroup.append(
          el("div", { class: "policy-row" }, [
            el("span", { class: "policy-row-desc", text: t("perm.taskEmpty") }),
          ])
        );
      } else {
        for (const taskName of selectedProject.tasks) {
          taskGroup.append(
            renderPolicyRow({
              name: taskName,
              desc: t("perm.taskDesc", { name: taskName }),
              value: draft.tasks?.[taskName] ?? "deny",
              disabled: controlsDisabled,
              onChange: (v, focus) => handlers.onChangeTaskPolicy?.(taskName, v, focus),
            })
          );
        }
      }
      matrixWrap.append(taskGroup);

      if (plugins.length > 0) {
        const pluginGroup = el("section", { class: "policy-group", "aria-label": t("perm.pluginGroupAria") }, [
          el("div", { class: "policy-group-head", text: t("perm.pluginGroupHead", { count: plugins.length }) }),
        ]);
        for (const pl of plugins) {
          pluginGroup.append(
            renderPolicyRow({
              name: pl.name || pl.id,
              desc: pl.description || t("perm.pluginDescFallback", { key: pl.permissionKey }),
              warn: pl.risk === "high",
              value: draft.plugins?.[pl.permissionKey] ?? "deny",
              disabled: controlsDisabled,
              onChange: (v, focus) => handlers.onChangePluginPolicy?.(pl.permissionKey, v, focus),
            })
          );
        }
        matrixWrap.append(pluginGroup);
      }

      matrixWrap.append(
        el("section", { class: "policy-group policy-group-danger", "aria-label": t("perm.dangerGroupAria") }, [
          el("div", { class: "policy-group-head", text: t("perm.dangerGroupHead") }),
          renderPolicyRow({
            name: t("perm.deleteName"),
            desc: t("perm.deleteDesc"),
            value: draft.delete,
            disabled: controlsDisabled,
            onChange: (v, focus) => handlers.onChangePolicyField?.("delete", v, focus),
          }),
          renderPolicyRow({
            name: t("perm.pushName"),
            desc: t("perm.pushDesc"),
            value: draft.push,
            disabled: controlsDisabled,
            onChange: (v, focus) => handlers.onChangePolicyField?.("push", v, focus),
          }),
          renderPolicyRow({
            name: t("perm.powerName"),
            desc: t("perm.powerDesc"),
            warn: true,
            value: draft.power,
            disabled: controlsDisabled,
            onChange: (v, focus) => handlers.onChangePolicyField?.("power", v, focus),
          }),
        ])
      );

      const saveBar = el("div", { class: "save-bar" });
      const statusEl = el("div", { class: "save-bar-status" });
      if (notInstalled) {
        statusEl.textContent = t("perm.statusPreviewOnly");
      } else if (state.policySaveState === "saving") {
        statusEl.textContent = t("perm.statusSaving");
      } else if (state.policySaveState === "error") {
        statusEl.setAttribute("data-tone", "error");
        statusEl.textContent = state.policySaveMessage || t("perm.saveFailedRetry");
      } else if (state.policyDirty) {
        statusEl.textContent = t("perm.statusDirty");
      } else if (state.policySaveState === "saved") {
        statusEl.setAttribute("data-tone", "allow");
        statusEl.textContent = t("perm.statusSaved", { rev: state.policyRevision });
      } else {
        statusEl.textContent =
          state.policyRevision === 0 && !dash.policies?.some((entry) =>
            entry.projectId === selectedProject.id && entry.policy?.connectionId === state.selectedConnectionId)
            ? t("perm.statusDefaultDeny")
            : t("perm.statusActiveRev", { rev: state.policyRevision });
      }

      const saveActions = el("div", { class: "save-bar-actions" });
      const saveBtn = el("button", {
        type: "button",
        class: "btn btn-primary",
        "data-action": "save-policy",
        disabled: notInstalled || isSaving || !state.policyDirty,
        text: notInstalled ? t("perm.btnPreviewOnly") : isSaving ? t("perm.btnSaving") : t("perm.btnSave"),
      });
      saveBtn.addEventListener("click", () => handlers.onSavePolicy?.());
      saveActions.append(saveBtn);

      if (state.policyDirty && !isSaving) {
        const resetBtn = el("button", { type: "button", class: "btn", text: t("perm.btnReset") });
        resetBtn.addEventListener("click", () => handlers.onResetPolicyDraft?.());
        saveActions.append(resetBtn);
      }
      if (state.policySaveCode === "revision_conflict") {
        const reloadBtn = el("button", { type: "button", class: "btn", text: t("perm.reloadLatest") });
        reloadBtn.addEventListener("click", () => handlers.onRefreshAll?.());
        saveActions.append(reloadBtn);
      }
      saveBar.append(statusEl, saveActions);
      matrixWrap.append(saveBar);
      stack.append(matrixWrap);
    }
  }

  container.append(stack);
}

// ============================================================
// 视图 3：审批与活动（Activity Hub）
// ============================================================
export function renderOwnerNotesSection(state, handlers) {
  const notes = Array.isArray(state.dashboard?.ownerNotes) ? state.dashboard.ownerNotes : [];
  const queuedCount = notes.filter((n) => n.status === "queued").length;
  const mode = state.noteMode === "steer" ? "steer" : "note";
  const connections = Array.isArray(state.dashboard?.connections) ? state.dashboard.connections : [];
  const selectedCid = state.noteCid || "*";
  const draft = state.noteDraft ?? "";
  const submitting = Boolean(state.noteSubmitting);

  const section = el("section", { class: "notes-card", "data-section": "global-notes", "aria-label": t("notes.aria") });

  const head = el("div", { class: "notes-head" }, [
    el("div", { class: "notes-title-wrap" }, [
      el("h3", { class: "notes-title", text: t("notes.title") }),
      queuedCount > 0
        ? el("span", { class: "tag", "data-tone": "ask", text: t("notes.queuedBadge", { count: queuedCount }) })
        : null,
    ]),
    el("div", { class: "notes-mode-group", role: "group", "aria-label": t("notes.modeAria") }, [
      el("button", {
        type: "button",
        class: "notes-mode-btn",
        "data-mode": "note",
        "aria-pressed": String(mode === "note"),
        disabled: submitting,
        text: t("notes.modeNote"),
      }),
      el("button", {
        type: "button",
        class: "notes-mode-btn",
        "data-mode": "steer",
        "aria-pressed": String(mode === "steer"),
        disabled: submitting,
        text: t("notes.modeSteer"),
      }),
    ]),
  ]);
  const [noteBtn, steerBtn] = head.querySelectorAll(".notes-mode-btn");
  noteBtn.addEventListener("click", () => handlers.onNoteModeChange?.("note"));
  steerBtn.addEventListener("click", () => handlers.onNoteModeChange?.("steer"));
  section.append(head);

  section.append(
    el("p", {
      class: mode === "steer" ? "notes-hint warn" : "notes-hint",
      text: mode === "steer" ? t("notes.hintSteer") : t("notes.hintNote"),
    })
  );

  if (connections.length > 1) {
    const cidSel = el("select", {
      class: "select-input notes-cid-select",
      "aria-label": t("notes.targetAria"),
      disabled: submitting,
    });
    cidSel.append(el("option", { value: "*", text: t("notes.allConnections") }));
    for (const c of connections) {
      cidSel.append(el("option", { value: c.id, text: formatConnectionDisplay(c) }));
    }
    cidSel.value = connections.some((c) => c.id === selectedCid) ? selectedCid : "*";
    cidSel.addEventListener("change", () => handlers.onNoteCidChange?.(cidSel.value));
    section.append(cidSel);
  }

  const sendBtn = el("button", {
    type: "button",
    class: mode === "steer" ? "btn btn-danger notes-send-btn" : "btn btn-primary notes-send-btn",
    "data-action": "note-send",
    disabled: submitting || !draft.trim(),
    text: submitting ? t("notes.sending") : mode === "steer" ? t("notes.sendSteer") : t("notes.sendNote"),
  });

  const textarea = el("textarea", {
    class: "notes-textarea",
    rows: "2",
    "data-note-input": "1",
    disabled: submitting,
    placeholder: mode === "steer" ? t("notes.placeholderSteer") : t("notes.placeholderNote"),
    "aria-label": t("notes.inputAria"),
  });
  textarea.value = draft;
  textarea.addEventListener("input", () => {
    handlers.onNoteDraftChange?.(textarea.value);
    sendBtn.disabled = submitting || !textarea.value.trim();
  });
  textarea.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      if (!submitting && textarea.value.trim()) handlers.onEnqueueNote?.();
    }
  });
  sendBtn.addEventListener("click", () => handlers.onEnqueueNote?.());

  section.append(el("div", { class: "notes-composer" }, [textarea, sendBtn]));

  if (notes.length > 0) {
    const list = el("ul", { class: "notes-list", "aria-label": t("notes.listAria") });
    const connMap = new Map(connections.map((c) => [c.id, formatConnectionDisplay(c)]));
    for (const note of notes.slice(0, 10)) {
      const stMeta = getNoteStatusMeta(note.status);
      const isSteer = note.mode === "steer";
      const cancelling = Boolean(state.cancellingNoteIds?.has(note.id));

      const rowHead = el("div", { class: "note-item-head" }, [
        el("div", { class: "note-item-tags" }, [
          el("span", {
            class: "tag",
            "data-tone": isSteer ? "deny" : "neutral",
            text: isSteer ? t("notes.badgeSteer") : t("notes.badgeNote"),
          }),
          el("span", { class: "tag", "data-tone": stMeta.tone, text: stMeta.label }),
        ]),
        el("span", { class: "note-item-time", text: formatTime(note.createdAt) }),
      ]);

      const li = el(
        "li",
        {
          class: "note-item",
          "data-note-id": note.id,
          "data-status": note.status,
          "data-mode": note.mode,
        },
        [rowHead, el("p", { class: "note-item-text", text: note.text })]
      );

      const metaParts = [];
      if (note.deliveredTool) metaParts.push(t("notes.deliveredMeta", { action: formatAction(note.deliveredTool) }));
      if (note.cid && note.cid !== "*") metaParts.push(t("notes.connMeta", { name: connMap.get(note.cid) || note.cid }));

      if (metaParts.length > 0 || note.status === "queued") {
        const foot = el("div", { class: "note-item-foot" }, [
          el("span", { class: "note-item-meta", text: metaParts.join(" · ") }),
        ]);
        if (note.status === "queued" && handlers?.onCancelNote) {
          const cancelBtn = el("button", {
            type: "button",
            class: "btn btn-ghost notes-cancel-btn",
            "data-action": "note-cancel",
            "data-note-id": note.id,
            disabled: cancelling,
            text: cancelling ? t("notes.cancelling") : t("notes.cancel"),
          });
          cancelBtn.addEventListener("click", () => handlers.onCancelNote(note.id));
          foot.append(cancelBtn);
        }
        li.append(foot);
      }

      list.append(li);
    }
    section.append(list);
  }

  return section;
}

export function renderActivityHubPanel(container, state, handlers) {
  container.replaceChildren();

  if (state.transportError) {
    container.append(renderSetupGuide(state, handlers));
    return;
  }

  const stack = el("div", { class: "hub-stack" });
  const dash = state.dashboard;

  // 1. 待处理审批置顶（Pending Approvals）
  const approvalsSection = el("section", { class: "hub-section", "data-section": "pending-approvals" });
  const allItems = Array.isArray(state.approvals) ? state.approvals : [];
  const pendingItems = allItems.filter((item) => item.status === "pending" || item.status === "running");
  const filter = state.approvalFilter || "pending";
  const visibleItems = filter === "pending" ? pendingItems : allItems;

  const filterRow = el("div", { class: "filter-row", role: "group", "aria-label": t("approvals.filterAria") }, [
    el("button", {
      type: "button",
      class: "filter-pill",
      "aria-pressed": String(filter === "pending"),
      text: t("approvals.filterPending", { count: pendingItems.length }),
    }),
    el("button", {
      type: "button",
      class: "filter-pill",
      "aria-pressed": String(filter === "all"),
      text: t("approvals.filterAll", { count: allItems.length }),
    }),
  ]);
  filterRow.children[0].addEventListener("click", () => handlers.onFilterApprovals?.("pending"));
  filterRow.children[1].addEventListener("click", () => handlers.onFilterApprovals?.("all"));

  approvalsSection.append(
    el("div", { class: "hub-section-head" }, [
      el("h2", { class: "hub-section-title", text: t("activityHub.approvalsTitle") }),
    ]),
    filterRow
  );

  if (state.approvalsUnsupported) {
    approvalsSection.append(el("div", { class: "compact-empty", text: t("approvals.unsupportedTitle") }));
  } else if (state.approvalsError) {
    approvalsSection.append(renderEmpty(t("approvals.loadFailed"), state.approvalsError));
  } else if (visibleItems.length === 0) {
    approvalsSection.append(
      el("div", {
        class: "compact-empty",
        text: filter === "pending" ? t("approvals.emptyPendingTitle") : t("approvals.emptyAllTitle"),
      })
    );
  } else {
    for (const item of visibleItems) {
      const meta = getApprovalStatusMeta(item.status);
      const busy = Boolean(state.decidingIds?.has(item.id));
      const activeOrbit = item.status === "pending" || item.status === "running";
      const highRisk = isHighRiskItem(item);
      const titleText = formatAction(item.action, item.actionLabel);

      const card = el("article", {
        class: activeOrbit ? "approval-card approval-card-orbit" : "approval-card",
        "data-status": item.status,
        "data-risk": highRisk ? "high" : "normal",
        "aria-label": t("approvals.cardAria", { title: titleText, status: meta.label }),
      });

      let bodyTarget = card;
      if (activeOrbit) {
        const durMs = item.status === "running" ? 3400 : 5600;
        const delayStr = `-${((performance.now() % durMs) / 1000).toFixed(3)}s`;
        const haloOrbit = el("div", { class: "approval-orbit-disc" });
        haloOrbit.style.animationDelay = delayStr;
        const ringOrbit = el("div", { class: "approval-orbit-disc" });
        ringOrbit.style.animationDelay = delayStr;
        bodyTarget = el("div", { class: "approval-card-body" });
        card.append(
          el("div", { class: "approval-orbit-halo", "aria-hidden": "true" }, [haloOrbit]),
          el("div", { class: "approval-orbit-ring", "aria-hidden": "true" }, [ringOrbit]),
          bodyTarget
        );
      }

      bodyTarget.append(
        el("div", { class: "approval-head" }, [
          el("h3", { class: "approval-title", text: titleText }),
          el("span", { class: "tag", "data-tone": meta.tone, text: meta.label }),
        ]),
        el("div", { class: "approval-meta" }, [
          renderSourceBadge(item.connectionId),
          el("span", { text: t("approvals.projectMeta", { name: item.projectId || t("approvals.projectUnset") }) }),
          el("span", { text: t("approvals.sourceMeta", { name: item.source || item.connectionId || t("approvals.sourceUnknown") }) }),
        ])
      );

      if (item.impact) {
        bodyTarget.append(el("p", { class: "approval-impact", text: item.impact }));
      }

      if (typeof item.command === "string" && item.command.trim()) {
        bodyTarget.append(
          el("div", { class: "cmd-code-box" }, [
            el("div", { class: "cmd-code-line" }, [
              el("span", { class: "cmd-code-prompt", text: "$", "aria-hidden": "true" }),
              el("span", { text: item.command }),
            ]),
            item.cwd ? el("div", { class: "cmd-code-cwd", text: t("approvals.cwdMeta", { cwd: item.cwd }) }) : null,
          ])
        );
      } else if (Array.isArray(item.targets) && item.targets.length > 0) {
        const ul = el("ul", { class: "target-list", "aria-label": t("approvals.targetsAria") });
        for (const target of item.targets) ul.append(el("li", { text: target }));
        bodyTarget.append(ul);
      }

      if (item.diff) {
        bodyTarget.append(renderDiff(item.diff));
      }

      const timeNode = el("span", { class: "approval-time" });
      if (item.status === "pending") {
        timeNode.setAttribute("data-countdown-for", item.id);
        timeNode.setAttribute("data-expires-at", item.expiresAt);
        timeNode.textContent = formatRemaining(item.expiresAt);
      } else if (item.status !== "running") {
        timeNode.textContent = t("approvals.createdAt", { time: formatTime(item.createdAt) });
      }

      const foot = el("div", { class: "approval-foot" }, [timeNode]);
      if (item.status === "pending") {
        const allowOnceBtn = el("button", {
          type: "button",
          class: "btn btn-primary",
          disabled: busy,
          text: busy ? t("approvals.submitting") : t("approval.allowOnce"),
        });
        allowOnceBtn.addEventListener("click", () => handlers.onDecideApproval?.(item.id, "allow_once"));

        const rawAllowOpts = Array.isArray(item.allowOptions)
          ? item.allowOptions.filter((o) => o && typeof o.decision === "string" && typeof o.label === "string")
          : [];
        let allowMultiNode;
        if (rawAllowOpts.length >= 2) {
          const chosen = state.allowChoiceById?.get(item.id);
          const selectedOpt = rawAllowOpts.find((o) => o.decision === chosen) || rawAllowOpts[0];
          const menuOpen = state.allowMenuItemId === item.id;
          const mainBtn = el("button", {
            type: "button",
            class: "split-btn-main",
            disabled: busy,
            title: selectedOpt.hint || selectedOpt.label,
            text: selectedOpt.label,
          });
          mainBtn.addEventListener("click", () => handlers.onDecideApproval?.(item.id, selectedOpt.decision));
          const caretBtn = el("button", {
            type: "button",
            class: "split-btn-caret",
            disabled: busy,
            title: t("approvals.splitScopeTitle"),
            "aria-label": t("approvals.splitScopeAria"),
            "aria-haspopup": "menu",
            "aria-expanded": String(menuOpen),
            text: menuOpen ? "▴" : "▾",
          });
          caretBtn.addEventListener("click", (ev) => {
            ev.stopPropagation();
            handlers.onToggleAllowMenu?.(item.id);
          });
          const splitWrap = el("div", { class: "split-btn-wrap" }, [
            el("div", { class: "split-btn" }, [mainBtn, caretBtn]),
          ]);
          if (menuOpen) {
            const menu = el("div", { class: "split-menu", role: "menu", "aria-label": t("approvals.splitMenuAria") });
            for (const opt of rawAllowOpts) {
              const picked = opt.decision === selectedOpt.decision;
              const optBtn = el(
                "button",
                {
                  type: "button",
                  class: "split-opt",
                  role: "menuitemradio",
                  "aria-checked": String(picked),
                },
                [
                  el("span", { class: "split-opt-body" }, [
                    el("span", { class: "split-opt-title", text: opt.label }),
                    opt.hint ? el("span", { class: "split-opt-hint", text: opt.hint }) : null,
                  ]),
                  picked ? el("span", { class: "split-opt-check", text: "✓" }) : null,
                ]
              );
              optBtn.addEventListener("click", (ev) => {
                ev.stopPropagation();
                handlers.onPickAllowOption?.(item.id, opt.decision);
              });
              menu.append(optBtn);
            }
            splitWrap.append(menu);
          }
          allowMultiNode = splitWrap;
        } else if (rawAllowOpts.length === 1) {
          const onlyOpt = rawAllowOpts[0];
          allowMultiNode = el("button", {
            type: "button",
            class: "btn btn-tonal",
            disabled: busy,
            title: onlyOpt.hint || onlyOpt.label,
            text: onlyOpt.label,
          });
          allowMultiNode.addEventListener("click", () => handlers.onDecideApproval?.(item.id, onlyOpt.decision));
        }

        const denyBtn = el("button", {
          type: "button",
          class: "btn btn-danger",
          disabled: busy,
          text: t("approval.deny"),
        });
        denyBtn.addEventListener("click", () => handlers.onDecideApproval?.(item.id, "deny"));

        foot.append(el("div", { class: "btn-group" }, [allowOnceBtn, allowMultiNode, denyBtn]));
      } else if (item.status === "running") {
        foot.append(
          el("div", { class: "running-inline", role: "status", "aria-live": "polite" }, [
            el("span", { class: "spinner", "aria-hidden": "true" }),
            el("span", { text: t("approvals.running") }),
          ])
        );
      }

      bodyTarget.append(foot);
      approvalsSection.append(card);
    }
  }
  stack.append(approvalsSection);

  // 2. 运行中调用（Active Calls，仅对 stoppable 调用提供强停按钮）
  const activeCalls = Array.isArray(dash?.activeCalls) ? dash.activeCalls.filter((c) => c?.id) : [];
  if (activeCalls.length > 0) {
    const runningSection = el("section", { class: "hub-section", "data-section": "running-calls" }, [
      el("h2", {
        class: "hub-section-title",
        text: t("activityHub.runningTitle", { count: activeCalls.length }),
      }),
    ]);
    for (const call of activeCalls) {
      let stopBtn = null;
      if (Boolean(call.stoppable)) {
        const stopping = Boolean(state.stoppingCallIds?.has(call.id));
        stopBtn = el("button", {
          type: "button",
          class: "btn btn-danger-solid",
          "data-action": "stop-call",
          "data-call-id": call.id,
          disabled: stopping,
          text: stopping ? t("activityHub.stoppingCall") : t("activityHub.stopCallBtn"),
        });
        stopBtn.addEventListener("click", () => handlers.onStopCall?.(call.id));
      }
      runningSection.append(
        el("div", { class: "running-call-card", "data-call-id": call.id }, [
          el("div", { class: "running-call-info" }, [
            el("div", { class: "channel-title-row" }, [
              renderSourceBadge(call.connectionId),
              el("span", { class: "activity-action", text: formatAction(call.action, call.actionLabel) }),
            ]),
            call.summary
              ? el("span", { class: "control-hint mono", text: call.summary })
              : call.projectId
                ? el("span", { class: "control-hint", text: call.projectId })
                : null,
          ]),
          stopBtn,
        ])
      );
    }
    stack.append(runningSection);
  }

  // 3. 全局提示（Global Owner Notes）
  if (dash?.service?.state === "ready" && handlers?.onEnqueueNote) {
    stack.append(renderOwnerNotesSection(state, handlers));
  }

  // 4. 活动审计历史（清晰标识本机 CLI vs 远程端）
  const historySection = el("section", { class: "hub-section", "data-section": "audit-history" }, [
    el("h2", { class: "hub-section-title", text: t("activityHub.historyTitle") }),
  ]);

  if (state.activityUnsupported) {
    historySection.append(renderEmpty(t("activity.unsupportedTitle"), t("activity.unsupportedHint")));
  } else if (state.activityError) {
    historySection.append(renderEmpty(t("activity.loadFailed"), state.activityError));
  } else if (!Array.isArray(state.activities) || state.activities.length === 0) {
    historySection.append(renderEmpty(t("activity.emptyTitle"), t("activity.emptyHint")));
  } else {
    for (const item of state.activities) {
      const meta = getActivityStatusMeta(item.status);
      const card = el("article", { class: "activity-item", "data-activity-id": item.id }, [
        el("div", { class: "activity-head" }, [
          el("span", { class: "activity-action", text: formatAction(item.action, item.actionLabel) }),
          el("span", { class: "tag", "data-tone": meta.tone, text: meta.label }),
        ]),
        el("div", { class: "activity-meta" }, [
          renderSourceBadge(item.connectionId),
          el("span", { text: item.projectId || t("activity.projectUnset") }),
          el("span", { text: item.source || item.connectionId || t("activity.sourceUnknown") }),
          el("span", { text: formatTime(item.createdAt) }),
        ]),
        el("p", { class: "activity-summary", text: item.summary || t("activity.noSummary") }),
      ]);

      if (item.log !== null && item.log !== undefined && item.log !== "") {
        const details = el("details", {
          class: "log-details",
          open: Boolean(state.expandedActivityIds?.has(item.id)),
        });
        details.append(
          el("summary", { text: t("activity.expandLog") }),
          el("pre", { class: "log-pre", text: item.log })
        );
        details.addEventListener("toggle", () => {
          handlers.onToggleActivityLog?.(item.id, details.open);
        });
        card.append(details);
      }

      historySection.append(card);
    }

    if (state.activityNextCursor) {
      const loadBtn = el("button", {
        type: "button",
        class: "btn",
        disabled: Boolean(state.loadingMoreActivity),
        text: state.loadingMoreActivity ? t("activity.loadingMore") : t("activity.loadMore"),
      });
      loadBtn.addEventListener("click", () => handlers.onLoadMoreActivity?.());
      historySection.append(el("div", { class: "load-more-wrap" }, [loadBtn]));
    }
  }
  stack.append(historySection);

  container.append(stack);
}

// ============================================================
// 图形化代理配置向导（Proxy Setup Wizard Modal）
// ============================================================
export function renderProxyWizardModal(container, state, handlers) {
  container.replaceChildren();
  const wiz = state.wizard;
  if (!wiz?.open) {
    container.hidden = true;
    return;
  }
  container.hidden = false;

  const mode = wiz.proxyMode || "none";
  const isCloudflare = mode === "cloudflare_quick" || mode === "cloudflare_named";
  const needsOrigin = mode === "cloudflare_named" || mode === "self_hosted";
  const isRemote = mode !== "none";
  const isOAuth = wiz.remoteAuth === "oauth";

  const closeBtn = el("button", {
    type: "button",
    class: "btn btn-ghost",
    "data-action": "wizard-close",
    text: t("wizard.close"),
  });
  closeBtn.addEventListener("click", () => handlers.onCloseProxyWizard?.());

  const dialog = el("section", {
    class: "wizard-dialog",
    role: "dialog",
    "aria-modal": "true",
    "aria-label": t("wizard.aria"),
    "data-modal": "proxy-wizard",
  });

  dialog.append(
    el("div", { class: "wizard-head" }, [
      el("div", {}, [
        el("h2", { class: "wizard-title", text: t("wizard.title") }),
        el("p", { class: "wizard-subtitle", text: t("wizard.subtitle") }),
      ]),
      closeBtn,
    ])
  );

  const body = el("div", { class: "wizard-body" });

  // Section 1: 代理模式选择
  const modeGrid = el("div", { class: "wizard-mode-grid", role: "radiogroup", "data-wizard-modes": "1" });
  for (const m of ["none", "cloudflare_quick", "cloudflare_named", "self_hosted"]) {
    const card = el(
      "button",
      {
        type: "button",
        class: "wizard-mode-card",
        role: "radio",
        "aria-checked": String(mode === m),
        "data-proxy-mode": m,
      },
      [
        el("span", { class: "wizard-mode-title", text: t(`wizard.mode.${m}.title`) }),
        el("span", { class: "wizard-mode-desc", text: t(`wizard.mode.${m}.desc`) }),
      ]
    );
    card.addEventListener("click", () => handlers.onWizardModeChange?.(m));
    modeGrid.append(card);
  }
  body.append(
    el("div", { class: "wizard-section" }, [
      el("h3", { class: "wizard-section-title", text: t("wizard.modeSection") }),
      modeGrid,
    ])
  );

  // Cloudflare 检测状态与安装指引
  if (isCloudflare) {
    const cf = wiz.cloudflared || state.desktopInfo?.cloudflared || { installed: false, installHint: "" };
    const cfBox = el("div", {
      class: "wizard-status-box",
      "data-tone": cf.installed ? "ok" : "warn",
      "data-wizard-cloudflared": cf.installed ? "installed" : "missing",
    });
    if (cf.installed) {
      const versionPart = cf.version ? ` (${cf.version})` : "";
      cfBox.append(
        el("div", {
          text: t("wizard.cloudflaredOk", { path: cf.executable || "cloudflared", version: versionPart }),
        })
      );
    } else {
      const recheckBtn = el("button", {
        type: "button",
        class: "btn btn-tonal",
        "data-action": "wizard-recheck-cloudflared",
        text: t("wizard.recheckCloudflared"),
      });
      recheckBtn.addEventListener("click", () => handlers.onWizardRecheckCloudflared?.());
      cfBox.append(
        el("div", { text: t("wizard.cloudflaredMissing") }),
        cf.installHint ? el("code", { class: "endpoint-code", text: cf.installHint }) : null,
        el("div", {}, [recheckBtn])
      );
    }
    body.append(cfBox);
  }

  // 自定义 HTTPS 域名 / Named Tunnel Token / 端口输入
  if (needsOrigin) {
    const originInput = el("input", {
      type: "text",
      class: "text-input",
      "data-wizard-field": "origin",
      placeholder: t("wizard.originPlaceholder"),
      value: wiz.origin || "",
    });
    originInput.addEventListener("input", () => handlers.onWizardFieldChange?.("origin", originInput.value));

    const fieldsWrap = el("div", { class: "wizard-section" }, [
      el("div", { class: "field" }, [
        el("label", { text: t("wizard.originLabel") }),
        originInput,
      ]),
    ]);

    if (mode === "cloudflare_named") {
      const tokenInput = el("input", {
        type: "password",
        class: "text-input",
        "data-wizard-field": "tunnel-token",
        placeholder: wiz.hasTunnelToken ? t("wizard.tokenSavedPlaceholder") : t("wizard.tokenPlaceholder"),
        value: wiz.tunnelToken || "",
      });
      tokenInput.addEventListener("input", () => handlers.onWizardFieldChange?.("tunnelToken", tokenInput.value));
      fieldsWrap.append(
        el("div", { class: "field" }, [
          el("label", { text: t("wizard.tokenLabel") }),
          tokenInput,
        ])
      );
    }

    const effectivePortNum = Number(wiz.effectivePort);
    const portPlaceholder =
      Number.isFinite(effectivePortNum) && effectivePortNum > 0
        ? t("wizard.portPlaceholder").replace("47645", String(effectivePortNum))
        : t("wizard.portPlaceholder");
    const portInput = el("input", {
      type: "number",
      class: "text-input",
      "data-wizard-field": "local-port",
      min: "1024",
      max: "65535",
      placeholder: portPlaceholder,
      value: wiz.localPort ? String(wiz.localPort) : "",
    });
    portInput.addEventListener("input", () => handlers.onWizardFieldChange?.("localPort", portInput.value));
    fieldsWrap.append(
      el("div", { class: "field" }, [
        el("label", { text: t("wizard.portLabel") }),
        portInput,
      ])
    );

    body.append(fieldsWrap);
  }

  // 自建反代 Nginx / Caddy 模板切换与一键复制
  if (mode === "self_hosted") {
    const tmplKind = wiz.templateKind === "caddy" ? "caddy" : "nginx";
    const copyTmplBtn = el("button", {
      type: "button",
      class: "btn btn-tonal",
      "data-action": "wizard-copy-template",
      disabled: !wiz.templateText,
      text: t("wizard.templateCopy"),
    });
    copyTmplBtn.addEventListener("click", () => handlers.onWizardCopyTemplate?.());

    const tmplSection = el("div", { class: "wizard-section", "data-wizard-templates": "1" }, [
      el("div", { class: "wizard-template-head" }, [
        el("h3", { class: "wizard-section-title", text: t("wizard.templateSection") }),
        copyTmplBtn,
      ]),
      renderSegmented({
        ariaLabel: t("wizard.templateSection"),
        dataControl: "wizard-template-kind",
        options: [
          { value: "nginx", label: "Nginx" },
          { value: "caddy", label: "Caddy" },
        ],
        value: tmplKind,
        disabled: false,
        onSelect: (k) => handlers.onWizardTemplateKindChange?.(k),
      }),
      el("div", { class: "wizard-status-box", "data-tone": "info", text: t("wizard.templateLogNote") }),
    ]);

    if (wiz.templateLoading) {
      tmplSection.append(el("p", { class: "control-hint", text: t("wizard.templateLoading") }));
    } else if (wiz.templateText) {
      tmplSection.append(el("pre", { class: "wizard-template-pre", "data-wizard-template-code": "1", text: wiz.templateText }));
    } else {
      tmplSection.append(
        el("p", {
          class: "control-hint",
          text: wiz.templateError || t("wizard.templateNeedOrigin"),
        })
      );
    }
    body.append(tmplSection);
  }

  // Section 2: 访问密钥（默认自动生成 256-bit，支持轮换或自定义粘贴）
  if (isRemote && !isOAuth) {
    const rotateCheck = el("input", {
      type: "checkbox",
      "data-wizard-field": "rotate-secret",
      checked: Boolean(wiz.rotateSecret),
    });
    rotateCheck.addEventListener("change", () => handlers.onWizardFieldChange?.("rotateSecret", rotateCheck.checked));

    const customSecretInput = el("input", {
      type: "text",
      class: "text-input",
      "data-wizard-field": "secret-token",
      placeholder: t("wizard.secretCustomPlaceholder"),
      value: wiz.secretToken || "",
    });
    customSecretInput.addEventListener("input", () => handlers.onWizardFieldChange?.("secretToken", customSecretInput.value));

    body.append(
      el("div", { class: "wizard-section", "data-wizard-secret": "1" }, [
        el("h3", { class: "wizard-section-title", text: t("wizard.secretSection") }),
        el("p", { class: "control-hint", text: t("wizard.secretAutoDesc") }),
        el("label", { class: "wizard-check-row" }, [
          rotateCheck,
          el("span", { text: t("wizard.secretRotateLabel") }),
        ]),
        el("div", { class: "field" }, [
          el("label", { text: t("wizard.secretCustomLabel") }),
          customSecretInput,
        ]),
      ])
    );
  }

  // Section 3: 公网 /healthz 连通性探活
  if (needsOrigin) {
    const probeBtn = el("button", {
      type: "button",
      class: "btn btn-tonal",
      "data-action": "wizard-probe",
      disabled: Boolean(wiz.probing),
      text: wiz.probing ? t("wizard.probing") : t("wizard.probeBtn"),
    });
    probeBtn.addEventListener("click", () => handlers.onWizardProbe?.());

    const probeSection = el("div", { class: "wizard-section", "data-wizard-probe": "1" }, [
      el("div", { class: "wizard-template-head" }, [
        el("h3", { class: "wizard-section-title", text: t("wizard.probeSection") }),
        probeBtn,
      ]),
    ]);

    if (wiz.probeResult) {
      const pr = wiz.probeResult;
      const box = el("div", {
        class: "wizard-status-box",
        "data-tone": pr.ok ? "ok" : "error",
        "data-wizard-probe-result": pr.ok ? "ok" : pr.status || "error",
      });
      if (pr.ok) {
        box.append(
          el("div", {
            text:
              pr.latencyMs != null
                ? t("wizard.probeOk", { status: pr.httpStatus ?? 200, latency: pr.latencyMs, url: pr.url })
                : t("wizard.probeOkNoLatency", { status: pr.httpStatus ?? 200, url: pr.url }),
          })
        );
      } else {
        box.append(
          el("div", {
            text: t("wizard.probeFailed", {
              status: pr.status || "error",
              detail: pr.detail || pr.error || t("panel.unknownError"),
            }),
          }),
          pr.hint ? el("div", { text: pr.hint }) : null
        );
      }
      probeSection.append(box);
    }
    body.append(probeSection);
  }

  // Section 4: 默认折叠的「高级安全选项」（OAuth 2.1 开关）
  if (isRemote) {
    const advDetails = el("details", {
      class: "wizard-advanced",
      "data-wizard-advanced": "1",
      open: Boolean(wiz.advancedOpen),
    });
    advDetails.addEventListener("toggle", () => handlers.onWizardAdvancedToggle?.(advDetails.open));

    const oauthCheck = el("input", {
      type: "checkbox",
      "data-wizard-field": "enable-oauth",
      checked: isOAuth,
    });
    oauthCheck.addEventListener("change", () =>
      handlers.onWizardFieldChange?.("remoteAuth", oauthCheck.checked ? "oauth" : "secret-url")
    );

    advDetails.append(
      el("summary", { text: t("wizard.advancedSummary") }),
      el("div", { class: "wizard-advanced-body" }, [
        el("label", { class: "wizard-check-row" }, [
          oauthCheck,
          el("span", { text: t("wizard.oauthToggle") }),
        ]),
        el("p", { class: "control-hint", text: t("wizard.oauthToggleDesc") }),
        isOAuth
          ? el("div", {
              class: "wizard-status-box",
              "data-tone": "warn",
              "data-wizard-oauth-hint": "1",
              text: t("wizard.oauthNextHint"),
            })
          : null,
      ])
    );
    body.append(advDetails);
  }

  if (wiz.error) {
    body.append(el("div", { class: "policy-notice", "data-tone": "error", "data-wizard-error": "1", text: wiz.error }));
  }

  dialog.append(body);

  const cancelBtn = el("button", {
    type: "button",
    class: "btn btn-ghost",
    "data-action": "wizard-cancel",
    disabled: Boolean(wiz.saving),
    text: t("wizard.cancel"),
  });
  cancelBtn.addEventListener("click", () => handlers.onCloseProxyWizard?.());

  const saveBtn = el("button", {
    type: "button",
    class: "btn btn-primary",
    "data-action": "wizard-save",
    disabled: Boolean(wiz.saving),
    text: wiz.saving ? t("wizard.saving") : t("wizard.save"),
  });
  saveBtn.addEventListener("click", () => handlers.onWizardSave?.());

  dialog.append(el("div", { class: "wizard-foot" }, [cancelBtn, saveBtn]));
  container.append(dialog);
}
