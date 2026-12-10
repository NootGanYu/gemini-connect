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


class UnsupportedPlatformBackend(AutostartBackend):
    """Explicit unsupported-platform backend (Windows and other non-macOS systems)."""

    supported = False

    def __init__(self, platform_name: str, directory: Path | str | None = None) -> None:
        self.platform_name = platform_name
        self.backend_name = "windows_unimplemented" if platform_name == "win32" else f"{platform_name}_unsupported"
        self.state_dir = _resolve_state_dir(directory)

    def _payload(self, action: str) -> dict[str, Any]:
        if self.platform_name == "win32":
            message = (
                "Background autostart is not implemented on Windows in this version of Gemini Connect."
            )
            docs_hint = (
                "Start the local daemon manually with `gemini-connect serve` (or `gemini-connect app`), "
                "or create a Windows Task Scheduler logon task / Startup folder shortcut per the README."
            )
        else:
            message = (
                f"Background autostart is not supported on platform {self.platform_name!r} in this version "
                "(currently macOS launchd only)."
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
    )
    return backend.uninstall()


__all__ = [
    "AutostartBackend",
    "CommandRunner",
    "DEFAULT_LAUNCHD_LABEL",
    "DEFAULT_MACOS_PATH",
    "LABEL_PATTERN",
    "MacOSLaunchdBackend",
    "UnsupportedPlatformBackend",
    "autostart_status",
    "build_launchd_plist",
    "get_autostart_backend",
    "install_autostart",
    "resolve_daemon_command",
    "uninstall_autostart",
]
