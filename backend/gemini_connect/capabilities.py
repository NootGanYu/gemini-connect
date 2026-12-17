"""Machine-readable capability catalog for agent-driven configuration."""
from __future__ import annotations

from . import __version__

SCHEMA_VERSION = 1
RISK_LEVELS = ("read-only", "mutating", "destructive")


def _command(
    name: str,
    risk: str,
    *,
    usage: str = "",
    purpose: str = "",
    json_supported: bool = False,
    requires_human: bool = False,
    subcommands: list[dict] | None = None,
) -> dict:
    item = {
        "name": name,
        "risk": risk,
        "usage": usage or f"gemini-connect {name}",
        "purpose": purpose,
        "json": json_supported,
        "requiresHuman": requires_human,
    }
    if subcommands:
        item["subcommands"] = subcommands
    return item


COMMANDS = [
    _command("init", "mutating", usage="gemini-connect init", purpose="Initialize the local state directory."),
    _command("add", "mutating", usage="gemini-connect add <path> [--name NAME] [--default]", purpose="Register a trusted project directory."),
    _command("remove", "destructive", usage="gemini-connect remove <name>", purpose="Unregister a project and remove its connector/session state."),
    _command("projects", "read-only", usage="gemini-connect projects", purpose="Print the registered projects registry as JSON."),
    _command("approve", "mutating", usage="gemini-connect approve <code>", purpose="Approve an OAuth pairing code.", requires_human=True),
    _command("install-host", "mutating", usage="gemini-connect install-host [--chrome-id ID]", purpose="Register the browser native messaging host."),
    _command("cli", "mutating", usage="gemini-connect cli <status|install|uninstall>", purpose="Manage the Gemini CLI local MCP integration.", subcommands=[
        _command("status", "read-only", usage="gemini-connect cli status [--json]", json_supported=True, purpose="Check the Gemini CLI settings entry."),
        _command("install", "mutating", usage="gemini-connect cli install [--json]", json_supported=True, purpose="Write the local MCP entry into Gemini CLI settings."),
        _command("uninstall", "destructive", usage="gemini-connect cli uninstall [--json]", json_supported=True, purpose="Remove the Gemini CLI settings entry."),
    ]),
    _command("autostart", "mutating", usage="gemini-connect autostart <status|install|uninstall>", purpose="Manage background daemon autostart.", subcommands=[
        _command("status", "read-only", usage="gemini-connect autostart status [--json]", json_supported=True, purpose="Inspect the autostart service."),
        _command("install", "mutating", usage="gemini-connect autostart install [--json]", json_supported=True, purpose="Install and start the background daemon."),
        _command("uninstall", "destructive", usage="gemini-connect autostart uninstall [--json]", json_supported=True, purpose="Stop and remove the background daemon."),
    ]),
    _command("connector", "mutating", usage="gemini-connect connector <setup|list|url|verify|remove|retire-legacy>", purpose="Manage per-project Gemini Custom MCP App connectors.", subcommands=[
        _command("setup", "mutating", usage="gemini-connect connector setup <project> [--json]", json_supported=True, requires_human=True, purpose="Create or reuse a project connector and try to register it."),
        _command("list", "read-only", usage="gemini-connect connector list [--json]", json_supported=True, purpose="List connectors with redacted URLs."),
        _command("url", "read-only", usage="gemini-connect connector url <project> [--copy] [--json]", json_supported=True, purpose="Show or copy a project MCP URL."),
        _command("verify", "mutating", usage="gemini-connect connector verify <project> [--json]", json_supported=True, requires_human=True, purpose="Verify the connector appears in the Gemini @ menu."),
        _command("remove", "destructive", usage="gemini-connect connector remove <project> [--json]", json_supported=True, purpose="Forget a project connector and its token."),
        _command("retire-legacy", "destructive", usage="gemini-connect connector retire-legacy --yes [--json]", json_supported=True, purpose="Revoke the legacy top-level secret URL."),
    ]),
    _command("setup", "mutating", usage="gemini-connect setup [--mode ...] [--json]", json_supported=True, requires_human=True, purpose="Configure the remote proxy/auth wizard."),
    _command("desktop", "mutating", usage="gemini-connect desktop", purpose="Launch the desktop approval companion."),
    _command("codex", "mutating", usage="gemini-connect codex <doctor|verify|recover|delegate|parallel|receive|status>",
             purpose="Deliver background completion to the originating Codex Desktop thread.", json_supported=True,
             subcommands=[
        _command("doctor", "read-only", usage="gemini-connect codex doctor", json_supported=True),
        _command("verify", "mutating", usage="gemini-connect codex verify --workspace PATH --project ID --task-id TASK",
                 json_supported=True, requires_human=True),
        _command("recover", "mutating", usage="gemini-connect codex recover --workspace PATH --project ID --task-id TASK",
                 json_supported=True, requires_human=True),
        _command("delegate", "mutating", usage="gemini-connect codex delegate --workspace PATH --project ID --request-id R --prompt-file PATH",
                 json_supported=True, requires_human=True),
        _command("parallel", "mutating",
                 usage="gemini-connect codex parallel --workspace PATH --project ID --plan-ref PLAN "
                       "(--prompt-file A --prompt-file B [--wait-first] [--resume] | --status | --cancel)",
                 json_supported=True, requires_human=True),
        _command("receive", "mutating", usage="gemini-connect codex receive --job JOB --ticket TICKET", json_supported=True),
        _command("status", "read-only", usage="gemini-connect codex status --job JOB", json_supported=True),
    ]),
    _command("delegate", "mutating", usage="gemini-connect delegate --project <p> --prompt ... [--json]", json_supported=True, requires_human=True, purpose="Delegate a task to a Gemini web session."),
    _command("serve", "mutating", usage="gemini-connect serve [--port PORT] [--origin URL]", purpose="Serve the MCP endpoint locally (long-running)."),
    _command("tunnel", "mutating", usage="gemini-connect tunnel [--tunnel-token TOKEN]", purpose="Serve MCP with a Cloudflare tunnel (long-running)."),
    _command("app", "mutating", usage="gemini-connect app", purpose="Start the service, tunnel, and desktop companion together."),
    _command("doctor", "read-only", usage="gemini-connect doctor [--json] [--strict] [--no-cdp]", json_supported=True, purpose="Run full read-only diagnostics and return next actions."),
    _command("status", "read-only", usage="gemini-connect status [--json]", json_supported=True, purpose="Return a lightweight daemon/config/project status."),
    _command("capabilities", "read-only", usage="gemini-connect capabilities [--json]", json_supported=True, purpose="Describe the CLI capability surface for agents."),
    _command("readiness", "read-only", usage="gemini-connect readiness --workspace PATH --host HOST", json_supported=True, purpose="核验专属权限与宿主回执。"),
    _command("workspace-init", "mutating", usage="gemini-connect workspace-init <prepare|verify|recover|consume|abandon|cleanup> --workspace PATH --host HOST", json_supported=True, requires_human=True, purpose="分步初始化并验收 Gemini Web 项目接入。"),
    _command("onboard", "mutating", usage="gemini-connect onboard <plan|apply>", purpose="Resumable onboarding state machine.", subcommands=[
        _command("plan", "read-only", usage="gemini-connect onboard plan [--json]", json_supported=True, purpose="Compute the next onboarding steps without writing state."),
        _command("apply", "mutating", usage="gemini-connect onboard apply [--step ID] [--json]", json_supported=True, requires_human=True, purpose="Execute one onboarding step and return the next action."),
    ]),
]


def build_capabilities(version: str | None = None) -> dict:
    return {
        "schemaVersion": SCHEMA_VERSION,
        "cli": {
            "name": "gemini-connect",
            "version": version or __version__,
        },
        "riskLevels": list(RISK_LEVELS),
        "commands": COMMANDS,
    }


__all__ = ["COMMANDS", "RISK_LEVELS", "SCHEMA_VERSION", "build_capabilities"]
