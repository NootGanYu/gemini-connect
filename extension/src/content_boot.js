// 跨浏览器 MV3 内容脚本入口：在 https://gemini.google.com/* 下按模块加载隔离的 Shadow DOM 控制台

(async () => {
  if (globalThis.__GEMINI_CONNECT_OVERLAY_BOOTED__) return;
  globalThis.__GEMINI_CONNECT_OVERLAY_BOOTED__ = true;

  const ext = globalThis.browser ?? globalThis.chrome;
  if (!ext?.runtime?.getURL) return;

  const CHANNEL = "gemini-connect-v1";

  function sendRuntimeMessage(payload) {
    if (globalThis.browser?.runtime?.sendMessage) {
      return globalThis.browser.runtime.sendMessage(payload);
    }
    return new Promise((resolve, reject) => {
      try {
        globalThis.chrome.runtime.sendMessage(payload, (reply) => {
          const lastErr = globalThis.chrome.runtime.lastError;
          if (lastErr) {
            reject(Object.assign(new Error(lastErr.message || "扩展后台通信失败"), { code: "transport" }));
            return;
          }
          resolve(reply);
        });
      } catch (err) {
        reject(err);
      }
    });
  }

  async function sendOp(op, fields = {}) {
    const reply = await sendRuntimeMessage({ channel: CHANNEL, op, ...fields });
    if (!reply?.ok) {
      throw Object.assign(new Error(reply?.error?.message ?? "本机通信失败"), {
        code: reply?.error?.code ?? "transport",
      });
    }
    return reply.data;
  }

  // Never migrate an unscoped consent bit into every project.
  const skipKey = scope => "gemini_connect_skip_web_consent_v3:" + scope;
  const CONNECTOR_NAME_KEY = "gemini_connect_connector_name";
  const CONNECTOR_MAP_KEY = "gemini_connect_connector_map_v1";
  const DISMISSED_UPDATE_KEY = "gemini_connect_dismissed_update_v1";
  const FILE_CARDS_ENABLED_KEY = "gemini_connect_file_cards_enabled_v1";

  function storageGetRaw(key, fallback) {
    const area = ext?.storage?.local;
    if (!area) return Promise.resolve(fallback);
    if (globalThis.browser?.storage?.local?.get) {
      return area.get(key).then((res) => (res && Object.prototype.hasOwnProperty.call(res, key) ? res[key] : fallback)).catch(() => fallback);
    }
    return new Promise((resolve) => {
      try {
        area.get([key], (res) => {
          if (globalThis.chrome?.runtime?.lastError) return resolve(fallback);
          resolve(res && Object.prototype.hasOwnProperty.call(res, key) ? res[key] : fallback);
        });
      } catch {
        resolve(fallback);
      }
    });
  }

  function storageSetRaw(key, value) {
    const area = ext?.storage?.local;
    if (!area) return Promise.resolve();
    const payload = { [key]: value };
    if (globalThis.browser?.storage?.local?.set) {
      return area.set(payload).catch(() => {});
    }
    return new Promise((resolve) => {
      try {
        area.set(payload, () => resolve());
      } catch {
        resolve();
      }
    });
  }

  function storageOnChangeRaw(key, listener) {
    const onChanged = ext?.storage?.onChanged;
    if (!onChanged?.addListener) return () => {};
    const handler = (changes, areaName) => {
      if (areaName !== "local" || !Object.prototype.hasOwnProperty.call(changes, key)) return;
      listener(changes[key]?.newValue);
    };
    onChanged.addListener(handler);
    return () => {
      try {
        onChanged.removeListener(handler);
      } catch {}
    };
  }

  // 项目映射写入串行化，避免快速连续选择时读改写丢更新。
  let connectorMapWrite = Promise.resolve();

  const transport = {
    mode: "extension",
    extensionId: ext.runtime.id || "",
    extensionVersion: ext.runtime.getManifest?.()?.version || "",
    browserKind: globalThis.location?.protocol === "https:" && !globalThis.browser ? "chromium" : "firefox",
    iconUrl: ext.runtime.getURL("icons/icon.svg"),
    defaultConnectorName: "Gemini Connect",
    revealPath: async (path, projectId = null) => {
      if (!navigator.userActivation?.isActive) {
        throw Object.assign(new Error("请点击路径旁的打开位置按钮。"), { code: "invalid_request" });
      }
      return sendOp("path.reveal", { path, projectId });
    },
    resolveFileCard: (fileRef) => sendOp("fileCards.resolve", { fileRef }),
    revealFileCard: async (fileRef) => {
      if (!navigator.userActivation?.isActive) {
        throw Object.assign(new Error("请点击文件卡片上的打开位置按钮。"), { code: "invalid_request" });
      }
      return sendOp("fileCards.reveal", { fileRef });
    },
    sendHeartbeat: () => sendOp("extension.heartbeat"),
    addWorkspace: (path, name = "", makeDefault = false) => sendOp("projects.add", { path, name, makeDefault }),
    removeWorkspace: (projectId) => sendOp("projects.remove", { projectId }),
    setDefaultWorkspace: (projectId) => sendOp("projects.setDefault", { projectId }),
    getDashboard: () => sendOp("dashboard.get"),
    enabledSkills: (projectId, connectionId) => sendOp("skills.enabled", { projectId, connectionId }),
    saveProjectPolicy: (projectId, policy, revision) =>
      sendOp("policy.save", { projectId, policy, revision }),
    listApprovals: () => sendOp("approvals.list"),
    decideApproval: (id, decision) => sendOp("approvals.decide", { id, decision }),
    listActivity: (cursor = null) => sendOp("activity.list", { cursor }),
    stopCall: (id) => sendOp("calls.stop", { id }),
    enqueueNote: (text, mode = "note", cid = "*") =>
      sendOp("notes.enqueue", {
        text,
        mode,
        cid,
      }),
    cancelNote: (id) => sendOp("notes.cancel", { id }),
    checkUpdate: (force = false) => sendOp("update.check", { force: Boolean(force) }),
    getDismissedUpdateVersion: () => storageGetRaw(DISMISSED_UPDATE_KEY, "").then((v) => String(v ?? "").trim()),
    setDismissedUpdateVersion: (value) => storageSetRaw(DISMISSED_UPDATE_KEY, String(value ?? "").trim()),
    openSidebar: () => sendOp("sidebar.open").catch(() => ({ opened: false })),
    setLanguage: (lang) => sendOp("prefs.setLanguage", { lang }),
    updateConfig: (patch = {}) => {
      const fields = {};
      if (patch.auto_continue !== undefined) fields.auto_continue = patch.auto_continue;
      if (patch.auto_continue_max !== undefined) fields.auto_continue_max = patch.auto_continue_max;
      return sendOp("config.update", fields);
    },
    getFileCardsEnabled: () => storageGetRaw(FILE_CARDS_ENABLED_KEY, true).then((v) => v !== false),
    setFileCardsEnabled: (value) => storageSetRaw(FILE_CARDS_ENABLED_KEY, Boolean(value)),
    onFileCardsEnabledChange: (listener) => storageOnChangeRaw(FILE_CARDS_ENABLED_KEY, (v) => listener(v !== false)),
    getSkipWebConsent: (scope) => storageGetRaw(skipKey(scope), false).then(Boolean),
    setSkipWebConsent: (value, scope) => storageSetRaw(skipKey(scope), Boolean(value)),
    onSkipWebConsentChange: (listener, scope) => storageOnChangeRaw(skipKey(scope), (v) => listener(Boolean(v))),
    getConnectorName: () => storageGetRaw(CONNECTOR_NAME_KEY, "").then((v) => String(v ?? "").trim()),
    setConnectorName: (value) => storageSetRaw(CONNECTOR_NAME_KEY, String(value ?? "").trim()),
    onConnectorNameChange: (listener) => storageOnChangeRaw(CONNECTOR_NAME_KEY, (v) => listener(String(v ?? "").trim())),
    // 项目级连接器映射：每个本地项目一个 Custom MCP App 名称；旧全局键仍作回退。
    getConnectorMap: () => storageGetRaw(CONNECTOR_MAP_KEY, {}).then((v) => (
      v && typeof v === "object" && !Array.isArray(v) ? v : {}
    )),
    setConnectorForProject: (projectId, value) => {
      const key = String(projectId ?? "").trim();
      if (!key) return Promise.resolve();
      connectorMapWrite = connectorMapWrite.then(async () => {
        const current = await storageGetRaw(CONNECTOR_MAP_KEY, {});
        const next = current && typeof current === "object" && !Array.isArray(current) ? { ...current } : {};
        next[key] = String(value ?? "").trim();
        await storageSetRaw(CONNECTOR_MAP_KEY, next);
      }).catch(() => {});
      return connectorMapWrite;
    },
    onConnectorMapChange: (listener) => storageOnChangeRaw(CONNECTOR_MAP_KEY, (v) => listener(
      v && typeof v === "object" && !Array.isArray(v) ? v : {}
    )),
  };

  try {
    const mod = await (globalThis.browser?.runtime?.getURL
      ? import(browser.runtime.getURL("bridge_overlay.js"))
      : import(chrome.runtime.getURL("bridge_overlay.js")));
    mod.mountGeminiConnectOverlay({ transport });
  } catch (err) {
    console.error("[Gemini Connect] 挂载页内控制台失败：", err);
  }
})();
