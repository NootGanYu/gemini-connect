<h1 align="center"><img src="extension/src/icons/icon-48.png" width="32" alt=""> Gemini Connect</h1>

<p align="center"><strong>Give Claude Code and Codex Desktop a Gemini Web subagent.</strong></p>

<p align="center">
  English · <a href="README.zh-CN.md">简体中文</a> · <a href="#quick-start">Quick start</a> · <a href="guides/setup.md">Setup guide</a> · <a href="LICENSE">MIT</a>
</p>

Ask Gemini to review a diff, trace a bug or check a test failure without leaving your coding session. Gemini Connect starts a task in your signed-in browser and gives Gemini Web access to the selected checkout through MCP. **The report comes back to the agent that asked.** It checks the evidence and can send follow-up work to the same Gemini chat.

![Claude Code or Codex Desktop delegates to Gemini Web, which uses local MCP tools and reports back. The host can request two revisions in the original chat.](guides/assets/delegation.svg)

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

The browser sends a short trigger. The task and its structured report travel through the Model Context Protocol (MCP). The host can inspect [changed files, commands, tests and blockers](backend/gemini_connect/delegate_cli.py#L82-L105) directly.

| Step | What happens |
| --- | --- |
| **Delegate** | The host checks the project, worktree, permissions and notification path. It records a request and uses [ego lite](https://lite.ego.app/) to trigger a Gemini Web task. |
| **Work** | Gemini claims the task with `get_pending_task`. Its project connector gives it access to approved MCP tools for files, Git, commands and local Skills. |
| **Report** | Gemini calls `report_task_done`. Claude Code gets a background task notification. Codex Desktop queues a job ID and a one-time ticket in the original thread. The host retrieves the result from the local task store. |
| **Review** | The host checks citations, diffs or tests. It can accept once, request up to two revisions in the same chat, or take over. A duplicate notification does not authorize a second integration. |

The [delegation Skill](.claude/skills/subagent2gemini/SKILL.md) is opt-in for the current session. It handles one task per project at a time. Send `/subagent2gemini off` or `$subagent2gemini off` to stop new assignments and revisions. The host still handles any outstanding report. [More examples in Chinese](.claude/skills/subagent2gemini/README.md)

## Quick start

This walkthrough uses **macOS and the current `main` branch**. The two host Skills and the review loop landed after [v1.2.0](https://github.com/NootGanYu/gemini-connect/releases/tag/v1.2.0). For Windows, Linux or a local-only connection, see the [setup guide](guides/setup.md).

### 1. Install Gemini Connect

Use Python 3.11+ and make sure `~/.local/bin` is on your PATH.

```bash
git clone https://github.com/NootGanYu/gemini-connect.git
cd gemini-connect
bash scripts/install.sh --desktop
gemini-connect setup --no-probe
```

In the wizard, choose a **Cloudflare Named Tunnel** or a **self-hosted reverse proxy** and keep `secret-url` authentication. Start `gemini-connect tunnel` for the named tunnel or `gemini-connect serve` behind your proxy. Leave the service running. Open `gemini-connect desktop` in a second terminal to review approvals. [Proxy setup and credentials](guides/setup.md#remote-proxy-and-authentication)

The subagent flow needs a stable HTTPS address, a project-specific connector and a Gemini account with **Task mode** and **Custom MCP Apps**. Sign in to Gemini Web in [ego lite](https://lite.ego.app/). Check that your host can find the `ego-browser` Skill and run `ego-browser skill`. This flow uses your browser session and requires no Gemini API key.

### 2. Choose your host

Use both folders from [`.claude/skills/`](.claude/skills/), including their `references/` directories. Open the target project at its root in a new session.

| Host | Where to put the Skills | How results come back |
| --- | --- | --- |
| [Claude Code](https://code.claude.com/docs/en/skills) | Already available in this checkout. For another project, copy both folders into its `.claude/skills/`. | [Background task notifications](.claude/skills/subagent2gemini/references/claude-code.md) |
| [Codex Desktop](https://developers.openai.com/codex/skills/) | Copy both folders into the target project's `.agents/skills/`. Run `gemini-connect codex doctor` from the Codex session to check queue support. | [Original-thread delivery](.claude/skills/subagent2gemini/references/codex.md) |

### 3. Verify the round trip

Send the following in Claude Code, or start it with `$jinlong-gemini-init` in Codex Desktop.

```text
/jinlong-gemini-init Verify read-only access for this project using a random
temporary file. Confirm that the reply reaches this session.
```

Review the project and permissions in the local prompt. The [setup Skill](.claude/skills/jinlong-gemini-init/SKILL.md) checks the connector, has Gemini read a temporary file, verifies the completion notification and cleans up. Look for `status=ready`, `workspaceReady=true` and `hostResumeVerified=true`. Then [try the review](#try-it-on-this-repository). [Setup examples in Chinese](.claude/skills/jinlong-gemini-init/README.md)

> **What leaves your machine?** Gemini receives the task, project metadata and the contents returned by tools. The probe uses random data, but the read grant covers the project. Start with a project you can share. Keep connector URLs private. Ask for a separate write check before delegating edits.

## More ways to use Gemini Connect

| Integration | What you can do |
| --- | --- |
| [Gemini CLI](guides/setup.md#local-gemini-cli) | Work through a loopback-only MCP endpoint with its own token. No public tunnel is needed. |
| [Gemini Web and Desktop](guides/setup.md#remote-proxy-and-authentication) | Connect directly over HTTPS to search files, inspect a diff, apply a patch or run an approved test. |
| [Git worktrees](guides/setup.md#project-connectors-and-delegation-settings) | Review a feature checkout while keeping the main checkout separate. Each delegation checks the requested path against the registered project. |
| [Local Skills](guides/setup.md#extension-permissions-and-local-skills) | Enable selected Skills for a project and connection. Add instructions to a Gemini draft or allow matching by description. |
| [Desktop Companion and browser extension](guides/setup.md#extension-permissions-and-local-skills) | Review a proposed diff or command, stop running work, inspect the activity log and reveal files from Gemini Web. |
| [Web preview](plugins/web/README.md) · [Godot](plugins/godot/README.md) | Inspect a local web app at mobile and desktop sizes, or run a Godot project and inspect runtime logs with optional plugins. |

**For contributors** · [Run the checks](guides/setup.md#development-and-verification) · [CI](https://github.com/NootGanYu/gemini-connect/actions/workflows/check.yml) · [Receipt protocol](.claude/skills/subagent2gemini/references/receipts.md) · [Troubleshooting](guides/setup.md#diagnostics-and-command-reference)

Gemini Connect is an independent project released under the [MIT License](LICENSE). The Godot plugin includes a separate [GoPeak notice](plugins/godot/gemini_bridge_godot/GOPEAK_LICENSE.txt).
