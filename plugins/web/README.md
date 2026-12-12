# Local web preview plugin

From the repository root, run `bash scripts/install.sh --web`. This installs the
optional Python package and Playwright's Chromium headless shell in addition to
the core. If you provide a compatible Chromium executable, export
`GEMINI_CONNECT_WEB_BROWSER_BIN` before installation and when starting the service.
On Linux, Chromium needs its usual system libraries and a working browser
sandbox. Use Playwright's Chromium system-dependency instructions if startup
reports missing libraries.

Register your development project, start its dev server bound to a loopback
address, and enable **Web 预览与截图** for the project and Gemini connection in
Bridge's permission settings. Grant project write permission when you want to
save an image into the project. The core also offers `read_image` for existing
project PNG, JPEG, WebP and GIF files.

- `web_screenshot(url, project, width, height, wait_for, full_page)` loads the
  application, waits for an optional selector, and returns one WebP image with
  errors and a one-use download link. Omit `project` to use the registered
  default project.
- `web_open` takes the same arguments and returns a `browser_session_id`.
  This identifies the browser, not the Bridge chat (`session_id`). Use
  `web_interact(browser_session_id, steps)` to click, fill, press keys, hover, scroll,
  wait, navigate, resize, change color scheme, or read text. For example:

  ```json
  [
    {"action":"fill","selector":"#name","text":"Demo"},
    {"action":"click","selector":"#submit"},
    {"action":"set_viewport","width":390,"height":844},
    {"action":"text","selector":"main"}
  ]
  ```

- The three screenshot tools accept optional `save_path`. Use a fresh project
  path such as `artifacts/preview.webp`; existing files are protected against
  overwrites. The default is a temporary capture. `web_close(browser_session_id)`
  closes the browser and discards that session's state.

When an interaction needs approval, the card lists the step count, actions and
target selectors in order. Form values are hidden from the approval summary.

Each session uses a fresh, sandboxed Chromium context. The browser can access the
original HTTP origin on `127.0.0.1`, `localhost`, or `[::1]`, including its
port. Redirects, subresources and explicit navigation follow the same
restriction. Use your dev server's same-origin reverse proxy for API and
static assets on other ports. WebSockets and service workers are disabled,
so some live reload and offline features are unavailable in this mode.
The plugin pauses new page network requests between tool calls and closes idle
sessions after about three minutes.

Run regression tests with the installed plugin environment:

```sh
python plugins/web/tests/test_web.py -v
```
