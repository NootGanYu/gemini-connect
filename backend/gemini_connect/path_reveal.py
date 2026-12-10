"""Validate a local path in the service and reveal it from the desktop native host."""
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys

from .i18n import t


class RevealError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def resolve_target(value, project_id, projects, *, account_access=False, directory=None):
    if (not isinstance(value, str) or not value.strip() or len(value) > 4096
            or any(ord(char) < 32 for char in value) or value.startswith(("//", "\\"))):
        raise RevealError("invalid_path", t("reveal.invalid_path", directory=directory))
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value):
        if os.name != "nt" or not re.match(r"^[A-Za-z]:[\\/]", value):
            raise RevealError("invalid_path", t("reveal.local_only", directory=directory))
    if os.name != "nt" and PureWindowsPath(value).drive:
        raise RevealError("invalid_path", t("reveal.os_mismatch", directory=directory))
    registry = projects.config
    entries = registry["projects"]
    if project_id is not None and (not isinstance(project_id, str) or project_id not in entries):
        raise RevealError("invalid_path", t("reveal.invalid_workspace", directory=directory))
    def _resolve_in_root(raw_path, root_path):
        candidate_path = root_path / raw_path if root_path is not None else raw_path
        try:
            resolved = projects.guard(str(candidate_path))
        except (ValueError, OSError, RuntimeError) as exc:
            raise RevealError("invalid_path", t("reveal.protected_path", directory=directory)) from exc
        if any(resolved.is_relative_to(p) for p in private):
            raise RevealError("invalid_path", t("reveal.credentials", directory=directory))
        if not account_access:
            roots = [root_path.resolve()] if root_path is not None else [Path(entry["root"]).resolve() for entry in entries.values()]
            if not any(resolved.is_relative_to(root) for root in roots):
                raise RevealError("outside_workspace", t("reveal.outside_workspace", directory=directory))
        try:
            st_mode = resolved.stat().st_mode
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise RevealError("not_found", t("reveal.not_found", directory=directory)) from exc
        except OSError as exc:
            raise RevealError("invalid_path", t("reveal.inaccessible", directory=directory)) from exc
        if stat.S_ISREG(st_mode):
            kind = "file"
        elif stat.S_ISDIR(st_mode):
            kind = "directory"
        else:
            raise RevealError("invalid_path", t("reveal.regular_only", directory=directory))
        return {"path": str(resolved), "kind": kind}

    home = Path.home().resolve()
    private = tuple(
        p.resolve()
        for p in (
            home / ".config", home / ".ssh", home / ".gnupg", home / ".aws",
            home / ".kube", home / ".mozilla", home / ".codex/auth.json",
            home / ".local/state/gemini-connect", home / "snap/firefox/common/.mozilla",
            home / "Library/Application Support/Gemini Connect",
            home / "Library/Application Support/Gemini Bridge",
        )
    )
    path = Path(value)
    if path.is_absolute():
        return _resolve_in_root(path, None)

    primary_id = project_id or registry["default"]
    entry = entries.get(primary_id)
    if not entry:
        raise RevealError("outside_workspace", t("reveal.select_workspace", directory=directory))
    try:
        return _resolve_in_root(path, Path(entry["root"]))
    except RevealError as primary_err:
        if primary_err.code != "not_found" or len(entries) <= 1:
            raise
        # 若当前选中的工作区里不存在该相对路径，顺手检查其他已登记工作区：仅唯一命中时自动定位
        matches = []
        for other_id, other_entry in entries.items():
            if other_id == primary_id:
                continue
            try:
                matches.append(_resolve_in_root(path, Path(other_entry["root"])))
            except RevealError:
                continue
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise RevealError("not_found", t("reveal.ambiguous_path", directory=directory)) from primary_err
        raise


def _macos_open_bin():
    opener = shutil.which("open")
    if opener:
        return opener
    default = Path("/usr/bin/open")
    return str(default) if default.is_file() else None


def desktop_available():
    if sys.platform == "win32":
        return (Path(os.environ["SystemRoot"]) / "explorer.exe").is_file()
    if sys.platform == "darwin":
        return bool(_macos_open_bin())
    return (sys.platform.startswith("linux") and bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))
            and bool(shutil.which("gdbus") or shutil.which("xdg-open")))


def reveal_windows(path, kind, *, directory=None):
    # Keep paths as Unicode Shell objects/strings. Explorer's command-line
    # parser also splits on commas in otherwise unquoted filenames.
    import pythoncom
    import pywintypes
    from win32com.client import Dispatch
    from win32com.shell import shell

    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        try:
            if kind == "file":
                item, _ = shell.SHILCreateFromPath(str(path), 0)
                # A full item ID with an empty selection opens its parent and selects it.
                shell.SHOpenFolderAndSelectItems(item, ())
            else:
                Dispatch("Shell.Application").Explore(str(path))
        finally:
            pythoncom.CoUninitialize()
    except (pywintypes.com_error, pywintypes.error, OSError) as exc:
        raise RevealError("unavailable", t("reveal.windows_explorer", directory=directory)) from exc


def show_target(data, *, directory=None):
    if not desktop_available():
        raise RevealError("unavailable", t("reveal.no_manager", directory=directory))
    path = Path(data["path"])
    kind = data["kind"]
    # Recheck the canonical path and kind after crossing the service boundary.
    try:
        mode = path.lstat().st_mode
        if path.resolve(strict=True) != path or not (stat.S_ISREG(mode) if kind == "file" else stat.S_ISDIR(mode)):
            raise RevealError("invalid_path", t("reveal.path_changed", directory=directory))
    except FileNotFoundError as exc:
        raise RevealError("not_found", t("reveal.file_moved", directory=directory)) from exc
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if sys.platform == "win32":
        reveal_windows(path, kind, directory=directory)
    elif sys.platform == "darwin":
        opener = _macos_open_bin()
        if not opener:
            raise RevealError("unavailable", t("reveal.no_manager", directory=directory))
        try:
            subprocess.Popen([opener, "-R", str(path)], start_new_session=True, **quiet)
        except OSError as exc:
            raise RevealError("unavailable", t("reveal.manager_no_response", directory=directory)) from exc
    else:
        delivered = False
        if bus := shutil.which("gdbus"):
            method = "ShowItems" if kind == "file" else "ShowFolders"
            try:
                # Wait only for D-Bus dispatch acknowledgement, never for the window to close.
                reply = subprocess.run([bus, "call", "--session", "--timeout", "1", "--dest",
                    "org.freedesktop.FileManager1", "--object-path", "/org/freedesktop/FileManager1",
                    "--method", "org.freedesktop.FileManager1." + method, "['" + path.as_uri() + "']", ""],
                    timeout=1.5, **quiet)
                delivered = reply.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                pass
        if not delivered:
            opener = shutil.which("xdg-open")
            if not opener:
                raise RevealError("unavailable", t("reveal.manager_no_response", directory=directory))
            folder = path.parent if kind == "file" else path
            subprocess.Popen([opener, str(folder) + "/."], start_new_session=True, **quiet)
    return dict(data, revealed=True)
