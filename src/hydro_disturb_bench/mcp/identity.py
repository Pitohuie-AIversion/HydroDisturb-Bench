"""Identify the local HydroDisturb MCP implementation, including uncommitted fixes."""

from __future__ import annotations

import socket
from pathlib import Path

from comsol_mcp_core.identity import PackageIdentity

from .. import __version__

_ROOT = Path(__file__).resolve().parents[1]


def _source_digest(root: Path) -> str | None:
    return PackageIdentity(
        __version__,
        [root / "mcp", root / "comsol_java", root / "comsol_toolbox"],
    ).source_sha256


_IDENTITY = PackageIdentity(
    __version__,
    [_ROOT / "mcp", _ROOT / "comsol_java", _ROOT / "comsol_toolbox"],
)
SOURCE_SHA256 = _source_digest(_ROOT)
SERVER_VERSION = f"{__version__}+{SOURCE_SHA256[:12]}" if SOURCE_SHA256 else __version__


def server_identity() -> dict[str, str | bool | None]:
    """Compare this process with the code a new stdio session or worker would load."""
    return _IDENTITY.server_identity(
        source_sha256=SOURCE_SHA256,
        server_version=SERVER_VERSION,
        disk_source_sha256=_source_digest(_ROOT),
        use_override_disk=True,
        socket_mod=socket,
    )


__all__ = ["SERVER_VERSION", "SOURCE_SHA256", "_source_digest", "server_identity", "socket"]
