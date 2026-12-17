<h1 align="center"><img src="extension/src/icons/icon-128.png" width="38" alt=""> Gemini Connect</h1>

<p align="center"><strong>Give Claude Code and Codex Desktop a Gemini Web subagent.</strong></p>

<p align="center">
  English · <a href="README.zh-CN.md">简体中文</a> · <a href="#quick-start">Quick start</a> · <a href="#try-it-on-this-repository">Example</a> · <a href="guides/setup.md">Setup guide</a> · <a href="LICENSE">MIT</a>
</p>

Ask Gemini Web to review a diff, trace a bug or investigate a failing test. It works in the Git checkout you authorize over MCP. **The report returns to the original coding session**, where your agent checks the evidence and can request revisions in the same Gemini chat.

Built on **[Sword-New-New/Gemini-Bridge](https://github.com/Sword-New-New/Gemini-Bridge)**. Thanks to the upstream contributors for the local tools, approvals, desktop companion and browser extension. Gemini Connect adds project-specific connectors, Git worktree selection and the subagent review loop.

## Quick start

**Install from this repository’s `main` branch** with Python 3.11+. The two host Skills and the review loop landed after v1.2.0. Alternatively, [download the main ZIP](https://github.com/NootGanYu/gemini-connect/archive/refs/heads/main.zip), extract it and run the installer for your platform from the extracted directory.

**macOS and Linux**

```bash
git clone https://github.com/NootGanYu/gemini-connect.git
cd gemini-connect
bash scripts/install.sh --desktop
export PATH="$HOME/.local/bin:$PATH"
gemini-connect --version
```

**Windows PowerShell**

```powershell
git clone https://github.com/NootGanYu/gemini-connect.git
cd gemini-connect
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -Desktop -Shortcut
```

On Windows, open a new terminal and run `gemini-connect --version`. A version number confirms installation. To work directly from Gemini Web or Desktop, [register your workspace](guides/setup.md#register-a-workspace), configure HTTPS and grant access. To delegate from a coding agent, continue below.

## Connect Gemini Web as a subagent

This walkthrough uses macOS. Check the [platform limits](guides/setup.md#project-connectors-and-delegation-settings) for first-use authorization and temporary files. Sign in to Gemini Web in [ego lite](https://lite.ego.app/) with an account that supports **Task mode** and **Custom MCP Apps**. Make sure your host can find the `ego-browser` Skill and run `ego-browser skill`. No Gemini API key is required.

### 1. Start the service

Run `gemini-connect setup --no-probe`. Keep `secret-url` authentication and choose one route with a fixed HTTPS address.

| What you have | Wizard option | Run after setup |
| --- | --- | --- |
| `cloudflared`, a fixed hostname and a tunnel token | [3 · Cloudflare Named Tunnel](guides/setup.md#cloudflare-named-tunnel) | `gemini-connect tunnel` |
| An HTTPS reverse proxy that can reach the local service | [4 · Self-hosted reverse proxy](guides/setup.md#self-hosted-reverse-proxy) | `gemini-connect serve` |

Leave the service running. Open `gemini-connect desktop` in another terminal to review approvals. Keep the wizard output private because the connection URL can contain a secret.

### 2. Choose your host

The desktop installer sets up the app. Install the two host Skills separately from [`skills/`](skills/). Keep the complete `gemini-init` and `subagent2gemini` folders, including `references/`. Open the target project at its root in a new session.

| Host | Where to put the Skills | How results come back |
| --- | --- | --- |
| [Claude Code](https://code.claude.com/docs/en/skills) | Copy both folders from this repository's `skills/` into `.claude/skills/`. For another project, copy them into its `.claude/skills/`. | [Background task notifications](skills/subagent2gemini/references/gemini-connect-delegate.md) |
| [Codex Desktop](https://developers.openai.com/codex/skills/) | Copy both folders into the target project's `.agents/skills/`. Run `gemini-connect codex doctor` from the Codex session to check queue support. | [Original-thread delivery](skills/subagent2gemini/references/gemini-connect-delegate.md) |

### 3. Verify the round trip

Send the following in Claude Code, or start it with `$gemini-init` in Codex Desktop.

```text
/gemini-init Verify read-only access for this project using a random
temporary file. Confirm that the reply reaches this session.
```

Review the project and permissions in the local prompt. The [setup Skill](skills/gemini-init/SKILL.md) checks the connector, has Gemini read a temporary file, verifies the completion notification and cleans up. Look for `status=ready`, `workspaceReady=true` and `hostResumeVerified=true`. Then [try the review](#try-it-on-this-repository). [Setup examples in Chinese](skills/gemini-init/README.md)

> **What leaves your machine?** Gemini receives the task, project metadata and the contents returned by tools. The probe uses random data, but the read grant covers the project. Start with a project you can share. Keep connector URLs private. Ask for a separate write check before delegating edits.

## Try it on this repository

After [setup](#quick-start), paste this into Claude Code. In Codex Desktop, use `$subagent2gemini` in place of `/subagent2gemini`.

```text
/subagent2gemini What happens if the host asks Gemini for a third revision?
Read only backend/gemini_connect/delegate_recovery.py and
backend/tests/test_delegate_recovery.py. Cite the guard and the test by line.
Do not edit files or run commands.
```

You can check the answer yourself. [`Receipts.review`](backend/gemini_connect/delegate_recovery.py#L217-L231) changes a third revision request to `takeover`. [The regression test](backend/tests/test_delegate_recovery.py#L178-L196) counts three tasks in total — the original and two revisions.

Suppose Gemini cites the guard but misses the test. The host can reply **“Show me the assertion that prevents a fourth task.”** Gemini keeps the conversation context. The host gets a new receipt, checks the citation and continues your original plan.

## How the loop works

![Claude Code or Codex Desktop delegates to Gemini Web, which uses local MCP tools and reports back. The host can request two revisions in the original chat.](guides/assets/delegation.svg)

The browser sends a short trigger. The task and its structured report travel through the Model Context Protocol (MCP). The host can inspect [changed files, commands, tests and blockers](backend/gemini_connect/delegate_cli.py#L82-L105) directly.

| Step | What happens |
| --- | --- |
| **Delegate** | The host checks the project, worktree, permissions and notification path. It records a request and uses [ego lite](https://lite.ego.app/) to trigger a Gemini Web task. |
| **Work** | Gemini claims the task with `get_pending_task`. Its project connector gives it access to approved MCP tools for files, Git, commands and local Skills. |
| **Report** | Gemini calls `report_task_done`. Claude Code gets a background task notification. Codex Desktop queues a job ID and a one-time ticket in the original thread. The host retrieves the result from the local task store. |
| **Review** | The host checks citations, diffs or tests. It can accept once, request up to two revisions in the same chat, or take over. A duplicate notification does not authorize a second integration. |

The [delegation Skill](skills/subagent2gemini/SKILL.md) is opt-in for the current session. It runs one task per project by default. Codex Desktop can [launch 2–8 read-only tasks](skills/subagent2gemini/README.md#同项目只读并行) on a single project connection. Use `--wait-first` to retrieve the first receipt while the remaining tasks continue. After an interruption, `gemini-connect codex parallel --resume` reschedules only tasks known to be unsent.

Send `/subagent2gemini off` or `$subagent2gemini off` to stop new assignments and revisions. The host still handles any outstanding report. [More examples in Chinese](skills/subagent2gemini/README.md)

## More ways to use Gemini Connect

| Integration | What you can do |
| --- | --- |
| [Gemini Web and Desktop](guides/setup.md#remote-proxy-and-authentication) | Connect directly over HTTPS to search files, inspect a diff, apply a patch or run an approved test. |
| [Git worktrees](guides/setup.md#project-connectors-and-delegation-settings) | Review a feature checkout while keeping the main checkout separate. Each delegation checks the requested path against the registered project. |
| [Local Skills](guides/setup.md#extension-permissions-and-local-skills) | Enable selected Skills for a project and connection. Add instructions to a Gemini draft or allow matching by description. |
| [Desktop Companion and browser extension](guides/setup.md#extension-permissions-and-local-skills) | Review a proposed diff or command, stop running work, inspect the activity log and reveal files from Gemini Web. |
| [Web preview](plugins/web/README.md) · [Godot](plugins/godot/README.md) | Inspect a local web app at mobile and desktop sizes, or run a Godot project and inspect runtime logs with optional plugins. |

> **Turn tool-call budget:** Gemini Web enforces roughly 40 MCP tool calls per user message. Batch multi-file reads (`read_project_files`, up to 20 files), patches (`patch_project_files`, up to 16 files / 80 edits), and writes (`write_project_files`, up to 16 files / 512 KiB) to save calls. When approaching the limit, run minimal verification and output an in-reply progress summary (asking the user to reply "继续" / continue) rather than creating temporary checkpoint files. In delegation mode, the driver automatically sends up to 3 continue turns by default (`--max-continues`, `0` disables) when tool progress stalls at an idle page.

**For contributors** · [Run the checks](guides/setup.md#development-and-verification) · [CI](https://github.com/NootGanYu/gemini-connect/actions/workflows/check.yml) · [Receipt protocol](skills/subagent2gemini/references/gemini-connect-delegate.md) · [Troubleshooting](guides/setup.md#diagnostics-and-command-reference)

## Upstream and license

Gemini Connect is independently maintained and distributed under the [MIT License](LICENSE) inherited from [Gemini Bridge](https://github.com/Sword-New-New/Gemini-Bridge). The original copyright notice is retained, © 2026 Sword-New-New. The Godot plugin includes a separate [GoPeak notice](plugins/godot/gemini_bridge_godot/GOPEAK_LICENSE.txt).
