# Gemini Connect

English | [简体中文](README.zh-CN.md)

**Gemini Connect** is a local-first MCP (Model Context Protocol) daemon and approval control plane that connects **Gemini CLI**, **Gemini Web**, and **Gemini Desktop** to your local workspaces, source code, Git repositories, and owner-approved commands.

Built around **Local-first, Remote-minimal, Layered Security**:

- **Single Local Daemon (`127.0.0.1`)**: One loopback service hosts both channels and enforces workspace boundaries, permission policies, approvals, real-time stop, and SQLite audit logs.
- **Local Channel (Recommended)**: First-class local integration for **Gemini CLI** at `/mcp/local` — zero public tunnel, independent 256-bit local Bearer token, one-click setup (`gemini-connect cli install`).
- **Remote Channel (Optional)**: Step-by-step **Proxy Setup Wizard** (`gemini-connect setup` or Desktop Companion) for **Gemini Web** & **Gemini Desktop**, supporting Cloudflare Quick/Named Tunnels and self-hosted Nginx/Caddy reverse proxies, defaulting to a 256-bit `secret-url` with optional **OAuth 2.1**.

---

## Architecture Overview

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                    Local Daemon (127.0.0.1:47645)                       │
│                                                                         │
│  [Local Channel]   /mcp/local                                           │
│    • Loopback-only, independent 256-bit Bearer token (local_token.json) │
│    • Connection identity: local-cli                                     │
│    • Default approval: delegate_cli (switchable to desktop_approval)    │
│    • File Cards (GC_FILES_V1): hard-disabled (zero protocol noise)      │
│                                                                         │
│  [Remote Channel]  (optional, via Tunnel or HTTPS Reverse Proxy)        │
│    • Default auth: secret-url  -> /mcp/<256-bit-token> (cid: remote-secret)
│    • Advanced auth: oauth      -> /mcp (OAuth 2.1 + local pairing)      │
│    • File Cards (GC_FILES_V1): extension heartbeat gated (auto/on/off)  │
│                                                                         │
│  [Control Plane]   Native Messaging / In-process Desktop Bridge ONLY    │
│    • Never exposed over HTTP                                            │
│    • 4-view UI shared by Desktop Companion & Browser Extension Panel    │
└─────────────────────────────────────────────────────────────────────────┘
```

> Canonical domain terms are defined in [`GLOSSARY.md`](GLOSSARY.md).

---

## Quick Install

### Prerequisites

- **Python 3.11+**
- **Node.js 18+** (only required if building or testing the browser extension from source)
- **Optional:** [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/) for Cloudflare Quick Tunnel / Named Tunnel

### macOS & Linux

```bash
bash scripts/install.sh
```

Options:
- `--desktop` — install Desktop Companion dependencies (`pywebview`, `pystray`, `Pillow`) and sync UI assets & built-in Skill
- `--godot` — install the optional Godot plugin
- `--web` — install the optional headless Web inspection plugin (Playwright)
- `--chrome-id <32-CHAR-ID>` — register the native messaging host for a Chromium-family browser extension

The installer creates an isolated virtualenv (`~/Library/Application Support/Gemini Connect/install/venv` on macOS, `~/.local/share/gemini-connect/venv` on Linux), links `~/.local/bin/gemini-connect`, initializes local state, and registers browser native host manifests.

To use the graphical **Desktop Companion** (`gemini-connect app` / `gemini-connect desktop`) on macOS or Linux, run the installer with `--desktop`:

```bash
bash scripts/install.sh --desktop
```

This installs the `desktop` extra and copies the complete UI source tree (`extension/src`, including `i18n.js` and `locales/`) plus the built-in Skill into the persistent install directory (`<state>/install/ui_assets`, e.g. `~/Library/Application Support/Gemini Connect/install/ui_assets` on macOS). The assets live outside site-packages, so a later plain `bash scripts/install.sh` re-install does not remove them, and `gemini-connect desktop` works without setting `GEMINI_CONNECT_UI_DIR`.

On macOS the installer also creates `~/Applications/Gemini Connect.app`. Launching it from Finder, Launchpad, or Spotlight shows **Gemini Connect** in the Dock; running `gemini-connect app` or `gemini-connect desktop` from a terminal hands off to the same app automatically. Set `GEMINI_CONNECT_NO_MACOS_APP=1` to keep the plain-Python behavior (the Dock then shows the interpreter name, e.g. `python3.13`). Alternatively, install the extra manually into the virtualenv:

```bash
# Example on macOS (dependencies only; then point GEMINI_CONNECT_UI_DIR at extension/src):
"~/Library/Application Support/Gemini Connect/install/venv/bin/pip" install "./backend[desktop]"
```

### Windows (PowerShell)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Desktop -Shortcut
```

