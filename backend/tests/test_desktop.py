"""独立桌面审批伴侣与固定域名隧道单元测试。"""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import shutil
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

# 桌面伴侣 ES module 运行时最小集合：index.html 经 panel.js 依次拉起
# client.js/api.js、i18n.js、locales/* 与 renderers.js，缺一即白屏。
DESKTOP_RUNTIME_ASSETS = (
    "index.html",
    "panel.js",
    "client.js",
    "renderers.js",
    "i18n.js",
    "api.js",
    "style.css",
    "locales/en.js",
    "locales/zh-CN.js",
    "icons/icon.svg",
)


class DesktopUiTests(unittest.TestCase):
    def test_macos_uses_shared_loop_and_high_resolution_dock_icon(self):
        webview, tray, appkit, helper = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        modules = {"webview": webview, "pystray": tray, "AppKit": appkit, "PyObjCTools": helper}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(sys.modules, modules),
            patch("gemini_connect.desktop_ui.sys.platform", "darwin"),
            patch("gemini_connect.desktop_ui.LocalStaticAssetServer"),
            patch("gemini_connect.desktop_ui._load_tray_image") as load_image,
            patch("gemini_connect.desktop_ui.ApprovalWatcher") as watcher,
        ):
            directory = Path(tmp)
            save_ui_lang_pref(directory, "en")
            tray_icon = tray.Icon.return_value

            def start(setup, **kwargs):
                self.assertEqual(Path(kwargs["icon"]), resolve_ui_dir() / "icons" / "icon-1024.png")
                tray_icon.run_detached.assert_called_once()
                self.assertIs(tray_icon.visible, True)
                self.assertIs(tray.Icon.call_args.kwargs["darwin_nsapplication"], appkit.NSApplication.sharedApplication())
                self.assertIs(tray.Icon.call_args.args[1], load_image.return_value)
                setup()
                save_ui_lang_pref(directory, "zh-CN")
                watcher.call_args.kwargs["on_tick"]()
                helper.AppHelper.callAfter.assert_called_once_with(tray_icon.update_menu)

            webview.start.side_effect = start
            run_desktop_companion(directory)
            tray_icon.run.assert_not_called()
            tray_icon.stop.assert_not_called()
            self.assertIs(tray_icon.visible, False)

    def test_macos_tray_failure_never_strands_a_hidden_window(self):
        webview, tray = MagicMock(), MagicMock()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(sys.modules, {"webview": webview, "pystray": tray, "PyObjCTools": MagicMock(), "AppKit": MagicMock()}),
            patch("gemini_connect.desktop_ui.sys.platform", "darwin"),
            patch("gemini_connect.desktop_ui.LocalStaticAssetServer"),
            patch("gemini_connect.desktop_ui._load_tray_image"),
            patch("gemini_connect.desktop_ui.ApprovalWatcher"),
        ):
            webview.start.side_effect = lambda setup, **_kwargs: setup()
            tray.Icon.side_effect = RuntimeError("no status item")
            with self.assertLogs("gemini_connect.desktop_ui", level="WARNING"):
                run_desktop_companion(Path(tmp), start_hidden=True)
            webview.create_window.return_value.show.assert_called_once()
            tray.Icon.reset_mock()
            run_desktop_companion(Path(tmp), use_tray=False, start_hidden=True)
            tray.Icon.assert_not_called()
            self.assertFalse(webview.create_window.call_args.kwargs["hidden"])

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

    def test_tray_copy_mcp_url_does_not_copy_loopback_when_remote_disabled(self):
        """仅本机模式即使载荷里含陈旧回环地址，也不得复制或展示它。"""
        webview = MagicMock()
        tray = MagicMock()
        tray.Icon.return_value.visible = True
        copied: list[str] = []
        loopback = "http://127.0.0.1:47645/mcp/local"

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(sys.modules, {"webview": webview, "pystray": tray}),
            patch("gemini_connect.desktop_ui.sys.platform", "win32"),
            patch("gemini_connect.desktop_ui.LocalStaticAssetServer"),
            patch("gemini_connect.desktop_ui._load_tray_image"),
            patch("gemini_connect.desktop_ui.ApprovalWatcher") as watcher,
            patch("gemini_connect.desktop_ui.copy_to_clipboard", side_effect=copied.append),
            patch.object(
                DesktopBridgeApi,
                "get_desktop_info",
                return_value={"mcpEndpoint": loopback, "remoteEnabled": False},
            ),
        ):
            directory = Path(tmp)
            save_ui_lang_pref(directory, "zh-CN")
            controller = ServiceController(directory)

            def run_ui(setup, **_kwargs):
                setup()
                info = watcher.call_args  # noqa: F841  (keep parity with other test)
                # 找到「复制 MCP 网址」对应的回调并触发（第二个位置参数即 action）。
                copy_handler = None
                for call in tray.MenuItem.call_args_list:
                    if call.args[0](None) == "复制 MCP 网址":
                        copy_handler = call.args[1]
                self.assertIsNotNone(copy_handler, "托盘菜单必须包含复制 MCP 网址项")

                copy_handler(None, None)
                self.assertEqual(copied, [], "仅本机模式不得复制回环 MCP 地址")
                self.assertEqual(tray.Icon.return_value.notify.call_count, 1)
                message = tray.Icon.return_value.notify.call_args.args[0]
                self.assertIn("仅本机", message)
                self.assertIn("隧道", message)
                self.assertNotIn(loopback, message)

            webview.start.side_effect = run_ui
            run_desktop_companion(directory, controller=controller)
        from gemini_connect import config as gc_config

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            save_ui_lang_pref(directory, "en")
            controller = ServiceController(directory)
            # The previous worker is still alive after stop's join attempt.
            controller._worker = MagicMock()
            controller._worker.is_alive.return_value = True
            api = DesktopBridgeApi(directory, controller=controller)
            self.assertEqual(api.start_service()["error"], "The service is running or starting. Stop it first or select Restart.")
            self.assertEqual(
                api.approve_link("")["error"],
                "OAuth pairing is only available when remote access is enabled with OAuth 2.1 authentication.",
            )
            gc_config.save_config(
                directory,
                {
                    "remote_enabled": True,
                    "remote_auth": "oauth",
                    "proxy_mode": "self_hosted",
                    "origin": "https://demo.example.com",
                },
            )
            self.assertEqual(api.approve_link("")["error"], "No valid pairing code found. Copy the full code or link from the confirmation page.")

            self.assertTrue(api.dispatch({"v": 1, "op": "prefs.setLanguage", "lang": "zh-CN"})["ok"])
            result = api.restart_service()
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"], "旧服务正在关闭中，请稍候再试。")
            self.assertEqual(api.add_folder_path("")["error"], "未选择有效目录。")

    def test_tray_copy_mcp_url_copies_only_remote_endpoint(self):
        """远程启用时托盘只复制 HTTPS MCP 地址。"""
        webview = MagicMock()
        tray = MagicMock()
        tray.Icon.return_value.visible = True
        copied: list[str] = []
        endpoint = "https://demo.example.com/mcp/secret"

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(sys.modules, {"webview": webview, "pystray": tray}),
            patch("gemini_connect.desktop_ui.sys.platform", "win32"),
            patch("gemini_connect.desktop_ui.LocalStaticAssetServer"),
            patch("gemini_connect.desktop_ui._load_tray_image"),
            patch("gemini_connect.desktop_ui.ApprovalWatcher"),
            patch("gemini_connect.desktop_ui.copy_to_clipboard", side_effect=copied.append),
            patch.object(
                DesktopBridgeApi,
                "get_desktop_info",
                return_value={"mcpEndpoint": endpoint, "remoteEnabled": True},
            ),
        ):
            directory = Path(tmp)
            save_ui_lang_pref(directory, "zh-CN")
            controller = ServiceController(directory)

            def run_ui(setup, **_kwargs):
                setup()
                copy_handler = None
                for call in tray.MenuItem.call_args_list:
                    if call.args[0](None) == "复制 MCP 网址":
                        copy_handler = call.args[1]
                self.assertIsNotNone(copy_handler, "托盘菜单必须包含复制 MCP 网址项")

                copy_handler(None, None)
                self.assertEqual(copied, [endpoint])
                self.assertEqual(tray.Icon.return_value.notify.call_count, 1)
                self.assertIn(endpoint, tray.Icon.return_value.notify.call_args.args[0])

            webview.start.side_effect = run_ui
            run_desktop_companion(directory, controller=controller)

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

    def test_resolve_ui_dir_from_install_and_state_ui_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fake_pkg = root / "pkg" / "gemini_connect"
            fake_pkg.mkdir(parents=True)
            fake_module = fake_pkg / "desktop_ui.py"
            fake_module.write_text("", encoding="utf-8")

            with (
                patch.dict(os.environ, {"GEMINI_CONNECT_UI_DIR": ""}),
                patch("gemini_connect.desktop_ui.__file__", str(fake_module)),
            ):
                # Empty state directory must not resolve.
                state = root / "state"
                with self.assertRaises(FileNotFoundError):
                    resolve_ui_dir(directory=state)

                # Installed package layout: <site-packages>/gemini_connect/ui_assets
                pkg_assets = fake_pkg / "ui_assets"
                pkg_assets.mkdir()
                (pkg_assets / "index.html").write_text("", encoding="utf-8")
                (pkg_assets / "panel.js").write_text("", encoding="utf-8")
                self.assertEqual(resolve_ui_dir(directory=root / "empty-state"), pkg_assets.resolve())
                (pkg_assets / "index.html").unlink()
                (pkg_assets / "panel.js").unlink()
                pkg_assets.rmdir()

                # Installed layout: <state>/install/ui_assets. The real installer
                # copies the complete extension/src tree, including the ES module
                # runtime that index.html/panel.js depend on.
                install_assets = state / "install" / "ui_assets"
                install_assets.mkdir(parents=True)
                for rel in DESKTOP_RUNTIME_ASSETS:
                    asset = install_assets / rel
                    asset.parent.mkdir(parents=True, exist_ok=True)
                    asset.write_text("", encoding="utf-8")
                self.assertEqual(resolve_ui_dir(directory=state), install_assets.resolve())

                # State layout: <state>/ui_assets
                state2 = root / "state2"
                state_assets = state2 / "ui_assets"
                state_assets.mkdir(parents=True)
                (state_assets / "index.html").write_text("", encoding="utf-8")
                (state_assets / "panel.js").write_text("", encoding="utf-8")
                self.assertEqual(resolve_ui_dir(directory=state2), state_assets.resolve())

                # Both index.html and panel.js are required.
                (state_assets / "panel.js").unlink()
                with self.assertRaises(FileNotFoundError):
                    resolve_ui_dir(directory=state2)

    @staticmethod
    def _local_refs_in_asset(path: Path) -> list[str]:
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".html":
            return re.findall(r'\b(?:src|href)="([^"]+)"', text)
        if path.suffix == ".js":
            refs = re.findall(r'\bfrom\s+["\']([^"\']+)["\']', text)
            refs += re.findall(r'\bimport\s*\(\s*["\']([^"\']+)["\']', text)
            refs += re.findall(r'\bimport\s+["\']([^"\']+)["\']', text)
            return refs
        return []

    def _collect_local_module_refs(self, ui_dir: Path) -> set[str]:
        """Walk index.html + ES module relative imports and collect local refs."""
        external = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.-]*:|//|/|#)")
        pending = ["index.html"]
        visited: set[str] = set()
        refs: set[str] = set()
        while pending:
            rel = pending.pop()
            if rel in visited:
                continue
            visited.add(rel)
            asset = ui_dir / rel
            if not asset.is_file():
                continue
            for raw in self._local_refs_in_asset(asset):
                if external.match(raw):
                    continue
                clean = raw.split("?", 1)[0].split("#", 1)[0]
                if not clean:
                    continue
                target = (asset.parent / clean).resolve()
                try:
                    rel_target = target.relative_to(ui_dir.resolve()).as_posix()
                except ValueError:
                    # Escaping the asset directory can never be served safely.
                    rel_target = f"../{clean}"
                refs.add(rel_target)
                pending.append(rel_target)
        return refs

    def test_full_extension_src_copy_keeps_desktop_module_graph_complete(self):
        # Simulate `install.sh --desktop`: copy the whole extension/src tree into
        # <state>/install/ui_assets (never a hand-maintained whitelist), then
        # verify resolve_ui_dir agrees and every referenced module exists.
        repo_root = Path(__file__).resolve().parents[2]
        src = repo_root / "extension" / "src"
        self.assertTrue((src / "index.html").is_file(), f"missing extension UI source: {src}")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            ui_assets = state / "install" / "ui_assets"
            shutil.copytree(src, ui_assets)

            fake_pkg = root / "pkg" / "gemini_connect"
            fake_pkg.mkdir(parents=True)
            fake_module = fake_pkg / "desktop_ui.py"
            fake_module.write_text("", encoding="utf-8")
            with (
                patch.dict(os.environ, {"GEMINI_CONNECT_UI_DIR": ""}),
                patch("gemini_connect.desktop_ui.__file__", str(fake_module)),
            ):
                self.assertEqual(resolve_ui_dir(directory=state), ui_assets.resolve())

            for rel in DESKTOP_RUNTIME_ASSETS:
                self.assertTrue((ui_assets / rel).is_file(), f"missing desktop runtime asset: {rel}")

            referenced = self._collect_local_module_refs(ui_assets)
            self.assertIn("panel.js", referenced)
            self.assertIn("i18n.js", referenced)
            self.assertIn("renderers.js", referenced)
            self.assertIn("locales/en.js", referenced)
            self.assertIn("locales/zh-CN.js", referenced)
            missing = sorted(rel for rel in referenced if not (ui_assets / rel).is_file())
            self.assertEqual(missing, [], f"module graph references missing files: {missing}")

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
            self.assertIn(b"tab-connect", body)
            self.assertIn(b"tab-workspaces", body)
            self.assertIn(b"tab-activity", body)
            self.assertNotIn(b"desktop-bar", body)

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

            api = DesktopBridgeApi(
                state,
                cli_settings_path=Path(tmp) / "gemini_settings.json",
                autostart_platform="win32",
                tunnel_adapter=_FakeTunnelAdapter(),
                probe_adapter=_FakeProbeAdapter(),
            )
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
        from gemini_connect.proxy_adapters import CloudflaredTunnelAdapter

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

        adapter = CloudflaredTunnelAdapter(
            which_fn=lambda: "cloudflared",
            popen_fn=lambda *_args, **_kwargs: proc,
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"GEMINI_CONNECT_TUNNEL_TOKEN": ""}),
        ):
            controller = ServiceController(Path(tmp), tunnel_adapter=adapter)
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
            self.assertTrue((fresh_dir / "config.json").is_file())
            self.assertFalse((fresh_dir / "desktop_prefs.json").exists())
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
            # 连接器/标签/legacy 绑定都应随 UI 删除工作区一起清理。
            from gemini_connect import connector_store as cs
            from gemini_connect.config import ensure_secret_url_token, read_secret_url_token
            from gemini_connect.delegate_sessions import SessionStore, make_record

            ensure_secret_url_token(state)
            cs.bind_legacy_token(state, "ws-two")
            cs.write_connector(state, "ws-two", {"name": "WS Two"})
            SessionStore(state).put(
                "ws-two",
                make_record(
                    target_id="T1",
                    ws_url="ws://127.0.0.1:9222/devtools/page/T1",
                    cdp_port=9222,
                    connector_name="WS Two",
                ),
            )
            admin = WorkspaceAdmin(catalog, store, origin, registry_path, write_json)
            live_result = admin.remove("ws-two")
            self.assertEqual(live_result, {"removedId": "ws-two", "defaultProjectId": None, "projectsCount": 0})
            self.assertIsNone(cs.read_connector(state, "ws-two"))
            self.assertIsNone(SessionStore(state).get("ws-two"))
            self.assertIsNone(cs.legacy_token_binding(state))
            self.assertIsNone(read_secret_url_token(state))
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
        tunnel_adapter = _FakeTunnelAdapter(quick_origin="https://fail.trycloudflare.com")

        def failing_run(*_args, **_kwargs):
            raise OSError(10048, "Address already in use")

        with tempfile.TemporaryDirectory() as tmp:
            ctrl = ServiceController(Path(tmp), runner=failing_run, tunnel_adapter=tunnel_adapter)
            res = ctrl.start({"proxy_mode": "cloudflare_quick", "local_port": 47645})
            self.assertTrue(res["ok"])
            st = _wait_for_lifecycle(ctrl, "error")
            self.assertEqual(st["lifecycle"], "error")
            self.assertFalse(st["tunnelRunning"])
            self.assertEqual(len(tunnel_adapter.handles), 1)
            self.assertEqual(tunnel_adapter.handles[0].stop_calls, 1)
            self.assertFalse(tunnel_adapter.handles[0].is_running())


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


