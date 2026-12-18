// Gemini Connect 主控制台（桌面伴侣与扩展侧边栏同构复用）

import * as defaultClient from "./client.js";
import { createSkillsPanel } from "./skills_panel.js";
import {
  applyDomI18n,
  getLang,
  getLangPref,
  loadCachedLangPref,
  onLangChange,
  setLangPref,
  syncLangFromDashboard,
  t,
} from "./i18n.js";
import {
  formatRemaining,
  isWindowsPlatform,
  renderActivityHubPanel,
  renderConnectPanel,
  renderProxyWizardModal,
  renderWorkspacesPanel,
  localPolicyConnection,
  workspaceConnections,
  pendingProjectConnector,
} from "./renderers.js";

export const TABS = Object.freeze(["connect", "workspaces", "skills", "activity"]);
const THEME_CYCLE = ["auto", "light", "dark"];
const LANG_CYCLE = ["auto", "en", "zh-CN"];

function sanitizeCommandPrefixes(list) {
  if (!Array.isArray(list)) return [];
  const seen = new Set();
  const out = [];
  for (const item of list) {
    if (typeof item !== "string") continue;
    const cleaned = item.trim();
    if (!cleaned || seen.has(cleaned)) continue;
    seen.add(cleaned);
    out.push(cleaned);
  }
  return out;
}

function supportsCommandPolicy(dash, raw = null) {
  return Boolean(
    dash?.capabilities?.command ||
      (raw && typeof raw === "object" && Object.prototype.hasOwnProperty.call(raw, "command"))
  );
}

function defaultPolicy(connectionId, project, installedPlugins = [], withCommand = false) {
  const tasks = {};
  for (const name of project?.tasks ?? []) tasks[name] = "deny";
  const plugins = {};
  for (const pl of installedPlugins) {
    if (pl?.permissionKey) plugins[pl.permissionKey] = "deny";
  }
  const base = {
    connectionId,
    read: "deny",
    write: "deny",
    delete: "deny",
    push: "deny",
    power: "deny",
    tasks,
    plugins,
  };
  if (withCommand) {
    base.command = "deny";
    base.commandAllowPrefixes = [];
  }
  return base;
}

function normalizePolicy(raw, connectionId, project, installedPlugins = [], withCommand = false) {
  const includeCommand = withCommand || Boolean(raw && Object.prototype.hasOwnProperty.call(raw, "command"));
  const base = defaultPolicy(connectionId, project, installedPlugins, includeCommand);
  if (!raw) return base;
  const pick = (v) => (v === "allow" || v === "ask" || v === "deny" ? v : "deny");
  const allowedTasks = new Set(project?.tasks ?? []);
  const tasks = { ...base.tasks };
  if (raw.tasks && typeof raw.tasks === "object") {
    for (const [k, v] of Object.entries(raw.tasks)) {
      if (allowedTasks.has(k)) tasks[k] = pick(v);
    }
  }
  const allowedPlugins = new Set(installedPlugins.map((pl) => pl?.permissionKey).filter(Boolean));
  const plugins = { ...base.plugins };
  if (raw.plugins && typeof raw.plugins === "object") {
    for (const [k, v] of Object.entries(raw.plugins)) {
      if (allowedPlugins.has(k)) plugins[k] = pick(v);
    }
  }
  const normalized = {
    connectionId: raw.connectionId || connectionId,
    read: pick(raw.read),
    write: pick(raw.write),
    delete: pick(raw.delete),
    push: pick(raw.push),
    power: pick(raw.power),
    tasks,
    plugins,
  };
  if (includeCommand) {
    normalized.command = pick(raw.command);
    normalized.commandAllowPrefixes = sanitizeCommandPrefixes(raw.commandAllowPrefixes);
  }
  return normalized;
}

function formatConfiguredPort(raw) {
  if (raw === null || raw === undefined || raw === "") return "";
  const num = Number(raw);
  return Number.isFinite(num) && num > 0 ? String(Math.trunc(num)) : "";
}

function createEmptyWizardState() {
  return {
    open: false,
    proxyMode: "none",
    origin: "",
    tunnelToken: "",
    hasTunnelToken: false,
    localPort: "",
    effectivePort: null,
    templateKind: "nginx",
    templateText: "",
    templateLoading: false,
    templateError: "",
    secretToken: "",
    rotateSecret: false,
    remoteAuth: "secret-url",
    advancedOpen: false,
    cloudflared: null,
    probing: false,
    probeResult: null,
    saving: false,
    error: "",
  };
}

