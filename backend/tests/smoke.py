"""Isolated install and MCP/native host regression. Run with an installed package."""
import argparse
import asyncio
import base64
import contextlib
import hashlib
import httpx
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

from workspace_add_checks import verify_workspace_add
from owner_stop_checks import TASK_SCRIPT, verify_owner_stop
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

CLI = [sys.executable, "-m", "gemini_connect.cli"]
KEYS = "read write delete push power".split()
GOOGLE = "https://oauth-redirect.googleusercontent.com/r/bridge-fixture"


def authenticate(http, base, cli):
    created = http.post(base + "/register", json={
        "redirect_uris": [GOOGLE],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": "mcp",
    })
    created.raise_for_status()
    client_id = created.json()["client_id"]
    verifier = "v" * 48
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "client_id": client_id, "redirect_uri": GOOGLE, "response_type": "code",
        "code_challenge": challenge, "code_challenge_method": "S256",
        "scope": "mcp", "resource": base + "/mcp",
    }
    approval = http.get(base + "/authorize", params=params)
    assert approval.status_code in (302, 303), approval.text
    page = approval.headers["location"]
    code = page.rsplit("/", 1)[1]
    assert code.isascii() and code.isalnum() and len(code) == 48
    assert f"<code>{code}</code>" in http.get(page).text
    cli("approve", code)
    callback = http.get(page, params={"continue": "1"})
    assert callback.status_code == 302, callback.text
    grant_code = parse_qs(urlsplit(callback.headers["location"]).query)["code"][0]
    grant = http.post(base + "/token", data={
        "grant_type": "authorization_code", "client_id": client_id,
        "redirect_uri": GOOGLE, "code_verifier": verifier, "code": grant_code,
        "resource": base + "/mcp",
    })
    grant.raise_for_status()
    return grant.json()["access_token"]


async def verify_command_cancellation(base, project, tokens, native):
    request_id = "foreground-fixture"
    call = {
        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
        "params": {"name": "run_command", "arguments": {
            "command": "printf started > cancel-start; sleep 2; printf late > cancel-late",
        }},
    }
    notice = {
        "jsonrpc": "2.0", "method": "notifications/cancelled",
        "params": {"requestId": request_id},
    }
    async with httpx.AsyncClient(base_url=base, trust_env=False,
                                 headers={"Accept": "application/json, text/event-stream"}) as client:
        auth = {"Authorization": f"Bearer {tokens[0]}"}
        pending = asyncio.create_task(client.post("/mcp", json=call, headers=auth))
        try:
            async with asyncio.timeout(5):
                while not (project / "cancel-start").exists() and not pending.done():
                    await asyncio.sleep(0.02)
            assert (project / "cancel-start").is_file() and not pending.done()
            assert (await client.post("/mcp", json=notice)).status_code == 401
            unrelated = await client.post("/mcp", json=notice, headers={"Authorization": f"Bearer {tokens[1]}"})
            assert unrelated.status_code == 202 and not pending.done()
            assert (await client.post("/mcp", json=notice, headers=auth)).status_code == 202
            result = (await pending).json()
            assert result["result"]["isError"], result
            await asyncio.sleep(2.1)
            assert not (project / "cancel-late").exists()
            summary = native("dashboard.get")["lastToolCall"]
            assert summary["action"] == "run_command" and summary["status"] == "interrupted", summary
        finally:
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


