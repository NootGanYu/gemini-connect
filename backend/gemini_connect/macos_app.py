"""macOS .app 包装，让桌面伴侣在 Dock 中显示为 Gemini Connect。

pywebview 直接运行在解释器进程里时，LaunchServices 记录的应用名是
``python3.13``；只有从 ``.app`` bundle 启动，Dock 才会读取 ``CFBundleName``。
本模块负责生成/更新 ``~/Applications/Gemini Connect.app``，并把
``gemini-connect app|desktop`` 转交给它。
"""
from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile

from . import __version__
from .settings import state_dir

APP_NAME = "Gemini Connect"
BUNDLE_IDENTIFIER = "com.geminiconnect.desktop"
BUNDLE_ENV = "GEMINI_CONNECT_MACOS_BUNDLE"
DISABLE_ENV = "GEMINI_CONNECT_NO_MACOS_APP"
LAUNCHER_NAME = "gemini-connect-launcher"
ICON_FILE = "AppIcon.icns"

# iconutil 要求 .iconset 内使用固定文件名。优先从 1024px 原图生成 Retina 图标。
_ICON_VARIANTS = (
    (16, "icon_16x16.png"),
    (32, "icon_16x16@2x.png"),
    (32, "icon_32x32.png"),
    (64, "icon_32x32@2x.png"),
    (128, "icon_128x128.png"),
    (256, "icon_128x128@2x.png"),
    (256, "icon_256x256.png"),
    (512, "icon_256x256@2x.png"),
    (512, "icon_512x512.png"),
    (1024, "icon_512x512@2x.png"),
)

_AUTO_ICON = object()


def default_app_path() -> Path:
    """返回用户级 .app 路径；测试/开发可用 GEMINI_CONNECT_MACOS_APP 覆盖。"""
    override = os.environ.get("GEMINI_CONNECT_MACOS_APP")
    if override:
        return Path(override).expanduser()
    return Path.home() / "Applications" / f"{APP_NAME}.app"


def is_in_bundle() -> bool:
    """当前进程是否由生成的 .app 启动器拉起（避免无限转交）。"""
    return os.environ.get(BUNDLE_ENV) == "1"


def should_relaunch() -> bool:
    """终端里的 Python 进程是否需要转交给 .app。"""
    if sys.platform != "darwin":
        return False
    if is_in_bundle() or os.environ.get(DISABLE_ENV) == "1":
        return False
    return shutil.which("open") is not None


def _launcher_text(python: Path) -> str:
    lines = ["#!/bin/bash", f"export {BUNDLE_ENV}=1"]
    # 保留调用方的运行环境，避免从终端转交后丢失自定义 state、UI 目录或 PATH。
    for key, value in sorted(os.environ.items()):
        if key in ("PATH", "PYTHONPATH") or (
            key.startswith("GEMINI_CONNECT_") and key not in (BUNDLE_ENV, DISABLE_ENV)
        ):
            lines.append(f"export {key}={shlex.quote(value)}")
    lines.append('if [ "$#" -eq 0 ]; then set -- desktop; fi')
    lines.append(f'exec {shlex.quote(str(python))} -m gemini_connect.cli "$@"')
    return "\n".join(lines) + "\n"


def _info_plist() -> dict:
    version = __version__
    return {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": BUNDLE_IDENTIFIER,
        "CFBundleExecutable": LAUNCHER_NAME,
        "CFBundleIconFile": ICON_FILE,
        "CFBundlePackageType": "APPL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "LSMinimumSystemVersion": "11.0",
        "LSApplicationCategoryType": "public.app-category.developer-tools",
        "NSHighResolutionCapable": True,
    }


def _default_icon_source() -> Path | None:
    directories = (
        Path(__file__).resolve().parent / "ui_assets" / "icons",
        state_dir() / "install" / "ui_assets" / "icons",
        Path(__file__).resolve().parents[2] / "extension" / "src" / "icons",
    )
    for directory in directories:
        for name in ("icon-1024.png", "icon-256.png"):
            candidate = directory / name
            if candidate.is_file():
                return candidate
    return None


def _write_bytes(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        temporary.write_bytes(data)
        os.chmod(temporary, mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _generate_icon(source: Path, target: Path) -> bool:
    """用系统 sips/iconutil 生成 icns；失败时保留已有图标或直接跳过。"""
    try:
        if target.is_file() and target.stat().st_mtime >= source.stat().st_mtime:
            return True
    except OSError:
        pass
    if not (shutil.which("sips") and shutil.which("iconutil")):
        return False
    try:
        with tempfile.TemporaryDirectory() as tmp:
            iconset = Path(tmp) / "AppIcon.iconset"
            iconset.mkdir()
            for pixels, name in _ICON_VARIANTS:
                subprocess.run(
                    ["sips", "-z", str(pixels), str(pixels), str(source), "--out", str(iconset / name)],
                    check=True,
                    capture_output=True,
                )
            generated = Path(tmp) / ICON_FILE
            subprocess.run(
                ["iconutil", "-c", "icns", str(iconset), "-o", str(generated)],
                check=True,
                capture_output=True,
            )
            _write_bytes(target, generated.read_bytes(), 0o644)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def ensure_app(
    app_path: Path | str | None = None,
    *,
    python: Path | str | None = None,
    icon_source: Path | str | None | object = _AUTO_ICON,
) -> Path:
    """生成或更新 .app bundle；原地覆盖信息一致的文件，返回 bundle 路径。"""
    app = Path(app_path).expanduser() if app_path is not None else default_app_path()
    contents = app / "Contents"
    launcher = contents / "MacOS" / LAUNCHER_NAME
    info = contents / "Info.plist"

    launcher_bytes = _launcher_text(Path(python) if python is not None else Path(sys.executable)).encode()
    info_bytes = plistlib.dumps(_info_plist(), fmt=plistlib.FMT_XML, sort_keys=True)

    if not launcher.is_file() or launcher.read_bytes() != launcher_bytes:
        _write_bytes(launcher, launcher_bytes, 0o755)
    if not info.is_file() or info.read_bytes() != info_bytes:
        _write_bytes(info, info_bytes, 0o644)

    source = _default_icon_source() if icon_source is _AUTO_ICON else icon_source
    if source is not None:
        _generate_icon(Path(source), contents / "Resources" / ICON_FILE)
    return app


def relaunch(argv: list[str]) -> bool:
    """生成 .app 并用 ``open`` 转交当前命令；返回是否真的转交。"""
    if not should_relaunch():
        return False
    try:
        app = ensure_app()
    except OSError:
        return False
    try:
        subprocess.Popen(
            ["open", "-a", str(app), "--args", *argv],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


__all__ = [
    "APP_NAME",
    "BUNDLE_ENV",
    "BUNDLE_IDENTIFIER",
    "DISABLE_ENV",
    "default_app_path",
    "ensure_app",
    "is_in_bundle",
    "relaunch",
    "should_relaunch",
]
