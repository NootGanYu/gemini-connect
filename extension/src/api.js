// 跨浏览器 Native Messaging v1 + 独立桌面伴侣同进程桥接客户端
// 兼容 Firefox browser.*、Chrome / Edge / Brave chrome.* 以及 pywebview 桌面伴侣

export const HOST = "com.geminiconnect.host";

export function isDesktopApp() {
  try {
    const proto = globalThis.location?.protocol ?? "";
    if (proto === "moz-extension:" || proto === "chrome-extension:") return false;
    if (globalThis.__GEMINI_CONNECT_DESKTOP__ === true) return true;
    if (typeof globalThis.pywebview?.api?.dispatch === "function") return true;
    const search = globalThis.location?.search ?? "";
    return new URLSearchParams(search).get("desktop") === "1";
  } catch {
    return false;
  }
}

function waitForDesktopApi(timeoutMs = 5000) {
  if (typeof globalThis.pywebview?.api?.dispatch === "function") {
    return Promise.resolve(globalThis.pywebview.api);
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (ok, val) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      globalThis.removeEventListener?.("pywebviewready", onReady);
      if (ok) resolve(val);
      else reject(val);
    };
    const onReady = () => {
      if (typeof globalThis.pywebview?.api?.dispatch === "function") {
        finish(true, globalThis.pywebview.api);
      }
    };
    const timer = setTimeout(() => {
      if (typeof globalThis.pywebview?.api?.dispatch === "function") {
        finish(true, globalThis.pywebview.api);
      } else {
        finish(
          false,
          Object.assign(new Error("桌面伴侣桥接尚未就绪，请稍后刷新重试。"), {
            code: "desktop_not_ready",
          })
        );
      }
    }, timeoutMs);
    globalThis.addEventListener?.("pywebviewready", onReady, { once: true });
  });
}

function classifyNativeError(rawMessage) {
  const text = String(rawMessage ?? "");
  const lower = text.toLowerCase();
  if (
    lower.includes("specified native messaging host not found") ||
    lower.includes("no such native application") ||
    lower.includes("native host has exited") ||
    lower.includes("access to the specified native messaging host is forbidden")
  ) {
    return {
      code: "host_not_installed",
      message: "未检测到本机 Gemini Connect 通信助手（请先运行安装脚本并注册当前浏览器）。",
    };
  }
  return {
    code: "native_disconnected",
    message: text || "无法连接到本机 Gemini Connect 助手。",
  };
}

async function sendNativeRaw(host, payload) {
  if (isDesktopApp()) {
    const api = await waitForDesktopApi();
    return api.dispatch(payload);
  }
  if (globalThis.browser?.runtime?.sendNativeMessage) {
    return globalThis.browser.runtime.sendNativeMessage(host, payload).catch((err) => {
      const info = classifyNativeError(err?.message ?? err);
      throw Object.assign(new Error(info.message), { code: info.code });
    });
  }
  if (globalThis.chrome?.runtime?.sendNativeMessage) {
    return new Promise((resolve, reject) => {
      try {
        globalThis.chrome.runtime.sendNativeMessage(host, payload, (reply) => {
          const lastErr = globalThis.chrome.runtime.lastError;
          if (lastErr) {
            const info = classifyNativeError(lastErr.message);
            reject(Object.assign(new Error(info.message), { code: info.code }));
            return;
          }
          resolve(reply);
        });
      } catch (err) {
        const info = classifyNativeError(err?.message ?? err);
        reject(Object.assign(new Error(info.message), { code: info.code }));
      }
    });
  }
  return Promise.reject(
    Object.assign(new Error("当前浏览器环境未提供本机通信接口（nativeMessaging）。"), {
      code: "unavailable",
    })
  );
}

async function request(op, fields = {}) {
  const reply = await sendNativeRaw(HOST, { v: 1, op, ...fields });
  if (reply?.v !== 1 || reply.ok !== true) {
    throw Object.assign(new Error(reply?.error?.message ?? "本机消息协议不匹配"), {
      code: reply?.error?.code ?? "protocol",
    });
  }
  return reply.data;
}

