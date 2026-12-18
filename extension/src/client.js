// 前端侧栏通信适配层（兼容 Firefox moz-extension:、Chrome/Edge chrome-extension: 与独立桌面伴侣）
// - 真实扩展与桌面伴侣内严格只走 ./api.js 本机通信，绝不静默回退到演示假数据；
// - 仅普通网页本地预览（http/file）动态加载 ./mock_fixtures.js，正式扩展包无需打包假数据。

import * as realApi from "./api.js";

const PROTO = globalThis.location?.protocol ?? "";
export const IS_EXTENSION = PROTO === "moz-extension:" || PROTO === "chrome-extension:";
export const IS_DESKTOP = !IS_EXTENSION && realApi.isDesktopApp();
export const IS_LIVE = IS_EXTENSION || IS_DESKTOP;

let mockPromise = null;
let mockInstance = null;
let previewScenarios = [];

async function ensureMock() {
  if (mockInstance) return mockInstance;
  if (!mockPromise) {
    mockPromise = import("./mock_fixtures.js").then((mod) => {
      previewScenarios = mod.SCENARIOS ?? [];
      mockInstance = new mod.MockWorkbenchBackend("pending");
      return mockInstance;
    });
  }
  return mockPromise;
}

export async function getPreviewScenarios() {
  if (IS_LIVE) return [];
  await ensureMock();
  return previewScenarios;
}

export function getPreviewScenario() {
  return mockInstance ? mockInstance.scenarioId : "pending";
}

export async function setPreviewScenario(scenarioId) {
  if (IS_LIVE) return;
  const mock = await ensureMock();
  mock.setScenario(scenarioId);
}

export function normalizeDashboard(raw) {
  return {
    service: raw?.service ?? { state: "offline" },
    remoteEnabled:
      typeof raw?.remoteEnabled === "boolean" ? raw.remoteEnabled : Boolean(raw?.service?.remoteEnabled),
    proxyMode: raw?.proxyMode ?? raw?.service?.proxyMode ?? "none",
    authMode: raw?.authMode ?? raw?.service?.authMode ?? "secret-url",
    mcpPath: typeof raw?.mcpPath === "string" ? raw.mcpPath : (raw?.service?.mcpPath ?? ""),
    mcpEndpoint: typeof raw?.mcpEndpoint === "string" ? raw.mcpEndpoint : (raw?.service?.mcpEndpoint ?? ""),
    localChannel: raw?.localChannel ?? raw?.service?.localChannel ?? null,
    webFileCards: raw?.webFileCards ?? raw?.service?.webFileCards ?? "auto",
    autoContinue:
      typeof raw?.autoContinue === "boolean"
        ? raw.autoContinue
        : typeof raw?.service?.autoContinue === "boolean"
          ? raw.service.autoContinue
          : true,
    autoContinueMax: (() => {
      const value = raw?.autoContinueMax ?? raw?.service?.autoContinueMax;
      const num = Number(value);
      return Number.isFinite(num) ? Math.min(20, Math.max(1, Math.trunc(num))) : 3;
    })(),
    permissionPresets: Array.isArray(raw?.permissionPresets) ? raw.permissionPresets : [],
    registry: raw?.registry ?? "unavailable",
    capabilities: raw?.capabilities ?? {},
    projects: Array.isArray(raw?.projects) ? raw.projects : [],
    plugins: Array.isArray(raw?.plugins) ? raw.plugins : [],
    enforcement: raw?.enforcement === "active" ? "active" : "not_installed",
    connections: Array.isArray(raw?.connections) ? raw.connections : [],
    sharedSecretAvailable: raw?.sharedSecretAvailable,
    secretConnectionIds: Array.isArray(raw?.secretConnectionIds) ? raw.secretConnectionIds : null,
    policies: Array.isArray(raw?.policies) ? raw.policies : [],
    pendingCount: Number.isFinite(raw?.pendingCount) ? raw.pendingCount : 0,
    activeCalls: Array.isArray(raw?.activeCalls) ? raw.activeCalls : [],
    lastToolCall: raw?.lastToolCall ?? null,
    ownerNotes: Array.isArray(raw?.ownerNotes) ? raw.ownerNotes : [],
    connectors: Array.isArray(raw?.connectors) ? raw.connectors : [],
    uiLanguage: raw?.uiLanguage && typeof raw.uiLanguage === "object" ? raw.uiLanguage : null,
    mode: raw?.mode ?? (IS_LIVE ? "local" : "preview"),
  };
}

