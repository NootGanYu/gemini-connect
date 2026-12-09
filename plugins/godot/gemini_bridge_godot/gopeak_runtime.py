"""Connect Gemini Connect session IDs to a private, read-only GoPeak-derived runtime."""
import asyncio
import json
import secrets
import threading
import time
from pathlib import Path
from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from pydantic import Field

from gemini_connect.files import write_bytes_atomic


SCRIPT = Path(__file__).with_name("gopeak_runtime.gd").resolve()
INCOMPATIBLE = {"--script", "-s", "--check-only", "--test", "-e", "--editor", "-p",
                "--project-manager", "--main-pack", "--remote-fs", "--recovery-mode",
                "--import", "--build-solutions", "--doctool"}


def inspection_args(args, keep_running):
    if not keep_running:
        raise ValueError("inspect_runtime=true requires keep_running=true.")
    engine_args = args[:args.index("--")] if "--" in args else args
    for name in (arg.split("=", 1)[0] for arg in engine_args):
        if name in INCOMPATIBLE or name.startswith("--export"):
            raise ValueError("Runtime inspection needs a normal game scene, not " + name + ".")
    return ["--script", str(SCRIPT), *args]


class RuntimeInspector:
    def __init__(self, local_run):
        self.folder = local_run.dir / "gopeak"
        self.folder.mkdir(mode=0o700)
        local_run.env["GEMINI_CONNECT_GOPEAK_DIR"] = str(self.folder)
        self.lock = threading.Lock()

    def query(self, proc, action, params):
        with self.lock:
            if proc.poll() is not None:
                raise ValueError("This Godot session has exited.")
            nonce = secrets.token_hex(12)
            request = self.folder / "request.json"
            reply = self.folder / "reply.json"
            payload = json.dumps({"id": nonce, "command": action, "params": params}, ensure_ascii=False)
            try:
                write_bytes_atomic(request, payload.encode(), overwrite=True)
            except FileNotFoundError as exc:
                raise ValueError("This Godot session has exited.") from exc
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        raise ValueError("This Godot session exited; check get_godot_logs.")
                    if reply.is_file():
                        with reply.open("rb") as f:
                            data = f.read(128 * 1024 + 1)
                        if len(data) > 128 * 1024:
                            raise ValueError("Runtime response too large; narrow the tree or property list.")
                        result = json.loads(data)
                        if result.get("id") == nonce:
                            if result.get("type") == "error":
                                raise ValueError(result["message"])
                            del result["id"]
                            return result
                    time.sleep(.035)
                raise RuntimeError("The game did not answer in 5 seconds; check get_godot_logs. "
                                   "The runtime only responds while the engine is processing frames.")
            finally:
                request.unlink(missing_ok=True)
                reply.unlink(missing_ok=True)


def add_runtime_tool(mcp, runner):
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def godot_runtime(
        game_session_id: str,
        action: Literal["tree", "node", "metrics"] = "tree",
        node_path: Annotated[str, Field(max_length=768)] = "/root",
        depth: Annotated[int, Field(ge=0, le=6)] = 2,
        max_nodes: Annotated[int, Field(ge=1, le=150)] = 60,
        properties: Annotated[list[Annotated[str, Field(min_length=1, max_length=96)]], Field(max_length=12)] = [],
    ) -> dict:
        """Inspect a live Godot game started with run_godot(inspect_runtime=true, keep_running=true). GoPeak-derived read-only tree (absolute /root paths), node properties, or engine perf counters. Use node without properties to list names; then request specific properties. Also works with paused in-game menus and headless sessions. No editor, arbitrary method calls, property writes, or attachment to other processes."""
        session = runner.get(game_session_id)
        if not session:
            raise ValueError("Unknown Godot game_session_id.")
        inspector = session.runtime_inspector
        if inspector is None:
            raise ValueError("Start a new session using inspect_runtime=true and keep_running=true.")
        if action != "node" and properties:
            raise ValueError("properties is only used with action=node.")
        if not (node_path == "/root" or node_path.startswith("/root/")) or ":" in node_path or any(
                p in (".", "..", "") for p in node_path.split("/")[1:]):
            raise ValueError("Use an exact absolute node path from the tree, such as /root/World/Player.")
        cmd = {"tree": "get_tree", "node": "get_node", "metrics": "get_metrics"}[action]
        params = {"path": node_path, "depth": depth, "max_nodes": max_nodes,
                  "properties": list(dict.fromkeys(properties))}
        result = await asyncio.to_thread(inspector.query, session.proc, cmd, params)
        return {"game_session_id": game_session_id, **result}
