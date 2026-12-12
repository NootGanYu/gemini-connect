# Local assistant

Run `bash scripts/install.sh` at the repository root. For Chromium browsers,
pass the ID shown on the extension details page with `--chrome-id`. Repeat
the flag when you use more than one extension ID. Firefox uses the fixed ID
from its manifest. Add `--godot` to install the separate optional plugin into
the same environment.

Register a specific project directory with `gemini-connect add /path/to/project`.
Use `gemini-connect projects` to see the current registry, and
`gemini-connect remove PROJECT_ID` to remove a registration. Edit registrations
while this instance is stopped. You may provide owner-chosen task commands using
`add --tasks-file /path/to/tasks.json`. For example:

```json
{"test":{"argv":["python3","-m","unittest"],"timeout":120}}
```

Choose one service start mode:

- `gemini-connect tunnel` starts the loopback service and a temporary public HTTPS
  Quick Tunnel together. It requires the official `cloudflared` executable on
  PATH. Use the printed endpoint ending in `/mcp` when linking Gemini. A new URL
  requires linking again.
- `gemini-connect serve` uses the loopback URL. For your own HTTPS reverse proxy,
  start it with `gemini-connect serve --origin https://your-domain.example`.
  The proxy forwards to the loopback listener. Both TLS and the configured
  OAuth origin must match the address clients see.

If another service already uses the default port, choose a free one with
`--port`, or set `GEMINI_CONNECT_PORT`. The registered native host reads the
active port from owner-only local state. To approve linking, run
`gemini-connect approve CODE` with the code shown in your browser, return to the
browser and continue, then choose project permissions in the extension.
New connections have no project permissions until you grant them.

The optional power tools are only enabled with `--enable-power` on Linux.
They require permission from logind and use the existing 60-second countdown.
For the game plugin's OS dependencies see the plugin README.

Run the isolated regression with the same Python environment as the service:

```sh
python backend/tests/smoke.py core
python backend/tests/smoke.py disabled
python backend/tests/smoke.py godot
python backend/tests/smoke.py godot --record
```

The last two commands require the installed plugin and Godot. Recording
additionally requires the Linux Xvfb and capture dependencies.
