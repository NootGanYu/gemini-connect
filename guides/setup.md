# Setup and operations

[简体中文](setup.zh-CN.md) · [Project overview](../README.md)

Run these commands from the repository root. For the full subagent walkthrough, start with [Claude Code or Codex Desktop](../README.md#quick-start). This project builds on [Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge).

## Installation

Python 3.11 or later is required. The repository checks use Python 3.13 and Node.js 24. Node.js is needed for building and testing the extension. Cloudflare tunnels additionally require [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/).

```bash
bash scripts/install.sh --desktop
```

On macOS and Linux, omit `--desktop` for a service-only install. Optional flags are `--godot`, `--web`, and `--chrome-id <extension-id>`. The installer creates a virtual environment and links `~/.local/bin/gemini-connect`. The desktop option installs desktop dependencies and copies UI assets and the built-in Skill to the install directory. On macOS it also creates `~/Applications/Gemini Connect.app`. Set `GEMINI_CONNECT_NO_MACOS_APP=1` to use the Python desktop entry point instead.

On Windows use PowerShell.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -Desktop -Shortcut
```

Open a new terminal after installation so the updated PATH takes effect. Available options include `-Desktop`, `-Shortcut`, `-Web`, `-ChromeId <ID>` and `-PythonExe <PATH>`. See the installer for platform details. Optional plugins have separate instructions in the [Web plugin](../plugins/web/README.md) and [Godot plugin](../plugins/godot/README.md). The Godot plugin incorporates GoPeak code under its [included notice](../plugins/godot/gemini_bridge_godot/GOPEAK_LICENSE.txt).

### Verify and upgrade

Run `gemini-connect --version` and `gemini-connect readiness --help`. On macOS and Linux, if the command is missing, run `export PATH="$HOME/.local/bin:$PATH"` and add it to your shell profile. On Windows, reopen the terminal after installation to pick up the PATH change.

To upgrade, let active delegations finish, stop the service and rerun your installer from the updated source tree. Restart the service. If you use the extension, [rebuild and reload it](#extension-permissions-and-local-skills) and refresh Gemini tabs. Update any copies of the two host Skills separately.

For a locally built installer ZIP, extract it and run the installation command for your platform from its root. The bundle includes ready-to-load extensions in `dist/chromium/` and `dist/firefox/`. After an upgrade, reload the extension in your browser and refresh Gemini tabs.

The desktop companion provides the macOS menu bar and Windows system tray icons. With the service already running, launch `gemini-connect desktop --start-hidden` to show the icon and open the console from its menu. Use `--no-tray` to disable the icon. Running `serve` alone starts only the service.

### Register a workspace

For direct access from Gemini Web or Desktop, register the directory while the service is stopped. Replace the sample path with a project you trust. Omit `--default` to keep an existing default. The macOS setup Skill can also register a project during local confirmation.

```bash
gemini-connect add /path/to/project --default
gemini-connect projects
```

## Remote proxy and authentication

Choose **one** route. For the verified Web subagent flow, use a fixed HTTPS origin, `secret-url` authentication and a project connector. The service listens on loopback, by default at `http://127.0.0.1:47645`. Keep the desktop control and native messaging interfaces local.

### Cloudflare Named Tunnel

Point your tunnel hostname at the loopback service. Install `cloudflared`. Run the wizard in a private terminal, select **Cloudflare Named Tunnel**, enter the tunnel token and HTTPS origin, and keep the default authentication. Once setup completes, start the service and tunnel.

```bash
gemini-connect setup --no-probe
gemini-connect tunnel
```

For noninteractive setup, `setup --mode cloudflare_named` requires both `--origin` and `--tunnel-token`. The launch command `tunnel` can also read `GEMINI_CONNECT_TUNNEL_TOKEN`. Avoid putting secrets in shell history.

### Self-hosted reverse proxy

Replace the example origin with your own domain. Apply the generated template to your proxy, configure TLS and make sure the proxy can reach the loopback service. Choose `--template caddy` for Caddy. The project does not bundle an SSH reverse tunnel or frp client.

```bash
gemini-connect setup --mode self_hosted --origin https://mcp.example.com --template nginx --no-probe
gemini-connect serve
```

Check `https://mcp.example.com/healthz` on your domain after startup. A successful response verifies routing. The [setup Skill](../skills/gemini-init/SKILL.md) separately verifies workspace access and completion delivery.

### Temporary access

For a temporary remote session, use `gemini-connect setup --mode cloudflare_quick` followed by `gemini-connect tunnel`. The address changes on restart. Project connectors reject `trycloudflare.com` origins. Quick tunnels use HTTP/2 by default. Set `GEMINI_CONNECT_TUNNEL_PROTOCOL=quic` to request QUIC.

### Credentials

The wizard and its JSON output may contain a complete MCP URL. Keep the output out of logs and screenshots. For direct Web or Desktop use, register the HTTPS endpoint as a custom MCP app in your client, then grant that connection the required project permissions in the console.

The default remote authentication mode is `secret-url`. Treat the entire MCP URL as a password. The shared token is stored in `secret_url.json` and can be rotated by adding `--rotate-secret` to your setup command. Use `connector setup PROJECT --rotate` for a project token and update the endpoint in Gemini. A custom `--secret` accepts 32–512 letters, digits, underscores or hyphens. The optional `--auth oauth` mode supports client pairing and revocation. Approve a displayed pairing code with `gemini-connect approve <code>` or in the console. Avoid publishing state files or full URLs.

## Project connectors and delegation settings

The [initialization Skill](../skills/gemini-init/README.md) uses Ego by default. It verifies the project-specific endpoint and a real read before marking the workspace ready. The [delegation Skill](../skills/subagent2gemini/README.md) uses that proof and the original host's notification channel. Copy the two complete Skill folders from the repository as shown in [Choose your host](../README.md#2-choose-your-host). The desktop installer only bundles the separate local code Skill.

**Platform limits.** The integrated first-use authorization dialog is implemented on macOS. On other platforms, set up permissions manually if prompted. The probe requires safe file operations including `O_NOFOLLOW` and `O_DIRECTORY`. If it reports `safe_probe_unavailable`, this environment cannot complete the verified flow. Native Windows does not provide these primitives, so run the verified flow on a POSIX host (macOS or Linux) or keep using the local channel without that verification.

### Check a linked worktree

At the root of the actual checkout, run the read-only check below. Use the host reported by `gemini-connect codex doctor` for Codex Desktop. For Claude Code CLI, use `claude-code-cli`.

```bash
gemini-connect readiness --workspace "$(pwd -P)" --host codex-app-queue --require read --browser ego --json
```

Compare `root` and `worktree` with your checkout and `registeredRoot` with the registered project. The same project can reuse a valid verification for the same host, browser and access level. To change files, verify write access separately. While a task is active, use the worktree returned by `get_pending_task` for file calls and pass that directory as `repo_path` to `git_read`. Specify the checkout explicitly for writes and commands.

### Manual connectors and standalone delegation

The following commands are for managing a project connector separately. Replace `my-project` with the ID from `gemini-connect projects`. Setup and verification use a local Chromium debugging endpoint (CDP, default port 9222). Use a dedicated browser profile and keep CDP on loopback. The Skill workflow above uses Ego and does not require this CDP setup.

```bash
gemini-connect connector setup my-project --no-submit
# Restart the daemon to load a new connector
gemini-connect connector verify my-project
gemini-connect connector list
```

`--no-submit` leaves the form for you to save. For manual entry use `gemini-connect connector url my-project --copy` to copy the full URL to the clipboard. Verification checks the app name in the Gemini @ menu. Login, CAPTCHA, consent and unknown forms require human action. `connector remove my-project` removes the binding. `connector retire-legacy --yes` revokes the legacy URL. Connector metadata and credentials live in the state directory and should not be committed.

With a configured project and signed-in CDP browser, a standalone caller can request a JSON report.

```bash
gemini-connect delegate --browser cdp --project my-project --json \
  --prompt "Read README.md and list prerequisites. Do not run commands or edit files."
```

CDP can reuse a project's tab. Use `--fresh-tab` for a separate tab or `--new-chat` for a new conversation in the same tab. `--no-wait` queues only and `--no-browser` prints a trigger for manual use. `--acceptance` executes a local shell command. Only supply checks you trust.

For host-driven review, follow the [receipt protocol](../skills/subagent2gemini/references/gemini-connect-delegate.md). Use the original request for recovery after a lost notification. Do not combine receipt-based jobs with standalone `--continue` or `--finish`. If the original conversation cannot be verified, stop before resending.

## Extension, permissions and local Skills

```bash
node extension/build.mjs
```

Load `dist/chromium/` as an unpacked Chromium extension or select `dist/firefox/manifest.json` as a temporary add-on in Firefox. The build also creates ZIP files in `dist/`. Register the native host for Chromium with the 32-character extension ID shown by the browser.

```bash
gemini-connect install-host --chrome-id YOUR_EXTENSION_ID
```

On macOS the host installer also registers ego lite. Its Windows and Linux native host paths are not registered by this installer. Restart the service, reload the extension and refresh Gemini tabs after upgrading both components.

If you installed `--desktop`, run `gemini-connect desktop` to open the console for an existing service. To manage service startup from the UI, use `gemini-connect app` instead of starting a second service. The desktop companion and extension panel expose Connect, Workspaces, Local Skills and Activity. Workspaces has Read-only, Standard Dev and Full Trust presets and a finer permission matrix. Review approval previews and use Activity to stop running work or inspect the audit history.

### Share a Skill with Gemini Web

Local Skills are disabled by default and require project read permission. The panel scans `~/.agents/skills` and the workspace `.agents/skills`, and supports additional parent folders. Each Skill needs a `SKILL.md` with `name` and `description`. Check linked paths before approving them. The extension inserts selected instructions into a draft for review, and automatic matching is optional. `disable-model-invocation: true` limits a Skill to manual selection. `list_skills` shows enabled Skills, `read_skill` loads their instructions and `read_skill_resource` returns supported UTF-8 text up to 256 KiB under `references/`, `assets/`, `templates/`, `examples/`, `resources/` and `scripts/`. Scripts are returned as text and remain subject to command permissions.

In Gemini Web, use the overlay's **Local Skills** picker to insert one or more Skills. Starting a draft with `/skill-name` preselects it when the picker opens. Check the text before sending. Disabling a Skill blocks future reads through its tools and leaves existing messages intact.

Remote file cards use `web_file_cards` set to `auto`, `on` or `off`. In `auto`, an active extension heartbeat enables them.

## Autostart and migration

On macOS and Windows, manage user-level autostart with `gemini-connect autostart install`, `status` or `uninstall`. macOS uses a LaunchAgent. Windows uses the current user's Run key and starts the desktop app hidden. Linux users can start the daemon manually or manage a user service.

When the new state directory is uninitialized, the first invocation can copy legacy Gemini Bridge projects, databases, credentials and UI preferences into the Gemini Connect directory. Existing initialized state or a migration marker skips the copy. The old directory remains intact.

| Platform | Legacy state | Current state |
|---|---|---|
| macOS | `~/Library/Application Support/Gemini Bridge` | `~/Library/Application Support/Gemini Connect` |
| Windows | `%LOCALAPPDATA%\GeminiBridge` | `%LOCALAPPDATA%\GeminiConnect` |
| Linux | `${XDG_STATE_HOME:-~/.local/state}/gemini-bridge` | `${XDG_STATE_HOME:-~/.local/state}/gemini-connect` |

## Diagnostics and command reference

```bash
gemini-connect status --json
gemini-connect doctor --json
gemini-connect capabilities --json
gemini-connect onboard plan --json
```

`doctor --strict` exits with code 2 when checks fail. Review the plan before making changes. `gemini-connect onboard apply --no-input --json` applies one step at a time. Follow its next action and stop for `needs_input` or `needs_human`. `doctor --no-cdp` skips browser debugging checks. Use `--cdp-port` when the browser uses another port. If the connector reports `origin_changed`, update it for the current stable origin. If the extension cannot connect, check the daemon, native host registration, extension ID and project grant. For a linked worktree, verify registration and `git worktree list --porcelain` before retrying. Do not silently target another checkout.

Other commands include `init`, `add`, `remove`, `projects`, `serve`, `tunnel`, `app`, `desktop`, `setup` and `install-host`. Run `gemini-connect <command> --help` for current options. `serve` redacts the secret endpoint by default. `GEMINI_CONNECT_SHOW_SECRET_ENDPOINT=1` reveals it, so avoid using that setting in shared logs.

## Development and verification

To build the desktop installer ZIP, standalone wheel and both browser packages from the same icons, install Git, Node.js and uv. Run `python3 scripts/build_bundle.py` from the root of a Git checkout. The script packages the current contents of tracked files, checks the icons and writes the artifacts to `dist/`.

From a clean checkout on macOS or Linux, create a development environment with the backend dependencies. Run the focused test from the README without a Gemini account.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install ./backend
python3 -m unittest discover -s backend/tests -p test_delegate_recovery.py -k two_reworks -v
```

Run `python3 scripts/check.py` for backend tests, frontend tests and both extension builds. You can also run them separately.

```bash
PYTHONPATH=backend python3 -m unittest discover -s backend/tests -v
node extension/test_frontend.mjs
node extension/build.mjs
```

On Linux, run the additional MCP and Native Messaging checks in the installed environment. The current [smoke fixture](../backend/tests/smoke.py#L146-L148) expects five manifests. On macOS the installer registers a sixth for ego lite, so the count assertion fails there.

```bash
python3 backend/tests/smoke.py core
python3 backend/tests/smoke.py disabled
```

See the [local code Skill](../skills/gemini-connect-local-code/SKILL.md) for workspace collaboration details. The project is distributed under the [MIT License](../LICENSE), copyright 2026 Sword-New-New.
