"""Owner-only reveal protocol, containment, and desktop dispatch."""
import asyncio
import io
import json
import os
from pathlib import Path, PureWindowsPath
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from gemini_connect import native_host, path_reveal
from gemini_connect.control_store import Store
from gemini_connect.file_cards import FileCards
from gemini_connect.project_registry import Projects
from gemini_connect.settings import write_json
from gemini_connect.workspace_admin import WorkspaceAdmin


class RevealTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workspace = self.root / "demo"
        self.workspace.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.file = self.workspace / "图 1,2.sh"
        self.file.write_text("content")
        self.outside = self.root / "outside.txt"
        self.outside.touch()
        config = {"projects":{"demo":{"root":str(self.workspace),"tasks":{},"instructions":[]}}, "default":"demo"}
        registry = self.state / "projects.json"
        write_json(registry, config)
        projects = Projects(registry, self.root, self.state)
        store = Store(self.state / "control.sqlite3")
        store.register_catalog("fixture", config, {})
        self.cards = FileCards(store, "fixture")
        self.admin = WorkspaceAdmin(projects, store, "fixture", registry, write_json, file_cards=self.cards)
        await self.enterAsyncContext(self.admin.listen())

    async def frame(self, op, **kwargs):
        msg = json.dumps(dict(v=1, op=op, **kwargs)).encode()
        out = io.BytesIO()
        with patch.object(native_host, "health", return_value=("fixture", {})), patch.object(
                native_host, "state_dir", return_value=self.state):
            await asyncio.to_thread(native_host.serve_frames, io.BytesIO(struct.pack("=I",len(msg))+msg), out)
        packet = out.getvalue()
        self.assertEqual(struct.unpack("=I",packet[:4])[0], len(packet)-4)
        return json.loads(packet[4:])

    async def test_native_frames(self):
        with patch.object(native_host, "desktop_available", return_value=True), patch.object(
                native_host, "show_target", side_effect=lambda d, **_: dict(d, revealed=True)) as show:
            self.assertTrue((await self.frame("dashboard.get"))["data"]["capabilities"]["pathReveal"])
            for value, params, kind, target in [
                (self.file.name, {}, "file", self.file), (str(self.file), {}, "file", self.file),
                (".", {"projectId":"demo"}, "directory", self.workspace),
            ]:
                result = await self.frame("path.reveal", path=value, **params)
                self.assertEqual(result["data"], {"path":str(target), "kind":kind, "revealed":True})
            show.reset_mock()
            for value, code in [("", "invalid_path"), ("a\x00b", "invalid_path"), ("http://x", "invalid_path"),
                                ("file:///etc", "invalid_path"), ("missing", "not_found"),
                                (str(self.outside), "outside_workspace"), (str(self.state), "invalid_path")]:
                self.assertEqual((await self.frame("path.reveal", path=value))["error"]["code"], code)
            if os.name != "nt":
                (self.workspace / "link").symlink_to(self.outside)
                os.mkfifo(self.workspace / "pipe")
                for value, code in [("link","outside_workspace"), ("pipe","invalid_path")]:
                    self.assertEqual((await self.frame("path.reveal", path=value))["error"]["code"], code)
            show.assert_not_called()
            self.admin.account_access = lambda: True
            self.assertTrue((await self.frame("path.reveal",path=str(self.outside)))["ok"])
            self.assertEqual((await self.frame("path.reveal",path=str(self.state)))["error"]["code"], "invalid_path")

    async def test_file_cards_are_instance_scoped_and_enforce_reveal_safety(self):
        sibling = self.workspace / "wrong.txt"
        sibling.touch()
        output = {"results": [{"ok": True, "path": str(self.file)}, {"ok": False, "path": str(sibling)}]}
        self.cards.publish("read_project_files", output)
        (card,) = output["file_cards"]
        self.assertEqual(card["path"], str(self.file))
        opening, version, payload, closing = output["file_card_reply"]["block"].splitlines()
        self.assertEqual((opening, version, closing), ("```text", "GC_FILES_V1", "```"))
        self.assertEqual(json.loads(payload), {"files": [{"label": self.file.name, "fileRef": card["fileRef"]}]})

        # Cross-instance fileRef must be rejected.
        other_cards = FileCards(self.cards.store, "other-instance")
        other_output = {"path": str(sibling)}
        other_cards.publish("read_file", other_output)
        (other_card,) = other_output["file_cards"]
        self.assertIsNone(self.cards.path_for(other_card["fileRef"]))
        self.assertIsNone(other_cards.path_for(card["fileRef"]))

        async def frame(op, ref=card["fileRef"], **extra):
            return await self.frame(op, fileRef=ref, **extra)

        with patch.object(native_host, "desktop_available", return_value=True), patch.object(
                native_host, "show_target", side_effect=lambda target, **_: dict(target, revealed=True)) as show:
            self.assertTrue((await self.frame("dashboard.get"))["data"]["capabilities"]["fileCards"])
            # Works without chatPath, and tolerates legacy callers that still include chatPath.
            self.assertEqual((await frame("fileCards.resolve"))["data"], {"path": str(self.file), "kind": "file"})
            self.assertEqual((await frame("fileCards.resolve", chatPath="/app/legacy"))["data"],
                             {"path": str(self.file), "kind": "file"})
            for ref in (other_card["fileRef"], "gbf_" + "0" * 32, str(sibling)):
                self.assertEqual((await frame("fileCards.resolve", ref))["error"]["code"], "not_found")
            # Outside-workspace target published to store is still blocked by resolve_reveal containment.
            outside_output = {"path": str(self.outside)}
            self.cards.publish("read_file", outside_output)
            self.assertEqual((await frame("fileCards.resolve", outside_output["file_cards"][0]["fileRef"]))["error"]["code"],
                             "outside_workspace")
            show.assert_not_called()
            self.assertTrue((await frame("fileCards.reveal"))["data"]["revealed"])
            show.assert_called_once()
            self.file.unlink()
            if os.name != "nt":
                self.file.symlink_to(sibling)
                self.assertEqual((await frame("fileCards.reveal"))["error"]["code"], "invalid_path")
                self.file.unlink()
            self.assertEqual((await frame("fileCards.reveal"))["error"]["code"], "not_found")
            show.assert_called_once()

    async def test_native_workspace_and_reveal_errors_follow_language_changes(self):
        cases = [
            ("unknown", {}, "unsupported", "Unknown native operation.", "未知的本机操作。"),
            ("projects.remove", {"projectId": "missing"}, "not_found",
             "Workspace “missing” does not exist or was removed.", "工作区「missing」不存在或已被移除。"),
            ("path.reveal", {"path": "missing"}, "not_found",
             "The file or directory was not found on this computer.", "本机找不到该文件或目录。"),
            ("path.reveal", {"path": self.file.name}, "unavailable",
             "No file manager is available on the local desktop.", "当前本机桌面没有可用的文件管理器。"),
        ]
        with patch.object(path_reveal, "desktop_available", return_value=False):
            for language in ("en", "zh-CN"):
                self.assertTrue((await self.frame("prefs.setLanguage", lang=language))["ok"])
                for op, fields, code, english, chinese in cases:
                    with self.subTest(language=language, op=op, fields=fields):
                        response = await self.frame(op, **fields)
                        self.assertEqual(response, {
                            "v": 1, "ok": False,
                            "error": {"code": code, "message": english if language == "en" else chinese},
                        })

    async def test_relative_path_falls_back_to_unique_other_workspace(self):
        other = self.root / "bridge"
        other.mkdir()
        unique_file = other / "only_in_bridge.js"
        unique_file.write_text("ok")
        shared_a = self.workspace / "README.md"
        shared_b = other / "README.md"
        shared_a.write_text("demo")
        shared_b.write_text("bridge")
        third = self.root / "third"
        third.mkdir()
        (other / "dup.txt").write_text("1")
        (third / "dup.txt").write_text("2")

        self.admin.add(str(other), "bridge")
        self.admin.add(str(third), "third")

        with patch.object(native_host, "desktop_available", return_value=True), patch.object(
                native_host, "show_target", side_effect=lambda d, **_: dict(d, revealed=True)):
            # 当前选中 demo，但相对路径仅在 bridge 中唯一存在 -> 自动定位
            res = await self.frame("path.reveal", path="only_in_bridge.js", projectId="demo")
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["data"]["path"], str(unique_file))
            # 当前选中 demo 且 demo 自身存在 README.md -> 优先命中当前工作区
            res_primary = await self.frame("path.reveal", path="README.md", projectId="demo")
            self.assertEqual(res_primary["data"]["path"], str(shared_a))
            # demo 不存在 dup.txt，但 bridge 和 third 同时存在 -> 不瞎猜，报 not_found
            res_amb = await self.frame("path.reveal", path="dup.txt", projectId="demo")
            self.assertFalse(res_amb["ok"])
            self.assertEqual(res_amb["error"]["code"], "not_found")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux desktop launcher")
    async def test_linux_fallback_opens_parent_only(self):
        with patch.dict(os.environ, DISPLAY=":fixture"), patch.object(path_reveal.shutil, "which",
                side_effect=lambda n: "/usr/bin/"+n), patch.object(path_reveal.subprocess, "run") as bus, patch.object(
                path_reveal.subprocess,"Popen") as launch:
            bus.return_value.returncode = 0
            self.assertTrue(path_reveal.show_target({"path":str(self.file),"kind":"file"})["revealed"])
            args = bus.call_args.args[0]
            self.assertIn("org.freedesktop.FileManager1.ShowItems",args)
            self.assertIn(self.file.as_uri(),args[-2])
            launch.assert_not_called()
            bus.return_value.returncode = 1
            path_reveal.show_target({"path":str(self.file),"kind":"file"})
            self.assertEqual(launch.call_args.args[0], ["/usr/bin/xdg-open", str(self.workspace)+"/."])
            path_reveal.show_target({"path":str(self.workspace),"kind":"directory"})
            self.assertIn("org.freedesktop.FileManager1.ShowFolders",bus.call_args.args[0])

    def test_windows_shell_handles_comma_paths_and_errors(self):
        class ComError(Exception):
            pass

        com = Mock()
        shell = Mock()
        dispatch = Mock()
        modules = {
            "pythoncom": com,
            "pywintypes": Mock(com_error=ComError, error=OSError),
            "win32com.client": Mock(Dispatch=dispatch),
            "win32com.shell": Mock(shell=shell),
        }
        with patch.dict(sys.modules, modules):
            for value in (r"D:\项目\只有,逗号.txt", r"D:\项目\成片 中文,第 3 版.txt"):
                target = PureWindowsPath(value)
                item = object()
                shell.SHILCreateFromPath.return_value = (item, 0)
                path_reveal.reveal_windows(target, "file")
                shell.SHILCreateFromPath.assert_called_with(value, 0)
                shell.SHOpenFolderAndSelectItems.assert_called_with(item, ())
            dispatch.assert_not_called()

            folder = r"D:\项目\目录,无空格"
            path_reveal.reveal_windows(PureWindowsPath(folder), "directory")
            dispatch.assert_called_once_with("Shell.Application")
            dispatch.return_value.Explore.assert_called_once_with(folder)

            shell.SHOpenFolderAndSelectItems.side_effect = ComError()
            with self.assertRaises(path_reveal.RevealError) as failure:
                path_reveal.reveal_windows(target, "file")
            self.assertEqual(failure.exception.code, "unavailable")
            self.assertEqual(com.CoInitializeEx.call_count, 4)
            self.assertEqual(com.CoUninitialize.call_count, 4)

    def test_macos_desktop_available_and_finder_reveal(self):
        with patch.object(path_reveal.sys, "platform", "darwin"):
            with patch.object(path_reveal.shutil, "which", return_value="/usr/bin/open"):
                self.assertTrue(path_reveal.desktop_available())
            with patch.object(path_reveal.shutil, "which", return_value=None), patch.object(
                path_reveal.Path, "is_file", return_value=False
            ):
                self.assertFalse(path_reveal.desktop_available())
            with patch.object(path_reveal.shutil, "which", return_value="/usr/bin/open"), patch.object(
                path_reveal.subprocess, "Popen"
            ) as launch:
                res_file = path_reveal.show_target({"path": str(self.file), "kind": "file"})
                self.assertEqual(res_file, {"path": str(self.file), "kind": "file", "revealed": True})
                self.assertEqual(launch.call_args.args[0], ["/usr/bin/open", "-R", str(self.file)])
                self.assertTrue(launch.call_args.kwargs.get("start_new_session"))

                res_dir = path_reveal.show_target({"path": str(self.workspace), "kind": "directory"})
                self.assertEqual(res_dir, {"path": str(self.workspace), "kind": "directory", "revealed": True})
                self.assertEqual(launch.call_args.args[0], ["/usr/bin/open", "-R", str(self.workspace)])

    async def test_resolve_target_normalizes_symlinked_workspace_root(self):
        if os.name == "nt":
            self.skipTest("POSIX symlink test")
        alias = self.root / "alias-demo"
        alias.symlink_to(self.workspace)
        registry = self.state / "projects.json"
        config = {
            "projects": {"demo": {"root": str(alias), "tasks": {}, "instructions": []}},
            "default": "demo",
        }
        write_json(registry, config)
        projects = Projects(registry, alias, self.state)
        resolved = path_reveal.resolve_target(self.file.name, "demo", projects, directory=self.state)
        self.assertEqual(resolved, {"path": str(self.file), "kind": "file"})