Options:
- `-Desktop` — install Desktop Companion dependencies (`pywebview`, `pystray`, `Pillow`) and sync UI assets & built-in Skill
- `-Shortcut` — create a **Gemini Connect** desktop shortcut launching `gemini-connect app`
- `-Web` — install the optional Web plugin
- `-ChromeId <ID>` — register native host for a Chromium extension ID (comma-separated or repeatable)
- `-PythonExe <PATH>` — specify an explicit Python 3.11+ executable

The Windows installer mirrors the same complete UI source tree into `%LOCALAPPDATA%\GeminiConnect\install\ui_assets`, so it survives ordinary re-installs.

### Register Your First Workspace

Register the **Workspaces** Gemini Connect may access for project operations:

```bash
gemini-connect add /path/to/your/project --default
gemini-connect projects
```

You can also add or remove folders at any time inside the **Workspaces** view of the Desktop Companion or Extension Side Panel.

---

## Path 1 (Recommended): One-Click Local Gemini CLI Integration

Use this path when working locally with **Gemini CLI**. No public tunnel, no domain, and no OAuth setup are required.

### 1. Start the Local Daemon

Run the daemon in local-only mode:

```bash
gemini-connect serve --local-only
```

Or launch the unified **Desktop Companion** (manages the daemon, workspaces, approvals, and activity in one window):

```bash
gemini-connect app
```

### 2. Connect Gemini CLI in One Command

```bash
gemini-connect cli install
```

Or click the one-click **Configure Gemini CLI** button on the **Connect** view of the Desktop Companion.

What this does:
- Generates (or reuses) a dedicated 256-bit local Bearer token stored in `local_token.json` (`0600` on POSIX).
- Non-destructively merges `mcpServers.gemini-connect` (`httpUrl: http://127.0.0.1:<port>/mcp/local` + `Authorization: Bearer <local_token>`) into `~/.gemini/settings.json`, preserving all your existing settings and other MCP servers.
- Safe to re-run idempotently whenever you change ports or rotate tokens.

Useful management commands:

```bash
gemini-connect cli status                   # Check sync status (never prints plaintext token)
gemini-connect cli install --rotate-token   # Rotate local Bearer token & update settings.json
gemini-connect cli uninstall                # Remove only the gemini-connect entry
```

All `cli` subcommands support `--settings-path`, `--server-name`, and `--json`; `--port` is supported by `install` and `status` (`uninstall` does not take `--port`).

### 3. Local Approval Strategy (`delegate_cli` vs `desktop_approval`)

| Strategy | Behavior |
|---|---|
| **`delegate_cli`** *(default)* | Delegates interactive tool confirmation to Gemini CLI itself for registered workspaces so you don't get double-prompted. Still strictly enforces workspace boundaries, sensitive-path blocks, SQLite activity auditing, and one-click stop from the Desktop Companion. |
| **`desktop_approval`** | Routes local CLI tool calls through your per-project permission policy matrix and Desktop Companion approval prompts for high-risk actions. |

Switch between `delegate_cli` and `desktop_approval` at any time on the **Connect** view of the Console.

---

## Path 2 (Optional): Remote Access for Gemini Web & Gemini Desktop

Use the unified **Proxy Setup Wizard** to expose the Remote Channel safely to **Gemini Web** or **Gemini Desktop**. Both the CLI wizard and the Desktop Companion graphical wizard read and write the exact same unified `config.json`.

### Launch the Wizard

- **CLI (interactive):**
  ```bash
  gemini-connect setup
  ```
