"""Owner configuration and service state live outside the source tree."""
import ipaddress
import json
import os
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

DEFAULT_PORT = 47645
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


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


def _validate_origin_host(host: str) -> tuple[str, bool]:
    """Validate an origin hostname (ASCII DNS labels or IPv4/IPv6 literal).

    Returns (normalized_host, is_ipv6).
    """
    if not host or "%" in host:
        raise ValueError("Use a valid HTTPS origin without path, query, fragment, or credentials.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return host, isinstance(ip, ipaddress.IPv6Address)
    if not host.isascii() or len(host) > 253:
        raise ValueError("Use a valid HTTPS origin without path, query, fragment, or credentials.")
    labels = host.split(".")
    if any(not _DNS_LABEL_RE.fullmatch(label) for label in labels):
        raise ValueError("Use a valid HTTPS origin without path, query, fragment, or credentials.")
    return host, False


def validate_https_origin(value: str) -> str:
    """Validate and normalize an HTTPS origin without path, query, fragment, or credentials."""
    if not isinstance(value, str):
        raise ValueError("Origin must be a string.")
    if not value or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in value):
        raise ValueError("Use a valid HTTPS origin without path, query, fragment, or credentials.")
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname:
        raise ValueError("Use a valid HTTPS origin without path, query, fragment, or credentials.")
    if url.netloc.endswith(":"):
        raise ValueError("Origin contains an invalid port.")
    try:
        port = url.port
    except ValueError as exc:
        raise ValueError("Origin contains an invalid port.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Origin contains an invalid port.")
    if url.path not in ("", "/") or url.query or url.fragment or url.username is not None or url.password is not None:
        raise ValueError("Use an HTTPS origin without an additional path, query, fragment, or credentials.")
    host, is_ipv6 = _validate_origin_host(url.hostname)
    if is_ipv6 and not url.netloc.startswith("["):
        raise ValueError("Use a valid HTTPS origin without path, query, fragment, or credentials.")
    host_part = f"[{host}]" if is_ipv6 else host
    return f"https://{host_part}:{port}" if port is not None else f"https://{host_part}"


def validate_origin(value, port):
    loopback = f"http://127.0.0.1:{port}"
    if not value:
        return loopback
    if not isinstance(value, str):
        raise ValueError("Use an HTTPS origin without an additional path, or the local loopback URL.")
    if value in (loopback, f"{loopback}/"):
        return loopback
    return validate_https_origin(value)
