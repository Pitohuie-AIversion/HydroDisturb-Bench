"""Identify the local comsol60_mcp implementation, including uncommitted edits."""

from __future__ import annotations

import hashlib
import socket
from pathlib import Path

from . import __version__


def _source_digest(root: Path) -> str | None:
    """Fingerprint packaged Python and Java sources, independent of path and line endings."""
    h = hashlib.sha256()
    try:
        py_files = sorted(p for p in root.iterdir() if p.is_file() and p.suffix == ".py")
        java_dir = root / "java"
        java_files = (
            sorted(p for p in java_dir.iterdir() if p.is_file() and p.suffix == ".java")
            if java_dir.is_dir()
            else []
        )
        files = py_files + java_files
        if not files:
            return None
        for path in files:
            content = path.read_bytes().replace(b"\r\n", b"\n")
            h.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
            h.update(hashlib.sha256(content).digest())
    except OSError:
        return None
    return h.hexdigest()


# Compute once at import so a running server detects later on-disk edits.
_ROOT = Path(__file__).resolve().parent
SOURCE_SHA256 = _source_digest(_ROOT)
SERVER_VERSION = f"{__version__}+{SOURCE_SHA256[:12]}" if SOURCE_SHA256 else __version__


def server_identity() -> dict[str, str | bool | None]:
    """Compare this process with the code a new stdio session or worker would load."""
    disk = _source_digest(_ROOT)
    changed = disk != SOURCE_SHA256 if disk and SOURCE_SHA256 else None
    try:
        host = socket.gethostname()
    except OSError:
        host = ""
    return {
        "version": SERVER_VERSION,
        "source_sha256": SOURCE_SHA256,
        "host": host,
        "disk_source_sha256": disk,
        "restart_required": changed,
    }


__all__ = ["SERVER_VERSION", "SOURCE_SHA256", "server_identity"]