- **Desktop Companion:** Open **Connect → Remote Web / Desktop → Proxy Setup Wizard**.
- **Scripted / automation mode:** `gemini-connect setup --json` writes exactly one JSON document to stdout (interactive prompts go to stderr). The raw tunnel token is never echoed back — use `hasTunnelToken` / `config.has_tunnel_token` to detect whether one is stored. Omitting `--port` keeps the previously saved port.

### Supported Proxy Modes

#### Option A: Cloudflare Quick Tunnel (`cloudflare_quick`) — Zero Domain

Best for getting started in seconds without owning a domain:

```bash
gemini-connect setup --mode cloudflare_quick
gemini-connect tunnel
```

- Automatically checks whether `cloudflared` is installed (and prints OS-specific install commands if missing).
- Starts a temporary `https://*.trycloudflare.com` HTTPS tunnel and prints the ready-to-copy MCP URL.
- Uses HTTP/2 over TCP (`--protocol http2`) by default so tunnels survive UDP-blocking proxies/firewalls (override via `GEMINI_CONNECT_TUNNEL_PROTOCOL=quic` or `auto`).

#### Option B: Cloudflare Named Tunnel (`cloudflare_named`) — Fixed Domain

Keep a permanent HTTPS endpoint across restarts using a Cloudflare Tunnel Token:

```bash
gemini-connect setup --mode cloudflare_named \
  --origin https://mcp.example.com \
  --tunnel-token "<CLOUDFLARE_TUNNEL_TOKEN>"
gemini-connect tunnel
```

You can also pass `--origin` and `--tunnel-token` (or `GEMINI_CONNECT_ORIGIN` / `GEMINI_CONNECT_TUNNEL_TOKEN`) directly to `gemini-connect tunnel` or `gemini-connect app`.

#### Option C: Self-Hosted Reverse Proxy (`self_hosted`) — Nginx / Caddy

If you already run Nginx or Caddy on a server/VPS forwarding traffic to the Local Daemon:

```bash
# Save config, render a minimal reverse-proxy config template, and probe https://mcp.example.com/healthz
gemini-connect setup --mode self_hosted \
  --origin https://mcp.example.com \
  --template nginx   # or --template caddy

gemini-connect serve
```

Key guarantees of the built-in templates:
- **Streamable HTTP ready:** Disables proxy buffering (`proxy_buffering off`, `proxy_request_buffering off` in Nginx; `flush_interval -1` in Caddy) and raises streaming timeouts.
- **Secret URL log protection:** Explicitly disables access logging on `/mcp/` (`access_log off;` in Nginx; `log_skip /mcp/*` in Caddy) so your 256-bit Secret URL Token is never written to proxy access logs.
- **Automatic public `/healthz` probe:** Verifies end-to-end reachability and reports specific failures (DNS lookup, TLS certificate error, proxy not forwarding to the local port, etc.).

> Note: Gemini Connect does not bundle SSH reverse-tunnel, `autossh`, or `frp` clients; self-hosted mode provides Nginx/Caddy templates and public `/healthz` diagnostics.

---

## Subagent Delegation: Drive Gemini Web from a Local Agent

`gemini-connect delegate` turns a signed-in **Gemini Web** task chat into a subagent for Claude Code, Cursor, or any local host agent. The host enqueues a task; Gemini claims it through the existing MCP app, works with the normal Gemini Connect tools, and reports back through the task bus. The host waits for a compact JSON report and independently verifies the result.

**Codex Desktop session resumption:** run `gemini-connect codex doctor` first, then use `gemini-connect codex verify` to verify access when needed, or `gemini-connect codex delegate` after readiness checks and receipt preparation. Completion reaches the original session through `codex queue`; run `gemini-connect codex receive` only for the registered job and one-time ticket, then independently review and consume the receipt. Do not mix the legacy `--continue` / `--finish` commands below with the new receipt flow; use the `--receipt` protocol for revisions and cleanup.

### Delegate from a Git worktree

From the worktree root, check readiness for the current checkout.

```bash
gemini-connect readiness --workspace "$(pwd -P)" --host codex-app-queue --require read --browser ego --json
```

The registered project is detected automatically; you can also specify its original project ID explicitly. In the result, `root` and `worktree` identify the actual checkout, while `registeredRoot` is the registered project root. Valid verification for the same project identity, host, browser, and capability can be reused. Follow `nextAction` for anything missing.