// ============================================================
// 控制面 Native Messaging v1（扩展侧边栏与桌面伴侣共用）
// ============================================================

export const getDashboard = () => request("dashboard.get");

export const getConnectorUrl = (projectId) => request("connector.url", { projectId });

export const saveProjectPolicy = (projectId, policy, revision) =>
  request("policy.save", { projectId, policy, revision });

export const applyPermissionPreset = (projectId, connectionId, preset, revision) =>
  request("policy.applyPreset", { projectId, connectionId, preset, revision });

export const updateConfig = (patch = {}) => {
  const payload = {};
  if (patch.local_cli_approval !== undefined) payload.local_cli_approval = patch.local_cli_approval;
  if (patch.web_file_cards !== undefined) payload.web_file_cards = patch.web_file_cards;
  if (patch.auto_continue !== undefined) payload.auto_continue = patch.auto_continue;
  if (patch.auto_continue_max !== undefined) payload.auto_continue_max = patch.auto_continue_max;
  return request("config.update", payload);
};

export async function listApprovals() {
  const items = [];
  let cursor = null;
  do {
    const page = await request("approvals.list", cursor ? { cursor } : {});
    items.push(...(page?.items ?? []));
    cursor = page?.nextCursor ?? null;
  } while (cursor);
  return { items };
}

export const decideApproval = (id, decision) => request("approvals.decide", { id, decision });

export const listActivity = (cursor = null) => request("activity.list", { cursor });

export const revealPath = (path, projectId = null) => request("path.reveal", { path, projectId });

export const resolveFileCard = (fileRef) => request("fileCards.resolve", { fileRef });

export const revealFileCard = (fileRef) => request("fileCards.reveal", { fileRef });

export const sendExtensionHeartbeat = () => request("extension.heartbeat");

export async function addWorkspace(path, name = "", makeDefault = false) {
  const cleaned = String(path ?? "").trim();
  if (isDesktopApp() && !name && !makeDefault) {
    const api = await waitForDesktopApi();
    if (typeof api.add_folder_path === "function") {
      const reply = await api.add_folder_path(cleaned);
      if (!reply?.ok) {
        throw Object.assign(new Error(reply?.error || "添加工作区失败。"), {
          code: reply?.code || "add_failed",
        });
      }
      return reply;
    }
  }
  return request("projects.add", { path: cleaned, name, makeDefault });
}

export async function removeWorkspace(projectId) {
  const pid = String(projectId ?? "").trim();
  if (isDesktopApp()) {
    const api = await waitForDesktopApi();
    if (typeof api.remove_project === "function") {
      const reply = await api.remove_project(pid);
      if (!reply?.ok) {
        throw Object.assign(new Error(reply?.error || "移除工作区失败。"), {
          code: reply?.code || "remove_failed",
        });
      }
      return reply;
    }
  }
  return request("projects.remove", { projectId: pid });
}

export async function setDefaultWorkspace(projectId) {
  const pid = String(projectId ?? "").trim();
  if (isDesktopApp()) {
    const api = await waitForDesktopApi();
    if (typeof api.set_default_project === "function") {
      const reply = await api.set_default_project(pid);
      if (!reply?.ok) {
        throw Object.assign(new Error(reply?.error || "切换默认工作区失败。"), {
          code: reply?.code || "set_default_failed",
        });
      }
      return reply;
    }
  }
  return request("projects.setDefault", { projectId: pid });
}

export const stopCall = (id) => request("calls.stop", { id });

export const enqueueNote = (text, mode = "note", cid = "*") =>
  request("notes.enqueue", {
    text,
    mode,
    cid,
  });

export const cancelNote = (id) => request("notes.cancel", { id });

export const setLanguage = (lang) =>
  request("prefs.setLanguage", { lang: String(lang ?? "auto") });

