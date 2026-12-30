"""Root pytest configuration: ensure src/ is on sys.path and disable host guardrails in offline unit tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

os.environ.setdefault("COMSOL_MCP_HOST_GUARDRAILS", "0")
