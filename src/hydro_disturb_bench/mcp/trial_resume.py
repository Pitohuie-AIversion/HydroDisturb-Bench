"""Thin adapter delegating to comsol_mcp_core.trial_resume for COMSOL 6.4."""

from __future__ import annotations

from pathlib import Path

import comsol_mcp_core.trial_resume as _core
from comsol_mcp_core.compatibility import PROFILE_64
from comsol_mcp_core.trial_resume import (
    bind,
    clear,
    record_evidence,
    recovery_hint,
    verify_logs,
)

from . import quality_reader


def rejected_window(
    d: Path,
    job: dict,
    reference: dict,
    ordinal: int,
    metric: int,
    offset: int,
    limit: int,
) -> tuple[dict, list[dict], int]:
    return _core.rejected_window(
        d,
        job,
        reference,
        ordinal,
        metric,
        offset,
        limit,
        profile=PROFILE_64,
        quality_reader_mod=quality_reader,
    )


def prepare(
    d: Path,
    j: dict,
    reference: dict | None,
    *,
    worker: bool = False,
    extension: dict | None = None,
) -> dict:
    return _core.prepare(
        d,
        j,
        reference,
        worker=worker,
        extension=extension,
        profile=PROFILE_64,
        quality_reader_mod=quality_reader,
    )


def restore(d: Path, j: dict, reference: dict | None) -> list:
    return _core.restore(
        d,
        j,
        reference,
        profile=PROFILE_64,
        quality_reader_mod=quality_reader,
    )


__all__ = [
    "bind",
    "clear",
    "prepare",
    "record_evidence",
    "recovery_hint",
    "rejected_window",
    "restore",
    "verify_logs",
]
