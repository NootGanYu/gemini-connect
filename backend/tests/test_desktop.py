"""独立桌面审批伴侣与固定域名隧道单元测试。"""

from __future__ import annotations

import asyncio
import http.client
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull

import os
import anyio
from unittest.mock import MagicMock

from gemini_connect.cli import named_tunnel, start_named_tunnel_process
from gemini_connect import native_host
from gemini_connect.control_store import Store
import threading
import httpx

from gemini_connect.desktop_ui import (
    ApprovalWatcher,
    DesktopBridgeApi,
    LocalStaticAssetServer,
    ServiceController,
    SingleInstanceGuard,
    _resolve_window_icon,
    count_pending_links,
    extract_approval_code,
    load_desktop_prefs,
    resolve_skill_dir,
    resolve_ui_dir,
    run_desktop_companion,
    sanitize_desktop_prefs,
    save_desktop_prefs,
    set_window_on_top,
)
from gemini_connect.i18n import save_ui_lang_pref
from gemini_connect.owner_auth import OwnerAuth, SCOPE, ensure_secret_url_token, secret_connection_id
from gemini_connect.project_registry import Projects
from gemini_connect.service import build_app
from gemini_connect.settings import read_json, write_json
from gemini_connect.workspace_admin import WorkspaceAdmin


