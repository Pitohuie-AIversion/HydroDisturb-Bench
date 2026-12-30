"""Identify local COMSOL MCP implementations, including uncommitted edits."""

from __future__ import annotations

import hashlib
import socket
from collections.abc import Iterable
from pathlib import Path
from typing import Any


def source_digest(roots: Iterable[Path]) -> str | None:
    """Fingerprint Python and Java sources across one or more roots, independent of EOL."""
    h = hashlib.sha256()
    collected: list[tuple[str, Path]] = []
    try:
        for base in roots:
            if not base.is_dir():
                continue
            for p in sorted(base.iterdir()):
                if p.is_file() and p.suffix in (".py", ".java"):
                    collected.append((p.name, p))
            java_dir = base / "java"
            if java_dir.is_dir():
                for p in sorted(java_dir.iterdir()):
                    if p.is_file() and p.suffix in (".py", ".java"):
                        collected.append((f"java/{p.name}", p))
        if not collected:
            return None
        collected.sort(key=lambda item: (str(item[1].parent), item[0]))
        for rel_name, path in collected:
            content = path.read_bytes().replace(b"\r\n", b"\n")
            h.update(rel_name.encode("utf-8") + b"\0")
            h.update(hashlib.sha256(content).digest())
    except OSError:
        return None
    return h.hexdigest()


class PackageIdentity:
    """Version & live source-hash tracker for a COMSOL MCP adapter package."""

    def __init__(self, version: str, roots: Path | str | Iterable[Path | str]) -> None:
        if isinstance(roots, (str, Path)):
            roots = [roots]
        self._roots = tuple(Path(r) for r in roots)
        self.source_sha256 = source_digest(self._roots)
        self.server_version = f"{version}+{self.source_sha256[:12]}" if self.source_sha256 else version

    def server_identity(
        self,
        *,
        source_sha256: str | None = None,
        server_version: str | None = None,
        disk_source_sha256: str | None = None,
        use_override_disk: bool = False,
        socket_mod: Any = socket,
    ) -> dict[str, str | bool | None]:
        """Compare this process with the code a new stdio session or worker would load."""
        loaded_sha = self.source_sha256 if source_sha256 is None else source_sha256
        loaded_ver = self.server_version if server_version is None else server_version
        disk = disk_source_sha256 if use_override_disk else source_digest(self._roots)
        changed = disk != loaded_sha if disk and loaded_sha else None
        try:
            host = socket_mod.gethostname()
        except OSError:
            host = ""
        return {
            "version": loaded_ver,
            "source_sha256": loaded_sha,
            "host": host,
            "disk_source_sha256": disk,
            "restart_required": changed,
        }


__all__ = ["PackageIdentity", "source_digest"]
