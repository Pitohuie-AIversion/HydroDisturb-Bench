"""Module entrypoint for ``python -m hydro_disturb_bench.mcp``."""

from __future__ import annotations

import sys

from .server import main

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        sys.stderr.write(f"COMSOL MCP server error: {exc}\n")
        raise SystemExit(1) from exc
