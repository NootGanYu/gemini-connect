"""Owner configuration and service state live outside the source tree."""
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

DEFAULT_PORT = 47645


def state_dir():
    value = os.environ.get("GEMINI_CONNECT_STATE_DIR")
    if value:
        return Path(value).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "GeminiConnect"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Gemini Connect"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "gemini-connect"


def legacy_state_dir(*, platform: str | None = None, env=None, home: Path | None = None) -> Path:
    """Resolve the legacy Gemini Bridge state directory for one-time migration."""
    env_map = os.environ if env is None else env
    override = env_map.get("GEMINI_BRIDGE_STATE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    plat = sys.platform if platform is None else platform
    base_home = Path.home() if home is None else Path(home)
    if plat == "win32" or (platform is None and os.name == "nt"):
        local_app_data = env_map.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else base_home / "AppData/Local"
        return base / "GeminiBridge"
    if plat == "darwin":
        return base_home / "Library/Application Support/Gemini Bridge"
    xdg = env_map.get("XDG_STATE_HOME")
    return (Path(xdg) if xdg else base_home / ".local/state") / "gemini-bridge"


def read_json(path, default):
    try:
        with path.open(encoding="utf-8") as source:
            return json.load(source)
    except FileNotFoundError:
        return default


def write_json(path, data, *, mode: int | None = None):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        try:
            if mode is not None and os.name != "nt":
                os.fchmod(out.fileno(), mode)
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write("\n")
            out.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def state_lock(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "bridge.lock").open("a") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if os.name != "nt" and not isinstance(exc, BlockingIOError):
                raise
            raise ValueError("Cannot acquire the instance lock. Stop the running Gemini Connect service first.") from exc
        yield


def port_number(value=None):
    port = int(value if value is not None else os.environ.get("GEMINI_CONNECT_PORT", DEFAULT_PORT))
    if not 1024 <= port <= 65535:
        raise ValueError("Port must be between 1024 and 65535.")
    return port


def validate_https_origin(value: str) -> str:
    """Validate and normalize an HTTPS origin without path, query, fragment, or credentials."""
    if not isinstance(value, str):
        raise ValueError("Origin must be a string.")
    text = value.strip()
    if not text:
        raise ValueError("Use a valid HTTPS origin without path, query, fragment, or credentials.")
    url = urlsplit(text)
    if url.scheme != "https" or not url.hostname:
        raise ValueError("Use a valid HTTPS origin without path, query, fragment, or credentials.")
    try:
        _ = url.port
    except ValueError as exc:
        raise ValueError("Origin contains an invalid port.") from exc
    if url.path not in ("", "/") or url.query or url.fragment or url.username is not None or url.password is not None:
        raise ValueError("Use an HTTPS origin without an additional path, query, fragment, or credentials.")
    return text[:-1] if url.path == "/" else text


def validate_origin(value, port):
    origin = value.rstrip("/") if value else f"http://127.0.0.1:{port}"
    url = urlsplit(origin)
    if (url.scheme != "https" and origin != f"http://127.0.0.1:{port}") or (
        not url.hostname or url.path or url.query or url.fragment or url.username or url.password
    ):
        raise ValueError("Use an HTTPS origin without an additional path, or the local loopback URL.")
    return origin