class _FakeTunnelHandle:
    """In-memory Seam 4 TunnelHandle stub for deterministic offline lifecycle tests."""

    def __init__(self, *, origin: str, mode: str):
        self._origin = origin
        self._mode = mode
        self._running = True
        self._returncode: int | None = None
        self.stop_calls = 0

    @property
    def origin(self) -> str:
        return self._origin

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def returncode(self) -> int | None:
        return self._returncode

    def is_running(self) -> bool:
        return self._running

    def stop(self) -> None:
        self.stop_calls += 1
        self._running = False
        if self._returncode is None:
            self._returncode = 0

    def crash(self, code: int = 1) -> None:
        self._returncode = code
        self._running = False


class _FakeTunnelAdapter:
    """Seam 4 TunnelAdapter stub supporting Quick/Named tunnels, cancellation, and error simulation."""

    def __init__(
        self,
        *,
        installed: bool = True,
        quick_origin: str = "https://stub-quick.trycloudflare.com",
        quick_error: Exception | None = None,
        named_error: Exception | None = None,
        block_quick_until_stop: bool = False,
    ):
        self.installed = installed
        self.quick_origin = quick_origin
        self.quick_error = quick_error
        self.named_error = named_error
        self.block_quick_until_stop = block_quick_until_stop
        self.quick_started_event = threading.Event()
        self.calls: list[tuple] = []
        self.handles: list[_FakeTunnelHandle] = []

    def detect_cloudflared(self, *, platform=None, directory=None):
        from gemini_connect.proxy_adapters import CloudflaredStatus, cloudflared_install_hint

        plat = platform or "darwin"
        if not self.installed:
            return CloudflaredStatus(
                installed=False,
                executable=None,
                version=None,
                platform=plat,
                install_hint=cloudflared_install_hint(plat, directory=directory),
            )
        return CloudflaredStatus(
            installed=True,
            executable="/opt/stub/cloudflared",
            version="cloudflared version 2026.1.0",
            platform=plat,
            install_hint="",
        )

    def start_quick_tunnel(self, local_port, *, stop_event=None, timeout=45.0, platform=None, directory=None):
        from gemini_connect.proxy_adapters import TunnelStartError

        self.calls.append(("quick", local_port))
        if self.block_quick_until_stop:
            self.quick_started_event.set()
            while stop_event is not None and not stop_event.is_set():
                stop_event.wait(0.02)
            raise TunnelStartError("cancelled", "Quick Tunnel startup cancelled.")
        if self.quick_error is not None:
            raise self.quick_error
        handle = _FakeTunnelHandle(origin=self.quick_origin, mode="cloudflare_quick")
        self.handles.append(handle)
        return handle

    def start_named_tunnel(
        self,
        tunnel_token,
        origin,
        local_port,
        *,
        stop_event=None,
        startup_wait=1.5,
        platform=None,
        directory=None,
    ):
        self.calls.append(("named", tunnel_token, origin, local_port))
        if self.named_error is not None:
            raise self.named_error
        handle = _FakeTunnelHandle(origin=origin, mode="cloudflare_named")
        self.handles.append(handle)
        return handle