export async function getDashboard() {
  if (!IS_LIVE) return normalizeDashboard(await (await ensureMock()).getDashboard());
  return normalizeDashboard(await realApi.getDashboard());
}

export async function getConnectorUrl(projectId) {
  if (!IS_LIVE) return { projectId, url: "" };
  return realApi.getConnectorUrl(projectId);
}

export async function getSkills(projectId, connectionId) {
  return (IS_LIVE ? realApi : await ensureMock()).getSkills(projectId, connectionId);
}

export async function updateSkills(projectId, connectionId, revision, change) {
  return (IS_LIVE ? realApi : await ensureMock()).updateSkills(projectId, connectionId, revision, change);
}

export async function revealPath(path, projectId = null) {
  if (!IS_EXTENSION) throw Object.assign(new Error("预览模式没有本机文件管理器。"), { code: "unavailable" });
  return realApi.revealPath(path, projectId);
}

export async function addWorkspace(path, name = "", makeDefault = false) {
  if (!IS_LIVE) return (await ensureMock()).addWorkspace(path, name, makeDefault);
  return realApi.addWorkspace(path, name, makeDefault);
}

export async function removeWorkspace(projectId) {
  if (!IS_LIVE) return (await ensureMock()).removeWorkspace(projectId);
  return realApi.removeWorkspace(projectId);
}

export async function setDefaultWorkspace(projectId) {
  if (!IS_LIVE) return (await ensureMock()).setDefaultWorkspace(projectId);
  return realApi.setDefaultWorkspace(projectId);
}

export async function saveProjectPolicy(projectId, policy, revision) {
  if (!IS_LIVE) return (await ensureMock()).saveProjectPolicy(projectId, policy, revision);
  return realApi.saveProjectPolicy(projectId, policy, revision);
}

export async function applyPermissionPreset(projectId, connectionId, preset, revision) {
  if (!IS_LIVE) return (await ensureMock()).applyPermissionPreset(projectId, connectionId, preset, revision);
  return realApi.applyPermissionPreset(projectId, connectionId, preset, revision);
}

export async function updateConfig(patch) {
  if (!IS_LIVE) return (await ensureMock()).updateConfig(patch);
  return realApi.updateConfig(patch);
}

export async function listApprovals() {
  if (!IS_LIVE) return (await ensureMock()).listApprovals();
  const res = await realApi.listApprovals();
  return { items: Array.isArray(res?.items) ? res.items : [] };
}

export async function decideApproval(id, decision) {
  if (!IS_LIVE) return (await ensureMock()).decideApproval(id, decision);
  return realApi.decideApproval(id, decision);
}

export async function stopCall(id) {
  if (!IS_LIVE) return (await ensureMock()).stopCall(id);
  return realApi.stopCall(id);
}

export async function enqueueNote(text, mode = "note", cid = "*") {
  if (!IS_LIVE) return (await ensureMock()).enqueueNote(text, mode, cid);
  return realApi.enqueueNote(text, mode, cid);
}

export async function cancelNote(id) {
  if (!IS_LIVE) return (await ensureMock()).cancelNote(id);
  return realApi.cancelNote(id);
}

export async function setLanguage(lang) {
  if (!IS_LIVE) {
    return {
      uiLanguage: {
        pref: String(lang ?? "auto"),
        effective: lang === "en" ? "en" : lang === "zh-CN" ? "zh-CN" : "en",
        supported: ["en", "zh-CN"],
      },
    };
  }
  return realApi.setLanguage(lang);
}

export async function listActivity(cursor = null) {
  if (!IS_LIVE) return (await ensureMock()).listActivity(cursor);
  const res = await realApi.listActivity(cursor);
  return {
    items: Array.isArray(res?.items) ? res.items : [],
    nextCursor: res?.nextCursor ?? null,
  };
}

// ============================================================
// 桌面伴侣桥接（预览模式转发给 MockWorkbenchBackend，扩展侧边栏返回不支持）
// ============================================================