class DesktopUiTests(unittest.TestCase):
    def test_running_tray_refreshes_after_native_language_change(self):
        webview = MagicMock()
        tray = MagicMock()
        tray.Icon.return_value.visible = True

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(sys.modules, {"webview": webview, "pystray": tray}),
            patch("gemini_connect.desktop_ui.sys.platform", "win32"),
            patch("gemini_connect.desktop_ui.LocalStaticAssetServer"),
            patch("gemini_connect.desktop_ui._load_tray_image"),
            patch("gemini_connect.desktop_ui.ApprovalWatcher") as watcher,
        ):
            directory = Path(tmp)
            save_ui_lang_pref(directory, "zh-CN")
            controller = ServiceController(directory)

            def run_ui(setup, **_kwargs):
                setup()
                refresh = watcher.call_args.kwargs["on_tick"]
                labels = [call.args[0] for call in tray.MenuItem.call_args_list]
                self.assertEqual([label(None) for label in labels], [
                    "打开控制台", "复制 MCP 网址", "启动本机服务", "窗口始终置顶", "退出 Gemini Connect",
                ])
                self.assertEqual(webview.create_window.call_args.kwargs["title"], "Gemini Connect · 本机审批伴侣")
                refresh()
                tray.Icon.return_value.update_menu.assert_not_called()

                reply = native_host.dispatch({"v": 1, "op": "prefs.setLanguage", "lang": "en"}, directory=directory)
                self.assertTrue(reply["ok"], reply)
                refresh()
                self.assertEqual([label(None) for label in labels], [
                    "Open Console", "Copy MCP URL", "Start Local Service", "Always on Top", "Quit Gemini Connect",
                ])
                self.assertEqual(webview.create_window.return_value.title, "Gemini Connect · Local Approval Companion")
                refresh()
                tray.Icon.return_value.update_menu.assert_called_once()

            webview.start.side_effect = run_ui
            run_desktop_companion(directory, controller=controller)

    def test_service_errors_follow_saved_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            save_ui_lang_pref(directory, "en")
            controller = ServiceController(directory)
            # The previous worker is still alive after stop's join attempt.
            controller._worker = MagicMock()
            controller._worker.is_alive.return_value = True
            api = DesktopBridgeApi(directory, controller=controller)
            self.assertEqual(api.start_service()["error"], "The service is running or starting. Stop it first or select Restart.")
            self.assertEqual(api.approve_link("")["error"], "No valid pairing code found. Copy the full code or link from the confirmation page.")

            self.assertTrue(api.dispatch({"v": 1, "op": "prefs.setLanguage", "lang": "zh-CN"})["ok"])
            result = api.restart_service()
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "旧服务正在关闭中，请稍候再试。")
            self.assertEqual(api.add_folder_path("")["error"], "未选择有效目录。")

    def test_extract_approval_code_variants(self):
        hex_code = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718"
        self.assertEqual(extract_approval_code(hex_code), hex_code)
        self.assertEqual(
            extract_approval_code(f"https://demo-123.trycloudflare.com/owner/{hex_code}"),
            hex_code,
        )
        self.assertEqual(
            extract_approval_code(f"gemini-connect approve {hex_code}"),
            hex_code,
        )
        legacy_code = "-AbCdEfGhIjKlMnOpQrStUvWxYz01234"
        self.assertEqual(extract_approval_code(f"gemini-connect approve -- {legacy_code}"), legacy_code)
        self.assertIsNone(extract_approval_code("not-a-valid-code"))
        self.assertIsNone(extract_approval_code(""))

    def test_resolve_ui_and_skill_dirs(self):
        ui_dir = resolve_ui_dir()
        self.assertTrue((ui_dir / "index.html").is_file())
        self.assertTrue((ui_dir / "panel.js").is_file())
        skill_dir = resolve_skill_dir()
        self.assertIsNotNone(skill_dir)
        self.assertTrue((skill_dir / "SKILL.md").is_file())

    def test_static_server_security_boundaries(self):
        ui_dir = resolve_ui_dir()
        srv = LocalStaticAssetServer(ui_dir)
        srv.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2)
            conn.request("GET", "/index.html?desktop=1")
            resp = conn.getresponse()
            body = resp.read()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("Cache-Control"), "no-store")
            self.assertIn(b"desktop-bar", body)

            # 非法 Host 头必须被 403 拒绝（防止 DNS Rebinding）
            conn.request("GET", "/index.html?desktop=1", headers={"Host": "evil.example.com"})
            resp_host = conn.getresponse()
            resp_host.read()
            self.assertEqual(resp_host.status, 403)

            # 禁止访问目录列表或越权路径
            conn.request("GET", "/icons/")
            resp2 = conn.getresponse()
            resp2.read()
            self.assertIn(resp2.status, (403, 404))

            conn.request("GET", "/../build.mjs")
            resp3 = conn.getresponse()
            resp3.read()
            self.assertIn(resp3.status, (403, 404))
            conn.close()
        finally:
            srv.stop()

    def test_desktop_api_approve_link_and_add_folder(self):
        # 在工作区根目录下创建非受保护测试目录（避免 Windows AppData\Local\Temp 触发安全边界拦截）
        base = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=base) as proj_parent:
            state = Path(tmp) / "state"
            state.mkdir()
            project_dir = Path(proj_parent) / "demo project"
            project_dir.mkdir()
            origin = "https://demo.example.com"
            write_json(state / "runtime.json", {"port": 47645, "origin": origin, "nonce": "n1"})
            write_json(state / "projects.json", {"default": None, "projects": {}})

            auth = OwnerAuth(state / "owner.sqlite3", origin, "registered project permissions")
            client = OAuthClientInformationFull(
                client_id="client-1",
                redirect_uris=["https://oauth-redirect.googleusercontent.com/r/demo"],
            )
            params = AuthorizationParams(
                state="st1",
                scopes=[SCOPE],
                code_challenge="challenge",
                redirect_uri="https://oauth-redirect.googleusercontent.com/r/demo",
                redirect_uri_provided_explicitly=True,
                resource=origin + "/mcp",
            )
            owner_url = asyncio.run(auth.authorize(client, params))
            self.assertEqual(count_pending_links(state), 1)

            api = DesktopBridgeApi(state)
            info = api.get_desktop_info()
            self.assertEqual(info["mcpEndpoint"], f"{origin}/mcp")
            self.assertEqual(info["pendingLinks"], 1)

            # 支持直接粘贴完整确认页链接完成批准
            res = api.approve_link(owner_url)
            self.assertTrue(res["ok"], res)
            self.assertEqual(count_pending_links(state), 0)

            # 离线状态添加项目目录
            add_res = api.add_folder_path(str(project_dir))
            self.assertTrue(add_res["ok"], add_res)
            saved = json.loads((state / "projects.json").read_text(encoding="utf-8"))
            self.assertEqual(add_res["projectId"], "demo-project")
            self.assertEqual(saved["projects"][add_res["projectId"]]["root"], str(project_dir))

    def test_offline_remove_then_readd_does_not_restore_grants(self):
        base = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=base) as folders:
            state = Path(tmp)
            write_json(state / "projects.json", {"default": None, "projects": {}})
            api = DesktopBridgeApi(state)
            project = Path(folders) / "demo"
            other = Path(folders) / "other"
            for folder in (project, other):
                folder.mkdir()
                self.assertTrue(api.add_folder_path(str(folder))["ok"])
            store = Store(state / "control.sqlite3")
            cid = "conn_test"
            origin = "https://bridge.example.com"
            store.sync_links(origin, {cid: "Test"})
            projects = read_json(state / "projects.json", {})["projects"]
            policy = dict.fromkeys(("read", "write", "delete", "push", "power"), "allow")
            policy.update(connectionId=cid, tasks={}, plugins={})
            for project_id in projects:
                store.save(project_id, policy, 0, projects, set())
            with store.tx() as db:
                def enqueue(instance, project_id):
                    return store.enqueue(db, instance, cid, project_id, "write_file", ["file"], "test",
                                         None, {"path": "file"}, {"action": "write_file"}, 1)
                pending = enqueue(origin, "demo")
                approved = enqueue("https://previous.example.com", "demo")
                unaffected = enqueue(origin, "other")
            store.decide(approved, "allow_once")

            self.assertTrue(api.remove_project("demo")["ok"])
            with store.tx() as db:
                self.assertEqual(store.policy(db, cid, "demo"), (0, {}))
            # Older versions could have left a policy row for this now-unregistered ID.
            store.save("demo", policy, 0, projects, set())
            self.assertEqual(api.add_folder_path(str(project))["projectId"], "demo")
            with store.tx() as db:
                self.assertEqual(store.policy(db, cid, "demo"), (0, {}))
                self.assertEqual(store.policy(db, cid, "other"), (1, policy))
                self.assertEqual(dict(db.execute("SELECT id,status FROM approvals")),
                                 {pending: "stale", approved: "stale", unaffected: "pending"})

    def test_approval_watcher_triggers_once_and_clears(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            store = Store(state / "control.sqlite3")
            seen_events = []
            cleared = []
            watcher = ApprovalWatcher(
                state,
                on_new_pending=lambda ids: seen_events.append(ids),
                on_all_cleared=lambda: cleared.append(True),
            )
            self.assertEqual(watcher.poll_once(), set())
            self.assertEqual(seen_events, [])

            store.sync_links("https://demo.example.com", {"link-1": "Gemini · demo"})
            # 插入一条待审批记录
            with store.tx() as db:
                aid = store.enqueue(
                    db,
                    "https://demo.example.com",
                    "link-1",
                    "demo",
                    "write",
                    ["hello.txt"],
                    "create file",
                    "+hi",
                    {"path": "hello.txt"},
                    {"digest": "abc"},
                    1,
                )
            self.assertEqual(watcher.poll_once(), {aid})
            self.assertEqual(seen_events, [[aid]])
            # 同一待审批不重复弹窗
            self.assertEqual(watcher.poll_once(), {aid})
            self.assertEqual(len(seen_events), 1)

            # 拒绝后清空，触发解除临时置顶
            store.decide(aid, "deny", instance="https://demo.example.com")
            self.assertEqual(watcher.poll_once(), set())
            self.assertEqual(cleared, [True])

    def test_named_tunnel_requires_https_origin(self):
        with self.assertRaises(ValueError):
            with named_tunnel("fake-token", "http://127.0.0.1:47645", 47645):
                pass
        with patch("gemini_connect.cli._find_cloudflared", return_value=None):
            with self.assertRaises(ValueError):
                with named_tunnel("fake-token", "https://mcp.example.com", 47645):
                    pass

    def test_secret_url_auth_mode_end_to_end(self):
        base = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory(dir=base) as proj_parent:
            state = Path(tmp)
            proj = Path(proj_parent) / "secret-demo"
            proj.mkdir()
            (proj / "note.txt").write_text("hello secret url", encoding="utf-8")
            write_json(state / "projects.json", {
                "default": "secret-demo",
                "projects": {"secret-demo": {"root": str(proj), "instructions": [], "tasks": {}}},
            })
            origin = "https://secret.example.com"
            secret = ensure_secret_url_token(state)
            cid = secret_connection_id(secret)
            app = build_app(
                state, 47645, origin,
                plugins=[], nonce="nonce-1", auth_mode="secret-url", secret_token=secret,
            )

            async def exercise():
                headers = {
                    "host": "secret.example.com",
                    "accept": "application/json, text/event-stream",
                    "content-type": "application/json",
                }
                init_body = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "gemini-desktop-test", "version": "1.0"},
                    },
                }
                async with app.router.lifespan_context(app):
                    transport = httpx.ASGITransport(app=app)
                    async with httpx.AsyncClient(transport=transport, base_url=origin) as client:
                        # 裸 /mcp 与错误密钥均必须被 404 拦截，绝不放行
                        r_bare = await client.post("/mcp", headers=headers, json=init_body)
                        self.assertEqual(r_bare.status_code, 404)
                        r_wrong = await client.post("/mcp/wrong-token-1234567890", headers=headers, json=init_body)
                        self.assertEqual(r_wrong.status_code, 404)
                        r_subpath = await client.post(f"/mcp/{secret}/extra", headers=headers, json=init_body)
                        self.assertEqual(r_subpath.status_code, 404)

                        # 正确私密路径无需 OAuth 跳转，直接初始化并列出工具
                        r_init = await client.post(f"/mcp/{secret}", headers=headers, json=init_body)
                        self.assertEqual(r_init.status_code, 200, r_init.text)
                        self.assertIn("result", r_init.json())

                        r_tools = await client.post(
                            f"/mcp/{secret}",
                            headers=headers,
                            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                        )
                        self.assertEqual(r_tools.status_code, 200)
                        tool_names = [t["name"] for t in r_tools.json()["result"]["tools"]]
                        self.assertIn("read_file", tool_names)

                        # 默认新连接对目录仍保持零权限（read=deny）
                        call_read = {
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": "read_file", "arguments": {"path": "note.txt"}},
                        }
                        r_denied = await client.post(f"/mcp/{secret}", headers=headers, json=call_read)
                        self.assertEqual(r_denied.status_code, 200)
                        self.assertTrue(r_denied.json()["result"].get("isError"))

                        # 机主在伴侣里将 read 设为 allow、write 设为 ask
                        store = Store(state / "control.sqlite3")
                        store.save(
                            "secret-demo",
                            {
                                "connectionId": cid,
                                "read": "allow",
                                "write": "ask",
                                "delete": "ask",
                                "push": "deny",
                                "power": "deny",
                                "command": "ask",
                                "commandAllowPrefixes": [],
                                "tasks": {},
                                "plugins": {},
                            },
                            0,
                            {"secret-demo": {"root": str(proj), "tasks": {}}},
                            set(),
                            commands=True,
                        )

                        # 读取放行
                        r_ok = await client.post(f"/mcp/{secret}", headers=headers, json=call_read)
                        self.assertEqual(r_ok.status_code, 200)
                        self.assertFalse(r_ok.json()["result"].get("isError", False))
                        self.assertIn("hello secret url", json.dumps(r_ok.json()))

                        # 写入触发本机审批（pending）
                        r_pending = await client.post(
                            f"/mcp/{secret}",
                            headers=headers,
                            json={
                                "jsonrpc": "2.0",
                                "id": 4,
                                "method": "tools/call",
                                "params": {
                                    "name": "write_file",
                                    "arguments": {"path": "new.txt", "content": "hi"},
                                },
                            },
                        )
                        self.assertEqual(r_pending.status_code, 200)
                        self.assertIn("pending", json.dumps(r_pending.json()))
                        self.assertFalse((proj / "new.txt").exists())

            asyncio.run(exercise())

    def test_service_controller_lifecycle_and_secret_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            started_calls = []

            def fake_run(directory, args, *, mode=None, on_ready=None, stop_event=None):
                started_calls.append((mode, args.auth))
                secret = ensure_secret_url_token(directory) if args.auth == "secret-url" else None
                mcp_path = f"/mcp/{secret}" if secret else "/mcp"
                class DummySvc:
                    should_exit = False
                svc = DummySvc()
                if on_ready:
                    on_ready("https://ctrl.example.com", svc, mcp_path, args.auth)
                while not stop_event.is_set() and not svc.should_exit:
                    stop_event.wait(0.05)

            ctrl = ServiceController(state, runner=fake_run)
            res = ctrl.start({"mode": "tunnel", "authMode": "secret-url"})
            self.assertTrue(res["ok"])
            # 等待 fake_run 回调 on_ready
            for _ in range(40):
                if ctrl.status()["lifecycle"] == "running":
                    break
                threading.Event().wait(0.05)
            st1 = ctrl.status()
            self.assertEqual(st1["lifecycle"], "running")
            self.assertEqual(st1["authMode"], "secret-url")
            self.assertTrue(st1["mcpEndpoint"].startswith("https://ctrl.example.com/mcp/"))
            self.assertEqual(load_desktop_prefs(state)["authMode"], "secret-url")

            # 重置私密密钥并自动重启切换新网址
            ctrl.rotate_secret()
            for _ in range(40):
                if ctrl.status()["lifecycle"] == "running":
                    break
                threading.Event().wait(0.05)
            st2 = ctrl.status()
            self.assertEqual(st2["lifecycle"], "running")
            self.assertNotEqual(st1["mcpEndpoint"], st2["mcpEndpoint"])

            # 停止服务
            stopped = ctrl.stop()
            self.assertTrue(stopped["ok"])
            self.assertEqual(ctrl.status()["lifecycle"], "stopped")
            self.assertEqual(len(started_calls), 2)

    def test_single_instance_guard_prevents_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            sd = Path(tmp)
            g1 = SingleInstanceGuard(sd)
            g2 = SingleInstanceGuard(sd)
            self.assertTrue(g1.acquire())
            try:
                self.assertFalse(g2.acquire())
                g2.signal_existing()
                self.assertTrue((sd / "desktop_wakeup").is_file())
            finally:
                g1.release()
            # 释放后新实例可正常获取锁
            g3 = SingleInstanceGuard(sd)
            self.assertTrue(g3.acquire())
            g3.release()

    def test_stop_cancels_quick_tunnel_before_it_reports_an_address(self):
        reading_output = threading.Event()
        tunnel_exited = threading.Event()

        def read_output(_size):
            reading_output.set()
            tunnel_exited.wait()
            return b""

        proc = MagicMock()
        proc.stdout.read1.side_effect = read_output
        proc.poll.return_value = None
        proc.terminate.side_effect = tunnel_exited.set

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"GEMINI_CONNECT_TUNNEL_TOKEN": ""}),
            patch("gemini_connect.cli._find_cloudflared", return_value="cloudflared"),
            patch("gemini_connect.cli.subprocess.Popen", return_value=proc),
        ):
            controller = ServiceController(Path(tmp))
            try:
                self.assertTrue(controller.start({"mode": "tunnel", "port": 47645})["ok"])
                self.assertTrue(reading_output.wait(2))
                stopped = controller.stop()
                self.assertEqual(stopped["lifecycle"], "stopped")
                proc.terminate.assert_called_once()
            finally:
                tunnel_exited.set()
                controller.stop()

    def test_named_tunnel_passes_token_via_env_not_argv(self):
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout.read1.return_value = b""
        secret_tok = "cf-secret-token-value-xyz"
        with patch("gemini_connect.cli._find_cloudflared", return_value="/usr/bin/cloudflared"),              patch("subprocess.Popen", return_value=fake_proc) as popen_mock:
            origin, proc = start_named_tunnel_process(secret_tok, "https://mcp.example.com", 47645)
            self.assertEqual(origin, "https://mcp.example.com")
            self.assertIs(proc, fake_proc)
            argv = popen_mock.call_args.args[0]
            env = popen_mock.call_args.kwargs["env"]
            self.assertNotIn("--token", argv)
            self.assertNotIn(secret_tok, argv)
            self.assertEqual(env.get("TUNNEL_TOKEN"), secret_tok)

    def test_prefs_port_range_auto_mkdir_and_no_env_mutation(self):
        self.assertIsNone(sanitize_desktop_prefs({"port": 80})["port"])
        self.assertIsNone(sanitize_desktop_prefs({"port": 1023})["port"])
        self.assertEqual(sanitize_desktop_prefs({"port": 1024})["port"], 1024)
        self.assertEqual(sanitize_desktop_prefs({"port": 65535})["port"], 65535)
        self.assertIsNone(sanitize_desktop_prefs({"port": 70000})["port"])

        with tempfile.TemporaryDirectory() as tmp:
            fresh_dir = Path(tmp) / "uninitialized" / "state"
            self.assertFalse(fresh_dir.exists())
            save_desktop_prefs(fresh_dir, {"mode": "serve", "authMode": "secret-url", "port": 48000})
            self.assertTrue((fresh_dir / "desktop_prefs.json").is_file())
            tok = ensure_secret_url_token(fresh_dir)
            self.assertGreaterEqual(len(tok), 32)
            self.assertTrue((fresh_dir / "secret_url.json").is_file())

            # dispatch 显式传入目录，不应篡改进程级 GEMINI_CONNECT_STATE_DIR
            sentinel = os.environ.get("GEMINI_CONNECT_STATE_DIR")
            api = DesktopBridgeApi(fresh_dir)
            reply = api.dispatch({"v": 1, "op": "dashboard.get"})
            self.assertTrue(reply["ok"])
            self.assertEqual(os.environ.get("GEMINI_CONNECT_STATE_DIR"), sentinel)

    def test_secret_url_notifications_cancelled_cancels_running_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            write_json(state / "projects.json", {"default": None, "projects": {}})
            origin = "https://cancel.example.com"
            secret = ensure_secret_url_token(state)
            cid = secret_connection_id(secret)
            app = build_app(
                state, 47645, origin,
                plugins=[], nonce="nonce-c", auth_mode="secret-url", secret_token=secret,
            )
            # 从已安装的 CommandCancellation 中注册一个模拟正在运行的命令作用域
            route = next(r for r in app.routes if getattr(r, "path", None) == f"/mcp/{secret}")
            cancellation = None
            # 直接在闭包里定位 CommandCancellation 实例（不依赖闭包槽位顺序）
            for cell in route.app.__closure__ or ():
                if hasattr(cell.cell_contents, "calls") and hasattr(cell.cell_contents, "cancel_notification"):
                    cancellation = cell.cell_contents
                    break
            self.assertIsNotNone(cancellation)

            async def exercise():
                headers = {
                    "host": "cancel.example.com",
                    "accept": "application/json, text/event-stream",
                    "content-type": "application/json",
                }
                async with app.router.lifespan_context(app):
                    scope = anyio.CancelScope()
                    cancellation.calls[(cid, 99)] = scope
                    try:
                        transport = httpx.ASGITransport(app=app)
                        async with httpx.AsyncClient(transport=transport, base_url=origin) as client:
                            resp = await client.post(
                                f"/mcp/{secret}",
                                headers=headers,
                                json={
                                    "jsonrpc": "2.0",
                                    "method": "notifications/cancelled",
                                    "params": {"requestId": 99, "reason": "user aborted"},
                                },
                            )
                            self.assertEqual(resp.status_code, 202, resp.text)
                            self.assertTrue(scope.cancel_called)
                    finally:
                        cancellation.calls.pop((cid, 99), None)

            asyncio.run(exercise())

    def test_window_icon_and_safe_on_top(self):
        ui_dir = resolve_ui_dir()
        with tempfile.TemporaryDirectory() as tmp:
            icon_path = _resolve_window_icon(ui_dir, Path(tmp))
            self.assertIsNotNone(icon_path)
            self.assertTrue(Path(icon_path).is_file())
            self.assertEqual(Path(icon_path).suffix.lower(), ".ico")

            # 静态服务允许读取 icon.ico
            srv = LocalStaticAssetServer(ui_dir)
            srv.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=2)
                conn.request("GET", "/icons/icon.ico")
                resp = conn.getresponse()
                data = resp.read()
                self.assertEqual(resp.status, 200)
                self.assertGreater(len(data), 100)
                conn.close()
            finally:
                srv.stop()

            # 无 uid 的轻量 Mock 窗口安全走 on_top 属性
            class DummyWindow:
                on_top = False

            dummy = DummyWindow()
            self.assertTrue(set_window_on_top(dummy, True))
            self.assertTrue(dummy.on_top)
            self.assertTrue(set_window_on_top(dummy, False))
            self.assertFalse(dummy.on_top)

            # Windows 下带 uid 的 pywebview 窗口异常/未命中实例时，绝不回退写 window.on_top
            class GuardedWin32Window:
                uid = "missing-winforms-uid"

                @property
                def on_top(self):
                    return False

                @on_top.setter
                def on_top(self, _value):
                    raise AssertionError("win32 真实窗口异常路径绝不能回退写 window.on_top")

            guarded = GuardedWin32Window()
            with patch("gemini_connect.desktop_ui.sys.platform", "win32"):
                with self.assertLogs("gemini_connect.desktop_ui", level="WARNING"):
                    self.assertFalse(set_window_on_top(guarded, True))

            api = DesktopBridgeApi(Path(tmp))
            api.attach_window(guarded)
            with patch("gemini_connect.desktop_ui.sys.platform", "win32"):
                with self.assertLogs("gemini_connect.desktop_ui", level="WARNING"):
                    res = api.set_always_on_top(True)
            self.assertFalse(res["ok"])
            self.assertFalse(res["alwaysOnTop"])
            self.assertFalse(api.user_pinned)

        # CSS 必须包含全局 [hidden] { display: none !important; } 防止 flex 覆盖隐藏配对码表单
        css = (ui_dir / "style.css").read_text(encoding="utf-8")
        self.assertIn("[hidden]", css)
        self.assertIn("display: none !important;", css)

    def test_projects_remove_preserves_disk_dir_and_cleans_control_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            ws1 = Path(tmp) / "ws-one"
            ws2 = Path(tmp) / "ws-two"
            ws1.mkdir()
            ws2.mkdir()
            sentinel1 = ws1 / "keep-me.txt"
            sentinel1.write_text("still-on-disk", encoding="utf-8")

            registry_path = state / "projects.json"
            write_json(registry_path, {
                "default": "ws-one",
                "projects": {
                    "ws-one": {"root": str(ws1), "instructions": [], "tasks": {}},
                    "ws-two": {"root": str(ws2), "instructions": [], "tasks": {}},
                },
            })

            # 1) 离线桌面伴侣 API：移除默认工作区 ws-one 后应自动顺延 ws-two，且磁盘目录完好无损
            api = DesktopBridgeApi(state)
            off_reply = api.remove_project("ws-one")
            self.assertTrue(off_reply["ok"], off_reply)
            self.assertEqual(off_reply["removedId"], "ws-one")
            self.assertEqual(off_reply["defaultProjectId"], "ws-two")
            self.assertTrue(sentinel1.is_file())
            self.assertEqual(sentinel1.read_text(encoding="utf-8"), "still-on-disk")
            disk_after_off = read_json(registry_path, {})
            self.assertEqual(disk_after_off["default"], "ws-two")
            self.assertNotIn("ws-one", disk_after_off["projects"])

            # 2) 在线热管理 WorkspaceAdmin：移除 ws-two 时同步清理权限表、把 pending 审批置 stale、刷新目录列表且保留磁盘目录
            sentinel2 = ws2 / "keep-two.txt"
            sentinel2.write_text("safe", encoding="utf-8")
            origin = "https://bridge.example.com"
            store = Store(state / "control.sqlite3")
            projects_map = {"ws-two": {"root": str(ws2), "tasks": {}}}
            store.register_catalog(
                origin,
                {
                    "default": "ws-two",
                    "projects": projects_map,
                    "plugins": [],
                    "commands": True,
                },
                {"conn_test": "Test"},
            )
            store.sync_links(origin, {"conn_test": "Test"})
            store.save(
                "ws-two",
                {
                    "connectionId": "conn_test",
                    "read": "allow",
                    "write": "ask",
                    "delete": "deny",
                    "push": "deny",
                    "power": "deny",
                    "command": "ask",
                    "commandAllowPrefixes": [],
                    "tasks": {},
                    "plugins": {},
                },
                0,
                projects_map,
                set(),
                commands=True,
            )
            with store.tx() as db:
                aid = store.enqueue(
                    db,
                    origin,
                    "conn_test",
                    "ws-two",
                    "write_file",
                    ["keep-two.txt"],
                    "test",
                    None,
                    {"path": "keep-two.txt"},
                    {"action": "write_file"},
                    1,
                )
            catalog = Projects(registry_path, state, state)
            admin = WorkspaceAdmin(catalog, store, origin, registry_path, write_json)
            live_result = admin.remove("ws-two")
            self.assertEqual(live_result, {"removedId": "ws-two", "defaultProjectId": None, "projectsCount": 0})
            self.assertEqual(catalog.config["projects"], {})
            self.assertEqual(store.catalog(origin)["projects"], {})
            with store.tx() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM policies").fetchone()[0], 0)
                status = db.execute("SELECT status FROM approvals WHERE id=?", (aid,)).fetchone()[0]
                self.assertEqual(status, "stale")
            self.assertTrue(sentinel2.is_file())

            with self.assertRaises(ValueError):
                admin.remove("missing-ws")

    def test_failed_run_cleans_up_created_tunnel_process(self):
        proc = MagicMock()
        proc.poll.return_value = None
        stop_calls = []

        def fake_stop(target):
            if target is not None:
                stop_calls.append(target)

        def failing_run(*_args, **_kwargs):
            raise OSError(10048, "Address already in use")

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"GEMINI_CONNECT_TUNNEL_TOKEN": ""}),
            patch("gemini_connect.cli.start_quick_tunnel_process", return_value=("https://fail.trycloudflare.com", proc)),
            patch("gemini_connect.cli.stop_tunnel_process", side_effect=fake_stop),
            patch("gemini_connect.cli.run", side_effect=failing_run),
        ):
            ctrl = ServiceController(Path(tmp))
            res = ctrl.start({"mode": "tunnel", "port": 47645})
            self.assertTrue(res["ok"])
            for _ in range(40):
                if ctrl.status()["lifecycle"] == "error":
                    break
                threading.Event().wait(0.05)
            self.assertEqual(ctrl.status()["lifecycle"], "error")
            self.assertEqual(stop_calls, [proc])
            self.assertIsNone(ctrl._tunnel_proc)