class _FakeProbeAdapter:
    """Seam 4 HealthProbeAdapter stub for deterministic offline /healthz probing."""

    def __init__(self, *, ok: bool = True, status: str = "ok", http_status: int | None = 200, detail: str = "ready"):
        self.ok = ok
        self.status = status
        self.http_status = http_status
        self.detail = detail
        self.calls: list[tuple[str, float]] = []

    def probe(self, origin: str, *, timeout: float = 8.0, directory=None):
        from gemini_connect.proxy_adapters import HealthProbeResult, probe_hint
        from gemini_connect.settings import validate_https_origin

        normalized = validate_https_origin(origin)
        self.calls.append((normalized, timeout))
        return HealthProbeResult(
            ok=self.ok,
            status=self.status,
            url=f"{normalized}/healthz",
            http_status=self.http_status,
            detail=self.detail,
            hint=probe_hint(self.status, http_status=self.http_status, directory=directory),
            latency_ms=12,
        )


def _wait_for_lifecycle(ctrl, expected: str, *, timeout: float = 2.0) -> dict:
    deadline = threading.Event()
    for _ in range(int(timeout / 0.02)):
        st = ctrl.status()
        if st["lifecycle"] == expected:
            return st
        deadline.wait(0.02)
    return ctrl.status()


class DesktopServiceControllerV2Tests(unittest.TestCase):
    def _make_fake_runner(self, recorded: list):
        def fake_run(directory, args, *, mode=None, on_ready=None, stop_event=None, external_tunnel=None):
            port = args.port or 47645
            remote_enabled = not getattr(args, "local_only", False)
            auth_mode = getattr(args, "auth", None) or "secret-url"
            if external_tunnel is not None:
                origin = external_tunnel[0]
            elif remote_enabled and getattr(args, "origin", None):
                origin = args.origin
            else:
                origin = f"http://127.0.0.1:{port}"
            if remote_enabled:
                if auth_mode == "secret-url":
                    secret = ensure_secret_url_token(directory)
                    mcp_path = f"/mcp/{secret}"
                else:
                    mcp_path = "/mcp"
            else:
                mcp_path = ""
            recorded.append({
                "mode": mode,
                "local_only": bool(getattr(args, "local_only", False)),
                "auth": auth_mode,
                "origin": origin,
                "mcp_path": mcp_path,
                "port": port,
                "external_tunnel": external_tunnel is not None,
            })

            class DummySvc:
                should_exit = False

            svc = DummySvc()
            if on_ready:
                on_ready(origin, svc, mcp_path, auth_mode)
            while not stop_event.is_set() and not svc.should_exit:
                stop_event.wait(0.02)

        return fake_run

    def test_unified_config_interop_with_cli_and_legacy_prefs_upgrade(self):
        from gemini_connect import config as gc_config
        from gemini_connect.desktop_ui import DesktopServiceController
        from gemini_connect.proxy_wizard import apply_wizard_config

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # 1) Legacy desktop_prefs.json is read cleanly when config.json does not exist yet.
            write_json(
                state / "desktop_prefs.json",
                {"mode": "serve", "authMode": "secret-url", "origin": "https://legacy.example.com", "port": 48123},
            )
            ctrl = DesktopServiceController(state)
            st0 = ctrl.status()
            self.assertEqual(st0["proxyMode"], "self_hosted")
            self.assertEqual(st0["config"]["origin"], "https://legacy.example.com")
            self.assertEqual(st0["config"]["local_port"], 48123)

            # 2) CLI wizard writes config.json -> controller immediately sees new config without re-instantiation.
            apply_wizard_config(
                state,
                proxy_mode="self_hosted",
                origin="https://cli-updated.example.com",
                remote_auth="secret-url",
                local_port=48222,
            )
            st1 = ctrl.status()
            self.assertEqual(st1["config"]["origin"], "https://cli-updated.example.com")
            self.assertEqual(st1["config"]["local_port"], 48222)
            self.assertTrue((state / "config.json").is_file())

            # 3) Desktop controller start with config patch writes unified config.json -> CLI sees it immediately.
            recorded = []
            ctrl2 = DesktopServiceController(state, runner=self._make_fake_runner(recorded))
            res = ctrl2.start({"proxy_mode": "none", "local_port": 48333})
            self.assertTrue(res["ok"], res)
            st2 = _wait_for_lifecycle(ctrl2, "running")
            try:
                self.assertFalse(st2["remoteEnabled"])
                self.assertEqual(st2["proxyMode"], "none")
                self.assertEqual(st2["mcpEndpoint"], "")
                self.assertEqual(st2["localChannel"]["url"], "http://127.0.0.1:48333/mcp/local")
                self.assertTrue(st2["localChannel"]["running"])
                disk_cfg = gc_config.load_config(state)
                self.assertEqual(disk_cfg["proxy_mode"], "none")
                self.assertFalse(disk_cfg["remote_enabled"])
                self.assertEqual(disk_cfg["local_port"], 48333)
            finally:
                ctrl2.stop()

    def test_dual_channel_quick_named_self_hosted_and_tunnel_abnormal_exit(self):
        from gemini_connect.desktop_ui import DesktopServiceController

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            recorded = []
            tunnel_adapter = _FakeTunnelAdapter(quick_origin="https://quick-demo.trycloudflare.com")
            ctrl = DesktopServiceController(
                state,
                runner=self._make_fake_runner(recorded),
                tunnel_adapter=tunnel_adapter,
            )

            # A) Quick Tunnel (default remote_auth=secret-url)
            res = ctrl.start({"proxy_mode": "cloudflare_quick", "local_port": 48400})
            self.assertTrue(res["ok"], res)
            st = _wait_for_lifecycle(ctrl, "running")
            self.assertTrue(st["remoteEnabled"])
            self.assertEqual(st["proxyMode"], "cloudflare_quick")
            self.assertEqual(st["authMode"], "secret-url")
            self.assertEqual(st["origin"], "https://quick-demo.trycloudflare.com")
            self.assertTrue(st["mcpEndpoint"].startswith("https://quick-demo.trycloudflare.com/mcp/"))
            self.assertEqual(st["localChannel"]["url"], "http://127.0.0.1:48400/mcp/local")
            self.assertTrue(st["tunnelRunning"])
            self.assertEqual(len(tunnel_adapter.handles), 1)
            quick_handle = tunnel_adapter.handles[0]

            # B) Simulate abnormal tunnel exit -> service stops & lifecycle becomes "error"
            quick_handle.crash(code=2)
            st_err = _wait_for_lifecycle(ctrl, "error")
            self.assertEqual(st_err["lifecycle"], "error")
            self.assertIn("2", st_err["error"])
            self.assertFalse(st_err["tunnelRunning"])

            # C) Named Tunnel
            res_named = ctrl.start({
                "proxy_mode": "cloudflare_named",
                "origin": "https://named.example.com",
                "tunnel_token": "cf-named-token-123",
                "local_port": 48401,
            })
            self.assertTrue(res_named["ok"], res_named)
            st_named = _wait_for_lifecycle(ctrl, "running")
            self.assertEqual(st_named["origin"], "https://named.example.com")
            self.assertEqual(st_named["proxyMode"], "cloudflare_named")
            self.assertTrue(st_named["tunnelRunning"])
            named_handle = tunnel_adapter.handles[-1]

            # D) Switch to self_hosted via restart -> old named tunnel must be stopped cleanly
            res_self = ctrl.restart({
                "proxy_mode": "self_hosted",
                "origin": "https://vps.example.com",
                "local_port": 48402,
            })
            self.assertTrue(res_self["ok"], res_self)
            st_self = _wait_for_lifecycle(ctrl, "running")
            self.assertFalse(named_handle.is_running())
            self.assertEqual(named_handle.stop_calls, 1)
            self.assertEqual(st_self["proxyMode"], "self_hosted")
            self.assertEqual(st_self["origin"], "https://vps.example.com")
            self.assertFalse(st_self["tunnelRunning"])
            self.assertTrue(ctrl.stop()["ok"])

    def test_rotate_secret_preserves_remote_secret_workspace_policies_and_restarts(self):
        from gemini_connect.desktop_ui import DesktopServiceController
        from gemini_connect.owner_auth import REMOTE_SECRET_CONNECTION_ID

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            proj = state / "demo-proj"
            proj.mkdir()
            write_json(
                state / "projects.json",
                {"default": "demo", "projects": {"demo": {"root": str(proj), "instructions": [], "tasks": {}}}},
            )
            store = Store(state / "control.sqlite3")
            store.sync_links("https://rot.example.com", {REMOTE_SECRET_CONNECTION_ID: "Remote"})
            policy = {
                "connectionId": REMOTE_SECRET_CONNECTION_ID,
                "read": "allow",
                "write": "ask",
                "delete": "deny",
                "push": "deny",
                "power": "deny",
                "tasks": {},
                "plugins": {},
            }
            store.save("demo", policy, 0, {"demo": {"root": str(proj), "tasks": {}}}, set())

            recorded = []
            tunnel_adapter = _FakeTunnelAdapter(quick_origin="https://keep-url.trycloudflare.com")
            ctrl = DesktopServiceController(
                state,
                runner=self._make_fake_runner(recorded),
                tunnel_adapter=tunnel_adapter,
            )
            ctrl.start({"proxy_mode": "cloudflare_quick", "local_port": 48410})
            st1 = _wait_for_lifecycle(ctrl, "running")
            try:
                old_endpoint = st1["mcpEndpoint"]
                rot = ctrl.rotate_secret()
                self.assertTrue(rot["ok"], rot)
                self.assertTrue(rot["restarted"])
                self.assertEqual(rot["connectionId"], REMOTE_SECRET_CONNECTION_ID)
                st2 = _wait_for_lifecycle(ctrl, "running")
                self.assertNotEqual(st2["mcpEndpoint"], old_endpoint)
                # Tunnel handle is reused on secret rotation so trycloudflare URL stays stable.
                self.assertEqual(len(tunnel_adapter.handles), 1)
                self.assertTrue(tunnel_adapter.handles[0].is_running())
                # Existing remote-secret workspace policy is completely preserved.
                with store.tx() as db:
                    rev, saved_policy = store.policy(db, REMOTE_SECRET_CONNECTION_ID, "demo")
                self.assertEqual(rev, 1)
                self.assertEqual(saved_policy["read"], "allow")
                self.assertEqual(saved_policy["write"], "ask")

                # Custom 256-bit secret rotation also works.
                custom = "CustomSecretToken_0123456789abcdef0123456789"
                rot_custom = ctrl.rotate_secret(custom_token=custom)
                self.assertTrue(rot_custom["ok"], rot_custom)
                st3 = _wait_for_lifecycle(ctrl, "running")
                self.assertEqual(st3["mcpPath"], f"/mcp/{custom}")
            finally:
                ctrl.stop()


