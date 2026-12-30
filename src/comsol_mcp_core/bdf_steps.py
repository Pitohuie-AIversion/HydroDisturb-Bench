"""Stream COMSOL adaptive step tables without treating interpolated outputs as steps."""

from __future__ import annotations

import math
from io import StringIO
from typing import TextIO

from .compatibility import PROFILE_64, ComsolVersionProfile


def logged_steps(
    log: str | TextIO,
    *,
    restart_diagnostics: dict | None = None,
    issue: dict | None = None,
    profile: ComsolVersionProfile = PROFILE_64,
) -> int | None:
    """Count a contiguous COMSOL time-step table, ignoring interpolated outputs.

    The worker passes its full progress stream. Omit diagnostics for truncated
    tables, other formats and multiple sequences. Only publish BDF diagnostics
    after the end marker. Rounded log times cannot locate an output precisely.
    """
    header = "Step Time Stepsize Res Jac Sol Order Tfail NLfail".split()
    in_table = False
    count = 0
    first_dt = 0.0
    first_higher = None
    max_order = tfail = nlfail = 0
    last_time = -math.inf
    checkpoint_marker = profile.checkpoint_times_marker

    def unavailable(reason: str, **details: int) -> None:
        if issue is not None:
            issue.update(reason=reason, contiguous_rows=count, **details)

    if isinstance(log, str):
        log = StringIO(log)
    while line := log.readline(65536):
        if len(line) == 65536 and not line.endswith("\n"):
            # Never interpret continuations of long solver messages as table rows.
            prefix = line.lstrip()
            if not prefix or prefix[:1].isdigit() or prefix.startswith(("Step", checkpoint_marker)):
                return unavailable("oversized_row")
            while line and not line.endswith("\n"):
                line = log.readline(65536)
            continue
        if line.startswith(checkpoint_marker):
            if count and restart_diagnostics is not None:
                restart_diagnostics.update(
                    first_accepted_step_s=first_dt,
                    max_order=max_order,
                    time_step_failures=tfail,
                    nonlinear_failures=nlfail,
                )
                if first_higher is not None:
                    restart_diagnostics["first_order_ge_2_step"] = first_higher
            return count or unavailable("no_step_rows")
        cells = line.split()
        if cells[:3] == header[:3]:
            if cells[: len(header)] != header:
                return unavailable("unsupported_header")
            in_table = True
        if not in_table or not cells or not cells[0].isascii() or not cells[0].isdigit():
            continue
        if cells[0] == "0" and not count:
            continue
        start = 4 if cells[3:4] == ["out"] else 3
        if (
            cells[0] != str(count + 1)
            or len(cells) < start + 6
            or not all(c.isdigit() for c in cells[start : start + 6])
        ):
            return unavailable(
                "unexpected_step" if cells[0] != str(count + 1) else "invalid_counters",
                step=int(cells[0]) if len(cells[0]) <= 10 else -1,
                columns=len(cells),
            )
        try:
            t, dt = float(cells[1]), float(cells[2])
        except ValueError:
            return unavailable("unreadable_step")
        if not math.isfinite(t) or not math.isfinite(dt) or dt <= 0:
            return unavailable("invalid_step")
        count += 1
        if restart_diagnostics is not None:
            try:
                order, failures, nonlinear = map(int, cells[start + 3 : start + 6])
            except ValueError:
                return unavailable("invalid_statistics")
            if order < 1 or t < last_time or failures < tfail or nonlinear < nlfail:
                # Keep the step count, but suppress inconsistent BDF statistics.
                restart_diagnostics = None
                continue
            if count == 1:
                first_dt = dt
            if order >= 2 and first_higher is None:
                first_higher = count
            max_order = max(max_order, order)
            last_time, tfail, nlfail = t, failures, nonlinear
    return unavailable("missing_end_marker")
