"""Standalone Production MCP Server for COMSOL Multiphysics 5.5."""

from __future__ import annotations

import sys
from pathlib import Path

_CORE_SRC = Path(__file__).resolve().parents[3] / "src"
if _CORE_SRC.is_dir():
    _core_str = str(_CORE_SRC)
    if _core_str not in sys.path:
        sys.path.insert(0, _core_str)

__version__ = "0.1.0"

__all__ = ["__version__"]
