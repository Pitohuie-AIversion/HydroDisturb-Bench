"""Real-time COMSOL solver log parser, stall/divergence watchdog, and MCP tool."""

from __future__ import annotations

import codecs
import math
import os
import re
import stat
import statistics
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .compatibility import PROFILE_64, PROFILES, ComsolVersionProfile
from .errors import InvalidParameterError, ModelNotFoundError, ModelValidationError
from .jobs import ACTIVE, control, directory_in_root, read, root_for_profile, write
from .safety import run_guarded

ALLOWED_LOG_EXTENSIONS: frozenset[str] = frozenset({".log", ".txt"})

_BDF_HEADER_PREFIX = ("Step", "Time", "Stepsize")
_TIME_LINE_RE = re.compile(
    r"(?i)(?:^|[\s,;])(?:Time(?:\s*[:=]\s*|\s+)|t\s*=\s*)"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?|NaN|[+-]?Inf(?:inity)?)\b"
)
_DT_LINE_RE = re.compile(
    r"(?i)(?:^|[\s,;])(?:Stepsize|Step\s*size|dt)\s*[:=]\s*"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?|NaN|[+-]?Inf(?:inity)?)\b"
)
_STEP_LINE_RE = re.compile(r"(?i)\bStep\s+(\d+)\b")
_NL_ITER_RE = re.compile(
    r"(?i)(?:(?:Nonlinear|Newton|Segregated)\s+(?:iteration|step)\s*[:=#]?\s*(\d+)"
    r"|\bnl_?iter\s*[:=]\s*(\d+))"
)
_RESIDUAL_KV_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_#])(?:NLRes|Residual|ErrEst|SolEst|LinErr|LinRes|Res|Err)\s*[:=]\s*"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?|NaN|[+-]?Inf(?:inity)?)\b"
)
_NON_FINITE_TOKEN_RE = re.compile(
    r"(?:\bNaN\b|\bInfinity\b|\bNaN/Inf\b|(?<![A-Za-z0-9_])[+-]?Inf(?![A-Za-z0-9_]))"
)

_FATAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "consistent_initial_values",
        re.compile(r"Failed to find consistent initial values|未能找到一致的初始值", re.I),
    ),
    (
        "last_step_not_converged",
        re.compile(r"Last time step is not converged|上一个时间步未收敛", re.I),
    ),
    (
        "max_newton_iterations",
        re.compile(
            r"Maximum number of (?:Newton|nonlinear|segregated|intermediate )?\s*iterations\s*(?:was\s*)?reached"
            r"|达到最大(?:中间|分离式|非线性)?迭代次数",
            re.I,
        ),
    ),
    (
        "nonlinear_nonconvergence",
        re.compile(
            r"Nonlinear solver (?:did not converge|failed to converge)|非线性求解器不收敛",
            re.I,
        ),
    ),
    (
        "out_of_memory",
        re.compile(r"Out of memory|java\.lang\.OutOfMemoryError|内存不足", re.I),
    ),
    (
        "singular_or_undefined",
        re.compile(r"Undefined value found|Singular matrix|奇异矩阵", re.I),
    ),
)


def _parse_float_token(raw: str) -> float | None:
    token = raw.strip().replace("D", "e").replace("d", "e")
    low = token.lower()
    if low == "nan":
        return math.nan
    if low in ("inf", "+inf", "infinity", "+infinity"):
        return math.inf
    if low in ("-inf", "-infinity"):
        return -math.inf
    try:
        return float(token)
    except ValueError:
        return None


def _json_safe_float(value: float | None) -> float | str | None:
    if value is None:
        return None
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    return float(value)


def _sanitize_series(values: list[float], *, max_points: int | None = None) -> list[float | str]:
    seq = values
    if max_points is not None and len(seq) > max_points and max_points >= 2:
        step = (len(seq) - 1) / (max_points - 1)
        indices = [round(i * step) for i in range(max_points)]
        seq = [seq[idx] for idx in indices]
    return [_json_safe_float(v) for v in seq]  # type: ignore[misc]