When delegating, always pass the current worktree as `--workspace` and the identified project as `--project`. `get_pending_task` returns the worktree. Pass it on each call to `read_lines`, `file_access_scope`, and similar tools. Use it as `repo_path` for `git_read` and use an absolute path under it for `read_file`. While a task is claimed, relative reads on the same project-specific connection follow its target checkout, including across tabs sharing that connection. They return to the default after the task ends. For writes and commands in a linked worktree, explicitly specify the worktree or an absolute target. Existing policies still apply. If projects conflict, the path is an ordinary subdirectory, the target has moved, or registration is no longer valid, check `git worktree list --porcelain` and the paths. Do not silently fall back to the main checkout, including when acceptance fails.

Requirements:
- This build exposes **29 tools** in the Gemini Connect MCP app, including `get_pending_task` / `report_task_done`. After upgrading, refresh the Custom MCP App in Gemini Developer Mode.
- **`--browser ego`**: use the `ego-browser` CLI and a signed-in ego lite session. Each initial task gets its own space. The CDP setup below is for the default driver.
- **`--browser cdp` (default)**: use a Chromium-based browser exposing loopback CDP:
  - **ego lite** (the usual main browser here): start it with `--remote-debugging-port=9222`; many launchers already do this.
  - **Chrome 136+**: use a dedicated profile, because the default profile no longer allows remote debugging:

    ```bash
    open -na "Google Chrome" --args \
      --remote-debugging-port=9222 \
      --user-data-dir="$HOME/.gemini-connect-chrome-profile"
    ```

  Only one browser can own port 9222. If both run, give the other a different port and add `--cdp-port` to `delegate` / `connector setup|verify`. The `Browser` field in `/json/version` is not a reliable brand check (ego lite reports Chrome); use `lsof -nP -iTCP:9222 -sTCP:LISTEN` plus `ps -p <pid> -o command=` when you need the actual app.

- Sign in to Gemini Web and make sure **Task** mode is available. Review any approval prompts and grant only the permissions needed for the task.

```bash
gemini-connect delegate \
  --project my-project \
  --prompt-file .scratch/feat/gemini/task-01.md \
  --title "fix add" \
  --app-name "Gemini Connect" \
  --acceptance "python3 -m unittest -v" \
  --timeout 900 --json
```

- `--no-wait` enqueues only; `--no-browser` prints the trigger prompt for a manually opened Gemini chat.
- `--acceptance` runs a shell command on the server when Gemini reports completion. Use only trusted checks. A failed check can trigger a retry within the same task.
- **Ego review loop:** add `--browser ego --wait --json` to the example above. For revisions, supply feedback instead of the original prompt and add `--continue PREVIOUS_TASK_ID`. Expect a new `task_id` and the same `chat_url`. If the original chat cannot be verified, stop rather than starting over. After review, run `gemini-connect delegate --browser ego --project my-project --finish FINAL_TASK_ID --json` without a prompt.
- **Claude Code:** manually enable `/subagent2gemini` in the current session (`/subagent2gemini off` stops new delegations). The host must run the waiting CLI in the background and deliver completion notifications. A successful MCP report alone does not prove the host resumed automatically.
- Exit codes: `0` completed, `2` failed, `3` needs_input, `4` needs_human, `5` timed_out, `10` service unavailable, `12` CDP unavailable, `15` rate_limited.
- The task bus lives in `control.sqlite3`; CDP is loopback-only and is not exposed through the daemon. This path uses your Gemini Web quota, not Antigravity.

### Per-project connectors & persistent tabs (parallel local directories)

By default every Gemini tab shares one secret URL and connection identity, and the target directory depends on the `project` argument the model sends. To make “one Gemini tab = one local directory” a hard boundary, register one Custom MCP App per project:

```bash
gemini-connect connector setup my-project      # mint a project URL and try to pre-fill Gemini settings
# Restart the daemon so the new URL is accepted
gemini-connect connector verify my-project     # verify the exact connector name in the Gemini @ menu
gemini-connect connector list                  # redacted project / connector / verification status
gemini-connect connector url my-project        # redacted by default; add --copy for the full URL
gemini-connect connector remove my-project     # drop the local binding and tab pointer
gemini-connect connector retire-legacy --yes   # explicitly revoke the legacy URL used by old clients
```