class PortFallbackTests(unittest.TestCase):
    def _make_args(self, port=None):
        from types import SimpleNamespace

        return SimpleNamespace(
            command="serve",
            mode="serve",
            auth="oauth",
            origin="https://example.com",
            tunnel_token=None,
            port=port,
            no_plugins=True,
            plugin=None,
            enable_power=False,
        )

    def test_default_port_blocked_falls_back_to_ephemeral(self):
        from gemini_connect import cli

        bound_ports = []
        fake_sock = MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        fake_sock.getsockname.return_value = ("127.0.0.1", 54321)

        def fake_bind(addr):
            bound_ports.append(addr[1])
            if addr[1] != 0:
                err = OSError(10013, "Permission denied")
                err.winerror = 10013
                raise err

        fake_sock.bind.side_effect = fake_bind
        fake_svc = MagicMock()
        ready_info = []

        def fake_on_ready(origin, service, mcp_path="/mcp", auth_mode="oauth"):
            ready_info.append((origin, mcp_path))

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "GEMINI_CONNECT_PORT"}, clear=True),
            patch("gemini_connect.cli.socket.socket", return_value=fake_sock),
            patch("gemini_connect.service.server", return_value=fake_svc) as mock_server,
        ):
            cli.run(Path(tmp), self._make_args(port=None), on_ready=fake_on_ready)
            self.assertEqual(bound_ports, [47645, 0])
            self.assertEqual(mock_server.call_args.args[1], 54321)
            self.assertEqual(ready_info, [("https://example.com", "/mcp")])

    def test_explicit_port_blocked_still_raises(self):
        from gemini_connect import cli

        fake_sock = MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        err = OSError(10013, "Permission denied")
        err.winerror = 10013
        fake_sock.bind.side_effect = err

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("gemini_connect.cli.socket.socket", return_value=fake_sock),
        ):
            with self.assertRaises(OSError):
                cli.run(Path(tmp), self._make_args(port=47645))

    def test_external_tunnel_never_switches_port(self):
        from gemini_connect import cli

        fake_sock = MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        err = OSError(10013, "Permission denied")
        err.winerror = 10013
        fake_sock.bind.side_effect = err

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != "GEMINI_CONNECT_PORT"}, clear=True),
            patch("gemini_connect.cli.socket.socket", return_value=fake_sock),
        ):
            with self.assertRaises(OSError):
                cli.run(
                    Path(tmp),
                    self._make_args(port=None),
                    external_tunnel=("https://tunnel.example.com", MagicMock()),
                )


if __name__ == "__main__":
    unittest.main()