def _downsample_int_series(values: list[int], *, max_points: int | None = None) -> list[int]:
    if max_points is not None and len(values) > max_points and max_points >= 2:
        step = (len(values) - 1) / (max_points - 1)
        return [values[round(i * step)] for i in range(max_points)]
    return list(values)


class SolverLogWatchdog:
    """Incremental parser and convergence anomaly detector for COMSOL solver logs."""

    def __init__(self) -> None:
        self._byte_offset: int = 0
        self._partial_line: str = ""
        self._in_bdf_table: bool = False
        self._iter_col_idx: int | None = None
        self._err_col_idx: int | None = None
        self._last_tfail: int = 0
        self._last_nlfail: int = 0

        self.line_count: int = 0
        self.steps: list[int] = []
        self.times: list[float] = []
        self.dt_history: list[float] = []
        self.residuals: list[float] = []
        self.nl_iters: list[int] = []
        self.tfail_total: int = 0
        self.nlfail_total: int = 0
        self.tfail_events: int = 0
        self.nlfail_events: int = 0
        self.fatal_errors: list[dict[str, Any]] = []
        self.non_finite_lines: list[dict[str, Any]] = []
        self.last_progress_line: int = 0

    def feed(self, text: str) -> None:
        """Incrementally ingest a text chunk from a COMSOL solver log."""
        if not text:
            return
        combined = self._partial_line + text
        start = 0
        length = len(combined)
        while start < length:
            nl = combined.find("\n", start)
            cr = combined.find("\r", start)
            if nl == -1 and cr == -1:
                self._partial_line = combined[start:]
                return
            if cr != -1 and (nl == -1 or cr < nl):
                self._process_line(combined[start:cr])
                start = cr + 2 if (cr + 1 < length and combined[cr + 1] == "\n") else cr + 1
            else:
                self._process_line(combined[start:nl])
                start = nl + 1
        self._partial_line = ""

    def flush(self) -> None:
        """Flush any trailing unterminated line."""
        if self._partial_line:
            line = self._partial_line.rstrip("\r\n")
            self._partial_line = ""
            self._process_line(line)

    def update_from_file(
        self,
        path: Path,
        *,
        max_tail_bytes: int = 2 * 1024 * 1024,
        chunk_size: int = 65_536,
    ) -> int:
        """Read newly appended bytes from *path* using bounded tailing and streaming chunks."""
        total_read = 0
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            if size < self._byte_offset:
                # File rotated/truncated; reset parser state.
                self.__init__()  # type: ignore[misc]
            if max_tail_bytes > 0 and (size - self._byte_offset) > max_tail_bytes:
                seek_pos = size - max_tail_bytes
                stream.seek(seek_pos)
                if seek_pos > 0:
                    # Discard potentially split partial first line so parsing starts cleanly.
                    stream.readline(262_144)
                self._partial_line = ""
                self._in_bdf_table = False
                self._iter_col_idx = None
                self._err_col_idx = None
                self._byte_offset = stream.tell()
            else:
                stream.seek(self._byte_offset)

            while True:
                chunk = stream.read(chunk_size)
                if not chunk:
                    break
                total_read += len(chunk)
                self._byte_offset += len(chunk)
                text = decoder.decode(chunk, final=False)
                if text:
                    self.feed(text)

        tail_text = decoder.decode(b"", final=True)
        if tail_text:
            self.feed(tail_text)
        self.flush()
        return total_read

    def _process_line(self, line: str) -> None:
        self.line_count += 1
        stripped = line.strip()
        if not stripped:
            self._in_bdf_table = False
            self._iter_col_idx = None
            self._err_col_idx = None
            return

        # 1. Fatal error & explicit NaN/Inf detection
        for code, pattern in _FATAL_PATTERNS:
            if pattern.search(stripped) and len(self.fatal_errors) < 100:
                self.fatal_errors.append(
                    {"code": code, "line": self.line_count, "message": stripped[:300]}
                )
        if _NON_FINITE_TOKEN_RE.search(stripped) and len(self.non_finite_lines) < 100:
            self.non_finite_lines.append({"line": self.line_count, "message": stripped[:300]})

        cells = stripped.split()

        # 2. BDF / Time-stepping table header & rows
        if len(cells) >= 3 and tuple(cells[:3]) == _BDF_HEADER_PREFIX:
            self._in_bdf_table = True
            self._iter_col_idx = None
            self._err_col_idx = None
            return

        if self._in_bdf_table and cells and cells[0].isascii() and cells[0].isdigit():
            if self._try_parse_bdf_row(cells):
                return

        # 3. Newton / Segregated iteration table header & rows
        lower_cells = [c.lower() for c in cells]
        if "iter" in lower_cells and any(
            k in lower_cells for k in ("errest", "solest", "error", "residual", "err")
        ):
            self._in_bdf_table = False
            self._iter_col_idx = lower_cells.index("iter")
            for key in ("errest", "solest", "residual", "error", "err"):
                if key in lower_cells:
                    self._err_col_idx = lower_cells.index(key)
                    break
            return

        if self._iter_col_idx is not None and self._err_col_idx is not None:
            if len(cells) > max(self._iter_col_idx, self._err_col_idx) and cells[
                self._iter_col_idx
            ].isdigit():
                iter_val = int(cells[self._iter_col_idx])
                res_val = _parse_float_token(cells[self._err_col_idx])
                if res_val is not None:
                    self.nl_iters.append(iter_val)
                    self.residuals.append(res_val)
                    self.last_progress_line = self.line_count
                    return
            elif not cells[0].isdigit():
                self._iter_col_idx = None
                self._err_col_idx = None

        # 4. General transient / residual / NL iteration markers on free-form lines
        parsed_any = False

        if m_step := _STEP_LINE_RE.search(stripped):
            self.steps.append(int(m_step.group(1)))
            parsed_any = True

        if m_time := _TIME_LINE_RE.search(stripped):
            t_val = _parse_float_token(m_time.group(1))
            if t_val is not None:
                if not math.isfinite(t_val) or not self.times or t_val != self.times[-1]:
                    self.times.append(t_val)
                    self.last_progress_line = self.line_count
                parsed_any = True

        if m_dt := _DT_LINE_RE.search(stripped):
            dt_val = _parse_float_token(m_dt.group(1))
            if dt_val is not None:
                self.dt_history.append(dt_val)
                parsed_any = True

        for m_res in _RESIDUAL_KV_RE.finditer(stripped):
            r_val = _parse_float_token(m_res.group(1))
            if r_val is not None:
                self.residuals.append(r_val)
                self.last_progress_line = self.line_count
                parsed_any = True

        if m_nl := _NL_ITER_RE.search(stripped):
            raw_iter = m_nl.group(1) or m_nl.group(2)
            if raw_iter is not None:
                self.nl_iters.append(int(raw_iter))
                parsed_any = True

        if parsed_any:
            self._in_bdf_table = False

    def _try_parse_bdf_row(self, cells: list[str]) -> bool:
        try:
            step_num = int(cells[0])
            t_val = _parse_float_token(cells[1])
            dt_val = _parse_float_token(cells[2])
        except ValueError:
            return False
        if t_val is None or dt_val is None:
            return False

        self.steps.append(step_num)
        self.times.append(t_val)
        self.dt_history.append(dt_val)
        self.last_progress_line = self.line_count

        # Parse trailing integer columns: [out] Res Jac Sol Order Tfail NLfail
        start = 4 if len(cells) > 3 and cells[3] == "out" else 3
        if len(cells) >= start + 6 and all(c.isascii() and c.isdigit() for c in cells[start : start + 6]):
            tfail = int(cells[start + 4])
            nlfail = int(cells[start + 5])
            if tfail > self._last_tfail:
                self.tfail_events += tfail - self._last_tfail
            if nlfail > self._last_nlfail:
                self.nlfail_events += nlfail - self._last_nlfail
            self._last_tfail = tfail
            self._last_nlfail = nlfail
            self.tfail_total = max(self.tfail_total, tfail)
            self.nlfail_total = max(self.nlfail_total, nlfail)
        return True

    def evaluate(
        self,
        *,
        stall_timeout_sec: float = 1800.0,
        divergence_patience: int = 5,
        min_dt: float = 1e-9,
        last_activity_epoch: float | None = None,
        now_epoch: float | None = None,
        is_active: bool = True,
        max_points: int = 500,
    ) -> dict[str, Any]:
        """Evaluate convergence health (`OK | ALERT | DIVERGED | STALLED`) and build telemetry."""
        patience = max(2, int(divergence_patience))
        alerts: list[dict[str, Any]] = []
        diverged = False
        stalled = False
        alerted = False

        # 1. Non-finite numbers in parsed series or explicit NaN/Inf tokens
        has_non_finite_series = any(
            not math.isfinite(v) for seq in (self.times, self.dt_history, self.residuals) for v in seq
        )
        if has_non_finite_series or self.non_finite_lines:
            diverged = True
            alerts.append(
                {
                    "severity": "CRITICAL",
                    "code": "NON_FINITE_DETECTED",
                    "message": "Non-finite value (NaN/Inf) observed in solver log or residual stream.",
                    "count": len(self.non_finite_lines)
                    or sum(1 for v in self.residuals if not math.isfinite(v)),
                }
            )

        # 2. Fatal COMSOL solver error messages
        if self.fatal_errors:
            diverged = True
            first = self.fatal_errors[0]
            alerts.append(
                {
                    "severity": "CRITICAL",
                    "code": "FATAL_SOLVER_ERROR",
                    "message": first["message"],
                    "fatal_code": first["code"],
                    "count": len(self.fatal_errors),
                }
            )

        # 3. Residual growth / divergence streak detection
        finite_res = [r for r in self.residuals if math.isfinite(r)]
        max_streak_len, max_streak_growth = _analyze_residual_streak(finite_res, patience)
        if max_streak_len >= patience and max_streak_growth > 10.0:
            diverged = True
            alerts.append(
                {
                    "severity": "CRITICAL",
                    "code": "RESIDUAL_DIVERGENCE",
                    "message": (
                        f"Residual increased strictly for {max_streak_len} consecutive samples "
                        f"(growth={max_streak_growth:.2f}x > 10x)."
                    ),
                    "streak_length": max_streak_len,
                    "growth_factor": (
                        "Infinity" if math.isinf(max_streak_growth) else round(max_streak_growth, 4)
                    ),
                }
            )
        elif (max_streak_len >= patience and max_streak_growth > 1.0) or (
            max_streak_len >= max(2, patience - 2) and max_streak_growth > 5.0
        ):
            alerted = True
            alerts.append(
                {
                    "severity": "WARNING",
                    "code": "RESIDUAL_GROWTH_WARNING",
                    "message": (
                        f"Residual rising over {max_streak_len} consecutive samples "
                        f"(growth={max_streak_growth:.2f}x)."
                    ),
                    "streak_length": max_streak_len,
                    "growth_factor": (
                        "Infinity" if math.isinf(max_streak_growth) else round(max_streak_growth, 4)
                    ),
                }
            )

        # 4. Step-size collapse detection
        finite_dt = [dt for dt in self.dt_history if math.isfinite(dt)]
        collapsed_dt = [dt for dt in finite_dt if dt < min_dt]
        if collapsed_dt:
            diverged = True
            alerts.append(
                {
                    "severity": "CRITICAL",
                    "code": "TIME_STEP_COLLAPSE",
                    "message": f"Time step collapsed below minimum threshold ({collapsed_dt[-1]:.3e} < {min_dt:.3e}).",
                    "min_observed_dt": collapsed_dt[-1],
                    "min_dt_threshold": min_dt,
                }
            )
        elif len(finite_dt) >= 3:
            med_dt = statistics.median(finite_dt)
            if med_dt > 0 and finite_dt[-1] < med_dt / 100.0:
                alerted = True
                alerts.append(
                    {
                        "severity": "WARNING",
                        "code": "STEP_SIZE_DROP_WARNING",
                        "message": f"Latest dt ({finite_dt[-1]:.3e}) dropped >100x below median ({med_dt:.3e}).",
                        "latest_dt": finite_dt[-1],
                        "median_dt": med_dt,
                    }
                )

        # 5. Failure counter warning
        if self.tfail_events >= 3 or self.nlfail_events >= 3:
            alerted = True
            alerts.append(
                {
                    "severity": "WARNING",
                    "code": "SOLVER_FAILURE_COUNT_WARNING",
                    "message": (
                        f"Repeated solver step/nonlinear failures detected "
                        f"(Tfail={self.tfail_total}, NLfail={self.nlfail_total})."
                    ),
                    "tfail_total": self.tfail_total,
                    "nlfail_total": self.nlfail_total,
                }
            )

        # 6. Stall detection
        stall_elapsed_sec: float | None = None
        if last_activity_epoch is not None and stall_timeout_sec > 0:
            now = time.time() if now_epoch is None else now_epoch
            stall_elapsed_sec = max(0.0, float(now) - float(last_activity_epoch))
            if is_active and stall_elapsed_sec >= stall_timeout_sec:
                stalled = True
                alerts.append(
                    {
                        "severity": "CRITICAL",
                        "code": "SOLVER_STALLED",
                        "message": (
                            f"No solver log progress for {stall_elapsed_sec:.1f}s "
                            f"(limit={stall_timeout_sec:.1f}s)."
                        ),
                        "idle_sec": round(stall_elapsed_sec, 2),
                        "stall_timeout_sec": stall_timeout_sec,
                    }
                )
            elif is_active and stall_elapsed_sec >= 0.5 * stall_timeout_sec:
                alerted = True
                alerts.append(
                    {
                        "severity": "WARNING",
                        "code": "SOLVER_SLOW_PROGRESS",
                        "message": (
                            f"Solver log has been idle for {stall_elapsed_sec:.1f}s "
                            f"(>50% of stall timeout {stall_timeout_sec:.1f}s)."
                        ),
                        "idle_sec": round(stall_elapsed_sec, 2),
                    }
                )

        if diverged:
            watchdog_status = "DIVERGED"
        elif stalled:
            watchdog_status = "STALLED"
        elif alerted:
            watchdog_status = "ALERT"
        else:
            watchdog_status = "OK"

        latest_t = _json_safe_float(self.times[-1]) if self.times else None
        latest_dt = _json_safe_float(self.dt_history[-1]) if self.dt_history else None
        latest_res = _json_safe_float(self.residuals[-1]) if self.residuals else None

        return {
            "watchdog_status": watchdog_status,
            "alerts": alerts,
            "fatal_errors": self.fatal_errors[:20],
            "line_count": self.line_count,
            "step_count": len(self.times) or len(self.steps),
            "latest_time_s": latest_t,
            "latest_dt_s": latest_dt,
            "latest_residual": latest_res,
            "tfail_total": self.tfail_total,
            "nlfail_total": self.nlfail_total,
            "idle_sec": round(stall_elapsed_sec, 2) if stall_elapsed_sec is not None else None,
            "times": _sanitize_series(self.times, max_points=max_points),
            "dt_history": _sanitize_series(self.dt_history, max_points=max_points),
            "residuals": _sanitize_series(self.residuals, max_points=max_points),
            "nl_iters": _downsample_int_series(self.nl_iters, max_points=max_points),
        }


