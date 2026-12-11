"""Cross-platform background autostart abstraction with macOS launchd support."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile
from typing import Any

from .settings import port_number, state_dir

DEFAULT_LAUNCHD_LABEL = "com.geminiconnect.daemon"
LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,127}$")
DEFAULT_MACOS_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _validate_label(label: str) -> str:
    if not isinstance(label, str) or not LABEL_PATTERN.fullmatch(label):
        raise ValueError(
            "LaunchAgent label must be 2-128 ASCII letters, digits, dots, hyphens, or underscores."
        )
    return label


def _validate_arg(value: str, *, field: str) -> str:
    if not value or "\0" in value or "\n" in value or "\r" in value:
        raise ValueError(f"{field} must be a non-empty string without newlines or NUL bytes.")
    return value


def _default_runner(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )


def _resolve_state_dir(directory: Path | str | None) -> Path:
    base = state_dir() if directory is None else Path(directory).expanduser()
    try:
        return base.resolve()
    except OSError:
        return base


def _resolve_launch_agents_dir(
    launch_agents_dir: Path | str | None = None,
    *,
    home: Path | str | None = None,
) -> Path:
    if launch_agents_dir is not None:
        return Path(launch_agents_dir).expanduser()
    base_home = Path.home() if home is None else Path(home).expanduser()
    return base_home / "Library" / "LaunchAgents"


def resolve_daemon_command(
    directory: Path | str | None = None,
    *,
    executable: Path | str | Sequence[str] | None = None,
    port: int | None = None,
) -> list[str]:
    """Resolve the argv used by the background service to launch `gemini-connect serve`."""
    state = _resolve_state_dir(directory)
    base_cmd: list[str]
    if executable is not None:
        if isinstance(executable, (str, Path)):
            base_cmd = [_validate_arg(str(Path(executable).expanduser()), field="executable")]
        else:
            items = [_validate_arg(str(item), field="executable") for item in executable]
            if not items:
                raise ValueError("executable must not be empty.")
            base_cmd = items
    else:
        # Prefer the gemini-connect console script next to sys.executable (without resolving
        # the venv python symlink), then the standard install venv, then PATH, else python -m.
        candidates = [
            Path(sys.executable).parent / "gemini-connect",
            state / "install" / "venv" / "bin" / "gemini-connect",
        ]
        found: str | None = None
        for candidate in candidates:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                found = str(candidate)
                break
        if found is None:
            found = shutil.which("gemini-connect")
        if found is not None:
            base_cmd = [_validate_arg(found, field="executable")]
        else:
            base_cmd = [_validate_arg(sys.executable, field="executable"), "-m", "gemini_connect.cli"]

    argv = [*base_cmd, "serve"]
    if port is not None:
        argv.extend(["--port", str(port_number(port))])
    return argv


def resolve_windows_autostart_command(
    directory: Path | str | None = None,
    *,
    executable: Path | str | Sequence[str] | None = None,
    port: int | None = None,
) -> list[str]:
    """Resolve the argv Windows runs at login: the desktop companion minimized to the tray.

    `app --start-hidden` 会启动本地守护服务、托盘图标与窗口，等价于用户双击桌面快捷方式；
    优先使用 `pythonw.exe`，因此登录时不会出现控制台窗口。
    """
    state = _resolve_state_dir(directory)
    base_cmd: list[str]
    if executable is not None:
        if isinstance(executable, (str, Path)):
            base_cmd = [_validate_arg(str(Path(executable).expanduser()), field="executable")]
        else:
            items = [_validate_arg(str(item), field="executable") for item in executable]
            if not items:
                raise ValueError("executable must not be empty.")
            base_cmd = items
    else:
        python = Path(sys.executable)
        windowed = python.with_name("pythonw.exe")
        candidates = [
            windowed if windowed.is_file() else python,
            state / "install" / "venv" / "Scripts" / "pythonw.exe",
            state / "install" / "venv" / "Scripts" / "gemini-connect.exe",
        ]
        found = next((c for c in candidates if c.is_file()), None)
        if found is not None and found.suffix.casefold() == ".exe" and found.stem.casefold() == "gemini-connect":
            base_cmd = [_validate_arg(str(found), field="executable")]
        else:
            interpreter = found if found is not None else python
            base_cmd = [_validate_arg(str(interpreter), field="executable"), "-m", "gemini_connect.cli"]

    argv = [*base_cmd, "app", "--start-hidden"]
    if port is not None:
        argv.extend(["--port", str(port_number(port))])
    return argv


def build_launchd_plist(
    directory: Path | str | None = None,
    *,
    label: str = DEFAULT_LAUNCHD_LABEL,
    executable: Path | str | Sequence[str] | None = None,
    port: int | None = None,
) -> dict[str, Any]:
    """Construct the macOS LaunchAgent plist dictionary for the local daemon."""
    valid_label = _validate_label(label)
    state = _resolve_state_dir(directory)
    logs_dir = state / "logs"
    program_arguments = resolve_daemon_command(state, executable=executable, port=port)
    return {
        "Label": valid_label,
        "ProgramArguments": program_arguments,
        "EnvironmentVariables": {
            "GEMINI_CONNECT_STATE_DIR": str(state),
            "PATH": DEFAULT_MACOS_PATH,
            "PYTHONUNBUFFERED": "1",
        },
        "WorkingDirectory": str(state),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "StandardOutPath": str(logs_dir / "daemon.stdout.log"),
        "StandardErrorPath": str(logs_dir / "daemon.stderr.log"),
        "ProcessType": "Background",
    }


def _write_plist_atomic(path: Path, payload: dict[str, Any]) -> None:
    if path.is_dir():
        raise ValueError(f"LaunchAgent plist path is a directory: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True)
    with NamedTemporaryFile(mode="wb", dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            if os.name != "nt":
                os.fchmod(out.fileno(), 0o644)
            out.write(raw)
            out.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _format_cmd_error(result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout or "").strip()
    if detail:
        return f"exit code {result.returncode}: {detail}"
    return f"exit code {result.returncode}"


class AutostartBackend(ABC):
    """Cross-platform interface for managing local daemon background autostart."""

    platform_name: str
    backend_name: str
    supported: bool

    @abstractmethod
    def install(self) -> dict[str, Any]:
        """Install and enable background autostart."""

    @abstractmethod
    def status(self) -> dict[str, Any]:
        """Return current background autostart installation and runtime status."""

    @abstractmethod
    def uninstall(self) -> dict[str, Any]:
        """Disable and remove background autostart."""


class MacOSLaunchdBackend(AutostartBackend):
    """macOS per-user LaunchAgent backend (`~/Library/LaunchAgents/<label>.plist`)."""

    platform_name = "darwin"
    backend_name = "launchd"
    supported = True

    def __init__(
        self,
        directory: Path | str | None = None,
        *,
        label: str = DEFAULT_LAUNCHD_LABEL,
        launch_agents_dir: Path | str | None = None,
        home: Path | str | None = None,
        executable: Path | str | Sequence[str] | None = None,
        port: int | None = None,
        runner: CommandRunner | None = None,
        uid: int | None = None,
    ) -> None:
        self.state_dir = _resolve_state_dir(directory)
        self.label = _validate_label(label)
        self.launch_agents_dir = _resolve_launch_agents_dir(launch_agents_dir, home=home)
        self.plist_path = self.launch_agents_dir / f"{self.label}.plist"
        self.executable = executable
        self.port = port
        self.runner: CommandRunner = _default_runner if runner is None else runner
        if uid is None:
            self.uid = os.getuid() if hasattr(os, "getuid") else 0
        else:
            self.uid = int(uid)

    @property
    def domain_target(self) -> str:
        return f"gui/{self.uid}"

    @property
    def service_target(self) -> str:
        return f"gui/{self.uid}/{self.label}"

    def _run_launchctl(self, *args: str) -> subprocess.CompletedProcess[str]:
        return self.runner(["launchctl", *args])

    def _is_loaded(self) -> bool:
        try:
            res = self._run_launchctl("print", self.service_target)
        except (OSError, subprocess.SubprocessError):
            return False
        return res.returncode == 0

    def _expected_plist(self) -> dict[str, Any]:
        return build_launchd_plist(
            self.state_dir,
            label=self.label,
            executable=self.executable,
            port=self.port,
        )

    def status(self) -> dict[str, Any]:
        expected = self._expected_plist()
        installed = self.plist_path.is_file()
        loaded = self._is_loaded()
        configured_args: list[str] | None = None
        configured_state: str | None = None
        in_sync = False
        corrupted = False
        corrupt_detail = ""

        if installed:
            try:
                stored = plistlib.loads(self.plist_path.read_bytes())
                if not isinstance(stored, dict):
                    raise ValueError("plist root is not a dictionary")
                raw_args = stored.get("ProgramArguments")
                if isinstance(raw_args, list) and all(isinstance(x, str) for x in raw_args):
                    configured_args = raw_args
                env_vars = stored.get("EnvironmentVariables")
                if isinstance(env_vars, dict) and isinstance(env_vars.get("GEMINI_CONNECT_STATE_DIR"), str):
                    configured_state = env_vars["GEMINI_CONNECT_STATE_DIR"]
                in_sync = (
                    stored.get("Label") == expected["Label"]
                    and configured_args == expected["ProgramArguments"]
                    and configured_state == expected["EnvironmentVariables"]["GEMINI_CONNECT_STATE_DIR"]
                )
            except (OSError, ValueError, plistlib.InvalidFileException) as exc:
                corrupted = True
                corrupt_detail = str(exc)

        if not installed:
            state_code = "not_installed"
            message = f"LaunchAgent is not installed ({self.plist_path})."
        elif corrupted:
            state_code = "corrupted"
            message = f"LaunchAgent plist is corrupted ({self.plist_path}): {corrupt_detail}"
        elif not in_sync:
            state_code = "out_of_sync"
            message = "LaunchAgent plist does not match the current gemini-connect entrypoint or state directory."
        elif loaded:
            state_code = "active"
            message = f"LaunchAgent {self.label} is installed and loaded."
        else:
            state_code = "installed_not_loaded"
            message = f"LaunchAgent {self.label} plist is installed, but the service is not currently loaded."

        return {
            "platform": self.platform_name,
            "supported": True,
            "backend": self.backend_name,
            "label": self.label,
            "installed": installed,
            "loaded": loaded,
            "in_sync": in_sync,
            "plist_path": str(self.plist_path),
            "program_arguments": expected["ProgramArguments"],
            "configured_arguments": configured_args,
            "state_dir": str(self.state_dir),
            "configured_state_dir": configured_state,
            "stdout_log": expected["StandardOutPath"],
            "stderr_log": expected["StandardErrorPath"],
            "status": state_code,
            "message": message,
            "docs_hint": None,
        }

    def install(self) -> dict[str, Any]:
        expected = self._expected_plist()
        (self.state_dir / "logs").mkdir(mode=0o700, parents=True, exist_ok=True)
        _write_plist_atomic(self.plist_path, expected)

        # Best-effort bootout of any existing service definition before bootstrapping.
        try:
            self._run_launchctl("bootout", self.service_target)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"launchctl is unavailable: {exc}") from exc

        try:
            boot = self._run_launchctl("bootstrap", self.domain_target, str(self.plist_path))
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"launchctl bootstrap failed: {exc}") from exc
        if boot.returncode != 0:
            raise ValueError(f"launchctl bootstrap failed ({_format_cmd_error(boot)}).")

        loaded = self._is_loaded()
        return {
            "action": "installed",
            "platform": self.platform_name,
            "supported": True,
            "backend": self.backend_name,
            "label": self.label,
            "installed": True,
            "loaded": loaded,
            "in_sync": True,
            "plist_path": str(self.plist_path),
            "program_arguments": expected["ProgramArguments"],
            "configured_arguments": expected["ProgramArguments"],
            "state_dir": str(self.state_dir),
            "configured_state_dir": str(self.state_dir),
            "stdout_log": expected["StandardOutPath"],
            "stderr_log": expected["StandardErrorPath"],
            "status": "active" if loaded else "installed_not_loaded",
            "message": f"Installed and loaded macOS LaunchAgent {self.label}.",
            "docs_hint": None,
        }

    def uninstall(self) -> dict[str, Any]:
        existed = self.plist_path.exists()
        was_loaded = self._is_loaded()
        try:
            self._run_launchctl("bootout", self.service_target)
        except (OSError, subprocess.SubprocessError):
            pass
        if existed:
            self.plist_path.unlink(missing_ok=True)
        still_loaded = self._is_loaded()
        removed = existed or (was_loaded and not still_loaded)
        return {
            "action": "removed" if removed else "not_installed",
            "removed": removed,
            "platform": self.platform_name,
            "supported": True,
            "backend": self.backend_name,
            "label": self.label,
            "installed": False,
            "loaded": still_loaded,
            "in_sync": False,
            "plist_path": str(self.plist_path),
            "state_dir": str(self.state_dir),
            "status": "loaded" if still_loaded else "not_installed",
            "message": (
                f"Removed plist for macOS LaunchAgent {self.label}, but launchd still reports it loaded."
                if still_loaded
                else (
                    f"Uninstalled macOS LaunchAgent {self.label}."
                    if removed
                    else f"LaunchAgent {self.label} was not installed."
                )
            ),
            "docs_hint": None,
        }


class WindowsRunKeyBackend(AutostartBackend):
    """Windows per-user autostart via `HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`.

    使用当前用户注册表 Run 键：无需管理员权限，登录时由 Explorer 启动，等价于把快捷方式
    放进「启动」文件夹。值内容是带引号的命令行（`pythonw.exe -m gemini_connect.cli serve`），
    因此不会弹出控制台窗口。
    """

    platform_name = "win32"
    backend_name = "windows_run_key"
    supported = True
    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    VALUE_NAME = "GeminiConnectDaemon"

    def __init__(
        self,
        directory: Path | str | None = None,
        *,
        executable: Path | str | Sequence[str] | None = None,
        port: int | None = None,
        registry=None,
        value_name: str = VALUE_NAME,
        run_key: str = RUN_KEY,
    ) -> None:
        self.state_dir = _resolve_state_dir(directory)
        self.executable = executable
        self.port = port
        self.value_name = _validate_arg(value_name, field="value_name")
        self.run_key = run_key
        self._registry = registry

    def _reg(self):
        if self._registry is not None:
            return self._registry
        try:
            import winreg
        except ImportError as exc:
            # 非 Windows 环境（例如 macOS 上的跨平台测试或模拟 UI）没有 winreg；
            # 转成 OSError，让 status() 走既有的降级分支，而不是抛出 ModuleNotFoundError。
            raise OSError("Windows registry (winreg) is unavailable on this platform") from exc

        return winreg

    def _expected_argv(self) -> list[str]:
        return resolve_windows_autostart_command(
            self.state_dir, executable=self.executable, port=self.port
        )

    @staticmethod
    def _quote(value: str) -> str:
        # Windows 命令行引用：路径含空格时必须加引号，内部引号翻倍。
        return '"' + value.replace('"', '""') + '"'

    def _command_line(self, argv: Sequence[str]) -> str:
        if not argv:
            raise ValueError("command line must not be empty")
        return " ".join(self._quote(item) for item in argv)

    def _read(self) -> str | None:
        reg = self._reg()
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, self.run_key, 0, reg.KEY_READ) as handle:
                value, _ = reg.QueryValueEx(handle, self.value_name)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if getattr(exc, "winerror", None) == 2:  # ERROR_FILE_NOT_FOUND
                return None
            raise
        return str(value) if value is not None else None

    def status(self) -> dict[str, Any]:
        expected = self._expected_argv()
        expected_cmd = self._command_line(expected)
        try:
            configured = self._read()
        except OSError as exc:
            return {
                "platform": self.platform_name,
                "supported": True,
                "backend": self.backend_name,
                "label": self.value_name,
                "installed": False,
                "loaded": False,
                "in_sync": False,
                "plist_path": None,
                "registry_key": f"HKCU\\{self.run_key}",
                "program_arguments": expected,
                "configured_command": None,
                "state_dir": str(self.state_dir),
                "configured_state_dir": None,
                "stdout_log": None,
                "stderr_log": None,
                "status": "error",
                "message": f"Cannot read Windows autostart registry value: {exc}",
                "docs_hint": None,
            }
        installed = configured is not None
        in_sync = installed and configured.strip() == expected_cmd
        if not installed:
            state_code, message = "not_installed", (
                f"Windows autostart registry value {self.value_name} is not set."
            )
        elif not in_sync:
            state_code, message = "out_of_sync", (
                "Windows autostart command does not match the current gemini-connect entrypoint or state directory."
            )
        else:
            state_code, message = "active", (
                f"Windows autostart {self.value_name} is registered (runs at login)."
            )
        return {
            "platform": self.platform_name,
            "supported": True,
            "backend": self.backend_name,
            "label": self.value_name,
            "installed": installed,
            "loaded": installed and in_sync,
            "in_sync": in_sync,
            "plist_path": None,
            "registry_key": f"HKCU\\{self.run_key}",
            "program_arguments": expected,
            "configured_command": configured,
            "state_dir": str(self.state_dir),
            "configured_state_dir": None,
            "stdout_log": None,
            "stderr_log": None,
            "status": state_code,
            "message": message,
            "docs_hint": None,
        }

    def install(self) -> dict[str, Any]:
        expected = self._expected_argv()
        command = self._command_line(expected)
        reg = self._reg()
        with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, self.run_key, 0, reg.KEY_SET_VALUE) as handle:
            reg.SetValueEx(handle, self.value_name, 0, reg.REG_SZ, command)
        status = self.status()
        return {
            **status,
            "action": "installed",
            "installed": True,
            "loaded": True,
            "in_sync": True,
            "status": "active",
            "message": f"Registered Windows autostart {self.value_name}; the daemon starts at next login.",
            "docs_hint": None,
        }

    def uninstall(self) -> dict[str, Any]:
        reg = self._reg()
        existed = False
        try:
            with reg.OpenKey(reg.HKEY_CURRENT_USER, self.run_key, 0, reg.KEY_SET_VALUE) as handle:
                try:
                    reg.DeleteValue(handle, self.value_name)
                    existed = True
                except FileNotFoundError:
                    existed = False
        except FileNotFoundError:
            existed = False
        except OSError as exc:
            if getattr(exc, "winerror", None) == 2:
                existed = False
            else:
                raise
        return {
            "action": "removed" if existed else "not_installed",
            "removed": existed,
            "platform": self.platform_name,
            "supported": True,
            "backend": self.backend_name,
            "label": self.value_name,
            "installed": False,
            "loaded": False,
            "in_sync": False,
            "plist_path": None,
            "registry_key": f"HKCU\\{self.run_key}",
            "state_dir": str(self.state_dir),
            "status": "not_installed",
            "message": (
                f"Removed Windows autostart {self.value_name}."
                if existed
                else f"Windows autostart {self.value_name} was not installed."
            ),
            "docs_hint": None,
        }


class UnsupportedPlatformBackend(AutostartBackend):
    """Explicit unsupported-platform backend for non-macOS, non-Windows systems."""

    supported = False

    def __init__(self, platform_name: str, directory: Path | str | None = None) -> None:
        self.platform_name = platform_name
        self.backend_name = f"{platform_name}_unsupported"
        self.state_dir = _resolve_state_dir(directory)

    def _payload(self, action: str) -> dict[str, Any]:
        message = (
            f"Background autostart is not supported on platform {self.platform_name!r} in this version "
            "(macOS launchd and Windows Run key are supported)."
        )
        docs_hint = (
            "Start the local daemon manually with `gemini-connect serve`, or manage it with your "
            "system service manager (for example, a systemd --user unit on Linux)."
        )
        return {
            "action": action,
            "removed": False,
            "platform": self.platform_name,
            "supported": False,
            "backend": self.backend_name,
            "label": DEFAULT_LAUNCHD_LABEL,
            "installed": False,
            "loaded": False,
            "in_sync": False,
            "plist_path": None,
            "state_dir": str(self.state_dir),
            "status": "unsupported",
            "message": message,
            "docs_hint": docs_hint,
        }

    def install(self) -> dict[str, Any]:
        return self._payload("unsupported")

    def status(self) -> dict[str, Any]:
        return self._payload("unsupported")

    def uninstall(self) -> dict[str, Any]:
        return self._payload("unsupported")


def get_autostart_backend(
    directory: Path | str | None = None,
    *,
    platform: str | None = None,
    label: str = DEFAULT_LAUNCHD_LABEL,
    launch_agents_dir: Path | str | None = None,
    home: Path | str | None = None,
    executable: Path | str | Sequence[str] | None = None,
    port: int | None = None,
    runner: CommandRunner | None = None,
    uid: int | None = None,
    registry=None,
    windows_run_key: str = WindowsRunKeyBackend.RUN_KEY,
) -> AutostartBackend:
    """Select the appropriate autostart backend for the target platform."""
    plat = sys.platform if platform is None else platform
    if plat == "darwin":
        return MacOSLaunchdBackend(
            directory,
            label=label,
            launch_agents_dir=launch_agents_dir,
            home=home,
            executable=executable,
            port=port,
            runner=runner,
            uid=uid,
        )
    if plat == "win32":
        return WindowsRunKeyBackend(
            directory,
            executable=executable,
            port=port,
            registry=registry,
            run_key=windows_run_key,
        )
    return UnsupportedPlatformBackend(plat, directory)


def install_autostart(
    directory: Path | str | None = None,
    *,
    platform: str | None = None,
    label: str = DEFAULT_LAUNCHD_LABEL,
    launch_agents_dir: Path | str | None = None,
    home: Path | str | None = None,
    executable: Path | str | Sequence[str] | None = None,
    port: int | None = None,
    runner: CommandRunner | None = None,
    uid: int | None = None,
    registry=None,
    windows_run_key: str = WindowsRunKeyBackend.RUN_KEY,
) -> dict[str, Any]:
    """Install and load background autostart for the local daemon on supported platforms."""
    backend = get_autostart_backend(
        directory,
        platform=platform,
        label=label,
        launch_agents_dir=launch_agents_dir,
        home=home,
        executable=executable,
        port=port,
        runner=runner,
        uid=uid,
        registry=registry,
        windows_run_key=windows_run_key,
    )
    return backend.install()


def autostart_status(
    directory: Path | str | None = None,
    *,
    platform: str | None = None,
    label: str = DEFAULT_LAUNCHD_LABEL,
    launch_agents_dir: Path | str | None = None,
    home: Path | str | None = None,
    executable: Path | str | Sequence[str] | None = None,
    port: int | None = None,
    runner: CommandRunner | None = None,
    uid: int | None = None,
    registry=None,
    windows_run_key: str = WindowsRunKeyBackend.RUN_KEY,
) -> dict[str, Any]:
    """Query background autostart installation and load status."""
    backend = get_autostart_backend(
        directory,
        platform=platform,
        label=label,
        launch_agents_dir=launch_agents_dir,
        home=home,
        executable=executable,
        port=port,
        runner=runner,
        uid=uid,
        registry=registry,
        windows_run_key=windows_run_key,
    )
    return backend.status()


def uninstall_autostart(
    directory: Path | str | None = None,
    *,
    platform: str | None = None,
    label: str = DEFAULT_LAUNCHD_LABEL,
    launch_agents_dir: Path | str | None = None,
    home: Path | str | None = None,
    executable: Path | str | Sequence[str] | None = None,
    port: int | None = None,
    runner: CommandRunner | None = None,
    uid: int | None = None,
    registry=None,
    windows_run_key: str = WindowsRunKeyBackend.RUN_KEY,
) -> dict[str, Any]:
    """Unload and remove background autostart on supported platforms."""
    backend = get_autostart_backend(
        directory,
        platform=platform,
        label=label,
        launch_agents_dir=launch_agents_dir,
        home=home,
        executable=executable,
        port=port,
        runner=runner,
        uid=uid,
        registry=registry,
        windows_run_key=windows_run_key,
    )
    return backend.uninstall()


__all__ = [
    "AutostartBackend",
    "CommandRunner",
    "DEFAULT_LAUNCHD_LABEL",
    "DEFAULT_MACOS_PATH",
    "LABEL_PATTERN",
    "MacOSLaunchdBackend",
    "WindowsRunKeyBackend",
    "UnsupportedPlatformBackend",
    "autostart_status",
    "build_launchd_plist",
    "get_autostart_backend",
    "install_autostart",
    "resolve_daemon_command",
    "resolve_windows_autostart_command",
    "uninstall_autostart",
]