export function getSkills(projectId, connectionId) {
  return request("skills.get", { projectId, connectionId });
}

export function updateSkills(projectId, connectionId, revision, change) {
  return request("skills.update", { projectId, connectionId, revision, change });
}

export function enabledSkills(projectId, connectionId) {
  return request("skills.enabled", { projectId, connectionId });
}

// ============================================================
// 独立桌面伴侣专属桥接调用（window.pywebview.api）
// ============================================================

export async function getDesktopInfo() {
  const api = await waitForDesktopApi();
  return api.get_desktop_info();
}

export async function approveLink(rawCode) {
  const api = await waitForDesktopApi();
  return api.approve_link(String(rawCode ?? ""));
}

export async function pickFolderAndAdd() {
  const api = await waitForDesktopApi();
  return api.pick_folder_and_add();
}

export async function addFolderPath(folderPath) {
  const api = await waitForDesktopApi();
  return api.add_folder_path(String(folderPath ?? ""));
}

export async function copyDesktopText(text) {
  const api = await waitForDesktopApi();
  return api.copy_text(String(text ?? ""));
}

export async function setAlwaysOnTop(enabled) {
  const api = await waitForDesktopApi();
  return api.set_always_on_top(Boolean(enabled));
}

export async function openSkillFolder() {
  const api = await waitForDesktopApi();
  return api.open_skill_folder();
}

export async function startDesktopService(config = null) {
  const api = await waitForDesktopApi();
  return api.start_service(config ?? null);
}

export async function stopDesktopService() {
  const api = await waitForDesktopApi();
  return api.stop_service();
}

export async function restartDesktopService(config = null) {
  const api = await waitForDesktopApi();
  return api.restart_service(config ?? null);
}

export async function setLocalCliApproval(mode) {
  const api = await waitForDesktopApi();
  return api.set_local_cli_approval(String(mode ?? "delegate_cli"));
}

export async function setWebFileCards(mode) {
  const api = await waitForDesktopApi();
  return api.set_web_file_cards(String(mode ?? "auto"));
}

export async function rotateRemoteSecret(customToken = null) {
  const api = await waitForDesktopApi();
  const fn = typeof api.rotate_remote_secret === "function" ? api.rotate_remote_secret : api.rotate_secret_url;
  return customToken ? fn.call(api, String(customToken)) : fn.call(api);
}

export const rotateSecretUrl = rotateRemoteSecret;

export async function getCliIntegrationStatus() {
  const api = await waitForDesktopApi();
  return api.get_cli_integration_status();
}

export async function installCliIntegration() {
  const api = await waitForDesktopApi();
  return api.install_cli_integration();
}

export async function uninstallCliIntegration() {
  const api = await waitForDesktopApi();
  return api.uninstall_cli_integration();
}

export async function getAutostartStatus() {
  const api = await waitForDesktopApi();
  return api.get_autostart_status();
}

export async function installAutostart() {
  const api = await waitForDesktopApi();
  return api.install_autostart();
}

export async function uninstallAutostart() {
  const api = await waitForDesktopApi();
  return api.uninstall_autostart();
}

export async function getProxyWizardState() {
  const api = await waitForDesktopApi();
  return api.get_proxy_wizard_state();
}

export async function renderProxyTemplate(kind, origin, localPort = null) {
  const api = await waitForDesktopApi();
  return api.render_proxy_template(String(kind ?? "nginx"), String(origin ?? ""), localPort ?? null);
}

export async function checkCloudflared() {
  const api = await waitForDesktopApi();
  return api.check_cloudflared();
}

export async function probeProxyOrigin(origin, timeout = 8.0) {
  const api = await waitForDesktopApi();
  return api.probe_proxy_origin(String(origin ?? ""), timeout);
}

export async function saveProxyWizard(payload) {
  const api = await waitForDesktopApi();
  return api.save_proxy_wizard(payload ?? {});
}

export async function getPermissionPresets() {
  const api = await waitForDesktopApi();
  return api.get_permission_presets();
}
