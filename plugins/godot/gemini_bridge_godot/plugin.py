"""Godot tools and their project-scoped authorization rules."""
import json
import re
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from .godot_tools import add_godot_tools, cleanup_old_screenshots

LAUNCH = {"run_godot", "run_godot_sequence"}
SESSIONS = {
    "get_godot_logs", "stop_godot", "capture_screenshot", "capture_clip",
    "godot_runtime", "godot_input",
}
RIGHT = "plugin:godot"


def game_args(args):
    # CLI switches that open scripts, packs, alternate projects or output files are outside a game launch.
    i = 0
    while i < len(args) and args[i] != "--":
        key = args[i]
        if key in ("--headless", "--quit", "--verbose", "--fullscreen", "--windowed"):
            i += 1
            continue
        formats = {
            "--resolution": r"[1-9]\d{1,4}x[1-9]\d{1,4}",
            "--quit-after": r"\d{1,6}",
            "--scene": r"res://[\w/.-]+\.tscn",
            "--rendering-method": r"gl_compatibility|mobile|forward_plus",
        }
        if (
            key not in formats
            or i + 1 >= len(args)
            or not re.fullmatch(formats[key], args[i + 1])
            or ".." in args[i + 1]
        ):
            raise PermissionError("Unsupported argument for a project game launch.")
        i += 2


def resolve(resolver, cid, action, args):
    permissions = (RIGHT,)
    if action in LAUNCH:
        game_args(args["args"])
        project = None
        paths = [resolver.projects.guard(args["project_path"])]
        detail = json.dumps(args["args"], ensure_ascii=False)
    else:
        row = resolver.handle(cid, "game", args.get("game_session_id"))
        project, paths = row["project"], [Path(row["target"])]
        detail = args["game_session_id"]
    for field in ("screenshot_save_path", "save_path"):
        if args.get(field):
            paths.append(resolver.projects.guard(args[field]))
            permissions += ("write",)
    return resolver.target_scope(project, permissions, paths, action, detail)


def remember_session(engine, cid, action, scope, raw):
    if action in LAUNCH:
        receipt = json.loads(raw[0])
        if receipt.get("game_session_id"):
            engine.remember_handle(receipt["game_session_id"], "game", cid, scope)


@dataclass(frozen=True)
class GodotPlugin:
    id: str = "godot"
    name: str = "Godot Playtesting"
    description: str = "Launch games, capture clips, and inspect the runtime in an isolated session."
    permission_key: str = "godot"
    risk: str = "normal"

    def register_tools(self, ctx):
        output = ctx.state / "godot-captures"
        add_godot_tools(ctx.mcp, Path("/"), ctx.state, output, ctx.auth.issuer,
                        ctx.auth.create_download_ticket)
        ctx.register_tools(LAUNCH | SESSIONS, resolve, on_result=remember_session,
                           protects_publish=LAUNCH | {"capture_screenshot", "capture_clip", "godot_input"})
        ctx.generated_downloads(self.permission_key, output)
        ctx.cleanup.append(partial(cleanup_old_screenshots, output))


plugin = GodotPlugin()
