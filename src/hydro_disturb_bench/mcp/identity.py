"""Identify the local HydroDisturb MCP implementation, including uncommitted fixes."""

from __future__ import annotations

import hashlib
import platform
from pathlib import Path

from .. import __version__


def _source_digest(root: Path) -> str | None:
    """Fingerprint packaged Python and Java sources, independent of path and line endings."""
    h = hashlib.sha256()
    try:
        for package in ("mcp", "comsol_java", "comsol_toolbox"):
            files = sorted(
                p for p in (root / package).iterdir() if p.suffix in (".py", ".java")
            )
            if not files:
                return None
            for path in files:
                content = path.read_bytes().replace(b"\r\n", b"\n")
                h.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
                h.update(hashlib.sha256(content).digest())
    except OSError:
        return None
    return h.hexdigest()


# Compute once at import. A running process must not report later on-disk edits as loaded.
SOURCE_SHA256 = _source_digest(Path(__file__).resolve().parents[1])
SERVER_VERSION = f"{__version__}+{SOURCE_SHA256[:12]}" if SOURCE_SHA256 else __version__


def server_identity() -> dict[str, str | None]:
    return {
        "version": SERVER_VERSION,
        "source_sha256": SOURCE_SHA256,
        "host": platform.node(),
    }
