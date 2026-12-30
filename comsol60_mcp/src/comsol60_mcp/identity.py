"""Identify the local comsol60_mcp implementation, including uncommitted edits."""

from __future__ import annotations

from pathlib import Path

from comsol_mcp_core.identity import PackageIdentity
from comsol_mcp_core.identity import source_digest as _source_digest

from . import __version__

_ROOT = Path(__file__).resolve().parent
_IDENTITY = PackageIdentity(__version__, _ROOT)
SOURCE_SHA256 = _IDENTITY.source_sha256
SERVER_VERSION = _IDENTITY.server_version


def server_identity() -> dict[str, str | bool | None]:
    return _IDENTITY.server_identity()


__all__ = ["SERVER_VERSION", "SOURCE_SHA256", "_source_digest", "server_identity"]
