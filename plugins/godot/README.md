# Gemini Connect Godot plugin

Install this package into the same Python environment as the core service. From
a checkout, `bash scripts/install.sh --godot` installs both. The core discovers
the installed plugin on the next launch. Use `--no-plugins` to run only the core.

Godot 4 must be available on PATH or selected with `GEMINI_CONNECT_GODOT_BIN`.
Headless runtime inspection needs Godot only. Interactive runs and capture use
Linux and a private Xvfb display. Install Xvfb, xdotool, xwininfo, xdpyinfo, ImageMagick
and FFmpeg for that mode.

`run_godot` with `keep_running=true` returns a `game_session_id`. Pass it to
follow-up tools such as `get_godot_logs` and `stop_godot`; the separate
`session_id` parameter is the Bridge chat ticket.

The application runs under your OS account. Only register and launch Godot
projects you trust. Give the Gemini connection the Godot permission for each
project separately. Captures use private local state and one-use download links.
Runtime inspection incorporates GoPeak code. See the packaged notice.