export function createConsoleController({
  doc = globalThis.document,
  backend = defaultClient,
  isDesktop = defaultClient.IS_DESKTOP,
  isLive = defaultClient.IS_LIVE,
  confirmFn = null,
  clipboardWrite = null,
  enableTimers = true,
} = {}) {
  const $ = (id) => doc.getElementById(id);
  const skillsPanel = createSkillsPanel($("panel-skills"), backend);

  const state = {
    isDesktop: Boolean(isDesktop),
    activeTab: "connect",
    theme: "auto",
    loading: false,
    transportError: null,
    transportCode: null,
    dashboard: null,
    desktopInfo: null,
    alwaysOnTop: false,

    // Connect actions
    serviceBusy: false,
    cliBusy: false,
    autostartBusy: false,
    configBusy: false,
    rotateBusy: false,
    oauthPairDraft: "",
    oauthPairBusy: false,

    // Proxy wizard modal
    wizard: createEmptyWizardState(),

    // Workspaces & permissions
    selectedConnectionId: "",
    policyProjectId: "",
    connectionOverride: "",
    selectedProjectId: "",
    lastObservedDefaultProjectId: "",
    addWorkspaceOpen: false,
    addWorkspacePath: "",
    addWorkspaceName: "",
    addWorkspaceDefault: false,
    addWorkspaceError: "",
    addingWorkspace: false,
    removingProjectConfirmId: null,
    removingProjectId: null,
    settingDefaultProjectId: null,
    fineMatrixOpen: false,
    riskConfirm: null,
    policyDraft: null,
    policyBaseline: null,
    policyRevision: 0,
    policyDirty: false,
    policySaveState: "idle",
    policySaveMessage: "",
    policySaveCode: null,

    // Activity Hub
    approvals: [],
    approvalsUnsupported: false,
    approvalsError: null,
    approvalFilter: "pending",
    decidingIds: new Set(),
    allowChoiceById: new Map(),
    allowMenuItemId: null,
    stoppingCallIds: new Set(),

    noteDraft: "",
    noteMode: "note",
    noteCid: "*",
    noteSubmitting: false,
    cancellingNoteIds: new Set(),

    activities: [],
    activityNextCursor: null,
    activityUnsupported: false,
    activityError: null,
    loadingMoreActivity: false,
    expandedActivityIds: new Set(),
  };

  let pollTimer = null;
  let liveSyncTimer = null;
  let countdownTimer = null;
  let toastTimer = null;
  let unsubLang = null;
  let templateReqSeq = 0;

  function showToast(message, tone = "info") {
    const toast = $("toast");
    if (!toast) return;
    toast.textContent = message;
    toast.dataset.tone = tone;
    toast.hidden = false;
    clearTimeout(toastTimer);
    if (enableTimers) {
      toastTimer = setTimeout(() => {
        toast.hidden = true;
      }, 3200);
    }
  }

  async function copyTextWithFallback(text, successMsg) {
    const str = String(text ?? "");
    if (!str) return false;
    if (typeof clipboardWrite === "function") {
      try {
        await clipboardWrite(str);
        if (successMsg) showToast(successMsg);
        return true;
      } catch {}
    }
    if (state.isDesktop && typeof backend.copyDesktopText === "function") {
      try {
        const res = await backend.copyDesktopText(str);
        if (res?.ok) {
          if (successMsg) showToast(successMsg);
          return true;
        }
      } catch {}
    } else if (typeof backend.copyText === "function") {
      try {
        const res = await backend.copyText(str);
        if (res?.ok) {
          if (successMsg) showToast(successMsg);
          return true;
        }
      } catch {}
    }
    try {
      if (globalThis.navigator?.clipboard?.writeText) {
        await globalThis.navigator.clipboard.writeText(str);
        if (successMsg) showToast(successMsg);
        return true;
      }
    } catch {}
    showToast(t("connect.copyFailed"), "error");
    return false;
  }

  function renderLangButton() {
    const btn = $("lang-toggle");
    const label = $("lang-label");
    if (!btn || !label) return;
    const pref = getLangPref();
    const shortText = t(`lang.short.${pref}`);
    const currentName =
      pref === "auto"
        ? `${t("lang.auto")} (${t(`lang.short.${getLang()}`)})`
        : pref === "en"
          ? "English"
          : "简体中文";
    label.textContent = shortText;
    btn.title = t("lang.toggleTitle", { current: currentName });
  }

  function applyTheme(theme) {
    state.theme = theme;
    if (theme === "auto") {
      doc.documentElement?.removeAttribute?.("data-theme");
    } else {
      doc.documentElement?.setAttribute?.("data-theme", theme);
    }
    const label = t(`theme.${theme}`);
    const btn = $("theme-toggle");
    if (btn) {
      btn.title = t("topbar.themeTitle", { theme: label });
      btn.setAttribute("aria-label", t("topbar.themeTitle", { theme: label }));
    }
    const icon = $("theme-icon");
    if (icon) {
      icon.replaceChildren();
      const ns = "http://www.w3.org/2000/svg";
      const add = (tag, attrs) => {
        const node = doc.createElementNS ? doc.createElementNS(ns, tag) : doc.createElement(tag);
        for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
        icon.append(node);
      };
      if (theme === "dark") {
        add("path", { d: "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z" });
      } else if (theme === "light") {
        add("circle", { cx: "12", cy: "12", r: "4" });
        add("path", {
          d: "M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41",
        });
      } else {
        add("circle", { cx: "12", cy: "12", r: "8" });
        add("path", { d: "M12 4a8 8 0 0 1 0 16Z", fill: "currentColor", stroke: "none" });
      }
    }
    try {
      globalThis.localStorage?.setItem?.("gemini_connect_theme", theme);
    } catch {}
  }

  function syncPolicySelection(forceResetDraft = false) {
    const dash = state.dashboard;
    if (!dash) return;
    const installedPlugins = Array.isArray(dash.plugins) ? dash.plugins : [];

    const nextDefaultId = dash.projects.find((p) => p.isDefault)?.id ?? "";
    if (
      state.lastObservedDefaultProjectId &&
      nextDefaultId &&
      nextDefaultId !== state.lastObservedDefaultProjectId
    ) {
      state.selectedProjectId = nextDefaultId;
    }
    state.lastObservedDefaultProjectId = nextDefaultId;

    const project = dash.projects.find((p) => p.id === state.selectedProjectId) ??
      dash.projects.find((p) => p.isDefault) ?? dash.projects[0];
    const projectId = project?.id ?? "";
    const choices = project ? workspaceConnections(dash, projectId) : [];
    const local = project && localPolicyConnection(dash);
    const available = local ? [...choices, local] : choices;
    const sameProject = state.policyProjectId === projectId;
    const manual = sameProject && available.find((c) => c.id === state.connectionOverride);
    if (!manual) state.connectionOverride = "";
    const editing = sameProject && !forceResetDraft && (state.policyDirty || state.riskConfirm || state.policySaveState === "saving");
    const retained = editing && available.find((c) => c.id === state.selectedConnectionId);
    const localOnly = local && !dash.remoteEnabled && !choices.length &&
      !dash.connectors?.some(c => c.project === projectId);
    const automatic = localOnly ? local : pendingProjectConnector(dash, projectId, choices) ? null : choices[0];
    const connectionId = (manual || retained || automatic)?.id ??
      (project && dash.enforcement !== "active" ? "preview" : "");
    if (forceResetDraft) state.draftInvalidated = false;
    if (!sameProject || state.selectedConnectionId !== connectionId) {
      state.draftInvalidated = Boolean(editing && state.policyDirty && !retained);
      forceResetDraft = true;
      state.riskConfirm = null;
      state.policySaveState = "idle";
      state.policySaveMessage = "";
      state.policySaveCode = null;
    }
    state.policyProjectId = state.selectedProjectId = projectId;
    state.selectedConnectionId = connectionId;
    if (!connectionId) {
      state.policyDraft = null;
      state.policyBaseline = null;
      state.policyRevision = 0;
      state.policyDirty = false;
      return;
    }

    const matched = dash.policies.find(
      (entry) =>
        entry.projectId === state.selectedProjectId &&
        entry.policy?.connectionId === state.selectedConnectionId
    );

    const withCommand = supportsCommandPolicy(dash, matched?.policy);
    const serverPolicy = normalizePolicy(
      matched?.policy,
      state.selectedConnectionId,
      project,
      installedPlugins,
      withCommand
    );
    const serverRevision = matched?.revision ?? 0;

    if (forceResetDraft || !state.policyDirty || !state.policyDraft) {
      state.policyBaseline = JSON.stringify(serverPolicy);
      state.policyDraft = JSON.parse(state.policyBaseline);
      state.policyRevision = serverRevision;
      state.policyDirty = false;
      if (state.policySaveState === "error") {
        state.policySaveState = "idle";
        state.policySaveMessage = "";
        state.policySaveCode = null;
      }
    }
  }

  function updateDirtyFlag() {
    state.policyDirty = JSON.stringify(state.policyDraft) !== state.policyBaseline;
  }

  function updateHeaderAndBanners() {
    const pill = $("service-pill");
    const label = $("service-label");
    const banner = $("global-banner");
    const callout = $("pending-callout");
    const badge = $("badge-activity");
    const pinBtn = $("pin-toggle");

    if (pinBtn) {
      pinBtn.hidden = !state.isDesktop;
      if (state.isDesktop) {
        pinBtn.setAttribute("aria-pressed", String(Boolean(state.alwaysOnTop)));
        pinBtn.title = state.alwaysOnTop ? t("desktop.pinOnTitle") : t("desktop.pinOffTitle");
      }
    }

    if (!pill || !label || !banner || !callout || !badge) return;

    if (state.transportError && !state.isDesktop) {
      pill.dataset.state = "error";
      label.textContent = t("panel.disconnected");
      banner.hidden = true;
      callout.hidden = true;
      badge.hidden = true;
      return;
    }

    if (!state.dashboard && !state.desktopInfo) {
      pill.dataset.state = "loading";
      label.textContent = t("topbar.checking");
      banner.hidden = true;
      callout.hidden = true;
      badge.hidden = true;
      return;
    }

    const ready = state.dashboard?.service?.state === "ready";
    pill.dataset.state = ready ? "ready" : state.desktopInfo?.lifecycle === "error" ? "error" : "offline";
    label.textContent = ready ? t("panel.online") : t("panel.offline");

    if (!ready) {
      if (state.desktopInfo?.lifecycle === "running") {
        banner.dataset.tone = "warn";
        banner.textContent = t("panel.serviceNotReadyBanner");
        banner.hidden = false;
      } else {
        banner.hidden = true;
      }
    } else if (state.dashboard?.enforcement === "not_installed") {
      banner.dataset.tone = "warn";
      banner.textContent = t("panel.readonlyBanner");
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }

    const livePending = state.approvalsUnsupported
      ? state.dashboard?.pendingCount ?? 0
      : state.approvals.filter((x) => x.status === "pending").length;
    const liveRunning =
      (state.dashboard?.activeCalls?.length ?? 0) +
      state.approvals.filter((x) => x.status === "running").length;

    if (livePending > 0) {
      badge.textContent = String(livePending);
      badge.hidden = false;
    } else {
      badge.hidden = true;
    }

    if (livePending > 0 && state.activeTab !== "activity") {
      const calloutText = $("pending-callout-text");
      if (calloutText) calloutText.textContent = t("panel.calloutPendingCount", { count: livePending });
      callout.hidden = false;
    } else if (liveRunning > 0 && state.activeTab !== "activity") {
      const calloutText = $("pending-callout-text");
      if (calloutText) calloutText.textContent = t("panel.calloutRunningCount", { count: liveRunning });
      callout.hidden = false;
    } else {
      callout.hidden = true;
    }
  }

  function renderWizard() {
    const host = $("wizard-modal");
    if (!host) return;
    const active = doc.activeElement;
    const activeField = active?.getAttribute?.("data-wizard-field") || "";
    const selStart = activeField ? active.selectionStart : null;
    const selEnd = activeField ? active.selectionEnd : null;
    renderProxyWizardModal(host, state, handlers);
    if (activeField && state.wizard.open) {
      const next = host.querySelector?.(`[data-wizard-field="${activeField}"]`);
      if (next && !next.disabled) {
        next.focus?.();
        if (selStart !== null && selEnd !== null) {
          try {
            next.setSelectionRange?.(selStart, selEnd);
          } catch {}
        }
      }
    }
  }

  function renderAll() {
    const activeEl = doc.activeElement;
    const connectEl = $("panel-connect");
    const workspacesEl = $("panel-workspaces");
    const activityEl = $("panel-activity");
    const panelEls = [connectEl, workspacesEl, activityEl].filter(Boolean);
    const activePanel = activeEl ? panelEls.find((p) => p === activeEl || p.contains?.(activeEl)) : null;
    const keepNoteFocus =
      activeEl?.dataset?.noteInput === "1" || activeEl?.getAttribute?.("data-note-input") === "1";
    const activeDataField =
      !keepNoteFocus && activePanel
        ? activeEl?.getAttribute?.("data-field") || activeEl?.dataset?.field || ""
        : "";
    const keepSelector = keepNoteFocus
      ? '[data-note-input="1"]'
      : activeDataField && /^[a-zA-Z0-9_-]+$/.test(activeDataField)
        ? `[data-field="${activeDataField}"]`
        : "";
    const selStart =
      keepSelector && typeof activeEl?.selectionStart === "number" ? activeEl.selectionStart : null;
    const selEnd =
      keepSelector && typeof activeEl?.selectionEnd === "number" ? activeEl.selectionEnd : null;

    updateHeaderAndBanners();
    if (connectEl) renderConnectPanel(connectEl, state, handlers);
    if (workspacesEl) renderWorkspacesPanel(workspacesEl, state, handlers);
    if (state.activeTab === "skills") skillsPanel.sync(state);
    if (activityEl) renderActivityHubPanel(activityEl, state, handlers);
    renderWizard();

    if (keepSelector && (!activePanel || !activePanel.hidden)) {
      const nextInput = activePanel?.querySelector?.(keepSelector) ?? doc.querySelector?.(keepSelector);
      if (nextInput && !nextInput.disabled) {
        nextInput.focus?.();
        if (selStart !== null && selEnd !== null) {
          try {
            nextInput.setSelectionRange?.(selStart, selEnd);
          } catch {}
        }
      }
    }
  }

  function setActiveTab(tabName, moveFocus = false) {
    if (!TABS.includes(tabName)) return;
    const prevTab = state.activeTab;
    state.activeTab = tabName;
    if (prevTab !== tabName && (prevTab === "workspaces" || tabName === "workspaces")) {
      state.riskConfirm = null;
    }
    for (const name of TABS) {
      const btn = $(`tab-${name}`);
      const panel = $(`panel-${name}`);
      const active = name === tabName;
      if (btn) {
        btn.setAttribute("aria-selected", String(active));
        btn.tabIndex = active ? 0 : -1;
        if (active && moveFocus) btn.focus?.();
      }
      if (panel) panel.hidden = !active;
    }
    if (tabName === "workspaces") {
      const elNode = $("panel-workspaces");
      if (elNode) renderWorkspacesPanel(elNode, state, handlers);
    } else if (tabName === "skills") {
      skillsPanel.sync(state, { open: true });
    } else if (tabName === "connect") {
      const elNode = $("panel-connect");
      if (elNode) renderConnectPanel(elNode, state, handlers);
    } else if (tabName === "activity") {
      const elNode = $("panel-activity");
      if (elNode) renderActivityHubPanel(elNode, state, handlers);
    }
    updateHeaderAndBanners();
  }

  function ensureRunningPoll() {
    if (!enableTimers) return;
    const hasRunning =
      state.approvals.some((item) => item.status === "running") ||
      (state.dashboard?.activeCalls?.length ?? 0) > 0;
    if (hasRunning && !pollTimer) {
      pollTimer = setInterval(async () => {
        try {
          const [appRes, actRes, dash] = await Promise.all([
            backend.listApprovals(),
            backend.listActivity(null),
            backend.getDashboard(),
          ]);
          state.dashboard = defaultClient.normalizeDashboard(dash);
          state.approvals = appRes.items ?? [];
          state.approvalsUnsupported = Boolean(appRes.unsupported);
          state.activities = actRes.items ?? [];
          state.activityNextCursor = actRes.nextCursor ?? null;
          state.activityUnsupported = Boolean(actRes.unsupported);
          syncPolicySelection(false);
          renderAll();
          const stillRunning =
            state.approvals.some((item) => item.status === "running") ||
            (state.dashboard?.activeCalls?.length ?? 0) > 0;
          if (!stillRunning) {
            clearInterval(pollTimer);
            pollTimer = null;
          }
        } catch {
          clearInterval(pollTimer);
          pollTimer = null;
        }
      }, 1200);
    } else if (!hasRunning && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function refreshWizardTemplate() {
    const wiz = state.wizard;
    if (!wiz.open || wiz.proxyMode !== "self_hosted") return;
    const seq = ++templateReqSeq;
    const targetOrigin = (wiz.origin || "").trim() || "https://mcp.example.com";
    const rawPort = String(wiz.localPort ?? "").trim();
    const parsedPort = rawPort ? Number.parseInt(rawPort, 10) : null;
    const previewPort = Number.isFinite(parsedPort)
      ? parsedPort
      : Number.isFinite(Number(wiz.effectivePort)) && Number(wiz.effectivePort) > 0
        ? Number(wiz.effectivePort)
        : null;
    wiz.templateLoading = true;
    wiz.templateError = "";
    renderWizard();
    const isCurrent = () =>
      seq === templateReqSeq && state.wizard === wiz && state.wizard.open && state.wizard.proxyMode === "self_hosted";
    try {
      const fn = backend.renderProxyTemplate;
      if (typeof fn !== "function") {
        if (!isCurrent()) return;
        wiz.templateText = "";
        wiz.templateError = t("wizard.templateNeedOrigin");
      } else {
        const res = await fn.call(backend, wiz.templateKind, targetOrigin, previewPort);
        if (!isCurrent()) return;
        if (res?.ok && res.template) {
          wiz.templateText = res.template;
          wiz.templateError = "";
        } else {
          wiz.templateText = "";
          wiz.templateError = res?.error || t("wizard.templateNeedOrigin");
        }
      }
    } catch (err) {
      if (!isCurrent()) return;
      wiz.templateText = "";
      wiz.templateError = err?.message || t("wizard.templateNeedOrigin");
    } finally {
      if (isCurrent()) {
        wiz.templateLoading = false;
        renderWizard();
      }
    }
  }

  async function openProxyWizard() {
    const wiz = createEmptyWizardState();
    wiz.open = true;
    const info = state.desktopInfo;
    if (info) {
      wiz.proxyMode = info.proxyMode || info.config?.proxy_mode || "none";
      wiz.origin = info.config?.origin || info.origin || "";
      wiz.hasTunnelToken = Boolean(info.remoteChannel?.hasTunnelToken || info.config?.has_tunnel_token);
      wiz.localPort = formatConfiguredPort(info.config?.local_port);
      const fallbackEffPort = info.localChannel?.port ?? state.dashboard?.service?.port;
      wiz.effectivePort =
        fallbackEffPort != null && Number.isFinite(Number(fallbackEffPort)) && Number(fallbackEffPort) > 0
          ? Number(fallbackEffPort)
          : null;
      wiz.remoteAuth = info.authMode || info.config?.remote_auth || "secret-url";
      wiz.cloudflared = info.cloudflared || null;
      wiz.advancedOpen = false;
    }
    state.wizard = wiz;
    renderWizard();

    if (typeof backend.getProxyWizardState === "function") {
      try {
        const res = await backend.getProxyWizardState();
        if (res?.ok && state.wizard === wiz && state.wizard.open) {
          state.wizard.proxyMode = res.proxyMode || res.config?.proxy_mode || state.wizard.proxyMode;
          state.wizard.origin = res.origin || res.config?.origin || state.wizard.origin;
          state.wizard.hasTunnelToken = Boolean(res.hasTunnelToken || res.config?.has_tunnel_token);
          if (res.config && Object.prototype.hasOwnProperty.call(res.config, "local_port")) {
            state.wizard.localPort = formatConfiguredPort(res.config.local_port);
          }
          if (res.effectivePort != null && Number.isFinite(Number(res.effectivePort)) && Number(res.effectivePort) > 0) {
            state.wizard.effectivePort = Number(res.effectivePort);
          }
          state.wizard.remoteAuth = res.remoteAuth || res.config?.remote_auth || "secret-url";
          state.wizard.cloudflared = res.cloudflared || state.wizard.cloudflared;
          renderWizard();
        }
      } catch {}
    }

    if (state.wizard === wiz && state.wizard.open && state.wizard.proxyMode === "self_hosted") {
      await refreshWizardTemplate();
    }
  }

  function closeProxyWizard() {
    templateReqSeq += 1;
    state.wizard = createEmptyWizardState();
    renderWizard();
  }

  async function refreshAll(resetDraft = false, silent = false) {
    if (state.loading) return;
    state.loading = true;
    const refreshBtn = $("refresh-btn");
    const pill = $("service-pill");
    const label = $("service-label");
    if (!silent) {
      if (refreshBtn) refreshBtn.disabled = true;
      if (pill) pill.dataset.state = "loading";
      if (label) label.textContent = t("topbar.refreshing");
    }

    try {
      const [rawDash, deskInfo] = await Promise.all([
        backend.getDashboard(),
        state.isDesktop && typeof backend.getDesktopInfo === "function"
          ? backend.getDesktopInfo().catch(() => null)
          : Promise.resolve(null),
      ]);
      const dash = defaultClient.normalizeDashboard(rawDash);
      if (deskInfo) {
        state.desktopInfo = deskInfo;
        if (typeof deskInfo.alwaysOnTop === "boolean") state.alwaysOnTop = deskInfo.alwaysOnTop;
      }
      if (dash?.uiLanguage) {
        syncLangFromDashboard(dash.uiLanguage);
      }
      state.dashboard = dash;
      state.transportError = null;
      state.transportCode = null;

      const [appRes, actRes] = await Promise.all([
        backend.listApprovals().catch((err) => ({ items: [], error: err })),
        backend.listActivity(null).catch((err) => ({ items: [], nextCursor: null, error: err })),
      ]);

      state.approvals = appRes.items ?? [];
      state.approvalsUnsupported = Boolean(appRes.unsupported);
      state.approvalsError =
        appRes.error && dash.enforcement === "active" && dash.service?.state === "ready"
          ? appRes.error.message || t("panel.fetchApprovalsFailed")
          : null;
      const freshActivities = actRes.items ?? [];
      if (silent && state.activities.length > freshActivities.length && state.activeTab === "activity") {
        const seen = new Set(freshActivities.map((a) => a.id));
        state.activities = [...freshActivities, ...state.activities.filter((a) => !seen.has(a.id))];
      } else {
        state.activities = freshActivities;
        state.activityNextCursor = actRes.nextCursor ?? null;
      }
      state.activityUnsupported = Boolean(actRes.unsupported);
      state.activityError =
        actRes.error && dash.enforcement === "active" && dash.service?.state === "ready"
          ? actRes.error.message || t("panel.fetchActivityFailed")
          : null;

      syncPolicySelection(resetDraft);
      if (state.activeTab === "skills" && !silent) skillsPanel.sync(state, { refresh: true });
      ensureRunningPoll();
    } catch (error) {
      state.transportError = error?.message || t("panel.transportError");
      state.transportCode = error?.code || "transport";
      state.dashboard = null;
      state.approvals = [];
      state.activities = [];
      state.activityNextCursor = null;
      if (state.isDesktop && typeof backend.getDesktopInfo === "function") {
        state.desktopInfo = await backend.getDesktopInfo().catch(() => state.desktopInfo);
      }
    } finally {
      state.loading = false;
      if (!silent && refreshBtn) refreshBtn.disabled = false;
      renderAll();
    }
  }

  function focusCheckedRadio(key) {
    const labelMap = {
      read: t("perm.readName"),
      write: t("perm.writeName"),
      command: t("perm.cmdName"),
      delete: t("perm.deleteName"),
      push: t("perm.pushName"),
      power: t("perm.powerName"),
    };
    const aria = t("tri.aria", { label: labelMap[key] ?? key });
    const escapeCss = globalThis.CSS?.escape ? (v) => globalThis.CSS.escape(v) : (v) => v.replace(/"/g, '\\"');
    const group = doc.querySelector?.(`[role="radiogroup"][aria-label="${escapeCss(aria)}"]`);
    const checked = group?.querySelector?.('[role="radio"][aria-checked="true"]');
    checked?.focus?.();
  }

  const handlers = {
    onRefreshAll() {
      return refreshAll(true);
    },

    async onCopyText(text, successMsg) {
      return copyTextWithFallback(text, successMsg);
    },

    async onCopyConnectorUrl(projectId) {
      try {
        const res = await backend.getConnectorUrl(projectId);
        const url = String(res?.url || "");
        if (!url) {
          showToast(t("connect.remoteEndpointUnavailable"), "error");
          return;
        }
        await copyTextWithFallback(url, t("connect.connectorCopyDone"));
      } catch (err) {
        showToast(err?.message || t("connect.copyFailed"), "error");
      }
    },

    // --- Connect view handlers ---
    async onStartService() {
      if (state.serviceBusy) return;
      state.serviceBusy = true;
      renderAll();
      try {
        const fn = backend.startDesktopService || backend.startService;
        const res = await fn.call(backend);
        if (res?.ok) {
          showToast(t("connect.serviceStarted"));
          await refreshAll(true);
        } else {
          showToast(res?.error || t("connect.serviceStartFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.serviceStartFailed"), "error");
      } finally {
        state.serviceBusy = false;
        renderAll();
      }
    },

    async onStopService() {
      if (state.serviceBusy) return;
      state.serviceBusy = true;
      renderAll();
      try {
        const fn = backend.stopDesktopService || backend.stopService;
        const res = await fn.call(backend);
        if (res?.ok) {
          showToast(t("connect.serviceStoppedToast"));
          await refreshAll(true);
        } else {
          showToast(res?.error || t("connect.serviceStopFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.serviceStopFailed"), "error");
      } finally {
        state.serviceBusy = false;
        renderAll();
      }
    },

    async onRestartService() {
      if (state.serviceBusy) return;
      state.serviceBusy = true;
      renderAll();
      try {
        const fn = backend.restartDesktopService || backend.restartService;
        const res = await fn.call(backend);
        if (res?.ok) {
          showToast(t("connect.serviceRestarted"));
          await refreshAll(true);
        } else {
          showToast(res?.error || t("connect.serviceStartFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.serviceStartFailed"), "error");
      } finally {
        state.serviceBusy = false;
        renderAll();
      }
    },

    async onOpenSkillFolder() {
      if (typeof backend.openSkillFolder !== "function") return;
      const res = await backend.openSkillFolder();
      if (!res?.ok) showToast(res?.error || t("connect.openSkillFailed"), "error");
    },

    async onInstallCliIntegration() {
      if (state.cliBusy || typeof backend.installCliIntegration !== "function") return;
      state.cliBusy = true;
      renderAll();
      try {
        const res = await backend.installCliIntegration();
        if (res?.ok) {
          showToast(t("connect.localInstallDone"));
          await refreshAll(false, true);
        } else {
          showToast(res?.error || t("connect.localInstallFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.localInstallFailed"), "error");
      } finally {
        state.cliBusy = false;
        renderAll();
      }
    },

    async onUninstallCliIntegration() {
      if (state.cliBusy || typeof backend.uninstallCliIntegration !== "function") return;
      state.cliBusy = true;
      renderAll();
      try {
        const res = await backend.uninstallCliIntegration();
        if (res?.ok) {
          showToast(t("connect.localUninstallDone"));
          await refreshAll(false, true);
        } else {
          showToast(res?.error || t("connect.localUninstallFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.localUninstallFailed"), "error");
      } finally {
        state.cliBusy = false;
        renderAll();
      }
    },

    async onSetLocalCliApproval(mode) {
      if (state.configBusy) return;
      state.configBusy = true;
      renderAll();
      try {
        let res;
        if (state.isDesktop && typeof backend.setLocalCliApproval === "function") {
          res = await backend.setLocalCliApproval(mode);
        } else if (typeof backend.updateConfig === "function") {
          await backend.updateConfig({ local_cli_approval: mode });
          res = { ok: true };
        }
        if (res?.ok !== false) {
          showToast(t("connect.localApprovalSaved"));
          await refreshAll(false, true);
        } else {
          showToast(res?.error || t("connect.localApprovalFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.localApprovalFailed"), "error");
      } finally {
        state.configBusy = false;
        renderAll();
      }
    },

    async onToggleAutostart(enable) {
      if (state.autostartBusy) return;
      state.autostartBusy = true;
      renderAll();
      try {
        const fn = enable ? backend.installAutostart : backend.uninstallAutostart;
        const res = await fn.call(backend);
        if (res?.ok) {
          const win = isWindowsPlatform();
          const key = enable
            ? win
              ? "connect.autostartEnabledToastWindows"
              : "connect.autostartEnabledToast"
            : win
              ? "connect.autostartDisabledToastWindows"
              : "connect.autostartDisabledToast";
          showToast(t(key));
          await refreshAll(false, true);
        } else {
          showToast(res?.error || t("connect.autostartFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.autostartFailed"), "error");
      } finally {
        state.autostartBusy = false;
        renderAll();
      }
    },

    async onSetWebFileCards(mode) {
      if (state.configBusy) return;
      state.configBusy = true;
      renderAll();
      try {
        let res;
        if (state.isDesktop && typeof backend.setWebFileCards === "function") {
          res = await backend.setWebFileCards(mode);
        } else if (typeof backend.updateConfig === "function") {
          await backend.updateConfig({ web_file_cards: mode });
          res = { ok: true };
        }
        if (res?.ok !== false) {
          showToast(t("connect.webFileCardsSaved"));
          await refreshAll(false, true);
        } else {
          showToast(res?.error || t("connect.webFileCardsFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.webFileCardsFailed"), "error");
      } finally {
        state.configBusy = false;
        renderAll();
      }
    },

    async onSetAutoContinue(enabled) {
      if (state.configBusy) return;
      state.configBusy = true;
      renderAll();
      try {
        if (typeof backend.updateConfig === "function") {
          await backend.updateConfig({ auto_continue: Boolean(enabled) });
        }
        showToast(t("connect.autoContinueSaved"));
        await refreshAll(false, true);
      } catch (err) {
        showToast(err?.message || t("connect.autoContinueFailed"), "error");
      } finally {
        state.configBusy = false;
        renderAll();
      }
    },

    async onSetAutoContinueMax(value) {
      if (state.configBusy) return;
      const max = Number(value);
      if (!Number.isInteger(max) || max < 1 || max > 20) return;
      state.configBusy = true;
      renderAll();
      try {
        if (typeof backend.updateConfig === "function") {
          await backend.updateConfig({ auto_continue_max: max });
        }
        showToast(t("connect.autoContinueSaved"));
        await refreshAll(false, true);
      } catch (err) {
        showToast(err?.message || t("connect.autoContinueFailed"), "error");
      } finally {
        state.configBusy = false;
        renderAll();
      }
    },

    async onRotateRemoteSecret() {
      if (state.rotateBusy) return;
      const ask = confirmFn || (typeof globalThis.confirm === "function" ? globalThis.confirm : null);
      if (ask && !ask(t("connect.rotateConfirm"))) return;
      state.rotateBusy = true;
      renderAll();
      try {
        const fn = backend.rotateRemoteSecret || backend.rotateSecretUrl;
        const res = await fn.call(backend);
        if (res?.ok) {
          showToast(res.message || t("connect.rotateDone"));
          await refreshAll(true);
        } else {
          showToast(res?.error || t("connect.rotateFailed"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.rotateFailed"), "error");
      } finally {
        state.rotateBusy = false;
        renderAll();
      }
    },

    onOAuthPairDraftChange(val) {
      state.oauthPairDraft = val;
    },

    async onApproveOAuthLink(raw) {
      const cleaned = String(raw ?? state.oauthPairDraft ?? "").trim();
      if (!cleaned) {
        showToast(t("connect.oauthEmpty"), "error");
        return;
      }
      if (state.oauthPairBusy) return;
      state.oauthPairBusy = true;
      renderAll();
      try {
        const res = await backend.approveLink(cleaned);
        if (res?.ok) {
          state.oauthPairDraft = "";
          showToast(res.message || t("connect.oauthApproved"));
          await refreshAll(true);
        } else {
          showToast(res?.error || t("connect.oauthInvalid"), "error");
        }
      } catch (err) {
        showToast(err?.message || t("connect.oauthFailed"), "error");
      } finally {
        state.oauthPairBusy = false;
        renderAll();
      }
    },

    // --- Proxy Setup Wizard handlers ---
    onOpenProxyWizard() {
      return openProxyWizard();
    },

    onCloseProxyWizard() {
      closeProxyWizard();
    },

    async onWizardModeChange(mode) {
      templateReqSeq += 1;
      state.wizard.proxyMode = mode;
      state.wizard.templateLoading = false;
      state.wizard.error = "";
      state.wizard.probeResult = null;
      renderWizard();
      if (mode === "self_hosted") {
        await refreshWizardTemplate();
      } else if ((mode === "cloudflare_quick" || mode === "cloudflare_named") && !state.wizard.cloudflared) {
        await handlers.onWizardRecheckCloudflared();
      }
    },

    onWizardFieldChange(field, value) {
      state.wizard[field] = value;
      state.wizard.error = "";
      if (field === "rotateSecret" || field === "remoteAuth") {
        if (field === "remoteAuth") {
          state.wizard.advancedOpen = true;
        }
        renderWizard();
      } else if (
        state.wizard.proxyMode === "self_hosted" &&
        (field === "origin" || field === "localPort") &&
        /^https:\/\/[a-zA-Z0-9.-]+(?::\d{1,5})?\/?$/.test(String(state.wizard.origin ?? "").trim())
      ) {
        refreshWizardTemplate();
      }
    },

    onWizardAdvancedToggle(isOpen) {
      state.wizard.advancedOpen = Boolean(isOpen);
    },

    async onWizardTemplateKindChange(kind) {
      state.wizard.templateKind = kind === "caddy" ? "caddy" : "nginx";
      await refreshWizardTemplate();
    },

    async onWizardCopyTemplate() {
      if (!state.wizard.templateText) return;
      await copyTextWithFallback(state.wizard.templateText, t("wizard.templateCopied"));
    },

    async onWizardRecheckCloudflared() {
      if (typeof backend.checkCloudflared !== "function") return;
      try {
        const res = await backend.checkCloudflared();
        if (res) {
          state.wizard.cloudflared = res;
          renderWizard();
        }
      } catch {}
    },

    async onWizardProbe() {
      const origin = String(state.wizard.origin ?? "").trim();
      if (!origin) {
        state.wizard.probeResult = {
          ok: false,
          status: "invalid_origin",
          detail: t("wizard.probeNeedOrigin"),
          hint: t("wizard.probeNeedOrigin"),
        };
        renderWizard();
        return;
      }
      if (state.wizard.probing || typeof backend.probeProxyOrigin !== "function") return;
      state.wizard.probing = true;
      state.wizard.error = "";
      renderWizard();
      try {
        state.wizard.probeResult = await backend.probeProxyOrigin(origin);
      } catch (err) {
        state.wizard.probeResult = {
          ok: false,
          status: "error",
          detail: err?.message || t("panel.unknownError"),
          hint: "",
        };
      } finally {
        state.wizard.probing = false;
        renderWizard();
      }
    },

    async onWizardSave() {
      if (state.wizard.saving || typeof backend.saveProxyWizard !== "function") return;
      const wiz = state.wizard;
      const rawPort = String(wiz.localPort ?? "").trim();
      const parsedPort = rawPort ? Number.parseInt(rawPort, 10) : null;
      const payload = {
        proxyMode: wiz.proxyMode,
        origin: String(wiz.origin ?? "").trim(),
        tunnelToken: String(wiz.tunnelToken ?? "").trim(),
        remoteAuth: wiz.remoteAuth || "secret-url",
        secretToken: String(wiz.secretToken ?? "").trim() || null,
        rotateSecret: Boolean(wiz.rotateSecret && !String(wiz.secretToken ?? "").trim()),
        localPort: Number.isFinite(parsedPort) ? parsedPort : null,
        templateKind: wiz.proxyMode === "self_hosted" ? wiz.templateKind : null,
        restartIfRunning: true,
      };
      wiz.saving = true;
      wiz.error = "";
      renderWizard();
      try {
        const res = await backend.saveProxyWizard(payload);
        if (res?.ok) {
          closeProxyWizard();
          showToast(t("wizard.savedToast"));
          await refreshAll(true);
        } else {
          wiz.error = res?.error || t("wizard.saveFailed");
          renderWizard();
        }
      } catch (err) {
        wiz.error = err?.message || t("wizard.saveFailed");
        renderWizard();
      } finally {
        if (state.wizard.open) {
          state.wizard.saving = false;
          renderWizard();
        }
      }
    },

    // --- Workspaces & Permissions handlers ---
    async onRequestAddWorkspace() {
      if (state.isDesktop && typeof backend.pickFolderAndAdd === "function") {
        state.addingWorkspace = true;
        renderAll();
        try {
          const res = await backend.pickFolderAndAdd();
          if (res?.cancelled) return;
          if (res?.ok) {
            showToast(t("workspaces.addedToast", { target: res.projectId || res.path }));
            if (res.projectId) state.selectedProjectId = res.projectId;
            await refreshAll(true);
            return;
          }
          showToast(res?.error || t("workspaces.addFailed"), "error");
        } catch (err) {
          showToast(err?.message || t("workspaces.addFailed"), "error");
        } finally {
          state.addingWorkspace = false;
          renderAll();
        }
        return;
      }
      state.addWorkspaceOpen = !state.addWorkspaceOpen;
      state.addWorkspaceError = "";
      state.addWorkspaceDefault = (state.dashboard?.projects?.length ?? 0) === 0;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onAddWorkspaceFieldChange(field, value) {
      if (field === "path") state.addWorkspacePath = value;
      else if (field === "name") state.addWorkspaceName = value;
      else if (field === "makeDefault") state.addWorkspaceDefault = Boolean(value);
      state.addWorkspaceError = "";
    },

    onCancelAddWorkspace() {
      state.addWorkspaceOpen = false;
      state.addWorkspaceError = "";
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    async onSubmitAddWorkspace() {
      if (state.addingWorkspace) return;
      state.addingWorkspace = true;
      state.addWorkspaceError = "";
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      try {
        const res = await backend.addWorkspace(
          state.addWorkspacePath,
          state.addWorkspaceName,
          state.addWorkspaceDefault
        );
        state.addWorkspaceOpen = false;
        state.addWorkspacePath = "";
        state.addWorkspaceName = "";
        state.addWorkspaceError = "";
        if (res?.id || res?.projectId) state.selectedProjectId = res.id || res.projectId;
        showToast(t("workspaces.addedToast", { target: res?.id || res?.projectId || res?.path || "" }));
        await refreshAll(true);
      } catch (err) {
        state.addWorkspaceError = err?.message || t("workspaces.addFailed");
        renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      } finally {
        state.addingWorkspace = false;
        renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      }
    },

    onRequestRemoveProject(projectId) {
      state.removingProjectConfirmId = projectId || null;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onCancelRemoveProject() {
      state.removingProjectConfirmId = null;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    async onConfirmRemoveProject(projectId) {
      const targetId = String(projectId ?? "").trim();
      if (!targetId || state.removingProjectId || state.settingDefaultProjectId) return;
      state.removingProjectId = targetId;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      try {
        const res = await backend.removeWorkspace(targetId);
        state.removingProjectConfirmId = null;
        state.removingProjectId = null;
        if (state.selectedProjectId === targetId) {
          state.selectedProjectId = typeof res?.defaultProjectId === "string" ? res.defaultProjectId : "";
        }
        await refreshAll(true);
        showToast(t("panel.workspaceRemoved", { id: targetId }));
      } catch (error) {
        state.removingProjectId = null;
        renderWorkspacesPanel($("panel-workspaces"), state, handlers);
        showToast(error?.message || t("panel.workspaceRemoveFailed"), "error");
      }
    },

    async onSetDefaultProject(projectId) {
      const targetId = String(projectId ?? "").trim();
      if (!targetId || state.settingDefaultProjectId || state.removingProjectId) return;
      state.settingDefaultProjectId = targetId;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      try {
        await backend.setDefaultWorkspace(targetId);
        state.selectedProjectId = targetId;
        state.lastObservedDefaultProjectId = targetId;
        await refreshAll(true);
        const dash = state.dashboard;
        if (dash && !state.transportError) {
          for (const p of dash.projects ?? []) {
            p.isDefault = p.id === targetId;
          }
          const hasPolicy = (dash.policies ?? []).some(
            (entry) =>
              entry.projectId === targetId &&
              (!state.selectedConnectionId || entry.policy?.connectionId === state.selectedConnectionId)
          );
          showToast(
            t(hasPolicy ? "panel.workspaceDefaultSet" : "panel.workspaceDefaultSetNeedPreset", { id: targetId })
          );
        } else {
          showToast(t("panel.workspaceDefaultSet", { id: targetId }));
        }
      } catch (error) {
        showToast(error?.message || t("panel.workspaceDefaultFailed"), "error");
      } finally {
        state.settingDefaultProjectId = null;
        renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      }
    },

    onSelectPolicyChannel(channel) {
      const local = localPolicyConnection(state.dashboard);
      if (!local || !["local", "remote"].includes(channel)) return;
      state.connectionOverride = channel === "local" ? local.id : "";
      syncPolicySelection(true);
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onSelectConnection(connectionId) {
      const choices = workspaceConnections(state.dashboard, state.selectedProjectId);
      if (!choices.some((c) => c.id === connectionId)) return;
      state.connectionOverride = connectionId;
      syncPolicySelection(true);
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onSelectProject(projectId) {
      state.selectedProjectId = projectId;
      state.riskConfirm = null;
      state.policySaveState = "idle";
      state.policySaveMessage = "";
      state.policySaveCode = null;
      syncPolicySelection(true);
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onRequestFullTrust() {
      state.riskConfirm = { checked: false };
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onCancelRiskConfirm() {
      state.riskConfirm = null;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onToggleRiskChecked(checked) {
      if (!state.riskConfirm) return;
      state.riskConfirm.checked = Boolean(checked);
    },

    async onConfirmFullTrust() {
      if (!state.riskConfirm?.checked) return;
      state.riskConfirm = null;
      await handlers.onApplyPreset("full_trust");
    },

    async onApplyPreset(presetId) {
      const dash = state.dashboard;
      if (!dash || !state.selectedProjectId || !state.selectedConnectionId) return;
      const { selectedProjectId, selectedConnectionId } = state;
      if (dash.enforcement !== "active") {
        state.policySaveState = "error";
        state.policySaveCode = "unavailable";
        state.policySaveMessage = t("perm.rulesUnavailableNotice");
        renderWorkspacesPanel($("panel-workspaces"), state, handlers);
        showToast(state.policySaveMessage, "error");
        return;
      }
      state.policySaveState = "saving";
      state.policySaveMessage = "";
      state.policySaveCode = null;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      try {
        const saved = await backend.applyPermissionPreset(
          selectedProjectId, selectedConnectionId, presetId, state.policyRevision
        );
        if (state.selectedProjectId !== selectedProjectId || state.selectedConnectionId !== selectedConnectionId) {
          await refreshAll(false, true);
          return;
        }
        state.policyRevision = saved?.revision ?? state.policyRevision + 1;
        if (saved?.policy) {
          state.policyBaseline = JSON.stringify(saved.policy);
          state.policyDraft = JSON.parse(state.policyBaseline);
          state.policyDirty = false;
        }
        state.policySaveState = "saved";
        showToast(t("workspaces.presetApplied", { preset: t(`workspaces.preset.${presetId}.label`) }));
        await refreshAll(false, true);
      } catch (error) {
        if (state.selectedProjectId !== selectedProjectId || state.selectedConnectionId !== selectedConnectionId) return;
        state.policySaveState = "error";
        state.policySaveCode = error?.code ?? null;
        state.policySaveMessage =
          error?.code === "revision_conflict"
            ? t("panel.savePolicyConflict")
            : error?.message || t("workspaces.presetApplyFailed");
        renderWorkspacesPanel($("panel-workspaces"), state, handlers);
        showToast(state.policySaveMessage, "error");
      }
    },

    onToggleFineMatrix() {
      state.fineMatrixOpen = !state.fineMatrixOpen;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onChangePolicyField(field, value, refocus) {
      if (!state.policyDraft) return;
      state.policyDraft[field] = value;
      state.policySaveState = "idle";
      state.policySaveCode = null;
      updateDirtyFlag();
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      if (refocus) focusCheckedRadio(field);
    },

    onChangeTaskPolicy(taskName, value, refocus) {
      if (!state.policyDraft) return;
      state.policyDraft.tasks = { ...(state.policyDraft.tasks ?? {}), [taskName]: value };
      state.policySaveState = "idle";
      state.policySaveCode = null;
      updateDirtyFlag();
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      if (refocus) focusCheckedRadio(taskName);
    },

    onChangePluginPolicy(permissionKey, value, refocus) {
      if (!state.policyDraft) return;
      state.policyDraft.plugins = { ...(state.policyDraft.plugins ?? {}), [permissionKey]: value };
      state.policySaveState = "idle";
      state.policySaveCode = null;
      updateDirtyFlag();
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
      if (refocus) {
        const pl = (state.dashboard?.plugins ?? []).find((x) => x.permissionKey === permissionKey);
        focusCheckedRadio(pl?.name || permissionKey);
      }
    },

    onRemoveCommandPrefix(prefix) {
      if (!state.policyDraft) return;
      state.policyDraft.commandAllowPrefixes = sanitizeCommandPrefixes(
        (state.policyDraft.commandAllowPrefixes ?? []).filter((p) => p !== prefix)
      );
      state.policySaveState = "idle";
      state.policySaveCode = null;
      updateDirtyFlag();
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    onResetPolicyDraft() {
      if (!state.policyBaseline) return;
      state.policyDraft = JSON.parse(state.policyBaseline);
      state.policyDirty = false;
      state.policySaveState = "idle";
      state.policySaveMessage = "";
      state.policySaveCode = null;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);
    },

    async onSavePolicy() {
      const { selectedProjectId, selectedConnectionId } = state;
      if (!selectedProjectId || !selectedConnectionId || state.policyDraft?.connectionId !== selectedConnectionId) return;
      state.policySaveState = "saving";
      state.policySaveMessage = "";
      state.policySaveCode = null;
      renderWorkspacesPanel($("panel-workspaces"), state, handlers);

      try {
        const saved = await backend.saveProjectPolicy(selectedProjectId, state.policyDraft, state.policyRevision);
        if (state.selectedProjectId !== selectedProjectId || state.selectedConnectionId !== selectedConnectionId) {
          await refreshAll(false, true);
          return;
        }
        state.policyRevision = saved?.revision ?? state.policyRevision + 1;
        const savedPolicy = saved?.policy ?? state.policyDraft;
        state.policyBaseline = JSON.stringify(savedPolicy);
        state.policyDraft = JSON.parse(state.policyBaseline);
        state.policyDirty = false;
        state.policySaveState = "saved";
        await refreshAll(false, true);
      } catch (error) {
        if (state.selectedProjectId !== selectedProjectId || state.selectedConnectionId !== selectedConnectionId) return;
        state.policySaveState = "error";
        state.policySaveCode = error?.code ?? null;
        if (error?.code === "revision_conflict") {
          state.policySaveMessage = t("panel.savePolicyConflict");
        } else {
          state.policySaveMessage = t("panel.savePolicyFailed", {
            reason: error?.message || t("panel.unknownError"),
          });
        }
        renderWorkspacesPanel($("panel-workspaces"), state, handlers);
        showToast(state.policySaveMessage, "error");
      }
    },

    // --- Activity Hub handlers ---
    onFilterApprovals(filter) {
      state.approvalFilter = filter;
      renderActivityHubPanel($("panel-activity"), state, handlers);
    },

    onToggleAllowMenu(id) {
      state.allowMenuItemId = state.allowMenuItemId === id ? null : id;
      renderActivityHubPanel($("panel-activity"), state, handlers);
    },

    onPickAllowOption(id, decision) {
      state.allowChoiceById.set(id, decision);
      state.allowMenuItemId = null;
      renderActivityHubPanel($("panel-activity"), state, handlers);
    },

    async onDecideApproval(id, decision) {
      if (state.decidingIds.has(id)) return;
      state.allowMenuItemId = null;
      state.decidingIds.add(id);
      renderActivityHubPanel($("panel-activity"), state, handlers);
      try {
        const updated = await backend.decideApproval(id, decision);
        const idx = state.approvals.findIndex((item) => item.id === id);
        if (idx >= 0 && updated) state.approvals[idx] = updated;
        await refreshAll(decision === "allow_all" || decision === "allow_similar", true);
        ensureRunningPoll();
      } catch (error) {
        if (error?.code === "already_decided" || error?.code === "revision_conflict") {
          showToast(error?.message || t("panel.approvalConflict"), "error");
          await refreshAll(false);
        } else {
          showToast(error?.message || t("panel.approvalDecideFailed"), "error");
        }
      } finally {
        state.decidingIds.delete(id);
        renderActivityHubPanel($("panel-activity"), state, handlers);
      }
    },

    async onStopCall(callId) {
      if (!callId || state.stoppingCallIds.has(callId)) return;
      state.stoppingCallIds.add(callId);
      renderActivityHubPanel($("panel-activity"), state, handlers);
      try {
        await backend.stopCall(callId);
        showToast(t("activityHub.stopCallSent"));
        await refreshAll(false, true);
      } catch (error) {
        showToast(error?.message || t("activityHub.stopCallFailed"), "error");
      } finally {
        state.stoppingCallIds.delete(callId);
        renderActivityHubPanel($("panel-activity"), state, handlers);
      }
    },

    onNoteDraftChange(text) {
      state.noteDraft = text;
    },

    onNoteModeChange(mode) {
      state.noteMode = mode === "steer" ? "steer" : "note";
      renderActivityHubPanel($("panel-activity"), state, handlers);
    },

    onNoteCidChange(cid) {
      state.noteCid = cid || "*";
    },

    async onEnqueueNote() {
      const text = (state.noteDraft ?? "").trim();
      if (!text || state.noteSubmitting) return;
      state.noteSubmitting = true;
      renderActivityHubPanel($("panel-activity"), state, handlers);
      try {
        await backend.enqueueNote(text, state.noteMode, state.noteCid || "*");
        state.noteDraft = "";
        showToast(state.noteMode === "steer" ? t("panel.noteSteerSent") : t("panel.noteQueued"));
        await refreshAll(false, true);
      } catch (error) {
        showToast(error?.message || t("panel.noteSendFailed"), "error");
      } finally {
        state.noteSubmitting = false;
        renderAll();
      }
    },

    async onCancelNote(noteId) {
      if (!noteId || state.cancellingNoteIds.has(noteId)) return;
      state.cancellingNoteIds.add(noteId);
      renderActivityHubPanel($("panel-activity"), state, handlers);
      try {
        const res = await backend.cancelNote(noteId);
        showToast(res?.note ? t("panel.noteCancelled") : t("panel.noteAlreadyDelivered"));
        await refreshAll(false, true);
      } catch (error) {
        showToast(error?.message || t("panel.noteCancelFailed"), "error");
      } finally {
        state.cancellingNoteIds.delete(noteId);
        renderAll();
      }
    },

    onToggleActivityLog(id, isOpen) {
      if (isOpen) state.expandedActivityIds.add(id);
      else state.expandedActivityIds.delete(id);
    },

    async onLoadMoreActivity() {
      if (!state.activityNextCursor || state.loadingMoreActivity) return;
      state.loadingMoreActivity = true;
      renderActivityHubPanel($("panel-activity"), state, handlers);
      try {
        const res = await backend.listActivity(state.activityNextCursor);
        const seen = new Set(state.activities.map((a) => a.id));
        for (const item of res.items ?? []) {
          if (!seen.has(item.id)) state.activities.push(item);
        }
        state.activityNextCursor = res.nextCursor ?? null;
      } catch (error) {
        showToast(error?.message || t("panel.loadMoreActivityFailed"), "error");
      } finally {
        state.loadingMoreActivity = false;
        renderActivityHubPanel($("panel-activity"), state, handlers);
      }
    },
  };

  function setupControls() {
    let savedTheme = "auto";
    try {
      const stored = globalThis.localStorage?.getItem?.("gemini_connect_theme");
      if (THEME_CYCLE.includes(stored)) savedTheme = stored;
    } catch {}
    applyTheme(savedTheme);

    $("theme-toggle")?.addEventListener("click", () => {
      const idx = THEME_CYCLE.indexOf(state.theme);
      applyTheme(THEME_CYCLE[(idx + 1) % THEME_CYCLE.length]);
    });

    $("lang-toggle")?.addEventListener("click", async () => {
      const idx = LANG_CYCLE.indexOf(getLangPref());
      const next = LANG_CYCLE[(idx + 1) % LANG_CYCLE.length];
      setLangPref(next);
      applyDomI18n(doc);
      renderLangButton();
      renderAll();
      const currentName = next === "auto" ? t("lang.auto") : next === "en" ? "English" : "简体中文";
      try {
        if (typeof backend.setLanguage === "function") {
          const res = await backend.setLanguage(next);
          if (res?.uiLanguage) syncLangFromDashboard(res.uiLanguage);
        }
        applyDomI18n(doc);
        renderLangButton();
        renderAll();
        showToast(t("lang.saved", { current: currentName }));
      } catch (err) {
        showToast(err?.message || t("lang.saveFailed"), "error");
      }
    });

    unsubLang = onLangChange(() => {
      applyDomI18n(doc);
      renderLangButton();
      renderAll();
    });

    $("refresh-btn")?.addEventListener("click", () => refreshAll(false));
    $("pending-callout")?.addEventListener("click", () => setActiveTab("activity", true));

    if (state.isDesktop) {
      let pinBusy = false;
      $("pin-toggle")?.addEventListener("click", async () => {
        if (pinBusy || typeof backend.setAlwaysOnTop !== "function") return;
        pinBusy = true;
        const next = !state.alwaysOnTop;
        try {
          const res = await backend.setAlwaysOnTop(next);
          if (res?.ok !== false) {
            state.alwaysOnTop = Boolean(res?.alwaysOnTop ?? next);
            updateHeaderAndBanners();
            showToast(state.alwaysOnTop ? t("desktop.pinEnabled") : t("desktop.pinDisabled"));
          } else {
            state.alwaysOnTop = Boolean(res?.alwaysOnTop ?? state.alwaysOnTop);
            updateHeaderAndBanners();
            showToast(res?.error || t("desktop.pinFailed"), "error");
          }
        } catch (err) {
          showToast(err?.message || t("desktop.pinFailed"), "error");
        } finally {
          pinBusy = false;
        }
      });

      globalThis.__geminiBridgeDesktopFocusApprovals = () => {
        state.approvalFilter = "pending";
        setActiveTab("activity");
        refreshAll(false, true);
      };

      globalThis.__geminiBridgeDesktopSyncPin = (pinned) => {
        state.alwaysOnTop = Boolean(pinned);
        updateHeaderAndBanners();
      };

      globalThis.__geminiBridgeDesktopToast = (message) => {
        if (typeof message === "string" && message) showToast(message);
      };
    }

    for (const name of TABS) {
      const btn = $(`tab-${name}`);
      if (!btn) continue;
      btn.addEventListener("click", () => setActiveTab(name));
      btn.addEventListener("keydown", (event) => {
        const idx = TABS.indexOf(name);
        if (event.key === "ArrowRight") {
          event.preventDefault();
          setActiveTab(TABS[(idx + 1) % TABS.length], true);
        } else if (event.key === "ArrowLeft") {
          event.preventDefault();
          setActiveTab(TABS[(idx - 1 + TABS.length) % TABS.length], true);
        } else if (event.key === "Home") {
          event.preventDefault();
          setActiveTab(TABS[0], true);
        } else if (event.key === "End") {
          event.preventDefault();
          setActiveTab(TABS[TABS.length - 1], true);
        }
      });
    }

    doc.addEventListener?.("keydown", (event) => {
      if (event.key === "Escape" && state.wizard.open) {
        closeProxyWizard();
        return;
      }
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const tag = event.target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (event.key === "r" || event.key === "R") {
        event.preventDefault();
        refreshAll(false);
      }
    });
  }

  async function setupPreviewBar() {
    const bar = $("preview-bar");
    if (!bar) return;
    if (isLive || typeof backend.getPreviewScenarios !== "function") {
      bar.hidden = true;
      return;
    }
    const scenarios = await backend.getPreviewScenarios();
    const select = $("scenario-select");
    if (!select) return;
    const current = backend.getPreviewScenario?.() || "pending";
    for (const sc of scenarios) {
      const opt = doc.createElement("option");
      opt.value = sc.id;
      opt.textContent = sc.label;
      if (sc.id === current) opt.selected = true;
      select.append(opt);
    }
    select.addEventListener("change", async () => {
      await backend.setPreviewScenario(select.value);
      state.policySaveState = "idle";
      state.policySaveMessage = "";
      state.policySaveCode = null;
      state.expandedActivityIds.clear();
      if (select.value === "denied" || select.value === "expired") {
        state.approvalFilter = "all";
        setActiveTab("activity");
      } else if (select.value === "pending" || select.value === "with_godot_plugin") {
        state.approvalFilter = "pending";
        setActiveTab("activity");
      } else if (select.value === "not_installed" || select.value === "conflict" || select.value === "empty") {
        setActiveTab("workspaces");
      } else {
        setActiveTab("connect");
      }
      await refreshAll(true);
    });
    bar.hidden = false;
  }

  function startTimers() {
    if (!enableTimers) return;
    if (!countdownTimer) {
      countdownTimer = setInterval(() => {
        const nodes = doc.querySelectorAll?.("[data-countdown-for]") ?? [];
        for (const node of nodes) {
          const expiresAt = node.getAttribute("data-expires-at");
          if (expiresAt) node.textContent = formatRemaining(expiresAt);
        }
      }, 1000);
    }
    if (isLive && !liveSyncTimer) {
      liveSyncTimer = setInterval(() => {
        if (
          (!state.isDesktop && doc.hidden) ||
          state.loading ||
          state.decidingIds.size > 0 ||
          state.policySaveState === "saving" ||
          Boolean(state.settingDefaultProjectId) ||
          Boolean(state.removingProjectId) ||
          Boolean(state.addingWorkspace) ||
          state.wizard.open
        ) {
          return;
        }
        refreshAll(false, true);
      }, state.isDesktop ? 1800 : 3000);
    }
  }

  function destroy() {
    clearInterval(pollTimer);
    clearInterval(liveSyncTimer);
    clearInterval(countdownTimer);
    clearTimeout(toastTimer);
    pollTimer = null;
    liveSyncTimer = null;
    countdownTimer = null;
    toastTimer = null;
    if (unsubLang) {
      unsubLang();
      unsubLang = null;
    }
  }

  setupControls();
  setActiveTab("connect");

  return {
    state,
    handlers,
    setActiveTab,
    refreshAll,
    renderAll,
    openProxyWizard,
    closeProxyWizard,
    setupPreviewBar,
    startTimers,
    renderLangButton,
    destroy,
  };
}

// 真实浏览器侧边栏 / 桌面伴侣自动挂载入口
if (
  typeof globalThis.document !== "undefined" &&
  typeof globalThis.document.getElementById === "function" &&
  globalThis.document.getElementById("tab-connect") &&
  !globalThis.__GEMINI_CONNECT_SKIP_AUTOBOOT__
) {
  const controller = createConsoleController({
    doc: globalThis.document,
    backend: defaultClient,
    isDesktop: defaultClient.IS_DESKTOP || !defaultClient.IS_LIVE,
    isLive: defaultClient.IS_LIVE,
    enableTimers: true,
  });
  loadCachedLangPref().then(() => {
    applyDomI18n(globalThis.document);
    controller.renderLangButton();
  });
  controller.setupPreviewBar().then(() => {
    controller.startTimers();
    controller.refreshAll(true);
  });
}
