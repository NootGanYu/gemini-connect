"""Strict JSON parsing for host-owned background task output."""
import json
from pathlib import Path


def read_background_output(path: Path, *, limit: int, exit_code: int) -> dict | None:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        return None
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        return None
    # Claude Code can append one status line to its own .output file.
    # Accept only the exact expected exit code. Never rewrite the evidence.
    suffix = f'\n[exited with code {exit_code}]\n'.encode('ascii')
    try:
        value = json.loads(raw.removesuffix(suffix).decode('utf-8'))
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None