async def smoke(folder, mode, record):
    folder = Path(folder).resolve()
    home = folder / "home"
    home.mkdir()
    state = home / "state"
    project = folder / "project"
    project.mkdir()
    file = project / "sample.txt"
    file.write_text("original\n")
    outside = folder / "private.txt"
    outside.write_text("outside")
    private = project / "escape.txt"
    private.symlink_to(outside)
    task_file = folder / "tasks.json"
    task_file.write_text(json.dumps({"check": {"argv": [sys.executable, "-c", TASK_SCRIPT]}}))
    subprocess.run(["git", "init", "-q", project], check=True)
    subprocess.run(["git", "-C", project, "add", "sample.txt"], check=True)
    subprocess.run(["git", "-C", project, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "-qm", "fixture"], check=True)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_DATA_HOME=str(home / ".local/share"), GEMINI_CONNECT_STATE_DIR=str(state))
    env.pop("GEMINI_CONNECT_ORIGIN", None)

    def cli(*args):
        return subprocess.check_output([*CLI, *map(str, args)], env=env, text=True)

    def reply(op, **fields):
        data = json.dumps({"v": 1, "op": op, **fields}).encode()
        out = subprocess.check_output([state / "native-host"], env=env,
                                      input=struct.pack("=I", len(data)) + data)
        assert struct.unpack("=I", out[:4])[0] == len(out) - 4
        return json.loads(out[4:])

    def native(op, error=None, **fields):
        result = reply(op, **fields)
        if error:
            assert not result["ok"] and result["error"]["code"] == error, result
        else:
            assert result["ok"], result
            return result["data"]

    cli("init")
    cli("add", project, "--name", "demo", "--tasks-file", task_file)
    cli("install-host", "--chrome-id", "a" * 32)
    manifests = list(home.rglob("com.geminiconnect.host.json"))
    assert len(manifests) == 5
    for path in manifests:
        parsed = json.loads(path.read_text())
        assert parsed["path"] == str(state / "native-host")
        if "allowed_origins" in parsed:
            assert parsed["allowed_origins"] == ["chrome-extension://" + "a" * 32 + "/"]
        else:
            assert parsed["allowed_extensions"] == ["gemini-connect@geminiconnect.local"]
    dash = native("dashboard.get")
    assert dash["service"]["state"] == "offline" and dash["plugins"] == []
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    if mode == "godot":
        (project / "project.godot").write_text(
            'config_version=5\n[application]\nconfig/name="Bridge Fixture"\n'
            'run/main_scene="res://main.tscn"\n[rendering]\n'
            'renderer/rendering_method="gl_compatibility"\n'
        )
        (project / "main.tscn").write_text('[gd_scene format=3]\n[node name="BridgeFixture" type="Node2D"]\n')

    launch_args = [*CLI, "serve", "--port", str(port), "--auth", "oauth"]
    if mode == "disabled":
        launch_args += ["--no-plugins"]
    with (folder / "service.log").open("w+") as log, httpx.Client(trust_env=False) as http:
        proc = subprocess.Popen(launch_args, env=env, stdout=log, stderr=log)
        try:
            for _ in range(100):
                dash = native("dashboard.get")
                if dash["enforcement"] == "active":
                    break
                if proc.poll() is not None:
                    log.seek(0)
                    raise AssertionError(log.read())
                time.sleep(0.05)
            assert dash["enforcement"] == "active", dash
            assert dash["service"]["origin"] == base and dash["service"]["port"] == port
            assert [p["permissionKey"] for p in dash["plugins"]] == (["godot"] if mode == "godot" else [])
            assert dash["projects"][0]["tasks"] == ["check"]
            assert http.post(base + "/policy.save", json={}).status_code == 404
            assert http.post(base + "/approvals.decide", json={}).status_code == 404
            assert http.post(base + "/mcp", json={}, headers={"Accept": "application/json"}).status_code == 401
            # Exercise a pending pre-upgrade code through the ordinary CLI, without "--".
            from gemini_connect.owner_auth import OwnerAuth, digest
            owner = OwnerAuth(state / "owner.sqlite3", base, "fixture")
            old_code = "-" + "x" * 31
            with owner.tx() as db:
                owner.put(db, "pending", digest(old_code), "fixture", 60, json.dumps(["fixture", {}, False]))
            cli("approve", old_code)
            with owner.tx() as db:
                assert json.loads(owner.get(db, "pending", digest(old_code))[0])[2] is True
            tokens = [authenticate(http, base, cli) for _ in range(2)]
            for _ in range(120):
                dash = native("dashboard.get")
                oauth_conns = [c for c in dash["connections"] if c["id"] != "local-cli"]
                if len(oauth_conns) == 2:
                    break
                await asyncio.sleep(0.05)
            assert len([c for c in dash["connections"] if c["id"] != "local-cli"]) == 2
            auth = OwnerAuth(state / "owner.sqlite3", base, "fixture")
            identity = (await auth.load_access_token(tokens[0])).subject

            policy = dict.fromkeys(KEYS, "deny")
            policy.update(connectionId=identity, read="allow", write="ask", tasks={"check": "allow"},
                          plugins={"godot": "ask"} if mode == "godot" else {})
            policy.update(command="ask", commandAllowPrefixes=[])
            native("policy.save", projectId="demo", policy=policy, revision=0)
            native("policy.save", error="revision_conflict", projectId="demo", policy=policy, revision=0)
            native("policy.save", error="invalid_policy", projectId="demo",
                   policy=dict(policy, plugins={"unexpected": "allow"}), revision=1)

            async with contextlib.AsyncExitStack() as stack:
                async def client(token):
                    transport = await stack.enter_async_context(httpx.AsyncClient(
                        trust_env=False, headers={"Authorization": f"Bearer {token}"},
                    ))
                    read, write, _ = await stack.enter_async_context(streamable_http_client(base + "/mcp", http_client=transport))
                    session = await stack.enter_async_context(ClientSession(read, write))
                    assert (await session.initialize()).serverInfo.name == "Gemini Connect"
                    return session

                alice, bob = await client(tokens[0]), await client(tokens[1])
                catalog = {item.name: item for item in (await alice.list_tools()).tools}
                for name in ("read_file", "list_directory", "search_files", "file_access_scope", "git_read"):
                    hints = catalog[name].annotations
                    assert hints.readOnlyHint is True and hints.destructiveHint is False, name
                assert catalog["write_file"].annotations.destructiveHint is True
                tools = set(catalog)
                assert ("run_godot" in tools) == (mode == "godot")
                assert {"read_file", "apply_patch", "search_files", "delete_file", "git_exec", "run_task"} <= tools
                assert "shutdown_pc" not in tools

                async def call(name, deny=False, via=alice, **fields):
                    result = await via.call_tool(name, fields)
                    assert result.isError == deny, (name, result.content[0].text)
                    if not deny:
                        try:
                            return json.loads(result.content[0].text)
                        except ValueError:
                            return result.content[0].text

                async def status(aid, wanted):
                    for _ in range(140):
                        result = await call("approval_status", id=aid)
                        if result["status"] == wanted:
                            return result
                        assert result["status"] in ("pending", "running"), result
                        await asyncio.sleep(0.05)
                    raise AssertionError(f"Approval did not reach {wanted}")

                assert (await call("read_file", path="sample.txt"))["content"] == "original\n"
                assert (await call("file_access_scope"))["project"] == "demo"
                assert (await call("search_files", query="original", mode="text"))["matches"]
                for repo_path in (".", str(project)):
                    result = await call("git_read", repo_path=repo_path, action="status")
                    assert result["exit_code"] == 0 and Path(result["repo_path"]) == project
                await call("read_file", path=str(private), deny=True)
                await call("read_file", path="sample.txt", via=bob, deny=True)
                await call("delete_file", path="sample.txt", mode="trash", deny=True)
                job = await call("run_task", task="check")
                assert (await call("task_status", job_id=job["job_id"]))["project"] == "demo"

                async def queue(content):
                    return (await call("write_file", path="sample.txt", content=content, overwrite=True))["id"]

                denied = await queue("not written")
                native("approvals.decide", id=denied, decision="deny")
                await status(denied, "denied")
                assert file.read_text() == "original\n"

                a = await queue("approved\n")
                assert "+approved" in native("approvals.list")["items"][0]["diff"]
                native("approvals.decide", id=a, decision="allow_once")
                await status(a, "succeeded")
                assert file.read_text() == "approved\n"

                old = await queue("stale")
                approved = await queue("policy updated")
                card = next(c for c in native("approvals.list")["items"] if c["id"] == approved)
                assert [opt["decision"] for opt in card["allowOptions"]] == ["allow_all"]
                native("approvals.decide", id=approved, decision="allow_all")
                await status(approved, "succeeded")
                await status(old, "stale")
                assert file.read_text() == "policy updated"
                current = native("dashboard.get")["policies"][0]
                assert current["revision"] == 2 and current["policy"] == dict(policy, write="allow")
                activity = native("activity.list", cursor=None)["items"]
                assert any(row["approvalId"] == old and row["status"] == "stale" for row in activity)
                assert any(row["approvalId"] == approved and row["action"] == "policy.save" for row in activity)

                if mode == "godot":
                    if not (shutil.which("godot") or os.environ.get("GEMINI_CONNECT_GODOT_BIN")):
                        raise RuntimeError("Install Godot before running the plugin smoke test.")
                    args = dict(project_path=str(project), keep_running=True, inspect_runtime=True,
                                headless=not record, interactive=record)
                    asked = await call("run_godot", **args)
                    native("approvals.decide", id=asked["id"], decision="allow_all")
                    await status(asked["id"], "succeeded")
                    assert native("dashboard.get")["policies"][0]["policy"]["plugins"] == {"godot": "allow"}
                    # The approval result carries the original text/image blocks after the receipt.
                    result = await alice.call_tool("approval_status", {"id": asked["id"]})
                    game_session_id = json.loads(result.content[1].text)["game_session_id"]
                    try:
                        await call("godot_runtime", game_session_id=game_session_id, via=bob, deny=True)
                        assert (await call("godot_runtime", game_session_id=game_session_id, action="metrics"))["data"]["nodes"] > 0
                        if record:
                            clip = await call("capture_clip", game_session_id=game_session_id, seconds=2, fps=12)
                            assert clip["frames"] >= 18
                            assert http.get(clip["animation"]["download_url"]).status_code == 200
                    finally:
                        await call("stop_godot", game_session_id=game_session_id)
            revision = native("dashboard.get")["policies"][0]["revision"]
            native("policy.save", projectId="demo", policy=dict(policy, command="allow"), revision=revision)
            await verify_command_cancellation(base, project, tokens, native)
            row = native("dashboard.get")["policies"][0]
            await verify_owner_stop(base, project, tokens[0], native, row, "check")
            if mode == "godot":
                proc.terminate()
                proc.wait(timeout=10)
                assert not (state / "runtime.json").exists()
                proc = subprocess.Popen(launch_args + ["--no-plugins"], env=env, stdout=log, stderr=log)
                for _ in range(100):
                    after = native("dashboard.get")
                    if after["enforcement"] == "active":
                        break
                    time.sleep(0.05)
                assert after["enforcement"] == "active" and after["plugins"] == []
                assert after["policies"][0]["policy"]["plugins"] == {}
            row = native("dashboard.get")["policies"][0]
            await verify_workspace_add(base, folder, tokens[0], native, row, state / "projects.json")
            print(f"PASS {mode}, native host manifests and frames, authenticated MCP, policy, and approvals")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["core", "disabled", "godot"])
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="gemini-connect-test-") as name:
        asyncio.run(smoke(Path(name), args.mode, args.record))