def _analyze_residual_streak(finite_res: list[float], patience: int) -> tuple[int, float]:
    """Return ``(max_streak_len, max_growth_factor)`` for strictly increasing residual runs."""
    if len(finite_res) < 2:
        return len(finite_res), 1.0

    best_len = 1
    best_growth = 1.0
    streak_start = 0

    def _finish_streak(end_idx: int) -> None:
        nonlocal best_len, best_growth
        length = end_idx - streak_start + 1
        if length < 2:
            return
        # Check sliding windows of size >= patience if available, else full streak
        start_val = finite_res[streak_start]
        end_val = finite_res[end_idx]
        growth = math.inf if start_val <= 0 < end_val else (end_val / start_val if start_val > 0 else 1.0)
        if length > best_len or (length == best_len and growth > best_growth):
            best_len = length
            best_growth = growth
        if length >= patience:
            for w_start in range(streak_start, end_idx - patience + 2):
                s_val = finite_res[w_start]
                w_growth = math.inf if s_val <= 0 < end_val else (end_val / s_val if s_val > 0 else 1.0)
                if w_growth > best_growth:
                    best_growth = w_growth

    for i in range(1, len(finite_res)):
        if finite_res[i] > finite_res[i - 1]:
            continue
        _finish_streak(i - 1)
        streak_start = i
    _finish_streak(len(finite_res) - 1)
    return best_len, best_growth


