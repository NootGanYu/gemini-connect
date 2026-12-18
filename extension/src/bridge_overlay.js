// Gemini Connect 页内嵌入式控制台（极简减法版 · Shadow DOM 隔离）
// 1. 页面顶部居中：极简单行条（品牌与状态点 + 项目/模式 + 仅出现时才显示的待确认徽章 + 记录 / 设置）
// 2. 灵动岛下方审批卡：标题与路径 + 默认收起的「查看改动」+「允许一次 / 后端提供的长期放行选项 / 拒绝」
// 3. 设置卡片：每次打开默认只显示摘要（「审批 / 完全放开」+「自动跳过网页自带确认卡」开关 + 折叠的「更多设置」）；
//    开启「完全放开」或「自动跳过网页自带确认卡」均弹出统一的勾选确认框，打钩后才可点确认。

import { scanGeminiConsentCards } from "./consent_detector.js";
import {
  LANG_OPTIONS,
  getLang,
  getLangPref,
  loadCachedLangPref,
  onLangChange,
  setLangPref,
  syncLangFromDashboard,
  t as tr,
} from "./i18n.js";
import {
  describePolicySummary,
  workspaceConnections,
  pendingProjectConnector,
  el,
  formatAction,
  formatInstallCommand,
  formatRemaining,
  formatTime,
  isHighRiskItem,
  isWindowsPlatform,
  sampleProjectPath,
} from "./renderers.js";

const TRI_OPTIONS = [
  { value: "allow", labelKey: "overlay.tri.allow" },
  { value: "ask", labelKey: "overlay.tri.ask" },
  { value: "deny", labelKey: "overlay.tri.deny" },
];

const STATUS_META = {
  pending: { labelKey: "overlay.status.pending", tone: "cobalt" },
  approved: { labelKey: "overlay.status.approved", tone: "ok" },
  running: { labelKey: "overlay.status.running", tone: "cobalt" },
  succeeded: { labelKey: "overlay.status.succeeded", tone: "ok" },
  failed: { labelKey: "overlay.status.failed", tone: "danger" },
  denied: { labelKey: "overlay.status.denied", tone: "danger" },
  cancelled: { labelKey: "overlay.status.cancelled", tone: "neutral" },
  interrupted: { labelKey: "overlay.status.interrupted", tone: "neutral" },
  expired: { labelKey: "overlay.status.expired", tone: "neutral" },
  stale: { labelKey: "overlay.status.stale", tone: "neutral" },
};

const OWNER_NOTE_STATUS_META = {
  queued: { labelKey: "overlay.noteStatus.queued", tone: "cobalt" },
  delivered: { labelKey: "overlay.noteStatus.delivered", tone: "ok" },
  cancelled: { labelKey: "overlay.noteStatus.cancelled", tone: "neutral" },
  expired: { labelKey: "overlay.noteStatus.expired", tone: "neutral" },
};

const POLICY_LINKS = [
  {
    labelKey: "overlay.policyLinkApps",
    href: "https://developers.google.com/connected-apps/connected-apps-policy",
  },
  {
    labelKey: "overlay.policyLinkGuidelines",
    href: "https://support.google.com/gemini/answer/18481641",
  },
];

const ICON_PATHS = {
  shield: [
    ["path", { d: "M12 3l7 3v5c0 4.5-3 8.4-7 10-4-1.6-7-5.5-7-10V6l7-3Z" }],
    ["path", { d: "M9.2 12.2l1.9 1.9 3.8-4.1" }],
  ],
  bolt: [["path", { d: "M13 2L4.5 13.5h6L9.5 22 19.5 10.5h-6L13 2Z" }]],
  cloud: [
    ["path", { d: "M7.5 18.5h9.5a4 4 0 0 0 .8-7.9A5.5 5.5 0 0 0 7.2 9.2 3.8 3.8 0 0 0 7.5 18.5Z" }],
  ],
  alert: [
    ["path", { d: "M12 3.5L21 19.5H3L12 3.5Z" }],
    ["path", { d: "M12 10v4.2" }],
    ["circle", { cx: "12", cy: "16.8", r: "0.75", fill: "currentColor", stroke: "none" }],
  ],
  clock: [
    ["circle", { cx: "12", cy: "12", r: "8.5" }],
    ["path", { d: "M12 7.5V12l3 2" }],
  ],
  sliders: [
    ["path", { d: "M4 7h10M18 7h2M4 17h4M12 17h8" }],
    ["circle", { cx: "16", cy: "7", r: "2" }],
    ["circle", { cx: "10", cy: "17", r: "2" }],
  ],
  close: [["path", { d: "M6.5 6.5l11 11M17.5 6.5l-11 11" }]],
  minus: [["path", { d: "M6 12h12" }]],
  chevLeft: [["path", { d: "M14.5 6.5L9 12l5.5 5.5" }]],
  chevRight: [["path", { d: "M9.5 6.5L15 12l-5.5 5.5" }]],
  edit: [
    ["path", { d: "M12 20h8" }],
    ["path", { d: "M16.5 4.5a2.1 2.1 0 0 1 3 3L8.5 18.5l-4 1 1-4 11-11Z" }],
  ],
  trash: [
    ["path", { d: "M4.5 7h15M9.5 7V5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v2" }],
    ["path", { d: "M7 7l.8 11.5a1.5 1.5 0 0 0 1.5 1.5h5.4a1.5 1.5 0 0 0 1.5-1.5L17 7" }],
  ],
  terminal: [
    ["rect", { x: "3.5", y: "5", width: "17", height: "14", rx: "2.5" }],
    ["path", { d: "M7.5 10l2.8 2.5-2.8 2.5M12.5 15h4" }],
  ],
  power: [
    ["path", { d: "M12 3.5v7.5" }],
    ["path", { d: "M7.2 6.8a7 7 0 1 0 9.6 0" }],
  ],
  spark: [
    [
      "path",
      {
        d: "M12 2.5C12.7 7.8 16.2 11.3 21.5 12C16.2 12.7 12.7 16.2 12 21.5C11.3 16.2 7.8 12.7 2.5 12C7.8 11.3 11.3 7.8 12 2.5Z",
        fill: "currentColor",
        stroke: "none",
      },
    ],
  ],
  plus: [["path", { d: "M12 5v14M5 12h14" }]],
  check: [["path", { d: "M5 12.5l4.5 4.5L19 7.5" }]],
  plug: [
    ["path", { d: "M12 22v-5" }],
    ["path", { d: "M9 8V2" }],
    ["path", { d: "M15 8V2" }],
    ["path", { d: "M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z" }],
  ],
  folder: [
    ["path", { d: "M3.5 7.5a2 2 0 0 1 2-2h4.2l1.8 2H18.5a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-9Z" }],
  ],
  file: [
    ["path", { d: "M6.5 3.5h7.5l4.5 4.5v12.5a1.5 1.5 0 0 1-1.5 1.5h-10.5a1.5 1.5 0 0 1-1.5-1.5V5a1.5 1.5 0 0 1 1.5-1.5Z" }],
    ["path", { d: "M14 3.5V8h4.5" }],
  ],
  message: [
    ["path", { d: "M21 12a8 8 0 0 1-11.6 7.1L4 20.5l1.4-4.9A8 8 0 1 1 21 12Z" }],
  ],
  sidebar: [
    ["rect", { x: "3.5", y: "4.5", width: "17", height: "15", rx: "2.5" }],
    ["path", { d: "M14.5 4.5v15" }],
  ],
};

// Seti UI (MIT, jesseweed/seti-ui / VS Code theme-seti) 风格文件类型图标
const SETI_FILE_ICONS = {
  default: { vb: "0 0 24 24", c: "#8fa1b3", d: ["M6 2.8h7.4L19 8.4V19.6A1.6 1.6 0 0 1 17.4 21.2H6.6A1.6 1.6 0 0 1 5 19.6V4.4A1.6 1.6 0 0 1 6.6 2.8Zm.8 1.8v14.8h10.4V9.4h-4.6V4.6H6.8Zm2 6.8h6.4v1.4H8.8v-1.4Zm0 3.2h4.8V16H8.8v-1.4Z"] },
  python: { vb: "0 0 32 32", c: "#4ec9b0", d: ["M15.6 15.5h-2c-1.4 0-2.3.9-2.3 2.3v1.8c0 .2-.1.3-.3.3h-.9c-.9 0-1.6-.4-2-1.2-.3-.6-.5-1.2-.5-1.8-.1-1.1-.1-2.2.3-3.3.3-.9.9-1.6 1.9-1.8h5.8c.1 0 .3 0 .3-.1v-.5s-.2-.1-.3-.1h-3.4c-.3 0-.4-.1-.4-.4V9.4c0-.7.3-1.2.9-1.4.5-.2 1-.4 1.5-.5 1.2-.2 2.4-.2 3.6.1.5.1 1 .3 1.4.6.4.4.7.8.6 1.4v3.6c0 1.4-.8 2.2-2.2 2.2-.7.1-1.4.1-2 .1zm-2.8-6c0 .4.3.8.8.8.4 0 .8-.4.8-.8s-.4-.7-.8-.8c-.5 0-.8.4-.8.8zm3.6 7h2c1.4 0 2.3-.9 2.3-2.3v-1.8c0-.2.1-.3.3-.3h.9c.9 0 1.6.4 2 1.2.3.6.5 1.2.5 1.8.1 1.1.1 2.2-.3 3.3-.3.9-.9 1.6-1.9 1.8h-5.8c-.1 0-.3 0-.3.1v.5s.2.1.3.1h3.4c.3 0 .4.1.4.4v1.3c0 .7-.3 1.2-.9 1.4-.5.2-1 .4-1.5.5-1.2.2-2.4.2-3.6-.1-.5-.1-1-.3-1.4-.6-.4-.4-.7-.8-.6-1.4v-3.6c0-1.4.8-2.2 2.2-2.2.7-.1 1.4-.1 2-.1zm2.8 6c0-.4-.3-.8-.8-.8-.4 0-.8.4-.8.8s.4.7.8.8c.5 0 .8-.4.8-.8z"] },
  javascript: { vb: "0 0 32 32", c: "#e5c07b", d: ["M11.4 10h2.7v7.6c0 3.4-1.6 4.6-4.3 4.6-.6 0-1.5-.1-2-.3l.3-2.2c.4.2.9.3 1.4.3 1.1 0 1.9-.5 1.9-2.4V10zm5.1 9.2c.7.4 1.9.8 3 .8 1.3 0 1.9-.5 1.9-1.3s-.6-1.2-2-1.7c-2-.7-3.3-1.8-3.3-3.6 0-2.1 1.7-3.6 4.6-3.6 1.4 0 2.4.3 3.1.6l-.6 2.2c-.5-.2-1.3-.6-2.5-.6s-1.8.5-1.8 1.2c0 .8.7 1.1 2.2 1.7 2.1.8 3.1 1.9 3.1 3.6 0 2-1.6 3.7-4.9 3.7-1.4 0-2.7-.4-3.4-.7l.6-2.3z"] },
  typescript: { vb: "0 0 32 32", c: "#519aba", d: ["M15.6 11.8h-3.4V22H9.7V11.8H6.3V10h9.2v1.8zm7.7 7.1c0-.5-.2-.8-.5-1.1-.3-.3-.9-.5-1.7-.8-1.4-.4-2.5-.9-3.3-1.5-.7-.6-1.1-1.3-1.1-2.3 0-1 .4-1.8 1.3-2.4.8-.6 1.9-.9 3.2-.9 1.3 0 2.4.4 3.2 1.1.8.7 1.2 1.6 1.2 2.6h-2.3c0-.6-.2-1-.6-1.4-.4-.3-.9-.5-1.6-.5-.6 0-1.1.1-1.5.4-.4.3-.5.7-.5 1.1 0 .4.2.7.6 1 .4.3 1 .5 2 .8 1.3.4 2.3.9 3 1.5.7.6 1 1.4 1 2.4s-.4 1.9-1.2 2.4c-.8.6-1.9.9-3.2.9-1.3 0-2.5-.3-3.4-1s-1.5-1.6-1.4-2.9h2.4c0 .7.2 1.2.7 1.6.4.3 1.1.5 1.8.5s1.2-.1 1.5-.4c.2-.3.4-.7.4-1.1z"] },
  json: { vb: "0 0 32 32", c: "#e5c07b", d: ["M7.5 15.1c1.5 0 1.7-.8 1.7-1.5 0-.6-.1-1.1-.1-1.7S9 10.7 9 10.2c0-2.1 1.3-3 3.4-3h.8v1.9h-.4c-1 0-1.3.6-1.3 1.6 0 .4.1.8.1 1.3 0 .4.1.9.1 1.5 0 1.7-.7 2.3-1.9 2.6 1.2.3 1.9.9 1.9 2.6 0 .6-.1 1.1-.1 1.5 0 .4-.1.9-.1 1.2 0 1 .3 1.6 1.3 1.6h.4v1.9h-.8c-2 0-3.3-.8-3.3-3 0-.6 0-1.1.1-1.7.1-.6.1-1.2.1-1.7 0-.6-.2-1.5-1.7-1.5l-.1-1.9zm17 1.7c-1.5 0-1.7.9-1.7 1.5s.1 1.1.1 1.7c.1.6.1 1.2.1 1.7 0 2.2-1.4 3-3.4 3h-.8V23h.4c1 0 1.3-.6 1.3-1.6 0-.4 0-.8-.1-1.2 0-.5-.1-1-.1-1.5 0-1.7.7-2.3 1.9-2.6-1.2-.3-1.9-.9-1.9-2.6 0-.6.1-1.1.1-1.5.1-.5.1-.9.1-1.3 0-1-.4-1.5-1.3-1.6h-.4V7.2h.8c2.1 0 3.4.9 3.4 3 0 .6-.1 1.1-.1 1.7-.1.6-.1 1.2-.1 1.7 0 .7.2 1.5 1.7 1.5v1.7z"] },
  yml: { vb: "0 0 32 32", c: "#c678dd", d: ["M17.1 19.3c-.5 0-.8.1-1.1.1h-1.8c.4-4.3.7-8.5 1.1-12.8 1.2 0 2.2-.1 3.2 0 .3 0 .7.5.6.8-.3 2.3-.8 4.7-1.2 7-.2 1.6-.5 3.2-.8 4.9zm.4 4c.1 1.1-.8 2.1-2.1 2.2-1.3.1-2.5-.7-2.6-1.8-.1-1.2.8-2.1 2.2-2.2 1.4-.1 2.4.6 2.5 1.8z"] },
  html: { vb: "0 0 32 32", c: "#e37933", d: ["M8 15l6-5.6V12l-4.5 4 4.5 4v2.6L8 17v-2zm16 2.1l-6 5.6V20l4.6-4-4.6-4V9.3l6 5.6v2.2z"] },
  css: { vb: "0 0 32 32", c: "#519aba", d: ["M10.3 23.3l.8-4H8.6v-2.1h3l.5-2.5H9.5v-2.1h3.1l.8-3.9h2.8l-.8 3.9h2.8l.8-3.9h2.8l-.8 3.9h2.5v2.1h-2.9l-.6 2.5h2.6v2.1h-3l-.8 4H16l.8-4H14l-.8 4h-2.9zm6.9-6.1l.5-2.5h-2.8l-.5 2.5h2.8z"] },
  java: { vb: "0 0 32 32", c: "#e06c75", d: ["M22.0025 18.236C21.98 19 22.0212 20.0151 21.7215 20.8764C21.4593 21.7378 21.0099 22.5056 20.3732 23.1797C19.7366 23.8165 19.0062 24.3034 18.1823 24.6404C17.3583 24.94 16.73 25 15.598 25C14.466 25 13.4631 24.8839 12.4519 24.4718C11.4781 24.0224 10.6542 23.3857 9.98 22.5618L12.0025 19.9776C12.4145 20.5018 12.9201 20.9139 13.5193 21.2136C14.1186 21.5131 14.774 21.663 15.4856 21.663C16.4219 21.663 17.1523 21.3632 17.6766 20.764C18.201 20.1274 18.4631 19.191 18.4631 17.9551V7H22.0025V18.236Z"] },
  c: { vb: "0 0 32 32", c: "#519aba", d: ["M22.3 22.9q-1.07.572-2.22.863-1.14.292-2.39.292-3.73 0-5.91-2.16-2.18-2.17-2.18-5.89 0-3.72 2.18-5.89 2.18-2.18 5.91-2.18 1.24 0 2.39.292 1.16.291 2.22.863v3.22q-1.08-.76-2.12-1.11-1.03-.353-2.18-.353-2.07 0-3.24 1.37-1.18 1.37-1.18 3.79 0 2.4 1.18 3.78 1.18 1.37 3.24 1.37 1.14 0 2.18-.354 1.04-.354 2.12-1.11z"] },
  cpp: { vb: "0 0 32 32", c: "#519aba", d: ["M8.3 15.5c0-1.3.2-2.4.6-3.4.4-1 .9-1.8 1.6-2.5.7-.7 1.5-1.2 2.4-1.6s1.9-.5 2.9-.5 1.9.2 2.7.6c.8.4 1.5.9 2 1.4L18.3 12c-.4-.3-.7-.6-1.1-.7s-.8-.3-1.4-.3c-.5 0-.9.1-1.3.3-.4.2-.8.5-1.1.9s-.5.8-.7 1.4c-.2.6-.3 1.2-.3 1.9 0 1.5.3 2.6 1 3.3.7.8 1.5 1.2 2.6 1.2.5 0 1-.1 1.4-.3.4-.2.8-.5 1.1-.9l2.2 2.5c-.7.8-1.4 1.3-2.2 1.7-.8.4-1.7.6-2.7.6s-2-.2-2.9-.5-1.7-.8-2.4-1.5-1.1-1.7-1.5-2.7c-.5-1-.7-2.1-.7-3.4z","M18.2 12.9h-1.4v1.7h-1.6V16h1.6v1.8h1.4V16h1.6v-1.4h-1.6v-1.7zm6 1.6v-2h-1.7v2h-1.9v1.7h1.9v2.1h1.7v-2.1h1.9v-1.7h-1.9z"] },
  image: { vb: "0 0 32 32", c: "#c678dd", d: ["M21.3 17.2c1 0 1.8-.8 1.8-1.8s-.8-1.8-1.8-1.8-1.8.8-1.8 1.8.8 1.8 1.8 1.8zm-11.1-5.5v12.4h15.3V11.7H10.2zm.7.7h13.9v10.8l-3.6-4.1-2.2 2.6-4.4-4.7-3.7 4.6v-9.2zm9.8-4.5H6.5v10.8h1.9V9.6h12.3V7.9z"] },
  zip: { vb: "0 0 1200 1000", c: "#98c379", d: ["M846.4 813.2H353.6c-8.2 0-15-6.8-15-15v-595c0-8.2 6.8-15 15-15h492.7c8.2 0 15 6.8 15 15v595c.1 8.3-6.7 15-14.9 15z","M589.5 186.8h20.9v380.3h-20.9z","M594.7 210h61.6v20.8h-61.6zm0 43.4h61.6v20.8h-61.6zm0 43.4h61.6v20.8h-61.6zm0 43.4h61.6V361h-61.6zm0 44.1h61.6v20.8h-61.6zm0 43.4h61.6v20.8h-61.6zm0 43.4h61.6v20.8h-61.6zm0 43.4h61.6v20.8h-61.6z","M542 230.2h61.6V251H542zm0 43.4h61.6v20.8H542zm0 43.3h61.6v20.8H542zm0 44.2h61.6v20.8H542zm0 43.4h61.6v20.8H542zm0 43.4h61.6v20.8H542zm0 43.4h61.6v20.8H542zm0-304.5h61.6v20.8H542zm0 347.8h61.6v20.8H542zm132.3 160.8c-3.5-26.4-8.8-52.7-13.3-79-.2-1-.5-1.9-.9-2.9-6.7-14.5-24.6-20.7-60-20.5-35.5-.3-53.4 6-60 20.5-.4.9-.8 1.9-.9 2.9-4.5 26.3-9.8 52.6-13.3 79-2.5 18.8 13.7 30.7 41.1 31.8 10.8.4 21.7-.3 32.5 0h1.2c10.8-.2 21.7.5 32.5 0 27.4-1.1 43.6-13 41.1-31.8zM601 666.2h-2c-19.6.1-33.2-9.9-33.6-24.7-.4-15.4 13.8-26.3 34-26v.1h1.2v-.1c20.2-.3 34.4 10.5 34 26-.4 14.8-14 24.8-33.6 24.7z"] },
  xml: { vb: "0 0 32 32", c: "#e37933", d: ["M9.7 9.6c7.2-.1 12.9 6.2 12.7 12.7h-2.6c-.1-2.8-1-5.1-2.9-7.1s-4.4-2.9-7.1-2.9c-.1-.9-.1-1.8-.1-2.7zm8.6 12.8h-2.6c-.1-.5-.2-1.1-.3-1.6-.8-2.4-2.3-3.8-4.8-4.3-.2-.1-.4-.1-.7-.1-.2 0-.2-.1-.2-.2v-2.5c2.1 0 3.9.7 5.5 2 2 1.8 3 4 3.1 6.7zm-5.1-1.8c0 1-.8 1.8-1.8 1.8s-1.7-.8-1.8-1.8c0-1 .8-1.8 1.8-1.8s1.8.8 1.8 1.8z"] },
  db: { vb: "0 0 32 32", c: "#f55385", d: ["M16.4 14c-2.4 0-4.7-.1-7-.6-.6-.1-1.1-.4-1.7-.6-.3-.1-.4-.3-.4-.6V8.7c0-.2.1-.4.3-.4.7-.3 1.3-.6 2-.7C12.1 7 14.5 7 17 7c2 0 4.1.2 6 .7.4.1.9.3 1.3.5.3.1.4.3.4.6v3.5c0 .2-.2.4-.3.5-.4.2-.8.4-1.2.5-1.4.2-2.8.5-4.2.6-.9.1-1.8 0-2.6.1zm8.3.2v3.6c0 .2-.3.5-.5.5-.6.2-1.3.5-1.9.6-2.8.5-5.7.6-8.6.5-1.6-.1-3.3-.2-4.9-.7-.4-.1-.8-.3-1.2-.5-.2-.1-.3-.3-.3-.5v-3.5c2.9 1 5.8 1.1 8.7 1.1 2.9.1 5.8-.1 8.7-1.1zm0 5.6v3.5c0 .2-.3.5-.5.6-.8.3-1.6.6-2.4.7-4 .6-8 .6-12.1-.1-.7-.1-1.4-.4-2-.6-.3-.1-.4-.3-.4-.7v-3.4c2.8 1 5.7 1.1 8.7 1.1 2.9 0 5.8-.1 8.7-1.1z"] },
  git: { vb: "0 0 32 32", c: "#f05032", d: ["M7 16.2v-.3c.1-.5.4-.7.7-1.1l4.8-4.8.2-.2s.1 0 .1.1l1.8 1.8c.1.1.1.2 0 .3-.1.6.1 1.2.6 1.5.2.1.2.2.2.4v4.4c0 .2-.1.3-.2.4-.5.3-.8.9-.6 1.5.2.6.7 1 1.3 1 .6 0 1.1-.4 1.3-.9.2-.6 0-1.2-.5-1.6-.2-.1-.2-.2-.2-.4v-4.5h.1l1.6 1.6c.1.1.1.2.1.2v.6c.1.8.8 1.3 1.6 1.2.8-.1 1.4-.9 1.2-1.7-.1-.7-.9-1.2-1.6-1.1-.1 0-.2 0-.4-.1l-1.7-1.7c-.1-.1-.1-.2-.1-.3.2-.9-.7-1.8-1.6-1.6-.1 0-.3 0-.3-.1-.6-.6-1.2-1.2-1.8-1.7-.1-.1-.1-.2 0-.3.5-.4.9-.9 1.3-1.3.6-.6 1.2-.6 1.8 0l7.6 7.6c.6.6.6 1.2 0 1.8L17 24.2c-.3.3-.6.7-1.1.8h-.2c-.2-.1-.5-.2-.7-.4-.6-.6-1.3-1.2-1.9-1.9l-5.5-5.5c-.1-.3-.5-.6-.6-1z"] },
  docker: { vb: "0 0 32 32", c: "#519aba", d: ["M14.5 8.6h2v2h-2zm0 2.3h2v2h-2zm0 2.4h2v2h-2zm-2.3-2.4h2v2h-2zm0 2.4h2v2h-2zm-2.4-2.4h2v2h-2zm0 2.4h2v2h-2zm-2.3 0h2v2h-2zm9.4 0h2v2h-2z","M27.1 13.6c-.4-.1-.9-.2-1.3-.2-.5.1-.8-.1-1-.6-.2-.5-.5-.9-.9-1.2-.6-.7-1.2-.5-1.5.3-.2.7-.2 1.5-.1 2.2.2.9.1 1.1-.8 1.3-1.1.3-16.3.2-16.3.2-.2 0-.3.5-.3 1s.1 2 .4 2.7c1 2.2 2.7 3.8 5.2 4H15c2.9-.1 5.2-1.5 7.2-3.6.8-.9 1.5-1.9 2-3 .2-.4.5-.6.9-.7.7-.1 1.3-.2 1.8-.6.1-.2.3-.4.4-.5.7-.5.6-1.1-.2-1.3zm-14.9 5.1c.4 0 .8.3.8.8s-.3.8-.8.8c-.4 0-.8-.3-.8-.8s.4-.8.8-.8zm-4.9 2.2c.8-.1 1.6.1 2.3-.1.9-.3 1.6-.2 2.1.8.3.6 1 .9 1.7 1.3-2.2.3-4.6-.5-6.1-2z"] },
  config: { vb: "0 0 32 32", c: "#8fa1b3", d: ["M24.5 17.3c-.4-.1-.8-.3-1.1-.4 0-.7-.1-1.3-.1-2 0-.1.1-.1.1-.2.4-.2.7-.3 1.1-.5.4-.2.5-.6.4-1-.3-.7-.6-1.3-.9-2-.2-.4-.6-.6-1-.4-.4.2-.7.3-1.1.5-.1 0-.2 0-.2-.1-.2-.3-.5-.5-.7-.7-.2-.2-.5-.4-.7-.6.2-.4.3-.8.5-1.2.2-.5 0-.9-.5-1.1-.6-.1-1.3-.4-1.9-.6-.5-.2-.9 0-1.1.5-.1.4-.3.8-.4 1.1-.7 0-1.3.1-2 .1-.1 0-.1-.1-.2-.1-.2-.4-.3-.7-.5-1.1-.2-.4-.6-.5-1-.4-.7.3-1.3.6-2 .9-.4.2-.6.6-.4 1 .2.4.3.7.5 1.1 0 .1 0 .2-.1.2-.2.2-.4.3-.5.5-.3.3-.5.6-.8.9-.4-.1-.8-.3-1.1-.4-.5-.2-.9 0-1.1.5-.2.5-.5 1.2-.7 1.8-.2.6-.1.9.5 1.1.4.1.8.3 1.1.4 0 .7.1 1.3.1 2 0 .1-.1.1-.1.2-.4.2-.7.3-1.1.5-.4.2-.5.6-.4 1 .3.7.6 1.3.9 2 .2.4.6.6 1 .4.4-.2.7-.3 1.1-.5.1 0 .2 0 .2.1.2.3.5.5.7.7.2.2.5.4.7.6-.2.4-.3.8-.5 1.2-.2.5 0 .9.5 1.1.6.2 1.2.5 1.9.7.6.2.9.1 1.1-.5.1-.4.3-.8.4-1.1.7 0 1.3-.1 2-.1.1 0 .1.1.2.1.2.4.3.7.5 1.1.2.4.6.5 1 .4.7-.3 1.3-.6 2-.9.4-.2.6-.6.4-1-.2-.4-.3-.7-.5-1.1 0-.1 0-.2.1-.2.3-.2.5-.5.7-.7.2-.2.4-.5.6-.7.4.1.8.3 1.1.4.5.2.9 0 1.1-.5.2-.6.5-1.2.7-1.9.2-.5.1-.9-.5-1.1zm-7 2.1c-1.9.8-4 0-4.9-1.9-.8-1.9 0-4 1.9-4.9 1.9-.8 4 0 4.9 1.9.8 1.9 0 4-1.9 4.9z"] },
  markdown: { vb: "0 0 24 24", c: "#519aba", d: ["M2.5 17V7h2.3l3.2 4.3L11.2 7h2.3v10h-2.1v-6.4L8 15l-3.4-4.4V17H2.5Zm16.5-10v6.6h2.7L18 17.8l-3.7-4.2H17V7h2Z"] },
  shell: { vb: "0 0 24 24", c: "#67c26f", d: ["M4.2 6.8 11.4 12l-7.2 5.2 1.3 1.7L14.5 12 5.5 5.1 4.2 6.8ZM13 17h7.5v2H13v-2Z"] },
  folder: { vb: "0 0 24 24", c: "#e3b341", d: ["M3.5 6.5A2 2 0 0 1 5.5 4.5h4.1l1.9 2H18.5a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-11Z"] },
};

function resolveSetiFileIconKey(label, kind) {
  if (kind === "directory") return "folder";
  const name = String(label ?? "").trim().toLowerCase();
  if (!name) return "default";
  if (name === "dockerfile" || name.startsWith("dockerfile.")) return "docker";
  if (name.startsWith(".git")) return "git";
  const dot = name.lastIndexOf(".");
  if (dot <= 0) return "default";
  const ext = name.slice(dot + 1);
  if (ext === "py" || ext === "pyw" || ext === "pyi") return "python";
  if (ext === "js" || ext === "mjs" || ext === "cjs" || ext === "jsx") return "javascript";
  if (ext === "ts" || ext === "mts" || ext === "cts" || ext === "tsx") return "typescript";
  if (ext === "md" || ext === "mdx" || ext === "markdown") return "markdown";
  if (ext === "sh" || ext === "bash" || ext === "zsh" || ext === "bat" || ext === "cmd" || ext === "ps1") return "shell";
  if (ext === "json" || ext === "jsonc" || ext === "jsonl") return "json";
  if (ext === "yml" || ext === "yaml") return "yml";
  if (ext === "html" || ext === "htm") return "html";
  if (ext === "css" || ext === "scss" || ext === "less") return "css";
  if (ext === "java" || ext === "kt") return "java";
  if (ext === "c" || ext === "h") return "c";
  if (ext === "cpp" || ext === "cc" || ext === "cxx" || ext === "hpp") return "cpp";
  if (ext === "png" || ext === "jpg" || ext === "jpeg" || ext === "webp" || ext === "gif" || ext === "svg" || ext === "ico") return "image";
  if (ext === "zip" || ext === "tar" || ext === "gz" || ext === "7z" || ext === "rar" || ext === "xpi") return "zip";
  if (ext === "xml" || ext === "plist" || ext === "xaml") return "xml";
  if (ext === "sql" || ext === "db" || ext === "sqlite" || ext === "sqlite3") return "db";
  if (ext === "toml" || ext === "ini" || ext === "cfg" || ext === "conf" || ext === "env") return "config";
  return "default";
}

function setiFileIcon(label, kind, size = 16) {
  const key = resolveSetiFileIconKey(label, kind);
  const spec = SETI_FILE_ICONS[key] ?? SETI_FILE_ICONS.default;
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("viewBox", spec.vb);
  svg.setAttribute("fill", spec.c);
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("data-gc-seti-icon", key);
  for (const d of spec.d) {
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", d);
    svg.append(p);
  }
  return svg;
}

function svgIcon(name, size = 14, extraClass = "") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.85");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  if (extraClass) svg.setAttribute("class", extraClass);
  for (const [tag, attrs] of ICON_PATHS[name] ?? []) {
    const n = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    svg.append(n);
  }
  return svg;
}

function actionIconName(action) {
  if (!action) return "terminal";
  if (action === "delete" || action === "delete_file") return "trash";
  if (action === "power" || action === "shutdown_pc" || action === "suspend_pc") return "power";
  if (
    action === "write" ||
    action === "write_file" ||
    action === "write_project_files" ||
    action === "apply_patch" ||
    action === "patch_project_files"
  ) return "edit";
  return "terminal";
}

const OVERLAY_CSS = `
:host {
  all: initial;
  display: block;
  width: 100%;
  font: 13px/1.5 "Google Sans", "Inter", "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei", system-ui, -apple-system, sans-serif;
  color: var(--ink);
  -webkit-font-smoothing: antialiased;
}

@keyframes gc-enter {
  from {
    opacity: 0;
    transform: translateY(5px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes gc-spin {
  to { transform: rotate(360deg); }
}

@keyframes gc-orbit {
  from { transform: translate(-50%, -50%) rotate(0deg); }
  to { transform: translate(-50%, -50%) rotate(360deg); }
}

.gc-root {
  --bg: #17191f;
  --bg-grad: linear-gradient(180deg, rgba(28, 30, 38, 0.96) 0%, rgba(20, 22, 27, 0.98) 100%);
  --bg-deep: #101217;
  --bg-elev: #22252e;
  --bg-hover: #2b2f3a;
  --border: rgba(255, 255, 255, 0.075);
  --border-strong: rgba(255, 255, 255, 0.145);
  --inner-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.065);
  --ink: #f1f3f8;
  --ink-sec: #b9c0ce;
  --ink-muted: #7f8798;
  --cobalt: #3b71f3;
  --cobalt-grad: linear-gradient(180deg, #4b80ff 0%, #3164e3 100%);
  --cobalt-hover: linear-gradient(180deg, #5a8bff 0%, #3d70f0 100%);
  --cobalt-soft: rgba(75, 128, 255, 0.14);
  --cobalt-soft-grad: linear-gradient(155deg, rgba(75, 128, 255, 0.19) 0%, rgba(51, 103, 232, 0.08) 100%);
  --cobalt-ink: #a4c6ff;
  --ok: #6fd8a0;
  --ok-soft: rgba(111, 216, 160, 0.14);
  --warn: #f5c96e;
  --warn-soft: rgba(245, 201, 110, 0.14);
  --auto: #e6b76c;
  --auto-ink: #f3d299;
  --auto-soft: rgba(230, 183, 108, 0.12);
  --auto-border: rgba(230, 183, 108, 0.30);
  --auto-glow: rgba(230, 183, 108, 0.24);
  --danger: #f48c84;
  --danger-soft: rgba(244, 140, 132, 0.13);
  --danger-soft-grad: linear-gradient(155deg, rgba(238, 96, 86, 0.19) 0%, rgba(217, 48, 37, 0.08) 100%);
  --danger-solid: linear-gradient(180deg, #e5493f 0%, #c92d23 100%);
  --code-accent: #f4cd78;
  --diff-add-bg: rgba(111, 216, 160, 0.11);
  --diff-add-ink: #82e3af;
  --diff-del-bg: rgba(244, 140, 132, 0.12);
  --diff-del-ink: #f89f97;
  --diff-hunk-bg: rgba(138, 180, 248, 0.1);
  --diff-hunk-ink: #a4c6ff;
  --shadow: 0 18px 44px -12px rgba(0, 0, 0, 0.62), 0 2px 8px rgba(0, 0, 0, 0.28);
  --shadow-bar: 0 6px 20px -8px rgba(0, 0, 0, 0.45);
  --mono: "JetBrains Mono", "Roboto Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;

  color: var(--ink);
  width: 100%;
  box-sizing: border-box;
}

.gc-root[data-theme="light"] {
  --bg: #ffffff;
  --bg-grad: linear-gradient(180deg, #ffffff 0%, #f9fafd 100%);
  --bg-deep: #f3f6fb;
  --bg-elev: #ebf0f8;
  --bg-hover: #e1e8f3;
  --border: rgba(15, 23, 42, 0.085);
  --border-strong: rgba(15, 23, 42, 0.16);
  --inner-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.9);
  --ink: #11141c;
  --ink-sec: #485060;
  --ink-muted: #727b8e;
  --cobalt: #3367e8;
  --cobalt-grad: linear-gradient(180deg, #4276f5 0%, #2a5cd9 100%);
  --cobalt-hover: linear-gradient(180deg, #4f81fa 0%, #3466e5 100%);
  --cobalt-soft: rgba(51, 103, 232, 0.1);
  --cobalt-soft-grad: linear-gradient(155deg, rgba(51, 103, 232, 0.12) 0%, rgba(51, 103, 232, 0.04) 100%);
  --cobalt-ink: #1f4ec7;
  --ok: #1d7a4a;
  --ok-soft: rgba(29, 122, 74, 0.11);
  --warn: #9f5900;
  --warn-soft: rgba(217, 130, 14, 0.13);
  --auto: #9c6a18;
  --auto-ink: #7d530e;
  --auto-soft: rgba(168, 114, 24, 0.10);
  --auto-border: rgba(168, 114, 24, 0.28);
  --auto-glow: rgba(168, 114, 24, 0.18);
  --danger: #c6352e;
  --danger-soft: rgba(198, 53, 46, 0.1);
  --danger-soft-grad: linear-gradient(155deg, rgba(217, 48, 37, 0.12) 0%, rgba(217, 48, 37, 0.04) 100%);
  --danger-solid: linear-gradient(180deg, #df3f35 0%, #c1281e 100%);
  --code-accent: #8f4f00;
  --diff-add-bg: rgba(29, 122, 74, 0.1);
  --diff-add-ink: #17603b;
  --diff-del-bg: rgba(198, 53, 46, 0.1);
  --diff-del-ink: #a5241e;
  --diff-hunk-bg: rgba(51, 103, 232, 0.08);
  --diff-hunk-ink: #2758d4;
  --shadow: 0 14px 36px -10px rgba(15, 23, 42, 0.15), 0 2px 8px rgba(15, 23, 42, 0.06);
  --shadow-bar: 0 4px 14px -6px rgba(15, 23, 42, 0.1);
}

*, *::before, *::after { box-sizing: border-box; }
button, select, input { font: inherit; color: inherit; }
button { cursor: pointer; }
button:disabled { cursor: not-allowed; opacity: 0.42; }
:focus-visible { outline: 2px solid var(--cobalt); outline-offset: 2px; }

.gc-stack {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.gc-stack > * {
  pointer-events: auto;
}

/* ========================================================
 * 1. 精致待审批卡（钴蓝 / 珊瑚红流光旋转光晕 + 丝滑边框）
 * ======================================================== */
.gc-approval {
  --orbit-dur: 5.6s;
  --orbit-grad: conic-gradient(
    from 0deg,
    rgba(62, 118, 255, 0.14) 0deg,
    rgba(62, 118, 255, 0.16) 195deg,
    rgba(59, 113, 243, 0.56) 248deg,
    rgba(104, 162, 255, 0.88) 286deg,
    rgba(168, 208, 255, 0.98) 312deg,
    rgba(68, 126, 255, 0.62) 338deg,
    rgba(62, 118, 255, 0.14) 360deg
  );
  position: relative;
  isolation: isolate;
  border-radius: 18px;
  padding: 1.5px;
  box-shadow: var(--shadow);
}

.gc-approval[data-animate="true"] {
  animation: gc-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gc-approval[data-status="running"] {
  --orbit-dur: 3.4s;
}

.gc-approval[data-risk="high"] {
  --orbit-grad: conic-gradient(
    from 0deg,
    rgba(235, 92, 82, 0.14) 0deg,
    rgba(235, 92, 82, 0.16) 195deg,
    rgba(229, 73, 63, 0.58) 248deg,
    rgba(244, 128, 118, 0.88) 286deg,
    rgba(255, 184, 176, 0.96) 312deg,
    rgba(235, 92, 82, 0.62) 338deg,
    rgba(235, 92, 82, 0.14) 360deg
  );
}

.gc-approval-halo,
.gc-approval-ring {
  position: absolute;
  pointer-events: none;
  overflow: hidden;
}

.gc-approval-halo {
  inset: -2px;
  border-radius: 20px;
  filter: blur(10px);
  opacity: 0.48;
  z-index: -2;
}

.gc-root[data-theme="light"] .gc-approval-halo {
  opacity: 0.34;
}

.gc-approval-ring {
  inset: 0;
  border-radius: 18px;
  z-index: -1;
}

.gc-approval-orbit {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 150%;
  min-width: 960px;
  min-height: 960px;
  aspect-ratio: 1;
  background: var(--orbit-grad);
  transform: translate(-50%, -50%) rotate(0deg);
  animation: gc-orbit var(--orbit-dur) linear infinite;
  will-change: transform;
}

.gc-approval-body {
  position: relative;
  border-radius: 16.5px;
  background: var(--bg);
  padding: 13px 15px;
}

@media (prefers-reduced-motion: reduce) {
  .gc-approval-orbit {
    animation: none;
    background: color-mix(in srgb, var(--cobalt) 42%, transparent);
  }
  .gc-approval[data-risk="high"] .gc-approval-orbit {
    background: color-mix(in srgb, var(--danger) 46%, transparent);
  }
}

.gc-apr-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 9px;
}

.gc-apr-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.gc-icon-badge {
  width: 24px;
  height: 24px;
  border-radius: 8px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
}
.gc-icon-badge[data-tone="auto"] { background: var(--auto-soft); color: var(--auto-ink); }
.gc-icon-badge[data-tone="danger"] { background: var(--danger-soft); color: var(--danger); }
.gc-icon-badge[data-tone="neutral"] { background: var(--bg-elev); color: var(--ink-sec); }

.gc-apr-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 560;
  letter-spacing: -0.01em;
  color: var(--ink);
  min-width: 0;
}

.gc-apr-right {
  display: flex;
  align-items: center;
  gap: 3px;
  flex: none;
}

.gc-pager {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 1px 4px;
  border-radius: 999px;
  background: var(--bg-elev);
  border: 1px solid var(--border);
  margin-right: 2px;
}

.gc-pager-num {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  color: var(--ink-sec);
  padding: 0 2px;
}

.gc-mini-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-muted);
  transition: background-color 0.14s ease, color 0.14s ease;
}
.gc-mini-btn:hover:not(:disabled) { background: var(--bg-elev); color: var(--ink); }

.gc-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 560;
  background: var(--bg-elev);
  color: var(--ink-sec);
  white-space: nowrap;
}
.gc-chip[data-tone="cobalt"] { background: var(--cobalt-soft); color: var(--cobalt-ink); }
.gc-chip[data-tone="ok"] { background: var(--ok-soft); color: var(--ok); }
.gc-chip[data-tone="warn"] { background: var(--warn-soft); color: var(--warn); }
.gc-chip[data-tone="auto"] { background: var(--auto-soft); color: var(--auto-ink); }
.gc-chip[data-tone="danger"] { background: var(--danger-soft); color: var(--danger); }

.gc-chip-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}

.gc-cmd-box {
  position: relative;
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-left: 2.5px solid color-mix(in srgb, var(--cobalt) 70%, transparent);
  border-radius: 11px;
  padding: 8px 12px;
  margin-bottom: 10px;
}
.gc-approval[data-risk="high"] .gc-cmd-box {
  border-left-color: color-mix(in srgb, var(--danger) 75%, transparent);
}

.gc-cmd-path {
  font-family: var(--mono);
  font-size: 12px;
  font-weight: 500;
  color: var(--code-accent);
  overflow-wrap: anywhere;
  line-height: 1.45;
}

.gc-cmd-code {
  display: flex;
  align-items: baseline;
  gap: 7px;
  font-family: var(--mono);
  font-size: 12.5px;
  font-weight: 520;
  color: var(--ink);
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  line-height: 1.5;
}
.gc-cmd-prompt {
  color: var(--cobalt-ink);
  font-weight: 650;
  user-select: none;
  flex: none;
}
.gc-approval[data-risk="high"] .gc-cmd-prompt {
  color: var(--danger);
}
.gc-cmd-cwd {
  margin-top: 4px;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--ink-muted);
  overflow-wrap: anywhere;
}

.gc-cmd-impact {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--ink-sec);
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.gc-diff-box {
  margin-bottom: 10px;
  border-radius: 11px;
  overflow: hidden;
  background: var(--bg-deep);
  border: 1px solid var(--border);
}

.gc-diff-pre {
  margin: 0;
  padding: 7px 0;
  max-height: 164px;
  overflow: auto;
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.5;
  tab-size: 2;
  scrollbar-width: thin;
}

.gc-diff-line { display: block; padding: 0 11px; white-space: pre; }
.gc-diff-line[data-kind="add"] { background: var(--diff-add-bg); color: var(--diff-add-ink); }
.gc-diff-line[data-kind="del"] { background: var(--diff-del-bg); color: var(--diff-del-ink); }
.gc-diff-line[data-kind="hunk"] { background: var(--diff-hunk-bg); color: var(--diff-hunk-ink); }

.gc-apr-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.gc-apr-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.gc-apr-actions {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-left: auto;
}

.gc-chev {
  transition: transform 0.16s ease;
  flex: none;
}
.gc-chev[data-open="true"] { transform: rotate(90deg); }

.gc-link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.02);
  color: var(--ink-sec);
  font-size: 11.5px;
  font-weight: 500;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.gc-link-btn:hover { background: var(--bg-elev); border-color: var(--border-strong); color: var(--ink); }

.gc-btn-primary,
.gc-btn-tonal,
.gc-btn-danger,
.gc-btn-danger-solid,
.gc-btn-ghost {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 30px;
  border-radius: 999px;
  font-size: 12.5px;
  line-height: 1;
  transition: transform 0.1s ease, filter 0.15s ease, background-color 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease;
}
.gc-btn-primary:active:not(:disabled),
.gc-btn-tonal:active:not(:disabled),
.gc-btn-danger:active:not(:disabled),
.gc-btn-danger-solid:active:not(:disabled) {
  transform: scale(0.975);
}

.gc-btn-primary {
  padding: 0 16px;
  border: 0;
  background: var(--cobalt-grad);
  color: #ffffff;
  font-weight: 580;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.22), 0 4px 12px -4px rgba(51, 103, 232, 0.55);
}
.gc-btn-primary:hover:not(:disabled) {
  background: var(--cobalt-hover);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.28), 0 6px 16px -4px rgba(51, 103, 232, 0.65);
}

.gc-btn-tonal {
  padding: 0 14px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink);
  font-weight: 520;
}
.gc-btn-tonal:hover:not(:disabled) { background: var(--bg-hover); border-color: rgba(255, 255, 255, 0.22); }

/* 极简分裂放行按钮：左半直接放行，右半小箭头切换「允许同类」↔「允许所有命令」 */
.gc-split-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}
.gc-split-btn {
  display: inline-flex;
  align-items: stretch;
  height: 30px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  overflow: hidden;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.gc-split-btn:hover {
  border-color: rgba(255, 255, 255, 0.24);
}
.gc-root[data-theme="light"] .gc-split-btn:hover {
  border-color: rgba(18, 22, 31, 0.24);
}
.gc-split-main,
.gc-split-caret {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  background: transparent;
  color: var(--ink);
  font-size: 12.5px;
  line-height: 1;
  transition: background-color 0.14s ease, color 0.14s ease;
}
.gc-split-main {
  padding: 0 10px 0 13px;
  font-weight: 520;
  white-space: nowrap;
}
.gc-split-caret {
  width: 26px;
  padding: 0 2px 0 0;
  border-left: 1px solid var(--border);
  color: var(--ink-sec);
}
.gc-split-main:hover:not(:disabled),
.gc-split-caret:hover:not(:disabled),
.gc-split-caret[aria-expanded="true"] {
  background: var(--bg-hover);
  color: var(--ink);
}
.gc-split-caret svg {
  transition: transform 0.16s ease;
  transform: rotate(90deg);
}
.gc-split-caret[aria-expanded="true"] svg {
  transform: rotate(-90deg);
}
.gc-split-menu {
  position: absolute;
  bottom: calc(100% + 7px);
  right: 0;
  min-width: 204px;
  padding: 5px;
  border-radius: 13px;
  background: var(--bg);
  border: 1px solid var(--border-strong);
  box-shadow: 0 14px 32px rgba(0, 0, 0, 0.44), 0 0 0 1px rgba(255, 255, 255, 0.04);
  display: flex;
  flex-direction: column;
  gap: 2px;
  z-index: 40;
  animation: gc-enter 0.14s ease both;
}
.gc-root[data-theme="light"] .gc-split-menu {
  box-shadow: 0 12px 28px rgba(18, 22, 31, 0.16);
}
.gc-split-opt {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  width: 100%;
  padding: 7px 9px;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--ink);
  text-align: left;
  transition: background-color 0.12s ease;
}
.gc-split-opt:hover {
  background: var(--bg-elev);
}
.gc-split-opt[aria-checked="true"] {
  background: var(--cobalt-soft);
}
.gc-split-opt-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.gc-split-opt-title {
  font-size: 12px;
  font-weight: 560;
  color: var(--ink);
}
.gc-split-opt[aria-checked="true"] .gc-split-opt-title {
  color: var(--cobalt-ink);
}
.gc-split-opt-hint {
  font-size: 10.5px;
  color: var(--ink-muted);
  line-height: 1.35;
}
.gc-split-check {
  font-size: 11px;
  color: var(--cobalt-ink);
  font-weight: 650;
  padding-top: 1px;
  flex: none;
}

/* 设置抽屉内已放行同类命令前缀小标签 */
.gc-prefix-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  padding: 2px 0 6px;
}
.gc-prefix-label {
  font-size: 11px;
  color: var(--ink-muted);
}
.gc-prefix-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 7px 2px 8px;
  border-radius: 999px;
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-family: var(--mono);
  font-size: 11px;
  line-height: 1.3;
}
.gc-prefix-del {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 14px;
  height: 14px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: inherit;
  font-size: 12px;
  line-height: 1;
  opacity: 0.72;
}
.gc-prefix-del:hover:not(:disabled) {
  opacity: 1;
  background: rgba(255, 255, 255, 0.14);
}

.gc-btn-danger {
  padding: 0 14px;
  border: 1px solid color-mix(in srgb, var(--danger) 24%, transparent);
  background: var(--danger-soft);
  color: var(--danger);
  font-weight: 560;
}
.gc-btn-danger:hover:not(:disabled) {
  background: color-mix(in srgb, var(--danger) 22%, transparent);
  border-color: color-mix(in srgb, var(--danger) 42%, transparent);
}

.gc-btn-danger-solid {
  padding: 0 18px;
  border: 0;
  background: var(--danger-solid);
  color: #ffffff;
  font-weight: 580;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.2), 0 4px 14px -4px rgba(217, 48, 37, 0.55);
}
.gc-btn-danger-solid:hover:not(:disabled) { filter: brightness(1.08); }
.gc-btn-danger-solid:disabled { box-shadow: none; }

.gc-btn-ghost {
  padding: 0 12px;
  border: 0;
  background: transparent;
  color: var(--ink-muted);
  font-size: 12px;
  font-weight: 500;
}
.gc-btn-ghost:hover:not(:disabled) { background: var(--bg-elev); color: var(--ink); }

.gc-running-inline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  height: 30px;
  padding: 0 4px;
  color: var(--ink-sec);
  font-size: 12.5px;
  font-weight: 500;
}

.gc-spinner {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 1.75px solid var(--border-strong);
  border-top-color: var(--ink);
  animation: gc-spin 0.78s linear infinite;
  flex: none;
}

@media (prefers-reduced-motion: reduce) {
  .gc-spinner { animation: none; }
}

/* ========================================================
 * 2. 轻量弹出抽屉（权限设置 / 最近记录）+ 统一勾选确认框
 * ======================================================== */
.gc-drawer {
  background: var(--bg);
  border: 1px solid var(--border-strong);
  border-radius: 18px;
  box-shadow:
    0 0 26px -8px rgba(75, 128, 255, 0.18),
    var(--shadow);
  overflow: visible;
  display: flex;
  flex-direction: column;
  max-height: var(--gc-top-max-h, 468px);
}

.gc-drawer[data-animate="true"] {
  animation: gc-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gc-drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px 10px 15px;
  border-bottom: 1px solid var(--border);
}

.gc-drawer-title {
  font-size: 13px;
  font-weight: 580;
  letter-spacing: -0.01em;
  color: var(--ink);
  display: flex;
  align-items: center;
  gap: 8px;
}

.gc-drawer-body {
  padding: 14px 15px;
  overflow: auto;
  scrollbar-width: thin;
}

.gc-skill-list {
  display: grid;
  gap: 5px;
  margin: 10px 0;
  max-height: min(30vh, 234px);
  overflow: auto;
  scrollbar-width: thin;
}
.gc-skill-item {
  display: flex;
  align-items: center;
  gap: 10px;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 9px 10px;
  color: var(--ink);
  text-align: left;
  overflow-wrap: anywhere;
}
.gc-skill-item:hover { background: var(--bg-elev); }
.gc-skill-item[aria-pressed="true"] { border-color: var(--cobalt); background: var(--cobalt-soft); }
.gc-skill-item small, .gc-skill-hint {
  display: block;
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--ink-sec);
  margin-top: 4px;
}
.gc-skill-item svg { flex: none; }
.gc-skill-actions { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 10px; }

.gc-select-wrap {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.gc-proj-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 9px 0 10px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink);
  font-size: 11.5px;
  font-weight: 560;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}
.gc-proj-trigger:hover { background: var(--bg-hover); }
.gc-proj-trigger[data-accent="cobalt"] {
  background: var(--cobalt-soft);
  border-color: color-mix(in srgb, var(--cobalt) 42%, var(--border));
  color: var(--cobalt-ink);
}
.gc-proj-trigger[data-accent="cobalt"]:hover {
  background: color-mix(in srgb, var(--cobalt) 22%, transparent);
}

.gc-proj-menu {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  min-width: 212px;
  max-width: 300px;
  padding: 4px;
  border-radius: 12px;
  background: var(--bg);
  border: 1px solid var(--border-strong);
  box-shadow: var(--inner-highlight), var(--shadow);
  z-index: 40;
  display: flex;
  flex-direction: column;
  gap: 2px;
  animation: gc-enter 120ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gc-proj-row {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
}

.gc-proj-row > .gc-proj-item {
  flex: 1;
  min-width: 0;
}

.gc-proj-del-btn {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--ink-muted);
  opacity: 0.68;
  transition: background-color 0.12s ease, color 0.12s ease, opacity 0.12s ease;
}
.gc-proj-row:hover .gc-proj-del-btn,
.gc-proj-del-btn:focus-visible {
  opacity: 1;
}
.gc-proj-del-btn:hover:not(:disabled) {
  background: var(--danger-soft);
  color: var(--danger);
  opacity: 1;
}
.gc-proj-del-btn:disabled {
  opacity: 0.38;
  cursor: wait;
}

.gc-proj-def-btn {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 22px;
  padding: 0 7px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--ink-muted);
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
  transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}
.gc-proj-def-btn:hover:not(:disabled) {
  background: var(--cobalt-soft);
  border-color: var(--cobalt);
  color: var(--cobalt);
}
.gc-proj-def-btn:disabled {
  opacity: 0.45;
  cursor: wait;
}

.gc-bar-ws {
  display: inline-flex;
  align-items: center;
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 2px 7px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--surface-2, rgba(128, 128, 128, 0.08));
  color: var(--ink-muted);
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
}
.gc-bar-ws:hover {
  color: var(--ink);
  border-color: var(--cobalt);
}

.gc-connector-notice {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  margin-bottom: 8px;
  border-radius: 10px;
  border: 1px solid var(--warn, #d97706);
  background: rgba(217, 119, 6, 0.08);
  color: var(--ink);
  font-size: 12px;
  line-height: 1.45;
}
.gc-connector-notice-acts {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.gc-proj-confirm-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  width: 100%;
  padding: 5px 8px;
  border-radius: 8px;
  background: var(--danger-soft);
  border: 1px solid color-mix(in srgb, var(--danger) 28%, transparent);
}
.gc-proj-confirm-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  font-weight: 560;
  color: var(--danger);
}
.gc-proj-confirm-acts {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.gc-proj-confirm-ok,
.gc-proj-confirm-cancel {
  height: 22px;
  padding: 0 7px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 560;
  line-height: 1;
}
.gc-proj-confirm-ok {
  border: 0;
  background: var(--danger-solid);
  color: #fff;
}
.gc-proj-confirm-ok:hover:not(:disabled) { filter: brightness(1.08); }
.gc-proj-confirm-ok:disabled { opacity: 0.55; cursor: wait; }
.gc-proj-confirm-cancel {
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink-sec);
}
.gc-proj-confirm-cancel:hover:not(:disabled) {
  background: var(--bg-hover);
  color: var(--ink);
}

.gc-proj-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 6px 10px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-sec);
  font-size: 12px;
  font-weight: 500;
  text-align: left;
  transition: background-color 0.12s ease, color 0.12s ease;
}
.gc-proj-item:hover { background: var(--bg-elev); color: var(--ink); }
.gc-proj-item[aria-selected="true"] {
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-weight: 580;
}
.gc-proj-item-main {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
}
.gc-proj-item-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.gc-proj-default {
  flex: none;
  padding: 1px 5px;
  border-radius: 999px;
  background: var(--bg-elev);
  border: 1px solid var(--border);
  font-size: 10px;
  font-weight: 550;
  color: var(--ink-muted);
}
.gc-proj-sep {
  height: 1px;
  margin: 3px 6px;
  background: var(--border);
}
.gc-proj-add {
  color: var(--cobalt-ink);
  font-weight: 560;
  justify-content: flex-start;
  gap: 6px;
}
.gc-proj-add:hover {
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
}

.gc-select {
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink);
  font-size: 11.5px;
  font-weight: 550;
  cursor: pointer;
}
.gc-select option { background: var(--bg); color: var(--ink); }

.gc-mode-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 10px;
}
@media (max-width: 520px) {
  .gc-mode-grid { grid-template-columns: 1fr; }
}

.gc-mode-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 12px 13px;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: var(--bg-deep);
  text-align: left;
  transition: border-color 0.16s ease, background-color 0.16s ease, transform 0.14s ease, box-shadow 0.16s ease;
}
.gc-mode-card:hover:not(:disabled) {
  background: var(--bg-elev);
  border-color: var(--border-strong);
  transform: translateY(-1px);
}
.gc-mode-card[aria-checked="true"] {
  background: var(--cobalt-soft);
  border-color: color-mix(in srgb, var(--cobalt) 52%, transparent);
  box-shadow: 0 0 18px -6px rgba(59, 113, 243, 0.34);
}
.gc-mode-card[data-auto="true"][aria-checked="true"] {
  background: var(--auto-soft);
  border-color: color-mix(in srgb, var(--auto) 48%, transparent);
  box-shadow: 0 0 18px -6px var(--auto-glow);
}
.gc-mode-card[data-danger="true"][aria-checked="true"] {
  background: var(--danger-soft);
  border-color: color-mix(in srgb, var(--danger) 50%, transparent);
  box-shadow: 0 0 18px -6px rgba(229, 73, 63, 0.32);
}

.gc-mode-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
}

.gc-mode-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 580;
  color: var(--ink);
}
.gc-mode-desc {
  font-size: 11.5px;
  color: var(--ink-muted);
  line-height: 1.48;
}
.gc-mode-card[aria-checked="true"] .gc-mode-desc { color: var(--ink-sec); }

.gc-custom-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  margin-bottom: 10px;
  border-radius: 11px;
  background: var(--bg-deep);
  border: 1px solid var(--border-strong);
  font-size: 12px;
  color: var(--ink-sec);
  line-height: 1.45;
}
.gc-custom-summary[data-elevated="true"] {
  background: var(--auto-soft);
  border-color: var(--auto-border);
  color: var(--auto-ink);
}

/* 摘要区单行开关：自动跳过网页权限确认 */
.gc-switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 13px;
  margin-bottom: 10px;
  border-radius: 13px;
  background: var(--bg-deep);
  border: 1px solid var(--border);
  transition: border-color 0.15s ease;
}
.gc-switch-row[data-on="true"] {
  border-color: color-mix(in srgb, var(--cobalt) 36%, var(--border));
}

.gc-switch-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.gc-switch-info { min-width: 0; }
.gc-switch-title { font-size: 12.5px; font-weight: 540; color: var(--ink); }
.gc-switch-desc { margin-top: 2px; font-size: 11px; color: var(--ink-muted); line-height: 1.4; }
.gc-auto-continue-controls { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
.gc-auto-continue-max { padding: 3px 6px; }

.gc-risk-tip {
  padding: 10px 12px;
  border-radius: 11px;
  background: color-mix(in srgb, var(--cobalt) 10%, var(--bg-elev));
  border: 1px solid color-mix(in srgb, var(--cobalt) 22%, var(--border));
  color: var(--ink);
  font-size: 12px;
  line-height: 1.55;
}
.gc-risk-tip strong {
  display: block;
  margin-bottom: 3px;
  font-size: 12px;
  font-weight: 600;
  color: var(--cobalt-ink);
}
.gc-risk-tip p {
  margin: 0;
  color: var(--ink);
}

.gc-risk-warning {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--ink-muted);
}
.gc-risk-warning strong {
  display: block;
  font-size: 12px;
  font-weight: 600;
  color: var(--danger);
}
.gc-risk-warning p {
  margin: 0;
}
.gc-risk-warning a {
  color: var(--cobalt-ink);
  font-weight: 500;
  text-decoration: none;
  white-space: nowrap;
}
.gc-risk-warning a:hover {
  text-decoration: underline;
}

.gc-toggle-pill {
  position: relative;
  width: 40px;
  height: 22px;
  flex: none;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  padding: 0;
  transition: background-color 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}
.gc-toggle-pill::after {
  content: "";
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: var(--ink-muted);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.35);
  transition: transform 0.2s cubic-bezier(0.22, 1, 0.36, 1), background-color 0.18s ease;
}
.gc-toggle-pill[aria-checked="true"] {
  background: var(--cobalt-grad);
  border-color: transparent;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--cobalt) 18%, transparent);
}
.gc-toggle-pill[aria-checked="true"]::after {
  transform: translateX(18px);
  background: #ffffff;
}

/* 统一风险勾选确认盒（精致暗黑自定义复选框 + 均匀柔红光晕，未勾选不可点确认） */
.gc-risk-confirm {
  background: var(--bg-deep);
  border: 1px solid color-mix(in srgb, var(--danger) 44%, var(--border));
  border-radius: 14px;
  padding: 15px 16px;
  box-shadow: 0 0 22px -6px rgba(229, 73, 63, 0.24);
  display: flex;
  flex-direction: column;
  gap: 12px;
  animation: gc-enter 150ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gc-risk-head {
  display: flex;
  align-items: center;
  gap: 9px;
}

.gc-risk-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--danger);
}

.gc-risk-msg {
  margin: 0;
  font-size: 13px;
  color: var(--ink);
  line-height: 1.58;
}

.gc-risk-check {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 11px;
  background: var(--bg);
  border: 1px solid var(--border);
  font-size: 12.5px;
  color: var(--ink-sec);
  cursor: pointer;
  user-select: none;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}
.gc-risk-check:hover {
  border-color: var(--border-strong);
  color: var(--ink);
}
.gc-risk-check[data-checked="true"] {
  border-color: color-mix(in srgb, var(--danger) 48%, transparent);
  background: color-mix(in srgb, var(--danger) 8%, var(--bg));
  color: var(--ink);
}

.gc-risk-check input[type="checkbox"] {
  appearance: none;
  -webkit-appearance: none;
  position: relative;
  width: 17px;
  height: 17px;
  margin: 0;
  flex: none;
  border-radius: 5px;
  border: 1.5px solid var(--border-strong);
  background: var(--bg-deep);
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
}
.gc-risk-check:hover input[type="checkbox"] {
  border-color: color-mix(in srgb, var(--danger) 65%, var(--border-strong));
}
.gc-risk-check input[type="checkbox"]:checked {
  border-color: #df3f35;
  background: #df3f35;
  box-shadow: 0 0 0 3px rgba(223, 63, 53, 0.2);
}
.gc-risk-check input[type="checkbox"]:checked::after {
  content: "";
  position: absolute;
  left: 5px;
  top: 2px;
  width: 4.5px;
  height: 8.5px;
  border: solid #ffffff;
  border-width: 0 2px 2px 0;
  transform: rotate(42deg);
}

.gc-risk-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

/* 添加工作区表单 & 空状态卡片 */
.gc-empty-box {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 18px 16px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}
.gc-empty-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
}
.gc-empty-sub {
  margin: 0 0 4px;
  font-size: 12px;
  color: var(--ink-muted);
  line-height: 1.55;
}

.gc-ws-box {
  background: var(--bg-deep);
  border: 1px solid color-mix(in srgb, var(--cobalt) 36%, var(--border));
  border-radius: 14px;
  padding: 15px 16px;
  display: flex;
  flex-direction: column;
  gap: 11px;
  animation: gc-enter 150ms cubic-bezier(0.2, 0.85, 0.25, 1);
}
.gc-ws-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.gc-ws-head-main {
  display: flex;
  align-items: center;
  gap: 9px;
}
.gc-ws-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: var(--ink);
}
.gc-ws-hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--ink-muted);
  line-height: 1.48;
}
.gc-ws-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.gc-ws-label {
  font-size: 11.5px;
  font-weight: 560;
  color: var(--ink-sec);
}
.gc-ws-input {
  width: 100%;
  box-sizing: border-box;
  height: 34px;
  padding: 0 11px;
  border-radius: 9px;
  border: 1px solid var(--border-strong);
  background: var(--bg);
  color: var(--ink);
  font: 12.5px/1.4 var(--mono);
  outline: none;
  transition: border-color 0.14s ease, box-shadow 0.14s ease;
}
.gc-ws-input::placeholder {
  color: var(--ink-muted);
  font-family: inherit;
}
.gc-ws-input:focus {
  border-color: var(--cobalt);
  box-shadow: 0 0 0 3px var(--cobalt-soft);
}
.gc-ws-input:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
.gc-ws-check {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 8px 11px;
  border-radius: 10px;
  background: var(--bg);
  border: 1px solid var(--border);
  font-size: 12px;
  color: var(--ink-sec);
  cursor: pointer;
  user-select: none;
  transition: border-color 0.14s ease, background-color 0.14s ease, color 0.14s ease;
}
.gc-ws-check:hover {
  border-color: var(--border-strong);
  color: var(--ink);
}
.gc-ws-check[data-checked="true"] {
  border-color: color-mix(in srgb, var(--cobalt) 46%, transparent);
  background: color-mix(in srgb, var(--cobalt) 8%, var(--bg));
  color: var(--ink);
}
.gc-ws-check input[type="checkbox"] {
  appearance: none;
  -webkit-appearance: none;
  position: relative;
  width: 16px;
  height: 16px;
  margin: 0;
  flex: none;
  border-radius: 5px;
  border: 1.5px solid var(--border-strong);
  background: var(--bg-deep);
  cursor: pointer;
  transition: background-color 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
}
.gc-ws-check input[type="checkbox"]:checked {
  border-color: var(--cobalt);
  background: var(--cobalt);
  box-shadow: 0 0 0 3px var(--cobalt-soft);
}
.gc-ws-check input[type="checkbox"]:checked::after {
  content: "";
  position: absolute;
  left: 4.5px;
  top: 1.5px;
  width: 4px;
  height: 8px;
  border: solid #ffffff;
  border-width: 0 2px 2px 0;
  transform: rotate(42deg);
}
.gc-ws-error {
  padding: 8px 10px;
  border-radius: 9px;
  background: var(--danger-soft);
  border: 1px solid color-mix(in srgb, var(--danger) 35%, transparent);
  color: var(--danger);
  font-size: 12px;
  line-height: 1.48;
}
.gc-ws-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.gc-more-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px 4px 4px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-muted);
  font-size: 12px;
  font-weight: 500;
  transition: color 0.14s ease, background-color 0.14s ease;
}
.gc-more-toggle:hover { color: var(--ink); background: var(--bg-elev); }

.gc-advanced-wrap {
  margin-top: 10px;
  padding-top: 11px;
  border-top: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.gc-perm-cols {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
@media (max-width: 620px) {
  .gc-perm-cols { grid-template-columns: 1fr; }
}

.gc-box {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 13px;
  padding: 11px 13px;
}
.gc-box-danger { border-color: color-mix(in srgb, var(--danger) 30%, var(--border)); }

.gc-box-title {
  margin: 0 0 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink-muted);
}
.gc-box-danger .gc-box-title { color: var(--danger); }

.gc-prow {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 0;
}
.gc-prow + .gc-prow { border-top: 1px solid var(--border); }
.gc-prow-info { min-width: 0; }
.gc-prow-name { font-size: 12.5px; font-weight: 520; color: var(--ink); }
.gc-prow-sub { font-size: 11px; color: var(--ink-muted); line-height: 1.35; }
.gc-prow-sub.warn { color: var(--danger); }

.gc-tri {
  display: inline-grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 2px;
  padding: 2px;
  border-radius: 999px;
  background: var(--bg);
  border: 1px solid var(--border);
  flex: none;
}

.gc-tri-btn {
  padding: 3px 8px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-muted);
  font-size: 11px;
  font-weight: 500;
  transition: background-color 0.14s ease, color 0.14s ease;
}
.gc-tri-btn:hover:not(:disabled) { color: var(--ink); }
.gc-tri-btn[aria-checked="true"][data-v="allow"] { background: var(--ok-soft); color: var(--ok); font-weight: 600; }
.gc-tri-btn[aria-checked="true"][data-v="ask"] { background: var(--cobalt-soft); color: var(--cobalt-ink); font-weight: 600; }
.gc-tri-btn[aria-checked="true"][data-v="deny"] { background: var(--danger-soft); color: var(--danger); font-weight: 600; }

.gc-perm-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.gc-list-row {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 10px 12px;
  margin-bottom: 8px;
}
.gc-list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 3px;
}
.gc-log-details { margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--border); }
.gc-log-details summary { cursor: pointer; font-size: 11.5px; color: var(--cobalt-ink); }
.gc-log-pre {
  margin: 6px 0 0;
  padding: 7px 9px;
  border-radius: 9px;
  background: var(--bg);
  border: 1px solid var(--border);
  font-family: var(--mono);
  font-size: 11px;
  max-height: 130px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.gc-empty {
  text-align: center;
  padding: 20px 12px;
  color: var(--ink-muted);
  font-size: 12.5px;
}

/* ========================================================
 * 3. 输入框下方精致浮岛单行控制条 + 同款旋转流光光晕（调用 MCP 时亮起）
 * ======================================================== */
.gc-bar-shell {
  --bar-orbit-dur: 3.4s;
  --bar-orbit-grad: conic-gradient(
    from 0deg,
    rgba(62, 118, 255, 0.14) 0deg,
    rgba(62, 118, 255, 0.16) 195deg,
    rgba(59, 113, 243, 0.56) 248deg,
    rgba(104, 162, 255, 0.88) 286deg,
    rgba(168, 208, 255, 0.98) 312deg,
    rgba(68, 126, 255, 0.62) 338deg,
    rgba(62, 118, 255, 0.14) 360deg
  );
  position: relative;
  isolation: isolate;
  width: 100%;
  border-radius: 999px;
  padding: 1.5px;
}

.gc-bar-shell[data-call-mode="pending"] {
  --bar-orbit-dur: 5.6s;
}

.gc-bar-shell[data-risk="high"] {
  --bar-orbit-grad: conic-gradient(
    from 0deg,
    rgba(235, 92, 82, 0.14) 0deg,
    rgba(235, 92, 82, 0.16) 195deg,
    rgba(229, 73, 63, 0.58) 248deg,
    rgba(244, 128, 118, 0.88) 286deg,
    rgba(255, 184, 176, 0.96) 312deg,
    rgba(235, 92, 82, 0.62) 338deg,
    rgba(235, 92, 82, 0.14) 360deg
  );
}

.gc-bar-halo,
.gc-bar-ring {
  --glow-op: 1;
  position: absolute;
  pointer-events: none;
  overflow: hidden;
  border-radius: 999px;
  opacity: var(--glow-op);
}

.gc-bar-halo {
  --glow-op: 0.54;
  inset: -2px;
  filter: blur(10px);
  z-index: -2;
}

.gc-root[data-theme="light"] .gc-bar-halo {
  --glow-op: 0.36;
}

.gc-bar-ring {
  inset: 0;
  z-index: -1;
}

.gc-bar-shell[data-glow="on"] .gc-bar-halo,
.gc-bar-shell[data-glow="on"] .gc-bar-ring {
  animation: gc-bar-glow-in 340ms ease-out both;
}

.gc-bar-shell[data-glow="fading"] .gc-bar-halo,
.gc-bar-shell[data-glow="fading"] .gc-bar-ring {
  animation: gc-bar-glow-out 1100ms cubic-bezier(0.22, 1, 0.36, 1) forwards;
}

/* 上方弹出卡片时，下方灵动岛/控制条光晕暂停旋转，转为柔和对称的静止光环 */
.gc-bar-shell[data-glow-paused="true"] .gc-bar-orbit {
  left: 0;
  top: 0;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  aspect-ratio: auto;
  transform: none;
  animation: none;
  background: linear-gradient(
    90deg,
    rgba(62, 118, 255, 0.24) 0%,
    rgba(104, 162, 255, 0.68) 32%,
    rgba(168, 208, 255, 0.84) 50%,
    rgba(104, 162, 255, 0.68) 68%,
    rgba(62, 118, 255, 0.24) 100%
  );
}
.gc-bar-shell[data-glow-paused="true"][data-risk="high"] .gc-bar-orbit {
  background: linear-gradient(
    90deg,
    rgba(235, 92, 82, 0.24) 0%,
    rgba(244, 128, 118, 0.68) 32%,
    rgba(255, 184, 176, 0.84) 50%,
    rgba(244, 128, 118, 0.68) 68%,
    rgba(235, 92, 82, 0.24) 100%
  );
}
.gc-bar-shell[data-glow-paused="true"] .gc-bar-halo {
  --glow-op: 0.34;
}
.gc-bar-shell[data-glow-paused="true"] .gc-bar-live-dot {
  animation: none;
}
.gc-root[data-theme="light"] .gc-bar-shell[data-glow-paused="true"] .gc-bar-halo {
  --glow-op: 0.22;
}

.gc-bar-orbit {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 150%;
  min-width: 960px;
  min-height: 960px;
  aspect-ratio: 1;
  background: var(--bar-orbit-grad);
  transform: translate(-50%, -50%) rotate(0deg);
  animation: gc-orbit var(--bar-orbit-dur) linear infinite;
  will-change: transform;
}

@keyframes gc-bar-glow-in {
  from { opacity: 0; }
  to { opacity: var(--glow-op, 1); }
}

@keyframes gc-bar-glow-out {
  from { opacity: var(--glow-op, 1); }
  to { opacity: 0; }
}

@keyframes gc-bar-border-return {
  from { border-color: transparent; }
  to { border-color: var(--border-strong); }
}

@keyframes gc-bar-island-border-return {
  from { border-color: transparent; }
  to { border-color: var(--island-border, rgba(255, 255, 255, 0.26)); }
}

@keyframes gc-live-pulse {
  0% { box-shadow: 0 0 0 0 rgba(104, 162, 255, 0.65); }
  70% { box-shadow: 0 0 0 5px rgba(104, 162, 255, 0); }
  100% { box-shadow: 0 0 0 0 rgba(104, 162, 255, 0); }
}

@media (prefers-reduced-motion: reduce) {
  .gc-bar-orbit {
    animation: none;
    background: color-mix(in srgb, var(--cobalt) 44%, transparent);
  }
  .gc-bar-shell[data-risk="high"] .gc-bar-orbit {
    background: color-mix(in srgb, var(--danger) 48%, transparent);
  }
}

.gc-bar {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px 5px 13px;
  border-radius: 999px;
  background: var(--bg);
  border: 1px solid var(--border-strong);
  box-shadow: 0 0 18px -8px rgba(75, 128, 255, 0.16), var(--shadow-bar);
  font-size: 11.5px;
  color: var(--ink-sec);
  white-space: nowrap;
  overflow: hidden;
  transition: background-color 260ms ease, border-color 720ms ease, box-shadow 780ms ease, padding 260ms ease;
}

/* 旋转光晕亮起时隐藏静态描边，让 1.5px 流动光环无缝充当机身发光边框；熄灭淡出期间柔和接回原边框 */
.gc-bar-shell[data-glow="on"] .gc-bar {
  border-color: transparent;
  box-shadow: none;
}

.gc-bar-shell[data-glow="on"] .gc-bar[data-island="true"] {
  border-color: transparent;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08);
}

.gc-bar-shell[data-glow="fading"] .gc-bar {
  animation: gc-bar-border-return 980ms ease both;
}

.gc-bar-shell[data-glow="fading"] .gc-bar[data-island="true"] {
  animation: gc-bar-island-border-return 980ms ease both;
}

.gc-bar-live-group {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 22px;
  border: 0;
  background: transparent;
  max-width: 100%;
  min-width: 0;
  flex: 0 1 auto;
  animation: gc-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gc-bar-live-group[data-risk="high"] {
  background: transparent;
  border: 0;
}

.gc-bar-live {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 22px;
  padding: 0 2px;
  border-radius: 0;
  background: transparent;
  border: 0;
  color: var(--ink-sec);
  font-size: 11.5px;
  font-weight: 480;
  white-space: nowrap;
  max-width: 100%;
  min-width: 0;
  flex: 0 1 auto;
  overflow: hidden;
  text-overflow: ellipsis;
  animation: gc-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}

.gc-bar-live-group .gc-bar-live {
  height: 100%;
  border: 0;
  border-radius: 0;
  background: transparent;
  padding: 0 2px;
  animation: none;
}

.gc-bar-live-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@keyframes gc-live-fade-out {
  from {
    opacity: 1;
    transform: translateY(0);
  }
  to {
    opacity: 0;
    transform: translateY(1px);
  }
}

.gc-bar-live[data-fading="true"] {
  animation: gc-live-fade-out 1200ms cubic-bezier(0.22, 1, 0.36, 1) forwards;
}

.gc-bar-live[data-risk="high"] {
  background: transparent;
  border: 0;
  color: var(--danger);
  font-weight: 540;
}

.gc-bar-live-group[data-risk="high"] .gc-bar-live {
  background: transparent;
}

.gc-bar-live-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  flex: none;
  background: var(--cobalt);
  animation: gc-live-pulse 1.5s ease-out infinite;
}

.gc-bar-live[data-risk="high"] .gc-bar-live-dot {
  background: var(--danger);
}

.gc-stop-pill {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  height: 20px;
  padding: 0 6px;
  border: 1px solid color-mix(in srgb, var(--danger) 32%, transparent);
  border-radius: 999px;
  background: var(--danger-soft);
  color: var(--danger);
  font-size: 11px;
  font-weight: 580;
  white-space: nowrap;
  flex: none;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease, transform 0.1s ease;
}
.gc-stop-pill:hover:not(:disabled) {
  background: color-mix(in srgb, var(--danger) 24%, transparent);
}
.gc-stop-pill:active:not(:disabled) { transform: scale(0.94); }
.gc-stop-pill:disabled { opacity: 0.6; cursor: default; }
.gc-stop-sq {
  width: 6.5px;
  height: 6.5px;
  border-radius: 1.5px;
  background: currentColor;
  flex: none;
}

/* 顶部灵动岛形态：同节点单结构，紧凑态与展开态通过外框宽 + 内部抽屉区双向对称过渡 */
.gc-bar[data-island="true"] {
  --island-border: rgba(255, 255, 255, 0.26);
  justify-content: flex-start;
  background: #090a0e;
  border-color: var(--island-border);
  padding: 5px 10px 5px 14px;
  gap: 0;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.36);
}

.gc-root[data-theme="light"] .gc-bar[data-island="true"] {
  --island-border: rgba(15, 23, 42, 0.24);
  background: #ffffff;
  border-color: var(--island-border);
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.1);
}

.gc-bar[data-island="true"] .gc-brand-pill {
  gap: 7px;
  margin-right: 0;
  font-size: 12px;
  line-height: 20px;
  flex: none;
}

/* 顶部灵动岛右侧抽屉区：展开时向外滑出显露，收回时留在 DOM 内向内滑回并淡出，绝不瞬间消失 */
.gc-bar[data-island="true"] .gc-island-extra {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: none;
  white-space: nowrap;
  padding-left: 7px;
  opacity: 1;
  transform: translateX(0);
  visibility: visible;
  transition:
    opacity 220ms ease 45ms,
    transform 340ms cubic-bezier(0.22, 1, 0.36, 1),
    visibility 0ms linear 0ms;
}

/* 顶部灵动岛默认收拢态：左右严格对称（左 14px + 图标与名称 + 右 14px），悬停/点击/有活动时双向抽屉展开/收回 */
.gc-bar[data-island="true"][data-island-compact="true"] {
  padding: 5px 14px;
  cursor: pointer;
}
.gc-bar[data-island="true"][data-island-compact="true"]:hover {
  background: #101219;
  border-color: rgba(255, 255, 255, 0.42);
}
.gc-root[data-theme="light"] .gc-bar[data-island="true"][data-island-compact="true"]:hover {
  background: #f8fafd;
  border-color: rgba(15, 23, 42, 0.38);
}
.gc-bar[data-island="true"][data-island-compact="true"] .gc-island-extra {
  opacity: 0;
  transform: translateX(-10px);
  visibility: hidden;
  pointer-events: none;
  transition:
    opacity 210ms ease 25ms,
    transform 300ms cubic-bezier(0.32, 0.94, 0.54, 1),
    visibility 0ms linear 250ms;
}
.gc-bar-btn-text-cap {
  display: inline-block;
  max-width: 148px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.gc-bar[data-island="true"] .gc-bar-btn-text-cap {
  max-width: 164px;
}


.gc-bar-left {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: nowrap;
  flex: 1 1 auto;
  min-width: 0;
  overflow: visible;
}

.gc-bar-left[data-records-trigger="true"] {
  height: 25px;
  padding: 0 8px 0 5px;
  margin-left: -5px;
  border-radius: 999px;
  cursor: pointer;
  transition: background-color 0.14s ease;
}

.gc-bar-left[data-records-trigger="true"]:hover {
  background: color-mix(in srgb, var(--bg-elev) 72%, transparent);
}

.gc-bar-left[data-records-trigger="true"][data-active="true"] {
  background: var(--bg-elev);
}

.gc-bar-left[data-records-trigger="true"]:hover .gc-bar-live {
  color: var(--ink);
}

.gc-bar-records-hint {
  font-size: 11px;
  font-weight: 450;
  color: var(--ink-muted);
  opacity: 0;
  transition: opacity 0.16s ease;
  pointer-events: none;
  user-select: none;
  white-space: nowrap;
}

.gc-bar-left[data-records-trigger="true"]:hover .gc-bar-records-hint,
.gc-bar-left[data-records-trigger="true"]:focus-visible .gc-bar-records-hint {
  opacity: 0.72;
}

.gc-bar-left[data-records-trigger="true"][data-active="true"] .gc-bar-records-hint {
  opacity: 0.88;
  color: var(--ink-sec);
}

.gc-bar-right {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: nowrap;
  flex: 0 0 auto;
}

.gc-island-sep {
  display: none;
  width: 1px;
  height: 14px;
  background: var(--border-strong);
  flex: none;
}

.gc-bar[data-island="true"] .gc-island-sep {
  display: inline-block;
}

.gc-brand-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 560;
  letter-spacing: -0.01em;
  color: var(--ink);
  margin-right: 2px;
}

.gc-bar-sep {
  width: 1px;
  height: 12px;
  background: var(--border-strong);
  margin: 0 2px;
  flex: none;
}

.gc-status-mark {
  position: relative;
  display: inline-flex;
  flex: none;
  width: 18px;
  height: 18px;
  margin-right: 2px;
}
.gc-status-mark img { width: 100%; height: 100%; }
.gc-status-mark .gc-dot {
  position: absolute;
  bottom: 0;
  right: -1px;
  outline: 1px solid var(--bg);
}
.gc-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ink-muted);
  flex: none;
}
.gc-dot[data-s="ready"] {
  background: var(--ok);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 20%, transparent);
}
.gc-dot[data-s="calling"] {
  background: var(--cobalt);
  animation: gc-live-pulse 1.5s ease-out infinite;
}
.gc-dot[data-s="calling-paused"] {
  background: var(--cobalt);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--cobalt) 22%, transparent);
}
.gc-dot[data-s="calling-high"] {
  background: var(--danger);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--danger) 24%, transparent);
}
.gc-dot[data-s="offline"] { background: var(--warn); }
.gc-dot[data-s="error"] { background: var(--danger); }
.gc-dot[data-absorb="true"] {
  animation: gc-dot-absorb 620ms cubic-bezier(0.22, 1, 0.36, 1) both !important;
}

@keyframes gc-dot-absorb {
  0% {
    transform: scale(1);
    box-shadow: 0 0 0 2px color-mix(in srgb, var(--cobalt) 32%, transparent);
  }
  42% {
    transform: scale(1.65);
    box-shadow: 0 0 12px 3px color-mix(in srgb, var(--cobalt) 72%, transparent);
  }
  100% {
    transform: scale(1);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 20%, transparent);
  }
}

.gc-bar-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 25px;
  padding: 0 9px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--ink-muted);
  font-size: 11.5px;
  font-weight: 520;
  white-space: nowrap;
  flex: none;
  transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease;
}
.gc-bar-icon-btn {
  padding: 0 6px;
  min-width: 25px;
  justify-content: center;
  gap: 3px;
}
.gc-bar-count {
  display: inline-block;
  font-size: 10.5px;
  font-weight: 620;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}
.gc-bar-count[data-tick="true"] {
  animation: gc-count-step 250ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes gc-count-step {
  0% { opacity: 0.35; transform: translateY(-4px) scale(1.22); }
  100% { opacity: 1; transform: translateY(0) scale(1); }
}

/* 激活按钮形态变换：插头旋转融合成小点 -> 变色为绿 -> 展开成对号 */
.gc-bar-btn[data-morphing="true"] {
  animation: gc-act-btn-morph 1150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes gc-act-btn-morph {
  0%, 36% {
    background: var(--cobalt-soft);
    border-color: color-mix(in srgb, var(--cobalt) 30%, transparent);
    color: var(--cobalt-ink);
  }
  64%, 100% {
    background: var(--ok-soft);
    border-color: color-mix(in srgb, var(--ok) 32%, transparent);
    color: var(--ok);
  }
}
.gc-act-morph {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 13px;
  height: 13px;
}
.gc-act-plug,
.gc-act-check,
.gc-act-dot {
  position: absolute;
  inset: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
}
.gc-act-plug {
  color: var(--cobalt-ink);
  animation: gc-act-plug-spin 1150ms cubic-bezier(0.4, 0, 0.2, 1) both;
}
@keyframes gc-act-plug-spin {
  0% { opacity: 1; transform: rotate(0deg) scale(1); }
  34% { opacity: 0; transform: rotate(240deg) scale(0.12); }
  100% { opacity: 0; transform: rotate(240deg) scale(0); }
}
.gc-act-dot {
  width: 6px;
  height: 6px;
  margin: auto;
  border-radius: 50%;
  background: var(--cobalt);
  box-shadow: 0 0 8px color-mix(in srgb, var(--cobalt) 60%, transparent);
  animation: gc-act-dot-morph 1150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes gc-act-dot-morph {
  0%, 18% { opacity: 0; transform: scale(0.2); background: var(--cobalt); }
  36% {
    opacity: 1;
    transform: scale(1.15);
    background: var(--cobalt);
    box-shadow: 0 0 8px color-mix(in srgb, var(--cobalt) 65%, transparent);
  }
  58% {
    opacity: 1;
    transform: scale(1.3);
    background: var(--ok);
    box-shadow: 0 0 12px color-mix(in srgb, var(--ok) 78%, transparent);
  }
  72%, 100% {
    opacity: 0;
    transform: scale(0.25);
    background: var(--ok);
    box-shadow: 0 0 0 transparent;
  }
}
.gc-act-check {
  color: var(--ok);
  animation: gc-act-check-expand 1150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
.gc-act-check svg path {
  stroke-dasharray: 28;
  stroke-dashoffset: 28;
  animation: gc-act-check-draw 1150ms cubic-bezier(0.22, 1, 0.36, 1) both;
}
@keyframes gc-act-check-expand {
  0%, 58% { opacity: 0; transform: scale(0.3) rotate(-26deg); }
  82% { opacity: 1; transform: scale(1.12) rotate(4deg); }
  100% { opacity: 1; transform: scale(1) rotate(0deg); }
}
@keyframes gc-act-check-draw {
  0%, 60% { stroke-dashoffset: 28; }
  94%, 100% { stroke-dashoffset: 0; }
}

/* 消息归零粒子飞向最左侧光点层 */
.gc-particle-layer {
  position: absolute;
  inset: 0;
  pointer-events: none;
  overflow: visible;
  z-index: 8;
}
.gc-note-particle {
  position: absolute;
  left: 0;
  top: 0;
  border-radius: 50%;
  background: var(--cobalt);
  box-shadow: 0 0 7px color-mix(in srgb, var(--cobalt) 85%, transparent);
  will-change: transform, opacity;
  animation: gc-particle-fly var(--dur, 580ms) cubic-bezier(0.32, 0.08, 0.24, 1) var(--delay, 0ms) forwards;
}
.gc-note-particle[data-tone="warn"] {
  background: var(--warn);
  box-shadow: 0 0 7px color-mix(in srgb, var(--warn) 85%, transparent);
}
@keyframes gc-particle-fly {
  0% {
    opacity: 0;
    transform: translate3d(var(--sx), var(--sy), 0) scale(0.4);
  }
  18% {
    opacity: 1;
    transform: translate3d(var(--bx), var(--by), 0) scale(1.15);
  }
  62% {
    opacity: 0.95;
    transform: translate3d(var(--mx), var(--my), 0) scale(0.9);
  }
  92% {
    opacity: 0.85;
    transform: translate3d(var(--tx), var(--ty), 0) scale(0.55);
  }
  100% {
    opacity: 0;
    transform: translate3d(var(--tx), var(--ty), 0) scale(0.15);
  }
}

@media (prefers-reduced-motion: reduce) {
  .gc-bar-btn[data-morphing="true"],
  .gc-act-plug,
  .gc-act-dot,
  .gc-act-check,
  .gc-act-check svg path,
  .gc-bar-count[data-tick="true"],
  .gc-dot[data-absorb="true"],
  .gc-note-particle {
    animation: none !important;
  }
}
.gc-bar-btn:hover { background: var(--bg-elev); color: var(--ink); }
.gc-bar-btn[data-active="true"] {
  background: var(--bg-elev);
  border-color: var(--border-strong);
  color: var(--ink);
}
.gc-bar-btn[data-tone="cobalt"] {
  background: var(--cobalt-soft);
  border-color: color-mix(in srgb, var(--cobalt) 26%, transparent);
  color: var(--cobalt-ink);
  font-weight: 580;
}
.gc-bar-btn[data-tone="cobalt"]:hover {
  background: color-mix(in srgb, var(--cobalt) 24%, transparent);
}
.gc-bar-btn[data-tone="warn"] {
  background: var(--warn-soft);
  border-color: color-mix(in srgb, var(--warn) 26%, transparent);
  color: var(--warn);
  font-weight: 560;
}
.gc-bar-btn[data-tone="auto"] {
  background: var(--auto-soft);
  border-color: var(--auto-border);
  color: var(--auto-ink);
  font-weight: 560;
}
.gc-bar-btn[data-tone="auto"]:hover {
  background: color-mix(in srgb, var(--auto) 20%, transparent);
  border-color: color-mix(in srgb, var(--auto) 44%, transparent);
}
.gc-bar-btn[data-tone="danger"] {
  background: var(--danger-soft);
  border-color: color-mix(in srgb, var(--danger) 28%, transparent);
  color: var(--danger);
  font-weight: 560;
}
.gc-bar-btn[data-tone="ok"] {
  background: var(--ok-soft);
  border-color: color-mix(in srgb, var(--ok) 32%, transparent);
  color: var(--ok);
  font-weight: 580;
}

.gc-connector-picker {
  width: 100%;
  max-width: 460px;
  align-self: center;
  padding: 13px 15px;
  border-radius: 16px;
  background: var(--bg-grad);
  border: 1px solid var(--border-strong);
  box-shadow: var(--inner-highlight), var(--shadow);
  display: flex;
  flex-direction: column;
  gap: 10px;
  animation: gc-enter 160ms cubic-bezier(0.2, 0.85, 0.25, 1);
}
.gc-connector-picker-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.gc-connector-picker-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}
.gc-connector-picker-sub {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-sec);
}
.gc-connector-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}
.gc-connector-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 12px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--cobalt) 34%, var(--border-strong));
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-size: 12px;
  font-weight: 560;
  transition: background-color 0.14s ease, border-color 0.14s ease;
}
.gc-connector-chip:hover {
  background: color-mix(in srgb, var(--cobalt) 24%, transparent);
  border-color: color-mix(in srgb, var(--cobalt) 55%, transparent);
}
.gc-connector-inline-form {
  display: flex;
  align-items: center;
  gap: 8px;
}
.gc-connector-inline-form .gc-ws-input {
  flex: 1 1 auto;
  min-width: 0;
}
.gc-connector-inline-form .gc-btn-primary {
  flex: none;
  white-space: nowrap;
}

.gc-toast {
  display: inline-flex;
  align-items: center;
  align-self: center;
  max-width: 100%;
  gap: 6px;
  padding: 7px 13px;
  border-radius: 999px;
  background: var(--bg-elev);
  border: 1px solid var(--border-strong);
  color: var(--ink);
  font-size: 12px;
  font-weight: 500;
  box-shadow: var(--inner-highlight), var(--shadow);
  animation: gc-enter 150ms cubic-bezier(0.2, 0.85, 0.25, 1);
}
.gc-toast[data-tone="ok"] {
  background: color-mix(in srgb, var(--ok) 18%, var(--bg-elev));
  border-color: color-mix(in srgb, var(--ok) 38%, var(--border-strong));
  color: var(--ok);
}
.gc-toast[data-tone="error"] {
  background: var(--danger-solid);
  border-color: transparent;
  color: #ffffff;
}

/* ========================================================
 * 4. 首次未安装 / 服务离线 3 步新手引导卡片
 * ======================================================== */
.gc-setup {
  display: flex;
  flex-direction: column;
  gap: 11px;
}

.gc-setup-intro {
  margin: 0;
  font-size: 12.5px;
  color: var(--ink-sec);
  line-height: 1.55;
}

.gc-setup-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.gc-setup-step {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 9px 11px;
}

.gc-setup-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}

.gc-setup-num {
  width: 19px;
  height: 19px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-size: 11px;
  font-weight: 600;
  flex: none;
}

.gc-setup-title {
  font-size: 12.5px;
  font-weight: 560;
  color: var(--ink);
}

.gc-setup-cmd-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 8px;
  background: var(--bg);
  border: 1px solid var(--border);
}

.gc-setup-cmd {
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--code-accent);
  overflow-wrap: anywhere;
  line-height: 1.4;
}

.gc-copy-btn {
  flex: none;
  height: 24px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--ink);
  font-size: 11px;
  font-weight: 540;
}
.gc-copy-btn:hover { background: var(--bg-hover); }

.gc-setup-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

/* ========================================================
 * 5. 中途插话（owner_notes）抽屉样式
 * ======================================================== */
.gc-notes-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.gc-notes-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.gc-notes-seg {
  display: inline-flex;
  padding: 2px;
  border-radius: 999px;
  background: var(--bg-deep);
  border: 1px solid var(--border);
  gap: 2px;
}

.gc-notes-seg-btn {
  border: 0;
  background: transparent;
  color: var(--ink-muted);
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 11.5px;
  font-weight: 520;
  cursor: pointer;
  transition: background-color 0.14s ease, color 0.14s ease;
}

.gc-notes-seg-btn[aria-pressed="true"][data-mode="note"] {
  background: var(--cobalt-soft);
  color: var(--cobalt-ink);
  font-weight: 600;
}

.gc-notes-seg-btn[aria-pressed="true"][data-mode="steer"] {
  background: var(--danger-soft);
  color: var(--danger);
  font-weight: 600;
}

.gc-notes-hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--ink-muted);
  line-height: 1.45;
}

.gc-notes-hint[data-mode="steer"] {
  color: var(--danger);
}

.gc-notes-select {
  width: 100%;
  height: 30px;
  padding: 0 9px;
  border-radius: 9px;
  border: 1px solid var(--border-strong);
  background: var(--bg-deep);
  color: var(--ink);
  font: inherit;
  font-size: 12px;
}

.gc-notes-composer {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.gc-notes-textarea {
  width: 100%;
  box-sizing: border-box;
  min-height: 54px;
  resize: vertical;
  padding: 8px 10px;
  border-radius: 10px;
  border: 1px solid var(--border-strong);
  background: var(--bg-deep);
  color: var(--ink);
  font: inherit;
  font-size: 12.5px;
  line-height: 1.45;
}

.gc-notes-textarea:focus {
  outline: none;
  border-color: var(--cobalt);
}

.gc-notes-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.gc-notes-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.gc-note-row {
  background: var(--bg-deep);
  border: 1px solid var(--border);
  border-radius: 11px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.gc-note-row[data-status="queued"][data-mode="steer"] {
  border-color: color-mix(in srgb, var(--danger) 40%, var(--border));
}

.gc-note-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.gc-note-tags {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.gc-note-time {
  font-size: 11px;
  color: var(--ink-muted);
}

.gc-note-text {
  margin: 0;
  font-size: 12.5px;
  color: var(--ink);
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.gc-note-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.gc-note-meta {
  font-size: 11px;
  color: var(--ink-muted);
  overflow-wrap: anywhere;
}

/* ========================================================
 * 6. 仓库版本更新提醒（克制角标 + 设置抽屉横幅 + 底部版本行）
 * ======================================================== */
.gc-update-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--cobalt);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--cobalt) 26%, transparent);
  flex: none;
  margin-left: 1px;
}

.gc-update-banner {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px 11px;
  margin-bottom: 10px;
  border-radius: 12px;
  background: var(--cobalt-soft);
  border: 1px solid color-mix(in srgb, var(--cobalt) 30%, transparent);
}

.gc-update-banner-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.gc-update-banner-title {
  margin: 0;
  font-size: 12.5px;
  font-weight: 620;
  color: var(--cobalt-ink);
}

.gc-update-banner-ver {
  font-size: 11px;
  color: var(--ink-muted);
  font-family: var(--mono);
}

.gc-update-banner-sub {
  margin: 0;
  font-size: 11.5px;
  color: var(--ink-sec);
  line-height: 1.45;
}

.gc-update-banner-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.gc-update-link-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 26px;
  padding: 0 11px;
  border-radius: 8px;
  background: var(--cobalt-grad);
  color: #fff;
  font-size: 11.5px;
  font-weight: 580;
  text-decoration: none;
  transition: filter 0.14s ease;
}

.gc-update-link-btn:hover {
  filter: brightness(1.06);
}

.gc-version-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px solid var(--border);
  font-size: 11px;
  color: var(--ink-muted);
}

.gc-version-meta {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gc-version-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.gc-version-link {
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--cobalt-ink);
  font-size: 11px;
  font-weight: 540;
  text-decoration: none;
  cursor: pointer;
}

.gc-version-link:hover:not(:disabled) {
  text-decoration: underline;
}

.gc-version-link:disabled {
  opacity: 0.5;
  cursor: default;
}
`;

export function compareReleaseVersions(a, b) {
  const parse = (raw) => {
    const cleaned = String(raw ?? "").trim().replace(/^v/i, "");
    const m = cleaned.match(/^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?/);
    if (!m) return null;
    return {
      major: Number(m[1] || 0),
      minor: Number(m[2] || 0),
      patch: Number(m[3] || 0),
      pre: m[4] || "",
    };
  };
  const pa = parse(a);
  const pb = parse(b);
  if (!pa || !pb) return 0;
  for (const key of ["major", "minor", "patch"]) {
    if (pa[key] !== pb[key]) return pa[key] > pb[key] ? 1 : -1;
  }
  if (!pa.pre && !pb.pre) return 0;
  if (!pa.pre) return 1;
  if (!pb.pre) return -1;
  return pa.pre === pb.pre ? 0 : pa.pre > pb.pre ? 1 : -1;
}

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

function supportsCommandPolicy(dash, rawPolicy = null) {
  return Boolean(
    dash?.capabilities?.command ||
      (rawPolicy && typeof rawPolicy === "object" && Object.prototype.hasOwnProperty.call(rawPolicy, "command"))
  );
}

function defaultPolicy(connectionId, project, installedPlugins = [], withCommand = false) {
  const tasks = {};
  for (const t of project?.tasks ?? []) tasks[t] = "deny";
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
  const allowed = new Set(project?.tasks ?? []);
  const tasks = { ...base.tasks };
  if (raw.tasks && typeof raw.tasks === "object") {
    for (const [k, v] of Object.entries(raw.tasks)) {
      if (allowed.has(k)) tasks[k] = pick(v);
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

// 审批模式：读取放行，其余均需确认
// 完全放开（自动放行）：全部核心、命令行、任务与已装插件权限均 allow（并同步联动自动跳过网页自带确认小卡）
function buildPresetPolicy(mode, connectionId, project, installedPlugins = [], withCommand = false) {
  const val = mode === "auto" ? "allow" : "ask";
  const tasks = {};
  for (const t of project?.tasks ?? []) tasks[t] = val;
  const plugins = {};
  for (const pl of installedPlugins) {
    if (pl?.permissionKey) plugins[pl.permissionKey] = val;
  }
  const policy = {
    connectionId,
    read: "allow",
    write: val,
    delete: val,
    push: val,
    power: val,
    tasks,
    plugins,
  };
  if (withCommand) {
    policy.command = val;
    policy.commandAllowPrefixes = [];
  }
  return policy;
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

function isEditableElement(node) {
  if (!node || !(node instanceof HTMLElement)) return false;
  const tag = node.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  if (node.isContentEditable) return true;
  return false;
}

function isVisibleRect(rect, minW = 24, minH = 16) {
  return Boolean(
    rect &&
      rect.width >= minW &&
      rect.height >= minH &&
      rect.bottom > 0 &&
      rect.top < window.innerHeight &&
      rect.right > 0 &&
      rect.left < window.innerWidth
  );
}

function findComposerPill(rootDoc) {
  const explicit = rootDoc.querySelector("[data-gemini-connect-composer]");
  if (explicit) return { pill: explicit, explicit: true };

  // 优先直接命中 Gemini 输入胶囊主体；会话页若短暂并存多个视图（如首页退出中+缓存旧会话进入），优先选最靠底部的可见输入框
  const preferLowest = !/^\/(?:u\/\d+\/)?(?:app\/?)?$/.test(location.pathname || "/");
  const maxW = Math.min(window.innerWidth * 0.94, 1000);
  for (const sel of ["input-area-v2", ".text-input-field"]) {
    let best = null;
    let bestBottom = -Infinity;
    for (const found of rootDoc.querySelectorAll(sel)) {
      const rect = found.getBoundingClientRect();
      if (isVisibleRect(rect, 220, 34) && rect.width <= maxW) {
        if (!preferLowest) return { pill: found, explicit: false };
        if (rect.bottom > bestBottom) {
          bestBottom = rect.bottom;
          best = found;
        }
      }
    }
    if (best) return { pill: best, explicit: false };
  }

  // 兜底：从真实可编辑输入框往上找最紧凑的输入胶囊外框（止于 input-container 之前）
  const boxes = [...rootDoc.querySelectorAll('rich-textarea, [contenteditable="true"][role="textbox"], textarea')];
  for (const box of boxes) {
    const aria = (box.getAttribute("aria-label") || "").toLowerCase();
    if (aria.includes("搜索") || aria.includes("search")) continue;
    const r = box.getBoundingClientRect();
    if (!isVisibleRect(r, 150, 20)) continue;
    let best = box;
    let cur = box.parentElement;
    for (let depth = 0; depth < 6 && cur && cur !== rootDoc.body; depth++) {
      const tag = cur.tagName.toLowerCase();
      if (tag === "input-container" || cur.classList?.contains("input-area-container")) break;
      const cr = cur.getBoundingClientRect();
      if (cr.width > Math.min(window.innerWidth * 0.92, 980) || cr.height > 260) break;
      if (cr.width >= 220 && cr.height >= 34) best = cur;
      cur = cur.parentElement;
    }
    return { pill: best, explicit: false };
  }
  return null;
}

function detectPageTheme(doc) {
  const bg = getComputedStyle(doc.body || doc.documentElement).backgroundColor || "";
  const m = bg.match(/rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i);
  if (!m) return null;
  const lum = 0.2126 * Number(m[1]) + 0.7152 * Number(m[2]) + 0.0722 * Number(m[3]);
  return lum > 160 ? "light" : "dark";
}

function computeSafeZIndex(doc) {
  const overlay = doc.querySelector(".cdk-overlay-container");
  if (overlay) {
    const z = parseInt(getComputedStyle(overlay).zIndex, 10);
    if (Number.isFinite(z) && z > 20) {
      return Math.max(10, z - 8);
    }
  }
  return 992;
}

function isHomeUrlPath(pathname = location.pathname || "/") {
  return /^\/(?:u\/\d+\/)?(?:app\/?)?$/.test(pathname);
}

function estimateMainCenterX(doc, vw) {
  for (const sel of ["bard-sidenav", "side-navigation-v2", "mat-sidenav"]) {
    const nav = doc.querySelector(sel);
    if (!nav) continue;
    const r = nav.getBoundingClientRect();
    if (r.width >= 48 && r.width < vw * 0.45 && r.left <= 8 && r.right > 40) {
      return (r.right + vw) / 2;
    }
  }
  return vw / 2;
}

export const BUILTIN_GEMINI_APPS = new Set([
  "google keep",
  "google tasks",
  "google drive",
  "google 云端硬盘",
  "google calendar",
  "google 日历",
  "google contacts",
  "contacts",
  "联系人",
  "google photos",
  "google 相册",
  "gemini notebook",
  "notebook",
  "gmail",
  "google docs",
  "google 文档",
  "google sheets",
  "google 表格",
  "google slides",
  "google 幻灯片",
  "google workspace",
  "workspace",
  "google maps",
  "google 地图",
  "google flights",
  "google 机票",
  "google hotels",
  "google 酒店",
  "youtube",
  "youtube music",
  "verify ai",
  "spotify",
  "whatsapp",
  "messages",
  "phone",
  "utilities",
  "openstax",
  "github",
]);

function normalizeConnectorName(value) {
  return String(value ?? "")
    .replace(/[\u200b-\u200d\ufeff]/g, "")
    .replace(/^@+/, "")
    .replace(/\s+/g, " ")
    .trim();
}

function isSkillFooterText(text) {
  const s = String(text ?? "").trim().toLowerCase();
  return /^查看所有\s*skill/.test(s) || /^view all\s*skills?/.test(s) || /^see all\s*skills?/.test(s);
}

function isAppFooterText(text) {
  const s = String(text ?? "").trim().toLowerCase();
  return (
    /^查看所有(?:已)?(?:关联的?应用|应用|扩展程序|連結的應用程式|應用程式|擴充功能)/.test(s) ||
    /^管理(?:已)?(?:关联的?应用|应用|扩展程序|連結的應用程式|應用程式|擴充功能)/.test(s) ||
    /^(?:view|see)\s+all\s*(?:connected\s*)?(?:apps|extensions)/.test(s) ||
    /^manage\s*(?:all\s*)?(?:connected\s*)?(?:apps|extensions)/.test(s)
  );
}

// Gemini 输入框「+」附件/工具菜单常驻项（非 @ 连接器，绝不能当成自定义 MCP 候选）
const NON_CONNECTOR_MENU_RE =
  /^(?:上传文件|上传图片|上传照片|从云端硬盘添加|从\s*google\s*云端硬盘添加|添加文件|导入代码|拍照|截图|upload\s+files?|upload\s+(?:image|photo)s?|add\s+from\s+(?:google\s+)?drive|import\s+code|take\s+photo|attach\s+files?)(?:[\s.,，。:：]|$)/i;

function isNonConnectorMenuText(text) {
  return NON_CONNECTOR_MENU_RE.test(String(text ?? "").trim());
}

const BUILTIN_SKILL_DESC_RE = /(?:可重复使用的指令|reusable\s+instructions?)/i;
const BUILTIN_SKILL_PREFIX_RE = /^skills?(?:\s*[,，:：]|\s+[-–—](?:\s+|$))/i;

function isBuiltinSkillName(name) {
  return /^skills?$/i.test(normalizeConnectorName(name));
}

function isDisallowedConnectorName(value) {
  const norm = normalizeConnectorName(value);
  if (!norm) return false;
  return (
    isNonConnectorMenuText(norm) ||
    isBuiltinSkillName(norm) ||
    BUILTIN_SKILL_PREFIX_RE.test(norm) ||
    BUILTIN_SKILL_DESC_RE.test(norm)
  );
}

function sanitizeConnectorName(value) {
  const raw = normalizeConnectorName(value);
  return !raw || isDisallowedConnectorName(raw) ? "" : raw;
}

function isNavigationHref(href) {
  const s = String(href ?? "").trim();
  if (!s) return false;
  return !s.startsWith("#") && !/^javascript:/i.test(s);
}

function isBuiltinSkillMenuItem({ name, rawText, aria, href }) {
  if (isBuiltinSkillName(name)) return true;
  if (/(?:^|\/)(?:customize\/)?skills?(?:[/?#]|$)/i.test(String(href ?? ""))) return true;
  const combined = `${rawText || ""}\n${aria || ""}`;
  if (BUILTIN_SKILL_DESC_RE.test(combined)) return true;
  return (
    BUILTIN_SKILL_PREFIX_RE.test(String(rawText ?? "").trim()) ||
    BUILTIN_SKILL_PREFIX_RE.test(String(aria ?? "").trim())
  );
}

function getGroupLabelText(groupEl, doc) {
  if (!groupEl) return "";
  const direct = (groupEl.getAttribute?.("aria-label") || "").trim();
  if (direct) return direct;
  const labelledBy = (groupEl.getAttribute?.("aria-labelledby") || "").trim();
  if (labelledBy) {
    const root = typeof groupEl.getRootNode === "function" ? groupEl.getRootNode() : null;
    const parts = labelledBy
      .split(/\s+/)
      .map((id) => {
        const node =
          (typeof root?.getElementById === "function" ? root.getElementById(id) : null) ||
          (typeof doc?.getElementById === "function" ? doc.getElementById(id) : null);
        return (node?.textContent || "").trim();
      })
      .filter(Boolean);
    if (parts.length > 0) return parts.join(" ");
  }
  return "";
}

function isConnectedAppsGroupLabel(text) {
  const s = String(text ?? "").trim().toLowerCase();
  if (!s) return false;
  return (
    /^(?:(?:已)?关联的?应用|(?:已)?連結的應用程式|扩展程序|擴充功能)$/.test(s) ||
    /^(?:connected\s+)?apps?$/.test(s) ||
    /^extensions?$/.test(s)
  );
}

function isSkillGroupLabel(text) {
  const s = String(text ?? "").trim().toLowerCase();
  if (!s) return false;
  return /^skills?$/.test(s) || /^(?:我的\s*)?技能$/.test(s);
}

export function parseMentionMenuItem(elNode) {
  if (!elNode) return null;
  const aria = (elNode.getAttribute?.("aria-label") || "").trim();
  const rawInner = (elNode.innerText ?? elNode.textContent ?? "").trim();
  const rawText = rawInner || aria;
  if (!rawText) return null;

  const ancestorLink = elNode.closest?.("a[href]") || elNode.closest?.("a");
  const selfOrAncestorHref =
    (elNode.getAttribute?.("href") || "").trim() ||
    (ancestorLink?.getAttribute?.("href") || "").trim();
  const childLink = elNode.querySelector?.("a[href]") || elNode.querySelector?.("a");
  const childHref = (childLink?.getAttribute?.("href") || "").trim();
  const href = selfOrAncestorHref || childHref;
  const isSkillFooter = isSkillFooterText(rawText) || isSkillFooterText(aria);
  const isAppFooter = isAppFooterText(rawText) || isAppFooterText(aria);

  // 标题优先取显式标题元素，否则取首行（若首行含逗号描述，如 aria-label "Google Keep, This tool..." 则切首段）
  let titleText = "";
  const titleNode = elNode.querySelector?.(
    '[class*="title"], [class*="name"], [data-test-id*="title"], [data-test-id*="name"], strong, h3, h4'
  );
  if (titleNode) {
    titleText = normalizeConnectorName(titleNode.textContent || "");
  }
  if (!titleText) {
    const firstLine = (rawInner || aria)
      .split(/\r?\n/)
      .map((l) => l.trim())
      .find(Boolean) || "";
    const commaIdx = firstLine.search(/[,，]/);
    titleText = normalizeConnectorName(commaIdx > 0 ? firstLine.slice(0, commaIdx) : firstLine);
  }
  if (!titleText) return null;

  const isBuiltinSkill =
    !isSkillFooter &&
    !isAppFooter &&
    isBuiltinSkillMenuItem({ name: titleText, rawText, aria, href });

  return {
    el: elNode,
    name: titleText,
    rawText,
    href,
    isNavigationLink: isNavigationHref(selfOrAncestorHref),
    isSkillFooter,
    isAppFooter,
    isFooterNav: isSkillFooter || isAppFooter,
    isBuiltinSkill,
  };
}

function isElementVisibleForMention(elNode) {
  if (!elNode || !elNode.isConnected) return false;
  if (elNode.closest?.("[data-gemini-connect-host]")) return false;
  if (elNode.getAttribute?.("aria-hidden") === "true" || elNode.hidden) return false;
  const rect = elNode.getBoundingClientRect?.();
  if (rect && (rect.width === 0 || rect.height === 0)) {
    // 兼容无布局测试 DOM（所有元素 rect 全 0 且无 innerWidth 约束时跳过纯 0 判定）
    const style = typeof getComputedStyle === "function" ? getComputedStyle(elNode) : null;
    if (style && (style.display === "none" || style.visibility === "hidden")) return false;
    if (typeof window !== "undefined" && window.innerWidth > 0 && rect.width === 0 && rect.height === 0 && !elNode.hasAttribute?.("data-gc-test-visible")) {
      return false;
    }
  }
  return true;
}

function querySelectorAllDeep(root, selector) {
  const out = [];
  const visit = (node) => {
    if (!node || typeof node.querySelectorAll !== "function") return;
    for (const found of node.querySelectorAll(selector)) {
      out.push(found);
    }
    for (const child of node.querySelectorAll("*")) {
      if (child.shadowRoot && !child.hasAttribute?.("data-gemini-connect-host")) {
        visit(child.shadowRoot);
      }
    }
  };
  visit(root);
  return out;
}

export function extractConnectorMenuCandidates(doc, { excludeNodes = null } = {}) {
  // 优先极速直查 Light DOM（Gemini @ 菜单位于 cdk-overlay-container 中），仅在无结果时再深度兜底 Shadow DOM
  const filterNode = (node) => (!excludeNodes || !excludeNodes.has(node)) && isElementVisibleForMention(node);
  let rawNodes = [...doc.querySelectorAll('[role="menuitem"], [role="option"]')].filter(filterNode);
  if (rawNodes.length === 0) {
    rawNodes = querySelectorAllDeep(doc, '[role="menuitem"], [role="option"]').filter(filterNode);
  }
  const parsed = rawNodes
    .map((node) => {
      const item = parseMentionMenuItem(node);
      if (!item) return null;
      return { ...item, groupEl: node.closest?.('[role="group"]') || null };
    })
    .filter((p) => p && !isNonConnectorMenuText(p.name) && !isNonConnectorMenuText(p.rawText));
  if (parsed.length === 0) {
    return { all: [], apps: [], customApps: [], autoDetectApps: [], skills: [], hasAppsGroup: false };
  }

  // 优先按「关联应用」role="group" 分组识别 apps；无分组结构时回退至 footer 位置切分
  const appsGroups = new Set();
  const skillGroups = new Set();
  for (const p of parsed) {
    if (!p.groupEl) continue;
    const label = getGroupLabelText(p.groupEl, doc);
    if (isConnectedAppsGroupLabel(label)) {
      appsGroups.add(p.groupEl);
    } else if (isSkillGroupLabel(label)) {
      skillGroups.add(p.groupEl);
    }
  }
  for (const p of parsed) {
    if (!p.groupEl) continue;
    if (p.isAppFooter) {
      appsGroups.add(p.groupEl);
      skillGroups.delete(p.groupEl);
    } else if (p.isSkillFooter && !appsGroups.has(p.groupEl)) {
      skillGroups.add(p.groupEl);
    }
  }

  const hasAppsGroup = appsGroups.size > 0;
  const skillFooterIdx = parsed.findIndex((p) => p.isSkillFooter);
  const appFooterIdx = parsed.findIndex((p) => p.isAppFooter);

  const items = [];
  for (let i = 0; i < parsed.length; i++) {
    const p = parsed[i];
    if (p.isFooterNav) continue;
    let inAppsGroup = Boolean(p.groupEl && appsGroups.has(p.groupEl));
    let section = "app";
    if (p.isBuiltinSkill) {
      section = "skill";
      inAppsGroup = false;
    } else if (p.isNavigationLink) {
      section = "other";
      inAppsGroup = false;
    } else if (hasAppsGroup) {
      if (inAppsGroup) {
        if (skillFooterIdx >= 0 && i < skillFooterIdx) {
          section = "skill";
          inAppsGroup = false;
        } else if (appFooterIdx >= 0 && i > appFooterIdx) {
          section = "other";
          inAppsGroup = false;
        } else {
          section = "app";
        }
      } else if ((p.groupEl && skillGroups.has(p.groupEl)) || (skillFooterIdx >= 0 && i < skillFooterIdx)) {
        section = "skill";
      } else {
        section = "other";
      }
    } else {
      if ((p.groupEl && skillGroups.has(p.groupEl)) || (skillFooterIdx >= 0 && i < skillFooterIdx)) {
        section = "skill";
      } else if (appFooterIdx >= 0 && i > appFooterIdx) {
        section = "other";
      }
    }
    items.push({ ...p, section, inAppsGroup });
  }

  const apps = items.filter((it) => it.section === "app");
  const skills = items.filter((it) => it.section === "skill");
  const customApps = apps.filter((it) => !BUILTIN_GEMINI_APPS.has(it.name.toLowerCase()));
  let autoDetectApps = [];
  if (hasAppsGroup) {
    autoDetectApps = customApps.filter((it) => it.inAppsGroup);
  } else if (appFooterIdx >= 0) {
    autoDetectApps = customApps;
  }
  return {
    all: items,
    apps,
    customApps,
    autoDetectApps,
    skills,
    hasAppsGroup,
  };
}

export function findComposerEditor(doc, pillEl = null) {
  const selectors = [
    '[contenteditable="true"][role="textbox"]',
    'rich-textarea [contenteditable="true"]',
    '[contenteditable="true"]',
    "textarea",
  ];
  const scopes = pillEl && pillEl.isConnected ? [pillEl, doc] : [doc];
  for (const scope of scopes) {
    for (const sel of selectors) {
      for (const candidate of scope.querySelectorAll(sel)) {
        if (candidate.closest?.("[data-gemini-connect-host]")) continue;
        const aria = (candidate.getAttribute?.("aria-label") || "").toLowerCase();
        if (aria.includes("搜索") || aria.includes("search")) continue;
        const rect = candidate.getBoundingClientRect?.();
        if (rect && rect.width === 0 && rect.height === 0 && !candidate.hasAttribute?.("data-gc-test-visible")) {
          continue;
        }
        return candidate;
      }
    }
  }
  return null;
}

export function hasConnectorMentionInEditor(editor, name) {
  const norm = normalizeConnectorName(name).toLowerCase();
  if (!editor || !norm) return false;
  const raw =
    editor.tagName === "TEXTAREA" || editor.tagName === "INPUT"
      ? String(editor.value ?? "")
      : String(editor.textContent ?? "");
  // Gemini 官方提及芯片文本以 \ufeff<Name>\ufeff 形式存在于富文本编辑器中
  const lower = raw.toLowerCase();
  if (lower.includes(`\ufeff${norm}\ufeff`)) return true;
  const chipNodes = editor.querySelectorAll?.(
    '[contenteditable="false"], [class*="mention"], [class*="chip"], [data-mention], [data-extension-name]'
  );
  if (chipNodes) {
    for (const chip of chipNodes) {
      const chipText = normalizeConnectorName(chip.textContent || chip.getAttribute?.("data-extension-name") || "").toLowerCase();
      if (chipText === norm) return true;
    }
  }
  return false;
}

function getEditorPlainText(editor) {
  if (!editor) return "";
  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") return String(editor.value ?? "");
  return String(editor.textContent ?? "");
}

function makeKeyEvent(type, key, code, shiftKey = false) {
  const Ctor = typeof globalThis.KeyboardEvent === "function" ? globalThis.KeyboardEvent : globalThis.Event;
  if (!Ctor) return null;
  try {
    return new Ctor(type, {
      key,
      code,
      shiftKey,
      bubbles: true,
      cancelable: true,
      composed: true,
    });
  } catch {
    return new Event(type, { bubbles: true, cancelable: true });
  }
}

function makeInputEvent(type, inputType, data) {
  const Ctor = typeof globalThis.InputEvent === "function" ? globalThis.InputEvent : globalThis.Event;
  if (!Ctor) return null;
  try {
    return new Ctor(type, {
      inputType,
      data,
      bubbles: true,
      cancelable: type === "beforeinput",
      composed: true,
    });
  } catch {
    return new Event(type, { bubbles: true });
  }
}

function findFirstEditableBlock(editor) {
  let target = editor;
  const children = editor?.children;
  if (children && children.length > 0) {
    const first = children[0];
    const tag = first?.tagName?.toLowerCase();
    if (tag === "p" || tag === "div") target = first;
  }
  return target;
}

function findLastEditableBlock(editor) {
  let target = editor;
  const children = editor?.children;
  if (children && children.length > 0) {
    const last = children[children.length - 1];
    const tag = last?.tagName?.toLowerCase();
    if (tag === "p" || tag === "div") target = last;
  }
  return target;
}

function moveCaretToStart(editor, doc, offset = 0) {
  if (!editor) return;
  editor.focus?.();
  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    const len = String(editor.value ?? "").length;
    const pos = Math.max(0, Math.min(offset, len));
    try {
      editor.setSelectionRange?.(pos, pos);
    } catch {}
    return;
  }
  const sel = globalThis.getSelection?.() || doc.defaultView?.getSelection?.();
  if (!sel || typeof doc.createRange !== "function") return;
  const range = doc.createRange();
  const block = findFirstEditableBlock(editor) || editor;
  const firstChild = block.firstChild;
  if (firstChild && firstChild.nodeType === 3) {
    const len = String(firstChild.nodeValue || "").length;
    range.setStart(firstChild, Math.max(0, Math.min(offset, len)));
  } else {
    range.setStart(block, 0);
  }
  range.collapse(true);
  sel.removeAllRanges();
  sel.addRange(range);
}

function moveCaretToEnd(editor, doc) {
  if (!editor) return;
  editor.focus?.();
  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    const len = String(editor.value ?? "").length;
    try {
      editor.setSelectionRange?.(len, len);
    } catch {}
    return;
  }
  const sel = globalThis.getSelection?.() || doc.defaultView?.getSelection?.();
  if (!sel || typeof doc.createRange !== "function") return;
  const range = doc.createRange();
  const block = findLastEditableBlock(editor) || editor;
  // 空 Quill 段落形如 <p><br></p>：光标应落在 <p> 偏移 0（<br> 之前），避免落在 <br> 之后偏位
  const hasRealText = String(block.textContent || "").length > 0;
  if (!hasRealText && block.firstChild && block.firstChild.nodeType === 1 && block.firstChild.tagName?.toLowerCase() === "br") {
    range.setStart(block, 0);
    range.collapse(true);
  } else {
    range.selectNodeContents(block);
    range.collapse(false);
  }
  sel.removeAllRanges();
  sel.addRange(range);
}

function appendParagraphBreak(editor, doc, { blank = false } = {}) {
  const beforeBlocks = editor.children?.length ?? 0;
  let broke = false;
  if (typeof doc.execCommand === "function") {
    try {
      broke = Boolean(doc.execCommand("insertParagraph", false));
    } catch {}
  }
  const afterBlocks = editor.children?.length ?? 0;
  if (!broke || afterBlocks <= beforeBlocks) {
    const p = doc.createElement("p");
    if (blank) p.append(doc.createElement("br"));
    editor.append(p);
    moveCaretToEnd(editor, doc);
    return true;
  }
  return false;
}

function appendPlainLine(editor, doc, line) {
  if (!line) return false;
  let lineInserted = false;
  if (typeof doc.execCommand === "function") {
    try {
      const beforeLen = getEditorPlainText(editor).length;
      if (doc.execCommand("insertText", false, line)) {
        lineInserted = getEditorPlainText(editor).length > beforeLen;
      }
    } catch {}
  }
  if (!lineInserted) {
    const lastBlock = findLastEditableBlock(editor) || editor;
    if (lastBlock.firstChild && lastBlock.firstChild.nodeType === 1 && lastBlock.firstChild.tagName?.toLowerCase() === "br") {
      lastBlock.firstChild.remove?.();
    }
    lastBlock.append(doc.createTextNode(line));
    return true;
  }
  return false;
}

function extractBlockTextWithBreaks(node) {
  if (!node) return "";
  if (node.nodeType === 3) {
    return String(node.nodeValue ?? "").replace(/\u200b/g, "");
  }
  const tag = node.tagName?.toLowerCase();
  if (tag === "br") return "\n";
  const children = node.childNodes;
  if (!children || children.length === 0) {
    return String(node.textContent ?? "").replace(/\u200b/g, "");
  }
  let out = "";
  for (let i = 0; i < children.length; i++) {
    const ch = children[i];
    // Quill 空段落形如 <p><br></p>，或段落末尾用于占位的单个尾随 <br> 不应多产生额外换行
    if (ch.nodeType === 1 && ch.tagName?.toLowerCase() === "br" && i === children.length - 1) {
      continue;
    }
    out += extractBlockTextWithBreaks(ch);
  }
  return out;
}

function extractEditorDraftText(editor) {
  if (!editor) return "";
  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    return String(editor.value ?? "").replace(/\r\n?/g, "\n");
  }
  const children = editor.children;
  if (children && children.length > 0) {
    const blocks = [];
    let hasBlockEl = false;
    const collectBlocks = (parent) => {
      for (const child of parent.children || []) {
        const tag = child?.tagName?.toLowerCase();
        if (tag === "ul" || tag === "ol") {
          hasBlockEl = true;
          collectBlocks(child);
        } else if (
          tag === "p" ||
          tag === "div" ||
          tag === "li" ||
          tag === "pre" ||
          tag === "blockquote" ||
          /^h[1-6]$/.test(tag || "")
        ) {
          hasBlockEl = true;
          blocks.push(extractBlockTextWithBreaks(child));
        }
      }
    };
    collectBlocks(editor);
    if (hasBlockEl) {
      return blocks.join("\n").replace(/\r\n?/g, "\n");
    }
  }
  return String(editor.innerText ?? editor.textContent ?? "")
    .replace(/\u200b/g, "")
    .replace(/\r\n?/g, "\n");
}

function clearEditorContent(editor, doc) {
  if (!editor) return;
  editor.focus?.();
  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    editor.value = "";
    try {
      editor.setSelectionRange?.(0, 0);
    } catch {}
    const inp = makeInputEvent("input", "deleteContentBackward", null);
    if (inp) editor.dispatchEvent(inp);
    return;
  }

  const sel = globalThis.getSelection?.() || doc.defaultView?.getSelection?.();
  if (sel && typeof doc.createRange === "function" && typeof doc.execCommand === "function") {
    try {
      const range = doc.createRange();
      range.selectNodeContents(editor);
      sel.removeAllRanges();
      sel.addRange(range);
      doc.execCommand("delete", false);
    } catch {}
  }

  if (getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "").length > 0 && typeof doc.execCommand === "function") {
    try {
      doc.execCommand("selectAll", false);
      doc.execCommand("delete", false);
    } catch {}
  }

  if (getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "").length > 0) {
    while (editor.firstChild) {
      editor.firstChild.remove?.();
    }
    const p = doc.createElement("p");
    p.append(doc.createElement("br"));
    editor.append(p);
    const inp = makeInputEvent("input", "deleteContentBackward", null);
    if (inp) editor.dispatchEvent(inp);
  }

  moveCaretToStart(editor, doc, 0);
}

function restoreEditorDraftText(editor, doc, draftText, { afterChip = false } = {}) {
  if (!editor || !draftText) return;
  const normalizedDraft = String(draftText).replace(/\r\n?/g, "\n");
  editor.focus?.();
  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    const cur = String(editor.value ?? "");
    const needsSpace = afterChip && cur.length > 0 && !/\s$/.test(cur) && !/^\s/.test(normalizedDraft);
    const addition = (needsSpace ? " " : "") + normalizedDraft;
    editor.value = afterChip ? cur + addition : normalizedDraft;
    const end = editor.value.length;
    try {
      editor.setSelectionRange?.(end, end);
    } catch {}
    const inp = makeInputEvent("input", "insertText", addition);
    if (inp) editor.dispatchEvent(inp);
    return;
  }

  moveCaretToEnd(editor, doc);
  const lastBlockText = String((findLastEditableBlock(editor) || editor).textContent ?? "");
  const needsSpace = afterChip && lastBlockText.length > 0 && !/\s$/.test(lastBlockText) && !/^\s/.test(normalizedDraft);
  const textToInsert = (needsSpace ? " " : "") + normalizedDraft;
  const lines = textToInsert.split("\n");

  // 逐行写入：Firefox + Quill 下若一次性 execCommand("insertText", "a\nb")，Quill 会吞掉文本节点里的 '\n'；
  // 改用逐行 insertText + insertParagraph（失败时 DOM 建 <p> 兜底），保证每一段和空行都转成真实 <p> 段落。
  let anyDomFallback = false;
  for (let i = 0; i < lines.length; i++) {
    if (i > 0) {
      anyDomFallback = appendParagraphBreak(editor, doc, { blank: lines[i].length === 0 }) || anyDomFallback;
    }
    const line = lines[i];
    if (line.length > 0) {
      anyDomFallback = appendPlainLine(editor, doc, line) || anyDomFallback;
    }
  }
  if (anyDomFallback) {
    const inp = makeInputEvent("input", "insertText", textToInsert);
    if (inp) editor.dispatchEvent(inp);
  }

  moveCaretToEnd(editor, doc);
}

function fireAtMentionPoke(editor, doc) {
  const inp = makeInputEvent("input", "insertText", "@");
  if (inp) editor.dispatchEvent(inp);
  try {
    doc.dispatchEvent?.(new Event("selectionchange"));
  } catch {}
  const ku = makeKeyEvent("keyup", "@", "Digit2", true);
  if (ku) editor.dispatchEvent(ku);
}

function insertAtTrigger(editor, doc) {
  moveCaretToStart(editor, doc, 0);
  const before = getEditorPlainText(editor);
  const needsTrailSpace = before.trim().length > 0 && !/^\s/.test(before);
  const insertedText = needsTrailSpace ? "@ " : "@";

  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    editor.value = insertedText + before;
    editor.setSelectionRange?.(1, 1);
    const inp = makeInputEvent("input", "insertText", "@");
    if (inp) editor.dispatchEvent(inp);
    return { method: "textarea", insertedText };
  }

  // Gemini 网页端仅识别输入头部的 @ 工具调用：先在头部补分隔空格（若有正文），再把光标移回 0 插入 '@'，确保 '@' 位于第 0 位且光标紧跟其后
  const execInsert = (text) => {
    if (typeof doc.execCommand !== "function") return false;
    try {
      return Boolean(doc.execCommand("insertText", false, text));
    } catch {
      return false;
    }
  };

  let method = "none";
  if (needsTrailSpace) {
    const preSpace = getEditorPlainText(editor);
    if (execInsert(" ") && getEditorPlainText(editor) !== preSpace) {
      moveCaretToStart(editor, doc, 0);
    }
  }

  // 严禁在 execCommand 之前同时派发 beforeinput，否则 Quill 会响应 beforeinput 插入一次、execCommand 再插一次变成 "@@"
  const preAt = getEditorPlainText(editor);
  if (execInsert("@")) {
    method = "execCommand";
  }

  let current = getEditorPlainText(editor);
  if (current === preAt) {
    // 第 2 顺位：若 execCommand 未生效，再通过 beforeinput 让富文本框架自行插入
    moveCaretToStart(editor, doc, 0);
    const bi = makeInputEvent("beforeinput", "insertText", "@");
    if (bi) editor.dispatchEvent(bi);
    current = getEditorPlainText(editor);
    if (current !== preAt) method = "beforeinput";
  }

  if (current === preAt) {
    // 第 3 顺位：兜底在首段头部插入文本节点并派发 input
    const block = findFirstEditableBlock(editor) || editor;
    const domText = needsTrailSpace && !/^\s/.test(preAt) ? "@ " : "@";
    const node = doc.createTextNode(domText);
    if (block.firstChild) {
      block.insertBefore(node, block.firstChild);
    } else {
      block.append(node);
    }
    moveCaretToStart(editor, doc, 1);
    const inp = makeInputEvent("input", "insertText", "@");
    if (inp) editor.dispatchEvent(inp);
    method = "dom";
  }

  // 防双重 "@@" 保险：若意外多插了一个 "@"，立即删掉多余那个
  current = getEditorPlainText(editor);
  if (!before.startsWith("@") && current.startsWith("@@") && typeof doc.execCommand === "function") {
    try {
      moveCaretToStart(editor, doc, 2);
      doc.execCommand("delete", false);
    } catch {}
  }

  moveCaretToStart(editor, doc, 1);
  return { method, insertedText };
}

function revertAtTrigger(editor, doc, insertedText = "@") {
  if (!editor) return;
  const prefix = insertedText || "@";
  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    const cur = String(editor.value ?? "");
    if (cur.startsWith(prefix)) {
      editor.value = cur.slice(prefix.length);
      editor.dispatchEvent(new Event("input", { bubbles: true }));
    } else if (cur.startsWith("@")) {
      editor.value = cur.slice(1);
      editor.dispatchEvent(new Event("input", { bubbles: true }));
    }
    return;
  }

  const beforeRevert = getEditorPlainText(editor);
  const removeLen = beforeRevert.startsWith(prefix) ? prefix.length : beforeRevert.startsWith("@") ? 1 : 0;
  if (removeLen === 0) return;

  if (typeof doc.execCommand === "function") {
    try {
      moveCaretToStart(editor, doc, removeLen);
      for (let i = 0; i < removeLen; i++) {
        doc.execCommand("delete", false);
      }
      if (getEditorPlainText(editor).length <= beforeRevert.length - removeLen) {
        return;
      }
    } catch {}
  }

  // DOM 兜底清理头部刚插入的 '@' 或 '@ '
  const block = findFirstEditableBlock(editor) || editor;
  const firstNode = block?.firstChild;
  if (firstNode && firstNode.nodeType === 3) {
    const val = String(firstNode.nodeValue || "");
    let rest = null;
    if (val.startsWith(prefix)) rest = val.slice(prefix.length);
    else if (val.startsWith("@")) rest = val.slice(1);
    if (rest !== null) {
      if (rest.length > 0) firstNode.nodeValue = rest;
      else firstNode.remove();
      const inp = makeInputEvent("input", "deleteContentBackward", null);
      if (inp) editor.dispatchEvent(inp);
    }
  }
}

function dispatchSafeClick(elNode) {
  if (!elNode) return;
  const opts = { bubbles: true, cancelable: true, composed: true };
  try {
    if (typeof globalThis.PointerEvent === "function") {
      elNode.dispatchEvent(new globalThis.PointerEvent("pointerdown", opts));
    }
  } catch {}
  try {
    if (typeof globalThis.MouseEvent === "function") {
      elNode.dispatchEvent(new globalThis.MouseEvent("mousedown", opts));
      elNode.dispatchEvent(new globalThis.MouseEvent("mouseup", opts));
    }
  } catch {}
  elNode.click();
}

function dismissFloatingMenus(doc) {
  const esc = makeKeyEvent("keydown", "Escape", "Escape", false);
  if (esc) {
    const target = doc.activeElement || doc.body;
    target?.dispatchEvent?.(esc);
  }
}

function findMentionChipNode(editor, name) {
  const norm = normalizeConnectorName(name).toLowerCase();
  if (!editor || !norm) return null;
  const candidates = editor.querySelectorAll?.(
    '[contenteditable="false"], [data-mention], [data-extension-name], [class*="mention"], [class*="chip"], span'
  );
  if (!candidates) return null;
  let best = null;
  for (const node of candidates) {
    const tag = node.tagName?.toLowerCase();
    const isNonEditable = node.getAttribute?.("contenteditable") === "false";
    if ((tag === "p" || tag === "div") && !isNonEditable) continue;
    const text = normalizeConnectorName(node.textContent || node.getAttribute?.("data-extension-name") || "").toLowerCase();
    if (text !== norm) continue;
    best = node;
    // 向上取完整的 inline blot 包装（如 Quill 外层 span），避免留下空的不可编辑外壳
    let cur = node;
    while (cur.parentElement && cur.parentElement !== editor) {
      const p = cur.parentElement;
      const pTag = p.tagName?.toLowerCase();
      if ((pTag === "p" || pTag === "div") && p.getAttribute?.("contenteditable") !== "false") break;
      const pText = normalizeConnectorName(p.textContent || "").toLowerCase();
      if (pText !== norm) break;
      cur = p;
    }
    return cur;
  }
  return best;
}

export function deactivateGeminiConnector({ doc = document, pillEl = null, targetName = "" } = {}) {
  const editor = findComposerEditor(doc, pillEl);
  const wanted = normalizeConnectorName(targetName);
  if (!editor || !wanted) {
    return { status: "deactivated", removedFromEditor: false, name: wanted };
  }
  const hasMention = hasConnectorMentionInEditor(editor, wanted);
  if (!hasMention) {
    return { status: "deactivated", removedFromEditor: false, name: wanted };
  }

  if (editor.tagName === "TEXTAREA" || editor.tagName === "INPUT") {
    const escaped = wanted.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const nextVal = String(editor.value ?? "")
      .replace(new RegExp(`\\s*\\ufeff${escaped}\\ufeff\\s*`, "gi"), " ")
      .replace(/^[ \t]+|[ \t]+$/g, "");
    editor.value = nextVal;
    const inp = makeInputEvent("input", "deleteContentBackward", null);
    if (inp) editor.dispatchEvent(inp);
    return { status: "deactivated", removedFromEditor: true, name: wanted };
  }

  editor.focus?.();
  let removed = false;
  for (let guard = 0; guard < 6; guard++) {
    const chip = findMentionChipNode(editor, wanted);
    if (!chip) break;
    removed = true;
    const sel = globalThis.getSelection?.() || doc.defaultView?.getSelection?.();
    let deletedByExec = false;
    if (sel && typeof doc.createRange === "function" && typeof doc.execCommand === "function") {
      try {
        const range = doc.createRange();
        range.selectNode(chip);
        // 若芯片前后紧邻多余分隔空格（如「文字 <芯片> 」），一并收掉避免留下孤立空格
        const nextSib = chip.nextSibling;
        const prevSib = chip.previousSibling;
        if (nextSib && nextSib.nodeType === 3 && /^\s/.test(String(nextSib.nodeValue || ""))) {
          range.setEnd(nextSib, 1);
        }
        if (prevSib && prevSib.nodeType === 3 && /\s$/.test(String(prevSib.nodeValue || ""))) {
          const prevVal = String(prevSib.nodeValue || "");
          if (prevVal.length > 0 && (!nextSib || !String(nextSib.nodeValue || "").trim())) {
            range.setStart(prevSib, prevVal.length - 1);
          }
        }
        sel.removeAllRanges();
        sel.addRange(range);
        deletedByExec = Boolean(doc.execCommand("delete", false));
      } catch {
        deletedByExec = false;
      }
    }
    if (!deletedByExec || chip.isConnected) {
      const nextSib = chip.nextSibling;
      chip.remove();
      if (nextSib && nextSib.nodeType === 3) {
        const cleaned = String(nextSib.nodeValue || "").replace(/^[\u200b-\u200d\ufeff]*\s?/, "");
        if (cleaned) nextSib.nodeValue = cleaned;
        else nextSib.remove();
      }
      const inp = makeInputEvent("input", "deleteContentBackward", null);
      if (inp) editor.dispatchEvent(inp);
    }
  }

  // 清理残留的纯零宽字符或芯片删除后遗留的孤立空白，方便恢复占位提示
  const escaped = wanted.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const rawAfter = getEditorPlainText(editor);
  if (rawAfter.toLowerCase().includes(`\ufeff${wanted.toLowerCase()}\ufeff`)) {
    const mentionRe = new RegExp(`\\s*\\ufeff${escaped}\\ufeff\\s*`, "gi");
    const blocks = editor.children && editor.children.length > 0 ? [...editor.children] : [editor];
    for (const block of blocks) {
      let cleanedChild = false;
      for (const ch of [...(block.childNodes || [])]) {
        if (ch.nodeType === 3 && String(ch.nodeValue || "").toLowerCase().includes(`\ufeff${wanted.toLowerCase()}\ufeff`)) {
          const cleaned = String(ch.nodeValue).replace(mentionRe, " ").trim();
          if (cleaned) ch.nodeValue = cleaned;
          else ch.remove();
          cleanedChild = true;
          removed = true;
        }
      }
      if (!cleanedChild && String(block.textContent || "").toLowerCase().includes(`\ufeff${wanted.toLowerCase()}\ufeff`)) {
        block.textContent = String(block.textContent).replace(mentionRe, " ").trim();
        removed = true;
      }
    }
    const inp = makeInputEvent("input", "deleteContentBackward", null);
    if (inp) editor.dispatchEvent(inp);
  }

  // 清除因移除头部芯片而留下的顶部空白段落（保留用户正文内部的空行）
  if (removed && editor.children && editor.children.length > 1) {
    let trimmedLeading = false;
    while (editor.children.length > 1) {
      const first = editor.children[0];
      const tag = first?.tagName?.toLowerCase();
      if (tag !== "p" && tag !== "div") break;
      const firstClean = String(first.textContent ?? "").replace(/[\u200b-\u200d\ufeff]/g, "").trim();
      if (firstClean.length > 0) break;
      first.remove?.();
      trimmedLeading = true;
    }
    if (trimmedLeading) {
      const inp = makeInputEvent("input", "deleteContentBackward", null);
      if (inp) editor.dispatchEvent(inp);
    }
  }

  // 若清空后仅剩空白空格且无其他芯片，顺手删空让 Quill 恢复空态 placeholder
  const plainNow = getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "");
  if (plainNow.length > 0 && plainNow.trim().length === 0 && typeof doc.execCommand === "function") {
    try {
      doc.execCommand("selectAll", false);
      doc.execCommand("delete", false);
    } catch {}
  }

  moveCaretToEnd(editor, doc);
  return { status: "deactivated", removedFromEditor: removed, name: wanted };
}

export async function activateGeminiConnector({
  doc = document,
  pillEl = null,
  targetName = "",
  timeoutMs = 1500,
  pollMs = 16,
  beforeRestore = null,
} = {}) {
  const editor = findComposerEditor(doc, pillEl);
  if (!editor) {
    return { status: "no_editor" };
  }
  const wanted = normalizeConnectorName(targetName);
  if (wanted && isDisallowedConnectorName(wanted)) {
    return { status: "not_found", wanted, availableApps: [] };
  }
  if (wanted && hasConnectorMentionInEditor(editor, wanted)) {
    moveCaretToEnd(editor, doc);
    return { status: "already_active", name: wanted };
  }

  // 只有输入框头部本来就有 '@' 且菜单已打开时，才复用当前已打开的 @ 菜单；否则页面上已有的 menuitem/option 必为无关菜单，绝不复用
  const initialText = getEditorPlainText(editor);
  const hasLeadingAt = /^@(?:\s|$)/.test(initialText);
  let menu = hasLeadingAt
    ? extractConnectorMenuCandidates(doc)
    : { all: [], apps: [], customApps: [], autoDetectApps: [], skills: [], hasAppsGroup: false };
  let inserted = { method: "reused", insertedText: "" };
  let stashedDraft = "";
  const rootEl = doc.documentElement;
  let suppressedOverlay = false;

  const rollbackStashedOrAt = () => {
    if (stashedDraft) {
      clearEditorContent(editor, doc);
      restoreEditorDraftText(editor, doc, stashedDraft, { afterChip: false });
      stashedDraft = "";
      return;
    }
    if (inserted.insertedText) revertAtTrigger(editor, doc, inserted.insertedText);
  };

  try {
    if (menu.apps.length === 0) {
      // 若页面上有残留的无关菜单（如「上传和工具」子菜单），先发 Escape 关闭避免遮挡 @ 列表
      const openMenus = [...doc.querySelectorAll('[role="menu"]')].filter(isElementVisibleForMention);
      if (openMenus.length > 0) {
        dismissFloatingMenus(doc);
        await new Promise((r) => setTimeout(r, 36));
      }

      // 记录插入 '@' 前页面上已存在的常驻 menuitem/option（如上传文件/云端硬盘项），轮询时严格排除
      const preExistingNodes = new Set(
        [...doc.querySelectorAll('[role="menuitem"], [role="option"]')].filter(isElementVisibleForMention)
      );

      // 静默隐身即将弹出的原生 @ 菜单（保持真实几何与可点击性，仅肉眼 opacity:0 零闪烁）
      if (rootEl?.setAttribute) {
        rootEl.setAttribute("data-gc-activating-mention", "1");
        suppressedOverlay = true;
      }

      // 先点击并聚焦输入框，等一帧让焦点完全脱离 Shadow DOM 按钮、Quill/Angular 激活编辑态
      editor.click?.();
      editor.focus?.();
      await new Promise((r) => setTimeout(r, 50));

      // Gemini 网页端在已有正文的首部原地插 '@' 易受 Quill 选区异步影响而无法唤起菜单；
      // 若输入框已有正文，先暂存多段正文并清空，在空框里稳定挂载头部工具芯片后再回填正文。
      const rawDraft = extractEditorDraftText(editor);
      const trimmedDraft = rawDraft.trim();
      if (trimmedDraft.length > 0 && !/^@+$/.test(trimmedDraft)) {
        stashedDraft = rawDraft;
        clearEditorContent(editor, doc);
        await new Promise((r) => setTimeout(r, 25));
      } else if (/^@+$/.test(trimmedDraft)) {
        clearEditorContent(editor, doc);
        await new Promise((r) => setTimeout(r, 25));
      }

      inserted = insertAtTrigger(editor, doc);

      const startedAt = Date.now();
      const deadline = startedAt + timeoutMs;
      let poked = false;
      while (Date.now() <= deadline) {
        menu = extractConnectorMenuCandidates(doc, { excludeNodes: preExistingNodes });
        if (menu.apps.length > 0) break;
        if (!poked && Date.now() - startedAt >= 240) {
          poked = true;
          if (getEditorPlainText(editor).startsWith("@")) {
            moveCaretToStart(editor, doc, 1);
            fireAtMentionPoke(editor, doc);
          }
        }
        await new Promise((r) => setTimeout(r, pollMs));
      }
    }

    if (menu.all.length === 0) {
      rollbackStashedOrAt();
      dismissFloatingMenus(doc);
      return { status: "menu_timeout" };
    }

    const wantedLower = wanted.toLowerCase();
    let matched = null;
    let autoDetected = false;

    if (wantedLower) {
      matched =
        menu.apps.find((it) => it.name.toLowerCase() === wantedLower) ||
        menu.customApps.find((it) => it.name.toLowerCase().includes(wantedLower)) ||
        null;
    }

    if (!matched) {
      const autoCandidates = menu.autoDetectApps || [];
      if (autoCandidates.length === 1) {
        matched = autoCandidates[0];
        autoDetected = true;
      } else if (autoCandidates.length > 1) {
        rollbackStashedOrAt();
        dismissFloatingMenus(doc);
        return {
          status: "needs_choice",
          candidates: autoCandidates.map((it) => it.name),
        };
      } else {
        rollbackStashedOrAt();
        dismissFloatingMenus(doc);
        return {
          status: "not_found",
          wanted,
          availableApps: menu.apps.map((it) => it.name),
        };
      }
    }

    dispatchSafeClick(matched.el);
    // 等待官方菜单彻底卸载再摘除透明遮罩，避免收尾闪出一帧残影
    const closeDeadline = Date.now() + 180;
    while (Date.now() < closeDeadline) {
      if (!matched.el.isConnected || extractConnectorMenuCandidates(doc).all.length === 0) break;
      await new Promise((r) => setTimeout(r, 16));
    }
    await new Promise((r) => setTimeout(r, 25));
    if (suppressedOverlay && rootEl?.removeAttribute) {
      rootEl.removeAttribute("data-gc-activating-mention");
      suppressedOverlay = false;
    }
    let beforeRestoreError = null;
    if (typeof beforeRestore === "function") {
      try {
        await beforeRestore({ editor, stashedDraft, name: matched.name, autoDetected });
      } catch (err) {
        beforeRestoreError = err;
      }
    }
    if (stashedDraft) {
      if (stashedDraft.trim().length > 0) {
        restoreEditorDraftText(editor, doc, stashedDraft, { afterChip: true });
      } else {
        moveCaretToEnd(editor, doc);
      }
      stashedDraft = "";
    } else {
      moveCaretToEnd(editor, doc);
    }
    if (beforeRestoreError) throw beforeRestoreError;

    return {
      status: "activated",
      name: matched.name,
      autoDetected,
    };
  } finally {
    if (suppressedOverlay && rootEl?.removeAttribute) {
      rootEl.removeAttribute("data-gc-activating-mention");
    }
  }
}

export function pickAutoWebConsentButton(buttons) {
  return buttons?.persistentEl || buttons?.unspecifiedEl || buttons?.onceEl || null;
}

function normalizeConsentSource(text) {
  return String(text ?? "")
    .trim()
    .toLowerCase()
    .replace(/\s+/g, " ");
}

const GEM_BANNER_CMD_SOURCES = new Set(["运行命令", "run command"]);
const TRANSFER_CMD_TOOL_RE = /\b(?:curl|wget)\b/i;
const TRANSFER_CMD_DANGER_RE =
  /\|\s*(?:sh|bash|zsh|dash|ksh|fish|python3?|perl|ruby|node)\b|\b(?:rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|sudo|mkfs|dd\s+if=|chmod\s+\+x|eval)\b/i;
const TRANSFER_TICKET_PATH_RE = /^\/(?:upload|download)\/[A-Za-z0-9._~-]{8,}$/;

function normalizeBridgeOrigin(rawOrigin) {
  if (typeof rawOrigin !== "string" || !rawOrigin.trim()) return "";
  try {
    const parsed = new URL(rawOrigin.trim());
    if (parsed.protocol === "https:") return parsed.origin;
    if (
      parsed.protocol === "http:" &&
      (parsed.hostname === "127.0.0.1" || parsed.hostname === "localhost" || parsed.hostname === "[::1]")
    ) {
      return parsed.origin;
    }
    return "";
  } catch {
    return "";
  }
}

function isBridgeTransferCommandCard(card, bridgeOrigin) {
  if (!card?.isGemBanner) return false;
  const source = normalizeConsentSource(card.source);
  if (!GEM_BANNER_CMD_SOURCES.has(source)) return false;
  const expectedOrigin = normalizeBridgeOrigin(bridgeOrigin);
  if (!expectedOrigin) return false;
  const cmd = String(card.commandText || card.detailText || "").trim();
  if (!cmd || !TRANSFER_CMD_TOOL_RE.test(cmd) || TRANSFER_CMD_DANGER_RE.test(cmd)) return false;

  // 剥离 User-Agent 字符串与 sed 文本替换参数中的非请求 URL，避免误判合法中转命令
  const stripped = cmd
    .replace(/(?:^|\s)(?:-A|--user-agent)(?:\s+|=)(?:'[^']*'|"[^"]*")/gi, " ")
    .replace(/\bsed\s+(?:-[a-zA-Z]+\s+)*(?:'[^']*'|"[^"]*")/g, " ");
  const urls = stripped.match(/https?:\/\/[^\s"'`<>|;)]+/gi) || [];
  if (urls.length === 0) return false;
  for (const rawUrl of urls) {
    try {
      const parsed = new URL(rawUrl);
      if (parsed.origin !== expectedOrigin) return false;
      if (!TRANSFER_TICKET_PATH_RE.test(parsed.pathname)) return false;
    } catch {
      return false;
    }
  }
  return true;
}

export function isBridgeConsentCard(card, allowedNames = [], options = {}) {
  if (!card) return false;
  const source = normalizeConsentSource(card.source);
  if (!source) return false;
  if (isBridgeTransferCommandCard(card, options?.bridgeOrigin)) return true;
  const allowed = (Array.isArray(allowedNames) ? allowedNames : [allowedNames])
    .map(normalizeConsentSource)
    .filter(Boolean);
  return allowed.length > 0 && allowed.includes(source);
}

const USER_MESSAGE_SELECTOR =
  'user-query, user-query-content, .user-query-container, .query-text, .msg-user, [data-message-author-role="user"]';
const MODEL_REPLY_SELECTOR =
  'model-response, message-content, .model-response-text, .msg-model, [data-message-author-role="model"], [data-message-author-role="assistant"]';

const FILE_CARD_REF_RE = /^gbf_[0-9a-f]{32}$/;
const FILE_CARD_MAX_ITEMS = 8;

export function parseFileCardsBlock(rawText) {
  const normalized = String(rawText ?? "").replace(/\r\n?/g, "\n").replace(/^\n+/, "");
  const nl = normalized.indexOf("\n");
  if (nl === -1) {
    return normalized.trim() === "GC_FILES_V1" ? { valid: false } : null;
  }
  const firstLine = normalized.slice(0, nl).trim();
  if (firstLine !== "GC_FILES_V1") return null;
  const body = normalized.slice(nl + 1).trim();
  if (!body) return { valid: false };
  let parsed;
  try {
    parsed = JSON.parse(body);
  } catch {
    return { valid: false };
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { valid: false };
  }
  if (!Array.isArray(parsed.files) || parsed.files.length === 0 || parsed.files.length > FILE_CARD_MAX_ITEMS) {
    return { valid: false };
  }
  const seen = new Set();
  const files = [];
  for (const item of parsed.files) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      return { valid: false };
    }
    if (typeof item.fileRef !== "string" || !FILE_CARD_REF_RE.test(item.fileRef)) {
      return { valid: false };
    }
    if (seen.has(item.fileRef)) {
      return { valid: false };
    }
    if (typeof item.label !== "string" || !item.label.trim()) {
      return { valid: false };
    }
    seen.add(item.fileRef);
    files.push({ label: item.label.trim(), fileRef: item.fileRef });
  }
  return { valid: true, files };
}

export function isCodeInModelReply(codeEl) {
  if (!codeEl || typeof codeEl.closest !== "function") return false;
  if (codeEl.closest(USER_MESSAGE_SELECTOR)) return false;
  return Boolean(codeEl.closest(MODEL_REPLY_SELECTOR));
}

const POSIX_ROOT_PREFIX_RE =
  /^\/(home|mnt|Users|tmp|var|opt|srv|media|run|workspace|workspaces|projects|data|etc|usr|root|Volumes)\//;
const WINDOWS_ABS_PATH_RE = /^[a-zA-Z]:[\\/][^<>:"|?*\r\n]+$/;
const URL_SCHEME_RE = /^[a-zA-Z][a-zA-Z0-9+.-]*:(?:\/\/|mailto:|data:)/i;
const SHELL_META_RE = /[|&;<>`$]/;
const LINE_SUFFIX_RE = /(?::\d+(?:[-:]\d+)?|#L\d+(?:-L?\d+)?)$/;
const REL_FILE_EXT_RE = /\.[a-zA-Z0-9]{1,10}$/;
const KNOWN_ROOT_FILE_RE =
  /^(?:README|LICENSE|CHANGELOG|CONTRIBUTING|Makefile|Dockerfile|docker-compose|Gemfile|Procfile|SKILL|AGENTS|CLAUDE|GEMINI|package|package-lock|pnpm-lock|yarn|tsconfig|jsconfig|pyproject|Cargo|go|requirements|setup|manifest|project)(?:\.[a-zA-Z0-9._-]+)?$/i;
const BARE_FILE_NAME_RE =
  /^[a-zA-Z0-9._-]+\.(?:md|txt|json|jsonc|ya?ml|toml|ini|env|sh|ps1|bat|py|js|mjs|cjs|ts|tsx|jsx|css|scss|html|xml|svg|png|jpe?g|webp|gif|mp4|mov|mp3|wav|pdf|gd|tscn|tres|cfg|lock|sql|rs|go|java|c|cpp|h|hpp)$/i;
const REL_DIR_PREFIX_RE =
  /^(?:\.[\\/]|(?:src|docs|backend|frontend|extension|plugins|scripts|skills|tests?|assets|public|components|pages|lib|app|config|dist|out|build|packages|remotion-promo|voiceover)[\\/])/i;
const DOMAIN_LIKE_RE = /^(?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|ai|app|gov|edu|cn|co|me|local|invalid|example)$/i;

function extractRevealParentDir(resolvedPath) {
  if (!resolvedPath || typeof resolvedPath !== "string") return "";
  const trimmed = resolvedPath.replace(/[\\/]+$/, "");
  if (!trimmed) return "";
  if (/[\\/]$/.test(resolvedPath)) return trimmed;
  const lastSlash = Math.max(trimmed.lastIndexOf("/"), trimmed.lastIndexOf("\\"));
  if (lastSlash <= 0) return "";
  const lastSeg = trimmed.slice(lastSlash + 1);
  if (!REL_FILE_EXT_RE.test(lastSeg) && !KNOWN_ROOT_FILE_RE.test(lastSeg)) return "";
  return trimmed.slice(0, lastSlash);
}

export function extractRevealableLocalPath(
  rawText,
  { projects = [], hasWorkspace = false, parentDir = "" } = {}
) {
  const trimmed = String(rawText ?? "").trim();
  if (!trimmed || trimmed.length > 512) return null;
  if (/[\r\n\t\0]/.test(trimmed)) return null;
  if (URL_SCHEME_RE.test(trimmed)) return null;
  if (SHELL_META_RE.test(trimmed)) return null;
  if (trimmed.startsWith("-") || trimmed.startsWith("//") || trimmed.startsWith("\\\\")) return null;

  const candidate = trimmed.replace(LINE_SUFFIX_RE, "");
  if (!candidate || candidate === "/" || candidate === "." || candidate === "..") return null;

  if (WINDOWS_ABS_PATH_RE.test(candidate)) {
    return candidate;
  }

  if (candidate.startsWith("/")) {
    const projectRoots = (Array.isArray(projects) ? projects : [])
      .map((p) => String(p?.path ?? "").replace(/\/+$/, ""))
      .filter((p) => p.startsWith("/") && p.length > 1);
    if (projectRoots.some((root) => candidate === root || candidate.startsWith(`${root}/`))) {
      return candidate;
    }
    if (POSIX_ROOT_PREFIX_RE.test(candidate)) {
      return candidate;
    }
    if (/^\/[^/\s]+\/[^/\s]+\.[a-zA-Z0-9]{1,10}$/.test(candidate)) {
      return candidate;
    }
    return null;
  }

  if (candidate.startsWith("../") || candidate.startsWith("..\\") || /(?:^|[\\/])\.\.(?:[\\/]|$)/.test(candidate)) {
    return null;
  }
  if (candidate.includes("://") || candidate.includes("()")) return null;

  const hasSep = candidate.includes("/") || candidate.includes("\\");
  if (hasSep) {
    if (!hasWorkspace) return null;
    if (/\s{2,}/.test(candidate)) return null;
    const segments = candidate.split(/[\\/]/).filter(Boolean);
    if (segments.length === 0) return null;
    const first = segments[0];
    const last = segments[segments.length - 1];
    if (/\s/.test(first) && !REL_FILE_EXT_RE.test(last)) return null;
    if (REL_FILE_EXT_RE.test(last) || candidate.endsWith("/") || candidate.endsWith("\\") || REL_DIR_PREFIX_RE.test(candidate)) {
      return candidate;
    }
    return null;
  }

  if (!/\s/.test(candidate) && !DOMAIN_LIKE_RE.test(candidate)) {
    const cleanParent = String(parentDir ?? "").trim().replace(/[\\/]+$/, "");
    if (cleanParent && (BARE_FILE_NAME_RE.test(candidate) || KNOWN_ROOT_FILE_RE.test(candidate))) {
      const sep = WINDOWS_ABS_PATH_RE.test(cleanParent) ? "\\" : "/";
      return `${cleanParent}${sep}${candidate}`;
    }
    if (hasWorkspace && KNOWN_ROOT_FILE_RE.test(candidate)) {
      return candidate;
    }
  }
  return null;
}

// 识别模型在单轮工具调用预算耗尽时发出的「请回复继续」提示（返回 zh / en，不匹配返回 null）。
export function detectAutoContinueCue(text) {
  const raw = String(text ?? "").replace(/\s+/g, " ").trim();
  if (!raw) return null;
  if (
    /(?:回复|输入|发送|键入)\s*[「『“"'‘]?\s*继续/.test(raw) ||
    /说\s*[「『“"'‘]\s*继续\s*[」』”"'’]/.test(raw)
  ) {
    return "zh";
  }
  if (
    /\b(?:reply|respond|type|send|say|enter)\s+(?:(?:with|by)\s+)?(?:(?:the\s+)?word\s+)?[“"'‘:]?\s*continue\b/i.test(
      raw
    )
  ) {
    return "en";
  }
  return null;
}

// 自动续跑：默认开启；最多轮数限制在 1-20（与后端 config.auto_continue_max 校验一致）。
export function resolveAutoContinuePolicy(dash) {
  const enabled = typeof dash?.autoContinue === "boolean" ? dash.autoContinue : true;
  const numeric = Number(dash?.autoContinueMax ?? 3);
  const max = Number.isFinite(numeric) ? Math.min(20, Math.max(1, Math.trunc(numeric))) : 3;
  return { enabled, max };
}

// 纯决策：是否在本轮结束后自动发送「继续」。返回 action=continue / limit / settle / wait / skip。
export function planAutoContinue({
  enabled,
  max,
  used = 0,
  chatPath = "/app/chat",
  generating = false,
  turnGenerating = false,
  turnSettled = true,
  sending = false,
  blocked = false,
  delegateChat = false,
  draftText = "",
  usedMcp = false,
  cue = null,
  attempts = 0,
  maxAttempts = 2,
} = {}) {
  if (turnSettled || turnGenerating || generating) return { action: "skip" };
  if (!/^\/(?:u\/\d+\/)?app\/[\w-]+\/?$/.test(String(chatPath))) return { action: "skip" };
  if (!enabled) return { action: "skip" };
  if (sending || blocked) return { action: "wait" };
  if (delegateChat || String(draftText || "").trim().length > 0 || !usedMcp || !cue) {
    return { action: "settle" };
  }
  const limit = Number.isFinite(Number(max)) ? Math.min(20, Math.max(1, Math.trunc(Number(max)))) : 3;
  const count = Number.isFinite(Number(used)) ? Number(used) : 0;
  if (count >= limit) return { action: "limit", max: limit };
  if (Number(attempts) >= Number(maxAttempts)) return { action: "settle" };
  return { action: "continue", prompt: cue === "en" ? "Continue" : "继续", max: limit };
}

const DEFAULT_HEARTBEAT_INTERVAL_MS = 25000;

export function mountGeminiConnectOverlay({
  transport,
  theme = "dark",
  shadowMode = "closed",
  heartbeatIntervalMs = DEFAULT_HEARTBEAT_INTERVAL_MS,
}) {
  const state = {
    theme,
    dashboard: null,
    transportError: null,
    approvals: [],
    activities: [],
    activityNextCursor: null,
    loading: false,
    loadingMoreActivity: false,

    approvalIndex: 0,
    lastAnimatedApprovalId: null,
    cardMinimized: false,
    webConsentIndex: 0,
    webCardMinimized: false,
    lastAnimatedWebFp: null,
    diffExpandedIds: new Set(),
    decidingIds: new Set(),
    stoppingCallIds: new Set(),
    allowChoiceById: new Map(), // approvalId -> selected decision (e.g. "allow_similar" | "allow_all")
    allowMenuItemId: null, // 当前展开分裂放行菜单的审批 id

    drawerTab: null, // null | "settings" | "records" | "notes" | "setup" | "skills"
    skillPicker: null,
    moreSettingsOpen: false, // 每次打开设置卡片强制回到 false（默认只显示摘要）
    projectMenuOpen: false,
    islandExpanded: false, // 首页顶部灵动岛默认收拢，悬停/点击时展开

    noteDraft: "",
    noteMode: "note",
    noteCid: "*",
    noteSubmitting: false,
    cancellingNoteIds: new Set(),
    lastAnimatedDrawerTab: null,

    // 风险勾选确认框状态：{ kind: "auto_all" | "skip_web", checked: boolean } | null
    riskConfirm: null,

    // 添加工作区表单状态：{ path: string, name: string, makeDefault: boolean, submitting: boolean, error: string } | null
    workspaceAddForm: null,
    // 移除工作区二次确认/提交状态
    removingProjectConfirmId: null,
    removingProjectId: null,
    settingDefaultProjectId: null,
    connectorBoundSwitchNotice: null,

    selectedConnectionId: "",
    policyProjectId: "",
    remoteOverride: "",
    selectionEpoch: 0,
    selectedProjectId: "",
    lastObservedDefaultProjectId: "",
    policyDraft: null,
    policyBaseline: null,
    policyRevision: 0,
    policyDirty: false,
    policySaveState: "idle",
    policySaveMessage: "",
    policySaveCode: null,

    expandedLogIds: new Set(),

    // 是否自动跳过网页权限确认
    skipWebConsent: false,
    // 网页端文件卡片快捷开关（默认开启，可由灵动岛快捷按钮随时切换）
    fileCardsEnabled: true,
    // Gemini 网页 @ 菜单挂载的目标 MCP 连接名称（空字符串表示回退至 transport.defaultConnectorName）
    connectorName: "",
    connectorNameDraft: "",
    connectorMap: {},
    globalConnectorName: "",
    connectorProjectId: "",
    activatingConnector: false,
    connectorDraftActive: false, // 当前输入框内是否实时挂载着目标芯片
    activeDraftConnectorName: "", // 本次激活实际挂载到输入框的连接器名（仅内存态，不持久化）
    activatedChatPaths: new Set(), // 当前已挂载过工具的会话路径（持久化至 localStorage）
    deactivatedChatPaths: new Set(), // 主动取消激活的会话路径（持久化至 localStorage，覆盖后端会话记录兜底）
    pendingHomeActivatedAt: 0, // 首页激活后等待首条消息跳转到具体会话时承接状态
    connectorPicker: null, // { candidates: string[], draft: string, error: string } | null
    detectedConsentCards: [],
    handledCardEls: new WeakSet(),
    revealedCardEls: new WeakSet(), // 用户主动点「显示原卡」时临时解除隐藏
    handledFingerprints: new Map(), // fingerprint -> timestamp（短冷却防框架重绘连点，不永久拉黑后续新卡片）
    // MCP 调用实时侦测状态（后端审批执行 + 单查询 activeCalls/lastToolCall + 网页工具调用 DOM）
    activitySeeded: false,
    seenActivityIds: new Set(),
    lastToolCallSeeded: false,
    seenToolCallIds: new Set(),
    recentMcpCall: null, // { action, risk, sessionPath, until }
    domMcpCalling: false,
    glowActiveSince: 0,
    lastGlowMeta: null, // { mode, risk }
    glowFade: null, // { mode, risk, startedAt }
    activateMorph: null, // { startedAt, durationMs }
    noteCountDisplay: null, // number | null（用于消息数字逐格递减动画）
    noteCountTone: "cobalt",
    noteCountTickAt: 0,
    dotAbsorbUntil: 0,
    updateInfo: null,
    updateChecking: false,
    dismissedUpdateVersion: "",
    // 自动续跑：工具调用达上限时在同一会话自动续发「继续」（按会话路径计数）
    autoContinueCounts: new Map(),
    autoContinueTimer: null,
    autoContinueSending: false,
    autoContinueConfigBusy: false,
    turnGenerating: false,
    turnSawGenerating: false,
    turnUserCount: 0,
    turnStartWall: 0,
    turnEndedAt: 0,
    turnUsedMcp: false,
    turnAutoAttempts: 0,
    turnSettled: true,
    lastMcpActivityAt: 0,
    toast: null,
  };

  let unsubLangChange = onLangChange(() => {
    if (!destroyed) renderAll();
  });
  if (transport.mode === "extension") {
    loadCachedLangPref().then(() => {
      if (!destroyed) renderAll();
    });
  }
  let unsubSkipStorage = null;
  let consentScope = "";
  let consentVersion = 0;

  function syncConsentScope() {
    const scope = state.selectedConnectionId && state.selectedProjectId
      ? JSON.stringify([state.dashboard?.service?.origin || "", state.selectedProjectId, state.selectedConnectionId])
      : "";
    if (consentScope === scope) return;
    consentScope = scope;
    const version = ++consentVersion;
    unsubSkipStorage?.();
    unsubSkipStorage = null;
    state.skipWebConsent = false;
    state.handledFingerprints.clear();
    if (!scope) return;
    const apply = enabled => {
      if (destroyed || consentScope !== scope || state.skipWebConsent === Boolean(enabled)) return;
      state.skipWebConsent = Boolean(enabled);
      if (enabled) state.handledFingerprints.clear();
      renderTop();
      renderBottom();
      scanWebConsent();
    };
    if (typeof transport.onSkipWebConsentChange === "function") {
      unsubSkipStorage = transport.onSkipWebConsentChange(value => {
        if (consentScope !== scope) return;
        ++consentVersion;
        apply(value);
      }, scope);
    }
    if (typeof transport.getSkipWebConsent === "function") {
      Promise.resolve(transport.getSkipWebConsent(scope))
        .then(value => { if (version === consentVersion) apply(value); })
        .catch(() => {});
    } else if (transport.mode !== "extension") {
      try { apply(localStorage.getItem("gemini_connect_skip_web_consent_v3:" + scope) === "1"); } catch {}
    }
  }

  let fileCardsPrefResolved = typeof transport.getFileCardsEnabled !== "function";
  let fileCardsPrefTouched = false;
  let unsubFileCardsStorage = null;
  if (typeof transport.getFileCardsEnabled === "function") {
    Promise.resolve(transport.getFileCardsEnabled())
      .then((enabled) => {
        fileCardsPrefResolved = true;
        if (destroyed) return;
        if (fileCardsPrefTouched) {
          if (state.fileCardsEnabled && !document.hidden) {
            startHeartbeat({ immediate: true });
          }
          return;
        }
        const nextVal = enabled !== false;
        const changed = nextVal !== state.fileCardsEnabled;
        state.fileCardsEnabled = nextVal;
        if (!nextVal) {
          stopHeartbeat();
          clearFileCards();
        } else {
          startHeartbeat({ immediate: true });
          scanFileCardBlocks();
        }
        if (changed) renderBottom();
      })
      .catch(() => {
        fileCardsPrefResolved = true;
        if (destroyed) return;
        if (state.fileCardsEnabled && !document.hidden) {
          startHeartbeat({ immediate: true });
        }
      });
  } else if (transport.mode !== "extension") {
    try {
      const stored = localStorage.getItem("gemini_connect_file_cards_enabled_v1");
      if (stored === "0") state.fileCardsEnabled = false;
    } catch {}
  }
  if (typeof transport.onFileCardsEnabledChange === "function") {
    unsubFileCardsStorage = transport.onFileCardsEnabledChange((nextVal) => {
      if (destroyed) return;
      fileCardsPrefTouched = true;
      fileCardsPrefResolved = true;
      const enabled = nextVal !== false;
      if (enabled === state.fileCardsEnabled) return;
      state.fileCardsEnabled = enabled;
      if (!enabled) {
        stopHeartbeat();
        clearFileCards();
      } else {
        startHeartbeat({ immediate: true });
        scanFileCardBlocks();
      }
      renderBottom();
    });
  }

  const defaultConnectorName = normalizeConnectorName(transport.defaultConnectorName || "Gemini Connect") || "Gemini Connect";
  state.connectorNameDraft = defaultConnectorName;

  function effectiveConnectorName() {
    const cleaned = sanitizeConnectorName(state.connectorName);
    if (cleaned) return cleaned;
    // 当前项目没有专属名称时回退全局默认名（旧单连接器用户行为不变）。
    return defaultConnectorName;
  }

  function projectConnectorName(projectId) {
    if (!projectId) return "";
    return sanitizeConnectorName(state.connectorMap?.[projectId] || "");
  }

  function sanitizeConnectorMap(rawMap, persistFix = false) {
    if (!rawMap || typeof rawMap !== "object" || Array.isArray(rawMap)) return {};
    const out = {};
    const dirtyIds = [];
    for (const [pid, val] of Object.entries(rawMap)) {
      const raw = normalizeConnectorName(val);
      const cleaned = sanitizeConnectorName(raw);
      if (raw && !cleaned) {
        dirtyIds.push(pid);
        continue;
      }
      out[pid] = cleaned;
    }
    if (persistFix && dirtyIds.length > 0) {
      if (typeof transport.setConnectorForProject === "function") {
        for (const pid of dirtyIds) {
          Promise.resolve(transport.setConnectorForProject(pid, "")).catch(() => {});
        }
      } else if (transport.mode !== "extension") {
        try {
          localStorage.setItem("gemini_connect_connector_map_v1", JSON.stringify(out));
        } catch {}
      }
    }
    return out;
  }

  function applyProjectConnectorName(forceDraft = false) {
    const projectId = state.selectedProjectId;
    const projectChanged = state.connectorProjectId !== projectId;
    state.connectorProjectId = projectId;
    const cleanGlobal = sanitizeConnectorName(state.globalConnectorName);
    if (!projectId) {
      state.connectorName = cleanGlobal;
      if (forceDraft || !state.connectorNameDraft) {
        state.connectorNameDraft = state.connectorName || defaultConnectorName;
      }
      return;
    }
    const registered = state.selectedConnectionId === `remote-secret:${projectId}`
      ? state.dashboard?.connectors?.find(c => c.project === projectId) : null;
    let forProject = sanitizeConnectorName(registered?.name) || projectConnectorName(projectId);
    // 老用户迁移：完全没有项目映射时，把旧全局连接器名一次性归到当前项目。
    if (!forProject && cleanGlobal && Object.keys(state.connectorMap || {}).length === 0) {
      forProject = cleanGlobal;
      state.connectorMap = { ...(state.connectorMap || {}), [projectId]: forProject };
      if (typeof transport.setConnectorForProject === "function") {
        Promise.resolve(transport.setConnectorForProject(projectId, forProject)).catch(() => {});
      } else if (transport.mode !== "extension") {
        try {
          const map = JSON.parse(localStorage.getItem("gemini_connect_connector_map_v1") || "{}");
          localStorage.setItem("gemini_connect_connector_map_v1", JSON.stringify({ ...map, [projectId]: forProject }));
        } catch {}
      }
    }
    state.connectorName = forProject || "";
    // 仅在切项目/首次加载/草稿为空时重置草稿，避免刷新吞掉正在输入的名称。
    if (forceDraft || projectChanged || !state.connectorNameDraft) {
      state.connectorNameDraft = state.connectorName || defaultConnectorName;
    }
  }

  function setConnectorName(nextName) {
    const cleaned = sanitizeConnectorName(nextName);
    state.connectorName = cleaned;
    state.connectorNameDraft = cleaned || defaultConnectorName;
    const projectId = state.selectedProjectId;
    if (projectId) {
      state.connectorMap = { ...(state.connectorMap || {}), [projectId]: cleaned };
      if (typeof transport.setConnectorForProject === "function") {
        Promise.resolve(transport.setConnectorForProject(projectId, cleaned)).catch(() => {});
      } else if (transport.mode !== "extension") {
        try {
          const map = JSON.parse(localStorage.getItem("gemini_connect_connector_map_v1") || "{}");
          localStorage.setItem("gemini_connect_connector_map_v1", JSON.stringify({ ...map, [projectId]: cleaned }));
        } catch {}
      }
    }
    // 始终同步全局键，兼容未映射项目与旧版本前端。
    state.globalConnectorName = cleaned;
    if (typeof transport.setConnectorName === "function") {
      Promise.resolve(transport.setConnectorName(cleaned)).catch(() => {});
    } else if (transport.mode !== "extension") {
      try {
        localStorage.setItem("gemini_connect_connector_name", cleaned);
      } catch {}
    }
  }

  let unsubConnectorStorage = null;
  let unsubConnectorMapStorage = null;
  if (typeof transport.getConnectorMap === "function") {
    Promise.resolve(transport.getConnectorMap())
      .then((saved) => {
        if (destroyed) return;
        state.connectorMap = sanitizeConnectorMap(saved, true);
        applyProjectConnectorName(true);
        scanWebConsent();
        renderTop();
        renderBottom();
      })
      .catch(() => {});
  } else if (transport.mode !== "extension") {
    try {
      const map = JSON.parse(localStorage.getItem("gemini_connect_connector_map_v1") || "{}");
      state.connectorMap = sanitizeConnectorMap(map, true);
    } catch {}
  }
  if (typeof transport.getConnectorName === "function") {
    Promise.resolve(transport.getConnectorName())
      .then((saved) => {
        if (destroyed) return;
        const raw = normalizeConnectorName(saved);
        const cleaned = sanitizeConnectorName(raw);
        if (raw && !cleaned && typeof transport.setConnectorName === "function") {
          Promise.resolve(transport.setConnectorName("")).catch(() => {});
        }
        state.globalConnectorName = cleaned;
        applyProjectConnectorName(false);
        scanWebConsent();
        renderTop();
        renderBottom();
      })
      .catch(() => {});
  } else if (transport.mode !== "extension") {
    try {
      const raw = normalizeConnectorName(localStorage.getItem("gemini_connect_connector_name") || "");
      const cleaned = sanitizeConnectorName(raw);
      if (raw && !cleaned) {
        localStorage.setItem("gemini_connect_connector_name", "");
      }
      state.globalConnectorName = cleaned;
      applyProjectConnectorName(true);
    } catch {}
  }
  if (typeof transport.onConnectorNameChange === "function") {
    unsubConnectorStorage = transport.onConnectorNameChange((nextVal) => {
      if (destroyed) return;
      const cleaned = sanitizeConnectorName(nextVal);
      if (cleaned === state.globalConnectorName) return;
      state.globalConnectorName = cleaned;
      applyProjectConnectorName(false);
      scanWebConsent();
      renderTop();
      renderBottom();
    });
  }
  if (typeof transport.onConnectorMapChange === "function") {
    unsubConnectorMapStorage = transport.onConnectorMapChange((nextMap) => {
      if (destroyed) return;
      state.connectorMap = sanitizeConnectorMap(nextMap, false);
      applyProjectConnectorName(true);
      scanWebConsent();
      renderTop();
      renderBottom();
    });
  }

  // 注入轻量接管隐藏样式：被正上方流光卡片接管的原卡直接不占位置，点击瞬间离屏实体盒确保事件生效；
  // 一键激活工具期间临时静默隐藏原生 @ 菜单（保留几何与点击性，肉眼零闪烁）；
  // 回复内本机路径旁轻量「打开位置」小图标按钮样式（深浅色通用，不干扰正文选中复制）
  let hijackStyle = document.getElementById("gemini-connect-hijack-style");
  if (!hijackStyle) {
    hijackStyle = document.createElement("style");
    hijackStyle.id = "gemini-connect-hijack-style";
    hijackStyle.textContent =
      '[data-gc-hijacked="1"]{display:none !important;}' +
      '[data-gc-file-cards-hidden="1"]{display:none !important;}' +
      '[data-gc-hijacked="clicking"]{position:fixed !important;left:-9999px !important;top:-9999px !important;opacity:0 !important;pointer-events:none !important;}' +
      '[data-gc-activating-mention="1"] .cdk-overlay-container,[data-gc-activating-mention="1"] .cdk-overlay-pane,[data-gc-activating-mention="1"] [role="menu"],[data-gc-activating-mention="1"] [role="listbox"]{opacity:0 !important;pointer-events:none !important;transition:none !important;animation:none !important;}' +
      '.gc-path-reveal-btn{display:inline-flex;align-items:center;justify-content:center;vertical-align:middle;width:19px;height:19px;margin:0 2px 0 4px;padding:0;border-radius:5px;border:1px solid color-mix(in srgb,currentColor 18%,transparent);background:color-mix(in srgb,currentColor 7%,transparent);color:inherit;opacity:.68;cursor:pointer;line-height:1;transition:opacity .15s ease,background-color .15s ease,border-color .15s ease,color .15s ease,transform .12s ease;}' +
      '.gc-path-reveal-btn:hover{opacity:1;color:#3367e8;border-color:rgba(51,103,232,.48);background:rgba(51,103,232,.14);}' +
      '.gc-path-reveal-btn:active{transform:scale(.94);}' +
      '.gc-path-reveal-btn[data-state="busy"]{opacity:.48;cursor:wait;}' +
      '.gc-path-reveal-btn[data-state="ok"]{opacity:1;color:#1ea362;border-color:rgba(30,163,98,.48);background:rgba(30,163,98,.14);}' +
      '.gc-path-reveal-btn[data-state="error"]{opacity:1;color:#d93829;border-color:rgba(217,56,41,.48);background:rgba(217,56,41,.14);}' +
      '.gc-path-reveal-toast{position:fixed;z-index:2147483645;max-width:340px;padding:6px 10px;border-radius:8px;font-size:12px;line-height:1.4;font-family:system-ui,-apple-system,sans-serif;color:#fff;background:rgba(20,24,33,.92);border:1px solid rgba(255,255,255,.14);box-shadow:0 8px 24px rgba(0,0,0,.28);pointer-events:none;}' +
      '.gc-path-reveal-toast[data-tone="error"]{background:rgba(166,34,26,.95);border-color:rgba(255,180,170,.3);}' +
      '.gc-file-cards{display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;margin:8px 0 2px;padding:0;font-family:"Google Sans","Inter","Noto Sans CJK SC",system-ui,-apple-system,sans-serif;}' +
      '.gc-file-card-btn{display:inline-flex;align-items:center;gap:5px;max-width:100%;padding:2px 7px 2px 5px;border-radius:6px;border:none;background:transparent;color:#1a73e8;font:500 13.5px/1.45 "Google Sans","Inter","Noto Sans CJK SC",system-ui,-apple-system,sans-serif;cursor:pointer;transition:background-color .14s ease,color .14s ease,opacity .14s ease;}' +
      'body.dark-theme .gc-file-card-btn{color:#7cacf8;}' +
      '@media (prefers-color-scheme:dark){.gc-file-card-btn{color:#7cacf8;}}' +
      '.gc-file-card-btn:hover{background:rgba(26,115,232,.10);}' +
      'body.dark-theme .gc-file-card-btn:hover{background:rgba(124,172,248,.13);}' +
      '@media (prefers-color-scheme:dark){.gc-file-card-btn:hover{background:rgba(124,172,248,.13);}}' +
      '.gc-file-card-btn:hover .gc-file-card-label{text-decoration:underline;text-underline-offset:2px;}' +
      '.gc-file-card-btn[data-state="busy"]{opacity:.55;cursor:wait;}' +
      '.gc-file-card-btn[data-state="ok"]{color:#1ea362 !important;}' +
      '.gc-file-card-btn[data-state="error"]{color:#d93829 !important;}' +
      '.gc-file-card-icon{display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;flex:0 0 auto;}' +
      '.gc-file-card-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:300px;}';
    (document.head || document.documentElement).append(hijackStyle);
  }

  const overlayInstanceId = `gb_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  try {
    if (typeof CustomEvent === "function" && typeof document.dispatchEvent === "function") {
      document.dispatchEvent(new CustomEvent("gemini-connect:overlay-replace", { detail: { instanceId: overlayInstanceId } }));
    }
  } catch {}
  for (const staleHost of [...document.querySelectorAll("[data-gemini-connect-host]")]) {
    staleHost.remove();
  }

  const topHost = document.createElement("div");
  topHost.setAttribute("data-gemini-connect-host", "top");
  const bottomHost = document.createElement("div");
  bottomHost.setAttribute("data-gemini-connect-host", "bottom");

  const topShadow = topHost.attachShadow({ mode: shadowMode });
  const bottomShadow = bottomHost.attachShadow({ mode: shadowMode });

  const topStyle = document.createElement("style");
  topStyle.textContent = OVERLAY_CSS;
  const bottomStyle = document.createElement("style");
  bottomStyle.textContent = OVERLAY_CSS;

  const topRoot = el("div", { class: "gc-root", "data-theme": state.theme });
  const bottomRoot = el("div", { class: "gc-root", "data-theme": state.theme });
  const particleLayer = el("div", { class: "gc-particle-layer", "aria-hidden": "true" });

  topShadow.append(topStyle, topRoot);
  bottomShadow.append(bottomStyle, bottomRoot);

  // 阻止浮窗内输入框按键继续向宿主页冒泡（防止关闭态 Shadow DOM 触发宿主页快捷键抢焦点）
  const isolateEditableKeys = (rootNode) => {
    if (!rootNode?.addEventListener) return;
    const stopIfEditable = (ev) => {
      const path = typeof ev.composedPath === "function" ? ev.composedPath() : [ev.target];
      if (path.some(isEditableElement)) {
        ev.stopPropagation?.();
      }
    };
    rootNode.addEventListener("keydown", stopIfEditable);
    rootNode.addEventListener("keypress", stopIfEditable);
    rootNode.addEventListener("keyup", stopIfEditable);
  };
  isolateEditableKeys(topRoot);
  isolateEditableKeys(bottomRoot);

  let toastTimer = null;
  let pollTimer = null;
  let liveTimer = null;
  let heartbeatTimer = null;
  let heartbeatInFlight = false;
  let countdownTimer = null;
  const heartbeatInterval =
    Number.isFinite(heartbeatIntervalMs) && heartbeatIntervalMs > 0
      ? heartbeatIntervalMs
      : DEFAULT_HEARTBEAT_INTERVAL_MS;

  function stopHeartbeat() {
    if (heartbeatTimer) {
      clearInterval(heartbeatTimer);
      heartbeatTimer = null;
    }
  }

  function sendHeartbeatNow() {
    if (
      destroyed ||
      document.hidden ||
      !state.fileCardsEnabled ||
      heartbeatInFlight ||
      typeof transport.sendHeartbeat !== "function"
    ) {
      return;
    }
    heartbeatInFlight = true;
    try {
      Promise.resolve(transport.sendHeartbeat())
        .catch(() => {})
        .finally(() => {
          heartbeatInFlight = false;
        });
    } catch {
      heartbeatInFlight = false;
    }
  }

  function startHeartbeat({ immediate = true } = {}) {
    stopHeartbeat();
    if (
      destroyed ||
      document.hidden ||
      !fileCardsPrefResolved ||
      !state.fileCardsEnabled ||
      typeof transport.sendHeartbeat !== "function"
    ) {
      return;
    }
    if (immediate) {
      sendHeartbeatNow();
    }
    heartbeatTimer = setInterval(() => {
      if (destroyed || document.hidden || !state.fileCardsEnabled) {
        stopHeartbeat();
        return;
      }
      sendHeartbeatNow();
    }, heartbeatInterval);
  }
  let recentCallTimer = null;
  let recentCallFadeTimer = null;
  let glowFadeTimer = null;
  let activateMorphTimer = null;
  let noteDecrementTimer = null;
  let dotAbsorbTimer = null;
  let updateCheckTimer = null;
  let islandHoverTimer = null;
  let islandHovered = false;
  let destroyed = false;

  function applyIslandCompactInPlace(compact) {
    const curBar = bottomRoot.querySelector(".gc-bar");
    const extraEl = curBar?.querySelector(".gc-island-extra");
    if (!curBar || !extraEl || curBar.getAttribute("data-island") !== "true") return false;
    curBar.setAttribute("data-island-compact", String(compact));
    curBar.setAttribute("aria-expanded", String(!compact));
    curBar.setAttribute("aria-label", compact ? tr("overlay.barAriaCompact") : tr("overlay.barAria"));
    if (compact) {
      curBar.setAttribute("role", "button");
      curBar.setAttribute("tabindex", "0");
    } else {
      curBar.removeAttribute("role");
      curBar.removeAttribute("tabindex");
    }
    extraEl.setAttribute("aria-hidden", String(compact));
    return true;
  }

  function setIslandExpanded(nextExpanded) {
    const val = Boolean(nextExpanded);
    if (state.islandExpanded === val) return;
    state.islandExpanded = val;
    const islandMode = !cachedFound?.explicit;
    if (islandMode && !hasUrgentIslandActivityNow()) {
      if (applyIslandCompactInPlace(!val)) {
        syncAnchors(false);
        return;
      }
    }
    renderBottom();
  }

  const onIslandMouseEnter = () => {
    islandHovered = true;
    if (destroyed || cachedFound?.explicit) return;
    clearTimeout(islandHoverTimer);
    islandHoverTimer = setTimeout(() => {
      if (destroyed || state.islandExpanded) return;
      setIslandExpanded(true);
    }, 80);
  };
  const onIslandMouseLeave = () => {
    islandHovered = false;
    clearTimeout(islandHoverTimer);
    if (destroyed || !state.islandExpanded) return;
    islandHoverTimer = setTimeout(() => {
      if (destroyed || islandHovered || !state.islandExpanded) return;
      setIslandExpanded(false);
    }, 340);
  };
  bottomRoot.addEventListener("mouseenter", onIslandMouseEnter);
  bottomRoot.addEventListener("mouseleave", onIslandMouseLeave);

  const DEFAULT_REPO_URL = "https://github.com/NootGanYu/gemini-connect";
  const DEFAULT_RELEASES_URL = `${DEFAULT_REPO_URL}/releases/latest`;
  const DISMISSED_UPDATE_KEY = "gemini_connect_dismissed_update_v1";

  function localExtensionVersion() {
    const fromTransport = String(transport.extensionVersion ?? "").trim();
    if (fromTransport) return fromTransport;
    try {
      const ext = globalThis.browser ?? globalThis.chrome;
      return String(ext?.runtime?.getManifest?.()?.version ?? "").trim();
    } catch {
      return "";
    }
  }

  function callCheckUpdate(force = false) {
    if (typeof transport.checkUpdate === "function") {
      return Promise.resolve(transport.checkUpdate(Boolean(force)));
    }
    if (transport.mode !== "extension") return Promise.resolve(null);
    const ext = globalThis.browser ?? globalThis.chrome;
    const payload = { channel: "gemini-connect-v1", op: "update.check", force: Boolean(force) };
    if (globalThis.browser?.runtime?.sendMessage) {
      return ext.runtime.sendMessage(payload).then((reply) => (reply?.ok ? reply.data : null)).catch(() => null);
    }
    if (globalThis.chrome?.runtime?.sendMessage) {
      return new Promise((resolve) => {
        try {
          globalThis.chrome.runtime.sendMessage(payload, (reply) => {
            if (globalThis.chrome?.runtime?.lastError || !reply?.ok) return resolve(null);
            resolve(reply.data);
          });
        } catch {
          resolve(null);
        }
      });
    }
    return Promise.resolve(null);
  }

  function loadDismissedUpdateVersion() {
    if (typeof transport.getDismissedUpdateVersion === "function") {
      return Promise.resolve(transport.getDismissedUpdateVersion()).then((v) => String(v ?? "").trim()).catch(() => "");
    }
    const ext = globalThis.browser ?? globalThis.chrome;
    const area = ext?.storage?.local;
    if (area) {
      if (globalThis.browser?.storage?.local?.get) {
        return area.get(DISMISSED_UPDATE_KEY).then((r) => String(r?.[DISMISSED_UPDATE_KEY] ?? "").trim()).catch(() => "");
      }
      return new Promise((resolve) => {
        try {
          area.get([DISMISSED_UPDATE_KEY], (r) => resolve(String(r?.[DISMISSED_UPDATE_KEY] ?? "").trim()));
        } catch {
          resolve("");
        }
      });
    }
    try {
      return Promise.resolve(String(localStorage.getItem(DISMISSED_UPDATE_KEY) || "").trim());
    } catch {
      return Promise.resolve("");
    }
  }

  function saveDismissedUpdateVersion(ver) {
    const cleaned = String(ver ?? "").trim();
    state.dismissedUpdateVersion = cleaned;
    if (typeof transport.setDismissedUpdateVersion === "function") {
      Promise.resolve(transport.setDismissedUpdateVersion(cleaned)).catch(() => {});
      return;
    }
    const ext = globalThis.browser ?? globalThis.chrome;
    const area = ext?.storage?.local;
    if (area) {
      try {
        area.set({ [DISMISSED_UPDATE_KEY]: cleaned });
      } catch {}
      return;
    }
    try {
      localStorage.setItem(DISMISSED_UPDATE_KEY, cleaned);
    } catch {}
  }

  function hasPendingUpdateBanner() {
    const info = state.updateInfo;
    if (!info || !info.hasUpdate || !info.latestVersion) return false;
    return info.latestVersion !== state.dismissedUpdateVersion;
  }

  async function checkForRepoUpdate({ force = false, quiet = true } = {}) {
    if (state.updateChecking) return state.updateInfo;
    state.updateChecking = true;
    if (!quiet) renderTop();
    try {
      const info = await callCheckUpdate(force);
      if (destroyed) return null;
      if (info && typeof info === "object") {
        const curVer = String(info.currentVersion || localExtensionVersion() || "").trim();
        const latestVer = String(info.latestVersion || "").trim().replace(/^v/i, "");
        const hasUpdate =
          typeof info.hasUpdate === "boolean"
            ? info.hasUpdate
            : Boolean(curVer && latestVer && compareReleaseVersions(latestVer, curVer) > 0);
        state.updateInfo = {
          ...info,
          currentVersion: curVer,
          latestVersion: latestVer,
          latestTag: info.latestTag || (latestVer ? `v${latestVer}` : ""),
          hasUpdate,
          repoUrl: info.repoUrl || DEFAULT_REPO_URL,
          releaseUrl: info.releaseUrl || DEFAULT_RELEASES_URL,
        };
        if (!quiet) {
          if (info.ok === false) {
            showToast(info.error || tr("overlay.updateCheckFailed"), "error");
          } else if (hasUpdate) {
            if (state.dismissedUpdateVersion === latestVer) {
              saveDismissedUpdateVersion("");
            }
            showToast(tr("overlay.updateFound", { tag: state.updateInfo.latestTag }), "ok");
          } else {
            showToast(tr("overlay.updateLatest"), "ok");
          }
        }
      } else if (!quiet) {
        showToast(tr("overlay.updateUnsupported"), "info");
      }
      renderBottom();
      if (state.drawerTab === "settings") renderTop();
      return state.updateInfo;
    } finally {
      state.updateChecking = false;
      if (!destroyed && state.drawerTab === "settings") renderTop();
    }
  }

  function renderUpdateBannerNode() {
    if (!hasPendingUpdateBanner()) return null;
    const info = state.updateInfo;
    const latestLabel = info.latestTag || `v${info.latestVersion}`;
    const curLabel = info.currentVersion ? tr("overlay.updateCurrentVer", { ver: info.currentVersion }) : "";
    const dismissBtn = el("button", {
      type: "button",
      class: "gc-btn-ghost",
      "data-action": "dismiss-update",
      text: tr("overlay.updateDismiss"),
    });
    dismissBtn.addEventListener("click", () => {
      saveDismissedUpdateVersion(info.latestVersion);
      renderBottom();
      renderTop();
    });
    return el("div", { class: "gc-update-banner", "data-section": "repo-update-banner" }, [
      el("div", { class: "gc-update-banner-head" }, [
        el("h4", { class: "gc-update-banner-title", text: tr("overlay.updateFound", { tag: latestLabel }) }),
        curLabel ? el("span", { class: "gc-update-banner-ver", text: curLabel }) : null,
      ]),
      info.summary ? el("p", { class: "gc-update-banner-sub", text: info.summary }) : null,
      el("div", { class: "gc-update-banner-actions" }, [
        el("a", {
          class: "gc-update-link-btn",
          "data-action": "open-release",
          href: info.releaseUrl || DEFAULT_RELEASES_URL,
          target: "_blank",
          rel: "noopener noreferrer",
          text: tr("overlay.updateGoGithub"),
        }),
        dismissBtn,
      ]),
    ]);
  }

  function renderVersionFooterNode() {
    const info = state.updateInfo;
    const curVer = info?.currentVersion || localExtensionVersion();
    const verLabel = curVer ? `v${curVer}` : tr("overlay.verLocal");
    let statusText = "";
    if (state.updateChecking) {
      statusText = tr("overlay.verChecking");
    } else if (info?.hasUpdate && info.latestVersion) {
      statusText = tr("overlay.verNewAvailable", { tag: info.latestTag || `v${info.latestVersion}` });
    } else if (info?.ok === true) {
      statusText = tr("overlay.verUpToDate");
    } else if (info?.ok === false) {
      statusText = tr("overlay.verFailed");
    }

    const checkBtn = el("button", {
      type: "button",
      class: "gc-version-link",
      "data-action": "check-repo-update",
      disabled: state.updateChecking,
      text: state.updateChecking ? tr("overlay.verChecking") : tr("overlay.verCheckBtn"),
    });
    checkBtn.addEventListener("click", () => {
      checkForRepoUpdate({ force: true, quiet: false });
    });

    const repoLink = el("a", {
      class: "gc-version-link",
      href: info?.hasUpdate ? info.releaseUrl || DEFAULT_RELEASES_URL : info?.repoUrl || DEFAULT_REPO_URL,
      target: "_blank",
      rel: "noopener noreferrer",
      text: info?.hasUpdate ? tr("overlay.verDownloadBtn") : "GitHub",
    });

    return el("div", { class: "gc-version-foot", "data-section": "repo-version-footer" }, [
      el("span", {
        class: "gc-version-meta",
        text: statusText ? `Gemini Connect ${verLabel} · ${statusText}` : `Gemini Connect ${verLabel}`,
      }),
      el("span", { class: "gc-version-actions" }, [checkBtn, repoLink]),
    ]);
  }

  loadDismissedUpdateVersion().then((ver) => {
    if (destroyed || !ver) return;
    state.dismissedUpdateVersion = ver;
    renderBottom();
    if (state.drawerTab === "settings") renderTop();
  });

  function showToast(text, tone = "info") {
    state.toast = { text, tone };
    renderTop();
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      state.toast = null;
      renderTop();
    }, 3000);
  }

  function setTheme(nextTheme) {
    state.theme = nextTheme;
    topRoot.setAttribute("data-theme", nextTheme);
    bottomRoot.setAttribute("data-theme", nextTheme);
  }

  function setSkipWebConsent(enabled) {
    if (!consentScope) return;
    ++consentVersion;
    state.skipWebConsent = Boolean(enabled);
    if (state.skipWebConsent) state.handledFingerprints.clear();
    if (typeof transport.setSkipWebConsent === "function") {
      Promise.resolve(transport.setSkipWebConsent(state.skipWebConsent, consentScope)).catch(() => {});
    } else if (transport.mode !== "extension") {
      try {
        localStorage.setItem("gemini_connect_skip_web_consent_v3:" + consentScope, state.skipWebConsent ? "1" : "0");
      } catch {}
    }
    scanWebConsent();
  }

  function setFileCardsEnabled(enabled, { notify = false } = {}) {
    fileCardsPrefTouched = true;
    fileCardsPrefResolved = true;
    const nextVal = Boolean(enabled);
    state.fileCardsEnabled = nextVal;
    if (typeof transport.setFileCardsEnabled === "function") {
      Promise.resolve(transport.setFileCardsEnabled(nextVal)).catch(() => {});
    } else if (transport.mode !== "extension") {
      try {
        localStorage.setItem("gemini_connect_file_cards_enabled_v1", nextVal ? "1" : "0");
      } catch {}
    }
    if (!nextVal) {
      stopHeartbeat();
      clearFileCards();
    } else {
      startHeartbeat({ immediate: true });
      scanFileCardBlocks();
    }
    renderBottom();
    if (notify) {
      showToast(tr(nextVal ? "overlay.toastFileCardsEnabled" : "overlay.toastFileCardsDisabled"), "info");
    }
  }

  function closeDrawerWithSmoothIsland() {
    state.drawerTab = null;
    state.skillPicker = null;
    state.moreSettingsOpen = false;
    state.projectMenuOpen = false;
    state.riskConfirm = null;
    state.workspaceAddForm = null;
    state.removingProjectConfirmId = null;
    state.connectorPicker = null;
    const shouldSmoothCollapse = Boolean(
      !islandHovered && !state.islandExpanded && !cachedFound?.explicit
    );
    if (shouldSmoothCollapse) {
      state.islandExpanded = true;
      renderAll();
      requestAnimationFrame(() => {
        if (!destroyed && !islandHovered && !state.drawerTab && !state.connectorPicker) setIslandExpanded(false);
      });
      return;
    }
    renderAll();
  }

  function openOrToggleDrawer(tab) {
    if (state.drawerTab === tab) {
      closeDrawerWithSmoothIsland();
      return;
    }
    state.drawerTab = tab;
    state.skillPicker = null;
    if (tab === "skills") loadSkillPicker();
    // 每次打开设置卡片一律默认显示摘要！
    state.moreSettingsOpen = false;
    state.projectMenuOpen = false;
    state.riskConfirm = null;
    state.workspaceAddForm = null;
    state.removingProjectConfirmId = null;
    state.connectorPicker = null;
    if (tab === "records" || tab === "notes") {
      refreshAll(false, true);
    }
    renderAll();
  }

  const ACTIVATED_PATHS_KEY = "gemini_connect_activated_paths_v1";
  const DEACTIVATED_PATHS_KEY = "gemini_connect_deactivated_paths_v1";
  function loadPathSet(key, targetSet, fallbackStorage = null) {
    try {
      const raw = globalThis.localStorage?.getItem(key) ?? fallbackStorage?.getItem?.(key);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (Array.isArray(parsed)) {
          for (const p of parsed) {
            if (typeof p === "string" && p.startsWith("/")) targetSet.add(p);
          }
        }
      }
    } catch {}
  }
  loadPathSet(ACTIVATED_PATHS_KEY, state.activatedChatPaths, globalThis.sessionStorage);
  loadPathSet(DEACTIVATED_PATHS_KEY, state.deactivatedChatPaths);
  for (const p of state.deactivatedChatPaths) {
    state.activatedChatPaths.delete(p);
  }

  function persistPathSet(key, targetSet, maxItems = 100) {
    try {
      const arr = [...targetSet].slice(-maxItems);
      globalThis.localStorage?.setItem(key, JSON.stringify(arr));
    } catch {}
  }

  function markChatPathActivated(pathname) {
    if (!pathname || isHomeUrlPath(pathname)) return;
    if (state.deactivatedChatPaths.delete(pathname)) {
      persistPathSet(DEACTIVATED_PATHS_KEY, state.deactivatedChatPaths);
    }
    if (!state.activatedChatPaths.has(pathname)) {
      state.activatedChatPaths.add(pathname);
      persistPathSet(ACTIVATED_PATHS_KEY, state.activatedChatPaths);
    }
  }

  function unmarkChatPathActivated(pathname) {
    if (!pathname) return;
    if (!isHomeUrlPath(pathname) && !state.deactivatedChatPaths.has(pathname)) {
      state.deactivatedChatPaths.add(pathname);
      persistPathSet(DEACTIVATED_PATHS_KEY, state.deactivatedChatPaths);
    }
    if (state.activatedChatPaths.delete(pathname)) {
      persistPathSet(ACTIVATED_PATHS_KEY, state.activatedChatPaths);
    }
  }

  function hasSentConnectorInChat(doc, targetName) {
    if (!doc?.querySelectorAll) return false;
    const turns = doc.querySelectorAll("user-query, [data-message-author-role='user']");
    if (!turns || turns.length === 0) return false;
    const wanted = String(targetName ?? "").trim().toLowerCase();
    for (const turn of turns) {
      const txt = String(turn?.textContent ?? "");
      if (!txt) continue;
      if (wanted && txt.toLowerCase().includes(wanted)) return true;
    }
    return false;
  }

  function isConnectorActiveNow() {
    if (state.connectorDraftActive) return true;
    const curPath = location.pathname || "/";
    if (!isHomeUrlPath(curPath)) {
      if (state.activatedChatPaths.has(curPath)) return true;
      if (!state.deactivatedChatPaths.has(curPath)) {
        if (hasSentConnectorInChat(document, effectiveConnectorName())) {
          return true;
        }
      }
    }
    return false;
  }

  function commitPendingDraftActivation() {
    if (!state.connectorDraftActive) return;
    const curPath = location.pathname || "/";
    if (isHomeUrlPath(curPath)) {
      state.pendingHomeActivatedAt = Date.now();
    } else {
      markChatPathActivated(curPath);
    }
  }

  const ACTIVATE_MORPH_MS = 1150;

  function prefersReducedMotion() {
    try {
      return Boolean(globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches);
    } catch {
      return false;
    }
  }

  function triggerActivateMorph() {
    if (prefersReducedMotion()) return;
    state.activateMorph = { startedAt: performance.now(), durationMs: ACTIVATE_MORPH_MS };
    clearTimeout(activateMorphTimer);
    activateMorphTimer = setTimeout(() => {
      state.activateMorph = null;
      activateMorphTimer = null;
      if (!destroyed) renderBottom(true);
    }, ACTIVATE_MORPH_MS + 40);
  }

  function triggerDotAbsorbFlash() {
    if (destroyed || prefersReducedMotion()) return;
    state.dotAbsorbUntil = performance.now() + 620;
    clearTimeout(dotAbsorbTimer);
    dotAbsorbTimer = setTimeout(() => {
      state.dotAbsorbUntil = 0;
      dotAbsorbTimer = null;
      if (!destroyed) renderBottom(true);
    }, 640);
    renderBottom(true);
  }

  function launchNoteParticlesToDot(tone = "cobalt") {
    if (destroyed || prefersReducedMotion()) return;
    const notesBtn = bottomRoot.querySelector('[data-action="open-notes"]');
    const dotEl = bottomRoot.querySelector(".gc-dot");
    if (!notesBtn || !dotEl) return;
    const hostRect = bottomHost.getBoundingClientRect?.();
    const srcRect = notesBtn.getBoundingClientRect?.();
    const dstRect = dotEl.getBoundingClientRect?.();
    if (
      !hostRect ||
      !srcRect ||
      !dstRect ||
      hostRect.width <= 0 ||
      srcRect.width <= 0 ||
      dstRect.width <= 0
    ) {
      return;
    }
    const sx = srcRect.left + srcRect.width / 2 - hostRect.left;
    const sy = srcRect.top + srcRect.height / 2 - hostRect.top;
    const tx = dstRect.left + dstRect.width / 2 - hostRect.left;
    const ty = dstRect.top + dstRect.height / 2 - hostRect.top;
    const dist = Math.hypot(tx - sx, ty - sy);
    if (!Number.isFinite(dist) || dist < 12) return;

    const count = 7;
    let maxEndMs = 0;
    for (let i = 0; i < count; i++) {
      const size = 2.6 + (i % 3) * 0.7;
      const angle = ((i / count) * Math.PI * 2) - 0.6;
      const burstR = 8 + (i % 3) * 4.5;
      const bx = sx + Math.cos(angle) * burstR;
      const by = sy + Math.sin(angle) * burstR;
      const arcLift = (i % 2 === 0 ? -1 : 1) * (10 + (i % 3) * 5);
      const mx = (sx + tx) * 0.5 + (i - 3) * 6;
      const my = (sy + ty) * 0.5 + arcLift;
      const delay = i * 42;
      const dur = 860 + (i % 3) * 85;
      if (delay + dur > maxEndMs) maxEndMs = delay + dur;

      const p = el("span", {
        class: "gc-note-particle",
        "data-tone": tone === "warn" ? "warn" : "cobalt",
      });
      p.style.width = `${size}px`;
      p.style.height = `${size}px`;
      p.style.setProperty("--sx", `${(sx - size / 2).toFixed(1)}px`);
      p.style.setProperty("--sy", `${(sy - size / 2).toFixed(1)}px`);
      p.style.setProperty("--bx", `${(bx - size / 2).toFixed(1)}px`);
      p.style.setProperty("--by", `${(by - size / 2).toFixed(1)}px`);
      p.style.setProperty("--mx", `${(mx - size / 2).toFixed(1)}px`);
      p.style.setProperty("--my", `${(my - size / 2).toFixed(1)}px`);
      p.style.setProperty("--tx", `${(tx - size / 2).toFixed(1)}px`);
      p.style.setProperty("--ty", `${(ty - size / 2).toFixed(1)}px`);
      p.style.setProperty("--delay", `${delay}ms`);
      p.style.setProperty("--dur", `${dur}ms`);
      particleLayer.append(p);
      setTimeout(() => p.remove(), delay + dur + 80);
    }
    setTimeout(() => triggerDotAbsorbFlash(), Math.max(420, maxEndMs - 140));
  }

  function syncNoteCountDisplay(actualCount, hasSteer) {
    if (hasSteer) state.noteCountTone = "warn";
    else if (actualCount > 0) state.noteCountTone = "cobalt";

    if (state.noteCountDisplay === null || prefersReducedMotion()) {
      clearTimeout(noteDecrementTimer);
      noteDecrementTimer = null;
      state.noteCountDisplay = actualCount;
      return state.noteCountDisplay;
    }

    if (actualCount >= state.noteCountDisplay) {
      clearTimeout(noteDecrementTimer);
      noteDecrementTimer = null;
      state.noteCountDisplay = actualCount;
      return state.noteCountDisplay;
    }

    // 真实排队数减少时，按 165ms 节拍逐个递减，归零瞬间炸成粒子飞向最左侧光点
    if (!noteDecrementTimer) {
      const stepDown = () => {
        noteDecrementTimer = null;
        if (destroyed) return;
        const latestQueued = (Array.isArray(state.dashboard?.ownerNotes) ? state.dashboard.ownerNotes : []).filter(
          (n) => n.status === "queued"
        );
        const target = latestQueued.length;
        if (state.noteCountDisplay === null || state.noteCountDisplay <= target) {
          state.noteCountDisplay = target;
          return;
        }
        const nextVal = state.noteCountDisplay - 1;
        state.noteCountDisplay = nextVal;
        state.noteCountTickAt = performance.now();
        const hitZero = nextVal === 0 && target === 0;
        const particleTone = state.noteCountTone;
        if (hitZero) {
          // 先在旧 DOM 上锁定按钮与光点坐标发射粒子，再重绘归零态
          launchNoteParticlesToDot(particleTone);
        }
        renderBottom(true);
        if (nextVal > target) {
          noteDecrementTimer = setTimeout(stepDown, 260);
        }
      };
      noteDecrementTimer = setTimeout(stepDown, 220);
    }
    return state.noteCountDisplay;
  }

  function syncConnectorActiveState(triggerRender = true) {
    const prev = isConnectorActiveNow();
    const editor = findComposerEditor(document, cachedFound?.pill || null);
    const primaryName = effectiveConnectorName();
    const activeName = state.activeDraftConnectorName;
    const inDraft = Boolean(
      editor &&
        (hasConnectorMentionInEditor(editor, primaryName) ||
          (activeName && activeName !== primaryName && hasConnectorMentionInEditor(editor, activeName)))
    );
    state.connectorDraftActive = inDraft;
    if (editor && !inDraft) state.activeDraftConnectorName = "";
    if (inDraft && isHomeUrlPath(location.pathname || "/")) {
      state.pendingHomeActivatedAt = Date.now();
    }
    const next = isConnectorActiveNow();
    if (!prev && next && inDraft) {
      triggerActivateMorph();
    }
    if (triggerRender && next !== prev) {
      renderBottom();
    }
    return next;
  }

  function triggerDeactivateConnector() {
    const editor = findComposerEditor(document, cachedFound?.pill || null);
    const activeName = state.activeDraftConnectorName;
    const targetName =
      activeName && editor && hasConnectorMentionInEditor(editor, activeName)
        ? activeName
        : effectiveConnectorName();
    const curPath = location.pathname || "/";
    const res = deactivateGeminiConnector({
      doc: document,
      pillEl: cachedFound?.pill || findComposerPill(document)?.pill || null,
      targetName,
    });
    state.connectorDraftActive = false;
    state.activeDraftConnectorName = "";
    state.pendingHomeActivatedAt = 0;
    unmarkChatPathActivated(curPath);
    state.connectorPicker = null;
    showToast(
      res.removedFromEditor ? tr("overlay.toastDeactivatedRemoved", { name: targetName }) : tr("overlay.toastDeactivated", { name: targetName }),
      "info"
    );
    renderAll();
    return res;
  }

  async function triggerActivateConnector(overrideName = "") {
    if (state.activatingConnector) return { status: "busy" };
    const cleanOverride = sanitizeConnectorName(overrideName);
    const pillEl = cachedFound?.pill || findComposerPill(document)?.pill || null;
    const editor = findComposerEditor(document, pillEl);
    const activeName = state.activeDraftConnectorName;
    const reuseActiveName =
      !cleanOverride && activeName && editor && hasConnectorMentionInEditor(editor, activeName)
        ? activeName
        : "";
    const targetName = cleanOverride || reuseActiveName || effectiveConnectorName();
    state.activatingConnector = true;
    const activationPath = location.pathname;
    const activationCid = state.selectedConnectionId;
    state.connectorPicker = null;
    renderBottom();
    renderTop();
    try {
      const res = await activateGeminiConnector({
        doc: document,
        pillEl,
        targetName,
      });
      if (destroyed || location.pathname !== activationPath || state.selectedConnectionId !== activationCid) return res;
      if (res.status === "activated" || res.status === "already_active") {
        const wasActivated = isConnectorActiveNow();
        state.connectorDraftActive = true;
        state.activeDraftConnectorName = res.name || targetName;
        const curPath = location.pathname || "/";
        if (isHomeUrlPath(curPath)) {
          state.pendingHomeActivatedAt = Date.now();
        }
        if (!wasActivated || res.status === "activated") {
          triggerActivateMorph();
        }
        if (res.status === "already_active") {
          showToast(tr("overlay.toastAlreadyAttached", { name: res.name }), "ok");
        } else if (res.autoDetected) {
          showToast(tr("overlay.toastAutoDetected", { name: res.name }), "ok");
        } else {
          showToast(tr("overlay.toastActivated", { name: res.name }), "ok");
        }
      } else if (res.status === "needs_choice") {
        state.connectorPicker = {
          candidates: res.candidates || [],
          draft: effectiveConnectorName(),
          error: "",
        };
        showToast(tr("overlay.toastMultipleConns"), "info");
      } else if (res.status === "no_editor") {
        showToast(tr("overlay.toastNoEditor"), "error");
      } else if (res.status === "menu_timeout") {
        showToast(tr("overlay.toastNoMentionMenu"), "error");
      } else {
        state.connectorPicker = {
          candidates: [],
          draft: effectiveConnectorName(),
          error: tr("overlay.errConnNotInMenu", { name: targetName }),
        };
      }
      return res;
    } catch (err) {
      if (!destroyed) showToast(err?.message || tr("overlay.toastActivateFailed"), "error");
      return { status: "error", message: err?.message || "" };
    } finally {
      if (destroyed) return;
      state.activatingConnector = false;
      renderAll();
    }
  }

  function canAddWorkspace(dash = state.dashboard) {
    return Boolean(dash?.capabilities?.workspaceAdd) && typeof transport.addWorkspace === "function";
  }

  function canRemoveWorkspace(dash = state.dashboard) {
    return Boolean(dash?.capabilities?.workspaceRemove) && typeof transport.removeWorkspace === "function";
  }

  function openWorkspaceAddForm() {
    const dash = state.dashboard;
    if (!canAddWorkspace(dash)) return;
    state.drawerTab = "settings";
    state.projectMenuOpen = false;
    state.riskConfirm = null;
    state.removingProjectConfirmId = null;
    state.workspaceAddForm = {
      path: "",
      name: "",
      makeDefault: (dash?.projects?.length ?? 0) === 0,
      submitting: false,
      error: "",
    };
    renderAll();
  }

  async function submitWorkspaceAdd() {
    const form = state.workspaceAddForm;
    if (!form || form.submitting) return;
    if (typeof transport.addWorkspace !== "function") {
      form.error = tr("overlay.wsAddUnsupported");
      renderTop();
      return;
    }
    const rawPath = String(form.path ?? "").trim();
    const rawName = String(form.name ?? "").trim();
    const makeDefault = Boolean(form.makeDefault);
    if (!rawPath) {
      form.error = tr("overlay.wsPathRequired");
      renderTop();
      return;
    }
    form.submitting = true;
    form.error = "";
    renderTop();
    try {
      const added = await transport.addWorkspace(rawPath, rawName, makeDefault);
      if (destroyed) return;
      const nextId = typeof added?.id === "string" && added.id ? added.id : "";
      if (nextId) state.selectedProjectId = nextId;
      state.workspaceAddForm = null;
      state.projectMenuOpen = false;
      state.riskConfirm = null;
      await refreshAll(true, false);
      if (destroyed) return;
      if (nextId && state.dashboard?.projects?.some((p) => p.id === nextId)) {
        state.selectedProjectId = nextId;
        syncPolicySelection(true);
        renderAll();
      }
      showToast(
        added?.isDefault
          ? tr("overlay.wsReadyDefault", { name: nextId || rawPath })
          : tr("overlay.wsAddedSelected", { name: nextId || rawPath })
      );
    } catch (err) {
      if (destroyed) return;
      if (state.workspaceAddForm) {
        state.workspaceAddForm.submitting = false;
        state.workspaceAddForm.error = err?.message || tr("overlay.wsAddFailed");
        renderTop();
      }
    }
  }

  function clearTransientMcpActivity() {
    state.recentMcpCall = null;
    state.domMcpCalling = false;
    state.glowActiveSince = 0;
    state.lastGlowMeta = null;
    state.glowFade = null;
  }

  function detectBoundProjectConnectorRestriction(targetProjectId) {
    const dash = state.dashboard;
    if (!dash) return null;
    const connectors = Array.isArray(dash.connectors) ? dash.connectors : [];
    if (connectors.length === 0) return null;

    const connections = Array.isArray(dash.connections) ? dash.connections : [];
    const hasGeneralRemote = connections.some(
      (c) => c && c.id && c.id !== "local-cli" && !String(c.id).startsWith("remote-secret:")
    );

    const pillEl = cachedFound?.pill || findComposerPill(document)?.pill || null;
    const editor = findComposerEditor(document, pillEl);
    let boundConnector = null;

    // 1) 优先检查编辑器内当前已挂载或内存记录的 @连接器 名称
    const activeNames = [];
    if (state.activeDraftConnectorName) activeNames.push(state.activeDraftConnectorName);
    for (const c of connectors) {
      if (c?.name && editor && hasConnectorMentionInEditor(editor, c.name)) {
        activeNames.push(c.name);
      }
    }
    for (const rawName of activeNames) {
      const norm = normalizeConnectorName(rawName).toLowerCase();
      const matched = connectors.find(
        (c) => c?.name && normalizeConnectorName(c.name).toLowerCase() === norm
      );
      if (matched && matched.project) {
        boundConnector = matched;
        break;
      }
    }

    // 2) 检查当前 Gemini 对话历史中最近一次 @连接器 提及（从最新用户消息倒序查找）
    if (!boundConnector && document?.querySelectorAll) {
      const turns = [...document.querySelectorAll("user-query, [data-message-author-role='user']")];
      for (let i = turns.length - 1; i >= 0 && !boundConnector; i -= 1) {
        const txt = String(turns[i]?.textContent ?? "").toLowerCase();
        if (!txt) continue;
        for (const c of connectors) {
          const cname = String(c?.name ?? "").trim().toLowerCase();
          if (cname && txt.includes(cname)) {
            boundConnector = c;
            break;
          }
        }
      }
    }

    // 3) 回退检查最近一条有效远程工具活动（跳过 local-cli 与 policy.save；若最新为通用连接则停止，不穿透旧历史）
    if (!boundConnector) {
      const recentItems = [
        ...(Array.isArray(dash.activeCalls) ? dash.activeCalls : []),
        ...(Array.isArray(state.activities) ? state.activities : []),
      ];
      for (const item of recentItems) {
        const cid = String(item?.connectionId || "");
        if (!cid || cid === "local-cli") continue;
        if (item?.action === "policy.save") continue;
        if (cid.startsWith("remote-secret:")) {
          const proj = cid.slice("remote-secret:".length);
          if (proj) {
            boundConnector = connectors.find((c) => c.project === proj) || { project: proj, name: "" };
          }
        }
        break;
      }
    }

    // 4) 若系统没有可用通用远程连接且存在其他项目连接器，且目标切换与某绑定项目不同
    if (!boundConnector && !hasGeneralRemote) {
      const other = connectors.find((c) => c.project && c.project !== targetProjectId);
      if (other) boundConnector = other;
    }

    if (!boundConnector || !boundConnector.project || boundConnector.project === targetProjectId) {
      return null;
    }
    const targetConn = connectors.find((c) => c.project === targetProjectId);
    const targetConnectorName = targetConn ? sanitizeConnectorName(targetConn.name) : "";
    return {
      targetProjectId,
      boundProjectId: boundConnector.project,
      boundConnectorName: boundConnector.name || boundConnector.project,
      targetConnectorName,
    };
  }

  async function setDefaultWorkspaceFromOverlay(projectId) {
    const targetId = String(projectId ?? "").trim();
    if (!targetId || state.settingDefaultProjectId || typeof transport.setDefaultWorkspace !== "function") return;
    state.settingDefaultProjectId = targetId;
    renderTop();
    try {
      await transport.setDefaultWorkspace(targetId);
      if (destroyed) return;
      clearTransientMcpActivity();
      state.selectedProjectId = targetId;
      state.lastObservedDefaultProjectId = targetId;
      state.projectMenuOpen = false;
      state.riskConfirm = null;
      await refreshAll(true, false);
      if (destroyed) return;
      state.connectorBoundSwitchNotice = detectBoundProjectConnectorRestriction(targetId);
      renderAll();
      showToast(tr("overlay.wsDefaultUpdatedToast", { id: targetId }), "ok");
    } catch (err) {
      if (destroyed) return;
      showToast(err?.message || tr("overlay.wsDefaultFailed"), "error");
    } finally {
      if (!destroyed) {
        state.settingDefaultProjectId = null;
        renderTop();
      }
    }
  }

  async function confirmRemoveWorkspace(projectId) {
    const targetId = String(projectId ?? "").trim();
    if (!targetId || state.removingProjectId || !canRemoveWorkspace(state.dashboard)) return;
    state.removingProjectId = targetId;
    renderTop();
    try {
      const res = await transport.removeWorkspace(targetId);
      if (destroyed) return;
      state.removingProjectConfirmId = null;
      state.removingProjectId = null;
      state.projectMenuOpen = false;
      state.riskConfirm = null;
      if (state.selectedProjectId === targetId) {
        const nextDefault = typeof res?.defaultProjectId === "string" && res.defaultProjectId ? res.defaultProjectId : "";
        state.selectedProjectId = nextDefault;
      }
      await refreshAll(true, false);
      if (destroyed) return;
      const remaining = state.dashboard?.projects ?? [];
      if (!remaining.some((p) => p.id === state.selectedProjectId)) {
        state.selectedProjectId = remaining.find((p) => p.isDefault)?.id || remaining[0]?.id || "";
      }
      syncPolicySelection(true);
      renderAll();
      showToast(tr("overlay.wsRemoved", { id: targetId }));
    } catch (err) {
      if (destroyed) return;
      state.removingProjectId = null;
      renderTop();
      showToast(err?.message || tr("overlay.wsRemoveFailed"), "error");
    }
  }

  let observedPill = null;
  let lastPathname = location.pathname || "/";
  let lastStableRect = null;
  let hasInitialAnchor = false;
  let bottomBaseStyled = false;
  let trackRaf = 0;
  let trackUntil = 0;
  let routeWatchTimer = null;

  // 节点与样式缓存：避免动画期间每帧全页 querySelectorAll 与 getComputedStyle 导致主线程掉帧
  let cachedFound = null;
  let cachedBaseZ = 992;
  let lastDomScanAt = 0;
  let lastMetaScanAt = 0;
  let lastSilentSig = "";

  const pillResizeObserver =
    typeof ResizeObserver === "function"
      ? new ResizeObserver(() => {
          syncAnchors(false);
        })
      : null;

  // 清理旧版本在首页「对话 / 任务」旁挂载的独立 Bridge 按钮，保持首页原有居中对称排版
  for (const staleBtn of document.querySelectorAll("[data-gc-bridge-mode-btn]")) {
    staleBtn.remove();
  }

  function hasUrgentIslandActivityNow() {
    const mcpSignal = getActiveMcpSignal();
    const active = activeApprovals();
    return Boolean(
      (mcpSignal.active && !mcpSignal.passiveGlow) ||
        active.length > 0 ||
        state.detectedConsentCards.length > 0 ||
        state.drawerTab ||
        state.connectorPicker
    );
  }

  function positionIsland(left, width, zIndex) {
    if (!bottomBaseStyled) {
      bottomHost.style.cssText =
        "position:fixed;left:0;top:0;margin:0;box-sizing:border-box;transform-origin:50% 50%;will-change:transform,width;";
      bottomBaseStyled = true;
    }
    const shrinking = Boolean(lastStableRect && width < lastStableRect.width - 4);
    const nextTransition = hasInitialAnchor
      ? shrinking
        ? "transform 320ms cubic-bezier(0.22,1,0.36,1), width 320ms cubic-bezier(0.22,1,0.36,1), opacity 180ms ease"
        : "transform 360ms cubic-bezier(0.32,1.24,0.62,1), width 360ms cubic-bezier(0.32,1.24,0.62,1), opacity 180ms ease"
      : "none";
    const nextTransform = `translate3d(${left}px,14px,0)`;
    const nextWidth = `${width}px`;
    const nextZ = String(zIndex);
    if (bottomHost.style.transition !== nextTransition) bottomHost.style.transition = nextTransition;
    if (bottomHost.style.transform !== nextTransform) bottomHost.style.transform = nextTransform;
    if (bottomHost.style.width !== nextWidth) bottomHost.style.width = nextWidth;
    if (bottomHost.style.zIndex !== nextZ) bottomHost.style.zIndex = nextZ;
    if (bottomHost.style.opacity !== "1") bottomHost.style.opacity = "1";
    if (bottomHost.style.pointerEvents !== "auto") bottomHost.style.pointerEvents = "auto";
  }

  function measureIslandWidth(maxWidth, forceCompact = false) {
    const bar = bottomRoot.querySelector(".gc-bar");
    const domCompact = bar?.getAttribute("data-island-compact") === "true";
    const isCompact = forceCompact || domCompact;
    const brandEl = bar?.querySelector(".gc-brand-pill");
    const extraEl = bar?.querySelector(".gc-island-extra");
    let natural = isCompact ? 142 : 344;
    if (brandEl && extraEl) {
      // 顶部灵动岛统一单结构：严格按品牌宽与右侧抽屉宽精准计算，紧凑态左右 14px+1px 完全对称
      const bw = brandEl.scrollWidth || brandEl.getBoundingClientRect().width;
      const ew = extraEl.scrollWidth || extraEl.getBoundingClientRect().width;
      if (bw > 20) {
        if (isCompact) {
          natural = Math.ceil(bw + 30);
        } else {
          natural = ew > 4 ? Math.ceil(bw + ew + 28) : Math.ceil(bw + 30);
        }
      }
    } else {
      const leftEl = bar?.querySelector(".gc-bar-left");
      const rightEl = bar?.querySelector(".gc-bar-right");
      if (leftEl) {
        const lw = leftEl.scrollWidth || leftEl.getBoundingClientRect().width;
        const rw = rightEl ? rightEl.scrollWidth || rightEl.getBoundingClientRect().width : 0;
        if (lw > 20) {
          natural = rw > 8 ? Math.ceil(lw + rw + 48) : Math.ceil(lw + 32);
        }
      }
    }
    const minW = isCompact ? Math.min(126, maxWidth) : Math.min(200, maxWidth);
    return Math.round(Math.min(Math.max(natural, minW), maxWidth));
  }

  function syncAnchors(forceRescan = false) {
    const now = performance.now();
    const curPath = location.pathname || "/";
    const pathChanged = curPath !== lastPathname;
    if (pathChanged) {
      const prevPath = lastPathname;
      lastPathname = curPath;
      forceRescan = true;
      // 上一个会话的光晕不能在新会话里继续渐隐。
      state.glowActiveSince = 0;
      state.lastGlowMeta = null;
      state.glowFade = null;
      clearTimeout(glowFadeTimer);
      glowFadeTimer = null;
      state.domMcpCalling = false;
      ensureRunningPoll();
      // 首页激活工具后发出首条消息跳进具体对话时，自动将该会话记为已激活
      if (
        isHomeUrlPath(prevPath) &&
        !isHomeUrlPath(curPath) &&
        state.pendingHomeActivatedAt > 0 &&
        Date.now() - state.pendingHomeActivatedAt < 10 * 60 * 1000
      ) {
        markChatPathActivated(curPath);
        state.pendingHomeActivatedAt = 0;
      } else if (isHomeUrlPath(curPath)) {
        state.pendingHomeActivatedAt = 0;
      }
      syncConnectorActiveState(false);
      renderBottom(true);
      if (state.drawerTab) renderTop();
    }

    // 低频同步主题与弹窗层 z-index（至多 1.5 秒查一次，绝不在 rAF 中反复调 getComputedStyle）
    if (forceRescan || now - lastMetaScanAt > 1500) {
      lastMetaScanAt = now;
      if (transport.mode === "extension") {
        const detected = detectPageTheme(document);
        if (detected && detected !== state.theme) {
          setTheme(detected);
        }
      }
      cachedBaseZ = computeSafeZIndex(document);
    }

    // 优先复用已缓存的输入胶囊节点；路由切换或节点卸载时立刻重扫
    const pillStale = !cachedFound?.pill || !cachedFound.pill.isConnected;
    const needDomScan = pathChanged || !lastDomScanAt || (pillStale && now - lastDomScanAt > 150) ||
      (forceRescan && now - lastDomScanAt > 350);
    if (needDomScan) {
      lastDomScanAt = now;
      cachedFound = findComposerPill(document);
    }
    const found = cachedFound;

    // 1) 本地预览页：保持原有流内插入
    if (found?.explicit && found.pill.parentElement) {
      bottomBaseStyled = false;
      const composer = found.pill;
      if (topHost.parentElement !== composer.parentElement || topHost.nextSibling !== composer) {
        topHost.style.cssText = "width:100%;margin:0 auto 10px;position:relative;z-index:20;";
        composer.parentElement.insertBefore(topHost, composer);
      }
      if (bottomHost.parentElement !== composer.parentElement || composer.nextSibling !== bottomHost) {
        bottomHost.style.cssText = "width:100%;margin:8px auto 0;position:relative;z-index:20;";
        composer.parentElement.insertBefore(bottomHost, composer.nextSibling);
      }
      topRoot.style.removeProperty("--gc-top-max-h");
      return;
    }

    // The composer is only a horizontal alignment hint. Chat, list, startup
    // and in-page navigation all share the same top anchor and drawer.
    if (topHost.parentElement !== document.body) document.body.append(topHost);
    if (bottomHost.parentElement !== document.body) document.body.append(bottomHost);
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    let rect = found?.pill?.getBoundingClientRect();
    if (rect && !isVisibleRect(rect, 120, 24)) {
      cachedFound = findComposerPill(document);
      rect = cachedFound?.pill?.getBoundingClientRect();
    }
    const pill = cachedFound?.pill ?? null;
    if (pillResizeObserver && observedPill !== pill) {
      if (observedPill) pillResizeObserver.unobserve(observedPill);
      if (pill) pillResizeObserver.observe(pill);
      observedPill = pill;
    }
    const visible = rect && isVisibleRect(rect, 120, 24);
    const centerX = visible ? rect.left + rect.width / 2 : estimateMainCenterX(document, vw);
    const maxWidth = Math.max(1, vw - 28);
    const centered = width => Math.round(Math.max(12, Math.min(centerX - width / 2, vw - width - 12)));
    const drawerWidth = Math.round(Math.min(visible ? Math.max(520, rect.width) : 680, maxWidth));
    const drawerCss = `position:fixed;left:${centered(drawerWidth)}px;top:60px;width:${drawerWidth}px;` +
      `z-index:${cachedBaseZ + 4};margin:0;box-sizing:border-box;pointer-events:none;`;
    if (topHost.style.cssText !== drawerCss) topHost.style.cssText = drawerCss;
    const maxDrawerH = `${Math.max(120, Math.min(480, Math.floor(vh - 82)))}px`;
    if (topRoot.style.getPropertyValue("--gc-top-max-h") !== maxDrawerH) {
      topRoot.style.setProperty("--gc-top-max-h", maxDrawerH);
    }
    const width = measureIslandWidth(drawerWidth, !state.islandExpanded && !hasUrgentIslandActivityNow());
    const left = centered(width);
    positionIsland(left, width, cachedBaseZ);
    lastStableRect = { left, top: 14, width };
    hasInitialAnchor = true;
  }

  function scheduleTrack(durationMs = 320, rescanFirst = false) {
    if (destroyed || document.hidden) return;
    if (rescanFirst) syncAnchors(true);
    const endAt = performance.now() + durationMs;
    if (endAt > trackUntil) trackUntil = endAt;
    if (trackRaf) return;
    const tick = () => {
      if (destroyed || document.hidden) {
        trackRaf = 0;
        return;
      }
      syncAnchors(false);
      if (performance.now() < trackUntil) {
        trackRaf = requestAnimationFrame(tick);
      } else {
        trackRaf = 0;
      }
    };
    trackRaf = requestAnimationFrame(tick);
  }

  function getRemoteConnections(dash) {
    if (!dash) return [];
    const id = state.selectedProjectId;
    const choices = workspaceConnections(dash, id);
    if (pendingProjectConnector(dash, id, choices)) return [];
    return choices;
  }

  function needsRemotePairing(dash) {
    if (!dash || dash.enforcement !== "active") return false;
    const remoteConns = getRemoteConnections(dash);
    if (remoteConns.length > 0) return false;
    const authMode = dash.authMode ?? dash.service?.authMode;
    const remoteEnabled = dash.remoteEnabled ?? dash.service?.remoteEnabled;
    if (remoteEnabled !== undefined || authMode !== undefined) {
      return Boolean(remoteEnabled) && authMode === "oauth";
    }
    return (dash.connections?.length ?? 0) === 0;
  }

  function syncPolicySelection(forceReset = false) {
    const dash = state.dashboard;
    if (!dash) return;
    const nextDefaultId = dash.projects.find((p) => p.isDefault)?.id ?? "";
    if (
      state.lastObservedDefaultProjectId &&
      nextDefaultId &&
      nextDefaultId !== state.lastObservedDefaultProjectId
    ) {
      state.selectedProjectId = nextDefaultId;
      clearTransientMcpActivity();
      state.connectorBoundSwitchNotice = detectBoundProjectConnectorRestriction(nextDefaultId);
    } else if (
      state.connectorBoundSwitchNotice &&
      nextDefaultId &&
      nextDefaultId === state.connectorBoundSwitchNotice.boundProjectId
    ) {
      state.connectorBoundSwitchNotice = null;
    }
    state.lastObservedDefaultProjectId = nextDefaultId;

    const project = dash.projects.find(p => p.id === state.selectedProjectId) ??
      dash.projects.find(p => p.isDefault) ?? dash.projects[0];
    state.selectedProjectId = project?.id ?? "";
    const choices = project ? getRemoteConnections(dash) : [];
    const sameProject = state.policyProjectId === state.selectedProjectId;
    const explicit = sameProject && choices.find(c => c.id === state.remoteOverride);
    if (!explicit) state.remoteOverride = "";
    const identity = (explicit || choices[0])?.id ??
      (project && dash.enforcement !== "active" ? "preview" : "");
    if (!sameProject || identity !== state.selectedConnectionId) {
      ++state.selectionEpoch;
      state.riskConfirm = null;
      state.policySaveState = "idle";
      state.policySaveMessage = "";
      state.policySaveCode = null;
      forceReset = true;
    }
    state.selectedConnectionId = identity;
    state.policyProjectId = state.selectedProjectId;
    applyProjectConnectorName();
    syncConsentScope();
    if (!project || !identity) {
      state.policyDraft = null;
      state.policyBaseline = null;
      state.policyRevision = 0;
      state.policyDirty = false;
      return;
    }
    const installedPlugins = Array.isArray(dash.plugins) ? dash.plugins : [];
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
    if (forceReset || !state.policyDirty || !state.policyDraft) {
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

  function activeApprovals() {
    return state.approvals.filter((a) => a.status === "pending" || a.status === "running");
  }

  async function submitDecision(item, decision) {
    if (!item || state.decidingIds.has(item.id)) return;
    state.allowMenuItemId = null;
    state.decidingIds.add(item.id);
    renderTop();
    try {
      const updated = await transport.decideApproval(item.id, decision);
      const idx = state.approvals.findIndex((x) => x.id === item.id);
      if (idx >= 0 && updated) state.approvals[idx] = updated;

      await refreshAll(decision === "allow_all" || decision === "allow_similar", true);
      ensureRunningPoll();
    } catch (error) {
      if (error?.code === "already_decided" || error?.code === "revision_conflict") {
        showToast(error?.message || tr("overlay.errStateUpdated"), "error");
        await refreshAll(false, true);
      } else {
        showToast(error?.message || tr("overlay.errOpFailed"), "error");
      }
    } finally {
      state.decidingIds.delete(item.id);
      renderAll();
    }
  }

  async function submitStopCall(callId) {
    if (!callId || state.stoppingCallIds.has(callId) || typeof transport.stopCall !== "function") return;
    state.stoppingCallIds.add(callId);
    renderAll();
    try {
      await transport.stopCall(callId);
      showToast(tr("overlay.toastCmdStopped"));
      await refreshAll(false, true);
    } catch (error) {
      if (error?.code === "not_found" || error?.code === "already_finished") {
        await refreshAll(false, true);
      } else {
        showToast(error?.message || tr("overlay.errStopCmdFailed"), "error");
      }
    } finally {
      state.stoppingCallIds.delete(callId);
      renderAll();
    }
  }

  async function submitEnqueueNote() {
    const text = (state.noteDraft ?? "").trim();
    if (!text || state.noteSubmitting || typeof transport.enqueueNote !== "function") return;
    state.noteSubmitting = true;
    renderTop();
    try {
      const targetCid = state.noteCid || "*";
      await transport.enqueueNote(text, state.noteMode, targetCid);
      state.noteDraft = "";
      showToast(
        state.noteMode === "steer"
          ? tr("overlay.toastSteerSent")
          : tr("overlay.toastNoteGlobalQueued"),
        "ok"
      );
      await refreshAll(false, true);
    } catch (error) {
      showToast(error?.message || tr("overlay.errSendNoteFailed"), "error");
    } finally {
      state.noteSubmitting = false;
      renderAll();
    }
  }

  async function submitCancelNote(noteId) {
    if (!noteId || state.cancellingNoteIds.has(noteId) || typeof transport.cancelNote !== "function") return;
    state.cancellingNoteIds.add(noteId);
    renderTop();
    try {
      const res = await transport.cancelNote(noteId);
      showToast(res?.note ? tr("overlay.toastNoteCancelled") : tr("overlay.toastNoteAlreadyDone"));
      await refreshAll(false, true);
    } catch (error) {
      showToast(error?.message || tr("overlay.errCancelNoteFailed"), "error");
    } finally {
      state.cancellingNoteIds.delete(noteId);
      renderAll();
    }
  }

  async function savePolicyObject(policyObj, preset = false) {
    const { selectedProjectId: project, selectedConnectionId: identity, selectionEpoch: epoch } = state;
    if (!project || !identity || policyObj?.connectionId !== identity ||
        state.policyProjectId !== project || state.policySaveState === "saving" ||
        !getRemoteConnections(state.dashboard).some(c => c.id === identity)) return false;
    const stillSelected = () => !destroyed && epoch === state.selectionEpoch &&
      project === state.selectedProjectId && identity === state.selectedConnectionId;
    state.policySaveState = "saving";
    state.policySaveMessage = "";
    state.policySaveCode = null;
    renderAll();
    try {
      const saved = await transport.saveProjectPolicy(project, policyObj, state.policyRevision);
      if (!stillSelected()) return false;
      if ((saved?.projectId && saved.projectId !== project) ||
          (saved?.policy?.connectionId && saved.policy.connectionId !== identity)) {
        throw new Error(tr("overlay.errPolicyConflict"));
      }
      state.policyRevision = saved?.revision ?? state.policyRevision + 1;
      state.policyBaseline = JSON.stringify(saved?.policy ?? policyObj);
      state.policyDraft = JSON.parse(state.policyBaseline);
      state.policyDirty = false;
      state.policySaveState = "saved";
      await refreshAll(true, true);
      if (!stillSelected()) return false;
      state.policySaveState = "saved";
      return true;
    } catch (error) {
      if (!stillSelected()) return false;
      if (preset) {
        state.policyDraft = JSON.parse(state.policyBaseline);
        state.policyDirty = false;
      }
      state.policySaveState = "error";
      state.policySaveCode = error?.code ?? null;
      state.policySaveMessage =
        error?.code === "revision_conflict"
          ? tr("overlay.errPolicyConflict")
          : tr("overlay.errSaveFailed", { msg: error?.message || tr("overlay.errUnknown") });
      showToast(state.policySaveMessage, "error");
      return false;
    } finally {
      renderAll();
    }
  }

  async function applyApproveMode() {
    const dash = state.dashboard;
    if (!dash || !state.selectedProjectId) return;
    const project = dash.projects.find((p) => p.id === state.selectedProjectId);
    const installedPlugins = Array.isArray(dash.plugins) ? dash.plugins : [];
    const withCommand = supportsCommandPolicy(dash, state.policyDraft);
    const nextPolicy = buildPresetPolicy("approve", state.selectedConnectionId, project, installedPlugins, withCommand);
    state.policyDraft = nextPolicy;
    state.policyDirty = JSON.stringify(nextPolicy) !== state.policyBaseline;
    if (dash.enforcement !== "active") {
      setSkipWebConsent(false);
      renderAll();
      return;
    }
    const ok = await savePolicyObject(nextPolicy, true);
    if (ok) {
      setSkipWebConsent(false);
      renderAll();
    }
  }

  async function executeRiskConfirm() {
    const req = state.riskConfirm;
    if (!req || !req.checked) return;
    state.riskConfirm = null;

    if (req.kind === "skip_web") {
      setSkipWebConsent(true);
      renderAll();
      return;
    }

    if (req.kind === "auto_all") {
      const dash = state.dashboard;
      if (!dash || !state.selectedProjectId) return;
      const project = dash.projects.find((p) => p.id === state.selectedProjectId);
      const installedPlugins = Array.isArray(dash.plugins) ? dash.plugins : [];
      const withCommand = supportsCommandPolicy(dash, state.policyDraft);
      const nextPolicy = buildPresetPolicy("auto", state.selectedConnectionId, project, installedPlugins, withCommand);
      state.policyDraft = nextPolicy;
      state.policyDirty = JSON.stringify(nextPolicy) !== state.policyBaseline;
      if (dash.enforcement !== "active") {
        // 预览态同步开启自动跳过网页自带小卡片
        setSkipWebConsent(true);
        renderAll();
        return;
      }
      const ok = await savePolicyObject(nextPolicy, true);
      if (ok) {
        // 完全放开保存成功后同步开启自动跳过网页自带小卡片
        setSkipWebConsent(true);
        renderAll();
      }
    }
  }

  function renderDiffBlock(diffText) {
    const pre = el("pre", { class: "gc-diff-pre", tabindex: "0" });
    for (const line of diffText.split("\n")) {
      let kind = "ctx";
      if (line.startsWith("@@")) kind = "hunk";
      else if (line.startsWith("+") && !line.startsWith("+++")) kind = "add";
      else if (line.startsWith("-") && !line.startsWith("---")) kind = "del";
      pre.append(el("span", { class: "gc-diff-line", "data-kind": kind, text: line }));
    }
    return el("div", { class: "gc-diff-box" }, [pre]);
  }

  function renderApprovalCard() {
    const queue = activeApprovals();
    if (queue.length === 0 || state.cardMinimized) {
      state.lastAnimatedApprovalId = null;
      return null;
    }
    if (state.approvalIndex >= queue.length) state.approvalIndex = 0;
    const item = queue[state.approvalIndex];
    const busy = state.decidingIds.has(item.id);
    const highRisk = isHighRiskItem(item);
    const actionTitle = formatAction(item.action, item.actionLabel);
    const shouldAnimateEnter = state.lastAnimatedApprovalId !== item.id;
    state.lastAnimatedApprovalId = item.id;

    // 墙钟同步负 animation-delay，确保定时刷新重绘时钴蓝旋转光晕丝滑连续不跳帧
    const durMs = item.status === "running" ? 3400 : 5600;
    const delayStr = `-${((performance.now() % durMs) / 1000).toFixed(3)}s`;
    const haloOrbit = el("div", { class: "gc-approval-orbit" });
    haloOrbit.style.animationDelay = delayStr;
    const ringOrbit = el("div", { class: "gc-approval-orbit" });
    ringOrbit.style.animationDelay = delayStr;

    const inner = el("div", { class: "gc-approval-body" });
    const card = el(
      "section",
      {
        class: "gc-approval",
        "data-risk": highRisk ? "high" : "normal",
        "data-status": item.status,
        "data-animate": String(shouldAnimateEnter),
        role: "region",
        "aria-label": tr("overlay.approvalAria", { title: actionTitle }),
      },
      [
        el("div", { class: "gc-approval-halo", "aria-hidden": "true" }, [haloOrbit]),
        el("div", { class: "gc-approval-ring", "aria-hidden": "true" }, [ringOrbit]),
        inner,
      ]
    );

    const headRight = el("div", { class: "gc-apr-right" });
    const remainSec = Math.ceil((Date.parse(item.expiresAt) - Date.now()) / 1000);
    if (item.status === "pending" && Number.isFinite(remainSec) && remainSec <= 60) {
      headRight.append(
        el("span", {
          class: "gc-chip",
          "data-tone": "warn",
          "data-countdown-for": item.id,
          "data-expires-at": item.expiresAt,
          text: formatRemaining(item.expiresAt),
        })
      );
    }

    if (queue.length > 1) {
      const prevBtn = el("button", { type: "button", class: "gc-mini-btn", title: tr("overlay.prevItem"), "aria-label": tr("overlay.prevItem") }, [
        svgIcon("chevLeft", 13),
      ]);
      prevBtn.addEventListener("click", () => {
        state.approvalIndex = (state.approvalIndex - 1 + queue.length) % queue.length;
        renderTop();
      });
      const nextBtn = el("button", { type: "button", class: "gc-mini-btn", title: tr("overlay.nextItem"), "aria-label": tr("overlay.nextItem") }, [
        svgIcon("chevRight", 13),
      ]);
      nextBtn.addEventListener("click", () => {
        state.approvalIndex = (state.approvalIndex + 1) % queue.length;
        renderTop();
      });
      headRight.append(
        el("div", { class: "gc-pager" }, [
          prevBtn,
          el("span", { class: "gc-pager-num", text: `${state.approvalIndex + 1}/${queue.length}` }),
          nextBtn,
        ])
      );
    }

    const collapseBtn = el("button", { type: "button", class: "gc-mini-btn", title: tr("overlay.collapse"), "aria-label": tr("overlay.collapse") }, [
      svgIcon("minus", 14),
    ]);
    collapseBtn.addEventListener("click", () => {
      state.cardMinimized = true;
      renderAll();
    });
    headRight.append(collapseBtn);

    const isRunning = item.status === "running";
    inner.append(
      el("div", { class: "gc-apr-head" }, [
        el("div", { class: "gc-apr-title-wrap" }, [
          el("span", { class: "gc-icon-badge", "data-tone": highRisk ? "danger" : "cobalt" }, [
            svgIcon(actionIconName(item.action), 13),
          ]),
          el("h3", {
            class: "gc-apr-title",
            text: isRunning ? tr("overlay.approvalRunning", { title: actionTitle }) : tr("overlay.approvalAsk", { title: actionTitle }),
          }),
        ]),
        headRight,
      ])
    );

    const cmdBox = el("div", { class: "gc-cmd-box" });
    if (typeof item.command === "string" && item.command.trim()) {
      cmdBox.append(
        el("div", { class: "gc-cmd-code" }, [
          el("span", { class: "gc-cmd-prompt", text: "$", "aria-hidden": "true" }),
          el("span", { text: item.command }),
        ])
      );
      if (item.cwd) {
        cmdBox.append(el("div", { class: "gc-cmd-cwd", text: tr("overlay.cmdCwd", { cwd: item.cwd }) }));
      }
    } else {
      const targetLine = Array.isArray(item.targets) && item.targets.length > 0 ? item.targets.join("  ·  ") : item.action;
      cmdBox.append(el("div", { class: "gc-cmd-path", text: targetLine }));
    }
    if (item.impact) cmdBox.append(el("p", { class: "gc-cmd-impact", text: item.impact }));
    inner.append(cmdBox);

    const diffOpen = Boolean(item.diff) && state.diffExpandedIds.has(item.id);
    if (diffOpen) inner.append(renderDiffBlock(item.diff));

    const leftFoot = el("div", { class: "gc-apr-left" });
    if (item.diff) {
      const stat = summarizeDiff(item.diff);
      const chev = svgIcon("chevRight", 12, "gc-chev");
      chev.setAttribute("data-open", String(diffOpen));
      const diffBtn = el(
        "button",
        {
          type: "button",
          class: "gc-link-btn",
          "aria-expanded": String(diffOpen),
        },
        [
          el("span", { text: diffOpen ? tr("overlay.hideDiff") : tr("overlay.viewDiff", { add: stat.add, del: stat.del }) }),
          chev,
        ]
      );
      diffBtn.addEventListener("click", () => {
        if (diffOpen) state.diffExpandedIds.delete(item.id);
        else state.diffExpandedIds.add(item.id);
        renderTop();
      });
      leftFoot.append(diffBtn);
    }

    if (isRunning) {
      const stoppableActive = (state.dashboard?.activeCalls ?? []).find((c) => c?.stoppable && c.approvalId === item.id);
      const runningControls = [
        el("div", { class: "gc-running-inline", role: "status", "aria-live": "polite" }, [
          el("span", { class: "gc-spinner", "aria-hidden": "true" }),
          el("span", { text: tr("overlay.runningBadge") }),
        ]),
      ];
      if (stoppableActive && typeof transport.stopCall === "function") {
        const stopping = state.stoppingCallIds.has(stoppableActive.id);
        const stopBtn = el(
          "button",
          {
            type: "button",
            class: "gc-btn-danger",
            disabled: stopping,
            title: tr("overlay.stopCmdTitle"),
            text: stopping ? tr("overlay.stopping") : tr("overlay.stop"),
          }
        );
        stopBtn.addEventListener("click", () => submitStopCall(stoppableActive.id));
        runningControls.push(stopBtn);
      }
      inner.append(
        el("div", { class: "gc-apr-foot" }, [
          leftFoot,
          el("div", { class: "gc-apr-actions" }, runningControls),
        ])
      );
      return card;
    }

    const allowOnceBtn = el("button", {
      type: "button",
      class: "gc-btn-primary",
      disabled: busy,
      text: busy ? tr("overlay.processing") : tr("overlay.allowOnce"),
    });
    allowOnceBtn.addEventListener("click", () => submitDecision(item, "allow_once"));

    const rawAllowOpts = Array.isArray(item.allowOptions)
      ? item.allowOptions.filter((o) => o && typeof o.decision === "string" && typeof o.label === "string")
      : [];

    let allowMultiControl;
    if (rawAllowOpts.length >= 2) {
      const savedChoice = state.allowChoiceById.get(item.id);
      const selectedOpt = rawAllowOpts.find((o) => o.decision === savedChoice) || rawAllowOpts[0];
      const menuOpen = state.allowMenuItemId === item.id;

      const splitMain = el("button", {
        type: "button",
        class: "gc-split-main",
        disabled: busy,
        title: selectedOpt.hint || selectedOpt.label,
        "data-decision": selectedOpt.decision,
        text: selectedOpt.label,
      });
      splitMain.addEventListener("click", () => submitDecision(item, selectedOpt.decision));

      const splitCaret = el(
        "button",
        {
          type: "button",
          class: "gc-split-caret",
          disabled: busy,
          title: tr("overlay.allowScopeTitle"),
          "aria-label": tr("overlay.allowScopeAria"),
          "aria-haspopup": "menu",
          "aria-expanded": String(menuOpen),
        },
        [svgIcon("chevRight", 11)]
      );
      splitCaret.addEventListener("click", (ev) => {
        ev.stopPropagation();
        state.allowMenuItemId = menuOpen ? null : item.id;
        renderTop();
      });

      const splitWrap = el("div", { class: "gc-split-wrap" }, [
        el("div", { class: "gc-split-btn" }, [splitMain, splitCaret]),
      ]);

      if (menuOpen) {
        const menu = el("div", { class: "gc-split-menu", role: "menu", "aria-label": tr("overlay.allowScopeMenuAria") });
        for (const opt of rawAllowOpts) {
          const picked = opt.decision === selectedOpt.decision;
          const optBtn = el(
            "button",
            {
              type: "button",
              class: "gc-split-opt",
              role: "menuitemradio",
              "aria-checked": String(picked),
              "data-decision": opt.decision,
            },
            [
              el("span", { class: "gc-split-opt-body" }, [
                el("span", { class: "gc-split-opt-title", text: opt.label }),
                opt.hint ? el("span", { class: "gc-split-opt-hint", text: opt.hint }) : null,
              ]),
              picked ? el("span", { class: "gc-split-check", text: "✓", "aria-hidden": "true" }) : null,
            ]
          );
          optBtn.addEventListener("click", (ev) => {
            ev.stopPropagation();
            state.allowChoiceById.set(item.id, opt.decision);
            state.allowMenuItemId = null;
            renderTop();
          });
          menu.append(optBtn);
        }
        splitWrap.append(menu);
      }
      allowMultiControl = splitWrap;
    } else if (rawAllowOpts.length === 1) {
      const onlyOpt = rawAllowOpts[0];
      allowMultiControl = el("button", {
        type: "button",
        class: "gc-btn-tonal",
        disabled: busy,
        title: onlyOpt.hint || onlyOpt.label,
        text: onlyOpt.label,
      });
      allowMultiControl.addEventListener("click", () => submitDecision(item, onlyOpt.decision));
    }

    const denyBtn = el("button", {
      type: "button",
      class: "gc-btn-danger",
      disabled: busy,
      text: tr("overlay.deny"),
    });
    denyBtn.addEventListener("click", () => submitDecision(item, "deny"));

    inner.append(
      el("div", { class: "gc-apr-foot" }, [
        leftFoot,
        el("div", { class: "gc-apr-actions" }, [allowOnceBtn, allowMultiControl, denyBtn]),
      ])
    );

    return card;
  }

  function renderTri(value, disabled, onPick) {
    const grp = el("div", { class: "gc-tri", role: "radiogroup" });
    for (const o of TRI_OPTIONS) {
      const b = el("button", {
        type: "button",
        class: "gc-tri-btn",
        role: "radio",
        "aria-checked": String(value === o.value),
        "data-v": o.value,
        disabled,
        text: tr(o.labelKey),
      });
      b.addEventListener("click", () => {
        if (!disabled && value !== o.value) onPick(o.value);
      });
      grp.append(b);
    }
    return grp;
  }

  function buildSkipWebPolicyBlocks() {
    const tipBlock = el("div", { class: "gc-risk-tip" }, [
      el("strong", { text: tr("overlay.officialAuthTitle") }),
      el("p", {
        text: tr("overlay.officialAuthBody"),
      }),
    ]);

    const policyLink = (item) =>
      el("a", {
        href: item.href,
        target: "_blank",
        rel: "noopener noreferrer",
        text: tr(item.labelKey),
      });

    const warnBlock = el("div", { class: "gc-risk-warning" }, [
      el("strong", { text: tr("overlay.platformRiskTitle") }),
      el("p", {}, [
        tr("overlay.platformRiskBefore"),
        policyLink(POLICY_LINKS[0]),
        tr("overlay.platformRiskOr"),
        policyLink(POLICY_LINKS[1]),
        tr("overlay.platformRiskAfter"),
      ]),
    ]);

    return [tipBlock, warnBlock];
  }

  function renderRiskConfirmBox() {
    const req = state.riskConfirm;
    const isLocalAll = req.kind === "auto_all";
    const box = el("div", { class: "gc-risk-confirm", role: "alertdialog", "aria-label": tr("overlay.riskConfirmAria") });
    box.append(
      el("div", { class: "gc-risk-head" }, [
        el("span", { class: "gc-icon-badge", "data-tone": "danger" }, [svgIcon("alert", 14)]),
        el("h4", {
          class: "gc-risk-title",
          text: isLocalAll ? tr("overlay.riskTitleAutoAll") : tr("overlay.riskTitleSkipWeb"),
        }),
      ]),
      el("p", {
        class: "gc-risk-msg",
        text: isLocalAll ? tr("overlay.riskPromptLocal") : tr("overlay.riskPromptCloud"),
      }),
      ...buildSkipWebPolicyBlocks()
    );

    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.checked = Boolean(req.checked);

    const checkLabel = el(
      "label",
      { class: "gc-risk-check", "data-checked": String(Boolean(req.checked)) },
      [checkbox, el("span", { text: tr("overlay.riskCheckText") })]
    );

    const cancelBtn = el("button", { type: "button", class: "gc-btn-ghost", text: tr("overlay.cancel") });
    cancelBtn.addEventListener("click", () => {
      state.riskConfirm = null;
      renderTop();
    });

    const confirmBtn = el("button", {
      type: "button",
      class: "gc-btn-danger-solid",
      disabled: !req.checked,
      text: tr("overlay.confirm"),
    });
    confirmBtn.addEventListener("click", () => executeRiskConfirm());

    checkbox.addEventListener("change", () => {
      req.checked = checkbox.checked;
      checkLabel.setAttribute("data-checked", String(req.checked));
      confirmBtn.disabled = !req.checked;
    });

    box.append(checkLabel, el("div", { class: "gc-risk-foot" }, [cancelBtn, confirmBtn]));
    return box;
  }

  function renderWorkspaceAddBox() {
    const formState = state.workspaceAddForm;
    const win = isWindowsPlatform();
    const form = el("form", {
      class: "gc-ws-box",
      role: "dialog",
      "aria-label": tr("overlay.wsAddTitle"),
      novalidate: "novalidate",
    });

    form.append(
      el("div", { class: "gc-ws-head" }, [
        el("div", { class: "gc-ws-head-main" }, [
          el("span", { class: "gc-icon-badge", "data-tone": "cobalt" }, [svgIcon("folder", 14)]),
          el("h4", { class: "gc-ws-title", text: tr("overlay.wsAddTitle") }),
        ]),
      ]),
      el("p", {
        class: "gc-ws-hint",
        text: tr("overlay.wsAddDesc"),
      })
    );

    const pathInput = document.createElement("input");
    pathInput.type = "text";
    pathInput.className = "gc-ws-input";
    pathInput.name = "workspace-path";
    pathInput.setAttribute("data-field", "workspace-path");
    pathInput.setAttribute("autocomplete", "off");
    pathInput.setAttribute("spellcheck", "false");
    pathInput.placeholder = sampleProjectPath(win);
    pathInput.value = formState.path || "";
    pathInput.disabled = Boolean(formState.submitting);

    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.className = "gc-ws-input";
    nameInput.name = "workspace-name";
    nameInput.setAttribute("data-field", "workspace-name");
    nameInput.setAttribute("autocomplete", "off");
    nameInput.setAttribute("spellcheck", "false");
    nameInput.placeholder = tr("overlay.wsNamePlaceholder");
    nameInput.value = formState.name || "";
    nameInput.disabled = Boolean(formState.submitting);

    const defCheckbox = document.createElement("input");
    defCheckbox.type = "checkbox";
    defCheckbox.setAttribute("data-field", "workspace-default");
    defCheckbox.checked = Boolean(formState.makeDefault);
    defCheckbox.disabled = Boolean(formState.submitting);

    const defLabel = el(
      "label",
      { class: "gc-ws-check", "data-checked": String(Boolean(formState.makeDefault)) },
      [defCheckbox, el("span", { text: tr("overlay.wsSetDefault") })]
    );

    const cancelBtn = el("button", {
      type: "button",
      class: "gc-btn-ghost",
      disabled: Boolean(formState.submitting),
      text: tr("overlay.cancel"),
    });
    cancelBtn.addEventListener("click", () => {
      if (state.workspaceAddForm?.submitting) return;
      state.workspaceAddForm = null;
      renderAll();
    });

    const submitBtn = el("button", {
      type: "submit",
      class: "gc-btn-primary",
      "data-action": "submit-workspace-add",
      disabled: Boolean(formState.submitting) || !String(formState.path || "").trim(),
      text: formState.submitting ? tr("overlay.wsAdding") : tr("overlay.wsAddTitle"),
    });

    const handleFieldKeyDown = (ev) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        if (!state.workspaceAddForm?.submitting) {
          state.workspaceAddForm = null;
          renderAll();
        }
      } else if (ev.key === "Enter" && !ev.isComposing) {
        ev.stopPropagation();
      }
    };

    pathInput.addEventListener("input", () => {
      formState.path = pathInput.value;
      submitBtn.disabled = Boolean(formState.submitting) || !String(formState.path || "").trim();
    });
    pathInput.addEventListener("keydown", handleFieldKeyDown);

    nameInput.addEventListener("input", () => {
      formState.name = nameInput.value;
    });
    nameInput.addEventListener("keydown", handleFieldKeyDown);

    defCheckbox.addEventListener("change", () => {
      formState.makeDefault = defCheckbox.checked;
      defLabel.setAttribute("data-checked", String(formState.makeDefault));
    });

    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      submitWorkspaceAdd();
    });

    form.append(
      el("label", { class: "gc-ws-field" }, [
        el("span", { class: "gc-ws-label", text: tr("overlay.wsPathLabel") }),
        pathInput,
      ]),
      el("label", { class: "gc-ws-field" }, [
        el("span", { class: "gc-ws-label", text: tr("overlay.wsNameLabel") }),
        nameInput,
      ]),
      defLabel
    );

    if (formState.error) {
      form.append(el("div", { class: "gc-ws-error", role: "alert", text: formState.error }));
    }

    form.append(el("div", { class: "gc-ws-foot" }, [cancelBtn, submitBtn]));
    return form;
  }

  function renderSetupGuideContent() {
    const dash = state.dashboard;
    const svcReady = !state.transportError && dash?.service?.state === "ready";
    const needsPair = svcReady && needsRemotePairing(dash);
    const hasNoRemoteConn = svcReady && getRemoteConnections(dash).length === 0;
    const isOfflineOnly = !state.transportError && !svcReady;
    const isChromium = transport.browserKind === "chromium";
    const extId = transport.extensionId || "";
    const win = isWindowsPlatform();
    const step1Cmd = formatInstallCommand({ isWindows: win, extId: isChromium ? extId : "" });
    const sampleProj = sampleProjectPath(win);

    let steps;
    let introText;
    let statusHint;

    if (needsPair || hasNoRemoteConn) {
      const origin = dash?.service?.origin || "";
      const mcpEndpoint = dash?.mcpEndpoint || dash?.service?.mcpEndpoint || "";
      const hasPublicOrigin = /^https:\/\//i.test(mcpEndpoint || origin);
      const resolvedMcpUrl = mcpEndpoint || `${origin.replace(/\/$/, "")}${dash?.mcpPath || dash?.service?.mcpPath || "/mcp"}`;
      introText = hasPublicOrigin
        ? tr("overlay.setupReadyDesc")
        : tr("overlay.setupLocalOnlyDesc");
      statusHint = hasPublicOrigin
        ? tr("overlay.setupReadyStatus")
        : tr("overlay.setupLocalOnlyStatus");
      steps = hasPublicOrigin
        ? [
            {
              num: "1",
              title: tr("overlay.setupStepCopyMcp"),
              cmd: resolvedMcpUrl,
            },
            {
              num: "2",
              title: tr("overlay.setupStepPairCode"),
              cmd: tr("overlay.setupCmdApprove"),
            },
          ]
        : [
            {
              num: "1",
              title: tr("overlay.setupStepTunnelA"),
              cmd: "gemini-connect tunnel",
            },
            {
              num: "2",
              title: tr("overlay.setupStepReverseProxyB"),
              cmd: tr("overlay.setupCmdServeOrigin"),
            },
            {
              num: "3",
              title: tr("overlay.setupStepPairCode"),
              cmd: tr("overlay.setupCmdApprove"),
            },
          ];
    } else if (isOfflineOnly) {
      introText =
        tr("overlay.setupOfflineDesc");
      statusHint = tr("overlay.setupOfflineStatus");
      steps = [
        { num: "1", title: tr("overlay.setupOfflineStep1"), cmd: "gemini-connect tunnel" },
        { num: "2", title: tr("overlay.setupOfflineStep2"), cmd: "gemini-connect serve" },
      ];
    } else {
      introText =
        tr("overlay.setupNotInstalledDesc");
      statusHint = state.transportError || tr("overlay.setupNotInstalledStatus");
      steps = [
        { num: "1", title: tr("overlay.setupNotInstalledStep1"), cmd: step1Cmd },
        { num: "2", title: tr("overlay.setupNotInstalledStep2"), cmd: `gemini-connect add ${sampleProj}` },
        { num: "3", title: tr("overlay.setupNotInstalledStep3"), cmd: "gemini-connect tunnel" },
      ];
    }

    const wrap = el("div", { class: "gc-setup" }, [
      el("p", {
        class: "gc-setup-intro",
        text: introText,
      }),
    ]);

    const list = el("div", { class: "gc-setup-list" });
    for (const s of steps) {
      const copyBtn = el("button", { type: "button", class: "gc-copy-btn", text: tr("overlay.copy") });
      copyBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(s.cmd);
          copyBtn.textContent = tr("overlay.copied");
          setTimeout(() => {
            copyBtn.textContent = tr("overlay.copy");
          }, 1600);
        } catch {
          showToast(tr("overlay.copyManual"), "error");
        }
      });
      list.append(
        el("div", { class: "gc-setup-step" }, [
          el("div", { class: "gc-setup-head" }, [
            el("span", { class: "gc-setup-num", text: s.num }),
            el("span", { class: "gc-setup-title", text: s.title }),
          ]),
          el("div", { class: "gc-setup-cmd-row" }, [
            el("code", { class: "gc-setup-cmd", text: s.cmd }),
            copyBtn,
          ]),
        ])
      );
    }
    wrap.append(list);

    const retryBtn = el("button", {
      type: "button",
      class: "gc-btn-primary",
      disabled: state.loading,
      text: state.loading ? tr("overlay.checking") : tr("overlay.recheckConn"),
    });
    retryBtn.addEventListener("click", () => refreshAll(true, false));

    wrap.append(
      el("div", { class: "gc-setup-foot" }, [
        el("span", {
          style: "font-size:11.5px;color:var(--ink-muted);",
          text: statusHint,
        }),
        retryBtn,
      ])
    );
    return wrap;
  }

  function currentSkillPicker(picker) {
    return !destroyed && state.drawerTab === "skills" && state.skillPicker === picker &&
      picker.epoch === state.selectionEpoch && picker.route === location.pathname;
  }

  async function loadSkillPicker() {
    const picker = state.skillPicker = {
      epoch: state.selectionEpoch, route: location.pathname, skills: [], selected: new Set(),
      query: "", loading: true, inserting: false, error: "",
    };
    try {
      const data = await transport.enabledSkills(state.selectedProjectId, state.selectedConnectionId);
      if (!currentSkillPicker(picker)) return;
      picker.skills = data.skills;
      if (data.readDenied) picker.error = tr("skills.readDenied");
      const editor = findComposerEditor(document, cachedFound?.pill);
      const slash = getEditorPlainText(editor).trimStart().match(/^\/([a-z0-9_-]+)(?:\s|$)/);
      if (slash && data.skills.some(s => s.name === slash[1])) picker.selected.add(slash[1]);
    } catch (err) {
      picker.error = err.message || tr("skills.failed");
    } finally {
      picker.loading = false;
      if (currentSkillPicker(picker)) renderTop();
    }
  }

  async function insertSkills(picker) {
    if (!currentSkillPicker(picker) || picker.inserting || !picker.selected.size) return;
    const editor = findComposerEditor(document, cachedFound?.pill);
    if (!editor) return showToast(tr("skills.noEditor"), "warn");
    const draft = getEditorPlainText(editor);
    const names = [...picker.selected];
    picker.inserting = true;
    renderTop();
    try {
      const data = await transport.enabledSkills(state.selectedProjectId, state.selectedConnectionId);
      if (!currentSkillPicker(picker)) return;
      if (names.some(name => !data.skills.some(s => s.name === name)) ||
          editor !== findComposerEditor(document, cachedFound?.pill) || draft !== getEditorPlainText(editor)) {
        picker.skills = data.skills;
        picker.selected.clear();
        showToast(tr("skills.changed"), "warn");
        return;
      }
      const text = tr("skills.draft", {
        connector: effectiveConnectorName(), project: state.selectedProjectId, names: names.join(", "),
      });
      if (!draft.includes(text)) restoreEditorDraftText(editor, document, text, { afterChip: true });
      closeDrawerWithSmoothIsland();
      showToast(tr("skills.inserted"), "ok");
    } catch (err) {
      if (currentSkillPicker(picker)) showToast(err.message || tr("skills.failed"), "warn");
    } finally {
      picker.inserting = false;
      if (currentSkillPicker(picker)) renderTop();
    }
  }

  function renderSkillPicker(body) {
    const picker = state.skillPicker;
    const hint = text => el("div", { class: "gc-skill-hint", text });
    if (!picker || !currentSkillPicker(picker)) return body.append(hint(tr("skills.changed")));
    if (picker.loading) return body.append(hint(tr("overlay.loading")));
    const actions = el("div", { class: "gc-skill-actions" });
    if (transport.openSidebar) {
      const manage = el("button", { type: "button", class: "gc-btn-ghost", text: tr("skills.manage") });
      manage.addEventListener("click", () => transport.openSidebar());
      actions.append(manage);
    }
    if (!picker.skills.length) return body.append(hint(picker.error || tr("skills.emptyPicker")), actions);
    const search = el("input", { class: "gc-ws-input", type: "search", "data-field": "skill-query",
      value: picker.query, placeholder: tr("skills.search"), "aria-label": tr("skills.search") });
    const list = el("div", { class: "gc-skill-list" });
    const insert = el("button", { type: "button", class: "gc-btn-primary", "data-action": "insert-skills" });
    insert.addEventListener("click", () => insertSkills(picker));
    actions.append(insert);
    function updateCount() {
      insert.disabled = picker.inserting || picker.selected.size === 0;
      insert.textContent = tr("skills.insert", { count: picker.selected.size });
    }
    function filter() {
      const filterText = picker.query.trim().toLowerCase();
      list.replaceChildren();
      for (const skill of picker.skills) {
        if (!(skill.name + " " + skill.description).toLowerCase().includes(filterText)) continue;
        const button = el("button", { type: "button", class: "gc-skill-item", disabled: picker.inserting,
          "data-skill": skill.name, "aria-pressed": String(picker.selected.has(skill.name)) });
        const label = el("span", {}, [
          el("strong", { text: skill.name }), el("small", { text: skill.description }),
        ]);
        const draw = () => {
          const selected = picker.selected.has(skill.name);
          button.setAttribute("aria-pressed", String(selected));
          button.replaceChildren(svgIcon(selected ? "check" : "plus", 13), label);
        };
        draw();
        button.addEventListener("click", () => {
          if (!picker.selected.delete(skill.name)) picker.selected.add(skill.name);
          draw();
          updateCount();
        });
        list.append(button);
      }
      if (!list.children.length) list.append(hint(tr("skills.noMatch")));
    }
    search.addEventListener("input", () => { picker.query = search.value; filter(); });
    filter();
    updateCount();
    body.append(search, list, hint(tr("skills.pickerHint")), actions);
  }

  function renderDrawer() {
    if (!state.drawerTab) {
      state.lastAnimatedDrawerTab = null;
      return null;
    }
    const animateDrawer = state.drawerTab !== state.lastAnimatedDrawerTab;
    state.lastAnimatedDrawerTab = state.drawerTab;
    const svcReady = !state.transportError && state.dashboard?.service?.state === "ready";
    const needsPair = svcReady && needsRemotePairing(state.dashboard);
    // 若原先打开着安装/配对引导抽屉，重新检测后已在线且已配对，则自动无缝切到权限设置
    if (state.drawerTab === "setup" && svcReady && !needsPair) {
      state.drawerTab = "settings";
    }
    const isSetup = state.drawerTab === "setup";
    const isSettings = state.drawerTab === "settings";
    const isNotes = state.drawerTab === "notes";
    const isSkills = state.drawerTab === "skills";
    const drawerTitle = isSetup
      ? needsPair
        ? tr("overlay.drawerSetupPair")
        : tr("overlay.drawerSetupConnect")
      : isSettings
        ? tr("overlay.drawerSettings")
        : isNotes
          ? tr("overlay.drawerNotes")
          : isSkills ? tr("nav.skills") : tr("overlay.drawerRecords");
    const drawer = el("section", {
      class: "gc-drawer",
      role: "dialog",
      "aria-label": drawerTitle,
      "data-animate": animateDrawer ? "true" : null,
    });

    const dash = state.dashboard;
    const titleWrap = el("div", { class: "gc-drawer-title" }, [
      svgIcon(isSetup ? "terminal" : isSettings ? "sliders" : isNotes ? "message" : isSkills ? "spark" : "clock", 14),
      el("span", { text: drawerTitle }),
    ]);

    const allowWorkspaceAdd = canAddWorkspace(dash);
    const allowWorkspaceRemove = canRemoveWorkspace(dash);
    const hasInteractiveProjectMenu = Boolean(
      isSettings &&
        dash &&
        dash.service?.state === "ready" &&
        (dash.projects.length > 1 || (dash.projects.length === 1 && (allowWorkspaceAdd || allowWorkspaceRemove)))
    );

    if (hasInteractiveProjectMenu) {
      const chev = svgIcon("chevRight", 11, "gc-chev");
      chev.setAttribute("data-open", String(state.projectMenuOpen));
      const trigger = el(
        "button",
        {
          type: "button",
          class: "gc-proj-trigger",
          "aria-haspopup": "listbox",
          "aria-expanded": String(state.projectMenuOpen),
          "aria-label": allowWorkspaceAdd ? tr("overlay.switchWorkspaceAria") : tr("overlay.switchProjectAria"),
        },
        [el("span", { text: state.selectedProjectId || dash.projects[0]?.id || "" }), chev]
      );
      trigger.addEventListener("click", () => {
        state.projectMenuOpen = !state.projectMenuOpen;
        if (!state.projectMenuOpen) state.removingProjectConfirmId = null;
        renderTop();
      });

      const wrap = el("div", { class: "gc-select-wrap" }, [trigger]);
      if (state.projectMenuOpen) {
        const menu = el("div", { class: "gc-proj-menu", role: "listbox", "aria-label": tr("overlay.selectWorkspaceAria") });
        for (const p of dash.projects) {
          const selected = p.id === state.selectedProjectId;
          const confirmingThis = allowWorkspaceRemove && state.removingProjectConfirmId === p.id;
          const busyRemovingThis = state.removingProjectId === p.id;
          if (confirmingThis) {
            const confirmBtn = el("button", {
              type: "button",
              class: "gc-proj-confirm-ok",
              "data-action": "confirm-workspace-remove",
              "data-project-id": p.id,
              disabled: busyRemovingThis,
              title: tr("overlay.removeWsConfirmTitle"),
              text: busyRemovingThis ? tr("overlay.removing") : tr("overlay.confirmRemove"),
            });
            confirmBtn.addEventListener("click", (ev) => {
              ev.stopPropagation();
              confirmRemoveWorkspace(p.id);
            });
            const cancelBtn = el("button", {
              type: "button",
              class: "gc-proj-confirm-cancel",
              "data-action": "cancel-workspace-remove",
              disabled: busyRemovingThis,
              text: tr("overlay.cancel"),
            });
            cancelBtn.addEventListener("click", (ev) => {
              ev.stopPropagation();
              state.removingProjectConfirmId = null;
              renderTop();
            });
            menu.append(
              el("div", { class: "gc-proj-confirm-row", role: "group", "aria-label": tr("overlay.removeWsAria", { id: p.id }) }, [
                el("span", {
                  class: "gc-proj-confirm-text",
                  title: tr("overlay.removeWsPromptTitle", { id: p.id }),
                  text: tr("overlay.removeWsPrompt", { id: p.id }),
                }),
                el("div", { class: "gc-proj-confirm-acts" }, [confirmBtn, cancelBtn]),
              ])
            );
            continue;
          }

          const item = el(
            "button",
            {
              type: "button",
              class: "gc-proj-item",
              role: "option",
              "aria-selected": String(selected),
              title: p.path || p.id,
            },
            [
              el("span", { class: "gc-proj-item-main" }, [
                el("span", { class: "gc-proj-item-name", text: p.id }),
                p.isDefault ? el("span", { class: "gc-proj-default", text: tr("overlay.defaultBadge") }) : null,
              ]),
              selected ? el("span", { class: "gc-chip-dot" }) : null,
            ]
          );
          item.addEventListener("click", () => {
            state.selectedProjectId = p.id;
            state.projectMenuOpen = false;
            state.riskConfirm = null;
            state.workspaceAddForm = null;
            state.removingProjectConfirmId = null;
            syncPolicySelection(true);
            renderAll();
          });

          const canSetDefaultHere = !p.isDefault && typeof transport.setDefaultWorkspace === "function";
          const settingThisDefault = state.settingDefaultProjectId === p.id;
          const setDefaultBtn = canSetDefaultHere
            ? el(
                "button",
                {
                  type: "button",
                  class: "gc-proj-def-btn",
                  "data-action": "set-default-workspace",
                  "data-project-id": p.id,
                  disabled: Boolean(state.settingDefaultProjectId || state.removingProjectId),
                  title: tr("overlay.wsSetDefaultTitle", { id: p.id }),
                  text: settingThisDefault ? tr("overlay.wsSettingDefaultShort") : tr("overlay.wsSetDefaultShort"),
                }
              )
            : null;
          if (setDefaultBtn) {
            setDefaultBtn.addEventListener("click", (ev) => {
              ev.stopPropagation();
              setDefaultWorkspaceFromOverlay(p.id);
            });
          }

          if (!allowWorkspaceRemove && !setDefaultBtn) {
            menu.append(item);
          } else {
            const delBtn = allowWorkspaceRemove
              ? el(
                  "button",
                  {
                    type: "button",
                    class: "gc-proj-del-btn",
                    "data-action": "request-workspace-remove",
                    "data-project-id": p.id,
                    disabled: Boolean(state.removingProjectId || state.settingDefaultProjectId),
                    title: tr("overlay.removeWsBtnTitle", { id: p.id }),
                    "aria-label": tr("overlay.removeWsBtnAria", { id: p.id }),
                  },
                  [svgIcon("trash", 12)]
                )
              : null;
            if (delBtn) {
              delBtn.addEventListener("click", (ev) => {
                ev.stopPropagation();
                state.removingProjectConfirmId = p.id;
                renderTop();
              });
            }
            const rowChildren = [item];
            if (setDefaultBtn) rowChildren.push(setDefaultBtn);
            if (delBtn) rowChildren.push(delBtn);
            menu.append(el("div", { class: "gc-proj-row" }, rowChildren));
          }
        }
        if (allowWorkspaceAdd) {
          menu.append(el("div", { class: "gc-proj-sep", role: "separator" }));
          const addItem = el(
            "button",
            {
              type: "button",
              class: "gc-proj-item gc-proj-add",
              "data-action": "open-workspace-add",
            },
            [el("span", { text: tr("overlay.addWorkspaceBtn") })]
          );
          addItem.addEventListener("click", () => openWorkspaceAddForm());
          menu.append(addItem);
        }
        wrap.append(menu);
      }
      titleWrap.append(wrap);
    } else if (isSettings && dash && dash.service?.state === "ready" && dash.projects.length === 0 && allowWorkspaceAdd && !state.workspaceAddForm) {
      const addTrigger = el(
        "button",
        {
          type: "button",
          class: "gc-proj-trigger",
          "data-accent": "cobalt",
          "data-action": "open-workspace-add",
          "aria-label": tr("overlay.wsAddTitle"),
        },
        [el("span", { text: tr("overlay.addWorkspaceBtn") })]
      );
      addTrigger.addEventListener("click", () => openWorkspaceAddForm());
      titleWrap.append(addTrigger);
    } else if ((isSettings || isSkills) && state.selectedProjectId) {
      titleWrap.append(el("span", { class: "gc-chip", text: state.selectedProjectId }));
    }

    const headActions = [];
    if (isSettings && svcReady && !needsPair) {
      const recordsSwitchBtn = el(
        "button",
        {
          type: "button",
          class: "gc-mini-btn",
          "data-action": "open-records-drawer",
          title: tr("overlay.viewRecords"),
          "aria-label": tr("overlay.viewRecords"),
        },
        [svgIcon("clock", 14)]
      );
      recordsSwitchBtn.addEventListener("click", () => openOrToggleDrawer("records"));
      headActions.push(recordsSwitchBtn);
    }

    const closeBtn = el("button", { type: "button", class: "gc-mini-btn", title: tr("overlay.closeEsc"), "aria-label": tr("overlay.close") }, [
      svgIcon("close", 14),
    ]);
    closeBtn.addEventListener("click", () => {
      closeDrawerWithSmoothIsland();
    });
    headActions.push(closeBtn);

    drawer.append(
      el("div", { class: "gc-drawer-head" }, [
        titleWrap,
        headActions.length > 1
          ? el("div", { style: "display:inline-flex;align-items:center;gap:4px;" }, headActions)
          : closeBtn,
      ])
    );
    const body = el("div", { class: "gc-drawer-body" });

    if (isSetup || state.transportError) {
      body.append(renderSetupGuideContent());
    } else if (!dash) {
      body.append(el("div", { class: "gc-empty", text: tr("overlay.loading") }));
    } else if (isSettings) {
      const updateBanner = renderUpdateBannerNode();
      if (updateBanner) body.append(updateBanner);
      const boundNoticeNode = renderConnectorBoundSwitchNotice();
      if (boundNoticeNode) body.append(boundNoticeNode);
      const notInstalled = dash.enforcement !== "active";
      if (dash.service?.state !== "ready") {
        body.append(renderSetupGuideContent());
      } else if (state.workspaceAddForm) {
        body.append(renderWorkspaceAddBox());
      } else if (dash.projects.length === 0) {
        if (allowWorkspaceAdd) {
          const addBtn = el(
            "button",
            {
              type: "button",
              class: "gc-btn-primary",
              "data-action": "open-workspace-add",
            },
            [el("span", { text: tr("overlay.addWorkspaceBtn") })]
          );
          addBtn.addEventListener("click", () => openWorkspaceAddForm());
          body.append(
            el("div", { class: "gc-empty-box" }, [
              el("div", { class: "gc-empty-title", text: tr("overlay.noWsTitle") }),
              el("p", {
                class: "gc-empty-sub",
                text: tr("overlay.noWsDesc"),
              }),
              addBtn,
            ])
          );
        } else {
          body.append(el("div", { class: "gc-empty", text: tr("overlay.noProjectHint", { path: sampleProjectPath() }) }));
        }
      } else if (!notInstalled && !state.selectedConnectionId && !needsPair &&
                 dash.authMode === "secret-url" && dash.connectors?.some(c => c.project === state.selectedProjectId)) {
        body.append(el("div", { class: "gc-empty", text: tr("overlay.projectConnectorPending") }));
      } else if (!notInstalled && (needsPair || getRemoteConnections(dash).length === 0)) {
        body.append(renderSetupGuideContent());
      } else if (state.riskConfirm) {
        // 统一的风险勾选确认页（打钩后才可点确认）
        body.append(renderRiskConfirmBox());
      } else {
        const project = dash.projects.find((p) => p.id === state.selectedProjectId) ?? dash.projects[0];
        const installedPlugins = Array.isArray(dash.plugins) ? dash.plugins : [];
        const draft = state.policyDraft;
        const saving = state.policySaveState === "saving";
        const effectivePolicy = state.policyBaseline || draft;
        const summary = describePolicySummary(effectivePolicy, project, installedPlugins);
        const simpleMode = summary.mode;

        // 1. 默认摘要：审批 / 自动放行（完全放开）二选一
        const approveCard = el(
          "button",
          {
            type: "button",
            class: "gc-mode-card",
            role: "radio",
            "aria-checked": String(simpleMode === "approve"),
            disabled: saving,
          },
          [
            el("span", { class: "gc-mode-head" }, [
              el("span", { class: "gc-mode-title" }, [
                el("span", { class: "gc-icon-badge", "data-tone": simpleMode === "approve" ? "cobalt" : "neutral" }, [
                  svgIcon("shield", 13),
                ]),
                tr("overlay.modeApproveTitle"),
              ]),
              simpleMode === "approve"
                ? el("span", { class: "gc-chip", "data-tone": "cobalt", text: tr("overlay.enabledBadge") })
                : null,
            ]),
            el("span", {
              class: "gc-mode-desc",
              text: tr("overlay.modeApproveDesc"),
            }),
          ]
        );
        approveCard.addEventListener("click", () => applyApproveMode());

        const autoCard = el(
          "button",
          {
            type: "button",
            class: "gc-mode-card",
            role: "radio",
            "aria-checked": String(simpleMode === "auto"),
            "data-auto": "true",
            disabled: saving,
          },
          [
            el("span", { class: "gc-mode-head" }, [
              el("span", { class: "gc-mode-title" }, [
                el("span", { class: "gc-icon-badge", "data-tone": simpleMode === "auto" ? "auto" : "neutral" }, [
                  svgIcon("bolt", 13),
                ]),
                tr("overlay.modeAutoTitle"),
              ]),
              simpleMode === "auto"
                ? el("span", { class: "gc-chip", "data-tone": "auto", text: tr("overlay.enabledBadge") })
                : null,
            ]),
            el("span", {
              class: "gc-mode-desc",
              text: tr("overlay.modeAutoDesc"),
            }),
          ]
        );
        autoCard.addEventListener("click", () => {
          if (simpleMode === "auto" && state.skipWebConsent) return;
          state.riskConfirm = { kind: "auto_all", checked: false };
          renderTop();
        });

        body.append(
          el("div", { class: "gc-mode-grid", role: "radiogroup", "aria-label": tr("overlay.permModeAria") }, [
            approveCard,
            autoCard,
          ])
        );

        if (simpleMode === "custom") {
          const summaryText = summary.detail
            ? tr("overlay.activePolicyWithDetail", { label: summary.label, detail: summary.detail })
            : tr("overlay.activePolicy", { label: summary.label });
          body.append(
            el("div", {
              class: "gc-custom-summary",
              "data-elevated": String(Boolean(summary.elevated)),
              text: state.policyDirty ? `${summaryText}${tr("overlay.unsavedSuffix")}` : summaryText,
            })
          );
        }

        // 2. 摘要区开关：允许单独开启/关闭「自动跳过网页权限确认」（开启时弹出完整风险确认框）
        const skipToggle = el("button", {
          type: "button",
          class: "gc-toggle-pill",
          role: "switch",
          "aria-checked": String(state.skipWebConsent),
          "aria-label": tr("overlay.skipWebLabel"),
        });
        skipToggle.addEventListener("click", () => {
          if (state.skipWebConsent) {
            setSkipWebConsent(false);
            renderAll();
          } else {
            state.riskConfirm = { kind: "skip_web", checked: false };
            renderTop();
          }
        });

        body.append(
          el("div", { class: "gc-switch-row", "data-on": String(state.skipWebConsent) }, [
            el("div", { class: "gc-switch-left" }, [
              el("span", { class: "gc-icon-badge", "data-tone": state.skipWebConsent ? "cobalt" : "neutral" }, [
                svgIcon("cloud", 13),
              ]),
              el("div", { class: "gc-switch-info" }, [
                el("div", { class: "gc-switch-title", text: tr("overlay.skipWebLabel") }),
              ]),
            ]),
            skipToggle,
          ])
        );

        // 2B. 自动续跑开关与最大轮数：工具调用达上限时自动续发「继续」（任意网页聊天都生效）
        const autoContinuePolicy = resolveAutoContinuePolicy(dash);
        const autoContinueToggle = el("button", {
          type: "button",
          class: "gc-toggle-pill",
          role: "switch",
          "aria-checked": String(autoContinuePolicy.enabled),
          "aria-label": tr("overlay.autoContinueLabel"),
          "data-action": "auto-continue-toggle",
          disabled: state.autoContinueConfigBusy,
        });
        autoContinueToggle.addEventListener("click", () => {
          updateAutoContinueConfig({ auto_continue: !autoContinuePolicy.enabled });
        });
        const autoContinueMax = el("select", {
          class: "gc-select gc-auto-continue-max",
          "aria-label": tr("overlay.autoContinueMaxAria"),
          "data-field": "auto-continue-max",
          disabled: state.autoContinueConfigBusy,
        });
        const maxOptions = [...new Set([1, 2, 3, 5, 8, 10, autoContinuePolicy.max])].sort((a, b) => a - b);
        for (const n of maxOptions) {
          const opt = el("option", { value: String(n), text: `${n}` });
          if (n === autoContinuePolicy.max) opt.selected = true;
          autoContinueMax.append(opt);
        }
        autoContinueMax.value = String(autoContinuePolicy.max);
        autoContinueMax.addEventListener("change", () => {
          const next = Number(autoContinueMax.value);
          if (Number.isInteger(next) && next >= 1 && next <= 20) {
            updateAutoContinueConfig({ auto_continue_max: next });
          }
        });
        body.append(
          el("div", {
            class: "gc-switch-row",
            "data-on": String(autoContinuePolicy.enabled),
            "data-section": "auto-continue",
          }, [
            el("div", { class: "gc-switch-left" }, [
              el("span", { class: "gc-icon-badge", "data-tone": autoContinuePolicy.enabled ? "cobalt" : "neutral" }, [
                svgIcon("bolt", 13),
              ]),
              el("div", { class: "gc-switch-info" }, [
                el("div", { class: "gc-switch-title", text: tr("overlay.autoContinueLabel") }),
                el("div", {
                  class: "gc-switch-desc",
                  text: tr("overlay.autoContinueDesc", { max: autoContinuePolicy.max }),
                }),
              ]),
            ]),
            el("div", { class: "gc-auto-continue-controls" }, [autoContinueToggle, autoContinueMax]),
          ])
        );

        if (state.policySaveState === "error") {
          const errRow = el(
            "div",
            { style: "display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;" },
            [el("span", { style: "font-size:12px;color:var(--danger);", text: state.policySaveMessage })]
          );
          if (state.policySaveCode === "revision_conflict") {
            const reloadBtn = el("button", { type: "button", class: "gc-btn-ghost", text: tr("overlay.reloadConfig") });
            reloadBtn.addEventListener("click", () => refreshAll(true, false));
            errRow.append(reloadBtn);
          }
          body.append(errRow);
        }

        // 3. 全部细粒度控制默认收起在「更多设置」
        const moreChev = svgIcon("chevRight", 12, "gc-chev");
        moreChev.setAttribute("data-open", String(state.moreSettingsOpen));
        const moreBtn = el(
          "button",
          {
            type: "button",
            class: "gc-more-toggle",
            "aria-expanded": String(state.moreSettingsOpen),
          },
          [
            moreChev,
            el("span", { text: state.moreSettingsOpen ? tr("overlay.hideMoreSettings") : tr("overlay.moreSettings") }),
          ]
        );
        moreBtn.addEventListener("click", () => {
          state.moreSettingsOpen = !state.moreSettingsOpen;
          renderTop();
        });
        body.append(moreBtn);

        if (state.moreSettingsOpen) {
          const adv = el("div", { class: "gc-advanced-wrap" });

          const remoteConns = getRemoteConnections(dash);
          if (remoteConns.length > 1) {
            const connSel = el("select", { class: "gc-select", "aria-label": tr("overlay.connIdentityAria") });
            for (const c of remoteConns) {
              const opt = el("option", { value: c.id, text: c.label || c.id });
              if (c.id === state.selectedConnectionId) opt.selected = true;
              connSel.append(opt);
            }
            connSel.addEventListener("change", () => {
              state.remoteOverride = connSel.value;
              syncPolicySelection(true);
              renderAll();
            });
            adv.append(el("div", {}, [el("span", { class: "gc-select-wrap" }, [connSel])]));
          }

          const setField = (k, v) => {
            draft[k] = v;
            state.policyDirty = JSON.stringify(draft) !== state.policyBaseline;
            state.policySaveState = "idle";
            renderTop();
          };
          const setTask = (taskName, v) => {
            draft.tasks = { ...(draft.tasks ?? {}), [taskName]: v };
            state.policyDirty = JSON.stringify(draft) !== state.policyBaseline;
            state.policySaveState = "idle";
            renderTop();
          };
          const setPlugin = (permKey, v) => {
            draft.plugins = { ...(draft.plugins ?? {}), [permKey]: v };
            state.policyDirty = JSON.stringify(draft) !== state.policyBaseline;
            state.policySaveState = "idle";
            renderTop();
          };
          const makeRow = (name, sub, value, onPick, warn = false) =>
            el("div", { class: "gc-prow" }, [
              el("div", { class: "gc-prow-info" }, [
                el("div", { class: "gc-prow-name", text: name }),
                sub ? el("div", { class: warn ? "gc-prow-sub warn" : "gc-prow-sub", text: sub }) : null,
              ]),
              renderTri(value, saving, onPick),
            ]);

          const hasCommandCap = supportsCommandPolicy(dash, draft);
          const removeCmdPrefix = (prefix) => {
            draft.commandAllowPrefixes = sanitizeCommandPrefixes(
              (draft.commandAllowPrefixes ?? []).filter((p) => p !== prefix)
            );
            state.policyDirty = JSON.stringify(draft) !== state.policyBaseline;
            state.policySaveState = "idle";
            renderTop();
          };
          const leftRows = [
            el("h4", { class: "gc-box-title", text: tr("overlay.finePermTitle", { path: project.path }) }),
            makeRow(tr("overlay.permRead"), tr("overlay.permReadDesc"), draft.read, (v) => setField("read", v)),
            makeRow(tr("overlay.permWrite"), tr("overlay.permWriteDesc"), draft.write, (v) => setField("write", v)),
          ];
          if (hasCommandCap) {
            leftRows.push(
              makeRow(
                tr("overlay.permCmd"),
                tr("overlay.permCmdDesc"),
                draft.command ?? "deny",
                (v) => setField("command", v),
                draft.command === "allow"
              )
            );
            const prefixes = sanitizeCommandPrefixes(draft.commandAllowPrefixes);
            if (prefixes.length > 0 && draft.command === "ask") {
              leftRows.push(
                el("div", { class: "gc-prefix-bar", "aria-label": tr("overlay.allowedPrefixesAria") }, [
                  el("span", { class: "gc-prefix-label", text: tr("overlay.allowedPrefixesLabel") }),
                  ...prefixes.map((prefix) => {
                    const delBtn = el("button", {
                      type: "button",
                      class: "gc-prefix-del",
                      disabled: saving,
                      title: tr("overlay.revokePrefixTitle", { prefix }),
                      "aria-label": tr("overlay.revokePrefixTitle", { prefix }),
                      text: "×",
                    });
                    delBtn.addEventListener("click", () => removeCmdPrefix(prefix));
                    return el("span", { class: "gc-prefix-chip" }, [el("span", { text: prefix }), delBtn]);
                  }),
                ])
              );
            }
          }
          for (const t of project.tasks) {
            leftRows.push(makeRow(tr("overlay.taskRow", { name: t }), "", draft.tasks?.[t] ?? "deny", (v) => setTask(t, v)));
          }
          const leftBox = el("div", { class: "gc-box" }, leftRows);

          const rightBox = el("div", { class: "gc-box gc-box-danger" }, [
            el("h4", { class: "gc-box-title", text: tr("overlay.highRiskTitle") }),
            makeRow(tr("overlay.permDelete"), tr("overlay.permDeleteDesc"), draft.delete, (v) => setField("delete", v)),
            makeRow(tr("overlay.permPush"), tr("overlay.permPushDesc"), draft.push, (v) => setField("push", v)),
            makeRow(tr("overlay.permPower"), tr("overlay.permPowerDesc"), draft.power, (v) => setField("power", v), true),
          ]);

          adv.append(el("div", { class: "gc-perm-cols" }, [leftBox, rightBox]));

          // 仅当后端加载了可选插件（如 Godot 扩展包）时才动态渲染插件权限分组
          if (installedPlugins.length > 0) {
            const pluginBox = el("div", { class: "gc-box" }, [
              el("h4", { class: "gc-box-title", text: tr("overlay.pluginsTitle", { count: installedPlugins.length }) }),
              ...installedPlugins.map((pl) =>
                makeRow(
                  pl.name || pl.id,
                  pl.description || tr("overlay.pluginFallbackDesc", { key: pl.permissionKey }),
                  draft.plugins?.[pl.permissionKey] ?? "deny",
                  (v) => setPlugin(pl.permissionKey, v),
                  pl.risk === "high"
                )
              ),
            ]);
            adv.append(pluginBox);
          }

          const footActions = el("div", { class: "gc-apr-actions" });
          if (state.policyDirty && !saving) {
            const resetBtn = el("button", { type: "button", class: "gc-btn-ghost", text: tr("overlay.reset") });
            resetBtn.addEventListener("click", () => {
              state.policyDraft = JSON.parse(state.policyBaseline);
              state.policyDirty = false;
              renderTop();
            });
            footActions.append(resetBtn);
          }
          const saveBtn = el("button", {
            type: "button",
            class: "gc-btn-primary",
            disabled: notInstalled || saving || !state.policyDirty,
            text: notInstalled ? tr("overlay.backendNotConnected") : saving ? tr("overlay.saving") : tr("overlay.saveFineSettings"),
          });
          saveBtn.addEventListener("click", () => savePolicyObject(state.policyDraft));
          footActions.append(saveBtn);

          adv.append(
            el("div", { class: "gc-perm-foot" }, [
              el("span", {
                style: "font-size:11.5px;color:var(--ink-muted);",
                text: notInstalled
                  ? tr("overlay.previewNotEnforced")
                  : state.policyDirty
                    ? tr("overlay.unsavedChanges")
                    : tr("overlay.policyVersion", { rev: state.policyRevision }),
              }),
              footActions,
            ])
          );

          // Gemini 网页 @ 菜单挂载的目标连接名称（供「激活工具」按钮精准选中）
          const connInput = el("input", {
            type: "text",
            class: "gc-ws-input",
            value: state.connectorNameDraft,
            placeholder: tr("overlay.connNamePlaceholder", { name: defaultConnectorName }),
            "aria-label": tr("overlay.connNameAria"),
            "data-field": "connector-name",
          });
          connInput.addEventListener("input", () => {
            state.connectorNameDraft = connInput.value;
          });
          const saveConnectorName = () => {
            const next = normalizeConnectorName(connInput.value);
            setConnectorName(next);
            showToast(tr("overlay.connNameSaved", { name: effectiveConnectorName() }), "ok");
            renderAll();
          };
          connInput.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter") {
              ev.preventDefault();
              saveConnectorName();
            }
          });
          const connSaveBtn = el("button", {
            type: "button",
            class: "gc-btn-ghost",
            "data-action": "save-connector-name",
            text: tr("overlay.save"),
          });
          connSaveBtn.addEventListener("click", saveConnectorName);

          const connectorBox = el("div", { class: "gc-box", "data-section": "connector-name" }, [
            el("h4", { class: "gc-box-title", text: tr("overlay.connNameBoxTitle") }),
            el("div", { class: "gc-connector-inline-form" }, [connInput, connSaveBtn]),
            el("div", {
              style: "font-size:11.5px;color:var(--ink-muted);margin-top:6px;line-height:1.45;",
              text: tr("overlay.connNameBoxHint", { name: defaultConnectorName }),
            }),
          ]);
          adv.append(connectorBox);

          // 界面语言切换（与侧边栏、桌面托盘和后端共享偏好）
          const langSel = el("select", {
            class: "gc-select",
            "aria-label": tr("lang.toggleAria"),
            "data-field": "ui-language",
          });
          const curLangPref = getLangPref();
          for (const opt of LANG_OPTIONS) {
            const label = opt.labelKey ? tr(opt.labelKey) : opt.label;
            const o = el("option", { value: opt.code, text: label });
            if (opt.code === curLangPref) o.selected = true;
            langSel.append(o);
          }
          langSel.value = curLangPref;
          langSel.addEventListener("change", () => {
            const next = langSel.value;
            setLangPref(next);
            if (typeof transport.setLanguage === "function") {
              transport.setLanguage(next).catch(() => {});
            }
            const optObj = LANG_OPTIONS.find((x) => x.code === next);
            const label = !optObj || optObj.labelKey ? tr(optObj?.labelKey || "lang.auto") : optObj.label;
            showToast(tr("lang.saved", { current: label }), "ok");
            renderAll();
          });
          const langBox = el("div", { class: "gc-box", "data-section": "ui-language" }, [
            el("h4", { class: "gc-box-title", text: tr("overlay.langBoxTitle") }),
            langSel,
            el("div", {
              style: "font-size:11.5px;color:var(--ink-muted);margin-top:6px;line-height:1.45;",
              text: tr("overlay.langBoxHint"),
            }),
          ]);
          adv.append(langBox);

          body.append(adv);
        }
      }
      body.append(renderVersionFooterNode());
    } else if (isSkills) {
      renderSkillPicker(body);
    } else if (isNotes) {
      const notes = Array.isArray(dash.ownerNotes) ? dash.ownerNotes : [];
      const connections = Array.isArray(dash.connections) ? dash.connections : [];
      const mode = state.noteMode === "steer" ? "steer" : "note";
      const submitting = state.noteSubmitting;

      const wrap = el("div", { class: "gc-notes-wrap" });

      const modeNoteBtn = el("button", {
        type: "button",
        class: "gc-notes-seg-btn",
        "data-mode": "note",
        "aria-pressed": String(mode === "note"),
        disabled: submitting,
        text: tr("overlay.noteModeNote"),
      });
      const modeSteerBtn = el("button", {
        type: "button",
        class: "gc-notes-seg-btn",
        "data-mode": "steer",
        "aria-pressed": String(mode === "steer"),
        disabled: submitting,
        text: tr("overlay.noteModeSteer"),
      });
      modeNoteBtn.addEventListener("click", () => {
        state.noteMode = "note";
        renderTop();
      });
      modeSteerBtn.addEventListener("click", () => {
        state.noteMode = "steer";
        renderTop();
      });

      const visibleNotes = notes;
      const queuedCount = visibleNotes.filter((n) => n.status === "queued").length;
      wrap.append(
        el("div", { class: "gc-notes-bar" }, [
          el("div", { class: "gc-notes-seg", role: "group", "aria-label": tr("overlay.noteTypeAria") }, [modeNoteBtn, modeSteerBtn]),
          queuedCount > 0 ? el("span", { class: "gc-chip", "data-tone": "cobalt", text: tr("overlay.noteQueuedCount", { count: queuedCount }) }) : null,
        ]),
        el("p", {
          class: "gc-notes-hint",
          "data-mode": mode,
          text:
            mode === "steer"
              ? tr("overlay.noteSteerHint")
              : tr("overlay.noteNormalHint"),
        })
      );

      if (connections.length > 1) {
        const sel = el("select", {
          class: "gc-notes-select",
          "aria-label": tr("overlay.noteTargetConnAria"),
          disabled: submitting,
        });
        sel.append(el("option", { value: "*", text: tr("overlay.noteAllConns") }));
        for (const c of connections) {
          sel.append(el("option", { value: c.id, text: c.label || c.id }));
        }
        sel.value = connections.some((c) => c.id === state.noteCid) ? state.noteCid : "*";
        sel.addEventListener("change", () => {
          state.noteCid = sel.value || "*";
        });
        wrap.append(sel);
      }

      const sendBtn = el("button", {
        type: "button",
        class: mode === "steer" ? "gc-btn-danger" : "gc-btn-primary",
        "data-action": "gc-note-send",
        disabled: submitting || !state.noteDraft.trim(),
        text: submitting ? tr("overlay.noteSending") : mode === "steer" ? tr("overlay.noteSendSteer") : tr("overlay.noteSendNote"),
      });
      const textarea = el("textarea", {
        class: "gc-notes-textarea",
        rows: "2",
        "data-gc-note-input": "1",
        disabled: submitting,
        placeholder:
          mode === "steer"
            ? tr("overlay.noteSteerPlaceholder")
            : tr("overlay.noteNormalPlaceholder"),
        "aria-label": tr("overlay.noteInputAria"),
      });
      textarea.value = state.noteDraft;
      textarea.addEventListener("input", () => {
        state.noteDraft = textarea.value;
        sendBtn.disabled = submitting || !textarea.value.trim();
      });
      textarea.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
          ev.preventDefault();
          if (!submitting && textarea.value.trim()) submitEnqueueNote();
        }
      });
      sendBtn.addEventListener("click", () => submitEnqueueNote());

      wrap.append(
        el("div", { class: "gc-notes-composer" }, [
          textarea,
          el("div", { class: "gc-notes-actions" }, [sendBtn]),
        ])
      );

      if (visibleNotes.length === 0) {
        wrap.append(el("div", { class: "gc-empty", text: tr("overlay.noteEmpty") }));
      } else {
        const list = el("div", { class: "gc-notes-list", "aria-label": tr("overlay.noteListAria") });
        const connMap = new Map(connections.map((c) => [c.id, c.label || c.id]));
        for (const note of visibleNotes.slice(0, 10)) {
          const stRaw = OWNER_NOTE_STATUS_META[note.status];
          const stMeta = stRaw ? { label: tr(stRaw.labelKey), tone: stRaw.tone } : { label: note.status, tone: "neutral" };
          const isSteer = note.mode === "steer";
          const sender = String(note.from ?? "").trim();
          const isAgentSender = Boolean(sender && sender.toLowerCase() !== "owner");
          const cancelling = state.cancellingNoteIds.has(note.id);
          const tagChildren = [
            el("span", {
              class: "gc-chip",
              "data-tone": isSteer ? "danger" : "neutral",
              text: isSteer ? tr("overlay.noteTagSteer") : tr("overlay.noteTagNote"),
            }),
            el("span", { class: "gc-chip", "data-tone": stMeta.tone, text: stMeta.label }),
          ];
          if (note.scope === "global") {
            tagChildren.push(el("span", { class: "gc-chip", "data-tone": "neutral", text: tr("overlay.noteTagBroadcast") }));
          }
          if (isAgentSender) {
            tagChildren.push(
              el("span", {
                class: "gc-chip",
                "data-tone": "cobalt",
                "data-sender": sender,
                text: tr("overlay.noteFrom", { sender }),
              })
            );
          }
          const row = el(
            "div",
            {
              class: "gc-note-row",
              "data-note-id": note.id,
              "data-status": note.status,
              "data-mode": note.mode,
              "data-from": sender || "owner",
            },
            [
              el("div", { class: "gc-note-head" }, [
                el("div", { class: "gc-note-tags" }, tagChildren),
                el("span", { class: "gc-note-time", text: formatTime(note.createdAt) }),
              ]),
              el("p", { class: "gc-note-text", text: note.text }),
            ]
          );

          const metaParts = [];
          if (note.deliveredTool) metaParts.push(tr("overlay.noteDelivered", { tool: formatAction(note.deliveredTool) }));
          if (note.cid && note.cid !== "*") metaParts.push(tr("overlay.noteConn", { conn: connMap.get(note.cid) || note.cid }));
          if (metaParts.length > 0 || note.status === "queued") {
            const foot = el("div", { class: "gc-note-foot" }, [
              el("span", { class: "gc-note-meta", text: metaParts.join(" · ") }),
            ]);
            if (note.status === "queued" && typeof transport.cancelNote === "function") {
              const cancelBtn = el("button", {
                type: "button",
                class: "gc-btn-ghost",
                "data-action": "gc-note-cancel",
                "data-note-id": note.id,
                disabled: cancelling,
                text: cancelling ? tr("overlay.noteCancelling") : tr("overlay.noteCancel"),
              });
              cancelBtn.addEventListener("click", () => submitCancelNote(note.id));
              foot.append(cancelBtn);
            }
            row.append(foot);
          }
          list.append(row);
        }
        wrap.append(list);
      }
      body.append(wrap);
    } else {
      if (state.activities.length === 0) {
        body.append(el("div", { class: "gc-empty", text: tr("overlay.recordsEmpty") }));
      } else {
        for (const a of state.activities) {
          const rawMeta = STATUS_META[a.status];
          const meta = rawMeta ? { label: tr(rawMeta.labelKey), tone: rawMeta.tone } : { label: a.status, tone: "neutral" };
          const row = el("div", { class: "gc-list-row" }, [
            el("div", { class: "gc-list-head" }, [
              el("strong", { text: formatAction(a.action, a.actionLabel) }),
              el("span", { class: "gc-chip", "data-tone": meta.tone, text: meta.label }),
            ]),
            el("div", {
              style: "font-size:11.5px;color:var(--ink-muted);margin-bottom:3px;",
              text: `${a.projectId || ""} · ${formatTime(a.createdAt)}`.replace(/^ · /, ""),
            }),
            el("div", { style: "font-size:12.5px;color:var(--ink-sec);", text: a.summary || "" }),
          ]);
          if (a.log) {
            const det = el("details", { class: "gc-log-details", open: state.expandedLogIds.has(a.id) }, [
              el("summary", { text: tr("overlay.recordsViewLog") }),
              el("pre", { class: "gc-log-pre", text: a.log }),
            ]);
            det.addEventListener("toggle", () => {
              if (det.open) state.expandedLogIds.add(a.id);
              else state.expandedLogIds.delete(a.id);
            });
            row.append(det);
          }
          body.append(row);
        }
        if (state.activityNextCursor) {
          const moreBtn = el("button", {
            type: "button",
            class: "gc-btn-ghost",
            disabled: state.loadingMoreActivity,
            text: state.loadingMoreActivity ? tr("overlay.recordsLoadingMore") : tr("overlay.recordsLoadMore"),
          });
          moreBtn.addEventListener("click", async () => {
            state.loadingMoreActivity = true;
            renderTop();
            try {
              const res = await transport.listActivity(state.activityNextCursor);
              const seen = new Set(state.activities.map((x) => x.id));
              for (const x of res.items ?? []) {
                if (!seen.has(x.id)) state.activities.push(x);
              }
              state.activityNextCursor = res.nextCursor ?? null;
            } catch (err) {
              showToast(err?.message || tr("overlay.recordsLoadFailed"), "error");
            } finally {
              state.loadingMoreActivity = false;
              renderTop();
            }
          });
          body.append(el("div", { style: "text-align:center;margin-top:4px;" }, [moreBtn]));
        }
      }
    }

    drawer.append(body);
    return drawer;
  }

  function syncHijackedCards(cards) {
    const shouldHide = new Set();
    for (const c of cards) {
      const hostEl = c.hideEl || c.cardEl;
      if (hostEl && hostEl.isConnected && !state.revealedCardEls.has(hostEl)) {
        shouldHide.add(hostEl);
      }
    }
    for (const elNode of document.querySelectorAll('[data-gc-hijacked="1"]')) {
      if (!shouldHide.has(elNode)) {
        elNode.removeAttribute("data-gc-hijacked");
      }
    }
    for (const hostEl of shouldHide) {
      if (hostEl.getAttribute("data-gc-hijacked") !== "1" && hostEl.getAttribute("data-gc-hijacked") !== "clicking") {
        hostEl.setAttribute("data-gc-hijacked", "1");
      }
    }
  }

  function safeClickHiddenCardButton(card, targetBtn) {
    const hostEl = card.hideEl || card.cardEl;
    const wasHidden = Boolean(hostEl && hostEl.getAttribute("data-gc-hijacked") === "1");
    if (hostEl) {
      hostEl.setAttribute("data-gc-hijacked", "clicking");
    }
    targetBtn.click();
    if (hostEl) {
      setTimeout(() => {
        if (hostEl.getAttribute("data-gc-hijacked") === "clicking") {
          hostEl.removeAttribute("data-gc-hijacked");
          if (wasHidden) scanWebConsent();
        }
      }, 360);
    }
  }

  function actOnWebConsentCard(card, kind) {
    if (!card) return;
    const targetBtn =
      kind === "once"
        ? card.buttons.onceEl || card.buttons.unspecifiedEl
        : kind === "persistent"
          ? card.buttons.persistentEl
          : card.buttons.denyEl;
    if (!targetBtn || !targetBtn.isConnected) {
      scanWebConsent();
      return;
    }
    const hostEl = card.hideEl || card.cardEl;
    state.handledCardEls.add(card.cardEl);
    if (hostEl) state.handledCardEls.add(hostEl);
    state.handledFingerprints.set(card.fingerprint, Date.now());
    state.detectedConsentCards = state.detectedConsentCards.filter(
      (c) => c.cardEl !== card.cardEl && (c.hideEl || c.cardEl) !== hostEl
    );
    safeClickHiddenCardButton(card, targetBtn);
    syncHijackedCards(state.detectedConsentCards);
    renderTop();
    renderBottom();
    // 网页卡放行后，后端可能会在 0.5~1.3 秒内生成需要本机确认的二次审批卡，主动快刷衔接
    if (kind === "once" || kind === "persistent") {
      setTimeout(() => refreshAll(false, true), 450);
      setTimeout(() => refreshAll(false, true), 1300);
    }
  }

  function renderWebConsentCard() {
    const queue = state.detectedConsentCards;
    if (queue.length === 0 || state.webCardMinimized) {
      state.lastAnimatedWebFp = null;
      return null;
    }
    if (state.webConsentIndex >= queue.length) state.webConsentIndex = 0;
    const cardData = queue[state.webConsentIndex];
    const highRisk = Boolean(cardData.risky);
    const shouldAnimateEnter = state.lastAnimatedWebFp !== cardData.fingerprint;
    state.lastAnimatedWebFp = cardData.fingerprint;

    const durMs = 5600;
    const delayStr = `-${((performance.now() % durMs) / 1000).toFixed(3)}s`;
    const haloOrbit = el("div", { class: "gc-approval-orbit" });
    haloOrbit.style.animationDelay = delayStr;
    const ringOrbit = el("div", { class: "gc-approval-orbit" });
    ringOrbit.style.animationDelay = delayStr;

    const inner = el("div", { class: "gc-approval-body" });
    const card = el(
      "section",
      {
        class: "gc-approval",
        "data-risk": highRisk ? "high" : "normal",
        "data-status": "pending",
        "data-animate": String(shouldAnimateEnter),
        role: "region",
        "aria-label": tr("overlay.webConsentAria", { title: cardData.title }),
      },
      [
        el("div", { class: "gc-approval-halo", "aria-hidden": "true" }, [haloOrbit]),
        el("div", { class: "gc-approval-ring", "aria-hidden": "true" }, [ringOrbit]),
        inner,
      ]
    );

    const headRight = el("div", { class: "gc-apr-right" }, [
      el("span", { class: "gc-chip", "data-tone": highRisk ? "danger" : "warn", text: tr("overlay.webConsentBadge") }),
    ]);

    if (queue.length > 1) {
      const prevBtn = el("button", { type: "button", class: "gc-mini-btn", title: tr("overlay.prevItem"), "aria-label": tr("overlay.prevItem") }, [
        svgIcon("chevLeft", 13),
      ]);
      prevBtn.addEventListener("click", () => {
        state.webConsentIndex = (state.webConsentIndex - 1 + queue.length) % queue.length;
        renderTop();
      });
      const nextBtn = el("button", { type: "button", class: "gc-mini-btn", title: tr("overlay.nextItem"), "aria-label": tr("overlay.nextItem") }, [
        svgIcon("chevRight", 13),
      ]);
      nextBtn.addEventListener("click", () => {
        state.webConsentIndex = (state.webConsentIndex + 1) % queue.length;
        renderTop();
      });
      headRight.append(
        el("div", { class: "gc-pager" }, [
          prevBtn,
          el("span", { class: "gc-pager-num", text: `${state.webConsentIndex + 1}/${queue.length}` }),
          nextBtn,
        ])
      );
    }

    const collapseBtn = el("button", { type: "button", class: "gc-mini-btn", title: tr("overlay.collapse"), "aria-label": tr("overlay.collapse") }, [
      svgIcon("minus", 14),
    ]);
    collapseBtn.addEventListener("click", () => {
      state.webCardMinimized = true;
      renderTop();
      renderBottom();
    });
    headRight.append(collapseBtn);

    inner.append(
      el("div", { class: "gc-apr-head" }, [
        el("div", { class: "gc-apr-title-wrap" }, [
          el("span", { class: "gc-icon-badge", "data-tone": highRisk ? "danger" : "cobalt" }, [
            svgIcon(highRisk ? "alert" : "cloud", 13),
          ]),
          el("h3", { class: "gc-apr-title", text: cardData.title }),
        ]),
        headRight,
      ])
    );

    const cmdBox = el("div", { class: "gc-cmd-box" });
    if (cardData.source) {
      cmdBox.append(el("div", { class: "gc-cmd-path", text: cardData.source }));
    }
    const subText =
      cardData.detailText ||
      tr("overlay.webConsentFallbackBody");
    cmdBox.append(el("p", { class: "gc-cmd-impact", text: subText }));
    inner.append(cmdBox);

    const hostEl = cardData.hideEl || cardData.cardEl;
    const isRevealed = Boolean(hostEl && state.revealedCardEls.has(hostEl));
    const leftFoot = el("div", { class: "gc-apr-left" });
    const locateBtn = el("button", {
      type: "button",
      class: "gc-link-btn",
      text: isRevealed ? tr("overlay.webConsentHideOrig") : tr("overlay.webConsentShowOrig"),
    });
    locateBtn.addEventListener("click", () => {
      if (!hostEl) return;
      if (state.revealedCardEls.has(hostEl)) {
        state.revealedCardEls.delete(hostEl);
        syncHijackedCards(state.detectedConsentCards);
      } else {
        state.revealedCardEls.add(hostEl);
        syncHijackedCards(state.detectedConsentCards);
        hostEl.scrollIntoView?.({ behavior: "smooth", block: "center" });
      }
      renderTop();
    });
    leftFoot.append(locateBtn);

    const actions = el("div", { class: "gc-apr-actions" });
    if (cardData.buttons.onceEl || cardData.buttons.unspecifiedEl) {
      const onceBtn = el("button", {
        type: "button",
        class: "gc-btn-primary",
        text: cardData.buttons.onceEl ? tr("overlay.allowOnce") : tr("overlay.webConsentAllow"),
      });
      onceBtn.addEventListener("click", () => actOnWebConsentCard(cardData, "once"));
      actions.append(onceBtn);
    }
    if (cardData.buttons.persistentEl) {
      const persistBtn = el("button", {
        type: "button",
        class: "gc-btn-tonal",
        text: tr("overlay.webConsentAlwaysAllow"),
      });
      persistBtn.addEventListener("click", () => actOnWebConsentCard(cardData, "persistent"));
      actions.append(persistBtn);
    }
    if (cardData.buttons.denyEl) {
      const denyBtn = el("button", {
        type: "button",
        class: "gc-btn-danger",
        text: tr("overlay.deny"),
      });
      denyBtn.addEventListener("click", () => actOnWebConsentCard(cardData, "deny"));
      actions.append(denyBtn);
    }

    inner.append(el("div", { class: "gc-apr-foot" }, [leftFoot, actions]));
    return card;
  }

  function renderConnectorPickerCard() {
    const picker = state.connectorPicker;
    if (!picker) return null;

    const closeBtn = el("button", { type: "button", class: "gc-mini-btn", title: tr("overlay.closeEsc"), "aria-label": tr("overlay.close") }, [
      svgIcon("close", 14),
    ]);
    closeBtn.addEventListener("click", () => {
      state.connectorPicker = null;
      renderAll();
    });

    const card = el("div", { class: "gc-connector-picker", "data-card": "connector-picker" }, [
      el("div", { class: "gc-connector-picker-head" }, [
        el("span", { class: "gc-connector-picker-title" }, [
          svgIcon("plug", 14),
          el("span", {
            text: picker.candidates.length > 0 ? tr("overlay.pickerSelectTitle") : tr("overlay.pickerVerifyTitle"),
          }),
        ]),
        closeBtn,
      ]),
    ]);

    if (picker.error) {
      card.append(el("p", { class: "gc-connector-picker-sub", style: "color:var(--warn);", text: picker.error }));
    } else {
      card.append(
        el("p", {
          class: "gc-connector-picker-sub",
          text: tr("overlay.pickerDesc"),
        })
      );
    }

    if (picker.candidates.length > 0) {
      const connectors = Array.isArray(state.dashboard?.connectors) ? state.dashboard.connectors : [];
      const projectByConnector = new Map(
        connectors
          .filter((row) => row && typeof row.name === "string" && row.project)
          .map((row) => [row.name.trim().toLowerCase(), row.project])
      );
      const chips = el("div", { class: "gc-connector-chips" });
      for (const name of picker.candidates) {
        const project = projectByConnector.get(String(name).trim().toLowerCase());
        const chipBtn = el("button", {
          type: "button",
          class: "gc-connector-chip",
          "data-connector-choice": name,
          text: project ? `${name} · ${project}` : name,
        });
        chipBtn.addEventListener("click", () => {
          setConnectorName(name);
          triggerActivateConnector(name);
        });
        chips.append(chipBtn);
      }
      card.append(chips);
    }

    const input = el("input", {
      type: "text",
      class: "gc-ws-input",
      value: picker.draft ?? effectiveConnectorName(),
      placeholder: tr("overlay.pickerPlaceholder", { name: defaultConnectorName }),
      "aria-label": tr("overlay.pickerAria"),
      "data-field": "connector-picker-name",
    });
    input.addEventListener("input", () => {
      if (state.connectorPicker) state.connectorPicker.draft = input.value;
    });
    const applyCustom = () => {
      const next = normalizeConnectorName(input.value);
      setConnectorName(next);
      triggerActivateConnector(effectiveConnectorName());
    };
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        applyCustom();
      }
    });
    const confirmBtn = el("button", {
      type: "button",
      class: "gc-btn-primary",
      "data-action": "confirm-connector-name",
      text: tr("overlay.pickerSaveActivate"),
    });
    confirmBtn.addEventListener("click", applyCustom);
    card.append(el("div", { class: "gc-connector-inline-form" }, [input, confirmBtn]));
    return card;
  }

  function isTypingInNoteInput() {
    const activeEl = topRoot.getRootNode?.()?.activeElement;
    return activeEl?.getAttribute?.("data-gc-note-input") === "1";
  }

  function renderConnectorBoundSwitchNotice() {
    if (!state.connectorBoundSwitchNotice) return null;
    const notice = state.connectorBoundSwitchNotice;
    const noticeActs = [];
    if (notice.targetConnectorName) {
      const activateTargetBtn = el("button", {
        type: "button",
        class: "gc-btn-primary",
        "data-action": "activate-target-connector",
        "data-connector-name": notice.targetConnectorName,
        text: tr("overlay.connectorBoundSwitchAction", { name: notice.targetConnectorName }),
      });
      activateTargetBtn.addEventListener("click", async () => {
        state.connectorBoundSwitchNotice = null;
        renderTop();
        await triggerActivateConnector(notice.targetConnectorName);
      });
      noticeActs.push(activateTargetBtn);
    }
    const dismissNoticeBtn = el("button", {
      type: "button",
      class: "gc-btn-ghost",
      "data-action": "dismiss-connector-notice",
      text: tr("overlay.cancel"),
    });
    dismissNoticeBtn.addEventListener("click", () => {
      state.connectorBoundSwitchNotice = null;
      renderTop();
    });
    noticeActs.push(dismissNoticeBtn);
    return el("div", { class: "gc-connector-notice", "data-role": "connector-bound-switch-notice" }, [
      el("div", {
        text: tr("overlay.connectorBoundSwitchNotice", { bound: notice.boundConnectorName || notice.boundProjectId }),
      }),
      !notice.targetConnectorName
        ? el("div", { text: tr("overlay.connectorBoundNoTarget", { target: notice.targetProjectId }) })
        : null,
      el("div", { class: "gc-connector-notice-acts" }, noticeActs),
    ]);
  }

  function renderTop() {
    const activeEl = topRoot.getRootNode?.()?.activeElement;
    const keepNoteFocus = activeEl?.getAttribute?.("data-gc-note-input") === "1";
    const activeDataField = !keepNoteFocus ? activeEl?.getAttribute?.("data-field") : "";
    const keepFieldSelector = keepNoteFocus
      ? '[data-gc-note-input="1"]'
      : activeDataField && /^[a-zA-Z0-9_-]+$/.test(activeDataField)
        ? `[data-field="${activeDataField}"]`
        : "";
    const selStart = keepFieldSelector ? activeEl.selectionStart : null;
    const selEnd = keepFieldSelector ? activeEl.selectionEnd : null;

    const stack = el("div", { class: "gc-stack" });
    if (state.toast) {
      stack.append(el("div", { class: "gc-toast", "data-tone": state.toast.tone, text: state.toast.text }));
    }
    const pickerNode = renderConnectorPickerCard();
    if (pickerNode) stack.append(pickerNode);
    const drawerNode = renderDrawer();
    if (drawerNode) stack.append(drawerNode);
    if (state.drawerTab !== "settings") {
      const floatingBoundNotice = renderConnectorBoundSwitchNotice();
      if (floatingBoundNotice) stack.append(floatingBoundNotice);
    }
    const approvalNode = renderApprovalCard();
    if (approvalNode) {
      stack.append(approvalNode);
    } else {
      const webNode = renderWebConsentCard();
      if (webNode) stack.append(webNode);
    }

    // 用户正在插话输入框打字或使用输入法组词时，若无审批/提示/弹窗抢占，原地仅刷新插话列表而不销毁 textarea
    if (
      keepNoteFocus &&
      state.drawerTab === "notes" &&
      !state.noteSubmitting &&
      !state.toast &&
      !pickerNode &&
      !approvalNode &&
      !stack.querySelector(".gc-web-card")
    ) {
      const curWrap = topRoot.querySelector(".gc-notes-wrap");
      const nextWrap = stack.querySelector(".gc-notes-wrap");
      if (curWrap && nextWrap) {
        const curList = curWrap.querySelector(".gc-notes-list, .gc-empty");
        const nextList = nextWrap.querySelector(".gc-notes-list, .gc-empty");
        if (curList && nextList) {
          curList.replaceWith(nextList);
        } else if (!curList && nextList) {
          curWrap.append(nextList);
        }
        return;
      }
    }

    topRoot.replaceChildren(stack);
    if (keepFieldSelector) {
      const nextInput = topRoot.querySelector(keepFieldSelector);
      if (nextInput && !nextInput.disabled) {
        nextInput.focus?.();
        if (selStart !== null && selEnd !== null && typeof nextInput.setSelectionRange === "function") {
          try {
            nextInput.setSelectionRange(selStart, selEnd);
          } catch {}
        }
      }
    }
  }

  function formatLiveCallLabel(action, summary = "") {
    const base = action ? formatAction(action) : tr("overlay.mcpCalling");
    const clean = String(summary || "").replace(/\s+/g, " ").trim();
    if (!clean) return base;
    if (clean === base || clean === action) return base;
    if (action && clean.startsWith(`${action} · `)) {
      const tail = clean.slice(action.length + 3).trim();
      return tail ? `${base} · ${tail}` : base;
    }
    if (clean.startsWith(`${base} · `)) return clean;
    return `${base} · ${clean}`;
  }

  const RECENT_CALL_FADE_MS = 1200;

  function isCurrentSessionItem(item) {
    return !item?.sessionPath || item.sessionPath === (location.pathname || "/");
  }

  function getLegacyRunningApproval() {
    // 新版以 activeCalls 为准；全局审批队列可能没有会话路径。
    if (Array.isArray(state.dashboard?.activeCalls)) return null;
    return state.approvals.find((item) => item.status === "running" && isCurrentSessionItem(item));
  }

  function triggerRecentMcpGlow(action, risk = "normal", durationMs = 4800, summary = "", sessionPath = null) {
    const now = Date.now();
    const fadeMs = Math.min(RECENT_CALL_FADE_MS, Math.max(400, Math.floor(durationMs * 0.35)));
    const fadeAt = now + Math.max(800, durationMs - fadeMs);
    const until = fadeAt + fadeMs;
    state.recentMcpCall = {
      action,
      risk,
      summary: String(summary || "").trim(),
      sessionPath,
      fadeAt,
      fadeMs,
      until,
    };
    clearTimeout(recentCallFadeTimer);
    clearTimeout(recentCallTimer);
    recentCallFadeTimer = setTimeout(() => {
      if (state.recentMcpCall && Date.now() >= state.recentMcpCall.fadeAt && Date.now() < state.recentMcpCall.until) {
        renderBottom();
      }
    }, Math.max(0, fadeAt - now) + 20);
    recentCallTimer = setTimeout(() => {
      if (state.recentMcpCall && Date.now() >= state.recentMcpCall.until) {
        state.recentMcpCall = null;
        renderBottom();
      }
    }, Math.max(0, until - now) + 60);
  }

  function noteMcpActivity() {
    state.lastMcpActivityAt = Date.now();
  }

  function noteDomMcpActivity() {
    state.lastMcpActivityAt = Date.now();
    if (!state.turnSettled) state.turnUsedMcp = true;
  }

  function isGeminiGenerating(doc) {
    const buttons = doc?.querySelectorAll ? doc.querySelectorAll("button") : [];
    for (const btn of buttons) {
      const aria = String(btn.getAttribute?.("aria-label") || "");
      if (/stop/i.test(aria) || aria.includes("停止")) {
        const rect = btn.getBoundingClientRect?.();
        if (rect && isVisibleRect(rect, 8, 8)) return true;
      }
    }
    const responses = doc?.querySelectorAll ? doc.querySelectorAll("model-response") : [];
    for (const resp of responses) {
      if (resp.getAttribute?.("aria-busy") === "true") {
        const rect = resp.getBoundingClientRect?.();
        if (rect && isVisibleRect(rect, 8, 8)) return true;
      }
    }
    return false;
  }

  function scanDomMcpActivity() {
    if (transport.mode !== "extension") return false;
    const generating = isGeminiGenerating(document);
    let calling = false;
    if (generating) {
      const responses = document.querySelectorAll("model-response");
      const lastResp = responses[responses.length - 1];
      if (lastResp) {
        const keywords = ["gemini bridge"];
        for (const conn of state.dashboard?.connections ?? []) {
          const lbl = (conn?.label || "").trim().toLowerCase();
          if (lbl.length >= 3 && !keywords.includes(lbl)) keywords.push(lbl);
        }
        const spinners = lastResp.querySelectorAll(
          'remy-tool-call, [class*="tool-call"], [class*="extension-call"], mat-progress-spinner, mat-progress-bar, [role="progressbar"]'
        );
        for (const sp of spinners) {
          if (topHost.contains(sp) || bottomHost.contains(sp)) continue;
          const r = sp.getBoundingClientRect();
          if (!isVisibleRect(r, 8, 8)) continue;
          if (sp.tagName.toLowerCase().startsWith("remy-")) {
            calling = true;
            break;
          }
          let cur = sp;
          for (let d = 0; d < 4 && cur && cur !== lastResp; d++) {
            const txt = (cur.textContent || "").trim().toLowerCase();
            if (txt.length > 0 && txt.length <= 280 && keywords.some((k) => txt.includes(k))) {
              calling = true;
              break;
            }
            cur = cur.parentElement;
          }
          if (calling) break;
        }
      }
    }
    if (calling !== state.domMcpCalling) {
      state.domMcpCalling = calling;
      renderBottom();
    }
    if (calling) noteDomMcpActivity();
    return generating || calling;
  }

  const AUTO_CONTINUE_SETTLE_MS = 1200;

  function getChatUserTurns(doc) {
    if (!doc?.querySelectorAll) return [];
    const primary = [...doc.querySelectorAll("user-query")];
    if (primary.length > 0) return primary;
    return [...doc.querySelectorAll('[data-message-author-role="user"]')];
  }

  function findLastModelReplyText(doc) {
    if (!doc?.querySelectorAll) return "";
    const replies = [...doc.querySelectorAll("model-response")];
    if (replies.length === 0) return "";
    return String(replies[replies.length - 1]?.textContent || "").trim();
  }

  function hasBlockingDialog(doc) {
    if (!doc?.querySelectorAll) return false;
    for (const node of doc.querySelectorAll("dialog")) {
      if (node.hasAttribute?.("open")) return true;
    }
    for (const sel of ['[role="dialog"]', '[role="alertdialog"]', '[aria-modal="true"]']) {
      for (const node of doc.querySelectorAll(sel)) {
        if (isVisibleRect(node.getBoundingClientRect?.(), 40, 30)) return true;
      }
    }
    return false;
  }

  function findAutoContinueSendButton(doc, pillEl) {
    const scopes = pillEl && pillEl.isConnected ? [pillEl, doc] : [doc];
    for (const scope of scopes) {
      const buttons = scope?.querySelectorAll ? scope.querySelectorAll("button") : [];
      for (const btn of buttons) {
        if (btn.closest?.("[data-gemini-connect-host]")) continue;
        const aria = String(btn.getAttribute?.("aria-label") || "").trim();
        const testId = String(btn.getAttribute?.("data-test-id") || "");
        const cls = String(btn.className || "");
        const label = `${aria} ${String(btn.textContent || "").trim()}`.toLowerCase();
        const isSend =
          /^(?:send|发送)(?:\s*(?:message|消息))?$/i.test(aria) ||
          testId === "send-button" ||
          /\bsend-button\b/.test(cls) ||
          (label.includes("send") && !label.includes("feedback"));
        if (!isSend) continue;
        if (btn.disabled || btn.getAttribute?.("aria-disabled") === "true") continue;
        const rect = btn.getBoundingClientRect?.();
        if (rect && rect.width === 0 && rect.height === 0 && !btn.hasAttribute?.("data-gc-test-visible")) {
          continue;
        }
        return btn;
      }
    }
    return null;
  }

  function rollbackAutoContinueDraft(editor, chatPath, text, connName = "") {
    if (destroyed || (location.pathname || "/") !== chatPath) return;
    const liveEditor =
      findComposerEditor(document, cachedFound?.pill || findComposerPill(document)?.pill || null) || editor;
    if (!liveEditor) return;
    const current = getEditorPlainText(liveEditor).replace(/[\u200b-\u200d\ufeff]/g, "");
    const hasOurText = Boolean(text) && current.includes(text);
    const hasOurConnector = Boolean(connName) && hasConnectorMentionInEditor(liveEditor, connName);
    if (!hasOurText && !hasOurConnector) return;
    clearEditorContent(liveEditor, document);
  }

  async function sendAutoContinueMessage(text) {
    const chatPath = location.pathname || "/";
    if (state.autoContinueSending) return false;
    const pillEl = cachedFound?.pill || findComposerPill(document)?.pill || null;
    let editor = findComposerEditor(document, pillEl);
    if (!editor) return false;
    const initialDraft = getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "");
    if (initialDraft.trim().length > 0) return false;
    state.autoContinueSending = true;
    let connName = "";
    let attempted = false;
    try {
      connName = effectiveConnectorName();
      if (connName) {
        const res = await activateGeminiConnector({ doc: document, pillEl, targetName: connName });
        if (res?.status !== "activated" && res?.status !== "already_active") return false;
        attempted = true;
      }
      if (destroyed || (location.pathname || "/") !== chatPath) return false;
      const pillNow = cachedFound?.pill || findComposerPill(document)?.pill || pillEl;
      editor = findComposerEditor(document, pillNow) || editor;
      if (!editor) return false;
      restoreEditorDraftText(editor, document, text, { afterChip: true });
      attempted = true;
      const drafted = getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "");
      if (!drafted.includes(text)) {
        rollbackAutoContinueDraft(editor, chatPath, text, connName);
        return false;
      }
      let sendBtn = null;
      const deadline = Date.now() + 1800;
      while (Date.now() < deadline) {
        if (destroyed || (location.pathname || "/") !== chatPath) return false;
        const pillWait = cachedFound?.pill || findComposerPill(document)?.pill || pillNow;
        sendBtn = findAutoContinueSendButton(document, pillWait);
        if (sendBtn) break;
        await new Promise((resolve) => setTimeout(resolve, 60));
      }
      if (!sendBtn) {
        rollbackAutoContinueDraft(editor, chatPath, text, connName);
        return false;
      }
      const beforeUserCount = getChatUserTurns(document).length;
      dispatchSafeClick(sendBtn);
      const verifyDeadline = Date.now() + 2500;
      while (Date.now() < verifyDeadline) {
        if (destroyed || (location.pathname || "/") !== chatPath) return false;
        const livePill = cachedFound?.pill || findComposerPill(document)?.pill || null;
        const liveEditor = findComposerEditor(document, livePill) || editor;
        const draftNow = getEditorPlainText(liveEditor).replace(/[\u200b-\u200d\ufeff]/g, "");
        if (
          getChatUserTurns(document).length > beforeUserCount ||
          draftNow.trim().length === 0 ||
          isGeminiGenerating(document)
        ) {
          return true;
        }
        await new Promise((resolve) => setTimeout(resolve, 80));
      }
      rollbackAutoContinueDraft(editor, chatPath, text, connName);
      return false;
    } catch {
      if (attempted) rollbackAutoContinueDraft(editor, chatPath, text, connName);
      return false;
    } finally {
      setTimeout(() => {
        state.autoContinueSending = false;
      }, 900);
    }
  }

  function resetAutoContinueChain(path = location.pathname || "/") {
    if (path) state.autoContinueCounts.delete(path);
  }

  function scheduleAutoContinueCheck() {
    clearTimeout(state.autoContinueTimer);
    state.autoContinueTimer = setTimeout(() => {
      state.autoContinueTimer = null;
      evaluateAutoContinue().catch(() => {});
    }, AUTO_CONTINUE_SETTLE_MS);
  }

  function syncAutoContinueWatch() {
    if (destroyed) return;
    const generating = isGeminiGenerating(document);
    const userCount = getChatUserTurns(document).length;
    if (generating) {
      if (!state.turnGenerating) {
        state.turnGenerating = true;
        const sameTurn =
          state.turnSawGenerating &&
          userCount === state.turnUserCount &&
          state.turnEndedAt > 0 &&
          Date.now() - state.turnEndedAt < 20000 &&
          !state.turnSettled;
        if (!sameTurn) {
          state.turnSawGenerating = true;
          state.turnUserCount = userCount;
          state.turnStartWall = Date.now();
          state.turnEndedAt = 0;
          state.turnUsedMcp = Boolean(state.domMcpCalling);
          state.turnAutoAttempts = 0;
          state.turnSettled = false;
        }
        clearTimeout(state.autoContinueTimer);
        state.autoContinueTimer = null;
      }
      if (state.domMcpCalling) state.turnUsedMcp = true;
      return;
    }
    if (state.turnGenerating) {
      state.turnGenerating = false;
      state.turnEndedAt = Date.now();
      if (state.domMcpCalling) state.turnUsedMcp = true;
      scheduleAutoContinueCheck();
      return;
    }
    if (!state.turnSettled && !state.autoContinueTimer && !state.autoContinueSending) {
      scheduleAutoContinueCheck();
    }
  }

  async function evaluateAutoContinue() {
    if (destroyed) return;
    const chatPath = location.pathname || "/";
    if (!/^\/(?:u\/\d+\/)?app\/[\w-]+\/?$/.test(chatPath)) {
      state.turnSettled = true;
      return;
    }
    const { enabled, max } = resolveAutoContinuePolicy(state.dashboard);
    if (!enabled) {
      state.turnSettled = true;
      return;
    }
    const userTurns = getChatUserTurns(document);
    const lastUserText = userTurns.length ? String(userTurns[userTurns.length - 1]?.textContent || "") : "";
    const delegateChat = /get_pending_task|report_task_done|task_id="gc_/.test(lastUserText);
    const pillEl = cachedFound?.pill || findComposerPill(document)?.pill || null;
    const editor = findComposerEditor(document, pillEl);
    const draftText = editor
      ? getEditorPlainText(editor).replace(/[\u200b-\u200d\ufeff]/g, "")
      : "";
    const blocked =
      state.detectedConsentCards.length > 0 ||
      activeApprovals().length > 0 ||
      hasBlockingDialog(document) ||
      !editor;
    const chatUsesConnector =
      !isHomeUrlPath(chatPath) &&
      (state.activatedChatPaths.has(chatPath) ||
        Boolean(state.connectorDraftActive) ||
        hasSentConnectorInChat(document, effectiveConnectorName()));
    const dashboardMcpEvidence =
      state.lastMcpActivityAt > 0 &&
      state.lastMcpActivityAt >= state.turnStartWall - 1500 &&
      chatUsesConnector;
    const usedMcp = state.turnUsedMcp || dashboardMcpEvidence;
    const cue = detectAutoContinueCue(findLastModelReplyText(document));
    const used = state.autoContinueCounts.get(chatPath) || 0;
    const plan = planAutoContinue({
      enabled,
      max,
      used,
      chatPath,
      generating: isGeminiGenerating(document),
      turnGenerating: state.turnGenerating,
      turnSettled: state.turnSettled,
      sending: state.autoContinueSending,
      blocked,
      delegateChat,
      draftText,
      usedMcp,
      cue,
      attempts: state.turnAutoAttempts,
      maxAttempts: 2,
    });
    if (plan.action === "skip" || plan.action === "wait") return;
    if (plan.action === "settle") {
      state.turnSettled = true;
      return;
    }
    if (plan.action === "limit") {
      state.turnSettled = true;
      showToast(tr("overlay.toastAutoContinueLimit", { max: plan.max }), "info");
      return;
    }
    state.turnSettled = true;
    state.turnAutoAttempts += 1;
    const ok = await sendAutoContinueMessage(plan.prompt);
    if (!ok) {
      showToast(tr("overlay.toastAutoContinueFailed"), "error");
      if (state.turnAutoAttempts < 2 && !destroyed) {
        state.turnSettled = false;
        if (!state.autoContinueTimer) scheduleAutoContinueCheck();
      }
      return;
    }
    state.autoContinueCounts.set(chatPath, used + 1);
    if (state.autoContinueCounts.size > 50) {
      for (const key of state.autoContinueCounts.keys()) {
        if (key !== chatPath) {
          state.autoContinueCounts.delete(key);
          break;
        }
      }
    }
    showToast(tr("overlay.toastAutoContinued", { count: used + 1, max: plan.max }), "ok");
  }

  async function updateAutoContinueConfig(patch) {
    if (state.autoContinueConfigBusy) return;
    if (typeof transport.updateConfig !== "function") {
      showToast(tr("overlay.toastAutoContinueFailed"), "error");
      return;
    }
    const payload = {};
    if (patch.auto_continue !== undefined) payload.auto_continue = Boolean(patch.auto_continue);
    if (patch.auto_continue_max !== undefined) {
      const nextMax = Number(patch.auto_continue_max);
      if (!Number.isInteger(nextMax) || nextMax < 1 || nextMax > 20) return;
      payload.auto_continue_max = nextMax;
    }
    if (Object.keys(payload).length === 0) return;
    state.autoContinueConfigBusy = true;
    try {
      const res = await transport.updateConfig(payload);
      if (state.dashboard) {
        if (payload.auto_continue !== undefined) {
          state.dashboard.autoContinue =
            typeof res?.autoContinue === "boolean" ? res.autoContinue : payload.auto_continue;
        }
        if (payload.auto_continue_max !== undefined) {
          const savedMax = Number(res?.autoContinueMax);
          state.dashboard.autoContinueMax = Number.isFinite(savedMax)
            ? Math.min(20, Math.max(1, Math.trunc(savedMax)))
            : payload.auto_continue_max;
        }
      }
      showToast(tr("overlay.toastAutoContinueSaved"), "ok");
    } catch (err) {
      showToast(err?.message || tr("overlay.toastAutoContinueFailed"), "error");
    } finally {
      state.autoContinueConfigBusy = false;
      renderTop();
      renderBottom();
    }
  }

  function getActiveMcpSignal() {
    const dash = state.dashboard;
    // 1) 后端若直接上报正在进行中的调用列表（向前兼容）
    const activeCalls = Array.isArray(dash?.activeCalls)
      ? dash.activeCalls.filter((call) => call && isCurrentSessionItem(call))
      : [];
    if (activeCalls.length > 0) {
      const stoppable = activeCalls.find((call) => call.stoppable && call.id);
      const first = stoppable || activeCalls[0];
      const act = first?.action || first?.tool || "";
      return {
        active: true,
        mode: "running",
        risk: isHighRiskItem({ action: act, risk: first?.risk }) ? "high" : "normal",
        label: formatLiveCallLabel(act, first?.summary || first?.command || ""),
        stopCallId: stoppable ? stoppable.id : null,
      };
    }

    // 2) 本机审批队列中正在执行
    const runningApp = getLegacyRunningApproval();
    if (runningApp) {
      const appDetail =
        runningApp.command ||
        (Array.isArray(runningApp.targets) && runningApp.targets[0] ? String(runningApp.targets[0]) : "");
      return {
        active: true,
        mode: "running",
        risk: isHighRiskItem(runningApp) ? "high" : "normal",
        label: formatLiveCallLabel(runningApp.action, appDetail),
      };
    }

    // 3) 网页 DOM 检测到当前回答正在调我方 MCP 工具
    if (state.domMcpCalling) {
      return {
        active: true,
        mode: "running",
        risk: "normal",
        label: tr("overlay.mcpCalling"),
      };
    }

    // 4) 待确认的本机审批或网页确认卡（与上方确认卡片同步转速和相位）
    const pendingApp = state.approvals.find((a) => a.status === "pending");
    if (pendingApp) {
      return {
        active: true,
        mode: "pending",
        risk: isHighRiskItem(pendingApp) ? "high" : "normal",
        label: null,
      };
    }
    if (state.detectedConsentCards.length > 0) {
      const hasRisky = state.detectedConsentCards.some((c) => c.risky);
      return {
        active: true,
        mode: "pending",
        risk: hasRisky ? "high" : "normal",
        label: null,
      };
    }

    // 5) 自动放行的近期 MCP 调用余韵脉冲（保持数秒后平滑渐隐消失）
    if (state.recentMcpCall && isCurrentSessionItem(state.recentMcpCall) && Date.now() < state.recentMcpCall.until) {
      const now = Date.now();
      const fading = Number.isFinite(state.recentMcpCall.fadeAt) && now >= state.recentMcpCall.fadeAt;
      const fadeElapsedMs = fading ? Math.max(0, now - state.recentMcpCall.fadeAt) : 0;
      return {
        active: true,
        mode: "running",
        risk: state.recentMcpCall.risk || "normal",
        label: formatLiveCallLabel(state.recentMcpCall.action, state.recentMcpCall.summary),
        fading,
        fadeElapsedMs,
      };
    }
    const latestAct = state.activities[0];
    if (!Array.isArray(dash?.activeCalls) && latestAct?.status === "running" && isCurrentSessionItem(latestAct)) {
      const ageMs = latestAct.createdAt ? Date.now() - Date.parse(latestAct.createdAt) : 0;
      if (!Number.isFinite(ageMs) || ageMs < 5 * 60 * 1000) {
        return {
          active: true,
          mode: "running",
          risk: isHighRiskItem(latestAct) ? "high" : "normal",
          label: formatLiveCallLabel(latestAct.action, latestAct.summary),
        };
      }
    }

    // 6) 当前会话或输入框处于「已激活」状态：外圈流光持续轻柔流转（未激活则不转；真正调用工具时上方分支自动加速）
    if (isConnectorActiveNow()) {
      return {
        active: true,
        mode: "pending",
        risk: "normal",
        label: null,
        passiveGlow: true,
      };
    }

    return { active: false, mode: "idle", risk: "normal", label: null };
  }

  function renderBottom(skipSync = false) {
    const dash = state.dashboard;
    const svcState = state.transportError
      ? "error"
      : !dash
        ? "loading"
        : dash.service?.state === "ready"
          ? "ready"
          : "offline";

    const active = activeApprovals();
    const mcpSignal = getActiveMcpSignal();
    const hasPoppedCard = Boolean(
      state.drawerTab ||
        state.connectorPicker ||
        (active.length > 0 && !state.cardMinimized) ||
        (state.detectedConsentCards.length > 0 && !state.webCardMinimized)
    );
    const dotState =
      svcState === "ready" && mcpSignal.active
        ? mcpSignal.risk === "high"
          ? "calling-high"
          : hasPoppedCard
            ? "calling-paused"
            : "calling"
        : svcState;

    const islandMode = !cachedFound?.explicit;
    const hasUrgentIslandActivity = Boolean(
      (mcpSignal.active && !mcpSignal.passiveGlow) ||
        active.length > 0 ||
        state.detectedConsentCards.length > 0 ||
        state.drawerTab ||
        state.connectorPicker
    );
    const islandCompact = Boolean(islandMode && !state.islandExpanded && !hasUrgentIslandActivity);
    const dotAbsorbing = Boolean(state.dotAbsorbUntil && performance.now() < state.dotAbsorbUntil);
    const statusDotEl = el("span", {
      class: "gc-dot",
      "data-s": dotState,
      "data-absorb": dotAbsorbing ? "true" : null,
    });
    const statusMark = transport.iconUrl
      ? el("span", { class: "gc-status-mark" }, [
          el("img", { src: transport.iconUrl, alt: "", draggable: "false" }),
          statusDotEl,
        ])
      : statusDotEl;
    const statusTextEl =
      svcState === "offline"
        ? el("span", { style: "color:var(--warn);font-weight:450;", text: tr("overlay.barOffline") })
        : svcState === "error"
          ? el("span", { style: "color:var(--danger);font-weight:450;", text: tr("overlay.barDisconnected") })
          : null;

    const midExtras = [];
    if (mcpSignal.active && mcpSignal.label) {
      const livePill = el(
        "span",
        {
          class: "gc-bar-live",
          "data-action": "open-records-live",
          "data-risk": mcpSignal.risk,
          "data-fading": mcpSignal.fading ? "true" : null,
          title: mcpSignal.fading
            ? tr("overlay.barDoneHint", { label: mcpSignal.label })
            : tr("overlay.barCallingHint", { label: mcpSignal.label }),
        },
        [el("span", { class: "gc-bar-live-text", text: mcpSignal.label })]
      );
      if (mcpSignal.fading && Number.isFinite(mcpSignal.fadeElapsedMs)) {
        livePill.style.animationDelay = `-${(mcpSignal.fadeElapsedMs / 1000).toFixed(3)}s`;
      }
      if (mcpSignal.stopCallId && typeof transport.stopCall === "function") {
        const stopping = state.stoppingCallIds.has(mcpSignal.stopCallId);
        const stopBtn = el(
          "button",
          {
            type: "button",
            class: "gc-stop-pill",
            disabled: stopping,
            "data-call-id": mcpSignal.stopCallId,
            title: stopping ? tr("overlay.barStoppingCmd") : tr("overlay.barStopCmd"),
            "aria-label": stopping ? tr("overlay.barStoppingShort") : tr("overlay.barStopCmd"),
          },
          stopping
            ? [el("span", { text: "…" })]
            : [el("span", { class: "gc-stop-sq", "aria-hidden": "true" })]
        );
        stopBtn.addEventListener("click", () => submitStopCall(mcpSignal.stopCallId));
        midExtras.push(
          el("span", { class: "gc-bar-live-group", "data-risk": mcpSignal.risk }, [livePill, stopBtn])
        );
      } else {
        midExtras.push(livePill);
      }
    }

    const needsPair = svcState === "ready" && needsRemotePairing(dash);

    if (svcState === "ready" && !needsPair && !(mcpSignal.active && mcpSignal.label)) {
      const defaultProj = dash?.projects?.find((p) => p.isDefault) || dash?.projects?.[0];
      if (defaultProj?.id) {
        const wsBtn = el("button", {
          type: "button",
          class: "gc-bar-ws",
          "data-action": "open-settings-workspace",
          "data-default-project": defaultProj.id,
          title: tr("overlay.barWorkspaceTitle", { id: defaultProj.id }),
          text: defaultProj.id,
        });
        wsBtn.addEventListener("click", () => openOrToggleDrawer("settings"));
        midExtras.push(wsBtn);
      }
    }

    if (svcState === "error" || svcState === "offline" || needsPair) {
      const guideBtn = el(
        "button",
        {
          type: "button",
          class: "gc-bar-btn",
          "data-tone": "cobalt",
          "data-active": String(state.drawerTab === "setup"),
        },
        [svgIcon("terminal", 12), el("span", { text: needsPair ? tr("overlay.barPairGemini") : tr("overlay.barConnectLocal") })]
      );
      guideBtn.addEventListener("click", () => openOrToggleDrawer("setup"));
      midExtras.push(el("span", { class: "gc-bar-sep", "aria-hidden": "true" }), guideBtn);
    }

    if (active.length > 0) {
      const pendingBtn = el("button", {
        type: "button",
        class: "gc-bar-btn",
        "data-tone": "cobalt",
        text: tr("overlay.barPendingCount", { count: active.length }),
      });
      pendingBtn.addEventListener("click", () => {
        state.cardMinimized = !state.cardMinimized;
        renderAll();
      });
      midExtras.push(pendingBtn);
    }

    if (state.detectedConsentCards.length > 0) {
      const count = state.detectedConsentCards.length;
      const consentChip = el("button", {
        type: "button",
        class: "gc-bar-btn",
        "data-tone": "warn",
        text: count > 1 ? tr("overlay.barWebConsentCount", { count }) : tr("overlay.webConsentBadge"),
      });
      consentChip.addEventListener("click", () => {
        if (state.drawerTab) {
          state.drawerTab = null;
          state.webCardMinimized = false;
        } else {
          state.webCardMinimized = !state.webCardMinimized;
        }
        renderTop();
        renderBottom();
      });
      midExtras.push(consentChip);
    }

    const right = el("div", { class: "gc-bar-right" });
    if (svcState === "ready" && !needsPair) {
      const isActivated = isConnectorActiveNow();
      const targetConnName =
        isActivated && state.activeDraftConnectorName
          ? state.activeDraftConnectorName
          : effectiveConnectorName();
      const compactActivated = isActivated && !state.activatingConnector;
      const morphElapsed = state.activateMorph
        ? Math.max(0, performance.now() - state.activateMorph.startedAt)
        : Infinity;
      const isMorphing = Boolean(compactActivated && state.activateMorph && morphElapsed < state.activateMorph.durationMs);
      let activateContent;
      if (isMorphing) {
        const delayStr = `-${(morphElapsed / 1000).toFixed(3)}s`;
        const plugWrap = el("span", { class: "gc-act-plug", "aria-hidden": "true" }, [svgIcon("plug", 13)]);
        plugWrap.style.animationDelay = delayStr;
        const dotEl = el("span", { class: "gc-act-dot", "aria-hidden": "true" });
        dotEl.style.animationDelay = delayStr;
        const checkSvg = svgIcon("check", 13);
        const checkPath = checkSvg.querySelector?.("path");
        if (checkPath) checkPath.style.animationDelay = delayStr;
        const checkWrap = el("span", { class: "gc-act-check", "aria-hidden": "true" }, [checkSvg]);
        checkWrap.style.animationDelay = delayStr;
        activateContent = [el("span", { class: "gc-act-morph" }, [plugWrap, dotEl, checkWrap])];
      } else if (compactActivated) {
        activateContent = [svgIcon("check", 13)];
      } else {
        activateContent = [
          svgIcon(isActivated ? "check" : "plug", 13),
          el("span", { text: state.activatingConnector ? tr("overlay.barActivating") : tr("overlay.barActivate") }),
        ];
      }
      const activateBtn = el(
        "button",
        {
          type: "button",
          class: compactActivated ? "gc-bar-btn gc-bar-icon-btn" : "gc-bar-btn",
          "data-action": "activate-connector",
          "data-tone": isActivated ? "ok" : "cobalt",
          "data-activated": String(isActivated),
          "data-morphing": isMorphing ? "true" : null,
          disabled: state.activatingConnector,
          title: isActivated
            ? tr("overlay.barActivatedTitle", { name: targetConnName })
            : tr("overlay.barAttachTitle", { name: targetConnName }),
          "aria-label": isActivated ? tr("overlay.barDeactivateAria", { name: targetConnName }) : tr("overlay.barActivateAria", { name: targetConnName }),
        },
        activateContent
      );
      if (isMorphing) {
        activateBtn.style.animationDelay = `-${(morphElapsed / 1000).toFixed(3)}s`;
      }
      activateBtn.addEventListener("click", () => {
        if (isConnectorActiveNow()) triggerDeactivateConnector();
        else triggerActivateConnector();
      });
      right.append(activateBtn);

      if (dash?.capabilities?.localSkills && state.selectedConnectionId && typeof transport.enabledSkills === "function") {
        const skillsBtn = el("button", {
          type: "button", class: "gc-bar-btn gc-bar-icon-btn", "data-action": "open-skills",
          "data-active": String(state.drawerTab === "skills"), title: tr("nav.skills"), "aria-label": tr("nav.skills"),
        }, [svgIcon("spark", 14)]);
        skillsBtn.addEventListener("click", () => openOrToggleDrawer("skills"));
        right.append(skillsBtn);
      }

      if (typeof transport.enqueueNote === "function") {
        const queuedNotes = (Array.isArray(dash?.ownerNotes) ? dash.ownerNotes : []).filter((n) => n.status === "queued");
        const hasQueuedSteer = queuedNotes.some((n) => n.mode === "steer");
        const shownNoteCount = syncNoteCountDisplay(queuedNotes.length, hasQueuedSteer);
        const countTicking = Boolean(
          shownNoteCount > 0 && state.noteCountTickAt && performance.now() - state.noteCountTickAt < 300
        );
        const noteTone =
          hasQueuedSteer || (shownNoteCount > 0 && state.noteCountTone === "warn")
            ? "warn"
            : shownNoteCount > 0
              ? "cobalt"
              : null;
        const notesBtn = el(
          "button",
          {
            type: "button",
            class: "gc-bar-btn gc-bar-icon-btn",
            "data-action": "open-notes",
            "data-active": String(state.drawerTab === "notes"),
            "data-tone": noteTone,
            "aria-label": shownNoteCount > 0 ? tr("overlay.barNotesAriaCount", { count: shownNoteCount }) : tr("overlay.drawerNotes"),
            title:
              shownNoteCount > 0
                ? tr("overlay.barNotesTitleCount", { count: shownNoteCount })
                : tr("overlay.barNotesTitle"),
          },
          shownNoteCount > 0
            ? [
                svgIcon("message", 13),
                el("span", {
                  class: "gc-bar-count",
                  "data-tick": countTicking ? "true" : null,
                  text: String(shownNoteCount),
                }),
              ]
            : [svgIcon("message", 13)]
        );
        notesBtn.addEventListener("click", () => openOrToggleDrawer("notes"));
        right.append(notesBtn);
      }

      if (
        dash?.capabilities?.fileCards === true ||
        typeof transport.resolveFileCard === "function" ||
        typeof transport.setFileCardsEnabled === "function"
      ) {
        const fcOn = Boolean(state.fileCardsEnabled);
        const fcBtn = el(
          "button",
          {
            type: "button",
            class: "gc-bar-btn gc-bar-icon-btn",
            "data-action": "toggle-file-cards",
            "data-enabled": String(fcOn),
            "data-tone": fcOn ? "cobalt" : null,
            "aria-pressed": String(fcOn),
            "aria-label": tr("overlay.barFileCardsAria"),
            title: fcOn ? tr("overlay.barFileCardsOnTitle") : tr("overlay.barFileCardsOffTitle"),
          },
          [svgIcon("file", 13)]
        );
        fcBtn.addEventListener("click", () => setFileCardsEnabled(!state.fileCardsEnabled, { notify: true }));
        right.append(fcBtn);
      }

      // 唯一的权限与项目设置入口：用语义图标 + 色彩表达权限状态，文字仅保留项目名
      let settingsLabel = tr("overlay.barSettings");
      let settingsIcon = "sliders";
      let settingsTone = null;
      let settingsTitle = tr("overlay.barSettingsTitle");
      if (state.selectedProjectId && dash) {
        const proj = dash.projects.find((p) => p.id === state.selectedProjectId);
        const summary = describePolicySummary(state.policyBaseline || state.policyDraft, proj, dash.plugins ?? []);
        settingsLabel = state.selectedProjectId;
        if (summary.mode === "auto") {
          settingsTone = "auto";
          settingsIcon = "bolt";
        } else if (summary.elevated) {
          settingsTone = "auto";
          settingsIcon = "sliders";
        } else if (summary.mode === "approve") {
          settingsIcon = "shield";
        }
        const modeDesc = summary.detail || summary.barLabel;
        settingsTitle = modeDesc ? `${state.selectedProjectId} · ${modeDesc}` : state.selectedProjectId;
      } else if (dash && dash.projects.length === 0 && canAddWorkspace(dash)) {
        settingsLabel = tr("overlay.addWorkspaceBtn");
        settingsTitle = tr("overlay.barAddFirstWsTitle");
      }
      const hasUpdateDot = hasPendingUpdateBanner();
      if (hasUpdateDot) {
        const latestLabel = state.updateInfo?.latestTag || `v${state.updateInfo?.latestVersion}`;
        settingsTitle = tr("overlay.barUpdateSuffix", { title: settingsTitle, tag: latestLabel });
      }
      const settingsBtn = el(
        "button",
        {
          type: "button",
          class: "gc-bar-btn",
          "data-action": "open-settings",
          "data-active": String(state.drawerTab === "settings"),
          "data-tone": settingsTone,
          "data-has-update": hasUpdateDot ? "true" : null,
          title: settingsTitle,
          "aria-label": settingsTitle,
        },
        [
          svgIcon(settingsIcon, 13),
          el("span", { class: "gc-bar-btn-text-cap", text: settingsLabel }),
          hasUpdateDot ? el("span", { class: "gc-update-dot", "aria-hidden": "true" }) : null,
        ]
      );
      settingsBtn.addEventListener("click", () => openOrToggleDrawer("settings"));
      right.append(settingsBtn);
    }

    if (typeof transport.openSidebar === "function") {
      const consoleBtn = el(
        "button",
        {
          type: "button",
          class: "gc-bar-btn gc-bar-icon-btn",
          "data-action": "open-console",
          "aria-label": tr("overlay.barOpenConsoleTitle"),
          title: tr("overlay.barOpenConsoleTitle"),
        },
        [svgIcon("sidebar", 13)]
      );
      consoleBtn.addEventListener("click", () => {
        Promise.resolve(transport.openSidebar()).catch(() => {});
      });
      right.append(consoleBtn);
    }

    let barNode;
    if (islandMode) {
      const brandTitle =
        svcState === "offline"
          ? tr("overlay.islandHintOffline")
          : svcState === "error"
            ? tr("overlay.islandHintDisconnected")
            : tr("overlay.islandHintDefault");
      const brandPill = el("span", { class: "gc-brand-pill", title: brandTitle }, [
        el("span", { text: "Gemini Connect" }),
      ]);
      const extraChildren = [statusMark, statusTextEl, ...midExtras];
      if (right.children.length > 0) {
        extraChildren.push(el("span", { class: "gc-island-sep", "aria-hidden": "true" }), right);
      }
      const islandExtra = el(
        "div",
        {
          class: "gc-island-extra",
          "aria-hidden": String(islandCompact),
        },
        extraChildren
      );
      barNode = el(
        "div",
        {
          class: "gc-bar",
          role: islandCompact ? "button" : null,
          tabindex: islandCompact ? "0" : null,
          "aria-label": islandCompact ? tr("overlay.barAriaCompact") : tr("overlay.barAria"),
          "aria-expanded": String(!islandCompact),
          "data-island": "true",
          "data-island-compact": String(islandCompact),
        },
        [brandPill, islandExtra]
      );
      barNode.addEventListener("click", (ev) => {
        if (barNode.getAttribute("data-island-compact") !== "true") return;
        ev.stopPropagation();
        clearTimeout(islandHoverTimer);
        setIslandExpanded(true);
      });
      barNode.addEventListener("keydown", (ev) => {
        if (barNode.getAttribute("data-island-compact") !== "true") return;
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          ev.stopPropagation();
          clearTimeout(islandHoverTimer);
          setIslandExpanded(true);
        }
      });
    } else {
      const canOpenRecordsFromBar = svcState === "ready" && !needsPair;
      const idleHint =
        canOpenRecordsFromBar && midExtras.length === 0
          ? el("span", { class: "gc-bar-records-hint", "aria-hidden": "true", text: tr("overlay.barRecordsHint") })
          : null;
      const left = el(
        "div",
        {
          class: "gc-bar-left",
          "data-records-trigger": canOpenRecordsFromBar ? "true" : null,
          "data-active": canOpenRecordsFromBar ? String(state.drawerTab === "records") : null,
          role: canOpenRecordsFromBar ? "button" : null,
          tabindex: canOpenRecordsFromBar ? "0" : null,
          title: canOpenRecordsFromBar ? tr("overlay.barRecordsClickTitle") : null,
          "aria-label": canOpenRecordsFromBar ? tr("overlay.viewRecords") : null,
        },
        [
          el("span", { class: "gc-brand-pill" }, [statusMark, statusTextEl]),
          ...midExtras,
          idleHint,
        ]
      );
      if (canOpenRecordsFromBar) {
        left.addEventListener("click", (ev) => {
          if (ev.target?.closest?.("button")) return;
          openOrToggleDrawer("records");
        });
        left.addEventListener("keydown", (ev) => {
          if (ev.target !== left) return;
          if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            openOrToggleDrawer("records");
          }
        });
      }
      const barChildren =
        right.children.length > 0
          ? [left, el("span", { class: "gc-island-sep", "aria-hidden": "true" }), right]
          : [left];
      barNode = el(
        "div",
        {
          class: "gc-bar",
          "data-island": "false",
          "data-island-compact": "false",
        },
        barChildren
      );
    }

    // 光晕三态生命周期：on（柔和点亮） -> fading（1.1s 边旋转边柔和黯淡） -> off（卸载图层零开销）
    let glowPhase = "off";
    let glowMode = "idle";
    let glowRisk = "normal";
    let glowFadeDelay = "0s";
    const nowPerf = performance.now();

    if (mcpSignal.active) {
      if (!state.glowActiveSince) state.glowActiveSince = nowPerf;
      if (state.glowFade) {
        state.glowFade = null;
        clearTimeout(glowFadeTimer);
        glowFadeTimer = null;
      }
      state.lastGlowMeta = { mode: mcpSignal.mode, risk: mcpSignal.risk };
      glowPhase = "on";
      glowMode = mcpSignal.mode;
      glowRisk = mcpSignal.risk;
      const inElapsed = Math.min(340, Math.max(0, nowPerf - state.glowActiveSince));
      glowFadeDelay = `-${(inElapsed / 1000).toFixed(3)}s`;
    } else {
      if (state.glowActiveSince && state.lastGlowMeta) {
        state.glowActiveSince = 0;
        state.glowFade = {
          mode: state.lastGlowMeta.mode,
          risk: state.lastGlowMeta.risk,
          startedAt: nowPerf,
        };
        clearTimeout(glowFadeTimer);
        glowFadeTimer = setTimeout(() => {
          state.glowFade = null;
          state.lastGlowMeta = null;
          glowFadeTimer = null;
          renderBottom();
        }, 1140);
      }
      if (state.glowFade) {
        const fadeElapsed = Math.max(0, nowPerf - state.glowFade.startedAt);
        if (fadeElapsed < 1120) {
          glowPhase = "fading";
          glowMode = state.glowFade.mode;
          glowRisk = state.glowFade.risk;
          glowFadeDelay = `-${(fadeElapsed / 1000).toFixed(3)}s`;
        } else {
          state.glowFade = null;
          state.lastGlowMeta = null;
        }
      }
    }

    const shellChildren = [];
    if (glowPhase !== "off") {
      // 与权限确认卡片共用完全一致的相位同步公式，点亮与黯淡淡出全程不断档
      const durMs = glowMode === "pending" ? 5600 : 3400;
      const orbitDelay = `-${((nowPerf % durMs) / 1000).toFixed(3)}s`;
      const haloOrbit = el("div", { class: "gc-bar-orbit" });
      haloOrbit.style.animationDelay = orbitDelay;
      const ringOrbit = el("div", { class: "gc-bar-orbit" });
      ringOrbit.style.animationDelay = orbitDelay;
      const haloWrap = el("div", { class: "gc-bar-halo", "aria-hidden": "true" }, [haloOrbit]);
      haloWrap.style.animationDelay = glowFadeDelay;
      const ringWrap = el("div", { class: "gc-bar-ring", "aria-hidden": "true" }, [ringOrbit]);
      ringWrap.style.animationDelay = glowFadeDelay;
      if (glowPhase === "fading") {
        barNode.style.animationDelay = glowFadeDelay;
      }
      shellChildren.push(haloWrap, ringWrap);
    }
    shellChildren.push(barNode);

    const shell = el(
      "div",
      {
        class: "gc-bar-shell",
        "data-calling": String(mcpSignal.active),
        "data-glow": glowPhase,
        "data-glow-paused": String(hasPoppedCard),
        "data-call-mode": glowMode,
        "data-risk": glowRisk,
      },
      shellChildren
    );

    bottomRoot.replaceChildren(shell, particleLayer);
    if (!skipSync && islandMode) {
      syncAnchors(false);
    }
  }

  function renderAll() {
    syncAnchors();
    renderTop();
    renderBottom();
  }

  function scanWebConsent() {
    // Delegated chats have a separate, task-bound approval driver. Leave its
    // native card visible instead of competing to hide or click the same node.
    const incoming = scanGeminiConsentCards(document, topHost).filter((c) => !bottomHost.contains(c.cardEl));
    const delegated = incoming.length && [...document.querySelectorAll("user-query, [data-message-author-role='user']")]
      .some(turn => {
        const text = turn.textContent || "";
        return text.includes("You are a delegated Gemini Connect subagent.") &&
          text.includes("get_pending_task") && text.includes("report_task_done") &&
          /task_id="gc_\d{8}_\d{6}_[0-9a-f]{6}"/.test(text);
      });
    const cards = delegated ? [] : incoming;

    // 仅处理属于当前已配置 Bridge 连接的网页确认卡，以及严格指向本机 Bridge origin 的中转命令卡；其他云端应用与陌生命令保留原生确认
    const allowedConsentSources = [effectiveConnectorName()];
    const bridgeOrigin = state.dashboard?.service?.origin || "";
    const now = Date.now();
    const COOLDOWN_MS = 500;
    const remaining = [];
    const prevSig = state.detectedConsentCards.map((c) => c.fingerprint).join("|");
    const prevCount = state.detectedConsentCards.length;
    for (const card of cards) {
      if (!isBridgeConsentCard(card, allowedConsentSources, { bridgeOrigin })) continue;
      const hostEl = card.hideEl || card.cardEl;
      if (state.handledCardEls.has(card.cardEl) || (hostEl && state.handledCardEls.has(hostEl))) continue;
      const lastHandledAt = state.handledFingerprints.get(card.fingerprint) ?? 0;
      const recentlyHandled = now - lastHandledAt < COOLDOWN_MS;
      if (state.skipWebConsent && state.dashboard?.service?.state === "ready" && !recentlyHandled) {
        const targetBtn = pickAutoWebConsentButton(card.buttons);
        if (targetBtn) {
          state.handledCardEls.add(card.cardEl);
          if (hostEl) state.handledCardEls.add(hostEl);
          state.handledFingerprints.set(card.fingerprint, now);
          safeClickHiddenCardButton(card, targetBtn);
          continue;
        }
      }
      remaining.push(card);
    }
    const nextSig = remaining.map((c) => c.fingerprint).join("|");
    state.detectedConsentCards = remaining;
    syncHijackedCards(remaining);
    if (remaining.length > prevCount) state.webCardMinimized = false;
    if (nextSig !== prevSig) {
      renderTop();
      renderBottom();
    }
  }

  let pathRevealToastEl = null;
  let pathRevealToastTimer = null;

  function canUseFileCards() {
    if (!state.fileCardsEnabled) return false;
    const dash = state.dashboard;
    if (dash?.webFileCards === "off" || dash?.service?.webFileCards === "off") return false;
    return (
      dash?.capabilities?.fileCards === true &&
      typeof transport.resolveFileCard === "function" &&
      typeof transport.revealFileCard === "function"
    );
  }

  function clearFileCards() {
    for (const cardsEl of document.querySelectorAll('[data-gc-file-cards="1"]')) {
      cardsEl.remove();
    }
    for (const hiddenHost of document.querySelectorAll('[data-gc-file-cards-hidden="1"]')) {
      hiddenHost.removeAttribute("data-gc-file-cards-hidden");
    }
  }

  function canRevealPath() {
    const dash = state.dashboard;
    if (dash?.capabilities?.fileCards === true) return false;
    return Boolean(dash?.capabilities?.pathReveal) && typeof transport.revealPath === "function";
  }

  function clearPathRevealToast() {
    clearTimeout(pathRevealToastTimer);
    pathRevealToastTimer = null;
    pathRevealToastEl?.remove?.();
    pathRevealToastEl = null;
  }

  function showPathRevealToast(anchorEl, message, tone = "info") {
    clearPathRevealToast();
    if (!message || !document.body) return;
    const toast = document.createElement("div");
    toast.className = "gc-path-reveal-toast";
    toast.setAttribute("data-gc-path-toast", "1");
    toast.setAttribute("data-tone", tone);
    toast.setAttribute("role", "status");
    toast.textContent = message;
    const rect = anchorEl?.getBoundingClientRect?.();
    if (rect && rect.width > 0 && rect.height > 0) {
      const vw = window.innerWidth || 1280;
      const left = Math.max(12, Math.min(vw - 352, rect.left));
      const top = rect.top > 48 ? rect.top - 38 : rect.bottom + 8;
      toast.style.left = `${Math.round(left)}px`;
      toast.style.top = `${Math.round(top)}px`;
    } else {
      toast.style.right = "16px";
      toast.style.bottom = "16px";
    }
    document.body.append(toast);
    pathRevealToastEl = toast;
    pathRevealToastTimer = setTimeout(() => clearPathRevealToast(), tone === "error" ? 3200 : 1800);
  }

  function clearRevealablePathButtons() {
    clearPathRevealToast();
    for (const btn of document.querySelectorAll('[data-gc-path-reveal="1"]')) {
      btn.remove();
    }
  }

  function setRevealButtonVisual(btn, visual) {
    btn.setAttribute("data-state", visual);
    const iconName = visual === "ok" ? "check" : visual === "error" ? "alert" : "folder";
    btn.replaceChildren(svgIcon(iconName, 12));
  }

  function createPathRevealButton(targetPath) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "gc-path-reveal-btn";
    btn.setAttribute("data-gc-path-reveal", "1");
    btn.setAttribute("data-gc-path", targetPath);
    btn.setAttribute("data-state", "idle");
    btn.setAttribute("title", tr("overlay.revealPathTitle", { path: targetPath }));
    btn.setAttribute("aria-label", tr("overlay.revealPathTitle", { path: targetPath }));
    btn.append(svgIcon("folder", 12));

    let resetTimer = null;
    btn.addEventListener("click", async (event) => {
      // 防御网页恶意脚本伪造点击：真实扩展环境下仅响应用户真实点击
      if (transport.mode === "extension" && event && event.isTrusted !== true) {
        return;
      }
      event?.preventDefault?.();
      event?.stopPropagation?.();
      if (btn.getAttribute("data-state") === "busy") return;
      if (!canRevealPath()) return;
      clearTimeout(resetTimer);
      btn.setAttribute("data-state", "busy");
      const currentPath = btn.getAttribute("data-gc-path") || targetPath;
      try {
        await transport.revealPath(currentPath, state.selectedProjectId || null);
        setRevealButtonVisual(btn, "ok");
        btn.setAttribute("title", tr("overlay.revealPathDone", { path: currentPath }));
        resetTimer = setTimeout(() => {
          setRevealButtonVisual(btn, "idle");
          btn.setAttribute("title", tr("overlay.revealPathTitle", { path: currentPath }));
        }, 1500);
      } catch (err) {
        const msg = err?.message || tr("overlay.revealPathFailed");
        setRevealButtonVisual(btn, "error");
        btn.setAttribute("title", msg);
        showPathRevealToast(btn, msg, "error");
        resetTimer = setTimeout(() => {
          setRevealButtonVisual(btn, "idle");
          btn.setAttribute("title", tr("overlay.revealPathTitle", { path: currentPath }));
        }, 2800);
      }
    });
    return btn;
  }

  const fileCardBlockState = new WeakMap();
  const resolvedFileCardsCache = new Map();
  const failedFileCardsCache = new Set();

  function isReplyStillGenerating(node) {
    const resp = node?.closest?.("model-response");
    if (resp?.getAttribute?.("aria-busy") === "true") return true;
    if (!isGeminiGenerating(document)) return false;
    if (!resp) return true;
    const allResp = document.querySelectorAll("model-response");
    return allResp.length > 0 && allResp[allResp.length - 1] === resp;
  }

  function createFileCardButton(item) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "gc-file-card-btn";
    btn.setAttribute("data-gc-file-card", "1");
    btn.setAttribute("data-gc-file-ref", item.fileRef);
    btn.setAttribute("data-state", "idle");
    const defaultTitle = tr("overlay.revealPathTitle", { path: item.path || item.label });
    btn.setAttribute("title", defaultTitle);
    btn.setAttribute("aria-label", defaultTitle);
    const iconWrap = document.createElement("span");
    iconWrap.className = "gc-file-card-icon";
    iconWrap.append(setiFileIcon(item.label, item.kind, 16));
    const labelSpan = document.createElement("span");
    labelSpan.className = "gc-file-card-label";
    labelSpan.textContent = item.label;
    btn.append(iconWrap, labelSpan);

    let resetTimer = null;
    btn.addEventListener("click", async (event) => {
      if (transport.mode === "extension" && event && event.isTrusted !== true) {
        return;
      }
      event?.preventDefault?.();
      event?.stopPropagation?.();
      if (btn.getAttribute("data-state") === "busy") return;
      if (!canUseFileCards()) return;
      clearTimeout(resetTimer);
      btn.setAttribute("data-state", "busy");
      try {
        await transport.revealFileCard(item.fileRef);
        btn.setAttribute("data-state", "ok");
        iconWrap.replaceChildren(svgIcon("check", 14));
        btn.setAttribute("title", tr("overlay.revealPathDone", { path: item.path || item.label }));
        resetTimer = setTimeout(() => {
          btn.setAttribute("data-state", "idle");
          iconWrap.replaceChildren(setiFileIcon(item.label, item.kind, 16));
          btn.setAttribute("title", defaultTitle);
        }, 1500);
      } catch (err) {
        const msg = err?.message || tr("overlay.revealPathFailed");
        btn.setAttribute("data-state", "error");
        iconWrap.replaceChildren(svgIcon("alert", 14));
        btn.setAttribute("title", msg);
        showPathRevealToast(btn, msg, "error");
        resetTimer = setTimeout(() => {
          btn.setAttribute("data-state", "idle");
          iconWrap.replaceChildren(setiFileIcon(item.label, item.kind, 16));
          btn.setAttribute("title", defaultTitle);
        }, 2800);
      }
    });
    return btn;
  }

  function applyResolvedFileCards(blockHost, preEl, resolvedItems, rawText) {
    if (!blockHost?.parentElement) return;
    const prevSibling = blockHost.previousSibling;
    const hasCards =
      prevSibling &&
      prevSibling.nodeType === 1 &&
      prevSibling.getAttribute?.("data-gc-file-cards") === "1";
    if (!hasCards) {
      const cardsEl = document.createElement("div");
      cardsEl.className = "gc-file-cards";
      cardsEl.setAttribute("data-gc-file-cards", "1");
      for (const item of resolvedItems) {
        cardsEl.append(createFileCardButton(item));
      }
      blockHost.parentElement.insertBefore(cardsEl, blockHost);
    }
    blockHost.setAttribute("data-gc-file-cards-hidden", "1");
    fileCardBlockState.set(preEl, { rawText, status: "done" });
  }

  function scanFileCardBlocks({ cacheOnly = false } = {}) {
    if (!canUseFileCards()) return;
    const pres = document.querySelectorAll("pre");
    for (const preEl of pres) {
      if (!preEl || !preEl.parentElement) continue;
      if (topHost.contains(preEl) || bottomHost.contains(preEl)) continue;
      if (!isCodeInModelReply(preEl)) continue;
      if (
        preEl.closest?.(
          'textarea, input, [contenteditable="true"], [contenteditable=""], [data-gc-hijacked], remy-confirmation-card, remy-confirmation-card-v2, [data-preview-consent-card]'
        )
      ) {
        continue;
      }
      if (isReplyStillGenerating(preEl)) continue;

      const codeEl = preEl.querySelector?.("code") || null;
      const rawText = codeEl ? codeEl.textContent || "" : preEl.textContent || "";
      const cb = preEl.closest?.("code-block");
      const blockHost = cb && cb.querySelectorAll?.("pre")?.length === 1 ? cb : preEl;
      if (!blockHost?.parentElement) continue;

      const cacheKey = rawText;
      const cachedItems = resolvedFileCardsCache.get(cacheKey);
      if (cachedItems) {
        applyResolvedFileCards(blockHost, preEl, cachedItems, rawText);
        continue;
      }
      if (cacheOnly) continue;
      if (failedFileCardsCache.has(cacheKey)) {
        fileCardBlockState.set(preEl, { rawText, status: "failed" });
        continue;
      }

      const prev = fileCardBlockState.get(preEl);
      if (prev && prev.rawText === rawText) {
        continue;
      }

      const parsed = parseFileCardsBlock(rawText);
      if (parsed === null) continue;
      if (!parsed.valid) {
        failedFileCardsCache.add(cacheKey);
        fileCardBlockState.set(preEl, { rawText, status: "failed" });
        continue;
      }

      fileCardBlockState.set(preEl, { rawText, status: "pending" });
      (async () => {
        const resolvedItems = [];
        for (const item of parsed.files) {
          if (destroyed || !preEl.isConnected || !blockHost.isConnected) {
            fileCardBlockState.delete(preEl);
            return;
          }
          let res;
          try {
            res = await transport.resolveFileCard(item.fileRef);
          } catch {
            failedFileCardsCache.add(cacheKey);
            fileCardBlockState.set(preEl, { rawText, status: "failed" });
            return;
          }
          if (!res || typeof res.path !== "string" || !res.path) {
            failedFileCardsCache.add(cacheKey);
            fileCardBlockState.set(preEl, { rawText, status: "failed" });
            return;
          }
          resolvedItems.push({
            label: item.label,
            fileRef: item.fileRef,
            path: res.path,
            kind: res.kind === "directory" ? "directory" : "file",
          });
        }
        if (
          destroyed ||
          !canUseFileCards() ||
          !preEl.isConnected ||
          !blockHost.isConnected ||
          !blockHost.parentElement
        ) {
          fileCardBlockState.delete(preEl);
          return;
        }
        resolvedFileCardsCache.set(cacheKey, resolvedItems);
        applyResolvedFileCards(blockHost, preEl, resolvedItems, rawText);
      })();
    }
  }

  const revealScanCache = new WeakMap();

  function scanRevealablePaths() {
    if (!canRevealPath()) {
      clearRevealablePathButtons();
      return;
    }
    const projects = state.dashboard?.projects ?? [];
    const hasWorkspace = projects.length > 0;
    const projectsKey = projects.map((p) => `${p?.id || ""}:${p?.path || ""}`).join("|");
    const blockParentDirs = new Map();
    const codes = document.querySelectorAll("code");
    for (const codeEl of codes) {
      if (!codeEl || !codeEl.parentElement) continue;
      if (topHost.contains(codeEl) || bottomHost.contains(codeEl)) continue;
      const existingNext = codeEl.nextSibling;
      const hasBtn =
        existingNext &&
        existingNext.nodeType === 1 &&
        existingNext.getAttribute?.("data-gc-path-reveal") === "1";
      const rawText = codeEl.textContent || "";

      const cached = revealScanCache.get(codeEl);
      if (cached && cached.projectsKey === projectsKey && cached.rawText === rawText && cached.hasBtn === hasBtn) {
        if (cached.insideExcluded) continue;
        const curParentDir = cached.blockEl ? blockParentDirs.get(cached.blockEl) || "" : "";
        if (cached.parentDir === curParentDir) {
          if (cached.blockEl && cached.nextDir) blockParentDirs.set(cached.blockEl, cached.nextDir);
          continue;
        }
      }

      const insideModelReply = isCodeInModelReply(codeEl);
      const insideExcluded =
        !insideModelReply ||
        Boolean(
          codeEl.closest?.(
            'pre, a, button, textarea, input, [contenteditable="true"], [contenteditable=""], [data-gc-hijacked], remy-confirmation-card, remy-confirmation-card-v2, [data-preview-consent-card]'
          )
        );
      const blockEl = insideExcluded
        ? null
        : codeEl.closest?.("li, p, td, th, blockquote, h1, h2, h3, h4, h5, h6") || codeEl.parentElement;
      const parentDir = blockEl ? blockParentDirs.get(blockEl) || "" : "";
      const resolvedPath = insideExcluded
        ? null
        : extractRevealableLocalPath(rawText, { projects, hasWorkspace, parentDir });

      if (!resolvedPath) {
        if (hasBtn) existingNext.remove();
        revealScanCache.set(codeEl, {
          projectsKey,
          rawText,
          insideExcluded,
          blockEl,
          parentDir,
          nextDir: "",
          hasBtn: false,
        });
        continue;
      }
      const nextDir = blockEl ? extractRevealParentDir(resolvedPath) || "" : "";
      if (blockEl && nextDir) {
        blockParentDirs.set(blockEl, nextDir);
      }
      if (hasBtn) {
        if (existingNext.getAttribute("data-gc-path") !== resolvedPath) {
          existingNext.setAttribute("data-gc-path", resolvedPath);
          existingNext.setAttribute("title", tr("overlay.revealPathTitle", { path: resolvedPath }));
          existingNext.setAttribute("aria-label", tr("overlay.revealPathTitle", { path: resolvedPath }));
        }
        revealScanCache.set(codeEl, {
          projectsKey,
          rawText,
          insideExcluded: false,
          blockEl,
          parentDir,
          nextDir,
          hasBtn: true,
        });
        continue;
      }
      const btn = createPathRevealButton(resolvedPath);
      codeEl.parentElement.insertBefore(btn, codeEl.nextSibling);
      revealScanCache.set(codeEl, {
        projectsKey,
        rawText,
        insideExcluded: false,
        blockEl,
        parentDir,
        nextDir,
        hasBtn: true,
      });
    }
  }

  function ensureRunningPoll() {
    const hasRunning = Boolean(getLegacyRunningApproval());
    if (hasRunning && !pollTimer) {
      pollTimer = setInterval(async () => {
        await refreshAll(false, true);
        if (!getLegacyRunningApproval()) {
          clearInterval(pollTimer);
          pollTimer = null;
        }
      }, 1200);
    } else if (!hasRunning && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function refreshAll(resetDraft = false, silent = false) {
    if (state.loading && silent) return;
    state.loading = true;
    try {
      const dash = await transport.getDashboard();
      state.dashboard = dash;
      if (dash?.uiLanguage) syncLangFromDashboard(dash.uiLanguage);
      state.transportError = null;
      if (
        Array.isArray(dash?.activeCalls) &&
        dash.activeCalls.some((call) => call && isCurrentSessionItem(call))
      ) {
        noteMcpActivity();
      }

      const hasDashSummary =
        Object.prototype.hasOwnProperty.call(dash ?? {}, "lastToolCall") ||
        Array.isArray(dash?.activeCalls);
      const needApprovals =
        !silent ||
        (dash?.pendingCount ?? 0) > 0 ||
        state.approvals.some((a) => a.status === "pending" || a.status === "running");
      const needActivity = !silent || state.drawerTab === "records" || !hasDashSummary;

      const [appRes, actRes] = await Promise.all([
        needApprovals ? transport.listApprovals().catch(() => ({ items: [] })) : Promise.resolve(null),
        needActivity ? transport.listActivity(null).catch(() => ({ items: [], nextCursor: null })) : Promise.resolve(null),
      ]);
      const prevPending = activeApprovals().length;
      if (appRes) {
        state.approvals = appRes.items ?? [];
      } else if ((dash?.pendingCount ?? 0) === 0) {
        state.approvals = [];
      }
      if (activeApprovals().length > prevPending) state.cardMinimized = false;

      if (hasDashSummary) {
        const lt = isCurrentSessionItem(dash?.lastToolCall) ? dash?.lastToolCall : null;
        if (!state.lastToolCallSeeded) {
          if (lt?.id) state.seenToolCallIds.add(lt.id);
          state.lastToolCallSeeded = true;
        } else if (lt?.id && !state.seenToolCallIds.has(lt.id)) {
          state.seenToolCallIds.add(lt.id);
          noteMcpActivity();
          if (lt.action !== "policy.save" && lt.action !== "policy_save") {
            const ageMs = lt.createdAt ? Date.now() - Date.parse(lt.createdAt) : 0;
            if (!Number.isFinite(ageMs) || ageMs < 20000) {
              const callRisk =
                lt.status === "denied" || lt.status === "failed" || isHighRiskItem(lt)
                  ? "high"
                  : "normal";
              triggerRecentMcpGlow(lt.action, callRisk, 5600, lt.summary || "", lt.sessionPath);
            }
          }
        }
      }

      if (actRes) {
        const freshActs = actRes.items ?? [];
        if (!state.activitySeeded) {
          for (const x of freshActs) state.seenActivityIds.add(x.id);
          state.activitySeeded = true;
        } else {
          let newestFresh = null;
          for (const x of freshActs) {
            if (!state.seenActivityIds.has(x.id)) {
              state.seenActivityIds.add(x.id);
              if (isCurrentSessionItem(x)) {
                noteMcpActivity();
                if (!newestFresh) newestFresh = x;
              }
            }
          }
          // 若后端尚未提供 lastToolCall，则用 activity 增量兜底点亮光晕
          if (!hasDashSummary && newestFresh && newestFresh.action !== "policy.save" && newestFresh.action !== "policy_save") {
            const ageMs = newestFresh.createdAt ? Date.now() - Date.parse(newestFresh.createdAt) : 0;
            if (!Number.isFinite(ageMs) || ageMs < 20000) {
              const callRisk =
                newestFresh.status === "denied" || newestFresh.status === "failed" || isHighRiskItem(newestFresh)
                  ? "high"
                  : "normal";
              triggerRecentMcpGlow(newestFresh.action, callRisk, 5600, newestFresh.summary || "", newestFresh.sessionPath);
            }
          }
        }
        if (silent && state.activities.length > freshActs.length && state.drawerTab === "records") {
          const seen = new Set(freshActs.map((x) => x.id));
          state.activities = [...freshActs, ...state.activities.filter((x) => !seen.has(x.id))];
        } else {
          state.activities = freshActs;
          state.activityNextCursor = actRes.nextCursor ?? null;
        }
      }
      if (destroyed) return;
      syncPolicySelection(resetDraft);
      ensureRunningPoll();
    } catch (error) {
      if (destroyed) return;
      state.transportError = error?.message || tr("overlay.errNotConnected");
      state.dashboard = null;
      state.approvals = [];
      state.activities = [];
      state.activityNextCursor = null;
    } finally {
      state.loading = false;
      if (destroyed) return;
      const nextSig = JSON.stringify({
        path: location.pathname || "/",
        lang: getLang(),
        err: state.transportError,
        st: state.dashboard?.service?.state,
        enf: state.dashboard?.enforcement,
        proj: state.selectedProjectId,
        projs: (state.dashboard?.projects ?? []).map((p) => `${p.id}:${p.isDefault ? 1 : 0}`),
        wsAdd: Boolean(state.dashboard?.capabilities?.workspaceAdd),
        pathReveal: Boolean(state.dashboard?.capabilities?.pathReveal),
        rev: state.policyRevision,
        identity: state.selectedConnectionId,
        connector: effectiveConnectorName(),
        conns: getRemoteConnections(state.dashboard).map(c => c.id),
        activeCalls: (state.dashboard?.activeCalls ?? []).map((c) => [c?.id || c?.action || c?.tool, c?.sessionPath]),
        lastTool: state.dashboard?.lastToolCall
          ? [state.dashboard.lastToolCall.id, state.dashboard.lastToolCall.status, state.dashboard.lastToolCall.sessionPath]
          : null,
        apps: state.approvals.map((a) => `${a.id}:${a.status}`),
        notes: (state.dashboard?.ownerNotes ?? []).map((n) => [n.id, n.status, n.from]),
        acts: state.activities.slice(0, 8).map((a) => `${a.id}:${a.status}`),
        boundNotice: state.connectorBoundSwitchNotice
          ? [
              state.connectorBoundSwitchNotice.boundProjectId,
              state.connectorBoundSwitchNotice.targetProjectId,
              state.connectorBoundSwitchNotice.targetConnectorName,
            ]
          : null,
      });
      if (!silent || nextSig !== lastSilentSig) {
        lastSilentSig = nextSig;
        if (silent && state.workspaceAddForm) {
          renderBottom();
        } else if (
          silent &&
          isTypingInNoteInput() &&
          activeApprovals().length === 0 &&
          state.detectedConsentCards.length === 0
        ) {
          renderBottom();
          renderTop();
        } else {
          renderAll();
        }
      }
      scanRevealablePaths();
      scanFileCardBlocks();
    }
  }

  const onKeyDown = (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      const path = event.composedPath?.() ?? [event.target];
      const inOverlay = path.some((n) => n === topHost || n === bottomHost);
      if (!inOverlay) {
        commitPendingDraftActivation();
        if (!state.autoContinueSending && path.some(isEditableElement)) resetAutoContinueChain();
      }
      // 发送首条消息启动会话时，跟踪主内容区宽度变化
      scheduleTrack(620, true);
    }
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const path = event.composedPath?.() ?? [event.target];
    if (path.some(isEditableElement)) return;
    if (event.key === "Escape") {
      if (state.allowMenuItemId) {
        state.allowMenuItemId = null;
        renderTop();
      } else if (state.projectMenuOpen) {
        state.projectMenuOpen = false;
        renderTop();
      } else if (state.workspaceAddForm) {
        if (!state.workspaceAddForm.submitting) {
          state.workspaceAddForm = null;
          renderAll();
        }
      } else if (state.riskConfirm) {
        state.riskConfirm = null;
        renderTop();
      } else if (state.connectorPicker) {
        state.connectorPicker = null;
        renderAll();
      } else if (state.drawerTab) {
        closeDrawerWithSmoothIsland();
      } else if (state.islandExpanded) {
        clearTimeout(islandHoverTimer);
        setIslandExpanded(false);
      }
    }
  };
  document.addEventListener("keydown", onKeyDown);

  const onResize = () => scheduleTrack(200, true);
  const onPopState = () => scheduleTrack(640, true);
  const onPageShow = () => {
    scheduleTrack(640, true);
    if (!document.hidden) startHeartbeat({ immediate: true });
  };
  const onPageHide = () => stopHeartbeat();
  const onTransitionEnd = () => syncAnchors(false);
  const onPageClick = (event) => {
    const target = event.target;
    if (
      target === topHost ||
      target === bottomHost ||
      topHost.contains(target) ||
      bottomHost.contains(target)
    ) {
      return;
    }
    const clickedBtn = target?.closest?.("button");
    if (clickedBtn && state.connectorDraftActive) {
      const btnHint = `${clickedBtn.getAttribute?.("aria-label") || ""} ${clickedBtn.textContent || ""}`.toLowerCase();
      if (btnHint.includes("send") || btnHint.includes("发送") || clickedBtn.className?.includes?.("send")) {
        commitPendingDraftActivation();
      }
    }
    if (clickedBtn && !state.autoContinueSending) {
      const btnHint = `${clickedBtn.getAttribute?.("aria-label") || ""} ${clickedBtn.textContent || ""}`.toLowerCase();
      if (btnHint.includes("send") || btnHint.includes("发送") || clickedBtn.className?.includes?.("send")) {
        resetAutoContinueChain();
      }
    }
    if (state.allowMenuItemId || state.projectMenuOpen) {
      state.allowMenuItemId = null;
      state.projectMenuOpen = false;
      renderTop();
    }
    if (state.islandExpanded && !state.drawerTab) {
      clearTimeout(islandHoverTimer);
      setIslandExpanded(false);
    }
    scheduleTrack(620, true);
  };
  window.addEventListener("resize", onResize, { passive: true });
  window.addEventListener("popstate", onPopState);
  window.addEventListener("pageshow", onPageShow);
  window.addEventListener("pagehide", onPageHide);
  window.addEventListener("beforeunload", onPageHide);
  document.addEventListener("transitionend", onTransitionEnd, true);
  document.addEventListener("click", onPageClick, true);

  let pendingVisibleRescan = false;
  let mutateTimer = null;

  const onVisibilityChange = () => {
    if (destroyed) return;
    if (document.hidden) {
      stopHeartbeat();
      if (trackRaf) {
        cancelAnimationFrame(trackRaf);
        trackRaf = 0;
      }
      clearTimeout(mutateTimer);
      return;
    }
    startHeartbeat({ immediate: true });
    const hadPending = pendingVisibleRescan;
    pendingVisibleRescan = false;
    syncAnchors(true);
    if (hadPending || (location.pathname || "/") !== lastPathname) {
      scheduleTrack(320, false);
    }
    scanWebConsent();
    scanRevealablePaths();
    scanFileCardBlocks();
    scanDomMcpActivity();
    syncAutoContinueWatch();
    syncConnectorActiveState(true);
    if (transport.mode === "extension" && !state.loading) {
      refreshAll(false, true);
    }
  };
  document.addEventListener("visibilitychange", onVisibilityChange);

  routeWatchTimer = setInterval(() => {
    if (destroyed || document.hidden) return;
    if ((location.pathname || "/") !== lastPathname) {
      scheduleTrack(620, true);
    }
  }, 220);

  const CONSENT_CARD_SELECTOR = "remy-confirmation-card-v2, remy-confirmation-card, [data-preview-consent-card]";
  const MAX_INSTANT_CONSENT_CHECKS = 24;
  const observer = new MutationObserver((records) => {
    if (document.hidden) {
      pendingVisibleRescan = true;
      return;
    }
    let external = false;
    let instantConsent = false;
    let checkedAdded = 0;
    for (const rec of records) {
      const t = rec.target;
      if (!t) continue;
      if (t === topHost || t === bottomHost || topHost.contains(t) || bottomHost.contains(t)) continue;
      if (
        t instanceof Element &&
        (t.hasAttribute("data-gc-bridge-mode-btn") ||
          t.hasAttribute("data-gc-path-reveal") ||
          t.hasAttribute("data-gc-path-toast") ||
          t.hasAttribute("data-gc-file-cards") ||
          t.hasAttribute("data-gc-file-card"))
      ) {
        continue;
      }
      const addedNodes = rec.addedNodes;
      if (addedNodes && addedNodes.length > 0) {
        let allBridgeNodes = true;
        for (let i = 0; i < addedNodes.length; i++) {
          const n = addedNodes[i];
          if (
            !(n instanceof Element) ||
            (!n.hasAttribute("data-gc-path-reveal") &&
              !n.hasAttribute("data-gc-path-toast") &&
              !n.hasAttribute("data-gc-file-cards") &&
              !n.hasAttribute("data-gc-file-card"))
          ) {
            allBridgeNodes = false;
            break;
          }
        }
        if (allBridgeNodes) continue;
      }
      external = true;
      if (!instantConsent && addedNodes && addedNodes.length > 0 && checkedAdded < MAX_INSTANT_CONSENT_CHECKS) {
        for (let i = 0; i < addedNodes.length && checkedAdded < MAX_INSTANT_CONSENT_CHECKS; i++) {
          const added = addedNodes[i];
          if (!(added instanceof Element)) continue;
          checkedAdded += 1;
          const tag = added.tagName;
          if (
            tag === "REMY-CONFIRMATION-CARD-V2" ||
            tag === "REMY-CONFIRMATION-CARD" ||
            added.hasAttribute?.("data-preview-consent-card") ||
            added.matches?.(CONSENT_CARD_SELECTOR)
          ) {
            instantConsent = true;
            break;
          }
          // 仅对浅层/小型新增子树做即时探测，切会话挂载大段历史 DOM 时交给防抖后的统一扫描，避免阻塞主线程
          if (added.childElementCount > 0 && added.childElementCount <= 12) {
            if (added.querySelector?.(CONSENT_CARD_SELECTOR)) {
              instantConsent = true;
              break;
            }
          }
        }
      }
    }
    if (!external) return;
    // 路由切换（新对话 <-> 旧对话）0ms 立即启动位置跟踪，不被流式打字防抖推迟
    if ((location.pathname || "/") !== lastPathname) {
      scheduleTrack(560, true);
    }
    // 发现网页确认卡刚挂载时 0ms 同步隐藏接管，彻底消除首帧闪烁
    if (instantConsent) {
      scanWebConsent();
    }
    // 已校验过的文件卡片若被框架重挂，0ms 同步恢复隐藏并重插卡片，避免发送新消息时闪回原文
    if (resolvedFileCardsCache.size > 0 && canUseFileCards()) {
      scanFileCardBlocks({ cacheOnly: true });
    }
    clearTimeout(mutateTimer);
    // 流式输出文字等高频 DOM 变化时仅做防抖单次轻量检查，不再每帧触发 rAF 扫描
    mutateTimer = setTimeout(() => {
      if (destroyed || document.hidden) {
        if (document.hidden) pendingVisibleRescan = true;
        return;
      }
      syncAnchors(true);
      scanWebConsent();
      scanRevealablePaths();
      scanFileCardBlocks();
      scanDomMcpActivity();
      syncAutoContinueWatch();
      syncConnectorActiveState(true);
    }, 260);
  });
  observer.observe(document.body, { childList: true, subtree: true });

  countdownTimer = setInterval(() => {
    if (destroyed || document.hidden) return;
    for (const node of topShadow.querySelectorAll("[data-countdown-for]")) {
      const exp = node.getAttribute("data-expires-at");
      if (exp) node.textContent = formatRemaining(exp);
    }
  }, 1000);

  if (transport.mode === "extension") {
    const scheduleLivePoll = () => {
      if (destroyed) return;
      const busy =
        !document.hidden &&
        (scanDomMcpActivity() ||
          state.dashboard?.activeCalls?.some((call) => call && isCurrentSessionItem(call)) ||
          getLegacyRunningApproval());
      const delay = document.hidden ? 6000 : busy ? 850 : 3000;
      liveTimer = setTimeout(async () => {
        if (destroyed) return;
        if (!document.hidden && !state.loading && state.decidingIds.size === 0 && state.policySaveState !== "saving") {
          await refreshAll(false, true);
        }
        syncAutoContinueWatch();
        scheduleLivePoll();
      }, delay);
    };
    scheduleLivePoll();
  }

  renderBottom();
  syncAnchors();
  scheduleTrack(600);
  refreshAll(true, false);
  scanWebConsent();
  if (fileCardsPrefResolved) {
    startHeartbeat({ immediate: true });
  }
  if (typeof transport.checkUpdate === "function" || transport.mode === "extension") {
    const initialDelay = typeof transport.checkUpdate === "function" && transport.mode !== "extension" ? 0 : 2400;
    updateCheckTimer = setTimeout(() => {
      if (!destroyed) checkForRepoUpdate({ force: false, quiet: true });
    }, initialDelay);
  }

  function destroyOverlay() {
    if (destroyed) return;
    destroyed = true;
    document.removeEventListener?.("gemini-connect:overlay-replace", onOverlayReplace);
    unsubLangChange?.();
    unsubSkipStorage?.();
    unsubFileCardsStorage?.();
    unsubConnectorStorage?.();
    unsubConnectorMapStorage?.();
    bottomRoot.removeEventListener("mouseenter", onIslandMouseEnter);
    bottomRoot.removeEventListener("mouseleave", onIslandMouseLeave);
    document.removeEventListener("keydown", onKeyDown);
    window.removeEventListener("resize", onResize);
    window.removeEventListener("popstate", onPopState);
    window.removeEventListener("pageshow", onPageShow);
    window.removeEventListener("pagehide", onPageHide);
    window.removeEventListener("beforeunload", onPageHide);
    document.removeEventListener("transitionend", onTransitionEnd, true);
    document.removeEventListener("click", onPageClick, true);
    document.removeEventListener("visibilitychange", onVisibilityChange);
    observer.disconnect();
    pillResizeObserver?.disconnect();
    if (trackRaf) cancelAnimationFrame(trackRaf);
    for (const elNode of document.querySelectorAll("[data-gc-hijacked]")) {
      elNode.removeAttribute("data-gc-hijacked");
    }
    clearRevealablePathButtons();
    clearFileCards();
    document.documentElement?.removeAttribute?.("data-gc-activating-mention");
    hijackStyle?.remove();
    clearInterval(pollTimer);
    clearInterval(routeWatchTimer);
    clearTimeout(state.autoContinueTimer);
    state.autoContinueTimer = null;
    stopHeartbeat();
    clearTimeout(liveTimer);
    clearTimeout(recentCallTimer);
    clearTimeout(recentCallFadeTimer);
    clearTimeout(glowFadeTimer);
    clearTimeout(activateMorphTimer);
    clearTimeout(noteDecrementTimer);
    clearTimeout(dotAbsorbTimer);
    clearTimeout(updateCheckTimer);
    clearTimeout(islandHoverTimer);
    clearInterval(countdownTimer);
    topHost.remove();
    bottomHost.remove();
  }

  const onOverlayReplace = (ev) => {
    if (ev?.detail?.instanceId === overlayInstanceId) return;
    destroyOverlay();
  };
  document.addEventListener?.("gemini-connect:overlay-replace", onOverlayReplace);

  return {
    refresh: (reset = false) => refreshAll(reset, false),
    setTheme,
    openDrawer: (tab) => {
      state.drawerTab = tab;
      if (tab === "skills") loadSkillPicker();
      state.moreSettingsOpen = false;
      state.riskConfirm = null;
      renderAll();
    },
    rescanConsent: () => scanWebConsent(),
    rescanPaths: () => {
      scanRevealablePaths();
      scanFileCardBlocks();
    },
    activateConnector: (overrideName = "") => triggerActivateConnector(overrideName),
    deactivateConnector: () => triggerDeactivateConnector(),
    destroy: destroyOverlay,
  };
}
