"""Built-in CFD physics guardrails, boundary layer y+ gate, and Tier 1 limit-cycle tools."""

from __future__ import annotations

import csv
import json
import math
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np

from .compatibility import ComsolVersionProfile, inspect_mph_version_metadata
from .errors import ERR_INVALID_PARAMETER, InvalidParameterError
from .safety import format_error, run_guarded

DEFAULT_DIAMETER_M = 0.30
DEFAULT_NU_M2_S = 1.1889e-6
DEFAULT_RHO_KG_M3 = 1025.8944

MAX_RTOL = 5e-4
MAX_DT_MAX = 0.05
MAX_NTOLFACT = 0.01

YPLUS_MAX_GATE = 1.0
BUFFER_LAYER_MIN = 5.0
BUFFER_LAYER_MAX = 30.0

DISK_WARN_GB = 80.0
DISK_HALT_GB = 40.0
MIN_RAM_GB = 30.0

TIER1_REF_TOL_PCT = 3.0
TIER1_T_DRIFT_PCT = 1.0
TIER1_AMP_DRIFT_PCT = 2.0
TIER1_CD_DRIFT_PCT = 1.0


def _validate_positive_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidParameterError(f"{name} must be a positive number, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val) or val <= 0.0:
        raise InvalidParameterError(f"{name} must be finite and > 0, got {value!r}")
    return val


def _validate_nonneg_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidParameterError(f"{name} must be a number >= 0, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        raise InvalidParameterError(f"{name} must be finite and >= 0, got {value!r}")
    return val


def resolve_drive_path(
    drive_path: str | Path | None = None,
    *,
    model_path: str | Path | None = None,
    output_model: str | Path | None = None,
    job_root: str | Path | None = None,
) -> Path:
    """Resolve storage anchor dynamically without hardcoding any drive letter."""
    if drive_path is not None and str(drive_path).strip():
        return Path(str(drive_path).strip())

    for candidate in (model_path, output_model, job_root):
        if candidate is not None and str(candidate).strip():
            p = Path(str(candidate).strip())
            try:
                resolved = p.resolve()
            except OSError:
                resolved = p.absolute()
            if resolved.anchor:
                return Path(resolved.anchor)
            if p.drive:
                return Path(p.drive + os.sep)
            return resolved.parent if resolved.parent != resolved else resolved

    env_drive = os.environ.get("HYDRO_CFD_DRIVE", "").strip()
    if env_drive:
        return Path(env_drive)

    cwd_anchor = Path.cwd().anchor
    return Path(cwd_anchor if cwd_anchor else ".")


def query_available_ram_bytes() -> tuple[int | None, int | None]:
    """Return ``(available_bytes, total_bytes)`` using psutil if present, else stdlib."""
    try:
        import psutil  # type: ignore[import-not-found]

        mem = psutil.virtual_memory()
        return int(mem.available), int(mem.total)
    except ImportError:
        pass

    if os.name == "nt":
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32),
                ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        query = ctypes.WinDLL("kernel32").GlobalMemoryStatusEx
        query.argtypes = [ctypes.POINTER(_MemoryStatusEx)]
        query.restype = ctypes.c_int
        info = _MemoryStatusEx(dwLength=ctypes.sizeof(_MemoryStatusEx))
        if query(ctypes.byref(info)) and info.ullTotalPhys > 0:
            return int(info.ullAvailPhys), int(info.ullTotalPhys)
        return None, None

    if sys.platform.startswith("linux") and Path("/proc/meminfo").is_file():
        meminfo: dict[str, int] = {}
        try:
            with Path("/proc/meminfo").open(encoding="ascii") as stream:
                for line in stream:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdecimal():
                        meminfo[parts[0].rstrip(":")] = int(parts[1]) * 1024
            total = meminfo.get("MemTotal")
            avail = meminfo.get("MemAvailable", meminfo.get("MemFree"))
            if total and avail is not None:
                return int(avail), int(total)
        except OSError:
            pass
    return None, None


def _existing_disk_probe_target(path: Path) -> Path:
    cur = path
    while not cur.exists() and cur != cur.parent:
        cur = cur.parent
    return cur


def check_host_resources(
    drive_path: Path,
    *,
    disk_warn_gb: float = DISK_WARN_GB,
    disk_halt_gb: float = DISK_HALT_GB,
    min_ram_gb: float = MIN_RAM_GB,
) -> dict[str, Any]:
    """Check disk space and free physical RAM against production thresholds."""
    probe_target = _existing_disk_probe_target(drive_path)
    try:
        usage = shutil.disk_usage(probe_target)
        disk_free_gb = usage.free / (1024**3)
        disk_total_gb = usage.total / (1024**3)
        if disk_free_gb < disk_halt_gb:
            disk_status = "CRITICAL"
            disk_msg = (
                f"Free disk space on {drive_path} ({disk_free_gb:.2f} GB) is below "
                f"halt threshold ({disk_halt_gb:.1f} GB)"
            )
        elif disk_free_gb < disk_warn_gb:
            disk_status = "WARNING"
            disk_msg = (
                f"Free disk space on {drive_path} ({disk_free_gb:.2f} GB) is below "
                f"advisory warning threshold ({disk_warn_gb:.1f} GB)"
            )
        else:
            disk_status = "PASS"
            disk_msg = (
                f"Free disk space on {drive_path} is {disk_free_gb:.2f} GB "
                f"(>= {disk_warn_gb:.1f} GB)"
            )
        disk_info: dict[str, Any] = {
            "status": disk_status,
            "drive": str(drive_path),
            "free_bytes": int(usage.free),
            "total_bytes": int(usage.total),
            "free_gb": round(disk_free_gb, 3),
            "total_gb": round(disk_total_gb, 3),
            "warn_threshold_gb": disk_warn_gb,
            "halt_threshold_gb": disk_halt_gb,
            "message": disk_msg,
        }
    except OSError as exc:
        disk_info = {
            "status": "CRITICAL",
            "drive": str(drive_path),
            "free_bytes": None,
            "total_bytes": None,
            "free_gb": 0.0,
            "total_gb": 0.0,
            "warn_threshold_gb": disk_warn_gb,
            "halt_threshold_gb": disk_halt_gb,
            "message": f"Failed to query disk usage for {drive_path}: {exc}",
        }

    avail_bytes, total_bytes = query_available_ram_bytes()
    if avail_bytes is None or total_bytes is None or total_bytes <= 0:
        ram_info: dict[str, Any] = {
            "status": "CRITICAL",
            "available_bytes": None,
            "total_bytes": None,
            "available_gb": 0.0,
            "total_gb": 0.0,
            "min_ram_gb": min_ram_gb,
            "message": "Unable to determine available physical RAM",
        }
    else:
        avail_gb = avail_bytes / (1024**3)
        total_gb = total_bytes / (1024**3)
        ram_status = "PASS" if avail_gb >= min_ram_gb else "CRITICAL"
        ram_msg = (
            f"Available physical RAM is {avail_gb:.2f} GB (>= {min_ram_gb:.1f} GB)"
            if ram_status == "PASS"
            else f"Available physical RAM ({avail_gb:.2f} GB) is below {min_ram_gb:.1f} GB guardrail"
        )
        ram_info = {
            "status": ram_status,
            "available_bytes": int(avail_bytes),
            "total_bytes": int(total_bytes),
            "available_gb": round(avail_gb, 3),
            "total_gb": round(total_gb, 3),
            "min_ram_gb": min_ram_gb,
            "message": ram_msg,
        }

    return {"disk": disk_info, "ram": ram_info}


def compute_boundary_layer_scaling(
    *,
    reynolds_number: float,
    diameter_m: float = DEFAULT_DIAMETER_M,
    u0_m_s: float | None = None,
    nu_m2_s: float = DEFAULT_NU_M2_S,
    rho_kg_m3: float = DEFAULT_RHO_KG_M3,
    delta_y1_m: float | None = None,
    growth_rate: float = 1.20,
) -> dict[str, Any]:
    """Compute analytical cylinder wall prism layer sizing: delta_y1(y+=1) = nu / u_tau."""
    re_val = _validate_positive_finite("reynolds_number", reynolds_number)
    d_val = _validate_positive_finite("diameter_m", diameter_m)
    nu_val = _validate_positive_finite("nu_m2_s", nu_m2_s)
    rho_val = _validate_positive_finite("rho_kg_m3", rho_kg_m3)
    u0_val = (
        _validate_positive_finite("u0_m_s", u0_m_s)
        if u0_m_s is not None
        else (re_val * nu_val / d_val)
    )

    cf = 0.0592 * (re_val**-0.2)
    tau_w = 0.5 * cf * rho_val * (u0_val**2)
    u_tau = math.sqrt(tau_w / rho_val)
    delta_y1_ideal_m = nu_val / u_tau

    if re_val < 50_000:
        delta_bl_m = d_val * 4.91 / math.sqrt(re_val)
    else:
        delta_bl_m = d_val * 0.38 / (re_val**0.2)

    target_total_m = min(delta_bl_m * 0.40, d_val * 0.05)
    ratio_term = 1.0 + target_total_m * (growth_rate - 1.0) / delta_y1_ideal_m
    num_layers = max(8, min(24, math.ceil(math.log(max(1.01, ratio_term)) / math.log(growth_rate))))
    total_bl_height_m = (
        delta_y1_ideal_m * (growth_rate**num_layers - 1.0) / (growth_rate - 1.0)
    )

    estimated_yplus: float | None = None
    if delta_y1_m is not None:
        dy1_actual = _validate_positive_finite("delta_y1_m", delta_y1_m)
        estimated_yplus = dy1_actual / delta_y1_ideal_m

    return {
        "reynolds_number": re_val,
        "diameter_m": d_val,
        "u0_m_s": u0_val,
        "nu_m2_s": nu_val,
        "rho_kg_m3": rho_val,
        "cf_est": cf,
        "tau_wall_pa": tau_w,
        "u_tau_m_s": u_tau,
        "delta_y1_ideal_m": delta_y1_ideal_m,
        "delta_y1_ideal_mm": delta_y1_ideal_m * 1000.0,
        "delta_y1_m": delta_y1_m,
        "estimated_yplus": estimated_yplus,
        "recommended_prism_layers": num_layers,
        "growth_rate": growth_rate,
        "total_bl_height_mm": total_bl_height_m * 1000.0,
    }


def _check_yplus_value(
    label: str,
    value: float,
    violations: list[dict[str, Any]],
) -> None:
    if BUFFER_LAYER_MIN < value < BUFFER_LAYER_MAX:
        violations.append(
            {
                "code": "BUFFER_LAYER_VIOLATION",
                "gate": "wall_yplus",
                "field": label,
                "value": value,
                "message": (
                    f"{label}={value:.4f} falls in the unphysical buffer layer "
                    f"(5.0 < y+ < 30.0); hard gate requires y+ <= 1.0."
                ),
            }
        )
    elif value > YPLUS_MAX_GATE:
        violations.append(
            {
                "code": "YPLUS_EXCEEDS_GATE",
                "gate": "wall_yplus",
                "field": label,
                "value": value,
                "message": f"{label}={value:.4f} exceeds hard gate y+ <= {YPLUS_MAX_GATE:.1f}.",
            }
        )


def audit_cfd_guardrails(
    *,
    reynolds_number: float | None = None,
    diameter_m: float = DEFAULT_DIAMETER_M,
    u0_m_s: float | None = None,
    nu_m2_s: float = DEFAULT_NU_M2_S,
    rho_kg_m3: float = DEFAULT_RHO_KG_M3,
    delta_y1_m: float | None = None,
    measured_yplus_max: float | None = None,
    measured_yplus_mean: float | None = None,
    rtol: float | None = None,
    dt_max: float | None = None,
    ntolfact: float | None = None,
    model_path: str | None = None,
    output_model: str | None = None,
    job_root: str | None = None,
    check_host_resources: bool = True,
    drive_path: str | None = None,
) -> dict[str, Any]:
    """Audit 3D CFD simulation settings against y+, numerical precision, and host resource gates."""
    d_val = _validate_positive_finite("diameter_m", diameter_m)
    nu_val = _validate_positive_finite("nu_m2_s", nu_m2_s)
    rho_val = _validate_positive_finite("rho_kg_m3", rho_kg_m3)

    eff_u0 = _validate_positive_finite("u0_m_s", u0_m_s) if u0_m_s is not None else None
    eff_re = (
        _validate_positive_finite("reynolds_number", reynolds_number)
        if reynolds_number is not None
        else ((eff_u0 * d_val / nu_val) if eff_u0 is not None else None)
    )
    if eff_u0 is None and eff_re is not None:
        eff_u0 = eff_re * nu_val / d_val

    if delta_y1_m is not None:
        _validate_positive_finite("delta_y1_m", delta_y1_m)
    if measured_yplus_max is not None:
        measured_yplus_max = _validate_nonneg_finite("measured_yplus_max", measured_yplus_max)
    if measured_yplus_mean is not None:
        measured_yplus_mean = _validate_nonneg_finite("measured_yplus_mean", measured_yplus_mean)
    if rtol is not None:
        rtol = _validate_positive_finite("rtol", rtol)
    if dt_max is not None:
        dt_max = _validate_positive_finite("dt_max", dt_max)
    if ntolfact is not None:
        ntolfact = _validate_positive_finite("ntolfact", ntolfact)

    violations: list[dict[str, Any]] = []
    warnings: list[str] = []

    bl_info: dict[str, Any] | None = None
    estimated_yplus: float | None = None
    if eff_re is not None:
        bl_info = compute_boundary_layer_scaling(
            reynolds_number=eff_re,
            diameter_m=d_val,
            u0_m_s=eff_u0,
            nu_m2_s=nu_val,
            rho_kg_m3=rho_val,
            delta_y1_m=delta_y1_m,
        )
        estimated_yplus = bl_info["estimated_yplus"]
    elif delta_y1_m is not None:
        warnings.append(
            "delta_y1_m provided without reynolds_number or u0_m_s; cannot estimate y+."
        )

    if estimated_yplus is not None:
        _check_yplus_value("estimated_yplus", estimated_yplus, violations)
    if measured_yplus_max is not None:
        _check_yplus_value("measured_yplus_max", measured_yplus_max, violations)
    if measured_yplus_mean is not None:
        _check_yplus_value("measured_yplus_mean", measured_yplus_mean, violations)

    if rtol is not None and rtol > MAX_RTOL:
        violations.append(
            {
                "code": "NUMERICAL_PRECISION_VIOLATION",
                "gate": "numerical_precision",
                "field": "rtol",
                "value": rtol,
                "limit": MAX_RTOL,
                "message": f"Relative tolerance rtol={rtol} exceeds production limit {MAX_RTOL}.",
            }
        )
    if dt_max is not None and dt_max > MAX_DT_MAX:
        violations.append(
            {
                "code": "NUMERICAL_PRECISION_VIOLATION",
                "gate": "numerical_precision",
                "field": "dt_max",
                "value": dt_max,
                "limit": MAX_DT_MAX,
                "message": f"Maximum time step dt_max={dt_max}s exceeds production limit {MAX_DT_MAX}s.",
            }
        )
    if ntolfact is not None and ntolfact > MAX_NTOLFACT:
        violations.append(
            {
                "code": "NUMERICAL_PRECISION_VIOLATION",
                "gate": "numerical_precision",
                "field": "ntolfact",
                "value": ntolfact,
                "limit": MAX_NTOLFACT,
                "message": (
                    f"Nonlinear tolerance factor ntolfact={ntolfact} exceeds production limit {MAX_NTOLFACT}."
                ),
            }
        )

    resolved_drive = resolve_drive_path(
        drive_path,
        model_path=model_path,
        output_model=output_model,
        job_root=job_root,
    )
    host_res: dict[str, Any] | None = None
    if check_host_resources:
        host_res = globals()["check_host_resources"](resolved_drive)
        disk_info = host_res["disk"]
        ram_info = host_res["ram"]
        if disk_info["status"] == "CRITICAL":
            violations.append(
                {
                    "code": "DISK_CRITICAL_LOW",
                    "gate": "host_resources",
                    "field": "disk_free_gb",
                    "value": disk_info["free_gb"],
                    "limit": DISK_HALT_GB,
                    "message": disk_info["message"],
                }
            )
        elif disk_info["status"] == "WARNING":
            warnings.append(disk_info["message"])

        if ram_info["status"] == "CRITICAL":
            violations.append(
                {
                    "code": "RAM_CRITICAL_LOW",
                    "gate": "host_resources",
                    "field": "ram_available_gb",
                    "value": ram_info["available_gb"],
                    "limit": MIN_RAM_GB,
                    "message": ram_info["message"],
                }
            )

    model_metadata: dict[str, Any] | None = None
    if model_path is not None and str(model_path).strip():
        mp = Path(model_path)
        if mp.is_file():
            model_metadata = inspect_mph_version_metadata(mp)
        else:
            warnings.append(f"model_path does not exist on disk: {mp}")

    passed = len(violations) == 0
    return {
        "status": "PASS" if passed else "FAIL",
        "passed": passed,
        "violations": violations,
        "violation_codes": [v["code"] for v in violations],
        "warnings": warnings,
        "resolved_drive": str(resolved_drive),
        "boundary_layer": bl_info,
        "yplus_gate": {
            "max_allowed": YPLUS_MAX_GATE,
            "buffer_layer_range": [BUFFER_LAYER_MIN, BUFFER_LAYER_MAX],
            "estimated_yplus": estimated_yplus,
            "measured_yplus_max": measured_yplus_max,
            "measured_yplus_mean": measured_yplus_mean,
            "buffer_layer_violation": any(
                v["code"] == "BUFFER_LAYER_VIOLATION" for v in violations
            ),
        },
        "numerical_precision": {
            "rtol": rtol,
            "max_rtol": MAX_RTOL,
            "dt_max": dt_max,
            "max_dt_max": MAX_DT_MAX,
            "ntolfact": ntolfact,
            "max_ntolfact": MAX_NTOLFACT,
        },
        "host_resources": host_res,
        "model_metadata": model_metadata,
    }


def _load_series_input(value: list[float] | np.ndarray | str, *, role: str) -> np.ndarray:
    if isinstance(value, str):
        p = Path(value)
        if not p.is_file():
            raise InvalidParameterError(f"Probe series file for {role} not found: {p}")
        suffix = p.suffix.lower()
        if suffix == ".json":
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in (role, "values", "data"):
                    if key in raw and isinstance(raw[key], list):
                        raw = raw[key]
                        break
            if not isinstance(raw, list):
                raise InvalidParameterError(f"Expected JSON list in {p} for {role}")
            arr = np.asarray(raw, dtype=np.float64)
        else:
            rows: list[list[float]] = []
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                if suffix == ".csv":
                    reader = csv.reader(fh)
                    for row in reader:
                        if not row or row[0].lstrip().startswith(("#", "%")):
                            continue
                        try:
                            rows.append([float(c) for c in row if c.strip()])
                        except ValueError:
                            continue
                else:
                    for line in fh:
                        stripped = line.strip()
                        if not stripped or stripped.startswith(("#", "%")):
                            continue
                        parts = stripped.replace(",", " ").split()
                        try:
                            rows.append([float(tok) for tok in parts])
                        except ValueError:
                            continue
            if not rows:
                raise InvalidParameterError(f"No numeric rows found in {p} for {role}")
            mat = np.asarray(rows, dtype=np.float64)
            if mat.ndim == 2 and mat.shape[1] >= 2:
                arr = mat[:, 0] if role in ("t", "t_s") else mat[:, 1]
            else:
                arr = mat.reshape(-1)
    else:
        arr = np.asarray(value, dtype=np.float64)

    if arr.ndim != 1 or len(arr) < 2:
        raise InvalidParameterError(f"{role} must be a 1D sequence with at least 2 points")
    if not np.all(np.isfinite(arr)):
        raise InvalidParameterError(f"{role} contains non-finite values")
    return arr


def _core_extract_cycles(
    t_cl: np.ndarray,
    cl: np.ndarray,
    t_cd: np.ndarray,
    cd: np.ndarray,
    *,
    u_inf: float,
    d: float,
) -> tuple[list[float], list[dict[str, Any]]]:
    try:
        from hydro_disturb_bench.stability import extract_cycles as _ext

        return _ext(t_cl, cl, t_cd, cd, u_inf=u_inf, d=d)
    except ImportError:
        pass

    zc: list[float] = []
    for i in range(len(t_cl) - 1):
        if cl[i] <= 0.0 < cl[i + 1]:
            tz = t_cl[i] - cl[i] * (t_cl[i + 1] - t_cl[i]) / (cl[i + 1] - cl[i])
            zc.append(float(tz))

    _trapz = getattr(np, "trapezoid", getattr(np, "trapz", None))
    cycles: list[dict[str, Any]] = []
    for k in range(len(zc) - 1):
        t_start = zc[k]
        t_end = zc[k + 1]
        period = t_end - t_start
        st = (d / u_inf) / period
        mask = (t_cl >= t_start) & (t_cl <= t_end)
        t_sub = np.unique(np.concatenate(([t_start], t_cl[mask], [t_end])))
        cl_sub = np.interp(t_sub, t_cl, cl)
        cd_sub = np.interp(t_sub, t_cd, cd)
        amp_half = float((np.max(cl_sub) - np.min(cl_sub)) / 2.0)
        mean_cl = float(_trapz(cl_sub, t_sub) / period)
        rms_cl = float(np.sqrt(_trapz((cl_sub - mean_cl) ** 2, t_sub) / period))
        mean_cd = float(_trapz(cd_sub, t_sub) / period)
        cycles.append(
            {
                "cycle_idx": k,
                "t_start": float(t_start),
                "t_end": float(t_end),
                "T": float(period),
                "St": float(st),
                "amp_half": amp_half,
                "mean_cl": mean_cl,
                "rms_cl": rms_cl,
                "mean_cd": mean_cd,
            }
        )
    return zc, cycles


def _core_compute_sliding_stationarity(
    cycles: list[dict[str, Any]],
    window_size: int = 5,
) -> list[dict[str, Any]]:
    try:
        from hydro_disturb_bench.stability import compute_sliding_stationarity as _slide

        return _slide(cycles, window_size=window_size)
    except ImportError:
        pass

    results: list[dict[str, Any]] = []
    for i in range(len(cycles) - window_size + 1):
        win = cycles[i : i + window_size]
        periods = [c["T"] for c in win]
        amps = [c["amp_half"] for c in win]
        cds = [c["mean_cd"] for c in win]
        mean_p = float(np.mean(periods))
        mean_a = float(np.mean(amps))
        mean_c = float(np.mean(cds))
        t_drift = float((max(periods) - min(periods)) / mean_p * 100.0) if mean_p > 0 else float("inf")
        amp_drift = (
            float((max(amps) - min(amps)) / mean_a * 100.0) if abs(mean_a) > 1e-12 else 0.0
        )
        cd_drift = (
            float((max(cds) - min(cds)) / abs(mean_c) * 100.0) if abs(mean_c) > 1e-12 else 0.0
        )
        results.append(
            {
                "start_cycle": i,
                "end_cycle": i + window_size - 1,
                "t_start": float(win[0]["t_start"]),
                "t_end": float(win[-1]["t_end"]),
                "t_drift_pct": t_drift,
                "amp_drift_pct": amp_drift,
                "cd_drift_pct": cd_drift,
            }
        )
    return results


def _exact_window_stats(
    t: np.ndarray,
    cl: np.ndarray,
    cd: np.ndarray,
    t_start: float,
    t_end: float,
) -> tuple[float, float, float]:
    duration = float(t_end - t_start)
    inside = (t > t_start) & (t < t_end)
    t_eval = np.concatenate(([t_start], t[inside], [t_end]))
    cl_eval = np.interp(t_eval, t, cl)
    cd_eval = np.interp(t_eval, t, cd)
    _trapz = getattr(np, "trapezoid", getattr(np, "trapz", None))
    cd_mean = float(_trapz(cd_eval, t_eval) / duration)
    cl_mean = float(_trapz(cl_eval, t_eval) / duration)
    cl_rms = float(np.sqrt(_trapz((cl_eval - cl_mean) ** 2, t_eval) / duration))
    return cd_mean, cl_mean, cl_rms


def evaluate_tier1_gate(
    *,
    t_s: list[float] | str,
    cl: list[float] | str,
    cd: list[float] | str,
    u0_m_s: float,
    diameter_m: float = DEFAULT_DIAMETER_M,
    ref_st: float | None = None,
    ref_cd_mean: float | None = None,
    ref_cl_rms: float | None = None,
    ref_cl_amp: float | None = None,
    yplus_max: float | None = None,
    min_cycles: int = 5,
) -> dict[str, Any]:
    """Evaluate Tier 1 physical KPIs, reference <=3% tolerance, stationarity, symmetry, and y+."""
    u0_val = _validate_positive_finite("u0_m_s", u0_m_s)
    d_val = _validate_positive_finite("diameter_m", diameter_m)
    if type(min_cycles) is not int or min_cycles < 1:
        raise InvalidParameterError(f"min_cycles must be a positive integer, got {min_cycles!r}")
    if yplus_max is not None:
        yplus_max = _validate_nonneg_finite("yplus_max", yplus_max)

    t_arr = _load_series_input(t_s, role="t_s")
    cl_arr = _load_series_input(cl, role="cl")
    cd_arr = _load_series_input(cd, role="cd")
    if len(t_arr) != len(cl_arr) or len(t_arr) != len(cd_arr):
        raise InvalidParameterError(
            f"Series length mismatch: len(t_s)={len(t_arr)}, len(cl)={len(cl_arr)}, len(cd)={len(cd_arr)}"
        )
    if np.any(np.diff(t_arr) <= 0.0):
        raise InvalidParameterError("t_s must be strictly increasing")

    failures: list[dict[str, Any]] = []
    yplus_ok: bool | None = None
    if yplus_max is not None:
        yplus_violations: list[dict[str, Any]] = []
        _check_yplus_value("yplus_max", yplus_max, yplus_violations)
        yplus_ok = len(yplus_violations) == 0
        failures.extend(yplus_violations)

    _, cycles = _core_extract_cycles(t_arr, cl_arr, t_arr, cd_arr, u_inf=u0_val, d=d_val)
    if len(cycles) < min_cycles:
        failures.append(
            {
                "code": "INSUFFICIENT_CYCLES",
                "message": (
                    f"Found {len(cycles)} complete upward zero-crossing shedding cycles; "
                    f"require at least {min_cycles}."
                ),
            }
        )
        return {
            "status": "FAIL",
            "passed": False,
            "num_cycles": len(cycles),
            "min_cycles": min_cycles,
            "metrics": None,
            "drifts": None,
            "ref_errors_pct": {},
            "symmetry_ok": None,
            "yplus_ok": yplus_ok,
            "failures": failures,
        }

    last_cycles = cycles[-min_cycles:]
    t_start = float(last_cycles[0]["t_start"])
    t_end = float(last_cycles[-1]["t_end"])
    st_mean = float(np.mean([c["St"] for c in last_cycles]))
    cl_amp_mean = float(np.mean([c["amp_half"] for c in last_cycles]))
    cd_mean, cl_mean, cl_rms = _exact_window_stats(t_arr, cl_arr, cd_arr, t_start, t_end)

    sliding = _core_compute_sliding_stationarity(last_cycles, window_size=min_cycles)
    win_drifts = sliding[0]
    drifts = {
        "t_drift_pct": float(win_drifts["t_drift_pct"]),
        "amp_drift_pct": float(win_drifts["amp_drift_pct"]),
        "cd_drift_pct": float(win_drifts["cd_drift_pct"]),
    }

    if drifts["t_drift_pct"] > TIER1_T_DRIFT_PCT:
        failures.append(
            {
                "code": "STATIONARITY_DRIFT_EXCEEDED",
                "metric": "t_drift_pct",
                "value": drifts["t_drift_pct"],
                "limit": TIER1_T_DRIFT_PCT,
                "message": (
                    f"Period drift {drifts['t_drift_pct']:.3f}% exceeds {TIER1_T_DRIFT_PCT:.1f}%"
                ),
            }
        )
    if drifts["amp_drift_pct"] > TIER1_AMP_DRIFT_PCT:
        failures.append(
            {
                "code": "STATIONARITY_DRIFT_EXCEEDED",
                "metric": "amp_drift_pct",
                "value": drifts["amp_drift_pct"],
                "limit": TIER1_AMP_DRIFT_PCT,
                "message": (
                    f"Lift amplitude drift {drifts['amp_drift_pct']:.3f}% exceeds "
                    f"{TIER1_AMP_DRIFT_PCT:.1f}%"
                ),
            }
        )
    if drifts["cd_drift_pct"] > TIER1_CD_DRIFT_PCT:
        failures.append(
            {
                "code": "STATIONARITY_DRIFT_EXCEEDED",
                "metric": "cd_drift_pct",
                "value": drifts["cd_drift_pct"],
                "limit": TIER1_CD_DRIFT_PCT,
                "message": (
                    f"Drag drift {drifts['cd_drift_pct']:.3f}% exceeds {TIER1_CD_DRIFT_PCT:.1f}%"
                ),
            }
        )

    sym_limit = max(0.05, 0.15 * cl_amp_mean)
    symmetry_ok = abs(cl_mean) <= sym_limit
    if not symmetry_ok:
        failures.append(
            {
                "code": "ASYMMETRIC_WAKE",
                "metric": "Cl_mean",
                "value": cl_mean,
                "limit": sym_limit,
                "message": (
                    f"|Cl_mean|={abs(cl_mean):.4f} exceeds symmetry limit {sym_limit:.4f}"
                ),
            }
        )

    metrics = {
        "St": st_mean,
        "Cd_mean": cd_mean,
        "Cl_rms": cl_rms,
        "Cl_amp": cl_amp_mean,
        "Cl_mean": cl_mean,
    }
    ref_errors_pct: dict[str, float] = {}
    for metric_key, ref_val in (
        ("St", ref_st),
        ("Cd_mean", ref_cd_mean),
        ("Cl_rms", ref_cl_rms),
        ("Cl_amp", ref_cl_amp),
    ):
        if ref_val is None:
            continue
        r_val = float(ref_val)
        if not math.isfinite(r_val) or abs(r_val) <= 1e-12:
            raise InvalidParameterError(f"Reference value for {metric_key} must be finite and non-zero")
        rel_err = abs(metrics[metric_key] - r_val) / abs(r_val) * 100.0
        ref_errors_pct[metric_key] = rel_err
        if rel_err > TIER1_REF_TOL_PCT:
            failures.append(
                {
                    "code": "REFERENCE_ERROR_EXCEEDED",
                    "metric": metric_key,
                    "candidate": metrics[metric_key],
                    "reference": r_val,
                    "rel_error_pct": rel_err,
                    "limit_pct": TIER1_REF_TOL_PCT,
                    "message": (
                        f"{metric_key} relative error {rel_err:.2f}% exceeds "
                        f"{TIER1_REF_TOL_PCT:.1f}% Tier 1 gate"
                    ),
                }
            )

    passed = len(failures) == 0
    return {
        "status": "PASS" if passed else "FAIL",
        "passed": passed,
        "num_cycles": len(last_cycles),
        "total_cycles": len(cycles),
        "min_cycles": min_cycles,
        "window_s": [t_start, t_end],
        "metrics": metrics,
        "drifts": drifts,
        "ref_errors_pct": ref_errors_pct,
        "symmetry_ok": symmetry_ok,
        "yplus_ok": yplus_ok,
        "failures": failures,
    }


def detect_limit_cycle_onset(
    *,
    t_s: list[float] | str,
    cl: list[float] | str,
    u0_m_s: float,
    diameter_m: float = DEFAULT_DIAMETER_M,
    cd: list[float] | str | None = None,
    window_cycles: int = 5,
    tol_pct: float = 1.0,
) -> dict[str, Any]:
    """Detect earliest stationary vortex-shedding limit-cycle onset across sliding windows."""
    u0_val = _validate_positive_finite("u0_m_s", u0_m_s)
    d_val = _validate_positive_finite("diameter_m", diameter_m)
    tol_val = _validate_positive_finite("tol_pct", tol_pct)
    if type(window_cycles) is not int or window_cycles < 1:
        raise InvalidParameterError(
            f"window_cycles must be a positive integer, got {window_cycles!r}"
        )

    t_arr = _load_series_input(t_s, role="t_s")
    cl_arr = _load_series_input(cl, role="cl")
    if len(t_arr) != len(cl_arr):
        raise InvalidParameterError(
            f"Series length mismatch: len(t_s)={len(t_arr)}, len(cl)={len(cl_arr)}"
        )
    if np.any(np.diff(t_arr) <= 0.0):
        raise InvalidParameterError("t_s must be strictly increasing")

    if cd is not None:
        cd_arr = _load_series_input(cd, role="cd")
        if len(cd_arr) != len(t_arr):
            raise InvalidParameterError(
                f"Series length mismatch: len(t_s)={len(t_arr)}, len(cd)={len(cd_arr)}"
            )
    else:
        cd_arr = np.ones_like(cl_arr, dtype=np.float64)

    _, cycles = _core_extract_cycles(t_arr, cl_arr, t_arr, cd_arr, u_inf=u0_val, d=d_val)
    n_cycles = len(cycles)
    if n_cycles < window_cycles:
        return {
            "status": "SUCCESS",
            "onset_found": False,
            "onset_time_s": None,
            "onset_ctu": None,
            "onset_cycle_idx": None,
            "n_cycles": n_cycles,
            "window_cycles": window_cycles,
            "tol_pct": tol_val,
            "sliding_windows": [],
        }

    sliding = _core_compute_sliding_stationarity(cycles, window_size=window_cycles)
    onset_time_s: float | None = None
    onset_ctu: float | None = None
    onset_cycle_idx: int | None = None

    for idx in range(len(sliding)):
        if all(
            w["t_drift_pct"] <= tol_val
            and w["amp_drift_pct"] <= tol_val
            and w["cd_drift_pct"] <= tol_val
            for w in sliding[idx:]
        ):
            onset_time_s = float(sliding[idx]["t_start"])
            onset_ctu = float(onset_time_s * u0_val / d_val)
            onset_cycle_idx = int(sliding[idx]["start_cycle"])
            break

    return {
        "status": "SUCCESS",
        "onset_found": onset_time_s is not None,
        "onset_time_s": onset_time_s,
        "onset_ctu": onset_ctu,
        "onset_cycle_idx": onset_cycle_idx,
        "n_cycles": n_cycles,
        "window_cycles": window_cycles,
        "tol_pct": tol_val,
        "sliding_windows": sliding[:50],
        "sliding_window_count": len(sliding),
    }


def register_tools(
    mcp: Any,
    server_module: ModuleType | Any,
    profile: ComsolVersionProfile,
    bridge_factory: Callable[[], Any],
) -> dict[str, Callable[..., Any]]:
    """Register M4 CFD physics guardrail tools onto *mcp*."""
    del server_module, bridge_factory

    def _audit_cfd_guardrails(
        reynolds_number: float | None = None,
        diameter_m: float = DEFAULT_DIAMETER_M,
        u0_m_s: float | None = None,
        nu_m2_s: float = DEFAULT_NU_M2_S,
        rho_kg_m3: float = DEFAULT_RHO_KG_M3,
        delta_y1_m: float | None = None,
        measured_yplus_max: float | None = None,
        measured_yplus_mean: float | None = None,
        rtol: float | None = None,
        dt_max: float | None = None,
        ntolfact: float | None = None,
        model_path: str | None = None,
        check_host_resources: bool = True,
        drive_path: str | None = None,
    ) -> dict[str, Any]:
        """Audit CFD Reynolds y+ boundary layer, solver tolerances (rtol/dt_max), and host disk/RAM."""
        return run_guarded(
            "audit_cfd_guardrails",
            audit_cfd_guardrails,
            reynolds_number=reynolds_number,
            diameter_m=diameter_m,
            u0_m_s=u0_m_s,
            nu_m2_s=nu_m2_s,
            rho_kg_m3=rho_kg_m3,
            delta_y1_m=delta_y1_m,
            measured_yplus_max=measured_yplus_max,
            measured_yplus_mean=measured_yplus_mean,
            rtol=rtol,
            dt_max=dt_max,
            ntolfact=ntolfact,
            model_path=model_path,
            check_host_resources=check_host_resources,
            drive_path=drive_path,
            logger_name=profile.logger_name,
        )

    def _evaluate_tier1_gate(
        t_s: list[float] | str,
        cl: list[float] | str,
        cd: list[float] | str,
        u0_m_s: float,
        diameter_m: float = DEFAULT_DIAMETER_M,
        ref_st: float | None = None,
        ref_cd_mean: float | None = None,
        ref_cl_rms: float | None = None,
        ref_cl_amp: float | None = None,
        yplus_max: float | None = None,
        min_cycles: int = 5,
    ) -> dict[str, Any]:
        """Evaluate Tier 1 CFD acceptance gate (St, Cd, Cl, 3% ref error, stationarity, y+)."""
        return run_guarded(
            "evaluate_tier1_gate",
            evaluate_tier1_gate,
            t_s=t_s,
            cl=cl,
            cd=cd,
            u0_m_s=u0_m_s,
            diameter_m=diameter_m,
            ref_st=ref_st,
            ref_cd_mean=ref_cd_mean,
            ref_cl_rms=ref_cl_rms,
            ref_cl_amp=ref_cl_amp,
            yplus_max=yplus_max,
            min_cycles=min_cycles,
            logger_name=profile.logger_name,
        )

    def _detect_limit_cycle_onset(
        t_s: list[float] | str,
        cl: list[float] | str,
        u0_m_s: float,
        diameter_m: float = DEFAULT_DIAMETER_M,
        cd: list[float] | str | None = None,
        window_cycles: int = 5,
        tol_pct: float = 1.0,
    ) -> dict[str, Any]:
        """Detect earliest stationary vortex-shedding limit-cycle onset in seconds and CTU."""
        return run_guarded(
            "detect_limit_cycle_onset",
            detect_limit_cycle_onset,
            t_s=t_s,
            cl=cl,
            u0_m_s=u0_m_s,
            diameter_m=diameter_m,
            cd=cd,
            window_cycles=window_cycles,
            tol_pct=tol_pct,
            logger_name=profile.logger_name,
        )

    tools = {
        "audit_cfd_guardrails": _audit_cfd_guardrails,
        "evaluate_tier1_gate": _evaluate_tier1_gate,
        "detect_limit_cycle_onset": _detect_limit_cycle_onset,
    }
    for name, fn in tools.items():
        mcp.add_tool(fn, name=name, description=fn.__doc__)
    return tools


__all__ = [
    "BUFFER_LAYER_MAX",
    "BUFFER_LAYER_MIN",
    "DEFAULT_DIAMETER_M",
    "DEFAULT_NU_M2_S",
    "DEFAULT_RHO_KG_M3",
    "DISK_HALT_GB",
    "DISK_WARN_GB",
    "ERR_INVALID_PARAMETER",
    "MAX_DT_MAX",
    "MAX_NTOLFACT",
    "MAX_RTOL",
    "MIN_RAM_GB",
    "YPLUS_MAX_GATE",
    "audit_cfd_guardrails",
    "check_host_resources",
    "compute_boundary_layer_scaling",
    "detect_limit_cycle_onset",
    "evaluate_tier1_gate",
    "format_error",
    "query_available_ram_bytes",
    "register_tools",
    "resolve_drive_path",
]
