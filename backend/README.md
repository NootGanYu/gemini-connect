# Gemini Connect backend

Start with the [installation instructions](../README.md#quick-start) for macOS,
Linux or Windows. Install from `main` to get the current project connectors and
delegation workflow. On macOS and Linux, run `bash scripts/install.sh --desktop`
for the companion app or omit `--desktop` for a service-only install. On Windows,
run `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Desktop -Shortcut`.

For Chromium browsers, pass the extension ID shown on the extension details page
with `--chrome-id` (PowerShell `-ChromeId`). Firefox uses its manifest ID.
See [browser setup](../guides/setup.md#extension-permissions-and-local-skills)
for build instructions and [Godot](../plugins/godot/README.md) for optional plugin setup.

Register a specific project directory with `gemini-connect add /path/to/project`.
Use `gemini-connect projects` to see the current registry, and
`gemini-connect remove PROJECT_ID` to remove a registration. Edit registrations
while this instance is stopped. You may provide owner-chosen task commands using
`add --tasks-file /path/to/tasks.json`. A minimal test entry looks like this.

```json
{"test":{"argv":["python3","-m","unittest"],"timeout":120}}
```

Run `gemini-connect setup --no-probe` to select an access mode. For Gemini Web
delegation, use a stable HTTPS address, the default `secret-url` authentication
and a [project connector](../guides/setup.md#project-connectors-and-delegation-settings).

- With a Cloudflare Named Tunnel, configure the hostname and token in the wizard,
  then start the service and tunnel with `gemini-connect tunnel`. Install
  `cloudflared` separately.
- With a [self-hosted reverse proxy](../guides/setup.md#self-hosted-reverse-proxy),
  set the public origin in the wizard, forward HTTPS to the local listener
  and start `gemini-connect serve`.
- For a local MCP client only, select `none` and run `gemini-connect serve --local-only`.

Keep endpoint URLs private. With optional OAuth, confirm the browser pairing code
using `gemini-connect approve CODE`. Grant the connection access to the intended
workspace in the companion or extension.
If the default port is in use, choose a free one with `--port` or set
`GEMINI_CONNECT_PORT`. The native host reads the active port from local state.

The optional power tools are only enabled with `--enable-power` on Linux.
They require permission from logind and use the existing 60-second countdown.
For the game plugin's OS dependencies see the plugin README.

On Linux, use the same Python environment as the service to run the isolated smoke tests.

```sh
python backend/tests/smoke.py core
python backend/tests/smoke.py disabled
python backend/tests/smoke.py godot
python backend/tests/smoke.py godot --record
```

The last two commands require the installed plugin and Godot. Recording
additionally requires the Linux Xvfb and capture dependencies.
