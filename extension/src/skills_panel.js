// Owner-only settings. Keep them out of the web page's content-script transport.
import { getLang, t } from "./i18n.js";
import { el, pendingProjectConnector, workspaceConnections } from "./renderers.js";

export function createSkillsPanel(root, backend) {
  let dashboard, projectId = "", connectionId = "", choices = [];
  let catalog = null, busy = false, error = "", query = "", pathDraft = "";
  let confirmId = "", sourcesOpen = false, signature = "", generation = 0;

  function sync(state, { open = false, refresh = false } = {}) {
    if (!root) return;
    dashboard = state.dashboard;
    const projects = dashboard?.projects ?? [];
    const project = projects.find(p => p.id === (open ? state.selectedProjectId : projectId))
      ?? projects.find(p => p.isDefault) ?? projects[0];
    const nextProject = project?.id || "";
    choices = project ? workspaceConnections(dashboard, nextProject) : [];
    const preferred = open ? state.selectedConnectionId : connectionId;
    const pending = project && pendingProjectConnector(dashboard, nextProject, choices);
    const nextConnection = choices.find(c => c.id === preferred)?.id || (pending ? "" : choices[0]?.id || "");
    const changed = nextProject !== projectId || nextConnection !== connectionId;
    projectId = nextProject;
    connectionId = nextConnection;
    const nextSignature = JSON.stringify([projectId, connectionId, getLang(), dashboard?.service?.state,
      dashboard?.capabilities?.localSkills, projects.map(p => [p.id, p.path]), choices, readMode()]);
    if (changed || open || !ready()) {
      generation++;
      catalog = null;
      busy = false;
      error = query = pathDraft = confirmId = "";
      sourcesOpen = false;
    }
    const redraw = nextSignature !== signature;
    signature = nextSignature;
    if (ready() && (open || refresh || changed || (!catalog && !error && !busy))) load();
    else if (redraw || open) render();
  }

  function ready() {
    return dashboard?.service?.state === "ready" && dashboard.capabilities?.localSkills &&
      projectId && connectionId;
  }

  function readMode() {
    return dashboard?.policies?.find(row => row.projectId === projectId &&
      row.policy?.connectionId === connectionId)?.policy?.read ?? "deny";
  }

  async function load(change) {
    if (!ready() || busy) return;
    const ticket = ++generation;
    busy = true;
    error = confirmId = "";
    render();
    try {
      const data = change
        ? await backend.updateSkills(projectId, connectionId, catalog.revision, change)
        : await backend.getSkills(projectId, connectionId);
      if (ticket !== generation) return;
      catalog = data;
      if (change?.action === "add") pathDraft = "";
    } catch (err) {
      if (ticket !== generation) return;
      if (!change || err.code === "changed") catalog = null;
      error = err.message || t("skills.failed");
    } finally {
      if (ticket === generation) {
        busy = false;
        render();
      }
    }
  }

  function button(action, label, onClick, kind = "ghost") {
    const node = el("button", { type: "button", class: "btn btn-" + kind, text: label,
      "data-action": action, disabled: busy });
    node.addEventListener("click", onClick);
    return node;
  }

  function select(field, label, options, value, onChange) {
    const input = el("select", { class: "text-input text-input-ui", "aria-label": label,
      "data-field": field, disabled: busy }, options.map(({ id, label }) => el("option", { value: id, text: label || id })));
    input.value = value;
    input.addEventListener("change", () => onChange(input.value));
    return el("label", { class: "skills-select" }, [el("span", { class: "control-label", text: label }), input]);
  }

  function sourceSettings() {
    const details = el("details", { class: "skills-sources", open: sourcesOpen }, [
      el("summary", { text: t("skills.sources", { count: catalog.sources.length }) }),
    ]);
    details.addEventListener("toggle", () => { sourcesOpen = details.open; });
    for (const source of catalog.sources) {
      const label = t("skills." + source.kind) + (source.available ? "" : " · " + t("skills.missing"));
      const row = el("div", { class: "ws-head-row" }, [
        el("div", { class: "skills-source" }, [
          el("span", { class: "control-label", text: label }), el("code", { text: source.path }),
        ]),
      ]);
      if (source.kind === "custom") {
        row.append(button("remove-skill-source", t("skills.remove"),
          () => load({ action: "remove", path: source.path })));
      }
      details.append(row);
    }
    const path = el("input", { class: "text-input", value: pathDraft, "data-field": "skill-path",
      "aria-label": t("skills.path"), placeholder: t("skills.path"), disabled: busy });
    path.addEventListener("input", () => { pathDraft = path.value; });
    const form = el("form", { class: "ws-head-row" }, [
      path, el("button", { type: "submit", class: "btn btn-ghost", text: t("skills.add"), disabled: busy }),
    ]);
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      if (pathDraft.trim()) load({ action: "add", path: pathDraft.trim() });
    });
    details.append(form);
    return details;
  }

  function fillList(list) {
    const filter = query.trim().toLowerCase();
    const visible = catalog.items.filter(i => (i.name + " " + i.description).toLowerCase().includes(filter));
    list.replaceChildren();
    if (!visible.length) list.append(el("p", { class: "control-hint", text: t(filter ? "skills.noMatch" : "skills.none") }));
    for (const item of visible) {
      const enable = () => load({ action: "enable", id: item.id, ...(item.linked ? { confirmTarget: item.target } : {}) });
      const name = el("strong", { text: item.name });
      const action = item.enabled
        ? button("disable-skill", t("skills.enabled"), () => load({ action: "disable", id: item.id }))
        : button("enable-skill", t("skills.enable"), () => {
          if (!item.linked) return enable();
          confirmId = item.id;
          fillList(list);
        });
      action.setAttribute("aria-label", t(item.enabled ? "skills.disable" : "skills.enable") + " " + item.name);
      action.setAttribute("aria-pressed", String(Boolean(item.enabled)));
      const heading = el("div", { class: "ws-head-row" }, [name, action]);
      const row = el("article", { class: "skills-item", "data-enabled": String(Boolean(item.enabled)) }, [
        heading, el("p", { text: item.description }),
      ]);
      const source = catalog.sources.find(s => s.path === item.source);
      const hints = [source && t("skills." + source.kind), item.manualOnly && t("skills.manual"), item.linked && t("skills.link")];
      const info = el("details", { class: "skills-origin" }, [
        el("summary", { text: hints.filter(Boolean).join(" · ") || t("skills.location") }),
        el("code", { text: item.target }),
      ]);
      row.append(info);
      if (confirmId === item.id) {
        row.append(el("div", { class: "policy-notice", "data-tone": "warn" }, [
          el("strong", { text: t("skills.verify") }), el("code", { text: item.target }),
          el("div", { class: "ws-head-row" }, [
            button("cancel-skill", t("approval.cancel"), () => { confirmId = ""; fillList(list); }),
            button("confirm-skill", t("skills.confirm"), enable, "primary"),
          ]),
        ]));
      }
      list.append(row);
    }
  }

  function render() {
    const stack = el("div", { class: "ws-stack skills-stack" });
    root.replaceChildren(stack);
    const notice = (text, tone = "warn") => stack.append(el("div", { class: "policy-notice", "data-tone": tone, text }));
    if (dashboard?.service?.state !== "ready") return notice(t("skills.offline"));
    if (!dashboard.capabilities?.localSkills) return notice(t("skills.upgrade"));
    if (!projectId) return notice(t("skills.noProject"));
    const controls = el("div", { class: "skills-scope" }, [
      select("skills-project", t("skills.project"), dashboard.projects, projectId, value =>
        sync({ dashboard, selectedProjectId: value }, { open: true })),
    ]);
    if (choices.length) {
      const options = choices.map(c => ({ ...c, label: c.id === "remote-secret" ? t("workspaces.connRemoteSecretLabel") : c.label }));
      if (!connectionId) options.unshift({ id: "", label: t("skills.choose") });
      controls.append(select("skills-connection", t("skills.connection"), options, connectionId, value =>
        sync({ dashboard, selectedProjectId: projectId, selectedConnectionId: value }, { open: true })));
    }
    stack.append(controls);
    if (!connectionId) return notice(t("skills.noConnection"));
    if (readMode() === "deny") notice(t("skills.readDenied"));
    if (error) notice(error, "error");
    const count = catalog?.items.filter(i => i.enabled).length || 0;
    stack.append(el("div", { class: "ws-head-row" }, [
      el("h2", { class: "hub-section-title", text: catalog ?
        t("skills.count", { count, total: catalog.items.length }) : t("nav.skills") }),
      button("rescan-skills", t(busy ? "skills.busy" : "skills.rescan"), () => load()),
    ]));
    if (!catalog) return;
    const auto = el("input", { type: "checkbox", checked: catalog.autoMatch, disabled: busy, "data-field": "skill-auto" });
    auto.addEventListener("change", () => load({ action: "autoMatch", value: auto.checked }));
    stack.append(el("div", { class: "connect-service-card" }, [
      el("label", { class: "skills-auto" }, [auto, el("strong", { text: t("skills.auto") })]),
      el("p", { class: "control-hint", text: t("skills.privacy") }), sourceSettings(),
    ]));
    for (const old of catalog.stale) {
      stack.append(el("div", { class: "policy-notice ws-head-row", "data-tone": "warn" }, [
        el("span", { text: t("skills.stale", { name: old.name }) }),
        button("forget-skill", t("skills.forget"), () => load({ action: "disable", id: old.id })),
      ]));
    }
    if (catalog.skipped) notice(t("skills.skipped"));
    const search = el("input", { type: "search", class: "text-input text-input-ui", value: query,
      placeholder: t("skills.search"), "aria-label": t("skills.search"), "data-field": "skill-search" });
    const list = el("div", { class: "ws-list" });
    search.addEventListener("input", () => { query = search.value; confirmId = ""; fillList(list); });
    stack.append(search, list);
    fillList(list);
  }

  return { sync };
}
