"""Seam 1 & Seam 2 tests for dual-channel local daemon, secret-url hardening, and GC_FILES_V1 gating."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx

from gemini_connect import config as gc_config
from gemini_connect import connector_store
from gemini_connect import native_host
from gemini_connect.control_store import Store
from gemini_connect.delegation import DelegationBus, DelegationError
from gemini_connect.i18n import save_ui_lang_pref
from gemini_connect.project_registry import Projects
from gemini_connect.owner_auth import (
    LOCAL_CONNECTION_ID,
    REMOTE_SECRET_CONNECTION_ID,
    OwnerAuth,
    SCOPE,
    ensure_secret_url_token,
    legacy_secret_connection_id,
    secret_connection_id,
)
from gemini_connect.service import SERVER_INSTRUCTIONS, build_app, server_instructions
from gemini_connect.settings import read_json, write_json

MCP_HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
}

INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "dual-channel-test", "version": "1.0"},
    },
}


def _policy(cid: str, **overrides) -> dict:
    base = {
        "connectionId": cid,
        "read": "deny",
        "write": "deny",
        "delete": "deny",
        "push": "deny",
        "power": "deny",
        "command": "ask",
        "commandAllowPrefixes": [],
        "tasks": {},
        "plugins": {},
    }
    base.update(overrides)
    return base


class DualChannelLocalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        save_ui_lang_pref(self.state, "en")
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "hello.txt").write_text("hello local channel\n", encoding="utf-8")
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("top secret\n", encoding="utf-8")
        write_json(
            self.state / "projects.json",
            {
                "default": "demo",
                "projects": {
                    "demo": {"root": str(self.project), "instructions": [], "tasks": {}},
                },
            },
        )

    def _native(self, origin: str, op: str, **fields):
        with patch("gemini_connect.native_host.health", return_value=(origin, {})):
            return native_host.dispatch({"v": 1, "op": op, **fields}, directory=self.state)

    def test_local_channel_standalone_auth_and_loopback_isolation(self):
        port = 48123
        local_origin = f"http://127.0.0.1:{port}"
        local_token = gc_config.ensure_local_token(self.state)
        app = build_app(
            self.state,
            port,
            nonce="local-only-nonce",
            plugins=[],
            remote_enabled=False,
        )

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51234))
                async with httpx.AsyncClient(transport=transport, base_url=local_origin) as client:
                    # Remote routes and OAuth metadata must not be exposed in local-only mode.
                    self.assertEqual((await client.post("/mcp", headers=MCP_HEADERS, json=INIT_BODY)).status_code, 404)
                    self.assertEqual((await client.get("/.well-known/oauth-authorization-server")).status_code, 404)
                    self.assertEqual((await client.get("/owner/" + "a" * 48)).status_code, 404)

                    # Missing or wrong Bearer token on /mcp/local must be rejected with 401.
                    r_no_auth = await client.post("/mcp/local", headers=MCP_HEADERS, json=INIT_BODY)
                    self.assertEqual(r_no_auth.status_code, 401)
                    r_bad_auth = await client.post(
                        "/mcp/local",
                        headers={**MCP_HEADERS, "authorization": "Bearer wrong-token-" + "x" * 32},
                        json=INIT_BODY,
                    )
                    self.assertEqual(r_bad_auth.status_code, 401)

                    # Proxy-forwarded request to /mcp/local must be rejected with 403.
                    r_forwarded = await client.post(
                        "/mcp/local",
                        headers={
                            **MCP_HEADERS,
                            "authorization": f"Bearer {local_token}",
                            "x-forwarded-for": "203.0.113.9",
                        },
                        json=INIT_BODY,
                    )
                    self.assertEqual(r_forwarded.status_code, 403)

                    # Non-loopback Host header must be rejected.
                    r_bad_host = await client.post(
                        "/mcp/local",
                        headers={
                            **MCP_HEADERS,
                            "authorization": f"Bearer {local_token}",
                            "host": "public.example.com",
                        },
                        json=INIT_BODY,
                    )
                    self.assertIn(r_bad_host.status_code, (403, 421))

                    # Valid loopback + Bearer token succeeds on /mcp/local (and /mcp/local/ without 307).
                    auth_headers = {**MCP_HEADERS, "authorization": f"Bearer {local_token}"}
                    r_ok = await client.post("/mcp/local", headers=auth_headers, json=INIT_BODY)
                    self.assertEqual(r_ok.status_code, 200, r_ok.text)
                    self.assertIn("result", r_ok.json())

                    r_slash = await client.post("/mcp/local/", headers=auth_headers, json=INIT_BODY)
                    self.assertEqual(r_slash.status_code, 200, r_slash.text)

                # Non-loopback peer IP must be rejected even with valid Bearer token.
                remote_transport = httpx.ASGITransport(app=app, client=("198.51.100.7", 54321))
                async with httpx.AsyncClient(transport=remote_transport, base_url=local_origin) as remote_client:
                    r_non_loopback = await remote_client.post(
                        "/mcp/local",
                        headers={**MCP_HEADERS, "authorization": f"Bearer {local_token}"},
                        json=INIT_BODY,
                    )
                    self.assertEqual(r_non_loopback.status_code, 403)

        asyncio.run(exercise())

    def test_local_channel_delegate_cli_boundaries_audit_stop_and_desktop_approval_switch(self):
        port = 48124
        local_origin = f"http://127.0.0.1:{port}"
        local_token = gc_config.ensure_local_token(self.state)
        app = build_app(
            self.state,
            port,
            nonce="local-delegate-nonce",
            plugins=[],
            remote_enabled=False,
        )

        async def exercise():
            auth_headers = {**MCP_HEADERS, "authorization": f"Bearer {local_token}"}
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51235))
                async with httpx.AsyncClient(transport=transport, base_url=local_origin) as client:
                    async def call_tool(name: str, arguments: dict, req_id: int = 2):
                        resp = await client.post(
                            "/mcp/local",
                            headers=auth_headers,
                            json={
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "method": "tools/call",
                                "params": {"name": name, "arguments": arguments},
                            },
                        )
                        self.assertEqual(resp.status_code, 200, resp.text)
                        return resp.json()["result"]

                    # Default delegate_cli auto-allows registered workspace reads/writes without pre-saved policy.
                    scope_res = await call_tool("file_access_scope", {})
                    self.assertFalse(scope_res["isError"], scope_res)
                    scope_data = json.loads(scope_res["content"][0]["text"])
                    self.assertEqual(scope_data["registered_projects"], ["demo"])

                    read_res = await call_tool("read_file", {"path": "hello.txt"})
                    self.assertFalse(read_res["isError"], read_res)
                    self.assertIn("hello local channel", read_res["content"][0]["text"])

                    write_res = await call_tool("write_file", {"path": "created.txt", "content": "from local cli"})
                    self.assertFalse(write_res["isError"], write_res)
                    self.assertEqual((self.project / "created.txt").read_text(encoding="utf-8"), "from local cli")

                    # Unregistered directory and sensitive state directory must still be denied.
                    outside_res = await call_tool("read_file", {"path": str(self.outside / "secret.txt")})
                    self.assertTrue(outside_res["isError"], outside_res)

                    sensitive_res = await call_tool("read_file", {"path": str(self.state / "local_token.json")})
                    self.assertTrue(sensitive_res["isError"], sensitive_res)

                    # Activity audit log clearly attributes events to local-cli.
                    activity = self._native(local_origin, "activity.list", cursor=None)
                    self.assertTrue(activity["ok"], activity)
                    items = activity["data"]["items"]
                    self.assertTrue(any(item["connectionId"] == "local-cli" and item["action"] == "write_file" and item["status"] == "succeeded" for item in items))
                    self.assertTrue(any(item["connectionId"] == "local-cli" and item["action"] == "read_file" and item["status"] == "denied" for item in items))

                    # Desktop force-stop (calls.stop) still terminates a running local-cli command.
                    marker = self.project / "cmd-started"
                    cmd_text = f"printf go > {marker}; sleep 5"
                    cmd_task = asyncio.create_task(call_tool("run_command", {"command": cmd_text}, req_id=9))
                    call_id = None
                    try:
                        async with asyncio.timeout(5):
                            while not marker.exists() or call_id is None:
                                dash = self._native(local_origin, "dashboard.get")
                                active = dash["data"]["activeCalls"]
                                if active and active[0].get("stoppable"):
                                    call_id = active[0]["id"]
                                    break
                                await asyncio.sleep(0.05)
                        stop_reply = await asyncio.to_thread(self._native, local_origin, "calls.stop", id=call_id)
                        self.assertTrue(stop_reply["ok"], stop_reply)
                        self.assertTrue(stop_reply["data"]["stopped"])
                        cmd_res = await asyncio.wait_for(cmd_task, timeout=5)
                        self.assertEqual(cmd_res["structuredContent"]["state"], "interrupted")
                    finally:
                        if not cmd_task.done():
                            cmd_task.cancel()
                            await asyncio.gather(cmd_task, return_exceptions=True)

                    # Switching local_cli_approval to desktop_approval falls back to project policies & approvals.
                    gc_config.save_config(self.state, {"local_cli_approval": "desktop_approval"})
                    # No policy saved yet -> default deny.
                    denied_res = await call_tool("read_file", {"path": "hello.txt"})
                    self.assertTrue(denied_res["isError"], denied_res)

                    # Save read=allow, write=ask for local-cli -> read works, write queues desktop approval.
                    save_reply = self._native(
                        local_origin,
                        "policy.save",
                        projectId="demo",
                        revision=0,
                        policy=_policy("local-cli", read="allow", write="ask"),
                    )
                    self.assertTrue(save_reply["ok"], save_reply)

                    allowed_read = await call_tool("read_file", {"path": "hello.txt"})
                    self.assertFalse(allowed_read["isError"], allowed_read)

                    pending_write = await call_tool("write_file", {"path": "approved.txt", "content": "needs ok"})
                    self.assertFalse(pending_write["isError"], pending_write)
                    self.assertEqual(pending_write["structuredContent"]["status"], "pending")
                    aid = pending_write["structuredContent"]["id"]
                    self.assertFalse((self.project / "approved.txt").exists())

                    decide_reply = self._native(local_origin, "approvals.decide", id=aid, decision="allow_once")
                    self.assertTrue(decide_reply["ok"], decide_reply)
                    self.assertEqual(decide_reply["data"]["connectionId"], "local-cli")
                    async with asyncio.timeout(5):
                        while not (self.project / "approved.txt").exists():
                            await asyncio.sleep(0.05)
                    self.assertEqual((self.project / "approved.txt").read_text(encoding="utf-8"), "needs ok")

        asyncio.run(exercise())


class RemoteSecretUrlTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        save_ui_lang_pref(self.state, "en")
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "note.txt").write_bytes(b"secret-url payload\n")
        write_json(
            self.state / "projects.json",
            {
                "default": "demo",
                "projects": {
                    "demo": {"root": str(self.project), "instructions": [], "tasks": {}},
                },
            },
        )

    def _native(self, origin: str, op: str, **fields):
        with patch("gemini_connect.native_host.health", return_value=(origin, {})):
            return native_host.dispatch({"v": 1, "op": op, **fields}, directory=self.state)

    def test_default_secret_url_trailing_slash_rotation_preserves_policies_and_transfer_tickets(self):
        origin = "https://remote.example.com"
        port = 48125
        secret1 = ensure_secret_url_token(self.state)
        self.assertEqual(secret_connection_id(secret1), REMOTE_SECRET_CONNECTION_ID)

        # Default auth_mode (omitted) must be secret-url when remote origin is active.
        app1 = build_app(self.state, port, origin, nonce="n1", plugins=[])

        async def run_first():
            headers = {**MCP_HEADERS, "host": "remote.example.com"}
            async with app1.router.lifespan_context(app1):
                transport = httpx.ASGITransport(app=app1)
                async with httpx.AsyncClient(
                    transport=transport, base_url=origin, follow_redirects=False
                ) as client:
                    # OAuth discovery and owner pairing endpoints must NOT be exposed in secret-url mode.
                    self.assertEqual((await client.get("/.well-known/oauth-authorization-server")).status_code, 404)
                    self.assertEqual((await client.get("/.well-known/oauth-protected-resource/mcp")).status_code, 404)
                    self.assertEqual((await client.get("/owner/" + "b" * 48)).status_code, 404)

                    # Both /mcp/<secret> and /mcp/<secret>/ return 200 directly (never 307).
                    r_exact = await client.post(f"/mcp/{secret1}", headers=headers, json=INIT_BODY)
                    self.assertEqual(r_exact.status_code, 200, r_exact.text)
                    r_slash = await client.post(f"/mcp/{secret1}/", headers=headers, json=INIT_BODY)
                    self.assertEqual(r_slash.status_code, 200, r_slash.text)

                    # Save policy on stable remote-secret identity.
                    saved = self._native(
                        origin,
                        "policy.save",
                        projectId="demo",
                        revision=0,
                        policy=_policy(REMOTE_SECRET_CONNECTION_ID, read="allow", write="allow"),
                    )
                    self.assertTrue(saved["ok"], saved)

                    # One-time download & upload transfer tickets still work in secret-url mode.
                    dl_call = await client.post(
                        f"/mcp/{secret1}/",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 10,
                            "method": "tools/call",
                            "params": {"name": "create_download_url", "arguments": {"path": "note.txt"}},
                        },
                    )
                    self.assertEqual(dl_call.status_code, 200, dl_call.text)
                    dl_res = dl_call.json()["result"]
                    self.assertFalse(dl_res["isError"], dl_res)
                    dl_url = json.loads(dl_res["content"][0]["text"])["download_url"]
                    dl_path = urlsplit(dl_url).path
                    r_dl1 = await client.get(dl_path)
                    self.assertEqual(r_dl1.status_code, 200)
                    self.assertEqual(r_dl1.text, "secret-url payload\n")
                    r_dl2 = await client.get(dl_path)
                    self.assertEqual(r_dl2.status_code, 404)

                    up_call = await client.post(
                        f"/mcp/{secret1}",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 11,
                            "method": "tools/call",
                            "params": {
                                "name": "create_upload_url",
                                "arguments": {"path": "uploaded.txt", "overwrite": True},
                            },
                        },
                    )
                    self.assertEqual(up_call.status_code, 200, up_call.text)
                    up_res = up_call.json()["result"]
                    self.assertFalse(up_res["isError"], up_res)
                    up_url = json.loads(up_res["content"][0]["text"])["upload_url"]
                    up_path = urlsplit(up_url).path
                    r_up1 = await client.put(up_path, content=b"uploaded bytes")
                    self.assertEqual(r_up1.status_code, 200, r_up1.text)
                    self.assertEqual((self.project / "uploaded.txt").read_bytes(), b"uploaded bytes")
                    r_up2 = await client.put(up_path, content=b"second try")
                    self.assertEqual(r_up2.status_code, 404)

        asyncio.run(run_first())

        # Rotate the secret URL token and rebuild the app.
        secret2 = ensure_secret_url_token(self.state, rotate=True)
        self.assertNotEqual(secret1, secret2)
        app2 = build_app(self.state, port, origin, nonce="n2", plugins=[])

        async def run_rotated():
            headers = {**MCP_HEADERS, "host": "remote.example.com"}
            async with app2.router.lifespan_context(app2):
                transport = httpx.ASGITransport(app=app2)
                async with httpx.AsyncClient(
                    transport=transport, base_url=origin, follow_redirects=False
                ) as client:
                    # Old secret is immediately rejected with 404.
                    self.assertEqual((await client.post(f"/mcp/{secret1}", headers=headers, json=INIT_BODY)).status_code, 404)
                    # New secret (and trailing slash) works and retains existing workspace read policy.
                    read_resp = await client.post(
                        f"/mcp/{secret2}/",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 20,
                            "method": "tools/call",
                            "params": {"name": "read_file", "arguments": {"path": "note.txt"}},
                        },
                    )
                    self.assertEqual(read_resp.status_code, 200, read_resp.text)
                    res = read_resp.json()["result"]
                    self.assertFalse(res["isError"], res)
                    self.assertIn("secret-url payload", res["content"][0]["text"])

        asyncio.run(run_rotated())

    def test_legacy_hashed_secret_url_policies_merge_into_remote_secret_without_touching_oauth(self):
        origin = "https://merge.example.com"
        port = 48126
        old_secret = ensure_secret_url_token(self.state)
        legacy_cid = legacy_secret_connection_id(old_secret)
        oauth_cid = "link-" + "1" * 32

        # Seed legacy owner.sqlite3 with an OAuth refresh record for oauth_cid.
        auth = OwnerAuth(self.state / "owner.sqlite3", origin, "registered project permissions")
        with auth.tx() as db:
            auth.put(
                db,
                "refresh",
                "dummy-refresh-hash",
                "oauth-client-1",
                86400,
                json.dumps({"token": "dummy-refresh-hash", "client_id": "oauth-client-1", "scopes": [SCOPE], "resource": origin + "/mcp", "subject": oauth_cid}),
            )

        # Seed control.sqlite3 with legacy secret-url policy + OAuth policy + activity history.
        store = Store(self.state / "control.sqlite3")
        with store.tx() as db:
            db.execute("INSERT INTO connections VALUES (?,?)", (legacy_cid, f"Gemini 客户端 · {legacy_cid[-8:]}"))
            db.execute("INSERT INTO connections VALUES (?,?)", (oauth_cid, f"Gemini · {oauth_cid[-8:]}"))
            db.execute(
                "INSERT INTO policies VALUES (?,?,?,?)",
                (legacy_cid, "demo", 3, json.dumps(_policy(legacy_cid, read="allow", write="ask"))),
            )
            db.execute(
                "INSERT INTO policies VALUES (?,?,?,?)",
                (oauth_cid, "demo", 2, json.dumps(_policy(oauth_cid, read="allow", write="deny"))),
            )
            store.event(db, None, legacy_cid, "demo", "read_file", "succeeded", "legacy read")

        # Boot app in secret-url mode -> legacy policy merges into remote-secret; oauth policy stays untouched.
        app = build_app(self.state, port, origin, nonce="merge-nonce", plugins=[], auth_mode="secret-url")

        with store.tx() as db:
            rev, merged = store.policy(db, REMOTE_SECRET_CONNECTION_ID, "demo")
            self.assertEqual(rev, 3)
            self.assertEqual(merged["connectionId"], REMOTE_SECRET_CONNECTION_ID)
            self.assertEqual(merged["read"], "allow")
            self.assertEqual(merged["write"], "ask")
            # Legacy secret policy row was migrated away.
            self.assertEqual(store.policy(db, legacy_cid, "demo"), (0, {}))
            # OAuth policy row was NOT touched.
            oauth_rev, oauth_pol = store.policy(db, oauth_cid, "demo")
            self.assertEqual(oauth_rev, 2)
            self.assertEqual(oauth_pol["connectionId"], oauth_cid)

        # Historical activity for legacy_cid remains queryable because connections table row was kept.
        activity = store.activity(None)
        self.assertTrue(any(item["connectionId"] == legacy_cid for item in activity["items"]))

        # Merged policy immediately allows reading via secret-url.
        async def exercise():
            headers = {**MCP_HEADERS, "host": "merge.example.com"}
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url=origin) as client:
                    resp = await client.post(
                        f"/mcp/{old_secret}",
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "tools/call",
                            "params": {"name": "read_file", "arguments": {"path": "note.txt"}},
                        },
                    )
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertFalse(resp.json()["result"]["isError"], resp.text)

        asyncio.run(exercise())


class OptionalOAuthAndChannelIsolationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        save_ui_lang_pref(self.state, "en")
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "doc.txt").write_text("oauth content\n", encoding="utf-8")
        write_json(
            self.state / "projects.json",
            {
                "default": "demo",
                "projects": {
                    "demo": {"root": str(self.project), "instructions": [], "tasks": {}},
                },
            },
        )

    def _native(self, origin: str, op: str, **fields):
        with patch("gemini_connect.native_host.health", return_value=(origin, {})):
            return native_host.dispatch({"v": 1, "op": op, **fields}, directory=self.state)

    def test_oauth_mode_full_flow_single_client_revoke_and_local_channel_independence(self):
        origin = "https://oauth.example.com"
        port = 48127
        local_origin = f"http://127.0.0.1:{port}"
        local_token = gc_config.ensure_local_token(self.state)
        google_cb = "https://oauth-redirect.googleusercontent.com/r/gemini-connect-test"
        app = build_app(self.state, port, origin, nonce="oauth-nonce", plugins=[], auth_mode="oauth")

        async def pair_client(client: httpx.AsyncClient, verifier: str):
            reg = await client.post(
                "/register",
                json={
                    "redirect_uris": [google_cb],
                    "token_endpoint_auth_method": "client_secret_post",
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "scope": SCOPE,
                },
            )
            self.assertEqual(reg.status_code, 201, reg.text)
            reg_data = reg.json()
            client_id = reg_data["client_id"]
            client_secret = reg_data.get("client_secret")
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            auth_resp = await client.get(
                "/authorize",
                params={
                    "client_id": client_id,
                    "redirect_uri": google_cb,
                    "response_type": "code",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "scope": SCOPE,
                    "resource": origin + "/mcp",
                    "state": "st-1",
                },
            )
            self.assertIn(auth_resp.status_code, (302, 303), auth_resp.text)
            owner_path = urlsplit(auth_resp.headers["location"]).path
            ticket = owner_path.rsplit("/", 1)[1]
            page = await client.get(owner_path)
            self.assertEqual(page.status_code, 200)
            self.assertIn(f"<code>{ticket}</code>", page.text)

            owner = OwnerAuth(self.state / "owner.sqlite3", origin, "registered project permissions")
            self.assertTrue(owner.approve(ticket))

            cont = await client.get(owner_path, params={"continue": "1"})
            self.assertEqual(cont.status_code, 302, cont.text)
            grant_code = parse_qs(urlsplit(cont.headers["location"]).query)["code"][0]

            # PKCE mismatch must fail.
            bad_tok = await client.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": google_cb,
                    "code_verifier": "wrong-verifier-" + "x" * 32,
                    "code": grant_code,
                    "resource": origin + "/mcp",
                },
            )
            self.assertEqual(bad_tok.status_code, 400, bad_tok.text)

            # Re-authorize a fresh code to exchange with the valid verifier.
            auth_resp2 = await client.get(
                "/authorize",
                params={
                    "client_id": client_id,
                    "redirect_uri": google_cb,
                    "response_type": "code",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "scope": SCOPE,
                    "resource": origin + "/mcp",
                    "state": "st-2",
                },
            )
            owner_path2 = urlsplit(auth_resp2.headers["location"]).path
            ticket2 = owner_path2.rsplit("/", 1)[1]
            self.assertTrue(owner.approve(ticket2))
            cont2 = await client.get(owner_path2, params={"continue": "1"})
            grant_code2 = parse_qs(urlsplit(cont2.headers["location"]).query)["code"][0]

            tok = await client.post(
                "/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": google_cb,
                    "code_verifier": verifier,
                    "code": grant_code2,
                    "resource": origin + "/mcp",
                },
            )
            self.assertEqual(tok.status_code, 200, tok.text)
            return client_id, client_secret, tok.json()["access_token"]

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51240))
                async with httpx.AsyncClient(
                    transport=transport, base_url=origin, follow_redirects=False
                ) as remote_client, httpx.AsyncClient(
                    transport=transport, base_url=local_origin, follow_redirects=False
                ) as local_client:
                    # OAuth discovery metadata is exposed in oauth mode.
                    meta = await remote_client.get("/.well-known/oauth-authorization-server")
                    self.assertEqual(meta.status_code, 200, meta.text)
                    res_meta = await remote_client.get("/.well-known/oauth-protected-resource/mcp")
                    self.assertEqual(res_meta.status_code, 200, res_meta.text)

                    # Non-Google redirect URI is rejected during dynamic registration.
                    bad_reg = await remote_client.post(
                        "/register",
                        json={
                            "redirect_uris": ["https://evil.example.com/callback"],
                            "token_endpoint_auth_method": "none",
                            "grant_types": ["authorization_code"],
                            "response_types": ["code"],
                        },
                    )
                    self.assertEqual(bad_reg.status_code, 400, bad_reg.text)

                    # Pair two independent OAuth clients.
                    client_a, secret_a, token_a = await pair_client(remote_client, "a" * 48)
                    client_b, _secret_b, token_b = await pair_client(remote_client, "b" * 48)

                    # Cross-channel token isolation:
                    # - OAuth token must NOT authenticate /mcp/local
                    # - local_token must NOT authenticate /mcp
                    self.assertEqual(
                        (
                            await local_client.post(
                                "/mcp/local",
                                headers={**MCP_HEADERS, "authorization": f"Bearer {token_a}"},
                                json=INIT_BODY,
                            )
                        ).status_code,
                        401,
                    )
                    self.assertEqual(
                        (
                            await remote_client.post(
                                "/mcp",
                                headers={**MCP_HEADERS, "authorization": f"Bearer {local_token}"},
                                json=INIT_BODY,
                            )
                        ).status_code,
                        401,
                    )

                    # Both OAuth clients initialize cleanly, and local-cli works simultaneously.
                    for tok in (token_a, token_b):
                        r = await remote_client.post(
                            "/mcp",
                            headers={**MCP_HEADERS, "authorization": f"Bearer {tok}"},
                            json=INIT_BODY,
                        )
                        self.assertEqual(r.status_code, 200, r.text)

                    local_read = await local_client.post(
                        "/mcp/local",
                        headers={**MCP_HEADERS, "authorization": f"Bearer {local_token}"},
                        json={
                            "jsonrpc": "2.0",
                            "id": 5,
                            "method": "tools/call",
                            "params": {"name": "read_file", "arguments": {"path": "doc.txt"}},
                        },
                    )
                    self.assertEqual(local_read.status_code, 200, local_read.text)
                    self.assertIn("oauth content", local_read.json()["result"]["content"][0]["text"])

                    # Revoke ONLY client_a via /revoke -> client_a fails (401), client_b & local-cli keep working.
                    revoke_data = {"token": token_a, "client_id": client_a}
                    if secret_a:
                        revoke_data["client_secret"] = secret_a
                    rev = await remote_client.post("/revoke", data=revoke_data)
                    self.assertEqual(rev.status_code, 200, rev.text)

                    self.assertEqual(
                        (
                            await remote_client.post(
                                "/mcp",
                                headers={**MCP_HEADERS, "authorization": f"Bearer {token_a}"},
                                json=INIT_BODY,
                            )
                        ).status_code,
                        401,
                    )
                    self.assertEqual(
                        (
                            await remote_client.post(
                                "/mcp",
                                headers={**MCP_HEADERS, "authorization": f"Bearer {token_b}"},
                                json=INIT_BODY,
                            )
                        ).status_code,
                        200,
                    )
                    self.assertEqual(
                        (
                            await local_client.post(
                                "/mcp/local",
                                headers={**MCP_HEADERS, "authorization": f"Bearer {local_token}"},
                                json=INIT_BODY,
                            )
                        ).status_code,
                        200,
                    )

        asyncio.run(exercise())

        # Switching remote_auth back to secret-url leaves local-cli completely unaffected with the same local_token.
        app_secret = build_app(self.state, port, origin, nonce="secret-nonce", plugins=[], auth_mode="secret-url")

        async def verify_after_switch():
            async with app_secret.router.lifespan_context(app_secret):
                transport = httpx.ASGITransport(app=app_secret, client=("127.0.0.1", 51241))
                async with httpx.AsyncClient(transport=transport, base_url=local_origin) as local_client:
                    r = await local_client.post(
                        "/mcp/local",
                        headers={**MCP_HEADERS, "authorization": f"Bearer {local_token}"},
                        json={
                            "jsonrpc": "2.0",
                            "id": 6,
                            "method": "tools/call",
                            "params": {"name": "read_file", "arguments": {"path": "doc.txt"}},
                        },
                    )
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertIn("oauth content", r.json()["result"]["content"][0]["text"])

        asyncio.run(verify_after_switch())


class FileCardsDualLayerGatingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        save_ui_lang_pref(self.state, "en")
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "sample.py").write_text("print('hi')\n", encoding="utf-8")
        write_json(
            self.state / "projects.json",
            {
                "default": "demo",
                "projects": {
                    "demo": {"root": str(self.project), "instructions": [], "tasks": {}},
                },
            },
        )

    def _native(self, origin: str, op: str, **fields):
        with patch("gemini_connect.native_host.health", return_value=(origin, {})):
            return native_host.dispatch({"v": 1, "op": op, **fields}, directory=self.state)

    def test_dual_layer_gating_local_hard_off_and_remote_heartbeat_ttl_matrix(self):
        origin = "https://cards.example.com"
        port = 48128
        local_origin = f"http://127.0.0.1:{port}"
        local_token = gc_config.ensure_local_token(self.state)
        secret = ensure_secret_url_token(self.state)
        now = [1000.0]

        app = build_app(
            self.state,
            port,
            origin,
            nonce="cards-nonce",
            plugins=[],
            auth_mode="secret-url",
            secret_token=secret,
            clock=lambda: now[0],
            heartbeat_ttl=60.0,
        )

        async def exercise():
            remote_headers = {**MCP_HEADERS, "host": "cards.example.com"}
            local_headers = {**MCP_HEADERS, "authorization": f"Bearer {local_token}"}
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 51250))
                async with httpx.AsyncClient(transport=transport, base_url=origin) as remote_client, httpx.AsyncClient(
                    transport=transport, base_url=local_origin
                ) as local_client:
                    # 1. Local initialize instructions must NEVER mention GC_FILES_V1 or file_cards.
                    local_init = (await local_client.post("/mcp/local", headers=local_headers, json=INIT_BODY)).json()["result"]
                    for forbidden in ("GC_FILES_V1", "file_cards", "file_card_reply", "fileRef"):
                        self.assertNotIn(forbidden, local_init["instructions"])

                    # Remote initialize instructions include conditionalized GC_FILES_V1 guidance.
                    remote_init = (await remote_client.post(f"/mcp/{secret}", headers=remote_headers, json=INIT_BODY)).json()["result"]
                    self.assertIn("GC_FILES_V1", remote_init["instructions"])
                    self.assertIn("inline backticks", remote_init["instructions"])
                    self.assertIn("file_cards", remote_init["instructions"])

                    # Allow remote-secret to read demo.
                    saved = self._native(
                        origin,
                        "policy.save",
                        projectId="demo",
                        revision=0,
                        policy=_policy(REMOTE_SECRET_CONNECTION_ID, read="allow"),
                    )
                    self.assertTrue(saved["ok"], saved)

                    async def remote_read():
                        resp = await remote_client.post(
                            f"/mcp/{secret}",
                            headers=remote_headers,
                            json={
                                "jsonrpc": "2.0",
                                "id": 10,
                                "method": "tools/call",
                                "params": {"name": "read_file", "arguments": {"path": "sample.py"}},
                            },
                        )
                        self.assertEqual(resp.status_code, 200, resp.text)
                        res = resp.json()["result"]
                        self.assertFalse(res["isError"], res)
                        return json.loads(res["content"][0]["text"])

                    async def local_read():
                        resp = await local_client.post(
                            "/mcp/local",
                            headers=local_headers,
                            json={
                                "jsonrpc": "2.0",
                                "id": 11,
                                "method": "tools/call",
                                "params": {"name": "read_file", "arguments": {"path": "sample.py"}},
                            },
                        )
                        self.assertEqual(resp.status_code, 200, resp.text)
                        res = resp.json()["result"]
                        self.assertFalse(res["isError"], res)
                        return json.loads(res["content"][0]["text"])

                    # 2. Default web_file_cards="auto": without heartbeat, remote omits file_cards.
                    data_no_hb = await remote_read()
                    self.assertNotIn("file_cards", data_no_hb)
                    self.assertNotIn("file_card_reply", data_no_hb)

                    # Send extension.heartbeat via native control plane -> remote now attaches file_cards.
                    hb = await asyncio.to_thread(self._native, origin, "extension.heartbeat")
                    self.assertTrue(hb["ok"], hb)
                    self.assertTrue(hb["data"]["active"])

                    data_with_hb = await remote_read()
                    self.assertEqual(len(data_with_hb.get("file_cards", [])), 1)
                    self.assertIn("GC_FILES_V1", data_with_hb["file_card_reply"]["block"])
                    ref = data_with_hb["file_cards"][0]["fileRef"]
                    resolved = await asyncio.to_thread(self._native, origin, "fileCards.resolve", fileRef=ref)
                    self.assertTrue(resolved["ok"], resolved)
                    self.assertEqual(resolved["data"]["path"], str(self.project / "sample.py"))

                    # Local channel STILL omits file_cards even while heartbeat is active.
                    local_data = await local_read()
                    self.assertNotIn("file_cards", local_data)
                    self.assertNotIn("file_card_reply", local_data)

                    # Advance clock within TTL (59s) -> still active; at 61s -> expired -> omitted.
                    now[0] += 59.0
                    self.assertIn("file_cards", await remote_read())
                    now[0] += 2.0
                    data_expired = await remote_read()
                    self.assertNotIn("file_cards", data_expired)
                    self.assertNotIn("file_card_reply", data_expired)

                    # 3. web_file_cards="off": even with fresh heartbeat, remote omits file_cards.
                    gc_config.save_config(self.state, {"web_file_cards": "off"})
                    hb2 = await asyncio.to_thread(self._native, origin, "extension.heartbeat")
                    self.assertTrue(hb2["ok"], hb2)
                    data_off = await remote_read()
                    self.assertNotIn("file_cards", data_off)
                    self.assertNotIn("file_card_reply", data_off)

                    # 4. web_file_cards="on": even after heartbeat expires, remote attaches file_cards,
                    #    while local channel STILL never attaches file_cards.
                    now[0] += 120.0
                    gc_config.save_config(self.state, {"web_file_cards": "on"})
                    data_on = await remote_read()
                    self.assertEqual(len(data_on.get("file_cards", [])), 1)
                    self.assertIn("file_card_reply", data_on)

                    local_data_on = await local_read()
                    self.assertNotIn("file_cards", local_data_on)
                    self.assertNotIn("file_card_reply", local_data_on)

        asyncio.run(exercise())


class RuntimeVisibilityAndCliDefaultsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        save_ui_lang_pref(self.state, "en")
        self.project = self.root / "demo"
        self.project.mkdir()
        write_json(
            self.state / "projects.json",
            {
                "default": "demo",
                "projects": {
                    "demo": {"root": str(self.project), "instructions": [], "tasks": {}},
                },
            },
        )

    def test_dashboard_and_desktop_info_expose_auth_mode_mcp_path_local_channel_and_web_file_cards(self):
        from gemini_connect.desktop_ui import DesktopBridgeApi

        origin = "https://vis.example.com"
        port = 48129
        secret = ensure_secret_url_token(self.state)
        gc_config.save_config(
            self.state,
            {
                "remote_enabled": True,
                "remote_auth": "secret-url",
                "web_file_cards": "auto",
                "local_cli_approval": "delegate_cli",
            },
        )
        app = build_app(self.state, port, origin, nonce="vis-nonce", plugins=[])

        write_json(
            self.state / "runtime.json",
            {
                "port": port,
                "origin": origin,
                "nonce": "vis-nonce",
                "remoteEnabled": True,
                "authMode": "secret-url",
                "mcpPath": f"/mcp/{secret}",
                "localChannel": {
                    "enabled": True,
                    "path": "/mcp/local",
                    "url": f"http://127.0.0.1:{port}/mcp/local",
                    "connectionId": LOCAL_CONNECTION_ID,
                    "approvalMode": "delegate_cli",
                },
                "webFileCards": "auto",
            },
        )

        # Simulate online health reading runtime.json (without needing a real TCP socket).
        online_service = {
            "port": port,
            "version": "fixture",
            "origin": origin,
            "remoteEnabled": True,
            "authMode": "secret-url",
            "mcpPath": f"/mcp/{secret}",
            "mcpEndpoint": f"{origin}/mcp/{secret}",
            "localChannel": {
                "enabled": True,
                "path": "/mcp/local",
                "url": f"http://127.0.0.1:{port}/mcp/local",
                "connectionId": LOCAL_CONNECTION_ID,
                "approvalMode": "delegate_cli",
            },
            "webFileCards": "auto",
        }
        with patch("gemini_connect.native_host.health", return_value=(origin, online_service)):
            dash_reply = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)
        self.assertTrue(dash_reply["ok"], dash_reply)
        dash = dash_reply["data"]
        self.assertEqual(dash["authMode"], "secret-url")
        self.assertEqual(dash["mcpPath"], f"/mcp/{secret}")
        self.assertEqual(dash["mcpEndpoint"], f"{origin}/mcp/{secret}")
        self.assertTrue(dash["remoteEnabled"])
        self.assertEqual(dash["webFileCards"], "auto")
        self.assertEqual(dash["localChannel"]["path"], "/mcp/local")
        self.assertEqual(dash["localChannel"]["url"], f"http://127.0.0.1:{port}/mcp/local")
        self.assertEqual(dash["localChannel"]["connectionId"], LOCAL_CONNECTION_ID)
        self.assertEqual(dash["localChannel"]["approvalMode"], "delegate_cli")
        self.assertTrue(dash["localChannel"]["enabled"])
        self.assertNotIn("token", dash["localChannel"])
        self.assertEqual(dash["service"]["authMode"], "secret-url")
        self.assertEqual(dash["service"]["mcpPath"], f"/mcp/{secret}")
        self.assertEqual(dash["service"]["webFileCards"], "auto")

        # Desktop companion bridge exposes matching fields (fully isolated from host settings/launchctl).
        from gemini_connect.proxy_adapters import CloudflaredTunnelAdapter

        api = DesktopBridgeApi(
            self.state,
            cli_settings_path=self.state / "gemini_settings.json",
            autostart_platform="win32",
            tunnel_adapter=CloudflaredTunnelAdapter(which_fn=lambda: None),
        )
        info = api.get_desktop_info()
        self.assertEqual(info["authMode"], "secret-url")
        self.assertEqual(info["mcpPath"], f"/mcp/{secret}")
        self.assertEqual(info["mcpEndpoint"], f"{origin}/mcp/{secret}")
        self.assertEqual(info["webFileCards"], "auto")
        self.assertEqual(info["localChannel"]["url"], f"http://127.0.0.1:{port}/mcp/local")

        # Even when health() returns minimal {} (like mocked tests), catalog fills channel metadata.
        with patch("gemini_connect.native_host.health", return_value=(origin, {})):
            dash_min = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)["data"]
        self.assertEqual(dash_min["authMode"], "secret-url")
        self.assertEqual(dash_min["mcpPath"], f"/mcp/{secret}")
        self.assertEqual(dash_min["webFileCards"], "auto")
        self.assertEqual(dash_min["localChannel"]["path"], "/mcp/local")

        # Offline dashboard still exposes config defaults cleanly.
        (self.state / "runtime.json").unlink()
        gc_config.save_config(self.state, {"web_file_cards": "off", "local_cli_approval": "desktop_approval"})
        with patch("gemini_connect.native_host.health", return_value=(None, {})):
            dash_off = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)["data"]
        self.assertEqual(dash_off["service"]["state"], "offline")
        self.assertEqual(dash_off["authMode"], "secret-url")
        self.assertEqual(dash_off["webFileCards"], "off")
        self.assertEqual(dash_off["localChannel"]["approvalMode"], "desktop_approval")
        self.assertFalse(dash_off["localChannel"]["enabled"])

        # Verify app was constructed cleanly (referenced to satisfy linters).
        self.assertIsNotNone(app)

    def test_cli_run_writes_runtime_metadata_for_local_only_and_default_secret_url(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from gemini_connect import cli

        captured_runtime = []
        captured_server_kwargs = []

        def fake_server(*args, **kwargs):
            captured_server_kwargs.append((args, kwargs))

            class DummyServer:
                def run(self, sockets=None):
                    captured_runtime.append(read_json(self.state_dir / "runtime.json", {}))

            svc = DummyServer()
            svc.state_dir = Path(args[0])
            return svc

        fake_sock = MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        fake_sock.getsockname.return_value = ("127.0.0.1", 48200)

        # 1. Local-only serve (no --origin, no --auth) starts cleanly with localChannel and remoteEnabled=False.
        local_args = SimpleNamespace(
            command="serve",
            port=48200,
            no_plugins=True,
            plugin=None,
            enable_power=False,
            origin=None,
            auth=None,
            approval_wait=None,
            local_only=False,
        )
        with patch("gemini_connect.cli.socket.socket", return_value=fake_sock), patch(
            "gemini_connect.service.server", side_effect=fake_server
        ):
            cli.run(self.state, local_args)

        rt_local = captured_runtime[-1]
        self.assertFalse(rt_local["remoteEnabled"])
        self.assertEqual(rt_local["authMode"], "secret-url")
        self.assertEqual(rt_local["mcpPath"], "")
        self.assertEqual(rt_local["localChannel"]["path"], "/mcp/local")
        self.assertEqual(rt_local["localChannel"]["url"], "http://127.0.0.1:48200/mcp/local")
        self.assertEqual(rt_local["localChannel"]["connectionId"], LOCAL_CONNECTION_ID)
        self.assertEqual(rt_local["webFileCards"], "auto")
        self.assertNotIn("token", rt_local["localChannel"])
        self.assertFalse(captured_server_kwargs[-1][1]["remote_enabled"])

        # 2. Remote serve with --origin (no --auth) defaults to secret-url!
        remote_args = SimpleNamespace(
            command="serve",
            port=48201,
            no_plugins=True,
            plugin=None,
            enable_power=False,
            origin="https://my-proxy.example.com",
            auth=None,
            approval_wait=None,
            local_only=False,
        )
        with patch("gemini_connect.cli.socket.socket", return_value=fake_sock), patch(
            "gemini_connect.service.server", side_effect=fake_server
        ):
            cli.run(self.state, remote_args)

        rt_remote = captured_runtime[-1]
        self.assertTrue(rt_remote["remoteEnabled"])
        self.assertEqual(rt_remote["authMode"], "secret-url")
        self.assertTrue(rt_remote["mcpPath"].startswith("/mcp/"))
        self.assertGreater(len(rt_remote["mcpPath"]), 36)
        self.assertEqual(rt_remote["localChannel"]["url"], "http://127.0.0.1:48201/mcp/local")
        self.assertEqual(captured_server_kwargs[-1][1]["auth_mode"], "secret-url")
        self.assertTrue(captured_server_kwargs[-1][1]["remote_enabled"])

    def test_maybe_migrate_legacy_state_does_not_pollute_isolated_state_dirs(self):
        fake_legacy = self.root / "legacy-bridge"
        fake_legacy.mkdir()
        write_json(fake_legacy / "projects.json", {"default": "host", "projects": {"host": {"root": "/host"}}})
        isolated = self.root / "isolated-test-state"

        # With GEMINI_CONNECT_STATE_DIR set (and no GEMINI_BRIDGE_STATE_DIR), auto-migration must skip.
        env = {"GEMINI_CONNECT_STATE_DIR": str(isolated)}
        with patch.dict(os.environ, env, clear=False), patch(
            "gemini_connect.config.legacy_state_dir", return_value=fake_legacy
        ):
            os.environ.pop("GEMINI_BRIDGE_STATE_DIR", None)
            res = gc_config.maybe_migrate_legacy_state(isolated)
        self.assertFalse(res["migrated"])
        self.assertFalse((isolated / "projects.json").exists())

    def test_real_loopback_daemon_cli_run_end_to_end_health_and_dual_channel_http(self):
        import socket
        import threading
        from types import SimpleNamespace
        from gemini_connect import cli

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        (self.project / "live.txt").write_text("live daemon ok\n", encoding="utf-8")
        stop_event = threading.Event()
        ready = threading.Event()
        errors: list[BaseException] = []

        args = SimpleNamespace(
            command="serve",
            port=port,
            no_plugins=True,
            plugin=None,
            enable_power=False,
            origin=None,
            auth="secret-url",
            approval_wait=None,
            local_only=False,
        )

        def on_ready(_origin, _service, _mcp_path, _auth_mode):
            ready.set()

        def worker():
            try:
                cli.run(self.state, args, on_ready=on_ready, stop_event=stop_event)
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)
                ready.set()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        try:
            self.assertTrue(ready.wait(timeout=5.0), "Daemon failed to signal ready")
            self.assertEqual(errors, [])

            # Wait until real unmocked native_host.health() succeeds against 127.0.0.1:<port>/healthz.
            dash = None
            for _ in range(60):
                reply = native_host.dispatch({"v": 1, "op": "dashboard.get"}, directory=self.state)
                if reply["ok"] and reply["data"]["service"]["state"] == "ready":
                    dash = reply["data"]
                    break
                threading.Event().wait(0.05)
            self.assertIsNotNone(dash, "Real native_host dashboard.get did not reach ready state")
            self.assertEqual(dash["authMode"], "secret-url")
            self.assertTrue(dash["remoteEnabled"])
            self.assertTrue(dash["mcpPath"].startswith("/mcp/"))
            self.assertEqual(dash["localChannel"]["url"], f"http://127.0.0.1:{port}/mcp/local")
            self.assertEqual(dash["webFileCards"], "auto")

            local_token = gc_config.read_local_token(self.state)
            self.assertIsNotNone(local_token)

            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, follow_redirects=False) as http:
                # Local channel read succeeds with Bearer token and omits file_cards.
                r_local = http.post(
                    "/mcp/local",
                    headers={**MCP_HEADERS, "authorization": f"Bearer {local_token}"},
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "read_file", "arguments": {"path": "live.txt"}},
                    },
                )
                self.assertEqual(r_local.status_code, 200, r_local.text)
                local_payload = json.loads(r_local.json()["result"]["content"][0]["text"])
                self.assertIn("live daemon ok", local_payload["content"])
                self.assertNotIn("file_cards", local_payload)

                # Remote secret-url with trailing slash returns 200 (never 307).
                r_remote_init = http.post(dash["mcpPath"] + "/", headers=MCP_HEADERS, json=INIT_BODY)
                self.assertEqual(r_remote_init.status_code, 200, r_remote_init.text)

                # Real extension.heartbeat over WorkspaceAdmin socket succeeds.
                hb = native_host.dispatch({"v": 1, "op": "extension.heartbeat"}, directory=self.state)
                self.assertTrue(hb["ok"], hb)
                self.assertTrue(hb["data"]["active"])
        finally:
            stop_event.set()
            thread.join(timeout=6.0)
            self.assertFalse(thread.is_alive(), "Daemon thread did not shut down cleanly")


class ProjectConnectorBindingTests(unittest.TestCase):
    """每个本地项目一个 Custom MCP App：URL 即项目边界。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        save_ui_lang_pref(self.state, "en")
        self.demo = self.root / "demo"
        self.app_dir = self.root / "app"
        for path in (self.demo, self.app_dir):
            path.mkdir()
        (self.demo / "demo.txt").write_text("demo\n", encoding="utf-8")
        (self.app_dir / "app.txt").write_text("app\n", encoding="utf-8")
        write_json(
            self.state / "projects.json",
            {
                "default": "demo",
                "projects": {
                    "demo": {"root": str(self.demo), "instructions": [], "tasks": {}},
                    "app": {"root": str(self.app_dir), "instructions": [], "tasks": {}},
                },
            },
        )
        self.origin = "https://remote.example.com"
        self.legacy = ensure_secret_url_token(self.state)
        self.demo_token = connector_store.ensure_project_token(self.state, "demo")
        self.app_token = connector_store.ensure_project_token(self.state, "app")

    def _native(self, op, **fields):
        with patch("gemini_connect.native_host.health", return_value=(self.origin, {})):
            return native_host.dispatch({"v": 1, "op": op, **fields}, directory=self.state)

    def _call(self, client, token, name, arguments, call_id=1):
        async def run():
            return await client.post(
                f"/mcp/{token}",
                headers={**MCP_HEADERS, "host": "remote.example.com"},
                json={
                    "jsonrpc": "2.0",
                    "id": call_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
            )

        return asyncio.run(run())

    def test_each_connector_token_routes_to_its_project_only(self):
        app = build_app(self.state, 48126, self.origin, nonce="n1", plugins=[], auth_mode="secret-url")

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url=self.origin) as client:
                    headers = {**MCP_HEADERS, "host": "remote.example.com"}
                    for token in (self.legacy, self.demo_token, self.app_token):
                        r = await client.post(f"/mcp/{token}", headers=headers, json=INIT_BODY)
                        self.assertEqual(r.status_code, 200, (token, r.text))
                    self.assertEqual(
                        (await client.post("/mcp/" + "x" * 43, headers=headers, json=INIT_BODY)).status_code,
                        404,
                    )
                    self.assertEqual(
                        (await client.post(f"/mcp/{self.demo_token}/", headers=headers, json=INIT_BODY)).status_code,
                        200,
                    )
        asyncio.run(exercise())

        # 给两个项目连接器放行 read/write，legacy 保持默认。
        for project in ("demo", "app"):
            cid = connector_store.project_connection_id(project)
            saved = self._native(
                "policy.save",
                projectId=project,
                revision=0,
                policy=_policy(cid, read="allow", write="allow"),
            )
            self.assertTrue(saved["ok"], saved)

        app2 = build_app(self.state, 48126, self.origin, nonce="n1", plugins=[], auth_mode="secret-url")

        async def check_scope():
            async with app2.router.lifespan_context(app2):
                transport = httpx.ASGITransport(app=app2)
                async with httpx.AsyncClient(transport=transport, base_url=self.origin) as client:
                    # file_access_scope 只返回绑定项目。
                    r = await client.post(
                        f"/mcp/{self.app_token}",
                        headers={**MCP_HEADERS, "host": "remote.example.com"},
                        json={
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {"name": "file_access_scope", "arguments": {}},
                        },
                    )
                    payload = json.loads(r.json()["result"]["content"][0]["text"])
                    self.assertEqual(payload["registered_projects"], ["app"])

                    # 显式跨项目参数必须被拒绝。
                    r_cross = await client.post(
                        f"/mcp/{self.app_token}",
                        headers={**MCP_HEADERS, "host": "remote.example.com"},
                        json={
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {
                                "name": "read_lines",
                                "arguments": {"project": "demo", "path": "demo.txt"},
                            },
                        },
                    )
                    result = r_cross.json()["result"]
                    self.assertTrue(result["isError"], result)
                    self.assertIn("different project", result["content"][0]["text"])

                    # 绝对路径读取其他项目也必须被拒绝。
                    r_abs = await client.post(
                        f"/mcp/{self.app_token}",
                        headers={**MCP_HEADERS, "host": "remote.example.com"},
                        json={
                            "jsonrpc": "2.0",
                            "id": 4,
                            "method": "tools/call",
                            "params": {
                                "name": "read_file",
                                "arguments": {"path": str(self.demo / "demo.txt")},
                            },
                        },
                    )
                    result = r_abs.json()["result"]
                    self.assertTrue(result["isError"], result)

                    # 绑定连接器读取自己的相对路径可用。
                    r_own = await client.post(
                        f"/mcp/{self.app_token}",
                        headers={**MCP_HEADERS, "host": "remote.example.com"},
                        json={
                            "jsonrpc": "2.0",
                            "id": 5,
                            "method": "tools/call",
                            "params": {"name": "read_file", "arguments": {"path": "app.txt"}},
                        },
                    )
                    own = r_own.json()["result"]
                    self.assertFalse(own["isError"], own)
        asyncio.run(check_scope())

    def test_project_policy_guard_and_rotation_keep_policy(self):
        app_cid = connector_store.project_connection_id("app")
        # build_app 负责建库与注册 catalog；native host 读取同一 control.sqlite3。
        app = build_app(self.state, 48127, self.origin, nonce="n2", plugins=[], auth_mode="secret-url")
        # 项目 cid 不能给其他项目写策略。
        rejected = self._native(
            "policy.save",
            projectId="demo",
            revision=0,
            policy=_policy(app_cid, read="allow"),
        )
        self.assertFalse(rejected["ok"], rejected)
        self.assertEqual(rejected["error"]["code"], "project_bound")

        saved = self._native(
            "policy.save",
            projectId="app",
            revision=0,
            policy=_policy(app_cid, read="allow", write="allow"),
        )
        self.assertTrue(saved["ok"], saved)

        # 轮换项目 token 后旧 URL 失效，策略保留。
        old = self.app_token
        new = connector_store.ensure_project_token(self.state, "app", rotate=True)
        self.assertNotEqual(old, new)
        app = build_app(self.state, 48128, self.origin, nonce="n3", plugins=[], auth_mode="secret-url")

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url=self.origin) as client:
                    headers = {**MCP_HEADERS, "host": "remote.example.com"}
                    self.assertEqual((await client.post(f"/mcp/{old}", headers=headers, json=INIT_BODY)).status_code, 404)
                    self.assertEqual((await client.post(f"/mcp/{new}", headers=headers, json=INIT_BODY)).status_code, 200)
        asyncio.run(exercise())
        store = Store(self.state / "control.sqlite3")
        with store.tx() as db:
            revision, policy = store.policy(db, app_cid, "app")
        self.assertGreaterEqual(revision, 1)
        self.assertEqual(policy["read"], "allow")

    def test_token_removal_takes_effect_without_daemon_restart(self):
        app = build_app(self.state, 48129, self.origin, nonce="n4", plugins=[], auth_mode="secret-url")

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url=self.origin) as client:
                    headers = {**MCP_HEADERS, "host": "remote.example.com"}
                    self.assertEqual(
                        (await client.post(f"/mcp/{self.app_token}", headers=headers, json=INIT_BODY)).status_code,
                        200,
                    )
                    connector_store.remove_project_binding(self.state, "app")
                    self.assertEqual(
                        (await client.post(f"/mcp/{self.app_token}", headers=headers, json=INIT_BODY)).status_code,
                        404,
                    )
        asyncio.run(exercise())

    def test_legacy_token_binding_restricts_to_project(self):
        connector_store.bind_legacy_token(self.state, "demo")
        # legacy 策略复制到 remote-secret:demo 之外，原 URL 也必须只能访问 demo。
        app = build_app(self.state, 48128, self.origin, nonce="n3", plugins=[], auth_mode="secret-url")
        demo_cid = connector_store.project_connection_id("demo")
        saved = self._native(
            "policy.save",
            projectId="demo",
            revision=0,
            policy=_policy(demo_cid, read="allow"),
        )
        self.assertTrue(saved["ok"], saved)

        async def exercise():
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url=self.origin) as client:
                    r = await client.post(
                        f"/mcp/{self.legacy}",
                        headers={**MCP_HEADERS, "host": "remote.example.com"},
                        json={
                            "jsonrpc": "2.0",
                            "id": 6,
                            "method": "tools/call",
                            "params": {
                                "name": "read_lines",
                                "arguments": {"project": "app", "path": "app.txt"},
                            },
                        },
                    )
                    result = r.json()["result"]
                    self.assertTrue(result["isError"], result)
                    self.assertIn("different project", result["content"][0]["text"])
        asyncio.run(exercise())


class BoundDelegationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.projects = {}
        for name in ("demo", "app"):
            path = self.root / name
            path.mkdir()
            self.projects[name] = {"root": str(path), "instructions": [], "tasks": {}}
        write_json(self.state / "projects.json", {"default": "demo", "projects": self.projects})
        self.store = Store(self.state / "control.sqlite3", note_instance="bound")
        self.registry = Projects(self.state / "projects.json", Path("/"), self.state)
        self.bus = DelegationBus(self.store, self.state, self.registry)
        self.mcp = MagicMock()

    def _tools(self):
        from gemini_connect.delegation import add_delegation_tools
        from gemini_connect.permission_scope import Scope

        registry = {}
        self.mcp.permissions.current_call.return_value = (
            connector_store.project_connection_id("demo"),
            Scope("demo", ("read",), [self.projects["demo"]["root"]], "delegation"),
            1,
        )
        self.mcp.tool.return_value = lambda fn: registry.__setitem__(fn.__name__, fn) or fn
        add_delegation_tools(self.mcp, self.bus, self.registry)
        return registry

    def test_bound_connector_cannot_claim_other_project(self):
        from gemini_connect.permission_scope import bound_project

        tools = self._tools()
        task = self.bus.enqueue("app", "do app work")
        token = bound_project.set("demo")
        try:
            with self.assertRaises(DelegationError) as ctx:
                tools["get_pending_task"](task_id=task["task_id"], project="app")
            self.assertIn("different project", str(ctx.exception))
            # 省略 project 时只领取绑定项目：app 任务不可见。
            none = tools["get_pending_task"](task_id=None, project=None)
            self.assertFalse(none["has_task"])
        finally:
            bound_project.reset(token)

    def test_bound_connector_claims_only_its_project_queue(self):
        from gemini_connect.permission_scope import bound_project

        tools = self._tools()
        app_task = self.bus.enqueue("app", "app work")
        demo_task = self.bus.enqueue("demo", "demo work")
        token = bound_project.set("demo")
        try:
            claimed = tools["get_pending_task"](task_id=None, project=None)
            self.assertTrue(claimed["has_task"])
            self.assertEqual(claimed["task_id"], demo_task["task_id"])
            self.assertEqual(claimed["project"], "demo")
            with self.assertRaisesRegex(DelegationError, "does not match the grant"):
                tools["report_task_done"](
                    task_id=app_task["task_id"],
                    project="app",
                    lease_token="x",
                    status="completed",
                    summary="cross",
                )
        finally:
            bound_project.reset(token)

    def test_lease_is_not_shared_with_another_session(self):
        task = self.bus.enqueue("demo", "demo work")
        first = self.bus.claim(task_id=task["task_id"], project="demo", claimed_by="remote-secret:demo")
        self.assertTrue(first["has_task"])
        with self.assertRaises(Exception) as ctx:
            self.bus.claim(
                task_id=task["task_id"], project="demo", claimed_by="remote-secret:other",
                bound_cid="remote-secret:other",
            )
        self.assertIn("already claimed", str(ctx.exception))
        # 原持有者重复领取仍可用。
        again = self.bus.claim(
            task_id=task["task_id"], project="demo", claimed_by="remote-secret:demo",
            bound_cid="remote-secret:demo",
        )
        self.assertEqual(again["lease_token"], first["lease_token"])


class BoundPluginTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir()
        self.projects = {}
        for name in ("demo", "app"):
            path = self.root / name
            path.mkdir()
            self.projects[name] = {"root": str(path), "instructions": [], "tasks": {}}
        write_json(self.state / "projects.json", {"default": "demo", "projects": self.projects})
        self.store = Store(self.state / "control.sqlite3", note_instance="bound-plugin")
        self.registry = Projects(self.state / "projects.json", Path("/"), self.state)

    def test_plugin_tools_cannot_cross_bound_project(self):
        from types import SimpleNamespace

        from gemini_connect.permission_scope import Scope, Resolver, bound_project

        plugin = SimpleNamespace(
            resolve=lambda resolver, cid, action, args: Scope(
                "app", ("command",), [str(self.root / "app")], "run_command · cross"
            )
        )
        resolver = Resolver(self.registry, self.store, {"run_command": plugin})
        token = bound_project.set("demo")
        try:
            with self.assertRaises(PermissionError):
                resolver.resolve("remote-secret:demo", "run_command", {"command": "pwd", "project": "app"})
        finally:
            bound_project.reset(token)
        # 未绑定连接不受影响。
        scope = resolver.resolve("remote-secret", "run_command", {"command": "pwd", "project": "app"})
        self.assertEqual(scope.project, "app")

    def test_notes_are_scoped_by_connection_id(self):
        self.store.enqueue_note("only for app", cid="remote-secret:app")
        self.assertEqual(self.store.claim_pending_notes("remote-secret:demo", "read_file"), [])
        notes = self.store.claim_pending_notes("remote-secret:app", "read_file")
        self.assertEqual([n["text"] for n in notes], ["only for app"])


if __name__ == "__main__":
    unittest.main()