- The default project reuses the existing legacy token in place (URL unchanged); other projects get dedicated tokens.
- The daemon binds `token → project` into the request context. Explicit `project` mismatches, absolute paths outside the bound project, cross-project Git/task claims, and cross-project approvals are rejected. Policies, notes, and activity stay scoped by connection + project.
- `connector setup` tries to open Gemini's connected-apps entry via CDP, pre-fill the name/URL, and click Create/Save. It stops before submitting on login, CAPTCHA, OAuth, terms/consent, or an unknown form and falls back to manual steps. Use `--no-submit` to pre-fill only.
- Removing a legacy-bound project/connector revokes the old legacy URL immediately (no restart) instead of leaving it unbound.
- `delegate --browser cdp` reuses the project's previous Gemini tab (stored in `<state>/delegate_sessions.json`, mode `0600`) and keeps it open after the task for human review and context continuity. `--fresh-tab` forces a new tab; `--new-chat` keeps the tab but starts a fresh conversation.
- Connector metadata lives in `<state>/connectors.json` (mode `0600`, no tokens); tokens stay in `<state>/secret_url.json` (mode `0600`). Do not commit these files to project repositories.
- `connector verify` reports `origin_changed` when the public origin moved (common with Quick Tunnels); switch to a Named Tunnel or self-hosted proxy and update the connector URL.

---

## Remote Authentication & Security Model

### Default: `secret-url` (256-bit Secret URL Token)

Remote access defaults to `secret-url` for zero-friction onboarding:

- Endpoint format: `https://<your-origin>/mcp/<256-bit-token>` (stored with `0600` permissions in `secret_url.json`).
- **Auto-generated or custom:** The wizard automatically generates a 256-bit URL-safe token, or you can supply your own (`--secret <>=32 chars>`).
- **Trailing-slash tolerant:** Both `/mcp/<token>` and `/mcp/<token>/` are handled directly with `200 OK` — no `307` redirect failures.
- **Rotate without losing permissions:** All `secret-url` requests map to the stable connection identity `remote-secret`. Rotating the token (`gemini-connect setup --mode <mode> --rotate-secret` or clicking **Rotate Secret** in the Console) immediately invalidates the old URL while preserving every workspace permission policy you already configured.
- **One-click copy everywhere:** Copy the active remote MCP URL from either the Desktop Companion or the Browser Extension Side Panel.
- When `remote_auth = "secret-url"`, OAuth discovery (`/.well-known/oauth-*`) and `/owner/{ticket}` routes are disabled.

### Optional Advanced: `oauth` (OAuth 2.1)

When exposing Gemini Connect behind a public proxy and you want **per-client isolation**, **local pairing confirmation**, and **individual device revocation**, enable OAuth 2.1:

```bash
gemini-connect setup --mode self_hosted --origin https://mcp.example.com --auth oauth
# Or toggle "Enable OAuth 2.1 Advanced Auth" in the Desktop Companion wizard
```

- Preserves full OAuth 2.1 dynamic client registration, Google callback allowlisting, PKCE, and per-device `/revoke`.
- Confirm pairing requests via `gemini-connect approve <code>` or the OAuth pairing box in the Console (hidden by default until `oauth` mode is enabled).
- Switching `remote_auth` between `secret-url` and `oauth` **never** affects the Local Channel (`local-cli`).
- One-time file transfer tickets (`/upload/{ticket}`, `/download/{ticket}`) remain available in both authentication modes.

---

## 4-View Console, Permission Presets & File Cards

### Shared 4-View Console

Both the **Desktop Companion** (`gemini-connect app` / `gemini-connect desktop`) and the **Browser Extension Side Panel** share the same 4-view interface:

1. **Connect** — Live daemon status indicator & start/stop, **Local Gemini CLI (Recommended)** card (one-click setup & `delegate_cli` / `desktop_approval` toggle), **Remote Web / Desktop** card (Proxy Setup Wizard, copy MCP URL, rotate secret, File Cards mode), and OAuth pairing (shown only in `oauth` mode).
2. **Workspaces** — Add/remove local folders, automatically select each workspace’s remote connector (choose only when multiple remote grants apply), apply **3 beginner permission presets** — **Read-only**, **Standard Dev**, and **Full Trust** — or expand the fine-grained matrix (`read`, `write`, `delete`, `push`, `command`, `tasks`, `plugins`, `power`).
3. **Local Skills** — Discover and enable local Skills for a project and connection.
4. **Activity** — Pending approval cards pinned at the top with diff/command preview, **Global Owner Notes** input (delivered to subsequent tool calls via `_owner_messages`), one-click stop for active commands/tasks, and searchable audit history.

### Using Local Skills with Gemini Web

Manage Skills in the browser extension side panel. The Desktop Companion window can stay closed. Keep the local Gemini Connect service running, register the Native Messaging host, and connect Gemini Web to the project's MCP endpoint. When upgrading, update both components, restart the service, reload the extension and refresh any open Gemini tabs.

1. In **Local Skills**, select the project and its connection. All Skills start disabled. The project's read policy still applies.
2. The panel scans `~/.agents/skills` (`%USERPROFILE%\.agents\skills` on Windows) and the project's `.agents/skills`. Expand **Skill folders** to add a custom parent folder. Each subfolder needs a `SKILL.md` with a `name` and `description`. Rescan, search and enable individual Skills. Check the resolved path before approving a linked folder. Replacing the folder or changing the target requires fresh approval.
3. Activate the corresponding connection in Gemini Web. Select one or more Skills in the overlay's **Local Skills** picker and insert the instructions into your draft. Starting the draft with `/skill-name` preselects that Skill when the picker opens. Review and send the message yourself.
4. Optionally allow automatic matching. Gemini receives eligible Skill names and summaries when it calls `file_access_scope`. Skills marked `disable-model-invocation: true` are manual only. The model decides whether to call a tool.

`list_skills` returns enabled Skills for this project and connection. `read_skill` reads the current instructions by name. `read_skill_resource` reads supported text files under `references/`, `assets/`, `templates/`, `examples/`, `resources/` and `scripts/`. Each file must be UTF-8 and at most 256 KiB. Scripts are returned as text. Execution remains subject to existing command permissions.

These tools do not install Skills in Gemini's official library. Review the content for sensitive information before enabling a Skill. Gemini receives the text returned by each call. Disabling access prevents future reads through the Skill tools and leaves existing chat messages intact.

### Slim Web Overlay & `GC_FILES_V1` File Cards

When using **Gemini Web** with the browser extension:

- **Direct tool calls, no session tickets:** Connect once and start chatting immediately — no `GC-` session IDs to copy or maintain.
- **Slim Web Overlay:** The floating pill on `gemini.google.com` stays unobtrusive, showing connection status, quick approval actions, Skill selection, and Console shortcuts.
- **Dual-Layer Anti-Pollution Gating for File Cards (`GC_FILES_V1`):**
  1. **Local Channel hard-off:** `/mcp/local` never injects `GC_FILES_V1` prompt rules and never attaches `file_cards` metadata — Gemini CLI stays completely clean.
  2. **Remote Channel heartbeat gating (`web_file_cards`):**
     - `auto` *(default)*: Emits `file_cards` only while the browser extension is actively sending heartbeats from `gemini.google.com` (~60s TTL). If you are using Gemini Desktop without the web extension open, no raw `GC_FILES_V1` JSON is emitted and replies use normal inline backtick paths instead.
     - `on`: Always emit `file_cards` on the Remote Channel.
     - `off`: Never emit `file_cards`.
- **Works from turn 1 & macOS Finder reveal:** File cards are bound to the active daemon instance (working even on the first turn from the Gemini home page) and open/highlight the target file directly in **macOS Finder (`open -R`)**, **Windows Explorer**, or your **Linux file manager** after verifying workspace containment and symlink safety.

### Browser Extension Installation

Build both Firefox and Chromium packages from `extension/src/`:

```bash
node extension/build.mjs
# Outputs:
#   dist/firefox/  + dist/gemini-connect-firefox.zip
#   dist/chromium/ + dist/gemini-connect-chromium.zip
```