class DesktopBridgeApiV2Tests(unittest.TestCase):
    def _make_fake_launchctl(self):
        loaded: set[str] = set()
        commands: list[list[str]] = []

        def runner(argv):
            import subprocess

            cmd = list(argv)
            commands.append(cmd)
            if len(cmd) >= 3 and cmd[0] == "launchctl":
                sub = cmd[1]
                if sub == "bootstrap":
                    plist = Path(cmd[3])
                    label = plist.stem
                    loaded.add(f"{cmd[2]}/{label}")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if sub == "bootout":
                    loaded.discard(cmd[2])
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                if sub == "print":
                    rc = 0 if cmd[2] in loaded else 113
                    return subprocess.CompletedProcess(cmd, rc, "loaded" if rc == 0 else "", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        return runner, commands, loaded

    def _make_fake_runner(self, recorded: list):
        def fake_run(directory, args, *, mode=None, on_ready=None, stop_event=None, external_tunnel=None):
            port = args.port or 47645
            remote_enabled = not getattr(args, "local_only", False)
            auth_mode = getattr(args, "auth", None) or "secret-url"
            if external_tunnel is not None:
                origin = external_tunnel[0]
            elif remote_enabled and getattr(args, "origin", None):
                origin = args.origin
            else:
                origin = f"http://127.0.0.1:{port}"
            if remote_enabled:
                if auth_mode == "secret-url":
                    secret = ensure_secret_url_token(directory)
                    mcp_path = f"/mcp/{secret}"
                else:
                    mcp_path = "/mcp"
            else:
                mcp_path = ""
            recorded.append({
                "mode": mode,
                "local_only": bool(getattr(args, "local_only", False)),
                "auth": auth_mode,
                "origin": origin,
                "mcp_path": mcp_path,
                "port": port,
            })

            class DummySvc:
                should_exit = False

            svc = DummySvc()
            if on_ready:
                on_ready(origin, svc, mcp_path, auth_mode)
            while not stop_event.is_set() and not svc.should_exit:
                stop_event.wait(0.02)

        return fake_run

    def test_get_desktop_info_dual_channel_minimal_exposure_and_integrations(self):
        from gemini_connect import config as gc_config
        from gemini_connect.desktop_ui import DesktopServiceController
        from gemini_connect.owner_auth import LOCAL_CONNECTION_ID, REMOTE_SECRET_CONNECTION_ID

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            cli_settings = root / "gemini" / "settings.json"
            launch_agents = root / "LaunchAgents"
            launchctl, _, _ = self._make_fake_launchctl()
            tunnel_adapter = _FakeTunnelAdapter()
            probe_adapter = _FakeProbeAdapter()
            recorded = []

            local_tok = gc_config.ensure_local_token(state)
            ctrl = DesktopServiceController(
                state,
                runner=self._make_fake_runner(recorded),
                tunnel_adapter=tunnel_adapter,
                probe_adapter=probe_adapter,
                platform="darwin",
            )
            api = DesktopBridgeApi(
                state,
                controller=ctrl,
                cli_settings_path=cli_settings,
                autostart_platform="darwin",
                autostart_launch_agents_dir=launch_agents,
                autostart_runner=launchctl,
                autostart_executable="/opt/stub/gemini-connect",
                tunnel_adapter=tunnel_adapter,
                probe_adapter=probe_adapter,
                platform="darwin",
            )

            # 1) Local-only running state
            self.assertTrue(api.start_service({"proxy_mode": "none", "local_port": 48500})["ok"])
            _wait_for_lifecycle(ctrl, "running")
            try:
                info = api.get_desktop_info()
                self.assertEqual(info["lifecycle"], "running")
                self.assertFalse(info["remoteEnabled"])
                self.assertEqual(info["proxyMode"], "none")
                self.assertEqual(info["localChannel"]["url"], "http://127.0.0.1:48500/mcp/local")
                self.assertEqual(info["localChannel"]["connectionId"], LOCAL_CONNECTION_ID)
                self.assertEqual(info["localChannel"]["approvalMode"], "delegate_cli")
                self.assertTrue(info["localChannel"]["running"])
                self.assertFalse(info["remoteChannel"]["enabled"])
                self.assertFalse(info["remoteChannel"]["running"])
                self.assertFalse(info["remoteChannel"]["hasTunnelToken"])
                self.assertFalse(info["remoteChannel"]["hasSecretToken"])
                self.assertFalse(info["remoteChannel"]["oauthPairingAllowed"])
                self.assertEqual(info["webFileCards"], "auto")
                self.assertTrue(info["autoContinue"])
                self.assertEqual(info["autoContinueMax"], 3)
                self.assertEqual(info["cliIntegration"]["status"], "not_configured")
                self.assertEqual(info["autostart"]["status"], "not_installed")
                self.assertTrue(info["cloudflared"]["installed"])
                self.assertEqual([p["id"] for p in info["permissionPresets"]], ["readonly", "standard", "full_trust"])

                # 2) Switch to Named Tunnel with secret token -> raw tunnel_token & local_token never leaked!
                raw_tunnel_token = "cf-super-secret-tunnel-token-999"
                self.assertTrue(
                    api.restart_service({
                        "proxy_mode": "cloudflare_named",
                        "origin": "https://named-info.example.com",
                        "tunnel_token": raw_tunnel_token,
                        "local_port": 48500,
                    })["ok"]
                )
                _wait_for_lifecycle(ctrl, "running")
                info2 = api.get_desktop_info()
                self.assertTrue(info2["remoteEnabled"])
                self.assertEqual(info2["remoteChannel"]["proxyMode"], "cloudflare_named")
                self.assertEqual(info2["remoteChannel"]["origin"], "https://named-info.example.com")
                self.assertEqual(info2["remoteChannel"]["authMode"], "secret-url")
                self.assertEqual(info2["remoteChannel"]["connectionId"], REMOTE_SECRET_CONNECTION_ID)
                self.assertTrue(info2["remoteChannel"]["hasTunnelToken"])
                self.assertTrue(info2["remoteChannel"]["hasSecretToken"])
                self.assertTrue(info2["remoteChannel"]["mcpEndpoint"].startswith("https://named-info.example.com/mcp/"))
                self.assertFalse(info2["remoteChannel"]["oauthPairingAllowed"])
                serialized = json.dumps(info2)
                self.assertNotIn(raw_tunnel_token, serialized)
                self.assertNotIn(local_tok, serialized)
            finally:
                ctrl.stop()

    def test_config_toggles_and_secret_rotation_bridge(self):
        from gemini_connect import config as gc_config
        from gemini_connect.desktop_ui import DesktopServiceController
        from gemini_connect.owner_auth import REMOTE_SECRET_CONNECTION_ID

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            launchctl, _, _ = self._make_fake_launchctl()
            recorded = []
            ctrl = DesktopServiceController(state, runner=self._make_fake_runner(recorded))
            api = DesktopBridgeApi(
                state,
                controller=ctrl,
                cli_settings_path=root / "settings.json",
                autostart_platform="darwin",
                autostart_launch_agents_dir=root / "LaunchAgents",
                autostart_runner=launchctl,
                tunnel_adapter=_FakeTunnelAdapter(),
                probe_adapter=_FakeProbeAdapter(),
            )

            # Local CLI approval toggle
            r1 = api.set_local_cli_approval("desktop_approval")
            self.assertTrue(r1["ok"], r1)
            self.assertEqual(r1["localCliApproval"], "desktop_approval")
            self.assertEqual(gc_config.load_config(state)["local_cli_approval"], "desktop_approval")
            self.assertFalse(api.set_local_cli_approval("bogus")["ok"])

            # Web file cards toggle
            r2 = api.set_web_file_cards("off")
            self.assertTrue(r2["ok"], r2)
            self.assertEqual(r2["webFileCards"], "off")
            self.assertEqual(gc_config.load_config(state)["web_file_cards"], "off")
            self.assertFalse(api.set_web_file_cards("invalid")["ok"])

            # Auto-continue toggle and max rounds
            r3 = api.set_auto_continue(False)
            self.assertTrue(r3["ok"], r3)
            self.assertFalse(r3["autoContinue"])
            self.assertEqual(r3["autoContinueMax"], 3)
            self.assertFalse(gc_config.load_config(state)["auto_continue"])
            r4 = api.set_auto_continue_max(6)
            self.assertTrue(r4["ok"], r4)
            self.assertEqual(r4["autoContinueMax"], 6)
            self.assertEqual(gc_config.load_config(state)["auto_continue_max"], 6)
            self.assertFalse(api.set_auto_continue("yes")["ok"])
            for bad in (0, 21, True, "5"):
                self.assertFalse(api.set_auto_continue_max(bad)["ok"], bad)

            # Rotate remote secret (auto + custom + invalid)
            self.assertTrue(
                api.start_service({
                    "proxy_mode": "self_hosted",
                    "origin": "https://rot-api.example.com",
                    "local_port": 48510,
                })["ok"]
            )
            _wait_for_lifecycle(ctrl, "running")
            try:
                old_ep = api.get_desktop_info()["mcpEndpoint"]
                rot = api.rotate_remote_secret()
                self.assertTrue(rot["ok"], rot)
                self.assertEqual(rot["connectionId"], REMOTE_SECRET_CONNECTION_ID)
                self.assertTrue(rot["restarted"])
                _wait_for_lifecycle(ctrl, "running")
                new_ep = api.get_desktop_info()["mcpEndpoint"]
                self.assertNotEqual(new_ep, old_ep)

                custom = "MyCustomBridgeSecretToken_0123456789abcdef"
                rot2 = api.rotate_remote_secret(custom_token=custom)
                self.assertTrue(rot2["ok"], rot2)
                _wait_for_lifecycle(ctrl, "running")
                self.assertEqual(api.get_desktop_info()["mcpEndpoint"], f"https://rot-api.example.com/mcp/{custom}")

                self.assertFalse(api.rotate_remote_secret(custom_token="too-short")["ok"])
            finally:
                ctrl.stop()

    def test_cli_integration_and_autostart_bridges_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            cli_settings = root / "gemini" / "settings.json"
            cli_settings.parent.mkdir(parents=True)
            cli_settings.write_text(
                json.dumps({"theme": "dark", "mcpServers": {"other": {"httpUrl": "http://127.0.0.1:9999/mcp"}}}),
                encoding="utf-8",
            )
            launch_agents = root / "LaunchAgents"
            launchctl, commands, _ = self._make_fake_launchctl()

            api = DesktopBridgeApi(
                state,
                cli_settings_path=cli_settings,
                autostart_platform="darwin",
                autostart_launch_agents_dir=launch_agents,
                autostart_runner=launchctl,
                autostart_executable="/opt/stub/gemini-connect",
                tunnel_adapter=_FakeTunnelAdapter(),
                probe_adapter=_FakeProbeAdapter(),
            )

            # Gemini CLI bridge: status -> install -> status -> uninstall
            st0 = api.get_cli_integration_status()
            self.assertTrue(st0["ok"])
            self.assertFalse(st0["configured"])

            inst = api.install_cli_integration()
            self.assertTrue(inst["ok"], inst)
            self.assertEqual(inst["action"], "installed")
            self.assertTrue(inst["in_sync"])
            # Never return raw Bearer token in API response
            from gemini_connect.config import read_local_token

            tok = read_local_token(state)
            self.assertIsNotNone(tok)
            self.assertNotIn(tok, json.dumps(inst))

            written = json.loads(cli_settings.read_text(encoding="utf-8"))
            self.assertEqual(written["theme"], "dark")
            self.assertIn("other", written["mcpServers"])
            self.assertIn("gemini-connect", written["mcpServers"])

            st1 = api.get_cli_integration_status()
            self.assertTrue(st1["ok"])
            self.assertEqual(st1["status"], "synced")

            uninst = api.uninstall_cli_integration()
            self.assertTrue(uninst["ok"], uninst)
            self.assertTrue(uninst["removed"])
            written_after = json.loads(cli_settings.read_text(encoding="utf-8"))
            self.assertNotIn("gemini-connect", written_after["mcpServers"])
            self.assertIn("other", written_after["mcpServers"])

            # macOS autostart bridge: status -> install -> status -> uninstall
            as0 = api.get_autostart_status()
            self.assertTrue(as0["ok"])
            self.assertTrue(as0["supported"])
            self.assertFalse(as0["installed"])

            as_inst = api.install_autostart()
            self.assertTrue(as_inst["ok"], as_inst)
            self.assertTrue(as_inst["installed"])
            self.assertTrue(as_inst["loaded"])
            self.assertTrue(Path(as_inst["plist_path"]).is_file())
            self.assertTrue(any(c[0] == "launchctl" and c[1] == "bootstrap" for c in commands))

            as1 = api.get_autostart_status()
            self.assertEqual(as1["status"], "active")

            as_un = api.uninstall_autostart()
            self.assertTrue(as_un["ok"], as_un)
            self.assertTrue(as_un["removed"])
            self.assertFalse(Path(as_inst["plist_path"]).exists())

            # Windows autostart bridge uses the per-user Run key and supports install/uninstall.
            class _WinRegistry:
                HKEY_CURRENT_USER = "HKCU"
                KEY_READ = 1
                KEY_SET_VALUE = 2
                REG_SZ = 1

                def __init__(self):
                    self.values: dict[tuple[str, str], str] = {}

                class _Handle:
                    def __init__(self, key):
                        self.key = key

                    def __enter__(self):
                        return self

                    def __exit__(self, *exc):
                        return False

                def OpenKey(self, root, key, reserved, access):
                    return self._Handle(key)

                def CreateKeyEx(self, root, key, reserved, access):
                    return self._Handle(key)

                def QueryValueEx(self, handle, name):
                    if (handle.key, name) not in self.values:
                        raise FileNotFoundError(name)
                    return self.values[(handle.key, name)], 1

                def SetValueEx(self, handle, name, reserved, kind, value):
                    self.values[(handle.key, name)] = value

                def DeleteValue(self, handle, name):
                    if (handle.key, name) not in self.values:
                        raise FileNotFoundError(name)
                    del self.values[(handle.key, name)]

            win_api = DesktopBridgeApi(
                state,
                cli_settings_path=cli_settings,
                autostart_platform="win32",
                autostart_registry=_WinRegistry(),
                autostart_executable="/opt/stub/gemini-connect",
                tunnel_adapter=_FakeTunnelAdapter(),
                probe_adapter=_FakeProbeAdapter(),
            )
            win_st = win_api.get_autostart_status()
            self.assertTrue(win_st["ok"])
            self.assertTrue(win_st["supported"])
            self.assertEqual(win_st["backend"], "windows_run_key")
            self.assertEqual(win_st["status"], "not_installed")
            win_inst = win_api.install_autostart()
            self.assertTrue(win_inst["ok"])
            self.assertTrue(win_inst["installed"])
            win_un = win_api.uninstall_autostart()
            self.assertTrue(win_un["ok"])
            self.assertTrue(win_un["removed"])

    def test_proxy_wizard_bridge_templates_cloudflared_probe_and_save(self):
        from gemini_connect import config as gc_config
        from gemini_connect.desktop_ui import DesktopServiceController

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            launchctl, _, _ = self._make_fake_launchctl()
            recorded = []
            tunnel_adapter = _FakeTunnelAdapter(installed=True)
            probe_ok = _FakeProbeAdapter(ok=True, status="ok", http_status=200)
            ctrl = DesktopServiceController(
                state,
                runner=self._make_fake_runner(recorded),
                tunnel_adapter=tunnel_adapter,
                probe_adapter=probe_ok,
                platform="darwin",
            )
            api = DesktopBridgeApi(
                state,
                controller=ctrl,
                cli_settings_path=root / "settings.json",
                autostart_platform="darwin",
                autostart_launch_agents_dir=root / "LaunchAgents",
                autostart_runner=launchctl,
                tunnel_adapter=tunnel_adapter,
                probe_adapter=probe_ok,
                platform="darwin",
            )

            # Templates
            nginx = api.render_proxy_template("nginx", "https://mcp.example.com", 48600)
            self.assertTrue(nginx["ok"], nginx)
            self.assertIn("access_log off;", nginx["template"])
            self.assertIn("127.0.0.1:48600", nginx["template"])

            caddy = api.render_proxy_template("caddy", "https://mcp.example.com", 48600)
            self.assertTrue(caddy["ok"], caddy)
            self.assertIn("log_skip /mcp/*", caddy["template"])

            self.assertFalse(api.render_proxy_template("apache", "https://mcp.example.com")["ok"])
            self.assertFalse(api.render_proxy_template("nginx", "http://insecure.example.com")["ok"])

            # cloudflared detection + public /healthz probe
            cf = api.check_cloudflared()
            self.assertTrue(cf["ok"])
            self.assertTrue(cf["installed"])

            pr = api.probe_proxy_origin("https://mcp.example.com")
            self.assertTrue(pr["ok"])
            self.assertEqual(pr["status"], "ok")
            self.assertEqual(pr["url"], "https://mcp.example.com/healthz")

            bad_pr = api.probe_proxy_origin("http://not-https.example.com")
            self.assertFalse(bad_pr["ok"])
            self.assertEqual(bad_pr["status"], "invalid_origin")

            # Failing probe adapter returns structured hint
            failing_api = DesktopBridgeApi(
                state,
                cli_settings_path=root / "settings.json",
                autostart_platform="darwin",
                autostart_launch_agents_dir=root / "LaunchAgents",
                autostart_runner=launchctl,
                tunnel_adapter=_FakeTunnelAdapter(installed=False),
                probe_adapter=_FakeProbeAdapter(ok=False, status="bad_gateway", http_status=502, detail="HTTP 502"),
                platform="darwin",
            )
            fail_cf = failing_api.check_cloudflared()
            self.assertTrue(fail_cf["ok"])
            self.assertFalse(fail_cf["installed"])
            self.assertIn("brew install cloudflared", fail_cf["installHint"])
            fail_pr = failing_api.probe_proxy_origin("https://mcp.example.com")
            self.assertFalse(fail_pr["ok"])
            self.assertEqual(fail_pr["status"], "bad_gateway")
            self.assertTrue(bool(fail_pr["hint"]))

            # Start service in local-only mode, then save Named Tunnel via wizard -> persists & restarts
            self.assertTrue(api.start_service({"proxy_mode": "none", "local_port": 48600})["ok"])
            _wait_for_lifecycle(ctrl, "running")
            try:
                saved = api.save_proxy_wizard({
                    "proxyMode": "cloudflare_named",
                    "origin": "https://named-wiz.example.com",
                    "tunnelToken": "cf-wizard-secret-tok",
                    "remoteAuth": "secret-url",
                    "localPort": 48600,
                    "probe": True,
                })
                self.assertTrue(saved["ok"], saved)
                self.assertTrue(saved["restarted"])
                self.assertTrue(saved["probe"]["ok"])
                self.assertTrue(saved["hasTunnelToken"])
                self.assertNotIn("cf-wizard-secret-tok", json.dumps(saved))
                _wait_for_lifecycle(ctrl, "running")
                self.assertEqual(gc_config.load_config(state)["tunnel_token"], "cf-wizard-secret-tok")

                # Wizard state reflects saved config without exposing raw tunnel_token
                wstate = api.get_proxy_wizard_state()
                self.assertTrue(wstate["ok"])
                self.assertEqual(wstate["proxyMode"], "cloudflare_named")
                self.assertTrue(wstate["hasTunnelToken"])
                self.assertNotIn("cf-wizard-secret-tok", json.dumps(wstate))

                # Updating origin without re-entering tunnelToken preserves saved tunnel_token!
                saved2 = api.save_proxy_wizard({
                    "proxyMode": "cloudflare_named",
                    "origin": "https://named-wiz2.example.com",
                    "remoteAuth": "secret-url",
                })
                self.assertTrue(saved2["ok"], saved2)
                self.assertEqual(gc_config.load_config(state)["tunnel_token"], "cf-wizard-secret-tok")
                self.assertEqual(gc_config.load_config(state)["origin"], "https://named-wiz2.example.com")
            finally:
                ctrl.stop()

    def test_oauth_pairing_gate_only_allowed_in_oauth_mode(self):
        from gemini_connect import config as gc_config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            origin = "https://oauth-gate.example.com"
            launchctl, _, _ = self._make_fake_launchctl()
            api = DesktopBridgeApi(
                state,
                cli_settings_path=root / "settings.json",
                autostart_platform="darwin",
                autostart_launch_agents_dir=root / "LaunchAgents",
                autostart_runner=launchctl,
                tunnel_adapter=_FakeTunnelAdapter(),
                probe_adapter=_FakeProbeAdapter(),
            )

            # Prepare a real pending OAuth ticket in owner.sqlite3
            auth = OwnerAuth(state / "owner.sqlite3", origin, "registered project permissions")
            client = OAuthClientInformationFull(
                client_id="client-gate",
                redirect_uris=["https://oauth-redirect.googleusercontent.com/r/gate"],
            )
            params = AuthorizationParams(
                state="st-gate",
                scopes=[SCOPE],
                code_challenge="challenge",
                redirect_uri="https://oauth-redirect.googleusercontent.com/r/gate",
                redirect_uri_provided_explicitly=True,
                resource=origin + "/mcp",
            )
            owner_url = asyncio.run(auth.authorize(client, params))

            # 1) Local-only mode -> rejected
            gc_config.save_config(state, {"remote_enabled": False, "proxy_mode": "none", "remote_auth": "secret-url"})
            r_local = api.approve_link(owner_url)
            self.assertFalse(r_local["ok"])
            self.assertEqual(r_local["code"], "oauth_disabled")
            self.assertEqual(count_pending_links(state), 1)

            # 2) Remote secret-url mode -> rejected
            gc_config.save_config(
                state,
                {"remote_enabled": True, "proxy_mode": "self_hosted", "origin": origin, "remote_auth": "secret-url"},
            )
            write_json(
                state / "runtime.json",
                {
                    "port": 47645,
                    "origin": origin,
                    "nonce": "n-sec",
                    "remoteEnabled": True,
                    "authMode": "secret-url",
                    "mcpPath": f"/mcp/{ensure_secret_url_token(state)}",
                },
            )
            r_sec = api.approve_link(owner_url)
            self.assertFalse(r_sec["ok"])
            self.assertEqual(r_sec["code"], "oauth_disabled")
            self.assertEqual(api.get_desktop_info()["pendingLinks"], 0)
            self.assertEqual(count_pending_links(state), 1)

            # 3) Remote OAuth mode -> allowed & approves pending link
            gc_config.save_config(
                state,
                {"remote_enabled": True, "proxy_mode": "self_hosted", "origin": origin, "remote_auth": "oauth"},
            )
            write_json(
                state / "runtime.json",
                {
                    "port": 47645,
                    "origin": origin,
                    "nonce": "n-oa",
                    "remoteEnabled": True,
                    "authMode": "oauth",
                    "mcpPath": "/mcp",
                },
            )
            info_oa = api.get_desktop_info()
            self.assertTrue(info_oa["remoteChannel"]["oauthPairingAllowed"])
            self.assertEqual(info_oa["pendingLinks"], 1)
            r_oa = api.approve_link(owner_url)
            self.assertTrue(r_oa["ok"], r_oa)
            self.assertEqual(count_pending_links(state), 0)

    def test_permission_presets_bridge_offline_and_online(self):
        from gemini_connect.owner_auth import REMOTE_SECRET_CONNECTION_ID

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            proj = root / "demo"
            proj.mkdir()
            projects_map = {"demo": {"root": str(proj), "instructions": [], "tasks": {"build": {"argv": ["make"]}}}}
            write_json(state / "projects.json", {"default": "demo", "projects": projects_map})
            launchctl, _, _ = self._make_fake_launchctl()
            api = DesktopBridgeApi(
                state,
                cli_settings_path=root / "settings.json",
                autostart_platform="darwin",
                autostart_launch_agents_dir=root / "LaunchAgents",
                autostart_runner=launchctl,
                tunnel_adapter=_FakeTunnelAdapter(),
                probe_adapter=_FakeProbeAdapter(),
            )

            presets = api.get_permission_presets()
            self.assertTrue(presets["ok"])
            self.assertEqual([p["id"] for p in presets["presets"]], ["readonly", "standard", "full_trust"])

            # 1) Offline preset save directly writes to control.sqlite3
            with patch("gemini_connect.native_host.health", return_value=(None, {})):
                off = api.apply_permission_preset("demo", "standard", connection_id=REMOTE_SECRET_CONNECTION_ID)
            self.assertTrue(off["ok"], off)
            self.assertEqual(off["preset"], "standard")
            self.assertEqual(off["revision"], 1)
            self.assertEqual(off["policy"]["read"], "allow")
            self.assertEqual(off["policy"]["write"], "ask")
            self.assertEqual(off["policy"]["tasks"], {"build": "ask"})

            # 2) Online preset save routes via native_host.dispatch("policy.applyPreset")
            origin = "https://preset-bridge.example.com"
            store = Store(state / "control.sqlite3", note_instance=origin)
            store.register_catalog(
                origin,
                {"default": "demo", "projects": projects_map, "plugins": [], "capabilities": {"command": True}},
                {REMOTE_SECRET_CONNECTION_ID: "Remote"},
            )
            store.sync_links(origin, {REMOTE_SECRET_CONNECTION_ID: "Remote"})
            with patch("gemini_connect.native_host.health", return_value=(origin, {})):
                on = api.apply_permission_preset("demo", "full_trust", connection_id=REMOTE_SECRET_CONNECTION_ID)
                self.assertTrue(on["ok"], on)
                self.assertEqual(on["preset"], "full_trust")
                self.assertEqual(on["revision"], 2)
                dash = api.dispatch({"v": 1, "op": "dashboard.get"})["data"]
                self.assertEqual(dash["policies"][0]["preset"], "full_trust")

                bad = api.apply_permission_preset("demo", "not-a-preset", connection_id=REMOTE_SECRET_CONNECTION_ID)
                self.assertFalse(bad["ok"])

            # 3) Issue #14: health probe failure must keep enforcement="active" and saved policies when control.sqlite3 exists
            with patch("gemini_connect.native_host.health", return_value=(None, {})):
                degraded = api.dispatch({"v": 1, "op": "dashboard.get"})["data"]
                self.assertEqual(degraded["service"]["state"], "offline")
                self.assertEqual(degraded["enforcement"], "active")
                self.assertEqual(len(degraded["connections"]), 1)
                self.assertEqual(len(degraded["policies"]), 1)
                self.assertEqual(degraded["policies"][0]["policy"]["read"], "allow")
                offline_preset = api.dispatch(
                    {
                        "v": 1,
                        "op": "policy.applyPreset",
                        "projectId": "demo",
                        "connectionId": REMOTE_SECRET_CONNECTION_ID,
                        "preset": "readonly",
                        "revision": 2,
                    }
                )
                self.assertFalse(offline_preset["ok"])
                self.assertEqual(offline_preset["error"]["code"], "unavailable")

    def test_set_default_project_offline_fallback_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            alpha, beta = root / "alpha", root / "beta"
            alpha.mkdir()
            beta.mkdir()
            projects_map = {
                "alpha": {"root": str(alpha), "tasks": {}, "instructions": []},
                "beta": {"root": str(beta), "tasks": {}, "instructions": []},
            }
            (state / "projects.json").write_text(
                json.dumps({"default": "alpha", "projects": projects_map}),
                encoding="utf-8",
            )
            origin = "https://desktop-default.example.com"
            store = Store(state / "control.sqlite3", note_instance=origin)
            store.register_catalog(
                origin,
                {"default": "alpha", "projects": projects_map, "plugins": [], "capabilities": {"command": True}},
                {secret_connection_id(): "Remote"},
            )
            api = DesktopBridgeApi(state, controller=ServiceController(state))

            with patch("gemini_connect.native_host.health", return_value=(None, {})):
                res = api.set_default_project("beta")
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["defaultProjectId"], "beta")
                self.assertTrue(res["isDefault"])

                saved = json.loads((state / "projects.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["default"], "beta")
                with store.tx() as db:
                    row = db.execute("SELECT data FROM catalogs WHERE instance=?", (origin,)).fetchone()
                self.assertEqual(json.loads(row["data"])["default"], "beta")

                # Service startup after offline switch resolves default to beta.
                restarted = Projects(state / "projects.json", root, state)
                selected_name, _, selected_checkout = restarted.select()
                self.assertEqual(selected_name, "beta")
                self.assertEqual(selected_checkout, beta.resolve())

                missing = api.set_default_project("missing")
                self.assertFalse(missing["ok"])
                self.assertEqual(missing["code"], "not_found")
                self.assertIsInstance(missing["error"], str)
                saved_after = json.loads((state / "projects.json").read_text(encoding="utf-8"))
                self.assertEqual(saved_after["default"], "beta")


if __name__ == "__main__":
    unittest.main()