def parse_solver_log_text(
    text: str,
    *,
    stall_timeout_sec: float = 1800.0,
    divergence_patience: int = 5,
    min_dt: float = 1e-9,
    last_activity_epoch: float | None = None,
    now_epoch: float | None = None,
    is_active: bool = True,
    max_points: int = 500,
) -> dict[str, Any]:
    """Parse complete solver log text and evaluate convergence/stall status."""
    wd = SolverLogWatchdog()
    wd.feed(text)
    wd.flush()
    return wd.evaluate(
        stall_timeout_sec=stall_timeout_sec,
        divergence_patience=divergence_patience,
        min_dt=min_dt,
        last_activity_epoch=last_activity_epoch,
        now_epoch=now_epoch,
        is_active=is_active,
        max_points=max_points,
    )


def _allowed_log_roots(profile: ComsolVersionProfile = PROFILE_64) -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        try:
            resolved = p.resolve()
        except OSError:
            return
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)

    _add(root_for_profile(profile))
    for prof in PROFILES.values():
        _add(root_for_profile(prof))
    _add(Path.cwd())
    _add(Path(__file__).resolve().parents[2])

    extra = os.environ.get("COMSOL_MCP_LOG_ROOTS", "").strip()
    if extra:
        for entry in extra.split(os.pathsep):
            entry = entry.strip()
            if entry:
                _add(Path(entry))
    return roots


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return True
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        file_attrs = getattr(st, "st_file_attributes", 0)
        if reparse_flag and (file_attrs & reparse_flag):
            return True
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _has_symlink_component(path: Path) -> bool:
    """Return True if *path* or any existing parent component is a symbolic link/reparse point."""
    current = path
    while True:
        if _is_reparse_or_symlink(current):
            return True
        parent = current.parent
        if parent == current:
            break
        current = parent
    return False