export async function getDesktopInfo() {
  if (!IS_LIVE) return (await ensureMock()).getDesktopInfo();
  if (!IS_DESKTOP) return null;
  return realApi.getDesktopInfo();
}

export async function approveLink(rawCode) {
  if (!IS_LIVE) return (await ensureMock()).approveLink(rawCode);
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.approveLink(rawCode);
}

export async function pickFolderAndAdd() {
  if (!IS_LIVE) return (await ensureMock()).pickFolderAndAdd();
  if (!IS_DESKTOP) return { ok: false, cancelled: true };
  return realApi.pickFolderAndAdd();
}

export async function copyDesktopText(text) {
  if (!IS_LIVE) return (await ensureMock()).copyText(text);
  if (!IS_DESKTOP) return { ok: false };
  return realApi.copyDesktopText(text);
}

export async function setAlwaysOnTop(enabled) {
  if (!IS_LIVE) return (await ensureMock()).setAlwaysOnTop(enabled);
  if (!IS_DESKTOP) return { ok: false };
  return realApi.setAlwaysOnTop(enabled);
}

export async function openSkillFolder() {
  if (!IS_LIVE) return (await ensureMock()).openSkillFolder();
  if (!IS_DESKTOP) return { ok: false };
  return realApi.openSkillFolder();
}

export async function startDesktopService(config = null) {
  if (!IS_LIVE) return (await ensureMock()).startService(config);
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.startDesktopService(config);
}

export async function stopDesktopService() {
  if (!IS_LIVE) return (await ensureMock()).stopService();
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.stopDesktopService();
}

export async function restartDesktopService(config = null) {
  if (!IS_LIVE) return (await ensureMock()).restartService(config);
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.restartDesktopService(config);
}

export async function setLocalCliApproval(mode) {
  if (!IS_LIVE) return (await ensureMock()).setLocalCliApproval(mode);
  if (IS_DESKTOP) return realApi.setLocalCliApproval(mode);
  const res = await realApi.updateConfig({ local_cli_approval: mode });
  return { ok: true, localCliApproval: res?.localCliApproval ?? mode };
}

export async function setWebFileCards(mode) {
  if (!IS_LIVE) return (await ensureMock()).setWebFileCards(mode);
  if (IS_DESKTOP) return realApi.setWebFileCards(mode);
  const res = await realApi.updateConfig({ web_file_cards: mode });
  return { ok: true, webFileCards: res?.webFileCards ?? mode };
}

export async function rotateRemoteSecret(customToken = null) {
  if (!IS_LIVE) return (await ensureMock()).rotateRemoteSecret(customToken);
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.rotateRemoteSecret(customToken);
}

export const rotateSecretUrl = rotateRemoteSecret;

export async function installCliIntegration() {
  if (!IS_LIVE) return (await ensureMock()).installCliIntegration();
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.installCliIntegration();
}

export async function uninstallCliIntegration() {
  if (!IS_LIVE) return (await ensureMock()).uninstallCliIntegration();
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.uninstallCliIntegration();
}

export async function installAutostart() {
  if (!IS_LIVE) return (await ensureMock()).installAutostart();
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.installAutostart();
}

export async function uninstallAutostart() {
  if (!IS_LIVE) return (await ensureMock()).uninstallAutostart();
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.uninstallAutostart();
}

export async function getProxyWizardState() {
  if (!IS_LIVE) return (await ensureMock()).getProxyWizardState();
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.getProxyWizardState();
}

export async function renderProxyTemplate(kind, origin, localPort = null) {
  if (!IS_LIVE) return (await ensureMock()).renderProxyTemplate(kind, origin, localPort);
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.renderProxyTemplate(kind, origin, localPort);
}

export async function checkCloudflared() {
  if (!IS_LIVE) return (await ensureMock()).checkCloudflared();
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.checkCloudflared();
}

export async function probeProxyOrigin(origin, timeout = 8.0) {
  if (!IS_LIVE) return (await ensureMock()).probeProxyOrigin(origin, timeout);
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.probeProxyOrigin(origin, timeout);
}

export async function saveProxyWizard(payload) {
  if (!IS_LIVE) return (await ensureMock()).saveProxyWizard(payload);
  if (!IS_DESKTOP) return { ok: false, error: "仅独立桌面伴侣支持此操作" };
  return realApi.saveProxyWizard(payload);
}
