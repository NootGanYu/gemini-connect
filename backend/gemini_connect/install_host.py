"""Register just this user's native messaging manifests."""
import os
import re
import shlex
import sys
from pathlib import Path

from .settings import write_json

HOST = "com.geminiconnect.host"
FIREFOX_ID = "gemini-connect@geminiconnect.local"
CHROMIUM = {
    "chrome": ("google-chrome", "Google/Chrome"),
    "chromium": ("chromium", "Chromium"),
    "edge": ("microsoft-edge", "Microsoft Edge"),
    "brave": ("BraveSoftware/Brave-Browser", "BraveSoftware/Brave-Browser"),
}
# ego lite is a Chromium browser with its own native-messaging directory on macOS.
# Windows/Linux paths are not registered yet; verify the vendor directory there
# before adding them.
EGO_LITE_MAC_DIR = "com.citrolabs.ego.lite"


def install(directory, chrome_ids):
    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    apple = sys.platform == "darwin"
    app_data = home / "Library/Application Support"
    firefox = app_data / "Mozilla" if apple else home / ".mozilla"
    launcher = directory / "native-host"
    if any(not re.fullmatch(r"[a-p]{32}", item) for item in chrome_ids):
        raise ValueError("Chromium extension IDs must have 32 lowercase letters from a to p.")
    invalid = [value for value in (directory, Path(sys.executable)) if "\n" in str(value)]
    if invalid:
        raise ValueError("Native host paths must not contain a newline.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Select the Windows installer from sys.platform so tests can simulate a
    # platform without writing the real registry. Native Windows CPython always
    # reports "win32"; Cygwin reports "cygwin" and uses the POSIX manifests.
    if sys.platform == "win32":
        return install_windows(directory, chrome_ids)
    script = (
        '#!/bin/sh\n'
        f'export GEMINI_CONNECT_STATE_DIR={shlex.quote(str(directory))}\n'
        f'exec {shlex.quote(sys.executable)} -I -m gemini_connect.native_host "$@"\n'
    )
    if launcher.is_symlink():
        raise ValueError(f"Unexpected symlink at {launcher}")
    launcher.write_text(script, encoding="utf-8")
    launcher.chmod(0o700)
    common = {"name": HOST, "description": "Gemini Connect local approvals", "path": str(launcher), "type": "stdio"}
    manifests = {
        firefox / "NativeMessagingHosts" / f"{HOST}.json" if apple
        else firefox / "native-messaging-hosts" / f"{HOST}.json": {"allowed_extensions": [FIREFOX_ID]}
    }
    if chrome_ids:
        origins = {"allowed_origins": [f"chrome-extension://{key}/" for key in sorted(set(chrome_ids))]}
        for linux, mac in CHROMIUM.values():
            base = app_data / mac if apple else config / linux
            manifests[base / "NativeMessagingHosts" / f"{HOST}.json"] = origins
        if apple:
            manifests[
                app_data / EGO_LITE_MAC_DIR / "NativeMessagingHosts" / f"{HOST}.json"
            ] = origins
    for path, allowed in manifests.items():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_json(path, common | allowed)
        print(path)


WINDOWS_BROWSERS = {
    "Mozilla": "firefox",
    r"Google\Chrome": "chromium",
    r"Microsoft\Edge": "chromium",
    r"BraveSoftware\Brave-Browser": "chromium",
    "Chromium": "chromium",
}


def install_windows(directory, chrome_ids):
    import winreg

    launcher = directory / "native-host.cmd"
    python = sys.executable.replace("%", "%%")
    launcher.write_bytes((
        "@echo off\r\n@chcp 65001 >nul\r\nsetlocal DisableDelayedExpansion\r\n"
        'set "GEMINI_CONNECT_STATE_DIR=%~dp0."\r\n'
        f'"{python}" -I -m gemini_connect.native_host\r\n'
    ).encode("utf-8"))
    common = dict(name=HOST, description="Gemini Connect local approvals", type="stdio", path=str(launcher))
    for vendor, family in WINDOWS_BROWSERS.items():
        allowed = {"allowed_extensions": [FIREFOX_ID]}
        if family == "chromium":
            if not chrome_ids:
                continue
            allowed = {"allowed_origins": [f"chrome-extension://{key}/" for key in sorted(set(chrome_ids))]}
        manifest = directory / f"{family}-host.json"
        write_json(manifest, common | allowed)
        key = rf"Software\{vendor}\NativeMessagingHosts\{HOST}"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_32KEY) as handle:
            winreg.SetValueEx(handle, "", 0, winreg.REG_SZ, str(manifest))
        print(key)