def _is_within_root(target: Path, root: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def validate_log_path(
    raw_log_path: str,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    extra_roots: list[Path] | None = None,
) -> Path:
    """Strictly validate ``log_path`` against path traversal, symlinks, extension, and root confinement."""
    if not isinstance(raw_log_path, str) or not raw_log_path.strip():
        raise ModelValidationError("log_path must be a non-empty string")
    if "\x00" in raw_log_path:
        raise ModelValidationError("Null byte is forbidden in log_path")

    stripped = raw_log_path.strip()
    win_parts = PureWindowsPath(stripped).parts
    posix_parts = PurePosixPath(stripped).parts
    slash_parts = stripped.replace("\\", "/").split("/")
    if (
        ".." in Path(stripped).parts
        or ".." in win_parts
        or ".." in posix_parts
        or ".." in slash_parts
    ):
        raise ModelValidationError(f"Path traversal ('..') is forbidden in log_path: {stripped}")

    candidate = Path(stripped)
    if candidate.suffix.lower() not in ALLOWED_LOG_EXTENSIONS:
        raise ModelValidationError(
            f"Unsupported log_path extension '{candidate.suffix}'; expected one of {sorted(ALLOWED_LOG_EXTENSIONS)}"
        )

    if _has_symlink_component(candidate):
        raise ModelValidationError(f"Symbolic links are forbidden in log_path: {stripped}")

    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise ModelValidationError(f"Cannot resolve log_path: {stripped}") from exc

    if _has_symlink_component(resolved):
        raise ModelValidationError(f"Resolved log_path traverses a symbolic link: {stripped}")

    allowed_roots = _allowed_log_roots(profile)
    if extra_roots:
        for er in extra_roots:
            try:
                allowed_roots.append(er.resolve())
            except OSError:
                continue

    if not any(_is_within_root(resolved, root) for root in allowed_roots):
        raise ModelValidationError(
            f"log_path '{resolved}' is outside permitted job directories, workspace, and COMSOL_MCP_LOG_ROOTS"
        )

    try:
        st = os.lstat(resolved)
    except FileNotFoundError:
        raise ModelNotFoundError(f"Solver log file does not exist: {resolved}") from None
    except OSError as exc:
        raise ModelValidationError(f"Cannot stat solver log file: {resolved}") from exc

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ModelValidationError(f"log_path must point to a regular file: {resolved}")

    return resolved


def analyze_job_log(
    log_path: Path,
    *,
    stage: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    stall_timeout_sec: float = 1800.0,
    divergence_patience: int = 5,
    max_points: int = 120,
) -> dict[str, Any] | None:
    """Hook called by ``job_worker.py`` upon stage completion or job failure."""
    try:
        path = Path(log_path)
        if path.is_symlink() or not path.is_file():
            return None
        st = path.stat()
        if not stat.S_ISREG(st.st_mode):
            return None
        wd = SolverLogWatchdog()
        wd.update_from_file(path)
        # Completed stages are no longer active; only check active stall when invoked on error without stage.
        is_active = stage is None and error is None
        report = wd.evaluate(
            stall_timeout_sec=stall_timeout_sec,
            divergence_patience=divergence_patience,
            last_activity_epoch=st.st_mtime,
            is_active=is_active,
            max_points=max_points,
        )
        if error and error.get("job_error_code") == "TIMEOUT_EXCEEDED" and report["watchdog_status"] == "OK":
            report["watchdog_status"] = "STALLED"
            report["alerts"].append(
                {
                    "severity": "CRITICAL",
                    "code": "JOB_TIMEOUT_EXCEEDED",
                    "message": "Worker reported TIMEOUT_EXCEEDED.",
                }
            )
        return report
    except Exception:
        return None


def watch_solver_log_impl(
    job_id: str | None = None,
    log_path: str | None = None,
    auto_stop: bool = False,
    stall_timeout_sec: float = 1800.0,
    divergence_patience: int = 5,
    *,
    profile: ComsolVersionProfile = PROFILE_64,
    max_points: int = 200,
) -> dict[str, Any]:
    """Inspect a live or historical COMSOL solver log for convergence, divergence, or stall."""
    if isinstance(auto_stop, bool) is False:
        raise InvalidParameterError("auto_stop must be a boolean")
    if type(stall_timeout_sec) not in (int, float) or not math.isfinite(stall_timeout_sec) or stall_timeout_sec <= 0:
        raise InvalidParameterError("stall_timeout_sec must be a positive finite number")
    if type(divergence_patience) is not int or divergence_patience < 2:
        raise InvalidParameterError("divergence_patience must be an integer >= 2")
    if job_id is None and log_path is None:
        raise InvalidParameterError("Provide at least one of job_id or log_path")

    job_dir: Path | None = None
    job_state: dict[str, Any] | None = None
    target_path: Path | None = None

    if job_id is not None:
        job_root = root_for_profile(profile)
        try:
            job_dir = directory_in_root(job_id, job_root)
        except ValueError as exc:
            raise ModelValidationError(str(exc)) from exc
        with control(job_dir):
            job_state = read(job_dir)
            prog_name = job_state.get("progress_file")
            if isinstance(prog_name, str) and prog_name.strip():
                candidate = job_dir / prog_name
                if candidate.is_file() and not candidate.is_symlink():
                    target_path = candidate.resolve()

    if log_path is not None:
        target_path = validate_log_path(
            log_path,
            profile=profile,
            extra_roots=[job_dir] if job_dir is not None else None,
        )

    if target_path is None:
        raise ModelNotFoundError("No solver log file found for the specified job")

    st = target_path.stat()
    wd = SolverLogWatchdog()
    wd.update_from_file(target_path)

    is_active = True if job_state is None else (job_state.get("state") in ACTIVE)
    evaluation = wd.evaluate(
        stall_timeout_sec=float(stall_timeout_sec),
        divergence_patience=divergence_patience,
        last_activity_epoch=st.st_mtime,
        is_active=is_active,
        max_points=max_points,
    )

    auto_stopped = False
    current_job_state = job_state.get("state") if job_state is not None else None
    if (
        auto_stop
        and job_dir is not None
        and evaluation["watchdog_status"] in ("DIVERGED", "STALLED")
    ):
        with control(job_dir):
            fresh = read(job_dir)
            current_job_state = fresh.get("state")
            if current_job_state in ("queued", "running"):
                write(
                    job_dir,
                    fresh,
                    state="cancelling",
                    watchdog_status=evaluation["watchdog_status"],
                    watchdog_alerts=evaluation["alerts"],
                    watchdog_auto_stopped=True,
                )
                auto_stopped = True
                current_job_state = "cancelling"

    result: dict[str, Any] = {
        "status": "SUCCESS",
        "operation": "watch_solver_log",
        "comsol_version": profile.version,
        "log_path": str(target_path),
        "log_size_bytes": st.st_size,
        "log_updated_at": st.st_mtime,
        "auto_stop_requested": auto_stop,
        "auto_stopped": auto_stopped,
        **evaluation,
    }
    if job_id is not None:
        result["job_id"] = job_id
        result["job_state"] = current_job_state
    return result


def register_tools(
    mcp: Any,
    server_module: Any,
    profile: ComsolVersionProfile,
    bridge_factory: Callable[[], Any],
) -> dict[str, Callable[..., Any]]:
    """Register ``watch_solver_log`` on *mcp* for the active COMSOL version profile."""
    del server_module, bridge_factory

    def watch_solver_log(
        job_id: str | None = None,
        log_path: str | None = None,
        auto_stop: bool = False,
        stall_timeout_sec: float = 1800.0,
        divergence_patience: int = 5,
    ) -> dict[str, Any]:
        """Inspect COMSOL solver logs for convergence curves, stall, and divergence; optionally stop runaway jobs."""
        return run_guarded(
            "watch_solver_log",
            watch_solver_log_impl,
            job_id=job_id,
            log_path=log_path,
            auto_stop=auto_stop,
            stall_timeout_sec=stall_timeout_sec,
            divergence_patience=divergence_patience,
            profile=profile,
            logger_name=profile.logger_name,
        )

    mcp.add_tool(
        watch_solver_log,
        name="watch_solver_log",
        description=(
            "Parse COMSOL solver log convergence series (t, dt, residuals, NL iterations), "
            "detect stall/divergence/NaN/fatal errors, and optionally trigger auto-stop cancellation."
        ),
    )
    return {"watch_solver_log": watch_solver_log}


__all__ = [
    "ALLOWED_LOG_EXTENSIONS",
    "SolverLogWatchdog",
    "analyze_job_log",
    "parse_solver_log_text",
    "register_tools",
    "validate_log_path",
    "watch_solver_log_impl",
]