Load the unpacked folder (`dist/chromium/` in Chrome/Edge/Brave/ego lite Developer Mode, or `dist/firefox/` in Firefox), then register the native messaging host with your Chromium extension ID (32 lowercase letters `a`–`p`; find it on the browser's extensions page):

```bash
gemini-connect install-host --chrome-id <YOUR_EXTENSION_ID>
```

On macOS, `install-host` also writes the ego lite manifest under `~/Library/Application Support/com.citrolabs.ego.lite/NativeMessagingHosts`. Windows/Linux ego lite native-messaging paths are not registered yet.

---

## Background Autostart (macOS `launchd` & Windows Run key)

### macOS (`launchd` LaunchAgent)

Manage lightweight user-level background autostart for the Local Daemon (writes `~/Library/LaunchAgents/com.geminiconnect.daemon.plist`, logs to `<state_dir>/logs/`):

```bash
gemini-connect autostart install     # Install & load LaunchAgent (optional: --port, --label)
gemini-connect autostart status      # Check plist sync and launchctl load status
gemini-connect autostart uninstall   # Bootout & remove LaunchAgent
```

### Windows (per-user Run key)

Windows uses `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, so no administrator rights are required:

```powershell
gemini-connect autostart install     # Register Run key: launch app --start-hidden via pythonw.exe at login
gemini-connect autostart status      # Check whether the Run key matches the current entrypoint/port
gemini-connect autostart uninstall   # Remove the Run key
```

At login the desktop approval companion starts hidden in the system tray without a console window. The same toggle is available in the Connect view of the desktop companion.

### Linux Compatibility

Gemini Connect defines a cross-platform `AutostartBackend` interface (`backend/gemini_connect/autostart.py`) with macOS `launchd` and Windows Run-key backends:

- On **Linux**, manage `gemini-connect serve` with a `systemd --user` service unit or start it manually.

---

## Seamless Migration from Legacy `Gemini Bridge`

Upgrading from the older **Gemini Bridge** package is automatic and non-destructive:

- On the first invocation of `gemini-connect`, if the new state directory is not yet initialized and a legacy `Gemini Bridge` directory exists, Gemini Connect copies `projects.json`, `control.sqlite3`, `owner.sqlite3` (using safe SQLite online backup), `secret_url.json`, `ui_prefs.json`, and `desktop_prefs.json` into the new directory and writes a `.migrated_from_gemini_bridge` marker.
- **Legacy data is never modified or deleted** — your old `Gemini Bridge` directory remains intact as a backup.
- If the new state directory already has initialized files (or the migration marker), migration is skipped automatically.

| Platform | Legacy State Directory | New State Directory |
|---|---|---|
| **macOS** | `~/Library/Application Support/Gemini Bridge` | `~/Library/Application Support/Gemini Connect` |
| **Windows** | `%LOCALAPPDATA%\GeminiBridge` | `%LOCALAPPDATA%\GeminiConnect` |
| **Linux** | `${XDG_STATE_HOME:-~/.local/state}/gemini-bridge` | `${XDG_STATE_HOME:-~/.local/state}/gemini-connect` |

---

## CLI Quick Reference

| Command | Purpose |
|---|---|
| `gemini-connect init` | Initialize state directory and `projects.json` |
| `gemini-connect add <path> [--name ID] [--default] [--replace] [--tasks-file FILE]` | Register a workspace directory |
| `gemini-connect remove <name>` | Unregister a workspace and revoke its policies |
| `gemini-connect projects` | Print registered workspaces as JSON |
| `gemini-connect serve [--local-only] [--port PORT] [--origin URL] [--auth secret-url\|oauth]` | Run the Local Daemon (loopback / self-hosted proxy) |
| `gemini-connect tunnel [--origin URL] [--tunnel-token TOKEN] [--auth secret-url\|oauth]` | Run the Local Daemon with Cloudflare Quick or Named Tunnel |
| `gemini-connect app [--mode serve\|tunnel] [--auth ...] [--no-autostart] [--no-tray] [--start-hidden]` | Launch the unified Desktop Companion + Local Daemon |
| `gemini-connect desktop [--no-tray] [--start-hidden]` | Launch the standalone Desktop Companion UI |
| `gemini-connect cli install\|status\|uninstall [--rotate-token] [--settings-path FILE] [--json]` | Manage one-click Gemini CLI local MCP integration |
| `gemini-connect setup [--mode none\|cloudflare_quick\|cloudflare_named\|self_hosted] [--template nginx\|caddy] [--probe\|--no-probe] [--json]` | Interactive or scripted Proxy Setup Wizard |
| `gemini-connect autostart install\|status\|uninstall [--port PORT] [--label LABEL] [--json]` | Manage macOS `launchd` / Windows Run-key autostart |
| `gemini-connect connector setup\|list\|url\|verify\|remove\|retire-legacy <project> [--name NAME] [--new-token] [--rotate] [--no-open] [--no-submit] [--yes] [--json]` | Manage per-project Gemini Custom MCP App connectors |
| `gemini-connect delegate ... [--fresh-tab] [--new-chat]` | Delegate a task; reuse the project tab or force a new tab/chat |
| `gemini-connect doctor [--json] [--strict] [--no-cdp] [--cdp-port 9222]` | Read-only diagnostics with checks and next actions |
| `gemini-connect status [--json]` | Lightweight daemon/config/project status |
| `gemini-connect capabilities [--json]` | Machine-readable CLI capability catalog for agents |
| `gemini-connect onboard plan\|apply [--step ID] [--no-input] [--dry-run] [--json]` | Resumable agent-driven onboarding state machine |
| `gemini-connect approve <code>` | Approve a local OAuth 2.1 pairing code (`oauth` mode) |
| `gemini-connect install-host [--chrome-id ID]` | Register user-level browser native messaging host manifests |

`gemini-connect serve` prints the remote endpoint with the secret token redacted by default. Set `GEMINI_CONNECT_SHOW_SECRET_ENDPOINT=1` to print the full URL, or copy it with `gemini-connect connector url <project> --copy`.

---

## AI / Host-driven setup

New diagnostics and onboarding commands are designed for a Host agent with shell access (Claude Code, Cursor, Codex CLI, etc.). The agent only needs the CLI:

```bash
gemini-connect capabilities              # discover commands, risk levels, JSON support
gemini-connect doctor --json             # full read-only diagnosis + next_actions
gemini-connect onboard plan --json       # resumable step list
gemini-connect onboard apply --no-input --json
```

- Follow `nextActions` (doctor) / `nextAction` (onboard). Execute at most one `onboard apply` step per call; the command is idempotent and returns the next action.
- When a step returns `needs_human` or `needs_input`, stop and show `howTo`. Never bypass login, CAPTCHA, consent, OAuth, or Gemini's Allow cards.
- Exit codes: `0` done, `3` needs input, `4` needs human, `10` service unavailable, `12` CDP unavailable, `15` rate limited. `doctor` exits `0` by default; add `--strict` to exit `2` when the report contains failures.
- Tokens and full MCP URLs are never printed by these commands. Use `gemini-connect connector url <project> --copy` when the human needs the complete URL.
- `delegate --browser cdp` and connector verification need a Chromium CDP endpoint. By default it probes `127.0.0.1:9222` (ego lite or Google Chrome); use `--cdp-port` if the browser uses another port.
- A stable HTTPS origin (Cloudflare Named Tunnel or self-hosted reverse proxy) is required for the Gemini web connector; Quick Tunnel origins are rejected as unstable.
- This release exposes configuration through the CLI, not a separate admin MCP server.

---

## Development & Verification

Run the unified repository check (backend unit tests + frontend regression tests + Firefox/Chromium extension ZIP build & verification):

```bash
python3 scripts/check.py
```

Run individual suites:

```bash
# Backend unit tests
PYTHONPATH=backend python3 -m unittest discover -s backend/tests -v

# Frontend zero-dependency regression tests
node extension/test_frontend.mjs

# Build Firefox & Chromium extension bundles
node extension/build.mjs

# Isolated end-to-end MCP + Native Host smoke test (run from an installed venv)
python3 backend/tests/smoke.py core
python3 backend/tests/smoke.py disabled
```

Built-in assistant guidance skill: [`skills/gemini-connect-local-code/SKILL.md`](skills/gemini-connect-local-code/SKILL.md).

---

## License

Licensed under the **MIT License**. See [`LICENSE`](LICENSE) for full details.
