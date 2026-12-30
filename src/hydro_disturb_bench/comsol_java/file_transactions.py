"""Transactional CoW staging and locks re-exported from comsol_mcp_core.file_transactions."""

from __future__ import annotations

import shutil
import sys

from comsol_mcp_core.errors import ModelNotFoundError, ModelValidationError
from comsol_mcp_core.file_transactions import (
    _atomic_publish_new_file,
    _backup_destination,
    _file_revision,
    _is_file_locked,
    _posix_rename_noreplace,
    _register_mirror_module,
    _safe_quarantine_move,
    _safe_quarantine_move_dir,
    compute_file_hash,
    file_publish_lock,
    is_pid_alive,
    is_task_active,
    list_quarantine_records,
    publish_staging_file,
    publish_staging_group,
    quarantine_staging_dir,
    quarantine_staging_file,
    recover_unclaimed_staging,
    task_staging_session,
)

_register_mirror_module(sys.modules[__name__])

__all__ = [
    "ModelNotFoundError",
    "ModelValidationError",
    "_atomic_publish_new_file",
    "_backup_destination",
    "_file_revision",
    "_is_file_locked",
    "_posix_rename_noreplace",
    "_safe_quarantine_move",
    "_safe_quarantine_move_dir",
    "compute_file_hash",
    "file_publish_lock",
    "is_pid_alive",
    "is_task_active",
    "list_quarantine_records",
    "publish_staging_file",
    "publish_staging_group",
    "quarantine_staging_dir",
    "quarantine_staging_file",
    "recover_unclaimed_staging",
    "shutil",
    "task_staging_session",
]
